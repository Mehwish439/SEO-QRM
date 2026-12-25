"""AI Recommendations: the configured AI model analyses the project's collected SEO evidence and decides what to recommend.

What is deterministic here (allowed by design): collecting and compacting the evidence, choosing which pages to send within the
token budget, validating the model's JSON, checking that every URL and number it uses exists in the evidence, deduplicating, and
saving. What is *not* rule-based: the problems, the reasoning, the proposed content, the keyword targeting, the links, the priority
and the expected impact. All of those come from the model's answer.

There is no rule-based fallback. When AI is disabled the run says so and creates nothing. When the provider fails the run fails with
the provider's error, nothing is replaced and the existing recommendations are kept.

Evidence sources (each only when the project has it): Business Profile (verified services, target market), the latest crawl
(page text, headings, metadata, schema, internal links), crawler-detected issues, keyword research (keywords, clusters), SERP
observations and analyses, Google Search Console query-page rows, competitor intelligence gaps, PageSpeed results and the
existing recommendations with their status (so the model does not repeat or re-propose work already done)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import GscRow, Issue, Job, Page, PageSpeedResult, Recommendation, SerpReport, Site, User, utcnow
from ..optimization.opportunities import norm_url

log = logging.getLogger("seo.ai_recommend")

TASK = "ai_recommendations"
SOURCE = "ai"
STATE_KEY = "airec:{}"
CHARS_PER_TOKEN = 4  # starting estimate only: each run recalibrates it from the token counts the provider reports
DEFAULT_BUDGET = {"pages": 6, "input_tokens": 4500, "output_tokens": 3500, "tokens_per_minute": 8000, "text_chars": 3500, "expansions": 1}
# Per-request limits of each provider's usual tier. Groq's free tier allows 8,000 tokens per request and per minute; the others
# accept far larger prompts. An administrator can override any value in Settings ("ai_recommendations": {"providers": {...}}).
PROVIDER_BUDGETS = {
    "groq": {},
    "gemini": {"input_tokens": 16000, "output_tokens": 8000, "tokens_per_minute": 250000, "text_chars": 6000, "expansions": 2},
    "anthropic": {"input_tokens": 16000, "output_tokens": 8000, "tokens_per_minute": 30000, "text_chars": 6000, "expansions": 2},
    "openai": {"input_tokens": 16000, "output_tokens": 8000, "tokens_per_minute": 30000, "text_chars": 6000, "expansions": 2},
    "ollama": {"input_tokens": 6000, "output_tokens": 3000, "tokens_per_minute": 1_000_000, "text_chars": 3500, "expansions": 1},
}
LEVELS = ("high", "medium", "low")
EFFORT = {"low": "easy", "medium": "moderate", "high": "hard"}
SEVERITY = {"high": "high", "medium": "medium", "low": "low"}
# measured: the crawler or PageSpeed measured it; search_observed: Google reported it (Search Console, search results);
# business_profile: the owner verified it. The model's own reading of the evidence is kept apart as interpretation.
EVIDENCE_KINDS = {"crawl": "measured", "audit": "measured", "pagespeed": "measured", "search_console": "search_observed",
                  "keyword_research": "search_observed", "serp": "search_observed", "competitors": "search_observed",
                  "business_profile": "business_profile"}
_SOURCE_ALIASES = {"issues_on_this_page": "audit", "site_wide_issues": "audit", "issues": "audit", "page": "crawl", "internal_link_candidates": "crawl",
                   "keyword_clusters": "keyword_research", "search_console_site_wide": "search_console", "competitor_gaps": "competitors",
                   "competitor_intelligence": "competitors", "business_context": "business_profile", "business": "business_profile"}
TECHNICAL = ("Technical SEO", "Website performance", "Indexing and crawlability")
CATEGORIES = ("Technical SEO", "Content SEO", "On-page SEO", "Keyword optimisation", "Internal linking", "Local SEO", "Structured data",
              "Indexing and crawlability", "Website performance", "Conversion optimisation")
_CATEGORY_ALIASES = {"technical": "Technical SEO", "content": "Content SEO", "on-page": "On-page SEO", "onpage": "On-page SEO", "on page": "On-page SEO",
                     "keyword": "Keyword optimisation", "internal link": "Internal linking", "local": "Local SEO", "structured data": "Structured data",
                     "schema": "Structured data", "index": "Indexing and crawlability", "crawl": "Indexing and crawlability",
                     "performance": "Website performance", "speed": "Website performance", "conversion": "Conversion optimisation", "cro": "Conversion optimisation"}
# Steps that belong to another category: a recommendation whose steps fall in a different category mixes unrelated changes.
_STEP_CATEGORY = (
    ("Structured data", re.compile(r"\b(json-ld|schema\.org|schema markup|structured data)\b", re.I)),
    ("On-page SEO", re.compile(r"\b(meta description|title tag|<title>|meta viewport|viewport meta|viewport tag)\b", re.I)),
    ("Indexing and crawlability", re.compile(r"\b(robots\.txt|noindex|canonical tag|rel=\"?canonical|xml sitemap)\b", re.I)),
    ("Website performance", re.compile(r"\b(ttfb|time to first byte|server response time|page cach\w*|cdn|gzip|brotli|minif\w*|lazy[- ]load\w*)\b", re.I)),
    ("Local SEO", re.compile(r"\b(google business profile|nap consistency|local citations?)\b", re.I)),
    ("Internal linking", re.compile(r"\b(internal links?|anchor text)\b", re.I)),
)
_COMPATIBLE = {"Technical SEO": {"Indexing and crawlability", "Website performance", "Structured data"}, "Indexing and crawlability": {"Technical SEO"},
               "On-page SEO": {"Keyword optimisation"}, "Keyword optimisation": {"On-page SEO"}, "Content SEO": {"Keyword optimisation", "On-page SEO"},
               "Local SEO": {"Structured data"}}


class AIRecError(Exception):
    """The AI run failed: the provider's error is the message. Existing recommendations are untouched."""


# ============================================================================ AI availability
def ai_status(db: Session, user: User, provider: str | None = None, model: str | None = None) -> dict:
    """Whether AI can run for this user, and with which provider and model (never the key). ``provider``/``model`` choose one for
    this run only; otherwise the task's route (Settings -> AI Providers) is used."""
    from ..ai_providers import manager
    from ..ai_providers.errors import AIError

    try:
        cfg = manager.resolve(db, user, TASK, provider, model)
    except AIError as exc:
        return {"enabled": False, "reason": str(exc)}
    if cfg.get("provider", "none") == "none":
        return {"enabled": False, "reason": "No AI provider is configured. Add one under AI Providers; recommendations are only generated by AI."}
    fb = cfg.get("_fallback") or {}
    return {"enabled": True, "provider": cfg.get("provider"), "model": cfg.get("model"),
            "fallback": {"provider": fb.get("provider"), "model": fb.get("model")} if fb else None, "fallback_error": cfg.get("_fallback_error")}


def budget_for(db: Session, provider: str | None = None) -> dict:
    """The token budget for one run: the provider's limits, then the administrator's settings (global, then per provider)."""
    from .settings_store import get_setting
    raw = get_setting(db, "ai_recommendations") or {}

    def clean(d) -> dict:
        return {k: v for k, v in (d or {}).items() if k in DEFAULT_BUDGET and isinstance(v, int | float) and not isinstance(v, bool) and v >= 0}
    own = (raw.get("providers") or {}).get(provider or "") if isinstance(raw.get("providers"), dict) else None
    return {**DEFAULT_BUDGET, **PROVIDER_BUDGETS.get(provider or "", {}), **clean(raw), **clean(own), "provider": provider}


def normalize_category(value) -> str | None:
    """One of CATEGORIES, or None when the label names none of them (the recommendation is then rejected)."""
    v = str(value or "").strip()
    for c in CATEGORIES:
        if v.lower() == c.lower() or v.lower().replace("optimization", "optimisation") == c.lower():
            return c
    low = v.lower()
    hits = {c for k, c in _CATEGORY_ALIASES.items() if k in low}
    return hits.pop() if len(hits) == 1 else None


def last_run(db: Session, site_id: int) -> dict:
    from .settings_store import get_private
    return get_private(db, STATE_KEY.format(site_id)) or {}


def _save_state(site_id: int, state: dict) -> None:
    from ..db import session_scope
    from .settings_store import get_private, set_private
    with session_scope() as db:
        prev = get_private(db, STATE_KEY.format(site_id)) or {}
        if state.get("status") != "ok" and prev.get("last_success_at"):
            state["last_success_at"] = prev["last_success_at"]
            state.setdefault("last_success", prev.get("last_success"))
        set_private(db, STATE_KEY.format(site_id), state)


# ============================================================================ evidence
def _latest_crawl(db: Session, site_id: int):
    from .competitors import latest_crawl
    return latest_crawl(db, site_id)


def _keyword_report(db: Session, site: Site) -> dict:
    j = db.scalars(select(Job).where(Job.site_id == site.id, Job.kind == "keyword_research", Job.status == "completed", Job.created_at >= site.created_at)
                   .order_by(Job.id.desc()).limit(1)).first()
    return (j.result or {}) if j else {}


def site_context(db: Session, site: Site, crawl, kw: dict) -> dict:
    from ..audit.rules import RULES
    from . import competitor_intel, market, site_profile

    row = site_profile.current(db, site.id)
    profile = row.profile if row else None
    services = competitor_intel.verified_services(profile)
    mk = market.resolve(db, site, profile=profile)
    issues = []
    if crawl is not None:
        for rule, sev, n in db.execute(select(Issue.rule_id, Issue.severity, func.count(func.distinct(Issue.url))).where(Issue.crawl_id == crawl.id)
                                       .group_by(Issue.rule_id, Issue.severity).order_by(func.count(func.distinct(Issue.url)).desc()).limit(20)):
            issues.append({"issue": RULES[rule].title if rule in RULES else rule, "check": rule, "severity": sev, "pages_affected": n})
    gsc_rows = db.scalar(select(func.count()).select_from(GscRow).where(GscRow.site_id == site.id, GscRow.dataset == "query_page")) or 0
    clusters = [{"topic": c.get("label"), "main_keyword": c.get("head"), "intent": c.get("main_intent"), "search_console_impressions": c.get("impressions"),
                 **({"monthly_searches": c["total_volume"]} if c.get("total_volume") is not None else {}), "page": c.get("matching_page"), "keywords": (c.get("keywords") or [])[:6]}
                for c in (kw.get("clusters") or [])[:12]]
    try:
        ci = competitor_intel.report(db, site, include_content=False)
        comp = {"competitors": [{"name": c["name"], "domain": c["domain"], "classification": c["classification"],
                                 "services": [s["service"] for s in c["by_service"]][:6]} for c in ci["competitors"] if c["active"]][:8],
                "gaps": [{"keyword": g.get("keyword") or g.get("topic"), "competitor": g["competitor"]["name"], "their_url": g.get("competitor_url"),
                          "your_page": g.get("your_page"), "observed": g.get("difference")} for g in ci["gaps"]][:12]}
    except Exception as exc:  # noqa: BLE001 - one missing source must not stop the analysis; it is reported as unavailable
        log.warning("competitor intelligence unavailable: %s", type(exc).__name__)
        comp = {"competitors": [], "gaps": []}
    return {
        "business": {"name": site.name, "website": site.url, "verified_services": [{"service": s["name"], "page": s["page_url"]} for s in services],
                     "services_detected_not_verified": competitor_intel.detected_only(profile)[:10], "target_market": mk.get("label")},
        "crawl": {"crawl_id": crawl.id if crawl else None, "crawled_at": crawl.finished_at.isoformat() if crawl and crawl.finished_at else None,
                  "pages": crawl.pages_crawled if crawl else None},
        "site_wide_issues": issues, "keyword_clusters": clusters, "competitor_intelligence": comp,
        "search_console": {"available": bool(gsc_rows)},
    }


def select_pages(db: Session, site: Site, crawl, ctx: dict, kw: dict, n: int, urls: list[str] | None = None) -> tuple[list[Page], list[str]]:
    """The pages to analyse: the ones asked for, or the pages with the most evidence (verified service pages, Search Console
    impressions, keyword targets). Returns (pages, URLs that were asked for but are not in the latest crawl)."""
    if crawl is None:
        return [], list(urls or [])
    q = select(Page).where(Page.crawl_id == crawl.id, Page.is_html.is_(True))
    if urls:
        wanted = {norm_url(u): u for u in urls}
        pages = [p for p in db.scalars(q) if norm_url(p.url) in wanted]
        found = {norm_url(p.url) for p in pages}
        return pages, [u for k, u in wanted.items() if k not in found]
    imps = dict(db.execute(select(GscRow.page, func.sum(GscRow.impressions)).where(GscRow.site_id == site.id, GscRow.dataset == "query_page", GscRow.page.isnot(None))
                           .group_by(GscRow.page)).all())
    imps = {norm_url(k): v for k, v in imps.items()}
    service_pages = {norm_url(s["page"]) for s in ctx["business"]["verified_services"] if s.get("page")}
    targets = {norm_url(r["mapping"]["page"]) for r in kw.get("keywords") or [] if (r.get("mapping") or {}).get("page")}
    scored = []
    for p in db.scalars(q.where(Page.indexable.is_(True), Page.status_code == 200)):
        k = norm_url(p.url)
        score = (3 if k in service_pages else 0) + (1 if k in targets else 0) + min(3.0, (imps.get(k) or 0) / 100) + (p.pagerank or 0)
        scored.append((score, p))
    scored.sort(key=lambda x: -x[0])
    return [p for _s, p in scored[:n]], []


def page_evidence(db: Session, site: Site, crawl, page: Page, kw: dict, budget: dict, ci_gaps: list[dict]) -> dict:
    from ..audit.rules import RULES
    from . import page_report

    f = page_report.page_facts(db, crawl, page)
    want = norm_url(page.url)
    linked = {norm_url(x["url"]) for x in f["internal_links_out"]}
    candidates = [{"url": u, "title": t, "h1": h} for u, t, h in db.execute(
        select(Page.url, Page.title, Page.h1).where(Page.crawl_id == crawl.id, Page.is_html.is_(True), Page.indexable.is_(True), Page.status_code == 200)
        .order_by(Page.pagerank.desc()).limit(80)) if norm_url(u) != want][:40]
    for c in candidates:
        c["already_linked_from_this_page"] = norm_url(c["url"]) in linked
    issues = [{"issue": RULES[r].title if r in RULES else r, "check": r, "severity": s, "details": {k: v for k, v in (d or {}).items()
                                                                                                    if isinstance(v, str | int | float | bool)}}
              for r, s, d in db.execute(select(Issue.rule_id, Issue.severity, Issue.details).where(Issue.crawl_id == crawl.id, Issue.url == page.url))][:25]
    gsc = page_report.gsc_for_page(db, site.id, page.url)
    gsc_out = ({"period": f"{gsc['start']} to {gsc['end']}", "page_totals": {k: gsc["page_totals"][k] for k in ("clicks", "impressions", "ctr", "position")},
                "queries": [{k: q[k] for k in ("query", "clicks", "impressions", "ctr", "position")} | ({"also_shown_pages": [x["page"] for x in q["also_shown"]]}
                                                                                                    if q.get("also_shown") else {}) for q in gsc["queries"][:20]]}
               if gsc.get("available") else {"available": False, "note": gsc.get("message")})
    def shown(r):
        return norm_url((r.get("gsc") or {}).get("page") or "")
    # keywords the research assigned to this page, and keywords Google already shows this page for
    kws = [r for r in kw.get("keywords") or [] if norm_url(((r.get("mapping") or {}).get("page")) or r.get("target_url") or "") == want or shown(r) == want]
    kws.sort(key=lambda r: -((r.get("gsc") or {}).get("impressions") or 0))
    kws = kws[:15]
    kw_out = []
    for r in kws:
        g = r.get("gsc") or {}
        row = {"keyword": r["keyword"], "intent": r.get("intent_label") or r.get("intent"),
               "research_assigned_this_page": norm_url(((r.get("mapping") or {}).get("page")) or r.get("target_url") or "") == want}
        if g.get("impressions") is not None:
            row["search_console_site_wide"] = {"impressions": g.get("impressions"), "clicks": g.get("clicks"), "position": g.get("position"),
                                               "page_google_shows": g.get("page"), "is_this_page": shown(r) == want}
        else:
            row["search_console_site_wide"] = "Not available (the site has no Search Console data for this keyword)"
        if r.get("volume") is not None:
            row["monthly_searches"] = r["volume"]
        kw_out.append(row)
    serp_out = []
    for r in kws[:5]:
        rep = db.scalars(select(SerpReport).where(SerpReport.site_id == site.id, func.lower(SerpReport.keyword) == r["keyword"].lower())
                         .order_by(SerpReport.id.desc()).limit(1)).first()
        if rep is not None:
            serp_out.append({"keyword": rep.keyword, "observed": rep.collected_at.date().isoformat() if rep.collected_at else None, "provider": rep.provider,
                             "top_results": [{"position": x.get("position"), "url": x.get("url"), "title": x.get("title")}
                                             for x in ((rep.result or {}).get("results") or [])[:6] if isinstance(x, dict)]})
    psi = db.scalars(select(PageSpeedResult).where(PageSpeedResult.site_id == site.id, PageSpeedResult.url.in_({page.url, page.url.rstrip("/"), page.url.rstrip("/") + "/"}))
                     .order_by(PageSpeedResult.id.desc()).limit(1)).first()
    psi_out = {"strategy": psi.strategy, "measured": psi.created_at.date().isoformat(), "data": {k: v for k, v in (psi.data or {}).items()
                                                                                                 if isinstance(v, int | float | str) or k in ("scores", "metrics")}} if psi else None
    existing = [{"title": r.title, "status": r.status, "source": r.source, "change": (r.fix or "")[:160]}
                for r in db.scalars(select(Recommendation).where(Recommendation.site_id == site.id, Recommendation.url.in_({page.url, page.url.rstrip("/"), page.url.rstrip("/") + "/"}))
                                    .order_by(Recommendation.priority.desc()).limit(25))]
    text = (page.text or "")[: int(budget["text_chars"])]
    return {
        "page": {"url": page.url, "status_code": f["status_code"], "indexable": f["indexable"], "indexability_reason": f["indexability_reason"],
                 "title": f["title"], "title_length": len(f["title"] or ""), "meta_description": f["meta_description"], "meta_description_length": len(f["meta_description"] or ""),
                 "h1": f["h1"], "h1_count": f["h1_count"], "canonical": f["canonical"], "meta_robots": f["meta_robots"], "word_count": f["word_count"],
                 "headings": [f"H{h['level']}: {h['text']}" for h in f["headings"]], "schema_types": f["schema_types"], "calls_to_action": f["ctas"][:8],
                 "internal_links_out": f["internal_links_out"][:30], "internal_links_in_count": f["internal_links_in_count"],
                 "internal_links_in": f["internal_links_in"][:15], "images_missing_alt": f["images_missing_alt"], "response_ms": page.response_ms,
                 "text": text, "text_truncated": len(page.text or "") > len(text)},
        "issues_on_this_page": issues, "search_console": gsc_out, "keyword_research": kw_out, "serp": serp_out,
        "competitor_gaps": [g for g in ci_gaps if norm_url(g.get("your_page") or "") == want][:6], "pagespeed": psi_out,
        "internal_link_candidates": candidates, "existing_recommendations": existing,
    }


# ============================================================================ prompts
SYSTEM = ("You are a senior SEO consultant. You analyse the evidence you are given and decide yourself what is wrong, what matters and what "
          "to do. You never invent data: every number, ranking, search volume, competitor fact or quote you use must be in DATA, attached to "
          "the same keyword or page it belongs to in DATA. You never forecast rankings, traffic, click-through rates or conversions. You "
          "answer with one JSON object only.")

INSTRUCTION = """Analyse this page of the business's website using the DATA below (the page's actual text, headings and metadata, crawler-detected issues,
Search Console queries, keyword research, search results, competitor gaps, PageSpeed and the recommendations that already exist).
business_context.unavailable_sources lists evidence this project does not have: do not make claims that would need it.

How to read the figures:
- search_console.queries are this page's own query rows (impressions, clicks, ctr as a fraction, average position).
- keyword_research[].search_console_site_wide is the whole website's figure for that keyword and names the page Google shows for it
  (page_google_shows). When is_this_page is false, the figure belongs to that other page, not to this one: say so.
- Keep every figure with its own keyword and page. Never move a number from one keyword or page to another.
- response_ms is the crawler's measured server response time (time to first byte, TTFB). TTFB is NOT a Core Web Vital. The Core Web
  Vitals are LCP, INP and CLS, measured by PageSpeed/CrUX; TTFB can delay LCP. Do not claim any Core Web Vital value or pass/fail state
  unless DATA.pagespeed contains it. Do not claim that a change will improve rankings; you may say it removes a problem.

Decide for yourself:
- what is actually wrong with this page or why it underperforms (for example queries it is shown for but rarely clicked, intent it does not answer,
  services or locations of the business it does not make clear, technical problems that matter);
- which keywords are worth targeting on this page, given the verified services, the target market and the evidence;
- whether the page Google shows for the target searches is the right page (cannibalisation), and what this page lacks for those searches
  compared with what the searcher needs (sections, answers, proof, local relevance);
- what competitors do better, where DATA shows it;
- what should change, in what order, and what is worth the effort.

Rules:
- One category per recommendation, exactly one of: {categories}.
  Never mix unrelated changes: a server/performance fix, a viewport fix, a title change, a schema change and an internal link are separate
  recommendations. Steps must all belong to the recommendation's category.
- Base every recommendation on evidence in DATA and quote it in "evidence" (source + the fact with its exact figures). Your own reading of
  the evidence goes in "problem" and "why_it_matters", not in "evidence".
- Write implementation-ready output. A title change, a meta description change and an H1 change are separate recommendations, each with
  the exact text in "proposed" (plain text, no HTML tags) and the existing text in "current". Titles: at most 60 characters. Meta descriptions:
  120-158 characters. Count the characters before you answer.
- Where the evidence supports content work, write it in "full_content" (Markdown): the sections with their H2/H3 headings and complete
  paragraphs, FAQs with questions AND answers, and say in "element" where it goes (after which existing heading). Never write "add more
  content" or similar instead of the content itself. Only include elements the evidence calls for.
- Write content only from facts about the business that DATA contains. Never invent an address, phone number, opening hours, prices,
  price range, ratings or reviews (also not in structured data): write [CONFIRM: ...] for anything only the owner can confirm.
- A technical change with no text to replace (server, caching, redirects) may leave "proposed" empty; its "steps" are then the change.
- Internal links: source_url and destination_url must both be URLs from DATA (the page or internal_link_candidates); give the anchor text and the
  sentence that contains it. Do not propose links that already exist.
- Do not repeat an existing recommendation that is applied, verified or rejected, and do not propose what the page already does.
- expected_impact: describe the outcome in words (what problem is removed, what searchers or Google will see) and the uncertainty. No
  numeric forecasts: no predicted CTR, positions, traffic, leads or percentages.
- No keyword stuffing; no guarantees; do not invent search volumes, rankings, traffic, reviews, prices or competitor facts.
- Return between 1 and {max_recs} recommendations, the most valuable first; fewer is better than generic.

Return ONLY this JSON object:
{"assessment": "2-4 sentences on what is wrong with this page and why, citing DATA figures with their own keyword/page",
 "recommendations": [{
   "title": "short specific title",
   "category": "one category from the list",
   "objective": "the one outcome this change achieves",
   "problem": "the actual problem identified (your interpretation of the evidence)",
   "evidence": [{"source": "crawl|search_console|audit|keyword_research|serp|competitors|pagespeed|business_profile", "fact": "a fact quoted from DATA"}],
   "why_it_matters": "why it matters for this business now",
   "url": "the exact affected URL from DATA",
   "element": "what is changed and where",
   "current": "the existing content or configuration quoted from DATA, or 'Not present'",
   "proposed": "the exact replacement or addition",
   "full_content": "complete ready-to-use Markdown when the change is content, otherwise null",
   "keywords": {"primary": "keyword or null", "secondary": ["..."]},
   "internal_links": [{"source_url": "...", "destination_url": "...", "anchor_text": "...", "sentence": "..."}],
   "steps": ["exact implementation steps, all in this category"],
   "depends_on": ["title of another recommendation in this answer that must be done first"],
   "priority": "high|medium|low",
   "priority_reason": "why this priority, from the evidence",
   "expected_impact": {"level": "high|medium|low", "outcome": "what should change, in words", "uncertainty": "what could prevent it / what is unknown"},
   "effort": "low|medium|high",
   "confidence": "high|medium|low",
   "validation_steps": ["how to check it worked"]
 }]}"""

REPAIR = ("\n\nYour previous answer was rejected by the validator for these reasons:\n{reasons}\nAnswer again with the same JSON format. Fix "
          "these problems: keep every figure with its own keyword or page exactly as in DATA, remove forecasts, keep one category per "
          "recommendation. Return at most {n} recommendations.")

PRIORITY_INSTRUCTION = """You are given the recommendations produced for this website by separate page analyses, with their evidence, and the
business context. Decide the order of work across the whole website. Weigh: potential impact, Search Console performance, ranking
opportunity (pages already shown but rarely clicked or ranking just outside the first page), technical severity, search intent, business
relevance (verified services and target market), effort, and dependencies between recommendations. Use only the evidence given, keep every
figure with its own keyword or page, and make no forecasts. A crawler issue's severity and the number of pages it affects are facts:
do not call a low-severity issue high-impact unless other evidence (for example Search Console figures) shows why. Return ONLY JSON:
{"summary": "2-3 sentences: what to do first and why",
 "order": [{"id": "the recommendation id", "priority": "high|medium|low", "score": 0-100, "reason": "why it is placed here, citing its evidence",
            "why_now": "why it should be done at this point", "depends_on": ["ids that must be done first"]}]}
Include every id exactly once, highest score first."""

EXPAND_INSTRUCTION = """Write the complete content for this recommendation, for the page in DATA. Use only facts about the business that DATA
contains; mark anything only the owner can confirm as [CONFIRM: ...]. Match the searcher's intent for the keywords. Write ready-to-publish
Markdown: H2/H3 headings, complete paragraphs, and FAQs with questions AND answers where they help the searcher. No forecasts, no guarantees,
no invented figures. Return ONLY JSON: {"full_content": "the Markdown", "placement": "after which existing heading it goes"}"""


def max_recs(budget: dict | None) -> int:
    """How many recommendations one answer can hold within the output budget (reasoning models spend part of it thinking)."""
    out = int((budget or DEFAULT_BUDGET)["output_tokens"])
    return 6 if out >= 6000 else 4 if out >= 4500 else 3


def page_prompt(ctx: dict, ev: dict, budget: dict | None = None) -> str:
    return INSTRUCTION.replace("{max_recs}", str(max_recs(budget))).replace("{categories}", ", ".join(CATEGORIES)) + "\n\nDATA:\n" + json.dumps({"business_context": ctx, **ev}, ensure_ascii=False, default=str, separators=(",", ":"))


def input_limit(budget: dict) -> int:
    """Input tokens one request may use: the configured input budget, but never more than the provider's per-request limit
    (tokens_per_minute, with a margin) minus the output tokens reserved for the answer."""
    per_request = int(budget["tokens_per_minute"] * 0.92) - int(budget["output_tokens"])
    return max(1500, min(int(budget["input_tokens"]), per_request))


SHRINK = (  # (what is shortened, how): applied in order until the prompt fits; the page's own facts are kept longest
    lambda ctx, ev: _cut_list(ev, "internal_link_candidates", 15),
    lambda ctx, ev: _cut_text(ev, 2000),
    lambda ctx, ev: _cut_list(ev["page"], "internal_links_out", 15),
    lambda ctx, ev: _cut_list(ev["page"], "internal_links_in", 8),
    lambda ctx, ev: _cut_list(ev, "existing_recommendations", 10),
    lambda ctx, ev: _cut_list(ctx, "keyword_clusters", 5),
    lambda ctx, ev: _cut_list(ctx, "site_wide_issues", 8),
    lambda ctx, ev: _cut_list(ev, "keyword_research", 8),
    lambda ctx, ev: _cut_list(ev, "internal_link_candidates", 10),
    lambda ctx, ev: _cut_text(ev, 1200),
    lambda ctx, ev: _cut_list(ev["search_console"], "queries", 10) if isinstance(ev["search_console"], dict) else False,
    lambda ctx, ev: _cut_list(ev["page"], "headings", 20),
    lambda ctx, ev: _cut_list(ctx["competitor_intelligence"], "gaps", 5),
    lambda ctx, ev: _cut_list(ev, "internal_link_candidates", 6),
    lambda ctx, ev: _cut_text(ev, 700),
    lambda ctx, ev: _cut_list(ev["page"], "internal_links_out", 8),
    lambda ctx, ev: _cut_list(ev["page"], "internal_links_in", 5),
    lambda ctx, ev: _cut_cluster_keywords(ctx, 3),
    lambda ctx, ev: _cut_list(ctx, "keyword_clusters", 3),
    lambda ctx, ev: _cut_list(ev, "keyword_research", 5),
    lambda ctx, ev: _cut_list(ev, "existing_recommendations", 6),
    lambda ctx, ev: _cut_list(ctx, "site_wide_issues", 5),
    lambda ctx, ev: _cut_list(ctx["business"], "services_detected_not_verified", 0),
    lambda ctx, ev: _cut_list(ev, "issues_on_this_page", 10),
)


def _cut_cluster_keywords(ctx: dict, n: int) -> bool:
    cut = False
    for c in ctx.get("keyword_clusters") or []:
        cut = _cut_list(c, "keywords", n) or cut
    return cut


def _cut_list(d: dict, key: str, n: int) -> bool:
    if isinstance(d.get(key), list) and len(d[key]) > n:
        d[key] = d[key][:n]
        return True
    return False


def _cut_text(ev: dict, n: int) -> bool:
    if len(ev["page"]["text"]) > n:
        ev["page"]["text"], ev["page"]["text_truncated"] = ev["page"]["text"][:n], True
        return True
    return False


def fit(ctx: dict, ev: dict, budget: dict, chars_per_token: float = CHARS_PER_TOKEN) -> str:
    """The page prompt, shortened step by step (link candidates, page text, link lists, older context) until it fits the
    per-request input limit. Search Console and keyword rows are among the last things shortened. ``chars_per_token`` is the
    run's calibrated ratio (from the provider's reported usage). ``ctx`` and ``ev`` are copied: one attempt's shortening does not
    affect the next page or the validation, which uses the full evidence."""
    import copy
    ctx, ev = copy.deepcopy(ctx), copy.deepcopy(ev)
    limit = input_limit(budget) * chars_per_token - len(SYSTEM)
    prompt = page_prompt(ctx, ev, budget)
    for step in SHRINK:
        if len(prompt) <= limit:
            break
        if step(ctx, ev):
            prompt = page_prompt(ctx, ev, budget)
    return prompt


def stated_limit(message: str) -> tuple[int, int] | None:
    """(limit, requested) tokens when the provider's error states them, e.g. Groq's "Limit 8000, Requested 8712"."""
    m = re.search(r"Limit\s+(\d+)\D+Requested\s+(\d+)", message or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


# ============================================================================ validation
CLOSED_STATUSES = ("applied", "verified", "rejected", "dismissed")
# Fixed reference values the prompt itself names (title/meta lengths, Core Web Vitals thresholds): numbers the model may repeat.
_REFERENCE_NUMBERS = "60 120 158 160 70 15 90 2.5 200 500 0.1 0.25 800 1800 24/7"
_METRIC_WORDS = re.compile(r"impression|click|position|rank|ctr|click-through|searches|search volume|%|percent", re.I)
_TEXT_NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")
_SENTENCE_END = re.compile(r"(?<!\d)\.(?=\s|$)|;|\n|(?<=\))\s*,\s*(?=and\b)")
_CWV_MISUSE = (
    re.compile(r"\b(ttfb|time to first byte|server response(?: time)?)\s+(?:\([^)]*\)\s+)?(?:is|are|counts as|as|remains)\s+(?:also\s+)?"
               r"(?:a|an|one of the|part of the|among the|one of)?\s*(?:key\s+|important\s+|critical\s+)?core web vitals?", re.I),
    re.compile(r"core web vitals?\b[^.;]{0,50}?\b(include|includes|including|such as|like|consider|considers|measure|measures|metric)\b[^.;]{0,50}?"
               r"\b(ttfb|time to first byte|server response)", re.I),
    re.compile(r"\b(ttfb|time to first byte|server response(?: time)?)\s*\((?:a |the )?core web vital", re.I),
    re.compile(r"core web vitals?[^.;(]{0,12}\(([^)]*?)\b(ttfb|time to first byte)\b", re.I),
    re.compile(r"core web vitals?\s+(?:metric\s+)?(ttfb|time to first byte)\b", re.I),
)
_CWV_STATE = re.compile(r"\b(fail\w*|pass\w*|poor)\b[^.;]{0,30}core web vitals?|core web vitals?[^.;]{0,30}\b(fail\w*|pass\w*|poor)\b", re.I)
_GUARANTEE = re.compile(r"\bguarantee[sd]?\b|\b(rank|ranking|be|appear)\s+(#\s?1|number one|first)\b|\btop of google\b", re.I)
_RANK_CLAIM = re.compile(r"\b(improv\w*|boost\w*|increas\w*|rais\w*|higher|better|lift\w*)\s+(?:\w+\s+){0,2}(rankings?|positions?)\b"
                         r"|\brank(?:s|ing)?\s+(higher|better)\b", re.I)
_FORECAST = re.compile(r"\d[\d.,]*\s?(%|percent|x\b)|\b(top[- ]?\d+|page (one|1)|first page|position \d|double|triple|\d+\s*(more|additional|extra)\s+"
                       r"(clicks?|visits?|visitors?|leads?|calls?|sessions?|conversions?))\b", re.I)
_FUTURE = re.compile(r"\b(will|could|would|should|may|might|expect\w*|likely|potential\w*|up to|rise|raise|increase|grow|reach|boost|improv\w*)\b", re.I)
_GENERIC = re.compile(r"^\s*(add|improve|optimi[sz]e|update|enhance|create|write|expand|fix)\b.{0,40}\b(content|keywords?|seo|copy|page|text|it)\s*\.?\s*$", re.I)


def _norm_level(v) -> str | None:
    v = str(v or "").strip().lower()
    return v if v in LEVELS else None


def _canon(x) -> str | None:
    try:
        f = float(str(x).replace(",", "").rstrip("%").strip())
    except (TypeError, ValueError):
        return None
    return f"{round(f, 2):g}"


def _forms(v, fraction: bool = False) -> set[str]:
    """How a figure may be written: as stored, rounded, and (for a CTR stored as a fraction) as a percentage."""
    if not isinstance(v, int | float) or isinstance(v, bool):
        return set()
    out = {_canon(v), _canon(round(v, 1)), _canon(round(v))}
    if fraction:
        out |= {_canon(v * 100), _canon(round(v * 100, 1)), _canon(round(v * 100))}
    return {x for x in out if x}


def metric_index(ev: dict) -> dict[str, dict]:
    """keyword -> its figures, split into this page's own Search Console rows and site-wide figures that belong to another page."""
    idx: dict[str, dict] = {}

    def entry(kw) -> dict | None:
        k = str(kw or "").strip().lower()
        return idx.setdefault(k, {"values": set(), "page_values": set(), "other_page_values": set(), "other_page": None}) if len(k) >= 3 else None
    sc = ev.get("search_console") if isinstance(ev.get("search_console"), dict) else {}
    totals = sc.get("page_totals") or {}
    page_totals = _forms(totals.get("clicks")) | _forms(totals.get("impressions")) | _forms(totals.get("position")) | _forms(totals.get("ctr"), fraction=True)
    for q in sc.get("queries") or []:
        e = entry(q.get("query"))
        if e is not None:
            vals = _forms(q.get("clicks")) | _forms(q.get("impressions")) | _forms(q.get("position")) | _forms(q.get("ctr"), fraction=True)
            e["values"] |= vals
            e["page_values"] |= vals
    for r in ev.get("keyword_research") or []:
        e = entry(r.get("keyword"))
        if e is None:
            continue
        sw = r.get("search_console_site_wide")
        if isinstance(sw, dict):
            vals = _forms(sw.get("impressions")) | _forms(sw.get("clicks")) | _forms(sw.get("position"))
            e["values"] |= vals
            if not sw.get("is_this_page"):
                e["other_page_values"] |= vals
                e["other_page"] = sw.get("page_google_shows")
            else:
                e["page_values"] |= vals
        e["values"] |= _forms(r.get("monthly_searches"))
    out = {k: v for k, v in idx.items() if v["values"]}
    if out:
        out["\x00page_totals"] = {"values": set(), "page_values": page_totals, "other_page_values": set(), "other_page": None, "totals": page_totals}
    return out


def _sentence(text: str, pos: int) -> tuple[int, int]:
    start = 0
    for m in _SENTENCE_END.finditer(text, 0, pos):
        start = m.end()
    m = _SENTENCE_END.search(text, pos)
    return start, (m.start() if m else len(text))


def association_errors(text: str, idx: dict[str, dict]) -> list[str]:
    """Figures written next to a keyword that, in the data, belong to a different keyword, and site-wide figures of another page
    attributed to "this page". Figures that belong to no keyword are left to the grounding check."""
    if not text or not idx:
        return []
    low = text.lower()
    taken = [False] * len(low)
    mentions: list[tuple[int, int, str]] = []
    for kw in sorted(idx, key=len, reverse=True):
        for m in re.finditer(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])", low):
            if not any(taken[m.start():m.end()]):
                mentions.append((m.start(), m.end(), kw))
                taken[m.start():m.end()] = [True] * (m.end() - m.start())
    errors: list[str] = []
    page_values = set().union(*(e["page_values"] for e in idx.values()))
    page_totals = (idx.get("\x00page_totals") or {}).get("totals") or set()
    mentions = [m for m in mentions if not m[2].startswith("\x00")]
    for n in _TEXT_NUMBER.finditer(text):
        c = _canon(n.group())
        if c in (None, "0", "1"):
            continue
        s0, s1 = _sentence(text, n.start())
        around = text[max(s0, n.start() - 30): min(s1, n.end() + 30)]
        if not _METRIC_WORDS.search(around):
            continue  # a length, a count of pages, a year: not a keyword metric
        owners = {kw for kw, e in idx.items() if c in e["values"]}
        if not owners or c in page_totals:
            continue  # not a keyword figure, or the page's own total (which belongs to the page, whatever keyword is near)
        near = sorted((a - n.end() if a >= n.end() else n.start() - b, kw) for a, b, kw in mentions if s0 <= a < s1)
        if near:
            close = {kw for d, kw in near if d <= near[0][0] + 12}
            if not close & owners:
                errors.append(f"\"{n.group()}\" is given for \"{near[0][1]}\", but in the data it is a figure of \"{sorted(owners)[0]}\"")
                continue
        sentence = low[s0:s1]
        if "this page" in sentence and c not in page_values and any(c in idx[kw]["other_page_values"] for kw in owners) \
                and not re.search(r"homepage|home page|another page|other page|instead|not this page|site-wide|whole site|website", sentence):
            other = next(idx[kw]["other_page"] for kw in owners if c in idx[kw]["other_page_values"])
            errors.append(f"\"{n.group()}\" is attributed to this page, but in the data it is the site-wide figure of {other}")
    return errors


def forecast_errors(text: str) -> list[str]:
    """Numeric predictions (CTR, positions, traffic, leads, percentages) stated as what a change will bring."""
    out = []
    seen = set()
    for m in _FORECAST.finditer(text or ""):
        s0, s1 = _sentence(text, m.start())
        if (s0, s1) not in seen and _FUTURE.search(text[s0:s1]):
            seen.add((s0, s1))
            out.append(f"forecasts \"{text[s0:s1].strip()[:120]}\" (no prediction is supported by the data)")
    return out[:2]


def claim_errors(text: str, has_pagespeed: bool, page_copy: bool = False) -> list[str]:
    """Statements that are wrong or unsupported whatever the data: TTFB called a Core Web Vital, Core Web Vitals results without
    PageSpeed data, guarantees, promised ranking gains and numeric forecasts. ``page_copy``: text written for the website, where
    the business may describe what its services do; only technical misstatements and guarantees are refused there."""
    out = [] if page_copy else forecast_errors(text)
    if any(p.search(text or "") for p in _CWV_MISUSE):
        out.append("calls TTFB/server response time a Core Web Vital (the Core Web Vitals are LCP, INP and CLS)")
    if not has_pagespeed and _CWV_STATE.search(text or ""):
        out.append("states a Core Web Vitals result, but there is no PageSpeed data")
    if _GUARANTEE.search(text or ""):
        out.append("makes a guarantee or a #1 ranking claim")
    if not page_copy and _RANK_CLAIM.search(text or ""):
        out.append("claims a ranking improvement the data cannot show")
    return out


def _grounding(ctx: dict, ev: dict) -> str:
    """The text every number must come from: the data sent to the model, CTR fractions also written as percentages, and the
    reference values the instructions name."""
    data = json.dumps({"business_context": ctx, **ev}, ensure_ascii=False, default=str)
    pct = []
    sc = ev.get("search_console") if isinstance(ev.get("search_console"), dict) else {}
    for row in [*(sc.get("queries") or []), sc.get("page_totals") or {}]:
        if isinstance(row.get("ctr"), int | float):
            pct.extend(sorted(_forms(row["ctr"], fraction=True)))
    return data + " " + " ".join(pct) + " " + _REFERENCE_NUMBERS


_SCHEMA_KEYS_FREE = {"@context", "@type", "@id", "type", "dayofweek", "addresscountry", "inlanguage"}


def unconfirmed_values(text: str, grounding: str) -> list[str]:
    """Values in JSON or JSON-LD the model proposes (addresses, phone numbers, hours, price ranges) that are not in the data and are
    not marked [CONFIRM: ...]. Schema vocabulary (@type, day names) is not a business fact."""
    found: list[str] = []
    low = grounding.lower()
    for block in re.findall(r"\{[\s\S]*\}", text or ""):
        try:
            data = json.loads(block)
        except ValueError:
            continue

        def walk(v, key=""):
            if isinstance(v, dict):
                for k, x in v.items():
                    walk(x, str(k))
            elif isinstance(v, list):
                for x in v:
                    walk(x, key)
            elif isinstance(v, str | int | float) and not isinstance(v, bool) and key.lower() not in _SCHEMA_KEYS_FREE:
                sv = str(v).strip()
                if sv and "[confirm" not in sv.lower() and not sv.lower().startswith("https://schema.org") \
                        and not re.search(r"(?<![a-z0-9])" + re.escape(sv.lower()) + r"(?![a-z0-9])", low):
                    found.append(f"{key}: {sv}"[:120])
        walk(data)
    return list(dict.fromkeys(found))


def mixed_categories(category: str, steps: list[str], element: str) -> list[str]:
    """Other categories the implementation steps belong to (unrelated changes combined in one recommendation)."""
    text = " ".join([element, *steps])
    allowed = {category} | _COMPATIBLE.get(category, set())
    return [c for c, rx in _STEP_CATEGORY if c not in allowed and rx.search(text)]


def _list(v, n: int, size: int = 600) -> list[str]:
    return [str(x).strip()[:size] for x in (v if isinstance(v, list) else []) if str(x).strip()][:n]


def validate(parsed, ev: dict, ctx: dict, site_url: str) -> tuple[list[dict], list[str]]:
    """Keep the model's recommendations that are well-formed, grounded and accurate. Anything inaccurate is rejected (or, for evidence
    items, a link or a forecast in expected_impact, removed) and the reason is recorded: nothing is corrected with invented content."""
    from ..optimization.optimizer import unsupported_numbers

    notes: list[str] = []
    if not isinstance(parsed, dict) or not isinstance(parsed.get("recommendations"), list):
        raise ValueError("The answer is not a JSON object with a 'recommendations' list.")
    grounding = _grounding(ctx, ev)
    idx = metric_index(ev)
    has_psi = bool(ev.get("pagespeed"))
    allowed = {norm_url(ev["page"]["url"]), norm_url(site_url)} | {norm_url(c["url"]) for c in ev["internal_link_candidates"]} \
        | {norm_url(x["url"]) for x in ev["page"]["internal_links_out"]}
    closed = [x for x in ev.get("existing_recommendations") or [] if x.get("status") in CLOSED_STATUSES]
    out: list[dict] = []
    kinds_seen: set[tuple[str, str]] = set()
    for i, r in enumerate(parsed["recommendations"]):
        tag = f"#{i + 1}"
        if not isinstance(r, dict):
            notes.append(f"{tag}: not an object, rejected")
            continue
        steps = _list(r.get("steps") or r.get("technical_steps"), 12)
        imp = r.get("expected_impact") if isinstance(r.get("expected_impact"), dict) else {"outcome": str(r.get("expected_impact") or "")}
        outcome = str(imp.get("outcome") or imp.get("estimate") or "").strip()
        # the change itself: replacement text, or (for content) the complete content, or (for technical work) at least two concrete steps
        change_without_text = (normalize_category(r.get("category")) in TECHNICAL and len(steps) >= 2) or len(str(r.get("full_content") or "").strip()) >= 200
        missing = [k for k in ("title", "objective", "problem", "url", *(() if change_without_text else ("proposed",))) if not str(r.get(k) or "").strip()]
        missing += [k for k, v in (("steps", steps), ("expected_impact", outcome or _norm_level(imp.get("level")))) if not v]
        if missing:
            notes.append(f"{tag}: missing {', '.join(missing)}, rejected")
            continue
        category = normalize_category(r.get("category"))
        if category is None:
            notes.append(f"{tag}: category \"{str(r.get('category'))[:40]}\" is not one of the allowed categories, rejected")
            continue
        if norm_url(str(r["url"])) not in allowed:
            notes.append(f"{tag}: URL {str(r['url'])[:200]} is not in the evidence, rejected")
            continue
        element = str(r.get("element") or "").strip()[:200]
        mixed = mixed_categories(category, steps, element)
        if mixed:
            notes.append(f"{tag}: a {category} recommendation whose steps also belong to {', '.join(mixed)} (unrelated changes combined), rejected")
            continue
        ev_items = []
        for e in r.get("evidence") or []:
            if not (isinstance(e, dict) and str(e.get("fact") or "").strip()):
                continue
            fact, src = str(e["fact"]).strip()[:600], str(e.get("source") or "").strip().lower()
            src = _SOURCE_ALIASES.get(src, src)  # the model named the DATA section it quoted: that section's source
            if src not in EVIDENCE_KINDS:
                notes.append(f"{tag}: evidence with unknown source \"{src[:30]}\" removed")
                continue
            bad = unsupported_numbers(fact, grounding)
            wrong = association_errors(fact, idx)
            if bad or wrong:
                notes.append(f"{tag}: evidence removed: " + ("; ".join(wrong[:2]) if wrong else f"numbers not in the data ({', '.join(bad[:3])})"))
                continue
            ev_items.append({"source": src, "fact": fact, "kind": EVIDENCE_KINDS[src]})
        if not ev_items:
            notes.append(f"{tag}: no accurate evidence from the data, rejected")
            continue
        proposed = str(r.get("proposed") or "").strip()
        current = str(r.get("current") or "").strip()
        extra = f" {len(_strip_tags(proposed))} {len(current)} {len(proposed.split())}"
        prose = {k: str(r.get(k) or "").strip() for k in ("objective", "problem", "why_it_matters", "priority_reason")}
        problems = []
        for k, v in prose.items():
            wrong = association_errors(v, idx)
            bad = unsupported_numbers(v, grounding + extra)
            if wrong:
                problems.append(f"{k}: {'; '.join(wrong[:2])}")
            elif bad:
                problems.append(f"{k}: numbers not in the data ({', '.join(bad[:3])})")
        claims_text = " ".join([*prose.values(), str(imp.get("uncertainty") or ""), " ".join(steps)])
        outcome_claims = [c for c in claim_errors(outcome, has_psi) if not c.startswith("forecasts")]  # forecasts there are removed below
        problems += [f"claim: {c}" for c in claim_errors(claims_text, has_psi) + outcome_claims]
        if problems:
            notes.append(f"{tag}: rejected: " + " | ".join(problems[:3]))
            continue
        if proposed and _GENERIC.match(proposed) and not str(r.get("full_content") or "").strip():
            notes.append(f"{tag}: proposes a generic instruction (\"{proposed[:60]}\") instead of the change itself, rejected")
            continue
        if any(len(_words(x.get("title", "")) & _words(r["title"])) / max(1, len(_words(x.get("title", "")) | _words(r["title"]))) >= 0.6 for x in closed):
            notes.append(f"{tag}: repeats a recommendation that is already applied, verified or rejected, rejected")
            continue
        links = []
        for lk in r.get("internal_links") or []:
            if not isinstance(lk, dict):
                continue
            s, d = norm_url(str(lk.get("source_url") or "")), norm_url(str(lk.get("destination_url") or ""))
            if s in allowed and d in allowed and s != d and str(lk.get("anchor_text") or "").strip():
                links.append({k: str(lk.get(k) or "").strip()[:500] for k in ("source_url", "destination_url", "anchor_text", "sentence")})
            else:
                notes.append(f"{tag}: internal link {lk.get('source_url')} -> {lk.get('destination_url')} uses a URL outside the evidence, removed")
        several = element_kinds(element)
        if len(several) > 1:
            notes.append(f"{tag}: changes several elements at once ({', '.join(several)}); each needs its own recommendation, rejected")
            continue
        checks: dict = {}
        page = ev["page"]
        kind = element_kind(element)
        if kind in MEASURED and norm_url(r["url"]) == norm_url(page["url"]):
            if (norm_url(r["url"]), kind) in kinds_seen:
                notes.append(f"{tag}: a second {kind} change for the same page, rejected")
                continue
            kinds_seen.add((norm_url(r["url"]), kind))
            measured = page[MEASURED[kind]]
            checks["proposed_length"] = n = len(_strip_tags(proposed))
            lo, hi = LENGTHS.get(kind, (1, 10_000))
            if not lo <= n <= hi:
                checks["length_warning"] = f"{n} characters; search results usually show {lo}-{hi} for a {kind}. Shorten or adjust it before applying."
            if (measured or "Not present") != current:
                checks["current_from_crawl"] = True  # the crawl's measured value is shown as "current", not the model's quotation
            current = measured or "Not present"
            if _strip_tags(proposed).strip().lower() == (measured or "").strip().lower():
                notes.append(f"{tag}: proposes the {kind} the page already has, rejected")
                continue
        full = str(r["full_content"]).strip() if r.get("full_content") else None
        if "\ufffd" in proposed + (full or ""):
            checks["replacement_characters"] = "The AI output contained unreadable characters; they were replaced with '-'. Review the punctuation."
            proposed = proposed.replace("\ufffd", "-")
            full = full.replace("\ufffd", "-") if full else None
        content_claims = claim_errors(" ".join([proposed, full or ""]), has_psi, page_copy=True)
        if content_claims:
            notes.append(f"{tag}: proposed content {'; '.join(content_claims[:2])}, rejected")
            continue
        facts = unconfirmed_values(proposed, grounding) + unconfirmed_values(full or "", grounding)
        if facts:
            checks["facts_to_confirm"] = facts[:12]  # values in proposed code/markup that are not in the data: the owner confirms them
        unverified = unsupported_numbers(" ".join([proposed, full or ""]), grounding)
        if unverified:
            checks["numbers_to_verify"] = unverified[:10]  # figures in new page copy (prices, years, counts) the owner must confirm
        if _FORECAST.search(outcome):  # the outcome is described in words; any numeric prediction is removed and shown as removed
            checks["forecast_removed"] = outcome[:300]
            notes.append(f"{tag}: numeric forecast in expected_impact removed (not supported by the data)")
            outcome = ""
        kwd = r.get("keywords") if isinstance(r.get("keywords"), dict) else {}
        out.append({
            "title": str(r["title"]).strip()[:200], "category": category, "objective": prose["objective"][:400], "problem": prose["problem"],
            "evidence": ev_items, "why_it_matters": prose["why_it_matters"], "url": str(r["url"]).strip(), "element": element,
            "current": current or "Not present", "proposed": proposed, "full_content": full,
            "keywords": {"primary": (str(kwd.get("primary")).strip() if kwd.get("primary") else None), "secondary": _list(kwd.get("secondary"), 10, 120)},
            "internal_links": links, "technical_steps": steps, "depends_on": _list(r.get("depends_on"), 5, 200),
            "priority": _norm_level(r.get("priority")), "priority_reason": prose["priority_reason"],
            "expected_impact": {"level": _norm_level(imp.get("level")), "outcome": outcome or "Not estimated.",
                                "uncertainty": str(imp.get("uncertainty") or "").strip()[:400] or "Not stated by the AI.",
                                "note": "AI interpretation, not a forecast of rankings, traffic or conversions."},
            "effort": _norm_level(r.get("effort")), "confidence": _norm_level(r.get("confidence")),
            "validation_steps": _list(r.get("validation_steps"), 10), "checks": checks,
        })
    return out, notes


def check_assessment(text: str, ev: dict, ctx: dict) -> tuple[str, str | None]:
    """The page assessment, or ("", reason) when it misstates a figure or makes a wrong claim."""
    from ..optimization.optimizer import unsupported_numbers
    text = str(text or "").strip()[:1200]
    wrong = association_errors(text, metric_index(ev)) + claim_errors(text, bool(ev.get("pagespeed")))
    bad = unsupported_numbers(text, _grounding(ctx, ev))
    if wrong or bad:
        return "", "; ".join(wrong[:2]) if wrong else f"numbers not in the data ({', '.join(bad[:3])})"
    return text, None


MEASURED = {"title": "title", "meta description": "meta_description", "h1": "h1"}
LENGTHS = {"title": (15, 60), "meta description": (70, 160), "h1": (5, 90)}


def element_kinds(element: str) -> list[str]:
    """The measured elements (title, meta description, H1) a change names. "Below the H1" or "after the title" only says where
    something else goes."""
    low = re.sub(r"\b(after|below|under|before|above|beneath|following|near|beside)\s+(the\s+)?(existing\s+|current\s+|page\s+)?"
                 r"(h1|title|meta description)\b", " ", (element or "").lower())
    return [k for k, hit in (("meta description", "meta" in low and "description" in low), ("h1", bool(re.search(r"\bh1\b", low))),
                             ("title", bool(re.search(r"\btitle\b", low))))
            if hit]


def element_kind(element: str) -> str | None:
    """Which measured single element a change is about (title, meta description, H1), when it is only one of them."""
    found = element_kinds(element)
    return found[0] if len(found) == 1 else None


def _strip_tags(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s or "")


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if len(w) > 2}


def same(a: dict, b_title: str, b_url: str) -> bool:
    if norm_url(a["url"]) != norm_url(b_url):
        return False
    x, y = _words(a["title"]), _words(b_title)
    return bool(x and y) and len(x & y) / len(x | y) >= 0.6


def rule_id_for(rec: dict) -> str:
    key = "|".join([norm_url(rec["url"]), " ".join(sorted(_words(rec["element"]))), (rec["keywords"]["primary"] or "").lower(), " ".join(sorted(_words(rec["title"])))])
    return "ai:" + hashlib.sha1(key.encode()).hexdigest()[:16]


# ============================================================================ the run
async def _pause(seconds: float) -> None:  # tests replace this
    await asyncio.sleep(seconds)


async def _ask(cfg: dict, prompt: str, max_tokens: int) -> tuple[dict | list | None, dict | None]:
    """One provider call. Returns (parsed JSON or None, run info). The run info carries ``truncated`` (the answer was cut off by the
    output limit) and ``usage`` (the token counts the provider reported, when it reports them)."""
    from ..ai_providers import runs, usage
    from ..integrations import ai

    answer = await ai.complete(cfg, prompt, system=SYSTEM, max_tokens=max_tokens)
    used = usage.last.get()
    info = dict(runs.last_run.get() or {})
    info["usage"] = used
    info["truncated"] = "cut off by the output token limit" in (answer or "") or str((used or {}).get("finish") or "").lower() in ("length", "max_tokens")
    parsed = None if info["truncated"] else runs.json_object(answer)
    return parsed, info


def is_daily_quota(message: str) -> bool:
    low = (message or "").lower()
    return any(w in low for w in ("per day", "tokens per day", "(tpd)", "requests per day", "(rpd)", "daily", "quota or credit is used up"))


def unavailable_sources(sources: dict) -> list[str]:
    why = {"business_profile": "no verified services in the Business Profile", "audit_issues": "no crawler-detected issues",
           "keyword_research": "no completed keyword research", "keyword_clusters": "no keyword clusters", "search_console": "Search Console is not connected or has no data",
           "serp": "no search-result (SERP) reports for these pages' keywords", "competitor_intelligence": "no competitor analysis",
           "pagespeed": "no PageSpeed/Core Web Vitals measurement for these pages"}
    return [f"{k}: {why[k]}" for k, v in sources.items() if not v and k in why]


class _Pacer:
    """Keeps a run within the provider's tokens-per-minute limit, using the provider's reported usage when it has it."""

    def __init__(self, tpm: float):
        self.tpm, self.window = tpm, []

    async def wait_for(self, need: int) -> int:
        now = time.monotonic()
        self.window = [(t, n) for t, n in self.window if now - t < 60]
        if self.window and sum(n for _t, n in self.window) + need > self.tpm:
            wait = 60 - (now - self.window[0][0]) + 1
            await _pause(wait)
            return round(wait)
        return 0

    def spent(self, n: int) -> None:
        self.window.append((time.monotonic(), n))


def _tokens(info: dict | None, prompt: str, cpt: float, out_budget: int) -> dict:
    used = (info or {}).get("usage") or {}
    est = round((len(SYSTEM) + len(prompt)) / cpt)
    return {"estimated_input": est, "actual_input": used.get("prompt_tokens"), "actual_output": used.get("completion_tokens"),
            "output_budget": out_budget, "finish": used.get("finish")}


async def run(ctx, site_id: int, user_id: int, urls: list[str] | None = None, max_pages: int | None = None, persist: bool = True,
              provider: str | None = None, model: str | None = None) -> dict:
    """Analyse the pages with the configured AI and save its recommendations. ``persist=False`` is a preview: the same AI analysis,
    but nothing is written (no recommendation, no run state); the recommendations are returned instead."""
    save_state = _save_state if persist else (lambda _sid, _st: None)
    from ..ai_providers import manager, runs
    from ..ai_providers.errors import AIError, AIRateLimitError, AITokenLimitError, AIUnavailableError
    from ..db import session_scope

    started = utcnow().isoformat(timespec="seconds")
    with session_scope() as db:
        site, user = db.get(Site, site_id), db.get(User, user_id)
        status = ai_status(db, user, provider, model)
        if not status["enabled"]:
            state = {"status": "disabled", "reason": status["reason"], "started_at": started, "finished_at": started, "generated": 0}
            save_state(site_id, state)
            return state
        cfg = manager.resolve(db, user, TASK, provider, model)
        runs.labelled(cfg, TASK)
        budget = budget_for(db, cfg.get("provider"))
        crawl = _latest_crawl(db, site_id)
        if crawl is None:
            state = {"status": "failed", "error": "No completed crawl: the AI needs the website's pages to analyse. Run a crawl first.", "started_at": started,
                     "finished_at": utcnow().isoformat(timespec="seconds"), "provider": cfg.get("provider"), "model": cfg.get("model"), "generated": 0}
            save_state(site_id, state)
            raise AIRecError(state["error"])
        kw = _keyword_report(db, site)
        sctx = site_context(db, site, crawl, kw)
        pages, not_found = select_pages(db, site, crawl, sctx, kw, int(max_pages or budget["pages"]), urls)
        gaps = sctx["competitor_intelligence"]["gaps"]
        batches = [(p.url, page_evidence(db, site, crawl, p, kw, budget, gaps)) for p in pages]
        site_url = site.url
    sources = {"business_profile": bool(sctx["business"]["verified_services"]), "crawl": True, "audit_issues": bool(sctx["site_wide_issues"]),
               "keyword_research": bool(kw), "keyword_clusters": bool(sctx["keyword_clusters"]), "search_console": sctx["search_console"]["available"],
               "serp": any(ev["serp"] for _u, ev in batches), "competitor_intelligence": bool(sctx["competitor_intelligence"]["competitors"]),
               "pagespeed": any(ev["pagespeed"] for _u, ev in batches), "internal_links": True, "existing_recommendations": True}
    sctx["unavailable_sources"] = unavailable_sources(sources)
    if not batches:
        state = {"status": "failed", "error": "None of the requested pages is in the latest crawl." if urls else "No analysable page in the latest crawl.",
                 "not_found": not_found, "started_at": started, "finished_at": utcnow().isoformat(timespec="seconds"), "provider": cfg.get("provider"),
                 "model": cfg.get("model"), "generated": 0, "sources": sources}
        save_state(site_id, state)
        raise AIRecError(state["error"])

    out_budget = int(budget["output_tokens"])
    pacer = _Pacer(float(budget["tokens_per_minute"]))
    cpt = float(CHARS_PER_TOKEN)
    log_: list[dict] = []
    recs: list[dict] = []
    assessments: dict[str, str] = {}
    stop: str | None = None

    def calibrate(info: dict | None, prompt: str) -> None:
        nonlocal cpt
        actual = ((info or {}).get("usage") or {}).get("prompt_tokens")
        if actual:  # the provider's own count: later prompts are sized with the measured ratio (with a 5% margin)
            cpt = max(2.5, min(6.0, (len(SYSTEM) + len(prompt)) / actual * 0.95))

    for i, (url, ev) in enumerate(batches, 1):
        entry: dict = {"n": i, "url": url}
        if stop:
            log_.append({**entry, "status": "skipped", "error": stop})
            continue
        if ctx:
            ctx.update(0.1 + 0.65 * (i - 1) / len(batches), f"AI is analysing {url} ({i} of {len(batches)})", force=True)
        prompt = fit(sctx, ev, budget, cpt)
        ask, used_retries, tries = prompt, set(), 0
        while True:
            tries += 1
            need = round((len(SYSTEM) + len(ask)) / cpt) + out_budget
            paced = await pacer.wait_for(need)
            if paced:
                entry["paced_s"] = entry.get("paced_s", 0) + paced
            try:
                parsed, info = await _ask(cfg, ask, out_budget)
                info = info or {}
            except AITokenLimitError as exc:
                got = stated_limit(str(exc))
                if "shrink" not in used_retries:  # retry once, shortened to the limit the provider states (or to 60% when it states none)
                    used_retries.add("shrink")
                    if got:
                        lim, req = got
                        sent = max(1, req - out_budget)
                        cpt = max(2.5, min(6.0, (len(SYSTEM) + len(ask)) / sent * 0.95))  # the provider counted the tokens: use its ratio
                        target = int(lim * 0.9) - out_budget
                    else:
                        target = int(input_limit(budget) * 0.6)
                    entry["shortened_to_tokens"] = max(1200, target)
                    prompt = ask = fit(sctx, ev, {**budget, "input_tokens": max(1200, target)}, cpt)
                    continue
                log_.append({**entry, "status": "failed", "error_kind": "token_limit", "error": str(exc)[:400], "tries": tries})
                break
            except AIRateLimitError as exc:
                if is_daily_quota(str(exc)):
                    stop = f"The {cfg.get('provider')} daily quota is used up; no further pages were sent. {str(exc)[:300]}"
                    log_.append({**entry, "status": "failed", "error_kind": "daily_quota", "error": str(exc)[:400], "tries": tries})
                    break
                if "rate" not in used_retries and exc.retry_after and exc.retry_after <= 65:
                    used_retries.add("rate")
                    await _pause(exc.retry_after + 1)
                    continue
                stop = f"Stopped after a rate limit: {str(exc)[:300]}"
                log_.append({**entry, "status": "failed", "error_kind": "rate_limit", "error": str(exc)[:400], "tries": tries})
                break
            except AIUnavailableError as exc:
                timeout = "timeout" in str(exc).lower()
                log_.append({**entry, "status": "failed", "error_kind": "timeout" if timeout else "unavailable", "tries": tries,
                             "error": (f"The provider did not answer in time: {exc}" if timeout else str(exc))[:400]})
                break
            except AIError as exc:
                log_.append({**entry, "status": "failed", "error_kind": "provider_error", "error": str(exc)[:400], "tries": tries})
                break
            pacer.spent(((info.get("usage") or {}).get("prompt_tokens") or need - out_budget) + ((info.get("usage") or {}).get("completion_tokens") or out_budget))
            entry.setdefault("tokens", []).append(_tokens(info, ask, cpt, out_budget))
            calibrate(info, ask)
            uid = info.get("run_uid")
            try:
                if info.get("truncated"):
                    raise ValueError("The answer was cut off by the output token limit (incomplete JSON).")
                items, notes = validate(parsed, ev, sctx, site_url)
            except ValueError as exc:
                runs.annotate(uid, {"schema_valid": False, "truncated": bool(info.get("truncated"))})
                if "format" not in used_retries:
                    used_retries.add("format")
                    entry.setdefault("retries", []).append(str(exc)[:200])
                    ask = prompt + ("\n\nYour previous answer was not valid JSON or was cut off before it ended. Return ONLY the JSON object "
                                    "described above, with at most 2 recommendations and shorter full_content, so it fits.")
                    continue
                log_.append({**entry, "status": "failed", "error_kind": "invalid_answer", "error": f"Invalid answer after a retry: {exc}", "tries": tries})
                break
            runs.annotate(uid, {"schema_valid": True, "kept": len(items), "rejected": len([n for n in notes if "rejected" in n])})
            if not items and notes and "repair" not in used_retries:
                used_retries.add("repair")  # every recommendation failed validation: one more try, told exactly why
                entry.setdefault("retries", []).append("validation: " + "; ".join(notes[:4])[:400])
                entry["rejected_first"] = notes
                ask = prompt + REPAIR.replace("{reasons}", "\n".join(f"- {n}" for n in notes[:8])).replace("{n}", str(min(3, max_recs(budget))))
                continue
            text, why = check_assessment((parsed or {}).get("assessment"), ev, sctx)
            if why:
                notes.append(f"assessment withheld: {why}")
            assessments[url] = text
            for it in items:
                it["batch"], it["run_uid"], it["assessment"] = i, uid, text
            recs += items
            log_.append({**entry, "status": "ok" if items else "failed", "tries": tries, "generated": len(items), "dropped": notes,
                         "provider": cfg.get("provider"), "model": cfg.get("model"), "fell_back_from": cfg.get("_fell_back_from"), "run_uid": uid,
                         **({} if items else {"error_kind": "nothing_valid", "error": "Every recommendation failed validation: " + "; ".join(notes[:3])[:400]})})
            break

    failed = [b for b in log_ if b["status"] != "ok"]
    base_state = {"provider": cfg.get("provider"), "model": cfg.get("model"), "fell_back_from": cfg.get("_fell_back_from"), "started_at": started,
                  "pages_analyzed": [b["url"] for b in log_ if b["status"] == "ok"], "pages_requested": [u for u, _e in batches], "not_found": not_found,
                  "sources": sources, "unavailable_sources": sctx["unavailable_sources"], "batches": log_, "failed_batches": failed,
                  "budget": budget, "chars_per_token": round(cpt, 2)}
    if not recs:
        err = "; ".join(f"{b['url']}: {b.get('error')}" for b in failed[:3]) or "The AI returned no grounded recommendation."
        state = {**base_state, "status": "failed", "error": err, "generated": 0, "finished_at": utcnow().isoformat(timespec="seconds")}
        save_state(site_id, state)
        raise AIRecError(f"AI generation failed: {err}")

    # dedupe within the run (the same change proposed twice)
    uniq: list[dict] = []
    for r in recs:
        if not any(same(r, u["title"], u["url"]) and r["element"].lower() == u["element"].lower() for u in uniq):
            uniq.append(r)
    for n, r in enumerate(uniq, 1):
        r["id"] = f"r{n}"

    # content recommendations the page answer had no room to write in full: a second, focused call writes the content
    expansions = []
    evidence_by_url = dict(batches)
    for r in [r for r in uniq if r["category"] == "Content SEO" and len(r["full_content"] or "") < 400][: int(budget.get("expansions") or 0)]:
        if stop:
            break
        if ctx:
            ctx.update(0.78, f"AI is writing the content for: {r['title'][:80]}", force=True)
        ev = evidence_by_url.get(r["url"]) or next((e for u, e in batches if norm_url(u) == norm_url(r["url"])), None)
        if ev is None:
            continue
        exp = {"id": r["id"], "title": r["title"]}
        data = {"business": sctx["business"], "page": {k: ev["page"].get(k) for k in ("url", "title", "h1", "headings", "text")},
                "search_console_queries": (ev["search_console"] or {}).get("queries", [])[:10] if isinstance(ev["search_console"], dict) else [],
                "keyword_research": ev["keyword_research"][:8],
                "recommendation": {k: r[k] for k in ("title", "objective", "problem", "element", "proposed", "keywords")}}
        e_prompt = EXPAND_INSTRUCTION + "\n\nDATA:\n" + json.dumps(data, ensure_ascii=False, default=str, separators=(",", ":"))
        e_out = min(out_budget, 3000)
        await pacer.wait_for(round((len(SYSTEM) + len(e_prompt)) / cpt) + e_out)
        try:
            parsed, info = await _ask(cfg, e_prompt, e_out)
            info = info or {}
            pacer.spent(((info.get("usage") or {}).get("prompt_tokens") or 0) + ((info.get("usage") or {}).get("completion_tokens") or e_out))
            exp["tokens"] = _tokens(info, e_prompt, cpt, e_out)
            content = str((parsed or {}).get("full_content") or "").strip() if isinstance(parsed, dict) else ""
            problems = ([] if content else ["truncated" if info.get("truncated") else "no full_content in the answer"]) + claim_errors(content, bool(ev.get("pagespeed")), page_copy=True)
            if problems:
                exp.update(status="rejected", reason="; ".join(problems))
            else:
                from ..optimization.optimizer import unsupported_numbers
                r["full_content"] = content
                if (parsed or {}).get("placement"):
                    r["element"] = (r["element"] + f" (placement: {str(parsed['placement'])[:120]})")[:200]
                bad = unsupported_numbers(content, _grounding(sctx, ev))
                if bad:
                    r["checks"]["numbers_to_verify"] = sorted(set(r["checks"].get("numbers_to_verify", []) + bad))[:10]
                r["checks"]["content_written_in_second_call"] = True
                exp["status"] = "ok"
        except AIRateLimitError as exc:
            exp.update(status="failed", reason=str(exc)[:300])
            if is_daily_quota(str(exc)):
                stop = f"The {cfg.get('provider')} daily quota is used up. {str(exc)[:300]}"
        except AIError as exc:
            exp.update(status="failed", reason=str(exc)[:300])
        expansions.append(exp)

    # the model decides the order of work across all pages
    if ctx:
        ctx.update(0.88, "AI is prioritising the recommendations", force=True)
    prio: dict = {"status": "skipped"}
    listing = [{"id": r["id"], "url": r["url"], "category": r["category"], "title": r["title"], "objective": r["objective"][:200],
                "problem": r["problem"][:300], "page_priority": r["priority"], "reason": r["priority_reason"][:300], "effort": r["effort"],
                "impact": r["expected_impact"]["level"], "depends_on_titles": r["depends_on"],
                "evidence": [e["fact"][:200] for e in r["evidence"][:3]]} for r in uniq]
    if stop:
        prio = {"status": "skipped", "error": stop}
    else:
        try:
            p_data = {"business_context": {k: sctx[k] for k in ("business", "search_console", "unavailable_sources")}, "recommendations": listing}
            p_prompt = PRIORITY_INSTRUCTION + "\n\nDATA:\n" + json.dumps(p_data, ensure_ascii=False, default=str, separators=(",", ":"))
            await pacer.wait_for(round((len(SYSTEM) + len(p_prompt)) / cpt) + 1500)
            parsed, info = await _ask(cfg, p_prompt, 1500)
            info = info or {}
            pacer.spent(((info.get("usage") or {}).get("prompt_tokens") or 0) + ((info.get("usage") or {}).get("completion_tokens") or 1500))
            order = (parsed or {}).get("order") if isinstance(parsed, dict) else None
            by_id = {r["id"]: r for r in uniq}
            p_ground = json.dumps(p_data, ensure_ascii=False, default=str) + " " + " ".join(_grounding(sctx, ev) for _u, ev in batches)
            from ..optimization.optimizer import unsupported_numbers
            placed, refused = 0, []
            for o in order if isinstance(order, list) else []:
                if not (isinstance(o, dict) and o.get("id") in by_id and _norm_level(o.get("priority"))) or "final" in by_id[o["id"]]:
                    continue
                reason = str(o.get("reason") or "")[:600]
                why_now = str(o.get("why_now") or "")[:400]
                wrong = claim_errors(reason + " " + why_now, sources["pagespeed"]) or unsupported_numbers(reason + " " + why_now, p_ground)
                if wrong:
                    refused.append(f"{o['id']}: {wrong[0]}")
                    continue
                try:
                    score = max(0, min(100, int(float(o.get("score")))))
                except (TypeError, ValueError):
                    score = None
                deps = [d for d in (o.get("depends_on") or []) if isinstance(d, str) and d in by_id and d != o["id"]]
                by_id[o["id"]]["final"] = {"priority": _norm_level(o["priority"]), "score": score, "reason": reason, "why_now": why_now,
                                           "depends_on": [by_id[d]["title"] for d in deps]}
                placed += 1
            prio = {"status": "ok" if placed == len(uniq) else "partial" if placed else "failed", "placed": placed, "of": len(uniq),
                    "summary": str((parsed or {}).get("summary") or "")[:1200] if isinstance(parsed, dict) else "", "run_uid": info.get("run_uid"),
                    "tokens": _tokens(info, p_prompt, cpt, 1500), **({"refused": refused} if refused else {})}
            if not placed:
                prio["error"] = "The prioritisation answer was unusable: " + ("; ".join(refused[:3]) if refused else "it named none of the recommendations.")
        except AIError as exc:
            prio = {"status": "failed", "error": str(exc)[:400]}

    # save: the model's own priority (whole-site ranking when it succeeded, else its per-page priority)
    findings = []
    for r in uniq:
        fin = r.get("final") or {}
        level = fin.get("priority") or r["priority"] or r["expected_impact"]["level"]
        if level is None:
            continue  # the model gave no usable priority for this one: it is not ranked by rules either
        score = fin.get("score") if fin.get("score") is not None else {"high": 70, "medium": 45, "low": 20}[level] - (r["batch"] - 1)
        findings.append((r, level, score, fin))
    base_state["expansions"] = expansions
    if not persist:
        return {**base_state, "status": "preview", "prioritisation": prio, "generated": len(findings), "assessments": assessments,
                "finished_at": utcnow().isoformat(timespec="seconds"),
                "recommendations": [{**r, "saved_priority": level, "saved_score": score} for r, level, score, _f in findings]}
    with session_scope() as db:
        created = updated = 0
        current = list(db.scalars(select(Recommendation).where(Recommendation.site_id == site_id, Recommendation.source == SOURCE)))
        for r, level, score, fin in findings:
            rid = rule_id_for(r)
            row = next((x for x in current if x.rule_id == rid), None) or next((x for x in current if x.status in ("pending", "planned", "in_progress")
                                                                                 and same(r, x.title, x.url)), None)
            provider_label = f"{cfg.get('provider')}:{cfg.get('model')}"
            steps = list(r["technical_steps"]) + [f"Validate: {v}" for v in r["validation_steps"]]
            values = {
                "title": r["title"], "severity": SEVERITY[level], "category": r["category"], "priority": int(score), "impact": r["expected_impact"]["level"] or level,
                "difficulty": EFFORT.get(r["effort"] or "", "moderate"), "problem": r["problem"], "why": r["why_it_matters"],
                "fix": r["proposed"] or "; ".join(r["technical_steps"])[:2000],
                "current_situation": r["current"], "supporting_data": [{"label": e["source"].replace("_", " ").title(), "value": e["fact"], "source": e["source"],
                                                                       "kind": e["kind"]} for e in r["evidence"]],
                "steps": steps, "expected_benefit": f"{r['expected_impact']['outcome']} Uncertainty: {r['expected_impact']['uncertainty']} (AI interpretation, not a forecast.)",
                "related_keywords": [k for k in [r["keywords"]["primary"], *r["keywords"]["secondary"]] if k][:10],
                "related_pages": list(dict.fromkeys([r["url"], *[lk["destination_url"] for lk in r["internal_links"]]]))[:10],
                "confidence": r["confidence"] or "medium", "evidence_source": f"AI analysis ({provider_label}) of: " + ", ".join(sorted({e['source'] for e in r['evidence']})),
                "ai_provider": provider_label[:40],
                "details": {"ai": {k: r[k] for k in ("category", "objective", "element", "current", "proposed", "full_content", "keywords", "internal_links",
                                                     "technical_steps", "depends_on", "priority_reason", "expected_impact", "effort", "confidence",
                                                     "validation_steps", "checks", "assessment")},
                            "prioritisation": fin or None, "generated_by": "ai", "provider": cfg.get("provider"), "model": cfg.get("model"),
                            "fell_back_from": cfg.get("_fell_back_from"), "run_uid": r.get("run_uid"), "prompt_version": runs.prompt_version(TASK),
                            "generated_at": utcnow().isoformat(timespec="seconds")},
            }
            if row is None:
                db.add(Recommendation(site_id=site_id, rule_id=rid, url=r["url"][:2048], source=SOURCE, **values))
                created += 1
            else:
                edited = set((row.details or {}).get("edited_fields") or [])
                keep = {x: (row.details or {})[x] for x in ("edited_fields", "before_edit", "edit_log", "assigned_page") if x in (row.details or {})}
                for k, v in values.items():
                    if k in edited:
                        continue
                    setattr(row, k, {**v, **keep} if k == "details" else v)
                updated += 1
        db.flush()
    state = {**base_state, "status": "partial" if failed or prio["status"] != "ok" else "ok", "generated": len(findings), "created": created, "updated": updated,
             "prioritisation": prio, "finished_at": utcnow().isoformat(timespec="seconds")}
    state["last_success_at"] = state["finished_at"]
    state["last_success"] = {"provider": cfg.get("provider"), "model": cfg.get("model"), "generated": len(findings)}
    save_state(site_id, state)
    return state


__all__ = ["run", "ai_status", "last_run", "AIRecError", "validate", "TASK", "SOURCE"]
