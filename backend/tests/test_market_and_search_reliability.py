"""Per-project target markets (missing / unverified / confirmed, never a guessed country for volumes), SearXNG engine reliability
(failure kinds, per-engine health, blocked engines left out of fallbacks, individual engine checks, empty answers are not successes),
partial discovery runs keep earlier competitors, and the combined research status. Mocked HTTP only: no live search engine."""
from __future__ import annotations

import httpx
import pytest

from app.api import keyword_agent as ka
from app.db import session_scope
from app.models import Competitor, Setting, Site
from app.serp import analyzer
from app.services import competitors as comp
from app.services import market
from app.services.settings_store import set_setting
from tests.test_competitor_real_discovery import CFG, _answer, _mkt, _mock, _run


@pytest.fixture(autouse=True)
def _fresh_provider_state():
    analyzer.clear_cache()
    analyzer._HEALTH.clear()  # noqa: SLF001 - health is per process; each test starts clean
    yield
    analyzer.clear_cache()
    analyzer._HEALTH.clear()  # noqa: SLF001


def _site(client, auth, name: str, url: str) -> int:
    r = client.post("/api/sites", headers=auth, json={"name": name, "url": url})
    assert r.status_code == 201, r.text
    return r.json()["id"]


# ------------------------------------------------------------------------------------------------ markets
def test_missing_market_is_reported_and_no_volumes_are_requested_for_a_guessed_country(client, auth):
    sid = _site(client, auth, "No market", "https://no-market-example.com/")
    with session_scope() as db:
        site = db.get(Site, sid)
        m = market.resolve(db, site)
        assert m["status"] == "missing" and m["missing"] and "AI Keywords > Market" in m["missing"]
        assert m["market_problem"] and "not requested" in m["market_problem"]  # never Google Ads volumes for a placeholder country
        r = market.readiness(db, site)
        assert r["ready"] is False and r["country"] is None and r["label"] is None and r["missing"][0]["what"] == "Target market"


def test_a_country_code_domain_is_only_an_unverified_hint(client, auth):
    sid = _site(client, auth, "UK hint", "https://hint-example.co.uk/")
    with session_scope() as db:
        m = market.resolve(db, db.get(Site, sid))
        assert m["country"] == "gb" and m["status"] == "unverified" and m["market_problem"] and "only a hint" in m["market_problem"]


def test_markets_are_saved_per_project_with_country_region_cities_and_service_areas(client, auth):
    a = _site(client, auth, "Project A", "https://project-a-example.com/")
    b = _site(client, auth, "Project B", "https://project-b-example.com/")
    r = client.put(f"/api/sites/{a}/market", headers=auth, json={"country": "us", "lang": "en", "region": "IL", "cities": ["Springfield"],
                                                                 "coverage": "city_surrounding", "areas": ["Peoria", "Decatur"]})
    assert r.status_code == 200, r.text
    with session_scope() as db:
        ma = market.readiness(db, db.get(Site, a))
        mb = market.readiness(db, db.get(Site, b))
    assert ma["ready"] and ma["status"] == "confirmed" and ma["country"] == "us" and ma["cities"] == ["Springfield"]
    assert {"springfield", "peoria", "decatur"} <= set(ma["places"]) and ma["service_areas"] == ["Peoria", "Decatur"] and not ma["missing"]
    assert mb["status"] == "missing" and not mb["ready"]  # project B is untouched by A's market
    with session_scope() as db:
        assert market.resolve(db, db.get(Site, a))["market_problem"] is None


def test_research_status_reports_each_area_separately_with_what_is_missing(client, auth, crawled):
    sid = crawled["site"]["id"]
    st = client.get(f"/api/sites/{sid}/research-status", headers=auth).json()
    assert set(st) >= {"market", "keyword_research", "competitor_discovery", "search_infrastructure"}
    kw, cd = st["keyword_research"], st["competitor_discovery"]
    assert kw["status"] == "limited" and any(m["what"] == "Target market" and m["fix"] for m in kw["missing"])
    assert "never estimated" in kw["metrics"]["search_volume"] or kw["metrics"]["search_volume"] == "Google Ads"
    assert cd["status"] == "blocked" and cd["can_retry"] is False and any(m["where"] == "market" for m in cd["missing"])
    assert st["search_infrastructure"]["status"] in ("not_configured", "not_checked", "ok", "degraded", "failing", "cooling_down")
    other = _site(client, auth, "Someone else's", "https://elsewhere-example.com/")
    r = client.post("/api/auth/register", json={"email": "intruder@example.com", "password": "correct horse battery"})
    assert client.get(f"/api/sites/{other}/research-status", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).status_code == 404


# ------------------------------------------------------------------------------------------------ engine failure kinds
@pytest.mark.parametrize("reason,kind", [("Suspended: CAPTCHA", "captcha"), ("too many requests", "rate_limited"), ("HTTP 429", "rate_limited"),
                                         ("Suspended: access denied", "access_denied"), ("Suspended: too many requests", "rate_limited"),
                                         ("timeout", "timeout"), ("Suspended: SearxEngineException", "suspended"),
                                         ("httpx.ConnectError", "network"), ("parsing error", "parse_error"), ("something odd", "error")])
def test_engine_failure_reasons_are_classified(reason, kind):
    assert analyzer.classify_engine_failure(reason) == kind


async def test_all_engines_unavailable_is_a_failure_not_an_empty_result(monkeypatch):
    _mock(monkeypatch, lambda req: _answer(req, [], unresponsive_engines=[["google", "Suspended: CAPTCHA"], ["brave", "timeout"],
                                                                           ["google cse", "too many requests"]]))
    with pytest.raises(analyzer.SerpError) as e:
        await analyzer.search(CFG, "plumber springfield")
    assert e.value.kind == "engines_failed" and "CAPTCHA" in str(e.value)
    h = analyzer.health("searxng")
    assert h["successes"] == 0 and h["status"] != "ok"


async def test_partial_engine_results_are_kept_and_engine_health_says_who_works(monkeypatch):
    _mock(monkeypatch, lambda req: _answer(req, [{"url": "https://acme-plumbing.com/", "title": "Acme Plumbing", "content": "Plumber", "engines": ["bing"]}],
                                             unresponsive_engines=[["google", "Suspended: CAPTCHA"], ["mojeek", "timeout"]]))
    out = await analyzer.search(CFG, "plumber springfield")
    assert out["status"] == "ok" and out["partial"] and [r["domain"] for r in out["results"]] == ["acme-plumbing.com"]
    assert {e["engine"]: e["kind"] for e in out["engines_failed"]} == {"google": "captcha", "mojeek": "timeout"}
    h = analyzer.health("searxng")
    assert h["engines"]["bing"]["status"] == "working" and h["engines"]["google"]["status"] == "blocked"
    assert h["engines"]["mojeek"]["status"] == "failing" and h["engines"]["google"]["fix"] and h["blocked_engines"] == ["google"]
    assert analyzer.blocked_engines() == {"google"}


async def test_an_empty_answer_is_never_counted_as_a_successful_search(monkeypatch):
    _mock(monkeypatch, lambda req: _answer(req, []))
    out = await analyzer.search(CFG, "nothing here")
    h = analyzer.health("searxng")
    assert out["status"] == "empty" and h["successes"] == 0 and h["empty"] == 1 and h["last_ok_at"] is None and h["status"] == "degraded"


async def test_fallback_searches_leave_blocked_engines_out(monkeypatch):
    asked = []

    def handler(req):
        if req.url.path == "/config":
            return httpx.Response(200, json={"engines": [{"name": n, "categories": ["general", "web"], "enabled": True} for n in ("bing", "google", "mojeek", "qwant")]})
        asked.append(req.url.params.get("engines"))
        if req.url.params.get("engines"):
            return _answer(req, [{"url": f"https://plumber{i}.com/", "title": "Plumber Springfield", "content": "plumber springfield", "engines": ["qwant"]}
                                 for i in range(4)])
        return _answer(req, [{"url": "https://unrelated.com/", "title": "Cats", "content": "cats", "engines": ["bing"]}],
                       unresponsive_engines=[["google", "Suspended: CAPTCHA"]])
    _mock(monkeypatch, handler)

    async def engines(_cfg):
        return ["bing", "google", "mojeek", "qwant"]
    monkeypatch.setattr(analyzer, "web_engines", engines)  # the instance's general web engines (its /config)
    out = await ka.search_with_fallback(CFG, "plumber springfield", "us", "en", ["springfield"])
    fallback = [e for e in asked if e]
    assert fallback and "google" not in fallback[0].split(",") and "bing" in fallback[0].split(",")
    assert out["fallback"]["used"] and out["relevant_results"] >= 3


async def test_each_engine_is_checked_individually(monkeypatch):
    def handler(req):
        if req.url.path == "/config":
            return httpx.Response(200, json={"engines": [{"name": n, "categories": ["general", "web"], "enabled": n != "qwant"}
                                                         for n in ("bing", "google", "google cse", "brave", "duckduckgo", "qwant")]})
        e = req.url.params["engines"]
        if e == "bing":
            return _answer(req, [{"url": "https://example.org/", "title": "x", "engines": ["bing"]}])
        reason = {"google": "Suspended: CAPTCHA", "google cse": "too many requests", "brave": "timeout"}.get(e)
        return _answer(req, [], unresponsive_engines=[[e, reason]] if reason else [])
    _mock(monkeypatch, handler)
    rep = await analyzer.probe_engines(CFG)
    by = {r["engine"]: r for r in rep["engines"]}
    assert set(by) == {"bing", "google", "google cse", "brave", "duckduckgo"}  # disabled engines are not checked unless named
    assert by["bing"]["status"] == "working" and by["google"]["status"] == "captcha" and by["google cse"]["status"] == "rate_limited"
    assert by["brave"]["status"] == "timeout" and by["duckduckgo"]["status"] == "no_results" and by["google"]["fix"]
    assert rep["working"] == ["bing"] and rep["usable"] and set(rep["blocked"]) == {"google", "google cse"} and rep["failing"] == ["brave"]
    assert analyzer.health("searxng")["engines"]["google"]["status"] == "blocked"
    named = await analyzer.probe_engines(CFG, engines=["qwant"])
    assert [r["engine"] for r in named["engines"]] == ["qwant"] and not named["usable"] and "None of the 1" in named["summary"]


async def test_engine_check_reports_an_unreachable_searxng(monkeypatch):
    def handler(req):
        raise httpx.ConnectError("refused")
    _mock(monkeypatch, handler)
    with pytest.raises(analyzer.SerpError) as e:
        await analyzer.probe_engines(CFG)
    assert e.value.kind == "network"


def test_engine_endpoint_runs_the_check_and_returns_no_secrets(client, auth, monkeypatch):
    def handler(req):
        if req.url.path == "/config":
            return httpx.Response(200, json={"engines": [{"name": "bing", "categories": ["general", "web"], "enabled": True}]})
        return _answer(req, [{"url": "https://example.org/", "title": "x", "engines": ["bing"]}])
    _mock(monkeypatch, handler)
    with session_scope() as db:
        row = db.get(Setting, "serp")
        before = dict(row.value) if row and isinstance(row.value, dict) else None
    try:
        with session_scope() as db:
            set_setting(db, "serp", {"provider": "searxng", "searxng_url": "http://searx.test"})
            db.commit()
        r = client.get("/api/serp/engines", headers=auth, params={"test": "true"}).json()
        assert r["available"] and r["check"]["working"] == ["bing"] and r["seen"]["working"] == ["bing"]
        assert client.get("/api/serp/engines", headers=auth).json()["seen"]["engines"]["bing"]["status"] == "working"
    finally:
        with session_scope() as db:
            row = db.get(Setting, "serp")
            if before is None and row is not None:
                db.delete(row)
            elif before is not None and row is not None:
                row.value = before
            db.commit()


# ------------------------------------------------------------------------------------------------ discovery
def test_unavailable_search_engines_stop_discovery_without_inventing_competitors(monkeypatch):
    async def down(cfg, q, country="us", lang="en", num=10):
        raise analyzer.SerpError("SearXNG returned no results because its search engines did not answer: google (Suspended: CAPTCHA)",
                                 kind="engines_failed")
    (disc, _s, block), warnings = _run(monkeypatch, search=down)
    assert disc["competitors"] == [] and block["status"] == "search_failed" and block["outcome"]["key"] == "provider_failure"
    assert block["provider_status"]["searches_failed"] >= 1 and block["provider_status"]["searches_ok"] == 0


def test_a_search_with_only_unrelated_results_is_not_counted_as_answered(monkeypatch):
    async def junk(cfg, q, country="us", lang="en", num=10):
        return {"results": [{"position": 1, "url": "https://catpictures.example/", "title": "Cat pictures", "snippet": "Cute kittens"}],
                "raw_count": 1, "engines_answered": ["bing"], "engines_failed": [], "partial": False, "http_status": 200, "execution_ms": 5}
    (_disc, _s, block), _w = _run(monkeypatch, search=junk)
    assert all(q["status"] == "empty" and q["reason"] == "only unrelated results" for q in block["query_status"])
    assert block["provider_status"]["searches_ok"] == 0


def test_successful_validation_still_needs_the_competitors_own_website(monkeypatch):
    (disc, _s, block), _w = _run(monkeypatch)
    by = {c["domain"]: c for c in disc["competitors"]}
    assert "yelp.com" not in by and "chicagobakery.com" not in by  # a directory / list page and a business without the services
    assert by["loopseo.com"]["evidence"]["services"] and by["loopseo.com"]["evidence_pages"]  # why it qualifies is stored


def test_a_partial_discovery_run_keeps_competitors_found_earlier(client, auth):
    sid = _site(client, auth, "Partial", "https://partial-example.com/")
    with session_scope() as db:
        for dom in ("kept-earlier.com", "also-earlier.com"):
            db.add(Competitor(site_id=sid, name=dom, url=f"https://{dom}/", domain=dom, source="keyword_research", kind="Direct",
                              details={"status": "active", "discovery_version": comp.DISCOVERY_VERSION}))
        db.flush()
        disc = {"competitors": [], "market": "Springfield"}
        assert comp.refresh_saved(db, sid, disc, set(), complete=False)["no_longer_active"] == 0
        assert all(comp.is_active(c) for c in db.query(Competitor).filter(Competitor.site_id == sid))
        # a complete run counts the miss but never retires on its own; only competitors the owner selects are retired
        assert comp.refresh_saved(db, sid, disc, set(), complete=True)["no_longer_active"] == 0
        assert all(comp.is_active(c) and c.details["missed_runs"] == 1 for c in db.query(Competitor).filter(Competitor.site_id == sid))
        assert comp.refresh_saved(db, sid, disc, set(), complete=True, retire={"kept-earlier.com", "also-earlier.com"})["no_longer_active"] == 2
        db.rollback()


def test_discovery_uses_only_the_projects_saved_market(monkeypatch):
    m = _mkt(saved={"country": "gb", "lang": "en", "cities": ["Leeds"], "coverage": "city"}, country="gb")
    (_d, searched, block), _w = _run(monkeypatch, mkt=m)
    assert searched and all("leeds" in q for q in searched) and not any("chicago" in q for q in searched)
    assert block["target_market"]["country"] == "gb"
