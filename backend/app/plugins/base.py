"""Plugin base class, registry and the SSRF-safe HTTP client every plugin must use for user-supplied hosts."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

import httpx

from ..ai_providers.errors import redact
from ..config import get_settings
from ..security.ssrf import SafeNetworkBackend, UnsafeURLError, validate_url


class PluginError(RuntimeError):
    """A problem to show to the user (messages never contain credentials)."""


@dataclass(frozen=True)
class PluginField:
    name: str
    label: str
    secret: bool = False
    required: bool = True
    placeholder: str = ""


def make_client(timeout: float = 20.0) -> httpx.AsyncClient:  # tests replace this to inject a mock transport
    """HTTP client that only connects to public addresses (unless private networks are enabled) and never follows redirects."""
    transport = httpx.AsyncHTTPTransport(retries=0)
    if not hasattr(transport._pool, "_network_backend"):  # noqa: SLF001
        raise RuntimeError("httpcore no longer exposes _network_backend: the SSRF guard cannot be installed")
    transport._pool._network_backend = SafeNetworkBackend(get_settings().allow_private_networks)  # noqa: SLF001
    return httpx.AsyncClient(transport=transport, timeout=timeout, follow_redirects=False, trust_env=False,
                             headers={"User-Agent": get_settings().user_agent})


def safe_url(url: str) -> str:
    try:
        return validate_url(url, get_settings().allow_private_networks)
    except UnsafeURLError as exc:
        raise PluginError(f"URL not allowed: {exc}") from exc


async def http(method: str, url: str, secrets: list[str], **kwargs: Any) -> httpx.Response:
    try:
        async with make_client() as client:
            resp = await client.request(method, url, **kwargs)
    except (httpx.HTTPError, UnsafeURLError) as exc:
        raise PluginError("Could not connect: " + redact(f"{type(exc).__name__}: {exc}", *secrets)) from exc
    if resp.status_code in (401, 403):
        raise PluginError(f"The service rejected the credentials (HTTP {resp.status_code}).")
    if 300 <= resp.status_code < 400:
        raise PluginError(f"The service redirected the request (HTTP {resp.status_code}); use the final https:// address.")
    if resp.status_code >= 400:
        raise PluginError(f"The service answered HTTP {resp.status_code}.")
    return resp


class Plugin:
    id: ClassVar[str]
    name: ClassVar[str]
    description: ClassVar[str] = ""
    category: ClassVar[str] = "other"
    fields: ClassVar[tuple[PluginField, ...]] = ()
    docs_url: ClassVar[str] = ""
    limitations: ClassVar[str] = ""
    status: ClassVar[str] = "available"  # available | planned | managed (configured elsewhere in the app)
    can_import: ClassVar[bool] = False
    can_notify: ClassVar[bool] = False

    async def test(self, creds: dict[str, str], config: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    async def import_data(self, creds: dict[str, str], config: dict[str, Any]) -> dict[str, Any]:
        raise PluginError("This plugin does not import data.")

    async def notify(self, creds: dict[str, str], config: dict[str, Any], payload: dict[str, Any]) -> None:
        raise PluginError("This plugin does not send notifications.")


REGISTRY: dict[str, Plugin] = {}


def register(cls: type[Plugin]) -> type[Plugin]:
    REGISTRY[cls.id] = cls()
    return cls
