"""AI link-building strategies from the collected backlink evidence (discovered prospects, stored backlinks, quality signals).

The configured provider for the ``backlink_strategies`` task writes the strategies; QRM only checks them against the evidence it sent
(cited refs exist, source websites and target pages come from that evidence, no invented numbers, authority scores or guarantees) and
stores the ones that pass as ``SeoStrategy`` rows (category ``link_building``), so they share the AI Strategies review, approval,
history and measurement workflow. If the provider fails the error is reported and nothing is saved; there is no template fallback.
"""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import LinkProspect, SeoStrategy, SeoStrategyEvent, Site, User, utcnow
from . import backlink_profile, link_discovery
from .strategy_ai import ALLOWED_NUMBERS, NEGATION, _norm_title, _sentence, _strs, business_context, unsupported_numbers

TASK = KIND = "backlink_strategies"
CATEGORY = "link_building"
MAX_STRATEGIES = 6
DEFAULT_PROSPECTS, MAX_PROSPECTS = 20, 40
LEVELS = ("high", "medium", "low")
SYSTEM = ("You are a senior SEO link-building strategist. You analyse only the evidence you are given and write specific, ethical "
          "link-building strategies for one website. You never invent data: no domain authority, domain rating, traffic, link value, "
          "rankings or forecasts, and no contact details. You never suggest buying links, link schemes or automated outreach. JSON only.")
INSTRUCTION = """Write up to {n} link-building strategies for this website from the evidence in DATA.

How to work:
- Read the business context, the link prospects (P refs) with their evidence and the backlink facts (F refs).
- Decide which prospects are genuinely worth pursuing for this business and why. Group related prospects into one strategy when the
  same approach and target page apply. Leave out weak or irrelevant prospects; say nothing about them.
- Prefer fewer, stronger strategies. Do not repeat anything in existing_strategies.

Rules (answers that break them are rejected):
- Cite evidence by ref, e.g. "P2.E1" or "F1". Every strategy cites at least one P evidence ref. Cite only refs that exist in DATA.
- source_domains must be domains of the prospects you cite. target_page must be one of site_pages or a target_url of a cited prospect.
- Do not state any number that is not in DATA. Describe the outcome as a direction, never as a number, ranking, traffic or guarantee.
- The approach is something a person does and approves (research, a personal email, a reply to a broken link). No automated or mass
  outreach, no paid links, no reciprocal-link schemes. Do not invent names or email addresses.
- Suggest anchor text only when natural (brand, URL or a descriptive phrase); otherwise leave it empty.
- success_criteria use things that can be checked: the link found on the page by QRM's verification, a reply recorded in outreach,
  Search Console clicks or impressions of the target page.

Return only this JSON:
{{"strategies": [{{"title": "...", "objective": "...", "opportunity": "what the opportunity is and why it fits this business",
  "evidence_refs": ["P1.E1"], "prospect_refs": ["P1"], "source_domains": ["..."], "target_page": "...", "approach": ["step", "..."],
  "anchor_text": "", "business_relevance": "...", "priority": "high|medium|low", "priority_reason": "...", "confidence": "high|medium|low",
  "effort": "low|medium|high", "impact_direction": "...", "dependencies": ["..."], "success_criteria": ["..."]}}]}}

DATA:
{data}"""
RETRY = "\n\nYour previous answer was not valid JSON. Return only the JSON object described above, nothing else."
INVENTED = re.compile(r"\b(domain authority|domain rating|trust flow|citation flow|page authority|spam score|link juice|link value|"
                      r"search volume|monthly searches|traffic (will|would) (increase|grow|double)|guarantee[ds]?|"
                      r"buy (a |the )?links?|paid links?|link exchange|reciprocal links?|pbn|private blog network)\b", re.I)


class BacklinkAIError(Exception):
    """The run could not produce strategies; the message says why."""


def ai_status(db: Session, user: User, provider: str | None = None, model: str | None = None) -> dict:
    from ..ai_providers import manager
    from ..ai_providers.errors import AIError
    try:
        cfg = manager.resolve(db, user, TASK, provider, model)
    except AIError as exc:
        return {"enabled": False, "reason": str(exc)}
    if cfg.get("provider", "none") == "none":
        return {"enabled": False, "reason": "No AI provider is configured. Add one under AI Providers: link-building strategies are only written by AI."}
    return {"enabled": True, "provider": cfg.get("provider"), "model": cfg.get("model")}


def invented(text: str) -> list[str]:
    return list(dict.fromkeys(m.group(0) for m in INVENTED.finditer(text or "") if not NEGATION.search(_sentence(text, m.start()))))


def evidence_package(db: Session, site: Site, limit: int) -> tuple[dict, dict[str, LinkProspect], dict[str, str], list[str]]:
    prospects = list(db.scalars(select(LinkProspect).where(LinkProspect.site_id == site.id, LinkProspect.status.notin_(("rejected", "acquired")))
                                .order_by(LinkProspect.priority_score.desc(), LinkProspect.id).limit(limit * 2)))
    prospects = [p for p in prospects if not (p.category == "competitor_gap" and p.links_to_site)][:limit]
    refs: dict[str, LinkProspect] = {}
    facts: dict[str, str] = {}
    items = []
    for i, p in enumerate(prospects, start=1):
        ref = f"P{i}"
        refs[ref] = p
        ev = []
        for j, e in enumerate((p.evidence or [])[-6:], start=1):
            text = e.get("text") or e.get("title") or ""
            line = f"{e.get('source', '')}: {text}" + (f" (search: {e['query']})" if e.get("query") else "") + (f" [{e['url']}]" if e.get("url") else "")
            facts[f"{ref}.E{j}"] = line[:500]
            ev.append({"ref": f"{ref}.E{j}", "fact": line[:500]})
        items.append({"ref": ref, "domain": p.domain, "source_url": p.source_url, "title": p.title, "category": link_discovery.CATEGORIES.get(p.category),
                      "verification": p.verification, "links_to_your_site": p.links_to_site, "competitors": p.competitor_domains,
                      "suggested_target_url": p.target_url, "relevance": p.relevance, "qrm_priority": {"score": p.priority_score, "label": p.priority},
                      "confidence": p.confidence, "effort": p.effort, "evidence": ev})
    cats = backlink_profile.category_counts(db, site)
    prof = backlink_profile.profile(db, site)
    risk = backlink_profile.risk(db, site)
    fl = [f"Stored backlinks: confirmed {cats['confirmed']['links']} links from {cats['confirmed']['domains']} domains; "
          f"previously confirmed {cats['previously_confirmed']['links']}; imported unverified {cats['imported_unverified']['links']}."]
    if prof["anchors"]:
        fl.append("Most frequent anchors: " + "; ".join(f"'{a['anchor'][:60]}' ({a['count']})" for a in prof["anchors"][:8]))
    if risk["signals"]:
        fl.append("Quality signals to review: " + "; ".join(s["title"] for s in risk["signals"][:6]))
    for k, line in enumerate(fl, start=1):
        facts[f"F{k}"] = line
    from ..serp import discovery
    pages = [p["url"] for p in discovery.load_inputs(db, site, None, None)["pages"][:60]]
    return {"backlink_facts": [{"ref": f"F{k}", "fact": line} for k, line in enumerate(fl, start=1)], "prospects": items,
            "site_pages": pages}, refs, facts, pages


def validate(parsed: Any, refs: dict[str, LinkProspect], facts: dict[str, str], pages: list[str], grounding: str) -> tuple[list[dict], list[dict]]:
    items = parsed.get("strategies") if isinstance(parsed, dict) else None
    if not isinstance(items, list):
        return [], [{"title": "(answer)", "reasons": ["no 'strategies' list in the answer"]}]
    valid, rejected = [], []
    page_set = set(pages)
    for raw in items[:MAX_STRATEGIES * 2]:
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("title") or "").strip()[:200]
        reasons = []
        for f in ("title", "objective", "opportunity"):
            if not str(raw.get(f) or "").strip():
                reasons.append(f"missing {f}")
        approach = _strs(raw.get("approach"), 8)
        if not approach:
            reasons.append("missing approach")
        ev = [r for r in _strs(raw.get("evidence_refs"), 20, 20) if r in facts]
        if not any(r.startswith("P") for r in ev):
            reasons.append("cites no prospect evidence that exists")
        cited = {r.split(".")[0] for r in ev if r.startswith("P")} | {r for r in _strs(raw.get("prospect_refs"), 20, 10) if r in refs}
        cited_p = [refs[r] for r in sorted(cited) if r in refs]
        text = " ".join(str(raw.get(k) or "") for k in ("title", "objective", "opportunity", "business_relevance", "impact_direction", "priority_reason",
                                                         "anchor_text")) + " " + " ".join(approach + _strs(raw.get("success_criteria"), 8) + _strs(raw.get("dependencies"), 8))
        bad_nums = unsupported_numbers(text, grounding)
        if bad_nums:
            reasons.append(f"numbers not in the evidence: {', '.join(bad_nums)}")
        inv = invented(text)
        if inv:
            reasons.append(f"invented metric or forbidden tactic: {', '.join(inv)}")
        if re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text):
            reasons.append("contains an email address (contact details are never invented)")
        for f in ("priority", "confidence", "effort"):
            if str(raw.get(f) or "").lower() not in LEVELS:
                reasons.append(f"{f} must be high, medium or low")
        if reasons:
            rejected.append({"title": title or "(untitled)", "reasons": reasons})
            continue
        domains = {p.domain for p in cited_p}
        src = [d for d in _strs(raw.get("source_domains"), 10, 255) if d.lower().removeprefix("www.") in domains] or sorted(domains)
        target = str(raw.get("target_page") or "").strip()
        allowed_targets = page_set | {p.target_url for p in cited_p if p.target_url}
        if target not in allowed_targets:
            target = next((p.target_url for p in cited_p if p.target_url), None)
        top = max(cited_p, key=lambda p: p.priority_score)
        score = top.priority_score
        valid.append({
            "title": title, "category": CATEGORY, "objective": str(raw["objective"]).strip()[:2000], "problem": str(raw["opportunity"]).strip()[:3000],
            "evidence": [{"ref": r, "text": facts[r], "source": "Backlink data" if r.startswith("F") else facts[r].split(":")[0],
                          "opportunity_id": f"prospect:{refs[r.split('.')[0]].id}" if r.startswith("P") else None,
                          "opportunity": refs[r.split(".")[0]].domain if r.startswith("P") else None} for r in ev],
            "urls": [target] if target else [], "keywords": [str(raw.get("anchor_text")).strip()[:120]] if str(raw.get("anchor_text") or "").strip() else [],
            "actions": approach, "dependencies": _strs(raw.get("dependencies"), 8) + ([] if target else ["Choose or create a suitable page on your website to link to."]),
            "success_criteria": _strs(raw.get("success_criteria"), 8), "impact_direction": str(raw.get("impact_direction") or "").strip()[:1000]
            or "A direction only: no outcome is forecast.", "difficulty": str(raw["effort"]).lower(),
            "priority": "high" if score >= 60 else "medium" if score >= 40 else "low", "priority_score": score,
            "priority_detail": {**(top.priority_detail or {}), "why": f"QRM score of the strongest cited prospect ({top.domain}).", "basis": "prospect score"},
            "ai_priority": str(raw["priority"]).lower(), "ai_priority_reason": str(raw.get("priority_reason") or "")[:1000],
            "opportunity_ids": sorted(f"prospect:{p.id}" for p in cited_p),
            "details": {"source_domains": src, "source_urls": [p.source_url for p in cited_p][:10], "target_page": target,
                        "approach": approach, "anchor_text": str(raw.get("anchor_text") or "").strip()[:120] or None,
                        "business_relevance": str(raw.get("business_relevance") or "").strip()[:1500], "confidence": str(raw["confidence"]).lower(),
                        "effort": str(raw["effort"]).lower(), "prospect_ids": [p.id for p in cited_p], "assessment": "AI assessed"},
        })
    return valid[:MAX_STRATEGIES], rejected


async def _ask(cfg: dict, prompt: str, max_tokens: int) -> tuple[str, dict | None]:
    from ..ai_providers import runs
    from ..integrations import ai
    answer = await ai.complete(cfg, prompt, system=SYSTEM, max_tokens=max_tokens)
    return answer, dict(runs.last_run.get() or {}) or None


async def run(ctx, site_id: int, user_id: int, provider: str | None = None, model: str | None = None, max_prospects: int | None = None) -> dict:
    from ..ai_providers import manager, runs
    from ..ai_providers.errors import AIError
    from ..db import session_scope
    from .ai_recommend import _REFERENCE_NUMBERS, CHARS_PER_TOKEN, budget_for, input_limit

    limit = max(1, min(int(max_prospects or DEFAULT_PROSPECTS), MAX_PROSPECTS))
    with session_scope() as db:
        site, user = db.get(Site, site_id), db.get(User, user_id)
        st = ai_status(db, user, provider, model)
        if not st["enabled"]:
            raise BacklinkAIError(f"AI is disabled: {st['reason']} No strategies were generated.")
        cfg = manager.resolve(db, user, TASK, provider, model)
        runs.labelled(cfg, TASK)
        ctx.update(0.05, "Collecting link prospects and backlink evidence", force=True)
        data, refs, facts, pages = evidence_package(db, site, limit)
        if not refs:
            return {"status": "completed", "generated": 0, "strategy_ids": [], "provider": cfg.get("provider"), "model": cfg.get("model"),
                    "prospects_sent": 0, "message": "No open link prospects: run discovery first. Nothing was sent to the AI."}
        existing = [{"title": s.title, "status": s.status} for s in db.scalars(select(SeoStrategy).where(
            SeoStrategy.site_id == site_id, SeoStrategy.category == CATEGORY).order_by(SeoStrategy.id.desc()).limit(40))]
        open_sets = [frozenset(ids or []) for (ids,) in db.execute(select(SeoStrategy.opportunity_ids).where(
            SeoStrategy.site_id == site_id, SeoStrategy.category == CATEGORY, SeoStrategy.status.in_(("new", "under_review", "approved", "in_progress", "needs_reassessment"))))]
        bctx = business_context(db, site)
        budget = budget_for(db, cfg.get("provider"))
    out_tokens = int(budget["output_tokens"])
    max_chars = int(input_limit(budget) * CHARS_PER_TOKEN) - len(SYSTEM)
    while True:  # shrink the prospect list until the prompt fits the provider's input budget
        body = {"business": bctx, "existing_strategies": existing, **data}
        prompt = INSTRUCTION.format(n=MAX_STRATEGIES, data=json.dumps(body, ensure_ascii=False))
        if len(prompt) <= max_chars or len(data["prospects"]) <= 1:
            break
        data["prospects"] = data["prospects"][:-1]
    sent = {p["ref"] for p in data["prospects"]}
    refs = {r: p for r, p in refs.items() if r in sent}
    facts = {k: v for k, v in facts.items() if k.startswith("F") or k.split(".")[0] in sent}
    grounding = prompt + " " + _REFERENCE_NUMBERS + " " + " ".join(sorted(ALLOWED_NUMBERS))
    ctx.update(0.2, f"Asking {cfg.get('provider')} ({cfg.get('model') or 'default model'}) to analyse {len(refs)} prospects", force=True)
    try:
        answer, info = await _ask(cfg, prompt, out_tokens)
        parsed = runs.json_object(answer)
        if parsed is None:
            ctx.update(0.6, "The answer was not valid JSON: asking once more", force=True)
            answer, info = await _ask(cfg, prompt + RETRY, out_tokens)
            parsed = runs.json_object(answer)
    except AIError as exc:
        raise BacklinkAIError(f"{cfg.get('provider')} failed: {exc} No strategies were saved; the evidence is unchanged.") from exc
    if parsed is None:
        raise BacklinkAIError(f"The answer from {cfg.get('provider')} was not valid JSON twice. No strategies were saved.")
    valid, rejected = validate(parsed, refs, facts, pages, grounding)
    provider_used = (info or {}).get("provider") or cfg.get("provider")
    model_used = (info or {}).get("model") or cfg.get("model")
    titles = {_norm_title(e["title"]) for e in existing}
    saved, duplicates = [], []
    with session_scope() as db:
        for v in valid:
            if _norm_title(v["title"]) in titles or frozenset(v["opportunity_ids"]) in open_sets:
                duplicates.append(v["title"])
                continue
            titles.add(_norm_title(v["title"]))
            open_sets.append(frozenset(v["opportunity_ids"]))
            s = SeoStrategy(site_id=site_id, created_by=user_id, job_id=ctx.job_id, status="new", ai_provider=provider_used, ai_model=model_used,
                            ai_run_uid=(info or {}).get("run_uid"), prompt_version=runs.prompt_version(TASK), **v)
            db.add(s)
            db.flush()
            db.add(SeoStrategyEvent(strategy_id=s.id, site_id=site_id, user_id=user_id, kind="created", to_status="new",
                                    changes={"provider": provider_used, "model": model_used, "job_id": ctx.job_id},
                                    note="Link-building strategy generated by AI from the cited prospects."))
            saved.append(s.id)
    if not saved and not duplicates:
        why = "; ".join(f"“{r['title'][:60]}”: {', '.join(r['reasons'])}" for r in rejected[:4]) or "the answer contained no strategy"
        raise BacklinkAIError(f"No strategy from {provider_used} passed the evidence checks ({len(rejected)} rejected): {why}. Nothing was saved.")
    return {"status": "completed", "generated": len(saved), "strategy_ids": saved, "rejected": rejected, "duplicates": duplicates,
            "provider": provider_used, "model": model_used, "prospects_sent": len(refs), "prompt_chars": len(prompt),
            "finished_at": utcnow().isoformat(timespec="seconds")}
