"""Typed AI errors. Messages are safe to show to users: they never contain API keys."""
from __future__ import annotations

import re

# Patterns of well-known key formats (OpenAI sk-..., Anthropic sk-ant-..., Groq gsk_..., Google AIza...) plus bearer tokens and x-api-key headers.
_KEY_PATTERNS = re.compile(r"(sk-[A-Za-z0-9_\-]{8,}|gsk_[A-Za-z0-9]{8,}|AIza[A-Za-z0-9_\-]{8,}|Bearer\s+[A-Za-z0-9._\-]{8,}|x-api-key['\"]?\s*[:=]\s*['\"]?[A-Za-z0-9._\-]{8,})", re.I)


def redact(text: str, *secrets: str | None) -> str:
    """Remove the given secrets and anything that looks like an API key from ``text``."""
    for s in secrets:
        if s and len(s) >= 6:
            text = text.replace(s, "[redacted]")
    return _KEY_PATTERNS.sub("[redacted]", text)


class AIError(RuntimeError):
    """Base class. ``status_code`` is the HTTP status the API should answer with."""

    status_code = 400


class AIConfigError(AIError):
    """No usable provider/key/model is configured."""


class AIAuthError(AIError):
    """The provider rejected the credentials (HTTP 401/403)."""


class AIRateLimitError(AIError):
    status_code = 429

    def __init__(self, message: str, retry_after: float | None = None, category: str | None = None, quota: bool = False) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        self.category = category  # e.g. "tokens per day", "requests per minute" when the provider names it
        self.quota = quota  # the account's quota / credit is used up (does not refill by waiting a few seconds)


class AIProvidersExhausted(AIError):
    """Every configured provider for the task failed or is paused. Nothing was generated; no template output replaces it."""
    status_code = 503

    def __init__(self, message: str, attempts: list[dict], retry_after: float | None = None) -> None:
        super().__init__(message)
        self.attempts = attempts
        self.retry_after = retry_after
        if retry_after:
            self.status_code = 429


class AITokenLimitError(AIError):
    """The request is larger than the model accepts, or the quota/billing limit was reached."""


class AIUnavailableError(AIError):
    status_code = 502
