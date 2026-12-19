"""Keyword strategy: six search-intent classes, keyword-to-page mapping, an explainable opportunity score, keyword opportunity
categories and one ranked SEO plan.

Everything here works on the rows the keyword research job has already measured (Search Console, Google Ads, SearXNG results,
the crawl and the Business Profile); it fetches nothing and writes nothing. It never invents a metric: a missing input is listed
as missing, scores nothing and lowers the confidence. The opportunity score is QRM's own prioritisation estimate, not a Google
metric and not a keyword difficulty.
"""
from __future__ import annotations

import re
from collections import defaultdict
from urllib.parse import urlsplit

from ..integrations.gsc import expected_ctr
from ..serp import insight

INTENT_CLASSES: dict[str, dict] = {
    "informational": {"label": "Informational", "base": "informational",
                      "explain": "The searcher wants to learn something or answer a question. Guides and articles usually rank."},
    "commercial_investigation": {"label": "Commercial investigation", "base": "commercial",
                                 "explain": "The searcher is comparing options or providers before choosing (best, reviews, services, companies)."},
    "transactional": {"label": "Transactional", "base": "transactional",
                      "explain": "The searcher is ready to act: buy, book, ask for a quote or check prices."},
    "navigational": {"label": "Navigational", "base": "navigational",
                     "explain": "The searcher wants one particular website or brand that is not yours."},
    "local_commercial": {"label": "Local commercial", "base": "commercial",
                         "explain": "The searcher wants a provider in a place: the search names a place or says 'near me'."},
    "branded": {"label": "Branded", "base": "navigational", "explain": "The search names your own business or website."},
}
INTENT_POINTS = {"transactional": 20, "local_commercial": 20, "commercial_investigation": 15, "informational": 8, "navigational": 0, "branded": 0}
COMMERCIAL_CLASSES = ("transactional", "local_commercial", "commercial_investigation")
SCORE_NOTE = ("QRM opportunity score (0-100): our own estimate for ordering the work, built from the inputs listed. It is not a Google metric, "
              "not a ranking prediction and not a keyword difficulty.")
TECH_CATEGORIES = ("indexability", "availability", "redirects")
BANDS = [
    ("existing_page", "High-value existing page"),
    ("near_page_one", "Near page one"),
    ("low_ctr", "Low click-through rate"),
    ("cannibalisation", "Pages competing for the same search"),
    ("technical", "Technical or indexability issue on a target page"),
    ("competitor_gap", "Competitor gap"),
    ("missing_page", "Missing service or location page"),
    ("supporting_content", "Supporting content"),
]
BAND_ORDER = {b: i for i, (b, _) in enumerate(BANDS)}
PRIO = {"High": 0, "Medium": 1, "Low": 2}


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (text or "").lower()))


# ============================================================================ intent
def serp_intent(keyword: str, results: list[dict] | None, places: tuple[str, ...], domain: str) -> dict | None:
    """Intent from the search results (SearXNG sample), using the existing SERP classifier. None without results."""
    if not results:
        return None
    parts = insight.keyword_parts(keyword, places)
    rows = [{"url": r.get("url") or "", "title": r.get("title"), "snippet": r.get("snippet"), "position": r.get("position")} for r in results[:10] if r.get("url")]
    if not rows:
        return None
    insight.classify(rows, parts, None, domain)
    return insight.intent(keyword, rows, parts)


def other_places(keyword: str, places: tuple[str, ...]) -> list[str]:
    """Place names in the keyword that are not one of the project's places ("near me" phrases are not places)."""
    own = {_norm(p) for p in places}
    return [p for p in insight.location_terms(keyword, ()) if p not in insight.LOCAL_PHRASES and p not in own]


def service_match(keyword: str, services: list[str]) -> str | None:
    """The verified service (Business Profile fact) whose words all appear in the keyword, if any."""
    kw = set(insight._stems(keyword))
    best = None
    for s in services:
        st = insight._stems(s) - insight.GENERIC_STEMS
        if st and st <= kw and (best is None or len(st) > len(insight._stems(best))):
            best = s
    return best


def classify(keyword: str, *, rules: dict, brand: bool, serp: dict | None, ai_intent: str | None, service: str | None,
             places: tuple[str, ...]) -> dict:
    """One of six intent classes with the evidence behind it. Uncertain when the evidence is thin or conflicts."""
    wording, local = rules["intent"], bool(rules["local"])
    evidence = [{"source": "keyword wording", "signal": f"wording suggests {wording}" + (" with a location" if local else ""), "kind": "rule"}]
    reasons: list[str] = []
    serp_id = (serp or {}).get("intent")
    if serp:
        evidence.append({"source": "search results (SearXNG sample, not Google rankings)", "signal": serp.get("explanation"), "kind": "observed"})
    if ai_intent:
        evidence.append({"source": "AI label", "signal": f"AI labelled it {ai_intent}", "kind": "ai"})
    if service:
        evidence.append({"source": "Business Profile", "signal": f"matches the verified service “{service}”", "kind": "fact"})
    away = other_places(keyword, places)
    if away:
        local = True  # a search that names a place wants a provider there, whether or not the business serves it (flagged below)
        evidence.append({"source": "keyword wording", "signal": f"names {', '.join(away)}, which is not in your market or Business Profile", "kind": "rule"})

    if brand:
        cls = "branded"
    else:
        base = wording
        if serp_id == "local":
            local = True
            base = wording if wording in ("transactional", "commercial") else "commercial"
        elif serp_id and serp_id != "unclear":
            if serp_id != wording and not (wording == "informational" and rules.get("confidence", 0) < 0.5):  # default label: no conflict
                reasons.append(f"the wording suggests {wording} but the search results suggest {serp_id}; the results were used")
            base = serp_id
        elif serp_id == "unclear":
            reasons.append("the search results are mixed")
        elif rules.get("confidence", 0) < 0.5:
            reasons.append("no search results to confirm the wording")
        if base == "informational" and away and not (serp_id and serp_id != "unclear") and rules.get("confidence", 0) < 0.5:
            base = "commercial"  # "<service> <place>" with no question words: someone choosing a provider (as research.intent_labels does)
        if base == "informational" and service and not (serp_id and serp_id != "unclear") and rules.get("confidence", 0) < 0.5:
            base = "commercial"  # no question words, no results, but it names a verified service: someone looking for the service
            reasons.append(f"no clear intent words; it names your verified service “{service}”, so commercial was assumed")
        if base == "navigational":
            cls = "navigational"
        elif local and base in ("commercial", "transactional"):
            cls = "local_commercial"
        elif base == "transactional":
            cls = "transactional"
        elif base == "commercial":
            cls = "commercial_investigation"
        else:
            cls = "informational"
    if ai_intent and not brand and ai_intent != INTENT_CLASSES[cls]["base"] and not (cls == "local_commercial" and ai_intent == "transactional"):
        reasons.append(f"the AI label ({ai_intent}) differs")
    uncertain = bool(reasons)
    if serp and serp.get("confidence") is not None and not uncertain:
        confidence = "high" if serp["confidence"] >= 0.6 else "medium"
    else:
        confidence = "low" if uncertain else "medium"
    info = INTENT_CLASSES[cls]
    explanation = info["explain"] + (" Uncertain: " + "; ".join(reasons) + "." if uncertain else "")
    return {"class": cls, "label": info["label"], "base": info["base"], "explanation": explanation, "evidence": evidence,
            "uncertain": uncertain, "uncertain_reasons": reasons, "confidence": confidence, "other_places": away}


# ============================================================================ keyword-to-page mapping
def is_brand(kw: str, domain: str, site_name: str) -> bool:
    """The search names this business: its domain label or name (5+ characters) appears in it."""
    compact = kw.replace(" ", "").replace("-", "")
    keys = {domain.split(".")[0].replace("-", ""), re.sub(r"[^a-z0-9]", "", site_name.lower())}
    return any(k and len(k) >= 5 and k in compact for k in keys)


def page_kind(url: str, title: str | None, home_path: str) -> str:
    path = "/" + (urlsplit(url).path or "/").strip("/")
    if path.rstrip("/") in ("", home_path.rstrip("/") or ""):
        return "homepage"
    return insight.page_type(url, title)[0]


def fits(cls: str, kind: str) -> bool:
    if cls in ("branded", "navigational"):
        return True
    if cls == "informational":
        return kind in ("article", "other")
    return kind in ("service", "transactional", "homepage", "other")


def map_keyword(row: dict, cls: dict, titles: dict[str, str | None], home_path: str, services_known: bool) -> dict:
    """Best existing page, whether its type suits the intent, and the decision: improve, create, consolidate, monitor or ignore."""
    gsc_pages = row.get("gsc_pages") or []
    measured = gsc_pages[0]["page"] if gsc_pages else (row.get("gsc_page") or None)
    page = measured or row.get("target_url")
    source = ("Search Console: the page Google showed for this search" if measured else
              "on-page relevance estimate (titles, headings, text)" if page else None)
    kind = page_kind(page, titles.get(page), home_path) if page else None
    match = fits(cls["class"], kind) if kind else None
    g = row.get("gsc") or {}
    demand = bool(row.get("volume")) or bool(g.get("impressions"))
    c = cls["class"]
    new_type = "supporting article" if c == "informational" else "location page" if c == "local_commercial" else "service page"
    out = {"page": page, "page_source": source, "page_type": kind, "intent_match": match, "decision": "monitor", "new_page_type": None,
           "reason": "", "cannibalisation": [p["page"] for p in gsc_pages] if len(gsc_pages) >= 2 else []}
    if row.get("off_topic"):
        out.update(decision="ignore", reason="Not about this business's services (topic match too low or the AI judged it irrelevant).")
    elif c in ("branded", "navigational"):
        out.update(decision="monitor", reason="Brand or website searches: watch them, there is nothing to build.")
    elif len(gsc_pages) >= 2:
        out.update(decision="consolidate", page=gsc_pages[0]["page"],
                   reason=f"Search Console shows {len(gsc_pages)} of your pages getting impressions for this search; "
                          f"choose {gsc_pages[0]['page']} as the main page and point the others to it.")
    elif page and match:
        out.update(decision="improve", reason=f"{page} already matches this search and is a {kind} page, which suits {cls['label'].lower()} intent.")
    elif page and not match and demand:
        out.update(decision="create", new_page_type=new_type,
                   reason=f"Your closest page ({page}) is a {kind} page, but {cls['label'].lower()} searches are usually answered by a {new_type}; "
                          "a separate page fits better than changing that one.")
    elif page:
        out.update(decision="improve", reason=f"{page} is the closest page; its type ({kind}) is not the usual fit, and there is no measured demand to justify a new page.")
    elif cls.get("other_places"):
        out.update(decision="monitor", reason=f"Names {', '.join(cls['other_places'])}, which is not in your market or Business Profile: no page is suggested.")
    elif not demand:
        out.update(decision="monitor", reason="No page covers it, but there is no measured demand yet (no Google Ads volume, no Search Console impressions).")
    else:
        why = "No page on your site matches this search (no page reached the minimum topic match)"
        if c == "local_commercial":
            why += "; the place it names is in your market or verified Business Profile"
        if c in ("commercial_investigation", "transactional", "local_commercial") and services_known and not row.get("service_match"):
            why += ". It does not match a verified service in your Business Profile: create it only if you offer this service"
        out.update(decision="create", new_page_type=new_type, reason=why + ".")
    return out


# ============================================================================ opportunity score
def explain_score(row: dict, cls: dict, *, relevance: float, gsc_connected: bool, ads_ok: bool, serp_ok: bool) -> dict:
    comps: list[dict] = []
    missing: list[str] = []

    def add(factor: str, points: int, maximum: int, value, source: str, kind: str) -> None:
        comps.append({"factor": factor, "points": points, "max": maximum, "value": value, "source": source, "kind": kind})

    if row.get("off_topic"):
        add("Topic match", 0, 25, f"{round(relevance * 100)}% of its words appear on your pages", "crawl", "measured")
        return {"score": 0, "components": comps, "missing": [], "confidence": "medium", "note": SCORE_NOTE,
                "summary": "Not about this business: not scored."}
    add("Topic match with your pages", round(relevance * 25), 25, f"{round(relevance * 100)}% of its words appear on your pages or services", "crawl", "measured")
    svc = row.get("service_match")
    add("Matches a verified service", 10 if svc else 0, 10, svc or "no verified service named", "Business Profile", "fact")
    add("Search intent", INTENT_POINTS[cls["class"]], 20, cls["label"] + (" (uncertain)" if cls["uncertain"] else ""), "intent classification", "rule")
    g = row.get("gsc") or {}
    if gsc_connected:
        imp = g.get("impressions") or 0
        add("Search Console impressions", 15 if imp >= 1000 else 10 if imp >= 100 else 5 if imp >= 10 else 0, 15,
            imp if g else "none for this search", "Google Search Console", "measured")
        pos = g.get("position")
        add("Ranking position", 10 if pos and 4 <= pos <= 20 else 5 if pos and 20 < pos <= 30 else 2 if pos and pos < 4 else 0, 10,
            pos if pos else "not ranking (no impressions)", "Google Search Console", "measured")
    else:
        missing.append("Search Console")
        add("Search Console impressions and position", 0, 25, "Not available: Search Console is not connected for this project", "Google Search Console", "unavailable")
    vol = row.get("volume")
    if ads_ok:
        add("Monthly searches", 15 if (vol or 0) >= 1000 else 10 if (vol or 0) >= 100 else 5 if (vol or 0) >= 10 else 0, 15,
            vol if vol is not None else "Google Ads returned no figure for it", "Google Ads (Keyword Planner)", "measured" if vol is not None else "unavailable")
        if vol is None:
            missing.append("search volume for this keyword")
    else:
        missing.append("Google Ads search volume")
        add("Monthly searches", 0, 15, "Not available: Google Ads data is not available", "Google Ads (Keyword Planner)", "unavailable")
    rivals = len(row.get("competitor_pages") or {})
    if serp_ok:
        add("Verified competitors ranking", min(rivals * 3, 10), 10, rivals, "SearXNG search sample (not Google rankings)", "observed")
    else:
        missing.append("search results")
        add("Verified competitors ranking", 0, 10, "Not available: no search results", "SearXNG", "unavailable")
    d = row.get("difficulty")
    if d is not None:
        add("Estimated difficulty", -round(d / 10), 0, d, "QRM estimate from search-result composition (no backlink data)", "estimate")
    if row.get("trend") == "rising":
        add("Searches rising", 5, 5, "rising", "Google Ads 12-month history", "measured")
    if row.get("declining"):
        add("Clicks falling", 3, 3, "clicks fell 30%+ (last 28 days against the 28 before)", "Google Search Console", "measured")
    score = max(0, min(100, sum(c["points"] for c in comps)))
    level = 0 if not missing else 1 if len(missing) == 1 else 2
    if cls["uncertain"]:
        level += 1
    confidence = ("high", "medium", "low")[min(level, 2)]
    return {"score": score, "components": comps, "missing": missing, "confidence": confidence, "note": SCORE_NOTE,
            "summary": f"{score}/100 from {len([c for c in comps if c['kind'] != 'unavailable'])} inputs"
                       + (f"; missing: {', '.join(missing)}" if missing else "")}


def why_lines(detail: dict) -> list[str]:
    return [f"{'+' if c['points'] >= 0 else ''}{c['points']} {c['factor'].lower()}: {c['value']}" for c in detail["components"] if c["points"]] + \
           [f"not scored: {m}" for m in detail["missing"]]


# ============================================================================ opportunity categories
CATEGORY_INFO = {
    "high_value": ("High-value keywords", "Business-relevant searches that already bring clicks or have measured demand."),
    "near_page_one": ("Near page one", "Your page averages position 11-20: a small improvement can reach page one."),
    "low_ctr": ("Low click-through rate", "Seen on page one, but clicked far less than is typical for the position."),
    "declining": ("Declining", "Clicks fell 30% or more in the last 28 days against the 28 before."),
    "top_clicks": ("Bringing clicks", "The searches that already bring visitors: protect these pages."),
    "no_target_page": ("No suitable target page", "Searches you appear for without a page that suits their intent."),
    "unexpected": ("Unexpected searches", "Search Console searches that are not about your services."),
    "cannibalisation": ("Cannibalisation", "Two or more of your pages get impressions for the same search."),
    "competitor_gaps": ("Competitor gaps", "Verified direct competitors appear for these searches; you do not."),
    "missing_pages": ("Missing pages", "Searches with measured demand and no page on your site."),
}
GSC_CATEGORIES = ("near_page_one", "low_ctr", "declining", "top_clicks", "no_target_page", "unexpected", "cannibalisation")


def _ctr(g: dict | None) -> float | None:
    return g["clicks"] / g["impressions"] if g and g.get("impressions") else None


def _kw_item(r: dict, reason: str) -> dict:
    g = r.get("gsc") or {}
    return {"keyword": r["keyword"], "intent": r.get("intent_label"), "intent_uncertain": r.get("intent_uncertain"), "page": (r.get("mapping") or {}).get("page"),
            "decision": (r.get("mapping") or {}).get("decision"), "clicks": g.get("clicks"), "impressions": g.get("impressions"),
            "ctr": round(_ctr(g), 4) if _ctr(g) is not None else None, "position": g.get("position"), "volume": r.get("volume"),
            "score": r.get("score"), "confidence": (r.get("score_detail") or {}).get("confidence"), "reason": reason, "sources": r.get("sources")}


def categories(rows: list[dict], gsc_connected: bool, gsc_reason: str | None = None) -> dict:
    out: dict[str, dict] = {}
    on = [r for r in rows if not r.get("off_topic")]
    biz = [r for r in on if r.get("intent_class") not in ("branded", "navigational")]

    def put(cat: str, items: list[dict], limit: int = 25) -> None:
        label, explain = CATEGORY_INFO[cat]
        out[cat] = {"label": label, "explain": explain, "available": True, "items": items[:limit], "total": len(items)}

    def gsc(r):
        return r.get("gsc") or {}

    put("high_value", [_kw_item(r, "brings clicks" if gsc(r).get("clicks") else f"{r['volume']} monthly searches (Google Ads)")
                       for r in sorted(biz, key=lambda r: (-(gsc(r).get("clicks") or 0), -(r.get("volume") or 0), -r["score"]))
                       if r.get("intent_class") in COMMERCIAL_CLASSES and (gsc(r).get("clicks") or (r.get("volume") or 0) >= 10)])
    put("competitor_gaps", [_kw_item(r, f"{len(r['competitor_pages'])} verified competitor(s) appear; you do not")
                            for r in sorted(biz, key=lambda r: -r["score"]) if r.get("gap")])
    put("missing_pages", [_kw_item(r, (r.get("mapping") or {}).get("reason", "")) for r in sorted(biz, key=lambda r: -r["score"])
                          if (r.get("mapping") or {}).get("decision") == "create"])
    if not gsc_connected:
        reason = gsc_reason or "Search Console is not connected for this project, so these categories cannot be measured. The other categories still work."
        for cat in GSC_CATEGORIES:
            label, explain = CATEGORY_INFO[cat]
            out[cat] = {"label": label, "explain": explain, "available": False, "reason": reason, "items": [], "total": 0}
        return out
    put("near_page_one", [_kw_item(r, f"average position {gsc(r)['position']}") for r in sorted(on, key=lambda r: -(gsc(r).get("impressions") or 0))
                          if gsc(r).get("position") and 10 < gsc(r)["position"] <= 20 and (gsc(r).get("impressions") or 0) >= 10])
    low = []
    for r in sorted(on, key=lambda r: -(gsc(r).get("impressions") or 0)):
        g, c = gsc(r), _ctr(gsc(r))
        if g.get("position") and g["position"] <= 10 and (g.get("impressions") or 0) >= 50 and c is not None and c < expected_ctr(g["position"]) * 0.5:
            low.append(_kw_item(r, f"CTR {c:.1%}; typical at position {g['position']} is about {expected_ctr(g['position']):.1%} (generic curve)"))
    put("low_ctr", low)
    put("declining", [_kw_item(r, "clicks fell 30%+ (28 days against the 28 before)") for r in on if r.get("declining")])
    put("top_clicks", [_kw_item(r, f"{gsc(r)['clicks']} clicks") for r in sorted(on, key=lambda r: -(gsc(r).get("clicks") or 0)) if (gsc(r).get("clicks") or 0) > 0], 15)
    put("no_target_page", [_kw_item(r, (r.get("mapping") or {}).get("reason", "")) for r in sorted(biz, key=lambda r: -(gsc(r).get("impressions") or 0))
                           if (gsc(r).get("impressions") or 0) >= 10 and (r.get("mapping") or {}).get("intent_match") is False])
    put("unexpected", [_kw_item(r, "not about your services") for r in sorted(rows, key=lambda r: -(gsc(r).get("impressions") or 0))
                       if r.get("off_topic") and (gsc(r).get("impressions") or 0) > 0])
    put("cannibalisation", [{**_kw_item(r, f"{len(r['mapping']['cannibalisation'])} of your pages get impressions"), "pages": r["mapping"]["cannibalisation"]}
                            for r in on if (r.get("mapping") or {}).get("cannibalisation")])
    return out


# ============================================================================ the ranked plan
def _perf(rows: list[dict], period: str | None) -> dict | None:
    gs = [r["gsc"] for r in rows if r.get("gsc")]
    if not gs:
        return None
    clicks, imps = sum(g.get("clicks") or 0 for g in gs), sum(g.get("impressions") or 0 for g in gs)
    weighted = [(g["position"], g["impressions"]) for g in gs if g.get("position") and g.get("impressions")]
    pos = round(sum(p * i for p, i in weighted) / sum(i for _, i in weighted), 1) if weighted else None
    return {"clicks": clicks, "impressions": imps, "ctr": round(clicks / imps, 4) if imps else None, "position": pos,
            "period": period, "source": "Google Search Console"}


def _sources(rows: list[dict]) -> list[str]:
    out = set()
    for r in rows:
        if r.get("gsc"):
            out.add("Google Search Console")
        if r.get("volume") is not None:
            out.add("Google Ads (Keyword Planner)")
        if r.get("competitor_pages"):
            out.add("SearXNG search sample (not Google rankings)")
        if ((r.get("mapping") or {}).get("page_source") or "").startswith("on-page"):
            out.add("Website crawl")
        if r.get("service_match"):
            out.add("Business Profile")
    return sorted(out) or ["Website crawl"]


def build_plan(rows: list[dict], *, issues_by_url: dict[str, list[dict]], gsc_connected: bool, period: str | None, limit: int = 40) -> list[dict]:
    """One ranked list. Bands in this order: high-value existing pages, near page one, low CTR, competing pages, technical issues on
    target pages, competitor gaps, missing service/location pages, supporting content. Each keyword is used once, each page/action once."""
    items: list[dict] = []
    used_kw: set[str] = set()
    used_key: set[tuple] = set()
    on = [r for r in rows if not r.get("off_topic") and r.get("intent_class") not in ("branded", "navigational")]

    def push(band: str, key: tuple, group: list[dict], *, reuse: bool = False, **f) -> None:
        group = [r for r in group if reuse or r["keyword"] not in used_kw]
        if not group or key in used_key:
            return
        used_key.add(key)
        if not reuse:
            used_kw.update(r["keyword"] for r in group)
        head = max(group, key=lambda r: ((r.get("gsc") or {}).get("impressions") or 0, r.get("volume") or 0, r["score"]))
        detail = head.get("score_detail") or {}
        conf = f.pop("confidence", None) or detail.get("confidence") or "low"
        items.append({"band": band, "band_label": dict(BANDS)[band], "keyword": head["keyword"], "keywords": [r["keyword"] for r in group][:12],
                      "intent": head.get("intent_label"), "intent_uncertain": bool(head.get("intent_uncertain")),
                      "evidence_source": f.pop("evidence_source", None) or _sources(group),
                      "current_performance": _perf(group, period) if gsc_connected else None,
                      "current_performance_note": None if gsc_connected else "Not available: Search Console is not connected for this project.",
                      "score": head["score"], "score_detail": detail, "confidence": conf, **f})

    def by_page(rs: list[dict]) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = defaultdict(list)
        for r in (r for r in rs if r["keyword"] not in used_kw):  # titles and numbers come only from keywords no earlier item used
            p = (r.get("mapping") or {}).get("page")
            if p:
                out[p].append(r)
        return out

    def gscv(r, k):
        return (r.get("gsc") or {}).get(k) or 0

    if gsc_connected:
        # 1. pages that already earn clicks for business searches and still have room to move up
        pages = by_page([r for r in on if r.get("intent_class") in COMMERCIAL_CLASSES and (r.get("mapping") or {}).get("decision") == "improve"])
        ranked = sorted(pages.items(), key=lambda kv: -sum(gscv(r, "clicks") for r in kv[1]))
        for page, rs in ranked[:6]:
            clicks, imps = sum(gscv(r, "clicks") for r in rs), sum(gscv(r, "impressions") for r in rs)
            room = [r for r in rs if (r.get("gsc") or {}).get("position") and 3 < r["gsc"]["position"] <= 20]  # ranks, but not yet near the top
            if (clicks >= 5 or imps >= 300) and room:
                k = max(room, key=lambda r: gscv(r, "impressions"))
                push("existing_page", (page, "existing"), rs, title=f"Strengthen {page} for “{k['keyword']}”", target_page=page,
                     problem=f"This page already brings {clicks} clicks from {imps} impressions for business searches, but “{k['keyword']}” averages position {k['gsc']['position']}.",
                     action="Expand the page around this search and its related searches: make the title and H1 name the service, answer the questions searchers ask, "
                            "add proof (cases, reviews, credentials you actually hold) and link to it from related pages.",
                     why_it_matters="Improving a page that already earns clicks is the quickest measurable gain: Google already trusts it for this topic.",
                     expected_benefit=_benefit(k, 3), difficulty="Medium: content and on-page changes to one existing page",
                     priority="High" if k["score"] >= 45 else "Medium", measurement=_measure(page, k["keyword"]))
        # 2. near page one
        for page, rs in by_page([r for r in on if (r.get("gsc") or {}).get("position") and 10 < r["gsc"]["position"] <= 20 and gscv(r, "impressions") >= 10]).items():
            k = max(rs, key=lambda r: gscv(r, "impressions"))
            push("near_page_one", (page, "near"), rs, title=f"Move “{k['keyword']}” onto page one", target_page=page,
                 problem=f"{page} averages position {k['gsc']['position']} for “{k['keyword']}” ({gscv(k, 'impressions')} impressions): just off page one, where few people click.",
                 action="Compare the page with the pages ranking above it for this search: cover what they cover, tighten the title and H1 around the search, "
                        "and add internal links to the page using descriptive anchor text.",
                 why_it_matters="Most clicks go to page one. A page already at 11-20 needs less work to move up than a page that does not rank.",
                 expected_benefit=_benefit(k, 8), difficulty="Medium: content improvements and internal links",
                 priority="High" if k["score"] >= 45 and gscv(k, "impressions") >= 100 else "Medium", measurement=_measure(page, k["keyword"]))
        # 3. low CTR
        for page, rs in by_page([r for r in on if (r.get("gsc") or {}).get("position") and r["gsc"]["position"] <= 10 and gscv(r, "impressions") >= 50
                                 and _ctr(r["gsc"]) is not None and _ctr(r["gsc"]) < expected_ctr(r["gsc"]["position"]) * 0.5]).items():
            k = max(rs, key=lambda r: gscv(r, "impressions"))
            c, exp = _ctr(k["gsc"]), expected_ctr(k["gsc"]["position"])
            push("low_ctr", (page, "ctr"), rs, title=f"Raise clicks on “{k['keyword']}”", target_page=page,
                 problem=f"Position {k['gsc']['position']} with {gscv(k, 'impressions')} impressions, but only {c:.1%} click; about {exp:.1%} is typical at that position (generic curve).",
                 action="Rewrite the title tag and meta description so they name the search, the service and a concrete reason to choose you. Check the snippet Google shows.",
                 why_it_matters="The page is already seen; a better snippet can bring more visitors without any ranking change.",
                 expected_benefit=f"Estimate, not a forecast: about {max(0, round(gscv(k, 'impressions') * exp - gscv(k, 'clicks')))} more clicks per period at a typical CTR "
                                  "for the position (generic click-through curve, not this site's data).",
                 difficulty="Low: title and meta description only", priority="High" if gscv(k, "impressions") >= 200 else "Medium",
                 measurement=_measure(page, k["keyword"], "CTR and clicks"))
        # 3b. pages competing for the same search
        for r in [r for r in on if (r.get("mapping") or {}).get("decision") == "consolidate"]:
            pages_ = r["mapping"]["cannibalisation"]
            push("cannibalisation", (r["mapping"]["page"], "consolidate"), [r], title=f"Choose one page for “{r['keyword']}”", target_page=r["mapping"]["page"],
                 problem=f"Search Console shows {len(pages_)} of your pages getting impressions for this search: {', '.join(pages_[:3])}.",
                 action=f"Keep {pages_[0]} as the main page; make the others link to it and focus them on different searches (or merge them if they say the same thing).",
                 why_it_matters="When several pages compete, Google may split visibility between them or show the weaker one.",
                 expected_benefit="Clearer signals for one page; the effect is not predictable in clicks.", difficulty="Medium: content and internal-link changes on 2+ pages",
                 priority="Medium", measurement=_measure(pages_[0], r["keyword"], "which page gets the impressions"))
    # 4. technical and indexability issues on pages that are targets of business searches
    targets: dict[str, list[dict]] = defaultdict(list)  # every target page, including those whose keywords an earlier item used
    for r in on:
        if (r.get("mapping") or {}).get("decision") in ("improve", "consolidate") and r["mapping"].get("page"):
            targets[r["mapping"]["page"]].append(r)
    for page, rs in targets.items():
        problems = issues_by_url.get(page) or []
        if problems:
            worst = sorted(problems, key=lambda i: ["critical", "high", "medium", "low", "info"].index(i["severity"]) if i["severity"] in
                           ("critical", "high", "medium", "low", "info") else 9)
            names = ", ".join(dict.fromkeys(i["rule_id"].replace("_", " ") for i in worst))[:200]
            push("technical", (page, "tech"), rs, reuse=True, title=f"Fix {names} on {page}", target_page=page,
                 problem=f"The latest crawl found {names} on this page, which is the target for “{rs[0]['keyword']}”.",
                 action="Fix the issue first (see Site Audit for the exact rule and evidence); content work on a page that cannot be indexed or loaded is wasted.",
                 why_it_matters="Search engines can only rank a page they can reach and index.",
                 expected_benefit="Removes a blocker; no click estimate is given.", difficulty="Low to medium, depending on the issue",
                 priority="High" if any(i["severity"] in ("critical", "high") or i["category"] == "indexability" for i in problems) else "Medium",
                 evidence_source=["Website crawl (Site Audit)"], confidence="high", measurement=f"Re-crawl and confirm the issue is gone; then watch impressions for {page} in Search Console.")
    # 5. competitor gaps, 6. missing service/location pages, 7. supporting content: one item per topic
    def by_topic(rs):
        out: dict[str, list[dict]] = defaultdict(list)
        for r in (r for r in rs if r["keyword"] not in used_kw):
            out[r.get("cluster") or r["keyword"]].append(r)
        return sorted(out.items(), key=lambda kv: -max(r["score"] for r in kv[1]))

    for topic, rs in by_topic([r for r in on if r.get("gap")])[:8]:
        k = max(rs, key=lambda r: r["score"])
        rivals = sorted({d for r in rs for d in (r.get("competitor_pages") or {})})
        m = k.get("mapping") or {}
        push("competitor_gap", (topic, "gap"), rs, title=f"Compete for “{k['keyword']}”", target_page=m.get("page") or f"New {m.get('new_page_type') or 'page'}: “{k['keyword']}”",
             problem=f"Verified direct competitors ({', '.join(rivals[:3])}) appear in the search sample for this topic; your site does not.",
             action=(f"Improve {m['page']} to cover this topic" if m.get("page") else f"Create a {m.get('new_page_type') or 'page'} for this topic")
                    + ", using the competitors' ranking pages as a checklist of what searchers expect (not as text to copy).",
             why_it_matters="These are searches your real competitors win today, so the demand reaches businesses like yours.",
             expected_benefit="A chance to appear for searches where competitors are visible today; no click estimate is given.",
             difficulty="High: new or substantially expanded content" if not m.get("page") else "Medium: expand an existing page",
             priority="Medium" if k["score"] >= 40 else "Low", measurement=_measure(m.get("page") or "the new page", k["keyword"], "impressions and position"))
    creates = [r for r in on if (r.get("mapping") or {}).get("decision") == "create"]
    for topic, rs in by_topic([r for r in creates if r.get("intent_class") != "informational"])[:8]:
        k = max(rs, key=lambda r: r["score"])
        m = k["mapping"]
        push("missing_page", (topic, "create"), rs, title=f"Create a {m['new_page_type']} for “{k['keyword']}”", target_page=f"New {m['new_page_type']}",
             problem=m["reason"], action=f"Write a {m['new_page_type']} that answers this search: what you offer, for whom, where, proof and a clear next step. "
                                         "Link to it from your main navigation or related service pages.",
             why_it_matters="Without a page that matches the search, the site cannot rank for it, however strong the rest of the site is.",
             expected_benefit=("Measured demand: " + (f"{k['volume']} monthly searches (Google Ads)" if k.get("volume") is not None else
                                                      f"{(k.get('gsc') or {}).get('impressions')} Search Console impressions")) + ". No ranking or traffic is promised.",
             difficulty="High: a new page", priority="Medium" if k["score"] >= 45 else "Low",
             measurement=_measure("the new page", k["keyword"], "impressions, position and clicks"))
    for topic, rs in by_topic([r for r in creates if r.get("intent_class") == "informational"])[:8]:
        k = max(rs, key=lambda r: r["score"])
        push("supporting_content", (topic, "article"), rs, title=f"Write a supporting article on “{k['keyword']}”", target_page="New supporting article",
             problem=k["mapping"]["reason"], action="Write a helpful article that answers the question fully, then link from it to the matching service page.",
             why_it_matters="Answering related questions builds topical coverage and sends readers to your service pages.",
             expected_benefit="Supporting traffic and internal links to service pages; no ranking or traffic is promised.",
             difficulty="Medium: one article", priority="Low" if k["score"] < 50 else "Medium",
             measurement=_measure("the new article", k["keyword"], "impressions and clicks"))
    items.sort(key=lambda i: (BAND_ORDER[i["band"]], PRIO[i["priority"]], -i["score"]))
    for n, i in enumerate(items[:limit], 1):
        i["rank"] = n
    return items[:limit]


def _benefit(r: dict, target: int) -> str:
    g = r.get("gsc") or {}
    if not g.get("impressions"):
        return "Not estimated: no Search Console impressions."
    if (g.get("position") or 99) > 20:
        return f"Not estimated: at average position {g.get('position')} the generic click-through curve says too little to give a number."
    extra = max(0, round(g["impressions"] * expected_ctr(target) - (g.get("clicks") or 0)))
    return (f"Estimate, not a forecast: about {extra} more clicks per period if it reached position {target}, using a generic click-through curve "
            "(not this site's data).")


def _measure(page: str, keyword: str, what: str = "position, impressions and clicks") -> str:
    return (f"Search Console: {what} for “{keyword}” on {page}, comparing the 28 days before the change with the 28 days after it "
            "(the Change History follow-ups on day 10, 28 and 90 can record this).")
