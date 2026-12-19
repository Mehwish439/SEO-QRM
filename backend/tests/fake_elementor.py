"""The Elementor part of the fake WordPress site: a page whose visible content is an Elementor element tree, and a Python model of
the QRM SEO Connector 1.1 Elementor routes (read / patch / restore) with the same checks as the PHP plugin. The real plugin is
tested separately against a scratch WordPress + Elementor installation; this fake only drives the platform's pipeline.
"""
from __future__ import annotations

import copy
import hashlib
import html
import json
import re
from datetime import timedelta

PAGE = ("page", 30)
PLACEHOLDER = "/wp-content/plugins/elementor/assets/images/placeholder.png"
DEFAULTS = {"heading": {"title": "Add Your Heading Text Here"},
            "text-editor": {"editor": "<p>Lorem ipsum dolor sit amet, consectetur adipiscing elit. Ut elit tellus, luctus nec ullamcorper "
                                      "mattis, pulvinar dapibus leo.</p>"},
            "icon-list": {"items": ["List Item #1", "List Item #2", "List Item #3"]}}
FIELD_OF = {"heading": "title", "text-editor": "editor"}


def tree() -> list:
    """Container + legacy section, with styling, responsive and global settings that must never change."""
    return [
        {"id": "a1b2c3d", "elType": "container", "isInner": False,
         "settings": {"flex_direction": "column", "padding": {"unit": "px", "top": "40", "right": "20", "bottom": "40", "left": "20", "isLinked": False},
                      "padding_mobile": {"unit": "px", "top": "10", "right": "10", "bottom": "10", "left": "10", "isLinked": True},
                      "background_background": "classic", "background_color": "#F7F1EC"},
         "elements": [
             {"id": "img0001", "elType": "widget", "widgetType": "image", "elements": [],
              "settings": {"image": {"url": "http://wp.test" + PLACEHOLDER, "id": "", "size": "", "source": "library"}}},
             {"id": "hd00001", "elType": "widget", "widgetType": "heading", "elements": [],
              "settings": {"title": "<b>Skin Rejuvenation</b>", "header_size": "h2", "align": "center", "align_mobile": "left",
                           "title_color": "#3A2E2A", "typography_typography": "custom",
                           "typography_font_size": {"unit": "px", "size": 36, "sizes": []},
                           "typography_font_size_tablet": {"unit": "px", "size": 28, "sizes": []},
                           "typography_font_size_mobile": {"unit": "px", "size": 22, "sizes": []}, "__globals__": {"typography_typography": ""}}},
             {"id": "il00001", "elType": "widget", "widgetType": "icon-list", "elements": [],
              "settings": {"icon_list": [{"text": "List Item #1", "selected_icon": {"value": "fas fa-check", "library": "fa-solid"}, "_id": "it00001"},
                                         {"text": "List Item #2", "selected_icon": {"value": "fas fa-times", "library": "fa-solid"}, "_id": "it00002"},
                                         {"text": "Gentle facials for sensitive skin", "selected_icon": {"value": "fas fa-dot-circle", "library": "fa-solid"},
                                          "_id": "it00003"}],
                           "space_between": {"unit": "px", "size": 12, "sizes": []}}},
             {"id": "te00001", "elType": "widget", "widgetType": "text-editor", "elements": [],
              "settings": {"editor": "<p>Our holistic approach combines nutrition and gentle care.</p><p>Book a consultation to plan your "
                                     "<strong>personal</strong> treatment.</p>", "text_color": "#555555", "align_tablet": "justify"}},
         ]},
        {"id": "sec0001", "elType": "section", "isInner": False, "settings": {"gap": "wide"},
         "elements": [{"id": "col0001", "elType": "column", "isInner": False, "settings": {"_column_size": 100}, "elements": [
             {"id": "img0002", "elType": "widget", "widgetType": "image", "elements": [],
              "settings": {"image": {"url": "http://wp.test/uploads/skin.png", "id": 5, "size": "", "source": "library"}, "image_size": "large"}},
             {"id": "hd00002", "elType": "widget", "widgetType": "heading", "elements": [], "settings": {"title": "Book Your Visit", "header_size": "h3"}},
             {"id": "btn0001", "elType": "widget", "widgetType": "button", "elements": [],
              "settings": {"text": "Contact us", "link": {"url": "/contact", "is_external": "", "nofollow": ""}}},
         ]}]},
    ]


def encode(t: list) -> str:
    return json.dumps(t, separators=(",", ":"), ensure_ascii=False)


def plain_copy(t: list) -> str:
    """What Elementor writes to post_content: a plain copy of the widgets. Like on the IMC page, text blocks are separated by blank
    lines without <p> tags, so the platform's content analysis sees the list items as paragraphs."""
    out = []
    for el in _walk(t):
        s, w = el.get("settings") or {}, el.get("widgetType")
        if w == "image":
            out.append(f'<img src="{s["image"]["url"].replace("http://wp.test", "")}" alt="">')
        elif w == "heading":
            out.append(f"<{s.get('header_size', 'h2')}>{s.get('title', '')}</{s.get('header_size', 'h2')}>")
        elif w == "icon-list":
            out.append("<ul>\n" + "\n\n".join(f"<li>\n{i.get('text', '')}\n</li>" for i in s.get("icon_list") or []) + "\n</ul>")
        elif w == "text-editor":
            out.append(re.sub(r"</?p>", "\n\n", s.get("editor", "")))
        elif w == "button":
            out.append(f'<a href="{s["link"]["url"]}">{html.escape(s.get("text", ""))}</a>')
    return "\n\n".join(out)


def install(state: dict) -> None:
    t = tree()
    state["el"][PAGE] = encode(t)
    state["items"][PAGE] = {"title": "Holistic Skin Care", "slug": "holistic-skin-care", "status": "publish", "author": 1,
                            "template": "elementor_header_footer", "content": plain_copy(t), "seo": {"title": "", "description": ""},
                            "featured_media": 0, "categories": [], "tags": []}
    state["modified"][PAGE] = state["modified"][("page", 10)]
    state["media"][5] = {"alt_text": "", "source_url": "/uploads/skin.png"}
    state["el_lock"] = None


def _walk(elements: list) -> list:
    out = []
    for el in elements or []:
        out.append(el)
        out.extend(_walk(el.get("elements") or []))
    return out


def _sha(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def read(state: dict, k, raw: bool = False) -> dict:
    data = state["el"][k]
    t = json.loads(data)
    ids = [str(e.get("id")) for e in _walk(t)]
    fields, images = [], []
    for el in _walk(t):
        w, s = el.get("widgetType"), el.get("settings") or {}
        if el.get("elType") != "widget":
            continue
        common = {"element_id": el["id"], "widget": w, "unique_id": ids.count(el["id"]) == 1, "global": bool(el.get("templateID"))}
        dyn = s.get("__dynamic__") or {}
        if w in FIELD_OF:
            key = FIELD_OF[w]
            v = s.get(key, DEFAULTS[w][key])
            fields.append({**common, "path": key, "value": v, "tag": s.get("header_size", "h2") if w == "heading" else None,
                           "dynamic": key in dyn, "placeholder": v == DEFAULTS[w][key]})
        elif w == "icon-list":
            for item in s.get("icon_list") or []:
                fields.append({**common, "path": f"icon_list.{item.get('_id')}.text", "value": item.get("text", ""), "tag": None,
                               "dynamic": "text" in (item.get("__dynamic__") or {}), "placeholder": item.get("text") in DEFAULTS["icon-list"]["items"]})
        elif w == "image":
            img = s.get("image") or {}
            images.append({"element_id": el["id"], "attachment_id": img.get("id") or None, "url": img.get("url"),
                           "urls": [img.get("url")] if img.get("url") else [], "placeholder": PLACEHOLDER in (img.get("url") or "")})
    out = {"id": k[1], "elementor_version": "4.4.3", "hash": _sha(data), "modified_gmt": state["modified"][k].strftime("%Y-%m-%dT%H:%M:%S"),
           "locked_by_other": state.get("el_lock"), "fields": fields, "images": images}
    if raw:
        out.update(raw=data, page_settings={}, edit_mode="builder")
    return out


def _err(status: int, code: str, msg: str) -> tuple[int, dict]:
    return status, {"code": code, "message": msg, "data": {"status": status}}


def save(state: dict, k, t: list) -> None:
    state["el"][k] = encode(t)
    state["items"][k]["content"] = plain_copy(t)
    state["modified"][k] = state["modified"][k] + timedelta(minutes=5)


def handle(state: dict, action: str, k, body: dict, raw: bool) -> tuple[int, dict]:
    f = state["faults"]
    if k not in state["el"]:
        return _err(409, "qrm_el_not_built", "This post is not built with Elementor.")
    if action == "read":
        return 200, read(state, k, raw)
    state["writes"].append({"elementor": k, "action": action, "body": body})
    if state.get("el_lock"):
        return _err(423, "qrm_el_locked", f"{state['el_lock']} is editing this page.")
    if f.get("el_concurrent_edit"):  # someone saves the page in Elementor between our read and our write
        t = json.loads(state["el"][k])
        t[1]["elements"][0]["elements"][1]["settings"]["title"] = "Book Today"
        save(state, k, t)
        f.pop("el_concurrent_edit")
    current = state["el"][k]
    if action == "restore":
        if body.get("expected_hash") and body["expected_hash"] != _sha(current) and not body.get("force"):
            return _err(409, "qrm_el_hash", "The Elementor data changed since it was read.")
        try:
            t = json.loads(body["raw"])
        except (TypeError, ValueError):
            return _err(400, "qrm_el_bad_raw", "Not valid Elementor data.")
        if not f.get("el_ignore_write"):
            save(state, k, t)
        return 200, read(state, k, True)
    if body.get("base_hash") != _sha(current):
        return _err(409, "qrm_el_hash", "The page's Elementor data changed since it was read; nothing was changed.")
    t = json.loads(current)
    els = [e for e in _walk(t) if str(e.get("id")) == body["element_id"]]
    if len(els) != 1:
        return _err(409, "qrm_el_not_found" if not els else "qrm_el_duplicate_id", "The widget was not found exactly once.")
    el, path = els[0], body["path"]
    s = el.setdefault("settings", {})
    if el.get("templateID"):
        return _err(409, "qrm_el_global", "This is a global widget.")
    if path in ("title", "editor"):
        if path in (s.get("__dynamic__") or {}):
            return _err(409, "qrm_el_dynamic", "Dynamic content.")
        if s.get(path, DEFAULTS[el["widgetType"]][path]) != body["expected"]:
            return _err(409, "qrm_el_changed", "The current text of the widget is not the expected text; someone changed it.")
        s[path] = body["value"]
    else:
        _, item_id, _ = path.split(".")
        items = [i for i in s.get("icon_list") or [] if i.get("_id") == item_id]
        if len(items) != 1:
            return _err(409, "qrm_el_item", "The list item was not found exactly once.")
        if items[0].get("text") != body["expected"]:
            return _err(409, "qrm_el_changed", "The current text of the list item is not the expected text.")
        items[0]["text"] = body["value"]
    if f.get("el_side_effect"):  # a broken save that also touches another widget's styling
        t[0]["settings"]["background_color"] = "#000000"
    if not f.get("el_ignore_write"):
        save(state, k, t)
    return 200, read(state, k, True)


def current_tree(state: dict) -> list:
    return copy.deepcopy(json.loads(state["el"][PAGE]))
