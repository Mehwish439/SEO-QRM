"""Site Health v2 formula: the 12 required cases, scale behaviour on small and large sites, coverage and related findings.
Pure calculations on in-memory pages (no crawl, no database)."""
from __future__ import annotations

import copy
import math
from collections import Counter
from types import SimpleNamespace

import pytest

from app.audit import site_health as sh
from app.audit.rules import NOT_VERIFIED_RULES, NOTICE_RULES, PAGE_PENALTY, RULES, SITE_PENALTY, tier_of


def P(i, **kw):
    base = {"id": i, "url": f"https://s.test/p{i}", "is_html": True, "status_code": 200, "blocked_by_robots": False, "in_sitemap": True,
            "found_via": "link", "indexability_reason": None}
    return SimpleNamespace(**{**base, **kw})


def site(n):
    return [P(i) for i in range(n)]


def hit(rule, pages, details=None):
    return [(p.id, p.url, rule, details or {}) for p in pages]


def calc(pages, issues, **kw):
    return sh.compute(pages, issues, **kw)


def ded(rec, rule):
    return next(d for d in rec["deductions"] if d["rule"] == rule)


# ----------------------------------------------------------------------------- catalogue and constants
def test_tiers_and_weights_are_the_approved_ones():
    from app.audit.rules import STAGE5_RULES
    original = [r for r in RULES if r not in STAGE5_RULES]  # the approved Site Health v2 catalogue, unchanged
    counts = Counter(tier_of(r) for r in original)
    assert counts == {"error": 23, "warning": 47, "notice": 25, "not_verified": 4} and len(original) == 99
    assert STAGE5_RULES and all(tier_of(r) == "notice" for r in STAGE5_RULES)  # Stage 5 findings are never deducted
    assert sh.WEIGHTS == {"critical": 20.0, "high": 8.0, "medium": 2.0, "low": 0.75} and sh.FLOOR == 0.5
    assert NOT_VERIFIED_RULES == {"fetch_error", "page_unverified", "page_access_restricted", "link_unverified"}
    for kept_warning in ("nofollow_internal", "redirect_temporary", "pagination_canonical", "html_structure"):
        assert tier_of(kept_warning) == "warning"
    assert "og_missing" in NOTICE_RULES
    # v1 (still used by competitor scoring and the WordPress page audit) is untouched
    assert PAGE_PENALTY == {"critical": 25, "high": 10, "medium": 4, "low": 1} and SITE_PENALTY == {"critical": 10, "high": 5, "medium": 2, "low": 0.5}


# ----------------------------------------------------------------------------- the 12 required cases
def test_01_no_issues_scores_100_complete():
    rec, pages = calc(site(50), [])
    assert rec["score"] == 100.0 and rec["status"] == "complete" and rec["deductions"] == []
    assert set(pages.values()) == {100.0}


def test_02_one_critical_issue_on_one_page():
    pages = site(200)
    rec, ps = calc(pages, hit("broken_internal_link", pages[:1]))
    expected = 20 * (0.5 + 0.5 * math.sqrt(1 / 200))
    assert ded(rec, "broken_internal_link")["points"] == pytest.approx(expected, abs=1e-4)
    assert rec["score"] == round(100 - expected, 1) == 89.3
    assert ps[0] == 80.0 and ps[1] == 100.0  # page score: full weight of the page's own issue types


def test_02b_one_critical_issue_on_every_page():
    pages = site(200)
    rec, _ = calc(pages, hit("broken_internal_link", pages))
    assert rec["score"] == 80.0


def test_03_multiple_occurrences_count_once_per_type():
    pages = site(100)
    one = calc(pages, hit("broken_internal_link", pages[:1], {"count": 1, "links": [{"url": "https://s.test/x"}]}))[0]
    many = calc(pages, hit("broken_internal_link", pages[:1], {"count": 40, "links": [{"url": f"https://s.test/x{i}"} for i in range(40)]}))[0]
    assert one["score"] == many["score"]


def test_04_multiple_issue_types_add_up():
    pages = site(65)
    issues = hit("broken_internal_link", pages[:21]) + hit("broken_image", pages[:3]) + hit("slow_response", pages[:62]) + hit("description_missing", pages[:42])
    rec, _ = calc(pages, issues)
    parts = {"broken_internal_link": 20 * sh.share_factor(21 / 65), "broken_image": 8 * sh.share_factor(3 / 65),
             "slow_response": 2 * sh.share_factor(62 / 65), "description_missing": 2 * sh.share_factor(42 / 65)}
    for rule, pts in parts.items():
        assert ded(rec, rule)["points"] == pytest.approx(pts, abs=1e-4)
    assert rec["score"] == round(100 - sum(parts.values()), 1)
    assert rec["counts"]["error"]["types"] == 2 and rec["counts"]["warning"]["types"] == 2


def test_05_warnings_only():
    pages = site(40)
    rec, _ = calc(pages, hit("h1_missing", pages[:10]) + hit("img_no_dimensions", pages))
    assert rec["counts"]["error"]["types"] == 0 and rec["counts"]["warning"]["types"] == 2
    assert rec["score"] == round(100 - 2 * sh.share_factor(0.25) - 0.75, 1)


def test_06_notices_only_do_not_reduce_the_score():
    pages = site(30)
    issues = hit("noindex", pages[:5]) + hit("not_in_sitemap", pages) + hit("url_uppercase", pages[:7]) + hit("og_missing", pages)
    rec, ps = calc(pages, issues)
    assert rec["score"] == 100.0 and rec["counts"]["notice"]["types"] == 4 and len(rec["notices"]) == 4
    assert set(ps.values()) == {100.0}


def _crawl(rec, score=None, cid=1):
    return SimpleNamespace(id=cid, competitor_id=None, status="completed", score=score,
                           stats={"site_health": {"version": 2, "label": sh.LABEL, "original": rec, "current": copy.deepcopy(rec), "adjustments": []}})


def test_07_resolved_issue_type_stops_affecting_the_score():
    pages = site(50)
    before, _ = calc(pages, hit("title_missing", pages[:5]) + hit("h1_missing", pages[:5]))
    after, _ = calc(pages, hit("h1_missing", pages[:5]))
    assert after["score"] > before["score"] and all(d["rule"] != "title_missing" for d in after["deductions"])
    change = sh.explain_change(_crawl(after, cid=2), _crawl(before, cid=1))
    item = next(i for i in change["items"] if i["rule"] == "title_missing")
    assert item["kind"] == "resolved" and item["points"] > 0
    assert change["change"] == round(after["score"] - before["score"], 1) and change["formula_changed"] is False


def test_08_duplicate_findings_and_related_root_url():
    pages = site(20)
    dup = calc(pages, hit("title_duplicate", pages[:2]) * 3)[0]  # the same finding stored three times
    single = calc(pages, hit("title_duplicate", pages[:2]))[0]
    assert dup["score"] == single["score"] and ded(dup, "title_duplicate")["affected"] == 2
    # one deleted page listed in the sitemap and linked from 5 pages: three separate, legitimate deductions, grouped for display
    gone = P(99, url="https://s.test/gone", status_code=404, in_sitemap=True)
    pages2 = [*pages, gone]
    issues = [(gone.id, gone.url, "http_4xx", {"status": 404}), (gone.id, gone.url, "sitemap_non_indexable", {"reason": "client error"})]
    issues += hit("broken_internal_link", pages[:5], {"count": 1, "links": [{"url": gone.url, "status": 404}]})
    rec, _ = calc(pages2, issues)
    assert {d["rule"] for d in rec["deductions"]} == {"http_4xx", "sitemap_non_indexable", "broken_internal_link"}
    group = next(g for g in rec["related"] if g["url"] == gone.url)
    assert {r["rule"] for r in group["rules"]} == {"http_4xx", "sitemap_non_indexable", "broken_internal_link"}
    assert group["urls_involved"] == 6


def test_09_incomplete_crawl_is_provisional_and_coverage_thresholds():
    pages = site(100)
    assert calc(pages, [], limit_reached=True)[0]["status"] == "provisional"
    assert calc(pages, [], limit_reached=True)[0]["coverage"]["undiscovered"] == "unknown"

    def with_unchecked(k, limit=False):
        ps = [P(i) for i in range(1000 - k)] + [P(10_000 + i, status_code=None, indexability_reason="fetch error") for i in range(k)]
        return calc(ps, [], limit_reached=limit)[0]

    r = with_unchecked(501)  # 49.9% assessed
    assert r["coverage"]["percent"] == 49.9 and r["status"] == "not_available" and r["score"] is None and r["computed_score"] == 100.0
    assert with_unchecked(500)["status"] == "provisional"  # exactly 50%
    assert with_unchecked(101)["status"] == "provisional"  # 89.9%
    assert with_unchecked(100)["status"] == "complete"  # exactly 90%, no limit
    assert with_unchecked(100, limit=True)["status"] == "provisional"  # 90% but the page limit was reached


def test_10_failed_blocked_unverified_restricted_urls_are_never_counted_as_checked():
    ok = site(6)
    blocked = P(20, blocked_by_robots=True, status_code=None, indexability_reason="blocked by robots.txt")
    failed = P(21, status_code=None, indexability_reason="fetch error")
    unverified = P(22, status_code=None, indexability_reason="fetch error")
    rate_limited = P(23, status_code=429, indexability_reason="rate limited")
    restricted = P(24, status_code=403, indexability_reason="access restricted")
    not_verified_row = P(25, status_code=None, indexability_reason="not verified")
    link_only_404 = P(26, status_code=404, in_sitemap=False, found_via="link", is_html=False)
    pages = [*ok, blocked, failed, unverified, rate_limited, restricted, not_verified_row, link_only_404]
    issues = [(failed.id, failed.url, "fetch_error", {}), (unverified.id, unverified.url, "page_unverified", {}),
              (rate_limited.id, rate_limited.url, "page_unverified", {}), (restricted.id, restricted.url, "page_access_restricted", {}),
              (not_verified_row.id, not_verified_row.url, "page_unverified", {}),
              (failed.id, failed.url, "sitemap_non_indexable", {"reason": "fetch error"}),  # depends on a failed fetch: not verified
              (blocked.id, blocked.url, "blocked_by_robots", {}),
              (blocked.id, blocked.url, "sitemap_non_indexable", {"reason": "blocked by robots.txt"}),  # robots.txt fact: verified
              (link_only_404.id, link_only_404.url, "http_4xx", {"status": 404})]  # counted on the linking pages instead
    rec, ps = calc(pages, issues)
    cov = rec["coverage"]
    assert cov == {"discovered": 13, "assessed": 7, "blocked": 1, "unverified": 3, "restricted": 1, "failed": 1, "percent": 53.8,
                   "limit_reached": False, "undiscovered": 0}
    assert cov["assessed"] + cov["blocked"] + cov["unverified"] + cov["restricted"] + cov["failed"] == cov["discovered"]
    assert rec["status"] == "provisional"
    assert [d["rule"] for d in rec["deductions"]] == ["sitemap_non_indexable"] and ded(rec, "sitemap_non_indexable")["affected"] == 1
    nv = {e["rule"]: e for e in rec["not_verified"]}
    assert set(nv) == {"fetch_error", "page_unverified", "page_access_restricted", "sitemap_non_indexable"}
    assert nv["page_unverified"]["affected"] == 3
    assert all(ps[p.id] is None for p in (blocked, failed, unverified, rate_limited, restricted, not_verified_row, link_only_404))
    assert rec["scored_pages"] == 6


def test_10b_not_applicable_checks_and_unconfirmed_links_do_not_deduct():
    pages = site(10)
    rec, _ = calc(pages, hit("link_unverified", pages, {"count": 3, "links": [{"url": "https://third.party/x"}]}))
    assert rec["score"] == 100.0 and rec["counts"]["not_verified"]["types"] == 1
    assert calc(pages, [])[0]["score"] == 100.0  # a site without hreflang has no hreflang findings, so nothing is deducted


def test_11_boundaries_0_and_100():
    pages = site(10)
    everything = [r for r in RULES if tier_of(r) in ("error", "warning") and RULES[r].scope == "page"]
    rec, ps = calc(pages, [x for r in everything for x in hit(r, pages)])
    assert rec["score"] == 0.0 and rec["points_total"] > 100 and set(ps.values()) == {0.0}
    assert calc(pages, [])[0]["score"] == 100.0
    assert calc([], [])[0]["score"] is None and calc([], [])[0]["status"] == "not_available"


def test_12_same_inputs_always_give_the_same_record():
    pages = site(30)
    issues = hit("h1_missing", pages[:4]) + hit("broken_image", pages[:2]) + [(None, "https://s.test/", "hsts_missing", {})]
    a, b = calc(pages, issues)[0], calc(pages, list(reversed(issues)))[0]
    for k in ("score", "deductions", "counts", "coverage", "related", "notices", "not_verified"):
        assert a[k] == b[k]


def test_site_wide_issue_types_count_as_every_page():
    pages = site(500)
    rec, ps = calc(pages, [(None, "https://s.test/", "https_not_enforced", {}), (None, "https://s.test/", "hsts_missing", {})])
    assert ded(rec, "https_not_enforced")["points"] == 8.0 and ded(rec, "hsts_missing")["points"] == 0.75 and rec["score"] == 91.2
    assert set(ps.values()) == {100.0}  # site-wide findings are not page findings


# ----------------------------------------------------------------------------- small and large websites
SIZES = (1, 3, 10, 100, 1000, 10_000)


@pytest.mark.parametrize("n", SIZES)
def test_scale_same_share_same_deduction_and_floor(n):
    pages = site(n)
    one = calc(pages, hit("http_5xx", pages[:1]))[0]
    assert ded(one, "http_5xx")["points"] >= 20 * sh.FLOOR - 1e-9  # one page always costs at least half the weight
    allp = calc(pages, hit("http_5xx", pages))[0]
    assert ded(allp, "http_5xx")["points"] == 20.0 and allp["score"] == 80.0
    if n >= 10:
        tenth = calc(pages, hit("h1_missing", pages[: n // 10]))[0]
        assert ded(tenth, "h1_missing")["points"] == pytest.approx(2 * sh.share_factor(0.1), abs=1e-4)


@pytest.mark.parametrize("n", (3, 10, 100, 1000))
def test_scale_adding_affected_pages_never_raises_the_score(n):
    pages = site(n)
    last = 101.0
    for k in range(1, n + 1, max(1, n // 25)):
        s = calc(pages, hit("thin_content", pages[:k]) + hit("broken_image", pages[: max(1, k // 2)]))[0]["score"]
        assert s <= last
        last = s


@pytest.mark.parametrize("n", (1, 100, 10_000))
def test_scale_notices_and_unverified_findings_never_change_the_score(n):
    pages = site(n)
    base = calc(pages, hit("img_alt_missing", pages[: max(1, n // 3)]))[0]["score"]
    noisy = calc(pages, hit("img_alt_missing", pages[: max(1, n // 3)]) + hit("not_in_sitemap", pages) + hit("render_blocking", pages)
                 + hit("link_unverified", pages))[0]["score"]
    assert base == noisy


def test_scale_large_site_one_broken_page_versus_small_site():
    small, large = site(10), site(10_000)
    s_small = calc(small, hit("broken_internal_link", small[:1]))[0]["score"]
    s_large = calc(large, hit("broken_internal_link", large[:1]))[0]["score"]
    assert s_small == round(100 - 20 * sh.share_factor(1 / 10), 1) == 86.8 and s_large > s_small  # 1/10 costs more than 1/10,000
    assert s_large == round(100 - 20 * sh.share_factor(1 / 10_000), 1) == 89.9


# ----------------------------------------------------------------------------- reading helpers
def test_summary_labels_legacy_and_competitor_crawls():
    legacy = SimpleNamespace(id=1, competitor_id=None, status="completed", score=74.4, stats={"issues_by_severity": {}})
    s = sh.summary(legacy)
    assert s["legacy"] is True and s["version"] == 1 and s["score"] == 74.4 and s["label"] == "Legacy v1 score"
    assert s["provenance"] == "legacy_snapshot" and "provenance is unknown" in s["provenance_note"] and s["original_score"] is None
    competitor = SimpleNamespace(id=2, competitor_id=5, status="completed", score=90.0, stats={})
    assert sh.summary(competitor) is None and sh.ai_context(competitor) == {"site_health_v2": None}


def test_not_available_headline_and_ai_labels():
    pages = [P(i) for i in range(4)] + [P(100 + i, status_code=403, indexability_reason="access restricted") for i in range(6)]
    rec, _ = calc(pages, [])
    c = _crawl(rec, score=96.0)
    s = sh.summary(c)
    assert s["status"] == "not_available" and s["score"] is None and s["legacy_v1_score"] == 96.0
    ctx = sh.ai_context(c)["site_health_v2"]
    assert ctx["label"] == "Site Health v2" and ctx["score"] is None and "Not the legacy v1 score" in ctx["note"]


def test_score_change_refuses_to_mix_formulas():
    pages = site(10)
    v2 = _crawl(calc(pages, [])[0], cid=2)
    legacy = SimpleNamespace(id=1, competitor_id=None, status="completed", score=70.0, stats={})
    ch = sh.score_change(v2, legacy)
    assert ch["change"] is None and ch["formula_changed"] is True and "v1 → v2" in ch["note"]
    assert sh.explain_change(v2, legacy)["items"] == [] and sh.comparable(v2, legacy) is False
