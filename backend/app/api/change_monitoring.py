"""Change History and SEO Performance Monitoring for WordPress publishing, plus the project's analytics data coverage.

Change History lists every live change (publish and rollback operations) with its previous and new value, publication time,
recommendation, verification and rollback information. Performance Monitoring lists the day-10 / day-28 / day-90 follow-ups of
each verified publish. Nothing here writes to WordPress.
"""
from __future__ import annotations

import re

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..integrations import ga4, gsc
from ..jobs import JobLimitError, jobs
from ..models import Ga4Link, Ga4Row, GscRow, OptChange, Site, User, WpConnection, WpOperation, WpPage, WpSnapshot
from ..security.auth import current_user, get_site_for
from ..services import site_scope
from ..services.settings_store import get_private
from ..wordpress import followup
from .deps import page_params

router = APIRouter(tags=["change-monitoring"])


def _ops_for_site(db: Session, user: User, site_id: int) -> Site:
    return get_site_for(db, user, site_id)


def _entry(op: WpOperation) -> tuple[str | None, dict]:
    return next(iter((op.fields or {}).items()), (None, {}))


def _value(v):
    return v if v is None or isinstance(v, str) else str(v)


def history_row(db: Session, op: WpOperation, page: WpPage | None, ch: OptChange | None) -> dict:
    field, e = _entry(op)
    rb = followup.rollback_of(db, op) if op.kind == "publish" else None
    last_fu = None
    if op.kind == "publish" and op.status == "verified":
        ran = followup.done(db, op)
        last_fu = ran.get("trend") or ran.get("assessment") or ran.get("early")
    live = ((last_fu.keywords or {}).get("live") or {}) if last_fu else {}
    return {
        "operation_id": op.id, "op_uid": op.op_uid, "kind": op.kind, "status": op.status, "error": op.error,
        "wp_page_id": op.wp_page_id, "page_url": page.link if page else None, "page_title": page.title if page else None,
        "recommendation_id": op.change_id, "element": ch.element if ch else (e or {}).get("element"), "field": field,
        "method": ("Elementor widget " + f"{e.get('widget')} {e.get('element_id')} ({e.get('path')})" if field == "elementor" else
                   f"Media Library item #{e.get('media_id')}" if field == "media" else field),
        "previous_value": _value((e or {}).get("from")), "new_value": _value((e or {}).get("to")),
        "approved_version": op.approved_version, "published_at": op.finished_at.isoformat() if op.finished_at else None,
        "created_at": op.created_at.isoformat(), "verified": op.status == "verified",
        "verification": {k: v for k, v in (op.verification or {}).items() if k != "steps"},
        "public_check": (e or {}).get("public_check"), "backup_snapshot_id": op.backup_snapshot_id,
        "rollback": ({"operation_id": rb.id, "op_uid": rb.op_uid, "at": rb.finished_at.isoformat() if rb.finished_at else None}
                     if rb else None),
        "rolls_back_operation_id": op.target_operation_id if op.kind == "rollback" else None,
        "can_rollback": op.kind == "publish" and op.status == "verified" and rb is None,
        "live_state": live.get("state"), "live_checked_at": last_fu.created_at.isoformat() if last_fu else None,
    }


@router.get("/sites/{site_id}/wordpress/change-history")
def change_history(site_id: int, status: str | None = None, page: int = 1, per_page: int = 50,
                   user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = _ops_for_site(db, user, site_id)
    cond = [WpOperation.site_id == site.id]
    if status == "live":
        cond.append(WpOperation.status == "verified")
    elif status:
        cond.append(WpOperation.status.in_(status.split(",")))
    total = db.scalar(select(func.count()).select_from(WpOperation).where(*cond))
    offset, limit = page_params(page, per_page)
    ops = db.scalars(select(WpOperation).where(*cond).order_by(WpOperation.id.desc()).offset(offset).limit(limit)).all()
    pages = {p.id: p for p in db.scalars(select(WpPage).where(WpPage.id.in_({o.wp_page_id for o in ops})))} if ops else {}
    chs = {c.id: c for c in db.scalars(select(OptChange).where(OptChange.id.in_({o.change_id for o in ops if o.change_id})))} if ops else {}
    return {"total": total, "items": [history_row(db, o, pages.get(o.wp_page_id), chs.get(o.change_id)) for o in ops]}


def _monitor_row(db: Session, op: WpOperation, page: WpPage | None, ch: OptChange | None) -> dict:
    return {**history_row(db, op, page, ch), "checkpoints": followup.schedule(db, op)}


@router.get("/sites/{site_id}/wordpress/performance")
def performance_overview(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = _ops_for_site(db, user, site_id)
    ops = db.scalars(select(WpOperation).where(WpOperation.site_id == site.id, WpOperation.kind == "publish", WpOperation.status == "verified")
                     .order_by(WpOperation.id.desc()).limit(200)).all()
    pages = {p.id: p for p in db.scalars(select(WpPage).where(WpPage.id.in_({o.wp_page_id for o in ops})))} if ops else {}
    chs = {c.id: c for c in db.scalars(select(OptChange).where(OptChange.id.in_({o.change_id for o in ops if o.change_id})))} if ops else {}
    rows = [_monitor_row(db, o, pages.get(o.wp_page_id), chs.get(o.change_id)) for o in ops]
    counts: dict[str, int] = {}
    for r in rows:
        for c in r["checkpoints"]:
            counts[c["state"]] = counts.get(c["state"], 0) + 1
    return {"items": rows, "counts": counts, "coverage": coverage(db, site, check_tags=False),
            "checkpoints": [{"key": c.key, "label": c.label, "day": c.day, "runs_on_day": c.run_day, "window_days": c.window} for c in followup.CHECKPOINTS],
            "method": ("Each checkpoint compares the same number of days before and after publishing, for the page and for the whole "
                       "project, so a project-wide rise or fall is not credited to the change. The day-10 review is an early signal "
                       "only; the day-28 assessment is the meaningful one; the day-90 trend needs 90 days of data on both sides. "
                       "Results show associations, not proof that a change caused them.")}


def snapshot_out(s: WpSnapshot) -> dict:
    k = s.keywords or {}
    return {"id": s.id, "kind": s.kind, "created_at": s.created_at.isoformat(), "url": s.url, **k,
            "audit_score": (s.audit or {}).get("score") if (s.audit or {}).get("ok") else None, "audit_error": (s.audit or {}).get("error")}


@router.get("/wordpress/operations/{op_id}/followups")
def operation_followups(op_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    op = db.get(WpOperation, op_id)
    site = db.get(Site, op.site_id) if op else None
    if op is None or site is None or site.owner_id != user.id:
        raise HTTPException(404, "Operation not found")
    page = db.get(WpPage, op.wp_page_id)
    ch = db.get(OptChange, op.change_id) if op.change_id else None
    snaps = db.scalars(select(WpSnapshot).where(WpSnapshot.operation_id == op.id, WpSnapshot.kind.like("followup_%")).order_by(WpSnapshot.id.desc())).all()
    return {**_monitor_row(db, op, page, ch), "followups": [snapshot_out(s) for s in snaps]}


class RunIn(BaseModel):
    use_ai: bool = True


@router.post("/wordpress/operations/{op_id}/followups/{key}/run", status_code=202)
async def run_followup(op_id: int, key: str, body: RunIn | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Run a checkpoint now (also before it is due: it is then labelled an early, manual run). Reads only; never writes to WordPress."""
    op = db.get(WpOperation, op_id)
    site = db.get(Site, op.site_id) if op else None
    if op is None or site is None or site.owner_id != user.id:
        raise HTTPException(404, "Operation not found")
    if key not in followup.BY_KEY:
        raise HTTPException(422, "Unknown checkpoint")
    if op.kind != "publish" or op.status != "verified":
        raise HTTPException(409, "Only a verified publish has follow-ups.")
    if followup.rollback_of(db, op) is not None:
        raise HTTPException(409, "This change was rolled back; its monitoring has stopped.")
    use_ai = (body or RunIn()).use_ai

    async def _job(ctx):
        ctx.update(0.1, "Reading WordPress, Search Console and GA4", force=True)
        return await followup.run(op_id, key, manual=True, use_ai=use_ai)

    try:
        job_id = jobs.start("wordpress_followup", _job, owner_id=user.id, site_id=site.id)
    except JobLimitError as exc:
        raise HTTPException(429, str(exc)) from exc
    return {"job_id": job_id}


# ----------------------------------------------------------------------------- data coverage
def coverage(db: Session, site: Site, check_tags: bool = False, tags: dict | None = None) -> dict:
    """What analytics data this project has: Search Console and GA4 link, connection health, stored rows and scope."""
    scope = site_scope.describe(db, site)
    tok = get_private(db, f"gsc_tokens:{site.owner_id}") or {}
    g_rows = db.execute(select(GscRow.dataset, func.count(), func.min(GscRow.day), func.max(GscRow.day))
                        .where(GscRow.site_id == site.id).group_by(GscRow.dataset)).all()
    usable = gsc.is_connected(db, site.owner_id)  # its own grant, or another Google grant of the account that covers Search Console
    gsc_out = {"property": site.gsc_property, "connected": usable, "revoked": bool(tok.get("revoked")) and not usable,
               "datasets": {d: {"rows": n, "from": a.isoformat() if a else None, "to": b.isoformat() if b else None} for d, n, a, b in g_rows}}
    problems = []
    if usable:
        pass
    elif not tok:
        problems.append("Search Console is not connected (Settings → Integrations).")
    elif tok.get("revoked"):
        problems.append("Google no longer accepts the Search Console connection: connect Search Console again.")
    if not site.gsc_property:
        problems.append("No Search Console property is chosen for this project.")
    link = db.get(Ga4Link, site.id)
    ga_rows = db.scalar(select(func.count()).select_from(Ga4Row).where(Ga4Row.site_id == site.id)) if link else 0
    ga_out = {"linked": link is not None, "property_id": link.property_id if link else None,
              "property_name": link.property_name if link else None, "rows": ga_rows,
              "synced": [link.synced_start.isoformat() if link and link.synced_start else None, link.synced_end.isoformat() if link and link.synced_end else None],
              "connected": ga4.connection(db, site.owner_id).get("connected") if ga4.enabled() else False}
    if link is None:
        problems.append("No GA4 property is linked to this project.")
    out = {"scope": scope, "search_console": gsc_out, "ga4": ga_out, "problems": problems}
    if tags is not None:
        out["tags"] = tags
    return out


TAG_RE = re.compile(r"\b(G-[A-Z0-9]{6,12}|GTM-[A-Z0-9]{4,10}|UA-\d{4,10}-\d{1,4})\b")


async def page_tags(urls: list[str]) -> dict:
    """Analytics tag IDs found in the public HTML of the project's pages (read-only GET requests)."""
    from ..plugins import base as plugin_base

    out = {}
    async with plugin_base.make_client(20) as client:
        for u in urls[:10]:
            try:
                r = await client.get(u, follow_redirects=True)
                out[u] = sorted(set(TAG_RE.findall(r.text))) if r.status_code == 200 else f"HTTP {r.status_code}"
            except httpx.HTTPError as exc:
                out[u] = f"Not reachable ({type(exc).__name__})"
    return out


@router.get("/sites/{site_id}/analytics-coverage")
async def analytics_coverage(site_id: int, check_tags: bool = False, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    tags = None
    if check_tags:
        conn = db.scalar(select(WpConnection).where(WpConnection.site_id == site.id))
        urls = [p.link for p in db.scalars(select(WpPage).where(WpPage.site_id == site.id, WpPage.status == "publish", WpPage.removed_at.is_(None)).limit(10))] if conn else []
        tags = await page_tags(urls or [site.url])
    out = coverage(db, site, tags=tags)
    if tags is not None and not any(isinstance(v, list) and v for v in tags.values()):
        out["problems"].append("No GA4 or Google Tag Manager tag was found on the project's public pages: GA4 cannot record their traffic.")
    return out
