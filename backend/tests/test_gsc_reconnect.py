"""Search Console OAuth recovery: a refused refresh token (invalid_grant) is reported as such, a client mismatch is not mistaken
for revocation, another Google grant of the same account that covers Search Console is reused, reconnecting replaces the tokens
without touching data or the selected property, and repeated syncs never duplicate rows. All HTTP is mocked: no Google call."""
from __future__ import annotations

import asyncio
import json
import time
from datetime import date, timedelta
from urllib.parse import parse_qs, unquote

import httpx
import pytest

from tests.conftest import wait_for_job

WEBMASTERS = "https://www.googleapis.com/auth/webmasters.readonly"
ANALYTICS = "https://www.googleapis.com/auth/analytics.readonly"


_REAL_CLIENT = httpx.AsyncClient


def _mock(monkeypatch, handler):
    real = _REAL_CLIENT  # not the current attribute: a second _mock must replace the first, not wrap it

    def factory(*a, **k):
        k["transport"] = httpx.MockTransport(handler)
        return real(*a, **k)
    monkeypatch.setattr(httpx, "AsyncClient", factory)


def _set(key: str, value: dict) -> None:
    from app.db import session_scope
    from app.services.settings_store import set_private
    with session_scope() as db:
        set_private(db, key, value)


def _get(key: str) -> dict:
    from app.db import session_scope
    from app.services.settings_store import get_private
    with session_scope() as db:
        return get_private(db, key)


@pytest.fixture()
def google(client, auth):
    """A Google OAuth client in Settings and clean Search Console / Analytics token records for the test account."""
    client.put("/api/settings", headers=auth, json={"gsc": {"client_id": "cid.apps.googleusercontent.com", "client_secret": "s3cret"}})
    uid = client.get("/api/auth/me", headers=auth).json()["id"]
    yield uid
    _set(f"gsc_tokens:{uid}", {})
    _set(f"ga4_tokens:{uid}", {})


def _expired(refresh: str, scope: str = WEBMASTERS, **extra) -> dict:
    return {"refresh_token": refresh, "access_token": "", "expires_at": time.time() - 10, "scope": scope, **extra}


class Google:
    """Fake token endpoint and Search Console API. ``refused`` refresh tokens get invalid_grant."""

    def __init__(self, refused=(), error="invalid_grant", days=(), props=("sc-domain:example.test",)):
        self.refused, self.error, self.days, self.props, self.calls = set(refused), error, list(days), props, []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.calls.append((req.method, str(req.url)))
        if req.url.host == "oauth2.googleapis.com":
            form = parse_qs(req.content.decode())
            if form.get("grant_type") == ["refresh_token"]:
                if form["refresh_token"][0] in self.refused:
                    return httpx.Response(400, json={"error": self.error})
                return httpx.Response(200, json={"access_token": f"at-{form['refresh_token'][0]}", "expires_in": 3600, "scope": WEBMASTERS})
            return httpx.Response(200, json={"access_token": "at-new", "refresh_token": "rt-new", "expires_in": 3600, "scope": WEBMASTERS,
                                             "refresh_token_expires_in": 604799})
        if req.url.path.endswith("/sites"):
            return httpx.Response(200, json={"siteEntry": [{"siteUrl": p, "permissionLevel": "siteOwner"} for p in self.props]})
        if "searchAnalytics" in req.url.path:
            body = json.loads(req.content)
            if body.get("startRow"):
                return httpx.Response(200, json={"rows": []})
            dims = body["dimensions"]
            prop = unquote(req.url.path.split("/sites/")[1].split("/searchAnalytics")[0])
            rows = []
            for d in self.days:
                vals = {"date": d, "query": "q one", "page": f"{self.base}/p", "country": "usa", "device": "DESKTOP", "searchAppearance": "WEBLITE"}
                rows.append({"keys": [vals[x] for x in dims], "clicks": 1, "impressions": 10, "position": 5.0, "_prop": prop})
            return httpx.Response(200, json={"rows": rows})
        return httpx.Response(404)


def test_invalid_grant_is_reported_as_revoked_and_keeps_data_and_property(client, auth, google, crawled, monkeypatch):
    from app.db import session_scope
    from app.integrations import gsc
    from app.models import GscRow

    uid, sid = google, crawled["site"]["id"]
    client.patch(f"/api/sites/{sid}", headers=auth, json={"gsc_property": "sc-domain:example.test"})
    with session_scope() as db:
        db.add(GscRow(site_id=sid, dataset="query_page", day=date(2026, 9, 8), query="kept", page=crawled["base"] + "/", clicks=1, impressions=5, source="api"))
    _set(f"gsc_tokens:{uid}", _expired("rt-dead", refresh_token_expires_in=604799))
    _mock(monkeypatch, Google(refused={"rt-dead"}))
    r = client.get("/api/gsc/properties", headers=auth)
    assert r.status_code >= 400 and "7 days" in r.text and "Testing mode" in r.text
    st = client.get("/api/gsc/status", headers=auth).json()
    assert st["state"] == "revoked" and st["connected"] is False and st["revoked_reason"] == "invalid_grant" and st["client_configured"]
    assert "refresh_token" not in json.dumps(st) and "rt-dead" not in json.dumps(st)  # never a token in the response
    assert client.post(f"/api/sites/{sid}/gsc/sync", headers=auth, json={"days": 7}).status_code == 400
    # nothing lost: rows and the selected property stay
    with session_scope() as db:
        assert db.query(GscRow).filter(GscRow.site_id == sid, GscRow.query == "kept").count() == 1
        db.query(GscRow).filter(GscRow.site_id == sid, GscRow.query == "kept").delete()
    assert client.get(f"/api/sites/{sid}", headers=auth).json()["gsc_property"] == "sc-domain:example.test"
    assert _get(f"gsc_tokens:{uid}")["refresh_token"] == "rt-dead"  # the record is marked, not deleted
    assert gsc.is_connected  # noqa: B018 - module import check


def test_client_mismatch_is_not_mistaken_for_revocation(client, auth, google, monkeypatch):
    uid = google
    _set(f"gsc_tokens:{uid}", _expired("rt-ok"))
    _mock(monkeypatch, Google(refused={"rt-ok"}, error="unauthorized_client"))
    r = client.get("/api/gsc/properties", headers=auth)
    assert r.status_code >= 400 and "client ID and secret" in r.text
    assert not _get(f"gsc_tokens:{uid}").get("revoked")  # fixing the client in Settings is enough; no reconnect forced
    assert client.get("/api/gsc/status", headers=auth).json()["state"] == "connected"


def test_another_google_grant_of_the_account_that_covers_search_console_is_used(client, auth, google, monkeypatch):
    uid = google
    _set(f"gsc_tokens:{uid}", {**_expired("rt-dead"), "revoked": True, "revoked_at": time.time()})
    _set(f"ga4_tokens:{uid}", _expired("rt-ga4", scope=f"{WEBMASTERS} {ANALYTICS}", connected_at=time.time() - 3600, refresh_token_expires_in=604799))
    g = Google(refused={"rt-dead"})
    _mock(monkeypatch, g)
    st = client.get("/api/gsc/status", headers=auth).json()
    assert st["state"] == "connected" and st["via"] == "google_analytics" and st["time_limited"] and st["grant_expires_at"]
    props = client.get("/api/gsc/properties", headers=auth).json()
    assert props == [{"property": "sc-domain:example.test", "permission": "siteOwner"}]
    assert not any("rt-dead" in u for _m, u in g.calls)  # the refused token is not retried
    # an Analytics grant without the Search Console scope is never used for Search Console
    _set(f"ga4_tokens:{uid}", _expired("rt-ga4", scope=ANALYTICS))
    assert client.get("/api/gsc/status", headers=auth).json()["state"] == "revoked"


def test_reconnect_replaces_tokens_without_reusing_the_refused_one(client, auth, google, crawled, monkeypatch):
    from app.integrations import gsc

    uid, sid = google, crawled["site"]["id"]
    client.patch(f"/api/sites/{sid}", headers=auth, json={"gsc_property": "sc-domain:example.test"})
    _set(f"gsc_tokens:{uid}", {**_expired("rt-dead"), "revoked": True})
    _set(f"ga4_tokens:{uid}", {"refresh_token": "rt-ga4-untouched", "scope": ANALYTICS})

    def no_refresh_token(req):  # Google omits the refresh token on this re-consent
        return httpx.Response(200, json={"access_token": "at-x", "expires_in": 3600, "scope": WEBMASTERS})
    _mock(monkeypatch, no_refresh_token)
    r = client.post("/api/gsc/exchange", headers=auth, json={"code": "c", "state": gsc.issue_state(uid)})
    assert r.status_code == 200
    assert "refresh_token" not in _get(f"gsc_tokens:{uid}")  # the refused token was not carried over
    _mock(monkeypatch, Google())
    r = client.post("/api/gsc/exchange", headers=auth, json={"code": "c2", "state": gsc.issue_state(uid)})
    tok = _get(f"gsc_tokens:{uid}")
    assert r.status_code == 200 and tok["refresh_token"] == "rt-new" and not tok.get("revoked") and tok["refresh_expires_at"] > time.time()
    st = client.get("/api/gsc/status", headers=auth).json()
    assert st["state"] == "connected" and st["via"] == "search_console" and st["time_limited"]
    assert _get(f"ga4_tokens:{uid}") == {"refresh_token": "rt-ga4-untouched", "scope": ANALYTICS}  # other connection untouched
    assert client.get(f"/api/sites/{sid}", headers=auth).json()["gsc_property"] == "sc-domain:example.test"


def test_repeated_syncs_never_duplicate_and_projects_stay_isolated(client, auth, google, crawled, fixture_site, monkeypatch):
    from app.db import session_scope
    from app.models import GscRow

    uid, sid = google, crawled["site"]["id"]
    other = client.post("/api/sites", headers=auth, json={"name": "Other project", "url": "https://other.example/"}).json()
    client.patch(f"/api/sites/{sid}", headers=auth, json={"gsc_property": "sc-domain:example.test"})
    client.patch(f"/api/sites/{other['id']}", headers=auth, json={"gsc_property": "https://other.example/"})
    _set(f"gsc_tokens:{uid}", _expired("rt-ok"))
    end = date.today() - timedelta(days=2)
    days = [(end - timedelta(days=i)).isoformat() for i in range(3)]
    old_day = end - timedelta(days=200)  # outside the sync window: never touched
    with session_scope() as db:
        db.add(GscRow(site_id=sid, dataset="query_page", day=old_day, query="history", page=crawled["base"] + "/", clicks=2, impressions=9, source="api"))
        db.add(GscRow(site_id=sid, dataset="query_page", day=end - timedelta(days=5), query="not returned", page=crawled["base"] + "/", clicks=1, impressions=3, source="api"))
        db.add(GscRow(site_id=sid, dataset="query_page", day=end, query="from csv", page=crawled["base"] + "/", clicks=1, impressions=3, source="csv"))
        db.add(GscRow(site_id=other["id"], dataset="query_page", day=end, query="other project", page="https://other.example/x", clicks=4, impressions=40, source="api"))
    g = Google(days=days)
    g.base = crawled["base"]
    _mock(monkeypatch, g)
    try:
        for _ in range(2):
            job = wait_for_job(client, auth, client.post(f"/api/sites/{sid}/gsc/sync", headers=auth, json={"days": 30}).json()["job_id"])
            assert job["status"] == "completed", job
            assert job["result"]["rows"]["query_page"] == 3
        with session_scope() as db:
            q = db.query(GscRow).filter(GscRow.site_id == sid)
            assert q.filter(GscRow.dataset == "query_page", GscRow.source == "api", GscRow.query == "q one").count() == 3  # one per day, not 6
            assert q.filter(GscRow.query == "history").count() == 1 and q.filter(GscRow.query == "not returned").count() == 1
            assert q.filter(GscRow.query == "from csv").count() == 1  # imported data is never touched by a sync
            assert db.query(GscRow).filter(GscRow.site_id == other["id"]).count() == 1  # the other project's data is isolated
        assert client.get(f"/api/sites/{other['id']}", headers=auth).json()["gsc_property"] == "https://other.example/"
        assert all("searchAnalytics" not in u or "example.test" in unquote(u) for _m, u in g.calls)  # only this project's property was queried
    finally:
        with session_scope() as db:
            db.query(GscRow).filter(GscRow.site_id == sid).delete()
        client.delete(f"/api/sites/{other['id']}", headers=auth)


def test_status_never_contains_tokens(client, auth, google):
    _set(f"gsc_tokens:{google}", {"refresh_token": "rt-secret", "access_token": "at-secret", "expires_at": time.time() + 600, "scope": WEBMASTERS})
    body = json.dumps(client.get("/api/gsc/status", headers=auth).json())
    assert "secret" not in body and "s3cret" not in body
    assert asyncio.iscoroutinefunction(__import__("app.integrations.gsc", fromlist=["x"]).list_properties)
