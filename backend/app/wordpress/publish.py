"""Publishing approved recommendations to WordPress, and rolling them back.

Publish (one approved change = one operation, each with a unique operation ID):
 1. validate   the change is approved, the approval matches the current version and hash, the value is safe
 2. connection the connection is active and its credentials decrypt
 3. latest     read the page now in edit context (this also proves the user may edit it: 401/403 stop here)
 4. conflict   the page was not edited by someone else since the recommendation was made, and the exact value or content
               fragment to change is still there; otherwise stop, withdraw the approval and ask for review
 5. backup     insert a baseline snapshot (WordPress data, public page, single-page audit, Search Console figures)
 6. apply      send only the approved field(s); the publication status is never sent
 7. verify     read the page back from WordPress and compare with what was approved; only a match is "verified"
 8. record     mark the change applied (via wordpress), refresh the stored page, then audit the public URL again, insert the
               after snapshot and the before/after comparison

Idempotency: the operation's key is (change, approved version, approval time). A second request for the same approval returns
the existing operation. A retry first reads WordPress: if the value is already saved (for example after a timeout), nothing is
sent again. Only one operation per page runs at a time.

Rollback restores the values saved in the backup snapshot for the fields that operation changed, after checking that the live
values are still the ones published (otherwise it stops unless the person confirms), and verifies the restored values the same way.
"""
from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from ..ai_providers.errors import redact
from ..models import OptChange, SeoComparison, Site, WpConnection, WpOperation, WpPage, WpSnapshot, utcnow
from ..optimization import optimizer, results, workflow
from ..optimization.opportunities import norm_url
from . import audit as wp_audit_mod
from . import compare, elementor, seo_plugins
from . import content as wp_content
from . import sync as wp_sync
from .audit import audit_url
from .client import WpClient, WPError

AuditFn = Callable[[str], Awaitable[dict]]
ACTIVE = ("queued", "running")
RETRYABLE = ("failed", "verification_failed")
_locks: dict[int, asyncio.Lock] = {}


class PublishError(RuntimeError):
    def __init__(self, message: str, kind: str = "validation") -> None:
        super().__init__(message)
        self.kind = kind


def _lock(page_id: int) -> asyncio.Lock:
    if page_id not in _locks:
        _locks[page_id] = asyncio.Lock()
    return _locks[page_id]


def idempotency_key(ch: OptChange) -> str:
    return f"publish:{ch.id}:v{ch.approved_version}:{ch.approved_at.isoformat() if ch.approved_at else 'none'}"[:120]


def active_operation(db: Session, page_id: int) -> WpOperation | None:
    return db.scalar(select(WpOperation).where(WpOperation.wp_page_id == page_id, WpOperation.status.in_(ACTIVE)))


def _step(op: WpOperation, name: str, status: str, detail: str = "") -> None:
    v = dict(op.verification or {})
    steps = [s for s in v.get("steps") or [] if s.get("name") != name]
    steps.append({"name": name, "status": status, "detail": detail[:1000], "at": utcnow().isoformat()})
    v["steps"] = steps
    op.verification = v
    s = object_session(op)
    if s is not None and op.id is not None:  # each step is committed: progress is visible and no write lock is held across HTTP calls
        s.commit()


# ----------------------------------------------------------------------------- creating operations
def create_publish(db: Session, ch: OptChange, user_id: int | None) -> tuple[WpOperation, bool]:
    """(operation, created). An existing operation for the same approval is returned instead of writing twice."""
    if ch.wp_page_id is None:
        raise PublishError("This change is not linked to a synced WordPress page.")
    if ch.approved_version is not None:  # same approval requested again (double click, retry, a second tab): same operation
        existing = db.scalar(select(WpOperation).where(WpOperation.idempotency_key == idempotency_key(ch)))
        if existing is not None:
            return existing, False
    if not workflow.approval_valid(ch):
        raise PublishError("Only an approved change can be published, and the approval must match its current version. "
                           "Review and approve it again.")
    page = db.get(WpPage, ch.wp_page_id) if ch.wp_page_id else None
    conn0 = db.get(WpConnection, page.connection_id) if page is not None else None
    status = elementor.publish_status(ch, page, (conn0.capabilities if conn0 else None) or {})
    if status["publish_status"] != "auto":  # unsupported or manual review: nothing is queued, the exact reason is returned
        raise PublishError(status["publish_note"], status["publish_status"])
    builder = wp_audit_mod.page_builder(page.audit) if page is not None else None
    if builder and not elementor.is_elementor(page) and (ch.details or {}).get("wp_field") == "content":
        raise PublishError(wp_audit_mod.BUILDER_BLOCKER.format(builder=builder), "unsupported")
    key = idempotency_key(ch)
    busy = active_operation(db, ch.wp_page_id)
    if busy is not None:
        raise PublishError(f"Operation {busy.op_uid} is already running on this page; wait for it to finish.", "busy")
    page = db.get(WpPage, ch.wp_page_id)
    conn = db.get(WpConnection, page.connection_id) if page else None
    if page is None or conn is None:
        raise PublishError("The WordPress page or connection no longer exists.")
    op = WpOperation(op_uid=str(uuid.uuid4()), idempotency_key=key, kind="publish", site_id=ch.site_id, connection_id=conn.id,
                     wp_page_id=page.id, change_id=ch.id, approved_version=ch.approved_version, status="queued", created_by=user_id,
                     fields={}, verification={"steps": []})
    db.add(op)
    db.flush()
    workflow.log(db, ch.site_id, "wp_operation", op.id, "queued", user_id, None, "queued", f"Publish change #{ch.id} v{ch.approved_version} ({op.op_uid})")
    return op, True


def create_rollback(db: Session, target: WpOperation, user_id: int | None, force: bool = False) -> tuple[WpOperation, bool]:
    if target.kind != "publish" or target.status != "verified":
        raise PublishError("Only a verified publish operation can be rolled back.")
    key = f"rollback:{target.id}"
    existing = db.scalar(select(WpOperation).where(WpOperation.idempotency_key == key))
    if existing is not None and existing.status not in ("conflict",):
        return existing, False
    busy = active_operation(db, target.wp_page_id)
    if busy is not None:
        raise PublishError(f"Operation {busy.op_uid} is already running on this page; wait for it to finish.", "busy")
    if existing is not None:  # a rollback stopped by a conflict, retried with or without confirmation
        existing.status, existing.error, existing.error_kind = "queued", None, None
        existing.verification = {"steps": [], "force": force}
        return existing, False
    if target.backup_snapshot_id is None:
        raise PublishError("This operation has no backup snapshot to restore.")
    op = WpOperation(op_uid=str(uuid.uuid4()), idempotency_key=key, kind="rollback", site_id=target.site_id, connection_id=target.connection_id,
                     wp_page_id=target.wp_page_id, change_id=target.change_id, target_operation_id=target.id, status="queued",
                     created_by=user_id, fields={}, verification={"steps": [], "force": force})
    db.add(op)
    db.flush()
    workflow.log(db, target.site_id, "wp_operation", op.id, "queued", user_id, None, "queued", f"Rollback of {target.op_uid}")
    return op, True


# ----------------------------------------------------------------------------- field plans
async def _read_media_alt(client: WpClient, media_id: int) -> str | None:
    data, _ = await client.get_json(f"/wp/v2/media/{int(media_id)}", {"context": "edit"})
    return (data or {}).get("alt_text") if isinstance(data, dict) else None


async def current_value(client: WpClient, caps: dict, page: WpPage, field: str, details: dict, item: dict, seo: dict) -> Any:
    if field.startswith("seo."):
        return seo_plugins.current(seo, field.split(".", 1)[1])
    if field == "post.title":
        return (item.get("title") or {}).get("raw")
    if field == "media":
        return await _read_media_alt(client, details["media_id"])
    return (item.get("content") or {}).get("raw")


def content_patch(ch: OptChange, raw: str) -> tuple[str, str]:
    d, el = ch.details or {}, ch.element
    if el in ("heading", "h1"):
        return wp_content.patch_heading(raw, int(d.get("level") or 1), ch.original_value or "", ch.proposed_value)
    if el == "paragraph":
        return wp_content.patch_paragraph(raw, ch.original_value or "", ch.proposed_value)
    if el == "alt_text":
        return wp_content.patch_image_alt(raw, d.get("image_src") or "", ch.proposed_value)
    if el == "internal_link":
        auto = ch.original_value and d.get("anchor") and ch.proposed_value == (
            ch.original_value.replace(d["anchor"], f'<a href="{d.get("target_url")}">{d["anchor"]}</a>', 1))
        if auto:
            return wp_content.patch_internal_link(raw, d.get("paragraph") or ch.original_value, d["anchor"], d.get("target_url") or "")
        return wp_content.patch_paragraph(raw, d.get("paragraph") or ch.original_value or "", ch.proposed_value)
    raise PublishError(f"Changing '{el}' in the content is not supported.")


def validate_value(ch: OptChange) -> str:
    field = (ch.details or {}).get("wp_field")
    if field in ("seo.title", "post.title"):
        return wp_content.clean_plain(ch.proposed_value, "title", 300)
    if field == "seo.description":
        return wp_content.clean_plain(ch.proposed_value, "meta description", 400)
    if field == "seo.canonical":
        v = ch.proposed_value.strip()
        if not v.startswith("https://"):
            raise wp_content.ContentError("The canonical URL must start with https://.")
        return v
    if field == "media":
        return wp_content.clean_plain(ch.proposed_value, "alt text", 300)
    return ch.proposed_value


def _same(a: Any, b: Any) -> bool:
    return wp_content.norm(str(a or "")) == wp_content.norm(str(b or ""))


async def _write(client: WpClient, caps: dict, page: WpPage, field: str, value: Any, details: dict) -> None:
    if field.startswith("seo."):
        f = field.split(".", 1)[1]
        await seo_plugins.write(client, caps, page.wp_type, page.wp_id, {f: value})
    elif field == "post.title":
        await client.update_item(page.wp_type, page.wp_id, {"title": value})
    elif field == "media":
        await client.post_json(f"/wp/v2/media/{int(details['media_id'])}", {"alt_text": value})
    elif field == "content":
        await client.update_item(page.wp_type, page.wp_id, {"content": value})
    else:
        raise PublishError(f"Unknown WordPress field '{field}'.")


# ----------------------------------------------------------------------------- snapshots
async def take_snapshot(db: Session, site: Site, page: WpPage, op: WpOperation, kind: str, item: dict, seo: dict,
                        audit_fn: AuditFn, target_query: str | None = None, media_alt: Any = None) -> WpSnapshot:
    raw = (item.get("content") or {}).get("raw") or ""
    import hashlib

    wp = {"title": (item.get("title") or {}).get("raw"), "content": raw, "content_hash": hashlib.sha256(raw.encode()).hexdigest(),
          "excerpt": (item.get("excerpt") or {}).get("raw"), "slug": item.get("slug"), "status": item.get("status"),
          "modified_gmt": item.get("modified_gmt"), "link": item.get("link"),
          "seo": {k: v for k, v in seo.items() if k not in ("not_writable",)}, "featured_media": item.get("featured_media"),
          "featured_alt": media_alt}
    audit: dict[str, Any]
    if item.get("status") == "publish" and item.get("link"):
        try:
            audit = await audit_fn(item["link"])
        except Exception as exc:  # noqa: BLE001 - an audit failure is recorded, it never blocks or fakes a result
            audit = {"ok": False, "error": f"The public page could not be audited ({type(exc).__name__}).", "score": None, "issues": []}
    else:
        audit = {"ok": False, "error": f"The page is not public (status: {item.get('status')}); no public audit.", "score": None, "issues": []}
    keywords: dict[str, Any] = {"target_query": target_query}
    if item.get("link"):
        d = utcnow().date()
        from datetime import timedelta

        keywords["search_console_28d"] = results._window_figures(db, site.id, d - timedelta(days=28), d - timedelta(days=1), item["link"])  # noqa: SLF001
        if target_query:
            keywords["target_query_28d"] = results._window_figures(db, site.id, d - timedelta(days=28), d - timedelta(days=1), item["link"], target_query)  # noqa: SLF001
        keywords["top_queries_28d"] = optimizer.page_queries(db, site.id, item["link"], 10)
    snap = WpSnapshot(site_id=site.id, wp_page_id=page.id, operation_id=op.id, kind=kind, url=item.get("link") or page.link,
                      wp=wp, public=audit.get("public") or {}, audit={k: v for k, v in audit.items() if k != "public"}, keywords=keywords)
    db.add(snap)
    db.flush()
    if audit.get("ok"):
        page.audit = audit
    return snap


def save_comparison(db: Session, op: WpOperation, before: WpSnapshot, after: WpSnapshot) -> SeoComparison:
    data = compare.build(before, after, op)
    row = db.scalar(select(SeoComparison).where(SeoComparison.operation_id == op.id))
    if row is None:
        row = SeoComparison(site_id=op.site_id, wp_page_id=op.wp_page_id, operation_id=op.id, before_snapshot_id=before.id, after_snapshot_id=after.id)
        db.add(row)
    row.after_snapshot_id = after.id
    for k, v in data.items():
        setattr(row, k, v)
    return row


def _public_check(field: str, value: Any, public: dict, details: dict) -> str | None:
    """Whether the public page shows the published value (it may lag behind because of page caches)."""
    if not public:
        return None
    if field == "elementor":  # an Elementor widget's text: checked like the same element in the content
        field = "content"
    if field == "seo.title":
        return "visible" if _same(public.get("title"), value) else "not_visible"
    if field == "seo.description":
        return "visible" if _same(public.get("meta_description"), value) else "not_visible"
    if field == "post.title":
        return "visible" if _same(public.get("h1"), value) else "not_visible"
    if field == "media" or (field == "content" and details.get("image_src")):
        alts = [i.get("alt") for i in public.get("images") or [] if i.get("src") == details.get("image_src")]
        return None if not alts else "visible" if any(_same(a, value) for a in alts) else "not_visible"
    if field == "content" and details.get("target_url"):
        target = norm_url(details["target_url"])
        return "visible" if any(norm_url(x.get("url") or "") == target for x in public.get("internal_links") or []) else "not_visible"
    if field == "content" and details.get("level"):
        text = wp_content.text_of(str(value or ""))
        return "visible" if any(_same(h.get("text"), text) for h in public.get("headings") or []) else "not_visible"
    if field == "content":
        text = wp_content.norm(wp_content.text_of(str(value or "")))
        excerpt = public.get("text_excerpt") or ""
        if not text:
            return None
        if text in wp_content.norm(excerpt):
            return "visible"
        return "not_visible" if len(excerpt) < 4000 else None  # the stored excerpt is truncated; cannot tell
    return None


# ----------------------------------------------------------------------------- run
def _classify(exc: Exception) -> tuple[str, str]:
    if isinstance(exc, WPError):
        return exc.kind, str(exc)
    if isinstance(exc, wp_content.ContentError):
        return ("conflict" if exc.kind in ("not_found", "ambiguous") else "validation"), str(exc)
    if isinstance(exc, PublishError):
        return exc.kind, str(exc)
    return "api", f"{type(exc).__name__}: {exc}"


async def run(op_id: int, *, audit_fn: AuditFn | None = None, client_factory=None) -> dict:
    """Execute a queued operation (publish or rollback). Uses its own database session; safe to call from a background job."""
    from ..db import session_scope

    audit_fn = audit_fn or audit_url
    with session_scope() as db:
        op = db.get(WpOperation, op_id)
        if op is None:
            return {"error": "operation not found"}
        if op.kind not in ("publish", "rollback"):  # e.g. a Content Studio draft creation: never re-run as a publish or a rollback
            return {"error": f"operation kind '{op.kind}' is not run by the publisher", "status": op.status}
        page_id = op.wp_page_id
    async with _lock(page_id):
        with session_scope() as db:
            op = db.get(WpOperation, op_id)
            if op.status not in ("queued",) + RETRYABLE:
                return {"status": op.status}
            op.status, op.started_at, op.attempts = "running", utcnow(), (op.attempts or 0) + 1
            op.error = op.error_kind = None
            db.commit()
            client = None
            try:
                conn = db.get(WpConnection, op.connection_id)
                _step(op, "connection", "running")
                client = (client_factory or wp_sync.client_for)(conn)
                _step(op, "connection", "ok", f"{conn.base_url} as {conn.username}")
                if op.kind == "publish":
                    await _publish(db, op, conn, client, audit_fn)
                else:
                    await _rollback(db, op, conn, client, audit_fn)
            except Exception as exc:  # noqa: BLE001 - every failure is recorded on the operation with its kind
                kind, msg = _classify(exc)
                if client is not None:
                    msg = redact(msg, *client.secrets)
                op.error_kind, op.error = kind, msg[:2000]
                op.status = "conflict" if kind == "conflict" else "failed"
                running = next((s["name"] for s in reversed((op.verification or {}).get("steps") or []) if s["status"] == "running"), "operation")
                _step(op, running, "failed", msg)
                if op.kind == "publish" and kind == "conflict" and op.change_id:
                    ch = db.get(OptChange, op.change_id)
                    if ch is not None and ch.status == "approved":
                        workflow.transition(db, ch, "under_review", None, system=True,
                                            note=f"Publishing stopped by a conflict ({op.op_uid}): {msg[:300]} Review and approve again.")
            op.finished_at = utcnow()
            workflow.log(db, op.site_id, "wp_operation", op.id, op.kind, op.created_by, "running", op.status, (op.error or "")[:500])
            return {"status": op.status, "op_uid": op.op_uid, "error": op.error}


async def _publish(db: Session, op: WpOperation, conn: WpConnection, client: WpClient, audit_fn: AuditFn) -> None:
    caps = conn.capabilities or {}
    ch = db.get(OptChange, op.change_id) if op.change_id else None
    page = db.get(WpPage, op.wp_page_id)
    site = db.get(Site, op.site_id)
    _step(op, "validate", "running")
    if ch is None or not workflow.approval_valid(ch) or ch.approved_version != op.approved_version:
        raise PublishError("The approval no longer matches this change (it was edited, revised or withdrawn). Nothing was sent.", "validation")
    d = ch.details or {}
    field = d.get("wp_field")
    if elementor.is_elementor(page) and (field in ("content", "media") or ch.element == "alt_text"):
        _step(op, "validate", "ok", f"Change #{ch.id} v{ch.version}, Elementor page")
        await _publish_elementor(db, op, conn, client, audit_fn, ch, page, site)
        return
    value = validate_value(ch)
    _step(op, "validate", "ok", f"Change #{ch.id} v{ch.version}, field {field}")

    _step(op, "latest", "running")
    item, seo = await seo_plugins.read_one(client, caps, page.wp_type, page.wp_id)
    if not isinstance((item.get("content") or {}).get("raw"), str):
        raise WPError("WordPress did not return the page in edit mode; the user may not edit it.", "permission")
    live = await current_value(client, caps, page, field, d, item, seo)
    media_alt = live if field == "media" else None
    op.before_modified = item.get("modified_gmt")
    _step(op, "latest", "ok", f"Last modified {item.get('modified_gmt')} (status {item.get('status')})")

    # already saved (a retry after a timeout, or a duplicate): verify instead of writing again
    already = False
    if op.attempts > 1:
        if field == "content":
            try:
                old_f, new_f = (op.fields or {}).get("content", {}).get("from"), (op.fields or {}).get("content", {}).get("to")
                already = bool(new_f) and live.count(new_f) >= 1 and old_f not in live
            except AttributeError:
                already = False
        else:
            already = _same(live, value)

    _step(op, "conflict", "running")
    base = d.get("wp_base") or {}
    own = {o.after_modified for o in db.scalars(select(WpOperation).where(WpOperation.wp_page_id == page.id, WpOperation.status == "verified"))}
    if not already and base.get("modified_gmt") and item.get("modified_gmt") not in ({base["modified_gmt"]} | own):
        raise PublishError(f"The page was edited in WordPress after this recommendation was made (last modified {item.get('modified_gmt')}, "
                           f"recommendation based on {base['modified_gmt']}). Re-sync the page and review the recommendation.", "conflict")
    patch: tuple[str, str] | None = None
    if field == "content" and not already:
        patch = content_patch(ch, live)  # raises not_found/ambiguous -> conflict
    elif not already and field != "content" and base.get("raw_checked", True):
        expected = base.get("raw", base.get("value"))
        if live is not None and expected is not None and not _same(live, expected):
            raise PublishError(f"The current value in WordPress (“{str(live)[:120]}”) is not the value the recommendation was made from "
                               f"(“{str(expected)[:120]}”). Someone changed it; review the recommendation.", "conflict")
    _step(op, "conflict", "ok", "Value already saved by an earlier attempt" if already else "No conflicting edits")

    _step(op, "backup", "running")
    if op.backup_snapshot_id is None:
        snap = await take_snapshot(db, site, page, op, "baseline", item, seo, audit_fn, ch.target_query, media_alt)
        op.backup_snapshot_id = snap.id
    db.commit()
    _step(op, "backup", "ok", f"Snapshot #{op.backup_snapshot_id}")

    _step(op, "apply", "running")
    if field == "content":
        if patch is not None:
            op.fields = {"content": {"from": patch[0], "to": patch[1], "element": ch.element}}
            new_content = wp_content.apply(live, patch[0], patch[1])
    else:
        op.fields = {field: {"from": live, "to": value, "element": ch.element}}
    db.commit()
    timed_out = False
    if not already:
        try:
            await _write(client, caps, page, field, new_content if field == "content" else value, d)
        except WPError as exc:
            if exc.kind != "timeout":
                raise
            timed_out = True  # the write may have been saved: verification decides
    _step(op, "apply", "ok", "Skipped: already saved" if already else "Sent; timed out, checking what was saved" if timed_out else "Sent to WordPress")

    _step(op, "verify", "running")
    item2, seo2 = await seo_plugins.read_one(client, caps, page.wp_type, page.wp_id)
    live2 = await current_value(client, caps, page, field, d, item2, seo2)
    if field == "content":
        new_f, old_f = op.fields["content"]["to"], op.fields["content"]["from"]
        ok = live2.count(new_f) >= 1 and (old_f not in live2 or old_f in new_f)
        found = "approved fragment found" if ok else "approved fragment not found in the saved content"
    else:
        ok = _same(live2, value)
        found = str(live2)
    status_kept = item2.get("status") == item.get("status")
    op.after_modified = item2.get("modified_gmt")
    op.verification = {**(op.verification or {}), "expected": value if field != "content" else op.fields["content"]["to"][:2000],
                       "found": found[:2000], "status_before": item.get("status"), "status_after": item2.get("status"), "verified_at": utcnow().isoformat()}
    if not ok or not status_kept:
        op.status, op.error_kind = "verification_failed", "verification"
        op.error = ("WordPress did not save the approved value: it still returns “" + found[:200] + "”." if not ok else
                    f"The publication status changed from {item.get('status')} to {item2.get('status')}.")
        _step(op, "verify", "failed", op.error)
        return
    _step(op, "verify", "ok", "Read back from WordPress and matched")
    op.status = "verified"

    _step(op, "record", "running")
    workflow.transition(db, ch, "applied", op.created_by, applied_via="wordpress", system=True, note=f"Published to WordPress ({op.op_uid}) and verified")
    ch.baseline = results.baseline(db, ch, ch.applied_at.date())
    fields = wp_sync.page_fields(item2, conn.base_url)
    wp_sync.upsert(db, conn, fields, seo2, item=None)
    db.commit()
    _step(op, "record", "ok", "Change marked published; stored page refreshed")

    _step(op, "measure", "running")
    after = await take_snapshot(db, site, page, op, "after", item2, seo2, audit_fn, ch.target_query,
                                await _read_media_alt(client, d["media_id"]) if field == "media" else None)
    op.after_snapshot_id = after.id
    pc = _public_check(field, value, after.public, d)
    if pc:
        op.fields = {k: {**v, "public_check": pc} for k, v in (op.fields or {}).items()}
    before = db.get(WpSnapshot, op.backup_snapshot_id)
    comp = save_comparison(db, op, before, after)
    _step(op, "measure", "ok", f"Audit {comp.before_score} → {comp.after_score}" if comp.score_delta is not None else comp.note[:300])


async def recompare(db: Session, op: WpOperation, audit_fn: AuditFn | None = None, client_factory=None) -> SeoComparison:
    """A new after snapshot (inserted, earlier ones kept) and an updated comparison, e.g. once a page cache has expired."""
    if op.kind != "publish" or op.status != "verified" or op.backup_snapshot_id is None:
        raise PublishError("Only a verified publish operation can be compared.")
    conn, page, site = db.get(WpConnection, op.connection_id), db.get(WpPage, op.wp_page_id), db.get(Site, op.site_id)
    client = (client_factory or wp_sync.client_for)(conn)
    item, seo = await seo_plugins.read_one(client, conn.capabilities or {}, page.wp_type, page.wp_id)
    ch = db.get(OptChange, op.change_id) if op.change_id else None
    after = await take_snapshot(db, site, page, op, "after", item, seo, audit_fn or audit_url, ch.target_query if ch else None)
    op.after_snapshot_id = after.id
    field, entry = next(iter((op.fields or {}).items()), (None, None))
    if field and entry:
        pc = _public_check(field, entry.get("to"), after.public, (ch.details if ch else {}) or {})
        if pc:
            op.fields = {k: {**v, "public_check": pc} for k, v in op.fields.items()}
    return save_comparison(db, op, db.get(WpSnapshot, op.backup_snapshot_id), after)


async def _rollback(db: Session, op: WpOperation, conn: WpConnection, client: WpClient, audit_fn: AuditFn) -> None:
    caps = conn.capabilities or {}
    target = db.get(WpOperation, op.target_operation_id)
    page, site = db.get(WpPage, op.wp_page_id), db.get(Site, op.site_id)
    ch = db.get(OptChange, op.change_id) if op.change_id else None
    d = (ch.details if ch else {}) or {}
    force = bool((op.verification or {}).get("force"))
    _step(op, "validate", "running")
    if target is None or target.status != "verified" or not target.fields:
        raise PublishError("The operation to roll back is not a verified publish with recorded fields.")
    backup = db.get(WpSnapshot, target.backup_snapshot_id)
    if backup is None:
        raise PublishError("The backup snapshot is missing; nothing was changed.")
    field, entry = next(iter(target.fields.items()))
    if entry.get("media_id"):
        d = {**d, "media_id": entry["media_id"]}
    _step(op, "validate", "ok", f"Restoring {field} from snapshot #{backup.id}")
    if field == "elementor":
        await _rollback_elementor(db, op, conn, client, audit_fn, target, backup, entry, ch, page, site, force)
        return

    _step(op, "latest", "running")
    item, seo = await seo_plugins.read_one(client, caps, page.wp_type, page.wp_id)
    live = await current_value(client, caps, page, field, d, item, seo)
    op.before_modified = item.get("modified_gmt")
    _step(op, "latest", "ok", f"Last modified {item.get('modified_gmt')}")

    _step(op, "conflict", "running")
    if field == "content":
        if live.count(entry["to"]) != 1:
            raise PublishError("The published part of the content was changed or removed after publishing; it cannot be reversed exactly. "
                               "Restore it in WordPress (Revisions) or edit it by hand.", "conflict")
        restore_value: Any = wp_content.apply(live, entry["to"], entry["from"])
    else:
        if not _same(live, entry.get("to")) and not force:
            raise PublishError(f"The value was changed again after publishing (now “{str(live)[:120]}”). Rolling back would overwrite that "
                               "edit; confirm the rollback to proceed.", "conflict")
        restore_value = entry.get("from") or ""
    _step(op, "conflict", "ok", "Live value is the published value" if not force else "Confirmed by the user")

    _step(op, "backup", "running")
    snap = await take_snapshot(db, site, page, op, "rollback_before", item, seo, audit_fn, ch.target_query if ch else None,
                               live if field == "media" else None)
    op.backup_snapshot_id = snap.id
    op.fields = {field: {"from": entry["to"] if field == "content" else live, "to": entry["from"] if field == "content" else restore_value,
                         "element": entry.get("element")}}
    db.commit()
    _step(op, "backup", "ok", f"Snapshot #{snap.id}")

    _step(op, "apply", "running")
    timed_out = False
    try:
        await _write(client, caps, page, field, restore_value, d)
    except WPError as exc:
        if exc.kind != "timeout":
            raise
        timed_out = True
    _step(op, "apply", "ok", "Timed out; checking what was saved" if timed_out else "Sent to WordPress")

    _step(op, "verify", "running")
    item2, seo2 = await seo_plugins.read_one(client, caps, page.wp_type, page.wp_id)
    live2 = await current_value(client, caps, page, field, d, item2, seo2)
    ok = (live2.count(entry["from"]) >= 1 and entry["to"] not in live2) if field == "content" else _same(live2, restore_value)
    op.after_modified = item2.get("modified_gmt")
    op.verification = {**(op.verification or {}), "verified_at": utcnow().isoformat(), "expected": str(restore_value)[:2000] if field != "content" else entry["from"][:2000]}
    if not ok:
        op.status, op.error_kind, op.error = "verification_failed", "verification", "WordPress did not save the restored value."
        _step(op, "verify", "failed", op.error)
        return
    op.status = "verified"
    _step(op, "verify", "ok", "Restored value read back from WordPress")
    if ch is not None and ch.status in ("applied", "monitoring", "successful", "not_improved"):
        workflow.transition(db, ch, "reverted", op.created_by, system=True, note=f"Rolled back in WordPress ({op.op_uid}) and verified")
    wp_sync.upsert(db, conn, wp_sync.page_fields(item2, conn.base_url), seo2, item=None)
    after = await take_snapshot(db, site, page, op, "rollback_after", item2, seo2, audit_fn, ch.target_query if ch else None)
    op.after_snapshot_id = after.id
    _step(op, "record", "ok", "Change marked reverted; stored page refreshed")


# ----------------------------------------------------------------------------- Elementor pages
def _el_conflict(exc: WPError) -> Exception:
    """The companion plugin answers 409/423 when the page changed, is locked, or the widget cannot be changed safely."""
    if exc.status in (409, 423):
        return PublishError(str(exc), "conflict")
    return exc


def _el_backup(doc: dict) -> dict:
    return {"raw": doc.get("raw"), "hash": doc.get("hash"), "page_settings": doc.get("page_settings"), "edit_mode": doc.get("edit_mode"),
            "elementor_version": doc.get("elementor_version"), "modified_gmt": doc.get("modified_gmt")}


def _locked(doc: dict) -> None:
    if doc.get("locked_by_other"):
        raise PublishError(f"{doc['locked_by_other']} is editing this page in WordPress/Elementor right now. Nothing was sent; try again "
                           "when they have finished.", "conflict")


def _seo_with_elementor(seo: dict, item: dict, page: WpPage, doc: dict | None) -> dict:
    out = {**seo, "template": item.get("template") if item.get("template") is not None else (page.seo or {}).get("template", "")}
    if doc is not None:
        out["elementor"] = elementor.snapshot_of(doc, item.get("modified_gmt"))
    return out


async def _publish_elementor(db: Session, op: WpOperation, conn: WpConnection, client: WpClient, audit_fn: AuditFn,
                             ch: OptChange, page: WpPage, site: Site) -> None:
    """One widget setting through the companion plugin (Elementor's Document::save), or a real image's Media Library alt text."""
    caps = conn.capabilities or {}
    d = ch.details or {}
    _step(op, "latest", "running")
    item, seo = await seo_plugins.read_one(client, caps, page.wp_type, page.wp_id)
    if not isinstance((item.get("content") or {}).get("raw"), str):
        raise WPError("WordPress did not return the page in edit mode; the user may not edit it.", "permission")
    doc = await elementor.read(client, page.wp_type, page.wp_id, raw=True)
    _locked(doc)
    op.before_modified = item.get("modified_gmt")
    _step(op, "latest", "ok", f"Last modified {item.get('modified_gmt')} (status {item.get('status')}); Elementor {doc.get('elementor_version')}, "
                              f"data {str(doc.get('hash'))[:12]}")

    prev = next(iter((op.fields or {}).values()), None)
    already = False
    if op.attempts > 1 and prev:  # a retry: if the value is already saved (e.g. after a timeout), verify instead of writing again
        if prev.get("element_id"):
            already = elementor.value_at(doc["raw"], prev["element_id"], prev["path"]) == prev["to"]
        elif prev.get("media_id"):
            already = _same(await _read_media_alt(client, prev["media_id"]), prev["to"])

    _step(op, "conflict", "running")
    base = d.get("wp_base") or {}
    own = {o.after_modified for o in db.scalars(select(WpOperation).where(WpOperation.wp_page_id == page.id, WpOperation.status == "verified"))}
    if not already and base.get("modified_gmt") and item.get("modified_gmt") not in ({base["modified_gmt"]} | own):
        raise PublishError(f"The page was edited in WordPress after this recommendation was made (last modified {item.get('modified_gmt')}, "
                           f"recommendation based on {base['modified_gmt']}). Re-sync the page and review the recommendation.", "conflict")
    if already:
        target = {"kind": "elementor" if prev.get("element_id") else "media", **prev, "value": prev["to"], "expected": prev["from"]}
    else:
        v = elementor.classify(ch, elementor.snapshot_of(doc, item.get("modified_gmt")), caps)
        if v.status != "auto":
            kind = "conflict" if v.category in ("not_found", "ambiguous") else v.status
            raise PublishError(f"Not published: {v.reason}", kind)
        target = v.target or {}
    live_alt = None
    if target["kind"] == "media":
        live_alt = await _read_media_alt(client, target["media_id"])
        if not already and not _same(live_alt, ch.original_value):
            raise PublishError(f"The image's alt text in the Media Library (“{str(live_alt)[:120]}”) is not the value the recommendation was made "
                               f"from (“{(ch.original_value or '')[:120]}”). Someone changed it; review the recommendation.", "conflict")
    _step(op, "conflict", "ok", "Value already saved by an earlier attempt" if already else
          f"No conflicting edits; target {target.get('element_id') or 'media #' + str(target.get('media_id'))} {target.get('path') or 'alt_text'}")

    _step(op, "backup", "running")
    if op.backup_snapshot_id is None:
        snap = await take_snapshot(db, site, page, op, "baseline", item, seo, audit_fn, ch.target_query, live_alt)
        snap.wp = {**snap.wp, "elementor": _el_backup(doc)}  # the complete Elementor data, restorable through the companion plugin
        op.backup_snapshot_id = snap.id
    db.commit()
    _step(op, "backup", "ok", f"Snapshot #{op.backup_snapshot_id} (WordPress data and the complete Elementor data)")

    _step(op, "apply", "running")
    value = target["value"]
    if target["kind"] == "elementor":
        op.fields = {"elementor": {"element_id": target["element_id"], "path": target["path"], "widget": target.get("widget"),
                                   "from": target["expected"], "to": value, "element": ch.element, "before_hash": doc.get("hash")}}
    else:
        op.fields = {"media": {"media_id": target["media_id"], "from": live_alt if not already else prev.get("from"), "to": value,
                               "element": ch.element}}
    db.commit()
    timed_out = False
    if not already:
        try:
            if target["kind"] == "elementor":
                await elementor.patch(client, page.wp_type, page.wp_id, base_hash=doc["hash"], element_id=target["element_id"],
                                      path=target["path"], expected=target["expected"], value=value)
            else:
                await _write(client, caps, page, "media", value, {"media_id": target["media_id"]})
        except WPError as exc:
            if exc.kind != "timeout":
                raise _el_conflict(exc) from exc
            timed_out = True
    _step(op, "apply", "ok", "Skipped: already saved" if already else "Sent; timed out, checking what was saved" if timed_out else
          "Sent to the companion plugin (Elementor Document::save)" if target["kind"] == "elementor" else "Sent to WordPress (media)")

    _step(op, "verify", "running")
    item2, seo2 = await seo_plugins.read_one(client, caps, page.wp_type, page.wp_id)
    doc2 = await elementor.read(client, page.wp_type, page.wp_id, raw=True)
    backup = db.get(WpSnapshot, op.backup_snapshot_id)
    before_raw = ((backup.wp or {}).get("elementor") or {}).get("raw") if backup else None
    if target["kind"] == "elementor":
        found = elementor.value_at(doc2["raw"], target["element_id"], target["path"])
        ok = found == value
        rest = bool(before_raw) and elementor.only_target_changed(before_raw, doc2["raw"], target["element_id"], target["path"])
    else:
        found = await _read_media_alt(client, target["media_id"])
        ok = _same(found, value)
        rest = bool(before_raw) and elementor.only_target_changed(before_raw, doc2["raw"], "", "")  # alt text never touches Elementor data
    status_kept = item2.get("status") == item.get("status")
    op.after_modified = item2.get("modified_gmt")
    op.fields = {k: {**v, "after_hash": doc2.get("hash")} for k, v in op.fields.items()}
    op.verification = {**(op.verification or {}), "expected": str(value)[:2000], "found": str(found)[:2000],
                       "elementor_rest_unchanged": rest, "status_before": item.get("status"), "status_after": item2.get("status"),
                       "verified_at": utcnow().isoformat()}
    if not ok or not rest or not status_kept:
        op.status, op.error_kind = "verification_failed", "verification"
        op.error = (f"The saved value is “{str(found)[:200]}”, not the approved value." if not ok else
                    "The approved text was saved, but other parts of the page's Elementor data differ from the backup (someone else may "
                    "have edited the page at the same time). Check the page; you can roll back to the backup." if not rest else
                    f"The publication status changed from {item.get('status')} to {item2.get('status')}.")
        _step(op, "verify", "failed", op.error)
        return
    _step(op, "verify", "ok", "Read back: the approved value is saved and the rest of the Elementor data is byte-for-byte unchanged")
    op.status = "verified"

    _step(op, "record", "running")
    workflow.transition(db, ch, "applied", op.created_by, applied_via="wordpress", system=True, note=f"Published to WordPress ({op.op_uid}) and verified")
    ch.baseline = results.baseline(db, ch, ch.applied_at.date())
    wp_sync.upsert(db, conn, wp_sync.page_fields(item2, conn.base_url), _seo_with_elementor(seo2, item2, page, doc2), item=None)
    db.commit()
    _step(op, "record", "ok", "Change marked published; stored page refreshed")

    _step(op, "measure", "running")
    after = await take_snapshot(db, site, page, op, "after", item2, seo2, audit_fn, ch.target_query, found if target["kind"] == "media" else None)
    after.wp = {**after.wp, "elementor": {k: v for k, v in _el_backup(doc2).items() if k != "raw"}}
    op.after_snapshot_id = after.id
    field = "elementor" if target["kind"] == "elementor" else "media"
    pc = _public_check(field, value, after.public, {**d, "media_id": target.get("media_id")})
    if pc:
        op.fields = {k: {**v, "public_check": pc} for k, v in (op.fields or {}).items()}
    comp = save_comparison(db, op, db.get(WpSnapshot, op.backup_snapshot_id), after)
    _step(op, "measure", "ok", f"Audit {comp.before_score} → {comp.after_score}" if comp.score_delta is not None else comp.note[:300])


async def _rollback_elementor(db: Session, op: WpOperation, conn: WpConnection, client: WpClient, audit_fn: AuditFn, target: WpOperation,
                              backup: WpSnapshot, entry: dict, ch: OptChange | None, page: WpPage, site: Site, force: bool) -> None:
    """Reverse one widget setting. If it was changed again after publishing, stop unless confirmed; confirmed and the widget is gone,
    the complete Elementor data from the backup is restored (through Document::save, never by writing the meta field)."""
    caps = conn.capabilities or {}
    eid, path = entry["element_id"], entry["path"]
    _step(op, "latest", "running")
    item, seo = await seo_plugins.read_one(client, caps, page.wp_type, page.wp_id)
    doc = await elementor.read(client, page.wp_type, page.wp_id, raw=True)
    _locked(doc)
    live = elementor.value_at(doc["raw"], eid, path)
    op.before_modified = item.get("modified_gmt")
    _step(op, "latest", "ok", f"Last modified {item.get('modified_gmt')}; Elementor data {str(doc.get('hash'))[:12]}")

    _step(op, "conflict", "running")
    full_raw = ((backup.wp or {}).get("elementor") or {}).get("raw")
    if live == entry["to"]:
        mode, note = "widget", "The widget still shows the published text"
    elif force and live is not None:
        mode, note = "widget", "Changed again after publishing; overwrite confirmed by the user"
    elif force and full_raw:
        mode, note = "full", "The widget is gone; restoring the complete Elementor data from the backup, confirmed by the user"
    else:
        what = "was removed from the page" if live is None else f"was changed again after publishing (now “{str(live)[:120]}”)"
        raise PublishError(f"The published widget text {what}. Rolling back would overwrite that edit"
                           + ("; confirm the rollback to restore the complete Elementor page from the backup." if live is None else
                              "; confirm the rollback to proceed."), "conflict")
    _step(op, "conflict", "ok", note)

    _step(op, "backup", "running")
    snap = await take_snapshot(db, site, page, op, "rollback_before", item, seo, audit_fn, ch.target_query if ch else None)
    snap.wp = {**snap.wp, "elementor": _el_backup(doc)}
    op.backup_snapshot_id = snap.id
    op.fields = {"elementor": {"element_id": eid, "path": path, "widget": entry.get("widget"), "from": live, "to": entry["from"],
                               "element": entry.get("element"), "mode": mode, "before_hash": doc.get("hash")}}
    db.commit()
    _step(op, "backup", "ok", f"Snapshot #{snap.id} (including the complete Elementor data)")

    _step(op, "apply", "running")
    timed_out = False
    try:
        if mode == "widget":
            await elementor.patch(client, page.wp_type, page.wp_id, base_hash=doc["hash"], element_id=eid, path=path, expected=live, value=entry["from"])
        else:
            await elementor.restore(client, page.wp_type, page.wp_id, full_raw, doc["hash"])
    except WPError as exc:
        if exc.kind != "timeout":
            raise _el_conflict(exc) from exc
        timed_out = True
    _step(op, "apply", "ok", "Timed out; checking what was saved" if timed_out else "Sent to the companion plugin (Elementor Document::save)")

    _step(op, "verify", "running")
    item2, seo2 = await seo_plugins.read_one(client, caps, page.wp_type, page.wp_id)
    doc2 = await elementor.read(client, page.wp_type, page.wp_id, raw=True)
    if mode == "widget":
        found = elementor.value_at(doc2["raw"], eid, path)
        ok = found == entry["from"] and elementor.only_target_changed(doc["raw"], doc2["raw"], eid, path)
    else:
        import json

        found = "complete Elementor data"
        try:
            ok = json.loads(doc2["raw"]) == json.loads(full_raw)
        except (TypeError, ValueError):
            ok = False
    op.after_modified = item2.get("modified_gmt")
    op.fields = {k: {**v, "after_hash": doc2.get("hash")} for k, v in op.fields.items()}
    op.verification = {**(op.verification or {}), "verified_at": utcnow().isoformat(), "expected": str(entry["from"])[:2000], "found": str(found)[:2000]}
    if not ok:
        op.status, op.error_kind, op.error = "verification_failed", "verification", "WordPress did not save the restored Elementor data exactly."
        _step(op, "verify", "failed", op.error)
        return
    op.status = "verified"
    _step(op, "verify", "ok", "Restored value read back; the rest of the Elementor data is unchanged" if mode == "widget" else
          "The Elementor data now equals the backup")
    if ch is not None and ch.status in ("applied", "monitoring", "successful", "not_improved"):
        workflow.transition(db, ch, "reverted", op.created_by, system=True, note=f"Rolled back in WordPress ({op.op_uid}) and verified")
    wp_sync.upsert(db, conn, wp_sync.page_fields(item2, conn.base_url), _seo_with_elementor(seo2, item2, page, doc2), item=None)
    after = await take_snapshot(db, site, page, op, "rollback_after", item2, seo2, audit_fn, ch.target_query if ch else None)
    op.after_snapshot_id = after.id
    _step(op, "record", "ok", "Change marked reverted; stored page refreshed")
