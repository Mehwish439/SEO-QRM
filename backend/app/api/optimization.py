"""AI optimisation API: opportunities, proposed changes with variations and approval, internal-link suggestions,
before/after results, the AI performance analyst and the audit log. Every route checks site ownership."""
from __future__ import annotations

import json
from collections import Counter
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, object_session

from ..ai_providers import manager as ai_manager
from ..db import get_db
from ..integrations import ai
from ..models import OptAuditLog, OptChange, OptMeasurement, OptOpportunity, OptPageVersion, OptVariation, Site, User
from ..optimization import opportunities as opp_engine
from ..optimization import optimizer, results, workflow
from ..security.auth import current_user, get_site_for
from ..services.actions import ELEMENT_LABEL
from .deps import page_params

router = APIRouter(tags=["optimization"])
IMPACT_ORDER = {"high": 0, "medium": 1, "low": 2}


def _ai_error(exc: ai.AIError) -> HTTPException:
    return HTTPException(exc.status_code, str(exc), headers={"Retry-After": str(int(getattr(exc, "retry_after", None) or 30))} if exc.status_code == 429 else None)


def _opp_for(db: Session, user: User, opp_id: int) -> tuple[OptOpportunity, Site]:
    opp = db.get(OptOpportunity, opp_id)
    site = db.get(Site, opp.site_id) if opp else None
    if opp is None or site is None or site.owner_id != user.id:
        raise HTTPException(404, "Opportunity not found")
    return opp, site


def _change_for(db: Session, user: User, change_id: int) -> tuple[OptChange, Site]:
    ch = db.get(OptChange, change_id)
    site = db.get(Site, ch.site_id) if ch else None
    if ch is None or site is None or site.owner_id != user.id:
        raise HTTPException(404, "Change not found")
    return ch, site


def change_out(ch: OptChange, variations: list[OptVariation] | None = None) -> dict:
    out = {"id": ch.id, "site_id": ch.site_id, "opportunity_id": ch.opportunity_id, "url": ch.url, "element": ch.element,
           "element_label": optimizer.ELEMENTS.get(ch.element, {}).get("label", "Internal link" if ch.element == "internal_link" else ELEMENT_LABEL.get(ch.element, ch.element)),
           "original_value": ch.original_value, "proposed_value": ch.proposed_value, "rationale": ch.rationale, "details": ch.details,
           "target_query": ch.target_query, "high_impact": ch.high_impact, "status": ch.status, "source": ch.source, "ai_provider": ch.ai_provider,
           "applied_via": ch.applied_via, "applied_at": ch.applied_at.isoformat() if ch.applied_at else None, "baseline": ch.baseline,
           "created_at": ch.created_at.isoformat(), "updated_at": ch.updated_at.isoformat(),
           "allowed_transitions": list(workflow.USER_TRANSITIONS.get(ch.status, ())), "editable": ch.status in workflow.EDITABLE,
           "version": ch.version or 1, "approved_version": ch.approved_version, "approved_at": ch.approved_at.isoformat() if ch.approved_at else None,
           "approval_valid": workflow.approval_valid(ch), "rejection_reason": ch.rejection_reason, "wp_page_id": ch.wp_page_id,
           **_publishing(ch)}
    if variations is not None:
        out["variations"] = [{"id": v.id, "label": v.label, "value": v.value, "rationale": v.rationale, "metrics": v.metrics, "selected": v.selected}
                             for v in sorted(variations, key=lambda v: v.label)]
    return out


def _publishing(ch: OptChange) -> dict:
    if ch.wp_page_id is None:
        return {"can_publish_automatically": False, "publish_status": "unsupported", "publish_method": None, "publish_category": "not_synced",
                "publish_note": "This page is not synced from a connected WordPress site. Publish the approved text yourself, then mark it applied."}
    from ..models import WpConnection, WpPage
    from ..wordpress import elementor

    db = object_session(ch)
    page = db.get(WpPage, ch.wp_page_id) if db is not None else None
    conn = db.get(WpConnection, page.connection_id) if page is not None else None
    return elementor.publish_status(ch, page, (conn.capabilities if conn else None) or {})


def _log_out(r: OptAuditLog) -> dict:
    return {"id": r.id, "entity": r.entity, "entity_id": r.entity_id, "action": r.action, "from_status": r.from_status, "to_status": r.to_status,
            "note": r.note, "user_id": r.user_id, "created_at": r.created_at.isoformat()}


# ----------------------------------------------------------------------------- dashboard
@router.get("/sites/{site_id}/optimization/summary")
def summary(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    opps = db.execute(select(OptOpportunity.status, OptOpportunity.type, OptOpportunity.impact).where(OptOpportunity.site_id == site.id)).all()
    open_ = [(t, i) for s, t, i in opps if s == "open"]
    changes = db.execute(select(OptChange.status, OptChange.element).where(OptChange.site_id == site.id)).all()
    verdicts = db.execute(select(OptMeasurement.window_days, OptMeasurement.verdict, OptMeasurement.status).join(OptChange, OptChange.id == OptMeasurement.change_id)
                          .where(OptChange.site_id == site.id)).all()
    last_run = db.scalar(select(func.max(OptOpportunity.last_seen_at)).where(OptOpportunity.site_id == site.id))
    return {"opportunities": {"total": len(opps), "by_status": dict(Counter(s for s, _t, _i in opps)),
                              "open_by_type": dict(Counter(t for t, _i in open_)), "open_by_impact": dict(Counter(i for _t, i in open_))},
            "changes": {"total": len(changes), "by_status": dict(Counter(s for s, _e in changes)), "by_element": dict(Counter(e for _s, e in changes))},
            "results": {"by_window": {str(w): dict(Counter(v or s for ww, v, s in verdicts if ww == w)) for w in results.WINDOWS}},
            "last_detection": last_run.isoformat() if last_run else None,
            "types": {k: v["label"] for k, v in opp_engine.TYPES.items()}, "statuses": list(workflow.STATUSES),
            "elements": {k: v["label"] for k, v in optimizer.ELEMENTS.items()}}


# ----------------------------------------------------------------------------- opportunities
@router.post("/sites/{site_id}/opportunities/detect")
def detect(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    out = opp_engine.sync(db, site, user.id)
    db.commit()
    return out


@router.get("/sites/{site_id}/opportunities")
def list_opportunities(site_id: int, status: str | None = "open", type: str | None = None, impact: str | None = None,
                       difficulty: str | None = None, confidence: str | None = None, q: str | None = Query(None, max_length=200),
                       sort: Literal["priority", "impact", "newest"] = "priority", page: int = 1, per_page: int = 50,
                       user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    cond = [OptOpportunity.site_id == site.id]
    for col, val in ((OptOpportunity.status, status), (OptOpportunity.type, type), (OptOpportunity.impact, impact),
                     (OptOpportunity.difficulty, difficulty), (OptOpportunity.confidence, confidence)):
        if val and val != "all":
            cond.append(col == val)
    if q:
        like = f"%{q.lower()}%"
        cond.append(func.lower(OptOpportunity.title).like(like) | func.lower(func.coalesce(OptOpportunity.url, "")).like(like)
                    | func.lower(func.coalesce(OptOpportunity.query, "")).like(like))
    rows = db.scalars(select(OptOpportunity).where(*cond)).all()
    key = {"priority": lambda o: (-o.priority, o.id), "impact": lambda o: (IMPACT_ORDER.get(o.impact, 3), -o.priority),
           "newest": lambda o: (-o.first_seen_at.timestamp(), o.id)}[sort]
    rows = sorted(rows, key=key)
    offset, limit = page_params(page, per_page)
    ids = [o.id for o in rows[offset:offset + limit]]
    n_changes = dict(db.execute(select(OptChange.opportunity_id, func.count()).where(OptChange.opportunity_id.in_(ids)).group_by(OptChange.opportunity_id)).all()) if ids else {}
    return {"total": len(rows), "items": [{**opp_engine.opp_out(o), "changes": n_changes.get(o.id, 0)} for o in rows[offset:offset + limit]]}


@router.get("/opportunities/{opp_id}")
def get_opportunity(opp_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    opp, _site = _opp_for(db, user, opp_id)
    changes = db.scalars(select(OptChange).where(OptChange.opportunity_id == opp.id).order_by(OptChange.id.desc())).all()
    log = db.scalars(select(OptAuditLog).where(OptAuditLog.entity == "opportunity", OptAuditLog.entity_id == opp.id).order_by(OptAuditLog.id)).all()
    return {**opp_engine.opp_out(opp), "changes_list": [change_out(c) for c in changes], "log": [_log_out(r) for r in log],
            "suggested_element": optimizer.suggest_element(opp.type, optimizer.latest_page(db, _site, opp.url) if opp.url else None, opp.query)}


class OppPatch(BaseModel):
    status: Literal["open", "dismissed"]
    note: str = Field("", max_length=2000)


@router.patch("/opportunities/{opp_id}")
def patch_opportunity(opp_id: int, body: OppPatch, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    opp, _site = _opp_for(db, user, opp_id)
    try:
        workflow.set_opportunity_status(db, opp, body.status, user.id, body.note)
    except workflow.WorkflowError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    return opp_engine.opp_out(opp)


@router.post("/opportunities/{opp_id}/explain")
async def explain_opportunity(opp_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    opp, site = _opp_for(db, user, opp_id)
    page = optimizer.latest_page(db, site, opp.url) if opp.url else None
    data = {"opportunity": {k: v for k, v in opp_engine.opp_out(opp).items() if k not in ("ai_explanation", "ai_provider", "id")},
            "page": None if page is None else {"title": page.title, "h1": page.h1, "meta_description": page.meta_description, "word_count": page.word_count,
                                               "inlinks": page.inlinks}}
    try:
        cfg = ai_manager.resolve(db, user, "opportunity_explain")
        text = await ai.complete(cfg, ai.build_prompt("opportunity_explain", data), max_tokens=1200)
    except ai.AIError as exc:
        raise _ai_error(exc) from exc
    opp.ai_explanation, opp.ai_provider = text, f"{cfg.get('provider')}:{cfg.get('model')}"
    workflow.log(db, site.id, "opportunity", opp.id, "ai_explanation", user.id, note=opp.ai_provider)
    db.commit()
    return opp_engine.opp_out(opp)


# ----------------------------------------------------------------------------- page optimizer / changes
class OptimizeIn(BaseModel):
    element: str
    url: str | None = Field(None, max_length=2048)
    target_query: str | None = Field(None, max_length=300)
    variations: int = Field(3, ge=1, le=5)
    note: str = Field("", max_length=500)
    provider: str | None = None
    model: str | None = None


async def _optimize(db: Session, user: User, site: Site, body: OptimizeIn, opp: OptOpportunity | None) -> dict:
    url = body.url or (opp.url if opp else None)
    if not url:
        raise HTTPException(422, "A page URL is required.")
    try:
        ch = await optimizer.generate_change(db, site, user, url=url, element=body.element, target_query=body.target_query or (opp.query if opp else None),
                                             opportunity=opp, n=body.variations, note=body.note, provider=body.provider, model=body.model)
    except optimizer.OptimizerError as exc:
        raise HTTPException(422 if "Unsupported" in str(exc) else 502, str(exc)) from exc
    except ai.AIError as exc:
        raise _ai_error(exc) from exc
    db.commit()
    return change_out(ch, db.scalars(select(OptVariation).where(OptVariation.change_id == ch.id)).all())


@router.post("/opportunities/{opp_id}/optimize")
async def optimize_opportunity(opp_id: int, body: OptimizeIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    opp, site = _opp_for(db, user, opp_id)
    return await _optimize(db, user, site, body, opp)


@router.post("/sites/{site_id}/optimize")
async def optimize_page(site_id: int, body: OptimizeIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return await _optimize(db, user, get_site_for(db, user, site_id), body, None)


class InternalLinksIn(BaseModel):
    target_url: str | None = Field(None, max_length=2048)
    max_sources: int = Field(8, ge=1, le=20)
    use_ai: bool = True


async def _links(db: Session, user: User, site: Site, target: str | None, opp: OptOpportunity | None, max_sources: int, use_ai: bool = True) -> dict:
    if not target:
        raise HTTPException(422, "target_url is required.")
    try:
        res = await optimizer.suggest_internal_links(db, site, user, target, opp, max_sources, use_ai=use_ai)
    except optimizer.OptimizerError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    return {**{k: v for k, v in res.items() if k != "created"}, "created": [change_out(c) for c in res["created"]]}


@router.post("/opportunities/{opp_id}/internal-links")
async def opportunity_internal_links(opp_id: int, body: InternalLinksIn | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    opp, site = _opp_for(db, user, opp_id)
    body = body or InternalLinksIn()
    return await _links(db, user, site, body.target_url or opp.url, opp, body.max_sources, body.use_ai)


@router.post("/sites/{site_id}/internal-links/suggest")
async def site_internal_links(site_id: int, body: InternalLinksIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return await _links(db, user, get_site_for(db, user, site_id), body.target_url, None, body.max_sources, body.use_ai)


class ManualChangeIn(BaseModel):
    url: str = Field(..., max_length=2048)
    element: str = Field(..., max_length=30)
    proposed_value: str = Field(..., min_length=1, max_length=20000)
    rationale: str = Field("", max_length=2000)
    target_query: str | None = Field(None, max_length=300)


@router.post("/sites/{site_id}/changes", status_code=201)
def create_change(site_id: int, body: ManualChangeIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    allowed = set(optimizer.ELEMENTS) | {"internal_link"} | workflow.HIGH_IMPACT_ELEMENTS
    if body.element not in allowed:
        raise HTTPException(422, f"Unknown element. Choose one of: {', '.join(sorted(allowed))}.")
    page = optimizer.latest_page(db, site, body.url)
    ch = OptChange(site_id=site.id, url=page.url if page else body.url, element=body.element, original_value=optimizer.current_value(page, body.element),
                   proposed_value=body.proposed_value.strip(), rationale=body.rationale, target_query=body.target_query,
                   high_impact=body.element in workflow.HIGH_IMPACT_ELEMENTS, status="suggested", source="manual", created_by=user.id, details={})
    db.add(ch)
    db.flush()
    workflow.record_version(db, ch, "original", ch.original_value, None, "Value seen by the latest crawl" if page else "Page not in the latest crawl")
    workflow.record_version(db, ch, "proposed", ch.proposed_value, user.id, "Written by a user")
    workflow.log(db, site.id, "change", ch.id, "created", user.id, None, "suggested", "Manual change")
    db.commit()
    return change_out(ch, [])


@router.get("/sites/{site_id}/changes")
def list_changes(site_id: int, status: str | None = None, element: str | None = None, q: str | None = Query(None, max_length=200),
                 page: int = 1, per_page: int = 50, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    cond = [OptChange.site_id == site.id]
    if status and status != "all":
        cond.append(OptChange.status.in_(status.split(",")))
    if element and element != "all":
        cond.append(OptChange.element == element)
    if q:
        cond.append(func.lower(OptChange.url).like(f"%{q.lower()}%") | func.lower(OptChange.proposed_value).like(f"%{q.lower()}%"))
    total = db.scalar(select(func.count()).select_from(OptChange).where(*cond))
    offset, limit = page_params(page, per_page)
    rows = db.scalars(select(OptChange).where(*cond).order_by(OptChange.updated_at.desc(), OptChange.id.desc()).offset(offset).limit(limit)).all()
    return {"total": total, "items": [change_out(c) for c in rows]}


@router.get("/changes/{change_id}")
def get_change(change_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    ch, site = _change_for(db, user, change_id)
    page = optimizer.latest_page(db, site, ch.url)
    variations = db.scalars(select(OptVariation).where(OptVariation.change_id == ch.id)).all()
    versions = db.scalars(select(OptPageVersion).where(OptPageVersion.change_id == ch.id).order_by(OptPageVersion.id)).all()
    log = db.scalars(select(OptAuditLog).where(OptAuditLog.entity == "change", OptAuditLog.entity_id == ch.id).order_by(OptAuditLog.id)).all()
    meas = db.scalars(select(OptMeasurement).where(OptMeasurement.change_id == ch.id).order_by(OptMeasurement.window_days)).all()
    history = db.scalars(select(OptPageVersion).where(OptPageVersion.site_id == ch.site_id, OptPageVersion.url == ch.url,
                                                      OptPageVersion.element == ch.element, OptPageVersion.kind.in_(("applied", "reverted")))
                         .order_by(OptPageVersion.id)).all()
    vout = lambda v: {"id": v.id, "change_id": v.change_id, "kind": v.kind, "value": v.value, "note": v.note, "user_id": v.user_id,  # noqa: E731
                      "created_at": v.created_at.isoformat()}
    return {**change_out(ch, variations), "versions": [vout(v) for v in versions], "element_history": [vout(v) for v in history],
            "log": [_log_out(r) for r in log], "measurements": [results.measurement_out(m) for m in meas],
            "page_context": None if page is None else {"title": page.title, "meta_description": page.meta_description, "h1": page.h1}}


class ChangePatch(BaseModel):
    proposed_value: str = Field(..., min_length=1, max_length=20000)


@router.patch("/changes/{change_id}")
def edit_change(change_id: int, body: ChangePatch, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    ch, _site = _change_for(db, user, change_id)
    try:
        workflow.edit_proposed(db, ch, body.proposed_value, user.id)
    except workflow.WorkflowError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    return get_change(change_id, user, db)


class SelectIn(BaseModel):
    variation_id: int


@router.post("/changes/{change_id}/select-variation")
def choose_variation(change_id: int, body: SelectIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    ch, _site = _change_for(db, user, change_id)
    var = db.get(OptVariation, body.variation_id)
    if var is None or var.change_id != ch.id:
        raise HTTPException(404, "Variation not found")
    try:
        optimizer.select_variation(db, ch, var, user.id)
    except workflow.WorkflowError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    return get_change(change_id, user, db)


class StatusIn(BaseModel):
    to: str
    note: str = Field("", max_length=2000)
    confirm_high_impact: bool = False
    applied_on: str | None = Field(None, description="YYYY-MM-DD the change went live, when marking applied (defaults to now)")


@router.post("/changes/{change_id}/status")
def change_status(change_id: int, body: StatusIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    from datetime import date, datetime

    ch, _site = _change_for(db, user, change_id)
    try:
        workflow.transition(db, ch, body.to, user.id, note=body.note, confirm_high_impact=body.confirm_high_impact)
    except workflow.WorkflowError as exc:
        raise HTTPException(422, str(exc)) from exc
    if body.to == "applied":
        if body.applied_on:
            try:
                d = date.fromisoformat(body.applied_on)
            except ValueError as exc:
                raise HTTPException(422, "applied_on must be YYYY-MM-DD") from exc
            if d > date.today():
                raise HTTPException(422, "applied_on cannot be in the future")
            ch.applied_at = datetime(d.year, d.month, d.day, 12)
        ch.baseline = results.baseline(db, ch, ch.applied_at.date())
    _sync_recommendation(db, ch, body.to)
    db.commit()
    return get_change(change_id, user, db)


class BulkStatusIn(BaseModel):
    ids: list[int] = Field(..., min_length=1, max_length=200)
    to: Literal["approved", "rejected", "under_review"]
    note: str = Field("", max_length=2000)
    confirm_high_impact: bool = False


@router.post("/sites/{site_id}/changes/bulk-status")
def bulk_status(site_id: int, body: BulkStatusIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Approve or reject several changes. Each change is approved individually (its own version and hash); a change that cannot
    move is reported and the others still move. A rejection reason is recorded on every rejected change."""
    site = get_site_for(db, user, site_id)
    if body.to == "rejected" and not body.note.strip():
        raise HTTPException(422, "Give a reason for the rejection.")
    out = []
    for cid in dict.fromkeys(body.ids):
        ch = db.get(OptChange, cid)
        if ch is None or ch.site_id != site.id:
            out.append({"id": cid, "ok": False, "error": "Change not found"})
            continue
        try:
            workflow.transition(db, ch, body.to, user.id, note=body.note, confirm_high_impact=body.confirm_high_impact)
            _sync_recommendation(db, ch, body.to)
            out.append({"id": cid, "ok": True, "status": ch.status, "version": ch.version})
        except workflow.WorkflowError as exc:
            out.append({"id": cid, "ok": False, "error": str(exc)})
    db.commit()
    return {"results": out, "moved": sum(r["ok"] for r in out), "failed": sum(not r["ok"] for r in out)}


@router.post("/changes/{change_id}/verify")
async def verify_change(change_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Fetch the page now and check that the approved text is live. Only published changes can be verified; the result is stored
    with what was expected and what was found. A change is never verified by approval or by marking it published."""
    from ..optimization import verify

    ch, _site = _change_for(db, user, change_id)
    try:
        res = await verify.verify(db, ch, user.id)
    except workflow.WorkflowError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    return {"verification": res, "change": get_change(change_id, user, db)}


@router.post("/sites/{site_id}/changes/verify-published")
async def verify_published(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Verify every published change of the site that has not been verified yet (live fetch, at most 25 per call)."""
    from ..optimization import verify

    site = get_site_for(db, user, site_id)
    rows = db.scalars(select(OptChange).where(OptChange.site_id == site.id, OptChange.status.in_(verify.PUBLISHED)).order_by(OptChange.id)).all()
    todo = [c for c in rows if ((c.details or {}).get("verification") or {}).get("status") != "verified"][:25]
    out = Counter()
    for c in todo:
        out[(await verify.verify(db, c, user.id))["status"]] += 1
    db.commit()
    return {"checked": len(todo), "by_status": dict(out)}


def _sync_recommendation(db: Session, ch: OptChange, to: str) -> None:
    """A change drafted from a recommendation moves that recommendation along: published -> applied (verified later by a crawl),
    reverted -> pending. Only these two, and only for the recommendation the change was drafted for."""
    from ..models import Recommendation
    from ..services import agent

    rid = (ch.details or {}).get("recommendation_id")
    rec = db.get(Recommendation, rid) if rid else None
    if rec is None or rec.site_id != ch.site_id:
        return
    if to == "applied" and rec.status not in ("applied", "verified"):
        agent.set_status(rec, "applied")
    elif to == "reverted" and rec.status in ("applied", "verified"):
        agent.set_status(rec, "pending")


# ----------------------------------------------------------------------------- results and analyst
@router.post("/sites/{site_id}/changes/measure")
def measure(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    out = results.measure_site(db, site.id)
    db.commit()
    return out


@router.get("/sites/{site_id}/optimization/results")
def list_results(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    changes = db.scalars(select(OptChange).where(OptChange.site_id == site.id, OptChange.applied_at.isnot(None)).order_by(OptChange.applied_at.desc())).all()
    meas = db.scalars(select(OptMeasurement).where(OptMeasurement.change_id.in_([c.id for c in changes]))).all() if changes else []
    by_change: dict[int, list] = {}
    for m in meas:
        by_change.setdefault(m.change_id, []).append(results.measurement_out(m))
    return {"items": [{**change_out(c), "measured_url": results.measured_url(c),
                       "measurements": sorted(by_change.get(c.id, []), key=lambda m: m["window_days"])} for c in changes]}


@router.post("/sites/{site_id}/optimization/analyst")
async def analyst(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    data = list_results(site_id, user, db)["items"]
    measured = [{"url": c["measured_url"], "element": c["element_label"], "status": c["status"], "applied_at": c["applied_at"],
                 "measurements": [{k: m[k] for k in ("window_days", "status", "verdict", "before", "after", "site_before", "site_after", "confounders")}
                                  for m in c["measurements"]]} for c in data]
    if not any(m["status"] in ("measured", "insufficient") for c in measured for m in c["measurements"]):
        raise HTTPException(400, "No applied change has a completed measurement window yet, so there is nothing measured to analyse.")
    opps = db.execute(select(OptOpportunity.type, func.count()).where(OptOpportunity.site_id == site.id, OptOpportunity.status == "open")
                      .group_by(OptOpportunity.type)).all()
    payload = {"applied_changes": measured, "open_opportunities_by_type": dict(opps)}
    prompt = (f"TASK: {ai.TASKS['performance_analyst']['instruction']} For each change: what moved (with the numbers), whether the site-wide trend "
              "explains it, which confounders apply, and whether the verdict is reliable. Then list patterns across changes and at most 5 next "
              "recommendations, each tied to a measured figure. Say plainly when data is insufficient. Do not predict rankings or traffic.\n\nDATA (JSON):\n"
              + json.dumps(payload, ensure_ascii=False, default=str)[:24000])
    try:
        cfg = ai_manager.resolve(db, user, "performance_analyst")
        text = await ai.complete(cfg, prompt, max_tokens=2000)
    except ai.AIError as exc:
        raise _ai_error(exc) from exc
    return {"report": text, "provider": f"{cfg.get('provider')}:{cfg.get('model')}", "changes_considered": len(measured)}


@router.get("/sites/{site_id}/optimization/log")
def audit_log(site_id: int, entity: str | None = None, page: int = 1, per_page: int = 100,
              user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    cond = [OptAuditLog.site_id == site.id]
    if entity:
        cond.append(OptAuditLog.entity == entity)
    total = db.scalar(select(func.count()).select_from(OptAuditLog).where(*cond))
    offset, limit = page_params(page, per_page)
    rows = db.scalars(select(OptAuditLog).where(*cond).order_by(OptAuditLog.id.desc()).offset(offset).limit(limit)).all()
    return {"total": total, "items": [_log_out(r) for r in rows]}
