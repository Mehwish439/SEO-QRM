"""Unpublished WordPress drafts for new Content Studio content (Stage 4, owner decision: "Option A").

Rules:
- Only an *approved* Content Studio change whose approval still matches its current text can become a draft.
- The quality checks are run again on the approved text; a draft is refused while any check fails.
- WordPress receives one request that creates a NEW page or post with ``status: draft`` (``WpClient.create_item`` refuses any other
  status). Existing pages are never updated or overwritten. The SEO title and meta description are written to the new draft only,
  through the SEO plugin integration, when the site allows it.
- The draft is read back and verified (status draft, title, headings). A second request for the same approval returns the same draft.
- Publishing is never done here: a person publishes the draft in WordPress admin.

Records: a ``WpOperation`` of kind ``create_draft`` (verification steps, never credentials), the new item as a synced ``WpPage``
(status draft) and ``wp_draft`` in the change's details. No new tables or columns.
"""
from __future__ import annotations

import html
import re
import uuid
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import OptChange, Site, User, WpConnection, WpOperation, utcnow
from . import content as wp_content
from . import seo_plugins, sync
from .client import WPError

KIND = "create_draft"
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")


class DraftError(RuntimeError):
    def __init__(self, message: str, status: int = 409, kind: str = "validation") -> None:
        super().__init__(message)
        self.status, self.kind = status, kind


def idempotency_key(ch: OptChange) -> str:
    return f"{KIND}:{ch.id}:v{ch.approved_version}"


def _inline(text: str, base_url: str, own: set[str]) -> str:
    """Escaped text; Markdown links kept only when they point to this website (a crawled page or a relative path)."""
    out, pos = [], 0
    for m in _LINK.finditer(text):
        out.append(html.escape(text[pos:m.start()]))
        anchor, href = m.group(1), m.group(2)
        if (href.startswith("/") and not href.startswith("//")) or href.rstrip("/") in own:
            out.append(f'<a href="{html.escape(href, quote=True)}">{html.escape(anchor)}</a>')
        else:
            out.append(html.escape(anchor))
        pos = m.end()
    out.append(html.escape(text[pos:]))
    return "".join(out)


def to_wordpress(markdown: str, base_url: str, own_pages: list[str]) -> dict:
    """{title, seo_title, meta_description, content (block HTML), headings} from a Content Studio Markdown draft."""
    own = {u.rstrip("/") for u in own_pages}
    title = seo_title = meta = None
    blocks: list[str] = []
    headings: list[str] = []
    para: list[str] = []

    def flush() -> None:
        if para:
            text = " ".join(para).strip()
            if text:
                blocks.append(f"<!-- wp:paragraph -->\n<p>{_inline(text, base_url, own)}</p>\n<!-- /wp:paragraph -->")
            para.clear()

    for raw in (markdown or "").splitlines():
        line = raw.strip()
        if m := re.match(r"(?i)^Title tag:\s*(.+)$", line):
            seo_title = m.group(1).strip()
            continue
        if m := re.match(r"(?i)^Meta description:\s*(.+)$", line):
            meta = m.group(1).strip()
            continue
        if re.match(r"(?i)^Internal links to add:", line):
            flush()
            links = re.findall(r"“([^”]+)” → (\S+?)(?:;|$)", line)
            items = "".join(f"<li>{_inline(f'[{a}]({u})', base_url, own)}</li>" for a, u in links if u.rstrip("/") in own)
            if items:
                blocks.append(f"<!-- wp:list -->\n<ul>{items}</ul>\n<!-- /wp:list -->")
            continue
        if m := re.match(r"^(#{1,6})\s+(.+?)\s*#*$", line):
            flush()
            level, text = len(m.group(1)), re.sub(r"\s*\(insert after:.*\)$", "", m.group(2)).strip()
            if level == 1 and title is None:
                title = text  # the H1 is the WordPress title (themes print it as the page heading)
                continue
            level = max(level, 2)
            headings.append(text)
            attrs = f' {{"level":{level}}}' if level != 2 else ""
            blocks.append(f"<!-- wp:heading{attrs} -->\n<h{level}>{html.escape(text)}</h{level}>\n<!-- /wp:heading -->")
            continue
        if not line:
            flush()
            continue
        para.append(line)
    flush()
    return {"title": title or seo_title, "seo_title": seo_title, "meta_description": meta, "content": "\n\n".join(blocks), "headings": headings}


def _slug(url: str) -> str:
    return (urlsplit(url).path.strip("/").split("/")[-1] if url else "")[:190]


def _step(op: WpOperation, name: str, status: str, detail: str = "") -> None:
    v = dict(op.verification or {"steps": []})
    steps = [s for s in v.get("steps") or [] if s["name"] != name] + [{"name": name, "status": status, "detail": detail[:500], "at": utcnow().isoformat()}]
    op.verification = {**v, "steps": steps}


def check_ready(db: Session, site: Site, ch: OptChange) -> dict:
    """Refuses (DraftError) unless the change can become a WordPress draft; returns the fresh quality report."""
    from ..content import generate as gen
    from ..content import quality, sources
    from ..optimization import workflow

    d = ch.details or {}
    if not d.get("studio") or d.get("content_type") not in gen.SHAPES:
        raise DraftError("Only new Content Studio content (articles, service, landing, product and location pages) can become a WordPress draft.")
    if not workflow.approval_valid(ch):
        raise DraftError("Approve the content first: a WordPress draft is created only from an approved change whose approval matches its "
                         "current text.", 409, "approval")
    ev = sources.gather(db, site, keyword=(d.get("keyword") or {}).get("keyword"), with_growth=False)
    text = ch.proposed_value or ""
    found = gen.checks(text, ev, {"location": d.get("location")})
    report = quality.check(db, site, ctype=d["content_type"], draft=quality.draft_from_markdown(text), content=text, ev=ev, found=found,
                           change_id=ch.id)
    failed = [c["label"] for c in report["checks"] if c["status"] == "fail"]
    if failed:
        raise DraftError("Fix the failed quality checks first (" + "; ".join(failed) + "). Edit the text (approval is cleared), re-check, "
                         "approve again, then create the draft.", 409, "quality")
    return {"quality": report, "pages": [p["url"] for p in ev["pages"]], **found}


async def create_draft(db: Session, site: Site, user: User, ch: OptChange, *, wp_type: str = "page", client_factory=None) -> dict:
    from ..optimization import workflow

    if wp_type not in ("page", "post"):
        raise DraftError("Choose a WordPress page or post.", 422)
    if ch.approved_version is not None:
        existing = db.scalar(select(WpOperation).where(WpOperation.idempotency_key == idempotency_key(ch)))
        if existing is not None and existing.status == "verified":
            return {"created": False, "draft": (ch.details or {}).get("wp_draft"), "operation": op_out(existing),
                    "note": "This approved version already has a WordPress draft; nothing was sent again."}
    prior = (ch.details or {}).get("wp_draft")
    if prior and prior.get("approved_version") != ch.approved_version:
        raise DraftError(f"A WordPress draft (ID {prior.get('wp_id')}) was already created from an earlier version. Edit that draft in "
                         "WordPress admin; a second draft is not created, so nothing is duplicated.")
    ready = check_ready(db, site, ch)
    conn = db.scalar(select(WpConnection).where(WpConnection.site_id == site.id))
    if conn is None or conn.status == "disconnected":
        raise DraftError("Connect this project's WordPress site first (WordPress Automation).", 409, "connection")
    doc = to_wordpress(ch.proposed_value or "", conn.base_url, ready["pages"])
    if not doc["title"] or not doc["content"]:
        raise DraftError("The approved text has no H1 or no body, so there is nothing to put in a draft.", 422)
    caps = conn.capabilities or {}
    client = (client_factory or sync.client_for)(conn)
    body: dict[str, Any] = {"title": doc["title"], "content": doc["content"], "status": "draft"}
    if slug := _slug((ch.details or {}).get("suggested_url") or ch.url):
        body["slug"] = slug
    if doc["meta_description"]:
        body["excerpt"] = doc["meta_description"]
    try:
        item = await client.create_item(wp_type, body)
    except WPError as exc:
        workflow.log(db, site.id, "change", ch.id, "wp_draft_failed", user.id, note=str(exc)[:500])
        db.commit()
        raise DraftError(f"WordPress did not create the draft: {exc}", 502, exc.kind) from exc
    wp_id = int(item["id"])
    steps: list[tuple[str, str, str]] = [("create", "ok", f"New {wp_type} {wp_id} created with status draft")]
    seo_written, seo_note = [], None
    values = {k: v for k, v in (("title", doc["seo_title"]), ("description", doc["meta_description"])) if v}
    writable = set(seo_plugins.writable_fields(caps))
    try:
        if values and set(values) <= writable:
            await seo_plugins.write(client, caps, wp_type, wp_id, {k: wp_content.clean_plain(v, k, 400) for k, v in values.items()})
            seo_written = sorted(values)
            steps.append(("seo", "ok", f"SEO {', '.join(seo_written)} written to the new draft"))
        elif values:
            seo_note = (f"The SEO title and meta description cannot be written on this site ({caps.get('seo_plugin', 'no SEO plugin')}): "
                        "copy them into the draft in WordPress admin.")
            steps.append(("seo", "skipped", seo_note))
        fresh, seo = await seo_plugins.read_one(client, caps, wp_type, wp_id)
    except WPError as exc:
        fresh, seo = item, {}
        steps.append(("verify", "failed", f"Read-back failed: {exc}"))
    status = "verified"
    problems = []
    if fresh.get("status") != "draft":
        problems.append(f"WordPress reports status '{fresh.get('status')}', not draft. Check the item in WordPress admin now.")
    got = sync.page_fields(fresh, conn.base_url)
    if wp_content.norm(got["title"]) != wp_content.norm(doc["title"]):
        problems.append("The saved title differs from the approved H1.")
    missing = [h for h in doc["headings"][:5] if wp_content.norm(h) not in {wp_content.norm(x.get("text")) for x in got["headings"]}]
    if missing:
        problems.append("Headings not found in the saved draft: " + "; ".join(missing))
    if problems or any(s[1] == "failed" for s in steps):
        status = "needs_review"  # not a retryable publish status: a draft is never re-sent automatically
    steps.append(("verify", "ok" if not problems else "failed", "Read back: status draft, title and headings match" if not problems else " ".join(problems)))
    page, _state = sync.upsert(db, conn, got, seo or {}, item=fresh)
    db.flush()
    op = WpOperation(op_uid=str(uuid.uuid4()), idempotency_key=idempotency_key(ch), kind=KIND, site_id=site.id, connection_id=conn.id,
                     wp_page_id=page.id, change_id=ch.id, approved_version=ch.approved_version, status=status, created_by=user.id,
                     fields={"title": {"from": None, "to": doc["title"]}, "status": {"from": None, "to": "draft"},
                             **{f"seo.{k}": {"from": None, "to": values[k]} for k in seo_written}},
                     verification={"steps": []}, after_modified=fresh.get("modified_gmt"), started_at=utcnow(), finished_at=utcnow(), attempts=1,
                     error=" ".join(problems)[:2000] or None, error_kind="verification" if problems else None)
    for s in steps:
        _step(op, *s)
    db.add(op)
    db.flush()
    draft = {"wp_id": wp_id, "wp_type": wp_type, "wp_page_id": page.id, "status": fresh.get("status"), "approved_version": ch.approved_version,
             "edit_url": f"{conn.base_url}/wp-admin/post.php?post={wp_id}&action=edit", "preview_url": fresh.get("link"), "op_uid": op.op_uid,
             "seo_written": seo_written, "seo_note": seo_note, "created_at": utcnow().isoformat(), "verified": status == "verified"}
    ch.details = {**(ch.details or {}), "wp_draft": draft, "quality": ready["quality"]}
    workflow.log(db, site.id, "change", ch.id, "wp_draft_created", user.id, ch.status, ch.status,
                 f"Unpublished WordPress {wp_type} draft {wp_id} ({op.op_uid}); publishing is done in WordPress admin")
    db.commit()
    return {"created": True, "draft": draft, "operation": op_out(op), "placeholders": ready.get("placeholders") or [],
            "note": "An unpublished draft was created in WordPress. Review it, fill any [PLACEHOLDER] markers and publish it yourself in WordPress admin."}


def op_out(op: WpOperation) -> dict:
    return {"op_uid": op.op_uid, "kind": op.kind, "status": op.status, "error": op.error, "steps": (op.verification or {}).get("steps") or [],
            "created_at": op.created_at.isoformat() if op.created_at else None}


__all__ = ["DraftError", "check_ready", "create_draft", "to_wordpress"]
