"""Google Analytics 4 routes. The OAuth flow is the app's existing Google one (same client, same /api/gsc/callback redirect URI,
same signed one-time state); GA4 only adds the read-only Analytics scope and its own encrypted token record per account.

Every site route goes through ``get_site_for``: another account's site looks like it does not exist. A property can only be
chosen after a real test request with the caller's own Google access succeeds, so nobody can attach a property they cannot read.
"""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ..db import get_db, session_scope
from ..integrations import ga4, gsc
from ..jobs import jobs
from ..models import Ga4Link, Ga4Row, User, utcnow
from ..security.auth import current_user, get_site_for

router = APIRouter(tags=["google-analytics"])

HTTP_FOR = {"disabled": 409, "not_connected": 409, "scope_missing": 409, "revoked": 409, "no_property": 409, "invalid_property": 422,
            "forbidden": 403, "not_found": 404, "quota": 429, "api_disabled": 424, "unauthorized": 409}


def _fail(exc: ga4.Ga4Error) -> HTTPException:
    return HTTPException(HTTP_FOR.get(exc.code, 502), str(exc))


@router.get("/ga4/status")
def ga4_status(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    client = gsc.google_client(db)
    return {"enabled": ga4.enabled(), "client_configured": gsc.client_configured(db), "client_source": client["source"],
            "redirect_uri": gsc.redirect_uri(), "scope": ga4.SCOPE, "why": ga4.WHY, **ga4.connection(db, user.id)}


@router.get("/ga4/auth-url")
def ga4_auth_url(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    if not ga4.enabled():
        raise HTTPException(409, "Google Analytics 4 is turned off on this server (GOOGLE_ANALYTICS_ENABLED=false).")
    try:
        return {"url": gsc.auth_url(db, gsc.issue_state(user.id, "ga4"), scope=ga4.SCOPE)}
    except gsc.GscError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/ga4/disconnect")
def ga4_disconnect(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    ga4.disconnect(db, user.id)
    db.commit()
    return {"ok": True, "message": "Google Analytics was disconnected from QRM. Search Console is not affected. To remove QRM's access "
                                   "from your Google account entirely, use myaccount.google.com → Security → Third-party access."}


@router.get("/ga4/properties")
async def ga4_properties(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    try:
        return {"properties": await ga4.list_properties(db, user.id)}
    except ga4.Ga4Error as exc:
        raise _fail(exc) from exc


@router.get("/sites/{site_id}/ga4")
def ga4_site(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    return {"link": ga4.link_view(db.get(Ga4Link, site.id)), "has_data": ga4.has_data(db, site.id), "periods": list(ga4.PERIODS)}


class PropertyIn(BaseModel):
    property_id: str = Field(min_length=1, max_length=64)
    property_name: str = Field("", max_length=300)
    account_name: str = Field("", max_length=300)


@router.put("/sites/{site_id}/ga4/property")
async def ga4_select(site_id: int, body: PropertyIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    try:
        test = await ga4.test_connection(db, user.id, body.property_id)  # proves this account can read the property
    except ga4.Ga4Error as exc:
        raise _fail(exc) from exc
    pid = test["property_id"]
    link = db.get(Ga4Link, site.id)
    name = ((test.get("property") or {}).get("display_name") or body.property_name or "")[:300]
    if link is not None and link.property_id != pid:
        db.execute(delete(Ga4Row).where(Ga4Row.site_id == site.id))  # never mix two properties' data
        db.delete(link)
        db.flush()
        link = None
    if link is None:
        link = Ga4Link(site_id=site.id, property_id=pid, property_name=name, account_name=body.account_name[:300], selected_by=user.id,
                       meta={}, last_sync_status="never", last_error="")
        db.add(link)
    else:
        link.property_name = name or link.property_name
        link.account_name = body.account_name[:300] or link.account_name
    link.last_tested_at = utcnow()
    link.meta = {**(link.meta or {}), "property": test.get("property"), "key_events_configured": test.get("key_events_configured")}
    db.commit()
    return {"link": ga4.link_view(link), "test": test}


@router.delete("/sites/{site_id}/ga4/property", status_code=204)
def ga4_unselect(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> None:
    site = get_site_for(db, user, site_id)
    db.execute(delete(Ga4Row).where(Ga4Row.site_id == site.id))
    link = db.get(Ga4Link, site.id)
    if link is not None:
        db.delete(link)
    db.commit()


@router.post("/sites/{site_id}/ga4/test")
async def ga4_test(site_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    link = db.get(Ga4Link, site.id)
    if link is None:
        raise HTTPException(409, "Choose a GA4 property for this site first.")
    try:
        test = await ga4.test_connection(db, user.id, link.property_id)
    except ga4.Ga4Error as exc:
        link.last_error = str(exc)[:1000]
        db.commit()
        raise _fail(exc) from exc
    link.last_tested_at = utcnow()
    link.meta = {**(link.meta or {}), "property": test.get("property"), "key_events_configured": test.get("key_events_configured")}
    db.commit()
    return test


class SyncIn(BaseModel):
    days: int | None = Field(None, ge=1, le=ga4.MAX_DAYS)
    full: bool = False


@router.post("/sites/{site_id}/ga4/sync", status_code=202)
async def ga4_sync(site_id: int, body: SyncIn | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    if not ga4.enabled():
        raise HTTPException(409, "Google Analytics 4 is turned off on this server (GOOGLE_ANALYTICS_ENABLED=false).")
    if db.get(Ga4Link, site.id) is None:
        raise HTTPException(409, "Choose a GA4 property for this site first.")
    conn = ga4.connection(db, user.id)
    if not conn["connected"]:
        raise HTTPException(409, "Google Analytics is not connected for your account." if conn["state"] == "not_connected"
                            else "Google no longer accepts the Google Analytics connection. Connect again.")
    b, uid, sid = body or SyncIn(), user.id, site.id

    async def _job(ctx):
        ctx.update(0.1, "Downloading Google Analytics 4 data", force=True)
        with session_scope() as s:
            return await ga4.sync(s, uid, sid, days=b.days, full=b.full)

    return {"job_id": jobs.start("ga4_sync", _job, owner_id=user.id, site_id=site.id)}


@router.get("/sites/{site_id}/ga4/report")
def ga4_report(site_id: int, days: int | None = Query(None, ge=1, le=ga4.MAX_DAYS), start: date | None = None, end: date | None = None,
               user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    if (start is None) != (end is None):
        raise HTTPException(422, "Give both start and end for a custom range.")
    return ga4.report(db, site.id, days=days, start=start, end=end)


@router.get("/sites/{site_id}/ga4/page")
def ga4_page(site_id: int, url: str = Query(..., min_length=1, max_length=2048), days: int = Query(28, ge=7, le=90),
             user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    site = get_site_for(db, user, site_id)
    return ga4.page_metrics(db, site.id, url, days)
