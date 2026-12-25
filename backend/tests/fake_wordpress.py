"""A fake WordPress site for the WordPress-automation tests: REST API (wp/v2, users/me, media, terms), SEO plugin variants
(All in One SEO, Yoast with or without the QRM SEO Connector companion plugin, Rank Math, none), public HTML pages rendered
from the stored data, and fault injection. Never used against a real website.
"""
from __future__ import annotations

import asyncio
import base64
import copy
import html
import json
from datetime import UTC, datetime, timedelta

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

USER, PASSWORD = "editor", "abcdEFGHijklMNOPqrstUVWX"
BASE_TIME = datetime(2026, 12, 1, 9, 0, 0, tzinfo=UTC)
LOREM = ("Our team installs and repairs heat pumps across the city with certified engineers and clear written quotes. "
         "Every visit starts with a survey of the property and an honest recommendation. ")


def _items() -> dict:
    return {
        ("page", 10): {"title": "Heat", "slug": "heat-pumps", "status": "publish", "author": 1,
                       "content": ("<!-- wp:heading --><h2>Our services</h2><!-- /wp:heading -->\n"
                                   f"<!-- wp:paragraph --><p>{LOREM * 3}We also service boilers.</p><!-- /wp:paragraph -->\n"
                                   "<!-- wp:paragraph --><p>Read about boiler servicing and our maintenance plans for homes in the area.</p><!-- /wp:paragraph -->\n"
                                   '<!-- wp:image --><figure><img src="/uploads/pump.jpg" class="wp-image-55" width="10" height="10"/></figure><!-- /wp:image -->\n'
                                   "<!-- wp:heading {\"level\":4} --><h4>Contact</h4><!-- /wp:heading -->"),
                       "seo": {"title": "Heat", "description": ""}, "featured_media": 55, "categories": [], "tags": []},
        ("page", 11): {"title": "Boiler Servicing", "slug": "boiler-servicing", "status": "publish", "author": 2,
                       "content": f"<p>{LOREM * 4}</p>", "seo": {"title": "Boiler Servicing | Example Heating Company",
                       "description": "Annual boiler servicing by certified engineers, with clear quotes and same-week appointments in the city."},
                       "featured_media": 0, "categories": [], "tags": []},
        ("page", 12): {"title": "Draft landing", "slug": "draft-landing", "status": "draft", "author": 1, "content": "<p>Draft text only.</p>",
                       "seo": {"title": "", "description": ""}, "featured_media": 0, "categories": [], "tags": []},
        ("post", 20): {"title": "How heat pumps work", "slug": "how-heat-pumps-work", "status": "publish", "author": 1,
                       "content": f"<p>{LOREM * 3}</p>", "seo": {"title": "", "description": ""}, "featured_media": 0, "categories": [3], "tags": [7]},
    }


STATE: dict = {}


def reset(plugin: str = "aioseo", companion: bool = False, max_per_page: int = 100, elementor: bool = False,
          companion_version: str = "1.0.0") -> dict:
    STATE.clear()
    items = _items()
    STATE.update(items=items, modified={k: BASE_TIME for k in items}, media={55: {"alt_text": "", "source_url": "/uploads/featured.jpg"}},
                 plugin=plugin, companion=companion, max_per_page=max_per_page, writes=[], faults={}, password=PASSWORD,
                 requests=[], base="", companion_version=companion_version, el={}, el_active=elementor)
    if elementor:  # an Elementor page like the IMC one: the visible content lives in _elementor_data
        from tests import fake_elementor

        fake_elementor.install(STATE)
    return STATE


reset()


def _auth_ok(req: Request) -> bool:
    h = req.headers.get("authorization", "")
    if not h.startswith("Basic "):
        return False
    try:
        u, p = base64.b64decode(h[6:]).decode().split(":", 1)
    except ValueError:
        return False
    return u == USER and p == STATE["password"]


def _err(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"code": code, "message": message, "data": {"status": status}}, status_code=status)


def _gmt(k) -> str:
    return STATE["modified"][k].strftime("%Y-%m-%dT%H:%M:%S")


def _link(k) -> str:
    it = STATE["items"][k]
    return f"{STATE['base']}/{'blog/' if k[0] == 'post' else ''}{it['slug']}/"


def _rendered_title(it: dict) -> str:
    return it["seo"].get("title") or f"{it['title']} - Example Heating"


def _obj(k, edit: bool) -> dict:
    it = STATE["items"][k]
    o = {"id": k[1], "type": k[0], "status": it["status"], "slug": it["slug"], "link": _link(k), "modified_gmt": _gmt(k),
         "title": {"rendered": html.escape(it["title"]), **({"raw": it["title"]} if edit else {})},
         "content": {"rendered": it["content"], **({"raw": it["content"]} if edit else {})},
         "excerpt": {"rendered": "", **({"raw": ""} if edit else {})}, "featured_media": it["featured_media"],
         "categories": it["categories"], "tags": it["tags"], "author": it["author"], "template": it.get("template", "")}
    if STATE["plugin"] == "aioseo":
        o["aioseo_meta_data"] = {"title": it["seo"].get("title"), "description": it["seo"].get("description"), "canonical_url": None}
        o["aioseo_head_json"] = {"title": _rendered_title(it), "description": it["seo"].get("description") or None, "canonical_url": _link(k)}
    elif STATE["plugin"] == "yoast":
        o["yoast_head_json"] = {"title": _rendered_title(it), "description": it["seo"].get("description") or None, "canonical": _link(k),
                                "robots": {"index": "index", "follow": "follow"}}
    return o


async def root(req: Request):
    ns = ["oembed/1.0", "wp/v2"] + {"aioseo": ["aioseo/v1"], "yoast": ["yoast/v1"], "rankmath": ["rankmath/v1"], "none": []}[STATE["plugin"]]
    if STATE["companion"]:
        ns.append("qrm-seo/v1")
    return JSONResponse({"name": "Example Heating", "home": STATE["base"], "namespaces": ns})


async def me(req: Request):
    if not _auth_ok(req):
        return _err(401, "incorrect_password", "The provided password is an invalid application password.")
    caps = {c: True for c in ("edit_posts", "edit_others_posts", "edit_published_posts", "edit_pages", "edit_others_pages",
                              "edit_published_pages", "publish_posts", "publish_pages", "upload_files", "unfiltered_html")}
    return JSONResponse({"id": 2, "name": "Site Editor", "roles": ["editor"], "capabilities": caps})


def _type_of(req: Request) -> str:
    return "page" if req.path_params["kind"] == "pages" else "post"


async def collection(req: Request):
    if not _auth_ok(req):
        return _err(401, "rest_not_logged_in", "You are not currently logged in.")
    STATE["requests"].append(str(req.url))
    t = _type_of(req)
    if req.method == "POST":  # create a new item (Content Studio drafts); records exactly what was sent
        if STATE["faults"].get("forbid_create"):
            return _err(403, "rest_cannot_create", "Sorry, you are not allowed to create posts as this user.")
        body = await req.json()
        STATE["writes"].append({"key": (t, None), "body": body, "create": True})
        new_id = max([k[1] for k in STATE["items"]] + [99]) + 1
        k = (t, new_id)
        STATE["items"][k] = {"title": body.get("title") or "", "slug": body.get("slug") or f"item-{new_id}",
                             "status": "publish" if STATE["faults"].get("force_publish") else body.get("status", "draft"),
                             "author": 2, "content": body.get("content") or "", "seo": {"title": "", "description": ""}, "featured_media": 0,
                             "categories": [], "tags": []}
        STATE["modified"][k] = BASE_TIME + timedelta(hours=1)
        return JSONResponse(_obj(k, True), status_code=201)
    statuses = (req.query_params.get("status") or "publish").split(",")
    edit = req.query_params.get("context") == "edit"
    keys = [k for k in STATE["items"] if k[0] == t and STATE["items"][k]["status"] in statuses]
    if after := req.query_params.get("modified_after"):
        keys = [k for k in keys if _gmt(k) > after]
    per = min(int(req.query_params.get("per_page") or 10), STATE["max_per_page"])
    page = int(req.query_params.get("page") or 1)
    total_pages = max(1, -(-len(keys) // per))
    chunk = keys[(page - 1) * per: page * per]
    return JSONResponse([_obj(k, edit) for k in chunk], headers={"X-WP-Total": str(len(keys)), "X-WP-TotalPages": str(total_pages)})


async def item(req: Request):
    if not _auth_ok(req):
        return _err(401, "rest_not_logged_in", "You are not currently logged in.")
    k = (_type_of(req), int(req.path_params["id"]))
    if k not in STATE["items"]:
        return _err(404, "rest_post_invalid_id", "Invalid post ID.")
    if req.method == "POST":
        f = STATE["faults"]
        if f.get("auth_revoked"):
            STATE["password"] = "revoked-password-xxxxxxxx"
            return _err(401, "incorrect_password", "The provided password is an invalid application password.")
        if f.get("forbid_write"):
            return _err(403, "rest_cannot_edit", "Sorry, you are not allowed to edit this post.")
        body = await req.json()
        STATE["writes"].append({"key": k, "body": body})
        if not f.get("ignore_write"):
            it = STATE["items"][k]
            if "title" in body:
                it["title"] = body["title"]
            if "content" in body:
                it["content"] = body["content"]
            if "aioseo_meta_data" in body:
                it["seo"].update({kk: v for kk, v in body["aioseo_meta_data"].items() if kk in ("title", "description")})
            if "status" in body:
                it["status"] = body["status"]
            STATE["modified"][k] = STATE["modified"][k] + timedelta(minutes=5)
        if f.get("timeout_after_save"):
            await asyncio.sleep(f["timeout_after_save"])
        return JSONResponse(_obj(k, True))
    return JSONResponse(_obj(k, req.query_params.get("context") == "edit"))


async def media_list(req: Request):
    ids = [int(x) for x in (req.query_params.get("include") or "").split(",") if x]
    return JSONResponse([{"id": i, "source_url": STATE["media"][i]["source_url"], "alt_text": STATE["media"][i]["alt_text"]}
                         for i in ids if i in STATE["media"]])


async def media_item(req: Request):
    if not _auth_ok(req):
        return _err(401, "rest_not_logged_in", "You are not currently logged in.")
    mid = int(req.path_params["id"])
    if req.method == "POST":
        body = await req.json()
        STATE["writes"].append({"media": mid, "body": body})
        if not STATE["faults"].get("ignore_write"):
            STATE["media"][mid]["alt_text"] = body.get("alt_text", "")
    return JSONResponse({"id": mid, "alt_text": STATE["media"][mid]["alt_text"], "source_url": STATE["media"][mid]["source_url"]})


async def terms(req: Request):
    names = {3: "Guides", 7: "Heat pumps"}
    ids = [int(x) for x in (req.query_params.get("include") or "").split(",") if x]
    return JSONResponse([{"id": i, "name": names[i]} for i in ids if i in names])


def _companion_item(k) -> dict:
    it = STATE["items"][k]
    return {"id": k[1], "plugin": STATE["plugin"], "title": it["seo"].get("title", ""), "description": it["seo"].get("description", ""),
            "canonical": it["seo"].get("canonical", ""), "robots": {"noindex": False, "nofollow": False}}


async def companion_status(req: Request):
    if not STATE["companion"]:
        return _err(404, "rest_no_route", "No route was found matching the URL and request method.")
    if not _auth_ok(req):
        return _err(401, "rest_not_logged_in", "You are not currently logged in.")
    out = {"version": STATE["companion_version"], "seo_plugin": STATE["plugin"],
           "writable": ["title", "description", "canonical", "robots"] if STATE["plugin"] in ("yoast", "rankmath", "aioseo") else []}
    if STATE["companion_version"] >= "1.1":
        out["features"] = ["seo", "elementor"]
        out["elementor"] = {"active": STATE["el_active"], "version": "4.4.3" if STATE["el_active"] else None,
                            "supported": STATE["el_active"], "widgets": ["heading", "text-editor", "icon-list"]}
    return JSONResponse(out)


async def companion_batch(req: Request):
    if not (STATE["companion"] and _auth_ok(req)):
        return _err(401, "rest_not_logged_in", "You are not currently logged in.")
    ids = [int(x) for x in (req.query_params.get("ids") or "").split(",") if x]
    return JSONResponse({"items": [_companion_item(k) for k in STATE["items"] if k[1] in ids]})


async def companion_one(req: Request):
    if not (STATE["companion"] and _auth_ok(req)):
        return _err(401, "rest_not_logged_in", "You are not currently logged in.")
    k = ("page" if req.path_params["kind"] == "pages" else "post", int(req.path_params["id"]))
    if req.method == "POST":
        body = await req.json()
        STATE["writes"].append({"companion": k, "body": body})
        if not STATE["faults"].get("ignore_write"):
            STATE["items"][k]["seo"].update({kk: v for kk, v in body.items() if kk in ("title", "description", "canonical")})
    return JSONResponse(_companion_item(k))


async def public(req: Request):
    path = req.path_params["path"].strip("/")
    for k, it in STATE["items"].items():
        if _link(k).rstrip("/").endswith("/" + path) and it["status"] == "publish":
            desc = it["seo"].get("description")
            alt = STATE["media"].get(it["featured_media"], {}).get("alt_text") if it["featured_media"] else None
            img = f'<img src="{STATE["base"]}/uploads/featured.jpg" alt="{html.escape(alt or "", quote=True)}" width="5" height="5">' if it["featured_media"] else ""
            # faults: "frozen_public" = the public page keeps showing the original content (e.g. a page cache);
            # "elementor" = the page is built with Elementor, which renders its own stored copy, not post content
            content = _items()[k]["content"] if STATE["faults"].get("frozen_public") or STATE["faults"].get("elementor") else it["content"]
            if STATE["faults"].get("elementor") or k in STATE.get("el", {}):
                content = f'<div data-elementor-type="wp-page" data-elementor-id="{k[1]}" class="elementor elementor-{k[1]}">{content}</div>'
            body = content.replace('src="/uploads/', f'src="{STATE["base"]}/uploads/')
            return HTMLResponse(f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
                                f'<title>{html.escape(_rendered_title(it))}</title>'
                                + (f'<meta name="description" content="{html.escape(desc, quote=True)}">' if desc else "")
                                + f'<link rel="canonical" href="{_link(k)}"></head><body><header>Example</header><main>{img}'
                                f'<h1>{html.escape(it["title"])}</h1>{body}</main></body></html>')
    return Response("Not found", status_code=404)


async def _el(action: str, req: Request):
    from tests import fake_elementor

    if not (STATE["companion"] and STATE["companion_version"] >= "1.1"):
        return _err(404, "rest_no_route", "No route was found matching the URL and request method.")
    if not _auth_ok(req):
        return _err(401, "rest_not_logged_in", "You are not currently logged in.")
    k = ("page" if req.path_params["kind"] == "pages" else "post", int(req.path_params["id"]))
    body = await req.json() if req.method == "POST" else {}
    status, out = fake_elementor.handle(STATE, action, k, body, req.query_params.get("raw") == "1")
    if action != "read" and status == 200 and STATE["faults"].get("el_timeout_after_save"):
        await asyncio.sleep(STATE["faults"]["el_timeout_after_save"])
    return JSONResponse(out, status_code=status)


async def el_read(req: Request):
    return await _el("read", req)


async def el_patch(req: Request):
    return await _el("patch", req)


async def el_restore(req: Request):
    return await _el("restore", req)


app = Starlette(routes=[
    Route("/wp-json/", root), Route("/wp-json/wp/v2/users/me", me),
    Route("/wp-json/wp/v2/media", media_list), Route("/wp-json/wp/v2/media/{id:int}", media_item, methods=["GET", "POST"]),
    Route("/wp-json/wp/v2/categories", terms), Route("/wp-json/wp/v2/tags", terms),
    Route("/wp-json/wp/v2/{kind:str}", collection, methods=["GET", "POST"]), Route("/wp-json/wp/v2/{kind:str}/{id:int}", item, methods=["GET", "POST"]),
    Route("/wp-json/qrm-seo/v1/status", companion_status), Route("/wp-json/qrm-seo/v1/seo", companion_batch),
    Route("/wp-json/qrm-seo/v1/seo/{kind:str}/{id:int}", companion_one, methods=["GET", "POST"]),
    Route("/wp-json/qrm-seo/v1/elementor/{kind:str}/{id:int}", el_read),
    Route("/wp-json/qrm-seo/v1/elementor/{kind:str}/{id:int}/patch", el_patch, methods=["POST"]),
    Route("/wp-json/qrm-seo/v1/elementor/{kind:str}/{id:int}/restore", el_restore, methods=["POST"]),
    Route("/{path:path}", public),
])


def snapshot() -> dict:
    return copy.deepcopy({"items": STATE["items"], "media": STATE["media"]})


def dump() -> str:
    return json.dumps({str(k): v for k, v in STATE["items"].items()}, indent=1)
