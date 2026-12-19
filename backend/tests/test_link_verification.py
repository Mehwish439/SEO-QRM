"""Link verification: categories, HEAD/GET fallback, slow re-checks of temporary failures, scoring and the Recheck action.

A small website with one route per situation is crawled for real; nothing about the results is mocked."""
from __future__ import annotations

import asyncio

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from app.crawler import engine
from app.crawler.fetcher import Fetcher, FetchResult
from app.crawler.linkstatus import categorize, is_temporary_page_result
from app.crawler.urls import normalize_url
from tests.conftest import wait_for_job
from tests.fixture_site import FixtureServer

HITS: dict[str, int] = {}
STATE = {"gone_fixed": False}

INTERNAL = ["/ok", "/gone-404", "/gone-410", "/moved", "/moved-to-404", "/loop-1", "/flaky-503", "/flaky-429", "/slow-first",
            "/forbidden", "/down", "/trailing", "/caf%C3%A9", "/with-query?b=2&a=1", "/canonical-diff"]
EXTERNAL = ["/ext/ok", "/ext/head405", "/ext/head404", "/ext/gone", "/ext/forbidden", "/ext/limited", "/ext/down"]
DNS_FAIL = "http://qrm-test-no-such-host.invalid/page"


def page(title: str, body: str = "", head: str = "") -> HTMLResponse:
    text = " ".join(["Link verification fixture text with enough words to be a normal page."] * 20)
    return HTMLResponse(f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{title}</title>'
                        f'<meta name="viewport" content="width=device-width, initial-scale=1">{head}</head>'
                        f"<body><h1>{title}</h1><p>{text}</p>{body}</body></html>")


def hit(name: str) -> int:
    HITS[name] = HITS.get(name, 0) + 1
    return HITS[name]


async def home(request: Request):
    ext = f"http://localhost:{request.url.port}"
    links = "".join(f'<a href="{u}">internal {u}</a> ' for u in INTERNAL)
    links += "".join(f'<a href="{ext}{u}">external {u}</a> ' for u in EXTERNAL)
    return page("Link matrix home", links + f'<a href="{DNS_FAIL}">dead domain</a>')


async def ok(request: Request):
    return page(f"Working page {request.url.path}")


async def gone_404(request: Request):
    return page("Fixed now") if STATE["gone_fixed"] else HTMLResponse("<h1>Not found</h1>", 404)


async def flaky_503(request: Request):
    return HTMLResponse("busy", 503) if hit("flaky-503") <= 1 else page("Flaky 503 page")


async def flaky_429(request: Request):
    return Response("slow down", 429, headers={"retry-after": "0"}) if hit("flaky-429") <= 1 else page("Flaky 429 page")


async def slow_first(request: Request):
    if hit("slow-first") == 1:
        await asyncio.sleep(4)
    return page("Slow first page")


async def with_query(request: Request):
    return page("Query page") if request.query_params.get("a") == "1" and request.query_params.get("b") == "2" else HTMLResponse("bad", 400)


async def head405(request: Request):
    return Response(status_code=405) if request.method == "HEAD" else page("HEAD not allowed, GET works")


async def head404(request: Request):
    return Response(status_code=404) if request.method == "HEAD" else page("HEAD says 404, GET works")


def status(code: int, headers: dict | None = None):
    async def handler(request: Request):
        return HTMLResponse(f"status {code}", code, headers=headers)
    return handler


def redirect(to: str):
    async def handler(request: Request):
        return RedirectResponse(to, 301)
    return handler


matrix = Starlette(routes=[
    Route("/", home), Route("/ok", ok), Route("/gone-404", gone_404), Route("/gone-410", status(410)),
    Route("/moved", redirect("/ok")), Route("/moved-to-404", redirect("/gone-410")),
    Route("/loop-1", redirect("/loop-2")), Route("/loop-2", redirect("/loop-1")),
    Route("/flaky-503", flaky_503), Route("/flaky-429", flaky_429), Route("/slow-first", slow_first),
    Route("/forbidden", status(403)), Route("/down", status(503)), Route("/trailing/", ok), Route("/café", ok),
    Route("/with-query", with_query), Route("/canonical-diff", lambda r: page("Canonical differs", head='<link rel="canonical" href="/ok">')),
    Route("/ext/ok", ok), Route("/ext/head405", head405, methods=["GET", "HEAD"]), Route("/ext/head404", head404, methods=["GET", "HEAD"]),
    Route("/ext/gone", status(404)), Route("/ext/forbidden", status(403)), Route("/ext/limited", status(429, {"retry-after": "0"})),
    Route("/ext/down", status(503)),
])


# ----------------------------------------------------------------------------- classification (no network)
@pytest.mark.parametrize("args,kw,expected", [
    ((200, None), {}, "working"), ((404, None), {}, "broken"), ((410, None), {}, "broken"),
    ((301, None), {"final_status": 200}, "redirected"), ((301, None), {"final_status": 404}, "broken"),
    ((308, None), {"final_status": 200}, "redirected"),  # http -> https upgrade that works
    ((301, None), {"redirect_loop": True}, "redirect_loop"), ((None, "redirect loop"), {}, "redirect_loop"),
    ((401, None), {}, "access_restricted"), ((403, None), {}, "access_restricted"), ((429, None), {}, "rate_limited"),
    ((500, None), {}, "server_error"), ((503, None), {}, "server_error"), ((None, "timeout"), {}, "timeout"),
    ((None, "ConnectError: DNS resolution failed for x.invalid: [Errno 11001] getaddrinfo failed"), {}, "dns_failure"),
    ((None, "ConnectError: [Errno 111] Connection refused"), {}, "connection_failed"),
    ((None, "blocked: IP address is not publicly routable"), {}, "invalid_url"),
    ((405, None), {}, "needs_verification"), ((400, None), {}, "needs_verification"),
    ((200, None), {"robots_blocked": True}, "blocked_by_robots"),
])
def test_categorize(args, kw, expected):
    assert categorize(*args, **kw) == expected


def test_temporary_page_results_are_rechecked_but_404_is_not():
    assert all(is_temporary_page_result(s, e) for s, e in [(None, "timeout"), (503, None), (429, None), (403, None), (None, "ConnectError: x")])
    assert not any(is_temporary_page_result(s, e) for s, e in [(404, None), (410, None), (200, None), (None, "blocked: private"), (None, "too many redirects")])


def test_check_entry_records_the_chain_and_final_destination():
    res = FetchResult(url="http://x.test/a", status=200, final_url="https://x.test/a",
                      chain=[{"url": "http://x.test/a", "status": 301, "error": None}, {"url": "https://x.test/a", "status": 200, "error": None}])
    e = engine.check_entry(res, method="GET")
    assert e["category"] == "redirected" and e["final_url"] == "https://x.test/a" and e["hops"] == 1 and e["method"] == "GET"
    assert [c["status"] for c in e["chain"]] == [301, 200] and e["checked_at"]


@pytest.mark.parametrize("raw,expected", [
    ("https://x.test/dir/", "https://x.test/dir/"), ("https://x.test/dir", "https://x.test/dir"),  # trailing slash kept as written
    ("https://x.test/a%2Fb", "https://x.test/a%2Fb"), ("https://x.test/a%2fb", "https://x.test/a%2Fb"),  # an encoded slash is not a slash
    ("https://x.test/100%25", "https://x.test/100%25"), ("https://x.test/%7Euser", "https://x.test/~user"),
    ("https://x.test/caf%c3%a9", "https://x.test/caf%C3%A9"), ("https://x.test/café", "https://x.test/caf%C3%A9"),
    ("https://x.test/p?b=2&a=1", "https://x.test/p?b=2&a=1"),  # query order kept
    ("HTTP://X.test:80/a/../b#frag", "http://x.test/b"),
])
def test_normalize_keeps_meaning(raw, expected):
    assert normalize_url(raw) == expected


def test_relative_urls_resolve_against_the_page():
    assert normalize_url("../b", "https://x.test/blog/post/") == "https://x.test/blog/b"
    assert normalize_url("c", "https://x.test/blog/post") == "https://x.test/blog/c"
    assert normalize_url("/d?x=1", "https://x.test/blog/post") == "https://x.test/d?x=1"


# ----------------------------------------------------------------------------- live checks against the matrix site
@pytest.fixture(scope="module")
def matrix_site():
    srv = FixtureServer(asgi=matrix).start()
    yield srv
    srv.stop()


def test_fetcher_check_falls_back_from_head_to_get(matrix_site):
    ext = f"http://localhost:{matrix_site.port}"

    async def run():
        async with Fetcher(timeout_s=5, retries=0, allow_private=True) as f:
            return {u: engine.check_entry(await f.check(ext + u)) for u in EXTERNAL} | {"dns": engine.check_entry(await f.check(DNS_FAIL))}
    got = asyncio.run(run())
    cat = {k: v["category"] for k, v in got.items()}
    assert cat["/ext/ok"] == "working" and cat["/ext/head405"] == "working" and cat["/ext/head404"] == "working"
    assert got["/ext/head405"]["method"] == "GET" and got["/ext/ok"]["method"] == "HEAD"
    assert cat["/ext/gone"] == "broken" and got["/ext/gone"]["method"] == "GET"  # a HEAD 404 is confirmed with GET
    assert cat["/ext/forbidden"] == "access_restricted" and cat["/ext/limited"] == "rate_limited" and cat["/ext/down"] == "server_error"
    assert cat["dns"] == "dns_failure"


@pytest.fixture(scope="module")
def matrix_crawl(client, auth, matrix_site):
    HITS.clear()
    STATE["gone_fixed"] = False
    saved, engine.VERIFY_PAUSE_S = engine.VERIFY_PAUSE_S, 0.2
    try:
        site = client.post("/api/sites", headers=auth, json={"name": "Link matrix", "url": matrix_site.url + "/"}).json()
        r = client.post(f"/api/sites/{site['id']}/crawls", headers=auth,
                        json={"delay_ms": 0, "concurrency": 4, "retries": 0, "timeout_s": 2, "max_urls": 100, "use_sitemaps": False})
        job = wait_for_job(client, auth, r.json()["job_id"])
        assert job["status"] == "completed", job
    finally:
        engine.VERIFY_PAUSE_S = saved
    return {"id": r.json()["id"], "base": matrix_site.url, "ext": f"http://localhost:{matrix_site.port}"}


def _links(client, auth, cid, **params):
    return {i["target_url"]: i for i in client.get(f"/api/crawls/{cid}/links", headers=auth, params={"per_page": 200, **params}).json()["items"]}


def _issue_urls(client, auth, cid, rule):
    items = client.get(f"/api/crawls/{cid}/issues/{rule}", headers=auth, params={"per_page": 200}).json()["items"]
    return {x["url"] for i in items for x in (i["details"] or {}).get("links", [])} | {i["url"] for i in items}


def test_only_confirmed_links_are_broken(client, auth, matrix_crawl):
    cid, b, e = matrix_crawl["id"], matrix_crawl["base"], matrix_crawl["ext"]
    broken = _links(client, auth, cid, kind="broken")
    assert set(broken) == {b + "/gone-404", b + "/gone-410", b + "/moved-to-404", b + "/loop-1", e + "/ext/gone"}
    assert broken[b + "/moved-to-404"]["category"] == "broken" and broken[b + "/moved-to-404"]["final_url"] == b + "/gone-410"
    assert broken[b + "/loop-1"]["category"] == "redirect_loop"
    every = _links(client, auth, cid, kind="all")
    cat = {u[len(b):] if u.startswith(b) else u: i["category"] for u, i in every.items()}
    # temporary failures were re-checked one at a time and now work: never reported
    assert cat["/flaky-503"] == cat["/flaky-429"] == cat["/slow-first"] == "working"
    assert cat["/ok"] == cat["/caf%C3%A9"] == cat["/with-query?b=2&a=1"] == cat["/canonical-diff"] == "working"
    assert cat["/moved"] == "redirected" and every[b + "/moved"]["final_url"] == b + "/ok"
    assert cat["/trailing"] == "redirected" and every[b + "/trailing"]["final_url"] == b + "/trailing/"  # slash redirect works
    assert cat["/forbidden"] == "access_restricted" and cat["/down"] == "server_error"
    assert cat[e + "/ext/head405"] == cat[e + "/ext/head404"] == "working"
    assert cat[e + "/ext/forbidden"] == "access_restricted" and cat[e + "/ext/limited"] == "rate_limited" and cat[DNS_FAIL] == "dns_failure"
    assert all(i["checked_at"] and i["explanation"] for i in every.values() if i["category"])


def test_issues_tell_broken_apart_from_needs_verification(client, auth, matrix_crawl):
    cid, b, e = matrix_crawl["id"], matrix_crawl["base"], matrix_crawl["ext"]
    assert _issue_urls(client, auth, cid, "broken_internal_link") >= {b + "/gone-404", b + "/gone-410", b + "/moved-to-404", b + "/loop-1"}
    assert not _issue_urls(client, auth, cid, "broken_internal_link") & {b + "/flaky-503", b + "/slow-first", b + "/forbidden", b + "/down"}
    unverified = _issue_urls(client, auth, cid, "link_unverified")
    assert {b + "/forbidden", b + "/down", e + "/ext/forbidden", e + "/ext/limited", e + "/ext/down", DNS_FAIL} <= unverified
    assert _issue_urls(client, auth, cid, "broken_external_link") >= {e + "/ext/gone"}
    assert b + "/forbidden" in _issue_urls(client, auth, cid, "page_access_restricted")
    assert b + "/forbidden" not in _issue_urls(client, auth, cid, "http_4xx")
    assert b + "/down" in _issue_urls(client, auth, cid, "http_5xx")  # still failing after the slow re-check: a real server error
    pages = {p["url"]: p for p in client.get(f"/api/crawls/{cid}/pages", headers=auth, params={"per_page": 200}).json()["items"]}
    assert pages[b + "/flaky-503"]["status_code"] == 200 and pages[b + "/slow-first"]["status_code"] == 200
    detail = client.get(f"/api/crawls/{cid}/pages/{pages[b + '/flaky-503']['id']}", headers=auth).json()
    assert detail["data"]["verification"]["first_attempt"]["status"] == 503 and detail["data"]["verification"]["result"] == "working"


def test_score_counts_each_problem_once(client, auth, matrix_crawl):
    cid, b = matrix_crawl["id"], matrix_crawl["base"]
    pages = {p["url"]: p for p in client.get(f"/api/crawls/{cid}/pages", headers=auth, params={"per_page": 200}).json()["items"]}
    assert pages[b + "/gone-404"]["score"] is None  # only a link target: counted on the linking page instead
    assert pages[b + "/forbidden"]["score"] is None  # not assessed
    assert pages[b + "/"]["score"] is not None
    summary = client.get(f"/api/crawls/{cid}/issues", headers=auth).json()
    assert "counted once" in summary["scoring"]


def test_recheck_updates_link_issues_and_score(client, auth, matrix_crawl):
    cid, b = matrix_crawl["id"], matrix_crawl["base"]
    before = client.get(f"/api/crawls/{cid}", headers=auth).json()["score"]
    assert client.post(f"/api/crawls/{cid}/links/recheck", headers=auth, json={"url": "https://not-a-link-in-this-crawl.example/"}).status_code == 404
    same = client.post(f"/api/crawls/{cid}/links/recheck", headers=auth, json={"url": b + "/gone-410"}).json()
    assert same["category"] == "broken" and same["label"] == "Broken (404/410)"
    STATE["gone_fixed"] = True
    try:
        r = client.post(f"/api/crawls/{cid}/links/recheck", headers=auth, json={"url": b + "/gone-404"})
        assert r.status_code == 200, r.text
        assert r.json()["category"] == "working" and r.json()["checked_at"]
    finally:
        STATE["gone_fixed"] = False
    assert b + "/gone-404" not in _links(client, auth, cid, kind="broken")
    assert b + "/gone-404" not in _issue_urls(client, auth, cid, "broken_internal_link")
    assert b + "/gone-410" in _issue_urls(client, auth, cid, "broken_internal_link")
    assert b + "/gone-404" not in _issue_urls(client, auth, cid, "http_4xx")
    after = client.get(f"/api/crawls/{cid}", headers=auth).json()
    assert after["score"] is not None and after["score"] >= before
    assert after["stats"]["issues_by_rule"].get("http_4xx", 0) < 3


def test_export_shows_evidence(client, auth, matrix_crawl):
    r = client.get(f"/api/crawls/{matrix_crawl['id']}/export", headers=auth, params={"dataset": "broken_links", "format": "csv"})
    assert r.status_code == 200
    text = r.content.decode("utf-8-sig")
    assert "result" in text.splitlines()[0] and "Broken (404/410)" in text and "Needs verification" not in text.splitlines()[0]
    assert "Access restricted (401/403)" in text and "Redirect loop" in text


def test_pages_the_recheck_cannot_reach_are_reported_unverified_not_broken(client, auth, matrix_site):
    """A struggling site can time out on hundreds of pages; the slow re-check is bounded and the rest stay 'needs verification'."""
    HITS.clear()
    saved = engine.VERIFY_PAUSE_S, engine.VERIFY_MAX_PAGES
    engine.VERIFY_PAUSE_S, engine.VERIFY_MAX_PAGES = 0.2, 0
    try:
        site = client.post("/api/sites", headers=auth, json={"name": "Link matrix budget", "url": matrix_site.url + "/"}).json()
        r = client.post(f"/api/sites/{site['id']}/crawls", headers=auth,
                        json={"delay_ms": 0, "concurrency": 4, "retries": 0, "timeout_s": 2, "max_urls": 100, "use_sitemaps": False,
                              "check_external_links": False})
        job = wait_for_job(client, auth, r.json()["job_id"])
        assert job["status"] == "completed", job
    finally:
        engine.VERIFY_PAUSE_S, engine.VERIFY_MAX_PAGES = saved
    cid, b = r.json()["id"], matrix_site.url
    pages = {p["url"]: p for p in client.get(f"/api/crawls/{cid}/pages", headers=auth, params={"per_page": 200}).json()["items"]}
    flaky = pages[b + "/flaky-503"]
    assert flaky["status_code"] == 503 and flaky["score"] is None  # first answer kept as evidence, not scored
    detail = client.get(f"/api/crawls/{cid}/pages/{flaky['id']}", headers=auth).json()
    assert detail["data"]["verification"]["recheck"].startswith("not re-checked") and detail["data"]["verification"]["rechecked_at"] is None
    assert b + "/flaky-503" in _issue_urls(client, auth, cid, "page_unverified")
    assert b + "/flaky-503" not in _issue_urls(client, auth, cid, "http_5xx")
    assert b + "/flaky-503" not in _issue_urls(client, auth, cid, "broken_internal_link")
    assert b + "/flaky-503" in _issue_urls(client, auth, cid, "link_unverified")
    assert b + "/gone-404" in _issue_urls(client, auth, cid, "broken_internal_link")  # a 404 is never deferred
    assert b + "/flaky-503" not in _issue_urls(client, auth, cid, "sitemap_non_indexable")


# ----------------------------------------------------------------------------- verification classes and user decisions
from app.crawler.linkstatus import CLASS_LABELS, LABELS, verification_class  # noqa: E402


@pytest.mark.parametrize("args,kw,expected", [
    ((404, None), {}, "broken"), ((410, None), {}, "broken"), ((301, None), {"final_status": 404}, "broken"),
    ((301, None), {"final_status": 200}, "redirected"), ((302, None), {"final_status": 200}, "redirected"),
    ((403, None), {}, "blocked"), ((401, None), {}, "blocked"), ((429, None), {}, "blocked"),
    ((200, None), {"robots_blocked": True}, "blocked"),
    ((None, "timeout"), {}, "timeout"), ((None, "ReadTimeout: timeout"), {}, "timeout"), ((301, None), {"final_error": "timeout"}, "timeout"),
    ((500, None), {}, "server_error"), ((503, None), {}, "server_error"), ((301, None), {"final_status": 502}, "server_error"),
    ((405, None), {}, "needs_verification"), ((None, "ConnectError: [Errno 111] Connection refused"), {}, "needs_verification"),
    ((None, None), {}, "needs_verification"), ((200, None), {}, "working"),
])
def test_verification_classes(args, kw, expected):
    """Blocked, timeout, 403/429, redirects and refusals are never the "broken" class; only a verified 404/410 is."""
    assert verification_class(categorize(*args, **kw)) == expected


def test_every_category_has_a_class():
    assert set(CLASS_LABELS) == {"broken", "redirected", "blocked", "timeout", "server_error", "needs_verification", "working"}
    assert all(verification_class(c) in CLASS_LABELS for c in LABELS)
    assert verification_class(None) is None


def test_links_carry_evidence_and_class(client, auth, matrix_crawl):
    cid, b, e = matrix_crawl["id"], matrix_crawl["base"], matrix_crawl["ext"]
    every = _links(client, auth, cid, kind="all")
    assert every[e + "/ext/forbidden"]["verification_class"] == "blocked"
    assert every[e + "/ext/limited"]["verification_class"] == "blocked"
    assert every[e + "/ext/head404"]["verification_class"] == "working"  # a HEAD 404 alone is never evidence
    assert every[b + "/moved"]["verification_class"] == "redirected"
    gone = every[b + "/gone-410"]
    assert gone["verification_class"] == "broken" and gone["status"] == 410 and gone["checked_at"] and gone["check_method"] == "GET"
    assert gone["decision"] is None


def test_false_positive_is_recorded_excluded_and_reversible(client, auth, matrix_crawl):
    cid, b = matrix_crawl["id"], matrix_crawl["base"]
    url = b + "/gone-410"
    crawl = client.get(f"/api/crawls/{cid}", headers=auth).json()
    site_id, before = crawl["site_id"], crawl["stats"]["links"]["broken_internal"]
    assert url in _links(client, auth, cid, kind="broken")
    # only links of this crawl, only problem links, and only by someone who can see the site
    assert client.post(f"/api/crawls/{cid}/links/false-positive", headers=auth, json={"url": "https://elsewhere.example/x"}).status_code == 404
    assert client.post(f"/api/crawls/{cid}/links/false-positive", headers=auth, json={"url": b + "/ok"}).status_code == 409
    other = client.post("/api/auth/register", json={"email": "fp-other@example.com", "password": "another long password"})
    other = {"Authorization": f"Bearer {other.json()['access_token']}"} if other.status_code == 201 else \
        {"Authorization": "Bearer " + client.post("/api/auth/login", json={"email": "fp-other@example.com", "password": "another long password"}).json()["access_token"]}
    assert client.post(f"/api/crawls/{cid}/links/false-positive", headers=other, json={"url": url}).status_code == 404
    assert client.get(f"/api/sites/{site_id}/link-decisions", headers=other).status_code == 404

    r = client.post(f"/api/crawls/{cid}/links/false-positive", headers=auth, json={"url": url, "note": "Opens fine in my browser"})
    assert r.status_code == 200, r.text
    d = r.json()["decision"]
    assert d["active"] and d["note"] == "Opens fine in my browser" and d["decided_at"] and d["decided_by"]
    assert d["evidence"]["status"] == 410 and d["evidence"]["category"] == "broken"  # what the person was shown is kept
    assert client.post(f"/api/crawls/{cid}/links/false-positive", headers=auth, json={"url": url}).status_code == 409

    assert url not in _links(client, auth, cid, kind="broken")
    excluded = _links(client, auth, cid, kind="excluded")
    assert url in excluded and excluded[url]["decision"]["active"] and excluded[url]["category"] == "broken"  # the measurement is not rewritten
    assert url not in _issue_urls(client, auth, cid, "broken_internal_link")
    after = client.get(f"/api/crawls/{cid}", headers=auth).json()
    assert after["stats"]["links"]["broken_internal"] < before and after["stats"]["links"]["excluded_false_positive"] >= 1
    assert after["score"] >= crawl["score"]
    csv = client.get(f"/api/crawls/{cid}/export", headers=auth, params={"dataset": "broken_links", "format": "csv"}).content.decode("utf-8-sig")
    assert "False positive, verified by user" in csv

    # a re-check keeps the decision: the link stays off the issue lists
    assert client.post(f"/api/crawls/{cid}/links/recheck", headers=auth, json={"url": url}).json()["decision"]["active"]
    assert url not in _issue_urls(client, auth, cid, "broken_internal_link")

    w = client.post(f"/api/crawls/{cid}/links/false-positive/withdraw", headers=auth, json={"url": url, "note": "Still 410"})
    assert w.status_code == 200 and not w.json()["decision"]["active"] and w.json()["decision"]["revoke_note"] == "Still 410"
    assert client.post(f"/api/crawls/{cid}/links/false-positive/withdraw", headers=auth, json={"url": url}).status_code == 404
    assert url in _links(client, auth, cid, kind="broken")
    assert url in _issue_urls(client, auth, cid, "broken_internal_link")
    assert client.get(f"/api/crawls/{cid}", headers=auth).json()["stats"]["links"]["broken_internal"] == before
    history = client.get(f"/api/sites/{site_id}/link-decisions", headers=auth).json()["items"]
    assert [h["url"] for h in history] == [url] and history[0]["revoked_at"]  # never deleted


def test_a_new_crawl_honours_active_decisions(client, auth, matrix_crawl, matrix_site):
    cid, b = matrix_crawl["id"], matrix_crawl["base"]
    url = b + "/moved-to-404"  # (/gone-404 was re-checked as working by an earlier test)
    assert client.post(f"/api/crawls/{cid}/links/false-positive", headers=auth, json={"url": url, "note": "verified"}).status_code == 200
    site_id = client.get(f"/api/crawls/{cid}", headers=auth).json()["site_id"]
    saved, engine.VERIFY_PAUSE_S = engine.VERIFY_PAUSE_S, 0.2
    try:
        r = client.post(f"/api/sites/{site_id}/crawls", headers=auth,
                        json={"delay_ms": 0, "concurrency": 4, "retries": 0, "timeout_s": 2, "max_urls": 100, "use_sitemaps": False})
        assert wait_for_job(client, auth, r.json()["job_id"])["status"] == "completed"
    finally:
        engine.VERIFY_PAUSE_S = saved
    new = r.json()["id"]
    assert url not in _issue_urls(client, auth, new, "broken_internal_link")
    assert b + "/gone-410" in _issue_urls(client, auth, new, "broken_internal_link")  # withdrawn earlier: counts again
    assert url in _links(client, auth, new, kind="excluded")
    assert client.get(f"/api/crawls/{new}", headers=auth).json()["stats"]["links"]["excluded_false_positive"] >= 1


def test_withdraw_on_a_crawl_made_before_link_categories(client, auth, matrix_crawl):
    """Old crawls store only the status code: a withdrawn 404 goes back to "broken", not to "needs verification"."""
    from sqlalchemy import update

    from app.db import session_scope
    from app.models import Link
    cid, b = matrix_crawl["id"], matrix_crawl["base"]
    url = b + "/gone-410"
    with session_scope() as db:
        db.execute(update(Link).where(Link.crawl_id == cid, Link.target_url == url).values(category=None, checked_at=None, check_method=None))
    assert url in _links(client, auth, cid, kind="broken")  # legacy definition
    assert client.post(f"/api/crawls/{cid}/links/false-positive", headers=auth, json={"url": url}).status_code == 200
    assert url not in _issue_urls(client, auth, cid, "broken_internal_link")
    assert client.post(f"/api/crawls/{cid}/links/false-positive/withdraw", headers=auth, json={"url": url}).status_code == 200
    assert url in _issue_urls(client, auth, cid, "broken_internal_link")
    assert url not in _issue_urls(client, auth, cid, "link_unverified")
