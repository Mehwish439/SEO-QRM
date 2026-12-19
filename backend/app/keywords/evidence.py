"""Evidence layer for keyword research: metric states, service fit, confidence and a structured recommendation per keyword.

Derived when a report is served, from what the report already contains: stored job results are never rewritten, scores and
formulas are not changed, and nothing is fetched. Every metric carries one of six states so a missing value is never shown as 0:

* AVAILABLE    measured by a named source (Search Console, Google Ads) for this keyword
* ESTIMATED    calculated by this platform from observed evidence (difficulty, intent): not a measurement
* NO_DATA      the source worked but holds nothing for this keyword (absence of data, not a zero)
* NOT_CHECKED  the source could have been asked but was not, for this keyword (e.g. difficulty runs for the top keywords only)
* UNAVAILABLE  the source is not connected, failed, or does not exist among the free sources
* STALE        measured, but the data is older than the freshness limit for that source
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

AVAILABLE, UNAVAILABLE, NOT_CHECKED, NO_DATA, STALE, ESTIMATED = "AVAILABLE", "UNAVAILABLE", "NOT_CHECKED", "NO_DATA", "STALE", "ESTIMATED"
STATES = {
    AVAILABLE: "Measured by the named source for this keyword.",
    ESTIMATED: "Calculated by this platform from observed evidence. Not a measurement and not a Google metric.",
    NO_DATA: "The source was checked and has nothing for this keyword. This is not the same as zero.",
    NOT_CHECKED: "The source was not asked for this keyword.",
    UNAVAILABLE: "The source is not connected, failed, or no free source provides this metric.",
    STALE: "Measured, but older than the freshness limit for this source.",
}
GSC_STALE_DAYS = 10  # Search Console data lags about 2-3 days; a newest day older than this means syncing has stopped
ADS_STALE_DAYS = 35
COMMERCIAL = ("transactional", "commercial", "commercial_investigation", "local_commercial")
PRIORITY_GROUPS = [
    (1, "Matches a verified service"),
    (2, "Commercial or transactional intent"),
    (3, "Local service search"),
    (4, "Already has impressions but a weak position"),
    (5, "An existing page can be improved"),
    (6, "Supporting informational topic"),
    (7, "Genuine content gap (competitors cover it, you do not)"),
]


def metric(value, status: str, source: str | None, *, retrieved: str | None = None, confidence: str | None = None,
           explanation: str | None = None, method: str | None = None) -> dict:
    out = {"value": value if status in (AVAILABLE, ESTIMATED, STALE) else None, "status": status, "source": source, "retrieved": retrieved,
           "confidence": confidence, "explanation": explanation}
    if method:
        out["method"] = method
    return out


def _day(v) -> date | None:
    if not v:
        return None
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def context(report: dict, now: datetime | None = None) -> dict:
    """What the report says about each source, read once for all keywords."""
    ds = report.get("data_sources") or {}
    gsc = ds.get("search_console") or {}
    ads = ds.get("google_ads") or {}
    sr = ds.get("search_results") or {}
    rss = ds.get("google_trends_rss") or {}
    prof = ds.get("business_profile") or {}
    generated = _day(ds.get("generated_at")) or (now or datetime.now(UTC)).date()
    gsc_to = _day(gsc.get("to"))
    ads_day = _day(ads.get("retrieved_at"))
    return {
        "gsc_ok": bool(gsc.get("available", bool(gsc.get("queries")))),
        "gsc_reason": gsc.get("reason") or "Search Console data is not available for this project.",
        "gsc_period": f"{gsc.get('from')} to {gsc.get('to')}" if gsc.get("from") else None,
        "gsc_stale": bool(gsc_to and (generated - gsc_to) > timedelta(days=GSC_STALE_DAYS)),
        "gsc_to": gsc.get("to"),
        "ads_ok": ads.get("status") in ("ok", "cached"),
        "ads_reason": ads.get("reason") or "Google Ads is not set up.",
        "ads_retrieved": ads.get("retrieved_at"),
        "ads_stale": bool(ads_day and (generated - ads_day) > timedelta(days=ADS_STALE_DAYS)),
        "serp_provider": sr.get("provider") or "none",
        "serp_error": sr.get("error"),
        "serp_searches": sr.get("searches") or 0,
        "rss_ok": rss.get("status") == "available" or bool(rss.get("last_success_at")),  # a later failed refresh still leaves stored trends
        "rss_geo": rss.get("geo"),
        "rss_fetched": rss.get("last_success_at"),
        "verified_services": int(prof.get("verified_services") or 0),
        "competitors": len([x for x in report.get("competitors") or [] if isinstance(x, dict)]),
        "generated": generated.isoformat(),
    }


def _gsc_metrics(r: dict, c: dict) -> dict[str, dict]:
    g = r.get("gsc") or None
    src = "Google Search Console"
    if not c["gsc_ok"]:
        na = metric(None, UNAVAILABLE, src, explanation=c["gsc_reason"])
        return {k: dict(na) for k in ("impressions", "clicks", "ctr", "position")}
    if not g:
        nd = metric(None, NO_DATA, src, retrieved=c["gsc_to"],
                    explanation=f"No impressions recorded for this exact query in {c['gsc_period'] or 'the synced period'}. Google also leaves out "
                                "anonymised (rare) queries, so this is not proof of zero impressions.")
        return {k: dict(nd) for k in ("impressions", "clicks", "ctr", "position")}
    state = STALE if c["gsc_stale"] else AVAILABLE
    note = (f"Period {c['gsc_period']}." if c["gsc_period"] else "Synced Search Console period.") + (f" The newest synced day is {c['gsc_to']}: sync Search Console again for current data." if c["gsc_stale"] else "")
    imp, clicks = g.get("impressions"), g.get("clicks")
    ctr = round(clicks / imp, 4) if imp and clicks is not None else None
    return {
        "impressions": metric(imp, state, src, retrieved=c["gsc_to"], confidence="high", explanation=note),
        "clicks": metric(clicks, state, src, retrieved=c["gsc_to"], confidence="high", explanation=note),
        "ctr": metric(ctr, state if ctr is not None else NO_DATA, src, retrieved=c["gsc_to"], confidence="high" if ctr is not None else None,
                      explanation=note if ctr is not None else "No impressions, so CTR cannot be calculated."),
        "position": metric(g.get("position"), state if g.get("position") is not None else NO_DATA, src, retrieved=c["gsc_to"], confidence="high",
                           explanation=note + " Average position across the period, weighted by impressions."),
    }


def _volume(r: dict, c: dict) -> dict:
    if r.get("volume") is not None:
        state = STALE if c["ads_stale"] else AVAILABLE
        return metric(r["volume"], state, "Google Ads Keyword Planner", retrieved=c["ads_retrieved"], confidence="medium",
                      explanation="Google Ads rounds volumes into ranges; treat it as an order of magnitude.")
    if c["ads_ok"]:
        return metric(None, NO_DATA, "Google Ads Keyword Planner", retrieved=c["ads_retrieved"], explanation="Google Ads returned no volume for this keyword.")
    return metric(None, UNAVAILABLE, "Google Ads Keyword Planner",
                  explanation=f"{c['ads_reason']} No free source provides search volume; search results and Trends RSS are never used to invent it.")


def _difficulty(r: dict, c: dict) -> dict:
    d = r.get("difficulty_detail") or None
    method = "Calculated from the composition of the search results (relevance, dedicated pages, domain diversity, title/H1 targeting, "
    method += "large sites present, homepages, local competition). No backlink or domain-authority data."
    if r.get("difficulty") is not None and d:
        measured = [f for f in d.get("factors") or [] if f.get("points") is not None]
        conf = "medium" if len(measured) >= 6 else "low"
        return metric(r["difficulty"], ESTIMATED, "Search results sample (" + c["serp_provider"] + ")", retrieved=r.get("serp_retrieved"),
                      confidence=conf, method="Calculated estimate",
                      explanation=f"{d.get('level')} ({len(measured)} of {len(d.get('factors') or [])} factors measured). {method}")
    if d and d.get("status") == "insufficient_data":
        return metric(None, UNAVAILABLE, "Search results sample", method="Insufficient evidence", explanation=d.get("reason"))
    if c["serp_provider"] == "none" or c["serp_error"]:
        return metric(None, UNAVAILABLE, "Search results", method="Insufficient evidence",
                      explanation=f"Search results were not available ({c['serp_error'] or 'no provider configured'}).")
    return metric(None, NOT_CHECKED, "Search results sample", method="Insufficient evidence",
                  explanation="Difficulty is calculated for the top keywords of each run only; this keyword was not checked.")


def _competition(r: dict, c: dict) -> dict:
    rivals = r.get("competitor_pages") or {}
    if rivals:
        return metric(len(rivals), AVAILABLE, "Search results sample + verified competitors", confidence="medium",
                      explanation=f"{len(rivals)} verified direct competitor(s) appear in the search results for this keyword: "
                                  + ", ".join(sorted(rivals)[:5]) + ". Directories and marketplaces are never counted as competitors.")
    if c["serp_provider"] == "none" or c["serp_error"]:
        return metric(None, UNAVAILABLE, "Search results", explanation="Search results were not available, so competitors could not be observed.")
    if not c["competitors"]:
        return metric(None, NO_DATA, "Verified competitors",
                      explanation="This project has no verified direct competitors yet, so competitor presence cannot be judged.")
    if r.get("difficulty_detail") or "search results" in " ".join(r.get("sources") or []).lower():
        return metric(0, AVAILABLE, "Search results sample + verified competitors", confidence="low",
                      explanation="None of your verified competitors appeared in the search results sampled for this keyword.")
    return metric(None, NOT_CHECKED, "Search results sample", explanation="This keyword was not searched in this run.")


def _trend(r: dict, c: dict) -> dict:
    t = r.get("trend_evidence")
    src = "Google Trends - Trending Now RSS"
    if t:
        return metric(t.get("term"), AVAILABLE, src, retrieved=t.get("published"), confidence=t.get("confidence"),
                      explanation=f"Matches a currently trending search in {t.get('geo')} ({t.get('method')}). {t.get('why') or ''} "
                                  "The RSS feed has no interest score or volume for keywords.")
    if c["rss_ok"]:
        return metric(None, NO_DATA, src, retrieved=c["rss_fetched"],
                      explanation="Not among the relevant trending searches in the feed. The feed lists daily trends only; it has no data for ordinary keywords.")
    return metric(None, UNAVAILABLE, src, explanation="The Trending Now RSS feed was not available for this run.")


def _intent(r: dict) -> dict:
    by = r.get("intent_by") or "rules"
    conf = "low" if r.get("intent_uncertain") else ("medium" if "search results" in by or "AI" in by else "low")
    return metric(r.get("intent_label") or r.get("intent"), ESTIMATED, by, confidence=conf, method="Classified",
                  explanation=(r.get("intent_detail") or {}).get("explanation"))


def service_fit(r: dict, c: dict) -> dict:
    """Whether the business offers what the keyword asks for. Keywords for services it does not provide are never recommended."""
    if r.get("off_topic"):
        return {"status": "not_offered", "service": None,
                "explanation": "Not about this business (low overlap with its verified services and pages). Shown only because Search Console recorded it."}
    if r.get("service_match"):
        return {"status": "verified_service", "service": r["service_match"], "explanation": f"Matches the verified service “{r['service_match']}”."}
    if r.get("brand"):
        return {"status": "brand", "service": None, "explanation": "A search for your brand."}
    if c["verified_services"] and (r.get("intent_class") in COMMERCIAL or r.get("intent") in COMMERCIAL or r.get("local")):
        return {"status": "not_verified", "service": None,
                "explanation": "Asks for a service that is not among the verified services in your Business Profile. "
                               "Confirm you offer it (add it to the profile) before targeting it."}
    if not c["verified_services"]:
        return {"status": "unverified_profile", "service": None,
                "explanation": "The Business Profile has no verified services yet, so the fit could not be confirmed."}
    return {"status": "related", "service": None, "explanation": "Related to your verified services and pages (supporting topic)."}


def _groups(r: dict, fit: dict) -> list[int]:
    if fit["status"] in ("not_offered", "not_verified"):
        return []
    g = r.get("gsc") or {}
    out = []
    if fit["status"] == "verified_service":
        out.append(1)
    if r.get("intent_class") in COMMERCIAL or r.get("intent") in ("transactional", "commercial"):
        out.append(2)
    if r.get("local") and fit["status"] == "verified_service":
        out.append(3)
    if g.get("impressions") and (g.get("position") or 0) > 10:
        out.append(4)
    if (r.get("mapping") or {}).get("decision") == "improve":
        out.append(5)
    if r.get("intent_class") == "informational" or r.get("intent") == "informational":
        out.append(6)
    if r.get("gap"):
        out.append(7)
    return out


def confidence(fit: dict, m: dict) -> str:
    if fit["status"] in ("not_offered", "not_verified"):
        return "not_applicable"
    demand = m["search_volume"]["status"] in (AVAILABLE, STALE) or m["impressions"]["status"] in (AVAILABLE, STALE)
    sure_intent = m["intent"]["confidence"] != "low"
    if fit["status"] == "verified_service" and demand and sure_intent:
        return "high"
    if fit["status"] in ("verified_service", "related", "brand") and (demand or m["difficulty"]["status"] == ESTIMATED or sure_intent):
        return "medium"
    return "low"


def _demand(m: dict) -> str:
    if m["impressions"]["status"] in (AVAILABLE, STALE):
        return f"Measured: {int(m['impressions']['value'] or 0)} impressions in Search Console ({m['impressions']['explanation'].split('.')[0].lower()})."
    if m["search_volume"]["status"] in (AVAILABLE, STALE):
        return f"Measured: about {m['search_volume']['value']} searches a month (Google Ads)."
    return "Not measured: no Search Console impressions for this query and no search-volume source. Demand is unknown, not zero."


def recommendation(r: dict, m: dict, fit: dict, conf: str) -> dict:
    groups = _groups(r, fit)
    mp = r.get("mapping") or {}
    evidence = []
    if fit["service"]:
        evidence.append(f"Business Profile: verified service “{fit['service']}”")
    if m["impressions"]["status"] in (AVAILABLE, STALE):
        evidence.append(f"Search Console: {int(m['impressions']['value'] or 0)} impressions, position {m['position']['value']}")
    if m["competition"]["status"] == AVAILABLE and m["competition"]["value"]:
        evidence.append(f"Search results: {m['competition']['value']} verified competitor(s) rank")
    if m["difficulty"]["status"] == ESTIMATED:
        evidence.append(f"Difficulty estimate {m['difficulty']['value']} ({m['difficulty']['confidence']} confidence)")
    if m["trend"]["status"] == AVAILABLE:
        evidence.append(f"Trending now: “{m['trend']['value']}”")
    if fit["status"] == "not_offered":
        action = "Do not target: not a service this business provides"
    elif fit["status"] == "not_verified":
        action = "Confirm the service first: not in your verified services"
    else:
        action = r.get("action") or "Monitor Keyword"
    return {
        "target_keyword": r.get("keyword"), "intent": m["intent"]["value"], "service": fit["service"], "service_fit": fit["status"],
        "location": r.get("location_name") if r.get("local") else None,
        "evidence": evidence, "page_coverage": {"url": r.get("target_url"), "decision": mp.get("decision"), "reason": mp.get("reason")},
        "demand": _demand(m), "competition": m["competition"]["explanation"] if m["competition"]["status"] != NOT_CHECKED else m["difficulty"]["explanation"],
        "opportunity": "; ".join((r.get("why") or [])[:3]) or None, "action": action, "confidence": conf,
        "priority_groups": [{"rank": g, "label": dict(PRIORITY_GROUPS)[g]} for g in groups],
        "recommended": bool(groups) and conf != "not_applicable",
    }


def keyword_evidence(r: dict, c: dict) -> dict:
    gm = _gsc_metrics(r, c)
    m = {"search_volume": _volume(r, c), **gm, "difficulty": _difficulty(r, c), "competition": _competition(r, c), "trend": _trend(r, c),
         "intent": _intent(r)}
    fit = service_fit(r, c)
    conf = confidence(fit, m)
    return {"metrics": m, "service_fit": fit, "confidence": conf, "recommendation": recommendation(r, m, fit, conf)}


def _order_key(row: dict) -> tuple:
    rec = row["recommendation"]
    ranks = [g["rank"] for g in rec["priority_groups"]] or [99]
    return (not rec["recommended"], min(ranks), -len(ranks), {"high": 0, "medium": 1, "low": 2}.get(rec["confidence"], 3), -(row.get("score") or 0))


def enrich(report: dict, now: datetime | None = None) -> dict:
    """A copy of the report with ``metrics``, ``service_fit``, ``confidence`` and ``recommendation`` on every keyword, plus the
    recommended order. The stored report is not modified."""
    if not isinstance(report, dict) or not isinstance(report.get("keywords"), list):
        return report
    c = context(report, now)
    rows = []
    for r in report["keywords"]:
        if isinstance(r, dict):
            rows.append({**r, **keyword_evidence(r, c)})
    ordered = sorted(rows, key=_order_key)
    from .insights import stat_states

    return {**report, "keywords": rows, "metric_states": STATES, "stat_states": report.get("stat_states") or stat_states(report), "priority_groups": [{"rank": g, "label": lbl} for g, lbl in PRIORITY_GROUPS],
            "recommended_order": [r["keyword"] for r in ordered if r["recommendation"]["recommended"]][:50],
            "rejected_keywords": [{"keyword": r["keyword"], "reason": r["service_fit"]["explanation"]} for r in rows
                                  if r["service_fit"]["status"] in ("not_offered", "not_verified")][:100],
            "evidence_note": "Metric states, confidence and the recommended order are derived from this report's own data when it is shown; "
                             "scores and stored results are unchanged."}
