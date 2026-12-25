"""Provider catalogue and the HTTP calls: chat completion, model listing and connection tests.

API keys are only ever sent in request headers, never in URLs, and every error message is passed through ``redact``.
Model names listed here are *suggestions* that may be outdated: the UI loads the live list from the provider after a key is saved.
"""
from __future__ import annotations

import asyncio
import contextvars
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from . import anthropic_provider, usage
from .errors import (
    AIAuthError,
    AIConfigError,
    AIError,
    AIRateLimitError,
    AITokenLimitError,
    AIUnavailableError,
    redact,
)


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    label: str
    kind: str  # openai_chat | gemini | ollama | anthropic
    base_url: str
    needs_key: bool
    user_configurable: bool  # False: the endpoint URL is chosen by the administrator (instance settings), not by users
    default_model: str
    suggested_models: tuple[str, ...]
    docs_url: str
    note: str


# Gemini model suggestions, checked against Google's models and deprecations pages on 2026-12-18: gemini-2.0-flash was shut down on
# 2026-06-01 and gemini-2.5-flash / 2.5-pro on 2026-12-01, so they are not suggested. These are fallbacks only: once a key is saved the UI
# offers the live list from the ListModels API, and ``preferred_model`` picks from that list.
GEMINI_DEFAULT = "gemini-3.5-flash-lite"
GEMINI_SUGGESTED = ("gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-2.5-flash-lite")
GEMINI_RETIRED = ("gemini-1.0", "gemini-1.5", "gemini-2.0", "gemini-2.5-flash-preview", "gemini-2.5-pro-preview", "gemini-3-pro-preview")
GEMINI_THINKING_HEADROOM = 4096  # newer Gemini models spend output tokens on internal reasoning before the answer; maxOutputTokens includes them
MAX_RETRY_WAIT = 30.0  # a provider asking for a longer pause is reported instead of waited for

CATALOG: dict[str, ProviderSpec] = {
    "openai": ProviderSpec("openai", "OpenAI", "openai_chat", "https://api.openai.com/v1", True, True, "gpt-4o-mini",
                           ("gpt-4o-mini", "gpt-4o"), "https://platform.openai.com/api-keys",
                           "Paid API. Usage is billed by OpenAI to the owner of the key."),
    "groq": ProviderSpec("groq", "Groq", "openai_chat", "https://api.groq.com/openai/v1", True, True, "llama-3.3-70b-versatile",
                         ("llama-3.3-70b-versatile", "llama-3.1-8b-instant"), "https://console.groq.com/keys",
                         "Has a rate-limited free tier; limits and model availability are set by Groq and change over time."),
    "gemini": ProviderSpec("gemini", "Google Gemini", "gemini", "https://generativelanguage.googleapis.com/v1beta", True, True,
                           GEMINI_DEFAULT, GEMINI_SUGGESTED, "https://aistudio.google.com/apikey",
                           "Has a rate-limited free tier in Google AI Studio; limits and model availability are set by Google. "
                           "The model list is loaded live from Google once a key is saved; retired models (such as gemini-2.0-flash) are not offered."),
    "anthropic": ProviderSpec("anthropic", "Anthropic Claude", "anthropic", "https://api.anthropic.com", True, True, "claude-opus-5-5",
                              ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"), "https://console.anthropic.com/settings/keys",
                              "Paid API: every request is billed by Anthropic to the owner of the key (no free tier). Optional; the platform works without it. "
                              "The model list is loaded live from Anthropic once a key is saved."),
    "ollama": ProviderSpec("ollama", "Ollama (local)", "ollama", "http://localhost:11434", False, False, "llama3.1", (),
                           "https://ollama.com", "Runs on your own hardware. Configured by an administrator under Settings."),
    "openai_compatible": ProviderSpec("openai_compatible", "OpenAI-compatible endpoint", "openai_chat", "", True, False, "", (), "",
                                      "Any server speaking the OpenAI chat API. Configured by an administrator under Settings."),
}

MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\-]{0,119}$")  # "/" is allowed: Groq/OpenRouter-style ids such as openai/gpt-oss-120b
MAX_PROMPT_CHARS = 400_000  # about 100k tokens: refuse locally instead of paying for a request that is certain to fail
RETRIES = 2
_NO_TEMPERATURE = ("o1", "o3", "o4", "gpt-5")  # reasoning models accept only the default temperature


def make_client(timeout: float) -> httpx.AsyncClient:  # tests replace this to inject a mock transport
    return httpx.AsyncClient(timeout=timeout)


async def _sleep(seconds: float) -> None:  # tests replace this
    await asyncio.sleep(seconds)


def valid_model(model: str | None) -> str:
    m = (model or "").strip()
    if m.startswith("models/"):
        m = m[len("models/"):]
    if not MODEL_RE.match(m) or ".." in m or m.endswith("/") or "//" in m:
        raise AIConfigError("Model name is empty or contains characters that are not allowed.")
    return m


def _message(resp: httpx.Response) -> str:
    try:
        body: Any = resp.json()
    except ValueError:
        return (resp.text or "")[:300]
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, dict):
        return str(err.get("message") or err.get("status") or "")[:300]
    if isinstance(err, str):
        return err[:300]
    return ""


def _error_code(resp: httpx.Response) -> str:
    try:
        err = resp.json().get("error")
    except (ValueError, AttributeError):
        return ""
    return f"{err.get('code', '')} {err.get('type', '')} {err.get('status', '')}".lower() if isinstance(err, dict) else ""


def _details(resp: httpx.Response) -> list:
    try:
        d = (resp.json().get("error") or {}).get("details") or []
    except (ValueError, AttributeError):
        return []
    return d if isinstance(d, list) else []


def _retry_after(resp: httpx.Response) -> float | None:
    """Seconds to wait: the Retry-After header, or Google's ``google.rpc.RetryInfo`` detail (``"retryDelay": "37s"``)."""
    try:
        return max(0.0, float(resp.headers.get("retry-after", "")))
    except ValueError:
        pass
    try:
        details = (resp.json().get("error") or {}).get("details") or []
    except (ValueError, AttributeError):
        return None
    for d in details if isinstance(details, list) else []:
        if isinstance(d, dict) and str(d.get("@type", "")).endswith("RetryInfo"):
            m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)s\s*", str(d.get("retryDelay") or ""))
            if m:
                return float(m.group(1))
    return None


_CATEGORY = re.compile(r"\b(tokens|requests)\s+per\s+(day|minute|hour|second)\b", re.I)
_TRY_AGAIN = re.compile(r"try again in\s+((?:\d+(?:\.\d+)?\s*[hms]\s*)+)", re.I)
# rate-limit headers of the last successful answer in this context (shown on the AI Providers page; never a key)
last_limits: contextvars.ContextVar[dict | None] = contextvars.ContextVar("ai_last_limits", default=None)
LIMIT_HEADERS = ("x-ratelimit-limit-requests", "x-ratelimit-remaining-requests", "x-ratelimit-reset-requests", "x-ratelimit-limit-tokens",
                 "x-ratelimit-remaining-tokens", "x-ratelimit-reset-tokens", "anthropic-ratelimit-requests-limit",
                 "anthropic-ratelimit-requests-remaining", "anthropic-ratelimit-tokens-limit", "anthropic-ratelimit-tokens-remaining")


def _duration(text: str) -> float | None:
    """"29m23.856s" / "1h2m" / "44s" -> seconds."""
    total, found = 0.0, False
    for num, unit in re.findall(r"(\d+(?:\.\d+)?)\s*([hms])", text or ""):
        total += float(num) * {"h": 3600, "m": 60, "s": 1}[unit]
        found = True
    return total if found else None


def rate_info(text: str) -> tuple[str | None, float | None]:
    """The quota category ("tokens per day") and the reset time in seconds that a provider's 429 message names, when it names them."""
    cat = _CATEGORY.search(text or "")
    again = _TRY_AGAIN.search(text or "")
    return (f"{cat.group(1).lower()} per {cat.group(2).lower()}" if cat else None), (_duration(again.group(1)) if again else None)


def limits_from(resp: httpx.Response, provider: str) -> dict | None:
    """Rate-limit headers of an answer, labelled with what they count (Groq: requests per day, tokens per minute)."""
    got = {h: resp.headers[h] for h in LIMIT_HEADERS if h in resp.headers}
    if not got:
        return None
    req_window, tok_window = ("day", "minute") if provider == "groq" else ("minute", "minute")
    return {"headers": got, "requests_window": f"requests per {req_window}", "tokens_window": f"tokens per {tok_window}"}


def map_error(resp: httpx.Response, secret: str | None, label: str) -> AIError:
    """Translate an HTTP error response into a typed, key-free error."""
    status, msg = resp.status_code, redact(_message(resp), secret)
    low = msg.lower()
    detail = f" ({msg})" if msg else ""
    if status in (401, 403) or (status == 400 and ("api key not valid" in low or "api_key_invalid" in _error_code(resp) + str(_details(resp)).lower())):
        return AIAuthError(f"{label} rejected the API key (HTTP {status}). Check the key and that it may use this model.{detail}")
    if status == 429:
        category, reset = rate_info(redact(resp.text or "", secret))
        wait = _retry_after(resp)
        wait = wait if wait is not None else reset
        quota = "insufficient_quota" in _error_code(resp) or "billing" in low or "exceeded your current quota" in low
        if quota and wait is None:  # Google's per-minute free-tier limits also say "quota" but name a retry delay: those refill
            return AIRateLimitError(f"{label} reports the account's quota or credit is used up.{detail}", None, category, quota=True)
        when = f" {label} asks to wait {wait:.0f} s." if wait else ""
        what = f" ({category})" if category else ""
        return AIRateLimitError(f"{label} is rate limiting requests{what}. Try again shortly or choose another provider.{when}{detail}", wait, category,
                                quota=bool(category and category.endswith("per day")))
    if status in (400, 413, 422) and any(w in low for w in ("context length", "context_length", "maximum context", "too many tokens",
                                                             "too large", "token limit", "tokens per", "input token count", "exceeds the")):
        return AITokenLimitError(f"The request is larger than the selected {label} model accepts. Use a model with a bigger context window.{detail}")
    if status == 404:
        return AIConfigError(f"{label} does not know this model or endpoint (HTTP 404). Pick a model from the provider's list.{detail}")
    if status >= 500:
        return AIUnavailableError(f"{label} is temporarily unavailable (HTTP {status}).")
    return AIError(f"{label} rejected the request (HTTP {status}).{detail}")


async def _request(method: str, url: str, *, headers: dict, json: dict | None, secret: str | None, label: str, timeout: float) -> httpx.Response:
    """One HTTP call with limited retries for rate limits, 5xx answers and network errors."""
    last: AIError | None = None
    for attempt in range(RETRIES + 1):
        try:
            async with make_client(timeout) as client:
                resp = await client.request(method, url, headers=headers, json=json)
        except httpx.HTTPError as exc:
            last = AIUnavailableError(f"Could not reach {label}: {redact(type(exc).__name__ + ': ' + str(exc), secret)}")
            resp = None
        if resp is not None:
            if resp.status_code < 400:
                last_limits.set(limits_from(resp, label.lower()))
                return resp
            last = map_error(resp, secret, label)
            retryable = resp.status_code >= 500 or (isinstance(last, AIRateLimitError) and "quota or credit" not in str(last))  # a billing quota does not refill by waiting
            if retryable and (getattr(last, "retry_after", None) or 0) > MAX_RETRY_WAIT:
                retryable = False  # e.g. a daily limit: waiting minutes inside a request helps no one
            if not retryable:
                raise last
        if attempt < RETRIES:
            wait = getattr(last, "retry_after", None)
            await _sleep(min(15.0, wait if wait else 1.0 * (2 ** attempt)))
    assert last is not None
    raise last


def _json(resp: httpx.Response, label: str) -> dict:
    """The response body as a JSON object, or a typed error for a malformed answer (never a raw parser exception)."""
    try:
        data = resp.json()
    except ValueError as exc:
        raise AIUnavailableError(f"{label} returned a response that is not valid JSON.") from exc
    if not isinstance(data, dict):
        raise AIUnavailableError(f"{label} returned an unexpected response shape.")
    return data


def wants_json(prompt: str, system: str = "") -> bool:
    """Whether the prompt asks for a JSON-only answer (then providers that support it are asked for JSON output)."""
    tail = (prompt[-1500:] + " " + system[-600:]).lower()
    return "json" in tail and any(w in tail for w in ("only json", "json only", "json object", "return only", "reply with", "valid json"))


def preferred_model(provider: str, models: list[str]) -> str | None:
    """The model to suggest from a provider's live list: the first catalogue suggestion that is available, else None."""
    spec = CATALOG.get(provider)
    if spec is None or not models:
        return None
    for m in spec.suggested_models:
        if m in models:
            return m
    if provider == "gemini":
        usable = [m for m in models if "flash" in m and not m.startswith(GEMINI_RETIRED) and not re.search(r"(exp|preview|tts|image|live|embedding)", m)]
        return sorted(usable)[-1] if usable else None
    return None


def _headers(spec: ProviderSpec, key: str | None) -> dict[str, str]:
    h = {"Content-Type": "application/json"}
    if spec.kind == "gemini" and key:
        h["x-goog-api-key"] = key
    elif key:
        h["Authorization"] = f"Bearer {key}"
    return h


def _resolve(cfg: dict) -> tuple[ProviderSpec, str, str | None, str]:
    spec = CATALOG.get(cfg.get("provider", ""))
    if spec is None:
        raise AIConfigError(f"Unknown AI provider '{cfg.get('provider')}'.")
    key = (cfg.get("api_key") or None)
    if spec.needs_key and not key and spec.id != "openai_compatible":
        raise AIConfigError(f"No API key is stored for {spec.label}. Add one under AI Providers.")
    base = (cfg.get("base_url") or spec.base_url).rstrip("/")
    if not base:
        raise AIConfigError(f"{spec.label} has no endpoint URL configured.")
    model = valid_model(cfg.get("model") or spec.default_model)
    return spec, base, key, model


async def chat(cfg: dict, system: str, prompt: str, max_tokens: int = 2048) -> str:
    """Send one system+user exchange to the provider named in ``cfg`` and return the answer text."""
    spec, base, key, model = _resolve(cfg)
    usage.reset()
    if len(system) + len(prompt) > MAX_PROMPT_CHARS:
        raise AITokenLimitError("The prompt is too large to send. Narrow the selection (fewer pages or issues) and try again.")
    if spec.kind == "anthropic":
        return await anthropic_provider.chat(key or "", model, system, prompt, max_tokens)
    headers = _headers(spec, key)
    if spec.kind == "gemini":
        url = f"{base}/models/{quote(model, safe='')}:generateContent"
        gen: dict[str, Any] = {"temperature": 0.3, "maxOutputTokens": max_tokens + GEMINI_THINKING_HEADROOM}
        if wants_json(prompt, system):
            gen["responseMimeType"] = "application/json"  # structured output: the answer is a JSON document, no prose around it
        body: dict[str, Any] = {"systemInstruction": {"parts": [{"text": system}]},
                                "contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": gen}
        data = _json(await _request("POST", url, headers=headers, json=body, secret=key, label=spec.label, timeout=120), spec.label)
        cands = data.get("candidates") or []
        if not cands or not isinstance(cands[0], dict):
            reason = (data.get("promptFeedback") or {}).get("blockReason")
            raise AIError(f"{spec.label} returned no answer" + (f" (blocked: {reason})." if reason else "."))
        finish = cands[0].get("finishReason") or "unknown"
        meta = data.get("usageMetadata") or {}
        usage.record(meta.get("promptTokenCount"), meta.get("candidatesTokenCount"), finish)
        parts = (cands[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought")).strip()
        if not text and finish == "MAX_TOKENS":
            raise AITokenLimitError(f"{spec.label} used the whole output token limit (including its internal reasoning) before writing an answer. "
                                    "Try again, or choose a model with less reasoning (a flash-lite model).")
        if not text and finish in ("SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "LANGUAGE"):
            raise AIError(f"{spec.label} withheld the answer (blocked: {finish}).")
        if finish == "MAX_TOKENS":
            text = (text + "\n\n_(The answer was cut off by the output token limit.)_").strip()
        if not text:
            raise AIError(f"{spec.label} returned an empty answer (finish reason: {finish}).")
        return text
    if spec.kind == "ollama":
        body = {"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}], "stream": False,
                "options": {"temperature": 0.3, "num_predict": max_tokens}}
        data = (await _request("POST", f"{base}/api/chat", headers=headers, json=body, secret=key, label=spec.label, timeout=300)).json()
        usage.record(data.get("prompt_eval_count"), data.get("eval_count"), data.get("done_reason"))
        return (data.get("message", {}).get("content") or "").strip()
    body = {"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
    body["max_completion_tokens" if spec.id == "openai" else "max_tokens"] = max_tokens
    if not model.lower().startswith(_NO_TEMPERATURE):
        body["temperature"] = 0.3
    data = (await _request("POST", f"{base}/chat/completions", headers=headers, json=body, secret=key, label=spec.label, timeout=120)).json()
    choice = (data.get("choices") or [{}])[0]
    used = data.get("usage") or {}
    usage.record(used.get("prompt_tokens"), used.get("completion_tokens"), choice.get("finish_reason"))
    text = ((choice.get("message") or {}).get("content") or "").strip()
    if choice.get("finish_reason") == "length":
        if not text:
            raise AITokenLimitError(f"{spec.label} hit the output token limit before producing text. Try a model with a larger limit.")
        text += "\n\n_(The answer was cut off by the output token limit.)_"
    if not text:
        raise AIError(f"{spec.label} returned an empty answer.")
    return text


async def list_models(cfg: dict) -> list[str]:
    """Models the credentials can use, as reported by the provider (no tokens are consumed)."""
    spec = CATALOG.get(cfg.get("provider", ""))
    if spec is None:
        raise AIConfigError(f"Unknown AI provider '{cfg.get('provider')}'.")
    key = cfg.get("api_key") or None
    if spec.needs_key and not key and spec.id != "openai_compatible":
        raise AIConfigError(f"No API key is stored for {spec.label}. Add one under AI Providers.")
    if spec.kind == "anthropic":
        return await anthropic_provider.list_models(key or "")
    base = (cfg.get("base_url") or spec.base_url).rstrip("/")
    headers = _headers(spec, key)
    if spec.kind == "gemini":
        names: list[str] = []
        token = ""
        for _ in range(5):  # ListModels is paginated
            page = f"&pageToken={quote(token, safe='')}" if token else ""
            data = _json(await _request("GET", f"{base}/models?pageSize=200{page}", headers=headers, json=None, secret=key, label=spec.label, timeout=20), spec.label)
            names += [m["name"].removeprefix("models/") for m in data.get("models", []) if isinstance(m, dict)
                      and "generateContent" in (m.get("supportedGenerationMethods") or []) and isinstance(m.get("name"), str)]
            token = data.get("nextPageToken") or ""
            if not token:
                break
        return sorted(set(names))
    if spec.kind == "ollama":
        data = (await _request("GET", f"{base}/api/tags", headers=headers, json=None, secret=key, label=spec.label, timeout=20)).json()
        return sorted(m["name"] for m in data.get("models", []) if isinstance(m.get("name"), str))
    data = (await _request("GET", f"{base}/models", headers=headers, json=None, secret=key, label=spec.label, timeout=20)).json()
    return sorted(m["id"] for m in data.get("data", []) if isinstance(m.get("id"), str))


async def check_connection(cfg: dict) -> dict:
    """Validate credentials by listing models. Never raises for provider problems: returns ``ok: False`` with a safe message."""
    spec = CATALOG.get(cfg.get("provider", ""))
    label = spec.label if spec else str(cfg.get("provider"))
    try:
        models = await list_models(cfg)
    except AIError as exc:
        return {"ok": False, "provider": cfg.get("provider"), "message": str(exc), "error_type": type(exc).__name__, "models": []}
    wanted = (cfg.get("model") or "").removeprefix("models/")
    found = None if not wanted or not models else wanted in models
    msg = f"Connected to {label}. {len(models)} model(s) available."
    suggested = preferred_model(cfg.get("provider", ""), models)
    if found is False:
        msg += f" The selected model '{wanted}' was not in the provider's list" + (f"; '{suggested}' is available." if suggested else ".")
    return {"ok": True, "provider": cfg.get("provider"), "message": msg, "models": models[:200], "model_found": found, "suggested_model": suggested}