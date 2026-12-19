"""Provider failure handling: HTTP 204 / empty bodies, invalid JSON, XML validation, DNS failures, TCP connect timeouts and
dependency failures are each classified correctly, never parsed as data, never fabricate results, keep previously stored data,
and are retried with a bound (no retry loops). All network calls are mocked: no live requests."""
from __future__ import annotations

import asyncio
import socket
from datetime import timedelta

import httpx
import pytest

from app.datasources import base as ds_base
from app.datasources.base import SourceError, classify
from app.datasources.google_trends import parse_rss
from app.db import session_scope
from app.keywords import research
from app.models import DataSource, DataSourceItem, Setting, utcnow
from app.services import readiness
from tests.test_datasources import RSS


def run(coro):
    return asyncio.run(coro)


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=research.client_timeout())


@pytest.fixture
def trends_state():
    """The test database is shared by the whole session: restore every Trends row these tests touch."""
    from sqlalchemy import func, select
    with session_scope() as db:
        top = db.scalar(select(func.max(DataSourceItem.id))) or 0
        saved = {r.key: r.value for r in db.scalars(select(Setting).where(Setting.key.like("trends_feed:%") | (Setting.key == "provider_checks")))}
        ds = db.query(DataSource).filter_by(key="google_trends").one_or_none()
        cols = ("enabled", "config", "status", "last_error", "last_sync", "last_success_at", "last_sync_at", "next_sync_at", "last_tested_at")
        row = {c: getattr(ds, c) for c in cols} if ds else None
    yield
    with session_scope() as db:
        db.query(DataSourceItem).filter(DataSourceItem.id > top).delete(synchronize_session=False)
        for r in db.scalars(select(Setting).where(Setting.key.like("trends_feed:%") | (Setting.key == "provider_checks"))).all():
            if r.key in saved:
                r.value = saved[r.key]
            else:
                db.delete(r)
        ds = db.query(DataSource).filter_by(key="google_trends").one_or_none()
        if ds is not None and row is None:
            db.delete(ds)
        elif ds is not None:
            for c, v in row.items():
                setattr(ds, c, v)


@pytest.fixture(autouse=True)
def _no_cooldown():
    research._cooldown.clear()
    yield
    research._cooldown.clear()


# ------------------------------------------------------------------------------------------- autocomplete response parsing
def _resp(status: int, content: bytes = b"", ctype: str | None = None) -> httpx.Response:
    return httpx.Response(status, content=content, headers={"content-type": ctype} if ctype else {})


@pytest.mark.parametrize("resp,kind", [
    (_resp(204), "http_204_empty"),                                   # what api.bing.com answers: 204, 0 bytes, no Content-Type
    (_resp(200, b"   "), "empty_response"),
    (_resp(200, b"<html>blocked</html>", "text/html"), "invalid_json"),
    (_resp(200, b'{"unexpected": true}', "application/json"), "invalid_json"),
    (_resp(200, b"[]", "application/javascript"), "empty_response"),          # an empty JSON answer: temporary, not a format change
    (_resp(200, b'[{"phrase": "x"}]', "application/json"), "invalid_json"),
    (_resp(429, b"slow down"), "rate_limited"),
    (_resp(503, b"down"), "http_error"),
])
def test_autocomplete_never_parses_empty_or_invalid_bodies_as_suggestions(resp, kind):
    with pytest.raises(SourceError) as e:
        research.suggestions(resp)
    assert e.value.kind == kind
    assert "JSONDecodeError" not in str(e.value)


def test_autocomplete_valid_answer_returns_only_real_suggestions():
    assert research.suggestions(_resp(200, b'["seo",["seo tools","seo meaning",3]]', "application/json")) == ["seo tools", "seo meaning"]
    assert research.suggestions(_resp(200, b'["zzqx",[]]', "application/json")) == []  # a genuine "no suggestions" answer


def test_bing_204_falls_back_to_the_same_service_on_www_and_never_invents_suggestions():
    hits: list[str] = []

    def handler(request):
        hits.append(request.url.host)
        if request.url.host == "api.bing.com":
            return _resp(204)
        return _resp(200, b'["seo",["seo audit"]]', "application/json")
    got = run(_call(research._bing, handler))
    assert got == ["seo audit"] and hits == ["api.bing.com", "www.bing.com"]

    def both_empty(request):
        return _resp(204)
    with pytest.raises(SourceError) as e:
        run(_call(research._bing, both_empty))
    assert e.value.kind == "http_204_empty"


async def _call(fetcher, handler):
    async with _client(handler) as c:
        return await fetcher(c, "seo", "en", "us")


def test_bing_invalid_json_is_not_retried_on_the_fallback_host():
    hits: list[str] = []

    def handler(request):
        hits.append(request.url.host)
        return _resp(200, b"not json", "text/plain")
    with pytest.raises(SourceError) as e:
        run(_call(research._bing, handler))
    assert e.value.kind == "invalid_json" and hits == ["api.bing.com"]


# ------------------------------------------------------------------------------------------- suggest(): independence, timeouts
def _mixed_handler(calls: dict):
    def handler(request):
        host = request.url.host
        calls[host] = calls.get(host, 0) + 1
        if host == "duckduckgo.com":
            raise httpx.ConnectTimeout("timed out", request=request)
        if host.endswith("bing.com"):
            return _resp(204)
        return _resp(200, b'["x",["local seo agency","seo agency near me"]]', "application/json")
    return handler


def test_one_failing_source_never_hides_the_others_and_timeouts_are_not_dns_errors():
    calls: dict[str, int] = {}

    async def go():
        async with _client(_mixed_handler(calls)) as c:
            return await research.suggest("seo agency", client=c)
    res = run(go())
    assert {k["keyword"] for k in res["keywords"]} == {"local seo agency", "seo agency near me"}
    assert all(k["sources"] == ["google"] for k in res["keywords"])
    assert res["error_kinds"] == {"bing": "http_204_empty", "duckduckgo": "connect_timeout"}
    assert "dns" not in res["errors"]["duckduckgo"].lower() and "TCP connection timed out" in res["errors"]["duckduckgo"]
    # the unreachable host is tried once per run (a probe), not once per expansion query
    assert calls["duckduckgo.com"] == 1 and calls["suggestqueries.google.com"] > 1
    assert research.health_status(0, "http_204_empty") == "unavailable" and research.health_status(0, "connect_timeout") == "failed"


def test_unreachable_source_cools_down_instead_of_being_retried_every_run():
    calls: dict[str, int] = {}

    async def go(**kw):
        async with _client(_mixed_handler(calls)) as c:
            return await research.suggest("seo", sources=["duckduckgo"], client=c, **kw)
    first = run(go())
    second = run(go())
    assert first["error_kinds"]["duckduckgo"] == "connect_timeout" and calls["duckduckgo.com"] == 1
    assert second["error_kinds"]["duckduckgo"] == "connect_timeout" and second["errors"]["duckduckgo"].startswith("skipped:")
    assert calls["duckduckgo.com"] == 1  # no new request during the cool-down
    run(go(use_cooldown=False))  # an explicit check ignores the cool-down
    assert calls["duckduckgo.com"] == 2


def test_live_autocomplete_check_reports_kinds_per_source():
    calls: dict[str, int] = {}
    out = run(readiness.autocomplete_check(client=_client(_mixed_handler(calls))))
    assert out["google"]["status"] == "ok" and out["google"]["suggestions"] == 2
    assert out["bing"] == {"status": "unavailable", "suggestions": 0, "error": out["bing"]["error"], "error_kind": "http_204_empty"}
    assert out["duckduckgo"]["status"] == "failed" and out["duckduckgo"]["error_kind"] == "connect_timeout"


# ------------------------------------------------------------------------------------------- failure classification
def _req():
    return httpx.Request("GET", "https://trends.google.com/trending/rss")


def _chained(outer: Exception, cause: Exception) -> Exception:
    try:
        try:
            raise cause
        except Exception as c:
            raise outer from c
    except Exception as e:
        return e


@pytest.mark.parametrize("exc,kind", [
    (httpx.ConnectError("DNS resolution failed for trends.google.com: [Errno 11001] getaddrinfo failed", request=_req()), "dns_failure"),
    (_chained(httpx.ConnectError("boom", request=_req()), socket.gaierror(11001, "getaddrinfo failed")), "dns_failure"),
    (httpx.ConnectTimeout("", request=_req()), "connect_timeout"),
    (httpx.ReadTimeout("", request=_req()), "read_timeout"),
    (_chained(httpx.ConnectError("x", request=_req()), ConnectionRefusedError(10061, "refused")), "connection_refused"),
    (ModuleNotFoundError("No module named 'chardet'"), "dependency_failure"),
    (SourceError("no", kind="invalid_xml"), "invalid_xml"),
])
def test_failures_are_classified_by_their_real_cause(exc, kind):
    assert classify(exc) == kind


def _patch_client(monkeypatch, handler):
    monkeypatch.setattr(ds_base, "make_client", lambda timeout=20.0: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout))


def test_datasource_request_rejects_204_and_labels_dns_failures(monkeypatch):
    _patch_client(monkeypatch, lambda r: _resp(204))
    with pytest.raises(SourceError) as e:
        run(ds_base.request("GET", "https://trends.google.com/trending/rss"))
    assert e.value.kind == "http_204_empty"

    def dns(request):
        raise httpx.ConnectError("DNS resolution failed for trends.google.com: [Errno 11001] getaddrinfo failed", request=request)
    _patch_client(monkeypatch, dns)
    with pytest.raises(SourceError) as e:
        run(ds_base.request("GET", "https://trends.google.com/trending/rss"))
    assert e.value.kind == "dns_failure" and str(e.value).startswith("Could not connect (DNS resolution failed)")

    def tcp(request):
        raise httpx.ConnectTimeout("timed out", request=request)
    _patch_client(monkeypatch, tcp)
    with pytest.raises(SourceError) as e:
        run(ds_base.request("GET", "https://trends.google.com/trending/rss"))
    assert e.value.kind == "connect_timeout" and "DNS" not in str(e.value)


# ------------------------------------------------------------------------------------------- RSS / XML validation
@pytest.mark.parametrize("body,kind", [
    (b"", "empty_response"),
    (b"<rss><channel><item><title>x</title>", "invalid_xml"),            # truncated
    (b"<html><body>Sorry, unusual traffic</body></html>", "invalid_xml"),  # a block page, not a feed
    (b'{"items": []}', "invalid_xml"),
])
def test_trends_feed_is_validated_as_rss(body, kind):
    with pytest.raises(SourceError) as e:
        parse_rss(body)
    assert e.value.kind == kind


def test_valid_feed_parses_and_entities_are_not_resolved():
    assert parse_rss(RSS).find("channel") is not None
    evil = b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]><rss><channel><item><title>&x;</title></item></channel></rss>'
    root = parse_rss(evil)
    assert "root:" not in (root.findtext("channel/item/title") or "")


# ------------------------------------------------------------------------------------------- sync keeps stale data, bounded retry
def test_failed_sync_keeps_stored_items_and_retries_with_bounded_backoff(client, auth, monkeypatch, trends_state):
    state = {"mode": "ok"}

    def handler(request):
        if state["mode"] == "ok":
            return _resp(200, RSS, "text/xml")
        if state["mode"] == "204":
            return _resp(204)
        if state["mode"] == "html":
            return _resp(200, b"<html>captcha</html>", "text/html")
        raise httpx.ConnectError("DNS resolution failed for trends.google.com: [Errno 11001] getaddrinfo failed", request=request)
    _patch_client(monkeypatch, handler)
    r = client.put("/api/datasources/google_trends/config", headers=auth,
                   json={"enabled": True, "config": {"method": "rss", "country": "US", "refresh_minutes": "720"}})
    assert r.status_code == 200, r.text
    ok = client.post("/api/datasources/google_trends/sync", headers=auth).json()["sync"]
    assert ok["ok"] and ok["stored"] == 2
    with session_scope() as db:
        last_ok = db.query(DataSource).filter_by(key="google_trends").one().last_success_at

    for mode, kind, fails in (("204", "http_204_empty", 1), ("html", "invalid_xml", 2), ("dns", "dns_failure", 3)):
        state["mode"] = mode
        s = client.post("/api/datasources/google_trends/sync", headers=auth).json()["sync"]
        assert not s["ok"] and s["kind"] == kind and s["failures"] == fails and s["items_kept"] == 2
        with session_scope() as db:
            ds = db.query(DataSource).filter_by(key="google_trends").one()
            assert db.query(DataSourceItem).filter_by(source_key="google_trends").count() == 2  # stale cache preserved
            assert ds.last_success_at == last_ok  # only a successful retrieval moves this
            # retried after 15, 30, 60 minutes: not after the full 12 hours, and not immediately
            wait = ds.next_sync_at - utcnow()
            assert timedelta(minutes=15 * 2 ** (fails - 1) - 1) < wait <= timedelta(minutes=15 * 2 ** (fails - 1))
    state["mode"] = "ok"
    again = client.post("/api/datasources/google_trends/sync", headers=auth).json()["sync"]
    assert again["ok"]
    with session_scope() as db:
        ds = db.query(DataSource).filter_by(key="google_trends").one()
        assert ds.status == "connected" and ds.last_error is None and ds.next_sync_at > utcnow() + timedelta(hours=11)


def test_retry_delay_is_bounded():
    from app.datasources.service import retry_delay
    assert [retry_delay(n).total_seconds() // 60 for n in (1, 2, 3)] == [15, 30, 60]
    assert retry_delay(50) == retry_delay(7)  # capped, never grows without limit


# ------------------------------------------------------------------------------------------- readiness for Trends
def _site(client, fixture_site, email):
    from tests.test_qrm import new_user
    h = new_user(client, email)
    site = client.post("/api/sites", headers=h, json={"name": "Trends Shop", "url": fixture_site.url + "/"}).json()
    return h, site["id"]


def _enable_trends(last_sync: dict, last_success=None):
    with session_scope() as db:
        ds = db.query(DataSource).filter_by(key="google_trends").one_or_none()
        if ds is None:
            ds = DataSource(key="google_trends", provider="google_trends", name="Google Trends", config={"method": "rss", "country": "US"})
            db.add(ds)
        ds.enabled, ds.config = True, {"method": "rss", "country": "US"}
        ds.status = "connected" if last_sync.get("ok") else "error"
        ds.last_error = None if last_sync.get("ok") else last_sync.get("error")
        ds.last_sync, ds.last_success_at = last_sync, last_success


def test_readiness_uses_the_most_recent_trends_outcome_not_an_old_error(client, fixture_site, trends_state):
    h, sid = _site(client, fixture_site, "pf-trends@example.com")
    old = utcnow() - timedelta(hours=4)
    _enable_trends({"ok": False, "error": "Could not connect (DNS resolution failed): ConnectError", "kind": "dns_failure",
                    "at": old.isoformat()}, last_success=old - timedelta(days=1))
    with session_scope() as db:
        db.merge(Setting(key="trends_feed:US", value={"last_success_at": (old + timedelta(hours=1)).isoformat(timespec="seconds"),
                                                      "last_attempt_at": (old + timedelta(hours=1)).isoformat(timespec="seconds"), "last_error": None}))
    by = {p["key"]: p for p in client.get(f"/api/sites/{sid}/keyword-research/status", headers=h).json()["providers"]}
    assert by["trends"]["state"] == "available" and by["trends"]["error"] is None

    # a newer failure wins, is labelled by kind, and says the cached data is kept
    with session_scope() as db:
        db.merge(Setting(key="trends_feed:US", value={"last_success_at": (old + timedelta(hours=1)).isoformat(timespec="seconds"),
                                                      "last_attempt_at": utcnow().isoformat(timespec="seconds"),
                                                      "last_error": "Could not connect (TCP connection timed out ...): ConnectTimeout",
                                                      "last_error_kind": "connect_timeout"}))
        db.add(DataSourceItem(source_key="google_trends_rss:US", provider="google_trends", metric="trending_search", term="x", fetched_at=old))
    by = {p["key"]: p for p in client.get(f"/api/sites/{sid}/keyword-research/status", headers=h).json()["providers"]}
    t = by["trends"]
    assert t["state"] == "failed" and "TCP connection timed out" in t["detail"] and "DNS" not in t["detail"]
    assert "kept" in t["detail"] and "port 443" in t["action"] and not t["ready"]


def test_live_trends_check_counts_only_a_valid_feed(client, fixture_site, monkeypatch, trends_state):
    h, sid = _site(client, fixture_site, "pf-trends-live@example.com")
    _enable_trends({"ok": False, "error": "old", "kind": "dns_failure", "at": utcnow().isoformat()})

    async def no_autocomplete(client=None):
        return {}
    monkeypatch.setattr(readiness, "autocomplete_check", no_autocomplete)
    with session_scope() as db:
        before = db.query(DataSourceItem).filter(DataSourceItem.source_key.like("google_trends%")).count()
    for body, state in ((RSS, "available"), (b"<html>blocked</html>", "failed"), (b"", "temporarily_unavailable")):
        _patch_client(monkeypatch, lambda r, b=body: _resp(200, b, "text/xml") if b else _resp(204))
        by = {p["key"]: p for p in client.get(f"/api/sites/{sid}/keyword-research/status?test=true", headers=h).json()["providers"]}
        assert by["trends"]["state"] == state, (body, by["trends"])
        if state == "available":
            assert "valid RSS with 2 trends" in by["trends"]["detail"]
    with session_scope() as db:  # a live check is read-only: it never stores or deletes items
        assert db.query(DataSourceItem).filter(DataSourceItem.source_key.like("google_trends%")).count() == before


# ------------------------------------------------------------------------------------------- dependency failures
def test_dependency_check_uses_requests_own_rule(monkeypatch):
    from importlib import metadata
    real = metadata.version

    def fake(versions):
        def version(name):
            if name in versions:
                if versions[name] is None:
                    raise metadata.PackageNotFoundError(name)
                return versions[name]
            return real(name)
        return version
    # a chardet outside every requests release's supported range (2.32 allows <6, 2.34 allows <8)
    monkeypatch.setattr(metadata, "version", fake({"chardet": "99.0.0", "charset-normalizer": "3.4.7"}))
    bad = readiness.dependency_check()
    assert not bad["ok"] and "chardet 99.0.0" in bad["problems"][0] and "compatibility check rejects" in bad["problems"][0]
    monkeypatch.setattr(metadata, "version", fake({"chardet": "5.2.0", "charset-normalizer": "3.4.7"}))
    assert readiness.dependency_check()["ok"]
    monkeypatch.setattr(metadata, "version", fake({"chardet": None, "charset-normalizer": "3.4.7"}))
    assert readiness.dependency_check()["ok"]  # without chardet, requests uses charset-normalizer


def test_broken_requests_install_is_reported_not_raised(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "requests", None)  # import requests -> ImportError
    out = readiness.dependency_check()
    assert not out["ok"] and "could not be imported" in out["problems"][0]


def test_readiness_shows_the_dependency_problem_separately(client, fixture_site, monkeypatch):
    h, sid = _site(client, fixture_site, "pf-deps@example.com")
    monkeypatch.setattr(readiness, "dependency_check", lambda: {"ok": False, "problems": ["requests 2.32.5 does not support chardet 7.6.0"],
                                                                 "packages": {}, "virtualenv": False, "python": "3.11.9"})
    by = {p["key"]: p for p in client.get(f"/api/sites/{sid}/keyword-research/status", headers=h).json()["providers"]}
    assert by["python_env"]["state"] == "failed" and "chardet 7.6.0" in by["python_env"]["detail"]
    assert by["python_env"]["error"] == "dependency_failure" and not by["python_env"]["required"]
    assert by["crawl"]["state"] != "failed"  # statuses stay independent


def test_errors_recorded_by_older_runs_are_classified_without_changing_them():
    assert readiness.legacy_kind("bing autocomplete: JSONDecodeError: Expecting value: line 1 column 1 (char 0)") == "empty_response"
    assert readiness.legacy_kind("duckduckgo autocomplete: ConnectTimeout: ") == "connect_timeout"
    assert readiness.legacy_kind("Could not connect: ConnectError: DNS resolution failed for x: [Errno 11001] getaddrinfo failed") == "dns_failure"
    assert readiness.legacy_kind("something else") == "error"


# ------------------------------------------------------------------------------------------- live checks replace older failures
def test_a_successful_live_test_replaces_an_older_failure(client, fixture_site, monkeypatch, trends_state):
    from app.models import Job, Site
    h, sid = _site(client, fixture_site, "pf-persist@example.com")
    with session_scope() as db:
        uid = db.get(Site, sid).owner_id
        db.add(Job(kind="keyword_research", status="completed", site_id=sid, owner_id=uid, finished_at=utcnow() - timedelta(hours=2),
                   result={"data_sources": {}, "warnings": ["bing autocomplete: JSONDecodeError: Expecting value: line 1 column 1 (char 0)",
                                                            "duckduckgo autocomplete: ConnectTimeout: "]}))
    _enable_trends({"ok": False, "error": "Could not connect (DNS resolution failed): x", "kind": "dns_failure",
                    "at": (utcnow() - timedelta(hours=3)).isoformat()})
    url = f"/api/sites/{sid}/keyword-research/status"
    before = {p["key"]: p for p in client.get(url, headers=h).json()["providers"]}
    assert before["autocomplete_bing"]["state"] == "temporarily_unavailable" and before["trends"]["state"] == "failed"

    async def live_ac(client=None):
        return {"google": {"status": "ok", "suggestions": 10, "error": None, "error_kind": None},
                "bing": {"status": "ok", "suggestions": 25, "error": None, "error_kind": None},
                "duckduckgo": {"status": "failed", "suggestions": 0, "error": "TCP connection timed out (ConnectTimeout)", "error_kind": "connect_timeout"}}

    async def live_trends(config=None):
        return {"status": "ok", "items": 10, "error": None, "error_kind": None, "url": "https://trends.google.com/trending/rss?geo=US"}
    monkeypatch.setattr(readiness, "autocomplete_check", live_ac)
    monkeypatch.setattr(readiness, "trends_check", live_trends)
    client.get(url + "?test=true", headers=h)

    after = {p["key"]: p for p in client.get(url, headers=h).json()["providers"]}  # a normal view, no live calls
    assert after["autocomplete_bing"]["state"] == "available" and "25 suggestions in a live test" in after["autocomplete_bing"]["detail"]
    assert after["autocomplete_google"]["state"] == "available"
    assert after["autocomplete_duckduckgo"]["state"] == "failed" and "TCP connection timed out" in after["autocomplete_duckduckgo"]["detail"]
    assert after["trends"]["state"] == "available" and after["trends"]["error"] is None

    # a research run newer than the live test takes precedence again
    with session_scope() as db:
        db.add(Job(kind="keyword_research", status="completed", site_id=sid, owner_id=uid, finished_at=utcnow() + timedelta(minutes=1),
                   result={"data_sources": {"autocomplete": {"bing": {"status": "unavailable", "suggestions": 0, "error": "HTTP 204 with an empty body",
                                                                      "error_kind": "http_204_empty",
                                                                      "checked_at": (utcnow() + timedelta(minutes=1)).isoformat(timespec="seconds")}}},
                           "warnings": []}))
    latest = {p["key"]: p for p in client.get(url, headers=h).json()["providers"]}
    assert latest["autocomplete_bing"]["state"] == "temporarily_unavailable" and "HTTP 204" in latest["autocomplete_bing"]["detail"]


def test_read_only_live_checks_do_not_persist(client, fixture_site, monkeypatch, trends_state):
    from app.models import Site, User
    h, sid = _site(client, fixture_site, "pf-readonly@example.com")

    async def live_ac(client=None):
        return {"bing": {"status": "ok", "suggestions": 3, "error": None, "error_kind": None}}
    monkeypatch.setattr(readiness, "autocomplete_check", live_ac)
    with session_scope() as db:
        site = db.get(Site, sid)
        before = db.get(Setting, readiness.CHECKS_KEY)
        before = dict(before.value) if before else None
        asyncio.run(readiness.providers(db, site, db.get(User, site.owner_id), live=True))
        db.flush()
        now = db.get(Setting, readiness.CHECKS_KEY)
        assert (dict(now.value) if now else None) == before


# ------------------------------------------------------------------------------------------- AI rate limit and fallback
def test_rate_limited_ai_provider_names_the_working_fallback(client, fixture_site, monkeypatch):
    import uuid

    from app.ai_providers import manager
    from app.models import AiRun, Site
    h, sid = _site(client, fixture_site, "pf-ai@example.com")
    with session_scope() as db:
        uid = db.get(Site, sid).owner_id
        t = utcnow()
        db.add(AiRun(run_uid=str(uuid.uuid4()), owner_id=uid, provider="gemini", prompt_version="v", status="error", error_kind="AIRateLimitError",
                     error="Google Gemini is rate limiting requests. Google asks to wait 1298 s. (You exceeded your current quota...)",
                     created_at=t - timedelta(seconds=30)))
        db.add(AiRun(run_uid=str(uuid.uuid4()), owner_id=uid, provider="groq", prompt_version="v", status="ok", created_at=t))
    monkeypatch.setattr(manager, "resolve", lambda db, user, task: {"provider": "gemini", "model": "gemini-x"})
    ai = {p["key"]: p for p in client.get(f"/api/sites/{sid}/keyword-research/status", headers=h).json()["providers"]}["ai"]
    assert ai["state"] == "temporarily_unavailable" and not ai["ready"]
    assert "gemini is rate limited (quota exceeded)" in ai["detail"] and "about 22 min" in ai["detail"]
    assert "groq answered successfully as the fallback" in ai["detail"] and ai["fallback"]["provider"] == "groq"
    assert ai["error"].startswith("AIRateLimitError") and "quota" in ai["action"]


# ------------------------------------------------------------------------------------------- the running interpreter
def test_environment_diagnostics_describe_the_running_interpreter(client):
    import os
    import sys
    d = readiness.dependency_check()
    assert d["executable"] == sys.executable and d["pid"] == os.getpid() and d["virtualenv"] == (sys.prefix != sys.base_prefix)
    body = client.get("/api/health").json()
    assert body["status"] == "ok" and set(body["python"]) == {"virtualenv", "dependencies_ok"}  # no paths in the public health check
    assert body["python"]["dependencies_ok"] == d["ok"]


def test_provider_503_after_quota_errors_is_temporary_and_mentions_the_rate_limit(client, fixture_site, monkeypatch):
    import uuid

    from app.ai_providers import manager
    from app.models import AiRun, Site
    h, sid = _site(client, fixture_site, "pf-ai503@example.com")
    with session_scope() as db:
        uid = db.get(Site, sid).owner_id
        t = utcnow()
        for i, (prov, status, kind, err) in enumerate([
                ("gemini", "error", "AIRateLimitError", "Google Gemini is rate limiting requests. Google asks to wait 137 s."),
                ("gemini", "error", "AIUnavailableError", "Google Gemini is temporarily unavailable (HTTP 503)."),
                ("groq", "ok", None, None)]):
            db.add(AiRun(run_uid=str(uuid.uuid4()), owner_id=uid, provider=prov, prompt_version="v", status=status, error_kind=kind, error=err,
                         created_at=t - timedelta(minutes=10 - i)))
    monkeypatch.setattr(manager, "resolve", lambda db, user, task: {"provider": "gemini", "model": "gemini-x"})
    ai = {p["key"]: p for p in client.get(f"/api/sites/{sid}/keyword-research/status", headers=h).json()["providers"]}["ai"]
    assert ai["state"] == "temporarily_unavailable"
    assert "temporarily unavailable on its last call (Google Gemini is temporarily unavailable (HTTP 503))" in ai["detail"]
    assert "rate limited (quota exceeded) 1 time" in ai["detail"] and "groq answered successfully as the fallback" in ai["detail"]
