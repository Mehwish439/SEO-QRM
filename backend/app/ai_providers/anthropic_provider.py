"""Anthropic Claude through the official ``anthropic`` Python SDK (Messages API and Models API).

* The key is passed to the SDK client only; it travels in the ``x-api-key`` header and every error message is redacted.
* HTTP goes through ``providers.make_client`` so tests inject a mock transport: no live call is made by the test-suite.
* Model ids are not hardcoded as the only choice: the UI loads the live list from ``GET /v1/models`` once a key is saved.
* Failures are reported, never hidden: there is no automatic switch to another provider. A Claude refusal may be answered by a
  fallback Claude model (server-side fallbacks) and the answer then says which model wrote it.
"""
from __future__ import annotations

from typing import Any

import anthropic

from . import usage
from .errors import AIAuthError, AIConfigError, AIError, AIRateLimitError, AITokenLimitError, AIUnavailableError, redact

LABEL = "Anthropic Claude"
SDK_RETRIES = 2  # the SDK retries 408/409/429/5xx with backoff itself; tests set this to 0
# Models that accept the server-side refusal fallback (beta). Other ids are sent without it.
_FALLBACK_MODELS = ("claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5")
_FALLBACK_BETA = "server-side-fallback-2026-07-01"
_MIN_MAX_TOKENS = 16_000  # current models think before answering; a small ceiling would cut the answer off (only used tokens are billed)


def _client(key: str, timeout: float) -> anthropic.AsyncAnthropic:
    from . import providers  # late import: tests patch providers.make_client

    return anthropic.AsyncAnthropic(api_key=key, timeout=timeout, max_retries=SDK_RETRIES, http_client=providers.make_client(timeout))


def _body_error(exc: anthropic.APIStatusError) -> tuple[str, str]:
    body: Any = exc.body
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, dict):
        return str(err.get("type") or ""), str(err.get("message") or "")[:300]
    return "", str(getattr(exc, "message", "") or "")[:300]


def map_exception(exc: Exception, key: str | None) -> AIError:
    """Translate an SDK exception into a typed, key-free error with a message a site owner can act on."""
    if isinstance(exc, anthropic.APITimeoutError):
        return AIUnavailableError(f"{LABEL} did not answer in time (timeout). Try again; long prompts take longer.")
    if isinstance(exc, anthropic.APIConnectionError):
        return AIUnavailableError(f"Could not reach {LABEL} (network error). Check the server's internet connection.")
    if not isinstance(exc, anthropic.APIStatusError):
        return AIError(f"{LABEL} request failed: {redact(type(exc).__name__ + ': ' + str(exc), key)}")
    status = exc.status_code
    etype, msg = _body_error(exc)
    msg = redact(msg, key)
    low = msg.lower()
    detail = f" ({msg})" if msg else ""
    if status == 401 or etype == "authentication_error":
        return AIAuthError(f"{LABEL} rejected the API key (HTTP 401). Check that the key is correct and has not been revoked.{detail}")
    if etype == "billing_error" or status == 402 or "credit balance" in low or "billing" in low:
        return AIRateLimitError(f"{LABEL} reports a billing problem: the account has no remaining credit or billing is not set up. "
                                f"Add credit in the Anthropic Console.{detail}", None)
    if status == 403 or etype == "permission_error":
        return AIAuthError(f"{LABEL} refused access (HTTP 403): the key may not use this model or feature.{detail}")
    if status == 404 or etype == "not_found_error":
        return AIConfigError(f"{LABEL} does not offer this model to your key (HTTP 404). It may be retired or misspelled: "
                             f"pick a model from the list loaded by 'Test connection'.{detail}")
    if status == 413 or etype == "request_too_large" or (status == 400 and any(w in low for w in ("prompt is too long", "too many tokens", "context"))):
        return AITokenLimitError(f"The request is larger than the selected {LABEL} model accepts.{detail}")
    if status == 429 or etype == "rate_limit_error":
        retry = None
        try:
            retry = float(exc.response.headers.get("retry-after", ""))
        except (ValueError, AttributeError):
            pass
        from .providers import rate_info  # one parser for every provider's "tokens per minute" / "try again in" wording

        category, reset = rate_info(detail)
        retry = retry if retry is not None else reset
        what = f" ({category})" if category else ""
        return AIRateLimitError(f"{LABEL} is rate limiting requests{what}. Wait and try again, or choose another provider.{detail}", retry, category,
                                quota=bool(category and category.endswith("per day")))
    if status == 529 or etype == "overloaded_error":
        return AIUnavailableError(f"{LABEL} is temporarily overloaded (HTTP 529). Try again in a few minutes.")
    if status >= 500:
        return AIUnavailableError(f"{LABEL} is temporarily unavailable (HTTP {status}).")
    return AIError(f"{LABEL} rejected the request (HTTP {status}).{detail}")


async def chat(key: str, model: str, system: str, prompt: str, max_tokens: int) -> str:
    params: dict[str, Any] = {"model": model, "max_tokens": max(max_tokens, _MIN_MAX_TOKENS), "system": system,
                              "messages": [{"role": "user", "content": prompt}]}
    client = _client(key, 300)
    try:
        async with client:
            if model in _FALLBACK_MODELS:
                resp = await client.beta.messages.create(betas=[_FALLBACK_BETA], extra_body={"fallbacks": "default"}, **params)
            else:
                resp = await client.messages.create(**params)
    except Exception as exc:  # noqa: BLE001 - every SDK error is mapped to a typed, redacted AIError
        raise map_exception(exc, key) from None
    stop = getattr(resp, "stop_reason", None)
    used = getattr(resp, "usage", None)
    usage.record(getattr(used, "input_tokens", None), getattr(used, "output_tokens", None), stop)
    if stop == "refusal":
        raise AIError(f"{LABEL} declined this request (safety refusal). Rephrase the request or choose another provider yourself.")
    text = "".join(getattr(b, "text", "") for b in (resp.content or []) if getattr(b, "type", "") == "text").strip()
    if stop == "max_tokens":
        if not text:
            raise AITokenLimitError(f"{LABEL} reached the output token limit before writing an answer.")
        text += "\n\n_(The answer was cut off by the output token limit.)_"
    if not text:
        raise AIError(f"{LABEL} returned an empty answer (stop reason: {stop or 'unknown'}).")
    served = getattr(resp, "model", None)
    if served and served != model:
        text += f"\n\n_(Written by {served}: the selected model {model} declined and Claude's fallback model answered.)_"
    return text


async def list_models(key: str) -> list[str]:
    """Model ids the key can use, from the Models API (consumes no tokens)."""
    client = _client(key, 20)
    try:
        async with client:
            ids = [m.id async for m in client.models.list(limit=100)]
    except Exception as exc:  # noqa: BLE001
        raise map_exception(exc, key) from None
    return ids  # newest first, as the API returns them
