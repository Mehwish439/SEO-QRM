"""SEO scores (six separate, evidence-based measurements with a diagnosis) and Google Trends intelligence per project.

Read endpoints never fetch external data and never write: dashboards read the cached Trends feed and the stored crawl/Search Console data.
Nothing here changes the website, its metadata or any approval status."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..ai_providers.errors import AIConfigError, AIError
from ..db import get_db
from ..models import User
from ..security.auth import admin_user, current_user, get_site_for
from ..services import seo_scores, trends_intel
from .optimization import _ai_error

router = APIRouter(tags=["seo-intelligence"])


class AiIn(BaseModel):
    provider: str | None = Field(default=None, max_length=40)
    model: str | None = Field(default=None, max_length=120)


class TrendsSettingsIn(BaseModel):
    rss_minutes: int | None = Field(default=None, ge=15, le=1440)
    ai_analysis: bool | None = None
    ai_candidates: int | None = Field(default=None, ge=1, le=30)


@router.get("/sites/{site_id}/seo-scores")
def seo_scores_view(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    r = seo_scores.build(db, site)
    diag = seo_scores.diagnosis(r)
    db.rollback()  # read only
    return {**seo_scores.public(r), "diagnosis": diag}


@router.post("/sites/{site_id}/seo-scores/ai-diagnosis")
async def seo_ai_diagnosis(site_id: int, body: AiIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    r = seo_scores.build(db, site)
    try:
        return await seo_scores.ai_diagnosis(db, user, site, r, body.provider, body.model)
    except AIConfigError as exc:
        raise HTTPException(400, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except AIError as exc:
        raise _ai_error(exc) from exc


@router.get("/sites/{site_id}/trends")
def trends_view(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    out = trends_intel.overview(db, site)
    db.rollback()
    return out


@router.post("/sites/{site_id}/trends/refresh")
async def trends_refresh(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Fetch this project's country feed now (at most every few minutes; otherwise the cache is used) and check new trends."""
    site = get_site_for(db, user, site_id)
    geo = trends_intel.geo_for(db, site)["geo"]
    db.rollback()
    feed = await trends_intel.refresh(geo, force=True)
    analysis = await trends_intel.analyse(site_id)
    return {"feed": feed, "analysis": analysis}


@router.get("/trends/settings")
def trends_settings(user: User = Depends(admin_user), db: Session = Depends(get_db)) -> dict:
    return trends_intel.settings(db)


@router.put("/trends/settings")
def trends_settings_save(body: TrendsSettingsIn, user: User = Depends(admin_user), db: Session = Depends(get_db)) -> dict:
    out = trends_intel.save_settings(db, body.model_dump(exclude_none=True))
    db.commit()
    return out
