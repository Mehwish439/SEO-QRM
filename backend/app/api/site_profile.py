"""Website business knowledge profile API: build (background job), read the current or an older version, and owner edits.
Reads crawl, Search Console and settings data; writes only new ``site_profiles`` rows. Never touches the website."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..jobs import JobLimitError, jobs
from ..models import SiteProfile, User
from ..security.auth import current_user, get_site_for
from ..services import market as market_service
from ..services import service_detect, site_profile

router = APIRouter(tags=["site-profile"])


@router.get("/sites/{site_id}/profile")
def read_profile(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    row = site_profile.current(db, site.id)
    versions = db.execute(select(SiteProfile.version, SiteProfile.origin, SiteProfile.created_at, SiteProfile.stats)
                          .where(SiteProfile.site_id == site.id).order_by(SiteProfile.version.desc()).limit(50)).all()
    return {"profile": site_profile.out(row) if row else None, "section_labels": site_profile.SECTIONS,
            "versions": [{"version": v, "origin": o, "created_at": c.isoformat(), "stats": s} for v, o, c, s in versions],
            "key_details": site_profile.key_details(row.profile if row else None, site, market_service.saved(db, site)),
            "recheck": site_profile.recheck(db, site, row)}


@router.get("/sites/{site_id}/profile/detect")
def detect_preview(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Services and locations the latest crawl suggests, without saving anything (rule-based, no AI, no external calls)."""
    site = get_site_for(db, user, site_id)
    res = service_detect.from_crawl(db, site)
    if res["crawl_id"] is None:
        raise HTTPException(409, "No completed crawl of this website yet. Run a crawl first: services are detected from the crawled pages.")
    return {**res, "status": "detected", "note": "Detected from the website; nothing here is verified until you confirm it in the Business Profile."}


@router.get("/sites/{site_id}/profile/versions/{version}")
def read_version(site_id: int, version: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    row = db.scalar(select(SiteProfile).where(SiteProfile.site_id == site.id, SiteProfile.version == version))
    if row is None:
        raise HTTPException(404, "Profile version not found")
    return site_profile.out(row)


class BuildIn(BaseModel):
    use_ai: bool = True


@router.post("/sites/{site_id}/profile/build", status_code=202)
async def build_profile(site_id: int, body: BuildIn | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    use_ai = (body or BuildIn()).use_ai
    sid, uid = site.id, user.id

    async def _job(ctx):
        ctx.update(0.1, "Reading the crawled pages", force=True)
        try:
            res = await site_profile.build(sid, uid, use_ai=use_ai, progress=lambda p, m: ctx.update(p, m, force=True))
        except site_profile.ProfileError as exc:
            return {"error": str(exc)}
        return {"version": res["version"], "stats": res["stats"], "ai": res["profile"]["ai"]}

    try:
        job_id = jobs.start("site_profile", _job, owner_id=user.id, site_id=site.id)
    except JobLimitError as exc:
        raise HTTPException(429, str(exc)) from exc
    return {"job_id": job_id}


class EditOp(BaseModel):
    op: Literal["confirm", "verify", "edit", "remove", "add", "reject", "set_role"]
    section: str = Field(max_length=40)
    id: str | None = Field(None, max_length=40)
    value: str | None = Field(None, max_length=500)
    label: str | None = Field(None, max_length=80)
    role: Literal["primary", "secondary"] | None = None


class EditIn(BaseModel):
    ops: list[EditOp] = Field(min_length=1, max_length=100)
    note: str = Field("", max_length=500)


@router.put("/sites/{site_id}/profile")
def edit_profile(site_id: int, body: EditIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    try:
        row = site_profile.edit(db, site.id, user.id, [o.model_dump() for o in body.ops], body.note)
    except site_profile.ProfileError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    return site_profile.out(row)
