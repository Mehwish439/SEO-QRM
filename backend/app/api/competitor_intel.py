"""Competitor Intelligence: the per-service, location-based competitor report and its recommendations (read from stored evidence)."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import User
from ..security.auth import current_user, get_site_for
from ..services import agent
from ..services import competitor_intel as intel

router = APIRouter(tags=["competitor-intelligence"])


@router.get("/sites/{site_id}/competitor-intelligence")
def get_report(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Overview, competitor profiles, keyword / SERP comparison, gaps, recommendations and expansion opportunities. Read only."""
    return intel.report(db, get_site_for(db, user, site_id))


@router.post("/sites/{site_id}/competitor-intelligence/recommendations")
def save_recommendations(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Save the evidence-based recommendations (verified services only) to the Recommendations workflow. A rerun refreshes the
    same rows (stable ids) and keeps your status, notes and edits; nothing is applied to the website."""
    site = get_site_for(db, user, site_id)
    rep = intel.report(db, site)
    counts = agent.upsert_findings(db, site.id, "competitors", intel.as_findings(rep["recommendations"], site))
    db.commit()
    return {"saved": counts, "recommendations": len(rep["recommendations"]), "expansion": len(rep["expansion"]),
            "skipped_unverified_service": rep["meta"]["skipped_unverified_service"]}
