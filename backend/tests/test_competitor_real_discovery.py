"""Production competitor discovery: website-detected services + the saved target market + a real search provider + verification of
each candidate on its own website. No Business Profile is required. No network: the provider is an httpx MockTransport and
competitor websites are served by a fake fetcher (the live SearXNG suite is tests/integration/test_searxng_live.py)."""
from __future__ import annotations

import asyncio
import base64

import httpx
import pytest

from app.api import keyword_agent as ka
from app.serp import analyzer
from app.services import competitors as comp
from app.services import service_detect, service_review
from tests.test_competitor_discovery import CONTACT, _fetcher, _page

CFG = {"provider": "searxng", "searxng_url": "http://searx.test"}


@pytest.fixture(autouse=True)
def _fresh_provider_state():
    analyzer.clear_cache()
    analyzer._HEALTH.clear()  # noqa: SLF001 - health is per process; each test starts clean
    yield
    analyzer.clear_cache()
    analyzer._HEALTH.clear()  # noqa: SLF001


def _mock(monkeypatch, handler):
    calls = []

    def wrapped(req):
        calls.append(req)
        return handler(req)
    monkeypatch.setattr(analyzer, "make_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(wrapped), timeout=5))

    async def no_wait(_s):
        return None
    monkeypatch.setattr(analyzer, "_pause", no_wait)
    return calls


def _answer(req, results, **extra):
    return httpx.Response(200, json={"query": req.url.params["q"], "results": results, **extra})


# a saved market exactly as market.save() stores it: country us, language en, Illinois, Chicago, city coverage, no address
CHICAGO = {"country": "us", "lang": "en", "region": "IL", "cities": ["Chicago"], "coverage": "city"}


def _mkt(saved=None, country="us", source=None):
    saved = saved if saved is not None else CHICAGO
    from app.services import market as market_service

    places = market_service.target_places(saved.get("country"), saved.get("region"), saved.get("cities"), saved.get("coverage"), saved.get("areas")) if saved else []
    return {"country": country, "lang": "en", "country_name": "United States", "places": [p.lower() for p in places], "saved": saved,
            "country_source": source or ("the project's saved market" if saved else "assumed: no evidence and no saved market"),
            "region": saved.get("region") if saved else None}


DETECTED = [{"name": "SEO", "confidence": 0.85, "status": "detected"}, {"name": "PPC Management", "confidence": 0.7, "status": "detected"},
            {"name": "Logo Design", "confidence": 0.45, "status": "detected"}]
NO_PROFILE = {"services": [], "detected_services": [], "locations": []}

SITES = {
    # direct: Chicago address, names SEO and PPC in headings, contact links
    "https://loopseo.com/": _page("Loop SEO | SEO & PPC Management Chicago", "Loop SEO, 100 W Madison St, Chicago, IL 60602. Call (312) 555-0100.",
                                  CONTACT, headings=["SEO", "PPC Management", "SEO audits"]),
    # indirect: serves Illinois (no Chicago mention), offers the services
    "https://prairiemarketing.com/": _page("Prairie Marketing | SEO and PPC Management in Illinois", "We help Illinois businesses grow. Springfield, IL 62701.",
                                           CONTACT, headings=["SEO", "PPC Management", "Serving all of Illinois"]),
    # offers the services, but its website says nothing about where: potential competitor, not verified
    "https://nowhereseo.com/": _page("Nowhere SEO | SEO and PPC Management", "Results-driven SEO and PPC management.", CONTACT,
                                     headings=["SEO", "PPC Management", "Pricing"]),
    # ranks for the query, Chicago in the snippet, but the website shows no SEO / PPC at all
    "https://chicagobakery.com/": _page("Chicago Bakery", "Fresh bread daily. 5 Elm St, Chicago, IL 60601.", CONTACT, headings=["Bread", "Cakes"]),
    "https://www.yelp.com/search?seo": _page("Top 10 SEO Agencies in Chicago", links=[]),
}


def _serp_for(urls):
    async def search(cfg, q, country="us", lang="en", num=10):
        return {"results": [{"position": i + 1, "url": u, "title": f"{q} - result", "snippet": "SEO agency in Chicago"} for i, u in enumerate(urls)],
                "raw_count": len(urls), "engines_answered": ["bing"], "engines_failed": [], "partial": False, "http_status": 200, "execution_ms": 5}
    return search


def _run(monkeypatch, lists=NO_PROFILE, mkt=None, detected=DETECTED, has_profile=False, urls=None, search=None, provider="searxng"):
    real = comp.discover
    monkeypatch.setattr(analyzer, "search", search or _serp_for(urls or ["https://loopseo.com/seo", "https://prairiemarketing.com/",
                                                                         "https://nowhereseo.com/", "https://chicagobakery.com/",
                                                                         "https://www.yelp.com/search?seo"]))
    monkeypatch.setattr(comp, "discover", lambda *a, **k: real(*a, fetch=_fetcher(SITES), **k))
    warnings: list[str] = []
    out = asyncio.run(ka.discover_competitors(lists, mkt or _mkt(), has_profile, "ours.test", {"provider": provider}, set(), None, warnings,
                                              detected, project=7))
    return out, warnings


# 1 ------------------------------------------------------------------------------------------------ works without a Business Profile
def test_01_discovery_runs_without_a_business_profile(monkeypatch):
    (disc, searched, block), warnings = _run(monkeypatch)
    assert block["status"] == "ran" and block["paths"]["provisional"]["status"] == "ran"
    assert block["paths"]["verified"]["status"] == "skipped" and "optional" in block["paths"]["verified"]["note"]
    assert disc["competitors"] and not any("Business Profile" in w for w in warnings)
    assert block["target_market"]["saved"] and block["target_market"]["region"] == "IL" and block["target_market"]["cities"] == ["chicago"]


# 2-4 --------------------------------------------------------------------------------------------- service detection from the website
def _site_pages():
    home = {"url": "https://agency.test/", "title": "Agency", "h1": "", "depth": 0, "words": 600, "jsonld": [],
            "headings": [{"level": 2, "text": "Our Services"}, {"level": 3, "text": "SEO"}, {"level": 3, "text": "Pay Per Click Management"},
                         {"level": 3, "text": "Read more"}, {"level": 3, "text": "Web Design"}, {"level": 2, "text": "From the blog"},
                         {"level": 3, "text": "10 SEO tips for 2026"}]}
    seo = {"url": "https://agency.test/search-engine-optimization/", "title": "Search Engine Optimization | Agency", "h1": "Search Engine Optimization",
           "depth": 1, "words": 700, "jsonld": [], "headings": [], "text": "Search engine optimization for local businesses."}
    ppc = {"url": "https://agency.test/ppc/", "title": "PPC Management | Agency", "h1": "PPC Management", "depth": 1, "words": 700, "jsonld": [], "headings": []}
    blog = {"url": "https://agency.test/blog/email-marketing-trends/", "title": "Email Marketing Trends", "h1": "Email Marketing Trends", "depth": 2,
            "words": 900, "jsonld": [{"@type": "BlogPosting"}], "headings": []}
    return [home, seo, ppc, blog]


def test_02_services_are_detected_with_wording_source_evidence_confidence_and_method():
    out = service_detect.detect_services(_site_pages(), [], home_path="/", site_name="Agency", domain="agency.test")
    by = {s["normalized"]: s for s in out}
    assert "seo" in by and by["seo"]["confidence"] >= 0.6 and by["seo"]["source_url"].startswith("https://agency.test/")
    assert by["seo"]["original"] and by["seo"]["method"].startswith("rule-based detection") and by["seo"]["evidence"]


def test_03_generic_words_and_blog_topics_are_not_services():
    names = {s["name"].lower() for s in service_detect.detect_services(_site_pages(), [], home_path="/", site_name="Agency", domain="agency.test")}
    assert not names & {"read more", "our services", "from the blog", "10 seo tips for 2026"}
    assert "email marketing trends" not in names  # a blog post is a topic, not a service


def test_04_synonyms_and_duplicates_are_merged():
    out = service_detect.detect_services(_site_pages(), [], home_path="/", site_name="Agency", domain="agency.test")
    seo = [s for s in out if s["normalized"] in ("seo", "search engine optimization")]
    assert len(seo) == 1 and set(seo[0]["variants"]) >= {"SEO", "Search Engine Optimization"}
    ppc = [s for s in out if "ppc" in s["normalized"] or "pay per click" in s["normalized"]]
    assert len(ppc) == 1  # "Pay Per Click Management" == "PPC Management"
    assert service_detect.bare_acronym("SEO Audits") == "seo" and not service_detect._single(service_detect.key("SEO Audits"))  # noqa: SLF001


def test_04b_the_users_review_removes_renames_and_adds_services():
    det = [{"name": "SEO", "normalized": "seo", "confidence": 0.85}, {"name": "Logo Design", "normalized": "logo design", "confidence": 0.7}]
    rv = {"removed": ["logo design"], "renamed": {"seo": "Local SEO"}, "added": ["Content Marketing"], "confirmed": True}
    out = service_review.apply(det, rv)
    assert [(s["name"], s["status"]) for s in out] == [("Local SEO", "edited"), ("Content Marketing", "added")]
    assert out[0]["original"] == "SEO" and all(s["confirmed"] for s in out)
    inp = comp.provisional_inputs(out, ka.competitor_market(_mkt()))
    assert inp["services"] == ["Local SEO", "Content Marketing"] and inp["provisional"] is False  # confirmed: results are not provisional


# 5-8 --------------------------------------------------------------------------------------------------------------- queries
def test_05_chicago_queries_come_from_the_services_and_the_saved_market():
    inp = comp.provisional_inputs(DETECTED, ka.competitor_market(_mkt()))
    assert inp["ready"] and inp["services"] == ["SEO", "PPC Management"]  # the 45% service is left out
    qs = comp.build_queries(inp)
    texts = [q["query"] for q in qs]
    assert "seo chicago" in texts and "ppc management chicago" in texts and "seo chicago il" in texts
    # no business model known here: no fixed "company" (or any other business-type word) is added to the searches
    assert not any("company" in t for t in texts) and {q["modifier"] for q in qs} == {None}
    # the business's own word for itself is added only when the website shows it ("... Marketing Agency" in the homepage title)
    agency = {"model": "service", "label": "Service business", "confidence": 0.8, "source": "website", "reason": "service signals",
              "provider_noun": {"noun": "agency", "source": "the homepage title", "url": "https://ours.test/"}}
    texts2 = [q["query"] for q in comp.build_queries(comp.provisional_inputs(DETECTED, ka.competitor_market(_mkt()), model=agency))]
    assert "ppc management agency chicago" in texts2 and "seo agency chicago" in texts2 and not any("company" in t for t in texts2)
    assert all(q["service"] in ("SEO", "PPC Management") and q["original"] and q["query"] == q["original"].lower() for q in qs)
    assert len(texts) == len(set(texts)) and next(q for q in qs if q["query"] == "seo chicago il")["original"] == "SEO Chicago IL"


def test_06_regional_and_national_coverage():
    region = comp.provisional_inputs(DETECTED, ka.competitor_market(_mkt({"country": "us", "lang": "en", "region": "IL", "coverage": "state"})))
    assert [q["query"] for q in comp.build_queries(region)][:2] == ["seo illinois", "ppc management illinois"]
    nat = comp.provisional_inputs(DETECTED, ka.competitor_market(_mkt({"country": "us", "lang": "en", "coverage": "country"})))
    assert [q["query"] for q in comp.build_queries(nat)] == ["seo united states", "ppc management united states"]  # nothing assumed


def test_07_missing_market_is_a_clear_requirement_and_no_location_is_substituted(monkeypatch):
    m = _mkt(saved={}, source="the pages' language attribute (<html lang=\"en-us\">)")
    inp = comp.provisional_inputs(DETECTED, ka.competitor_market(m))
    assert not inp["ready"] and inp["country"] is None and inp["places"] == [] and inp["cities"] == []
    assert any(x.startswith("Saved target market") for x in inp["missing"]) and not any("Business Profile" in x for x in inp["missing"])
    (_d, searched, block), _w = _run(monkeypatch, mkt=m)
    assert block["status"] == "needs_input" and searched == {} and block["queries"] == []


def test_08_no_near_me_queries():
    inp = comp.provisional_inputs(DETECTED + [{"name": "Plumbing near me", "confidence": 0.9}], ka.competitor_market(_mkt()))
    assert not any(comp.NEAR_ME.search(q["query"]) for q in comp.build_queries(inp))


# 9-12 ------------------------------------------------------------------------------------------------------- provider failures
async def test_09_http_5xx_is_retried_once_then_counted(monkeypatch):
    calls = _mock(monkeypatch, lambda req: httpx.Response(503))
    with pytest.raises(analyzer.SerpError) as e:
        await analyzer.search(CFG, "seo chicago")
    assert e.value.kind == "http" and e.value.status == 503 and len(calls) == 2
    h = analyzer.health("searxng")
    assert h["requests"] == 2 and h["http_errors"] == 2 and h["successes"] == 0 and h["last_failure"]


async def test_10_rate_limit_respects_retry_after_and_is_not_asked_again(monkeypatch):
    calls = _mock(monkeypatch, lambda req: httpx.Response(429, headers={"Retry-After": "45"}))
    with pytest.raises(analyzer.SerpError) as e:
        await analyzer.search(CFG, "seo chicago")
    assert e.value.kind == "rate_limited" and e.value.retry_after == 45
    with pytest.raises(analyzer.SerpError) as again:
        await analyzer.search(CFG, "ppc management chicago")
    assert again.value.kind == "cooling_down" and len(calls) == 1
    h = analyzer.health("searxng")
    assert h["rate_limits"] == 1 and h["status"] == "cooling_down" and h["pause_until"] and 0 < h["paused_for_seconds"] <= 45


async def test_11_suspension_and_invalid_key_pause_the_provider(monkeypatch):
    _mock(monkeypatch, lambda req: httpx.Response(403, json={"error": "suspended"}))
    cfg = {"provider": "brave", "brave_key": "k"}
    with pytest.raises(analyzer.SerpError) as e:
        await analyzer.search(cfg, "seo chicago")
    assert e.value.kind == "suspended" and analyzer.health("brave")["suspensions"] == 1
    analyzer.clear_cache()
    _mock(monkeypatch, lambda req: httpx.Response(401, json={"error": "bad key"}))
    cfg2 = {"provider": "google_cse", "google_cse_key": "k", "google_cse_cx": "cx"}
    with pytest.raises(analyzer.SerpError) as auth:
        await analyzer.search(cfg2, "seo chicago")
    assert auth.value.kind == "auth" and "key" in str(auth.value) and "k" not in str(auth.value).split()  # the key itself is never echoed
    assert analyzer.cooling_down("google_cse")


async def test_12_engines_that_answered_and_failed_are_recorded_and_empty_is_a_success(monkeypatch):
    _mock(monkeypatch, lambda req: _answer(req, [{"url": "https://loopseo.com/", "title": "Loop", "content": "x", "engines": ["bing", "mojeek"]}],
                                             unresponsive_engines=[["google", "CAPTCHA"]]))
    out = await analyzer.search(CFG, "seo chicago")
    assert out["engines_answered"] == ["bing", "mojeek"] and out["engines_failed"][0]["engine"] == "google" and out["partial"]
    assert out["http_status"] == 200 and out["execution_ms"] >= 0 and out["status"] == "ok" and out["raw_count"] == 1
    h = analyzer.health("searxng")
    assert h["engines"]["bing"]["answered"] == 1 and h["engines"]["google"]["failed"] == 1 and h["engine_failures_total"] == 1
    analyzer.clear_cache()
    _mock(monkeypatch, lambda req: _answer(req, []))
    empty = await analyzer.search(CFG, "very rare query")
    assert empty["results"] == [] and empty["status"] == "empty" and analyzer.health("searxng")["empty"] == 1


# 13-14 ----------------------------------------------------------------------------------------------------------- result URLs
def test_13_recognised_redirects_are_unwrapped_others_are_rejected():
    b = "a1" + base64.urlsafe_b64encode(b"https://bingdest.test/page").decode().rstrip("=")
    items = [{"url": "https://www.google.com/url?q=https://gdest.test/seo&sa=U", "title": "G"},
             {"url": "https://duckduckgo.com/l/?uddg=https%3A%2F%2Fddest.test%2F&rut=x", "title": "D"},
             {"url": f"https://www.bing.com/ck/a?u={b}&ntb=1", "title": "B"},
             {"url": "https://www.google.com/url?q=https://a.test/&q=https://b.test/", "title": "Ambiguous"},
             {"url": "https://www.google.com/url?q=https://www.google.com/url?q=https://deep.test/", "title": "Nested"},
             {"url": "https://www.startpage.com/rd/?u=https://sp.test/", "title": "Unknown format"}]
    rejected: list[dict] = []
    results, _dup = analyzer.clean_results(items, 10, rejected, public_only=True)
    assert [r["url"] for r in results] == ["https://gdest.test/seo", "https://ddest.test/", "https://bingdest.test/page"]
    assert results[2]["unwrapped_from"]["format"] == "Bing /ck/a redirect"
    reasons = {x["title"]: x["reason"] for x in rejected}
    assert "ambiguous" in reasons["Ambiguous"] and "nested" in reasons["Nested"] and "not guessed" in reasons["Unknown format"]


def test_14_non_public_destinations_are_rejected_for_provider_results():
    items = [{"url": u, "title": u} for u in ("http://127.0.0.1:8080/", "http://10.0.0.5/admin", "http://192.168.1.1/", "https://intranet.corp/",
                                               "https://www.google.com/url?q=http://169.254.169.254/latest/meta-data/", "https://public.test/")]
    rejected: list[dict] = []
    results, _ = analyzer.clean_results(items, 10, rejected, public_only=True)
    assert [r["url"] for r in results] == ["https://public.test/"] and len(rejected) == 5
    assert all("public" in x["reason"] for x in rejected)
    assert analyzer.url_problem("http://127.0.0.1:8080/about") is None  # a URL pasted manually is still accepted (fetched through the SSRF-safe fetcher)
    # a foreign top-level domain is not rejected for being foreign
    assert analyzer.clean_results([{"url": "https://agence-seo.fr/"}], 5, public_only=True)[0]


# 15-20 --------------------------------------------------------------------------------------- verification on each website
def test_15_to_20_classification_needs_website_evidence(monkeypatch):
    (disc, _s, block), _w = _run(monkeypatch)
    by = {c["domain"]: c for c in disc["competitors"]}
    # 15: directories are never competitors
    assert "yelp.com" not in by and block["counts"]["directories_excluded"] >= 1
    # direct: services and a Chicago address on its own website
    assert by["loopseo.com"]["category"] == "direct" and by["loopseo.com"]["location_level"] == "has_location"
    # 18: serves Illinois but not Chicago -> indirect
    assert by["prairiemarketing.com"]["category"] == "indirect" and by["prairiemarketing.com"]["classification"] == "indirect"
    rej = {u["domain"]: u for u in block["rejected"]}
    # 17: services but no location on its website, seen in several searches for the market: a business competitor whose geography is
    # not confirmed (indirect, geographic confidence low), not a rejection and not a direct competitor
    assert by["nowhereseo.com"]["category"] == "indirect" and by["nowhereseo.com"]["geo_confidence"] == "low"
    assert by["loopseo.com"]["geo_confidence"] == "high" and by["prairiemarketing.com"]["geo_confidence"] == "medium"
    # 16 + 20: Chicago in the snippet but no service on its website -> irrelevant
    assert rej["chicagobakery.com"]["classification"] == "irrelevant" and rej["chicagobakery.com"]["category"] == "no_service_overlap"
    assert all(u["reason"] and u["classification_label"] for u in block["rejected"])
    c = block["counts"]
    assert c["verified"] == 3 and c["direct"] == 1 and c["indirect"] == 2 and c["irrelevant"] == 1
    assert by["loopseo.com"]["evidence_pages"] and by["loopseo.com"]["evidence"]["services"][0]["where"]  # traceable evidence


def test_19_one_candidate_per_domain(monkeypatch):
    urls = ["https://loopseo.com/seo", "https://www.loopseo.com/ppc", "http://loopseo.com/"]
    (disc, _s, block), _w = _run(monkeypatch, urls=urls)
    assert [c["domain"] for c in disc["competitors"]] == ["loopseo.com"] and block["counts"]["candidates"] == 1


# provider errors during discovery: partial results kept; a rate-limited provider is not asked again ---------------------------------
def test_partial_failures_keep_results_and_rate_limits_stop(monkeypatch):
    seen = []

    async def flaky(cfg, q, country="us", lang="en", num=10):
        seen.append(q)
        if q == "ppc management chicago":
            raise analyzer.SerpError("timeout", kind="timeout")
        return await _serp_for(["https://loopseo.com/seo"])(cfg, q)
    (disc, _s, block), warnings = _run(monkeypatch, search=flaky)
    assert block["status"] == "ran" and disc["competitors"] and block["provider_status"]["partial"]
    assert any(q["status"] == "failed" and q["error_kind"] == "timeout" for q in block["query_status"]) and any("partial" in w for w in warnings)

    calls = []

    async def limited(cfg, q, country="us", lang="en", num=10):
        calls.append(q)
        raise analyzer.SerpError("HTTP 429", kind="rate_limited", retry_after=30)
    (disc2, _s2, block2), _w2 = _run(monkeypatch, search=limited)
    assert len(calls) == 1 and block2["status"] == "search_failed" and disc2["competitors"] == []


# 21 ------------------------------------------------------------------------------------------------------------ cache isolation
async def test_21_cache_is_isolated_by_project_market_and_service(monkeypatch):
    calls = _mock(monkeypatch, lambda req: _answer(req, [{"url": "https://loopseo.com/", "title": "Loop", "content": "", "engines": ["bing"]}]))
    with analyzer.cache_scope(project=1, country="us", region="IL", city="chicago", coverage="city", service="SEO"):
        await analyzer.search(CFG, "seo chicago")
        again = await analyzer.search(CFG, "SEO  Chicago")  # normalised query: the same search
    assert again["cached"] and len(calls) == 1
    with analyzer.cache_scope(project=2, country="us", region="IL", city="chicago", coverage="city", service="SEO"):
        other = await analyzer.search(CFG, "seo chicago")
    with analyzer.cache_scope(project=1, country="us", region="IL", city="chicago", coverage="state", service="SEO"):
        await analyzer.search(CFG, "seo chicago")
    assert not other["cached"] and len(calls) == 3


# 22 -------------------------------------------------------------------------------- Business Profile features keep working
def test_22_business_profile_services_are_still_used_when_present(monkeypatch):
    lists = {"services": ["SEO", "PPC Management"], "detected_services": [], "locations": ["100 W Madison St, Chicago, IL 60602, US"]}
    (disc, _s, block), _w = _run(monkeypatch, lists=lists, has_profile=True, detected=[])
    assert block["paths"]["verified"]["status"] == "ran" and disc["competitors"]
    assert not block["provisional"] and "verified" in disc["competitors"][0]["paths"]


def test_service_review_api_is_per_project(client, fixture_site):
    from tests.test_page_report import _setup
    h, site, _u = _setup(client, fixture_site, "svc-review-a@example.com")
    r = client.get(f"/api/sites/{site['id']}/competitors/services", headers=h)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["services"] and not d["target_market"]["saved"] and any(m.startswith("Saved target market") for m in d["missing"])
    assert not any("Business Profile" in m for m in d["missing"])
    first = d["services"][0]
    r = client.put(f"/api/sites/{site['id']}/competitors/services", headers=h,
                   json={"removed": [first["name"]], "added": ["Content Marketing"], "renamed": {}, "confirmed": True})
    assert r.status_code == 200, r.text
    names = [s["name"] for s in r.json()["services"]]
    assert first["name"] not in names and "Content Marketing" in names and r.json()["review"]["confirmed"]
    h2, site2, _u2 = _setup(client, fixture_site, "svc-review-b@example.com")
    assert client.get(f"/api/sites/{site['id']}/competitors/services", headers=h2).status_code == 404  # another user's project
    assert client.get(f"/api/sites/{site2['id']}/competitors/services", headers=h2).json()["review"]["added"] == []  # isolated


def test_hostless_google_token_links_are_rejected_with_a_clear_reason():
    # seen live from SearXNG's google engine: "http:///url?opi=...&q=<opaque token>" (no host, no destination URL)
    reason = analyzer.url_problem("http:///url?opi=89978449&q=CAESiAEBxCJF11HmaDEujwodtW1bSYKqEhx5DixZxl5lcXilQhvGQ")
    assert reason and "opaque destination token" in reason
    assert analyzer.resolve_url("http:///url?opi=1&q=CAES", public_only=True)[0] is None


def test_serp_opportunities_use_website_services_without_a_profile():
    from app.serp import discovery as D
    from tests.test_serp_discovery import inputs
    inp = inputs(services=["SEO", "PPC Management"], places=["chicago"], has_profile=False, services_source="website")
    sel, _more, _rej = D.select_queries(D.candidates(inp), inp)
    assert sel and all(q["relevance"] == "website_service" for q in sel if q.get("service"))
    assert all(s["source"] == "website" for q in sel for s in q["sources"]) and not any(D.NEAR_ME.search(q["query"]) for q in sel)
    assert D.missing_info(False, {"missing_market": []}, True, True, True, website_services=True) == []
