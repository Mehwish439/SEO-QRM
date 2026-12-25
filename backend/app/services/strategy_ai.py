"""AI SEO Strategy Engine, step 2: the configured AI model turns evidence-backed opportunities into strategies.

The model decides what to recommend: which opportunities belong together, the objective, the diagnosis, the actions, the
dependencies and how success is measured. What is deterministic here (by design, never presented as AI analysis): choosing which
opportunities fit the provider's token budget, checking the answer (every cited evidence ref must exist, URLs and keywords must come
from the cited evidence, no number that is not in the data, no forecast, guarantee or invented metric), deduplicating against the
project's existing strategies and saving. QRM's priority score of the cited opportunities is stored next to the model's own view.

There is no rule-based fallback: when AI is disabled nothing runs; when the provider fails or the answer is unusable the run fails
with the actual error and nothing is saved. Discovery evidence is computed from stored data and stays available either way.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..intelligence.quality import NUMBER
from ..models import SeoStrategy, SeoStrategyEvent, Site, User, utcnow
from . import strategy_engine as engine

log = logging.getLogger("seo.strategy_ai")

TASK = "seo_strategies"
KIND = "seo_strategies"  # job kind
MAX_STRATEGIES = 8
DEFAULT_OPPORTUNITIES, MAX_OPPORTUNITIES = 20, 40
LEVELS = ("high", "medium", "low")
SYSTEM = ("You are a senior SEO strategist. You analyse only the evidence you are given and write specific, practical strategies for one "
          "website. You never invent data: no search volume, traffic, rankings, competitor metrics, conversion rates or forecasts. "
          "You answer with JSON only.")
INSTRUCTION = """Write up to {n} SEO strategies for this website from the opportunities in DATA.

How to work:
- Read the business context and every opportunity with its evidence. Decide what is worth doing for this business and why.
- One strategy may combine related opportunities (the same page, the same topic, a technical fix that another change depends on).
  Leave out opportunities that are weak or not relevant to this business; say nothing about them.
- Prefer fewer, stronger strategies over many thin ones. Do not repeat anything in existing_strategies.

Rules (answers that break them are rejected):
- Cite evidence by its ref, e.g. "O3.E2". Every strategy cites at least one evidence ref. Cite only refs that exist in DATA.
- Use only URLs and keywords that appear in the opportunities you cite.
- Do not state any number that is not in DATA. Describe the expected impact as a direction ("should earn more clicks from the
  searches listed"), never as a number, a percentage, a ranking or a guarantee.
- Sources marked unavailable must not be used; where the gap matters, name it under dependencies.
- Actions are concrete steps a person performs and approves (where, what to change, in what order). Nothing is published automatically.
- success_criteria name metrics that exist for this project (Search Console clicks, impressions, CTR or position for named pages or
  searches, a new crawl confirming a fix, the Site Health score) and when to check them.

Return only this JSON:
{{"strategies": [{{"title": "...", "category": "one of {categories}", "objective": "...", "problem": "what is wrong and why it matters here",
  "evidence_refs": ["O1.E1"], "opportunity_refs": ["O1"], "urls": ["..."], "keywords": ["..."], "actions": ["..."],
  "priority": "high|medium|low", "priority_reason": "...", "difficulty": "low|medium|high", "impact_direction": "...",
  "dependencies": ["..."], "success_criteria": ["..."]}}]}}

DATA:
{data}"""
RETRY = "\n\nYour previous answer was not valid JSON. Return only the JSON object described above, nothing else."
ALLOWED_NUMBERS = {str(n) for n in range(0, 13)} | {"28", "30", "60", "90", "100", "120", "155", "160", "301", "404", "410", "2026", "2027"}
INVENTED = re.compile(r"\b(search volume|monthly searches|cpc|cost per click|keyword difficulty|domain authority|domain rating|backlinks?|"
                      r"conversion rate|revenue|roi|return on investment|traffic (will|would) (increase|grow|double))\b", re.I)
NEGATION = re.compile(r"\b(no|not|without|unavailable|isn't|is not|aren't|cannot|can't|unknown|missing)\b", re.I)


class StrategyAIError(Exception):
    """The run could not produce strategies (AI disabled, provider failure, unusable answer); the message says why."""


# ----------------------------------------------------------------------------- provider
def ai_status(db: Session, user: User, provider: str | None = None, model: str | None = None) -> dict:
    """Whether strategy generation can run, with which provider and model (never the key)."""
    from ..ai_providers import manager
    from ..ai_providers.errors import AIError

    try:
        cfg = manager.resolve(db, user, TASK, provider, model)
    except AIError as exc:
        return {"enabled": False, "reason": str(exc)}
    if cfg.get("provider", "none") == "none":
        return {"enabled": False, "reason": "No AI provider is configured. Add one under AI Providers: strategies are only written by AI."}
    fb = cfg.get("_fallback") or {}
    return {"enabled": True, "provider": cfg.get("provider"), "model": cfg.get("model"),
            "fallback": {"provider": fb.get("provider"), "model": fb.get("model")} if fb else None}


# ----------------------------------------------------------------------------- prompt
def business_context(db: Session, site: Site) -> dict:
    from . import competitor_intel, market, site_profile
    row = site_profile.current(db, site.id)
    profile = row.profile if row else None
    kd = site_profile.key_details(profile, site) if profile else {}

    def val(k):
        v = kd.get(k)
        return v.get("value") if isinstance(v, dict) else None

    return {"name": site.name, "website": site.url, "business_type": val("business_type"), "description": val("description"),
            "verified_services": [{"service": s["name"], "page": s["page_url"]} for s in competitor_intel.verified_services(profile)][:15],
            "service_areas": [a.get("value") for a in kd.get("service_areas") or [] if a.get("value")][:10],
            "target_market": market.resolve(db, site, profile=profile).get("label"),
            "business_profile": "available" if profile else "not built (business facts unknown)"}


def _compact(o: dict, ref: str) -> dict:
    return {"ref": ref, "category": o["category"], "title": o["title"], "problem": o["problem"], "urls": o["urls"][:8], "keywords": o["keywords"][:8],
            "evidence": [{"ref": f"{ref}.E{i + 1}", "fact": e["text"], "source": e["source"]} for i, e in enumerate(o["evidence"][:6])],
            "qrm_priority": {"score": o["score"], "label": o["priority"], "why": o["why_priority"]}, "effort": o["effort"], "confidence": o["confidence"],
            "dependencies": o["dependencies"][:4], "suggested_steps": o["suggested_steps"][:4]}


def build_prompt(ctx: dict, opps: list[dict], existing: list[dict], sources: list[dict], max_chars: int, limit: int) -> tuple[str, list[tuple[str, dict]]]:
    """The prompt and the opportunities it contains (highest QRM score first, as many as fit ``max_chars``)."""
    unavailable = [f"{s['label']}: {s['detail']}" for s in sources if s["state"] != engine.AVAILABLE]
    base = {"business": ctx, "unavailable_sources": unavailable, "existing_strategies": existing[:30], "opportunities": []}
    sent: list[tuple[str, dict]] = []
    for o in opps[:limit]:
        ref = f"O{len(sent) + 1}"
        trial = {**base, "opportunities": base["opportunities"] + [_compact(o, ref)]}
        text = INSTRUCTION.format(n=MAX_STRATEGIES, categories=", ".join(engine.CATEGORIES), data=json.dumps(trial, ensure_ascii=False))
        if len(text) > max_chars and sent:
            break
        base, prompt = trial, text
        sent.append((ref, o))
    if not sent:
        raise StrategyAIError("No opportunity to analyse.")
    return prompt, sent


# ----------------------------------------------------------------------------- validation
def _strs(v, n: int, size: int = 600) -> list[str]:
    return [str(x).strip()[:size] for x in (v if isinstance(v, list) else [v] if isinstance(v, str) else []) if str(x).strip()][:n]


def _sentence(text: str, pos: int) -> str:
    a = max(text.rfind(".", 0, pos), text.rfind("\n", 0, pos)) + 1
    b = min([i for i in (text.find(".", pos), text.find("\n", pos)) if i != -1] or [len(text)])
    return text[a:b]


def unsupported_numbers(text: str, grounding: str) -> list[str]:
    """Numbers in the model's text that are not in the data sent to it (thousands separators ignored)."""
    ground = set(re.findall(r"\d+(?:\.\d+)?", grounding.replace(",", "")))
    out = []
    for m in NUMBER.finditer(text or ""):
        n = m.group(0).replace(",", "")
        if n not in ground and n not in ALLOWED_NUMBERS:
            out.append(m.group(0))
    return list(dict.fromkeys(out))[:5]


def invented_metrics(text: str) -> list[str]:
    out = []
    for m in INVENTED.finditer(text or ""):
        if not NEGATION.search(_sentence(text, m.start())):
            out.append(m.group(0))
    return list(dict.fromkeys(out))


def validate(parsed: Any, sent: list[tuple[str, dict]], grounding: str) -> tuple[list[dict], list[dict], dict]:
    """(valid strategies, rejected [{title, reasons}], dropped {urls, keywords}). Valid strategies carry their cited evidence
    snapshot and QRM's priority of the cited opportunities."""
    from .ai_recommend import claim_errors
    by_ref = {ref: o for ref, o in sent}
    ev_by_ref = {f"{ref}.E{i + 1}": (ref, e) for ref, o in sent for i, e in enumerate(o["evidence"][:6])}
    items = parsed.get("strategies") if isinstance(parsed, dict) else parsed if isinstance(parsed, list) else None
    if not isinstance(items, list):
        raise StrategyAIError("The AI answer has no \"strategies\" list.")
    valid, rejected, dropped = [], [], {"urls": [], "keywords": []}
    for raw in items[:MAX_STRATEGIES * 2]:
        if not isinstance(raw, dict):
            rejected.append({"title": str(raw)[:120], "reasons": ["not a strategy object"]})
            continue
        title = str(raw.get("title") or "").strip()[:200]
        reasons: list[str] = []
        fields = {k: str(raw.get(k) or "").strip()[:2000] for k in ("objective", "problem", "impact_direction", "priority_reason")}
        actions, criteria, deps = _strs(raw.get("actions"), 12), _strs(raw.get("success_criteria"), 8), _strs(raw.get("dependencies"), 8)
        for k, v in (("title", title), ("objective", fields["objective"]), ("problem", fields["problem"]), ("impact_direction", fields["impact_direction"])):
            if not v:
                reasons.append(f"missing {k}")
        if not actions:
            reasons.append("no recommended actions")
        if not criteria:
            reasons.append("no success criteria")
        refs = [r for r in _strs(raw.get("evidence_refs"), 30, 20)]
        good_refs = [r for r in refs if r in ev_by_ref]
        if refs and len(good_refs) < len(refs):
            reasons.append("cites evidence that does not exist: " + ", ".join(r for r in refs if r not in ev_by_ref)[:120])
        if not good_refs:
            reasons.append("cites no evidence")
        opp_refs = list(dict.fromkeys([ev_by_ref[r][0] for r in good_refs] + [r for r in _strs(raw.get("opportunity_refs"), 20, 10) if r in by_ref]))
        cited = [by_ref[r] for r in opp_refs]
        text = "\n".join([title, *fields.values(), *actions, *criteria, *deps])
        reasons += claim_errors(text, has_pagespeed=False)
        bad_nums = unsupported_numbers(text, grounding)
        if bad_nums:
            reasons.append("states numbers that are not in the data: " + ", ".join(bad_nums))
        inv = invented_metrics(text)
        if inv:
            reasons.append("uses metrics the project has no data for: " + ", ".join(inv))
        prio = str(raw.get("priority") or "").lower()
        diff = str(raw.get("difficulty") or "").lower()
        if prio not in LEVELS:
            reasons.append("priority is not high, medium or low")
        if diff not in LEVELS:
            reasons.append("difficulty is not low, medium or high")
        if reasons:
            rejected.append({"title": title or "(untitled)", "reasons": reasons})
            continue
        cited_text = json.dumps([o["evidence"] for o in cited], ensure_ascii=False).lower()
        allowed_urls = {u for o in cited for u in o["urls"]}
        urls = []
        for u in _strs(raw.get("urls"), 15, 2048):
            if u in allowed_urls or u.lower() in cited_text:
                urls.append(u)
            else:
                dropped["urls"].append(u)
        allowed_kw = {k for o in cited for k in o["keywords"]}
        kws = []
        for k in _strs(raw.get("keywords"), 12, 200):
            if k.lower() in allowed_kw or k.lower() in cited_text:
                kws.append(k.lower())
            else:
                dropped["keywords"].append(k)
        best = max(cited, key=lambda o: o["score"])
        cat = str(raw.get("category") or "").strip()
        category = cat if cat in engine.CATEGORIES else next((c for c, label in engine.CATEGORIES.items() if label.lower() == cat.lower()), best["category"])
        valid.append({
            "title": title, "category": category, "objective": fields["objective"], "problem": fields["problem"],
            "evidence": [{"ref": r, "text": ev_by_ref[r][1]["text"], "source": ev_by_ref[r][1]["source"], "opportunity_id": by_ref[ev_by_ref[r][0]]["id"],
                          "opportunity": by_ref[ev_by_ref[r][0]]["title"]} for r in good_refs],
            # affected pages: the model's (checked against the evidence), else the pages the cited opportunities name
            "urls": urls or list(dict.fromkeys(u for o in cited for u in o["urls"]))[:10],
            "keywords": list(dict.fromkeys(kws)), "actions": actions, "dependencies": deps, "success_criteria": criteria,
            "impact_direction": fields["impact_direction"], "difficulty": diff,
            "priority": best["priority"], "priority_score": best["score"],
            "priority_detail": {"score": best["score"], "components": best["score_detail"], "why": best["why_priority"], "from_opportunity": best["title"],
                                "basis": "QRM priority score of the highest-scoring opportunity this strategy cites."},
            "ai_priority": prio, "ai_priority_reason": fields["priority_reason"] or None, "opportunity_ids": [o["id"] for o in cited],
        })
    return valid, rejected, dropped


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


# ----------------------------------------------------------------------------- run (background job)
async def _ask(cfg: dict, prompt: str, max_tokens: int) -> tuple[str, dict | None]:
    from ..ai_providers import runs
    from ..integrations import ai
    answer = await ai.complete(cfg, prompt, system=SYSTEM, max_tokens=max_tokens)
    return answer, dict(runs.last_run.get() or {}) or None


async def run(ctx, site_id: int, user_id: int, provider: str | None = None, model: str | None = None, categories: list[str] | None = None,
              max_opportunities: int | None = None) -> dict:
    from ..ai_providers import manager, runs
    from ..ai_providers.errors import AIError
    from ..db import session_scope
    from .ai_recommend import _REFERENCE_NUMBERS, CHARS_PER_TOKEN, budget_for, input_limit

    with session_scope() as db:
        site, user = db.get(Site, site_id), db.get(User, user_id)
        st = ai_status(db, user, provider, model)
        if not st["enabled"]:
            raise StrategyAIError(f"AI is disabled: {st['reason']} No strategies were generated.")
        cfg = manager.resolve(db, user, TASK, provider, model)
        runs.labelled(cfg, TASK)
        ctx.update(0.05, "Collecting evidence from crawl, Search Console, keyword research and competitors", force=True)
        found = engine.discover(db, site, user, refresh=True)
        opps = [o for o in found["opportunities"] if not categories or o["category"] in categories]
        covered = set(found["coverage"])
        fresh = [o for o in opps if o["id"] not in covered]  # already addressed by an open strategy: not sent again
        if not fresh:
            return {"status": "completed", "generated": 0, "strategy_ids": [], "provider": cfg.get("provider"), "model": cfg.get("model"),
                    "opportunities_total": len(opps), "opportunities_sent": 0,
                    "message": "No opportunity without a strategy: nothing was sent to the AI." if opps else "No evidence-backed opportunity was found: nothing was sent to the AI.",
                    "unavailable_sources": [s["label"] for s in found["sources"] if s["state"] != engine.AVAILABLE]}
        existing = [{"title": s.title, "status": s.status, "category": s.category}
                    for s in db.scalars(select(SeoStrategy).where(SeoStrategy.site_id == site_id).order_by(SeoStrategy.id.desc()).limit(60))]
        existing_titles = {_norm_title(e["title"]) for e in existing}
        open_sets = [frozenset(ids or []) for (ids,) in db.execute(select(SeoStrategy.opportunity_ids).where(
            SeoStrategy.site_id == site_id, SeoStrategy.status.in_(engine.OPEN_STRATEGY)))]
        bctx = business_context(db, site)
        budget = budget_for(db, cfg.get("provider"))
    out_tokens = int(budget["output_tokens"])
    max_chars = int(input_limit(budget) * CHARS_PER_TOKEN) - len(SYSTEM)
    limit = max(1, min(int(max_opportunities or DEFAULT_OPPORTUNITIES), MAX_OPPORTUNITIES))
    prompt, sent = build_prompt(bctx, fresh, existing, found["sources"], max_chars, limit)
    grounding = prompt + " " + _REFERENCE_NUMBERS
    ctx.update(0.2, f"Asking {cfg.get('provider')} ({cfg.get('model') or 'default model'}) to analyse {len(sent)} opportunities", force=True)
    try:
        answer, info = await _ask(cfg, prompt, out_tokens)
        parsed = runs.json_object(answer)
        if parsed is None:
            ctx.update(0.6, "The answer was not valid JSON: asking once more", force=True)
            answer, info = await _ask(cfg, prompt + RETRY, out_tokens)
            parsed = runs.json_object(answer)
    except AIError as exc:
        raise StrategyAIError(f"{cfg.get('provider')} failed: {exc} No strategies were saved; the evidence is unchanged.") from exc
    if parsed is None:
        raise StrategyAIError(f"The answer from {cfg.get('provider')} was not valid JSON twice. No strategies were saved.")
    ctx.update(0.8, "Checking the strategies against the evidence", force=True)
    valid, rejected, dropped = validate(parsed, sent, grounding)
    provider_used = (info or {}).get("provider") or cfg.get("provider")
    model_used = (info or {}).get("model") or cfg.get("model")
    saved, duplicates = [], []
    with session_scope() as db:
        for v in valid:
            if _norm_title(v["title"]) in existing_titles or frozenset(v["opportunity_ids"]) in open_sets:
                duplicates.append(v["title"])
                continue
            existing_titles.add(_norm_title(v["title"]))
            open_sets.append(frozenset(v["opportunity_ids"]))
            s = SeoStrategy(site_id=site_id, created_by=user_id, job_id=ctx.job_id, status="new", ai_provider=provider_used, ai_model=model_used,
                            ai_run_uid=(info or {}).get("run_uid"), prompt_version=runs.prompt_version(TASK), **v)
            db.add(s)
            db.flush()
            db.add(SeoStrategyEvent(strategy_id=s.id, site_id=site_id, user_id=user_id, kind="created", to_status="new",
                                    changes={"provider": provider_used, "model": model_used, "job_id": ctx.job_id}, note="Generated by AI from the cited evidence."))
            saved.append(s.id)
    if not saved and not duplicates:
        why = "; ".join(f"“{r['title'][:60]}”: {', '.join(r['reasons'])}" for r in rejected[:4]) or "the answer contained no strategy"
        raise StrategyAIError(f"No strategy from {provider_used} passed the evidence checks ({len(rejected)} rejected): {why}. Nothing was saved.")
    engine.clear_cache(site_id)
    return {"status": "completed", "generated": len(saved), "strategy_ids": saved, "rejected": rejected, "duplicates": duplicates,
            "dropped": {k: list(dict.fromkeys(v))[:20] for k, v in dropped.items()}, "provider": provider_used, "model": model_used,
            "requested_provider": cfg.get("provider"), "opportunities_total": len(opps), "opportunities_sent": len(sent),
            "prompt_chars": len(prompt), "unavailable_sources": [s["label"] for s in found["sources"] if s["state"] != engine.AVAILABLE],
            "finished_at": utcnow().isoformat(timespec="seconds")}
