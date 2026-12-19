"""WordPress Automation API: connection per project, synchronisation, AI recommendations, approved publishing, before/after
comparison, Search Console performance and rollback.

Every route checks that the project (site) belongs to the signed-in user; other users' data looks like it does not exist.
Credentials are accepted on connect and never returned. Publishing, rollback and connection tests are rate limited per user.
"""
from __future__ import annotations

import io
import json
import zipfile
from collections import Counter
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..ai_providers import crypto
from ..db import get_db, session_scope
from ..integrations import ai
from ..jobs import JobLimitError, jobs
from ..models import (
    OptAuditLog,
    OptChange,
    SeoComparison,
    Site,
    User,
    WpConnection,
    WpOperation,
    WpPage,
    WpSnapshot,
    WpSyncRun,
    utcnow,
)
from ..optimization import workflow
from ..security.auth import current_user, get_site_for
from ..security.ratelimit import SlidingWindow
from ..wordpress import audit as wp_audit
from ..wordpress import compare, elementor, publish, recommend, seo_plugins
from ..wordpress import sync as wp_sync
from ..wordpress.client import WpClient, WPError, check_app_password, normalize_base
from .deps import page_params

router = APIRouter(tags=["wordpress"])
_limits = SlidingWindow()
PLUGIN_DIR = Path(__file__).resolve().parents[3] / "wordpress-plugin" / "qrm-seo-connector"


def _limit(user: User, action: str, per_minute: int) -> None:
    if not _limits.allow(f"{user.id}:{action}", per_minute):
        raise HTTPException(429, f"Too many {action} requests; wait a minute and try again.", headers={"Retry-After": "60"})


def _conn(db: Session, site: Site) -> WpConnection | None:
    return db.scalar(select(WpConnection).where(WpConnection.site_id == site.id))


def _conn_required(db: Session, site: Site) -> WpConnection:
    c = _conn(db, site)
    if c is None:
        raise HTTPException(404, "No WordPress site is connected to this project.")
    return c


def _page_for(db: Session, user: User, page_id: int) -> tuple[WpPage, Site]:
    p = db.get(WpPage, page_id)
    site = db.get(Site, p.site_id) if p else None
    if p is None or site is None or site.owner_id != user.id:
        raise HTTPException(404, "Page not found")
    return p, site


def _op_for(db: Session, user: User, op_id: int) -> tuple[WpOperation, Site]:
    op = db.get(WpOperation, op_id)
    site = db.get(Site, op.site_id) if op else None
    if op is None or site is None or site.owner_id != user.id:
        raise HTTPException(404, "Operation not found")
    return op, site


def _wp_error(exc: WPError) -> HTTPException:
    code = {"auth": 401, "permission": 403, "validation": 422, "not_found": 404, "rate_limited": 429, "unsupported": 409}.get(exc.kind, 502)
    return HTTPException(422 if code == 401 else code, {"message": str(exc), "kind": exc.kind})


def connection_out(c: WpConnection | None) -> dict | None:
    if c is None:
        return None
    caps = c.capabilities or {}
    return {"id": c.id, "site_id": c.site_id, "base_url": c.base_url, "username": c.username, "status": c.status,
            "has_credentials": bool(c.encrypted_credentials), "credential_hint": "Application Password saved (hidden)" if c.encrypted_credentials else None,
            "last_error": c.last_error, "last_tested_at": c.last_tested_at.isoformat() if c.last_tested_at else None,
            "last_sync_at": c.last_sync_at.isoformat() if c.last_sync_at else None,
            "site_name": caps.get("site_name"), "seo_plugin": caps.get("seo_plugin"), "companion": caps.get("companion") or {"active": False},
            "user": caps.get("user"), "can_read_drafts": caps.get("can_read_drafts"), "can_edit_pages": caps.get("can_edit_pages"),
            "can_edit_posts": caps.get("can_edit_posts"), "seo_writable": caps.get("seo_writable") or [], "advice": caps.get("advice") or [],
            "created_at": c.created_at.isoformat()}


def page_out(p: WpPage, rec_counts: dict | None = None) -> dict:
    seo = p.seo or {}
    a = p.audit or {}
    return {"id": p.id, "wp_id": p.wp_id, "wp_type": p.wp_type, "status": p.status, "title": p.title, "slug": p.slug, "link": p.link,
            "modified_gmt": p.modified_gmt, "word_count": p.word_count, "synced_at": p.synced_at.isoformat(),
            "analyzed_at": p.analyzed_at.isoformat() if p.analyzed_at else None, "removed": p.removed_at is not None,
            "seo_title": seo_plugins.current(seo, "title"), "meta_description": seo_plugins.current(seo, "description"),
            "seo_source": seo.get("source"), "audit_score": a.get("score") if a.get("ok") else None,
            "audit_at": a.get("fetched_at"), "recommendations": rec_counts or {}, "elementor": _elementor_out(p)}


def _elementor_out(p: WpPage) -> dict:
    el = (p.seo or {}).get("elementor") or {}
    return {"is_elementor": elementor.is_elementor(p), "checked": bool(el), "checked_at": el.get("checked_at"), "error": el.get("error"),
            "elementor_version": el.get("elementor_version"), "widget_texts": len(el.get("fields") or []), "images": len(el.get("images") or [])}


def op_out(op: WpOperation, ch: OptChange | None = None, page: WpPage | None = None) -> dict:
    return {"id": op.id, "op_uid": op.op_uid, "kind": op.kind, "status": op.status, "error": op.error, "error_kind": op.error_kind,
            "attempts": op.attempts, "change_id": op.change_id, "wp_page_id": op.wp_page_id, "target_operation_id": op.target_operation_id,
            "approved_version": op.approved_version, "fields": op.fields, "steps": (op.verification or {}).get("steps") or [],
            "verification": {k: v for k, v in (op.verification or {}).items() if k != "steps"},
            "before_modified": op.before_modified, "after_modified": op.after_modified, "backup_snapshot_id": op.backup_snapshot_id,
            "after_snapshot_id": op.after_snapshot_id, "job_id": op.job_id, "created_at": op.created_at.isoformat(),
            "finished_at": op.finished_at.isoformat() if op.finished_at else None,
            "can_retry": op.status in publish.RETRYABLE, "can_rollback": op.kind == "publish" and op.status == "verified",
            "element": ch.element if ch else None, "page_title": page.title if page else None, "url": page.link if page else None}


def comparison_out(c: SeoComparison | None) -> dict | None:
    if c is None:
        return None
    return {"id": c.id, "operation_id": c.operation_id, "before_score": c.before_score, "after_score": c.after_score, "score_delta": c.score_delta,
            "resolved": c.resolved, "introduced": c.introduced, "remaining": c.remaining, "changes": c.changes, "note": c.note,
            "before_snapshot_id": c.before_snapshot_id, "after_snapshot_id": c.after_snapshot_id, "updated_at": c.updated_at.isoformat(),
            "method": wp_audit.METHOD}


# ----------------------------------------------------------------------------- connection
@router.get("/wordpress/connections")
def list_connections(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    rows = db.execute(select(WpConnection, Site.name).join(Site, Site.id == WpConnection.site_id).where(Site.owner_id == user.id)).all()
    return {"items": [{**connection_out(c), "project": name} for c, name in rows]}


@router.get("/sites/{site_id}/wordpress")
def get_connection(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    return {"connection": connection_out(_conn(db, site)), "companion_plugin": {"download": "/api/wordpress/companion-plugin",
            "available": PLUGIN_DIR.is_dir()}}


class ConnectIn(BaseModel):
    base_url: str = Field(..., min_length=4, max_length=2048)
    username: str = Field(..., min_length=1, max_length=255)
    app_password: str | None = Field(None, max_length=200)


async def _test(db: Session, conn: WpConnection, client: WpClient | None = None) -> dict:
    try:
        client = client or wp_sync.client_for(conn)
        caps = await wp_sync.test_connection(client)
    except WPError as exc:
        conn.status, conn.last_error, conn.last_tested_at = "error", str(exc)[:500], utcnow()
        workflow.log(db, conn.site_id, "wp_connection", conn.id, "test", None, None, "error", str(exc)[:500])
        return {"ok": False, "message": str(exc), "kind": exc.kind}
    conn.capabilities, conn.status, conn.last_error, conn.last_tested_at = caps, "connected", None, utcnow()
    workflow.log(db, conn.site_id, "wp_connection", conn.id, "test", None, None, "connected", f"Connected as {caps['user']['name']}")
    return {"ok": True, "message": f"Connected to “{caps.get('site_name') or conn.base_url}” as {caps['user']['name']}."}


@router.put("/sites/{site_id}/wordpress")
async def connect(site_id: int, body: ConnectIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Connect or reconnect. The Application Password is optional when reconnecting with the saved one."""
    site = get_site_for(db, user, site_id)
    _limit(user, "connection test", 10)
    try:
        base = normalize_base(body.base_url)
        pw = check_app_password(body.app_password) if body.app_password and body.app_password.strip() else None
    except WPError as exc:
        raise _wp_error(exc) from exc
    conn = _conn(db, site)
    if pw is None and (conn is None or not conn.encrypted_credentials or wp_sync.credentials(conn) is None):
        raise HTTPException(422, {"message": "Enter the Application Password.", "kind": "validation"})
    if conn is None:
        conn = WpConnection(owner_id=user.id, site_id=site.id, base_url=base, username=body.username.strip(), capabilities={})
        db.add(conn)
    elif conn.base_url != base or conn.username != body.username.strip():
        conn.capabilities = {}
    conn.base_url, conn.username = base, body.username.strip()
    if pw:
        conn.encrypted_credentials = crypto.encrypt(json.dumps({"app_password": pw}))
    conn.status = "untested"
    db.flush()
    workflow.log(db, site.id, "wp_connection", conn.id, "connect", user.id, None, "untested", f"{base} as {conn.username}")
    result = await _test(db, conn)
    db.commit()
    return {"connection": connection_out(conn), "test": result}


@router.post("/sites/{site_id}/wordpress/test")
async def test(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    _limit(user, "connection test", 10)
    conn = _conn_required(db, site)
    result = await _test(db, conn)
    db.commit()
    return {"connection": connection_out(conn), "test": result}


@router.delete("/sites/{site_id}/wordpress")
def disconnect(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Removes the stored Application Password. Synced pages, recommendations, snapshots and history are kept."""
    site = get_site_for(db, user, site_id)
    conn = _conn_required(db, site)
    if db.scalar(select(WpOperation.id).where(WpOperation.connection_id == conn.id, WpOperation.status.in_(publish.ACTIVE))):
        raise HTTPException(409, "A publishing operation is running; wait for it to finish before disconnecting.")
    conn.encrypted_credentials, conn.status, conn.last_error = "", "disconnected", None
    workflow.log(db, site.id, "wp_connection", conn.id, "disconnect", user.id, None, "disconnected", "Application Password removed")
    db.commit()
    return {"connection": connection_out(conn)}


@router.get("/wordpress/companion-plugin")
def companion_plugin(user: User = Depends(current_user)) -> Response:
    if not PLUGIN_DIR.is_dir():
        raise HTTPException(404, "The companion plugin is not included in this installation.")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(PLUGIN_DIR.rglob("*")):
            if f.is_file():
                z.write(f, f"qrm-seo-connector/{f.relative_to(PLUGIN_DIR).as_posix()}")
    return Response(buf.getvalue(), media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="qrm-seo-connector.zip"'})


# ----------------------------------------------------------------------------- sync
class SyncIn(BaseModel):
    mode: str = Field("full", pattern="^(full|incremental)$")


@router.post("/sites/{site_id}/wordpress/sync", status_code=202)
async def start_sync(site_id: int, body: SyncIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    conn = _conn_required(db, site)
    if conn.status != "connected":
        raise HTTPException(409, "Test the WordPress connection successfully before synchronising.")
    if db.scalar(select(WpSyncRun.id).where(WpSyncRun.connection_id == conn.id, WpSyncRun.status == "running")):
        raise HTTPException(409, "A synchronisation is already running.")
    run = WpSyncRun(connection_id=conn.id, site_id=site.id, mode=body.mode, status="running", counts={}, errors=[], user_id=user.id)
    db.add(run)
    db.commit()
    run_id, conn_id = run.id, conn.id

    async def _job(ctx):
        with session_scope() as s:
            r, c = s.get(WpSyncRun, run_id), s.get(WpConnection, conn_id)
            try:
                await wp_sync.sync_connection(s, c, r, progress=lambda p, m: ctx.update(p, m))
            except WPError as exc:
                r.status, r.errors, r.finished_at = "failed", [str(exc)[:500]], utcnow()
                if exc.kind == "auth":
                    c.status, c.last_error = "error", str(exc)[:500]
            workflow.log(s, c.site_id, "wp_sync", r.id, "sync", user.id, None, r.status, json.dumps({k: v for k, v in r.counts.items() if isinstance(v, int)})[:500])
            return {"sync_run_id": r.id, "status": r.status, "counts": {k: v for k, v in r.counts.items() if isinstance(v, int)}}

    try:
        job_id = jobs.start("wordpress_sync", _job, owner_id=user.id, site_id=site.id)
    except JobLimitError as exc:
        run.status, run.errors, run.finished_at = "failed", [str(exc)], utcnow()
        db.commit()
        raise HTTPException(429, str(exc)) from exc
    run.job_id = job_id
    db.commit()
    return {"job_id": job_id, "sync_run_id": run.id}


def sync_out(r: WpSyncRun) -> dict:
    return {"id": r.id, "mode": r.mode, "status": r.status, "counts": r.counts, "errors": r.errors, "job_id": r.job_id,
            "started_at": r.started_at.isoformat(), "finished_at": r.finished_at.isoformat() if r.finished_at else None}


@router.get("/sites/{site_id}/wordpress/sync-runs")
def sync_runs(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    rows = db.scalars(select(WpSyncRun).where(WpSyncRun.site_id == site.id).order_by(WpSyncRun.id.desc()).limit(30)).all()
    return {"items": [sync_out(r) for r in rows]}


# ----------------------------------------------------------------------------- pages
def _rec_counts(db: Session, site_id: int) -> dict[int, dict]:
    out: dict[int, Counter] = {}
    for pid, st in db.execute(select(OptChange.wp_page_id, OptChange.status).where(OptChange.site_id == site_id, OptChange.wp_page_id.isnot(None))):
        out.setdefault(pid, Counter())[st] += 1
    return {k: dict(v) for k, v in out.items()}


@router.get("/sites/{site_id}/wordpress/pages")
def list_pages(site_id: int, q: str | None = Query(None, max_length=200), wp_type: str | None = None, status: str | None = None,
               include_removed: bool = False, page: int = 1, per_page: int = 50, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    cond = [WpPage.site_id == site.id]
    if not include_removed:
        cond.append(WpPage.removed_at.is_(None))
    if wp_type in ("page", "post"):
        cond.append(WpPage.wp_type == wp_type)
    if status and status != "all":
        cond.append(WpPage.status == status)
    if q:
        cond.append(func.lower(WpPage.title).like(f"%{q.lower()}%") | func.lower(WpPage.link).like(f"%{q.lower()}%"))
    total = db.scalar(select(func.count()).select_from(WpPage).where(*cond))
    offset, limit = page_params(page, per_page)
    rows = db.scalars(select(WpPage).where(*cond).order_by(WpPage.wp_type, WpPage.title).offset(offset).limit(limit)).all()
    counts = _rec_counts(db, site.id)
    return {"total": total, "items": [page_out(p, counts.get(p.id)) for p in rows]}


@router.get("/wordpress/pages/{page_id}")
def get_page(page_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    p, site = _page_for(db, user, page_id)
    from .optimization import change_out

    changes = db.scalars(select(OptChange).where(OptChange.wp_page_id == p.id).order_by(OptChange.id.desc())).all()
    ops = db.scalars(select(WpOperation).where(WpOperation.wp_page_id == p.id).order_by(WpOperation.id.desc()).limit(50)).all()
    snaps = db.execute(select(WpSnapshot.id, WpSnapshot.kind, WpSnapshot.operation_id, WpSnapshot.created_at)
                       .where(WpSnapshot.wp_page_id == p.id).order_by(WpSnapshot.id.desc()).limit(100)).all()
    return {**page_out(p), "seo": p.seo, "headings": p.headings, "images": p.images, "internal_links": p.internal_links,
            "featured_media": p.featured_media, "categories": p.categories, "tags": p.tags, "excerpt": p.excerpt, "audit": p.audit,
            "recommendations": [change_out(c) for c in changes], "operations": [op_out(o) for o in ops],
            "snapshots": [{"id": i, "kind": k, "operation_id": o, "created_at": c.isoformat()} for i, k, o, c in snaps]}


@router.post("/wordpress/pages/{page_id}/audit")
async def audit_page(page_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    p, _site = _page_for(db, user, page_id)
    if p.status != "publish" or not p.link:
        raise HTTPException(409, "Only published pages have a public URL to audit.")
    _limit(user, "page audit", 30)
    res = await wp_audit.audit_url(p.link)
    if res.get("ok"):
        p.audit = res
    db.commit()
    return {"audit": res, "page": page_out(p)}


@router.post("/wordpress/pages/{page_id}/elementor/check")
async def check_elementor(page_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Read (never write) the page's Elementor widgets through the companion plugin, so its recommendations can be classified."""
    p, site = _page_for(db, user, page_id)
    _limit(user, "page audit", 30)
    conn = _conn_required(db, site)
    if conn.status != "connected":
        raise HTTPException(409, "The WordPress connection is not active. Test or reconnect it first.")
    await elementor.refresh(wp_sync.client_for(conn), conn.capabilities or {}, p)
    db.commit()
    return {"page": page_out(p)}


class AnalyzeIn(BaseModel):
    page_ids: list[int] = Field(default_factory=list, max_length=50)
    note: str = Field("", max_length=500)
    provider: str | None = None
    model: str | None = None


@router.post("/sites/{site_id}/wordpress/analyze", status_code=202)
async def analyze(site_id: int, body: AnalyzeIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """AI recommendations for the selected pages (a background job: audit each public page, then ask the AI provider)."""
    site = get_site_for(db, user, site_id)
    if not body.page_ids:
        raise HTTPException(422, "Select at least one page.")
    pages = db.scalars(select(WpPage).where(WpPage.id.in_(body.page_ids), WpPage.site_id == site.id)).all()
    if len(pages) != len(set(body.page_ids)):
        raise HTTPException(404, "Page not found")
    try:  # fail fast when no AI provider is configured
        from ..ai_providers import manager as ai_manager

        cfg = ai_manager.resolve(db, user, "page_optimizer", body.provider, body.model)
        if not cfg or cfg.get("provider", "none") == "none":
            raise HTTPException(409, "No AI provider is configured. Add one under Integrations → AI Providers.")
    except ai_manager.AIConfigError as exc:
        raise HTTPException(409, str(exc)) from exc
    ids, uid, sid = [p.id for p in pages], user.id, site.id

    async def _job(ctx):
        out = {"pages": len(ids), "created": 0, "updated": 0, "dropped": 0, "errors": []}
        for n, pid in enumerate(ids):
            ctx.update(n / len(ids), f"Analysing page {n + 1} of {len(ids)}", force=True)
            with session_scope() as s:
                pg, st, u = s.get(WpPage, pid), s.get(Site, sid), s.get(User, uid)
                try:
                    if pg.status == "publish" and pg.link:
                        res = await wp_audit.audit_url(pg.link)
                        if res.get("ok"):
                            pg.audit = res
                            s.commit()
                    r = await recommend.analyze(s, st, u, pg, note=body.note, provider=body.provider, model=body.model)
                    out["created"] += len(r["created"])
                    out["updated"] += len(r["updated"])
                    out["dropped"] += len(r["dropped"])
                except (recommend.RecommendError, ai.AIError) as exc:
                    out["errors"].append(f"{pg.title or pg.link}: {exc}"[:300])
        return out

    try:
        return {"job_id": jobs.start("wordpress_analyze", _job, owner_id=user.id, site_id=site.id)}
    except JobLimitError as exc:
        raise HTTPException(429, str(exc)) from exc


# ----------------------------------------------------------------------------- recommendations
@router.get("/sites/{site_id}/wordpress/recommendations")
def list_recommendations(site_id: int, status: str | None = None, wp_page_id: int | None = None, page: int = 1, per_page: int = 50,
                         user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    from .optimization import change_out

    site = get_site_for(db, user, site_id)
    cond = [OptChange.site_id == site.id, OptChange.wp_page_id.isnot(None)]
    if status and status != "all":
        cond.append(OptChange.status.in_(status.split(",")))
    if wp_page_id:
        cond.append(OptChange.wp_page_id == wp_page_id)
    total = db.scalar(select(func.count()).select_from(OptChange).where(*cond))
    offset, limit = page_params(page, per_page)
    rows = db.scalars(select(OptChange).where(*cond).order_by(OptChange.updated_at.desc(), OptChange.id.desc()).offset(offset).limit(limit)).all()
    titles = dict(db.execute(select(WpPage.id, WpPage.title).where(WpPage.id.in_({r.wp_page_id for r in rows}))).all()) if rows else {}
    return {"total": total, "items": [{**change_out(r), "page_title": titles.get(r.wp_page_id)} for r in rows]}


class PublishIn(BaseModel):
    change_ids: list[int] = Field(..., min_length=1, max_length=50)


def _start_ops(op_ids: list[int], user: User, site_id: int, kind: str) -> int:
    async def _job(ctx):
        out = Counter()
        for n, oid in enumerate(op_ids):
            ctx.update(n / len(op_ids), f"Operation {n + 1} of {len(op_ids)}", force=True)
            r = await publish.run(oid)
            out[r.get("status", "failed")] += 1
        return {"operations": len(op_ids), "by_status": dict(out)}
    return jobs.start(kind, _job, owner_id=user.id, site_id=site_id)


@router.post("/sites/{site_id}/wordpress/publish", status_code=202)
async def publish_changes(site_id: int, body: PublishIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Publish approved changes. Each change gets its own operation (idempotent per approval); results are per change, so a batch
    can be partly published. Operations on the same page run one after another."""
    site = get_site_for(db, user, site_id)
    _limit(user, "publish", 30)
    conn = _conn_required(db, site)
    if conn.status != "connected":
        raise HTTPException(409, "The WordPress connection is not active. Test or reconnect it first.")
    results, to_run = [], []
    for cid in dict.fromkeys(body.change_ids):
        ch = db.get(OptChange, cid)
        if ch is None or ch.site_id != site.id:
            results.append({"change_id": cid, "ok": False, "error": "Change not found"})
            continue
        try:
            op, created = publish.create_publish(db, ch, user.id)
        except publish.PublishError as exc:
            results.append({"change_id": cid, "ok": False, "error": str(exc), "kind": exc.kind})
            continue
        db.flush()
        if created or op.status == "queued":
            to_run.append(op.id)
        results.append({"change_id": cid, "ok": True, "operation": op_out(op), "already_existed": not created})
    db.commit()
    job_id = None
    if to_run:
        try:
            job_id = _start_ops(to_run, user, site.id, "wordpress_publish")
        except JobLimitError as exc:
            for oid in to_run:
                o = db.get(WpOperation, oid)
                o.status, o.error_kind, o.error = "failed", "rate_limited", str(exc)
            db.commit()
            raise HTTPException(429, str(exc)) from exc
        for oid in to_run:
            db.get(WpOperation, oid).job_id = job_id
        db.commit()
    return {"job_id": job_id, "results": results}


@router.post("/changes/{change_id}/publish", status_code=202)
async def publish_one(change_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    ch = db.get(OptChange, change_id)
    site = db.get(Site, ch.site_id) if ch else None
    if ch is None or site is None or site.owner_id != user.id:
        raise HTTPException(404, "Change not found")
    out = await publish_changes(site.id, PublishIn(change_ids=[change_id]), user, db)
    r = out["results"][0]
    if not r["ok"]:
        raise HTTPException(409 if r.get("kind") == "busy" else 422, r["error"])
    return {"job_id": out["job_id"], "operation": r["operation"], "already_existed": r["already_existed"]}


# ----------------------------------------------------------------------------- operations
@router.get("/sites/{site_id}/wordpress/operations")
def list_operations(site_id: int, status: str | None = None, kind: str | None = None, page: int = 1, per_page: int = 50,
                    user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    cond = [WpOperation.site_id == site.id]
    if status and status != "all":
        cond.append(WpOperation.status.in_(status.split(",")))
    if kind in ("publish", "rollback"):
        cond.append(WpOperation.kind == kind)
    total = db.scalar(select(func.count()).select_from(WpOperation).where(*cond))
    offset, limit = page_params(page, per_page)
    rows = db.scalars(select(WpOperation).where(*cond).order_by(WpOperation.id.desc()).offset(offset).limit(limit)).all()
    chs = {c.id: c for c in db.scalars(select(OptChange).where(OptChange.id.in_({r.change_id for r in rows if r.change_id})))} if rows else {}
    pages = {p.id: p for p in db.scalars(select(WpPage).where(WpPage.id.in_({r.wp_page_id for r in rows})))} if rows else {}
    rolled = {r.target_operation_id for r in db.scalars(select(WpOperation).where(WpOperation.site_id == site.id, WpOperation.kind == "rollback",
                                                                               WpOperation.status == "verified"))}
    items = []
    for r in rows:
        o = op_out(r, chs.get(r.change_id), pages.get(r.wp_page_id))
        if r.id in rolled:
            o["rolled_back"], o["can_rollback"] = True, False
        items.append(o)
    return {"total": total, "items": items}


@router.get("/wordpress/operations/{op_id}")
def get_operation(op_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    from .optimization import change_out

    op, _site = _op_for(db, user, op_id)
    ch = db.get(OptChange, op.change_id) if op.change_id else None
    page = db.get(WpPage, op.wp_page_id)
    snaps = {s.id: s for s in db.scalars(select(WpSnapshot).where(WpSnapshot.id.in_([i for i in (op.backup_snapshot_id, op.after_snapshot_id) if i])))}

    def snap_out(sid):
        s = snaps.get(sid)
        if s is None:
            return None
        wp = dict(s.wp or {})
        wp["content_excerpt"] = (wp.pop("content", "") or "")[:3000]
        return {"id": s.id, "kind": s.kind, "url": s.url, "created_at": s.created_at.isoformat(), "wp": wp, "public": s.public, "audit": s.audit,
                "keywords": s.keywords}

    rollback = db.scalar(select(WpOperation).where(WpOperation.target_operation_id == op.id, WpOperation.kind == "rollback")
                         .order_by(WpOperation.id.desc()))
    out = op_out(op, ch, page)
    if rollback is not None and rollback.status == "verified":
        out["can_rollback"] = False
    log = db.scalars(select(OptAuditLog).where(OptAuditLog.entity == "wp_operation", OptAuditLog.entity_id == op.id).order_by(OptAuditLog.id)).all()
    return {**out, "change": change_out(ch) if ch else None, "page": page_out(page) if page else None,
            "backup_snapshot": snap_out(op.backup_snapshot_id), "after_snapshot": snap_out(op.after_snapshot_id),
            "comparison": comparison_out(db.scalar(select(SeoComparison).where(SeoComparison.operation_id == op.id))),
            "rollback": op_out(rollback) if rollback else None,
            "log": [{"action": r.action, "to_status": r.to_status, "note": r.note, "created_at": r.created_at.isoformat()} for r in log]}


@router.post("/wordpress/operations/{op_id}/retry", status_code=202)
async def retry_operation(op_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    op, site = _op_for(db, user, op_id)
    _limit(user, "publish", 30)
    if op.status not in publish.RETRYABLE:
        raise HTTPException(409, "Only failed operations can be retried. A conflict needs the change to be reviewed and approved again.")
    busy = publish.active_operation(db, op.wp_page_id)
    if busy is not None:
        raise HTTPException(409, f"Operation {busy.op_uid} is running on this page.")
    workflow.log(db, site.id, "wp_operation", op.id, "retry", user.id, op.status, "queued", "")
    try:
        op.job_id = _start_ops([op.id], user, site.id, "wordpress_publish")
    except JobLimitError as exc:
        raise HTTPException(429, str(exc)) from exc
    db.commit()
    return {"job_id": op.job_id, "operation": op_out(op)}


class RollbackIn(BaseModel):
    confirm_overwrite: bool = False


@router.post("/wordpress/operations/{op_id}/rollback", status_code=202)
async def rollback_operation(op_id: int, body: RollbackIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    target, site = _op_for(db, user, op_id)
    _limit(user, "publish", 30)
    conn = db.get(WpConnection, target.connection_id)
    if conn is None or conn.status != "connected":
        raise HTTPException(409, "The WordPress connection is not active. Test or reconnect it first.")
    try:
        op, _created = publish.create_rollback(db, target, user.id, body.confirm_overwrite)
    except publish.PublishError as exc:
        raise HTTPException(409, str(exc)) from exc
    db.commit()
    if op.status == "queued":
        try:
            op.job_id = _start_ops([op.id], user, site.id, "wordpress_rollback")
        except JobLimitError as exc:
            raise HTTPException(429, str(exc)) from exc
        db.commit()
    return {"job_id": op.job_id, "operation": op_out(op)}


@router.post("/wordpress/operations/{op_id}/recompare")
async def recompare(op_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    op, _site = _op_for(db, user, op_id)
    _limit(user, "page audit", 30)
    try:
        comp = await publish.recompare(db, op)
    except publish.PublishError as exc:
        raise HTTPException(409, str(exc)) from exc
    except WPError as exc:
        raise _wp_error(exc) from exc
    db.commit()
    return {"comparison": comparison_out(comp)}


@router.get("/wordpress/operations/{op_id}/performance")
def performance(op_id: int, window: int = 28, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    op, site = _op_for(db, user, op_id)
    if op.kind != "publish" or op.status != "verified" or op.finished_at is None:
        raise HTTPException(409, "Search performance is measured only for verified publish operations.")
    page = db.get(WpPage, op.wp_page_id)
    ch = db.get(OptChange, op.change_id) if op.change_id else None
    try:
        return compare.performance(db, site.id, page.link, op.finished_at.date(), window, ch.target_query if ch else None)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


# ----------------------------------------------------------------------------- overview
@router.get("/sites/{site_id}/wordpress/overview")
def overview(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    conn = _conn(db, site)
    connected = db.scalar(select(func.count()).select_from(WpConnection).join(Site, Site.id == WpConnection.site_id)
                          .where(Site.owner_id == user.id, WpConnection.status == "connected")) or 0
    pages = db.execute(select(WpPage.analyzed_at).where(WpPage.site_id == site.id, WpPage.removed_at.is_(None))).all()
    recs = Counter(s for (s,) in db.execute(select(OptChange.status).where(OptChange.site_id == site.id, OptChange.wp_page_id.isnot(None))))
    ops = Counter(s for (s,) in db.execute(select(WpOperation.status).where(WpOperation.site_id == site.id, WpOperation.kind == "publish")))
    deltas = [d for (d,) in db.execute(select(SeoComparison.score_delta).where(SeoComparison.site_id == site.id, SeoComparison.score_delta.isnot(None)))]
    return {
        "connection": connection_out(conn), "connected_websites": connected, "synced_pages": len(pages),
        "pages_analyzed": sum(1 for (a,) in pages if a), "recommendations_generated": sum(recs.values()),
        "pending_approvals": recs.get("suggested", 0) + recs.get("under_review", 0), "approved": recs.get("approved", 0),
        "rejected": recs.get("rejected", 0), "published": ops.get("verified", 0),
        "failed": ops.get("failed", 0) + ops.get("verification_failed", 0) + ops.get("conflict", 0),
        "publishing": ops.get("queued", 0) + ops.get("running", 0), "rolled_back": recs.get("reverted", 0),
        "average_score_change": round(sum(deltas) / len(deltas), 1) if deltas else None, "comparisons": len(deltas),
        "score_note": "Average change of the single-page audit score across compared publish operations (technical audit only, not rankings).",
    }


@router.get("/sites/{site_id}/wordpress/comparisons")
def list_comparisons(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    rows = db.execute(select(SeoComparison, WpPage.title, WpPage.link, WpOperation.op_uid, WpOperation.change_id)
                      .join(WpPage, WpPage.id == SeoComparison.wp_page_id).join(WpOperation, WpOperation.id == SeoComparison.operation_id)
                      .where(SeoComparison.site_id == site.id).order_by(SeoComparison.id.desc()).limit(200)).all()
    elements = dict(db.execute(select(OptChange.id, OptChange.element).where(OptChange.id.in_({r[4] for r in rows if r[4]})))) if rows else {}
    return {"items": [{**comparison_out(c), "page_title": t, "url": link, "op_uid": uid, "element": elements.get(cid)} for c, t, link, uid, cid in rows]}
