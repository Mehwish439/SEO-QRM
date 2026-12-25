"""Backlink Intelligence & Strategy: imports (GSC exports and CSV), data categories, SearXNG discovery with page checks, competitor gaps,
outreach workflow, AI link-building strategies, quality signals, report, data sources, project isolation and migration 0014.
No network: SearXNG is an httpx MockTransport, page fetches and link checks are fakes, the AI provider is a fake ``ai.complete``."""
from __future__ import annotations

import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import uuid
import zipfile
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from app.ai_providers.errors import AIUnavailableError
from app.db import session_scope
from app.integrations import ai
from app.models import Backlink, LinkProspect, SeoStrategy, utcnow
from app.serp import analyzer, discovery
from app.services import backlink_import, backlink_profile, link_discovery
from app.services.settings_store import get_setting, set_setting
from tests.conftest import wait_for_job
from tests.test_qrm import make_crawl, make_site, new_user


@pytest.fixture(autouse=True)
def _fresh_provider_state():
    analyzer.clear_cache()
    analyzer._HEALTH.clear()  # noqa: SLF001 - per-process health; each test starts clean
    yield
    analyzer.clear_cache()
    analyzer._HEALTH.clear()  # noqa: SLF001


@pytest.fixture
def bl(client, fixture_site):
    h = new_user(client, f"bl-{uuid.uuid4().hex[:8]}@example.com")
    sid = make_site(client, h, fixture_site, "Acme Web Studio")
    base = fixture_site.url
    service = base + "/services/web-design/"
    make_crawl(sid, utcnow() - timedelta(hours=1), {base + "/": {"title": "Home", "h1": "Acme Web Studio"},
                                                    service: {"title": "Web Design Services", "h1": "Web Design"}}, [], 80.0)
    return {"h": h, "sid": sid, "base": base, "service": service, "domain": link_discovery._dom(base)}  # noqa: SLF001


def inputs(s: dict, **over) -> dict:
    inp = {"site_id": s["sid"], "domain": s["domain"], "site_name": "Acme Web Studio", "services": ["web design"], "categories": ["web design"],
           "places": [], "market": {"country": "us", "lang": "en"}, "market_key": None, "competitor_domains": {"rival.example"},
           "pages": [{"url": s["base"] + "/", "title": "Home", "h1": "Acme Web Studio"},
                     {"url": s["service"], "title": "Web Design Services", "h1": "Web Design"}]}
    inp.update(over)
    return inp


def upload(client, s, path: str, name: str, data: bytes, mappings: dict | None = None):
    form = {"mappings": json.dumps(mappings)} if mappings else None
    return client.post(f"/api/sites/{s['sid']}{path}", headers=s["h"], files={"file": (name, data, "text/csv")}, data=form)


# ----------------------------------------------------------------------------- imports
def test_gsc_links_export_preview_validates_then_commit_never_overwrites(client, bl):
    data = ("Linking page,Last crawled\n"
            "https://news.example.org/story,2026-11-30\n"
            "ftp://files.example.com/a,2026-11-30\n"
            f"{bl['base']}/internal-page,2026-11-30\n"
            "https://news.example.org/story,2026-11-30\n"
            'https://blog.example.net/post,"Dec 3, 2026"\n').encode()
    p = upload(client, bl, "/backlink-intel/imports/preview", "Latest links.csv", data)
    assert p.status_code == 200, p.text
    f = p.json()["files"][0]
    assert (f["format"], f["provider"], f["provider_label"]) == ("gsc_latest_links", "gsc_export", "GSC reported")
    assert (f["rows_total"], f["valid_count"], f["invalid"], f["duplicates_in_file"]) == (5, 2, 2, 1)
    reasons = " | ".join(x["reason"] for x in f["problems"])
    assert "not a valid http(s) URL" in reasons and "internal link" in reasons and "earlier row" in reasons
    assert client.get(f"/api/sites/{bl['sid']}/backlinks", headers=bl["h"]).json()["total"] == 0  # preview wrote nothing

    c = upload(client, bl, "/backlink-intel/imports", "Latest links.csv", data).json()
    assert c["added"] == 2 and c["invalid"] == 2
    rows = client.get(f"/api/sites/{bl['sid']}/backlinks", headers=bl["h"], params={"category": "imported_unverified"}).json()["items"]
    assert len(rows) == 2 and {r["source"] for r in rows} == {"GSC reported"} and all(r["confidence"] == "high" for r in rows)
    assert all(r["discovered_at"] for r in rows) and all(r["category"] == "imported_unverified" for r in rows)
    again = upload(client, bl, "/backlink-intel/imports", "Latest links.csv", data).json()
    assert again["added"] == 0 and again["duplicates"] == 3
    hist = client.get(f"/api/sites/{bl['sid']}/backlink-intel/imports", headers=bl["h"]).json()["items"]
    assert [i["added"] for i in hist] == [0, 2] and hist[1]["provider_label"] == "GSC reported"
    det = client.get(f"/api/backlink-imports/{hist[1]['id']}", headers=bl["h"]).json()
    assert det["rows_still_stored"] == 2 and len(det["problems"]) == 3


def test_gsc_zip_with_top_linking_sites_and_summary_tables(client, bl):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Top linking sites.csv", "Site,Linking pages,Target pages\nexample.com,12,3\nfriends.example.org,4,1\n")
        z.writestr("Top linked pages.csv", f"Target page,Incoming links,Linking sites\n{bl['base']}/,20,5\n")
        z.writestr("Top linking text.csv", "Linking text\nacme web studio\n")
    p = upload(client, bl, "/backlink-intel/imports/preview", "export.zip", buf.getvalue())
    assert p.status_code == 200, p.text
    p = p.json()
    assert [f["format"] for f in p["files"]] == ["gsc_top_linking_sites", "gsc_top_linked_pages", "gsc_top_linking_text"]
    c = upload(client, bl, "/backlink-intel/imports", "export.zip", buf.getvalue()).json()
    assert c["added"] == 2 and [i["summary_only"] for i in c["imports"]] == [False, True, True]
    rows = client.get(f"/api/sites/{bl['sid']}/backlinks", headers=bl["h"]).json()["items"]
    assert {(r["source_domain"], r["reported_links"], r["domain_level"], r["confidence"]) for r in rows} == {
        ("example.com", 12, True, "low"), ("example.org", 4, True, "low")}
    prof = client.get(f"/api/sites/{bl['sid']}/backlink-intel/profile", headers=bl["h"]).json()
    assert prof["gsc_top_linked_pages"]["rows"][0]["incoming_links"] == 20
    assert "no free source gives a complete backlink index" in prof["coverage_note"]


def test_generic_csv_with_mapping_rel_attributes_and_target_checks(client, bl):
    data = (b"From,To,Text,Attributes,Found\n"
            b"https://a.example.com/p,/services/web-design/,web design,sponsored ugc,2026-10-01\n"
            b"https://b.example.com/x,https://other.example/y,x,,\n")
    m = {"links.csv": {"source_url": "From", "target_url": "To", "anchor": "Text", "rel": "Attributes", "discovered_at": "Found"}}
    assert upload(client, bl, "/backlink-intel/imports/preview", "links.csv", data, {"links.csv": {"source_url": "Nope"}}).status_code == 400
    c = upload(client, bl, "/backlink-intel/imports", "links.csv", data, m).json()
    assert c["added"] == 1 and c["invalid"] == 1
    r = client.get(f"/api/sites/{bl['sid']}/backlinks", headers=bl["h"]).json()["items"][0]
    assert (r["target_url"], r["rel"], r["nofollow"], r["source"]) == (bl["service"], "sponsored ugc", True, "CSV imported")
    assert r["discovered_at"].startswith("2026-10-01")
    assert upload(client, bl, "/backlink-intel/imports", "x.csv", b"foo,bar\n1,2\n").status_code == 400


BAD_URLS = ["not-a-url", "https://not-a-url", "mailto:a@b.com", "https://mailto:a@b.com", "ftp://files.example.com/a", "javascript:alert(1)",
            "file:///etc/passwd", "data:text/html,x", "http:example.com", "https://foo..com/x", "https://-bad-.com/", "https://.example.com/",
            "https://exa mple.com/", "https://user:pw@evil.example/", "https://999.1.1.1/", "https://example.c/", "https://example.123/",
            "https://example.com:99999/", "intranet", "https://intranet:3000/x", "https://localhost..com/", "ftp://localhost/x"]
GOOD_URLS = {"https://blog.sub.example.co.uk/post": "https://blog.sub.example.co.uk/post", "https://my_blog.blogspot.com/p": "https://my_blog.blogspot.com/p",
             "http://example.org:8080/x": "http://example.org:8080/x", "b\u00fccher.de/x": "https://xn--bcher-kva.de/x", "www.example.net/a": "https://www.example.net/a",
             "HTTPS://News.Example.ORG/Story?id=1": "https://news.example.org/Story?id=1", "https://93.184.216.34/page": "https://93.184.216.34/page",
             "http://[2001:db8::1]/x": "http://[2001:db8::1]/x", "example.com:8080/x": "https://example.com:8080/x", "https://example.com./a": "https://example.com/a",
             "http://localhost:8000/page?x=1": "http://localhost:8000/page?x=1", "localhost:3000/x": "https://localhost:3000/x", "https://LOCALHOST/": "https://localhost/",
             "http://localhost/": "http://localhost/"}


@pytest.mark.parametrize("value", BAD_URLS)
def test_import_url_validation_rejects_malformed_urls_hosts_and_schemes(value):
    assert backlink_import._http_url(value) is None  # noqa: SLF001


@pytest.mark.parametrize("value,expected", list(GOOD_URLS.items()))
def test_import_url_validation_keeps_valid_urls_and_subdomains(value, expected):
    assert backlink_import._http_url(value) == expected  # noqa: SLF001


def test_import_url_validation_relative_targets_use_the_project_host():
    assert backlink_import._http_url("/services/", "http://127.0.0.1:5000/", ("127.0.0.1",)) == "http://127.0.0.1:5000/services/"  # noqa: SLF001
    assert backlink_import._http_url("/x", "http://intranet:8000/", ("intranet",)) == "http://intranet:8000/x"  # noqa: SLF001
    assert backlink_import._http_url("https://intranet/x") is None  # noqa: SLF001 - a dotless host only passes as the project's own


def test_preview_rejects_invalid_sources_and_domains_with_reasons(client, bl):
    rows = "".join(f"{u.replace(',', '%2C')},/\n" for u in BAD_URLS)
    good = ["https://blog.sub.example.co.uk/post", "https://my_blog.blogspot.com/p", "www.example.net/a"]
    data = ("Source URL,Target URL\n" + rows + "".join(f"{u},/\n" for u in good)).encode()
    f = upload(client, bl, "/backlink-intel/imports/preview", "links.csv", data).json()["files"][0]
    assert (f["valid_count"], f["invalid"]) == (len(good), len(BAD_URLS))
    assert all(p["reason"].startswith("Source is not a valid http(s) URL") for p in f["problems"])
    assert sorted(r["source_url"] for r in f["sample"]) == ["https://blog.sub.example.co.uk/post", "https://my_blog.blogspot.com/p", "https://www.example.net/a"]
    sites = b"Site,Linking pages\nnot-a-url,3\n-bad-.com,2\nftp://files.example.com,1\nnews.example.org,4\nlocalhost,1\n"
    f = upload(client, bl, "/backlink-intel/imports/preview", "sites.csv", sites, {"sites.csv": {"source_domain": "Site"}}).json()["files"][0]
    assert (f["valid_count"], f["invalid"]) == (2, 3)
    assert {p["reason"].split(":")[0] for p in f["problems"]} == {"Source domain is not a valid domain"}
    with session_scope() as db:  # previews never write
        assert db.query(Backlink).filter(Backlink.site_id == bl["sid"]).count() == 0


# ----------------------------------------------------------------------------- categories are never mixed
def test_categories_are_counted_separately(client, bl):
    now = utcnow()
    with session_scope() as db:
        db.add_all([
            Backlink(site_id=bl["sid"], source_url="https://a.example/1", source_domain="a.example", origin="csv", status="live", last_checked=now, verified_live_at=now),
            Backlink(site_id=bl["sid"], source_url="https://b.example/1", source_domain="b.example", origin="csv", status="live", last_checked=now - timedelta(days=200)),
            Backlink(site_id=bl["sid"], source_url="https://c.example/1", source_domain="c.example", origin="csv", status="lost", last_checked=now,
                     verified_live_at=now - timedelta(days=40)),
            Backlink(site_id=bl["sid"], source_url="https://d.example/1", source_domain="d.example", origin="gsc_export"),
            LinkProspect(site_id=bl["sid"], domain="p.example", source_url="https://p.example/", category="resource_pages"),
            LinkProspect(site_id=bl["sid"], domain="g.example", source_url="https://g.example/", category="competitor_gap"),
        ])
    o = client.get(f"/api/sites/{bl['sid']}/backlink-intel/overview", headers=bl["h"]).json()
    c = o["categories"]
    assert (c["confirmed"]["links"], c["previously_confirmed"]["links"], c["imported_unverified"]["links"]) == (1, 2, 1)
    assert (c["discovered_opportunity"]["prospects"], c["potential_competitor_link"]["prospects"]) == (1, 1)
    assert "links" not in c["discovered_opportunity"] and c["internal_link"]["crawl_id"]
    assert "never counted as backlinks" in o["note"]


# ----------------------------------------------------------------------------- discovery
def _searx(monkeypatch, bl, fail: bool = False):
    calls = []

    def handler(req):
        q = req.url.params["q"]
        calls.append(q)
        if fail:
            return httpx.Response(503, text="down")
        res = []
        if q.startswith('"Acme Web Studio"'):
            res = [{"url": "https://mentionsite.com/review", "title": "Acme Web Studio review", "content": "We worked with Acme Web Studio", "engine": "bing"},
                   {"url": "https://linkersite.net/p", "title": "Acme Web Studio partners", "content": "Acme Web Studio", "engine": "bing"},
                   {"url": "https://www.yelp.com/biz/acme", "title": "Acme Web Studio - Yelp", "content": "Acme Web Studio reviews", "engine": "bing"},
                   {"url": "https://www.facebook.com/acme", "title": "Acme Web Studio | Facebook", "content": "Acme Web Studio", "engine": "bing"}]
        elif q.startswith('"rival.example"'):
            res = [{"url": "https://gapsite.org/best-agencies", "title": "Best web design agencies", "content": "rival.example and others",
                    "engine": "google cse"},
                   {"url": "https://rival.example/about", "title": "About Rival", "content": "rival.example", "engine": "google cse"}]
        elif q == "web design resources":
            res = [{"url": "https://resourcehub.org/web-design-links", "title": "Web design resources and links", "content": "Useful web design tools",
                    "engine": "bing"}]
        return httpx.Response(200, json={"query": q, "results": res})
    monkeypatch.setattr(analyzer, "make_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=5))

    async def no_wait(_s):
        return None
    monkeypatch.setattr(analyzer, "_pause", no_wait)
    monkeypatch.setattr(discovery, "load_inputs", lambda db, site, c, lang: inputs(bl))
    pages = {
        "https://mentionsite.com/review": {"ok": True, "title": "Review", "text": "A review of Acme Web Studio, a web design team.", "links": []},
        "https://linkersite.net/p": {"ok": True, "title": "Partners", "text": "Acme Web Studio",
                                         "links": [{"url": bl["base"] + "/", "anchor": "Acme", "nofollow": False}]},
        "https://gapsite.org/best-agencies": {"ok": True, "title": "Best agencies", "text": "web design agencies",
                                                      "links": [{"url": "https://rival.example/", "anchor": "Rival", "nofollow": False}]},
        "https://resourcehub.org/web-design-links": {"ok": True, "title": "Resources", "text": "web design resources", "links": [
            {"url": "https://dead.example.com/gone", "anchor": "web design checklist", "nofollow": False},
            {"url": "https://alive.example.com/ok", "anchor": "tools", "nofollow": False}]},
    }

    async def fetch_page(url):
        return pages.get(url, {"ok": False, "status": 404, "error": "HTTP 404"})

    async def link_status(urls):
        return {u: 404 if "dead" in u else 200 for u in urls}
    monkeypatch.setattr(link_discovery, "fetch_page", fetch_page)
    monkeypatch.setattr(link_discovery, "link_status", link_status)
    return calls


@pytest.fixture
def searx_on():
    with session_scope() as db:
        before = get_setting(db, "serp")
        set_setting(db, "serp", {"provider": "searxng", "searxng_url": "http://searx.test"})
    yield
    with session_scope() as db:
        set_setting(db, "serp", before)


def _discover(client, s) -> dict:
    r = client.post(f"/api/sites/{s['sid']}/backlink-intel/discover", headers=s["h"], json={})
    assert r.status_code == 202, r.text
    return wait_for_job(client, s["h"], r.json()["job_id"])


def test_discovery_keeps_search_evidence_apart_from_confirmed_links(client, bl, searx_on, monkeypatch):
    calls = _searx(monkeypatch, bl)
    job = _discover(client, bl)
    assert job["status"] == "completed", job.get("error")
    res = job["result"]
    assert any(q.startswith('"Acme Web Studio" -site:') for q in calls) and '"rival.example" -site:rival.example' in calls
    assert res["verified_backlinks_found"] == 1 and res["broken_link_pages"] == 1
    assert any("directory" in k for k in res["results_excluded"]) and any("social" in k for k in res["results_excluded"])
    items = {(p["domain"], p["category"]): p for p in client.get(f"/api/sites/{bl['sid']}/link-prospects", headers=bl["h"]).json()["items"]}
    assert set(items) == {("mentionsite.com", "unlinked_mentions"), ("gapsite.org", "competitor_gap"), ("resourcehub.org", "resource_pages"),
                          ("resourcehub.org", "broken_links")}
    mention = items[("mentionsite.com", "unlinked_mentions")]
    assert mention["verification"] == "page_checked" and mention["confidence"] == "high" and mention["links_to_site"] is False
    assert mention["target_url"] == bl["base"] + "/" and mention["source"] == "SearXNG discovered"
    gap = items[("gapsite.org", "competitor_gap")]
    assert gap["verification"] == "link_seen" and gap["competitor_domains"] == ["rival.example"] and gap["is_gap"]
    assert gap["record_kind"] == "Potential competitor link"
    assert any(e["kind"] == "search_result" and e["query"] for e in gap["evidence"])
    assert any("links to rival.example" in e["text"] for e in gap["evidence"])
    broken = items[("resourcehub.org", "broken_links")]
    assert any(e["kind"] == "broken_link" and "HTTP 404" in e["text"] for e in broken["evidence"]) and broken["target_url"] == bl["service"]
    assert all(p["priority_detail"]["basis"].startswith("QRM's transparent score") for p in items.values())
    links = client.get(f"/api/sites/{bl['sid']}/backlinks", headers=bl["h"], params={"category": "confirmed"}).json()["items"]
    assert [(r["source_url"], r["source"]) for r in links] == [("https://linkersite.net/p", "SearXNG discovered")]  # found on the page
    gaps = client.get(f"/api/sites/{bl['sid']}/backlink-intel/gaps", headers=bl["h"]).json()
    assert gaps["competitors"][0]["competitor"] == "rival.example" and gaps["competitors"][0]["link_seen"] == 1

    # a rerun adds evidence but never touches the person's workflow state or notes
    pid = mention["id"]
    assert client.post(f"/api/link-prospects/{pid}/status", headers=bl["h"], json={"status": "qualified"}).status_code == 200
    assert client.post(f"/api/link-prospects/{pid}/notes", headers=bl["h"], json={"note": "Spoke to the editor"}).status_code == 200
    analyzer.clear_cache()
    assert _discover(client, bl)["status"] == "completed"
    p = client.get(f"/api/link-prospects/{pid}", headers=bl["h"]).json()
    assert p["status"] == "qualified" and "Spoke to the editor" in p["notes"]
    assert [e["kind"] for e in p["history"]].count("rediscovered") == 1
    assert len({(e["kind"], e.get("query"), e.get("url"), e["text"]) for e in p["evidence"]}) == len(p["evidence"])


def test_discovery_reports_provider_failure_and_missing_configuration(client, bl, searx_on, monkeypatch):
    _searx(monkeypatch, bl, fail=True)
    job = _discover(client, bl)
    assert job["status"] == "failed" and "search provider failed" in job["error"]
    with session_scope() as db:
        set_setting(db, "serp", {"provider": "none"})
    r = client.post(f"/api/sites/{bl['sid']}/backlink-intel/discover", headers=bl["h"], json={})
    assert r.status_code == 409 and "No search provider" in r.json()["detail"]


# ----------------------------------------------------------------------------- discovery quality (issues found in the live QA run)
def _noisy(monkeypatch, bl, per_run: int | None = None):
    """A SearXNG answer like the live one: unrelated pages for quoted competitor queries, other organisations sharing an acronym,
    paid-link marketplaces, classifieds and contact-data sites."""
    from types import SimpleNamespace

    from app.services import competitors as comp_service
    from app.services import site_profile
    b = bl["base"]
    calls = []

    def r(url, title, content):
        return {"url": url, "title": title, "content": content, "engine": "bing"}

    def handler(req):
        q = req.url.params["q"]
        calls.append(q)
        res = []
        if q.startswith('"Acme Web Studio"'):
            res = [r("https://acronym-only.org/news", "Acme Web Studio? No: AWS news", "Acme Web Studio"),
                   r("https://realmention.com/post", "Agencies we hired", "We hired Acme Web Studio for our site"),
                   r("https://cloudnews.example/aws", "AWS news", "AWS launches a new region")]
        elif q.startswith('"rival.example"') or q.startswith('"other-rival.example"'):
            res = [r("https://hobart-travel.example/guide", "Hobart travel guide", "Things to do in Hobart"),
                   r("https://namesonly.org/list", "Top agencies", "rival.example is listed here"),
                   r("https://snippetonly.net/x", "Agencies", "rival.example"),
                   r("https://linkspage.org/a", "Agency list", "rival.example and other-rival.example")]
        elif q == "web design resources":
            res = [r("https://adsy.com/guest-author", "Web design guest posts", "web design"),
                   r("https://www.olx.com.pk/item", "Web design adapter", "web design"),
                   r("https://rocketreach.co/rival-email", "Rival web design emails", "web design"),
                   r("https://buylinks.example/web-design", "Web design resources - buy backlinks today", "web design"),
                   r("https://travel-blog.example/web-design-resources", "Web design resources", "web design"),
                   r("https://goodhub.org/web-design", "Web design resources list", "Useful web design tools")]
        elif q == 'web design "write for us"':
            res = [r("https://guestpay.example/write-for-us", "Write for us: web design", "Submit a web design article")]
        return httpx.Response(200, json={"query": q, "results": res})
    monkeypatch.setattr(analyzer, "make_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=5))

    async def no_wait(_s):
        return None
    monkeypatch.setattr(analyzer, "_pause", no_wait)
    pages = [{"url": b + "/author/jane/", "title": "Web design resources by Jane", "h1": "Jane"},
             {"url": b + "/blog/page/2/", "title": "Web design resources page 2", "h1": "Blog"},
             {"url": b + "/tag/web-design/", "title": "Web design resources tag", "h1": "Web design"},
             {"url": b + "/", "title": "Home", "h1": "AWS"},
             {"url": bl["service"], "title": "Web Design Services", "h1": "Web Design"}]
    monkeypatch.setattr(discovery, "load_inputs", lambda db, site, c, lang: inputs(bl, site_name="AWS", pages=pages,
                                                                                    competitor_domains={"rival.example", "other-rival.example"}))
    profile = {"sections": {"business": [{"label": "Business name", "value": "Acme Web Studio", "kind": "fact"},
                                         {"label": "Business name", "value": "Wrong Name Company", "kind": "rejected"}]}}
    monkeypatch.setattr(site_profile, "current", lambda db, sid: SimpleNamespace(profile=profile))
    monkeypatch.setattr(comp_service, "active_competitors", lambda db, sid, limit=None: [SimpleNamespace(domain="rival.example", name="Rival Studio LLC"),
                                                                                         SimpleNamespace(domain="other-rival.example", name="Other Rival®")])
    texts = {"https://acronym-only.org/news": ("AWS", "AWS re:Invent cloud news and AWS pricing", []),
             "https://realmention.com/post": ("Agencies", "We hired Acme Web Studio to redesign our web design.", []),
             "https://namesonly.org/list": ("Top agencies", "Rival Studio is one of the web design agencies we like.", []),
             "https://snippetonly.net/x": ("Recipes", "Cooking recipes for the weekend.", []),
             "https://linkspage.org/a": ("Agency list", "web design agencies", [{"url": "https://rival.example/", "anchor": "Rival", "nofollow": False}]),
             "https://travel-blog.example/web-design-resources": ("Hobart", "Hobart travel, beaches and food.", []),
             "https://goodhub.org/web-design": ("Resources", "web design resources list", []),
             "https://guestpay.example/write-for-us": ("Write for us", "Submit your web design article. Price per post: 50 dollars.", [])}

    async def fetch_page(url):
        if url not in texts:
            return {"ok": False, "status": 404, "error": "HTTP 404"}
        t, txt, links = texts[url]
        return {"ok": True, "title": t, "text": txt, "links": links}

    async def link_status(urls):
        return {u: 200 for u in urls}
    monkeypatch.setattr(link_discovery, "fetch_page", fetch_page)
    monkeypatch.setattr(link_discovery, "link_status", link_status)
    if per_run:
        monkeypatch.setattr(link_discovery, "COMPETITORS_PER_RUN", per_run)
    return calls


def test_discovery_verifies_mentions_on_the_fetched_page_and_rejects_noise(client, bl, searx_on, monkeypatch):
    calls = _noisy(monkeypatch, bl)
    job = _discover(client, bl)
    assert job["status"] == "completed", job.get("error")
    res = job["result"]
    # an acronym is never searched or matched on its own; the full business name from the Business Profile is (rejected names are not)
    assert any(q.startswith('"Acme Web Studio" -site:') for q in calls) and not any(q.startswith('"AWS"') for q in calls)
    assert not any("Wrong Name Company" in q for q in calls)
    ex, rj = res["results_excluded"], res["pages_rejected"]
    assert ex["the result does not name the business"] == 1 and ex["the result does not mention the competitor"] == 4
    # (Hobart under both competitor queries, plus two results that name rival.example but not other-rival.example under the latter)
    assert ex["sells link placements (QRM never buys links)"] == 1 and ex["classified-ads site"] == 1 and ex["contact-data / people-search site"] == 1
    assert ex["offers paid links or sponsored posts"] == 1
    assert rj == {"the fetched page does not name the business": 1, "the fetched page neither names nor links to the competitor": 1,
                  "the fetched page has no topic overlap with your services": 1, "the fetched page offers paid links or sponsored posts": 1}
    assert sorted(res["competitors_searched"]) == ["other-rival.example", "rival.example"]
    items = {(p["domain"], p["category"]): p for p in client.get(f"/api/sites/{bl['sid']}/link-prospects", headers=bl["h"]).json()["items"]}
    assert set(items) == {("realmention.com", "unlinked_mentions"), ("namesonly.org", "competitor_gap"), ("linkspage.org", "competitor_gap"),
                          ("goodhub.org", "resource_pages")}
    texts = [e["text"] for p in items.values() for e in p["evidence"]]
    assert not any("mentions the competitor" in t for t in texts)  # the old unverified claim is never written
    named = items[("namesonly.org", "competitor_gap")]
    assert named["verification"] == "page_checked" and not named["is_gap"]
    assert any(e["text"] == "QRM fetched the page: it names rival.example but has no link to it." for e in named["evidence"])
    linked = items[("linkspage.org", "competitor_gap")]
    assert linked["verification"] == "link_seen" and linked["is_gap"]
    mention = items[("realmention.com", "unlinked_mentions")]
    assert any(e["text"] == "The page names your business but has no link to your website." for e in mention["evidence"])
    # targets are never author, tag or paginated archive pages
    assert mention["target_url"] == bl["base"] + "/" and items[("goodhub.org", "resource_pages")]["target_url"] == bl["service"]
    assert all(not re.search(r"/(author|tag)/|/page/\d", p["target_url"] or "") for p in items.values())

    # a gap is only a verified competitor link; a rejected prospect keeps its history but is no longer counted
    g = client.get(f"/api/sites/{bl['sid']}/backlink-intel/gaps", headers=bl["h"]).json()
    assert (g["total"], g["gaps"], g["rejected"]) == (2, 1, 0)
    by = {c["competitor"]: c for c in g["competitors"]}
    assert by["rival.example"]["link_seen"] == 1 and by["rival.example"]["mentioned_only"] == 1
    r = client.post(f"/api/link-prospects/{linked['id']}/status", headers=bl["h"], json={"status": "rejected", "note": "Not relevant"})
    assert r.status_code == 200
    g = client.get(f"/api/sites/{bl['sid']}/backlink-intel/gaps", headers=bl["h"]).json()
    assert (g["total"], g["gaps"], g["rejected"]) == (1, 0, 1)
    cats = client.get(f"/api/sites/{bl['sid']}/backlink-intel/overview", headers=bl["h"]).json()["categories"]
    assert (cats["potential_competitor_link"]["prospects"], cats["discovered_opportunity"]["prospects"]) == (1, 2)
    hist = client.get(f"/api/link-prospects/{linked['id']}", headers=bl["h"]).json()["history"]
    assert any(e["from_status"] == "discovered" and e["to_status"] == "rejected" and e["note"] == "Not relevant" for e in hist)
    assert hist[0]["kind"] == "discovered"  # the discovery event is kept


def test_competitor_searches_rotate_across_runs(client, bl, searx_on, monkeypatch):
    calls = _noisy(monkeypatch, bl, per_run=1)
    first = _discover(client, bl)["result"]["competitors_searched"]
    analyzer.clear_cache()
    second = _discover(client, bl)["result"]["competitors_searched"]
    assert first == ["other-rival.example"] and second == ["rival.example"]
    assert sum(q.startswith('"other-rival.example"') for q in calls) == 1 and sum(q.startswith('"rival.example"') for q in calls) == 1


def test_build_queries_rotation_covers_every_verified_competitor(bl):
    comps = {f"comp{i:02d}.example" for i in range(10)}
    seen, runs = set(), 0
    while seen != comps:
        q, _ = link_discovery.build_queries(inputs(bl, competitor_domains=comps), competitor_offset=runs * link_discovery.COMPETITORS_PER_RUN)
        batch = [x["query"].split('"')[1] for x in q if x["category"] == "competitor_gap"]
        assert len(batch) == link_discovery.COMPETITORS_PER_RUN
        seen |= set(batch)
        runs += 1
    assert runs == 3  # 10 competitors, 4 per run
    q, _ = link_discovery.build_queries(inputs(bl, competitor_domains=comps), ["competitor_gap"])
    assert len(q) == 10  # a competitor-only run searches all of them


def test_brand_terms_and_exclusion_rules():
    inp = {"domain": "qualityresource.net", "site_name": "QRM", "brand_names": ["Quality Resource Marketing"]}
    assert link_discovery.brand_terms(inp) == ["qualityresource.net", "qualityresource", "quality resource marketing"]
    assert not link_discovery.mentions("What is Quality Risk Management (QRM)?", link_discovery.brand_terms(inp))
    assert link_discovery.mentions("Built by Quality Resource Marketing.", link_discovery.brand_terms(inp))
    assert link_discovery.mentions("see qualityresource.net/seo", link_discovery.brand_terms(inp))
    assert not link_discovery.distinctive("QRM") and not link_discovery.distinctive("M2E") and link_discovery.distinctive("DesignScout®")
    q, notes = link_discovery.build_queries({"domain": "qualityresource.net", "site_name": "QRM", "services": [], "competitor_domains": set()})
    assert [x["query"] for x in q] == ['"qualityresource.net" -site:qualityresource.net'] and any("too short or ambiguous" in n for n in notes)
    ex = {"domain": "qualityresource.net", "competitor_domains": set()}
    assert link_discovery._excluded("linkpanda.com", ex) == "sells link placements (QRM never buys links)"  # noqa: SLF001
    assert link_discovery._excluded("olx.com.pk", ex) == "classified-ads site"  # noqa: SLF001
    assert link_discovery._excluded("rocketreach.co", ex) == "contact-data / people-search site"  # noqa: SLF001
    assert link_discovery._excluded("b2bea.org", ex) is None  # noqa: SLF001
    assert link_discovery.PAID_LINK_TEXT.search("Buy high-quality backlinks") and not link_discovery.PAID_LINK_TEXT.search("Why you should never buy a domain")
    pages = [{"url": "https://x.example/author/a/"}, {"url": "https://x.example/tag/seo/"}, {"url": "https://x.example/blog/page/3/"},
             {"url": "https://x.example/blog/?paged=2"}, {"url": "https://x.example/"}, {"url": "https://x.example/services/seo/"}]
    assert [p["url"] for p in link_discovery.target_pages(pages)] == ["https://x.example/", "https://x.example/services/seo/"]
    assert link_discovery.home_page(pages) == "https://x.example/"


def _scenario(monkeypatch, bl, results: dict, pages: dict, competitors: dict | None = None, **inp_over):
    """Mocked discovery: ``results`` maps a query prefix to [(url, title, snippet)], ``pages`` maps a URL to (title, text, links)."""
    from types import SimpleNamespace

    from app.services import competitors as comp_service
    from app.services import site_profile
    competitors = competitors or {"rival.example": "Rival Studio LLC"}

    def handler(req):
        q = req.url.params["q"]
        res = next((v for k, v in results.items() if q.startswith(k)), [])
        return httpx.Response(200, json={"query": q, "results": [{"url": u, "title": t, "content": c, "engine": "bing"} for u, t, c in res]})
    monkeypatch.setattr(analyzer, "make_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=5))

    async def no_wait(_s):
        return None
    monkeypatch.setattr(analyzer, "_pause", no_wait)
    monkeypatch.setattr(discovery, "load_inputs", lambda db, site, c, lang: inputs(bl, competitor_domains=set(competitors), **inp_over))
    monkeypatch.setattr(site_profile, "current", lambda db, sid: None)
    monkeypatch.setattr(comp_service, "active_competitors", lambda db, sid, limit=None: [SimpleNamespace(domain=d, name=n) for d, n in competitors.items()])

    async def fetch_page(url):
        if url not in pages:
            return {"ok": False, "status": 404, "error": "HTTP 404"}
        t, txt, links = pages[url]
        return {"ok": True, "title": t, "text": txt, "links": [{"url": lk, "anchor": "x", "nofollow": False} for lk in links]}

    async def link_status(urls):
        return {u: 200 for u in urls}
    monkeypatch.setattr(link_discovery, "fetch_page", fetch_page)
    monkeypatch.setattr(link_discovery, "link_status", link_status)


def test_discovery_rejects_competitor_own_sites_company_profiles_and_link_farms(client, bl, searx_on, monkeypatch):
    _scenario(monkeypatch, bl, {
        '"rival.example"': [("https://rival-austin.example/quote", "Request a quote | Rival Studio", "Contact rival.example"),
                            ("https://sister.example/about", "About us", "rival.example"),
                            ("https://www.bloomberg.com/profile/company/123:US", "Rival Studio LLC - Company Profile", "rival.example"),
                            ("https://www.dnb.com/business-directory/rival", "Rival Studio LLC", "rival.example"),
                            ("https://localmoms.example/resources", "Family & Business Resources - Local Moms", "rival.example and more")],
        "web design resources": [("https://swap.example/links", "Web design link exchange", "web design"),
                                 ("https://farm.example/web-design", "Web design resources", "web design"),
                                 ("https://suggest.example/web-design", "Web design resources", "web design")]},
        {"https://sister.example/about": ("About | Rival Studio", "Rival Studio is a web design agency.", []),
         "https://localmoms.example/resources": ("Resources", "web design and other local businesses", ["https://rival.example/"]),
         "https://farm.example/web-design": ("Resources", "web design resources. Reciprocal links welcome.", []),
         "https://suggest.example/web-design": ("Resources", "web design resources. Submit your site to be listed.", [])})
    job = _discover(client, bl)
    assert job["status"] == "completed", job.get("error")
    ex, rj = job["result"]["results_excluded"], job["result"]["pages_rejected"]
    assert ex["the competitor's own website under another domain"] == 1 and ex["business-data / company-profile page"] == 1
    assert ex["business-data / company-profile database"] == 1 and ex["link farm, link exchange or link-submission page"] == 1
    assert rj == {"the fetched page is the competitor's own website under another domain": 1,
                  "the fetched page is a link farm, link exchange or link-submission page": 1}
    items = {(p["domain"], p["category"]): p for p in client.get(f"/api/sites/{bl['sid']}/link-prospects", headers=bl["h"]).json()["items"]}
    # a genuine third-party page linking to the competitor is a gap; a resource page that accepts suggestions stays an opportunity
    assert set(items) == {("localmoms.example", "competitor_gap"), ("suggest.example", "resource_pages")}
    assert items[("localmoms.example", "competitor_gap")]["is_gap"]


def test_target_pages_skip_search_thin_and_weak_matches():
    pages = [{"url": "https://x.example/", "title": "Home", "type": "homepage"},
             {"url": "https://x.example/?s=seo", "title": "Search results for seo web design", "type": "search"},
             {"url": "https://x.example/search/seo/", "title": "SEO web design search"},
             {"url": "https://x.example/category/seo/", "title": "SEO web design", "type": "category_archive"},
             {"url": "https://x.example/hello-world/", "title": "Hello world web design", "type": "default_content"},
             {"url": "https://x.example/thin-seo-web-design/", "title": "SEO web design tips", "type": "blog_post"},
             {"url": "https://x.example/services/web-design/", "title": "Web Design", "type": "service"},
             {"url": "https://x.example/blog/design-trends/", "title": "Design trends", "type": "blog_post"}]
    words = {"https://x.example/thin-seo-web-design/": 120, "https://x.example/services/web-design/": 900, "https://x.example/": 80}
    ok = [p["url"] for p in link_discovery.target_pages(pages, words)]
    assert ok == ["https://x.example/", "https://x.example/services/web-design/", "https://x.example/blog/design-trends/"]  # thin homepage kept
    stems = link_discovery.relevance._stems  # noqa: SLF001
    assert link_discovery._match_page(stems("web design checklist"), pages, words)[0] == "https://x.example/services/web-design/"  # noqa: SLF001
    # one shared word is enough for a service page but not for an article: no target rather than an unrelated one
    assert link_discovery._match_page(stems("fashion trends"), pages, words)[0] is None  # noqa: SLF001 - one word ("trends") with an article only
    assert link_discovery._match_page(stems("design trends report"), pages, words)[0] == "https://x.example/blog/design-trends/"  # noqa: SLF001
    assert link_discovery._match_page(stems("plumbing repair"), pages, words) == (None, "No crawled page of your website matches this prospect's "  # noqa: SLF001
                                                                                 "topic. Consider whether a suitable page exists before outreach.")


def test_discovery_isolation_status_preservation_and_no_fabricated_metrics(client, bl, searx_on, monkeypatch, fixture_site):
    _scenario(monkeypatch, bl, {
        '"rival.example"': [("https://localmoms.example/resources", "Resources - Local Moms", "rival.example")],
        "web design resources": [("https://goodhub.org/web-design", "Web design resources list", "Useful web design tools")]},
        {"https://localmoms.example/resources": ("Resources", "web design", ["https://rival.example/"]),
         "https://goodhub.org/web-design": ("Resources", "web design resources list", [])})
    other = new_user(client, f"iso-{uuid.uuid4().hex[:8]}@example.com")
    other_sid = make_site(client, other, fixture_site, "Other Co")
    assert _discover(client, bl)["status"] == "completed"
    mine = client.get(f"/api/sites/{bl['sid']}/link-prospects", headers=bl["h"]).json()["items"]
    assert len(mine) == 2
    # project isolation: nothing for the other project, and the other user can neither list nor open these prospects
    assert client.get(f"/api/sites/{other_sid}/link-prospects", headers=other).json()["total"] == 0
    assert client.get(f"/api/sites/{bl['sid']}/link-prospects", headers=other).status_code == 404
    assert all(client.get(f"/api/link-prospects/{p['id']}", headers=other).status_code == 404 for p in mine)
    assert client.post(f"/api/link-prospects/{mine[0]['id']}/status", headers=other, json={"status": "qualified"}).status_code == 404
    with session_scope() as db:
        assert {p.site_id for p in db.query(LinkProspect).filter(LinkProspect.id.in_([p["id"] for p in mine]))} == {bl["sid"]}
    # no fabricated metrics or evidence: only QRM's own labelled evidence and transparent score, no authority or traffic numbers
    banned = re.compile(r"domain[_ ]?(authority|rating)|\b(da|dr|trust[_ ]?flow|citation[_ ]?flow|traffic|backlinks?_count)\b", re.I)
    for p in mine:
        assert not any(banned.search(k) for k in p) and not any(banned.search(k) for k in p["priority_detail"])
        assert {e["source"] for e in p["evidence"]} <= {"SearXNG discovered", "Crawler detected", "Backlink data"}
        assert all(e["url"] in ("https://localmoms.example/resources", "https://goodhub.org/web-design") for e in p["evidence"] if e.get("url"))
        assert p["contact_email"] is None and p["contact_name"] is None
    assert client.get(f"/api/sites/{bl['sid']}/backlinks", headers=bl["h"]).json()["total"] == 0  # nothing linked to the site: no backlink
    # a person's decision and the history survive a re-run
    gap = next(p for p in mine if p["category"] == "competitor_gap")
    assert client.post(f"/api/link-prospects/{gap['id']}/status", headers=bl["h"], json={"status": "rejected", "note": "QA: not relevant"}).status_code == 200
    analyzer.clear_cache()
    assert _discover(client, bl)["status"] == "completed"
    after = client.get(f"/api/link-prospects/{gap['id']}", headers=bl["h"]).json()
    assert after["status"] == "rejected"
    assert [e["kind"] for e in after["history"]] == ["discovered", "status", "rediscovered"]
    assert after["history"][1]["note"] == "QA: not relevant"


def test_build_queries_uses_only_project_data_and_says_what_is_missing(bl):
    q, notes = link_discovery.build_queries(inputs(bl, services=[], categories=[], competitor_domains=set(), places=[]))
    assert all(x["category"] == "unlinked_mentions" for x in q)
    assert any("Business Profile" in n for n in notes) and any("location" in n for n in notes) and any("competitors" in n for n in notes)
    q2, _ = link_discovery.build_queries(inputs(bl, places=["Springfield"]))
    assert any(x["category"] == "local_organizations" and "Springfield" in x["query"] for x in q2)


# ----------------------------------------------------------------------------- outreach
def _prospect(sid: int, **kw) -> int:
    with session_scope() as db:
        p = LinkProspect(site_id=sid, domain=kw.pop("domain", "blog.example"), source_url=kw.pop("source_url", "https://blog.example/post"),
                         title="Web design blog", category=kw.pop("category", "relevant_blogs"),
                         evidence=[{"kind": "search_result", "source": "SearXNG discovered", "text": "A blog about web design", "query": "web design blog",
                                    "url": "https://blog.example/post"}], priority_score=kw.pop("score", 55), priority="medium", **kw)
        db.add(p)
        db.flush()
        return p.id


def test_outreach_needs_human_approval_and_records_the_acquired_link(client, bl):
    pid = _prospect(bl["sid"])
    url = f"/api/link-prospects/{pid}"
    r = client.post(url + "/status", headers=bl["h"], json={"status": "contacted"})
    assert r.status_code == 400 and "approved by a person" in r.json()["detail"]
    assert client.post(url + "/status", headers=bl["h"], json={"status": "rejected"}).status_code == 400  # a reason is required
    for st in ("qualified", "approved"):
        assert client.post(url + "/status", headers=bl["h"], json={"status": st}).status_code == 200
    assert client.patch(url, headers=bl["h"], json={"contact_email": "not-an-email"}).status_code == 400
    assert client.patch(url, headers=bl["h"], json={"target_url": "https://elsewhere.example/x"}).status_code == 400
    assert client.patch(url, headers=bl["h"], json={"priority": "high"}).status_code == 400  # needs a reason
    p = client.patch(url, headers=bl["h"], json={"contact_name": "Editor", "contact_email": "editor@blog.example", "target_url": "/services/web-design/",
                                                  "priority": "high", "reason": "Editor replied before"}).json()
    assert p["target_url"] == bl["service"] and p["priority"] == "high" and p["priority_detail"]["override"]["reason"] == "Editor replied before"
    assert client.post(url + "/status", headers=bl["h"], json={"status": "contacted", "contacted_at": "2026-12-01"}).json()["contacted_at"] == "2026-12-01"
    assert client.post(url + "/status", headers=bl["h"], json={"status": "follow_up"}).status_code == 400  # needs the date
    assert client.post(url + "/status", headers=bl["h"], json={"status": "follow_up", "follow_up_at": "2026-12-08"}).json()["follow_up_due"] is True
    assert client.post(url + "/status", headers=bl["h"], json={"status": "responded", "response_summary": "Happy to add it"}).status_code == 200
    assert client.post(url + "/acquired", headers=bl["h"], json={"source_url": bl["base"] + "/x"}).status_code == 400  # internal
    a = client.post(url + "/acquired", headers=bl["h"], json={"source_url": "https://blog.example/post", "anchor": "Acme Web Studio"}).json()
    assert a["prospect"]["status"] == "acquired" and "Verify links" in a["note"]
    b = client.get(f"/api/sites/{bl['sid']}/backlinks", headers=bl["h"]).json()["items"][0]
    assert (b["source"], b["category"], b["target_url"]) == ("Recorded from outreach", "imported_unverified", bl["service"])
    kinds = [e["kind"] for e in a["prospect"]["history"]]
    assert kinds == ["status", "status", "edit", "status", "status", "status", "acquired"]


# ----------------------------------------------------------------------------- AI strategies
def _ai_site(client, bl, monkeypatch):
    assert client.put("/api/ai/providers/groq", headers=bl["h"], json={"api_key": "gsk_test0123456789abcdefghij"}).status_code == 200
    client.put("/api/ai/routes", headers=bl["h"], json={"default": {"provider": "groq"}})
    monkeypatch.setattr(discovery, "load_inputs", lambda db, site, c, lang: inputs(bl))


def _fake_ai(monkeypatch, answers, calls):
    async def complete(cfg, prompt, system=None, max_tokens=None, **_k):
        calls.append({"prompt": prompt, "provider": cfg.get("provider")})
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return json.dumps(a(json.JSONDecoder().raw_decode(prompt.split("DATA:\n", 1)[1])[0])) if callable(a) else a
    monkeypatch.setattr(ai, "complete", complete)


def _strategy(d, **over):
    p = d["prospects"][0]
    s = {"title": "Ask the web design blog to reference the service page", "objective": "Earn a relevant editorial link.",
         "opportunity": "A blog that writes about web design and fits the service.", "evidence_refs": [p["evidence"][0]["ref"]], "prospect_refs": [p["ref"]],
         "source_domains": [p["domain"], "evil.example"], "target_page": d["site_pages"][1],
         "approach": ["Read recent posts", "Send a personal note offering the page"], "anchor_text": "Acme Web Studio",
         "business_relevance": "The blog's readers look for web design help.", "priority": "medium", "priority_reason": "Relevant audience.",
         "confidence": "medium", "effort": "medium", "impact_direction": "Should bring relevant referral visits.", "dependencies": [],
         "success_criteria": ["QRM verification finds the link on the page."]}
    s.update(over)
    return s


def test_ai_strategies_are_checked_against_the_evidence_and_join_the_strategy_workflow(client, bl, monkeypatch):
    _ai_site(client, bl, monkeypatch)
    _prospect(bl["sid"])
    calls: list = []
    _fake_ai(monkeypatch, [lambda d: {"strategies": [
        _strategy(d),
        _strategy(d, title="Use domain authority", opportunity="The blog has a domain authority of 50."),
        _strategy(d, title="Email them", approach=["Write to editor@blog.example"]),
        _strategy(d, title="Unknown refs", evidence_refs=["P9.E1"]),
    ]}], calls)
    r = client.post(f"/api/sites/{bl['sid']}/backlink-intel/strategies/generate", headers=bl["h"], json={})
    assert r.status_code == 202, r.text
    job = wait_for_job(client, bl["h"], r.json()["job_id"])
    assert job["status"] == "completed", job.get("error")
    res = job["result"]
    assert res["generated"] == 1 and res["provider"] == "groq" and len(res["rejected"]) == 3
    reasons = " ".join(" ".join(x["reasons"]) for x in res["rejected"])
    assert "invented metric" in reasons and "email address" in reasons and "prospect evidence" in reasons
    assert '"backlink_facts"' in calls[0]["prompt"] and "blog.example" in calls[0]["prompt"]
    lst = client.get(f"/api/sites/{bl['sid']}/backlink-intel/strategies", headers=bl["h"]).json()
    s = lst["items"][0]
    assert s["category"] == "link_building" and s["category_label"] == "Link building" and s["origin"] == "AI-generated"
    assert s["details"]["source_domains"] == ["blog.example"] and s["details"]["target_page"] == bl["service"] and s["urls"] == [bl["service"]]
    assert s["details"]["assessment"] == "AI assessed" and s["ai_priority"] == "medium" and s["priority"] == "medium"
    # the same workflow as every AI strategy: approve, history
    assert client.post(f"/api/strategies/{s['id']}/status", headers=bl["h"], json={"to": "approved"}).status_code == 200
    assert client.get(f"/api/sites/{bl['sid']}/strategies", headers=bl["h"], params={"category": "link_building"}).json()["total"] == 1


def test_ai_provider_failure_is_reported_and_nothing_is_saved(client, bl, monkeypatch):
    _ai_site(client, bl, monkeypatch)
    _prospect(bl["sid"])
    _fake_ai(monkeypatch, [AIUnavailableError("Groq is unavailable (HTTP 503)")], [])
    r = client.post(f"/api/sites/{bl['sid']}/backlink-intel/strategies/generate", headers=bl["h"], json={})
    job = wait_for_job(client, bl["h"], r.json()["job_id"])
    assert job["status"] == "failed" and "groq failed" in job["error"] and "No strategies were saved" in job["error"]
    with session_scope() as db:
        assert db.query(SeoStrategy).filter(SeoStrategy.site_id == bl["sid"]).count() == 0
    other = new_user(client, f"noai-{uuid.uuid4().hex[:8]}@example.com")
    sid2 = client.post("/api/sites", headers=other, json={"name": "No AI", "url": bl["base"] + "/"}).json()["id"]
    if not client.get(f"/api/sites/{sid2}/backlink-intel/overview", headers=other).json()["ai"]["enabled"]:
        assert client.post(f"/api/sites/{sid2}/backlink-intel/strategies/generate", headers=other, json={}).status_code == 409


# ----------------------------------------------------------------------------- quality signals
def test_risk_signals_need_two_independent_signals_and_never_call_links_toxic(client, bl, monkeypatch):
    monkeypatch.setattr(backlink_profile, "business_terms",
                        lambda db, site: {"services": ["web design"], "brand": "acme", "name": "Acme Web Studio", "business_type": None})
    anchors = ["web design"] * 6 + ["Acme"] * 2 + ["click here"] * 2 + ["best casino bonus"]
    with session_scope() as db:
        for i, a in enumerate(anchors):
            d = "spam.example" if a == "best casino bonus" else f"site{i}.example"
            db.add(Backlink(site_id=bl["sid"], source_url=f"https://{d}/{i}", source_domain=d, anchor=a, origin="csv"))
        db.add(Backlink(site_id=bl["sid"], source_url="https://spam.example/x", source_domain="spam.example", anchor="web design", origin="csv"))
    r = client.get(f"/api/sites/{bl['sid']}/backlink-intel/risk", headers=bl["h"]).json()
    ids = {s["id"] for s in r["signals"]}
    assert {"exact_match_anchors", "spam_anchor_terms"} <= ids
    assert [d["domain"] for d in r["domains_to_review"]] == ["spam.example"] and all(len(d["signals"]) >= 2 for d in r["domains_to_review"])
    assert all(s["severity"] in ("review", "info", "not_checked") for s in r["signals"]) and "disavow" in r["note"]


# ----------------------------------------------------------------------------- report, sources, isolation
def test_report_sources_and_project_isolation(client, bl):
    pid = _prospect(bl["sid"])
    data = b"Linking page,Last crawled\nhttps://news.example.org/story,2026-11-30\n"
    imp = upload(client, bl, "/backlink-intel/imports", "Latest links.csv", data).json()["imports"][0]["id"]
    x = client.get(f"/api/sites/{bl['sid']}/backlink-intel/report", headers=bl["h"], params={"format": "xlsx"})
    assert x.status_code == 200 and x.content[:2] == b"PK"
    csv_text = client.get(f"/api/sites/{bl['sid']}/backlink-intel/report", headers=bl["h"], params={"format": "csv"}).text
    assert "Confirmed backlink" in csv_text and "Imported (not verified)" in csv_text
    src = {s["id"]: s for s in client.get(f"/api/sites/{bl['sid']}/backlink-intel/sources", headers=bl["h"]).json()["sources"]}
    assert set(src) == {"gsc", "searxng", "crawler", "csv", "ai"} and src["gsc"]["records"] == 1
    assert "no Links report endpoint" in src["gsc"]["limitations"]
    assert src["searxng"]["record_label"] == "SearXNG discovered" and src["ai"]["record_label"] == "AI assessed"
    other = new_user(client, f"other-{uuid.uuid4().hex[:8]}@example.com")
    assert client.get(f"/api/link-prospects/{pid}", headers=other).status_code == 404
    assert client.post(f"/api/link-prospects/{pid}/status", headers=other, json={"status": "qualified"}).status_code == 404
    assert client.get(f"/api/backlink-imports/{imp}", headers=other).status_code == 404
    for path in ("overview", "profile", "risk", "internal", "sources", "gaps", "imports", "strategies"):
        assert client.get(f"/api/sites/{bl['sid']}/backlink-intel/{path}", headers=other).status_code == 404, path
    assert client.get(f"/api/sites/{bl['sid']}/link-prospects", headers=other).status_code == 404


def test_internal_links_come_from_the_crawler_only(client, bl):
    r = client.get(f"/api/sites/{bl['sid']}/backlink-intel/internal", headers=bl["h"]).json()
    assert r["available"] and "never counted as backlinks" in r["note"] and r["html_pages"] >= 1


# ----------------------------------------------------------------------------- migration
def test_migration_0014_is_additive_and_reversible():
    backend = Path(__file__).resolve().parents[1]
    tmp = tempfile.mkdtemp(prefix="seotk-mig14-")
    db_path = Path(tmp) / "m.db"
    env = {**os.environ, "SEO_DATA_DIR": tmp, "SEO_DATABASE_URL": f"sqlite:///{db_path.as_posix()}"}

    def alembic(cmd: str, rev: str) -> None:
        code = ("from alembic.config import Config\nfrom alembic import command\n"
                f"c = Config('alembic.ini'); c.set_main_option('script_location', 'alembic'); command.{cmd}(c, '{rev}')")
        subprocess.run([sys.executable, "-c", code], cwd=backend, env=env, check=True, capture_output=True)

    def tables(con) -> set[str]:
        return {r[0] for r in con.execute("select name from sqlite_master where type='table'")}

    alembic("upgrade", "0013")
    con = sqlite3.connect(db_path)
    con.execute("insert into users (id, email, password_hash, is_admin, is_active, created_at) values (1, 'a@b.c', 'x', 1, 1, '2026-01-01')")
    con.execute("insert into sites (id, owner_id, name, url, domain, crawl_config, created_at) values (1, 1, 'S', 'https://s.test/', 's.test', '{}', '2026-01-01')")
    con.execute("insert into backlinks (id, site_id, source_url, source_domain, target_url, anchor, nofollow, origin, status, first_seen)"
                " values (5, 1, 'https://x.test/a', 'x.test', 'https://s.test/', 'S', 0, 'import', 'live', '2026-01-01')")
    con.commit()
    before = con.execute("select * from backlinks").fetchall()
    old = tables(con)
    con.close()
    alembic("upgrade", "0014")
    con = sqlite3.connect(db_path)
    assert con.execute("select version_num from alembic_version").fetchone() == ("0014",)
    assert tables(con) - old == {"backlink_imports", "link_prospects", "link_prospect_events"}
    assert con.execute("select * from backlinks").fetchall() == [before[0] + (None,) * 9]  # old values untouched, new columns empty
    con.close()
    alembic("downgrade", "0013")
    con = sqlite3.connect(db_path)
    assert tables(con) == old and con.execute("select * from backlinks").fetchall() == before
    con.close()
