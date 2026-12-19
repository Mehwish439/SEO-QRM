"""Free SEO data intelligence: metric states (missing is never 0), irrelevant-keyword rejection, evidence-ranked recommendations,
SearXNG retrieval/retry/cache/health, difficulty evidence labels, and Search Console sync facts with project isolation.
All HTTP is mocked: nothing here is live-provider verification."""
from __future__ import annotations

import copy
from datetime import date, timedelta

import httpx
import pytest

from app.db import session_scope
from app.integrations import gsc
from app.keywords import evidence
from app.models import GscRow, Job, Site
from app.serp import analyzer, insight
from tests.test_qrm import new_user

E = evidence


def _report(rows: list[dict], *, gsc_ok=True, gsc_to="2026-12-15", ads="not set up", serp_error=None, verified=2, competitors=1, rss=True) -> dict:
    return {"keywords": rows, "competitors": [{"domain": f"rival{i}.com"} for i in range(competitors)],
            "data_sources": {"generated_at": "2026-12-18T08:00:00",
                             "search_console": {"available": gsc_ok, "reason": None if gsc_ok else "No Search Console property is selected.",
                                                "queries": 10 if gsc_ok else 0, "from": "2026-09-17" if gsc_ok else None, "to": gsc_to if gsc_ok else None},
                             "google_ads": {"status": ads, "reason": "Google Ads is not set up."},
                             "search_results": {"provider": "searxng", "error": serp_error, "searches": 20},
                             "google_trends_rss": {"status": "available" if rss else "not_fetched", "geo": "US", "last_success_at": "2026-12-18T07:50:00" if rss else None},
                             "business_profile": {"verified_services": verified}}}


def _row(kw: str, **kw_args) -> dict:
    base = {"keyword": kw, "intent": "commercial", "intent_class": "commercial_investigation", "intent_label": "Commercial investigation",
            "intent_by": "rules + search results", "intent_uncertain": False, "off_topic": False, "service_match": None, "brand": False, "local": False,
            "volume": None, "gsc": None, "difficulty": None, "difficulty_detail": None, "competitor_pages": {}, "trend_evidence": None,
            "sources": ["autocomplete"], "mapping": {"decision": "create"}, "action": "Create New Landing Page", "why": ["matches a service"], "score": 50,
            "target_url": None, "location_name": "Bloomingdale, IL", "gap": False}
    return {**base, **kw_args}


# ----------------------------------------------------------------------------- metric states: never zero for missing data
def test_missing_data_is_never_a_zero_value():
    rep = evidence.enrich(_report([_row("iso 9001 consulting")], gsc_ok=False, rss=False, serp_error="timeout"))
    m = rep["keywords"][0]["metrics"]
    assert m["search_volume"]["status"] == E.UNAVAILABLE and m["impressions"]["status"] == E.UNAVAILABLE
    assert m["difficulty"]["status"] == E.UNAVAILABLE and m["competition"]["status"] == E.UNAVAILABLE and m["trend"]["status"] == E.UNAVAILABLE
    for name, x in m.items():
        if x["status"] in (E.UNAVAILABLE, E.NO_DATA, E.NOT_CHECKED):
            assert x["value"] is None, name
            assert x["explanation"], name  # every unavailable metric says why
    assert "never used to invent" in m["search_volume"]["explanation"]


def test_gsc_states_available_no_data_and_stale():
    seen = _row("iso consulting", gsc={"impressions": 120, "clicks": 3, "position": 14.2})
    unseen = _row("iso audit checklist")
    rep = evidence.enrich(_report([seen, unseen]))
    a, b = rep["keywords"]
    assert a["metrics"]["impressions"] == {**a["metrics"]["impressions"], "value": 120, "status": E.AVAILABLE, "source": "Google Search Console"}
    assert a["metrics"]["ctr"]["value"] == 0.025 and a["metrics"]["position"]["value"] == 14.2
    assert b["metrics"]["impressions"]["status"] == E.NO_DATA and b["metrics"]["impressions"]["value"] is None
    assert "not proof of zero" in b["metrics"]["impressions"]["explanation"]
    stale = evidence.enrich(_report([seen], gsc_to="2026-11-20"))["keywords"][0]["metrics"]["impressions"]
    assert stale["status"] == E.STALE and stale["value"] == 120 and "sync Search Console again" in stale["explanation"]


def test_ctr_is_not_available_without_impressions():
    rep = evidence.enrich(_report([_row("x consulting", gsc={"impressions": 0, "clicks": 0, "position": None})]))
    ctr = rep["keywords"][0]["metrics"]["ctr"]
    assert ctr["status"] == E.NO_DATA and ctr["value"] is None


def test_difficulty_states_and_labels():
    est = _row("iso consulting", difficulty=41, difficulty_detail={"level": "Moderate", "status": "estimated",
                                                                    "factors": [{"points": 1}] * 6 + [{"points": None}]})
    insufficient = _row("iso rare", difficulty_detail={"status": "insufficient_data", "reason": "Insufficient data: only 3 competing result(s)."})
    unchecked = _row("iso other")
    a, b, c = evidence.enrich(_report([est, insufficient, unchecked]))["keywords"]
    assert a["metrics"]["difficulty"]["status"] == E.ESTIMATED and a["metrics"]["difficulty"]["method"] == "Calculated estimate"
    assert a["metrics"]["difficulty"]["value"] == 41 and "No backlink" in a["metrics"]["difficulty"]["explanation"]
    assert b["metrics"]["difficulty"]["status"] == E.UNAVAILABLE and b["metrics"]["difficulty"]["method"] == "Insufficient evidence"
    assert c["metrics"]["difficulty"]["status"] == E.NOT_CHECKED and c["metrics"]["difficulty"]["value"] is None


def test_difficulty_calculation_carries_evidence_label():
    parts = {"core": ["iso"], "locations": []}
    few = insight.difficulty([{"url": "https://a.com/", "category": "direct_competitor"}], parts, "commercial")
    assert few["score"] is None and few["evidence_label"] == "Insufficient evidence"
    rows = [{"url": f"https://site{i}.com/iso", "category": "direct_competitor", "relevance": 0.8, "page_type": "service", "included": True, "fetched": True,
             "title": "ISO", "h1": "ISO"} for i in range(8)]
    est = insight.difficulty(rows, parts, "commercial")
    assert est["score"] is not None and est["evidence_label"] == "Calculated estimate" and "No backlinks" in est["method"]


def test_competitor_evidence_uses_verified_competitors_only():
    with_rivals = _row("iso consulting", competitor_pages={"rival0.com": "https://rival0.com/iso"})
    rep = evidence.enrich(_report([with_rivals]))
    comp = rep["keywords"][0]["metrics"]["competition"]
    assert comp["status"] == E.AVAILABLE and comp["value"] == 1 and "Directories and marketplaces are never counted" in comp["explanation"]
    none_saved = evidence.enrich(_report([_row("iso consulting", sources=["search results"])], competitors=0))
    assert none_saved["keywords"][0]["metrics"]["competition"]["status"] == E.NO_DATA


def test_trend_rss_states_never_claim_interest_scores():
    t = _row("iso consulting", trend_evidence={"term": "iso 9001 update", "geo": "US", "method": "word match", "why": "same topic", "published": "2026-12-18",
                                               "confidence": "low"})
    a, b = evidence.enrich(_report([t, _row("iso audit")]))["keywords"]
    assert a["metrics"]["trend"]["status"] == E.AVAILABLE and "no interest score" in a["metrics"]["trend"]["explanation"]
    assert b["metrics"]["trend"]["status"] == E.NO_DATA and b["metrics"]["trend"]["value"] is None


# ----------------------------------------------------------------------------- recommendation accuracy
def test_keywords_for_services_not_provided_are_rejected():
    """A business whose verified services are quality-management consulting must not be told to target "alternative medicine near me"."""
    alt = _row("alternative medicine near me", intent="transactional", intent_class="local_commercial", local=True)
    off = _row("celebrity news", off_topic=True, intent="informational", intent_class="informational",
               gsc={"impressions": 4, "clicks": 0, "position": 60.0})
    good = _row("iso 9001 consulting bloomingdale", service_match="ISO 9001 consulting", local=True, intent="transactional",
                intent_class="local_commercial", gsc={"impressions": 80, "clicks": 2, "position": 18.0}, mapping={"decision": "improve"},
                action="Improve Existing Content", target_url="https://example.com/iso-9001/")
    rep = evidence.enrich(_report([alt, off, good]))
    by = {r["keyword"]: r for r in rep["keywords"]}
    assert by["alternative medicine near me"]["service_fit"]["status"] == "not_verified"
    assert by["alternative medicine near me"]["recommendation"]["recommended"] is False
    assert by["alternative medicine near me"]["recommendation"]["action"].startswith("Confirm the service first")
    assert by["celebrity news"]["service_fit"]["status"] == "not_offered"
    assert by["celebrity news"]["recommendation"]["action"].startswith("Do not target")
    assert rep["recommended_order"] == ["iso 9001 consulting bloomingdale"]
    assert {x["keyword"] for x in rep["rejected_keywords"]} == {"alternative medicine near me", "celebrity news"}


def test_recommendation_has_every_required_field_and_evidence():
    good = _row("iso 9001 consulting bloomingdale", service_match="ISO 9001 consulting", local=True, intent="transactional",
                intent_class="local_commercial", gsc={"impressions": 80, "clicks": 2, "position": 18.0}, mapping={"decision": "improve", "reason": "page matches"},
                action="Improve Existing Content", target_url="https://example.com/iso-9001/", competitor_pages={"rival0.com": "https://rival0.com/"})
    r = evidence.enrich(_report([good]))["keywords"][0]
    rec = r["recommendation"]
    assert {"target_keyword", "intent", "service", "location", "evidence", "page_coverage", "demand", "competition", "opportunity", "action",
            "confidence", "priority_groups"} <= set(rec)
    assert rec["service"] == "ISO 9001 consulting" and rec["location"] == "Bloomingdale, IL" and rec["page_coverage"]["url"] == "https://example.com/iso-9001/"
    assert r["confidence"] == "high" and rec["demand"].startswith("Measured: 80 impressions")
    assert [g["rank"] for g in rec["priority_groups"]][:4] == [1, 2, 3, 4]  # verified service, commercial, local service, weak position
    assert any(e.startswith("Search Console") for e in rec["evidence"]) and any(e.startswith("Business Profile") for e in rec["evidence"])


def test_unknown_demand_is_reported_as_unknown_not_zero():
    r = evidence.enrich(_report([_row("iso consulting", service_match="ISO consulting")]))["keywords"][0]
    assert r["recommendation"]["demand"].startswith("Not measured") and "unknown, not zero" in r["recommendation"]["demand"]
    assert r["confidence"] == "medium"


def test_priority_order_puts_verified_services_before_informational_topics():
    info = _row("what is iso", intent="informational", intent_class="informational", mapping={"decision": "create"}, score=90)
    svc = _row("iso consulting", service_match="ISO consulting", score=40)
    rep = evidence.enrich(_report([info, svc]))
    assert rep["recommended_order"] == ["iso consulting", "what is iso"]  # scores are not changed, only the evidence order
    assert [r["score"] for r in rep["keywords"]] == [90, 40]


def test_no_verified_profile_means_fit_is_not_confirmed():
    r = evidence.enrich(_report([_row("iso consulting")], verified=0))["keywords"][0]
    assert r["service_fit"]["status"] == "unverified_profile" and r["confidence"] == "low"


def test_enrich_does_not_modify_the_stored_report():
    rep = _report([_row("iso consulting", gsc={"impressions": 5, "clicks": 0, "position": 30.0})])
    before = copy.deepcopy(rep)
    out = evidence.enrich(rep)
    assert rep == before and "metrics" in out["keywords"][0] and "metrics" not in rep["keywords"][0]


def test_job_endpoint_serves_states_and_keeps_projects_isolated(client):
    h1, h2 = new_user(client, "fdi-a@example.com"), new_user(client, "fdi-b@example.com")
    site = client.post("/api/sites", headers=h1, json={"name": "FDI", "url": "https://fdi-a.test/"}).json()
    me = client.get("/api/auth/me", headers=h1).json()
    with session_scope() as db:
        job = Job(kind="keyword_research", status="completed", progress=1.0, owner_id=me["id"], site_id=site["id"],
                  result=_report([_row("iso consulting", service_match="ISO consulting")]))
        db.add(job)
        db.flush()
        jid = job.id
    got = client.get(f"/api/jobs/{jid}", headers=h1).json()["result"]
    assert got["keywords"][0]["metrics"]["impressions"]["status"] == E.NO_DATA and got["recommended_order"] == ["iso consulting"]
    assert client.get(f"/api/jobs/{jid}", headers=h2).status_code == 404  # another account never sees this project's research
    with session_scope() as db:
        assert "metrics" not in db.get(Job, jid).result["keywords"][0]  # stored history untouched


# ----------------------------------------------------------------------------- SearXNG retrieval, retry, cache, health (mocked HTTP)
@pytest.fixture
def searx(monkeypatch):
    state: dict = {"answers": [], "requests": []}

    def handler(request: httpx.Request) -> httpx.Response:
        state["requests"].append(request)
        a = state["answers"].pop(0) if len(state["answers"]) > 1 else state["answers"][0]
        return a(request) if callable(a) else a

    monkeypatch.setattr(analyzer, "make_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=5))

    async def no_pause(s):
        return None

    monkeypatch.setattr(analyzer, "_pause", no_pause)
    analyzer.clear_cache()
    analyzer._HEALTH.clear()
    yield state
    analyzer.clear_cache()
    analyzer._HEALTH.clear()


CFG = {"provider": "searxng", "searxng_url": "http://searx.test"}


def _answer(q, results, suggestions=()):
    return httpx.Response(200, json={"query": q, "results": results, "suggestions": list(suggestions)})


async def test_searxng_results_have_domain_type_timestamp_and_related_searches(searx):
    searx["answers"] = [_answer("iso consulting chicago", [
        {"url": "https://www.rival.com/iso?utm_source=x", "title": "ISO", "content": "ISO help", "engines": ["bing", "brave"], "category": "general"},
        {"url": "https://rival.com/iso", "title": "dup", "content": "", "engine": "duckduckgo"},
        {"url": "https://www.youtube.com/watch?v=1", "title": "Video", "content": "", "engine": "google"},
        {"url": "https://news.example.com/a", "title": "News", "content": "", "engine": "bing", "category": "news"},
    ], suggestions=["iso consulting cost", "iso 9001 consultant near me"])]
    out = await analyzer.search(CFG, "iso consulting chicago", "us", "en")
    req = searx["requests"][0]
    assert req.url.params["language"] == "en-US" and req.url.params["format"] == "json"
    assert [r["result_type"] for r in out["results"]] == ["web", "video", "news"] and out["duplicates_removed"] == 1
    assert out["results"][0]["domain"] == "rival.com" and out["results"][0]["retrieved_at"] == out["collected_at"]
    assert [r["position"] for r in out["results"]] == [1, 2, 3]
    assert out["related_searches"] == ["iso consulting cost", "iso 9001 consultant near me"]
    assert "not a verified Google ranking" in " ".join(out["notes"]) and "volume" not in out  # no search volume from search results
    assert analyzer.health("searxng")["status"] == "ok"


async def test_searxng_transient_failure_and_empty_answer_are_retried_once(searx):
    ok = _answer("iso", [{"url": "https://a.com/", "title": "A", "content": "", "engine": "bing"}])
    searx["answers"] = [httpx.Response(502), ok]
    out = await analyzer.search(CFG, "iso", use_cache=False)
    assert len(out["results"]) == 1 and out["attempts"] == 2
    searx["answers"] = [_answer("iso", []), ok]
    out = await analyzer.search(CFG, "iso", use_cache=False)
    assert len(out["results"]) == 1 and out["attempts"] == 2


async def test_searxng_persistent_failure_raises_and_health_reports_it(searx):
    searx["answers"] = [httpx.Response(503)]
    for _ in range(3):
        with pytest.raises(analyzer.SerpError, match="HTTP 503"):
            await analyzer.search(CFG, "iso", use_cache=False)
    h = analyzer.health("searxng")
    assert h["status"] == "failing" and h["consecutive_failures"] == 3 and "503" in h["last_error"]


async def test_searxng_empty_after_retry_is_not_treated_as_no_competition(searx):
    searx["answers"] = [_answer("rare query", [])]
    out = await analyzer.search(CFG, "rare query", use_cache=False)
    assert out["results"] == [] and "not evidence that nobody ranks" in " ".join(out["notes"])


async def test_searxng_answers_are_cached_per_query_and_market(searx):
    searx["answers"] = [_answer("iso", [{"url": "https://a.com/", "title": "A", "content": "", "engine": "bing"}])]
    first = await analyzer.search(CFG, "iso", "us", "en")
    second = await analyzer.search(CFG, "ISO ", "us", "en")
    assert first["cached"] is False and second["cached"] is True and len(searx["requests"]) == 1
    searx["answers"] = [_answer("iso", [{"url": "https://b.ca/", "title": "B", "content": "", "engine": "bing"}])]
    other_market = await analyzer.search(CFG, "iso", "ca", "en")
    assert other_market["cached"] is False and other_market["results"][0]["domain"] == "b.ca"


async def test_searxng_answer_for_another_query_is_discarded(searx):
    searx["answers"] = [_answer("something else", [{"url": "https://a.com/", "title": "A", "content": "", "engine": "bing"}])]
    with pytest.raises(analyzer.SerpError, match="different query"):
        await analyzer.search(CFG, "iso", use_cache=False)
    assert len(searx["requests"]) == 1  # not retried: a mixed-up answer is not transient


def test_result_type_classification():
    assert analyzer.result_type("https://www.reddit.com/r/x") == "forum"
    assert analyzer.result_type("https://facebook.com/acme") == "social"
    assert analyzer.result_type("https://acme.com/a.pdf") == "file"
    assert analyzer.result_type("https://acme.com/", "map") == "map"
    assert analyzer.result_type("https://acme.com/") == "web"


# ----------------------------------------------------------------------------- Search Console facts and isolation
def test_gsc_performance_sync_facts_anonymised_queries_and_isolation(client):
    h = new_user(client, "fdi-gsc@example.com")
    a = client.post("/api/sites", headers=h, json={"name": "A", "url": "https://gsc-a.test/"}).json()
    b = client.post("/api/sites", headers=h, json={"name": "B", "url": "https://gsc-b.test/"}).json()
    me = client.get("/api/auth/me", headers=h).json()
    day = date(2026, 12, 10)
    with session_scope() as db:
        db.get(Site, a["id"]).gsc_property = "sc-domain:gsc-a.test"
        db.get(Site, b["id"]).gsc_property = "https://gsc-b.test/"
        for d in (day, day - timedelta(days=1)):
            db.add(GscRow(site_id=a["id"], dataset="query_page", day=d, query="iso consulting", page="https://gsc-a.test/iso/", clicks=1, impressions=40, position=12.0))
            db.add(GscRow(site_id=a["id"], dataset="page", day=d, page="https://gsc-a.test/iso/", clicks=2, impressions=50, position=11.0))
            db.add(GscRow(site_id=b["id"], dataset="query_page", day=d, query="other", page="https://gsc-b.test/", clicks=9, impressions=900, position=3.0))
        db.add(Job(kind="gsc_sync", status="completed", progress=1.0, owner_id=me["id"], site_id=a["id"],
                   result={"start": "2026-09-12", "end": "2026-12-10", "rows": {"query_page": 2}}))
        db.add(Job(kind="gsc_sync", status="failed", progress=1.0, owner_id=me["id"], site_id=a["id"], error="Search Console API error 401"))
    pa = client.get(f"/api/sites/{a['id']}/gsc/performance", headers=h).json()
    assert pa["totals"]["impressions"] == 80 and pa["totals"]["clicks"] == 2  # only project A's rows
    assert pa["page_totals"] == {"clicks": 4, "impressions": 100, "ctr": 0.04}
    assert pa["anonymised_queries"]["impressions"] == 20 and pa["anonymised_queries"]["share"] == 0.2
    s = pa["sync"]
    assert s["property_kind"] == "domain" and s["last_attempt_status"] == "failed" and "401" in s["last_error"]
    assert s["last_success_at"] and s["last_success_period"] == {"start": "2026-09-12", "end": "2026-12-10"}
    assert s["stored_period"] == {"start": "2026-12-09", "end": "2026-12-10"}
    pb = client.get(f"/api/sites/{b['id']}/gsc/performance", headers=h).json()
    assert pb["totals"]["impressions"] == 1800 and pb["sync"]["property_kind"] == "url_prefix" and pb["sync"]["last_success_at"] is None
    assert pb["page_totals"] is None and pb["anonymised_queries"] is None  # no page dataset: not available, not zero
    other = new_user(client, "fdi-gsc-other@example.com")
    assert client.get(f"/api/sites/{a['id']}/gsc/performance", headers=other).status_code == 404


def test_gsc_ctr_is_none_without_impressions(client):  # client: the app (and its database) is initialised
    assert gsc.property_kind("sc-domain:x.com") == "domain" and gsc.property_kind("https://x.com/") == "url_prefix" and gsc.property_kind(None) is None
    with session_scope() as db:
        s = Site(name="zero", url="https://zero-imp.test/", domain="zero-imp.test", owner_id=1)
        db.add(s)
        db.flush()
        db.add(GscRow(site_id=s.id, dataset="query_page", day=date(2026, 12, 1), query="q", page="https://zero-imp.test/", clicks=0, impressions=0, position=None))
        db.flush()
        p = gsc.performance(db, s.id)
        assert p["totals"]["ctr"] is None and p["queries"][0]["ctr"] is None
        db.rollback()


async def test_searxng_blocked_engines_are_a_provider_failure_not_an_empty_result(searx):
    # Seen live on 2026-12-18: every engine refused (duckduckgo CAPTCHA, google cse suspended) and SearXNG answered 0 results
    searx["answers"] = [httpx.Response(200, json={"query": "iso", "results": [], "suggestions": [],
                                                  "unresponsive_engines": [["duckduckgo", "CAPTCHA"], ["google cse", "Suspended: too many requests"]]})]
    with pytest.raises(analyzer.SerpError, match=r"engines did not answer: duckduckgo \(CAPTCHA\), google cse \(Suspended: too many requests\)"):
        await analyzer.search(CFG, "iso", use_cache=False)
    assert len(searx["requests"]) == 1 and analyzer.health("searxng")["status"] == "degraded"


async def test_searxng_health_is_degraded_after_an_empty_answer(searx):
    searx["answers"] = [_answer("iso", [])]
    await analyzer.search(CFG, "iso", use_cache=False)
    assert analyzer.health("searxng")["status"] == "degraded"
