"""Google Trends intelligence per project: live Trending Now RSS per country, cached, deduplicated and checked for business relevance.

Source: Google's public Trending Now RSS feed (https://trends.google.com/trending/rss?geo=XX), fetched and parsed by the existing
Google Trends data-source provider. The feed lists what is trending in a country right now, with an approximate traffic bucket
(for example "200+"), a publication time and a few news links. It is NOT a keyword interest history, NOT search volume and does not
cover arbitrary keywords. Keyword interest over time needs the official Google Trends API (closed alpha, by application); without it
that data stays "Not available" - nothing is estimated or scraped from undocumented endpoints here.

Storage (no migration):
* trend items: ``data_source_items`` rows with ``source_key = "google_trends_rss:<GEO>"`` (one row per trend; seen again -> updated,
  never duplicated);
* feed state per country: setting ``trends_feed:<GEO>`` (last success, last error, failures, next refresh);
* schedule: setting ``trends_intel`` (refresh minutes, AI analysis on/off, AI candidates per run);
* analysis per project: setting ``trends_analysis:<site_id>`` (each trend checked once per project).

Pages never fetch the feed: dashboards read the cache. The background loop refreshes due countries and analyses only new trends.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..datasources.base import SourceError, classify
from ..datasources.google_trends import GoogleTrends
from ..db import session_scope
from ..models import DataSourceItem, Page, Setting, Site, User, utcnow
from ..text import content_tokens, stem
from . import market as market_service
from . import site_profile, site_scope

log = logging.getLogger(__name__)

SOURCE = "Google Trends - Trending Now RSS (public feed)"
FEED_URL = "https://trends.google.com/trending/rss"
DEFAULTS = {"rss_minutes": 30, "ai_analysis": True, "ai_candidates": 15}
MIN_FORCE_MINUTES = 5          # a manual refresh never hits the feed more often than this
MAX_BACKOFF_MINUTES = 360      # failures back off exponentially up to 6 hours
ACTIVE_HOURS = 48              # a trend counts as "current" while the feed listed it in the last 48 hours
RETENTION_DAYS = 30
MAX_ANALYSED = 600             # analysed trends kept per project (oldest dropped)
GEO_ALIASES = {"UK": "GB"}
RSS_LIMITS = ("Trending Now RSS lists what is trending in a country right now (usually 10-20 searches per refresh), with an approximate "
              "traffic bucket. It is not search volume, has no history and does not cover arbitrary keywords.")
INTEREST_NA = ("Keyword interest over time: Not available. It needs the official Google Trends API, which is a closed alpha "
               "(apply at https://developers.google.com/search/apis/trends). No estimate is shown instead.")
# words too general to make a trend relevant on their own
GENERIC = {stem(w) for w in ("best", "near", "new", "top", "free", "online", "news", "today", "live", "update", "official", "service", "services",
                             "company", "price", "cost", "review", "reviews", "guide", "help", "home", "page", "world", "people", "day", "time",
                             "year", "week", "game", "video", "watch", "how", "what", "when", "why", "where", "vs", "local", "business",
                             "explain", "key", "clear", "look", "get", "make", "say", "said", "show", "first", "last", "big", "good", "right",
                             "back", "take", "know", "need", "want", "use", "work", "end", "start", "open", "find", "report", "latest", "full",
                             "inside", "share", "best", "real", "plan", "team", "call", "visit", "email", "contact", "about", "more")}
_locks: dict[str, asyncio.Lock] = {}
_provider = GoogleTrends()


# ============================================================================ settings and feed state
def settings(db: Session) -> dict:
    row = db.get(Setting, "trends_intel")
    v = dict(DEFAULTS)
    if row and isinstance(row.value, dict):
        v.update({k: row.value[k] for k in DEFAULTS if k in row.value})
    return v


def save_settings(db: Session, body: dict) -> dict:
    v = settings(db)
    if "rss_minutes" in body:
        v["rss_minutes"] = max(15, min(1440, int(body["rss_minutes"])))
    if "ai_analysis" in body:
        v["ai_analysis"] = bool(body["ai_analysis"])
    if "ai_candidates" in body:
        v["ai_candidates"] = max(1, min(30, int(body["ai_candidates"])))
    _put(db, "trends_intel", v)
    return v


def _put(db: Session, key: str, value: dict) -> None:
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value))
    else:
        row.value = value
    db.flush()


def norm_geo(code: str | None) -> str:
    g = (code or "US").strip().upper()
    return GEO_ALIASES.get(g, g)


def feed_key(geo: str) -> str:
    return f"google_trends_rss:{norm_geo(geo)}"


def feed_state(db: Session, geo: str) -> dict:
    row = db.get(Setting, "trends_feed:" + norm_geo(geo))
    return dict(row.value) if row and isinstance(row.value, dict) else {}


def geo_for(db: Session, site: Site) -> dict:
    """The project's country for the feed, from its market (saved market, Business Profile or website evidence)."""
    prof = site_profile.current(db, site.id)
    m = market_service.resolve(db, site, profile=prof.profile if prof else None)
    return {"geo": norm_geo(m["country"]), "country": m["country_name"], "language": m["lang"], "source": m["country_source"], "assumed": m["assumed"]}


def is_due(db: Session, geo: str, now: datetime | None = None) -> bool:
    st = feed_state(db, geo)
    nxt = st.get("next_refresh_at")
    return not nxt or datetime.fromisoformat(nxt) <= (now or utcnow())


# ============================================================================ fetching and storing (deduplicated)
def store(db: Session, geo: str, items: list) -> dict:
    """One row per trend and country. A trend seen again is updated (traffic bucket, last seen, news) instead of stored twice."""
    key, now = feed_key(geo), utcnow()
    existing = {(r.term.lower(), r.observed_at): r for r in db.scalars(select(DataSourceItem).where(DataSourceItem.source_key == key))}
    new, seen = 0, 0
    for i in items:
        r = existing.get((i.term.lower(), i.observed_at))
        raw = {**(i.raw or {}), "first_seen": now.isoformat(timespec="seconds"), "last_seen": now.isoformat(timespec="seconds"), "source": SOURCE}
        if r is None:
            db.add(DataSourceItem(source_key=key, provider="google_trends", metric="trending_search", term=i.term, value=i.value, value_label=i.value_label,
                                  unit=i.unit, geo=norm_geo(geo), language=i.language, observed_at=i.observed_at, fetched_at=now, url=i.url, raw=raw))
            new += 1
        else:
            r.value, r.value_label, r.url = i.value, i.value_label, i.url
            r.raw = {**raw, "first_seen": (r.raw or {}).get("first_seen") or raw["first_seen"]}
            r.fetched_at = now
            seen += 1
    db.flush()
    db.execute(delete(DataSourceItem).where(DataSourceItem.source_key == key, DataSourceItem.fetched_at < now - timedelta(days=RETENTION_DAYS)))
    return {"new": new, "seen_again": seen}


async def refresh(geo: str, *, force: bool = False) -> dict:
    """Fetch the feed for one country when it is due (or forced, at most every few minutes). Failures are recorded with back-off."""
    geo = norm_geo(geo)
    lock = _locks.setdefault(geo, asyncio.Lock())
    if lock.locked():
        return {"geo": geo, "skipped": "A refresh for this country is already running."}
    async with lock:
        with session_scope() as db:
            st, conf = feed_state(db, geo), settings(db)
            last = st.get("last_attempt_at")
            if force and last and datetime.fromisoformat(last) > utcnow() - timedelta(minutes=MIN_FORCE_MINUTES):
                return {"geo": geo, "skipped": f"Refreshed less than {MIN_FORCE_MINUTES} minutes ago: using the cached data."}
            if not force and not is_due(db, geo):
                return {"geo": geo, "skipped": "Not due yet."}
        cfg = {"method": "rss", "country": geo, "language": None, "rss_url": FEED_URL}
        now = utcnow()
        try:
            items = _provider.normalize(await _provider.fetch(cfg, {}), cfg)
            with session_scope() as db:
                res = store(db, geo, items)
                st = {**feed_state(db, geo), "last_attempt_at": now.isoformat(timespec="seconds"), "last_success_at": now.isoformat(timespec="seconds"),
                      "last_error": None, "last_error_kind": None, "failures": 0, "items": len(items), **res, "url": _provider.rss_url(cfg),
                      "next_refresh_at": (now + timedelta(minutes=conf["rss_minutes"])).isoformat(timespec="seconds")}
                _put(db, "trends_feed:" + geo, st)
            return {"geo": geo, "ok": True, "fetched": len(items), **res}
        except Exception as exc:  # noqa: BLE001 - a feed failure is recorded and retried later, never raised into a page
            msg = str(exc) if isinstance(exc, SourceError) else f"{type(exc).__name__}: the feed could not be read."
            with session_scope() as db:
                st = feed_state(db, geo)
                fails = int(st.get("failures") or 0) + 1
                wait = min(MAX_BACKOFF_MINUTES, conf["rss_minutes"] * 2 ** min(fails, 6))
                _put(db, "trends_feed:" + geo, {**st, "last_attempt_at": now.isoformat(timespec="seconds"), "last_error": msg[:300], "last_error_kind": classify(exc), "failures": fails,
                                                "next_refresh_at": (now + timedelta(minutes=wait)).isoformat(timespec="seconds")})
            return {"geo": geo, "ok": False, "error": msg[:300]}


def current_items(db: Session, geo: str, hours: int = ACTIVE_HOURS) -> list[dict]:
    since = utcnow() - timedelta(hours=hours)
    rows = db.scalars(select(DataSourceItem).where(DataSourceItem.source_key == feed_key(geo), DataSourceItem.fetched_at >= since)).all()
    out = [{"term": r.term, "geo": r.geo, "traffic": r.value_label, "traffic_lower_bound": r.value, "published": r.observed_at.isoformat() if r.observed_at else None,
            "first_seen": (r.raw or {}).get("first_seen"), "last_seen": (r.raw or {}).get("last_seen"), "news": (r.raw or {}).get("news") or [],
            "source": SOURCE} for r in rows]
    out.sort(key=lambda t: (t["published"] or "", t["traffic_lower_bound"] or 0), reverse=True)
    return out


# ============================================================================ relevance to one project
def _stems(text: str) -> set[str]:
    return {stem(t) for t in content_tokens(text or "") if len(t) > 2}


def vocabulary(db: Session, site: Site) -> dict:
    """What the business is about, from its own evidence: verified services, keywords, page titles and Search Console queries."""
    from . import growth_strategy  # local: growth_strategy imports this module
    from .competitors import latest_crawl
    owns = site_scope.matcher(db, site)
    prof = site_profile.current(db, site.id)
    secs = ((prof.profile if prof else None) or {}).get("sections") or {}
    services = [str(i.get("value")).strip() for s in ("services", "products") for i in secs.get(s) or []
                if isinstance(i, dict) and i.get("kind") == "fact" and str(i.get("value") or "").strip()]
    crawl = latest_crawl(db, site.id)
    pages = [] if crawl is None else [(p.url, p.title or "", p.h1 or "") for p in db.execute(
        select(Page.url, Page.title, Page.h1).where(Page.crawl_id == crawl.id, Page.is_html.is_(True), Page.indexable.is_(True)).limit(400)) if owns(p.url)]
    s2 = growth_strategy.stage2(db, site)
    keywords = [r["keyword"] for r in (s2.get("report") or {}).get("keywords") or [] if not r.get("off_topic")][:300] if s2["available"] else []
    from .growth_plan import gsc_rows
    _, _, rows = gsc_rows(db, site.id)
    demand: Counter = Counter()
    for r in rows:
        if r["page"] is None or owns(r["page"]):
            demand[r["query"]] += r["impressions"]
    queries = [q for q, _ in demand.most_common(200)]
    brand = _stems(site.name) | _stems((site.domain or "").split(".")[0])
    m = geo_for(db, site)
    places = set()
    for p in market_service.resolve(db, site, profile=prof.profile if prof else None)["places"]:
        places |= _stems(p)
    core: dict[str, str] = {}
    for label, texts in (("verified service", services), ("keyword research", keywords), ("Search Console query", queries),
                         ("page title", [t for _, t, _ in pages] + [h for _, _, h in pages])):
        for t in texts:
            for s in _stems(t) - GENERIC - brand - places:
                core.setdefault(s, f"{label}: “{t}”")
    return {"stems": core, "services": services, "pages": pages, "keywords": keywords, "queries": queries, "market": m,
            "basis": {"services": len(services), "keywords": len(keywords), "queries": len(queries), "pages": len(pages)}}


def rule_match(trend: dict, vocab: dict) -> dict:
    """Deterministic first pass: words of the trend (and its news headlines) that the business also uses. Popularity plays no part."""
    title = _stems(trend["term"]) - GENERIC
    news = set().union(*[_stems(n.get("title") or "") for n in trend.get("news") or []]) - GENERIC if trend.get("news") else set()
    hits_t = sorted(s for s in title if s in vocab["stems"])
    hits_n = sorted(s for s in news - title if s in vocab["stems"])
    share = len(hits_t) / len(title) if title else 0.0
    level = "high" if share >= 0.5 and hits_t else "medium" if hits_t else "low" if len(hits_n) >= 3 else "none"
    return {"level": level, "title_words": hits_t, "news_words": hits_n[:6], "evidence": [vocab["stems"][s] for s in (hits_t + hits_n)[:5]]}


def _record(t: dict, rm: dict, now: str) -> dict:
    return {"term": t["term"], "geo": t["geo"], "traffic": t["traffic"], "published": t["published"], "news": t["news"][:3], "first_seen": t.get("first_seen"),
            "analysed_at": now, "method": "rules", "rule_level": rm["level"], "relevant": rm["level"] in ("high", "medium"),
            "relevance": rm["level"], "why": ("Shares words with " + "; ".join(rm["evidence"][:3]) + ".") if rm["evidence"] else
            "No overlap with the business's services, keywords, pages or Search Console queries.",
            "related_service": None, "page": None, "opportunity": "monitor" if rm["level"] in ("high", "medium") else "none",
            "target_keyword": None, "priority": "low", "confidence": "low", "evidence": rm["evidence"],
            "note": "Word match only (not checked by AI)." if rm["level"] != "none" else None}


def _state(db: Session, site: Site) -> dict:
    row = db.get(Setting, f"trends_analysis:{site.id}")
    st = dict(row.value) if row and isinstance(row.value, dict) else {}
    if st.get("site_created_at") != site.created_at.isoformat():  # a deleted project's analysis never reaches a new one with the same id
        st = {}
    return st


# ============================================================================ AI relevance check
AI_ENUM = {"opportunity": ("improve_page", "new_content", "monitor", "none"), "priority": ("high", "medium", "low"), "confidence": ("high", "medium", "low")}


def ai_prompt(cands: list[dict], vocab: dict, site: Site) -> str:
    facts = {"business": site.name, "country": vocab["market"]["country"], "verified_services": vocab["services"][:20],
             "top_keywords": vocab["keywords"][:25], "top_search_console_queries": vocab["queries"][:25],
             "pages": [{"url": u, "title": t} for u, t, _ in vocab["pages"][:40]]}
    trends = [{"term": c["term"], "traffic_bucket": c["traffic"], "news_headlines": [n.get("title") for n in c["news"][:3]]} for c in cands]
    return ("You are an SEO strategist. Decide which Google trending searches matter to THIS business. Business relevance matters more than "
            "popularity: a trend with high traffic but no link to the services is not relevant. Use only the facts given; do not invent services, "
            "numbers, search volumes or history (the feed only says the search is trending now, with an approximate traffic bucket).\n"
            "For each trend reply with: term (exactly as given), relevant (true/false), why (one sentence, citing the matching service, keyword, "
            "query or page), related_service (from verified_services or null), page_url (one of the given page URLs to improve, or null), "
            "opportunity (improve_page | new_content | monitor | none), target_keyword (a search phrase to target, or null), "
            "priority (high | medium | low), confidence (high | medium | low).\n"
            'Reply with one JSON object only: {"trends": [ ... ]}\n'
            f"FACTS: {json.dumps(facts, ensure_ascii=False)}\nTRENDS: {json.dumps(trends, ensure_ascii=False)}")


def validate_ai(parsed: Any, cands: list[dict], vocab: dict) -> tuple[dict[str, dict], int, bool]:
    """Keep only answers about the given trends, with known enums, a page of this project and no numbers that are not in the facts."""
    from ..keywords.insights import _numbers
    ok = isinstance(parsed, dict) and isinstance(parsed.get("trends"), list)
    by_term = {c["term"].lower(): c for c in cands}
    pages = {u for u, _, _ in vocab["pages"]}
    known = _numbers(json.dumps([c["term"] for c in cands] + vocab["services"] + vocab["keywords"][:25] + vocab["queries"][:25], ensure_ascii=False))
    out, dropped = {}, 0
    for a in parsed.get("trends") or [] if ok else []:
        if not isinstance(a, dict) or str(a.get("term", "")).lower() not in by_term:
            dropped += 1
            continue
        why = " ".join(str(a.get("why") or "").split())[:300]
        if not why or not (_numbers(why) <= known):
            dropped += 1
            continue
        rec = {"relevant": bool(a.get("relevant")), "why": why,
               "related_service": a.get("related_service") if a.get("related_service") in vocab["services"] else None,
               "page": a.get("page_url") if a.get("page_url") in pages else None,
               "target_keyword": " ".join(str(a.get("target_keyword") or "").split())[:80] or None}
        for f, allowed in AI_ENUM.items():
            v = str(a.get(f) or "").lower()
            rec[f] = v if v in allowed else ("none" if f == "opportunity" else "low")
        if rec["target_keyword"] and not (_numbers(rec["target_keyword"]) <= known):
            rec["target_keyword"] = None
        if not rec["relevant"]:
            rec.update(opportunity="none", priority="low")
        out[str(a["term"]).lower()] = rec
    return out, dropped, ok


async def _ai_check(db: Session, site: Site, cands: list[dict], vocab: dict) -> tuple[dict[str, dict], dict]:
    from ..ai_providers import manager
    from ..ai_providers import runs as ai_runs
    from ..ai_providers.errors import AIConfigError, AIError
    from ..integrations import ai
    user = db.get(User, site.owner_id)
    try:
        cfg = manager.resolve(db, user, "trends_analysis")
    except AIConfigError as exc:  # no provider, or privacy settings forbid sending website data: word match only
        return {}, {"used": False, "reason": str(exc)}
    ai_runs.labelled(cfg, "trend_relevance")
    ai_runs.last_run.set(None)
    try:
        answer = await ai.complete(cfg, ai_prompt(cands, vocab, site), max_tokens=2500)
    except AIError as exc:
        return {}, {"used": False, "reason": f"The AI provider failed: {exc}"}
    run = ai_runs.last_run.get() or {}
    out, dropped, ok = validate_ai(ai_runs.json_object(answer), cands, vocab)
    ai_runs.annotate(run.get("run_uid"), {"schema_valid": ok, "no_unsupported_claims": dropped == 0})
    return out, {"used": ok, "provider": run.get("provider") or cfg.get("provider"), "model": run.get("model") or cfg.get("model"),
                 "prompt_version": run.get("prompt_version") or ai_runs.prompt_version("trend_relevance"), "run_uid": run.get("run_uid"),
                 "dropped": dropped, "reason": None if ok else "The AI reply was not in the expected format; word matching was used."}


async def analyse(site_id: int, *, use_ai: bool | None = None) -> dict:
    """Check every trend of the project's country that this project has not seen yet. Each trend is analysed once per project; the AI is
    asked only about trends that share words with the business (at most ``ai_candidates`` per run)."""
    with session_scope() as db:
        site = db.get(Site, site_id)
        if site is None:
            return {"ok": False, "error": "Project not found."}
        conf = settings(db)
        vocab = vocabulary(db, site)
        geo = vocab["market"]["geo"]
        st = _state(db, site)
        done = st.get("analysed") or {}
        if st.get("geo") and st["geo"] != geo:
            done = {}  # the project's market changed: trends of the old country no longer apply
        fresh = [t for t in current_items(db, geo) if f"{geo}|{t['term'].lower()}" not in done]
    now = utcnow().isoformat(timespec="seconds")
    recs = {t["term"].lower(): _record(t, rule_match(t, vocab), now) for t in fresh}
    # the AI sees only trends whose title shares business words (or whose headlines share several): no call for unrelated trends
    cands = [t for t in fresh if recs[t["term"].lower()]["rule_level"] != "none"][: conf["ai_candidates"]]
    ai_meta: dict = {"used": False, "reason": "No new trend shares words with the business: no AI call needed." if fresh else "No new trends."}
    if cands and (conf["ai_analysis"] if use_ai is None else use_ai):
        with session_scope() as db:
            site = db.get(Site, site_id)
            answers, ai_meta = await _ai_check(db, site, cands, vocab)
        for term, a in answers.items():
            recs[term].update(a, method="ai", note=None, evidence=recs[term]["evidence"])
    elif cands:
        ai_meta = {"used": False, "reason": "AI analysis is switched off in the Trends settings: word matching only."}
    with session_scope() as db:
        site = db.get(Site, site_id)
        st = _state(db, site)
        analysed = {} if st.get("geo") not in (None, geo) else dict(st.get("analysed") or {})
        for term, r in recs.items():
            analysed[f"{geo}|{term}"] = r
        if len(analysed) > MAX_ANALYSED:
            analysed = dict(sorted(analysed.items(), key=lambda kv: kv[1]["analysed_at"])[-MAX_ANALYSED:])
        _put(db, f"trends_analysis:{site.id}", {"site_created_at": site.created_at.isoformat(), "geo": geo, "analysed": analysed,
                                                 "last_run_at": now, "last_ai": ai_meta, "basis": vocab["basis"]})
    return {"ok": True, "geo": geo, "new_trends": len(fresh), "candidates": len(cands), "relevant": sum(r["relevant"] for r in recs.values()), "ai": ai_meta}


def relevant(db: Session, site: Site, hours: int = 24 * 14) -> list[dict]:
    """Relevant trends of this project from the cache (never fetches). Ordered by business relevance, then priority, then traffic."""
    st = _state(db, site)
    since = (utcnow() - timedelta(hours=hours)).isoformat()
    rank = {"high": 0, "medium": 1, "low": 2, "none": 3}
    out = [r for r in (st.get("analysed") or {}).values() if r["relevant"] and (r.get("first_seen") or r["analysed_at"]) >= since]
    out.sort(key=lambda r: (r["method"] != "ai", rank.get(r["relevance"] if r["method"] == "rules" else r["priority"], 3), rank.get(r["confidence"], 3),
                            -(_traffic(r["traffic"]) or 0)))
    return out


def _traffic(label: str | None) -> float | None:
    from ..datasources.google_trends import _approx
    return _approx(label)


def overview(db: Session, site: Site) -> dict:
    """Everything the Trends section shows, from the cache."""
    m = geo_for(db, site)
    fs, st, conf = feed_state(db, m["geo"]), _state(db, site), settings(db)
    latest = current_items(db, m["geo"])
    analysed = st.get("analysed") or {}
    for t in latest:
        a = analysed.get(f"{m['geo']}|{t['term'].lower()}")
        t["relevant"] = a["relevant"] if a else None
    return {"market": m, "source": SOURCE, "feed": {"url": fs.get("url") or f"{FEED_URL}?geo={m['geo']}", "last_success_at": fs.get("last_success_at"),
                                                     "last_attempt_at": fs.get("last_attempt_at"), "last_error": fs.get("last_error"),
                                                     "next_refresh_at": fs.get("next_refresh_at"), "failures": fs.get("failures") or 0,
                                                     "status": "error" if fs.get("last_error") else "available" if fs.get("last_success_at") else "not_fetched"},
            "settings": conf, "latest": latest[:30], "relevant": relevant(db, site)[:20], "last_analysis_at": st.get("last_run_at"), "ai": st.get("last_ai"),
            "analysis_basis": st.get("basis"), "limits": RSS_LIMITS, "keyword_interest": {"available": False, "reason": INTEREST_NA}}


# ============================================================================ evidence for Stage 2 and Stage 3
def match(text: str, trends: list[dict]) -> dict | None:
    """The relevant trend that shares at least two words (or one word that is most of a short phrase) with a keyword or topic."""
    words = _stems(text) - GENERIC
    if not words:
        return None
    for t in trends:
        tw = (_stems(t["term"]) | _stems(t.get("target_keyword") or "")) - GENERIC
        hit = words & tw
        if len(hit) >= 2 or (hit and len(hit) / len(words) >= 0.5):
            return evidence(t)
    return None


def evidence(t: dict) -> dict:
    return {"term": t["term"], "geo": t["geo"], "traffic": t["traffic"], "published": t["published"], "relevance": t["relevance"] if t["method"] == "rules" else t["priority"],
            "confidence": t["confidence"], "why": t["why"], "method": "AI check" if t["method"] == "ai" else "word match", "source": SOURCE}


# ============================================================================ background loop
def active_geos(db: Session) -> list[str]:
    return sorted({geo_for(db, s)["geo"] for s in db.scalars(select(Site))})


async def run_due() -> list[dict]:
    with session_scope() as db:
        geos = [g for g in active_geos(db) if is_due(db, g)]
    out = []
    for g in geos:
        res = await refresh(g)
        out.append(res)
        if res.get("ok"):  # only trends a project has not seen are analysed, so this is cheap when nothing is new
            with session_scope() as db:
                ids = [s.id for s in db.scalars(select(Site)) if geo_for(db, s)["geo"] == g]
            for sid in ids:
                try:
                    out.append({"site_id": sid, **await analyse(sid)})
                except Exception:  # noqa: BLE001 - one project's problem must not stop the others
                    log.exception("trend analysis failed for project %s", sid)
    return out


async def schedule_loop(interval_s: float = 60.0) -> None:
    await asyncio.sleep(20)
    while True:
        try:
            await run_due()
        except Exception:  # noqa: BLE001 - the scheduler must survive transient errors
            log.exception("trends scheduler tick failed")
        await asyncio.sleep(interval_s)
