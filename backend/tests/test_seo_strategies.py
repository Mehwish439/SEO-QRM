"""AI SEO Strategy Engine: discovery from real project data, AI strategy generation with the configured provider, validation of the
answer (evidence refs, URLs, keywords, unsupported numbers, forecasts, invented metrics), provider failure, invalid output, duplicate
job prevention, prioritisation, review/approval workflow, history, measurement and project isolation.

The AI provider is faked (``ai.complete`` is replaced per test): no live AI call is made. Search Console and crawl data are inserted
into the temporary test database."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from app.ai_providers.errors import AIRateLimitError, AIUnavailableError
from app.db import session_scope
from app.integrations import ai
from app.models import GscRow, Job, SeoStrategy, utcnow
from app.services import strategy_engine, strategy_store
from tests.conftest import wait_for_job
from tests.test_qrm import make_crawl, make_site, new_user

END = date.today() - timedelta(days=2)  # latest Search Console day in the fixtures


def add_gsc(site_id: int, rows: list[tuple[str, str, float, float, float]], days: int, end: date = END, start_offset: int = 0, page_dataset: bool = True) -> None:
    """rows: (query, page, clicks per day, impressions per day, position) for each of ``days`` days ending ``end - start_offset``."""
    with session_scope() as db:
        for d in range(days):
            day = end - timedelta(days=start_offset + d)
            per_page: dict[str, list[float]] = {}
            for q, p, c, i, pos in rows:
                db.add(GscRow(site_id=site_id, dataset="query_page", day=day, query=q, page=p, clicks=c, impressions=i, position=pos))
                t = per_page.setdefault(p, [0.0, 0.0, 0.0])
                t[0] += c
                t[1] += i
                t[2] += pos * i
            if page_dataset:
                for p, (c, i, pw) in per_page.items():
                    db.add(GscRow(site_id=site_id, dataset="page", day=day, page=p, clicks=c, impressions=i, position=pw / i if i else None))


@pytest.fixture
def site(client, fixture_site, monkeypatch):
    """A fresh user with Groq configured and a crawled site: a service page that ranks near page one and lost clicks, and a blog
    post shown for buying searches. Search Console covers two 28-day periods."""
    h = new_user(client, f"strat-{uuid.uuid4().hex[:8]}@example.com")
    sid = make_site(client, h, fixture_site, "Strategy site")
    base = fixture_site.url
    service, blog = base + "/services/web-design/", base + "/blog/website-tips/"
    make_crawl(sid, utcnow() - timedelta(hours=1), {
        base + "/": {"title": "Home", "h1": "Welcome"},
        service: {"title": "Web Design Services", "h1": "Web Design", "word_count": 420},
        blog: {"title": "Website tips", "h1": "Website tips"},
    }, [("heading_skipped", service)], 72.0)
    # current period: the service page ranks on position 8-9 for its searches; the blog post is shown for buying searches
    add_gsc(sid, [("web design services", service, 0.5, 12, 8.4), ("web design company", service, 0.2, 6, 9.1),
                  ("hire web designer price", blog, 0.1, 5, 14.0), ("web design quote", blog, 0.0, 3, 16.0)], days=28)
    # previous period: the service page had more clicks
    add_gsc(sid, [("web design services", service, 2.0, 14, 6.0), ("web design company", service, 1.0, 7, 7.0)], days=28, start_offset=28)
    assert client.put("/api/ai/providers/groq", headers=h, json={"api_key": "gsk_test0123456789abcdefghij"}).status_code == 200
    client.put("/api/ai/routes", headers=h, json={"default": {"provider": "groq"}})
    strategy_engine.clear_cache()
    return {"h": h, "sid": sid, "base": base, "service": service, "blog": blog}


def data_of(prompt: str) -> dict:
    return json.JSONDecoder().raw_decode(prompt.split("DATA:\n", 1)[1])[0]  # a retry appends text after the JSON


def good_strategy(data: dict, **over) -> dict:
    """A strategy built from the first opportunity of the prompt: real refs, its URL, its keywords, no invented numbers."""
    o = data["opportunities"][0]
    s = {"title": "Make the web design service page the answer to its near-page-one searches", "category": "keyword_opportunities",
         "objective": "Earn more clicks from searches the service page already appears for.",
         "problem": "The page is shown for its main searches but rarely clicked; the snippet and content do not answer them well.",
         "evidence_refs": [o["evidence"][0]["ref"]], "opportunity_refs": [o["ref"]], "urls": o["urls"][:1] + ["https://elsewhere.example/x"],
         "keywords": o["keywords"][:1] + ["invented keyword"], "actions": ["Rewrite the title and meta description around the searches listed.",
                                                                          "Add a section answering the main questions of these searches."],
         "priority": "high", "priority_reason": "Commercial searches close to page one.", "difficulty": "low",
         "impact_direction": "Should earn more clicks from the searches listed.", "dependencies": ["Fix the heading structure first."],
         "success_criteria": ["Search Console clicks and CTR for the page, 28 days after publishing, compared with the 28 days before."]}
    s.update(over)
    return s


def fake(answers: list, calls: list):
    """Each answer: a callable(data) -> dict, a raw string, or an exception to raise."""
    async def complete(cfg, prompt, system=None, max_tokens=None, **_k):
        calls.append({"prompt": prompt, "provider": cfg.get("provider"), "model": cfg.get("model"), "max_tokens": max_tokens})
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        if callable(a):
            return json.dumps(a(data_of(prompt)))
        return a
    return complete


def generate(client, s, **body) -> dict:
    r = client.post(f"/api/sites/{s['sid']}/strategy-engine/generate", headers=s["h"], json=body)
    assert r.status_code == 202, r.text
    return wait_for_job(client, s["h"], r.json()["job_id"])


def strategies(client, s, **q) -> dict:
    r = client.get(f"/api/sites/{s['sid']}/strategies", headers=s["h"], params=q)
    assert r.status_code == 200, r.text
    return r.json()


# ----------------------------------------------------------------------------- discovery
def test_discovery_finds_evidence_backed_opportunities_from_project_data(client, site):
    d = client.get(f"/api/sites/{site['sid']}/strategy-engine/opportunities", headers=site["h"]).json()
    kinds = {o["kind"] for o in d["opportunities"]}
    assert "decline_page" in kinds  # the service page lost clicks between the two periods
    assert "intent_buying" in kinds  # buying searches land on a blog post
    for o in d["opportunities"]:
        assert o["evidence"] and all(e["text"] and e["source"] for e in o["evidence"])
        assert o["category"] in strategy_engine.CATEGORIES and o["priority"] in ("high", "medium", "low")
        assert o["score_detail"] and o["why_priority"]  # every priority is explained
    decline = next(o for o in d["opportunities"] if o["kind"] == "decline_page")
    assert decline["urls"] == [site["service"]]
    assert any("Clicks: 84 -> 20" in e["text"] for e in decline["evidence"])  # 3/day x 28 days -> 0.7/day x 28 days, measured
    states = {s["source"]: s["state"] for s in d["sources"]}
    assert states["search_console"] == "available" and states["search_volume"] == "unavailable"
    assert states["keyword_research"] == "no_data" and states["competitors"] == "no_data"  # missing keyword and competitor data are named
    assert not any(o["category"] == "competitor" for o in d["opportunities"])  # no competitor evidence: no competitor opportunity
    assert [c["id"] for c in d["categories"]] == [c for c in strategy_engine.CATEGORIES if any(o["category"] == c for o in d["opportunities"])]
    assert d["performance"]["search_console"]["current"] is not None


def test_discovery_without_search_console_names_the_gap(client, fixture_site):
    h = new_user(client, f"strat-nogsc-{uuid.uuid4().hex[:6]}@example.com")
    sid = make_site(client, h, fixture_site, "No GSC")
    make_crawl(sid, utcnow() - timedelta(hours=1), {fixture_site.url + "/": {"title": "Home"}}, [("heading_skipped", fixture_site.url + "/")], 80.0)
    d = client.get(f"/api/sites/{sid}/strategy-engine/opportunities", headers=h).json()
    states = {s["source"]: s for s in d["sources"]}
    assert states["search_console"]["state"] == "unavailable" and "Not connected" in states["search_console"]["detail"]
    assert not any(o["category"] in ("organic_performance", "keyword_opportunities") for o in d["opportunities"])
    assert d["performance"]["search_console"]["current"] is None  # Not available, never 0


# ----------------------------------------------------------------------------- generation
def test_generation_saves_validated_strategies_with_evidence(client, site, monkeypatch):
    calls: list = []
    bad = lambda data: good_strategy(data, title="Double the traffic", impact_direction="Traffic will increase by 75% within 3 months.",  # noqa: E731
                                     actions=["Target the search volume of 5400 monthly searches."])
    monkeypatch.setattr(ai, "complete", fake([lambda data: {"strategies": [good_strategy(data), bad(data)]}], calls))
    job = generate(client, site)
    assert job["status"] == "completed", job
    res = job["result"]
    assert res["generated"] == 1 and res["provider"] == "groq"
    assert res["rejected"][0]["title"] == "Double the traffic"
    reasons = " ".join(res["rejected"][0]["reasons"])
    assert "not in the data" in reasons and "forecast" in reasons and "search volume" in reasons
    assert "https://elsewhere.example/x" in res["dropped"]["urls"] and "invented keyword" in res["dropped"]["keywords"]
    assert calls[0]["provider"] == "groq" and "DATA:\n" in calls[0]["prompt"]
    sent = data_of(calls[0]["prompt"])
    assert any(u.startswith("Keyword research") for u in sent["unavailable_sources"]) and any(u.startswith("Competitor evidence") for u in sent["unavailable_sources"])
    assert any(u.startswith("Search volume") for u in sent["unavailable_sources"])
    assert "Keyword research" in res["unavailable_sources"]
    items = strategies(client, site)["items"]
    assert len(items) == 1
    s = items[0]
    assert s["status"] == "new" and s["ai_provider"] == "groq" and s["origin"] == "AI-generated"
    assert s["evidence"] and s["evidence"][0]["text"] and s["evidence"][0]["source"] and s["evidence"][0]["opportunity_id"]
    assert "https://elsewhere.example/x" not in s["urls"] and s["urls"]
    assert s["priority_detail"]["components"] and s["priority_detail"]["why"]  # QRM's transparent score
    assert s["ai_priority"] == "high" and s["ai_priority_reason"]  # the model's view is kept next to it
    detail = client.get(f"/api/strategies/{s['id']}", headers=site["h"]).json()
    assert [e["kind"] for e in detail["history"]] == ["created"]


def test_selected_provider_and_model_are_used(client, site, monkeypatch):
    assert client.put("/api/ai/providers/gemini", headers=site["h"], json={"api_key": "AIzaSyTest0123456789abcdefghijklmnopq"}).status_code == 200
    r = client.put("/api/ai/routes", headers=site["h"], json={"default": {"provider": "groq"},
                                                              "tasks": {"seo_strategies": {"provider": "gemini", "model": "gemini-2.0-flash"}}})
    assert r.status_code == 200, r.text
    st = client.get(f"/api/sites/{site['sid']}/strategy-engine/status", headers=site["h"]).json()
    assert st["ai"]["provider"] == "gemini" and st["ai"]["model"] == "gemini-2.0-flash" and "api_key" not in json.dumps(st)
    calls: list = []
    monkeypatch.setattr(ai, "complete", fake([lambda data: {"strategies": [good_strategy(data)]}], calls))
    job = generate(client, site)
    assert job["status"] == "completed", job
    assert calls[0]["provider"] == "gemini" and calls[0]["model"] == "gemini-2.0-flash"
    assert strategies(client, site)["items"][0]["ai_provider"] == "gemini"
    calls.clear()  # a provider chosen for one run is used as is
    monkeypatch.setattr(ai, "complete", fake([lambda data: {"strategies": [good_strategy(data, title="Another strategy")]}], calls))
    generate(client, site, provider="groq")
    assert calls[0]["provider"] == "groq"


@pytest.mark.parametrize("error", [AIUnavailableError("Request timed out after 120s"), AIRateLimitError("Rate limit reached: 8000 tokens per minute")])
def test_provider_failure_reports_the_error_and_keeps_evidence(client, site, monkeypatch, error):
    monkeypatch.setattr(ai, "complete", fake([error], []))
    job = generate(client, site)
    assert job["status"] == "failed"
    assert str(error) in job["error"] and "No strategies were saved" in job["error"]
    assert strategies(client, site)["total"] == 0
    d = client.get(f"/api/sites/{site['sid']}/strategy-engine/opportunities", headers=site["h"]).json()
    assert d["opportunities"]  # the evidence is still there
    last = client.get(f"/api/sites/{site['sid']}/strategy-engine/status", headers=site["h"]).json()["last_run"]
    assert last["status"] == "failed" and str(error) in last["error"]


def test_invalid_json_is_retried_once_then_fails(client, site, monkeypatch):
    calls: list = []
    monkeypatch.setattr(ai, "complete", fake(["Here are some ideas, no JSON", lambda data: {"strategies": [good_strategy(data)]}], calls))
    assert generate(client, site)["status"] == "completed"
    assert len(calls) == 2 and calls[1]["prompt"].endswith("nothing else.")
    monkeypatch.setattr(ai, "complete", fake(["not json", "still not json"], []))
    job = generate(client, site)
    assert job["status"] == "failed" and "not valid JSON" in job["error"]


def test_answer_with_no_valid_strategy_saves_nothing(client, site, monkeypatch):
    def unsupported(data):
        return {"strategies": [good_strategy(data, evidence_refs=["O99.E1"]),
                               good_strategy(data, title="Guaranteed first page", impact_direction="We guarantee a #1 ranking.")]}
    monkeypatch.setattr(ai, "complete", fake([unsupported], []))
    job = generate(client, site)
    assert job["status"] == "failed"
    assert "passed the evidence checks" in job["error"] and "does not exist" in job["error"]
    assert strategies(client, site)["total"] == 0


def test_ai_disabled_generates_nothing(client, fixture_site):
    h = new_user(client, f"strat-noai-{uuid.uuid4().hex[:6]}@example.com")
    sid = make_site(client, h, fixture_site, "No AI")
    r = client.post(f"/api/sites/{sid}/strategy-engine/generate", headers=h, json={})
    assert r.status_code == 409 and "AI is disabled" in r.json()["detail"]


def test_duplicate_generation_job_is_refused(client, site):
    with session_scope() as db:
        j = Job(kind="seo_strategies", owner_id=None, site_id=site["sid"], status="running")
        db.add(j)
        db.flush()
        jid = j.id
    try:
        r = client.post(f"/api/sites/{site['sid']}/strategy-engine/generate", headers=site["h"], json={})
        assert r.status_code == 409 and f"job {jid}" in r.json()["detail"]
    finally:
        with session_scope() as db:
            db.get(Job, jid).status = "completed"


def test_rerun_does_not_duplicate_strategies(client, site, monkeypatch):
    monkeypatch.setattr(ai, "complete", fake([lambda data: {"strategies": [good_strategy(data)]}], []))
    generate(client, site)
    calls: list = []
    # the opportunity the first strategy covers is not sent again; the same title is recognised as a duplicate
    monkeypatch.setattr(ai, "complete", fake([lambda data: {"strategies": [good_strategy(data)]}], calls))
    job = generate(client, site)
    covered = {e["opportunity"] for e in strategies(client, site)["items"][0]["evidence"]}
    assert covered and not covered & {o["title"] for o in data_of(calls[0]["prompt"])["opportunities"]}
    assert job["status"] == "completed" and job["result"]["duplicates"] == ["Make the web design service page the answer to its near-page-one searches"]
    assert strategies(client, site)["total"] == 1


# ----------------------------------------------------------------------------- workflow and history
def _one(client, site, monkeypatch) -> dict:
    monkeypatch.setattr(ai, "complete", fake([lambda data: {"strategies": [good_strategy(data)]}], []))
    generate(client, site)
    return strategies(client, site)["items"][0]


def test_review_approve_progress_complete_with_history(client, site, monkeypatch):
    s = _one(client, site, monkeypatch)
    url = f"/api/strategies/{s['id']}"
    st = lambda to, note=None: client.post(url + "/status", headers=site["h"], json={"to": to, "note": note})  # noqa: E731
    assert st("completed").status_code == 409  # new -> completed is not allowed
    assert st("rejected").status_code == 409 and "reason" in st("rejected").json()["detail"]
    assert st("under_review").json()["status"] == "under_review"
    assert st("approved", "Looks right").json()["status"] == "approved"
    r = client.patch(url, headers=site["h"], json={"title": "Strengthen the web design page", "actions": ["Rewrite the title.", "Add an FAQ section."]})
    assert r.status_code == 200 and r.json()["edited"] and r.json()["origin"] == "AI-generated, edited by a person"
    assert client.patch(url, headers=site["h"], json={"priority": "low"}).status_code == 409  # a priority change needs a reason
    r = client.patch(url, headers=site["h"], json={"priority": "low", "priority_reason": "Waiting for the new design."})
    assert r.json()["priority"] == "low" and r.json()["priority_detail"]["override"]["reason"] == "Waiting for the new design."
    assert r.json()["priority_detail"]["components"]  # QRM's score is kept next to the override
    started = st("in_progress").json()
    assert started["baseline"]["search_console"]["totals"]["impressions"] > 0 and started["baseline"]["health"]["score"] is not None
    client.post(url + "/notes", headers=site["h"], json={"note": "Title rewritten and published by the client."})
    assert client.post(url + "/outcome", headers=site["h"], json={"outcome": "successful"}).status_code == 409  # not completed yet
    done = st("completed").json()
    assert done["status"] == "completed" and not done["editable"]
    assert client.patch(url, headers=site["h"], json={"title": "x"}).status_code == 409  # completed strategies are locked
    r = client.post(url + "/outcome", headers=site["h"], json={"outcome": "needs_reassessment", "note": "No change after a month."})
    assert r.json()["status"] == "needs_reassessment" and r.json()["outcome"] == "needs_reassessment"
    hist = client.get(url, headers=site["h"]).json()["history"]
    assert [e["kind"] for e in hist] == ["created", "status", "status", "edit", "edit", "status", "note", "status", "outcome", "status"]
    edit = hist[3]["changes"]
    assert edit["title"]["before"] == s["title"] and edit["title"]["after"] == "Strengthen the web design page"
    assert hist[5]["changes"]["baseline_recorded"] is True
    assert "Title rewritten" in client.get(url, headers=site["h"]).json()["notes"]


def test_filters_and_dashboard(client, site, monkeypatch):
    s = _one(client, site, monkeypatch)
    assert strategies(client, site, status="new")["total"] == 1
    assert strategies(client, site, status="approved")["total"] == 0
    assert strategies(client, site, category=s["category"])["total"] == 1
    assert strategies(client, site, priority="high,medium,low")["total"] == 1
    assert strategies(client, site, q="web design")["total"] == 1 and strategies(client, site, q="nothing like this")["total"] == 0
    assert strategies(client, site, date_from=(date.today() + timedelta(days=1)).isoformat())["total"] == 0
    d = client.get(f"/api/sites/{site['sid']}/strategy-engine/dashboard", headers=site["h"]).json()
    assert d["strategies"]["awaiting_approval"] == 1 and d["opportunities"]["total"] > 0
    assert d["next_actions"][0] == {"type": "strategy", "id": s["id"], "action": "Review", "title": s["title"], "priority": s["priority"], "status": "new"}


# ----------------------------------------------------------------------------- measurement
def test_measurement_compares_equal_periods_after_completion(client, site, monkeypatch):
    s = _one(client, site, monkeypatch)
    with session_scope() as db:
        row = db.get(SeoStrategy, s["id"])
        row.urls, row.keywords = [site["service"]], ["web design services"]
        row.status = "in_progress"
        row.started_at = datetime.combine(END - timedelta(days=30), datetime.min.time())
        row.baseline = strategy_store.baseline(db, row, row.started_at)
        row.status, row.completed_at = "completed", datetime.combine(END - timedelta(days=21), datetime.min.time())
    m = client.get(f"/api/strategies/{s['id']}/measurement", headers=site["h"]).json()
    assert m["status"] == "collecting" and m["days_after"] == 21  # fewer than 28 days of data after completion
    assert m["before_period"]["end"] == (END - timedelta(days=31)).isoformat()
    before, after = m["totals"]["impressions"]["before"], m["totals"]["impressions"]["after"]
    assert before == 21 * 21 and after == 21 * 18  # previous period 21/day vs current period 18/day for the service page, measured
    assert m["keywords_visibility"]["impressions"]["after"] == 21 * 12
    assert "does not prove" in m["note"]
    # the only crawl finished after completion: there is a Site Health score after, none before, so no change is claimed
    assert m["health"]["after"]["score"] == 72.0 and m["health"]["before"] is None and m["health"]["change"]["change"] is None


def test_measurement_before_start_and_without_search_console(client, site, monkeypatch):
    s = _one(client, site, monkeypatch)
    assert client.get(f"/api/strategies/{s['id']}/measurement", headers=site["h"]).json()["status"] == "not_started"
    with session_scope() as db:
        db.query(GscRow).filter(GscRow.site_id == site["sid"]).delete()
        row = db.get(SeoStrategy, s["id"])
        row.status, row.started_at, row.completed_at = "completed", utcnow() - timedelta(days=40), utcnow() - timedelta(days=35)
    m = client.get(f"/api/strategies/{s['id']}/measurement", headers=site["h"]).json()
    assert m["status"] == "not_available" and "No Search Console data" in m["message"]


# ----------------------------------------------------------------------------- isolation
def test_project_isolation(client, site, monkeypatch):
    s = _one(client, site, monkeypatch)
    other = new_user(client, f"strat-other-{uuid.uuid4().hex[:6]}@example.com")
    for method, path, body in (("get", f"/api/strategies/{s['id']}", None), ("patch", f"/api/strategies/{s['id']}", {"title": "x"}),
                               ("post", f"/api/strategies/{s['id']}/status", {"to": "approved"}), ("get", f"/api/strategies/{s['id']}/measurement", None),
                               ("get", f"/api/sites/{site['sid']}/strategies", None), ("get", f"/api/sites/{site['sid']}/strategy-engine/opportunities", None),
                               ("post", f"/api/sites/{site['sid']}/strategy-engine/generate", {})):
        r = getattr(client, method)(path, headers=other, **({"json": body} if body is not None else {}))
        assert r.status_code == 404, (method, path, r.status_code)
    assert client.get(f"/api/strategies/{s['id']}", headers=site["h"]).json()["status"] == "new"  # unchanged


def test_migration_0013_is_additive_and_reversible():
    """0013 only adds the two strategy tables: existing rows survive the upgrade and the downgrade removes exactly those tables."""
    backend = Path(__file__).resolve().parents[1]
    tmp = tempfile.mkdtemp(prefix="seotk-mig13-")
    db_path = Path(tmp) / "m.db"
    env = {**os.environ, "SEO_DATA_DIR": tmp, "SEO_DATABASE_URL": f"sqlite:///{db_path.as_posix()}"}

    def alembic(cmd: str, rev: str) -> None:
        code = ("from alembic.config import Config\nfrom alembic import command\n"
                f"c = Config('alembic.ini'); c.set_main_option('script_location', 'alembic'); command.{cmd}(c, '{rev}')")
        subprocess.run([sys.executable, "-c", code], cwd=backend, env=env, check=True, capture_output=True)

    def tables(con) -> set[str]:
        return {r[0] for r in con.execute("select name from sqlite_master where type='table'")}

    alembic("upgrade", "0012")
    con = sqlite3.connect(db_path)
    con.execute("insert into users (id, email, password_hash, is_admin, is_active, created_at) values (1, 'a@b.c', 'x', 1, 1, '2026-01-01')")
    con.execute("insert into sites (id, owner_id, name, url, domain, crawl_config, created_at) values (1, 1, 'S', 'https://s.test/', 's.test', '{}', '2026-01-01')")
    con.commit()
    before = {t: con.execute(f"select * from {t}").fetchall() for t in ("users", "sites")}
    old_tables = tables(con)
    con.close()

    alembic("upgrade", "0013")
    con = sqlite3.connect(db_path)
    assert con.execute("select version_num from alembic_version").fetchone() == ("0013",)
    assert tables(con) - old_tables == {"seo_strategies", "seo_strategy_events"}
    assert {t: con.execute(f"select * from {t}").fetchall() for t in ("users", "sites")} == before
    con.close()

    alembic("downgrade", "0012")
    con = sqlite3.connect(db_path)
    assert tables(con) == old_tables
    assert {t: con.execute(f"select * from {t}").fetchall() for t in ("users", "sites")} == before
    con.close()
