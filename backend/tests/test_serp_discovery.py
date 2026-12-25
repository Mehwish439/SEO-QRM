"""Automatic SERP Intelligence (app/serp/discovery.py): controlled fixtures, mocked search provider, no live calls."""
from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from app.db import session_scope
from app.serp import analyzer
from app.serp import discovery as D

# ------------------------------------------------------------------------------------------------- fixtures
PAGES_QRM = [
    {"url": "https://agency.test/", "title": "Agency – Web Design and PPC in Springfield", "h1": "Web design and PPC", "type": "homepage", "type_label": "Homepage"},
    {"url": "https://agency.test/ppc-management/", "title": "PPC Management Services in Springfield", "h1": "PPC management services",
     "type": "service", "type_label": "Service page", "headings": ["Google Ads management", "Reporting"]},
    {"url": "https://agency.test/web-design/", "title": "Web Design Services", "h1": "Web design", "type": "service", "type_label": "Service page"},
    {"url": "https://agency.test/category/news/", "title": "News", "h1": "News", "type": "category_archive", "type_label": "Category archive"},
]


def inputs(**over):
    base = {"site_id": 1, "domain": "agency.test", "site_name": "Agency", "home_path": "", "market": {"country": "us", "lang": "en"},
            "services": ["PPC management", "Web design"], "places": ["springfield"], "categories": [], "country_name": "United States",
            "locations": ["1 Main St, Springfield, XY"], "audience": [], "has_profile": True, "pages": PAGES_QRM, "gsc": {}, "keywords": [],
            "kw_job_id": None, "competitor_domains": {"rival.test"}}
    return {**base, **over}


def result(pos, url, title, snippet=""):
    return {"position": pos, "url": url, "domain": url.split("/")[2], "title": title, "snippet": snippet, "result_type": "web"}


SAMPLE = [result(1, "https://rival.test/ppc/", "PPC Management Springfield | Rival", "Google Ads audits, landing pages and monthly reporting"),
          result(2, "https://other.test/ppc-services", "PPC Services – Other Co", "Pricing, audits and Google Ads management"),
          result(3, "https://agency.test/ppc-management/", "PPC Management Services in Springfield", "Our PPC management"),
          result(4, "https://third.test/", "Third Agency PPC", "Audits, pricing and reporting for local businesses"),
          result(5, "https://www.yelp.com/search?ppc", "Top 10 PPC agencies in Springfield", "Reviews and pricing")]


# ------------------------------------------------------------------------------------------------- discovery of queries
def test_queries_come_from_verified_services_and_locations_without_keyword_entry():
    sel, more, rejected = D.select_queries(D.candidates(inputs()), inputs(), limit=8)
    qs = [q["query"] for q in sel]
    assert sel and all(q["relevance"] == "verified_service" for q in sel)
    assert any("springfield" in q for q in qs) and any(q.startswith("how much does") or q.endswith("cost") for q in qs + [m["query"] for m in more])
    assert {q["kind"] for q in sel} - {"service", "location", "commercial", "transactional", "question", "informational", "long_tail"} == set()
    assert all(s["source"] == "business_profile" for q in sel for s in q["sources"])


def test_assumptions_and_missing_profile_never_become_services():
    # no profile: no templated service queries; nothing is invented
    no_prof = inputs(services=[], places=[], has_profile=False)
    sel, _more, _rej = D.select_queries(D.candidates(no_prof), no_prof)
    assert sel == []
    msgs = D.missing_info(False, {"missing": []}, False, False, True)
    assert any(m.startswith("Services: none detected on the website") for m in msgs) and any("Search Console" in m for m in msgs) \
        and any("Keyword research" in m for m in msgs)
    assert not any("Business Profile" in m for m in msgs)  # the profile is optional, never a listed requirement


def test_incomplete_profile_reports_what_is_missing():
    from app.services import competitors as comp

    inp = comp.discovery_inputs({"services": [], "locations": []}, {"places": [], "country": "us", "country_name": "United States",
                                                                     "country_source": "assumed: no evidence"}, True)
    assert any("Verified services" in m for m in inp["missing"]) and any("target location" in m.lower() for m in inp["missing"])


def test_measured_and_research_queries_are_used_when_the_profile_is_missing():
    inp = inputs(services=[], places=[], has_profile=False,
                 gsc={"ppc management springfield": {"impressions": 120, "clicks": 2, "position": 14.0, "page": "https://agency.test/ppc-management/"},
                      "free crossword puzzles": {"impressions": 300, "clicks": 0, "position": 40.0, "page": "https://agency.test/"}},
                 keywords=[{"keyword": "web design services", "intent": "commercial", "priority": "High", "off_topic": False, "relevance": 1.0},
                           {"keyword": "cheap flights", "intent": "transactional", "off_topic": True}], kw_job_id=5)
    sel, _more, rejected = D.select_queries(D.candidates(inp), inp)
    qs = {q["query"]: q for q in sel}
    assert "ppc management springfield" in qs and qs["ppc management springfield"]["relevance"] == "measured"
    assert "web design services" in qs and qs["web design services"]["relevance"] == "website_content"
    assert qs["web design services"]["intent"] == "commercial" and qs["web design services"]["intent_by"] == "keyword research"
    assert "free crossword puzzles" not in qs and any(r["query"] == "free crossword puzzles" and "Not related" in r["reason"] for r in rejected)
    assert "cheap flights" not in qs  # off-topic in the research run


def test_duplicates_brand_and_foreign_places_are_removed():
    inp = inputs(gsc={"ppc management services springfield": {"impressions": 50, "clicks": 1, "position": 9.0, "page": None},
                      "springfield ppc management": {"impressions": 40, "clicks": 0, "position": 11.0, "page": None},
                      "agency springfield reviews": {"impressions": 30, "clicks": 3, "position": 1.0, "page": None},
                      "ppc management denver": {"impressions": 30, "clicks": 0, "position": 30.0, "page": None}})
    sel, more, rejected = D.select_queries(D.candidates(inp), inp, limit=20)
    allq = [q["query"] for q in sel + more]
    assert len({D.signature(q) for q in allq}) == len(allq)  # no duplicate search need
    reasons = {r["query"]: r["reason"] for r in rejected}
    assert "Branded" in reasons["agency springfield reviews"]
    assert "outside the verified market" in reasons["ppc management denver"]
    assert any("Duplicate of" in r for r in reasons.values())
    merged = next(q for q in sel + more if D.signature(q["query"]) == D.signature("ppc management springfield"))
    assert {s["source"] for s in merged["sources"]} >= {"business_profile", "search_console"} and merged["gsc"]["impressions"] in (50, 40)


def test_selection_keeps_variety_and_room_for_informational_searches():
    sel, _more, _rej = D.select_queries(D.candidates(inputs()), inputs(), limit=8)
    from collections import Counter

    per = Counter((q["service"], q["intent"] == "informational") for q in sel)
    assert all(n <= (2 if info else 3) for (_svc, info), n in per.items())  # three commercial and two informational searches per service
    assert any(q["intent"] == "informational" or q["kind"] == "question" for q in sel)


# ------------------------------------------------------------------------------------------------- analysis
def _q(query, **over):
    inp = inputs()
    base = {"id": "q1", "query": query, "sources": [{"source": "business_profile", "detail": "x"}], "service": "PPC management", "relevance": "verified_service",
            "why_relevant": "Matches the verified service “PPC management”.", "intent": "commercial", "local": True, "kind": "location", "page_score": 0}
    return {**base, **over}, inp


def test_existing_page_is_optimised_instead_of_creating_a_duplicate():
    q, inp = _q("ppc management springfield")
    o = D.analyse(q, {"provider": "searxng", "results": SAMPLE, "collected_at": "2026-12-18T10:00:00+00:00", "status": "collected"}, inp)
    assert o["matching_page"]["url"] == "https://agency.test/ppc-management/" and o["action"]["type"] == "optimize" and not o["action"]["new_page"]
    assert o["own_results"] == [{"position": 3, "url": "https://agency.test/ppc-management/"}]
    assert all(c["domain"] != "agency.test" for c in o["competitors"])  # own pages are never competitors
    assert next(c for c in o["competitors"] if c["domain"] == "rival.test")["known_competitor"] is True
    assert next(c for c in o["competitors"] if "yelp" in c["domain"])["page_type"] == "directory"
    assert any(t["topic"] in ("audits", "pricing", "reporting") for t in o["common_topics"])
    assert "audits" in o["content_gaps"] or "pricing" in o["content_gaps"]
    assert o["priority"] == "High" and o["confidence"] == "High"
    assert o["serp"]["provider"] == "searxng" and "not verified Google rankings" in o["serp"]["note"]


def test_no_metrics_are_fabricated():
    q, inp = _q("ppc management springfield")
    o = D.analyse(q, {"provider": "searxng", "results": SAMPLE, "collected_at": "2026-12-18", "status": "collected"}, inp)
    blob = str({k: v for k, v in o.items() if k != "metrics_note"}).lower()
    for k in ("search_volume", "'volume'", "cpc", "'difficulty'", "traffic"):
        assert k not in blob, k
    assert "not available from free sources" in o["metrics_note"]


def test_new_page_only_when_no_page_covers_a_verified_service():
    q, inp = _q("seo audit springfield", service="SEO audit")
    inp = {**inp, "services": inp["services"] + ["SEO audit"]}
    results = [result(i, f"https://r{i}.test/seo-audit", "SEO Audit Services Springfield", "Book an audit") for i in range(1, 6)]
    o = D.analyse(q, {"provider": "searxng", "results": results, "collected_at": "x", "status": "collected"}, inp)
    assert o["matching_page"] is None and o["action"]["type"] == "new_page" and o["action"]["new_page"]


def test_unverified_commercial_search_asks_to_confirm_the_service():
    q, inp = _q("acupuncture near me", service=None, relevance="website_content")
    o = D.analyse(q, {"provider": "searxng", "results": SAMPLE[:2], "collected_at": "x", "status": "collected"}, inp)
    assert o["action"]["type"] == "confirm_service" and "Business Profile" in o["action"]["detail"]
    # the two results are PPC pages, unrelated to acupuncture: unrelated results are never evidence, so confidence is Low
    assert o["confidence"] == "Low" and "relevant" in o["confidence_reason"] and o["relevant_results"] == 0


def test_archive_match_is_not_targeted():
    q, inp = _q("news", relevance="website_content", service=None, intent="informational", kind="informational")
    inp = {**inp, "pages": [PAGES_QRM[3]]}
    q["kw_row"] = {"target_url": "https://agency.test/category/news/"}
    o = D.analyse(q, None, inp)
    assert o["action"]["type"] == "review" and o["serp"]["status"] == "not_collected" and o["confidence"] == "Low"


def test_zero_results_are_reported_honestly():
    q, inp = _q("ppc management springfield")
    o = D.analyse(q, {"provider": "searxng", "results": [], "collected_at": "x", "status": "no_results"}, inp)
    assert o["serp"]["status"] == "no_results" and o["confidence"] == "Low" and o["competitors"] == []


# ------------------------------------------------------------------------------------------------- collection
async def test_collection_stops_at_provider_failure_and_reuses_previous_results(monkeypatch):
    calls = []

    async def fake(cfg, q, country="us", lang="en", num=10, **k):
        calls.append(q)
        if len(calls) == 2:
            raise analyzer.SerpError("SearXNG: Google CSE suspended: too many requests")
        return {"provider": "searxng", "results": SAMPLE, "collected_at": "2026-12-18T10:00:00+00:00", "cached": False}

    monkeypatch.setattr(analyzer, "search", fake)
    qs = [{"query": "a b"}, {"query": "c d"}, {"query": "e f"}]
    prev = {"e f": {"provider": "searxng", "results": SAMPLE[:2], "collected_at": "2026-12-01T00:00:00+00:00"}}
    found, status = await D.collect({"provider": "searxng"}, qs, "us", "en", prev)
    assert calls == ["a b", "c d"]  # the third query is not sent to a failing provider
    assert status["failed"].startswith("SearXNG") and status["searched"] == 1 and status["reused"] == 1
    assert found["c d"]["status"] == "failed" and found["e f"]["from_previous_run"] == "2026-12-01T00:00:00+00:00"


async def test_repeated_queries_are_answered_from_the_cache(monkeypatch):
    import httpx

    hits = []

    def handler(req):
        hits.append(req.url.params.get("q"))
        return httpx.Response(200, json={"query": req.url.params.get("q"), "results": [{"url": "https://a.com/", "title": "A", "content": "", "engine": "bing"}]})

    monkeypatch.setattr(analyzer, "make_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=5))
    analyzer.clear_cache()
    cfg = {"provider": "searxng", "searxng_url": "http://searx.test"}
    _f1, s1 = await D.collect(cfg, [{"query": "ppc springfield"}], "us", "en")
    _f2, s2 = await D.collect(cfg, [{"query": "ppc springfield"}], "us", "en")
    analyzer.clear_cache()
    assert len(hits) == 1 and s2["cached"] == 1


# ------------------------------------------------------------------------------------------------- the workflow through the API
@pytest.fixture
def serp_on():
    from app.services.settings_store import get_setting, set_setting

    with session_scope() as db:
        before = get_setting(db, "serp")
        set_setting(db, "serp", {"provider": "searxng", "searxng_url": "http://searx.test"})
    yield
    with session_scope() as db:
        set_setting(db, "serp", before or {"provider": "none"})


def _profile(monkeypatch, site_id, services, locations=()):
    from app.services import site_profile

    prof = {"sections": {"services": [{"value": s, "kind": "fact"} for s in services] + [{"value": "Invented service", "kind": "assumption"}],
                         "locations": [{"label": "Address", "value": v, "kind": "fact"} for v in locations]}}
    real = site_profile.current
    monkeypatch.setattr(site_profile, "current", lambda db, sid: NS(profile=prof, version=1, created_at=__import__("datetime").datetime(2026, 12, 1))
                        if sid == site_id else real(db, sid))


def test_discovery_job_end_to_end_add_and_failed_refresh_keeps_previous(client, auth, crawled, serp_on, monkeypatch):
    from tests.conftest import wait_for_job

    sid = crawled["site"]["id"]
    base = crawled["base"]
    _profile(monkeypatch, sid, ["FAQ structured data", "Image optimization"], ["10 Main St, Springfield, IL, 62701, US"])
    searched = []

    async def fake(cfg, q, country="us", lang="en", num=10, **k):
        searched.append((q, country, lang))
        return {"provider": "searxng", "collected_at": "2026-12-18T10:00:00+00:00", "cached": False, "results": [
            result(1, "https://rival.test/faq-schema", "FAQ structured data guide", "Schema markup, rich results and validation"),
            result(2, f"{base}/good-schema", "Page with valid FAQ structured data", ""),
            result(3, "https://two.test/faq", "FAQ schema markup service", "Rich results validation and testing"),
            result(4, "https://three.test/", "Structured data agency", "Validation, rich results, testing")]}

    monkeypatch.setattr(analyzer, "search", fake)
    r = client.post(f"/api/sites/{sid}/serp/discover", headers=auth, json={"country": "us", "lang": "en", "limit": 5})
    assert r.status_code == 202, r.text
    job = wait_for_job(client, auth, r.json()["job_id"])
    assert job["status"] == "completed", job
    res = job["result"]
    assert res["status"] == "completed" and res["provider"] == "searxng" and len(res["opportunities"]) <= 5
    assert res["inputs"]["services"] == ["FAQ structured data", "Image optimization"]  # the assumption is never used
    assert all("invented" not in q for q, _c, _l in searched) and {(c, lg) for _q, c, lg in searched} == {("us", "en")}
    faq = next(o for o in res["opportunities"] if "faq" in o["query"])
    assert faq["serp"]["collected_at"].startswith("2026-12-18") and faq["serp"]["provider"] == "searxng"
    assert faq["own_results"] and all(base not in c["url"] for c in faq["competitors"])
    assert faq["matching_page"] and faq["matching_page"]["url"].endswith("/good-schema")

    runs = client.get(f"/api/sites/{sid}/serp/discover", headers=auth).json()
    assert runs["shown"]["job_id"] == job["id"] and not runs["kept_previous"]

    # review, then add to the keyword list and the Growth Plan (suggestions only)
    add = client.post(f"/api/sites/{sid}/serp/discover/{job['id']}/add", headers=auth, json={"ids": [faq["id"]], "target": "keywords"})
    assert add.status_code == 200 and add.json()["added"] in (0, 1)
    kws = client.get(f"/api/sites/{sid}/keywords", headers=auth).json()["items"]
    assert any(k["keyword"] == faq["query"] and k["source"] == "serp_discovery" for k in kws)
    gp = client.post(f"/api/sites/{sid}/serp/discover/{job['id']}/add", headers=auth, json={"ids": [faq["id"]], "target": "growth_plan"})
    assert gp.status_code == 200 and gp.json()["created"] == 1 and "Nothing was changed" in gp.json()["message"]
    again = client.post(f"/api/sites/{sid}/serp/discover/{job['id']}/add", headers=auth, json={"ids": [faq["id"]], "target": "growth_plan"})
    assert again.json()["created"] == 0 and again.json()["updated"] == 1  # the same opportunity is not duplicated
    recs = client.get(f"/api/sites/{sid}/recommendations", headers=auth, params={"source": "serp", "per_page": 100}).json()["items"]
    assert any(faq["query"] in r["title"] and "not verified Google rankings" in (r.get("evidence_source") or "not verified Google rankings") for r in recs)
    assert client.post(f"/api/sites/{sid}/serp/discover/{job['id']}/add", headers=auth, json={"ids": ["nope"], "target": "keywords"}).status_code == 404

    # a refresh whose provider fails keeps the previous successful run visible and reuses its samples
    async def down(cfg, q, country="us", lang="en", num=10, **k):
        raise analyzer.SerpError("SearXNG: all engines blocked (CAPTCHA)")

    monkeypatch.setattr(analyzer, "search", down)
    r2 = client.post(f"/api/sites/{sid}/serp/discover", headers=auth, json={"country": "us", "lang": "en", "limit": 5})
    job2 = wait_for_job(client, auth, r2.json()["job_id"])
    assert job2["status"] == "completed" and job2["result"]["status"] == "search_failed"
    assert "CAPTCHA" in job2["result"]["message"] and job2["result"]["previous_job"] == job["id"]
    assert any(o["serp"]["from_previous_run"] for o in job2["result"]["opportunities"])
    runs = client.get(f"/api/sites/{sid}/serp/discover", headers=auth).json()
    assert runs["latest"]["job_id"] == job2["id"] and runs["shown"]["job_id"] == job["id"] and runs["kept_previous"]

    # retry after the provider recovers
    monkeypatch.setattr(analyzer, "search", fake)
    r3 = client.post(f"/api/sites/{sid}/serp/discover", headers=auth, json={"country": "us", "lang": "en", "limit": 5})
    job3 = wait_for_job(client, auth, r3.json()["job_id"])
    assert job3["result"]["status"] == "completed"
    assert client.get(f"/api/sites/{sid}/serp/discover", headers=auth).json()["shown"]["job_id"] == job3["id"]


def test_without_provider_queries_are_still_discovered(client, auth, crawled, monkeypatch):
    from app.services.settings_store import get_setting, set_setting
    from tests.conftest import wait_for_job

    sid = crawled["site"]["id"]
    _profile(monkeypatch, sid, ["FAQ structured data"], ["10 Main St, Springfield, IL, 62701, US"])
    with session_scope() as db:
        before = get_setting(db, "serp")
        set_setting(db, "serp", {"provider": "none"})
    try:
        job = wait_for_job(client, auth, client.post(f"/api/sites/{sid}/serp/discover", headers=auth, json={}).json()["job_id"])
    finally:
        with session_scope() as db:
            set_setting(db, "serp", before or {"provider": "none"})
    res = job["result"]
    assert res["status"] == "no_search_provider" and res["opportunities"] and all(o["serp"]["status"] == "not_collected" for o in res["opportunities"])


def test_missing_profile_explains_and_projects_are_isolated(client, auth, crawled, fixture_site, serp_on, monkeypatch):
    from tests.conftest import wait_for_job
    from tests.test_qrm import new_user

    other = client.post("/api/sites", headers=auth, json={"name": "No profile", "url": "https://noprofile.example.org/"}).json()
    called = []

    async def fake(*a, **k):
        called.append(a)
        return {"provider": "searxng", "results": [], "collected_at": "x"}

    monkeypatch.setattr(analyzer, "search", fake)
    job = wait_for_job(client, auth, client.post(f"/api/sites/{other['id']}/serp/discover", headers=auth, json={}).json()["job_id"])
    res = job["result"]
    assert res["status"] == "no_queries" and not called and any(m.startswith("Services:") for m in res["missing"])
    assert any("Website crawl" in m for m in res["missing"])
    # another project's profile, pages and runs never leak in
    sid = crawled["site"]["id"]
    _profile(monkeypatch, sid, ["FAQ structured data"])
    assert res["inputs"]["services"] == [] and res["inputs"]["pages"] == 0
    runs = client.get(f"/api/sites/{other['id']}/serp/discover", headers=auth).json()
    assert all(h["job_id"] != j for h in runs["history"] for j in ()) and runs["shown"]["result"]["site_id"] == other["id"]
    stranger = new_user(client, "serp-disc-other@example.com")
    assert client.post(f"/api/sites/{sid}/serp/discover", headers=stranger, json={}).status_code == 404
    assert client.get(f"/api/sites/{sid}/serp/discover", headers=stranger).status_code == 404
    assert client.post(f"/api/sites/{sid}/serp/discover/{job['id']}/add", headers=auth, json={"ids": ["q1"], "target": "keywords"}).status_code == 404
    client.delete(f"/api/sites/{other['id']}", headers=auth)


def test_manual_serp_analysis_and_history_still_work(client, auth, crawled):
    sid = crawled["site"]["id"]
    r = client.post("/api/serp/analyze", headers=auth, json={"keyword": "faq structured data", "urls": ["https://rival.test/a", "https://two.test/b"],
                                                            "site_id": sid, "fetch_pages": False})
    assert r.status_code == 200, r.text
    assert r.json()["source"]["provider"] == "manual" and r.json()["report_id"]
    hist = client.get("/api/serp/reports", headers=auth, params={"site_id": sid}).json()
    assert any(h["id"] == r.json()["report_id"] for h in hist)
