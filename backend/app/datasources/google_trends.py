"""Google Trends: Trending Now RSS (free, no key), the official Trends API (alpha, by invitation) or an unofficial connector."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from lxml import etree

from .base import COUNTRIES, LANGUAGES, Field, Item, Provider, SourceError, check_url, json_body, refresh_field, request
from .mapping import MAPPING_FIELDS, map_items

RSS_DEFAULT_URL = "https://trends.google.com/trending/rss"
RSS_HOSTS = ("trends.google.com",)
OFFICIAL_HOSTS = (".googleapis.com",)
HT = "https://trends.google.com/trending/rss"
_SAFE_XML = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False, load_dtd=False)

METHODS = (("rss", "Google Trending Now RSS (free, no API key)"),
           ("official", "Google Trends official API (alpha access required)"),
           ("unofficial", "Unofficial Google Trends connector (unreliable)"))


def parse_rss(xml: bytes) -> etree._Element:
    """Validate a Trending Now feed: non-empty, well-formed XML, an <rss> root with a <channel>. Raises SourceError(kind=...)."""
    if not (xml or b"").strip():
        raise SourceError("The feed returned an empty response; nothing was stored.", kind="empty_response")
    try:
        root = etree.fromstring(xml, parser=_SAFE_XML)
    except etree.XMLSyntaxError as exc:
        raise SourceError("The feed is not valid RSS (the XML could not be parsed).", kind="invalid_xml") from exc
    if root is None or etree.QName(root).localname != "rss" or root.find("channel") is None:
        raise SourceError("The feed is not valid RSS (no <rss><channel> element).", kind="invalid_xml")
    return root


def _approx(label: str | None) -> float | None:
    """'200K+' -> 200000. A lower bound Google publishes for the trend, not an exact search volume."""
    if not label:
        return None
    s = label.strip().rstrip("+").replace(",", "").upper()
    mult = 1_000_000 if s.endswith("M") else 1_000 if s.endswith("K") else 1
    try:
        return float(s.rstrip("KM")) * mult
    except ValueError:
        return None


class GoogleTrends(Provider):
    type = "google_trends"
    name = "Google Trends"
    description = "Daily trending searches per country from Google's free Trending Now RSS feed, or search interest from the Trends API when you have access."
    category = "trends"
    icon = "trending"
    metric = "trending_search"
    docs_url = "https://trends.google.com/trending"
    fields = (
        Field("method", "Integration method", "select", required=True, default="rss", options=METHODS),
        Field("rss_url", "RSS feed URL", "url", default=RSS_DEFAULT_URL, show_when=("method", ("rss",)),
              help="The official Trending Now feed. The country and language below are added to it."),
        Field("country", "Country / region", "select", required=True, default="US", options=COUNTRIES),
        Field("language", "Language", "select", default="en", options=LANGUAGES),
        Field("api_endpoint", "API endpoint", "url", show_when=("method", ("official",)), placeholder="https://trends.googleapis.com/…",
              help="The request URL from Google's alpha documentation. Only *.googleapis.com addresses are accepted."),
        Field("api_auth", "Authentication", "select", default="api_key", options=(("api_key", "API key (?key=)"), ("bearer", "Bearer token")),
              show_when=("method", ("official",))),
        Field("api_key", "API key or token", "secret", show_when=("method", ("official",)), help="Stored encrypted. Not needed for RSS."),
        *[Field(f.name, f.label, f.type, f.required, f.default, f.options, f.help, f.placeholder, show_when=("method", ("official",)))
          for f in MAPPING_FIELDS],
        Field("keywords", "Keywords to track", "list", show_when=("method", ("unofficial",)), placeholder="seo agency, web design",
              help="Up to 5 keywords; interest over the last 12 months (0-100, relative)."),
        refresh_field("720"),
    )
    warnings = ("The RSS feed lists what is trending in a country right now with an approximate traffic band (for example 500+). "
                "It is not search volume and does not cover arbitrary keywords.",
                "The official Trends API is in a closed alpha: you need an invitation from Google and the endpoint from its documentation.",
                "The unofficial connector uses Google's undocumented web endpoints. Google often blocks it (HTTP 429), "
                "it can break without notice and automated use may conflict with Google's terms. Use it at your own risk.")

    def check(self, config: dict[str, Any], creds: dict[str, str]) -> dict[str, Any]:
        method = config.get("method")
        if method == "rss":
            config["rss_url"] = check_url(config.get("rss_url") or RSS_DEFAULT_URL, RSS_HOSTS)
        elif method == "official":
            if not config.get("api_endpoint"):
                raise SourceError("Check the highlighted fields.", {"api_endpoint": "Required for the official API."})
            config["api_endpoint"] = check_url(config["api_endpoint"], OFFICIAL_HOSTS)
            if not creds.get("api_key"):
                raise SourceError("Check the highlighted fields.", {"api_key": "Required for the official API."})
        elif method == "unofficial":
            kws = config.get("keywords") or []
            if not kws:
                raise SourceError("Check the highlighted fields.", {"keywords": "Add at least one keyword."})
            config["keywords"] = kws[:5]
        return config

    # ------------------------------------------------------------------ RSS
    def rss_url(self, config: dict) -> str:
        parts = urlsplit(config.get("rss_url") or RSS_DEFAULT_URL)
        q = {k: v for k, v in parse_qsl(parts.query) if k not in ("geo", "hl")}
        q["geo"] = (config.get("country") or "US").upper()
        if config.get("language"):
            q["hl"] = config["language"]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(q), ""))

    async def fetch(self, config: dict[str, Any], creds: dict[str, str]) -> Any:
        method = config.get("method", "rss")
        if method == "rss":
            url = check_url(self.rss_url(config), RSS_HOSTS)
            resp = await request("GET", url)
            return {"method": "rss", "url": url, "xml": resp.content}
        if method == "official":
            url = check_url(config["api_endpoint"], OFFICIAL_HOSTS)
            key = creds.get("api_key", "")
            if config.get("api_auth") == "bearer":
                resp = await request("GET", url, [key], headers={"Authorization": f"Bearer {key}"})
            else:
                resp = await request("GET", url, [key], params={"key": key})
            return {"method": "official", "url": url, "json": json_body(resp)}
        return {"method": "unofficial", "series": await self._unofficial(config)}

    async def _unofficial(self, config: dict) -> list[dict]:
        geo = (config.get("country") or "US").upper()
        hl = config.get("language") or "en"
        out = []
        for kw in (config.get("keywords") or [])[:5]:
            req = {"comparisonItem": [{"keyword": kw, "geo": geo, "time": "today 12-m"}], "category": 0, "property": ""}
            resp = await request("GET", "https://trends.google.com/trends/api/explore", params={"hl": hl, "tz": "0", "req": json.dumps(req)})
            widgets = (json_body(resp, strip_prefix=True) or {}).get("widgets") or []
            ts = next((w for w in widgets if w.get("id") == "TIMESERIES"), None)
            if not ts:
                raise SourceError("Google returned no interest-over-time data for this request.")
            resp = await request("GET", "https://trends.google.com/trends/api/widgetdata/multiline",
                                 params={"hl": hl, "tz": "0", "req": json.dumps(ts.get("request")), "token": ts.get("token")})
            out.append({"keyword": kw, "geo": geo, "data": ((json_body(resp, strip_prefix=True) or {}).get("default") or {}).get("timelineData") or []})
        return out

    def normalize(self, raw: Any, config: dict[str, Any]) -> list[Item]:
        geo, lang = (config.get("country") or "US").upper(), config.get("language") or None
        if raw.get("method") == "rss":
            root = parse_rss(raw.get("xml") or b"")
            items = []
            for it in root.iter("item"):
                title = (it.findtext("title") or "").strip()
                if not title:
                    continue
                label = (it.findtext(f"{{{HT}}}approx_traffic") or "").strip() or None
                when = None
                if it.findtext("pubDate"):
                    try:
                        when = parsedate_to_datetime(it.findtext("pubDate")).astimezone(UTC).replace(tzinfo=None)
                    except (TypeError, ValueError):
                        when = None
                news = [{"title": n.findtext(f"{{{HT}}}news_item_title"), "url": n.findtext(f"{{{HT}}}news_item_url"),
                         "source": n.findtext(f"{{{HT}}}news_item_source")} for n in it.findall(f"{{{HT}}}news_item")][:3]
                items.append(Item(metric="trending_search", term=title[:500], value=_approx(label), value_label=label, unit="approx. searches (lower bound)",
                                  geo=geo, language=lang, observed_at=when, url=(news[0]["url"] if news else None),
                                  raw={"approx_traffic": label, "pubDate": it.findtext("pubDate"), "news": news, "feed": raw.get("url")}))
            return items
        if raw.get("method") == "official":
            return map_items(raw["json"], config, metric="interest", geo=geo, language=lang, unit=config.get("value_unit") or "relative interest (0-100)")
        items = []
        for s in raw.get("series") or []:
            for p in s.get("data") or []:
                vals = p.get("value") or []
                v = vals[0] if vals and isinstance(vals[0], int | float) else None
                when = None
                try:
                    when = datetime.fromtimestamp(int(p.get("time")), UTC).replace(tzinfo=None) if p.get("time") else None
                except (TypeError, ValueError, OverflowError):
                    when = None
                items.append(Item(metric="interest", term=s["keyword"][:500], value=v, value_label=None if v is not None else "Not available",
                                  unit="relative interest (0-100)", geo=s.get("geo"), language=lang, observed_at=when,
                                  raw={"formattedTime": p.get("formattedTime"), "isPartial": p.get("isPartial"), "connector": "unofficial"}))
        return items
