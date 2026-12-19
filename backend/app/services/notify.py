"""Pushes alerts to the owner's notification plugins (currently the custom webhook). Failures never affect monitoring."""
from __future__ import annotations

import json
import logging

from sqlalchemy import select

from ..ai_providers import crypto
from ..db import session_scope
from ..models import PluginConnection
from ..plugins import REGISTRY

log = logging.getLogger("seo.notify")


async def dispatch_alerts(owner_id: int, site_name: str, alerts: list[dict]) -> int:
    if not alerts:
        return 0
    with session_scope() as db:
        conns = [(c.plugin, c.encrypted_credentials, dict(c.config or {})) for c in db.scalars(select(PluginConnection).where(
            PluginConnection.owner_id == owner_id, PluginConnection.status != "error"))]
    sent = 0
    for plugin_id, enc, cfg in conns:
        plugin = REGISTRY.get(plugin_id)
        if plugin is None or not plugin.can_notify:
            continue
        creds = json.loads(crypto.decrypt(enc) or "{}")
        for a in alerts:
            try:
                await plugin.notify(creds, cfg, {"event": "alert", "site": site_name, "severity": a["severity"], "title": a["title"], "message": a.get("message", "")})
                sent += 1
            except Exception as exc:  # noqa: BLE001
                log.warning("notification via %s failed: %s", plugin_id, type(exc).__name__)
                break
    return sent
