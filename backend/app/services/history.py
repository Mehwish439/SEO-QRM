"""Historical comparison of a site's audits: 7/14/30-day windows, new/fixed/unchanged issues, per-URL changes and trends.

Everything is derived from stored crawls (measured by our crawler). "Detected changes" describe what differs between two crawls; they are
not proof that a recommendation was implemented. Confirmed implementation exists only for recommendations marked applied and re-crawled.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..audit import scope_info, site_health
from ..audit.rules import RULES
from ..models import Crawl, Issue, Page, Recommendation

SEV = ("critical", "high", "medium", "low")
WINDOWS = (7, 14, 30)
# indicator -> (path in crawl stats, True if a higher value is better)
INDICATORS = {"score": (None, True), "indexable_pages": ("indexable_pages", True), "total_urls": ("total_urls", True),
              "broken_internal_links": ("links.broken_internal", False), "avg_response_ms": ("avg_response_ms", False),
              "critical_issues": ("issues_by_severity.critical", False), "high_issues": ("issues_by_severity.high", False),
              "medium_issues": ("issues_by_severity.medium", False), "low_issues": ("issues_by_severity.low", False)}


def completed(db: Session, site_id: int) -> list[Crawl]:
    return list(db.scalars(select(Crawl).where(Crawl.site_id == site_id, Crawl.competitor_id.is_(None), Crawl.status == "completed",
                                               Crawl.finished_at.is_not(None)).order_by(Crawl.finished_at, Crawl.id)))


def pick_pair(crawls: list[Crawl], days: int) -> tuple[Crawl | None, Crawl | None, bool]:
    """(baseline, latest, exact): the newest crawl at least ``days`` older than the latest, else the oldest earlier one (exact=False)."""
    if len(crawls) < 2:
        return None, (crawls[-1] if crawls else None), False
    latest = crawls[-1]
    cutoff = latest.finished_at - timedelta(days=days)
    older = [c for c in crawls[:-1] if c.finished_at <= cutoff]
    if older:
        return older[-1], latest, True
    return crawls[0], latest, False


def _dig(stats: dict, path: str | None, crawl: Crawl) -> float | None:
    if path is None:
        return site_health.headline(crawl)  # Site Health v2, or the labelled legacy v1 snapshot
    cur: Any = stats
    for part in path.split("."):
        cur = cur.get(part) if isinstance(cur, dict) else None
    if cur is None and path.startswith("issues_by_severity.") and isinstance(stats.get("issues_by_severity"), dict):
        return 0  # a severity with no issues is simply absent from the stats
    return cur if isinstance(cur, int | float) else None


def indicators(base: Crawl, cur: Crawl) -> list[dict]:
    out = []
    scope = scope_info.difference(base, cur)
    for name, (path, higher_better) in INDICATORS.items():
        a, b = _dig(base.stats or {}, path, base), _dig(cur.stats or {}, path, cur)
        if scope["changed"]:  # different crawl scope: every count moved because of what was crawled, not because of SEO work
            out.append({"indicator": name, "before": a, "after": b, "change": None, "direction": "scope_changed",
                        "note": site_health.score_change(cur, base)["note"] if path is None
                        else "Crawl scope corrected between these audits: not an SEO improvement or decline."})
            continue
        if path is None and site_health.version_of(base) != site_health.version_of(cur):
            out.append({"indicator": name, "before": a, "after": b, "change": None, "direction": "formula_changed",
                        "note": site_health.score_change(cur, base)["note"]})
            continue
        if a is None or b is None:
            out.append({"indicator": name, "before": a, "after": b, "change": None, "direction": "unknown"})
            continue
        delta = round(b - a, 2)
        direction = "unchanged" if delta == 0 else ("improved" if (delta > 0) == higher_better else "declined")
        out.append({"indicator": name, "before": a, "after": b, "change": delta, "direction": direction})
    return out


def _issue_set(db: Session, crawl_id: int) -> dict[tuple[str, str], str]:
    return {(r, u): s for r, u, s in db.execute(select(Issue.rule_id, Issue.url, Issue.severity).where(Issue.crawl_id == crawl_id))}


def _pages(db: Session, crawl_id: int) -> dict[str, dict]:
    rows = db.execute(select(Page.url, Page.status_code, Page.title, Page.meta_description, Page.h1, Page.canonical, Page.meta_robots, Page.word_count,
                             Page.content_hash, Page.score, Page.issue_count, Page.data).where(Page.crawl_id == crawl_id, Page.is_html.is_(True))).all()
    return {r[0]: {"status": r[1], "title": r[2], "description": r[3], "h1": r[4], "canonical": r[5], "robots": r[6], "word_count": r[7],
                   "content_hash": r[8], "score": r[9], "issues": r[10],
                   "headings": [f"H{h.get('level')}: {h.get('text')}" for h in ((r[11] or {}).get("headings") or [])]} for r in rows}


def _issue_rows(items: list[tuple[str, str]], sev: dict, limit: int = 300) -> list[dict]:
    rows = [{"rule_id": r, "title": RULES[r].title if r in RULES else r, "severity": sev[(r, u)], "url": u} for r, u in items]
    rows.sort(key=lambda x: (SEV.index(x["severity"]) if x["severity"] in SEV else 9, x["rule_id"], x["url"]))
    return rows[:limit]


def _sev_counts(items: list[tuple[str, str]], sev: dict) -> dict[str, int]:
    out = dict.fromkeys(SEV, 0)
    for k in items:
        out[sev[k]] = out.get(sev[k], 0) + 1
    return out


def compare(db: Session, site_id: int, days: int, baseline_id: int | None = None, latest_id: int | None = None) -> dict:
    crawls = completed(db, site_id)
    if baseline_id and latest_id:
        by_id = {c.id: c for c in crawls}
        base, cur, exact = by_id.get(baseline_id), by_id.get(latest_id), True
        if base is None or cur is None:
            return {"available": False, "reason": "One of the selected crawls is not a completed crawl of this site."}
    else:
        base, cur, exact = pick_pair(crawls, days)
    if base is None or cur is None:
        return {"available": False, "reason": "At least two completed audits are needed to compare. Run another audit later.",
                "audits_available": len(crawls)}
    ia, ib = _issue_set(db, base.id), _issue_set(db, cur.id)
    pa, pb = _pages(db, base.id), _pages(db, cur.id)
    new_k, fixed_k, same_k = sorted(set(ib) - set(ia)), sorted(set(ia) - set(ib)), sorted(set(ia) & set(ib))
    fixed_present = [k for k in fixed_k if k[1] in pb]  # URL still exists, so the issue is really gone
    removed_pages = [k for k in fixed_k if k[1] not in pb]  # "fixed" only because the URL disappeared
    sev_all = {**ia, **ib}
    same_formula = site_health.version_of(base) == site_health.version_of(cur)  # page scores of different formulas are never subtracted
    changed, fields = [], ("title", "description", "h1", "canonical", "robots", "status")
    for url in sorted(set(pa) & set(pb)):
        a, b = pa[url], pb[url]
        ch = {f: {"before": a[f], "after": b[f]} for f in fields if a[f] != b[f]}
        if a["headings"] != b["headings"]:
            ch["headings"] = {"added": [h for h in b["headings"] if h not in a["headings"]][:15], "removed": [h for h in a["headings"] if h not in b["headings"]][:15]}
        if a["content_hash"] and b["content_hash"] and a["content_hash"] != b["content_hash"]:
            ch["content"] = {"word_count_before": a["word_count"], "word_count_after": b["word_count"]}
        delta = (b["score"] - a["score"]) if same_formula and a["score"] is not None and b["score"] is not None else None
        if ch or (delta is not None and abs(delta) >= 1):
            changed.append({"url": url, "changes": ch, "score_before": a["score"], "score_after": b["score"],
                            "score_change": round(delta, 1) if delta is not None else None,
                            "trend": "improved" if delta and delta > 0 else "deteriorated" if delta and delta < 0 else "changed"})
    movers = [c for c in changed if c["score_change"]]
    scope = scope_info.difference(base, cur)
    added_pages = set(pb) - set(pa)
    new_on_added = [k for k in new_k if k[1] in added_pages]
    recs = db.execute(select(Recommendation.status, func.count()).where(Recommendation.site_id == site_id).group_by(Recommendation.status)).all()
    verified_now = db.scalar(select(func.count()).select_from(Recommendation).where(Recommendation.site_id == site_id, Recommendation.status == "verified",
                                                                                    Recommendation.verified_crawl_id == cur.id))
    detected_unconfirmed = db.scalar(select(func.count()).select_from(Recommendation).where(
        Recommendation.site_id == site_id, Recommendation.detected_fixed.is_(True), Recommendation.status.in_(("pending", "planned", "in_progress"))))
    return {
        "available": True, "window_days": days, "exact_window": exact,
        "window_note": None if exact else f"No audit is {days} days older than the latest one yet; comparing with the oldest available audit instead.",
        "baseline": {"id": base.id, "date": base.finished_at.isoformat(), "score": site_health.headline(base), "pages": base.pages_crawled,
                     "health": site_health.summary(base)},
        "latest": {"id": cur.id, "date": cur.finished_at.isoformat(), "score": site_health.headline(cur), "pages": cur.pages_crawled,
                   "health": site_health.summary(cur)},
        "score_change": site_health.explain_change(cur, base),
        "page_scores_comparable": same_formula,
        "scope_change": {**scope, "baseline": scope_info.scope_of(base), "latest": scope_info.scope_of(cur),
                         "pages_removed_outside_latest_scope": (sum(1 for u in set(pa) - set(pb) if scope_info.in_scope(cur, u) is False)
                                                                if scope["changed"] else None),
                         "issues_on_pages_outside_latest_scope": (sum(1 for k in removed_pages if scope_info.in_scope(cur, k[1]) is False)
                                                                  if scope["changed"] else None)},
        "days_between": round((cur.finished_at - base.finished_at).total_seconds() / 86400, 1),
        "indicators": indicators(base, cur),
        "issues": {"new": {"count": len(new_k), "by_severity": _sev_counts(new_k, sev_all), "items": _issue_rows(new_k, sev_all),
                           "on_existing_pages": len(new_k) - len(new_on_added), "on_newly_crawled_pages": len(new_on_added)},
                   "fixed": {"count": len(fixed_present), "by_severity": _sev_counts(fixed_present, sev_all), "items": _issue_rows(fixed_present, sev_all)},
                   "unchanged": {"count": len(same_k), "by_severity": _sev_counts(same_k, sev_all), "items": _issue_rows(same_k, sev_all)},
                   "page_removed": {"count": len(removed_pages), "items": _issue_rows(removed_pages, sev_all, 100)}},
        "pages": {"added": sorted(set(pb) - set(pa))[:300], "removed": sorted(set(pa) - set(pb))[:300], "added_count": len(set(pb) - set(pa)),
                  "removed_count": len(set(pa) - set(pb)), "changed": changed[:300], "changed_count": len(changed),
                  "improved": sorted((c for c in movers if c["score_change"] > 0), key=lambda c: -c["score_change"])[:25],
                  "deteriorated": sorted((c for c in movers if c["score_change"] < 0), key=lambda c: c["score_change"])[:25]},
        "recommendations": {"by_status": dict(recs), "verified_by_latest_crawl": verified_now, "detected_gone_but_unconfirmed": detected_unconfirmed,
                            "note": "'Verified' means you marked the recommendation applied and a later crawl re-checked the URL without the issue. "
                                    "Issues that simply disappeared are shown as detected changes, not as confirmed implementation."},
    }


def trend(db: Session, site_id: int, limit: int = 60) -> list[dict]:
    out = []
    crawls = completed(db, site_id)
    ann = scope_info.annotate(crawls)
    for c in crawls[-limit:]:
        st = c.stats or {}
        h = site_health.summary(c) or {}
        out.append({"id": c.id, "date": c.finished_at.isoformat(), "score": h.get("score"), "version": h.get("version"), "legacy": h.get("legacy"),
                    "status": h.get("status"), "label": h.get("label"), "adjusted": h.get("adjusted"), "pages": c.pages_crawled,
                    "issues_by_severity": st.get("issues_by_severity", {}), "broken_internal": (st.get("links") or {}).get("broken_internal"),
                    "avg_response_ms": st.get("avg_response_ms"), "scope_corrected": ann.get(c.id, {}).get("scope_corrected", False),
                    "scope_correction_reasons": ann.get(c.id, {}).get("scope_correction_reasons", []),
                    "scope_mode": (scope_info.scope_of(c) or {}).get("mode")})
    return out


def url_history(db: Session, site_id: int, url: str, limit: int = 60) -> list[dict]:
    crawls = completed(db, site_id)[-limit:]
    out, prev = [], None
    for c in crawls:
        p = db.scalar(select(Page).where(Page.crawl_id == c.id, Page.url == url))
        if p is None:
            out.append({"crawl_id": c.id, "date": c.finished_at.isoformat(), "present": False, "changes": ["page not found in this crawl"] if prev else []})
            prev = None
            continue
        rules = sorted(db.scalars(select(Issue.rule_id).where(Issue.crawl_id == c.id, Issue.url == url)))
        row = {"crawl_id": c.id, "date": c.finished_at.isoformat(), "present": True, "status": p.status_code, "title": p.title, "description": p.meta_description,
               "h1": p.h1, "word_count": p.word_count, "content_hash": (p.content_hash or "")[:10], "score": p.score,
               "score_formula": site_health.version_of(c), "issues": rules, "changes": []}
        if prev:
            for f in ("status", "title", "description", "h1", "content_hash"):
                if prev[f] != row[f]:
                    row["changes"].append(f"{f} changed")
            row["changes"] += [f"issue appeared: {r}" for r in rules if r not in prev["issues"]] + [f"issue gone: {r}" for r in prev["issues"] if r not in rules]
        out.append(row)
        prev = row
    return out
