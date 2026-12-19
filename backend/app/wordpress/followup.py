"""Follow-up reviews of published changes: day 10 (early signal), day 28 (assessment) and day 90 (longer-term trend).

Every verified publish gets three checkpoints, computed from its publication time (no separate schedule is stored). Search
Console data arrives 2-3 days late, so each checkpoint runs a few days after the end of its measurement window:

  early       runs on day 10, compares the 7 days after publishing with the 7 days before   -> always labelled "early signal"
  assessment  runs on day 31, compares 28 days with 28 days                                  -> the meaningful assessment
  trend       runs on day 93, compares 90 days with 90 days (only where both periods have data)

A follow-up only READS: it never writes to WordPress. It records, as one insert-only snapshot (kind ``followup_<day>``):
  * whether the published value is still live, was changed in WordPress since, or was rolled back (a later manual edit is
    reported, never overwritten);
  * Search Console figures for the page and the whole project, the site-adjusted verdict and its confounders;
  * GA4 organic sessions landing on the page, site-adjusted the same way;
  * Google's index status (URL Inspection);
  * a fresh single-page audit compared with the baseline taken before publishing;
  * a factual summary, and an AI report written only from those figures when an AI provider is configured.
A change is never called an improvement without enough data, and never said to have caused one.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Alert, Ga4Link, OptChange, Site, WpConnection, WpOperation, WpPage, WpSnapshot, utcnow
from ..optimization import results
from . import compare, elementor, seo_plugins
from . import content as wp_content
from . import sync as wp_sync
from .audit import audit_url
from .client import WPError

log = logging.getLogger("seo.followup")


@dataclass(frozen=True)
class Checkpoint:
    key: str
    label: str
    day: int       # the day the review is about (shown to people)
    run_day: int   # the day it runs (Search Console lag)
    window: int    # days compared before and after


CHECKPOINTS = (Checkpoint("early", "Day 10 early signal", 10, 10, 7),
               Checkpoint("assessment", "Day 28 assessment", 28, 31, 28),
               Checkpoint("trend", "Day 90 trend", 90, 93, 90))
BY_KEY = {c.key: c for c in CHECKPOINTS}
MIN_SESSIONS = 10
OUTCOME_LABEL = {
    "waiting_for_data": "Waiting for data", "insufficient_data": "Insufficient data", "early_up": "Early signal: up",
    "early_down": "Early signal: down", "early_flat": "Early signal: no clear change", "improved": "Measurable improvement",
    "declined": "Measurable decline", "no_clear_change": "No measurable change", "not_available": "Not available",
}


def kind_of(cp: Checkpoint) -> str:
    return f"followup_{cp.day}"


def published_at(op: WpOperation) -> datetime:
    return op.finished_at or op.created_at


def due_at(op: WpOperation, cp: Checkpoint) -> datetime:
    return published_at(op) + timedelta(days=cp.run_day)


def rollback_of(db: Session, op: WpOperation) -> WpOperation | None:
    return db.scalar(select(WpOperation).where(WpOperation.target_operation_id == op.id, WpOperation.kind == "rollback",
                                               WpOperation.status == "verified").order_by(WpOperation.id.desc()))


def done(db: Session, op: WpOperation) -> dict[str, WpSnapshot]:
    rows = db.scalars(select(WpSnapshot).where(WpSnapshot.operation_id == op.id, WpSnapshot.kind.like("followup_%"))
                      .order_by(WpSnapshot.id)).all()
    by_kind = {s.kind: s for s in rows}  # the newest run of each checkpoint wins
    return {c.key: by_kind[kind_of(c)] for c in CHECKPOINTS if kind_of(c) in by_kind}


def schedule(db: Session, op: WpOperation, now: datetime | None = None) -> list[dict]:
    """The three checkpoints of a publish operation with their state: scheduled, due, done or stopped (rolled back)."""
    now = now or utcnow()
    rb = rollback_of(db, op)
    ran = done(db, op)
    out = []
    for c in CHECKPOINTS:
        snap = ran.get(c.key)
        due = due_at(op, c)
        if snap is not None:
            state = "done"
        elif rb is not None:  # the change is no longer live: nothing left to measure
            state = "stopped"
        elif due <= now:
            state = "due"
        else:
            state = "scheduled"
        k = (snap.keywords or {}) if snap else {}
        out.append({"key": c.key, "label": c.label, "day": c.day, "runs_on_day": c.run_day, "window_days": c.window,
                    "due_at": due.isoformat(), "state": state, "snapshot_id": snap.id if snap else None,
                    "ran_at": snap.created_at.isoformat() if snap else None, "outcome": k.get("outcome"),
                    "outcome_label": OUTCOME_LABEL.get(k.get("outcome") or "", None), "live_state": (k.get("live") or {}).get("state"),
                    "stopped_reason": (f"Rolled back on {(rb.finished_at or rb.created_at):%Y-%m-%d}; monitoring of this change stopped."
                                       if state == "stopped" else None)})
    return out


def due_operations(db: Session, now: datetime | None = None) -> list[tuple[int, str]]:
    now = now or utcnow()
    out = []
    ops = db.scalars(select(WpOperation).where(WpOperation.kind == "publish", WpOperation.status == "verified")).all()
    for op in ops:
        for s in schedule(db, op, now):
            if s["state"] == "due":
                out.append((op.id, s["key"]))
    return out


# ----------------------------------------------------------------------------- live state (read only)
async def live_state(client, caps: dict, page: WpPage, op: WpOperation) -> dict:
    """Is the published value still what WordPress shows? Reads only."""
    field, entry = next(iter((op.fields or {}).items()), (None, None))
    if not field or not entry:
        return {"state": "unknown", "detail": "The operation has no recorded field."}
    try:
        if field == "elementor":
            doc = await elementor.read(client, page.wp_type, page.wp_id, raw=True)
            now = elementor.value_at(doc["raw"], entry["element_id"], entry["path"])
        elif field == "media":
            data, _ = await client.get_json(f"/wp/v2/media/{int(entry['media_id'])}", {"context": "edit"})
            now = (data or {}).get("alt_text")
        else:
            item, seo = await seo_plugins.read_one(client, caps, page.wp_type, page.wp_id)
            if field == "content":
                raw = (item.get("content") or {}).get("raw") or ""
                ok = entry.get("to") and entry["to"] in raw
                return {"state": "as_published" if ok else "changed_since", "field": field,
                        "detail": "The published part of the content is unchanged." if ok else
                                  "The published part of the content is no longer in the page: it was edited in WordPress after publishing."}
            now = (item.get("title") or {}).get("raw") if field == "post.title" else seo_plugins.current(seo, field.split(".", 1)[1])
    except WPError as exc:
        return {"state": "unreadable", "field": field, "detail": f"WordPress could not be read: {exc}"}
    same = wp_content.norm(str(now or "")) == wp_content.norm(str(entry.get("to") or ""))
    return {"state": "as_published" if same else "changed_since", "field": field, "published": entry.get("to"), "current": now,
            "detail": "The published value is live." if same else
                      "The value was changed in WordPress after publishing. It is reported here and never overwritten; the measurement "
                      "below covers a period with mixed content."}


# ----------------------------------------------------------------------------- measurements
def _period(published: date, window: int) -> tuple[date, date, date, date]:
    return published - timedelta(days=window), published - timedelta(days=1), published + timedelta(days=1), published + timedelta(days=window)


def gsc_figures(db: Session, site_id: int, url: str, published: date, window: int, query: str | None, change: OptChange | None) -> dict:
    b_s, b_e, a_s, a_e = _period(published, window)
    hi = results.latest_day(db, site_id)
    base = {"before_period": [b_s.isoformat(), b_e.isoformat()], "after_period": [a_s.isoformat(), a_e.isoformat()],
            "data_until": hi.isoformat() if hi else None}
    if hi is None:
        return {**base, "status": "not_available", "reason": "No Search Console data is stored for this project."}
    if hi < a_e:
        return {**base, "status": "waiting_for_data", "reason": f"Needs Search Console data up to {a_e.isoformat()}; stored data ends {hi.isoformat()}."}
    before, after = results._window_figures(db, site_id, b_s, b_e, url), results._window_figures(db, site_id, a_s, a_e, url)  # noqa: SLF001
    sb, sa = results._window_figures(db, site_id, b_s, b_e), results._window_figures(db, site_id, a_s, a_e)  # noqa: SLF001
    out = {**base, "status": "measured", "page_before": before, "page_after": after, "site_before": sb, "site_after": sa,
           "assessment": results.verdict(before, after, sb, sa)}
    if before["days_with_data"] == 0 and sb["days_with_data"] == 0:
        out.update(status="not_available", reason="Search Console has no data for the period before publishing.")
    if query:
        out["query_before"] = results._window_figures(db, site_id, b_s, b_e, url, query)  # noqa: SLF001
        out["query_after"] = results._window_figures(db, site_id, a_s, a_e, url, query)  # noqa: SLF001
    if change is not None:
        out["confounders"] = results.confounders(db, change, b_s, a_e, before, after, sb, sa)
    return out


def ga4_figures(db: Session, site_id: int, url: str, published: date, window: int) -> dict:
    from ..integrations import ga4

    b_s, b_e, a_s, a_e = _period(published, window)
    pb, pa = ga4.landing_window(db, site_id, url, b_s, b_e), ga4.landing_window(db, site_id, url, a_s, a_e)
    sb, sa = ga4.landing_window(db, site_id, None, b_s, b_e), ga4.landing_window(db, site_id, None, a_s, a_e)
    base = {"before_period": [b_s.isoformat(), b_e.isoformat()], "after_period": [a_s.isoformat(), a_e.isoformat()],
            "metric": "Organic Search sessions that started on the page"}
    missing = next((x for x in (pb, pa, sb, sa) if not x.get("available")), None)
    if missing:
        link = db.get(Ga4Link, site_id)
        st = "waiting_for_data" if link is not None and link.synced_end and link.synced_end < a_e else "not_available"
        return {**base, "status": st, "reason": missing["reason"]}
    if not (sb["sessions"] or sa["sessions"]):
        return {**base, "status": "not_available", "reason": "GA4 recorded no organic sessions on any page of this project in either "
                                                             "period. The GA4 tag may be missing from these pages."}
    out = {**base, "status": "measured", "page_before": pb, "page_after": pa, "site_before": sb, "site_after": sa}
    if pb["sessions"] < MIN_SESSIONS or pa["sessions"] < MIN_SESSIONS:
        out["assessment"] = {"verdict": "insufficient_data", "reason": f"Needs at least {MIN_SESSIONS} organic sessions on the page in both periods."}
    else:
        ci = results.ratio_interval(pb["sessions"], pa["sessions"], sb["sessions"], sa["sessions"])
        if ci is None:
            out["assessment"] = {"verdict": "insufficient_data", "reason": "The project had no organic sessions in one of the periods."}
        else:
            rel, lo, hi = ci
            v = "improved" if lo > 1 else "declined" if hi < 1 else "no_clear_change"
            out["assessment"] = {"verdict": v, "relative_change": round(rel - 1, 4), "ci95": [round(lo - 1, 4), round(hi - 1, 4)],
                                 "reason": f"Organic sessions on the page relative to the whole project changed by {rel - 1:+.1%} "
                                           f"(approximate 95% interval {lo - 1:+.1%} to {hi - 1:+.1%})."}
    return out


def outcome(cp: Checkpoint, gsc: dict, ga: dict, live: dict) -> tuple[str, str]:
    """(outcome key, explanation). Early checkpoints are only ever early signals; a measurable result needs the deciding metric's
    approximate 95% interval to exclude "no change"."""
    sources = [(n, x) for n, x in (("Search Console", gsc), ("GA4", ga)) if x.get("status") == "measured"]
    if not sources:
        waiting = any(x.get("status") == "waiting_for_data" for x in (gsc, ga))
        return ("waiting_for_data" if waiting else "not_available",
                "Search Console and GA4 data for the comparison periods are not available yet." if waiting else
                "No Search Console or GA4 data is available for this project, so search performance cannot be compared.")
    verdicts = {n: (x.get("assessment") or {}).get("verdict") for n, x in sources}
    main = verdicts.get("Search Console") or verdicts.get("GA4")
    note = " The published value was changed in WordPress after publishing, so this period covers mixed content." if live.get("state") == "changed_since" else ""
    if all(v == "insufficient_data" for v in verdicts.values()):
        return "insufficient_data", "Too little search data in one of the periods to tell whether anything changed." + note
    if cp.key == "early":
        key = {"improved": "early_up", "declined": "early_down"}.get(main, "early_flat")
        return key, ("Early signal only: 7 days after publishing is too short to judge a change, and Google may not have "
                     "recrawled the page yet. The day-28 assessment is the meaningful one." + note)
    if main == "insufficient_data":
        main = next((v for v in verdicts.values() if v != "insufficient_data"), "insufficient_data")
    return main or "insufficient_data", ("Compared with the whole project over the same days, using an approximate 95% interval. This "
                                         "shows an association, not proof that the change caused it." + note)


def summary(cp: Checkpoint, op: WpOperation, page_url: str, live: dict, gsc: dict, ga: dict, idx: dict, audit_cmp: dict | None,
            key: str, why: str) -> str:
    lines = [f"{cp.label} for {page_url} (published {published_at(op):%Y-%m-%d}).", f"Result: {OUTCOME_LABEL.get(key, key)}. {why}",
             f"Live value: {live.get('detail')}"]
    if gsc.get("status") == "measured":
        b, a = gsc["page_before"], gsc["page_after"]
        lines.append(f"Search Console: impressions {b['impressions']} → {a['impressions']}, clicks {b['clicks']} → {a['clicks']}, "
                     f"CTR {b['ctr'] if b['ctr'] is not None else 'n/a'} → {a['ctr'] if a['ctr'] is not None else 'n/a'}, "
                     f"average position {b['position'] or 'n/a'} → {a['position'] or 'n/a'}. {gsc['assessment']['reason']}")
    else:
        lines.append(f"Search Console: {gsc.get('reason')}")
    if ga.get("status") == "measured":
        lines.append(f"GA4 organic sessions on the page: {ga['page_before']['sessions']:g} → {ga['page_after']['sessions']:g}. {ga['assessment']['reason']}")
    else:
        lines.append(f"GA4: {ga.get('reason')}")
    lines.append(f"Indexing: {idx.get('coverage_state') or idx.get('reason') or 'Not available'}")
    if audit_cmp:
        lines.append(f"Audit: score {audit_cmp.get('before_score')} → {audit_cmp.get('after_score')}; "
                     f"{len(audit_cmp.get('resolved') or [])} issue(s) resolved, {len(audit_cmp.get('introduced') or [])} new.")
    return "\n".join(lines)


async def ai_report(db: Session, site: Site, cp: Checkpoint, facts: dict) -> dict:
    """An explanation written by the configured AI provider from the recorded figures only. Not available without a provider."""
    from ..ai_providers import manager as ai_manager
    from ..ai_providers.errors import AIError
    from ..integrations import ai
    from ..models import User

    user = db.get(User, site.owner_id)
    try:
        cfg = ai_manager.resolve(db, user, "performance_analyst")
    except AIError as exc:
        return {"available": False, "reason": f"No AI provider is available for reports: {exc}"}
    prompt = (
        "You are an SEO analyst. Write a short performance report (max 180 words) about ONE published website change, using ONLY "
        "the JSON facts below. Rules: never invent numbers; if the outcome is waiting_for_data, insufficient_data, not_available "
        "or an early signal, say so plainly and do not call it an improvement; never claim the change caused a result (say "
        "'associated with' at most); mention the listed confounders; end with 1-3 concrete next steps (for example: wait for the "
        "day-28 assessment, check indexing, revise the text, roll back).\n\nFACTS:\n" + _json(facts))
    try:
        text = await ai.complete(cfg, prompt, max_tokens=700)
    except AIError as exc:
        return {"available": False, "reason": f"The AI provider did not answer: {exc}"}
    return {"available": True, "text": text.strip()[:4000], "provider": f"{cfg.get('provider')}:{cfg.get('model')}", "checkpoint": cp.key}


def _json(v: Any) -> str:
    import json

    return json.dumps(v, default=str, ensure_ascii=False)[:12000]


# ----------------------------------------------------------------------------- run
async def run(op_id: int, key: str, *, manual: bool = False, refresh_data: bool = True, use_ai: bool = True,
              client_factory=None, audit_fn=None) -> dict:
    """Run one checkpoint of one verified publish operation and store it as a snapshot. Reads WordPress; never writes to it."""
    from ..db import session_scope
    from ..integrations import ga4, gsc

    cp = BY_KEY[key]
    audit_fn = audit_fn or audit_url
    with session_scope() as db:
        op = db.get(WpOperation, op_id)
        if op is None or op.kind != "publish" or op.status != "verified":
            return {"error": "Only a verified publish operation has follow-ups."}
        site, page, conn = db.get(Site, op.site_id), db.get(WpPage, op.wp_page_id), db.get(WpConnection, op.connection_id)
        ch = db.get(OptChange, op.change_id) if op.change_id else None
        pub = published_at(op).date()
        now = utcnow()
        due = due_at(op, cp)
        notes: list[str] = []

        # 1. live state (read only)
        if conn is not None and conn.status == "connected":
            live = await live_state((client_factory or wp_sync.client_for)(conn), conn.capabilities or {}, page, op)
        else:
            live = {"state": "unreadable", "detail": "The WordPress connection is not active, so the live value could not be checked."}

        # 2. refresh Search Console and GA4 (project-scoped imports)
        if refresh_data:
            days = min(cp.window * 2 + 10, 480)
            if site.gsc_property and gsc.is_connected(db, site.owner_id):
                try:
                    await gsc.sync(db, site.owner_id, site.id, site.gsc_property, days=days)
                except gsc.GscError as exc:
                    notes.append(f"Search Console could not be refreshed: {exc}")
            else:
                notes.append("Search Console is not linked to this project (choose a property and connect Search Console).")
            if db.get(Ga4Link, site.id) is not None and ga4.enabled():
                try:
                    await ga4.sync(db, site.owner_id, site.id, days=days)
                except ga4.Ga4Error as exc:
                    notes.append(f"GA4 could not be refreshed: {exc}")
            else:
                notes.append("No GA4 property is linked to this project.")

        # 3. measurements
        gsc_f = gsc_figures(db, site.id, page.link, pub, cp.window, ch.target_query if ch else None, ch)
        ga_f = ga4_figures(db, site.id, page.link, pub, cp.window)

        # 4. indexing status
        if site.gsc_property and gsc.is_connected(db, site.owner_id):
            try:
                idx = await gsc.inspect_url(db, site.owner_id, site.gsc_property, page.link)
            except gsc.GscError as exc:
                idx = {"reason": f"Not available: {exc}"}
        else:
            idx = {"reason": "Not available: Search Console is not linked to this project."}

        # 5. fresh single-page audit, compared with the baseline taken before publishing
        audit_cmp = None
        if page.status == "publish" and page.link:
            try:
                audit = await audit_fn(page.link)
            except Exception as exc:  # noqa: BLE001 - recorded, never faked
                audit = {"ok": False, "error": f"The public page could not be audited ({type(exc).__name__}).", "score": None, "issues": []}
        else:
            audit = {"ok": False, "error": "The page is not public; no audit.", "score": None, "issues": []}
        snap = WpSnapshot(site_id=site.id, wp_page_id=page.id, operation_id=op.id, kind=kind_of(cp), url=page.link,
                          wp={"live": live}, public=audit.get("public") or {}, audit={k: v for k, v in audit.items() if k != "public"}, keywords={})
        db.add(snap)
        db.flush()
        baseline = db.get(WpSnapshot, op.backup_snapshot_id) if op.backup_snapshot_id else None
        if baseline is not None:
            audit_cmp = compare.build(baseline, snap, op)

        key_, why = outcome(cp, gsc_f, ga_f, live)
        text = summary(cp, op, page.link, live, gsc_f, ga_f, idx, audit_cmp, key_, why)
        facts = {"checkpoint": cp.label, "published": pub.isoformat(), "page": page.link, "change": {"element": ch.element if ch else None,
                 "from": next(iter((op.fields or {}).values()), {}).get("from"), "to": next(iter((op.fields or {}).values()), {}).get("to")},
                 "outcome": key_, "outcome_explanation": why, "live": live, "search_console": gsc_f, "ga4": ga_f, "indexing": idx,
                 "audit": {k: (audit_cmp or {}).get(k) for k in ("before_score", "after_score", "resolved", "introduced", "note")}, "notes": notes}
        report = await ai_report(db, site, cp, facts) if use_ai else {"available": False, "reason": "AI report not requested."}
        snap.keywords = {"checkpoint": cp.key, "label": cp.label, "day": cp.day, "window_days": cp.window, "published": pub.isoformat(),
                         "due_at": due.isoformat(), "ran_at": now.isoformat(), "late": (now - due).days >= 1 and not manual,
                         "manual": manual, "early_run": manual and now < due, "live": live, "gsc": gsc_f, "ga4": ga_f, "indexing": idx,
                         "audit_comparison": audit_cmp, "outcome": key_, "outcome_explanation": why, "summary": text, "report": report,
                         "notes": notes, "change_id": op.change_id}
        db.add(Alert(site_id=site.id, severity="high" if live.get("state") == "changed_since" else "low",
                     title=f"{cp.label} ready: {OUTCOME_LABEL.get(key_, key_)}",
                     message=text[:2000], data={"operation_id": op.id, "snapshot_id": snap.id, "checkpoint": cp.key}))
        db.commit()
        return {"snapshot_id": snap.id, "outcome": key_, "live_state": live.get("state")}


_running: set[tuple[int, str]] = set()


async def run_due(now: datetime | None = None) -> int:
    from ..db import session_scope

    with session_scope() as db:
        due = due_operations(db, now)
    n = 0
    for op_id, key in due:
        if (op_id, key) in _running:
            continue
        _running.add((op_id, key))
        try:
            await run(op_id, key)
            n += 1
        except Exception:  # noqa: BLE001 - one failing follow-up must not stop the others; it is retried on the next tick
            log.exception("follow-up %s/%s failed", op_id, key)
        finally:
            _running.discard((op_id, key))
    return n


async def followup_loop(interval_s: float = 600.0) -> None:
    """Runs while the backend runs: every 10 minutes, any due follow-up (also those missed while the backend was off: late)."""
    await asyncio.sleep(30)
    while True:
        try:
            await run_due()
        except Exception:  # noqa: BLE001 - the loop must survive transient errors
            log.exception("follow-up tick failed")
        await asyncio.sleep(interval_s)
