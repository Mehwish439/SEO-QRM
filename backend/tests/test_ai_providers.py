"""Multi-provider AI layer. All HTTP is mocked (httpx.MockTransport): no live OpenAI/Groq/Gemini call is made by these tests."""
from __future__ import annotations

import json
import logging

import httpx
import pytest

from app.ai_providers import crypto, providers
from app.ai_providers.errors import (
    AIAuthError,
    AIConfigError,
    AIRateLimitError,
    AITokenLimitError,
    AIUnavailableError,
    redact,
)

OPENAI_KEY = "sk-test-openai-0123456789abcdef"
GROQ_KEY = "gsk_test0123456789abcdefghij"
GEMINI_KEY = "AIzaSyTest-0123456789abcdefghij"


@pytest.fixture
def mock_http(monkeypatch):
    """Route every provider call to ``state['handler']``; record requests and sleeps."""
    state: dict = {"requests": [], "sleeps": [], "handler": None}

    def handler(request: httpx.Request) -> httpx.Response:
        state["requests"].append(request)
        return state["handler"](request)

    def factory(timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout)

    async def fake_sleep(seconds: float) -> None:
        state["sleeps"].append(seconds)

    monkeypatch.setattr(providers, "make_client", factory)
    monkeypatch.setattr(providers, "_sleep", fake_sleep)
    return state


def _openai_ok(text="Hello"):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}]})


def _gemini_ok(text="Hi from Gemini"):
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}]})


# ----------------------------------------------------------------------------- request shapes
async def test_openai_request_shape(mock_http):
    mock_http["handler"] = lambda r: _openai_ok("answer")
    out = await providers.chat({"provider": "openai", "api_key": OPENAI_KEY, "model": "gpt-4o-mini"}, "sys", "prompt", max_tokens=300)
    assert out == "answer"
    req = mock_http["requests"][0]
    body = json.loads(req.content)
    assert str(req.url) == "https://api.openai.com/v1/chat/completions"
    assert req.headers["authorization"] == f"Bearer {OPENAI_KEY}"
    assert body["max_completion_tokens"] == 300 and "max_tokens" not in body and body["temperature"] == 0.3
    assert body["messages"][0] == {"role": "system", "content": "sys"}


async def test_openai_reasoning_models_get_no_temperature(mock_http):
    mock_http["handler"] = lambda r: _openai_ok()
    await providers.chat({"provider": "openai", "api_key": OPENAI_KEY, "model": "o3-mini"}, "s", "p")
    assert "temperature" not in json.loads(mock_http["requests"][0].content)


async def test_groq_uses_its_own_endpoint_and_max_tokens(mock_http):
    mock_http["handler"] = lambda r: _openai_ok()
    await providers.chat({"provider": "groq", "api_key": GROQ_KEY, "model": "llama-3.3-70b-versatile"}, "s", "p", max_tokens=99)
    req = mock_http["requests"][0]
    assert str(req.url) == "https://api.groq.com/openai/v1/chat/completions"
    assert json.loads(req.content)["max_tokens"] == 99


async def test_gemini_key_goes_in_header_never_in_url(mock_http):
    mock_http["handler"] = lambda r: _gemini_ok()
    out = await providers.chat({"provider": "gemini", "api_key": GEMINI_KEY, "model": "models/gemini-2.0-flash"}, "be brief", "hello")
    assert out == "Hi from Gemini"
    req = mock_http["requests"][0]
    assert str(req.url) == "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent"
    assert GEMINI_KEY not in str(req.url) and req.headers["x-goog-api-key"] == GEMINI_KEY
    body = json.loads(req.content)
    assert body["systemInstruction"]["parts"][0]["text"] == "be brief" and body["contents"][0]["parts"][0]["text"] == "hello"


async def test_gemini_blocked_prompt_and_truncation(mock_http):
    mock_http["handler"] = lambda r: httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})
    with pytest.raises(providers.AIError, match="blocked: SAFETY"):
        await providers.chat({"provider": "gemini", "api_key": GEMINI_KEY, "model": "gemini-2.0-flash"}, "s", "p")
    mock_http["handler"] = lambda r: httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "partial"}]}, "finishReason": "MAX_TOKENS"}]})
    out = await providers.chat({"provider": "gemini", "api_key": GEMINI_KEY, "model": "gemini-2.0-flash"}, "s", "p")
    assert out.startswith("partial") and "cut off" in out


@pytest.mark.parametrize("bad", ["", "../etc/passwd", "a b", "x" * 200, "gemini/../../v1", "model?key=1"])
async def test_model_names_are_validated(mock_http, bad):
    with pytest.raises(AIConfigError):
        await providers.chat({"provider": "gemini", "api_key": GEMINI_KEY, "model": bad or "  "}, "s", "p")
    assert mock_http["requests"] == []


async def test_missing_key_and_unknown_provider(mock_http):
    with pytest.raises(AIConfigError, match="No API key"):
        await providers.chat({"provider": "groq", "model": "x"}, "s", "p")
    with pytest.raises(AIConfigError, match="Unknown AI provider"):
        await providers.chat({"provider": "skynet", "api_key": "k" * 10}, "s", "p")


# ----------------------------------------------------------------------------- errors, rate limits, token limits
async def test_auth_error_is_typed_and_key_free(mock_http):
    mock_http["handler"] = lambda r: httpx.Response(401, json={"error": {"message": f"Incorrect API key provided: {OPENAI_KEY}"}})
    with pytest.raises(AIAuthError) as ei:
        await providers.chat({"provider": "openai", "api_key": OPENAI_KEY, "model": "gpt-4o-mini"}, "s", "p")
    assert OPENAI_KEY not in str(ei.value) and "rejected the API key" in str(ei.value)
    assert len(mock_http["requests"]) == 1  # authentication failures are not retried


async def test_rate_limit_is_retried_with_retry_after_then_succeeds(mock_http):
    calls = iter([httpx.Response(429, headers={"retry-after": "3"}, json={"error": {"message": "slow down"}}), _openai_ok("done")])
    mock_http["handler"] = lambda r: next(calls)
    out = await providers.chat({"provider": "groq", "api_key": GROQ_KEY, "model": "m"}, "s", "p")
    assert out == "done" and mock_http["sleeps"] == [3.0]


async def test_persistent_rate_limit_raises_with_retry_after(mock_http):
    mock_http["handler"] = lambda r: httpx.Response(429, headers={"retry-after": "7"}, json={"error": {"message": "limit"}})
    with pytest.raises(AIRateLimitError) as ei:
        await providers.chat({"provider": "groq", "api_key": GROQ_KEY, "model": "m"}, "s", "p")
    assert ei.value.retry_after == 7 and len(mock_http["requests"]) == providers.RETRIES + 1


async def test_exhausted_quota_is_not_retried(mock_http):
    mock_http["handler"] = lambda r: httpx.Response(429, json={"error": {"message": "You exceeded your current quota", "code": "insufficient_quota"}})
    with pytest.raises(AIRateLimitError, match="quota or credit"):
        await providers.chat({"provider": "openai", "api_key": OPENAI_KEY, "model": "gpt-4o-mini"}, "s", "p")
    assert len(mock_http["requests"]) == 1


async def test_token_limit_errors(mock_http):
    mock_http["handler"] = lambda r: httpx.Response(400, json={"error": {"message": "This model's maximum context length is 8192 tokens"}})
    with pytest.raises(AITokenLimitError):
        await providers.chat({"provider": "openai", "api_key": OPENAI_KEY, "model": "gpt-4o-mini"}, "s", "p")
    with pytest.raises(AITokenLimitError, match="too large to send"):  # refused locally, no request made
        mock_http["requests"].clear()
        await providers.chat({"provider": "openai", "api_key": OPENAI_KEY, "model": "gpt-4o-mini"}, "s", "x" * (providers.MAX_PROMPT_CHARS + 1))
    assert mock_http["requests"] == []


async def test_output_cut_off_by_token_limit(mock_http):
    mock_http["handler"] = lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "part"}, "finish_reason": "length"}]})
    assert "cut off" in await providers.chat({"provider": "openai", "api_key": OPENAI_KEY, "model": "gpt-4o-mini"}, "s", "p")


async def test_server_errors_and_network_failures_are_retried_then_reported(mock_http):
    mock_http["handler"] = lambda r: httpx.Response(503, text="down")
    with pytest.raises(AIUnavailableError):
        await providers.chat({"provider": "openai", "api_key": OPENAI_KEY, "model": "gpt-4o-mini"}, "s", "p")
    assert len(mock_http["requests"]) == providers.RETRIES + 1 and mock_http["sleeps"] == [1.0, 2.0]

    def boom(request):
        raise httpx.ConnectError(f"cannot connect with {GROQ_KEY}", request=request)

    mock_http["handler"] = boom
    with pytest.raises(AIUnavailableError) as ei:
        await providers.chat({"provider": "groq", "api_key": GROQ_KEY, "model": "m"}, "s", "p")
    assert GROQ_KEY not in str(ei.value)


def test_redact_removes_known_key_shapes():
    text = f"bad {OPENAI_KEY} and {GROQ_KEY} and {GEMINI_KEY} and Bearer abcdef123456789 and custom-secret-value"
    out = redact(text, "custom-secret-value")
    for secret in (OPENAI_KEY, GROQ_KEY, GEMINI_KEY, "abcdef123456789", "custom-secret-value"):
        assert secret not in out


# ----------------------------------------------------------------------------- connection test / model lists
async def test_connection_test_lists_models_for_each_provider(mock_http):
    def handler(r: httpx.Request):
        if "generativelanguage" in str(r.url):
            return httpx.Response(200, json={"models": [{"name": "models/gemini-2.0-flash", "supportedGenerationMethods": ["generateContent"]},
                                                       {"name": "models/embedding-001", "supportedGenerationMethods": ["embedContent"]}]})
        return httpx.Response(200, json={"data": [{"id": "model-b"}, {"id": "model-a"}]})

    mock_http["handler"] = handler
    g = await providers.check_connection({"provider": "gemini", "api_key": GEMINI_KEY, "model": "gemini-2.0-flash"})
    assert g["ok"] and g["models"] == ["gemini-2.0-flash"] and g["model_found"] is True
    o = await providers.check_connection({"provider": "openai", "api_key": OPENAI_KEY, "model": "gone"})
    assert o["ok"] and o["models"] == ["model-a", "model-b"] and o["model_found"] is False and "not in the provider's list" in o["message"]


async def test_connection_test_reports_failure_without_raising(mock_http):
    mock_http["handler"] = lambda r: httpx.Response(401, json={"error": {"message": "invalid"}})
    res = await providers.check_connection({"provider": "groq", "api_key": GROQ_KEY})
    assert res["ok"] is False and res["error_type"] == "AIAuthError" and GROQ_KEY not in json.dumps(res)


# ----------------------------------------------------------------------------- encryption
def test_encryption_round_trip_and_tamper():
    token = crypto.encrypt(OPENAI_KEY)
    assert OPENAI_KEY not in token and crypto.decrypt(token) == OPENAI_KEY
    assert crypto.decrypt(token[:-4] + "AAAA") is None and crypto.decrypt("") is None


# ----------------------------------------------------------------------------- API
@pytest.fixture
def second_user(client):
    r = client.post("/api/auth/register", json={"email": "ai-second@example.com", "password": "correct horse battery"})
    if r.status_code != 201:
        r = client.post("/api/auth/login", json={"email": "ai-second@example.com", "password": "correct horse battery"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_provider_crud_never_exposes_keys_and_stores_ciphertext(client, auth, mock_http, caplog):
    caplog.set_level(logging.DEBUG)
    r = client.put("/api/ai/providers/openai", headers=auth, json={"api_key": OPENAI_KEY, "model": "gpt-4o-mini"})
    try:
        assert r.status_code == 200 and OPENAI_KEY not in r.text and r.json()["has_key"] is True and r.json()["model"] == "gpt-4o-mini"
        listing = client.get("/api/ai/providers", headers=auth)
        assert OPENAI_KEY not in listing.text
        by_id = {p["id"]: p for p in listing.json()["providers"]}
        assert set(by_id) == {"openai", "groq", "gemini", "anthropic", "ollama", "openai_compatible"}
        assert by_id["openai"]["configured"] and not by_id["groq"]["configured"]
        from sqlalchemy import select

        from app.db import session_scope
        from app.models import AiCredential
        with session_scope() as db:
            stored = db.scalar(select(AiCredential.encrypted_key))
            assert OPENAI_KEY not in stored and crypto.decrypt(stored) == OPENAI_KEY
        mock_http["handler"] = lambda req: httpx.Response(401, json={"error": {"message": f"bad key {OPENAI_KEY}"}})
        t = client.post("/api/ai/providers/openai/test", headers=auth, json={})
        assert t.status_code == 200 and t.json()["ok"] is False and OPENAI_KEY not in t.text
        assert OPENAI_KEY not in caplog.text
    finally:
        assert client.delete("/api/ai/providers/openai", headers=auth).status_code == 204
    assert client.delete("/api/ai/providers/openai", headers=auth).status_code == 404


def test_key_validation_and_unconfigurable_providers(client, auth):
    assert client.put("/api/ai/providers/groq", headers=auth, json={"model": "x"}).status_code == 422  # first save needs a key
    assert client.put("/api/ai/providers/groq", headers=auth, json={"api_key": "has space in it"}).status_code == 422
    assert client.put("/api/ai/providers/groq", headers=auth, json={"api_key": GROQ_KEY, "model": "../x"}).status_code == 422
    assert client.put("/api/ai/providers/ollama", headers=auth, json={"api_key": GROQ_KEY}).status_code == 422  # endpoint is admin-only config
    assert client.put("/api/ai/providers/nope", headers=auth, json={"api_key": GROQ_KEY}).status_code == 404


def test_test_endpoint_can_check_a_key_before_saving(client, auth, mock_http):
    mock_http["handler"] = lambda r: httpx.Response(200, json={"data": [{"id": "llama-x"}]})
    res = client.post("/api/ai/providers/groq/test", headers=auth, json={"api_key": GROQ_KEY, "model": "llama-x"})
    assert res.status_code == 200 and res.json()["ok"] and res.json()["models"] == ["llama-x"] and GROQ_KEY not in res.text
    assert mock_http["requests"][0].headers["authorization"] == f"Bearer {GROQ_KEY}"
    assert client.get("/api/ai/providers", headers=auth).json()["providers"][1]["has_key"] is False  # nothing was stored


def test_providers_are_isolated_between_users(client, auth, second_user):
    client.put("/api/ai/providers/groq", headers=auth, json={"api_key": GROQ_KEY})
    try:
        other = {p["id"]: p for p in client.get("/api/ai/providers", headers=second_user).json()["providers"]}
        assert other["groq"]["has_key"] is False and other["groq"]["configured"] is False
        assert client.delete("/api/ai/providers/groq", headers=second_user).status_code == 404
        assert client.put("/api/ai/routes", headers=second_user, json={"default": {"provider": "groq"}}).status_code == 422
    finally:
        client.delete("/api/ai/providers/groq", headers=auth)


def test_non_admin_cannot_test_instance_providers(client, second_user):
    assert client.post("/api/ai/providers/ollama/test", headers=second_user, json={}).status_code == 403
    assert client.post("/api/ai/providers/openai_compatible/test", headers=second_user, json={}).status_code == 403


def test_routes_and_ai_run_use_the_routed_provider(client, auth, crawled, mock_http):
    client.put("/api/ai/providers/groq", headers=auth, json={"api_key": GROQ_KEY, "model": "llama-default"})
    client.put("/api/ai/providers/gemini", headers=auth, json={"api_key": GEMINI_KEY})
    try:
        routes = client.put("/api/ai/routes", headers=auth, json={"default": {"provider": "groq"},
                                                                  "tasks": {"explain_issue": {"provider": "gemini", "model": "gemini-2.0-flash"}}})
        assert routes.status_code == 200 and routes.json()["tasks"]["explain_issue"]["provider"] == "gemini"
        assert client.put("/api/ai/routes", headers=auth, json={"tasks": {"not_a_task": {"provider": "groq"}}}).status_code == 422
        assert client.put("/api/ai/routes", headers=auth, json={"default": {"provider": "openai"}}).status_code == 422  # not configured
        client.put("/api/ai/routes", headers=auth, json={"default": {"provider": "groq"}, "tasks": {"explain_issue": {"provider": "gemini", "model": "gemini-2.0-flash"}}})

        def handler(r: httpx.Request):
            return _gemini_ok("gemini says hi") if "generativelanguage" in str(r.url) else _openai_ok("groq says hi")

        mock_http["handler"] = handler
        body = {"task": "explain_issue", "crawl_id": crawled["crawl_id"], "rule_id": "redirect_loop"}
        r1 = client.post("/api/ai/run", headers=auth, json=body)
        assert r1.status_code == 200 and r1.json()["output"] == "gemini says hi" and r1.json()["provider"] == "gemini"
        assert GEMINI_KEY not in r1.text
        r2 = client.post("/api/ai/run", headers=auth, json={**body, "task": "prioritise_fixes", "rule_id": None})
        assert r2.json()["output"] == "groq says hi" and r2.json()["model"] == "llama-default"
        r3 = client.post("/api/ai/run", headers=auth, json={**body, "provider": "groq", "model": "override-model"})  # explicit override
        assert r3.json()["provider"] == "groq" and r3.json()["model"] == "override-model"
        assert json.loads(mock_http["requests"][-1].content)["model"] == "override-model"
        # deleting a provider also removes the routes that pointed at it
        client.delete("/api/ai/providers/gemini", headers=auth)
        assert "explain_issue" not in client.get("/api/ai/routes", headers=auth).json()["tasks"]
    finally:
        client.put("/api/ai/routes", headers=auth, json={})
        client.delete("/api/ai/providers/groq", headers=auth)
        client.delete("/api/ai/providers/gemini", headers=auth)


def test_ai_run_maps_provider_errors_to_http_status(client, auth, crawled, mock_http):
    client.put("/api/ai/providers/openai", headers=auth, json={"api_key": OPENAI_KEY})
    body = {"task": "prioritise_fixes", "crawl_id": crawled["crawl_id"], "provider": "openai"}
    try:
        mock_http["handler"] = lambda r: httpx.Response(429, headers={"retry-after": "11"}, json={"error": {"message": "rate"}})
        r = client.post("/api/ai/run", headers=auth, json=body)
        assert r.status_code == 429 and r.headers["retry-after"] == "11" and OPENAI_KEY not in r.text
        mock_http["handler"] = lambda r: httpx.Response(400, json={"error": {"message": "maximum context length exceeded"}})
        assert client.post("/api/ai/run", headers=auth, json=body).status_code == 400
        mock_http["handler"] = lambda r: httpx.Response(500, text="boom")
        assert client.post("/api/ai/run", headers=auth, json=body).status_code == 502
    finally:
        client.delete("/api/ai/providers/openai", headers=auth)


def test_legacy_instance_provider_still_works(client, auth, crawled, mock_http):
    """Existing installations configure Ollama/OpenAI-compatible under Settings; that path is unchanged."""
    client.put("/api/settings", headers=auth, json={"ai": {"provider": "openai_compatible", "base_url": "https://llm.example.com/v1", "model": "local-m", "api_key": "legacy-key-123"}})
    try:
        mock_http["handler"] = lambda r: _openai_ok("legacy ok")
        r = client.post("/api/ai/run", headers=auth, json={"task": "prioritise_fixes", "crawl_id": crawled["crawl_id"]})
        assert r.status_code == 200 and r.json()["output"] == "legacy ok" and r.json()["provider"] == "openai_compatible"
        assert str(mock_http["requests"][0].url) == "https://llm.example.com/v1/chat/completions"
    finally:
        client.put("/api/settings", headers=auth, json={"ai": {"provider": "none", "api_key": ""}})


# ----------------------------------------------------------------------------- Gemini specifics (mocked HTTP: not live verification)
async def test_gemini_default_model_is_not_a_retired_one():
    spec = providers.CATALOG["gemini"]
    assert not spec.default_model.startswith(providers.GEMINI_RETIRED)
    assert all(not m.startswith(providers.GEMINI_RETIRED) for m in spec.suggested_models)
    assert "gemini-2.0-flash" not in spec.suggested_models and "gemini-1.5-pro" not in spec.suggested_models


async def test_gemini_json_mode_and_thinking_headroom(mock_http):
    mock_http["handler"] = lambda r: _gemini_ok('{"ok": true}')
    await providers.chat({"provider": "gemini", "api_key": GEMINI_KEY, "model": "gemini-3.5-flash-lite"}, "s", "Return only JSON: {\"ok\": bool}", max_tokens=500)
    gen = json.loads(mock_http["requests"][0].content)["generationConfig"]
    assert gen["responseMimeType"] == "application/json"
    assert gen["maxOutputTokens"] == 500 + providers.GEMINI_THINKING_HEADROOM
    mock_http["handler"] = lambda r: _gemini_ok("plain")
    await providers.chat({"provider": "gemini", "api_key": GEMINI_KEY, "model": "gemini-3.5-flash-lite"}, "s", "Write a sentence.")
    assert "responseMimeType" not in json.loads(mock_http["requests"][1].content)["generationConfig"]


async def test_gemini_thought_parts_are_not_part_of_the_answer(mock_http):
    mock_http["handler"] = lambda r: httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "thinking...", "thought": True}, {"text": "Answer"}]},
                                                                               "finishReason": "STOP"}]})
    assert await providers.chat({"provider": "gemini", "api_key": GEMINI_KEY, "model": "gemini-3.6-flash"}, "s", "p") == "Answer"


async def test_gemini_reasoning_used_all_tokens_is_a_token_limit_error(mock_http):
    mock_http["handler"] = lambda r: httpx.Response(200, json={"candidates": [{"content": {"parts": []}, "finishReason": "MAX_TOKENS"}]})
    with pytest.raises(AITokenLimitError, match="internal reasoning"):
        await providers.chat({"provider": "gemini", "api_key": GEMINI_KEY, "model": "gemini-3.6-flash"}, "s", "p")


async def test_gemini_safety_block_and_malformed_response(mock_http):
    mock_http["handler"] = lambda r: httpx.Response(200, json={"candidates": [{"finishReason": "SAFETY"}]})
    with pytest.raises(providers.AIError, match="blocked: SAFETY"):
        await providers.chat({"provider": "gemini", "api_key": GEMINI_KEY, "model": "gemini-3.6-flash"}, "s", "p")
    mock_http["handler"] = lambda r: httpx.Response(200, text="<html>proxy error</html>")
    with pytest.raises(AIUnavailableError, match="not valid JSON"):
        await providers.chat({"provider": "gemini", "api_key": GEMINI_KEY, "model": "gemini-3.6-flash"}, "s", "p")


def _gemini_429(delay: str | None, message: str = "Resource has been exhausted (e.g. check quota)."):
    details = [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay}] if delay else []
    return httpx.Response(429, json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": message, "details": details}})


async def test_gemini_rate_limit_uses_retry_info_delay(mock_http):
    calls = iter([_gemini_429("3s", "You exceeded your current quota, please check your plan."), _gemini_ok("after wait")])
    mock_http["handler"] = lambda r: next(calls)
    out = await providers.chat({"provider": "gemini", "api_key": GEMINI_KEY, "model": "gemini-3.6-flash"}, "s", "p")
    assert out == "after wait" and mock_http["sleeps"] == [3.0]


async def test_gemini_long_retry_delay_is_reported_not_waited(mock_http):
    mock_http["handler"] = lambda r: _gemini_429("3600s")
    with pytest.raises(AIRateLimitError) as ei:
        await providers.chat({"provider": "gemini", "api_key": GEMINI_KEY, "model": "gemini-3.6-flash"}, "s", "p")
    assert ei.value.retry_after == 3600 and len(mock_http["requests"]) == 1 and GEMINI_KEY not in str(ei.value)


async def test_gemini_quota_without_retry_delay_is_not_retried(mock_http):
    mock_http["handler"] = lambda r: _gemini_429(None, "You exceeded your current quota, please check your plan and billing details.")
    with pytest.raises(AIRateLimitError, match="quota or credit"):
        await providers.chat({"provider": "gemini", "api_key": GEMINI_KEY, "model": "gemini-3.6-flash"}, "s", "p")
    assert len(mock_http["requests"]) == 1


async def test_gemini_model_list_is_paginated_and_suggests_an_available_model(mock_http):
    def handler(r: httpx.Request):
        assert GEMINI_KEY not in str(r.url)
        if "pageToken" not in str(r.url):
            return httpx.Response(200, json={"models": [{"name": "models/gemini-3.6-flash", "supportedGenerationMethods": ["generateContent"]},
                                                        {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]}],
                                             "nextPageToken": "p2"})
        return httpx.Response(200, json={"models": [{"name": "models/gemini-2.5-flash-lite", "supportedGenerationMethods": ["generateContent"]}]})
    mock_http["handler"] = handler
    res = await providers.check_connection({"provider": "gemini", "api_key": GEMINI_KEY, "model": "gemini-2.0-flash"})
    assert res["ok"] and res["models"] == ["gemini-2.5-flash-lite", "gemini-3.6-flash"]
    assert res["model_found"] is False and res["suggested_model"] == "gemini-3.6-flash" and "gemini-3.6-flash" in res["message"]


def test_preferred_model_falls_back_to_a_current_flash_model():
    assert providers.preferred_model("gemini", ["gemini-2.0-flash", "gemini-9-flash", "gemini-9-flash-preview-tts"]) == "gemini-9-flash"
    assert providers.preferred_model("gemini", []) is None


async def test_gemini_invalid_key_answer_400_is_an_auth_error(mock_http):
    # Google answers an invalid key with HTTP 400 INVALID_ARGUMENT / API_KEY_INVALID, not 401 (seen live on 2026-12-18)
    mock_http["handler"] = lambda r: httpx.Response(400, json={"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "API key not valid. Please pass a valid API key.",
                                                                         "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID"}]}})
    res = await providers.check_connection({"provider": "gemini", "api_key": GEMINI_KEY})
    assert res["ok"] is False and res["error_type"] == "AIAuthError" and GEMINI_KEY not in res["message"]


# ----------------------------------------------------------------------------- reported token usage (budgeting compares estimates with it)
async def test_reported_usage_is_captured_per_provider(mock_http):
    from app.ai_providers import usage
    mock_http["handler"] = lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                                                              "usage": {"prompt_tokens": 3813, "completion_tokens": 2586}})
    await providers.chat({"provider": "groq", "api_key": GROQ_KEY, "model": "openai/gpt-oss-120b"}, "s", "p")
    assert usage.last.get() == {"prompt_tokens": 3813, "completion_tokens": 2586, "finish": "stop"}
    mock_http["handler"] = lambda r: httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "hi"}]}, "finishReason": "STOP"}],
                                                              "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 7}})
    await providers.chat({"provider": "gemini", "api_key": GEMINI_KEY, "model": "gemini-2.0-flash"}, "s", "p")
    assert usage.last.get() == {"prompt_tokens": 120, "completion_tokens": 7, "finish": "STOP"}
    mock_http["handler"] = lambda r: _openai_ok()  # no usage reported: nothing is assumed
    await providers.chat({"provider": "groq", "api_key": GROQ_KEY, "model": "x"}, "s", "p")
    assert usage.last.get() is None
