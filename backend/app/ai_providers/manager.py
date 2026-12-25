"""Per-user provider credentials, per-task routing and provider resolution.

Resolution order for a task: explicit override in the request -> the user's route for that task -> the user's default route ->
the instance-wide ``ai`` setting that existed before multi-provider support (Ollama / OpenAI-compatible). Hosted providers
(OpenAI, Groq, Gemini) use fixed endpoints, so a regular user cannot make the server call an arbitrary URL.
"""
from __future__ import annotations

import re

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..models import AiCredential, AiTaskFallback, AiTaskRoute, User, utcnow
from ..services.settings_store import get_setting
from . import crypto
from .errors import AIConfigError
from .providers import CATALOG, valid_model

DEFAULT_TASK = "*"
KEY_RE = re.compile(r"^[\x21-\x7e]{8,512}$")  # printable ASCII, no whitespace


def user_provider_ids() -> list[str]:
    return [p for p, s in CATALOG.items() if s.user_configurable]


def check_key_format(key: str) -> str:
    key = key.strip()
    if not KEY_RE.match(key):
        raise AIConfigError("The API key must be 8-512 printable characters without spaces.")
    return key


def get_credential(db: Session, user_id: int, provider: str) -> AiCredential | None:
    return db.scalar(select(AiCredential).where(AiCredential.owner_id == user_id, AiCredential.provider == provider))


def save_credential(db: Session, user: User, provider: str, api_key: str | None, model: str | None) -> AiCredential:
    spec = CATALOG.get(provider)
    if spec is None or not spec.user_configurable:
        raise AIConfigError(f"'{provider}' cannot be configured per user.")
    row = get_credential(db, user.id, provider)
    if api_key:
        enc = crypto.encrypt(check_key_format(api_key))
        if row is None:
            row = AiCredential(owner_id=user.id, provider=provider, encrypted_key=enc)
            db.add(row)
        else:
            row.encrypted_key = enc
    elif row is None:
        raise AIConfigError("An API key is required the first time a provider is configured.")
    if model is not None:
        row.default_model = valid_model(model) if model.strip() else None
    row.updated_at = utcnow()
    db.flush()
    return row


def delete_credential(db: Session, user: User, provider: str) -> bool:
    row = get_credential(db, user.id, provider)
    if row is None:
        return False
    db.delete(row)
    db.execute(delete(AiTaskRoute).where(AiTaskRoute.owner_id == user.id, AiTaskRoute.provider == provider))
    db.flush()
    return True


def instance_provider(db: Session) -> str:
    return get_setting(db, "ai").get("provider", "none")


def is_configured(db: Session, user_id: int, provider: str) -> bool:
    spec = CATALOG.get(provider)
    if spec is None:
        return False
    if spec.user_configurable:
        row = get_credential(db, user_id, provider)
        return row is not None and crypto.decrypt(row.encrypted_key) is not None
    return instance_provider(db) == provider


def get_routes(db: Session, user: User) -> dict:
    rows = db.scalars(select(AiTaskRoute).where(AiTaskRoute.owner_id == user.id)).all()
    out: dict = {"default": None, "tasks": {}}
    for r in rows:
        entry = {"provider": r.provider, "model": r.model}
        if r.task == DEFAULT_TASK:
            out["default"] = entry
        else:
            out["tasks"][r.task] = entry
    return out


def set_routes(db: Session, user: User, default: dict | None, tasks: dict[str, dict | None], known_tasks: set[str]) -> dict:
    """Replace the user's routing table. Every route must point at a provider the user can actually use."""
    wanted: dict[str, dict] = {}
    if default:
        wanted[DEFAULT_TASK] = default
    for task, route in tasks.items():
        if task not in known_tasks:
            raise AIConfigError(f"Unknown AI task '{task}'.")
        if route:
            wanted[task] = route
    for route in wanted.values():
        provider = route["provider"]
        if provider not in CATALOG:
            raise AIConfigError(f"Unknown AI provider '{provider}'.")
        if not is_configured(db, user.id, provider):
            raise AIConfigError(f"{CATALOG[provider].label} is not configured yet. Add its API key first.")
        if route.get("model"):
            route["model"] = valid_model(route["model"])
    db.execute(delete(AiTaskRoute).where(AiTaskRoute.owner_id == user.id))
    for task, route in wanted.items():
        db.add(AiTaskRoute(owner_id=user.id, task=task, provider=route["provider"], model=route.get("model") or None))
    db.flush()
    return get_routes(db, user)


def _config_for(db: Session, user: User, provider: str, model: str | None) -> dict:
    spec = CATALOG[provider]
    if spec.user_configurable:
        row = get_credential(db, user.id, provider)
        key = crypto.decrypt(row.encrypted_key) if row else None
        if not key:
            raise AIConfigError(f"{spec.label} has no usable API key" + (" (it can no longer be decrypted: enter it again)." if row else ". Add one under AI Providers."))
        return {"provider": provider, "api_key": key, "model": model or (row.default_model if row else None) or spec.default_model}
    inst = get_setting(db, "ai")
    if inst.get("provider") != provider:
        raise AIConfigError(f"{spec.label} is not configured by the administrator (Settings -> AI).")
    return {**inst, "model": model or inst.get("model")}


def hosted_allowed(db: Session) -> bool:
    """Privacy setting (Settings -> AI): may website data be sent to hosted third-party AI APIs (OpenAI, Claude, Gemini, Groq)?"""
    return bool(get_setting(db, "ai").get("allow_hosted_providers", True))


def _privacy_check(db: Session, cfg: dict) -> dict:
    spec = CATALOG.get(cfg.get("provider", ""))
    if spec is not None and spec.user_configurable and not hosted_allowed(db):
        raise AIConfigError(f"Privacy settings do not allow sending website data to hosted AI providers such as {spec.label}. "
                            "An administrator can change this under Settings -> AI provider, or use a local Ollama model.")
    return cfg


def resolve(db: Session, user: User, task: str, provider: str | None = None, model: str | None = None) -> dict:
    """The provider configuration (including the decrypted key) to use for ``task``. Server-side only: never return it to a client.

    The provider named by the request, the task route or the default route is used as is: if it fails, the error is reported and no
    other provider is tried. Only when the user has chosen nothing at all is their single configured provider used (and the answer
    names the provider that wrote it).
    """
    cfg = _privacy_check(db, _resolve(db, user, task, provider, model))
    cfg = {**cfg, "_task": task, "_owner_id": user.id}
    if not provider:  # a provider chosen explicitly for this request is used as is, never replaced
        _attach_fallback(db, user, task, cfg)
    return cfg


def get_fallbacks(db: Session, user: User) -> dict[str, dict]:
    rows = db.scalars(select(AiTaskFallback).where(AiTaskFallback.owner_id == user.id)).all()
    return {r.task: {"provider": r.provider, "model": r.model, "enabled": r.enabled} for r in rows}


def set_fallback(db: Session, user: User, task: str, provider: str | None, model: str | None, enabled: bool, known_tasks: set[str]) -> dict | None:
    """Create, change or remove (``provider`` None) the fallback of one task. Checked like a route: the provider must be usable."""
    if task not in known_tasks:
        raise AIConfigError(f"Unknown AI task '{task}'.")
    row = db.scalar(select(AiTaskFallback).where(AiTaskFallback.owner_id == user.id, AiTaskFallback.task == task))
    if not provider:
        if row is not None:
            db.delete(row)
        db.commit()
        return None
    if provider not in CATALOG:
        raise AIConfigError(f"Unknown AI provider '{provider}'.")
    model = valid_model(model) if model else None
    _config_for(db, user, provider, model)  # raises when the provider has no key or is not set up
    if row is None:
        row = AiTaskFallback(owner_id=user.id, task=task, provider=provider)
        db.add(row)
    row.provider, row.model, row.enabled = provider, model, bool(enabled)
    db.commit()
    return {"provider": row.provider, "model": row.model, "enabled": row.enabled}


def _attach_fallback(db: Session, user: User, task: str, cfg: dict) -> None:
    """Attach the fallback chain: the task's own fallback, then the fallback for all tasks (``*``). A fallback on the same provider as
    the route is skipped (same account: it is rate limited or rejected together with the route), and so is one that is not usable."""
    rows = {r.task: r for r in db.scalars(select(AiTaskFallback).where(AiTaskFallback.owner_id == user.id, AiTaskFallback.enabled.is_(True),
                                                                          AiTaskFallback.task.in_((task, DEFAULT_TASK))))}
    chain: list[dict] = []
    skipped: list[str] = []
    for t in (task, DEFAULT_TASK):
        fb = rows.get(t)
        if fb is None:
            continue
        scope = "this task" if t == task else "all tasks"
        label = CATALOG[fb.provider].label if fb.provider in CATALOG else fb.provider
        if fb.provider == cfg.get("provider"):
            skipped.append(f"The fallback for {scope} ({label}) is the same provider and account as the task's route, so it cannot help when "
                           "that provider is rate limited or rejects the key; it is skipped.")
            continue
        if any(c.get("provider") == fb.provider for c in chain):
            continue
        try:
            chain.append(_privacy_check(db, _config_for(db, user, fb.provider, fb.model)))
        except AIConfigError as exc:
            skipped.append(f"The fallback for {scope} ({label}) cannot be used: {exc}")
    if chain:
        cfg["_fallback"], cfg["_fallbacks"] = chain[0], chain
    if skipped:
        cfg["_fallback_error"] = " ".join(skipped)


def fallback_review(db: Session, user: User, tasks: dict[str, str]) -> list[dict]:
    """For every AI task: the provider that answers it and the fallbacks that would really be used (no keys)."""
    out = []
    for task, spec in tasks.items():
        label = spec.get("label", task) if isinstance(spec, dict) else str(spec)  # ai.TASKS values are {label, needs, instruction}
        try:
            cfg = resolve(db, user, task)
        except AIConfigError as exc:
            out.append({"task": task, "label": label, "primary": None, "fallbacks": [], "state": "error", "note": str(exc)})
            continue
        chain = [{"provider": c.get("provider"), "model": c.get("model")} for c in cfg.get("_fallbacks") or []]
        state = "ok" if chain else ("misconfigured" if cfg.get("_fallback_error") else "no_fallback")
        out.append({"task": task, "label": label, "primary": {"provider": cfg.get("provider"), "model": cfg.get("model")}, "fallbacks": chain,
                    "state": state, "note": cfg.get("_fallback_error")})
    return out


def _resolve(db: Session, user: User, task: str, provider: str | None, model: str | None) -> dict:
    if model:
        model = valid_model(model)
    if provider:
        if provider not in CATALOG:
            raise AIConfigError(f"Unknown AI provider '{provider}'.")
        return _config_for(db, user, provider, model)
    routes = get_routes(db, user)
    route = routes["tasks"].get(task) or routes["default"]
    if route:
        return _config_for(db, user, route["provider"], model or route.get("model"))
    cfg = get_setting(db, "ai")  # legacy instance-wide provider, unchanged behaviour
    if cfg.get("provider", "none") == "none":
        mine = [p for p in user_provider_ids() if is_configured(db, user.id, p)]
        if mine:  # no routing chosen yet: use the user's first configured provider instead of failing
            return _config_for(db, user, mine[0], model)
    return {**cfg, "model": model or cfg.get("model")} if model else cfg