"""AI SEO Strategy Engine, step 1: discovery and prioritisation of evidence-backed opportunities for one project.

Reuses what the platform already measures instead of analysing again: the Growth Plan (crawl findings, Search Console query-page
rows, keyword research, clusters and cannibalisation, internal-link plan, content ideas, competitor comparison, scored roadmap) and
adds the signals it does not produce: per-page Search Console decline, search-intent mismatch between a page and the searches it
is shown for, local SEO findings (only when the project shows local signals) and competitor keyword gaps from search results.

Every opportunity carries its evidence (each fact with its source), the affected URLs and keywords, and a transparent priority:
QRM's ordering score (``growth_strategy.score_task``: business value, search opportunity, history, technical importance, conversion
relevance, effort, confidence) with every component and the reason. No search volume, traffic, ranking, competitor metric or
conversion figure is created here; anything the project has no data for is named in ``sources``.

Read-only: nothing is written. Results are cached per project for a short time and only while the underlying data is unchanged.
"""
from __future__ import annotations

import hashlib
import logging
import re
import time
from collections import defaultdict
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..intelligence import pages as page_intel
from ..keywords.research import classify_intent
from ..models import Crawl, GscRow, Page, Recommendation, SeoStrategy, Site, SiteProfile, User
from ..optimization.opportunities import norm_url

log = logging.getLogger("seo.strategy_engine")

CATEGORIES: dict[str, str] = {
    "technical_seo": "Technical SEO", "content_optimization": "Content optimization", "keyword_opportunities": "Keyword opportunities",
    "search_intent": "Search intent alignment", "competitor": "Competitor opportunities", "internal_linking": "Internal linking",
    "local_seo": "Local SEO", "organic_performance": "Organic performance improvement",
    "link_building": "Link building",  # written by Backlink Intelligence (backlink_ai), shown in the same strategy workflow
}
WINDOW = 28  # days per Search Console period
CACHE_TTL = 900  # seconds; the cache is also dropped as soon as the project's data changes
OPEN_STRATEGY = ("new", "under_review", "approved", "in_progress", "needs_reassessment")
# research.classify_intent labels -> the intent classes the Growth Strategy scorer knows
SCORER_INTENT = {"transactional": "transactional", "commercial": "commercial_investigation", "local": "local_commercial",
                 "informational": "informational", "navigational": "navigational"}
BUYING = {"transactional", "commercial", "local"}
SERVICE_TYPES = {"service", "location", "landing", "product"}
NOT_FOR_BUYERS = {"blog_post"} | set(page_intel.ARCHIVES)
GSC_WORDS = re.compile(r"\b(impressions?|clicks?|position|ctr)\b", re.I)
AVAILABLE, UNAVAILABLE, NO_DATA = "available", "unavailable", "no_data"

_cache: dict[int, tuple[tuple, float, dict]] = {}


# ----------------------------------------------------------------------------- helpers
def _oid(*parts: Any) -> str:
    return "op:" + hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:12]


def _label(score: int) -> str:
    return "high" if score >= 55 else "medium" if score >= 35 else "low"


def _why(components: list[dict]) -> str:
    from .growth_strategy import _why as why
    return why(components) if components else "No scoring input available."


def _score(**kw) -> tuple[int, list[dict]]:
    from .growth_strategy import score_task
    return score_task(**kw)


def _scorer_page_type(ptype: str | None) -> str:
    if ptype in SERVICE_TYPES:
        return "service"
    return {"homepage": "homepage", "blog_post": "article"}.get(ptype or "", "other")


def _pct(a: float, b: float) -> str:
    return f"{(a - b) / b * 100:+.0f}%" if b else "Not available"


def opportunity(kind: str, category: str, title: str, problem: str, *, urls: list[str], keywords: list[str], evidence: list[dict],
                score: int, components: list[dict], why: str | None = None, effort: str = "medium", confidence: str = "medium",
                dependencies: list[str] | None = None, success_measure: str | None = None, steps: list[str] | None = None,
                origin: str = "derived") -> dict:
    urls = [u for u in dict.fromkeys(u for u in urls if u)][:15]
    keywords = [k for k in dict.fromkeys(str(k).strip().lower() for k in keywords if k and str(k).strip())][:12]
    return {"id": _oid(kind, title, *urls[:3]), "kind": kind, "category": category, "category_label": CATEGORIES[category], "title": title[:200],
            "problem": problem, "urls": urls, "keywords": keywords, "evidence": [e for e in evidence if e.get("text")][:12],
            "score": int(score), "priority": _label(int(score)), "score_detail": components, "why_priority": why or _why(components),
            "effort": effort if effort in ("low", "medium", "high") else "medium", "confidence": confidence or "medium",
            "dependencies": list(dependencies or []), "success_measure": success_measure, "suggested_steps": list(steps or [])[:8], "origin": origin}


def _ev(text: Any, source: str) -> dict:
    return {"text": str(text).strip()[:400], "source": source}


class _Labels:
    """Source names shown next to every fact, so the user can tell measured data from QRM's own classification."""

    def __init__(self, crawl: Crawl | None, gsc: dict | None):
        self.crawl = f"Crawl #{crawl.id} ({crawl.finished_at:%Y-%m-%d})" if crawl and crawl.finished_at else "Crawl"
        self.gsc = f"Search Console {gsc['start']} to {gsc['end']}" if gsc else "Search Console"
        self.keywords = "Keyword research"
        self.serp = "Search results via SearXNG (metasearch, not verified Google rankings)"
        self.competitor = "Competitor crawl"
        self.classifier = "QRM classifier (rule-based estimate)"
        self.curve = "Generic click-through curve (estimate)"

    def guess(self, text: str, default: str) -> str:
        if (text or "").lower().startswith("keyword research"):
            return self.keywords
        return self.gsc if GSC_WORDS.search(text or "") else default


# ----------------------------------------------------------------------------- Growth Plan roadmap -> opportunities
def from_growth_plan(plan: dict, lab: _Labels) -> list[dict]:
    s = plan["sections"]
    tech_by = {(t["title"], t["url"]): t for t in s["technical"]["items"]}
    exist_by = {norm_url(e["url"]): e for e in s["existing_pages"]["items"] if e.get("url")}
    ctr_by = {(norm_url(c["url"]), c.get("keyword")): c for c in s["ctr"]["items"] if c.get("url")}
    cl_by = {(norm_url(c["pillar_page"]), c.get("primary_keyword")): c for c in s["clusters"]["items"] if c.get("pillar_page")}
    content_by = {norm_url(c["url"]): c for c in s["content_strategy"]["items"] if c.get("url")}
    links_by: dict[str, list[dict]] = defaultdict(list)
    for lk in s["internal_linking"].get("plan") or []:
        links_by[norm_url(lk["destination"])].append(lk)
    out = []
    for t in s["roadmap"]["tasks"] + s["roadmap"]["backlog"]:
        kind, url = t["kind"], t.get("url")
        if kind == "review":
            continue
        nu = norm_url(url) if url else ""
        ev: list[dict] = []
        urls, kws = [url] if url else [], [t.get("keyword")] if t.get("keyword") else []
        problem, category = "", "content_optimization"
        if kind == "technical":
            item = tech_by.get((t["title"], url)) or {}
            category, problem = "technical_seo", item.get("reason") or t["title"]
            ev = [_ev(x, lab.crawl) for x in item.get("evidence") or []]
            if item.get("search_impressions_affected"):
                ev.append(_ev(f"Search Console impressions on the affected pages: {int(item['search_impressions_affected'])}", lab.gsc))
            key = item.get("key_pages_affected") or []
            if key:
                ev.append(_ev("Important pages affected: " + ", ".join(str(k if isinstance(k, str) else k.get("url", "")) for k in key[:5]), lab.crawl))
            urls = (item.get("urls") or urls)[:10]
        elif kind == "ctr":
            item = ctr_by.get((nu, t.get("keyword"))) or {}
            category = "organic_performance"
            problem = item.get("issue") or t["title"]
            if item:
                ev = [_ev(f"“{item['keyword']}”: {item['impressions']} impressions, {item['clicks']} clicks at position {item['position']}", lab.gsc),
                      _ev(f"Typical click-through rate at position {item['position']}: about {item['expected_ctr']}%", lab.curve)]
        elif kind == "page":
            item = exist_by.get(nu) or {}
            near = [q for q in item.get("queries") or [] if q.get("position") and 4 <= q["position"] <= 20 and (q.get("impressions") or 0) >= 10]
            category = "keyword_opportunities" if near else "content_optimization"
            problem = item.get("reason") or t["title"]
            if near:
                problem += f" {len(near)} of these searches already rank on positions 4-20, close to the top of page one."
                ev = [_ev(f"“{q['query']}”: {q['impressions']} impressions, {q['clicks']} clicks, position {q['position']}", lab.gsc) for q in near[:6]]
            ev += [_ev(x, lab.guess(x, lab.keywords)) for x in item.get("evidence") or [] if not near or "position" not in x]
            ev += [_ev(f"Page check: {x}", lab.crawl) for x in (item.get("issues") or [])[:4]]
            kws += [q["query"] for q in near[:5]] + [k for k in item.get("keyword_variations") or [] if isinstance(k, str)][:4]
        elif kind == "cluster":
            item = cl_by.get((nu, t.get("keyword"))) or {}
            category = "search_intent"
            pages = item.get("cannibalisation") or []
            problem = (f"{len(pages)} pages get Search Console impressions for the same searches about “{item.get('name') or t.get('keyword')}”, "
                       "so they compete with each other instead of one clear page answering the search.")
            ev = [_ev(x, lab.gsc) for x in item.get("evidence") or []] + ([_ev("Pages sharing the impressions: " + ", ".join(pages[:5]), lab.gsc)] if pages else [])
            urls = pages[:6] or urls
            kws += [item.get("primary_keyword")] + [k for k in item.get("supporting_keywords") or [] if isinstance(k, str)][:4]
        elif kind == "links":
            lks = links_by.get(nu) or []
            category = "internal_linking"
            problem = lks[0]["reason"] if lks else t["title"]
            ev = [_ev(f"{x['evidence']} Proposed: on {x['source']} link “{x['anchor']}” ({x['relationship']}).", lab.crawl) for x in lks[:5]]
            urls += [x["source"] for x in lks[:5]]
        elif kind == "content":
            item = content_by.get(nu) or {}
            category = "content_optimization"
            problem = (f"No existing page targets “{t.get('keyword')}” ({item.get('search_intent') or 'intent not classified'}); "
                       f"classified as {str(item.get('classification') or 'new content').replace('_', ' ')}.")
            ev = [_ev(x, lab.guess(x, lab.keywords)) for x in item.get("evidence") or []]
        elif kind == "competitor":
            category, problem = "competitor", t["title"]
            ev = [_ev(x, lab.competitor) for x in t.get("instructions") or [] if "Seen on" in x]
        else:
            ev = [_ev(x, lab.crawl) for x in t.get("instructions") or []][:3]
        if not ev:  # no measured fact to cite: not an opportunity the AI may build a strategy on
            continue
        out.append(opportunity(kind, category, t["title"], problem, urls=urls, keywords=kws, evidence=ev, score=t["score"], components=t["score_detail"],
                               why=t.get("why_now"), effort=t.get("effort", "medium"), confidence=t.get("confidence") or "medium",
                               dependencies=t.get("dependencies"), success_measure=t.get("success_measure"), steps=t.get("instructions"), origin="growth_plan"))
    return out


# ----------------------------------------------------------------------------- Search Console: per-page decline
def _has_dataset(db: Session, site_id: int, ds: str) -> bool:
    return db.scalar(select(GscRow.id).where(GscRow.site_id == site_id, GscRow.dataset == ds).limit(1)) is not None


def page_dataset(db: Session, site_id: int) -> str | None:
    """'page' (includes anonymised queries) when synced, else 'query_page'; None without Search Console data."""
    return "page" if _has_dataset(db, site_id, "page") else "query_page" if _has_dataset(db, site_id, "query_page") else None


def page_totals(db: Session, site_id: int, lo, hi, ds: str) -> dict[str, dict]:
    """Clicks, impressions and impression-weighted position per normalised URL for one period."""
    rows = db.execute(select(GscRow.page, func.sum(GscRow.clicks), func.sum(GscRow.impressions), func.sum(GscRow.position * GscRow.impressions))
                      .where(GscRow.site_id == site_id, GscRow.dataset == ds, GscRow.page.isnot(None), GscRow.day.between(lo, hi))
                      .group_by(GscRow.page)).all()
    out: dict[str, dict] = {}
    for page, c, i, pw in rows:
        d = out.setdefault(norm_url(page), {"url": page, "clicks": 0.0, "impressions": 0.0, "pw": 0.0})
        d["clicks"] += c or 0
        d["impressions"] += i or 0
        d["pw"] += pw or 0
    for d in out.values():
        d["position"] = round(d["pw"] / d["impressions"], 1) if d["impressions"] and d["pw"] else None
        d["clicks"], d["impressions"] = round(d["clicks"]), round(d["impressions"])
        d.pop("pw")
    return out


def declining(db: Session, site: Site, pages: dict[str, Page], lab: _Labels, home_path: str) -> list[dict]:
    ds = page_dataset(db, site.id)
    if not ds:
        return []
    hi = db.scalar(select(func.max(GscRow.day)).where(GscRow.site_id == site.id, GscRow.dataset == ds))
    lo_cur, lo_prev, hi_prev = hi - timedelta(days=WINDOW - 1), hi - timedelta(days=2 * WINDOW - 1), hi - timedelta(days=WINDOW)
    if db.scalar(select(func.min(GscRow.day)).where(GscRow.site_id == site.id, GscRow.dataset == ds)) > lo_prev:
        return []  # less than two full periods synced: no fair comparison
    cur, prev = page_totals(db, site.id, lo_cur, hi, ds), page_totals(db, site.id, lo_prev, hi_prev, ds)
    period = f"{lo_prev} to {hi_prev} vs {lo_cur} to {hi}"
    src = f"Search Console ({'page' if ds == 'page' else 'query-page'} data) {period}"
    out = []
    tot = {k: (sum(d[k] for d in prev.values()), sum(d[k] for d in cur.values())) for k in ("clicks", "impressions")}
    (pc, cc), (pi, ci) = tot["clicks"], tot["impressions"]
    fell = [m for m, (a, b), floor in (("clicks", (pc, cc), 20), ("impressions", (pi, ci), 500)) if a >= floor and b <= a * 0.8]
    if fell:
        s, comps = _score(intent=None, service=False, pillar=False, imps=pi, volume=None, clicks=pc, declining=True, tech=None, page_type="homepage",
                          effort="medium", confidence="medium")
        what = " and ".join(fell)
        out.append(opportunity("decline_site", "organic_performance", f"Organic {what} fell across the site",
                               f"Google {what} for the whole property fell by 20% or more between the two latest 28-day periods. The data shows the "
                               "drop, not its cause (seasonality, ranking changes, page or tracking changes are all possible).",
                               urls=[], keywords=[], evidence=[_ev(f"Clicks: {pc} -> {cc} ({_pct(cc, pc)})", src), _ev(f"Impressions: {pi} -> {ci} ({_pct(ci, pi)})", src)],
                               score=s, components=comps, confidence="medium",
                               success_measure="Search Console clicks and impressions for the property return towards the earlier period.",
                               steps=["Compare the pages and queries that lost the most (page reports, Search Console).", "Check for crawl, indexing or tracking changes in the same period."]))
    drops = []
    for u, p in prev.items():
        c = cur.get(u) or {"clicks": 0, "impressions": 0, "position": None}
        if (p["clicks"] >= 5 and c["clicks"] <= p["clicks"] * 0.7) or (p["impressions"] >= 100 and c["impressions"] <= p["impressions"] * 0.7):
            drops.append((p["clicks"] - c["clicks"], p["impressions"] - c["impressions"], u, p, c))
    for _dc, _di, u, p, c in sorted(drops, reverse=True)[:8]:
        pg = pages.get(u)
        ptype = page_intel.classify(p["url"], pg.title if pg else None, pg.h1 if pg else None, home_path=home_path)["type"]
        s, comps = _score(intent=None, service=ptype in SERVICE_TYPES, pillar=False, imps=p["impressions"], volume=None, clicks=p["clicks"], declining=True,
                          tech=None, page_type=_scorer_page_type(ptype), effort="medium", confidence="medium")
        ev = ([_ev(f"Clicks: {p['clicks']} -> {c['clicks']} ({_pct(c['clicks'], p['clicks'])})", src)] if p["clicks"] or c["clicks"] else []) + \
            [_ev(f"Impressions: {p['impressions']} -> {c['impressions']} ({_pct(c['impressions'], p['impressions'])})", src)]
        if p.get("position") and c.get("position"):
            ev.append(_ev(f"Average position: {p['position']} -> {c['position']}", src))
        out.append(opportunity("decline_page", "organic_performance", f"Organic performance fell on {p['url']}",
                               "This page lost clicks or impressions from Google between the two latest 28-day periods. The data shows the drop, not its cause.",
                               urls=[p["url"]], keywords=[], evidence=ev, score=s, components=comps, confidence="medium",
                               success_measure=f"Search Console clicks and impressions for {p['url']} recover towards {p['clicks']} clicks / {p['impressions']} impressions per 28 days.",
                               steps=["Open the page report: compare the queries that lost impressions.", "Check the page in the latest crawl for indexing, status or content changes."]))
    return out


# ----------------------------------------------------------------------------- search intent alignment
def intent_mismatch(rows: list[dict], pages: dict[str, Page], lab: _Labels, home_path: str) -> list[dict]:
    by_page: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if r.get("page"):
            by_page[norm_url(r["page"])].append(r)
    out = []
    for u, qs in by_page.items():
        imps = sum(q["impressions"] for q in qs)
        if imps < 50:
            continue
        pg = pages.get(u)
        url = qs[0]["page"]
        cls = page_intel.classify(url, pg.title if pg else None, pg.h1 if pg else None, home_path=home_path)
        intents = defaultdict(float)
        for q in qs:
            q["intent"] = q.get("intent") or classify_intent(q["query"])["intent"]
            intents[q["intent"]] += q["impressions"]
        buying = sum(v for k, v in intents.items() if k in BUYING) / imps
        info = intents.get("informational", 0) / imps
        clicks = sum(q["clicks"] for q in qs)
        pos = round(sum((q["position"] or 0) * q["impressions"] for q in qs) / imps, 1)
        if buying >= 0.6 and cls["type"] in NOT_FOR_BUYERS:
            kind, intent, share, group = "intent_buying", "commercial", buying, "buying (transactional, commercial or local)"
            title = f"Buying searches land on a {cls['label'].lower()}: {url}"
            problem = (f"Most searches this page is shown for are buying searches, but it is a {cls['label'].lower()}. A service or landing page usually "
                       "matches these searches better.")
            steps = ["Check whether a service page for these searches exists; if so, link to it prominently from this page and strengthen it.",
                     "If none exists, plan one (confirm the business offers the service first)."]
        elif info >= 0.6 and cls["type"] in SERVICE_TYPES and pos > 10:
            kind, intent, share, group = "intent_info", "informational", info, "informational"
            title = f"Informational searches land on a service page: {url}"
            problem = (f"Most searches this {cls['label'].lower()} is shown for are questions or research searches, and it ranks low for them "
                       f"(average position {pos}). Searchers looking to learn are usually better served by a guide that links to the service page.")
            steps = ["Plan supporting informational content for these questions that links to the service page.",
                     "Keep the service page focused on the service and on converting visitors."]
        else:
            continue
        top = sorted([q for q in qs if q["intent"] in (BUYING if intent == "commercial" else {"informational"})], key=lambda q: -q["impressions"])[:4]
        ev = [_ev(f"Page type: {cls['label']} ({cls['reason']})", lab.classifier),
              _ev(f"{share * 100:.0f}% of the page's {imps} impressions are for {group} searches", f"{lab.gsc}; intent: {lab.classifier}")]
        ev += [_ev(f"“{q['query']}” ({q['intent']}): {q['impressions']} impressions, {q['clicks']} clicks, position {q['position']}", lab.gsc) for q in top]
        s, comps = _score(intent=SCORER_INTENT.get(intent), service=False, pillar=False, imps=imps, volume=None, clicks=clicks, declining=False, tech=None,
                          page_type=_scorer_page_type(cls["type"]), effort="medium", confidence="medium")
        out.append(opportunity(kind, "search_intent", title, problem, urls=[url], keywords=[q["query"] for q in top], evidence=ev, score=s, components=comps,
                               confidence="medium", steps=steps,
                               success_measure="Search Console: the searches above are answered by a page of the matching type, 28 days after the change."))
    return sorted(out, key=lambda o: -o["score"])[:8]


# ----------------------------------------------------------------------------- local SEO (only with local signals)
def local(db: Session, site: Site, user: User, crawl: Crawl | None, rows: list[dict], lab: _Labels) -> tuple[list[dict], dict]:
    if crawl is None:
        return [], {"relevant": False, "reason": "No crawl."}
    from ..api.crawls import local_seo
    try:
        data = local_seo(crawl.id, user, db)
    except Exception as exc:  # noqa: BLE001 - local checks are one source among many; reported, not hidden
        return [], {"relevant": False, "reason": f"Local SEO check failed: {exc}"}
    imps = sum(r["impressions"] for r in rows)
    local_imps = sum(r["impressions"] for r in rows if (r.get("intent") or classify_intent(r["query"])["intent"]) == "local")
    share = local_imps / imps if imps else 0
    prof = db.scalars(select(SiteProfile).where(SiteProfile.site_id == site.id).order_by(SiteProfile.version.desc()).limit(1)).first()
    from .site_profile import key_details
    areas = [a["value"] for a in key_details(prof.profile, site)["service_areas"] if a.get("value")] if prof else []
    signals = [x for x in (
        "LocalBusiness markup on the site" if data["has_local_schema"] else "",
        f"{len(data['location_pages'])} location or contact page(s)" if data["location_pages"] else "",
        f"{share * 100:.0f}% of Search Console impressions are local searches" if share >= 0.1 else "",
        f"{len(areas)} service area(s) in the Business Profile" if areas else "") if x]
    if not signals:
        return [], {"relevant": False, "reason": "No local signal: no LocalBusiness markup, location pages, local searches or service areas."}
    out = []
    loc_ev = _ev("Local signals: " + "; ".join(signals), f"{lab.crawl}; {lab.gsc}")
    pages = [p for p in data["location_pages"] if p["issues"]]
    home = site.url
    if not data["has_local_schema"]:
        s, comps = _score(intent="local_commercial", service=False, pillar=False, imps=local_imps or None, volume=None, clicks=None, declining=False,
                          tech="confirmed_low", page_type="homepage", effort="low", confidence="medium")
        out.append(opportunity("local_schema", "local_seo", "No LocalBusiness structured data on any crawled page",
                               "The project shows local signals, but no crawled page has LocalBusiness (or a subtype) markup with the business name, address and phone.",
                               urls=[p["url"] for p in data["location_pages"][:5]] or [home], keywords=[], score=s, components=comps, effort="low",
                               evidence=[loc_ev, _ev("No page in the crawl has LocalBusiness schema", lab.crawl)],
                               success_measure="A new crawl finds valid LocalBusiness markup on the contact or location pages.",
                               steps=["Add LocalBusiness markup with the real name, address and phone (only facts the business confirms)."]))
    if pages:
        s, comps = _score(intent="local_commercial", service=False, pillar=False, imps=local_imps or None, volume=None, clicks=None, declining=False,
                          tech="confirmed_low", page_type="service", effort="medium", confidence="medium")
        out.append(opportunity("local_pages", "local_seo", f"{len(pages)} location or contact page(s) miss local essentials",
                               "Location and contact pages are what local searchers land on; these miss markup, a phone number in the text or enough content.",
                               urls=[p["url"] for p in pages[:10]], keywords=[], score=s, components=comps,
                               evidence=[loc_ev] + [_ev(f"{p['url']}: {', '.join(p['issues'])}", lab.crawl) for p in pages[:6]],
                               success_measure="A new crawl no longer reports these issues on the listed pages."))
    nap = data["nap"]
    if not nap["consistent"]:
        s, comps = _score(intent="local_commercial", service=False, pillar=False, imps=local_imps or None, volume=None, clicks=None, declining=False,
                          tech="confirmed_medium", page_type="homepage", effort="low", confidence="high")
        out.append(opportunity("local_nap", "local_seo", "Business name, address or phone differ between pages",
                               "The site's own LocalBusiness markup states the business details in more than one way.",
                               urls=[b["url"] for b in data["businesses"][:8]], keywords=[], score=s, components=comps, effort="low", confidence="high",
                               evidence=[_ev(f"Variants in the site's markup: {nap['name_variants']} name(s), {nap['phone_variants']} phone number(s), "
                                             f"{nap['address_variants']} address(es)", lab.crawl)],
                               success_measure="A new crawl finds one name, one address and one phone number in the markup."))
    bad = [c for c in data["citations"] if not c["consistent"]]
    if bad:
        s, comps = _score(intent="local_commercial", service=False, pillar=False, imps=None, volume=None, clicks=None, declining=False, tech=None,
                          page_type="other", effort="medium", confidence="high")
        out.append(opportunity("local_citations", "local_seo", f"{len(bad)} imported citation(s) do not match the site's business details",
                               "Directory listings you imported differ from the name, address or phone in the site's markup.", urls=[], keywords=[],
                               score=s, components=comps, confidence="high",
                               evidence=[_ev(f"{c['source']}: differs in {', '.join(c['mismatches'])}", "Imported citations") for c in bad[:6]],
                               success_measure="Every imported citation matches the site's details."))
    return out, {"relevant": True, "signals": signals}


# ----------------------------------------------------------------------------- competitor keyword gaps (search results)
def competitor_gaps(plan: dict, qmap: dict[str, dict], lab: _Labels) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for g in plan["sections"]["competitor_strategy"].get("keyword_gaps") or []:
        if not g.get("competitors") or re.search(r"skip|ignore|not|covered", str(g.get("decision") or ""), re.I):
            continue
        groups[g.get("your_page") or ""].append(g)
    out = []
    for page, gs in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:6]:
        gsc = [qmap[g["keyword"].lower()] for g in gs if g["keyword"].lower() in qmap]
        imps = sum(q["impressions"] for q in gsc)
        label = str(gs[0].get("intent") or "").lower()
        intent = "local_commercial" if "local" in label else "transactional" if "transac" in label else "commercial_investigation" if "commerc" in label else "informational"
        ev = [_ev(f"Results for “{g['keyword']}” ({g.get('intent') or 'intent not classified'}) include {', '.join(g['competitors'][:4])}", lab.serp) for g in gs[:6]]
        ev += [_ev(f"“{q['query']}”: {q['impressions']} impressions, {q['clicks']} clicks, position {q['position']}", lab.gsc) for q in gsc[:4]]
        s, comps = _score(intent=intent, service=False, pillar=False, imps=imps or None, volume=None, clicks=sum(q["clicks"] for q in gsc) or None,
                          declining=False, tech=None, page_type="service" if page else "other", effort="medium", confidence="medium")
        title = (f"Competitors appear for {len(gs)} search(es) {page} targets" if page
                 else f"Competitors appear for {len(gs)} search(es) no page of yours targets")
        out.append(opportunity("competitor_serp", "competitor", title,
                               "Competing domains are found in search results for these searches. Results come from a metasearch provider and are not verified "
                               "Google rankings; a competitor covering a topic is not proof that the business offers it.",
                               urls=[page] if page else [], keywords=[g["keyword"] for g in gs], evidence=ev, score=s, components=comps,
                               steps=[g.get("action") for g in gs[:3] if g.get("action")],
                               success_measure="Search Console impressions and position for these searches, 28 days before and after the change."))
    return out


# ----------------------------------------------------------------------------- sources, performance, discovery
def _fingerprint(db: Session, site: Site) -> tuple:
    from .competitors import latest_crawl
    crawl = latest_crawl(db, site.id)
    return (crawl.id if crawl else None,
            db.scalar(select(func.max(GscRow.day)).where(GscRow.site_id == site.id)), db.scalar(select(func.count(GscRow.id)).where(GscRow.site_id == site.id)),
            db.scalar(select(func.max(Recommendation.updated_at)).where(Recommendation.site_id == site.id)),
            db.scalar(select(func.max(SiteProfile.id)).where(SiteProfile.site_id == site.id)),
            db.scalar(select(func.max(Crawl.id)).where(Crawl.site_id == site.id, Crawl.competitor_id.isnot(None))))


def _sources(db: Session, site: Site, plan: dict, crawl: Crawl | None, gsc: dict | None, local_info: dict) -> list[dict]:
    from .ai_recommend import _keyword_report
    s = plan["sections"]
    prof = db.scalars(select(SiteProfile).where(SiteProfile.site_id == site.id).order_by(SiteProfile.version.desc()).limit(1)).first()
    comp = s["competitor_strategy"]
    kw = _keyword_report(db, site)

    def src(name, label, state, detail):
        return {"source": name, "label": label, "state": state, "detail": detail}

    return [
        src("crawl", "Website crawl", AVAILABLE if crawl else UNAVAILABLE,
            f"Crawl #{crawl.id}, {crawl.pages_crawled} pages, {crawl.finished_at:%Y-%m-%d}" if crawl and crawl.finished_at else "No completed crawl: run one."),
        src("search_console", "Google Search Console", AVAILABLE if gsc else UNAVAILABLE,
            f"Query-page data {gsc['start']} to {gsc['end']}" if gsc else "Not connected or no data: clicks, impressions, CTR, position and declines are not available."),
        src("keyword_research", "Keyword research", AVAILABLE if kw else NO_DATA, "Latest keyword research is used." if kw else "No keyword research has been run."),
        src("competitors", "Competitor evidence", AVAILABLE if comp.get("available") or comp.get("keyword_gaps") else NO_DATA,
            "; ".join(comp.get("reasons") or []) or ("Competitors from search results and competitor crawls." if comp.get("available") else "No competitor evidence.")),
        src("business_profile", "Business Profile", AVAILABLE if prof else NO_DATA, f"Version {prof.version}" if prof else "Not built: business relevance is estimated from the site only."),
        src("google_analytics", "Google Analytics 4", AVAILABLE if s["analytics"]["available"] else UNAVAILABLE, s["analytics"].get("reason") or "Connected."),
        src("local", "Local SEO signals", AVAILABLE if local_info.get("relevant") else NO_DATA,
            "; ".join(local_info.get("signals") or []) or local_info.get("reason") or "Not checked."),
        src("search_volume", "Search volume", UNAVAILABLE, "No free official source: Search Console impressions are used as the demand signal (they are not search volume)."),
    ]


def performance(db: Session, site: Site, plan: dict) -> dict:
    """Recent change of the project's measured indicators: Search Console (28 days vs the previous 28) and the Site Health score
    of the two latest crawls. Observational only."""
    from . import history
    tr = plan["sections"]["tracking"]
    pts = history.trend(db, site.id)
    health = {"current": pts[-1]["score"] if pts else None, "previous": pts[-2]["score"] if len(pts) > 1 else None,
              "current_date": pts[-1]["date"] if pts else None, "previous_date": pts[-2]["date"] if len(pts) > 1 else None}
    return {"search_console": {"period": tr.get("period"), "current": tr.get("current"), "previous": tr.get("previous")}, "site_health": health,
            "note": "Observed changes, not proof of cause: seasonality, Google updates and other site changes also move these numbers."}


def discover(db: Session, site: Site, user: User, refresh: bool = False) -> dict:
    """All opportunities for one project, sorted by QRM priority score, with the data sources and recent performance."""
    fp = _fingerprint(db, site)
    hit = _cache.get(site.id)
    if not refresh and hit and hit[0] == fp and time.monotonic() - hit[1] < CACHE_TTL:
        result = hit[2]
    else:
        result = _discover(db, site, user)
        _cache[site.id] = (fp, time.monotonic(), result)
    return {**result, "coverage": coverage(db, site.id)}


def _discover(db: Session, site: Site, user: User) -> dict:
    from . import growth_plan
    from .competitors import latest_crawl
    started = time.monotonic()
    plan = growth_plan.build(db, site)
    crawl = latest_crawl(db, site.id)
    gsc = (plan["generated_for"] or {}).get("search_console")
    lab = _Labels(crawl, gsc)
    home_path = urlsplit(site.url).path.rstrip("/")
    pages = {norm_url(p.url): p for p in db.scalars(select(Page).where(Page.crawl_id == crawl.id, Page.is_html.is_(True)))} if crawl else {}
    _lo, _hi, rows = growth_plan.gsc_rows(db, site.id)
    qmap = {q["query"]: q for q in plan["sections"]["search_console"]["queries"]}
    opps = from_growth_plan(plan, lab)
    opps += declining(db, site, pages, lab, home_path)
    opps += intent_mismatch(rows, pages, lab, home_path)
    loc, local_info = local(db, site, user, crawl, rows, lab)
    opps += loc
    opps += competitor_gaps(plan, qmap, lab)
    seen, unique = set(), []
    for o in sorted(opps, key=lambda o: (-o["score"], o["title"])):
        if o["id"] not in seen:
            seen.add(o["id"])
            unique.append(o)
    cats = defaultdict(int)
    for o in unique:
        cats[o["category"]] += 1
    db.rollback()  # discovery reads only; make sure nothing a helper touched is kept
    return {
        "site_id": site.id, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "duration_ms": int((time.monotonic() - started) * 1000),
        "opportunities": unique,
        "categories": [{"id": c, "label": CATEGORIES[c], "count": cats[c]} for c in CATEGORIES if cats[c]],
        "summary": {"total": len(unique), "high": sum(1 for o in unique if o["priority"] == "high"),
                    "medium": sum(1 for o in unique if o["priority"] == "medium"), "low": sum(1 for o in unique if o["priority"] == "low")},
        "sources": _sources(db, site, plan, crawl, gsc, local_info),
        "performance": performance(db, site, plan),
        "data_notes": plan["data_notes"],
        "scoring": "QRM priority score (0-100) orders the work: business value, search opportunity, historical performance, technical importance, "
                   "conversion relevance, implementation effort and evidence confidence. It is an estimate, not a Google metric, and promises no result.",
    }


def coverage(db: Session, site_id: int) -> dict[str, list[int]]:
    """Opportunity id -> open strategies that already address it (so the dashboard can show what still needs a strategy)."""
    from sqlalchemy.exc import OperationalError, ProgrammingError
    out: dict[str, list[int]] = defaultdict(list)
    try:
        rows = db.execute(select(SeoStrategy.id, SeoStrategy.opportunity_ids).where(SeoStrategy.site_id == site_id, SeoStrategy.status.in_(OPEN_STRATEGY))).all()
    except (OperationalError, ProgrammingError):  # the strategy tables are not migrated yet: nothing can be covered
        db.rollback()
        return {}
    for sid, ids in rows:
        for i in ids or []:
            out[i].append(sid)
    return dict(out)


def clear_cache(site_id: int | None = None) -> None:
    if site_id is None:
        _cache.clear()
    else:
        _cache.pop(site_id, None)
