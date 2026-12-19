"""Common interface for search / trends data sources.

Every provider declares its configuration fields (the frontend renders the form from them), validates a configuration,
tests the connection, fetches raw data and normalizes it into :class:`Item` rows that keep the provider's original fields
in ``raw``. Storing results and reporting the synchronization status is shared (``service.py``), so a new provider only
implements these four methods and is listed in ``registry.py``; the frontend needs no change.

All outbound requests go through :func:`request`: the SSRF-safe client (public addresses only, no redirects), a response
size cap, and error messages with credentials redacted.
"""
from __future__ import annotations

import socket
import ssl
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, ClassVar
from urllib.parse import urlsplit

import httpx

from ..ai_providers.errors import redact
from ..config import get_settings
from ..plugins.base import make_client
from ..security.ssrf import UnsafeURLError, validate_url

MAX_RESPONSE_BYTES = 2_000_000
GENERIC_USER_AGENT = "QRMSEOPlatform/0.2 (data-sources)"


class SourceError(RuntimeError):
    """A problem to show the administrator. Never contains credentials. ``kind`` is one of :data:`FAILURE_KINDS` (or None)."""

    def __init__(self, message: str, field_errors: dict[str, str] | None = None, kind: str | None = None):
        super().__init__(message)
        self.field_errors = field_errors or {}
        self.kind = kind


# What went wrong, as a machine-readable kind, so statuses never call a TCP timeout a "DNS problem" (or vice versa).
FAILURE_KINDS = {
    "dns_failure": "DNS resolution failed",
    "connect_timeout": "TCP connection timed out (the name resolved; outbound HTTPS to this host did not connect)",
    "connection_refused": "connection refused or reset",
    "read_timeout": "connected, but the response timed out",
    "tls_error": "TLS/certificate error",
    "network_error": "network error",
    "http_204_empty": "HTTP 204 No Content (empty response)",
    "empty_response": "empty response body",
    "invalid_json": "the response was not valid JSON",
    "invalid_xml": "the response was not valid XML/RSS",
    "rate_limited": "rate limited (HTTP 429)",
    "http_error": "HTTP error status",
    "unsafe_url": "address not allowed",
    "dependency_failure": "a Python dependency is missing or broken",
}
TEMPORARY_KINDS = frozenset({"http_204_empty", "empty_response", "rate_limited", "read_timeout"})


def _causes(exc: BaseException):
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def classify(exc: BaseException) -> str:
    """The failure kind of an exception from an outbound request (walks the ``raise ... from`` chain)."""
    if isinstance(exc, SourceError) and exc.kind:
        return exc.kind
    chain = list(_causes(exc))
    text = " ".join(str(e) for e in chain).lower()
    if any(isinstance(e, ImportError) for e in chain):
        return "dependency_failure"
    if any(isinstance(e, UnsafeURLError) for e in chain):
        return "unsafe_url"
    if any(isinstance(e, socket.gaierror) for e in chain) or "dns resolution failed" in text or "getaddrinfo failed" in text \
            or "name or service not known" in text or "nodename nor servname" in text:
        return "dns_failure"
    if any(isinstance(e, httpx.ConnectTimeout) for e in chain):
        return "connect_timeout"
    if any(isinstance(e, httpx.TimeoutException | TimeoutError) for e in chain):
        return "read_timeout"
    if any(isinstance(e, ssl.SSLError) for e in chain) or "certificate" in text or "ssl" in text:
        return "tls_error"
    if any(isinstance(e, ConnectionRefusedError | ConnectionResetError) for e in chain) or "refused" in text or "10061" in text:
        return "connection_refused"
    if any(isinstance(e, httpx.TransportError | OSError) for e in chain):
        return "network_error"
    if any(isinstance(e, ValueError) for e in chain) and "json" in text:
        return "invalid_json"
    return "error"


def describe_failure(kind: str) -> str:
    return FAILURE_KINDS.get(kind, "error")


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    type: str = "text"  # text|url|number|select|toggle|secret|list|keyvalue
    required: bool = False
    default: Any = None
    options: tuple[tuple[str, str], ...] = ()
    help: str = ""
    placeholder: str = ""
    min: float | None = None
    max: float | None = None
    show_when: tuple[str, tuple[str, ...]] | None = None  # (field, values) - shown only when that field has one of the values

    def to_dict(self) -> dict:
        d = asdict(self)
        d["options"] = [{"value": v, "label": label} for v, label in self.options]
        d["show_when"] = {"field": self.show_when[0], "values": list(self.show_when[1])} if self.show_when else None
        return d


@dataclass
class Item:
    metric: str
    term: str
    value: float | None = None
    value_label: str | None = None
    unit: str | None = None
    geo: str | None = None
    language: str | None = None
    observed_at: datetime | None = None
    url: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


COUNTRIES: tuple[tuple[str, str], ...] = (
    ("US", "United States"), ("CA", "Canada"), ("GB", "United Kingdom"), ("AU", "Australia"), ("IE", "Ireland"), ("NZ", "New Zealand"),
    ("IN", "India"), ("PK", "Pakistan"), ("AE", "United Arab Emirates"), ("SA", "Saudi Arabia"), ("DE", "Germany"), ("FR", "France"),
    ("ES", "Spain"), ("IT", "Italy"), ("NL", "Netherlands"), ("BR", "Brazil"), ("MX", "Mexico"), ("JP", "Japan"), ("SG", "Singapore"),
    ("ZA", "South Africa"), ("NG", "Nigeria"), ("TR", "Turkey"), ("EG", "Egypt"), ("MY", "Malaysia"), ("ID", "Indonesia"),
)
LANGUAGES: tuple[tuple[str, str], ...] = (
    ("en", "English"), ("fr", "French"), ("es", "Spanish"), ("de", "German"), ("it", "Italian"), ("pt", "Portuguese"), ("nl", "Dutch"),
    ("ar", "Arabic"), ("ur", "Urdu"), ("hi", "Hindi"), ("tr", "Turkish"), ("ja", "Japanese"), ("id", "Indonesian"), ("ms", "Malay"),
)
REFRESH_OPTIONS: tuple[tuple[str, str], ...] = (
    ("0", "Manual only"), ("60", "Every hour"), ("360", "Every 6 hours"), ("720", "Every 12 hours"), ("1440", "Daily"), ("10080", "Weekly"),
)


def refresh_field(default: str = "1440") -> Field:
    return Field("refresh_minutes", "Refresh interval", "select", default=default, options=REFRESH_OPTIONS,
                 help="How often the scheduler synchronizes this source. Sync Now always works.")


class Provider:
    type: ClassVar[str]
    name: ClassVar[str]
    description: ClassVar[str] = ""
    category: ClassVar[str] = "other"  # trends|keywords|traffic|search_console|custom
    pricing: ClassVar[str] = "free"  # free|free_quota|paid
    icon: ClassVar[str] = "database"
    metric: ClassVar[str] = "custom"
    managed: ClassVar[bool] = False  # configured elsewhere in the app (status card only)
    multiple: ClassVar[bool] = False  # several instances allowed (custom API providers)
    fields: ClassVar[tuple[Field, ...]] = ()
    warnings: ClassVar[tuple[str, ...]] = ()
    docs_url: ClassVar[str] = ""

    # ------------------------------------------------------------------ declared interface
    def defaults(self) -> dict[str, Any]:
        return {f.name: f.default for f in self.fields if f.type != "secret" and f.default is not None}

    def secret_names(self) -> list[str]:
        return [f.name for f in self.fields if f.type == "secret"]

    def visible(self, f: Field, config: dict) -> bool:
        return not f.show_when or str(config.get(f.show_when[0])) in f.show_when[1]

    def validate(self, config: dict[str, Any], creds: dict[str, str]) -> dict[str, Any]:
        """Type-check and clean the configuration. Raises SourceError with per-field messages."""
        out, errors = {}, {}
        for f in self.fields:
            if f.type == "secret":
                continue
            v = config.get(f.name, f.default)
            if f.type == "toggle":
                v = bool(v)
            elif f.type == "number":
                try:
                    v = float(v) if v not in (None, "") else None
                except (TypeError, ValueError):
                    errors[f.name] = "Enter a number."
                    continue
                if v is not None:
                    if f.min is not None and v < f.min or f.max is not None and v > f.max:
                        errors[f.name] = f"Enter a value between {f.min:g} and {f.max:g}."
                    v = int(v) if float(v).is_integer() else v
            elif f.type == "list":
                items = v if isinstance(v, list) else str(v or "").replace("\n", ",").split(",")
                v = [str(x).strip()[:200] for x in items if str(x).strip()][:50]
            elif f.type == "keyvalue":
                pairs = v if isinstance(v, list) else []
                v = [{"key": str(p.get("key", "")).strip()[:100], "value": str(p.get("value", ""))[:500]}
                     for p in pairs if isinstance(p, dict) and str(p.get("key", "")).strip()][:30]
            else:
                v = str(v).strip()[:2048] if v is not None else ""
                if f.type == "select" and f.options and v and v not in {o[0] for o in f.options}:
                    errors[f.name] = "Choose one of the listed options."
            if f.required and self.visible(f, {**out, **config}) and v in (None, "", []):
                errors[f.name] = "Required."
            out[f.name] = v
        for f in self.fields:
            if f.type == "secret" and f.required and self.visible(f, out) and not creds.get(f.name):
                errors[f.name] = "Required."
        if errors:
            raise SourceError("Check the highlighted fields.", errors)
        return self.check(out, creds)

    def check(self, config: dict[str, Any], creds: dict[str, str]) -> dict[str, Any]:
        """Provider-specific validation after the generic checks."""
        return config

    async def test(self, config: dict[str, Any], creds: dict[str, str]) -> dict[str, Any]:
        """Default test: a real fetch, reporting how many items came back."""
        items = self.normalize(await self.fetch(config, creds), config)
        return {"message": f"Connected. {len(items)} item{'s' if len(items) != 1 else ''} received.",
                "sample": [i.term for i in items[:5]]}

    async def fetch(self, config: dict[str, Any], creds: dict[str, str]) -> Any:
        raise NotImplementedError

    def normalize(self, raw: Any, config: dict[str, Any]) -> list[Item]:
        raise NotImplementedError

    def describe(self) -> dict:
        return {"type": self.type, "name": self.name, "description": self.description, "category": self.category, "pricing": self.pricing,
                "icon": self.icon, "metric": self.metric, "managed": self.managed, "multiple": self.multiple, "warnings": list(self.warnings),
                "docs_url": self.docs_url, "fields": [f.to_dict() for f in self.fields]}


# ---------------------------------------------------------------------------------------------------------------- HTTP
def check_url(url: str, hosts: tuple[str, ...] | None = None, https_only: bool = True) -> str:
    """Validate a URL against the SSRF policy and, for built-in providers, against their fixed host allowlist."""
    try:
        url = validate_url(url, get_settings().allow_private_networks)
    except UnsafeURLError as exc:
        raise SourceError(f"URL not allowed: {exc}") from exc
    parts = urlsplit(url)
    if https_only and parts.scheme != "https" and not get_settings().allow_private_networks:
        raise SourceError("Use an https:// address.")
    host = (parts.hostname or "").lower()
    if hosts is not None and not any(host == h or (h.startswith(".") and host.endswith(h)) for h in hosts):
        raise SourceError(f"This provider only connects to {', '.join(h.lstrip('.') for h in hosts)}.")
    return url


async def request(method: str, url: str, secrets: list[str] | None = None, timeout: float = 20.0, **kwargs: Any) -> httpx.Response:
    secrets = [s for s in (secrets or []) if s]
    headers = {"User-Agent": GENERIC_USER_AGENT, **(kwargs.pop("headers", None) or {})}
    try:
        async with make_client(timeout=timeout) as client:
            async with client.stream(method, url, headers=headers, **kwargs) as resp:
                body = b""
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise SourceError("The response is larger than 2 MB and was not read.")
                resp._content = body  # noqa: SLF001 - make .text/.json() work after streaming
    except SourceError:
        raise
    except (httpx.HTTPError, UnsafeURLError) as exc:
        kind = classify(exc)
        raise SourceError(f"Could not connect ({describe_failure(kind)}): " + redact(f"{type(exc).__name__}: {exc}", *secrets), kind=kind) from exc
    if resp.status_code == 429:
        raise SourceError("The service is rate-limiting requests (HTTP 429). Try again later or lower the request frequency.", kind="rate_limited")
    if resp.status_code in (401, 403):
        raise SourceError(f"The service rejected the request or the credentials (HTTP {resp.status_code}).", kind="http_error")
    if 300 <= resp.status_code < 400:
        raise SourceError(f"The service redirected the request (HTTP {resp.status_code}); use the final address.", kind="http_error")
    if resp.status_code >= 400:
        raise SourceError(f"The service answered HTTP {resp.status_code}.", kind="http_error")
    if resp.status_code == 204 or not resp.content.strip():
        raise SourceError(f"The service answered HTTP {resp.status_code} with no content; nothing was stored.",
                          kind="http_204_empty" if resp.status_code == 204 else "empty_response")
    return resp


def json_body(resp: httpx.Response, strip_prefix: bool = False) -> Any:
    text = resp.text
    if strip_prefix and text.startswith(")]}'"):
        text = text.split("\n", 1)[1] if "\n" in text else text[4:]
    try:
        import json
        return json.loads(text)
    except ValueError as exc:
        raise SourceError("The service did not return JSON.", kind="invalid_json") from exc
