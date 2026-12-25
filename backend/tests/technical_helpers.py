"""Synthetic crawls for the Stage 5 technical SEO tests: pages and links written straight to the database, then the
real site-wide analysis (audit/analysis.py) runs on them. Nothing is fetched."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.audit.analysis import analyse_crawl
from app.crawler.sitemaps import SitemapFile, SitemapReport
from app.db import session_scope
from app.models import Crawl, Issue, Link, Page, utcnow


def user(client, email: str) -> dict:
    r = client.post("/api/auth/register", json={"email": email, "password": "correct horse battery"})
    if r.status_code != 201:
        r = client.post("/api/auth/login", json={"email": email, "password": "correct horse battery"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def site(client, headers, fixture_site, name: str) -> int:
    r = client.post("/api/sites", headers=headers, json={"name": name, "url": fixture_site.url + "/"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def page(url: str, **kw) -> dict:
    """A healthy indexable HTML page unless overridden."""
    base = {"url": url, "status_code": 200, "is_html": True, "indexable": True, "indexability_reason": None, "title": f"Title {url}",
            "meta_description": f"Description of {url} " * 3, "h1": f"H1 {url}", "canonical": url, "word_count": 400,
            "content_hash": f"hash-{url}", "found_via": "link", "in_sitemap": True, "data": {}, "content_type": "text/html"}
    base.update(kw)
    return base


def crawl(site_id: int, pages: list[dict], links: list[tuple], *, start_url: str | None = None, sitemap_urls: list[str] | None = None,
          limit_hit: bool = False, days_ago: float = 0, analyse: bool = True, config: dict | None = None) -> int:
    """links: (source_url, target_url) or (source_url, target_url, anchor). Returns the crawl id after analysis."""
    start_url = start_url or pages[0]["url"]
    with session_scope() as db:
        c = Crawl(site_id=site_id, status="completed", start_url=start_url, config=config or {}, stats={},
                  finished_at=utcnow() - timedelta(days=days_ago), created_at=utcnow() - timedelta(days=days_ago))
        db.add(c)
        db.flush()
        ids = {}
        for p in pages:
            row = Page(crawl_id=c.id, **p)
            db.add(row)
            db.flush()
            ids[p["url"]] = row.id
        for lk in links:
            src, tgt = lk[0], lk[1]
            db.add(Link(crawl_id=c.id, source_page_id=ids[src], source_url=src, target_url=tgt, anchor=lk[2] if len(lk) > 2 else "link",
                        kind="a", is_internal=True))
        cid = c.id
    if analyse:
        urls = sitemap_urls if sitemap_urls is not None else [p["url"] for p in pages if p.get("in_sitemap")]
        sm = SitemapReport(files=[SitemapFile(url=start_url.rstrip("/") + "/sitemap.xml", status=200, kind="urlset", url_count=len(urls))],
                           urls={u: {"sitemap": "sitemap.xml"} for u in urls})
        analyse_crawl(cid, sitemap=sm, site_checks={"robots": {"present": True, "status": 200, "sitemaps": ["sitemap.xml"]}},
                      limit_hit=limit_hit)
    return cid


def issues(cid: int, rule: str | None = None) -> list[dict]:
    with session_scope() as db:
        q = select(Issue).where(Issue.crawl_id == cid)
        if rule:
            q = q.where(Issue.rule_id == rule)
        return [{"rule": i.rule_id, "url": i.url, "details": i.details, "page_id": i.page_id} for i in db.scalars(q)]


def urls_with(cid: int, rule: str) -> set[str]:
    return {i["url"] for i in issues(cid, rule)}
