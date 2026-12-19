"""Built-in plugins. Each was written against the vendor's public API documentation and is covered by mocked-HTTP tests only;
none has been run against a live account (see KNOWN_LIMITATIONS.md)."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from urllib.parse import quote

from .base import Plugin, PluginError, PluginField, http, register, safe_url

SHOPIFY_API_VERSION = "2025-10"  # Shopify retires versions about a year after release; update when needed
_SHOP_RE = re.compile(r"^[a-z0-9][a-z0-9\-]*\.myshopify\.com$")


@register
class WordPress(Plugin):
    id, name, category = "wordpress", "WordPress", "cms"
    description = "Read-only access to the pages and posts of a WordPress site through its REST API (application password). For AI recommendations with approval-based publishing use AI Optimization → WordPress Automation."
    fields = (PluginField("site_url", "Site address", placeholder="https://example.com"), PluginField("username", "Username"),
              PluginField("app_password", "Application password", secret=True))
    docs_url = "https://developer.wordpress.org/rest-api/"
    limitations = "Read-only. Needs the REST API enabled and an application password (WordPress 5.6+). Edits are not written back."
    can_import = True

    # Reuses the WordPress Automation client (app/wordpress), which keeps sub-directory installs such as
    # https://example.com/blog, falls back to ?rest_route= without pretty permalinks and says where an HTTP 401 came from.
    @staticmethod
    def _client(c):
        from ..wordpress.client import WpClient, WPError
        try:
            return WpClient(c["site_url"], c["username"], c["app_password"])
        except WPError as exc:
            raise PluginError(str(exc)) from exc

    async def test(self, creds, config):
        from ..wordpress.client import WPError
        from ..wordpress.sync import _root
        client = self._client(creds)
        try:
            root = await _root(client)
            me, _ = await client.get_json("/wp/v2/users/me", {"context": "edit"})
        except WPError as exc:
            raise PluginError(str(exc)) from exc
        name = root.get("name") or client.base
        return {"ok": True, "message": f"Connected to “{name}” ({client.base}) as {(me or {}).get('name') or creds['username']}."}

    async def import_data(self, creds, config):
        from ..wordpress.client import WPError
        client, out = self._client(creds), {}
        try:
            for kind in ("pages", "posts"):
                data, headers = await client.get_json(f"/wp/v2/{kind}", {"per_page": 100, "_fields": "link,title,modified,status"})
                items = [{"url": i.get("link"), "title": (i.get("title") or {}).get("rendered"), "modified": i.get("modified"), "status": i.get("status")}
                         for i in data if isinstance(i, dict)] if isinstance(data, list) else []
                out[kind] = {"count": len(items), "total": int(headers.get("x-wp-total", len(items))), "items": items[:100]}
        except WPError as exc:
            raise PluginError(str(exc)) from exc
        return {"message": f"Imported {out['pages']['count']} pages and {out['posts']['count']} posts (first 100 of each).", "inventory": out}


@register
class Shopify(Plugin):
    id, name, category = "shopify", "Shopify", "ecommerce"
    description = "Read-only product and page inventory from a Shopify store (custom-app Admin API token)."
    fields = (PluginField("shop_domain", "Store domain", placeholder="your-store.myshopify.com"),
              PluginField("admin_token", "Admin API access token", secret=True))
    docs_url = "https://shopify.dev/docs/api/admin-rest"
    limitations = "Read-only. The token needs read_products and read_content scopes. Domain must be the *.myshopify.com address."
    can_import = True

    def _base(self, creds):
        shop = creds["shop_domain"].strip().lower().removeprefix("https://").rstrip("/")
        if not _SHOP_RE.match(shop):
            raise PluginError("Store domain must look like your-store.myshopify.com.")
        return f"https://{shop}/admin/api/{SHOPIFY_API_VERSION}"

    async def test(self, creds, config):
        resp = await http("GET", f"{self._base(creds)}/shop.json", [creds["admin_token"]], headers={"X-Shopify-Access-Token": creds["admin_token"]})
        return {"ok": True, "message": f"Connected to {resp.json().get('shop', {}).get('name', 'the store')}."}

    async def import_data(self, creds, config):
        h, base, s = {"X-Shopify-Access-Token": creds["admin_token"]}, self._base(creds), [creds["admin_token"]]
        products = (await http("GET", f"{base}/products/count.json", s, headers=h)).json().get("count")
        pages = (await http("GET", f"{base}/pages.json?fields=title,handle,updated_at&limit=100", s, headers=h)).json().get("pages", [])
        return {"message": f"{products} products and {len(pages)} content pages found.", "inventory": {"products": products, "pages": pages[:100]}}


@register
class BingWebmaster(Plugin):
    id, name, category = "bing_webmaster", "Bing Webmaster Tools", "search"
    description = "Verifies a Bing Webmaster API key and lists the sites it can access."
    fields = (PluginField("api_key", "Bing Webmaster API key", secret=True),)
    docs_url = "https://learn.microsoft.com/en-us/bingwebmaster/getting-access"
    limitations = "Connection check and site list only. Bing requires the key in the query string. Traffic/crawl-stat import is not implemented."
    can_import = True

    async def _sites(self, creds):
        url = f"https://ssl.bing.com/webmaster/api.svc/json/GetUserSites?apikey={quote(creds['api_key'], safe='')}"
        data = (await http("GET", url, [creds["api_key"]])).json()
        return [s.get("Url") for s in data.get("d", []) if isinstance(s, dict)]

    async def test(self, creds, config):
        sites = await self._sites(creds)
        return {"ok": True, "message": f"API key accepted. {len(sites)} site(s) visible."}

    async def import_data(self, creds, config):
        sites = await self._sites(creds)
        return {"message": f"{len(sites)} verified site(s) found.", "inventory": {"sites": sites}}


@register
class Webhook(Plugin):
    id, name, category = "webhook", "Custom webhook", "custom"
    description = "Sends audit alerts (score drops, new critical issues, downtime) as JSON to any URL, e.g. Slack-compatible endpoints, Zapier or your own API."
    fields = (PluginField("url", "Webhook URL", placeholder="https://hooks.example.com/..."),
              PluginField("secret", "Signing secret (optional)", secret=True, required=False))
    limitations = "Each alert is POSTed once, with an X-QRM-Signature HMAC-SHA256 header when a secret is set. No retries."
    can_notify = True

    def _headers(self, creds, body: bytes):
        h = {"Content-Type": "application/json"}
        if creds.get("secret"):
            h["X-QRM-Signature"] = "sha256=" + hmac.new(creds["secret"].encode(), body, hashlib.sha256).hexdigest()
        return h

    async def notify(self, creds, config, payload):
        body = json.dumps(payload, default=str).encode()
        await http("POST", safe_url(creds["url"]), [creds.get("secret", "")], content=body, headers=self._headers(creds, body))

    async def test(self, creds, config):
        await self.notify(creds, config, {"event": "ping", "source": "QRM SEO Platform"})
        return {"ok": True, "message": "Test event delivered."}


class _Managed(Plugin):
    """Integrations configured elsewhere in the app; the plugin page shows their status and links to the right screen."""
    status = "managed"
    where: str = ""

    async def test(self, creds, config):
        raise PluginError(f"Configure this integration at {self.where}.")


@register
class SearchConsole(_Managed):
    id, name, category = "google_search_console", "Google Search Console", "search"
    description = "OAuth connection, property list and performance sync (or CSV import)."
    where = "Search Console"
    limitations = "Requires a Google Cloud OAuth client set by the administrator in Settings."


@register
class PageSpeed(_Managed):
    id, name, category = "google_pagespeed", "Google PageSpeed Insights", "performance"
    description = "Lighthouse lab data and Core Web Vitals field data for URLs."
    where = "Page Speed / Settings"
    limitations = "Free API key recommended; the shared anonymous quota is easily exhausted."


@register
class GA4(_Managed):
    id, name, category = "google_analytics_4", "Google Analytics 4", "analytics"
    description = "Import website traffic and conversion data (read-only, Google Analytics Data API)."
    where = "Settings → Integrations → Google Analytics 4"
    limitations = ("Read-only (analytics.readonly). Uses the same Google OAuth client as Search Console; the Google Analytics Data API "
                   "and Admin API must be enabled in that Cloud project.")


@register
class GBP(Plugin):
    id, name, category = "google_business_profile", "Google Business Profile", "local"
    description = "Listing data and reviews."
    status = "planned"
    limitations = "Not implemented: Google gates the Business Profile APIs behind an access application."
