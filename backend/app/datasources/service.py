"""Persistence, testing, synchronization and querying of data sources (shared by every provider)."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..ai_providers import crypto
from ..ai_providers.errors import redact
from ..db import session_scope
from ..models import DataSource, DataSourceItem, GscRow, Site, User, utcnow
from . import registry
from .base import Item, SourceError, classify

log = logging.getLogger("seo.datasources")
MASK = "********"
RETENTION_DAYS = 90
MAX_ITEMS_PER_SOURCE = 5000
_locks: dict[str, asyncio.Lock] = {}


# ------------------------------------------------------------------------------------------------------- storage helpers
def ensure_builtin(db: Session) -> None:
    existing = set(db.scalars(select(DataSource.key)))
    for t in registry.BUILTIN:
        if t not in existing:
            p = registry.get(t)
            db.add(DataSource(key=t, provider=t, name=p.name, enabled=t == "search_console", config=p.defaults(), last_sync={},
                              status="managed" if p.managed else "not_tested"))
    db.flush()


def get_source(db: Session, key: str) -> DataSource | None:
    ensure_builtin(db)
    return db.scalar(select(DataSource).where(DataSource.key == key))


def creds(ds: DataSource) -> dict[str, str]:
    if not ds.encrypted_credentials:
        return {}
    try:
        value = json.loads(crypto.decrypt(ds.encrypted_credentials) or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _set_creds(ds: DataSource, value: dict[str, str]) -> None:
    value = {k: v for k, v in value.items() if v}
    ds.encrypted_credentials = crypto.encrypt(json.dumps(value)) if value else ""


def _iso(d) -> str | None:
    return d.isoformat() if d else None


def _clean_error(exc: Exception, secrets: list[str]) -> str:
    return redact(str(exc) or type(exc).__name__, *secrets)[:500]


# ------------------------------------------------------------------------------------------------------------- views
def view(db: Session, ds: DataSource, user: User) -> dict[str, Any]:
    p = registry.get(ds.provider)
    c = creds(ds)
    out: dict[str, Any] = {
        "key": ds.key, "provider": ds.provider, "name": ds.name, "description": p.description, "category": p.category,
        "pricing": (ds.config or {}).get("pricing") or p.pricing, "icon": p.icon, "managed": p.managed, "custom": ds.key.startswith(registry.CUSTOM_PREFIX),
        "enabled": ds.enabled, "status": ds.status, "last_error": ds.last_error, "last_tested_at": _iso(ds.last_tested_at),
        "last_sync_at": _iso(ds.last_sync_at), "last_success_at": _iso(ds.last_success_at), "last_sync": ds.last_sync or {},
        "next_sync_at": _iso(ds.next_sync_at) if ds.enabled else None, "warnings": list(p.warnings), "docs_url": p.docs_url,
        "can_manage": bool(user.is_admin), "metric": (ds.config or {}).get("metric") or p.metric,
        "items": db.scalar(select(func.count()).select_from(DataSourceItem).where(DataSourceItem.source_key == ds.key)) or 0,
    }
    if user.is_admin:  # configuration is visible to administrators only; secrets never leave the server
        out["config"] = {k: v for k, v in (ds.config or {}).items() if k not in p.secret_names()}
        out["secrets"] = {n: {"set": bool(c.get(n)), "masked": MASK if c.get(n) else None} for n in p.secret_names()}
    if p.managed:
        out.update(search_console_state(db, user))
    return out


def search_console_state(db: Session, user: User) -> dict[str, Any]:
    from ..integrations import gsc

    sites = []
    for s in db.scalars(select(Site).where(Site.owner_id == user.id).order_by(Site.name)):
        lo, hi = gsc.date_range(db, s.id)
        rows = db.scalar(select(func.count()).select_from(GscRow).where(GscRow.site_id == s.id)) or 0
        sites.append({"id": s.id, "name": s.name, "property": s.gsc_property, "rows": rows, "from": _iso(lo), "to": _iso(hi)})
    connected = gsc.is_connected(db, user.id)
    return {"client_configured": gsc.client_configured(db), "connected": connected, "sites": sites,
            "status": "connected" if connected else ("not_connected" if gsc.client_configured(db) else "not_configured")}


def list_sources(db: Session, user: User) -> list[dict]:
    ensure_builtin(db)
    order = {t: i for i, t in enumerate(registry.BUILTIN)}
    rows = sorted(db.scalars(select(DataSource)), key=lambda d: (order.get(d.key, 99), d.name.lower()))
    return [view(db, d, user) for d in rows]


# ------------------------------------------------------------------------------------------------------------ changes
def _apply(ds: DataSource, body: dict[str, Any]) -> None:
    p = registry.get(ds.provider)
    current = creds(ds)
    for name in body.get("remove_secrets") or []:
        if name in p.secret_names():
            current.pop(name, None)
    for name, value in (body.get("secrets") or {}).items():
        if name in p.secret_names() and isinstance(value, str) and value and value != MASK:
            current[name] = value.strip()[:4000]
    config = {**(ds.config or {}), **(body.get("config") or {})}
    try:
        config = p.validate(config, current)
    except SourceError:
        raise
    ds.config = config
    _set_creds(ds, current)
    if "enabled" in body:
        ds.enabled = bool(body["enabled"])
    if p.multiple and config.get("display_name"):
        ds.name = str(config["display_name"])[:120]
    ds.status = "not_tested" if ds.enabled else "disabled"
    ds.last_error = None
    _schedule(ds)


def _schedule(ds: DataSource) -> None:
    minutes = int(str((ds.config or {}).get("refresh_minutes") or "0") or 0)
    ds.next_sync_at = utcnow() + timedelta(minutes=minutes) if ds.enabled and minutes > 0 else None


def update(db: Session, key: str, body: dict[str, Any], user: User) -> DataSource:
    ds = get_source(db, key)
    if ds is None:
        raise LookupError(key)
    if registry.get(ds.provider).managed:
        raise SourceError("Search Console is configured on its own page.")
    _apply(ds, body)
    ds.updated_by = user.id
    db.flush()
    return ds


def create_custom(db: Session, body: dict[str, Any], user: User) -> DataSource:
    name = str((body.get("config") or {}).get("display_name") or "").strip()
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "provider"
    key, n = registry.CUSTOM_PREFIX + slug, 2
    while db.scalar(select(DataSource.id).where(DataSource.key == key)):
        key, n = f"{registry.CUSTOM_PREFIX}{slug}-{n}", n + 1
    ds = DataSource(key=key, provider="custom_api", name=name[:120] or "Custom provider", config={}, last_sync={}, enabled=False)
    _apply(ds, {"enabled": body.get("enabled", False), **body})
    ds.updated_by = user.id
    db.add(ds)
    db.flush()
    return ds


def remove(db: Session, key: str) -> str:
    """Custom providers are deleted; built-in ones are disconnected (credentials, settings and stored data cleared)."""
    ds = get_source(db, key)
    if ds is None:
        raise LookupError(key)
    p = registry.get(ds.provider)
    if p.managed:
        raise SourceError("Disconnect Search Console on the Search Console page.")
    db.execute(delete(DataSourceItem).where(DataSourceItem.source_key == ds.key))
    if ds.key.startswith(registry.CUSTOM_PREFIX):
        db.delete(ds)
        db.flush()
        return "deleted"
    ds.config, ds.encrypted_credentials, ds.enabled, ds.status = p.defaults(), "", False, "not_tested"
    ds.last_error = ds.last_tested_at = ds.last_sync_at = ds.last_success_at = ds.next_sync_at = None
    ds.last_sync = {}
    db.flush()
    return "disconnected"


# ------------------------------------------------------------------------------------------------------- test & sync
async def test(db: Session, ds: DataSource, user: User) -> dict[str, Any]:
    p = registry.get(ds.provider)
    c = creds(ds)
    started = time.monotonic()
    try:
        if p.managed:
            from ..integrations import gsc
            props = await gsc.list_properties(db, user.id)
            result = {"message": f"Connected. {len(props)} Search Console propert{'ies' if len(props) != 1 else 'y'} available.",
                      "sample": [x.get("siteUrl") for x in props[:5]]}
        else:
            config = p.validate(dict(ds.config or {}), c)
            result = await p.test(config, c)
        ds.status, ds.last_error = "connected", None
        ok = True
    except Exception as exc:  # noqa: BLE001 - every failure becomes a status the administrator can read
        if not isinstance(exc, SourceError):
            log.warning("data source %s test failed: %s", ds.key, type(exc).__name__)
        ds.status, ds.last_error = "error", _clean_error(exc, list(c.values()))
        result, ok = {"message": ds.last_error, "field_errors": getattr(exc, "field_errors", {})}, False
    ds.last_tested_at = utcnow()
    db.flush()
    return {"ok": ok, "duration_ms": round((time.monotonic() - started) * 1000), **result}


def store(db: Session, ds: DataSource, items: list[Item]) -> int:
    now = utcnow()
    p = registry.get(ds.provider)
    for i in items:
        db.add(DataSourceItem(source_key=ds.key, provider=ds.provider, metric=i.metric, term=i.term, value=i.value, value_label=i.value_label,
                              unit=i.unit, geo=i.geo, language=i.language, observed_at=i.observed_at, fetched_at=now, url=i.url,
                              raw={**i.raw, "_source": {"provider": p.name, "source": ds.name, "key": ds.key}}))
    db.flush()
    db.execute(delete(DataSourceItem).where(DataSourceItem.source_key == ds.key, DataSourceItem.fetched_at < now - timedelta(days=RETENTION_DAYS)))
    over = db.scalar(select(DataSourceItem.id).where(DataSourceItem.source_key == ds.key).order_by(DataSourceItem.id.desc()).offset(MAX_ITEMS_PER_SOURCE))
    if over:
        db.execute(delete(DataSourceItem).where(DataSourceItem.source_key == ds.key, DataSourceItem.id <= over))
    return len(items)


async def sync(db: Session, ds: DataSource) -> dict[str, Any]:
    p = registry.get(ds.provider)
    if p.managed:
        raise SourceError("Search Console syncs per website from the Search Console page.")
    lock = _locks.setdefault(ds.key, asyncio.Lock())
    if lock.locked():
        raise SourceError("A synchronization of this source is already running.")
    c = creds(ds)
    async with lock:
        started = time.monotonic()
        ds.last_sync_at = utcnow()
        try:
            config = p.validate(dict(ds.config or {}), c)
            items = p.normalize(await p.fetch(config, c), config)
            stored = store(db, ds, items)
            ds.status, ds.last_error, ds.last_success_at = "connected", None, utcnow()
            summary = {"ok": True, "fetched": len(items), "stored": stored, "terms": len({i.term for i in items}),
                       "metric": items[0].metric if items else (config.get("metric") or p.metric)}
        except Exception as exc:  # noqa: BLE001
            if not isinstance(exc, SourceError):
                log.warning("data source %s sync failed: %s", ds.key, type(exc).__name__)
            ds.status, ds.last_error = "error", _clean_error(exc, list(c.values()))
            fails = int((ds.last_sync or {}).get("failures") or 0) + 1 if not (ds.last_sync or {}).get("ok") else 1
            kept = db.scalar(select(func.count()).select_from(DataSourceItem).where(DataSourceItem.source_key == ds.key)) or 0
            # previously stored items are never deleted by a failed sync: they stay available as stale data
            summary = {"ok": False, "error": ds.last_error, "kind": classify(exc), "failures": fails, "items_kept": kept}
        summary["duration_ms"] = round((time.monotonic() - started) * 1000)
        summary["at"] = ds.last_sync_at.isoformat()
        ds.last_sync = summary
        _schedule(ds)
        if not summary["ok"] and ds.next_sync_at is not None:
            ds.next_sync_at = min(ds.next_sync_at, utcnow() + retry_delay(summary["failures"]))
        db.flush()
        return summary


RETRY_BASE_MINUTES = 15


def retry_delay(failures: int) -> timedelta:
    """Bounded back-off after a failed sync: 15, 30, 60, 120 ... minutes, never sooner and never later than the refresh interval."""
    return timedelta(minutes=RETRY_BASE_MINUTES * 2 ** min(max(failures, 1) - 1, 6))


def items(db: Session, key: str, limit: int = 100, latest_only: bool = True) -> list[dict]:
    q = select(DataSourceItem).where(DataSourceItem.source_key == key)
    if latest_only:
        last = db.scalar(select(func.max(DataSourceItem.fetched_at)).where(DataSourceItem.source_key == key))
        if last is None:
            return []
        q = q.where(DataSourceItem.fetched_at == last)
    return [item_out(i) for i in db.scalars(q.order_by(DataSourceItem.id).limit(limit))]


def item_out(i: DataSourceItem) -> dict:
    return {"id": i.id, "metric": i.metric, "term": i.term, "value": i.value, "value_label": i.value_label, "unit": i.unit, "geo": i.geo,
            "language": i.language, "observed_at": _iso(i.observed_at), "fetched_at": _iso(i.fetched_at), "url": i.url,
            "source": (i.raw or {}).get("_source") or {"key": i.source_key, "provider": i.provider}, "raw": {k: v for k, v in (i.raw or {}).items() if k != "_source"}}


# ------------------------------------------------------------------------------------------------- consumption by the AI engine
def evidence_for_terms(db: Session, terms: list[str], limit_per_term: int = 3) -> dict[str, list[dict]]:
    """Normalized signals from every *enabled* source that mention the given terms (case-insensitive), latest fetch per source.

    Providers return different data, so each entry keeps its metric, unit and source; callers must not add them up."""
    wanted = {t.lower().strip(): t for t in terms if t and t.strip()}
    if not wanted:
        return {}
    enabled = {d.key: d for d in db.scalars(select(DataSource).where(DataSource.enabled.is_(True)))}
    out: dict[str, list[dict]] = {}
    for key in enabled:
        last = db.scalar(select(func.max(DataSourceItem.fetched_at)).where(DataSourceItem.source_key == key))
        if last is None:
            continue
        rows = db.scalars(select(DataSourceItem).where(DataSourceItem.source_key == key, DataSourceItem.fetched_at == last,
                                                       func.lower(DataSourceItem.term).in_(list(wanted)))).all()
        per: dict[str, list[DataSourceItem]] = {}
        for r in rows:
            per.setdefault(r.term.lower(), []).append(r)
        for t, rs in per.items():
            rs.sort(key=lambda r: r.observed_at or r.fetched_at, reverse=True)
            out.setdefault(wanted[t], []).extend(item_out(r) for r in rs[:limit_per_term])
    return out


def source_summary(db: Session) -> list[dict]:
    """Enabled sources with their latest successful sync, for reports that list which data they used."""
    return [{"key": d.key, "name": d.name, "provider": d.provider, "status": d.status, "last_success_at": _iso(d.last_success_at)}
            for d in db.scalars(select(DataSource).where(DataSource.enabled.is_(True)).order_by(DataSource.name))]


# ------------------------------------------------------------------------------------------------------------ scheduler
async def run_due() -> list[str]:
    """Synchronize every enabled source whose refresh interval has elapsed. Returns the keys that were synchronized."""
    with session_scope() as db:
        due = list(db.scalars(select(DataSource.key).where(DataSource.enabled.is_(True), DataSource.next_sync_at.is_not(None),
                                                           DataSource.next_sync_at <= utcnow()).limit(10)))
    done = []
    for key in due:
        with session_scope() as db:
            ds = get_source(db, key)
            if ds is not None:
                try:
                    await sync(db, ds)
                    done.append(key)
                except SourceError:  # already running
                    continue
    return done


async def schedule_loop(interval_s: float = 60.0) -> None:
    await asyncio.sleep(15)
    while True:
        try:
            await run_due()
        except Exception:  # noqa: BLE001 - the scheduler must survive transient errors
            log.exception("data source scheduler tick failed")
        await asyncio.sleep(interval_s)


METRIC_LABEL = {"trending_search": "Trending search", "suggestion": "Autocomplete suggestion", "pageviews": "Wikipedia page views",
                "interest": "Search interest", "search_volume": "Search volume", "custom": "External data"}


def attach_evidence(db: Session, findings: list[dict]) -> int:
    """Add matching data-source signals to recommendation findings (``supporting_data`` and ``evidence_source``).

    Each entry names the source, metric, unit, region and fetch date, so a recommendation always shows which data powers it.
    Values from different providers are listed side by side, never combined. Returns how many findings gained evidence."""
    terms = {t for f in findings for t in [*(f.get("related_keywords") or []), (f.get("details") or {}).get("cluster")] if isinstance(t, str) and t}
    if not terms:
        return 0
    ev = evidence_for_terms(db, sorted(terms))
    touched = 0
    for f in findings:
        names: list[str] = []
        for t in [*(f.get("related_keywords") or []), (f.get("details") or {}).get("cluster")]:
            for e in ev.get(t, []) if isinstance(t, str) else []:
                src = e["source"].get("source") or e["source"].get("provider") or e["source"].get("key")
                when = (e.get("observed_at") or e.get("fetched_at") or "")[:10]
                value = e["value"] if e["value"] is not None else (e.get("value_label") or "Listed")
                if isinstance(value, float) and value.is_integer():
                    value = int(value)
                where = ", ".join(x for x in (e.get("geo"), f"{'observed' if e.get('observed_at') else 'fetched'} {when}" if when else "") if x)
                entry = {"label": f"{METRIC_LABEL.get(e['metric'], e['metric'])}: “{e['term']}”" + (f" ({e['unit']})" if e.get("unit") else ""),
                         "value": value, "source": f"{src}{f' ({where})' if where else ''}", "kind": "measured", "data_source": e["source"].get("key")}
                if entry not in (f.get("supporting_data") or []):
                    f.setdefault("supporting_data", []).append(entry)
                if src not in names:
                    names.append(src)
        if names:
            touched += 1
            existing = [x for x in (f.get("evidence_source") or "").split("; ") if x]
            f["evidence_source"] = "; ".join(existing + [n for n in names if n not in existing])
    return touched
