"""Site Health v2 end to end on the fixture website: original records are immutable, re-checks append adjustments, legacy crawls stay
legacy, v1 and v2 are never compared directly, and competitor crawls behave exactly as before (legacy v1 only)."""
from __future__ import annotations

import copy
import csv
import io
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.audit import site_health as sh
from app.audit.analysis import rescore, score_pages
from app.crawler.linkstatus import CONFIRMED
from app.db import session_scope
from app.models import Alert, Crawl, Issue, Link, Page, utcnow
from tests.conftest import wait_for_job

CRAWL_CFG = {"max_urls": 60, "delay_ms": 0, "concurrency": 8, "exclude_patterns": ["/big/", "/slow"]}


def _stats(crawl_id):
    with session_scope() as db:
        c = db.get(Crawl, crawl_id)
        return copy.deepcopy(c.stats or {}), c.score


def _legacy_crawl(site_id, score, finished_at, competitor_id=None):
    """A crawl as stored before Site Health v2: v1 score, no site_health block."""
    with session_scope() as db:
        c = Crawl(site_id=site_id, competitor_id=competitor_id, status="completed", start_url="x", score=score, pages_crawled=2,
                  finished_at=finished_at, stats={"issues_by_severity": {"critical": 0, "high": 1, "medium": 0, "low": 0},
                                                  "issues_by_rule": {"title_missing": 1}, "total_urls": 2, "indexable_pages": 2, "links": {"broken_internal": 0}})
        db.add(c)
        db.flush()
        p1 = Page(crawl_id=c.id, url="https://legacy.test/a", status_code=200, is_html=True, indexable=True, score=90.0, issue_count=1, data={})
        p2 = Page(crawl_id=c.id, url="https://legacy.test/b", status_code=200, is_html=True, indexable=True, score=100.0, issue_count=0, data={})
        db.add_all([p1, p2])
        db.flush()
        db.add(Issue(crawl_id=c.id, page_id=p1.id, url=p1.url, rule_id="title_missing", severity="high", category="content", details={}))
        return c.id


@pytest.fixture(scope="module")
def health_site(client, auth, fixture_site):
    r = client.post("/api/sites", headers=auth, json={"name": "Health v2", "url": fixture_site.url + "/"})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    legacy_id = _legacy_crawl(sid, 99.9, utcnow() - timedelta(days=3))
    mon = client.post(f"/api/sites/{sid}/monitors", headers=auth, json={"kind": "audit", "config": {"crawl": CRAWL_CFG}}).json()
    job = wait_for_job(client, auth, client.post(f"/api/monitors/{mon['id']}/run", headers=auth).json()["job_id"])
    assert job["status"] == "completed", job
    crawls = client.get(f"/api/sites/{sid}/crawls", headers=auth).json()
    own_id = crawls[0]["id"]
    port = fixture_site.url.rsplit(":", 1)[1]
    comp = client.post(f"/api/sites/{sid}/competitors", headers=auth, json={"name": "Rival", "url": f"http://localhost:{port}/big/0"}).json()
    r = client.post(f"/api/sites/{sid}/competitors/{comp['id']}/crawl", headers=auth, json={"max_urls": 25, "delay_ms": 0})
    assert wait_for_job(client, auth, r.json()["job_id"])["status"] == "completed"
    with session_scope() as db:
        comp_crawl = db.scalar(select(Crawl.id).where(Crawl.competitor_id == comp["id"]).order_by(Crawl.id.desc()))
    return {"sid": sid, "own": own_id, "legacy": legacy_id, "monitor": mon["id"], "competitor": comp["id"], "comp_crawl": comp_crawl}


def _broken_link(crawl_id):
    with session_scope() as db:
        return db.scalar(select(Link.target_url).where(Link.crawl_id == crawl_id, Link.category.in_(sorted(CONFIRMED))).order_by(Link.target_url))


# ----------------------------------------------------------------------------- a completed own crawl
def test_own_crawl_stores_v2_alongside_unchanged_v1(client, auth, health_site):
    stats, v1 = _stats(health_site["own"])
    block = stats["site_health"]
    assert block["version"] == 2 and block["label"] == "Site Health v2" and block["adjustments"] == []
    orig = block["original"]
    assert orig["legacy_v1_score"] == v1 and block["current"] == orig
    for key in ("weights", "coverage", "sitemap", "counts", "deductions", "notices", "not_verified", "related", "scored_pages", "computed_at"):
        assert key in orig
    with session_scope() as db:  # v1 is still exactly what the v1 code computes from the same issues
        pages = db.execute(select(Page.id, Page.is_html, Page.status_code, Page.blocked_by_robots, Page.in_sitemap, Page.found_via,
                                  Page.indexability_reason).where(Page.crawl_id == health_site["own"])).all()
        v1_again = score_pages(db, health_site["own"], pages)[0]
        db.rollback()
    assert v1_again == v1
    cov = orig["coverage"]
    assert cov["assessed"] + cov["blocked"] + cov["unverified"] + cov["restricted"] + cov["failed"] == cov["discovered"]
    api = client.get(f"/api/crawls/{health_site['own']}", headers=auth).json()
    assert api["score"] == v1 and api["health"]["score"] == orig["score"] and api["health"]["version"] == 2 and api["health"]["legacy"] is False


def test_page_scores_follow_the_v2_formula(client, auth, health_site):
    stats, _ = _stats(health_site["own"])
    with session_scope() as db:
        rows = db.execute(select(Page.id, Page.score).where(Page.crawl_id == health_site["own"])).all()
        pages, issues = sh._load(db, health_site["own"])
    _, expected = sh.compute(pages, issues, limit_reached=bool(stats.get("limit_reached")), sitemap=stats.get("sitemap"))
    assert {pid: sc for pid, sc in rows} == expected
    assert any(sc is not None and sc < 100 for _, sc in rows)


def test_issues_endpoint_explains_the_score(client, auth, health_site):
    d = client.get(f"/api/crawls/{health_site['own']}/issues", headers=auth).json()
    h = d["site_health"]
    cur = h["detail"]["current"]
    assert h["summary"]["score"] == cur["score"] and h["formula"].startswith("Site Health v2")
    assert cur["score"] == round(max(0.0, 100 - sum(x["points"] for x in cur["deductions"])), 1)
    assert all(g["tier"] in ("error", "warning", "notice", "not_verified") for g in d["groups"])
    assert h["previous"]["id"] == health_site["legacy"] and h["previous"]["legacy"] is True
    assert h["change"]["formula_changed"] is True and h["change"]["change"] is None


# ----------------------------------------------------------------------------- re-checks on an own crawl
def test_false_positive_and_withdraw_on_own_crawl_append_adjustments(client, auth, health_site):
    cid = health_site["own"]
    url = _broken_link(cid)
    assert url, "the fixture site has confirmed broken links"
    before, v1_before = _stats(cid)
    original = copy.deepcopy(before["site_health"]["original"])
    r = client.post(f"/api/crawls/{cid}/links/false-positive", headers=auth, json={"url": url, "note": "checked by hand"})
    assert r.status_code == 200, r.text
    assert r.json()["site_health"]["adjusted"] is True and r.json()["site_score"] is not None
    mid, _ = _stats(cid)
    r = client.post(f"/api/crawls/{cid}/links/false-positive/withdraw", headers=auth, json={"url": url, "note": "changed my mind"})
    assert r.status_code == 200, r.text
    after, v1_after = _stats(cid)
    block = after["site_health"]
    assert block["original"] == original  # never rewritten
    adj = block["adjustments"]
    assert [a["reason"] for a in adj] == ["marked false positive", "false positive withdrawn"] and all(a["url"] == url for a in adj)
    assert adj[0]["v2_before"] == original["score"] and adj[0]["v2_after"] == mid["site_health"]["current"]["score"]
    assert adj[1]["v2_after"] == block["current"]["score"] and adj[0]["v1_before"] == v1_before and adj[1]["v1_after"] == v1_after
    assert adj[0]["user_id"] is not None and adj[0]["at"]
    assert block["current"]["score"] == original["score"] and v1_after == v1_before  # withdrawing restores the measured state
    h = client.get(f"/api/crawls/{cid}", headers=auth).json()["health"]
    assert h["adjusted"] is True and h["adjustments"] == 2 and h["original_score"] == original["score"] and h["provenance"] == "adjusted"
    assert "legacy_snapshot" not in after


# ----------------------------------------------------------------------------- competitor crawls are untouched
def test_competitor_crawl_has_only_the_legacy_score(client, auth, health_site):
    stats, v1 = _stats(health_site["comp_crawl"])
    assert "site_health" not in stats and v1 is not None
    with session_scope() as db:
        pages = db.execute(select(Page.id, Page.is_html, Page.status_code, Page.blocked_by_robots, Page.in_sitemap, Page.found_via,
                                  Page.indexability_reason).where(Page.crawl_id == health_site["comp_crawl"])).all()
        assert score_pages(db, health_site["comp_crawl"], pages)[0] == v1
        db.rollback()
    out = client.get(f"/api/crawls/{health_site['comp_crawl']}", headers=auth).json()
    assert "health" not in out and out["score"] == v1
    issues = client.get(f"/api/crawls/{health_site['comp_crawl']}/issues", headers=auth).json()
    assert "site_health" not in issues and all("tier" not in g for g in issues["groups"])
    cmp = client.get(f"/api/sites/{health_site['sid']}/competitors", headers=auth).json()
    own_v1 = _stats(health_site["own"])[1]
    assert cmp["site"]["profile"]["score"] == own_v1  # competitor comparison keeps comparing legacy v1 with legacy v1
    assert cmp["competitors"][0]["profile"]["score"] == v1


def test_rechecks_on_a_competitor_crawl_behave_exactly_as_before(client, auth, health_site):
    cid = health_site["comp_crawl"]
    url = _broken_link(cid)
    if url is None:  # the rival fixture pages may have no broken links: create one confirmed broken link to exercise the path
        with session_scope() as db:
            lk = db.scalar(select(Link).where(Link.crawl_id == cid, Link.is_internal.is_(True)))
            lk.category, lk.target_status = "broken", 404
            url = lk.target_url
            rescore(db, cid)
    before, v1_before = _stats(cid)
    r = client.post(f"/api/crawls/{cid}/links/false-positive", headers=auth, json={"url": url, "note": "x"})
    assert r.status_code == 200, r.text
    assert set(r.json()) == {"decision", "site_score"}  # response shape unchanged for competitor crawls
    r2 = client.post(f"/api/crawls/{cid}/links/false-positive/withdraw", headers=auth, json={"url": url, "note": "y"})
    assert r2.status_code == 200 and set(r2.json()) == {"decision", "site_score"}
    after, v1_after = _stats(cid)
    for key in ("site_health", "legacy_snapshot", "legacy_adjustments"):
        assert key not in after
    with session_scope() as db:  # still the plain v1 recalculation
        pages = db.execute(select(Page.id, Page.is_html, Page.status_code, Page.blocked_by_robots, Page.in_sitemap, Page.found_via,
                                  Page.indexability_reason).where(Page.crawl_id == cid)).all()
        assert score_pages(db, cid, pages)[0] == v1_after
        db.rollback()


# ----------------------------------------------------------------------------- legacy (pre-v2) crawls
def test_legacy_crawl_is_labelled_and_a_recheck_freezes_a_snapshot(client, auth, health_site):
    lid = health_site["legacy"]
    h = client.get(f"/api/crawls/{lid}", headers=auth).json()["health"]
    assert h["legacy"] is True and h["version"] == 1 and h["score"] == 99.9 and h["status"] == "legacy" and "unknown" in h["provenance_note"]
    with session_scope() as db:
        rescore(db, lid, reason="link re-check", user_id=1, url="https://legacy.test/x")
    stats, v1 = _stats(lid)
    snap = stats["legacy_snapshot"]
    assert snap["score"] == 99.9 and snap["provenance"] == "unknown" and snap["issues_by_rule"] == {"title_missing": 1}
    assert sorted(sc for _pid, sc in snap["page_scores"]) == [90.0, 100.0]
    assert "site_health" not in stats  # a legacy crawl never gets a v2 score
    with session_scope() as db:
        rescore(db, lid, reason="link re-check", user_id=1)
    stats2, _ = _stats(lid)
    assert stats2["legacy_snapshot"] == snap  # frozen: a second re-check does not replace it
    assert [a["reason"] for a in stats2["legacy_adjustments"]] == ["link re-check", "link re-check"]
    assert stats2["legacy_adjustments"][0]["v1_before"] == 99.9
    h = client.get(f"/api/crawls/{lid}", headers=auth).json()["health"]
    assert h["original_score"] == 99.9 and h["adjusted"] is True and h["legacy"] is True


def test_recalculated_v2_for_a_legacy_crawl_is_never_stored(health_site):
    with session_scope() as db:
        c = db.get(Crawl, health_site["legacy"])
        before = copy.deepcopy(c.stats)
        rec = sh.recalculated(db, c)
    assert "Not an original score" in rec["note"]
    assert _stats(health_site["legacy"])[0] == before


# ----------------------------------------------------------------------------- comparisons, history, dashboard, monitoring
def test_v1_and_v2_are_never_compared_directly(client, auth, health_site):
    own, legacy, sid = health_site["own"], health_site["legacy"], health_site["sid"]
    cmp = client.get(f"/api/crawls/{own}/compare/{legacy}", headers=auth).json()
    assert cmp["score_change"] is None and cmp["site_health_change"]["formula_changed"] is True
    hist = client.get(f"/api/sites/{sid}/history/compare", headers=auth, params={"baseline_id": legacy, "latest_id": own}).json()
    ind = next(i for i in hist["indicators"] if i["indicator"] == "score")
    assert ind["direction"] == "formula_changed" and ind["change"] is None and hist["score_change"]["formula_changed"] is True
    assert hist["page_scores_comparable"] is False and all(p["score_change"] is None for p in hist["pages"]["changed"])
    trend = client.get(f"/api/sites/{sid}/history/trend", headers=auth).json()["points"]
    by_id = {p["id"]: p for p in trend}
    assert by_id[legacy]["version"] == 1 and by_id[legacy]["legacy"] is True and by_id[own]["version"] == 2
    ov = client.get(f"/api/sites/{sid}/overview", headers=auth).json()["history"]
    assert {h["id"]: h["version"] for h in ov}[own] == 2


def test_dashboard_never_mixes_formulas(client, auth, health_site):
    d = client.get("/api/qrm/dashboard", headers=auth).json()
    mine = next(p for p in d["per_site"] if p["id"] == health_site["sid"])
    assert mine["health"]["version"] == 2 and mine["formula_changed"] is True and mine["score_change"] is None
    assert d["health"]["version"] == 2 and all(t["version"] == 2 for t in d["trend"])
    if d["health"]["mixed_versions"]:
        assert d["health"]["legacy_sites"]


def test_monitoring_announces_the_formula_change_instead_of_a_drop(client, auth, health_site):
    with session_scope() as db:
        titles = [a.title for a in db.scalars(select(Alert).where(Alert.site_id == health_site["sid"]))]
    assert any(t.startswith("Scoring formula updated") for t in titles)
    assert not any("dropped" in t for t in titles)  # previous legacy score 99.9 was higher, but v1 and v2 are not compared
    from app.models import Monitor
    with session_scope() as db:
        state = dict(db.get(Monitor, health_site["monitor"]).state or {})
    assert state["score_label"] == "Site Health v2" and state["score_version"] == 2
    assert state["score"] == _stats(state["last_crawl_id"])[0]["site_health"]["current"]["score"]


def test_monitoring_compares_v2_with_v2(client, auth, health_site):
    job = wait_for_job(client, auth, client.post(f"/api/monitors/{health_site['monitor']}/run", headers=auth).json()["job_id"])
    assert job["status"] == "completed"
    with session_scope() as db:
        titles = [a.title for a in db.scalars(select(Alert).where(Alert.site_id == health_site["sid"]))]
    assert sum(t.startswith("Scoring formula updated") for t in titles) == 1  # only for the first v2 audit


# ----------------------------------------------------------------------------- reports, exports, AI
def test_audit_pdf_shows_site_health_v2_or_labelled_legacy(client, auth, health_site):
    pdf = client.get(f"/api/crawls/{health_site['own']}/report.pdf", headers=auth).content
    assert pdf[:5] == b"%PDF-"
    legacy_pdf = client.get(f"/api/crawls/{health_site['legacy']}/report.pdf", headers=auth).content
    comp_pdf = client.get(f"/api/crawls/{health_site['comp_crawl']}/report.pdf", headers=auth).content
    assert legacy_pdf[:5] == b"%PDF-" and comp_pdf[:5] == b"%PDF-"
    from app.reports import exports
    texts = []

    def capture(story, title):
        texts.append(" ".join(getattr(f, "text", "") or "" for f in story if hasattr(f, "text")) + " ".join(
            str(c) for f in story if hasattr(f, "_cellvalues") for row in f._cellvalues for c in row))
        return b"%PDF-"
    real = exports._build
    exports._build = capture
    try:
        client.get(f"/api/crawls/{health_site['own']}/report.pdf", headers=auth)
        client.get(f"/api/crawls/{health_site['legacy']}/report.pdf", headers=auth)
        client.get(f"/api/crawls/{health_site['comp_crawl']}/report.pdf", headers=auth)
    finally:
        exports._build = real
    own_t, legacy_t, comp_t = texts
    assert "Site Health v2" in own_t and "Assessment coverage" in own_t and "not Semrush" in own_t and "Legacy v1 score" in own_t
    assert "Legacy v1 score" in legacy_t and "Site Health v2" not in legacy_t and "provenance is unknown" in legacy_t
    assert "SEO score" in comp_t and "Site Health v2" not in comp_t and "Legacy" not in comp_t


def test_page_export_names_the_formula(client, auth, health_site):
    own = client.get(f"/api/crawls/{health_site['own']}/export", headers=auth, params={"dataset": "pages"}).text
    rows = list(csv.DictReader(io.StringIO(own.lstrip("﻿"))))
    assert rows and {r["score_formula"] for r in rows} == {"v2"}
    comp = client.get(f"/api/crawls/{health_site['comp_crawl']}/export", headers=auth, params={"dataset": "pages"}).text
    assert "score_formula" not in comp.splitlines()[0]


def test_ai_contexts_label_site_health_v2(health_site):
    from app.api.integrations import _audit_context
    from app.services import agent
    with session_scope() as db:
        own, comp, legacy = (db.get(Crawl, health_site[k]) for k in ("own", "comp_crawl", "legacy"))
        ctx = _audit_context(db, own)
        assert "site_score" not in ctx and ctx["site_health_v2"]["label"] == "Site Health v2"
        assert "Not the legacy v1 score" in ctx["site_health_v2"]["note"]
        assert _audit_context(db, comp)["site_score"] == comp.score  # competitor context unchanged
        lctx = _audit_context(db, legacy)
        assert lctx["site_health_v2"] is None and "Legacy v1" in lctx["legacy_v1_note"]
        prompt = agent.summary_prompt([], "https://x.test", sh.ai_context(own))
        assert "Site Health v2" in prompt


def test_growth_plan_uses_site_health(client, auth, health_site):
    p = client.get(f"/api/sites/{health_site['sid']}/growth-plan", headers=auth).json()
    stats, _ = _stats(client.get(f"/api/sites/{health_site['sid']}/crawls", headers=auth).json()[0]["id"])
    assert p["health"]["label"] == "Site Health v2" and p["cards"]["health_score"] == stats["site_health"]["current"]["score"]
