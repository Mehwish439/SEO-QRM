"""Stage 5, component 2: crawlability and indexability checks (deterministic, listed, never scored)."""
from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import delete, select

from app.audit import site_health
from app.audit.analysis import score_pages
from app.audit.rules import RULES, STAGE5_RULES, tier_of
from app.db import session_scope
from app.models import Crawl, Issue, Page

from .technical_helpers import crawl, issues, page, site, urls_with, user

B = "https://shop.test"


def _site(client, auth, fixture_site, name):
    return site(client, auth, fixture_site, name)


def test_links_to_noindex_and_canonicalised_pages_are_reported_on_the_linking_page(client, auth, fixture_site):
    sid = _site(client, auth, fixture_site, "Tech A1")
    pages = [page(f"{B}/"), page(f"{B}/about/"),
             page(f"{B}/login/", indexable=False, indexability_reason="noindex", meta_robots="noindex"),
             page(f"{B}/shoes/?colour=red", indexable=False, indexability_reason="canonicalised", canonical=f"{B}/shoes/"),
             page(f"{B}/shoes/")]
    links = [(f"{B}/", f"{B}/about/"), (f"{B}/", f"{B}/login/", "Log in"), (f"{B}/about/", f"{B}/shoes/?colour=red"),
             (f"{B}/", f"{B}/shoes/"),
             (f"{B}/shoes/?colour=red", f"{B}/shoes/"),       # copy linking back to its canonical: fine
             (f"{B}/login/", f"{B}/login/")]                   # self link: ignored
    cid = crawl(sid, pages, links)
    found = {i["url"]: i["details"] for i in issues(cid, "link_to_non_indexable")}
    assert set(found) == {f"{B}/", f"{B}/about/"}
    assert found[f"{B}/"]["links"] == [{"url": f"{B}/login/", "reason": "noindex", "anchor": "Log in"}]
    assert found[f"{B}/about/"]["links"][0]["canonical"] == f"{B}/shoes/"


def test_noindex_with_a_canonical_elsewhere_is_a_conflict_but_self_canonical_is_not(client, auth, fixture_site):
    sid = _site(client, auth, fixture_site, "Tech A2")
    pages = [page(f"{B}/"),
             page(f"{B}/a/", indexable=False, indexability_reason="noindex", meta_robots="noindex, follow", canonical=f"{B}/"),
             page(f"{B}/b/", indexable=False, indexability_reason="noindex", meta_robots="noindex", canonical=f"{B}/b/"),
             page(f"{B}/c/", indexable=False, indexability_reason="noindex", meta_robots=None, canonical=f"{B}/",
                  data={"x_robots_tag": "noindex"})]
    cid = crawl(sid, pages, [(f"{B}/", f"{B}/a/"), (f"{B}/", f"{B}/b/"), (f"{B}/", f"{B}/c/")])
    assert urls_with(cid, "noindex_canonical_conflict") == {f"{B}/a/", f"{B}/c/"}


def test_nofollow_is_read_from_the_meta_tag_and_the_header(client, auth, fixture_site):
    sid = _site(client, auth, fixture_site, "Tech A3")
    pages = [page(f"{B}/"), page(f"{B}/m/", meta_robots="index, nofollow"), page(f"{B}/h/", data={"x_robots_tag": "googlebot: none"}),
             page(f"{B}/ok/", meta_robots="index, follow, max-image-preview:large")]
    cid = crawl(sid, pages, [(f"{B}/", f"{B}/m/"), (f"{B}/", f"{B}/h/"), (f"{B}/", f"{B}/ok/")])
    assert urls_with(cid, "meta_nofollow") == {f"{B}/m/", f"{B}/h/"}


def test_canonical_to_other_host_and_to_uncrawled_url(client, auth, fixture_site):
    sid = _site(client, auth, fixture_site, "Tech A4")
    pages = [page(f"{B}/"),
             page(f"{B}/syndicated/", indexable=False, indexability_reason="canonicalised", canonical="https://news.example/story"),
             page(f"{B}/www/", indexable=False, indexability_reason="canonicalised", canonical="https://www.shop.test/www/"),
             page(f"{B}/old/", indexable=False, indexability_reason="canonicalised", canonical=f"{B}/never-crawled/")]
    cid = crawl(sid, pages, [(f"{B}/", p["url"]) for p in pages[1:]])
    assert urls_with(cid, "canonical_other_host") == {f"{B}/syndicated/", f"{B}/www/"}
    nc = issues(cid, "canonical_not_crawled")
    assert [i["url"] for i in nc] == [f"{B}/old/"] and nc[0]["details"]["canonical"] == f"{B}/never-crawled/"


def test_sitemap_urls_not_crawled_are_listed_only_when_the_crawl_was_complete(client, auth, fixture_site):
    sid = _site(client, auth, fixture_site, "Tech A5")
    pages = [page(f"{B}/"), page(f"{B}/a/")]
    sm = [f"{B}/", f"{B}/a/", f"{B}/gone/", f"{B}/other/"]
    cid = crawl(sid, pages, [(f"{B}/", f"{B}/a/")], sitemap_urls=sm)
    found = issues(cid, "sitemap_url_not_crawled")
    assert len(found) == 1 and found[0]["page_id"] is None and found[0]["details"]["count"] == 2
    assert set(found[0]["details"]["other_urls"]) == {f"{B}/gone/", f"{B}/other/"}
    limited = crawl(sid, pages, [(f"{B}/", f"{B}/a/")], sitemap_urls=sm, limit_hit=True)
    assert issues(limited, "sitemap_url_not_crawled") == []  # expected when the page limit stopped the crawl
    with session_scope() as db:
        assert db.get(Crawl, limited).stats["technical"]["crawlability"]["sitemap_urls_not_crawled"] == 2


def test_clean_site_has_no_new_findings(client, auth, fixture_site):
    sid = _site(client, auth, fixture_site, "Tech A6")
    pages = [page(f"{B}/"), page(f"{B}/a/"), page(f"{B}/b/")]
    cid = crawl(sid, pages, [(f"{B}/", f"{B}/a/"), (f"{B}/", f"{B}/b/"), (f"{B}/a/", f"{B}/b/")])
    assert not [i for i in issues(cid) if i["rule"] in STAGE5_RULES]


def test_new_findings_never_change_either_score(client, auth, fixture_site):
    sid = _site(client, auth, fixture_site, "Tech A7")
    pages = [page(f"{B}/"), page(f"{B}/login/", indexable=False, indexability_reason="noindex", meta_robots="noindex, nofollow",
                                  canonical=f"{B}/"), page(f"{B}/x/", canonical="https://elsewhere.example/x")]
    cid = crawl(sid, pages, [(f"{B}/", f"{B}/login/"), (f"{B}/", f"{B}/x/")], sitemap_urls=[f"{B}/", f"{B}/missing/"])
    assert {i["rule"] for i in issues(cid)} & STAGE5_RULES >= {"link_to_non_indexable", "noindex_canonical_conflict", "meta_nofollow",
                                                                "sitemap_url_not_crawled"}
    assert all(tier_of(r) == "notice" for r in STAGE5_RULES)
    with session_scope() as db:
        c = db.get(Crawl, cid)
        v1 = c.score
        pages_, all_issues = site_health._load(db, cid)
        with_new, _ = site_health.compute(pages_, all_issues)
        without, _ = site_health.compute(pages_, [i for i in all_issues if i[2] not in STAGE5_RULES])
        assert with_new["score"] == without["score"] and with_new["deductions"] == without["deductions"]
        db.execute(delete(Issue).where(Issue.crawl_id == cid, Issue.rule_id.in_(STAGE5_RULES)))
        cols = (Page.id, Page.is_html, Page.status_code, Page.blocked_by_robots, Page.in_sitemap, Page.found_via, Page.indexability_reason)
        rows = [SimpleNamespace(**r._mapping) for r in db.execute(select(*cols).where(Page.crawl_id == cid))]
        assert score_pages(db, cid, rows)[0] == v1
        db.rollback()


def test_reanalysis_does_not_duplicate_findings(client, auth, fixture_site):
    from app.audit.analysis import analyse_crawl
    from app.crawler.sitemaps import SitemapReport
    sid = _site(client, auth, fixture_site, "Tech A8")
    pages = [page(f"{B}/"), page(f"{B}/m/", meta_robots="nofollow")]
    cid = crawl(sid, pages, [(f"{B}/", f"{B}/m/")])
    analyse_crawl(cid, sitemap=SitemapReport(urls={f"{B}/": {}, f"{B}/m/": {}}))
    assert len(issues(cid, "meta_nofollow")) == 1


def test_findings_stay_inside_their_own_project(client, auth, fixture_site):
    other = user(client, "tech-a-other@example.com")
    mine = _site(client, auth, fixture_site, "Tech A9")
    theirs = _site(client, other, fixture_site, "Tech A9 other")
    a = crawl(mine, [page(f"{B}/"), page(f"{B}/m/", meta_robots="nofollow")], [(f"{B}/", f"{B}/m/")])
    b = crawl(theirs, [page(f"{B}/"), page(f"{B}/n/", meta_robots="nofollow")], [(f"{B}/", f"{B}/n/")])
    assert urls_with(a, "meta_nofollow") == {f"{B}/m/"} and urls_with(b, "meta_nofollow") == {f"{B}/n/"}
    assert client.get(f"/api/crawls/{b}/issues/meta_nofollow", headers=auth).status_code == 404
    assert RULES["meta_nofollow"].severity == "low"
