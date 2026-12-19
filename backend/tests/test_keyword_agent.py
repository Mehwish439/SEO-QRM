"""AI Keyword Research: Google Ads connection and data, keyword quality, competitors, recommendations, exports, migration."""
import asyncio
import json
import logging
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx
import pytest

from tests.conftest import wait_for_job

SECRET = "super-secret-client-value-123"
REFRESH = "1//refresh-token-that-must-stay-private"
DEV = "developer-token-private-456"


def _user(client, email: str) -> tuple[dict, int]:
    r = client.post("/api/auth/register", json={"email": email, "password": "member password 123"})
    if r.status_code == 409:
        r = client.post("/api/auth/login", json={"email": email, "password": "member password 123"})
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    return h, client.get("/api/auth/me", headers=h).json()["id"]


@pytest.fixture
def oauth_client(client, auth):
    """A Google OAuth client saved in Settings (as for Search Console); removed afterwards."""
    assert client.put("/api/settings", headers=auth, json={"gsc": {"client_id": "cid.apps.googleusercontent.com", "client_secret": SECRET}}).status_code == 200
    yield
    from app.db import session_scope
    from app.models import Setting
    with session_scope() as db:
        for key in ("gsc", "google_ads"):
            row = db.get(Setting, key)
            if row is not None:
                db.delete(row)


@pytest.fixture
def no_ads_env(monkeypatch):
    from app.integrations import keyword_data
    for name in keyword_data.REQUIRED + ("GOOGLE_ADS_DEVELOPER_TOKEN", "GOOGLE_ADS_LOGIN_CUSTOMER_ID", "GOOGLE_ADS_API_VERSION"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(keyword_data, "dotenv_values", None)


def _mock_google(monkeypatch, handler):
    """Route every httpx.AsyncClient made by the app through ``handler`` (no network)."""
    real = httpx.AsyncClient

    def factory(*a, **k):
        k["transport"] = httpx.MockTransport(handler)
        return real(*a, **k)

    monkeypatch.setattr(httpx, "AsyncClient", factory)


def _private(key: str) -> dict:
    from app.db import session_scope
    from app.services.settings_store import get_private
    with session_scope() as db:
        return get_private(db, key)


def _set_private(key: str, value: dict) -> None:
    from app.db import session_scope
    from app.services.settings_store import set_private
    with session_scope() as db:
        set_private(db, key, value)


# ============================================================================ OAuth: Search Console unchanged, Ads separate
def test_search_console_connect_and_exchange_unchanged(client, auth, oauth_client, monkeypatch):
    from app.integrations import gsc
    uid = client.get("/api/auth/me", headers=auth).json()["id"]
    _set_private(f"ads_tokens:{uid}", {"refresh_token": "ads-existing"})
    url = client.get("/api/gsc/auth-url", headers=auth).json()["url"]
    assert "webmasters.readonly" in url and "adwords" not in url and "%2Fapi%2Fgsc%2Fcallback" in url

    _mock_google(monkeypatch, lambda req: httpx.Response(200, json={"access_token": "ya29.gsc", "refresh_token": "gsc-refresh", "expires_in": 3600}))
    r = client.post("/api/gsc/exchange", headers=auth, json={"code": "c", "state": gsc.issue_state(uid)})
    assert r.status_code == 200 and r.json() == {"connected": True, "kind": "gsc"}
    assert _private(f"gsc_tokens:{uid}")["refresh_token"] == "gsc-refresh"
    assert _private(f"ads_tokens:{uid}") == {"refresh_token": "ads-existing"}  # the Ads connection is untouched
    assert client.get("/api/gsc/status", headers=auth).json()["connected"] is True
    _set_private(f"gsc_tokens:{uid}", {})
    _set_private(f"ads_tokens:{uid}", {})


def test_ads_tokens_are_stored_separately_from_search_console(client, auth, oauth_client, monkeypatch):
    from app.integrations import gsc
    uid = client.get("/api/auth/me", headers=auth).json()["id"]
    _set_private(f"gsc_tokens:{uid}", {"refresh_token": "gsc-existing", "access_token": "ya29.keep"})
    url = client.get("/api/google-ads/auth-url", headers=auth).json()["url"]
    assert "auth%2Fadwords" in url and "%2Fapi%2Fgsc%2Fcallback" in url  # same redirect URI as Search Console
    _mock_google(monkeypatch, lambda req: httpx.Response(200, json={"access_token": "ya29.ads", "refresh_token": "ads-refresh", "expires_in": 3600}))
    r = client.post("/api/gsc/exchange", headers=auth, json={"code": "c", "state": gsc.issue_state(uid, kind="ads")})
    assert r.json() == {"connected": True, "kind": "ads"}
    assert _private(f"ads_tokens:{uid}")["refresh_token"] == "ads-refresh"
    assert _private(f"gsc_tokens:{uid}") == {"refresh_token": "gsc-existing", "access_token": "ya29.keep"}
    st = client.get("/api/google-ads/status", headers=auth).json()
    assert st["connected"] is True and st["connected_via"] == "app"
    # disconnecting Google Ads leaves Search Console connected
    assert client.post("/api/google-ads/disconnect", headers=auth).json()["connected"] is False
    assert _private(f"gsc_tokens:{uid}")["refresh_token"] == "gsc-existing"
    _set_private(f"gsc_tokens:{uid}", {})


def test_state_tokens_are_bound_to_kind_and_user(client):
    from app.integrations import gsc
    from app.security.auth import create_access_token
    _, a = _user(client, "kind-a@example.com")
    _, b = _user(client, "kind-b@example.com")
    assert gsc.consume_state(gsc.issue_state(a, kind="ads"), a) == "ads"
    assert gsc.consume_state(gsc.issue_state(a), a) == "gsc"
    with pytest.raises(gsc.GscForbidden):
        gsc.consume_state(gsc.issue_state(a, kind="ads"), b)  # another user
    # a state whose signed kind differs from the flow that was started is refused
    state = gsc.issue_state(a, kind="ads")
    nonce = next(n for n, v in gsc._pending.items() if v[0] == a and v[2] == "ads")
    forged = create_access_token(a, purpose="gsc_oauth", minutes=5, nonce=nonce, kind="gsc")
    with pytest.raises(gsc.GscForbidden):
        gsc.consume_state(forged, a)
    with pytest.raises(gsc.GscForbidden):
        gsc.consume_state(state, a)  # the nonce was used up by the refused attempt: no replay either
    with pytest.raises(ValueError):
        gsc.issue_state(a, kind="other")


def test_ads_state_from_another_account_is_refused_by_the_api(client):
    from app.integrations import gsc
    _, a = _user(client, "kind-c@example.com")
    other, _ = _user(client, "kind-d@example.com")
    assert client.post("/api/gsc/exchange", headers=other, json={"code": "x", "state": gsc.issue_state(a, kind="ads")}).status_code == 403


# ============================================================================ credentials: precedence, isolation, secrets
def test_app_settings_take_precedence_over_the_environment(client, auth, oauth_client, monkeypatch):
    from app.db import session_scope
    from app.integrations import keyword_data as kd
    monkeypatch.setenv("GOOGLE_ADS_CLIENT_ID", "env-client")
    monkeypatch.setenv("GOOGLE_ADS_CLIENT_SECRET", "env-secret")
    monkeypatch.setenv("GOOGLE_ADS_REFRESH_TOKEN", "env-refresh")
    monkeypatch.setenv("GOOGLE_ADS_CUSTOMER_ID", "111-111-1111")
    uid = client.get("/api/auth/me", headers=auth).json()["id"]
    with session_scope() as db:
        env_only = kd.resolve(db, uid)
    assert (env_only["client_id"], env_only["refresh_token"], env_only["customer_id"], env_only["oauth_source"]) == ("env-client", "env-refresh", "1111111111", "environment")
    _set_private(f"ads_tokens:{uid}", {"refresh_token": "app-refresh"})
    assert client.put("/api/google-ads/settings", headers=auth, json={"customer_id": "222-222-2222", "login_customer_id": "333-333-3333"}).status_code == 200
    with session_scope() as db:
        app_first = kd.resolve(db, uid)
    assert (app_first["client_id"], app_first["client_secret"], app_first["refresh_token"]) == ("cid.apps.googleusercontent.com", SECRET, "app-refresh")
    assert (app_first["customer_id"], app_first["login_customer_id"], app_first["oauth_source"]) == ("2222222222", "3333333333", "app")
    _set_private(f"ads_tokens:{uid}", {})


def test_customer_id_validation(client, auth):
    assert client.put("/api/google-ads/settings", headers=auth, json={"customer_id": "123-45"}).status_code == 422
    assert client.put("/api/google-ads/settings", headers=auth, json={"customer_id": "abc-def-ghij"}).status_code == 422
    assert client.put("/api/google-ads/settings", headers=auth, json={"customer_id": ""}).status_code == 422
    r = client.put("/api/google-ads/settings", headers=auth, json={"customer_id": "123 456 7890", "login_customer_id": ""})
    assert r.status_code == 200 and r.json()["customer_id"] == "1234567890" and r.json()["login_customer_id"] is None


def test_two_users_never_share_credentials(client, oauth_client, no_ads_env):
    from app.db import session_scope
    from app.integrations import keyword_data as kd
    ha, a = _user(client, "creds-a@example.com")
    hb, b = _user(client, "creds-b@example.com")
    _set_private(f"ads_tokens:{a}", {"refresh_token": "token-a"})
    client.put("/api/google-ads/settings", headers=ha, json={"customer_id": "1000000001"})
    with session_scope() as db:
        assert kd.resolve(db, b)["refresh_token"] == "" and kd.resolve(db, b)["customer_id"] == ""
    assert client.get("/api/google-ads/status", headers=hb).json()["connected"] is False
    _set_private(f"ads_tokens:{b}", {"refresh_token": "token-b"})
    client.put("/api/google-ads/settings", headers=hb, json={"customer_id": "2000000002"})

    async def job(uid):
        with session_scope() as db:
            kd.use(db, uid)
        await asyncio.sleep(0.01)  # the other job runs meanwhile
        return kd.current()["refresh_token"], kd.current()["customer_id"]

    async def both():
        return await asyncio.gather(job(a), job(b), job(a))

    assert asyncio.run(both()) == [("token-a", "1000000001"), ("token-b", "2000000002"), ("token-a", "1000000001")]
    _set_private(f"ads_tokens:{a}", {})
    _set_private(f"ads_tokens:{b}", {})


def test_no_response_or_log_contains_a_secret(client, auth, crawled, oauth_client, monkeypatch, caplog):
    uid = client.get("/api/auth/me", headers=auth).json()["id"]
    monkeypatch.setenv("GOOGLE_ADS_DEVELOPER_TOKEN", DEV)
    _set_private(f"ads_tokens:{uid}", {"refresh_token": REFRESH, "access_token": "ya29.private-access"})
    client.put("/api/google-ads/settings", headers=auth, json={"customer_id": "1234567890"})

    def handler(req):  # Google echoes secrets back in its error text: they must not reach the user or the log
        if "oauth2" in req.url.host:
            return httpx.Response(200, json={"access_token": "ya29.fresh-access-token"})
        return httpx.Response(403, json={"error": {"code": 403, "status": "PERMISSION_DENIED",
                                                   "message": f"bad {DEV} {REFRESH} {SECRET} ya29.fresh-access-token"}})

    _mock_google(monkeypatch, handler)
    caplog.set_level(logging.DEBUG)
    bodies = [client.get("/api/google-ads/status", headers=auth).text, client.put("/api/google-ads/settings", headers=auth, json={"customer_id": "1234567890"}).text,
              client.post(f"/api/sites/{crawled['site']['id']}/google-ads/test", headers=auth).text,
              client.get(f"/api/sites/{crawled['site']['id']}/keyword-research/status", headers=auth).text,
              client.get("/api/settings", headers=auth).text]
    test = json.loads(bodies[2])
    assert test["ok"] is False and "PERMISSION_DENIED" in test["reason"]
    for secret in (SECRET, REFRESH, DEV, "ya29.fresh-access-token", "ya29.private-access"):
        assert all(secret not in b for b in bodies), secret
        assert secret not in caplog.text, secret
    _set_private(f"ads_tokens:{uid}", {})


# ============================================================================ Google Ads data
def _ads_handler(seen: list):
    def handler(req):
        if "oauth2" in req.url.host:
            return httpx.Response(200, json={"access_token": "ya29.t"})
        seen.append((str(req.url), dict(req.headers), json.loads(req.content or b"{}")))
        if req.url.path.endswith("generateKeywordHistoricalMetrics"):
            return httpx.Response(200, json={"results": [{"text": "zero volume keyword", "keywordMetrics": {"avgMonthlySearches": "0"}}]})
        monthly = [{"year": "2026", "month": m, "monthlySearches": str(100 + i)} for i, m in enumerate(
            ["JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST", "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER"])]
        return httpx.Response(200, json={"results": [
            {"text": "SEO Agency Chicago", "keywordIdeaMetrics": {"avgMonthlySearches": "880", "competition": "HIGH", "competitionIndex": "87",
                                                                   "lowTopOfPageBidMicros": "4120000", "highTopOfPageBidMicros": "21500000", "monthlySearchVolumes": monthly}},
            {"text": "seo help", "keywordIdeaMetrics": {}}]})
    return handler


def test_ads_metrics_are_parsed_and_missing_values_stay_unavailable(monkeypatch, no_ads_env):
    from app.integrations import keyword_data as kd
    for name in kd.REQUIRED:
        monkeypatch.setenv(name, "1234567890")
    seen: list = []

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(_ads_handler(seen))) as c:
            ideas = await kd.ads_ideas(c, ["seo agency chicago"], ["https://example.com/"], geo_ids=[1016367], lang_id=1000)
            hist = await kd.ads_historical(c, ["zero volume keyword"], [1016367], 1000)
            return ideas, hist

    ideas, hist = asyncio.run(go())
    row = ideas["seo agency chicago"]
    assert (row["volume"], row["competition"], row["competition_index"], row["bid_low"], row["bid_high"]) == (880, "HIGH", 87, 4.12, 21.5)
    assert len(row["monthly"]) == 12 and row["monthly"][0] == {"year": 2026, "month": 1, "searches": 100}
    assert ideas["seo help"] == {"volume": None, "monthly": [], "competition": None, "competition_index": None, "bid_low": None, "bid_high": None}
    assert hist["zero volume keyword"]["volume"] == 0  # a real 0 from Google stays 0; unknown stays None
    url, headers, body = seen[0]
    assert "/v26/customers/1234567890:generateKeywordIdeas" in url
    assert body["geoTargetConstants"] == ["geoTargetConstants/1016367"] and body["language"] == "languageConstants/1000"
    assert body["keywordPlanNetwork"] == "GOOGLE_SEARCH"
    assert "developer-token" not in headers  # optional: not required, not sent when not set
    assert kd.monthly_direction(row["monthly"]) == "stable"


def test_developer_token_is_optional_but_sent_when_set(monkeypatch, no_ads_env):
    from app.integrations import keyword_data as kd
    for name in kd.REQUIRED:
        monkeypatch.setenv(name, "1234567890")
    assert kd.missing() == []
    monkeypatch.setenv("GOOGLE_ADS_DEVELOPER_TOKEN", "dev")
    monkeypatch.setenv("GOOGLE_ADS_LOGIN_CUSTOMER_ID", "999-888-7777")
    seen: list = []

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(_ads_handler(seen))) as c:
            await kd.ads_ideas(c, ["x"], [], geo_ids=[1016367], lang_id=1000)

    asyncio.run(go())
    assert seen[0][1]["developer-token"] == "dev" and seen[0][1]["login-customer-id"] == "9998887777"


@pytest.mark.parametrize("status,body,expect", [
    (404, {}, "version v26 is not available"),
    (403, {"error": {"status": "PERMISSION_DENIED", "details": [{"errors": [{"errorCode": {"authorizationError": "USER_PERMISSION_DENIED"}}]}]}}, "cannot open Google Ads customer"),
    (403, {"error": {"status": "PERMISSION_DENIED", "details": [{"errors": [{"errorCode": {"authorizationError": "DEVELOPER_TOKEN_NOT_APPROVED"}}]}]}}, "access level"),
    (403, {"error": {"status": "PERMISSION_DENIED", "details": [{"reason": "SERVICE_DISABLED"}]}}, "not enabled in the Google Cloud project"),
    (403, {"error": {"status": "PERMISSION_DENIED", "details": [{"reason": "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}]}}, "adwords scope"),
    (403, {"error": {"status": "PERMISSION_DENIED", "details": [{"errors": [{"errorCode": {"authorizationError": "CUSTOMER_NOT_ENABLED"}}]}]}}, "is not active"),
    (400, {"error": {"status": "INVALID_ARGUMENT", "details": [{"errors": [{"errorCode": {"requestError": "DEVELOPER_TOKEN_PARAMETER_MISSING"}}]}]}}, "asked for a developer token"),
    (429, {"error": {"status": "RESOURCE_EXHAUSTED"}}, "quota"),
])
def test_google_refusals_are_explained_in_plain_words(status, body, expect):
    from app.integrations import keyword_data as kd
    r = httpx.Response(status, json=body, request=httpx.Request("POST", "https://googleads.googleapis.com/v26/customers/1:generateKeywordIdeas"))
    assert expect in kd.explain(r, {"customer_id": "1234567890", "api_version": "v26"}).reason


def test_expired_connection_is_explained():
    from app.integrations import keyword_data as kd
    r = httpx.Response(400, json={"error": "invalid_grant"}, request=httpx.Request("POST", kd.TOKEN_URL))
    assert "Connect Google Ads again" in kd.explain(r, {}).reason and "7 days" in kd.explain(r, {}).reason


def test_ads_test_endpoint_reports_counts_from_google(client, auth, crawled, oauth_client, monkeypatch):
    uid = client.get("/api/auth/me", headers=auth).json()["id"]
    _set_private(f"ads_tokens:{uid}", {"refresh_token": "r"})
    client.put("/api/google-ads/settings", headers=auth, json={"customer_id": "1234567890"})
    seen: list = []
    inner = _ads_handler(seen)

    def handler(req):
        if req.url.path.endswith("geoTargetConstants:suggest"):
            return httpx.Response(200, json={"geoTargetConstantSuggestions": [{"geoTargetConstant": {
                "id": "1016367", "name": "Chicago", "canonicalName": "Chicago,Illinois,United States", "targetType": "City", "status": "ENABLED"}}]})
        return inner(req)

    _mock_google(monkeypatch, handler)
    sid = crawled["site"]["id"]
    # the project's market: a location picked from Google's own lookup (nothing in the app is fixed to one place)
    found = client.get(f"/api/sites/{sid}/market/locations", headers=auth, params={"q": "Chicago", "country": "us"}).json()
    assert found["available"] and found["locations"][0]["id"] == 1016367
    client.put(f"/api/sites/{sid}/market", headers=auth, json={"country": "us", "lang": "en", "location": found["locations"][0]})
    try:
        out = client.post(f"/api/sites/{sid}/google-ads/test", headers=auth).json()
        assert out["ok"] is True and out["location_check"]["canonical_name"] == "Chicago,Illinois,United States"
        assert out["counts"] == {"keywords": 2, "with_average_monthly_searches": 1, "with_12_month_history": 1, "with_competition": 1,
                                 "with_competition_index": 1, "with_low_top_of_page_bid": 1, "with_high_top_of_page_bid": 1}
    finally:
        client.put(f"/api/sites/{sid}/market", headers=auth, json={})
        _set_private(f"ads_tokens:{uid}", {})


# ============================================================================ keyword quality
def test_ai_labels_are_requested_in_small_batches_and_a_bad_batch_falls_back(monkeypatch):
    from app.api import keyword_agent as ka
    from app.integrations import ai
    calls = []

    async def fake(cfg, prompt, system=None, max_tokens=2048):
        kws = json.loads(prompt[prompt.index("Keywords: ") + 10: prompt.index("\nReply")])
        calls.append((len(kws), max_tokens))
        if len(calls) in (2, 3):  # second batch fails twice
            return '{"broken": '
        return json.dumps({k: {"intent": "commercial", "relevant": True} for k in kws})

    monkeypatch.setattr(ai, "complete", fake)
    warnings: list = []
    got = asyncio.run(ka.classify_batches({"provider": "x"}, "VERIFIED FACTS: agency offering SEO", [f"kw {i}" for i in range(60)], warnings))
    assert [n for n, _ in calls] == [25, 25, 25, 10] and all(t >= 4096 for _, t in calls)
    assert len(got) == 35 and "failed for 1 of 3" in warnings[0]


def test_parse_json_object_tolerates_fences():
    from app.api.keyword_agent import parse_json_object
    assert parse_json_object('Sure:\n```json\n{"a": 1}\n```') == {"a": 1}
    with pytest.raises(ValueError):
        parse_json_object("no json")


def test_intent_labels_and_location():
    from app.keywords.research import intent_labels, is_local, tier
    places = ("chicago",)  # the project's places come from its market and Business Profile
    assert intent_labels("ppc management services chicago", places) == {"intent": "commercial", "local": True, "method": "rules", "confidence": 0.7}
    assert intent_labels("seo near me")["intent"] == "commercial" and intent_labels("seo near me")["local"]
    assert intent_labels("buy shopify theme", places)["local"] is False
    assert is_local("web design chicago", places) and not is_local("web design", places) and not is_local("web design chicago")
    assert tier("seo agency", True) == "primary" and tier("seo agency", False) == "secondary" and tier("best seo agency for dentists", True) == "long-tail"


def test_leader_clusters_do_not_chain_through_place_names():
    from app.keywords.research import cluster_by_leader
    cs = {c["label"]: c["keywords"] for c in cluster_by_leader(["seo chicago", "ppc chicago", "seo agency chicago", "ppc management chicago", "ppc management services",
                                                              "web design chicago", "chicago web design company", "seo audit"], places=("chicago",))}
    assert cs == {"seo chicago": ["seo chicago", "seo agency chicago"], "ppc chicago": ["ppc chicago"],
                  "web design chicago": ["web design chicago", "chicago web design company"], "seo audit": ["seo audit"],
                  "ppc management chicago": ["ppc management chicago", "ppc management services"]}


def test_clusters_sum_only_measured_volume_and_suggest_pages_only_with_demand():
    from app.api.keyword_agent import cluster_summaries

    def row(kw, cluster, volume=None, page=None, impressions=0, intent="commercial", priority="Medium", score=50):
        return {"keyword": kw, "cluster": cluster, "volume": volume, "target_url": page, "gsc": {"impressions": impressions} if impressions else None,
                "intent": intent, "local": True, "priority": priority, "score": score, "off_topic": False}

    cs = {c["label"]: c for c in cluster_summaries([row("seo chicago", "seo", 500), row("seo agency chicago", "seo", None), row("ppc chicago", "ppc", None),
                                                     row("web design", "web", None, page="https://x/web"), row("logo", "logo", None, impressions=40)])}
    assert cs["seo"]["total_volume"] == 500 and cs["seo"]["volume_measured_for"] == 1 and cs["seo"]["action"] == "Create a new landing page"
    assert cs["ppc"]["total_volume"] is None and cs["ppc"]["action"].startswith("Watch")  # no demand measured: no new page
    assert cs["web"]["action"] == "Improve existing page" and cs["web"]["matching_page"] == "https://x/web"
    assert cs["logo"]["action"] == "Create a new landing page"  # Search Console impressions count as demand
    brand = cluster_summaries([dict(row("acme seo", "acme", 500), brand=True), dict(row("acme reviews", "acme", None), brand=True)])
    assert brand[0]["action"].startswith("Watch: searches for your brand")


def test_recommendations_need_measurable_demand():
    from app.api.keyword_agent import keyword_findings
    base = {"keywords": ["k"], "size": 1, "volume_measured_for": 0, "main_intent": "commercial", "local": True, "matching_page": None, "head": "k",
            "action": "Create a new landing page", "score": 70, "priority": "High", "total_volume": None}
    src = {"location": "Chicago", "language": "English", "retrieved_at": "2026-12-09"}
    rows = {"k": {"difficulty": None}}
    assert keyword_findings([dict(base, label="tiny", impressions=1)], rows, src, False) == []
    f = keyword_findings([dict(base, label="real", impressions=40)], rows, src, False)[0]
    assert f["rule_id"] == "kw:real" and f["url"] == "new-page:real" and f["confidence"] == "medium"
    assert f["supporting_data"][0]["value"] == "Not available" and f["supporting_data"][0]["kind"] == "unavailable"


# ============================================================================ competitors
def test_directories_and_list_pages_are_never_competitors():
    from app.services.competitors import classify_competitor, classify_source, extract_listed_companies, services_in_common
    for d in ("clutch.co", "goodfirms.co", "expertise.com", "sortlist.com", "50pros.com", "builtinchicago.org", "yelp.com", "yellowpages.com"):
        assert classify_source(d) == "directory"
    assert classify_source("someagency.com", "https://someagency.com/blog/top-10-seo-agencies-in-chicago", "Top 10 SEO Agencies in Chicago") == "list page"
    assert classify_source("realagency.com", "https://realagency.com/seo-services", "SEO Services Chicago | Real Agency") == "candidate"
    links = [{"url": "https://clutch.co/profile/x", "anchor": "X"}, {"url": "https://agency-one.com/", "anchor": "Agency One"},
             {"url": "https://www.yelp.com/biz/y", "anchor": "Y"}, {"url": "https://agency-two.com/", "anchor": "Agency Two"}]
    assert extract_listed_companies("https://clutch.co/agencies/chicago", links, set()) == ["agency-one.com", "agency-two.com"]
    ours = ["Search Engine Optimization (SEO)", "Pay-Per-Click (PPC) Management", "Web Design & Development", "Shopify Web Design"]
    assert services_in_common(ours, "We offer SEO, PPC campaigns and web design and development for Chicago businesses") == \
        ["Search Engine Optimization (SEO)", "Pay-Per-Click (PPC) Management", "Web Design & Development"]
    assert services_in_common(ours, "Fresh bread and cakes baked daily in Chicago") == []
    assert classify_competitor(["a", "b", "c"], ours) == "Direct" and classify_competitor(["a"], ours) == "Indirect" and classify_competitor([], ours) is None


def test_location_is_read_from_the_website():
    from app.services.competitors import company_name, find_location
    ld = [{"@context": "https://schema.org", "@type": "MarketingAgency", "name": "Windy City SEO",
           "address": {"@type": "PostalAddress", "addressLocality": "Chicago", "addressRegion": "IL"}}]
    assert find_location(ld, "") == "Chicago, IL"
    assert find_location([], "Visit us at 1 Main St, Chicago, IL 60601") == "Chicago, IL (mentioned on the website)"
    assert find_location([], "Offices in Naperville, IL 60540") == "Naperville, IL (mentioned on the website)"
    assert find_location([], "no address here") is None
    assert company_name(ld, "Home | Windy City", "windycityseo.com") == "Windy City SEO"


def test_discover_verifies_companies_and_uses_directories_only_as_sources():
    from app.services.competitors import discover

    def page(title, text, links=(), jsonld=()):
        return {"status": 200, "final_url": None, "title": title, "meta_description": "", "headings": [], "links": list(links), "jsonld": list(jsonld), "text": text}

    pages = {
        "https://clutch.co/agencies/chicago": page("Top 10 Agencies in Chicago", "", [{"url": "https://listed-agency.com/", "anchor": "Listed Agency"}]),
        "https://realagency.com/": page("Real Agency | SEO & PPC Chicago", "SEO services, PPC management and web design and development. 1 Wacker Dr, Chicago, IL 60601",
                                        [{"url": "https://realagency.com/services", "anchor": "Services"}]),
        "https://realagency.com/services": page("Services", "Shopify web design"),
        "https://listed-agency.com/": page("Listed Agency", "We do web design and development", jsonld=[{"@type": "Organization", "name": "Listed Agency LLC"}]),
        "https://bakery.com/": page("Best Bakery", "Fresh bread daily in Chicago, IL"),
    }

    async def fetch(urls, limit=40):
        return {u: dict(pages.get(u) or {"status": 404, "error": "HTTP 404"}, final_url=u) for u in urls}

    serp = {"seo agency chicago": [{"position": 1, "url": "https://clutch.co/agencies/chicago", "title": "Top 10 Agencies in Chicago"},
                                   {"position": 2, "url": "https://realagency.com/seo", "title": "SEO Chicago | Real Agency"},
                                   {"position": 3, "url": "https://bakery.com/", "title": "Best Bakery"},
                                   {"position": 4, "url": "https://ours.com/", "title": "Us"}],
            "ppc chicago": [{"position": 5, "url": "https://realagency.com/ppc", "title": "PPC | Real Agency"}]}
    ours = ["Search Engine Optimization (SEO)", "Pay-Per-Click (PPC) Management", "Web Design & Development", "Shopify Web Design"]
    out = asyncio.run(discover(serp, "ours.com", ours, set(), fetch=fetch, places=("chicago",)))
    by = {c["domain"]: c for c in out["competitors"]}
    assert set(by) == {"realagency.com"}  # bakery: no services in common; clutch: a source; listed-agency: verified below and rejected
    real = by["realagency.com"]
    assert real["type"] == "Direct" and real["location"] == "Chicago, IL (mentioned on the website)"
    # only services named where a business lists its offer count (title here); web design / Shopify appear only in body text
    assert real["services_in_common"] == ["Search Engine Optimization (SEO)", "Pay-Per-Click (PPC) Management"]
    assert [e["strength"] for e in real["evidence"]["services"]] == ["strong", "strong", "weak", "weak"]
    assert real["visibility"]["searches_seen"] == 2 and real["visibility"]["average_position"] == 3.5 and "Not traffic" in real["visibility"]["source"]
    assert [s["domain"] for s in out["sources"]] == ["clutch.co"] and out["sources"][0]["companies_found"] == ["listed-agency.com"]
    # found through a directory but its own site names no service where a business lists its offer, no location and no contact
    assert {u["domain"]: u["category"] for u in out["unverified"]} == {"bakery.com": "not_a_business", "listed-agency.com": "not_a_business"}
    assert asyncio.run(discover(serp, "ours.com", ours, set(), fetch=fetch))["competitors"] == []  # no target market: nobody qualifies
    excluded = asyncio.run(discover(serp, "ours.com", ours, {"realagency.com"}, fetch=fetch, places=("chicago",)))
    assert "realagency.com" not in {c["domain"] for c in excluded["competitors"]}


# ============================================================================ the whole research job
def test_research_runs_without_credentials(client, auth, crawled, monkeypatch, no_ads_env):
    from app.integrations import keyword_data
    from app.keywords import research

    async def fake_suggest(seed, *a, **k):
        return {"keywords": [{"keyword": f"best {seed}"}], "errors": {}}

    monkeypatch.setattr(research, "suggest", fake_suggest)
    assert not hasattr(keyword_data, "trend")  # no scraping of trends.google.com
    url = f"/api/sites/{crawled['site']['id']}/keyword-research"
    r = client.post(url, headers=auth, json={"refresh": True})
    assert r.status_code == 202, r.text
    job = wait_for_job(client, auth, r.json()["job_id"])
    assert job["status"] == "completed", job
    rep = job["result"]
    # no saved market: the country comes from the project's own evidence or is marked as assumed; never a fixed city
    assert rep["schema_version"] == 2 and rep["keywords"] and rep["location"]["type"] == "Country" and rep["market"]["location"] is None
    assert rep["market"]["country_source"] and rep["location"]["country"] == rep["market"]["country"]
    assert rep["data_sources"]["google_ads"]["status"] == "not set up" and any("Google Ads is not set up" in w for w in rep["warnings"])
    assert all(k["volume"] is None and k["bid_high"] is None and k["competition"] is None for k in rep["keywords"])  # never 0, never invented
    assert all(k["difficulty"] is None for k in rep["keywords"])  # no search provider: not available
    assert rep["executive_summary"]["limitations"] and any("Google Ads" in x for x in rep["executive_summary"]["limitations"])
    assert {p["metric"]: p["kind"] for p in rep["provenance"]}["Monthly searches, 12-month history"] == "unavailable"
    assert rep["stats"]["with_volume"] == 0 and rep["stats"]["missing_volume"] == rep["stats"]["total_keywords"]
    assert all(k["types"] and k["location_name"] == rep["location"]["short"] for k in rep["keywords"])
    assert all(k["tier"] in ("primary", "secondary", "long-tail") and k["intent"] in ("transactional", "commercial", "informational", "navigational")
               for k in rep["keywords"])
    assert client.get(url, headers=auth).json()[0]["id"] == job["id"]


def test_research_with_google_ads_and_competitors(client, auth, crawled, oauth_client, monkeypatch):
    from app.db import session_scope
    from app.integrations import keyword_data
    from app.keywords import research
    from app.models import Competitor, Recommendation
    from app.serp import analyzer as serp
    from app.services import competitors as comp

    sid = crawled["site"]["id"]
    uid = client.get("/api/auth/me", headers=auth).json()["id"]
    _set_private(f"ads_tokens:{uid}", {"refresh_token": "r"})
    client.put("/api/google-ads/settings", headers=auth, json={"customer_id": "1234567890"})

    async def fake_suggest(seed, *a, **k):
        return {"keywords": [], "errors": {}}

    async def fake_ideas(client_, seeds, urls, country="us", lang="en", geo_ids=None, lang_id=None):
        assert geo_ids == [1016367] and lang_id == 1000 and keyword_data.current()["refresh_token"] == "r"
        monthly = [{"year": 2026, "month": m, "searches": 50} for m in range(1, 13)]
        return {s: {"volume": 320, "monthly": monthly, "competition": "MEDIUM", "competition_index": 40, "bid_low": 2.0, "bid_high": 9.5} for s in seeds}

    async def fake_hist(client_, kws, geo_ids, lang_id):
        return {}

    async def fake_search(cfg, q, country="us", lang="en", num=10):
        return {"results": [{"position": 1, "url": "https://rival.example/page", "title": f"{q} | Rival"},
                            {"position": 2, "url": "https://clutch.co/x", "title": "Top 10"}]
                + [{"position": i, "url": f"https://agency{i}.example/{q.replace(' ', '-')}", "title": f"{q} services"} for i in range(3, 7)]}  # 5+ results: enough to estimate

    async def fake_fetch(urls, limit=10):
        return {}

    async def fake_discover(serp_results, own, services, excluded, **k):
        return {"competitors": [{"domain": "rival.example", "name": "Rival", "website": "https://rival.example/", "location": "Chicago, IL", "type": "Direct",
                                 "services_in_common": ["SEO", "PPC", "Web design"], "why": "same services", "overlapping_keywords": list(serp_results)[:2],
                                 "ranking_pages": [{"query": q, "position": 1, "url": "https://rival.example/page", "title": "t"} for q in list(serp_results)[:2]],
                                 "found_via": [], "evidence_pages": ["https://rival.example/"],
                                 "visibility": {"searches_seen": 2, "searches_checked": len(serp_results), "average_position": 1.0, "source": "SearXNG sample. Not traffic."}}],
                "sources": [{"domain": "clutch.co", "kind": "directory", "pages": ["https://clutch.co/x"], "companies_found": []}], "unverified": []}

    monkeypatch.setattr(research, "suggest", fake_suggest)
    monkeypatch.setattr(keyword_data, "ads_ideas", fake_ideas)
    monkeypatch.setattr(keyword_data, "ads_historical", fake_hist)
    monkeypatch.setattr(serp, "search", fake_search)
    monkeypatch.setattr(serp, "fetch_pages", fake_fetch)
    monkeypatch.setattr(comp, "discover", fake_discover)
    real_inputs = comp.discovery_inputs  # this project has no Business Profile: give discovery verified inputs so the job path is exercised
    monkeypatch.setattr(comp, "discovery_inputs", lambda lists, mkt, has: dict(real_inputs({"services": ["SEO", "PPC", "Web design"]}, mkt, True), ready=True))
    with session_scope() as db:
        from app.services.settings_store import set_setting
        set_setting(db, "serp", {"provider": "searxng", "searxng_url": "http://searx.test"})
    client.put(f"/api/sites/{sid}/market", headers=auth, json={"country": "us", "lang": "en", "location": {
        "id": 1016367, "name": "Chicago", "canonical_name": "Chicago, Illinois, United States", "type": "City"}})
    try:
        r = client.post(f"/api/sites/{sid}/keyword-research", headers=auth, json={"refresh": True})
        job = wait_for_job(client, auth, r.json()["job_id"])
        assert job["status"] == "completed", job
        rep = job["result"]
        assert rep["data_sources"]["google_ads"]["status"] == "ok" and rep["data_sources"]["google_ads"]["location"] == "Chicago, Illinois, United States"
        measured = [k for k in rep["keywords"] if k["volume"] is not None]
        assert measured and all(k["volume"] == 320 and k["bid_low"] == 2.0 and k["bid_high"] == 9.5 and len(k["monthly"]) == 12 for k in measured)
        assert any(k["difficulty"] is not None for k in rep["keywords"])  # top keywords got search results: difficulty estimated
        assert [c["domain"] for c in rep["competitors"]] == ["rival.example"] and rep["directories"][0]["domain"] == "clutch.co"
        assert any(c["total_volume"] for c in rep["clusters"])
        assert rep["stats"]["with_volume"] == len(measured) and rep["stats"]["competitors_analyzed"] == 1
        assert rep["competitor_comparison"] and rep["competitor_comparison"][0]["competitor"] == "rival.example"
        assert rep["competitor_comparison"][0]["coverage"]["words"] is None  # page not fetched: not measured, not 0
        assert all(k["trend"] == "stable" for k in measured) and all(k["trend_score"] is None for k in rep["keywords"])
        assert rep["data_sources"]["google_trends"]["status"] == "not_configured" and rep["data_sources"]["external"] is not None
        assert rep["executive_summary"]["executive_paragraph"] and rep["executive_summary"]["stats"] == rep["stats"]
        assert all(c["primary"] and c["page_type"] and c["target_url"] for c in rep["clusters"])
        with session_scope() as db:
            saved = db.query(Competitor).filter(Competitor.site_id == sid, Competitor.domain == "rival.example").one()
            assert (saved.source, saved.kind, saved.location) == ("keyword_research", "Direct", "Chicago, IL")
            assert not db.query(Competitor).filter(Competitor.domain == "clutch.co").count()
            recs = db.query(Recommendation).filter(Recommendation.site_id == sid, Recommendation.source.in_(("keywords", "competitors"))).all()
            assert recs and all(r.supporting_data and r.steps and r.confidence and r.evidence_source for r in recs)
        listed = client.get(f"/api/sites/{sid}/recommendations", headers=auth, params={"source": "keywords"}).json()["items"]
        assert listed and {x["source"] for x in listed} == {"keywords"} and listed[0]["priority_label"] in ("High", "Medium", "Low")
        assert {x["source"] for x in client.get(f"/api/sites/{sid}/recommendations", headers=auth, params={"source": "audit"}).json()["items"]} <= {"audit"}
        comps = client.get(f"/api/sites/{sid}/competitors", headers=auth).json()["competitors"]
        assert next(c for c in comps if c["domain"] == "rival.example")["kind"] == "Direct"
        # a later crawl must not mark keyword recommendations as fixed
        client.post(f"/api/sites/{sid}/recommendations/verify", headers=auth)
        with session_scope() as db:
            assert not db.query(Recommendation).filter(Recommendation.site_id == sid, Recommendation.source == "keywords", Recommendation.detected_fixed.is_(True)).count()
        # exports
        csv_ = client.get(f"/api/sites/{sid}/keyword-research/{job['id']}/export", headers=auth, params={"format": "csv"})
        assert csv_.status_code == 200 and b"average_monthly_searches" in csv_.content
        xlsx = client.get(f"/api/sites/{sid}/keyword-research/{job['id']}/export", headers=auth)
        assert xlsx.status_code == 200 and xlsx.content[:2] == b"PK"
        other, _ = _user(client, "export-other@example.com")
        assert client.get(f"/api/sites/{sid}/keyword-research/{job['id']}/export", headers=other).status_code == 404
    finally:
        client.put(f"/api/sites/{sid}/market", headers=auth, json={})
        with session_scope() as db:
            from app.services.settings_store import set_setting
            set_setting(db, "serp", {"provider": "none", "searxng_url": ""})
            db.query(Competitor).filter(Competitor.domain == "rival.example").delete()
        _set_private(f"ads_tokens:{uid}", {})


def test_audit_recommendations_keep_their_shape(client, auth, crawled):
    items = client.get(f"/api/sites/{crawled['site']['id']}/recommendations", headers=auth, params={"per_page": 5}).json()["items"]
    if items:
        assert items[0]["source"] == "audit" and items[0]["evidence_source"].startswith("Site audit")


def test_setup_status_reports_missing_ads(client, auth, crawled, no_ads_env):
    r = client.get(f"/api/sites/{crawled['site']['id']}/keyword-research/status", headers=auth)
    assert r.status_code == 200 and r.json()["Google Ads"].startswith("Missing")


# ============================================================================ migration
def test_migration_keeps_existing_rows():
    """Upgrade a database at revision 0003 that holds data, as an existing installation would (through 0004 and 0005)."""
    backend = Path(__file__).resolve().parents[1]
    tmp = tempfile.mkdtemp(prefix="seotk-mig-")
    db_path = Path(tmp) / "m.db"
    env = {**os.environ, "SEO_DATA_DIR": tmp, "SEO_DATABASE_URL": f"sqlite:///{db_path.as_posix()}"}

    def upgrade(rev: str) -> None:
        code = ("from alembic.config import Config\nfrom alembic import command\n"
                f"c = Config('alembic.ini'); c.set_main_option('script_location', 'alembic'); command.upgrade(c, '{rev}')")
        subprocess.run([sys.executable, "-c", code], cwd=backend, env=env, check=True, capture_output=True)

    upgrade("0003")
    con = sqlite3.connect(db_path)
    con.execute("insert into users (id, email, password_hash, is_admin, is_active, created_at) values (1, 'a@b.c', 'x', 1, 1, '2026-01-01')")
    con.execute("insert into sites (id, owner_id, name, url, domain, crawl_config, created_at) values (1, 1, 'S', 'https://s.test/', 's.test', '{}', '2026-01-01')")
    con.execute("insert into competitors (id, site_id, name, url, domain, created_at) values (1, 1, 'C', 'https://c.test/', 'c.test', '2026-01-01')")
    con.execute("insert into recommendations (site_id, rule_id, url, title, severity, category, priority, impact, difficulty, status, problem, why, fix, details, notes,"
                " detected_fixed, verification, created_at, updated_at) values (1, 'title_missing', 'https://s.test/a', 'Title missing', 'high', 'content', 70,"
                " 'high', 'easy', 'applied', 'p', 'w', 'f', '{}', 'my note', 0, 'awaiting_recrawl', '2026-01-01', '2026-01-01')")
    con.execute("insert into crawls (id, site_id, status, start_url, config, stats, pages_crawled, created_at) values (1, 1, 'completed', 'https://s.test/', '{}', '{}', 1, '2026-01-01')")
    con.execute("insert into links (crawl_id, source_page_id, source_url, target_url, kind, nofollow, is_internal, target_status)"
                " values (1, 1, 'https://s.test/', 'https://s.test/gone', 'a', 0, 1, 404)")
    con.commit()
    con.close()
    upgrade("head")
    con = sqlite3.connect(db_path)
    assert con.execute("select version_num from alembic_version").fetchone() == ("0012",)
    assert {"data_sources", "data_source_items", "wp_connections", "wp_pages", "wp_sync_runs", "wp_operations", "wp_snapshots", "seo_comparisons"} <= {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
    assert con.execute("select rule_id, status, notes, priority, source, confidence from recommendations").fetchall() == \
        [("title_missing", "applied", "my note", 70, "audit", None)]
    assert con.execute("select name, domain, source, kind from competitors").fetchall() == [("C", "c.test", "manual", None)]
    # 0005: links of old crawls keep their data; the verification columns start empty ("not checked")
    assert con.execute("select target_url, target_status, category, final_url, redirect_chain, checked_at, check_method from links").fetchall() == \
        [("https://s.test/gone", 404, None, None, None, None, None)]
    con.close()
