"""Page optimisation report API: read one page (crawl, optional live fetch) with its exact Search Console queries, and draft one
element at a time as a *suggested* change. Every route checks site ownership; nothing is published."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..integrations import ai
from ..models import OptVariation, Recommendation, User
from ..optimization import optimizer
from ..security.auth import current_user, get_site_for
from ..services import agent, page_report
from .optimization import _ai_error, change_out

router = APIRouter(tags=["page-report"])


def _rec(db: Session, site_id: int, rec_id: int | None) -> Recommendation | None:
    if not rec_id:
        return None
    rec = db.get(Recommendation, rec_id)
    if rec is None or rec.site_id != site_id:
        raise HTTPException(404, "Recommendation not found")
    return rec


@router.get("/sites/{site_id}/page-report")
async def get_page_report(site_id: int, url: str = Query(..., max_length=2048), live: bool = False, rec_id: int | None = None,
                          user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    rec = _rec(db, site.id, rec_id)
    rep = await page_report.build(db, site, url, keywords=(rec.related_keywords if rec else None), live=live)
    if rec is not None:
        rep["recommendation"] = {"id": rec.id, "title": rec.title, "status": rec.status, "keywords": rec.related_keywords or [],
                                 "supporting_data": rec.supporting_data or []}
    return rep


class GenerateIn(BaseModel):
    url: str = Field(..., max_length=2048)
    element: str = Field(..., max_length=30)
    target_query: str | None = Field(None, max_length=300)
    schema_type: str | None = Field(None, max_length=40)
    rec_id: int | None = None
    note: str = Field("", max_length=500)
    provider: str | None = None
    model: str | None = None


async def generate_for(db: Session, user: User, site, body: GenerateIn) -> dict:
    rec = _rec(db, site.id, body.rec_id)
    try:
        res = await page_report.generate(db, site, user, url=body.url, element=body.element, target_query=body.target_query,
                                         schema_type=body.schema_type, recommendation_id=rec.id if rec else None, note=body.note,
                                         provider=body.provider, model=body.model)
    except (page_report.ReportError, optimizer.OptimizerError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except ai.AIError as exc:
        raise _ai_error(exc) from exc
    if rec is not None and rec.status == "pending" and res["changes"]:
        agent.set_status(rec, "in_progress")
    db.commit()
    out = []
    for ch in res["changes"]:
        out.append(change_out(ch, db.scalars(select(OptVariation).where(OptVariation.change_id == ch.id)).all()))
    return {"changes": out, **(res.get("extra") or {}),
            "note": "Saved as suggested changes for review. Nothing has been changed on your website."}


@router.post("/sites/{site_id}/page-report/generate")
async def generate_page_element(site_id: int, body: GenerateIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return await generate_for(db, user, get_site_for(db, user, site_id), body)


# ----------------------------------------------------------------------------- growth plan (structured, rule-based)
@router.get("/sites/{site_id}/growth-plan")
def get_growth_plan(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """The structured Growth Plan from measured data only. The optional AI narrative stays at POST /sites/{id}/strategy."""
    from ..services import growth_plan

    site = get_site_for(db, user, site_id)
    plan = growth_plan.build(db, site)
    db.commit()
    return plan


def _plan_and_brief(db: Session, user: User, site_id: int, brief_id: str):
    from ..services import growth_plan

    site = get_site_for(db, user, site_id)
    plan = growth_plan.build(db, site)
    b = next((c["brief"] for c in plan["sections"]["content_strategy"]["items"] if c["brief"]["id"] == brief_id), None)
    if b is None:
        raise HTTPException(404, "No such brief in the current plan (the plan changes when new data arrives).")
    return site, plan, b


@router.get("/sites/{site_id}/growth-plan/briefs/{brief_id}")
def get_brief(site_id: int, brief_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """One content brief for a human writer, also as Markdown. Read only."""
    from ..services import growth_strategy

    _site, _plan, b = _plan_and_brief(db, user, site_id, brief_id)
    db.rollback()
    return {"brief": b, "markdown": growth_strategy.brief_markdown(b)}


class BriefAiIn(BaseModel):
    provider: str | None = None
    model: str | None = None


@router.post("/sites/{site_id}/growth-plan/briefs/{brief_id}/ai")
async def brief_ai(site_id: int, brief_id: str, body: BriefAiIn | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Optional AI suggestions (extra headings and questions) for one brief. Validated; recorded as an AI run; nothing is saved to the plan."""
    from ..ai_providers.errors import AIConfigError
    from ..services import growth_strategy

    body = body or BriefAiIn()
    site, _plan, b = _plan_and_brief(db, user, site_id, brief_id)
    db.rollback()
    try:
        return await growth_strategy.ai_brief(db, user, site, b, body.provider, body.model)
    except AIConfigError as exc:
        raise HTTPException(400, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ai.AIError as exc:
        raise _ai_error(exc) from exc


@router.post("/sites/{site_id}/growth-plan/baseline")
def record_growth_baseline(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Store today's Search Console (and GA4, when connected) figures for every roadmap task, to measure the work later.
    Writes only this project's baseline row; nothing on the website or in the plan changes."""
    from ..services import growth_plan, growth_strategy

    site = get_site_for(db, user, site_id)
    plan = growth_plan.build(db, site)
    db.rollback()  # building the plan must leave nothing behind; only the baseline row below is written
    lo, hi, rows = growth_plan.gsc_rows(db, site.id)
    ga = plan["sections"].get("analytics") or {}
    snap = growth_strategy.record_baseline(db, site, plan["sections"]["roadmap"]["tasks"], rows,
                                           (lo.isoformat(), hi.isoformat()) if hi else ("", ""), growth_strategy.ga_paths_for(db, site, ga))
    db.commit()
    return {"recorded_at": snap["recorded_at"], "tasks": len(snap["tasks"]), "period": snap["period"],
            "note": "Baseline recorded. Performance tracking compares later figures with it."}


class NewPageDraftIn(BaseModel):
    topic: str = Field(..., min_length=2, max_length=200)
    keywords: list[str] = Field(default_factory=list, max_length=20)
    url: str | None = Field(None, max_length=2048)
    intent: str | None = Field(None, max_length=20)
    provider: str | None = None
    model: str | None = None


@router.post("/sites/{site_id}/growth-plan/new-page-draft")
async def draft_new_page(site_id: int, body: NewPageDraftIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Full draft (title, meta, H1, outline with content under each heading, FAQ, CTA, internal links) for a new page idea, written
    from this website's own facts with [PLACEHOLDER: ...] for anything it has not published. Saved as a suggested change."""
    from ..services.competitors import latest_crawl
    from .sites import draft_and_save

    site = get_site_for(db, user, site_id)
    crawl = latest_crawl(db, site.id)
    if crawl is None:
        raise HTTPException(422, "Run a crawl first: the draft is written from your website's own pages and facts.")
    kws = [k.strip() for k in body.keywords if k and k.strip()][:15]
    item = {"id": f"newpage:{body.topic.lower()[:60]}", "kind": "missing_page", "label": body.topic.strip(), "missing_headings": kws,
            "suggested_url": body.url, "source_kind": "growth_plan",
            "evidence": f"Growth Plan new-page idea for “{body.topic.strip()}”" + (f" ({body.intent} intent)" if body.intent else "")}
    return await draft_and_save(db, user, site, item, crawl.id, item["id"], body.provider, body.model)
