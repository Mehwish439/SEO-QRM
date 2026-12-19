"""Site Health v2: the health score of the user's own website audits.

Inspired by the principles published for well-known site-audit tools (errors weigh most, notices never reduce the score, unique issue
types and the share of affected pages both matter). It is this platform's own formula; it is not Semrush's or Google's formula.

    deduction(issue type) = weight[severity] x (0.5 + 0.5 x sqrt(share))     share = affected URLs / scored pages (max 1); site-wide = 1
    score = clamp(100 - sum of deductions, 0, 100), rounded to 0.1

Only Error and Warning types deduct. Notices and Not-verified findings are listed but never deduct, and URLs that could not be checked
are never counted as checked. Coverage decides whether the score is Complete, Provisional or Not available.

Competitor crawls never pass through this module: they keep the legacy v1 score (``Crawl.score``) unchanged. Own crawls keep the v1
score in ``Crawl.score`` too (competitor comparisons read it), and carry Site Health v2 in ``stats["site_health"]``:

    {"version": 2, "label": "Site Health v2", "original": <record>, "current": <record>, "adjustments": [...]}

``original`` is written once when the crawl completes and never changes. Re-checks append to ``adjustments`` and replace ``current``.
Crawls made before v2 have no such block: they are shown as legacy v1 snapshots whose original inputs are unknown.
"""
from __future__ import annotations

import copy
import math
from collections import defaultdict
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select, update

from ..models import Crawl, Issue, Page, utcnow
from .rules import RULES, TIER_LABELS, tier_of

VERSION = 2
LABEL = "Site Health v2"
LEGACY_LABEL = "Legacy v1 score"
WEIGHTS = {"critical": 20.0, "high": 8.0, "medium": 2.0, "low": 0.75}
FLOOR = 0.5  # an issue type on a single page costs half its weight; on every page, its full weight
COMPLETE_AT = 90.0  # assessment coverage (%) needed for a Complete score (and no page limit reached)
AVAILABLE_AT = 50.0  # below this the score is Not available
DEDUCTING = ("error", "warning")
LEGACY_NOTE = ("Legacy v1 snapshot: scored with the previous formula. The original scoring inputs were not recorded, so its provenance "
               "is unknown; it is shown as stored and never recalculated.")
RECALCULATED_NOTE = "Recalculated from the crawl's current stored issues for comparison only. Not an original score; never stored."
FORMULA_TEXT = ("Site Health v2: each Error or Warning issue type deducts weight x (0.5 + 0.5 x square root of the share of scored pages it "
                "affects); weights are critical 20, high 8, medium 2, low 0.75. Each type counts once however often it repeats; site-wide "
                "types count as affecting every page. Notices and findings that could not be verified never deduct. Score = 100 minus the "
                "deductions, kept between 0 and 100. Inspired by published site-audit principles; it is not Semrush's or Google's formula.")
# Findings about a URL itself that make it the root of other findings (a broken page, a blocked sitemap URL, ...)
ROOT_SELF_RULES = frozenset({"http_4xx", "http_5xx", "sitemap_non_indexable", "redirect_loop", "redirect_broken", "redirect_chain",
                             "noindex", "canonicalised", "blocked_by_robots", "fetch_error", "page_unverified", "page_access_restricted"})
MAX_RELATED = 25
MAX_PAGE_SNAPSHOT = 20000
_PAGE_COLS = (Page.id, Page.url, Page.is_html, Page.status_code, Page.blocked_by_robots, Page.in_sitemap, Page.found_via,
              Page.indexability_reason)


# ----------------------------------------------------------------------------- per-URL classification
def is_scored(p) -> bool:
    """Same set of pages the v1 formula averages (HTML pages and error pages that were really checked)."""
    from .analysis import counts_in_score  # local import: analysis imports this module

    return bool((p.is_html or p.status_code is None or (p.status_code or 0) >= 400) and not p.blocked_by_robots and counts_in_score(p))


def is_link_only_error(p) -> bool:
    """A 404/410 URL known only as a link target: the problem is counted on the linking pages (broken_internal_link)."""
    return p.status_code in (404, 410) and not p.in_sitemap and p.found_via == "link"


def url_state(p, page_rules: set[str]) -> str:
    """assessed | blocked | unverified | restricted | failed. Only 'assessed' URLs count as successfully checked."""
    if p.blocked_by_robots:
        return "blocked"
    if getattr(p, "indexability_reason", None) == "not verified" or p.status_code == 429:
        return "unverified"
    if p.status_code in (401, 403):
        return "restricted"
    if p.status_code is None:
        return "unverified" if "page_unverified" in page_rules else "failed"
    return "assessed"


def _targets(rule_id: str, details: dict | None) -> list[str]:
    """URLs a finding points at (link destinations, canonical, redirect end, hreflang alternates)."""
    d = details or {}
    out: list[str] = []
    for key in ("links", "images", "alternates"):
        for item in d.get(key) or []:
            if isinstance(item, dict) and item.get("url"):
                out.append(item["url"])
    if rule_id in ("canonical_broken", "canonical_chain") and d.get("canonical"):
        out.append(d["canonical"])
    if rule_id.startswith("redirect_") and d.get("chain"):
        last = d["chain"][-1]
        if isinstance(last, str):
            out.append(last)
    return out


def share_factor(share: float) -> float:
    return FLOOR + (1 - FLOOR) * math.sqrt(max(0.0, min(1.0, share)))


def deduction(severity: str, share: float) -> float:
    return WEIGHTS[severity] * share_factor(share)


def status_for(percent: float | None, limit_reached: bool, scored_pages: int) -> tuple[str, str]:
    if not scored_pages or percent is None:
        return "not_available", "No page could be checked, so there is nothing to score."
    if percent < AVAILABLE_AT:
        return "not_available", f"Only {percent:.1f}% of discovered URLs could be checked (at least {AVAILABLE_AT:.0f}% is needed)."
    if limit_reached:
        return "provisional", "The crawl reached its page limit, so part of the site was not discovered or checked."
    if percent < COMPLETE_AT:
        return "provisional", f"{percent:.1f}% of discovered URLs could be checked (at least {COMPLETE_AT:.0f}% is needed for a complete score)."
    return "complete", "At least 90% of discovered URLs were checked and the crawl did not reach its page limit."


# ----------------------------------------------------------------------------- the calculation
def compute(pages: list, issues: list, *, limit_reached: bool = False, sitemap: dict | None = None) -> tuple[dict, dict[int, float | None]]:
    """Site Health v2 record plus v2 page scores.

    ``pages``: objects with id, url, is_html, status_code, blocked_by_robots, in_sitemap, found_via, indexability_reason.
    ``issues``: (page_id, url, rule_id, details) tuples; page_id None for site-wide findings."""
    by_id = {p.id: p for p in pages}
    rules_on: dict[int, set[str]] = defaultdict(set)
    for pid, _url, rule_id, _d in issues:
        if pid is not None:
            rules_on[pid].add(rule_id)
    states = {p.id: url_state(p, rules_on.get(p.id, set())) for p in pages}
    scored = {p.id for p in pages if is_scored(p)}
    n = len(scored)

    affected: dict[str, set[int]] = defaultdict(set)      # verified findings per rule (distinct URLs)
    unverified: dict[str, set[int]] = defaultdict(set)    # findings that depend on a URL that could not be checked
    site_rules: set[str] = set()
    for pid, _url, rule_id, _d in issues:
        if rule_id not in RULES:
            continue
        if pid is None:
            site_rules.add(rule_id)
            continue
        p = by_id.get(pid)
        if p is None:
            continue
        if states[pid] in ("unverified", "restricted", "failed"):
            unverified[rule_id].add(pid)  # never counted as checked, never deducted
        elif rule_id == "http_4xx" and is_link_only_error(p):
            continue  # counted once on the linking pages (broken_internal_link)
        else:
            affected[rule_id].add(pid)

    deductions, notices, not_verified = [], [], []
    counts = {t: {"types": 0, "findings": 0} for t in TIER_LABELS}
    for rule_id in sorted(set(affected) | site_rules):
        r, tier = RULES[rule_id], tier_of(rule_id)
        site_wide = rule_id in site_rules
        pages_hit = len(affected.get(rule_id, ()))
        counts[tier]["types"] += 1
        counts[tier]["findings"] += pages_hit + (1 if site_wide else 0)
        entry = {"rule": rule_id, "title": r.title, "tier": tier, "severity": r.severity, "category": r.category,
                 "affected": pages_hit, "site_wide": site_wide}
        if tier in DEDUCTING:
            share = 1.0 if site_wide or not n else min(1.0, pages_hit / n)
            pts = deduction(r.severity, share)
            deductions.append({**entry, "share": round(share, 4), "weight": WEIGHTS[r.severity], "factor": round(share_factor(share), 4),
                               "points": round(pts, 4)})
        elif tier == "notice":
            notices.append(entry)
        else:
            not_verified.append({**entry, "reason": "The check could not confirm this finding."})
    for rule_id in sorted(unverified):  # findings on URLs that could not be checked: listed, never deducted
        r = RULES[rule_id]
        not_verified.append({"rule": rule_id, "title": r.title, "tier": "not_verified", "severity": r.severity, "category": r.category,
                             "affected": len(unverified[rule_id]), "site_wide": False, "reason": "The URL could not be checked."})
        counts["not_verified"]["findings"] += len(unverified[rule_id])
    counts["not_verified"]["types"] = len({e["rule"] for e in not_verified})
    deductions.sort(key=lambda d: (-d["points"], d["rule"]))
    notices.sort(key=lambda d: (-d["affected"], d["rule"]))
    total = sum(d["points"] for d in deductions)
    computed = round(max(0.0, min(100.0, 100.0 - total)), 1) if n else None

    discovered = len(pages)
    state_counts = {s: 0 for s in ("assessed", "blocked", "unverified", "restricted", "failed")}
    for s in states.values():
        state_counts[s] += 1
    percent = round(100.0 * state_counts["assessed"] / discovered, 1) if discovered else None
    status, reason = status_for(percent, limit_reached, n)
    sm = None
    if sitemap and sitemap.get("url_count"):
        reached = int(sitemap.get("urls_crawled") or 0)
        total_sm = int(sitemap["url_count"])
        sm = {"urls": total_sm, "reached": reached, "not_reached": max(0, total_sm - reached), "percent": round(100.0 * reached / total_sm, 1)}

    record = {
        "version": VERSION, "label": LABEL, "computed_at": utcnow().isoformat(timespec="seconds"),
        "score": computed if status != "not_available" else None, "computed_score": computed, "status": status, "status_reason": reason,
        "weights": dict(WEIGHTS), "floor": FLOOR, "thresholds": {"complete": COMPLETE_AT, "available": AVAILABLE_AT},
        "scored_pages": n, "points_total": round(total, 4),
        "coverage": {"discovered": discovered, **state_counts, "percent": percent, "limit_reached": bool(limit_reached),
                     "undiscovered": "unknown" if limit_reached else 0},
        "sitemap": sm,
        "counts": counts,
        "deductions": deductions, "notices": notices, "not_verified": not_verified,
        "related": related_groups(issues, by_id, affected, site_rules),
    }
    page_scores: dict[int, float | None] = {}
    for p in pages:
        if p.id not in scored:
            page_scores[p.id] = None
            continue
        hits = {r for r in rules_on.get(p.id, ()) if r in RULES and tier_of(r) in DEDUCTING and p.id in affected.get(r, ())}
        page_scores[p.id] = round(max(0.0, 100.0 - sum(WEIGHTS[RULES[r].severity] for r in hits)), 1)
    return record, page_scores


def related_groups(issues: list, by_id: dict, affected: dict[str, set[int]], site_rules: set[str]) -> list[dict]:
    """Findings that share one root URL (the URL itself, or the destination several findings point at). Display only:
    every deduction stays as calculated."""
    roots: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for pid, url, rule_id, details in issues:
        if rule_id not in RULES or pid is None:
            continue
        p = by_id.get(pid)
        page_url = p.url if p is not None else url
        if rule_id in ROOT_SELF_RULES:
            roots[page_url][rule_id].add(page_url)
        for target in _targets(rule_id, details):
            roots[target][rule_id].add(page_url)
    groups = []
    for root, rules in roots.items():
        if len(rules) < 2 or not any(tier_of(r) in DEDUCTING for r in rules):
            continue
        items = [{"rule": r, "title": RULES[r].title, "tier": tier_of(r), "urls": len(u)} for r, u in rules.items()]
        items.sort(key=lambda i: (list(TIER_LABELS).index(i["tier"]), -i["urls"], i["rule"]))
        groups.append({"url": root, "rules": items, "urls_involved": len(set().union(*rules.values()))})
    groups.sort(key=lambda g: (-len(g["rules"]), -g["urls_involved"], g["url"]))
    return groups[:MAX_RELATED]


# ----------------------------------------------------------------------------- persistence
def _load(db, crawl_id: int) -> tuple[list, list]:
    pages = [SimpleNamespace(**r._mapping) for r in db.execute(select(*_PAGE_COLS).where(Page.crawl_id == crawl_id))]
    issues = [tuple(r) for r in db.execute(select(Issue.page_id, Issue.url, Issue.rule_id, Issue.details).where(Issue.crawl_id == crawl_id))]
    return pages, issues


def _compute_for(db, crawl: Crawl) -> tuple[dict, dict]:
    pages, issues = _load(db, crawl.id)
    st = crawl.stats or {}
    return compute(pages, issues, limit_reached=bool(st.get("limit_reached")), sitemap=st.get("sitemap"))


def _write_page_scores(db, page_scores: dict[int, float | None]) -> None:
    rows = [{"id": pid, "score": sc} for pid, sc in page_scores.items()]
    for i in range(0, len(rows), 2000):
        db.execute(update(Page), rows[i : i + 2000])


def record_original(db, crawl: Crawl) -> None:
    """Called once when an own crawl completes: write the immutable original Site Health v2 record."""
    if crawl.competitor_id is not None:
        return
    record, page_scores = _compute_for(db, crawl)
    record["legacy_v1_score"] = crawl.score
    stats = dict(crawl.stats or {})
    stats["site_health"] = {"version": VERSION, "label": LABEL, "original": record, "current": copy.deepcopy(record), "adjustments": []}
    crawl.stats = stats
    _write_page_scores(db, page_scores)


def before_rescore(db, crawl: Crawl) -> dict | None:
    """Called by ``rescore`` before anything changes. Own crawls only. Freezes a legacy snapshot the first time a pre-v2 crawl is
    re-checked, and returns the values needed to describe the adjustment."""
    if crawl.competitor_id is not None:
        return None
    stats = crawl.stats or {}
    if "site_health" not in stats and "legacy_snapshot" not in stats:
        pages = db.execute(select(Page.id, Page.score).where(Page.crawl_id == crawl.id).order_by(Page.id)).all()
        snap = {"captured_at": utcnow().isoformat(timespec="seconds"), "reason": "captured before the first re-check of this crawl",
                "provenance": "unknown", "note": LEGACY_NOTE, "score": crawl.score,
                "issues_by_severity": copy.deepcopy(stats.get("issues_by_severity")), "issues_by_rule": copy.deepcopy(stats.get("issues_by_rule")),
                "affected_pages": stats.get("affected_pages"), "links": copy.deepcopy(stats.get("links")),
                "page_scores": [[pid, sc] for pid, sc in pages[:MAX_PAGE_SNAPSHOT]], "page_scores_truncated": len(pages) > MAX_PAGE_SNAPSHOT}
        new = dict(stats)
        new["legacy_snapshot"] = snap
        crawl.stats = new
    return {"v1_before": crawl.score}


def after_rescore(db, crawl: Crawl, before: dict | None, *, reason: str, user_id: int | None = None, url: str | None = None) -> None:
    """Called by ``rescore`` after the v1 values were recalculated. Appends an adjustment; never touches the original record."""
    if before is None or crawl.competitor_id is not None:
        return
    stats = dict(crawl.stats or {})
    at = utcnow().isoformat(timespec="seconds")
    base = {"at": at, "reason": reason, "user_id": user_id, "url": url, "v1_before": before.get("v1_before"), "v1_after": crawl.score}
    sh = stats.get("site_health")
    if not sh:  # legacy crawl: v1 only, logged separately
        stats["legacy_adjustments"] = [*copy.deepcopy(stats.get("legacy_adjustments") or []), base]
        crawl.stats = stats
        return
    sh = copy.deepcopy(sh)
    prev = sh.get("current") or sh["original"]
    record, page_scores = _compute_for(db, crawl)
    record["legacy_v1_score"] = crawl.score
    old_pts = {d["rule"]: d for d in prev.get("deductions", [])}
    new_pts = {d["rule"]: d for d in record["deductions"]}
    changed = []
    for rule in sorted(set(old_pts) | set(new_pts)):
        a, b = old_pts.get(rule), new_pts.get(rule)
        if (a or {}).get("points") != (b or {}).get("points") or (a or {}).get("affected") != (b or {}).get("affected"):
            changed.append({"rule": rule, "title": RULES[rule].title if rule in RULES else rule,
                            "points_before": (a or {}).get("points", 0.0), "points_after": (b or {}).get("points", 0.0),
                            "affected_before": (a or {}).get("affected", 0), "affected_after": (b or {}).get("affected", 0)})
    sh["adjustments"] = [*sh.get("adjustments", []), {**base, "v2_before": prev.get("score"), "v2_after": record["score"],
                                                     "status_before": prev.get("status"), "status_after": record["status"], "changed": changed}]
    sh["current"] = record
    stats["site_health"] = sh
    crawl.stats = stats
    _write_page_scores(db, page_scores)


# ----------------------------------------------------------------------------- reading
def summary(crawl: Crawl | None) -> dict | None:
    """What every own-site screen shows. ``score`` is the headline (None = Not available). Legacy crawls return their stored v1
    score, always labelled as a legacy snapshot."""
    if crawl is None or crawl.competitor_id is not None:
        return None  # competitor crawls only have the legacy v1 score, shown by the competitor screens as before
    st = crawl.stats or {}
    sh = st.get("site_health")
    if sh and sh.get("original"):
        cur, orig = sh.get("current") or sh["original"], sh["original"]
        adj = sh.get("adjustments") or []
        return {"version": VERSION, "label": LABEL, "legacy": False, "score": cur.get("score"), "status": cur.get("status"),
                "status_reason": cur.get("status_reason"), "computed_score": cur.get("computed_score"),
                "original_score": orig.get("score"), "original_status": orig.get("status"), "adjusted": bool(adj), "adjustments": len(adj),
                "provenance": "adjusted" if adj else "original", "counts": cur.get("counts"), "coverage": cur.get("coverage"),
                "sitemap": cur.get("sitemap"), "legacy_v1_score": crawl.score}
    snap = st.get("legacy_snapshot")
    legacy_adj = st.get("legacy_adjustments") or []
    return {"version": 1, "label": LEGACY_LABEL, "legacy": True, "score": crawl.score, "status": "legacy", "status_reason": None,
            "original_score": snap.get("score") if snap else None, "adjusted": bool(legacy_adj), "adjustments": len(legacy_adj),
            "provenance": "legacy_snapshot", "provenance_note": LEGACY_NOTE, "legacy_v1_score": crawl.score}


def headline(crawl: Crawl | None) -> float | None:
    s = summary(crawl)
    return s["score"] if s else None


def version_of(crawl: Crawl | None) -> int | None:
    s = summary(crawl)
    return s["version"] if s else None


def comparable(a: Crawl | None, b: Crawl | None) -> bool:
    """Two own crawls' headline scores can be subtracted only when both use the same formula and both have a score."""
    sa, sb = summary(a), summary(b)
    return bool(sa and sb and sa["version"] == sb["version"] and sa["score"] is not None and sb["score"] is not None)


def score_change(cur: Crawl | None, prev: Crawl | None) -> dict:
    """Change between two own crawls, refusing to subtract scores from different formulas."""
    sc, sp = summary(cur), summary(prev)
    if not sc or not sp:
        return {"change": None, "formula_changed": False, "scope_changed": False, "scope_reasons": [], "note": None}
    from . import scope_info  # a different crawl scope is never presented as an SEO improvement or decline
    scope = scope_info.difference(prev, cur)
    base = {"change": None, "formula_changed": sc["version"] != sp["version"], "scope_changed": scope["changed"], "scope_reasons": scope["reasons"]}
    notes = []
    if base["formula_changed"]:
        notes.append(f"Formula changed (v{sp['version']} → v{sc['version']}): the scores are not directly comparable.")
    if scope["changed"]:
        notes.append("Crawl scope corrected: the score change reflects what was crawled, not an SEO improvement or decline.")
    if notes:
        return {**base, "note": " ".join(notes)}
    if sc["score"] is None or sp["score"] is None:
        return {**base, "note": "One of the scores is not available."}
    return {**base, "change": round(sc["score"] - sp["score"], 1), "note": None}


def detail(crawl: Crawl) -> dict | None:
    """The full current record of a v2 crawl (deductions, notices, coverage, related findings) plus its history of adjustments."""
    sh = (crawl.stats or {}).get("site_health")
    if not sh or not sh.get("original"):
        return None
    return {"current": sh.get("current") or sh["original"], "original": sh["original"], "adjustments": sh.get("adjustments") or [],
            "formula": FORMULA_TEXT}


def explain_change(cur: Crawl | None, prev: Crawl | None) -> dict:
    """Why the v2 score moved between two own crawls: issue types that appeared, got worse, improved or were resolved."""
    out: dict[str, Any] = {**score_change(cur, prev), "items": []}
    if out["formula_changed"] or out["scope_changed"] or cur is None or prev is None:
        return out
    a, b = detail(prev), detail(cur)
    if not a or not b:
        return out
    pa = {d["rule"]: d for d in a["current"]["deductions"]}
    pb = {d["rule"]: d for d in b["current"]["deductions"]}
    items = []
    for rule in set(pa) | set(pb):
        x, y = pa.get(rule), pb.get(rule)
        delta = round((x or {}).get("points", 0.0) - (y or {}).get("points", 0.0), 2)  # positive = score went up
        if abs(delta) < 0.01:
            continue
        kind = "new" if x is None else "resolved" if y is None else ("worse" if delta < 0 else "better")
        items.append({"rule": rule, "title": RULES[rule].title if rule in RULES else rule, "kind": kind, "points": delta,
                      "affected_before": (x or {}).get("affected", 0), "affected_after": (y or {}).get("affected", 0)})
    items.sort(key=lambda i: -abs(i["points"]))
    out["items"] = items
    return out


def recalculated(db, crawl: Crawl) -> dict | None:
    """v2 score of a legacy crawl, recalculated on request from its current stored issues. Never stored."""
    if crawl.competitor_id is not None:
        return None
    record, _ = _compute_for(db, crawl)
    return {"score": record["score"], "computed_score": record["computed_score"], "status": record["status"], "note": RECALCULATED_NOTE}


def ai_context(crawl: Crawl | None) -> dict:
    """Score fields for AI prompts: always labelled, so the AI never confuses Site Health v2 with the legacy score."""
    s = summary(crawl)
    if not s:
        return {"site_health_v2": None}
    if s["legacy"]:
        return {"site_health_v2": None, "site_health_v2_note": "This audit predates Site Health v2.",
                "legacy_v1_score": s["legacy_v1_score"], "legacy_v1_note": "Legacy v1 score (previous formula, not Site Health v2)."}
    return {"site_health_v2": {"label": LABEL, "score": s["score"], "status": s["status"], "scale": "0-100",
                               "note": "Site Health v2 score. Not the legacy v1 score." + (" Not available: too few pages could be checked."
                                                                                          if s["score"] is None else "")}}
