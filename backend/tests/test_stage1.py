"""Stage 1: migration 0012, AI run records, optional per-task fallback and the website knowledge profile.

No live AI provider is called: ``providers.chat`` is replaced. No website is changed.
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import select, text

from app.ai_providers import manager, providers, runs
from app.ai_providers.errors import AIAuthError, AIConfigError, AIUnavailableError
from app.db import SessionLocal, session_scope
from app.integrations import ai
from app.models import AiRun, OptChange, SiteProfile, User
from tests.conftest import wait_for_job

OPENAI_KEY = "sk-test-openai-0123456789abcdef"
GROQ_KEY = "gsk_test0123456789abcdefghij"


# ============================================================================ migration 0012
def test_migration_0012_is_additive_and_reversible():
    backend = Path(__file__).resolve().parents[1]
    tmp = tempfile.mkdtemp(prefix="seotk-mig12-")
    db_path = Path(tmp) / "m.db"
    env = {**os.environ, "SEO_DATA_DIR": tmp, "SEO_DATABASE_URL": f"sqlite:///{db_path.as_posix()}"}

    def alembic(cmd: str, rev: str) -> None:
        code = ("from alembic.config import Config\nfrom alembic import command\n"
                f"c = Config('alembic.ini'); c.set_main_option('script_location', 'alembic'); command.{cmd}(c, '{rev}')")
        subprocess.run([sys.executable, "-c", code], cwd=backend, env=env, check=True, capture_output=True)

    alembic("upgrade", "0011")
    con = sqlite3.connect(db_path)
    con.execute("insert into users (id, email, password_hash, is_admin, is_active, created_at) values (1, 'a@b.c', 'x', 1, 1, '2026-01-01')")
    con.execute("insert into sites (id, owner_id, name, url, domain, crawl_config, created_at) values (1, 1, 'S', 'https://s.test/', 's.test', '{}', '2026-01-01')")
    con.execute("insert into opt_changes (id, site_id, url, element, original_value, proposed_value, rationale, details, high_impact, status, source, ai_provider,"
                " baseline, created_at, updated_at, version, approved_version) values (17, 1, 'https://s.test/', 'title', 'Old', 'New', 'r', '{}', 0, 'approved', 'ai',"
                " 'ollama:x', '{}', '2026-01-01', '2026-01-01', 1, 1)")
    con.commit()
    before = con.execute("select * from opt_changes").fetchall()
    con.close()

    alembic("upgrade", "head")
    con = sqlite3.connect(db_path)
    assert con.execute("select version_num from alembic_version").fetchone() == ("0012",)
    assert {"ai_runs", "ai_task_fallbacks", "site_profiles"} <= {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
    after = con.execute("select * from opt_changes").fetchall()
    assert after == [before[0] + (None, None, None)]  # existing values untouched, the three new columns empty
    con.close()

    alembic("downgrade", "0011")
    con = sqlite3.connect(db_path)
    assert con.execute("select * from opt_changes").fetchall() == before
    assert not {"ai_runs", "ai_task_fallbacks", "site_profiles"} & {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
    con.close()


# ============================================================================ helpers
@pytest.fixture(scope="module")
def stage_user(client):
    r = client.post("/api/auth/register", json={"email": "stage1@example.com", "password": "correct horse battery"})
    assert r.status_code == 201, r.text
    with session_scope() as db:
        user = db.query(User).filter(User.email == "stage1@example.com").one()
        manager.save_credential(db, user, "openai", OPENAI_KEY, "gpt-4o-mini")
        manager.save_credential(db, user, "groq", GROQ_KEY, "llama-3.3-70b-versatile")
        db.commit()
        uid = user.id
    return {"id": uid, "auth": {"Authorization": f"Bearer {r.json()['access_token']}"}}


def _user(db, uid):
    return db.get(User, uid)


def _runs(uid, task=None):
    with session_scope() as db:
        q = select(AiRun).where(AiRun.owner_id == uid)
        if task:
            q = q.where(AiRun.task == task)
        return [{"uid": r.run_uid, "provider": r.provider, "model": r.model, "status": r.status, "pv": r.prompt_version, "fallback_of": r.fallback_of,
                 "error_kind": r.error_kind, "error": r.error, "validation": r.validation, "output": r.output}
                for r in db.scalars(q.order_by(AiRun.id))]


def _chat(behaviour: dict):
    """A fake ``providers.chat``: behaviour maps provider id -> answer text or an exception instance."""
    calls = []

    async def chat(cfg, system, prompt, max_tokens=2048):
        calls.append({"provider": cfg.get("provider"), "keys": sorted(cfg)})
        v = behaviour[cfg["provider"]]
        if isinstance(v, Exception):
            raise v
        return v

    return chat, calls


# ============================================================================ AI run records
def test_every_ai_call_is_recorded_with_provider_model_prompt_version_and_validation(stage_user, monkeypatch):
    chat, calls = _chat({"openai": 'Here: {"title": "A"}'})
    monkeypatch.setattr(providers, "chat", chat)
    uid = stage_user["id"]
    with session_scope() as db:
        cfg = manager.resolve(db, _user(db, uid), "page_optimizer", "openai")
    out = asyncio.run(ai.complete(cfg, "Write a title. Return only JSON as specified."))
    assert out.startswith("Here")
    assert all(not k.startswith("_") for k in calls[0]["keys"])  # private routing keys never reach the provider
    r = _runs(uid, "page_optimizer")[-1]
    assert (r["provider"], r["model"], r["status"], r["pv"]) == ("openai", "gpt-4o-mini", "ok", "page_optimizer/v1")
    assert r["validation"] == {"checks": {"non_empty": True, "complete": True, "json_parses": True}, "passed": True}
    assert r["output"].startswith("Here")

    # a failed call is recorded too, without the key
    monkeypatch.setattr(providers, "chat", _chat({"openai": AIAuthError(f"OpenAI rejected the key {OPENAI_KEY}")})[0])
    with pytest.raises(AIAuthError):
        asyncio.run(ai.complete(cfg, "Explain."))
    r = _runs(uid, "page_optimizer")[-1]
    assert (r["status"], r["error_kind"]) == ("error", "AIAuthError") and OPENAI_KEY not in r["error"]

    # a JSON task whose answer is not JSON fails validation
    monkeypatch.setattr(providers, "chat", _chat({"openai": "Sorry, I cannot."})[0])
    asyncio.run(ai.complete(cfg, "Reply with one compact JSON object only, no prose."))
    assert _runs(uid, "page_optimizer")[-1]["validation"]["passed"] is False


def test_runs_api_lists_only_own_runs_and_never_returns_keys(client, auth, stage_user):
    r = client.get("/api/ai/runs", headers=stage_user["auth"])
    assert r.status_code == 200 and r.json()["total"] >= 1
    assert OPENAI_KEY not in r.text and "output" not in r.json()["items"][0]
    uid = r.json()["items"][0]["run_uid"]
    assert "output" in client.get(f"/api/ai/runs/{uid}", headers=stage_user["auth"]).json()
    assert client.get(f"/api/ai/runs/{uid}", headers=auth).status_code == 404  # another account
    assert all(i["run_uid"] != uid for i in client.get("/api/ai/runs", headers=auth).json()["items"])


def test_annotate_adds_caller_checks():
    info = runs.record({"provider": "openai", "model": "m", "_task": "site_profile"}, system="s", prompt="p", answer='{"a": 1}', error=None,
                       started=__import__("datetime").datetime.utcnow())
    runs.annotate(info["run_uid"], {"schema_valid": False})
    with session_scope() as db:
        v = db.scalar(select(AiRun).where(AiRun.run_uid == info["run_uid"])).validation
    assert v["checks"]["schema_valid"] is False and v["passed"] is False


def test_record_waits_when_the_database_is_busy_instead_of_failing():
    """Another session holds a write lock while the AI answers (as some jobs do): the record is written right after."""
    async def scenario():
        holder = SessionLocal()
        holder.execute(text("insert into settings (key, value, updated_at) values ('stage1-lock', '{}', '2026-01-01')"))  # opens a write transaction
        info = runs.record({"provider": "openai", "model": "m", "_task": "unrouted"}, system="s", prompt="p", answer="x", error=None,
                           started=__import__("datetime").datetime.utcnow())
        assert any(p["run_uid"] == info["run_uid"] for p in runs._pending)  # noqa: SLF001
        holder.rollback()
        holder.close()
        for _ in range(30):
            await asyncio.sleep(0.5)
            if not runs._pending:  # noqa: SLF001
                break
        return info

    info = asyncio.run(scenario())
    with session_scope() as db:
        assert db.scalar(select(AiRun).where(AiRun.run_uid == info["run_uid"])) is not None


# ============================================================================ fallback
def test_fallback_is_off_by_default(stage_user, monkeypatch):
    monkeypatch.setattr(providers, "chat", _chat({"openai": AIUnavailableError("down"), "groq": "should not be used"})[0])
    uid = stage_user["id"]
    with session_scope() as db:
        manager.set_routes(db, _user(db, uid), {"provider": "openai", "model": None}, {}, set(ai.TASKS))
        db.commit()
        cfg = manager.resolve(db, _user(db, uid), "titles")
    assert "_fallback" not in cfg
    with pytest.raises(AIUnavailableError):
        asyncio.run(ai.complete(cfg, "x"))


def test_enabled_fallback_answers_when_the_routed_provider_fails(client, stage_user, monkeypatch):
    chat, calls = _chat({"openai": AIUnavailableError("OpenAI is down"), "groq": "From Groq"})
    monkeypatch.setattr(providers, "chat", chat)
    uid, h = stage_user["id"], stage_user["auth"]
    r = client.put("/api/ai/fallbacks/titles", headers=h, json={"provider": "groq", "model": None, "enabled": True})
    assert r.status_code == 200, r.text
    assert client.get("/api/ai/fallbacks", headers=h).json()["fallbacks"]["titles"]["enabled"] is True
    with session_scope() as db:
        cfg = manager.resolve(db, _user(db, uid), "titles")
    assert cfg["_fallback"]["provider"] == "groq"
    assert asyncio.run(ai.complete(cfg, "x")) == "From Groq"
    assert f"{cfg['provider']}:{cfg['model']}" == "groq:llama-3.3-70b-versatile"  # the caller's label names who answered
    assert cfg["_fell_back_from"] == "openai:gpt-4o-mini"
    first, second = _runs(uid, "titles")[-2:]
    assert (first["provider"], first["status"]) == ("openai", "error")
    assert (second["provider"], second["status"], second["fallback_of"]) == ("groq", "ok", first["uid"])

    # configuration errors and explicit provider choices never use the fallback
    with session_scope() as db:
        explicit = manager.resolve(db, _user(db, uid), "titles", "openai")
    assert "_fallback" not in explicit
    monkeypatch.setattr(providers, "chat", _chat({"openai": AIConfigError("bad model"), "groq": "no"})[0])
    with session_scope() as db:
        cfg = manager.resolve(db, _user(db, uid), "titles")
    with pytest.raises(AIConfigError):
        asyncio.run(ai.complete(cfg, "x"))

    # both failing: one error naming both, both runs recorded
    monkeypatch.setattr(providers, "chat", _chat({"openai": AIUnavailableError("down"), "groq": AIUnavailableError("also down")})[0])
    with session_scope() as db:
        cfg = manager.resolve(db, _user(db, uid), "titles")
    with pytest.raises(Exception, match="fallback provider also failed"):
        asyncio.run(ai.complete(cfg, "x"))
    assert [r["status"] for r in _runs(uid, "titles")[-2:]] == ["error", "error"]


def test_fallback_gets_the_same_privacy_check(client, stage_user, monkeypatch):
    from app.services.settings_store import get_setting, set_setting

    uid = stage_user["id"]
    with session_scope() as db:
        before = get_setting(db, "ai").get("allow_hosted_providers")
        set_setting(db, "ai", {"allow_hosted_providers": False})
        try:
            # the hosted primary itself is refused, so nothing is sent anywhere
            with pytest.raises(AIConfigError, match="Privacy"):
                manager.resolve(db, _user(db, uid), "titles")
            cfg = {"provider": "ollama", "model": "llama3.1", "_task": "titles", "_owner_id": uid}
            manager._attach_fallback(db, _user(db, uid), "titles", cfg)  # noqa: SLF001 - local primary, hosted fallback
            assert "_fallback" not in cfg and "Privacy" in cfg["_fallback_error"]
        finally:
            set_setting(db, "ai", {"allow_hosted_providers": True if before is None else before})
    assert client.put("/api/ai/fallbacks/not_a_task", headers=stage_user["auth"], json={"provider": "groq", "enabled": True}).status_code == 422
    assert client.put("/api/ai/fallbacks/titles", headers=stage_user["auth"], json={"provider": "gemini", "enabled": True}).status_code == 422  # no key
    assert client.put("/api/ai/fallbacks/titles", headers=stage_user["auth"], json={"provider": None}).json()["fallback"] is None


def test_change_fields_link_a_suggestion_to_its_run(stage_user, monkeypatch):
    monkeypatch.setattr(providers, "chat", _chat({"openai": "ok"})[0])
    uid = stage_user["id"]

    async def go():
        with session_scope() as db:
            cfg = manager.resolve(db, _user(db, uid), "page_optimizer", "openai")
        await ai.complete(cfg, "x")
        return runs.change_fields()

    f = asyncio.run(go())
    assert f["ai_model"] == "gpt-4o-mini" and f["prompt_version"] == "page_optimizer/v1" and len(f["ai_run_uid"]) == 36
    assert {"ai_model", "prompt_version", "ai_run_uid"} <= set(OptChange.__table__.columns.keys())


# ============================================================================ website knowledge profile
def _ai_answer(base: str) -> str:
    import json

    return json.dumps({
        "business_name": None,
        "services": [{"value": "SEO audits", "url": base + "/", "quote": "Test Website for SEO Audits"},          # on the page: fact
                     {"value": "Plumbing repair", "url": base + "/", "quote": "We repair pipes across the city"}],  # invented: assumption
        "audience": [{"value": "Small business owners", "url": base + "/thin", "quote": "Only a few words here."}],  # interpretation
        "locations": [{"value": "London", "url": "http://other.test/", "quote": "London"}],                         # URL not crawled
        "products": [], "brand_voice": "Plain and technical", "not_stated": ["opening hours"],
    })


def test_profile_separates_facts_from_assumptions_with_sources(client, auth, crawled, monkeypatch):
    site_id, base = crawled["site"]["id"], crawled["base"]
    with session_scope() as db:
        owner = db.query(User).filter(User.email == "owner@example.com").one()
        oid = owner.id

    def fake_resolve(db, user, task, provider=None, model=None):
        return {"provider": "openai", "model": "gpt-4o-mini", "api_key": OPENAI_KEY, "_task": task, "_owner_id": oid}

    monkeypatch.setattr(manager, "resolve", fake_resolve)
    monkeypatch.setattr(providers, "chat", _chat({"openai": _ai_answer(base)})[0])
    r = client.post(f"/api/sites/{site_id}/profile/build", headers=auth, json={"use_ai": True})
    assert r.status_code == 202, r.text
    job = wait_for_job(client, auth, r.json()["job_id"])
    assert job["status"] == "completed" and "error" not in job["result"], job
    prof = client.get(f"/api/sites/{site_id}/profile", headers=auth).json()["profile"]
    secs = prof["profile"]["sections"]

    def find(sec, value):
        return next(i for i in secs[sec] if i["value"] == value)

    name = find("business", "Fixture Co")
    assert name["kind"] == "fact" and name["origin"] == "schema" and name["sources"][0]["url"].startswith(base)
    seo = find("services", "SEO audits")
    # a service read from the website (here: an AI quote checked on the page) is *detected*, never verified until the owner says so
    assert seo["kind"] == "detected" and seo["origin"] == "ai_verified" and seo["sources"][0] == {"url": base + "/", "quote": "Test Website for SEO Audits"}
    assert 0 < seo["confidence"] < 1
    assert find("services", "Plumbing repair")["kind"] == "assumption" and "not found" in find("services", "Plumbing repair")["note"]
    assert find("audience", "Small business owners")["kind"] == "assumption" and "interpretation" in find("audience", "Small business owners")["note"]
    assert find("locations", "London")["kind"] == "assumption"
    assert find("brand_voice", "Plain and technical")["kind"] == "assumption"
    assert all(i["kind"] == "assumption" for i in secs["search_intent"])
    assert prof["profile"]["unavailable"]["visibility"].startswith("No Search Console data")
    ai_info = prof["profile"]["ai"]
    assert ai_info["used"] and ai_info["verified"] == 1 and ai_info["items"] == 4
    assert prof["ai_provider"] == "openai" and prof["prompt_version"] == "site_profile/v1"
    with session_scope() as db:
        run = db.scalar(select(AiRun).where(AiRun.run_uid == prof["ai_run_uid"]))
        assert run.task == "site_profile" and run.validation["checks"]["schema_valid"] is True and run.validation["checks"]["quotes_verified"] == "1/4"
        assert run.site_id == site_id  # taken from the background job
    assert all(not urlish.startswith("http://other.test") for urlish in [i["sources"][0]["url"] for i in secs["main_pages"]])

    # Owner edits: a new version each time, older versions unchanged
    v1 = prof["version"]
    plumbing = find("services", "Plumbing repair")
    r = client.put(f"/api/sites/{site_id}/profile", headers=auth, json={"ops": [
        {"op": "remove", "section": "services", "id": plumbing["id"]},
        {"op": "confirm", "section": "audience", "id": find("audience", "Small business owners")["id"]},
        {"op": "add", "section": "locations", "value": "Toronto, Ontario"}], "note": "checked"})
    assert r.status_code == 200, r.text
    v2 = r.json()
    s2 = v2["profile"]["sections"]
    assert v2["version"] == v1 + 1 and v2["origin"] == "edit"
    assert all(i["value"] != "Plumbing repair" for i in s2["services"])
    aud = next(i for i in s2["audience"] if i["value"] == "Small business owners")
    assert aud["kind"] == "fact" and aud["origin"] == "owner"
    assert any(i["value"] == "Toronto, Ontario" and i["origin"] == "owner" for i in s2["locations"])
    old = client.get(f"/api/sites/{site_id}/profile/versions/{v1}", headers=auth).json()
    assert any(i["value"] == "Plumbing repair" for i in old["profile"]["sections"]["services"])
    assert client.put(f"/api/sites/{site_id}/profile", headers=auth, json={"ops": [{"op": "confirm", "section": "services", "id": "nope"}]}).status_code == 422
    # verifying the detected service makes it an owner fact
    seo_id = next(i["id"] for i in s2["services"] if i["value"] == "SEO audits")
    v3 = client.put(f"/api/sites/{site_id}/profile", headers=auth, json={"ops": [{"op": "verify", "section": "services", "id": seo_id}]}).json()
    seo3 = next(i for i in v3["profile"]["sections"]["services"] if i["id"] == seo_id)
    assert seo3["kind"] == "fact" and seo3["origin"] == "owner"


def test_profile_without_ai_uses_crawl_facts_only(client, auth, crawled):
    site_id = crawled["site"]["id"]
    r = client.post(f"/api/sites/{site_id}/profile/build", headers=auth, json={"use_ai": False})
    job = wait_for_job(client, auth, r.json()["job_id"])
    assert job["status"] == "completed", job
    prof = client.get(f"/api/sites/{site_id}/profile", headers=auth).json()["profile"]
    p = prof["profile"]
    assert p["ai"] == {"used": False, "reason": "AI was not requested."}
    flat = [i for v in p["sections"].values() for i in v]
    # "owner" items are decisions carried over from the previous version (a rebuild never drops them)
    assert flat and all(i["origin"] in ("schema", "crawl", "gsc", "settings", "rule", "website", "owner") for i in flat)
    assert p["owner_decisions_kept"] == sum(i["origin"] == "owner" or i["kind"] == "rejected" for i in flat)
    assert all(i["kind"] == "detected" for i in flat if i["origin"] == "website")
    assert all(i["kind"] == "assumption" for i in flat if i["origin"] == "rule")
    assert "services" in p["unavailable"] or p["sections"]["services"]
    assert prof["prompt_version"] is None and prof["ai_run_uid"] is None


def test_profile_is_private_and_needs_a_crawl(client, auth, stage_user, crawled):
    site_id = crawled["site"]["id"]
    assert client.get(f"/api/sites/{site_id}/profile", headers=stage_user["auth"]).status_code == 404
    assert client.post(f"/api/sites/{site_id}/profile/build", headers=stage_user["auth"], json={}).status_code == 404
    r = client.post("/api/sites", headers=stage_user["auth"], json={"name": "Empty", "url": "https://empty.example/"})
    sid = r.json()["id"]
    job = wait_for_job(client, stage_user["auth"], client.post(f"/api/sites/{sid}/profile/build", headers=stage_user["auth"], json={}).json()["job_id"])
    assert "Run a crawl first" in job["result"]["error"]
    with session_scope() as db:
        assert db.scalar(select(SiteProfile).where(SiteProfile.site_id == sid)) is None


def test_verify_rules():
    from app.services.site_profile import verify

    pages = {"https://s.test/a": {"title": "Heat Pump Installation – Example", "h1": "", "meta": "", "headings": [], "text": "We install heat pumps in Ottawa."}}
    assert verify("Heat pump installation", "https://s.test/a", "Heat Pump Installation - Example", pages) == (True, "")  # dash and case normalised
    assert verify("Ottawa", "https://s.test/a", "We install heat pumps in Ottawa.", pages)[0]
    assert not verify("Toronto", "https://s.test/a", "We install heat pumps in Ottawa.", pages)[0]
    assert not verify("Ottawa", "https://s.test/a", "", pages)[0]
    assert not verify("Ottawa", "https://s.test/b", "Ottawa", pages)[0]
