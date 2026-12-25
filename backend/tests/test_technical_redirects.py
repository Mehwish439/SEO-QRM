"""Stage 5, component 3: HTTP status and redirect intelligence (deterministic, listed, never scored)."""
from __future__ import annotations

from app.db import session_scope
from app.models import Crawl

from .technical_helpers import crawl, issues, page, site, urls_with

B = "https://shop.test"


def redirect(url: str, to: str, status: int = 301) -> dict:
    return page(url, status_code=status, is_html=False, redirect_to=to, indexable=False, indexability_reason="redirect",
                title=None, meta_description=None, h1=None, canonical=None, in_sitemap=False, content_hash=None)


def test_https_to_http_hop_in_a_redirect_chain_is_reported(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech B1")
    pages = [page(f"{B}/"), page(f"{B}/new/"),
             redirect(f"{B}/old/", "http://shop.test/mid/"), redirect("http://shop.test/mid/", f"{B}/new/"),
             redirect(f"{B}/fine/", f"{B}/new/")]
    cid = crawl(sid, pages, [(f"{B}/", f"{B}/new/"), (f"{B}/", f"{B}/old/"), (f"{B}/", f"{B}/fine/")])
    found = issues(cid, "redirect_https_to_http")
    assert [i["url"] for i in found] == [f"{B}/old/"]
    assert found[0]["details"]["insecure_hop"] == "http://shop.test/mid/"
    assert f"{B}/old/" in urls_with(cid, "redirect_chain")  # the existing chain rule still fires alongside


def test_redirect_to_another_domain_but_not_to_the_www_twin(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech B2")
    pages = [page(f"{B}/"), redirect(f"{B}/book/", "https://booking.example/shop-test", 302),
             redirect(f"{B}/w/", "https://www.shop.test/w/"), page("https://www.shop.test/w/", canonical="https://www.shop.test/w/")]
    cid = crawl(sid, pages, [(f"{B}/", f"{B}/book/"), (f"{B}/", f"{B}/w/")])
    found = issues(cid, "redirect_other_host")
    assert [i["url"] for i in found] == [f"{B}/book/"]
    assert found[0]["details"] == {"target": "https://booking.example/shop-test", "host": "booking.example", "status": 302}


def test_links_to_http_or_the_www_twin_are_reported_but_subdomains_are_not(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech B3")
    pages = [page(f"{B}/"), page(f"{B}/a/"), page(f"{B}/b/")]
    links = [(f"{B}/", "http://shop.test/a/"), (f"{B}/", "https://www.shop.test/b/"), (f"{B}/", "https://blog.shop.test/"),
             (f"{B}/", f"{B}/a/"), (f"{B}/a/", f"{B}/b/"), (f"{B}/", "mailto:hi@shop.test")]
    cid = crawl(sid, pages, links)
    found = issues(cid, "link_wrong_origin")
    assert [i["url"] for i in found] == [f"{B}/"]
    d = found[0]["details"]
    assert d["main_origin"] == "https://shop.test" and d["count"] == 2
    assert {lk["url"] for lk in d["links"]} == {"http://shop.test/a/", "https://www.shop.test/b/"}


def test_main_origin_follows_the_start_redirect_to_the_www_twin(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech B4")
    W = "https://www.shop.test"
    pages = [redirect(f"{B}/", f"{W}/"), page(f"{W}/", canonical=f"{W}/"), page(f"{W}/a/", canonical=f"{W}/a/")]
    cid = crawl(sid, pages, [(f"{W}/", f"{W}/a/"), (f"{W}/a/", f"{B}/")], start_url=f"{B}/")
    found = issues(cid, "link_wrong_origin")
    assert [i["url"] for i in found] == [f"{W}/a/"] and found[0]["details"]["main_origin"] == W


def test_redirect_counts_split_permanent_and_temporary(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech B5")
    pages = [page(f"{B}/"), page(f"{B}/t/"), redirect(f"{B}/p1/", f"{B}/t/", 301), redirect(f"{B}/p2/", f"{B}/t/", 308),
             redirect(f"{B}/t1/", f"{B}/t/", 302), redirect(f"{B}/t2/", f"{B}/t/", 307)]
    cid = crawl(sid, pages, [(f"{B}/", p["url"]) for p in pages[1:]])
    with session_scope() as db:
        r = db.get(Crawl, cid).stats["technical"]["redirects"]
    assert r["permanent"] == 2 and r["temporary"] == 2 and r["by_status"] == {"301": 1, "308": 1, "302": 1, "307": 1}
    assert urls_with(cid, "redirect_temporary") == set()  # set while crawling, not by the analysis: untouched here
    assert urls_with(cid, "redirect_other_host") == set() and urls_with(cid, "redirect_https_to_http") == set()


def test_redirect_loops_are_left_to_the_existing_rule(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech B6")
    pages = [page(f"{B}/"), redirect(f"{B}/x/", "http://shop.test/y/"), redirect("http://shop.test/y/", f"{B}/x/")]
    cid = crawl(sid, pages, [(f"{B}/", f"{B}/x/")])
    assert f"{B}/x/" in urls_with(cid, "redirect_loop")
    assert urls_with(cid, "redirect_https_to_http") == set() and urls_with(cid, "redirect_other_host") == set()


def test_malformed_urls_do_not_break_the_checks(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech B7")
    pages = [page(f"{B}/"), redirect(f"{B}/bad/", "http://[::1"), page(f"{B}/c/", canonical="http://[broken")]
    cid = crawl(sid, pages, [(f"{B}/", "https://[oops/"), (f"{B}/", f"{B}/bad/"), (f"{B}/", f"{B}/c/")])
    assert isinstance(issues(cid), list)  # analysis completed
