"""Technical SEO view (Stage 5): prioritised findings with evidence and history, and AI explanations of them.

Read-only over stored crawl data: nothing here starts a crawl, changes a finding or touches a website.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import technical_ai
from ..audit.rules import RULES
from ..db import get_db
from ..models import Crawl, User
from ..security.auth import current_user, get_site_for
from ..services import technical_issues as ti
from .content_studio import _run_errors

router = APIRouter(tags=["technical-seo"])


def _crawl(db: Session, site_id: int, crawl_id: int | None) -> Crawl:
    q = select(Crawl).where(Crawl.site_id == site_id, Crawl.competitor_id.is_(None), Crawl.status == "completed")
    crawl = db.scalar(q.where(Crawl.id == crawl_id)) if crawl_id else db.scalar(q.order_by(Crawl.id.desc()))
    if crawl is None:
        raise HTTPException(404, "No completed crawl of this project" + (" with that id" if crawl_id else " yet: run a crawl first"))
    return crawl


@router.get("/sites/{site_id}/technical-seo")
def overview(site_id: int, crawl_id: int | None = None, category: str | None = None,
             priority: str | None = Query(None, pattern="^(critical|high|medium|low)$"),
             status: str | None = Query(None, pattern="^(new|recurring|still_present|new_check)$"), q: str | None = None,
             user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    crawl = _crawl(db, site.id, crawl_id)
    view = ti.build(db, site, crawl, owner_id=user.id)
    items = view["issues"]
    if category:
        items = [i for i in items if i["category"] == category]
    if priority:
        items = [i for i in items if i["priority"] == priority]
    if status:
        items = [i for i in items if i["status"] == status]
    if q:
        needle = q.strip().lower()
        items = [i for i in items if needle in i["title"].lower() or any(needle in u.lower() for u in i["affected_urls"])]
    view["filtered"] = {"category": category, "priority": priority, "status": status, "q": q, "shown": len(items),
                        "total": len(view["issues"])}
    view["issues"] = items
    view["categories"] = sorted({r.category for r in RULES.values()})
    return view


@router.get("/sites/{site_id}/technical-seo/issues/{rule_id}")
def affected_urls(site_id: int, rule_id: str, crawl_id: int | None = None, page: int = 1, per_page: int = 50,
                  user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    if rule_id not in RULES:
        raise HTTPException(404, "Unknown rule")
    crawl = _crawl(db, site.id, crawl_id)
    return ti.affected(db, crawl, rule_id, page=page, per_page=per_page)


class ExplainIn(BaseModel):
    crawl_id: int | None = None
    rule_id: str | None = Field(None, max_length=60)
    provider: str | None = Field(None, max_length=40)
    model: str | None = Field(None, max_length=120)


@router.post("/sites/{site_id}/technical-seo/ai-explain")
async def ai_explain(site_id: int, body: ExplainIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """AI explanation of existing findings, validated against the crawl evidence. Provider errors are returned as errors."""
    site = get_site_for(db, user, site_id)
    if body.rule_id and body.rule_id not in RULES:
        raise HTTPException(404, "Unknown rule")
    crawl = _crawl(db, site.id, body.crawl_id)
    try:
        return await technical_ai.explain(db, user, site, crawl, rule_id=body.rule_id, provider=body.provider, model=body.model)
    except Exception as exc:  # noqa: BLE001 - mapped to an HTTP answer; nothing is shown in place of a failed AI answer
        raise _run_errors(exc) from exc
