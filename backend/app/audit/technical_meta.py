"""Technical SEO evidence layer: how each audit finding was detected, how sure we are, what it may affect,
and the evidence behind it.

This module only *describes* findings. It never changes a rule's stored severity, the Site Health score or
any stored issue, and it is computed at read time, so old crawls get the same descriptions as new ones.

Wording rules for ``IMPACT``: cautious ("may", "can"), no ranking promises, no invented magnitudes.
"""
from __future__ import annotations

from typing import Any

from .rules import NOT_VERIFIED_RULES, RULES

# ----------------------------------------------------------------------------- detection methods
METHODS: dict[str, dict[str, str]] = {
    "http_response": {
        "label": "HTTP response seen by the crawler",
        "detail": "The crawler requested the URL and recorded the status code, headers and redirect target.",
        "verify": "Open the URL in a browser, or check its status with an HTTP header checker."},
    "link_check": {
        "label": "Link destination checked",
        "detail": "Each link destination was requested with GET; unclear answers were re-checked slowly, one at a time.",
        "verify": "Open the linked URL in a browser and check the page that contains the link."},
    "html_source": {
        "label": "Read from the page HTML",
        "detail": "Parsed from the HTML the server returned. Unless the crawl rendered JavaScript, content added by scripts is not seen.",
        "verify": "View the page source (not the inspector) and look for the element."},
    "link_graph": {
        "label": "Internal link graph of this crawl",
        "detail": "Computed from the internal links found on the pages this crawl reached.",
        "verify": "Search the site for links to the URL, or check the Internal Linking page."},
    "sitemap": {
        "label": "XML sitemap compared with the crawl",
        "detail": "The sitemaps declared in robots.txt or found at the standard location were fetched and compared with the crawled URLs.",
        "verify": "Open the sitemap file and search for the URL."},
    "robots": {
        "label": "robots.txt rules",
        "detail": "robots.txt was fetched and matched following RFC 9309 (longest match wins, wildcards supported).",
        "verify": "Open /robots.txt and test the URL in a robots.txt tester."},
    "site_probe": {
        "label": "Separate request to the site's host variants",
        "detail": "The http/https and www/non-www versions of the start page were requested separately.",
        "verify": "Open each host variant in a private browser window and see where it ends up."},
    "fingerprint": {
        "label": "Main-content fingerprints compared",
        "detail": "The main text of each indexable page was fingerprinted (exact hash and SimHash) and compared within this crawl.",
        "verify": "Open the listed pages side by side and compare their main content."},
    "comparison": {
        "label": "Values compared across pages",
        "detail": "The value was compared with the same element on the other indexable pages of this crawl.",
        "verify": "Open the listed pages and compare the element."},
    "schema": {
        "label": "Structured data checked",
        "detail": "JSON-LD, Microdata and RDFa were read from the page and checked against the validator's property table: "
                  "required properties only where Google documents a search feature for the type. This is not a test of "
                  "rich-result eligibility.",
        "verify": "Run the page through the Schema Markup Validator (validator.schema.org) or Google's Rich Results Test."},
    "hreflang": {
        "label": "hreflang annotations cross-checked",
        "detail": "hreflang values were validated (ISO 639-1 language, optional ISO 3166-1 region) and alternates were checked against each other within this crawl.",
        "verify": "View the source of each language version and compare the hreflang links."},
    "url_pattern": {
        "label": "URL format check",
        "detail": "The URL text was checked against common formatting conventions.",
        "verify": "Look at the URL itself."},
    "timing": {
        "label": "Response time measured during the crawl",
        "detail": "Time to first byte measured from the machine running this platform; it depends on its network and location.",
        "verify": "Re-test with the PageSpeed page, which reports lab and real-user data separately."},
    "search_console": {
        "label": "Search Console data compared with the crawl",
        "detail": "Clicks and impressions per page from this project's Search Console data (last 90 days stored) were compared "
                  "with the crawled URLs.",
        "verify": "Open the Search Console page report and the URL itself."},
    "source_html_signals": {
        "label": "Signals in the served HTML",
        "detail": "Read from the HTML the server returned: an empty JavaScript app container, the amount of text and the number of "
                  "scripts. Suggests JavaScript dependence; does not show what a renderer produces.",
        "verify": "Compare 'View source' with the page in the browser, or use the URL Inspection tool in Search Console."},
    "render_compare": {
        "label": "Served HTML compared with the rendered page",
        "detail": "The crawl rendered JavaScript in a headless browser and compared the result with the HTML the server returned.",
        "verify": "Compare 'View source' with the browser's inspector for the same page."},
    "image_check": {
        "label": "Image files requested",
        "detail": "Image URLs found on the page were requested and their status and size recorded.",
        "verify": "Open the image URL in a browser."},
}

_M = {
    "http_response": ["http_5xx", "http_4xx", "fetch_error", "page_unverified", "page_access_restricted", "redirect_loop",
                      "redirect_chain", "redirect_temporary", "redirect_broken", "html_too_large", "noindex",
                      "redirect_https_to_http", "redirect_other_host"],
    "link_check": ["broken_internal_link", "broken_external_link", "link_unverified", "link_to_redirect"],
    "image_check": ["broken_image", "img_large"],
    "timing": ["slow_response"],
    "link_graph": ["orphan_page", "deep_page", "single_inlink", "link_to_non_indexable",
                   "link_wrong_origin", "important_page_weak_links"],
    "robots": ["blocked_by_robots", "robots_blocks_site", "robots_missing", "robots_unreachable", "robots_syntax"],
    "sitemap": ["sitemap_missing", "sitemap_invalid", "sitemap_not_in_robots", "sitemap_non_indexable", "not_in_sitemap",
                "sitemap_url_not_crawled"],
    "site_probe": ["https_not_enforced", "host_variants", "hsts_missing"],
    "fingerprint": ["duplicate_content", "near_duplicate_content", "intl_duplicate"],
    "comparison": ["title_duplicate", "description_duplicate", "h1_duplicate", "canonical_broken", "canonical_chain",
                   "canonical_not_crawled", "url_variant_duplicate", "pagination_link_broken"],
    "schema": ["schema_invalid_json", "schema_missing_required", "schema_missing_recommended", "schema_structure", "schema_none",
               "microdata_missing_required", "schema_conflicting_entities"],
    "hreflang": ["hreflang_invalid", "hreflang_no_return", "hreflang_no_self", "hreflang_no_x_default", "hreflang_broken",
                 "hreflang_conflict", "hreflang_lang_mismatch", "hreflang_canonical_conflict"],
    "search_console": ["search_page_not_crawled"],
    "source_html_signals": ["js_dependent_content"],
    "render_compare": ["render_only_content", "render_changes_signals"],
    "url_pattern": ["url_slash_inconsistent", "url_too_long", "url_uppercase", "url_underscores", "url_many_params", "url_non_ascii", "url_double_slash"],
}
RULE_METHOD: dict[str, str] = {r: m for m, rules in _M.items() for r in rules}


def method_of(rule_id: str) -> str:
    return RULE_METHOD.get(rule_id, "html_source")  # every other rule reads the page's own HTML


# ----------------------------------------------------------------------------- confidence
CONFIDENCE_LABELS = {"high": "High", "medium": "Medium", "low": "Low", "unconfirmed": "Not confirmed"}
CONFIDENCE_TEXT = {
    "high": "Observed directly in this crawl.",
    "medium": "Depends on a threshold, a heuristic or how much of the site the crawl reached.",
    "low": "The crawl may not have seen enough of the site to be sure.",
    "unconfirmed": "The check got no clear answer (timeout, refusal or rate limit), also after a slower re-check.",
}
# Threshold- or heuristic-based findings: the observation is real, whether it is a problem is a judgement.
MEDIUM = frozenset({
    "slow_response", "thin_content", "near_duplicate_content", "intl_duplicate", "orphan_page", "deep_page", "single_inlink",
    "not_in_sitemap", "title_too_long", "title_too_short", "description_too_long", "description_too_short", "render_blocking",
    "img_legacy_format", "img_no_dimensions", "schema_missing_recommended", "schema_none", "url_too_long", "url_uppercase",
    "url_underscores", "url_many_params", "url_non_ascii", "twitter_card_missing", "og_missing", "og_incomplete",
    "canonical_not_crawled", "sitemap_url_not_crawled", "important_page_weak_links", "search_page_not_crawled",
    "url_slash_inconsistent", "js_dependent_content",
})
# Findings that depend on seeing every page that could link to a URL: weaker when the crawl hit its page limit.
COVERAGE_SENSITIVE = frozenset({"orphan_page", "single_inlink", "deep_page", "not_in_sitemap", "important_page_weak_links"})
# "Missing X" findings read from unrendered HTML: a script could add X later.
JS_SENSITIVE = frozenset({"title_missing", "description_missing", "h1_missing", "canonical_missing", "schema_none", "og_missing",
                          "og_incomplete", "lang_missing", "thin_content", "hreflang_no_self", "twitter_card_missing"})


def confidence(rule_id: str, *, limit_reached: bool = False, rendered: bool | None = None,
               js_dependent: bool = False) -> tuple[str, str]:
    """(level, reason). ``rendered`` None means unknown; ``js_dependent`` marks pages whose HTML looks script-built."""
    if rule_id in NOT_VERIFIED_RULES:
        return "unconfirmed", CONFIDENCE_TEXT["unconfirmed"]
    if limit_reached and rule_id in COVERAGE_SENSITIVE:
        return "low", "The crawl stopped at its page limit, so links from pages it did not reach are unknown."
    if rule_id in JS_SENSITIVE and rendered is False and js_dependent:
        return "low", "The page's HTML looks built by JavaScript and the crawl did not render scripts, so the element may be added later."
    if rule_id in MEDIUM:
        return "medium", CONFIDENCE_TEXT["medium"]
    if rule_id in JS_SENSITIVE and rendered is False:
        return "high", "Missing from the HTML the server returned (JavaScript was not rendered)."
    return "high", CONFIDENCE_TEXT["high"]


# ----------------------------------------------------------------------------- potential impact (cautious)
CATEGORY_IMPACT = {
    "availability": "While this URL fails, visitors and search engines cannot use it, and links or sitemap entries pointing to it lead nowhere.",
    "performance": "Slow or heavy pages can reduce how many pages search engines fetch and can frustrate visitors. The ranking effect cannot be measured from a crawl.",
    "redirects": "Extra or broken redirect hops slow visitors and crawlers and can stop signals from reaching the final page.",
    "links": "Affects how visitors and crawlers move through the site and how internal links pass signals.",
    "architecture": "Pages that are hard to reach through internal links may be crawled less often and receive less internal link support.",
    "indexability": "Can change whether search engines crawl or index this URL. Check that the current setting is intended before changing it.",
    "content": "Affects how the page is described in search results and how clearly it is told apart from other pages. Search engines may rewrite titles and snippets anyway.",
    "international": "Can lead search engines to show the wrong language or region version. Only relevant if the site targets several languages or regions.",
    "url": "Mostly a maintenance and duplicate-URL risk; rarely a problem on its own.",
    "security": "Browsers may warn visitors or block insecure resources.",
    "images": "Affects accessibility, image search and page weight.",
    "mobile": "Affects how the page displays and can be used on phones.",
    "html": "Usually minor: browsers and crawlers tolerate it, but it can cause inconsistent parsing or rendering.",
    "social": "Affects how links look when shared on social platforms. No direct effect on search rankings is established.",
    "structured_data": "Structured data helps search engines interpret the page. Valid markup never guarantees a rich result.",
    "sitemap": "Affects how search engines discover URLs. A sitemap is a hint, not a guarantee of crawling or indexing.",
    "rendering": "Content that only exists after JavaScript runs depends on the crawler rendering the page; some crawlers and tools "
                 "never do, and rendering can be delayed. How a particular search engine renders this page is not known from a crawl.",
}
RULE_IMPACT = {
    "robots_blocks_site": "Search engines that respect robots.txt cannot crawl the site; pages already indexed may lose their snippets over time.",
    "robots_unreachable": "Search engines commonly pause crawling while robots.txt returns server errors.",
    "noindex": "The page asks not to be indexed, so it is not expected to appear in search results. Fine if intended.",
    "canonicalised": "Search engines are asked to treat another URL as the main version; this URL is not expected to be indexed. Fine if intended.",
    "canonical_broken": "The canonical points at a URL that cannot be indexed, so search engines may ignore it and choose a version themselves.",
    "canonical_multiple": "With conflicting canonical tags, search engines may ignore all of them and choose a version themselves.",
    "duplicate_content": "Search engines usually index one of the identical pages and may choose a different one than you would.",
    "near_duplicate_content": "Very similar pages may compete with each other, and search engines may index only one of them.",
    "schema_missing_required": "Without the listed properties, search engines are unlikely to use the item for the related search feature. Adding them does not guarantee one.",
    "microdata_missing_required": "Without the listed properties, search engines are unlikely to use the item for the related search feature. Adding them does not guarantee one.",
    "schema_invalid_json": "A JSON-LD block that cannot be parsed is ignored entirely.",
    "http_5xx": "Repeated server errors can make search engines slow down crawling, and visitors cannot use the page.",
    "orphan_page": "Without internal links, visitors cannot navigate to the page and search engines rely on the sitemap alone to find it.",
}


def impact(rule_id: str) -> str:
    return RULE_IMPACT.get(rule_id) or CATEGORY_IMPACT.get(RULES[rule_id].category, "")


def meta(rule_id: str, *, limit_reached: bool = False, rendered: bool | None = None, js_dependent: bool = False) -> dict:
    """Everything the UI and the AI need to describe one rule, beyond rules.rule_dict()."""
    m = method_of(rule_id)
    level, reason = confidence(rule_id, limit_reached=limit_reached, rendered=rendered, js_dependent=js_dependent)
    return {"method": m, "method_label": METHODS[m]["label"], "method_detail": METHODS[m]["detail"], "verify": METHODS[m]["verify"],
            "confidence": level, "confidence_label": CONFIDENCE_LABELS[level], "confidence_reason": reason, "impact": impact(rule_id)}


# ----------------------------------------------------------------------------- evidence
_LABELS = {
    "status": "HTTP status", "ttfb_ms": "Time to first byte (ms)", "bytes": "Size (bytes)", "length": "Length (characters)",
    "words": "Words of main content", "depth": "Clicks from the start page", "found_via": "Found via", "reason": "Reason",
    "canonical": "Canonical URL", "points_to": "Canonical target points to", "href": "Canonical href", "value": "Shared value",
    "title": "Title", "meta_robots": "Robots meta tag", "x_robots_tag": "X-Robots-Tag header", "viewport": "Viewport tag",
    "target": "Redirects to", "hops": "Redirect hops", "error": "Error", "category": "Result", "count": "Count",
    "from": "Heading jumps from", "to": "to", "heading": "Heading", "html_lang": "html lang", "hreflang": "Own hreflang",
    "scripts": "Blocking scripts in <head>", "params": "Query parameters", "forms": "Insecure forms", "content": "Refresh content",
    "sitemap": "Listed in sitemap", "final_category": "Redirect ends with", "head_elements": "<head> elements",
    "body_elements": "<body> elements", "verification": "Re-check", "levels": "Heading levels", "rel": "Relation",
    "redirects_to": "Redirects to", "main_origin": "Main protocol and host", "insecure_hop": "Insecure hop", "host": "Host",
    "impressions": "Search impressions", "clicks": "Search clicks", "inlinks": "Pages linking here", "period_days": "Period (days)",
    "data_until": "Data until", "basis": "Basis", "main_style": "Main URL style", "pages_checked": "Pages checked",
}
_LIST_KEYS = ("links", "images", "alternates", "other_urls", "chain", "problems", "missing", "ids", "h1", "resources",
              "conflicts", "formats", "sitemaps", "lines", "levels", "errors")


def _fmt(v: Any) -> str:
    if v is None:
        return "Not available"
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, dict):
        return ", ".join(f"{k}: {_fmt(x)}" for k, x in v.items() if x is not None)
    return str(v)


def _item(x: Any) -> dict:
    if isinstance(x, dict):
        url = x.get("url") or x.get("href")
        rest = {k: v for k, v in x.items() if k not in ("url", "href") and v not in (None, "", [])}
        return {"url": url, "note": _fmt(rest) if rest else None}
    return {"url": x if isinstance(x, str) and x.startswith(("http://", "https://")) else None,
            "note": None if isinstance(x, str) and x.startswith(("http://", "https://")) else _fmt(x)}


def evidence(rule_id: str, details: dict | None) -> dict:
    """Normalise a stored issue's details into {facts: [{label, value}], items: {key: [{url, note}]}, urls: [...]}.

    Only values that are actually present are returned; nothing is filled in or estimated."""
    d = details or {}
    facts = [{"label": _LABELS.get(k, k.replace("_", " ").capitalize()), "value": _fmt(v)}
             for k, v in d.items() if k not in _LIST_KEYS and v not in (None, "", [], {})]
    items = {k: [_item(x) for x in d[k][:50]] for k in _LIST_KEYS if isinstance(d.get(k), list) and d[k]}
    return {"facts": facts, "items": items, "urls": target_urls(rule_id, d)}


def target_urls(rule_id: str, details: dict | None) -> list[str]:
    """URLs a finding refers to besides the page itself (link destinations, canonical, redirect ends, duplicates)."""
    from .site_health import _targets  # reuse the Site Health extractor; extend it with the remaining keys
    d = details or {}
    out = list(_targets(rule_id, d))
    for key in ("other_urls",):
        out += [u for u in d.get(key) or [] if isinstance(u, str)]
    for key in ("target", "points_to"):
        if isinstance(d.get(key), str):
            out.append(d[key])
    for lk in d.get("links") or []:
        if isinstance(lk, dict) and lk.get("final"):
            out.append(lk["final"])
    return list(dict.fromkeys(u for u in out if u))


# ----------------------------------------------------------------------------- detection changes (shown to users)
DETECTION_CHANGES: list[dict] = [
    {"version": "5.1", "date": "2026-12-23", "rules": [],
     "change": "Added detection method, confidence and cautious impact descriptions to every finding. "
               "Stored severities and the Site Health score are unchanged."},
    {"version": "5.2", "date": "2026-12-23",
     "rules": ["link_to_non_indexable", "noindex_canonical_conflict", "meta_nofollow", "canonical_not_crawled",
               "canonical_other_host", "sitemap_url_not_crawled"],
     "change": "New crawlability and indexability checks. They appear in crawls made from now on, are listed as findings and "
               "do not change any score. Earlier crawls are not re-analysed, so these findings are absent there; history marks "
               "them as new checks rather than new problems."},
    {"version": "5.3", "date": "2026-12-23", "rules": ["link_wrong_origin", "redirect_https_to_http", "redirect_other_host"],
     "change": "New redirect and protocol checks, plus counts of permanent and temporary redirects in the crawl statistics. "
               "Listed as findings only; no score changes. Earlier crawls are not re-analysed."},
    {"version": "5.4", "date": "2026-12-23",
     "rules": ["important_page_weak_links", "search_page_not_crawled", "url_variant_duplicate", "url_slash_inconsistent"],
     "change": "New architecture checks. 'Important' is based only on Search Console impressions for this project; without "
               "Search Console data these two checks do not run. Listed as findings only; no score changes."},
    {"version": "5.5", "date": "2026-12-23", "rules": ["heading_empty", "pagination_link_broken"],
     "change": "New on-page checks for empty headings and broken pagination links. Listed as findings only; no score changes."},
    {"version": "5.6", "date": "2026-12-23",
     "rules": ["schema_missing_required", "schema_missing_recommended", "schema_none", "microdata_missing_required",
               "schema_conflicting_entities"],
     "change": "Structured data accuracy fixes. 'Missing required' now applies only where Google documents required properties "
               "for the search feature a type relates to (Organization, WebPage, Service, Person, Article and HowTo no longer "
               "have required properties). Bare @id references are no longer validated as incomplete items. 'Missing "
               "recommended' notes are limited to types whose search appearance depends on them, so site-wide Organization and "
               "WebSite markup no longer produces one per page, and priceRange is never prompted for. RDFa is now detected. New: Microdata required properties and "
               "conflicting entities (listed only, not scored). Because the false positives removed were scored, a new crawl can "
               "have a slightly higher Site Health score than an earlier crawl of an unchanged site; earlier crawls keep their "
               "stored findings and scores."},
    {"version": "5.7", "date": "2026-12-23", "rules": ["hreflang_canonical_conflict"],
     "change": "New international check, run only on pages that declare hreflang: hreflang on a page whose canonical points "
               "elsewhere. Sites without hreflang get no international findings. Listed only; no score changes."},
    {"version": "5.8", "date": "2026-12-23", "rules": ["js_dependent_content", "render_only_content", "render_changes_signals"],
     "change": "Rendering checks. Every crawl now notes pages whose served HTML looks like a JavaScript shell. When a crawl renders "
               "JavaScript (requires Playwright, not installed by default), the served HTML is kept for comparison so content, "
               "links and signals that appear or change only after rendering are reported. Listed only; no score changes."},
]
