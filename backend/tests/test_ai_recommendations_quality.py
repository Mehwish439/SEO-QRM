# ruff: noqa: F811  - the ai_site fixture imported from test_ai_recommendations is injected as a parameter
"""AI Recommendations quality: the validation layer (figures kept with their keyword and page, no forecasts, correct Core Web Vitals
terminology, one category per recommendation, evidence, URLs, duplicates), the token budget (provider limits, compression, measured
usage), provider failures (truncation, rate limits, timeouts, daily quotas), content expansion, AI prioritisation, and the safety of
database writes. The provider is faked throughout: no live AI call is made."""
from __future__ import annotations

import asyncio
import copy
import json

from app.ai_providers import usage
from app.ai_providers.errors import AIRateLimitError, AIUnavailableError
from app.db import session_scope
from app.integrations import ai
from app.models import OptChange, Recommendation, Setting, Site
from app.services import ai_recommend as ar
from app.services.settings_store import set_setting
from tests.test_ai_recommendations import _ai_recs, _run, ai_site, page_answer  # noqa: F401 - ai_site is a fixture

PAGE = "https://example.com/seo/local-seo-services/"
HOME = "https://example.com/"
CONTACT = "https://example.com/contact/"


def evidence(**over) -> dict:
    ev = {
        "page": {"url": PAGE, "title": "Local SEO Services - Example Co", "meta_description": "We offers local SEO for small businesses.",
                 "h1": "Local SEO Services", "headings": ["H2: What we do"], "internal_links_out": [{"url": HOME, "anchor": "Home"}],
                 "internal_links_in": [], "response_ms": 75092, "text": "Local SEO services for small businesses.", "text_truncated": False},
        "issues_on_this_page": [{"issue": "Slow server response", "check": "slow_response", "severity": "high", "details": {"response_ms": 75092}}],
        "search_console": {"period": "2026-09-01 to 2026-11-30", "page_totals": {"clicks": 0, "impressions": 6, "ctr": 0.0, "position": 27.2},
                           "queries": [{"query": "local seo services", "clicks": 0, "impressions": 6, "ctr": 0.0, "position": 27.2}]},
        "keyword_research": [
            {"keyword": "local seo company", "intent": "commercial", "research_assigned_this_page": True,
             "search_console_site_wide": {"impressions": 497, "clicks": 3, "position": 11.6, "page_google_shows": HOME, "is_this_page": False}},
            {"keyword": "local seo", "intent": "commercial", "research_assigned_this_page": True,
             "search_console_site_wide": {"impressions": 190, "clicks": 2, "position": 15.3, "page_google_shows": HOME, "is_this_page": False}}],
        "serp": [], "competitor_gaps": [], "pagespeed": None,
        "internal_link_candidates": [{"url": CONTACT, "title": "Contact", "h1": "Contact us", "already_linked_from_this_page": False}],
        "existing_recommendations": [],
    }
    ev.update(over)
    return ev


CTX = {"business": {"name": "Example Co", "website": HOME, "verified_services": [{"service": "Local SEO", "page": PAGE}],
                    "services_detected_not_verified": [], "target_market": "United States"},
       "site_wide_issues": [], "keyword_clusters": [], "competitor_intelligence": {"competitors": [], "gaps": []},
       "search_console": {"available": True}, "unavailable_sources": ["pagespeed: no PageSpeed/Core Web Vitals measurement for these pages"]}


def rec(**over) -> dict:
    r = {"title": "Target local SEO company searches on the service page", "category": "Keyword optimisation",
         "objective": "Make the service page the page Google shows for local SEO company searches.",
         "problem": "Google shows the homepage for local seo company (497 impressions, position 11.6), not this service page.",
         "evidence": [{"source": "keyword_research", "fact": "local seo company: 497 impressions, position 11.6, Google shows https://example.com/"},
                      {"source": "search_console", "fact": "This page: 6 impressions, 0 clicks, position 27.2"}],
         "why_it_matters": "The searches with the most impressions land on a general page instead of the service page.",
         "url": PAGE, "element": "H2 section after 'What we do'", "current": "Not present",
         "proposed": "Add a section that answers what a local SEO company does for small businesses.", "full_content": "## What a local SEO company does\n\nText.",
         "keywords": {"primary": "local seo company", "secondary": ["local seo"]}, "internal_links": [],
         "steps": ["Add the section from full_content after the 'What we do' heading."], "priority": "high",
         "priority_reason": "The highest-impression keyword points to the wrong page.",
         "expected_impact": {"level": "medium", "outcome": "The service page answers the search better.", "uncertainty": "Google may keep showing the homepage."},
         "effort": "medium", "confidence": "medium", "validation_steps": ["Check Search Console in four weeks."]}
    r.update(over)
    return r


def check(*recs, ev=None, ctx=None):
    return ar.validate({"recommendations": list(recs)}, ev or evidence(), ctx or CTX, HOME)


# ============================================================================ 1-2. numbers and keyword-metric association
def test_valid_recommendation_passes_with_evidence_kinds():
    items, notes = check(rec())
    assert notes == [] and len(items) == 1
    it = items[0]
    assert it["category"] == "Keyword optimisation" and it["objective"] and it["technical_steps"]
    assert {e["kind"] for e in it["evidence"]} == {"search_observed"}
    assert it["expected_impact"]["uncertainty"] == "Google may keep showing the homepage."


def test_incorrect_numbers_are_rejected():
    items, notes = check(rec(evidence=[{"source": "search_console", "fact": "This page had 6,000 impressions"}]))
    assert items == [] and any("numbers not in the data" in n for n in notes) and any("no accurate evidence" in n for n in notes)
    items, notes = check(rec(problem="This page gets 4,812 impressions but no clicks."))
    assert items == [] and any("problem: numbers not in the data" in n for n in notes)


def test_figures_must_stay_with_their_own_keyword():
    swapped = rec(problem="Google shows the homepage for local seo (497 impressions) and local seo company (190 impressions).")
    items, notes = check(swapped)
    assert items == [] and any('figure of "local seo company"' in n for n in notes)
    right = rec(problem="Google shows the homepage for local seo company (497 impressions) and local seo (190 impressions).")
    assert check(right)[0]
    swapped_evidence = rec(evidence=[{"source": "keyword_research", "fact": "local seo: 497 impressions at position 11.6"},
                                     {"source": "crawl", "fact": "response_ms 75092"}])
    items, notes = check(swapped_evidence)
    assert len(items) == 1 and [e["source"] for e in items[0]["evidence"]] == ["crawl"] and any("evidence removed" in n for n in notes)


def test_site_wide_figures_of_another_page_are_not_given_to_this_page():
    items, notes = check(rec(problem="This page gets 497 impressions for local seo company but few clicks."))
    assert items == [] and any("attributed to this page" in n and HOME in n for n in notes)
    assert check(rec(problem="The homepage, not this page, gets 497 impressions for local seo company."))[0]


def test_ctr_written_as_a_percentage_is_accepted():
    ev = evidence()
    ev["search_console"]["queries"][0].update(clicks=1, ctr=0.0167)
    assert check(rec(evidence=[{"source": "search_console", "fact": "local seo services: CTR 1.67% on this page"}]), ev=ev)[0]


def test_assessment_with_swapped_figures_is_withheld():
    text, why = ar.check_assessment("Google shows the homepage for local seo with 497 impressions.", evidence(), CTX)
    assert text == "" and "local seo company" in why
    text, why = ar.check_assessment("This page has 6 impressions and no clicks.", evidence(), CTX)
    assert text and why is None


# ============================================================================ 3. forecasts
def test_unsupported_ctr_forecasts_are_removed_or_rejected():
    items, notes = check(rec(expected_impact={"level": "high", "outcome": "CTR could rise from 0% to 2‑4%.", "uncertainty": "Unknown."}))
    assert len(items) == 1 and items[0]["checks"]["forecast_removed"].startswith("CTR could rise")
    assert items[0]["expected_impact"]["outcome"] == "Not estimated." and any("forecast" in n for n in notes)
    items, notes = check(rec(why_it_matters="Fixing it could bring 25 more clicks a month."))
    assert items == [] and any("forecasts" in n for n in notes)
    items, notes = check(rec(why_it_matters="It will improve rankings for local searches."))
    assert items == [] and any("ranking improvement" in n for n in notes)
    items, notes = check(rec(priority_reason="Guaranteed #1 ranking."))
    assert items == [] and any("guarantee" in n for n in notes)


def test_page_copy_may_describe_the_business_services():
    r = rec(full_content="## Local SEO that helps you rank higher\n\nWe improve your local rankings with clear, honest work.")
    assert check(r)[0]


# ============================================================================ 4-5. terminology: TTFB is not a Core Web Vital
def perf(**over):
    return rec(**{"title": "Fix the slow server response", "category": "Website performance", "objective": "Cut the server response time.",
                  "problem": "The crawler measured a 75092 ms server response (TTFB) on this page.",
                  "evidence": [{"source": "crawl", "fact": "response_ms: 75092"}], "element": "Server", "current": "75092 ms response",
                  "proposed": "Enable full-page caching and find the slow server-side process.", "full_content": None,
                  "why_it_matters": "A slow TTFB delays LCP, one of the Core Web Vitals, and can make crawling slow.",
                  "steps": ["Enable full-page caching.", "Profile the PHP processes that take longest."], **over})


def test_ttfb_is_not_called_a_core_web_vital():
    assert check(perf())[0]  # TTFB delays LCP: correct
    for wrong in ("TTFB is a Core Web Vital, so Google penalises it.", "Core Web Vitals consider server response time.",
                  "Server response time (a Core Web Vital) is too slow.", "The Core Web Vitals (LCP, TTFB, CLS) are affected."):
        items, notes = check(perf(why_it_matters=wrong))
        assert items == [] and any("Core Web Vital" in n for n in notes), wrong
    assert check(perf(why_it_matters="TTFB is not a Core Web Vital, but a slow TTFB delays LCP."))[0]


def test_core_web_vitals_results_need_pagespeed_data():
    items, notes = check(perf(why_it_matters="The page fails Core Web Vitals."))
    assert items == [] and any("no PageSpeed data" in n for n in notes)
    ev = evidence(pagespeed={"strategy": "mobile", "measured": "2026-12-01", "data": {"lcp_s": 6.1}})
    assert check(perf(why_it_matters="The page fails Core Web Vitals."), ev=ev)[0]


# ============================================================================ 6. categories
def test_categories_are_normalised_or_rejected():
    assert check(rec(category="keyword optimization"))[0][0]["category"] == "Keyword optimisation"
    assert check(perf(category="Performance"))[0][0]["category"] == "Website performance"
    items, notes = check(rec(category="SEO stuff"))
    assert items == [] and any("not one of the allowed categories" in n for n in notes)


def test_unrelated_changes_in_one_recommendation_are_rejected():
    items, notes = check(perf(steps=["Enable full-page caching.", "Add a meta viewport tag for mobile."]))
    assert items == [] and any("also belong to On-page SEO" in n for n in notes)
    items, notes = check(perf(category="Technical SEO", steps=["Enable page caching.", "Add JSON-LD LocalBusiness schema."]))
    assert len(items) == 1  # Technical SEO may include structured data
    items, notes = check(rec(category="On-page SEO", element="Title tag", proposed="Local SEO Company for Small Businesses | Example Co",
                             steps=["Change the title.", "Add JSON-LD schema to the page."]))
    assert items == [] and any("Structured data" in n for n in notes)


# ============================================================================ 7-9. evidence, URLs, duplicates
def test_missing_fields_and_evidence_are_rejected():
    items, notes = check(rec(evidence=[]), rec(objective=""), rec(steps=[]))
    assert items == [] and any("no accurate evidence" in n for n in notes)
    assert any("missing objective" in n for n in notes) and any("missing steps" in n for n in notes)
    items, notes = check(rec(evidence=[{"source": "a blog", "fact": "Local SEO is important"}]))
    assert items == [] and any("unknown source" in n for n in notes)


def test_invalid_urls_are_rejected_and_bad_links_removed():
    items, notes = check(rec(url="https://other.example/page/"))
    assert items == [] and any("not in the evidence" in n for n in notes)
    links = [{"source_url": PAGE, "destination_url": CONTACT, "anchor_text": "contact our local SEO team", "sentence": "Ready? Contact our local SEO team."},
             {"source_url": PAGE, "destination_url": "https://other.example/", "anchor_text": "x", "sentence": "x"},
             {"source_url": PAGE, "destination_url": PAGE, "anchor_text": "self", "sentence": "self"}]
    [item], notes = check(rec(category="Internal linking", internal_links=links, steps=["Add the link in the closing paragraph."]))
    assert [lk["destination_url"] for lk in item["internal_links"]] == [CONTACT] and sum("outside the evidence" in n for n in notes) == 2


def test_duplicates_are_rejected():
    t1 = rec(category="On-page SEO", element="Title tag", proposed="Local SEO Company for Small Businesses | Example Co", steps=["Change the title."])
    t2 = rec(category="On-page SEO", title="Another title idea", element="Title tag", proposed="Local SEO Services | Example Co", steps=["Change the title."])
    items, notes = check(t1, t2)
    assert len(items) == 1 and any("second title change" in n for n in notes)
    ev = evidence(existing_recommendations=[{"title": "Target local SEO company searches on the service page", "status": "rejected", "source": "ai", "change": ""}])
    items, notes = check(rec(), ev=ev)
    assert items == [] and any("already applied, verified or rejected" in n for n in notes)


def test_generic_proposals_are_rejected():
    items, notes = check(rec(proposed="Add more content.", full_content=None))
    assert items == [] and any("generic instruction" in n for n in notes)


def test_invalid_json_structure_raises():
    for bad in (None, [], {"recommendations": "x"}, {"assessment": "x"}):
        try:
            ar.validate(bad, evidence(), CTX, HOME)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad!r}")


# ============================================================================ 15-16. budgets and compression
def test_provider_specific_budgets_and_overrides(client):
    with session_scope() as db:
        groq, gemini, anth = ar.budget_for(db, "groq"), ar.budget_for(db, "gemini"), ar.budget_for(db, "anthropic")
        assert (groq["tokens_per_minute"], groq["output_tokens"]) == (8000, 3500) and ar.max_recs(groq) == 3
        assert gemini["input_tokens"] > groq["input_tokens"] and ar.max_recs(gemini) == 6 and anth["output_tokens"] == 8000
        assert ar.input_limit(groq) == 3860 and ar.input_limit(gemini) == 16000
        set_setting(db, "ai_recommendations", {"pages": 3, "providers": {"groq": {"output_tokens": 3000}}})
        assert ar.budget_for(db, "groq")["output_tokens"] == 3000 and ar.budget_for(db, "groq")["pages"] == 3
        assert ar.budget_for(db, "gemini")["output_tokens"] == 8000  # the override is for Groq only
        db.query(Setting).filter(Setting.key == "ai_recommendations").delete()


def test_compression_keeps_search_data_and_does_not_change_the_evidence():
    ev = evidence()
    ev["page"]["text"] = "word " * 5000
    ev["internal_link_candidates"] = [{"url": f"https://example.com/p{i}/", "title": f"Page {i} " * 5, "h1": "x"} for i in range(40)]
    ev["page"]["internal_links_out"] = [{"url": f"https://example.com/o{i}/", "anchor": "a" * 30} for i in range(30)]
    before = copy.deepcopy(ev)
    budget = {**ar.DEFAULT_BUDGET}
    prompt = ar.fit(CTX, ev, budget)
    assert ev == before  # validation still sees the full evidence
    assert len(prompt) + len(ar.SYSTEM) <= ar.input_limit(budget) * ar.CHARS_PER_TOKEN
    data = json.loads(prompt.split("DATA:\n", 1)[1])
    assert data["search_console"]["queries"] == before["search_console"]["queries"] and data["keyword_research"] == before["keyword_research"]
    assert len(data["page"]["text"]) < len(before["page"]["text"]) and data["page"]["text_truncated"] is True
    # a measured ratio of more characters per token allows a longer prompt in the same token limit
    assert len(ar.fit(CTX, ev, budget, 4.4)) >= len(prompt)


# ============================================================================ provider behaviour in a run (fake provider)
def fake(answers: list, calls: list, prio=None, expand=None, used=None):
    async def complete(cfg, prompt, system=None, max_tokens=None, **_k):
        calls.append({"prompt": prompt, "max_tokens": max_tokens})
        usage.reset()
        if prompt.startswith(ar.PRIORITY_INSTRUCTION[:40]):
            ids = [r["id"] for r in json.loads(prompt.split("DATA:\n", 1)[1])["recommendations"]]
            return json.dumps(prio(ids) if prio else {"summary": "s", "order": [{"id": i, "priority": "medium", "score": 50, "reason": "r"} for i in ids]})
        if prompt.startswith(ar.EXPAND_INSTRUCTION[:40]):
            a = expand.pop(0)
            if isinstance(a, Exception):
                raise a
            return json.dumps(a)
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        if used:
            usage.record(*used)
        return a if isinstance(a, str) else json.dumps(a)
    return complete


def ok_answer(s, **over):
    return {"assessment": "The meta description has a grammar error.", "recommendations": [page_answer(s["page"], s["base"], **over)]}


def test_truncated_json_is_detected_and_retried_smaller(client, ai_site, monkeypatch):
    s, calls = ai_site, []
    cut = json.dumps(ok_answer(s))[:200] + "\n\n_(The answer was cut off by the output token limit.)_"
    complete_but_cut = json.dumps(ok_answer(s)) + "\n\n_(The answer was cut off by the output token limit.)_"
    monkeypatch.setattr(ai, "complete", fake([cut, ok_answer(s)], calls))
    job = _run(client, s)
    b = job["result"]["batches"][0]
    assert job["status"] == "completed" and b["tries"] == 2 and "cut off" in b["retries"][0]
    assert "at most 2 recommendations" in calls[1]["prompt"]
    calls.clear()
    monkeypatch.setattr(ai, "complete", fake([complete_but_cut, cut], calls))  # a cut-off answer is never used, even if it parses
    before = _ai_recs(s["sid"])
    job = _run(client, s)
    assert job["status"] == "failed" and "Invalid answer after a retry" in job["error"] and _ai_recs(s["sid"]) == before


def test_rate_limit_waits_once_then_retries(client, ai_site, monkeypatch):
    s, calls, waits = ai_site, [], []

    async def pause(sec):
        waits.append(sec)
    monkeypatch.setattr(ar, "_pause", pause)
    monkeypatch.setattr(ai, "complete", fake([AIRateLimitError("Groq is rate limiting requests.", 5), ok_answer(s)], calls))
    job = _run(client, s)
    assert job["status"] == "completed" and job["result"]["batches"][0]["tries"] == 2 and 6 in waits


def test_timeout_is_reported_as_a_timeout(client, ai_site, monkeypatch):
    s, calls = ai_site, []
    monkeypatch.setattr(ai, "complete", fake([AIUnavailableError("Could not reach Groq: ReadTimeout: ")], calls))
    job = _run(client, s)
    st = client.get(f"/api/sites/{s['sid']}/ai-recommendations/status", headers=s["h"]).json()["last_run"]
    assert job["status"] == "failed" and st["failed_batches"][0]["error_kind"] == "timeout" and "did not answer in time" in st["error"]


def test_daily_quota_stops_the_run_without_waiting(client, ai_site, monkeypatch):
    s, calls, waits = ai_site, [], []

    async def pause(sec):
        waits.append(sec)
    monkeypatch.setattr(ar, "_pause", pause)
    err = AIRateLimitError("Groq is rate limiting requests. (Rate limit reached on tokens per day (TPD): Limit 200000, Used 199000)", 30)
    monkeypatch.setattr(ai, "complete", fake([err], calls))
    job = _run(client, s, urls=[s["page"], s["base"] + "/contact/"])
    st = client.get(f"/api/sites/{s['sid']}/ai-recommendations/status", headers=s["h"]).json()["last_run"]
    assert job["status"] == "failed" and len(calls) == 1 and waits == []
    kinds = [b.get("error_kind") or b["status"] for b in st["batches"]]
    assert kinds == ["daily_quota", "skipped"] and "daily quota is used up" in st["batches"][1]["error"]


def test_validation_failure_gets_one_repair_try_with_reasons(client, ai_site, monkeypatch):
    s, calls = ai_site, []
    bad = ok_answer(s, why_it_matters="TTFB is a Core Web Vital.")
    monkeypatch.setattr(ai, "complete", fake([bad, ok_answer(s)], calls))
    job = _run(client, s)
    b = job["result"]["batches"][0]
    assert job["status"] == "completed" and b["tries"] == 2 and "Core Web Vital" in calls[1]["prompt"].split("rejected by the validator")[1]
    assert b["rejected_first"] and job["result"]["generated"] == 1


def test_measured_token_usage_is_compared_with_the_estimate(client, ai_site, monkeypatch):
    s, calls = ai_site, []
    monkeypatch.setattr(ai, "complete", fake([ok_answer(s)], calls, used=(1500, 900, "stop")))
    st = _run(client, s)["result"]
    t = st["batches"][0]["tokens"][0]
    assert t["actual_input"] == 1500 and t["actual_output"] == 900 and t["estimated_input"] > 0 and t["output_budget"] == 3500
    assert st["chars_per_token"] != ar.CHARS_PER_TOKEN and st["budget"]["provider"] == "groq"


# ============================================================================ 17-19. content, links, prioritisation
def content_rec(s, **over):
    return page_answer(s["page"], s["base"], **{"title": "Add a process section to the web design page", "category": "Content SEO",
                                                "objective": "Answer how the web design work is done.", "element": "New H2 after 'Our process'",
                                                "current": "Not present", "proposed": "A section describing the design process step by step.",
                                                "full_content": None, "internal_links": [], "steps": ["Add the section after 'Our process'."], **over})


def test_content_is_written_in_a_second_call_when_missing(client, ai_site, monkeypatch):
    s, calls = ai_site, []
    expand = [{"full_content": "## How we design your website\n\n" + "We plan, design, build and launch. " * 20 + "\n\n### FAQ\n**How long?** [CONFIRM: typical timeline]",
               "placement": "after 'Our process'"}]
    monkeypatch.setattr(ai, "complete", fake([{"assessment": "x", "recommendations": [content_rec(s)]}], calls, expand=expand))
    st = _run(client, s)["result"]
    assert st["expansions"][0]["status"] == "ok" and any(c["prompt"].startswith(ar.EXPAND_INSTRUCTION[:40]) for c in calls)
    [(_id, _t, _st, _src, details, _p, _f)] = _ai_recs(s["sid"])
    assert details["ai"]["full_content"].startswith("## How we design") and details["ai"]["checks"]["content_written_in_second_call"]


def test_expanded_content_with_wrong_claims_is_rejected(client, ai_site, monkeypatch):
    s, calls = ai_site, []
    expand = [{"full_content": "## Speed\n\nTTFB is a Core Web Vital and we fix it.", "placement": "end"}]
    monkeypatch.setattr(ai, "complete", fake([{"assessment": "x", "recommendations": [content_rec(s)]}], calls, expand=expand))
    st = _run(client, s)["result"]
    assert st["expansions"][0]["status"] == "rejected" and "Core Web Vital" in st["expansions"][0]["reason"]
    [(_id, _t, _st, _src, details, _p, _f)] = _ai_recs(s["sid"])
    assert details["ai"]["full_content"] is None  # nothing invented in its place


def test_prioritisation_keeps_why_now_and_dependencies_and_refuses_invented_figures(client, ai_site, monkeypatch):
    s, calls = ai_site, []
    two = {"assessment": "x", "recommendations": [page_answer(s["page"], s["base"]), content_rec(s, full_content="## Process\n\n" + "Plan and build. " * 40)]}

    def prio(ids):
        return {"summary": "Fix the snippet, then add the section.", "order": [
            {"id": ids[0], "priority": "high", "score": 80, "reason": "Visible error.", "why_now": "It is quick and visible.", "depends_on": []},
            {"id": ids[1], "priority": "medium", "score": 55, "reason": "Will bring 300 visits.", "why_now": "x", "depends_on": [ids[0], "r99"]}]}
    monkeypatch.setattr(ai, "complete", fake([two], calls, prio=prio))
    st = _run(client, s)["result"]
    assert st["prioritisation"]["status"] == "partial" and st["prioritisation"]["placed"] == 1 and st["prioritisation"]["refused"]
    recs = {r[1]: r for r in _ai_recs(s["sid"])}
    first = recs["Rewrite the meta description of the web design page"][4]["prioritisation"]
    assert first["why_now"] == "It is quick and visible." and first["score"] == 80
    assert recs["Add a process section to the web design page"][4]["prioritisation"] is None  # keeps the page analysis priority


# ============================================================================ 20-22. database safety, approval, compatibility
def test_preview_writes_nothing(client, ai_site, monkeypatch):
    s, calls = ai_site, []
    monkeypatch.setattr(ai, "complete", fake([ok_answer(s)], calls))
    with session_scope() as db:
        uid = db.get(Site, s["sid"]).owner_id
        counts = (db.query(Recommendation).count(), db.query(Setting).count(), db.query(OptChange).count())
    out = asyncio.run(ar.run(None, s["sid"], uid, urls=[s["page"]], persist=False))
    assert out["status"] == "preview" and out["generated"] == 1 and out["recommendations"][0]["category"] == "On-page SEO"
    with session_scope() as db:
        assert (db.query(Recommendation).count(), db.query(Setting).count(), db.query(OptChange).count()) == counts


def test_ai_recommendations_wait_for_human_approval(client, ai_site, monkeypatch):
    s, calls = ai_site, []
    with session_scope() as db:
        changes = db.query(OptChange).count()
    monkeypatch.setattr(ai, "complete", fake([ok_answer(s)], calls))
    _run(client, s)
    [(_id, _t, status, source, details, _p, _f)] = _ai_recs(s["sid"])
    assert status == "pending" and source == "ai"
    with session_scope() as db:
        assert db.query(OptChange).count() == changes  # nothing applied or queued for the website


def test_existing_recommendations_are_kept_and_old_ai_records_still_render(client, ai_site, monkeypatch):
    s, calls = ai_site, []
    with session_scope() as db:
        db.add(Recommendation(site_id=s["sid"], rule_id="ai:old", url=s["page"], source="ai", title="Older AI recommendation", severity="low",
                              category="seo", priority=10, impact="low", difficulty="easy", problem="p", why="w", fix="f",
                              details={"ai": {"element": "Title", "current": "a", "proposed": "b", "expected_impact": {"level": "low", "estimate": "e"}},
                                       "generated_by": "ai", "provider": "groq", "model": "m"}))
        others = db.query(Recommendation).filter(Recommendation.site_id == s["sid"], Recommendation.source != "ai").count()
    monkeypatch.setattr(ai, "complete", fake([ok_answer(s)], calls))
    _run(client, s)
    out = client.get(f"/api/sites/{s['sid']}/recommendations", headers=s["h"], params={"group": "ai_generated"}).json()
    titles = {i["title"]: i for i in out["items"]}
    assert "Older AI recommendation" in titles and titles["Older AI recommendation"]["ai_analysis"]["proposed"] == "b"
    new = titles["Rewrite the meta description of the web design page"]["ai_analysis"]
    assert new["category"] == "On-page SEO" and new["objective"] and new["expected_impact"]["uncertainty"]
    with session_scope() as db:
        assert db.query(Recommendation).filter(Recommendation.site_id == s["sid"], Recommendation.source != "ai").count() == others


# ============================================================================ 24. API validation
def test_run_endpoint_validates_its_input(client, ai_site):
    s = ai_site
    url = f"/api/sites/{s['sid']}/ai-recommendations/run"
    assert client.post(url, headers=s["h"], json={"urls": [f"https://x.example/{i}" for i in range(11)]}).status_code == 422
    assert client.post(url, headers=s["h"], json={"max_pages": 0}).status_code == 422
    assert client.post(url, headers=s["h"], json={"max_pages": 21}).status_code == 422


def test_status_reports_unavailable_sources(client, ai_site, monkeypatch):
    s, calls = ai_site, []
    monkeypatch.setattr(ai, "complete", fake([ok_answer(s)], calls))
    _run(client, s)
    last = client.get(f"/api/sites/{s['sid']}/ai-recommendations/status", headers=s["h"]).json()["last_run"]
    assert any(u.startswith("search_console") for u in last["unavailable_sources"]) and any(u.startswith("pagespeed") for u in last["unavailable_sources"])
    assert "unavailable_sources" in calls[0]["prompt"]


# ============================================================================ findings from the live Groq validation
def test_evidence_quoted_from_a_data_section_keeps_its_source():
    [item], notes = check(perf(evidence=[{"source": "issues_on_this_page", "fact": "Slow server response, severity high, response_ms 75092"}]))
    assert item["evidence"][0]["source"] == "audit" and item["evidence"][0]["kind"] == "measured" and notes == []


def test_technical_change_without_replacement_text_is_kept_with_its_steps():
    [item], notes = check(perf(proposed="", current="75092 ms response"))
    assert item["proposed"] == "" and len(item["technical_steps"]) == 2
    items, notes = check(perf(proposed="", steps=["Enable full-page caching."]))  # one vague step is not an implementation
    assert items == [] and any("missing proposed" in n for n in notes)
    items, notes = check(rec(category="On-page SEO", element="Title tag", proposed=""))  # a title change needs the new title
    assert items == [] and any("missing proposed" in n for n in notes)


def test_invented_business_facts_in_structured_data_are_flagged():
    schema = json.dumps({"@context": "https://schema.org", "@type": "LocalBusiness", "name": "Example Co", "url": PAGE,
                         "telephone": "[CONFIRM: phone]", "priceRange": "$$",
                         "openingHoursSpecification": [{"@type": "OpeningHoursSpecification", "dayOfWeek": ["Monday"], "opens": "09:00"}]})
    [item], _notes = check(rec(category="Structured data", element="JSON-LD in <head>", proposed=schema, full_content=None,
                               steps=["Add the JSON-LD block to the page head.", "Validate it with the Rich Results Test."]))
    facts = item["checks"]["facts_to_confirm"]
    assert "priceRange: $$" in facts and "opens: 09:00" in facts
    assert not any(f.startswith(("name:", "url:", "telephone:", "@type", "dayOfWeek")) for f in facts)


def test_title_and_meta_description_in_one_recommendation_are_rejected():
    both = rec(category="On-page SEO", element="title tag and meta description in <head>",
               proposed="Title: Local SEO Company | Example Co\nMeta description: Local SEO for small businesses.", steps=["Edit both tags."])
    items, notes = check(both)
    assert items == [] and any("several elements" in n for n in notes)


def test_position_words_do_not_turn_a_section_into_a_heading_change():
    assert ar.element_kind("New H2 section below the H1") is None and ar.element_kind("H1 heading") == "h1"
    assert ar.element_kinds("FAQ after the title and before the footer") == [] and ar.element_kind("Title tag") == "title"


def test_content_recommendation_may_carry_its_change_in_full_content():
    body = "## What a local SEO company does\n\n" + "We manage Google Business Profiles, citations and local content for small businesses. " * 4
    [item], _ = check(rec(category="Content SEO", proposed="", full_content=body))
    assert item["full_content"].startswith("## What a local SEO company does") and item["proposed"] == ""
    items, notes = check(rec(category="Content SEO", proposed="", full_content="## Short"))
    assert items == [] and any("missing proposed" in n for n in notes)
