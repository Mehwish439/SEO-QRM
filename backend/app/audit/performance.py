"""Performance evidence for the technical SEO view: the latest stored PageSpeed result per crawled URL.

Reuses results saved by the PageSpeed page (integrations/pagespeed.py); this module never calls an API. Field data
(real users, Chrome UX Report, 75th percentile) and lab data (one simulated Lighthouse run) are always kept apart, and a
metric that was not reported is returned as None ("Not available"), never as 0.
"""
from __future__ import annotations

from sqlalchemy import select

from ..crawler.urls import normalize_url
from ..models import PageSpeedResult

FIELD_ORDER = ("LCP", "INP", "CLS", "FCP", "TTFB")
LAB_ORDER = ("LCP", "CLS", "TBT", "FCP", "Speed Index", "TTFB (document)")
FIELD_LABEL = "Field data: real Chrome users over the last 28 days (75th percentile), from the Chrome UX Report"
LAB_LABEL = "Lab data: one simulated Lighthouse load; useful for diagnosis, not what visitors experience"
INP_NOTE = "INP needs real user interactions, so it exists only as field data; a lab run cannot measure it."


def _key(url: str | None) -> str | None:
    try:
        return normalize_url(url or "") or url
    except Exception:  # noqa: BLE001 - a malformed stored URL is skipped
        return None


def _metric_rows(source: dict, order: tuple[str, ...], value_key: str) -> list[dict]:
    rows = []
    for name in order:
        m = source.get(name) if isinstance(source, dict) else None
        v = m.get(value_key) if isinstance(m, dict) else None
        rows.append({"metric": name, "value": v, "unit": (m or {}).get("unit") if isinstance(m, dict) else None,
                     "rating": (m or {}).get("rating") if isinstance(m, dict) else None,
                     "category": (m or {}).get("category") if isinstance(m, dict) else None, "available": v is not None})
    return rows


def summarise(row: PageSpeedResult) -> dict:
    d = row.data or {}
    field, lab = d.get("field") or {}, d.get("lab") or {}
    origin = d.get("origin_field") or {}
    return {"id": row.id, "url": row.url, "strategy": row.strategy, "source": row.source,
            "measured_at": row.created_at.isoformat() if row.created_at else None,
            "performance_score": (d.get("scores") or {}).get("performance"),
            "field": {"available": bool(field), "label": FIELD_LABEL, "metrics": _metric_rows(field, FIELD_ORDER, "p75"),
                      "message": None if field else (d.get("field_message") or "No real-user field data available"),
                      "origin_available": bool(origin), "origin_metrics": _metric_rows(origin, FIELD_ORDER, "p75") if origin else []},
            "lab": {"available": bool(lab), "label": LAB_LABEL, "metrics": _metric_rows(lab, LAB_ORDER, "value"),
                    "message": None if lab else (d.get("runtime_error") or "No lab metrics in this result")},
            "inp_note": INP_NOTE}


def for_site(db, site_id: int, owner_id: int, urls: list[str] | None = None, limit: int = 500) -> dict:
    """Latest PageSpeed result per (URL, strategy) for this project and owner, matched to crawled URLs when given."""
    rows = db.scalars(select(PageSpeedResult).where(PageSpeedResult.site_id == site_id, PageSpeedResult.owner_id == owner_id)
                      .order_by(PageSpeedResult.created_at.desc(), PageSpeedResult.id.desc()).limit(limit)).all()
    latest: dict[tuple[str, str], PageSpeedResult] = {}
    for r in rows:
        k = _key(r.url)
        if k and (k, r.strategy) not in latest:
            latest[(k, r.strategy)] = r
    crawled = {_key(u) for u in urls or []} - {None}
    results = [summarise(r) | {"crawled": (k in crawled) if urls is not None else None} for (k, _s), r in latest.items()]
    results.sort(key=lambda x: (x["url"], x["strategy"]))
    return {"available": bool(results), "results": results, "tested_urls": len({r["url"] for r in results}),
            "message": None if results else "No PageSpeed results for this project yet. Run a test on the PageSpeed page; "
                                             "nothing is estimated in the meantime.",
            "field_label": FIELD_LABEL, "lab_label": LAB_LABEL}
