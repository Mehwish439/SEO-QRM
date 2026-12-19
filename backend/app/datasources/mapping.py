"""Administrator-defined mapping from a JSON response to normalized items (used by custom providers and the official
Trends API, whose response formats are not known in advance). Only plain field lookups: no code is ever evaluated."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from .base import Field, Item, SourceError

MAPPING_FIELDS = (
    Field("items_path", "Items path", "text", placeholder="data.items",
          help="Dot path to the list of results in the JSON response. Leave empty if the response itself is the list."),
    Field("term_field", "Term field", "text", required=True, default="term", placeholder="keyword",
          help="Field holding the keyword, query or topic of each result."),
    Field("value_field", "Value field", "text", placeholder="value", help="Optional numeric field (interest, volume, views…)."),
    Field("date_field", "Date field", "text", placeholder="date", help="Optional date or timestamp of each result."),
    Field("url_field", "URL field", "text", placeholder="url", help="Optional link for each result."),
    Field("value_unit", "Value unit", "text", placeholder="relative interest (0-100)", help="Shown next to every value so it is never mistaken for search volume."),
)


def get_path(obj: Any, path: str) -> Any:
    for part in [p for p in (path or "").split(".") if p]:
        if isinstance(obj, dict):
            obj = obj.get(part)
        elif isinstance(obj, list) and part.isdigit() and int(part) < len(obj):
            obj = obj[int(part)]
        else:
            return None
    return obj


def _date(v: Any) -> datetime | None:
    if isinstance(v, int | float) and not isinstance(v, bool):
        ts = v / 1000 if v > 1e11 else v
        try:
            return datetime.fromtimestamp(ts, UTC).replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(v, str) and v:
        try:
            d = datetime.fromisoformat(v.replace("Z", "+00:00"))
            return d.astimezone(UTC).replace(tzinfo=None) if d.tzinfo else d
        except ValueError:
            return None
    return None


def map_items(data: Any, config: dict, *, metric: str, geo: str | None = None, language: str | None = None, unit: str | None = None,
              limit: int = 1000) -> list[Item]:
    rows = get_path(data, config.get("items_path") or "")
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        raise SourceError("No list of results was found at the configured items path.")
    term_f, value_f = config.get("term_field") or "term", config.get("value_field") or ""
    date_f, url_f = config.get("date_field") or "", config.get("url_field") or ""
    out = []
    for r in rows[:limit]:
        if not isinstance(r, dict):
            continue
        term = get_path(r, term_f)
        if term in (None, ""):
            continue
        v = get_path(r, value_f) if value_f else None
        if isinstance(v, str):
            try:
                v = float(v.replace(",", ""))
            except ValueError:
                v = None
        value = float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None
        url = get_path(r, url_f) if url_f else None
        raw = {k: r[k] for k in list(r)[:20] if isinstance(r[k], str | int | float | bool) or r[k] is None}
        out.append(Item(metric=metric, term=str(term)[:500], value=value, value_label=None if value is not None or not value_f else "Not available",
                        unit=unit or None, geo=geo, language=language, observed_at=_date(get_path(r, date_f)) if date_f else None,
                        url=url if isinstance(url, str) and url.startswith(("http://", "https://")) else None, raw=raw))
    if rows and not out:
        raise SourceError(f"Results were found but none had the term field “{term_f}”.")
    return out
