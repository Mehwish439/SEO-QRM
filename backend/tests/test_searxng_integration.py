"""SearXNG integration: SEARXNG_BASE_URL / SEARXNG_TIMEOUT configuration, the precedence of the saved Settings URL, the JSON request the
client really sends, liveness + test-search health checks and the /api/serp/health endpoint. Mocked HTTP only (no live SearXNG)."""
from __future__ import annotations

import httpx
import pytest

import app.config as config
from app.config import Settings
from app.db import session_scope
from app.models import Setting
from app.serp import analyzer
from app.services import readiness
from app.services.settings_store import get_setting, searxng_env, set_setting
from tests.test_free_data_intel import searx  # noqa: F401 - fixture


def _settings(monkeypatch, **env) -> Settings:
    for k in ("SEARXNG_BASE_URL", "SEO_SEARXNG_BASE_URL", "SEARXNG_TIMEOUT", "SEO_SEARXNG_TIMEOUT"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    s = Settings()
    monkeypatch.setattr(config, "get_settings", lambda: s)
    monkeypatch.setattr(analyzer, "get_settings", lambda: s)
    return s


@pytest.fixture
def saved_serp(client):  # noqa: ARG001 - the app (and its tables) must be up
    """Restore the test database's search settings afterwards (other tests rely on them)."""
    with session_scope() as db:
        row = db.get(Setting, "serp")
        before = dict(row.value) if row and isinstance(row.value, dict) else None
    yield
    with session_scope() as db:
        row = db.get(Setting, "serp")
        if before is None and row is not None:
            db.delete(row)
        elif before is not None:
            if row is None:
                db.add(Setting(key="serp", value=before))
            else:
                row.value = before
        db.commit()


# ------------------------------------------------------------------------------------------------ configuration
def test_searxng_base_url_and_timeout_come_from_the_environment(monkeypatch):
    s = _settings(monkeypatch)
    assert s.searxng_base_url == "http://127.0.0.1:8888" and s.searxng_timeout == 40.0 and "searxng_base_url" not in s.model_fields_set
    s = _settings(monkeypatch, SEARXNG_BASE_URL="http://10.1.2.3:9000", SEARXNG_TIMEOUT="7")
    assert s.searxng_base_url == "http://10.1.2.3:9000" and s.searxng_timeout == 7.0 and "searxng_base_url" in s.model_fields_set
    s = _settings(monkeypatch, SEO_SEARXNG_BASE_URL="http://searx.lan:8080")  # the project's SEO_ prefix works too
    assert s.searxng_base_url == "http://searx.lan:8080"


def test_the_url_saved_in_settings_always_wins_and_the_environment_only_fills_gaps(monkeypatch):
    _settings(monkeypatch, SEARXNG_BASE_URL="http://env-searx:8888/")
    saved = searxng_env({"provider": "searxng", "searxng_url": "http://localhost:8888"})
    assert saved["searxng_url"] == "http://localhost:8888" and saved["searxng_url_source"] == "settings"
    empty = searxng_env({"provider": "searxng", "searxng_url": ""})
    assert empty["searxng_url"] == "http://env-searx:8888" and empty["searxng_url_source"] == "environment"
    chosen = searxng_env({"provider": "none", "searxng_url": ""})  # an explicit SEARXNG_BASE_URL selects SearXNG when nothing was chosen
    assert chosen["provider"] == "searxng" and chosen["searxng_url_source"] == "environment"
    other = searxng_env({"provider": "brave", "brave_key": "x"})  # another chosen provider is never overridden
    assert other["provider"] == "brave" and "searxng_url_source" not in other


def test_without_an_explicit_variable_no_provider_stays_no_provider(monkeypatch):
    _settings(monkeypatch)
    assert searxng_env({"provider": "none", "searxng_url": ""})["provider"] == "none"
    d = searxng_env({"provider": "searxng", "searxng_url": ""})
    assert d["searxng_url"] == "http://127.0.0.1:8888" and d["searxng_url_source"] == "default"


def test_values_from_the_environment_are_never_written_to_the_database(monkeypatch, saved_serp):
    _settings(monkeypatch, SEARXNG_BASE_URL="http://env-searx:8888")
    with session_scope() as db:
        set_setting(db, "serp", {"provider": "none", "searxng_url": ""})
        out = set_setting(db, "serp", {"google_cse_cx": "abc"})  # saving any other field must not persist the derived provider / URL
        db.commit()
        assert out["provider"] == "searxng" and out["searxng_url"] == "http://env-searx:8888"  # what the app uses
        stored = db.get(Setting, "serp").value
        assert stored["provider"] == "none" and stored["searxng_url"] == "" and "searxng_url_source" not in stored
        assert get_setting(db, "serp")["searxng_url_source"] == "environment"


def test_the_search_client_uses_the_configured_timeout(monkeypatch):
    _settings(monkeypatch, SEARXNG_TIMEOUT="9")
    c = analyzer.make_client()
    assert c.timeout.read == 9.0 and c.timeout.connect == 5.0


def test_default_timeout_is_40_seconds_and_connecting_stays_capped_at_5(monkeypatch):
    _settings(monkeypatch)
    c = analyzer.make_client()
    assert (c.timeout.read, c.timeout.write, c.timeout.pool) == (40.0, 40.0, 40.0)
    assert c.timeout.connect == 5.0  # a stopped SearXNG still fails fast instead of waiting 40 s
    _settings(monkeypatch, SEARXNG_TIMEOUT="120")
    assert analyzer.make_client().timeout.connect == 5.0
    _settings(monkeypatch, SEARXNG_TIMEOUT="3")  # a timeout shorter than 5 s is never extended by the connect cap
    c = analyzer.make_client()
    assert c.timeout.read == 3.0 and c.timeout.connect == 3.0


def test_timeout_overrides_from_both_variable_names_and_bounds(monkeypatch):
    assert _settings(monkeypatch, SEO_SEARXNG_TIMEOUT="25").searxng_timeout == 25.0
    assert _settings(monkeypatch, SEARXNG_TIMEOUT="60.5").searxng_timeout == 60.5
    for bad in ("1", "121", "abc"):
        with pytest.raises(ValueError):
            _settings(monkeypatch, SEARXNG_TIMEOUT=bad)


async def test_a_read_timeout_is_reported_as_a_timeout_error(monkeypatch, searx):  # noqa: F811
    def slow(request):
        raise httpx.ReadTimeout("timed out", request=request)
    searx["answers"] = [slow]
    with pytest.raises(analyzer.SerpError) as e:
        await analyzer.search({"provider": "searxng", "searxng_url": "http://127.0.0.1:8888"}, "web design")
    assert e.value.kind == "timeout" and "did not answer in time" in str(e.value) and len(searx["requests"]) == 2  # one retry


def test_a_read_timeout_does_not_crash_the_api(client, auth, monkeypatch, searx, saved_serp):  # noqa: F811
    _settings(monkeypatch)
    with session_scope() as db:
        set_setting(db, "serp", {"provider": "searxng", "searxng_url": "http://127.0.0.1:8888"})
        db.commit()

    def slow(request):
        raise httpx.ReadTimeout("timed out", request=request)
    searx["answers"] = [slow]
    r = client.post("/api/serp/analyze", headers=auth, json={"keyword": "web design services"})
    assert r.status_code == 400 and "did not answer in time" in r.json()["detail"]  # a clear error, not a 500 or empty results
    assert client.get("/api/health").status_code == 200  # the API keeps serving


# ------------------------------------------------------------------------------------------------ the request really sent
async def test_search_sends_one_json_request_to_the_configured_base_url_and_parses_it(monkeypatch, searx):  # noqa: F811
    _settings(monkeypatch)
    cfg = searxng_env({"provider": "searxng", "searxng_url": ""})  # default URL from configuration
    searx["answers"] = [httpx.Response(200, json={"query": "seo agency chicago", "results": [
        {"url": "https://agency.example/seo/", "title": "SEO Agency", "content": "Chicago SEO", "engines": ["bing", "duckduckgo"], "category": "general"},
        {"url": "https://other.example/", "title": "Other", "content": "", "engine": "brave"}],
        "suggestions": ["seo company chicago"], "unresponsive_engines": [["google", "CAPTCHA"]]})]
    out = await analyzer.search(cfg, "seo agency chicago", "us", "en")
    req = searx["requests"][0]
    assert (req.url.scheme, req.url.host, req.url.port, req.url.path) == ("http", "127.0.0.1", 8888, "/search")
    assert req.url.params["format"] == "json" and req.url.params["q"] == "seo agency chicago" and req.url.params["language"] == "en-US"
    assert [r["domain"] for r in out["results"]] == ["agency.example", "other.example"]
    assert out["results"][0]["source"] == "bing, duckduckgo" and out["results"][1]["source"] == "brave"
    assert out["related_searches"] == ["seo company chicago"] and out["partial"] and out["engines_failed"][0]["engine"] == "google"
    assert out["provider"] == "searxng" and out["status"] == "ok"


async def test_an_unreachable_searxng_is_an_error_never_empty_results(monkeypatch, searx):  # noqa: F811
    def down(request):
        raise httpx.ConnectError("connection refused", request=request)
    searx["answers"] = [down]
    with pytest.raises(analyzer.SerpError) as e:
        await analyzer.search({"provider": "searxng", "searxng_url": "http://127.0.0.1:8888"}, "web design chicago")
    assert e.value.kind == "network" and "Could not reach SearXNG" in str(e.value) and len(searx["requests"]) == 2  # one retry, then the error


# ------------------------------------------------------------------------------------------------ health checks
def _client(routes: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        a = routes[request.url.path]
        if isinstance(a, Exception):
            raise a
        return a
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_health_distinguishes_down_up_blocked_and_json_disabled():
    url = "http://127.0.0.1:8888"
    down = await readiness.searxng_health(url, _client({"/healthz": httpx.ConnectError("refused")}))
    assert down["status"] == "unreachable" and down["search"] is None and "not answering" in down["detail"]
    ok = await readiness.searxng_health(url, _client({"/healthz": httpx.Response(200, text="OK"),
                                                      "/search": httpx.Response(200, json={"query": "q", "results": [{"url": "https://a.example"}]})}))
    assert ok["status"] == "ok" and ok["ping"]["reachable"] and ok["search"]["results"] == 1
    blocked = await readiness.searxng_health(url, _client({"/healthz": httpx.Response(200, text="OK"), "/search": httpx.Response(
        200, json={"query": "q", "results": [], "unresponsive_engines": [["google", "CAPTCHA"], ["bing", "suspended: access denied"]]})}))
    assert blocked["status"] == "engines_blocked" and "google: CAPTCHA" in blocked["detail"]
    nojson = await readiness.searxng_health(url, _client({"/healthz": httpx.Response(200, text="OK"), "/search": httpx.Response(403, text="Forbidden")}))
    assert nojson["status"] == "json_disabled" and "search.formats" in nojson["detail"]
    notsearx = await readiness.searxng_health(url, _client({"/healthz": httpx.Response(404, text="Not Found")}))
    assert notsearx["status"] == "unreachable" and "HTTP 404" in notsearx["detail"]
    assert (await readiness.searxng_health(""))["status"] == "not_configured"


def test_health_endpoint_reports_provider_url_source_and_a_live_check(client, auth, monkeypatch, saved_serp):
    _settings(monkeypatch)
    with session_scope() as db:
        set_setting(db, "serp", {"provider": "searxng", "searxng_url": "", "brave_key": "brave-secret-value-123"})
        db.commit()
    seen = []

    async def fake_health(url, client=None):
        seen.append(url)
        return {"status": "ok", "ping": {"reachable": True}, "search": {"results": 9}, "detail": "SearXNG answered a test search with 9 results."}
    monkeypatch.setattr(readiness, "searxng_health", fake_health)
    r = client.get("/api/serp/health", headers=auth)
    body = r.json()
    assert r.status_code == 200 and body["provider"] == "searxng" and body["status"] == "untested" and seen == []  # no live call without test=true
    assert body["url"] == "http://127.0.0.1:8888" and body["url_source"] == "default" and body["timeout_seconds"] == 40.0
    body = client.get("/api/serp/health", params={"test": "true"}, headers=auth).json()
    assert body["status"] == "ok" and seen == ["http://127.0.0.1:8888"] and "brave-secret-value-123" not in str(body)
    with session_scope() as db:
        set_setting(db, "serp", {"provider": "none"})
        db.commit()
    body = client.get("/api/serp/health", params={"test": "true"}, headers=auth).json()
    assert body["status"] == "not_configured" and body["configured"] is False and len(seen) == 1


# ------------------------------------------------------------------------------------------------ status checks: timeouts
# A tiny local HTTP server (127.0.0.1, in the test process) that answers like SearXNG after a delay, so the real httpx timeouts
# are exercised without any live SearXNG.
import asyncio  # noqa: E402
import contextlib  # noqa: E402
import json as _json  # noqa: E402
import socket  # noqa: E402

from app.api import keyword_agent  # noqa: E402

SEARCH_OK = {"query": "weather", "results": [{"url": "https://a.example/", "title": "A"}]}


@contextlib.asynccontextmanager
async def slow_searxng(search_delay: float, health_delay: float = 0.0):
    async def handle(reader, writer):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            path = head.split(b" ", 2)[1].decode()
            if path.startswith("/healthz"):
                await asyncio.sleep(health_delay)
                body, ctype = b"OK", "text/plain"
            else:
                await asyncio.sleep(search_delay)
                body, ctype = _json.dumps(SEARCH_OK).encode(), "application/json"
            writer.write(f"HTTP/1.1 200 OK\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()
    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    finally:
        server.close()


@pytest.fixture
def no_proxy(monkeypatch):
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(k, raising=False)


def test_one_timeout_source_test_searches_wait_like_real_searches_and_the_ping_stays_fast(monkeypatch):
    """Without a client passed in, the test search gets SEARXNG_TIMEOUT (default 40 s) and the /healthz ping 5 s."""
    _settings(monkeypatch)
    made = []
    real = httpx.AsyncClient

    class Recording(real):
        def __init__(self, *a, timeout=None, **kw):
            made.append(timeout)
            super().__init__(*a, timeout=timeout, transport=httpx.MockTransport(
                lambda r: httpx.Response(200, text="OK") if r.url.path == "/healthz" else httpx.Response(200, json=SEARCH_OK)), **kw)
    monkeypatch.setattr(httpx, "AsyncClient", Recording)

    async def run():
        return await readiness.searxng_health("http://searx.test"), await keyword_agent._searxng_ok("http://searx.test")
    health, ok = asyncio.run(run())
    assert health["status"] == "ok" and ok is True
    ping, check, agent = made
    assert ping.read == 5.0 and ping.connect == 5.0                      # liveness stays fast
    assert (check.read, check.connect) == (40.0, 5.0) == (agent.read, agent.connect)  # same configured search timeout
    assert analyzer.search_timeout().read == 40.0 and analyzer.make_client().timeout == analyzer.search_timeout()


async def test_slow_but_successful_test_searches_are_not_marked_unavailable(monkeypatch, no_proxy):  # noqa: ARG001
    _settings(monkeypatch, SEARXNG_TIMEOUT="4")
    async with slow_searxng(search_delay=2.0) as url:  # slower than a quick probe, within SEARXNG_TIMEOUT
        health = await readiness.searxng_health(url)
        ok = await keyword_agent._searxng_ok(url)
    assert health["status"] == "ok" and health["search"]["results"] == 1 and health["ping"]["reachable"]
    assert ok is True


async def test_a_search_slower_than_the_configured_timeout_is_a_reported_failure(monkeypatch, no_proxy):  # noqa: ARG001
    _settings(monkeypatch, SEARXNG_TIMEOUT="2")
    async with slow_searxng(search_delay=3.5) as url:
        health = await readiness.searxng_health(url)
        ok = await keyword_agent._searxng_ok(url)
    # the process is up (ping answered), the search timed out: same status format as before
    assert health["ping"]["reachable"] and health["status"] == "error" and health["search"]["error"] == "ReadTimeout"
    assert "test search failed (ReadTimeout)" in health["detail"]
    assert ok is False


async def test_a_stopped_searxng_is_unreachable_and_fails_fast(monkeypatch, no_proxy):  # noqa: ARG001
    _settings(monkeypatch)
    with socket.socket() as s:  # a port that nothing listens on
        s.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{s.getsockname()[1]}"
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    health = await readiness.searxng_health(url)
    check = await readiness.searxng_check(url)
    ok = await keyword_agent._searxng_ok(url)
    assert health["status"] == "unreachable" and health["search"] is None and "not answering" in health["detail"]
    assert check["status"] == "error" and check["error"] == "ConnectError" and ok is False
    assert loop.time() - t0 < 15  # connection refused never waits for the 40 s search timeout
