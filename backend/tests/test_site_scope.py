"""Project scoping of shared analytics properties: a project at https://host/imc stores only /imc pages from Search Console
and GA4, and the root project of the same host leaves them out. Uses fakes only; nothing talks to Google."""
from __future__ import annotations

import asyncio
import re
from datetime import date, timedelta

import pytest

from app.db import session_scope
from app.integrations import ga4, gsc
from app.models import Ga4Link, GscRow, Site
from app.optimization import results
from app.services import site_scope


@pytest.fixture
def sites(client, auth):
    root = client.post("/api/sites", headers=auth, json={"name": "Main", "url": "https://agency.test/"}).json()
    sub = client.post("/api/sites", headers=auth, json={"name": "Clinic", "url": "https://agency.test/imc"}).json()
    other = client.post("/api/sites", headers=auth, json={"name": "Elsewhere", "url": "https://other.test/imc"}).json()
    return root["id"], sub["id"], other["id"]


def test_scope_rules(sites):
    root_id, sub_id, other_id = sites
    with session_scope() as db:
        root, sub, other = db.get(Site, root_id), db.get(Site, sub_id), db.get(Site, other_id)
        assert site_scope.path_prefix(sub.url) == "/imc" and site_scope.path_prefix(root.url) == ""
        assert site_scope.sibling_prefixes(db, root) == ["/imc"]  # other.test is another host
        assert site_scope.owns_url(db, sub, "https://agency.test/imc/holistic-skin-care/")
        assert site_scope.owns_url(db, sub, "https://www.agency.test/imc/")
        assert not site_scope.owns_url(db, sub, "https://agency.test/imcx/")
        assert not site_scope.owns_url(db, sub, "https://agency.test/seo/")
        assert site_scope.owns_url(db, root, "https://agency.test/seo/")
        assert not site_scope.owns_url(db, root, "https://agency.test/imc/holistic-skin-care/")
        f = site_scope.gsc_filter(db, sub)
        assert f["operator"] == "includingRegex"
        rx = re.compile(f["expression"])
        assert rx.search("https://agency.test/imc/a/") and rx.search("https://agency.test/imc") and not rx.search("https://agency.test/imcx")
        f = site_scope.gsc_filter(db, root)
        assert f["operator"] == "excludingRegex" and re.compile(f["expression"]).search("https://agency.test/imc/x")
        assert site_scope.gsc_filter(db, other) is not None
        g = site_scope.ga4_filter(db, sub)
        assert g["filter"]["stringFilter"]["value"] == r"/imc([/?#].*)?"
        assert "notExpression" in site_scope.ga4_filter(db, root)
        assert "except /imc/" in site_scope.describe(db, root)["rule"]


def test_gsc_sync_requests_and_stores_only_the_projects_pages(sites, monkeypatch):
    root_id, sub_id, _ = sites
    bodies = []
    day = (date.today() - timedelta(days=5)).isoformat()

    async def fake_query(client, token, prop, body):
        bodies.append(body)
        dims = body["dimensions"]
        rows = []
        for page in ("https://agency.test/imc/holistic-skin-care/", "https://agency.test/seo/"):
            keys = {"date": day, "page": page, "query": "skin care", "country": "usa", "device": "MOBILE", "searchAppearance": "X"}
            rows.append({"keys": [keys[d] for d in dims], "clicks": 1, "impressions": 10, "position": 5.0})
        return rows

    async def fake_token(db, user_id):
        return "not-a-real-token"
    monkeypatch.setattr(gsc, "_query", fake_query)
    monkeypatch.setattr(gsc, "_access_token", fake_token)
    with session_scope() as db:
        out = asyncio.run(gsc.sync(db, 1, sub_id, "sc-domain:agency.test", days=10))
        assert "page" in out["rows"] and out["scope"]["path"] == "/imc"
        pages = {p for (p,) in db.query(GscRow.page).filter(GscRow.site_id == sub_id, GscRow.page.isnot(None)).distinct()}
        assert pages == {"https://agency.test/imc/holistic-skin-care/"}  # the fake ignored the filter; local check still applied
        assert all(b["dimensionFilterGroups"][0]["filters"][0]["operator"] == "includingRegex" for b in bodies)
        bodies.clear()
        asyncio.run(gsc.sync(db, 1, root_id, "sc-domain:agency.test", days=10))
        pages = {p for (p,) in db.query(GscRow.page).filter(GscRow.site_id == root_id, GscRow.page.isnot(None)).distinct()}
        assert pages == {"https://agency.test/seo/"}
        assert all(b["dimensionFilterGroups"][0]["filters"][0]["operator"] == "excludingRegex" for b in bodies)


def test_page_dataset_is_preferred_for_page_figures(sites):
    _, sub_id, _ = sites
    d = date.today() - timedelta(days=10)
    url = "https://agency.test/imc/holistic-skin-care/"
    with session_scope() as db:
        db.add(GscRow(site_id=sub_id, dataset="query_page", source="api", day=d, query="q", page=url, clicks=1, impressions=10, position=4))
        db.flush()
        assert results._window_figures(db, sub_id, d, d, url)["impressions"] == 10  # noqa: SLF001 - only query_page imported
        db.add(GscRow(site_id=sub_id, dataset="page", source="api", day=d, page=url, clicks=2, impressions=40, position=6))
        db.flush()
        f = results._window_figures(db, sub_id, d, d, url)  # noqa: SLF001
        assert f["impressions"] == 40 and f["dataset"] == "page"
        assert results._window_figures(db, sub_id, d, d, url, "q")["impressions"] == 10  # noqa: SLF001 - per query: query_page
        db.rollback()


def test_ga4_sync_sends_the_landing_page_filter(sites, monkeypatch):
    _, sub_id, _ = sites
    seen = []

    async def fake_run_report(client, token, pid, dims, metrics, start, end, dimension_filter=None):
        seen.append(dimension_filter)
        return [], {"row_count": 0, "truncated": False}

    async def none(*a, **k):
        return None

    async def fake_token(db, user_id):
        return "not-a-real-token"
    monkeypatch.setattr(ga4, "run_report", fake_run_report)
    monkeypatch.setattr(ga4, "_token", fake_token)
    monkeypatch.setattr(ga4, "_property_info", none)
    monkeypatch.setattr(ga4, "_key_events", none)
    monkeypatch.setattr(ga4, "_incompatible", none)
    with session_scope() as db:
        db.add(Ga4Link(site_id=sub_id, property_id="123", property_name="Shared"))
        db.commit()
        out = asyncio.run(ga4.sync(db, 1, sub_id, days=7))  # the fake returns no rows; what matters is what was asked
        assert out["ok"]
    assert seen and all(f == {"filter": {"fieldName": "landingPage", "stringFilter": {"matchType": "FULL_REGEXP", "value": r"/imc([/?#].*)?"}}}
                        for f in seen)
