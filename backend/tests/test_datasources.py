"""Search & trends data sources: registry, admin-only management, encrypted credentials, SSRF rules, sync and provenance."""
from types import SimpleNamespace

import httpx
import pytest

from app.datasources import base as ds_base
from app.datasources import service
from app.datasources.base import SourceError

RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:ht="https://trends.google.com/trending/rss" version="2.0"><channel><title>Daily Search Trends</title>
<item><title>local seo agency</title><ht:approx_traffic>500+</ht:approx_traffic><pubDate>Sat, 12 Dec 2026 01:10:00 -0800</pubDate>
<ht:news_item><ht:news_item_title>News</ht:news_item_title><ht:news_item_url>https://news.example/a</ht:news_item_url><ht:news_item_source>Ex</ht:news_item_source></ht:news_item>
</item>
<item><title>world cup</title><ht:approx_traffic>200K+</ht:approx_traffic><pubDate>Sat, 12 Dec 2026 02:00:00 -0800</pubDate></item>
</channel></rss>"""
SECRET = "sk-live-VERYSECRETTOKEN1234567890"


@pytest.fixture
def http(monkeypatch):
    seen: list[httpx.Request] = []
    routes: dict[str, httpx.Response] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        for prefix, resp in routes.items():
            if str(request.url).startswith(prefix):
                return resp
        return httpx.Response(404)

    monkeypatch.setattr(ds_base, "make_client", lambda timeout=20.0: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout))
    return SimpleNamespace(seen=seen, routes=routes)


def _member(client):
    r = client.post("/api/auth/register", json={"email": "ds-member@example.com", "password": "member password 123"})
    if r.status_code == 409:
        r = client.post("/api/auth/login", json={"email": "ds-member@example.com", "password": "member password 123"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _src(client, auth, key):
    return next(s for s in client.get("/api/datasources", headers=auth).json()["sources"] if s["key"] == key)


def test_registry_lists_providers_and_only_admins_manage(client, auth):
    data = client.get("/api/datasources", headers=auth).json()
    keys = [s["key"] for s in data["sources"]]
    assert keys[:4] == ["google_trends", "google_autocomplete", "search_console", "wikipedia_pageviews"]
    assert data["can_manage"] and {p["type"] for p in data["provider_types"]} >= {"google_trends", "custom_api", "wikipedia_pageviews"}
    gt = next(s for s in data["sources"] if s["key"] == "google_trends")
    assert gt["config"]["method"] == "rss" and gt["config"]["rss_url"] == "https://trends.google.com/trending/rss" and gt["pricing"] == "free"
    sc = next(s for s in data["sources"] if s["key"] == "search_console")
    assert sc["managed"] and "connected" in sc and "sites" in sc
    member = _member(client)
    seen = client.get("/api/datasources", headers=member).json()
    assert seen["can_manage"] is False and "config" not in seen["sources"][0] and seen["provider_types"] == []
    for method, path in (("put", "/api/datasources/google_trends/config"), ("post", "/api/datasources/google_trends/test"),
                         ("post", "/api/datasources/google_trends/sync"), ("delete", "/api/datasources/google_trends"), ("post", "/api/datasources/custom")):
        assert getattr(client, method)(path, headers=member, **({"json": {}} if method in ("put", "post") else {})).status_code == 403
    assert client.put("/api/datasources/search_console/config", headers=auth, json={"enabled": True}).status_code == 422


def test_google_trends_rss_without_key_test_sync_and_region(client, auth, http):
    http.routes["https://trends.google.com/trending/rss"] = httpx.Response(200, content=RSS, headers={"content-type": "text/xml"})
    r = client.put("/api/datasources/google_trends/config", headers=auth,
                   json={"enabled": True, "config": {"method": "rss", "country": "CA", "language": "fr", "refresh_minutes": "360"}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["test"]["ok"] and "2 items" in body["test"]["message"] and body["source"]["status"] == "connected"
    assert body["source"]["next_sync_at"] and body["source"]["secrets"]["api_key"]["set"] is False
    assert "geo=CA" in str(http.seen[-1].url) and "hl=fr" in str(http.seen[-1].url)
    s = client.post("/api/datasources/google_trends/sync", headers=auth).json()
    assert s["sync"]["ok"] and s["sync"]["stored"] == 2 and s["source"]["last_success_at"]
    items = client.get("/api/datasources/google_trends/items", headers=auth).json()["items"]
    first = next(i for i in items if i["term"] == "local seo agency")
    assert first["value"] == 500 and first["value_label"] == "500+" and "lower bound" in first["unit"] and first["geo"] == "CA"
    assert first["source"]["provider"] == "Google Trends" and first["raw"]["news"][0]["url"] == "https://news.example/a"
    assert next(i for i in items if i["term"] == "world cup")["value"] == 200000
    # settings survive a reload (stored server side)
    assert _src(client, auth, "google_trends")["config"]["country"] == "CA"
    # only the official host is accepted for the feed
    bad = client.put("/api/datasources/google_trends/config", headers=auth, json={"config": {"rss_url": "https://evil.example/rss"}})
    assert bad.status_code == 422 and "trends.google.com" in str(bad.json())


def test_trends_status_and_recommendation_evidence(client, auth, http):
    from app.db import session_scope
    from app.integrations import trends

    http.routes["https://trends.google.com/trending/rss"] = httpx.Response(200, content=RSS)
    client.put("/api/datasources/google_trends/config", headers=auth, json={"enabled": True, "config": {"method": "rss", "country": "US"}})
    client.post("/api/datasources/google_trends/sync", headers=auth)
    st = trends.status()
    assert st["configured"] and st["method"] == "rss" and st["interest_available"] is False and "no interest score" in st["reason"]
    finding = {"rule_id": "kw:x", "related_keywords": ["Local SEO Agency", "other"], "details": {"cluster": "seo"}, "supporting_data": [],
               "evidence_source": "Google Search Console"}
    with session_scope() as db:
        assert service.attach_evidence(db, [finding]) == 1
    ev = [d for d in finding["supporting_data"] if d.get("data_source") == "google_trends"]
    assert ev and ev[0]["value"] == 500 and "Trending search" in ev[0]["label"] and "Google Trends (US" in ev[0]["source"]
    assert finding["evidence_source"] == "Google Search Console; Google Trends"
    # disconnect: settings reset, stored data removed, no longer used as evidence
    assert client.delete("/api/datasources/google_trends", headers=auth).json()["result"] == "disconnected"
    assert _src(client, auth, "google_trends")["enabled"] is False and trends.status()["configured"] is False


def test_custom_provider_credentials_are_encrypted_masked_and_replaceable(client, auth, http, caplog):
    from app.db import session_scope
    from app.models import DataSource

    http.routes["https://api.partner.example/v1/trends"] = httpx.Response(200, json={"data": {"rows": [
        {"kw": "seo audit", "score": "71", "day": "2026-12-01"}, {"kw": "seo tools", "score": 40}, {"nokw": 1}]}})
    cfg = {"display_name": "Partner Trends", "base_url": "https://api.partner.example", "endpoint": "/v1/trends", "auth_type": "bearer",
           "items_path": "data.rows", "term_field": "kw", "value_field": "score", "date_field": "day", "value_unit": "index", "metric": "interest",
           "headers": [{"key": "Accept", "value": "application/json"}], "params": [{"key": "geo", "value": "US"}], "pricing": "paid"}
    r = client.post("/api/datasources/custom", headers=auth, json={"enabled": True, "config": cfg, "secrets": {"secret": SECRET}})
    assert r.status_code == 200, r.text
    assert SECRET not in r.text
    src = r.json()["source"]
    key = src["key"]
    assert key == "custom:partner-trends" and src["secrets"]["secret"] == {"set": True, "masked": "********"} and src["pricing"] == "paid"
    assert r.json()["test"]["ok"] and http.seen[-1].headers["authorization"] == f"Bearer {SECRET}" and http.seen[-1].url.params["geo"] == "US"
    with session_scope() as db:
        stored = db.query(DataSource).filter_by(key=key).one()
        assert SECRET not in stored.encrypted_credentials and SECRET not in str(stored.config)
    sync = client.post(f"/api/datasources/{key}/sync", headers=auth).json()["sync"]
    assert sync["ok"] and sync["stored"] == 2
    items = client.get(f"/api/datasources/{key}/items", headers=auth).json()["items"]
    assert items[0]["value"] == 71 and items[0]["unit"] == "index" and items[0]["observed_at"].startswith("2026-12-01")
    assert SECRET not in client.get("/api/datasources", headers=auth).text
    # echoing the mask keeps the secret; a new value replaces it
    client.put(f"/api/datasources/{key}/config", headers=auth, json={"config": {}, "secrets": {"secret": "********"}})
    assert http.seen[-1].headers["authorization"] == f"Bearer {SECRET}"
    client.put(f"/api/datasources/{key}/config", headers=auth, json={"secrets": {"secret": "new-token-abcdef"}})
    assert http.seen[-1].headers["authorization"] == "Bearer new-token-abcdef"
    # removing a required secret is refused; with no authentication it can be removed
    assert client.put(f"/api/datasources/{key}/config", headers=auth, json={"remove_secrets": ["secret"]}).status_code == 422
    r = client.put(f"/api/datasources/{key}/config", headers=auth, json={"config": {"auth_type": "none"}, "remove_secrets": ["secret"]})
    assert r.status_code == 200 and r.json()["source"]["secrets"]["secret"]["set"] is False
    # an upstream error never leaks the credential
    client.put(f"/api/datasources/{key}/config", headers=auth, json={"config": {"auth_type": "bearer"}, "secrets": {"secret": SECRET}})
    http.routes["https://api.partner.example/v1/trends"] = httpx.Response(401)
    t = client.post(f"/api/datasources/{key}/test", headers=auth).json()
    assert t["test"]["ok"] is False and "rejected" in t["test"]["message"] and t["source"]["status"] == "error"
    assert SECRET not in caplog.text
    assert client.delete(f"/api/datasources/{key}", headers=auth).json()["result"] == "deleted"
    assert all(s["key"] != key for s in client.get("/api/datasources", headers=auth).json()["sources"])


@pytest.mark.parametrize("cfg,field", [
    ({"base_url": "ftp://x.example"}, None),
    ({"base_url": "https://api.example", "endpoint": "https://other.example/x"}, "endpoint"),
    ({"base_url": "https://api.example", "headers": [{"key": "Host", "value": "internal"}]}, "headers"),
    ({"base_url": "https://api.example", "auth_type": "basic"}, "username"),
    ({"base_url": "https://api.example", "auth_type": "api_key"}, "secret"),
])
def test_custom_provider_rejects_unsafe_definitions(client, auth, cfg, field):
    r = client.post("/api/datasources/custom", headers=auth, json={"config": {"display_name": "Bad", "term_field": "t", **cfg}})
    assert r.status_code == 422
    if field:
        assert field in r.json()["detail"]["field_errors"]


def test_private_addresses_blocked_when_private_networks_are_off(monkeypatch):
    monkeypatch.setattr(ds_base, "get_settings", lambda: SimpleNamespace(allow_private_networks=False))
    for url in ("https://169.254.169.254/latest/meta-data", "https://127.0.0.1/x", "http://api.example/x"):
        with pytest.raises(SourceError):
            ds_base.check_url(url)


def test_unofficial_connector_reports_google_blocking(client, auth, http):
    http.routes["https://trends.google.com/trends/api/explore"] = httpx.Response(429)
    r = client.put("/api/datasources/google_trends/config", headers=auth,
                   json={"enabled": True, "config": {"method": "unofficial", "keywords": ["seo"]}})
    assert r.status_code == 200 and r.json()["test"]["ok"] is False and "429" in r.json()["test"]["message"]
    assert r.json()["source"]["status"] == "error" and any("unofficial" in w for w in r.json()["source"]["warnings"])
    # official API needs an endpoint on googleapis.com and a key
    bad = client.put("/api/datasources/google_trends/config", headers=auth, json={"config": {"method": "official", "api_endpoint": "https://evil.example/x"}})
    assert bad.status_code == 422
    client.delete("/api/datasources/google_trends", headers=auth)


def test_wikipedia_and_autocomplete_normalize(client, auth, http):
    http.routes["https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/Search_engine_optimization/daily/"] = httpx.Response(
        200, json={"items": [{"project": "en.wikipedia", "article": "Search_engine_optimization", "timestamp": "2026120100", "views": 1234,
                              "access": "all-access", "agent": "user"}]})
    r = client.put("/api/datasources/wikipedia_pageviews/config", headers=auth,
                   json={"enabled": True, "config": {"articles": ["Search engine optimization"], "days": 7}})
    assert r.status_code == 200 and r.json()["test"]["ok"], r.text
    assert http.seen[-1].headers["user-agent"] == ds_base.GENERIC_USER_AGENT
    client.post("/api/datasources/wikipedia_pageviews/sync", headers=auth)
    it = client.get("/api/datasources/wikipedia_pageviews/items", headers=auth).json()["items"][0]
    assert it["term"] == "Search engine optimization" and it["value"] == 1234 and it["unit"] == "views per day"
    client.delete("/api/datasources/wikipedia_pageviews", headers=auth)

    http.routes["https://suggestqueries.google.com/complete/search"] = httpx.Response(200, json=["seo", ["seo agency", "seo tools"]])
    r = client.put("/api/datasources/google_autocomplete/config", headers=auth,
                   json={"enabled": True, "config": {"seeds": ["seo"], "max_requests": 5, "delay_ms": 0}})
    assert r.json()["test"]["ok"] and r.json()["test"]["sample"] == ["seo agency", "seo tools"]
    assert client.put("/api/datasources/google_autocomplete/config", headers=auth, json={"config": {"max_requests": 500}}).status_code == 422
    client.delete("/api/datasources/google_autocomplete", headers=auth)


async def test_scheduler_syncs_due_sources_and_reschedules(client, auth, http):
    from datetime import timedelta

    from app.db import session_scope
    from app.models import DataSource, utcnow

    http.routes["https://trends.google.com/trending/rss"] = httpx.Response(200, content=RSS)
    client.put("/api/datasources/google_trends/config", headers=auth, json={"enabled": True, "config": {"method": "rss", "refresh_minutes": "60"}})
    with session_scope() as db:
        db.query(DataSource).filter_by(key="google_trends").one().next_sync_at = utcnow() - timedelta(minutes=1)
    assert await service.run_due() == ["google_trends"]
    with session_scope() as db:
        ds = db.query(DataSource).filter_by(key="google_trends").one()
        assert ds.last_sync["ok"] and ds.next_sync_at > utcnow() + timedelta(minutes=55)
    assert await service.run_due() == []  # not due again yet
    client.delete("/api/datasources/google_trends", headers=auth)
