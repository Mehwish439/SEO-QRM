"""Sites, dashboard, competitors and jobs."""
from __future__ import annotations

import json
import logging
import re
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..ai_providers import runs as ai_runs
from ..audit import scope_info, site_health
from ..crawler.engine import CrawlConfig, run_crawl
from ..crawler.urls import normalize_url, registrable_domain
from ..db import get_db, session_scope
from ..jobs import jobs
from ..models import Alert, Backlink, Competitor, Crawl, GscRow, Job, Keyword, Monitor, Site, User
from ..reports.exports import competitor_pdf
from ..security.auth import current_user, get_site_for
from ..services import competitors as comp_service
from .deps import checked_url, download, latest_crawl

router = APIRouter(tags=["sites"])


class SiteIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    url: str = Field(min_length=3, max_length=2048)
    crawl_config: CrawlConfig | None = None


class SitePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=255)
    crawl_config: CrawlConfig | None = None
    gsc_property: str | None = Field(None, max_length=512)


class CompetitorIn(BaseModel):
    name: str | None = Field(None, max_length=255)
    url: str = Field(min_length=3, max_length=2048)


def scope_correction(db: Session, c: Crawl) -> dict:
    """Is ``c`` the first crawl after a scope correction? Compared with the previous completed own crawl of the same site."""
    if c.competitor_id is not None or c.status != "completed":
        return {"scope_corrected": False, "scope_correction_reasons": [], "compared_with": None}
    prev = db.scalar(select(Crawl).where(Crawl.site_id == c.site_id, Crawl.competitor_id.is_(None), Crawl.status == "completed",
                                         Crawl.id < c.id).order_by(Crawl.id.desc()))
    d = scope_info.difference(prev, c) if prev else {"changed": False, "reasons": []}
    return {"scope_corrected": d["changed"], "scope_correction_reasons": d["reasons"], "compared_with": prev.id if prev else None}


def crawl_out(c: Crawl, with_stats: bool = False, correction: dict | None = None) -> dict:
    out = {"id": c.id, "site_id": c.site_id, "competitor_id": c.competitor_id, "status": c.status, "start_url": c.start_url,
           "score": c.score, "pages_crawled": c.pages_crawled, "error": c.error, "job_id": c.job_id, "config": c.config,
           "created_at": c.created_at.isoformat() if c.created_at else None,
           "started_at": c.started_at.isoformat() if c.started_at else None,
           "finished_at": c.finished_at.isoformat() if c.finished_at else None,
           "issues_by_severity": (c.stats or {}).get("issues_by_severity")}
    if c.competitor_id is None:  # own crawls: Site Health v2 (or the labelled legacy v1 snapshot); competitor output unchanged
        out["health"] = site_health.summary(c)
        out["scope"] = scope_info.scope_of(c)
        if correction is not None:
            out.update(correction)
    if with_stats:
        out["stats"] = c.stats or {}
    return out


def site_out(db: Session, s: Site) -> dict:
    last = latest_crawl(db, s.id)
    active = db.scalar(select(Crawl).where(Crawl.site_id == s.id, Crawl.competitor_id.is_(None), Crawl.status.in_(("queued", "running"))).order_by(Crawl.id.desc()))
    return {"id": s.id, "name": s.name, "url": s.url, "domain": s.domain, "gsc_property": s.gsc_property,
            "crawl_config": CrawlConfig(**(s.crawl_config or {})).model_dump(), "created_at": s.created_at.isoformat(),
            "last_crawl": crawl_out(last, correction=scope_correction(db, last)) if last else None, "active_crawl": crawl_out(active) if active else None}


def _sync_recommendations(site_id: int, crawl_id: int) -> None:
    """Keep the Action Center current: every finished crawl refreshes recommendations and verifies applied ones."""
    from ..services.agent import sync_recommendations

    try:
        with session_scope() as db:
            crawl = db.get(Crawl, crawl_id)
            if crawl is not None and crawl.status == "completed":
                sync_recommendations(db, site_id, crawl)
    except Exception:  # noqa: BLE001 - a recommendation problem must never fail the crawl itself
        logging.getLogger("seo.agent").exception("recommendation sync failed for crawl %s", crawl_id)


def start_crawl(db: Session, site: Site, user: User, config: CrawlConfig, competitor: Competitor | None = None) -> Crawl:
    """Create a crawl row and schedule it as a background job."""
    target = Crawl.competitor_id == competitor.id if competitor else Crawl.competitor_id.is_(None)
    busy = db.scalar(select(func.count()).select_from(Crawl).where(
        Crawl.site_id == site.id, Crawl.status.in_(("queued", "running")), target))
    if busy:
        raise HTTPException(409, "A crawl is already running for this target")
    crawl = Crawl(site_id=site.id, competitor_id=competitor.id if competitor else None,
                  start_url=competitor.url if competitor else site.url, config=config.model_dump())
    db.add(crawl)
    db.commit()
    crawl_id = crawl.id

    async def _job(ctx):
        result = await run_crawl(crawl_id, ctx)
        if competitor is None:
            _sync_recommendations(site.id, crawl_id)
        return result

    crawl.job_id = jobs.start("competitor_crawl" if competitor else "crawl", _job, owner_id=user.id, site_id=site.id)
    db.commit()
    return crawl


# ----------------------------------------------------------------------------- sites
@router.get("/sites")
def list_sites(user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    return [site_out(db, s) for s in db.scalars(select(Site).where(Site.owner_id == user.id).order_by(Site.name))]


@router.post("/sites", status_code=201)
def create_site(body: SiteIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    url = normalize_url(checked_url(body.url))
    if not url:
        raise HTTPException(422, "Invalid URL")
    site = Site(owner_id=user.id, name=body.name.strip(), url=url, domain=registrable_domain(urlsplit(url).hostname or ""),
                crawl_config=(body.crawl_config or CrawlConfig()).model_dump())
    db.add(site)
    db.commit()
    return site_out(db, site)


@router.get("/sites/{site_id}")
def get_site(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return site_out(db, get_site_for(db, user, site_id))


@router.patch("/sites/{site_id}")
def update_site(site_id: int, body: SitePatch, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    if body.name is not None:
        site.name = body.name.strip()
    if body.crawl_config is not None:
        site.crawl_config = body.crawl_config.model_dump()
    if body.gsc_property is not None:
        site.gsc_property = body.gsc_property or None
    db.commit()
    return site_out(db, site)


@router.delete("/sites/{site_id}", status_code=204)
def delete_site(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> None:
    site = get_site_for(db, user, site_id)
    if db.scalar(select(func.count()).select_from(Crawl).where(Crawl.site_id == site.id, Crawl.status.in_(("queued", "running")))):
        raise HTTPException(409, "A crawl is still running for this site. Cancel it and try again.")
    db.delete(site)
    db.commit()


def _history_score(c: Crawl) -> dict:
    """Headline score of an own crawl with its formula version: Site Health v2, or the labelled legacy v1 snapshot."""
    h = site_health.summary(c) or {}
    return {"score": h.get("score"), "version": h.get("version"), "legacy": h.get("legacy"), "status": h.get("status"), "label": h.get("label")}


@router.get("/sites/{site_id}/overview")
def site_overview(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    history = db.scalars(select(Crawl).where(Crawl.site_id == site.id, Crawl.competitor_id.is_(None), Crawl.status == "completed")
                         .order_by(Crawl.id.desc()).limit(30)).all()
    last = history[0] if history else None
    ann = scope_info.annotate(list(history))
    if history:
        ann[history[-1].id] = scope_correction(db, history[-1])  # the oldest listed audit: compare with the audit before it
    return {
        "site": site_out(db, site),
        "latest": crawl_out(last, with_stats=True, correction=scope_correction(db, last)) if last else None,
        "history": [{"id": c.id, "date": c.finished_at.isoformat() if c.finished_at else None, **_history_score(c), "pages": c.pages_crawled,
                     "scope_corrected": ann.get(c.id, {}).get("scope_corrected", False),
                     **{k: (c.stats or {}).get("issues_by_severity", {}).get(k, 0) for k in ("critical", "high", "medium", "low")}}
                    for c in reversed(history)],
        "counts": {
            "keywords": db.scalar(select(func.count()).select_from(Keyword).where(Keyword.site_id == site.id)),
            "backlinks": db.scalar(select(func.count()).select_from(Backlink).where(Backlink.site_id == site.id)),
            "competitors": len(comp_service.active_competitors(db, site.id)),
            "monitors": db.scalar(select(func.count()).select_from(Monitor).where(Monitor.site_id == site.id, Monitor.enabled.is_(True))),
            "unread_alerts": db.scalar(select(func.count()).select_from(Alert).where(Alert.site_id == site.id, Alert.read.is_(False))),
            "gsc_rows": db.scalar(select(func.count()).select_from(GscRow).where(GscRow.site_id == site.id)),
        },
    }


@router.get("/dashboard")
def dashboard(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    sites = db.scalars(select(Site).where(Site.owner_id == user.id).order_by(Site.name)).all()
    site_ids = [s.id for s in sites]
    alerts = db.scalars(select(Alert).where(Alert.site_id.in_(site_ids)).order_by(Alert.created_at.desc()).limit(10)).all() if site_ids else []
    recent_jobs = db.scalars(select(Job).where(Job.owner_id == user.id).order_by(Job.id.desc()).limit(8)).all()
    names = {s.id: s.name for s in sites}
    return {
        "sites": [site_out(db, s) for s in sites],
        "alerts": [{"id": a.id, "site": names.get(a.site_id), "site_id": a.site_id, "severity": a.severity, "title": a.title,
                    "created_at": a.created_at.isoformat(), "read": a.read} for a in alerts],
        "jobs": [job_out(j) for j in recent_jobs],
    }


# ----------------------------------------------------------------------------- competitors
@router.get("/sites/{site_id}/competitors")
def competitor_comparison(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return comp_service.compare(db, get_site_for(db, user, site_id))


@router.get("/sites/{site_id}/competitors/gaps")
def competitor_gaps(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """What crawled competitors have that this website does not: pages, sections, page types, structured data and questions."""
    from ..services import gap_report

    return gap_report.report(db, get_site_for(db, user, site_id))


class GapDraftIn(BaseModel):
    provider: str | None = None
    model: str | None = None


@router.post("/sites/{site_id}/competitors/gaps/{gap_id}/draft")
async def draft_gap_content(site_id: int, gap_id: str, body: GapDraftIn | None = None, user: User = Depends(current_user),
                            db: Session = Depends(get_db)) -> dict:
    """Write the content that closes one gap, from this website's own facts, and save it as a *suggested* change for review.
    Nothing is published; facts the website has not published are left as [PLACEHOLDER: ...]."""
    from ..services import gap_report

    body = body or GapDraftIn()
    site = get_site_for(db, user, site_id)
    rep = gap_report.report(db, site)
    item = gap_report.find_item(rep, gap_id) if rep.get("available") else None
    if item is None:
        raise HTTPException(404, "This gap is no longer in the report (a newer crawl may have changed it). Reload the report.")
    return await draft_and_save(db, user, site, item, rep["site"]["crawl_id"], gap_id, body.provider, body.model)


async def draft_and_save(db: Session, user: User, site, item: dict, crawl_id: int, gap_id: str, provider: str | None, model: str | None) -> dict:
    """Draft the content for one gap or new-page idea from the website's own facts and save it as a *suggested* change."""
    from ..ai_providers import manager as ai_manager
    from ..integrations import ai
    from ..models import OptChange
    from ..optimization import optimizer, workflow
    from ..services import gap_report
    from .optimization import _ai_error, change_out

    focus = (item.get("your_page") or {}).get("url") if item["kind"] == "missing_section" else None
    facts = gap_report.site_facts(db, site, crawl_id, focus)
    try:
        cfg = ai_manager.resolve(db, user, "competitor_gap_content", provider, model)
        prompt = gap_report.draft_prompt(item, facts)
        raw = await ai.complete(cfg, prompt, max_tokens=6000)
        try:
            parsed = optimizer._parse_json(raw)
        except optimizer.OptimizerError:
            raw = await ai.complete(cfg, prompt + "\n\nYour previous answer was not valid JSON. Reply with the JSON object only.", max_tokens=6000)
            parsed = optimizer._parse_json(raw)
    except optimizer.OptimizerError as exc:
        raise HTTPException(502, str(exc)) from exc
    except ai.AIError as exc:
        raise _ai_error(exc) from exc
    draft = gap_report.clean_draft(parsed, facts)
    content = gap_report.to_markdown(draft)
    if not content:
        raise HTTPException(502, "The AI provider returned no usable content; nothing was saved. Try again or use another model.")
    # numbers in the draft that neither the website nor the gap's topic contains (list numbering is not a claim)
    grounding = json.dumps(facts, ensure_ascii=False) + " " + json.dumps(item, ensure_ascii=False, default=str)
    to_verify = optimizer.unsupported_numbers(re.sub(r"(?m)^\s*\d+[.)]\s", "", content), grounding)
    placeholders = sorted(set(re.findall(r"\[PLACEHOLDER:[^\]]+\]", content)))
    names = optimizer.unsupported_names(content, grounding)
    element = {"missing_section": "section", "missing_questions": "faq", "missing_schema": "schema"}.get(item["kind"], "new_page")
    yours = item.get("your_page")
    url = yours["url"] if element == "section" and yours else item.get("suggested_url") or site.url
    original = ("Current headings on your page:\n" + "\n".join(f"- {h}" for h in yours.get("headings") or [])) if element == "section" and yours \
        else "Not on your website"
    provider_label = f"{cfg.get('provider')}:{cfg.get('model')}"
    ch = OptChange(site_id=site.id, url=url[:2048], element=element, original_value=original, proposed_value=content,
                   rationale=(item.get("evidence") or item.get("action") or "")[:1000], high_impact=False, status="suggested", source="ai",
                   ai_provider=provider_label, created_by=user.id, **ai_runs.change_fields(),
                   details={"gap_id": gap_id, "gap_kind": item["kind"], "source_kind": item.get("source_kind", "competitor_gap"), "draft": draft, "numbers_to_verify": to_verify,
                            "names_to_verify": names, "placeholders": placeholders, "competitor_pages": [x["url"] for x in [item.get("their_page") or {}] if x.get("url")]})
    db.add(ch)
    db.flush()
    workflow.record_version(db, ch, "original", original, None, "From the latest crawl of your website")
    workflow.record_version(db, ch, "proposed", content, user.id, f"Drafted by AI ({provider_label}) from a competitor gap")
    workflow.log(db, site.id, "change", ch.id, "created", user.id, None, "suggested", f"Competitor gap {gap_id}")
    db.commit()
    return {"gap": item, "draft": draft, "content": content, "numbers_to_verify": to_verify, "names_to_verify": names, "placeholders": placeholders,
            "change": change_out(ch, [])}


@router.post("/sites/{site_id}/competitors", status_code=201)
def add_competitor(site_id: int, body: CompetitorIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    url = normalize_url(checked_url(body.url))
    if not url:
        raise HTTPException(422, "Invalid URL")
    if len(comp_service.active_competitors(db, site.id)) >= comp_service.competitor_limit():
        raise HTTPException(400, f"A site can have at most {comp_service.competitor_limit()} active competitors")
    domain = registrable_domain(urlsplit(url).hostname or "")
    if db.scalar(select(func.count()).select_from(Competitor).where(Competitor.site_id == site.id, Competitor.domain == domain)):
        # one business is one competitor (its other pages belong to the same record); other projects are not affected
        raise HTTPException(409, f"{domain} is already one of this project's competitors.")
    comp = Competitor(site_id=site.id, name=(body.name or domain).strip(), url=url, domain=domain)
    db.add(comp)
    db.commit()
    return {"id": comp.id, "name": comp.name, "url": comp.url, "domain": comp.domain}


@router.delete("/sites/{site_id}/competitors/{competitor_id}", status_code=204)
def delete_competitor(site_id: int, competitor_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> None:
    site = get_site_for(db, user, site_id)
    comp = db.get(Competitor, competitor_id)
    if comp is None or comp.site_id != site.id:
        raise HTTPException(404, "Competitor not found")
    db.delete(comp)
    db.commit()


class CompetitorDecisionIn(BaseModel):
    decision: str | None = Field(None, pattern="^(kept|rejected)$")


@router.put("/sites/{site_id}/competitors/{competitor_id}/decision")
def decide_competitor(site_id: int, competitor_id: int, body: CompetitorDecisionIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Keep or reject a competitor candidate yourself (null clears the decision). Nothing is deleted; a rejected domain is left out
    of future discovery for this project only."""
    site = get_site_for(db, user, site_id)
    comp = db.get(Competitor, competitor_id)
    if comp is None or comp.site_id != site.id:
        raise HTTPException(404, "Competitor not found")
    if body.decision == "kept" and not comp_service.is_active(comp) and len(comp_service.active_competitors(db, site.id)) >= comp_service.competitor_limit():
        raise HTTPException(400, f"A site can have at most {comp_service.competitor_limit()} active competitors. Reject one first.")
    comp_service.decide(db, comp, body.decision, user.id)
    db.commit()
    return {"id": comp.id, **comp_service.review_fields(comp)}


class CompetitorClassIn(BaseModel):
    classification: str | None = Field(None, pattern="^(direct|indirect|related|directory|none)$")
    service: str | None = Field(None, max_length=120)


@router.put("/sites/{site_id}/competitors/{competitor_id}/classification")
def classify_competitor(site_id: int, competitor_id: int, body: CompetitorClassIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Reclassify a competitor (direct, indirect, related or directory; null clears your choice), as a whole or for one service.
    A directory is never ranked as a competitor. Later discovery runs keep your choice."""
    site = get_site_for(db, user, site_id)
    comp = db.get(Competitor, competitor_id)
    if comp is None or comp.site_id != site.id:
        raise HTTPException(404, "Competitor not found")
    try:
        comp_service.classify(db, comp, body.classification, user.id, body.service)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    db.commit()
    return {"id": comp.id, **comp_service.review_fields(comp)}


@router.post("/sites/{site_id}/competitors/{competitor_id}/validate-ai")
async def validate_competitor_ai(site_id: int, competitor_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Ask the configured AI provider for a second opinion on one competitor, from the evidence already stored for it. The answer is
    labelled as AI and saved next to the rule-based validation; it never changes the verdict, the classification, the status or your
    decision. Needs a discovery run that validated this competitor."""
    from ..services import competitor_validation, service_review

    site = get_site_for(db, user, site_id)
    comp = db.get(Competitor, competitor_id)
    if comp is None or comp.site_id != site.id:
        raise HTTPException(404, "Competitor not found")
    det = dict(comp.details or {})
    if not isinstance(det.get("validation"), dict):
        raise HTTPException(409, "This competitor has not been validated yet. Run competitor discovery again first.")
    eff = service_review.effective(db, site)
    block = await competitor_validation.ai_review(db, site, comp, list(eff.get("usable") or []))
    det["validation"] = dict(det["validation"], ai=block)
    comp.details = det
    db.commit()
    return {"id": comp.id, "ai": block, **comp_service.review_fields(comp)}


class CompetitorCrawlIn(BaseModel):
    max_urls: int = Field(150, ge=1, le=5000)


@router.post("/sites/{site_id}/competitors/{competitor_id}/crawl", status_code=202)
async def crawl_competitor(site_id: int, competitor_id: int, body: CompetitorCrawlIn | None = None,
                           user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    comp = db.get(Competitor, competitor_id)
    if comp is None or comp.site_id != site.id:
        raise HTTPException(404, "Competitor not found")
    cfg = CrawlConfig(max_urls=(body or CompetitorCrawlIn()).max_urls, check_external_links=False, check_images=False, delay_ms=500, concurrency=3)
    return crawl_out(start_crawl(db, site, user, cfg, comp))


@router.get("/sites/{site_id}/competitors/report.pdf")
def competitor_report(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    site = get_site_for(db, user, site_id)
    return download(competitor_pdf(comp_service.compare(db, site)), f"competitors-{site.domain}.pdf", "application/pdf")


# ----------------------------------------------------------------------------- jobs
def job_out(j: Job) -> dict:
    return {"id": j.id, "kind": j.kind, "status": j.status, "progress": j.progress, "message": j.message, "site_id": j.site_id,
            "error": j.error, "result": j.result, "created_at": j.created_at.isoformat(),
            "finished_at": j.finished_at.isoformat() if j.finished_at else None}


@router.get("/jobs")
def list_jobs(limit: int = 30, user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    return [job_out(j) for j in db.scalars(select(Job).where(Job.owner_id == user.id).order_by(Job.id.desc()).limit(min(limit, 200)))]


@router.get("/jobs/{job_id}")
def get_job(job_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    job = db.get(Job, job_id)
    if job is None or job.owner_id != user.id:
        raise HTTPException(404, "Job not found")
    out = job_out(job)
    if job.kind == "keyword_research" and isinstance(job.result, dict):
        from ..keywords import evidence  # metric states and recommendations, derived on read: the stored result is not changed

        out["result"] = evidence.enrich(job.result)
    return out


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    job = db.get(Job, job_id)
    if job is None or job.owner_id != user.id:
        raise HTTPException(404, "Job not found")
    return {"cancelled": jobs.cancel(job_id)}
