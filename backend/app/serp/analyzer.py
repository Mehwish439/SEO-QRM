"""SERP providers and analysis.

Only sources that permit programmatic access are supported: a self-hosted SearXNG instance, the
Google Programmable Search JSON API, the Brave Search API, or URLs supplied manually by the user.
Search-result pages of Google/Bing are never scraped directly.
"""
from __future__ import annotations

import asyncio
import contextvars
import re
import time
from collections import Counter
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx

from ..audit.schema_validator import all_types, validate_jsonld
from ..config import get_settings
from ..crawler.fetcher import Fetcher
from ..crawler.parser import parse_html
from ..crawler.urls import normalize_url
from ..text import content_tokens, tfidf_terms
from . import improve, insight

PROVIDERS = {
    "none": "No provider configured (paste result URLs manually)",
    "searxng": "SearXNG (self-hosted metasearch, free)",
    "google_cse": "Google Programmable Search JSON API (100 free queries/day)",
    "brave": "Brave Search API (free tier available)",
}
AUTHORITY_DOMAINS = insight.AUTHORITY_DOMAINS


class SerpError(RuntimeError):
    """A provider failure. ``kind``: config, timeout, rate_limited, auth (key refused), suspended, http, network, invalid_json,
    engines_failed, wrong_query or cooling_down; ``retry_after``: seconds before this provider is asked again (rate limits, suspensions)."""

    def __init__(self, message: str, kind: str = "error", status: int | None = None, retry_after: float | None = None):
        super().__init__(message)
        self.kind, self.status, self.retry_after = kind, status, retry_after


TRACKING_PARAMS = re.compile(r"^(utm_\w+|gclid|fbclid|msclkid|mc_cid|mc_eid|ref|ref_src|srsltid)$", re.I)
HOST_OK = re.compile(r"^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}$")
# Search engines' own redirect / click-tracking links (Startpage, Mojeek, Google, Bing, DuckDuckGo, Yahoo...). Only the documented
# formats in ``unwrap_redirect`` are unwrapped, and only to one valid public destination; any other redirect is rejected, never guessed.
SEARCH_HOSTS = ("google.", "bing.com", "duckduckgo.com", "startpage.com", "mojeek.com", "search.yahoo.com", "yandex.", "baidu.com",
                "search.brave.com", "ecosia.org", "qwant.com", "searx", "metager.")
REDIRECT_PATH = re.compile(r"^/(url|aclk|ck/a|l/?|rd|do|sp|r|link|redirect|y\.js)(/|$|\?)", re.I)
# hosts a search engine serves its result / redirect pages from; documentation or product subdomains (developers.google.com) are real pages
SEARCH_LABELS = {"www", "r", "html", "lite", "search", "link", "click", "l", "duckduckgo", "startpage", "mojeek", "bing", "google", "ecosia", "qwant"}
EMBEDDED_URL = re.compile(r"(https?:/|https?%3a%2f|%2f%2f|/www\.[a-z0-9-]+\.[a-z])", re.I)


def dedupe_key(url: str) -> str:
    """Identity of a result URL: scheme, ``www.``, trailing slash, fragment and tracking parameters are ignored."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    query = "&".join(sorted(q for q in parts.query.split("&") if q and not TRACKING_PARAMS.match(q.split("=")[0])))
    return f"{host}{parts.path.rstrip('/') or '/'}{'?' + query if query else ''}"


def _is_ip(host: str) -> bool:
    """An IP-address host is unusual in search results but not malformed (fetching it is still subject to the SSRF-safe fetcher)."""
    import ipaddress

    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


NON_PUBLIC_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home", ".intranet", ".corp", ".localdomain", ".home.arpa")


def non_public(host: str) -> str | None:
    """Why ``host`` is not a public internet destination (loopback, private or link-local IP, internal name), else None."""
    import ipaddress

    if host == "localhost" or host.endswith(NON_PUBLIC_SUFFIXES):
        return f"not a public website ({host} is an internal or local name)"
    if _is_ip(host) and not ipaddress.ip_address(host).is_global:
        return f"not a public website ({host} is a private, loopback or reserved address)"
    return None


def unwrap_redirect(raw: str) -> tuple[str | None, str | None]:
    """(destination, format) for a recognised search-engine redirect format, else (None, None). Recognised: Google ``/url?q=``,
    DuckDuckGo ``/l/?uddg=``, Bing ``/ck/a?u=a1<base64>`` and Yahoo ``r.search.yahoo.com/.../RU=``. A parameter given more than
    once is ambiguous and is not unwrapped."""
    import base64
    from urllib.parse import parse_qs, unquote

    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    qs = parse_qs(parts.query, keep_blank_values=False)

    def one(name: str) -> str | None:
        vals = qs.get(name) or []
        return vals[0] if len(vals) == 1 else None
    if re.fullmatch(r"(www\.)?google\.[a-z]{2,3}(\.[a-z]{2})?", host) and parts.path == "/url":
        dest = one("q") or one("url") if not (qs.get("q") and qs.get("url")) else None
        return (dest, "Google /url redirect") if dest else (None, None)
    if host in ("duckduckgo.com", "html.duckduckgo.com", "lite.duckduckgo.com") and parts.path.startswith("/l/"):
        return (one("uddg"), "DuckDuckGo /l/ redirect") if one("uddg") else (None, None)
    if host in ("www.bing.com", "bing.com") and parts.path == "/ck/a":
        u = one("u")
        if u and u.startswith("a1"):
            try:
                dest = base64.urlsafe_b64decode(u[2:] + "=" * (-len(u[2:]) % 4)).decode("utf-8")
            except (ValueError, UnicodeDecodeError):
                return None, None
            return dest, "Bing /ck/a redirect"
        return None, None
    if host == "r.search.yahoo.com":
        m = re.findall(r"/RU=([^/]+)/", parts.path)
        return (unquote(m[0]), "Yahoo RU= redirect") if len(m) == 1 else (None, None)
    return None, None


def url_problem(raw, public_only: bool = False) -> str | None:
    """Why a result URL cannot be used, or None. Malformed URLs are rejected, never repaired. ``public_only`` (provider results)
    also rejects internal and private destinations."""
    if not isinstance(raw, str) or not raw.strip():
        return "no URL"
    raw = raw.strip()
    if any(ch.isspace() for ch in raw) or "://" not in raw:
        return "malformed URL (spaces, or not an absolute URL)"
    try:
        parts = urlsplit(raw)
        _ = parts.port  # raises on a bad port
    except ValueError:
        return "malformed URL (could not be parsed)"
    if parts.scheme.lower() not in ("http", "https"):
        return "not an absolute http(s) URL"
    host = (parts.hostname or "").lower().rstrip(".")
    if not host and REDIRECT_PATH.search(parts.path or ""):
        return (f"a search-engine redirect with no host and an opaque destination token ({parts.path}?…); the engine did not return the "
                "real URL, so there is nothing to unwrap")
    if not HOST_OK.match(host) and not _is_ip(host):
        return f"invalid host name ({host or 'missing'})"
    if public_only and (np := non_public(host)):
        return np
    if is_search_redirect(raw):
        return f"a search-engine redirect link ({host}) in an unrecognised format; its destination is not guessed, so it is not used"
    if EMBEDDED_URL.search(parts.path or "") or raw.count("://") != 1:
        return "malformed redirect: another URL is embedded in it"
    return None


def is_search_redirect(raw: str) -> bool:
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    return any(s in host for s in SEARCH_HOSTS) and host.split(".")[0] in SEARCH_LABELS and \
        bool(REDIRECT_PATH.search(parts.path or "/") or re.search(r"(^|&)(u|url|q|uddg|ru|r)=https?", parts.query, re.I) or "/RU=" in parts.path)


def resolve_url(raw, public_only: bool = False) -> tuple[str | None, str | None, dict | None]:
    """(usable URL, problem, unwrapped_from). A recognised search-engine redirect is unwrapped to its single destination, which must
    itself be a valid (and, for provider results, public) URL that is not another redirect."""
    if isinstance(raw, str) and raw.strip() and "://" in raw and not any(ch.isspace() for ch in raw.strip()):
        try:
            redirect = is_search_redirect(raw.strip())
        except ValueError:
            redirect = False
        if redirect:
            dest, fmt = unwrap_redirect(raw.strip())
            host = (urlsplit(raw.strip()).hostname or "").lower()
            if not dest:
                return None, f"a search-engine redirect link ({host}) in an unrecognised or ambiguous format; its destination is not guessed", None
            if is_search_redirect(dest):
                return None, f"{fmt} leads to another redirect; nested redirects are not followed", None
            problem = url_problem(dest, public_only)
            if problem:
                return None, f"{fmt} leads to an unusable destination: {problem}", None
            return dest, None, {"url": raw.strip()[:300], "format": fmt}
    problem = url_problem(raw, public_only)
    return (None if problem else raw.strip()), problem, None


def clean_results(items: list[dict], num: int, rejected: list[dict] | None = None, public_only: bool = False) -> tuple[list[dict], int]:
    """Normalise, drop invalid URLs and remove duplicates (first position wins). Returns (results, duplicates_removed).
    When ``rejected`` is given, every dropped result is appended to it with the reason (nothing is dropped silently). Recognised
    search-engine redirects are unwrapped (the original is kept as ``unwrapped_from``); ``public_only`` rejects internal destinations."""
    seen: set[str] = set()
    results, dup = [], 0
    for n, item in enumerate(items, 1):
        dest, problem, unwrapped = resolve_url(item.get("url"), public_only)
        url = None if problem else normalize_url(dest)
        if not problem and (not url or urlsplit(url).scheme not in ("http", "https")):
            problem = "invalid URL"
        if problem:
            if rejected is not None:
                rejected.append({"provider_position": n, "url": str(item.get("url") or "")[:300], "title": (item.get("title") or "")[:200],
                                 "source": item.get("source") or None, "reason": problem})
            continue
        key = dedupe_key(url)
        if key in seen:
            dup += 1
            if rejected is not None:
                rejected.append({"provider_position": n, "url": url, "title": (item.get("title") or "")[:200], "source": item.get("source") or None,
                                 "reason": "duplicate of a higher result (same page with a different scheme, www, slash or tracking parameter)"})
            continue
        seen.add(key)
        if len(results) < num:
            results.append({"position": len(results) + 1, "url": url, "title": (item.get("title") or "").strip(), "snippet": (item.get("snippet") or "").strip(),
                            "source": item.get("source") or None, **({"unwrapped_from": unwrapped} if unwrapped else {})})
    return results, dup


CACHE_TTL = 1800  # seconds: the same query in the same market is answered from memory for 30 minutes (results are dated)
_CACHE: dict[tuple, tuple[float, dict]] = {}
_HEALTH: dict[str, dict] = {}
_COOLDOWN: dict[str, tuple[float, str]] = {}  # provider -> (monotonic time it may be asked again, why)
PAUSING = ("rate_limited", "suspended", "auth")  # failures after which the provider is not asked again for a while
RATE_LIMIT_WAIT = 120.0  # seconds without a Retry-After header: a rate-limited provider is not asked again before then
REFUSED_WAIT = 900.0  # an API that refuses the key (quota exhausted, suspended) is not asked again for 15 minutes
MAX_WAIT = 3600.0
RESULT_TYPES = {"news": "news", "videos": "video", "images": "image", "map": "map", "social media": "social", "it": "technical",
                "science": "academic", "files": "file", "music": "music"}
VIDEO_HOSTS = ("youtube.com", "vimeo.com", "tiktok.com", "dailymotion.com")
SOCIAL_HOSTS = ("facebook.com", "instagram.com", "linkedin.com", "x.com", "twitter.com", "pinterest.com")
FORUM_HOSTS = ("reddit.com", "quora.com", "stackexchange.com", "stackoverflow.com")


CONNECT_TIMEOUT = 5.0  # connecting (and the /healthz liveness ping) never waits longer: a stopped SearXNG fails fast


def search_timeout() -> httpx.Timeout:
    """The one timeout for every real SearXNG search (searches, readiness test searches): SEARXNG_TIMEOUT (default 40 s) bounds the
    request, connecting gets at most CONNECT_TIMEOUT so a stopped SearXNG is reported quickly instead of after the read timeout."""
    t = get_settings().searxng_timeout
    return httpx.Timeout(t, connect=min(CONNECT_TIMEOUT, t))


def make_client() -> httpx.AsyncClient:  # tests replace this to inject a mock transport
    """Search provider client, using search_timeout()."""
    return httpx.AsyncClient(timeout=search_timeout())


async def _pause(seconds: float) -> None:  # tests replace this
    await asyncio.sleep(seconds)


def result_type(url: str, category: str | None = None, template: str | None = None) -> str:
    """What kind of result this is, from the provider's category/template and the host: web, news, video, map, social, forum, ..."""
    cat = (category or "").lower()
    if cat in RESULT_TYPES:
        return RESULT_TYPES[cat]
    if (template or "").startswith("videos"):
        return "video"
    host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    if host.endswith(VIDEO_HOSTS):
        return "video"
    if host.endswith(SOCIAL_HOSTS):
        return "social"
    if host.endswith(FORUM_HOSTS):
        return "forum"
    if host.endswith(".pdf") or urlsplit(url).path.lower().endswith(".pdf"):
        return "file"
    return "web"


COUNTERS = ("requests", "successes", "empty", "timeouts", "http_errors", "rate_limits", "suspensions", "auth_errors", "invalid_json",
            "network_errors", "engine_failures_total", "partial_answers")


def _blank_health(provider: str) -> dict:
    return {"provider": provider, "last_ok_at": None, "last_error_at": None, "last_error": None, "last_error_kind": None,
            "consecutive_failures": 0, "empty_answers": 0, "last_results": None, "last_status": None, "last_execution_ms": None, "last_empty_at": None,
            "engine_failures": {}, "engines": {}, **{c: 0 for c in COUNTERS}}


KIND_COUNTER = {"timeout": "timeouts", "http": "http_errors", "rate_limited": "rate_limits", "suspended": "suspensions", "auth": "auth_errors",
                "invalid_json": "invalid_json", "network": "network_errors"}


def _attempt(provider: str, kind: str | None = None, status: int | None = None, ms: int | None = None) -> None:
    """Count one request to the provider (each retry is a request) and what it ended in."""
    h = _HEALTH.setdefault(provider, _blank_health(provider))
    h["requests"] += 1
    if kind in KIND_COUNTER:
        h[KIND_COUNTER[kind]] += 1
    h.update(last_status=status, last_execution_ms=ms)


def _blank_engine() -> dict:
    return {"answered": 0, "failed": 0, "last_success": None, "last_failure": None, "last_reason": None, "last_kind": None}


def _engine_outcomes(h: dict, engines_failed: list[dict] | None, engines_answered: list[str] | None, now: str) -> None:
    """Count, per SearXNG engine, the answers and the failures with their last reason and kind."""
    for e in engines_failed or []:
        kind = e.get("kind") or classify_engine_failure(e.get("reason"))
        f = h["engine_failures"].setdefault(e["engine"], {"failures": 0, "last_reason": None, "last_at": None})
        f.update(failures=f["failures"] + 1, last_reason=e.get("reason"), last_at=now, last_kind=kind)
        g = h["engines"].setdefault(e["engine"], _blank_engine())
        g.update(failed=g["failed"] + 1, last_failure=now, last_reason=e.get("reason"), last_kind=kind)
        h["engine_failures_total"] += 1
    for name in engines_answered or []:
        g = h["engines"].setdefault(name, _blank_engine())
        g.update(answered=g["answered"] + 1, last_success=now)


def engine_status(g: dict) -> str:
    """working: its latest outcome is an answer; blocked: its latest failure is a CAPTCHA, rate limit, denial or suspension;
    failing: its latest outcome is another failure; unknown: never seen."""
    if not g.get("last_success") and not g.get("last_failure"):
        return "unknown"
    if g.get("last_success") and (not g.get("last_failure") or g["last_success"] >= g["last_failure"]):
        return "working"
    return "blocked" if g.get("last_kind") in BLOCKING_ENGINE_KINDS else "failing"


def blocked_engines(provider: str = "searxng") -> set[str]:
    """Engines whose latest outcome in this server process is a blocking failure (left out of fallback searches)."""
    h = _HEALTH.get(provider) or {}
    return {n for n, g in (h.get("engines") or {}).items() if engine_status(g) == "blocked"}


def _record(provider: str, ok: bool, error: str | None = None, results: int | None = None, kind: str | None = None,
            engines_failed: list[dict] | None = None, engines_answered: list[str] | None = None) -> None:
    h = _HEALTH.setdefault(provider, _blank_health(provider))
    now = datetime.now(UTC).isoformat(timespec="seconds")
    _engine_outcomes(h, engines_failed, engines_answered, now)
    if ok and not results:  # the provider answered, but with nothing usable: never counted as a successful search
        h.update(last_results=0, consecutive_failures=h["consecutive_failures"] + 1, last_empty_at=now)
        h["empty_answers"] += 1
        h["empty"] += 1
    elif ok:
        h.update(last_ok_at=now, consecutive_failures=0, last_results=results)
        h["successes"] += 1
        if engines_failed:
            h["partial_answers"] += 1
    else:
        h.update(last_error_at=now, last_error=(error or "")[:300], last_error_kind=kind, consecutive_failures=h["consecutive_failures"] + 1)


def health(provider: str | None = None) -> dict:
    """Search-provider health seen by this server process since it started: last success, last error, failures in a row,
    SearXNG engines that failed, and whether the provider is paused after a rate limit or suspension."""
    if provider:
        h = {**_blank_health(provider), **dict(_HEALTH.get(provider) or {})}
        cool = cooling_down(provider)
        h["engines"] = {n: {**g, "status": engine_status(g), "fix": ENGINE_FIX.get(g.get("last_kind") or "") if engine_status(g) != "working" else None}
                        for n, g in (h.get("engines") or {}).items()}
        h["working_engines"] = sorted(n for n, g in h["engines"].items() if g["status"] == "working")
        h["blocked_engines"] = sorted(n for n, g in h["engines"].items() if g["status"] == "blocked")
        h["status"] = ("cooling_down" if cool else "not_checked" if not (h["last_ok_at"] or h["last_error_at"] or h.get("last_empty_at")) else
                       "failing" if h["consecutive_failures"] >= 3 else "degraded" if h["consecutive_failures"] or h["last_results"] == 0 else "ok")
        h["paused_for_seconds"] = round(cool[0]) if cool else None
        h["paused_because"] = cool[1] if cool else None
        h["pause_until"] = (datetime.now(UTC).timestamp() + cool[0]) if cool else None
        if h["pause_until"]:
            h["pause_until"] = datetime.fromtimestamp(h["pause_until"], UTC).isoformat(timespec="seconds")
        h["last_success"], h["last_failure"] = h["last_ok_at"], h["last_error_at"]
        h["scope"] = "Since the server started (not stored)."
        return h
    return {p: health(p) for p in _HEALTH}


def cooling_down(provider: str) -> tuple[float, str] | None:
    """(seconds left, reason) while a provider is paused after a rate limit or suspension, else None."""
    until = _COOLDOWN.get(provider)
    if until and until[0] > time.monotonic():
        return until[0] - time.monotonic(), until[1]
    _COOLDOWN.pop(provider, None)
    return None


# What a cached answer belongs to beyond the query itself: project, market (country, language, region, city, coverage) and the service
# a discovery search was made for. Set by the caller for the duration of a run (``cache_scope``), so the ``search`` signature stays the same.
_SCOPE: contextvars.ContextVar[str] = contextvars.ContextVar("serp_cache_scope", default="")


class cache_scope:  # noqa: N801 - used as a context manager
    """``with cache_scope(project=1, market="us|IL|chicago", coverage="city", service="seo"):`` isolates cached answers."""

    def __init__(self, **parts):
        self.value = "|".join(f"{k}={str(v).strip().lower()}" for k, v in sorted(parts.items()) if v not in (None, ""))
        self.token = None

    def __enter__(self):
        outer = _SCOPE.get()
        self.token = _SCOPE.set(f"{outer}||{self.value}" if outer else self.value)
        return self

    def __exit__(self, *exc):
        _SCOPE.reset(self.token)
        return False


_ENGINES: dict[str, tuple[float, list[str]]] = {}


async def web_engines(settings: dict) -> list[str]:
    """The general web-search engines this SearXNG instance has installed (enabled or not), from its /config. Used to retry a
    search whose default engines failed or returned nothing relevant. Cached for an hour; [] when unknown or not SearXNG."""
    base = (settings.get("searxng_url") or "").rstrip("/")
    if settings.get("provider") != "searxng" or not base:
        return []
    hit = _ENGINES.get(base)
    if hit and time.monotonic() - hit[0] < 3600:
        return hit[1]
    try:
        async with make_client() as client:
            r = await client.get(f"{base}/config")
            r.raise_for_status()
            cfg = r.json()
    except (httpx.HTTPError, ValueError):
        return []
    names = [str(e.get("name")) for e in (cfg.get("engines") or []) if isinstance(e, dict) and e.get("name")
             and {"general", "web"} <= set(e.get("categories") or [])]
    _ENGINES[base] = (time.monotonic(), names)
    return names


def clear_cache() -> None:
    _CACHE.clear()
    _COOLDOWN.clear()
    _ENGINES.clear()


PROBE_QUERY = "local business services"  # neutral: no place, brand or service of any project


async def probe_engines(settings: dict, query: str = PROBE_QUERY, engines: list[str] | None = None, concurrency: int = 3) -> dict:
    """Ask each general web engine of this SearXNG instance alone, with the same neutral query, and report what each did:
    working (results), no_results, or the failure kind (captcha, rate_limited, access_denied, suspended, timeout, network,
    parse_error, error) with SearXNG's own reason. Nothing is cached and no result is kept; the outcomes update engine health.
    Raises SerpError when SearXNG itself cannot be reached or its /config cannot be read."""
    base = (settings.get("searxng_url") or "").rstrip("/")
    if settings.get("provider") != "searxng" or not base:
        raise SerpError("Engine checks need SearXNG as the search provider with its URL set.", kind="config")
    try:
        async with make_client() as client:
            r = await client.get(f"{base}/config")
            r.raise_for_status()
            cfg = _json_object(r, "SearXNG /config")
    except httpx.TimeoutException as exc:
        raise SerpError(f"SearXNG at {base} did not answer in time.", kind="timeout") from exc
    except httpx.HTTPError as exc:
        raise SerpError(f"Could not reach SearXNG at {base}: {str(exc) or type(exc).__name__}", kind="network") from exc
    installed = [e for e in cfg.get("engines") or [] if isinstance(e, dict) and e.get("name") and {"general", "web"} <= set(e.get("categories") or [])]
    if engines:
        wanted = {e.lower() for e in engines}
        installed = [e for e in installed if str(e["name"]).lower() in wanted]
    else:
        installed = [e for e in installed if e.get("enabled")]
    sem = asyncio.Semaphore(max(1, concurrency))

    async def one(e: dict) -> dict:
        name = str(e["name"])
        t0 = time.monotonic()
        row = {"engine": name, "enabled": bool(e.get("enabled")), "results": 0, "reason": None}
        async with sem:
            try:
                async with make_client() as client:
                    resp = await client.get(f"{base}/search", params={"q": query, "format": "json", "engines": name, "safesearch": 0})
                    resp.raise_for_status()
                    data = _json_object(resp, "SearXNG")
                items = [i for i in data.get("results") or [] if isinstance(i, dict) and i.get("url")]
                failed = [f for f in _engines_failed(data) if f["engine"].lower() == name.lower()]
                row["results"] = len(items)
                if items:
                    row["status"] = "working"
                elif failed:
                    row.update(status=failed[0]["kind"], reason="; ".join(sorted({f["reason"] for f in failed})))
                else:
                    row["status"] = "no_results"
            except httpx.TimeoutException:
                row.update(status="timeout", reason="SearXNG did not answer in time for this engine")
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code
                row.update(status="rate_limited" if code == 429 else "access_denied" if code == 403 else "error", reason=f"SearXNG answered HTTP {code}")
            except (httpx.HTTPError, SerpError) as exc:
                row.update(status="error", reason=str(exc)[:200] or type(exc).__name__)
        row["ms"] = round((time.monotonic() - t0) * 1000)
        row["fix"] = None if row["status"] == "working" else ENGINE_FIX.get(row["status"])
        return row

    rows = await asyncio.gather(*(one(e) for e in installed))
    now = datetime.now(UTC).isoformat(timespec="seconds")
    h = _HEALTH.setdefault("searxng", _blank_health("searxng"))
    _engine_outcomes(h, [{"engine": r["engine"], "reason": r["reason"] or r["status"], "kind": r["status"]} for r in rows
                         if r["status"] not in ("working", "no_results")], [r["engine"] for r in rows if r["status"] == "working"], now)
    working = sorted(r["engine"] for r in rows if r["status"] == "working")
    return {"checked_at": now, "query": query, "url": base, "engines": sorted(rows, key=lambda r: (r["status"] != "working", r["engine"])),
            "working": working, "blocked": sorted(r["engine"] for r in rows if r["status"] in BLOCKING_ENGINE_KINDS),
            "failing": sorted(r["engine"] for r in rows if r["status"] not in ("working", "no_results", *BLOCKING_ENGINE_KINDS)),
            "usable": bool(working),
            "summary": (f"{len(working)} of {len(rows)} engine(s) returned results: {', '.join(working)}." if working else
                        f"None of the {len(rows)} engine(s) checked returned results, so searches cannot succeed until an engine works again.")}


async def search(settings: dict, keyword: str, country: str = "us", lang: str = "en", num: int = 10, *, use_cache: bool = True,
                 market_key: str | None = None) -> dict:
    """Query the configured provider, with a short cache and one retry for a timeout, an unreachable provider, an HTTP 5xx or an
    empty SearXNG answer. A rate limit (HTTP 429) or a refused / suspended API key is not retried: the provider is paused for the
    Retry-After time (or a fixed wait) and every search in that window fails at once without calling it.

    ``market_key`` names the project's target market (cities / region) so two projects with different markets never share a cached
    answer. Returns {provider, results:[{position,url,domain,title,snippet,source,result_type,retrieved_at}], raw_results,
    rejected_results, engines_failed, partial, related_searches, features, raw_features, collected_at, cached, attempts, ...}.
    Positions are the order in this provider's response, never a Google ranking, and no search volume is derived from results."""
    provider = settings.get("provider", "none")
    key = (provider, (settings.get("searxng_url") or "").rstrip("/"), " ".join(keyword.strip().lower().split()), country.lower(), lang.lower(), num,
           (market_key or "").strip().lower(), _SCOPE.get(), settings.get("searxng_engines") or "")
    hit = _CACHE.get(key) if use_cache else None
    if hit and time.monotonic() - hit[0] < CACHE_TTL:
        return {**hit[1], "cached": True}
    cool = cooling_down(provider)
    if cool:
        raise SerpError(f"{PROVIDERS.get(provider, provider)} is paused for another {max(1, round(cool[0]))} s after: {cool[1]}. "
                        "It is not asked again before then.", kind="cooling_down", retry_after=cool[0])
    attempts, started = 0, time.monotonic()
    while True:
        attempts += 1
        t0 = time.monotonic()
        try:
            out = await _search_once(settings, keyword, country, lang, num)
        except SerpError as exc:
            if provider != "none" and exc.kind != "config":
                _attempt(provider, exc.kind, exc.status, round((time.monotonic() - t0) * 1000))
            if exc.kind in PAUSING and provider != "none":
                wait = min(MAX_WAIT, exc.retry_after or (RATE_LIMIT_WAIT if exc.kind == "rate_limited" else REFUSED_WAIT))
                _COOLDOWN[provider] = (time.monotonic() + wait, str(exc)[:200])
            transient = exc.kind in ("timeout", "network") or (exc.kind == "http" and (exc.status or 0) >= 500)
            if provider != "none" and transient and attempts == 1:
                await _pause(2.0)
                continue
            _record(provider, False, str(exc), kind=exc.kind)
            raise
        _attempt(provider, None, out.get("http_status"), round((time.monotonic() - t0) * 1000))
        if not out["results"] and provider == "searxng" and attempts == 1:  # SearXNG engines sometimes answer empty for a moment
            await _pause(2.0)
            continue
        break
    if not out["results"]:
        out["notes"].append("The search provider returned no results for this query, also after one retry. This is not evidence that nobody ranks.")
    out.update(attempts=attempts, cached=False, market_key=market_key or None, execution_ms=round((time.monotonic() - started) * 1000),
               status="ok" if out["results"] else "empty")
    _record(provider, True, results=len(out["results"]), engines_failed=out.get("engines_failed"), engines_answered=out.get("engines_answered"))
    if out["results"]:
        _CACHE[key] = (time.monotonic(), out)
    return out


def _retry_after(resp: httpx.Response) -> float | None:
    try:
        return max(1.0, float(resp.headers.get("retry-after", "")))
    except ValueError:
        return None


# What a SearXNG engine's failure reason means. Blocking kinds (CAPTCHA, rate limit, access denied, suspension) do not clear on a
# quick retry, so such engines are left out of fallback searches until they answer again.
ENGINE_KINDS = (
    ("captcha", re.compile(r"captcha|recaptcha|cloudflare", re.I)),
    ("rate_limited", re.compile(r"too many requests|429|rate.?limit", re.I)),
    ("access_denied", re.compile(r"access denied|forbidden|403|blocked", re.I)),
    ("suspended", re.compile(r"suspend", re.I)),
    ("timeout", re.compile(r"timeout|timed out", re.I)),
    ("network", re.compile(r"connect|network|dns|ssl|unreachable|reset", re.I)),
    ("parse_error", re.compile(r"pars|unexpected|crash|exception|error", re.I)),
)
BLOCKING_ENGINE_KINDS = ("captcha", "rate_limited", "access_denied", "suspended")
ENGINE_FIX = {
    "captcha": "The engine showed a CAPTCHA, so SearXNG suspended it (usually for an hour). Retrying does not help; use other engines meanwhile.",
    "rate_limited": "The engine refused with 'too many requests' (HTTP 429) for this IP address. Wait, or use other engines.",
    "access_denied": "The engine denied access (HTTP 403) to this IP address. Use other engines.",
    "suspended": "SearXNG suspended the engine after earlier errors. It resumes by itself when the suspension ends.",
    "timeout": "The engine did not answer within SearXNG's outgoing request timeout (outgoing.request_timeout in settings.yml), "
               "or it cannot be reached from the SearXNG host.",
    "network": "SearXNG could not connect to the engine (network, DNS or TLS). Check that the SearXNG host can reach it.",
    "parse_error": "SearXNG could not read the engine's answer (the engine page changed). Update SearXNG or use other engines.",
    "no_results": "The engine answered without results for this test query.",
    "error": "The engine failed for an unrecognised reason (see the reason text).",
}


def classify_engine_failure(reason: str | None) -> str:
    text = str(reason or "")
    for kind, rx in ENGINE_KINDS:
        if rx.search(text):
            return kind
    return "error"


def _engines_failed(data: dict) -> list[dict]:
    out = []
    for e in data.get("unresponsive_engines") or []:
        name = e[0] if isinstance(e, list | tuple) and e else e
        why = e[1] if isinstance(e, list | tuple) and len(e) > 1 else None
        if name:
            reason = str(why)[:120] if why else "no answer"
            out.append({"engine": str(name)[:40], "reason": reason, "kind": classify_engine_failure(reason)})
    return out


async def _search_once(settings: dict, keyword: str, country: str = "us", lang: str = "en", num: int = 10) -> dict:
    provider = settings.get("provider", "none")
    collected_at = datetime.now(UTC).isoformat(timespec="seconds")
    notes: list[str] = []
    related: list[str] = []
    engines_failed: list[dict] = []
    async with make_client() as client:
        try:
            if provider == "searxng":
                base = (settings.get("searxng_url") or "").rstrip("/")
                if not base:
                    raise SerpError("SearXNG URL is not configured", kind="config")
                params = {"q": keyword, "format": "json", "language": f"{lang}-{country.upper()}", "safesearch": 0}
                if settings.get("searxng_engines"):  # a fallback search names its engines (SearXNG's own engine list, see web_engines)
                    params["engines"] = settings["searxng_engines"]
                r = await client.get(f"{base}/search", params=params)
                r.raise_for_status()
                data = _json_object(r, PROVIDERS.get(provider, provider))
                answered = str(data.get("query") or "").strip().lower()
                if answered and answered != keyword.strip().lower():
                    raise SerpError(f"SearXNG answered a different query ('{answered[:80]}'); the results were discarded so queries are never mixed.",
                                    kind="wrong_query")
                items = [{"url": i.get("url"), "title": i.get("title"), "snippet": i.get("content"),
                          "source": ", ".join(i.get("engines") or ([i["engine"]] if i.get("engine") else [])),
                          "category": i.get("category"), "template": i.get("template")} for i in data.get("results") or [] if isinstance(i, dict)]
                related = [str(x).strip() for x in data.get("suggestions") or [] if str(x).strip()][:20]
                raw = {k: bool(data.get(k)) for k in ("answers", "infoboxes", "suggestions", "corrections")}
                features = [f for f, k in (("answer box", "answers"), ("knowledge panel", "infoboxes"), ("related searches", "suggestions")) if data.get(k)]
                engines_failed = _engines_failed(data)
                if engines_failed and not items:  # nothing came back because the engines refused (CAPTCHA, suspension): a provider failure, not an empty result
                    why = ", ".join(sorted({f"{e['engine']} ({e['reason']})" for e in engines_failed}))
                    raise SerpError(f"SearXNG returned no results because its search engines did not answer: {why}. "
                                    "Enable other engines in SearXNG or wait for the suspension to end.", kind="engines_failed")
                if engines_failed:
                    answered_by = sorted({e.strip() for i in items for e in (i.get("source") or "").split(",") if e.strip()})
                    notes.append(f"Partial results: {len(engines_failed)} SearXNG engine(s) did not answer "
                                 f"({', '.join(sorted({e['engine'] + ' – ' + e['reason'] for e in engines_failed})[:6])}); "
                                 f"the results of the engines that did answer ({', '.join(answered_by[:6]) or 'unknown'}) were kept.")
                notes.append("SearXNG combines several search engines. Its order is not a verified Google ranking and can differ from what a searcher sees on Google; "
                             "the country and language are only a hint to the engines and do not guarantee localised results.")
            elif provider == "google_cse":
                if not settings.get("google_cse_key") or not settings.get("google_cse_cx"):
                    raise SerpError("Google Programmable Search key and engine ID (cx) are required", kind="config")
                r = await client.get("https://www.googleapis.com/customsearch/v1", params={
                    "key": settings["google_cse_key"], "cx": settings["google_cse_cx"], "q": keyword,
                    "gl": country, "hl": lang, "num": min(num, 10)})
                r.raise_for_status()
                data = _json_object(r, PROVIDERS.get(provider, provider))
                items = [{"url": i.get("link"), "title": i.get("title"), "snippet": i.get("snippet"), "source": "google_cse"} for i in data.get("items") or []
                         if isinstance(i, dict)]
                raw = {"spelling": bool(data.get("spelling"))}
                features = ["spelling suggestion"] if data.get("spelling") else []
                notes.append("Programmable Search results can differ from the public Google results page.")
            elif provider == "brave":
                if not settings.get("brave_key"):
                    raise SerpError("Brave Search API key is required", kind="config")
                r = await client.get("https://api.search.brave.com/res/v1/web/search",
                                     params={"q": keyword, "country": country, "search_lang": lang, "count": min(num, 20)},
                                     headers={"X-Subscription-Token": settings["brave_key"], "Accept": "application/json"})
                r.raise_for_status()
                data = _json_object(r, PROVIDERS.get(provider, provider))
                web = data.get("web") if isinstance(data.get("web"), dict) else {}
                items = [{"url": i.get("url"), "title": i.get("title"), "snippet": i.get("description"), "source": "brave"}
                         for i in web.get("results") or [] if isinstance(i, dict)]
                raw = {k: bool(data.get(k)) for k in ("faq", "infobox", "videos", "news", "discussions", "locations")}
                features = [name for name, key in (("FAQ", "faq"), ("knowledge panel", "infobox"), ("videos", "videos"),
                                                   ("news", "news"), ("discussions", "discussions"), ("local pack", "locations")) if data.get(key)]
                notes.append("Brave Search results are Brave's own ranking, not Google's.")
            else:
                raise SerpError("No SERP provider is configured. Add one in Settings or paste result URLs manually.", kind="config")
        except httpx.TimeoutException as exc:
            raise SerpError(f"{PROVIDERS.get(provider, provider)} did not answer in time (timeout). Try again in a minute.", kind="timeout") from exc
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            name = PROVIDERS.get(provider, provider)
            if code == 429:
                raise SerpError(f"{name} answered HTTP 429 (rate limited: wait before retrying)", kind="rate_limited", status=code,
                                retry_after=_retry_after(exc.response)) from exc
            if code == 401 and provider in ("google_cse", "brave"):
                raise SerpError(f"{name} answered HTTP 401: the API key was refused (invalid or revoked). Check the key in Settings.", kind="auth",
                                status=code, retry_after=_retry_after(exc.response)) from exc
            if code == 403 and provider in ("google_cse", "brave"):
                raise SerpError(f"{name} answered HTTP 403: access suspended or quota exhausted. The provider is paused before it is asked again.",
                                kind="suspended", status=code, retry_after=_retry_after(exc.response)) from exc
            hint = " (the JSON format may be disabled in SearXNG settings.yml)" if code == 403 and provider == "searxng" else ""
            raise SerpError(f"{name} answered HTTP {code}{hint}", kind="http", status=code) from exc
        except httpx.HTTPError as exc:
            raise SerpError(f"Could not reach {PROVIDERS.get(provider, provider)}: {str(exc) or type(exc).__name__}", kind="network") from exc
    http_status = r.status_code
    rejected: list[dict] = []
    results, dup = clean_results(items, num, rejected, public_only=True)
    engines_answered = sorted({e.strip() for i in items for e in (i.get("source") or "").split(",") if e.strip()})
    raw_results = [{"provider_position": n, "url": str(i.get("url") or "")[:300], "title": str(i.get("title") or "")[:200], "source": i.get("source") or None,
                    "category": i.get("category")} for n, i in enumerate(items[:50], 1)]
    meta: dict[str, dict] = {}
    for i in items:
        if i.get("url"):
            meta.setdefault(dedupe_key(normalize_url(i["url"]) or i["url"]), i)  # first occurrence wins, as in clean_results
    for r in results:
        i = meta.get(dedupe_key(r["url"])) or {}
        r["domain"] = (urlsplit(r["url"]).hostname or "").lower().removeprefix("www.")
        r["result_type"] = result_type(r["url"], i.get("category"), i.get("template"))
        r["retrieved_at"] = collected_at
    if dup:
        notes.append(f"{dup} duplicate result URL(s) were removed (same page with a different scheme, www, slash or tracking parameter).")
    invalid = [x for x in rejected if not x["reason"].startswith("duplicate")]
    if invalid:
        notes.append(f"{len(invalid)} result(s) with a malformed, non-public or unrecognised redirect URL were set aside (listed with the reason); "
                     "their destinations were not guessed.")
    unwrapped = sum(1 for x in results if x.get("unwrapped_from"))
    if unwrapped:
        notes.append(f"{unwrapped} result(s) were search-engine redirect links in a recognised format; their single destination was used.")
    return {"provider": provider, "results": results, "raw_results": raw_results, "rejected_results": rejected[:50],
            "engines_failed": engines_failed, "engines_answered": engines_answered, "partial": bool(engines_failed), "http_status": http_status,
            "raw_count": len(items), "related_searches": related, "features": features, "raw_features": raw,
            "collected_at": collected_at, "query": {"keyword": keyword, "country": country, "lang": lang}, "duplicates_removed": dup, "notes": notes,
            "note": "Positions reflect this provider's ordering (SearXNG / API order), not Google rankings, and can differ from what a user sees on Google."}


def _json_object(resp: httpx.Response, name: str = "The search provider") -> dict:
    """The provider's JSON answer, which must be an object; anything else is a provider failure, never an empty result."""
    try:
        data = resp.json()
    except ValueError as exc:
        raise SerpError(f"{name} returned something that is not JSON.", kind="invalid_json") from exc
    if not isinstance(data, dict):
        raise SerpError(f"{name} returned JSON of an unexpected shape ({type(data).__name__}, not an object).", kind="invalid_json")
    return data


def fetch_problem(status: int | None, error: str | None, is_html: bool) -> tuple[str, str]:
    """(class, message) for a page that could not be analysed. A failed fetch is never treated as an empty page."""
    err = (error or "").lower()
    if status == 200 and not is_html:
        return "not_html", "Not an HTML page (PDF, image or other file)."
    if "timeout" in err or "timed out" in err:
        return "timeout", "The site did not answer in time."
    if "blocked" in err or "not allowed" in err or "private" in err or "invalid" in err:
        return "blocked_or_invalid", f"Not fetched: {error}."
    if status in (401, 403):
        return "access_denied", f"HTTP {status}: the site refused automated access. Not bypassed."
    if status in (418, 429):
        return "rate_limited", f"HTTP {status}: the site limited automated requests. Not retried aggressively."
    if status == 404 or status == 410:
        return "not_found", f"HTTP {status}: the page does not exist."
    if status and status >= 500:
        return "server_error", f"HTTP {status}: the site had a server error."
    if status and 300 <= status < 400:
        return "redirect_problem", f"HTTP {status}: the redirect could not be followed."
    return "network_error", f"Could not fetch: {error or ('HTTP ' + str(status) if status else 'no answer')}."


def _org_names(items: list) -> list[str]:
    out: list[str] = []

    def walk(x, depth=0):
        if depth > 6:
            return
        if isinstance(x, list):
            for y in x:
                walk(y, depth + 1)
        elif isinstance(x, dict):
            t = x.get("@type")
            ts = t if isinstance(t, list) else [t]
            if any(str(v) in ("Organization", "LocalBusiness", "ProfessionalService", "Corporation") for v in ts) and isinstance(x.get("name"), str):
                out.append(x["name"].strip())
            for k in ("@graph",):
                if k in x:
                    walk(x[k], depth + 1)
    walk(items)
    return out


def _top_types(items: list) -> list[str]:
    out = []
    for x in items:
        nodes = x.get("@graph") if isinstance(x, dict) and isinstance(x.get("@graph"), list) else [x]
        for n in nodes:
            if isinstance(n, dict):
                t = n.get("@type")
                out += [str(v) for v in (t if isinstance(t, list) else [t]) if v]
    return out


def page_record(parsed, url: str, final_url: str, body: bytes | None = None) -> dict:
    """The facts the SERP comparison needs from one parsed page (competitor or target)."""
    host = urlsplit(final_url).hostname
    links = [lk for lk in parsed.links if lk.get("kind", "a") == "a"]
    heads = parsed.headings[:80]
    text = parsed.text[:30000]
    found = validate_jsonld(parsed.jsonld) if parsed.jsonld else {"findings": []}
    return {"status": 200, "title": parsed.title, "meta_description": parsed.meta_description, "word_count": parsed.word_count,
            "headings": heads, "text": text, "schema_types": list(dict.fromkeys(all_types(parsed.jsonld) + list(parsed.microdata_types or []))),
            "schema_top_level": _top_types(parsed.jsonld), "schema_findings": found["findings"][:20], "schema_org_names": _org_names(parsed.jsonld),
            "images": len(parsed.images), "internal_links": sum(1 for lk in links if urlsplit(lk["url"]).hostname == host),
            "external_links": sum(1 for lk in links if urlsplit(lk["url"]).hostname != host),
            "cta_count": len({(lk.get("anchor") or "").strip().lower() for lk in links if insight.CTA_TEXT.search(lk.get("anchor") or "")}),
            "trust_signals": [k for k, rx in insight.TRUST_PATTERNS.items() if rx.search(text)],
            "has_breadcrumb": bool(body and re.search(rb"breadcrumb", body[:600_000], re.I)) or "BreadcrumbList" in all_types(parsed.jsonld),
            "visible_faq": any(insight.FAQ_HEAD.search(h.get("text") or "") and h.get("level", 9) <= 4 for h in heads)
                           or sum(1 for h in heads if (h.get("text") or "").strip().endswith("?")) >= 3,  # headings phrased as questions, with "?"
            "address_found": bool(insight.ADDRESS.search(text)), "canonical": parsed.canonical, "final_url": final_url,
            "internal_link_urls": list(dict.fromkeys(dedupe_key(lk["url"]) for lk in links if urlsplit(lk["url"]).hostname == host))[:400],
            "jsonld_blocks": list(getattr(parsed, "jsonld_blocks", []) or [])[:10],
            "redirected": dedupe_key(final_url) != dedupe_key(url), "fetch": {"ok": True, "class": "ok", "message": "Fetched and analysed live."}}


async def fetch_pages(urls: list[str], limit: int = 10) -> dict[str, dict]:
    """Fetch and parse result pages through the SSRF-safe fetcher (one retry; a refusal or block is reported, never bypassed)."""
    out: dict[str, dict] = {}
    async with Fetcher(timeout_s=15, retries=1, delay_s=0.2, concurrency=5) as fetcher:
        async def one(url: str) -> None:
            try:
                res = await fetcher.fetch_following(url, max_body=3_000_000)
            except Exception as exc:  # noqa: BLE001 - an unexpected fetch failure is recorded for this URL, the others continue
                out[url] = {"status": None, "error": f"{type(exc).__name__}", "fetch": {"ok": False, "class": "network_error", "message": "Could not fetch the page."}}
                return
            if res.status == 200 and res.is_html:
                final = res.final_url or url
                p = await asyncio.to_thread(parse_html, res.body, final, res.headers.get("content-type", ""))
                out[url] = page_record(p, url, final, res.body)
            else:
                cls, msg = fetch_problem(res.status, res.error, res.is_html)
                out[url] = {"status": res.status, "error": res.error or f"HTTP {res.status}", "fetch": {"ok": False, "class": cls, "message": msg}}
        await asyncio.gather(*(one(u) for u in urls[:limit]))
    return out


def estimate_difficulty(keyword: str, results: list[dict], pages: dict[str, dict], site_domain: str | None = None) -> dict:
    """QRM's estimated difficulty for one keyword (same calculation as the SERP Analyzer), for callers that need only the score."""
    return analyse(keyword, results, pages, None, None, site_domain=site_domain, provider="searxng")["difficulty"]


def analyse(keyword: str, results: list[dict], pages: dict[str, dict], features: list[str] | None = None, my_url: str | None = None, *,
            site_domain: str | None = None, mine: dict | None = None, target_status: dict | None = None, provider: str = "manual",
            raw_features: dict | None = None, search_ok: bool = True, collected_at: str | None = None, site_pages: list[dict] | None = None,
            market: dict | None = None) -> dict:
    """Compare the ranking pages with each other and with the user's target page.

    ``mine`` is the analysed target page (live fetch or crawl copy); when omitted it is taken from ``pages[my_url]``. The user's own
    domain (``site_domain``) is never counted as a competitor. ``market`` is the selected project's target SEO market (places, region,
    country, language): results from another country are then irrelevant and local relevance uses the market's places.
    """
    parts = insight.keyword_parts(keyword, tuple((market or {}).get("places") or ()))
    if mine is None and my_url and (pages.get(my_url) or {}).get("status") == 200:
        mine = pages[my_url]
    rows = []
    canon_seen: dict[str, int] = {}
    for r in results:
        p = pages.get(r["url"], {})
        ok = p.get("status") == 200
        title = p.get("title") or r.get("title") or ""
        canon = dedupe_key(normalize_url(p.get("canonical") or "") or r["url"]) if ok else None
        dup_of = canon_seen.get(canon) if canon else None
        if canon and dup_of is None:
            canon_seen[canon] = r["position"]
        rows.append({**r, "domain": urlsplit(r["url"]).hostname, "fetched": ok and dup_of is None, "error": p.get("error"),
                     "fetch": p.get("fetch") or ({"ok": False, "class": "not_requested", "message": "Not fetched (only the top results are fetched)."} if not p else None),
                     "title": title, "title_length": len(title), "meta_description": p.get("meta_description") or r.get("snippet"),
                     "word_count": p.get("word_count"), "h1": next((h["text"] for h in p.get("headings", []) if h["level"] == 1), None),
                     "h2_count": sum(1 for h in p.get("headings", []) if h["level"] == 2) if ok else None,
                     "schema_types": p.get("schema_types", []), "images": p.get("images"), "is_homepage": urlsplit(r["url"]).path in ("", "/"),
                     "final_url": p.get("final_url"), "redirected": p.get("redirected"), "canonical": p.get("canonical"),
                     "duplicate_of_position": dup_of, "_page": p if ok else {}})
    if mine is not None:
        mine = {**mine, "h1": next((h["text"] for h in mine.get("headings", []) if h["level"] == 1), mine.get("h1"))}
        mine["page_type"] = insight.page_type(my_url or "", mine.get("title"), mine)[0]
    # first pass for page types and relevance, then intent, then the final classification that depends on intent
    insight.classify(rows, parts, None, site_domain, market)
    intent_res = insight.intent(keyword, rows, parts)
    classification = insight.classify(rows, parts, intent_res["intent"], site_domain, market)
    for r in rows:
        if r["duplicate_of_position"]:
            r["included"], r["inclusion_reason"] = False, f"same page (canonical URL) as result #{r['duplicate_of_position']}"
    comp = [r for r in rows if r["included"]]
    counts = [r["_page"]["word_count"] for r in comp if r["_page"].get("word_count")]
    content = insight.content_comparison(rows, mine, parts, intent_res, my_url)
    schema = insight.schema_review(mine, rows, intent_res["intent"])
    own = insight.own_pages(rows, my_url)
    collected = insight.collected_label(collected_at)
    base_recs = insight.recommendations(my_url, mine, target_status or {}, parts, intent_res, content, schema, own, collected)
    ctx = improve.context(my_url, keyword, parts, intent_res, mine, content, schema, own, rows, site_pages, collected)
    recs = improve.build(base_recs, ctx)
    heading_docs = [" . ".join(h["text"] for h in r["_page"].get("headings", []) if h["level"] in (2, 3)) for r in comp]
    title_terms = Counter(t for r in rows if r["included"] for t in set(content_tokens(r["title"])))
    questions = list(dict.fromkeys(h["text"] for r in comp for h in r["_page"].get("headings", [])
                                   if insight.real_question(h["text"])))[:20]
    schema_counts = Counter(t for r in comp for t in r["_page"].get("schema_types", []))
    for r in rows:
        r.pop("_page", None)
    target = None
    if my_url:
        target = {"url": my_url, **(target_status or {}), "analysed": mine is not None}
        if mine is not None:
            target.update(title=mine.get("title"), h1=mine.get("h1"), word_count=mine.get("word_count"), page_type=mine.get("page_type"),
                          h2=[h["text"] for h in mine.get("headings", []) if h["level"] == 2][:20], schema_types=mine.get("schema_types", []),
                          cta_count=mine.get("cta_count"), trust_signals=mine.get("trust_signals"),
                          meta_description=mine.get("meta_description"), keyword_in_title=not insight.missing_topic_words(parts, mine.get("title")))
    fetched_ok = [r for r in rows if r.get("fetch") and r["fetch"].get("ok")]
    failed = [r for r in rows if r.get("fetch") and not r["fetch"].get("ok") and r["fetch"].get("class") != "not_requested"]
    return {
        "keyword": keyword, "keyword_parts": parts, "intent": intent_res, "features": features or [],
        "serp_features": insight.features(provider, raw_features, search_ok), "results": rows, "classification": classification,
        "result_types": dict(Counter(r["page_type"] for r in rows)), "target": target, "own_pages": own,
        "summary": {
            "pages_analysed": len(comp), "results_collected": len(rows),
            "avg_word_count": round(sum(counts) / len(counts)) if counts else None,
            "median_word_count": sorted(counts)[len(counts) // 2] if counts else None,
            "avg_title_length": round(sum(len(r["title"]) for r in rows) / len(rows)) if rows else None,
            "common_title_terms": [{"term": t, "results": c} for t, c in title_terms.most_common(12) if c > 1],
            "schema_types": dict(schema_counts.most_common(12)),
        },
        "heading_topics": tfidf_terms(heading_docs, limit=25) if heading_docs else [], "questions": questions,
        "content": content, "content_gaps": content, "schema": schema, "recommendations": recs,
        "page_snapshot": improve.snapshot(my_url, mine, ctx), "link_candidates": improve.link_candidates(ctx),
        "difficulty": insight.difficulty(rows, parts, intent_res["intent"]),
        "data_quality": {
            "provider": provider, "collected_at": collected_at, "results_collected": len(rows),
            "pages_fetched": len(fetched_ok), "pages_failed": [{"position": r["position"], "url": r["url"], "reason": r["fetch"]["message"], "class": r["fetch"]["class"]}
                                                             for r in failed],
            "included_in_competitor_metrics": len(comp),
            "not_available": ["Search volume", "Backlinks", "Domain authority", "Click-through rate", "Google's exact ranking positions"],
            "limitations": ["Results come from " + PROVIDERS.get(provider, provider) + " and are not verified Google rankings; they can differ by location, device and personalisation.",
                            "Difficulty, intent and gaps are rule-based estimates made by this platform, shown with their evidence.",
                            "Pages that block automated access are listed as failed; they are never treated as empty pages."],
        },
    }
