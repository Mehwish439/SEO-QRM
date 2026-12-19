"""SERP providers and analysis.

Only sources that permit programmatic access are supported: a self-hosted SearXNG instance, the
Google Programmable Search JSON API, the Brave Search API, or URLs supplied manually by the user.
Search-result pages of Google/Bing are never scraped directly.
"""
from __future__ import annotations

import asyncio
import re
import time
from collections import Counter
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx

from ..audit.schema_validator import all_types, validate_jsonld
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
    pass


TRACKING_PARAMS = re.compile(r"^(utm_\w+|gclid|fbclid|msclkid|mc_cid|mc_eid|ref|ref_src|srsltid)$", re.I)


def dedupe_key(url: str) -> str:
    """Identity of a result URL: scheme, ``www.``, trailing slash, fragment and tracking parameters are ignored."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    query = "&".join(sorted(q for q in parts.query.split("&") if q and not TRACKING_PARAMS.match(q.split("=")[0])))
    return f"{host}{parts.path.rstrip('/') or '/'}{'?' + query if query else ''}"


def clean_results(items: list[dict], num: int) -> tuple[list[dict], int]:
    """Normalise, drop invalid URLs and remove duplicates (first position wins). Returns (results, duplicates_removed)."""
    seen: set[str] = set()
    results, dup = [], 0
    for item in items:
        url = normalize_url(item.get("url") or "")
        if not url or urlsplit(url).scheme not in ("http", "https"):
            continue
        key = dedupe_key(url)
        if key in seen:
            dup += 1
            continue
        seen.add(key)
        if len(results) < num:
            results.append({"position": len(results) + 1, "url": url, "title": (item.get("title") or "").strip(), "snippet": (item.get("snippet") or "").strip(),
                            "source": item.get("source") or None})
    return results, dup


CACHE_TTL = 1800  # seconds: the same query in the same market is answered from memory for 30 minutes (results are dated)
_CACHE: dict[tuple, tuple[float, dict]] = {}
_HEALTH: dict[str, dict] = {}
RESULT_TYPES = {"news": "news", "videos": "video", "images": "image", "map": "map", "social media": "social", "it": "technical",
                "science": "academic", "files": "file", "music": "music"}
VIDEO_HOSTS = ("youtube.com", "vimeo.com", "tiktok.com", "dailymotion.com")
SOCIAL_HOSTS = ("facebook.com", "instagram.com", "linkedin.com", "x.com", "twitter.com", "pinterest.com")
FORUM_HOSTS = ("reddit.com", "quora.com", "stackexchange.com", "stackoverflow.com")


def make_client() -> httpx.AsyncClient:  # tests replace this to inject a mock transport
    return httpx.AsyncClient(timeout=20)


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


def _record(provider: str, ok: bool, error: str | None = None, results: int | None = None) -> None:
    h = _HEALTH.setdefault(provider, {"provider": provider, "last_ok_at": None, "last_error_at": None, "last_error": None,
                                      "consecutive_failures": 0, "empty_answers": 0, "last_results": None})
    now = datetime.now(UTC).isoformat(timespec="seconds")
    if ok:
        h.update(last_ok_at=now, consecutive_failures=0, last_results=results)
        if not results:
            h["empty_answers"] += 1
    else:
        h.update(last_error_at=now, last_error=(error or "")[:300], consecutive_failures=h["consecutive_failures"] + 1)


def health(provider: str | None = None) -> dict:
    """Search-provider health seen by this server process since it started: last success, last error, failures in a row."""
    if provider:
        h = dict(_HEALTH.get(provider) or {"provider": provider, "last_ok_at": None, "last_error_at": None, "last_error": None,
                                           "consecutive_failures": 0, "empty_answers": 0, "last_results": None})
        h["status"] = ("not_checked" if not h["last_ok_at"] and not h["last_error_at"] else
                       "failing" if h["consecutive_failures"] >= 3 else "degraded" if h["consecutive_failures"] or h["last_results"] == 0 else "ok")
        h["scope"] = "Since the server started (not stored)."
        return h
    return {p: health(p) for p in _HEALTH}


def clear_cache() -> None:
    _CACHE.clear()


async def search(settings: dict, keyword: str, country: str = "us", lang: str = "en", num: int = 10, *, use_cache: bool = True) -> dict:
    """Query the configured provider, with a short cache and one retry for transient failures or an empty answer.

    Returns {provider, results:[{position,url,domain,title,snippet,source,result_type,retrieved_at}], related_searches, features,
    raw_features, collected_at, cached, attempts, ...}. Positions are the order in this provider's response, never a Google ranking,
    and no search volume is derived from search results."""
    provider = settings.get("provider", "none")
    key = (provider, (settings.get("searxng_url") or "").rstrip("/"), keyword.strip().lower(), country.lower(), lang.lower(), num)
    hit = _CACHE.get(key) if use_cache else None
    if hit and time.monotonic() - hit[0] < CACHE_TTL:
        return {**hit[1], "cached": True}
    attempts = 0
    while True:
        attempts += 1
        try:
            out = await _search_once(settings, keyword, country, lang, num)
        except SerpError as exc:
            transient = any(w in str(exc) for w in ("timeout", "HTTP 5", "HTTP 429", "Could not reach"))
            if provider != "none" and transient and attempts == 1:
                await _pause(2.0)
                continue
            _record(provider, False, str(exc))
            raise
        if not out["results"] and provider == "searxng" and attempts == 1:  # SearXNG engines sometimes answer empty for a moment
            await _pause(2.0)
            continue
        break
    if not out["results"]:
        out["notes"].append("The search provider returned no results for this query, also after one retry. This is not evidence that nobody ranks.")
    out.update(attempts=attempts, cached=False)
    _record(provider, True, results=len(out["results"]))
    if out["results"]:
        _CACHE[key] = (time.monotonic(), out)
    return out


async def _search_once(settings: dict, keyword: str, country: str = "us", lang: str = "en", num: int = 10) -> dict:
    provider = settings.get("provider", "none")
    collected_at = datetime.now(UTC).isoformat(timespec="seconds")
    notes: list[str] = []
    related: list[str] = []
    async with make_client() as client:
        try:
            if provider == "searxng":
                base = (settings.get("searxng_url") or "").rstrip("/")
                if not base:
                    raise SerpError("SearXNG URL is not configured")
                r = await client.get(f"{base}/search", params={"q": keyword, "format": "json", "language": f"{lang}-{country.upper()}", "safesearch": 0})
                r.raise_for_status()
                data = r.json()
                answered = (data.get("query") or "").strip().lower()
                if answered and answered != keyword.strip().lower():
                    raise SerpError(f"SearXNG answered a different query ('{answered[:80]}'); the results were discarded so queries are never mixed.")
                items = [{"url": i.get("url"), "title": i.get("title"), "snippet": i.get("content"),
                          "source": ", ".join(i.get("engines") or ([i["engine"]] if i.get("engine") else [])),
                          "category": i.get("category"), "template": i.get("template")} for i in data.get("results", [])]
                related = [str(x).strip() for x in data.get("suggestions") or [] if str(x).strip()][:20]
                raw = {k: bool(data.get(k)) for k in ("answers", "infoboxes", "suggestions", "corrections")}
                features = [f for f, k in (("answer box", "answers"), ("knowledge panel", "infoboxes"), ("related searches", "suggestions")) if data.get(k)]
                dead = [e[0] if isinstance(e, list) else str(e) for e in data.get("unresponsive_engines") or []]
                if dead and not items:  # nothing came back because the engines refused (CAPTCHA, suspension): a provider failure, not an empty result
                    why = ", ".join(sorted({f"{e[0]} ({e[1]})" if isinstance(e, list) and len(e) > 1 else str(e[0] if isinstance(e, list) else e)
                                            for e in data.get("unresponsive_engines") or []}))
                    raise SerpError(f"SearXNG returned no results because its search engines did not answer: {why}. "
                                    "Enable other engines in SearXNG or wait for the suspension to end.")
                if dead:
                    notes.append(f"Some SearXNG engines did not answer ({', '.join(sorted(set(dead))[:6])}); the results are partial but were kept.")
                notes.append("SearXNG combines several search engines. Its order is not a verified Google ranking and can differ from what a searcher sees on Google; "
                             "country targeting is approximate (language/region hint only).")
            elif provider == "google_cse":
                if not settings.get("google_cse_key") or not settings.get("google_cse_cx"):
                    raise SerpError("Google Programmable Search key and engine ID (cx) are required")
                r = await client.get("https://www.googleapis.com/customsearch/v1", params={
                    "key": settings["google_cse_key"], "cx": settings["google_cse_cx"], "q": keyword,
                    "gl": country, "hl": lang, "num": min(num, 10)})
                r.raise_for_status()
                data = r.json()
                items = [{"url": i.get("link"), "title": i.get("title"), "snippet": i.get("snippet"), "source": "google_cse"} for i in data.get("items", [])]
                raw = {"spelling": bool(data.get("spelling"))}
                features = ["spelling suggestion"] if data.get("spelling") else []
                notes.append("Programmable Search results can differ from the public Google results page.")
            elif provider == "brave":
                if not settings.get("brave_key"):
                    raise SerpError("Brave Search API key is required")
                r = await client.get("https://api.search.brave.com/res/v1/web/search",
                                     params={"q": keyword, "country": country, "search_lang": lang, "count": min(num, 20)},
                                     headers={"X-Subscription-Token": settings["brave_key"], "Accept": "application/json"})
                r.raise_for_status()
                data = r.json()
                items = [{"url": i.get("url"), "title": i.get("title"), "snippet": i.get("description"), "source": "brave"}
                         for i in (data.get("web") or {}).get("results", [])]
                raw = {k: bool(data.get(k)) for k in ("faq", "infobox", "videos", "news", "discussions", "locations")}
                features = [name for name, key in (("FAQ", "faq"), ("knowledge panel", "infobox"), ("videos", "videos"),
                                                   ("news", "news"), ("discussions", "discussions"), ("local pack", "locations")) if data.get(key)]
                notes.append("Brave Search results are Brave's own ranking, not Google's.")
            else:
                raise SerpError("No SERP provider is configured. Add one in Settings or paste result URLs manually.")
        except httpx.TimeoutException as exc:
            raise SerpError(f"{PROVIDERS.get(provider, provider)} did not answer in time (timeout). Try again in a minute.") from exc
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            hint = " (rate limited: wait before retrying)" if code == 429 else " (the JSON format may be disabled in SearXNG settings.yml)" if code == 403 and provider == "searxng" else ""
            raise SerpError(f"{PROVIDERS.get(provider, provider)} answered HTTP {code}{hint}") from exc
        except httpx.HTTPError as exc:
            raise SerpError(f"Could not reach {PROVIDERS.get(provider, provider)}: {str(exc) or type(exc).__name__}") from exc
        except ValueError as exc:
            raise SerpError(f"{PROVIDERS.get(provider, provider)} returned something that is not JSON.") from exc
    results, dup = clean_results(items, num)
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
    return {"provider": provider, "results": results, "related_searches": related, "features": features, "raw_features": raw, "collected_at": collected_at,
            "query": {"keyword": keyword, "country": country, "lang": lang}, "duplicates_removed": dup, "notes": notes,
            "note": "Positions reflect this provider's ordering, which can differ from what a user sees on Google."}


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
            raw_features: dict | None = None, search_ok: bool = True, collected_at: str | None = None, site_pages: list[dict] | None = None) -> dict:
    """Compare the ranking pages with each other and with the user's target page.

    ``mine`` is the analysed target page (live fetch or crawl copy); when omitted it is taken from ``pages[my_url]``. The user's own
    domain (``site_domain``) is never counted as a competitor.
    """
    parts = insight.keyword_parts(keyword)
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
    insight.classify(rows, parts, None, site_domain)
    intent_res = insight.intent(keyword, rows, parts)
    classification = insight.classify(rows, parts, intent_res["intent"], site_domain)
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
