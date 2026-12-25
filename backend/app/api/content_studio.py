"""Content Studio API (Stage 4): evidence, content generation, briefs, whole-page optimisation, quality checks, internal links and
unpublished WordPress drafts. Every route checks that the project belongs to the user. Editing, approving and rejecting a draft use
the existing change routes (``/changes/...``); nothing here publishes or changes a live page."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..ai_providers.errors import AIConfigError
from ..content import generate as gen
from ..content import sources
from ..db import get_db
from ..integrations import ai
from ..models import User
from ..security.auth import current_user, get_site_for
from .optimization import _ai_error

router = APIRouter(tags=["content-studio"])


def _run_errors(exc: Exception) -> HTTPException:
    """Provider and evidence errors as HTTP answers. Nothing is saved when any of them happens; no fallback text is produced."""
    if isinstance(exc, gen.ContentError):
        return HTTPException(exc.status, {"message": str(exc), "blockers": exc.blockers} if exc.blockers else str(exc))
    if isinstance(exc, AIConfigError):
        return HTTPException(400, str(exc))
    if isinstance(exc, ai.AIError):
        return _ai_error(exc)
    raise exc


@router.get("/sites/{site_id}/content/sources")
def content_sources(site_id: int, keyword: str | None = None, url: str | None = None, user: User = Depends(current_user),
                    db: Session = Depends(get_db)) -> dict:
    """What this project's content can be written from, and what is missing. Read only."""
    site = get_site_for(db, user, site_id)
    ev = sources.gather(db, site, keyword=(keyword or "").strip()[:200] or None, url=url, with_growth=False)
    db.rollback()
    return sources.summary(ev)


class GenerateIn(BaseModel):
    content_type: str = Field(..., max_length=30)
    keyword: str = Field(..., min_length=2, max_length=200)
    location: str | None = Field(None, max_length=200)
    notes: str = Field("", max_length=1000)
    provider: str | None = None
    model: str | None = None


@router.post("/sites/{site_id}/content/generate", status_code=201)
async def generate_content(site_id: int, body: GenerateIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Write one piece of new content from project evidence and save it as a suggested change (never published)."""
    site = get_site_for(db, user, site_id)
    try:
        return await gen.generate(db, site, user, ctype=body.content_type, keyword=body.keyword.strip(), location=body.location, notes=body.notes,
                                  provider=body.provider, model=body.model)
    except (gen.ContentError, AIConfigError, ai.AIError) as exc:
        db.rollback()
        raise _run_errors(exc) from exc


class BriefIn(BaseModel):
    keyword: str = Field(..., min_length=2, max_length=200)
    use_ai: bool = False
    provider: str | None = None
    model: str | None = None


@router.post("/sites/{site_id}/content/briefs")
async def content_brief(site_id: int, body: BriefIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """A content brief for any keyword: project data first, optional validated AI suggestions. Nothing is saved or published."""
    from ..content import briefs

    site = get_site_for(db, user, site_id)
    try:
        return await briefs.build(db, site, user, keyword=body.keyword.strip(), use_ai=body.use_ai, provider=body.provider, model=body.model)
    except gen.ContentError as exc:
        db.rollback()
        raise _run_errors(exc) from exc


class OptimizePageIn(BaseModel):
    url: str = Field(..., min_length=8, max_length=2048)
    keyword: str | None = Field(None, max_length=200)
    notes: str = Field("", max_length=1000)
    provider: str | None = None
    model: str | None = None


@router.post("/sites/{site_id}/content/optimize-page", status_code=201)
async def optimize_page(site_id: int, body: OptimizePageIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Whole-page optimisation of one crawled page of this project: each proposal saved as a suggested change (the live page is untouched)."""
    from ..content import page_optimize

    site = get_site_for(db, user, site_id)
    try:
        return await page_optimize.optimize(db, site, user, url=body.url.strip(), keyword=body.keyword, notes=body.notes, provider=body.provider,
                                            model=body.model)
    except (gen.ContentError, AIConfigError, ai.AIError) as exc:
        db.rollback()
        raise _run_errors(exc) from exc


@router.post("/changes/{change_id}/quality")
def recheck_quality(change_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Run the quality checks again on a Content Studio draft (for example after editing it). Stores the new report on the draft only;
    the text, version and approval are unchanged."""
    from ..content import quality
    from .optimization import _change_for

    ch, site = _change_for(db, user, change_id)
    d = ch.details or {}
    if not d.get("studio") or d.get("content_type") not in gen.SHAPES:
        raise HTTPException(409, "Quality checks re-run on new Content Studio content (articles, service, landing, product and location pages).")
    kw = (d.get("keyword") or {}).get("keyword")
    ev = sources.gather(db, site, keyword=kw, with_growth=False)
    draft = quality.draft_from_markdown(ch.proposed_value or "")
    found = gen.checks(ch.proposed_value or "", ev, {"location": d.get("location")})
    report = quality.check(db, site, ctype=d["content_type"], draft=draft, content=ch.proposed_value or "", ev=ev, found=found, change_id=ch.id)
    ch.details = {**d, "quality": report, **found}
    db.commit()
    return {"change_id": ch.id, "quality": report, **found}


class LinksIn(BaseModel):
    url: str | None = Field(None, max_length=2048)
    change_id: int | None = None
    keyword: str | None = Field(None, max_length=200)


@router.post("/sites/{site_id}/content/internal-links")
def internal_links(site_id: int, body: LinksIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Internal link suggestions (source, destination, anchor, reason) for an existing page or a Content Studio draft of this project.
    Read only: nothing is inserted. Exact in-paragraph placements for WordPress come from the existing optimiser route."""
    from ..content import links
    from .optimization import _change_for

    site = get_site_for(db, user, site_id)
    if body.change_id:
        ch, owner_site = _change_for(db, user, body.change_id)
        d = ch.details or {}
        if owner_site.id != site.id or not d.get("studio") or d.get("content_type") not in gen.SHAPES:
            raise HTTPException(404, "No such Content Studio draft in this project.")
        kw = (d.get("keyword") or {}).get("keyword")
        ev = sources.gather(db, site, keyword=kw, with_growth=False)
        out = links.for_draft(ev, title=(d.get("draft") or {}).get("h1") or "", keyword=kw, draft_url=ch.url,
                              links_out=(d.get("draft") or {}).get("internal_links"))
    elif body.url:
        ev = sources.gather(db, site, url=body.url.strip(), keyword=(body.keyword or "").strip() or None, with_growth=False)
        if ev["focus"] is None:
            raise HTTPException(422, "The page is not in the latest crawl of this project.")
        out = links.for_page(db, site, ev, ev["focus"]["url"])
    else:
        raise HTTPException(422, "Give a page URL or a Content Studio draft.")
    db.rollback()
    return out


class WpDraftIn(BaseModel):
    wp_type: str = Field("page", pattern="^(page|post)$")


@router.post("/changes/{change_id}/wordpress-draft", status_code=201)
async def wordpress_draft(change_id: int, body: WpDraftIn | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Create an UNPUBLISHED WordPress draft from an approved Content Studio change. Never publishes and never changes an existing page:
    a person publishes the draft in WordPress admin."""
    from ..wordpress import drafts
    from .optimization import _change_for

    ch, site = _change_for(db, user, change_id)
    try:
        return await drafts.create_draft(db, site, user, ch, wp_type=(body or WpDraftIn()).wp_type)
    except drafts.DraftError as exc:
        db.rollback()
        raise HTTPException(exc.status, {"message": str(exc), "kind": exc.kind}) from exc


@router.get("/sites/{site_id}/content/drafts")
def content_drafts(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """This project's new Content Studio content (newest first), with quality verdict and WordPress draft status. Read only."""
    from sqlalchemy import select

    from ..models import OptChange
    from .optimization import change_out

    site = get_site_for(db, user, site_id)
    rows = db.scalars(select(OptChange).where(OptChange.site_id == site.id, OptChange.element.in_(tuple(gen.SHAPES)))
                      .order_by(OptChange.updated_at.desc(), OptChange.id.desc()).limit(200)).all()
    return {"items": [change_out(c) for c in rows if (c.details or {}).get("studio")]}
