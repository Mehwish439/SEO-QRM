"""AI SEO Agent, Action Center, change monitoring, website comparison, plugins and the aggregate dashboard.

History/verification tests build crawls directly in the database so the logic is deterministic. Provider and plugin HTTP is mocked."""
from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import timedelta

import httpx
import pytest

from app.ai_providers import providers as ai_prov
from app.db import session_scope
from app.models import Competitor, Crawl, Issue, Page, utcnow
from app.plugins import REGISTRY
from app.plugins import base as plugin_base
from app.services import agent


# ----------------------------------------------------------------------------- helpers
def new_user(client, email):
    r = client.post("/api/auth/register", json={"email": email, "password": "correct horse battery"})
    if r.status_code != 201:
        r = client.post("/api/auth/login", json={"email": email, "password": "correct horse battery"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def make_site(client, headers, fixture_site, name):
    r = client.post("/api/sites", headers=headers, json={"name": name, "url": fixture_site.url + "/"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def make_crawl(site_id, finished_at, pages, issues, score, competitor_id=None, stats=None):
    """pages: {url: dict(title, description, h1, content_hash, word_count, score, headings)}; issues: [(rule_id, url)]."""
    from app.audit.rules import RULES
    with session_scope() as db:
        sev = {}
        for r, _u in issues:
            sev[RULES[r].severity] = sev.get(RULES[r].severity, 0) + 1
        c = Crawl(site_id=site_id, competitor_id=competitor_id, status="completed", start_url="x", score=score, pages_crawled=len(pages), finished_at=finished_at,
                  stats={"issues_by_severity": sev, "indexable_pages": len(pages), "total_urls": len(pages), "links": {"broken_internal": 0}, **(stats or {})})
        db.add(c)
        db.flush()
        for url, p in pages.items():
            db.add(Page(crawl_id=c.id, url=url, status_code=200, is_html=True, indexable=True, title=p.get("title"), meta_description=p.get("description"),
                        h1=p.get("h1"), content_hash=p.get("content_hash", "h"), word_count=p.get("word_count", 300), score=p.get("score", 90.0),
                        data={"headings": [{"level": 2, "text": t} for t in p.get("headings", [])]}, pagerank=p.get("pr", 0.1)))
        for rule, url in issues:
            db.add(Issue(crawl_id=c.id, url=url, rule_id=rule, severity=RULES[rule].severity, category=RULES[rule].category, details={}))
        return c.id


# ----------------------------------------------------------------------------- agent on a real crawl
def test_agent_creates_recommendations_from_real_crawl(client, auth, crawled):
    sid = crawled["site"]["id"]
    r = client.post(f"/api/sites/{sid}/agent/run", headers=auth, json={})
    assert r.status_code == 200 and r.json()["summary"] is None  # the crawl job already synced; the agent run is idempotent
    lst = client.get(f"/api/sites/{sid}/recommendations", headers=auth, params={"per_page": 200}).json()
    items = lst["items"]
    assert lst["total"] > 20 and lst["by_status"]["pending"] == lst["total"]
    pri = [i["priority"] for i in items]
    assert pri == sorted(pri, reverse=True)
    first = items[0]
    for key in ("problem", "url", "severity", "priority", "why", "fix", "impact", "difficulty", "status"):
        assert first[key] not in (None, "")
    assert "not predictions" in lst["estimate_note"]
    # filters
    crit = client.get(f"/api/sites/{sid}/recommendations", headers=auth, params={"severity": "critical"}).json()
    assert crit["items"] and all(i["severity"] == "critical" for i in crit["items"])
    assert client.get(f"/api/sites/{sid}/recommendations/export", headers=auth).text.lstrip("\ufeff").startswith("priority,")
    assert client.get(f"/api/sites/{sid}/recommendations/export", headers=auth, params={"format": "xlsx"}).content[:2] == b"PK"
    # running again is idempotent
    again = client.post(f"/api/sites/{sid}/agent/run", headers=auth, json={}).json()
    assert again["sync"].get("created", 0) == 0


def test_recommendation_status_rules_and_isolation(client, auth, crawled):
    sid = crawled["site"]["id"]
    rec = client.get(f"/api/sites/{sid}/recommendations", headers=auth).json()["items"][0]
    assert client.patch(f"/api/recommendations/{rec['id']}", headers=auth, json={"status": "verified"}).status_code == 422  # only a crawl can verify
    assert client.patch(f"/api/recommendations/{rec['id']}", headers=auth, json={"status": "bogus"}).status_code == 422
    r = client.patch(f"/api/recommendations/{rec['id']}", headers=auth, json={"status": "applied", "notes": "fixed in CMS"})
    assert r.json()["status"] == "applied" and r.json()["verification"] == "awaiting_recrawl" and r.json()["applied_at"] and r.json()["notes"] == "fixed in CMS"
    assert client.patch(f"/api/recommendations/{rec['id']}", headers=auth, json={"status": "in_progress"}).json()["applied_at"] is None
    other = new_user(client, "qrm-other@example.com")
    assert client.patch(f"/api/recommendations/{rec['id']}", headers=other, json={"status": "rejected"}).status_code == 404
    assert client.get(f"/api/sites/{sid}/recommendations", headers=other).status_code == 404
    assert client.post(f"/api/recommendations/{rec['id']}/ai-suggest", headers=other).status_code == 404


def test_agent_needs_a_crawl(client, fixture_site):
    h = new_user(client, "qrm-nocrawl@example.com")
    sid = make_site(client, h, fixture_site, "Empty")
    assert client.post(f"/api/sites/{sid}/agent/run", headers=h, json={}).status_code == 400


def test_ai_suggestion_and_summary_use_routed_provider(client, auth, crawled, monkeypatch):
    sid = crawled["site"]["id"]
    seen = []

    def handler(req: httpx.Request):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "Use title: Example (7 chars)"}, "finish_reason": "stop"}]})

    monkeypatch.setattr(ai_prov, "make_client", lambda t: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=t))
    client.put("/api/ai/providers/groq", headers=auth, json={"api_key": "gsk_test0123456789abcdefghij"})
    client.put("/api/ai/routes", headers=auth, json={"default": {"provider": "groq"}})
    try:
        rec = client.get(f"/api/sites/{sid}/recommendations", headers=auth, params={"q": "title"}).json()["items"][0]
        out = client.post(f"/api/recommendations/{rec['id']}/ai-suggest", headers=auth)
        assert out.status_code == 200 and "Use title" in out.json()["ai_suggestion"] and out.json()["ai_provider"].startswith("groq:")
        assert rec["url"] in seen[0]["messages"][1]["content"] and "Do not promise ranking" in seen[0]["messages"][1]["content"]
        run = client.post(f"/api/sites/{sid}/agent/run", headers=auth, json={"use_ai": True}).json()
        assert run["summary"] and run["summary_error"] is None
    finally:
        client.put("/api/ai/routes", headers=auth, json={})
        client.delete("/api/ai/providers/groq", headers=auth)
    # without a provider the recommendations still work and the error is reported, not raised
    no_ai = client.post(f"/api/sites/{sid}/agent/run", headers=auth, json={"use_ai": True}).json()
    assert no_ai["summary"] is None and "No AI provider" in no_ai["summary_error"]
    assert client.post(f"/api/recommendations/{rec['id']}/ai-suggest", headers=auth).status_code == 400


# ----------------------------------------------------------------------------- verification vs detection
@pytest.fixture
def history_site(client, fixture_site):
    h = new_user(client, f"qrm-history-{uuid.uuid4().hex[:8]}@example.com")
    sid = make_site(client, h, fixture_site, "History")
    base = fixture_site.url
    now = utcnow()
    a = make_crawl(sid, now - timedelta(days=15), {
        f"{base}/p1": {"title": None, "h1": "One", "score": 70, "headings": ["x"]},
        f"{base}/p2": {"title": "Two", "h1": None, "score": 75, "content_hash": "same"},
        f"{base}/gone": {"title": "Gone", "h1": "G", "score": 80}},
        [("title_missing", f"{base}/p1"), ("h1_missing", f"{base}/p2"), ("description_missing", f"{base}/p2"), ("title_missing", f"{base}/gone")], 70.0)
    b = make_crawl(sid, now + timedelta(minutes=1), {
        f"{base}/p1": {"title": "Now has a title", "h1": "One", "score": 95, "headings": ["x", "y"], "content_hash": "new"},
        f"{base}/p2": {"title": "Two", "h1": None, "score": 75, "content_hash": "same"},
        f"{base}/new": {"title": "New page", "h1": "N", "score": 60}},
        [("h1_missing", f"{base}/p2"), ("description_missing", f"{base}/p2"), ("noindex", f"{base}/new")], 82.0)
    return {"h": h, "sid": sid, "a": a, "b": b, "base": base}


def _sync(sid, crawl_id):
    with session_scope() as db:
        return agent.sync_recommendations(db, sid, db.get(Crawl, crawl_id))


def test_detected_fix_is_not_confirmed_until_applied_and_recrawled(client, history_site):
    h, sid, base = history_site["h"], history_site["sid"], history_site["base"]
    _sync(sid, history_site["a"])
    recs = {(r["rule_id"], r["url"]): r for r in client.get(f"/api/sites/{sid}/recommendations", headers=h, params={"per_page": 100}).json()["items"]}
    p1 = recs[("title_missing", f"{base}/p1")]
    client.patch(f"/api/recommendations/{p1['id']}", headers=h, json={"status": "applied"})
    # applied_at is "now" while crawl A is 15 days old: re-syncing the old crawl cannot verify anything
    assert _sync(sid, history_site["a"]).get("verified", 0) == 0
    out = _sync(sid, history_site["b"])
    assert out["verified"] == 1 and out["created"] == 1 and out["detected_fixed"] == 1
    after = {(r["rule_id"], r["url"]): r for r in client.get(f"/api/sites/{sid}/recommendations", headers=h, params={"per_page": 100}).json()["items"]}
    assert after[("title_missing", f"{base}/p1")]["status"] == "verified" and after[("title_missing", f"{base}/p1")]["verification"] == "confirmed_absent"
    gone = after[("title_missing", f"{base}/gone")]  # URL vanished: not a confirmed fix, and not flagged as detected-fixed either
    assert gone["status"] == "pending" and gone["detected_fixed"] is False
    assert after[("h1_missing", f"{base}/p2")]["status"] == "pending" and after[("h1_missing", f"{base}/p2")]["detected_fixed"] is False
    assert ("noindex", f"{base}/new") in after


def test_still_present_and_regression(client, history_site):
    h, sid = history_site["h"], history_site["sid"]
    _sync(sid, history_site["a"])
    rec = next(r for r in client.get(f"/api/sites/{sid}/recommendations", headers=h, params={"per_page": 100}).json()["items"] if r["rule_id"] == "h1_missing")
    client.patch(f"/api/recommendations/{rec['id']}", headers=h, json={"status": "applied"})
    out = _sync(sid, history_site["b"])  # h1_missing still on /p2 after being applied
    assert out["still_present"] == 1
    got = client.get(f"/api/sites/{sid}/recommendations", headers=h, params={"q": "/p2", "per_page": 100}).json()["items"]
    r = next(i for i in got if i["id"] == rec["id"])
    assert r["status"] == "applied" and r["verification"] == "still_present"
    # a verified rec whose issue comes back is reopened
    with session_scope() as db:
        from app.models import Recommendation
        x = db.get(Recommendation, rec["id"])
        x.status, x.verification = "verified", "confirmed_absent"
    assert _sync(sid, history_site["b"])["regressed"] == 1


def test_history_compare_windows(client, history_site):
    h, sid, base = history_site["h"], history_site["sid"], history_site["base"]
    for days in (7, 14, 30):
        res = client.get(f"/api/sites/{sid}/history/compare", headers=h, params={"days": days}).json()
        assert res["available"] and res["baseline"]["id"] == history_site["a"] and res["latest"]["id"] == history_site["b"]
        assert res["exact_window"] is (days <= 14)  # the baseline is 15 days old
    res = client.get(f"/api/sites/{sid}/history/compare", headers=h, params={"days": 14}).json()
    new, fixed, same = res["issues"]["new"], res["issues"]["fixed"], res["issues"]["unchanged"]
    assert [i["rule_id"] for i in new["items"]] == ["noindex"] and new["count"] == 1
    assert [i["rule_id"] for i in fixed["items"]] == ["title_missing"] and fixed["items"][0]["url"].endswith("/p1")
    assert same["count"] == 2
    assert [i["url"] for i in res["issues"]["page_removed"]["items"]] == [f"{base}/gone"]  # "fixed" only because the page was deleted
    pages = res["pages"]
    assert pages["added"] == [f"{base}/new"] and pages["removed"] == [f"{base}/gone"]
    p1 = next(c for c in pages["changed"] if c["url"].endswith("/p1"))
    assert p1["changes"]["title"] == {"before": None, "after": "Now has a title"} and p1["changes"]["headings"]["added"] == ["H2: y"] and "content" in p1["changes"]
    assert p1["trend"] == "improved" and p1["score_change"] == 25 and pages["improved"][0]["url"].endswith("/p1")
    assert not any(c["url"].endswith("/p2") for c in pages["changed"])  # untouched page is not reported
    ind = {i["indicator"]: i for i in res["indicators"]}
    assert ind["score"]["direction"] == "improved" and ind["score"]["change"] == 12 and ind["critical_issues"]["direction"] in ("improved", "unchanged")
    assert "not as confirmed implementation" in res["recommendations"]["note"]
    assert client.get(f"/api/sites/{sid}/history/export", headers=h).text.lstrip("\ufeff").startswith("change,")
    # explicit pair
    pair = client.get(f"/api/sites/{sid}/history/compare", headers=h, params={"baseline_id": history_site["a"], "latest_id": history_site["b"]}).json()
    assert pair["available"] and pair["exact_window"]
    assert client.get(f"/api/sites/{sid}/history/compare", headers=h, params={"baseline_id": 999999, "latest_id": history_site["b"]}).json()["available"] is False


def test_history_needs_two_audits_and_is_isolated(client, history_site, fixture_site):
    h2 = new_user(client, "qrm-single@example.com")
    sid2 = make_site(client, h2, fixture_site, "Single")
    make_crawl(sid2, utcnow(), {f"{fixture_site.url}/": {"title": "t"}}, [], 90.0)
    res = client.get(f"/api/sites/{sid2}/history/compare", headers=h2, params={"days": 14}).json()
    assert res["available"] is False and "two completed audits" in res["reason"]
    assert client.get(f"/api/sites/{history_site['sid']}/history/compare", headers=h2).status_code == 404
    assert client.get(f"/api/sites/{history_site['sid']}/history/trend", headers=h2).status_code == 404


def test_trend_and_url_history(client, history_site):
    h, sid, base = history_site["h"], history_site["sid"], history_site["base"]
    pts = client.get(f"/api/sites/{sid}/history/trend", headers=h).json()["points"]
    assert [p["score"] for p in pts] == [70.0, 82.0]
    hist = client.get(f"/api/sites/{sid}/history/url", headers=h, params={"url": f"{base}/p1"}).json()["history"]
    assert len(hist) == 2 and "title changed" in hist[1]["changes"] and "issue gone: title_missing" in hist[1]["changes"]
    gone = client.get(f"/api/sites/{sid}/history/url", headers=h, params={"url": f"{base}/gone"}).json()["history"]
    assert gone[1]["present"] is False


# ----------------------------------------------------------------------------- comparison
@pytest.fixture
def compare_setup(client, fixture_site):
    h = new_user(client, f"qrm-compare-{uuid.uuid4().hex[:8]}@example.com")
    s1, s2 = make_site(client, h, fixture_site, "Mine"), make_site(client, h, fixture_site, "Other site")
    now = utcnow()
    make_crawl(s1, now, {"https://mine.test/": {"title": "Garden tools shop", "description": None, "h1": "Garden tools", "word_count": 200}}, [("description_missing", "https://mine.test/")], 70.0)
    make_crawl(s2, now, {"https://o.test/": {"title": "Garden tools and irrigation systems", "description": "d", "h1": "Irrigation systems guide", "word_count": 900},
                         "https://o.test/a": {"title": "Irrigation systems for lawns", "description": "d", "h1": "Irrigation systems", "word_count": 800}}, [], 90.0)
    with session_scope() as db:
        comp = Competitor(site_id=s1, name="Rival", url="https://rival.test/", domain="rival.test")
        db.add(comp)
        db.flush()
        cid = comp.id
    make_crawl(s1, now, {"https://rival.test/": {"title": "Irrigation systems experts", "description": "d", "h1": "Irrigation systems", "word_count": 1200},
                         "https://rival.test/b": {"title": "Irrigation systems pricing", "description": "d", "h1": "Irrigation systems cost", "word_count": 1000}}, [], 95.0, competitor_id=cid)
    return {"h": h, "s1": s1, "s2": s2, "cid": cid}


def test_comparison_metrics_and_gaps(client, compare_setup):
    c = compare_setup
    r = client.post("/api/comparison", headers=c["h"], json={"site_ids": [c["s1"], c["s2"]], "competitor_ids": [c["cid"]]})
    assert r.status_code == 200, r.text
    res = r.json()
    assert [e["name"] for e in res["entities"]] == ["Mine", "Other site", "Rival"] and not res["missing_crawls"]
    m = {x["metric"]: x for x in res["metrics"]}
    assert m["score"]["values"] == [70.0, 90.0, 95.0] and m["score"]["best"] == 95.0
    assert m["avg_word_count"]["values"][0] == 200 and m["avg_word_count"]["best"] == 1100
    gaps = {g["vs"]: [t["term"] for t in g["terms_you_lack"]] for g in res["term_gaps"]}
    assert "irrigation systems" in gaps["Other site"] and "irrigation systems" in gaps["Rival"]
    assert any(g["term"] == "irrigation systems" and g["covered_by_sites"] == 2 for g in res["gaps_shared_by_competitors"])
    assert any("Rival leads on SEO health score" in s for s in res["competitor_strengths"])
    assert any("SEO health score" in w for w in res["your_weaknesses"]) and res["entities"][0]["samples"][0]["title"] == "Garden tools shop"
    assert "not available without paid datasets" in " ".join(res["notes"])
    csv = client.post("/api/comparison/export", headers=c["h"], json={"site_ids": [c["s1"], c["s2"]]})
    assert csv.status_code == 200 and "SEO health score" in csv.text


def test_comparison_validation_and_isolation(client, compare_setup):
    c = compare_setup
    assert client.post("/api/comparison", headers=c["h"], json={"site_ids": [c["s1"]]}).status_code == 422
    other = new_user(client, "qrm-compare-other@example.com")
    assert client.post("/api/comparison", headers=other, json={"site_ids": [c["s1"], c["s2"]]}).status_code == 404
    assert client.post("/api/comparison", headers=other, json={"site_ids": [], "competitor_ids": [c["cid"]]}).status_code in (404, 422)
    opts = client.get("/api/comparison/options", headers=other).json()
    assert opts["sites"] == [] and opts["competitors"] == []
    mine = client.get("/api/comparison/options", headers=c["h"]).json()
    assert {s["name"] for s in mine["sites"]} == {"Mine", "Other site"} and mine["competitors"][0]["crawled"] is True


def test_comparison_ai_gap_analysis(client, compare_setup, monkeypatch):
    c = compare_setup
    seen = []

    def handler(req):
        seen.append(json.loads(req.content)["messages"][1]["content"])
        return httpx.Response(200, json={"choices": [{"message": {"content": "Gap analysis text"}, "finish_reason": "stop"}]})

    monkeypatch.setattr(ai_prov, "make_client", lambda t: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=t))
    body = {"site_ids": [c["s1"], c["s2"]], "competitor_ids": [c["cid"]]}
    assert client.post("/api/comparison/ai", headers=c["h"], json=body).status_code == 400  # no provider yet
    client.put("/api/ai/providers/openai", headers=c["h"], json={"api_key": "sk-test-openai-0123456789abcdef"})
    client.put("/api/ai/routes", headers=c["h"], json={"default": {"provider": "openai"}})
    r = client.post("/api/comparison/ai", headers=c["h"], json=body)
    assert r.status_code == 200 and r.json()["output"] == "Gap analysis text" and r.json()["provider"] == "openai"
    assert "irrigation systems" in seen[0] and "Do not claim traffic or ranking numbers" in seen[0]


# ----------------------------------------------------------------------------- plugins
@pytest.fixture
def plugin_http(monkeypatch):
    state = {"requests": [], "handler": lambda r: httpx.Response(200, json={})}

    def handler(req):
        state["requests"].append(req)
        return state["handler"](req)

    monkeypatch.setattr(plugin_base, "make_client", lambda timeout=20.0: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout))
    return state


def test_plugin_catalogue(client, auth):
    items = {p["id"]: p for p in client.get("/api/plugins", headers=auth).json()["plugins"]}
    assert {"wordpress", "shopify", "bing_webmaster", "webhook", "google_search_console", "google_pagespeed", "google_analytics_4", "google_business_profile"} <= set(items)
    assert items["google_business_profile"]["status"] == "planned" and items["google_search_console"]["plugin_status"] == "managed"
    assert items["google_analytics_4"]["plugin_status"] == "managed" and items["google_analytics_4"]["status"] in ("connected", "not_connected")
    assert items["wordpress"]["status"] == "not_connected" and items["wordpress"]["fields"][2]["secret"] is True
    assert client.put("/api/plugins/google_analytics_4", headers=auth, json={"credentials": {}}).status_code == 409
    assert client.put("/api/plugins/google_search_console", headers=auth, json={"credentials": {}}).status_code == 409
    assert client.put("/api/plugins/nope", headers=auth, json={"credentials": {}}).status_code == 404


def test_wordpress_connect_test_import_disconnect(client, plugin_http):
    h = new_user(client, "plugins-wp@example.com")
    secret = "abcd efgh ijkl mnop"

    def handler(req: httpx.Request):
        if req.url.path == "/wp-json/":
            return httpx.Response(200, json={"name": "My Blog", "namespaces": ["wp/v2"]})
        if req.url.path.endswith("/users/me"):
            assert req.headers["authorization"].startswith("Basic ")
            return httpx.Response(200, json={"name": "Admin"})
        return httpx.Response(200, headers={"x-wp-total": "42"}, json=[{"link": "https://blog.test/a", "title": {"rendered": "A"}, "modified": "2026-01-01", "status": "publish"}])

    plugin_http["handler"] = handler
    assert client.put("/api/plugins/wordpress", headers=h, json={"credentials": {"site_url": "https://blog.test"}}).status_code == 422
    v = client.put("/api/plugins/wordpress", headers=h, json={"credentials": {"site_url": "https://blog.test", "username": "admin", "app_password": secret}})
    assert v.status_code == 200 and secret not in v.text and v.json()["status"] == "untested"
    fields = {f["name"]: f for f in v.json()["fields"]}
    assert fields["app_password"]["has_value"] is True and fields["app_password"]["value"] is None and fields["site_url"]["value"] == "https://blog.test"
    t = client.post("/api/plugins/wordpress/test", headers=h).json()
    assert t["ok"] and "My Blog" in t["message"] and t["plugin"]["status"] == "connected" and secret not in json.dumps(t)
    imp = client.post("/api/plugins/wordpress/import", headers=h).json()
    assert imp["ok"] and imp["plugin"]["last_import"]["inventory"]["pages"]["total"] == 42
    from sqlalchemy import select

    from app.models import PluginConnection
    with session_scope() as db:
        assert secret not in db.scalar(select(PluginConnection.encrypted_credentials).where(PluginConnection.plugin == "wordpress"))
    # editing without re-entering the secret keeps it
    assert client.put("/api/plugins/wordpress", headers=h, json={"credentials": {"username": "editor"}}).status_code == 200
    assert client.post("/api/plugins/wordpress/test", headers=h).json()["ok"]
    assert client.delete("/api/plugins/wordpress", headers=h).status_code == 204
    assert client.post("/api/plugins/wordpress/test", headers=h).status_code == 404


def test_plugin_errors_are_typed_redacted_and_isolated(client, plugin_http):
    h, other = new_user(client, "plugins-err@example.com"), new_user(client, "plugins-err2@example.com")
    token = "shpat_supersecrettoken123456"
    client.put("/api/plugins/shopify", headers=h, json={"credentials": {"shop_domain": "demo.myshopify.com", "admin_token": token}})
    plugin_http["handler"] = lambda r: httpx.Response(401, json={"errors": f"bad {token}"})
    t = client.post("/api/plugins/shopify/test", headers=h).json()
    assert t["ok"] is False and token not in json.dumps(t) and t["plugin"]["status"] == "error" and "rejected the credentials" in t["message"]
    assert client.get("/api/plugins", headers=other).json()["plugins"][0]["status"] != "error"
    assert next(p for p in client.get("/api/plugins", headers=other).json()["plugins"] if p["id"] == "shopify")["status"] == "not_connected"
    client.put("/api/plugins/shopify", headers=h, json={"credentials": {"shop_domain": "evil.example.com"}})
    bad = client.post("/api/plugins/shopify/test", headers=h).json()
    assert bad["ok"] is False and "myshopify.com" in bad["message"] and not plugin_http["requests"][1:]
    plugin_http["handler"] = lambda r: httpx.Response(302, headers={"location": "http://169.254.169.254/"})
    client.put("/api/plugins/webhook", headers=h, json={"credentials": {"url": "https://hooks.test/x"}})
    assert "redirected" in client.post("/api/plugins/webhook/test", headers=h).json()["message"]


def test_webhook_signature_and_alert_dispatch(client, plugin_http):
    import asyncio

    from app.services.notify import dispatch_alerts
    h = new_user(client, "plugins-hook@example.com")
    uid = client.get("/api/auth/me", headers=h).json()["id"]
    client.put("/api/plugins/webhook", headers=h, json={"credentials": {"url": "https://hooks.test/in", "secret": "whsec_123456"}})
    assert client.post("/api/plugins/webhook/test", headers=h).json()["ok"]
    plugin_http["requests"].clear()
    sent = asyncio.run(dispatch_alerts(uid, "My Site", [{"severity": "high", "title": "SEO score dropped", "message": "m"}]))
    req = plugin_http["requests"][0]
    assert sent == 1 and json.loads(req.content)["title"] == "SEO score dropped" and json.loads(req.content)["site"] == "My Site"
    expected = "sha256=" + hmac.new(b"whsec_123456", req.content, hashlib.sha256).hexdigest()
    assert req.headers["x-qrm-signature"] == expected
    assert asyncio.run(dispatch_alerts(uid, "x", [])) == 0


def test_extension_plugins_load_without_core_changes(tmp_path):
    from app.plugins import extensions, loader
    mod = extensions.__path__[0] + "/zz_test_ext.py"
    open(mod, "w").write("from app.plugins.base import Plugin, register\n@register\nclass Z(Plugin):\n    id='zz_test'\n    name='ZZ'\n    async def test(self, c, g):\n        return {'ok': True, 'message': 'hi'}\n")
    try:
        loader.load_all()
        assert "zz_test" in REGISTRY
    finally:
        import os
        os.remove(mod)
        REGISTRY.pop("zz_test", None)


# ----------------------------------------------------------------------------- dashboard
def test_dashboard_aggregates_and_isolates(client, history_site):
    h = history_site["h"]
    d = client.get("/api/qrm/dashboard", headers=h).json()
    assert d["sites"] == 1 and d["health_score"] == 82.0 and d["monitored_pages"] == 3
    assert d["issues_by_severity"]["critical"] + d["issues_by_severity"]["high"] + d["issues_by_severity"]["medium"] + d["issues_by_severity"]["low"] == 3
    assert [t["score"] for t in d["trend"]] == [70.0, 82.0] and d["per_site"][0]["score_change"] == 12.0
    assert set(d["recommendations"]["by_status"]) == set(agent.STATUSES) and d["recent_audits"][0]["score"] == 82.0
    empty = client.get("/api/qrm/dashboard", headers=new_user(client, "qrm-empty@example.com")).json()
    assert empty["sites"] == 0 and empty["health_score"] is None and empty["trend"] == [] and empty["recent_audits"] == []


def test_new_endpoints_require_authentication(client):
    for path in ("/api/qrm/dashboard", "/api/plugins", "/api/comparison/options", "/api/ai/providers"):
        assert client.get(path).status_code == 401


# ----------------------------------------------------------------------------- actionable recommendations
def _recs(client, auth, sid, **params):
    return client.get(f"/api/sites/{sid}/recommendations", headers=auth, params={"per_page": 200, **params}).json()


def test_recommendations_carry_a_concrete_action(client, auth, crawled):
    sid = crawled["site"]["id"]
    lst = _recs(client, auth, sid)
    for it in lst["items"]:
        a = it["action"]
        assert a["location"] and a["finding_type"] in ("confirmed", "potential", "applied")
        assert "not a guaranteed ranking" in a["expected_benefit"] or it["source"] != "audit"
        assert a["can_publish_automatically"] is False
    by = {(i["rule_id"], i["url"].rsplit("/", 1)[-1]): i for i in lst["items"]}
    dup = by[("title_duplicate", "dup-a")]["action"]
    assert dup["element"] == "title" and dup["location"] == "Title tag" and dup["current"] == "Exactly the same title on two pages"
    assert dup["drafting"] == "ai" and dup["suggested"] is None  # text is never invented here: the AI optimizer drafts it for review
    missing = next(i for i in lst["items"] if i["rule_id"] == "title_missing")["action"]
    assert missing["current"] == "(missing)"
    redirect = next(i for i in lst["items"] if i["rule_id"] == "link_to_redirect")["action"]
    assert redirect["drafting"] == "rule" and redirect["pairs"] and all(p["suggested"].endswith("/about") for p in redirect["pairs"])
    broken = next(i for i in lst["items"] if i["rule_id"] == "broken_internal_link")["action"]
    assert broken["suggested"] is None and broken["pairs"] and "No replacement can be derived" in broken["note"]
    # groups: confirmed issues, potential issues and applied improvements partition the list
    g = lst["by_group"]
    assert g["confirmed"] + g["potential"] + g["applied"] == lst["total"] and g["confirmed"] > 0
    pot = _recs(client, auth, sid, group="potential")["items"]
    assert all(i["action"]["finding_type"] == "potential" for i in pot)
    assert all(i["action"]["finding_type"] == "confirmed" for i in _recs(client, auth, sid, group="confirmed")["items"])
    csv = client.get(f"/api/sites/{sid}/recommendations/export", headers=auth).text
    assert "current_version" in csv and "suggested_version" in csv and "finding_type" in csv


def test_rule_based_change_goes_through_approval_and_is_never_assumed_applied(client, auth, crawled):
    sid = crawled["site"]["id"]
    rec = next(i for i in _recs(client, auth, sid)["items"] if i["rule_id"] == "link_to_redirect")
    other = new_user(client, "qrm-other@example.com")
    assert client.post(f"/api/recommendations/{rec['id']}/draft-change", headers=other, json={}).status_code == 404
    r = client.post(f"/api/recommendations/{rec['id']}/draft-change", headers=auth, json={})
    assert r.status_code == 200, r.text
    ch, after = r.json()["change"], r.json()["recommendation"]
    assert ch["status"] == "suggested" and ch["source"] == "rule" and ch["proposed_value"].endswith("/about")
    assert ch["original_value"] == rec["action"]["current"] and ch["can_publish_automatically"] is False
    assert after["status"] == "in_progress" and after["action"]["change"]["id"] == ch["id"]  # suggested, not applied
    assert client.post(f"/api/changes/{ch['id']}/status", headers=auth, json={"to": "applied"}).status_code == 422  # must be approved first
    assert client.post(f"/api/changes/{ch['id']}/status", headers=auth, json={"to": "approved"}).json()["status"] == "approved"
    assert next(i for i in _recs(client, auth, sid)["items"] if i["id"] == rec["id"])["status"] == "in_progress"  # approval is not publishing
    done = client.post(f"/api/changes/{ch['id']}/status", headers=auth, json={"to": "applied", "note": "published in CMS"})
    assert done.status_code == 200 and done.json()["applied_via"] == "manual"
    now = next(i for i in _recs(client, auth, sid)["items"] if i["id"] == rec["id"])
    assert now["status"] == "applied" and now["verification"] == "awaiting_recrawl" and now["action"]["finding_type"] == "applied"


def test_no_change_is_invented_when_data_does_not_determine_it(client, auth, crawled):
    sid = crawled["site"]["id"]
    rec = next(i for i in _recs(client, auth, sid)["items"] if i["rule_id"] == "broken_internal_link")
    r = client.post(f"/api/recommendations/{rec['id']}/draft-change", headers=auth, json={})
    assert r.status_code == 422 and "No exact replacement" in r.json()["detail"]


def test_ai_drafts_a_text_change_for_review(client, auth, crawled, monkeypatch):
    sid = crawled["site"]["id"]
    seen = []

    def handler(req: httpx.Request):
        seen.append(json.loads(req.content))
        body = json.dumps({"variations": [{"text": "Duplicate page A: what this fixture page covers", "rationale": "unique"},
                                          {"text": "Fixture page A explained in one clear title", "rationale": "clear"}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": body}, "finish_reason": "stop"}]})

    monkeypatch.setattr(ai_prov, "make_client", lambda t: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=t))
    client.put("/api/ai/providers/groq", headers=auth, json={"api_key": "gsk_test0123456789abcdefghij"})
    client.put("/api/ai/routes", headers=auth, json={"default": {"provider": "groq"}})
    try:
        rec = next(i for i in _recs(client, auth, sid)["items"] if i["rule_id"] == "title_duplicate" and i["url"].endswith("/dup-a"))
        r = client.post(f"/api/recommendations/{rec['id']}/draft-change", headers=auth, json={"variations": 2})
        assert r.status_code == 200, r.text
        ch = r.json()["change"]
        assert ch["source"] == "ai" and ch["status"] == "suggested" and len(ch["variations"]) == 2
        assert ch["original_value"] == "Exactly the same title on two pages" and ch["proposed_value"].startswith("Duplicate page A")
        assert "Duplicate title" in seen[0]["messages"][-1]["content"]  # the finding is given to the optimizer
        ai_group = _recs(client, auth, sid, group="ai")["items"]
        assert rec["id"] in [i["id"] for i in ai_group]
        sugg = client.post(f"/api/recommendations/{rec['id']}/ai-suggest", headers=auth)
        prompt = seen[-1]["messages"][-1]["content"]
        assert sugg.status_code == 200 and "Never write generic advice" in prompt and "Suggested version:" in prompt and "ga4" in prompt
    finally:
        client.put("/api/ai/routes", headers=auth, json={})
        client.delete("/api/ai/providers/groq", headers=auth)
