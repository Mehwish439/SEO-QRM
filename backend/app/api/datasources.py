"""Search & trends data sources (Settings > Integrations). Administrators manage them; everyone can see their status."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..datasources import registry, service
from ..datasources.base import SourceError
from ..db import get_db
from ..models import User
from ..security.auth import admin_user, current_user

router = APIRouter(tags=["data-sources"])


class SourceIn(BaseModel):
    enabled: bool | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, str] = Field(default_factory=dict)  # write-only; "********" means unchanged
    remove_secrets: list[str] = Field(default_factory=list)


def _source(db: Session, key: str):
    ds = service.get_source(db, key)
    if ds is None:
        raise HTTPException(404, "Data source not found")
    return ds


def _invalid(exc: SourceError) -> HTTPException:
    return HTTPException(422, {"message": str(exc), "field_errors": exc.field_errors})


@router.get("/datasources")
def list_sources(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    sources = service.list_sources(db, user)
    db.commit()
    return {"sources": sources, "can_manage": bool(user.is_admin),
            "provider_types": [p.describe() for p in registry.PROVIDERS.values()] if user.is_admin else []}


@router.put("/datasources/{key:path}/config")
async def save_source(key: str, body: SourceIn, user: User = Depends(admin_user), db: Session = Depends(get_db)) -> dict:
    data = body.model_dump(exclude_none=True)
    try:
        ds = service.update(db, key, data, user)
    except LookupError:
        raise HTTPException(404, "Data source not found") from None
    except SourceError as exc:
        db.rollback()
        raise _invalid(exc) from exc
    db.commit()
    test = await service.test(db, ds, user) if ds.enabled else None
    db.commit()
    return {"source": service.view(db, ds, user), "test": test}


@router.post("/datasources/custom")
async def create_custom(body: SourceIn, user: User = Depends(admin_user), db: Session = Depends(get_db)) -> dict:
    try:
        ds = service.create_custom(db, body.model_dump(exclude_none=True), user)
    except SourceError as exc:
        db.rollback()
        raise _invalid(exc) from exc
    db.commit()
    test = await service.test(db, ds, user) if ds.enabled else None
    db.commit()
    return {"source": service.view(db, ds, user), "test": test}


@router.post("/datasources/{key:path}/test")
async def test_source(key: str, user: User = Depends(admin_user), db: Session = Depends(get_db)) -> dict:
    ds = _source(db, key)
    result = await service.test(db, ds, user)
    db.commit()
    return {"source": service.view(db, ds, user), "test": result}


@router.post("/datasources/{key:path}/sync")
async def sync_source(key: str, user: User = Depends(admin_user), db: Session = Depends(get_db)) -> dict:
    ds = _source(db, key)
    try:
        result = await service.sync(db, ds)
    except SourceError as exc:
        raise HTTPException(409, str(exc)) from exc
    db.commit()
    return {"source": service.view(db, ds, user), "sync": result}


@router.get("/datasources/{key:path}/items")
def source_items(key: str, limit: int = Query(100, ge=1, le=500), user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    ds = _source(db, key)
    return {"key": ds.key, "name": ds.name, "items": service.items(db, ds.key, limit)}


@router.delete("/datasources/{key:path}")
def delete_source(key: str, user: User = Depends(admin_user), db: Session = Depends(get_db)) -> dict:
    try:
        result = service.remove(db, key)
    except LookupError:
        raise HTTPException(404, "Data source not found") from None
    except SourceError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.commit()
    return {"result": result}
