"""SERP relevance, competitor qualification, market targeting and provider failures (app/serp/relevance.py, analyzer, discovery).

Controlled fixtures and mocked providers only: no live search, fetch or AI calls. Domains are generic test domains; the Chicago
market is a fixture for one project and is never a default.
"""
from __future__ import annotations

import httpx
import pytest

from app.serp import analyzer, insight
from app.serp import discovery as D
from app.serp import relevance as R

# ------------------------------------------------------------------------------------------------- fixtures
CHICAGO = {"services": ["SEO services", "PPC management"], "places": ["chicago"], "region": "IL", "region_name": "Illinois",
           "country": "us", "country_name": "United States", "lang": "en"}


def ctx(query="seo services chicago", intent="commercial", **over):
    m = {**CHICAGO, **over}
    return R.context(query, services=m["services"], places=m["places"], region=m["region"], region_name=m["region_name"], country=m["country"],
                     country_name=m["country_name"], lang=m["lang"], intent=intent, own_domain="ouragency.test", known_competitors={"known-rival.test"})


def res(url, title, snippet="", pos=1, result_type="web"):
    return {"position": pos, "url": url, "title": title, "snippet": snippet, "result_type": result_type}


def ev(url, title, snippet="", **kw):
    return R.evaluate(res(url, title, snippet), ctx(**kw))


@pytest.fixture(autouse=True)
def _fresh():
    analyzer.clear_cache()
    analyzer._HEALTH.clear()
    yield
    analyzer.clear_cache()
    analyzer._HEALTH.clear()


# ------------------------------------------------------------------------------------------------- 1-10: relevance of one result
def test_1_relevant_chicago_service_provider_is_a_direct_competitor():
    e = ev("https://acme-digital.test/seo-services-chicago/", "SEO Services Chicago | Acme Digital", "Chicago SEO agency. Get a free quote today.")
    assert e["category"] == "direct_competitor" and e["location"] == "match" and e["service_match"] == "SEO services"
    assert e["offers_service"] is True and e["score"] >= 90 and e["parts"]["location"] == 20.0


def test_2_provider_in_another_city_is_not_locally_relevant():
    e = ev("https://bayou-digital.test/seo/", "SEO Services Houston | Bayou Digital", "SEO agency in Houston, Texas. Contact us.")
    assert e["category"] == "indirect_competitor" and e["location"] == "other_location" and "Houston" in e["category_reason"]
    assert e["parts"]["location"] == 0.0


def test_3_unrelated_and_foreign_results_are_irrelevant():
    unrelated = ev("https://recipes.test/biryani", "Best Chicken Biryani Recipe", "Step by step recipe with spices")
    assert unrelated["category"] == "irrelevant" and unrelated["query_match"] == 0
    foreign = ev("https://lahore-seo.com.pk/services", "SEO Services Company", "Affordable SEO packages. Contact us")
    assert foreign["category"] == "irrelevant" and foreign["location"] == "foreign" and ".pk" in foreign["category_reason"]
    other_country = ev("https://rankers.test/", "Top SEO Company in Pakistan", "SEO services for Karachi businesses. Call now")
    assert other_country["category"] == "irrelevant" and other_country["location"] == "foreign"
    script = ev("https://seo-agentur.test/", "SEO Services", "Поисковая оптимизация сайтов в Москве, заказать продвижение недорого")
    assert script["category"] == "irrelevant" and "non-Latin" in script["category_reason"]


def test_4_directory_is_a_serp_competitor_not_a_business_competitor():
    e = ev("https://clutch.co/seo-firms/chicago", "Top 10 SEO Companies in Chicago - 2026 Reviews", "Compare the best Chicago SEO agencies")
    assert e["category"] == "directory" and e["category"] in R.COMPETITORS and e["category"] != "direct_competitor"
    assert "not a business competitor" in e["category_reason"] and e["offers_service"] is False


def test_5_informational_article_explains_but_does_not_offer():
    e = ev("https://marketingblog.test/blog/what-is-seo", "What Is SEO? A Beginner's Guide", "Search engine optimization explained")
    assert e["category"] == "informational" and e["qualified"] and e["category"] not in R.COMPETITORS and e["offers_service"] is False


def test_6_social_platform_result():
    e = ev("https://www.facebook.com/acmeseochicago", "Acme SEO Services - Chicago", "Acme SEO services. 1,203 likes")
    assert e["category"] == "social" and not e["qualified"]


def test_7_news_articles_unrelated_and_related():
    unrelated = ev("https://www.cnn.com/2026/12/01/politics/election-results", "Election results: what happened", "Live updates")
    assert unrelated["category"] == "irrelevant"
    related = ev("https://www.cnn.com/2026/12/01/business/seo-agency-deal", "Chicago SEO services firm sold to rival", "The deal values the firm at")
    assert related["category"] == "news" and related["category"] not in R.COMPETITORS


def test_8_synonyms_count_as_the_searched_service():
    e = ev("https://lakeshore-marketing.test/", "Search Engine Optimization Company in Chicago", "Chicago search engine optimization experts. Call today.")
    assert e["query_match"] == 1.0 and e["service_match"] == "SEO services" and e["category"] == "direct_competitor"
    ppc = R.evaluate(res("https://adsco.test/google-ads-management", "Google Ads Management Agency Chicago", "Paid search experts"),
                     ctx("ppc management chicago"))
    assert ppc["query_match"] == 1.0 and ppc["category"] == "direct_competitor"


def test_9_mentioning_chicago_without_the_service_is_irrelevant():
    e = ev("https://weather.test/chicago", "Chicago Weather Forecast", "Today in Chicago: snow showers and wind")
    assert e["category"] == "irrelevant" and e["location"] == "match" and e["query_match"] == 0


def test_10_service_provider_not_targeting_chicago():
    e = ev("https://nationwide-seo.test/seo-services", "SEO Services | Nationwide Agency", "We help businesses across the USA. Contact us")
    assert e["category"] == "indirect_competitor" and e["location"] == "not_stated" and e["parts"]["location"] == 0.0
    assert "not evidence that it is local" in " ".join(e["reasons"])
    # a saved competitor record (verified on the Competitors page) supplies the market the snippet does not show
    k = ev("https://known-rival.test/seo", "SEO Services | Known Rival", "Contact us for SEO")
    assert k["category"] == "direct_competitor" and k["known_competitor"]


def test_missing_data_is_never_counted_as_a_pass():
    no_services = R.evaluate(res("https://acme.test/seo", "SEO Agency Chicago", "Contact us"), ctx(services=[]))
    assert "service" not in no_services["max"] and "service" not in no_services["parts"]  # not assessed, not passed
    country_level = R.evaluate(res("https://acme.test/seo", "SEO Agency", "Contact us"), ctx(places=[], region=None, region_name=None))
    assert country_level["location"] == "not_assessed" and "location" not in country_level["max"]


def test_thresholds_one_third_and_two_thirds_of_topic_words():
    c = ctx("web design development company chicago")
    assert c["query_words"] == ["web", "design", "development"]
    two_of_three = R.evaluate(res("https://a.test/web-design", "Web Design Studio Chicago", "Contact us"), c)
    assert two_of_three["query_match"] == 0.67 and two_of_three["category"] != "irrelevant"
    one_of_three = R.evaluate(res("https://b.test/", "Chicago Interior Design Studio", "Contact us"), c)
    assert one_of_three["query_match"] == 0.33 and one_of_three["category"] == "irrelevant"


def test_region_without_city_is_not_a_full_local_match():
    e = ev("https://prairie-seo.test/seo", "SEO Services in Illinois | Prairie", "Illinois SEO agency. Free audit.")
    assert e["location"] == "region" and e["parts"]["location"] == 10.0 and e["category"] == "indirect_competitor"


# ------------------------------------------------------------------------------------------------- 11-13: URLs
def test_11_12_13_invalid_malformed_redirect_and_duplicate_urls():
    items = [{"url": "https://good.test/seo", "title": "Good"},
             {"url": "not a url", "title": "Invalid"},
             {"url": "javascript:alert(1)", "title": "Script"},
             {"url": "https://localhost/x", "title": "No dot"},
             {"url": "https:/broken.test/x", "title": "Single slash"},
             {"url": "https://www.startpage.com/rd/?url=https%3A%2F%2Fdest.test%2F", "title": "Startpage redirect"},
             {"url": "https://www.mojeek.com/redirect?url=https://dest2.test/", "title": "Mojeek redirect"},
             {"url": "https://www.google.com/url?q=https://dest3.test/&sa=U", "title": "Google redirect"},
             {"url": "https://agency.test/https://dest4.test/page", "title": "Embedded"},
             {"url": None, "title": "Missing"},
             {"url": {"href": "https://x.test"}, "title": "Wrong type"},
             {"url": "http://www.good.test/seo/?utm_source=x", "title": "Duplicate"}]
    rejected: list[dict] = []
    results, dup = analyzer.clean_results(items, 10, rejected)
    # a Google /url?q= link is a recognised format: its single destination is used, the original is kept for traceability
    assert [r["url"] for r in results] == ["https://good.test/seo", "https://dest3.test/"] and dup == 1
    assert results[1]["unwrapped_from"]["format"] == "Google /url redirect"
    reasons = {x["title"]: x["reason"] for x in rejected}
    assert set(reasons) == {i["title"] for i in items[1:]} - {"Google redirect"}  # every dropped result is recorded
    assert "search-engine redirect" in reasons["Startpage redirect"] and "search-engine redirect" in reasons["Mojeek redirect"]
    assert "embedded" in reasons["Embedded"]
    assert reasons["Duplicate"].startswith("duplicate") and "host" in reasons["No dot"]
    # destinations hidden in unrecognised redirect formats are never guessed
    assert not any(d in str(results) for d in ("dest.test", "dest2.test", "dest4.test"))
    # legitimate pages on a search engine's domain are not redirects, and an IP-address host is valid (not malformed)
    assert analyzer.url_problem("https://developers.google.com/search/docs/fundamentals/seo-starter-guide") is None
    assert analyzer.url_problem("http://127.0.0.1:8080/about") is None and analyzer.url_problem("http://[::1]/x") is None


def test_clean_results_keeps_its_old_signature_for_existing_callers():
    results, dup = analyzer.clean_results([{"url": "https://a.test/"}, {"url": "https://a.test"}], 5)
    assert len(results) == 1 and dup == 1


# ------------------------------------------------------------------------------------------------- 14-20: provider behaviour
CFG = {"provider": "searxng", "searxng_url": "http://searx.test"}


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


def _answer(q, results, **extra):
    return httpx.Response(200, json={"query": q, "results": results, **extra})


async def test_14_partial_searxng_answer_keeps_the_engines_that_answered(monkeypatch):
    _mock(monkeypatch, lambda req: _answer(req.url.params["q"], [
        {"url": "https://a.test/seo", "title": "A", "content": "", "engines": ["bing", "mojeek"]},
        {"url": "https://www.startpage.com/rd/?u=https://b.test/", "title": "B", "content": "", "engines": ["startpage"]}],
        unresponsive_engines=[["brave", "too many requests"], ["duckduckgo", "CAPTCHA"], ["google", "timeout"]]))
    out = await analyzer.search(CFG, "seo services chicago")
    assert out["partial"] is True and [r["url"] for r in out["results"]] == ["https://a.test/seo"]
    assert {e["engine"] for e in out["engines_failed"]} == {"brave", "duckduckgo", "google"}
    assert out["results"][0]["source"] == "bing, mojeek"  # provider attribution preserved
    assert len(out["raw_results"]) == 2 and out["rejected_results"][0]["reason"].startswith("a search-engine redirect")
    assert any("Partial results" in n for n in out["notes"])
    h = analyzer.health("searxng")
    assert h["status"] == "ok" and h["partial_answers"] == 1 and h["engine_failures"]["duckduckgo"]["last_reason"] == "CAPTCHA"


async def test_15_all_engines_failing_is_a_provider_failure_not_an_empty_result(monkeypatch):
    calls = _mock(monkeypatch, lambda req: _answer(req.url.params["q"], [], unresponsive_engines=[["brave", "Suspended: too many requests"],
                                                                                                   ["duckduckgo", "CAPTCHA"]]))
    with pytest.raises(analyzer.SerpError) as e:
        await analyzer.search(CFG, "seo services chicago")
    assert e.value.kind == "engines_failed" and "did not answer" in str(e.value) and len(calls) == 1
    assert analyzer.health("searxng")["last_error_kind"] == "engines_failed"


async def test_16_timeout_is_retried_once_then_reported(monkeypatch):
    def handler(req):
        raise httpx.ReadTimeout("slow", request=req)
    calls = _mock(monkeypatch, handler)
    with pytest.raises(analyzer.SerpError) as e:
        await analyzer.search(CFG, "seo services chicago")
    assert e.value.kind == "timeout" and len(calls) == 2


async def test_17_rate_limit_is_not_retried_and_pauses_the_provider(monkeypatch):
    calls = _mock(monkeypatch, lambda req: httpx.Response(429, headers={"Retry-After": "30"}))
    with pytest.raises(analyzer.SerpError) as e:
        await analyzer.search(CFG, "seo services chicago")
    assert e.value.kind == "rate_limited" and e.value.retry_after == 30 and len(calls) == 1
    with pytest.raises(analyzer.SerpError) as again:
        await analyzer.search(CFG, "ppc management chicago")
    assert again.value.kind == "cooling_down" and len(calls) == 1  # the provider was not asked again
    assert analyzer.health("searxng")["status"] == "cooling_down"


async def test_refused_api_key_pauses_the_api_provider(monkeypatch):
    calls = _mock(monkeypatch, lambda req: httpx.Response(403, json={"error": "quota"}))
    cfg = {"provider": "brave", "brave_key": "k"}
    with pytest.raises(analyzer.SerpError) as e:
        await analyzer.search(cfg, "seo services chicago")
    assert e.value.kind == "suspended" and len(calls) == 1
    with pytest.raises(analyzer.SerpError):
        await analyzer.search(cfg, "seo chicago")
    assert len(calls) == 1


async def test_18_invalid_provider_json(monkeypatch):
    _mock(monkeypatch, lambda req: httpx.Response(200, text="<html>blocked</html>"))
    with pytest.raises(analyzer.SerpError) as e:
        await analyzer.search(CFG, "seo services chicago")
    assert e.value.kind == "invalid_json" and "not JSON" in str(e.value)
    analyzer.clear_cache()
    _mock(monkeypatch, lambda req: httpx.Response(200, json=[1, 2, 3]))
    with pytest.raises(analyzer.SerpError) as e2:
        await analyzer.search(CFG, "seo services chicago")
    assert e2.value.kind == "invalid_json" and "unexpected shape" in str(e2.value)


async def test_19_20_cache_is_shared_within_a_market_and_never_across_markets(monkeypatch):
    calls = _mock(monkeypatch, lambda req: _answer(req.url.params["q"], [{"url": "https://a.test/", "title": "A", "content": "", "engine": "bing"}]))
    chicago, denver = "us|IL|chicago", "us|CO|denver"
    first = await analyzer.search(CFG, "seo services", market_key=chicago)
    again = await analyzer.search(CFG, "seo services", market_key=chicago)
    assert len(calls) == 1 and not first["cached"] and again["cached"]
    other = await analyzer.search(CFG, "seo services", market_key=denver)
    assert len(calls) == 2 and not other["cached"] and other["market_key"] == denver


# ------------------------------------------------------------------------------------------------- query generation
def _inputs(**over):
    base = {"site_id": 1, "domain": "ouragency.test", "site_name": "Our Agency", "home_path": "",
            "market": {"country": "us", "lang": "en", "country_name": "United States"}, "region": "IL", "region_name": "Illinois",
            "services": ["SEO services", "PPC management"], "places": ["chicago"], "categories": [], "country_name": "United States",
            "locations": [], "audience": [], "has_profile": True, "pages": [], "gsc": {}, "keywords": [], "kw_job_id": None,
            "competitor_domains": {"known-rival.test"}}
    return {**base, **over}


def test_queries_use_the_target_market_and_never_near_me():
    inp = _inputs(gsc={"seo near me": {"impressions": 80, "clicks": 2, "position": 12.0, "page": None},
                       "seo services houston": {"impressions": 30, "clicks": 0, "position": 40.0, "page": None}})
    sel, more, rejected = D.select_queries(D.candidates(inp), inp, limit=20)
    allq = [q["query"] for q in sel + more]
    assert not any("near me" in q for q in allq)
    assert any("chicago" in q for q in allq) and any(q == "seo services chicago" or q == "seo chicago" for q in allq)
    reasons = {r["query"]: r["reason"] for r in rejected}
    assert "Near me" in reasons["seo near me"] and "target market" in reasons["seo near me"]
    assert "outside the verified market" in reasons["seo services houston"]
    localised = next(q for q in sel + more if D.signature(q["query"]) == D.signature("seo chicago"))
    assert any(s["source"] == "search_console" for s in localised["sources"])  # measured evidence kept on the localised search
    top = sel[0]
    assert top["in_market"] is True  # searches naming the target market rank first


# ------------------------------------------------------------------------------------------------- opportunities and competitors
SERP = [res("https://acme-digital.test/seo-services-chicago/", "SEO Services Chicago | Acme Digital", "Chicago SEO agency. Free quote.", 1),
        res("https://clutch.co/seo-firms/chicago", "Top 10 SEO Companies in Chicago", "Compare Chicago SEO agencies", 2),
        res("https://windy-city-seo.test/", "Chicago SEO Company | Windy City SEO", "Search engine optimization in Chicago, IL. Call us.", 3),
        res("https://marketingblog.test/blog/what-is-seo", "What Is SEO? A Beginner's Guide", "Search engine optimization explained", 4),
        res("https://www.facebook.com/acmeseochicago", "Acme SEO Services - Chicago", "likes", 5),
        res("https://lahore-seo.com.pk/", "SEO Services Company", "Affordable SEO. Contact us", 6),
        res("https://recipes.test/biryani", "Chicken Biryani Recipe", "spices", 7),
        res("https://ouragency.test/seo-services/", "SEO Services Chicago | Our Agency", "", 8)]


def _q(query="seo services chicago", **over):
    return {"id": "q1", "query": query, "sources": [{"source": "business_profile", "detail": "x"}], "service": "SEO services",
            "relevance": "verified_service", "why_relevant": "x", "intent": "commercial", "local": True, "kind": "location", "page_score": 0, **over}


def test_competitors_are_qualified_and_directories_are_not_direct():
    o = D.analyse(_q(), {"provider": "searxng", "results": SERP, "collected_at": "2026-12-21T10:00:00+00:00", "status": "collected"}, _inputs())
    cats = {c["domain"]: c["category"] for c in o["serp_results"]}
    assert cats["acme-digital.test"] == "direct_competitor" and cats["windy-city-seo.test"] == "direct_competitor"
    assert cats["clutch.co"] == "directory" and cats["marketingblog.test"] == "informational" and cats["facebook.com"] == "social"
    assert cats["lahore-seo.com.pk"] == "irrelevant" and cats["recipes.test"] == "irrelevant"
    comp = {c["domain"]: c["category"] for c in o["competitors"]}
    assert set(comp) == {"acme-digital.test", "clutch.co", "windy-city-seo.test"} and comp["clutch.co"] == "directory"
    assert o["direct_competitors"] == 2 and "ouragency.test" not in cats  # own site never judged as a competitor
    assert o["excluded_results"] == {"Social platform": 1, "Irrelevant": 2}
    assert all(c["reasons"] and c["category_reason"] for c in o["serp_results"])  # every decision is explained
    assert "biryani" not in str(o["common_topics"]).lower() and "biryani" not in str(o["content_gaps"]).lower()


def test_low_relevance_results_cannot_make_a_high_confidence_opportunity():
    junk = [res(f"https://junk{i}.test/", t, s, i) for i, (t, s) in enumerate(
        [("Chicago Weather", "snow"), ("Chicken Recipe", "spices"), ("Election news", "live"), ("Chicago Bulls score", "game"),
         ("Car rental deals", "cheap"), ("Top SEO Company in Pakistan", "Karachi SEO")], 1)]
    o = D.analyse(_q(), {"provider": "searxng", "results": junk, "collected_at": "x", "status": "collected"}, _inputs())
    assert o["relevant_results"] == 0 and o["confidence"] == "Low" and o["competitors"] == []
    assert "relevant" in o["confidence_reason"] and o["common_topics"] == [] and o["content_gaps"] == []


def test_no_metrics_or_competitor_details_are_fabricated():
    o = D.analyse(_q(), {"provider": "searxng", "results": SERP, "collected_at": "x", "status": "collected"}, _inputs())
    blob = str({k: v for k, v in o.items() if k != "metrics_note"}).lower()
    for k in ("search_volume", "'volume'", "cpc", "'difficulty'", "traffic", "address", "phone", "rating"):
        assert k not in blob, k
    for c in o["serp_results"]:  # only what the provider returned plus the judgement: no invented names or locations
        src = next(r for r in SERP if r["url"] == c["url"])
        assert c["title"] == src["title"] and c["position"] == src["position"]
    assert "not verified Google rankings" in o["serp"]["note"]


def test_serp_analyzer_marks_foreign_results_irrelevant_only_with_a_market():
    rows = [{"position": 1, "url": "https://lahore-seo.com.pk/seo-services", "title": "SEO Services Company", "snippet": "Contact us"},
            {"position": 2, "url": "https://acme.test/seo-services", "title": "SEO Services Chicago", "snippet": "Contact us"}]
    parts = insight.keyword_parts("seo services", ("chicago",))
    insight.classify([dict(r) for r in rows], parts, None, None)  # without a market: unchanged behaviour
    plain = [dict(r) for r in rows]
    insight.classify(plain, parts, "commercial", None)
    assert plain[0]["category"] != "irrelevant"
    marked = [dict(r) for r in rows]
    insight.classify(marked, parts, "commercial", None, {**CHICAGO})
    assert marked[0]["category"] == "irrelevant" and "target market" in marked[0]["category_reason"]
    assert marked[1]["location_match"] is True and marked[1]["location_basis"] == "the project's target market"


def test_competitor_discovery_uses_the_saved_market_region():
    from app.services import competitors as comp

    inp = comp.discovery_inputs({"services": ["SEO services"], "locations": []},
                                {"places": ["chicago"], "region": "IL", "country": "us", "country_name": "United States",
                                 "country_source": "the project's saved market"}, True)
    assert inp["regions"] == ["IL"] and inp["places"] == ["chicago"] and inp["ready"]


# ------------------------------------------------------------------------------------------------- project isolation
def test_chicago_market_applies_only_to_the_project_it_is_saved_for(client, auth):
    from sqlalchemy import select

    from app.db import session_scope
    from app.models import Site, User
    from app.services import market

    with session_scope() as db:
        owner = db.scalars(select(User)).first()
        a = Site(owner_id=owner.id, name="Market A", url="https://market-a.test/", domain="market-a.test")
        b = Site(owner_id=owner.id, name="Market B", url="https://market-b.test/", domain="market-b.test")
        db.add_all([a, b])
        db.flush()
        market.save(db, b, "gb", "en", None, place={"cities": ["Leeds"], "coverage": "city"})
        before_b = market.resolve(db, b)
        market.save(db, a, "us", "en", None, place={"region": "Illinois", "cities": ["Chicago"], "coverage": "city"})
        ra, rb = market.resolve(db, a), market.resolve(db, b)
        assert ra["places"] == ["chicago"] and ra["region"] == "IL" and ra["country"] == "us" and ra["lang"] == "en"
        assert ra["label"].startswith("Chicago, Illinois, United States")
        assert rb["places"] == before_b["places"] == ["leeds"] and rb["country"] == "gb"  # the other project keeps its own market
        assert market.cache_key(ra) != market.cache_key(rb)
        # a target market is not an address: nothing claims the business is located in Chicago
        assert not (market.saved(db, a).get("addresses") or {})
        summary = market.location_summary(db, a, None)
        assert summary["physical_location"][0]["value"] is None and summary["target_market"]["cities"] == ["Chicago"]
        db.delete(a)
        db.delete(b)
