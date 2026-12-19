"""Integrations → WordPress connector: root-level and sub-directory installs, Basic authentication, where an HTTP 401 comes from,
and no credential leaks. Mocked HTTP only; no live website is contacted."""
from __future__ import annotations

import asyncio
import base64
import json
import logging

import httpx
import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import PluginConnection
from app.plugins import base as plugin_base
from app.wordpress.client import WpClient, WPError
from app.wordpress.sync import _root

USER = "editor"
PW = "abcd EFGH 1234 ijkl MNOP 5678"  # Application Passwords are shown with spaces
BASIC = "Basic " + base64.b64encode(f"{USER}:{PW}".encode()).decode()
SECRETS = (PW, PW.replace(" ", ""), BASIC, BASIC.split()[1])


@pytest.fixture
def wp_http(monkeypatch):
    state = {"requests": [], "handler": None}

    def handler(req: httpx.Request):
        state["requests"].append(req)
        return state["handler"](req)

    monkeypatch.setattr(plugin_base, "make_client", lambda timeout=20.0: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout))
    return state


def _user(client, email):
    r = client.post("/api/auth/register", json={"email": email, "password": "correct horse battery"})
    if r.status_code != 201:
        r = client.post("/api/auth/login", json={"email": email, "password": "correct horse battery"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _install(prefix: str, name: str):
    """One WordPress install mounted at ``prefix`` ('' for the domain root)."""
    def handle(req: httpx.Request):
        path = req.url.path
        if path == f"{prefix}/wp-json/":
            assert "authorization" not in req.headers  # the REST index is read without a login
            return httpx.Response(200, json={"name": name, "namespaces": ["wp/v2"], "authentication": {"application-passwords": {}}})
        if path == f"{prefix}/wp-json/wp/v2/users/me":
            if req.headers.get("authorization") != BASIC:
                return httpx.Response(401, json={"code": "incorrect_password", "message": "The provided password is an invalid application password."})
            return httpx.Response(200, json={"id": 3, "name": "Site Editor"})
        if path in (f"{prefix}/wp-json/wp/v2/pages", f"{prefix}/wp-json/wp/v2/posts"):
            assert req.headers.get("authorization") == BASIC
            return httpx.Response(200, headers={"x-wp-total": "7"}, json=[{"link": f"https://site.test{prefix}/a", "title": {"rendered": "A"}, "status": "publish"}])
        return None
    return handle


def _connect(client, h, site_url):
    r = client.put("/api/plugins/wordpress", headers=h, json={"credentials": {"site_url": site_url, "username": USER, "app_password": PW}})
    assert r.status_code == 200, r.text
    return r


def _no_leaks(*texts):
    for t in texts:
        for s in SECRETS:
            assert s not in t


@pytest.mark.parametrize("site_url,prefix", [("https://site.test", ""), ("https://site.test/", ""), ("https://site.test/imc", "/imc"),
                                             ("https://site.test/imc/", "/imc"), ("site.test/imc/wp-admin/", "/imc")])
def test_connector_keeps_root_and_subdirectory_paths(client, wp_http, caplog, site_url, prefix):
    h = _user(client, f"wpconn-{prefix.strip('/') or 'root'}-{len(site_url)}@example.com")
    inst = _install(prefix, "Integrative Medical Center" if prefix else "Root Site")
    wp_http["handler"] = lambda req: inst(req) or httpx.Response(404, json={"code": "rest_no_route"})
    caplog.set_level(logging.DEBUG)
    _connect(client, h, site_url)
    t = client.post("/api/plugins/wordpress/test", headers=h).json()
    assert t["ok"], t
    assert ("Integrative Medical Center" if prefix else "Root Site") in t["message"] and f"https://site.test{prefix}" in t["message"]
    paths = [r.url.path for r in wp_http["requests"]]
    assert paths == [f"{prefix}/wp-json/", f"{prefix}/wp-json/wp/v2/users/me"]
    me = wp_http["requests"][1]
    assert me.headers["authorization"] == BASIC and me.url.params["context"] == "edit"
    imp = client.post("/api/plugins/wordpress/import", headers=h).json()
    assert imp["ok"] and imp["plugin"]["last_import"]["inventory"]["pages"]["total"] == 7
    assert [r.url.path for r in wp_http["requests"][2:]] == [f"{prefix}/wp-json/wp/v2/pages", f"{prefix}/wp-json/wp/v2/posts"]
    with session_scope() as db:
        stored = db.scalar(select(PluginConnection.encrypted_credentials).where(PluginConnection.plugin == "wordpress"))
    _no_leaks(json.dumps(t), json.dumps(imp), caplog.text, stored or "")


def test_subdirectory_credentials_are_not_sent_to_the_root_install(client, wp_http):
    """The reported failure: the domain root runs a different WordPress that does not know this user."""
    h = _user(client, "wpconn-two-installs@example.com")
    imc = _install("/imc", "Integrative Medical Center")

    def handler(req):
        if req.url.path.startswith("/imc/"):
            return imc(req)
        if req.url.path == "/wp-json/":
            return httpx.Response(200, json={"name": "Root Marketing Site", "namespaces": ["wp/v2"]})
        return httpx.Response(401, json={"code": "invalid_username", "message": "Unknown username."})

    wp_http["handler"] = handler
    _connect(client, h, "https://site.test/imc")
    t = client.post("/api/plugins/wordpress/test", headers=h).json()
    assert t["ok"] and "Integrative Medical Center" in t["message"]
    assert all(r.url.path.startswith("/imc/") for r in wp_http["requests"])


@pytest.mark.parametrize("code,expect", [
    ("rest_not_logged_in", "Authorization header probably did not reach WordPress"),
    ("invalid_username", "does not know this username"),
    ("incorrect_password", "rejected the Application Password"),
    (None, "rejected the username or Application Password"),
])
def test_401_says_where_it_came_from(client, wp_http, code, expect):
    h = _user(client, f"wpconn-401-{code}@example.com")

    def handler(req):
        if req.url.path == "/imc/wp-json/":
            return httpx.Response(200, json={"name": "IMC", "namespaces": ["wp/v2"]})
        return httpx.Response(401, json={"code": code, "message": f"echo {PW}"} if code else {})

    wp_http["handler"] = handler
    _connect(client, h, "https://site.test/imc")
    t = client.post("/api/plugins/wordpress/test", headers=h).json()
    assert t["ok"] is False and t["plugin"]["status"] == "error"
    # api/plugins.py redacts every stored credential field from errors, the site address included (shared by all integrations)
    assert expect in t["message"] and "https://site.test/imc" not in t["message"]
    _no_leaks(json.dumps(t))


@pytest.mark.parametrize("status", [401, 403])
def test_refusal_of_the_unauthenticated_index_is_not_called_a_credentials_problem(client, wp_http, status):
    h = _user(client, f"wpconn-index-{status}@example.com")
    wp_http["handler"] = lambda req: httpx.Response(status, json={"code": "forbidden"})
    _connect(client, h, "https://site.test/imc")
    t = client.post("/api/plugins/wordpress/test", headers=h).json()
    assert t["ok"] is False and "before any login was sent" in t["message"] and "not a problem with the username" in t["message"]
    assert len(wp_http["requests"]) == 1 and "authorization" not in wp_http["requests"][0].headers


def test_redirect_is_reported_and_not_followed(client, wp_http):
    h = _user(client, "wpconn-redirect@example.com")
    wp_http["handler"] = lambda req: httpx.Response(301, headers={"location": "https://other.test/wp-json/"})
    _connect(client, h, "https://site.test/imc")
    t = client.post("/api/plugins/wordpress/test", headers=h).json()
    assert t["ok"] is False and "redirected" in t["message"]
    assert {r.url.host for r in wp_http["requests"]} == {"site.test"}  # nothing, and no credentials, went to the other host
    assert all("authorization" not in r.headers for r in wp_http["requests"])


def test_rest_route_fallback_keeps_the_subdirectory(client, wp_http):
    h = _user(client, "wpconn-restroute@example.com")

    def handler(req):
        if req.url.path == "/imc/" and req.url.params.get("rest_route") == "/":
            return httpx.Response(200, json={"name": "IMC", "namespaces": ["wp/v2"]})
        if req.url.path == "/imc/" and req.url.params.get("rest_route") == "/wp/v2/users/me":
            assert req.headers["authorization"] == BASIC
            return httpx.Response(200, json={"name": "Site Editor"})
        return httpx.Response(404, json={"code": "rest_no_route"})

    wp_http["handler"] = handler
    _connect(client, h, "https://site.test/imc")
    t = client.post("/api/plugins/wordpress/test", headers=h).json()
    assert t["ok"], t


def test_invalid_site_address_is_a_clear_error(client, wp_http):
    h = _user(client, "wpconn-badaddr@example.com")
    wp_http["handler"] = lambda req: httpx.Response(200, json={})
    client.put("/api/plugins/wordpress", headers=h, json={"credentials": {"site_url": "https://user:pw@site.test/imc", "username": USER, "app_password": PW}})
    t = client.post("/api/plugins/wordpress/test", headers=h).json()
    assert t["ok"] is False and "username or password in the site address" in t["message"] and not wp_http["requests"]


# ----------------------------------------------------------------------------- the shared client used by WordPress Automation
def test_automation_client_401_messages_and_index_refusal(wp_http):
    c = WpClient("https://site.test/imc", USER, PW, retry_wait=0)
    assert c.url("/wp/v2/users/me") == "https://site.test/imc/wp-json/wp/v2/users/me"
    wp_http["handler"] = lambda req: httpx.Response(401, json={"code": "rest_not_logged_in", "message": "You are not currently logged in."})
    with pytest.raises(WPError) as e:
        asyncio.run(c.get_json("/wp/v2/users/me"))
    assert e.value.kind == "auth" and e.value.code == "rest_not_logged_in" and "Authorization header" in str(e.value)
    assert "WordPress at https://site.test/imc " in str(e.value)  # names the install that answered, never the credentials
    assert wp_http["requests"][-1].headers["authorization"] == BASIC
    with pytest.raises(WPError) as e:
        asyncio.run(_root(c))
    assert e.value.kind == "blocked" and e.value.status == 401 and "before any login was sent" in str(e.value)
    assert "https://site.test/imc/wp-json/" in str(e.value)
    _no_leaks(str(e.value))
