"""Connection test and synchronisation of WordPress pages and posts.

Synchronisation reads /wp/v2/pages and /wp/v2/posts in edit context (raw content, every status the user may edit), page by page
with the X-WP-TotalPages header, then names of categories and tags, featured images with their alt text, and the SEO metadata
the site exposes (``seo_plugins``). Incremental mode asks WordPress only for items modified after the newest one already stored
(``modified_after``, WordPress 5.7+). Nothing is deleted: an item WordPress no longer returns is marked ``removed_at``.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..ai_providers import crypto
from ..ai_providers.errors import redact
from ..models import WpConnection, WpPage, WpSyncRun, utcnow
from . import content as wp_content
from . import elementor, seo_plugins
from .client import TYPE_ENDPOINT, WpClient, WPError

ALL_STATUSES = "publish,draft,pending,private,future"
ITEM_FIELDS = ("id,type,status,title,slug,link,modified_gmt,content,excerpt,featured_media,categories,tags,author,template,"
               "yoast_head_json,aioseo_meta_data,aioseo_head_json")
EDIT_CAPS = ("edit_posts", "edit_others_posts", "edit_published_posts", "edit_pages", "edit_others_pages", "edit_published_pages",
             "publish_posts", "publish_pages", "upload_files", "unfiltered_html", "manage_options")


def credentials(conn: WpConnection) -> str | None:
    if not conn.encrypted_credentials:
        return None
    try:
        return json.loads(crypto.decrypt(conn.encrypted_credentials) or "{}").get("app_password")
    except Exception:  # noqa: BLE001 - a key change makes old ciphertext unreadable; reported as "enter it again"
        return None


def client_for(conn: WpConnection, **kw: Any) -> WpClient:
    pw = credentials(conn)
    if conn.status == "disconnected" or not pw:
        raise WPError("This WordPress site is disconnected or its Application Password can no longer be decrypted. Reconnect it.", "auth")
    return WpClient(conn.base_url, conn.username, pw, rest_style=(conn.capabilities or {}).get("rest_style", "pretty"), **kw)


async def _root(client: WpClient) -> dict:
    """The REST index. Falls back to ?rest_route= for sites without pretty permalinks."""
    try:
        data, _ = await client.get_json("/", auth=False)
    except WPError as exc:
        if exc.status in (401, 403):  # this request carries no login, so the refusal is not about the credentials
            raise WPError(f"{client.base}/wp-json/ refused the request with HTTP {exc.status} before any login was sent. A firewall, "
                          "security plugin or host rule is blocking the REST API, or the address is wrong. This is not a problem "
                          "with the username or Application Password.", "blocked", exc.status, exc.code) from exc
        if exc.kind not in ("not_found", "api"):
            raise
        client.rest_style = "query"
        data, _ = await client.get_json("/", auth=False)
    if not isinstance(data, dict) or "wp/v2" not in (data.get("namespaces") or []):
        raise WPError("This address does not expose the WordPress REST API (wp/v2). Check the address, and that no security plugin "
                      "blocks /wp-json/.", "not_found")
    return data


async def test_connection(client: WpClient) -> dict:
    """Checks the site, the credentials and the user's permissions; returns the capabilities stored on the connection."""
    root = await _root(client)
    me, _ = await client.get_json("/wp/v2/users/me", {"context": "edit"})
    if not isinstance(me, dict):
        raise WPError("WordPress did not return the user profile.", "api")
    user_caps = me.get("capabilities") or {}
    found = seo_plugins.detect(root.get("namespaces") or [])
    caps: dict[str, Any] = {
        "rest_style": client.rest_style, "site_name": root.get("name"), "site_home": root.get("home") or root.get("url"),
        "namespaces": sorted(n for n in root.get("namespaces") or [] if isinstance(n, str))[:60],
        "user": {"id": me.get("id"), "name": me.get("name"), "roles": me.get("roles") or [],
                 "capabilities": {c: bool(user_caps.get(c)) for c in EDIT_CAPS}},
        "seo_plugins": found, "seo_plugin": seo_plugins.primary_plugin(found), "companion": {"active": False},
    }
    if found["companion"]:
        try:
            st, _ = await client.get_json(f"/{seo_plugins.COMPANION_NS}/status")
            caps["companion"] = {"active": True, "version": (st or {}).get("version"), "plugin": (st or {}).get("seo_plugin"),
                                 "writable": [f for f in (st or {}).get("writable") or [] if f in seo_plugins.SEO_FIELDS],
                                 "features": [f for f in (st or {}).get("features") or [] if isinstance(f, str)][:20],
                                 "elementor": {k: v for k, v in ((st or {}).get("elementor") or {}).items()
                                               if k in ("active", "version", "supported", "min_version", "widgets")}}
        except WPError as exc:
            caps["companion"] = {"active": False, "error": str(exc)}
    c = caps["user"]["capabilities"]
    caps["can_read_drafts"] = bool(c.get("edit_posts") or c.get("edit_pages"))
    caps["can_edit_pages"] = bool(c.get("edit_pages") and c.get("edit_others_pages") and c.get("edit_published_pages"))
    caps["can_edit_posts"] = bool(c.get("edit_posts") and c.get("edit_others_posts") and c.get("edit_published_posts"))
    caps["seo_writable"] = seo_plugins.writable_fields(caps)
    caps["advice"] = []
    if not (caps["can_edit_pages"] or caps["can_edit_posts"]):
        caps["advice"].append("This user cannot edit other people's published pages/posts. For publishing, use a user with the Editor "
                              "role (Administrator is not needed).")
    if "administrator" in caps["user"]["roles"]:
        caps["advice"].append("This user is an Administrator. Least privilege: an Editor account is enough for reading and publishing content.")
    if caps["seo_plugin"] in ("yoast", "rankmath") and not caps["companion"].get("active"):
        caps["advice"].append(f"{caps['seo_plugin'].title()} metadata is read-only through its REST API. Install the QRM SEO Connector "
                              "companion plugin to publish SEO titles, meta descriptions and canonicals.")
    if caps["seo_plugin"] == "none":
        caps["advice"].append("No SEO plugin detected: WordPress core has no meta description field. SEO titles and descriptions "
                              "cannot be written until an SEO plugin (Yoast, Rank Math or All in One SEO) is active.")
    return caps


# ----------------------------------------------------------------------------- item -> row
def page_fields(item: dict, base_url: str) -> dict:
    content = item.get("content") or {}
    raw = content.get("raw") if isinstance(content.get("raw"), str) else None
    body = raw if raw is not None else content.get("rendered") or ""
    a = wp_content.analyse(body, (base_url or "").rstrip("/"))
    title = item.get("title") or {}
    excerpt = item.get("excerpt") or {}
    return {
        "wp_id": int(item["id"]), "wp_type": item.get("type") or "page", "status": item.get("status") or "publish",
        "title": (title.get("raw") if isinstance(title.get("raw"), str) else wp_content.text_of(title.get("rendered") or "")) or "",
        "slug": item.get("slug") or "", "link": item.get("link") or "", "modified_gmt": item.get("modified_gmt"),
        "content_raw": body, "content_hash": hashlib.sha256(body.encode()).hexdigest(),
        "excerpt": (excerpt.get("raw") if isinstance(excerpt.get("raw"), str) else wp_content.text_of(excerpt.get("rendered") or ""))[:5000],
        "headings": a["headings"], "images": a["images"], "internal_links": a["internal_links"], "word_count": a["word_count"],
        "raw_available": raw is not None,
    }


def upsert(db: Session, conn: WpConnection, fields: dict, seo: dict, terms: dict[int, str] | None = None,
           media: dict[int, dict] | None = None, item: dict | None = None) -> tuple[WpPage, str]:
    row = db.scalar(select(WpPage).where(WpPage.connection_id == conn.id, WpPage.wp_type == fields["wp_type"], WpPage.wp_id == fields["wp_id"]))
    state = "unchanged"
    data = {k: v for k, v in fields.items() if k != "raw_available"}
    if item is not None:
        terms = terms or {}
        data["categories"] = [terms.get(i, f"#{i}") for i in item.get("categories") or []]
        data["tags"] = [terms.get(i, f"#{i}") for i in item.get("tags") or []]
        fm = item.get("featured_media") or 0
        data["featured_media"] = ({"id": fm, **(media or {}).get(fm, {})} if fm else {})
    seo = {**seo, "raw_content_available": fields.get("raw_available", True)}
    for keep in ("elementor", "template"):  # read by other steps (publishing, Elementor check); a plain re-read keeps them
        if row is not None and keep not in seo and keep in (row.seo or {}):
            seo[keep] = row.seo[keep]
    if row is None:
        row = WpPage(connection_id=conn.id, site_id=conn.site_id, **data, seo=seo)
        db.add(row)
        state = "created"
    else:
        if row.content_hash != data["content_hash"] or row.modified_gmt != data["modified_gmt"] or row.seo != seo or row.title != data["title"]:
            state = "updated"
        for k, v in data.items():
            setattr(row, k, v)
        row.seo, row.removed_at = seo, None
    row.synced_at = utcnow()
    return row, state


async def _names(client: WpClient, route: str, ids: set[int], fields: str) -> dict[int, dict]:
    out: dict[int, dict] = {}
    ids_list = sorted(i for i in ids if i)
    for i in range(0, len(ids_list), 100):
        chunk = ids_list[i:i + 100]
        data, _ = await client.get_json(route, {"include": ",".join(map(str, chunk)), "per_page": 100, "_fields": fields})
        for x in data if isinstance(data, list) else []:
            if isinstance(x, dict) and x.get("id") is not None:
                out[int(x["id"])] = x
    return out


def _minus_day(stamp: str) -> str:
    from datetime import datetime, timedelta

    try:
        return (datetime.fromisoformat(stamp.replace("Z", "")) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return stamp


async def sync_connection(db: Session, conn: WpConnection, run: WpSyncRun, client: WpClient | None = None, progress=None) -> WpSyncRun:
    client = client or client_for(conn)
    caps = conn.capabilities or {}
    incremental = run.mode == "incremental" and conn.last_sync_cursor
    counts: Counter = Counter()
    errors: list[str] = []
    unsupported: dict[str, Counter] = {}
    newest = conn.last_sync_cursor or ""
    seen: set[tuple[str, int]] = set()
    complete_types: list[str] = []
    for t_i, wp_type in enumerate(("page", "post")):
        route = f"/wp/v2/{TYPE_ENDPOINT[wp_type]}"
        params: dict[str, Any] = {"context": "edit", "per_page": 50, "status": ALL_STATUSES, "_fields": ITEM_FIELDS,
                                  "orderby": "modified", "order": "desc"}
        if incremental:  # one day of overlap: WordPress compares this in the site's local timezone; re-reading is harmless
            params["modified_after"] = _minus_day(conn.last_sync_cursor)
        if progress:
            db.commit()  # never hold a write transaction while the (synchronous) progress update writes
            progress(0.1 + 0.4 * t_i, f"Reading {TYPE_ENDPOINT[wp_type]} from WordPress")
        try:
            items = await client.paginate(route, params)
        except WPError as exc:
            if exc.kind in ("permission", "validation"):  # the user cannot list drafts: published items only, view context
                errors.append(f"{TYPE_ENDPOINT[wp_type].title()}: drafts not readable with this user ({exc}); synchronised published items only.")
                try:
                    items = await client.paginate(route, {**params, "status": "publish", "context": "view"})
                except WPError as exc2:
                    errors.append(f"{TYPE_ENDPOINT[wp_type].title()}: {exc2}")
                    continue
            elif exc.kind == "auth":
                raise
            else:
                errors.append(f"{TYPE_ENDPOINT[wp_type].title()}: {exc}")
                continue
        complete_types.append(wp_type)
        term_ids = {i for it in items for i in (it.get("categories") or []) + (it.get("tags") or [])}
        terms: dict[int, str] = {}
        for tax in ("categories", "tags") if wp_type == "post" and term_ids else ():
            try:
                terms.update({k: v.get("name", "") for k, v in (await _names(client, f"/wp/v2/{tax}", term_ids, "id,name")).items()})
            except WPError as exc:
                errors.append(f"{tax.title()}: {exc}")
        media: dict[int, dict] = {}
        try:
            raw_media = await _names(client, "/wp/v2/media", {it.get("featured_media") or 0 for it in items}, "id,source_url,alt_text")
            media = {k: {"src": v.get("source_url"), "alt": v.get("alt_text")} for k, v in raw_media.items()}
        except WPError as exc:
            errors.append(f"Featured images: {exc}")
        companion_items: dict[int, dict] = {}
        if (caps.get("companion") or {}).get("active") and caps.get("seo_plugin") in ("yoast", "rankmath") and items:
            try:
                companion_items = await seo_plugins.read_companion_batch(client, wp_type, [int(i["id"]) for i in items])
            except WPError as exc:
                errors.append(f"Companion plugin: {exc}")
        seos = []  # network first, then the database: no write transaction stays open across HTTP requests
        el_usable = elementor.companion_state(caps)[0]
        builders = dict(db.execute(select(WpPage.wp_id, WpPage.audit).where(WpPage.connection_id == conn.id, WpPage.wp_type == wp_type)).all()) if el_usable else {}
        for it in items:
            seo = {**await seo_plugins.read(client, caps, it, companion_items.get(int(it["id"]))), "template": it.get("template") or ""}
            audit = builders.get(int(it["id"])) or {}
            if el_usable and (seo["template"].startswith("elementor") or ((audit.get("public") or {}).get("page_builder") == "Elementor")):
                try:
                    seo["elementor"] = elementor.snapshot_of(await elementor.read(client, wp_type, int(it["id"])), it.get("modified_gmt"))
                except WPError as exc:  # not built with Elementor, or not readable: recorded, never guessed
                    seo["elementor"] = {"error": str(exc), "code": exc.code}
            seos.append(seo)
        for n, (it, seo) in enumerate(zip(items, seos, strict=True)):
            fields = page_fields(it, conn.base_url)
            for f, reason in (seo.get("unsupported") or {}).items():
                unsupported.setdefault(f, Counter())[reason] += 1
            for f in seo_plugins.SEO_FIELDS:
                if seo_plugins.current(seo, f) is not None:
                    counts[f"seo_{f}_read"] += 1
            _, state = upsert(db, conn, fields, seo, terms, media, it)
            counts[state] += 1
            counts[wp_type] += 1
            counts[f"status_{fields['status']}"] += 1
            seen.add((wp_type, fields["wp_id"]))
            newest = max(newest, fields["modified_gmt"] or "")
            if progress and n % 10 == 0:
                db.commit()
                progress(0.1 + 0.4 * t_i + 0.4 * (n + 1) / max(1, len(items)), f"Saved {n + 1} of {len(items)} {TYPE_ENDPOINT[wp_type]}")
        db.commit()
    if not incremental:
        for row in db.scalars(select(WpPage).where(WpPage.connection_id == conn.id, WpPage.removed_at.is_(None),
                                                    WpPage.wp_type.in_(complete_types))):
            if (row.wp_type, row.wp_id) not in seen:
                row.removed_at = utcnow()
                counts["removed"] += 1
    run.counts = {**dict(counts), "unsupported_seo_fields": {f: dict(c) for f, c in unsupported.items()}}
    run.errors = [redact(e, *client.secrets)[:500] for e in errors][:50]
    run.status = "partial" if errors and complete_types else "failed" if errors else "completed"
    run.finished_at = utcnow()
    conn.last_sync_at = run.finished_at
    if newest:
        conn.last_sync_cursor = newest
    return run
