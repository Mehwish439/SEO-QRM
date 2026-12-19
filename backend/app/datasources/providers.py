"""Google Autocomplete, Wikipedia Pageviews, custom API providers and the Search Console status card."""
from __future__ import annotations

import asyncio
import base64
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote, urljoin

from .base import COUNTRIES, LANGUAGES, Field, Item, Provider, SourceError, check_url, json_body, refresh_field, request
from .mapping import MAPPING_FIELDS, map_items

AUTOCOMPLETE_ENDPOINTS = (("https://suggestqueries.google.com/complete/search", "suggestqueries.google.com (Firefox client)"),
                          ("https://www.google.com/complete/search", "www.google.com (Chrome client)"))
AUTOCOMPLETE_HOSTS = ("suggestqueries.google.com", "www.google.com")
WIKI_HOSTS = ("wikimedia.org",)
WIKI_BASE = "https://wikimedia.org/api/rest_v1/metrics/pageviews"
BLOCKED_HEADERS = {"host", "content-length", "transfer-encoding", "connection", "cookie", "proxy-authorization", "te", "upgrade", "keep-alive"}


class GoogleAutocomplete(Provider):
    type = "google_autocomplete"
    name = "Google Autocomplete"
    description = "Search suggestions Google shows while people type. Shows what people search for, not how often."
    category = "keywords"
    icon = "search"
    metric = "suggestion"
    fields = (
        Field("endpoint", "Endpoint", "select", required=True, default=AUTOCOMPLETE_ENDPOINTS[0][0], options=AUTOCOMPLETE_ENDPOINTS),
        Field("seeds", "Seed keywords", "list", required=True, placeholder="seo agency, local seo", help="Suggestions are collected for each seed (up to 50)."),
        Field("country", "Country", "select", default="US", options=COUNTRIES),
        Field("language", "Language", "select", default="en", options=LANGUAGES),
        Field("max_requests", "Request limit per sync", "number", default=20, min=1, max=100, help="At most this many requests per synchronization."),
        Field("delay_ms", "Delay between requests (ms)", "number", default=500, min=0, max=10000),
        refresh_field("1440"),
    )
    warnings = ("Google's suggestion endpoint is public but unofficial: it can change or rate-limit without notice. Suggestions carry no search volume.",)

    def check(self, config, creds):
        check_url(config["endpoint"], AUTOCOMPLETE_HOSTS)
        return config

    async def fetch(self, config, creds):
        out = []
        client = "firefox" if "suggestqueries" in config["endpoint"] else "chrome"
        for i, seed in enumerate((config.get("seeds") or [])[: int(config.get("max_requests") or 20)]):
            if i and config.get("delay_ms"):
                await asyncio.sleep(float(config["delay_ms"]) / 1000)
            resp = await request("GET", check_url(config["endpoint"], AUTOCOMPLETE_HOSTS),
                                 params={"client": client, "q": seed, "hl": config.get("language") or "en", "gl": (config.get("country") or "US").lower()})
            data = json_body(resp)
            out.append({"seed": seed, "suggestions": data[1] if isinstance(data, list) and len(data) > 1 and isinstance(data[1], list) else []})
        return out

    def normalize(self, raw, config):
        items = []
        for r in raw:
            for pos, s in enumerate(r["suggestions"], 1):
                if isinstance(s, str) and s.strip():
                    items.append(Item(metric="suggestion", term=s.strip()[:500], geo=(config.get("country") or "US").upper(), language=config.get("language"),
                                      raw={"seed": r["seed"], "position": pos}))
        return items


class WikipediaPageviews(Provider):
    type = "wikipedia_pageviews"
    name = "Wikipedia Pageviews"
    description = "Daily views of Wikipedia articles from the free Wikimedia REST API: a public signal of topic interest."
    category = "traffic"
    icon = "book"
    metric = "pageviews"
    docs_url = "https://doc.wikimedia.org/generated-data-platform/aqs/analytics-api/"
    fields = (
        Field("project", "Wikipedia project", "text", required=True, default="en.wikipedia", placeholder="en.wikipedia"),
        Field("articles", "Articles", "list", required=True, placeholder="Search_engine_optimization, Web_design",
              help="Article titles as in the Wikipedia URL (up to 20)."),
        Field("access", "Access", "select", default="all-access", options=(("all-access", "All"), ("desktop", "Desktop"), ("mobile-web", "Mobile web"),
                                                                          ("mobile-app", "Mobile app"))),
        Field("agent", "Visitors", "select", default="user", options=(("user", "People only"), ("all-agents", "Everyone incl. bots"))),
        Field("days", "Days of history", "number", default=30, min=1, max=365),
        refresh_field("1440"),
    )

    def check(self, config, creds):
        p = config["project"]
        if not p.replace(".", "").replace("-", "").isalnum() or "." not in p:
            raise SourceError("Check the highlighted fields.", {"project": "Use a project such as en.wikipedia or fr.wikipedia."})
        config["articles"] = config["articles"][:20]
        return config

    def _url(self, config, article: str) -> str:
        end = datetime.now(UTC).date() - timedelta(days=1)
        start = end - timedelta(days=int(config.get("days") or 30) - 1)
        return (f"{WIKI_BASE}/per-article/{config['project']}/{config.get('access') or 'all-access'}/{config.get('agent') or 'user'}/"
                f"{quote(article.strip().replace(' ', '_'), safe='')}/daily/{start:%Y%m%d}00/{end:%Y%m%d}00")

    async def fetch(self, config, creds):
        out = []
        for a in config.get("articles") or []:
            resp = await request("GET", check_url(self._url(config, a), WIKI_HOSTS))
            out.append({"article": a, "items": (json_body(resp) or {}).get("items") or []})
        return out

    def normalize(self, raw, config):
        items = []
        for r in raw:
            for p in r["items"]:
                ts = str(p.get("timestamp") or "")
                when = datetime.strptime(ts[:8], "%Y%m%d") if len(ts) >= 8 and ts[:8].isdigit() else None
                v = p.get("views")
                items.append(Item(metric="pageviews", term=r["article"].replace("_", " ")[:500], value=float(v) if isinstance(v, int | float) else None,
                                  unit="views per day", language=config["project"].split(".")[0], observed_at=when,
                                  url=f"https://{config['project']}.org/wiki/{quote(r['article'].replace(' ', '_'))}",
                                  raw={"project": p.get("project"), "access": p.get("access"), "agent": p.get("agent"), "timestamp": ts}))
        return items


class CustomApi(Provider):
    type = "custom_api"
    name = "Custom API provider"
    description = "Any JSON API your administrators define. Requests go only to public addresses, without redirects, and responses are read as data only."
    category = "custom"
    icon = "plug"
    multiple = True
    pricing = "free"
    fields = (
        Field("display_name", "Provider name", "text", required=True, placeholder="My keyword API"),
        Field("pricing", "Free or paid", "select", default="free", options=(("free", "Free"), ("free_quota", "Free with quota"), ("paid", "Paid"))),
        Field("base_url", "API base URL", "url", required=True, placeholder="https://api.example.com"),
        Field("endpoint", "API endpoint", "text", placeholder="/v1/trends"),
        Field("method", "HTTP method", "select", default="GET", options=(("GET", "GET"), ("POST", "POST"))),
        Field("auth_type", "Authentication", "select", default="none",
              options=(("none", "None"), ("api_key", "API key"), ("bearer", "Bearer token"), ("basic", "Basic authentication"))),
        Field("api_key_name", "API key parameter / header name", "text", default="X-API-Key", show_when=("auth_type", ("api_key",))),
        Field("api_key_in", "Send API key in", "select", default="header", options=(("header", "Header"), ("query", "Query parameter")),
              show_when=("auth_type", ("api_key",))),
        Field("username", "Username", "text", required=True, show_when=("auth_type", ("basic",))),
        Field("secret", "API key, token or password", "secret", required=True, show_when=("auth_type", ("api_key", "bearer", "basic")),
              help="Stored encrypted and never shown again."),
        Field("headers", "Custom request headers", "keyvalue"),
        Field("params", "Query parameters", "keyvalue"),
        Field("timeout", "Request timeout (seconds)", "number", default=15, min=1, max=60),
        *MAPPING_FIELDS,
        Field("metric", "Data type", "select", default="custom", options=(("custom", "Other"), ("interest", "Search interest"), ("suggestion", "Keyword suggestions"),
                                                                          ("search_volume", "Search volume"), ("pageviews", "Page views"))),
        refresh_field("0"),
    )

    def check(self, config, creds):
        try:
            base = check_url(config["base_url"])
        except SourceError as exc:
            raise SourceError(str(exc), {"base_url": str(exc)}) from exc
        if config.get("endpoint", "").startswith(("http://", "https://", "//")):
            raise SourceError("Check the highlighted fields.", {"endpoint": "Enter a path such as /v1/data; the host comes from the base URL."})
        config["base_url"] = base
        check_url(self.url(config))
        bad = [h["key"] for h in config.get("headers") or [] if h["key"].lower() in BLOCKED_HEADERS or not h["key"].replace("-", "").isalnum()]
        if bad:
            raise SourceError("Check the highlighted fields.", {"headers": f"These headers cannot be set: {', '.join(bad)}"})
        if config.get("auth_type") == "basic" and not config.get("username"):
            raise SourceError("Check the highlighted fields.", {"username": "Required for basic authentication."})
        return config

    def url(self, config) -> str:
        base = config["base_url"].rstrip("/") + "/"
        return urljoin(base, (config.get("endpoint") or "").lstrip("/")) if config.get("endpoint") else config["base_url"]

    async def fetch(self, config, creds):
        url = check_url(self.url(config))
        headers = {h["key"]: h["value"] for h in config.get("headers") or []}
        params = {p["key"]: p["value"] for p in config.get("params") or []}
        secret = creds.get("secret", "")
        auth = config.get("auth_type")
        if auth == "api_key":
            (params if config.get("api_key_in") == "query" else headers)[config.get("api_key_name") or "X-API-Key"] = secret
        elif auth == "bearer":
            headers["Authorization"] = f"Bearer {secret}"
        elif auth == "basic":
            headers["Authorization"] = "Basic " + base64.b64encode(f"{config.get('username', '')}:{secret}".encode()).decode()
        method = config.get("method") or "GET"
        kwargs: dict[str, Any] = {"headers": headers}
        if method == "POST":
            kwargs["json"] = params
        else:
            kwargs["params"] = params
        resp = await request(method, url, [secret], timeout=float(config.get("timeout") or 15), **kwargs)
        return json_body(resp)

    def normalize(self, raw, config):
        return map_items(raw, config, metric=config.get("metric") or "custom", unit=config.get("value_unit") or None)


class SearchConsole(Provider):
    """Status card for the existing Search Console integration: configured and synced on its own page, not duplicated here."""

    type = "search_console"
    name = "Google Search Console"
    description = "Your site's real queries, clicks, impressions and positions. Connected with Google sign-in on the Search Console page."
    category = "search_console"
    icon = "chart"
    metric = "search_performance"
    managed = True
