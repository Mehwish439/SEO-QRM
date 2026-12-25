"""AI optimisation: opportunities from measured data, approval workflow, AI variations, internal links and measurement."""
from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from sqlalchemy import delete, select

from app.db import session_scope
from app.integrations import ai
from app.models import GscRow, OptAuditLog, OptChange, OptOpportunity
from app.optimization import optimizer, results

H = {"Content-Type": "application/json"}


def _other_user(client) -> dict:
    r = client.post("/api/auth/register", json={"email": "opt-other@example.com", "password": "another password 123"})
    if r.status_code == 409:
        r = client.post("/api/auth/login", json={"email": "opt-other@example.com", "password": "another password 123"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _gsc(site_id: int, rows: list[tuple]) -> None:
    """rows: (day, query, page, clicks, impressions, position)"""
    with session_scope() as db:
        for day, q, p, c, i, pos in rows:
            db.add(GscRow(site_id=site_id, dataset="query_page", day=day, query=q, page=p, clicks=c, impressions=i, position=pos, source="api"))


def _clear(site_id: int) -> None:
    with session_scope() as db:
        db.execute(delete(GscRow).where(GscRow.site_id == site_id))
        db.execute(delete(OptChange).where(OptChange.site_id == site_id))
        db.execute(delete(OptOpportunity).where(OptOpportunity.site_id == site_id))


@pytest.fixture
def site(client, auth, crawled):
    sid = crawled["site"]["id"]
    _clear(sid)
    yield {"id": sid, "base": crawled["base"]}
    _clear(sid)


def _detect(client, auth, sid):
    r = client.post(f"/api/sites/{sid}/opportunities/detect", headers=auth)
    assert r.status_code == 200, r.text
    return r.json()


def _opps(client, auth, sid, **params):
    return client.get(f"/api/sites/{sid}/opportunities", headers=auth, params={"per_page": 500, **params}).json()["items"]


# ----------------------------------------------------------------------------- opportunities
def test_crawl_only_detection_reports_unavailable_sources_and_cites_evidence(client, auth, site):
    out = _detect(client, auth, site["id"])
    assert "No dated Search Console data" in out["not_evaluated"]["striking_distance"]
    assert {"title", "headings", "thin_content"} <= set(out["evaluated"])
    items = _opps(client, auth, site["id"])
    types = {o["type"] for o in items}
    assert {"title", "headings", "thin_content"} <= types
    assert not types & {"striking_distance", "low_ctr", "declining_page", "cannibalization"}  # no GSC data, nothing invented
    for o in items:
        assert 0 <= o["priority"] <= 100 and o["impact"] in ("low", "medium", "high") and o["confidence"] in ("low", "medium", "high")
        assert o["evidence"] and all(e["source"] and e["kind"] in ("measured", "estimate") for e in o["evidence"])
        assert o["impact_basis"] and o["confidence_reason"]
    thin = next(o for o in items if o["type"] == "thin_content" and o["url"].endswith("/thin"))
    assert any(e["label"] == "Word count" for e in thin["evidence"])
    # /noindex is listed in the fixture sitemap, so the conflict is flagged, as a high-impact (manual only) change
    ni = next(o for o in items if o["type"] == "indexability_risk" and o["url"].endswith("/noindex"))
    assert ni["high_impact_change"] is True and any(e["label"] == "Listed in the XML sitemap" for e in ni["evidence"])
    # canonicalised pages that are neither in the sitemap nor visible in search are left alone (it may be deliberate)
    assert not any(o["type"] == "indexability_risk" and o["url"].endswith("/canonicalised") for o in items)


def test_gsc_opportunities_use_stored_rows_and_resolve_when_gone(client, auth, site):
    sid, base = site["id"], site["base"]
    end = date(2026, 11, 30)
    rows = []
    for d in range(56):
        day = end - timedelta(days=d)
        cur = d < 28
        rows.append((day, "fixture company about", f"{base}/about", 0 if cur else 0, 10, 8.0))  # 280 impressions, position 8, 0 clicks
        rows.append((day, "thin fixture page", f"{base}/thin", 0.2 if cur else 1.5, 20, 3.0))  # clicks fall from ~42 to ~6
    _gsc(sid, rows)
    out = _detect(client, auth, sid)
    assert out["not_evaluated"] == {} and out["sources"]["gsc"]["two_windows"] is True
    items = _opps(client, auth, sid)
    sd = next(o for o in items if o["type"] == "striking_distance")
    assert sd["query"] == "fixture company about" and sd["url"].endswith("/about")
    ev = {e["label"]: e for e in sd["evidence"]}
    assert ev["Impressions (28 days)"]["value"] == 280 and ev["Average position"]["value"] == 8.0
    assert ev["Extra clicks per 28 days if it reached position 3"]["kind"] == "estimate"
    dec = next(o for o in items if o["type"] == "declining_page")
    assert dec["url"].endswith("/thin")
    assert any(e["label"] == "Whole-site clicks change, same periods" for e in dec["evidence"])
    # the whole site fell with this page (it is the only page with clicks), so confidence is low
    assert dec["confidence"] == "low" and "whole site" in dec["confidence_reason"]

    again = _detect(client, auth, sid)
    assert again["new"] == 0 and again["resolved"] == 0

    with session_scope() as db:
        db.execute(delete(GscRow).where(GscRow.site_id == sid, GscRow.query == "fixture company about"))
    out = _detect(client, auth, sid)
    assert out["resolved"] >= 1
    assert client.get(f"/api/opportunities/{sd['id']}", headers=auth).json()["status"] == "resolved"

    # with no GSC data at all, GSC opportunities are not resolved: they were not evaluated
    with session_scope() as db:
        db.execute(delete(GscRow).where(GscRow.site_id == sid))
    _detect(client, auth, sid)
    assert client.get(f"/api/opportunities/{dec['id']}", headers=auth).json()["status"] == "open"


def test_dismiss_and_ownership(client, auth, site):
    _detect(client, auth, site["id"])
    o = _opps(client, auth, site["id"])[0]
    other = _other_user(client)
    assert client.get(f"/api/opportunities/{o['id']}", headers=other).status_code == 404
    assert client.patch(f"/api/opportunities/{o['id']}", headers=other, json={"status": "dismissed"}).status_code == 404
    assert client.get(f"/api/sites/{site['id']}/opportunities", headers=other).status_code == 404
    assert client.post(f"/api/sites/{site['id']}/opportunities/detect", headers=other).status_code == 404
    r = client.patch(f"/api/opportunities/{o['id']}", headers=auth, json={"status": "dismissed", "note": "not relevant"})
    assert r.status_code == 200 and r.json()["status"] == "dismissed"
    assert client.patch(f"/api/opportunities/{o['id']}", headers=auth, json={"status": "resolved"}).status_code == 422
    _detect(client, auth, site["id"])  # a dismissed opportunity stays dismissed when detected again
    assert client.get(f"/api/opportunities/{o['id']}", headers=auth).json()["status"] == "dismissed"
    log = client.get(f"/api/sites/{site['id']}/optimization/log", headers=auth).json()["items"]
    assert any(r["entity_id"] == o["id"] and r["to_status"] == "dismissed" and r["note"] == "not relevant" for r in log)


# ----------------------------------------------------------------------------- AI optimizer
def _fake_ai(monkeypatch, payload, seen=None):
    async def fake(cfg, prompt, system=ai.SYSTEM_PROMPT, max_tokens=2048):
        if seen is not None:
            seen.append(prompt)
        return payload if isinstance(payload, str) else "```json\n" + json.dumps(payload) + "\n```"
    monkeypatch.setattr(ai, "complete", fake)
    from app.ai_providers import manager
    monkeypatch.setattr(manager, "resolve", lambda db, user, task, provider=None, model=None: {"provider": "fake", "model": "m1"})


def test_optimizer_creates_suggested_change_with_measured_variations(client, auth, site, monkeypatch):
    _detect(client, auth, site["id"])
    opp = next(o for o in _opps(client, auth, site["id"]) if o["type"] == "title")
    seen: list[str] = []
    _fake_ai(monkeypatch, {"variations": [{"text": "Fixture Company Page Title That Is Clear | Fixture", "rationale": "r1"},
                                          {"text": "Short", "rationale": "r2"},
                                          {"text": "Fixture Company Page Title That Is Clear | Fixture", "rationale": "dup"}]}, seen)
    r = client.post(f"/api/opportunities/{opp['id']}/optimize", headers=auth, json={"element": "title", "target_query": "fixture company"})
    assert r.status_code == 200, r.text
    ch = r.json()
    assert ch["status"] == "suggested" and ch["can_publish_automatically"] is False and ch["ai_provider"] == "fake:m1"
    assert [v["label"] for v in ch["variations"]] == ["A", "B"]  # the duplicate was dropped
    a, b = ch["variations"]
    assert a["selected"] and ch["proposed_value"] == a["value"]
    assert a["metrics"]["characters"] == len(a["value"]) and a["metrics"]["within_recommended"] is True
    assert b["metrics"]["within_recommended"] is False and a["metrics"]["query_words_covered"] == "2/2"
    assert a["metrics"]["numbers_not_in_page_data"] == []
    assert "Rules: use only facts present in DATA" in seen[0] and opp["url"] in seen[0]

    full = client.post(f"/api/changes/{ch['id']}/select-variation", headers=auth, json={"variation_id": b["id"]}).json()
    assert full["proposed_value"] == "Short" and [v["selected"] for v in full["variations"]] == [False, True]
    kinds = [v["kind"] for v in full["versions"]]
    assert kinds[0] == "original" and kinds.count("proposed") == 2
    full = client.patch(f"/api/changes/{ch['id']}", headers=auth, json={"proposed_value": "Edited title for the fixture page"}).json()
    assert full["proposed_value"] == "Edited title for the fixture page" and full["details"]["edited_by_user"] is True
    other = _other_user(client)
    assert client.get(f"/api/changes/{ch['id']}", headers=other).status_code == 404
    assert client.post(f"/api/changes/{ch['id']}/status", headers=other, json={"to": "approved"}).status_code == 404


def test_unparseable_ai_output_saves_nothing(client, auth, site, monkeypatch):
    _fake_ai(monkeypatch, "Sure! Here are some titles: 1. A 2. B")
    before = client.get(f"/api/sites/{site['id']}/changes", headers=auth).json()["total"]
    r = client.post(f"/api/sites/{site['id']}/optimize", headers=auth, json={"element": "title", "url": site["base"] + "/about"})
    assert r.status_code == 502 and "nothing was saved" in r.json()["detail"]
    assert client.get(f"/api/sites/{site['id']}/changes", headers=auth).json()["total"] == before
    assert client.post(f"/api/sites/{site['id']}/optimize", headers=auth, json={"element": "canonical", "url": site["base"] + "/about"}).status_code == 422


def test_optimization_tasks_do_not_run_from_the_generic_ai_page(client, auth, crawled):
    r = client.post("/api/ai/run", headers=auth, json={"task": "page_optimizer", "crawl_id": crawled["crawl_id"]})
    assert r.status_code == 400 and "AI Optimization" in r.json()["detail"]


# ----------------------------------------------------------------------------- workflow
def _manual(client, auth, sid, url, element="title", value="A better title for this page here"):
    r = client.post(f"/api/sites/{sid}/changes", headers=auth, json={"url": url, "element": element, "proposed_value": value})
    assert r.status_code == 201, r.text
    return r.json()


def _status(client, auth, cid, to, **kw):
    return client.post(f"/api/changes/{cid}/status", headers=auth, json={"to": to, **kw})


def test_approval_workflow_rules(client, auth, site):
    sid, url = site["id"], site["base"] + "/about"
    ch = _manual(client, auth, sid, url)
    assert ch["original_value"]  # read from the crawl
    ctx = client.get(f"/api/changes/{ch['id']}", headers=auth).json()["page_context"]
    assert ctx["title"] == ch["original_value"] and "meta_description" in ctx
    assert _status(client, auth, ch["id"], "applied").status_code == 422  # must be approved first
    assert _status(client, auth, ch["id"], "successful").status_code == 422  # only the measurement sets it
    assert _status(client, auth, ch["id"], "under_review").status_code == 200
    assert _status(client, auth, ch["id"], "approved").status_code == 200
    assert client.patch(f"/api/changes/{ch['id']}", headers=auth, json={"proposed_value": "late edit"}).status_code == 422
    assert _status(client, auth, ch["id"], "applied", applied_on="2999-01-01").status_code == 422
    r = _status(client, auth, ch["id"], "applied", applied_on="2026-11-01")
    assert r.status_code == 200, r.text
    full = r.json()
    assert full["status"] == "applied" and full["applied_via"] == "manual" and full["applied_at"].startswith("2026-11-01")
    assert "page" in full["baseline"]
    assert [v["kind"] for v in full["versions"]][-1] == "applied"
    assert [(x["from_status"], x["to_status"]) for x in full["log"] if x["action"] == "status"] == \
        [("suggested", "under_review"), ("under_review", "approved"), ("approved", "applied")]
    r = _status(client, auth, ch["id"], "reverted", note="CTR dropped")
    assert r.json()["status"] == "reverted" and r.json()["versions"][-1]["kind"] == "reverted"
    assert r.json()["versions"][-1]["value"] == ch["original_value"]

    canon = _manual(client, auth, sid, url, element="canonical", value=site["base"] + "/")
    assert canon["high_impact"] is True
    r = _status(client, auth, canon["id"], "approved")
    assert r.status_code == 422 and "explicit confirmation" in r.json()["detail"]
    assert _status(client, auth, canon["id"], "approved", confirm_high_impact=True).status_code == 200
    assert _status(client, auth, canon["id"], "rejected").json()["status"] == "rejected"
    assert _status(client, auth, canon["id"], "suggested").json()["status"] == "suggested"


# ----------------------------------------------------------------------------- measurement
def test_measurement_adjusts_for_site_trend_and_never_declares_a_winner_without_data(client, auth, site):
    sid, base = site["id"], site["base"]
    applied = date(2026, 10, 1)
    rows = []
    for d in range(1, 91):
        for day, after in ((applied - timedelta(days=d), False), (applied + timedelta(days=d), True)):
            rows.append((day, "about fixture", f"{base}/about", 4 if after else 1, 40, 6.0))  # page clicks x4
            rows.append((day, "home fixture", f"{base}/", 5, 50, 2.0))  # rest of the site flat
            rows.append((day, "thin", f"{base}/thin", 0, 1, 30.0))  # too little data
    _gsc(sid, rows)
    good = _manual(client, auth, sid, f"{base}/about")
    weak = _manual(client, auth, sid, f"{base}/thin")
    for c in (good, weak):
        _status(client, auth, c["id"], "approved")
        assert _status(client, auth, c["id"], "applied", applied_on=applied.isoformat()).status_code == 200
    assert client.post(f"/api/sites/{sid}/changes/measure", headers=auth).json()["changes_measured"] == 2
    g = client.get(f"/api/changes/{good['id']}", headers=auth).json()
    assert g["status"] == "successful"
    m28 = next(m for m in g["measurements"] if m["window_days"] == 28)
    assert m28["verdict"] == "improved" and m28["before"]["clicks"] == 28 and m28["after"]["clicks"] == 112
    a = m28["before"]["assessment"]
    assert a["metric"] == "clicks" and a["ci95"][0] > 0
    assert any(c["kind"] == "not_tracked" for c in m28["confounders"])
    w = client.get(f"/api/changes/{weak['id']}", headers=auth).json()
    assert w["status"] == "monitoring"  # no verdict without enough data
    assert {m["verdict"] for m in w["measurements"]} == {"insufficient_data"}

    late = _manual(client, auth, sid, f"{base}/about", value="Another wording for the about page")
    _status(client, auth, late["id"], "approved")
    _status(client, auth, late["id"], "applied", applied_on=(applied + timedelta(days=70)).isoformat())
    client.post(f"/api/sites/{sid}/changes/measure", headers=auth)
    lt = client.get(f"/api/changes/{late['id']}", headers=auth).json()
    by = {m["window_days"]: m for m in lt["measurements"]}
    assert by[7]["status"] == "measured" and by[28]["status"] == "waiting" and by[90]["status"] == "waiting"
    assert lt["status"] == "monitoring"
    # the first change's 90-day window now contains another change to the same page: reported as a confounder
    g90 = next(m for m in client.get(f"/api/changes/{good['id']}", headers=auth).json()["measurements"] if m["window_days"] == 90)
    assert any(c["kind"] == "other_change" and f"#{late['id']}" in c["detail"] for c in g90["confounders"])


def test_ratio_interval():
    rel, lo, hi = results.ratio_interval(100, 200, 1000, 1000)
    assert rel == pytest.approx(2.0) and lo < 2 < hi and lo > 1
    assert results.ratio_interval(0, 10, 10, 10) is None


# ----------------------------------------------------------------------------- internal links
def test_paragraphs_skip_navigation_and_keep_links():
    html = (b"<html><body><nav><p>Fixture company about us in the navigation menu here</p></nav><main>"
            b"<p>We are a fixture company about testing software and we write many words here.</p>"
            b"<p>Short one.</p><p>Read <a href='/about'>about us</a> for more fixture company about details today.</p></main>"
            b"<footer><p>Fixture company about footer text that is long enough to count</p></footer></body></html>")
    paras = optimizer.paragraphs_from_html(html, "http://x.test/page")
    assert [p["text"][:10] for p in paras] == ["We are a f", "Read about"]
    assert paras[1]["linked_urls"] == ["http://x.test/about"]
    menu = (b"<html><body><ul><li><a href='/a'>Website Design</a><a href='/b'>Website Redesign</a><a href='/c'>Website Maintenance Services</a>"
            b"<a href='/d'>Content Management System</a></li></ul><p>" + b"Our agency plans, builds and maintains fast websites for growing companies. " * 3
            + b"</p></body></html>")
    paras = optimizer.paragraphs_from_html(menu, "http://x.test/")
    assert len(paras) == 1 and paras[0]["text"].startswith("Our agency")  # a menu without <nav> is still not a paragraph
    assert optimizer.first_intro(paras) == paras[0]["text"]


def test_internal_link_suggestions_quote_the_exact_paragraph(client, auth, site, monkeypatch):
    sid, base = site["id"], site["base"]
    _gsc(sid, [(date(2026, 11, 30), "about fixture", f"{base}/about", 0, 40, 9.0)])
    # find a page whose stored text contains the phrase, then serve a paragraph with it
    with session_scope() as db:
        from app.models import Crawl, Page
        # this site's newest crawl: other tests share the fixture server's URL on their own sites
        crawl_id = db.scalar(select(Page.crawl_id).join(Crawl, Crawl.id == Page.crawl_id)
                             .where(Crawl.site_id == sid, Page.url.like(f"{base}%")).order_by(Page.crawl_id.desc()))
        page = db.scalar(select(Page).where(Page.crawl_id == crawl_id, Page.url == f"{base}/thin"))
        page.text = (page.text or "") + " about fixture"
    para = "Our team wrote this about fixture guide so readers learn the basics quickly."

    async def fake_fetch(url):
        if url.endswith("/thin"):
            return [{"text": para, "linked_urls": [], "linked_text": ""}]
        return [{"text": "Nothing relevant on this page at all, only filler words.", "linked_urls": [], "linked_text": ""}]

    monkeypatch.setattr(optimizer, "fetch_paragraphs", fake_fetch)
    r = client.post(f"/api/sites/{sid}/internal-links/suggest", headers=auth, json={"target_url": f"{base}/about"})
    assert r.status_code == 200, r.text
    out = r.json()
    made = [c for c in out["created"] if c["url"].endswith("/thin")]
    assert len(made) == 1
    c = made[0]
    assert c["element"] == "internal_link" and c["original_value"] == para and c["status"] == "suggested"
    assert c["details"]["anchor"] == "about fixture" and c["details"]["target_url"].endswith("/about")
    assert c["proposed_value"] == para.replace("about fixture", f'<a href="{base}/about">about fixture</a>')
    again = client.post(f"/api/sites/{sid}/internal-links/suggest", headers=auth, json={"target_url": f"{base}/about"}).json()
    assert not [x for x in again["created"] if x["url"].endswith("/thin")]  # not suggested twice
    with session_scope() as db:
        assert db.scalar(select(OptAuditLog).where(OptAuditLog.entity == "change", OptAuditLog.entity_id == c["id"])) is not None


def test_variations_that_only_restate_the_current_text_are_dropped(client, auth, site, monkeypatch):
    url = site["base"] + "/about"
    with session_scope() as db:
        from app.models import Site
        page = optimizer.latest_page(db, db.get(Site, site["id"]), url)
        title = page.title
    same = title.replace(" - ", " | ") if " - " in title else title.upper()
    _fake_ai(monkeypatch, {"variations": [{"text": same, "rationale": "x"}, {"text": f" {title} ", "rationale": "y"}]})
    r = client.post(f"/api/sites/{site['id']}/optimize", headers=auth, json={"element": "title", "url": url})
    assert r.status_code == 502 and "differs from the current value" in r.json()["detail"]
    _fake_ai(monkeypatch, {"variations": [{"text": title, "rationale": "x"}, {"text": "A Genuinely Different Title For The About Page", "rationale": "y"}]})
    r = client.post(f"/api/sites/{site['id']}/optimize", headers=auth, json={"element": "title", "url": url})
    assert r.status_code == 200 and [v["value"] for v in r.json()["variations"]] == ["A Genuinely Different Title For The About Page"]


def test_suggested_element_avoids_rewriting_a_title_that_already_covers_the_query():
    class P:
        title = "Chicago PPC Management Services | Brand"
    assert optimizer.suggest_element("striking_distance", P(), "ppc management chicago") == "intro"
    assert optimizer.suggest_element("striking_distance", P(), "google ads agency") == "title"
    assert optimizer.suggest_element("meta_description", P(), None) == "meta_description"
    assert optimizer.suggest_element("headings", None, None) == "h1"


def test_numbers_the_page_does_not_contain_are_flagged():
    g = "we saw a 25% increase in online sales. Founded in 2015. Plans from $499."
    assert optimizer.unsupported_numbers("A 25% lift since 2015 for $499, support 24/7", g) == []
    assert optimizer.unsupported_numbers("A 40% lift, 3x ROI, 10,000 clients", g) == ["40%", "3x", "10,000"]


def test_ai_link_pass_only_accepts_anchors_copied_from_the_paragraph(client, auth, site, monkeypatch):
    sid, base = site["id"], site["base"]
    _gsc(sid, [(date(2026, 11, 30), "about fixture", f"{base}/about", 0, 40, 9.0)])
    para = "This fixture text explains the testing tools we use for websites, with enough words to count as a paragraph."

    async def fake_fetch(url):
        return [{"text": para, "tag": "p", "linked_urls": [], "linked_text": ""}]

    monkeypatch.setattr(optimizer, "fetch_paragraphs", fake_fetch)
    _fake_ai(monkeypatch, {"links": [{"i": 0, "anchor": "fixture text", "reason": "explains the fixture"},
                                     {"i": 0, "anchor": "invented anchor words", "reason": "not in the paragraph"},
                                     {"i": 99, "anchor": "fixture", "reason": "bad index"}]})
    r = client.post(f"/api/sites/{sid}/internal-links/suggest", headers=auth, json={"target_url": f"{base}/about", "max_sources": 3})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ai_used"] is True and out["ai_provider"] == "fake:m1" and out["checked_pages"] >= 1
    assert len(out["created"]) == 1
    c = out["created"][0]
    assert c["source"] == "ai" and c["details"]["anchor"] == "fixture text" and c["original_value"] == para
    assert c["details"]["anchor_verified_in_paragraph"] is True
    assert {x["reason"] for x in out["ai_rejected"]} == {"not a verbatim excerpt of the paragraph", "invalid paragraph or anchor length"}
    # without AI the same request only reports that nothing exact was found
    r = client.post(f"/api/sites/{sid}/internal-links/suggest", headers=auth, json={"target_url": f"{base}/about", "use_ai": False})
    assert r.json()["created"] == [] and r.json()["ai_used"] is False
