"""Gap analysis, competitor page comparison, statistics, provenance, executive summary, Trends status, providers."""
import asyncio

import httpx
import pytest

from app.integrations import keyword_data as kd
from app.integrations import trends
from app.keywords import insights

# a test market (any location works the same way; nothing in the app is fixed to it)
CHICAGO = {"id": 1016367, "name": "Chicago, Illinois, United States", "short": "Chicago, IL", "country": "us", "type": "City"}
ENGLISH = {"id": 1000, "code": "en", "name": "English"}


def row(kw, **k):
    base = {"keyword": kw, "cluster": k.pop("cluster", kw), "intent": "commercial", "local": False, "brand": False, "tier": "primary", "off_topic": False,
            "volume": None, "monthly": [], "competition": None, "competition_index": None, "bid_low": None, "bid_high": None, "trend": None,
            "declining": False, "difficulty": None, "score": 50, "why": [], "priority": "Medium", "target_url": None, "gsc": None,
            "sources": [], "competitor_pages": {}, "cannibalisation": [], "action": "Monitor Keyword", "recommended_page": None}
    base.update(k)
    return base


COMP = {"domain": "rival.com", "name": "Rival", "type": "Direct", "services_in_common": ["PPC management"], "overlapping_keywords": ["ppc chicago"],
        "visibility": {"searches_seen": 1, "searches_checked": 5, "average_position": 2.0, "source": "sample"},
        "ranking_pages": [{"query": "ppc chicago", "position": 2, "url": "https://rival.com/ppc", "title": "PPC Chicago | Rival"}]}


def test_keyword_types_and_enrich_keep_missing_values_missing():
    rows = [row("how much does ppc cost", tier="long-tail", local=True, intent="informational"), row("ppc chicago", gsc={"clicks": 1, "impressions": 200, "position": 9.0})]
    insights.enrich_rows(rows, CHICAGO)
    assert rows[0]["types"] == ["long-tail", "local", "question", "informational"]
    assert rows[0]["impressions"] is None and rows[0]["ctr"] is None and rows[0]["trend_score"] is None  # not 0
    assert rows[1]["ctr"] == 0.005 and rows[1]["location_name"] == "Chicago, IL" and rows[1]["country"] == "US"
    assert rows[1]["score_inputs"] == {"search_volume": False, "search_console": True, "difficulty": False, "trend": False, "competitors": False}


def test_gap_analysis_finds_each_gap_type():
    rows = [
        row("ppc chicago", gsc={"clicks": 1, "impressions": 300, "position": 9.0}, competitor_pages={"rival.com": "https://rival.com/ppc"}),
        row("shopify web design chicago", competitor_pages={"rival.com": "u"}, volume=90, action="Create New Landing Page"),
        row("website redesign chicago", gsc={"clicks": 5, "impressions": 40, "position": 12.0},
            gsc_pages=[{"page": "https://a/1", "impressions": 30, "clicks": 3}, {"page": "https://a/2", "impressions": 10, "clicks": 2}]),
        row("what is ppc", intent="informational", volume=50, action="Create Blog Article"),
        row("off topic", off_topic=True, competitor_pages={"rival.com": "u"}),
        row("qualityresource", brand=True, gsc={"clicks": 0, "impressions": 500, "position": 1.0}),
    ]
    gaps = insights.gap_analysis(rows, [COMP])
    kinds = {(g["keyword"], g["type"]) for g in gaps}
    assert ("ppc chicago", "Weaker position") in kinds and ("ppc chicago", "Impressions but few clicks") in kinds
    assert ("shopify web design chicago", "Competitor appears, you don't") in kinds and ("shopify web design chicago", "Missing landing page") in kinds
    assert ("website redesign chicago", "Ranking potential") in kinds and ("website redesign chicago", "Pages competing for the same keyword") in kinds
    assert ("what is ppc", "Missing supporting content") in kinds
    assert not any(g["keyword"] in ("off topic", "qualityresource") for g in gaps)  # off-topic and brand searches are not gaps
    low = next(g for g in gaps if g["type"] == "Impressions but few clicks")
    assert low["action"] == "Improve title and meta description" and "CTR 0.3%" in low["detail"] and low["evidence"] == "Google Search Console"
    assert [g["priority"] for g in gaps] == sorted((g["priority"] for g in gaps), key=["High", "Medium", "Low"].index)


def test_competitor_comparison_uses_fetched_pages_only():
    rows = {"ppc chicago": row("ppc chicago", target_url="https://ours.com/ppc")}
    fetched = {"https://rival.com/ppc": {"status": 200, "title": "PPC Management Chicago", "word_count": 1800,
                                         "headings": [{"level": 2, "text": "Google Ads audit"}, {"level": 2, "text": "Pricing plans"}]}}
    ours = {"https://ours.com/ppc": {"text": "We manage google ads campaigns. Our audit is free.", "word_count": 400}}
    out = insights.competitor_comparison([COMP], rows, fetched, ours)
    assert out[0]["coverage"] == {"words": 1800, "headings": 2} and out[0]["our_words"] == 400
    assert out[0]["content_gap"] == "Topics on their page that yours does not mention: Pricing plans" and out[0]["action"] == "Add relevant headings"
    unfetched = insights.competitor_comparison([COMP], rows, {}, ours)[0]
    assert unfetched["coverage"] == {"words": None, "headings": None} and "could not be fetched" in unfetched["content_gap"]
    no_page = insights.competitor_comparison([COMP], {"ppc chicago": row("ppc chicago")}, fetched, ours)[0]
    assert no_page["action"] == "Create a new page"


def test_stats_and_provenance_label_every_source():
    rows = [row("a", volume=10, trend="rising"), row("b", tier="long-tail", local=True, intent="transactional"), row("c", off_topic=True)]
    s = insights.key_stats(rows, [COMP], [{"x": 1}])
    assert s == {"total_keywords": 2, "primary": 1, "long_tail": 1, "local": 1, "commercial": 2, "rising": 1, "declining": 0, "with_volume": 1,
                 "missing_volume": 1, "competitors_analyzed": 1, "content_gaps": 1, "high_priority": 0}
    p = {x["metric"]: x for x in insights.provenance({"google_ads": {"status": "not set up", "reason": "Missing: customer ID"},
                                                      "search_results": {"provider": "searxng", "error": None}}, CHICAGO, ENGLISH, (None, None))}
    assert p["Monthly searches, 12-month history"]["kind"] == "unavailable" and p["Monthly searches, 12-month history"]["limitation"] == "Missing: customer ID"
    assert p["Google Trends interest (0-100)"]["kind"] == "unavailable" and "never search volume" in p["Google Trends interest (0-100)"]["note"]
    assert "Not SEO difficulty" in p["Competition, competition index"]["note"] and "Never uses Google Ads competition" in p["SEO difficulty"]["note"]
    assert p["Impressions, clicks, CTR, position"]["kind"] == "unavailable"


def _report():
    rows = [row("ppc management services chicago", volume=None, gsc={"clicks": 2, "impressions": 400, "position": 7.5}, target_url="https://ours.com/ppc",
                priority="High", score=80, action="Optimize Existing Page"),
            row("shopify web design chicago", competitor_pages={"rival.com": "u"}, action="Monitor Keyword")]
    rep = {"site_url": "https://ours.com/", "keywords": rows, "clusters": [{"label": "ppc management", "priority": "High", "size": 1, "action": "Improve existing page",
                                                                            "total_volume": None, "impressions": 400, "matching_page": "https://ours.com/ppc"}],
           "competitors": [COMP], "location": CHICAGO, "services": ["PPC management"],
           "data_sources": {"google_ads": {"status": "not set up", "reason": "Missing: customer ID"}, "search_results": {"error": None}, "search_console": {"queries": 1}}}
    rep["gaps"] = insights.gap_analysis(rows, [COMP])
    rep["stats"] = insights.key_stats(rows, [COMP], rep["gaps"])
    return rep


def test_summary_without_ai_is_built_from_the_data():
    s = asyncio.run(insights.generate_summary(None, _report(), None))
    assert s["by"] == "rules" and s["stats"]["total_keywords"] == 2
    assert "2 relevant keywords" in s["executive_paragraph"]
    assert s["recommendations"] == [] and s["ai_status"] == "disabled"  # no template recommendations without AI
    assert s["keyword_insights"]["low_ctr"] == ["ppc management services chicago"]
    assert any("Google Ads" in x for x in s["limitations"]) and any("Trends" in x for x in s["limitations"])


def test_ai_summary_drops_invented_numbers_and_unknown_targets():
    async def ask(cfg, prompt):
        assert "Use ONLY the facts" in prompt and "ppc management services chicago" in prompt
        return {"overview": "Your site targets PPC in Chicago. It gets 400 impressions for its main search. Traffic will grow 300% next month.",
                "opportunities": ["Improve the PPC page title", "Rank #1 for 5000 searches"],
                "keyword_insights": {"primary": ["ppc management services chicago", "made up keyword"], "low_ctr": ["ppc management services chicago"]},
                "competitor_insights": ["Rival covers PPC management."],
                "recommendations": [{"priority": "High", "what": "Rewrite the title", "why": "400 impressions, 2 clicks", "target": "ppc management services chicago",
                                     "page": "https://ours.com/ppc", "benefit": "More clicks"},
                                    {"priority": "Urgent", "what": "x", "why": "y", "target": "ppc management", "page": "New page", "benefit": "b"},
                                    {"priority": "High", "what": "Invented", "why": "z", "target": "seo for dentists", "page": "p", "benefit": "b"}],
                "executive_paragraph": "Focus on the PPC page first."}

    s = asyncio.run(insights.generate_summary({"provider": "groq", "model": "m"}, _report(), ask))
    assert s["by"] == "AI" and s["provider"] == "groq:m"
    assert s["overview"] == "Your site targets PPC in Chicago. It gets 400 impressions for its main search."  # 300% is not in the data
    assert s["opportunities"] == ["Improve the PPC page title"]
    assert s["keyword_insights"]["primary"] == ["ppc management services chicago"]
    assert [r["target"] for r in s["recommendations"]] == ["ppc management services chicago", "ppc management"]  # unknown target dropped
    assert s["recommendations"][1]["priority"] == "Medium"


def test_ai_failure_is_shown_and_writes_no_rule_recommendations():
    async def ask(cfg, prompt):
        raise RuntimeError("down")
    s = asyncio.run(insights.generate_summary({"provider": "groq", "model": "m"}, _report(), ask))
    assert s["ai_status"] == "failed" and "RuntimeError" in s["note"] and s["ai_error"] == "down"
    assert s["recommendations"] == []  # no silent rule-based replacement


def test_trends_is_not_scraped_and_says_why():
    st = trends.status()
    # not enabled by default: says how to enable the free RSS feed and that an interest score needs the alpha API
    assert st["status"] == "not_configured" and st["interest_available"] is False
    assert "RSS" in st["reason"] and "alpha" in st["reason"] and st["apply_url"].startswith("https://developers.google.com/")
    assert not hasattr(kd, "trend")


@pytest.mark.parametrize("vals,expected", [
    ([10] * 9 + [20, 20, 20], "rising"), ([20] * 9 + [10, 10, 10], "declining"), ([10] * 12, "stable"),
    ([10, 10, 10, 60, 10, 10, 10, 10, 10, 10, 10, 10], "seasonal"), ([10, 10], None)])
def test_trend_direction(vals, expected):
    assert kd.monthly_direction([{"year": 2026, "month": i + 1, "searches": v} for i, v in enumerate(vals)]) == expected


def test_not_ads_user_is_explained():
    req = httpx.Request("POST", "https://googleads.googleapis.com/v26/customers/1/x")
    body = {"error": {"code": 401, "status": "UNAUTHENTICATED", "details": [{"errors": [{"errorCode": {"authenticationError": "NOT_ADS_USER"}}]}]}}
    e = kd.explain(httpx.Response(401, json=body, request=req), {"auth": "service_account", "service_account_email": "x@p.iam.gserviceaccount.com"})
    assert e.code == "NOT_ADS_USER" and "x@p.iam.gserviceaccount.com is not a user of any Google Ads account" in e.reason
    assert "Admin → Access and security" in e.reason


def test_providers_and_regenerate_endpoints(client, auth, crawled, monkeypatch):
    from app.db import session_scope
    from app.models import Job

    got = {p["name"]: p for p in client.get("/api/keyword-research/providers", headers=auth).json()}
    assert got["Google Trends"]["status"] == "not_configured"
    assert got["Google Ads Keyword Planner"]["optional"] is True and got["Website crawler"]["status"] == "available"
    sid = crawled["site"]["id"]
    rep = _report() | {"schema_version": 2}
    with session_scope() as db:
        j = Job(kind="keyword_research", status="completed", site_id=sid, result=rep, progress=1.0)
        db.add(j)
        db.flush()
        jid = j.id
    s = client.post(f"/api/sites/{sid}/keyword-research/{jid}/summary", headers=auth)
    assert s.status_code == 200, s.text
    assert s.json()["executive_paragraph"] and s.json()["by"] in ("AI", "rules")
    stored = client.get(f"/api/jobs/{jid}", headers=auth)
    if stored.status_code == 200:
        assert stored.json()["result"]["executive_summary"]["generated_at"] == s.json()["generated_at"]
    assert client.post(f"/api/sites/{sid}/keyword-research/999999/summary", headers=auth).status_code == 404


def test_rate_limited_summary_is_retried_once(monkeypatch):
    from app.ai_providers.errors import AIRateLimitError
    calls = []

    async def ask(cfg, prompt):
        calls.append(1)
        if len(calls) == 1:
            raise AIRateLimitError("slow down", retry_after=0.01)
        return {"overview": "Fine.", "executive_paragraph": "Focus on the PPC page."}

    async def no_wait(s):
        return None
    monkeypatch.setattr(insights.asyncio, "sleep", no_wait)
    s = asyncio.run(insights.generate_summary({"provider": "groq", "model": "m"}, _report(), ask))
    assert len(calls) == 2 and s["by"] == "AI" and s["executive_paragraph"] == "Focus on the PPC page."


def test_cannibalisation_needs_search_console_evidence():
    crawl_only = row("seo chicago", cannibalisation=["https://a/1", "https://a/2"])
    measured = row("ppc chicago", gsc_pages=[{"page": "https://a/ppc", "impressions": 40, "clicks": 1}, {"page": "https://a/", "impressions": 12, "clicks": 0}])
    gaps = insights.gap_analysis([crawl_only, measured], [])
    assert [(g["keyword"], g["type"]) for g in gaps] == [("ppc chicago", "Pages competing for the same keyword")]
    assert "https://a/ppc (40)" in gaps[0]["detail"] and gaps[0]["evidence"] == "Google Search Console (query + page)"
    assert gaps[0]["our_page"] == "https://a/ppc"  # the page Google shows most


def test_rule_summary_reports_data_but_writes_no_recommendations():
    rows = [row(f"kw{i}", gsc={"clicks": 0, "impressions": 100 + i, "position": 5.0}) for i in range(6)] + \
           [row("new page", competitor_pages={"r.com": "u"}, volume=50, action="Create New Landing Page")]
    rep = _report() | {"keywords": rows}
    rep["gaps"] = insights.gap_analysis(rows, [])
    s = insights.rule_summary(rep)
    assert s["recommendations"] == [] and s["weaknesses"]  # the gaps are still reported as facts


def test_ai_summary_never_advises_ad_spend_or_invents_urls():
    async def ask(cfg, prompt):
        assert "never\nrecommend running ads" in prompt or "never recommend running ads" in prompt.replace("\n", " ")
        return {"executive_paragraph": "Fix the PPC page.", "recommendations": [
            {"priority": "Low", "what": "Set up a Google Ads account and launch campaigns", "why": "paid leads", "target": "ppc management services chicago", "page": "New page", "benefit": "leads"},
            {"priority": "High", "what": "Rewrite the title", "why": "few clicks", "target": "ppc management services chicago", "page": "https://ours.com/ppc", "benefit": "more clicks"},
            {"priority": "Medium", "what": "Create a Shopify page", "why": "gap", "target": "shopify web design chicago", "page": "https://ours.com/made-up/", "benefit": "b"}]}
    s = asyncio.run(insights.generate_summary({"provider": "groq", "model": "m"}, _report(), ask))
    assert [(r["what"], r["page"]) for r in s["recommendations"]] == [("Rewrite the title", "https://ours.com/ppc"), ("Create a Shopify page", "New page")]


def test_company_name_ignores_structured_data_that_is_a_city():
    from app.services.competitors import company_name
    city = [{"@type": "LocalBusiness", "name": "Cincinnati"}]
    assert company_name(city, "Digital Marketing Agency | Cincinnati", "pilotdigital.com") == "pilotdigital.com"
    assert company_name([{"@type": "Organization", "name": "Pilot Digital"}], None, "pilotdigital.com") == "Pilot Digital"
    assert company_name(city, "Pilot Digital | Cincinnati", "pilotdigital.com") == "Pilot Digital"
