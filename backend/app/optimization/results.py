"""Before/after measurement of applied changes from stored Search Console rows.

For a change applied on day D and a window of W days: before = D-W .. D-1, after = D+1 .. D+W (the day of the change is
left out). The page's change is compared with the whole site's change over the same days, so a site-wide rise or fall is
not credited to the change. The verdict uses an approximate 95% interval for the ratio
(page after/before) / (site after/before) on counts, treating them as Poisson; search data is noisier than that,
so the interval is optimistic and the verdict is labelled approximate. With too little data the verdict is
"insufficient_data": never a winner.
"""
from __future__ import annotations

import math
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import GscRow, OptChange, OptMeasurement, utcnow
from . import workflow
from .opportunities import norm_url

WINDOWS = (7, 28, 90)
DECIDING_WINDOW = 28
MIN_CLICKS = 10
MIN_IMPRESSIONS = 100
POST_APPLY_STATUSES = ("applied", "monitoring", "successful", "not_improved")


def measured_url(change: OptChange) -> str:
    """An internal link is meant to help the page it points to, so that page is measured."""
    return (change.details or {}).get("target_url") or change.url if change.element == "internal_link" else change.url


def _dataset_for(db: Session, site_id: int, start: date, end: date, query: str | None) -> str:
    """Page-level figures come from the "page" dataset when it covers the period (it includes anonymised queries); per-query
    figures, and data imported before that dataset existed, from "query_page"."""
    if query:
        return "query_page"
    have = db.scalar(select(func.count(func.distinct(GscRow.day))).where(GscRow.site_id == site_id, GscRow.dataset == "page",
                                                                        GscRow.day.between(start, end))) or 0
    return "page" if have else "query_page"


def _window_figures(db: Session, site_id: int, start: date, end: date, url: str | None = None, query: str | None = None) -> dict:
    dataset = _dataset_for(db, site_id, start, end, query)
    cond = [GscRow.site_id == site_id, GscRow.dataset == dataset, GscRow.day.between(start, end)]
    if query:
        cond.append(func.lower(GscRow.query) == query.lower())
    rows = db.execute(select(GscRow.page, func.sum(GscRow.clicks), func.sum(GscRow.impressions),
                             func.sum(GscRow.position * GscRow.impressions)).where(*cond).group_by(GscRow.page)).all()
    want = norm_url(url) if url else None
    c = i = pw = 0.0
    for page, cl, im, pos_w in rows:
        if want is None or norm_url(page) == want:
            c, i, pw = c + (cl or 0), i + (im or 0), pw + (pos_w or 0)
    days = db.scalar(select(func.count(func.distinct(GscRow.day))).where(GscRow.site_id == site_id, GscRow.dataset == dataset,
                                                                         GscRow.day.between(start, end))) or 0
    return {"start": start.isoformat(), "end": end.isoformat(), "clicks": round(c), "impressions": round(i),
            "ctr": round(c / i, 4) if i else None, "position": round(pw / i, 1) if i else None, "days_with_data": days,
            "days": (end - start).days + 1, "dataset": dataset}


def baseline(db: Session, change: OptChange, applied: date) -> dict:
    start, end = applied - timedelta(days=28), applied - timedelta(days=1)
    out = {"page": _window_figures(db, change.site_id, start, end, measured_url(change))}
    if change.target_query:
        out["query"] = _window_figures(db, change.site_id, start, end, measured_url(change), change.target_query)
    return out


def ratio_interval(a_before: float, a_after: float, s_before: float, s_after: float) -> tuple[float, float, float] | None:
    if min(a_before, a_after, s_before, s_after) <= 0:
        return None
    rel = (a_after / a_before) / (s_after / s_before)
    se = math.sqrt(1 / a_before + 1 / a_after + 1 / s_before + 1 / s_after)
    return rel, math.exp(math.log(rel) - 1.96 * se), math.exp(math.log(rel) + 1.96 * se)


def verdict(before: dict, after: dict, site_before: dict, site_after: dict) -> dict:
    if before["clicks"] >= MIN_CLICKS and after["clicks"] >= MIN_CLICKS:
        metric = "clicks"
    elif before["impressions"] >= MIN_IMPRESSIONS and after["impressions"] >= MIN_IMPRESSIONS:
        metric = "impressions"
    else:
        return {"verdict": "insufficient_data", "metric": None,
                "reason": f"Needs at least {MIN_CLICKS} clicks or {MIN_IMPRESSIONS} impressions in both periods."}
    ci = ratio_interval(before[metric], after[metric], site_before[metric], site_after[metric])
    if ci is None:
        return {"verdict": "insufficient_data", "metric": metric, "reason": "The site had no data in one of the periods."}
    rel, lo, hi = ci
    v = "improved" if lo > 1 else "declined" if hi < 1 else "no_clear_change"
    return {"verdict": v, "metric": metric, "relative_change": round(rel - 1, 4), "ci95": [round(lo - 1, 4), round(hi - 1, 4)],
            "reason": f"{metric.capitalize()} relative to the whole site changed by {rel - 1:+.1%} (approximate 95% interval {lo - 1:+.1%} to {hi - 1:+.1%})."}


def confounders(db: Session, change: OptChange, start: date, end: date, before: dict, after: dict, site_before: dict, site_after: dict) -> list[dict]:
    out = []
    url = norm_url(measured_url(change))
    others = db.scalars(select(OptChange).where(OptChange.site_id == change.site_id, OptChange.id != change.id,
                                                OptChange.applied_at.isnot(None), OptChange.applied_at.between(start, end + timedelta(days=1))))
    for o in others:
        if norm_url(measured_url(o)) == url:
            out.append({"kind": "other_change", "detail": f"Change #{o.id} ({o.element}) was applied to the same page on {o.applied_at:%Y-%m-%d}."})
    for label, fig in (("before", before), ("after", after)):
        if fig["days_with_data"] < fig["days"] * 0.8:
            out.append({"kind": "data_gap", "detail": f"Search Console has data for {fig['days_with_data']} of {fig['days']} days in the {label} period."})
    if site_before["clicks"] and abs(site_after["clicks"] / site_before["clicks"] - 1) >= 0.2:
        out.append({"kind": "site_trend", "detail": f"Whole-site clicks changed {site_after['clicks'] / site_before['clicks'] - 1:+.0%} over the same periods; the verdict adjusts for it."})
    out.append({"kind": "not_tracked", "detail": "Google algorithm updates, seasonality, competitors and offline marketing are not tracked by the platform."})
    return out


def latest_day(db: Session, site_id: int) -> date | None:
    return db.scalar(select(func.max(GscRow.day)).where(GscRow.site_id == site_id, GscRow.dataset.in_(("query_page", "page"))))


def measure(db: Session, change: OptChange, window: int) -> OptMeasurement:
    d0 = change.applied_at.date()
    hi = latest_day(db, change.site_id)
    row = db.scalar(select(OptMeasurement).where(OptMeasurement.change_id == change.id, OptMeasurement.window_days == window))
    if row is None:
        row = OptMeasurement(change_id=change.id, window_days=window, status="waiting")
        db.add(row)
    b_s, b_e, a_s, a_e = d0 - timedelta(days=window), d0 - timedelta(days=1), d0 + timedelta(days=1), d0 + timedelta(days=window)
    row.measured_at = utcnow()
    if hi is None or hi < a_e:
        row.status, row.verdict = "waiting", ""
        row.before, row.after, row.site_before, row.site_after = {}, {}, {}, {}
        row.confounders = [{"kind": "waiting", "detail": f"Needs Search Console data up to {a_e:%Y-%m-%d}; stored data ends "
                                                         f"{hi:%Y-%m-%d}." if hi else "No Search Console data is stored for this site."}]
        return row
    url = measured_url(change)
    before, after = _window_figures(db, change.site_id, b_s, b_e, url), _window_figures(db, change.site_id, a_s, a_e, url)
    sb, sa = _window_figures(db, change.site_id, b_s, b_e), _window_figures(db, change.site_id, a_s, a_e)
    v = verdict(before, after, sb, sa)
    if change.target_query:
        before["query"] = _window_figures(db, change.site_id, b_s, b_e, url, change.target_query)
        after["query"] = _window_figures(db, change.site_id, a_s, a_e, url, change.target_query)
    row.before, row.after, row.site_before, row.site_after = before, after, sb, sa
    row.before["assessment"] = v
    row.confounders = confounders(db, change, b_s, a_e, before, after, sb, sa)
    row.verdict = v["verdict"]
    row.status = "insufficient" if v["verdict"] == "insufficient_data" else "measured"
    return row


def measure_change(db: Session, change: OptChange) -> list[OptMeasurement]:
    if change.status not in POST_APPLY_STATUSES or change.applied_at is None:
        return []
    if change.status == "applied":
        workflow.transition(db, change, "monitoring", None, note="Monitoring started", system=True)
    rows = [measure(db, change, w) for w in WINDOWS]
    deciding = next(r for r in rows if r.window_days == DECIDING_WINDOW)
    if change.status == "monitoring" and deciding.status == "measured":
        to = "successful" if deciding.verdict == "improved" else "not_improved"
        workflow.transition(db, change, to, None, system=True,
                            note=f"28-day measurement: {deciding.verdict.replace('_', ' ')}. {deciding.before.get('assessment', {}).get('reason', '')}")
    return rows


def measure_site(db: Session, site_id: int) -> dict:
    changes = db.scalars(select(OptChange).where(OptChange.site_id == site_id, OptChange.status.in_(POST_APPLY_STATUSES))).all()
    done = 0
    for c in changes:
        if measure_change(db, c):
            done += 1
    db.flush()
    return {"changes_measured": done}


def measurement_out(m: OptMeasurement) -> dict:
    return {"window_days": m.window_days, "status": m.status, "verdict": m.verdict, "before": m.before, "after": m.after,
            "site_before": m.site_before, "site_after": m.site_after, "confounders": m.confounders, "measured_at": m.measured_at.isoformat()}
