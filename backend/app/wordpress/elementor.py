"""Elementor pages: which approved recommendations can be published automatically, and the companion-plugin calls that do it.

Elementor keeps the visible page in ``_elementor_data`` (a JSON tree of widgets), not in the WordPress content field. The QRM SEO
Connector 1.1 companion plugin exposes one widget text setting at a time and saves through Elementor's own ``Document::save()``;
this module never writes Elementor data any other way.

Every recommendation on an Elementor page gets one of three statuses, each with the exact reason:
  auto           publishable automatically (heading / text editor / icon list text, or a real image's Media Library alt text)
  manual_review  could be written, but a person should do it in Elementor: placeholder content, several matching widgets,
                 dynamic content, a global widget, mixed formatting, a different heading tag
  unsupported    cannot be written on this site: the companion plugin or Elementor support is missing, the text is not in the
                 page's Elementor data, the image is Elementor's empty placeholder, no SEO plugin, ...
"""
from __future__ import annotations

import copy
import html
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from . import content as wp_content
from .client import TYPE_ENDPOINT, WpClient, WPError

MIN_COMPANION = (1, 1, 0)
INLINE_TAGS = {"b", "strong", "i", "em", "u", "span", "mark", "small", "sup", "sub", "s"}
PLACEHOLDER_IMAGE = "/elementor/assets/images/placeholder"
NEEDS_COMPANION = ("This page is built with Elementor. Publishing Elementor content needs the QRM SEO Connector companion plugin "
                   "version 1.1 or later, with Elementor active, on the WordPress site. {state}")
WIDGET_LABEL = {"heading": "Elementor Heading widget", "text-editor": "Elementor Text Editor widget", "icon-list": "Elementor Icon List item"}


@dataclass
class Verdict:
    status: str  # auto | manual_review | unsupported
    reason: str
    method: str | None = None
    target: dict[str, Any] | None = None  # {kind: elementor|media, element_id, path, widget, expected, value, media_id}
    category: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def out(self) -> dict:
        return asdict(self)


# ----------------------------------------------------------------------------- capability
def _version(v: Any) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in str(v or "0").split(".")[:3])
    except ValueError:
        return (0,)


def companion_state(caps: dict) -> tuple[bool, str]:
    """(usable, explanation) for Elementor publishing on this connection."""
    comp = (caps or {}).get("companion") or {}
    if not comp.get("active"):
        return False, "The companion plugin is not installed or not active on this site."
    if _version(comp.get("version")) < MIN_COMPANION:
        return False, f"The installed companion plugin is version {comp.get('version') or 'unknown'}; update it to 1.1."
    el = comp.get("elementor") or {}
    if not el.get("active"):
        return False, "The companion plugin reports that Elementor is not active."
    if not el.get("supported"):
        return False, f"The companion plugin does not support Elementor {el.get('version')} (too old)."
    return True, f"QRM SEO Connector {comp.get('version')} with Elementor {el.get('version')}."


# ----------------------------------------------------------------------------- companion calls
def _route(wp_type: str, wp_id: int, suffix: str = "") -> str:
    return f"/qrm-seo/v1/elementor/{TYPE_ENDPOINT[wp_type]}/{int(wp_id)}{suffix}"


async def read(client: WpClient, wp_type: str, wp_id: int, raw: bool = False) -> dict:
    data, _ = await client.get_json(_route(wp_type, wp_id), {"raw": 1} if raw else None)
    if not isinstance(data, dict) or "hash" not in data:
        raise WPError("The companion plugin did not return the page's Elementor data.", "api")
    if raw and not isinstance(data.get("raw"), str):
        raise WPError("The companion plugin did not return the complete Elementor data for the backup.", "api")
    return data


async def patch(client: WpClient, wp_type: str, wp_id: int, *, base_hash: str, element_id: str, path: str, expected: str, value: str) -> dict:
    data = await client.post_json(_route(wp_type, wp_id, "/patch"),
                                  {"base_hash": base_hash, "element_id": element_id, "path": path, "expected": expected, "value": value})
    if not isinstance(data, dict) or "hash" not in data:
        raise WPError("The companion plugin did not confirm the Elementor update.", "api")
    return data


async def restore(client: WpClient, wp_type: str, wp_id: int, raw: str, expected_hash: str | None, force: bool = False) -> dict:
    data = await client.post_json(_route(wp_type, wp_id, "/restore"), {"raw": raw, "expected_hash": expected_hash, "force": force})
    if not isinstance(data, dict) or "hash" not in data:
        raise WPError("The companion plugin did not confirm the restore.", "api")
    return data


def snapshot_of(doc: dict, modified_gmt: str | None) -> dict:
    """What is cached on the page for classification (no raw data)."""
    return {"hash": doc.get("hash"), "elementor_version": doc.get("elementor_version"), "modified_gmt": doc.get("modified_gmt") or modified_gmt,
            "fields": doc.get("fields") or [], "images": doc.get("images") or []}


# ----------------------------------------------------------------------------- the element tree
def _items(elements: list) -> list[dict]:
    out: list[dict] = []
    for el in elements or []:
        if isinstance(el, dict):
            out.append(el)
            out.extend(_items(el.get("elements") or []))
    return out


def value_at(raw: str, element_id: str, path: str) -> str | None:
    """The stored value of one setting in a raw ``_elementor_data`` string (None if the widget or item is gone)."""
    try:
        tree = json.loads(raw)
    except (TypeError, ValueError):
        return None
    els = [e for e in _items(tree) if str(e.get("id")) == str(element_id)]
    if len(els) != 1:
        return None
    s = els[0].get("settings") or {}
    if path in ("title", "editor"):
        v = s.get(path)
        return v if isinstance(v, str) else None
    m = re.fullmatch(r"icon_list\.([A-Za-z0-9_-]+)\.text", path)
    if m:
        hits = [i for i in s.get("icon_list") or [] if isinstance(i, dict) and str(i.get("_id")) == m.group(1)]
        return hits[0].get("text") if len(hits) == 1 else None
    return None


def _blank(tree: Any, element_id: str, path: str) -> Any:
    tree = copy.deepcopy(tree)
    for el in _items(tree):
        if str(el.get("id")) != str(element_id):
            continue
        s = el.get("settings") or {}
        if path in ("title", "editor"):
            s.pop(path, None)
        else:
            m = re.fullmatch(r"icon_list\.([A-Za-z0-9_-]+)\.text", path)
            for item in s.get("icon_list") or [] if m else []:
                if isinstance(item, dict) and str(item.get("_id")) == m.group(1):
                    item.pop("text", None)
    return tree


def only_target_changed(before_raw: str, after_raw: str, element_id: str, path: str) -> bool:
    """True when the two trees are identical apart from that one setting (layout, styling, responsive settings, other widgets)."""
    try:
        a, b = json.loads(before_raw), json.loads(after_raw)
    except (TypeError, ValueError):
        return False
    return _blank(a, element_id, path) == _blank(b, element_id, path)


# ----------------------------------------------------------------------------- values
def keep_markup(current: str, new_text: str) -> str:
    """Replace the visible text of ``current`` with ``new_text`` while keeping its inline formatting (e.g. ``<b>…</b>``).

    Only possible when the text sits in a single run inside inline tags; mixed formatting ("Skin <b>Rejuvenation</b>") raises
    ``ContentError`` (manual review), because there is no way to know where the formatting should go."""
    parts = re.split(r"(<[^>]+>)", current or "")
    texts = [i for i, p in enumerate(parts) if not p.startswith("<") and p.strip()]
    for p in parts:
        if p.startswith("<"):
            name = re.match(r"</?\s*([a-zA-Z0-9]+)", p)
            if name is None or name.group(1).lower() not in INLINE_TAGS:
                raise wp_content.ContentError(f"The current text contains {p[:40]!r}, which is not simple inline formatting.", "mixed")
    if len(texts) > 1:
        raise wp_content.ContentError("The current text mixes formatted and unformatted parts; the formatting cannot be carried over "
                                      "automatically.", "mixed")
    esc = html.escape(new_text, quote=False)
    if not texts:
        return esc
    i = texts[0]
    lead = parts[i][: len(parts[i]) - len(parts[i].lstrip())]
    trail = parts[i][len(parts[i].rstrip()):]
    parts[i] = lead + esc + trail
    return "".join(parts)


def _heading_in_editor(editor: str, level: int, old: str, new: str) -> str:
    pat = re.compile(rf"<h{level}\b[^>]*>(.*?)</h{level}\s*>", re.S | re.I)
    hits = [m for m in pat.finditer(editor) if wp_content.norm(wp_content.text_of(m.group(1))) == wp_content.norm(old)]
    m = wp_content._one(hits, f"H{level} “{old[:80]}”")  # noqa: SLF001 - shared not-found/ambiguous messages
    inner = keep_markup(m.group(1), new)
    full = m.group(0)
    start, end = m.start(1) - m.start(0), m.end(1) - m.start(0)
    return editor.replace(full, full[:start] + inner + full[end:], 1)


# ----------------------------------------------------------------------------- classification
def _same(a: str | None, b: str | None) -> bool:
    return wp_content.norm(wp_content.text_of(a or "")) == wp_content.norm(b or "")


def _path_of(url: str) -> str:
    return re.sub(r"^https?://[^/]+", "", (url or "").strip()).split("?")[0]


def _candidate_problem(f: dict) -> str | None:
    if f.get("global"):
        return "it is in a global widget, so changing it would change every page that uses that widget"
    if f.get("dynamic"):
        return "the widget shows dynamic content (a dynamic tag), so the text is not stored on this page"
    if not f.get("unique_id", True):
        return "the widget's ID appears more than once on the page"
    return None


def classify(ch: Any, snapshot: dict | None, caps: dict) -> Verdict:
    """Status of one recommendation on an Elementor page (content, heading, paragraph or image alt)."""
    usable, state = companion_state(caps)
    if not usable:
        return Verdict("unsupported", NEEDS_COMPANION.format(state=state), category="needs_companion")
    if not snapshot:
        return Verdict("unsupported", "This page's Elementor content has not been checked yet. Use “Check Elementor content” on the page, "
                                      "then this recommendation is classified.", category="not_checked")
    el, d = ch.element, ch.details or {}
    proposed, original = ch.proposed_value or "", ch.original_value or ""
    fields, images = snapshot.get("fields") or [], snapshot.get("images") or []
    try:
        if el == "alt_text":
            src = d.get("image_src") or ""
            if PLACEHOLDER_IMAGE in src:
                return Verdict("unsupported", "The image is Elementor's empty-image placeholder: no image is selected in this Image widget, so "
                                              "there is no Media Library item to give alt text. Choose a real image in Elementor, then re-sync "
                                              "and regenerate the recommendation.", category="placeholder_image")
            hits = [i for i in images if _path_of(src) in {_path_of(u) for u in i.get("urls") or []}]
            ids = {i.get("attachment_id") for i in hits if i.get("attachment_id")}
            if len(ids) == 1:
                mid = ids.pop()
                alt = wp_content.clean_plain(proposed, "alt text", 300)
                return Verdict("auto", "The image is a Media Library item used by an Elementor Image widget; its alt text is set through the "
                                       "WordPress media API. Note: the alt text changes everywhere this image is used.",
                               method="Media Library alt text (WordPress REST API)",
                               target={"kind": "media", "media_id": mid, "value": alt}, category="media")
            if d.get("media_id"):
                alt = wp_content.clean_plain(proposed, "alt text", 300)
                return Verdict("auto", "The image's Media Library item is known; its alt text is set through the WordPress media API. "
                                       "Note: the alt text changes everywhere this image is used.",
                               method="Media Library alt text (WordPress REST API)",
                               target={"kind": "media", "media_id": d["media_id"], "value": alt}, category="media")
            return Verdict("unsupported", "The image was not found in an Elementor Image widget with a Media Library item on this page (it may "
                                          "be in a header/footer template or come from another widget type).", category="not_found")
        if el in ("heading", "h1"):
            level = int(d.get("level") or 1)
            new = wp_content.clean_plain(proposed, "heading", 300)
            cands = []
            for f in fields:
                if f["widget"] == "heading" and _same(f["value"], original):
                    cands.append(("heading", f))
                elif f["widget"] == "text-editor" and re.search(rf"<h{level}\b", f["value"], re.I) and any(
                        _same(m.group(1), original) for m in re.finditer(rf"<h{level}\b[^>]*>(.*?)</h{level}\s*>", f["value"], re.S | re.I)):
                    cands.append(("editor", f))
            if not cands:
                return Verdict("unsupported", f"The H{level} “{original[:80]}” is not in this page's Elementor widgets (it may come from a "
                                              "header/footer template or a widget type that is not supported).", category="not_found")
            if len(cands) > 1:
                return Verdict("manual_review", f"The heading text appears in {len(cands)} Elementor widgets on this page; change the right one "
                                                "in Elementor.", category="ambiguous")
            kind, f = cands[0]
            problem = _candidate_problem(f)
            if problem:
                return Verdict("manual_review", f"Change this in Elementor: {problem}.", category="widget_limits")
            if kind == "heading":
                if (f.get("tag") or "h2").lower() != f"h{level}":
                    return Verdict("manual_review", f"The Elementor Heading widget uses the {str(f.get('tag')).upper()} tag, not H{level}; check "
                                                    "the heading level in Elementor.", category="tag_differs")
                value = keep_markup(f["value"], new)
            else:
                value = _heading_in_editor(f["value"], level, original, new)
            return Verdict("auto", f"Found once in an {WIDGET_LABEL[f['widget']]}; only its text setting is changed, existing formatting is kept.",
                           method=f"{WIDGET_LABEL[f['widget']]} ({f['path']})",
                           target={"kind": "elementor", "element_id": f["element_id"], "path": f["path"], "widget": f["widget"],
                                   "expected": f["value"], "value": value}, category="elementor")
        if el == "paragraph":
            text = d.get("paragraph") or original
            wp_content.clean_inline(proposed)
            cands = []
            for f in fields:
                if f["widget"] == "text-editor":
                    try:
                        wp_content.patch_paragraph(f["value"], text, proposed)
                        cands.append(("editor", f))
                    except wp_content.ContentError as exc:
                        if exc.kind == "ambiguous":
                            cands.append(("ambiguous", f))
                elif _same(f["value"], text):
                    cands.append(("text", f))
            if not cands:
                return Verdict("unsupported", "The paragraph is not in this page's Elementor Text Editor or Icon List widgets (it may come from "
                                              "a template or an unsupported widget).", category="not_found")
            if any(f.get("placeholder") for _, f in cands):
                return Verdict("manual_review", f"“{text[:80]}” is Elementor's default placeholder text in an "
                                                f"{WIDGET_LABEL.get(cands[0][1]['widget'], 'Elementor widget')}. Placeholder content is never published "
                                                "automatically: decide in Elementor whether to replace it or remove the item.",
                               category="placeholder")
            if len(cands) > 1 or cands[0][0] == "ambiguous":
                return Verdict("manual_review", "The paragraph appears more than once in this page's Elementor widgets; change the right one in "
                                                "Elementor.", category="ambiguous")
            kind, f = cands[0]
            problem = _candidate_problem(f)
            if problem:
                return Verdict("manual_review", f"Change this in Elementor: {problem}.", category="widget_limits")
            if kind == "editor":
                old_frag, new_frag = wp_content.patch_paragraph(f["value"], text, proposed)
                value = wp_content.apply(f["value"], old_frag, new_frag)
            elif f["widget"] == "icon-list":
                value = html.escape(wp_content.clean_plain(proposed, "list item", 500), quote=False)
            else:
                return Verdict("manual_review", f"The text is in an {WIDGET_LABEL[f['widget']]}, not a paragraph; check the recommendation in "
                                                "Elementor.", category="type_differs")
            return Verdict("auto", f"Found once in an {WIDGET_LABEL[f['widget']]}; only that text is changed.",
                           method=f"{WIDGET_LABEL[f['widget']]} ({f['path']})",
                           target={"kind": "elementor", "element_id": f["element_id"], "path": f["path"], "widget": f["widget"],
                                   "expected": f["value"], "value": value}, category="elementor")
    except wp_content.ContentError as exc:
        status = "manual_review" if exc.kind in ("mixed", "ambiguous") else "unsupported"
        return Verdict(status, f"{exc} Change it in Elementor.", category=exc.kind)
    return Verdict("unsupported", f"Changing “{el}” in Elementor content is not supported.", category="unsupported_type")


# ----------------------------------------------------------------------------- pages and statuses
def is_elementor(page: Any) -> bool:
    """Built with Elementor: the stored Elementor check found a document, the page template is an Elementor one, or the last public
    audit saw Elementor markup."""
    if page is None:
        return False
    seo = page.seo or {}
    el = seo.get("elementor") or {}
    if el.get("hash"):
        return True
    if el.get("code") == "qrm_el_not_built":  # the companion plugin checked: the content is in the normal WordPress content field
        return False
    if str(seo.get("template") or "").startswith("elementor"):
        return True
    return ((page.audit or {}).get("public") or {}).get("page_builder") == "Elementor"


async def refresh(client: WpClient, caps: dict, page: Any) -> dict:
    """Read the page's Elementor widgets through the companion plugin and keep them on the page (``seo["elementor"]``)."""
    usable, state = companion_state(caps)
    if not usable:
        snap: dict[str, Any] = {"error": NEEDS_COMPANION.format(state=state), "checked_at": None}
    else:
        try:
            snap = snapshot_of(await read(client, page.wp_type, page.wp_id), page.modified_gmt)
        except WPError as exc:
            snap = {"error": str(exc), "code": exc.code}
    from ..models import utcnow

    snap["checked_at"] = utcnow().isoformat()
    page.seo = {**(page.seo or {}), "elementor": snap}
    return snap


STATUS_LABEL = {"auto": "Publishable automatically", "manual_review": "Needs manual review", "unsupported": "Not supported"}


def publish_status(ch: Any, page: Any, caps: dict) -> dict:
    """{publish_status, publish_note, publish_method, can_publish_automatically} for any WordPress recommendation. Elementor pages are
    classified against the page's stored Elementor widgets; other pages keep the existing per-field rules. Nothing is written."""
    d = ch.details or {}
    field = d.get("wp_field")
    if page is not None and is_elementor(page) and (field in ("content", "media") or ch.element == "alt_text"):
        snap = (page.seo or {}).get("elementor") or {}
        if snap.get("error") and not snap.get("hash"):
            usable, _ = companion_state(caps)
            v = classify(ch, None, caps) if not usable else Verdict(
                "unsupported", f"The Elementor content of this page could not be read: {snap['error']}", category="read_failed")
        else:
            v = classify(ch, snap if snap.get("hash") else None, caps)
        return {"publish_status": v.status, "publish_note": v.reason, "publish_method": v.method, "publish_category": v.category,
                "can_publish_automatically": v.status == "auto"}
    if not d.get("publishable", True):
        return {"publish_status": "unsupported", "publish_note": d.get("publish_blocker") or "This field cannot be written on this site.",
                "publish_method": None, "publish_category": "field", "can_publish_automatically": False}
    method = ("SEO plugin field" if str(field).startswith("seo.") else "WordPress title" if field == "post.title" else
              "Media Library alt text" if field == "media" else "WordPress content")
    return {"publish_status": "auto", "publish_method": method + " (WordPress REST API)", "publish_category": "wordpress",
            "publish_note": "After approval, this change can be published to WordPress from WordPress Automation; it is read back to verify it.",
            "can_publish_automatically": True}
