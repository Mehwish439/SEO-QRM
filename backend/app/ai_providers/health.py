"""Provider health per account: the last connection test, the last generation, and whether the provider is rate limited or rejects
the key. Kept in this process's memory only (nothing is written to the database; a restart starts clean).

Used by routing to avoid calling a provider that already said "wait" for longer than a request can wait (a daily token limit, an
exhausted quota): it is not asked again before its reset time. Short waits are retried inside the request instead. A rejected key
(HTTP 401/403) is recorded and sends the task to its fallback, but does not pause the provider (a 403 can be about one model only, and a
rejected request uses no quota). Keys and prompts are never stored."""
from __future__ import annotations

import threading
import time
from datetime import UTC, datetime

from .errors import AIAuthError, AIError, AIRateLimitError, AITokenLimitError, AIUnavailableError

PAUSE_AFTER = 30.0  # waits up to this long are retried inside the request (providers.MAX_RETRY_WAIT); longer ones pause the provider
QUOTA_WAIT = 15 * 60.0  # "quota or credit used up" without a reset time: re-check after this long
_lock = threading.Lock()
_state: dict[tuple[int, str], dict] = {}


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, tz=UTC).isoformat(timespec="seconds") if ts else None


def now() -> float:  # tests replace this
    return time.time()


def _get(owner: int, provider: str) -> dict:
    return _state.setdefault((owner, provider), {})


def reset() -> None:
    with _lock:
        _state.clear()


def clear(owner: int | None, provider: str) -> None:
    """Forget everything about this account's provider (called when its key or model is saved or removed)."""
    if owner is None:
        return
    with _lock:
        _state.pop((owner, provider), None)


def record_ok(owner: int | None, provider: str, model: str | None, kind: str = "generation", limits: dict | None = None) -> None:
    if owner is None:
        return
    with _lock:
        s = _get(owner, provider)
        t = now()
        s.update(model=model, last_ok_at=t, last_error=None, error_kind=None, status="ok", blocked_until=None, block_reason=None,
                 rate_limit=None, auth_failed=False)
        s[f"{kind}_ok"], s[f"{kind}_at"] = True, t
        if kind == "generation":
            s["connection_ok"], s["connection_at"] = True, s.get("connection_at") or t
        if limits:
            s["limits"] = limits


def record_connection_failure(owner: int | None, provider: str, model: str | None, error_type: str, message: str) -> None:
    if owner is None:
        return
    with _lock:
        s = _get(owner, provider)
        s.update(model=model, connection_ok=False, connection_at=now(), last_error=message[:300], error_kind=error_type)
        if error_type == "AIAuthError":
            s.update(status="auth_failed", auth_failed=True)


def record_error(owner: int | None, provider: str, model: str | None, exc: AIError, user_key: bool = True) -> None:
    """Remember a failed call. 429 with a long wait or an exhausted quota: paused until the provider's reset time. 401/403, 5xx, network:
    reported, not paused (the next call may succeed)."""
    if owner is None:
        return
    with _lock:
        s = _get(owner, provider)
        t = now()
        s.update(model=model, last_error=str(exc)[:300], error_kind=type(exc).__name__, last_error_at=t)
        if isinstance(exc, AIRateLimitError):
            wait = exc.retry_after if exc.retry_after else (QUOTA_WAIT if exc.quota else None)
            s.update(status="rate_limited", generation_ok=False, generation_at=t,
                     rate_limit={"category": exc.category, "retry_after_seconds": round(wait) if wait else None,
                                 "reset_at": _iso(t + wait) if wait else None, "quota_exhausted": exc.quota, "reset_known": bool(exc.retry_after)})
            if wait and (wait > PAUSE_AFTER or exc.quota):
                s.update(blocked_until=t + wait, block_reason="rate_limited")
        elif isinstance(exc, AIAuthError):
            s.update(status="auth_failed", auth_failed=user_key, generation_ok=False, generation_at=t)
        elif isinstance(exc, AIUnavailableError):
            s.update(status="unavailable", generation_ok=False, generation_at=t)
        elif isinstance(exc, AITokenLimitError):
            s.update(status="ok" if s.get("generation_ok") else s.get("status") or "error")  # the request was too big, the provider is fine
        else:
            s.update(status="error", generation_ok=False, generation_at=t)


def blocked(owner: int | None, provider: str) -> dict | None:
    """``{"reason", "until", "message"}`` when this account's provider should not be called now, else None. An expired block is lifted."""
    if owner is None:
        return None
    with _lock:
        s = _state.get((owner, provider))
        if not s or not s.get("blocked_until"):
            return None
        if s["blocked_until"] <= now():
            s.update(blocked_until=None, block_reason=None, status="recovering")  # reset time passed: the next call tries again
            return None
        rl = s.get("rate_limit") or {}
        what = rl.get("category") or "requests"
        return {"reason": "rate_limited", "until": rl.get("reset_at"), "retry_after": max(1, round(s["blocked_until"] - now())),
                "message": f"it is rate limited ({what}) until {rl.get('reset_at')}"}


def snapshot(owner: int, provider: str) -> dict:
    """What the AI Providers page shows: no key, no prompt."""
    with _lock:
        s = dict(_state.get((owner, provider)) or {})
    b = blocked(owner, provider)
    return {"status": s.get("status") or "unknown", "model": s.get("model"),
            "connection": {"ok": s.get("connection_ok"), "tested_at": _iso(s.get("connection_at"))},
            "generation": {"ok": s.get("generation_ok"), "checked_at": _iso(s.get("generation_at"))},
            "last_ok_at": _iso(s.get("last_ok_at")), "last_error": s.get("last_error"), "error_kind": s.get("error_kind"),
            "rate_limit": s.get("rate_limit") if s.get("status") == "rate_limited" or b else None,
            "limits": s.get("limits"), "blocked": b}
