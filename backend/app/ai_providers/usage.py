"""The token usage the provider reported for the last answer in this task (``None`` when the provider reported none).

Callers that budget prompts compare their own estimate with these figures instead of trusting character counts.
Only counts are kept: never the prompt, the answer or any credential.
"""
from __future__ import annotations

from contextvars import ContextVar

last: ContextVar[dict | None] = ContextVar("ai_last_usage", default=None)


def _int(v) -> int | None:
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def record(prompt_tokens, completion_tokens, finish: str | None = None) -> None:
    p, c = _int(prompt_tokens), _int(completion_tokens)
    last.set({"prompt_tokens": p, "completion_tokens": c, "finish": finish} if p is not None or c is not None else None)


def reset() -> None:
    last.set(None)
