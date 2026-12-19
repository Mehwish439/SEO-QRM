"""Reasoning: one finding -> a specific, evidence-backed analysis.

The analysis answers: what exactly is wrong, where, which evidence confirms it, why it matters *for this page*, the likely cause,
what to do, why that action beats the alternatives, the expected benefit, the difficulty, the risks and how to verify it.

It is derived from stored data (the finding, the crawled page, the project context) every time a recommendation is shown:
stored recommendations are not rewritten. Rule texts are the starting point, never the answer: the page type, a site-wide
(template) pattern, search data and the project's history change what is recommended.
"""
from __future__ import annotations

from typing import Any

from ..audit.rules import RULES
from . import pages as P
from .context import ProjectContext

CLASSIFICATIONS = {
    "confirmed_issue": "Confirmed issue", "potential_issue": "Potential issue", "ai_opportunity": "AI opportunity",
    "strategic": "Strategic recommendation", "manual_review": "Manual review required", "already_implemented": "Already implemented",
    "verification_pending": "Verification pending",
}
POTENTIAL_RULES = {"link_unverified", "page_unverified", "page_access_restricted", "fetch_error", "near_duplicate_content"}
SNIPPET_RULES = {"description_missing", "description_too_long", "description_too_short", "description_duplicate", "title_too_long", "title_too_short",
                 "title_duplicate", "title_missing", "og_missing", "og_incomplete", "twitter_card_missing"}
CONTENT_RULES = SNIPPET_RULES | {"thin_content", "h1_missing", "h1_duplicate", "h1_multiple", "heading_skipped", "schema_missing_recommended", "schema_none",
                                 "near_duplicate_content", "img_alt_missing"}
TEMPLATE_HINT = {
    "viewport_zoom_disabled": "the viewport meta tag in the theme's header template", "viewport_not_responsive": "the viewport meta tag in the theme's header template",
    "viewport_missing": "the theme's header template", "render_blocking": "the scripts the theme or its plugins load in <head>",
    "slow_response": "the server, hosting or page cache (the same for every page)", "schema_missing_recommended": "the SEO plugin's structured-data settings",
    "schema_none": "the SEO plugin's structured-data settings", "og_missing": "the SEO plugin's social settings", "og_incomplete": "the SEO plugin's social settings",
    "twitter_card_missing": "the SEO plugin's social settings", "empty_anchor": "a shared header, footer or menu element (icon links without text)",
    "heading_skipped": "shared header/footer widgets that use heading tags for styling", "img_no_dimensions": "the theme's image output",
    "img_legacy_format": "the media library settings (no WebP/AVIF conversion)", "hsts_missing": "the web server configuration",
    "lang_missing": "the theme's <html> template", "img_alt_missing": "shared images in the header/footer (logo, icons)",
    "broken_external_link": "a link in a shared header, footer or sidebar", "description_missing": "the SEO plugin's default meta description template",
}


# Issues that are about each page's own words: never a template fix, however many pages have them.
MIXED_TEMPLATE = {"img_alt_missing", "img_no_dimensions", "img_legacy_format", "broken_external_link", "empty_anchor", "heading_skipped"}
CONTENT_ONLY = {"thin_content", "description_missing", "description_too_long", "description_too_short", "description_duplicate", "title_missing",
                "title_too_long", "title_too_short", "title_duplicate", "h1_missing", "h1_duplicate", "near_duplicate_content"}


def _page_info(page: Any) -> dict:
    if page is None:
        return {}
    data = getattr(page, "data", None) or {}
    return {"url": page.url, "status": page.status_code, "indexable": page.indexable, "title": page.title, "h1": page.h1, "words": page.word_count,
            "meta": page.meta_description, "inlinks": page.inlinks, "canonical": page.canonical, "meta_robots": page.meta_robots,
            "schema_types": sorted({str(t) for b in data.get("jsonld") or [] if isinstance(b, dict)
                                    for t in (b.get("@type") if isinstance(b.get("@type"), list) else [b.get("@type")]) if t}),
            "headings": [h.get("text") for h in data.get("headings") or [] if isinstance(h, dict)][:12]}


def analyse(rec: Any, page: Any, ctx: ProjectContext) -> dict:
    """The full analysis of one recommendation (audit, keyword, competitor or SERP finding)."""
    info = _page_info(page)
    cls = P.classify(rec.url, info.get("title"), info.get("h1"), home_path=ctx.home_path, page={"schema_types": info.get("schema_types")},
                     services=ctx.services, locations=ctx.locations, commercial_hint=ctx.commercial_hint(rec.url)) if rec.url.startswith("http") else \
        {"type": "unknown", "label": "Not a page", "reason": "this finding is not about one URL", "confidence": "low"}
    g = ctx.gsc_for(rec.url) or {}
    pa = P.page_action(cls["type"], status=info.get("status"), indexable=info.get("indexable"), words=info.get("words"), inlinks=info.get("inlinks"),
                       impressions=g.get("impressions"), has_h1=bool(info.get("h1"))) if info else \
        {"action": "manual_review", "reason": "The page is not in the latest crawl, so its current state is unknown."}
    out: dict[str, Any] = {
        "page": {**cls, "role": _role(cls["type"]), "action": pa["action"], "action_label": P.ACTION_LABEL[pa["action"]], "action_reason": pa["reason"],
                 "words": info.get("words"), "inlinks": info.get("inlinks"), "indexable": info.get("indexable"), "status": info.get("status")},
        "search": {"impressions": round(g["impressions"]) if g else None, "clicks": round(g["clicks"]) if g else None,
                   "top_queries": ctx.queries_for(rec.url, 3), "keywords": ctx.keywords_for(rec.url, 3),
                   "period": getattr(ctx, "gsc_period", None)},
        "scope": {"level": "page", "pages": 1},
    }
    rule = RULES.get(rec.rule_id)
    if (rec.source or "audit") == "audit" and rule is not None:
        out.update(_audit(rec, rule, info, cls, pa, g, ctx))
    else:
        out.update(_finding(rec, info, cls, pa, g, ctx))
    out["history"] = _history(rec, ctx)
    out["classification"] = _classification(rec, out)
    out["classification_label"] = CLASSIFICATIONS[out["classification"]]
    out["sources"] = ctx.sources(rec.url)
    from .quality import evaluate

    out["quality"] = evaluate(rec, out, info, ctx)
    out["confidence"] = out["quality"]["confidence"]
    return out


def _role(ptype: str) -> str:
    if ptype in P.COMMERCIAL:
        return "Brings in customers: high business value"
    if ptype == "blog_post":
        return "Supporting content: medium business value"
    if ptype in P.ARCHIVES:
        return "Navigation/listing: low search value"
    if ptype == "default_content":
        return "Unused default content: no business value"
    if ptype == "static":
        return "Trust and contact information: needed, rarely a search target"
    return "Unclear role"


# ------------------------------------------------------------------------------------------------- audit findings
def _evidence(rec: Any, info: dict, g: dict, ctx: ProjectContext) -> list[str]:
    ev = []
    d = rec.details or {}
    measured = [f"{k}: {v}" for k, v in d.items() if isinstance(v, str | int | float) and str(v) != ""][:4]
    if measured:
        ev.append("Measured by the crawler: " + "; ".join(measured))
    for k, label in (("links", "links"), ("images", "images")):
        items = d.get(k)
        if isinstance(items, list) and items:
            ev.append(f"{len(items)} affected {label} recorded on the page")
    if info:
        ev.append(f"Page: HTTP {info.get('status')}, {'indexable' if info.get('indexable') else 'not indexable'}, {info.get('words')} words, "
                  f"{info.get('inlinks')} internal link(s) pointing to it, H1 {('“' + info['h1'] + '”') if info.get('h1') else 'missing'}")
    if g:
        ev.append(f"Search Console ({ctx.gsc_period}): {round(g['impressions'])} impressions, {round(g['clicks'])} clicks")
    return ev


def _audit(rec: Any, rule: Any, info: dict, cls: dict, pa: dict, g: dict, ctx: ProjectContext) -> dict:
    ptype = cls["type"]
    template = ctx.is_template_issue(rec.rule_id) and rec.rule_id in TEMPLATE_HINT and rec.rule_id not in CONTENT_ONLY
    n = ctx.rule_pages.get(rec.rule_id, 1)
    what = rec.problem or rule.title
    why = rule.description
    cause = "Specific to this page."
    action = rec.fix or rule.fix
    why_action = "It removes the measured problem directly."
    alternatives: list[dict] = []
    risks: list[str] = []
    verify = "Re-crawl the site: the finding disappears from this URL."
    difficulty = rec.difficulty or "moderate"
    adjusted = None
    low_value = ptype in P.ARCHIVES or ptype == "default_content" or info.get("indexable") is False or (info.get("status") or 200) >= 300
    queries = [q["query"] for q in ctx.queries_for(rec.url, 3)]
    kws = [k["keyword"] for k in ctx.keywords_for(rec.url, 3)]
    focus = queries or kws

    if template:
        where_fix = TEMPLATE_HINT.get(rec.rule_id, "a shared template, theme or plugin setting")
        cause = (f"The same issue is on {n} of {ctx.pages_crawled} crawled pages, so it most likely comes from {where_fix}, not from this page's content."
                 + (" Some pages may also have their own instances: check the affected items after the shared fix." if rec.rule_id in MIXED_TEMPLATE else ""))
        action = f"Check {where_fix} first and fix it there once; that should resolve it on up to {n} pages. {rule.fix}"
        why_action = f"One template change fixes {n} pages; editing pages one by one would take {n} edits and be undone by the theme."
        alternatives.append({"option": "Fix each page individually", "why_not": f"{n} separate edits that the shared template would overwrite."})
        verify = f"Re-crawl: the finding should disappear from all {n} pages at once."
        difficulty = "easy" if rec.rule_id in ("viewport_zoom_disabled", "viewport_not_responsive", "lang_missing", "og_missing", "twitter_card_missing") else difficulty

    if rec.rule_id == "thin_content":
        need = P.content_need(ptype, info.get("words"), g.get("impressions"))
        why = need["explanation"]
        if ptype in P.ARCHIVES:
            adjusted = "Not a content problem: an archive page does not need more text."
            action = pa["reason"] if pa["action"] in ("review_indexability", "retain") else "Keep the archive as it is."
            why_action = "Adding text to a listing page does not help visitors; controlling whether it is indexed does."
            alternatives = [{"option": "Add text to the archive", "why_not": "Visitors come for the listed posts, not for filler text."},
                            {"option": "Delete the archive", "why_not": "May break links and navigation; noindex is reversible. Requires your decision."}]
            risks.append("Changing indexability affects how the archive appears in search: confirm nobody relies on it as a landing page.")
            difficulty = "easy"
        elif ptype == "default_content":
            adjusted = "Default CMS content: replacing or removing it is the fix, not expanding it."
            action = ("Decide whether this page should exist. If not, remove it in the CMS (and 301-redirect it if other pages link to it); "
                      "if it should, replace the default text with real content about the business. Nothing is deleted automatically.")
            why_action = "A sample post or page is not real content; making it longer would publish more placeholder text."
            alternatives = [{"option": "Expand the existing text", "why_not": "It is placeholder text with no relation to the business."}]
            risks.append(f"{info.get('inlinks') or 0} internal link(s) point here: update or redirect them if the page is removed.")
            difficulty = "easy"
        elif ptype == "static":
            adjusted = "A static page does not need more text."
            action = "Retain unchanged unless required information is missing (address, contact options, legal details)."
            why_action = "Length is not the measure of a contact or legal page."
            difficulty = "easy"
        elif need["problem"]:
            svc = ", ".join(ctx.services[:3])
            action = (f"Expand the {cls['label'].lower()} with information a visitor needs before getting in touch: what is offered"
                      + (f" (verified services: {svc})" if svc else "") + ", who it is for, how it works, what happens next, and answers to the "
                      "questions searchers ask" + (f" (Search Console queries for this page: {', '.join(queries)})" if queries else "")
                      + ". Use only information the business can verify.")
            why_action = "Improving the page that already matches this topic avoids creating a competing URL."
            alternatives = [{"option": "Create a new, longer page", "why_not": "It would compete with this URL for the same searches."},
                            {"option": "Add generic text to reach a word count", "why_not": "Length without useful information does not satisfy searchers."}]
            if not ctx.services:
                risks.append("No verified services in the Business Profile: content claims must be checked by the owner before publishing.")
            verify = "After publishing, re-crawl (word count and headings) and watch this page's impressions and clicks in Search Console for 4-8 weeks."
        elif need["problem"] is None:
            title = (info.get("title") or rec.url).split("–")[0].split("|")[0].strip()
            adjusted = "The page type could not be determined, so the right action depends on what this page is for."
            action = (f"Decide what “{title}” is for. If it presents a service the business offers, expand it with what the service is, who it "
                      "suits, how it works and how to book, using only verified information, and add an H1 naming the service. If it is a "
                      "supporting article, answer the questions it targets"
                      + (f" ({', '.join(focus)})" if focus else "") + ". If it duplicates another page, consolidate the two.")
            why_action = "Expanding a page without knowing its purpose risks adding text that serves no search intent."
            alternatives = [{"option": "Add generic text to reach a word count", "why_not": "Length without a purpose does not satisfy searchers."}]
            risks.append("Confirm the page's purpose in the Business Profile (verified services) so future analyses can classify it.")
    elif rec.rule_id in SNIPPET_RULES and low_value and not template:
        adjusted = f"Low value on a {cls['label'].lower()}: {pa['reason']}"
        action = f"First decide the page's future ({P.ACTION_LABEL[pa['action']].lower()}). Only if it stays indexable: {rule.fix}"
        why_action = "Polishing the search snippet of a page that should not be indexed (or should not exist) is wasted effort."
        alternatives = [{"option": "Write the snippet now", "why_not": "The effort is lost if the page is noindexed, merged or removed."}]
    elif rec.rule_id in SNIPPET_RULES and focus:
        action = f"{rule.fix} Reflect what searchers look for on this page: {', '.join(focus)}."
        why_action = ("The snippet is what searchers read before clicking; matching it to the queries this page already appears for"
                      if queries else "Matching the snippet to the keywords mapped to this page") + " makes the result more relevant."
        verify = "Re-crawl to confirm the new tag, then compare this page's click-through rate in Search Console after 4-6 weeks."
    elif rec.rule_id in ("h1_missing",) and info:
        topic = focus[0] if focus else (info.get("title") or "").split("|")[0].split("–")[0].strip()
        action = "Add one H1 that states the page's main topic" + (f", e.g. built around “{topic}”" if topic else "") + "."
        why_action = "The H1 tells visitors and search engines what the page is about; the title alone is not visible on the page."
    elif rec.rule_id in ("schema_missing_recommended", "schema_none") and not template:
        fit = {"homepage": "Organization or LocalBusiness", "service": "Service", "location": "LocalBusiness", "blog_post": "Article/BlogPosting",
               "product": "Product"}.get(ptype)
        if fit:
            action = f"Add {fit} structured data that matches what is visible on the page (only facts the page shows)."
        else:
            adjusted = f"Structured data has little to offer on a {cls['label'].lower()}."
            action = "No change needed unless the page type changes."
    if rec.rule_id in ("canonical_missing", "noindex", "canonical_broken", "redirect_chain", "redirect_temporary", "not_https", "url_uppercase",
                       "url_underscores", "url_double_slash"):
        risks.append("Changes indexing or URLs: check the site's existing canonical, redirect and robots set-up first, and approve explicitly.")
    if rec.rule_id in POTENTIAL_RULES:
        risks.append("Not proven: the crawler got no clear answer. Check the URL manually before acting.")
    return {"what": what, "where": f"{rec.url} · {cls['label']}" + (f" · same issue on {n} pages (template)" if template else ""),
            "evidence": _evidence(rec, info, g, ctx), "why": why, "cause": cause, "action": action, "why_this_action": why_action,
            "alternatives": alternatives, "benefit": _benefit(rec, cls, template, n, g), "difficulty": difficulty, "risks": risks, "verify": verify,
            "adjusted": adjusted, "scope": {"level": "template" if template else "page", "pages": n if template else 1}}


def _benefit(rec: Any, cls: dict, template: bool, n: int, g: dict) -> str:
    from ..services.actions import BENEFIT, NO_GUARANTEE

    base = BENEFIT.get(rec.category, "Removes a problem the audit measured.")
    reach = f" Applies to {n} pages at once." if template else ""
    weight = f" This page already gets {round(g['impressions'])} impressions, so improvements are seen." if g.get("impressions") else ""
    value = "" if cls["type"] in P.COMMERCIAL else " Lower business value: this is not a page that brings in customers." if cls["type"] in P.ARCHIVES | {"default_content"} else ""
    return f"{base}{reach}{weight}{value} {NO_GUARANTEE}"


# ------------------------------------------------------------------------------------------------- keyword / competitor / SERP findings
def _finding(rec: Any, info: dict, cls: dict, pa: dict, g: dict, ctx: ProjectContext) -> dict:
    ev = [str(x.get("label", "")) + ": " + str(x.get("value", "")) if isinstance(x, dict) else str(x) for x in (rec.supporting_data or [])][:6]
    if rec.evidence_source:
        ev.append(f"Source: {rec.evidence_source}")
    if g:
        ev.append(f"Search Console ({ctx.gsc_period}): {round(g['impressions'])} impressions, {round(g['clicks'])} clicks for this URL")
    steps = [s for s in (rec.steps or []) if isinstance(s, str)]
    risks = []
    if not ctx.services:
        risks.append("No verified services in the Business Profile: confirm the business offers what this targets before creating content.")
    if info and pa["action"] in ("review_indexability", "manual_review", "review_redirect"):
        risks.append(f"The target page needs attention first: {pa['reason']}")
    return {"what": rec.problem or rec.title, "where": rec.url if rec.url.startswith("http") else f"New content: {rec.url}",
            "evidence": ev or ["No supporting data stored with this finding"], "why": rec.why, "cause": rec.current_situation or "See the evidence.",
            "action": rec.fix + (" Steps: " + " → ".join(steps[:5]) if steps else ""), "why_this_action": rec.why or "",
            "alternatives": [], "benefit": rec.expected_benefit or "Not stated.", "difficulty": rec.difficulty or "moderate", "risks": risks,
            "verify": "Track the related keywords' impressions and positions in Search Console after publishing.", "adjusted": None}


# ------------------------------------------------------------------------------------------------- AI answers
AI_LABELS = ("Location", "Current version", "Suggested version", "Why", "Alternatives considered", "Risks", "How to confirm")


def ai_data(rec: Any, page: Any, ctx: ProjectContext, analysis: dict | None = None) -> dict:
    """The data an AI suggestion is written from (and later checked against): the finding, the page, the project context and the
    deterministic analysis, so the model reasons from the same facts instead of the rule title alone."""
    a = analysis or analyse(rec, page, ctx)
    return {"issue": {"rule": rec.title, "severity": rec.severity, "explanation": rec.why, "standard_fix": rec.fix, "details": rec.details},
            "page": _page_info(page) or {"url": rec.url, "note": "Not in the latest crawl"},
            "page_intelligence": {k: a["page"][k] for k in ("type", "label", "reason", "role", "action", "action_label", "action_reason")},
            "analysis": {k: a.get(k) for k in ("cause", "action", "why_this_action", "adjusted", "risks", "scope")},
            "history": a["history"], "project": ctx.prompt_block(rec.url)}


def ai_quality(rec: Any, page: Any, ctx: ProjectContext) -> dict:
    from . import context as C
    from .quality import validate_ai_text

    blob = " ".join([C.dumps(ai_data(rec, page, ctx)), C.dumps(rec.details or {}), C.dumps(rec.supporting_data or []), rec.problem or "",
                     rec.why or "", rec.current_situation or "", rec.title or ""])
    fix_format = (rec.source or "audit") == "audit"  # keyword/competitor findings carry an AI explanation, not a labelled fix
    return validate_ai_text(rec.ai_suggestion or "", url=rec.url if rec.url.startswith("http") else None, data_blob=blob,
                            required_labels=("Location", "Suggested version") if fix_format else ())


# ------------------------------------------------------------------------------------------------- history and classification
def _history(rec: Any, ctx: ProjectContext) -> dict:
    other_rejects = [r for r in ctx.rejected_by_rule.get(rec.rule_id, []) if r["url"] != rec.url]
    notes = [r["note"] for r in other_rejects if r["note"]][:3]
    out = {"status": rec.status, "verification": rec.verification or None, "own_note": (rec.notes or "").strip()[:300] or None,
           "similar_rejected": len(other_rejects), "rejection_notes": notes, "similar_done": ctx.done_by_rule.get(rec.rule_id, 0)}
    if other_rejects:
        out["message"] = (f"You rejected this kind of recommendation on {len(other_rejects)} other page(s)"
                          + (f" (notes: {'; '.join(notes)})" if notes else "") + ". That is not proof it is wrong here: review it with that in mind.")
    return out


def _classification(rec: Any, a: dict) -> str:
    if rec.status == "verified":
        return "already_implemented"
    if rec.status == "applied":
        return "verification_pending"
    if a["page"]["action"] in ("manual_review",) and (rec.source or "audit") == "audit" and a.get("adjusted"):
        return "manual_review"
    if (rec.source or "audit") in ("keywords", "competitors"):
        return "strategic"
    if (rec.source or "audit") == "serp" or rec.ai_suggestion and (rec.source or "audit") != "audit":
        return "ai_opportunity"
    if rec.rule_id in POTENTIAL_RULES or a["page"].get("confidence") == "low" and a.get("adjusted"):
        return "potential_issue"
    return "confirmed_issue"
