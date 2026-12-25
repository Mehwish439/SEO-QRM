"""AI provider reliability: quota parsing, provider health (pauses and recovery), fallback chains that skip the same provider, separate
handling of 401 / 429 / 5xx / configuration errors, key rotation, the generation test and every task route. No live provider calls."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from app.ai_providers import health, manager, providers
from app.ai_providers.errors import AIAuthError, AIConfigError, AIProvidersExhausted, AIRateLimitError, AIUnavailableError
from app.db import session_scope
from app.integrations import ai
from tests.test_ai_providers import GEMINI_KEY, GROQ_KEY, mock_http  # noqa: F401 - fixture
from tests.test_stage1 import _chat, _runs, _user

ANTHROPIC_KEY = "sk-ant-test-0123456789abcdefghij"
GROQ_TPD = {"error": {"message": "Rate limit reached for model `openai/gpt-oss-120b` in organization `org_test` service tier `on_demand` on tokens per "
                                 "day (TPD): Limit 200000, Used 196188, Requested 7895. Please try again in 29m23.856s. Need more tokens?",
                      "type": "tokens", "code": "rate_limit_exceeded"}}


def _tpd_error() -> AIRateLimitError:
    return AIRateLimitError("Groq is rate limiting requests (tokens per day).", 1763.9, "tokens per day", quota=True)


@pytest.fixture(scope="module")
def routed_user(client, auth):  # noqa: ARG001 - the session owner (first user, administrator) must exist first
    r = client.post("/api/auth/register", json={"email": "fallback-routing@example.com", "password": "correct horse battery"})
    assert r.status_code == 201, r.text
    from app.models import User
    with session_scope() as db:
        user = db.query(User).filter(User.email == "fallback-routing@example.com").one()
        manager.save_credential(db, user, "groq", GROQ_KEY, "openai/gpt-oss-120b")
        manager.save_credential(db, user, "gemini", GEMINI_KEY, "gemini-3.5-flash")
        manager.save_credential(db, user, "anthropic", ANTHROPIC_KEY, "claude-opus-5-5")
        db.commit()
        tasks = set(ai.TASKS)
        manager.set_routes(db, user, {"provider": "groq", "model": None}, {}, tasks)
        db.commit()
        for t in ai.TASKS:  # like the live project: every task's own fallback is the routed provider itself
            manager.set_fallback(db, user, t, "groq", None, True, tasks)
        manager.set_fallback(db, user, manager.DEFAULT_TASK, "gemini", None, True, tasks | {manager.DEFAULT_TASK})
        uid = user.id
    yield {"id": uid, "auth": {"Authorization": f"Bearer {r.json()['access_token']}"}}
    # leave no stored keys behind for later test modules (some read the only credential row in the test database)
    from app.models import AiCredential
    with session_scope() as db:
        db.query(AiCredential).filter(AiCredential.owner_id == uid).delete()
        db.commit()


def _resolve(uid, task="titles"):
    with session_scope() as db:
        return manager.resolve(db, _user(db, uid), task)


# ------------------------------------------------------------------------------------------------ quota parsing (real HTTP code)
async def test_groq_daily_token_limit_is_parsed_and_not_retried(mock_http):  # noqa: F811
    mock_http["handler"] = lambda r: httpx.Response(429, json=GROQ_TPD)
    with pytest.raises(AIRateLimitError) as e:
        await providers.chat({"provider": "groq", "api_key": GROQ_KEY, "model": "openai/gpt-oss-120b"}, "s", "p")
    assert e.value.category == "tokens per day" and e.value.quota and round(e.value.retry_after) == 1764
    assert "(tokens per day)" in str(e.value) and GROQ_KEY not in str(e.value)
    assert len(mock_http["requests"]) == 1 and mock_http["sleeps"] == []  # a 29-minute wait is reported, not retried (no extra quota used)


async def test_short_rate_limits_are_retried_inside_the_request(mock_http):  # noqa: F811
    answers = iter([httpx.Response(429, headers={"retry-after": "2"}, json={"error": {"message": "requests per minute"}}),
                    httpx.Response(200, json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]},
                                   headers={"x-ratelimit-limit-requests": "100", "x-ratelimit-remaining-requests": "98"})])
    mock_http["handler"] = lambda r: next(answers)
    assert await providers.chat({"provider": "groq", "api_key": GROQ_KEY, "model": "m"}, "s", "p") == "ok"
    assert mock_http["sleeps"] == [2.0]
    lim = providers.last_limits.get()
    assert lim["requests_window"] == "requests per day" and lim["headers"]["x-ratelimit-remaining-requests"] == "98"


# ------------------------------------------------------------------------------------------------ routing review (all task routes)
def test_same_provider_fallbacks_are_skipped_and_the_default_fallback_covers_every_task(client, routed_user):
    review = client.get("/api/ai/fallbacks", headers=routed_user["auth"]).json()["review"]
    assert len(review) == len(ai.TASKS)
    for r in review:
        assert r["primary"]["provider"] == "groq" and r["primary"]["model"] == "openai/gpt-oss-120b"
        assert r["fallbacks"] == [{"provider": "gemini", "model": "gemini-3.5-flash"}], r
        assert r["state"] == "ok" and "same provider and account" in r["note"]
        assert isinstance(r["label"], str) and r["label"] == ai.TASKS[r["task"]]["label"]  # text, never the task definition object
    cfg = _resolve(routed_user["id"])
    assert [f["provider"] for f in cfg["_fallbacks"]] == ["gemini"] and cfg["_fallback"]["provider"] == "gemini"


def test_without_a_usable_fallback_the_review_says_so(client, routed_user):
    h = routed_user["auth"]
    assert client.put("/api/ai/fallbacks/*", headers=h, json={"provider": None}).status_code == 200
    try:
        r = next(x for x in client.get("/api/ai/fallbacks", headers=h).json()["review"] if x["task"] == "titles")
        assert r["state"] == "misconfigured" and r["fallbacks"] == []
    finally:
        assert client.put("/api/ai/fallbacks/*", headers=h, json={"provider": "gemini", "enabled": True}).status_code == 200


# ------------------------------------------------------------------------------------------------ 429: fallback, pause, recovery
def test_rate_limited_provider_falls_back_is_paused_and_recovers(routed_user, monkeypatch):
    uid = routed_user["id"]
    chat, calls = _chat({"groq": _tpd_error(), "gemini": '{"title": "From Gemini"}'})
    monkeypatch.setattr(providers, "chat", chat)
    cfg = _resolve(uid)
    assert asyncio.run(ai.complete(cfg, "Return only JSON.")) == '{"title": "From Gemini"}'
    assert (cfg["provider"], cfg["model"], cfg["_fell_back_from"]) == ("gemini", "gemini-3.5-flash", "groq:openai/gpt-oss-120b")
    first, second = _runs(uid, "titles")[-2:]
    assert (first["provider"], first["status"], first["error_kind"]) == ("groq", "error", "AIRateLimitError")
    assert (second["provider"], second["model"], second["status"], second["fallback_of"]) == ("gemini", "gemini-3.5-flash", "ok", first["uid"])
    snap = health.snapshot(uid, "groq")
    assert snap["status"] == "rate_limited" and snap["blocked"]["reason"] == "rate_limited"
    assert snap["rate_limit"]["category"] == "tokens per day" and snap["rate_limit"]["reset_at"] and snap["rate_limit"]["quota_exhausted"]

    # while paused, Groq is not asked again (no quota spent, no wait): the fallback answers straight away
    calls.clear()
    cfg = _resolve(uid)
    assert asyncio.run(ai.complete(cfg, "Return only JSON.")) == '{"title": "From Gemini"}'
    assert [c["provider"] for c in calls] == ["gemini"]
    assert cfg["_attempts"][0] == {"provider": "groq", "model": "openai/gpt-oss-120b", "outcome": "skipped", "reason": "rate_limited",
                                   "message": cfg["_attempts"][0]["message"]} and "not called" in cfg["_attempts"][0]["message"]

    # after the reset time Groq is tried again, and a success clears its status
    later = health.now() + 1800
    monkeypatch.setattr(health, "now", lambda: later)
    chat, calls = _chat({"groq": '{"title": "From Groq"}', "gemini": "unused"})
    monkeypatch.setattr(providers, "chat", chat)
    cfg = _resolve(uid)
    assert asyncio.run(ai.complete(cfg, "Return only JSON.")) == '{"title": "From Groq"}'
    assert [c["provider"] for c in calls] == ["groq"] and health.snapshot(uid, "groq")["status"] == "ok"


def test_paused_provider_without_fallback_answers_429_at_once(client, routed_user, monkeypatch):
    uid = routed_user["id"]
    health.record_error(uid, "groq", "openai/gpt-oss-120b", _tpd_error())
    chat, calls = _chat({"groq": "unused"})
    monkeypatch.setattr(providers, "chat", chat)
    with session_scope() as db:
        explicit = manager.resolve(db, _user(db, uid), "titles", "groq")  # an explicit provider choice gets no fallback
    with pytest.raises(AIRateLimitError) as e:
        asyncio.run(ai.complete(explicit, "x"))
    assert calls == [] and "not called" in str(e.value) and "tokens per day" in str(e.value) and e.value.retry_after > 1000


# ------------------------------------------------------------------------------------------------ 401 / 5xx / config errors
def test_rejected_key_uses_the_fallback_but_does_not_pause_the_provider(routed_user, monkeypatch):
    uid = routed_user["id"]
    chat, calls = _chat({"groq": AIAuthError("Groq rejected the API key (HTTP 401)."), "gemini": "From Gemini"})
    monkeypatch.setattr(providers, "chat", chat)
    assert asyncio.run(ai.complete(_resolve(uid), "x")) == "From Gemini"
    assert health.snapshot(uid, "groq")["status"] == "auth_failed" and health.blocked(uid, "groq") is None
    calls.clear()
    asyncio.run(ai.complete(_resolve(uid), "x"))
    assert [c["provider"] for c in calls] == ["groq", "gemini"]  # asked again: a 403 can concern one model, and costs no quota


def test_server_errors_fall_back_and_configuration_errors_do_not(routed_user, monkeypatch):
    uid = routed_user["id"]
    monkeypatch.setattr(providers, "chat", _chat({"groq": AIUnavailableError("Groq is temporarily unavailable (HTTP 503)."), "gemini": "ok"})[0])
    assert asyncio.run(ai.complete(_resolve(uid), "x")) == "ok" and health.blocked(uid, "groq") is None
    chat, calls = _chat({"groq": AIConfigError("Groq does not know this model (HTTP 404)."), "gemini": "must not be used"})
    monkeypatch.setattr(providers, "chat", chat)
    with pytest.raises(AIConfigError):
        asyncio.run(ai.complete(_resolve(uid), "x"))
    assert [c["provider"] for c in calls] == ["groq"]


# ------------------------------------------------------------------------------------------------ every provider failing
def test_all_providers_failing_is_reported_and_nothing_is_generated(client, routed_user, monkeypatch):
    uid, h = routed_user["id"], routed_user["auth"]
    assert client.put("/api/ai/fallbacks/titles", headers=h, json={"provider": "anthropic", "enabled": True}).status_code == 200
    try:
        cfg = _resolve(uid)
        assert [f["provider"] for f in cfg["_fallbacks"]] == ["anthropic", "gemini"]  # the task's own fallback first, then all tasks'
        chat, calls = _chat({"groq": _tpd_error(), "anthropic": AIAuthError("Anthropic Claude rejected the API key (HTTP 401)."),
                             "gemini": AIUnavailableError("Google Gemini is temporarily unavailable (HTTP 503).")})
        monkeypatch.setattr(providers, "chat", chat)
        before = len(_runs(uid, "titles"))
        with pytest.raises(AIProvidersExhausted) as e:
            asyncio.run(ai.complete(cfg, "x"))
        msg = str(e.value)
        assert "nothing was generated" in msg and "fallback provider also failed" in msg
        assert "tokens per day" in msg and "HTTP 401" in msg and "HTTP 503" in msg
        assert [a["provider"] for a in e.value.attempts] == ["groq", "anthropic", "gemini"] and e.value.status_code == 503
        new = _runs(uid, "titles")[before:]
        assert [r["status"] for r in new] == ["error", "error", "error"] and all(r["output"] is None for r in new)
        assert [c["provider"] for c in calls] == ["groq", "anthropic", "gemini"]
    finally:
        client.put("/api/ai/fallbacks/titles", headers=h, json={"provider": "groq", "enabled": True})


# ------------------------------------------------------------------------------------------------ key rotation and the generation test
def test_saving_a_new_key_clears_stale_health_and_is_used_at_once(client, routed_user):
    uid, h = routed_user["id"], routed_user["auth"]
    health.record_error(uid, "groq", "openai/gpt-oss-120b", _tpd_error())
    assert health.blocked(uid, "groq")
    new_key = "gsk_rotated0123456789abcdefghij"
    r = client.put("/api/ai/providers/groq", headers=h, json={"api_key": new_key, "model": "openai/gpt-oss-120b"})
    assert r.status_code == 200 and new_key not in r.text and GROQ_KEY not in r.text
    assert r.json()["health"]["status"] == "unknown" and r.json()["health"]["blocked"] is None
    assert r.json()["model_in_use"] == "openai/gpt-oss-120b"
    assert _resolve(uid)["api_key"] == new_key  # read from the database on every request: no cached old key
    with session_scope() as db:
        manager.save_credential(db, _user(db, uid), "groq", GROQ_KEY, "openai/gpt-oss-120b")
        db.commit()


def test_generation_test_distinguishes_connection_from_generation(client, routed_user, mock_http):  # noqa: F811
    h = routed_user["auth"]

    def handler(req):
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "openai/gpt-oss-120b"}, {"id": "llama-3.1-8b-instant"}]})
        return httpx.Response(429, json=GROQ_TPD)
    mock_http["handler"] = handler
    r = client.post("/api/ai/providers/groq/test", headers=h, json={"generate": True})
    body = r.json()
    assert r.status_code == 200 and body["ok"] is True and body["model"] == "openai/gpt-oss-120b"
    gen = body["generation"]
    assert gen["ok"] is False and gen["status_code"] == 429 and gen["rate_limit"]["category"] == "tokens per day"
    assert body["health"]["connection"]["ok"] is True and body["health"]["generation"]["ok"] is False
    assert body["health"]["connection"]["tested_at"] and body["health"]["rate_limit"]["reset_at"]
    assert GROQ_KEY not in r.text
    listed = {p["id"]: p for p in client.get("/api/ai/providers", headers=h).json()["providers"]}["groq"]
    assert listed["health"]["status"] == "rate_limited" and GROQ_KEY not in str(listed)

    mock_http["handler"] = lambda req: (httpx.Response(200, json={"data": [{"id": "openai/gpt-oss-120b"}]}) if req.url.path.endswith("/models") else
                                        httpx.Response(200, json={"choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}]},
                                                       headers={"x-ratelimit-limit-tokens": "8000", "x-ratelimit-remaining-tokens": "7917"}))
    health.clear(routed_user["id"], "groq")
    body = client.post("/api/ai/providers/groq/test", headers=h, json={"generate": True}).json()
    assert body["generation"]["ok"] is True and body["generation"]["limits"]["tokens_window"] == "tokens per minute"
    import json as _json
    sent = [_json.loads(r.content) for r in mock_http["requests"] if r.url.path.endswith("/chat/completions")][-1]
    assert sent["max_tokens"] >= 256  # reasoning models (openai/gpt-oss-120b) need room before they write the one-word answer
    assert body["health"]["status"] == "ok" and body["health"]["generation"]["checked_at"]


def test_a_pasted_unsaved_key_does_not_change_the_saved_providers_health(client, routed_user, mock_http):  # noqa: F811
    mock_http["handler"] = lambda req: httpx.Response(401, json={"error": {"message": "Invalid API Key"}})
    body = client.post("/api/ai/providers/groq/test", headers=routed_user["auth"], json={"api_key": "gsk_pasted0123456789abcdef"}).json()
    assert body["ok"] is False and body["health"] is None and "gsk_pasted" not in str(body)
    assert health.snapshot(routed_user["id"], "groq")["status"] == "unknown"
