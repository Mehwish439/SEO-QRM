"""SEO metadata through the APIs each SEO plugin really offers (checked against the vendors' documentation, December 2026).

| Source | Read | Write |
| --- | --- | --- |
| QRM SEO Connector (companion plugin, ``qrm-seo/v1``) | title, description, canonical, robots (Yoast, Rank Math) | same |
| All in One SEO (``aioseo_meta_data`` on /wp/v2 routes) | title, description (+ canonical/robots when present) | title, description |
| Yoast SEO (``yoast_head_json`` on /wp/v2 routes, 16.7+) | title, description, canonical, robots | none: Yoast's REST API is read-only |
| Rank Math (``rankmath/v1/getHead``, Headless CMS Support) | title, description, canonical, robots | none: no public write route |
| No SEO plugin | none (WordPress core has no meta description field) | none |

A field that cannot be read is listed in ``unsupported`` with the reason and is never reported as synced. Writing a field that
no available route supports raises ``WPError(kind="unsupported")``.
"""
from __future__ import annotations

import re
from typing import Any

import lxml.html
from lxml import etree

from .client import TYPE_ENDPOINT, WpClient, WPError

COMPANION_NS = "qrm-seo/v1"
SEO_FIELDS = ("title", "description", "canonical", "robots")
FIELD_LABEL = {"title": "SEO title", "description": "Meta description", "canonical": "Canonical URL", "robots": "Robots directives"}
INSTALL_HINT = "Install the QRM SEO Connector companion plugin (Settings → WordPress Automation → Download) to read and write it."


def detect(namespaces: list[str]) -> dict[str, bool]:
    ns = set(namespaces or [])
    return {"yoast": "yoast/v1" in ns, "rankmath": "rankmath/v1" in ns, "aioseo": "aioseo/v1" in ns, "companion": COMPANION_NS in ns}


def primary_plugin(found: dict[str, bool]) -> str:
    for name in ("yoast", "rankmath", "aioseo"):
        if found.get(name):
            return name
    return "none"


def writable_fields(caps: dict) -> list[str]:
    plugin, companion = caps.get("seo_plugin", "none"), caps.get("companion") or {}
    if companion.get("active") and plugin in ("yoast", "rankmath"):
        return [f for f in companion.get("writable") or SEO_FIELDS if f in SEO_FIELDS]
    if plugin == "aioseo":
        return ["title", "description"]
    return []


def _robots_text(robots: Any) -> str | None:
    if isinstance(robots, dict):
        parts = [str(v) for k, v in robots.items() if k in ("index", "follow") and v]
        parts += [f"{k}:{v}" for k, v in robots.items() if k not in ("index", "follow") and v]
        return ", ".join(parts) or None
    if isinstance(robots, list):
        return ", ".join(str(x) for x in robots) or None
    return str(robots) if robots else None


def parse_head(head_html: str) -> dict:
    """Title, description, canonical and robots from an HTML <head> fragment (Rank Math getHead)."""
    out: dict[str, Any] = {}
    if not head_html:
        return out
    try:
        root = lxml.html.fragment_fromstring(f"<div>{head_html}</div>")
    except (etree.ParserError, ValueError):
        return out
    t = root.find(".//title")
    if t is not None and (t.text_content() or "").strip():
        out["title"] = " ".join(t.text_content().split())
    for m in root.iter("meta"):
        name = (m.get("name") or "").lower()
        if name == "description":
            out["description"] = m.get("content")
        elif name == "robots":
            out["robots"] = m.get("content")
    for link in root.iter("link"):
        if (link.get("rel") or "").lower() == "canonical":
            out["canonical"] = link.get("href")
    return out


async def read_companion_batch(client: WpClient, wp_type: str, ids: list[int]) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for i in range(0, len(ids), 50):
        data, _ = await client.get_json(f"/{COMPANION_NS}/seo", {"type": wp_type, "ids": ",".join(str(x) for x in ids[i:i + 50])})
        for item in (data or {}).get("items", []) if isinstance(data, dict) else []:
            if isinstance(item, dict) and item.get("id") is not None:
                out[int(item["id"])] = item
    return out


async def read(client: WpClient, caps: dict, item: dict, companion_item: dict | None = None) -> dict:
    """SEO metadata of one post/page. ``item`` is the /wp/v2 edit-context object."""
    plugin = caps.get("seo_plugin", "none")
    companion = (caps.get("companion") or {}).get("active")
    writable = writable_fields(caps)
    seo: dict[str, Any] = {"plugin": plugin, "writable": writable, "unsupported": {}}
    if companion and plugin in ("yoast", "rankmath"):
        if companion_item is None:
            data, _ = await client.get_json(f"/{COMPANION_NS}/seo", {"type": item.get("type"), "ids": item.get("id")})
            companion_item = next(iter((data or {}).get("items") or []), None) if isinstance(data, dict) else None
        if companion_item:
            seo["source"] = "companion"
            for f in SEO_FIELDS:
                seo[f"{f}_raw"] = companion_item.get(f) if f != "robots" else _robots_text(companion_item.get("robots"))
    if plugin == "aioseo" and isinstance(item.get("aioseo_meta_data"), dict):
        amd = item["aioseo_meta_data"]
        seo.setdefault("source", "aioseo_rest")
        seo["title_raw"], seo["description_raw"] = amd.get("title"), amd.get("description")
        if "canonical_url" in amd:
            seo["canonical_raw"] = amd.get("canonical_url")
        head = item.get("aioseo_head_json") if isinstance(item.get("aioseo_head_json"), dict) else {}
        seo["title"], seo["description"] = head.get("title"), head.get("description")
        seo["canonical"], seo["robots"] = head.get("canonical_url") or head.get("canonical"), _robots_text(head.get("robots"))
    elif isinstance(item.get("yoast_head_json"), dict):
        y = item["yoast_head_json"]
        seo.setdefault("source", "yoast_head_json")
        seo["title"], seo["description"], seo["canonical"] = y.get("title"), y.get("description"), y.get("canonical")
        seo["robots"] = _robots_text(y.get("robots"))
    elif plugin == "rankmath" and item.get("link") and item.get("status") == "publish":
        try:
            data, _ = await client.get_json("/rankmath/v1/getHead", {"url": item["link"]})
            head = parse_head((data or {}).get("head", "") if isinstance(data, dict) else "")
            if head:
                seo.setdefault("source", "rankmath_gethead")
                seo.update({k: head.get(k) for k in SEO_FIELDS})
        except WPError as exc:
            seo["read_error"] = f"Rank Math getHead: {exc}"
    for f in SEO_FIELDS:
        if seo.get(f) is None and seo.get(f"{f}_raw") is None:
            if plugin == "none":
                reason = "No SEO plugin detected (WordPress core has no field for it)."
            elif plugin == "rankmath" and not companion:
                reason = ("Rank Math exposes this only with Headless CMS Support enabled (Rank Math → General Settings → Others). "
                          + INSTALL_HINT)
            elif seo.get("source"):
                reason = "Not set on this page (the SEO plugin's default applies)."
            else:
                reason = "The SEO plugin did not expose it through the REST API. " + INSTALL_HINT
            seo["unsupported"][f] = reason
    for f in SEO_FIELDS:
        if f not in writable:
            seo.setdefault("not_writable", {})[f] = (
                "Yoast's REST API is read-only. " + INSTALL_HINT if plugin == "yoast" else
                "Rank Math has no public write route. " + INSTALL_HINT if plugin == "rankmath" else
                "All in One SEO's REST API documents writing only the title and description." if plugin == "aioseo" else
                "No SEO plugin is active, so there is no field to write.")
    return seo


def current(seo: dict, field: str) -> str | None:
    """The value people and search engines see: the stored value when set, otherwise the resolved one."""
    raw = seo.get(f"{field}_raw")
    return raw if raw not in (None, "") else seo.get(field)


async def write(client: WpClient, caps: dict, wp_type: str, wp_id: int, values: dict[str, Any]) -> None:
    bad = [f for f in values if f not in writable_fields(caps)]
    if bad:
        plugin = caps.get("seo_plugin", "none")
        raise WPError(f"{', '.join(FIELD_LABEL.get(b, b) for b in bad)} cannot be written on this site ({plugin}). " + INSTALL_HINT, "unsupported")
    if caps.get("seo_plugin") == "aioseo":
        body = {"aioseo_meta_data": {k: v for k, v in values.items() if k in ("title", "description")}}
        await client.update_item(wp_type, wp_id, body)
        return
    data = await client.post_json(f"/{COMPANION_NS}/seo/{TYPE_ENDPOINT[wp_type]}/{wp_id}", values)
    if not isinstance(data, dict) or data.get("id") is None:
        raise WPError("The companion plugin did not confirm the update.", "api")


async def read_one(client: WpClient, caps: dict, wp_type: str, wp_id: int) -> tuple[dict, dict]:
    """(item, seo) read fresh from WordPress (used before publishing and for verification)."""
    item = await client.get_item(wp_type, wp_id)
    return item, await read(client, caps, item)


def robots_value(text: str) -> dict:
    t = (text or "").lower()
    if not re.fullmatch(r"[a-z, \-:]*", t):
        raise WPError("Robots directives may only contain index/noindex and follow/nofollow.", "validation")
    return {"noindex": "noindex" in t, "nofollow": "nofollow" in t}
