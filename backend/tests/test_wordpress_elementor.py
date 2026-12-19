"""Publishing approved recommendations on Elementor pages: classification (automatic / manual review / unsupported, with the exact
reason), keeping inline formatting, the complete Elementor backup, conflict detection, verification that only the approved widget
setting changed, retries after a timeout, and rollback (widget-level and full restore).

Runs against ``tests.fake_wordpress`` + ``tests.fake_elementor`` (local fakes); nothing here talks to a real WordPress installation.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.wordpress import content as wpc
from app.wordpress import elementor as el
from tests import fake_elementor as fe
from tests import fake_wordpress as fake
from tests.conftest import wait_for_job
from tests.fixture_site import FixtureServer
from tests.test_wordpress import _approve, _connect, _fake_ai, _pages, _publish, _sync

CAPS = {"companion": {"active": True, "version": "1.1.0", "elementor": {"active": True, "version": "4.4.3", "supported": True}}}


# ----------------------------------------------------------------------------- unit: markup and tree helpers
def test_keep_markup_preserves_inline_formatting():
    assert el.keep_markup("<b>Skin Rejuvenation</b>", "Holistic Skin Rejuvenation") == "<b>Holistic Skin Rejuvenation</b>"
    assert el.keep_markup('<span class="x"><strong> Old </strong></span>', "New & better") == '<span class="x"><strong> New &amp; better </strong></span>'
    assert el.keep_markup("Plain", "New <title>") == "New &lt;title&gt;"
    with pytest.raises(wpc.ContentError) as e:
        el.keep_markup("Skin <b>Rejuvenation</b>", "x")
    assert e.value.kind == "mixed"
    with pytest.raises(wpc.ContentError):
        el.keep_markup("<div>Block</div>", "x")


def test_only_target_changed_detects_any_other_difference():
    raw = fe.encode(fe.tree())
    t = fe.tree()
    t[0]["elements"][1]["settings"]["title"] = "<b>New</b>"
    assert el.only_target_changed(raw, fe.encode(t), "hd00001", "title")
    t[0]["elements"][1]["settings"]["typography_font_size_mobile"]["size"] = 20  # a responsive setting
    assert not el.only_target_changed(raw, fe.encode(t), "hd00001", "title")
    t2 = fe.tree()
    t2[0]["elements"][2]["settings"]["icon_list"][2]["text"] = "Changed"
    assert el.only_target_changed(raw, fe.encode(t2), "il00001", "icon_list.it00003.text")
    assert not el.only_target_changed(raw, fe.encode(t2), "il00001", "icon_list.it00001.text")
    assert el.value_at(fe.encode(t2), "il00001", "icon_list.it00003.text") == "Changed"
    assert el.value_at(raw, "missing", "title") is None


# ----------------------------------------------------------------------------- unit: classification
def _snap(t=None):
    state = {"el": {fe.PAGE: fe.encode(t or fe.tree())}, "modified": {fe.PAGE: fake.BASE_TIME}}
    return el.snapshot_of(fe.read(state, fe.PAGE), None)


def _ch(element, original, proposed, **details):
    wp_field = details.pop("wp_field", "content")
    return SimpleNamespace(element=element, original_value=original, proposed_value=proposed, details={"wp_field": wp_field, **details})


def test_classify_heading_auto_keeps_bold():
    v = el.classify(_ch("heading", "Skin Rejuvenation", "Holistic Skin Rejuvenation Treatments", level=2), _snap(), CAPS)
    assert v.status == "auto", v.reason
    assert v.target == {"kind": "elementor", "element_id": "hd00001", "path": "title", "widget": "heading",
                        "expected": "<b>Skin Rejuvenation</b>", "value": "<b>Holistic Skin Rejuvenation Treatments</b>"}
    assert "Heading widget" in v.method


def test_classify_placeholder_list_item_needs_manual_review():
    v = el.classify(_ch("paragraph", "List Item #1", "Natural skin treatments", paragraph="List Item #1"), _snap(), CAPS)
    assert v.status == "manual_review" and v.category == "placeholder"
    assert "default placeholder text" in v.reason and "List Item #1" in v.reason


def test_classify_real_list_item_and_text_editor_paragraph_auto():
    v = el.classify(_ch("paragraph", "Gentle facials for sensitive skin", "Gentle facials & peels", paragraph="Gentle facials for sensitive skin"), _snap(), CAPS)
    assert v.status == "auto" and v.target["path"] == "icon_list.it00003.text" and v.target["value"] == "Gentle facials &amp; peels"
    old = "Book a consultation to plan your personal treatment."
    v = el.classify(_ch("paragraph", old, "Book a free consultation.", paragraph=old), _snap(), CAPS)
    assert v.status == "auto" and v.target["path"] == "editor"
    assert v.target["value"] == "<p>Our holistic approach combines nutrition and gentle care.</p><p>Book a free consultation.</p>"


def test_classify_placeholder_image_unsupported_and_real_image_media():
    v = el.classify(_ch("alt_text", "", "Facial treatment room", image_src="https://x.test" + fe.PLACEHOLDER), _snap(), CAPS)
    assert v.status == "unsupported" and v.category == "placeholder_image"
    assert "no image is selected" in v.reason and "Media Library" in v.reason
    v = el.classify(_ch("alt_text", "", "Skin consultation", image_src="https://x.test/uploads/skin.png"), _snap(), CAPS)
    assert v.status == "auto" and v.target == {"kind": "media", "media_id": 5, "value": "Skin consultation"}
    assert "everywhere this image is used" in v.reason


def test_classify_refusals_with_exact_reasons():
    t = fe.tree()
    t[0]["elements"][1]["settings"]["__dynamic__"] = {"title": "[elementor-tag]"}
    assert el.classify(_ch("heading", "Skin Rejuvenation", "X y z", level=2), _snap(t), CAPS).category == "widget_limits"
    t = fe.tree()
    t[0]["elements"][1]["templateID"] = 99
    v = el.classify(_ch("heading", "Skin Rejuvenation", "X y z", level=2), _snap(t), CAPS)
    assert v.status == "manual_review" and "global widget" in v.reason
    t = fe.tree()
    t[0]["elements"][1]["settings"]["title"] = "Skin <b>Rejuvenation</b>"
    v = el.classify(_ch("heading", "Skin Rejuvenation", "X y z", level=2), _snap(t), CAPS)
    assert v.status == "manual_review" and "formatting" in v.reason
    t = fe.tree()
    t[1]["elements"][0]["elements"][1]["settings"]["title"] = "<b>Skin Rejuvenation</b>"  # the same text twice
    assert el.classify(_ch("heading", "Skin Rejuvenation", "X y z", level=2), _snap(t), CAPS).category == "ambiguous"
    v = el.classify(_ch("heading", "Book Your Visit", "Book your skin visit", level=2), _snap(), CAPS)
    assert v.status == "manual_review" and "H3" in v.reason
    v = el.classify(_ch("heading", "Not on the page", "X y z", level=2), _snap(), CAPS)
    assert v.status == "unsupported" and "header/footer template" in v.reason


def test_classify_requires_companion_1_1_with_elementor():
    ch = _ch("heading", "Skin Rejuvenation", "X y z", level=2)
    for caps, words in (({}, "not installed"), ({"companion": {"active": True, "version": "1.0.0"}}, "update it to 1.1"),
                        ({"companion": {"active": True, "version": "1.1.0", "elementor": {"active": False}}}, "Elementor is not active")):
        v = el.classify(ch, _snap(), caps)
        assert v.status == "unsupported" and "version 1.1" in v.reason and words in v.reason


def test_seo_fields_stay_unsupported_without_seo_plugin():
    page = SimpleNamespace(seo={"elementor": _snap()}, audit={})
    ch = _ch("meta_description", "", "A description", wp_field="seo.description", publishable=False,
             publish_blocker="No SEO plugin detected: WordPress core has no meta description field.")
    out = el.publish_status(ch, page, CAPS)
    assert out["publish_status"] == "unsupported" and "No SEO plugin" in out["publish_note"] and not out["can_publish_automatically"]


# ----------------------------------------------------------------------------- end to end through the platform
@pytest.fixture(scope="module")
def wp_server():
    srv = FixtureServer(asgi=fake.app).start()
    yield srv
    srv.stop()


IMC_LIKE = {"recommendations": [  # the five kinds of recommendation made for the IMC Elementor page
    {"type": "heading", "current_value": "Skin Rejuvenation", "suggested_value": "Holistic Skin Rejuvenation Treatments", "details": {"level": 2},
     "reason": "Make the heading specific", "confidence": "medium"},
    {"type": "paragraph", "current_value": "List Item #1", "suggested_value": "Natural, non-invasive skin treatments", "reason": "Placeholder"},
    {"type": "alt_text", "current_value": "", "suggested_value": "Holistic skin care consultation",
     "details": {"image_src": fe.PLACEHOLDER}, "reason": "No alt text"},
    {"type": "title", "current_value": "", "suggested_value": "Holistic Skin Care Treatments | Integrative Medical Center", "reason": "Title"},
    {"type": "meta_description", "current_value": "", "reason": "No description",
     "suggested_value": "Holistic skin care at our integrative medical center: gentle, natural treatments planned around your skin and health."},
    {"type": "paragraph", "current_value": "Gentle facials for sensitive skin", "suggested_value": "Gentle facials for sensitive and reactive skin"},
    {"type": "alt_text", "current_value": "", "suggested_value": "Skin consultation at the clinic", "details": {"image_src": "/uploads/skin.png"}},
]}


@pytest.fixture
def elp(wp_server, client, auth, monkeypatch):
    """A fake site with the companion plugin 1.1, Elementor active, no SEO plugin; synced and analysed."""
    from app.api import wordpress as wp_api

    wp_api._limits._hits.clear()
    fake.reset("none", companion=True, elementor=True, companion_version="1.1.0")
    fake.STATE["base"] = wp_server.url
    n = len(client.get("/api/sites", headers=auth).json())
    r = client.post("/api/sites", headers=auth, json={"name": f"EL {n}", "url": wp_server.url + "/"})
    wp = {"site": r.json(), "url": wp_server.url}
    assert _connect(client, auth, wp).status_code == 200
    _sync(client, auth, wp)
    page = _pages(client, auth, wp)[30]
    _fake_ai(monkeypatch, IMC_LIKE)
    r = client.post(f"/api/sites/{wp['site']['id']}/wordpress/analyze", headers=auth, json={"page_ids": [page["id"]]})
    job = wait_for_job(client, auth, r.json()["job_id"])
    assert job["status"] == "completed", job
    recs = client.get(f"/api/sites/{wp['site']['id']}/wordpress/recommendations", headers=auth).json()["items"]
    wp["page"] = page
    wp["recs"] = {(x["element"], x["details"].get("image_src") or x["original_value"]): x for x in recs}
    return wp


def _rec(elp, element, original):
    return elp["recs"][(element, original)]


def test_sync_reads_elementor_and_classifies_each_recommendation(client, auth, elp):
    page = elp["page"]
    assert page["elementor"]["is_elementor"] and page["elementor"]["widget_texts"] >= 6 and page["elementor"]["images"] == 2
    conn = client.get(f"/api/sites/{elp['site']['id']}/wordpress", headers=auth).json()
    assert "elementor" in json.dumps(conn)
    got = {k: (r["publish_status"], r["publish_note"]) for k, r in elp["recs"].items()}
    assert got[("heading", "Skin Rejuvenation")][0] == "auto"
    assert got[("paragraph", "List Item #1")][0] == "manual_review" and "placeholder" in got[("paragraph", "List Item #1")][1]
    alt = next(v for k, v in got.items() if k[0] == "alt_text" and v[0] == "unsupported")
    assert "no image is selected" in alt[1]
    assert next(v for k, v in got.items() if k[0] == "title")[0] == "unsupported"
    meta = next(v for k, v in got.items() if k[0] == "meta_description")
    assert meta[0] == "unsupported" and "SEO plugin" in meta[1]
    assert got[("paragraph", "Gentle facials for sensitive skin")][0] == "auto"
    assert sum(1 for k, v in got.items() if k[0] == "alt_text" and v[0] == "auto") == 1


def test_publish_heading_changes_only_that_setting_and_rolls_back(client, auth, elp):
    before = fe.current_tree(fake.STATE)
    raw_before = fake.STATE["el"][fe.PAGE]
    h = _rec(elp, "heading", "Skin Rejuvenation")
    _approve(client, auth, h["id"])
    op = _publish(client, auth, h["id"])
    assert op["status"] == "verified", op
    f = op["fields"]["elementor"]
    assert f["element_id"] == "hd00001" and f["path"] == "title" and f["to"] == "<b>Holistic Skin Rejuvenation Treatments</b>"
    assert op["verification"]["elementor_rest_unchanged"] is True
    after = fe.current_tree(fake.STATE)
    assert after[0]["elements"][1]["settings"]["title"] == "<b>Holistic Skin Rejuvenation Treatments</b>"
    after[0]["elements"][1]["settings"]["title"] = before[0]["elements"][1]["settings"]["title"]
    assert after == before  # layout, styling, responsive settings and every other widget unchanged
    writes = [w for w in fake.STATE["writes"] if w.get("elementor")]
    assert len(writes) == 1 and writes[0]["body"]["expected"] == "<b>Skin Rejuvenation</b>"
    assert not [w for w in fake.STATE["writes"] if "key" in w]  # never written through the WordPress content field
    from app.db import session_scope
    from app.models import WpSnapshot

    with session_scope() as db:
        snap = db.get(WpSnapshot, op["backup_snapshot_id"])
        assert snap.wp["elementor"]["raw"] == raw_before and snap.wp["elementor"]["hash"]
    assert client.get(f"/api/changes/{h['id']}", headers=auth).json()["status"] == "applied"

    r = client.post(f"/api/wordpress/operations/{op['id']}/rollback", headers=auth, json={})
    assert r.status_code == 202, r.text
    wait_for_job(client, auth, r.json()["job_id"])
    rb = client.get(f"/api/wordpress/operations/{r.json()['operation']['id']}", headers=auth).json()
    assert rb["status"] == "verified", rb
    assert fe.current_tree(fake.STATE) == before
    assert client.get(f"/api/changes/{h['id']}", headers=auth).json()["status"] == "reverted"


def test_manual_review_and_unsupported_are_never_published(client, auth, elp):
    for key in (("paragraph", "List Item #1"),) + tuple(k for k in elp["recs"] if k[0] in ("meta_description", "title")):
        r = elp["recs"][key]
        _approve(client, auth, r["id"])
        out = _publish(client, auth, r["id"], expect=422)
        assert out["detail"] == r["publish_note"]
    ph = next(r for k, r in elp["recs"].items() if k[0] == "alt_text" and r["publish_status"] == "unsupported")
    _approve(client, auth, ph["id"])
    assert "no image is selected" in _publish(client, auth, ph["id"], expect=422)["detail"]
    assert not fake.STATE["writes"]


def test_real_image_alt_goes_through_media_api(client, auth, elp):
    before = fake.STATE["el"][fe.PAGE]
    img = next(r for k, r in elp["recs"].items() if k[0] == "alt_text" and r["publish_status"] == "auto")
    _approve(client, auth, img["id"])
    op = _publish(client, auth, img["id"])
    assert op["status"] == "verified", op
    assert fake.STATE["media"][5]["alt_text"] == "Skin consultation at the clinic"
    assert fake.STATE["el"][fe.PAGE] == before
    r = client.post(f"/api/wordpress/operations/{op['id']}/rollback", headers=auth, json={})
    wait_for_job(client, auth, r.json()["job_id"])
    assert fake.STATE["media"][5]["alt_text"] == ""


def test_conflict_when_widget_text_changed_after_recommendation(client, auth, elp):
    h = _rec(elp, "heading", "Skin Rejuvenation")
    _approve(client, auth, h["id"])
    t = fe.current_tree(fake.STATE)
    t[0]["elements"][1]["settings"]["title"] = "<b>Skin Renewal</b>"
    fe.save(fake.STATE, fe.PAGE, t)
    op = _publish(client, auth, h["id"])
    assert op["status"] == "conflict" and not [w for w in fake.STATE["writes"] if w.get("elementor")]
    assert client.get(f"/api/changes/{h['id']}", headers=auth).json()["status"] == "under_review"


def test_concurrent_save_and_edit_lock_are_conflicts(client, auth, elp):
    p = _rec(elp, "paragraph", "Gentle facials for sensitive skin")
    _approve(client, auth, p["id"])
    fake.STATE["faults"]["el_concurrent_edit"] = True
    op = _publish(client, auth, p["id"])
    assert op["status"] == "conflict" and "changed since it was read" in op["error"]
    assert fe.current_tree(fake.STATE)[0]["elements"][2]["settings"]["icon_list"][2]["text"] == "Gentle facials for sensitive skin"

    h = _rec(elp, "heading", "Skin Rejuvenation")
    _approve(client, auth, h["id"])
    fake.STATE["el_lock"] = "Another Editor"
    op = _publish(client, auth, h["id"])
    assert op["status"] == "conflict" and "Another Editor is editing" in op["error"]


def test_verification_failures(client, auth, elp):
    h = _rec(elp, "heading", "Skin Rejuvenation")
    _approve(client, auth, h["id"])
    fake.STATE["faults"]["el_ignore_write"] = True
    op = _publish(client, auth, h["id"])
    assert op["status"] == "verification_failed" and "not the approved value" in op["error"]
    fake.STATE["faults"] = {"el_side_effect": True}
    r = client.post(f"/api/wordpress/operations/{op['id']}/retry", headers=auth)
    wait_for_job(client, auth, r.json()["job_id"])
    op = client.get(f"/api/wordpress/operations/{op['id']}", headers=auth).json()
    assert op["status"] == "verification_failed" and "other parts of the page's Elementor data differ" in op["error"]


def test_timeout_then_retry_does_not_write_twice(client, auth, elp, monkeypatch):
    from app.wordpress import client as wpclient

    monkeypatch.setattr(wpclient.WpClient, "__init__", _short_timeout(wpclient.WpClient.__init__))
    h = _rec(elp, "heading", "Skin Rejuvenation")
    _approve(client, auth, h["id"])
    fake.STATE["faults"]["el_timeout_after_save"] = 3
    op = _publish(client, auth, h["id"])
    assert op["status"] == "verified", op  # verification after the timeout found the value saved
    assert len([w for w in fake.STATE["writes"] if w.get("elementor")]) == 1


def _short_timeout(orig):
    def init(self, *a, **kw):
        orig(self, *a, **kw)
        self.timeout = 1.5
        self.retry_wait = 0
    return init


def test_rollback_after_later_edit_needs_confirmation_and_full_restore(client, auth, elp):
    original = fe.current_tree(fake.STATE)
    h = _rec(elp, "heading", "Skin Rejuvenation")
    _approve(client, auth, h["id"])
    op = _publish(client, auth, h["id"])
    assert op["status"] == "verified"
    t = fe.current_tree(fake.STATE)  # someone removes the heading widget in Elementor afterwards
    del t[0]["elements"][1]
    fe.save(fake.STATE, fe.PAGE, t)
    r = client.post(f"/api/wordpress/operations/{op['id']}/rollback", headers=auth, json={})
    wait_for_job(client, auth, r.json()["job_id"])
    rb = client.get(f"/api/wordpress/operations/{r.json()['operation']['id']}", headers=auth).json()
    assert rb["status"] == "conflict" and "removed from the page" in rb["error"]
    assert fe.current_tree(fake.STATE) == t
    r = client.post(f"/api/wordpress/operations/{op['id']}/rollback", headers=auth, json={"confirm_overwrite": True})
    wait_for_job(client, auth, r.json()["job_id"])
    rb = client.get(f"/api/wordpress/operations/{r.json()['operation']['id']}", headers=auth).json()
    assert rb["status"] == "verified", rb
    assert rb["fields"]["elementor"]["mode"] == "full"
    assert fe.current_tree(fake.STATE) == original  # the complete backup was restored


def test_companion_1_0_keeps_everything_unsupported(wp_server, client, auth, monkeypatch):
    from app.api import wordpress as wp_api

    wp_api._limits._hits.clear()
    fake.reset("none", companion=True, elementor=True, companion_version="1.0.0")
    fake.STATE["base"] = wp_server.url
    n = len(client.get("/api/sites", headers=auth).json())
    r = client.post("/api/sites", headers=auth, json={"name": f"EL old {n}", "url": wp_server.url + "/"})
    wp = {"site": r.json(), "url": wp_server.url}
    _connect(client, auth, wp)
    _sync(client, auth, wp)
    page = _pages(client, auth, wp)[30]
    client.post(f"/api/wordpress/pages/{page['id']}/audit", headers=auth)  # the public audit detects Elementor
    _fake_ai(monkeypatch, IMC_LIKE)
    r = client.post(f"/api/sites/{wp['site']['id']}/wordpress/analyze", headers=auth, json={"page_ids": [page["id"]]})
    wait_for_job(client, auth, r.json()["job_id"])
    recs = client.get(f"/api/sites/{wp['site']['id']}/wordpress/recommendations", headers=auth).json()["items"]
    content_recs = [x for x in recs if x["element"] in ("heading", "paragraph", "alt_text")]
    assert content_recs and all(x["publish_status"] == "unsupported" and "version 1.1" in x["publish_note"] for x in content_recs)


def test_check_endpoint_reads_elementor_without_writing(client, auth, elp):
    r = client.post(f"/api/wordpress/pages/{elp['page']['id']}/elementor/check", headers=auth)
    assert r.status_code == 200, r.text
    e = r.json()["page"]["elementor"]
    assert e["is_elementor"] and e["checked_at"] and e["widget_texts"] >= 6 and e["error"] is None
    assert not fake.STATE["writes"]
    other = _pages(client, auth, elp)[10]  # a normal page: the companion plugin says it is not built with Elementor
    e = client.post(f"/api/wordpress/pages/{other['id']}/elementor/check", headers=auth).json()["page"]["elementor"]
    assert not e["is_elementor"] and "not built with Elementor" in e["error"]
