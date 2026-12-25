"""Automatic SERP Intelligence: discover a project's search opportunities without typing keywords.

Workflow: project -> Business Profile -> website -> discover queries -> collect SERP results -> analyse competitors ->
content gaps -> prioritise -> recommendations (reviewed by the user before anything is added to the Growth Plan or the
keyword list).

Everything here reuses the existing services: queries come from the Business Profile's verified facts
(``keyword_agent._profile_lists`` / ``competitors.discovery_inputs``), Search Console (``keyword_agent.gsc_queries``) and the
latest keyword research; results come from ``analyzer.search`` (the configured free provider, with its cache and retry);
intent, page matching and competitor typing come from ``keywords.research``, ``keywords.strategy``, ``serp.insight`` and
``services.competitors``. Nothing is invented: no search volume, CPC, ranking or difficulty is produced, and positions are the
order of the provider's answer, never Google rankings.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from ..crawler.urls import registrable_domain
from ..keywords import research
from ..keywords import strategy as kw_strategy
from . import analyzer, insight, relevance

VERSION = 2  # 2: results are qualified for relevance before they are called competitors
# Fewer relevant results than this and the sample is not evidence: the same "3 of n results" bar the SERP intent and common-topic
# rules already use (insight.intent, common_topics). Below it an opportunity is never more than Low confidence.
MIN_RELEVANT = 3
DEFAULT_LIMIT = 8
MAX_LIMIT = 20
MIN_GSC_IMPRESSIONS = 5
PAGE_MATCH = 3.0  # research.map_keywords threshold: a page that targets the query
PARTIAL_MATCH = 2.0  # a related page that could be expanded instead of creating a new one
NOT_RANKINGS = "Positions are the order of {provider}'s answer for this query, not verified Google rankings."
NO_METRICS = "Search volume, CPC and keyword difficulty are not available from free sources and are not estimated here."
STOP = {"the", "a", "an", "and", "or", "for", "to", "of", "in", "on", "with", "near", "me", "my", "your", "best", "top", "how", "what", "is", "are", "do",
        "does", "can", "you", "i", "we", "our", "by", "at", "from", "vs", "it", "this", "that", "be", "get", "s", "much", "cost", "costs"}
KIND_LABEL = {"service": "Service", "location": "Location-based", "commercial": "Commercial", "transactional": "Transactional",
              "informational": "Informational", "question": "Question", "long_tail": "Long-tail"}


# ------------------------------------------------------------------------------------------------- 1-2. inputs and queries
def norm(q: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+(?:'[a-z]+)?", (q or "").lower()))


SIG_KEEP = {"how", "what", "why", "much", "cost", "costs", "near", "me", "vs", "can", "does", "is", "are"}  # they change the search need
DEDUPE_FILLER = {"services", "service", "company", "companies", "il", "usa"}


def signature(q: str) -> frozenset[str]:
    """Word set without filler and word order: "seo services chicago" == "chicago seo" == "seo service in chicago"."""
    return frozenset(research.stem(t) for t in norm(q).split() if (t not in STOP or t in SIG_KEEP) and t not in DEDUPE_FILLER) \
        or frozenset(norm(q).split())


def signature_key(q: str) -> str:
    """Stable id of a search need (word set), so the same opportunity found again updates its Growth Plan item."""
    return "-".join(sorted(signature(q)))


def _is_brand(q: str, domain: str, site_name: str) -> bool:
    return kw_strategy.is_brand(q, domain, site_name)


def candidates(inputs: dict) -> list[dict]:
    """Every candidate query with where it came from. Inputs:
    services/places/categories/country_name (verified, from discovery_inputs), gsc {query: metrics}, keywords [research rows]."""
    out: list[dict] = []

    def add(q: str, source: str, detail: str, **extra: Any) -> None:
        out.append({"query": norm(q), "sources": [{"source": source, "detail": detail}], **extra})

    svc, places, country = inputs["services"], inputs["places"], inputs.get("country_name")
    web = inputs.get("services_source") == "website"  # no Business Profile services: the services detected on the website (reviewed by the user)
    src, what = ("website", "service detected on the website") if web else ("business_profile", "verified service")
    for s in svc[:8]:
        add(s, src, f"{what} “{s}”", service=s, kind="service")
        add(f"{s} cost", src, f"{what} “{s}” (price research)", service=s, kind="commercial")
        add(f"how much does {s} cost", src, f"{what} “{s}” (customer question)", service=s, kind="question")
        for p in places[:2]:
            add(f"{s} {p}", src, f"{what} “{s}” in the target market “{p}”", service=s, place=p, kind="location")
            add(f"best {s} company {p}", src, f"{what} “{s}” in “{p}” (comparison)", service=s, place=p, kind="commercial")
            add(f"hire {s} {p}", src, f"{what} “{s}” in “{p}”", service=s, place=p, kind="transactional")
        if not places:
            # "near me" is not generated: a metasearch engine cannot set the searcher's location, so its answer would not be local
            add(f"best {s} company", src, f"{what} “{s}” (comparison)", service=s, kind="commercial")
            if country:
                add(f"{s} {country}", src, f"{what} “{s}” in the project's market ({country})", service=s, kind="location")
    for q, m in sorted((inputs.get("gsc") or {}).items(), key=lambda kv: -(kv[1].get("impressions") or 0))[:150]:
        if (m.get("impressions") or 0) >= MIN_GSC_IMPRESSIONS:
            detail = f"{m['impressions']} impressions, average position {m.get('position')} (Search Console)"
            add(q, "search_console", detail, gsc=m)
            _localised(add, q, places, "search_console", detail, gsc=m)
    for r in inputs.get("keywords") or []:
        if r.get("off_topic") or r.get("brand") or not r.get("keyword"):
            continue
        detail = f"keyword research run #{inputs.get('kw_job_id')} ({r.get('priority') or 'unscored'} priority)"
        row = {k: r.get(k) for k in ("intent", "priority", "target_url", "score", "cluster", "relevance")}
        add(r["keyword"], "keyword_research", detail, kw_row=row)
        _localised(add, r["keyword"], places, "keyword_research", detail, kw_row=row)
    return out


NEAR_ME = re.compile(r"\b(near me|nearby|near my location|close to me|in my area|around me)\b", re.I)


def _localised(add, q: str, places: list[str], source: str, detail: str, **extra: Any) -> None:
    """A "near me" search from Search Console or keyword research, searched with the target market's place instead: the provider
    cannot know where a searcher stands, but the target market is known. The original wording is kept (and rejected with the reason)."""
    if places and NEAR_ME.search(q):
        local = " ".join(NEAR_ME.sub(" ", q).split() + [places[0]])
        add(local, source, f"{detail}; “near me” searched as “{places[0]}”, the project's target market", place=places[0], **extra)


def select_queries(cands: list[dict], inputs: dict, limit: int = DEFAULT_LIMIT) -> tuple[list[dict], list[dict], list[dict]]:
    """Filter, deduplicate and rank. Returns (selected, more relevant queries not searched this run, rejected with reasons)."""
    services, places = inputs["services"], tuple(inputs["places"])
    domain, site_name, pages = inputs["domain"], inputs.get("site_name") or "", inputs.get("pages") or []
    merged: dict[frozenset, dict] = {}
    rejected: list[dict] = []
    for c in cands:
        q = c["query"]
        if len(q.split()) < 2 or len(q) > 120:
            rejected.append({"query": q, "reason": "Too short or too long to describe a search need."})
            continue
        if _is_brand(q, domain, site_name):
            rejected.append({"query": q, "reason": "Branded search: people already looking for this business (navigational)."})
            continue
        if NEAR_ME.search(q):
            rejected.append({"query": q, "reason": "“Near me” results depend on where the searcher stands, which the search provider cannot set, so they "
                                                   "would not show the target market" + (" (searched with the target market's place instead)." if places else
                                                                                           "; save a target city to search it locally.")})
            continue
        foreign = kw_strategy.other_places(q, places) if places else []
        if foreign:
            rejected.append({"query": q, "reason": f"Names a place outside the verified market ({', '.join(foreign[:2])})."})
            continue
        svc = c.get("service") or kw_strategy.service_match(q, services)
        best = max((research.page_relevance(q, p) for p in pages), default=0.0)
        if svc:
            relevance, why = (("website_service", f"Matches the service “{svc}” detected on the website.") if inputs.get("services_source") == "website"
                              else ("verified_service", f"Matches the verified service “{svc}”."))
        elif c["sources"][0]["source"] == "search_console" and best >= PARTIAL_MATCH:
            relevance, why = "measured", "People already find the website for this search (Search Console) and the website covers the topic."
        elif best >= PAGE_MATCH:
            relevance, why = "website_content", "The website's own pages cover this topic (not confirmed by a Business Profile)."
        elif c["sources"][0]["source"] == "keyword_research" and (c.get("kw_row") or {}).get("relevance") is not None \
                and float(c["kw_row"]["relevance"]) >= 0.75:
            relevance = "website_content"
            why = (f"Keyword research found {round(float(c['kw_row']['relevance']) * 100)}% of its words on the website's pages "
                   "(not confirmed by a Business Profile).")
        else:
            rejected.append({"query": q, "reason": "Not related to a verified service or to the website's content."})
            continue
        key = signature(q)
        cur = merged.get(key)
        item = {**c, "service": svc, "relevance": relevance, "why_relevant": why, "page_score": best}
        if cur is None:
            merged[key] = item
        else:  # a duplicate: keep the first wording, merge the evidence
            rejected.append({"query": q, "reason": f"Duplicate of “{cur['query']}”."})
            cur["sources"] += [s for s in c["sources"] if s not in cur["sources"]]
            for k in ("gsc", "kw_row", "kind", "place"):
                if cur.get(k) is None and c.get(k) is not None:
                    cur[k] = c[k]
            if RANK[relevance] > RANK[cur["relevance"]]:
                cur.update(relevance=relevance, why_relevant=why, service=svc)
    pool = list(merged.values())
    for p in pool:
        intents = research.intent_labels(p["query"], places)
        p["intent"] = _research_intent(p) or intents.get("intent") or "informational"
        p["intent_by"] = "keyword research" if _research_intent(p) else "rules"
        p["local"] = bool(intents.get("local"))
        p["kind"] = p.get("kind") or _kind(p["query"], p["intent"], p["local"])
        p["in_market"] = bool(places) and any(f" {pl} " in f" {p['query']} " for pl in places)
        p["rank_score"] = _rank(p)
    pool.sort(key=lambda x: -x["rank_score"])
    # keep variety: at most two searches per target page and three per service in one run
    per_key: Counter = Counter()
    selected, rest = [], []
    n_info = sum(1 for p in pool if p["intent"] == "informational")
    other_cap = limit - min(limit // 4, n_info)  # keep room for informational searches and questions when relevant ones exist
    for p in pool:
        if p["intent"] != "informational" and sum(1 for x in selected if x["intent"] != "informational") >= other_cap:
            rest.append(p)
            continue
        page = ((p.get("kw_row") or {}).get("target_url") or (p.get("gsc") or {}).get("page") or "").rstrip("/").lower()
        keys = [("page", page, 2)] if page else []
        info = p["intent"] == "informational"
        keys += [("service:info" if info else "service", p["service"], 2 if info else 3)] if p.get("service") else []
        keys += [("cluster", (p.get("kw_row") or {}).get("cluster"), 2)] if (p.get("kw_row") or {}).get("cluster") else []
        if len(selected) < limit and all(per_key[(k, v)] < cap for k, v, cap in keys):
            selected.append(p)
            for k, v, _cap in keys:
                per_key[(k, v)] += 1
        else:
            rest.append(p)
    for i, p in enumerate(selected + rest):
        p["id"] = f"q{i + 1}"
    return selected, rest[:40], rejected[:80]


RANK = {"website_content": 1, "measured": 2, "website_service": 3, "verified_service": 3}
SERVICE_REL = ("verified_service", "website_service")


def _research_intent(p: dict) -> str | None:
    """The intent the keyword research run assigned (AI + rules), mapped to the four search intents."""
    raw = str((p.get("kw_row") or {}).get("intent") or "").lower()
    for k in ("transactional", "commercial", "informational", "navigational"):
        if k in raw:
            return k
    return None


def _kind(q: str, intent: str, local: bool) -> str:
    if q.split()[0] in ("how", "what", "why", "when", "which", "who", "can", "does", "do", "is", "are", "should"):
        return "question"
    if local:
        return "location"
    if intent in ("transactional", "commercial", "informational"):
        return intent
    return "long_tail" if len(q.split()) >= 4 else "service"


def _rank(p: dict) -> float:
    """Ordering only (business relevance first, then measured demand, then intent); not shown as a metric."""
    s = RANK[p["relevance"]] * 30.0
    imp = (p.get("gsc") or {}).get("impressions") or 0
    s += min(25.0, imp / 20)
    s += {"transactional": 12, "commercial": 10, "informational": 4}.get(p["intent"], 2) + (4 if p.get("local") else 0)
    s += 6 if p.get("in_market") else 0  # names the target market: its results can show local competitors
    if (p.get("kw_row") or {}).get("priority") == "High":
        s += 6
    return round(s, 1)


def missing_info(has_profile: bool, inp: dict, gsc_connected: bool, kw_job: bool, crawl: bool, website_services: bool = False) -> list[str]:
    """What is missing for discovery. The Business Profile is optional: without it the services detected on the website are used."""
    if has_profile:
        out = list(inp.get("missing") or [])
    elif website_services:
        out = list(inp.get("missing_market") or [])
    else:
        out = ["Services: none detected on the website (crawl the service pages, or add your services in the competitor service review), so "
               "queries come only from Search Console and keyword research, and each must match the website's own content."]
    if not gsc_connected:
        out.append("Search Console: no data for this project, so no measured searches are used.")
    if not kw_job:
        out.append("Keyword research: not run yet for this project.")
    if not crawl:
        out.append("Website crawl: none completed, so queries cannot be matched to the website's pages.")
    return out


# ------------------------------------------------------------------------------------------------- 3-4. analysis of one query
def _terms(text: str) -> list[str]:
    return [t for t in norm(text).split() if t not in STOP and len(t) > 2 and not t.isdigit()]


def common_topics(query: str, results: list[dict], min_results: int = 3) -> list[dict]:
    """Words most result titles and snippets share, other than the query's own words: what the ranking pages talk about."""
    qstems = {research.stem(t) for t in norm(query).split()}
    seen: Counter = Counter()
    word: dict[str, str] = {}
    for r in results[:10]:
        stems = set()
        for t in _terms(f"{r.get('title') or ''} {r.get('snippet') or ''}"):
            st = research.stem(t)
            if st not in qstems:
                stems.add(st)
                word.setdefault(st, t)
        seen.update(stems)
    return [{"topic": word[s], "results": n} for s, n in seen.most_common(12) if n >= min_results][:8]


def analyse(q: dict, found: dict | None, inputs: dict) -> dict:
    """One opportunity: relevance, intent, SERP sample, competitors, matching page, gaps, action, priority and confidence."""
    domain, pages, places = inputs["domain"], inputs.get("pages") or [], tuple(inputs["places"])
    results = (found or {}).get("results") or []
    provider = (found or {}).get("provider")
    own = [r for r in results if registrable_domain(urlsplit(r.get("url") or "").hostname or "") == domain and _in_scope(r.get("url"), inputs)]
    others = [r for r in results if r not in own]
    # every other result is judged for relevance before it is called a competitor (nothing is dropped: all are listed with the reason)
    ctx = relevance_context(q, inputs)
    checked = []
    for r in others[:20]:
        dom = registrable_domain(urlsplit(r.get("url") or "").hostname or "")
        ptype, reason = insight.page_type(r.get("url") or "", r.get("title"))
        ev = relevance.evaluate(r, ctx)
        checked.append({"position": r.get("position"), "url": r.get("url"), "domain": dom, "title": r.get("title"), "snippet": (r.get("snippet") or "")[:240],
                        "page_type": ptype, "page_type_reason": reason, "result_type": r.get("result_type"), "source": r.get("source"),
                        "known_competitor": dom in inputs.get("competitor_domains", set()), "category": ev["category"],
                        "category_label": ev["category_label"], "category_reason": ev["category_reason"], "relevance_score": ev["score"],
                        "relevance_parts": ev["parts"], "location": ev["location"], "service_match": ev["service_match"],
                        "offers_service": ev["offers_service"], "reasons": ev["reasons"]})
    comps = [c for c in checked if c["category"] in relevance.COMPETITORS][:10]
    relevant = [c for c in checked if c["category"] in relevance.QUALIFIED]
    relevant_results = [r for r, c in zip(others[:20], checked, strict=True) if c["category"] in relevance.QUALIFIED]
    excluded = Counter(c["category_label"] for c in checked if c["category"] not in relevance.QUALIFIED)
    formats = Counter(c["page_type"] for c in relevant[:10])
    serp_int = kw_strategy.serp_intent(q["query"], own + relevant_results, places, domain) if relevant_results or own else None
    topics = common_topics(q["query"], relevant_results)  # topics and gaps come from relevant results only
    # the page that should target it: keyword research mapping, then the Search Console page, then on-page relevance
    match = _match_page(q, pages, inputs)
    gaps = []
    if match and topics:
        have = {research.stem(t) for t in _terms(" ".join(filter(None, [match.get("title"), match.get("h1"), " ".join(match.get("headings") or []),
                                                                       match.get("text", "")[:6000]])))}
        gaps = [t["topic"] for t in topics if research.stem(t["topic"]) not in have][:6]
    elif topics:
        gaps = [t["topic"] for t in topics][:6]
    action = _action(q, match, gaps, serp_int, formats, pages)
    measured = (q.get("gsc") or {}).get("impressions")
    priority = ("High" if q["relevance"] in SERVICE_REL and q["intent"] in ("transactional", "commercial") or (measured or 0) >= 100
                else "Medium" if q["relevance"] in (*SERVICE_REL, "measured") or (measured or 0) >= 20 else "Low")
    if not results:
        confidence, conf_why = "Low", "No search results were collected for this query."
    elif len(relevant) < MIN_RELEVANT:
        confidence, conf_why = "Low", (f"Only {len(relevant)} of {len(others)} other results are relevant to this search"
                                       + (f" ({', '.join(f'{n} {k.lower()}' for k, n in excluded.most_common())} set aside)" if excluded else "")
                                       + f"; at least {MIN_RELEVANT} are needed before the sample counts as evidence.")
    elif q["relevance"] == "website_content" or len(results) < 5:
        confidence, conf_why = "Medium", ("Relevance comes from the website's content, not a verified Business Profile."
                                          if q["relevance"] == "website_content" else f"Only {len(results)} results were collected.")
    else:
        confidence, conf_why = "High", "Relevant to a verified service or a measured search, with a full page of results."
    value = []
    if q["relevance"] in SERVICE_REL:
        value.append(f"Directly about a service the business offers ({q['service']}).")
    if measured:
        g = q["gsc"]
        value.append(f"Search Console: {g['impressions']} impressions, {g.get('clicks', 0)} clicks, average position {g.get('position')} for this search.")
    if q["intent"] in ("transactional", "commercial"):
        value.append("Searchers are comparing or ready to hire: close to a customer enquiry.")
    if own:
        value.append(f"Your site already appears in this result sample (position {own[0].get('position')} in {provider}'s answer).")
    return {
        "id": q["id"], "query": q["query"], "kind": q["kind"], "kind_label": KIND_LABEL.get(q["kind"], q["kind"]), "intent": q["intent"], "local": q["local"],
        "serp_intent": serp_int, "service": q.get("service"), "relevance": q["relevance"], "why_relevant": q["why_relevant"], "sources": q["sources"],
        "search_console": q.get("gsc"), "keyword_research": q.get("kw_row"),
        "serp": {"provider": provider, "collected_at": (found or {}).get("collected_at"), "results": len(results), "cached": (found or {}).get("cached"),
                 "status": (found or {}).get("status", "collected" if results else "no_results" if found else "not_collected"),
                 "error": (found or {}).get("error"), "from_previous_run": (found or {}).get("from_previous_run"),
                 "note": NOT_RANKINGS.format(provider=provider or "the provider")},
        "own_results": [{"position": r.get("position"), "url": r.get("url")} for r in own[:3]],
        "competitors": comps, "serp_results": checked, "relevant_results": len(relevant), "excluded_results": dict(excluded.most_common()),
        "direct_competitors": sum(1 for c in comps if c["category"] == "direct_competitor"),
        "formats": dict(formats.most_common()), "common_topics": topics,
        "matching_page": match and {k: match.get(k) for k in ("url", "title", "type", "type_label", "match", "score")},
        "content_gaps": gaps, "action": action, "priority": priority, "confidence": confidence, "confidence_reason": conf_why,
        "value": value or ["No measured demand is available for this search; it is kept for its relevance to the website."],
        "metrics_note": NO_METRICS,
    }


def relevance_context(q: dict, inputs: dict) -> dict:
    """What each result of this query is compared with: the query, the verified services, the target market and the intent."""
    mkt = inputs.get("market") or {}
    return relevance.context(q["query"], services=inputs.get("services") or [], places=inputs.get("places") or [],
                             region=inputs.get("region"), region_name=inputs.get("region_name"), country=mkt.get("country"),
                             country_name=mkt.get("country_name") or inputs.get("country_name"), lang=mkt.get("lang"), intent=q.get("intent"),
                             own_domain=inputs.get("domain"), known_competitors=inputs.get("competitor_domains") or set())


def _in_scope(url: str | None, inputs: dict) -> bool:
    hp = inputs.get("home_path") or ""
    return not hp or (urlsplit(url or "").path or "/").startswith(hp)


def _match_page(q: dict, pages: list[dict], inputs: dict) -> dict | None:
    by_url = {p["url"].rstrip("/").lower(): p for p in pages}
    for url, how in (((q.get("kw_row") or {}).get("target_url"), "keyword research maps this search to it"),
                     ((q.get("gsc") or {}).get("page"), "Search Console shows this page for the search")):
        p = by_url.get((url or "").rstrip("/").lower())
        if p is not None:
            return {**p, "match": how, "score": research.page_relevance(q["query"], p)}
    scored = sorted(((research.page_relevance(q["query"], p), p) for p in pages), key=lambda x: -x[0])
    if scored and scored[0][0] >= PARTIAL_MATCH:
        s, p = scored[0]
        return {**p, "match": "its title, headings and text cover the search" if s >= PAGE_MATCH else "partly covers the search", "score": s}
    return None


def _action(q: dict, match: dict | None, gaps: list[str], serp_int: dict | None, formats: Counter, pages: list[dict]) -> dict:
    """Optimise an existing page whenever one fits; a new page only when no page covers the topic. Never two pages for one need."""
    gap_txt = f" Cover what the ranking pages discuss and the page does not: {', '.join(gaps)}." if gaps else ""
    articles = formats.get("article", 0)
    services = formats.get("service", 0) + formats.get("transactional", 0) + formats.get("homepage", 0)
    wants_article = articles > services
    if match and match.get("type") in ("default_content",) or match and str(match.get("type") or "").endswith("archive"):
        return {"type": "review", "label": "Review the matching page first",
                "detail": f"The closest page ({match['url']}) is a {match.get('type_label', 'low-value page').lower()}, which should not target a search. "
                          "Choose or create a proper page for it (nothing is changed automatically).", "new_page": False}
    if match and match["score"] >= PAGE_MATCH:
        return {"type": "optimize", "label": "Optimise the existing page", "page": match["url"],
                "detail": f"Make “{q['query']}” the clear focus of {match['url']} (title, H1, opening paragraph).{gap_txt}", "new_page": False}
    if match:
        return {"type": "expand", "label": "Expand a related page", "page": match["url"],
                "detail": f"{match['url']} partly covers this search: add a section about “{q['query']}” instead of creating a competing page.{gap_txt}",
                "new_page": False}
    if q["intent"] in ("transactional", "commercial") and q["relevance"] in SERVICE_REL and not wants_article:
        return {"type": "new_page", "label": "Create a page", "detail": f"No page on the website covers “{q['query']}”, a verified service. "
                f"A dedicated service page is justified.{gap_txt}", "new_page": True}
    if q["intent"] in ("transactional", "commercial") and q["relevance"] not in SERVICE_REL and not wants_article:
        return {"type": "confirm_service", "label": "Confirm the service first",
                "detail": f"No page covers “{q['query']}” and the Business Profile does not verify this service. If the business offers it, add it to the "
                          f"Business Profile and create one dedicated page for it; if not, ignore this search.{gap_txt}", "new_page": False}
    if q["intent"] == "informational" or q["kind"] == "question" or wants_article:
        return {"type": "new_content", "label": "Answer it in an article or FAQ", "detail": f"Results are mostly {'articles' if wants_article else 'answers'}: "
                f"answer “{q['query']}” in a guide or an FAQ section, linking to the related service page.{gap_txt}", "new_page": True}
    return {"type": "monitor", "label": "Monitor", "detail": "No page fits and the evidence does not justify a new page yet.", "new_page": False}


# ------------------------------------------------------------------------------------------------- 3. collection
async def collect(serp_cfg: dict, queries: list[dict], country: str, lang: str, previous: dict[str, dict] | None = None,
                  progress=None, market_key: str | None = None) -> tuple[dict[str, dict], dict]:
    """Search each query once (the provider cache answers repeats, per market). Stops at the first provider failure so a blocked or
    rate-limited provider is not hammered; queries not searched reuse the previous successful run's results, marked as such.
    Partial SearXNG answers (some engines failed) are kept and counted."""
    out: dict[str, dict] = {}
    status = {"provider": serp_cfg.get("provider", "none"), "searched": 0, "cached": 0, "failed": None, "failed_kind": None, "reused": 0,
              "partial": 0, "engines_failed": {}}
    for i, q in enumerate(queries):
        if status["failed"]:
            break
        if progress:
            progress(i, len(queries), q["query"])
        try:
            found = await analyzer.search(serp_cfg, q["query"], country, lang, **({"market_key": market_key} if market_key else {}))
        except analyzer.SerpError as exc:
            status["failed"] = str(exc) or "no response"
            status["failed_kind"] = getattr(exc, "kind", None)
            out[q["query"]] = {"status": "failed", "error": status["failed"], "results": [], "provider": status["provider"]}
            break
        status["searched"] += 1
        status["cached"] += 1 if found.get("cached") else 0
        if found.get("partial"):
            status["partial"] += 1
            for e in found.get("engines_failed") or []:
                status["engines_failed"][e["engine"]] = e["reason"]
        out[q["query"]] = {**found, "status": "collected" if found["results"] else "no_results"}
    for q in queries:
        cur = out.get(q["query"])
        if (cur is None or cur.get("status") == "failed") and previous and previous.get(q["query"], {}).get("results"):
            out[q["query"]] = {**previous[q["query"]], "status": "collected", "from_previous_run": previous[q["query"]].get("collected_at"),
                               "error": (cur or {}).get("error")}
            status["reused"] += 1
    return out, status


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# ------------------------------------------------------------------------------------------------- the workflow (background job)
KIND = "serp_discovery"


def load_inputs(db, site, country: str | None, lang: str | None) -> dict:
    """SELECT PROJECT -> LOAD BUSINESS PROFILE -> UNDERSTAND WEBSITE: everything comes from this project only."""
    from sqlalchemy import select

    from ..api.keyword_agent import KIND as KW_KIND
    from ..api.keyword_agent import _profile_lists, gsc_queries
    from ..intelligence import pages as page_types
    from ..models import Crawl, Job, Page
    from ..services import competitors as comp_service
    from ..services import market as market_service
    from ..services import site_profile, site_scope

    prof = site_profile.current(db, site.id)
    profile = prof.profile if prof is not None else None
    lists = _profile_lists(profile)
    mkt = market_service.resolve(db, site, country, lang, profile)
    inp = comp_service.discovery_inputs(lists, mkt, profile is not None)
    services_source, missing_market = "business_profile", []
    if not inp["services"]:  # no Business Profile services: use the services detected on the website, as competitor discovery does
        from ..api.keyword_agent import competitor_market
        from ..services import service_review

        web = comp_service.provisional_inputs(service_review.effective(db, site)["services"], competitor_market(mkt))
        if web["services"]:
            services_source = "website"
            missing_market = [m for m in web["missing"] if m.startswith("Saved target market")]
            inp = dict(inp, services=web["services"], places=web["places"] if web["country"] else [],
                       country_name=web["country_name"] or inp["country_name"])
    domain = registrable_domain(urlsplit(site.url).hostname or "")
    home_path = site_scope.path_prefix(site.url)
    crawl = db.scalar(select(Crawl).where(Crawl.site_id == site.id, Crawl.competitor_id.is_(None), Crawl.status == "completed").order_by(Crawl.id.desc()))
    pages: list[dict] = []
    if crawl is not None:
        for p in db.scalars(select(Page).where(Page.crawl_id == crawl.id, Page.is_html.is_(True), Page.status_code == 200, Page.indexable.is_(True))
                            .order_by(Page.pagerank.desc()).limit(400)):
            data = p.data or {}
            cls = page_types.classify(p.url, p.title, p.h1, home_path=home_path, services=inp["services"], locations=lists["locations"])
            pages.append({"url": p.url, "title": p.title, "h1": p.h1, "meta_description": p.meta_description, "type": cls["type"], "type_label": cls["label"],
                          "headings": [h.get("text") for h in data.get("headings") or [] if isinstance(h, dict)][:30]})
    owns = site_scope.matcher(db, site)
    gsc, _cannibal = gsc_queries(db, site.id, owns)
    job = db.scalar(select(Job).where(Job.site_id == site.id, Job.kind == KW_KIND, Job.status == "completed").order_by(Job.id.desc()))
    kw_rows = [r for r in ((job.result or {}).get("keywords") or []) if isinstance(r, dict)] if job is not None else []
    comp_domains = {c.domain for c in comp_service.active_competitors(db, site.id) if getattr(c, "domain", None)}
    return {"site_id": site.id, "domain": domain, "site_name": site.name, "home_path": home_path, "market": {k: mkt[k] for k in (
            "country", "lang", "country_name", "language_name", "country_source", "lang_source", "assumed", "label")},
            "region": mkt.get("region"), "region_name": mkt.get("region_name"), "market_key": market_service.cache_key(mkt),
            "services": inp["services"], "places": inp["places"], "categories": inp["categories"], "country_name": inp["country_name"],
            "locations": lists["locations"], "audience": lists["audience"], "missing_profile": inp["missing"], "has_profile": profile is not None,
            "profile_date": prof.created_at.date().isoformat() if prof is not None else None,
            "crawl_id": crawl.id if crawl else None, "pages": pages, "gsc": gsc, "gsc_connected": bool(gsc),
            "keywords": kw_rows, "kw_job_id": job.id if job else None, "competitor_domains": comp_domains,
            "ignored_placeholders": inp.get("ignored_placeholders") or [], "services_source": services_source, "missing_market": missing_market}


def previous_results(db, site_id: int, country: str, lang: str) -> tuple[dict[str, dict], int | None]:
    """SERP samples of the latest successful run for the same market: reused for queries a failed refresh could not search."""
    from sqlalchemy import select

    from ..models import Job

    for j in db.scalars(select(Job).where(Job.site_id == site_id, Job.kind == KIND, Job.status == "completed").order_by(Job.id.desc()).limit(10)):
        res = j.result or {}
        if res.get("market", {}).get("country") == country and res.get("market", {}).get("lang") == lang and res.get("serp_samples"):
            return res["serp_samples"], j.id
    return {}, None


async def run(ctx, site_id: int, user_id: int, country: str | None = None, lang: str | None = None, limit: int = DEFAULT_LIMIT) -> dict:
    """DISCOVER SEARCH QUERIES -> COLLECT SERP RESULTS -> ANALYZE COMPETITORS -> IDENTIFY CONTENT GAPS -> PRIORITIZE -> RECOMMEND."""
    from ..db import session_scope
    from ..models import User
    from ..security.auth import get_site_for
    from ..services.settings_store import get_setting

    with session_scope() as db:
        site = get_site_for(db, db.get(User, user_id), site_id)
        inputs = load_inputs(db, site, country, lang)
        serp_cfg = get_setting(db, "serp")
        prev, prev_job = previous_results(db, site_id, inputs["market"]["country"], inputs["market"]["lang"])
    if ctx:
        ctx.update(0.1, "Discovering search queries from the project's verified information", force=True)
    sel, more, rejected = select_queries(candidates(inputs), inputs, max(1, min(MAX_LIMIT, limit)))
    missing = missing_info(inputs["has_profile"] and inputs.get("services_source") != "website",
                           {"missing": inputs["missing_profile"], "missing_market": inputs.get("missing_market")}, inputs["gsc_connected"],
                           bool(inputs["kw_job_id"]), bool(inputs["crawl_id"]), website_services=inputs.get("services_source") == "website")
    base = {"version": VERSION, "site_id": site_id, "market": inputs["market"], "started_at": now_iso(), "missing": missing,
            "inputs": {"services": inputs["services"], "services_source": inputs.get("services_source"), "places": inputs["places"],
                       "locations": inputs["locations"], "audience": inputs["audience"],
                       "has_profile": inputs["has_profile"], "profile_date": inputs["profile_date"], "crawl_id": inputs["crawl_id"],
                       "pages": len(inputs["pages"]), "gsc_queries": len(inputs["gsc"]), "keyword_job": inputs["kw_job_id"],
                       "ignored_placeholders": inputs["ignored_placeholders"]},
            "queries_considered": len(sel) + len(more) + len(rejected), "more_queries": [{k: m[k] for k in ("id", "query", "intent", "relevance", "why_relevant")}
                                                                                       for m in more],
            "rejected": rejected, "metrics_note": NO_METRICS}
    if not sel:
        return {**base, "status": "no_queries", "opportunities": [], "serp_samples": {},
                "message": "No relevant search queries could be built from this project's verified information. " + " ".join(missing)}
    provider = serp_cfg.get("provider", "none")
    if provider == "none":
        opps = [analyse(q, None, inputs) for q in sel]
        return {**base, "status": "no_search_provider", "opportunities": opps, "serp_samples": {}, "provider": None,
                "message": "No search provider is configured (Settings → SERP provider). Queries were discovered; results were not collected."}

    def progress(i: int, n: int, q: str) -> None:
        if ctx:
            ctx.update(0.15 + 0.75 * i / max(1, n), f"Searching {i + 1}/{n}: {q}")

    found, status = await collect(serp_cfg, sel, inputs["market"]["country"], inputs["market"]["lang"], prev, progress,
                                  market_key=inputs.get("market_key"))
    opps = [analyse(q, found.get(q["query"]), inputs) for q in sel]
    order = {"High": 0, "Medium": 1, "Low": 2}
    opps.sort(key=lambda o: (order[o["priority"]], order[o["confidence"]], -(o["search_console"] or {}).get("impressions", 0)))
    # raw provider answers and the results set aside (malformed / redirect / duplicate URLs) are kept apart from the cleaned results
    samples = {q: {k: v.get(k) for k in ("provider", "results", "collected_at", "query", "raw_results", "rejected_results", "engines_failed")}
               for q, v in found.items() if v.get("status") == "collected" and not v.get("from_previous_run")}
    collected = sum(1 for o in opps if o["serp"]["results"] and not o["serp"]["from_previous_run"])
    reused = f" {status['reused']} quer{'y' if status['reused'] == 1 else 'ies'} show the previous run's results (#{prev_job}), marked with their date." \
        if status["reused"] else ""
    if status["failed"] and not collected:
        st, msg = "search_failed", f"The search provider failed ({status['failed']}). No new results were collected.{reused} Try again later."
    elif status["failed"]:
        st, msg = "partial", (f"Searches stopped after a provider failure ({status['failed']}); {collected} of {len(opps)} queries have new results."
                              + reused)
    else:
        st, msg = "completed", f"{collected} of {len(opps)} queries returned results from {provider}."
    if status.get("partial"):
        msg += (f" {status['partial']} answer(s) were partial: some SearXNG engines did not answer "
                f"({', '.join(f'{e} – {r}' for e, r in list(status['engines_failed'].items())[:5])}); the other engines' results were kept.")
    return {**base, "status": st, "message": msg, "provider": provider, "collection": status, "previous_job": prev_job,
            "opportunities": opps, "serp_samples": samples, "finished_at": now_iso()}
