"""Google Analytics 4: read-only import through the Google Analytics Data API, using the app's existing Google OAuth client.

Only the ``analytics.readonly`` scope is ever requested. Tokens are stored encrypted per account (``ga4_tokens:{user}``),
the property chosen for a site in ``ga4_links`` and the imported data, one row per day, in ``ga4_rows``.

What is stored and why
----------------------
* Daily rows for the overview, landing pages (split by default channel group), channels, devices and countries. Sessions,
  engaged sessions, views, engagement time and key events add up across days, so any date range can be read from them.
* Users do **not** add up across days (one person visiting on two days is one user). GA4's own totals for the standard
  windows (7, 28, 30 and 90 days ending on the last synced day) are therefore stored separately as "period" rows
  (``report = "p28_landing"`` etc.). For other ranges the user counts are reported as not available rather than as a sum.
* Metrics that GA4 does not return for a combination are stored as NULL and shown as "Not available", never as 0.
"""
from __future__ import annotations

import contextlib
import re
from collections import defaultdict
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from ..models import Ga4Link, Ga4Row, utcnow
from ..services.settings_store import get_private, set_private
from . import gsc

SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
ADMIN = "https://analyticsadmin.googleapis.com/v1beta"
DATA = "https://analyticsdata.googleapis.com/v1beta"
TOKEN_KEY = "ga4_tokens"  # noqa: S105 - the name of a settings key, not a credential
LABEL = "Google Analytics"
PERIODS = (7, 28, 30, 90)
DEFAULT_DAYS = 90
MAX_DAYS = 400
REFETCH_DAYS = 3  # GA4 keeps processing recent days for up to ~48 hours; an incremental sync re-reads them
PAGE_LIMIT = 100_000
MAX_PAGES = 5
ORGANIC = "Organic Search"
WHY = ("Google Analytics read-only access lets QRM import your own website's traffic, engagement and key-event (conversion) data "
       "to show it next to Search Console data and to base recommendations on what visitors actually do. QRM cannot change "
       "anything in your Analytics account.")

# metric API name -> column. keyEvents replaced "conversions" in GA4 in 2024.
METRICS = {"totalUsers": "total_users", "activeUsers": "active_users", "newUsers": "new_users", "sessions": "sessions",
           "engagedSessions": "engaged_sessions", "userEngagementDuration": "engagement_seconds", "screenPageViews": "views",
           "keyEvents": "key_events"}
# Only core traffic metrics are requested (GA4 Data API schema names). Advertising (advertiser*), e-commerce (item*, purchase*),
# cohort (cohort*) and Search Console (organicGoogleSearch*) metrics are never part of these reports: Search Console figures come
# from the Search Console integration. "Engagement rate" is engagedSessions ÷ sessions (GA4's definition) and "average
# engagement time" is userEngagementDuration ÷ activeUsers (GA4's definition; there is no averageEngagementTime API metric): both
# are calculated here from additive metrics so that they stay correct when days are added together.
REQUIRED = ["sessions"]
SESSION_METRICS = ["sessions", "totalUsers", "activeUsers", "engagedSessions", "userEngagementDuration", "screenPageViews", "keyEvents"]
# report -> (dimensions after "date", metrics). The dimension values land in ``dim`` (and ``channel`` for landing pages).
# landingPage is the path of the first page view, without the query string, which is how page URLs are matched.
REPORTS: dict[str, tuple[list[str], list[str]]] = {
    "overview": ([], ["sessions", "totalUsers", "activeUsers", "newUsers", "engagedSessions", "userEngagementDuration", "screenPageViews", "keyEvents"]),
    "landing": (["landingPage", "sessionDefaultChannelGroup"], SESSION_METRICS),
    "channel": (["sessionDefaultChannelGroup"], SESSION_METRICS),
    "device": (["deviceCategory"], SESSION_METRICS),
    "country": (["country"], SESSION_METRICS),
}
REPORT_LABEL = {"overview": "Overview", "landing": "Landing pages", "channel": "Traffic channels", "device": "Devices", "country": "Countries"}
METRIC_LABEL = {"totalUsers": "Users", "activeUsers": "Active users", "newUsers": "New users", "sessions": "Sessions",
                "engagedSessions": "Engaged sessions", "userEngagementDuration": "Engagement time", "screenPageViews": "Views",
                "keyEvents": "Key events"}
# Events GA4 collects automatically for every visit or visitor: marked as key events they count visits, not conversions.
AUTO_EVENTS = ("first_visit", "session_start", "page_view", "user_engagement", "scroll")
PARTIAL_MESSAGE = ("Some optional Analytics metrics are not supported by this report. Your available traffic data has still been imported.")
FATAL = ("forbidden", "not_found", "unauthorized", "api_disabled", "quota", "network", "revoked", "not_connected", "scope_missing", "disabled")
COLUMNS = list(METRICS.values())
ADDITIVE = ["sessions", "engaged_sessions", "engagement_seconds", "views", "key_events"]
USERS = ["total_users", "active_users", "new_users"]
DEFINITIONS = {
    "total_users": "Users: distinct people (devices/browsers) who visited. Not additive across days.",
    "active_users": "Active users: users with an engaged session or a first visit. GA4's main user count.",
    "new_users": "New users: people visiting for the first time in the range.",
    "sessions": "Sessions: visits. A session ends after 30 minutes of inactivity.",
    "engaged_sessions": "Engaged sessions: lasted over 10 seconds, had a key event, or viewed 2+ pages.",
    "engagement_rate": "Engagement rate: engaged sessions ÷ sessions. A low rate is a prompt to look closer, not proof the content is poor: "
                       "a contact page answered at a glance, a phone number tapped, or a short answer page can all have low engagement.",
    "avg_engagement_seconds": "Average engagement time per session: time the page was in focus ÷ sessions.",
    "avg_engagement_per_user": "Average engagement time (GA4's definition): engagement time ÷ active users. Shown only where GA4 gave the "
                               "active-user total for the whole range.",
    "views": "Views: pages (screens) viewed, including repeats.",
    "key_events": "Key events: the events marked as key events (conversions) in your GA4 property.",
}


class Ga4Error(RuntimeError):
    def __init__(self, message: str, code: str = "error") -> None:
        super().__init__(message)
        self.code = code


# ----------------------------------------------------------------------------- configuration / connection
def enabled() -> bool:
    """GOOGLE_ANALYTICS_ENABLED (default on). Set it to false to hide the integration's actions."""
    v = gsc._env("GOOGLE_ANALYTICS_ENABLED").lower()
    return v not in ("0", "false", "no", "off")


def _tokens(db: Session, user_id: int) -> dict:
    return get_private(db, f"{TOKEN_KEY}:{user_id}")


def connection(db: Session, user_id: int) -> dict:
    """Non-secret facts about this account's Google Analytics connection."""
    tok = _tokens(db, user_id)
    scopes = (tok.get("scope") or "").split()
    granted = SCOPE in scopes if scopes else bool(tok.get("refresh_token"))
    state = "not_connected"
    if tok.get("revoked"):
        state = "revoked"
    elif tok.get("refresh_token") or tok.get("access_token"):
        state = "connected" if granted else "scope_missing"
    return {"state": state, "connected": state == "connected", "scope_granted": granted if tok else False,
            "search_console_scope_granted": gsc.SCOPE in scopes, "connected_at": tok.get("connected_at")}


def disconnect(db: Session, user_id: int) -> None:
    """Forget this account's GA4 tokens. Google is not asked to revoke the grant, because Search Console and Google Ads
    may share it (incremental authorisation); the person can remove the app's access in their Google account."""
    set_private(db, f"{TOKEN_KEY}:{user_id}", {})


async def _token(db: Session, user_id: int) -> str:
    if not enabled():
        raise Ga4Error("Google Analytics 4 is turned off on this server (GOOGLE_ANALYTICS_ENABLED=false).", "disabled")
    tok = _tokens(db, user_id)
    if tok and (tok.get("scope") or "") and SCOPE not in tok["scope"].split():
        raise Ga4Error("Google did not grant read-only Analytics access. Connect again and tick the Google Analytics permission.",
                       "scope_missing")
    try:
        return await gsc.access_token_for(db, user_id, TOKEN_KEY, LABEL)
    except gsc.GoogleRevoked as exc:
        raise Ga4Error(str(exc), "revoked") from exc
    except gsc.GscError as exc:
        raise Ga4Error(str(exc), "not_connected") from exc


def clean_property_id(value: str) -> str:
    """Accept "123456789", "properties/123456789" or a GA4 admin URL fragment like "p123456789"; return the digits."""
    v = (value or "").strip()
    m = re.fullmatch(r"(?:properties/|p)?(\d{4,20})", v)
    if not m:
        raise Ga4Error("Enter the numeric GA4 property ID (Admin → Property details), for example 123456789. "
                       "A measurement ID like G-XXXXXXX is not a property ID.", "invalid_property")
    return m.group(1)


# ----------------------------------------------------------------------------- HTTP
def _google_error(r: httpx.Response, what: str) -> Ga4Error:
    reason, message = "", ""
    with contextlib.suppress(ValueError, AttributeError, TypeError):
        err = r.json().get("error") or {}
        status_text, message = str(err.get("status", "")), str(err.get("message", ""))[:300]
        for d in err.get("details") or []:
            reason = reason or str(d.get("reason", ""))
        reason = reason or status_text
    low = message.lower()
    if r.status_code == 401:
        return Ga4Error("Google rejected the Analytics access token. Connect again.", "unauthorized")
    if r.status_code == 403 and ("SERVICE_DISABLED" in reason or "has not been used" in low or "is disabled" in low):
        api = "Google Analytics Admin API" if "admin" in what.lower() else "Google Analytics Data API"
        return Ga4Error(f"The {api} is not enabled in the Google Cloud project of the OAuth client. Enable it in Google Cloud "
                        "(APIs & Services → Library), wait a few minutes and try again.", "api_disabled")
    if r.status_code == 403:
        return Ga4Error("This Google account has no access to that GA4 property, or the property does not exist. "
                        "Check the property ID and that the connected account can view it in Google Analytics.", "forbidden")
    if r.status_code == 404:
        return Ga4Error("Google Analytics did not find that property. Check the property ID.", "not_found")
    if r.status_code == 429 or "RESOURCE_EXHAUSTED" in reason:
        return Ga4Error("The Google Analytics API quota for this property is used up for now. Try again later (hourly quotas reset "
                        "each hour, daily quotas at midnight Pacific time).", "quota")
    if r.status_code == 400:
        return Ga4Error(f"Google Analytics refused the {what} request: {message or 'invalid request'}", "invalid_request")
    return Ga4Error(f"Google Analytics API error {r.status_code} during {what}. Try again later.", "upstream")


async def _request(client: httpx.AsyncClient, method: str, url: str, token: str, what: str, json: dict | None = None) -> dict:
    try:
        r = await client.request(method, url, headers={"Authorization": f"Bearer {token}"}, json=json)
    except httpx.HTTPError as exc:
        raise Ga4Error(f"Could not reach Google Analytics ({type(exc).__name__}). Check the server's internet connection.", "network") from exc
    if r.status_code != 200:
        raise _google_error(r, what)
    try:
        return r.json()
    except ValueError as exc:
        raise Ga4Error("Google Analytics returned an unreadable response.", "upstream") from exc


# ----------------------------------------------------------------------------- Admin API: properties, key events
async def list_properties(db: Session, user_id: int) -> list[dict]:
    """Every GA4 property the connected Google account can read (Admin API account summaries)."""
    token = await _token(db, user_id)
    out: list[dict] = []
    page = ""
    async with httpx.AsyncClient(timeout=30) as client:
        for _ in range(20):
            url = f"{ADMIN}/accountSummaries?pageSize=200" + (f"&pageToken={page}" if page else "")
            data = await _request(client, "GET", url, token, "Admin API property list")
            for acc in data.get("accountSummaries") or []:
                for p in acc.get("propertySummaries") or []:
                    pid = str(p.get("property", "")).removeprefix("properties/")
                    if pid.isdigit():
                        out.append({"property_id": pid, "display_name": p.get("displayName") or pid,
                                    "account_name": acc.get("displayName") or "", "property_type": p.get("propertyType") or ""})
            page = data.get("nextPageToken") or ""
            if not page:
                break
    return out


async def _property_info(client: httpx.AsyncClient, token: str, pid: str) -> dict | None:
    """Name, time zone and currency of the property, or None when the Admin API is unavailable."""
    try:
        d = await _request(client, "GET", f"{ADMIN}/properties/{pid}", token, "Admin API property details")
    except Ga4Error as exc:
        if exc.code in ("api_disabled",):
            return None
        raise
    return {"display_name": d.get("displayName") or "", "time_zone": d.get("timeZone") or "", "currency": d.get("currencyCode") or ""}


async def _key_events(client: httpx.AsyncClient, token: str, pid: str) -> list[str] | None:
    """Names of the events marked as key events, or None when they cannot be read."""
    try:
        d = await _request(client, "GET", f"{ADMIN}/properties/{pid}/keyEvents?pageSize=200", token, "Admin API key events")
    except Ga4Error:
        return None
    return sorted({str(k.get("eventName")) for k in d.get("keyEvents") or [] if k.get("eventName")})


# ----------------------------------------------------------------------------- Data API
async def _incompatible(client: httpx.AsyncClient, token: str, pid: str, dims: list[str], metrics: list[str]) -> set[str] | None:
    """Which of *the requested* metrics GA4 says cannot be combined with these dimensions (checkCompatibility).

    checkCompatibility lists every incompatible metric of the property (advertising, e-commerce, cohort ...), not only the
    requested ones, so the answer is intersected with ``metrics``. Returns None when the check itself could not be made; GA4 also
    refuses the check when the requested combination is incompatible, in which case runReport's fallback decides."""
    body = {"dimensions": [{"name": d} for d in dims], "metrics": [{"name": m} for m in metrics], "compatibilityFilter": "INCOMPATIBLE"}
    try:
        d = await _request(client, "POST", f"{DATA}/properties/{pid}:checkCompatibility", token, "compatibility check", body)
    except Ga4Error as exc:
        if exc.code in FATAL:
            raise
        return None
    names = {str((m.get("metricMetadata") or {}).get("apiName")) for m in d.get("metricCompatibilities") or []}
    return names & set(metrics)


async def report_with_fallback(client: httpx.AsyncClient, token: str, pid: str, dims: list[str], metrics: list[str], start: date, end: date,
                               known_bad: set[str] | None = None, dimension_filter: dict | None = None) -> tuple[list[dict], dict, list[str], list[str]]:
    """runReport that keeps the supported metrics when an optional one is refused.

    Returns (rows, info, loaded metrics, metrics not supported). Order of attempts: the metrics minus those the compatibility
    check rejected; then without any requested metric named in GA4's error; then the required metrics only. Errors that are
    not about the request (permission, quota, network) are raised at once."""
    unsupported = sorted((known_bad or set()) - set(REQUIRED))
    asked = [m for m in metrics if m not in unsupported]
    for _attempt in range(3):
        try:
            rows, info = await run_report(client, token, pid, dims, asked, start, end, dimension_filter)
            return rows, info, asked, unsupported
        except Ga4Error as exc:
            if exc.code != "invalid_request":
                raise
            named = [m for m in asked if m not in REQUIRED and re.search(rf"\b{m}\b", str(exc))]
            drop = named or [m for m in asked if m not in REQUIRED]
            if not drop:
                raise
            unsupported = sorted(set(unsupported) | set(drop))
            asked = [m for m in asked if m not in drop]
    raise Ga4Error("Google Analytics refused the report even with the basic metrics only.", "invalid_request")


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


async def run_report(client: httpx.AsyncClient, token: str, pid: str, dims: list[str], metrics: list[str], start: date, end: date,
                     dimension_filter: dict | None = None) -> tuple[list[dict], dict]:
    """runReport with pagination. Returns (rows, info) where info says whether rows were left out (row limit)."""
    rows: list[dict] = []
    info: dict = {"row_count": 0, "truncated": False}
    for page in range(MAX_PAGES):
        body: dict = {"dateRanges": [{"startDate": start.isoformat(), "endDate": end.isoformat()}],
                      "dimensions": [{"name": d} for d in dims], "metrics": [{"name": m} for m in metrics],
                      "limit": PAGE_LIMIT, "offset": page * PAGE_LIMIT, "keepEmptyRows": False}
        if dimension_filter:
            body["dimensionFilter"] = dimension_filter
        d = await _request(client, "POST", f"{DATA}/properties/{pid}:runReport", token, "report", body)
        names = [h.get("name") for h in d.get("metricHeaders") or []] or metrics
        for r in d.get("rows") or []:
            dv = [x.get("value", "") for x in r.get("dimensionValues") or []]
            mv = [x.get("value") for x in r.get("metricValues") or []]
            rows.append({"dims": dv, "metrics": {n: _num(v) for n, v in zip(names, mv, strict=False)}})
        info["row_count"] = int(d.get("rowCount") or 0)
        if len(rows) >= info["row_count"] or not d.get("rows"):
            break
    info["truncated"] = len(rows) < info["row_count"]
    return rows, info


def _day(v: str) -> date | None:
    try:
        return date(int(v[:4]), int(v[4:6]), int(v[6:8]))
    except (ValueError, IndexError):
        return None


def _to_columns(metrics: dict, asked: list[str]) -> dict:
    return {col: (metrics.get(api) if api in asked else None) for api, col in METRICS.items()}


async def test_connection(db: Session, user_id: int, property_id: str) -> dict:
    """Check that the connected account can read the property, with a small real report (last 7 complete days)."""
    pid = clean_property_id(property_id)
    token = await _token(db, user_id)
    end = date.today() - timedelta(days=1)
    async with httpx.AsyncClient(timeout=30) as client:
        info = await _property_info(client, token, pid)
        rows, _i, _a, _u = await report_with_fallback(client, token, pid, [], ["sessions", "activeUsers"], end - timedelta(days=6), end)
        key_events = await _key_events(client, token, pid)
    m = rows[0]["metrics"] if rows else {}
    sessions = m.get("sessions")
    msg = (f"Connected to GA4 property {pid}" + (f" ({info['display_name']})" if info and info.get("display_name") else "") + ". "
           + (f"Last 7 days: {int(sessions):,} sessions." if sessions is not None else "The property returned no data for the last 7 days."))
    return {"ok": True, "property_id": pid, "property": info, "message": msg, "sessions_7d": sessions,
            "active_users_7d": m.get("activeUsers"), "key_events_configured": key_events, "range": {"start": (end - timedelta(days=6)).isoformat(),
                                                                                                    "end": end.isoformat()}}


# ----------------------------------------------------------------------------- sync
def _merge(rows: list[dict]) -> list[dict]:
    """Rows with the same key (after truncating long paths) are summed, so the unique index never sees a duplicate."""
    out: dict[tuple, dict] = {}
    for r in rows:
        k = (r["report"], r["day"], r["dim"], r["channel"])
        if k not in out:
            out[k] = r
            continue
        for c in COLUMNS:
            if r[c] is not None:
                out[k][c] = (out[k][c] or 0) + r[c]
    return list(out.values())


async def sync(db: Session, user_id: int, site_id: int, days: int | None = None, full: bool = False) -> dict:
    """Import daily data for the site's GA4 property. Incremental by default (from a few days before the last synced day);
    ``days`` or ``full`` re-imports that many days. Re-running never creates duplicates: each report's rows for the range are
    replaced in one transaction."""
    link = db.get(Ga4Link, site_id)
    if link is None:
        raise Ga4Error("Choose a GA4 property for this site first.", "no_property")
    pid = link.property_id
    from ..models import Site
    from ..services import site_scope

    site = db.get(Site, site_id)
    # A shared property (e.g. the main site's GA4 also covering /imc): only sessions that landed on the project's pages
    scope_filter = site_scope.ga4_filter(db, site) if site is not None else None
    end = date.today() - timedelta(days=1)  # today is incomplete
    if days:
        start = end - timedelta(days=min(int(days), MAX_DAYS) - 1)
    elif link.synced_end and not full:
        start = min(link.synced_end - timedelta(days=REFETCH_DAYS), end)
    else:
        start = end - timedelta(days=DEFAULT_DAYS - 1)
    try:
        token = await _token(db, user_id)
        notes: list[str] = []
        outcome: dict[str, dict] = {}
        counts: dict[str, int] = {}
        new_rows: list[dict] = []
        periods: dict[str, list[dict]] = {}
        async with httpx.AsyncClient(timeout=60) as client:
            info = await _property_info(client, token, pid)
            key_events = await _key_events(client, token, pid)
            for report, (dims, metrics) in REPORTS.items():
                try:
                    bad = await _incompatible(client, token, pid, ["date", *dims], metrics)
                    rows, rinfo, asked, unsupported = await report_with_fallback(client, token, pid, ["date", *dims], metrics, start, end, bad,
                                                                                 scope_filter)
                    p_results = []
                    for n in PERIODS:  # GA4's own totals for the standard windows: the only correct user counts for a range
                        p_rows, _pi, _pa, _pu = await report_with_fallback(client, token, pid, dims, asked, end - timedelta(days=n - 1), end,
                                                                           None, scope_filter)
                        p_results.append((n, p_rows, _pa))
                except Ga4Error as exc:
                    if exc.code in FATAL:
                        raise
                    # this report could not be read: keep its earlier data, record why, carry on with the others
                    outcome[report] = {"status": "error", "loaded": [], "not_supported": [], "message": str(exc)[:300]}
                    continue
                if rinfo["truncated"]:
                    notes.append(f"The {REPORT_LABEL[report].lower()} report has more rows than were imported ({len(rows):,} of {rinfo['row_count']:,}).")
                for r in rows:
                    day = _day(r["dims"][0])
                    if day is None:
                        continue
                    dim = (r["dims"][1] if len(r["dims"]) > 1 else "")[:1000]
                    channel = (r["dims"][2] if len(r["dims"]) > 2 else "")[:64]
                    new_rows.append({"site_id": site_id, "report": report, "day": day, "dim": dim, "channel": channel,
                                     **_to_columns(r["metrics"], asked)})
                counts[report] = len(rows)
                for n, p_rows, p_asked in p_results:
                    for r in p_rows:
                        dim = (r["dims"][0] if dims else "")[:1000]
                        channel = (r["dims"][1] if len(r["dims"]) > 1 else "")[:64]
                        periods.setdefault(f"p{n}_{report}", []).append(
                            {"site_id": site_id, "report": f"p{n}_{report}", "day": end, "dim": dim, "channel": channel,
                             **_to_columns(r["metrics"], p_asked)})
                status = "no_data" if not rows else "partial" if unsupported else "ok"
                outcome[report] = {"status": status, "loaded": asked, "not_supported": unsupported, "message": None}
        merged = _merge(new_rows)
        imported = [r for r, o in outcome.items() if o["status"] != "error"]
        if not imported:
            raise Ga4Error("No Google Analytics report could be imported: " + "; ".join(
                f"{REPORT_LABEL[r]}: {o['message']}" for r, o in outcome.items()), "invalid_request")
        for report in imported:
            db.execute(delete(Ga4Row).where(Ga4Row.site_id == site_id, Ga4Row.report == report, Ga4Row.day.between(start, end)))
        # period rows describe "the N days ending on the last synced day": keep only the newest set
        db.execute(delete(Ga4Row).where(Ga4Row.site_id == site_id, Ga4Row.report.in_([f"p{n}_{r}" for n in PERIODS for r in imported])))
        if merged:
            db.execute(insert(Ga4Row), merged)
        p_rows = _merge([r for rows in periods.values() for r in rows])
        if p_rows:
            db.execute(insert(Ga4Row), p_rows)
        failed = [r for r in REPORTS if outcome.get(r, {}).get("status") == "error"]
        link.last_sync_at, link.last_sync_status = utcnow(), "partial" if failed else "ok"
        link.last_error = ("Some reports could not be imported: " + "; ".join(f"{REPORT_LABEL[r]}: {outcome[r]['message']}" for r in failed)
                           if failed else "")
        link.synced_start = min(link.synced_start, start) if link.synced_start else start
        link.synced_end = max(link.synced_end, end) if link.synced_end else end
        meta = dict(link.meta or {})
        meta.pop("dropped_metrics", None)  # older format: listed every incompatible metric of the property
        meta.update(property=info, key_events_configured=key_events, reports=outcome, notes=notes,
                    scope=site_scope.describe(db, site) if site is not None else None,
                    period_end=end.isoformat(), last_range={"start": start.isoformat(), "end": end.isoformat()})
        if info and info.get("display_name"):
            link.property_name = info["display_name"][:300]
        link.meta = meta
        db.commit()
        return {"ok": True, "property_id": pid, "start": start.isoformat(), "end": end.isoformat(), "rows": counts,
                "notes": notes, "reports": public_outcome(outcome), "key_events_configured": key_events}
    except Ga4Error as exc:
        db.rollback()
        link = db.get(Ga4Link, site_id)
        if link is not None:
            link.last_sync_status, link.last_error, link.last_sync_at = "error", str(exc)[:1000], utcnow()
            db.commit()
        raise


# ----------------------------------------------------------------------------- reading stored data
def resolve_range(link: Ga4Link | None, days: int | None = None, start: date | None = None, end: date | None = None) -> dict:
    """The date range to report. Defaults to the 28 days ending on the last synced day."""
    last = (link.synced_end if link else None) or (date.today() - timedelta(days=1))
    if start and end:
        if start > end:
            start, end = end, start
        return {"start": start, "end": end, "days": (end - start).days + 1, "custom": True}
    n = days or 28
    return {"start": last - timedelta(days=n - 1), "end": last, "days": n, "custom": False}


def _period_report(db: Session, site_id: int, link: Ga4Link | None, rng: dict, report: str) -> str | None:
    """The stored GA4 period total that matches the range exactly, if any."""
    if link is None or link.synced_end is None or rng["end"] != link.synced_end or rng["days"] not in PERIODS:
        return None
    name = f"p{rng['days']}_{report}"
    has = db.scalar(select(Ga4Row.id).where(Ga4Row.site_id == site_id, Ga4Row.report == name, Ga4Row.day == rng["end"]).limit(1))
    return name if has else None


def _derive(m: dict, key_events_known_none: bool) -> dict:
    s = m.get("sessions")
    out = {c: m.get(c) for c in COLUMNS}
    out["engagement_rate"] = (m["engaged_sessions"] / s) if s and m.get("engaged_sessions") is not None else None
    out["avg_engagement_seconds"] = (m["engagement_seconds"] / s) if s and m.get("engagement_seconds") is not None else None
    au = m.get("active_users")
    out["avg_engagement_per_user"] = (m["engagement_seconds"] / au) if au and m.get("engagement_seconds") is not None else None
    if key_events_known_none:
        out["key_events"] = None  # the property has no key events: 0 would wrongly suggest "nobody converted"
    return out


def _sum_rows(rows: list[Ga4Row], with_users: bool) -> dict:
    acc: dict[str, float | None] = {c: None for c in COLUMNS}
    for r in rows:
        for c in COLUMNS:
            v = getattr(r, c)
            if v is not None and (with_users or c not in USERS):
                acc[c] = (acc[c] or 0) + v
    return acc


def key_event_warning(link: Ga4Link | None) -> str | None:
    """A warning when automatically collected events are marked as key events: key-event counts then overstate conversions."""
    auto = [e for e in ((link.meta or {}).get("key_events_configured") or []) if e in AUTO_EVENTS] if link else []
    if not auto:
        return None
    return (f"{', '.join(auto)} {'is marked as a key event' if len(auto) == 1 else 'are marked as key events'} in this GA4 property. "
            "GA4 records these automatically for every visitor or visit, so the key-event counts here include them and overstate "
            "conversions. If they are not real conversions, unmark them in GA4 → Admin → Events (this changes future data only).")


def _no_key_events(link: Ga4Link | None) -> bool:
    return bool(link and (link.meta or {}).get("key_events_configured") == [])


def _source(link: Ga4Link | None, rng: dict) -> dict:
    return {"source": "Google Analytics 4 (Data API)", "property_id": link.property_id if link else None,
            "property_name": link.property_name if link else None, "start": rng["start"].isoformat(), "end": rng["end"].isoformat(),
            "days": rng["days"], "last_sync_at": link.last_sync_at.isoformat() if link and link.last_sync_at else None}


def has_data(db: Session, site_id: int) -> bool:
    return db.scalar(select(Ga4Row.id).where(Ga4Row.site_id == site_id).limit(1)) is not None


def report(db: Session, site_id: int, days: int | None = None, start: date | None = None, end: date | None = None,
           top: int = 50) -> dict:
    """Everything the dashboard needs for one range, read from stored data only."""
    link = db.get(Ga4Link, site_id)
    rng = resolve_range(link, days, start, end)
    notes: list[str] = []
    if not has_data(db, site_id):
        return {"available": False, "reason": "No Google Analytics 4 data has been imported for this site yet."
                if link else "No GA4 property is selected for this site.", **_source(link, rng)}
    nke = _no_key_events(link)
    if nke:
        notes.append("No key events are marked in this GA4 property, so conversions are not available. Mark the events that matter "
                     "(form submissions, calls, purchases) as key events in GA4 → Admin → Events.")
    if key_event_warning(link):
        notes.append(key_event_warning(link))
    if link and link.synced_start and rng["start"] < link.synced_start:
        notes.append(f"Data was imported from {link.synced_start.isoformat()}; days before that are not included.")
    if link and link.synced_end and rng["end"] > link.synced_end:
        notes.append(f"Data was imported up to {link.synced_end.isoformat()}. Sync again for later days.")

    def daily(rep: str):
        return list(db.scalars(select(Ga4Row).where(Ga4Row.site_id == site_id, Ga4Row.report == rep,
                                                     Ga4Row.day.between(rng["start"], rng["end"]))))

    def grouped(rep: str, key) -> list[dict]:
        period = _period_report(db, site_id, link, rng, rep)
        rows = list(db.scalars(select(Ga4Row).where(Ga4Row.site_id == site_id, Ga4Row.report == period))) if period else daily(rep)
        groups: dict[str, list[Ga4Row]] = defaultdict(list)
        for r in rows:
            groups[key(r)].append(r)
        # period rows of landing pages are split by channel, so users are summed across channels: also not additive
        users_ok = bool(period) and rep != "landing"
        out = [{"name": k, **_derive(_sum_rows(v, users_ok), nke)} for k, v in groups.items()]
        return sorted(out, key=lambda x: -(x.get("sessions") or 0))

    period = _period_report(db, site_id, link, rng, "overview")
    if period:
        totals = _derive(_sum_rows(list(db.scalars(select(Ga4Row).where(Ga4Row.site_id == site_id, Ga4Row.report == period))), True), nke)
    else:
        totals = _derive(_sum_rows(daily("overview"), False), nke)
        notes.append("User counts are not available for this range: GA4 users cannot be added up across days. Choose 7, 28, 30 or "
                     "90 days ending on the last synced day to see them.")
    trend_rows = sorted(daily("overview"), key=lambda r: r.day)
    organic_by_day: dict[date, Ga4Row] = {r.day: r for r in daily("channel") if r.dim == ORGANIC}
    trend = [{"date": r.day.isoformat(), "users": r.total_users, "sessions": r.sessions, "views": r.views,
              "engagement_rate": (r.engaged_sessions / r.sessions) if r.sessions and r.engaged_sessions is not None else None,
              "key_events": None if nke else r.key_events,
              "organic_sessions": organic_by_day[r.day].sessions if r.day in organic_by_day else 0.0} for r in trend_rows]
    channels = grouped("channel", lambda r: r.dim or "(not set)")
    organic = next((c for c in channels if c["name"] == ORGANIC), None)
    landing = grouped("landing", lambda r: r.dim or "(not set)")
    landing_organic = sorted(
        [{"name": k, **_derive(_sum_rows(v, False), nke)} for k, v in _group([r for r in (
            db.scalars(select(Ga4Row).where(Ga4Row.site_id == site_id, Ga4Row.report == "landing", Ga4Row.channel == ORGANIC,
                                            Ga4Row.day.between(rng["start"], rng["end"]))))], lambda r: r.dim or "(not set)").items()],
        key=lambda x: -(x.get("sessions") or 0))
    status = public_outcome((link.meta or {}).get("reports") if link else None)
    if any(o["not_supported"] for o in status.values()):
        notes.append(PARTIAL_MESSAGE)
    for o in status.values():
        if o["status"] == "error":
            notes.append(f"{o['label']} could not be imported in the last sync: {o['message']}")
    return {"available": True, **_source(link, rng), "custom": rng["custom"], "totals": totals, "organic": organic,
            "trend": trend, "channels": channels, "landing_pages": landing[:top], "landing_pages_organic": landing_organic[:top],
            "devices": grouped("device", lambda r: r.dim or "(not set)"), "countries": grouped("country", lambda r: r.dim or "(not set)")[:20],
            "key_events_configured": (link.meta or {}).get("key_events_configured") if link else None,
            "definitions": DEFINITIONS, "notes": notes, "periods": list(PERIODS), "metric_status": status}


def _group(rows: list[Ga4Row], key) -> dict[str, list[Ga4Row]]:
    groups: dict[str, list[Ga4Row]] = defaultdict(list)
    for r in rows:
        groups[key(r)].append(r)
    return groups


# ----------------------------------------------------------------------------- per page
def normalise_path(url_or_path: str) -> str:
    """Landing-page key: the path only (no scheme, host, query or fragment), percent-decoding left as GA4 records it,
    trailing slash removed except for the home page."""
    raw = (url_or_path or "").strip()
    path = urlsplit(raw).path if "://" in raw else raw.split("?", 1)[0].split("#", 1)[0]
    path = path or "/"
    if not path.startswith("/"):
        path = "/" + path
    return path.rstrip("/") or "/"


def page_metrics(db: Session, site_id: int, url: str, days: int = 28) -> dict:
    """GA4 landing-page data for one URL over the ``days`` ending on the last synced day, with the previous period for comparison.
    Matching: path only, trailing slash ignored, query strings ignored; a case-insensitive match is used only when there is no
    exact one, and is reported."""
    link = db.get(Ga4Link, site_id)
    rng = resolve_range(link, days)
    base = {"available": False, **_source(link, rng)}
    if link is None:
        return {**base, "reason": "No GA4 property is selected for this site (Settings → Integrations → Google Analytics 4)."}
    if not has_data(db, site_id):
        return {**base, "reason": "No GA4 data has been imported for this site yet. Use Sync now in Settings → Integrations."}
    want = normalise_path(url)
    paths = {d for d in db.scalars(select(Ga4Row.dim).where(Ga4Row.site_id == site_id, Ga4Row.report == "landing").distinct())}
    exact = sorted(p for p in paths if normalise_path(p) == want)
    loose = [] if exact else sorted(p for p in paths if normalise_path(p).lower() == want.lower())
    matched = exact or loose
    if not matched:
        return {**base, "path": want, "reason": f"GA4 recorded no sessions that started on {want} in the imported data. "
                "Either the page had no landing sessions, or GA4 records it under a different path (check the hostname and any redirects)."}
    nke = _no_key_events(link)

    def window(s: date, e: date, channel: str | None) -> dict:
        q = select(Ga4Row).where(Ga4Row.site_id == site_id, Ga4Row.report == "landing", Ga4Row.dim.in_(matched), Ga4Row.day.between(s, e))
        if channel:
            q = q.where(Ga4Row.channel == channel)
        rows = list(db.scalars(q))
        return {**_derive(_sum_rows(rows, False), nke), "rows": len(rows)}

    prev_end = rng["start"] - timedelta(days=1)
    prev_start = prev_end - timedelta(days=rng["days"] - 1)
    period = _period_report(db, site_id, link, rng, "landing")
    users = None
    if period and len(matched) == 1:
        users = db.scalar(select(func.sum(Ga4Row.total_users)).where(Ga4Row.site_id == site_id, Ga4Row.report == period,
                                                                   Ga4Row.dim.in_(matched), Ga4Row.channel == ORGANIC))
    notes = []
    if loose:
        notes.append(f"Matched GA4 path {', '.join(loose)} without regard to letter case.")
    if len(matched) > 1:
        notes.append("GA4 recorded this page under more than one path: " + ", ".join(matched) + ". Their data is added together.")
    if nke:
        notes.append("No key events are marked in this GA4 property, so conversions are not available.")
    if key_event_warning(link):
        notes.append(key_event_warning(link))
    have_prev = bool(link.synced_start and link.synced_start <= prev_start)
    site_all = window(rng["start"], rng["end"], None)
    return {"available": True, **_source(link, rng), "path": want, "matched_paths": matched,
            "all_channels": site_all, "organic": {**window(rng["start"], rng["end"], ORGANIC), "users": users},
            "previous": ({"start": prev_start.isoformat(), "end": prev_end.isoformat(), "organic": window(prev_start, prev_end, ORGANIC)}
                         if have_prev else None),
            "site_engagement_rate": site_engagement_rate(db, site_id, rng), "notes": notes, "definitions": DEFINITIONS}


def site_engagement_rate(db: Session, site_id: int, rng: dict, channel: str = ORGANIC) -> float | None:
    s, e = db.execute(select(func.sum(Ga4Row.sessions), func.sum(Ga4Row.engaged_sessions)).where(
        Ga4Row.site_id == site_id, Ga4Row.report == "landing", Ga4Row.channel == channel,
        Ga4Row.day.between(rng["start"], rng["end"]))).one()
    return (e / s) if s and e is not None else None


def landing_trends(db: Session, site_id: int, days: int = 28) -> dict:
    """Organic landing pages for the last ``days`` and the ``days`` before, keyed by normalised path. For the Growth Plan."""
    link = db.get(Ga4Link, site_id)
    if link is None or not has_data(db, site_id):
        return {"available": False}
    rng = resolve_range(link, days)
    prev_end = rng["start"] - timedelta(days=1)
    prev_start = prev_end - timedelta(days=days - 1)
    nke = _no_key_events(link)

    def agg(s: date, e: date) -> dict[str, dict]:
        rows = list(db.scalars(select(Ga4Row).where(Ga4Row.site_id == site_id, Ga4Row.report == "landing", Ga4Row.channel == ORGANIC,
                                                    Ga4Row.day.between(s, e))))
        return {k: _derive(_sum_rows(v, False), nke) for k, v in _group(rows, lambda r: normalise_path(r.dim)).items() if k != "/(not set)"}

    return {"available": True, **_source(link, rng), "current": agg(rng["start"], rng["end"]),
            "previous": agg(prev_start, prev_end) if link.synced_start and link.synced_start <= prev_start else None,
            "site_engagement_rate": site_engagement_rate(db, site_id, rng), "key_events_configured": (link.meta or {}).get("key_events_configured")}


def link_view(link: Ga4Link | None) -> dict | None:
    if link is None:
        return None
    m = link.meta or {}
    return {"property_id": link.property_id, "property_name": link.property_name, "account_name": link.account_name,
            "selected_at": link.selected_at.isoformat() if link.selected_at else None,
            "last_tested_at": link.last_tested_at.isoformat() if link.last_tested_at else None,
            "last_sync_at": link.last_sync_at.isoformat() if link.last_sync_at else None, "last_sync_status": link.last_sync_status,
            "last_error": link.last_error or None, "synced_start": link.synced_start.isoformat() if link.synced_start else None,
            "synced_end": link.synced_end.isoformat() if link.synced_end else None, "time_zone": (m.get("property") or {}).get("time_zone"),
            "key_events_configured": m.get("key_events_configured"), "notes": m.get("notes") or [], "reports": public_outcome(m.get("reports")),
            "partial_message": PARTIAL_MESSAGE if any(o["not_supported"] for o in public_outcome(m.get("reports")).values()) else None}


STATUS_TEXT = {"ok": "Imported", "partial": "Imported (some optional metrics not supported)", "no_data": "No data in this period",
               "error": "Not imported"}


def public_outcome(outcome: dict | None) -> dict[str, dict]:
    """Per-report import result for people: report and metric names in plain words, never raw API metric lists."""
    out = {}
    for report, o in (outcome or {}).items():
        if report not in REPORTS or not isinstance(o, dict):
            continue
        out[report] = {"label": REPORT_LABEL[report], "status": o.get("status"), "status_text": STATUS_TEXT.get(o.get("status"), ""),
                       "loaded": [METRIC_LABEL[m] for m in o.get("loaded") or [] if m in METRIC_LABEL],
                       "not_supported": [METRIC_LABEL[m] for m in METRIC_LABEL if m in (o.get("not_supported") or [])],
                       "message": o.get("message")}
    return out


def landing_window(db: Session, site_id: int, url: str | None, start: date, end: date, channel: str | None = ORGANIC) -> dict:
    """Sessions that started on ``url`` (or on any page of the project when ``url`` is None) between two days, from the stored daily
    landing-page rows. Users are not included (they do not add up across days). ``available`` is False with a reason when there
    is no data for the period, so a missing figure is never shown as 0."""
    link = db.get(Ga4Link, site_id)
    if link is None:
        return {"available": False, "reason": "No GA4 property is linked to this project."}
    if not (link.synced_start and link.synced_end and link.synced_start <= start and link.synced_end >= end):
        return {"available": False, "reason": f"GA4 data for {start.isoformat()} to {end.isoformat()} has not been imported "
                                              f"(imported: {link.synced_start} to {link.synced_end})."}
    q = select(Ga4Row).where(Ga4Row.site_id == site_id, Ga4Row.report == "landing", Ga4Row.day.between(start, end))
    if channel:
        q = q.where(Ga4Row.channel == channel)
    rows = list(db.scalars(q))
    if url is not None:
        want = normalise_path(url)
        rows = [r for r in rows if normalise_path(r.dim) == want]
    m = _derive(_sum_rows(rows, False), _no_key_events(link))
    return {"available": True, "start": start.isoformat(), "end": end.isoformat(), "channel": channel, "rows": len(rows),
            "sessions": m.get("sessions") or 0, "engaged_sessions": m.get("engaged_sessions") or 0, "views": m.get("views"),
            "key_events": m.get("key_events"), "engagement_rate": m.get("engagement_rate")}
