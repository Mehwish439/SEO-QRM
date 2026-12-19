"""Step 6: crawl scope is visible, the first crawl after a scope correction is labelled, and score/issue changes across a scope
correction are never presented as SEO improvements or declines. Stored scores and issues are never modified by any of this."""
from __future__ import annotations

import base64
import copy
import csv
import io
import re
import zlib
from datetime import timedelta
from types import SimpleNamespace

import openpyxl
import pytest
from sqlalchemy import select

from app.audit import scope_info
from app.audit import site_health as sh
from app.db import session_scope
from app.models import Alert, Crawl, Issue, Page, utcnow
from app.reports.exports import audit_pdf, scope_rows
from tests.conftest import wait_for_job

ROOT = "https://example.test/imc/"


def _scope(prefix="/imc/", path_scoped=True, origin="https://example.test", oos=None, dups=None, **extra):
    return {"prefix": prefix, "path_scoped": path_scoped, "canonical_origin": origin, "out_of_scope": oos or {},
            "out_of_scope_examples": {}, "duplicate_variants": dups or {}, "start_redirect_outside": None,
            "sitemap_urls_outside_project": None, **extra}


def _crawl(id=1, start_url=ROOT, scope=None, competitor_id=None, status="completed", **stats):
    st = dict(stats)
    if scope is not None:
        st["scope"] = scope
    return SimpleNamespace(id=id, start_url=start_url, competitor_id=competitor_id, status=status, config={"max_urls": 500},
                           stats=st, pages_crawled=5, score=80.0)


# ----------------------------------------------------------------------------- unit: scope summary and comparison
def test_scope_summary_of_a_directory_crawl():
    s = scope_info.scope_of(_crawl(scope=_scope(oos={"links": 7, "sitemap": 3}, dups={"https://www.example.test": {"status": 200, "example": "x", "skipped": 4}}),
                                   total_urls=12))
    assert s["detected"] and s["mode"] == "directory" and s["directory"] == "/imc/"
    assert s["hostname"] == "example.test" and s["scheme"] == "https" and s["configured_url"] == ROOT
    assert s["counts"]["out_of_scope"] == 10 and s["counts"]["out_of_scope_by_route"] == {"links": 7, "sitemap": 3}
    assert s["counts"]["excluded_duplicates"] == 5  # the first duplicate copy fetched + 4 skipped
    assert s["counts"]["discovered"] == 12 and s["counts"]["crawled"] == 5
    assert s["duplicate_hosts"] == ["https://www.example.test"] and "/imc/" in s["description"]


def test_legacy_crawl_counts_are_not_available_never_zero():
    s = scope_info.scope_of(_crawl(start_url="https://example.test/imc"))
    assert s["detected"] is False and s["mode"] == "legacy" and s["note"] == scope_info.LEGACY_NOTE
    assert s["counts"]["out_of_scope"] is None and s["counts"]["excluded_duplicates"] is None and s["counts"]["excluded"] is None
    rows = dict(scope_rows(s))
    assert rows["Out-of-scope URL references (not crawled)"] == "Not recorded" and rows["URLs excluded (robots.txt, duplicate copies)"] == "Not available"


def test_competitor_crawls_have_no_scope_info():
    assert scope_info.scope_of(_crawl(competitor_id=3, scope=_scope())) is None
    assert scope_info.difference(_crawl(competitor_id=3), _crawl(competitor_id=3, scope=_scope()))["changed"] is False


@pytest.mark.parametrize("before,after,changed", [
    (_crawl(start_url="https://example.test/imc"), _crawl(scope=_scope()), True),                     # whole host -> /imc/
    (_crawl(scope=_scope()), _crawl(id=2, scope=_scope()), False),                                     # same directory again
    (_crawl(start_url="https://example.test/", scope=None),
     _crawl(start_url="https://example.test/", scope=_scope("/", False)), False),                     # root, nothing excluded: same
    (_crawl(start_url="https://example.test/", scope=None),
     _crawl(start_url="https://example.test/", scope=_scope("/", False, dups={"https://www.example.test": {"status": 200, "example": "x",
                                                                                                         "skipped": 2}})), True),  # www copies dropped
    (_crawl(scope=_scope()), _crawl(id=2, scope=_scope(origin="https://www.example.test")), True),     # preferred address changed
    (_crawl(scope=_scope("/imc/")), _crawl(id=2, start_url="https://example.test/imc-old/", scope=_scope("/imc-old/")), True),
])
def test_scope_difference(before, after, changed):
    d = scope_info.difference(before, after)
    assert d["changed"] is changed and bool(d["reasons"]) is changed
    assert (d["note"] == scope_info.CHANGE_NOTE) is changed


def test_only_the_first_crawl_after_a_correction_is_labelled():
    crawls = [_crawl(1, start_url="https://example.test/imc"), _crawl(2, scope=_scope()), _crawl(3, scope=_scope()),
              _crawl(4, scope=_scope(), status="failed"), _crawl(5, scope=_scope())]
    ann = scope_info.annotate(crawls)
    assert [ann[i]["scope_corrected"] for i in (1, 2, 3, 4, 5)] == [False, True, False, False, False]
    assert ann[2]["compared_with"] == 1 and ann[5]["compared_with"] == 3 and ann[2]["scope_correction_reasons"]


def test_in_scope_uses_the_recorded_directory():
    c = _crawl(start_url="https://example.test/imc", scope=_scope("/imc/"))  # narrowed by the /imc -> /imc/ redirect
    assert scope_info.in_scope(c, "https://example.test/imc/about/") is True
    assert scope_info.in_scope(c, "https://www.example.test/imc/") is True
    assert scope_info.in_scope(c, "https://example.test/imc-old/") is False and scope_info.in_scope(c, "https://example.test/") is False
    assert scope_info.in_scope(_crawl(), "https://example.test/x") is None  # no recorded scope: unknown, not a guess


def test_score_change_refuses_to_subtract_across_a_scope_correction():
    a, b = _crawl(1, start_url="https://example.test/imc"), _crawl(2, scope=_scope())
    b.score = 95.0
    ch = sh.score_change(b, a)
    assert ch["change"] is None and ch["scope_changed"] is True and ch["formula_changed"] is False
    assert "not an SEO improvement or decline" in ch["note"] and ch["scope_reasons"]
    c = _crawl(3, scope=_scope())
    c.score = 70.0
    genuine = sh.score_change(c, b)
    assert genuine["change"] == -25.0 and genuine["scope_changed"] is False and genuine["note"] is None


def _pdf_text(pdf: bytes) -> bytes:
    """Text of ReportLab content streams (ASCII85 + Flate encoded)."""
    out = b""
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", pdf, re.S):
        raw = m.group(1).strip()
        try:
            raw = base64.a85decode(raw[:-2]) if raw.endswith(b"~>") else raw
            out += zlib.decompress(raw)
        except (ValueError, zlib.error):
            out += raw
    return out


def test_audit_pdf_includes_scope_and_correction_label():
    scope = scope_info.scope_of(_crawl(scope=_scope(oos={"links": 2})))
    pdf = audit_pdf("Site", ROOT, {"id": 9, "stats": {}, "score": 80, "health": None, "scope": scope,
                                   "scope_correction": {"scope_corrected": True, "scope_correction_reasons": ["Crawled directory changed (/ → /imc/)."]}}, [])
    text = _pdf_text(pdf)
    assert pdf[:5] == b"%PDF-" and b"Crawl scope" in text and b"Scope corrected" in text and b"/imc/" in text


# ----------------------------------------------------------------------------- API: a site whose scope was corrected
def _insert(site_id, start_url, when, score, scope=None, pages=(), issues=()):
    stats = {"issues_by_severity": {"critical": 0, "high": len(issues), "medium": 0, "low": 0}, "issues_by_rule": {"title_missing": len(issues)} if issues else {},
             "total_urls": len(pages), "indexable_pages": len(pages), "links": {"broken_internal": 0}}
    if scope:
        stats["scope"] = scope
    with session_scope() as db:
        c = Crawl(site_id=site_id, status="completed", start_url=start_url, score=score, pages_crawled=len(pages), finished_at=when, stats=stats,
                  config={"max_urls": 500})
        db.add(c)
        db.flush()
        ids = {}
        for u in pages:
            p = Page(crawl_id=c.id, url=u, status_code=200, is_html=True, indexable=True, score=score, issue_count=int(u in issues), data={})
            db.add(p)
            db.flush()
            ids[u] = p.id
        for u in issues:
            db.add(Issue(crawl_id=c.id, page_id=ids[u], url=u, rule_id="title_missing", severity="high", category="content", details={}))
        return c.id


@pytest.fixture(scope="module")
def corrected_site(client, auth):
    r = client.post("/api/sites", headers=auth, json={"name": "Scope corrected", "url": "https://scoped.test/imc/"})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    t = utcnow() - timedelta(days=20)
    root_pages = [f"https://scoped.test/r{i}" for i in range(6)] + ["https://scoped.test/imc/", "https://scoped.test/imc/a"]
    old = _insert(sid, "https://scoped.test/imc", t, 60.0, None, root_pages, root_pages[:5])  # legacy: crawled the whole host
    imc = ["https://scoped.test/imc/", "https://scoped.test/imc/a"]
    fixed = _insert(sid, "https://scoped.test/imc/", t + timedelta(days=10), 90.0, _scope("/imc/", origin="https://scoped.test",
                                                                                             oos={"links": 6}), imc, [])
    again = _insert(sid, "https://scoped.test/imc/", t + timedelta(days=18), 85.0, _scope("/imc/", origin="https://scoped.test"), imc, imc[:1])
    with session_scope() as db:
        before = {c.id: (copy.deepcopy(c.stats), c.score) for c in db.scalars(select(Crawl).where(Crawl.site_id == sid))}
        issues = db.scalar(select(Issue.id).order_by(Issue.id.desc()))
    return {"sid": sid, "old": old, "fixed": fixed, "again": again, "before": before, "last_issue": issues}


def test_crawl_list_and_detail_show_scope_and_correction(client, auth, corrected_site):
    rows = {c["id"]: c for c in client.get(f"/api/sites/{corrected_site['sid']}/crawls", headers=auth).json()}
    assert rows[corrected_site["fixed"]]["scope_corrected"] is True and rows[corrected_site["fixed"]]["scope_correction_reasons"]
    assert rows[corrected_site["old"]]["scope_corrected"] is False and rows[corrected_site["again"]]["scope_corrected"] is False
    s = rows[corrected_site["fixed"]]["scope"]
    assert s["directory"] == "/imc/" and s["hostname"] == "scoped.test" and s["counts"]["out_of_scope"] == 6
    assert rows[corrected_site["old"]]["scope"]["mode"] == "legacy"
    one = client.get(f"/api/crawls/{corrected_site['fixed']}", headers=auth).json()
    assert one["scope_corrected"] is True and one["compared_with"] == corrected_site["old"]
    ov = client.get(f"/api/sites/{corrected_site['sid']}/overview", headers=auth).json()
    assert {h["id"]: h["scope_corrected"] for h in ov["history"]} == {corrected_site["old"]: False, corrected_site["fixed"]: True,
                                                                      corrected_site["again"]: False}


def test_history_compare_across_a_correction_is_not_an_improvement(client, auth, corrected_site):
    hist = client.get(f"/api/sites/{corrected_site['sid']}/history/compare", headers=auth,
                      params={"baseline_id": corrected_site["old"], "latest_id": corrected_site["fixed"]}).json()
    assert hist["score_change"]["change"] is None and hist["score_change"]["scope_changed"] is True
    assert all(i["direction"] == "scope_changed" and i["change"] is None for i in hist["indicators"])
    sc = hist["scope_change"]
    assert sc["changed"] and sc["pages_removed_outside_latest_scope"] == 6 and sc["issues_on_pages_outside_latest_scope"] == 5
    assert hist["issues"]["fixed"]["count"] == 0  # issues that vanished with out-of-scope pages are not "fixed"
    # same scope: a genuine change is still reported as one
    hist2 = client.get(f"/api/sites/{corrected_site['sid']}/history/compare", headers=auth,
                       params={"baseline_id": corrected_site["fixed"], "latest_id": corrected_site["again"]}).json()
    assert hist2["scope_change"]["changed"] is False and hist2["issues"]["new"]["on_existing_pages"] == 1
    assert next(i for i in hist2["indicators"] if i["indicator"] == "high_issues")["direction"] == "declined"


def test_trend_compare_issues_and_dashboard_label_the_correction(client, auth, corrected_site):
    pts = {p["id"]: p for p in client.get(f"/api/sites/{corrected_site['sid']}/history/trend", headers=auth).json()["points"]}
    assert pts[corrected_site["fixed"]]["scope_corrected"] is True and pts[corrected_site["again"]]["scope_corrected"] is False
    cmp = client.get(f"/api/crawls/{corrected_site['fixed']}/compare/{corrected_site['old']}", headers=auth).json()
    assert cmp["score_change"] is None and cmp["scope_change"]["changed"] is True and cmp["scope_change"]["removed_outside_newer_scope"] == 6
    iss = client.get(f"/api/crawls/{corrected_site['fixed']}/issues", headers=auth).json()
    assert iss["site_health"]["scope_change"]["changed"] is True and iss["site_health"]["change"]["change"] is None
    d = client.get("/api/qrm/dashboard", headers=auth).json()
    mine = next(p for p in d["per_site"] if p["id"] == corrected_site["sid"])
    assert mine["scope_changed"] is False and mine["score_change"] == -5.0  # latest pair has the same scope: a genuine change
    assert mine["scope"]["directory"] == "/imc/"


def test_exports_include_scope_and_correction(client, auth, corrected_site):
    x = client.get(f"/api/crawls/{corrected_site['fixed']}/export", headers=auth, params={"dataset": "all", "format": "xlsx"})
    ws = openpyxl.load_workbook(io.BytesIO(x.content))["Summary"]
    vals = {r[0]: r[1] for r in ws.iter_rows(min_row=2, values_only=True)}
    assert vals["Directory"] == "/imc/" and vals["Scope corrected"].startswith("Yes") and vals["Out-of-scope URL references (not crawled)"] == 6
    pdf = client.get(f"/api/crawls/{corrected_site['fixed']}/report.pdf", headers=auth).content
    assert b"Scope corrected" in _pdf_text(pdf)
    rows = list(csv.DictReader(io.StringIO(client.get(f"/api/sites/{corrected_site['sid']}/history/export", headers=auth,
                                                      params={"days": 1}).content.decode("utf-8-sig"))))
    assert rows and all(r["scope_corrected"] == "no" for r in rows)  # latest vs previous: same scope


def test_no_stored_score_or_issue_was_changed(client, auth, corrected_site):
    with session_scope() as db:
        after = {c.id: (c.stats, c.score) for c in db.scalars(select(Crawl).where(Crawl.site_id == corrected_site["sid"]))}
        assert db.scalar(select(Issue.id).order_by(Issue.id.desc())) == corrected_site["last_issue"]
    assert after == corrected_site["before"]


# ----------------------------------------------------------------------------- monitoring
CRAWL_CFG = {"max_urls": 60, "delay_ms": 0, "concurrency": 8, "exclude_patterns": ["/big/", "/slow"]}


def test_monitoring_announces_a_scope_correction_instead_of_drops(client, auth, fixture_site):
    r = client.post("/api/sites", headers=auth, json={"name": "Scope monitor", "url": fixture_site.url + "/"})
    sid = r.json()["id"]
    # previous audit covered a different directory and looked perfect: without scope awareness this would raise drop/new-issue alerts
    _insert(sid, fixture_site.url + "/old/", utcnow() - timedelta(days=2), 100.0, _scope("/old/", origin=fixture_site.url.rsplit(":", 1)[0]),
            [fixture_site.url + "/old/"], [])
    mon = client.post(f"/api/sites/{sid}/monitors", headers=auth, json={"kind": "audit", "config": {"crawl": CRAWL_CFG}}).json()
    job = wait_for_job(client, auth, client.post(f"/api/monitors/{mon['id']}/run", headers=auth).json()["job_id"])
    assert job["status"] == "completed", job
    with session_scope() as db:
        titles = [a.title for a in db.scalars(select(Alert).where(Alert.site_id == sid))]
    assert sum(t.startswith("Crawl scope corrected") for t in titles) == 1
    assert not any("dropped" in t or "new critical/high" in t or "Broken internal links increased" in t for t in titles)
    assert not any(t.startswith("Scoring formula updated") for t in titles)
