"""AI Page Optimizer and internal-link finder.

The optimizer asks the user's configured AI provider (routing from ``ai_providers.manager``) for replacement text for one
element of one page, grounded in the crawl and Search Console data for that page. The output is stored as a *suggested*
change with variations A/B/C; nothing is published. Text metrics (length, query coverage) are measured on the text itself.

Internal-link suggestions are found without AI: phrases the target page is searched for (its Search Console queries, its H1
and title) are looked up in the live paragraphs of other pages that do not link to it yet; the exact paragraph and anchor
are returned for approval.
"""
from __future__ import annotations

import json
import re
from datetime import timedelta

import lxml.html
from lxml import etree
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..ai_providers import runs as ai_runs
from ..crawler.fetcher import Fetcher
from ..integrations import ai
from ..models import Crawl, GscRow, Link, OptChange, OptOpportunity, OptVariation, Page, Site
from ..text import content_tokens, stem, tokens
from . import workflow
from .opportunities import norm_url

ELEMENTS: dict[str, dict] = {
    "title": {"label": "Title tag", "min": 30, "max": 60, "unit": "characters",
              "guide": "30-60 characters, the main query near the start, keep the brand suffix if the current title has one"},
    "meta_description": {"label": "Meta description", "min": 120, "max": 155, "unit": "characters",
                         "guide": "120-155 characters, a clear benefit and a call to action, include the main query naturally"},
    "h1": {"label": "H1 heading", "min": 10, "max": 70, "unit": "characters", "guide": "one clear H1 under 70 characters that matches the page topic"},
    "intro": {"label": "Introduction paragraph", "min": 40, "max": 120, "unit": "words",
              "guide": "40-120 words that answer the main query directly in the first two sentences"},
    "faq": {"label": "FAQ section", "min": 3, "max": 6, "unit": "questions",
            "guide": "3-6 questions people search for, each answered in 2-3 sentences using only facts from the page"},
}
TYPE_ELEMENT = {"title": "title", "meta_description": "meta_description", "headings": "h1", "low_ctr": "title", "impressions_no_clicks": "meta_description",
                "query_not_targeted": "title", "striking_distance": "title", "thin_content": "intro", "declining_page": "title", "declining_query": "title"}
LABELS = ("A", "B", "C", "D", "E")
_PARA_MIN_WORDS = 8


class OptimizerError(ValueError):
    pass


# ----------------------------------------------------------------------------- page context
def latest_page(db: Session, site: Site, url: str) -> Page | None:
    crawl_id = db.scalar(select(Crawl.id).where(Crawl.site_id == site.id, Crawl.competitor_id.is_(None), Crawl.status == "completed")
                         .order_by(Crawl.id.desc()))
    if crawl_id is None:
        return None
    want = norm_url(url)
    for p in db.scalars(select(Page).where(Page.crawl_id == crawl_id, Page.is_html.is_(True))):
        if norm_url(p.url) == want:
            return p
    return None


def page_queries(db: Session, site_id: int, url: str, limit: int = 10) -> list[dict]:
    hi = db.scalar(select(func.max(GscRow.day)).where(GscRow.site_id == site_id, GscRow.dataset == "query_page"))
    if hi is None:
        return []
    want = norm_url(url)
    rows = db.execute(select(GscRow.page, GscRow.query, func.sum(GscRow.clicks), func.sum(GscRow.impressions),
                             func.sum(GscRow.position * GscRow.impressions) / func.nullif(func.sum(GscRow.impressions), 0))
                      .where(GscRow.site_id == site_id, GscRow.dataset == "query_page", GscRow.query.isnot(None),
                             GscRow.day.between(hi - timedelta(days=27), hi))
                      .group_by(GscRow.page, GscRow.query)).all()
    out = [{"query": q, "clicks": round(c or 0), "impressions": round(i or 0), "position": round(p, 1) if p else None}
           for pg, q, c, i, p in rows if norm_url(pg) == want]
    return sorted(out, key=lambda r: -r["impressions"])[:limit]


def current_value(page: Page | None, element: str) -> str | None:
    if page is None:
        return None
    if element == "title":
        return page.title
    if element == "meta_description":
        return page.meta_description
    if element == "h1":
        return page.h1
    return None


# ----------------------------------------------------------------------------- live paragraphs
async def fetch_paragraphs(url: str) -> list[dict]:
    """The page's content paragraphs as served now: [{text, linked_urls}] (navigation, header, footer and forms excluded)."""
    async with Fetcher(timeout_s=20, retries=1) as f:
        res = await f.fetch_following(url)
    if res.status != 200 or not res.body:
        raise OptimizerError(f"Could not read {url} (HTTP {res.status or res.error}).")
    return paragraphs_from_html(res.body, res.final_url or url)


def paragraphs_from_html(body: bytes, base_url: str) -> list[dict]:
    doc = lxml.html.fromstring(body, base_url=base_url)
    etree.strip_elements(doc, "script", "style", "noscript", "template", "svg", "nav", "header", "footer", "aside", "form", with_tail=False)
    doc.make_links_absolute(base_url, resolve_base_href=True)
    out, seen = [], set()
    for p in doc.iter("p", "li"):
        text = re.sub(r"\s+", " ", p.text_content()).strip()
        if len(text.split()) < _PARA_MIN_WORDS or text in seen:
            continue
        linked_text = " ".join(a.text_content() for a in p.iter("a"))
        if len(re.sub(r"\s+", "", linked_text)) > 0.5 * len(re.sub(r"\s+", "", text)):
            continue  # mostly links: a menu or link list, even when the theme does not use <nav>
        seen.add(text)
        out.append({"text": text, "tag": p.tag, "linked_urls": [norm_url(a.get("href")) for a in p.iter("a") if a.get("href")],
                    "linked_text": linked_text.lower()})
    return out


def first_intro(paras: list[dict]) -> str | None:
    """The first real paragraph: a <p> of at least 20 words."""
    return next((p["text"] for p in paras if p.get("tag", "p") == "p" and len(p["text"].split()) >= 20), None)


# ----------------------------------------------------------------------------- AI variations
_NUMBER = re.compile(r"(?<![\w.])[$€£]?\d[\d,.]*\s?(?:%|percent|x\b|\+)?")


def unsupported_numbers(value: str, grounding: str) -> list[str]:
    """Numbers in the AI text (percentages, prices, counts, years) that do not appear in the page data it was given."""
    have = {re.sub(r"[\s,]", "", m.group()).rstrip(".").lower() for m in _NUMBER.finditer(grounding or "")}
    out: list[str] = []
    for m in _NUMBER.finditer(re.sub(r"\b24\s?/\s?7\b", " ", value or "")):  # "24/7" is a phrase, not a claim
        n = re.sub(r"[\s,]", "", m.group()).rstrip(".").lower()
        bare = n.strip("$€£%+x").replace("percent", "")
        if n not in have and bare not in {h.strip("$€£%+x").replace("percent", "") for h in have} and n not in out:
            out.append(m.group().strip())
    return out


_NAME = re.compile(r"(?<![.!?:]\s)(?<!^)(?<!\n)\b([A-Z][a-z]+(?:\s+(?:of|the|and|&)?\s*[A-Z][a-z]+)*)\b")
_COMMON_CAPS = {"I", "We", "Our", "You", "Your", "The", "A", "An", "If", "When", "Why", "How", "What", "This", "That", "Google", "Ads", "PLACEHOLDER"}


def unsupported_names(value: str, grounding: str) -> list[str]:
    """Capitalised names in AI text (places, laws, tools, companies) that the page data it was given never mentions:
    candidates for invented specifics, listed for the reviewer to check."""
    have = (grounding or "").lower()
    out: list[str] = []
    for m in _NAME.finditer(re.sub(r"\[PLACEHOLDER:[^\]]*\]", " ", value or "")):
        name = m.group(1).strip()
        words = [w for w in re.split(r"\s+", name) if w not in _COMMON_CAPS and w.lower() not in ("of", "the", "and", "&")]
        if words and not all(w.lower() in have for w in words) and name not in out:
            out.append(name)
    return out[:15]


def text_metrics(element: str, value: str, target_query: str | None, original: str | None, grounding: str = "") -> dict:
    spec = ELEMENTS[element]
    chars, words = len(value), len(value.split())
    if spec["unit"] == "questions":
        size = len(re.findall(r"^\s*(?:Q[:.]|\*\*Q|#+\s|\d+[.)]\s)?.*\?\s*$", value, re.M))
    else:
        size = words if spec["unit"] == "words" else chars
    m = {"characters": chars, "words": words, "measure": size, "unit": spec["unit"], "recommended": [spec["min"], spec["max"]],
         "within_recommended": spec["min"] <= size <= spec["max"], "same_as_current": bool(original) and value.strip() == (original or "").strip()}
    if target_query:
        want = {stem(t) for t in content_tokens(target_query)}
        have = {stem(t) for t in tokens(value)}
        m["target_query"] = target_query
        m["query_words_covered"] = f"{len(want & have)}/{len(want)}" if want else "Not available"
    m["numbers_not_in_page_data"] = unsupported_numbers(value, grounding)
    return m


def _normalised(text: str | None) -> str:
    """Compare wordings ignoring case, spacing and separator punctuation (" | ", " - ", ": ")."""
    return " ".join(re.sub(r"[|\-–—:·,]+", " ", (text or "").lower()).split())


def suggest_element(opp_type: str, page: Page | None, query: str | None) -> str | None:
    """The element most likely to help, from the evidence: a query the title already covers is not helped by a new title."""
    element = TYPE_ELEMENT.get(opp_type)
    if element == "title" and page is not None and query and opp_type in ("striking_distance", "declining_query", "declining_page"):
        want = {stem(t) for t in content_tokens(query)}
        if want and want <= {stem(t) for t in tokens(page.title or "")}:
            return "intro"
    return element


def _parse_json(text: str) -> dict:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise OptimizerError("The AI provider did not return the requested JSON; nothing was saved. Try again or use another model.")
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        raise OptimizerError("The AI provider returned malformed JSON; nothing was saved. Try again or use another model.") from exc


def build_prompt(element: str, page: Page | None, url: str, queries: list[dict], target_query: str | None, n: int,
                 evidence: list[dict] | None, note: str = "", live_intro: str | None = None) -> str:
    spec = ELEMENTS[element]
    data = {"url": url, "element": spec["label"], "current_value": live_intro if element == "intro" else current_value(page, element),
            "page": None if page is None else {"title": page.title, "meta_description": page.meta_description, "h1": page.h1,
                                               "headings": [h.get("text") for h in (page.data or {}).get("headings", [])][:20],
                                               "word_count": page.word_count, "text_excerpt": (page.text or "")[:3500]},
            "search_console_queries_last_28_days": queries or "Not available", "target_query": target_query, "evidence": evidence or []}
    fmt = ('{"variations": [{"text": "...", "rationale": "one sentence: why this wording, citing the data"}]}' if element != "faq" else
           '{"variations": [{"text": "Q: ...?\\nA: ...\\n\\nQ: ...?\\nA: ...", "rationale": "..."}]}')
    return (f"TASK: Write {n} alternative versions of the page's {spec['label']}. Guidance: {spec['guide']}.\n"
            "Rules: use only facts present in DATA (no invented prices, statistics, awards, locations or guarantees); "
            "each version must differ meaningfully from the current value and from each other (changing only punctuation or a "
            "separator does not count); write for people first; do not stuff keywords.\n"
            + (f"NOTE FROM USER: {note[:500]}\n" if note else "")
            + f"Return ONLY this JSON, with exactly {n} items: {fmt}\n\nDATA (JSON):\n"
            + json.dumps(data, ensure_ascii=False, default=str)[:20000])


async def generate_change(db: Session, site: Site, user, *, url: str, element: str, target_query: str | None = None,
                          opportunity: OptOpportunity | None = None, n: int = 3, note: str = "", provider: str | None = None,
                          model: str | None = None) -> OptChange:
    from ..ai_providers import manager as ai_manager

    if element not in ELEMENTS:
        raise OptimizerError(f"Unsupported element '{element}'. Choose one of: {', '.join(ELEMENTS)}.")
    n = max(1, min(n, len(LABELS)))
    page = latest_page(db, site, url)
    queries = page_queries(db, site.id, url)
    if target_query is None and queries:
        target_query = queries[0]["query"]
    cfg = ai_manager.resolve(db, user, "page_optimizer", provider, model)
    live_intro = None
    if element == "intro":
        try:
            paras = await fetch_paragraphs(page.url if page else url)
            live_intro = first_intro(paras)
        except OptimizerError:
            live_intro = None  # shown as "Not available"; the prompt still has the crawl's text
    prompt = build_prompt(element, page, url, queries, target_query, n, opportunity.evidence if opportunity else None, note, live_intro)
    raw = await ai.complete(cfg, prompt, max_tokens=6000)
    try:
        _parse_json(raw)
    except OptimizerError:  # one retry: some models answer in prose or run out of tokens while reasoning
        raw = await ai.complete(cfg, prompt + "\n\nYour previous answer was not valid JSON. Reply with the JSON object only, no other text.",
                                max_tokens=6000)
    original = live_intro if element == "intro" else current_value(page, element)
    grounding = " ".join(str(x) for x in (page.title, page.meta_description, page.h1, page.text) if x) if page else ""
    grounding += " " + " ".join(q["query"] for q in queries) + " " + (live_intro or "") + " " + (note or "")
    items = _parse_json(raw).get("variations")
    if not isinstance(items, list):
        raise OptimizerError("The AI provider's JSON has no 'variations' list; nothing was saved.")
    clean: list[dict] = []
    for it in items:
        text = (it.get("text") if isinstance(it, dict) else it) or ""
        text = str(text).strip().strip('"').strip()
        if text and _normalised(text) != _normalised(original) and _normalised(text) not in [_normalised(c["text"]) for c in clean]:
            clean.append({"text": text[:5000], "rationale": str(it.get("rationale", "") if isinstance(it, dict) else "")[:1000]})
    if not clean:
        raise OptimizerError("The AI provider returned no text that differs from the current value; nothing was saved. "
                             "Try another element (the current one may already be fine) or add a note.")
    clean = clean[:n]
    provider_label = f"{cfg.get('provider')}:{cfg.get('model')}"
    change = OptChange(site_id=site.id, opportunity_id=opportunity.id if opportunity else None, url=page.url if page else url, element=element,
                       original_value=original, proposed_value=clean[0]["text"], rationale=clean[0]["rationale"], target_query=target_query,
                       high_impact=element in workflow.HIGH_IMPACT_ELEMENTS, status="suggested", source="ai", ai_provider=provider_label, **ai_runs.change_fields(),
                       created_by=user.id, details={"page_found_in_crawl": page is not None, "queries_used": queries[:5]})
    db.add(change)
    db.flush()
    for i, c in enumerate(clean):
        db.add(OptVariation(change_id=change.id, label=LABELS[i], value=c["text"], rationale=c["rationale"],
                            metrics=text_metrics(element, c["text"], target_query, original, grounding), selected=i == 0))
    workflow.record_version(db, change, "original", original, None, "Value seen by the latest crawl" if page else "Page not in the latest crawl")
    workflow.record_version(db, change, "proposed", change.proposed_value, user.id, f"AI variation A ({provider_label})")
    workflow.log(db, site.id, "change", change.id, "created", user.id, None, "suggested", f"{len(clean)} AI variation(s) by {provider_label}")
    db.flush()
    return change


def select_variation(db: Session, change: OptChange, variation: OptVariation, user_id: int) -> OptChange:
    if change.status not in workflow.EDITABLE:
        raise workflow.WorkflowError("Variations can only be switched while the change is suggested or under review.")
    for v in db.scalars(select(OptVariation).where(OptVariation.change_id == change.id)):
        v.selected = v.id == variation.id
    if change.proposed_value != variation.value:
        workflow.bump_version(db, change, user_id, f"variation {variation.label} selected")
    change.proposed_value, change.rationale = variation.value, variation.rationale
    workflow.record_version(db, change, "proposed", variation.value, user_id, f"Variation {variation.label} selected")
    workflow.log(db, change.site_id, "change", change.id, "select_variation", user_id, note=f"Variation {variation.label}")
    return change


# ----------------------------------------------------------------------------- internal links
def link_phrases(db: Session, site: Site, target: Page) -> list[dict]:
    phrases: list[dict] = []
    for q in page_queries(db, site.id, target.url, 15):
        if 2 <= len(q["query"].split()) <= 6 and q["impressions"] >= 5:
            phrases.append({"phrase": q["query"], "why": f"Search Console query for the target page ({q['impressions']} impressions, position {q['position']})"})
    for label, value in (("H1", target.h1), ("title", (target.title or "").split("|")[0].split(" - ")[0])):
        v = (value or "").strip()
        if 2 <= len(v.split()) <= 6:
            phrases.append({"phrase": v, "why": f"The target page's {label}"})
    seen, out = set(), []
    for p in phrases:
        k = p["phrase"].lower()
        if k not in seen:
            seen.add(k)
            out.append(p)
    return out


def _link_change(db: Session, site: Site, user_id: int, opportunity: OptOpportunity | None, source: Page, target: Page, para: str, start: int,
                 anchor: str, why: str, origin: str, ai_provider: str | None = None) -> OptChange:
    proposed = para[:start] + f'<a href="{target.url}">{anchor}</a>' + para[start + len(anchor):]
    ch = OptChange(site_id=site.id, opportunity_id=opportunity.id if opportunity else None, url=source.url, element="internal_link",
                   original_value=para, proposed_value=proposed, rationale=why, target_query=anchor if origin == "rule" else None,
                   status="suggested", source=origin, ai_provider=ai_provider, created_by=user_id, **(ai_runs.change_fields() if origin == "ai" else {}),
                   details={"source_url": source.url, "target_url": target.url, "anchor": anchor, "paragraph": para, "phrase_basis": why,
                            "source_inlinks": source.inlinks, "read_live": True, "anchor_verified_in_paragraph": True})
    db.add(ch)
    db.flush()
    workflow.record_version(db, ch, "original", para, None, "Paragraph as served when checked")
    workflow.record_version(db, ch, "proposed", proposed, user_id, "Link added around words already in the paragraph")
    workflow.log(db, site.id, "change", ch.id, "created", user_id, None, "suggested",
                 f"Internal link to {target.url}" + (f" (paragraph chosen by {ai_provider})" if ai_provider else ""))
    return ch


async def suggest_internal_links(db: Session, site: Site, user, target_url: str, opportunity: OptOpportunity | None = None,
                                 max_sources: int = 8, fetch=None, use_ai: bool = True) -> dict:
    """Exact-phrase pass first (no AI). If it finds nothing and ``use_ai`` is set, the AI picks among live paragraphs of related
    pages; its anchor is accepted only when it is a verbatim excerpt of that paragraph."""
    fetch = fetch or fetch_paragraphs
    user_id = user.id
    target = latest_page(db, site, target_url)
    if target is None:
        raise OptimizerError("The target page is not in the latest crawl of this site.")
    phrases = link_phrases(db, site, target)
    if not phrases:
        return {"created": [], "checked_pages": 0, "candidates": 0, "skipped": [], "phrases": [], "already_linking": None,
                "message": "No usable phrases: the page has no multi-word Search Console queries, H1 or title."}
    tnorm = norm_url(target.url)
    already = {norm_url(s) for s in db.scalars(select(Link.source_url).where(Link.crawl_id == target.crawl_id, Link.is_internal.is_(True))
                                                 .where(func.lower(Link.target_url).in_({target.url.lower(), target.url.rstrip('/').lower(), target.url.lower() + '/'})))}
    pool = [p for p in db.scalars(select(Page).where(Page.crawl_id == target.crawl_id, Page.is_html.is_(True), Page.status_code == 200,
                                                    Page.indexable.is_(True)).order_by(Page.pagerank.desc()))
            if norm_url(p.url) not in already and norm_url(p.url) != tnorm]
    candidates = [p for p in pool if any(ph["phrase"].lower() in (p.text or "").lower() for ph in phrases)]
    existing = {(c.url, (c.details or {}).get("anchor", "").lower()) for c in db.scalars(
        select(OptChange).where(OptChange.site_id == site.id, OptChange.element == "internal_link", OptChange.status.notin_(("rejected", "reverted"))))
        if norm_url((c.details or {}).get("target_url")) == tnorm}
    created: list[OptChange] = []
    checked, skipped = 0, []
    fetched: dict[str, list[dict]] = {}

    async def read(p: Page) -> list[dict] | None:
        nonlocal checked
        if p.url not in fetched:
            checked += 1
            try:
                fetched[p.url] = await fetch(p.url)
            except OptimizerError as exc:
                skipped.append({"url": p.url, "reason": str(exc)})
                fetched[p.url] = []
        paras = fetched[p.url]
        if any(tnorm in para["linked_urls"] for para in paras):
            skipped.append({"url": p.url, "reason": "The live page already links to the target (the crawl is older)."})
            return None
        return paras

    for p in candidates[:max_sources]:
        paras = await read(p)
        if not paras:
            continue
        made = False
        for para in paras:
            low = para["text"].lower()
            for ph in phrases:
                i = low.find(ph["phrase"].lower())
                if i < 0 or ph["phrase"].lower() in para["linked_text"]:
                    continue
                anchor = para["text"][i:i + len(ph["phrase"])]
                if (p.url, anchor.lower()) in existing:
                    continue
                created.append(_link_change(db, site, user_id, opportunity, p, target, para["text"], i, anchor, ph["why"], "rule"))
                existing.add((p.url, anchor.lower()))
                made = True
                break
            if made:
                break
        if not made and not any(s["url"] == p.url for s in skipped):
            skipped.append({"url": p.url, "reason": "The phrase is only in navigation or already inside a link."})

    out = {"created": created, "checked_pages": checked, "candidates": len(candidates), "skipped": skipped, "phrases": phrases,
           "already_linking": len(already), "ai_used": False}
    if not created and use_ai:
        out.update(await _ai_link_pass(db, site, user, target, opportunity, phrases, pool, existing, read, max_sources))
        created = out["created"]
    out["checked_pages"] = checked
    if not created and "message" not in out:
        out["message"] = (f"No suggestion: {len(already)} page(s) already link to this page and no other indexable page has a suitable "
                          "paragraph" + (" (exact phrases and AI check)." if out["ai_used"] else " with its queries, H1 or title."))
    return out


async def _ai_link_pass(db, site, user, target: Page, opportunity, phrases, pool, existing, read, max_sources) -> dict:
    from ..ai_providers import manager as ai_manager

    terms = {stem(t) for ph in phrases for t in content_tokens(ph["phrase"])}
    scored = []
    for p in pool:
        have = {stem(t) for t in tokens(p.text or "")}
        n = len(terms & have)
        if n:
            scored.append((n, p))
    scored.sort(key=lambda x: (-x[0], -x[1].pagerank))
    paras: list[tuple[Page, str]] = []
    for _n, p in scored[:max_sources]:
        got = await read(p)
        for para in got or []:
            if {stem(t) for t in tokens(para["text"])} & terms and len(para["text"].split()) >= 15:
                paras.append((p, para["text"]))
            if sum(1 for q, _t in paras if q is p) >= 3:
                break
        if len(paras) >= 20:
            break
    if not paras:
        return {"ai_used": False, "created": [], "message": "No related paragraphs on pages that do not link to the target yet."}
    data = {"target": {"url": target.url, "title": target.title, "h1": target.h1, "search_queries": [ph["phrase"] for ph in phrases][:8]},
            "paragraphs": [{"i": i, "source_url": p.url, "text": t[:1200]} for i, (p, t) in enumerate(paras)]}
    prompt = ("TASK: Choose up to 5 paragraphs where a link to the target page would genuinely help a reader of that paragraph. For each, "
              "give the anchor text: 2-6 consecutive words copied EXACTLY (same spelling and case) from that paragraph that describe the "
              "target page. Skip paragraphs where no such words exist; do not rewrite text. Return only JSON: "
              '{"links": [{"i": 0, "anchor": "...", "reason": "one sentence"}]}\n\nDATA (JSON):\n' + json.dumps(data, ensure_ascii=False))
    try:
        cfg = ai_manager.resolve(db, user, "page_optimizer")
        raw = await ai.complete(cfg, prompt, max_tokens=4000)
        items = _parse_json(raw).get("links") or []
    except (ai.AIError, OptimizerError) as exc:
        return {"ai_used": False, "created": [], "ai_error": str(exc)}
    provider = f"{cfg.get('provider')}:{cfg.get('model')}"
    created, rejected = [], []
    for it in items if isinstance(items, list) else []:
        try:
            i, anchor = int(it.get("i")), str(it.get("anchor") or "").strip()
        except (TypeError, ValueError, AttributeError):
            continue
        if not 0 <= i < len(paras) or not 1 <= len(anchor.split()) <= 8:
            rejected.append({"anchor": anchor, "reason": "invalid paragraph or anchor length"})
            continue
        source, text = paras[i]
        start = text.find(anchor)
        if start < 0:
            rejected.append({"anchor": anchor, "source_url": source.url, "reason": "not a verbatim excerpt of the paragraph"})
            continue
        if (source.url, anchor.lower()) in existing or any(c.url == source.url for c in created):
            continue
        created.append(_link_change(db, site, user.id, opportunity, source, target, text, start, anchor,
                                    str(it.get("reason") or "")[:500], "ai", provider))
        existing.add((source.url, anchor.lower()))
    return {"ai_used": True, "ai_provider": provider, "created": created, "ai_rejected": rejected, "paragraphs_considered": len(paras)}
