"""Per-provider readiness for keyword research: configured is not the same as working.

States:
- ``available``: tested and returned data (a live check now, or the last run returned data and nothing failed since);
- ``configured``: set up but not tested yet (no run has used it);
- ``temporarily_unavailable``: answers, but returned nothing usable (e.g. a search engine behind a CAPTCHA, a timeout);
- ``failed``: the last check or run returned an error;
- ``not_configured``: not set up;
- ``stale``: worked, but the data is old.

Only ``available`` counts as ready. Every entry says when it was last checked, when it last succeeded and when data was last
retrieved, plus an action to fix it. Secrets are never included. Live checks only call the project's own SearXNG instance
(a neutral test query) unless ``live`` is requested, which also tests the free autocomplete endpoints with a neutral query.
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime, timedelta

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..datasources.base import describe_failure
from ..models import AiRun, GscRow, Job, Site, User, utcnow

GSC_STALE_DAYS = 10  # Search Console data lags 2-3 days; more than this means syncing has stopped
CRAWL_STALE_DAYS = 30
AUTOCOMPLETE = {"google": "Google autocomplete", "bing": "Bing autocomplete", "duckduckgo": "DuckDuckGo autocomplete"}
TEST_QUERY = "weather"  # neutral: never project content
CHECKS_KEY = "provider_checks"  # the last user-requested live checks (global: these are properties of the backend's network)


def _iso(dt) -> str | None:
    return dt.isoformat(timespec="seconds") if dt else None


def entry(key: str, name: str, state: str, detail: str, *, last_check=None, last_success=None, last_data_at=None, error=None,
          action=None, required: bool = False) -> dict:
    return {"key": key, "name": name, "state": state, "ready": state == "available", "detail": detail, "last_check": last_check,
            "last_success": last_success, "last_data_at": last_data_at, "error": error, "action": action, "required": required}


async def searxng_ping(url: str, client: httpx.AsyncClient | None = None) -> dict:
    """Is the SearXNG process up? Its /healthz answers "OK" without searching (no engine is asked). {reachable, http_status, ms, error}."""
    from ..serp.analyzer import CONNECT_TIMEOUT

    own = client is None
    client = client or httpx.AsyncClient(timeout=httpx.Timeout(CONNECT_TIMEOUT))  # liveness only: stays fast
    t0 = asyncio.get_running_loop().time()
    try:
        r = await client.get(f"{url.rstrip('/')}/healthz")
        ms = round((asyncio.get_running_loop().time() - t0) * 1000)
        ok = r.status_code == 200 and r.text.strip().upper().startswith("OK")
        return {"reachable": ok, "http_status": r.status_code, "ms": ms,
                "error": None if ok else f"/healthz answered HTTP {r.status_code} (is this a SearXNG instance?)"}
    except httpx.HTTPError as exc:
        return {"reachable": False, "http_status": None, "ms": None, "error": f"{type(exc).__name__}: {str(exc)[:160] or 'no answer'}"}
    finally:
        if own:
            await client.aclose()


async def searxng_health(url: str, client: httpx.AsyncClient | None = None) -> dict:
    """Liveness (/healthz) and a real JSON test search. status: ok | engines_blocked | empty | json_disabled | error | unreachable."""
    if not url:
        return {"status": "not_configured", "ping": None, "search": None, "detail": "No SearXNG URL is configured."}
    ping = await searxng_ping(url, client)
    if not ping["reachable"]:
        return {"status": "unreachable", "ping": ping, "search": None,
                "detail": f"SearXNG at {url} is not answering ({ping['error']}). Start it, then check again."}
    chk = await searxng_check(url, client)
    if chk["status"] == "ok":
        status, detail = "ok", f"SearXNG answered a test search with {chk['results']} results."
    elif chk["status"] == "empty":
        status = "engines_blocked" if chk["unresponsive"] else "empty"
        detail = ("SearXNG is running but its engines did not answer: " + "; ".join(chk["unresponsive"][:4])) if chk["unresponsive"] \
            else "SearXNG is running but the test search returned no results."
    elif chk["error"] == "HTTP 403":
        status, detail = "json_disabled", "SearXNG refused the JSON format (HTTP 403): add json to search.formats in its settings.yml."
    else:
        status, detail = "error", f"SearXNG is running but the test search failed ({chk['error']})."
    return {"status": status, "ping": ping, "search": chk, "detail": detail}


async def searxng_check(url: str, client: httpx.AsyncClient | None = None) -> dict:
    """A real query against the project's SearXNG: {status: ok|empty|error, results, unresponsive: [engine: reason], error}.
    Waits as long as a real search may (SEARXNG_TIMEOUT), so a slow but working instance is not reported as failing."""
    from ..serp.analyzer import search_timeout

    own = client is None
    client = client or httpx.AsyncClient(timeout=search_timeout())
    try:
        r = await client.get(f"{url.rstrip('/')}/search", params={"q": TEST_QUERY, "format": "json"})
        if r.status_code != 200:
            return {"status": "error", "results": 0, "unresponsive": [], "error": f"HTTP {r.status_code}"}
        try:
            data = r.json()
        except ValueError:
            return {"status": "error", "results": 0, "unresponsive": [], "error": "The answer was not JSON (is the json format enabled in SearXNG settings?)"}
        res = len(data.get("results") or [])
        unresp = [f"{e[0]}: {e[1]}" for e in data.get("unresponsive_engines") or [] if isinstance(e, list | tuple) and len(e) >= 2]
        return {"status": "ok" if res else "empty", "results": res, "unresponsive": unresp, "error": None}
    except httpx.HTTPError as exc:
        return {"status": "error", "results": 0, "unresponsive": [], "error": type(exc).__name__}
    finally:
        if own:
            await client.aclose()


async def autocomplete_check(client: httpx.AsyncClient | None = None) -> dict[str, dict]:
    """A real request per autocomplete source with a neutral query. Ignores the failure cool-down (this is the retry)."""
    from ..keywords import research

    own = client is None
    client = client or httpx.AsyncClient(timeout=research.client_timeout(), headers={"User-Agent": "Mozilla/5.0 (compatible; QRMSEOPlatform)"})
    out: dict[str, dict] = {}

    async def one(src: str) -> None:
        try:
            got = await research._FETCHERS[src](client, TEST_QUERY, "en", "us")
            out[src] = {"status": research.health_status(len(got), None), "suggestions": len(got), "error": None, "error_kind": None}
            research._cooldown.pop(src, None)
        except Exception as exc:  # noqa: BLE001 - one failing source must not hide the others
            kind, msg = research.failure(exc)
            out[src] = {"status": research.health_status(0, kind), "suggestions": 0, "error": msg, "error_kind": kind}
    try:
        await asyncio.gather(*(one(s) for s in AUTOCOMPLETE if s in research._FETCHERS))
    finally:
        if own:
            await client.aclose()
    return out


async def trends_check(config: dict | None = None) -> dict:
    """A real GET of the Trending Now RSS feed, validated as XML/RSS. Read-only: nothing is stored (stored data is refreshed
    only by a successful sync). {status: ok|failed, items, error, error_kind, url}."""
    from ..datasources.base import classify
    from ..datasources.google_trends import GoogleTrends

    gt = GoogleTrends()
    cfg = {"method": "rss", "country": (config or {}).get("country") or "US", "language": (config or {}).get("language") or None,
           "rss_url": (config or {}).get("rss_url") or None}
    try:
        items = gt.normalize(await gt.fetch(cfg, {}), cfg)
    except Exception as exc:  # noqa: BLE001 - reported as a status
        return {"status": "failed", "items": 0, "error": str(exc)[:300], "error_kind": classify(exc), "url": gt.rss_url(cfg)}
    if not items:
        return {"status": "failed", "items": 0, "error": "The feed was valid RSS but listed no trends.", "error_kind": "empty_response", "url": gt.rss_url(cfg)}
    return {"status": "ok", "items": len(items), "error": None, "error_kind": None, "url": gt.rss_url(cfg)}


def trends_events(db: Session) -> dict:
    """The most recent success and failure of the Google Trends feed, from the data source and the per-country feed refresher."""
    from ..models import DataSource, DataSourceItem, Setting

    def ts(v):
        if not v:
            return None
        try:
            return v if not isinstance(v, str) else datetime.fromisoformat(v)
        except ValueError:
            return None
    oks, fails = [], []
    ds = db.scalar(select(DataSource).where(DataSource.key == "google_trends"))
    if ds is not None:
        if ds.last_success_at:
            oks.append(ds.last_success_at)
        ls = ds.last_sync or {}
        if ls and not ls.get("ok") and ts(ls.get("at")):
            fails.append((ts(ls.get("at")), ls.get("error") or ds.last_error, ls.get("kind")))
    for row in db.scalars(select(Setting).where(Setting.key.like("trends_feed:%"))):
        st = row.value if isinstance(row.value, dict) else {}
        if ts(st.get("last_success_at")):
            oks.append(ts(st["last_success_at"]))
        if st.get("last_error") and ts(st.get("last_attempt_at")):
            fails.append((ts(st["last_attempt_at"]), st["last_error"], st.get("last_error_kind")))
    chk = (db.get(Setting, CHECKS_KEY).value or {}).get("trends") if db.get(Setting, CHECKS_KEY) else None
    if isinstance(chk, dict) and ts(chk.get("checked_at")):
        if chk.get("status") == "ok":
            oks.append(ts(chk["checked_at"]))
        else:
            fails.append((ts(chk["checked_at"]), chk.get("error"), chk.get("error_kind")))
    cached = db.scalar(select(func.count()).select_from(DataSourceItem).where(DataSourceItem.source_key.like("google_trends%"))) or 0
    last_ok = max(oks) if oks else None
    last_fail = max(fails, key=lambda f: f[0]) if fails else None
    return {"last_ok": last_ok, "last_fail": last_fail, "cached": cached}


def dependency_check() -> dict:
    """The Python environment of the process this runs in (inside the backend: the interpreter actually serving requests, not
    whichever Python runs a diagnostic script), checked with requests' own compatibility rule (the source of RequestsDependencyWarning)."""
    import sys
    from importlib import metadata

    def ver(name: str) -> str | None:
        try:
            return metadata.version(name)
        except metadata.PackageNotFoundError:
            return None
    pkgs = {n: ver(n) for n in ("requests", "urllib3", "chardet", "charset-normalizer", "httpx", "reportlab")}
    problems: list[str] = []
    try:
        import requests
        import urllib3
    except Exception as exc:  # noqa: BLE001 - a broken install is reported, not raised
        problems.append(f"requests could not be imported ({type(exc).__name__}).")
    else:
        try:
            requests.check_compatibility(urllib3.__version__, pkgs["chardet"], pkgs["charset-normalizer"])
        except (AssertionError, ValueError):
            problems.append(f"requests {pkgs['requests']} does not support the installed urllib3 {pkgs['urllib3']} / chardet {pkgs['chardet']} / "
                            f"charset-normalizer {pkgs['charset-normalizer']} (its own compatibility check rejects them).")
    return {"ok": not problems, "problems": problems, "packages": pkgs, "virtualenv": sys.prefix != sys.base_prefix,
            "python": ".".join(map(str, sys.version_info[:3])), "executable": sys.executable, "pid": os.getpid()}


def _last_research(db: Session, site: Site) -> Job | None:
    return db.scalar(select(Job).where(Job.site_id == site.id, Job.kind == "keyword_research", Job.status == "completed",
                                       Job.created_at >= site.created_at).order_by(Job.id.desc()))


async def providers(db: Session, site: Site, user: User, *, live: bool = False, searxng=None, autocomplete=None, trends_live=None,
                    deps=None, persist: bool = False) -> list[dict]:
    """``live`` runs real checks; ``persist`` (set by the "Test now" endpoint, never by read-only diagnostics) saves their results so
    the next normal view shows the newer of the last live check and the last research run instead of an older failure."""
    from ..ai_providers import manager
    from ..api.deps import latest_crawl
    from ..integrations import keyword_data, trends
    from .settings_store import get_setting

    searxng = searxng or searxng_check
    autocomplete = autocomplete or autocomplete_check
    trends_live = trends_live or trends_check
    deps = deps or dependency_check
    from .settings_store import get_setting as _get
    from .settings_store import set_setting as _set
    saved = _get(db, CHECKS_KEY)
    checks: dict = {}
    now = utcnow()
    stamp = _iso(now)
    out: list[dict] = []
    last = _last_research(db, site)
    ds = ((last.result or {}).get("data_sources") or {}) if last else {}
    last_at = _iso(last.finished_at or last.created_at) if last else None

    # crawl
    crawl = latest_crawl(db, site.id)
    if crawl is None:
        out.append(entry("crawl", "Completed crawl", "not_configured", "No completed crawl of this project.", action="Run a crawl.", required=True))
    else:
        done = crawl.finished_at or crawl.created_at
        stale = done < now - timedelta(days=CRAWL_STALE_DAYS)
        out.append(entry("crawl", "Completed crawl", "stale" if stale else "available",
                         f"Crawl #{crawl.id}: {crawl.pages_crawled or 0} pages" + (f", more than {CRAWL_STALE_DAYS} days old." if stale else "."),
                         last_check=stamp, last_success=_iso(done), last_data_at=_iso(done), action="Run a new crawl." if stale else None, required=True))
    # Search Console
    hi = db.scalar(select(func.max(GscRow.day)).where(GscRow.site_id == site.id))
    sync = db.scalar(select(Job).where(Job.site_id == site.id, Job.kind == "gsc_sync").order_by(Job.id.desc()))
    sync_ok = db.scalar(select(Job).where(Job.site_id == site.id, Job.kind == "gsc_sync", Job.status == "completed").order_by(Job.id.desc()))
    if not site.gsc_property:
        out.append(entry("gsc", "Google Search Console", "not_configured", "No Search Console property is selected for this project.",
                         action="Connect Google and choose the property in Integrations."))
    elif hi is None:
        state = "failed" if sync and sync.status == "failed" else "configured"
        out.append(entry("gsc", "Google Search Console", state, "Property selected, but no data has been synced.",
                         last_check=_iso(sync.created_at) if sync else None, error=(sync.error if sync and sync.status == "failed" else None),
                         action="Sync Search Console."))
    else:
        age = (now.date() - hi).days
        failed_since = sync is not None and sync.status == "failed" and (sync_ok is None or sync.id > sync_ok.id)
        state = "failed" if failed_since else ("stale" if age > GSC_STALE_DAYS else "available")
        out.append(entry("gsc", "Google Search Console", state, f"Data up to {hi.isoformat()} ({age} days ago).",
                         last_check=_iso(sync.created_at) if sync else None, last_success=_iso(sync_ok.finished_at or sync_ok.created_at) if sync_ok else None,
                         last_data_at=hi.isoformat(), error=(sync.error if failed_since else None),
                         action=("Reconnect Google (the grant may have expired) and sync again." if state != "available" else None)))
    # SearXNG / search provider
    serp_cfg = get_setting(db, "serp")
    provider = serp_cfg.get("provider", "none")
    sr = ds.get("search_results") or {}
    if provider == "none":
        out.append(entry("search", "Search results (SearXNG)", "not_configured", "No search provider is configured.", action="Settings > Search provider."))
    elif provider == "searxng":
        url = serp_cfg.get("searxng_url") or ""
        chk = await searxng(url) if url else {"status": "error", "results": 0, "unresponsive": [], "error": "no URL"}
        if chk["status"] == "ok":
            state, detail = "available", f"SearXNG answered the test search with {chk['results']} results."
        elif chk["status"] == "empty":
            state = "temporarily_unavailable"
            detail = "SearXNG is running but returned no results" + (": " + "; ".join(chk["unresponsive"][:4]) if chk["unresponsive"] else ".")
        else:
            state, detail = "failed", f"SearXNG at {url or '(no URL)'} did not answer ({chk['error']})."
        out.append(entry("search", "Search results (SearXNG)", state, detail, last_check=stamp,
                         last_success=stamp if state == "available" else (last_at if sr.get("searches") and not sr.get("error") else None),
                         last_data_at=last_at if sr.get("searches") and not sr.get("error") else None, error=chk.get("error") or sr.get("error"),
                         action=None if state == "available" else ("Enable working engines in SearXNG (blocked engines: CAPTCHA / suspended) and check again."
                                                                   if state == "temporarily_unavailable" else "Start SearXNG, then check again.")))
    else:
        state = "failed" if sr.get("error") else ("available" if sr.get("searches") else "configured")
        out.append(entry("search", f"Search results ({provider})", state, sr.get("error") or ("Returned results in the last run." if sr.get("searches") else "Not tested yet."),
                         last_success=last_at if state == "available" else None, error=sr.get("error")))
    # AI
    try:
        cfg = manager.resolve(db, user, "content_gaps") or {}
        configured, ai_err = cfg.get("provider", "none") != "none", None
    except Exception as exc:  # noqa: BLE001 - e.g. the privacy setting refuses a hosted provider
        configured, ai_err = False, str(exc)[:200]
    mine = [AiRun.owner_id == user.id] + ([AiRun.provider == cfg["provider"]] if configured and cfg.get("provider") else [])
    ok_run = db.scalar(select(AiRun).where(*mine, AiRun.status == "ok").order_by(AiRun.id.desc()))
    last_run = db.scalar(select(AiRun).where(*mine).order_by(AiRun.id.desc()))
    if not configured:
        out.append(entry("ai", "AI provider", "not_configured", ai_err or "No AI provider is configured (research still runs with rule-based labels).",
                         action="Settings > AI Providers."))
    elif last_run is None:
        out.append(entry("ai", "AI provider", "configured", f"{cfg.get('provider')} is configured but has not been used yet."))
    else:
        rate_limited = last_run.status != "ok" and (last_run.error_kind == "AIRateLimitError" or "rate limit" in (last_run.error or "").lower())
        unavailable = last_run.status != "ok" and last_run.error_kind == "AIUnavailableError"  # e.g. HTTP 503: the provider's side
        recent_limits = 0 if last_run.status == "ok" else db.scalar(
            select(func.count()).select_from(AiRun).where(AiRun.owner_id == user.id, AiRun.provider == last_run.provider,
                                                          AiRun.error_kind == "AIRateLimitError",
                                                          AiRun.created_at >= last_run.created_at - timedelta(hours=2))) or 0
        state = "available" if last_run.status == "ok" else ("temporarily_unavailable" if rate_limited or unavailable else "failed")
        other = None if state == "available" else db.scalar(select(AiRun).where(AiRun.owner_id == user.id, AiRun.status == "ok",
                                                                             AiRun.provider != last_run.provider,
                                                                             AiRun.created_at >= last_run.created_at - timedelta(hours=1))
                                                                .order_by(AiRun.id.desc()))
        if state == "available":
            detail = f"{last_run.provider} answered on its last call."
        elif rate_limited:
            wait = re.search(r"wait (\d+) ?s", last_run.error or "")
            detail = (f"{last_run.provider} is rate limited (quota exceeded)"
                      + (f"; the provider asked to wait about {max(1, round(int(wait.group(1)) / 60))} min" if wait else "") + ".")
        elif unavailable:
            detail = f"{last_run.provider} was temporarily unavailable on its last call ({(last_run.error or 'provider error')[:120].rstrip('.')})."
        else:
            detail = f"{last_run.provider} failed on its last call."
        if recent_limits and not rate_limited:
            detail += f" It was also rate limited (quota exceeded) {recent_limits} time{'s' if recent_limits != 1 else ''} in the previous 2 hours."
        if other:
            detail += f" {other.provider} answered successfully as the fallback ({_iso(other.created_at)})."
        e = entry("ai", "AI provider", state, detail,
                  last_check=_iso(last_run.created_at), last_success=_iso(ok_run.created_at) if ok_run else None,
                  error=None if state == "available" else ((last_run.error_kind or "error") + (f": {last_run.error[:200]}" if last_run.error else "")),
                  action=None if state == "available" else ("Wait for the quota to reset, raise it in the provider's console, or route tasks to the "
                                                            "fallback in Settings > AI Providers." if rate_limited or recent_limits
                                                            else "Usually brief; retried on the next call." if unavailable
                                                            else "Check the provider in Settings > AI Providers."))
        e["fallback"] = {"provider": other.provider, "answered_at": _iso(other.created_at)} if other else None
        out.append(e)
    # Google Ads
    creds = keyword_data.use(db, user.id)
    lacking = keyword_data.missing(creds)
    ga = ds.get("google_ads") or {}
    if lacking:
        out.append(entry("google_ads", "Google Ads (search volume)", "not_configured", "Missing: " + "; ".join(lacking),
                         action="Optional: set up Google Ads to get search volumes. Volumes show “Not available” without it."))
    elif not ga:
        out.append(entry("google_ads", "Google Ads (search volume)", "configured", "Credentials are saved but no research run has used them yet.",
                         action="Use “Test with real data”."))
    elif ga.get("status") in ("ok", "cached"):
        out.append(entry("google_ads", "Google Ads (search volume)", "available", "Returned search volumes in the last run.", last_check=last_at,
                         last_success=last_at, last_data_at=ga.get("retrieved_at") or last_at))
    else:
        out.append(entry("google_ads", "Google Ads (search volume)", "failed", ga.get("reason") or f"Status: {ga.get('status')}", last_check=last_at,
                         error=ga.get("reason") or ga.get("status"),
                         action="Check the Google Ads account (it must be an active account with Keyword Planner access)."))
    # free autocomplete sources: live test on request, else the last run's record
    health = await autocomplete() if live else (ds.get("autocomplete") or {})
    if live:
        checks["autocomplete"] = {k: {**v, "checked_at": stamp} for k, v in health.items()}
    for src, name in AUTOCOMPLETE.items():
        h = health.get(src)
        from_check = False
        if not live:
            run_when = (h or {}).get("checked_at") or last_at
            prev = (saved.get("autocomplete") or {}).get(src)
            if prev and prev.get("checked_at") and (run_when is None or prev["checked_at"] >= run_when):
                h, from_check = prev, True  # a newer live test replaces the last run's (older) result
        if h is None:
            failed_warn = next((w for w in (last.result or {}).get("warnings", []) if str(w).startswith(f"{src} autocomplete:")), None) if last else None
            if failed_warn:
                kind = legacy_kind(failed_warn)
                label = f" ({describe_failure(kind)})" if kind != "error" else ""
                out.append(entry(f"autocomplete_{src}", name, _failed_state(kind), f"{failed_warn}{label}", last_check=last_at,
                                 error=failed_warn.split(":", 1)[1].strip(), action=_autocomplete_action(kind)))
            else:
                out.append(entry(f"autocomplete_{src}", name, "configured",
                                 "Not tested yet." if last is None else "No status recorded by the last run.", action="Use “Test now”."))
            continue
        when = stamp if live else (h.get("checked_at") or last_at)
        tested = live or from_check
        state = {"ok": "available", "empty": "temporarily_unavailable", "unavailable": "temporarily_unavailable",
                 "failed": "failed"}.get(h.get("status"), "failed")
        detail = (f"{h.get('suggestions', 0)} suggestions" + (" in a live test." if tested else " in the last run.")) if state == "available" else \
            (h.get("error") or "Returned no suggestions.") + (" (live test)" if tested else "")
        out.append(entry(f"autocomplete_{src}", name, state, detail, last_check=when, last_success=when if state == "available" else None,
                         last_data_at=when if state == "available" else None, error=h.get("error"),
                         action=None if state == "available" else _autocomplete_action(h.get("error_kind"))))
    # Google Trends: a live GET on request, else the most recent real outcome (data source sync or per-country feed refresh)
    t = trends.status()
    if not t.get("configured"):
        out.append(entry("trends", "Google Trends", "not_configured", t.get("reason") or "Not enabled.", action="Settings > Integrations (free RSS feed)."))
    else:
        from ..models import DataSource
        ev = trends_events(db)
        ok_at, fail = ev["last_ok"], ev["last_fail"]
        kept = f" {ev['cached']} previously retrieved trend items are kept." if ev["cached"] else ""
        scope = " Trending searches only; no keyword interest score." if not t.get("interest_available") else " Keyword interest available."
        if live:
            ds = db.scalar(select(DataSource).where(DataSource.key == "google_trends"))
            chk = await trends_live((ds.config or {}) if ds else None)
            checks["trends"] = {**chk, "checked_at": stamp}
            if chk["status"] == "ok":
                out.append(entry("trends", "Google Trends (Trending Now RSS)", "available",
                                 f"Live check: the feed returned valid RSS with {chk['items']} trends.{scope}", last_check=stamp, last_success=stamp,
                                 last_data_at=_iso(ok_at)))
            else:
                out.append(entry("trends", "Google Trends (Trending Now RSS)", _failed_state(chk["error_kind"]),
                                 f"Live check failed ({describe_failure(chk['error_kind'])}): {chk['error']}.{kept}", last_check=stamp,
                                 last_success=_iso(ok_at), last_data_at=_iso(ok_at), error=chk["error"], action=_network_action(chk["error_kind"])))
        elif ok_at and (fail is None or ok_at >= fail[0]):
            out.append(entry("trends", "Google Trends (Trending Now RSS)", "available", f"The last feed retrieval succeeded.{scope}",
                             last_check=_iso(ok_at), last_success=_iso(ok_at), last_data_at=_iso(ok_at)))
        elif fail is not None:
            out.append(entry("trends", "Google Trends (Trending Now RSS)", _failed_state(fail[2]),
                             f"The last feed check failed ({describe_failure(fail[2] or 'error')}): {fail[1]}.{kept}", last_check=_iso(fail[0]),
                             last_success=_iso(ok_at), last_data_at=_iso(ok_at), error=fail[1], action=_network_action(fail[2])))
        else:
            out.append(entry("trends", "Google Trends (Trending Now RSS)", "configured", f"Enabled, not retrieved yet.{scope}", action="Use “Test now”."))
    # the backend's Python environment (dependency compatibility)
    d = deps()
    out.append(entry("python_env", "Backend Python environment", "available" if d["ok"] else "failed",
                     (f"Python {d['python']} at {d.get('executable') or '?'}"
                      + (" (virtual environment)" if d["virtualenv"] else " (system interpreter, not a virtual environment)")
                      + (": dependencies are compatible." if d["ok"] else ": " + " ".join(d["problems"]))),
                     last_check=stamp, error=None if d["ok"] else "dependency_failure",
                     action=None if d["ok"] else "Install the backend in a virtual environment with `pip install -e .` (pyproject.toml constrains chardet<6)."))
    if live and persist and checks:
        _set(db, CHECKS_KEY, {**saved, **checks})
    return out


def legacy_kind(message: str) -> str:
    """The failure kind of an error text recorded before kinds were stored (older research runs)."""
    m = message or ""
    if "ConnectTimeout" in m:
        return "connect_timeout"
    if "JSONDecodeError" in m and "(char 0)" in m:
        return "empty_response"  # nothing parseable at the very first character: an empty body (e.g. HTTP 204) or not JSON at all
    if "JSONDecodeError" in m:
        return "invalid_json"
    if "getaddrinfo" in m or "DNS resolution failed" in m:
        return "dns_failure"
    if "ReadTimeout" in m:
        return "read_timeout"
    return "error"


def _failed_state(kind: str | None) -> str:
    from ..datasources.base import TEMPORARY_KINDS
    return "temporarily_unavailable" if kind in TEMPORARY_KINDS else "failed"


def _network_action(kind: str | None) -> str:
    return {"dns_failure": "The backend could not resolve the host name at that moment; check the DNS of the machine running the backend, then “Test now”.",
            "connect_timeout": "The name resolved but no TCP connection to port 443 was made: outbound HTTPS to this host is blocked or unreachable "
                               "from the backend machine (firewall, network filter or ISP).",
            "connection_refused": "The connection was refused or reset; check firewall or proxy settings on the backend machine.",
            "tls_error": "TLS failed; check the system clock and any HTTPS-inspecting proxy or antivirus.",
            "invalid_xml": "The answer was not valid RSS; retried automatically.",
            "rate_limited": "Rate limited; retried automatically later.",
            }.get(kind or "", "Retried automatically; use “Test now” to check again.")


def _autocomplete_action(kind: str | None) -> str:
    if kind in ("http_204_empty", "empty_response"):
        return "The endpoint answered with no content (HTTP 204 / empty). Temporarily unavailable; other sources are used meanwhile."
    if kind == "invalid_json":
        return "The endpoint returned something other than suggestions; it may have changed. Other sources are used meanwhile."
    return _network_action(kind)


def summary(items: list[dict]) -> dict:
    by: dict[str, int] = {}
    for i in items:
        by[i["state"]] = by.get(i["state"], 0) + 1
    req = [i for i in items if i["required"]]
    return {"available": by.get("available", 0), "total": len(items), "by_state": by,
            "required_ready": all(i["ready"] for i in req), "note": "Only providers tested and returning data count as available."}
