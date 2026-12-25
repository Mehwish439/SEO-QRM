"""AI Provider Manager API: per-user keys (write-only), connection tests, model lists and per-task routing."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..ai_providers import health, manager
from ..ai_providers import providers as prov
from ..ai_providers.errors import AIConfigError, AIError, AIRateLimitError, redact
from ..db import get_db
from ..integrations import ai
from ..models import User
from ..security.auth import current_user
from ..services.settings_store import get_setting

log = logging.getLogger("seo.ai")
router = APIRouter(tags=["ai"])


def _raise(exc: AIError) -> HTTPException:
    headers = {"Retry-After": str(int(getattr(exc, "retry_after", None) or 30))} if exc.status_code == 429 else None
    return HTTPException(exc.status_code, str(exc), headers=headers)


def _view(db: Session, user: User, pid: str, routes: dict) -> dict:
    spec = prov.CATALOG[pid]
    row = manager.get_credential(db, user.id, pid) if spec.user_configurable else None
    inst = get_setting(db, "ai")
    return {
        "id": pid, "label": spec.label, "kind": spec.kind, "needs_key": spec.needs_key, "user_configurable": spec.user_configurable,
        "configured": manager.is_configured(db, user.id, pid),
        "has_key": row is not None,  # the key itself (or any part of it) is never returned
        "model": (row.default_model if row else None) or (inst.get("model") if inst.get("provider") == pid else None),
        "default_model": spec.default_model, "suggested_models": list(spec.suggested_models),
        "docs_url": spec.docs_url, "note": spec.note,
        "is_default": bool(routes["default"] and routes["default"]["provider"] == pid),
        "updated_at": row.updated_at.isoformat() if row else None,
        "model_in_use": ((row.default_model if row else None) or spec.default_model) if spec.user_configurable and row else
                        ((inst.get("model") or spec.default_model) if inst.get("provider") == pid else None),
        "health": health.snapshot(user.id, pid),  # connection vs generation, rate limit and pause; never the key
    }


@router.get("/ai/providers")
def list_providers(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    routes = manager.get_routes(db, user)
    return {"providers": [_view(db, user, pid, routes) for pid in prov.CATALOG], "routes": routes,
            "tasks": {k: v["label"] for k, v in ai.TASKS.items()},
            "notice": "API keys are encrypted at rest and never shown again after saving. Usage is billed by each provider to the key's owner."}


class CredentialIn(BaseModel):
    api_key: str | None = Field(None, max_length=512)
    model: str | None = Field(None, max_length=120)


@router.put("/ai/providers/{provider}")
def save_provider(provider: str, body: CredentialIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    if provider not in prov.CATALOG:
        raise HTTPException(404, "Unknown AI provider")
    try:
        manager.save_credential(db, user, provider, body.api_key, body.model)
    except AIConfigError as exc:
        raise HTTPException(422, redact(str(exc), body.api_key)) from exc
    db.commit()
    health.clear(user.id, provider)  # a new key or model: earlier test results and pauses no longer apply
    return _view(db, user, provider, manager.get_routes(db, user))


@router.delete("/ai/providers/{provider}", status_code=204)
def delete_provider(provider: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> None:
    if provider not in prov.CATALOG:
        raise HTTPException(404, "Unknown AI provider")
    if not manager.delete_credential(db, user, provider):
        raise HTTPException(404, "No stored key for this provider")
    db.commit()
    health.clear(user.id, provider)


class TestIn(BaseModel):
    api_key: str | None = Field(None, max_length=512)  # test a key before saving it; never stored or echoed
    model: str | None = Field(None, max_length=120)
    generate: bool = False  # also send one tiny generation request (a few tokens) to check the model can answer now


@router.post("/ai/providers/{provider}/test")
async def test_provider(provider: str, body: TestIn | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Connection test: lists the provider's models (no tokens are consumed). With ``generate`` it also asks the model for a one-word
    answer (a few tokens), because listing models can succeed while generation is rate limited. Always answers 200."""
    body = body or TestIn()
    spec = prov.CATALOG.get(provider)
    if spec is None:
        raise HTTPException(404, "Unknown AI provider")
    if not spec.user_configurable and not user.is_admin:
        raise HTTPException(403, "Only an administrator can test this provider")
    try:
        if body.api_key and spec.user_configurable:
            cfg = {"provider": provider, "api_key": manager.check_key_format(body.api_key), "model": body.model}
        else:
            cfg = manager._config_for(db, user, provider, prov.valid_model(body.model) if body.model else None)
    except AIConfigError as exc:
        return {"ok": False, "provider": provider, "message": redact(str(exc), body.api_key), "error_type": "AIConfigError", "models": []}
    saved = not (body.api_key and spec.user_configurable)  # results of a pasted, unsaved key are not remembered as the provider's health
    result = await prov.check_connection(cfg)
    result["model"] = cfg.get("model") or spec.default_model
    if saved:
        if result["ok"]:
            health.record_ok(user.id, provider, result["model"], "connection")
        else:
            health.record_connection_failure(user.id, provider, result["model"], result.get("error_type") or "AIError", result["message"])
    if body.generate and result["ok"]:
        result["generation"] = await _generation_check(user.id if saved else None, provider, cfg, body.api_key)
    result["health"] = health.snapshot(user.id, provider) if saved else None
    log.info("ai connection test provider=%s ok=%s generate=%s user=%s", provider, result["ok"], body.generate, user.id)  # never logs keys
    return result


# Room for reasoning models (gpt-oss, o-series, Gemini thinking): with a few tokens they spend everything on reasoning and return no text,
# which would wrongly look like "generation failed". The answer itself is one word, so the real cost stays small.
GENERATION_CHECK_TOKENS = 512


async def _generation_check(owner: int | None, provider: str, cfg: dict, pasted: str | None) -> dict:
    """One tiny generation request (not recorded as an AI run; nothing about it is stored except provider health)."""
    model = cfg.get("model") or prov.CATALOG[provider].default_model
    prov.last_limits.set(None)
    try:
        await prov.chat({**cfg, "model": model}, "You are a connection check.", "Reply with the single word OK.", max_tokens=GENERATION_CHECK_TOKENS)
    except AIError as exc:
        health.record_error(owner, provider, model, exc, prov.CATALOG[provider].user_configurable)
        rl = None
        if isinstance(exc, AIRateLimitError):
            rl = {"category": exc.category, "retry_after_seconds": round(exc.retry_after) if exc.retry_after else None, "quota_exhausted": exc.quota}
        return {"ok": False, "model": model, "error_type": type(exc).__name__, "message": redact(str(exc), cfg.get("api_key") or pasted),
                "status_code": exc.status_code, "rate_limit": rl}
    limits = prov.last_limits.get()
    health.record_ok(owner, provider, model, "generation", limits)
    return {"ok": True, "model": model, "message": f"{model} answered a test request.", "limits": limits}


class RouteIn(BaseModel):
    provider: str = Field(max_length=30)
    model: str | None = Field(None, max_length=120)


class RoutesIn(BaseModel):
    default: RouteIn | None = None
    tasks: dict[str, RouteIn | None] = Field(default_factory=dict, max_length=40)


@router.get("/ai/routes")
def read_routes(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return manager.get_routes(db, user)


@router.put("/ai/routes")
def write_routes(body: RoutesIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    try:
        out = manager.set_routes(db, user, body.default.model_dump() if body.default else None,
                                 {t: (r.model_dump() if r else None) for t, r in body.tasks.items()}, set(ai.TASKS))
    except AIConfigError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    return out




# ----------------------------------------------------------------------------- optional per-task fallback (off by default)
class FallbackIn(BaseModel):
    provider: str | None = Field(None, max_length=30)  # None removes the fallback
    model: str | None = Field(None, max_length=120)
    enabled: bool = False


@router.get("/ai/fallbacks")
def read_fallbacks(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return {"fallbacks": manager.get_fallbacks(db, user), "default_task": manager.DEFAULT_TASK,
            "review": manager.fallback_review(db, user, ai.TASKS),
            "note": "A fallback is used only when the routed provider fails (unavailable, rate limited, rejected key or quota), "
                    "never when you choose a provider for one request, and only if privacy settings allow that provider. A fallback on the "
                    "same provider as the route is skipped: it shares the route's account, rate limits and key. The fallback for all tasks "
                    "is tried after the task's own fallback."}


@router.put("/ai/fallbacks/{task}")
def write_fallback(task: str, body: FallbackIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    try:
        out = manager.set_fallback(db, user, task, body.provider, body.model, body.enabled, set(ai.TASKS) | {manager.DEFAULT_TASK})
    except AIConfigError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"task": task, "fallback": out}


# ----------------------------------------------------------------------------- AI run records (read only)
def _run_out(r, with_output: bool = False) -> dict:
    out = {k: getattr(r, k) for k in ("run_uid", "site_id", "job_id", "task", "provider", "model", "prompt_version", "system_sha", "prompt_sha",
                                      "prompt_chars", "output_chars", "status", "error_kind", "error", "duration_ms", "fallback_of", "validation")}
    out["created_at"] = r.created_at.isoformat()
    if with_output:
        out["output"] = r.output
    return out


@router.get("/ai/runs")
def list_runs(site_id: int | None = None, task: str | None = None, status: str | None = None, page: int = 1, per_page: int = 50,
              user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    from sqlalchemy import func, select

    from ..models import AiRun
    from .deps import page_params

    cond = [AiRun.owner_id == user.id]
    if site_id is not None:
        cond.append(AiRun.site_id == site_id)
    if task:
        cond.append(AiRun.task == task)
    if status:
        cond.append(AiRun.status == status)
    offset, limit = page_params(page, per_page)
    total = db.scalar(select(func.count()).select_from(AiRun).where(*cond))
    rows = db.scalars(select(AiRun).where(*cond).order_by(AiRun.id.desc()).offset(offset).limit(limit)).all()
    return {"total": total, "items": [_run_out(r) for r in rows]}


@router.get("/ai/runs/{run_uid}")
def read_run(run_uid: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    from sqlalchemy import select

    from ..models import AiRun

    r = db.scalar(select(AiRun).where(AiRun.run_uid == run_uid, AiRun.owner_id == user.id))
    if r is None:
        raise HTTPException(404, "AI run not found")
    return _run_out(r, with_output=True)
