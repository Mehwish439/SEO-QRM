"""Stage 5, component 5: on-page technical signals added on top of the existing title/meta/H1/image rules."""
from __future__ import annotations

from app.audit import technical_meta as tm

from .technical_helpers import crawl, issues, page, site, urls_with

B = "https://shop.test"


def test_empty_headings_are_reported_with_their_levels(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech D1")
    heads = [{"level": 1, "text": "Shoes"}, {"level": 2, "text": "  "}, {"level": 3, "text": ""}, {"level": 2, "text": "Care"}]
    pages = [page(f"{B}/"), page(f"{B}/a/", data={"headings": heads}), page(f"{B}/b/", data={"headings": heads[:1]})]
    cid = crawl(sid, pages, [(f"{B}/", f"{B}/a/"), (f"{B}/", f"{B}/b/")])
    found = issues(cid, "heading_empty")
    assert [i["url"] for i in found] == [f"{B}/a/"] and found[0]["details"] == {"count": 2, "levels": ["H2", "H3"]}
    ev = tm.evidence("heading_empty", found[0]["details"])
    assert [i["note"] for i in ev["items"]["levels"]] == ["H2", "H3"]


def test_pagination_links_to_errors_or_redirects_are_reported_and_uncrawled_targets_are_not(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech D2")
    pages = [page(f"{B}/blog/"),
             page(f"{B}/blog/page/2/", data={"rel_prev": f"{B}/blog/", "rel_next": f"{B}/blog/page/3/"}),
             page(f"{B}/blog/page/3/", status_code=404, is_html=False, indexable=False, indexability_reason="client error"),
             page(f"{B}/news/page/2/", data={"rel_next": f"{B}/news/page/3/"}),          # page 3 not crawled: unknown, not claimed
             page(f"{B}/old/page/2/", data={"rel_prev": f"{B}/old/"}),
             page(f"{B}/old/", status_code=301, is_html=False, redirect_to=f"{B}/blog/", indexable=False, indexability_reason="redirect")]
    cid = crawl(sid, pages, [(f"{B}/blog/", p["url"]) for p in pages[1:]])
    found = {i["url"]: i["details"]["links"] for i in issues(cid, "pagination_link_broken")}
    assert set(found) == {f"{B}/blog/page/2/", f"{B}/old/page/2/"}
    assert found[f"{B}/blog/page/2/"] == [{"rel": "next", "url": f"{B}/blog/page/3/", "status": 404, "redirects_to": None}]
    assert found[f"{B}/old/page/2/"][0]["redirects_to"] == f"{B}/blog/"


def test_existing_on_page_rules_are_unchanged(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech D3")
    pages = [page(f"{B}/", title="Same", h1="Same"), page(f"{B}/a/", title="Same", h1="Same")]
    cid = crawl(sid, pages, [(f"{B}/", f"{B}/a/")])
    assert urls_with(cid, "title_duplicate") == {f"{B}/", f"{B}/a/"} and urls_with(cid, "h1_duplicate") == {f"{B}/", f"{B}/a/"}
    assert issues(cid, "heading_empty") == [] and issues(cid, "pagination_link_broken") == []
