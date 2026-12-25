"""Stage 5, component 8: JavaScript/rendering evidence and the PageSpeed join (no browser, no API calls)."""
from __future__ import annotations

from datetime import timedelta

from app.audit import performance
from app.audit import rendering as rnd
from app.crawler.parser import parse_html
from app.db import session_scope
from app.models import PageSpeedResult, User, utcnow

from .conftest import wait_for_job
from .technical_helpers import crawl, issues, page, site, urls_with, user

B = "https://shop.test"


# ----------------------------------------------------------------------------- source-HTML signals
def test_parser_flags_only_empty_app_containers():
    empty = parse_html(b'<html><body><div id="root"></div><script src="/a.js"></script></body></html>', "https://x.test/")
    ssr = parse_html(b'<html><body><div id="__next"><h1>Hello</h1><p>Server rendered text</p></div></body></html>', "https://x.test/")
    media = parse_html(b'<html><body><div id="app"><img src="/hero.jpg"></div></body></html>', "https://x.test/")
    plain = parse_html(b"<html><body><p>No framework here</p></body></html>", "https://x.test/")
    assert empty.app_root_empty == "#root"
    assert ssr.app_root_empty is None and media.app_root_empty is None and plain.app_root_empty is None


def test_js_dependence_needs_strong_evidence():
    assert rnd.js_dependent(12, {"app_root_empty": "#app", "scripts": 1})["app_root_empty"] == "#app"
    assert rnd.js_dependent(400, {"app_root_empty": "#app", "scripts": 1}) is None          # content is in the HTML anyway
    assert rnd.js_dependent(10, {"scripts": 12, "headings": False})["scripts"] == 12        # shell without a named root
    assert rnd.js_dependent(10, {"scripts": 3, "headings": False}) is None                  # short page, few scripts: not a shell
    assert rnd.js_dependent(10, {"scripts": 12, "headings": True}) is None
    assert rnd.js_dependent(None, None) is None


def test_analysis_reports_js_shells_and_says_rendering_was_not_checked(client, auth, fixture_site):
    from app.models import Crawl
    sid = site(client, auth, fixture_site, "Tech G1")
    pages = [page(f"{B}/"), page(f"{B}/app/", word_count=8, data={"app_root_empty": "#root", "scripts": 2}),
             page(f"{B}/short/", word_count=30, data={"scripts": 2, "headings": [{"level": 1, "text": "Short"}]})]
    cid = crawl(sid, pages, [(f"{B}/", f"{B}/app/"), (f"{B}/", f"{B}/short/")])
    found = issues(cid, "js_dependent_content")
    assert [i["url"] for i in found] == [f"{B}/app/"] and "#root" in found[0]["details"]["reason"]
    with session_scope() as db:
        r = db.get(Crawl, cid).stats["technical"]["rendering"]
    assert r["rendered"] is False and "was not enabled" in r["note"]


# ----------------------------------------------------------------------------- raw versus rendered
RAW = b'<html><head><title>Shop</title><link rel="canonical" href="https://x.test/a"></head><body><div id="app"></div></body></html>'
REN = (b'<html><head><title>Shop - Shoes</title><link rel="canonical" href="https://x.test/b"><meta name="description" content="D">'
       b'</head><body><div id="app"><h1>Shoes</h1><p>' + b"word " * 300 + b"</p>"
       + b"".join(f'<a href="/p{i}">p{i}</a>'.encode() for i in range(6)) + b"</div></body></html>")


def test_render_diff_separates_added_content_from_changed_signals():
    d = rnd.render_diff(parse_html(RAW, "https://x.test/a"), parse_html(REN, "https://x.test/a"))
    assert d["words_raw"] < 5 and d["words_rendered"] >= 300 and d["links_only_rendered"] == 6
    assert {x["field"] for x in d["only_after_render"]} == {"meta_description", "h1"}
    assert {c["field"]: (c["raw"], c["rendered"]) for c in d["changed"]} == {
        "title": ("Shop", "Shop - Shoes"), "canonical": ("https://x.test/a", "https://x.test/b")}
    reasons = rnd.significant(d)
    assert any("words after rendering" in r for r in reasons) and any("6 links" in r for r in reasons)
    assert rnd.significant(rnd.render_diff(parse_html(RAW, "https://x.test/a"), parse_html(RAW, "https://x.test/a"))) == []


def test_analysis_uses_stored_render_comparisons(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech G2")
    diff = rnd.render_diff(parse_html(RAW, f"{B}/r/"), parse_html(REN, f"{B}/r/"))
    pages = [page(f"{B}/"), page(f"{B}/r/", word_count=300, data={"rendered": True, "render_diff": diff, "app_root_empty": "#app"})]
    cid = crawl(sid, pages, [(f"{B}/", f"{B}/r/")], config={"render_js": True})
    assert urls_with(cid, "render_only_content") == {f"{B}/r/"} and urls_with(cid, "render_changes_signals") == {f"{B}/r/"}
    assert urls_with(cid, "js_dependent_content") == set()  # rendered pages are judged on the comparison, not on guesses


class FakeRenderer:
    """Stands in for Playwright: returns a 'rendered' DOM for the JavaScript fixture page only."""

    def __init__(self, *a, **kw):
        pass

    async def start(self):
        return None

    async def render(self, url):
        if url.endswith("/js-page"):
            return ('<html><head><title>JavaScript rendered page for the crawler</title></head><body><div id="app">'
                    "<h1>Rendered heading</h1><p>" + "rendered text " * 200 + '</p><a href="/js-only-link">x</a></div></body></html>')
        return None

    async def close(self):
        return None


def test_crawler_keeps_the_served_html_for_comparison_when_rendering(client, auth, fixture_site, monkeypatch):
    import app.crawler.render as render_mod
    monkeypatch.setattr(render_mod, "playwright_available", lambda: True)
    monkeypatch.setattr(render_mod, "Renderer", FakeRenderer)
    s = client.post("/api/sites", headers=auth, json={"name": "Tech G3", "url": fixture_site.url + "/js-page"}).json()
    try:
        r = client.post(f"/api/sites/{s['id']}/crawls", headers=auth,
                        json={"max_urls": 3, "max_depth": 1, "delay_ms": 0, "use_sitemaps": False, "check_external_links": False,
                              "render_js": True})
        assert r.status_code == 202, r.text
        assert wait_for_job(client, auth, r.json()["job_id"])["status"] == "completed"
        cid = r.json()["id"]
        js = next(p for p in client.get(f"/api/crawls/{cid}/pages", headers=auth, params={"per_page": 50}).json()["items"]
                  if p["url"].endswith("/js-page"))
        detail = client.get(f"/api/crawls/{cid}/pages/{js['id']}", headers=auth).json()
        d = detail["data"]["render_diff"]
        assert detail["data"]["rendered"] is True and detail["data"]["app_root_empty"] == "#app"
        assert d["words_raw"] < 20 and d["words_rendered"] > 300 and {x["field"] for x in d["only_after_render"]} == {"h1"}
        assert urls_with(cid, "render_only_content") and not urls_with(cid, "js_dependent_content")
    finally:
        client.delete(f"/api/sites/{s['id']}", headers=auth)


# ----------------------------------------------------------------------------- PageSpeed join
def _psi(site_id, owner_id, url, strategy="mobile", field=None, lab=None, minutes_ago=0):
    with session_scope() as db:
        db.add(PageSpeedResult(site_id=site_id, owner_id=owner_id, url=url, strategy=strategy, source="psi_api",
                               created_at=utcnow() - timedelta(minutes=minutes_ago),
                               data={"field": field or {}, "lab": lab or {}, "scores": {"performance": 71}}))


def _uid(email):
    with session_scope() as db:
        return db.query(User).filter(User.email == email).one().id


def test_pagespeed_join_keeps_field_and_lab_apart_and_never_invents_metrics(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech H1")
    uid = _uid("owner@example.com")
    _psi(sid, uid, f"{B}/", lab={"LCP": {"value": 9000, "unit": "ms"}}, minutes_ago=30)                      # older: replaced
    _psi(sid, uid, f"{B}/", lab={"LCP": {"value": 2100, "unit": "ms", "rating": "good"}, "CLS": {"value": 0.02, "unit": ""}})
    _psi(sid, uid, f"{B}/a/", field={"LCP": {"p75": 2600, "unit": "ms", "category": "average"},
                                     "INP": {"p75": 180, "unit": "ms", "category": "fast"}})
    with session_scope() as db:
        out = performance.for_site(db, sid, uid, urls=[f"{B}/", f"{B}/a/"])
    assert out["available"] and out["tested_urls"] == 2
    home = next(r for r in out["results"] if r["url"] == f"{B}/")
    lab = {m["metric"]: m["value"] for m in home["lab"]["metrics"]}
    assert lab["LCP"] == 2100 and lab["CLS"] == 0.02 and lab["TBT"] is None  # not reported -> None, never 0
    assert home["field"]["available"] is False and home["field"]["message"] and home["crawled"] is True
    assert all(m["value"] is None for m in home["field"]["metrics"])
    a = next(r for r in out["results"] if r["url"] == f"{B}/a/")
    assert {m["metric"]: m["value"] for m in a["field"]["metrics"]}["INP"] == 180 and a["lab"]["available"] is False
    assert "Field data" in out["field_label"] and "Lab data" in out["lab_label"]


def test_pagespeed_join_is_isolated_and_honest_when_empty(client, auth, fixture_site):
    other = user(client, "tech-h-other@example.com")
    mine = site(client, auth, fixture_site, "Tech H2")
    theirs = site(client, other, fixture_site, "Tech H2 other")
    _psi(theirs, _uid("tech-h-other@example.com"), f"{B}/", lab={"LCP": {"value": 1000}})
    with session_scope() as db:
        out = performance.for_site(db, mine, _uid("owner@example.com"))
        cross = performance.for_site(db, theirs, _uid("owner@example.com"))
    assert out == {**out, "available": False, "results": [], "tested_urls": 0} and "nothing is estimated" in out["message"]
    assert cross["results"] == []  # another user's results are never returned, even for the right site id
