"""Backlink Intelligence & Strategy: profile and data categories, imports with preview and history, SearXNG link-opportunity
discovery, competitor gaps, link prospects with the outreach workflow, AI link-building strategies, quality signals, internal links,
data-source coverage and the backlink report. Every route is scoped to a project the user owns. Nothing here sends a message,
publishes, buys links or creates a disavow file."""
from __future__ import annotations

import json
from datetime import date

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..jobs import jobs
from ..models import Backlink, BacklinkImport, Job, LinkProspect, SeoStrategy, User
from ..reports.exports import to_csv, to_xlsx
from ..security.auth import current_user, get_site_for
from ..services import backlink_ai, backlink_import, backlink_profile, link_discovery, link_outreach, strategy_store
from .deps import download, read_upload

router = APIRouter(tags=["backlink-intelligence"])
_ready = False
UPLOAD_EXT = (".csv", ".tsv", ".txt", ".zip")


def _tables(db: Session) -> None:
    """The Backlink Intelligence tables come with migration 0014; until the backend has applied it, say so instead of failing."""
    global _ready
    if not _ready:
        if not inspect(db.get_bind()).has_table("link_prospects"):
            raise HTTPException(503, "The Backlink Intelligence tables are not created yet: migration 0014 runs when the backend restarts.")
        _ready = True


def _site(db: Session, user: User, site_id: int):
    site = get_site_for(db, user, site_id)
    _tables(db)
    return site


def _prospect(db: Session, user: User, pid: int) -> LinkProspect:
    _tables(db)
    p = db.get(LinkProspect, pid)
    if p is None:
        raise HTTPException(404, "Prospect not found")
    get_site_for(db, user, p.site_id)  # another user's prospect looks like it does not exist
    return p


def _running(db: Session, site_id: int, kind: str) -> Job | None:
    return db.scalars(select(Job).where(Job.site_id == site_id, Job.kind == kind, Job.status.in_(("queued", "running"))).order_by(Job.id.desc())).first()


def _last(db: Session, site_id: int, kind: str) -> dict | None:
    j = db.scalars(select(Job).where(Job.site_id == site_id, Job.kind == kind, Job.status.in_(("completed", "failed"))).order_by(Job.id.desc())).first()
    return {"job_id": j.id, "status": j.status, "error": j.error, "result": j.result or {},
            "finished_at": j.finished_at.isoformat(timespec="seconds") if j.finished_at else None} if j else None


# ----------------------------------------------------------------------------- overview, profile, quality, internal, sources
@router.get("/sites/{site_id}/backlink-intel/overview")
def overview(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = _site(db, user, site_id)
    cats = backlink_profile.category_counts(db, site)
    prospects = link_outreach.listing(db, site.id, per_page=1)["counts"]
    gap = link_outreach.gaps(db, site.id)
    top = [link_outreach.out(p) for p in db.scalars(select(LinkProspect).where(LinkProspect.site_id == site.id, LinkProspect.status.in_(
        ("discovered", "qualified", "approved"))).order_by(LinkProspect.priority_score.desc()).limit(5))]
    due = [link_outreach.out(p) for p in db.scalars(select(LinkProspect).where(LinkProspect.site_id == site.id, LinkProspect.status.in_(("contacted", "follow_up")),
                                                                                LinkProspect.follow_up_at.isnot(None), LinkProspect.follow_up_at <= date.today()))]
    strategies = db.scalar(select(func.count()).select_from(SeoStrategy).where(SeoStrategy.site_id == site.id, SeoStrategy.category == backlink_ai.CATEGORY)) or 0
    running = {k: getattr(_running(db, site.id, k), "id", None) for k in (link_discovery.KIND, backlink_ai.KIND, "backlink_verify")}
    return {"categories": cats, "prospects": prospects, "competitor_gaps": {"total": gap["total"], "gaps": gap["gaps"]},
            "top_prospects": top, "follow_ups_due": due, "strategies": strategies, "running_jobs": running,
            "last_discovery": _last(db, site.id, link_discovery.KIND), "last_strategy_run": _last(db, site.id, backlink_ai.KIND),
            "last_verification": _last(db, site.id, "backlink_verify"),
            "ai": backlink_ai.ai_status(db, user),
            "note": "Each category is counted on its own. Discovered opportunities and potential competitor links are never counted as backlinks."}


@router.get("/sites/{site_id}/backlink-intel/profile")
def profile(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return backlink_profile.profile(db, _site(db, user, site_id))


@router.get("/sites/{site_id}/backlink-intel/risk")
def risk(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return backlink_profile.risk(db, _site(db, user, site_id))


@router.get("/sites/{site_id}/backlink-intel/internal")
def internal(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return backlink_profile.internal(db, _site(db, user, site_id))


@router.get("/sites/{site_id}/backlink-intel/sources")
def sources(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = _site(db, user, site_id)
    return {"sources": backlink_profile.sources(db, site, user), "categories": backlink_profile.CATEGORIES, "labels": backlink_profile.SOURCE_LABELS}


# ----------------------------------------------------------------------------- imports
def _mappings(raw: str | None) -> dict[str, dict] | None:
    if not raw:
        return None
    try:
        m = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(400, "The column mapping is not valid JSON.") from exc
    if not isinstance(m, dict) or not all(isinstance(v, dict) for v in m.values()):
        raise HTTPException(400, "The column mapping must be {file name: {field: column}}.")
    return m


@router.post("/sites/{site_id}/backlink-intel/imports/preview")
async def import_preview(site_id: int, file: UploadFile = File(...), mappings: str | None = Form(None), user: User = Depends(current_user),
                         db: Session = Depends(get_db)) -> dict:
    """Read and validate a file without importing anything: detected format and source, column mapping, valid rows, duplicates, invalid rows and why."""
    site = _site(db, user, site_id)
    raw = await read_upload(file, UPLOAD_EXT, zip_ok=True)
    try:
        return backlink_import.preview(db, site, raw, file.filename or "upload.csv", _mappings(mappings))
    except backlink_import.ImportError_ as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/sites/{site_id}/backlink-intel/imports")
async def import_commit(site_id: int, file: UploadFile = File(...), mappings: str | None = Form(None), user: User = Depends(current_user),
                        db: Session = Depends(get_db)) -> dict:
    site = _site(db, user, site_id)
    raw = await read_upload(file, UPLOAD_EXT, zip_ok=True)
    try:
        return backlink_import.commit(db, site, raw, file.filename or "upload.csv", user.id, _mappings(mappings))
    except backlink_import.ImportError_ as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/sites/{site_id}/backlink-intel/imports")
def import_history(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = _site(db, user, site_id)
    rows = db.scalars(select(BacklinkImport).where(BacklinkImport.site_id == site.id).order_by(BacklinkImport.id.desc()).limit(200))
    return {"items": [backlink_import.import_out(i) for i in rows], "formats": backlink_import.FORMATS, "fields": backlink_import.FIELDS}


@router.get("/backlink-imports/{import_id}")
def import_detail(import_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    _tables(db)
    i = db.get(BacklinkImport, import_id)
    if i is None:
        raise HTTPException(404, "Import not found")
    get_site_for(db, user, i.site_id)
    remaining = db.scalar(select(func.count()).select_from(Backlink).where(Backlink.import_id == i.id)) or 0
    return {**backlink_import.import_out(i, problems=True), "rows_still_stored": remaining}


# ----------------------------------------------------------------------------- discovery and prospects
class DiscoverIn(BaseModel):
    categories: list[str] | None = Field(None, max_length=10)
    max_queries: int | None = Field(None, ge=1, le=40)


@router.post("/sites/{site_id}/backlink-intel/discover", status_code=202)
async def discover(site_id: int, body: DiscoverIn | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Start link-opportunity discovery with the configured search provider. Refused while another discovery for the project is running."""
    body = body or DiscoverIn()
    site = _site(db, user, site_id)
    running = _running(db, site.id, link_discovery.KIND)
    if running:
        raise HTTPException(409, f"Discovery for this project is already running (job {running.id}).")
    from ..services.settings_store import get_setting
    if get_setting(db, "serp").get("provider", "none") == "none":
        raise HTTPException(409, "No search provider is configured. Set up SearXNG under Search & Trends Data Sources first.")
    cats = [c for c in body.categories or [] if c in link_discovery.CATEGORIES] or None
    sid, uid, mq = site.id, user.id, body.max_queries or link_discovery.MAX_QUERIES
    return {"job_id": jobs.start(link_discovery.KIND, lambda ctx: link_discovery.run(ctx, sid, uid, cats, mq), owner_id=uid, site_id=sid)}


@router.get("/sites/{site_id}/link-prospects")
def prospects(site_id: int, category: str | None = Query(None, max_length=30), status: str | None = Query(None, max_length=20),
              priority: str | None = Query(None, max_length=10), confidence: str | None = Query(None, max_length=10),
              verification: str | None = Query(None, max_length=30), q: str | None = Query(None, max_length=200), gaps_only: bool = False,
              page: int = Query(1, ge=1), per_page: int = Query(50, ge=1, le=200), user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = _site(db, user, site_id)
    return link_outreach.listing(db, site.id, category=category, status=status, priority=priority, confidence=confidence, verification=verification,
                                 q=q, gaps_only=gaps_only, page=page, per_page=per_page)


@router.get("/sites/{site_id}/backlink-intel/gaps")
def competitor_gaps(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = _site(db, user, site_id)
    from ..services import competitors as comp_service
    comps = [{"name": c.name, "domain": c.domain} for c in comp_service.active_competitors(db, site.id)]
    return {**link_outreach.gaps(db, site.id), "verified_competitors": comps}


@router.get("/link-prospects/{pid}")
def prospect_detail(pid: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    p = _prospect(db, user, pid)
    return link_outreach.out(p, link_outreach.events_of(db, p.id))


class ProspectEdit(BaseModel):
    contact_name: str | None = Field(None, max_length=200)
    contact_email: str | None = Field(None, max_length=320)
    contact_url: str | None = Field(None, max_length=2048)
    target_url: str | None = Field(None, max_length=2048)
    approach: str | None = Field(None, max_length=4000)
    contacted_at: date | None = None
    follow_up_at: date | None = None
    response_at: date | None = None
    response_summary: str | None = Field(None, max_length=4000)
    priority: str | None = Field(None, pattern=r"^(high|medium|low)$")
    reason: str = Field("", max_length=500)


@router.patch("/link-prospects/{pid}")
def prospect_edit(pid: int, body: ProspectEdit, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    p = _prospect(db, user, pid)
    site = get_site_for(db, user, p.site_id)
    try:
        link_outreach.edit(db, site, p, user.id, body.model_dump(exclude_unset=True, exclude={"reason"}), body.reason)
    except link_outreach.OutreachError as exc:
        raise HTTPException(400, str(exc)) from exc
    return link_outreach.out(p, link_outreach.events_of(db, p.id))


class StatusIn(BaseModel):
    status: str = Field(..., max_length=20)
    note: str = Field("", max_length=4000)
    contacted_at: date | None = None
    follow_up_at: date | None = None
    response_at: date | None = None
    response_summary: str | None = Field(None, max_length=4000)


@router.post("/link-prospects/{pid}/status")
def prospect_status(pid: int, body: StatusIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    p = _prospect(db, user, pid)
    site = get_site_for(db, user, p.site_id)
    try:
        link_outreach.change_status(db, site, p, user.id, body.status, body.note, contacted_at=body.contacted_at, follow_up_at=body.follow_up_at,
                                    response_at=body.response_at, response_summary=body.response_summary)
    except link_outreach.OutreachError as exc:
        raise HTTPException(400, str(exc)) from exc
    return link_outreach.out(p, link_outreach.events_of(db, p.id))


class NoteIn(BaseModel):
    note: str = Field(..., min_length=1, max_length=4000)


@router.post("/link-prospects/{pid}/notes")
def prospect_note(pid: int, body: NoteIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    p = _prospect(db, user, pid)
    try:
        link_outreach.add_note(db, p, user.id, body.note)
    except link_outreach.OutreachError as exc:
        raise HTTPException(400, str(exc)) from exc
    return link_outreach.out(p, link_outreach.events_of(db, p.id))


class AcquiredIn(BaseModel):
    source_url: str = Field(..., min_length=4, max_length=2048)
    target_url: str | None = Field(None, max_length=2048)
    anchor: str | None = Field(None, max_length=500)
    note: str = Field("", max_length=4000)


@router.post("/link-prospects/{pid}/acquired")
def prospect_acquired(pid: int, body: AcquiredIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    p = _prospect(db, user, pid)
    site = get_site_for(db, user, p.site_id)
    try:
        return link_outreach.record_acquired(db, site, p, user.id, body.source_url, body.target_url, body.anchor, body.note)
    except link_outreach.OutreachError as exc:
        raise HTTPException(400, str(exc)) from exc


# ----------------------------------------------------------------------------- AI strategies
class GenerateIn(BaseModel):
    provider: str | None = Field(None, max_length=40)
    model: str | None = Field(None, max_length=120)
    max_prospects: int | None = Field(None, ge=1, le=backlink_ai.MAX_PROSPECTS)


@router.get("/sites/{site_id}/backlink-intel/strategies")
def strategies(site_id: int, status: str | None = Query(None, max_length=200), user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = _site(db, user, site_id)
    running = _running(db, site.id, backlink_ai.KIND)
    return {**strategy_store.listing(db, site.id, status=status, category=backlink_ai.CATEGORY), "ai": backlink_ai.ai_status(db, user),
            "running_job_id": running.id if running else None, "last_run": _last(db, site.id, backlink_ai.KIND)}


@router.post("/sites/{site_id}/backlink-intel/strategies/generate", status_code=202)
async def generate(site_id: int, body: GenerateIn | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    body = body or GenerateIn()
    site = _site(db, user, site_id)
    running = _running(db, site.id, backlink_ai.KIND)
    if running:
        raise HTTPException(409, f"A link-building strategy run for this project is already in progress (job {running.id}).")
    st = backlink_ai.ai_status(db, user, body.provider, body.model)
    if not st["enabled"]:
        raise HTTPException(409, f"AI is disabled: {st['reason']} No strategies were generated.")
    sid, uid = site.id, user.id
    job_id = jobs.start(backlink_ai.KIND, lambda ctx: backlink_ai.run(ctx, sid, uid, body.provider, body.model, body.max_prospects), owner_id=uid, site_id=sid)
    return {"job_id": job_id, "provider": st["provider"], "model": st["model"]}


# ----------------------------------------------------------------------------- report
@router.get("/sites/{site_id}/backlink-intel/report")
def report(site_id: int, format: str = Query("xlsx", pattern=r"^(xlsx|csv)$"), user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Backlink report. Every sheet says what kind of data it holds: measured (verified by QRM), imported, discovered or AI assessed."""
    site = _site(db, user, site_id)
    cats = backlink_profile.category_counts(db, site)
    kind = {"confirmed": "Measured (verified by QRM)", "previously_confirmed": "Measured earlier", "imported_unverified": "Imported (not verified)",
            "discovered_opportunity": "Discovered (search evidence)", "potential_competitor_link": "Discovered (search evidence)", "internal_link": "Crawler detected"}
    summary = [{"category": v["label"], "data_kind": kind[k], "links": v.get("links"), "referring_domains": v.get("domains"), "prospects": v.get("prospects"),
                "meaning": v["note"]} for k, v in cats.items()]
    if format == "csv":
        return download(to_csv(summary), f"backlink-report-{site.domain}.csv", "text/csv")
    links = [backlink_profile.backlink_out(b) for b in db.scalars(select(Backlink).where(Backlink.site_id == site.id).limit(100_000))]
    cols = ("category_label", "source", "source_url", "source_domain", "target_url", "anchor", "rel", "status", "confidence", "discovered_at", "verified_live_at")
    prospects = list(db.scalars(select(LinkProspect).where(LinkProspect.site_id == site.id).order_by(LinkProspect.priority_score.desc())))
    pcols = ("domain", "category", "source_url", "verification", "links_to_site", "priority", "priority_score", "confidence", "effort", "status",
             "target_url", "competitor_domains", "follow_up_at")

    def prow(p):
        d = link_outreach.out(p)
        return {k: (", ".join(d[k]) if isinstance(d[k], list) else d[k]) for k in pcols} | {"category": d["category_label"], "status": d["status_label"],
                                                                                            "verification": d["verification_label"]}
    strat = strategy_store.listing(db, site.id, category=backlink_ai.CATEGORY)["items"]
    risk = backlink_profile.risk(db, site)
    sheets = {
        "Summary": summary,
        "Confirmed backlinks": [{k: r[k] for k in cols} for r in links if r["category"] == "confirmed"],
        "Previously confirmed": [{k: r[k] for k in cols} for r in links if r["category"] == "previously_confirmed"],
        "Imported unverified": [{k: r[k] for k in cols} for r in links if r["category"] == "imported_unverified"],
        "Referring domains": backlink_profile.profile(db, site)["top_domains"],
        "Competitor gaps": [prow(p) for p in prospects if p.category == "competitor_gap" and p.links_to_site is not True],
        "Prospects": [prow(p) for p in prospects if p.category != "competitor_gap"],
        "Campaign": [{"status": link_outreach.STATUSES[s], "prospects": sum(1 for p in prospects if p.status == s)} for s in link_outreach.STATUSES],
        "Acquired links": [prow(p) for p in prospects if p.status == "acquired"],
        "Imports": [{k: v for k, v in backlink_import.import_out(i).items() if k != "mapping"}
                    for i in db.scalars(select(BacklinkImport).where(BacklinkImport.site_id == site.id).order_by(BacklinkImport.id.desc()))],
        "Quality signals": [{"signal": s["title"], "severity": s["severity"], "detail": s["detail"]} for s in risk["signals"]],
        "AI strategies (AI assessed)": [{"title": s["title"], "status": s["status_label"], "priority": s["priority"], "objective": s["objective"],
                                         "target_page": (s.get("details") or {}).get("target_page"),
                                         "source_domains": ", ".join((s.get("details") or {}).get("source_domains") or []),
                                         "provider": s["ai_provider"], "model": s["ai_model"]} for s in strat],
    }
    return download(to_xlsx(sheets), f"backlink-report-{site.domain}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
