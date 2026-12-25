"""Stage 5, component 4: page architecture, internal link support and URL structure."""
from __future__ import annotations

from datetime import date, timedelta

from app.db import session_scope
from app.models import Crawl, GscRow

from .technical_helpers import crawl, issues, page, site, urls_with, user

B = "https://shop.test"


def gsc(site_id: int, rows: dict[str, tuple[float, float]], days_back: int = 3) -> None:
    """rows: {page_url: (clicks, impressions)} stored as daily 'page' rows."""
    with session_scope() as db:
        for url, (clicks, imps) in rows.items():
            db.add(GscRow(site_id=site_id, dataset="page", day=date.today() - timedelta(days=days_back), page=url, clicks=clicks,
                          impressions=imps, source="api"))


def eight_pages():
    return [page(f"{B}/")] + [page(f"{B}/p{i}/") for i in range(1, 8)]


def hub_links(extra=()):
    return [(f"{B}/", f"{B}/p{i}/") for i in range(1, 8)] + list(extra)


def test_without_search_console_importance_is_never_guessed(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech C1")
    cid = crawl(sid, eight_pages(), hub_links())
    assert issues(cid, "important_page_weak_links") == [] and issues(cid, "search_page_not_crawled") == []
    with session_scope() as db:
        assert db.get(Crawl, cid).stats["technical"]["architecture"]["search_console_pages"] == 0


def test_most_visible_pages_with_few_internal_links_are_reported(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech C2")
    gsc(sid, {f"{B}/p1/": (30, 900), f"{B}/p2/": (20, 800), f"{B}/p3/": (1, 40), f"{B}/p4/": (0, 10)})
    extra = [(f"{B}/p3/", f"{B}/p2/"), (f"{B}/p4/", f"{B}/p2/")]  # p2 gets 3 inlinks, p1 only the hub link
    cid = crawl(sid, eight_pages(), hub_links(extra))
    found = issues(cid, "important_page_weak_links")
    assert [i["url"] for i in found] == [f"{B}/p1/"]
    d = found[0]["details"]
    assert d["impressions"] == 900 and d["clicks"] == 30 and d["inlinks"] == 1 and "top 25%" in d["basis"]


def test_low_impression_pages_are_never_important(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech C3")
    gsc(sid, {f"{B}/p1/": (0, 12), f"{B}/p2/": (0, 30)})
    cid = crawl(sid, eight_pages(), hub_links())
    assert issues(cid, "important_page_weak_links") == []


def test_search_pages_the_crawl_did_not_find(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech C4")
    gsc(sid, {f"{B}/p1/": (5, 100), f"{B}/lost/": (2, 60), f"{B}/rare/": (0, 4), "https://www.shop.test/twin/": (0, 20),
              "https://other.example/x/": (9, 500), "http://[bad": (1, 99)})
    cid = crawl(sid, eight_pages(), hub_links())
    found = issues(cid, "search_page_not_crawled")
    assert len(found) == 1 and found[0]["page_id"] is None
    assert [lk["url"] for lk in found[0]["details"]["links"]] == [f"{B}/lost/", "https://www.shop.test/twin/"]
    limited = crawl(sid, eight_pages(), hub_links(), limit_hit=True)
    assert issues(limited, "search_page_not_crawled") == []


def test_search_console_data_of_another_project_is_never_used(client, auth, fixture_site):
    other = user(client, "tech-c-other@example.com")
    mine = site(client, auth, fixture_site, "Tech C5")
    theirs = site(client, other, fixture_site, "Tech C5 other")
    gsc(theirs, {f"{B}/p1/": (30, 900), f"{B}/lost/": (3, 80)})
    cid = crawl(mine, eight_pages(), hub_links())
    assert issues(cid, "important_page_weak_links") == [] and issues(cid, "search_page_not_crawled") == []


def test_urls_differing_only_by_slash_or_case_are_duplicates_unless_canonicalised(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech C6")
    pages = [page(f"{B}/"), page(f"{B}/Shoes"), page(f"{B}/shoes/"),
             page(f"{B}/bags/"), page(f"{B}/bags", indexable=False, indexability_reason="canonicalised", canonical=f"{B}/bags/")]
    cid = crawl(sid, pages, [(f"{B}/", p["url"]) for p in pages[1:]])
    assert urls_with(cid, "url_variant_duplicate") == {f"{B}/Shoes", f"{B}/shoes/"}


def test_mixed_trailing_slash_convention(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech C7")
    pages = [page(f"{B}/")] + [page(f"{B}/s{i}/") for i in range(8)] + [page(f"{B}/n1"), page(f"{B}/n2"), page(f"{B}/feed.xml")]
    cid = crawl(sid, pages, [(f"{B}/", p["url"]) for p in pages[1:]])
    found = issues(cid, "url_slash_inconsistent")
    assert len(found) == 1 and found[0]["details"]["other_urls"] == [f"{B}/n1", f"{B}/n2"]
    assert found[0]["details"]["main_style"] == "with trailing slash" and found[0]["details"]["pages_checked"] == 10


def test_a_single_odd_url_is_not_called_a_convention_problem(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech C8")
    pages = [page(f"{B}/")] + [page(f"{B}/s{i}/") for i in range(9)] + [page(f"{B}/n1")]
    cid = crawl(sid, pages, [(f"{B}/", p["url"]) for p in pages[1:]])
    assert issues(cid, "url_slash_inconsistent") == []
