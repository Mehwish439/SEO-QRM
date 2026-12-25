"""WordPress REST API client (Application Password authentication).

- Connects only through the SSRF-safe client from ``plugins.base`` (public addresses unless private networks are enabled, no
  redirects followed), so a malicious site address cannot reach internal services.
- https is required; plain http is accepted only when the instance allows private networks (local development and tests).
- Errors are classified (auth, permission, not_found, timeout, rate_limited, redirect, api, network) and never contain the
  application password. Read requests are retried on 429/502/503/504 and timeouts, honouring Retry-After; write requests are
  never retried automatically (the publishing code reads the page back instead, so a timed-out write is not sent twice).
"""
from __future__ import annotations

import asyncio
import base64
import re
import time
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx

from ..ai_providers.errors import redact
from ..config import get_settings
from ..plugins import base as plugin_base
from ..security.ssrf import UnsafeURLError, validate_url

APP_PASSWORD_RE = re.compile(r"^[A-Za-z0-9]{24}$")
RETRY_STATUS = {429, 502, 503, 504}
MAX_RETRY_AFTER = 10.0
TYPE_ENDPOINT = {"page": "pages", "post": "posts"}


class WPError(RuntimeError):
    """A WordPress problem to show to the user. ``kind`` drives retry advice in the UI; messages never contain credentials."""

    def __init__(self, message: str, kind: str = "api", status: int | None = None, code: str | None = None) -> None:
        super().__init__(message)
        self.kind, self.status, self.code = kind, status, code


def normalize_base(url: str) -> str:
    """The site address as an absolute URL without query, fragment or trailing slash (sub-directory installs keep their path)."""
    url = (url or "").strip()
    if not url:
        raise WPError("Enter the WordPress site address.", "validation")
    if "://" not in url:
        url = "https://" + url
    p = urlsplit(url)
    allow_private = get_settings().allow_private_networks
    if p.scheme != "https" and not (p.scheme == "http" and allow_private):
        raise WPError("The WordPress site must use https:// (WordPress only accepts Application Passwords over HTTPS).", "validation")
    if p.username or p.password:
        raise WPError("Do not put a username or password in the site address.", "validation")
    path = re.sub(r"/(wp-json|wp-admin|wp-login\.php).*$", "", p.path).rstrip("/")
    clean = urlunsplit((p.scheme, p.netloc.lower(), path, "", ""))
    try:
        validate_url(clean, allow_private)
    except UnsafeURLError as exc:
        raise WPError(f"This address is not allowed: {exc}", "validation") from exc
    return clean


def check_app_password(value: str) -> str:
    """Application Passwords are 24 letters/digits (WordPress shows them in groups of four). Anything else is refused, so a
    primary account password is never sent or stored."""
    compact = re.sub(r"\s+", "", value or "")
    if not APP_PASSWORD_RE.match(compact):
        raise WPError("This is not a WordPress Application Password. Create one in WordPress under Users → Profile → Application "
                      "Passwords (24 characters, shown once). Never enter your main WordPress password here.", "validation")
    return compact


def _auth_message(code: str | None, base: str) -> str:
    """Says where an HTTP 401 came from, using WordPress's own error code. Names the site address only, never credentials."""
    if code == "rest_not_logged_in":
        return (f"WordPress at {base} received the request without a login. The Authorization header probably did not reach "
                "WordPress: some hosts remove it before PHP sees it. Ask the host to pass it through (on Apache, WordPress's "
                "standard .htaccess rule passes HTTP_AUTHORIZATION)")
    if code == "invalid_username":
        return f"WordPress at {base} does not know this username. Check the username, and that the address is the right WordPress install"
    if code == "incorrect_password":
        return (f"WordPress at {base} rejected the Application Password. Check that it belongs to this user on this install and was "
                "not revoked")
    return (f"WordPress at {base} rejected the username or Application Password. Check both, and that the Application Password "
            "was not revoked")


def _strip_tags(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text or "")).strip()


class WpClient:
    def __init__(self, base_url: str, username: str, app_password: str, *, rest_style: str = "pretty", timeout: float = 25.0,
                 min_interval: float = 0.15, retry_wait: float | None = None) -> None:
        self.base = normalize_base(base_url)
        self.username = username
        self._password = app_password
        self.rest_style = rest_style  # pretty: /wp-json/... | query: /?rest_route=/... (sites without pretty permalinks)
        self.timeout = timeout
        self.min_interval = min_interval
        self.retry_wait = retry_wait  # tests shorten the back-off
        self._last = 0.0
        self.requests = 0

    # ------------------------------------------------------------------ helpers
    @property
    def secrets(self) -> list[str]:
        token = base64.b64encode(f"{self.username}:{self._password}".encode()).decode()
        return [self._password, token]

    def _headers(self) -> dict[str, str]:
        token = base64.b64encode(f"{self.username}:{self._password}".encode()).decode()
        return {"Authorization": f"Basic {token}", "Accept": "application/json"}

    def url(self, route: str, params: dict[str, Any] | None = None) -> str:
        route = "/" + route.lstrip("/")
        query = urlencode({k: v for k, v in (params or {}).items() if v is not None}, doseq=True)
        if self.rest_style == "query":
            return f"{self.base}/?rest_route={route}" + (f"&{query}" if query else "")
        return f"{self.base}/wp-json{route}" + (f"?{query}" if query else "")

    async def _throttle(self) -> None:
        wait = self.min_interval - (time.monotonic() - self._last)
        if wait > 0:
            await asyncio.sleep(wait)
        self._last = time.monotonic()

    def _error_for(self, resp: httpx.Response) -> WPError:
        code, message = None, ""
        try:
            body = resp.json()
            if isinstance(body, dict):
                code, message = body.get("code"), _strip_tags(str(body.get("message") or ""))
        except ValueError:
            pass
        detail = redact(f" ({code}: {message})" if code or message else "", *self.secrets)[:300]
        s = resp.status_code
        if s == 401:
            return WPError(_auth_message(code, self.base) + detail + ".", "auth", s, code)
        if s == 403:
            return WPError("The WordPress user does not have permission for this action" + detail + ".", "permission", s, code)
        if s == 404:
            return WPError("WordPress answered 404 Not Found" + detail + ".", "not_found", s, code)
        if s == 429:
            return WPError("WordPress (or its host) is rate limiting requests (HTTP 429). Try again in a few minutes.", "rate_limited", s, code)
        if 300 <= s < 400:
            return WPError(f"WordPress redirected the request (HTTP {s}) to {resp.headers.get('location', 'another address')}. "
                           "Use the final https:// address of the site.", "redirect", s, code)
        if s == 400:
            return WPError("WordPress refused the request" + detail + ".", "validation", s, code)
        return WPError(f"WordPress answered HTTP {s}" + detail + ".", "api", s, code)

    # ------------------------------------------------------------------ requests
    async def request(self, method: str, route: str, *, params: dict[str, Any] | None = None, json: Any = None,
                      auth: bool = True) -> httpx.Response:
        url = self.url(route, params)
        attempts = 3 if method == "GET" else 1
        last: WPError | None = None
        for attempt in range(attempts):
            await self._throttle()
            self.requests += 1
            try:
                async with plugin_base.make_client(self.timeout) as client:
                    resp = await client.request(method, url, json=json, headers=self._headers() if auth else {"Accept": "application/json"})
            except httpx.TimeoutException as exc:
                last = WPError(f"WordPress did not answer within {int(self.timeout)} seconds.", "timeout")
                if attempt + 1 < attempts:
                    await asyncio.sleep(self.retry_wait if self.retry_wait is not None else 1.5 * (attempt + 1))
                    continue
                raise last from exc
            except (httpx.HTTPError, UnsafeURLError) as exc:
                raise WPError("Could not connect to WordPress: " + redact(f"{type(exc).__name__}: {exc}", *self.secrets)[:300], "network") from exc
            if resp.status_code in RETRY_STATUS and attempt + 1 < attempts:
                try:
                    wait = min(float(resp.headers.get("retry-after", "")), MAX_RETRY_AFTER)
                except ValueError:
                    wait = 2.0 * (attempt + 1)
                await asyncio.sleep(self.retry_wait if self.retry_wait is not None else wait)
                last = self._error_for(resp)
                continue
            if resp.status_code >= 300:
                raise self._error_for(resp)
            return resp
        raise last or WPError("WordPress request failed.")

    async def get_json(self, route: str, params: dict[str, Any] | None = None, auth: bool = True) -> tuple[Any, httpx.Headers]:
        resp = await self.request("GET", route, params=params, auth=auth)
        try:
            return resp.json(), resp.headers
        except ValueError as exc:
            raise WPError("WordPress did not return JSON (a security plugin, maintenance page or firewall may be answering instead).", "api") from exc

    async def post_json(self, route: str, body: dict[str, Any]) -> Any:
        resp = await self.request("POST", route, json=body)
        try:
            return resp.json()
        except ValueError as exc:
            raise WPError("WordPress did not return JSON after the update.", "api") from exc

    async def paginate(self, route: str, params: dict[str, Any], max_pages: int = 100) -> list[dict]:
        out: list[dict] = []
        page = 1
        while page <= max_pages:
            data, headers = await self.get_json(route, {**params, "page": page})
            if not isinstance(data, list):
                raise WPError("Unexpected answer from WordPress (expected a list).", "api")
            out.extend(x for x in data if isinstance(x, dict))
            try:
                total_pages = int(headers.get("x-wp-totalpages") or 1)
            except ValueError:
                total_pages = 1
            if page >= total_pages or not data:
                break
            page += 1
        return out

    # ------------------------------------------------------------------ resources
    async def get_item(self, wp_type: str, wp_id: int) -> dict:
        data, _ = await self.get_json(f"/wp/v2/{TYPE_ENDPOINT[wp_type]}/{wp_id}", {"context": "edit"})
        if not isinstance(data, dict):
            raise WPError("Unexpected answer from WordPress for this page.", "api")
        return data

    async def create_item(self, wp_type: str, body: dict[str, Any]) -> dict:
        """Create a NEW page or post, always as an unpublished draft. Any other status is refused before anything is sent: new content
        goes live only when a person publishes it in WordPress admin. Existing items are never touched by this call."""
        if body.get("status", "draft") != "draft" or "id" in body:
            raise WPError("New content is only ever created as an unpublished WordPress draft.", "validation")
        data = await self.post_json(f"/wp/v2/{TYPE_ENDPOINT[wp_type]}", {**body, "status": "draft"})
        if not isinstance(data, dict) or data.get("id") is None:
            raise WPError("WordPress did not confirm the new draft.", "api")
        return data

    async def update_item(self, wp_type: str, wp_id: int, body: dict[str, Any]) -> dict:
        if "status" in body:
            raise WPError("Publishing never changes a page's publication status.", "validation")
        return await self.post_json(f"/wp/v2/{TYPE_ENDPOINT[wp_type]}/{wp_id}", body)
