"""Anthropic Claude provider through the official SDK. All HTTP is mocked (httpx.MockTransport): no live Claude call is made here.

Scenarios: L (valid response), M (invalid key, rate limit, billing, overload, retired model), N (switching providers without silent fallback).
"""
from __future__ import annotations

import json

import httpx
import pytest

from app.ai_providers import anthropic_provider, manager, providers
from app.ai_providers.errors import AIAuthError, AIConfigError, AIRateLimitError, AIUnavailableError, redact

CLAUDE_KEY = "sk-ant-api03-test-0123456789abcdefghijklmnop"
OPENAI_KEY = "sk-test-openai-0123456789abcdef"


@pytest.fixture
def mock_http(monkeypatch):
    state: dict = {"requests": [], "handler": None}

    def handler(request: httpx.Request) -> httpx.Response:
        state["requests"].append(request)
        return state["handler"](request)

    monkeypatch.setattr(providers, "make_client", lambda timeout: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout))
    monkeypatch.setattr(anthropic_provider, "SDK_RETRIES", 0)

    async def no_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(providers, "_sleep", no_sleep)
    return state


def _message(text="Claude says hi", model="claude-opus-5-5", stop="end_turn"):
    return httpx.Response(200, json={"id": "msg_1", "type": "message", "role": "assistant", "model": model, "stop_reason": stop, "stop_sequence": None,
                                     "content": [{"type": "text", "text": text}] if text else [],
                                     "usage": {"input_tokens": 10, "output_tokens": 5}})


def _error(status: int, etype: str, msg: str, headers: dict | None = None):
    return httpx.Response(status, json={"type": "error", "error": {"type": etype, "message": msg}}, headers=headers or {})


CFG = {"provider": "anthropic", "api_key": CLAUDE_KEY, "model": "claude-opus-5-5"}


# ----------------------------------------------------------------------------- L: valid response
async def test_claude_request_shape_and_answer(mock_http):
    mock_http["handler"] = lambda r: _message("Grounded answer")
    out = await providers.chat(CFG, "system prompt", "user prompt", max_tokens=300)
    assert out == "Grounded answer"
    req = mock_http["requests"][0]
    body = json.loads(req.content)
    assert req.url.host == "api.anthropic.com" and req.url.path == "/v1/messages"
    assert req.headers["x-api-key"] == CLAUDE_KEY and req.headers["anthropic-version"]
    assert "authorization" not in req.headers and CLAUDE_KEY not in str(req.url)
    assert body["model"] == "claude-opus-5-5" and body["system"] == "system prompt"
    assert body["messages"] == [{"role": "user", "content": "user prompt"}]
    assert body["max_tokens"] >= 16000  # room for thinking; only used tokens are billed
    assert "temperature" not in body and "thinking" not in body  # current models reject sampling params / disabled thinking
    assert body["fallbacks"] == "default" and "server-side-fallback" in req.headers.get("anthropic-beta", "")


async def test_claude_older_model_is_sent_without_fallback_beta(mock_http):
    mock_http["handler"] = lambda r: _message(model="claude-haiku-4-5")
    await providers.chat({**CFG, "model": "claude-haiku-4-5"}, "s", "p")
    req = mock_http["requests"][0]
    assert "fallbacks" not in json.loads(req.content) and "anthropic-beta" not in req.headers


async def test_claude_fallback_model_is_named_in_the_answer(mock_http):
    mock_http["handler"] = lambda r: _message("Text", model="claude-opus-4-8")
    out = await providers.chat(CFG, "s", "p")
    assert "claude-opus-4-8" in out and "claude-opus-5-5" in out  # never a silent model switch


async def test_claude_refusal_and_truncation(mock_http):
    mock_http["handler"] = lambda r: _message("", stop="refusal")
    with pytest.raises(Exception, match="declined"):
        await providers.chat(CFG, "s", "p")
    mock_http["handler"] = lambda r: _message("Partial", stop="max_tokens")
    assert "cut off" in await providers.chat(CFG, "s", "p")


async def test_claude_models_list_and_connection_test(mock_http):
    mock_http["handler"] = lambda r: httpx.Response(200, json={"data": [
        {"type": "model", "id": "claude-opus-5-5", "display_name": "Claude Opus 5.5", "created_at": "2026-10-01T00:00:00Z"},
        {"type": "model", "id": "claude-haiku-5-5", "display_name": "Claude Haiku 5.5", "created_at": "2026-10-01T00:00:00Z"}],
        "has_more": False, "first_id": "claude-opus-5-5", "last_id": "claude-haiku-5-5"})
    res = await providers.check_connection(CFG)
    assert res["ok"] and res["models"] == ["claude-opus-5-5", "claude-haiku-5-5"] and res["model_found"] is True
    assert mock_http["requests"][0].url.path == "/v1/models"
    res = await providers.check_connection({**CFG, "model": "claude-retired-1"})
    assert res["ok"] and res["model_found"] is False and "claude-retired-1" in res["message"]


# ----------------------------------------------------------------------------- M: errors
@pytest.mark.parametrize("resp, exc, words", [
    (lambda r: _error(401, "authentication_error", f"invalid x-api-key {CLAUDE_KEY}"), AIAuthError, "rejected the API key"),
    (lambda r: _error(403, "permission_error", "not allowed"), AIAuthError, "refused access"),
    (lambda r: _error(429, "rate_limit_error", "slow down", {"retry-after": "12"}), AIRateLimitError, "rate limiting"),
    (lambda r: _error(400, "invalid_request_error", "Your credit balance is too low to access the Anthropic API."), AIRateLimitError, "billing"),
    (lambda r: _error(529, "overloaded_error", "Overloaded"), AIUnavailableError, "overloaded"),
    (lambda r: _error(500, "api_error", "boom"), AIUnavailableError, "unavailable"),
    (lambda r: _error(404, "not_found_error", "model: claude-old"), AIConfigError, "retired"),
])
async def test_claude_errors_are_typed_and_key_free(mock_http, resp, exc, words):
    mock_http["handler"] = resp
    with pytest.raises(exc) as info:
        await providers.chat(CFG, "s", "p")
    assert words in str(info.value) and CLAUDE_KEY not in str(info.value)
    assert len(mock_http["requests"]) == 1  # SDK retries disabled in tests; the provider is not switched


async def test_claude_rate_limit_keeps_retry_after(mock_http):
    mock_http["handler"] = lambda r: _error(429, "rate_limit_error", "slow down", {"retry-after": "12"})
    with pytest.raises(AIRateLimitError) as info:
        await providers.chat(CFG, "s", "p")
    assert info.value.retry_after == 12.0


async def test_claude_network_error_and_timeout(mock_http):
    def boom(r):
        raise httpx.ConnectError("refused")
    mock_http["handler"] = boom
    with pytest.raises(AIUnavailableError, match="network"):
        await providers.chat(CFG, "s", "p")

    def slow(r):
        raise httpx.ReadTimeout("slow")
    mock_http["handler"] = slow
    with pytest.raises(AIUnavailableError, match="timeout"):
        await providers.chat(CFG, "s", "p")


def test_anthropic_keys_are_redacted():
    assert CLAUDE_KEY not in redact(f"bad key {CLAUDE_KEY}")
    assert "secretvalue123" not in redact("x-api-key: secretvalue123")


# ----------------------------------------------------------------------------- API: key storage, test, consistency
def test_claude_key_is_stored_encrypted_and_never_returned(client, auth, mock_http):
    mock_http["handler"] = lambda r: httpx.Response(200, json={"data": [{"type": "model", "id": "claude-opus-5-5", "display_name": "x",
                                                                         "created_at": "2026-10-01T00:00:00Z"}], "has_more": False})
    r = client.put("/api/ai/providers/anthropic", headers=auth, json={"api_key": CLAUDE_KEY, "model": "claude-opus-5-5"})
    assert r.status_code == 200 and CLAUDE_KEY not in r.text and r.json()["has_key"] is True
    listing = client.get("/api/ai/providers", headers=auth)
    assert CLAUDE_KEY not in listing.text and CLAUDE_KEY[-6:] not in listing.text
    view = next(p for p in listing.json()["providers"] if p["id"] == "anthropic")
    assert view["label"] == "Anthropic Claude" and view["configured"] and view["model"] == "claude-opus-5-5"
    assert "billed" in view["note"].lower()  # users are told Claude usage costs money
    # every provider exposes the same fields, so the UI can show them consistently
    keys = {frozenset(p) for p in listing.json()["providers"]}
    assert len(keys) == 1
    t = client.post("/api/ai/providers/anthropic/test", headers=auth, json={})
    assert t.json()["ok"] and CLAUDE_KEY not in t.text
    bad = client.post("/api/ai/providers/anthropic/test", headers=auth, json={"api_key": "short"})
    assert bad.json()["ok"] is False
    assert client.delete("/api/ai/providers/anthropic", headers=auth).status_code == 204
    assert next(p for p in client.get("/api/ai/providers", headers=auth).json()["providers"] if p["id"] == "anthropic")["has_key"] is False


# ----------------------------------------------------------------------------- N: switching providers, no silent fallback
def test_switching_from_claude_to_another_provider_and_no_silent_fallback(client, auth, crawled, mock_http):
    site_id = crawled["site"]["id"]
    assert client.put("/api/ai/providers/anthropic", headers=auth, json={"api_key": CLAUDE_KEY}).status_code == 200
    assert client.put("/api/ai/providers/openai", headers=auth, json={"api_key": OPENAI_KEY}).status_code == 200
    assert client.put("/api/ai/routes", headers=auth, json={"default": {"provider": "anthropic", "model": "claude-sonnet-5-5"}}).status_code == 200

    mock_http["handler"] = lambda r: _message("from claude", model="claude-sonnet-5-5") if r.url.host == "api.anthropic.com" else httpx.Response(500)
    r = client.post("/api/ai/run", headers=auth, json={"task": "action_plan", "site_id": site_id})
    assert r.status_code == 200 and r.json()["provider"] == "anthropic" and r.json()["model"] == "claude-sonnet-5-5"
    assert r.json()["output"].startswith("from claude")

    # Claude fails: the error is reported and OpenAI is NOT tried
    mock_http["requests"].clear()
    mock_http["handler"] = lambda r: _error(401, "authentication_error", "invalid x-api-key")
    r = client.post("/api/ai/run", headers=auth, json={"task": "action_plan", "site_id": site_id})
    assert r.status_code == 400 and "Anthropic Claude rejected the API key" in r.json()["detail"]
    assert {q.url.host for q in mock_http["requests"]} == {"api.anthropic.com"}

    # the user switches the default to OpenAI: now OpenAI answers
    assert client.put("/api/ai/routes", headers=auth, json={"default": {"provider": "openai"}}).status_code == 200
    mock_http["requests"].clear()
    mock_http["handler"] = lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "from openai"}, "finish_reason": "stop"}]})
    r = client.post("/api/ai/run", headers=auth, json={"task": "action_plan", "site_id": site_id})
    assert r.json()["provider"] == "openai" and r.json()["output"] == "from openai"
    assert {q.url.host for q in mock_http["requests"]} == {"api.openai.com"}
    client.put("/api/ai/routes", headers=auth, json={"default": None})
    client.delete("/api/ai/providers/anthropic", headers=auth)
    client.delete("/api/ai/providers/openai", headers=auth)


def test_privacy_setting_blocks_hosted_providers(client, auth, mock_http):
    from app.db import session_scope
    from app.models import User
    from app.services.settings_store import get_setting, set_setting

    client.put("/api/ai/providers/anthropic", headers=auth, json={"api_key": CLAUDE_KEY})
    with session_scope() as db:
        user = db.query(User).filter(User.email == "owner@example.com").one()
        before = get_setting(db, "ai").get("allow_hosted_providers")
        set_setting(db, "ai", {"allow_hosted_providers": False})
        with pytest.raises(AIConfigError, match="Privacy settings"):
            manager.resolve(db, user, "titles", "anthropic")
        set_setting(db, "ai", {"allow_hosted_providers": True if before is None else before})
        assert manager.resolve(db, user, "titles", "anthropic")["provider"] == "anthropic"
    client.delete("/api/ai/providers/anthropic", headers=auth)
