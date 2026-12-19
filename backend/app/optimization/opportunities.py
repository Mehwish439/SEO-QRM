"""Opportunities engine: finds optimisation opportunities in measured data only.

Sources: the latest completed crawl of the site (pages + audit issues), stored Search Console rows and stored PageSpeed
results. A type whose source is missing is reported as "not evaluated" with the reason; nothing is filled in.
Impact is an *estimate* whose basis is always written out; confidence says how much the evidence supports it.
"""
from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..audit.rules import RULES
from ..integrations.gsc import expected_ctr
from ..models import Crawl, GscRow, Issue, OptOpportunity, Page, PageSpeedResult, Site, utcnow
from ..text import content_tokens, stem, tokens
from . import workflow

WINDOW_DAYS = 28
UNVERIFIED = {"link_unverified", "page_unverified", "page_access_restricted"}

TYPES: dict[str, dict] = {
    "striking_distance": {"label": "Query close to page one", "needs": "gsc", "difficulty": "moderate"},
    "low_ctr": {"label": "Low click-through rate for its position", "needs": "gsc", "difficulty": "easy"},
    "impressions_no_clicks": {"label": "Seen in search but never clicked", "needs": "gsc", "difficulty": "easy"},
    "declining_page": {"label": "Page losing clicks", "needs": "gsc_two_windows", "difficulty": "moderate"},
    "declining_query": {"label": "Query losing clicks", "needs": "gsc_two_windows", "difficulty": "moderate"},
    "cannibalization": {"label": "Several pages compete for one query", "needs": "gsc", "difficulty": "hard"},
    "query_not_targeted": {"label": "Page ranks for a query its title and H1 do not mention", "needs": "gsc+crawl", "difficulty": "easy"},
    "title": {"label": "Title tag problem", "needs": "crawl", "difficulty": "easy"},
    "meta_description": {"label": "Meta description problem", "needs": "crawl", "difficulty": "easy"},
    "headings": {"label": "H1 / heading problem", "needs": "crawl", "difficulty": "easy"},
    "thin_content": {"label": "Thin content", "needs": "crawl", "difficulty": "moderate"},
    "internal_linking": {"label": "Weak or broken internal linking", "needs": "crawl", "difficulty": "moderate"},
    "structured_data": {"label": "Structured data missing or incomplete", "needs": "crawl", "difficulty": "moderate"},
    "images": {"label": "Image optimisation", "needs": "crawl", "difficulty": "easy"},
    "page_speed": {"label": "Slow page or server", "needs": "crawl", "difficulty": "hard"},
    "indexability_risk": {"label": "Page with search visibility is not indexable", "needs": "crawl", "difficulty": "moderate"},
}
RULE_TYPE = {
    "title_missing": "title", "title_too_long": "title", "title_too_short": "title", "title_duplicate": "title", "title_multiple": "title",
    "description_missing": "meta_description", "description_too_long": "meta_description", "description_too_short": "meta_description",
    "description_duplicate": "meta_description", "description_multiple": "meta_description",
    "h1_missing": "headings", "h1_multiple": "headings", "h1_duplicate": "headings",
    "thin_content": "thin_content",
    "orphan_page": "internal_linking", "single_inlink": "internal_linking", "broken_internal_link": "internal_linking",
    "schema_none": "structured_data", "schema_missing_required": "structured_data", "schema_invalid_json": "structured_data",
    "img_alt_missing": "images", "img_large": "images", "img_legacy_format": "images", "img_no_dimensions": "images",
    "slow_response": "page_speed", "render_blocking": "page_speed", "html_too_large": "page_speed",
    "noindex": "indexability_risk", "canonicalised": "indexability_risk", "blocked_by_robots": "indexability_risk",
    "canonical_broken": "indexability_risk",
}
IMPACT_OF_SEVERITY = {"critical": "high", "high": "high", "medium": "medium", "low": "low"}
SITEWIDE_RULES = ("slow_response", "render_blocking", "img_legacy_format", "img_no_dimensions", "html_too_large")
SITEWIDE_SHARE = 0.3
IMPACT_BASE = {"high": 70, "medium": 45, "low": 20}
CONF_ADJ = {"high": 5, "medium": 0, "low": -10}


def norm_url(u: str | None) -> str:
    if not u:
        return ""
    p = urlsplit(u.strip())
    path = p.path or "/"
    if len(path) > 1:
        path = path.rstrip("/")
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), path, p.query, ""))


def fingerprint(type_: str, url: str | None, query: str | None) -> str:
    return hashlib.sha1(f"{type_}|{norm_url(url)}|{(query or '').strip().lower()}".encode()).hexdigest()


def priority_score(impact: str, confidence: str, impressions: float = 0) -> int:
    traffic = min(25.0, math.log2(impressions + 1) * 2.5) if impressions else 0.0
    return max(0, min(100, round(IMPACT_BASE[impact] + traffic + CONF_ADJ[confidence])))


@dataclass
class Found:
    type: str
    url: str | None
    query: str | None
    title: str
    summary: str
    evidence: list[dict]
    sources: list[str]
    impact: str
    impact_basis: str
    confidence: str
    confidence_reason: str
    impressions: float = 0.0
    high_impact: bool = False
    difficulty: str | None = None
    extra: dict = field(default_factory=dict)


def _ev(label: str, value, source: str, kind: str = "measured") -> dict:
    return {"label": label, "value": value, "source": source, "kind": kind}


def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


# ----------------------------------------------------------------------------- data loading
def _gsc_windows(db: Session, site_id: int) -> dict:
    lo, hi = db.execute(select(func.min(GscRow.day), func.max(GscRow.day))
                        .where(GscRow.site_id == site_id, GscRow.dataset == "query_page")).one()
    if hi is None:
        return {"available": False, "reason": "No dated Search Console data is stored for this site (connect and sync Search Console)."}
    cur_s = hi - timedelta(days=WINDOW_DAYS - 1)
    out = {"available": True, "first_day": lo, "last_day": hi, "cur": (max(cur_s, lo), hi)}
    prev_e = cur_s - timedelta(days=1)
    prev_s = prev_e - timedelta(days=WINDOW_DAYS - 1)
    out["two_windows"] = lo <= prev_s
    out["prev"] = (prev_s, prev_e) if out["two_windows"] else None
    return out


def _gsc_agg(db: Session, site_id: int, window: tuple[date, date], dims: tuple) -> dict:
    clicks, imps = func.sum(GscRow.clicks), func.sum(GscRow.impressions)
    pos = func.sum(GscRow.position * GscRow.impressions) / func.nullif(func.sum(GscRow.impressions), 0)
    rows = db.execute(select(*dims, clicks, imps, pos)
                      .where(GscRow.site_id == site_id, GscRow.dataset == "query_page", GscRow.day.between(*window),
                             *[d.isnot(None) for d in dims])
                      .group_by(*dims)).all()
    out = {}
    for r in rows:
        key = tuple(r[: len(dims)])
        c, i, p = r[len(dims):]
        out[key if len(dims) > 1 else key[0]] = {"clicks": round(c or 0), "impressions": round(i or 0),
                                                 "ctr": (c or 0) / i if i else 0.0, "position": round(p, 1) if p is not None else None}
    return out


def _covers(haystack: str, query: str) -> bool:
    want = {stem(t) for t in content_tokens(query)}
    have = {stem(t) for t in tokens(haystack or "")}
    return bool(want) and want <= have


# ----------------------------------------------------------------------------- detection
def detect(db: Session, site: Site) -> dict:
    """Return {"found": [Found], "evaluated": set(types), "not_evaluated": {type: reason}, "sources": {...}}."""
    crawl = db.scalar(select(Crawl).where(Crawl.site_id == site.id, Crawl.competitor_id.is_(None), Crawl.status == "completed")
                      .order_by(Crawl.id.desc()))
    gsc = _gsc_windows(db, site.id)
    found: list[Found] = []
    evaluated: set[str] = set()
    not_eval: dict[str, str] = {}
    sources: dict = {"crawl": None, "gsc": None, "pagespeed": 0}

    pages: dict[str, Page] = {}
    issues_by_url: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    crawl_src = ""
    if crawl is not None:
        crawl_src = f"Crawl #{crawl.id} ({crawl.finished_at or crawl.created_at:%Y-%m-%d})"
        sources["crawl"] = {"id": crawl.id, "finished_at": (crawl.finished_at or crawl.created_at).isoformat(), "score": crawl.score}
        for p in db.scalars(select(Page).where(Page.crawl_id == crawl.id, Page.is_html.is_(True))):
            pages[norm_url(p.url)] = p
        for rule_id, url, details in db.execute(select(Issue.rule_id, Issue.url, Issue.details).where(Issue.crawl_id == crawl.id)):
            if rule_id in RULE_TYPE and rule_id not in UNVERIFIED:
                issues_by_url[norm_url(url)][rule_id].append(details or {})
    else:
        for t, spec in TYPES.items():
            if "crawl" in spec["needs"]:
                not_eval[t] = "No completed crawl of this site yet."

    # page-level GSC figures for the current window (also used to weight crawl findings)
    page_gsc: dict[str, dict] = {}
    gsc_src = ""
    if gsc["available"]:
        cs, ce = gsc["cur"]
        gsc_src = f"Search Console {cs:%Y-%m-%d} to {ce:%Y-%m-%d}"
        sources["gsc"] = {"first_day": gsc["first_day"].isoformat(), "last_day": gsc["last_day"].isoformat(),
                          "window": [cs.isoformat(), ce.isoformat()], "two_windows": gsc["two_windows"]}
        for k, v in _gsc_agg(db, site.id, gsc["cur"], (GscRow.page,)).items():
            page_gsc[norm_url(k)] = v
    else:
        for t, spec in TYPES.items():
            if "gsc" in spec["needs"]:
                not_eval[t] = gsc["reason"]

    if gsc["available"]:
        found += _gsc_types(db, site, gsc, gsc_src, pages, crawl_src, evaluated, not_eval)
    if crawl is not None:
        found += _crawl_types(db, site, crawl, pages, issues_by_url, page_gsc, crawl_src, gsc_src, evaluated)
        sources["pagespeed"] = len(_pagespeed_latest(db, site.id))
    return {"found": found, "evaluated": evaluated, "not_evaluated": not_eval, "sources": sources}


def _gsc_types(db, site, gsc, src, pages, crawl_src, evaluated, not_eval) -> list[Found]:
    out: list[Found] = []
    qp = _gsc_agg(db, site.id, gsc["cur"], (GscRow.query, GscRow.page))
    evaluated.update({"striking_distance", "low_ctr", "impressions_no_clicks", "cannibalization"})

    # best page per query (most impressions) for striking distance / low CTR
    by_query: dict[str, list] = defaultdict(list)
    for (q, p), m in qp.items():
        by_query[q].append((p, m))
    for q, plist in by_query.items():
        p, m = max(plist, key=lambda x: x[1]["impressions"])
        pos, imps, clicks = m["position"], m["impressions"], m["clicks"]
        if pos is None:
            continue
        base_ev = [_ev("Query", q, src), _ev("Page", p, src), _ev("Impressions (28 days)", imps, src), _ev("Clicks (28 days)", clicks, src),
                   _ev("Average position", pos, src), _ev("CTR", _pct(m["ctr"]), src)]
        if 4 <= pos <= 20 and imps >= 30:
            target = 3
            extra = max(0.0, imps * expected_ctr(target) - clicks)
            impact = "high" if extra >= 20 else "medium" if extra >= 5 else "low"
            conf = "medium" if imps >= 100 else "low"
            out.append(Found("striking_distance", p, q, f"“{q}” ranks at position {pos}", f"The page averages position {pos} for this query with {imps} impressions in 28 days.",
                             base_ev + [_ev("Extra clicks per 28 days if it reached position 3", round(extra), "generic CTR curve", "estimate")], ["gsc"],
                             impact, f"About {round(extra)} more clicks per 28 days if it reached position {target}, using a generic CTR curve (not this site's data).",
                             conf, "Based on one 28-day window; the CTR curve is an industry average." + (" Fewer than 100 impressions." if conf == "low" else ""), imps))
        elif pos <= 10 and imps >= 100 and m["ctr"] < expected_ctr(pos) * 0.5:
            exp = expected_ctr(pos)
            extra = max(0.0, imps * exp - clicks)
            impact = "high" if extra >= 20 else "medium" if extra >= 5 else "low"
            out.append(Found("low_ctr", p, q, f"Low CTR for “{q}” at position {pos}", f"CTR is {_pct(m['ctr'])}; a typical result at this position gets about {_pct(exp)}.",
                             base_ev + [_ev("Typical CTR at this position", _pct(exp), "generic CTR curve", "estimate")], ["gsc"],
                             impact, f"About {round(extra)} more clicks per 28 days at a typical CTR for the position (generic curve).",
                             "medium", "Measured CTR is clear; the comparison CTR is an industry average and rich results can lower CTR.", imps))

    for p, m in _gsc_agg(db, site.id, gsc["cur"], (GscRow.page,)).items():
        if m["impressions"] >= 200 and m["clicks"] == 0:
            out.append(Found("impressions_no_clicks", p, None, f"{m['impressions']} impressions, no clicks", "The page appears in search results but nobody clicked it in 28 days.",
                             [_ev("Page", p, src), _ev("Impressions (28 days)", m["impressions"], src), _ev("Clicks (28 days)", 0, src), _ev("Average position", m["position"], src)],
                             ["gsc"], "medium" if m["impressions"] >= 1000 else "low",
                             "Any click is an improvement; the size depends on position and the snippet.", "medium" if (m["position"] or 99) <= 20 else "low",
                             "Measured. If the average position is beyond 20, the snippet is rarely seen and wording changes help little.", m["impressions"]))

    for q, plist in by_query.items():
        total = sum(m["impressions"] for _p, m in plist)
        strong = sorted([(p, m) for p, m in plist if total and m["impressions"] / total >= 0.2], key=lambda x: -x[1]["impressions"])
        if len(strong) >= 2 and total >= 50:
            ev = [_ev("Query", q, src), _ev("Impressions (28 days, all pages)", total, src)]
            ev += [_ev(f"Page {i + 1}", f"{p} — {m['impressions']} impressions, position {m['position']}", src) for i, (p, m) in enumerate(strong[:4])]
            out.append(Found("cannibalization", strong[0][0], q, f"{len(strong)} pages compete for “{q}”", "Search Console shows impressions for this query split between several pages.",
                             ev, ["gsc"], "medium" if total >= 300 else "low",
                             "Consolidating signals can help one page rank; the effect is not measurable in advance.",
                             "low" if all((m["position"] or 99) <= 3 for _p, m in strong) else "medium",
                             ("All competing pages already rank in the top 3 (common for brand queries), so this may not be a problem."
                              if all((m["position"] or 99) <= 3 for _p, m in strong) else
                              "Measured split; whether it hurts depends on intent, so review before changing anything."), total, high_impact=True,
                             extra={"pages": [p for p, _m in strong]}))

    if gsc["two_windows"]:
        evaluated.update({"declining_page", "declining_query"})
        site_now = sum(m["clicks"] for m in _gsc_agg(db, site.id, gsc["cur"], (GscRow.page,)).values())
        site_before = sum(m["clicks"] for m in _gsc_agg(db, site.id, gsc["prev"], (GscRow.page,)).values())
        site_change = (site_now - site_before) / site_before if site_before else None
        cur_lbl = f"{gsc['cur'][0]:%Y-%m-%d} to {gsc['cur'][1]:%Y-%m-%d}"
        prev_lbl = f"{gsc['prev'][0]:%Y-%m-%d} to {gsc['prev'][1]:%Y-%m-%d}"
        for dim, type_ in ((GscRow.page, "declining_page"), (GscRow.query, "declining_query")):
            now = _gsc_agg(db, site.id, gsc["cur"], (dim,))
            before = _gsc_agg(db, site.id, gsc["prev"], (dim,))
            for k, b in before.items():
                n = now.get(k, {"clicks": 0, "impressions": 0, "position": None, "ctr": 0.0})
                drop = b["clicks"] - n["clicks"]
                if b["clicks"] < 10 or drop < 5 or drop / b["clicks"] < 0.3:
                    continue
                change = -drop / b["clicks"]
                tracks_site = site_change is not None and site_change <= change * 0.6  # the whole site fell by a comparable share
                ev = [_ev("Clicks, previous 28 days", b["clicks"], f"Search Console {prev_lbl}"), _ev("Clicks, last 28 days", n["clicks"], f"Search Console {cur_lbl}"),
                      _ev("Change", _pct(change), "computed"), _ev("Position before / now", f"{b['position']} / {n['position']}", "Search Console"),
                      _ev("Impressions before / now", f"{b['impressions']} / {n['impressions']}", "Search Console")]
                if site_change is not None:
                    ev.append(_ev("Whole-site clicks change, same periods", _pct(site_change), "computed"))
                url = k if type_ == "declining_page" else max(((p, m) for (q, p), m in qp.items() if q == k), key=lambda x: x[1]["impressions"], default=(None, None))[0]
                out.append(Found(type_, url, None if type_ == "declining_page" else k,
                                 f"Clicks fell {_pct(-change)} for {'this page' if type_ == 'declining_page' else '“' + k + '”'}",
                                 "Comparing the last 28 days with the 28 days before.", ev, ["gsc"], "high" if drop >= 30 else "medium",
                                 f"{drop} clicks per 28 days were lost; recovering part of them is the upside.",
                                 "low" if tracks_site else "medium",
                                 "The whole site fell by a similar share, so this may be seasonal or site-wide rather than page-specific." if tracks_site
                                 else "Two consecutive 28-day windows; seasonality and algorithm updates are not controlled for.", b["impressions"]))
    else:
        for t in ("declining_page", "declining_query"):
            not_eval[t] = f"Needs {2 * WINDOW_DAYS} days of Search Console data; stored data starts {gsc['first_day']:%Y-%m-%d}."

    if pages:
        evaluated.add("query_not_targeted")
        for (q, p), m in qp.items():
            page = pages.get(norm_url(p))
            if page is None or m["impressions"] < 50 or len(content_tokens(q)) < 2:
                continue
            if _covers(f"{page.title or ''} {page.h1 or ''}", q):
                continue
            in_body = _covers(page.text or "", q)
            out.append(Found("query_not_targeted", p, q, f"Title and H1 do not mention “{q}”",
                             f"The page earns {m['impressions']} impressions for this query but neither the title nor the H1 contains its words.",
                             [_ev("Query", q, src), _ev("Impressions (28 days)", m["impressions"], src), _ev("Average position", m["position"], src),
                              _ev("Current title", page.title or "(none)", crawl_src), _ev("Current H1", page.h1 or "(none)", crawl_src),
                              _ev("Query words found in body text", "yes" if in_body else "no", crawl_src)], ["gsc", "crawl"],
                             "medium" if m["impressions"] >= 200 else "low", "Aligning the title/H1 with a query the page already earns can raise relevance and CTR; not quantifiable in advance.",
                             "medium" if in_body else "low", "Measured impressions; word matching uses stems and may miss synonyms.", m["impressions"]))
    else:
        not_eval["query_not_targeted"] = "Needs a completed crawl to read titles and H1s."
    return out


def _pagespeed_latest(db: Session, site_id: int) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in db.scalars(select(PageSpeedResult).where(PageSpeedResult.site_id == site_id).order_by(PageSpeedResult.created_at)):
        out[norm_url(r.url) + "|" + r.strategy] = {"url": r.url, "strategy": r.strategy, "data": r.data or {}, "at": r.created_at}
    return out


def _crawl_types(db, site, crawl, pages, issues_by_url, page_gsc, src, gsc_src, evaluated) -> list[Found]:
    evaluated.update({t for t, s in TYPES.items() if s["needs"] == "crawl"})
    out: list[Found] = []
    grouped: dict[tuple[str, str], dict[str, list]] = defaultdict(dict)
    for u, rules in issues_by_url.items():
        for rule_id, det in rules.items():
            grouped[(u, RULE_TYPE[rule_id])][rule_id] = det

    # Template-level findings: a technical rule that fires on a large share of pages is one site-wide fix (theme, server or
    # plugin), so it becomes one opportunity instead of one per page.
    sitewide: set[str] = set()
    n_pages = sum(1 for p in pages.values() if p.status_code == 200)
    if n_pages >= 10:
        for rule_id in SITEWIDE_RULES:
            hit = [u for u, rules in issues_by_url.items() if rule_id in rules and u in pages and pages[u].status_code == 200]
            if len(hit) / n_pages < SITEWIDE_SHARE:
                continue
            sitewide.add(rule_id)
            rule = RULES[rule_id]
            type_ = RULE_TYPE[rule_id]
            ev = [_ev("Pages affected", len(hit), src), _ev("HTML pages crawled (status 200)", n_pages, src),
                  _ev("Examples", ", ".join(pages[u].url for u in hit[:3]), src)]
            if rule_id == "slow_response":
                times = sorted(pages[u].response_ms for u in hit)
                ev.append(_ev("Median response time of affected pages (ms)", times[len(times) // 2], src))
                ev.append(_ev("Note", "Timings from one crawl; confirm with repeated measurements before acting.", src, "estimate"))
            out.append(Found(type_, site.url, None, f"{rule.title} on {len(hit)} of {n_pages} pages",
                             f"{rule.description} It affects most pages, which points to the theme, a plugin or the server rather than single pages.",
                             ev, ["crawl"], IMPACT_OF_SEVERITY[rule.severity] if rule.severity != "low" else "medium",
                             f"One fix applies to {len(hit)} pages; rule severity {rule.severity}.", "medium",
                             "Measured by one crawl; the shared cause is inferred from how many pages are affected.",
                             sum(m["impressions"] for m in page_gsc.values()), difficulty="hard" if type_ == "page_speed" else "moderate",
                             extra={"rule_id": rule_id, "pages": [pages[u].url for u in hit]}))

    for (u, type_), rules in grouped.items():
        rules = {r: d for r, d in rules.items() if r not in sitewide}
        if not rules:
            continue
        page = pages.get(u)
        if page is None or page.status_code != 200:
            continue
        g = page_gsc.get(u)
        imps = g["impressions"] if g else 0
        rule_names = [RULES[r].title for r in rules]
        ev = [_ev("Page", page.url, src)] + [_ev("Audit finding", RULES[r].title, src) for r in rules]
        if g:
            ev += [_ev("Impressions (28 days)", g["impressions"], gsc_src), _ev("Clicks (28 days)", g["clicks"], gsc_src)]
        if type_ == "title":
            ev.append(_ev("Current title", f"{page.title or '(none)'} ({len(page.title or '')} characters)", src))
        elif type_ == "meta_description":
            ev.append(_ev("Current meta description", f"{page.meta_description or '(none)'} ({len(page.meta_description or '')} characters)", src))
        elif type_ == "headings":
            ev.append(_ev("Current H1", page.h1 or "(none)", src))
        elif type_ == "thin_content":
            ev.append(_ev("Word count", page.word_count, src))
        elif type_ == "internal_linking":
            ev.append(_ev("Internal links pointing here", page.inlinks, src))
            if "broken_internal_link" in rules:
                ev.append(_ev("Broken internal links on this page", sum(len(d) for r, d in rules.items() if r == "broken_internal_link"), src))
        elif type_ == "page_speed":
            ev.append(_ev("Response time (ms)", page.response_ms, src))
        sev = max((RULES[r].severity for r in rules), key=lambda s: ("low", "medium", "high", "critical").index(s))
        high_impact = type_ == "indexability_risk"
        if high_impact:
            # only an opportunity when the page has search visibility or is listed in the sitemap: noindex may be deliberate
            if not g and not page.in_sitemap:
                continue
            if page.in_sitemap:
                ev.append(_ev("Listed in the XML sitemap", "yes", src))
        impact = IMPACT_OF_SEVERITY[sev]
        if impact == "medium" and imps >= 500:  # traffic raises a medium finding by one level, never a low one
            impact = "high"
        conf = "high" if type_ in ("title", "meta_description", "headings", "images", "structured_data") else "medium"
        out.append(Found(type_, page.url, None, f"{TYPES[type_]['label']}: {', '.join(rule_names)[:200]}",
                         RULES[next(iter(rules))].description, ev, ["crawl"] + (["gsc"] if g else []), impact,
                         f"Rule severity {sev}" + (f"; the page had {imps} impressions in 28 days" if g else "; no Search Console impressions recorded for this page") + ".",
                         conf, "Measured by the crawler." + (" Indexing changes need a person to confirm the page should be indexed." if high_impact else ""),
                         imps, high_impact=high_impact))

    # weak internal linking for pages that already earn impressions near page one
    for u, g in page_gsc.items():
        page = pages.get(u)
        if page is None or page.status_code != 200 or page.inlinks > 2 or (u, "internal_linking") in grouped:
            continue
        if g["position"] is not None and 4 <= g["position"] <= 20 and g["impressions"] >= 50:
            out.append(Found("internal_linking", page.url, None, f"Only {page.inlinks} internal link(s) to a page ranking at {g['position']}",
                             "The page is close to page one but few internal links point to it.",
                             [_ev("Page", page.url, src), _ev("Internal links pointing here", page.inlinks, src),
                              _ev("Average position", g["position"], gsc_src), _ev("Impressions (28 days)", g["impressions"], gsc_src)],
                             ["crawl", "gsc"], "medium", "More internal links can help a page near page one; the effect is not measurable in advance.", "medium",
                             "Inlink count is measured in this crawl only (links from other sites are not included).", g["impressions"]))

    # thin content on pages with impressions even if the rule's threshold was not reached
    for u, g in page_gsc.items():
        page = pages.get(u)
        if page is None or page.status_code != 200 or not page.indexable or (u, "thin_content") in grouped:
            continue
        if page.word_count < 300 and g["impressions"] >= 50:
            out.append(Found("thin_content", page.url, None, f"Only {page.word_count} words on a page with {g['impressions']} impressions",
                             "The page earns impressions but has little text to match searches.",
                             [_ev("Page", page.url, src), _ev("Word count", page.word_count, src), _ev("Impressions (28 days)", g["impressions"], gsc_src)],
                             ["crawl", "gsc"], "medium", "Adding useful content can widen the queries a page matches; not quantifiable in advance.", "low",
                             "Word count includes navigation text; short pages can be fine for their purpose.", g["impressions"]))

    # PageSpeed lab/field results where they exist
    for r in _pagespeed_latest(db, site.id).values():
        data = r["data"]
        perf = (data.get("scores") or {}).get("performance")
        lcp_m = (data.get("lab") or {}).get("LCP") if isinstance(data.get("lab"), dict) else None
        lcp = lcp_m.get("display") or f"{lcp_m.get('value')} ms" if isinstance(lcp_m, dict) else None
        if perf is not None and perf < 50:
            u = norm_url(r["url"])
            imps = page_gsc.get(u, {}).get("impressions", 0)
            out.append(Found("page_speed", r["url"], None, f"PageSpeed performance score {perf} ({r['strategy']})",
                             "Lighthouse measured a poor performance score for this page.",
                             [_ev("Performance score", perf, f"PageSpeed {r['strategy']} {r['at']:%Y-%m-%d}"), _ev("LCP", lcp if lcp is not None else "Not available", "PageSpeed")],
                             ["pagespeed"], "medium", "Faster pages tend to keep more visitors; the search effect is usually small.", "medium",
                             "One Lighthouse lab run; lab results vary between runs.", imps, extra={"strategy": r["strategy"]}))
    return out


# ----------------------------------------------------------------------------- persistence
def sync(db: Session, site: Site, user_id: int | None) -> dict:
    result = detect(db, site)
    now = utcnow()
    existing = {o.fingerprint: o for o in db.scalars(select(OptOpportunity).where(OptOpportunity.site_id == site.id))}
    seen: set[str] = set()
    counts = {"new": 0, "updated": 0, "reopened": 0, "resolved": 0}
    crawl_id = (result["sources"]["crawl"] or {}).get("id")
    for f in result["found"]:
        fp = fingerprint(f.type, f.url, f.query or (f"sitewide:{f.extra['rule_id']}" if "rule_id" in f.extra else None))
        if fp in seen:
            continue
        seen.add(fp)
        fields = dict(type=f.type, url=f.url, query=f.query, title=f.title[:300], summary=f.summary, evidence=f.evidence, data_sources=f.sources,
                      priority=priority_score(f.impact, f.confidence, f.impressions), difficulty=f.difficulty or TYPES[f.type]["difficulty"],
                      impact=f.impact, impact_basis=f.impact_basis, confidence=f.confidence, confidence_reason=f.confidence_reason,
                      high_impact_change=f.high_impact, crawl_id=crawl_id, last_seen_at=now)
        opp = existing.get(fp)
        if opp is None:
            opp = OptOpportunity(site_id=site.id, fingerprint=fp, status="open", first_seen_at=now, **fields)
            db.add(opp)
            db.flush()
            workflow.log(db, site.id, "opportunity", opp.id, "detected", user_id, None, "open")
            counts["new"] += 1
            continue
        evidence_changed = opp.evidence != f.evidence
        for k, v in fields.items():
            setattr(opp, k, v)
        if evidence_changed:
            opp.ai_explanation, opp.ai_provider = None, None  # an explanation of old figures would be misleading
        if opp.status == "resolved":
            opp.status, opp.resolved_at = "open", None
            workflow.log(db, site.id, "opportunity", opp.id, "redetected", user_id, "resolved", "open")
            counts["reopened"] += 1
        else:
            counts["updated"] += 1
    for fp, opp in existing.items():
        if fp in seen or opp.status != "open" or opp.type not in result["evaluated"]:
            continue
        opp.status, opp.resolved_at = "resolved", now
        workflow.log(db, site.id, "opportunity", opp.id, "no_longer_detected", user_id, "open", "resolved",
                     "Not found in the latest analysis of the same data sources.")
        counts["resolved"] += 1
    db.flush()
    return {**counts, "found": len(seen), "sources": result["sources"],
            "evaluated": sorted(result["evaluated"]), "not_evaluated": result["not_evaluated"]}


def opp_out(o: OptOpportunity) -> dict:
    return {"id": o.id, "type": o.type, "type_label": TYPES.get(o.type, {}).get("label", o.type), "url": o.url, "query": o.query,
            "title": o.title, "summary": o.summary, "evidence": o.evidence, "data_sources": o.data_sources, "priority": o.priority,
            "difficulty": o.difficulty, "impact": o.impact, "impact_basis": o.impact_basis, "confidence": o.confidence,
            "confidence_reason": o.confidence_reason, "high_impact_change": o.high_impact_change, "status": o.status,
            "ai_explanation": o.ai_explanation, "ai_provider": o.ai_provider, "crawl_id": o.crawl_id,
            "first_seen_at": o.first_seen_at.isoformat(), "last_seen_at": o.last_seen_at.isoformat(),
            "resolved_at": o.resolved_at.isoformat() if o.resolved_at else None}
