"""AI SEO Strategy Engine: discovery (evidence-backed opportunities), AI strategy generation, review and approval, progress, history and
measurement. Every route is scoped to a project the user owns. Nothing here publishes or executes a change."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..jobs import jobs
from ..models import Job, SeoStrategy, User
from ..security.auth import current_user, get_site_for
from ..services import strategy_ai, strategy_engine, strategy_store

router = APIRouter(tags=["seo-strategies"])
_ready = False


def _tables(db: Session) -> None:
    """The strategy tables come with migration 0013; until the backend has applied it, say so instead of failing."""
    global _ready
    if not _ready:
        if not inspect(db.get_bind()).has_table("seo_strategies"):
            raise HTTPException(503, "The strategy tables are not created yet: migration 0013 runs when the backend restarts. Discovery works without it.")
        _ready = True


def _strategy(db: Session, user: User, strategy_id: int) -> SeoStrategy:
    _tables(db)
    s = db.get(SeoStrategy, strategy_id)
    if s is None:
        raise HTTPException(404, "Strategy not found")
    get_site_for(db, user, s.site_id)  # another user's strategy looks like it does not exist
    return s


def _running(db: Session, site_id: int) -> Job | None:
    return db.scalars(select(Job).where(Job.site_id == site_id, Job.kind == strategy_ai.KIND, Job.status.in_(("queued", "running")))
                      .order_by(Job.id.desc())).first()


# ----------------------------------------------------------------------------- discovery and generation
@router.get("/sites/{site_id}/strategy-engine/opportunities")
def opportunities(site_id: int, refresh: bool = False, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Evidence-backed opportunities with their sources and QRM priority, the data sources and recent performance (read-only)."""
    site = get_site_for(db, user, site_id)
    return strategy_engine.discover(db, site, user, refresh=refresh)


@router.get("/sites/{site_id}/strategy-engine/status")
def status(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Whether AI can write strategies (provider and model, never the key), the running job and the last finished run."""
    site = get_site_for(db, user, site_id)
    last = db.scalars(select(Job).where(Job.site_id == site.id, Job.kind == strategy_ai.KIND, Job.status.in_(("completed", "failed")))
                      .order_by(Job.id.desc())).first()
    running = _running(db, site.id)
    return {"ai": strategy_ai.ai_status(db, user), "running_job_id": running.id if running else None,
            "last_run": {"job_id": last.id, "status": last.status, "error": last.error, "result": last.result or {},
                         "finished_at": last.finished_at.isoformat(timespec="seconds") if last.finished_at else None} if last else None,
            "tables_ready": inspect(db.get_bind()).has_table("seo_strategies")}


class GenerateIn(BaseModel):
    provider: str | None = Field(None, max_length=40)  # this run only; otherwise the task route from AI Providers
    model: str | None = Field(None, max_length=120)
    categories: list[str] | None = Field(None, max_length=8)
    max_opportunities: int | None = Field(None, ge=1, le=strategy_ai.MAX_OPPORTUNITIES)


@router.post("/sites/{site_id}/strategy-engine/generate", status_code=202)
async def generate(site_id: int, body: GenerateIn | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Start one AI strategy run for the project. Refused while another run for the same project is queued or running."""
    body = body or GenerateIn()
    site = get_site_for(db, user, site_id)
    _tables(db)
    running = _running(db, site.id)
    if running:
        raise HTTPException(409, f"A strategy run for this project is already in progress (job {running.id}). Wait for it to finish.")
    st = strategy_ai.ai_status(db, user, body.provider, body.model)
    if not st["enabled"]:
        raise HTTPException(409, f"AI is disabled: {st['reason']} No strategies were generated.")
    cats = [c for c in body.categories or [] if c in strategy_engine.CATEGORIES] or None
    sid, uid = site.id, user.id
    job_id = jobs.start(strategy_ai.KIND, lambda ctx: strategy_ai.run(ctx, sid, uid, body.provider, body.model, cats, body.max_opportunities),
                        owner_id=uid, site_id=sid)
    return {"job_id": job_id, "provider": st["provider"], "model": st["model"]}


# ----------------------------------------------------------------------------- strategies
@router.get("/sites/{site_id}/strategies")
def list_strategies(site_id: int, status: str | None = Query(None, max_length=200), category: str | None = Query(None, max_length=200),
                    priority: str | None = Query(None, max_length=40), q: str | None = Query(None, max_length=200), date_from: date | None = None,
                    date_to: date | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    _tables(db)
    return strategy_store.listing(db, site.id, status=status, category=category, priority=priority, q=q, date_from=date_from, date_to=date_to)


@router.get("/sites/{site_id}/strategy-engine/dashboard")
def dashboard(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Counts, recent performance and recommended next actions for the dashboard."""
    site = get_site_for(db, user, site_id)
    found = strategy_engine.discover(db, site, user)
    ready = inspect(db.get_bind()).has_table("seo_strategies")
    counts = strategy_store.listing(db, site.id)["counts"] if ready else None
    return {"opportunities": found["summary"], "categories": found["categories"], "performance": found["performance"], "sources": found["sources"],
            "strategies": counts, "tables_ready": ready,
            "next_actions": strategy_store.next_actions(db, site.id, found["opportunities"], found["coverage"]) if ready else []}


@router.get("/strategies/{strategy_id}")
def get_strategy(strategy_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    s = _strategy(db, user, strategy_id)
    return strategy_store.out(s, strategy_store.events_of(db, s.id))


class EditIn(BaseModel):
    title: str | None = Field(None, max_length=200)
    objective: str | None = Field(None, max_length=4000)
    problem: str | None = Field(None, max_length=4000)
    impact_direction: str | None = Field(None, max_length=4000)
    difficulty: str | None = Field(None, max_length=10)
    actions: list[str] | None = Field(None, max_length=20)
    dependencies: list[str] | None = Field(None, max_length=20)
    success_criteria: list[str] | None = Field(None, max_length=20)
    urls: list[str] | None = Field(None, max_length=20)
    keywords: list[str] | None = Field(None, max_length=20)
    priority: str | None = Field(None, max_length=10)
    priority_reason: str | None = Field(None, max_length=1000)
    note: str | None = Field(None, max_length=4000)


def _apply(db: Session, s: SeoStrategy, fn) -> dict:
    try:
        fn()
    except strategy_store.StrategyError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    db.commit()
    strategy_engine.clear_cache(s.site_id)
    return strategy_store.out(s, strategy_store.events_of(db, s.id))


@router.patch("/strategies/{strategy_id}")
def edit_strategy(strategy_id: int, body: EditIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    s = _strategy(db, user, strategy_id)
    fields = body.model_dump(exclude_none=True)
    note = fields.pop("note", "")
    return _apply(db, s, lambda: strategy_store.edit(db, s, fields, user.id, note))


class StatusIn(BaseModel):
    to: str = Field(..., max_length=20)
    note: str | None = Field(None, max_length=4000)


@router.post("/strategies/{strategy_id}/status")
def set_status(strategy_id: int, body: StatusIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    s = _strategy(db, user, strategy_id)
    return _apply(db, s, lambda: strategy_store.change_status(db, s, body.to, user.id, body.note or ""))


class NoteIn(BaseModel):
    note: str = Field(..., min_length=1, max_length=4000)


@router.post("/strategies/{strategy_id}/notes")
def add_note(strategy_id: int, body: NoteIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    s = _strategy(db, user, strategy_id)
    return _apply(db, s, lambda: strategy_store.add_note(db, s, body.note, user.id))


class OutcomeIn(BaseModel):
    outcome: str = Field(..., max_length=20)
    note: str | None = Field(None, max_length=4000)


@router.post("/strategies/{strategy_id}/outcome")
def outcome(strategy_id: int, body: OutcomeIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    s = _strategy(db, user, strategy_id)
    return _apply(db, s, lambda: strategy_store.record_outcome(db, s, body.outcome, body.note or "", user.id))


@router.get("/strategies/{strategy_id}/measurement")
def measurement(strategy_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    s = _strategy(db, user, strategy_id)
    return strategy_store.measure(db, s)
