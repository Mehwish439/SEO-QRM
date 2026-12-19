"""AI run records and the optional per-task fallback.

Every call to an AI provider (``integrations.ai.complete``) is recorded as one ``AiRun``: task, provider, model, prompt version,
a short hash of the system prompt and of the full prompt, duration, success or the error, and a validation result. The prompt
itself and API keys are never stored; the answer is stored (truncated) so it can be reviewed and benchmarked later.

Recording never breaks an AI call: it uses its own short database transaction, and if the database is busy (another session of
the same request holds a write lock) the record is written shortly afterwards instead.

Fallback: a user may enable one fallback provider per task (``AiTaskFallback``, off by default). ``manager.resolve`` attaches it to
the configuration after the same privacy check as any provider; ``complete`` uses it only when the routed provider fails at call
time with an availability, rate-limit, authentication or quota error, and both runs are recorded (the second names the first in
``fallback_of``). After a fallback the caller's configuration describes the provider that actually answered, so labels such as
"provider:model" stay true.
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import re
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import text, update
from sqlalchemy.exc import OperationalError

from .errors import AIAuthError, AIError, AIRateLimitError, AITokenLimitError, AIUnavailableError, redact

log = logging.getLogger(__name__)

# Version of each task's prompt. Increase a task's number whenever its prompt text or expected output changes, so stored
# results can be compared by prompt version. Tasks not listed are version 1.
PROMPT_VERSIONS: dict[str, int] = {"site_profile": 1, "keyword_seeds": 1, "keyword_intent": 1, "keyword_wording": 1, "keyword_summary": 1, "content_brief": 1, "trend_relevance": 1, "seo_diagnosis": 1, "ai_recommendations": 1}
OUTPUT_LIMIT = 20_000
FALLBACK_ERRORS = (AIUnavailableError, AIRateLimitError, AIAuthError, AITokenLimitError)
META_KEYS = ("_task", "_owner_id", "_fallback", "_fallback_error", "_fell_back_from", "_prompt")

# The last run recorded in this context (an asyncio task and the coroutines it awaits): lets the caller link what it stores
# (a suggested change, a profile) to the run that produced it.
last_run: contextvars.ContextVar[dict | None] = contextvars.ContextVar("ai_last_run", default=None)
_pending: list[dict] = []


def labelled(cfg: dict, prompt_id: str) -> dict:
    """Mark the next calls made with ``cfg`` as using prompt ``prompt_id`` (one task can send several prompts, each versioned on its own).
    Changes ``cfg`` in place so a fallback switch stays visible to the caller."""
    if cfg is not None:
        cfg["_prompt"] = prompt_id
    return cfg


def prompt_version(task: str) -> str:
    return f"{task}/v{PROMPT_VERSIONS.get(task, 1)}"


def _sha(s: str) -> str:
    return hashlib.sha256((s or "").encode("utf-8", "replace")).hexdigest()[:16]


def wants_json(prompt: str, system: str = "") -> bool:
    from .providers import wants_json as _wants  # one definition: the providers use it to request JSON output

    return _wants(prompt, system)


def json_object(text_: str) -> dict | list | None:
    """The JSON object or array in an answer (tolerates prose or code fences around it), or None."""
    t = re.sub(r"```(?:json)?", "", text_ or "")
    for a, b in (("{", "}"), ("[", "]")):
        i, j = t.find(a), t.rfind(b)
        if 0 <= i < j:
            try:
                return json.loads(t[i:j + 1])
            except ValueError:
                continue
    return None


def basic_validation(answer: str, expects_json: bool) -> dict:
    """Checks every answer gets. Callers that parse the answer may add their own with ``annotate``."""
    checks = {"non_empty": bool((answer or "").strip()), "complete": "cut off by the output token limit" not in (answer or "")}
    if expects_json:
        checks["json_parses"] = json_object(answer) is not None
    return {"checks": checks, "passed": all(checks.values())}


def _context() -> tuple[int | None, int | None, int | None]:
    from ..jobs import current_job

    job = current_job.get()
    return (job[0], job[1], job[2]) if job else (None, None, None)


def _write(row: dict) -> bool:
    """Insert one run in its own transaction. False when the database is busy."""
    from ..db import SessionLocal, engine
    from ..models import AiRun

    db = SessionLocal()
    try:
        if engine.dialect.name == "sqlite":
            db.execute(text("PRAGMA busy_timeout=1500"))
        db.add(AiRun(**row))
        db.commit()
        return True
    except OperationalError as exc:
        db.rollback()
        if "locked" in str(exc).lower() or "busy" in str(exc).lower():
            return False
        log.warning("AI run %s not recorded: %s", row.get("run_uid"), type(exc).__name__)
        return True
    except Exception as exc:  # noqa: BLE001 - recording must never break the AI call
        db.rollback()
        log.warning("AI run %s not recorded: %s", row.get("run_uid"), type(exc).__name__)
        return True
    finally:
        db.close()


async def _retry_pending() -> None:
    for _ in range(60):
        await asyncio.sleep(2)
        while _pending and _write(_pending[0]):
            _pending.pop(0)
        if not _pending:
            return
    log.warning("%d AI run record(s) could not be written: the database stayed busy", len(_pending))


def _store(row: dict) -> None:
    if _pending or not _write(row):  # keep order: a run never overtakes an earlier one that is still waiting
        _pending.append(row)
        if len(_pending) == 1:
            try:
                asyncio.get_running_loop().create_task(_retry_pending())
            except RuntimeError:
                pass


def record(cfg: dict, *, system: str, prompt: str, answer: str | None, error: Exception | None, started: datetime,
           fallback_of: str | None = None) -> dict:
    job_id, job_owner, site_id = _context()
    task = str(cfg.get("_task") or "unrouted")
    ended = datetime.utcnow()
    secret = cfg.get("api_key")
    row = {
        "run_uid": str(uuid.uuid4()), "owner_id": cfg.get("_owner_id") or job_owner, "site_id": site_id, "job_id": job_id,
        "task": task[:60], "provider": str(cfg.get("provider") or "none")[:40], "model": (str(cfg.get("model")) if cfg.get("model") else None),
        "prompt_version": prompt_version(str(cfg.get("_prompt") or task)), "system_sha": _sha(system), "prompt_sha": _sha(prompt), "prompt_chars": len(prompt or ""),
        "output_chars": len(answer or ""), "output": (answer or "")[:OUTPUT_LIMIT] if answer is not None else None,
        "status": "ok" if error is None else "error", "error_kind": type(error).__name__[:40] if error else None,
        "error": redact(str(error), secret)[:500] if error else None,
        "duration_ms": int((ended - started).total_seconds() * 1000), "fallback_of": fallback_of,
        "validation": basic_validation(answer or "", wants_json(prompt, system)) if error is None else {"checks": {}, "passed": False},
        "created_at": ended,
    }
    _store(row)
    info = {k: row[k] for k in ("run_uid", "task", "provider", "model", "prompt_version", "status", "fallback_of")}
    if error is None:
        last_run.set(info)
    return info


def annotate(run_uid: str | None, checks: dict[str, Any]) -> None:
    """Add caller-side validation results (for example "schema_valid") to a recorded run."""
    if not run_uid:
        return
    for row in _pending:  # not written yet: change it in place
        if row["run_uid"] == run_uid:
            _merge(row["validation"], checks)
            return
    from ..db import session_scope
    from ..models import AiRun

    try:
        with session_scope() as db:
            run = db.query(AiRun).filter(AiRun.run_uid == run_uid).one_or_none()
            if run is not None:
                v = dict(run.validation or {})
                _merge(v, checks)
                db.execute(update(AiRun).where(AiRun.id == run.id).values(validation=v))
    except Exception as exc:  # noqa: BLE001
        log.warning("AI run %s not annotated: %s", run_uid, type(exc).__name__)


def _merge(v: dict, checks: dict) -> None:
    v.setdefault("checks", {}).update(checks)
    v["passed"] = all(bool(x) for x in v["checks"].values())


def change_fields() -> dict:
    """Provenance columns for an OptChange written from the last AI answer in this context."""
    r = last_run.get()
    return {"ai_model": r["model"], "prompt_version": r["prompt_version"], "ai_run_uid": r["run_uid"]} if r else {}


def public(cfg: dict) -> dict:
    """``cfg`` without the private routing keys (for passing to a provider)."""
    return {k: v for k, v in cfg.items() if k not in META_KEYS}


async def complete_recorded(chat, cfg: dict, system: str, prompt: str, max_tokens: int) -> str:
    """Call the provider through ``chat(cfg, system, prompt, max_tokens=...)``, record the run, and use the fallback if one is
    attached and the error allows it."""
    started = datetime.utcnow()
    try:
        answer = await chat(public(cfg), system, prompt, max_tokens=max_tokens)
    except AIError as exc:
        first = record(cfg, system=system, prompt=prompt, answer=None, error=exc, started=started)
        fb = cfg.get("_fallback")
        if not fb or not isinstance(exc, FALLBACK_ERRORS):
            raise
        log.info("AI task %s: %s failed (%s); using the configured fallback %s", cfg.get("_task"), cfg.get("provider"), type(exc).__name__, fb.get("provider"))
        primary = f"{cfg.get('provider')}:{cfg.get('model')}"
        # From now on this configuration is the fallback's, so the caller's labels and later calls name the provider that answered.
        task, owner, prompt_id = cfg.get("_task"), cfg.get("_owner_id"), cfg.get("_prompt")
        cfg.clear()
        cfg.update({**fb, "_task": task, "_owner_id": owner, "_fell_back_from": primary, **({"_prompt": prompt_id} if prompt_id else {})})
        started = datetime.utcnow()
        try:
            answer = await chat(public(cfg), system, prompt, max_tokens=max_tokens)
        except AIError as exc2:
            record(cfg, system=system, prompt=prompt, answer=None, error=exc2, started=started, fallback_of=first["run_uid"])
            raise AIError(f"{exc} The fallback provider also failed: {exc2}") from exc2
        record(cfg, system=system, prompt=prompt, answer=answer, error=None, started=started, fallback_of=first["run_uid"])
        return answer
    record(cfg, system=system, prompt=prompt, answer=answer, error=None, started=started)
    return answer
