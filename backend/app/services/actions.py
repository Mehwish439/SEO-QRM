"""Turns a recommendation into a concrete, checkable action: where the problem is, what is there now (as measured by the
latest crawl), the exact replacement where one can be derived without guessing, and what the change is expected to achieve.

Rules of this module:
- "current" values come only from stored crawl data; when the crawl did not record them they are None ("Not available").
- "suggested" values are produced here only when they follow mechanically from measured data (a redirect's final URL, a
  self-referencing canonical, the page's own title for og:title ...). Text that needs writing (titles, descriptions,
  headings, introductions) is drafted by the AI optimizer as a *suggested* change that a person reviews and approves.
- Nothing here publishes anything or marks anything applied.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import case, or_, select
from sqlalchemy.orm import Session

from ..models import Crawl, OptChange, Page, Recommendation

# Recommendations whose replacement is text the AI optimizer can draft (element names of optimization.optimizer.ELEMENTS).
TEXT_ELEMENT = {
    "title_missing": "title", "title_too_long": "title", "title_too_short": "title", "title_duplicate": "title",
    "description_missing": "meta_description", "description_too_long": "meta_description", "description_too_short": "meta_description",
    "description_duplicate": "meta_description", "h1_missing": "h1", "h1_duplicate": "h1", "thin_content": "intro",
}
# Recommendations whose replacement follows from measured data (no AI). Element names are stored on the change.
RULE_ELEMENT = {
    "canonical_missing": "canonical", "viewport_missing": "viewport", "viewport_not_responsive": "viewport", "viewport_zoom_disabled": "viewport", "charset_missing": "charset", "doctype_missing": "doctype",
    "link_to_redirect": "link_target", "redirect_chain": "redirect", "og_missing": "open_graph", "twitter_card_missing": "twitter_card",
    "not_https": "url", "url_uppercase": "url", "url_underscores": "url", "url_double_slash": "url",
}
ELEMENT_LABEL = {
    "title": "Title tag", "meta_description": "Meta description", "h1": "H1 heading", "intro": "Introduction paragraph",
    "canonical": "Canonical tag", "viewport": "Viewport meta tag", "charset": "Charset declaration", "doctype": "Doctype",
    "link_target": "Link destinations on this page", "redirect": "Redirect rule", "open_graph": "Open Graph tags",
    "twitter_card": "Twitter card tag", "url": "Page URL", "new_page": "New page", "section": "New sections for an existing page",
    "schema": "Structured data (JSON-LD)", "cta": "Calls to action", "page": "Whole page", "faq": "FAQ section", "internal_link": "Internal link",
    "blog_article": "Blog article (new)", "service_page": "Service page (new)", "landing_page": "Landing page (new)",
    "product_description": "Product description (new)", "location_page": "Location landing page (new)", "content_brief": "Content brief",
}
# Location of rules that are not about one replaceable element.
LOCATION = {
    "broken_internal_link": "Links on this page", "broken_external_link": "Links on this page", "link_unverified": "Links on this page",
    "broken_image": "Images on this page", "img_alt_missing": "<img> alt attributes", "img_no_dimensions": "<img> width/height attributes",
    "img_large": "Image files", "redirect_loop": "Redirect rules", "redirect_broken": "Redirect rules", "redirect_temporary": "Redirect rules",
    "lang_missing": "<html lang> attribute", "hsts_missing": "HTTP response headers", "mixed_content": "Resource URLs (http://)",
    "schema_missing_required": "Structured data (JSON-LD)", "schema_missing_recommended": "Structured data (JSON-LD)",
    "schema_invalid_json": "Structured data (JSON-LD)", "schema_structure": "Structured data (JSON-LD)", "schema_none": "Structured data (JSON-LD)",
    "noindex": "Meta robots / X-Robots-Tag", "canonical_multiple": "Canonical tags", "canonical_broken": "Canonical tag",
    "canonical_invalid": "Canonical tag", "title_multiple": "Title tags", "description_multiple": "Meta descriptions", "h1_multiple": "H1 headings",
    "orphan_page": "Internal links to this page", "single_inlink": "Internal links to this page", "deep_page": "Internal links to this page",
    "not_in_sitemap": "XML sitemap", "sitemap_non_indexable": "XML sitemap", "og_incomplete": "Open Graph tags",
    "http_4xx": "Server response for this URL", "http_5xx": "Server response for this URL", "fetch_error": "Server response for this URL",
    "page_unverified": "Server response for this URL", "page_access_restricted": "Server response for this URL",
    "slow_response": "Server response time", "html_too_large": "HTML document size", "render_blocking": "<script> tags in <head>",
}
# How a measured detail value is shown as the "current version" when there is no single element value.
_DETAIL_LABEL = {
    "status": lambda v: f"HTTP {v}", "error": lambda v: f"Error: {v}", "ttfb_ms": lambda v: f"Server response time: {v} ms",
    "bytes": lambda v: f"HTML size: {v:,} bytes" if isinstance(v, int) else f"HTML size: {v}", "words": lambda v: f"{v} words",
    "viewport": lambda v: f'<meta name="viewport" content="{v}">', "reason": lambda v: f"Reason: {v}", "length": lambda v: f"{v} characters",
    "meta_robots": lambda v: f'<meta name="robots" content="{v}">', "x_robots_tag": lambda v: f"X-Robots-Tag: {v}",
    "canonical": lambda v: f'<link rel="canonical" href="{v}">', "count": lambda v: f"{v} affected",
}


def _measured(details: dict) -> str | None:
    """The measured values of an issue in plain words (None when the issue stored none)."""
    bits = [_DETAIL_LABEL[k](v) for k, v in (details or {}).items() if k in _DETAIL_LABEL and v not in (None, "", [], {})]
    return "\n".join(bits) or None
# Findings that are not proven problems: the crawler could not get a clear answer, or the finding is a similarity estimate.
POTENTIAL_RULES = frozenset({"link_unverified", "page_unverified", "page_access_restricted", "fetch_error", "near_duplicate_content"})
APPLIED_STATUSES = ("applied", "verified")
GROUPS = ("ai_generated", "confirmed", "potential", "ai", "applied")  # ai_generated: written by the AI engine; ai: has an AI-drafted change
# What a fix achieves, per issue area. Qualitative on purpose: no ranking or traffic is promised.
BENEFIT = {
    "availability": "Visitors and search engines reach a working page instead of an error.",
    "links": "Visitors and crawlers follow working links instead of reaching errors or extra redirect hops.",
    "redirects": "Fewer redirect hops: faster for visitors, and crawlers reach the final page directly.",
    "content": "Search results show an accurate, complete snippet for this page, which can make it more likely to be clicked.",
    "indexability": "Search engines get an unambiguous signal about which URL to index.",
    "images": "Images work for all visitors (including screen readers) and can be understood by search engines.",
    "mobile": "The page displays and scales correctly on phones.",
    "html": "Browsers and crawlers parse the page consistently.",
    "security": "The page is served securely, without browser warnings.",
    "social": "Shared links show a proper title, description and image.",
    "structured_data": "The page becomes eligible for rich results that use this structured data.",
    "architecture": "The page gets more internal links, so visitors and crawlers find it more easily.",
    "sitemap": "The sitemap lists exactly the pages that should be indexed.",
    "url": "Clean, consistent URLs that are easier to share and less likely to be duplicated.",
    "international": "Search engines show the right language version to each audience.",
    "performance": "Pages load faster for visitors.",
}
NO_GUARANTEE = "This is an expected effect, not a guaranteed ranking or traffic change."


def element_for(rule_id: str) -> str | None:
    return TEXT_ELEMENT.get(rule_id) or RULE_ELEMENT.get(rule_id)


def finding_type(rec: Recommendation) -> str:
    """ai_generated | confirmed | potential | applied. (AI-drafted changes are listed separately, as changes.)"""
    if rec.status in APPLIED_STATUSES:
        return "applied"
    if rec.source == "ai":
        return "ai_generated"
    if (rec.source or "audit") != "audit" or rec.rule_id in POTENTIAL_RULES:
        return "potential"
    return "confirmed"


def group_condition(group: str):
    """SQL condition for one of GROUPS ("ai_generated": open recommendations the AI engine wrote; "ai": open recommendations that
    have an AI-drafted change or suggestion)."""
    applied = Recommendation.status.in_(APPLIED_STATUSES)
    by_ai = Recommendation.source == "ai"
    potential = ~by_ai & or_(Recommendation.source != "audit", Recommendation.rule_id.in_(sorted(POTENTIAL_RULES)))
    if group == "applied":
        return applied
    if group == "ai_generated":
        return ~applied & by_ai
    if group == "potential":
        return ~applied & potential
    if group == "confirmed":
        return ~applied & ~potential & ~by_ai
    if group == "ai":
        elem = case(TEXT_ELEMENT, value=Recommendation.rule_id, else_=None)
        ai_change = select(OptChange.id).where(OptChange.site_id == Recommendation.site_id, OptChange.url == Recommendation.url,
                                               OptChange.element == elem, OptChange.source == "ai", OptChange.status != "rejected").exists()
        return ~applied & or_(Recommendation.ai_suggestion.isnot(None), ai_change)
    raise ValueError(group)


def _https(url: str) -> str:
    s = urlsplit(url)
    return urlunsplit(("https", s.netloc, s.path, s.query, s.fragment))


def _fixed_path(url: str, rule_id: str) -> str:
    s = urlsplit(url)
    path = s.path
    if rule_id == "url_uppercase":
        path = path.lower()
    elif rule_id == "url_underscores":
        path = path.replace("_", "-")
    elif rule_id == "url_double_slash":
        path = re.sub(r"/{2,}", "/", path)
    return urlunsplit((s.scheme, s.netloc, path, s.query, s.fragment))


def _attr(v: str | None) -> str:
    return (v or "").replace("&", "&amp;").replace('"', "&quot;")


def derive(rec: Recommendation, page: Page | None) -> dict[str, Any]:
    """The measured current value and, where it follows from data, the exact replacement. ``pairs`` lists one
    current/suggested row per affected item (e.g. each link on the page)."""
    rule, d, url = rec.rule_id, rec.details or {}, rec.url
    cur: str | None = None
    sug: str | None = None
    pairs: list[dict] = []
    note = ""
    if rule in TEXT_ELEMENT:
        el = TEXT_ELEMENT[rule]
        if el == "title":
            cur = d.get("title") or (page.title if page else None)
        elif el == "meta_description":
            cur = page.meta_description if page else None
        elif el == "h1":
            cur = page.h1 if page else None
        if rule in ("title_missing", "description_missing", "h1_missing"):
            cur = "(missing)"
        elif el == "intro":
            cur = f"{page.word_count} words on the page" if page else (f"{d['words']} words on the page" if d.get("words") is not None else None)
        note = "The replacement text is written by the AI optimizer from this page's content and Search Console queries, then reviewed by you."
    elif rule == "canonical_missing":
        cur, sug = "(no canonical tag)", f'<link rel="canonical" href="{_attr(url)}">'
        note = "Self-referencing canonical. Use another URL only if a different page is the preferred version."
    elif rule in ("viewport_missing", "viewport_not_responsive", "viewport_zoom_disabled"):
        cur = f'<meta name="viewport" content="{d["viewport"]}">' if d.get("viewport") else "(no viewport meta tag)"
        sug = '<meta name="viewport" content="width=device-width, initial-scale=1">'
    elif rule == "charset_missing":
        cur, sug = "(no charset declared)", '<meta charset="utf-8">'
    elif rule == "doctype_missing":
        cur, sug = "(no doctype)", "<!DOCTYPE html>"
    elif rule == "twitter_card_missing":
        cur, sug = "(no twitter:card tag)", '<meta name="twitter:card" content="summary">'
    elif rule == "og_missing":
        cur = "(no Open Graph tags)"
        tags = [f'<meta property="og:url" content="{_attr(url)}">']
        if page and page.title:
            tags.insert(0, f'<meta property="og:title" content="{_attr(page.title)}">')
        if page and page.meta_description:
            tags.insert(1, f'<meta property="og:description" content="{_attr(page.meta_description)}">')
        sug = "\n".join(tags)
        note = "Built from the page's own title and meta description. Add og:image with an image URL from the page."
    elif rule == "not_https":
        cur, sug = url, _https(url)
        note = "Serve the page on HTTPS and 301-redirect the http:// URL to it."
    elif rule in ("url_uppercase", "url_underscores", "url_double_slash"):
        cur, sug = url, _fixed_path(url, rule)
        note = "Changing a URL needs a 301 redirect from the old URL and updated internal links. Approve only if you intend to move the page."
    elif rule == "link_to_redirect":
        for it in (d.get("links") or [])[:25]:
            if it.get("url") and it.get("final"):
                pairs.append({"location": f"link “{it.get('anchor') or ''}”".replace("link “”", "link"), "current": it["url"], "suggested": it["final"]})
        if pairs:
            cur = "\n".join(p["current"] for p in pairs)
            sug = "\n".join(p["suggested"] for p in pairs)
        note = "Point each link straight at the final URL that its redirect already leads to."
    elif rule == "redirect_chain":
        chain = [u for u in (d.get("chain") or []) if isinstance(u, str)]
        if chain:
            cur = " → ".join([url, *chain])
            sug = f"{url} → {chain[-1]}"
            note = "One 301 redirect straight to the final URL instead of a chain."
    elif rule in ("broken_internal_link", "broken_external_link"):
        for it in (d.get("links") or [])[:25]:
            if it.get("url"):
                pairs.append({"location": f"link “{it.get('anchor') or ''}”".replace("link “”", "link"),
                              "current": f"{it['url']} ({it.get('status') or it.get('error') or 'no answer'})", "suggested": None})
        if pairs:
            cur = "\n".join(p["current"] for p in pairs)
        note = "No replacement can be derived: choose the page that replaced it, or remove the link."
    elif rule == "img_alt_missing":
        imgs = [s for s in (d.get("images") or []) if isinstance(s, str)][:20]
        pairs = [{"location": "image", "current": f'<img src="{s}">', "suggested": None} for s in imgs]
        if pairs:
            cur = "\n".join(p["current"] for p in pairs)
        note = "Describe what each image shows in a short alt attribute; use alt=\"\" for purely decorative images."
    elif rule == "broken_image":
        for it in (d.get("images") or [])[:20]:
            src = it.get("url") if isinstance(it, dict) else it
            if src:
                pairs.append({"location": "image", "current": f"{src} ({(it.get('status') if isinstance(it, dict) else None) or 'no answer'})", "suggested": None})
        if pairs:
            cur = "\n".join(p["current"] for p in pairs)
        note = "Upload the image again or change the src to an image URL that works; remove it if it is no longer needed."
    elif rule == "title_multiple" or rule == "h1_multiple" or rule == "description_multiple":
        note = "Keep one and remove the others."
    if is_page_rec(rec):
        # "Strengthen <page> for <keyword>": the page is read first (page report); each element is drafted from what it contains
        for label, value in (("Title tag", page.title if page else None), ("Meta description", page.meta_description if page else None),
                             ("H1 heading", page.h1 if page else None)):
            pairs.append({"location": label, "current": value or ("(missing)" if page else "Not available (page not in the latest crawl)"), "suggested": None})
        cur = "\n".join(f"{p['location']}: {p['current']}" for p in pairs)
        note = ("Open the page report: it reads this page (title, meta description, headings, introduction, calls to action, links, images, "
                "structured data) and its exact Search Console queries, then drafts each change for your review.")
        return {"element": "page", "location": "Whole page (title, meta description, H1, sections, links)", "current": cur, "suggested": None,
                "pairs": pairs, "note": note, "drafting": "page_report", "page_report_url": rec.url, "keywords": rec.related_keywords or []}
    if cur is None:
        cur = rec.current_situation or _measured(d)
    elem = element_for(rule)
    return {"element": elem, "location": ELEMENT_LABEL.get(elem or "") or LOCATION.get(rule) or "Page", "current": cur, "suggested": sug,
            "pairs": pairs, "note": note, "drafting": "ai" if rule in TEXT_ELEMENT else "rule" if sug else None}


def is_page_rec(rec: Recommendation) -> bool:
    """A keyword recommendation about an existing page of this website (not a page to create)."""
    if (rec.rule_id or "").startswith("ci:"):  # a competitor-intelligence recommendation about an existing page of this website
        return bool(((rec.details or {}).get("competitor_intel") or {}).get("your_url"))
    return (rec.rule_id or "").startswith("kw:") and (rec.url or "").startswith(("http://", "https://"))


def expected_benefit(rec: Recommendation) -> str:
    if rec.expected_benefit:
        return rec.expected_benefit
    base = BENEFIT.get(rec.category, "Removes a problem the audit measured on this page.")
    return f"{base} {NO_GUARANTEE}"


def _crawl_of(db: Session, rec: Recommendation, cache: dict[int, int | None]) -> int | None:
    """The crawl a recommendation was seen in; keyword recommendations (not from a crawl) use the site's latest crawl."""
    if rec.last_seen_crawl_id:
        return rec.last_seen_crawl_id
    if not is_page_rec(rec):
        return None
    if rec.site_id not in cache:
        cache[rec.site_id] = db.scalar(select(Crawl.id).where(Crawl.site_id == rec.site_id, Crawl.competitor_id.is_(None), Crawl.status == "completed")
                                       .order_by(Crawl.id.desc()))
    return cache[rec.site_id]


def _latest_pages(db: Session, recs: list[Recommendation], cache: dict[int, int | None]) -> dict[tuple[int, str], Page]:
    by_crawl: dict[int, set[str]] = {}
    for r in recs:
        if cid := _crawl_of(db, r, cache):
            by_crawl.setdefault(cid, set()).add(r.url)
    out: dict[tuple[int, str], Page] = {}
    for cid, urls in by_crawl.items():
        for p in db.scalars(select(Page).where(Page.crawl_id == cid, Page.url.in_(list(urls)))):
            out[(cid, p.url)] = p
    return out


def _latest_changes(db: Session, recs: list[Recommendation]) -> dict[tuple[str, str], OptChange]:
    keys = {(r.url, e) for r in recs if (e := element_for(r.rule_id))}
    if not keys:
        return {}
    site_ids = {r.site_id for r in recs}
    rows = db.scalars(select(OptChange).where(OptChange.site_id.in_(site_ids), OptChange.url.in_([u for u, _ in keys]),
                                              OptChange.element.in_([e for _, e in keys]), OptChange.status != "rejected")
                      .order_by(OptChange.id.desc())).all()
    out: dict[tuple[str, str], OptChange] = {}
    for ch in rows:
        out.setdefault((ch.url, ch.element), ch)
    return out


def change_summary(ch: OptChange) -> dict[str, Any]:
    return {"id": ch.id, "status": ch.status, "source": ch.source, "ai_provider": ch.ai_provider, "element": ch.element,
            "original_value": ch.original_value, "proposed_value": ch.proposed_value, "high_impact": ch.high_impact,
            "applied_at": ch.applied_at.isoformat() if ch.applied_at else None, "applied_via": ch.applied_via}


def actions_for(db: Session, recs: list[Recommendation]) -> dict[int, dict[str, Any]]:
    """The action block of each recommendation (batched: one page query per crawl, one change query)."""
    from ..intelligence import context as intel_context
    from ..intelligence import reasoning
    from ..models import Site

    cache: dict[int, int | None] = {}
    pages = _latest_pages(db, recs, cache)
    changes = _latest_changes(db, recs)
    contexts: dict[int, Any] = {}
    out: dict[int, dict[str, Any]] = {}
    for r in recs:
        page = pages.get((_crawl_of(db, r, cache) or 0, r.url))
        info = derive(r, page)
        ch = changes.get((r.url, info["element"])) if info["element"] else None
        ctx = intel_context.for_site(db, db.get(Site, r.site_id), contexts)  # one project only: each recommendation uses its own project's context
        analysis = reasoning.analyse(r, page, ctx)
        if r.ai_suggestion:
            analysis["ai_quality"] = reasoning.ai_quality(r, page, ctx)
        out[r.id] = {**info, "analysis": analysis, "finding_type": finding_type(r), "expected_benefit": analysis["benefit"],
                     "change": change_summary(ch) if ch is not None else None,
                     "can_publish_automatically": False,
                     "publish_note": "No connected integration can write to the website. Publish the approved change yourself, then mark it as published."}
    return out
