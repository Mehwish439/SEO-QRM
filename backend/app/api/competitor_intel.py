"""Competitor Intelligence: the per-service, location-based competitor report (read from stored evidence). Recommendations come from AI Recommendations."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import User
from ..security.auth import current_user, get_site_for
from ..services import competitor_intel as intel

router = APIRouter(tags=["competitor-intelligence"])


@router.get("/sites/{site_id}/competitor-intelligence")
def get_report(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Overview, competitor profiles, keyword / SERP comparison, gaps and expansion opportunities. Read only."""
    return intel.report(db, get_site_for(db, user, site_id))
