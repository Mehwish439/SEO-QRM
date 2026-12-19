"""AI recommendations for one synced WordPress page, grounded in the platform's own data.

DATA sent to the user's configured AI provider (routing task ``page_optimizer``; local Ollama works): the page as stored in
WordPress (title, SEO metadata, headings, paragraphs, images, internal links), the latest single-page audit and site-crawl issues
for the URL, the page's Search Console queries (28 days), matching keyword-research rows, a saved SERP analysis for the target
keyword, the project's competitors, the rule-based search intent and other pages it could link to.

Every returned item is checked before it is stored: the type must be supported, the current value must be what the page really
contains (the measured value replaces the model's quote), internal-link targets must be synced pages of the same site, the
suggestion must be safe text and differ from the current value. Evidence attached to a recommendation is built from measured data,
not from the model; what is not available (search volume, keyword difficulty...) is listed as unavailable. Nothing is published.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..ai_providers import runs as ai_runs
from ..integrations import ai
from ..keywords.research import classify_intent
from ..models import Issue, Keyword, OptChange, SerpReport, Site, WpPage
from ..optimization import optimizer, workflow
from ..optimization.opportunities import norm_url
from . import audit as wp_audit
from . import content as wp_content
from . import seo_plugins

TYPES: dict[str, dict] = {
    "title": {"label": "SEO title", "field": "seo.title", "rules": ("title_missing", "title_too_long", "title_too_short", "title_multiple"),
              "guide": "30-60 characters, main keyword near the start"},
    "meta_description": {"label": "Meta description", "field": "seo.description",
                         "rules": ("description_missing", "description_too_long", "description_too_short", "description_multiple"),
                         "guide": "120-155 characters, a clear benefit and the keyword"},
    "h1": {"label": "H1 heading", "field": "post.title", "rules": ("h1_missing", "h1_multiple"), "guide": "one clear H1 under 70 characters"},
    "heading": {"label": "Subheading (H2-H6)", "field": "content", "rules": ("heading_skipped",), "guide": "descriptive subheading"},
    "paragraph": {"label": "Paragraph", "field": "content", "rules": ("thin_content",),
                  "guide": "rewrite one existing paragraph; plain text, optional <a href>, <strong>, <em>"},
    "alt_text": {"label": "Image alt text", "field": "content", "rules": ("img_alt_missing",), "guide": "describe the image in under 125 characters"},
    "internal_link": {"label": "Internal link", "field": "content", "rules": (), "guide": "link words already in a paragraph to a relevant page"},
    "canonical": {"label": "Canonical URL", "field": "seo.canonical",
                  "rules": ("canonical_missing", "canonical_invalid", "canonical_multiple", "canonicalised"),
                  "guide": "only when the audit shows a canonical problem; absolute https URL on this site"},
}
CONFIDENCE = ("low", "medium", "high")
MAX_RECS = 8


class RecommendError(ValueError):
    pass


def _clip(v: Any, n: int) -> str:
    return str(v or "").strip()[:n]


def page_data(db: Session, site: Site, page: WpPage) -> dict:
    """Measured facts about the page (also used to validate the AI's answer)."""
    a = wp_content.analyse(page.content_raw or "", (page.link or site.url).rstrip("/"))
    audit = page.audit or {}
    public = audit.get("public") or {}
    crawl_page = optimizer.latest_page(db, site, page.link) if page.link else None
    crawl_issues = []
    if crawl_page is not None:
        crawl_issues = [{"rule_id": r, "severity": s} for r, s in db.execute(
            select(Issue.rule_id, Issue.severity).where(Issue.crawl_id == crawl_page.crawl_id, Issue.page_id == crawl_page.id))]
    queries = optimizer.page_queries(db, site.id, page.link, 15) if page.link else []
    seo = page.seo or {}
    images = [dict(i, location="content") for i in page.images or []]
    fm = page.featured_media or {}
    if fm.get("id") and fm.get("src"):
        images.append({"src": fm["src"], "alt": fm.get("alt"), "media_id": fm["id"], "location": "featured"})
    return {
        "url": page.link, "wp_type": page.wp_type, "status": page.status, "wp_title": page.title,
        "seo_title": seo_plugins.current(seo, "title") or public.get("title"),
        "meta_description": seo_plugins.current(seo, "description") or public.get("meta_description"),
        "canonical": seo_plugins.current(seo, "canonical") or public.get("canonical"), "robots": seo_plugins.current(seo, "robots"),
        "public_h1": public.get("h1"), "headings": a["headings"], "paragraphs": a["paragraphs"][:60], "images": images[:60],
        "internal_links": a["internal_links"][:100], "word_count": a["word_count"], "categories": page.categories, "tags": page.tags,
        "audit_score": audit.get("score"), "audit_issues": [{"rule_id": i["rule_id"], "severity": i["severity"], "title": i["title"]}
                                                            for i in audit.get("issues") or []],
        "crawl_score": crawl_page.score if crawl_page is not None else None, "crawl_issues": crawl_issues,
        "search_console_queries_28d": queries, "seo_plugin": seo.get("plugin"), "seo_writable": seo.get("writable") or [],
    }


def _keywords(db: Session, site: Site, terms: list[str]) -> list[dict]:
    rows = db.scalars(select(Keyword).where(Keyword.site_id == site.id).limit(2000)).all()
    want = {t.lower() for t in terms if t}
    words = {w for t in want for w in re.findall(r"\w{4,}", t)}
    out = []
    for k in rows:
        kw = k.keyword.lower()
        if kw in want or (words and any(w in kw for w in words)):
            m = k.metrics or {}
            out.append({"keyword": k.keyword, "source": k.source, "intent": k.intent, "volume": m.get("volume"),
                        "difficulty": m.get("difficulty"), "metrics_source": m.get("volume_source") or m.get("source") or k.source})
    return out[:25]


def _serp(db: Session, site: Site, terms: list[str]) -> dict | None:
    for t in terms:
        r = db.scalar(select(SerpReport).where(SerpReport.site_id == site.id, func.lower(SerpReport.keyword) == t.lower())
                      .order_by(SerpReport.id.desc()))
        if r is not None:
            res = r.result or {}
            top = [{"position": x.get("position"), "url": x.get("url"), "title": x.get("title")} for x in (res.get("results") or [])[:10]
                   if isinstance(x, dict)]
            return {"keyword": r.keyword, "country": r.country, "collected_at": r.collected_at.isoformat() if r.collected_at else None,
                    "top_results": top}
    return None


def link_candidates(db: Session, page: WpPage) -> list[dict]:
    rows = db.scalars(select(WpPage).where(WpPage.connection_id == page.connection_id, WpPage.id != page.id, WpPage.status == "publish",
                                           WpPage.removed_at.is_(None)).limit(400)).all()
    linked = {norm_url(x["url"]) for x in page.internal_links or []}
    return [{"url": r.link, "title": r.title} for r in rows if r.link and norm_url(r.link) not in linked][:80]


def build_context(db: Session, site: Site, page: WpPage) -> dict:
    facts = page_data(db, site, page)
    terms = [q["query"] for q in facts["search_console_queries_28d"][:5]]
    kws = _keywords(db, site, terms + [page.title])
    serp = _serp(db, site, terms + [k["keyword"] for k in kws[:3]])
    from ..services.competitors import active_competitors
    comps = [{"name": c.name, "domain": c.domain, "kind": c.kind, "services": c.services}
             for c in active_competitors(db, site.id, 10)]
    candidates = link_candidates(db, page)
    unavailable = []
    if not facts["search_console_queries_28d"]:
        unavailable.append("Search Console queries: Not available (no Search Console data stored for this URL)")
    if not any(k.get("volume") is not None for k in kws):
        unavailable.append("Search volume: Not available (no keyword data with volume for this page's topics)")
    unavailable.append("Keyword difficulty: Not available (no free source; not estimated)")
    if serp is None:
        unavailable.append("SERP analysis: Not available (no saved SERP report for this page's keywords)")
    if not comps:
        unavailable.append("Competitors: Not available (none saved for this project)")
    if facts["audit_score"] is None:
        unavailable.append("Single-page audit: Not available (the public page could not be audited)")
    return {"page": facts, "keyword_research": kws, "serp": serp, "competitors": comps, "internal_link_candidates": candidates,
            "unavailable": unavailable}


def build_prompt(ctx: dict, note: str = "") -> str:
    types = "\n".join(f"- {k}: {v['label']} ({v['guide']})" for k, v in TYPES.items())
    fmt = ('{"recommendations": [{"type": "title", "current_value": "exact current text from DATA", "suggested_value": "...", '
           '"target_keyword": "...", "reason": "why, citing DATA", "expected_benefit": "qualitative, no numbers not in DATA", '
           '"risks": "...", "confidence": "low|medium|high", "evidence": ["DATA item you relied on"], '
           '"details": {"level": 2, "image_src": "...", "anchor": "...", "target_url": "...", "paragraph": "exact paragraph text"}}]}')
    return (f"TASK: Recommend up to {MAX_RECS} specific changes to this WordPress page. Allowed types:\n{types}\n"
            "Rules: every recommendation names one element of THIS page; current_value must be copied verbatim from DATA (for heading "
            "give details.level; for paragraph copy one paragraph exactly; for alt_text give details.image_src; for internal_link give "
            "details.paragraph (exact), details.anchor (words already in that paragraph) and details.target_url (only from "
            "internal_link_candidates)). Do not invent search volume, difficulty, rankings, traffic or results; when a figure is not in "
            "DATA say it is not available. Use only facts present in DATA (no invented prices, awards, locations or guarantees). "
            "Prefer changes that fix audit issues or match the Search Console queries. Skip anything already good.\n"
            + (f"NOTE FROM USER: {note[:500]}\n" if note else "")
            + f"Return ONLY JSON: {fmt}\n\nDATA (JSON):\n" + json.dumps(ctx, ensure_ascii=False, default=str)[:24000])


def _find(items: list, pred) -> Any:
    hits = [x for x in items if pred(x)]
    return hits[0] if len(hits) == 1 else None


def validate(item: dict, facts: dict, candidates: list[dict], site: Site) -> tuple[dict | None, str | None]:
    """A clean recommendation from one AI item, or (None, reason it was dropped)."""
    if not isinstance(item, dict):
        return None, "not an object"
    t = item.get("type")
    if t not in TYPES:
        return None, f"unsupported type {t!r}"
    d = item.get("details") if isinstance(item.get("details"), dict) else {}
    sug = str(item.get("suggested_value") or "").strip()
    out: dict[str, Any] = {"type": t, "details": {"wp_field": TYPES[t]["field"]}}
    try:
        if t in ("title", "meta_description", "h1"):
            cur = facts["seo_title"] if t == "title" else facts["meta_description"] if t == "meta_description" else (facts["public_h1"] or facts["wp_title"])
            sug = wp_content.clean_plain(sug, TYPES[t]["label"], 300 if t != "meta_description" else 400)
            if t == "h1":
                content_h1 = [h for h in facts["headings"] if h["level"] == 1]
                if content_h1:  # the H1 is in the content, not the theme's title
                    out["details"].update(wp_field="content", level=1)
                    cur = content_h1[0]["text"] if len(content_h1) == 1 else None
                    if cur is None:
                        return None, "the content has several H1 headings"
                elif facts["public_h1"] and wp_content.norm(facts["public_h1"]) != wp_content.norm(facts["wp_title"]):
                    return None, "the theme's H1 is not the WordPress title, so it cannot be changed through the post title"
        elif t == "heading":
            level = int(d.get("level") or 0)
            h = _find(facts["headings"], lambda x: x["level"] == level and wp_content.norm(x["text"]) == wp_content.norm(item.get("current_value")))
            if not 2 <= level <= 6 or h is None:
                return None, "the heading is not on the page (or not unique)"
            cur = h["text"]
            sug = wp_content.clean_plain(sug, "heading", 300)
            out["details"]["level"] = level
        elif t == "paragraph":
            cur = _find(facts["paragraphs"], lambda p: wp_content.norm(p) == wp_content.norm(item.get("current_value")))
            if cur is None:
                return None, "the paragraph is not on the page (or not unique)"
            sug = wp_content.clean_inline(sug)
            out["details"]["paragraph"] = cur
        elif t == "alt_text":
            img = _find(facts["images"], lambda i: i["src"] == d.get("image_src"))
            if img is None:
                return None, "the image is not on the page"
            cur = img.get("alt")
            sug = wp_content.clean_plain(sug, "alt text", 200)
            out["details"].update(image_src=img["src"], media_id=img.get("media_id"), location=img["location"])
            if img["location"] == "featured":
                out["details"]["wp_field"] = "media"
        elif t == "internal_link":
            target = _find(candidates, lambda c: norm_url(c["url"]) == norm_url(str(d.get("target_url") or "")))
            para = _find(facts["paragraphs"], lambda p: wp_content.norm(p) == wp_content.norm(d.get("paragraph")))
            anchor = wp_content.clean_plain(str(d.get("anchor") or ""), "anchor text", 120)
            if target is None:
                return None, "the link target is not a synced page of this site"
            if para is None or anchor.lower() not in para.lower():
                return None, "the anchor is not verbatim in a paragraph of the page"
            start = para.lower().find(anchor.lower())
            anchor = para[start:start + len(anchor)]
            cur = para
            sug = para[:start] + f'<a href="{target["url"]}">{anchor}</a>' + para[start + len(anchor):]
            out["details"].update(paragraph=para, anchor=anchor, target_url=target["url"], target_title=target["title"])
        elif t == "canonical":
            cur = facts["canonical"]
            sug = sug.strip()
            p = urlsplit(sug)
            if p.scheme != "https" or p.netloc.lower().removeprefix("www.") != urlsplit(site.url).netloc.lower().removeprefix("www."):
                return None, "the canonical must be an https URL on this site"
            if not any(i["rule_id"] in TYPES["canonical"]["rules"] for i in facts["audit_issues"] + facts["crawl_issues"]):
                return None, "no canonical problem was measured on this page"
    except wp_content.ContentError as exc:
        return None, str(exc)
    except (TypeError, ValueError) as exc:
        return None, f"invalid details ({exc})"
    if wp_content.norm(sug) == wp_content.norm(cur):
        return None, "the suggestion is the same as the current value"
    conf = str(item.get("confidence") or "medium").lower()
    out.update(current=cur, suggested=sug, target_keyword=_clip(item.get("target_keyword"), 300) or None,
               reason=_clip(item.get("reason"), 2000), expected_benefit=_clip(item.get("expected_benefit"), 1000),
               risks=_clip(item.get("risks"), 1000), confidence=conf if conf in CONFIDENCE else "medium",
               ai_evidence=[_clip(e, 300) for e in item.get("evidence") or [] if e][:6] if isinstance(item.get("evidence"), list) else [])
    return out, None


def measured_evidence(rec: dict, facts: dict, kws: list[dict]) -> list[dict]:
    ev = []
    rules = TYPES[rec["type"]]["rules"]
    for src, issues in (("Single-page audit", facts["audit_issues"]), ("Latest site crawl", facts["crawl_issues"])):
        for i in issues:
            if i["rule_id"] in rules:
                ev.append({"label": i.get("title") or i["rule_id"], "value": i["severity"], "source": src, "kind": "measured"})
    if rec["current"] is not None and rec["type"] in ("title", "meta_description", "h1", "heading", "alt_text"):
        ev.append({"label": "Current length", "value": f"{len(rec['current'])} characters", "source": "WordPress", "kind": "measured"})
    if rec["type"] == "alt_text" and not rec["current"]:
        ev.append({"label": "Alt attribute", "value": "missing or empty", "source": "WordPress content", "kind": "measured"})
    kw = (rec.get("target_keyword") or "").lower()
    for q in facts["search_console_queries_28d"]:
        if kw and q["query"].lower() == kw:
            ev.append({"label": f"“{q['query']}” in Search Console (28 days)", "value": f"{q['impressions']} impressions, {q['clicks']} clicks, "
                       f"avg. position {q['position'] if q['position'] is not None else 'Not available'}", "source": "Google Search Console", "kind": "measured"})
    for k in kws:
        if kw and k["keyword"].lower() == kw and k.get("volume") is not None:
            ev.append({"label": f"Search volume for “{k['keyword']}”", "value": k["volume"], "source": f"Keyword research ({k['metrics_source']})", "kind": "measured"})
    return ev


def _base_raw(page: WpPage, field: str, rec: dict) -> str | None:
    """The value stored in WordPress for the field when the recommendation was made (the conflict check compares against it)."""
    if field.startswith("seo."):
        return seo_plugins.current(page.seo or {}, field.split(".", 1)[1])
    if field == "post.title":
        return page.title
    if field == "media":
        return (page.featured_media or {}).get("alt")
    return None


def _target_key(rec: dict) -> str:
    d = rec["details"]
    raw = {"heading": f"{d.get('level')}|{wp_content.norm(rec['current'])}", "paragraph": wp_content.norm(rec["current"]),
           "alt_text": d.get("image_src") or "", "internal_link": f"{norm_url(d.get('target_url') or '')}"}.get(rec["type"], "")
    if rec["type"] == "h1" and d.get("wp_field") == "content":
        raw = "content-h1"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


async def analyze(db: Session, site: Site, user, page: WpPage, *, note: str = "", provider: str | None = None, model: str | None = None) -> dict:
    from ..ai_providers import manager as ai_manager

    if page.site_id != site.id:
        raise RecommendError("This page belongs to another project.")
    ctx = build_context(db, site, page)
    cfg = ai_manager.resolve(db, user, "page_optimizer", provider, model)
    prompt = build_prompt(ctx, note)
    raw = await ai.complete(cfg, prompt, max_tokens=6000)
    try:
        items = optimizer._parse_json(raw).get("recommendations")  # noqa: SLF001 - shared JSON extraction
    except optimizer.OptimizerError:
        raw = await ai.complete(cfg, prompt + "\n\nYour previous answer was not valid JSON. Reply with the JSON object only.", max_tokens=6000)
        try:
            items = optimizer._parse_json(raw).get("recommendations")  # noqa: SLF001
        except optimizer.OptimizerError as exc:
            raise RecommendError(str(exc)) from exc
    if not isinstance(items, list):
        raise RecommendError("The AI provider's answer has no 'recommendations' list; nothing was saved.")
    provider_name = f"{cfg.get('provider')}:{cfg.get('model')}"
    facts, writable = ctx["page"], set(ctx["page"]["seo_writable"])
    created, updated, dropped = [], [], []
    open_rows = db.scalars(select(OptChange).where(OptChange.wp_page_id == page.id,
                                                   OptChange.status.in_(("suggested", "under_review", "approved")))).all()
    by_key = {(c.element, (c.details or {}).get("target_key")): c for c in open_rows}
    for it in items[:MAX_RECS * 2]:
        rec, why = validate(it, facts, ctx["internal_link_candidates"], site)
        if rec is None:
            dropped.append({"type": it.get("type") if isinstance(it, dict) else None, "reason": why})
            continue
        field = rec["details"]["wp_field"]
        seo_field = field.split(".", 1)[1] if field.startswith("seo.") else None
        if seo_field and seo_field not in writable:
            rec["details"]["publishable"] = False
            rec["details"]["publish_blocker"] = (page.seo or {}).get("not_writable", {}).get(seo_field) or "This field cannot be written on this site."
        elif field == "content" and wp_audit.page_builder(page.audit):
            rec["details"]["publishable"] = False
            rec["details"]["publish_blocker"] = wp_audit.BUILDER_BLOCKER.format(builder=wp_audit.page_builder(page.audit))
        elif not (page.seo or {}).get("raw_content_available", True) and field in ("content", "post.title"):
            rec["details"]["publishable"] = False
            rec["details"]["publish_blocker"] = "The WordPress user cannot read this page in edit mode, so it cannot be changed safely."
        else:
            rec["details"]["publishable"] = True
        intent = classify_intent(rec["target_keyword"]).get("intent") if rec.get("target_keyword") else None
        key = _target_key(rec)
        details = {**rec["details"], "target_key": key, "search_intent": intent, "expected_benefit": rec["expected_benefit"],
                   "risks": rec["risks"], "confidence": rec["confidence"], "ai_evidence": rec["ai_evidence"],
                   "evidence": measured_evidence(rec, facts, ctx["keyword_research"]), "unavailable": ctx["unavailable"],
                   "wp_base": {"modified_gmt": page.modified_gmt, "value": rec["current"], "raw": _base_raw(page, field, rec)},
                   "wp_type": page.wp_type, "wp_id": page.wp_id,
                   "source_url": page.link}
        existing = by_key.get((rec["type"], key))
        if existing is not None:
            if wp_content.norm(existing.proposed_value) == wp_content.norm(rec["suggested"]):
                dropped.append({"type": rec["type"], "reason": "an identical recommendation is already open"})
                continue
            existing.proposed_value, existing.rationale, existing.original_value = rec["suggested"], rec["reason"], rec["current"]
            existing.details, existing.target_query, existing.ai_provider = details, rec["target_keyword"], provider_name
            for k, v in ai_runs.change_fields().items():
                setattr(existing, k, v)
            workflow.bump_version(db, existing, None, f"the AI ({provider_name}) revised the suggestion")
            workflow.record_version(db, existing, "proposed", rec["suggested"], None, f"Revised by {provider_name}")
            updated.append(existing.id)
            continue
        ch = OptChange(site_id=site.id, url=page.link or site.url, element=rec["type"], original_value=rec["current"], proposed_value=rec["suggested"],
                       rationale=rec["reason"], target_query=rec["target_keyword"], high_impact=rec["type"] == "canonical", status="suggested",
                       source="ai", ai_provider=provider_name, created_by=user.id, details=details, wp_page_id=page.id, version=1,
                       **ai_runs.change_fields())
        db.add(ch)
        db.flush()
        workflow.record_version(db, ch, "original", rec["current"], None, "Value stored in WordPress when analysed")
        workflow.record_version(db, ch, "proposed", rec["suggested"], None, f"Suggested by {provider_name}")
        workflow.log(db, site.id, "change", ch.id, "created", user.id, None, "suggested", f"WordPress recommendation by {provider_name}")
        by_key[(rec["type"], key)] = ch
        created.append(ch.id)
    from ..models import utcnow

    page.analyzed_at = utcnow()
    return {"created": created, "updated": updated, "dropped": dropped, "ai_provider": provider_name, "unavailable": ctx["unavailable"]}
