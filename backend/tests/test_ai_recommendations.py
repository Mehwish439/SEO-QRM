"""AI Recommendations: the configured AI model writes every recommendation from the project's evidence.

Covers: disabled AI (nothing generated, clearly reported), a successful run (saved, labelled, all fields), deterministic validation
(URLs, numbers, links, no-op changes), invalid-JSON retry, provider failure (job failed, real error, existing recommendations kept),
reruns (no duplicates, user status kept), AI prioritisation and its partial failure, and project isolation. The provider is faked:
no live AI call is made."""
from __future__ import annotations

import json
import uuid
from datetime import timedelta

import pytest

from app.ai_providers.errors import AIUnavailableError
from app.db import session_scope
from app.integrations import ai
from app.models import Recommendation, utcnow
from app.services import ai_recommend
from tests.conftest import wait_for_job
from tests.test_qrm import make_crawl, make_site, new_user


@pytest.fixture
def ai_site(client, fixture_site, monkeypatch):
    """A fresh user with Groq configured (no network: ai.complete is faked per test) and a crawled site of three pages."""
    h = new_user(client, f"airec-{uuid.uuid4().hex[:8]}@example.com")
    sid = make_site(client, h, fixture_site, "AI rec site")
    base = fixture_site.url
    pages = {base + "/": {"title": "Home", "h1": "Welcome", "description": "Home page"},
             base + "/services/web-design/": {"title": "Web Design Services", "h1": "Web Design", "description": "We builds websites.",
                                              "headings": ["Our process", "Pricing"], "word_count": 420},
             base + "/contact/": {"title": "Contact", "h1": "Contact us", "description": "Get in touch"}}
    make_crawl(sid, utcnow() - timedelta(hours=1), pages, [("heading_skipped", base + "/services/web-design/")], 80.0)
    assert client.put("/api/ai/providers/groq", headers=h, json={"api_key": "gsk_test0123456789abcdefghij"}).status_code == 200
    client.put("/api/ai/routes", headers=h, json={"default": {"provider": "groq"}})

    async def no_wait(_s):
        return None
    monkeypatch.setattr(ai_recommend, "_pause", no_wait)
    return {"h": h, "sid": sid, "base": base, "page": base + "/services/web-design/"}


def page_answer(page: str, base: str, **over) -> dict:
    rec = {"title": "Rewrite the meta description of the web design page", "category": "On-page SEO",
           "objective": "A correct, specific search snippet for the web design page.",
           "problem": "The meta description has a grammar error ('We builds').",
           "evidence": [{"source": "crawl", "fact": "meta_description: 'We builds websites.'"}],
           "why_it_matters": "The snippet is the first thing searchers read.", "url": page, "element": "Meta description",
           "current": "We builds websites.", "proposed": "Web design services that turn visitors into enquiries: planning, design, build and launch, with a clear process and pricing.",
           "full_content": None, "keywords": {"primary": "web design services", "secondary": []},
           "internal_links": [{"source_url": base + "/", "destination_url": page, "anchor_text": "web design services", "sentence": "See our web design services."},
                              {"source_url": base + "/", "destination_url": "https://elsewhere.example/x", "anchor_text": "x", "sentence": "x"}],
           "steps": ["Replace the meta description in the page's SEO settings with the proposed text."], "priority": "high", "priority_reason": "Visible error in the snippet.",
           "expected_impact": {"level": "medium", "estimate": "A clearer snippet may earn more clicks."}, "effort": "low", "confidence": "high",
           "validation_steps": ["View the page source and check the meta description."]}
    rec.update(over)
    return rec


def fake_complete(answers: list, calls: list):
    """answers: page answers in order (dict = JSON answer, str = raw text, Exception = raised); the prioritisation call is answered
    from the ids it receives unless an exception is queued for it with the key "priority"."""
    async def complete(cfg, prompt, system=None, max_tokens=None, **_k):
        calls.append({"prompt": prompt, "provider": cfg.get("provider")})
        if prompt.startswith(ai_recommend.PRIORITY_INSTRUCTION[:40]):
            if answers and isinstance(answers[0], dict) and "priority_error" in answers[0]:
                raise answers.pop(0)["priority_error"]
            ids = [r["id"] for r in json.loads(prompt.split("DATA:\n", 1)[1])["recommendations"]]
            return json.dumps({"summary": "Fix the snippet first.", "order": [{"id": i, "priority": "medium", "score": 60 - n, "reason": "AI order"}
                                                                               for n, i in enumerate(ids)]})
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a if isinstance(a, str) else json.dumps(a)
    return complete


def _run(client, s, **body):
    r = client.post(f"/api/sites/{s['sid']}/ai-recommendations/run", headers=s["h"], json={"urls": [s["page"]], **body})
    assert r.status_code == 202, r.text
    return wait_for_job(client, s["h"], r.json()["job_id"])


def _ai_recs(sid):
    with session_scope() as db:
        return [(r.id, r.title, r.status, r.source, dict(r.details or {}), r.priority, r.fix) for r in
                db.query(Recommendation).filter(Recommendation.site_id == sid, Recommendation.source == "ai").order_by(Recommendation.id)]


def test_disabled_ai_generates_nothing_and_says_so(client, fixture_site):
    h = new_user(client, f"airec-off-{uuid.uuid4().hex[:8]}@example.com")
    sid = make_site(client, h, fixture_site, "No AI")
    st = client.get(f"/api/sites/{sid}/ai-recommendations/status", headers=h).json()
    assert st["ai"]["enabled"] is False and st["ai"]["reason"] and st["ai_recommendations"]["total"] == 0
    r = client.post(f"/api/sites/{sid}/ai-recommendations/run", headers=h, json={})
    assert r.status_code == 409 and "AI is disabled" in r.json()["detail"] and "No recommendations were generated" in r.json()["detail"]
    assert _ai_recs(sid) == []


def test_ai_run_saves_validated_ai_recommendations(client, ai_site, monkeypatch):
    s, calls = ai_site, []
    answer = {"assessment": "The snippet has an error.", "recommendations": [
        page_answer(s["page"], s["base"]),
        page_answer(s["page"], s["base"], title="Outside page", url="https://elsewhere.example/"),                 # URL not in the evidence
        page_answer(s["page"], s["base"], title="Invented", evidence=[{"source": "search_console", "fact": "4,812 impressions last month"}]),  # number not in data
        page_answer(s["page"], s["base"], title="Same title", element="Title tag", proposed="Web Design Services"),  # what the page already has
    ]}
    monkeypatch.setattr(ai, "complete", fake_complete([answer], calls))
    job = _run(client, s)
    assert job["status"] == "completed", job
    st = job["result"]
    assert st["status"] == "ok" and st["provider"] == "groq" and st["generated"] == 1 and st["created"] == 1
    assert st["pages_analyzed"] == [s["page"]] and st["sources"]["crawl"] is True and st["prioritisation"]["status"] == "ok"
    dropped = st["batches"][0]["dropped"]
    assert any("not in the evidence" in d for d in dropped) and any("numbers not in the data" in d for d in dropped)
    assert any("already has" in d for d in dropped) and any("outside the evidence" in d for d in dropped)
    # the prompt carried the page's measured facts and asked for JSON only
    assert "We builds websites." in calls[0]["prompt"] and "Return ONLY this JSON object" in calls[0]["prompt"]
    [(rid, title, status, source, details, priority, fix)] = _ai_recs(s["sid"])
    a = details["ai"]
    assert source == "ai" and status == "pending" and details["generated_by"] == "ai" and details["provider"] == "groq"
    assert a["current"] == "We builds websites." and a["checks"]["proposed_length"] == len(fix)  # current comes from the crawl
    assert [lk["destination_url"] for lk in a["internal_links"]] == [s["page"]]  # the outside link was removed
    assert details["prioritisation"]["reason"] == "AI order" and priority == 60
    out = client.get(f"/api/sites/{s['sid']}/recommendations", headers=s["h"], params={"group": "ai_generated"}).json()
    item = out["items"][0]
    assert out["by_group"]["ai_generated"] == 1 and item["generated_by"] == "AI" and item["ai_analysis"]["model"]
    assert item["ai_analysis"]["validation_steps"] and item["ai_analysis"]["expected_impact"]["note"].startswith("AI interpretation")
    status = client.get(f"/api/sites/{s['sid']}/ai-recommendations/status", headers=s["h"]).json()
    assert status["last_run"]["status"] == "ok" and status["last_run"]["last_success_at"] and status["ai_recommendations"]["total"] == 1


def test_invalid_json_is_retried_once(client, ai_site, monkeypatch):
    s, calls = ai_site, []
    monkeypatch.setattr(ai, "complete", fake_complete(["Sorry, here is my analysis in prose.", {"assessment": "x", "recommendations": [page_answer(s["page"], s["base"])]}], calls))
    job = _run(client, s)
    assert job["status"] == "completed" and job["result"]["batches"][0]["tries"] == 2
    assert "previous answer was not valid" in calls[1]["prompt"] and "at most 2 recommendations" in calls[1]["prompt"]


def test_provider_failure_fails_the_run_and_keeps_existing_recommendations(client, ai_site, monkeypatch):
    s, calls = ai_site, []
    monkeypatch.setattr(ai, "complete", fake_complete([{"assessment": "x", "recommendations": [page_answer(s["page"], s["base"])]}], calls))
    assert _run(client, s)["status"] == "completed"
    before = _ai_recs(s["sid"])
    monkeypatch.setattr(ai, "complete", fake_complete([AIUnavailableError("Groq is unavailable (HTTP 503).")], calls))
    job = _run(client, s)
    assert job["status"] == "failed" and "Groq is unavailable (HTTP 503)" in (job.get("error") or "")
    assert _ai_recs(s["sid"]) == before  # nothing replaced, nothing generated by rules
    st = client.get(f"/api/sites/{s['sid']}/ai-recommendations/status", headers=s["h"]).json()["last_run"]
    assert st["status"] == "failed" and "HTTP 503" in st["error"] and st["generated"] == 0
    assert st["last_success_at"]  # the previous successful run is still shown


def test_rerun_updates_without_duplicating_and_keeps_user_status(client, ai_site, monkeypatch):
    s, calls = ai_site, []
    ans = {"assessment": "x", "recommendations": [page_answer(s["page"], s["base"])]}
    monkeypatch.setattr(ai, "complete", fake_complete([ans, json.loads(json.dumps(ans))], calls))
    _run(client, s)
    [(rid, *_)] = _ai_recs(s["sid"])
    assert client.patch(f"/api/recommendations/{rid}", headers=s["h"], json={"status": "planned"}).status_code == 200
    job = _run(client, s)
    assert job["result"]["created"] == 0 and job["result"]["updated"] == 1
    [(rid2, _t, status, *_)] = _ai_recs(s["sid"])
    assert rid2 == rid and status == "planned"


def test_prioritisation_failure_marks_the_run_partial(client, ai_site, monkeypatch):
    s, calls = ai_site, []
    monkeypatch.setattr(ai, "complete", fake_complete([{"assessment": "x", "recommendations": [page_answer(s["page"], s["base"])]},
                                                       {"priority_error": AIUnavailableError("Groq timed out.")}], calls))
    job = _run(client, s)
    st = job["result"]
    assert job["status"] == "completed" and st["status"] == "partial" and "timed out" in st["prioritisation"]["error"]
    [(_id, _t, _s, _src, details, priority, _f)] = _ai_recs(s["sid"])
    assert details["prioritisation"] is None and priority == 70  # the AI's own per-page priority ("high")


def test_ai_recommendations_are_isolated_per_user(client, ai_site, fixture_site):
    other = new_user(client, f"airec-other-{uuid.uuid4().hex[:8]}@example.com")
    assert client.get(f"/api/sites/{ai_site['sid']}/ai-recommendations/status", headers=other).status_code == 404
    assert client.post(f"/api/sites/{ai_site['sid']}/ai-recommendations/run", headers=other, json={}).status_code == 404


def test_prompt_has_no_fixed_action_list_or_business():
    text = ai_recommend.INSTRUCTION + ai_recommend.PRIORITY_INSTRUCTION
    assert "Decide for yourself" in text and "never invent" in ai_recommend.SYSTEM.lower()
    assert ai_recommend.max_recs({"output_tokens": 3500}) == 3 and ai_recommend.max_recs({"output_tokens": 8000}) == 6
    assert "{max_recs}" not in ai_recommend.page_prompt({}, {}, {"output_tokens": 3500})


def test_fit_respects_the_providers_per_request_limit():
    budget = {"input_tokens": 4500, "output_tokens": 3500, "tokens_per_minute": 8000, "text_chars": 3500, "pages": 1}
    assert ai_recommend.input_limit(budget) == 3860  # 8000 * 0.92 - 3500 reserved for the answer
    assert ai_recommend.stated_limit("on tokens per minute (TPM): Limit 8000, Requested 8712, please") == (8000, 8712)
    assert ai_recommend.TASK in ai.TASKS
