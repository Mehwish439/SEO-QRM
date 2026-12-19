"""Plugins / Integrations API: list, connect (encrypted credentials), test, import and disconnect."""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..ai_providers import crypto
from ..ai_providers.errors import redact
from ..db import get_db
from ..integrations import gsc
from ..models import PluginConnection, User, utcnow
from ..plugins import REGISTRY, Plugin, PluginError
from ..security.auth import current_user
from ..services.settings_store import get_setting

router = APIRouter(tags=["plugins"])


def _conn(db: Session, user: User, plugin_id: str) -> PluginConnection | None:
    return db.scalar(select(PluginConnection).where(PluginConnection.owner_id == user.id, PluginConnection.plugin == plugin_id))


def _creds(conn: PluginConnection | None) -> dict[str, str]:
    if conn is None or not conn.encrypted_credentials:
        return {}
    return json.loads(crypto.decrypt(conn.encrypted_credentials) or "{}")


def _view(db: Session, user: User, p: Plugin) -> dict[str, Any]:
    conn = _conn(db, user, p.id)
    creds = _creds(conn)
    status = conn.status if conn else "not_connected"
    if p.status == "managed":
        if p.id == "google_search_console":
            ok = gsc.is_connected(db, user.id)
        elif p.id == "google_analytics_4":
            from ..integrations import ga4
            ok = ga4.connection(db, user.id)["connected"]
        else:
            ok = bool(get_setting(db, "pagespeed").get("api_key"))
        status = "connected" if ok else "not_connected"
    if p.status == "planned":
        status = "planned"
    return {"id": p.id, "name": p.name, "description": p.description, "category": p.category, "plugin_status": p.status, "status": status,
            "docs_url": p.docs_url, "limitations": p.limitations, "can_import": p.can_import, "can_notify": p.can_notify,
            "fields": [{"name": f.name, "label": f.label, "secret": f.secret, "required": f.required, "placeholder": f.placeholder,
                        "has_value": bool(creds.get(f.name)), "value": None if f.secret else creds.get(f.name, "")} for f in p.fields],
            "last_tested_at": conn.last_tested_at.isoformat() if conn and conn.last_tested_at else None,
            "last_error": conn.last_error if conn else None, "last_import": (conn.last_import if conn else None) or None}


def _plugin(plugin_id: str) -> Plugin:
    p = REGISTRY.get(plugin_id)
    if p is None:
        raise HTTPException(404, "Unknown plugin")
    return p


@router.get("/plugins")
def list_plugins(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return {"plugins": [_view(db, user, p) for p in REGISTRY.values()],
            "notice": "Credentials and Google tokens are encrypted at rest and never shown again. Integrations marked planned are not implemented yet."}


class ConnectIn(BaseModel):
    credentials: dict[str, str] = Field(default_factory=dict, max_length=20)


@router.put("/plugins/{plugin_id}")
def connect_plugin(plugin_id: str, body: ConnectIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    p = _plugin(plugin_id)
    if p.status != "available":
        raise HTTPException(409, "This integration is not configured here." if p.status == "managed" else "This integration is not implemented yet.")
    conn = _conn(db, user, plugin_id)
    creds = _creds(conn)
    for f in p.fields:
        v = (body.credentials.get(f.name) or "").strip()
        if len(v) > 2048:
            raise HTTPException(422, f"{f.label} is too long")
        if v:
            creds[f.name] = v
    missing = [f.label for f in p.fields if f.required and not creds.get(f.name)]
    if missing:
        raise HTTPException(422, "Missing: " + ", ".join(missing))
    enc = crypto.encrypt(json.dumps(creds))
    if conn is None:
        conn = PluginConnection(owner_id=user.id, plugin=plugin_id, encrypted_credentials=enc)
        db.add(conn)
    else:
        conn.encrypted_credentials, conn.status, conn.last_error = enc, "untested", None
    db.commit()
    return _view(db, user, p)


async def _run(db: Session, user: User, plugin_id: str, action: str) -> tuple[PluginConnection, Plugin, Any]:
    p = _plugin(plugin_id)
    conn = _conn(db, user, plugin_id)
    if conn is None or p.status != "available":
        raise HTTPException(404, "This plugin is not connected")
    creds = _creds(conn)
    if not creds:
        raise HTTPException(409, "Stored credentials can no longer be decrypted; enter them again.")
    try:
        result = await (p.test if action == "test" else p.import_data)(creds, dict(conn.config or {}))
        err = None
    except PluginError as exc:
        result, err = None, redact(str(exc), *creds.values())[:500]
    return conn, p, (result, err)


@router.post("/plugins/{plugin_id}/test")
async def test_plugin(plugin_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    conn, p, (result, err) = await _run(db, user, plugin_id, "test")
    conn.last_tested_at, conn.last_error = utcnow(), err
    conn.status = "error" if err else "connected"
    db.commit()
    return {"ok": err is None, "message": err or result["message"], "plugin": _view(db, user, p)}


@router.post("/plugins/{plugin_id}/import")
async def import_plugin(plugin_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    if not _plugin(plugin_id).can_import:
        raise HTTPException(409, "This plugin does not import data")
    conn, p, (result, err) = await _run(db, user, plugin_id, "import")
    if err:
        conn.last_error, conn.status = err, "error"
        db.commit()
        raise HTTPException(502, err)
    conn.last_import = {**result, "at": utcnow().isoformat()}
    conn.status, conn.last_error = "connected", None
    db.commit()
    return {"ok": True, "message": result["message"], "plugin": _view(db, user, p)}


@router.delete("/plugins/{plugin_id}", status_code=204)
def disconnect_plugin(plugin_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> None:
    _plugin(plugin_id)
    conn = _conn(db, user, plugin_id)
    if conn is None:
        raise HTTPException(404, "This plugin is not connected")
    db.delete(conn)
    db.commit()
