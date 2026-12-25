"""Backlink analysis from data the user legitimately has: Search Console link exports, exports from other
tools, or any CSV. The toolkit does not own a web-scale link index (see KNOWN_LIMITATIONS.md); what it
adds is verification (is the link still live, anchor, rel) and analysis on top of imported data.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..crawler.fetcher import Fetcher
from ..crawler.parser import parse_html
from ..crawler.urls import strip_www
from ..db import session_scope
from ..jobs import JobContext
from ..models import Backlink, Crawl, Page, Site, utcnow


def import_csv(db: Session, site: Site, raw: bytes, origin: str = "import") -> dict:
    """The original import endpoint, kept compatible: it now runs the same importer as Backlink Intelligence (and records an import),
    without the stricter internal-link refusal the previewed import applies."""
    from . import backlink_import

    try:
        res = backlink_import.commit(db, site, raw, "upload.csv", None, reject_internal=False, origin=None if origin == "import" else origin)
    except backlink_import.ImportError_ as exc:
        raise ValueError(str(exc)) from exc
    return {"added": res["added"], "skipped": res["duplicates"] + res["invalid"], "columns_detected": res["columns_detected"],
            "import_ids": [i["id"] for i in res["imports"]]}


def summary(db: Session, site: Site) -> dict:
    total = db.scalar(select(func.count()).select_from(Backlink).where(Backlink.site_id == site.id)) or 0
    if not total:
        return {"total": 0}
    domains = db.execute(select(Backlink.source_domain, func.count(), func.min(Backlink.first_seen))
                         .where(Backlink.site_id == site.id).group_by(Backlink.source_domain).order_by(func.count().desc()).limit(500)).all()
    n_domains = db.scalar(select(func.count(func.distinct(Backlink.source_domain))).where(Backlink.site_id == site.id))
    anchors = db.execute(select(Backlink.anchor, func.count()).where(Backlink.site_id == site.id, Backlink.anchor.isnot(None))
                         .group_by(Backlink.anchor).order_by(func.count().desc()).limit(100)).all()
    rel = dict(db.execute(select(Backlink.nofollow, func.count()).where(Backlink.site_id == site.id).group_by(Backlink.nofollow)).all())
    statuses = dict(db.execute(select(Backlink.status, func.count()).where(Backlink.site_id == site.id).group_by(Backlink.status)).all())
    targets = db.execute(select(Backlink.target_url, func.count()).where(Backlink.site_id == site.id, Backlink.target_url.isnot(None))
                         .group_by(Backlink.target_url).order_by(func.count().desc()).limit(200)).all()
    origins = dict(db.execute(select(Backlink.origin, func.count()).where(Backlink.site_id == site.id).group_by(Backlink.origin)).all())
    recent = db.scalar(select(func.count()).select_from(Backlink).where(Backlink.site_id == site.id, Backlink.first_seen >= utcnow() - timedelta(days=30)))
    # status of link destinations according to the latest crawl of the site
    crawl = db.scalar(select(Crawl).where(Crawl.site_id == site.id, Crawl.competitor_id.is_(None), Crawl.status == "completed").order_by(Crawl.id.desc()))
    status_of: dict[str, int | None] = {}
    if crawl and targets:
        urls = [t for t, _ in targets]
        status_of = dict(db.execute(select(Page.url, Page.status_code).where(Page.crawl_id == crawl.id, Page.url.in_(urls))).all())
    target_rows = [{"url": t, "backlinks": c, "status": status_of.get(t), "in_crawl": t in status_of} for t, c in targets]
    broken = [t for t in target_rows if t["in_crawl"] and (t["status"] is None or t["status"] >= 400)]
    host = strip_www(urlsplit(site.url).hostname or "")
    brand = host.split(".")[0]
    anchor_types = Counter()
    for a, c in anchors:
        al = (a or "").lower()
        kind = ("url" if al.startswith(("http", "www.")) or host in al else "brand" if brand and brand in al
                else "generic" if al in ("click here", "here", "website", "link", "read more", "this", "visit", "source", "learn more") else "keyword/other")
        anchor_types[kind] += c
    return {
        "total": total, "referring_domains": n_domains, "new_last_30_days": recent,
        "follow": rel.get(False, 0), "nofollow": rel.get(True, 0), "rel_unknown": rel.get(None, 0),
        "statuses": statuses, "origins": origins,
        "top_domains": [{"domain": d, "backlinks": c, "first_seen": f.isoformat() if f else None} for d, c, f in domains[:100]],
        "top_anchors": [{"anchor": a, "count": c} for a, c in anchors],
        "anchor_types": dict(anchor_types),
        "top_targets": target_rows[:100],
        "broken_targets": broken,
        "opportunities": (
            [{"type": "reclaim", "url": b["url"], "backlinks": b["backlinks"],
              "action": "This linked page is broken in your latest crawl. 301-redirect it to a relevant live page to recover the links."} for b in broken[:50]]
        ),
        "coverage_note": "Only links present in imported datasets are shown. This is not a complete picture of the web's links to your site.",
        "crawl_used_for_targets": crawl.id if crawl else None,
    }


async def verify_backlinks(site_id: int, ctx: JobContext | None = None, limit: int = 500) -> dict:
    """Fetch each linking page and confirm the link to the site still exists; record anchor and rel."""
    with session_scope() as db:
        site = db.get(Site, site_id)
        host = strip_www(urlsplit(site.url).hostname or "")
        rows = db.execute(select(Backlink.id, Backlink.source_url, Backlink.target_url).where(Backlink.site_id == site_id, ~Backlink.origin.like("%domain-level"))
                          .order_by(Backlink.last_checked.is_(None).desc(), Backlink.last_checked).limit(limit)).all()
    results: dict[int, dict] = {}
    done = 0
    async with Fetcher(timeout_s=15, retries=1, delay_s=0.5, concurrency=6) as fetcher:
        sem = asyncio.Semaphore(6)

        async def one(bid: int, source: str, target: str | None) -> None:
            nonlocal done
            async with sem:
                res = await fetcher.fetch_following(source, max_body=3_000_000)
                out = {"http_status": res.status, "status": "source_error"}
                if res.status == 200 and res.is_html:
                    page = await asyncio.to_thread(parse_html, res.body, res.final_url or source, res.headers.get("content-type", ""))
                    links = [lk for lk in page.links if strip_www(urlsplit(lk["url"]).hostname or "") == host]
                    exact = [lk for lk in links if target and lk["url"] == target]
                    hit = (exact or links or [None])[0]
                    if hit:
                        rel = " ".join(t for t in ("nofollow", "sponsored", "ugc") if hit.get(t))
                        out.update(status="live", anchor=hit["anchor"] or None, nofollow=bool(rel), rel=rel, target_url=target or hit["url"],
                                   source_title=(page.title or "")[:500] or None, verified_live_at=utcnow())
                    else:
                        out["status"] = "lost"
                results[bid] = out
                done += 1
                if ctx:
                    ctx.update(done / max(len(rows), 1), f"Verified {done} of {len(rows)} linking pages")

        await asyncio.gather(*(one(*r) for r in rows))
    counts = Counter()
    with session_scope() as db:
        for bid, out in results.items():
            b = db.get(Backlink, bid)
            if b is None:
                continue
            for k, v in out.items():
                setattr(b, k, v)
            b.last_checked = utcnow()
            counts[out["status"]] += 1
    return {"checked": len(results), **counts}
