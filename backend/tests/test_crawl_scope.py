"""Crawl scope: directory boundaries, www/scheme twins, subdomains, subdomain + directory projects and project isolation, through
every discovery route (links, sitemaps, canonicals, hreflang, redirects). A local multi-host fixture serves several "websites"
on one port; host names ending in .test resolve to 127.0.0.1 inside this test process only. No live website is contacted."""
from __future__ import annotations

import socket
from urllib.parse import urlsplit

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from sqlalchemy import select

from app.crawler.sitemaps import SitemapFile, SitemapReport, scoped_report
from app.crawler.urls import Scope, scope_prefix
from app.db import session_scope
from app.models import Crawl, Issue, Link, Page, Recommendation
from tests.conftest import wait_for_job
from tests.fixture_site import FixtureServer

CFG = {"max_urls": 80, "delay_ms": 0, "concurrency": 4, "retries": 0, "timeout_s": 5, "check_images": False, "check_external_links": False}


# ----------------------------------------------------------------------------- unit: the scope rules
def test_scope_prefix_needs_an_explicit_directory():
    assert scope_prefix("/") == "/" and scope_prefix("") == "/"
    assert scope_prefix("/imc/") == "/imc/" and scope_prefix("/services/healthcare/") == "/services/healthcare/"
    for page_address in ("/imc", "/home", "/big/0", "/blog/index.html"):  # ambiguous: whole host unless the server redirects
        assert scope_prefix(page_address) == "/"


def test_directory_boundaries_are_segment_based():
    s = Scope("https://example.com/imc/")
    for url in ("https://example.com/imc", "https://example.com/imc/", "https://example.com/imc/a/b?x=1", "https://www.example.com/imc/x",
                "http://example.com/imc/x"):
        assert s.classify(url) == "internal", url
    for url in ("https://example.com/", "https://example.com/imc-old/", "https://example.com/imcfoo", "https://example.com/im",
                "https://example.com/IMC/", "https://example.com/imc%2Fx", "https://example.com:8443/imc/"):
        assert s.classify(url) == "out_of_scope", url
    assert s.classify("https://blog.example.com/imc/") == "external" and s.classify("https://other.com/imc/") == "external"


def test_nested_directory_and_narrowing():
    s = Scope("https://example.com/services/healthcare/")
    assert s.contains("https://example.com/services/healthcare/x") and not s.contains("https://example.com/services/other/")
    assert not s.contains("https://example.com/services/")
    s2 = Scope("https://example.com/imc")
    assert s2.prefix == "/" and s2.contains("https://example.com/")  # until the server shows /imc is a directory
    s2.narrow("/imc/")
    assert not s2.contains("https://example.com/") and s2.contains("https://example.com/imc/x")


def test_hosts_subdomains_and_ports():
    root = Scope("https://example.com/")
    assert root.contains("https://www.example.com/x") and root.contains("http://example.com/x")
    assert not root.contains("https://blog.example.com/") and root.classify("https://example.com:8080/") == "out_of_scope"
    blog = Scope("https://blog.example.com/")
    assert not blog.contains("https://example.com/") and not blog.contains("https://shop.example.com/")
    wide = Scope("https://example.com/", include_subdomains=True)
    assert wide.contains("https://blog.example.com/") and not wide.contains("https://other.com/")
    legacy = Scope("https://example.com/imc/", path_scope=False)  # competitor crawls: original host-only behaviour
    assert legacy.contains("https://example.com/") and legacy.contains("https://example.com:8080/")


def test_scoped_sitemap_report_keeps_only_project_files():
    root_index = SitemapFile(url="https://h.test/sitemap_index.xml", status=200, kind="index", url_count=1, source="robots.txt")
    root_set = SitemapFile(url="https://h.test/page-sitemap.xml", status=200, kind="urlset", url_count=2, source="index https://h.test/sitemap_index.xml")
    imc = SitemapFile(url="https://h.test/imc/wp-sitemap.xml", status=200, kind="urlset", url_count=1, source="project directory")
    rep = SitemapReport(files=[imc, root_index, root_set], urls={
        "https://h.test/": {"sitemap": root_set.url}, "https://h.test/about/": {"sitemap": root_set.url},
        "https://h.test/imc/": {"sitemap": imc.url}})
    out = scoped_report(rep, Scope("https://h.test/imc/").contains, "https://h.test/imc/")
    assert [f.url for f in out.files] == [imc.url] and list(out.urls) == ["https://h.test/imc/"] and out.outside_scope == 2
    assert out.to_dict()["outside_project_scope"] == 2 and "outside_project_scope" not in rep.to_dict()


# ----------------------------------------------------------------------------- the multi-host fixture
P: dict = {}


def u(host: str, path: str) -> str:
    return f"http://{host}:{P['port']}{path}"


def page(title, links=(), canonical=None, hreflang=()):
    can = f'<link rel="canonical" href="{canonical}">' if canonical else ""
    alt = "".join(f'<link rel="alternate" hreflang="{lang}" href="{href}">' for lang, href in hreflang)
    a = "".join(f'<a href="{h}">link {i}</a> ' for i, h in enumerate(links))
    return HTMLResponse(f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{title}</title>'
                        f'<meta name="description" content="{title}: a description long enough for the checks.">{can}{alt}'
                        f'<meta name="viewport" content="width=device-width"></head><body><h1>{title}</h1>'
                        f'<p>{"Words about this page. " * 60}</p>{a}</body></html>')


def urlset(*locs):
    return Response("<?xml version='1.0'?><urlset xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'>"
                    + "".join(f"<url><loc>{x}</loc></url>" for x in locs) + "</urlset>", media_type="application/xml")


def example(path, q, host):
    """example.test: a root site with an independent site in /imc/ (like a WordPress sub-directory install). www.example.test
    serves the same content without redirecting (a duplicate copy)."""
    E = "example.test"
    routes = {
        "/robots.txt": lambda: PlainTextResponse(f"User-agent: *\nDisallow: /private/\nSitemap: {u(E, '/sitemap.xml')}\n"),
        "/sitemap.xml": lambda: urlset(u(E, "/"), u(E, "/about/"), u(E, "/root-only/"), u(E, "/imc/"), u(E, "/imc-old/")),
        "/": lambda: page("Root home", ["/about/", "/imc/", "/imc-old/", u("www.example.test", "/about/"), "/private/x/"]),
        "/about/": lambda: page("Root about", ["/"]), "/root-only/": lambda: page("Root only in root sitemap", ["/"]),
        "/contact/": lambda: page("Root contact", ["/"]), "/imc-old/": lambda: page("Old IMC (not IMC)", ["/"]),
        "/page": lambda: page("A page address (no redirect)", ["/about/"]),
        "/imc": lambda: RedirectResponse("/imc/", 301),
        "/imc/": lambda: page("IMC home", ["/imc/services/", "/imc/contact/", "/", "/imc-old/", "/imc/fr/"], canonical=u(E, "/imc/"),
                              hreflang=[("de", u(E, "/de/imc/"))]),
        "/imc/services/": lambda: page("IMC services", ["/imc/"], canonical=u(E, "/about/")),
        "/imc/contact/": lambda: RedirectResponse("/contact/", 301),
        "/imc/fr/": lambda: page("IMC French", ["/imc/"]),
        "/imc/wp-sitemap.xml": lambda: urlset(u(E, "/imc/"), u(E, "/imc/services/"), u(E, "/imc/hidden/"), u(E, "/imc/fr/")),
        "/imc/hidden/": lambda: page("IMC page listed only in the IMC sitemap", ["/imc/"]),
        "/moved/": lambda: RedirectResponse("/elsewhere/", 301), "/elsewhere/": lambda: page("Elsewhere", ["/"]),
    }
    return routes[path]() if path in routes else HTMLResponse("not found", 404)


def blog(path, q, host):
    B = "blog.example.test"
    routes = {"/robots.txt": lambda: PlainTextResponse(f"User-agent: *\nSitemap: {u(B, '/sitemap.xml')}\n"),
              "/sitemap.xml": lambda: urlset(u(B, "/"), u(B, "/post-1/"), u("example.test", "/about/")),
              "/": lambda: page("Blog home", ["/post-1/", u("example.test", "/"), u("shop.example.test", "/products/")]),
              "/post-1/": lambda: page("Blog post", ["/"])}
    return routes[path]() if path in routes else HTMLResponse("not found", 404)


def shop(path, q, host):
    S = "shop.example.test"
    routes = {"/robots.txt": lambda: PlainTextResponse(f"User-agent: *\nSitemap: {u(S, '/sitemap.xml')}\n"),
              "/sitemap.xml": lambda: urlset(u(S, "/products/a/"), u(S, "/about-shop/"), u(S, "/products-old/")),
              "/products/": lambda: page("Products", ["/products/a/", "/cart/", "/products-old/"]),
              "/products/a/": lambda: page("Product A", ["/products/"]), "/cart/": lambda: page("Cart", ["/"]),
              "/about-shop/": lambda: page("About shop", ["/"]), "/products-old/": lambda: page("Old products", ["/"])}
    return routes[path]() if path in routes else HTMLResponse("not found", 404)


def redir(path, q, host):
    """redir.test: www.redir.test redirects every URL to the apex (the common, correct set-up)."""
    if host.startswith("www."):
        return RedirectResponse(u("redir.test", path), 301)
    routes = {"/robots.txt": lambda: PlainTextResponse("User-agent: *\n"),
              "/": lambda: page("Redir home", ["/a/", u("www.redir.test", "/b/")]), "/a/": lambda: page("A", ["/"]),
              "/b/": lambda: page("B", ["/"])}
    return routes[path]() if path in routes else HTMLResponse("not found", 404)


def another(path, q, host):
    routes = {"/robots.txt": lambda: PlainTextResponse("User-agent: *\n"), "/": lambda: page("Another business", ["/x/"]),
              "/x/": lambda: page("Another x", ["/"])}
    return routes[path]() if path in routes else HTMLResponse("not found", 404)


HOSTS = {"example.test": example, "www.example.test": example, "blog.example.test": blog, "shop.example.test": shop,
         "redir.test": redir, "www.redir.test": redir, "anotherbusiness.test": another}


@pytest.fixture(scope="module")
def multihost():
    app = FastAPI()

    @app.api_route("/{full:path}", methods=["GET", "HEAD"])
    async def anyhost(full: str, request: Request):
        host = (request.headers.get("host") or "").split(":")[0]
        handler = HOSTS.get(host)
        return handler("/" + full, dict(request.query_params), host) if handler else HTMLResponse("unknown host", 404)

    real = socket.getaddrinfo

    def gai(host, *a, **k):
        return real("127.0.0.1", *a, **k) if isinstance(host, str) and host.endswith(".test") else real(host, *a, **k)

    socket.getaddrinfo = gai
    srv = FixtureServer(asgi=app).start()
    P["port"] = srv.port
    try:
        yield srv
    finally:
        srv.stop()
        socket.getaddrinfo = real


def crawl_project(client, auth, name, start, extra=None):
    sid = client.post("/api/sites", headers=auth, json={"name": name, "url": start}).json()["id"]
    r = client.post(f"/api/sites/{sid}/crawls", headers=auth, json={**CFG, **(extra or {})})
    assert r.status_code == 202, r.text
    return sid, r.json()["id"], r.json()["job_id"]


def finish(client, auth, job_id):
    assert wait_for_job(client, auth, job_id)["status"] == "completed"


def records(crawl_id, site_id):
    with session_scope() as db:
        crawl = db.get(Crawl, crawl_id)
        pages = {p.url: p.found_via for p in db.scalars(select(Page).where(Page.crawl_id == crawl_id))}
        issues = db.execute(select(Issue.url, Issue.rule_id).where(Issue.crawl_id == crawl_id)).all()
        recs = list(db.scalars(select(Recommendation.url).where(Recommendation.site_id == site_id)))
        links = db.execute(select(Link.target_url, Link.is_internal).where(Link.crawl_id == crawl_id)).all()
        return {"stats": dict(crawl.stats or {}), "pages": pages, "issues": issues, "recs": recs, "links": links}


def paths(pages, host):
    return {urlsplit(x).path for x in pages if urlsplit(x).hostname == host}


@pytest.fixture(scope="module")
def projects(client, auth, multihost):
    """Six projects crawled at the same time (the job runner runs up to three at once)."""
    started = {
        "root": crawl_project(client, auth, "Root", u("example.test", "/")),
        "imc": crawl_project(client, auth, "IMC", u("example.test", "/imc")),  # entered without the slash, as in production
        "blog": crawl_project(client, auth, "Blog", u("blog.example.test", "/")),
        "shop": crawl_project(client, auth, "Shop products", u("shop.example.test", "/products/")),
        "redir": crawl_project(client, auth, "Redir via www", u("www.redir.test", "/")),
        "another": crawl_project(client, auth, "Another", u("anotherbusiness.test", "/")),
    }
    for _sid, _cid, job in started.values():
        finish(client, auth, job)
    return {k: {"sid": sid, "cid": cid, **records(cid, sid)} for k, (sid, cid, _j) in started.items()}


# ----------------------------------------------------------------------------- directory project (WordPress sub-directory style)
def test_directory_project_crawls_only_its_directory(projects):
    imc = projects["imc"]
    assert paths(imc["pages"], "example.test") == {"/imc", "/imc/", "/imc/services/", "/imc/contact/", "/imc/fr/", "/imc/hidden/"}
    assert all(urlsplit(x).hostname == "example.test" for x in imc["pages"])  # no www copy, no other host
    scope = imc["stats"]["scope"]
    assert scope["prefix"] == "/imc/" and scope["path_scoped"] is True and scope["start_redirect_outside"] is None


def test_every_discovery_route_is_gated(projects):
    s = projects["imc"]["stats"]["scope"]
    ex = s["out_of_scope_examples"]
    assert u("example.test", "/") in ex["links"] and u("example.test", "/imc-old/") in ex["links"]  # links (and the boundary)
    assert ex["canonicals"] == [u("example.test", "/about/")]  # canonical outside the directory
    assert ex["redirects"] == [u("example.test", "/contact/")]  # redirect out of the directory
    assert ex["hreflang"] == [u("example.test", "/de/imc/")]
    assert u("example.test", "/root-only/") in ex["sitemap"] and u("example.test", "/about/") in ex["sitemap"]  # root sitemap entries
    out_links = {t for t, internal in projects["imc"]["links"] if not internal}
    assert {u("example.test", "/"), u("example.test", "/imc-old/")} <= out_links  # recorded as links, never as internal


def test_directory_project_finds_its_own_sitemap_and_sitemap_rules_use_it(projects):
    imc = projects["imc"]
    sm = imc["stats"]["sitemap"]
    assert [f["url"] for f in sm["files"]] == [u("example.test", "/imc/wp-sitemap.xml")]
    assert sm["url_count"] == 4 and sm["outside_project_scope"] == 4  # the root sitemap's 5 URLs minus /imc/
    assert imc["pages"][u("example.test", "/imc/hidden/")] == "sitemap"  # only the IMC sitemap knows this page
    rules = {(urlsplit(x).path, r) for x, r in imc["issues"]}
    assert not any(r == "not_in_sitemap" and p in ("/imc/", "/imc/services/", "/imc/fr/", "/imc/hidden/") for p, r in rules)
    assert not any(r in ("sitemap_missing", "sitemap_not_in_robots") for _p, r in rules)


def test_directory_project_issues_recommendations_and_score_are_its_own(projects):
    imc = projects["imc"]
    inside = lambda x: urlsplit(x).path.startswith("/imc")  # noqa: E731
    assert imc["issues"] and all(inside(x) for x, _r in imc["issues"])
    assert imc["recs"] and all(inside(x) for x in imc["recs"])
    assert imc["stats"]["total_urls"] == len(imc["pages"]) == 6
    assert imc["stats"]["site_health"]["original"]["coverage"]["discovered"] == 6


# ----------------------------------------------------------------------------- root, subdomain, separate domain: unchanged
def test_root_project_keeps_the_whole_host_and_its_sitemap(projects):
    root = projects["root"]
    got = paths(root["pages"], "example.test")
    assert {"/", "/about/", "/root-only/", "/imc-old/", "/imc/", "/imc/services/", "/imc/fr/", "/private/x/"} <= got  # whole host as before
    assert root["stats"]["scope"]["prefix"] == "/" and root["stats"]["scope"]["path_scoped"] is False
    assert [f["url"] for f in root["stats"]["sitemap"]["files"]] == [u("example.test", "/sitemap.xml")]
    assert "outside_project_scope" not in root["stats"]["sitemap"]


def test_www_copy_serving_200_is_not_crawled_twice(projects):
    root = projects["root"]
    assert not paths(root["pages"], "www.example.test")
    dup = root["stats"]["scope"]["duplicate_variants"]
    assert list(dup) == ["http://www.example.test"] and dup["http://www.example.test"]["status"] == 200
    assert root["stats"]["duplicates"]["duplicate_content"] == 0


def test_www_that_redirects_behaves_as_before_and_start_on_www_adopts_the_apex(projects):
    r = projects["redir"]
    assert r["stats"]["scope"]["canonical_origin"] == "http://redir.test"
    assert {"/", "/a/", "/b/"} <= paths(r["pages"], "redir.test")
    assert paths(r["pages"], "www.redir.test") <= {"/", "/b/"}  # only redirect rows, as before
    assert not r["stats"]["scope"]["duplicate_variants"] and r["stats"]["duplicates"]["duplicate_content"] == 0


def test_subdomain_project_is_independent(projects):
    blog = projects["blog"]
    assert set(blog["pages"]) == {u("blog.example.test", "/"), u("blog.example.test", "/post-1/")}
    assert blog["stats"]["scope"]["out_of_scope"] == {}  # parent and sibling links are external, not crawled


def test_subdomain_plus_directory_project(projects):
    shop = projects["shop"]
    assert paths(shop["pages"], "shop.example.test") == {"/products/", "/products/a/"}
    ex = shop["stats"]["scope"]["out_of_scope_examples"]
    assert set(ex["links"]) == {u("shop.example.test", "/cart/"), u("shop.example.test", "/products-old/")}
    assert set(ex["sitemap"]) == {u("shop.example.test", "/about-shop/"), u("shop.example.test", "/products-old/")}


def test_separate_domain_and_project_isolation(projects):
    another = projects["another"]
    assert set(another["pages"]) == {u("anotherbusiness.test", "/"), u("anotherbusiness.test", "/x/")}
    for name, p in projects.items():
        with session_scope() as db:
            assert db.scalar(select(Crawl.site_id).where(Crawl.id == p["cid"])) == p["sid"]
        hosts = {urlsplit(x).hostname for x in p["pages"]}
        assert hosts <= {"example.test", "blog.example.test", "shop.example.test", "redir.test", "www.redir.test", "anotherbusiness.test"}
        if name in ("blog", "shop", "another"):
            assert len(hosts) == 1, (name, hosts)


# ----------------------------------------------------------------------------- start URL edge cases and competitors
def test_page_address_start_keeps_the_whole_host(client, auth, multihost):
    sid, cid, job = crawl_project(client, auth, "Page address", u("example.test", "/page"))
    finish(client, auth, job)
    rec = records(cid, sid)
    assert rec["stats"]["scope"]["prefix"] == "/" and {"/", "/about/", "/imc/"} <= paths(rec["pages"], "example.test")


def test_directory_start_redirecting_outside_never_widens(client, auth, multihost):
    sid, cid, job = crawl_project(client, auth, "Moved", u("example.test", "/moved/"))
    finish(client, auth, job)
    rec = records(cid, sid)
    assert set(rec["pages"]) == {u("example.test", "/moved/")}
    assert rec["stats"]["scope"]["start_redirect_outside"] == u("example.test", "/elsewhere/")


def test_competitor_crawl_keeps_host_only_scope(client, auth, multihost):
    sid = client.post("/api/sites", headers=auth, json={"name": "Owner", "url": u("anotherbusiness.test", "/")}).json()["id"]
    comp = client.post(f"/api/sites/{sid}/competitors", headers=auth, json={"name": "Rival", "url": u("example.test", "/imc/")}).json()
    r = client.post(f"/api/sites/{sid}/competitors/{comp['id']}/crawl", headers=auth, json={**CFG, "max_urls": 40})
    finish(client, auth, r.json()["job_id"])
    with session_scope() as db:
        cid = db.scalar(select(Crawl.id).where(Crawl.competitor_id == comp["id"]))
    rec = records(cid, sid)
    assert "/" in paths(rec["pages"], "example.test") and "scope" not in rec["stats"]  # unchanged: whole host, no new stats
