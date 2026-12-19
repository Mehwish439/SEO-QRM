"""WordPress automation: connection, sync, SEO plugin compatibility, AI recommendations, approval, publishing with verification,
idempotency, conflicts, failures, snapshots, before/after comparison, Search Console performance, rollback and isolation.

Runs against ``tests.fake_wordpress`` (a local fake site); nothing here talks to a real WordPress installation.
"""
from __future__ import annotations

import json
import logging
from datetime import date, timedelta

import pytest

from app.integrations import ai
from app.wordpress import audit as wp_audit
from app.wordpress import content as wpc
from app.wordpress import seo_plugins
from app.wordpress.client import WPError, check_app_password, normalize_base
from tests import fake_wordpress as fake
from tests.conftest import wait_for_job
from tests.fixture_site import FixtureServer

PW = fake.PASSWORD


@pytest.fixture(scope="module")
def wp_server():
    srv = FixtureServer(asgi=fake.app).start()
    yield srv
    srv.stop()


@pytest.fixture
def wp(wp_server, client, auth):
    """A fresh fake site (All in One SEO) and a new project pointing at it."""
    from app.api import wordpress as wp_api

    wp_api._limits._hits.clear()  # the per-user rate limits are exercised in test_rate_limits
    fake.reset("aioseo")
    fake.STATE["base"] = wp_server.url
    n = len(client.get("/api/sites", headers=auth).json())
    r = client.post("/api/sites", headers=auth, json={"name": f"WP {n}", "url": wp_server.url + "/"})
    assert r.status_code == 201, r.text
    return {"site": r.json(), "url": wp_server.url}


def _connect(client, auth, wp, password=PW, user=fake.USER):
    return client.put(f"/api/sites/{wp['site']['id']}/wordpress", headers=auth, json={"base_url": wp["url"], "username": user, "app_password": password})


def _sync(client, auth, wp, mode="full"):
    r = client.post(f"/api/sites/{wp['site']['id']}/wordpress/sync", headers=auth, json={"mode": mode})
    assert r.status_code == 202, r.text
    job = wait_for_job(client, auth, r.json()["job_id"])
    assert job["status"] == "completed", job
    return job["result"]


def _pages(client, auth, wp):
    return {p["wp_id"]: p for p in client.get(f"/api/sites/{wp['site']['id']}/wordpress/pages", headers=auth).json()["items"]}


def _recs_payload(wp):
    para = "Read about boiler servicing and our maintenance plans for homes in the area."
    return {"recommendations": [
        {"type": "title", "current_value": "Heat", "suggested_value": "Heat Pump Installation and Repair | Example Heating",
         "target_keyword": "heat pump installation", "reason": "The audit shows the title is too short.", "expected_benefit": "Clearer topic",
         "risks": "None significant", "confidence": "high", "evidence": ["title_too_short"]},
        {"type": "meta_description", "current_value": "", "target_keyword": "heat pump installation",
         "suggested_value": "Certified engineers install and repair heat pumps across the city, with a property survey and a clear written quote before work.",
         "reason": "No meta description.", "expected_benefit": "A relevant snippet", "risks": "Google may rewrite it", "confidence": "medium"},
        {"type": "heading", "current_value": "Contact", "suggested_value": "Contact our heat pump engineers", "details": {"level": 4},
         "reason": "Vague heading", "expected_benefit": "Clearer structure", "risks": "", "confidence": "low"},
        {"type": "alt_text", "current_value": None, "suggested_value": "Air source heat pump installed outside a house",
         "details": {"image_src": "/uploads/pump.jpg"}, "reason": "Image has no alt text", "expected_benefit": "Accessibility", "confidence": "high"},
        {"type": "internal_link", "current_value": para, "suggested_value": "x", "details": {"paragraph": para, "anchor": "boiler servicing",
         "target_url": f"{wp['url']}/boiler-servicing/"}, "reason": "Related service page", "expected_benefit": "Helps visitors", "confidence": "medium"},
        {"type": "internal_link", "details": {"paragraph": para, "anchor": "maintenance plans", "target_url": "https://evil.example/x"}},
        {"type": "paragraph", "current_value": "This paragraph is not on the page at all.", "suggested_value": "New text"},
        {"type": "h1", "current_value": "Heat", "suggested_value": "<script>alert(1)</script>"},
        {"type": "robots", "suggested_value": "noindex"},
    ]}


def _fake_ai(monkeypatch, payload, seen=None):
    async def fake_complete(cfg, prompt, system=ai.SYSTEM_PROMPT, max_tokens=2048):
        if seen is not None:
            seen.append(prompt)
        return json.dumps(payload)
    monkeypatch.setattr(ai, "complete", fake_complete)
    from app.ai_providers import manager
    monkeypatch.setattr(manager, "resolve", lambda db, user, task, provider=None, model=None: {"provider": "fake", "model": "m1"})


def _analyze(client, auth, wp, monkeypatch, payload=None, seen=None):
    _fake_ai(monkeypatch, payload or _recs_payload(wp), seen)
    page = _pages(client, auth, wp)[10]
    r = client.post(f"/api/sites/{wp['site']['id']}/wordpress/analyze", headers=auth, json={"page_ids": [page["id"]]})
    assert r.status_code == 202, r.text
    job = wait_for_job(client, auth, r.json()["job_id"])
    assert job["status"] == "completed", job
    recs = client.get(f"/api/sites/{wp['site']['id']}/wordpress/recommendations", headers=auth).json()["items"]
    return job["result"], {r["element"]: r for r in recs}


def _approve(client, auth, change_id, **kw):
    r = client.post(f"/api/changes/{change_id}/status", headers=auth, json={"to": "approved", **kw})
    assert r.status_code == 200, r.text
    return r.json()


def _publish(client, auth, change_id, expect=202):
    r = client.post(f"/api/changes/{change_id}/publish", headers=auth)
    assert r.status_code == expect, r.text
    if expect != 202:
        return r.json()
    out = r.json()
    if out["job_id"]:
        wait_for_job(client, auth, out["job_id"])
    return client.get(f"/api/wordpress/operations/{out['operation']['id']}", headers=auth).json()


def _ready(client, auth, wp, monkeypatch):
    assert _connect(client, auth, wp).json()["test"]["ok"]
    _sync(client, auth, wp)
    return _analyze(client, auth, wp, monkeypatch)[1]


# ----------------------------------------------------------------------------- units
def test_application_password_and_address_rules(monkeypatch):
    assert check_app_password("abcd EFGH ijkl MNOP qrst UVWX") == "abcdEFGHijklMNOPqrstUVWX"
    for bad in ("my-main-password!", "short", "abcd EFGH ijkl MNOP qrst UVW!"):
        with pytest.raises(WPError) as e:
            check_app_password(bad)
        assert "Never enter your main WordPress password" in str(e.value)
    assert normalize_base("https://Example.com/blog/wp-admin/") == "https://example.com/blog"
    from app.wordpress import client as wc

    class S:
        allow_private_networks = False
    monkeypatch.setattr(wc, "get_settings", lambda: S())
    for bad in ("http://example.com", "https://169.254.169.254/", "https://127.0.0.1/", "https://user:pw@example.com"):
        with pytest.raises(WPError):
            normalize_base(bad)


def test_content_patches_are_exact_and_safe():
    raw = ('<!-- wp:heading --><h2>Our services</h2><!-- /wp:heading -->\n<p>Read about <strong>boiler servicing</strong> today.</p>\n'
           '<p>Plain boiler servicing words here.</p><img src="/a.jpg" class="wp-image-3"><img src="/b.jpg" alt="old">')
    old, new = wpc.patch_heading(raw, 2, "Our services", "Heat pump & boiler services")
    assert new == "<h2>Heat pump &amp; boiler services</h2>" and wpc.apply(raw, old, new).count("<!-- wp:heading -->") == 1
    old, new = wpc.patch_internal_link(raw, "Plain boiler servicing words here.", "boiler servicing", "https://x.test/boilers/")
    assert new == '<p>Plain <a href="https://x.test/boilers/">boiler servicing</a> words here.</p>'
    with pytest.raises(wpc.ContentError):  # already inside <strong>? no: allowed; but not inside an existing link
        wpc.patch_internal_link('<p>See <a href="/x">boiler servicing</a>.</p>', "See boiler servicing.", "boiler servicing", "/y")
    assert wpc.patch_image_alt(raw, "/a.jpg", 'Pump "A"')[1] == '<img alt="Pump &quot;A&quot;" src="/a.jpg" class="wp-image-3">'
    assert wpc.patch_image_alt(raw, "/b.jpg", "New")[1] == '<img src="/b.jpg" alt="New">'
    for unsafe in ("<script>x</script>", '<a href="javascript:alert(1)">x</a>', '<b onclick="x()">x</b>', "<iframe src=x></iframe>", "<!-- x -->"):
        with pytest.raises(wpc.ContentError):
            wpc.clean_inline(unsafe)
    assert wpc.clean_inline('Text with <a href="/contact/">a link</a> and <em>emphasis</em>.')
    with pytest.raises(wpc.ContentError):
        wpc.clean_plain("<b>Title</b>", "title")
    with pytest.raises(wpc.ContentError) as e:
        wpc.patch_paragraph("<p>Same.</p><p>Same.</p>", "Same.", "New")
    assert e.value.kind == "ambiguous"


async def test_seo_plugin_adapters_report_what_they_can_read_and_write():
    class C:  # client stub for Rank Math getHead
        async def get_json(self, route, params=None, auth=True):
            assert route == "/rankmath/v1/getHead"
            return {"success": True, "head": '<title>RM Title</title><meta name="description" content="RM desc"><link rel="canonical" href="https://s.test/a/">'}, {}
    item = {"id": 1, "type": "page", "status": "publish", "link": "https://s.test/a/"}
    rm = await seo_plugins.read(C(), {"seo_plugin": "rankmath", "companion": {"active": False}}, item)
    assert (rm["title"], rm["description"], rm["canonical"], rm["writable"]) == ("RM Title", "RM desc", "https://s.test/a/", [])
    assert "Rank Math has no public write route" in rm["not_writable"]["title"]
    y = await seo_plugins.read(None, {"seo_plugin": "yoast", "companion": {"active": False}},
                               {**item, "yoast_head_json": {"title": "Y", "robots": {"index": "noindex", "follow": "follow"}}})
    assert y["title"] == "Y" and y["robots"] == "noindex, follow" and "description" in y["unsupported"] and y["writable"] == []
    none = await seo_plugins.read(None, {"seo_plugin": "none", "companion": {"active": False}}, item)
    assert set(none["unsupported"]) == {"title", "description", "canonical", "robots"} and "No SEO plugin" in none["unsupported"]["description"]
    with pytest.raises(WPError) as e:
        await seo_plugins.write(None, {"seo_plugin": "yoast", "companion": {"active": False}}, "page", 1, {"title": "x"})
    assert e.value.kind == "unsupported"
    assert seo_plugins.writable_fields({"seo_plugin": "yoast", "companion": {"active": True, "writable": ["title", "description"]}}) == ["title", "description"]
    assert seo_plugins.writable_fields({"seo_plugin": "aioseo"}) == ["title", "description"]


# ----------------------------------------------------------------------------- connection
def test_connect_rejects_bad_credentials_and_never_returns_the_password(client, auth, wp, caplog):
    caplog.set_level(logging.DEBUG)
    r = _connect(client, auth, wp, password="my-main-password!")
    assert r.status_code == 422 and "Never enter your main WordPress password" in r.text
    r = _connect(client, auth, wp, password="zzzzYYYYxxxxWWWWvvvvUUUU")
    assert r.status_code == 200 and r.json()["test"]["ok"] is False and r.json()["test"]["kind"] == "auth"
    assert r.json()["connection"]["status"] == "error"
    r = _connect(client, auth, wp)
    body = r.json()
    assert body["test"]["ok"] and body["connection"]["status"] == "connected"
    c = body["connection"]
    assert c["seo_plugin"] == "aioseo" and c["seo_writable"] == ["title", "description"] and c["user"]["roles"] == ["editor"]
    assert c["can_edit_pages"] and c["has_credentials"]
    everything = json.dumps(body) + client.get(f"/api/sites/{wp['site']['id']}/wordpress", headers=auth).text + caplog.text
    assert PW not in everything and "zzzzYYYY" not in everything
    from app.db import session_scope
    from app.models import WpConnection

    with session_scope() as db:
        enc = db.query(WpConnection).filter_by(site_id=wp["site"]["id"]).one().encrypted_credentials
        assert enc and PW not in enc
    # reconnect without re-entering the password keeps the saved one
    r = client.put(f"/api/sites/{wp['site']['id']}/wordpress", headers=auth, json={"base_url": wp["url"], "username": fake.USER})
    assert r.json()["test"]["ok"]


def test_disconnect_keeps_history_and_blocks_publishing(client, auth, wp, monkeypatch):
    recs = _ready(client, auth, wp, monkeypatch)
    _approve(client, auth, recs["title"]["id"])
    r = client.delete(f"/api/sites/{wp['site']['id']}/wordpress", headers=auth)
    assert r.status_code == 200 and r.json()["connection"]["status"] == "disconnected" and not r.json()["connection"]["has_credentials"]
    assert len(_pages(client, auth, wp)) == 4
    assert client.post(f"/api/changes/{recs['title']['id']}/publish", headers=auth).status_code == 409
    assert fake.STATE["writes"] == []


# ----------------------------------------------------------------------------- sync
def test_sync_reads_pages_posts_drafts_terms_images_and_seo(client, auth, wp):
    fake.STATE["max_per_page"] = 2  # the host caps per_page: pagination must follow X-WP-TotalPages
    _connect(client, auth, wp)
    res = _sync(client, auth, wp)
    assert res["status"] == "completed" and res["counts"]["page"] == 3 and res["counts"]["post"] == 1 and res["counts"]["created"] == 4
    pages = _pages(client, auth, wp)
    assert pages[12]["status"] == "draft"
    detail = client.get(f"/api/wordpress/pages/{pages[10]['id']}", headers=auth).json()
    assert [h["text"] for h in detail["headings"]] == ["Our services", "Contact"]
    assert detail["images"][0]["src"] == "/uploads/pump.jpg" and detail["images"][0]["alt"] is None and detail["images"][0]["media_id"] == 55
    assert detail["featured_media"] == {"id": 55, "src": "/uploads/featured.jpg", "alt": ""}
    assert any(link["url"].endswith("/boiler-servicing/") for link in detail["internal_links"]) is False
    assert detail["seo"]["source"] == "aioseo_rest" and detail["seo_title"] == "Heat" and detail["seo"]["writable"] == ["title", "description"]
    assert "robots" in detail["seo"]["unsupported"]  # not exposed: listed, never reported as synced
    post = client.get(f"/api/wordpress/pages/{pages[20]['id']}", headers=auth).json()
    assert post["categories"] == ["Guides"] and post["tags"] == ["Heat pumps"]
    runs = client.get(f"/api/sites/{wp['site']['id']}/wordpress/sync-runs", headers=auth).json()["items"]
    assert runs[0]["counts"]["unsupported_seo_fields"]["robots"]
    # incremental: only items modified after the cursor (minus a day of overlap) are requested; nothing is duplicated
    fake.STATE["requests"].clear()
    fake.STATE["items"][("post", 20)]["title"] = "How heat pumps work (2027)"
    fake.STATE["modified"][("post", 20)] += timedelta(days=3)
    res = _sync(client, auth, wp, "incremental")
    assert any("modified_after=" in u for u in fake.STATE["requests"])
    assert res["counts"].get("updated") == 1 and len(_pages(client, auth, wp)) == 4
    # an item deleted in WordPress is kept and marked removed after a full sync
    del fake.STATE["items"][("page", 12)]
    _sync(client, auth, wp)
    assert 12 not in _pages(client, auth, wp)
    allp = client.get(f"/api/sites/{wp['site']['id']}/wordpress/pages?include_removed=true", headers=auth).json()["items"]
    assert any(p["wp_id"] == 12 and p["removed"] for p in allp)


# ----------------------------------------------------------------------------- recommendations
def test_ai_recommendations_are_validated_and_grounded(client, auth, wp, monkeypatch):
    _connect(client, auth, wp)
    _sync(client, auth, wp)
    seen: list[str] = []
    result, recs = _analyze(client, auth, wp, monkeypatch, seen=seen)
    assert set(recs) == {"title", "meta_description", "heading", "alt_text", "internal_link"}
    assert result["created"] == 5 and result["dropped"] == 4
    t = recs["title"]
    assert t["original_value"] == "Heat" and t["status"] == "suggested" and t["version"] == 1 and t["can_publish_automatically"]
    d = t["details"]
    assert d["confidence"] == "high" and d["search_intent"] and d["expected_benefit"] and d["risks"]
    assert any(e["source"] == "Single-page audit" and "short" in e["label"].lower() for e in d["evidence"])
    assert any("Search volume: Not available" in u for u in d["unavailable"]) and any("Keyword difficulty" in u for u in d["unavailable"])
    link = recs["internal_link"]
    assert link["details"]["target_url"].endswith("/boiler-servicing/") and '<a href=' in link["proposed_value"]
    assert recs["alt_text"]["original_value"] is None and recs["heading"]["details"]["level"] == 4
    assert "DATA (JSON)" in seen[0] and "internal_link_candidates" in seen[0]
    # running the analysis again with the same answer does not duplicate anything
    result2, _ = _analyze(client, auth, wp, monkeypatch)
    assert result2["created"] == 0


def test_unwritable_seo_field_is_marked_and_cannot_be_published(client, auth, wp, monkeypatch):
    fake.reset("yoast")
    fake.STATE["base"] = wp["url"]
    _connect(client, auth, wp)
    _sync(client, auth, wp)
    _, recs = _analyze(client, auth, wp, monkeypatch)
    t = recs["title"]
    assert t["can_publish_automatically"] is False and "Yoast's REST API is read-only" in t["publish_note"]
    _approve(client, auth, t["id"])
    r = client.post(f"/api/changes/{t['id']}/publish", headers=auth)
    assert r.status_code == 422 and "read-only" in r.text and fake.STATE["writes"] == []


def test_yoast_with_companion_plugin_publishes_seo_title(client, auth, wp, monkeypatch):
    fake.reset("yoast", companion=True)
    fake.STATE["base"] = wp["url"]
    c = _connect(client, auth, wp).json()["connection"]
    assert c["companion"]["active"] and c["seo_writable"] == ["title", "description", "canonical", "robots"]
    _sync(client, auth, wp)
    _, recs = _analyze(client, auth, wp, monkeypatch)
    _approve(client, auth, recs["title"]["id"])
    op = _publish(client, auth, recs["title"]["id"])
    assert op["status"] == "verified", op
    assert fake.STATE["items"][("page", 10)]["seo"]["title"] == "Heat Pump Installation and Repair | Example Heating"
    assert any("companion" in w for w in fake.STATE["writes"])


# ----------------------------------------------------------------------------- approval
def test_approval_is_bound_to_the_exact_version(client, auth, wp, monkeypatch):
    recs = _ready(client, auth, wp, monkeypatch)
    t = recs["title"]
    assert client.post(f"/api/changes/{t['id']}/publish", headers=auth).status_code == 422  # not approved
    a = _approve(client, auth, t["id"])
    assert a["approved_version"] == 1 and a["approval_valid"]
    # the AI revises the suggestion after approval: approval is withdrawn and the version increases
    payload = _recs_payload(wp)
    payload["recommendations"][0]["suggested_value"] = "Heat Pumps Installed and Repaired | Example Heating"
    _analyze(client, auth, wp, monkeypatch, payload)
    ch = client.get(f"/api/changes/{t['id']}", headers=auth).json()
    assert ch["status"] == "under_review" and ch["version"] == 2 and ch["approved_version"] is None and not ch["approval_valid"]
    assert any("Approval withdrawn" in (x["note"] or "") for x in ch["log"])
    assert client.post(f"/api/changes/{t['id']}/publish", headers=auth).status_code == 422
    # a person edits it: new version again; approval applies to that version only
    r = client.patch(f"/api/changes/{t['id']}", headers=auth, json={"proposed_value": "Heat Pump Installation | Example Heating Company"})
    assert r.json()["version"] == 3
    assert _approve(client, auth, t["id"])["approved_version"] == 3
    assert client.patch(f"/api/changes/{t['id']}", headers=auth, json={"proposed_value": "Other"}).status_code == 422  # approved: not editable


def test_bulk_approve_and_reject_with_reason(client, auth, wp, monkeypatch):
    recs = _ready(client, auth, wp, monkeypatch)
    sid = wp["site"]["id"]
    ids = [recs["title"]["id"], recs["meta_description"]["id"], 999999]
    r = client.post(f"/api/sites/{sid}/changes/bulk-status", headers=auth, json={"ids": ids, "to": "approved"})
    assert r.json()["moved"] == 2 and r.json()["failed"] == 1
    assert client.post(f"/api/sites/{sid}/changes/bulk-status", headers=auth, json={"ids": [recs["heading"]["id"]], "to": "rejected"}).status_code == 422
    r = client.post(f"/api/sites/{sid}/changes/bulk-status", headers=auth, json={"ids": [recs["heading"]["id"], recs["alt_text"]["id"]],
                                                                               "to": "rejected", "note": "Not our brand voice"})
    assert r.json()["moved"] == 2
    h = client.get(f"/api/changes/{recs['heading']['id']}", headers=auth).json()
    assert h["status"] == "rejected" and h["rejection_reason"] == "Not our brand voice"


# ----------------------------------------------------------------------------- publishing
def test_publish_verifies_snapshots_compares_and_is_idempotent(client, auth, wp, monkeypatch):
    recs = _ready(client, auth, wp, monkeypatch)
    t = recs["title"]
    _approve(client, auth, t["id"])
    op = _publish(client, auth, t["id"])
    assert op["status"] == "verified", op
    assert [s["name"] for s in op["steps"]] == ["connection", "validate", "latest", "conflict", "backup", "apply", "verify", "record", "measure"]
    assert all(s["status"] == "ok" for s in op["steps"])
    assert op["verification"]["status_before"] == op["verification"]["status_after"] == "publish"
    assert fake.STATE["items"][("page", 10)]["seo"]["title"] == t["proposed_value"]
    assert fake.STATE["items"][("page", 10)]["status"] == "publish" and all("status" not in w["body"] for w in fake.STATE["writes"])
    assert len(op["op_uid"]) == 36
    ch = op["change"]
    assert ch["status"] == "applied" and ch["applied_via"] == "wordpress"
    b, a = op["backup_snapshot"], op["after_snapshot"]
    assert b["kind"] == "baseline" and b["wp"]["seo"]["title_raw"] == "Heat" and b["audit"]["ok"]
    assert a["kind"] == "after" and a["public"]["title"] == t["proposed_value"]
    comp = op["comparison"]
    assert comp["before_score"] is not None and comp["score_delta"] == round(comp["after_score"] - comp["before_score"], 1)
    assert any(i["rule_id"] == "title_too_short" for i in comp["resolved"]) and comp["changes"]["metadata"]["title"]["after"] == t["proposed_value"]
    assert "does not measure Google rankings" in comp["note"]
    # the same approval again: same operation, nothing written twice
    writes = len(fake.STATE["writes"])
    again = client.post(f"/api/changes/{t['id']}/publish", headers=auth)
    assert again.status_code == 202 and again.json()["already_existed"] and again.json()["operation"]["id"] == op["id"]
    assert len(fake.STATE["writes"]) == writes
    ov = client.get(f"/api/sites/{wp['site']['id']}/wordpress/overview", headers=auth).json()
    assert ov["published"] == 1 and ov["synced_pages"] == 4 and ov["recommendations_generated"] == 5 and ov["comparisons"] == 1
    assert ov["average_score_change"] == comp["score_delta"]


def test_conflict_stops_publishing_and_asks_for_review(client, auth, wp, monkeypatch):
    recs = _ready(client, auth, wp, monkeypatch)
    _approve(client, auth, recs["heading"]["id"])
    fake.STATE["items"][("page", 10)]["content"] = fake.STATE["items"][("page", 10)]["content"].replace("<h4>Contact</h4>", "<h4>Get in touch</h4>")
    fake.STATE["modified"][("page", 10)] += timedelta(hours=2)  # someone edited the page in WordPress
    op = _publish(client, auth, recs["heading"]["id"])
    assert op["status"] == "conflict" and op["error_kind"] == "conflict" and "edited in WordPress" in op["error"]
    assert fake.STATE["writes"] == [] and op["backup_snapshot_id"] is None
    ch = client.get(f"/api/changes/{recs['heading']['id']}", headers=auth).json()
    assert ch["status"] == "under_review" and not ch["approval_valid"]
    assert client.post(f"/api/wordpress/operations/{op['id']}/retry", headers=auth).status_code == 409


def test_field_changed_elsewhere_is_a_conflict(client, auth, wp, monkeypatch):
    recs = _ready(client, auth, wp, monkeypatch)
    _approve(client, auth, recs["title"]["id"])
    fake.STATE["items"][("page", 10)]["seo"]["title"] = "Changed by the marketing team"  # SEO meta edits do not bump modified
    op = _publish(client, auth, recs["title"]["id"])
    assert op["status"] == "conflict" and "Someone changed it" in op["error"] and fake.STATE["writes"] == []


def test_content_changes_publish_and_roll_back_with_verification(client, auth, wp, monkeypatch):
    recs = _ready(client, auth, wp, monkeypatch)
    original = fake.STATE["items"][("page", 10)]["content"]
    ops = {}
    for el in ("internal_link", "alt_text", "heading"):
        _approve(client, auth, recs[el]["id"])
        ops[el] = _publish(client, auth, recs[el]["id"])
        assert ops[el]["status"] == "verified", ops[el]
    html = fake.STATE["items"][("page", 10)]["content"]
    assert f'<a href="{wp["url"]}/boiler-servicing/">boiler servicing</a>' in html
    assert 'alt="Air source heat pump installed outside a house"' in html and "<h4>Contact our heat pump engineers</h4>" in html
    assert html.count("<!-- wp:paragraph -->") == original.count("<!-- wp:paragraph -->")  # block markup untouched
    # roll back the heading only: the other two changes stay
    r = client.post(f"/api/wordpress/operations/{ops['heading']['id']}/rollback", headers=auth, json={})
    assert r.status_code == 202
    wait_for_job(client, auth, r.json()["job_id"])
    rb = client.get(f"/api/wordpress/operations/{r.json()['operation']['id']}", headers=auth).json()
    assert rb["status"] == "verified" and rb["kind"] == "rollback", rb
    html = fake.STATE["items"][("page", 10)]["content"]
    assert "<h4>Contact</h4>" in html and "boiler-servicing/\">boiler servicing</a>" in html
    assert client.get(f"/api/changes/{recs['heading']['id']}", headers=auth).json()["status"] == "reverted"
    target = client.get(f"/api/wordpress/operations/{ops['heading']['id']}", headers=auth).json()
    assert target["can_rollback"] is False and target["rollback"]["status"] == "verified"
    # backups are never overwritten: every operation kept its own snapshots
    detail = client.get(f"/api/wordpress/pages/{_pages(client, auth, wp)[10]['id']}", headers=auth).json()
    kinds = [s["kind"] for s in detail["snapshots"]]
    assert kinds.count("baseline") == 3 and kinds.count("after") == 3 and "rollback_before" in kinds and "rollback_after" in kinds
    hist = client.get(f"/api/sites/{wp['site']['id']}/wordpress/operations", headers=auth).json()["items"]
    assert len(hist) == 4 and any(o.get("rolled_back") for o in hist)


def test_page_builder_detection():
    assert wp_audit.detect_builder(b'<div data-elementor-type="wp-page" data-elementor-id="7">') == "Elementor"
    assert wp_audit.detect_builder('<div class="fl-builder-content fl-builder-content-12">') == "Beaver Builder"
    # an Elementor theme-builder header alone does not mean the page content is stored by Elementor
    assert wp_audit.detect_builder(b'<header data-elementor-type="header" data-elementor-id="3">') is None
    assert wp_audit.detect_builder(b"<main><p>Plain block content</p></main>") is None


def test_content_changes_on_page_builder_pages_are_blocked(client, auth, wp, monkeypatch):
    fake.STATE["faults"]["elementor"] = True
    recs = _ready(client, auth, wp, monkeypatch)
    for el in ("heading", "alt_text", "internal_link"):
        assert recs[el]["can_publish_automatically"] is False and "Elementor" in recs[el]["publish_note"], recs[el]
    assert recs["title"]["can_publish_automatically"] is True  # SEO fields are not stored by the builder
    _approve(client, auth, recs["heading"]["id"])
    r = client.post(f"/api/changes/{recs['heading']['id']}/publish", headers=auth)
    assert r.status_code == 422 and "Elementor" in r.text
    assert not [w for w in fake.STATE["writes"] if "content" in json.dumps(w)]


def test_content_saved_but_not_visible_publicly_is_flagged(client, auth, wp, monkeypatch):
    recs = _ready(client, auth, wp, monkeypatch)
    fake.STATE["faults"]["frozen_public"] = True
    for el in ("heading", "internal_link"):
        _approve(client, auth, recs[el]["id"])
        op = _publish(client, auth, recs[el]["id"])
        assert op["status"] == "verified"  # WordPress saved it and the read-back matches ...
        assert next(iter(op["fields"].values()))["public_check"] == "not_visible", op["fields"]  # ... but visitors do not see it yet


def test_rollback_refuses_to_overwrite_later_edits_without_confirmation(client, auth, wp, monkeypatch):
    recs = _ready(client, auth, wp, monkeypatch)
    _approve(client, auth, recs["title"]["id"])
    op = _publish(client, auth, recs["title"]["id"])
    fake.STATE["items"][("page", 10)]["seo"]["title"] = "Edited again by hand"
    r = client.post(f"/api/wordpress/operations/{op['id']}/rollback", headers=auth, json={})
    wait_for_job(client, auth, r.json()["job_id"])
    rb = client.get(f"/api/wordpress/operations/{r.json()['operation']['id']}", headers=auth).json()
    assert rb["status"] == "conflict" and "confirm" in rb["error"]
    assert fake.STATE["items"][("page", 10)]["seo"]["title"] == "Edited again by hand"
    r = client.post(f"/api/wordpress/operations/{op['id']}/rollback", headers=auth, json={"confirm_overwrite": True})
    wait_for_job(client, auth, r.json()["job_id"])
    rb = client.get(f"/api/wordpress/operations/{r.json()['operation']['id']}", headers=auth).json()
    assert rb["status"] == "verified" and fake.STATE["items"][("page", 10)]["seo"]["title"] == "Heat"


def test_unsaved_update_is_never_reported_as_success_and_retry_works(client, auth, wp, monkeypatch):
    recs = _ready(client, auth, wp, monkeypatch)
    _approve(client, auth, recs["meta_description"]["id"])
    fake.STATE["faults"]["ignore_write"] = True  # WordPress answers 200 but does not save
    op = _publish(client, auth, recs["meta_description"]["id"])
    assert op["status"] == "verification_failed" and op["can_retry"] and "did not save" in op["error"]
    assert client.get(f"/api/changes/{recs['meta_description']['id']}", headers=auth).json()["status"] == "approved"
    fake.STATE["faults"].clear()
    r = client.post(f"/api/wordpress/operations/{op['id']}/retry", headers=auth)
    wait_for_job(client, auth, r.json()["job_id"])
    op2 = client.get(f"/api/wordpress/operations/{op['id']}", headers=auth).json()
    assert op2["status"] == "verified" and op2["attempts"] == 2 and op2["backup_snapshot_id"] == op["backup_snapshot_id"]


def test_timeout_after_save_is_verified_not_resent(client, auth, wp, monkeypatch):
    from app.wordpress import sync as wp_sync
    orig = wp_sync.client_for
    monkeypatch.setattr(wp_sync, "client_for", lambda conn, **kw: orig(conn, timeout=1.0, retry_wait=0, min_interval=0))
    recs = _ready(client, auth, wp, monkeypatch)
    _approve(client, auth, recs["meta_description"]["id"])
    fake.STATE["faults"]["timeout_after_save"] = 2.5
    op = _publish(client, auth, recs["meta_description"]["id"])
    fake.STATE["faults"].clear()
    assert op["status"] == "verified", op
    assert "timed out" in next(s["detail"] for s in op["steps"] if s["name"] == "apply")
    assert len([w for w in fake.STATE["writes"] if "aioseo_meta_data" in w["body"]]) == 1


def test_permission_and_expired_authentication_errors(client, auth, wp, monkeypatch):
    recs = _ready(client, auth, wp, monkeypatch)
    _approve(client, auth, recs["title"]["id"])
    fake.STATE["faults"]["forbid_write"] = True
    op = _publish(client, auth, recs["title"]["id"])
    assert op["status"] == "failed" and op["error_kind"] == "permission"
    fake.STATE["faults"] = {"auth_revoked": True}
    _approve(client, auth, recs["meta_description"]["id"])
    op = _publish(client, auth, recs["meta_description"]["id"])
    assert op["status"] == "failed" and op["error_kind"] == "auth" and PW not in json.dumps(op)


# ----------------------------------------------------------------------------- search performance
def test_search_console_performance_before_and_after(client, auth, wp, monkeypatch):
    recs = _ready(client, auth, wp, monkeypatch)
    _approve(client, auth, recs["title"]["id"])
    op = _publish(client, auth, recs["title"]["id"])
    r = client.get(f"/api/wordpress/operations/{op['id']}/performance?window=28", headers=auth).json()
    assert r["status"] == "insufficient_data" and "No Search Console data" in r["reason"]
    assert client.get(f"/api/wordpress/operations/{op['id']}/performance?window=5", headers=auth).status_code == 422
    from app.db import session_scope
    from app.models import GscRow

    url = f"{wp['url']}/heat-pumps/"
    today = date.today()
    with session_scope() as db:
        for i in range(1, 8):
            db.add(GscRow(site_id=wp["site"]["id"], dataset="query_page", day=today - timedelta(days=i), page=url, query="heat pumps",
                          clicks=2, impressions=40, position=8.0))
    r = client.get(f"/api/wordpress/operations/{op['id']}/performance?window=7", headers=auth).json()
    assert r["status"] == "waiting" and "Needs Search Console data up to" in r["reason"]
    assert "does not prove" in r["note"]


# ----------------------------------------------------------------------------- isolation
def test_other_users_cannot_see_or_act(client, auth, wp, monkeypatch):
    recs = _ready(client, auth, wp, monkeypatch)
    _approve(client, auth, recs["title"]["id"])
    op = _publish(client, auth, recs["title"]["id"])
    r = client.post("/api/auth/register", json={"email": "wp-other@example.com", "password": "another long password"})
    other = {"Authorization": f"Bearer {r.json()['access_token']}"}
    sid, pid = wp["site"]["id"], _pages(client, auth, wp)[10]["id"]
    for method, path in (("GET", f"/api/sites/{sid}/wordpress"), ("POST", f"/api/sites/{sid}/wordpress/test"),
                         ("DELETE", f"/api/sites/{sid}/wordpress"), ("GET", f"/api/sites/{sid}/wordpress/pages"),
                         ("GET", f"/api/wordpress/pages/{pid}"), ("GET", f"/api/sites/{sid}/wordpress/recommendations"),
                         ("POST", f"/api/changes/{recs['meta_description']['id']}/publish"), ("GET", f"/api/wordpress/operations/{op['id']}"),
                         ("POST", f"/api/wordpress/operations/{op['id']}/rollback"), ("GET", f"/api/sites/{sid}/wordpress/overview")):
        res = client.request(method, path, headers=other, json={} if method == "POST" else None)
        assert res.status_code == 404, (path, res.status_code)
    assert client.get("/api/wordpress/connections", headers=other).json()["items"] == []
    assert client.get(f"/api/sites/{sid}/wordpress").status_code == 401


def test_companion_plugin_download(client, auth):
    import io
    import zipfile

    r = client.get("/api/wordpress/companion-plugin", headers=auth)
    assert r.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert "qrm-seo-connector/qrm-seo-connector.php" in names
    php = zipfile.ZipFile(io.BytesIO(r.content)).read("qrm-seo-connector/qrm-seo-connector.php").decode()
    assert "current_user_can( 'edit_post', $id )" in php and "permission_callback" in php


def test_rate_limits(client, auth, wp):
    _connect(client, auth, wp)
    codes = [client.post(f"/api/sites/{wp['site']['id']}/wordpress/test", headers=auth).status_code for _ in range(11)]
    assert codes.count(429) >= 1 and codes[0] == 200
