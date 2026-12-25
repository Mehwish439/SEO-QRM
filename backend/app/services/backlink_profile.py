"""Backlink profile, data categories, quality/risk signals, internal links and the data-source coverage panel.

Six data categories are kept apart and never added together:

- ``confirmed``             QRM fetched the linking page within the last RECENT_DAYS days and found the link on it;
- ``previously_confirmed``  QRM found the link once, but not on a check within RECENT_DAYS days (or the last check failed / missed it);
- ``imported_unverified``   in an imported dataset (GSC reported or CSV imported) and not yet found by QRM on the page;
- ``discovered_opportunity`` a website found by SearXNG discovery: evidence of a prospect, never a backlink;
- ``potential_competitor_link`` a website that appears to link to a verified competitor (search evidence, sometimes the fetched page);
- ``internal_link``         a link between two pages of this website, from the crawler.

Nothing here invents an authority score, traffic or a backlink count, and nothing claims the profile is complete.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import and_, case, func, not_, or_, select
from sqlalchemy.orm import Session

from ..crawler.urls import strip_www
from ..models import Backlink, BacklinkImport, Crawl, Job, Link, LinkProspect, Page, Site, User, utcnow

RECENT_DAYS = 90
CATEGORIES = {
    "confirmed": "Confirmed backlink",
    "previously_confirmed": "Previously confirmed, not recently verified",
    "imported_unverified": "Imported, unverified",
    "discovered_opportunity": "Discovered opportunity",
    "potential_competitor_link": "Potential competitor link",
    "internal_link": "Internal link",
}
CATEGORY_NOTES = {
    "confirmed": f"QRM fetched the linking page in the last {RECENT_DAYS} days and found the link on it.",
    "previously_confirmed": f"QRM found the link before, but has not confirmed it in the last {RECENT_DAYS} days or the last check did not find it.",
    "imported_unverified": "Listed in an imported dataset (GSC reported or CSV imported). QRM has not found the link on the page yet.",
    "discovered_opportunity": "Found by SearXNG search. A prospect for outreach, not a backlink.",
    "potential_competitor_link": "Appears to link to a verified competitor. Search evidence, not a confirmed link gap.",
    "internal_link": "A link between two pages of this website, found by the crawler. Not a backlink.",
}
SOURCE_LABELS = {"gsc_export": "GSC reported", "csv": "CSV imported", "import": "CSV imported", "outreach": "Recorded from outreach",
                 "searxng": "SearXNG discovered", "crawler": "Crawler detected", "ai": "AI assessed", "manual": "Added by a person"}
SPAM_ANCHOR = re.compile(r"\b(casino|poker|betting|slots?|viagra|cialis|porn|xxx|escort|payday|loans?\b.*\bfast|replica|essay writing|"
                         r"buy (?:cheap )?followers|crack(?:ed)? download|keygen)\b", re.I)
GENERIC_ANCHORS = {"click here", "here", "website", "link", "read more", "this", "visit", "source", "learn more", "more", "this site", "homepage"}


def source_label(origin: str | None) -> str:
    base = (origin or "").split(":")[0]
    return SOURCE_LABELS.get(base, f"Imported ({base})" if base else "Not recorded")


def _cutoff() -> datetime:
    return utcnow() - timedelta(days=RECENT_DAYS)


def category_conditions() -> dict:
    """SQL conditions for the three stored-backlink categories (mutually exclusive)."""
    cut = _cutoff()
    seen_live = or_(Backlink.verified_live_at.isnot(None), Backlink.status == "live")
    confirmed = and_(Backlink.status == "live", Backlink.last_checked.isnot(None), Backlink.last_checked >= cut)
    return {"confirmed": confirmed,
            "previously_confirmed": and_(seen_live, not_(confirmed)),
            "imported_unverified": not_(seen_live)}


def category_of(b: Backlink) -> str:
    seen_live = b.verified_live_at is not None or b.status == "live"
    if b.status == "live" and b.last_checked and b.last_checked >= _cutoff():
        return "confirmed"
    return "previously_confirmed" if seen_live else "imported_unverified"


def backlink_out(b: Backlink) -> dict:
    cat = category_of(b)
    return {"id": b.id, "source_url": b.source_url, "source_domain": b.source_domain, "target_url": b.target_url, "anchor": b.anchor,
            "nofollow": b.nofollow, "rel": b.rel, "link_type": b.link_type, "origin": b.origin, "source": source_label(b.origin),
            "domain_level": (b.origin or "").endswith("domain-level"), "status": b.status, "http_status": b.http_status,
            "category": cat, "category_label": CATEGORIES[cat], "confidence": b.confidence, "reported_status": b.reported_status,
            "reported_links": b.reported_links, "source_title": b.source_title, "import_id": b.import_id,
            "discovered_at": b.discovered_at.isoformat() if b.discovered_at else None,
            "first_seen": b.first_seen.isoformat() if b.first_seen else None,
            "last_checked": b.last_checked.isoformat() if b.last_checked else None,
            "verified_live_at": (b.verified_live_at or (b.last_checked if b.status == "live" else None)).isoformat()
            if (b.verified_live_at or (b.last_checked if b.status == "live" else None)) else None}


def latest_crawl(db: Session, site_id: int) -> Crawl | None:
    return db.scalar(select(Crawl).where(Crawl.site_id == site_id, Crawl.competitor_id.is_(None), Crawl.status == "completed").order_by(Crawl.id.desc()))


# ----------------------------------------------------------------------------- counts per category
def category_counts(db: Session, site: Site) -> dict:
    out: dict[str, dict] = {}
    for key, cond in category_conditions().items():
        base = select(func.count()).select_from(Backlink).where(Backlink.site_id == site.id, cond)
        out[key] = {"links": db.scalar(base) or 0,
                    "domains": db.scalar(select(func.count(func.distinct(Backlink.source_domain))).where(Backlink.site_id == site.id, cond)) or 0}
    # open prospects only: a prospect a person rejected is kept with its history but no longer counted as an opportunity
    out["discovered_opportunity"] = {"prospects": db.scalar(select(func.count()).select_from(LinkProspect).where(
        LinkProspect.site_id == site.id, LinkProspect.category != "competitor_gap", LinkProspect.status != "rejected")) or 0}
    out["potential_competitor_link"] = {"prospects": db.scalar(select(func.count()).select_from(LinkProspect).where(
        LinkProspect.site_id == site.id, LinkProspect.category == "competitor_gap", LinkProspect.status != "rejected")) or 0}
    crawl = latest_crawl(db, site.id)
    out["internal_link"] = {"links": db.scalar(select(func.count()).select_from(Link).where(Link.crawl_id == crawl.id, Link.is_internal.is_(True)))
                            if crawl else None, "crawl_id": crawl.id if crawl else None}
    return {k: {**v, "label": CATEGORIES[k], "note": CATEGORY_NOTES[k]} for k, v in out.items()}


# ----------------------------------------------------------------------------- profile
def profile(db: Session, site: Site) -> dict:
    sid = site.id
    total = db.scalar(select(func.count()).select_from(Backlink).where(Backlink.site_id == sid)) or 0
    conds = category_conditions()
    cats = category_counts(db, site)
    by_source = Counter()
    for origin, n in db.execute(select(Backlink.origin, func.count()).where(Backlink.site_id == sid).group_by(Backlink.origin)):
        by_source[source_label(origin)] += n
    domains = []
    for d, n, first, live in db.execute(
            select(Backlink.source_domain, func.count(), func.min(func.coalesce(Backlink.discovered_at, Backlink.first_seen)),
                   func.sum(case((conds["confirmed"], 1), else_=0)))
            .where(Backlink.site_id == sid).group_by(Backlink.source_domain).order_by(func.count().desc()).limit(200)):
        domains.append({"domain": d, "links": n, "confirmed_links": int(live or 0), "first_seen": first.isoformat() if first else None})
    anchors = [{"anchor": a, "count": n} for a, n in db.execute(
        select(Backlink.anchor, func.count()).where(Backlink.site_id == sid, Backlink.anchor.isnot(None), Backlink.anchor != "")
        .group_by(Backlink.anchor).order_by(func.count().desc()).limit(50))]
    anchored = db.scalar(select(func.count()).select_from(Backlink).where(Backlink.site_id == sid, Backlink.anchor.isnot(None), Backlink.anchor != "")) or 0
    rel = Counter()
    for r, nf, n in db.execute(select(Backlink.rel, Backlink.nofollow, func.count()).where(Backlink.site_id == sid).group_by(Backlink.rel, Backlink.nofollow)):
        if r:
            for t in r.split():
                rel[t] += n
        elif r == "" or nf is False:
            rel["follow"] += n
        elif nf is True:
            rel["nofollow"] += n
        else:
            rel["not_known"] += n
    targets = [{"url": t, "links": n} for t, n in db.execute(
        select(Backlink.target_url, func.count()).where(Backlink.site_id == sid, Backlink.target_url.isnot(None))
        .group_by(Backlink.target_url).order_by(func.count().desc()).limit(50))]
    gsc_imp = db.scalar(select(BacklinkImport).where(BacklinkImport.site_id == sid, BacklinkImport.file_format == "gsc_top_linked_pages")
                        .order_by(BacklinkImport.id.desc()))
    history = [{"id": i.id, "date": i.created_at.date().isoformat(), "source": source_label(i.provider), "added": i.added, "file": i.filename,
                "format": i.file_format} for i in db.scalars(select(BacklinkImport).where(BacklinkImport.site_id == sid).order_by(BacklinkImport.id.desc()).limit(30))]
    lost = db.scalar(select(func.count()).select_from(Backlink).where(Backlink.site_id == sid, Backlink.status == "lost")) or 0
    last_import = db.scalar(select(func.max(BacklinkImport.created_at)).where(BacklinkImport.site_id == sid))
    last_check = db.scalar(select(func.max(Backlink.last_checked)).where(Backlink.site_id == sid))
    return {
        "total_stored": total, "categories": cats,
        "referring_domains": {k: cats[k]["domains"] for k in ("confirmed", "previously_confirmed", "imported_unverified")},
        "by_source": dict(by_source), "top_domains": domains, "anchors": anchors, "anchored_links": anchored,
        "rel": dict(rel), "top_targets": targets,
        "gsc_top_linked_pages": {"import_id": gsc_imp.id, "imported_at": gsc_imp.created_at.isoformat(timespec="seconds"),
                                 "rows": (gsc_imp.aggregates or {}).get("top_linked_pages", [])[:50]} if gsc_imp else None,
        "history": history, "not_found_on_last_check": lost,
        "last_import_at": last_import.isoformat(timespec="seconds") if last_import else None,
        "last_verification_at": last_check.isoformat(timespec="seconds") if last_check else None,
        "coverage_note": ("Only links in your imported datasets and links QRM verified are shown. Search Console reports a sample of the links "
                          "Google knows; no free source gives a complete backlink index. No authority or strength score is calculated."),
    }


# ----------------------------------------------------------------------------- quality and risk
def business_terms(db: Session, site: Site) -> dict:
    from . import strategy_ai
    ctx = strategy_ai.business_context(db, site)
    services = [s["service"] for s in ctx.get("verified_services") or [] if s.get("service")]
    if not services:
        try:
            from . import service_review
            services = [s.get("name") for s in (service_review.effective(db, site).get("services") or []) if isinstance(s, dict) and s.get("name")]
        except Exception:  # noqa: BLE001 - services are optional context; without them the topical checks say so
            services = []
    host = strip_www(urlsplit(site.url).hostname or "")
    brand = host.split(".")[0] if host else ""
    return {"services": [s for s in services if s][:20], "brand": brand, "name": site.name, "business_type": ctx.get("business_type")}


def _norm(t: str | None) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", (t or "").lower()).split())


def risk(db: Session, site: Site) -> dict:
    """Signals for a person to review, each with its evidence. A domain is only marked 'review suggested' when two or more independent
    signals point at it; nothing is ever called toxic and no disavow file is made."""
    sid = site.id
    rows = list(db.scalars(select(Backlink).where(Backlink.site_id == sid).limit(50_000)))
    terms = business_terms(db, site)
    signals: list[dict] = []
    by_domain: dict[str, set[str]] = defaultdict(set)
    if not rows:
        return {"signals": [], "domains_to_review": [], "checked_links": 0, "terms": terms,
                "note": "No backlink data yet: import a Search Console links export or a CSV to analyse link quality."}
    anchored = [b for b in rows if (b.anchor or "").strip()]
    brand, name = _norm(terms["brand"]), _norm(terms["name"])
    services = [_norm(s) for s in terms["services"] if _norm(s)]
    exact = [b for b in anchored if (a := _norm(b.anchor)) and a not in GENERIC_ANCHORS and (not brand or brand not in a) and (not name or name not in a)
             and any(a == s or (len(s) > 4 and s in a and len(a) <= len(s) + 12) for s in services)]
    if len(anchored) >= 10 and services:
        share = len(exact) / len(anchored)
        if share >= 0.3:
            signals.append({"id": "exact_match_anchors", "severity": "review", "title": "Many exact-match service anchors",
                            "detail": f"{len(exact)} of {len(anchored)} links with anchor text use a service phrase as the whole anchor "
                                      f"({round(share * 100)}%). Natural profiles usually mix brand, URL and generic anchors.",
                            "evidence": [{"source_url": b.source_url, "anchor": b.anchor, "source": source_label(b.origin)} for b in exact[:10]]})
            for b in exact:
                by_domain[b.source_domain].add("exact_match_anchors")
    elif not services:
        signals.append({"id": "exact_match_anchors", "severity": "not_checked", "title": "Exact-match anchors not checked",
                        "detail": "No verified services in the Business Profile, so QRM cannot tell which anchors are exact-match.", "evidence": []})
    spam = [b for b in anchored if SPAM_ANCHOR.search(b.anchor or "")]
    if spam:
        signals.append({"id": "spam_anchor_terms", "severity": "review", "title": "Anchor text with spam-associated terms",
                        "detail": f"{len(spam)} link(s) use anchor text with words common in link spam. Check whether these pages relate to your business.",
                        "evidence": [{"source_url": b.source_url, "anchor": b.anchor, "source": source_label(b.origin)} for b in spam[:10]]})
        for b in spam:
            by_domain[b.source_domain].add("spam_anchor_terms")
    per_domain = Counter(b.source_domain for b in rows)
    if len(rows) >= 20:
        for d, n in per_domain.most_common(5):
            if n / len(rows) >= 0.5 and n >= 20:
                signals.append({"id": "domain_concentration", "severity": "info", "title": f"Most links come from one domain ({d})",
                                "detail": f"{n} of {len(rows)} stored links come from {d}. This is often a sitewide footer or sidebar link; "
                                          "it is not harmful on its own.", "evidence": [{"domain": d, "links": n}]})
                by_domain[d].add("domain_concentration")
    dated = sorted(b.discovered_at for b in rows if b.discovered_at)
    if len(dated) >= 50:
        best = (0, None)
        j = 0
        for i, t in enumerate(dated):
            while dated[j] < t - timedelta(days=7):
                j += 1
            if i - j + 1 > best[0]:
                best = (i - j + 1, t)
        if best[0] / len(dated) >= 0.6:
            signals.append({"id": "acquisition_burst", "severity": "review", "title": "Many links first seen within one week",
                            "detail": f"{best[0]} of {len(dated)} dated links were first seen in the 7 days up to {best[1].date().isoformat()}. "
                                      "A sudden burst can mean bought or automated links, or simply a popular mention.",
                            "evidence": [{"window_end": best[1].date().isoformat(), "links": best[0]}]})
    if services:
        words = {w for s in services for w in s.split() if len(w) > 3}
        if brand:
            words.add(brand)
        titled = [b for b in rows if b.source_title]
        off = [b for b in titled if not (set(_norm(b.source_title).split()) & words)]
        if len(titled) >= 5 and len(off) / len(titled) >= 0.5:
            signals.append({"id": "topical_alignment", "severity": "info", "title": "Linking pages often unrelated to your services",
                            "detail": f"{len(off)} of {len(titled)} verified linking pages share no words with your services or brand in their title. "
                                      "Titles are a weak signal; open the pages before judging them.",
                            "evidence": [{"source_url": b.source_url, "title": b.source_title} for b in off[:10]]})
            for b in off:
                by_domain[b.source_domain].add("topical_alignment")
    lost = [b for b in rows if b.status in ("lost", "source_error")]
    if lost:
        signals.append({"id": "lost_or_unreachable", "severity": "info", "title": "Links not found or pages unreachable on the last check",
                        "detail": f"{sum(1 for b in lost if b.status == 'lost')} linking page(s) no longer contain the link; "
                                  f"{sum(1 for b in lost if b.status == 'source_error')} could not be fetched.",
                        "evidence": [{"source_url": b.source_url, "status": b.status, "http_status": b.http_status} for b in lost[:10]]})
    crawl = latest_crawl(db, sid)
    if crawl:
        targets = {b.target_url for b in rows if b.target_url}
        bad = [{"url": u, "status": s, "redirect_to": r} for u, s, r in db.execute(
            select(Page.url, Page.status_code, Page.redirect_to).where(Page.crawl_id == crawl.id, Page.url.in_(list(targets)[:5000])))
            if s is None or s >= 300]
        if bad:
            signals.append({"id": "broken_or_redirected_targets", "severity": "review", "title": "Links point to broken or redirected pages",
                            "detail": f"{len(bad)} linked page(s) on your website redirect or fail in crawl #{crawl.id}. Fix or 301-redirect broken ones "
                                      "to a relevant live page so the links keep pointing somewhere useful.", "evidence": bad[:20]})
    review = [{"domain": d, "signals": sorted(s), "links": per_domain.get(d, 0)} for d, s in by_domain.items() if len(s) >= 2]
    return {"signals": signals, "domains_to_review": sorted(review, key=lambda r: -r["links"])[:50], "checked_links": len(rows), "terms": terms,
            "note": "Signals are prompts for a person to look, not verdicts. QRM never labels a link toxic from one heuristic and never creates or submits a disavow file."}


# ----------------------------------------------------------------------------- internal links (crawler)
def internal(db: Session, site: Site) -> dict:
    crawl = latest_crawl(db, site.id)
    if crawl is None:
        return {"available": False, "reason": "No completed crawl of this website yet. Run the Website Crawler to analyse internal links."}
    base = (Link.crawl_id == crawl.id, Link.is_internal.is_(True))
    n = db.scalar(select(func.count()).select_from(Link).where(*base)) or 0
    broken = [{"source_url": s, "target_url": t, "status": st, "anchor": a} for s, t, st, a in db.execute(
        select(Link.source_url, Link.target_url, Link.target_status, Link.anchor).where(*base, Link.target_status >= 400).limit(100))]
    broken_n = db.scalar(select(func.count()).select_from(Link).where(*base, Link.target_status >= 400)) or 0
    pages = db.execute(select(Page.url, Page.inlinks, Page.found_via, Page.title).where(
        Page.crawl_id == crawl.id, Page.is_html.is_(True), Page.status_code == 200)).all()
    orphans = [{"url": u, "title": t, "found_via": f} for u, i, f, t in pages if (i or 0) == 0 and f in ("sitemap",)]
    top = sorted(({"url": u, "inlinks": i or 0, "title": t} for u, i, f, t in pages), key=lambda p: -p["inlinks"])[:20]
    weak = sorted((p for p in ({"url": u, "inlinks": i or 0, "title": t} for u, i, f, t in pages) if 0 < p["inlinks"] <= 1), key=lambda p: p["url"])[:30]
    return {"available": True, "crawl_id": crawl.id, "crawled_at": (crawl.finished_at or crawl.created_at).isoformat(timespec="seconds"),
            "internal_links": n, "html_pages": len(pages), "broken_internal": broken_n, "broken_examples": broken,
            "orphan_pages": orphans[:100], "orphans_detectable": any(f == "sitemap" for _u, _i, f, _t in pages),
            "most_linked": top, "weakly_linked": weak,
            "note": "Crawler detected. Internal links connect pages of this website; they are never counted as backlinks."}


# ----------------------------------------------------------------------------- data-source coverage
def sources(db: Session, site: Site, user: User) -> list[dict]:
    from ..integrations import gsc
    from ..serp import analyzer
    from . import backlink_ai
    from .settings_store import get_setting

    sid = site.id
    gsc_conn = gsc.connection(db, user.id)
    gsc_imp = db.scalar(select(BacklinkImport).where(BacklinkImport.site_id == sid, BacklinkImport.provider == "gsc_export").order_by(BacklinkImport.id.desc()))
    gsc_links = db.scalar(select(func.count()).select_from(Backlink).where(Backlink.site_id == sid, Backlink.origin.like("gsc_export%"))) or 0
    serp = get_setting(db, "serp")
    provider = serp.get("provider", "none")
    h = analyzer.health(provider) if provider != "none" else {}
    job = db.scalar(select(Job).where(Job.site_id == sid, Job.kind == "backlink_discovery").order_by(Job.id.desc()))
    ok_job = db.scalar(select(Job).where(Job.site_id == sid, Job.kind == "backlink_discovery", Job.status == "completed").order_by(Job.id.desc()))
    prospects = db.scalar(select(func.count()).select_from(LinkProspect).where(LinkProspect.site_id == sid)) or 0
    crawl = latest_crawl(db, sid)
    csv_imp = db.scalar(select(BacklinkImport).where(BacklinkImport.site_id == sid, BacklinkImport.provider == "csv").order_by(BacklinkImport.id.desc()))
    csv_links = db.scalar(select(func.count()).select_from(Backlink).where(Backlink.site_id == sid, or_(Backlink.origin.like("csv%"), Backlink.origin.like("import%")))) or 0
    ai = backlink_ai.ai_status(db, user)
    ai_job = db.scalar(select(Job).where(Job.site_id == sid, Job.kind == backlink_ai.KIND).order_by(Job.id.desc()))
    return [
        {"id": "gsc", "label": "Google Search Console", "purpose": "Google-reported backlink information", "record_label": "GSC reported",
         "connection": gsc_conn["state"], "available": gsc_imp is not None, "last_success": gsc_imp.created_at.isoformat(timespec="seconds") if gsc_imp else None,
         "records": gsc_links, "errors": [gsc_conn["revoked_reason"]] if gsc_conn.get("revoked_reason") else [],
         "limitations": "The Search Console API has no Links report endpoint. Google's links data comes from the export you download in Search Console "
                        "(Links > Export external links) and is a sample, not every link Google knows.",
         "next_action": "Import a Search Console links export" if not gsc_imp else "Import a newer export to refresh"},
        {"id": "searxng", "label": "SearXNG" if provider == "searxng" else analyzer.PROVIDERS.get(provider, provider), "purpose": "Public discovery and link prospects",
         "record_label": "SearXNG discovered", "connection": "configured" if provider != "none" else "not_configured", "available": provider != "none",
         "status": h.get("status"), "working_engines": h.get("working_engines"), "blocked_engines": h.get("blocked_engines"),
         "last_success": ok_job.finished_at.isoformat(timespec="seconds") if ok_job and ok_job.finished_at else None, "records": prospects,
         "errors": [e for e in [(job.error if job and job.status == "failed" else None), h.get("paused_because")] if e],
         "limitations": "Search results are discovery evidence. A result is never treated as a confirmed backlink; competitor links are only "
                        "'seen' when QRM fetched the page and found the link.",
         "next_action": "Configure a search provider under Search & Trends Data Sources" if provider == "none" else "Run discovery"},
        {"id": "crawler", "label": "Website crawler", "purpose": "Internal link analysis", "record_label": "Crawler detected",
         "connection": "available", "available": crawl is not None, "last_success": crawl.created_at.isoformat(timespec="seconds") if crawl else None,
         "records": db.scalar(select(func.count()).select_from(Link).where(Link.crawl_id == crawl.id, Link.is_internal.is_(True))) if crawl else 0,
         "errors": [], "limitations": "Only internal links of crawled pages. The crawler does not see links from other websites.",
         "next_action": "Run a crawl" if not crawl else "Re-crawl after link changes"},
        {"id": "csv", "label": "CSV imports", "purpose": "Imported backlink datasets", "record_label": "CSV imported", "connection": "available",
         "available": csv_imp is not None, "last_success": csv_imp.created_at.isoformat(timespec="seconds") if csv_imp else None, "records": csv_links,
         "errors": [], "limitations": "As complete and current as the tool that produced the file. Rows stay 'unverified' until QRM finds each link.",
         "next_action": "Import a backlink CSV"},
        {"id": "ai", "label": "AI provider", "purpose": "Evidence analysis and strategy", "record_label": "AI assessed",
         "connection": "configured" if ai.get("enabled") else "not_configured", "available": bool(ai.get("enabled")),
         "provider": ai.get("provider"), "model": ai.get("model"),
         "last_success": ai_job.finished_at.isoformat(timespec="seconds") if ai_job and ai_job.status == "completed" and ai_job.finished_at else None,
         "records": None, "errors": [ai_job.error] if ai_job and ai_job.status == "failed" and ai_job.error else ([] if ai.get("enabled") else [ai.get("reason")]),
         "limitations": "AI interprets the collected evidence. Its assessments are never presented as verified facts.",
         "next_action": "Configure an AI provider" if not ai.get("enabled") else "Generate link-building strategies"},
    ]
