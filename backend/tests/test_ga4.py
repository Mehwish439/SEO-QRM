"""Google Analytics 4: OAuth on the shared Google client, encrypted tokens, property listing and access check, sync without
duplicates, honest reporting (no user totals that GA4 did not give, no 0 for missing key events), token refresh and revocation,
account isolation, and Search Console left untouched. Every Google endpoint is mocked; nothing reaches the network."""
from __future__ import annotations

import json
import time
from datetime import date, timedelta

import httpx
import pytest

from app.db import session_scope
from app.models import Ga4Row, Setting
from tests.conftest import wait_for_job
from tests.test_qrm import new_user

SECRET = "ga4-test-client-secret-value"
ACCESS, REFRESH = "ya29.ga4-access-token-private", "1//ga4-refresh-token-private"
PID, OTHER_PID = "123456789", "999999999"
LANDING = [("/ppc-management/", "Organic Search", 5, 1), ("/ppc-management/", "Direct", 2, 2), ("/contact", "Organic Search", 3, 3),
           ("(not set)", "Direct", 1, 0)]


# What the GA4 Data API schema allows in these reports (api-schema): core traffic metrics with these dimensions.
CORE_METRICS = {"totalUsers", "activeUsers", "newUsers", "sessions", "engagedSessions", "userEngagementDuration", "screenPageViews", "keyEvents"}
CORE_DIMS = {"date", "landingPage", "sessionDefaultChannelGroup", "deviceCategory", "country"}
# checkCompatibility answers with every incompatible metric of the property, not only the requested ones
PROPERTY_WIDE_INCOMPATIBLE = ["advertiserAdClicks", "advertiserAdCost", "cohortActiveUsers", "itemRevenue", "organicGoogleSearchClicks", "returnOnAdSpend"]


class FakeGoogle:
    """Answers the OAuth, Admin API and Data API requests the integration makes. runReport refuses anything outside the core
    metric/dimension set with 400 INVALID_ARGUMENT, as GA4 does for incompatible requests."""

    def __init__(self) -> None:
        self.refresh = "ok"  # ok | invalid_grant
        self.key_events = ["generate_lead"]
        self.calls: list[str] = []
        self.incompatible: list[str] = []  # requested metrics that checkCompatibility reports as incompatible
        self.refuse: set[str] = set()  # metrics runReport refuses although checkCompatibility did not say so
        self.refuse_unnamed = False  # refuse optional metrics without naming them in the error
        self.fail_dims: tuple | None = None  # dimensions whose report fails with a server error
        self.forbid_reports = False
        self.empty = False
        self.reports: list[tuple[tuple, tuple]] = []  # (dimensions, metrics) of every runReport

    def __call__(self, req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        self.calls.append(url)
        if req.headers.get("Authorization", "").startswith("Bearer ") and req.headers["Authorization"] != f"Bearer {ACCESS}" \
                and "oauth2" not in url:
            return httpx.Response(401, json={"error": {"code": 401, "status": "UNAUTHENTICATED"}})
        if "oauth2.googleapis.com/token" in url:
            form = dict(x.split("=", 1) for x in req.content.decode().split("&"))
            if form.get("grant_type") == "authorization_code":
                return httpx.Response(200, json={"access_token": ACCESS, "refresh_token": REFRESH, "expires_in": 3600,
                                                 "scope": "https://www.googleapis.com/auth/analytics.readonly "
                                                          "https://www.googleapis.com/auth/webmasters.readonly"})
            if self.refresh == "invalid_grant":
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "Token has been expired or revoked."})
            return httpx.Response(200, json={"access_token": ACCESS, "expires_in": 3600})
        if url.endswith("/v1beta/accountSummaries?pageSize=200"):
            return httpx.Response(200, json={"accountSummaries": [{"displayName": "Acme account", "propertySummaries": [
                {"property": f"properties/{PID}", "displayName": "Acme website", "propertyType": "PROPERTY_TYPE_ORDINARY"}]}]})
        if f"properties/{OTHER_PID}" in url:
            return httpx.Response(403, json={"error": {"code": 403, "status": "PERMISSION_DENIED", "message": "User does not have sufficient permissions"}})
        if url.endswith(f"/v1beta/properties/{PID}"):
            return httpx.Response(200, json={"displayName": "Acme website", "timeZone": "America/Chicago", "currencyCode": "USD"})
        if "/keyEvents" in url:
            return httpx.Response(200, json={"keyEvents": [{"eventName": e} for e in self.key_events]})
        if url.endswith(":checkCompatibility"):
            return httpx.Response(200, json={"metricCompatibilities": [{"metricMetadata": {"apiName": m}, "compatibility": "INCOMPATIBLE"}
                                                                       for m in PROPERTY_WIDE_INCOMPATIBLE + self.incompatible]})
        if url.endswith(":runReport"):
            body = json.loads(req.content)
            dims, metrics = tuple(d["name"] for d in body["dimensions"]), tuple(m["name"] for m in body["metrics"])
            self.reports.append((dims, metrics))
            if self.forbid_reports:
                return httpx.Response(403, json={"error": {"code": 403, "status": "PERMISSION_DENIED", "message": "User does not have sufficient permissions"}})
            if self.fail_dims is not None and tuple(d for d in dims if d != "date") == self.fail_dims:
                return httpx.Response(500, json={"error": {"code": 500, "status": "INTERNAL", "message": "Internal error"}})
            bad = [m for m in metrics if m not in CORE_METRICS or m in self.incompatible or m in self.refuse] + [d for d in dims if d not in CORE_DIMS]
            if self.refuse_unnamed and any(m != "sessions" for m in metrics):
                bad = bad or ["?"]
            if bad:
                msg = ("Please remove " + ", ".join(b for b in bad if b != "?") + " to make the request compatible.") if not self.refuse_unnamed else "The request's dimensions & metrics are incompatible."
                return httpx.Response(400, json={"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": msg}})
            out = self.report(body)
            if self.empty:
                out.update(rows=[], rowCount=0)
            return httpx.Response(200, json=out)
        return httpx.Response(404, json={"error": {"code": 404, "status": "NOT_FOUND"}})

    @staticmethod
    def report(body: dict) -> dict:
        dims = [d["name"] for d in body["dimensions"]]
        metrics = [m["name"] for m in body["metrics"]]
        start, end = (date.fromisoformat(body["dateRanges"][0][k]) for k in ("startDate", "endDate"))
        n = (end - start).days + 1
        days = [start + timedelta(days=i) for i in range(n)] if "date" in dims else [None]
        rest = [d for d in dims if d != "date"]
        if rest == ["landingPage", "sessionDefaultChannelGroup"]:
            combos = [((p, c), s, e) for p, c, s, e in LANDING]
        elif rest == ["sessionDefaultChannelGroup"]:
            combos = [(("Organic Search",), 8, 4), (("Direct",), 3, 2)]
        elif rest == ["deviceCategory"]:
            combos = [(("desktop",), 7, 4), (("mobile",), 4, 2)]
        elif rest == ["country"]:
            combos = [(("United States",), 11, 6)]
        else:
            combos = [((), 11, 6)]
        rows = []
        for d in days:
            mult = 1 if d else n
            for vals, sessions, engaged in combos:
                m = {"sessions": sessions * mult, "engagedSessions": engaged * mult, "userEngagementDuration": 30 * sessions * mult,
                     "screenPageViews": 2 * sessions * mult, "keyEvents": 1 * mult,
                     # users: per day ~ sessions - 1; for a whole period far fewer than the sum of days (people come back)
                     "totalUsers": (sessions - 1) if d else sessions * 3, "activeUsers": (sessions - 2) if d else sessions * 2,
                     "newUsers": 1 if d else 5}
                dv = ([d.strftime("%Y%m%d")] if d else []) + list(vals)
                rows.append({"dimensionValues": [{"value": v} for v in dv], "metricValues": [{"value": str(m[x])} for x in metrics]})
        return {"dimensionHeaders": [{"name": d} for d in dims], "metricHeaders": [{"name": m, "type": "TYPE_INTEGER"} for m in metrics],
                "rows": rows, "rowCount": len(rows)}


@pytest.fixture
def google(monkeypatch, client):
    """A Google OAuth client saved in Settings, no GOOGLE_* environment, and every Google request answered by FakeGoogle."""
    from app.integrations import keyword_data
    for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REDIRECT_URI", "GOOGLE_ANALYTICS_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(keyword_data, "dotenv_values", None)
    from app.services.settings_store import set_setting
    with session_scope() as db:  # directly: which test account is the administrator depends on test order
        set_setting(db, "gsc", {"client_id": "cid.apps.googleusercontent.com", "client_secret": SECRET})
    fake = FakeGoogle()
    real = httpx.AsyncClient

    def factory(*a, **k):
        k["transport"] = httpx.MockTransport(fake)
        return real(*a, **k)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    yield fake
    with session_scope() as db:
        row = db.get(Setting, "gsc")
        if row is not None:
            db.delete(row)


def _uid(client, h) -> int:
    return client.get("/api/auth/me", headers=h).json()["id"]


def _connect(client, h) -> None:
    from app.integrations import gsc
    url = client.get("/api/ga4/auth-url", headers=h).json()["url"]
    assert "analytics.readonly" in url
    r = client.post("/api/gsc/exchange", headers=h, json={"code": "one-time-code", "state": gsc.issue_state(_uid(client, h), "ga4")})
    assert r.status_code == 200, r.text
    assert r.json() == {"connected": True, "kind": "ga4", "analytics_granted": True}


def _site(client, h, fixture_site, name="GA4 site") -> int:
    r = client.post("/api/sites", headers=h, json={"name": name, "url": fixture_site.url + "/"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _select_and_sync(client, h, sid) -> dict:
    r = client.put(f"/api/sites/{sid}/ga4/property", headers=h, json={"property_id": PID, "account_name": "Acme account"})
    assert r.status_code == 200, r.text
    job = client.post(f"/api/sites/{sid}/ga4/sync", headers=h, json={"days": 60})
    assert job.status_code == 202, job.text
    done = wait_for_job(client, h, job.json()["job_id"])
    assert done["status"] == "completed", done
    return done


def _raw_private(key: str):
    with session_scope() as db:
        row = db.get(Setting, f"_private:{key}")
        return None if row is None else row.value


def test_oauth_reuses_google_client_and_callback_and_encrypts_tokens(client, google):
    h = new_user(client, "ga4-oauth@example.com")
    uid = _uid(client, h)
    from app.services.settings_store import get_private, set_private
    with session_scope() as db:  # an existing Search Console connection must survive adding Analytics
        set_private(db, f"gsc_tokens:{uid}", {"refresh_token": "gsc-keep", "access_token": "ya29.gsc", "expires_at": time.time() + 3000})
    st = client.get("/api/ga4/status", headers=h).json()
    assert st["enabled"] and st["client_configured"] and st["state"] == "not_connected" and st["redirect_uri"].endswith("/api/gsc/callback")
    assert SECRET not in json.dumps(st)  # the client secret is never returned

    url = client.get("/api/ga4/auth-url", headers=h).json()["url"]
    assert "scope=https%3A%2F%2Fwww.googleapis.com%2Fauth%2Fanalytics.readonly&" in url  # read-only, nothing else
    assert "analytics.edit" not in url and "analytics.manage" not in url and SECRET not in url
    assert "include_granted_scopes=true" in url and "access_type=offline" in url and "%2Fapi%2Fgsc%2Fcallback" in url

    from app.integrations import gsc
    bad = client.post("/api/gsc/exchange", headers=h, json={"code": "c", "state": gsc.issue_state(uid + 999, "ga4")})
    assert bad.status_code == 403  # a state issued to someone else is refused
    _connect(client, h)
    st = client.get("/api/ga4/status", headers=h).json()
    assert st["state"] == "connected" and st["scope_granted"] and st["search_console_scope_granted"]
    assert ACCESS not in json.dumps(st) and REFRESH not in json.dumps(st)

    raw = json.dumps(_raw_private(f"ga4_tokens:{uid}"))
    assert "_enc" in raw and REFRESH not in raw and ACCESS not in raw  # encrypted at rest
    with session_scope() as db:
        assert get_private(db, f"ga4_tokens:{uid}")["refresh_token"] == REFRESH
        assert get_private(db, f"gsc_tokens:{uid}")["refresh_token"] == "gsc-keep"  # Search Console untouched
    assert client.get("/api/gsc/status", headers=h).json()["connected"] is True
    plugin = next(p for p in client.get("/api/plugins", headers=h).json()["plugins"] if p["id"] == "google_analytics_4")
    assert plugin["plugin_status"] == "managed" and plugin["status"] == "connected"


def test_legacy_unencrypted_tokens_are_still_read(client):
    from app.services.settings_store import get_private
    with session_scope() as db:
        db.merge(Setting(key="_private:gsc_tokens:424242", value={"refresh_token": "legacy"}))
    with session_scope() as db:
        assert get_private(db, "gsc_tokens:424242") == {"refresh_token": "legacy"}


def test_properties_select_validates_access_and_sync_is_idempotent(client, google, fixture_site):
    h = new_user(client, "ga4-sync@example.com")
    _connect(client, h)
    props = client.get("/api/ga4/properties", headers=h).json()["properties"]
    assert props == [{"property_id": PID, "display_name": "Acme website", "account_name": "Acme account", "property_type": "PROPERTY_TYPE_ORDINARY"}]
    sid = _site(client, h, fixture_site)
    r = client.put(f"/api/sites/{sid}/ga4/property", headers=h, json={"property_id": OTHER_PID})
    assert r.status_code == 403 and "no access" in r.json()["detail"]
    assert client.put(f"/api/sites/{sid}/ga4/property", headers=h, json={"property_id": "G-ABC123"}).status_code == 422

    _select_and_sync(client, h, sid)
    with session_scope() as db:
        n1 = db.query(Ga4Row).filter(Ga4Row.site_id == sid).count()
    assert n1 > 0
    _select_and_sync(client, h, sid)  # same range again
    job = client.post(f"/api/sites/{sid}/ga4/sync", headers=h, json={})  # incremental
    assert wait_for_job(client, h, job.json()["job_id"])["status"] == "completed"
    with session_scope() as db:
        assert db.query(Ga4Row).filter(Ga4Row.site_id == sid).count() == n1  # no duplicates

    info = client.get(f"/api/sites/{sid}/ga4", headers=h).json()
    link = info["link"]
    assert link["property_id"] == PID and link["last_sync_status"] == "ok" and link["key_events_configured"] == ["generate_lead"]
    assert link["time_zone"] == "America/Chicago"

    rep = client.get(f"/api/sites/{sid}/ga4/report?days=28", headers=h).json()
    assert rep["available"] and rep["source"].startswith("Google Analytics 4") and rep["days"] == 28
    t = rep["totals"]
    assert t["sessions"] == 11 * 28 and t["total_users"] == 33  # GA4's own period total, not the sum of 28 daily counts
    assert t["engagement_rate"] == pytest.approx(6 / 11) and t["key_events"] == 28
    assert rep["organic"]["sessions"] == 8 * 28
    assert len(rep["trend"]) == 28 and rep["trend"][0]["organic_sessions"] == 8
    top = {p["name"]: p for p in rep["landing_pages"]}
    assert top["/ppc-management/"]["sessions"] == 7 * 28 and top["/ppc-management/"]["total_users"] is None  # split by channel: not additive

    end = date.fromisoformat(link["synced_end"])
    custom = client.get(f"/api/sites/{sid}/ga4/report?start={(end - timedelta(days=9)).isoformat()}&end={end.isoformat()}", headers=h).json()
    assert custom["totals"]["sessions"] == 110 and custom["totals"]["total_users"] is None  # never a summed user count
    assert any("User counts are not available" in n for n in custom["notes"])

    # page matching: trailing slash, query string and host do not matter
    page = client.get(f"/api/sites/{sid}/ga4/page", headers=h, params={"url": "https://www.example.org/ppc-management?utm_source=x"}).json()
    assert page["available"] and page["matched_paths"] == ["/ppc-management/"]
    assert page["organic"]["sessions"] == 5 * 28 and page["all_channels"]["sessions"] == 7 * 28
    assert page["organic"]["engagement_rate"] == pytest.approx(1 / 5) and page["previous"] is not None
    missing = client.get(f"/api/sites/{sid}/ga4/page", headers=h, params={"url": "https://x.test/nope/"}).json()
    assert missing["available"] is False and "no sessions" in missing["reason"]


def test_every_report_requests_only_core_metrics_with_compatible_dimensions(client, google, fixture_site):
    """The property-wide list of incompatible metrics (advertising, e-commerce, cohort, Search Console) must not leak into
    the import result or the reports; every runReport uses only core metrics with the documented dimensions."""
    h = new_user(client, "ga4-core@example.com")
    _connect(client, h)
    sid = _site(client, h, fixture_site)
    _select_and_sync(client, h, sid)
    expected = {("date",): {"sessions", "totalUsers", "activeUsers", "newUsers", "engagedSessions", "userEngagementDuration", "screenPageViews", "keyEvents"},
                ("date", "landingPage", "sessionDefaultChannelGroup"): None, ("date", "sessionDefaultChannelGroup"): None,
                ("date", "deviceCategory"): None, ("date", "country"): None}
    seen = {}
    for dims, metrics in google.reports:
        assert set(metrics) <= CORE_METRICS and set(dims) <= CORE_DIMS, (dims, metrics)
        assert "sessions" in metrics
        if dims and dims[0] == "date":
            seen[dims] = set(metrics)
    assert set(seen) == set(expected)
    for dims, want in expected.items():
        assert seen[dims] == (want or {"sessions", "totalUsers", "activeUsers", "engagedSessions", "userEngagementDuration", "screenPageViews", "keyEvents"})
    link = client.get(f"/api/sites/{sid}", headers=h)
    info = client.get(f"/api/sites/{sid}/ga4", headers=h).json()["link"]
    assert info["partial_message"] is None and all(r["status"] == "ok" and not r["not_supported"] for r in info["reports"].values())
    assert info["reports"]["overview"]["loaded"] == ["Sessions", "Users", "Active users", "New users", "Engaged sessions", "Engagement time", "Views", "Key events"]
    rep = client.get(f"/api/sites/{sid}/ga4/report?days=28", headers=h).json()
    text = json.dumps(rep) + json.dumps(info)
    for name in PROPERTY_WIDE_INCOMPATIBLE:
        assert name not in text
    assert not any("not supported" in n for n in rep["notes"])
    t = rep["totals"]
    assert t["avg_engagement_per_user"] == pytest.approx(30 * 11 * 28 / 22)  # engagement time ÷ GA4's active users for the period
    assert link.status_code == 200


def test_unsupported_optional_metric_falls_back_and_keeps_the_rest(client, google, fixture_site):
    google.incompatible = ["userEngagementDuration"]  # reported by checkCompatibility
    google.refuse = {"keyEvents"}  # refused only by runReport, named in the error
    h = new_user(client, "ga4-fallback@example.com")
    _connect(client, h)
    sid = _site(client, h, fixture_site)
    _select_and_sync(client, h, sid)
    info = client.get(f"/api/sites/{sid}/ga4", headers=h).json()["link"]
    ov = info["reports"]["overview"]
    assert ov["status"] == "partial" and ov["not_supported"] == ["Engagement time", "Key events"] and "Sessions" in ov["loaded"]
    assert info["partial_message"].startswith("Some optional Analytics metrics are not supported by this report.")
    rep = client.get(f"/api/sites/{sid}/ga4/report?days=7", headers=h).json()
    t = rep["totals"]
    assert t["sessions"] == 77 and t["total_users"] == 33 and t["engaged_sessions"] == 42  # supported metrics kept
    assert t["key_events"] is None and t["avg_engagement_seconds"] is None  # not supported: Not available, never 0
    notes = [n for n in rep["notes"] if "not supported" in n]
    assert notes == ["Some optional Analytics metrics are not supported by this report. Your available traffic data has still been imported."]
    assert "userEngagementDuration" not in json.dumps(rep) and "keyEvents" not in json.dumps(rep)


def test_unnamed_refusal_retries_with_required_metrics_only(client, google, fixture_site):
    google.refuse_unnamed = True
    h = new_user(client, "ga4-unnamed@example.com")
    _connect(client, h)
    sid = _site(client, h, fixture_site)
    _select_and_sync(client, h, sid)
    rep = client.get(f"/api/sites/{sid}/ga4/report?days=7", headers=h).json()
    assert rep["totals"]["sessions"] == 77 and rep["totals"]["views"] is None and rep["totals"]["total_users"] is None


def test_empty_dataset_is_no_data_not_zero(client, google, fixture_site):
    google.empty = True
    h = new_user(client, "ga4-empty@example.com")
    _connect(client, h)
    sid = _site(client, h, fixture_site)
    _select_and_sync(client, h, sid)
    info = client.get(f"/api/sites/{sid}/ga4", headers=h).json()
    assert all(r["status"] == "no_data" and r["status_text"] == "No data in this period" for r in info["link"]["reports"].values())
    assert info["has_data"] is False
    rep = client.get(f"/api/sites/{sid}/ga4/report?days=28", headers=h).json()
    assert rep["available"] is False  # nothing to show, and nothing shown as 0


def test_one_failing_report_keeps_the_others_and_says_which(client, google, fixture_site):
    google.fail_dims = ("country",)
    h = new_user(client, "ga4-partial@example.com")
    _connect(client, h)
    sid = _site(client, h, fixture_site)
    _select_and_sync(client, h, sid)
    info = client.get(f"/api/sites/{sid}/ga4", headers=h).json()["link"]
    assert info["last_sync_status"] == "partial" and info["reports"]["country"]["status"] == "error"
    assert "Countries" in info["last_error"] and info["reports"]["device"]["status"] == "ok"
    rep = client.get(f"/api/sites/{sid}/ga4/report?days=28", headers=h).json()
    assert rep["totals"]["sessions"] == 11 * 28 and rep["countries"] == []
    assert any(n.startswith("Countries could not be imported") for n in rep["notes"])


def test_permission_error_stops_the_sync_with_a_clear_message(client, google, fixture_site):
    h = new_user(client, "ga4-forbidden@example.com")
    _connect(client, h)
    sid = _site(client, h, fixture_site)
    assert client.put(f"/api/sites/{sid}/ga4/property", headers=h, json={"property_id": PID}).status_code == 200
    google.forbid_reports = True
    job = client.post(f"/api/sites/{sid}/ga4/sync", headers=h, json={})
    done = wait_for_job(client, h, job.json()["job_id"])
    assert done["status"] == "failed" and "no access to that GA4 property" in done["error"]
    info = client.get(f"/api/sites/{sid}/ga4", headers=h).json()["link"]
    assert info["last_sync_status"] == "error" and "no access" in info["last_error"]


def test_missing_key_events_are_not_shown_as_zero(client, google, fixture_site):
    google.key_events = []
    h = new_user(client, "ga4-nokeys@example.com")
    _connect(client, h)
    sid = _site(client, h, fixture_site)
    _select_and_sync(client, h, sid)
    rep = client.get(f"/api/sites/{sid}/ga4/report?days=7", headers=h).json()
    assert rep["totals"]["key_events"] is None
    assert any("No key events are marked" in n for n in rep["notes"])
    assert all(c["key_events"] is None for c in rep["channels"])


def test_automatic_events_marked_as_key_events_are_flagged(client, google, fixture_site):
    google.key_events = ["first_visit", "generate_lead"]
    h = new_user(client, "ga4-autokeys@example.com")
    _connect(client, h)
    sid = _site(client, h, fixture_site)
    _select_and_sync(client, h, sid)
    rep = client.get(f"/api/sites/{sid}/ga4/report?days=7", headers=h).json()
    assert rep["totals"]["key_events"] == 7  # still GA4's figure, not altered
    assert any(n.startswith("first_visit is marked as a key event") and "overstate" in n for n in rep["notes"])


def test_search_console_data_stays_separate(client, google, fixture_site):
    """GA4 never asks for Search Console metrics, and a GA4 sync leaves Search Console rows alone."""
    from app.models import GscRow
    h = new_user(client, "ga4-gsc-separate@example.com")
    _connect(client, h)
    sid = _site(client, h, fixture_site)
    with session_scope() as db:
        db.add(GscRow(site_id=sid, dataset="query_page", day=date(2026, 12, 1), query="q", page="https://x.test/", clicks=3, impressions=40, position=5))
    _select_and_sync(client, h, sid)
    assert not any(m.startswith("organicGoogleSearch") for _d, ms in google.reports for m in ms)
    with session_scope() as db:
        assert db.query(GscRow).filter(GscRow.site_id == sid).count() == 1
    perf = client.get(f"/api/sites/{sid}/gsc/performance", headers=h).json()
    assert perf["has_data"] is True


def test_expired_token_is_refreshed_and_revoked_access_is_reported(client, google, fixture_site):
    h = new_user(client, "ga4-refresh@example.com")
    uid = _uid(client, h)
    _connect(client, h)
    from app.services.settings_store import get_private, set_private
    with session_scope() as db:
        tok = get_private(db, f"ga4_tokens:{uid}")
        set_private(db, f"ga4_tokens:{uid}", {**tok, "access_token": "ya29.expired", "expires_at": time.time() - 10})
        set_private(db, f"gsc_tokens:{uid}", {"refresh_token": "gsc-keep", "access_token": "ya29.gsc", "expires_at": time.time() + 3000})
    assert client.get("/api/ga4/properties", headers=h).status_code == 200  # refreshed silently
    assert any("oauth2.googleapis.com/token" in c for c in google.calls)
    with session_scope() as db:
        assert get_private(db, f"ga4_tokens:{uid}")["access_token"] == ACCESS

    google.refresh = "invalid_grant"
    with session_scope() as db:
        tok = get_private(db, f"ga4_tokens:{uid}")
        set_private(db, f"ga4_tokens:{uid}", {**tok, "expires_at": time.time() - 10})
    r = client.get("/api/ga4/properties", headers=h)
    assert r.status_code == 409 and "Connect again" in r.json()["detail"] and REFRESH not in r.text
    assert client.get("/api/ga4/status", headers=h).json()["state"] == "revoked"
    sid = _site(client, h, fixture_site)
    assert client.post(f"/api/sites/{sid}/ga4/sync", headers=h, json={}).status_code == 409
    assert client.get("/api/gsc/status", headers=h).json()["connected"] is True  # Search Console unaffected

    _connect(client, h)  # reconnecting clears the revoked state
    assert client.get("/api/ga4/status", headers=h).json()["state"] == "connected"
    assert client.post("/api/ga4/disconnect", headers=h).status_code == 200
    assert client.get("/api/ga4/status", headers=h).json()["state"] == "not_connected"
    with session_scope() as db:
        assert get_private(db, f"gsc_tokens:{uid}")["refresh_token"] == "gsc-keep"


def test_accounts_cannot_reach_each_others_analytics(client, google, fixture_site):
    a = new_user(client, "ga4-owner-a@example.com")
    b = new_user(client, "ga4-owner-b@example.com")
    _connect(client, a)
    sid = _site(client, a, fixture_site, "A's site")
    _select_and_sync(client, a, sid)
    for method, path in (("get", f"/api/sites/{sid}/ga4"), ("get", f"/api/sites/{sid}/ga4/report"), ("post", f"/api/sites/{sid}/ga4/sync"),
                         ("post", f"/api/sites/{sid}/ga4/test"), ("delete", f"/api/sites/{sid}/ga4/property"),
                         ("get", f"/api/sites/{sid}/ga4/page?url=/ppc-management/")):
        r = getattr(client, method)(path, headers=b, **({"json": {}} if method == "post" else {}))
        assert r.status_code == 404, (path, r.status_code)
    r = client.put(f"/api/sites/{sid}/ga4/property", headers=b, json={"property_id": PID})
    assert r.status_code == 404
    # B has no Google Analytics connection of its own: A's tokens are never used for B
    assert client.get("/api/ga4/properties", headers=b).status_code == 409
    own = _site(client, b, fixture_site, "B's site")
    assert client.put(f"/api/sites/{own}/ga4/property", headers=b, json={"property_id": PID}).status_code == 409


def test_turned_off_by_environment(client, google, monkeypatch):
    monkeypatch.setenv("GOOGLE_ANALYTICS_ENABLED", "false")
    h = new_user(client, "ga4-off@example.com")
    assert client.get("/api/ga4/status", headers=h).json()["enabled"] is False
    assert client.get("/api/ga4/auth-url", headers=h).status_code == 409


def test_client_from_environment_when_settings_are_empty(client, monkeypatch):
    from app.integrations import gsc, keyword_data
    monkeypatch.setattr(keyword_data, "dotenv_values", None)
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "env-id.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "env-secret-value")
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "https://qrm.example.com/api/gsc/callback")
    with session_scope() as db:
        c = gsc.google_client(db)
    assert c["client_id"].startswith("env-id") and c["source"] == "environment"
    assert gsc.redirect_uri() == "https://qrm.example.com/api/gsc/callback"
    h = new_user(client, "ga4-env@example.com")
    st = client.get("/api/ga4/status", headers=h).json()
    assert st["client_configured"] and st["client_source"] == "environment" and "env-secret-value" not in json.dumps(st)
    url = client.get("/api/ga4/auth-url", headers=h).json()["url"]
    assert "env-id.apps" in url and "env-secret-value" not in url


# ============================================================================ GA4 in the page report, Growth Plan and AI prompt
def _ga4_rows(sid: int, end: date, ppc_path: str, *, key_events: list[str]) -> None:
    from app.models import Ga4Link
    with session_scope() as db:
        db.add(Ga4Link(site_id=sid, property_id=PID, property_name="Acme website", account_name="", meta={"key_events_configured": key_events},
                       last_sync_status="ok", last_error="", synced_start=end - timedelta(days=55), synced_end=end))
        for i in range(56):
            day = end - timedelta(days=i)
            recent = i < 28
            for path, channel, sessions, engaged, ke in [
                (ppc_path, "Organic Search", 3 if recent else 1, 0.3, 0), ("/contact/", "Organic Search", 2, 1.6, 1), ("/", "Direct", 4, 3, 0)]:
                db.add(Ga4Row(site_id=sid, report="landing", day=day, dim=path, channel=channel, sessions=sessions, engaged_sessions=engaged,
                              engagement_seconds=20 * sessions, views=2 * sessions, key_events=ke))
            db.add(Ga4Row(site_id=sid, report="overview", day=day, dim="", channel="", sessions=9, engaged_sessions=4.9, views=18, key_events=1))


def test_page_report_and_growth_plan_use_ga4_with_evidence(client, fixture_site):
    from tests.test_page_report import END as GSC_END
    from tests.test_page_report import _setup
    h, site, u = _setup(client, fixture_site, "ga4-report@example.com")
    _ga4_rows(site["id"], GSC_END, "/ppc-management/", key_events=["generate_lead"])

    rep = client.get(f"/api/sites/{site['id']}/page-report", headers=h, params={"url": u["ppc"]}).json()
    ga = rep["analytics"]
    assert ga["available"] and ga["matched_paths"] == ["/ppc-management/"] and ga["source"].startswith("Google Analytics 4")
    assert ga["organic"]["sessions"] == 84 and ga["previous"]["organic"]["sessions"] == 28
    assert not any("Google Analytics 4" in n for n in rep["data_notes"])
    checks = {c["element"]: c for c in rep["checks"]}
    eng = checks["engagement"]
    assert eng["status"] == "improve" and "not proof the content is poor" in eng["finding"] and "Google Analytics 4" in eng["evidence"]
    assert checks["key_events"]["status"] == "improve"

    plan = client.get(f"/api/sites/{site['id']}/growth-plan", headers=h).json()
    sec = plan["sections"]["analytics"]
    assert sec["available"] and sec["organic_sessions"] == 84 + 56
    cats = {i["category"]: i for i in sec["items"] if i["url"] == u["ppc"]}
    assert "weak_engagement" in cats and "improving" in cats
    assert "not proof the content is poor" in cats["weak_engagement"]["reason"]
    assert all("Google Analytics 4" in e for e in cats["weak_engagement"]["evidence"])
    assert cats["improving"]["evidence"][0].endswith("(+200%).")
    assert plan["cards"]["organic_sessions"] == 140
    assert not any(n.startswith("Google Analytics 4") for n in plan["data_notes"])


def test_without_ga4_the_reports_say_so(client, fixture_site):
    from tests.test_page_report import _setup
    h, site, u = _setup(client, fixture_site, "ga4-none@example.com")
    rep = client.get(f"/api/sites/{site['id']}/page-report", headers=h, params={"url": u["ppc"]}).json()
    assert rep["analytics"]["available"] is False and not any(c["element"] == "engagement" for c in rep["checks"])
    assert any(n.startswith("Google Analytics 4: No GA4 property is selected") for n in rep["data_notes"])
    plan = client.get(f"/api/sites/{site['id']}/growth-plan", headers=h).json()
    assert plan["sections"]["analytics"]["available"] is False and plan["cards"]["organic_sessions"] is None
    assert any(n.startswith("Google Analytics 4:") for n in plan["data_notes"])


def test_ai_prompt_gets_labelled_ga4_metrics(client, fixture_site):
    from app.integrations import ga4
    from app.services import page_report
    from tests.test_page_report import END as GSC_END
    from tests.test_page_report import _setup
    h, site, u = _setup(client, fixture_site, "ga4-prompt@example.com")
    _ga4_rows(site["id"], GSC_END, "/ppc-management/", key_events=[])
    with session_scope() as db:
        ga = ga4.page_metrics(db, site["id"], u["ppc"])
    prompt = page_report._content_prompt("cta", {"url": u["ppc"], "headings": []}, {}, [], "text", [], None, "", ga)
    data = json.loads(prompt.split("DATA (JSON):\n", 1)[1])
    g = data["google_analytics_4"]
    assert g["source"] == "Google Analytics 4 (measured)" and g["organic_sessions"] == 84
    assert g["organic_key_events"] == "Not available"  # no key events configured: never 0
    assert "never state traffic, conversion or revenue figures that DATA does not contain" in prompt
    no = page_report._content_prompt("cta", {"url": u["ppc"], "headings": []}, {}, [], "text", [], None, "", {"available": False})
    assert json.loads(no.split("DATA (JSON):\n", 1)[1])["google_analytics_4"] == "Not available"
