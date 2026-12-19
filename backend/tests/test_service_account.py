"""Google Ads sign-in with a service account key file (JWT bearer flow). All Google responses are mocked."""
import asyncio
import json
import logging
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

EMAIL = "qrm-ads@qrm-project.iam.gserviceaccount.com"
TOKEN_URI = "https://oauth2.googleapis.com/token"
KID = "kid-0123456789abcdef"
ACCESS = "ya29.c.service-account-access-token"
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = _KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
PUBLIC = _KEY.public_key()
KEY_BODY = PEM.splitlines()[5]  # a line from the middle of the private key


def key_file(**over) -> str:
    data = {"type": "service_account", "project_id": "qrm-project", "private_key_id": KID, "private_key": PEM, "client_email": EMAIL,
            "client_id": "1234", "token_uri": TOKEN_URI, **over}
    p = Path(tempfile.mkdtemp(prefix="seotk-sa-")) / "key.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return str(p)


@pytest.fixture(autouse=True)
def clean(client, monkeypatch):  # ``client`` starts the app, which creates the test database
    from app.integrations import keyword_data as kd
    kd._sa_tokens.clear()
    for name in kd.REQUIRED + (kd.SA_ENV, "GOOGLE_ADS_DEVELOPER_TOKEN", "GOOGLE_ADS_LOGIN_CUSTOMER_ID", "GOOGLE_ADS_API_VERSION"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(kd, "dotenv_values", None)
    yield
    kd._sa_tokens.clear()
    from app.db import session_scope
    from app.models import Setting
    with session_scope() as db:
        for key in ("google_ads", "gsc"):
            row = db.get(Setting, key)
            if row is not None:
                db.delete(row)


class Google:
    """A mocked Google: token endpoint plus Google Ads endpoints."""

    def __init__(self, ads_status: int = 200, ads_body: dict | None = None, token_status: int = 200, token_body: dict | None = None):
        self.tokens: list[dict] = []
        self.ads: list[httpx.Request] = []
        self.ads_status, self.ads_body = ads_status, ads_body
        self.token_status, self.token_body = token_status, token_body
        self.n = 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.url.host == "oauth2.googleapis.com":
            self.tokens.append({k: v[0] for k, v in parse_qs(req.content.decode()).items()})
            self.n += 1
            return httpx.Response(self.token_status, json=self.token_body or {"access_token": f"{ACCESS}-{self.n}", "expires_in": 3599, "token_type": "Bearer"})
        self.ads.append(req)
        if self.ads_status != 200:
            return httpx.Response(self.ads_status, json=self.ads_body or {})
        if req.url.path.endswith("geoTargetConstants:suggest"):
            return httpx.Response(200, json={"geoTargetConstantSuggestions": [{"geoTargetConstant": {"id": "1016367", "name": "Chicago",
                                  "canonicalName": "Chicago,Illinois,United States", "targetType": "City", "status": "ENABLED"}}]})
        return httpx.Response(200, json={"results": [{"text": "seo agency chicago", "keywordIdeaMetrics": {"avgMonthlySearches": "880", "competition": "HIGH",
                                         "competitionIndex": "87", "lowTopOfPageBidMicros": "4120000", "highTopOfPageBidMicros": "21500000"}}]})


def creds(path: str, **over) -> dict:
    return {"auth": "service_account", "service_account_file": path, "customer_id": "1234567890", "login_customer_id": "", "api_version": "v26",
            "developer_token": "", **over}


def ideas(google: Google, c: dict) -> dict:
    from app.integrations import keyword_data as kd

    async def go():
        kd._creds.set(c)
        async with httpx.AsyncClient(transport=httpx.MockTransport(google)) as client:
            return await kd.ads_ideas(client, ["seo agency chicago"], [], geo_ids=[1016367], lang_id=1000)

    return asyncio.run(go())


def _mock_app_http(monkeypatch, handler):
    real = httpx.AsyncClient

    def factory(*a, **k):
        k["transport"] = httpx.MockTransport(handler)
        return real(*a, **k)

    monkeypatch.setattr(httpx, "AsyncClient", factory)


# ============================================================================ token request, caching, refresh
def test_token_request_is_a_signed_jwt_bearer_assertion():
    g = Google()
    out = ideas(g, creds(key_file()))
    assert out["seo agency chicago"]["volume"] == 880 and out["seo agency chicago"]["bid_high"] == 21.5
    assert len(g.tokens) == 1 and g.tokens[0]["grant_type"] == "urn:ietf:params:oauth:grant-type:jwt-bearer"
    assertion = g.tokens[0]["assertion"]
    claims = jwt.decode(assertion, PUBLIC, algorithms=["RS256"], audience=TOKEN_URI)  # signed with the key file's private key
    assert claims["iss"] == EMAIL and claims["scope"] == "https://www.googleapis.com/auth/adwords" and claims["exp"] - claims["iat"] == 3600
    assert jwt.get_unverified_header(assertion) == {"alg": "RS256", "kid": KID, "typ": "JWT"}
    assert g.ads[0].headers["authorization"] == f"Bearer {ACCESS}-1"
    assert "developer-token" not in g.ads[0].headers and "login-customer-id" not in g.ads[0].headers  # both optional


def test_token_is_cached_until_shortly_before_it_expires(monkeypatch):
    from app.integrations import keyword_data as kd
    g, c = Google(), creds(key_file(), login_customer_id="9998887777")
    ideas(g, c)
    ideas(g, c)
    assert len(g.tokens) == 1 and [r.headers["authorization"] for r in g.ads] == [f"Bearer {ACCESS}-1"] * 2
    assert g.ads[0].headers["login-customer-id"] == "9998887777"
    now = time.time()
    monkeypatch.setattr(kd.time, "time", lambda: now + 3599 - kd.TOKEN_MARGIN + 1)  # inside the renewal margin: expired for us
    ideas(g, c)
    assert len(g.tokens) == 2 and g.ads[-1].headers["authorization"] == f"Bearer {ACCESS}-2"


def test_a_token_refused_by_google_ads_is_dropped_and_renewed():
    from app.integrations import keyword_data as kd
    g, c = Google(ads_status=401, ads_body={"error": {"code": 401, "status": "UNAUTHENTICATED"}}), creds(key_file())
    with pytest.raises(kd.AdsError, match="service account sign-in"):
        ideas(g, c)
    g.ads_status = 200
    ideas(g, c)
    assert len(g.tokens) == 2


def test_a_replaced_key_file_gets_a_new_token():
    import os
    g, path = Google(), key_file()
    ideas(g, creds(path))
    st = os.stat(path)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    ideas(g, creds(path))
    assert len(g.tokens) == 2


# ============================================================================ which sign-in is used
def test_without_a_service_account_the_oauth_refresh_token_flow_is_unchanged(client, auth, monkeypatch):
    from app.db import session_scope
    from app.integrations import keyword_data as kd
    for name, v in zip(kd.REQUIRED, ("cid", "csecret", "rtoken", "1234567890"), strict=True):
        monkeypatch.setenv(name, v)
    uid = client.get("/api/auth/me", headers=auth).json()["id"]
    with session_scope() as db:
        c = kd.resolve(db, uid)
    assert c["auth"] == "oauth" and kd.missing(c) == []
    g = Google()
    ideas(g, c)
    assert g.tokens[0]["grant_type"] == "refresh_token" and g.tokens[0]["refresh_token"] == "rtoken"


def test_sign_in_precedence(client, auth, monkeypatch):
    from app.db import session_scope
    from app.integrations import keyword_data as kd
    from app.services.settings_store import set_private, set_setting
    uid = client.get("/api/auth/me", headers=auth).json()["id"]
    env_file = key_file()
    monkeypatch.setenv(kd.SA_ENV, f'"{env_file}"')  # quotes as pasted from Windows "Copy as path"
    with session_scope() as db:
        c = kd.resolve(db, uid)
        assert (c["auth"], c["service_account_file"], c["sa_source"]) == ("service_account", env_file, "environment")
        set_setting(db, "gsc", {"client_id": "app-client", "client_secret": "app-secret"})
        set_private(db, f"ads_tokens:{uid}", {"refresh_token": "app-refresh"})
    with session_scope() as db:
        assert kd.resolve(db, uid)["auth"] == "oauth"  # this account's own browser connection beats the environment
    app_file = key_file()
    assert client.put("/api/google-ads/service-account", headers=auth, json={"path": app_file}).status_code == 200
    with session_scope() as db:
        c = kd.resolve(db, uid)
        assert (c["auth"], c["service_account_file"], c["sa_source"]) == ("service_account", app_file, "app")  # its own key file comes first
        set_private(db, f"ads_tokens:{uid}", {})


def test_key_file_path_is_per_account_and_admin_only(client, auth):
    from app.db import session_scope
    from app.integrations import keyword_data as kd
    path = key_file()
    assert client.put("/api/google-ads/service-account", headers=auth, json={"path": path}).json()["auth"] == "service_account"
    r = client.post("/api/auth/register", json={"email": "sa-member@example.com", "password": "member password 123"})
    if r.status_code == 409:
        r = client.post("/api/auth/login", json={"email": "sa-member@example.com", "password": "member password 123"})
    member = {"Authorization": f"Bearer {r.json()['access_token']}"}
    mid = client.get("/api/auth/me", headers=member).json()["id"]
    with session_scope() as db:
        assert kd.resolve(db, mid)["auth"] == "oauth" and kd.resolve(db, mid)["service_account_file"] == ""  # never the admin's key
    st = client.get("/api/google-ads/status", headers=member).json()
    assert st["auth"] == "oauth" and st["service_account"] is None and st["can_set_key_file"] is False
    deny = client.put("/api/google-ads/service-account", headers=member, json={"path": path})
    assert deny.status_code == 403 and "administrator" in deny.json()["detail"]
    # saving customer IDs keeps the key file, and removing the key file keeps the customer IDs
    client.put("/api/google-ads/settings", headers=auth, json={"customer_id": "123-456-7890"})
    st = client.get("/api/google-ads/status", headers=auth).json()
    assert st["service_account_file_saved"] == path and st["customer_id"] == "1234567890"
    st = client.put("/api/google-ads/service-account", headers=auth, json={"path": ""}).json()
    assert st["service_account_file_saved"] is None and st["customer_id"] == "1234567890" and st["auth"] == "oauth"


def test_missing_messages_for_a_service_account():
    from app.integrations import keyword_data as kd
    assert kd.missing(creds(key_file(), customer_id="")) == [kd.PLAIN["customer_id"]]
    assert kd.missing(creds("", customer_id="")) == [kd.PLAIN["service_account_file"], kd.PLAIN["customer_id"]]
    assert "client_id" not in " ".join(kd.missing(creds(key_file())))


def test_setup_check_and_live_test_work_with_a_service_account(client, auth, crawled, monkeypatch):
    path = key_file()
    client.put("/api/google-ads/service-account", headers=auth, json={"path": path})
    sid = crawled["site"]["id"]
    status = client.get(f"/api/sites/{sid}/keyword-research/status", headers=auth).json()["Google Ads"]
    assert status.startswith("Missing: Google Ads customer ID")  # login (manager) ID stays optional; the key file counts as signed in
    client.put("/api/google-ads/settings", headers=auth, json={"customer_id": "1234567890"})
    assert client.get(f"/api/sites/{sid}/keyword-research/status", headers=auth).json()["Google Ads"].startswith(f"Connected with service account {EMAIL}")
    g = Google()
    _mock_app_http(monkeypatch, g)
    client.put(f"/api/sites/{sid}/market", headers=auth, json={"country": "us", "lang": "en", "location": {"id": 1016367, "name": "Chicago", "type": "City"}})
    try:
        out = client.post(f"/api/sites/{sid}/google-ads/test", headers=auth).json()
    finally:
        client.put(f"/api/sites/{sid}/market", headers=auth, json={})
    assert out["ok"] is True and out["location_check"]["id"] == 1016367 and out["counts"]["with_average_monthly_searches"] == 1
    assert len(g.tokens) == 1  # one token for the location lookup and the keyword ideas
    st = client.get("/api/google-ads/status", headers=auth).json()
    assert st["service_account"] == {"file": path, "valid": True, "client_email": EMAIL, "problem": None, "source": "app"}


# ============================================================================ secrets
def test_no_secret_in_any_response_or_log(client, auth, crawled, monkeypatch, caplog):
    path = key_file()
    content = Path(path).read_text(encoding="utf-8")
    caplog.set_level(logging.DEBUG)
    sid = crawled["site"]["id"]
    bodies = [client.put("/api/google-ads/service-account", headers=auth, json={"path": path}).text,
              client.put("/api/google-ads/settings", headers=auth, json={"customer_id": "1234567890"}).text]
    # Google refuses and echoes the access token in its message
    g = Google(ads_status=403, ads_body={"error": {"code": 403, "status": "PERMISSION_DENIED", "message": f"denied for {ACCESS}-1"}})
    _mock_app_http(monkeypatch, g)
    bodies += [client.post(f"/api/sites/{sid}/google-ads/test", headers=auth).text, client.get("/api/google-ads/status", headers=auth).text,
               client.get(f"/api/sites/{sid}/keyword-research/status", headers=auth).text, client.get("/api/settings", headers=auth).text]
    # an invalid file: its content must not appear in the error
    bad = Path(tempfile.mkdtemp()) / "bad.json"
    bad.write_text('{"type": "service_account", "private_key": "' + KEY_BODY + '", "client_email": "x@y", "token_uri": "' + TOKEN_URI + '"}', encoding="utf-8")
    bodies.append(client.put("/api/google-ads/service-account", headers=auth, json={"path": str(bad)}).text)
    assert json.loads(bodies[2])["ok"] is False
    for secret in (KEY_BODY, "PRIVATE KEY", KID, f"{ACCESS}-1", content[:60], "private_key"):
        for b in bodies:
            assert secret not in b, secret
        assert secret not in caplog.text, secret


# ============================================================================ errors in plain words
@pytest.mark.parametrize("make,expect", [
    (lambda: str(Path(tempfile.mkdtemp()) / "nope.json"), "was not found"),
    (lambda: _write("not json at all"), "is not a valid service account key"),
    (lambda: _write(json.dumps({"type": "authorized_user", "client_id": "x"})), "not of type service_account"),
    (lambda: key_file(private_key="-----BEGIN PRIVATE KEY-----\nnot a key\n-----END PRIVATE KEY-----\n"), "private key cannot be read"),
    (lambda: key_file(token_uri="https://evil.example/token"), "not a Google address"),
    (lambda: key_file(client_email=""), "lacks the client email"),
])
def test_key_file_problems_are_explained(make, expect):
    from app.integrations import keyword_data as kd
    with pytest.raises(kd.AdsError, match=expect):
        kd.load_service_account(make())


def _write(text: str) -> str:
    p = Path(tempfile.mkdtemp()) / "k.json"
    p.write_text(text, encoding="utf-8")
    return str(p)


def test_saving_a_bad_key_file_is_refused_with_the_reason(client, auth):
    r = client.put("/api/google-ads/service-account", headers=auth, json={"path": "C:/does/not/exist/key.json"})
    assert r.status_code == 422 and "was not found" in r.json()["detail"]


@pytest.mark.parametrize("status,body,expect", [
    (403, {"error": {"status": "PERMISSION_DENIED", "details": [{"errors": [{"errorCode": {"authorizationError": "USER_PERMISSION_DENIED"}}]}]}},
     f"{EMAIL} has not been added as a user of Google Ads account 1234567890"),
    (403, {"error": {"code": 403, "status": "PERMISSION_DENIED", "message": "The caller does not have permission"}}, "Access and security"),
    (400, {"error": {"status": "INVALID_ARGUMENT", "details": [{"errors": [{"errorCode": {"requestError": "INVALID_CUSTOMER_ID"}}]}]}},
     "1234567890 is not a valid Google Ads customer ID"),
    (403, {"error": {"status": "PERMISSION_DENIED", "details": [{"errors": [{"errorCode": {"authorizationError": "CUSTOMER_NOT_FOUND"}}]}]}},
     "customer 1234567890 does not exist"),
    (403, {"error": {"status": "PERMISSION_DENIED", "details": [{"reason": "SERVICE_DISABLED"}]}}, "not enabled in the Google Cloud project of your service account"),
])
def test_google_ads_refusals_for_a_service_account(status, body, expect):
    from app.integrations import keyword_data as kd
    with pytest.raises(kd.AdsError) as err:
        ideas(Google(ads_status=status, ads_body=body), creds(key_file()))
    assert expect in err.value.reason


def test_rejected_key_is_explained():
    from app.integrations import keyword_data as kd
    with pytest.raises(kd.AdsError, match="rejected the service account key"):
        ideas(Google(token_status=400, token_body={"error": "invalid_grant", "error_description": "Invalid JWT Signature."}), creds(key_file()))
