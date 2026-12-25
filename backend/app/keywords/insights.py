"""Report-level analysis on top of the keyword rows of a research run: keyword types, gap analysis, competitor page
comparison, key statistics, data provenance and the executive summary.

Rules: every number comes from a measured source (Google Ads, Search Console, fetched pages, search-result sample) or is
calculated from them; nothing is invented. AI only words the summary from a fact sheet built here, and any sentence with a
number that is not in that fact sheet is removed."""
from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime

from ..ai_providers.errors import AIRateLimitError
from ..integrations import trends
from . import research

QUESTION = re.compile(r"^(how|what|why|when|where|which|who|can|do|does|is|are|should)\b")
LOW_CTR_IMPRESSIONS, LOW_CTR = 50, 0.02
PAID = re.compile(r"\b(campaigns?|ad spend|budget|launch (google )?ads|run (google )?ads|set up a google ads account|bid on)\b", re.I)
RATE_WAIT = 20  # seconds to wait once when the AI provider rate-limits the summary


def _ctr(g: dict | None) -> float | None:
    return round(g["clicks"] / g["impressions"], 4) if g and g.get("impressions") else None


def keyword_types(r: dict) -> list[str]:
    """Primary / secondary / long-tail, plus local, branded, question and the intent group."""
    out = [r["tier"]] if r.get("tier") else []
    if r.get("local"):
        out.append("local")
    if r.get("brand"):
        out.append("branded")
    if QUESTION.match(r["keyword"]):
        out.append("question")
    out.append(r.get("intent") or "informational")
    return out


def enrich_rows(rows: list[dict], location: dict) -> None:
    """Per-keyword fields shown in the table. Missing values stay None (shown as "Not available")."""
    for r in rows:
        g = r.get("gsc") or {}
        r["types"] = keyword_types(r)
        r["country"], r["location_name"] = location.get("country", "us").upper(), location.get("short") or location.get("name")
        r["impressions"], r["clicks"], r["position"], r["ctr"] = g.get("impressions"), g.get("clicks"), g.get("position"), _ctr(g)
        r["trend_score"] = None  # Google Trends relative interest: provider not available (see data_sources.google_trends)
        r["score_inputs"] = {"search_volume": r.get("volume") is not None, "search_console": bool(g),
                             "difficulty": r.get("difficulty") is not None, "trend": r.get("trend") is not None,
                             "competitors": bool(r.get("competitor_pages"))}


def enrich_clusters(clusters: list[dict], rows: dict[str, dict]) -> None:
    for c in clusters:
        members = [rows[k] for k in c["keywords"] if k in rows]
        c["primary"] = c["head"]
        c["secondary"] = [r["keyword"] for r in members if r["keyword"] != c["head"] and r.get("tier") != "long-tail"][:10]
        c["long_tail"] = [r["keyword"] for r in members if r["keyword"] != c["head"] and r.get("tier") == "long-tail"][:10]
        c["questions"] = [r["keyword"] for r in members if QUESTION.match(r["keyword"])][:8]
        c["page_type"] = ("Blog article / guide" if c["main_intent"] == "informational" else
                          "Home or about page" if c["main_intent"] == "navigational" else "Service landing page")
        c["target_url"] = c.get("matching_page") or f"New page for “{c['head']}”"
        c["opportunity"] = c["score"]
        pages = {r.get("target_url") for r in members if r.get("target_url")}
        c["one_page"] = len({r["intent"] for r in members}) == 1
        c["page_note"] = ("One page can target all of these keywords (same intent)." if c["one_page"] else
                          "Mixed intent: keep informational questions on a separate article and link it to the service page.")
        if len(pages) > 1:
            c["page_note"] += f" Today {len(pages)} of your pages match keywords in this topic; choose one as the main page."


# ----------------------------------------------------------------------------- gap analysis
def gap_analysis(rows: list[dict], competitors: list[dict]) -> list[dict]:
    best: dict[str, tuple[int, str]] = {}  # keyword -> best observed competitor position, domain
    for c in competitors:
        for p in c.get("ranking_pages") or []:
            q = p["query"]
            if q not in best or p["position"] < best[q][0]:
                best[q] = (p["position"], c["domain"])
    gaps = []

    def add(r: dict, kind: str, detail: str, action: str, priority: str, evidence: str, page: str | None = None) -> None:
        gaps.append({"keyword": r["keyword"], "type": kind, "detail": detail, "action": action, "priority": priority, "evidence": evidence,
                     "our_page": page or r.get("target_url"), "our_position": (r.get("gsc") or {}).get("position"),
                     "competitors": sorted(r.get("competitor_pages") or {}), "cluster": r.get("cluster")})

    for r in rows:
        if r.get("off_topic") or r.get("brand"):
            continue
        g = r.get("gsc") or {}
        ctr = _ctr(g)
        pos = g.get("position")
        demand = bool(r.get("volume")) or bool(g.get("impressions"))
        rivals = r.get("competitor_pages") or {}
        if rivals and not g:
            if r.get("target_url"):
                add(r, "Competitor appears, you don't", f"{', '.join(sorted(rivals)[:3])} appear in the search results; your page {r['target_url']} "
                    "matches the topic but has no Search Console impressions for it.", "Improve search intent alignment", "High" if demand else "Medium",
                    "Search-result sample (observed); Google Search Console")
            else:
                add(r, "Competitor appears, you don't", f"{', '.join(sorted(rivals)[:3])} appear in the search results and you have no matching page.",
                    "Create a new page", "High" if demand else "Medium", "Search-result sample (observed); your crawl")
        if pos is not None and r["keyword"] in best and best[r["keyword"]][0] < pos:
            add(r, "Weaker position", f"Your average position is {pos}; {best[r['keyword']][1]} was seen at position {best[r['keyword']][0]}.",
                "Improve an existing page", "High" if pos <= 20 else "Medium", "Google Search Console; search-result sample")
        if ctr is not None and g["impressions"] >= LOW_CTR_IMPRESSIONS and ctr < LOW_CTR:
            add(r, "Impressions but few clicks", f"{g['impressions']} impressions, {g['clicks']} clicks (CTR {ctr:.1%}) at position {pos}.",
                "Improve title and meta description", "High", "Google Search Console")
        elif pos is not None and 8 <= pos <= 20 and g.get("impressions", 0) >= 10:
            add(r, "Ranking potential", f"Position {pos} with {g['impressions']} impressions: close to page one.",
                "Expand existing content", "Medium", "Google Search Console")
        shared = r.get("gsc_pages") or []
        if len(shared) >= 2:  # measured: several of your pages get impressions for the same search
            add(r, "Pages competing for the same keyword", f"{len(shared)} of your pages get impressions for this search: "
                + ", ".join(f"{x['page']} ({x['impressions']})" for x in shared[:3]),
                "Improve search intent alignment: choose one main page and link the others to it", "Medium", "Google Search Console (query + page)",
                shared[0]["page"])
        if r.get("action") == "Create New Landing Page" and demand:
            add(r, "Missing landing page", "Measured demand and no page on your site that targets it.", "Create a new page", "High",
                "Google Ads / Search Console demand; your crawl")
        elif r.get("action") == "Create Blog Article" and demand:
            add(r, "Missing supporting content", "Informational searches with measured demand and no article that answers them.",
                "Build supporting articles", "Medium", "Google Ads / Search Console demand; your crawl")
    order = {"High": 0, "Medium": 1, "Low": 2}
    weight = {r["keyword"]: ((r.get("volume") or 0) + ((r.get("gsc") or {}).get("impressions") or 0), r.get("score", 0)) for r in rows}
    gaps.sort(key=lambda x: (order[x["priority"]], -weight[x["keyword"]][0], -weight[x["keyword"]][1], x["keyword"]))
    return gaps


# ----------------------------------------------------------------------------- competitor page comparison
def _heads(doc: dict) -> list[str]:
    return [h["text"].strip() for h in doc.get("headings") or [] if h.get("level") in (2, 3) and 3 <= len(h.get("text", "").strip()) <= 90]


def competitor_comparison(competitors: list[dict], rows: dict[str, dict], fetched: dict[str, dict], our_pages: dict[str, dict]) -> list[dict]:
    """One row per competitor ranking page (observed in the search-result sample)."""
    out = []
    for c in competitors:
        for p in (c.get("ranking_pages") or [])[:5]:
            r = rows.get(p["query"]) or {}
            doc = fetched.get(p["url"]) or {}
            ours = our_pages.get(r.get("target_url") or "") or {}
            theirs_words = doc.get("word_count") if doc.get("status") == 200 else None
            our_text = (ours.get("text") or "").lower()
            missing = [h for h in _heads(doc) if our_text and not all(t in our_text for t in research.content_tokens(h)[:3])][:4]
            if not r.get("target_url"):
                gap, action = "You have no page for this search.", "Create a new page"
            elif theirs_words is None:
                gap, action = "Their page could not be fetched, so coverage was not compared.", "Improve search intent alignment"
            elif missing:
                gap, action = "Topics on their page that yours does not mention: " + "; ".join(missing), "Add relevant headings"
            elif ours.get("word_count") and theirs_words > 1.5 * ours["word_count"]:
                gap, action = f"Their page is longer ({theirs_words} vs {ours['word_count']} words).", "Expand existing content"
            else:
                gap, action = "No clear content gap found.", "Monitor without changes"
            out.append({"competitor": c["domain"], "page": p["url"], "position": p["position"], "keyword": p["query"],
                        "topic": doc.get("title") or p.get("title") or "", "intent": r.get("intent"),
                        "coverage": {"words": theirs_words, "headings": len(_heads(doc)) if theirs_words is not None else None},
                        "our_page": r.get("target_url"), "our_words": ours.get("word_count"), "content_gap": gap, "action": action,
                        "evidence": "Position and title observed in the search-result sample; words and headings from fetching their page."
                                    if theirs_words is not None else "Position and title observed in the search-result sample."})
    return out


def page_key(url: str) -> str:
    """One competitor page, however the search engine wrote its address: lower-case host without "www.", no fragment, no trailing
    slash. ``https://www.rival.com/seo/`` and ``https://rival.com/seo`` are the same page; ``/seo/`` and ``/web-design/`` are not."""
    from urllib.parse import urlsplit

    u = urlsplit((url or "").strip())
    host = (u.hostname or "").lower().removeprefix("www.")
    path = re.sub(r"/{2,}", "/", u.path or "/").rstrip("/") or "/"
    return f"{host}{path}" + (f"?{u.query}" if u.query else "")


def group_by_competitor(rows: list[dict]) -> list[dict]:
    """The page-level comparison rows grouped for the overview: each competitor business once (by its registrable domain, never by a
    similar name), its service pages under it (each page once, with every search it was seen for and that search's own analysis).
    The page-level rows themselves are not changed or dropped."""
    from urllib.parse import urlsplit

    from ..crawler.urls import registrable_domain

    groups: dict[str, dict] = {}
    for r in rows:
        dom = registrable_domain(urlsplit(r.get("page") or "").hostname or "") or str(r.get("competitor") or "").lower()
        g = groups.setdefault(dom, {"competitor": dom, "pages": {}, "searches": set()})
        pk = page_key(r.get("page") or "")
        pg = g["pages"].setdefault(pk, {"page": r.get("page"), "topic": r.get("topic"), "coverage": r.get("coverage"), "searches": []})
        if (pg.get("coverage") or {}).get("words") is None and (r.get("coverage") or {}).get("words") is not None:
            pg["coverage"] = r["coverage"]  # the fetched analysis, when one of the rows for this page has it
        pg["searches"].append({k: r.get(k) for k in ("keyword", "position", "intent", "our_page", "our_words", "content_gap", "action", "evidence")})
        g["searches"].add(r.get("keyword"))
    out = []
    for g in groups.values():
        pages = sorted(g["pages"].values(), key=lambda p: min((s["position"] or 99) for s in p["searches"]))
        out.append({"competitor": g["competitor"], "pages": pages, "page_count": len(pages), "search_count": len(g["searches"] - {None}),
                    "best_position": min(((s["position"] or 99) for p in pages for s in p["searches"]), default=None)})
    return sorted(out, key=lambda g: (g["best_position"] or 99, g["competitor"]))


# ----------------------------------------------------------------------------- statistics and provenance
def key_stats(rows: list[dict], competitors: list[dict], gaps: list[dict]) -> dict:
    kws = [r for r in rows if not r.get("off_topic")]
    with_vol = sum(r.get("volume") is not None for r in kws)
    return {"total_keywords": len(kws), "primary": sum(r.get("tier") == "primary" for r in kws),
            "long_tail": sum(r.get("tier") == "long-tail" for r in kws), "local": sum(bool(r.get("local")) for r in kws),
            "commercial": sum(r.get("intent") in ("commercial", "transactional") for r in kws),
            "rising": sum(r.get("trend") == "rising" for r in kws),
            "declining": sum(r.get("trend") == "declining" or bool(r.get("declining")) for r in kws),
            "with_volume": with_vol, "missing_volume": len(kws) - with_vol, "competitors_analyzed": len(competitors),
            "content_gaps": len(gaps), "high_priority": sum(r.get("priority") == "High" for r in kws)}


def provenance(data_sources: dict, location: dict, language: dict, gsc_range: tuple | None) -> list[dict]:
    t = data_sources.get("google_trends") or trends.status()
    ads = data_sources.get("google_ads") or {}
    ads_ok = ads.get("status") in ("ok", "cached")
    loc, lang = location.get("name", ""), language.get("name", "")
    ads_row = {"provider": "Google Ads API (Keyword Planner)", "kind": "actual" if ads_ok else "unavailable", "retrieved_at": ads.get("retrieved_at"),
               "location": loc, "language": lang, "date_range": "last 12 months" if ads_ok else None,
               "limitation": None if ads_ok else (ads.get("reason") or "Google Ads is not set up.")}
    rng = f"{gsc_range[0]} to {gsc_range[1]}" if gsc_range and gsc_range[0] else None
    sc = data_sources.get("search_results") or {}
    return [
        {"metric": "Monthly searches, 12-month history", **ads_row, "note": "Google rounds and groups volumes."},
        {"metric": "Competition, competition index", **ads_row, "note": "Advertiser (PPC) competition. Not SEO difficulty."},
        {"metric": "Top-of-page bid low / high (CPC estimate)", **ads_row, "note": "What advertisers bid. Not an organic ranking metric."},
        {"metric": "Trend (rising / stable / declining / seasonal)", **ads_row, "kind": "calculated" if ads_ok else "unavailable",
         "note": "Calculated from the Google Ads 12-month history."},
        {"metric": "Google Trends interest (0-100)", "provider": t["provider"], "kind": "actual" if t.get("interest_available") else "unavailable",
         "retrieved_at": t.get("last_success_at"), "location": loc, "language": lang, "date_range": "last 12 months" if t.get("interest_available") else None,
         "limitation": None if t.get("interest_available") else t["reason"], "note": "Relative interest, never search volume."},
        *([{"metric": "Trending searches (approximate traffic band)", "provider": t["provider"], "kind": "actual", "retrieved_at": t.get("last_success_at"),
            "location": loc, "language": lang, "date_range": "last 24 hours", "limitation": None,
            "note": "What is trending in the country now (e.g. 500+). Not search volume."}] if t.get("method") == "rss" and t.get("configured") else []),
        {"metric": "Impressions, clicks, CTR, position", "provider": "Google Search Console", "kind": "actual" if rng else "unavailable",
         "retrieved_at": None, "location": "all locations (your site)", "language": "", "date_range": rng,
         "limitation": None if rng else "No Search Console data for this site.", "note": "Your own site only. Not total market searches."},
        {"metric": "SEO difficulty", "provider": f"Search results ({sc.get('provider', 'none')}) + fetched pages", "kind": "estimated" if not sc.get("error") else "unavailable",
         "retrieved_at": data_sources.get("generated_at"), "location": loc, "language": lang, "date_range": None,
         "limitation": sc.get("error") or "Top 30 keywords only. No backlink data.", "note": "Organic estimate. Never uses Google Ads competition."},
        {"metric": "Opportunity score", "provider": "QRM (rules)", "kind": "calculated", "retrieved_at": data_sources.get("generated_at"), "location": loc,
         "language": lang, "date_range": None, "limitation": "Missing inputs add nothing; see “Why this score” per keyword.", "note": ""},
        {"metric": "Search intent", "provider": "AI (configured provider) or rules", "kind": "AI-inferred", "retrieved_at": data_sources.get("generated_at"),
         "location": "", "language": lang, "date_range": None, "limitation": None, "note": "Labelled AI or rules per keyword."},
        {"metric": "Competitor rankings", "provider": f"Search-result sample ({sc.get('provider', 'none')})", "kind": "actual" if not sc.get("error") else "unavailable",
         "retrieved_at": data_sources.get("generated_at"), "location": loc, "language": lang, "date_range": None,
         "limitation": sc.get("error") or "Positions in a sample of searches. Not their traffic or keyword volume.", "note": "Observed."},
    ]


# ----------------------------------------------------------------------------- executive summary
def _kw(r: dict) -> dict:
    g = r.get("gsc") or {}
    return {k: v for k, v in {"keyword": r["keyword"], "intent": r.get("intent"), "type": r.get("tier"), "local": r.get("local") or None,
                              "monthly_searches": r.get("volume"), "trend": r.get("trend"), "impressions": g.get("impressions"),
                              "clicks": g.get("clicks"), "position": g.get("position"), "page": r.get("target_url"),
                              "action": r.get("action"), "priority": r.get("priority")}.items() if v is not None}


def fact_sheet(report: dict) -> dict:
    rows = [r for r in report.get("keywords", []) if not r.get("off_topic")]
    top = sorted(rows, key=lambda r: -r.get("score", 0))
    g = lambda r: r.get("gsc") or {}  # noqa: E731
    ds = report.get("data_sources") or {}
    by = {r["keyword"]: r for r in report.get("keywords", [])}
    return {
        "website": report.get("site_url"), "location": (report.get("location") or {}).get("name"),
        "business": (report.get("profile") or {}).get("niche"), "services": report.get("services", [])[:10],
        "stats": report.get("stats"),
        "top_keywords": [_kw(r) for r in top[:10]],  # full detail here; the lists below are names only (kept small for free AI tiers)
        "long_tail_with_demand": [r["keyword"] for r in top if r.get("tier") == "long-tail" and (r.get("volume") or g(r).get("impressions"))][:6],
        "commercial": [r["keyword"] for r in top if r.get("intent") in ("commercial", "transactional")][:8],
        "local": [r["keyword"] for r in top if r.get("local")][:8],
        "rising": [r["keyword"] for r in rows if r.get("trend") == "rising"][:6],
        "declining": [r["keyword"] for r in rows if r.get("trend") == "declining" or r.get("declining")][:6],
        "low_ctr": [_kw(r) for r in sorted(rows, key=lambda r: -(g(r).get("impressions") or 0))
                    if (_ctr(g(r)) is not None and g(r)["impressions"] >= LOW_CTR_IMPRESSIONS and _ctr(g(r)) < LOW_CTR)][:5],
        "clusters": [{k: v for k, v in {"topic": c["label"], "priority": c["priority"], "keywords": c["size"], "page": c.get("matching_page"),
                                        "action": c["action"], "monthly_searches": c.get("total_volume"), "impressions": c.get("impressions")}.items() if v is not None}
                     for c in report.get("clusters", [])[:6]],
        "competitors": [{"name": c["name"], "domain": c["domain"], "type": c["type"], "services_in_common": c["services_in_common"][:4],
                         "seen_in_searches": c["visibility"]["searches_seen"], "of_searches": c["visibility"]["searches_checked"],
                         "average_position": c["visibility"]["average_position"],
                         "searches_where_they_appear_and_your_site_has_no_impressions": [k for k in c.get("overlapping_keywords", [])
                                                            if not (by.get(k) or {}).get("gsc")][:4]}
                        for c in report.get("competitors", [])[:5]],
        "gaps": [{k: x[k] for k in ("keyword", "type", "action", "priority", "our_page") if x[k]} for x in report.get("gaps", [])[:10]],
        "data": {"google_ads": (ds.get("google_ads") or {}).get("status"), "search_results_error": (ds.get("search_results") or {}).get("error"),
                 "search_console_queries": (ds.get("search_console") or {}).get("queries"), "google_trends": "not available",
                 "note": "google_ads is the Keyword Planner data connection in QRM (search volumes), not an advertising account."},
    }


def limitations(report: dict) -> list[str]:
    ds = report.get("data_sources") or {}
    out = []
    ads = ds.get("google_ads") or {}
    if ads.get("status") not in ("ok", "cached"):
        out.append("No Google Ads data: monthly searches, competition and bids are “Not available”. " + (ads.get("reason") or ""))
    if (ds.get("search_results") or {}).get("error"):
        out.append(f"Search results were unavailable ({ds['search_results']['error']}): competitors and SEO difficulty are limited.")
    if not (ds.get("search_console") or {}).get("queries"):
        out.append("No Search Console data: impressions, clicks, CTR and positions are not available.")
    out.append("Google Trends interest is not available: Google's official Trends API is in a closed alpha.")
    out.append("Competitor insights come from public pages and a sample of searches, never from their analytics or exact keyword volumes.")
    return [x.strip() for x in out]


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}


def _supported(text: str, facts: str) -> str:
    """Drop sentences whose numbers do not appear in the fact sheet (AI must not invent figures)."""
    known = _numbers(facts)
    return " ".join(s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if _numbers(s) <= known).strip()


def _texts(v, facts: str, limit: int = 6) -> list[str]:
    return [t for t in (_supported(str(x), facts) for x in (v or [])[:limit] if isinstance(x, (str, int, float))) if t]


def rule_summary(report: dict) -> dict:
    """Summary without AI: the factual sections, built only from the data. It contains no recommendations: those are only written
    by AI (here, or in AI Recommendations), never from templates."""
    f = fact_sheet(report)
    s = report.get("stats") or {}
    names = lambda xs: [x["keyword"] for x in xs]  # noqa: E731
    top = names(f["top_keywords"][:5])
    para = (f"The research found {s.get('total_keywords', 0)} relevant keywords for {f['location']}"
            + (f", led by {', '.join(top[:3])}" if top else "") + f". {s.get('content_gaps', 0)} gaps were identified"
            + (f" and {s.get('competitors_analyzed', 0)} competitors were analysed" if s.get("competitors_analyzed") else "") + ".")
    return {"overview": para, "opportunities": [f"{x['keyword']}: {x['action']}" for x in f["top_keywords"][:5] if x.get("action")],
            "weaknesses": [f"{x['keyword']}: {x['type']}" for x in report.get("gaps", [])[:4]],
            "keyword_insights": {"primary": top, "long_tail": f["long_tail_with_demand"], "commercial": f["commercial"][:5],
                                 "local": f["local"][:5], "rising": f["rising"], "declining": f["declining"],
                                 "low_ctr": names(f["low_ctr"]), "monitor": [r["keyword"] for r in report.get("keywords", [])
                                                                             if r.get("action") == "Monitor Keyword" and not r.get("off_topic")][:5]},
            "competitor_insights": [f"{c['name']} offers {', '.join(c['services_in_common'][:3])} and was seen in {c['seen_in_searches']} of "
                                    f"{c['of_searches']} searches." for c in f["competitors"]],
            "recommendations": [], "executive_paragraph": para}


SUMMARY_PROMPT = """You write a short keyword research summary for a business owner. Use ONLY the facts in the JSON below. Do not invent numbers,
rankings, traffic or competitor data; if a fact is missing, do not mention it. Monthly searches come from Google Ads; impressions,
clicks and positions from Google Search Console (the client's own site only); competitor data is a sample of search results.
Never call Google Ads competition "difficulty". Benefits are qualitative (no percentages or traffic forecasts).
Missing Google Ads data only means the Keyword Planner connection in QRM is not set up: say that volumes are not available; never
recommend running ads, creating campaigns or spending money. Every recommendation must act on a gap, a low-CTR keyword or a topic
listed in the facts; do not add generic SEO advice that the facts do not support. "page" must be a URL from the facts or "New page".
stats.total_keywords counts keywords the research discovered, not keywords the site ranks for; rankings come only from Search Console positions.
Return JSON: {"overview": "2-3 sentences: what the site targets, overall coverage, strongest opportunity, main weakness",
"opportunities": [max 5 short strings], "weaknesses": [max 4 short strings],
"keyword_insights": {"primary": [keywords], "long_tail": [...], "commercial": [...], "local": [...], "rising": [...], "declining": [...],
"low_ctr": [...], "monitor": [...]},
"competitor_insights": [max 5 short strings],
"recommendations": [max 9: {"priority": "High|Medium|Low", "what": str, "why": str, "target": "keyword or topic from the facts",
"page": "URL from the facts or New page", "benefit": "qualitative"}],
"executive_paragraph": "one paragraph of 3-5 sentences for a client report"}
Facts:
"""


async def generate_summary(cfg: dict | None, report: dict, ask) -> dict:
    """``ask(cfg, prompt) -> dict`` calls the configured AI provider. Falls back to the rule-based summary."""
    known = {r["keyword"] for r in report.get("keywords", [])} | {c["label"] for c in report.get("clusters", [])}
    base = {"generated_at": datetime.now(UTC).isoformat(timespec="seconds"), "stats": report.get("stats"), "limitations": limitations(report)}
    if not cfg or cfg.get("provider", "none") == "none":
        return {**base, **rule_summary(report), "by": "rules", "provider": None, "ai_status": "disabled",
                "note": "AI is disabled (no AI provider configured): the summary lists the data only and contains no recommendations."}
    facts = json.dumps(fact_sheet(report), default=str)
    try:
        try:
            got = await ask(cfg, SUMMARY_PROMPT + facts)
        except AIRateLimitError as exc:  # free tiers limit requests per minute: wait once, then try again
            await asyncio.sleep(min(max(exc.retry_after or RATE_WAIT, 1), 60))
            got = await ask(cfg, SUMMARY_PROMPT + facts)
    except Exception as exc:  # noqa: BLE001 - the report keeps its factual summary; the failure is shown, never replaced by rules
        return {**base, **rule_summary(report), "by": "rules", "provider": None, "ai_status": "failed", "ai_error": str(exc)[:300] or type(exc).__name__,
                "note": f"AI failed ({type(exc).__name__}: {str(exc)[:200]}); no recommendations were written. The summary lists the data only. Retry from this report."}
    if not isinstance(got, dict):
        got = {}
    ki = got.get("keyword_insights") if isinstance(got.get("keyword_insights"), dict) else {}
    recs = []
    urls = {u for r in report.get("keywords", []) for u in [r.get("target_url"), *[p["page"] for p in r.get("gsc_pages") or []]] if u} | \
           {c.get("matching_page") for c in report.get("clusters", []) if c.get("matching_page")}
    for x in got.get("recommendations") or []:
        if not isinstance(x, dict) or str(x.get("target", "")).lower() not in {k.lower() for k in known}:
            continue  # recommendations must point at a keyword or topic that is in the research
        if PAID.search(f"{x.get('what', '')} {x.get('why', '')}"):
            continue  # never advise spending money on ads
        rec = {"priority": x.get("priority") if x.get("priority") in ("High", "Medium", "Low") else "Medium",
               **{k: _supported(str(x.get(k) or ""), facts) for k in ("what", "why", "benefit")}, "target": str(x["target"])}
        rec["page"] = str(x.get("page")) if str(x.get("page")) in urls else "New page"  # no invented URLs
        recs.append(rec)
    rule = rule_summary(report)
    out = {"overview": _supported(str(got.get("overview") or ""), facts) or rule["overview"],
           "opportunities": _texts(got.get("opportunities"), facts, 5), "weaknesses": _texts(got.get("weaknesses"), facts, 4),
           "keyword_insights": {k: [w for w in (ki.get(k) or []) if isinstance(w, str) and w in known][:8] for k in rule["keyword_insights"]},
           "competitor_insights": _texts(got.get("competitor_insights"), facts, 5),
           "recommendations": recs[:9],
           "executive_paragraph": _supported(str(got.get("executive_paragraph") or ""), facts) or rule["executive_paragraph"]}
    order = {"High": 0, "Medium": 1, "Low": 2}
    out["recommendations"].sort(key=lambda x: order[x["priority"]])
    return {**base, **out, "by": "AI", "ai_status": "ok", "provider": f"{cfg.get('provider')}:{cfg.get('model')}"[:60],
            "note": "Written by AI from the research data only; sentences with numbers not in the data are removed."}


STAT_KINDS = {"measured": "Measured", "calculated": "Calculated from this report's data", "ai_inferred": "AI-inferred",
              "provisional": "Provisional (not verified)", "unavailable": "Not available", "not_run": "Not run"}


def stat_states(report: dict) -> dict:
    """For each headline statistic: what kind of number it is, or why there is no number. A count that depends on a source that
    did not run or returned nothing is ``unavailable`` / ``not_run``, never 0. Derived from the report itself, so it works for
    reports stored before this existed."""
    ds = report.get("data_sources") or {}
    ads = ds.get("google_ads") or {}
    ads_ok = ads.get("status") in ("ok", "cached")
    ads_reason = ads.get("reason") or ads.get("error") or ("Google Ads is not set up." if not ads.get("status") else f"Google Ads: {ads.get('status')}.")
    interest = ((report.get("trends") or {}).get("keyword_interest") or {})
    gsc = ds.get("search_console") or {}
    cd = report.get("competitor_discovery") or {}
    ai_used = bool((ds.get("ai") or {}).get("used"))

    def st(kind: str, reason: str | None = None) -> dict:
        return {"kind": kind, "label": STAT_KINDS[kind], "reason": reason}
    out = {k: st("calculated") for k in ("total_keywords", "primary", "long_tail", "local", "content_gaps", "high_priority")}
    out["commercial"] = st("ai_inferred" if ai_used else "calculated",
                           "Search intent labelled by AI from the keyword wording and search results." if ai_used else "Rule-based intent from the keyword wording.")
    out["with_volume"] = st("measured") if ads_ok else st("unavailable", f"No search volumes: {ads_reason}")
    out["missing_volume"] = st("calculated", None if ads_ok else f"Every keyword lacks a volume because Google Ads did not return data ({ads_reason}).")
    if ads_ok:
        out["rising"] = st("calculated", "From the Google Ads 12-month search history.")
    elif interest.get("available"):
        out["rising"] = st("measured", "From Google Trends keyword interest.")
    else:
        out["rising"] = st("unavailable", "Needs search history: Google Ads did not return data and Google Trends keyword interest is not available"
                           + (f" ({interest.get('reason')})" if interest.get("reason") else "") + ".")
    if ads_ok or gsc.get("available"):
        out["declining"] = st("measured" if gsc.get("available") else "calculated",
                              "Falling Search Console clicks" + (" and Google Ads history." if ads_ok else "."))
    else:
        out["declining"] = st("unavailable", "Needs Search Console data or Google Ads search history; neither is available for this report.")
    status = cd.get("status")
    if status == "ran":
        out["competitors_analyzed"] = st("provisional", "Found from the services detected on your website, not yet confirmed by you; review the services to confirm them.") if cd.get("provisional") \
            else st("measured", "Verified on each competitor's own website.")
    elif status is None:
        out["competitors_analyzed"] = st("not_run", "This report was made before competitor discovery recorded its status.")
    else:
        why = " ".join(cd.get("missing") or []) or cd.get("error") or status.replace("_", " ")
        out["competitors_analyzed"] = st("not_run", f"Competitor discovery did not run: {why}")
    return out
