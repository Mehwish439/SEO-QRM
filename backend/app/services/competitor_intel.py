"""Competitor intelligence: per-service competitor analysis, keyword / SERP comparison and gaps (evidence for AI Recommendations).

Everything here is read from stored evidence and nothing is invented:
- competitors and their per-service relationships come from discovery (each verified on its own website);
- technical, on-page and content figures come from crawls of this project and of each competitor (measured);
- rankings come from dated SERP observations saved by discovery (``SerpReport`` rows with ``result.kind == "observation"``): a
  position is the search provider's sample on that date, never a permanent ranking, and a missing site is "not in the sample";
- Search Console rows (measured) are used when the project has them;
- backlinks for competitors are not available: no reliable source is configured, so no figure is shown.
Every number says where it came from (``data_kind``: measured, serp_observed, ai_inferred, estimated, unavailable).
Recommendations are made only for services verified in the Business Profile; topics competitors cover that are not one of the
project's verified services are listed separately as business expansion opportunities."""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..crawler.urls import registrable_domain
from ..models import Backlink, Competitor, GscRow, Job, Page, SerpReport, Site, utcnow
from . import competitors as comp_service
from . import geo_data, service_detect, service_review, site_profile

latest_crawl = comp_service.latest_crawl

DATA_KINDS = {
    "measured": "Measured from a crawl or Search Console",
    "serp_observed": "Observed in the search provider's sample on the date shown (not a guaranteed Google ranking)",
    "ai_inferred": "Inferred by AI; check it",
    "estimated": "Estimate from rules, not a forecast",
    "unavailable": "Not available from any configured source",
}
SAMPLE_NOTE = "Position in the search provider's sample on the observation date. One observation is not a permanent ranking."
BACKLINKS_UNAVAILABLE = ("Not available: no reliable backlink source is configured for competitor websites. Backlink counts are never "
                         "estimated.")
STALE_DAYS = 30


# ============================================================================ inputs
def verified_services(profile: dict | None) -> list[dict]:
    """The project's verified services (owner-verified, from settings or verified from the website), with their supporting page."""
    out, seen = [], set()
    for sec in ("services", "products"):
        for it in ((profile or {}).get("sections") or {}).get(sec) or []:
            if not isinstance(it, dict) or not site_profile.is_verified(it, sec):
                continue
            k = service_detect.key(it["value"])
            if k in seen:
                continue
            seen.add(k)
            page = (it.get("evidence") or {}).get("page_url") or next((s.get("url") for s in it.get("sources") or [] if s.get("url")), None)
            out.append({"name": it["value"], "category": it.get("category") or it["value"], "page_url": page, "origin": it.get("origin"),
                        "needs_recheck": bool(it.get("needs_recheck"))})
    return out


def detected_only(profile: dict | None) -> list[str]:
    return [it["value"] for sec in ("services", "products") for it in ((profile or {}).get("sections") or {}).get(sec) or []
            if isinstance(it, dict) and site_profile.is_detected(it, sec)]


def match_service(text: str, services: list[dict]) -> dict | None:
    """The verified service a page or keyword is about: every identifying word of the service appears in the text."""
    words = {service_detect.stem(w) for w in re.findall(r"[a-z0-9]+", (text or "").lower())}
    best = None
    for s in services:
        k = service_detect.key(s["name"])
        if k and k <= words and (best is None or len(k) > len(service_detect.key(best["name"]))):
            best = s
    return best


def _pos_of(results: list[dict], domain: str) -> tuple[int | None, str | None]:
    for r in results or []:
        if registrable_domain(urlsplit(r.get("url") or "").hostname or "") == domain:
            return r.get("position"), r.get("url")
    return None, None


# ============================================================================ keyword / SERP comparison
def observations(db: Session, site: Site, days: int = 365) -> dict[str, list[SerpReport]]:
    since = utcnow() - timedelta(days=days)
    by_kw: dict[str, list[SerpReport]] = defaultdict(list)
    for r in db.scalars(select(SerpReport).where(SerpReport.site_id == site.id, SerpReport.collected_at >= since).order_by(SerpReport.collected_at)):
        if (r.result or {}).get("kind") == "observation":
            by_kw[r.keyword.lower()].append(r)
    return by_kw


def gsc_for(db: Session, site: Site, keywords: list[str]) -> dict:
    """Search Console figures (measured) for the observed keywords; ``available`` is False when the project has no Search Console data."""
    has = db.scalar(select(func.count()).select_from(GscRow).where(GscRow.site_id == site.id, GscRow.dataset == "query_page"))
    if not has:
        return {"available": False}
    out: dict[str, dict] = {}
    rows = db.execute(select(func.lower(GscRow.query), func.sum(GscRow.impressions), func.sum(GscRow.clicks),
                             func.sum(GscRow.position * GscRow.impressions), func.max(GscRow.day))
                      .where(GscRow.site_id == site.id, GscRow.dataset == "query_page", func.lower(GscRow.query).in_([k.lower() for k in keywords]))
                      .group_by(func.lower(GscRow.query))).all() if keywords else []
    for q, imp, clicks, wpos, last in rows:
        out[q] = {"impressions": imp, "clicks": clicks, "position": round(wpos / imp, 1) if imp and wpos is not None else None,
                  "until": last.isoformat() if last else None}
    return {"available": True, "rows": out}


def serp_comparison(db: Session, site: Site, comps: list[Competitor], services: list[dict]) -> dict:
    own = registrable_domain(urlsplit(site.url).hostname or "")
    obs = observations(db, site)
    gsc = gsc_for(db, site, list(obs))
    rows = []
    for kw, reps in obs.items():
        last, prev = reps[-1], (reps[-2] if len(reps) > 1 else None)
        res = (last.result or {}).get("results") or []
        pres = ((prev.result or {}).get("results") or []) if prev else None
        own_pos, own_url = _pos_of(res, own)
        own_prev = _pos_of(pres, own)[0] if pres is not None else None
        rivals = []
        for c in comps:
            p, u = _pos_of(res, c.domain)
            pp = _pos_of(pres, c.domain)[0] if pres is not None else None
            if p is not None or pp is not None:
                rivals.append({"id": c.id, "name": c.name, "domain": c.domain, "position": p, "url": u,
                               "title": next((r.get("title") for r in res if r.get("url") == u), None), "previous_position": pp})
        svc = (last.result or {}).get("service")
        vsvc = next((s for s in services if svc and service_detect.key(s["name"]) == service_detect.key(svc)), None) or match_service(kw, services)
        g = (gsc.get("rows") or {}).get(kw) if gsc["available"] else None
        state = "shared" if own_pos and any(r["position"] for r in rivals) else "missing" if any(r["position"] for r in rivals) else \
            "yours_only" if own_pos else "neither"
        rows.append({
            "keyword": last.keyword, "service": vsvc["name"] if vsvc else svc, "service_verified": bool(vsvc), "place": (last.result or {}).get("place"),
            "country": last.country, "provider": last.provider, "observed_at": last.collected_at.isoformat() if last.collected_at else None,
            "previous_observed_at": prev.collected_at.isoformat() if prev and prev.collected_at else None, "observations": len(reps),
            "sample_size": len(res), "state": state,
            "you": {"position": own_pos, "url": own_url, "previous_position": own_prev,
                    "change": (own_prev - own_pos) if own_pos and own_prev else None,
                    "label": f"#{own_pos}" if own_pos else f"Not in the top {len(res)} of the sample"},
            "competitors": sorted(rivals, key=lambda r: r["position"] or 99),
            "search_console": ({"data_kind": "measured", **g} if g else {"data_kind": "measured", "impressions": None, "note": "No Search Console rows for this query."})
            if gsc["available"] else {"data_kind": "unavailable", "note": "No Search Console data for this project."},
            "volume": {"data_kind": "unavailable", "value": None, "note": "Search volume is not available from a configured source."},
            "data_kind": "serp_observed",
        })
    rows.sort(key=lambda r: ({"missing": 0, "shared": 1, "yours_only": 2, "neither": 3}[r["state"]], r["keyword"]))
    counts = {k: sum(r["state"] == k for r in rows) for k in ("shared", "missing", "yours_only", "neither")}
    return {"rows": rows, "counts": counts, "note": SAMPLE_NOTE, "search_console_available": gsc["available"]}


# ============================================================================ competitor website analysis
def _site_figures(db: Session, site: Site, competitor: Competitor | None) -> dict:
    crawl = latest_crawl(db, site.id, competitor.id if competitor else None)
    if crawl is None:
        return {"status": "not_crawled", "data_kind": "unavailable",
                "reason": "Not crawled yet: crawl this website to measure its technical, on-page and content SEO." if competitor else "Crawl your website first."}
    p = comp_service.crawl_profile(db, crawl)
    p.pop("_terms", None)
    p.pop("_page_terms", None)
    schema = p.get("schema_types") or {}
    return {"status": "measured", "data_kind": "measured", "crawl_id": crawl.id, "crawled_at": p["crawled_at"],
            "partial": bool(p.get("limit_reached")),
            "technical": {"health_score": p["score"], "urls_crawled": p["urls_crawled"], "indexable_pages": p["indexable_pages"],
                          "issues_by_severity": p["issues_by_severity"], "avg_response_ms": p["avg_response_ms"], "sitemap_urls": p["sitemap_urls"],
                          "avg_depth": p["avg_depth"]},
            "on_page": {"avg_title_length": p["avg_title_length"], "avg_description_length": p["avg_description_length"],
                        "pages_missing_description": p["pages_missing_description"], "avg_h2_per_page": p["avg_h2_per_page"],
                        "avg_images_per_page": p["avg_images_per_page"]},
            "content": {"avg_word_count": p["avg_word_count"], "indexable_pages": p["indexable_pages"], "avg_internal_links_out": p["avg_internal_links_out"]},
            "local": {"local_business_schema": any("business" in t.lower() or t.lower() in ("organization", "localbusiness") for t in schema),
                      "schema_types": sorted(schema)[:15]}}


def analysis(db: Session, site: Site, comps: list[Competitor]) -> dict:
    own = _site_figures(db, site, None)
    own_links = db.scalar(select(func.count()).select_from(Backlink).where(Backlink.site_id == site.id)) or 0
    own["backlinks"] = ({"data_kind": "measured", "rows": own_links, "note": "Backlinks imported or checked for your website."} if own_links
                        else {"data_kind": "unavailable", "rows": None, "note": "No backlink data for your website."})
    out = []
    for c in comps:
        fig = _site_figures(db, site, c)
        ev = (c.details or {}).get("evidence") or {}
        loc = ev.get("location") or {}
        fig["local"] = {**(fig.get("local") or {}), "stated_location": c.location or None, "serves_market": loc.get("match"),
                        "location_source": loc.get("source"), "data_kind": "measured" if loc else "unavailable"}
        fig["backlinks"] = {"data_kind": "unavailable", "rows": None, "note": BACKLINKS_UNAVAILABLE}
        out.append({"id": c.id, "name": c.name, "domain": c.domain, "url": c.url, **fig})
    return {"you": own, "competitors": out}


# ============================================================================ gaps
def _gid(*parts: str) -> str:
    return hashlib.sha1("|".join(p or "" for p in parts).encode()).hexdigest()[:12]


def gaps(db: Session, site: Site, comps: list[Competitor], cmp: dict, services: list[dict], content: dict | None) -> list[dict]:
    """Each gap names the competitor, its page, the keyword or topic, your page, the observed difference and its evidence."""
    by_id = {c.id: c for c in comps}
    out: list[dict] = []
    for row in cmp["rows"]:
        svc = next((s for s in services if s["name"] == row["service"]), None)
        for r in row["competitors"]:
            if not r["position"]:
                continue
            you = row["you"]["position"]
            if you and you <= r["position"]:
                continue
            diff = (f"{r['name']} is #{r['position']} for “{row['keyword']}”; your site is "
                    + (f"#{you}" if you else f"not in the top {row['sample_size']}") + f" (search sample of {row['observed_at'][:10]}).")
            out.append({
                "id": _gid("kw", row["keyword"], r["domain"]), "type": "keyword" if not you else "position", "service": row["service"],
                "service_verified": row["service_verified"], "keyword": row["keyword"], "location": row["place"],
                "competitor": {"id": r["id"], "name": r["name"], "domain": r["domain"]}, "competitor_url": r["url"], "competitor_page": r.get("title"),
                "your_page": row["you"]["url"] or (svc or {}).get("page_url"), "difference": diff,
                "evidence": [f"{row['provider']} search sample, {row['country'].upper()}, observed {row['observed_at'][:10]} ({row['observations']} observation(s))",
                             f"{r['name']} ranking page: {r['url']}"] + ([f"Search Console: {row['search_console'].get('impressions')} impressions, average position "
                                                                       f"{row['search_console'].get('position')}"] if row["search_console"].get("impressions") else []),
                "why": "Customers searching for this service in your market see this competitor and not you.",
                "action": (f"Strengthen {row['you']['url'] or (svc or {}).get('page_url')} for “{row['keyword']}”" if (row["you"]["url"] or (svc or {}).get("page_url"))
                           else f"Create a page for “{row['keyword']}”"),
                "data_kind": "serp_observed", "observed_at": row["observed_at"],
            })
    for kind, items in (("missing_page", (content or {}).get("missing_pages") or []), ("missing_section", (content or {}).get("missing_sections") or [])):
        for it in items:
            tp = it.get("their_page") or {}
            c = by_id.get((it.get("competitor") or {}).get("id"))
            if c is None:
                continue
            topic = f"{tp.get('title') or ''} {tp.get('h1') or ''}"
            svc = match_service(topic, services)
            out.append({
                "id": _gid(kind, tp.get("url") or "", (it.get("your_page") or {}).get("url") or ""), "type": kind, "service": svc["name"] if svc else None,
                "service_verified": bool(svc), "keyword": None, "topic": tp.get("h1") or tp.get("title"), "location": None,
                "competitor": {"id": c.id, "name": c.name, "domain": c.domain}, "competitor_url": tp.get("url"), "competitor_page": tp.get("title"),
                "your_page": (it.get("your_page") or {}).get("url") or (svc or {}).get("page_url"), "difference": it.get("evidence"),
                "missing_headings": it.get("missing_headings") or [], "word_gap": it.get("word_gap"),
                "evidence": [f"Crawl of {c.domain}: {tp.get('url')} ({tp.get('words') or 'unknown'} words)"]
                            + ([f"Your page: {(it.get('your_page') or {}).get('url')}"] if it.get("your_page") else []),
                "why": ("A competitor covers this topic and your website does not." if kind == "missing_page"
                        else "A competitor's page on the same topic answers questions your page leaves out."),
                "action": it.get("action"), "data_kind": "measured", "observed_at": None,
            })
    for it in (content or {}).get("missing_schema") or []:
        out.append({"id": _gid("schema", it["schema_type"]), "type": "missing_schema", "service": None, "service_verified": False, "keyword": None,
                    "topic": f"{it['schema_type']} structured data", "location": None, "competitor": {"id": None, "name": ", ".join(it["competitors"][:3]), "domain": None},
                    "competitor_url": None, "competitor_page": None, "your_page": site.url,
                    "difference": f"{len(it['competitors'])} competitor(s) use {it['schema_type']} structured data on {it['pages']} page(s); your website does not.",
                    "evidence": [f"Crawls of {', '.join(it['competitors'][:5])}"], "why": "Structured data helps search engines understand the business and its pages.",
                    "action": it["action"], "data_kind": "measured", "observed_at": None, "site_wide": True})
    return out


# ============================================================================ expansion opportunities (facts, not recommendations)
AI_NOTE = ("Competitor intelligence does not write recommendations from templates. Its gaps and comparisons are evidence for AI "
           "Recommendations, where the configured AI model analyses them with your pages and Search Console data.")


def expansion(gap_list: list[dict], services: list[dict]) -> tuple[list[dict], dict]:
    """Topics a competitor covers that are not one of your verified services (a fact for you to judge), and counts."""
    found: dict[str, dict] = {}
    skipped_unverified = 0
    for g in gap_list:
        if g.get("site_wide") or g["service_verified"]:
            continue
        if g["type"] == "missing_page" and not g.get("keyword"):
            key = " ".join(sorted(service_detect.key(g.get("topic") or ""))) or (g.get("topic") or "")
            e = found.setdefault(key, {"id": _gid("exp", key), "topic": g.get("topic"), "competitors": [], "pages": [], "data_kind": "measured",
                                       "note": "A competitor offers or covers this and it is not one of your verified services. Add it to the "
                                               "Business Profile only if you offer it."})
            if g["competitor"]["name"] not in e["competitors"]:
                e["competitors"].append(g["competitor"]["name"])
            if g.get("competitor_url") and len(e["pages"]) < 3:
                e["pages"].append(g["competitor_url"])
        else:
            skipped_unverified += 1
    meta = {"skipped_unverified_service": skipped_unverified, "verified_services": len(services)}
    return sorted(found.values(), key=lambda e: -len(e["competitors"])), meta


# ============================================================================ per-company intelligence (measured from crawls; every item has its page)
INDUSTRY_PATH = re.compile(r"/(industr(y|ies)|sectors?|verticals?|who-we-serve|markets?-we-serve|clients?-we-serve)(/|$)", re.I)
LOCATION_PATH = re.compile(r"/(locations?|areas?-(we-)?served?|service-areas?|cities)(/|$)", re.I)
PRODUCT_PATH = re.compile(r"/(products?|shop|store|pricing|plans|packages)(/|$)", re.I)
NOUN_HINT = re.compile(r"\b(services?|solutions?|management|marketing|design|development|consulting|optimi[sz]ation|advertising|integration|"
                       r"support|maintenance|hosting|audit|strategy|branding|repair|installation|cleaning|therapy|treatment|training)\b", re.I)
ARCHIVE = re.compile(r"/(author|category|tag|page)/|\barchives?\b", re.I)
_CODE_WORDS = {"in", "or", "me", "oh", "ok", "hi", "de", "al", "pa", "ma", "la", "co", "id", "ga", "mo", "va", "wa", "ne", "on", "ab", "sa", "ct", "md", "ia"}
PLACE_NAMES = frozenset(n.lower() for regs in geo_data.REGIONS.values() for n in regs.values()) | \
    frozenset(c.lower() for regs in geo_data.CITIES.values() for cs in regs.values() for c in cs)
PLACE_CODES = frozenset(code.lower() for regs in geo_data.REGIONS.values() for code in regs) - _CODE_WORDS


def names_place(p: dict, own_places: tuple[str, ...]) -> bool:
    """True when a page is named for a state, province or city other than your market's ("Colorado Springs SEO", "/bloomingdale-fl-seo/")."""
    text = f" {_label(p).lower()} "
    slug = [x for x in re.split(r"[-_/]+", (urlsplit(p["url"]).path or "").lower()) if x]
    if any(t in PLACE_CODES and t not in own_places for t in slug[:-1]):
        return True  # another state's code ("bloomingdale-fl-seo" when your market is Bloomingdale, IL)
    slug_text = f" {' '.join(slug)} "
    if any(f" {pl} " in text or f" {pl} " in slug_text for pl in own_places if pl and len(pl) > 2):
        return False  # named for one of your market's cities
    m = re.search(r"(?:,\s*|\s)([A-Z]{2})$", _label(p))  # "Digital Marketing Des Plaines IL": a town page, even in your own state
    return bool(m and m.group(1).lower() in (PLACE_CODES | set(own_places))) or any(f" {n} " in text for n in PLACE_NAMES)


def tidy(name: str) -> str:
    """ALL-CAPS menu labels read as titles; short acronyms (AI, SEO, PPC) stay upper case."""
    if name.isupper():
        return " ".join(w if len(w) <= 3 else w.capitalize() for w in name.split())
    return name


SEP = re.compile(r"\s+[|\-\u2013\u2014:\u00b7]\s+")
COMPLETE_NOTE = ("Traffic, rankings beyond the saved search samples, search volume and backlinks are not available from free sources "
                 "and are never estimated.")


def _pages(db: Session, crawl_id: int, limit: int = 3000) -> list[dict]:
    rows = db.execute(select(Page.url, Page.title, Page.h1, Page.meta_description, Page.word_count, Page.inlinks, Page.pagerank, Page.data)
                      .where(Page.crawl_id == crawl_id, Page.indexable.is_(True)).limit(limit)).all()
    return [{"url": u, "title": (t or "").strip(), "h1": (h or "").strip(), "meta_description": bool((m or "").strip()), "meta_length": len((m or "").strip()),
             "words": wc or 0, "inlinks": il or 0, "pagerank": round(pr or 0, 4),
             "h2": sum(1 for x in (d or {}).get("headings") or [] if x.get("level") == 2)} for u, t, h, m, wc, il, pr, d in rows]


_HEADLINE_WORDS = re.compile(r"[.!]\s|[.!]$|\b(your|you|we|our|that|built|delivers?)\b", re.I)
_JOINED = re.compile(r"[a-z]{3}[A-Z][a-z]")  # "DesignDesigned": two headings run together (case-sensitive)


class _Headline:
    @staticmethod
    def search(text: str) -> bool:
        return bool(_HEADLINE_WORDS.search(text) or _JOINED.search(text))


HEADLINE = _Headline()
NOT_OFFER = re.compile(r"\b(resources?|results?|start your|project|pricing|case stud\w*|award|insights?|divisions?)\b", re.I)
# WordPress / theme demo content left on a live site ("Markup: Image Alignment", "Template: Comments", "Sample Page") and navigation
# hubs that list offerings without being one ("Main Services", "Press"): never an offering, whatever the industry.
DEMO_PAGE = re.compile(r"^(markup|template|post format|edge case)\s*:|\b(sample page|hello world|lorem ipsum|image alignment|text alignment)\b|^front page$", re.I)
NAV_HUB = re.compile(r"^(main|our|all|other|more|featured|core|key)?\s*(services?|solutions?|offerings?|products?|capabilities)$|"
                     r"^(press|press room|newsroom|news|media|in the news|sitemap)$", re.I)


def _label(p: dict) -> str:
    """The page's own name for what it is about: its H1, unless the H1 is a marketing sentence ("Built Fast. Built to Last.", "A web design
    company that delivers results"); then the first part of its title."""
    h1 = " ".join((p.get("h1") or "").split())
    title = " ".join(SEP.split(p.get("title") or "")[0].split())
    t = h1 if h1 and not (HEADLINE.search(h1) or len(h1.split()) > 6) else (title or h1)
    return t[:90]


def page_kind(p: dict) -> tuple[str, str]:
    """(kind, confidence) of a crawled page from its URL path and its title / H1. Articles are never services."""
    path = urlsplit(p["url"]).path or "/"
    text = f"{p.get('title') or ''} {p.get('h1') or ''}"
    if path.rstrip("/") == "":
        return "home", "high"
    if ARCHIVE.search(path) or ARCHIVE.search(p.get("title") or ""):
        return "other", "high"  # blog archives (category, tag, author pages) are never services
    if comp_service.ARTICLE_PATH.search(path) or comp_service.is_article(p.get("title")) or comp_service.is_article(p.get("h1")):
        return "content", "high"
    if INDUSTRY_PATH.search(path):
        return "industry", "high"
    if LOCATION_PATH.search(path):
        return "location", "high"
    if comp_service.OFFER_PATH.search(path):
        return "service", "high"
    if PRODUCT_PATH.search(path):
        return "product", "medium"
    if comp_service.SERVICE_NOISE.search(path) or comp_service.SERVICE_NOISE.search(_label(p)):
        return "other", "high"
    if NOUN_HINT.search(text):
        return "service", "medium"
    segs = [x for x in path.split("/") if x]
    if len(segs) == 1 and 1 <= len(_label(p).split()) <= 4 and not re.search(r"\d", segs[0]):
        return "service", "low"  # a short named top-level page ("/video-production/"): possibly an offering, low confidence
    return "other", "low"


def _summary(p: dict | None) -> dict | None:
    if p is None:
        return None
    return {k: p[k] for k in ("url", "title", "h1", "meta_description", "meta_length", "words", "h2", "inlinks")}


def offerings(pages: list[dict], places: tuple[str, ...] = (), brand: set[str] = frozenset()) -> dict:
    """Services / products / industries / location pages a website has, each named by its own page (one entry per wording)."""
    filler = {w for pl in places for w in pl.lower().split()} | set(brand)
    out: dict[str, dict] = {"service": {}, "product": {}, "industry": {}, "location": {}, "content": {}}
    for p in sorted(pages, key=lambda x: (-x["inlinks"], -x["pagerank"])):
        kind, conf = page_kind(p)
        if kind in ("service", "product") and names_place(p, tuple(pl.lower() for pl in places)):
            kind, conf = "location", "medium"  # a landing page for another city or state, not a separate offering
        if kind not in out:
            continue
        name = tidy(_label(p))
        if name and (DEMO_PAGE.search(name) or DEMO_PAGE.search(p.get("title") or "") or NAV_HUB.fullmatch(name.strip())):
            continue
        if not name or (kind in ("service", "product", "industry") and (not service_detect.usable(name, set()) or len(name.split()) > 7
                                                                          or NOT_OFFER.search(name) or HEADLINE.search(name))):
            continue
        k = service_detect.key(name, filler)
        if not k or k in out[kind]:
            continue
        out[kind][k] = {"name": name, "key": k, "url": p["url"], "confidence": conf, "page": p,
                        "evidence": f"{kind} page: “{p.get('title') or name}”" + (" (service path)" if comp_service.OFFER_PATH.search(urlsplit(p['url']).path or "") else "")}
    return out


_SAME = {"websit": "web", "website": "web", "site": "web"}  # "Website Design" is "Web Design"


def _match(a: dict, b: dict) -> bool:
    ka, kb = frozenset(_SAME.get(w, w) for w in a["key"]), frozenset(_SAME.get(w, w) for w in b["key"])
    if ka and kb and (ka <= kb or kb <= ka):
        return True
    return any(rx.search(b["name"]) for rx in comp_service._synonym_patterns(a["name"])) or \
        any(rx.search(a["name"]) for rx in comp_service._synonym_patterns(b["name"]))  # noqa: SLF001 - shared wording rules


def _best(t: dict, mine: list[dict]) -> dict | None:
    """Your closest matching offer: most words in common, then fewest extra words ("Web Design Agency" pairs with "Website Design",
    not "Ecommerce Website Design")."""
    norm = lambda k: frozenset(_SAME.get(w, w) for w in k)  # noqa: E731
    kt = norm(t["key"])
    hits = [o for o in mine if _match(t, o)]
    return max(hits, key=lambda o: (len(kt & norm(o["key"])), -len(norm(o["key"]) ^ kt)), default=None)


def _differences(t: dict, y: dict | None) -> list[str]:
    """Measured differences between their page and your page for the same service (facts, not advice)."""
    if y is None:
        return ["Your website has no dedicated page for this service (it is named only elsewhere on your site)."]
    out = []
    if t["words"] - y["words"] >= 300 and t["words"] >= 1.5 * max(1, y["words"]):
        out.append(f"Their page has {t['words']} words; yours has {y['words']}.")
    if t["h2"] - y["h2"] >= 3:
        out.append(f"Their page has {t['h2']} H2 sections; yours has {y['h2']}.")
    if t["meta_description"] and not y["meta_description"]:
        out.append("Their page has a meta description; yours has none.")
    if t["inlinks"] - y["inlinks"] >= 5 and t["inlinks"] >= 2 * max(1, y["inlinks"]):
        out.append(f"Their site links to the page {t['inlinks']} times internally; yours {y['inlinks']} times.")
    if t["h1"] and not y["h1"]:
        out.append("Your page has no H1 heading.")
    return out


def own_offerings(db: Session, site: Site, services: list[dict], places: tuple[str, ...]) -> tuple[dict, list[dict], set[str]]:
    crawl = latest_crawl(db, site.id)
    pages = _pages(db, crawl.id) if crawl else []
    offs = offerings(pages, places)
    # your side: the services detected on your whole website plus pages under a services path; general headings and articles are not offers
    offs["service"] = {k: v for k, v in offs["service"].items() if v["confidence"] == "high"}
    by_url = {p["url"]: p for p in pages}
    for s in services:  # your services as detected or verified, with their page when the crawl has it
        k = service_detect.key(s["name"], {w for pl in places for w in pl.split()})
        # only an identical offer is a duplicate: "Website Design" stays next to "Ecommerce Website Design" (the general service must
        # remain to match a competitor's "Web Design Firm"; dropping it as "covered" made your own services look like gaps)
        if k and not any(frozenset(_SAME.get(w, w) for w in k) == frozenset(_SAME.get(w, w) for w in o["key"]) for o in offs["service"].values()):
            pg = by_url.get(s.get("page_url") or "")
            offs["service"][k] = {"name": s["name"], "key": k, "url": s.get("page_url"), "confidence": "medium", "page": pg,
                                  "evidence": f"named on your website ({s.get('origin') or 'detected'})"}
    words = {service_detect.stem(w) for p in pages for w in re.findall(r"[a-z0-9]+", f"{p['title']} {p['h1']}".lower())}
    return offs, pages, words


def company_intel(db: Session, site: Site, c: Competitor, own: dict, own_words: set[str], obs: dict, places: tuple[str, ...]) -> dict:
    d = c.details or {}
    crawl = latest_crawl(db, site.id, c.id)
    # the company's own name is filler in its page names, except words that name a service you offer too ("Chicago Website Design SEO
    # Company" must not strip "website" and "design" from its "Website Revamp" page)
    service_words = {w for o in list(own["service"].values()) + list(own["product"].values()) for w in o["key"]}
    brand = {w for w in re.findall(r"[a-z0-9]+", f"{c.name} {c.domain.split('.')[0]}".lower())
             if len(w) > 2 and service_detect.stem(w) not in service_words and w not in service_words}
    if crawl is not None:
        pages = _pages(db, crawl.id)
        offs = offerings(pages, places, brand)
        source = {"kind": "crawl", "crawl_id": crawl.id, "crawled_at": crawl.finished_at.isoformat() if crawl.finished_at else None,
                  "pages_analyzed": len(pages), "partial": bool((crawl.stats or {}).get("limit_reached"))}
    else:  # not crawled: only what verification read (a few pages); marked partial
        a = d.get("analysis") or {}
        pages = []
        offs = {"service": {}, "product": {}, "industry": {}, "location": {}, "content": {}}
        for x in a.get("not_offered_by_you") or []:
            k = service_detect.key(x["name"])
            offs["service"][k] = {"name": x["name"], "key": k, "url": x.get("url"), "confidence": "medium", "page": None, "evidence": "service link on its website"}
        for nm in a.get("shared_with_you") or []:
            k = service_detect.key(nm)
            offs["service"].setdefault(k, {"name": nm, "key": k, "url": None, "confidence": "medium", "page": None, "evidence": "named on its website"})
        source = {"kind": "verification", "pages_analyzed": len(a.get("important_pages") or d.get("evidence_pages") or []), "partial": True,
                  "note": "Not crawled yet: only the pages read during verification were analysed. Crawl this competitor for a full analysis."}
    theirs = list(offs["service"].values()) + list(offs["product"].values())
    mine = list(own["service"].values()) + list(own["product"].values())
    shared, they_only = [], []
    for t in theirs:
        m = _best(t, mine)
        if m:
            tp, yp = _summary(t["page"]), _summary(m.get("page"))
            shared.append({"service": t["name"], "yours": m["name"], "their_page": tp or {"url": t["url"]}, "your_page": yp or ({"url": m["url"]} if m.get("url") else None),
                           "differences": _differences(tp, yp) if tp else [], "confidence": "high" if t["confidence"] == m["confidence"] == "high" else "medium",
                           "evidence": [t["url"], m.get("url")]})
        else:
            they_only.append({"name": t["name"], "url": t["url"], "confidence": t["confidence"], "evidence": t["evidence"]})
    you_only = [{"name": o["name"], "url": o.get("url"), "confidence": o["confidence"]} for o in mine if not any(_match(o, t) for t in theirs)]
    content = list(offs["content"].values())
    gaps = []
    for t in content:
        missing = set(t["key"]) - own_words
        if t["key"] and len(missing) * 2 > len(t["key"]):
            gaps.append({"topic": t["name"], "url": t["url"], "missing_words": sorted(missing)[:6], "confidence": "medium",
                         "evidence": f"article on {c.domain}; your page titles and H1s do not use: {', '.join(sorted(missing)[:6])}"})
    kw = []
    for reps in obs.values():
        res = (reps[-1].result or {}).get("results") or []
        pos, url = _pos_of(res, c.domain)
        if pos:
            yours = _pos_of(res, registrable_domain(urlsplit(site.url).hostname or ""))[0]
            kw.append({"keyword": reps[-1].keyword, "position": pos, "url": url, "your_position": yours, "observed_at": reps[-1].collected_at.isoformat() if reps[-1].collected_at else None,
                       "provider": reps[-1].provider, "data_kind": "serp_observed"})
    kw.sort(key=lambda x: x["position"])
    landing = sorted((p for p in pages if page_kind(p)[0] in ("home", "service", "product")), key=lambda p: (-p["inlinks"], -p["pagerank"]))[:8]
    loc = (d.get("evidence") or {}).get("location") or {}
    markets = [{"name": c.location, "source": loc.get("source") or "its website", "confidence": d.get("geo_confidence") or "medium"}] if c.location else []
    markets += [{"name": x["name"], "source": x["url"], "confidence": "high"} for x in list(offs["location"].values())[:10]]
    missing = [m for m, ok in (("services", bool(theirs)), ("crawl", crawl is not None), ("search observations", bool(kw))) if not ok]
    return {"id": c.id, "name": c.name, "domain": c.domain, "url": c.url, "category": d.get("category") or (c.kind or "").lower() or None,
            "category_label": d.get("category_label") or (f"{c.kind} competitor" if c.kind else None), "geo_confidence": d.get("geo_confidence"),
            "verification": d.get("verification"), "checked_at": d.get("checked_at") or (c.verified_at.isoformat() if c.verified_at else None),
            "source": source,
            "services": [{k: v for k, v in x.items() if k not in ("page", "key")} for x in offs["service"].values()][:30],
            "products": [{k: v for k, v in x.items() if k not in ("page", "key")} for x in offs["product"].values()][:15],
            "industries": [{k: v for k, v in x.items() if k not in ("page", "key")} for x in offs["industry"].values()][:15],
            "markets": markets, "landing_pages": [_summary(p) for p in landing],
            "content_topics": [{"topic": x["name"], "url": x["url"]} for x in content][:20],
            "keyword_evidence": kw[:20],
            "comparison": {"shared": shared[:20], "they_offer_you_dont": they_only[:20], "you_offer_they_dont": you_only[:20], "content_gaps": gaps[:15]},
            "completeness": {"complete": not missing and not source.get("partial"), "missing": missing, "note": COMPLETE_NOTE}}


def opportunities(companies: list[dict]) -> list[dict]:
    """Opportunities across competitors, ranked by how many competitors show them and how strong the evidence is. Each one names its
    pages; offerings you do not have are only worth a page if you actually offer them."""
    groups: dict[tuple, dict] = {}

    def add(kind, key, title, comp, ev, conf, extra=None):
        extra = dict(extra or {})
        diffs = [f"{comp}: {d}" for d in extra.pop("differences", [])]
        g = groups.setdefault((kind, key), {"type": kind, "title": title, "competitors": [], "evidence": [], "confidence": conf, **extra})
        if diffs:
            g["differences"] = list(dict.fromkeys((g.get("differences") or []) + diffs))[:8]
        if comp not in g["competitors"]:
            g["competitors"].append(comp)
        if ev and ev not in g["evidence"] and len(g["evidence"]) < 6:
            g["evidence"].append(ev)
        if conf == "high":
            g["confidence"] = "high"
    for co in companies:
        cmpn = co["comparison"]
        for x in cmpn["they_offer_you_dont"]:
            add("new_offering", frozenset(service_detect.key(x["name"])), x["name"], co["name"], x["url"], x["confidence"],
                {"note": "Competitors offer this and your website does not. Create a page only if you offer it."})
        for x in cmpn["shared"]:
            if x["differences"] and x.get("your_page"):
                add("strengthen_page", (x["yours"], (x["your_page"] or {}).get("url")), f"Strengthen your “{x['yours']}” page", co["name"],
                    (x["their_page"] or {}).get("url"), x["confidence"], {"your_page": (x["your_page"] or {}).get("url"), "differences": x["differences"]})
            elif not x.get("your_page"):
                add("missing_page", frozenset(service_detect.key(x["yours"])), f"Create a dedicated page for “{x['yours']}”", co["name"],
                    (x["their_page"] or {}).get("url"), x["confidence"])
        for x in cmpn["content_gaps"]:
            add("content_topic", frozenset(x["missing_words"]), x["topic"], co["name"], x["url"], "medium",
                {"note": "Competitors publish on this topic and your page titles do not cover it. A topic is not a service."})
        for x in co["keyword_evidence"]:
            if not x["your_position"] or x["your_position"] > x["position"]:
                add("keyword", x["keyword"].lower(), x["keyword"], co["name"], f"{x['url']} (#{x['position']}, {x['provider']} sample {(x['observed_at'] or '')[:10]})", "medium",
                    {"note": "Seen in the saved search samples: a competitor appears above you or you are not in the sample."})
    weight = {"keyword": 3, "missing_page": 3, "strengthen_page": 2, "new_offering": 2, "content_topic": 1}
    out = []
    for g in groups.values():
        n = len(g["competitors"])
        score = weight[g["type"]] + 2 * n + (2 if g["confidence"] == "high" else 0)
        g["priority"] = "high" if score >= 8 else "medium" if score >= 5 else "low"
        g["priority_reason"] = f"{n} competitor(s), {g['confidence']} confidence evidence, {g['type'].replace('_', ' ')}"
        g["score"] = score
        out.append(g)
    out.sort(key=lambda g: (-g["score"], g["title"]))
    return out[:60]


# ============================================================================ freshness and the report
def freshness(db: Session, site: Site, cmp: dict, ana: dict) -> dict:
    jobs = db.scalars(select(Job).where(Job.site_id == site.id, Job.kind.in_(("competitor_discovery", "keyword_research"))).order_by(Job.id.desc()).limit(20)).all()
    last = jobs[0] if jobs else None
    ok = next((j for j in jobs if j.status == "completed" and ((j.result or {}).get("competitor_discovery") or {}).get("status") == "ran"), None)
    obs_dates = [r["observed_at"] for r in cmp["rows"] if r["observed_at"]]
    newest = max(obs_dates) if obs_dates else None
    failed = []
    if last is not None and last is not ok:
        cd = (last.result or {}).get("competitor_discovery") or {}
        failed.append({"check": "competitor discovery", "status": cd.get("status") or last.status, "error": cd.get("error") or (last.result or {}).get("error"),
                       "at": last.created_at.isoformat()})
    not_crawled = [c["name"] for c in ana["competitors"] if c["status"] == "not_crawled"]
    if not_crawled:
        failed.append({"check": "competitor crawls", "status": "missing", "error": f"Not crawled: {', '.join(not_crawled[:6])}", "at": None})
    stale = bool(newest) and newest < (utcnow() - timedelta(days=STALE_DAYS)).isoformat()
    return {"last_attempt": last.created_at.isoformat() if last else None, "last_attempt_status": last.status if last else None,
            "last_success": ok.created_at.isoformat() if ok else None, "newest_observation": newest, "stale": stale, "stale_after_days": STALE_DAYS,
            "failed_checks": failed, "partial": bool(failed) or any(c.get("partial") for c in ana["competitors"])}


def report(db: Session, site: Site, include_content: bool = True) -> dict:
    from . import gap_report, market

    row = site_profile.current(db, site.id)
    profile = row.profile if row else None
    services = verified_services(profile)
    services_source = "business_profile" if services else "none"
    if not services:  # no Business Profile needed: the services detected on the whole website (as reviewed for discovery)
        eff = service_review.effective(db, site)
        services = [{"name": s["name"], "category": s["name"], "page_url": s.get("source_url"), "origin": "website", "needs_recheck": False}
                    for s in eff["services"] if s["name"] in eff["usable"]]
        services_source = "website" if services else "none"
    every = db.scalars(select(Competitor).where(Competitor.site_id == site.id).order_by(Competitor.id)).all()
    comps = [c for c in every if comp_service.is_active(c)]
    mk = market.resolve(db, site, profile=profile)
    label = mk.get("label")
    cmp = serp_comparison(db, site, comps, services)
    ana = analysis(db, site, comps)
    content = gap_report.report(db, site) if include_content else None
    gap_list = gaps(db, site, comps, cmp, services, content if (content or {}).get("available") else None)
    expansion_list, meta = expansion(gap_list, services)
    places = tuple(p.lower() for p in (mk.get("places") or []) + ([mk["region"]] if mk.get("region") else []))
    own_offs, _own_pages, own_words = own_offerings(db, site, services, places)
    obs = observations(db, site)
    companies = [company_intel(db, site, c, own_offs, own_words, obs, places) for c in comps]
    from .settings_store import get_setting
    serp_provider = (get_setting(db, "serp") or {}).get("provider", "none")
    profiles = []
    for c in every:
        rf = comp_service.review_fields(c)
        profiles.append({"id": c.id, "name": c.name, "domain": c.domain, "url": c.url, "location": c.location, "source": c.source or "manual",
                         "status": rf["status"], "active": rf["active"], "classification": rf["classification"], "by_service": rf["by_service"],
                         "history": rf["history"], "why": (c.details or {}).get("why"), "verified_at": c.verified_at.isoformat() if c.verified_at else None,
                         "created_at": c.created_at.isoformat() if c.created_at else None})
    return {
        "site": {"id": site.id, "name": site.name, "url": site.url}, "market": label,
        "services": services, "services_source": services_source, "detected_not_verified": detected_only(profile),
        "companies": companies, "opportunities": opportunities(companies),
        "competitors": profiles, "analysis": ana, "comparison": cmp, "gaps": gap_list, "expansion": expansion_list,
        "recommendations_note": AI_NOTE,
        "meta": meta, "content_gaps": {"available": bool((content or {}).get("available")), "reason": (content or {}).get("reason")},
        "sources": {"search": {"provider": serp_provider, "available": serp_provider != "none"},
                    "search_console": {"available": cmp["search_console_available"]},
                    "crawls": {"you": ana["you"]["status"] == "measured", "competitors_crawled": sum(c["status"] == "measured" for c in ana["competitors"])},
                    "backlinks": {"available": False, "note": BACKLINKS_UNAVAILABLE}},
        "freshness": freshness(db, site, cmp, ana), "data_kinds": DATA_KINDS,
    }
