"""Google Ads Keyword Planner (official REST API) and Google Trends (unofficial web endpoints, may break).

Credentials come first from the app: the Google OAuth client saved for Search Console (setting "gsc"), the refresh
token stored by "Connect Google Ads" (private ``ads_tokens:{user_id}``) and the customer IDs saved on the AI Keyword
Research page (setting "google_ads", one entry per account). The environment / ``.env`` file is the fallback.
``use(db, user_id)`` resolves them into a ContextVar for the current request or job, so two accounts never share
credentials. Nothing in this module logs or returns a secret.

Search volume, competition and top-of-page bids come only from the Google Ads API. When Google returns no value the
field stays ``None`` ("Not available"); it is never replaced by 0 or by a guess.
"""
from __future__ import annotations

import json
import os
import re
import time
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from sqlalchemy.orm import Session

from ..services.settings_store import get_private, get_setting, set_setting

try:  # optional: only used for the .env fallback
    from dotenv import dotenv_values
except ImportError:  # pragma: no cover - depends on the installation
    dotenv_values = None

ADS_SCOPE = "https://www.googleapis.com/auth/adwords"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - an endpoint URL, not a credential
API_BASE = "https://googleads.googleapis.com"
# Checked live on 2026-12-09: v22-v26 were served, v27 was not. Override with GOOGLE_ADS_API_VERSION.
DEFAULT_API_VERSION = "v26"
NETWORK = "GOOGLE_SEARCH"  # Google Search only, like Keyword Planner's default; no search partners

GEO = {"us": 2840, "gb": 2826, "pk": 2586, "in": 2356, "ae": 2784, "sa": 2682, "ca": 2124, "au": 2036, "de": 2276, "fr": 2250}
LANG = {"en": 1000, "de": 1001, "fr": 1002, "es": 1003, "ar": 1019, "hi": 1023, "ur": 1041}
REQUIRED = ("GOOGLE_ADS_CLIENT_ID", "GOOGLE_ADS_CLIENT_SECRET", "GOOGLE_ADS_REFRESH_TOKEN", "GOOGLE_ADS_CUSTOMER_ID")
SA_ENV = "GOOGLE_ADS_SERVICE_ACCOUNT_FILE"
JWT_GRANT = "urn:ietf:params:oauth:grant-type:jwt-bearer"
TOKEN_HOSTS = {"oauth2.googleapis.com", "accounts.google.com", "www.googleapis.com"}  # a key file may only send its signed request to Google
TOKEN_MARGIN = 120  # seconds: a cached access token is renewed this long before Google's expiry
# What each required value is called in the app, so a "missing" message tells the person what to click.
PLAIN = {
    "client_id": "Google OAuth client ID (Settings, Search Console section)",
    "client_secret": "Google OAuth client secret (Settings, Search Console section)",
    "refresh_token": "Google Ads connection (click Connect Google Ads)",
    "customer_id": "Google Ads customer ID (AI Keyword Research, Step 1)",
    "service_account_file": "service account key file (AI Keyword Research, Step 1, or GOOGLE_ADS_SERVICE_ACCOUNT_FILE)",
}
MONTHS = {m: i for i, m in enumerate(("JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST", "SEPTEMBER",
                                      "OCTOBER", "NOVEMBER", "DECEMBER"), start=1)}

_creds: ContextVar[dict | None] = ContextVar("google_ads_credentials", default=None)
# Service account access tokens, in memory only: (file, file modified time, service account email, key id) -> (token, expiry).
# Keyed by the key file itself, so a token is only ever reused for the same credentials; a replaced file gets a new token.
_sa_tokens: dict[tuple, tuple[str, float]] = {}


class AdsError(RuntimeError):
    """A refusal or failure from Google, already explained in plain words and free of secrets."""

    def __init__(self, reason: str, status: int | None = None, code: str | None = None):
        super().__init__(reason)
        self.reason, self.status, self.code = reason, status, code


# ----------------------------------------------------------------------------- credentials
def env(name: str) -> str:
    """Real environment variables win; otherwise the .env file the app already uses."""
    if os.getenv(name):
        return os.getenv(name) or ""
    return (dotenv_values(".env").get(name) or "") if dotenv_values else ""


def _digits(value: str | None) -> str:
    return (value or "").replace("-", "").strip()


def env_credentials() -> dict:
    return {"client_id": env("GOOGLE_ADS_CLIENT_ID"), "client_secret": env("GOOGLE_ADS_CLIENT_SECRET"),
            "refresh_token": env("GOOGLE_ADS_REFRESH_TOKEN"), "customer_id": _digits(env("GOOGLE_ADS_CUSTOMER_ID")),
            "login_customer_id": _digits(env("GOOGLE_ADS_LOGIN_CUSTOMER_ID")), "developer_token": env("GOOGLE_ADS_DEVELOPER_TOKEN"),
            "api_version": env("GOOGLE_ADS_API_VERSION") or DEFAULT_API_VERSION, "oauth_source": "environment", "ids_source": "environment",
            "auth": "service_account" if env(SA_ENV) else "oauth", "service_account_file": clean_path(env(SA_ENV)),
            "sa_source": "environment" if env(SA_ENV) else None}


def customer_ids(db: Session, user_id: int) -> dict:
    return dict(get_setting(db, "google_ads").get(str(user_id)) or {})


def save_customer_ids(db: Session, user_id: int, customer_id: str, login_customer_id: str | None) -> dict:
    value = {**customer_ids(db, user_id), "customer_id": _digits(customer_id), "login_customer_id": _digits(login_customer_id) or ""}
    set_setting(db, "google_ads", {str(user_id): value})
    return value


def clean_path(path: str | None) -> str:
    """A path as typed or pasted (Windows "Copy as path" adds quotes)."""
    return (path or "").strip().strip('"').strip("'").strip()


def save_service_account_file(db: Session, user_id: int, path: str | None) -> dict:
    """Store only the path, for this account. The key file stays where it is; its content is never stored."""
    value = {**customer_ids(db, user_id), "service_account_file": clean_path(path)}
    set_setting(db, "google_ads", {str(user_id): value})
    return value


def resolve(db: Session, user_id: int) -> dict:
    """App settings first, then the environment. The OAuth trio (client ID, secret, refresh token) is taken as a group from
    one place, because a refresh token only works with the client that issued it."""
    out = env_credentials()
    from .gsc import google_client  # the shared Google OAuth client (Settings first, then GOOGLE_CLIENT_ID/SECRET)

    client, tok = google_client(db), get_private(db, f"ads_tokens:{user_id}")
    if tok.get("refresh_token") and client.get("client_id") and client.get("client_secret"):
        out.update(client_id=client["client_id"], client_secret=client["client_secret"], refresh_token=tok["refresh_token"], oauth_source="app")
    elif not (out["client_id"] and out["client_secret"] and out["refresh_token"]):
        # nothing complete in the environment: report the app's state, so "missing" names what to fix in the app
        out.update(client_id=client.get("client_id", ""), client_secret=client.get("client_secret", ""),
                   refresh_token=tok.get("refresh_token", ""), oauth_source="app")
    ids = customer_ids(db, user_id)
    if ids.get("customer_id"):
        out.update(customer_id=ids["customer_id"], login_customer_id=ids.get("login_customer_id") or "", ids_source="app")
    # Which sign-in: this account's service account file, else this account's Google Ads connection, else the environment's
    # service account file, else the environment's OAuth values (the behaviour before service accounts).
    app_oauth = out["oauth_source"] == "app" and bool(out["refresh_token"])
    if ids.get("service_account_file"):
        out.update(auth="service_account", service_account_file=clean_path(ids["service_account_file"]), sa_source="app")
    elif app_oauth or not out["service_account_file"]:
        out.update(auth="oauth", service_account_file="", sa_source=None)
    return out


def use(db: Session, user_id: int) -> dict:
    """Resolve the account's credentials and make them the current ones for this request or job."""
    creds = resolve(db, user_id)
    _creds.set(creds)
    return creds


def current() -> dict:
    return _creds.get() or env_credentials()


def missing(creds: dict | None = None) -> list[str]:
    c = creds or current()
    keys = ("service_account_file", "customer_id") if c.get("auth") == "service_account" else ("client_id", "client_secret", "refresh_token", "customer_id")
    return [PLAIN[k] for k in keys if not c.get(k)]


# ----------------------------------------------------------------------------- service account (JWT bearer flow)
def load_service_account(path: str) -> dict:
    """Read and check a service account JSON key. Errors never include any of the file's content."""
    p = Path(clean_path(path))
    if not clean_path(path) or not p.is_file():
        raise AdsError(f"The service account key file was not found: {p}. Check the path; the file must be on the computer that runs QRM.",
                       None, "SA_FILE_NOT_FOUND")
    bad = f"{p} is not a valid service account key. Download a JSON key for the service account in Google Cloud (IAM → Service accounts → Keys)."
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError):
        raise AdsError(bad, None, "SA_INVALID") from None
    if not isinstance(data, dict) or data.get("type") != "service_account":
        raise AdsError(bad + " (This file is not of type service_account.)", None, "SA_INVALID")
    if not all(isinstance(data.get(k), str) and data.get(k) for k in ("client_email", "private_key", "token_uri")):
        raise AdsError(bad + " (It lacks the client email, private key or token address.)", None, "SA_INVALID")
    uri = urlsplit(data["token_uri"])
    if uri.scheme != "https" or uri.hostname not in TOKEN_HOSTS:
        raise AdsError(bad + " (Its token address is not a Google address.)", None, "SA_INVALID")
    try:
        serialization.load_pem_private_key(data["private_key"].encode(), password=None)
    except (ValueError, TypeError):
        raise AdsError(bad + " (Its private key cannot be read.)", None, "SA_INVALID") from None
    return {"path": str(p), "mtime": p.stat().st_mtime_ns, "client_email": data["client_email"], "private_key": data["private_key"],
            "key_id": data.get("private_key_id") or "", "token_uri": data["token_uri"]}


def service_account_info(path: str) -> dict:
    """What the setup screen may show about a key file: never the key, the key ID or a token."""
    try:
        sa = load_service_account(path)
        return {"file": sa["path"], "valid": True, "client_email": sa["client_email"], "problem": None}
    except AdsError as exc:
        return {"file": clean_path(path), "valid": False, "client_email": None, "problem": exc.reason}


async def _sa_token(client: httpx.AsyncClient, c: dict) -> str:
    sa = load_service_account(c["service_account_file"])
    c["service_account_email"] = sa["client_email"]  # for error messages ("add this email as a user")
    key = (sa["path"], sa["mtime"], sa["client_email"], sa["key_id"])
    hit = _sa_tokens.get(key)
    if hit and hit[1] - TOKEN_MARGIN > time.time():
        return hit[0]
    now = int(time.time())
    assertion = jwt.encode({"iss": sa["client_email"], "scope": ADS_SCOPE, "aud": sa["token_uri"], "iat": now, "exp": now + 3600},
                           sa["private_key"], algorithm="RS256", headers={"kid": sa["key_id"]} if sa["key_id"] else None)
    try:
        r = await client.post(sa["token_uri"], data={"grant_type": JWT_GRANT, "assertion": assertion})
    except httpx.HTTPError as exc:
        raise AdsError(f"Could not reach Google to sign in ({type(exc).__name__}). Check the internet connection.") from None
    if r.status_code != 200:
        raise explain(r, c)
    tok = r.json()
    _sa_tokens[key] = (tok["access_token"], time.time() + int(tok.get("expires_in") or 3600))
    return tok["access_token"]


def _forget_sa_token(c: dict) -> None:
    for k in [k for k in _sa_tokens if k[0] == str(Path(clean_path(c.get("service_account_file"))))]:
        _sa_tokens.pop(k, None)


def _secrets(c: dict, extra: tuple[str, ...] = ()) -> list[str]:
    return [s for s in (c.get("client_secret"), c.get("refresh_token"), c.get("developer_token"), *extra) if s and len(s) >= 6]


def redact(text: str, c: dict, extra: tuple[str, ...] = ()) -> str:
    for s in _secrets(c, extra):
        text = text.replace(s, "[hidden]")
    return re.sub(r"ya29\.[\w.-]+", "[hidden]", text)  # any Google access token


# ----------------------------------------------------------------------------- errors in plain words
def _error_codes(body: dict) -> list[str]:
    err = body.get("error") if isinstance(body.get("error"), dict) else {}
    codes = []
    for d in err.get("details") or []:
        for e in d.get("errors") or []:
            codes += [str(v) for v in (e.get("errorCode") or {}).values()]
        if d.get("reason"):
            codes.append(str(d["reason"]))
    if err.get("status"):
        codes.append(str(err["status"]))
    return codes


def explain(r: httpx.Response, c: dict) -> AdsError:
    """Turn a Google refusal into one plain sentence that says what to do. Never includes a secret."""
    try:
        body = r.json()
    except ValueError:
        body = {}
    cid, version = c.get("customer_id") or "?", c.get("api_version") or DEFAULT_API_VERSION
    sa = c.get("auth") == "service_account"
    who = c.get("service_account_email") or "the service account"
    if r.request.url.host in TOKEN_HOSTS and r.request.url.path.endswith("/token") and sa:
        code = str(body.get("error") or "")
        reason = {
            "invalid_grant": "Google rejected the service account key: it may have been deleted or disabled in Google Cloud, or this computer's clock "
                             "is wrong. Create a new JSON key for the service account if needed.",
            "unauthorized_client": f"{who} is not allowed to request Google Ads access. Check the service account in Google Cloud.",
            "invalid_scope": "Google refused the Google Ads scope for this service account.",
        }.get(code, f"Google refused the service account sign-in (HTTP {r.status_code}, {code or 'no reason given'}).")
        return AdsError(reason, r.status_code, code or None)
    if str(r.request.url).startswith(TOKEN_URL):
        code = str(body.get("error") or "")
        reason = {
            "invalid_grant": "Google no longer accepts the saved Google Ads connection (it was revoked or expired). While the OAuth app "
                             "is in Testing mode Google expires the connection after 7 days. Click Connect Google Ads again.",
            "invalid_client": "Google does not recognise the OAuth client ID or secret saved in Settings. Copy them again from the Google Cloud console.",
            "unauthorized_client": "This OAuth client is not allowed to use this connection. Reconnect Google Ads with the same client.",
        }.get(code, f"Google refused to sign in to Google Ads (HTTP {r.status_code}, {code or 'no reason given'}). Click Connect Google Ads again.")
        return AdsError(reason, r.status_code, code or None)
    codes = _error_codes(body)
    joined = " ".join(codes)
    message = redact(str((body.get("error") or {}).get("message") or r.text)[:300], c)
    if r.status_code == 404:
        return AdsError(f"Google Ads API version {version} is not available. Set GOOGLE_ADS_API_VERSION to a supported version.", 404, "VERSION")
    rules = [
        ("ACCESS_TOKEN_SCOPE_INSUFFICIENT", "The Google connection does not include Google Ads access. Add the adwords scope to the OAuth consent "
                                            "screen, then click Connect Google Ads again."),
        ("SERVICE_DISABLED", f"The Google Ads API is not enabled in the Google Cloud project of your {'service account' if sa else 'OAuth client'}. "
                             "Enable it (APIs & Services → Library → Google Ads API), wait a few minutes, then retry."),
        ("DEVELOPER_TOKEN_PARAMETER_MISSING", "Google asked for a developer token for this request. Add GOOGLE_ADS_DEVELOPER_TOKEN to the "
                                              "environment (it is optional otherwise), restart, and retry."),
        ("DEVELOPER_TOKEN", "API access for this project is not approved for this kind of request (access level). Apply for Explorer access first; "
                            "if keyword ideas are still refused, apply for Basic access."),
        ("NOT_ALLOWLISTED", "API access for this project is not approved for this kind of request (access level). Apply for Explorer access first; "
                            "if keyword ideas are still refused, apply for Basic access."),
        ("USER_PERMISSION_DENIED", (f"{who} has not been added as a user of Google Ads account {cid}. In Google Ads open Admin → Access and security, "
                                    f"add {who} as a user (Read only is enough), then retry. If the account is reached through a manager account, "
                                    "add it there and enter the manager's ID as Manager ID.") if sa else
                                   f"The Google account you connected cannot open Google Ads customer {cid}. Check the customer ID; if you reach the "
                                   "account through a manager account, enter the manager's ID as Manager ID."),
        ("NOT_ADS_USER", (f"Google accepted the key, but {who} is not a user of any Google Ads account yet. A Google Ads administrator must open "
                          f"Admin → Access and security → Users → +, enter {who} and choose an access level (Read only is enough; "
                          "“Email only” does not work for service accounts). Then retry.") if sa else
                         "The Google account you connected is not a user of any Google Ads account. Sign in with an account that can open "
                         "Google Ads, or add it as a user in Google Ads (Admin → Access and security)."),
        ("CUSTOMER_NOT_ENABLED", f"Google Ads customer {cid} is not active (cancelled, or set-up not finished)."),
        ("CUSTOMER_NOT_FOUND", f"Google Ads customer {cid} does not exist. Check the 10-digit customer ID."),
        ("INVALID_CUSTOMER_ID", f"{cid} is not a valid Google Ads customer ID. Use the 10-digit number shown at the top of Google Ads."),
        ("RESOURCE_EXHAUSTED", "Google Ads API quota for today is used up. Try again later."),
        ("RESOURCE_TEMPORARILY_EXHAUSTED", "Google Ads is rate-limiting requests. Wait a minute and try again."),
        ("UNAUTHENTICATED", "Google did not accept the service account sign-in. Check the key file and retry." if sa else
                            "Google did not accept the Google Ads sign-in. Click Connect Google Ads again."),
    ]
    for key, reason in rules:
        if key in joined:
            return AdsError(reason, r.status_code, key)
    if r.status_code == 401:
        return AdsError(rules[-1][1], 401, "UNAUTHENTICATED")
    if r.status_code == 403 and sa and ("PERMISSION_DENIED" in joined or not codes):
        return AdsError(rules[[k for k, _ in rules].index("USER_PERMISSION_DENIED")][1], 403, "USER_PERMISSION_DENIED")
    return AdsError(f"Google Ads refused the request (HTTP {r.status_code}{', ' + joined if joined else ''}): {message}", r.status_code, codes[0] if codes else None)


# ----------------------------------------------------------------------------- API calls
async def _headers(client: httpx.AsyncClient, c: dict) -> dict:
    if missing(c):
        raise AdsError("Google Ads is not set up. Missing: " + "; ".join(missing(c)) + ".", None, "MISSING")
    if c.get("auth") == "service_account":
        return _extra_headers({"Authorization": f"Bearer {await _sa_token(client, c)}"}, c)
    try:
        tok = await client.post(TOKEN_URL, data={"grant_type": "refresh_token", "client_id": c["client_id"], "client_secret": c["client_secret"],
                                                 "refresh_token": c["refresh_token"]})
    except httpx.HTTPError as exc:
        raise AdsError(f"Could not reach Google to sign in ({type(exc).__name__}). Check the internet connection.") from None
    if tok.status_code != 200:
        raise explain(tok, c)
    return _extra_headers({"Authorization": f"Bearer {tok.json()['access_token']}"}, c)


def _extra_headers(headers: dict, c: dict) -> dict:
    if c.get("developer_token"):  # optional: Google no longer requires it
        headers["developer-token"] = c["developer_token"]
    if c.get("login_customer_id"):  # optional: only for accounts reached through a manager account
        headers["login-customer-id"] = c["login_customer_id"]
    return headers


async def _post(client: httpx.AsyncClient, c: dict, headers: dict, path: str, body: dict) -> dict:
    url = f"{API_BASE}/{c.get('api_version') or DEFAULT_API_VERSION}/{path}"
    try:
        r = await client.post(url, headers=headers, json=body)
    except httpx.HTTPError as exc:
        raise AdsError(f"Could not reach the Google Ads API ({type(exc).__name__}).") from None
    if r.status_code != 200:
        if r.status_code == 401 and c.get("auth") == "service_account":
            _forget_sa_token(c)  # revoked early: sign in again on the next call
        raise explain(r, c)
    return r.json()


def _micros(v) -> float | None:
    return round(int(v) / 1e6, 2) if v not in (None, "") else None


def _int(v) -> int | None:
    return int(v) if v not in (None, "") else None


def parse_metrics(m: dict) -> dict:
    """Google's metrics as they are: ``None`` where Google gave no value (a real 0 from Google stays 0)."""
    monthly = []
    for x in m.get("monthlySearchVolumes") or []:
        month = MONTHS.get(str(x.get("month")), _int(x.get("month")) if str(x.get("month", "")).isdigit() else None)
        if x.get("year") and month:
            monthly.append({"year": int(x["year"]), "month": month, "searches": _int(x.get("monthlySearches"))})
    monthly.sort(key=lambda p: (p["year"], p["month"]))
    return {"volume": _int(m.get("avgMonthlySearches")), "monthly": monthly[-12:], "competition": m.get("competition") if m.get("competition") not in (None, "UNSPECIFIED", "UNKNOWN") else None,
            "competition_index": _int(m.get("competitionIndex")), "bid_low": _micros(m.get("lowTopOfPageBidMicros")),
            "bid_high": _micros(m.get("highTopOfPageBidMicros"))}


def _targets(country: str, lang: str, geo_ids: list[int] | None, lang_id: int | None) -> dict:
    if geo_ids is None and country not in GEO:
        raise AdsError(f"No Google Ads location for country '{country}'.")
    if lang_id is None and lang not in LANG:
        raise AdsError(f"No Google Ads language for '{lang}'.")
    return {"language": f"languageConstants/{lang_id or LANG[lang]}",
            "geoTargetConstants": [f"geoTargetConstants/{g}" for g in (geo_ids or [GEO[country]])], "keywordPlanNetwork": NETWORK}


async def ads_ideas(client: httpx.AsyncClient, seeds: list[str], urls: list[str], country: str = "us", lang: str = "en",
                    geo_ids: list[int] | None = None, lang_id: int | None = None) -> dict:
    """Keyword Planner ideas for keyword seeds (20 per request, Google's limit) and URL seeds."""
    c = current()
    headers = await _headers(client, c)
    base = _targets(country, lang, geo_ids, lang_id)
    path = f"customers/{c['customer_id']}:generateKeywordIdeas"
    out: dict = {}
    seeds = list(dict.fromkeys(s for s in seeds if s))
    requests = [{"keywordSeed": {"keywords": seeds[i:i + 20]}} for i in range(0, min(len(seeds), 60), 20)] + [{"urlSeed": {"url": u}} for u in urls[:4]]
    for seed in requests:
        data = await _post(client, c, headers, path, base | seed | {"pageSize": 1000})
        for i in data.get("results", []):
            out[" ".join(i["text"].lower().split())] = parse_metrics(i.get("keywordIdeaMetrics") or {})
    return out


async def ads_historical(client: httpx.AsyncClient, keywords: list[str], geo_ids: list[int], lang_id: int) -> dict:
    """Metrics for exact keywords (for example Search Console queries or autocomplete suggestions)."""
    c = current()
    headers = await _headers(client, c)
    base = _targets("us", "en", geo_ids, lang_id)
    out: dict = {}
    kws = list(dict.fromkeys(" ".join(k.lower().split()) for k in keywords if k and len(k) <= 80 and len(k.split()) <= 10))
    for i in range(0, len(kws), 1000):
        data = await _post(client, c, headers, f"customers/{c['customer_id']}:generateKeywordHistoricalMetrics",
                           base | {"keywords": kws[i:i + 1000]})
        for row in data.get("results", []):
            metrics = parse_metrics(row.get("keywordMetrics") or {})
            for text in [row.get("text", "")] + list(row.get("closeVariants") or []):
                key = " ".join(str(text).lower().split())
                if key in kws and key not in out:
                    out[key] = metrics
    return out


async def suggest_location(client: httpx.AsyncClient, name: str, country_code: str = "US", locale: str = "en") -> list[dict]:
    """Google's own location lookup, used to confirm the location ID before researching."""
    c = current()
    headers = await _headers(client, c)
    version = c.get("api_version") or DEFAULT_API_VERSION
    try:
        r = await client.post(f"{API_BASE}/{version}/geoTargetConstants:suggest", headers=headers,
                              json={"locale": locale, "countryCode": country_code, "locationNames": {"names": [name]}})
    except httpx.HTTPError as exc:
        raise AdsError(f"Could not reach the Google Ads API ({type(exc).__name__}).") from None
    if r.status_code != 200:
        if r.status_code == 401 and c.get("auth") == "service_account":
            _forget_sa_token(c)
        raise explain(r, c)
    out = []
    for s in r.json().get("geoTargetConstantSuggestions", []):
        g = s.get("geoTargetConstant") or {}
        out.append({"id": _int(g.get("id")), "name": g.get("name"), "canonical_name": g.get("canonicalName"), "type": g.get("targetType"),
                    "status": g.get("status")})
    return out


def source_line(c: dict | None = None, location: dict | None = None, language: dict | None = None) -> dict:
    """Where the Google Ads figures came from: the project's market (location and language) and when."""
    c = c or current()
    location, language = location or {"name": None, "id": None}, language or {"name": None, "id": None}
    return {"name": "Google Ads API (Keyword Planner)", "api_version": c.get("api_version") or DEFAULT_API_VERSION, "location": location["name"],
            "location_id": location["id"], "language": language["name"], "language_id": language.get("id"), "network": "Google Search",
            "retrieved_at": datetime.now(UTC).isoformat(timespec="seconds")}


# ----------------------------------------------------------------------------- trend direction (Google Ads history)
def monthly_direction(monthly: list[dict]) -> str | None:
    """Rising / stable / declining / seasonal from Google Ads' 12-month history: last 3 months against the 3 before;
    "seasonal" when the recent level is steady but one part of the year peaks at least 1.8x the yearly average."""
    vals = [p["searches"] for p in monthly if p.get("searches") is not None]
    if len(vals) < 6 or not any(vals[-6:]):
        return None
    recent, before = sum(vals[-3:]) / 3, sum(vals[-6:-3]) / 3
    if before == 0:
        return "rising" if recent > 0 else None
    out = "rising" if recent > before * 1.2 else "declining" if recent < before * 0.8 else "stable"
    if out == "stable" and len(vals) >= 12 and max(vals) >= 1.8 * (sum(vals) / len(vals)):
        return "seasonal"
    return out
