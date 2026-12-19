"""Google Trends status for keyword research, read from the administrator's Google Trends data source.

Methods (Settings > Integrations > Search & Trends Data Sources):
* Trending Now RSS - free, no key: what is trending in a country now, with an approximate traffic band. Not a keyword
  interest score and not search volume.
* Official Trends API - alpha, invitation only (https://developers.google.com/search/apis/trends); needs the endpoint from
  Google's documentation and a key.
* Unofficial connector - Google's undocumented web endpoints; frequently blocked, labelled unreliable.

A Trends "interest score" (0-100, relative, never a search volume) is shown only when the official API or the unofficial
connector has actually returned data; otherwise it stays "Not available".
"""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from ..db import session_scope
from ..models import DataSource, DataSourceItem

APPLY_URL = "https://developers.google.com/search/apis/trends"
NAME = "Google Trends"
METHOD_NAMES = {"rss": "Google Trending Now RSS", "official": "Google Trends API (official, alpha)", "unofficial": "Google Trends (unofficial connector)"}


def _read_state() -> tuple:
    with session_scope() as db:
        ds = db.scalar(select(DataSource).where(DataSource.key == "google_trends"))
        if ds is None:
            return None, False, None, False, "not_configured", None
        interest = ds.enabled and bool(db.scalar(select(func.count()).select_from(DataSourceItem).where(
            DataSourceItem.source_key == "google_trends", DataSourceItem.metric == "interest", DataSourceItem.value.is_not(None))))
        return ((ds.config or {}).get("method", "rss"), bool(ds.enabled), ds.last_success_at.isoformat() if ds.last_success_at else None,
                interest, ds.status, ds.last_error)


def status() -> dict:
    try:
        method, enabled, last_ok, interest, state, error = _read_state()
    except SQLAlchemyError:  # database not initialised yet (e.g. a unit test): treat as not configured
        method, enabled, last_ok, interest, state, error = None, False, None, False, "not_configured", None
    if not enabled:
        return {"provider": NAME, "status": "not_configured", "configured": False, "method": method, "interest_available": False,
                "reason": ("Google Trends is not enabled. An administrator can enable the free Trending Now RSS feed under Settings > Integrations > "
                           "Search & Trends Data Sources. A keyword interest score needs the official Trends API (alpha, by invitation)."),
                "apply_url": APPLY_URL, "label": "Relative interest 0-100. Not monthly search volume."}
    reason = None if interest else ("The Trending Now RSS feed lists what is trending in a country; it has no interest score for arbitrary keywords."
                                    if method == "rss" else "No interest data has been synchronized yet.")
    return {"provider": METHOD_NAMES.get(method or "rss", NAME), "status": "error" if state == "error" else "available", "configured": True,
            "method": method, "interest_available": interest, "last_success_at": last_ok, "error": error, "reason": reason or error,
            "apply_url": APPLY_URL, "label": "Relative interest 0-100. Not monthly search volume."}
