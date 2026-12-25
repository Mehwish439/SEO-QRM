"""Stage 5, component 9: dynamic priority (explained, never stored) and issue history across crawls (read-only)."""
from __future__ import annotations

from sqlalchemy import select

from app.audit.rules import RULES
from app.db import session_scope
from app.models import Crawl, Issue
from app.services.technical_issues import priority

from .technical_helpers import crawl, page, site, user

B = "https://shop.test"


# ----------------------------------------------------------------------------- priority rules
def P(rule, **kw):
    base = {"affected": 1, "assessed": 100, "important": [], "confidence": "high", "site_wide": False}
    base.update(kw)
    return priority(rule, **base)


def test_every_priority_starts_from_the_stored_severity_and_explains_itself():
    for rid in RULES:
        p, reasons = P(rid)
        assert p in ("critical", "high", "medium", "low") and reasons[0].startswith("Starts from the rule's severity")


def test_one_broken_link_on_an_unimportant_page_is_not_critical():
    p, reasons = P("broken_internal_link")
    assert p == "high" and any("single page" in r for r in reasons)
    assert P("broken_internal_link", important=[f"{B}/"])[0] == "critical"
    assert P("broken_internal_link", affected=12)[0] == "critical"


def test_wide_or_important_findings_rise_one_level_at_most():
    assert P("description_missing", affected=30)[0] == "high"            # medium, 30% of pages
    assert P("description_missing", affected=3)[0] == "medium"
    assert P("description_missing", important=[f"{B}/"])[0] == "high"
    assert P("img_alt_missing", affected=60, important=[f"{B}/"])[0] == "high"  # never two levels from one finding


def test_only_critical_or_high_rules_can_become_critical():
    for rid, r in RULES.items():
        if r.severity in ("medium", "low"):
            assert P(rid, affected=90, important=[f"{B}/"])[0] != "critical", rid


def test_deliberate_settings_and_unconfirmed_checks_stay_low():
    for rid in ("noindex", "canonicalised", "blocked_by_robots", "meta_nofollow", "redirect_other_host"):
        p, reasons = P(rid, affected=80, important=[f"{B}/"])
        assert p == "low" and any("deliberate" in r for r in reasons), rid
    p, reasons = P("http_5xx", confidence="unconfirmed", important=[f"{B}/"])
    assert p == "low" and "could not confirm" in reasons[-1]


def test_low_confidence_and_link_only_404s_lower_the_priority():
    assert P("orphan_page", affected=30, confidence="low")[0] == "medium"   # raised for share, lowered for confidence
    p, reasons = P("http_4xx", affected=4, link_only=4)
    assert p == "high" and any("linking pages" in r for r in reasons)


# ----------------------------------------------------------------------------- history across crawls
def _history_site(client, auth, fixture_site, name):
    sid = site(client, auth, fixture_site, name)
    base = [page(f"{B}/", title="Same"), page(f"{B}/a/", title="Same")]
    nofollow = page(f"{B}/m/", meta_robots="nofollow")
    gone = page(f"{B}/old/", meta_robots="nofollow")
    links = [(f"{B}/", f"{B}/a/"), (f"{B}/", f"{B}/m/")]
    c1 = crawl(sid, base + [nofollow, gone], links + [(f"{B}/", f"{B}/old/")], days_ago=20)
    c2 = crawl(sid, base + [page(f"{B}/m/")], links, days_ago=10)
    c3 = crawl(sid, base + [nofollow, page(f"{B}/e/", data={"headings": [{"level": 2, "text": ""}]})],
               links + [(f"{B}/", f"{B}/e/")], days_ago=0)
    return sid, c1, c2, c3


def test_history_marks_new_recurring_still_present_and_resolved(client, auth, fixture_site):
    sid, c1, c2, c3 = _history_site(client, auth, fixture_site, "Tech I1")
    v = client.get(f"/api/sites/{sid}/technical-seo", headers=auth).json()
    by = {i["rule"]: i for i in v["issues"]}
    assert v["crawl"]["id"] == c3 and v["previous_crawl"]["id"] == c2
    assert by["title_duplicate"]["status"] == "still_present"
    with session_scope() as db:
        first = db.get(Crawl, c1).finished_at.isoformat()
    assert by["title_duplicate"]["first_detected"] == first
    assert by["meta_nofollow"]["status"] == "recurring" and "is back" in by["meta_nofollow"]["status_reason"]
    assert by["heading_empty"]["status"] == "new"
    assert all(i["priority_reasons"] and i["meta"]["method"] for i in v["issues"])
    assert v["trend"][-1]["crawl_id"] == c3 and v["trend"][-1]["new_findings"] >= 2 and len(v["trend"]) == 3


def test_resolved_versus_page_no_longer_crawled(client, auth, fixture_site):
    sid, c1, c2, _c3 = _history_site(client, auth, fixture_site, "Tech I2")
    v = client.get(f"/api/sites/{sid}/technical-seo", headers=auth, params={"crawl_id": c2}).json()
    res = {r["rule"]: r for r in v["resolved"]}
    # /m/ was fixed and re-checked, /old/ disappeared: resolved, with the missing URL called out
    assert res["meta_nofollow"]["status"] == "resolved" and res["meta_nofollow"]["urls_no_longer_crawled"] == 1
    assert res["meta_nofollow"]["note"].startswith("1 of 2 affected URLs were not in the latest crawl")
    sid2 = site(client, auth, fixture_site, "Tech I2b")
    crawl(sid2, [page(f"{B}/"), page(f"{B}/old/", meta_robots="nofollow")], [(f"{B}/", f"{B}/old/")], days_ago=3)
    crawl(sid2, [page(f"{B}/")], [])
    res2 = {r["rule"]: r for r in client.get(f"/api/sites/{sid2}/technical-seo", headers=auth).json()["resolved"]}
    assert res2["meta_nofollow"]["status"] == "page_gone" and "not confirmed as a fix" in res2["meta_nofollow"]["note"]


def test_checks_newer_than_the_previous_crawl_are_new_checks_not_new_problems(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech I3")
    old = crawl(sid, [page(f"{B}/"), page(f"{B}/m/", meta_robots="nofollow")], [(f"{B}/", f"{B}/m/")], days_ago=5, analyse=False)
    with session_scope() as db:
        db.get(Crawl, old).stats = {"issues_by_severity": {}}  # analysed before the Stage 5 checks existed
    crawl(sid, [page(f"{B}/"), page(f"{B}/m/", meta_robots="nofollow")], [(f"{B}/", f"{B}/m/")])
    by = {i["rule"]: i for i in client.get(f"/api/sites/{sid}/technical-seo", headers=auth).json()["issues"]}
    assert by["meta_nofollow"]["status"] == "new_check" and "added after the previous crawl" in by["meta_nofollow"]["status_reason"]


def test_reading_the_view_never_changes_stored_findings_or_scores(client, auth, fixture_site):
    sid, c1, c2, c3 = _history_site(client, auth, fixture_site, "Tech I4")

    def snapshot():
        with session_scope() as db:
            rows = sorted((i.crawl_id, i.rule_id, i.url, i.severity, str(i.details)) for i in db.scalars(
                select(Issue).where(Issue.crawl_id.in_([c1, c2, c3]))))
            scores = [(c.id, c.score, str((c.stats or {}).get("site_health"))) for c in db.scalars(select(Crawl).where(Crawl.site_id == sid))]
            return rows, scores

    before = snapshot()
    client.get(f"/api/sites/{sid}/technical-seo", headers=auth)
    client.get(f"/api/sites/{sid}/technical-seo/issues/meta_nofollow", headers=auth)
    assert snapshot() == before


def test_filters_and_affected_url_drilldown(client, auth, fixture_site):
    sid, *_ = _history_site(client, auth, fixture_site, "Tech I5")
    v = client.get(f"/api/sites/{sid}/technical-seo", headers=auth, params={"status": "recurring"}).json()
    assert {i["rule"] for i in v["issues"]} == {"meta_nofollow"} and v["filtered"]["shown"] == 1
    assert client.get(f"/api/sites/{sid}/technical-seo", headers=auth, params={"q": "/e/"}).json()["issues"][0]["rule"] == "heading_empty"
    assert client.get(f"/api/sites/{sid}/technical-seo", headers=auth, params={"priority": "urgent"}).status_code == 422
    d = client.get(f"/api/sites/{sid}/technical-seo/issues/meta_nofollow", headers=auth).json()
    assert d["total"] == 1 and d["items"][0]["url"] == f"{B}/m/" and d["items"][0]["status"] == "recurring"
    assert d["items"][0]["evidence"]["facts"] and d["meta"]["confidence"] == "high"
    assert client.get(f"/api/sites/{sid}/technical-seo/issues/not_a_rule", headers=auth).status_code == 404


def test_single_crawl_and_missing_data_are_reported_honestly(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech I6")
    assert client.get(f"/api/sites/{sid}/technical-seo", headers=auth).status_code == 404  # no crawl yet: nothing invented
    crawl(sid, [page(f"{B}/"), page(f"{B}/a/")], [(f"{B}/", f"{B}/a/")])
    v = client.get(f"/api/sites/{sid}/technical-seo", headers=auth).json()
    assert v["previous_crawl"] is None and v["resolved"] == []
    text = " ".join(v["limitations"])
    assert "Only one completed crawl" in text and "Core Web Vitals are not available" in text and "was not enabled" in text
    assert v["performance"]["available"] is False


def test_projects_are_isolated(client, auth, fixture_site):
    other = user(client, "tech-i-other@example.com")
    sid, c1, *_ = _history_site(client, auth, fixture_site, "Tech I7")
    theirs = site(client, other, fixture_site, "Tech I7 other")
    assert client.get(f"/api/sites/{sid}/technical-seo", headers=other).status_code == 404
    assert client.get(f"/api/sites/{sid}/technical-seo/issues/meta_nofollow", headers=other).status_code == 404
    assert client.get(f"/api/sites/{theirs}/technical-seo", headers=other, params={"crawl_id": c1}).status_code == 404
