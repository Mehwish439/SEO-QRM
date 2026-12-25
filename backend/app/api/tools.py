"""Keyword research, SERP analysis, content optimiser, schema tools and page speed."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..ai_providers import runs as ai_runs
from ..audit.schema_validator import SPECS, TEMPLATES, all_types, generate_template, validate_jsonld
from ..content.optimizer import analyse_content
from ..crawler.fetcher import Fetcher
from ..crawler.parser import parse_html
from ..crawler.sitemaps import discover_sitemaps
from ..crawler.urls import registrable_domain
from ..db import get_db
from ..integrations import pagespeed as psi
from ..keywords import research
from ..models import GscRow, Keyword, Link, OptChange, Page, PageSpeedResult, SerpReport, User
from ..reports.exports import to_csv, to_xlsx
from ..security.auth import current_user, get_site_for
from ..serp import analyzer as serp
from ..serp import discovery as serp_discovery
from ..serp import improve as serp_improve
from ..services import agent as agent_service
from ..services import page_report, seo_crosscheck
from ..services.settings_store import get_setting
from .deps import checked_url, download, latest_crawl, read_upload

router = APIRouter(tags=["tools"])


# ----------------------------------------------------------------------------- keywords
class SuggestIn(BaseModel):
    seed: str = Field(min_length=1, max_length=120)
    lang: str = Field("en", pattern=r"^[a-z]{2}$")
    country: str = Field("us", pattern=r"^[a-zA-Z]{2}$")
    sources: list[Literal["google", "bing", "duckduckgo"]] = ["google", "bing", "duckduckgo"]
    depth: Literal["basic", "deep"] = "basic"


class ClusterIn(BaseModel):
    keywords: list[str] = Field(min_length=1, max_length=3000)
    seed: str | None = Field(None, max_length=120)
    threshold: float = Field(0.5, ge=0.1, le=1.0)


class KeywordsIn(BaseModel):
    keywords: list[str] = Field(min_length=1, max_length=2000)
    source: str = Field("manual", max_length=40)


@router.post("/keywords/suggest")
async def keyword_suggest(body: SuggestIn, user: User = Depends(current_user)) -> dict:
    result = await research.suggest(body.seed, body.lang, body.country.lower(), list(body.sources), body.depth)
    result["clusters"] = research.cluster_keywords([k["keyword"] for k in result["keywords"]], seed=body.seed)[:60]
    result["data_notes"] = [
        "Suggestions are real completions returned by the listed public endpoints at request time.",
        "Search volume, CPC and competition are NOT available from these sources and are never estimated here. "
        "Import a Google Ads Keyword Planner CSV or use Search Console impressions for measured demand.",
        "Intent labels are rule-based estimates.",
    ]
    return result


@router.post("/keywords/cluster")
def keyword_cluster(body: ClusterIn, user: User = Depends(current_user)) -> dict:
    return {"clusters": research.cluster_keywords(body.keywords, body.threshold, body.seed), "method": "Lexical (shared stemmed terms, Jaccard similarity)"}


@router.post("/keywords/intent")
def keyword_intent(body: KeywordsIn, user: User = Depends(current_user)) -> dict:
    return {"items": [{"keyword": k, **research.classify_intent(k)} for k in body.keywords[:2000]]}


def _gsc_metrics(db: Session, site_id: int) -> dict[str, dict]:
    rows = db.execute(select(GscRow.query, func.sum(GscRow.clicks), func.sum(GscRow.impressions),
                             func.sum(GscRow.position * GscRow.impressions) / func.nullif(func.sum(GscRow.impressions), 0))
                      .where(GscRow.site_id == site_id, GscRow.dataset == "query_page", GscRow.query.isnot(None)).group_by(GscRow.query)).all()
    return {q.lower(): {"clicks": round(c or 0), "impressions": round(i or 0), "position": round(p, 1) if p else None} for q, c, i, p in rows}


@router.get("/sites/{site_id}/keywords")
def list_keywords(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    gsc = _gsc_metrics(db, site.id)
    items = []
    for k in db.scalars(select(Keyword).where(Keyword.site_id == site.id).order_by(Keyword.keyword)):
        measured = gsc.get(k.keyword.lower())
        imported = (k.metrics or {}).get("imported") or {}
        items.append({"id": k.id, "keyword": k.keyword, "source": k.source, "intent": k.intent, "cluster": k.cluster,
                      "gsc": measured, "imported": imported,
                      "search_volume": imported.get("search_volume"),
                      "volume_status": "imported" if imported.get("search_volume") is not None else "unavailable",
                      "created_at": k.created_at.isoformat()})
    return {"items": items, "has_gsc_data": bool(gsc),
            "legend": {"gsc": "Measured by Google Search Console for your site", "imported": "Values from a file you imported",
                       "unavailable": "No legitimate free source; left empty rather than guessed"}}


@router.post("/sites/{site_id}/keywords", status_code=201)
def save_keywords(site_id: int, body: KeywordsIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    existing = {k.lower() for k in db.scalars(select(Keyword.keyword).where(Keyword.site_id == site.id))}
    added = 0
    for kw in dict.fromkeys(" ".join(k.lower().split())[:500] for k in body.keywords):
        if kw and kw not in existing:
            db.add(Keyword(site_id=site.id, keyword=kw, source=body.source, intent=research.classify_intent(kw)["intent"]))
            existing.add(kw)
            added += 1
    db.flush()
    all_kw = list(db.scalars(select(Keyword).where(Keyword.site_id == site.id)))
    label_of = {k: c["label"] for c in research.cluster_keywords([k.keyword for k in all_kw]) for k in c["keywords"]}
    for k in all_kw:
        k.cluster = label_of.get(k.keyword)
    db.commit()
    return {"added": added, "total": len(all_kw)}


@router.post("/sites/{site_id}/keywords/import")
async def import_keywords(site_id: int, file: UploadFile, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Import a keyword list with metrics, e.g. a Google Ads Keyword Planner export (Keyword, Avg. monthly searches, Competition, bids)."""
    import csv
    import io

    site = get_site_for(db, user, site_id)
    raw = await read_upload(file)
    text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig", "replace")
    lines = text.splitlines()
    start = next((i for i, ln in enumerate(lines[:10]) if "keyword" in ln.lower()), 0)
    try:
        dialect = csv.Sniffer().sniff("\n".join(lines[start : start + 5]), delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO("\n".join(lines[start:])), dialect=dialect)
    alias = {"keyword": ("keyword", "keywords", "search term", "query"), "search_volume": ("avg. monthly searches", "search volume", "volume", "avg monthly searches"),
             "competition": ("competition", "competition (indexed value)"), "cpc_low": ("top of page bid (low range)",), "cpc_high": ("top of page bid (high range)", "cpc")}
    existing = {k.keyword: k for k in db.scalars(select(Keyword).where(Keyword.site_id == site.id))}
    added = updated = 0
    for row in reader:
        norm = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        rec: dict[str, Any] = {}
        for field, names in alias.items():
            for n in names:
                if norm.get(n):
                    rec[field] = norm[n]
                    break
        kw = " ".join(rec.pop("keyword", "").lower().split())[:500]
        if not kw:
            continue
        for f in ("search_volume", "cpc_low", "cpc_high"):
            if f in rec:
                try:
                    rec[f] = float(rec[f].replace(",", "").replace("$", "").replace("€", ""))
                except ValueError:
                    rec.pop(f)
        rec["file"] = (file.filename or "")[:120]
        if kw in existing:
            existing[kw].metrics = {**(existing[kw].metrics or {}), "imported": rec}
            updated += 1
        elif added < 20_000:
            k = Keyword(site_id=site.id, keyword=kw, source="import", intent=research.classify_intent(kw)["intent"], metrics={"imported": rec})
            db.add(k)
            existing[kw] = k
            added += 1
    db.commit()
    return {"added": added, "updated": updated}


@router.delete("/sites/{site_id}/keywords", status_code=204)
def delete_keywords(site_id: int, ids: list[int], user: User = Depends(current_user), db: Session = Depends(get_db)) -> None:
    site = get_site_for(db, user, site_id)
    db.execute(delete(Keyword).where(Keyword.site_id == site.id, Keyword.id.in_(ids[:5000])))
    db.commit()


@router.get("/sites/{site_id}/keywords/mapping")
def keyword_mapping(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Keyword-to-page mapping and cannibalisation risks, based on the latest crawl (on-page relevance estimate)."""
    site = get_site_for(db, user, site_id)
    crawl = latest_crawl(db, site.id)
    keywords = list(db.scalars(select(Keyword.keyword).where(Keyword.site_id == site.id).order_by(Keyword.keyword).limit(500)))
    if not crawl:
        return {"items": [], "crawl_id": None, "message": "Run a crawl first so keywords can be mapped to pages."}
    pages = [{"url": u, "title": t, "h1": h, "meta_description": d, "text": (x or "")[:6000]} for u, t, h, d, x in db.execute(
        select(Page.url, Page.title, Page.h1, Page.meta_description, Page.text).where(Page.crawl_id == crawl.id, Page.indexable.is_(True)).order_by(Page.pagerank.desc()).limit(1500))]
    items = research.map_keywords(keywords, pages)
    return {"items": items, "crawl_id": crawl.id, "pages_considered": len(pages),
            "summary": {s: sum(1 for i in items if i["status"] == s) for s in ("mapped", "cannibalisation risk", "no matching page")}}


@router.get("/sites/{site_id}/keywords/export")
def export_keywords(site_id: int, format: str = "csv", user: User = Depends(current_user), db: Session = Depends(get_db)):
    site = get_site_for(db, user, site_id)
    rows = [{"keyword": i["keyword"], "cluster": i["cluster"], "intent (estimate)": i["intent"], "source": i["source"],
             "gsc_clicks (measured)": (i["gsc"] or {}).get("clicks"), "gsc_impressions (measured)": (i["gsc"] or {}).get("impressions"),
             "gsc_avg_position (measured)": (i["gsc"] or {}).get("position"), "search_volume (imported)": i["search_volume"],
             "competition (imported)": i["imported"].get("competition")} for i in list_keywords(site_id, user, db)["items"]]
    if format == "xlsx":
        mapping = [{"keyword": m["keyword"], "status": m["status"], "best_page": (m["best_page"] or {}).get("url"),
                    "competing_pages": ", ".join(c["url"] for c in m["competing_pages"])} for m in keyword_mapping(site_id, user, db)["items"]]
        return download(to_xlsx({"Keywords": rows, "Page mapping": mapping}), f"keywords-{site.domain}.xlsx",
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return download(to_csv(rows), f"keywords-{site.domain}.csv", "text/csv")


# ----------------------------------------------------------------------------- SERP
class SerpIn(BaseModel):
    keyword: str = Field(min_length=1, max_length=200)
    country: str = Field("us", pattern=r"^[a-zA-Z]{2}$")
    lang: str = Field("en", pattern=r"^[a-z]{2}$")
    urls: list[str] = Field(default_factory=list, max_length=20)  # manual mode: paste the ranking URLs
    site_id: int | None = None  # the user's website: its pages are never counted as competitors
    target_url: str | None = Field(None, max_length=2048)  # the page to compare (from the page list or typed in)
    my_url: str | None = Field(None, max_length=2048)  # older name of target_url, still accepted
    fetch_pages: bool = True
    save: bool = True


def _site_domain(site) -> str:
    return registrable_domain(urlsplit(site.url).hostname or site.domain or "")


def _serp_market(db: Session, site, country: str) -> dict | None:
    """The selected project's target SEO market for result relevance, only when the search is for that market's country
    (a deliberate search in another country is not filtered by this project's cities)."""
    from ..services import market as market_service
    from ..services import site_profile

    prof = site_profile.current(db, site.id)
    m = market_service.resolve(db, site, profile=prof.profile if prof is not None else None)
    if m["country"] != country:
        return None
    return {"places": m["places"], "region": m.get("region"), "region_name": m.get("region_name"), "country": m["country"],
            "country_name": m["country_name"], "lang": m["lang"], "label": m["label"], "source": m["country_source"],
            "key": market_service.cache_key(m)}


def _crawl_record(db: Session, crawl, page: Page) -> dict:
    """The target page as stored by the latest crawl, in the same shape as a live fetch (used only when the live fetch fails)."""
    data = page.data or {}
    jsonld = data.get("jsonld") or []
    text = (db.scalar(select(Page.text).where(Page.id == page.id)) or "")[:30000]
    heads = [{"level": h.get("level"), "text": (h.get("text") or "").strip()} for h in data.get("headings") or [] if (h.get("text") or "").strip()]
    found = validate_jsonld(jsonld) if jsonld else {"findings": []}
    return {"status": 200, "title": page.title, "meta_description": page.meta_description, "word_count": page.word_count, "headings": heads[:80],
            "text": text, "schema_types": list(dict.fromkeys(all_types(jsonld) + list(data.get("microdata_types") or []))),
            "schema_top_level": serp._top_types(jsonld), "schema_findings": found["findings"][:20], "schema_org_names": serp._org_names(jsonld),
            "cta_count": None, "trust_signals": [k for k, rx in serp.insight.TRUST_PATTERNS.items() if rx.search(text)],
            "has_breadcrumb": "BreadcrumbList" in all_types(jsonld),
            "visible_faq": any(serp.insight.FAQ_HEAD.search(h["text"]) for h in heads),
            "address_found": bool(serp.insight.ADDRESS.search(text)), "canonical": page.canonical, "final_url": page.url, "redirected": False,
            "internal_link_urls": [serp.dedupe_key(u) for u in db.scalars(select(Link.target_url).where(Link.crawl_id == crawl.id, Link.source_page_id == page.id,
                                                                                                     Link.is_internal.is_(True)).limit(400))],
            "jsonld_blocks": []}


def _site_pages(db: Session, site) -> list[dict]:
    """The website's own indexable pages from the latest crawl: the only URLs internal-link suggestions may use."""
    crawl = latest_crawl(db, site.id) if site else None
    if crawl is None:
        return []
    rows = db.execute(select(Page.url, Page.title, Page.h1).where(Page.crawl_id == crawl.id, Page.is_html.is_(True), Page.status_code == 200,
                                                                  Page.indexable.is_(True)).order_by(Page.pagerank.desc()).limit(400)).all()
    return [{"url": u, "title": t, "h1": h} for u, t, h in rows]


@router.get("/serp/providers")
def serp_providers(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return {"configured": get_setting(db, "serp").get("provider", "none"), "providers": serp.PROVIDERS}


@router.get("/serp/health")
async def serp_health(test: bool = False, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Which search provider is configured, where its URL comes from, its recent request statistics and, with test=true, a live check
    (SearXNG: /healthz, then one real JSON search). Never returns API keys."""
    from ..config import get_settings
    from ..services import readiness

    cfg = get_setting(db, "serp")
    provider = cfg.get("provider", "none")
    out: dict = {"provider": provider, "label": serp.PROVIDERS.get(provider), "configured": provider != "none",
                 "stats": serp.health(provider) if provider != "none" else None, "status": "untested" if provider != "none" else "not_configured"}
    cool = serp.cooling_down(provider) if provider != "none" else None
    out["paused"] = {"seconds": round(cool[0]), "reason": cool[1]} if cool else None
    if provider == "searxng":
        out.update(url=cfg.get("searxng_url"), url_source=cfg.get("searxng_url_source"), timeout_seconds=get_settings().searxng_timeout)
        if test:
            out.update(await readiness.searxng_health(cfg.get("searxng_url") or ""))
    elif test and provider != "none":
        out["detail"] = "Live checks are only run for SearXNG; paid API providers are not called just to test them."
    return out


@router.get("/serp/engines")
async def serp_engines(test: bool = False, engines: str | None = Query(None, max_length=400),
                       user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """SearXNG engine health. Without test: what this server process has seen per engine (working / blocked / failing).
    With test=true: each enabled general web engine (or the comma-separated ``engines``) is asked alone with a neutral query,
    and the real outcome per engine is returned (results, or CAPTCHA / rate limit / access denied / suspended / timeout ...)."""
    cfg = get_setting(db, "serp")
    provider = cfg.get("provider", "none")
    if provider != "searxng":
        return {"provider": provider, "available": False,
                "detail": "Engine checks apply to SearXNG only." if provider != "none" else "No search provider is configured (Settings > Search)."}
    out: dict = {"provider": provider, "available": True, "url": cfg.get("searxng_url")}
    if test:
        try:
            out["check"] = await serp.probe_engines(cfg, engines=[e.strip() for e in (engines or "").split(",") if e.strip()] or None)
        except serp.SerpError as exc:
            out["check"] = {"usable": False, "error": str(exc), "error_kind": exc.kind, "engines": []}
    seen = serp.health("searxng")  # read after the check, so it includes the outcomes just measured
    out["seen"] = {"engines": seen["engines"], "working": seen["working_engines"], "blocked": seen["blocked_engines"], "scope": seen["scope"]}
    return out


@router.get("/serp/pages")
async def serp_pages(site_id: int, q: str = Query("", max_length=200), limit: int = Query(50, ge=1, le=200),
                     user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Pages of the website to choose a SERP target from: the latest crawl, or the XML sitemap when no crawl exists."""
    site = get_site_for(db, user, site_id)
    crawl = latest_crawl(db, site.id)
    needle = q.strip().lower()
    if crawl is not None:
        query = select(Page.url, Page.title, Page.indexable).where(Page.crawl_id == crawl.id, Page.is_html.is_(True), Page.status_code == 200)
        if needle:
            like = f"%{needle}%"
            query = query.where(func.lower(Page.url).like(like) | func.lower(func.coalesce(Page.title, "")).like(like))
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        rows = db.execute(query.order_by(Page.pagerank.desc(), Page.url).limit(limit)).all()
        return {"source": "crawl", "crawl_id": crawl.id, "crawled_at": crawl.finished_at.isoformat() if crawl.finished_at else None, "total": total,
                "pages": [{"url": u, "title": t, "indexable": i} for u, t, i in rows]}
    try:
        async with Fetcher(timeout_s=15, retries=1) as f:
            rep = await discover_sitemaps(f, site.url, [], max_urls=2000)
    except Exception as exc:  # noqa: BLE001 - the page list is optional; manual entry still works
        return {"source": "none", "total": 0, "pages": [], "message": f"No crawl yet and the sitemap could not be read ({type(exc).__name__}). Enter the URL manually."}
    urls = [u for u in rep.urls if not needle or needle in u.lower()]
    return {"source": "sitemap", "total": len(urls), "pages": [{"url": u, "title": None, "indexable": None} for u in urls[:limit]],
            "message": "No crawl yet: pages come from the XML sitemap, so titles are not available. Run a crawl for titles."}


@router.post("/serp/analyze")
async def serp_analyze(body: SerpIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, body.site_id) if body.site_id else None
    site_domain = _site_domain(site) if site else None
    target = body.target_url or body.my_url
    my_url = checked_url(target) if target else None
    if my_url and site_domain and registrable_domain(urlsplit(my_url).hostname or "") != site_domain:
        raise HTTPException(422, f"The target page must be on the selected website ({site_domain}). {my_url} is not.")
    raw_features: dict = {}
    collected_at = None
    market = _serp_market(db, site, body.country.lower()) if site else None
    if body.urls:
        results = [{"position": i + 1, "url": checked_url(u), "title": "", "snippet": "", "source": "manual"} for i, u in enumerate(body.urls)]
        results, dup = serp.clean_results(results, 20)
        provider = "manual"
        source = {"provider": "manual", "note": "URLs supplied manually; positions follow the order you entered.", "notes": [], "duplicates_removed": dup}
        features: list[str] = []
    else:
        try:
            key = (market or {}).get("key")
            found = await serp.search(get_setting(db, "serp"), body.keyword, body.country.lower(), body.lang, **({"market_key": key} if key else {}))
        except serp.SerpError as exc:
            raise HTTPException(400, str(exc)) from exc
        results, features, raw_features, collected_at = found["results"], found["features"], found["raw_features"], found["collected_at"]
        provider = found["provider"]
        source = {"provider": provider, "note": found["note"], "notes": found["notes"], "duplicates_removed": found["duplicates_removed"], "query": found["query"]}
    pages: dict = {}
    if body.fetch_pages and (results or my_url):
        targets = [r["url"] for r in results[:10]] + ([my_url] if my_url else [])
        pages = await serp.fetch_pages(list(dict.fromkeys(targets)), limit=11)
    mine, status = None, None
    if my_url:
        live = pages.get(my_url) or {}
        if live.get("status") == 200:
            mine = live
            status = {"source": "live", "message": "Fetched and analysed live."}
        else:
            why = (live.get("fetch") or {}).get("message") or ("Page fetching was turned off." if not body.fetch_pages else "The page could not be fetched.")
            crawl = latest_crawl(db, site.id) if site else None
            page = page_report.find_page(db, crawl, my_url) if crawl else None
            if page is not None and page.status_code == 200:
                mine = _crawl_record(db, crawl, page)
                status = {"source": "crawl", "crawled_at": crawl.finished_at.isoformat() if crawl.finished_at else None,
                          "message": f"Live fetch failed ({why}) The copy from the latest crawl was analysed instead."}
            else:
                status = {"source": "none", "message": f"Could not analyse the target page: {why} It was not replaced by another page."}
    out = serp.analyse(body.keyword, results, pages, features, my_url, site_domain=site_domain, mine=mine, target_status=status,
                       provider=provider, raw_features=raw_features, search_ok=True, collected_at=collected_at,
                       site_pages=_site_pages(db, site) if site and my_url else None, market=market)
    out["source"] = source
    if not body.urls:
        source.update(rejected_results=found.get("rejected_results") or [], engines_failed=found.get("engines_failed") or [],
                      partial=bool(found.get("partial")))
    out["target_market"] = {k: market[k] for k in ("label", "places", "country", "source")} if market else None
    out["query"] = {"keyword": body.keyword, "country": body.country.lower(), "lang": body.lang, "site_id": site.id if site else None, "target_url": my_url}
    out["feature_note"] = "SERP features are only those the provider reports; 'not supported' means unknown, not absent."
    if body.save:
        rep = SerpReport(owner_id=user.id, site_id=site.id if site else None, keyword=body.keyword, country=body.country.lower(), lang=body.lang,
                         target_url=my_url, provider=provider, collected_at=datetime.fromisoformat(collected_at).replace(tzinfo=None) if collected_at else None,
                         result=out)
        db.add(rep)
        db.commit()
        out["report_id"] = rep.id
    return out


# ----------------------------------------------------------------------------- automatic SERP intelligence (no keywords typed)
class DiscoverIn(BaseModel):
    country: str | None = Field(None, min_length=2, max_length=2)
    lang: str | None = Field(None, min_length=2, max_length=5)
    limit: int = Field(serp_discovery.DEFAULT_LIMIT, ge=1, le=serp_discovery.MAX_LIMIT)


@router.post("/sites/{site_id}/serp/discover", status_code=202)
async def start_serp_discovery(site_id: int, body: DiscoverIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Start automatic discovery: queries from the project's verified information, results from the configured free provider."""
    from ..jobs import jobs
    from ..models import Job

    site = get_site_for(db, user, site_id)
    running = db.scalar(select(Job).where(Job.site_id == site.id, Job.kind == serp_discovery.KIND, Job.status.in_(("queued", "running"))))
    if running is not None and jobs.is_active(running.id):
        return {"job_id": running.id, "already_running": True}
    sid, uid = site.id, user.id
    country, lang = (body.country or "").lower() or None, (body.lang or "").lower() or None
    job_id = jobs.start(serp_discovery.KIND, lambda ctx: serp_discovery.run(ctx, sid, uid, country, lang, body.limit), owner_id=uid, site_id=sid)
    return {"job_id": job_id, "already_running": False}


@router.get("/sites/{site_id}/serp/discover")
def serp_discovery_runs(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """The latest attempt, the latest run with results (kept when a later refresh fails) and the run history of this project."""
    from ..models import Job

    site = get_site_for(db, user, site_id)
    rows = list(db.scalars(select(Job).where(Job.site_id == site.id, Job.owner_id == user.id, Job.kind == serp_discovery.KIND)
                           .order_by(Job.id.desc()).limit(20)))

    def brief(j: Job) -> dict:
        r = j.result or {}
        return {"job_id": j.id, "status": j.status, "result_status": r.get("status"), "message": r.get("message") or j.error, "created_at": j.created_at.isoformat(),
                "finished_at": r.get("finished_at"), "provider": r.get("provider"), "market": r.get("market"), "opportunities": len(r.get("opportunities") or []),
                "with_results": sum(1 for o in r.get("opportunities") or [] if (o.get("serp") or {}).get("results"))}
    latest = rows[0] if rows else None
    good = next((j for j in rows if j.status == "completed" and any((o.get("serp") or {}).get("results") and not (o.get("serp") or {}).get("from_previous_run")
                                                                      for o in (j.result or {}).get("opportunities") or [])), None)
    shown = latest if latest is not None and latest.status == "completed" and (latest.result or {}).get("status") in ("completed", "partial", "no_search_provider",
                                                                                                                    "no_queries") else good or latest
    return {"latest": brief(latest) if latest else None, "shown": ({**brief(shown), "result": shown.result} if shown is not None and shown.result else None),
            "kept_previous": shown is not None and latest is not None and shown.id != latest.id, "history": [brief(j) for j in rows]}


class DiscoverAddIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=40)
    target: Literal["growth_plan", "keywords"]


@router.post("/sites/{site_id}/serp/discover/{job_id}/add")
def serp_discovery_add(site_id: int, job_id: int, body: DiscoverAddIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Add reviewed opportunities to the project's keyword list or to the Growth Plan (as suggestions). Nothing is changed on the website."""
    from ..models import Job

    site = get_site_for(db, user, site_id)
    job = db.get(Job, job_id)
    if job is None or job.owner_id != user.id or job.site_id != site.id or job.kind != serp_discovery.KIND or not job.result:
        raise HTTPException(404, "Discovery run not found")
    opps = {o["id"]: o for o in job.result.get("opportunities") or []}
    unknown = [i for i in body.ids if i not in opps]
    if unknown:
        raise HTTPException(404, f"Unknown opportunity: {', '.join(unknown[:5])}")
    chosen = [opps[i] for i in body.ids]
    if body.target == "keywords":
        out = save_keywords(site.id, KeywordsIn(keywords=[o["query"] for o in chosen], source="serp_discovery"), user, db)
        return {**out, "message": f"{out['added']} search(es) added to the keyword list ({len(chosen) - out['added']} already there)."}
    weight = {"High": 80, "Medium": 50, "Low": 25}
    findings = []
    for o in chosen:
        act = o["action"]
        url = act.get("page") or (o.get("matching_page") or {}).get("url") or f"New content: {o['query']}"
        ev = list(o["value"]) + [f"{o['serp']['results']} results from {o['serp']['provider']} on {(o['serp']['collected_at'] or '')[:10]}"
                                 + (" (previous run)" if o["serp"].get("from_previous_run") else "")] if o["serp"]["results"] else list(o["value"])
        if o["content_gaps"]:
            ev.append("Topics ranking pages cover: " + ", ".join(o["content_gaps"]))
        findings.append({"rule_id": f"serpd:{serp_discovery.signature_key(o['query'])}"[:60], "url": url[:2048], "title": f"{act['label']}: {o['query']}"[:200],
                         "category": "content", "severity": o["priority"].lower(), "priority": weight[o["priority"]], "impact": o["priority"].lower(),
                         "difficulty": "moderate", "problem": f"Search opportunity: “{o['query']}” ({o['kind_label'].lower()}, {o['intent']} intent)",
                         "why": o["why_relevant"], "fix": act["detail"], "steps": [act["detail"], f"How to verify: check Search Console for “{o['query']}” after the change."],
                         "current_situation": " | ".join(ev)[:2000],
                         "supporting_data": [{"label": "Evidence", "value": e, "source": "SERP discovery", "kind": "measured"} for e in ev[:8]],
                         "related_keywords": [o["query"]], "related_pages": [url] if url.startswith("http") else [], "confidence": o["confidence"].lower(),
                         "evidence_source": f"Automatic SERP discovery ({o['serp']['provider'] or 'no provider'}; not verified Google rankings)"})
    counts = agent_service.upsert_findings(db, site.id, "serp", findings)
    db.commit()
    return {"created": counts.get("created", 0), "updated": counts.get("updated", 0),
            "message": "Added to the Action Center and the Growth Plan as suggestions. Nothing was changed on your website."}


def _report_for(db: Session, user: User, report_id: int) -> SerpReport:
    rep = db.get(SerpReport, report_id)
    if rep is None or rep.owner_id != user.id:
        raise HTTPException(404, "SERP report not found")
    return rep


@router.get("/serp/reports")
def serp_reports(site_id: int | None = None, keyword: str | None = Query(None, max_length=200), limit: int = Query(50, ge=1, le=200),
                 user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    q = select(SerpReport).where(SerpReport.owner_id == user.id)
    if site_id is not None:
        q = q.where(SerpReport.site_id == site_id)
    if keyword:
        q = q.where(func.lower(SerpReport.keyword) == keyword.strip().lower())
    out = []
    for r in db.scalars(q.order_by(SerpReport.id.desc()).limit(limit * 4)):
        res = r.result or {}
        if res.get("kind") == "observation":  # competitor-discovery observations have their own history view
            continue
        if len(out) >= limit:
            break
        out.append({"id": r.id, "site_id": r.site_id, "keyword": r.keyword, "country": r.country, "lang": r.lang, "target_url": r.target_url,
                    "provider": r.provider, "collected_at": r.collected_at.isoformat() if r.collected_at else None, "created_at": r.created_at.isoformat(),
                    "intent": (res.get("intent") or {}).get("label"), "difficulty": (res.get("difficulty") or {}).get("score"),
                    "recommendations": len(res.get("recommendations") or [])})
    return out


@router.get("/serp/reports/{report_id}")
def serp_report(report_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    rep = _report_for(db, user, report_id)
    return {**(rep.result or {}), "report_id": rep.id, "created_at": rep.created_at.isoformat()}


@router.delete("/serp/reports/{report_id}", status_code=204)
def delete_serp_report(report_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> None:
    db.delete(_report_for(db, user, report_id))
    db.commit()


class SerpActionsIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=40)


@router.post("/serp/reports/{report_id}/actions")
def serp_actions(report_id: int, body: SerpActionsIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Turn chosen SERP suggestions into Action Center items (shown in the Growth Plan). Nothing is applied to the website."""
    rep = _report_for(db, user, report_id)
    if rep.site_id is None or not rep.target_url:
        raise HTTPException(400, "Only analyses run for one of your websites with a target page can create actions.")
    get_site_for(db, user, rep.site_id)
    recs = {r["id"]: r for r in (rep.result or {}).get("recommendations") or []}
    unknown = [i for i in body.ids if i not in recs]
    if unknown:
        raise HTTPException(404, f"Unknown recommendation(s): {', '.join(unknown[:5])}")
    weight = {"critical": 95, "high": 80, "medium": 50, "low": 25}
    findings = []
    for rid in body.ids:
        r = recs[rid]
        findings.append({"rule_id": f"serp:{rid}"[:60], "url": r["page"], "title": r["title"], "category": "content", "severity": r["priority"],
                         "priority": weight[r["priority"]], "impact": r["priority"], "difficulty": "moderate", "problem": r["title"], "why": r["why"],
                         "fix": r["change"], "steps": [r["change"], "How to verify: " + r["verify"]], "current_situation": " | ".join(r["evidence"])[:2000],
                         "supporting_data": [{"label": "Evidence", "value": e, "source": r["source"], "kind": "measured"} for e in r["evidence"][:8]],
                         "related_keywords": [rep.keyword], "related_pages": [r["page"]], "confidence": "medium",
                         "evidence_source": f"{r['source']} ({rep.provider}; not verified Google rankings)"})
    counts = agent_service.upsert_findings(db, rep.site_id, "serp", findings)
    db.commit()
    return {"created": counts.get("created", 0), "updated": counts.get("updated", 0),
            "message": "Added to the Action Center and the Growth Plan as suggestions. Nothing was changed on your website."}


def _save_result(db: Session, rep: SerpReport, result: dict) -> None:
    rep.result = dict(result)  # a new object, so the JSON column is written
    db.commit()


class RecStateIn(BaseModel):
    reviewed: bool | None = None
    edited_content: str | None = Field(None, max_length=20000)


@router.patch("/serp/reports/{report_id}/recommendations/{rec_id}")
def serp_rec_state(report_id: int, rec_id: str, body: RecStateIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Mark a suggestion as reviewed and/or save the user's edited version of its content (stored with the analysis)."""
    rep = _report_for(db, user, report_id)
    res = dict(rep.result or {})
    if rec_id not in {r["id"] for r in res.get("recommendations") or []}:
        raise HTTPException(404, "Unknown recommendation")
    states = dict(res.get("rec_state") or {})
    st = dict(states.get(rec_id) or {})
    now = datetime.utcnow().isoformat(timespec="seconds")
    if body.reviewed is not None:
        st.update(reviewed=body.reviewed, reviewed_at=now if body.reviewed else None)
    if body.edited_content is not None:
        st.update(edited_content=body.edited_content.strip() or None, edited_at=now)
    states[rec_id] = st
    res["rec_state"] = states
    _save_result(db, rep, res)
    return {"id": rec_id, **st}


class SerpAiIn(BaseModel):
    provider: str | None = Field(None, max_length=30)
    model: str | None = Field(None, max_length=120)


@router.post("/serp/reports/{report_id}/ai-improve")
async def serp_ai_improve(report_id: int, body: SerpAiIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """AI-written content for the selected page's recommendations plus a page improvement plan, checked against the saved page data.
    Uses the provider routed for this task (or the one chosen); it is never silently replaced by another provider."""
    from ..ai_providers import manager as ai_manager
    from ..integrations import ai
    from ..optimization import optimizer

    rep = _report_for(db, user, report_id)
    res = dict(rep.result or {})
    if not res.get("page_snapshot"):
        raise HTTPException(400, "This analysis has no analysed target page (or was saved before page snapshots existed). Run the analysis again with a target page.")
    prompt = serp_improve.ai_prompt(res)
    try:
        cfg = ai_manager.resolve(db, user, "serp_page_improvement", body.provider, body.model)
        raw = await ai.complete(cfg, prompt, system=serp_improve.AI_SYSTEM, max_tokens=8000)
        try:
            parsed = optimizer._parse_json(raw)
        except optimizer.OptimizerError:
            raw = await ai.complete(cfg, prompt + "\n\nYour previous answer was not valid JSON. Reply with the JSON object only.", system=serp_improve.AI_SYSTEM, max_tokens=8000)
            parsed = optimizer._parse_json(raw)
    except optimizer.OptimizerError as exc:
        raise HTTPException(502, f"The AI provider did not return usable JSON ({exc}). Nothing was saved; try again or choose another model.") from exc
    except ai.AIError as exc:
        headers = {"Retry-After": str(int(getattr(exc, "retry_after", None) or 30))} if exc.status_code == 429 else None
        raise HTTPException(exc.status_code, str(exc), headers=headers) from exc
    out = serp_improve.clean_ai(parsed, res)
    if not out["recommendations"] and not any(out["brief"].get(k) for k in ("title", "h1", "intro", "sections", "faqs")):
        raise HTTPException(502, "The AI provider returned no usable content. Nothing was saved; try again or choose another model.")
    out.update(provider=cfg.get("provider"), model=cfg.get("model"), **{k: v for k, v in ai_runs.change_fields().items() if k != "ai_model"}, generated_at=datetime.utcnow().isoformat(timespec="seconds"),
               label="AI-written suggestion: check every fact before publishing. Nothing is changed on your website.")
    res["ai_improvement"] = out
    _save_result(db, rep, res)
    return out


def _ai_text(rec: dict, ai_rec: dict | None) -> str | None:
    if not ai_rec:
        return None
    el = rec.get("element")
    if el == "title":
        return ai_rec.get("title")
    if el == "meta_description":
        return ai_rec.get("meta_description")
    parts = []
    if ai_rec.get("heading"):
        parts.append(f"<{'h1' if el == 'h1' else 'h2'}>{ai_rec['heading']}</{'h1' if el == 'h1' else 'h2'}>")
    parts += [f"<p>{p}</p>" for p in ai_rec.get("paragraphs") or []]
    for s in ai_rec.get("subsections") or []:
        parts += [f"<h3>{s['heading']}</h3>", f"<p>{s['text']}</p>"] if s.get("text") else [f"<h3>{s['heading']}</h3>"]
    for f in ai_rec.get("faqs") or []:
        parts += [f"<h3>{f['question']}</h3>", f"<p>{f['answer']}</p>"]
    return "\n".join(parts) or None


class SerpChangeIn(BaseModel):
    content: str | None = Field(None, max_length=20000)
    version: Literal["edited", "ai", "rule"] | None = None


@router.post("/serp/reports/{report_id}/recommendations/{rec_id}/change", status_code=201)
def serp_rec_change(report_id: int, rec_id: str, body: SerpChangeIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Send one suggestion to the change approval workflow as a *suggested* change. Nothing is written to the website: a person approves it,
    publishes it and marks it applied, and the platform then checks the live page."""
    from ..optimization import optimizer, workflow
    from .optimization import change_out

    rep = _report_for(db, user, report_id)
    if rep.site_id is None or not rep.target_url:
        raise HTTPException(400, "Only analyses run for one of your websites with a target page can create changes.")
    site = get_site_for(db, user, rep.site_id)
    res = rep.result or {}
    rec = next((r for r in res.get("recommendations") or [] if r["id"] == rec_id), None)
    if rec is None:
        raise HTTPException(404, "Unknown recommendation")
    if not rec.get("element") or not rec.get("suggested"):
        raise HTTPException(400, "This suggestion needs a decision rather than replacement text; add it to the Growth Plan instead.")
    state = (res.get("rec_state") or {}).get(rec_id) or {}
    ai_text = _ai_text(rec, ((res.get("ai_improvement") or {}).get("recommendations") or {}).get(rec_id))
    if body.content and body.content.strip():
        proposed, source, version = body.content.strip(), "manual", "edited"
    elif body.version != "rule" and (body.version == "edited" or body.version is None) and state.get("edited_content"):
        proposed, source, version = state["edited_content"], "manual", "edited"
    elif body.version == "ai":  # AI text is sent only when chosen explicitly, never by default
        if not ai_text:
            raise HTTPException(400, "There is no AI version of this suggestion yet. Generate the AI page improvement plan first.")
        proposed, source, version = ai_text, "ai", "ai"
    else:
        proposed, source, version = rec["suggested"]["content"], "rule", "rule"
    if re.search(r"\[CONFIRM:", proposed):
        raise HTTPException(422, "The content still contains [CONFIRM: ...] markers. Replace them with real facts (Edit suggestion) before sending it for approval.")
    snap = res.get("page_snapshot") or {}
    el = rec["element"]
    original = {"title": snap.get("title"), "meta_description": snap.get("meta_description"), "h1": snap.get("h1")}.get(el) if el in ("title", "meta_description", "h1") \
        else "Current headings on the page:\n" + "\n".join(f"- {h}" for h in (snap.get("headings") or [])[:30]) if el in ("section", "faq", "intro") \
        else rec.get("current") or "Not available"
    page = optimizer.latest_page(db, site, rep.target_url)
    ai_label = (res.get("ai_improvement") or {}).get("provider")
    ch = OptChange(site_id=site.id, url=(page.url if page else rep.target_url)[:2048], element=el, original_value=original or "Not available", proposed_value=proposed,
                   rationale=f"{rec['title']}. {rec.get('why') or ''}"[:1000], target_query=rep.keyword[:300], high_impact=False, status="suggested", source=source,
                   ai_provider=f"{ai_label}:{(res.get('ai_improvement') or {}).get('model')}" if version == "ai" and ai_label else None, created_by=user.id,
                   **({"ai_model": (res.get("ai_improvement") or {}).get("model"), "prompt_version": (res.get("ai_improvement") or {}).get("prompt_version"),
                       "ai_run_uid": (res.get("ai_improvement") or {}).get("ai_run_uid")} if version == "ai" and ai_label else {}),
                   details={"serp_report_id": rep.id, "recommendation_id": rec_id, "version": version, "evidence": rec.get("evidence", [])[:8],
                            "where": rec.get("where"), "keyword": rep.keyword})
    db.add(ch)
    db.flush()
    workflow.record_version(db, ch, "original", ch.original_value, None, "Seen when the SERP analysis fetched the page")
    workflow.record_version(db, ch, "proposed", proposed, user.id, f"From SERP recommendation '{rec['title']}' ({version} version)")
    workflow.log(db, site.id, "change", ch.id, "created", user.id, None, "suggested", f"SERP analysis #{rep.id}")
    states = dict(res.get("rec_state") or {})
    states[rec_id] = {**state, "change_id": ch.id}
    _save_result(db, rep, {**res, "rec_state": states})
    return {"change": change_out(ch, []), "message": "Sent to the approval workflow as a suggested change. Nothing was changed on your website: approve it, "
            "publish it yourself, then mark it applied."}


# ----------------------------------------------------------------------------- content optimiser
class ContentIn(BaseModel):
    content: str = Field(min_length=1, max_length=400_000)
    keyword: str = Field(min_length=1, max_length=200)
    title: str | None = Field(None, max_length=500)
    meta_description: str | None = Field(None, max_length=1000)
    url: str | None = Field(None, max_length=2048)
    secondary_keywords: list[str] = Field(default_factory=list, max_length=30)
    competitor_urls: list[str] = Field(default_factory=list, max_length=10)
    use_serp: bool = False
    site_id: int | None = None
    suggest_questions: bool = False


@router.post("/content/analyze")
async def content_analyze(body: ContentIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    competitors: list[dict] = []
    notes: list[str] = []
    urls = [checked_url(u) for u in body.competitor_urls]
    if body.use_serp and not urls:
        try:
            urls = [r["url"] for r in (await serp.search(get_setting(db, "serp"), body.keyword))["results"][:8]]
        except serp.SerpError as exc:
            notes.append(f"SERP lookup skipped: {exc}")
    if urls:
        pages = await serp.fetch_pages(urls, limit=10)
        competitors = [{"url": u, **p} for u, p in pages.items() if p.get("status") == 200]
        failed = [u for u, p in pages.items() if p.get("status") != 200]
        if failed:
            notes.append(f"{len(failed)} competitor page(s) could not be fetched.")
    site_pages = None
    if body.site_id:
        site = get_site_for(db, user, body.site_id)
        crawl = latest_crawl(db, site.id)
        if crawl:
            site_pages = [{"url": u, "title": t, "h1": h} for u, t, h in db.execute(
                select(Page.url, Page.title, Page.h1).where(Page.crawl_id == crawl.id, Page.indexable.is_(True)).limit(3000))]
    questions = None
    if body.suggest_questions:
        try:
            sug = await research.suggest(body.keyword, sources=["google", "bing"], depth="basic")
            questions = [k["keyword"] for k in sug["keywords"] if k["type"] == "question"][:15]
        except Exception as exc:  # noqa: BLE001
            notes.append(f"Question suggestions unavailable: {exc}")
    result = analyse_content(body.content, body.keyword, title=body.title, meta_description=body.meta_description, url=body.url,
                             secondary_keywords=body.secondary_keywords, competitors=competitors, site_pages=site_pages,
                             question_keywords=questions)
    result["notes"] += notes
    result["competitors"] = [{"url": c["url"], "title": c.get("title"), "word_count": c.get("word_count")} for c in competitors]
    return result


class FetchIn(BaseModel):
    url: str = Field(max_length=2048)


@router.post("/content/fetch")
async def content_fetch(body: FetchIn, user: User = Depends(current_user)) -> dict:
    """Load an existing page into the editor (title, description, headings and main text)."""
    url = checked_url(body.url)
    async with Fetcher(timeout_s=20, retries=1) as fetcher:
        res = await fetcher.fetch_following(url, max_body=3_000_000)
    if res.status != 200 or not res.is_html:
        raise HTTPException(400, f"Could not load the page: {res.error or f'HTTP {res.status}'}")
    p = await asyncio.to_thread(parse_html, res.body, res.final_url or url, res.headers.get("content-type", ""))
    md = "\n\n".join(f"{'#' * h['level']} {h['text']}" for h in p.headings[:3]) if not p.text else ""
    try:
        import trafilatura
        md = await asyncio.to_thread(
            trafilatura.extract, res.body.decode("utf-8", "replace"), output_format="markdown", include_links=True, include_images=True) or md
    except Exception:  # noqa: BLE001 - fall back to plain text below
        pass
    return {"url": res.final_url or url, "title": p.title, "meta_description": p.meta_description, "content": md or p.text, "word_count": p.word_count}


# ----------------------------------------------------------------------------- schema tools
class SchemaValidateIn(BaseModel):
    url: str | None = Field(None, max_length=2048)
    jsonld: str | None = Field(None, max_length=500_000)


class SchemaGenerateIn(BaseModel):
    type: str = Field(max_length=40)
    values: dict[str, Any] = Field(default_factory=dict)


@router.get("/schema/types")
def schema_types(user: User = Depends(current_user)) -> dict:
    return {"templates": sorted(TEMPLATES), "validated_types": {t: {"required": s["required"], "recommended": s["recommended"]} for t, s in SPECS.items()}}


@router.post("/schema/validate")
async def schema_validate(body: SchemaValidateIn, user: User = Depends(current_user)) -> dict:
    items, parse_errors, microdata = [], [], []
    if body.jsonld:
        raw = body.jsonld.strip()
        if raw.lower().startswith("<script"):
            page = await asyncio.to_thread(parse_html, f"<html><head>{raw}</head><body></body></html>".encode(), "https://input.invalid/")
            items, parse_errors = page.jsonld, page.jsonld_errors
        else:
            try:
                from ..crawler.parser import _flatten_jsonld
                items = _flatten_jsonld(json.loads(raw))
            except json.JSONDecodeError as exc:
                parse_errors = [f"Invalid JSON: {exc.msg} (line {exc.lineno}, column {exc.colno})"]
    elif body.url:
        url = checked_url(body.url)
        async with Fetcher(timeout_s=20, retries=1) as fetcher:
            res = await fetcher.fetch_following(url, max_body=3_000_000)
        if res.status != 200 or not res.is_html:
            raise HTTPException(400, f"Could not load the page: {res.error or f'HTTP {res.status}'}")
        page = await asyncio.to_thread(parse_html, res.body, res.final_url or url, res.headers.get("content-type", ""))
        items, parse_errors, microdata = page.jsonld, page.jsonld_errors, page.microdata_types
    else:
        raise HTTPException(422, "Provide a URL or JSON-LD markup")
    result = validate_jsonld(items)
    return {**result, "parse_errors": parse_errors, "items": items[:40], "all_types": all_types(items), "microdata_types": microdata,
            "valid": not parse_errors and result["errors"] == 0}


@router.post("/schema/generate")
def schema_generate(body: SchemaGenerateIn, user: User = Depends(current_user)) -> dict:
    try:
        doc = generate_template(body.type, body.values)
    except KeyError:
        raise HTTPException(404, f"No template for '{body.type}'") from None
    text = json.dumps(doc, indent=2, ensure_ascii=False).replace("</", "<\\/")  # safe to embed inside <script>
    return {"jsonld": doc, "html": f'<script type="application/ld+json">\n{text}\n</script>', "validation": validate_jsonld([doc])}


# ----------------------------------------------------------------------------- page speed
class SpeedIn(BaseModel):
    url: str = Field(max_length=2048)
    strategy: Literal["mobile", "desktop"] = "mobile"
    source: Literal["psi", "local"] = "psi"
    site_id: int | None = None


@router.get("/pagespeed/status")
def pagespeed_status(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return {"psi_key_configured": bool(get_setting(db, "pagespeed").get("api_key")), "local_lighthouse": bool(psi.lighthouse_path()),
            "notes": ["The PageSpeed Insights API is free; without a key the anonymous quota is small and shared.",
                      "Field data (real-user Core Web Vitals incl. INP) comes from the Chrome UX Report and exists only for pages with enough traffic.",
                      "Local Lighthouse gives lab data only; install with: npm install -g lighthouse"]}


@router.post("/pagespeed/run")
async def pagespeed_run(body: SpeedIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    url = checked_url(body.url)
    site_id = get_site_for(db, user, body.site_id).id if body.site_id else None
    try:
        if body.source == "local":
            if not user.is_admin:  # starts a full Chrome on the server
                raise HTTPException(403, "Local Lighthouse runs are limited to administrators")
            data = await psi.run_local_lighthouse(url, body.strategy)
        else:
            data = await psi.run_psi(url, body.strategy, get_setting(db, "pagespeed").get("api_key", ""))
    except HTTPException:
        raise
    except (RuntimeError, httpx.HTTPError, ValueError) as exc:  # API errors, timeouts, refused URLs: the message is the explanation
        raise HTTPException(502, str(exc) or type(exc).__name__) from exc
    except Exception as exc:  # noqa: BLE001 - unexpected: keep the traceback in the server log, tell the user what failed
        logging.getLogger("seo.pagespeed").exception("PageSpeed run failed for %s (%s)", url, body.strategy)
        raise HTTPException(502, f"The PageSpeed result could not be processed ({type(exc).__name__}: {exc}). "
                                 "The full error was written to the server log.") from exc
    row = PageSpeedResult(site_id=site_id, owner_id=user.id, url=url, strategy=body.strategy, source=data["source"], data=data)
    db.add(row)
    db.commit()
    return {"id": row.id, "url": url, "created_at": row.created_at.isoformat(), "site_id": site_id, **data}


@router.get("/pagespeed/history")
def pagespeed_history(site_id: int | None = None, url: str | None = None, limit: int = 50, user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    stmt = select(PageSpeedResult).where(PageSpeedResult.owner_id == user.id)
    if site_id:
        stmt = stmt.where(PageSpeedResult.site_id == site_id)
    if url:
        stmt = stmt.where(PageSpeedResult.url == url)
    return [{"id": r.id, "url": r.url, "strategy": r.strategy, "source": r.source, "created_at": r.created_at.isoformat(), "site_id": r.site_id,
             "final_url": (r.data or {}).get("final_url"), "fetch_time": (r.data or {}).get("fetch_time"),
             "scores": (r.data or {}).get("scores"), "lab": (r.data or {}).get("lab"), "field": (r.data or {}).get("field")}
            for r in db.scalars(stmt.order_by(PageSpeedResult.id.desc()).limit(min(limit, 200)))]


@router.get("/sites/{site_id}/seo-overview")
def site_seo_overview(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Website-wide SEO overview (crawler, recommendations, Search Console), separate from single-URL PageSpeed reports."""
    return seo_crosscheck.seo_overview(db, user.id, get_site_for(db, user, site_id))


@router.get("/pagespeed/{result_id}/crosscheck")
def pagespeed_crosscheck(result_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Compare a PageSpeed result's SEO audits with what the crawler found on the same URL and across the site."""
    r = db.get(PageSpeedResult, result_id)
    if r is None or r.owner_id != user.id:
        raise HTTPException(404, "Result not found")
    return seo_crosscheck.crosscheck(db, user.id, r)


@router.get("/pagespeed/{result_id}")
def pagespeed_result(result_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    r = db.get(PageSpeedResult, result_id)
    if r is None or r.owner_id != user.id:
        raise HTTPException(404, "Result not found")
    return {"id": r.id, "url": r.url, "created_at": r.created_at.isoformat(), "site_id": r.site_id, **(r.data or {}), "strategy": r.strategy, "source": r.source}
