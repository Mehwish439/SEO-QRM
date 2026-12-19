"""QRM features: AI SEO Agent / Recommendations, change monitoring (history), website comparison and the aggregate dashboard."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..ai_providers import manager as ai_manager
from ..audit import scope_info, site_health
from ..db import get_db
from ..integrations import ai
from ..models import Alert, Competitor, Crawl, Monitor, OptChange, OptVariation, Page, Recommendation, Site, User, utcnow
from ..reports.exports import to_csv, to_xlsx
from ..security.auth import current_user, get_site_for
from ..services import actions, agent, comparison, history, strategy
from ..services.competitors import active_competitors as comp_active
from ..services.competitors import is_active as comp_is_active
from ..services.competitors import latest_crawl
from .deps import download, page_params

router = APIRouter(tags=["qrm"])
SEV = ("critical", "high", "medium", "low")


def _ai_error(exc: ai.AIError) -> HTTPException:
    return HTTPException(exc.status_code, str(exc), headers={"Retry-After": str(int(getattr(exc, "retry_after", None) or 30))} if exc.status_code == 429 else None)


def get_rec_for(db: Session, user: User, rec_id: int) -> Recommendation:
    rec = db.get(Recommendation, rec_id)
    site = db.get(Site, rec.site_id) if rec else None
    if rec is None or site is None or site.owner_id != user.id:
        raise HTTPException(404, "Recommendation not found")
    return rec


def rec_full(db: Session, recs: list[Recommendation]) -> list[dict]:
    """Recommendations with their action block (location, current and suggested version, finding type, benefit)."""
    acts = actions.actions_for(db, recs)
    return [{**agent.rec_out(r), "action": acts[r.id]} for r in recs]


# ----------------------------------------------------------------------------- AI SEO Agent
class AgentRunIn(BaseModel):
    use_ai: bool = False


@router.post("/sites/{site_id}/agent/run")
async def run_agent(site_id: int, body: AgentRunIn | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Analyse the latest completed crawl: create/refresh recommendations, detect fixes and (optionally) write an AI summary."""
    body = body or AgentRunIn()
    site = get_site_for(db, user, site_id)
    crawl = latest_crawl(db, site.id)
    if crawl is None:
        raise HTTPException(400, "Run a crawl first: the agent analyses the latest completed audit.")
    counts = agent.sync_recommendations(db, site.id, crawl)
    db.commit()
    top = list(db.scalars(select(Recommendation).where(Recommendation.site_id == site.id, Recommendation.status.in_(("pending", "planned", "in_progress")))
                          .order_by(Recommendation.priority.desc(), Recommendation.id).limit(15)))
    out: dict[str, Any] = {"crawl_id": crawl.id, "score": site_health.headline(crawl), "health": site_health.summary(crawl), "sync": counts,
                           "summary": None, "summary_error": None, "top": rec_full(db, top[:5])}
    if body.use_ai and top:
        try:
            cfg = ai_manager.resolve(db, user, "agent_summary")
            # labelled Site Health v2 (or legacy v1) so the AI never confuses the two scores
            from ..audit.rules import RULES
            from ..intelligence import context as intel_context

            ictx = intel_context.for_site(db, site)
            intel = {"project": ictx.prompt_block(), "template_issues": [
                {"issue": RULES[r].title, "pages": n, "of_pages": ictx.pages_crawled} for r, n in ictx.rule_pages.most_common(15)
                if r in RULES and ictx.is_template_issue(r)]}
            out["summary"] = await ai.complete(cfg, agent.summary_prompt(top, site.url, site_health.ai_context(crawl), intel))
            out["provider"], out["model"] = cfg.get("provider"), cfg.get("model")
        except ai.AIError as exc:
            out["summary_error"] = str(exc)  # recommendations are still created without AI
    return out


@router.get("/sites/{site_id}/recommendations")
def list_recommendations(site_id: int, status: str | None = None, severity: str | None = None, category: str | None = None,
                         source: Literal["audit", "keywords", "competitors", "serp"] | None = None, q: str | None = Query(None, max_length=200),
                         group: Literal["confirmed", "potential", "ai", "applied"] | None = None,
                         sort: Literal["priority", "updated", "severity"] = "priority", page: int = 1, per_page: int = 50,
                         user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    base = select(Recommendation).where(Recommendation.site_id == site.id)
    for col, val in ((Recommendation.status, status), (Recommendation.severity, severity), (Recommendation.category, category), (Recommendation.source, source)):
        if val:
            base = base.where(col == val)
    if q:
        base = base.where(Recommendation.url.contains(q, autoescape=True) | Recommendation.title.contains(q, autoescape=True))
    if group:
        base = base.where(actions.group_condition(group))
    total = db.scalar(select(func.count()).select_from(base.subquery()))
    order = {"priority": (Recommendation.priority.desc(), Recommendation.id), "updated": (Recommendation.updated_at.desc(),), "severity": (Recommendation.severity, Recommendation.priority.desc())}[sort]
    off, lim = page_params(page, per_page)
    rows = db.scalars(base.order_by(*order).offset(off).limit(lim)).all()
    by_status = dict(db.execute(select(Recommendation.status, func.count()).where(Recommendation.site_id == site.id).group_by(Recommendation.status)).all())
    by_sev = dict(db.execute(select(Recommendation.severity, func.count()).where(Recommendation.site_id == site.id, Recommendation.status.notin_(("rejected", "verified")))
                             .group_by(Recommendation.severity)).all())
    cats = [c for (c,) in db.execute(select(Recommendation.category).where(Recommendation.site_id == site.id).distinct().order_by(Recommendation.category))]
    by_group = {g: db.scalar(select(func.count()).where(Recommendation.site_id == site.id, actions.group_condition(g))) for g in actions.GROUPS}
    return {"total": total, "page": page, "per_page": lim, "items": rec_full(db, list(rows)), "by_status": {s: by_status.get(s, 0) for s in agent.STATUSES},
            "by_group": by_group,
            "open_by_severity": {s: by_sev.get(s, 0) for s in SEV}, "categories": cats,
            "estimate_note": "Impact and difficulty are heuristic estimates from severity and issue type. They are not predictions of rankings or traffic."}


class RecPatch(BaseModel):
    status: str | None = None
    notes: str | None = Field(None, max_length=4000)
    title: str | None = Field(None, min_length=3, max_length=200)
    fix: str | None = Field(None, max_length=4000)
    priority: int | None = Field(None, ge=0, le=100)
    severity: Literal["critical", "high", "medium", "low"] | None = None
    assigned_page: str | None = Field(None, max_length=2048)  # "" clears it


@router.patch("/recommendations/{rec_id}")
def update_recommendation(rec_id: int, body: RecPatch, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    rec = get_rec_for(db, user, rec_id)
    if body.status is not None:
        try:
            agent.set_status(rec, body.status)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    if body.notes is not None:
        rec.notes = body.notes
    if body.assigned_page and not body.assigned_page.startswith(("http://", "https://")):
        raise HTTPException(422, "The assigned page must be a full URL (https://…).")
    agent.edit(rec, body.model_dump(include={"title", "fix", "priority", "severity", "assigned_page"}, exclude_none=True), user.id)
    db.commit()
    return rec_full(db, [rec])[0]


@router.post("/recommendations/{rec_id}/ai-suggest")
async def ai_suggest(rec_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    from ..ai_providers import runs
    from ..intelligence import context as intel_context
    from ..intelligence import reasoning

    rec = get_rec_for(db, user, rec_id)
    page = db.scalar(select(Page).where(Page.crawl_id == rec.last_seen_crawl_id, Page.url == rec.url)) if rec.last_seen_crawl_id else None
    ctx = intel_context.for_site(db, db.get(Site, rec.site_id))
    intel = reasoning.ai_data(rec, page, ctx)
    try:
        cfg = ai_manager.resolve(db, user, "recommendation_fix")
        text = await ai.complete(cfg, agent.suggestion_prompt(rec, agent.page_context(db, rec.last_seen_crawl_id, rec.url),
                                                              agent.search_data(db, rec.site_id, rec.url), intel))
    except ai.AIError as exc:
        raise _ai_error(exc) from exc
    rec.ai_suggestion, rec.ai_provider = text, f"{cfg.get('provider')}:{cfg.get('model')}"
    q = reasoning.ai_quality(rec, page, ctx)
    run = runs.last_run.get()
    runs.annotate(run["run_uid"] if run else None, {f"quality_{k}": v for k, v in q["checks"].items()})
    db.commit()
    return rec_full(db, [rec])[0]


class DraftIn(BaseModel):
    variations: int = Field(3, ge=1, le=5)
    element: str | None = Field(None, max_length=30)  # for page recommendations: which element to draft (default: title)
    note: str = Field("", max_length=500)
    provider: str | None = None
    model: str | None = None


@router.post("/recommendations/{rec_id}/draft-change")
async def draft_change(rec_id: int, body: DraftIn | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Create the concrete replacement for a recommendation as a *suggested* change in the approval workflow (AI Optimization).

    Text elements (title, meta description, H1, introduction) are drafted by the AI optimizer from the page's crawl data and
    Search Console queries. Tags, URLs and link targets that follow from measured data are created without AI. Nothing is
    published: the change waits for review, approval and a person confirming it was published."""
    from ..optimization import optimizer, workflow
    from .optimization import change_out

    body = body or DraftIn()
    rec = get_rec_for(db, user, rec_id)
    site = db.get(Site, rec.site_id)
    info = actions.actions_for(db, [rec])[rec.id]
    element = info["element"]
    if info.get("drafting") == "page_report":  # an existing page to strengthen for a keyword group: read the page, draft one element
        from .page_reports import GenerateIn, generate_for

        head = (rec.related_keywords or [None])[0]
        res = await generate_for(db, user, site, GenerateIn(url=(rec.details or {}).get("assigned_page") or rec.url, element=body.element or "title", target_query=head, rec_id=rec.id,
                                                            note=body.note, provider=body.provider, model=body.model))
        return {**res, "change": res["changes"][0] if res["changes"] else None, "recommendation": rec_full(db, [rec])[0]}
    if rec.rule_id in actions.TEXT_ELEMENT:
        note = f"Fix this audit finding: {rec.title}. {rec.problem}. {body.note}".strip()[:500]
        try:
            ch = await optimizer.generate_change(db, site, user, url=rec.url, element=element, n=body.variations, note=note,
                                                 provider=body.provider, model=body.model)
        except optimizer.OptimizerError as exc:
            raise HTTPException(502, str(exc)) from exc
        except ai.AIError as exc:
            raise _ai_error(exc) from exc
    elif info["suggested"]:
        ch = OptChange(site_id=site.id, url=rec.url, element=element, original_value=info["current"], proposed_value=info["suggested"],
                       rationale=info["note"], high_impact=element in workflow.HIGH_IMPACT_ELEMENTS, status="suggested", source="rule",
                       created_by=user.id, details={})
        db.add(ch)
        db.flush()
        workflow.record_version(db, ch, "original", ch.original_value, None, "Value seen by the latest crawl")
        workflow.record_version(db, ch, "proposed", ch.proposed_value, user.id, "Derived from measured crawl data (no AI)")
        workflow.log(db, site.id, "change", ch.id, "created", user.id, None, "suggested", f"From recommendation #{rec.id}")
    else:
        raise HTTPException(422, "No exact replacement can be derived for this finding from the measured data. "
                                 "Follow the recommended change; the affected items are listed under “Current version”.")
    ch.details = {**(ch.details or {}), "recommendation_id": rec.id, "rule_id": rec.rule_id}
    if rec.status == "pending":
        agent.set_status(rec, "in_progress")
    db.commit()
    variations = db.scalars(select(OptVariation).where(OptVariation.change_id == ch.id)).all()
    return {"change": change_out(ch, variations), "recommendation": rec_full(db, [rec])[0]}


@router.post("/sites/{site_id}/recommendations/verify")
def verify_recommendations(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Re-check applied recommendations against the latest completed crawl (run a new crawl first to get fresh evidence)."""
    site = get_site_for(db, user, site_id)
    crawl = latest_crawl(db, site.id)
    if crawl is None:
        raise HTTPException(400, "No completed crawl to verify against")
    counts = agent.sync_recommendations(db, site.id, crawl)
    db.commit()
    return {"crawl_id": crawl.id, "sync": counts}


@router.get("/sites/{site_id}/recommendations/export")
def export_recommendations(site_id: int, format: Literal["csv", "xlsx"] = "csv", user: User = Depends(current_user), db: Session = Depends(get_db)):
    site = get_site_for(db, user, site_id)
    recs = list(db.scalars(select(Recommendation).where(Recommendation.site_id == site.id).order_by(Recommendation.priority.desc())))
    rows = [{**{k: r[k] for k in ("priority", "severity", "status", "title", "url", "category", "impact", "difficulty", "why", "fix")},
             "finding_type": r["action"]["finding_type"], "location": r["action"]["location"],
             "current_version": r["action"]["current"] or "Not available", "suggested_version": (r["action"]["change"] or {}).get("proposed_value") or r["action"]["suggested"] or "",
             "suggested_by": ({"ai": "AI (review before use)", "rule": "Derived from crawl data", "manual": "User"}.get((r["action"]["change"] or {}).get("source"), "")
                              if r["action"]["change"] else ("Derived from crawl data" if r["action"]["suggested"] else "")),
             "expected_benefit": r["action"]["expected_benefit"], **{k: r[k] for k in ("ai_suggestion", "verification", "notes")}}
            for r in rec_full(db, recs)]
    if format == "xlsx":
        return download(to_xlsx({"Recommendations": rows}), "recommendations.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return download(to_csv(rows), "recommendations.csv", "text/csv")


# ----------------------------------------------------------------------------- change monitoring
@router.get("/sites/{site_id}/history/compare")
def history_compare(site_id: int, days: int = Query(14, ge=1, le=365), baseline_id: int | None = None, latest_id: int | None = None,
                    user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return history.compare(db, get_site_for(db, user, site_id).id, days, baseline_id, latest_id)


@router.get("/sites/{site_id}/history/trend")
def history_trend(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return {"points": history.trend(db, get_site_for(db, user, site_id).id), "windows": list(history.WINDOWS)}


@router.get("/sites/{site_id}/history/url")
def history_url(site_id: int, url: str = Query(..., max_length=2048), user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return {"url": url, "history": history.url_history(db, get_site_for(db, user, site_id).id, url)}


@router.get("/sites/{site_id}/history/export")
def history_export(site_id: int, days: int = Query(14, ge=1, le=365), user: User = Depends(current_user), db: Session = Depends(get_db)):
    res = history.compare(db, get_site_for(db, user, site_id).id, days)
    if not res.get("available"):
        raise HTTPException(400, res["reason"])
    sc = res.get("scope_change") or {}
    note = "Crawl scope corrected between these audits: changes reflect the new scope, not SEO improvements or declines." if sc.get("changed") else ""
    rows = [{"change": kind, **i, "scope_corrected": "yes" if sc.get("changed") else "no", "comparison_note": note}
            for kind in ("new", "fixed", "unchanged") for i in res["issues"][kind]["items"]]
    return download(to_csv(rows), f"changes-{days}d.csv", "text/csv")


# ----------------------------------------------------------------------------- website comparison
class CompareIn(BaseModel):
    site_ids: list[int] = Field(default_factory=list, max_length=6)
    competitor_ids: list[int] = Field(default_factory=list, max_length=10)


def _compare(db: Session, user: User, body: CompareIn) -> dict:
    try:
        return comparison.compare_sites(db, user, body.site_ids, body.competitor_ids)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/comparison/options")
def comparison_options(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    sites = db.scalars(select(Site).where(Site.owner_id == user.id).order_by(Site.name)).all()
    comps = db.execute(select(Competitor, Site.name).join(Site, Site.id == Competitor.site_id).where(Site.owner_id == user.id)).all()
    return {"sites": [{"id": s.id, "name": s.name, "url": s.url, "crawled": latest_crawl(db, s.id) is not None} for s in sites],
            "competitors": [{"id": c.id, "name": c.name, "url": c.url, "site": sn, "crawled": latest_crawl(db, c.site_id, c.id) is not None}
                            for c, sn in comps if comp_is_active(c)]}


@router.post("/comparison")
def run_comparison(body: CompareIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return _compare(db, user, body)


@router.post("/comparison/ai")
async def comparison_ai(body: CompareIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    import json
    res = _compare(db, user, body)
    slim = {"reference_site": res["base"], "metrics": [{"metric": m["label"], "values": dict(zip([e["name"] for e in res["entities"]], m["values"], strict=True))} for m in res["metrics"]],
            "term_gaps": res["term_gaps"], "gaps_shared_by_competitors": res["gaps_shared_by_competitors"], "strengths": res["your_strengths"],
            "weaknesses": res["your_weaknesses"], "competitor_strengths": res["competitor_strengths"],
            "sample_titles": {e["name"]: [s["title"] for s in e["samples"]][:6] for e in res["entities"]}}
    prompt = (f"TASK: {ai.TASKS['comparison_gap']['instruction']} Give: (1) where the reference site is behind, (2) content/keyword gaps with example topics, "
              "(3) 5 prioritised actions. Do not claim traffic or ranking numbers.\n\nDATA (JSON):\n" + json.dumps(slim, ensure_ascii=False, default=str)[:24000])
    try:
        cfg = ai_manager.resolve(db, user, "comparison_gap")
        text = await ai.complete(cfg, prompt)
    except ai.AIError as exc:
        raise _ai_error(exc) from exc
    return {"output": text, "provider": cfg.get("provider"), "model": cfg.get("model"),
            "grounding": "Generated from the measured comparison data above. Verify before acting."}


@router.post("/comparison/export")
def export_comparison(body: CompareIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    res = _compare(db, user, body)
    names = [e["name"] for e in res["entities"]]
    rows = [{"metric": m["label"], **dict(zip(names, m["values"], strict=True))} for m in res["metrics"]]
    rows += [{"metric": f"Term gap vs {g['vs']}", names[0]: ", ".join(t["term"] for t in g["terms_you_lack"][:15])} for g in res["term_gaps"]]
    return download(to_csv(rows), "website-comparison.csv", "text/csv")


# ----------------------------------------------------------------------------- aggregate dashboard
def _audit_score(c: Crawl) -> dict:
    h = site_health.summary(c) if c.status == "completed" else None
    return {"score": h["score"] if h else None, "version": h["version"] if h else None, "legacy": h["legacy"] if h else None,
            "score_status": h["status"] if h else None}



@router.get("/qrm/dashboard")
def qrm_dashboard(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    sites = db.scalars(select(Site).where(Site.owner_id == user.id).order_by(Site.name)).all()
    ids = [s.id for s in sites]
    names = {s.id: s.name for s in sites}
    sev_total, by_version, monitored, per_site = dict.fromkeys(SEV, 0), {1: [], 2: []}, 0, []
    for s in sites:
        c = latest_crawl(db, s.id)
        st = (c.stats or {}) if c else {}
        h = site_health.summary(c) if c else None
        if c:
            for k in SEV:
                sev_total[k] += int((st.get("issues_by_severity") or {}).get(k, 0))
            monitored += int(st.get("indexable_pages") or c.pages_crawled or 0)
            if h and h["score"] is not None:
                by_version[h["version"]].append(h["score"])
        prev = history.completed(db, s.id)
        change = site_health.score_change(prev[-1], prev[-2]) if len(prev) >= 2 else {"change": None, "formula_changed": False, "scope_changed": False, "note": None}
        per_site.append({"id": s.id, "name": s.name, "score": h["score"] if h else None, "health": h, "score_change": change["change"],
                         "formula_changed": change["formula_changed"], "scope_changed": change["scope_changed"], "score_change_note": change["note"],
                         "scope": scope_info.scope_of(c) if c else None,
                         "last_audit": c.finished_at.isoformat() if c and c.finished_at else None,
                         "issues_by_severity": st.get("issues_by_severity", {}) if c else {}})
    # Overall health never averages scores of different formulas: Site Health v2 sites only; legacy v1 only when no site has v2 yet
    version = 2 if by_version[2] else 1 if by_version[1] else None
    pool = by_version.get(version or 0, [])
    legacy_sites = [p["name"] for p in per_site if p["health"] and p["health"]["legacy"]]
    health = {"score": round(sum(pool) / len(pool), 1) if pool else None, "version": version,
              "label": site_health.LABEL if version == 2 else site_health.LEGACY_LABEL if version == 1 else None, "sites_scored": len(pool),
              "mixed_versions": bool(by_version[2]) and bool(legacy_sites), "legacy_sites": legacy_sites if version == 2 else []}
    # combined trend per formula version: mean of every site's most recent score of that version as of each completed audit
    trend, legacy_trend = [], []
    events = []
    done = list(db.scalars(select(Crawl).where(Crawl.site_id.in_(ids), Crawl.competitor_id.is_(None), Crawl.status == "completed",
                                               Crawl.finished_at.is_not(None)))) if ids else []
    corrected = {cid for sid in ids for cid, a in scope_info.annotate([c for c in done if c.site_id == sid]).items() if a["scope_corrected"]}
    for c in done:
        h = site_health.summary(c)
        if h and h["score"] is not None:
            events.append((c.finished_at, c.site_id, h["score"], h["version"], c.id in corrected))
    latest: dict[int, dict[int, float]] = {1: {}, 2: {}}
    for when, sid, sc, ver, fixed in sorted(events, key=lambda e: e[0]):
        latest[ver][sid] = sc
        (trend if ver == 2 else legacy_trend).append({"date": when.isoformat(), "score": round(sum(latest[ver].values()) / len(latest[ver]), 1),
                                                      "version": ver, "scope_corrected": fixed})
    if not trend:  # no Site Health v2 audit yet: the main trend is the legacy v1 series (each point carries its version)
        trend, legacy_trend = legacy_trend, []
    recs_by_status = dict(db.execute(select(Recommendation.status, func.count()).where(Recommendation.site_id.in_(ids)).group_by(Recommendation.status)).all()) if ids else {}
    top = db.scalars(select(Recommendation).where(Recommendation.site_id.in_(ids), Recommendation.status.in_(("pending", "planned", "in_progress"))).order_by(Recommendation.priority.desc()).limit(6)).all() if ids else []
    recent = db.scalars(select(Crawl).where(Crawl.site_id.in_(ids), Crawl.competitor_id.is_(None)).order_by(Crawl.id.desc()).limit(8)).all() if ids else []
    mons = db.scalars(select(Monitor).where(Monitor.site_id.in_(ids), Monitor.kind == "audit")).all() if ids else []
    competitors = sum(len(comp_active(db, i)) for i in ids)
    unread = db.scalar(select(func.count()).select_from(Alert).where(Alert.site_id.in_(ids), Alert.read.is_(False))) if ids else 0
    return {"sites": len(sites), "monitored_pages": monitored, "health_score": health["score"], "health": health, "issues_by_severity": sev_total,
            "per_site": per_site, "trend": trend[-60:], "legacy_trend": legacy_trend[-60:], "recommendations": {"by_status": {s: recs_by_status.get(s, 0) for s in agent.STATUSES},
                                                                              "top": [{**agent.rec_out(r), "site": names.get(r.site_id)} for r in top]},
            "recent_audits": [{"id": c.id, "site": names.get(c.site_id), "status": c.status, **_audit_score(c), "pages": c.pages_crawled,
                               "scope_corrected": c.id in corrected,
                               "at": (c.finished_at or c.created_at).isoformat()} for c in recent],
            "scheduled_audits": [{"id": m.id, "site": names.get(m.site_id), "enabled": m.enabled, "interval_hours": m.interval_hours, "last_run": m.last_run.isoformat() if m.last_run else None,
                                  "next_run": m.next_run.isoformat() if m.next_run else None, "last_status": m.last_status} for m in mons],
            "competitors": competitors, "unread_alerts": unread, "ai_providers_configured": [p for p in ai_manager.user_provider_ids() if ai_manager.is_configured(db, user.id, p)],
            "generated_at": utcnow().isoformat()}


# ----------------------------------------------------------------------------- growth plan
@router.post("/sites/{site_id}/strategy")
async def growth_plan(site_id: int, body: AgentRunIn | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Evidence-based growth plan: rule-based actions always, an AI-written plan when ``use_ai`` and a provider is configured."""
    body = body or AgentRunIn()
    site = get_site_for(db, user, site_id)
    ev = strategy.gather(db, site)
    db.commit()
    acts = strategy.actions(ev)
    out: dict[str, Any] = {"evidence": ev, "actions": acts, "plan": None, "plan_error": None, "generated_at": utcnow().isoformat(),
                           "note": "Actions come from measured data. Estimated clicks are rough and are not forecasts of rankings, traffic or revenue."}
    if body.use_ai:
        try:
            cfg = ai_manager.resolve(db, user, "growth_plan")
            out["plan"] = await ai.complete(cfg, strategy.prompt(site, ev, acts))
            out["provider"], out["model"] = cfg.get("provider"), cfg.get("model")
        except ai.AIError as exc:
            out["plan_error"] = str(exc)
    return out