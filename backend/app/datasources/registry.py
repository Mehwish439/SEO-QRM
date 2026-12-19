"""Provider registry. A new provider type is added here; the frontend builds its form from the provider's fields."""
from __future__ import annotations

from .base import Provider
from .google_trends import GoogleTrends
from .providers import CustomApi, GoogleAutocomplete, SearchConsole, WikipediaPageviews

PROVIDERS: dict[str, Provider] = {p.type: p for p in (GoogleTrends(), GoogleAutocomplete(), SearchConsole(), WikipediaPageviews(), CustomApi())}
BUILTIN = ("google_trends", "google_autocomplete", "search_console", "wikipedia_pageviews")  # one instance each, key == type
CUSTOM_PREFIX = "custom:"


def get(provider_type: str) -> Provider:
    return PROVIDERS[provider_type]
