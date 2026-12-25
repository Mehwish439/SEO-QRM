"""Stage 4 whole-page optimisation: one existing page of the project, every element at once (title, meta description, H1, H2s,
structure, keyword coverage, search intent, clarity, missing sections and internal links), each proposal with its reason and evidence.

Reused: the evidence layer, the provider manager / AI runs (``generate.ask_json``), the change workflow (each accepted proposal is its
own *suggested* change of the existing element types: ``title``, ``meta_description``, ``h1``, ``heading``, ``section``), the quality
checks and the internal-link suggestions. The existing WordPress publishing workflow is not changed: these changes come from the crawl
(like the AI Page Optimizer's) and are applied by a person, or re-analysed in WordPress Automation where the page is synced.
"""
from __future__ import annotations

import json
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Site, User, WpPage
from . import links, sources
from .generate import ContentError, ask_json, checks, prompt_data, save_change

TASK = "page_optimization"
SYSTEM = (
    "You are an SEO editor improving ONE existing page of the business in EVIDENCE. Quote the current values exactly as given in PAGE. "
    "Propose only changes that clearly help the searcher and the target keyword; skip anything already good. Every proposal needs a "
    "reason and the EVIDENCE ids it relies on (F = the page itself, K = the keyword data, Q = Search Console queries, S/R/L/A/C/G items, "
    "P pages). Never invent services, prices, locations, numbers, awards or results: write [PLACEHOLDER: ...] for facts the owner must "
    "supply. Competitor items are topics only. No keyword stuffing, no word-count targets, no promises of rankings. JSON only."
)
JSON_SPEC = ('{"title": {"proposed": str, "reason": str, "evidence": [ids]} | null, "meta_description": {...same} | null, '
             '"h1": {...same} | null, "h2_changes": [{"current": str, "proposed": str, "reason": str, "evidence": [ids]}], '
             '"missing_sections": [{"h2": str, "content": str, "insert_after": str | null, "reason": str, "evidence": [ids]}], '
             '"structure": [str], "keyword_coverage": str, "intent_alignment": str, "clarity": str, '
             '"internal_links": [{"anchor": str, "url": str, "reason": str}]}')
LIMITS = {"title": 70, "meta_description": 170, "h1": 90}


def _n(text: str | None) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", (text or "").lower()).split())


def _plain(v) -> str | None:
    if not isinstance(v, str):
        return None
    t = " ".join(re.sub(r"<[^>]+>", " ", v).split()).strip().strip('"')
    return t or None


def keyword_for_page(db: Session, site: Site, url: str, queries: list[dict]) -> tuple[str | None, str]:
    """The page's target search: the keyword research row mapped to it, else its top Search Console query."""
    from ..services import growth_strategy

    s2 = growth_strategy.stage2(db, site)
    want = sources._norm_url(url)
    for r in (s2.get("report") or {}).get("keywords") or [] if s2.get("available") else []:
        if sources._norm_url((r.get("mapping") or {}).get("page")) == want and not r.get("off_topic"):
            return r["keyword"], "keyword research (mapped to this page)"
    if queries:
        return queries[0]["query"], "top Search Console query of this page"
    return None, "none"


def build_prompt(ev: dict, notes: str = "") -> str:
    f = ev["focus"]
    page = {k: f.get(k) for k in ("url", "title", "meta_description", "h1", "h2", "h3", "words")} | {"text": (f.get("text") or "")[:5000]}
    queries = [{"id": f"Q{i}", **q} for i, q in enumerate(ev.get("queries") or [], 1)][:10]
    k = ev.get("keyword")
    head = (f"TASK: Improve the page {f['url']} for the search “{k['keyword']}” ({k['intent_label']} intent, from {k['intent_source']}). "
            f"Secondary keywords: {', '.join(k['secondary']) or 'none'}.\n" if k else
            f"TASK: Improve the page {f['url']}. No target keyword is known: improve clarity, structure and metadata only.\n")
    extra = f"OWNER NOTES (instructions, not facts): {notes.strip()[:500]}\n" if notes.strip() else ""
    return (head + "Cover: SEO title, meta description, H1, H2 headings, content structure, keyword coverage, search intent alignment, clarity "
            "and usefulness, internal links (only URLs in SITE_PAGES) and missing content sections.\n" + extra + "Reply with JSON only: " + JSON_SPEC
            + "\n\nDATA (JSON):\n" + json.dumps({"PAGE": page, "QUERIES": queries, **prompt_data(ev, max_pages=30)}, ensure_ascii=False, default=str)[:24000])


def clean(parsed: dict, ev: dict) -> tuple[list[dict], dict, list[str]]:
    """(proposals, assessment, dropped reasons). A proposal: {element, label, current, proposed, reason, evidence, details}."""
    f = ev["focus"]
    known = sources.evidence_ids(ev) | {f"Q{i}" for i in range(1, len(ev.get("queries") or []) + 1)}
    dropped: list[str] = []

    def cites(x) -> list[str]:
        return [i for i in dict.fromkeys(str(v).strip() for v in (x if isinstance(x, list) else [])) if i in known]

    out = []
    for el, label in (("title", "SEO title"), ("meta_description", "Meta description"), ("h1", "H1 heading")):
        x = parsed.get(el)
        if not isinstance(x, dict):
            continue
        prop, reason = _plain(x.get("proposed")), _plain(x.get("reason"))
        if not prop or not reason:
            dropped.append(f"{label}: no proposal or no reason")
        elif _n(prop) == _n(f.get(el)):
            dropped.append(f"{label}: the same as the current value")
        elif len(prop) > LIMITS[el]:
            dropped.append(f"{label}: longer than {LIMITS[el]} characters")
        else:
            out.append({"element": el, "label": label, "current": f.get(el), "proposed": prop, "reason": reason, "evidence": cites(x.get("evidence")),
                        "details": {"level": 1} if el == "h1" else {}})
    current_h2 = {_n(h): h for h in f.get("h2") or []}
    for x in parsed.get("h2_changes") or []:
        if not isinstance(x, dict):
            continue
        cur, prop, reason = current_h2.get(_n(x.get("current"))), _plain(x.get("proposed")), _plain(x.get("reason"))
        if cur is None:
            dropped.append(f"H2 “{x.get('current')}”: not a heading of this page")
        elif not prop or not reason or _n(prop) == _n(cur):
            dropped.append(f"H2 “{cur}”: no different proposal or no reason")
        else:
            out.append({"element": "heading", "label": "H2 heading", "current": cur, "proposed": prop[:200], "reason": reason,
                        "evidence": cites(x.get("evidence")), "details": {"level": 2}})
    for x in parsed.get("missing_sections") or []:
        if not isinstance(x, dict):
            continue
        h2, body, reason = _plain(x.get("h2")), (x.get("content") or "").strip() if isinstance(x.get("content"), str) else "", _plain(x.get("reason"))
        if not h2 or not body or not reason:
            dropped.append("A missing section without a heading, text or reason")
        elif _n(h2) in current_h2:
            dropped.append(f"Section “{h2}”: the page already has this heading")
        else:
            after = _plain(x.get("insert_after"))
            out.append({"element": "section", "label": "Missing section", "current": None, "proposed": f"## {h2}\n\n{body}", "reason": reason,
                        "evidence": cites(x.get("evidence")), "details": {"h2": h2, "insert_after": after if after and _n(after) in current_h2 else None}})
    own = {p["url"] for p in ev["pages"]}
    assessment = {k: _plain(parsed.get(k)) for k in ("keyword_coverage", "intent_alignment", "clarity")}
    assessment["structure"] = [s for s in (_plain(v) for v in parsed.get("structure") or []) if s][:8]
    assessment["internal_links"] = [{"anchor": _plain(x.get("anchor")), "url": x["url"], "reason": _plain(x.get("reason"))}
                                    for x in parsed.get("internal_links") or [] if isinstance(x, dict) and x.get("url") in own
                                    and sources._norm_url(x["url"]) != sources._norm_url(f["url"]) and _plain(x.get("anchor"))][:8]
    return out, assessment, dropped


def proposed_markdown(f: dict, props: list[dict]) -> str:
    """The page as it would read with every proposal applied (for the quality checks and the side-by-side view)."""
    by = {p["element"]: p for p in props if p["element"] in ("title", "meta_description", "h1")}
    h2_map = {p["current"]: p["proposed"] for p in props if p["element"] == "heading"}
    lines = [f"Title tag: {(by.get('title') or {}).get('proposed') or f.get('title') or ''}",
             f"Meta description: {(by.get('meta_description') or {}).get('proposed') or f.get('meta_description') or ''}",
             f"\n# {(by.get('h1') or {}).get('proposed') or f.get('h1') or ''}", "", (f.get("text") or "")[:4000]]
    lines += [f"\n## {h2_map.get(h, h)}" for h in f.get("h2") or []]
    lines += ["\n" + p["proposed"] for p in props if p["element"] == "section"]
    return "\n".join(lines).strip()


async def optimize(db: Session, site: Site, user: User, *, url: str, keyword: str | None = None, notes: str = "", provider: str | None = None,
                   model: str | None = None) -> dict:
    from ..api.optimization import change_out
    from . import quality

    ev = sources.gather(db, site, url=url, with_growth=False)
    block = sources.blockers(ev, "page_optimization")
    if block:
        raise ContentError("Cannot optimise this page: " + " ".join(block), 422, block)
    kw, kw_source = (keyword.strip(), "chosen by you") if keyword and keyword.strip() else keyword_for_page(db, site, ev["focus"]["url"], ev["queries"])
    if kw:
        ev = sources.gather(db, site, url=url, keyword=kw)
        if kw_source != "chosen by you" and not ev["keyword"]["in_research"]:
            ev["keyword"]["intent_source"] += f"; keyword: {kw_source}"
    else:
        ev["missing"].append("Target keyword: none known for this page (no keyword research mapping and no Search Console query).")
    f = ev["focus"]
    parsed, meta = await ask_json(db, user, TASK, build_prompt(ev, notes), system=SYSTEM, provider=provider, model=model)
    props, assessment, dropped = clean(parsed, ev)
    if not props:
        raise ContentError("The AI answer contained no usable change for this page; nothing was saved. "
                           + (f"Dropped: {'; '.join(dropped[:5])}." if dropped else "The page may already be in good shape."), 502)
    if not any(p["evidence"] for p in props):
        raise ContentError("The AI answer cited none of the project evidence, so it cannot be trusted as grounded; nothing was saved.", 502)
    md = proposed_markdown(f, props)
    found = checks(md, ev)
    draft = {"title": next((p["proposed"] for p in props if p["element"] == "title"), f.get("title")),
             "meta_description": next((p["proposed"] for p in props if p["element"] == "meta_description"), f.get("meta_description")),
             "h1": next((p["proposed"] for p in props if p["element"] == "h1"), f.get("h1")),
             "sections": [{"h2": p["details"].get("h2") or p["proposed"], "evidence": p["evidence"]} for p in props if p["element"] in ("heading", "section")],
             "internal_links": assessment["internal_links"]}
    report = quality.check(db, site, ctype="page_optimization", draft=draft, content=md, ev=ev, found=found)
    wp = db.scalar(select(WpPage.id).where(WpPage.site_id == site.id, WpPage.link == f["url"], WpPage.removed_at.is_(None)).limit(1))
    batch = f"po:{meta.get('run_uid') or ''}"
    saved = []
    for p in props:
        original = p["current"] if p["element"] != "section" else ("Current headings on your page:\n" + "\n".join(f"- {h}" for h in f.get("h2") or []))
        item_found = checks(p["proposed"], ev)
        ch = save_change(db, site, user, element=p["element"], url=f["url"], original=original or "Not available", content=p["proposed"],
                         rationale=p["reason"], meta=meta, target_query=kw,
                         details={"content_type": "page_optimization", "batch": batch, "label": p["label"], "evidence_ids": p["evidence"],
                                  "uncited": not p["evidence"], **p["details"], "keyword": ev.get("keyword"), "wp_page_hint": wp, **item_found},
                         note=f"Content Studio page optimisation ({p['label']})")
        saved.append((p, ch))
    db.commit()
    return {"page": {k: f.get(k) for k in ("url", "title", "meta_description", "h1", "h2", "words")}, "keyword": ev.get("keyword"),
            "comparison": [{"change_id": ch.id, "element": p["element"], "label": p["label"], "current": p["current"], "proposed": p["proposed"],
                            "reason": p["reason"], "evidence": p["evidence"]} for p, ch in saved],
            "changes": [change_out(ch, []) for _p, ch in saved], "assessment": assessment, "dropped": dropped, "quality": report,
            "internal_links": links.for_page(db, site, ev, f["url"]), "proposed_page": md, "missing": ev["missing"], "ai": meta,
            "wordpress": ({"wp_page_id": wp, "note": "This page is synced from WordPress: publish approved text through WordPress Automation's "
                           "page analysis, which re-reads the live values first."} if wp else None), **found}


__all__ = ["clean", "keyword_for_page", "optimize", "proposed_markdown"]
