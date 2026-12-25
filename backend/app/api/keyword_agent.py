"""Automated keyword research for each project's own market (country, language and location). Each run is a ``jobs`` row; its result holds the report.

Data rules: search volume, competition and top-of-page bids come only from the Google Ads API. Missing values stay ``None``
("Not available"), never 0. Difficulty is a labelled estimate from search-result composition (no backlink data). AI is used to
read the website, label intent and write wording; anything it produces is labelled as AI. Competitors are verified from their
own websites; directories and list pages are only sources."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import Counter
from datetime import timedelta
from typing import Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select

from ..ai_providers import manager
from ..ai_providers import runs as ai_runs
from ..crawler.urls import registrable_domain
from ..datasources import service as ds_service
from ..db import session_scope
from ..integrations import ai, gsc, keyword_data, trends
from ..jobs import jobs
from ..keywords import insights, research
from ..keywords import strategy as kw_strategy
from ..models import GscRow, Issue, Job, Page, Site, User, utcnow
from ..reports.exports import to_csv, to_xlsx
from ..serp import analyzer as serp
from ..services import business_model, site_profile, site_scope, trends_intel
from ..services import competitors as comp_service
from ..services import market as market_service
from ..services.settings_store import get_private, get_setting, set_private
from .deps import download, latest_crawl
from .tools import Session, _gsc_metrics, current_user, get_db, get_site_for

router = APIRouter(tags=["keyword agent"])
log = logging.getLogger("seo.keywords")
KIND = "keyword_research"
SCHEMA_VERSION = 2
DIFFICULTY_TOP = 30
AI_BATCH = 25
MIN_DEMAND = 10  # monthly searches (Google Ads) or Search Console impressions before a topic gets a recommendation


class StartIn(BaseModel):
    # Empty: the project's saved market, else the project's own evidence (see services/market.py).
    country: str | None = Field(None, pattern="^[a-zA-Z]{2}$")
    lang: str | None = Field(None, pattern="^[a-zA-Z]{2}$")
    exclude: list[str] = Field(default_factory=list, max_length=100)
    refresh: bool = False
    # False: no AI call at all (nothing from the website is sent to an AI provider); intent labels and wording stay rule-based.
    use_ai: bool = True


class ScheduleIn(StartIn):
    days: int = Field(ge=0, le=90)


# ----------------------------------------------------------------------------- Google Ads connection
class AdsSettingsIn(BaseModel):
    customer_id: str = Field(max_length=20)
    login_customer_id: str | None = Field(None, max_length=20)

    @field_validator("customer_id", "login_customer_id")
    @classmethod
    def ten_digits(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        digits = v.replace("-", "").replace(" ", "")
        if not re.fullmatch(r"\d{10}", digits):
            raise ValueError("must be 10 digits, for example 123-456-7890")
        return digits


def ads_status(db: Session, user: User) -> dict:
    creds = keyword_data.resolve(db, user.id)
    client = gsc.google_client(db)
    connected_app = bool(get_private(db, f"ads_tokens:{user.id}").get("refresh_token"))
    return {"client_configured": bool(client.get("client_id") and client.get("client_secret")), "connected": connected_app,
            "connected_via": "app" if connected_app else ("environment" if creds["oauth_source"] == "environment" else None),
            "customer_id": creds.get("customer_id") or None, "login_customer_id": creds.get("login_customer_id") or None,
            "ids_source": creds.get("ids_source") if creds.get("customer_id") else None, "developer_token_set": bool(creds.get("developer_token")),
            "api_version": creds.get("api_version"), "redirect_uri": gsc.redirect_uri(), "missing": keyword_data.missing(creds),
            # the location and language are set per project (its market), not per account
            "location": None, "language": None, "market_note": "Location and language are set per project on the Keyword Research page.", "auth": creds["auth"],
            # only the path, whether the file is a valid key and the service account's email: never the key, key ID or a token
            "service_account": {**keyword_data.service_account_info(creds["service_account_file"]), "source": creds.get("sa_source")}
            if creds["auth"] == "service_account" else None,
            "service_account_file_saved": keyword_data.customer_ids(db, user.id).get("service_account_file") or None,
            "can_set_key_file": bool(user.is_admin)}


@router.get("/google-ads/status")
def google_ads_status(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Connection state. Never contains a secret (no client secret, refresh or access token, developer token)."""
    return ads_status(db, user)


@router.put("/google-ads/settings")
def google_ads_settings(body: AdsSettingsIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    if not body.customer_id:
        raise HTTPException(422, "Enter the 10-digit Google Ads customer ID.")
    keyword_data.save_customer_ids(db, user.id, body.customer_id, body.login_customer_id)
    db.commit()
    return ads_status(db, user)


class ServiceAccountIn(BaseModel):
    path: str | None = Field(None, max_length=1024)


@router.put("/google-ads/service-account")
def google_ads_service_account(body: ServiceAccountIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Save (or with an empty path, remove) this account's service account key file path. The file is checked but never copied
    or returned. Only the administrator may set it: a path reads a file on the server, so letting any account choose one would
    let it use key files that belong to someone else."""
    if not user.is_admin:
        raise HTTPException(403, "Only the administrator can set a service account key file, because it reads a file on the server.")
    path = keyword_data.clean_path(body.path)
    if path:
        try:
            keyword_data.load_service_account(path)
        except keyword_data.AdsError as exc:
            raise HTTPException(422, exc.reason) from None
    keyword_data.save_service_account_file(db, user.id, path)
    db.commit()
    return ads_status(db, user)


@router.get("/google-ads/auth-url")
def google_ads_auth_url(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    try:
        return {"url": gsc.auth_url(db, gsc.issue_state(user.id, kind="ads"), scope=keyword_data.ADS_SCOPE)}
    except gsc.GscError as exc:
        raise HTTPException(400, "Add the Google OAuth client ID and secret in Settings (Search Console section) first.") from exc


@router.post("/google-ads/disconnect")
def google_ads_disconnect(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    set_private(db, f"ads_tokens:{user.id}", {})  # Search Console tokens (gsc_tokens) are untouched
    db.commit()
    return ads_status(db, user)


def _count(rows: dict) -> dict:
    v = list(rows.values())
    return {"keywords": len(v), "with_average_monthly_searches": sum(r["volume"] is not None for r in v),
            "with_12_month_history": sum(len(r["monthly"]) >= 12 for r in v), "with_competition": sum(r["competition"] is not None for r in v),
            "with_competition_index": sum(r["competition_index"] is not None for r in v), "with_low_top_of_page_bid": sum(r["bid_low"] is not None for r in v),
            "with_high_top_of_page_bid": sum(r["bid_high"] is not None for r in v)}


@router.post("/sites/{site_id}/google-ads/test")
async def google_ads_test(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Live check for this project's market: confirm its saved location with Google (if one is saved) and request keyword ideas for real
    seeds of this website."""
    site = get_site_for(db, user, site_id)
    creds = keyword_data.use(db, user.id)
    seeds = _test_seeds(db, site)
    prof = site_profile.current(db, site.id)
    mkt = market_service.resolve(db, site, profile=prof.profile if prof else None)
    loc, language = market_service.ads_location(mkt), market_service.ads_language(mkt)
    out: dict = {"ok": False, "seeds": seeds, "api_version": creds.get("api_version"), "location": loc, "language": language,
                 "market_note": (mkt["market_problem"].split(",")[0] + ": this only checks the Google Ads connection for "
                                 f"{loc['name']}. Research runs request no volumes until the market is saved.") if mkt.get("market_problem") else None}
    if keyword_data.missing(creds):
        out["reason"] = "Google Ads is not set up. Missing: " + "; ".join(keyword_data.missing(creds)) + "."
        return out
    if mkt["ads"]["problem"]:
        out["reason"] = mkt["ads"]["problem"]
        return out
    async with httpx.AsyncClient(timeout=30) as client:
        try:
            if mkt["location"]:
                matches = await keyword_data.suggest_location(client, mkt["location"]["short"], mkt["country"].upper(), mkt["lang"])
                out["location_check"] = next((m for m in matches if m["id"] == mkt["location"]["id"]), None) or {"found": False, "suggestions": matches[:5]}
            ideas = await keyword_data.ads_ideas(client, seeds, [site.url], mkt["country"], mkt["lang"], geo_ids=mkt["ads"]["geo_ids"], lang_id=language["id"])
        except keyword_data.AdsError as exc:
            out.update(reason=exc.reason, code=exc.code, status=exc.status)
            return out
    out.update(ok=True, counts=_count(ideas), retrieved_at=keyword_data.source_line(creds, loc, language)["retrieved_at"],
               sample=[{"keyword": k, **{f: v[f] for f in ("volume", "competition", "competition_index", "bid_low", "bid_high")}, "months": len(v["monthly"])}
                       for k, v in sorted(ideas.items(), key=lambda kv: -(kv[1]["volume"] or -1))[:10]])
    return out


def _test_seeds(db: Session, site: Site) -> list[str]:
    for j in db.scalars(select(Job).where(Job.site_id == site.id, Job.kind == KIND, Job.status == "completed", Job.created_at >= site.created_at)
                        .order_by(Job.id.desc()).limit(3)):
        seeds = [s for s in (j.result or {}).get("seeds", []) if isinstance(s, str) and s.isascii()]
        if seeds:
            return seeds[:10]
    crawl = latest_crawl(db, site.id)
    domain = registrable_domain(urlsplit(site.url).hostname or "")
    titles = db.scalars(select(Page.title).where(Page.crawl_id == crawl.id, Page.is_html).limit(50)) if crawl else []
    return list(dict.fromkeys(x for t in titles for x in phrases(t, domain)))[:10] or [site.name]


# ----------------------------------------------------------------------------- helpers
def gsc_queries(db, site_id: int, owns=None) -> tuple[dict[str, dict], dict[str, list[dict]]]:
    """Search Console per query, counting only the project's own pages (a subdirectory project excludes the rest of the host):
    totals, the page with the most impressions, and the pages with 5+ impressions (two or more = measured cannibalisation)."""
    q = (select(GscRow.query, GscRow.page, func.sum(GscRow.clicks), func.sum(GscRow.impressions), func.sum(GscRow.position * GscRow.impressions))
         .where(GscRow.site_id == site_id, GscRow.dataset == "query_page", GscRow.query.isnot(None)).group_by(GscRow.query, GscRow.page))
    agg: dict[str, dict] = {}
    pages: dict[str, list[dict]] = {}
    for query, page, clicks, imp, posw in db.execute(q):
        if owns is not None and page is not None and not owns(page):
            continue
        k = " ".join(query.lower().split())  # one key per search, however Google spaced it
        a = agg.setdefault(k, {"clicks": 0, "impressions": 0, "pw": 0.0, "page": None, "best": -1})
        a["clicks"] += clicks or 0
        a["impressions"] += imp or 0
        a["pw"] += posw or 0
        if page and (imp or 0) > a["best"]:
            a["page"], a["best"] = page, imp or 0
        if page and (imp or 0) >= 5:
            same = next((x for x in pages.setdefault(k, []) if x["page"] == page), None)
            if same:
                same["impressions"] += round(imp)
                same["clicks"] += round(clicks or 0)
            else:
                pages[k].append({"page": page, "impressions": round(imp), "clicks": round(clicks or 0)})
    metrics = {k: {"clicks": round(a["clicks"]), "impressions": round(a["impressions"]),
                   "position": round(a["pw"] / a["impressions"], 1) if a["impressions"] else None, "page": a["page"]} for k, a in agg.items()}
    return metrics, {k: sorted(v, key=lambda x: -x["impressions"]) for k, v in pages.items() if len(v) >= 2}


def declining(db, site_id: int, owns=None) -> set[str]:
    """Queries whose clicks fell 30%+ in the last 28 days against the 28 before (the project's own pages only)."""
    where = (GscRow.site_id == site_id, GscRow.dataset == "query_page", GscRow.query.isnot(None))
    end = db.scalar(select(func.max(GscRow.day)).where(*where))
    if not end:
        return set()
    mid = end - timedelta(days=28)

    def clicks(a, b) -> dict:
        q = select(GscRow.query, GscRow.page, func.sum(GscRow.clicks)).where(*where, GscRow.day > a, GscRow.day <= b).group_by(GscRow.query, GscRow.page)
        out: dict[str, float] = {}
        for k, page, v in db.execute(q):
            if owns is None or page is None or owns(page):
                out[k.lower()] = out.get(k.lower(), 0) + (v or 0)
        return out

    now = clicks(mid, end)
    return {k for k, v in clicks(mid - timedelta(days=28), mid).items() if v >= 5 and now.get(k, 0) <= v * 0.7}


def parse_json_object(text: str) -> dict:
    """The JSON object in an AI reply (tolerates prose or code fences around it)."""
    text = re.sub(r"```(?:json)?", "", text or "")
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in the reply")
    value = json.loads(text[start:end + 1])
    if not isinstance(value, dict):
        raise ValueError("the reply is not a JSON object")
    return value


async def ai_json(cfg, prompt: str, max_tokens: int = 4096, prompt_id: str | None = None) -> dict:
    if prompt_id:
        ai_runs.labelled(cfg, prompt_id)
    ai_runs.last_run.set(None)
    text = await ai.complete(cfg, prompt + "\nReply with one compact JSON object only, no prose.", max_tokens=max_tokens)
    try:
        return parse_json_object(text)
    except ValueError:
        _annotate({"schema_valid": False})
        raise


def _annotate(checks: dict) -> None:
    run = ai_runs.last_run.get()
    if run:
        ai_runs.annotate(run["run_uid"], checks)


async def _summary_ai(cfg, prompt: str) -> dict:
    return await ai_json(cfg, prompt, max_tokens=4096, prompt_id="keyword_summary")  # reasoning models spend part of the budget before answering


def valid_labels(got: dict, asked: list[str]) -> tuple[dict, list[str]]:
    """Keep only well-formed AI labels for keywords that were asked about: {"intent": one of the four, "relevant": true/false}."""
    asked_set = {" ".join(k.lower().split()) for k in asked}
    out, problems = {}, []
    for k, v in got.items():
        key = " ".join(str(k).lower().split())
        if key not in asked_set:
            problems.append(f"unasked keyword: {key[:40]}")
            continue
        if not isinstance(v, dict) or v.get("intent") not in research.SEARCH_INTENTS or not isinstance(v.get("relevant"), bool):
            problems.append(f"malformed label for {key[:40]}")
            continue
        out[key] = {"intent": v["intent"], "relevant": v["relevant"]}
    return out, problems


NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


def grounded(text: str, facts: str) -> bool:
    """True when every number in ``text`` also appears in ``facts`` (the AI may not add metrics)."""
    known = {n.replace(",", "") for n in NUMBER.findall(facts)}
    return all(n.replace(",", "") in known for n in NUMBER.findall(text))


async def classify_batches(cfg, context: str, keywords: list[str], warnings: list[str], batch: int = AI_BATCH) -> dict:
    """AI intent + relevance in small batches (a long list overflows the reply). ``context`` is the business description (verified facts
    and assumptions, labelled) and the market. Labels are validated; a failed batch is retried once, then left to the rules."""
    out: dict = {}
    batches = [keywords[i:i + batch] for i in range(0, len(keywords), batch)]
    failed = 0
    for chunk in batches:
        prompt = (context + "\n"
                  'For each keyword return {"keyword": {"intent": "informational|commercial|transactional|navigational", "relevant": true|false}}. '
                  "relevant = a potential customer of this business could search it, judged from the VERIFIED FACTS; do not assume services "
                  "the business does not state. Keywords: " + json.dumps(chunk))
        for attempt in range(2):
            try:
                got = await ai_json(cfg, prompt, prompt_id="keyword_intent")
                labels, problems = valid_labels(got, chunk)
                _annotate({"schema_valid": not problems, "labels_kept": len(labels) == len(got)})
                if not labels:
                    raise ValueError("no valid labels")
                out.update(labels)
                break
            except (ai.AIError, ValueError) as exc:
                if attempt == 1:
                    failed += 1
                    log.info("AI classification batch failed: %s", type(exc).__name__)
    if failed:
        warnings.append(f"AI labelling failed for {failed} of {len(batches)} keyword batches; those keywords use rule-based labels.")
    return out


def phrases(title: str | None, domain: str) -> list[str]:
    brand = domain.split(".")[0]
    parts = (" ".join(p.lower().split()) for p in re.split(r"[|:–—,]| - ", title or ""))
    return [p for p in parts if 2 <= len(p.split()) <= 6 and brand not in p.replace(" ", "")]


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:50] or "topic"


_is_brand = kw_strategy.is_brand  # shared with the Growth Plan (one copy)


def cluster_summaries(rows: list[dict]) -> list[dict]:
    by: dict[str, list[dict]] = {}
    for r in rows:
        if not r["off_topic"]:
            by.setdefault(r["cluster"] or r["keyword"], []).append(r)
    out = []
    for label, members in by.items():
        vols = [r["volume"] for r in members if r["volume"] is not None]
        impressions = sum((r["gsc"] or {}).get("impressions", 0) for r in members)
        intent = Counter(r["intent"] for r in members).most_common(1)[0][0]
        pages = Counter(r["target_url"] for r in members if r["target_url"])
        page = pages.most_common(1)[0][0] if pages else None
        head = max(members, key=lambda r: (r["volume"] if r["volume"] is not None else -1, r["score"]))
        demand = bool(sum(vols)) or impressions > 0
        if sum(bool(r.get("brand")) for r in members) * 2 > len(members):
            action = "Watch: searches for your brand name"
        elif page:
            action = "Improve existing page"
        elif demand:
            action = "Write a blog article" if intent == "informational" else "Create a new landing page"
        else:
            action = "Watch: no measured demand yet"
        out.append({"label": label, "keywords": [r["keyword"] for r in sorted(members, key=lambda r: -r["score"])], "size": len(members),
                    "total_volume": sum(vols) if vols else None, "volume_measured_for": len(vols), "main_intent": intent, "local": any(r["local"] for r in members),
                    "matching_page": page, "impressions": impressions, "head": head["keyword"], "action": action,
                    "score": max(r["score"] for r in members), "priority": max((r["priority"] for r in members), key=["Low", "Medium", "High"].index)})
    out.sort(key=lambda c: (-["Low", "Medium", "High"].index(c["priority"]), -(c["total_volume"] or 0), -c["score"]))
    return out


def _priority(points: int, demand: bool) -> str:
    if points >= 65 and demand:
        return "High"
    return "Medium" if points >= 40 else "Low"


RECOMMENDATIONS_NOTE = ("Keyword research no longer writes recommendations from templates. Its keywords, clusters, page mapping and "
                        "competitor data are evidence for AI Recommendations, where the configured AI model analyses them with the crawl, "
                        "Search Console and the Business Profile and decides what to do.")


# ----------------------------------------------------------------------------- competitor discovery (shared by the research job and the refresh)
DISCOVERY_METHOD = ("Searches for the services detected on your website (and reviewed by you) in the target market you saved; no Business "
                    "Profile is needed. When a Business Profile with owner-verified services exists, those are searched too. Until you confirm "
                    "the detected services, results are marked provisional. A business is kept only when its own website shows it is a business, "
                    "names your services in its titles, headings, links or descriptions, and serves your market. Directories, marketplaces "
                    "and list pages are used only to find names and are never counted as competitors; programming, news and informational "
                    "sites are never competitors. Search position alone never qualifies anyone.")
PATH_LABEL = {"verified": "Business Profile services (optional)", "provisional": "Website services + saved market"}
STOP_KINDS = ("rate_limited", "suspended", "auth", "cooling_down", "config")  # the provider must not be asked again in this run


def competitor_market(mkt: dict) -> dict:
    """The market competitor discovery searches: the owner's saved competitor location if any, else the research market.
    ``explicit_*`` hold only what the owner (or this run's request) set, which is all the provisional path may use."""
    saved = mkt.get("saved") or {}
    comp = saved.get("competitor") or {}
    out = dict(mkt)
    explicit_country = comp.get("country") or saved.get("country") or (mkt["country"] if mkt.get("country_source") == "chosen for this research run" else None)
    explicit_areas = list(comp.get("areas") or saved.get("areas") or [])
    if comp.get("cities") or comp.get("region") or comp.get("coverage"):
        explicit_areas = market_service.target_places(comp.get("country") or mkt["country"], comp.get("region"), comp.get("cities"),
                                                      comp.get("coverage"), comp.get("areas"))
    elif not (comp.get("country") or comp.get("areas")) and (saved.get("cities") or saved.get("region") or saved.get("coverage")):
        explicit_areas = market_service.target_places(saved.get("country") or mkt["country"], saved.get("region"), saved.get("cities"),
                                                      saved.get("coverage"), saved.get("areas"))
    if comp.get("country") or comp.get("areas") or comp.get("cities") or comp.get("region"):
        from ..services.market import COUNTRY_NAMES
        c = comp.get("country") or mkt["country"]
        cplaces = market_service.target_places(c, comp.get("region"), comp.get("cities"), comp.get("coverage"), comp.get("areas")) \
            if (comp.get("cities") or comp.get("region") or comp.get("coverage")) else list(comp.get("areas") or [])
        out.update(country=c, country_name=COUNTRY_NAMES.get(c, c.upper()), country_source="the project's saved market",
                   places=[" ".join(a.lower().split()) for a in cplaces] or mkt.get("places") or [],
                   market_label=market_service.market_label(c, comp.get("region"), comp.get("cities"), comp.get("coverage")) or mkt.get("market_label"))
    out.update(explicit_country=explicit_country, explicit_areas=[" ".join(a.lower().split()) for a in explicit_areas])
    return out


def run_complete(provider_status: dict | None) -> bool:
    """Whether a discovery run may retire saved competitors it did not confirm: every search answered with usable results.
    Engine-level partial answers (some SearXNG engines blocked by a CAPTCHA, timing out or failing to parse while the others
    answered) do not make a search incomplete: those engines fail in every run, so counting them would freeze the saved list
    for good. A failed search, or one with no usable results, still keeps earlier competitors as they are."""
    ps = provider_status or {}
    return not (ps.get("searches_failed") or ps.get("searches_empty"))


MIN_RELEVANT_RESULTS = 3


def relevant_results(results: list[dict], query: str, places: list[str] | tuple = ()) -> int:
    """How many results mention what was searched for (title, snippet or address). Junk answers (unrelated pages) count zero."""
    from ..serp import relevance

    words = relevance.topic_words(query, tuple(places))
    n = 0
    for r in results:
        text = f"{r.get('title') or ''} . {r.get('snippet') or ''} . {urlsplit(r.get('url') or '').path.replace('-', ' ')} . {r.get('domain') or ''}"
        share = relevance.topic_share(words, text)[0]
        n += share is None or share >= 0.5
    return n


async def search_with_fallback(cfg: dict, query: str, country: str, lang: str, places: list[str] | tuple = (), state: dict | None = None) -> dict:
    """One search. When SearXNG's default engines fail, or answer with fewer than 3 relevant results (unrelated pages), the same query
    is asked once more of the other general web engines this SearXNG instance has installed (listed by its /config), and the
    relevant results of both answers are kept. The fallback is recorded; nothing is invented when both answers are poor.

    ``state`` is shared by the searches of one discovery run: after two searches in which the fallback engines did better, later
    searches ask them directly instead of waiting on default engines that keep failing. If that direct answer is poor, the normal
    path (default engines first) is used again."""
    state = state if state is not None else {}
    direct = [e for e in state.get("direct") or [] if e not in serp.blocked_engines("searxng")]
    if direct and cfg.get("provider") == "searxng" and not cfg.get("searxng_engines"):
        try:
            got = await serp.search({**cfg, "searxng_engines": ",".join(direct)}, query, country, lang)
            rel = relevant_results(got["results"], query, places)
            if rel >= MIN_RELEVANT_RESULTS:
                return {**got, "relevant_results": rel,
                        "fallback": {"engines": direct, "used": True, "direct": True, "results": len(got["results"]), "relevant": rel,
                                     "engines_answered": got.get("engines_answered") or [],
                                     "reason": f"default engines skipped: they failed or returned unrelated results in {state.get('wins', 2)} earlier search(es) of this run"}}
        except serp.SerpError:
            pass
        state.pop("direct", None)
        state["wins"] = 0
    first, first_err = None, None
    try:
        first = await serp.search(cfg, query, country, lang)
    except serp.SerpError as exc:
        if getattr(exc, "kind", None) not in ("engines_failed",):
            raise
        first_err = exc
    rel = relevant_results(first["results"], query, places) if first else 0
    if rel >= MIN_RELEVANT_RESULTS or cfg.get("provider") != "searxng" or cfg.get("searxng_engines"):
        if first is None:
            raise first_err
        state["wins"] = 0
        return {**first, "relevant_results": rel}
    failed = {e.get("engine") for e in (first or {}).get("engines_failed") or []}
    blocked = serp.blocked_engines("searxng")  # CAPTCHA / rate limit / access denied / suspended: asking again does not help
    engines = [e for e in await serp.web_engines(cfg) if e not in failed and e not in blocked]
    if not engines:
        if first is None:
            raise first_err
        return {**first, "relevant_results": rel}
    fb: dict = {"engines": engines, "reason": "the default engines failed" if first is None else f"only {rel} relevant result(s) from the default engines"}
    try:
        second = await serp.search({**cfg, "searxng_engines": ",".join(engines)}, query, country, lang)
    except serp.SerpError as exc:
        fb.update(error=str(exc)[:200])
        if first is None:
            raise first_err from exc
        return {**first, "relevant_results": rel, "fallback": fb}
    rel2 = relevant_results(second["results"], query, places)
    fb.update(results=len(second["results"]), relevant=rel2, engines_answered=second.get("engines_answered") or [])
    if first is None or rel2 > rel:
        seen, merged = set(), []
        for r in second["results"] + ((first or {}).get("results") or []):
            k = serp.dedupe_key(r["url"])
            if k not in seen:
                seen.add(k)
                merged.append(dict(r, position=len(merged) + 1))
        base = second if first is None else first
        state["wins"] = state.get("wins", 0) + 1
        if state["wins"] >= 2:
            state["direct"] = engines
        return {**base, "results": merged[:20], "raw_count": (base.get("raw_count") or 0) + (second.get("raw_count") or 0) if first else second.get("raw_count"),
                "engines_answered": sorted(set(base.get("engines_answered") or []) | set(second.get("engines_answered") or [])),
                "relevant_results": max(rel, rel2), "fallback": dict(fb, used=True)}
    return {**first, "relevant_results": rel, "fallback": dict(fb, used=False)}


def discovery_outcome(status: str, competitors: list, unverified: list, query_status: list[dict], junk: list, results: int) -> dict:
    """One honest conclusion for the run, so a failed or junk-only search is never shown as "no competitors exist"."""
    failed = sum(q.get("status") == "failed" for q in query_status)
    if status in ("needs_input", "needs_profile"):
        return {"key": "inputs_missing", "label": "Inputs missing: discovery did not run."}
    if status in ("no_search_provider", "search_failed") or (query_status and failed == len(query_status)):
        return {"key": "provider_failure", "label": "Search provider failure: no search results, so nothing can be concluded about competitors."}
    if competitors:
        return {"key": "verified", "label": f"{len(competitors)} verified competitor(s) found" + (f"; {failed} search(es) failed (partial)." if failed else ".")}
    if unverified:
        return {"key": "candidates_unverified", "label": f"{len(unverified)} candidate compan(ies) found but none could be verified on its own website."}
    if junk and len(junk) * 2 >= max(1, results):
        return {"key": "irrelevant_results", "label": "The search engines returned mostly unrelated pages; this does not mean no competitors exist."}
    return {"key": "no_companies", "label": "No company websites were found in the search results; coverage may be incomplete."}


def _path_block(name: str, inp: dict, status: str, error: str | None, queries: list[dict], searches: int, found: int) -> dict:
    return {"key": name, "label": PATH_LABEL[name], "status": status, "error": error, "ready": inp["ready"], "missing": inp["missing"],
            "provisional": name == "provisional", "market": inp.get("market_label"), "queries": queries, "searches_run": searches, "found": found,
            "inputs": {k: inp.get(k) for k in ("services", "categories", "places", "regions", "country_name", "audience", "ignored_placeholders",
                                               "detected_used", "business_model", "offering_kinds", "plans_not_searched", "notes")}}


async def discover_competitors(lists: dict, mkt: dict, has_profile: bool, domain: str, serp_cfg: dict, excluded: set[str],
                               known: dict[str, list[dict]] | None, warnings: list[str], detected: list[dict] | None = None,
                               project: int | None = None, website_model: dict | None = None) -> tuple[dict, dict, dict]:
    """The website path (services detected on the website + the explicitly saved market) and, when a Business Profile with verified
    services exists, the profile path run independently; each candidate is verified on its own website. Results are merged by domain.
    Returns (discovery, the searches made, the report block). When the website path cannot run, the block lists exactly what is
    missing (website services, saved market); a Business Profile is never required."""
    cm = competitor_market(mkt)
    det = detected if detected is not None else lists.get("detected_services") or []
    rejected = {" ".join(r.lower().split()) for r in lists.get("rejected_services") or []}
    det = [d for d in det if " ".join(str(d.get("name", "")).lower().split()) not in rejected]
    # the business model steers how each offering is searched: the owner-verified profile wording first, else the website's own signals
    model = business_model.resolve(website_model, lists.get("business_model_fact"))
    inputs = {"verified": comp_service.discovery_inputs(lists, cm, has_profile, model=model),
              "provisional": comp_service.provisional_inputs(det, cm, model=model)}
    if inputs["verified"]["ready"] and inputs["provisional"]["ready"] and \
            {s.lower() for s in inputs["provisional"]["services"]} <= {s.lower() for s in inputs["verified"]["services"]}:
        inputs["provisional"] = dict(inputs["provisional"], ready=False, missing=[], skipped="Every detected service is already verified: path A covers it.")
    d_serp: dict[str, list[dict]] = {}
    merged: dict[str, dict] = {}
    sources: dict[str, dict] = {}
    unverified: list[dict] = []
    paths: dict[str, dict] = {}
    no_provider = serp_cfg.get("provider", "none") == "none"
    stop_error = None
    query_meta: dict[str, dict] = {}
    query_status: list[dict] = []
    engine_state: dict = {}  # shared by this run's searches: which engines to ask first
    organic: dict[str, dict] = {}
    content: dict[str, dict] = {}
    junk: list[dict] = []
    platforms: Counter = Counter()
    scope = {"project": project, "country": cm.get("explicit_country") or cm.get("country"), "lang": cm.get("lang"),
             "region": inputs["provisional"].get("region"), "city": ",".join(inputs["provisional"].get("cities") or []),
             "coverage": inputs["provisional"].get("coverage"), "places": ",".join(inputs["provisional"].get("places") or [])}
    for name in ("verified", "provisional"):
        inp = inputs[name]
        queries = comp_service.build_queries(inp) if inp["ready"] else []
        for q in queries:
            query_meta.setdefault(q["query"], {"service": q.get("service"), "place": q.get("place"), "intent": q.get("intent"), "path": name})
        status, error, searched, found = ("not_ready" if not inp.get("skipped") else "skipped"), None, {}, 0
        if inp["ready"] and no_provider:
            status, error = "no_search_provider", "No search provider is configured."
        elif inp["ready"] and stop_error:
            status, error = "search_failed", stop_error
        elif inp["ready"]:
            failed = []
            for q in queries:
                cached = d_serp.get(q["query"]) or (known or {}).get(q["query"])
                if cached:
                    searched[q["query"]] = cached
                    continue
                try:
                    with serp.cache_scope(**scope, service=q.get("service")):
                        out = await search_with_fallback(serp_cfg, q["query"], inp.get("country") or cm["country"], cm["lang"], inp.get("places") or [],
                                                         engine_state)
                    searched[q["query"]] = out["results"]
                    # a search succeeded only when it returned usable results: none, or only unrelated pages, is not a success
                    usable = bool(out["results"]) and (out.get("relevant_results") is None or out["relevant_results"] > 0)
                    query_status.append({"query": q["query"], "service": q.get("service"), "path": name, "status": "ok" if usable else "empty",
                                         "reason": None if usable else ("no results" if not out["results"] else "only unrelated results"),
                                         "results": len(out["results"]), "raw_results": out.get("raw_count", len(out.get("raw_results") or out["results"])),
                                         "rejected_urls": len(out.get("rejected_results") or []), "engines_answered": out.get("engines_answered") or [],
                                         "engines_failed": out.get("engines_failed") or [], "partial": bool(out.get("partial")),
                                         "http_status": out.get("http_status"), "execution_ms": out.get("execution_ms"), "cached": bool(out.get("cached")),
                                         "relevant_results": out.get("relevant_results"), "fallback": out.get("fallback")})
                except serp.SerpError as exc:
                    err = str(exc) or "no response"
                    query_status.append({"query": q["query"], "service": q.get("service"), "path": name, "status": "failed",
                                         "error_kind": getattr(exc, "kind", None), "error": err[:300]})
                    if getattr(exc, "kind", None) in STOP_KINDS or len(failed) >= 2:  # never keep asking a rate-limited / suspended provider
                        stop_error = error = err
                        warnings.append(f"Competitor searches stopped: search results unavailable ({error}).")
                        break
                    failed.append(err)
            if failed and searched:
                warnings.append(f"{len(failed)} competitor search(es) failed; the results of the other searches were kept (partial).")
            elif failed and not error:
                error = failed[0]
            d_serp.update(searched)
            if searched:
                try:
                    res = await comp_service.discover(searched, domain, inp, excluded, query_meta=query_meta)
                    status = "ran"
                except Exception as exc:  # noqa: BLE001 - discovery must not break the report that contains it
                    log.exception("competitor discovery failed")
                    status, error, res = "failed", type(exc).__name__, None
                    warnings.append(f"Competitor verification failed ({type(exc).__name__}).")
                if res:
                    found = len(res["competitors"])
                    for v in res["competitors"]:
                        cur = merged.get(v["domain"])
                        if cur is None:
                            merged[v["domain"]] = dict(v, paths=[name], provisional=name == "provisional")
                        else:
                            cur["paths"] = sorted(set(cur["paths"]) | {name})
                            cur["provisional"] = cur["provisional"] and name == "provisional"
                    for src in res["sources"]:
                        sources.setdefault(src["domain"], src)
                    unverified += [dict(u, path=name) for u in res["unverified"]]
                    for o in res.get("organic_competitors") or []:
                        organic.setdefault(o["domain"], o)
                    for o in res.get("content_competitors") or []:
                        content.setdefault(o["domain"], o)
                    junk.extend(res.get("junk") or [])
                    platforms.update(res.get("platforms_ignored") or {})
            else:
                status = "search_failed"
        paths[name] = _path_block(name, inp, status, error, queries, len(searched), found)
        if inp.get("skipped"):
            paths[name]["note"] = inp["skipped"]
    missing_all: list[str] = []
    ran = [n for n, b in paths.items() if b["status"] == "ran"]
    ready = [n for n, b in paths.items() if b["ready"]]
    if ran:
        d_status, d_error = "ran", None
    elif not ready:
        d_status, d_error = "needs_input", None
        missing_all = list(inputs["provisional"]["missing"])  # only what the website path needs: website services and the saved market
        warnings.append("Competitor discovery did not run. " + " ".join(missing_all or [inputs["provisional"].get("skipped") or ""]))
    else:
        first = paths[ready[0]]
        d_status, d_error = first["status"], first["error"]
    competitors = sorted(merged.values(), key=lambda v: (v["provisional"], v.get("type") != "Direct",
                                                         -(((v.get("evidence") or {}).get("score") or {}).get("score") or 0)))
    vdom = {c["domain"] for c in competitors}
    organic_list = sorted((dict(o, verified_business_competitor=o["domain"] in vdom) for o in organic.values()),
                          key=lambda x: (-x["searches_seen"], x["best_position"]))[:15]
    discovery = {"competitors": competitors, "sources": sorted(sources.values(), key=lambda s: -len(s["pages"])), "unverified": unverified,
                 "organic_competitors": organic_list, "content_competitors": list(content.values())[:10],
                 "market": cm.get("market_label") or (inputs["verified"] if inputs["verified"]["ready"] else inputs["provisional"]).get("market_label")}
    main = inputs["verified"] if (inputs["verified"]["ready"] and not inputs["provisional"]["ready"]) else inputs["provisional"]
    block = {"status": d_status, "error": d_error, "version": comp_service.DISCOVERY_VERSION, "market": main["market_label"],
             "inputs": {k: main.get(k) for k in ("services", "categories", "places", "regions", "country_name", "audience", "ignored_placeholders",
                                                 "region", "region_name", "cities", "coverage", "detected_used", "services_confirmed",
                                                 "business_model", "offering_kinds", "plans_not_searched", "notes")},
             "services": inputs["provisional"].get("detected_used") or [],
             "target_market": {"country": inputs["provisional"].get("country"), "country_name": inputs["provisional"].get("country_name"),
                               "lang": cm.get("lang"), "region": inputs["provisional"].get("region"), "region_name": inputs["provisional"].get("region_name"),
                               "cities": inputs["provisional"].get("cities"), "coverage": inputs["provisional"].get("coverage"),
                               "service_areas": inputs["provisional"].get("places"), "saved": bool(inputs["provisional"].get("country")),
                               "label": inputs["provisional"].get("market_label")},
             "query_status": query_status,
             "provider_status": {"provider": serp_cfg.get("provider", "none"),
                                 "health": serp.health(serp_cfg.get("provider")) if not no_provider else None,
                                 "searches_ok": sum(q["status"] == "ok" for q in query_status), "searches_empty": sum(q["status"] == "empty" for q in query_status),
                                 "searches_failed": sum(q["status"] == "failed" for q in query_status),
                                 "engines_unavailable": sorted({e.get("engine") for q in query_status for e in q.get("engines_failed") or [] if e.get("engine")}),
                                 "partial": any(q.get("partial") for q in query_status) or (any(q["status"] == "failed" for q in query_status)
                                                                                           and any(q["status"] != "failed" for q in query_status))},
             "missing": [] if ran else (missing_all if not ready else main["missing"]),
             "queries": [q for b in paths.values() for q in b["queries"]], "searches_run": len(d_serp),
             "rejected": unverified[:40], "sources": discovery["sources"][:20], "method": DISCOVERY_METHOD, "paths": paths,
             "organic_competitors": organic_list, "content_competitors": list(content.values())[:10], "junk_results": junk[:40],
             "platforms_ignored": dict(platforms.most_common(15)),
             "outcome": discovery_outcome(d_status, competitors, unverified, query_status, junk, sum(len(v) for v in d_serp.values())),
             "query_meta": query_meta, "observed_at": utcnow().isoformat(timespec="seconds"), "search_provider": serp_cfg.get("provider", "none"),
             "provisional": bool(ran) and all(paths[n]["provisional"] for n in ran),
             "counts": {"raw_results": sum(q.get("raw_results") or 0 for q in query_status),
                        "results_used": sum(len(v) for v in d_serp.values()),
                        "junk": len(junk), "platforms": sum(platforms.values()), "organic": len(organic_list), "content": len(content),
                        "candidates": len(competitors) + len(unverified),
                        "verified": len(competitors), "indirect": sum(c.get("category") == "indirect" for c in competitors),
                        "unverified": sum(u.get("classification") == "unverified" for u in unverified),
                        "irrelevant": sum(u.get("classification") == "irrelevant" for u in unverified),
                        "informational": sum(s_.get("classification") == "informational" for s_ in sources.values()),
                        "direct": sum(c.get("classification") == "direct" for c in competitors),
                        "related": sum(c.get("classification") == "related" for c in competitors),
                        "provisional": sum(bool(c.get("provisional")) for c in competitors),
                        "directories_excluded": sum(s_.get("classification") == "directory" for s_ in sources.values()),
                        "needs_review": sum(bool(c.get("needs_review")) for c in competitors),
                        "not_competitors": sum(u.get("category") == "not_competitor" for u in unverified)}}
    return discovery, d_serp, block


def detected_services(db, site: Site, bprofile: dict | None = None) -> list[dict]:
    """The services competitor discovery searches for: rule-based detection on the latest crawl of the project's own website, with
    the user's service review applied (removed / renamed / added / confirmed). The Business Profile is not used. Read only."""
    from ..services import service_review

    return service_review.effective(db, site)["services"]


def detected_offerings(db, site: Site) -> tuple[list[dict], dict | None]:
    """The detected services (as ``detected_services``) and the business model read from the same crawl, in one pass. Read only."""
    from ..services import service_review

    eff = service_review.effective(db, site)
    return eff["services"], eff.get("business_model")


async def _discover_for_site(ctx, site_id: int, user_id: int, warnings: list[str]) -> tuple[dict, dict, dict, set[str], dict]:
    """Read the project's inputs and run discovery (searches and competitor website fetches). Writes nothing to the database."""
    with session_scope() as db:
        site = get_site_for(db, db.get(User, user_id), site_id)
        domain = registrable_domain(urlsplit(site.url).hostname or "")
        prof_row = site_profile.current(db, site_id)
        bprofile = prof_row.profile if prof_row else None
        mkt = market_service.resolve(db, site, None, None, bprofile)
        serp_cfg = get_setting(db, "serp")
        detected, web_model = detected_offerings(db, site)
        excluded = comp_service.rejected_domains(db, site_id)
        for j in db.scalars(select(Job).where(Job.site_id == site_id, Job.kind == KIND, Job.status == "completed", Job.created_at >= site.created_at)
                            .order_by(Job.id.desc()).limit(5)):
            excluded |= set((j.result or {}).get("excluded", []))
        db.rollback()
    if ctx:
        ctx.update(0.1, "Searching for your services in your market", force=True)
    discovery, searched, block = await discover_competitors(_profile_lists(bprofile), mkt, bprofile is not None, domain, serp_cfg, excluded, None, warnings,
                                                            detected, project=site_id, website_model=web_model)
    return discovery, searched, block, excluded, {"mkt": mkt, "provider": serp_cfg.get("provider", "none")}


async def run_competitor_refresh(ctx, site_id: int, user_id: int) -> dict:
    """Competitor discovery applied at once (the earlier one-step refresh, kept for API clients): merges what it finds into the saved
    competitors. It never retires anyone: that needs the preview and the owner's confirmation (see run_competitor_preview)."""
    warnings: list[str] = []
    discovery, _searched, block, excluded, extra = await _discover_for_site(ctx, site_id, user_id, warnings)
    mkt = extra["mkt"]
    with session_scope() as db:
        complete = run_complete(block.get("provider_status"))
        saved = comp_service.refresh_saved(db, site_id, discovery if block["status"] == "ran" else None, excluded, complete=complete, user_id=user_id)
        if block["status"] == "ran" and not complete:
            warnings.append("Some competitor searches failed or returned nothing usable, so competitors found earlier were kept as they were "
                            "(a failed search is no evidence against them). Retry discovery once search works again.")
        block["observations_saved"] = comp_service.record_observations(
            db, site_id, user_id, _searched, block.get("query_meta"), competitor_market(mkt).get("country"), competitor_market(mkt).get("lang"),
            extra["provider"], block.get("market"))
    return {"competitor_discovery": block, "competitors": discovery["competitors"][:10], "saved_competitors": saved, "warnings": warnings,
            "site_id": site_id}


PREVIEW_KIND = "competitor_refresh_preview"
PREVIEW_MAX_AGE = timedelta(hours=24)


async def run_competitor_preview(ctx, site_id: int, user_id: int) -> dict:
    """Dry run of a competitor refresh: discovery runs (searches and website checks) and the plan of what applying it would change is
    returned. No competitor, observation or setting is written; only this job's own result is stored, for the owner to review."""
    warnings: list[str] = []
    discovery, searched, block, excluded, extra = await _discover_for_site(ctx, site_id, user_id, warnings)
    complete = run_complete(block.get("provider_status"))
    plan = None
    if block["status"] == "ran":
        with session_scope() as db:
            rows = list(db.scalars(select(comp_service.Competitor).where(comp_service.Competitor.site_id == site_id).order_by(comp_service.Competitor.id)))
            plan = comp_service.plan_refresh(rows, discovery, excluded, complete, searches=len(block.get("query_status") or []))
            db.rollback()
    mkt = competitor_market(extra["mkt"])
    return {"preview": True, "competitor_discovery": block, "plan": plan, "warnings": warnings, "site_id": site_id, "complete": complete,
            "discovery": {"competitors": discovery["competitors"], "market": discovery.get("market")},
            "searched": searched, "observation": {"country": mkt.get("country"), "lang": mkt.get("lang"), "provider": extra["provider"]},
            "excluded": sorted(excluded), "applied_at": None}


@router.post("/sites/{site_id}/competitors/discover", status_code=202)
async def start_competitor_refresh(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    sid, uid = site.id, user.id
    return {"job_id": jobs.start("competitor_discovery", lambda ctx: run_competitor_refresh(ctx, sid, uid), owner_id=uid, site_id=sid)}


@router.post("/sites/{site_id}/competitors/refresh/preview", status_code=202)
async def start_competitor_preview(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Start a dry run: discovery runs and proposes changes; nothing is saved until the owner applies the preview."""
    site = get_site_for(db, user, site_id)
    sid, uid = site.id, user.id
    return {"job_id": jobs.start(PREVIEW_KIND, lambda ctx: run_competitor_preview(ctx, sid, uid), owner_id=uid, site_id=sid)}


def _preview_out(j: Job) -> dict:
    res = dict(j.result or {})
    for k in ("searched", "discovery", "excluded"):  # internal: what apply needs, not what the review shows
        res.pop(k, None)
    age = utcnow() - j.created_at if j.created_at else None
    return {**_job_line(j), **res, "expired": bool(age and age > PREVIEW_MAX_AGE)}


@router.get("/sites/{site_id}/competitors/refresh/latest")
def latest_competitor_preview(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """The newest refresh preview of this project (so a review can be resumed). Read only."""
    site = get_site_for(db, user, site_id)
    j = _last_job(db, site, PREVIEW_KIND)
    return {"preview": _preview_out(j) if j is not None else None, "limit": comp_service.competitor_limit()}


class PreviewApplyIn(BaseModel):
    confirm: bool = False
    add: list[str] | None = Field(None, max_length=100)
    retire: list[str] = Field(default_factory=list, max_length=100)


@router.post("/sites/{site_id}/competitors/refresh/{job_id}/apply")
def apply_competitor_preview(site_id: int, job_id: int, body: PreviewApplyIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Apply a reviewed preview: re-verify the competitors it found, add the selected new ones and retire only the competitors the
    owner selected. Needs ``confirm: true``. Kept and manually added competitors are never retired; nothing is deleted."""
    site = get_site_for(db, user, site_id)
    if not body.confirm:
        raise HTTPException(422, "Confirm the refresh to apply it (confirm: true). Nothing was changed.")
    j = db.get(Job, job_id)
    if j is None or j.site_id != site.id or j.kind != PREVIEW_KIND:
        raise HTTPException(404, "Refresh preview not found")
    res = dict(j.result or {})
    if j.status != "completed":
        raise HTTPException(409, "This preview has not finished.")
    if res.get("applied_at"):
        raise HTTPException(409, f"This preview was already applied on {str(res['applied_at'])[:16]}. Run a new preview.")
    if j.created_at and utcnow() - j.created_at > PREVIEW_MAX_AGE:
        raise HTTPException(409, "This preview is older than 24 hours. Run a new preview so the changes reflect current search results.")
    plan = res.get("plan")
    if not plan:
        raise HTTPException(409, "Discovery did not run in this preview, so there is nothing to apply.")
    allowed_retire = {r["domain"] for r in plan.get("retire_candidates") or []}
    allowed_add = {n["domain"] for n in plan.get("new") or []}
    retire, add = set(body.retire), set(body.add) if body.add is not None else {n["domain"] for n in plan.get("new") or [] if n.get("selected")}
    if retire - allowed_retire:
        raise HTTPException(422, "Only competitors proposed for retirement in this preview can be retired: " + ", ".join(sorted(retire - allowed_retire)[:10]))
    if add - allowed_add:
        raise HTTPException(422, "Only new competitors found in this preview can be added: " + ", ".join(sorted(add - allowed_add)[:10]))
    rows = list(db.scalars(select(comp_service.Competitor).where(comp_service.Competitor.site_id == site.id)))
    limit = comp_service.competitor_limit()
    leaving = sum(1 for c in rows if c.domain in retire and comp_service._retirable(c))  # noqa: SLF001
    new_active = sum(1 for n in plan["new"] if n["domain"] in add and n.get("status_if_saved") == "active")
    active_after = sum(1 for c in rows if comp_service.is_active(c)) - leaving + new_active
    if active_after > limit:
        raise HTTPException(409, f"Applying this would make {active_after} active competitors; the limit is {limit}. Select "
                                 f"{active_after - limit} more to retire, or fewer new competitors to add.")
    excluded = comp_service.rejected_domains(db, site.id) | set(res.get("excluded") or [])  # also rejections made since the preview
    saved = comp_service.refresh_saved(db, site.id, res.get("discovery") or {"competitors": []}, excluded, complete=bool(res.get("complete")),
                                       retire=retire, add=add, user_id=user.id)
    cd, obs = res.get("competitor_discovery") or {}, res.get("observation") or {}
    observations = comp_service.record_observations(db, site.id, user.id, res.get("searched") or {}, cd.get("query_meta"), obs.get("country"),
                                                    obs.get("lang"), obs.get("provider") or "none", cd.get("market"))
    res["applied_at"] = utcnow().isoformat(timespec="seconds")
    res["applied"] = {"by": user.id, "add": sorted(add), "retire": sorted(retire), "result": saved, "observations_saved": observations}
    j.result = res
    db.commit()
    return {"applied_at": res["applied_at"], "saved_competitors": saved, "added": sorted(add), "retired": sorted(retire), "limit": limit}


class ServiceReviewIn(BaseModel):
    removed: list[str] = Field(default_factory=list, max_length=60)
    renamed: dict[str, str] = Field(default_factory=dict)
    added: list[str] = Field(default_factory=list, max_length=20)
    confirmed: bool = False


def _discovery_readiness(db, site: Site) -> dict:
    """What the website path of competitor discovery would use now: detected services (with the review), the saved market and the
    search provider. Read only; nothing is searched."""
    from ..services import service_review

    eff = service_review.effective(db, site)
    mkt = market_service.resolve(db, site, None, None, None)
    prof_row = site_profile.current(db, site.id)
    model = business_model.resolve(eff.get("business_model"), _profile_lists(prof_row.profile if prof_row else None).get("business_model_fact"))
    inp = comp_service.provisional_inputs(eff["services"], competitor_market(mkt), model=model)
    provider = (get_setting(db, "serp") or {}).get("provider", "none")
    return {"services": eff["services"], "review": eff["review"], "crawl_id": eff["crawl_id"], "pages": eff["pages"],
            "min_confidence": eff["min_confidence"], "services_used": inp["services"], "ready": inp["ready"], "missing": inp["missing"],
            "business_model": inp["business_model"], "offering_kinds": inp.get("offering_kinds"), "plans_not_searched": inp.get("plans_not_searched"),
            "notes": inp.get("notes"),
            "target_market": {"saved": bool(inp.get("country")), "country": inp.get("country"), "country_name": inp.get("country_name"),
                              "lang": mkt.get("lang"), "region": inp.get("region"), "region_name": inp.get("region_name"), "cities": inp.get("cities"),
                              "coverage": inp.get("coverage"), "service_areas": inp.get("places"), "label": inp.get("market_label")},
            "queries": comp_service.build_queries(inp) if inp["ready"] else [],
            "search_provider": {"provider": provider, "configured": provider != "none", "health": serp.health(provider) if provider != "none" else None}}


def _last_job(db, site: Site, kind: str) -> Job | None:
    return db.scalars(select(Job).where(Job.site_id == site.id, Job.kind == kind, Job.created_at >= site.created_at)
                      .order_by(Job.id.desc()).limit(1)).first()


def _job_line(j: Job | None) -> dict | None:
    if j is None:
        return None
    return {"job_id": j.id, "status": j.status, "error": (j.error or "")[:300] or None, "message": j.message,
            "created_at": j.created_at.isoformat(timespec="seconds") if j.created_at else None,
            "finished_at": j.finished_at.isoformat(timespec="seconds") if j.finished_at else None}


def search_infrastructure_status(cfg: dict) -> dict:
    """The search provider as research sees it: configured, its health in this server process, and the SearXNG engines."""
    provider = cfg.get("provider", "none")
    if provider == "none":
        return {"status": "not_configured", "provider": provider, "summary": "No search provider is configured.",
                "missing": [{"what": "Search provider", "detail": "Competitor discovery and search-result evidence need a search provider.",
                             "fix": "Set SearXNG (free, self-hosted) in Settings > Search, then check its engines.", "where": "settings"}]}
    h = serp.health(provider)
    missing = []
    if h["status"] == "cooling_down":
        missing.append({"what": "Search provider paused", "detail": h.get("paused_because"),
                        "fix": f"It is asked again in {h.get('paused_for_seconds')} s; retry after that.", "where": None})
    if h.get("blocked_engines"):
        missing.append({"what": "Blocked search engines", "detail": ", ".join(f"{n}: {h['engines'][n].get('last_reason')}" for n in h["blocked_engines"]),
                        "fix": "Run the engine check to see which engines work; enable working engines in SearXNG's settings.yml.", "where": "engines"})
    if h["status"] in ("failing", "degraded") and h.get("last_error"):
        missing.append({"what": "Recent search failures", "detail": h["last_error"], "fix": "Run the engine check, fix SearXNG, then retry.", "where": "engines"})
    if h["status"] == "degraded" and not h.get("last_error") and h.get("last_results") == 0:
        missing.append({"what": "Empty answers", "detail": "The latest search returned no usable results (not a success).",
                        "fix": "Run the engine check: the engines that answered may be blocked or failing.", "where": "engines"})
    summary = {"ok": "Searches are returning results.", "not_checked": "Not used since the server started; run the engine check to test it.",
               "degraded": "Some recent searches failed or returned nothing usable.", "failing": "Recent searches are failing.",
               "cooling_down": "Paused after a rate limit or suspension."}.get(h["status"], h["status"])
    return {"status": h["status"], "provider": provider, "label": serp.PROVIDERS.get(provider), "summary": summary,
            "url": cfg.get("searxng_url") if provider == "searxng" else None, "working_engines": h.get("working_engines") or [],
            "blocked_engines": h.get("blocked_engines") or [], "engines": h.get("engines") or {}, "last_error": h.get("last_error"),
            "last_success": h.get("last_success"), "missing": missing, "scope": h["scope"]}


@router.get("/sites/{site_id}/research-status")
def research_status(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Separate statuses for keyword research, competitor discovery and the search infrastructure: each says whether it can run,
    exactly what is missing and how to fix it. Read only: nothing is searched, fetched or saved."""
    site = get_site_for(db, user, site_id)
    prof = site_profile.current(db, site.id)
    mk = market_service.readiness(db, site, prof.profile if prof else None)
    cfg = get_setting(db, "serp")
    search = search_infrastructure_status(cfg)

    # keyword research: a crawl is required; the market, Search Console and Google Ads widen what it can measure
    kw_missing = [] if latest_crawl(db, site.id) else [{"what": "Website crawl", "detail": "Keyword research reads the website's pages.",
                                                         "fix": "Run a crawl of the website.", "where": "crawl"}]
    kw_missing += [dict(m, optional=m.get("optional", False), effect="No search volumes or local keywords until it is saved.") for m in mk["missing"]]
    if not _gsc_metrics(db, site.id):
        kw_missing.append({"what": "Search Console data (optional)", "detail": "Impressions, clicks and positions show “Not available”.",
                           "fix": "Connect and sync Search Console.", "where": "gsc", "optional": True})
    lacking = keyword_data.missing(keyword_data.use(db, user.id))
    if lacking:
        kw_missing.append({"what": "Google Ads (optional)", "detail": "Search volume, CPC and competition show “Not available”; they are never "
                           "estimated. Difficulty and intent are calculated from search-result evidence and labelled as estimates.",
                           "fix": "Optional: connect Google Ads Keyword Planner for measured volumes.", "where": "google_ads", "optional": True})
    kw_job = _last_job(db, site, KIND)
    blocking = [m for m in kw_missing if not m.get("optional")]
    kw_status = ("blocked" if any(m["what"] == "Website crawl" for m in blocking) else "limited" if blocking else
                 "failed" if kw_job is not None and kw_job.status == "failed" else "ready")
    kw = {"status": kw_status, "missing": kw_missing, "last_run": _job_line(kw_job),
          "summary": {"blocked": "Keyword research cannot run yet.",
                      "limited": "Keyword research runs, but without a confirmed target market: no search volumes and no local keywords.",
                      "failed": "The last keyword research run failed. Earlier completed results are kept.",
                      "ready": "Keyword research can run."}[kw_status],
          "metrics": {"search_volume": "Google Ads" if not lacking else "Not available (Google Ads not connected; never estimated)",
                      "difficulty": "Estimated from search-result evidence", "intent": "Estimated (rules, search results or AI)",
                      "impressions": "Search Console" if _gsc_metrics(db, site.id) else "Not available (Search Console not synced)"}}

    # competitor discovery: website services + a saved market + a working search provider
    d = _discovery_readiness(db, site)
    d_missing = [{"what": "Target market" if "market" in t.lower() else "Website services", "detail": t,
                  "fix": "Save the target market in AI Keywords > Market." if "market" in t.lower() else "Crawl the website and review the detected services.",
                  "where": "market" if "market" in t.lower() else "services"} for t in d["missing"]]
    if search["status"] == "not_configured":
        d_missing += search["missing"]
    cd_job = _last_job(db, site, "competitor_discovery")
    last = ((cd_job.result or {}).get("competitor_discovery") or {}) if cd_job is not None and cd_job.status == "completed" else {}
    outcome = last.get("outcome") or {}
    can_run = d["ready"] and search["status"] != "not_configured"
    if not can_run:
        cd_status = "blocked"
    elif cd_job is not None and (cd_job.status == "failed" or outcome.get("key") == "provider_failure"):
        cd_status = "failed"
    elif cd_job is not None and cd_job.status in ("queued", "running"):
        cd_status = "running"
    elif last and (last.get("provider_status") or {}).get("searches_failed"):
        cd_status = "partial"
    else:
        cd_status = "ready"
    active = [c for c in db.scalars(select(comp_service.Competitor).where(comp_service.Competitor.site_id == site.id)) if comp_service.is_active(c)]
    cd = {"status": cd_status, "missing": d_missing, "can_retry": can_run and cd_status != "running", "last_run": _job_line(cd_job),
          "outcome": outcome or None, "provider_status": last.get("provider_status"), "services_used": d["services_used"],
          "market": d["target_market"], "active_competitors": len(active),
          "summary": {"blocked": "Competitor discovery cannot run until the missing items are fixed.",
                      "failed": "The last discovery found no usable search results, so nothing was concluded. Saved competitors were kept.",
                      "running": "Discovery is running.",
                      "partial": "The last discovery was partial: some searches failed. Competitors found earlier were kept.",
                      "ready": "Competitor discovery can run."}[cd_status]}
    return {"site_id": site.id, "market": mk, "keyword_research": kw, "competitor_discovery": cd, "search_infrastructure": search}


@router.get("/sites/{site_id}/competitors/services")
def competitor_services(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return _discovery_readiness(db, get_site_for(db, user, site_id))


@router.put("/sites/{site_id}/competitors/services")
def save_competitor_services(site_id: int, body: ServiceReviewIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    from ..services import service_review

    site = get_site_for(db, user, site_id)
    try:
        service_review.save(db, site, body.removed, body.renamed, body.added, body.confirmed)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    return _discovery_readiness(db, site)


# ----------------------------------------------------------------------------- the research job
def _profile_lists(profile: dict | None) -> dict:
    """Verified facts and assumptions from the Business Profile, by use: services, seeds, competitors."""
    secs = (profile or {}).get("sections") or {}

    def vals(sec: str, kind: str | None = "fact") -> list[str]:
        return [str(i.get("value") or "").strip() for i in secs.get(sec) or [] if isinstance(i, dict)
                and (kind is None and i.get("kind") != "rejected" or kind == "fact" and site_profile.is_verified(i, sec) or i.get("kind") == kind)
                and str(i.get("value") or "").strip()]
    cats = [str(i.get("value") or "").strip() for i in secs.get("business") or [] if isinstance(i, dict) and i.get("kind") == "fact"
            and re.search(r"type|categor|industry", str(i.get("label") or ""), re.I) and str(i.get("value") or "").strip()]
    detected = [{"name": str(i.get("value")).strip(), "confidence": i.get("confidence") if i.get("confidence") is not None else 0.6}
                for sec in ("services", "products") for i in secs.get(sec) or [] if site_profile.is_detected(i, sec) and str(i.get("value") or "").strip()]
    return {"services": list(dict.fromkeys(vals("services") + vals("products"))), "assumed_services": vals("services", "assumption"),
            "detected_services": detected, "rejected_services": [str(i.get("value")) for sec in ("services", "products") for i in secs.get(sec) or []
                                                                 if isinstance(i, dict) and i.get("kind") == "rejected"],
            "categories": list(dict.fromkeys(cats)), "locations": vals("locations"),
            "targets": vals("keyword_targets", None), "competitors": vals("competitors", None),
            "audience": vals("audience"), "business": vals("business"), "products": vals("products"),
            "business_model_fact": next((str(i.get("value")).strip() for i in secs.get("business") or [] if isinstance(i, dict) and i.get("kind") == "fact"
                                         and re.search(r"business model", str(i.get("label") or ""), re.I) and str(i.get("value") or "").strip()), None)}
    # verified only: assumptions never steer relevance


def gsc_state(db, site: Site, user_id: int, rows: dict) -> tuple[bool, str | None]:
    """Whether Search Console data can be used for this project, and why not."""
    if rows:
        return True, None
    if not site.gsc_property:
        return False, "No Search Console property is selected for this project, so Search Console categories are not available. The rest of the research still runs."
    if not gsc.is_connected(db, user_id):
        return False, "Your account has not connected Google Search Console, so Search Console categories are not available."
    return False, "Search Console is connected but no data has been synced for this project yet."


def target_issues(db, crawl_id: int, urls: set[str]) -> dict[str, list[dict]]:
    """Technical and indexability issues on the given pages, from the latest crawl (read only)."""
    out: dict[str, list[dict]] = {}
    if not urls:
        return out
    q = select(Issue.url, Issue.rule_id, Issue.severity, Issue.category).where(Issue.crawl_id == crawl_id, Issue.category.in_(kw_strategy.TECH_CATEGORIES))
    for url, rule, sev, cat in db.execute(q):
        if url in urls:
            out.setdefault(url, []).append({"rule_id": rule, "severity": sev, "category": cat})
    return out


async def run(ctx, site_id: int, user_id: int, country: str | None = None, lang: str | None = None, exclude: list[str] | None = None,
              refresh: bool = False, use_ai: bool = True) -> dict:
    warnings: list[str] = []
    with session_scope() as db:
        user = db.get(User, user_id)
        site = get_site_for(db, user, site_id)
        domain = registrable_domain(urlsplit(site.url).hostname or "")
        site_name, site_url, home_path = site.name, site.url, site_scope.path_prefix(site.url)
        crawl = latest_crawl(db, site_id)
        if crawl is None:
            raise ValueError("No completed crawl for this website. Run a crawl first.")
        crawl_id = crawl.id
        owns = site_scope.matcher(db, site)
        scope = site_scope.describe(db, site)
        prof_row = site_profile.current(db, site_id)
        bprofile = prof_row.profile if prof_row else None
        mkt = market_service.resolve(db, site, country, lang, bprofile)
        detected, web_model = detected_offerings(db, site)
        pages = [{"url": p.url, "title": p.title, "h1": p.h1, "meta_description": p.meta_description, "text": p.text, "word_count": p.word_count}
                 for p in db.scalars(select(Page).where(Page.crawl_id == crawl.id, Page.is_html, Page.status_code == 200)
                                     .order_by(Page.pagerank.desc()).limit(600)) if owns(p.url)][:200]
        gsc_rows, shared = gsc_queries(db, site_id, owns)
        gsc_ok, gsc_reason = gsc_state(db, site, user_id, gsc_rows)
        gsc_range = gsc.date_range(db, site_id)
        whole = not site_scope.path_prefix(site.url) and not site_scope.sibling_prefixes(db, site)
        falling = declining(db, site_id, owns)
        excluded, cache = {e.lower().strip() for e in exclude or [] if e.strip()}, {}
        for j in db.scalars(select(Job).where(Job.site_id == site_id, Job.kind == KIND, Job.status == "completed", Job.created_at >= site.created_at)
                            .order_by(Job.id.desc()).limit(5)):
            old = j.result or {}
            excluded |= set(old.get("excluded", []))
            src = (old.get("data_sources") or {}).get("google_ads", {})
            same_market = src.get("location_id") in mkt["ads"]["geo_ids"] and src.get("language") == mkt["language_name"]
            if (not (cache or refresh) and old.get("schema_version") == SCHEMA_VERSION and src.get("status") == "ok" and same_market
                    and j.created_at > utcnow() - timedelta(days=7)):
                cache = {"ads": (old.get("api") or {}).get("ads", {}), "source": old["data_sources"]["google_ads"]}
        creds = keyword_data.use(db, user_id)  # this account's Google Ads credentials, for this job only
        serp_cfg = get_setting(db, "serp")
        ai_cfg = None
        if use_ai:
            try:
                ai_cfg = manager.resolve(db, user, "content_gaps")
            except Exception as exc:  # noqa: BLE001 - includes the privacy setting refusing a hosted provider
                warnings.append(f"AI unavailable: {exc}")
        else:
            warnings.append("AI was switched off for this run: nothing from the website was sent to an AI provider; labels and wording are rule-based.")
    with session_scope() as db:
        gsc_audience = gsc.audience(db, site_id, mkt["country"], whole)
    if gsc_audience.get("market_share") is not None and gsc_audience["market_share"] < 0.5:
        warnings.append(f"Search Console: only {gsc_audience['market_share']:.0%} of this property's impressions come from {mkt['country_name']} "
                        f"({gsc_audience['start']} to {gsc_audience['end']}). Check that the project's market is right; Search Console figures "
                        "include searchers in other countries.")
    loc, language = market_service.ads_location(mkt), market_service.ads_language(mkt)
    country, lang = mkt["country"], mkt["lang"]
    places = tuple(mkt["places"])
    if mkt["assumed"]:
        warnings.append(f"The project's market is not set and the website gives no evidence of it, so {mkt['country_name']} / {mkt['language_name']} "
                        "was assumed. Set the market on the Keyword Research page.")
    lists = _profile_lists(bprofile)
    detected_names = [d["name"] for d in detected if (d.get("confidence") or 0) >= 0.6 and not comp_service.is_placeholder(d["name"])]
    if bprofile is None:
        warnings.append("No Business Profile yet: services detected on the website (not verified) and page titles are used. "
                        "Build the profile and verify your services for better research.")
    elif not lists["services"] and detected_names:
        warnings.append(f"No verified services in the Business Profile: {len(detected_names)} services detected on the website (not verified) are used. "
                        "Verify them in the Business Profile.")
    own = [x for p in pages if not (comp_service.is_placeholder(p["title"]) or comp_service.is_placeholder(p["h1"]))
           for x in phrases(p["title"], domain) + phrases(p["h1"], domain) if not comp_service.is_placeholder(x)]
    service_seeds = [" ".join(s.lower().split()) for s in (lists["services"] or detected_names) if 1 <= len(s.split()) <= 6 and not comp_service.is_placeholder(s)]
    seeds = list(dict.fromkeys(service_seeds[:6] + own))[:6]
    profile = None
    has_ai = bool(ai_cfg and ai_cfg.get("provider", "none") != "none")
    if bprofile is not None:
        profile = {"source": "Business Profile", "version": prof_row.version, "services": lists["services"], "assumed_services": lists["assumed_services"]}
        targets = [" ".join(t.lower().split()) for t in lists["targets"] if 1 <= len(t.split()) <= 6]
        seeds = list(dict.fromkeys(seeds + targets))[:10]
    elif has_ai:
        ctx.update(0.05, "AI is reading the website", force=True)
        try:
            profile = await ai_json(ai_cfg, 'From these pages of a business website return {"niche": str, "services": [short service names], "audience": str, '
                                            f'"missing_topics": [str], "queries": [10 searches a customer in {mkt["label"]} would type, in {mkt["language_name"]}]}}. '
                                            "List only services the pages state.\n"
                                    + "\n".join(f"{p['url']} | {p['title']} | {p['meta_description']}" for p in pages[:40]), prompt_id="keyword_seeds")
            seeds = list(dict.fromkeys([" ".join(str(q).lower().split()) for q in profile.get("queries", [])][:10] + seeds))
            profile["source"] = "AI reading of page titles (no Business Profile)"
        except (ai.AIError, ValueError, AttributeError) as exc:
            profile = None
            warnings.append(f"AI could not read the website ({type(exc).__name__}); seeds come from your page titles.")
    elif use_ai:
        warnings.append("No AI provider: seeds come from your page titles and intent labels are rule-based.")
    seeds = seeds[:10] or [site_name.lower()]
    services = [s for s in lists["services"][:20] or detected_names[:20] or [str(s) for s in (profile or {}).get("services", []) if str(s).strip()][:20]
                or list(dict.fromkeys(own))[:15] if not comp_service.is_placeholder(s)]
    verified_services = lists["services"]

    # --- search results for the seeds (SearXNG): competitors, difficulty and intent evidence
    ctx.update(0.12, "Checking search results for your main searches", force=True)
    serp_results: dict[str, list[dict]] = {}
    serp_error = None
    for q in seeds:
        try:
            serp_results[q] = (await serp.search(serp_cfg, q, country, lang))["results"]
        except serp.SerpError as exc:
            serp_error = str(exc) or "no response"
            warnings.append(f"Search results unavailable ({serp_error}). Competitors, difficulty and result-based intent need the search provider.")
            break

    # --- competitors: searched only from the Business Profile's verified services and the project's target market
    ctx.update(0.25, "Finding and verifying competitors", force=True)
    with session_scope() as db:
        comp_excluded = excluded | comp_service.rejected_domains(db, site_id)
    discovery, d_serp, competitor_discovery = await discover_competitors(lists, mkt, bprofile is not None, domain, serp_cfg, comp_excluded, serp_results, warnings,
                                                                         detected, project=site_id, website_model=web_model)
    d_status = competitor_discovery["status"]
    competitors = discovery["competitors"][:10]

    found_kw: dict[str, dict] = {}

    def add(kw: str, source: str, page: str | None = None, rival: str | None = None) -> None:
        kw = " ".join(kw.lower().split())[:200]
        if kw:
            row = found_kw.setdefault(kw, {"sources": set(), "competitors": {}})
            row["sources"].add(source)
            if rival:
                row["competitors"][rival] = page

    for q in gsc_rows:
        add(q, "Search Console")
    for s_ in seeds:
        add(s_, "Business Profile / website seed" if s_ in service_seeds else "website / AI seed")
    verified = {c["domain"] for c in competitors}
    for q, results in {**serp_results, **d_serp}.items():
        for r in results:
            d = registrable_domain(urlsplit(r["url"]).hostname or "")
            if d in verified:
                add(q, "search results", r["url"], d)
                for p in phrases(r["title"], d):
                    add(p, "competitor page title", r["url"], d)
    ctx.update(0.4, "Collecting keyword suggestions", force=True)
    autocomplete: dict[str, dict] = {}
    for s_ in seeds[:5]:
        res = await research.suggest(s_, lang, country)
        for k in res["keywords"][:40]:
            add(k["keyword"], "autocomplete")
        for k in res["keywords"]:
            for src in k.get("sources") or []:
                autocomplete.setdefault(src, {"suggestions": 0, "errors": []})["suggestions"] += 1
        for n, m in res["errors"].items():
            v = autocomplete.setdefault(n, {"suggestions": 0, "errors": []})
            v["errors"].append(m)
            v["kind"] = (res.get("error_kinds") or {}).get(n)
        warnings += [f"{n} autocomplete: {m}" for n, m in res["errors"].items()]
    autocomplete_health = {n: {"status": research.health_status(v["suggestions"], v.get("kind") or ("error" if v["errors"] else None)),
                               "suggestions": v["suggestions"], "error": (v["errors"] or [None])[-1], "error_kind": v.get("kind"),
                               "checked_at": utcnow().isoformat(timespec="seconds")}
                           for n, v in autocomplete.items()}

    # --- Google Ads: the only source of volume, competition and bids, for the project's market
    ads: dict = dict(cache.get("ads", {}))
    ads_source = dict(cache.get("source") or {})
    ads_state = {"status": "cached" if ads else "not set up", "reason": None}
    async with httpx.AsyncClient(timeout=30, headers={"User-Agent": "Mozilla/5.0"}) as client:
        if keyword_data.missing(creds):
            ads_state["reason"] = "Google Ads is not set up. Missing: " + "; ".join(keyword_data.missing(creds)) + "."
            warnings.append(ads_state["reason"] + " Search volume, competition and bids show “Not available”.")
        elif mkt.get("market_problem"):  # also no reuse of volumes fetched earlier for a guessed country
            ads, ads_source = {}, {}
            ads_state = {"status": "no confirmed market", "reason": mkt["market_problem"]}
            warnings.append(f"Google Ads: {mkt['market_problem']} Search volume, competition and bids show “Not available”.")
        elif mkt["ads"]["problem"] and not ads:
            ads_state = {"status": "unavailable for this market", "reason": mkt["ads"]["problem"]}
            warnings.append(f"Google Ads: {mkt['ads']['problem']} Search volume, competition and bids show “Not available”.")
        elif not ads:
            ctx.update(0.5, f"Getting search volumes from Google Ads ({loc['name']}, {language['name']})", force=True)
            try:
                ads = await keyword_data.ads_ideas(client, seeds, [site_url], country, lang, geo_ids=mkt["ads"]["geo_ids"], lang_id=language["id"])
                for kw in ads:
                    add(kw, "Google Ads")
                rest = [k for k in found_kw if k not in ads][:1000]
                ads.update(await keyword_data.ads_historical(client, rest, mkt["ads"]["geo_ids"], language["id"]))
                ads_source, ads_state = keyword_data.source_line(creds, loc, language), {"status": "ok", "reason": None}
            except keyword_data.AdsError as exc:
                ads_state = {"status": "refused", "reason": exc.reason}
                warnings.append(f"Google Ads: {exc.reason}")
        else:
            ads_state["status"] = "ok"
            ads_state["reason"] = f"Google Ads data from {ads_source.get('retrieved_at', '')[:10]} reused (less than 7 days old). Tick “Refresh” to fetch again."
            for kw in ads:
                add(kw, "Google Ads")
    ads_ok = ads_state["status"] in ("ok", "cached")

    # --- relevance, labels, provisional scores (final scores after the search results for the top keywords are in)
    ctx.update(0.6, "Labelling search intent", force=True)
    def order(k: str) -> tuple:
        return (k not in gsc_rows and k not in seeds, -((ads.get(k) or {}).get("volume") or -1), -len(found_kw[k]["competitors"]))
    names = sorted(found_kw, key=order)[:600]
    cluster = {k: c["label"] for c in research.cluster_by_leader(names, places=places) for k in c["keywords"]}
    vocab = {t for x in own + seeds + services + lists["business"] + [p["title"] or "" for p in pages] + [p["h1"] or "" for p in pages]
             for t in research.content_tokens(x)}  # the verified business category counts as on-topic too
    relevance = {}
    for k in names:
        toks = research.content_tokens(k)
        relevance[k] = sum(t in vocab for t in toks) / len(toks) if toks else 0
    verdicts: dict = {}
    if has_ai and (profile or bprofile):
        context = (site_profile.for_prompt(bprofile) if bprofile else
                   f"Business (AI reading of page titles, unverified): {profile.get('niche')}. Services: {profile.get('services')}.")
        context += f"\nMarket: {mkt['label']}, language {mkt['language_name']}."
        to_label = [k for k in names if relevance[k] >= 0.34 or k in gsc_rows][:150]
        verdicts = await classify_batches(ai_cfg, context, to_label, warnings)
    titles = {p["url"]: p["title"] for p in pages}
    rows: list[dict] = []
    for m in research.map_keywords(names, pages):
        kw, info, g = m["keyword"], found_kw[m["keyword"]], gsc_rows.get(m["keyword"])
        v = verdicts.get(kw) if isinstance(verdicts.get(kw), dict) else {}
        off_topic = relevance[kw] < 0.34 or v.get("relevant") is False
        if off_topic and not g:
            continue  # not about this business and not even seen in Search Console
        ad = ads.get(kw) or {}
        rivals = {d: u for d, u in info["competitors"].items() if d in verified}
        rows.append({"keyword": kw, "cluster": cluster.get(kw), "intent": None, "local": False, "brand": _is_brand(kw, domain, site_name),
                     "intent_by": "AI" if v.get("intent") else "rules", "ai_intent": v.get("intent"), "tier": None, "off_topic": off_topic,
                     "relevance": round(relevance[kw], 2), "service_match": kw_strategy.service_match(kw, verified_services),
                     "volume": ad.get("volume"), "monthly": ad.get("monthly") or [], "competition": ad.get("competition"),
                     "competition_index": ad.get("competition_index"), "bid_low": ad.get("bid_low"), "bid_high": ad.get("bid_high"),
                     "volume_source": "Google Ads" if ad.get("volume") is not None else None,
                     "trend": keyword_data.monthly_direction(ad.get("monthly") or []), "declining": kw in falling,
                     "difficulty": None, "difficulty_detail": None, "score": 0, "why": [], "priority": "Low",
                     "target_url": (m["best_page"] or {}).get("url"), "gsc": g, "gsc_pages": shared.get(kw, []), "sources": sorted(info["sources"]),
                     "competitor_pages": rivals, "cannibalisation": [p["url"] for p in m["competing_pages"]], "action": None, "recommended_page": None})

    def label(r: dict) -> None:
        rules = research.intent_labels(r["keyword"], places)
        si = kw_strategy.serp_intent(r["keyword"], serp_results.get(r["keyword"]), places, domain)
        cls = kw_strategy.classify(r["keyword"], rules=rules, brand=r["brand"], serp=si, ai_intent=r["ai_intent"], service=r["service_match"], places=places)
        detail = kw_strategy.explain_score(r, cls, relevance=r["relevance"], gsc_connected=gsc_ok, ads_ok=ads_ok, serp_ok=bool(serp_results))
        r.update(intent=cls["base"] if not (cls["class"] == "local_commercial" and rules["intent"] == "transactional") else "transactional",
                 local=bool(rules["local"]) or cls["class"] == "local_commercial", intent_class=cls["class"], intent_label=cls["label"],
                 intent_uncertain=cls["uncertain"], intent_detail=cls, intent_by=("AI + " if r["ai_intent"] else "") + ("search results" if si else "rules"),
                 score=detail["score"], score_detail=detail, why=kw_strategy.why_lines(detail))

    for r in rows:
        label(r)
    rows.sort(key=lambda r: -r["score"])

    # --- difficulty for the top keywords: fetch their result pages so content depth is measured
    ctx.update(0.7, f"Estimating difficulty for the top {DIFFICULTY_TOP} keywords", force=True)
    top = [r for r in rows if not r["off_topic"]][:DIFFICULTY_TOP]
    fetched: dict[str, dict] = {}
    if serp_error is None and serp_cfg.get("provider", "none") != "none":
        for r in top:
            if r["keyword"] not in serp_results:
                try:
                    serp_results[r["keyword"]] = (await serp.search(serp_cfg, r["keyword"], country, lang))["results"]
                except serp.SerpError as exc:
                    warnings.append(f"Search results stopped during the difficulty check ({exc}); the rest show “Not available”.")
                    break
        urls = list(dict.fromkeys([x["url"] for r in top for x in serp_results.get(r["keyword"], [])[:5]]
                                  + [p["url"] for c in competitors for p in c["ranking_pages"][:3]]))  # competitor pages: for the comparison
        fetched = await serp.fetch_pages(urls, limit=180) if urls else {}
        for r in top:
            results = serp_results.get(r["keyword"])
            if results:
                d = serp.estimate_difficulty(r["keyword"], results[:10], {u: fetched[u] for u in (x["url"] for x in results[:5]) if u in fetched})
                r["difficulty"], r["difficulty_detail"] = d.get("score"), d
            label(r)  # now with search-result evidence for intent and the difficulty estimate in the score

    # --- keyword-to-page mapping, actions, tiers, clusters
    services_known = bool(verified_services)
    for r in rows:
        r["mapping"] = kw_strategy.map_keyword(r, r["intent_detail"], titles, home_path, services_known)
        if r["mapping"]["page"]:
            r["target_url"] = r["mapping"]["page"]
        demand = bool(r["volume"]) or bool((r["gsc"] or {}).get("impressions"))
        r["priority"] = "Low" if r["off_topic"] else _priority(r["score"], demand)
    rows.sort(key=lambda r: -r["score"])
    heads: dict[str, str] = {}
    for r in rows:
        if not r["off_topic"]:
            heads.setdefault(r["cluster"] or r["keyword"], r["keyword"])
    created: set[tuple] = set()
    for r in rows:
        g, mp = r["gsc"], r["mapping"]
        key = (r["cluster"] or r["keyword"], r["intent"])
        r["tier"] = research.tier(r["keyword"], heads.get(key[0]) == r["keyword"])
        ctr = g["clicks"] / g["impressions"] if g and g["impressions"] else None
        r["recommended_page"] = mp["page"]
        if mp["decision"] == "ignore":
            r["action"] = "Ignore (off-topic)"
        elif mp["decision"] == "consolidate":
            r["action"] = "Consolidate Pages"
        elif mp["decision"] == "improve":
            r["action"] = ("Optimize Existing Page" if g and ctr is not None and g["impressions"] >= 50 and ctr < 0.02 else
                           "Improve Existing Content" if g and 5 <= (g["position"] or 99) <= 30 else "Monitor Keyword")
        elif mp["decision"] == "create":
            if key in created:
                r["action"] = "Monitor Keyword"
                r["why"].append(f"covered by the new page for “{heads.get(key[0])}”")
                mp.update(decision="monitor", reason=f"Covered by the new page suggested for “{heads.get(key[0])}”.")
            else:
                created.add(key)
                r["action"] = "Create Blog Article" if r["intent_class"] == "informational" else "Create New Landing Page"
                r["recommended_page"] = f"New {mp['new_page_type']} for “{r['keyword']}”"
        else:
            r["action"] = "Monitor Keyword"
        r["gap"] = not r["target_url"] and not g and bool(r["competitor_pages"])
    clusters = cluster_summaries(rows)

    # --- competitors: overlapping keywords from the research, then saved for Competitor Analysis
    for c in competitors:
        c["overlapping_keywords"] = sorted(set(c["overlapping_keywords"]) | {r["keyword"] for r in rows if c["domain"] in r["competitor_pages"]})[:40]

    ctx.update(0.9, "Saving the research", force=True)
    row_by = {r["keyword"]: r for r in rows}
    with session_scope() as db:  # signals from the administrator's search & trends data sources, each labelled with its source
        external_sources = ds_service.source_summary(db)
        issues = target_issues(db, crawl_id, {r["mapping"]["page"] for r in rows if r["mapping"]["page"]})
    with session_scope() as db:
        cps = competitor_discovery.get("provider_status") or {}
        saved = comp_service.refresh_saved(db, site_id, discovery if d_status == "ran" else None, comp_excluded,
                                           complete=run_complete(cps))
        competitor_discovery["observations_saved"] = comp_service.record_observations(
            db, site_id, user_id, d_serp, competitor_discovery.get("query_meta"), competitor_market(mkt).get("country"),
            competitor_market(mkt).get("lang"), serp_cfg.get("provider", "none"), competitor_discovery.get("market"))
        recs = {"generated": 0, "note": RECOMMENDATIONS_NOTE}

    measured = [r for r in rows if r["volume"] is not None]
    insights.enrich_rows(rows, loc)
    insights.enrich_clusters(clusters, row_by)
    gaps = insights.gap_analysis(rows, competitors)
    comparison = insights.competitor_comparison(competitors, row_by, fetched, {p["url"]: p for p in pages})
    period = f"{gsc_range[0]} to {gsc_range[1]}" if gsc_range[0] else None
    with session_scope() as db:  # Google Trends (Trending Now RSS) evidence: cached per country, analysed per project; kept apart from GSC and SearXNG
        tview = trends_intel.overview(db, db.get(Site, site_id))
    for r in rows:
        r["trend_evidence"] = trends_intel.match(r["keyword"], tview["relevant"]) if tview["relevant"] else None
    trends_block = {"geo": tview["market"]["geo"], "source": trends_intel.SOURCE, "feed": tview["feed"], "relevant": tview["relevant"][:20],
                    "keywords_with_trend": sum(1 for r in rows if r["trend_evidence"]),
                    "keyword_ideas": [{"keyword": t["target_keyword"], "trend": t["term"], "why": t["why"], "opportunity": t["opportunity"]}
                                      for t in tview["relevant"] if t.get("target_keyword") and t["opportunity"] in ("improve_page", "new_content")][:10],
                    "rising": [t["term"] for t in tview["relevant"]][:10], "seasonality": "Not available: needs keyword interest history (official Trends API).",
                    "limits": trends_intel.RSS_LIMITS, "keyword_interest": tview["keyword_interest"]}
    data_sources = {"google_ads": {**ads_state, **ads_source}, "google_trends": trends.status(), "external": external_sources,
                    "autocomplete": autocomplete_health,
                    "search_results": {"provider": serp_cfg.get("provider", "none"), "error": serp_error, "searches": len(serp_results),
                                       "note": "Observed in a SearXNG search sample: not Google rankings, not traffic."},
                    "search_console_audience": gsc_audience,
                    "google_trends_rss": {"geo": tview["market"]["geo"], **tview["feed"], "relevant": len(tview["relevant"]), "source": trends_intel.SOURCE},
                    "search_console": {"available": gsc_ok, "reason": gsc_reason, "queries": len(gsc_rows),
                                       "from": str(gsc_range[0]) if gsc_range[0] else None, "to": str(gsc_range[1]) if gsc_range[1] else None},
                    "ai": {"provider": (ai_cfg or {}).get("provider"), "model": (ai_cfg or {}).get("model"), "used": has_ai,
                           "sent": ("the Business Profile summary, the market and the keyword list" if bprofile else
                                    "page URLs, titles and meta descriptions, the market and the keyword list") if has_ai else None},
                    "business_profile": {"version": prof_row.version if prof_row else None, "verified_services": len(verified_services),
                                         "assumed_services": len(lists["assumed_services"])},
                    "generated_at": utcnow().isoformat(timespec="seconds")}
    report = {"schema_version": SCHEMA_VERSION, "site_url": site_url, "keywords": rows, "clusters": clusters, "competitors": competitors,
              "gaps": gaps, "competitor_comparison": comparison, "competitor_page_groups": insights.group_by_competitor(comparison), "location": loc, "language": language, "profile": profile, "services": services,
              "market": {k: mkt[k] for k in ("country", "lang", "country_name", "language_name", "country_source", "lang_source", "assumed", "location",
                                             "places", "label")},
              "scope": scope, "data_sources": data_sources, "trends": trends_block, "stats": insights.key_stats(rows, competitors, gaps),
              "provenance": insights.provenance(data_sources, loc, language, gsc_range),
              "intent_classes": {k: {"label": v["label"], "explain": v["explain"]} for k, v in kw_strategy.INTENT_CLASSES.items()},
              "score_note": kw_strategy.SCORE_NOTE,
              "opportunities": kw_strategy.categories(rows, gsc_ok, gsc_reason),
              "strategy": kw_strategy.build_plan(rows, issues_by_url=issues, gsc_connected=gsc_ok, period=period)}
    report["competitor_discovery"] = report.get("competitor_discovery") or competitor_discovery
    report["stat_states"] = insights.stat_states(report)
    ctx.update(0.95, "Writing the executive summary", force=True)
    report["executive_summary"] = await insights.generate_summary(ai_cfg if has_ai else None, report, _summary_ai)
    return {**report, "keywords": rows, "clusters": clusters, "competitors": competitors,
            "directories": discovery["sources"], "unverified_competitors": len(discovery["unverified"]), "saved_competitors": saved,
            "competitor_discovery": competitor_discovery,
            "recommendations": recs, "seeds": seeds, "services": services, "warnings": list(dict.fromkeys(warnings)), "country": country, "lang": lang,
            "excluded": sorted(excluded),
            "summary": {"keywords": len([r for r in rows if not r["off_topic"]]), "off_topic": sum(r["off_topic"] for r in rows),
                        "with_volume": len(measured), "total_volume": sum(r["volume"] for r in measured) if measured else None,
                        "high_priority": sum(r["priority"] == "High" for r in rows), "clusters": len(clusters), "competitors": len(competitors),
                        "gaps": len(gaps)},
            "api": {"ads": {k: v for k, v in ads.items() if k in row_by}}}


@router.post("/sites/{site_id}/keyword-research", status_code=202)
async def start(site_id: int, body: StartIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    sid, uid = get_site_for(db, user, site_id).id, user.id
    return {"job_id": jobs.start(KIND, lambda ctx: run(ctx, sid, uid, body.country, body.lang, body.exclude, body.refresh, body.use_ai),
                                 owner_id=uid, site_id=sid)}


@router.get("/sites/{site_id}/keyword-research")
def history(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    site = get_site_for(db, user, site_id)
    sid = site.id
    q = select(Job).where(Job.site_id == sid, Job.kind == KIND, Job.created_at >= site.created_at).order_by(Job.id.desc()).limit(20)
    return [{"id": j.id, "status": j.status, "progress": j.progress, "message": j.message, "error": j.error,
             "created_at": j.created_at.isoformat()} for j in db.scalars(q)]


def _fmt(v) -> object:
    return "Not available" if v is None else v


@router.get("/sites/{site_id}/keyword-research/{job_id}/export")
def export(site_id: int, job_id: int, format: Literal["csv", "xlsx"] = "xlsx", user: User = Depends(current_user), db: Session = Depends(get_db)):
    site = get_site_for(db, user, site_id)
    sid = site.id
    job = db.get(Job, job_id)
    if job is None or job.site_id != sid or job.kind != KIND or job.status != "completed" or job.created_at < site.created_at:
        raise HTTPException(404, "Report not found")
    rep = job.result or {}
    src = (rep.get("data_sources") or {}).get("google_ads") or {}
    kws = [{"keyword": r["keyword"], "priority": r.get("priority"), "opportunity_score": r.get("score"), "type": ", ".join(r.get("types") or [r.get("tier") or ""]),
            "intent": r.get("intent"), "country": r.get("country") or "US", "location": r.get("location_name") or (rep.get("location") or {}).get("short") or "",
            "local": r.get("local"), "average_monthly_searches": _fmt(r.get("volume")),
            "monthly_history": "; ".join(f"{m.get('year')}-{m.get('month')}: {_fmt(m.get('searches'))}" for m in r.get("monthly") or []) or "Not available",
            "trend_score_google_trends": _fmt(r.get("trend_score")),
            "impressions": _fmt((r.get("gsc") or {}).get("impressions")), "clicks": _fmt((r.get("gsc") or {}).get("clicks")),
            "ctr": _fmt(r.get("ctr")), "average_position": _fmt((r.get("gsc") or {}).get("position")), "competition": _fmt(r.get("competition")),
            "competition_index": _fmt(r.get("competition_index")), "top_of_page_bid_low": _fmt(r.get("bid_low")),
            "top_of_page_bid_high": _fmt(r.get("bid_high", r.get("cpc"))), "difficulty_estimate": _fmt(r.get("difficulty")),
            "trend": _fmt(r.get("trend")), "cluster": r.get("cluster"), "action": r.get("action"), "your_page": r.get("target_url") or "",
            "recommended_page": r.get("recommended_page") or "", "off_topic": r.get("off_topic", False), "sources": ", ".join(r.get("sources", []))}
           for r in rep.get("keywords", [])]
    if format == "csv":
        return download(to_csv(kws), f"keyword-research-{job_id}.csv", "text/csv")
    clusters = [{"topic": c["label"], "keywords": c["size"], "total_monthly_searches": _fmt(c["total_volume"]),
                 "measured_for": f"{c['volume_measured_for']} of {c['size']}", "main_intent": c["main_intent"], "matching_page": c["matching_page"] or "",
                 "search_console_impressions": c["impressions"], "recommended_action": c["action"], "priority": c["priority"]} for c in rep.get("clusters", [])]
    comps = [{"name": c["name"], "website": c["website"], "type": c["type"], "location": c["location"], "services_in_common": ", ".join(c["services_in_common"]),
              "why": c["why"], "overlapping_keywords": ", ".join(c["overlapping_keywords"][:20]),
              "searches_seen": f"{c['visibility']['searches_seen']} of {c['visibility']['searches_checked']}",
              "average_position": _fmt(c["visibility"]["average_position"]), "visibility_source": c["visibility"]["source"]}
             for c in rep.get("competitors", []) if "visibility" in c]  # version-1 reports listed unverified domains: not exported as competitors
    sources = [{"item": "Search volume, competition, top-of-page bids", "source": src.get("name") or "Google Ads API",
                "status": src.get("status"), "location": src.get("location") or (rep.get("location") or {}).get("name") or "",
                "language": src.get("language") or (rep.get("language") or {}).get("name") or "",
                "retrieved": src.get("retrieved_at") or "", "note": src.get("reason") or ""},
               {"item": "Keyword difficulty", "source": "Estimate from search-result composition", "status": "estimate", "location": "", "language": "",
                "retrieved": "", "note": "No backlink data. Not comparable to Ahrefs or Semrush difficulty."},
               {"item": "Competitor visibility", "source": "SearXNG search sample", "status": "observed", "location": "", "language": "", "retrieved": "",
                "note": "Positions in a sample of searches. Not traffic."}]
    if rep.get("provenance"):
        sources = [{"metric": x["metric"], "provider": x["provider"], "kind": x["kind"], "retrieved": x.get("retrieved_at") or "",
                    "location": x.get("location") or "", "language": x.get("language") or "", "date_range": x.get("date_range") or "",
                    "limitation": x.get("limitation") or "", "note": x.get("note") or ""} for x in rep["provenance"]]
    gaps = [{"keyword": g["keyword"], "gap": g["type"], "detail": g["detail"], "recommended_action": g["action"], "priority": g["priority"],
             "your_page": g["our_page"] or "", "your_position": _fmt(g["our_position"]), "competitors": ", ".join(g["competitors"]),
             "evidence": g["evidence"]} for g in rep.get("gaps", [])]
    pages_cmp = [{"competitor": x["competitor"], "page": x["page"], "position_observed": x["position"], "keyword": x["keyword"], "topic": x["topic"],
                  "intent": _fmt(x["intent"]), "their_words": _fmt(x["coverage"]["words"]), "their_headings": _fmt(x["coverage"]["headings"]),
                  "your_page": x["our_page"] or "", "your_words": _fmt(x["our_words"]), "content_gap": x["content_gap"],
                  "recommended_action": x["action"], "evidence": x["evidence"]} for x in rep.get("competitor_comparison", [])]
    return download(to_xlsx({"Keywords": kws, "Topics": clusters, "Gaps": gaps, "Competitors": comps, "Competitor pages": pages_cmp, "Sources": sources}), f"keyword-research-{job_id}.xlsx",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@router.post("/sites/{site_id}/keyword-research/{job_id}/summary")
async def regenerate_summary(site_id: int, job_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Write the executive summary again from the stored research data (no new data is fetched)."""
    site = get_site_for(db, user, site_id)
    sid = site.id
    job = db.get(Job, job_id)
    if job is None or job.site_id != sid or job.kind != KIND or job.status != "completed" or job.created_at < site.created_at:
        raise HTTPException(404, "Report not found")
    rep = dict(job.result or {})
    if rep.get("schema_version") != SCHEMA_VERSION:
        raise HTTPException(409, "This report was made by an older version. Run the research again.")
    if "gaps" not in rep:  # reports made before gap analysis existed
        rep["gaps"] = insights.gap_analysis(rep.get("keywords", []), rep.get("competitors", []))
    rep["stats"] = rep.get("stats") or insights.key_stats(rep.get("keywords", []), rep.get("competitors", []), rep["gaps"])
    try:
        cfg = manager.resolve(db, user, "content_gaps")
    except Exception:  # noqa: BLE001 - rule-based summary instead
        cfg = None
    rep["executive_summary"] = await insights.generate_summary(cfg, rep, _summary_ai)
    job.result = rep
    db.commit()
    return rep["executive_summary"]


@router.get("/keyword-research/providers")
async def providers(user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    """Which keyword data providers this account can use, for Settings. Never returns secrets."""
    creds = keyword_data.use(db, user.id)
    lacking = keyword_data.missing(creds)
    ads = {"name": "Google Ads Keyword Planner", "provides": "Monthly searches, 12-month history, competition, top-of-page bids",
           "optional": True, "status": "not_configured" if lacking else "configured",
           "detail": ("Missing: " + "; ".join(lacking)) if lacking else
                     ("Service account " + (keyword_data.service_account_info(creds["service_account_file"]).get("client_email") or "(key file problem)")
                      if creds["auth"] == "service_account" else "Google sign-in") + ". Use “Test with real data” on AI Keyword Research to check access."}
    t = trends.status()
    serp_cfg = get_setting(db, "serp")
    provider = serp_cfg.get("provider", "none")
    if provider == "searxng":
        url = serp_cfg.get("searxng_url") or ""
        search = {"status": "available" if url and await _searxng_ok(url) else "unavailable",
                  "detail": f"SearXNG at {url}" if url else "No SearXNG URL saved"}
    else:
        search = {"status": "configured" if provider != "none" else "not_configured", "detail": provider}
    try:
        cfg = manager.resolve(db, user, "content_gaps") or {}
        ai_state = {"status": "configured" if cfg.get("provider", "none") != "none" else "not_configured",
                    "detail": f"{cfg.get('provider')} {cfg.get('model') or ''}".strip()}
    except Exception as exc:  # noqa: BLE001
        ai_state = {"status": "not_configured", "detail": str(exc)}
    return [
        {"name": "Google Search Console", "provides": "Your impressions, clicks, CTR, positions", "optional": True,
         "status": "configured" if gsc.is_connected(db, user.id) else "not_configured", "detail": "Connect it in the Search Console section."},
        ads,
        {"name": t["provider"], "provides": "Relative interest 0-100 (not search volume)", "optional": True, "status": t["status"],
         "detail": t["reason"], "link": t["apply_url"]},
        {"name": "Search results (SERP)", "provides": "Competitors, ranking pages, SEO difficulty", "optional": True, **search,
         "health": serp.health(provider) if provider != "none" else None},
        {"name": "Website crawler", "provides": "Your pages, titles, headings, content", "optional": False, "status": "available", "detail": "Built in."},
        {"name": "AI provider", "provides": "Business profile, intent labels, clustering help, executive summary", "optional": True, **ai_state},
    ]


@router.put("/sites/{site_id}/keyword-research/schedule")
def schedule(site_id: int, body: ScheduleIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    sid = get_site_for(db, user, site_id).id
    value = {"v": 2, "days": body.days, "country": body.country, "lang": body.lang,
             "next": (utcnow() + timedelta(days=body.days)).isoformat()}
    set_private(db, f"kwr:{sid}", value)
    db.commit()
    return value


class CompetitorScheduleIn(BaseModel):
    days: int = Field(ge=0, le=90)  # 0 turns the schedule off


@router.get("/sites/{site_id}/competitors/schedule")
def competitor_schedule(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return get_private(db, f"cir:{get_site_for(db, user, site_id).id}") or {"days": 0, "next": None}


@router.put("/sites/{site_id}/competitors/schedule")
def set_competitor_schedule(site_id: int, body: CompetitorScheduleIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Re-run competitor discovery every ``days`` days (new competitors, ranking changes and new gaps are compared with the previous
    run). It searches and reads competitor websites only; nothing on your website is changed."""
    sid = get_site_for(db, user, site_id).id
    value = {"days": body.days, "next": (utcnow() + timedelta(days=body.days)).isoformat() if body.days else None}
    set_private(db, f"cir:{sid}", value)
    db.commit()
    return value


def start_due() -> None:
    with session_scope() as db:
        due = []
        comp_due = []
        for site in db.scalars(select(Site)):
            cs = get_private(db, f"cir:{site.id}")
            if cs.get("days") and cs.get("next") and cs["next"] <= utcnow().isoformat():
                set_private(db, f"cir:{site.id}", cs | {"next": (utcnow() + timedelta(days=cs["days"])).isoformat()})
                comp_due.append((site.id, site.owner_id))
            s = get_private(db, f"kwr:{site.id}")
            if s.get("days") and s["next"] <= utcnow().isoformat():
                set_private(db, f"kwr:{site.id}", s | {"next": (utcnow() + timedelta(days=s["days"])).isoformat()})
                # schedules saved before markets existed stored the old fixed defaults, not a choice: use the project's market
                due.append((site.id, site.owner_id, s.get("country") if s.get("v") == 2 else None, s.get("lang") if s.get("v") == 2 else None))
    for sid, uid, country, lang in due:
        jobs.start(KIND, lambda ctx, a=(sid, uid, country, lang): run(ctx, *a), owner_id=uid, site_id=sid)
    for sid, uid in comp_due:
        jobs.start("competitor_discovery", lambda ctx, a=(sid, uid): run_competitor_refresh(ctx, *a), owner_id=uid, site_id=sid)


async def schedule_loop() -> None:
    while True:
        try:
            start_due()
        except Exception:  # noqa: BLE001 - retried next hour
            log.exception("scheduled research failed")
        await asyncio.sleep(3600)


async def _searxng_ok(url: str) -> bool:
    """A real test search, given as long as a real search may take (SEARXNG_TIMEOUT), so a slow instance is not called unavailable."""
    try:
        async with httpx.AsyncClient(timeout=serp.search_timeout()) as client:
            r = await client.get(f"{url.rstrip('/')}/search", params={"q": "test", "format": "json"})
            return r.status_code == 200
    except httpx.HTTPError:
        return False


@router.get("/sites/{site_id}/keyword-research/status")
async def setup_status(site_id: int, test: bool = False, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Legacy flat keys (kept for older screens) plus ``providers``: each provider's tested state. ``test=true`` also runs a live
    check of the free autocomplete sources with a neutral query."""
    from ..services import readiness

    site = get_site_for(db, user, site_id)
    sid = site.id
    creds = keyword_data.use(db, user.id)
    lacking = keyword_data.missing(creds)
    if lacking:
        ads = "Missing: " + "; ".join(lacking)
    elif creds["auth"] == "service_account":
        info = keyword_data.service_account_info(creds["service_account_file"])
        ads = (f"Connected with service account {info['client_email']} (use “Test with real data” to check what Google returns)" if info["valid"]
               else f"Service account problem: {info['problem']}")
    else:
        ads = "Connected (use “Test with real data” to check what Google returns)"
    try:
        cfg = manager.resolve(db, user, "content_gaps") or {}
        has_ai = "Configured" if cfg.get("provider", "none") != "none" else "Not set: AI Providers"
    except Exception as exc:  # noqa: BLE001
        has_ai = str(exc)
    serp_cfg = get_setting(db, "serp")
    provider = serp_cfg.get("provider", "none")
    search = provider if provider != "none" else "Not set: Settings"
    items = await readiness.providers(db, site, user, live=test, persist=test)
    if test:
        db.commit()  # keep the live check results (a newer success replaces an older failure in later views)
    if provider == "searxng":
        url = serp_cfg.get("searxng_url") or ""
        st = next((i for i in items if i["key"] == "search"), {})
        search = (f"searxng at {url}" if st.get("state") == "available" else
                  f"Not responding: SearXNG at {url or '(no URL)'}. Restart it, then check again." if st.get("state") == "failed" else
                  f"Temporarily unavailable: SearXNG at {url} returned no results. {st.get('detail', '')}")
    return {"Completed crawl": "Yes" if latest_crawl(db, sid) else "No: run a crawl",
            "Search Console data": "Yes" if _gsc_metrics(db, sid) else "No: sync or import",
            "Search provider": search, "AI provider": has_ai, "Google Ads": ads,
            "providers": items, "readiness": readiness.summary(items)}


# ----------------------------------------------------------------------------- the project's market (country, language, location)
class LocationIn(BaseModel):
    id: int
    name: str = Field(max_length=200)
    canonical_name: str | None = Field(None, max_length=300)
    type: str | None = Field(None, max_length=40)


class CompetitorAreaIn(BaseModel):
    country: str | None = Field(None, pattern="^[a-zA-Z]{2}$")
    areas: list[str] = Field(default_factory=list, max_length=20)
    region: str | None = Field(None, max_length=80)
    cities: list[str] | None = Field(None, max_length=10)
    coverage: str | None = Field(None, max_length=20)


class AddressesIn(BaseModel):
    registered: str | None = Field(None, max_length=300)
    physical: str | None = Field(None, max_length=300)


class MarketIn(BaseModel):
    country: str | None = Field(None, pattern="^[a-zA-Z]{2}$")
    lang: str | None = Field(None, pattern="^[a-zA-Z]{2}$")
    location: LocationIn | None = None
    areas: list[str] | None = Field(None, max_length=20)  # target cities / regions / service areas; None keeps the saved ones
    competitor: CompetitorAreaIn | None = None  # where to look for competitors when it differs from the target market
    region: str | None = Field(None, max_length=80)  # state / region (code or name); None keeps the saved one, "" clears it
    cities: list[str] | None = Field(None, max_length=10)
    coverage: str | None = Field(None, max_length=20)  # city | city_surrounding | state | country | custom
    addresses: AddressesIn | None = None  # the owner's registered / physical address (kept apart from the target market)


def _market_out(db: Session, site: Site) -> dict:
    prof = site_profile.current(db, site.id)
    p = prof.profile if prof else None
    m = market_service.resolve(db, site, profile=p)
    return {"market": {k: v for k, v in m.items() if k != "saved"}, "saved": m["saved"], "derived": market_service.derive(db, site, p),
            "page_languages": market_service.language_counts(db, site), "locations": market_service.location_summary(db, site, p),
            **market_service.options()}


@router.get("/sites/{site_id}/market")
def get_market(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return _market_out(db, get_site_for(db, user, site_id))


@router.put("/sites/{site_id}/market")
def put_market(site_id: int, body: MarketIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Save this project's market. A location is only accepted with Google's location ID (from the lookup below)."""
    site = get_site_for(db, user, site_id)
    try:
        market_service.save(db, site, body.country, body.lang, body.location.model_dump() if body.location else None, areas=body.areas,
                            competitor=body.competitor.model_dump() if body.competitor else None,
                            place={"region": body.region, "cities": body.cities, "coverage": body.coverage},
                            addresses=body.addresses.model_dump(exclude_unset=True) if body.addresses else None)
    except market_service.MarketError as exc:
        raise HTTPException(422, str(exc)) from None
    db.commit()
    return _market_out(db, site)


@router.get("/market/options")
def market_options(country: str | None = None, region: str | None = None, user: User = Depends(current_user)) -> dict:
    """Dropdown values: countries, the country's states / regions, the region's major cities (suggestions) and coverage choices.
    Typed cities and regions are accepted too."""
    from ..services import geo_data
    return geo_data.options(country, region)


@router.get("/sites/{site_id}/market/locations")
async def market_locations(site_id: int, q: str, country: str | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Google's own location lookup (Google Ads), so a saved location always has Google's location ID. Needs Google Ads access."""
    site = get_site_for(db, user, site_id)
    name = q.strip()[:100]
    if len(name) < 2:
        raise HTTPException(422, "Type at least two letters of a place name.")
    m = market_service.resolve(db, site, country=country)
    creds = keyword_data.use(db, user.id)
    if keyword_data.missing(creds):
        return {"available": False, "reason": "The location lookup uses Google Ads, which is not set up. Missing: " + "; ".join(keyword_data.missing(creds)) + ".",
                "locations": []}
    async with httpx.AsyncClient(timeout=20) as client:
        try:
            found = await keyword_data.suggest_location(client, name, m["country"].upper(), m["lang"])
        except keyword_data.AdsError as exc:
            return {"available": False, "reason": exc.reason, "locations": []}
    return {"available": True, "locations": [f for f in found if f.get("id")][:10]}


# ----------------------------------------------------------------------------- strategy and data sources
@router.get("/sites/{site_id}/seo-strategy")
def seo_strategy(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """The ranked plan and keyword opportunity categories from the latest keyword research. Read only: nothing is applied or published."""
    site = get_site_for(db, user, site_id)
    sid = site.id
    job = db.scalars(select(Job).where(Job.site_id == sid, Job.kind == KIND, Job.status == "completed", Job.created_at >= site.created_at)
                     .order_by(Job.id.desc()).limit(1)).first()
    if job is None:
        return {"available": False, "reason": "No keyword research yet. Run it on the Keyword Research page."}
    rep = job.result or {}
    if "strategy" not in rep:
        return {"available": False, "job_id": job.id, "created_at": job.created_at.isoformat(),
                "reason": "The latest keyword research was made before the strategy engine existed. Run keyword research again to build the plan."}
    return {"available": True, "job_id": job.id, "created_at": job.created_at.isoformat(), "market": rep.get("market"), "scope": rep.get("scope"),
            "strategy": rep["strategy"], "opportunities": rep.get("opportunities") or {}, "intent_classes": rep.get("intent_classes"),
            "score_note": rep.get("score_note"), "data_sources": rep.get("data_sources"), "warnings": rep.get("warnings") or [],
            "applies_changes": False, "note": "Suggestions only. Nothing here changes your website; every change needs your approval elsewhere."}


@router.get("/sites/{site_id}/data-sources")
def data_sources(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Which data the research can use for this project, and when each was last updated. Never returns a secret."""
    site = get_site_for(db, user, site_id)

    def last_job(kind: str):
        return db.scalars(select(Job).where(Job.site_id == site.id, Job.kind == kind, Job.status == "completed", Job.created_at >= site.created_at)
                          .order_by(Job.id.desc()).limit(1)).first()

    lo, hi = gsc.date_range(db, site.id)
    connected = gsc.is_connected(db, user.id)
    sync = last_job("gsc_sync")
    if hi:
        g_status, g_reason = "available", None
    elif not site.gsc_property:
        g_status, g_reason = "not set", "No Search Console property is selected for this project."
    elif not connected:
        g_status, g_reason = "not connected", "Your account has not connected Google Search Console."
    else:
        g_status, g_reason = "no data", "Connected, but no data has been synced for this project yet."
    serp_cfg = get_setting(db, "serp")
    provider = serp_cfg.get("provider", "none")
    creds = keyword_data.use(db, user.id)
    lacking = keyword_data.missing(creds)
    prof = site_profile.current(db, site.id)
    mkt = market_service.resolve(db, site, profile=prof.profile if prof else None)
    t = trends.status()
    crawl = latest_crawl(db, site.id)
    kw = last_job(KIND)
    try:
        cfg = manager.resolve(db, user, "content_gaps") or {}
        ai_state = {"status": "available" if cfg.get("provider", "none") != "none" else "not set", "provider": cfg.get("provider"), "model": cfg.get("model")}
    except Exception as exc:  # noqa: BLE001 - e.g. the privacy setting refuses hosted providers
        ai_state = {"status": "unavailable", "reason": str(exc)[:300]}
    return {
        "search_console": {"status": g_status, "reason": g_reason, "property": site.gsc_property, "account_connected": connected,
                           "data_from": str(lo) if lo else None, "data_to": str(hi) if hi else None,
                           "last_sync": sync.created_at.isoformat() if sync else None,
                           "note": "Each QRM account connects one Google account; each project chooses its own property."},
        "searxng": {"status": "configured" if provider == "searxng" and serp_cfg.get("searxng_url") else
                    ("configured" if provider != "none" else "not set"), "provider": provider,
                    "note": "Results are observed in a SearXNG sample: not Google rankings and not traffic."},
        "google_ads": {"status": "not set" if lacking else ("no confirmed market" if mkt.get("market_problem") else
                                                             "unavailable for this market" if mkt["ads"]["problem"] else "configured"),
                       "reason": ("Missing: " + "; ".join(lacking)) if lacking else (mkt.get("market_problem") or mkt["ads"]["problem"]),
                       "market": mkt["label"],
                       "language": mkt["language_name"], "last_used": kw.created_at.isoformat() if kw else None},
        "google_trends": {"status": t["status"], "reason": t.get("reason"), "provider": t["provider"], "last_success": t.get("last_success_at")},
        "crawl": {"status": "available" if crawl else "not run", "last": (crawl.finished_at or crawl.created_at).isoformat() if crawl else None},
        "business_profile": {"status": "available" if prof else "not built", "version": prof.version if prof else None,
                             "built_at": prof.created_at.isoformat() if prof else None},
        "ai": ai_state,
        "keyword_research": {"last_run": kw.created_at.isoformat() if kw else None},
        "search_console_audience": gsc.audience(db, site.id, mkt["country"], not site_scope.path_prefix(site.url) and not site_scope.sibling_prefixes(db, site)),
        "market": {k: mkt[k] for k in ("label", "country", "lang", "country_name", "language_name", "country_source", "lang_source", "assumed")},
    }
