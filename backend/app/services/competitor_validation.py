"""Stage 3: validation of each competitor candidate that discovery verified on its own website.

Discovery (``competitors.discover``) already proves a candidate is a business, names the project's offerings (with synonyms) where a
business lists its offer, and serves the project's market. Validation adds the comparison discovery could not make: is it the same
*kind* of business? A software tool that helps with bookkeeping meets the same need as a bookkeeping firm but is not the same
competitor; a marketplace listing many providers is not a competitor at all.

Verdicts, each with its reasons and the evidence used:
- ``direct``: same business model (or the same as far as the evidence shows), offerings in common, same market;
- ``indirect``: offerings in common but a different business model (same customer need, different way of meeting it);
- ``not_competitor``: a marketplace / platform listing providers (a source of names, not a rival business);
- ``needs_review``: the evidence is too thin or conflicting to decide; the owner decides.

Rule-based and read-only: it uses the pages discovery already fetched (no new requests, no AI). An optional AI second opinion
(``ai_review``) can be requested for one saved competitor; it is labelled as AI, validated against the evidence and never changes the
verdict, the classification or the owner's decision.
"""
from __future__ import annotations

import json
import re
from typing import Any

from . import business_model

VERDICTS = {"direct": "Direct competitor", "indirect": "Indirect competitor (same need, different business model)",
            "not_competitor": "Not a competitor", "needs_review": "Needs your review"}
AI_VERDICTS = ("direct", "indirect", "not_competitor", "unsure")
CONFIDENT = 0.6  # a business model below this confidence (or marked uncertain) is not used to tell two businesses apart


def pages_from_docs(docs: list[dict]) -> tuple[list[dict], list[dict]]:
    """The fetched competitor pages in the shape ``business_model.from_website`` reads (the homepage first), and their links."""
    pages, links = [], []
    for i, d in enumerate(docs):
        url = d.get("final_url") or ""
        heads = [h.get("text") or "" for h in d.get("headings") or [] if isinstance(h, dict)]
        pages.append({"url": url, "title": d.get("title") or "", "h1": heads[0] if heads else "", "depth": 0 if i == 0 else 1,
                      "text": d.get("text") or "", "jsonld": d.get("jsonld") or [],
                      "headings": [{"text": h} for h in heads[:40]]})
        links += [{"source_url": url, "target_url": lk.get("url") or "", "anchor": lk.get("anchor") or ""} for lk in d.get("links") or []]
    return pages, links


def candidate_model(docs: list[dict]) -> dict:
    pages, links = pages_from_docs(docs)
    return business_model.from_website(pages, links, [])


def _confident(m: dict | None) -> bool:
    return bool(m) and m.get("model") not in (None, "unknown") and (m.get("confidence") or 0) >= CONFIDENT and not m.get("uncertain")


def relation(ours: dict | None, theirs: dict | None) -> str:
    """How the two business models compare: same, different, partly (one is uncertain between the two) or unknown."""
    a, b = (ours or {}).get("model") or "unknown", (theirs or {}).get("model") or "unknown"
    if a == "unknown" or b == "unknown":
        return "unknown"
    if a == b:
        return "same"
    if (theirs or {}).get("secondary") == a or (ours or {}).get("secondary") == b:
        return "partly"
    return "different" if _confident(ours) and _confident(theirs) else "partly"


def _brief(m: dict | None) -> dict:
    m = m or {}
    ev = m.get("evidence") or {}
    return {"model": m.get("model") or "unknown", "label": m.get("label") or "Not determined", "confidence": m.get("confidence") or 0.0,
            "uncertain": bool(m.get("uncertain")), "source": m.get("source") or "website", "reason": m.get("reason") or "",
            "evidence": (ev.get(m.get("model")) or [])[:3] if isinstance(ev, dict) else []}


def validate(ours: dict | None, theirs: dict | None, *, strong_services: list[str], services: list[str], location_match: str | None,
             rule_classification: str, relevance: int) -> dict:
    """The validation verdict for one verified candidate (see the module docstring). Nothing is fetched or saved here."""
    rel = relation(ours, theirs)
    ours_b, theirs_b = _brief(ours), _brief(theirs)
    shared = len(strong_services)
    reasons: list[str] = [f"Offerings in common: {shared} of your {len(services)} ({', '.join(strong_services[:4])}{'…' if shared > 4 else ''}), "
                          "named on its own pages."]
    thin = (shared < 2 <= len(services)) or location_match in ("search_only", "mentioned")  # one of several offerings, or no stated location
    if theirs_b["model"] == "marketplace" and ours_b["model"] != "marketplace" and _confident(theirs):
        verdict = "not_competitor"
        reasons.append("Its website is a platform / marketplace that lists providers: a place where competitors are found, not a rival business.")
    elif rel == "same":
        verdict = "direct" if rule_classification == "direct" else "indirect"
        reasons.append(f"Same kind of business: {ours_b['label'].lower()}." + ("" if verdict == "direct" else
                       " It serves your market from a wider area, so it competes less directly."))
    elif rel == "different":
        verdict = "indirect"
        reasons.append(f"Different business model: it is {theirs_b['label'].lower()}, you are {ours_b['label'].lower()}. "
                       "It meets the same need in a different way, so it is an indirect competitor.")
    elif rel == "partly":
        verdict = "needs_review"
        reasons.append(f"The business models may differ (it looks like {theirs_b['label'].lower()}"
                       f"{', uncertain' if theirs_b['uncertain'] else ''}; you are {ours_b['label'].lower()}): please check.")
    else:
        who = "your business" if ours_b["model"] == "unknown" else "its website"
        if thin:
            verdict = "needs_review"
            reasons.append(f"The business model could not be determined for {who}, and the other evidence is thin "
                           f"({'one offering in common' if shared <= 1 else 'its location is not confirmed on its website'}).")
        else:
            verdict = "direct" if rule_classification == "direct" else "indirect"
            reasons.append(f"The business model could not be determined for {who}, so only offerings and market were compared.")
    if verdict in ("direct", "indirect") and thin and rel != "same":
        verdict = "needs_review"
        reasons.append("Only thin evidence supports it, so it waits for your review.")
    conf = relevance / 100 + {"same": 0.1, "different": 0.05, "partly": -0.15, "unknown": -0.1}[rel] - (0.1 if thin else 0)
    return {"verdict": verdict, "verdict_label": VERDICTS[verdict], "confidence": round(min(0.95, max(0.05, conf)), 2), "needs_review": verdict == "needs_review",
            "model_relation": rel, "our_model": ours_b, "their_model": theirs_b, "offerings_in_common": strong_services,
            "location_match": location_match, "reasons": reasons, "method": "rule-based comparison of the evidence on both websites",
            "ai": {"status": "not_requested"}}


# --------------------------------------------------------------------------------------------- optional AI second opinion
SYSTEM = ("You check whether a business is a competitor of another, using only the EVIDENCE given. Each evidence item has an id. "
          "Decide one verdict: direct (same kind of business, same offerings), indirect (same need met by a different kind of business), "
          "not_competitor (a marketplace, directory, publisher or unrelated business) or unsure (the evidence does not decide it). "
          "Do not use knowledge about these companies from outside the evidence and do not invent facts, numbers or services. "
          'Return only JSON: {"verdict": "direct|indirect|not_competitor|unsure", "reason": "<= 2 sentences", "evidence_used": ["<ids>"]}.')


def evidence_items(details: dict, our_services: list[str]) -> list[dict]:
    """The evidence sent to the AI, each with an id the answer must cite. Only facts already stored for this competitor."""
    v = details.get("validation") or {}
    items = [{"id": "our_model", "text": f"Your business model: {(v.get('our_model') or {}).get('label', 'Not determined')}. "
                                         f"{(v.get('our_model') or {}).get('reason', '')}"[:400]},
             {"id": "our_offerings", "text": "Your offerings: " + ", ".join(our_services[:15])},
             {"id": "their_model", "text": f"Its business model: {(v.get('their_model') or {}).get('label', 'Not determined')}. "
                                           f"{(v.get('their_model') or {}).get('reason', '')}"[:400]}]
    for i, s in enumerate(((details.get("evidence") or {}).get("services") or [])[:6]):
        where = "; ".join(f"{w.get('field')}: {w.get('text')}" for w in (s.get("where") or [])[:2])
        items.append({"id": f"offer_{i}", "text": f"Offering “{s.get('service')}” ({s.get('strength')}) on its pages: {where}"[:400]})
    loc = (details.get("evidence") or {}).get("location") or {}
    if loc:
        items.append({"id": "location", "text": f"Location on its website: {loc.get('value')} (match: {loc.get('match')})"[:300]})
    for i, r in enumerate(v.get("reasons") or []):
        items.append({"id": f"rule_{i}", "text": f"Rule-based finding: {r}"[:400]})
    return items


def check_ai(parsed: Any, items: list[dict]) -> tuple[dict | None, str | None]:
    """Keep an AI answer only when it has a known verdict, cites given evidence ids and states no number absent from the evidence."""
    if not isinstance(parsed, dict):
        return None, "The AI reply was not JSON."
    verdict = str(parsed.get("verdict") or "").lower().strip()
    if verdict not in AI_VERDICTS:
        return None, f"The AI gave an unknown verdict ({verdict[:30] or 'none'})."
    ids = {i["id"] for i in items}
    used = [str(x) for x in parsed.get("evidence_used") or [] if str(x) in ids]
    if not used:
        return None, "The AI answer cited none of the evidence it was given."
    reason = " ".join(str(parsed.get("reason") or "").split())[:400]
    known = set(re.findall(r"\d+(?:[.,]\d+)?", json.dumps(items, ensure_ascii=False)))
    if not reason or not set(re.findall(r"\d+(?:[.,]\d+)?", reason)) <= known:
        return None, "The AI answer stated numbers that are not in the evidence."
    return {"verdict": verdict, "reason": reason, "evidence_used": used}, None


async def ai_review(db, site, comp, our_services: list[str]) -> dict:
    """Ask the configured AI provider for a second opinion on one saved competitor. Returns the ``ai`` block (also when the AI is not
    available). The caller stores it; it never changes the verdict, classification, status or the owner's decision."""
    from ..ai_providers import manager
    from ..ai_providers import runs as ai_runs
    from ..ai_providers.errors import AIConfigError, AIError
    from ..integrations import ai
    from ..models import User
    from .competitors import _now

    details = comp.details or {}
    items = evidence_items(details, our_services)
    base = {"checked_at": _now(), "label": "AI second opinion: review before relying on it"}
    try:
        cfg = manager.resolve(db, db.get(User, site.owner_id), "competitor_validation")
    except AIConfigError as exc:
        return {**base, "status": "unavailable", "error": str(exc)}
    ai_runs.labelled(cfg, "competitor_validation")
    ai_runs.last_run.set(None)
    prompt = (f"Is {comp.domain} a competitor of {site.domain}?\nEVIDENCE:\n"
              + json.dumps(items, ensure_ascii=False))
    try:
        answer = await ai.complete(cfg, prompt, system=SYSTEM, max_tokens=600)
    except AIError as exc:
        return {**base, "status": "failed", "error": f"The AI provider failed: {exc}"}
    run = ai_runs.last_run.get() or {}
    out, problem = check_ai(ai_runs.json_object(answer), items)
    ai_runs.annotate(run.get("run_uid"), {"schema_valid": out is not None, "no_unsupported_claims": problem is None})
    meta = {"provider": run.get("provider") or cfg.get("provider"), "model": run.get("model") or cfg.get("model"),
            "prompt_version": run.get("prompt_version") or ai_runs.prompt_version("competitor_validation"), "run_uid": run.get("run_uid")}
    if out is None:
        return {**base, **meta, "status": "rejected", "error": problem}
    rule = (details.get("validation") or {}).get("verdict")
    return {**base, **meta, "status": "ok", **out, "agrees_with_rules": (out["verdict"] == rule) if out["verdict"] != "unsure" else None}


__all__ = ["VERDICTS", "ai_review", "candidate_model", "check_ai", "evidence_items", "relation", "validate"]
