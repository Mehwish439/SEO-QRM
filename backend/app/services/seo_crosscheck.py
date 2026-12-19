"""Cross-check a single-URL PageSpeed (Lighthouse) result against the QRM crawler, and the website-wide SEO overview.

Lighthouse runs a small set of automated SEO checks on *one* URL, after rendering it in Chrome. The crawler reads the
HTML of every page it finds. Neither is proof for the other: a Lighthouse pass says nothing about other pages, and the
two can disagree on the same page (JavaScript-rendered content, a crawl that is older than the test). Every value here
comes from stored measurements; anything not measured is returned as ``None``, never as 0.
"""
from __future__ import annotations

from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..audit import site_health
from ..integrations import gsc
from ..models import Crawl, Issue, Page, PageSpeedResult, Recommendation, Site
from . import history

# key, label, Lighthouse audit id, what the Lighthouse audit actually checks, crawler rule ids for the site-wide count
CHECKS: tuple[tuple[str, str, str, str, tuple[str, ...]], ...] = (
    ("title", "Title tag", "document-title", "The page has a non-empty <title>.", ("title_missing",)),
    ("meta_description", "Meta description", "meta-description", "The page has a non-empty meta description.", ("description_missing",)),
    ("headings", "Headings (H1)", "heading-order", "Heading levels only increase one at a time (accessibility check). It does not check for an H1.",
     ("h1_missing",)),
    ("image_alt", "Image alt attributes", "image-alt", "Every <img> element on the rendered page has an alt attribute.", ("img_alt_missing",)),
    ("indexing", "Indexing", "is-crawlable", "The page is not blocked from indexing by a noindex directive or robots.txt.", ("noindex",)),
    ("canonical", "Canonical", "canonical", "If a rel=canonical is present, it is valid. A missing canonical passes.",
     ("canonical_missing", "canonical_invalid", "canonical_broken", "canonical_multiple")),
)
CONTENT_RULE_CATEGORY = "content"


def _host(url: str | None) -> str:
    h = (urlsplit(url or "").hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def _variants(*urls: str | None) -> list[str]:
    out: list[str] = []
    for u in urls:
        if not u:
            continue
        for v in (u, u.rstrip("/"), u.rstrip("/") + "/"):
            if v and v not in out:
                out.append(v)
    return out


def site_for_result(db: Session, owner_id: int, r: PageSpeedResult) -> Site | None:
    """The website a result belongs to: the one it was run for, else the user's site on the same host."""
    if r.site_id:
        return db.get(Site, r.site_id)
    host = _host(r.url)
    if not host:
        return None
    for s in db.scalars(select(Site).where(Site.owner_id == owner_id).order_by(Site.id)):
        if _host(s.url) == host:
            return s
    return None


def find_page(db: Session, crawl: Crawl, *urls: str | None) -> Page | None:
    cands = _variants(*urls)
    if not cands:
        return None
    pages = db.scalars(select(Page).where(Page.crawl_id == crawl.id, Page.url.in_(cands))).all()
    page = next((p for p in pages if p.is_html and p.status_code == 200), pages[0] if pages else None)
    if page is not None and page.redirect_to and not page.is_html:  # follow one redirect to the page that was rendered
        target = db.scalar(select(Page).where(Page.crawl_id == crawl.id, Page.url.in_(_variants(page.redirect_to))))
        page = target or page
    return page


def lighthouse_audit(data: dict, audit_id: str) -> dict:
    """Result of one Lighthouse audit in a stored PageSpeed result.

    Results stored before individual audits were recorded only kept failed checks, so a check that is not listed there
    is reported as unknown rather than assumed to pass."""
    for cat, rows in (data.get("category_audits") or {}).items():
        for a in rows or []:
            if a.get("id") == audit_id:
                return {"result": a.get("result"), "title": a.get("title"), "category": cat, "items": a.get("items") or []}
    if data.get("category_audits"):
        return {"result": "not_run", "title": None, "category": None, "items": []}
    for cat, rows in (data.get("category_issues") or {}).items():
        for a in rows or []:
            if a.get("id") == audit_id:
                return {"result": "failed", "title": a.get("title"), "category": cat, "items": []}
    return {"result": "unknown", "title": None, "category": None, "items": []}


def _crawler_check(key: str, page: Page) -> dict:
    data = page.data or {}
    if key == "title":
        t = (page.title or "").strip()
        return {"ok": bool(t), "value": t or None, "detail": None if t else "No <title> found in the crawled HTML."}
    if key == "meta_description":
        d = (page.meta_description or "").strip()
        return {"ok": bool(d), "value": d or None, "detail": None if d else "No meta description found in the crawled HTML."}
    if key == "headings":
        heads = [h for h in data.get("headings") or [] if isinstance(h, dict)]
        h1 = [str(h.get("text") or "").strip() for h in heads if h.get("level") == 1]
        detail = f"{len(h1)} H1, {len(heads)} headings in total." if heads else "No headings found in the crawled HTML."
        return {"ok": len(h1) >= 1, "value": (h1[0] or None) if h1 else None, "detail": detail}
    if key == "image_alt":
        imgs = [i for i in data.get("images") or [] if isinstance(i, dict)]
        missing = [str(i.get("src") or "") for i in imgs if i.get("alt") is None]
        return {"ok": not missing, "value": f"{len(imgs) - len(missing)} of {len(imgs)} images have an alt attribute" if imgs else "No images in the crawled HTML",
                "detail": None, "items": missing[:8]}
    if key == "indexing":
        reason = page.indexability_reason
        return {"ok": bool(page.indexable), "value": "Indexable" if page.indexable else f"Not indexable{f' ({reason})' if reason else ''}",
                "detail": f"meta robots: {page.meta_robots}" if page.meta_robots else None}
    if key == "canonical":
        c = page.canonical
        if not c:
            return {"ok": False, "value": None, "detail": "No rel=canonical in the crawled HTML."}
        same = c.rstrip("/") == page.url.rstrip("/")
        return {"ok": True, "value": c, "detail": "Self-referencing." if same else "Points to a different URL (page is canonicalised)."}
    raise ValueError(key)


def _agreement(key: str, lh: str, crawler_ok: bool | None) -> tuple[str, str | None]:
    if crawler_ok is None:
        return "not_compared", "This URL is not in the latest crawl."
    if lh not in ("passed", "failed"):
        return "not_compared", "Lighthouse has no pass/fail result for this check in this test."
    if key == "headings":
        return "different_checks", "Lighthouse checks heading order; the crawler checks for an H1. Both results are shown, not compared."
    if key == "canonical" and lh == "passed" and not crawler_ok:
        return "different_checks", "Lighthouse passes pages without a canonical; the crawler recommends adding one."
    if (lh == "passed") == crawler_ok:
        return "agree", None
    if key == "image_alt" and lh == "passed":
        return "differs", ("Lighthouse only checks images that are rendered and not marked decorative; images inside <noscript> "
                           "(such as tracking pixels), hidden images and aria-hidden images are skipped. The crawler checks every "
                           "<img> in the HTML. Review the images listed by the crawler.")
    return "differs", ("The two tools saw different HTML. Lighthouse renders the page with JavaScript at test time; the crawler reads "
                       "the HTML the server returns and may be from an older crawl. Check the live page.")


def _site_wide_counts(db: Session, crawl: Crawl) -> dict:
    stats = crawl.stats or {}
    html = stats.get("html_pages")
    out = {}
    for key, _label, _aid, _what, rules in CHECKS:
        n = db.scalar(select(func.count(func.distinct(Issue.url))).where(Issue.crawl_id == crawl.id, Issue.rule_id.in_(rules)))
        out[key] = {"pages_affected": int(n or 0), "pages_checked": html if isinstance(html, int) else None, "rules": list(rules)}
    if isinstance(stats.get("non_indexable_pages"), int):
        out["indexing"]["non_indexable_pages"] = stats["non_indexable_pages"]
    return out


def crosscheck(db: Session, owner_id: int, r: PageSpeedResult) -> dict:
    data = r.data or {}
    site = site_for_result(db, owner_id, r)
    base = {"result_id": r.id, "url": r.url, "strategy": r.strategy, "tested_at": data.get("fetch_time") or r.created_at.isoformat(),
            "site": {"id": site.id, "name": site.name} if site else None}
    if site is None:
        return {**base, "available": False, "reason": "no_site",
                "message": "This URL does not belong to any of your projects, so there is no crawl to compare it with."}
    crawl = db.scalar(select(Crawl).where(Crawl.site_id == site.id, Crawl.competitor_id.is_(None), Crawl.status == "completed").order_by(Crawl.id.desc()))
    if crawl is None:
        return {**base, "available": False, "reason": "no_crawl", "message": "Run a website crawl to compare this test with the crawler's findings."}
    page = find_page(db, crawl, r.url, data.get("final_url"), data.get("requested_url"))
    site_wide = _site_wide_counts(db, crawl)
    checks = []
    for key, label, aid, what, _rules in CHECKS:
        lh = lighthouse_audit(data, aid)
        cr = _crawler_check(key, page) if page is not None and page.is_html else None
        agreement, note = _agreement(key, lh["result"], cr["ok"] if cr else None)
        checks.append({"key": key, "label": label, "lighthouse": {**lh, "audit_id": aid, "checks": what}, "crawler": cr,
                       "agreement": agreement, "note": note, "site_wide": site_wide[key]})
    finished = crawl.finished_at.isoformat() if crawl.finished_at else None
    return {**base, "available": True,
            "crawl": {"id": crawl.id, "finished_at": finished, "pages_crawled": crawl.pages_crawled,
                      "older_than_test": bool(crawl.finished_at and crawl.finished_at < r.created_at)},
            "page": {"id": page.id, "url": page.url, "status_code": page.status_code, "is_html": page.is_html} if page else None,
            "page_message": None if page is not None and page.is_html else "This URL was not found as an HTML page in the latest crawl.",
            "checks": checks}


def _latest_psi(db: Session, owner_id: int, site: Site) -> list[dict]:
    rows = db.scalars(select(PageSpeedResult).where(PageSpeedResult.owner_id == owner_id, PageSpeedResult.site_id == site.id)
                      .order_by(PageSpeedResult.id.desc()).limit(300)).all()
    seen, out = set(), []
    for r in rows:
        k = (r.url, r.strategy)
        if k in seen:
            continue
        seen.add(k)
        d = r.data or {}
        out.append({"id": r.id, "url": r.url, "strategy": r.strategy, "source": r.source, "tested_at": d.get("fetch_time") or r.created_at.isoformat(),
                    "seo": (d.get("scores") or {}).get("seo"), "performance": (d.get("scores") or {}).get("performance")})
    return out


def seo_overview(db: Session, owner_id: int, site: Site) -> dict:
    """Website-wide SEO picture, kept separate from single-URL Lighthouse reports. Each score is labelled with its source."""
    crawls = history.completed(db, site.id)
    latest = crawls[-1] if crawls else None
    prev = crawls[-2] if len(crawls) >= 2 else None
    stats = (latest.stats or {}) if latest else {}
    change = site_health.score_change(latest, prev) if latest and prev else {"change": None, "formula_changed": False, "scope_changed": False, "note": None}
    technical = {"score": site_health.headline(latest), "health": site_health.summary(latest),
                 "previous": site_health.headline(prev) if prev and not change["formula_changed"] and not change["scope_changed"] else None,
                 "formula_changed": change["formula_changed"], "scope_changed": change["scope_changed"], "change_note": change["note"],
                 "crawl_id": latest.id if latest else None, "finished_at": latest.finished_at.isoformat() if latest and latest.finished_at else None,
                 "pages_crawled": latest.pages_crawled if latest else None, "html_pages": stats.get("html_pages"),
                 "issues_by_severity": stats.get("issues_by_severity") if latest else None}

    scores = []
    for s in db.scalars(select(Site).where(Site.owner_id == owner_id)):
        c = db.scalar(select(Crawl).where(Crawl.site_id == s.id, Crawl.competitor_id.is_(None), Crawl.status == "completed").order_by(Crawl.id.desc()))
        h = site_health.summary(c) if c else None
        if h and h["score"] is not None:
            scores.append((h["version"], h["score"]))
    # never average scores of different formulas: Site Health v2 only, legacy v1 only when no site has v2 yet
    ver = 2 if any(v == 2 for v, _ in scores) else 1 if scores else None
    pool = [sc for v, sc in scores if v == ver]
    overall = {"score": round(sum(pool) / len(pool), 1) if pool else None, "sites_scored": len(pool), "version": ver,
               "label": site_health.LABEL if ver == 2 else site_health.LEGACY_LABEL if ver == 1 else None,
               "mixed_versions": len({v for v, _ in scores}) > 1}

    pending = db.scalar(select(func.count()).select_from(Recommendation).where(
        Recommendation.site_id == site.id, Recommendation.category == CONTENT_RULE_CATEGORY, Recommendation.status.in_(("pending", "planned", "in_progress"))))
    content_issues = content_pages = None
    if latest:
        content_issues = db.scalar(select(func.count()).select_from(Issue).where(Issue.crawl_id == latest.id, Issue.category == CONTENT_RULE_CATEGORY))
        content_pages = db.scalar(select(func.count(func.distinct(Issue.url))).where(Issue.crawl_id == latest.id, Issue.category == CONTENT_RULE_CATEGORY))
    content = {"score": None, "pending_recommendations": int(pending or 0), "issues": content_issues, "pages_affected": content_pages}

    perf = gsc.performance(db, site.id)
    keywords = ({"has_data": True, "range": perf.get("range"), "totals": perf.get("totals"), "queries": len(perf.get("queries") or [])}
                if perf.get("has_data") else {"has_data": False})

    tests = _latest_psi(db, owner_id, site)
    return {"site": {"id": site.id, "name": site.name, "url": site.url}, "technical": technical, "overall_health": overall,
            "content": content, "keywords": keywords,
            "lighthouse": {"tests": tests[:20], "urls_tested": len({t["url"] for t in tests}), "html_pages": stats.get("html_pages")},
            "site_wide_checks": _site_wide_list(db, latest)}


def _site_wide_list(db: Session, crawl: Crawl | None) -> list[dict]:
    if crawl is None:
        return []
    counts = _site_wide_counts(db, crawl)
    return [{"key": k, "label": label, **counts[k]} for k, label, *_ in CHECKS]
