"""Crawl scope as shown to people: what a crawl covered, and whether two crawls covered the same thing.

Read-only. Everything comes from data the crawler already stores: ``crawl.start_url``, ``crawl.config``, ``crawl.stats["scope"]``
(own crawls made since scope detection) and the Site Health coverage counts. Crawls made before scope detection have no
``stats["scope"]``; they crawled the whole host, including a www twin and the sitemaps listed in the host's robots.txt, and are
labelled as such. Nothing here changes stored scores or issues: a scope difference only stops two crawls' numbers from being
presented as an SEO improvement or decline.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from ..crawler.urls import Scope, scope_prefix, strip_www

LEGACY_NOTE = ("Crawled before scope detection: the whole host was crawled, including www/non-www copies and every sitemap listed "
               "in the host's robots.txt.")
CHANGE_NOTE = ("Crawl scope changed between these audits, so score and issue differences mostly reflect what was crawled, "
               "not SEO improvements or declines.")
ROUTE_LABELS = {"links": "Links", "canonicals": "Canonical tags", "redirects": "Redirects", "hreflang": "Hreflang", "sitemap": "Sitemaps"}


def _settings(crawl) -> dict:
    cfg = getattr(crawl, "config", None) or {}
    return {"include_subdomains": bool(cfg.get("include_subdomains")), "respect_robots": cfg.get("respect_robots", True),
            "use_sitemaps": cfg.get("use_sitemaps", True), "max_urls": cfg.get("max_urls"),
            "include_patterns": list(cfg.get("include_patterns") or []), "exclude_patterns": list(cfg.get("exclude_patterns") or [])}


def scope_of(crawl) -> dict | None:
    """Scope summary of an own crawl (None for competitor crawls, whose screens are unchanged). Counts that were not recorded
    are None ('Not available'), never 0."""
    if crawl is None or getattr(crawl, "competitor_id", None) is not None or not getattr(crawl, "start_url", None):
        return None  # competitor crawls, and records without a start address (nothing to describe)
    st = getattr(crawl, "stats", None) or {}
    sc = st.get("scope") if isinstance(st.get("scope"), dict) else None
    p = urlsplit(crawl.start_url or "")
    sh = st.get("site_health") or {}
    cov = ((sh.get("current") or sh.get("original") or {}).get("coverage")) or {}
    out: dict[str, Any] = {"configured_url": crawl.start_url, "scheme": p.scheme or None, "hostname": p.hostname, "port": p.port,
                           "settings": _settings(crawl), "limit_reached": bool(st.get("limit_reached") or cov.get("limit_reached"))}
    discovered = cov.get("discovered", st.get("total_urls"))
    blocked = cov.get("blocked")
    if sc:
        dups = sc.get("duplicate_variants") or {}
        dup_skipped = sum(1 + int(v.get("skipped") or 0) for v in dups.values())
        oos = {k: int(v) for k, v in (sc.get("out_of_scope") or {}).items()}
        prefix = sc.get("prefix") or "/"
        out.update({
            "detected": True, "mode": "directory" if sc.get("path_scoped") else "host", "directory": prefix,
            "canonical_origin": sc.get("canonical_origin"), "duplicate_hosts": sorted(dups),
            "start_redirect_outside": sc.get("start_redirect_outside"),
            "sitemap_urls_outside_project": sc.get("sitemap_urls_outside_project"),
            "description": (f"Only URLs under {prefix} on {strip_www(p.hostname or '')} (and its www twin)" if sc.get("path_scoped")
                            else f"Every URL on {strip_www(p.hostname or '')} (and its www twin)")
                           + (", plus its subdomains" if out["settings"]["include_subdomains"] else ""),
            "counts": {"discovered": discovered, "crawled": getattr(crawl, "pages_crawled", None),
                       "excluded": (blocked or 0) + dup_skipped if blocked is not None else (dup_skipped or None),
                       "excluded_robots": blocked, "excluded_duplicates": dup_skipped,
                       "out_of_scope": sum(oos.values()), "out_of_scope_by_route": oos},
            "out_of_scope_examples": sc.get("out_of_scope_examples") or {},
            "note": None})
    else:
        out.update({
            "detected": False, "mode": "legacy", "directory": None, "canonical_origin": None, "duplicate_hosts": [],
            "start_redirect_outside": None, "sitemap_urls_outside_project": None,
            "description": f"Whole host {strip_www(p.hostname or '')} (crawled before scope detection)",
            "counts": {"discovered": discovered, "crawled": getattr(crawl, "pages_crawled", None), "excluded": blocked, "excluded_robots": blocked,
                       "excluded_duplicates": None, "out_of_scope": None, "out_of_scope_by_route": {}},
            "out_of_scope_examples": {}, "note": LEGACY_NOTE})
    return out


def _key(s: dict) -> tuple:
    return (strip_www((s.get("hostname") or "").lower()), s.get("port"), s["settings"]["include_subdomains"])


def compare_scopes(before: dict | None, after: dict | None) -> dict:
    """{changed, reasons, note}. ``changed`` means the two crawls did not cover the same set of URLs because of scope rules."""
    if not before or not after:
        return {"changed": False, "reasons": [], "note": None}
    reasons: list[str] = []
    if before.get("hostname") and after.get("hostname") and _key(before) != _key(after):  # an address without a host says nothing
        reasons.append(f"Project address or subdomain setting changed ({before['configured_url']} → {after['configured_url']}).")
    if before["detected"] and after["detected"]:
        if before["directory"] != after["directory"]:
            reasons.append(f"Crawled directory changed ({before['directory']} → {after['directory']}).")
        if before.get("canonical_origin") != after.get("canonical_origin"):
            reasons.append(f"Preferred address changed ({before.get('canonical_origin')} → {after.get('canonical_origin')}).")
    elif before["detected"] != after["detected"]:
        new = after if after["detected"] else before
        if new["mode"] == "directory":
            reasons.append(f"The crawl is now limited to the project directory {new['directory']}; the earlier crawl covered the whole host.")
        if new["duplicate_hosts"]:
            reasons.append(f"Duplicate copies of the site ({', '.join(new['duplicate_hosts'])}) are no longer crawled as separate pages.")
        if new["counts"]["out_of_scope"]:
            reasons.append(f"{new['counts']['out_of_scope']} out-of-scope URL reference(s) were recorded but not crawled.")
        if new.get("sitemap_urls_outside_project"):
            reasons.append(f"{new['sitemap_urls_outside_project']} sitemap URL(s) outside the project were not crawled.")
        if new.get("start_redirect_outside"):
            reasons.append("The project address redirects outside the project; the crawl was not widened to follow it.")
        if not after["detected"]:
            reasons = [f"The later crawl was made without scope detection. {r}" for r in reasons]
    return {"changed": bool(reasons), "reasons": reasons, "note": CHANGE_NOTE if reasons else None}


def difference(before, after) -> dict:
    return compare_scopes(scope_of(before), scope_of(after))


def annotate(crawls: list) -> dict[int, dict]:
    """crawl id -> {scope_corrected, reasons, previous_id} for own crawls, oldest first. A crawl is 'Scope corrected' when its scope
    differs from the previous completed own crawl of the same site."""
    out, prev = {}, None
    for c in sorted(crawls, key=lambda c: c.id):
        if c.competitor_id is not None:
            continue
        d = difference(prev, c) if prev is not None and c.status == "completed" else {"changed": False, "reasons": []}
        out[c.id] = {"scope_corrected": d["changed"], "scope_correction_reasons": d["reasons"], "compared_with": prev.id if prev else None}
        if c.status == "completed":
            prev = c
    return out


def in_scope(crawl, url: str) -> bool | None:
    """Would ``url`` be crawled under this crawl's scope? None for crawls without recorded scope."""
    s = scope_of(crawl)
    if not s or not s["detected"]:
        return None
    sc = Scope(crawl.start_url, s["settings"]["include_subdomains"])
    if s["directory"] and s["directory"] != scope_prefix(urlsplit(crawl.start_url).path):
        sc.narrow(s["directory"])
    return sc.contains(url)
