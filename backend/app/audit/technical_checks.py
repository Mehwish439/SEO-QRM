"""Stage 5 deterministic technical checks, run at the end of the site-wide analysis (audit/analysis.py).

Every rule produced here is in rules.STAGE5_RULES: listed as a finding, never scored. Checks only use what
this crawl stored (pages, links, page data, sitemap report); nothing is fetched and nothing is estimated.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import urlsplit

from sqlalchemy import func, select

from ..crawler.urls import normalize_url
from ..models import GscRow, Link
from . import rendering as rnd
from .page_checks import robots_directives
from .schema_validator import conflicts, validate_microdata

# Page data keys the checks need (copied from Page.data during the analysis' JSON pass).
DATA_KEYS = ("x_robots_tag", "rel_next", "rel_prev", "jsonld", "microdata", "microdata_types", "rdfa_types", "hreflang",
             "rendered", "render_diff", "app_root_empty", "scripts")


def extract(data: dict | None) -> dict:
    d = data or {}
    out = {k: d.get(k) for k in DATA_KEYS if d.get(k) is not None}
    empty = [h.get("level") for h in d.get("headings") or [] if isinstance(h, dict) and not (h.get("text") or "").strip()]
    if empty:
        out["empty_headings"] = empty
    out["has_headings"] = any(isinstance(h, dict) and (h.get("text") or "").strip() for h in d.get("headings") or [])
    return out


def _host(url: str | None) -> str:
    try:
        return (urlsplit(url or "").hostname or "").lower()
    except ValueError:
        return ""


def run(db, crawl_id: int, ctx: SimpleNamespace, add: Callable[[str, object, dict], None]) -> dict:
    """ctx: pages, by_url, start_url, sitemap, limit_hit, page_data ({page_id: extract(data)}). Returns summary stats."""
    stats: dict = {}
    stats["crawlability"] = crawlability(db, crawl_id, ctx, add)
    stats["redirects"] = redirects(db, crawl_id, ctx, add)
    stats["architecture"] = architecture(db, crawl_id, ctx, add)
    stats["on_page"] = on_page(ctx, add)
    stats["structured_data"] = structured_data(ctx, add)
    stats["international"] = international(ctx, add)
    stats["rendering"] = rendering(ctx, add)
    return stats


# ----------------------------------------------------------------------------- A. crawlability and indexability
def crawlability(db, crawl_id: int, ctx: SimpleNamespace, add) -> dict:
    pages, by_url = ctx.pages, ctx.by_url
    by_id = {p.id: p for p in pages}
    counts = defaultdict(int)

    for p in pages:
        if not p.is_html or p.status_code != 200:
            continue
        data = ctx.page_data.get(p.id, {})
        x_robots = data.get("x_robots_tag")
        directives = robots_directives(getattr(p, "meta_robots", None), x_robots)
        canonical = p.canonical
        if "nofollow" in directives:
            add("meta_nofollow", p, {"meta_robots": getattr(p, "meta_robots", None), "x_robots_tag": x_robots})
            counts["meta_nofollow"] += 1
        if canonical and canonical != p.url:
            if "noindex" in directives:
                add("noindex_canonical_conflict", p, {"canonical": canonical, "meta_robots": getattr(p, "meta_robots", None),
                                                      "x_robots_tag": x_robots})
                counts["noindex_canonical_conflict"] += 1
            ch, ph = _host(canonical), _host(p.url)
            if ch and ph and ch != ph:
                add("canonical_other_host", p, {"canonical": canonical, "host": ch})
                counts["canonical_other_host"] += 1
            elif ch == ph and canonical not in by_url:
                add("canonical_not_crawled", p, {"canonical": canonical,
                                                 "reason": "beyond the page limit or outside the crawl scope" if ctx.limit_hit
                                                 else "outside the crawl scope, excluded, or not linked"})
                counts["canonical_not_crawled"] += 1

    # internal links that point at pages answering 200 but asking not to be indexed
    non_indexable = {p.url: p for p in pages if p.is_html and p.status_code == 200 and not p.redirect_to
                     and p.indexability_reason in ("noindex", "canonicalised")}
    hits: dict[int, list[dict]] = defaultdict(list)
    seen: set[tuple[int, str]] = set()
    if non_indexable:
        for src_id, target, anchor in db.execute(
            select(Link.source_page_id, Link.target_url, Link.anchor)
            .where(Link.crawl_id == crawl_id, Link.is_internal.is_(True), Link.kind == "a").execution_options(yield_per=5000)
        ):
            t = non_indexable.get(target)
            src = by_id.get(src_id)
            if t is None or src is None or t.id == src_id or (src_id, target) in seen:
                continue
            if t.indexability_reason == "canonicalised" and t.canonical == src.url:
                continue  # e.g. a paginated or parameter copy linking back to its own canonical page
            seen.add((src_id, target))
            item = {"url": target, "reason": t.indexability_reason, "anchor": (anchor or "")[:120] or None}
            if t.indexability_reason == "canonicalised":
                item["canonical"] = t.canonical
            hits[src_id].append(item)
    for src_id, items in hits.items():
        src = by_id[src_id]
        if src.is_html and src.status_code == 200:
            add("link_to_non_indexable", src, {"count": len(items), "links": items[:20]})
    counts["link_to_non_indexable"] = len(hits)

    # sitemap URLs the crawl never reached. Skipped when the page limit was hit: then they are expected, not a finding.
    not_crawled = [u for u in (ctx.sitemap.urls or {}) if u not in by_url]
    counts["sitemap_urls_not_crawled"] = len(not_crawled)
    if not_crawled and not ctx.limit_hit:
        add("sitemap_url_not_crawled", None, {"count": len(not_crawled), "other_urls": not_crawled[:50]})
    return dict(counts)


# ----------------------------------------------------------------------------- B. HTTP status and redirects
PERMANENT = (301, 308)
TEMPORARY = (302, 303, 307)


def _strip_www(host: str) -> str:
    return host[4:] if host.startswith("www.") else host


def _origin(url: str | None) -> tuple[str, str]:
    try:
        p = urlsplit(url or "")
        return (p.scheme or "").lower(), (p.hostname or "").lower()
    except ValueError:
        return "", ""


def redirects(db, crawl_id: int, ctx: SimpleNamespace, add) -> dict:
    pages, by_url = ctx.pages, ctx.by_url
    origin = _origin(getattr(ctx, "origin_url", None) or ctx.start_url)
    site_host = _strip_www(origin[1])
    rows = getattr(ctx, "redirect_rows", None) or []
    by_status: dict[str, int] = defaultdict(int)
    counts = defaultdict(int)
    for p in pages:
        if p.redirect_to and p.status_code:
            by_status[str(p.status_code)] += 1
    for r in rows:
        p = by_url.get(r["url"])
        chain = [r["url"], *(r.get("chain") or [])]
        if p is None or r.get("outcome") == "loop":
            continue
        downgrade = next((i for i in range(1, len(chain)) if chain[i - 1].startswith("https://") and chain[i].startswith("http://")), None)
        if downgrade is not None:
            add("redirect_https_to_http", p, {"chain": chain[1:12], "insecure_hop": chain[downgrade]})
            counts["https_to_http"] += 1
        final_host = _strip_www(_origin(chain[-1])[1])
        if len(chain) > 1 and final_host and site_host and final_host != site_host:
            add("redirect_other_host", p, {"target": chain[-1], "host": final_host, "status": p.status_code})
            counts["to_other_host"] += 1

    # internal links written with another scheme or the www twin of the main origin
    hits: dict[int, list[dict]] = defaultdict(list)
    seen: set[tuple[int, str]] = set()
    by_id = {p.id: p for p in pages}
    if origin[0] and origin[1]:
        for src_id, target in db.execute(
            select(Link.source_page_id, Link.target_url)
            .where(Link.crawl_id == crawl_id, Link.is_internal.is_(True), Link.kind == "a").execution_options(yield_per=5000)
        ):
            t_origin = _origin(target)
            if not t_origin[1] or _strip_www(t_origin[1]) != site_host or t_origin == origin or (src_id, target) in seen:
                continue
            if t_origin[0] not in ("http", "https"):
                continue
            seen.add((src_id, target))
            hits[src_id].append({"url": target, "uses": f"{t_origin[0]}://{t_origin[1]}"})
    for src_id, items in hits.items():
        src = by_id.get(src_id)
        if src is not None and src.is_html and src.status_code == 200:
            add("link_wrong_origin", src, {"count": len(items), "links": items[:20], "main_origin": f"{origin[0]}://{origin[1]}"})
    counts["pages_linking_wrong_origin"] = len(hits)
    return {"by_status": dict(by_status), "permanent": sum(by_status.get(str(c), 0) for c in PERMANENT),
            "temporary": sum(by_status.get(str(c), 0) for c in TEMPORARY), **counts}


# ----------------------------------------------------------------------------- C. architecture and URL structure
WEAK_INLINKS = 2          # "few internal links": this many linking pages or fewer
IMPORTANT_SHARE = 0.25    # "most visible": the top quarter of crawled indexable pages by Search Console impressions
MIN_IMPRESSIONS = 50      # ...and at least this many impressions, so tiny numbers never make a page "important"
NOT_CRAWLED_MIN_IMPRESSIONS = 10
SEARCH_DAYS = 90


def search_visibility(db, site_id: int | None, days: int = SEARCH_DAYS) -> dict[str, dict]:
    """Search Console clicks and impressions per page URL for this project over the last ``days`` days of stored data.
    Empty when Search Console is not connected: importance is then unknown, never guessed."""
    if site_id is None:
        return {}
    out: dict[str, dict] = {}
    for dataset in ("page", "query_page"):
        hi = db.scalar(select(func.max(GscRow.day)).where(GscRow.site_id == site_id, GscRow.dataset == dataset))
        if hi is None:
            continue
        rows = db.execute(select(GscRow.page, func.sum(GscRow.clicks), func.sum(GscRow.impressions))
                          .where(GscRow.site_id == site_id, GscRow.dataset == dataset, GscRow.page.isnot(None),
                                 GscRow.day > hi - timedelta(days=days))
                          .group_by(GscRow.page)).all()
        for url, clicks, imps in rows:
            try:
                key = normalize_url(url) or url
            except Exception:  # noqa: BLE001 - a malformed URL in imported data is skipped, never fatal
                continue
            e = out.setdefault(key, {"clicks": 0.0, "impressions": 0.0, "until": hi.isoformat(), "days": days})
            e["clicks"] += clicks or 0
            e["impressions"] += imps or 0
        break  # the per-page dataset is exact; query_page is only a fallback (it omits anonymised queries)
    return out


def _path_key(url: str) -> tuple[str, str, str] | None:
    try:
        p = urlsplit(url)
    except ValueError:
        return None
    return _strip_www((p.hostname or "").lower()), (p.path or "/").rstrip("/").lower() or "/", p.query


def _slash_style(url: str) -> str | None:
    try:
        path = urlsplit(url).path or "/"
    except ValueError:
        return None
    last = path.rstrip("/").rsplit("/", 1)[-1]
    if path in ("", "/") or "." in last:
        return None  # the root and file-like paths (/feed.xml, /page.html) have no slash convention
    return "slash" if path.endswith("/") else "no_slash"


def architecture(db, crawl_id: int, ctx: SimpleNamespace, add) -> dict:
    pages = ctx.pages
    indexable = [p for p in pages if p.indexable and p.is_html and p.status_code == 200]
    counts: dict = {}

    # important pages (by Search Console evidence) with weak internal link support
    vis = search_visibility(db, getattr(ctx, "site_id", None)) if getattr(ctx, "own_site", True) else {}
    counts["search_console_pages"] = len(vis)
    if vis:
        ranked = sorted((vis[p.url]["impressions"], p) for p in indexable if p.url in vis)
        ranked = [(imp, p) for imp, p in ranked if imp >= MIN_IMPRESSIONS]
        cut = max(1, int(len(indexable) * IMPORTANT_SHARE))
        important = [p for _imp, p in sorted(ranked, key=lambda t: -t[0])[:cut]]
        weak = 0
        for p in important:
            if p.url != ctx.start_url and (p.inlinks or 0) <= WEAK_INLINKS:
                v = vis[p.url]
                add("important_page_weak_links", p, {"impressions": round(v["impressions"]), "clicks": round(v["clicks"]),
                                                     "inlinks": p.inlinks or 0, "period_days": v["days"], "data_until": v["until"],
                                                     "basis": f"top {int(IMPORTANT_SHARE * 100)}% of crawled indexable pages by impressions"})
                weak += 1
        counts["important_pages"], counts["important_weak"] = len(important), weak
        # pages people find in search that the crawl never reached
        if not ctx.limit_hit:
            origin = _origin(getattr(ctx, "origin_url", None) or ctx.start_url)
            site_host = _strip_www(origin[1])
            start_path = urlsplit(ctx.start_url).path or "/"
            prefix = start_path if start_path.endswith("/") else start_path.rsplit("/", 1)[0] + "/"
            known = set(ctx.by_url)
            missing = sorted(((u, v) for u, v in vis.items() if u not in known and v["impressions"] >= NOT_CRAWLED_MIN_IMPRESSIONS
                              and _strip_www(_origin(u)[1]) == site_host and (urlsplit(u).path or "/").startswith(prefix)),
                             key=lambda t: -t[1]["impressions"])
            counts["search_pages_not_crawled"] = len(missing)
            if missing:
                add("search_page_not_crawled", None, {"count": len(missing), "period_days": SEARCH_DAYS,
                                                      "links": [{"url": u, "impressions": round(v["impressions"]),
                                                                 "clicks": round(v["clicks"])} for u, v in missing[:50]]})

    # URLs that differ only by a trailing slash or letter case, both indexable
    groups: dict[tuple, list] = defaultdict(list)
    for p in indexable:
        k = _path_key(p.url)
        if k:
            groups[k].append(p)
    dup = 0
    for members in groups.values():
        if len(members) < 2:
            continue
        for p in members:
            others = [m.url for m in members if m.id != p.id]
            add("url_variant_duplicate", p, {"other_urls": others[:10]})
            dup += 1
    counts["url_variant_duplicates"] = dup

    # trailing-slash convention
    styles = defaultdict(list)
    for p in indexable:
        st = _slash_style(p.url)
        if st:
            styles[st].append(p.url)
    a, b = len(styles["slash"]), len(styles["no_slash"])
    counts["slash_style"] = {"slash": a, "no_slash": b}
    if a and b:
        minority, major = ("slash", "no_slash") if a < b else ("no_slash", "slash")
        m = len(styles[minority])
        if m >= 2 and m / (a + b) >= 0.1 and m != len(styles[major]):
            add("url_slash_inconsistent", None, {"main_style": "with trailing slash" if major == "slash" else "without trailing slash",
                                                 "count": m, "other_urls": sorted(styles[minority])[:20],
                                                 "pages_checked": a + b})
    return counts


# ----------------------------------------------------------------------------- D. on-page technical signals
def on_page(ctx: SimpleNamespace, add) -> dict:
    counts = defaultdict(int)
    for p in ctx.pages:
        if not p.is_html or p.status_code != 200:
            continue
        data = ctx.page_data.get(p.id, {})
        empty = data.get("empty_headings")
        if empty:
            add("heading_empty", p, {"count": len(empty), "levels": [f"H{lv}" for lv in empty[:20]]})
            counts["heading_empty"] += 1
        bad = []
        for rel in ("rel_next", "rel_prev"):
            href = data.get(rel)
            t = ctx.by_url.get(href) if href else None
            if t is None:
                continue  # not crawled: its status is unknown, so nothing is claimed
            if t.redirect_to or (t.status_code or 0) >= 400:
                bad.append({"rel": rel.split("_")[1], "url": href, "status": t.status_code, "redirects_to": t.redirect_to})
        if bad:
            add("pagination_link_broken", p, {"links": bad})
            counts["pagination_link_broken"] += 1
    return dict(counts)


# ----------------------------------------------------------------------------- E. structured data
def structured_data(ctx: SimpleNamespace, add) -> dict:
    counts = defaultdict(int)
    for p in ctx.pages:
        if not p.is_html or p.status_code != 200:
            continue
        data = ctx.page_data.get(p.id, {})
        jsonld, micro, rdfa = data.get("jsonld") or [], data.get("microdata") or [], data.get("rdfa_types") or []
        counts["pages_with_jsonld"] += bool(jsonld)
        counts["pages_with_microdata"] += bool(micro or data.get("microdata_types"))
        counts["pages_with_rdfa"] += bool(rdfa)
        found = conflicts(jsonld)
        if found:
            add("schema_conflicting_entities", p, {"problems": found[:10]})
            counts["schema_conflicting_entities"] += 1
        problems = validate_microdata(micro)
        if problems:
            add("microdata_missing_required", p, {"problems": [f["message"] for f in problems][:15]})
            counts["microdata_missing_required"] += 1
    return dict(counts)


# ----------------------------------------------------------------------------- F. international (only where hreflang is used)
def international(ctx: SimpleNamespace, add) -> dict:
    with_hreflang = 0
    conflicts_found = 0
    for p in ctx.pages:
        if not p.is_html or p.status_code != 200:
            continue
        alts = [a for a in ctx.page_data.get(p.id, {}).get("hreflang") or [] if isinstance(a, dict)]
        if not alts:
            continue
        with_hreflang += 1
        if p.canonical and p.canonical != p.url:
            add("hreflang_canonical_conflict", p, {"canonical": p.canonical, "count": len(alts),
                                                   "alternates": [{"url": a.get("href"), "hreflang": a.get("lang")} for a in alts[:20]]})
            conflicts_found += 1
    # No hreflang anywhere is reported as a fact, never as a problem: many sites have one language and one market.
    return {"pages_with_hreflang": with_hreflang, "hreflang_canonical_conflict": conflicts_found, "uses_hreflang": bool(with_hreflang)}


# ----------------------------------------------------------------------------- G. JavaScript and rendering
def rendering(ctx: SimpleNamespace, add) -> dict:
    counts = defaultdict(int)
    for p in ctx.pages:
        if not p.is_html or p.status_code != 200:
            continue
        data = ctx.page_data.get(p.id, {})
        diff = data.get("render_diff")
        if data.get("rendered") and diff:
            counts["pages_compared"] += 1
            reasons = rnd.significant(diff)
            if reasons:
                add("render_only_content", p, {"reasons": reasons, **{k: diff.get(k) for k in (
                    "words_raw", "words_rendered", "links_raw", "links_rendered", "links_only_rendered")},
                    "links": diff.get("links_only_rendered_sample") or []})
                counts["render_only_content"] += 1
            changes = rnd.signal_changes(diff)
            if changes:
                add("render_changes_signals", p, {"changes": changes})
                counts["render_changes_signals"] += 1
            continue
        ev = rnd.js_dependent(p.word_count, {"app_root_empty": data.get("app_root_empty"), "scripts": data.get("scripts"),
                                             "headings": data.get("has_headings")})
        if ev:
            add("js_dependent_content", p, ev)
            counts["js_dependent_content"] += 1
    rendered_any = counts["pages_compared"] > 0
    return {**counts, "rendered": rendered_any, "note": None if rendered_any else rnd.NOT_RENDERED_NOTE}
