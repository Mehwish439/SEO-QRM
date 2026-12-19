"""Google Search Console: OAuth 2.0 (user-supplied client), Search Analytics sync, CSV import and insights."""
from __future__ import annotations

import contextlib
import csv
import io
import secrets
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from urllib.parse import quote, urlencode

import httpx
from fastapi import HTTPException
from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import GscRow
from ..security.auth import create_access_token, decode_payload
from ..services.settings_store import get_private, get_setting, set_private

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - an endpoint URL, not a credential
API = "https://www.googleapis.com/webmasters/v3"
SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
# Approximate organic CTR by position, used only to *estimate* upside. Real CTR varies by query and SERP layout.
EXPECTED_CTR = {1: 0.28, 2: 0.15, 3: 0.10, 4: 0.07, 5: 0.05, 6: 0.04, 7: 0.03, 8: 0.025, 9: 0.02, 10: 0.018}


class GscError(RuntimeError):
    pass


class GscForbidden(GscError):
    """The authorisation was started by a different account (or was already used)."""


# One-time nonces of OAuth flows in progress: nonce -> (user id, expiry, kind). In memory is enough: a restart only
# means the person clicks "Connect" again. ``kind`` says which Google connection the flow is for: Search Console ("gsc"),
# Google Ads ("ads") or Google Analytics 4 ("ga4"). All three use the same OAuth client and the same redirect URI.
_pending: dict[str, tuple[int, float, str]] = {}
STATE_MINUTES = 15
KINDS = ("gsc", "ads", "ga4")
TOKEN_KEY = {"gsc": "gsc_tokens", "ads": "ads_tokens", "ga4": "ga4_tokens"}


class GoogleRevoked(GscError):
    """Google no longer accepts the stored refresh token (access removed, password changed, or the token expired)."""


def issue_state(user_id: int, kind: str = "gsc") -> str:
    if kind not in KINDS:
        raise ValueError(f"Unknown OAuth kind {kind!r}")
    now = time.time()
    for nonce in [n for n, (_u, exp, _k) in _pending.items() if exp < now]:
        _pending.pop(nonce, None)
    if len(_pending) > 1000:
        _pending.pop(next(iter(_pending)), None)
    nonce = secrets.token_urlsafe(16)
    _pending[nonce] = (user_id, now + STATE_MINUTES * 60, kind)
    return create_access_token(user_id, purpose="gsc_oauth", minutes=STATE_MINUTES, nonce=nonce, kind=kind)


def consume_state(state: str, user_id: int) -> str:
    """Accept ``state`` only for the account that requested it, only once, and only for the kind it was issued for.
    Returns that kind.

    The Google redirect carries no credentials of its own, so without this check anyone could send a victim
    their own consent link and have the victim's Google access stored under the sender's account.
    """
    try:
        payload = decode_payload(state, purpose="gsc_oauth")
    except HTTPException as exc:  # not a 401: that would sign the person out of the app for a bad link
        raise GscForbidden("This Google authorisation link is not valid. Start the connection again.") from exc
    entry = _pending.pop(str(payload.get("nonce", "")), None)
    kind = payload.get("kind", "gsc")
    if entry is None or entry[1] < time.time() or entry[0] != user_id or int(payload["sub"]) != user_id or entry[2] != kind:
        raise GscForbidden("This Google authorisation was not started by your account, or it has expired. Start the connection again.")
    return kind


def _env(name: str) -> str:
    from .keyword_data import env  # the same lookup Google Ads uses: real environment first, then the .env file

    return env(name).strip()


def google_client(db: Session) -> dict:
    """The Google OAuth client: the one saved in Settings (Search Console card) first, else GOOGLE_CLIENT_ID and
    GOOGLE_CLIENT_SECRET from the environment. The secret is only ever used server-side, in requests to Google."""
    cfg = get_setting(db, "gsc")
    if cfg.get("client_id") and cfg.get("client_secret"):
        return {"client_id": cfg["client_id"], "client_secret": cfg["client_secret"], "source": "settings"}
    cid, secret = _env("GOOGLE_CLIENT_ID"), _env("GOOGLE_CLIENT_SECRET")
    if cid and secret:
        return {"client_id": cid, "client_secret": secret, "source": "environment"}
    return {"client_id": cfg.get("client_id", ""), "client_secret": cfg.get("client_secret", ""), "source": None}


def client_configured(db: Session) -> bool:
    c = google_client(db)
    return bool(c["client_id"] and c["client_secret"])


def redirect_uri() -> str:
    """GOOGLE_REDIRECT_URI when set (it must point at this app's /api/gsc/callback), else derived from SEO_PUBLIC_BASE_URL."""
    return _env("GOOGLE_REDIRECT_URI") or f"{get_settings().public_base_url.rstrip('/')}/api/gsc/callback"


def auth_url(db: Session, state: str, scope: str = SCOPE) -> str:
    cfg = google_client(db)
    if not cfg.get("client_id") or not cfg.get("client_secret"):
        raise GscError("Add a Google OAuth client ID and secret in Settings first.")
    # include_granted_scopes: the new token also carries the permissions the account already granted to this client
    # (incremental authorisation), so adding Analytics does not take Search Console away, and vice versa.
    return AUTH_URL + "?" + urlencode({
        "client_id": cfg["client_id"], "redirect_uri": redirect_uri(), "response_type": "code", "scope": scope,
        "access_type": "offline", "prompt": "consent", "include_granted_scopes": "true", "state": state})


async def exchange_code(db: Session, user_id: int, code: str, key: str = "gsc_tokens") -> dict:
    """Exchange the one-time code and store the tokens (encrypted) under ``{key}:{user_id}``. Returns the stored token
    record's non-secret part: the granted scopes."""
    cfg = google_client(db)
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(TOKEN_URL, data={"code": code, "client_id": cfg["client_id"], "client_secret": cfg["client_secret"],
                                               "redirect_uri": redirect_uri(), "grant_type": "authorization_code"})
    if r.status_code != 200:
        raise GscError(f"Google rejected the authorisation code (HTTP {r.status_code}).")
    tok = r.json()
    if not tok.get("refresh_token"):
        old = get_private(db, f"{key}:{user_id}")
        if old.get("refresh_token") and not old.get("revoked"):
            tok["refresh_token"] = old["refresh_token"]  # Google sometimes omits it on re-consent; keep the one we had (never a refused one)
    tok["expires_at"] = time.time() + tok.get("expires_in", 3600) - 60
    tok["connected_at"] = time.time()
    if tok.get("refresh_token_expires_in"):  # Google limits this grant's lifetime (OAuth consent screen in Testing mode: 7 days)
        tok["refresh_expires_at"] = tok["connected_at"] + float(tok["refresh_token_expires_in"])
    set_private(db, f"{key}:{user_id}", tok)
    return {"scope": tok.get("scope", "")}


async def access_token_for(db: Session, user_id: int, key: str, label: str) -> str:
    """A valid access token for the connection stored under ``{key}:{user_id}``, refreshed when expired.
    Raises GoogleRevoked when Google refuses the refresh token (access removed or the token expired)."""
    tok = get_private(db, f"{key}:{user_id}")
    if not tok:
        raise GscError(f"{label} is not connected for this account.")
    if tok.get("revoked"):
        raise GoogleRevoked(f"Google no longer accepts the {label} connection. Connect again.")
    if tok.get("expires_at", 0) > time.time() and tok.get("access_token"):
        return tok["access_token"]
    if not tok.get("refresh_token"):
        raise GscError(f"The {label} session expired. Connect again.")
    cfg = google_client(db)
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(TOKEN_URL, data={"client_id": cfg["client_id"], "client_secret": cfg["client_secret"],
                                               "refresh_token": tok["refresh_token"], "grant_type": "refresh_token"})
    if r.status_code != 200:
        err = ""
        with contextlib.suppress(ValueError, AttributeError):
            err = str(r.json().get("error", ""))
        if err == "invalid_grant":
            limited = bool(tok.get("refresh_token_expires_in"))
            tok.update(revoked=True, revoked_at=time.time(), revoked_reason="invalid_grant", access_token="")
            set_private(db, f"{key}:{user_id}", tok)
            db.commit()
            raise GoogleRevoked(f"Google no longer accepts the {label} connection (invalid_grant): "
                                + ("the authorisation expired; Google limits it to 7 days while the OAuth consent screen is in Testing mode. "
                                   if limited else "access was removed in the Google account, the password changed, or the authorisation expired. ")
                                + "Connect again.")
        if err in ("unauthorized_client", "invalid_client"):  # this server's OAuth client is not the one that issued the token
            raise GscError(f"Google refused this server's OAuth client for the {label} connection ({err}). Check the client ID and "
                           "secret in Settings: they must be the client that was used to connect. The connection was not changed.")
        raise GscError(f"Could not refresh the {label} token (HTTP {r.status_code}). Try again, or connect again.")
    new = r.json()
    tok.update(access_token=new["access_token"], expires_at=time.time() + new.get("expires_in", 3600) - 60)
    if new.get("scope"):
        tok["scope"] = new["scope"]
    set_private(db, f"{key}:{user_id}", tok)
    db.commit()
    return tok["access_token"]


# Google connections of one QRM account that can carry the Search Console scope. Connecting Google Analytics asks Google to
# include the scopes already granted to this client (include_granted_scopes), so its token usually covers Search Console too.
GRANT_KEYS = ("gsc_tokens", "ga4_tokens")


def _covers(tok: dict, key: str) -> bool:
    if not tok or tok.get("revoked") or not tok.get("refresh_token") and not tok.get("access_token"):
        return False
    scopes = (tok.get("scope") or "").split()
    return SCOPE in scopes or (key == "gsc_tokens" and not scopes)  # old Search Console records stored no scope


def grant_for(db: Session, user_id: int) -> str | None:
    """Which stored Google connection Search Console uses: its own, else another one of the same account that includes the scope."""
    return next((k for k in GRANT_KEYS if _covers(get_private(db, f"{k}:{user_id}"), k)), None)


async def _access_token(db: Session, user_id: int) -> str:
    own_error: GscError | None = None
    for key in GRANT_KEYS:
        tok = get_private(db, f"{key}:{user_id}")
        if key == "gsc_tokens" and tok and not _covers(tok, key):
            own_error = GoogleRevoked("Google no longer accepts the Search Console connection. Connect again.") if tok.get("revoked") else None
        if not _covers(tok, key):
            continue
        try:
            return await access_token_for(db, user_id, key, "Search Console" if key == "gsc_tokens" else "Google (Analytics) connection")
        except GscError as exc:
            own_error = own_error or exc
    raise own_error or GscError("Search Console is not connected for this account.")


def is_connected(db: Session, user_id: int) -> bool:
    """True when a usable Google grant for Search Console is stored (not one Google has refused)."""
    return grant_for(db, user_id) is not None


def connection(db: Session, user_id: int) -> dict:
    """Search Console connection state for the status endpoint. Never contains a token."""
    own = get_private(db, f"gsc_tokens:{user_id}")
    via = grant_for(db, user_id)
    used = get_private(db, f"{via}:{user_id}") if via else {}
    state = "connected" if via else ("revoked" if own.get("revoked") else "not_connected")
    out = {"state": state, "connected": via is not None, "via": {"gsc_tokens": "search_console", "ga4_tokens": "google_analytics"}.get(via or ""),
           "revoked_at": own.get("revoked_at") if own.get("revoked") else None, "revoked_reason": own.get("revoked_reason") if own.get("revoked") else None,
           "connected_at": used.get("connected_at"), "grant_expires_at": used.get("refresh_expires_at")
           or (used["connected_at"] + float(used["refresh_token_expires_in"]) if used.get("connected_at") and used.get("refresh_token_expires_in") else None),
           "time_limited": bool(used.get("refresh_token_expires_in") or own.get("refresh_token_expires_in"))}
    return out


def disconnect(db: Session, user_id: int) -> None:
    set_private(db, f"gsc_tokens:{user_id}", {})


async def list_properties(db: Session, user_id: int) -> list[dict]:
    token = await _access_token(db, user_id)
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.get(f"{API}/sites", headers={"Authorization": f"Bearer {token}"})
    if r.status_code != 200:
        raise GscError(f"Search Console API error {r.status_code}: {r.text[:200]}")
    return [{"property": s["siteUrl"], "permission": s.get("permissionLevel")} for s in r.json().get("siteEntry", [])]


async def _query(client: httpx.AsyncClient, token: str, prop: str, body: dict) -> list[dict]:
    rows: list[dict] = []
    start = 0
    while True:
        r = await client.post(f"{API}/sites/{quote(prop, safe='')}/searchAnalytics/query",
                              headers={"Authorization": f"Bearer {token}"}, json={**body, "rowLimit": 25000, "startRow": start})
        if r.status_code != 200:
            raise GscError(f"Search Console API error {r.status_code}: {r.text[:200]}")
        batch = r.json().get("rows", [])
        rows.extend(batch)
        if len(batch) < 25000 or len(rows) >= 200_000:
            return rows
        start += 25000


DATASETS = {"query_page": ["date", "query", "page"], "page": ["date", "page"], "country": ["date", "country"],
            "device": ["date", "device"], "appearance": ["searchAppearance"]}
# "page" has no query dimension, so it also counts impressions of anonymised queries that query_page leaves out: the complete
# per-page totals, which matter for low-traffic pages.


async def sync(db: Session, user_id: int, site_id: int, prop: str, days: int = 90) -> dict:
    """Pull Search Analytics data for the last ``days`` days and replace stored API rows for that period. Only the project's
    own URLs are requested (``site_scope``): a project at /imc of a shared domain property stores only /imc pages, and the
    root project leaves those pages out."""
    from ..models import Site
    from ..services import site_scope

    token = await _access_token(db, user_id)
    site = db.get(Site, site_id)
    page_filter = site_scope.gsc_filter(db, site) if site is not None else None
    end = date.today() - timedelta(days=2)  # GSC data lags ~2 days
    start = end - timedelta(days=days - 1)
    counts = {}
    async with httpx.AsyncClient(timeout=120) as client:
        for dataset, dims in DATASETS.items():
            body = {"startDate": start.isoformat(), "endDate": end.isoformat(), "dimensions": dims}
            if page_filter:
                body["dimensionFilterGroups"] = [{"filters": [page_filter]}]
            rows = await _query(client, token, prop, body)
            payload = []
            for r in rows:
                keys = dict(zip(dims, r.get("keys", []), strict=False))
                if keys.get("page") and site is not None and not site_scope.owns_url(db, site, keys["page"]):
                    continue
                payload.append({
                    "site_id": site_id, "dataset": dataset, "source": "api",
                    "day": date.fromisoformat(keys["date"]) if "date" in keys else None,
                    "query": keys.get("query"), "page": keys.get("page"), "country": keys.get("country"),
                    "device": (keys.get("device") or "").lower() or None, "appearance": keys.get("searchAppearance"),
                    "clicks": r.get("clicks", 0), "impressions": r.get("impressions", 0), "position": r.get("position"),
                })
            cond = [GscRow.site_id == site_id, GscRow.dataset == dataset, GscRow.source == "api"]
            if dataset == "appearance":
                if payload:  # undated totals: replaced only when Google returned new ones
                    db.execute(delete(GscRow).where(*cond))
            else:
                days_back = sorted({p["day"] for p in payload})
                for i in range(0, len(days_back), 500):  # each returned day replaces that day's stored API rows, so repeated syncs never duplicate
                    db.execute(delete(GscRow).where(*cond, GscRow.day.in_(days_back[i : i + 500])))
            for i in range(0, len(payload), 5000):
                db.execute(insert(GscRow), payload[i : i + 5000])
            counts[dataset] = len(payload)
    db.commit()
    return {"property": prop, "start": start.isoformat(), "end": end.isoformat(), "rows": counts,
            "scope": site_scope.describe(db, site) if site is not None else None}


# --------------------------------------------------------------------------- CSV import
_ALIASES = {
    "query": ("query", "top queries", "queries", "keyword", "search term"),
    "page": ("page", "top pages", "pages", "url", "landing page"),
    "country": ("country",), "device": ("device",), "appearance": ("search appearance",),
    "day": ("date", "day"), "clicks": ("clicks",), "impressions": ("impressions",), "position": ("position", "avg position", "average position"),
}


def _num(v: str) -> float:
    v = (v or "").replace(",", "").replace("%", "").strip()
    try:
        return float(v)
    except ValueError:
        return 0.0


def import_csv(db: Session, site_id: int, raw: bytes, replace: bool = False) -> dict:
    """Import a Search Console performance export (Queries.csv, Pages.csv, Dates.csv ...) or any CSV with
    query/page/date/clicks/impressions/position columns."""
    text = raw.decode("utf-8-sig", "replace")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    header = next(reader, None)
    if not header:
        raise GscError("The CSV file is empty.")
    cols = {}
    for i, name in enumerate(header):
        n = name.strip().lower()
        for field, aliases in _ALIASES.items():
            if n in aliases and field not in cols:
                cols[field] = i
    if "clicks" not in cols or "impressions" not in cols:
        raise GscError("CSV must contain 'Clicks' and 'Impressions' columns.")
    dims = [d for d in ("query", "page", "country", "device", "appearance", "day") if d in cols]
    if not dims:
        raise GscError("CSV needs at least one dimension column (Query, Page, Country, Device or Date).")
    dataset = ("query_page" if ("query" in cols or "page" in cols) else "country" if "country" in cols
               else "device" if "device" in cols else "appearance" if "appearance" in cols else "query_page")
    if replace:
        db.execute(delete(GscRow).where(GscRow.site_id == site_id, GscRow.source == "csv", GscRow.dataset == dataset))
    payload = []
    for row in reader:
        if len(row) < len(header) or len(payload) >= 500_000:
            continue
        def get(f, row=row):
            return row[cols[f]].strip() if f in cols else None
        day = None
        if get("day"):
            try:
                day = datetime.strptime(get("day")[:10], "%Y-%m-%d").date()
            except ValueError:
                continue
        payload.append({"site_id": site_id, "dataset": dataset, "source": "csv", "day": day, "query": (get("query") or None),
                        "page": get("page") or None, "country": (get("country") or "").lower()[:8] or None,
                        "device": (get("device") or "").lower()[:12] or None, "appearance": get("appearance") or None,
                        "clicks": _num(get("clicks")), "impressions": _num(get("impressions")),
                        "position": _num(get("position")) if "position" in cols else None})
    for i in range(0, len(payload), 5000):
        db.execute(insert(GscRow), payload[i : i + 5000])
    db.commit()
    return {"rows": len(payload), "dataset": dataset, "dimensions": dims, "has_dates": "day" in cols}


# --------------------------------------------------------------------------- reporting
def _agg(db: Session, site_id: int, dataset: str, dim, start: date | None, end: date | None, limit: int = 1000) -> list[dict]:
    cond = [GscRow.site_id == site_id, GscRow.dataset == dataset, dim.isnot(None)]
    if start and end:
        cond.append((GscRow.day.between(start, end)) | (GscRow.day.is_(None)))
    clicks, imps = func.sum(GscRow.clicks), func.sum(GscRow.impressions)
    pos = func.sum(GscRow.position * GscRow.impressions) / func.nullif(func.sum(GscRow.impressions), 0)
    rows = db.execute(select(dim, clicks, imps, pos).where(*cond).group_by(dim).order_by(clicks.desc(), imps.desc()).limit(limit)).all()
    return [{"key": k, "clicks": round(c or 0), "impressions": round(i or 0), "ctr": round((c or 0) / i, 4) if i else None,
             "position": round(p, 1) if p is not None else None} for k, c, i, p in rows]


# Search Console reports countries as ISO 3166-1 alpha-3 codes; the project's market uses alpha-2.
ALPHA3 = {"us": "usa", "ca": "can", "gb": "gbr", "au": "aus", "ie": "irl", "nz": "nzl", "in": "ind", "pk": "pak", "ae": "are", "sa": "sau", "de": "deu",
          "fr": "fra", "es": "esp", "it": "ita", "nl": "nld", "be": "bel", "ch": "che", "at": "aut", "se": "swe", "no": "nor", "dk": "dnk", "fi": "fin",
          "pl": "pol", "pt": "prt", "br": "bra", "mx": "mex", "ar": "arg", "cl": "chl", "co": "col", "pe": "per", "jp": "jpn", "kr": "kor", "cn": "chn",
          "hk": "hkg", "tw": "twn", "sg": "sgp", "my": "mys", "id": "idn", "ph": "phl", "th": "tha", "vn": "vnm", "za": "zaf", "ng": "nga", "ke": "ken",
          "eg": "egy", "tr": "tur", "il": "isr", "qa": "qat", "kw": "kwt", "bd": "bgd", "lk": "lka", "ro": "rou", "gr": "grc", "cz": "cze", "hu": "hun",
          "ua": "ukr", "ru": "rus"}


def audience(db: Session, site_id: int, market_country: str | None, whole_property: bool, days: int = 90) -> dict:
    """Where and on which devices the property is seen in Google (impressions, clicks) over the last ``days`` days of stored data.

    Search Console gives countries and devices for the whole property, not per page, so a subdirectory project gets "not available"
    instead of figures that would include other projects' pages."""
    if not whole_property:
        return {"available": False, "reason": "Search Console reports countries and devices for the whole property, not per page, so they "
                "cannot be split out for a project that is one folder of the site."}
    hi = db.scalar(select(func.max(GscRow.day)).where(GscRow.site_id == site_id, GscRow.dataset == "country"))
    if hi is None:
        return {"available": False, "reason": "No country or device data has been synced from Search Console for this project."}
    lo = hi - timedelta(days=days - 1)

    def split(dataset: str, col):
        rows = db.execute(select(col, func.sum(GscRow.impressions), func.sum(GscRow.clicks)).where(
            GscRow.site_id == site_id, GscRow.dataset == dataset, GscRow.day.between(lo, hi), col.isnot(None)).group_by(col)).all()
        total = sum(i or 0 for _k, i, _c in rows)
        return total, [{"key": k, "impressions": round(i or 0), "clicks": round(c or 0), "share": round((i or 0) / total, 3) if total else None}
                       for k, i, c in sorted(rows, key=lambda r: -(r[1] or 0))]

    total, countries = split("country", GscRow.country)
    _t, devices = split("device", GscRow.device)
    code = ALPHA3.get((market_country or "").lower())
    share = None if not code or not total else round(sum(c["impressions"] for c in countries if c["key"] == code) / total, 3)
    return {"available": True, "start": lo.isoformat(), "end": hi.isoformat(), "impressions": round(total), "countries": countries[:8], "devices": devices,
            "market_country": code, "market_share": share,
            "market_share_note": None if share is not None else "Not available: the market country could not be matched to Search Console's country codes."}


def date_range(db: Session, site_id: int) -> tuple[date | None, date | None]:
    return db.execute(select(func.min(GscRow.day), func.max(GscRow.day)).where(GscRow.site_id == site_id)).one()


def performance(db: Session, site_id: int, start: date | None = None, end: date | None = None) -> dict:
    lo, hi = date_range(db, site_id)
    total_rows = db.scalar(select(func.count()).select_from(GscRow).where(GscRow.site_id == site_id)) or 0
    if not total_rows:
        return {"has_data": False}
    dated = lo is not None
    if dated:
        end = min(end or hi, hi)
        start = max(start or (end - timedelta(days=27)), lo)
        span = (end - start).days + 1
        prev_end, prev_start = start - timedelta(days=1), start - timedelta(days=span)
    else:
        start = end = prev_start = prev_end = None

    def totals(s, e):
        cond = [GscRow.site_id == site_id, GscRow.dataset == "query_page"]
        if s and e:
            cond.append(GscRow.day.between(s, e))
        c, i, p = db.execute(select(func.sum(GscRow.clicks), func.sum(GscRow.impressions),
                                    func.sum(GscRow.position * GscRow.impressions) / func.nullif(func.sum(GscRow.impressions), 0)).where(*cond)).one()
        return {"clicks": round(c or 0), "impressions": round(i or 0), "ctr": round((c or 0) / i, 4) if i else None,
                "position": round(p, 1) if p is not None else None}

    def page_totals(s, e):  # the "page" dataset has no query dimension, so it includes impressions of anonymised queries
        cond = [GscRow.site_id == site_id, GscRow.dataset == "page"]
        if s and e:
            cond.append(GscRow.day.between(s, e))
        n, c, i = db.execute(select(func.count(), func.sum(GscRow.clicks), func.sum(GscRow.impressions)).where(*cond)).one()
        if not n:
            return None
        return {"clicks": round(c or 0), "impressions": round(i or 0), "ctr": round((c or 0) / i, 4) if i else None}

    series = []
    if dated:
        q = (select(GscRow.day, func.sum(GscRow.clicks), func.sum(GscRow.impressions),
                    func.sum(GscRow.position * GscRow.impressions) / func.nullif(func.sum(GscRow.impressions), 0))
             .where(GscRow.site_id == site_id, GscRow.dataset == "query_page", GscRow.day.between(start, end))
             .group_by(GscRow.day).order_by(GscRow.day))
        series = [{"date": d.isoformat(), "clicks": round(c or 0), "impressions": round(i or 0),
                   "ctr": round((c or 0) / i, 4) if i else 0.0, "position": round(p, 1) if p is not None else None}
                  for d, c, i, p in db.execute(q)]
    current = totals(start, end)
    previous = totals(prev_start, prev_end) if dated else None
    pages_total = page_totals(start, end)
    anonymised = None
    if pages_total and pages_total["impressions"] >= current["impressions"]:
        gap = pages_total["impressions"] - current["impressions"]
        anonymised = {"impressions": gap, "share": round(gap / pages_total["impressions"], 3) if pages_total["impressions"] else None,
                      "explanation": "Impressions from queries Google does not report (anonymised for privacy). They are counted in the page "
                                     "totals but not in the query table; they are not missing data and not zero."}
    return {
        "has_data": True, "dated": dated, "sync": sync_status(db, site_id),
        "page_totals": pages_total, "anonymised_queries": anonymised,
        "range": {"start": start.isoformat() if start else None, "end": end.isoformat() if end else None,
                  "available_start": lo.isoformat() if lo else None, "available_end": hi.isoformat() if hi else None},
        "totals": current, "previous": previous, "series": series,
        "queries": _agg(db, site_id, "query_page", GscRow.query, start, end, 500),
        "pages": _agg(db, site_id, "query_page", GscRow.page, start, end, 500),
        "countries": _agg(db, site_id, "country", GscRow.country, start, end, 100),
        "devices": _agg(db, site_id, "device", GscRow.device, start, end, 10),
        "appearance": _agg(db, site_id, "appearance", GscRow.appearance, None, None, 50),
        "note": "Query rows omit anonymised queries, so query totals can be lower than property totals in Search Console.",
    }


def property_kind(prop: str | None) -> str | None:
    """Search Console property type: a Domain property (``sc-domain:example.com``) or a URL-prefix property (``https://example.com/``)."""
    if not prop:
        return None
    return "domain" if prop.startswith("sc-domain:") else "url_prefix"


def sync_status(db: Session, site_id: int) -> dict:
    """Last sync attempt and last successful sync of this project, read from the job history (nothing extra is stored)."""
    from ..models import Job, Site

    site = db.get(Site, site_id)
    q = select(Job).where(Job.site_id == site_id, Job.kind == "gsc_sync").order_by(Job.id.desc())
    last = db.scalars(q.limit(1)).first()
    ok = db.scalars(q.where(Job.status == "completed").limit(1)).first()
    res = ok.result if ok is not None and isinstance(ok.result, dict) else {}
    lo, hi = date_range(db, site_id)
    return {"property": site.gsc_property if site else None, "property_kind": property_kind(site.gsc_property if site else None),
            "last_attempt_at": last.created_at.isoformat() if last else None, "last_attempt_status": last.status if last else "never",
            "last_error": (last.error or "")[:300] if last is not None and last.status == "failed" else None,
            "last_success_at": (ok.finished_at or ok.created_at).isoformat() if ok else None,
            "last_success_period": {"start": res.get("start"), "end": res.get("end")} if res.get("start") else None,
            "stored_period": {"start": lo.isoformat() if lo else None, "end": hi.isoformat() if hi else None},
            "note": "Stored history is kept: each sync replaces only the days it returns."}


def expected_ctr(position: float) -> float:
    return EXPECTED_CTR.get(max(1, min(10, round(position))), 0.01) if position <= 10.5 else 0.008


def insights(db: Session, site_id: int, days: int = 28) -> dict:
    """Declining queries/pages, quick-win opportunities, new queries and cannibalisation (all from measured GSC data)."""
    lo, hi = date_range(db, site_id)
    has_rows = db.scalar(select(func.count()).select_from(GscRow).where(GscRow.site_id == site_id, GscRow.dataset == "query_page"))
    if not has_rows:
        return {"has_data": False}
    dated = hi is not None and lo is not None and (hi - lo).days + 1 >= days * 2
    cur = _agg(db, site_id, "query_page", GscRow.query, hi - timedelta(days=days - 1) if hi else None, hi, 5000)
    opportunities = []
    for q in cur:
        if q["position"] is None or q["impressions"] < 20:
            continue
        if 4 <= q["position"] <= 20:
            target = max(1, min(3, round(q["position"]) - 3))
            upside = q["impressions"] * expected_ctr(target) - q["clicks"]
            if upside > 1:
                opportunities.append({**q, "type": "striking distance", "estimated_extra_clicks": round(upside),
                                      "basis": f"Estimate if the query reached position {target} (generic CTR curve)"})
        elif q["position"] < 4 and q["ctr"] < expected_ctr(q["position"]) * 0.5 and q["impressions"] >= 100:
            opportunities.append({**q, "type": "low CTR for position", "estimated_extra_clicks": round(q["impressions"] * expected_ctr(q["position"]) - q["clicks"]),
                                  "basis": "CTR is under half the generic curve for this position; review title and description"})
    opportunities.sort(key=lambda o: -o["estimated_extra_clicks"])
    result = {"has_data": True, "dated": dated, "window_days": days, "opportunities": opportunities[:100],
              "declining_queries": [], "declining_pages": [], "new_queries": [], "lost_queries": []}
    if dated:
        cur_s, cur_e = hi - timedelta(days=days - 1), hi
        prev_s, prev_e = cur_s - timedelta(days=days), cur_s - timedelta(days=1)
        for dim, key in ((GscRow.query, "queries"), (GscRow.page, "pages")):
            now = {r["key"]: r for r in _agg(db, site_id, "query_page", dim, cur_s, cur_e, 5000)}
            before = {r["key"]: r for r in _agg(db, site_id, "query_page", dim, prev_s, prev_e, 5000)}
            declines = []
            for k, b in before.items():
                n = now.get(k, {"clicks": 0, "impressions": 0, "position": None, "ctr": 0})
                drop = b["clicks"] - n["clicks"]
                if drop >= 3 and (b["clicks"] == 0 or drop / max(b["clicks"], 1) >= 0.2):
                    declines.append({"key": k, "clicks": n["clicks"], "previous_clicks": b["clicks"], "click_change": -drop,
                                     "impressions": n["impressions"], "previous_impressions": b["impressions"],
                                     "position": n["position"], "previous_position": b["position"]})
            declines.sort(key=lambda d: d["click_change"])
            result[f"declining_{key}"] = declines[:100]
            if key == "queries":
                result["new_queries"] = sorted((r for k, r in now.items() if k not in before and r["impressions"] >= 10),
                                               key=lambda r: -r["impressions"])[:100]
                result["lost_queries"] = sorted((r for k, r in before.items() if k not in now and r["clicks"] >= 1),
                                                key=lambda r: -r["clicks"])[:100]
    # Cannibalisation: one query, several pages with a meaningful share of impressions
    pairs = db.execute(select(GscRow.query, GscRow.page, func.sum(GscRow.clicks), func.sum(GscRow.impressions),
                              func.sum(GscRow.position * GscRow.impressions) / func.nullif(func.sum(GscRow.impressions), 0))
                       .where(GscRow.site_id == site_id, GscRow.dataset == "query_page", GscRow.query.isnot(None), GscRow.page.isnot(None))
                       .group_by(GscRow.query, GscRow.page)).all()
    by_query: dict[str, list] = defaultdict(list)
    for q, p, c, i, pos in pairs:
        by_query[q].append({"page": p, "clicks": round(c or 0), "impressions": round(i or 0), "position": round(pos, 1) if pos else None})
    cannibal = []
    for q, plist in by_query.items():
        total = sum(p["impressions"] for p in plist)
        strong = [p for p in plist if total and p["impressions"] / total >= 0.2]
        if len(strong) >= 2 and total >= 50:
            cannibal.append({"query": q, "impressions": total, "pages": sorted(strong, key=lambda p: -p["impressions"])})
    result["cannibalisation"] = sorted(cannibal, key=lambda c: -c["impressions"])[:100]
    return result


# --------------------------------------------------------------------------- URL inspection (indexing status)
INSPECT_API = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"


async def inspect_url(db: Session, user_id: int, prop: str, url: str) -> dict:
    """Google's index status of one URL (URL Inspection API, read-only scope). Reflects Google's last crawl, which may be older
    than a recent change. Quota: about 2,000 inspections per day per property."""
    token = await _access_token(db, user_id)
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(INSPECT_API, headers={"Authorization": f"Bearer {token}"}, json={"inspectionUrl": url, "siteUrl": prop})
    if r.status_code != 200:
        msg = ""
        with contextlib.suppress(ValueError, AttributeError):
            msg = str(r.json().get("error", {}).get("message", ""))[:200]
        raise GscError(f"URL Inspection API error {r.status_code}{': ' + msg if msg else ''}")
    ir = (r.json().get("inspectionResult") or {}).get("indexStatusResult") or {}
    return {"verdict": ir.get("verdict"), "coverage_state": ir.get("coverageState"), "indexing_state": ir.get("indexingState"),
            "robots_txt_state": ir.get("robotsTxtState"), "page_fetch_state": ir.get("pageFetchState"),
            "last_crawl_time": ir.get("lastCrawlTime"), "google_canonical": ir.get("googleCanonical"),
            "user_canonical": ir.get("userCanonical"), "inspected_at": datetime.utcnow().isoformat(timespec="seconds")}
