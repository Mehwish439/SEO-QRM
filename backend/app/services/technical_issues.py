"""Technical SEO view: dynamic fix priority and issue history across crawls.

Priority is worked out when the view is read, from the stored findings of one crawl. It never changes a stored severity, the
Site Health score or any stored finding, and every priority comes with the reasons that produced it. There is no numeric
score: the four levels are reached by explicit, explained steps.

History compares the stored findings of this project's completed crawls. Old crawls are read only; when a check did not exist
yet at the time of an earlier crawl, its first appearance is labelled a new check, not a new problem.
"""
from __future__ import annotations

from collections import Counter, defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import performance, rendering, scope_info, site_health, technical_checks
from ..audit import technical_meta as tm
from ..audit.rules import RULES, STAGE5_RULES, tier_of
from ..models import Crawl, Issue, Page

PRIORITIES = ("critical", "high", "medium", "low")
PRIORITY_LABELS = {"critical": "Critical", "high": "High", "medium": "Medium", "low": "Low"}
STATUS_LABELS = {"new": "New", "recurring": "Recurring", "still_present": "Still present", "new_check": "New check",
                 "resolved": "Resolved", "page_gone": "Page no longer crawled"}
WIDE_SHARE = 0.25          # "affects a large part of the site": a quarter of the assessed pages or more
HISTORY_CRAWLS = 12        # crawls read for first-detected dates and trends (oldest dropped first)
AFFECTED_LIMIT = 50
# Findings that are usually deliberate settings, not faults: never ranked above Low on their own.
DELIBERATE = frozenset({"noindex", "canonicalised", "blocked_by_robots", "meta_nofollow", "canonical_other_host", "redirect_other_host"})
PRIORITY_NOTE = ("Priority is a suggested order of work, worked out from the stored severity, how many and which pages are affected, "
                 "and how sure the finding is. It does not change the Site Health score and does not predict ranking changes.")


# ----------------------------------------------------------------------------- crawls of this project
def own_crawls(db: Session, site_id: int, upto: Crawl | None = None, limit: int = HISTORY_CRAWLS) -> list[Crawl]:
    """Completed own crawls (never competitor crawls) of this project, oldest first, ending with ``upto`` when given."""
    q = select(Crawl).where(Crawl.site_id == site_id, Crawl.competitor_id.is_(None), Crawl.status == "completed")
    if upto is not None:
        q = q.where(Crawl.id <= upto.id)
    rows = db.scalars(q.order_by(Crawl.id.desc()).limit(limit)).all()
    return list(reversed(rows))


def _finding_sets(db: Session, crawl_ids: list[int]) -> dict[int, dict[str, set[str]]]:
    out: dict[int, dict[str, set[str]]] = {cid: defaultdict(set) for cid in crawl_ids}
    if crawl_ids:
        for cid, rule, url in db.execute(select(Issue.crawl_id, Issue.rule_id, Issue.url).where(Issue.crawl_id.in_(crawl_ids))):
            out[cid][rule].add(url)
    return out


# ----------------------------------------------------------------------------- page importance (evidence only)
def importance(db: Session, crawl: Crawl) -> dict[str, dict]:
    """Per-URL facts that make a page important. Only observed facts: start page, click depth, sitemap, internal link
    strength (PageRank within this crawl) and Search Console impressions when connected."""
    rows = db.execute(select(Page.url, Page.depth, Page.in_sitemap, Page.pagerank, Page.inlinks, Page.indexable)
                      .where(Page.crawl_id == crawl.id, Page.is_html.is_(True))).all()
    ranks = sorted((r.pagerank or 0.0) for r in rows if r.indexable)
    top_rank = ranks[int(len(ranks) * 0.9)] if len(ranks) >= 10 else None  # top 10% by internal link strength
    vis = technical_checks.search_visibility(db, crawl.site_id)
    imps = sorted((v["impressions"] for v in vis.values()), reverse=True)
    top_imp = imps[max(0, int(len(imps) * technical_checks.IMPORTANT_SHARE) - 1)] if imps else None
    out = {}
    for r in rows:
        why = []
        if r.url == crawl.start_url or r.depth == 0:
            why.append("start page")
        elif r.depth == 1:
            why.append("linked from the start page")
        if top_rank is not None and (r.pagerank or 0) >= top_rank and r.indexable:
            why.append("among the most linked-to pages")
        v = vis.get(r.url)
        if v and top_imp is not None and v["impressions"] >= max(top_imp, technical_checks.MIN_IMPRESSIONS):
            why.append(f"{round(v['impressions'])} search impressions")
        out[r.url] = {"important": bool(why), "why": why, "in_sitemap": bool(r.in_sitemap), "depth": r.depth, "inlinks": r.inlinks,
                      "indexable": bool(r.indexable),
                      "search": {"impressions": round(v["impressions"]), "clicks": round(v["clicks"])} if v else None}
    return out


# ----------------------------------------------------------------------------- priority
def _down(p: str) -> str:
    return PRIORITIES[min(len(PRIORITIES) - 1, PRIORITIES.index(p) + 1)]


def _up(p: str) -> str:
    return PRIORITIES[max(0, PRIORITIES.index(p) - 1)]


def priority(rule_id: str, *, affected: int, assessed: int, important: list[str], confidence: str, site_wide: bool,
             link_only: int = 0) -> tuple[str, list[str]]:
    """(priority, reasons). Starts from the stored severity and moves at most one level per explained reason."""
    rule = RULES[rule_id]
    p = rule.severity
    reasons = [f"Starts from the rule's severity: {PRIORITY_LABELS[p]}."]
    if confidence == "unconfirmed":
        return "low", reasons + ["Set to Low: the check could not confirm the problem (no clear answer from the server)."]
    if rule_id in DELIBERATE or (tier_of(rule_id) == "notice" and rule_id not in STAGE5_RULES):
        if p != "low":
            reasons.append("Set to Low: usually a deliberate setting or an informational finding; confirm it is intended.")
        else:
            reasons.append("Usually a deliberate setting or an informational finding; confirm it is intended.")
        return "low", reasons
    share = affected / assessed if assessed and not site_wide else None
    wide = share is not None and share >= WIDE_SHARE
    if site_wide:
        reasons.append("Site-wide finding: affects the whole site at once.")
    if important and (p in ("medium", "low") or (p == "high" and wide)):
        p = _up(p)
        reasons.append(f"Raised one level: it affects important pages ({', '.join(important[:3])}).")
    elif important:
        reasons.append(f"Affects important pages ({', '.join(important[:3])}).")
    elif wide and p in ("medium", "low"):
        p = _up(p)
        reasons.append(f"Raised one level: it affects {round(share * 100)}% of the assessed pages.")
    if not important and affected <= 1 and not site_wide and p in ("critical", "high"):
        p = _down(p)
        reasons.append("Lowered one level: a single page that is not among the site's important pages.")
    if link_only and link_only == affected and rule_id == "http_4xx":
        p = _down(p)
        reasons.append("Lowered one level: these URLs are only linked, not in the sitemap; the fix is on the linking pages "
                       "(see Broken internal links).")
    if confidence == "low":
        p = _down(p)
        reasons.append("Lowered one level: the crawl may not have seen enough of the site to be sure.")
    if p == "critical" and rule.severity not in ("critical", "high"):
        p = "high"
        reasons.append("Capped at High: only critical or high severity rules can become Critical.")
    return p, reasons


# ----------------------------------------------------------------------------- the view
def build(db: Session, site, crawl: Crawl, *, owner_id: int) -> dict:
    crawls = own_crawls(db, site.id, crawl)
    sets = _finding_sets(db, [c.id for c in crawls])
    prev = crawls[-2] if len(crawls) >= 2 else None
    cur_sets, prev_sets = sets[crawl.id], sets[prev.id] if prev else {}
    imp = importance(db, crawl)
    pages_now = set(imp)
    pages_prev = {u for (u,) in db.execute(select(Page.url).where(Page.crawl_id == prev.id))} if prev else set()
    stats = crawl.stats or {}
    limit_reached = bool(stats.get("limit_reached"))
    rendered = bool((crawl.config or {}).get("render_js"))
    assessed = sum(1 for v in imp.values() if v["indexable"]) or len(imp)
    js_pages = cur_sets.get("js_dependent_content", set())
    scope = scope_info.difference(prev, crawl) if prev else {"changed": False, "reasons": []}

    details_by_url: dict[str, dict[str, dict]] = defaultdict(dict)
    page_ids: dict[str, dict[str, int | None]] = defaultdict(dict)
    for rule, url, details, pid in db.execute(select(Issue.rule_id, Issue.url, Issue.details, Issue.page_id).where(Issue.crawl_id == crawl.id)):
        details_by_url[rule][url] = details or {}
        page_ids[rule][url] = pid
    link_only_urls = {u for (u,) in db.execute(select(Page.url).where(Page.crawl_id == crawl.id, Page.status_code.in_((404, 410)),
                                                                      Page.in_sitemap.is_(False), Page.found_via == "link"))}

    items = []
    for rule_id, urls in cur_sets.items():
        if rule_id not in RULES:
            continue
        r = RULES[rule_id]
        site_wide = all(page_ids[rule_id].get(u) is None for u in urls)
        affected_urls = sorted(urls, key=lambda u: (not imp.get(u, {}).get("important"), u))
        js_share = (len(js_pages & urls) / len(urls)) if urls and rule_id in tm.JS_SENSITIVE else 0
        meta = tm.meta(rule_id, limit_reached=limit_reached, rendered=rendered, js_dependent=js_share > 0.5)
        important = sorted({u for u in urls if imp.get(u, {}).get("important")})
        prio, reasons = priority(rule_id, affected=len(urls), assessed=assessed, important=important, confidence=meta["confidence"],
                                 site_wide=site_wide, link_only=len(urls & link_only_urls))
        status, status_reason, first = _status(rule_id, urls, crawls, sets, prev)
        prev_count = len(prev_sets.get(rule_id, ())) if prev else None
        items.append({
            "rule": rule_id, "title": r.title, "category": r.category, "severity": r.severity, "description": r.description,
            "fix": r.fix, "tier": tier_of(rule_id), "scored": rule_id not in STAGE5_RULES and tier_of(rule_id) in ("error", "warning"),
            "site_wide": site_wide, "priority": prio, "priority_label": PRIORITY_LABELS[prio], "priority_reasons": reasons,
            "meta": meta, "affected_count": len(urls), "important_affected": len(important),
            "affected_urls": affected_urls[:AFFECTED_LIMIT], "more_urls": max(0, len(urls) - AFFECTED_LIMIT),
            "evidence_sample": [{"url": u, **tm.evidence(rule_id, details_by_url[rule_id].get(u))} for u in affected_urls[:3]],
            "status": status, "status_label": STATUS_LABELS[status], "status_reason": status_reason,
            "first_detected": first.finished_at.isoformat() if first and first.finished_at else None,
            "last_detected": crawl.finished_at.isoformat() if crawl.finished_at else None,
            "previous_count": prev_count, "count_change": (len(urls) - prev_count) if prev_count is not None else None,
            "new_urls": len(urls - prev_sets.get(rule_id, set())) if prev else None,
        })
    items.sort(key=lambda i: (PRIORITIES.index(i["priority"]), -i["important_affected"], -i["affected_count"], i["rule"]))

    resolved = []
    for rule_id, urls in prev_sets.items():
        if rule_id in cur_sets or rule_id not in RULES:
            continue
        gone = {u for u in urls if u not in pages_now and u != crawl.start_url and u in pages_prev}
        kind = "page_gone" if gone and len(gone) == len(urls) else "resolved"
        resolved.append({"rule": rule_id, "title": RULES[rule_id].title, "category": RULES[rule_id].category,
                         "severity": RULES[rule_id].severity, "status": kind, "status_label": STATUS_LABELS[kind],
                         "previous_count": len(urls), "urls": sorted(urls)[:AFFECTED_LIMIT], "urls_no_longer_crawled": len(gone),
                         "note": "The affected URLs were not in the latest crawl, so this is not confirmed as a fix."
                         if kind == "page_gone" else (f"{len(gone)} of {len(urls)} affected URLs were not in the latest crawl; "
                                                      "the rest were re-checked without the issue." if gone else None)})
    resolved.sort(key=lambda x: (PRIORITIES.index(x["severity"]), -x["previous_count"]))

    by_cat, by_prio, by_status = Counter(), Counter(), Counter()
    for i in items:
        by_cat[i["category"]] += i["affected_count"]
        by_prio[i["priority"]] += 1
        by_status[i["status"]] += 1
    perf = performance.for_site(db, site.id, owner_id, urls=list(imp))
    tech = stats.get("technical") or {}
    return {
        "site_id": site.id, "crawl": {"id": crawl.id, "finished_at": crawl.finished_at.isoformat() if crawl.finished_at else None,
                                      "pages": crawl.pages_crawled, "limit_reached": limit_reached, "rendered": rendered},
        "previous_crawl": {"id": prev.id, "finished_at": prev.finished_at.isoformat() if prev.finished_at else None} if prev else None,
        "health": site_health.summary(crawl), "health_change": site_health.score_change(crawl, prev) if prev else None,
        "counts": {"issue_types": len(items), "by_priority": {p: by_prio.get(p, 0) for p in PRIORITIES},
                   "by_status": dict(by_status), "resolved": len(resolved), "by_category": dict(by_cat.most_common())},
        "issues": items, "resolved": resolved, "trend": trend(crawls, sets),
        "scope_change": scope, "performance": perf,
        "rendering": {"rendered": rendered, "note": None if rendered else rendering.NOT_RENDERED_NOTE,
                      **{k: v for k, v in (tech.get("rendering") or {}).items() if k not in ("note", "rendered")}},
        "technical_stats": tech, "detection_changes": tm.DETECTION_CHANGES, "priority_note": PRIORITY_NOTE,
        "limitations": _limitations(crawl, limit_reached, rendered, perf, len(crawls)),
    }


def _status(rule_id: str, urls: set[str], crawls: list[Crawl], sets: dict, prev: Crawl | None) -> tuple[str, str | None, Crawl | None]:
    """new | recurring | still_present | new_check, a plain reason, and the first crawl (in the window) with the finding."""
    cur = crawls[-1]
    earlier = [c for c in crawls[:-1] if sets[c.id].get(rule_id)]
    first = earlier[0] if earlier else cur
    if prev is None:
        return "new", "First crawl of this project in the history.", first
    if sets[prev.id].get(rule_id):
        return "still_present", None, first
    if earlier:
        return "recurring", f"Was found before ({earlier[-1].finished_at.date().isoformat() if earlier[-1].finished_at else 'earlier'}), " \
                            "absent in the previous crawl, and is back.", first
    if _rule_newer_than(rule_id, prev):
        return "new_check", "This check was added after the previous crawl, so the earlier crawl could not report it.", first
    return "new", None, first


def _rule_newer_than(rule_id: str, crawl: Crawl) -> bool:
    if rule_id not in STAGE5_RULES:
        return False
    tech = (crawl.stats or {}).get("technical")
    return not tech  # crawls analysed before the Stage 5 checks have no 'technical' statistics


def trend(crawls: list[Crawl], sets: dict) -> list[dict]:
    out, prev, prev_crawl = [], None, None
    for c in crawls:
        cur = sets[c.id]
        pairs = {(r, u) for r, us in cur.items() for u in us}
        row = {"crawl_id": c.id, "date": c.finished_at.isoformat() if c.finished_at else None, "pages": c.pages_crawled,
               "health": site_health.headline(c), "health_version": site_health.version_of(c),
               "findings": len(pairs), "issue_types": len(cur),
               "by_severity": (c.stats or {}).get("issues_by_severity") or {}}
        if prev is not None:
            row["new_findings"] = len(pairs - prev)
            row["resolved_findings"] = len(prev - pairs)
            row["scope_changed"] = scope_info.difference(prev_crawl, c)["changed"]
        out.append(row)
        prev, prev_crawl = pairs, c
    return out


def _limitations(crawl: Crawl, limit_reached: bool, rendered: bool, perf: dict, n_crawls: int) -> list[str]:
    out = []
    if limit_reached:
        out.append("The crawl stopped at its page limit: orphan, internal-link and sitemap findings may be incomplete.")
    if not rendered:
        out.append(rendering.NOT_RENDERED_NOTE)
    if not perf["available"]:
        out.append("No PageSpeed results for this project yet: Core Web Vitals are not available.")
    if n_crawls < 2:
        out.append("Only one completed crawl: new, recurring and resolved issues need a second crawl to compare with.")
    if not (crawl.stats or {}).get("technical"):
        out.append("This crawl was analysed before the newer technical checks existed; they appear from the next crawl.")
    return out


def affected(db: Session, crawl: Crawl, rule_id: str, *, page: int = 1, per_page: int = 50) -> dict:
    """Every affected URL of one rule in one crawl with its evidence, importance and per-URL history."""
    crawls = own_crawls(db, crawl.site_id, crawl)
    prev = crawls[-2] if len(crawls) >= 2 else None
    hist = defaultdict(list)
    if len(crawls) > 1:
        for cid, url in db.execute(select(Issue.crawl_id, Issue.url).where(Issue.crawl_id.in_([c.id for c in crawls[:-1]]),
                                                                            Issue.rule_id == rule_id)):
            hist[url].append(cid)
    when = {c.id: c.finished_at for c in crawls}
    imp = importance(db, crawl)
    base = select(Issue).where(Issue.crawl_id == crawl.id, Issue.rule_id == rule_id).order_by(Issue.url)
    rows = db.scalars(base).all()
    rows.sort(key=lambda i: (not imp.get(i.url, {}).get("important"), i.url))
    total = len(rows)
    page = max(1, page)
    per_page = max(1, min(per_page, 200))
    out = []
    js = {u for (u,) in db.execute(select(Issue.url).where(Issue.crawl_id == crawl.id, Issue.rule_id == "js_dependent_content"))}
    for i in rows[(page - 1) * per_page: page * per_page]:
        seen = hist.get(i.url, [])
        first = min((when[c] for c in seen if when.get(c)), default=crawl.finished_at)
        st = "new" if prev is None or not seen else "still_present" if prev.id in seen else "recurring"
        note = ("This page's HTML looks built by JavaScript and was not rendered: the element may be added by scripts."
                if rule_id in tm.JS_SENSITIVE and i.url in js else None)
        out.append({"page_id": i.page_id, "url": i.url, "details": i.details, "evidence": tm.evidence(rule_id, i.details),
                    "importance": imp.get(i.url), "status": st, "status_label": STATUS_LABELS[st],
                    "first_detected": first.isoformat() if first else None, "confidence_note": note})
    return {"rule": {"id": rule_id, **{k: getattr(RULES[rule_id], k) for k in ("title", "severity", "category", "description", "fix")}},
            "meta": tm.meta(rule_id, limit_reached=bool((crawl.stats or {}).get("limit_reached")),
                            rendered=bool((crawl.config or {}).get("render_js"))),
            "total": total, "page": page, "per_page": per_page, "items": out}
