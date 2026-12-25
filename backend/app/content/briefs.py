"""Stage 4 content briefs for any keyword of a project.

The data part is built from project evidence only (keyword research, competitor pages the owner has not rejected, the website's own
pages, the Business Profile) and is labelled as such. An optional AI pass suggests the title, headings and questions; its output is
validated with the Growth Strategy brief rules (``growth_strategy.validate_ai``: no numbers or claims the evidence lacks). When the
provider fails, the AI part says so: it is never replaced by generated-looking text. No word-count targets; nothing is saved or published.

Reused: ``growth_strategy.brief_markdown`` / ``QUALITY`` / ``_title`` / ``validate_ai``, ``keywords.research`` intent rules.
"""
from __future__ import annotations

import json
import re

from sqlalchemy.orm import Session

from ..models import Site, User
from ..text import is_question
from . import links, sources

NA = "Not available"
CONTENT_TYPE = {"informational": "blog_article", "commercial_investigation": "service_page", "transactional": "landing_page",
                "local_commercial": "location_page", "commercial": "service_page", "navigational": "service_page", "branded": "service_page"}
SYSTEM = ("You plan web content for the business in EVIDENCE. Suggest a title, H2 headings (with optional H3s) and the questions "
          "searchers ask, based only on the keyword, the secondary keywords, the competitor topics (topics only, never their wording) and the "
          "business's own services. No numbers, prices, awards or claims that EVIDENCE does not contain. No word-count targets. JSON only.")


def _gap_topics(items: list[dict]) -> list[str]:
    out = []
    for it in items:
        m = re.search(r"does not mention:\s*(.+)$", it.get("text") or "")
        if m:
            out += [t.strip() for t in m.group(1).split(";") if t.strip()]
    return list(dict.fromkeys(out))[:10]


def recommend_type(ev: dict) -> tuple[str, str]:
    """(content type key, why) from the keyword's intent and what the business is recorded to offer."""
    k = ev["keyword"]
    intent = k.get("intent") or "informational"
    if k.get("mapped_page"):
        return "page_optimization", f"Your page {k['mapped_page']} already targets this search: improve it rather than writing a competing page."
    ctype = CONTENT_TYPE.get(intent, "blog_article")
    if ctype == "location_page" and not sources.of_kind(ev, "location"):
        ctype = "service_page"
    if ctype in ("service_page", "landing_page") and not sources.of_kind(ev, "service", "product"):
        return "blog_article", "No service is recorded for this business, so an informational article is the safe choice."
    return ctype, f"{k.get('intent_label') or intent} intent ({k.get('intent_source')}) usually needs a {sources.CONTENT_TYPES[ctype].lower()}."


def data_brief(ev: dict, site: Site) -> dict:
    from ..services import growth_strategy as gs

    k = ev["keyword"]
    primary = k["keyword"]
    secondary = k.get("secondary") or []
    ctype, why = recommend_type(ev)
    comp = sources.of_kind(ev, "competitor_page")
    gaps = _gap_topics(comp)
    questions = [q for q in secondary if is_question(q)][:8]
    topics = list(dict.fromkeys([gs._title(s) for s in secondary if s not in questions] + gaps))[:8]
    outline = [{"h2": t, "h3": []} for t in topics]
    if questions:
        outline.append({"h2": "Frequently asked questions", "h3": [gs._title(q.rstrip("?")) + "?" for q in questions]})
    draft_url = k.get("mapped_page") or f"{site.url.rstrip('/')}/{re.sub(r'[^a-z0-9]+', '-', primary.lower()).strip('-')}/"
    rel = links.related_pages(ev["pages"], " ".join([primary, *secondary[:3]]), exclude=draft_url, limit=4)
    link_rows = [{"from": "this page", "to": r["url"], "anchor": next((p.get("h1") or p.get("title") for p in ev["pages"] if p["url"] == r["url"]), primary) or primary,
                  "why": f"related page of this website ({', '.join(r['shared'])})"} for r in rel]
    link_rows += [{"from": r["url"], "to": "this page", "anchor": primary, "why": "the related page links on to the new content"} for r in rel[:2]]
    c = links.contact_page(ev["pages"])
    commercial = ctype in ("service_page", "landing_page", "location_page", "product_description") or (
        ctype == "page_optimization" and k.get("intent") not in ("informational", None))
    if c and commercial:
        link_rows.append({"from": "this page", "to": c["url"], "anchor": "Contact us", "why": "the next step for a visitor ready to act"})
    confirm = []
    services = sources.of_kind(ev, "service", "product")
    if commercial and not any(links.relevance(sources.stems(primary), {"title": s["text"], "url": ""})[1] for s in services):
        confirm.append(f"Confirm the business offers “{primary}”: none of the recorded services matches it.")
    if ctype == "location_page":
        confirm.append("Confirm the business serves this area before publishing.")
    confirm += [f"{s['text']} was detected on the website but not confirmed by the owner." for s in services if not s["verified"]][:3]
    audience = [i["text"] for i in sources.of_kind(ev, "audience")]
    return {
        "id": f"cs:{re.sub(r'[^a-z0-9]+', '-', primary.lower())[:60]}", "title": gs._title(primary), "target_url": k.get("mapped_page"),
        "suggested_url": draft_url, "content_type": sources.CONTENT_TYPES.get(ctype, "Improve the existing page"), "content_type_key": ctype,
        "content_type_reason": why, "primary_keyword": primary, "supporting_keywords": secondary,
        "search_intent": f"{k.get('intent_label') or k.get('intent')} ({k.get('intent_source')})",
        "target_audience": audience or [f"{NA}: add the target audience to the Business Profile."],
        "objective": f"Win enquiries from people looking for “{primary}”" if commercial else f"Answer “{primary}” and lead readers to the related service",
        "h1": gs._title(primary), "outline": outline, "questions": questions,
        "questions_note": None if questions else "No question searches were recorded for this topic.", "topics": topics,
        "internal_links": link_rows, "cta": {"text": "Request a quote" if commercial else "Read about the service", "destination": c["url"] if c else NA},
        "competitor_gaps": [{"competitor": i.get("competitor"), "page": i.get("url"), "gap": i["text"]} for i in comp],
        "competitor_insights": [f"{i.get('competitor')}: {i['text']}" for i in comp][:6] or [f"{NA}: no competitor pages observed for this search."],
        "facts_to_confirm": confirm, "quality_requirements": gs.QUALITY, "missing": ev["missing"],
        "note": "Built from project data (no AI). A brief for a human writer: nothing is written or published automatically.",
    }


async def ai_suggestions(db: Session, user: User, b: dict, ev: dict, provider: str | None, model: str | None) -> dict:
    from ..ai_providers.errors import AIConfigError, AIError
    from ..services import growth_strategy as gs
    from .generate import ContentError, ask_json, prompt_data

    data = {"primary_keyword": b["primary_keyword"], "secondary": b["supporting_keywords"], "intent": b["search_intent"],
            "content_type": b["content_type"], "current_outline": b["outline"], **prompt_data(ev, max_pages=15)}
    prompt = ("Suggest a better title, up to 6 H2 headings (each with up to 5 H3s) and up to 8 questions for this brief.\nReply with JSON only: "
              '{"title": str, "outline": [{"h2": str, "h3": [str]}], "questions": [str]}\n\nDATA (JSON):\n'
              + json.dumps(data, ensure_ascii=False, default=str)[:20000])
    try:
        parsed, meta = await ask_json(db, user, "content_brief_ai", prompt, system=SYSTEM, provider=provider, model=model, max_tokens=1500)
    except AIConfigError as exc:
        return {"status": "unavailable", "error": str(exc)}
    except (AIError, ContentError) as exc:
        return {"status": "failed", "error": f"The AI provider failed: {exc}"}
    facts = sources.grounding(ev)
    out, dropped, ok = gs.validate_ai(parsed, b, facts)
    from ..keywords.insights import _numbers

    title = parsed.get("title") if isinstance(parsed.get("title"), str) else None
    if title and (len(title) > 90 or not _numbers(title) <= _numbers(facts) or (gs.CLAIM.search(title) and not gs.CLAIM.search(facts))):
        title, dropped = None, dropped + 1
    from ..ai_providers import runs as ai_runs

    ai_runs.annotate(meta.get("run_uid"), {"schema_valid": ok, "no_unsupported_claims": dropped == 0})
    if not ok:
        return {**meta, "status": "rejected", "error": "The AI reply was not in the expected format; nothing was used."}
    return {**meta, "status": "ok", "title": title, **out, "dropped": dropped, "label": "AI suggestions: review each one",
            "note": f"{dropped} suggestion(s) were removed (numbers or claims not in the evidence, or badly formed)." if dropped else None}


async def build(db: Session, site: Site, user: User, *, keyword: str, use_ai: bool = False, provider: str | None = None,
                model: str | None = None) -> dict:
    from ..services import growth_strategy as gs
    from .generate import ContentError

    ev = sources.gather(db, site, keyword=keyword)
    block = sources.blockers(ev, "brief")
    if block:
        raise ContentError("Not enough project evidence for a brief: " + " ".join(block), 422, block)
    b = data_brief(ev, site)
    b["ai"] = await ai_suggestions(db, user, b, ev, provider, model) if use_ai else {"status": "not_requested"}
    md = gs.brief_markdown(b)
    if b["ai"].get("status") == "ok":
        a = b["ai"]
        md += "\n\n## AI suggestions (review each one)\n" + (f"- Title: {a['title']}\n" if a.get("title") else "") + "".join(
            f"- H2: {o['h2']}\n" + "".join(f"  - H3: {h}\n" for h in o["h3"]) for o in a["outline"]) + "".join(f"- Question: {q}\n" for q in a["questions"])
    db.rollback()
    return {"brief": b, "markdown": md}


__all__ = ["build", "data_brief", "recommend_type"]
