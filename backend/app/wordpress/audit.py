"""Single-page SEO audit of a public URL, used for the before and after snapshots of every WordPress change.

It runs the crawler's own page-level rules (``audit.page_checks.check_page`` and ``check_url``) on a fresh fetch and scores the
page exactly as the site audit scores a page: 100 minus 25/10/4/1 per critical/high/medium/low rule that fires (``rules.PAGE_PENALTY``).
The scoring formula is not changed or re-implemented differently.

What it cannot see: rules that need the whole site (broken links found elsewhere, duplicates, orphan pages, redirect chains,
sitemap membership). Those are excluded from both the before and the after audit, so the two scores are comparable with each
other; they are not the same number as the page's score in a full site crawl, and the UI says so.
"""
from __future__ import annotations

import re

from ..audit.page_checks import check_page, check_url, indexability, robots_directives
from ..audit.rules import PAGE_PENALTY, RULES
from ..crawler.fetcher import Fetcher
from ..crawler.parser import parse_html
from ..crawler.urls import normalize_url
from ..models import utcnow

# Page builders that keep the visible page in their own data instead of the WordPress content field. Changing post content
# through the REST API does not change what visitors see on such pages, so content changes there must be made in the builder.
# Only markers of a page/post *built* with the builder are used (Elementor theme-builder headers and footers do not count).
BUILDER_MARKERS = (
    ("Elementor", re.compile(rb'data-elementor-type=["\'](?:wp-page|wp-post)["\']')),
    ("Beaver Builder", re.compile(rb'class=["\'][^"\']*\bfl-builder-content-\d+')),
    ("Bricks", re.compile(rb'id=["\']brx-content["\']')),
    ("Oxygen", re.compile(rb'class=["\'][^"\']*\bct-section\b')),
)

BUILDER_BLOCKER = ("This page is built with {builder}, which stores the visible content in its own data, not in the WordPress content "
                   "field. Publishing through the REST API would not change what visitors see; make this change in the {builder} editor.")


def detect_builder(body: bytes | str) -> str | None:
    data = body.encode("utf-8", "ignore") if isinstance(body, str) else (body or b"")
    return next((name for name, rx in BUILDER_MARKERS if rx.search(data)), None)


def page_builder(audit: dict | None) -> str | None:
    """The separately-stored page builder found on the page's last public audit, if any."""
    return ((audit or {}).get("public") or {}).get("page_builder")

METHOD = ("Single-page audit: the site audit's page-level rules on a fresh fetch of the public URL, scored 100 minus 25/10/4/1 per "
          "critical/high/medium/low rule (the same formula as the site audit). Site-wide rules (broken links elsewhere, duplicates, "
          "orphans, sitemaps) are not included, so compare this score only with other single-page audits.")


def score_findings(findings: list[tuple[str, dict]]) -> tuple[float, list[dict]]:
    seen: dict[str, dict] = {}
    for rule_id, details in findings:
        rule = RULES.get(rule_id)
        if rule is None or rule_id in seen:
            continue
        seen[rule_id] = {"rule_id": rule_id, "title": rule.title, "severity": rule.severity, "category": rule.category,
                         "details": details}
    score = max(0.0, 100.0 - sum(PAGE_PENALTY[i["severity"]] for i in seen.values()))
    order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    return score, sorted(seen.values(), key=lambda i: (order[i["severity"]], i["rule_id"]))


async def audit_url(url: str) -> dict:
    """{ok, score, issues, public: {...}, method, fetched_at} or {ok: False, error} when the page could not be assessed."""
    at = utcnow().isoformat()
    async with Fetcher(timeout_s=25, retries=1) as f:
        res = await f.fetch_following(url)
    if res.status != 200 or not res.body:
        return {"ok": False, "error": f"The public page answered {('HTTP ' + str(res.status)) if res.status else res.error or 'nothing'}; "
                                      "it could not be assessed.", "url": url, "fetched_at": at, "method": METHOD, "score": None, "issues": []}
    if not res.is_html:
        return {"ok": False, "error": f"The public URL is not an HTML page ({res.content_type}).", "url": url, "fetched_at": at,
                "method": METHOD, "score": None, "issues": []}
    final = normalize_url(res.final_url or url) or url
    parsed = parse_html(res.body, final, res.headers.get("content-type", ""))
    x_robots = res.headers.get("x-robots-tag")
    directives = robots_directives(parsed.meta_robots, x_robots)
    indexable, reason = indexability(res.status, True, directives, parsed.canonical, final)
    findings = check_page(final, parsed, status=res.status, headers=res.headers, size=len(res.body), elapsed_ms=res.elapsed_ms,
                          indexable=indexable, directives=directives) + check_url(final)
    score, issues = score_findings(findings)
    host = final.split("/")[2].lower().removeprefix("www.")
    public = {
        "url": final, "status": res.status, "title": parsed.title, "meta_description": parsed.meta_description,
        "canonical": parsed.canonical, "meta_robots": parsed.meta_robots, "x_robots_tag": x_robots, "indexable": indexable,
        "indexability_reason": reason, "h1": next((h["text"] for h in parsed.headings if h["level"] == 1 and h["text"]), None),
        "headings": [{"level": h["level"], "text": h["text"]} for h in parsed.headings][:100], "word_count": parsed.word_count,
        "images": [{"src": i["src"], "alt": i["alt"]} for i in parsed.images][:200],
        "internal_links": [{"url": x["url"], "anchor": x.get("anchor") or ""} for x in parsed.links
                           if x["url"].split("/")[2:3] and x["url"].split("/")[2].lower().removeprefix("www.") == host][:500],
        "text_excerpt": (parsed.text or "")[:4000],
        "page_builder": detect_builder(res.body),
    }
    return {"ok": True, "score": score, "issues": issues, "public": public, "method": METHOD, "fetched_at": at, "url": url}
