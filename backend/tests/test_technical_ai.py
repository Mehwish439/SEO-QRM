"""Stage 5, component 10: AI explanations of technical findings (grounded, validated, no fallbacks). Providers are mocked."""
from __future__ import annotations

import json

from sqlalchemy import func, select

from app.db import session_scope
from app.models import AiRun, Issue

from .technical_helpers import crawl, page, site, user
from .test_content_generation import mock_ai

B = "https://shop.test"


def _project(client, auth, fixture_site, name):
    sid = site(client, auth, fixture_site, name)
    pages = [page(f"{B}/"), page(f"{B}/m/", meta_robots="noindex, nofollow", indexable=False, indexability_reason="noindex",
                                 canonical=f"{B}/"), page(f"{B}/e/", data={"headings": [{"level": 2, "text": ""}]})]
    cid = crawl(sid, pages, [(f"{B}/", f"{B}/m/"), (f"{B}/", f"{B}/e/")])
    return sid, cid


def _pack_ids(seen):
    pack = json.loads(seen[0]["prompt"].split("EVIDENCE:\n", 1)[1].split("\n\nReturn exactly", 1)[0])
    issue = {i["rule"]: i for i in pack["issues"]}
    return pack, issue


def _runs(status=None):
    with session_scope() as db:
        q = select(func.count()).select_from(AiRun).where(AiRun.task == "technical_seo_explain")
        if status:
            q = q.where(AiRun.status == status)
        return db.scalar(q)


def answer(items, summary="Fix the conflicting noindex and canonical signals first.", order=None, cannot=None):
    return json.dumps({"summary": summary, "items": items, "order": order or [i["issue"] for i in items],
                       "cannot_determine": cannot or ["Whether the noindex is intended."]})


def test_the_ai_sees_only_crawl_evidence_and_its_grounded_answer_is_returned(client, auth, fixture_site, monkeypatch):
    sid, cid = _project(client, auth, fixture_site, "Tech J1")
    seen = []
    mock_ai(monkeypatch, "{}", seen=seen)
    client.post(f"/api/sites/{sid}/technical-seo/ai-explain", headers=auth, json={"rule_id": "noindex_canonical_conflict"})
    pack, issue = _pack_ids(seen)
    assert set(issue) == {"noindex_canonical_conflict"}  # a rule filter sends only that finding's evidence
    conflict = issue["noindex_canonical_conflict"]
    eid = conflict["evidence_ids"][0]
    assert "_urls" not in pack and all(e["url"].startswith(B) for e in pack["evidence"])
    assert "Never invent errors" in seen[0]["system"]

    good = answer([{"issue": conflict["id"], "explanation": f"{B}/m/ says noindex but names {B}/ as canonical.",
                    "why_it_matters": "Search engines may ignore one of the two signals.", "steps": ["Remove the canonical or the noindex."],
                    "evidence": [eid], "urls": [f"{B}/m/", "https://invented.example/x"], "verify": "Re-crawl and check the finding is gone."}])
    seen.clear()
    mock_ai(monkeypatch, good, seen=seen)
    runs_before = _runs("ok")
    r = client.post(f"/api/sites/{sid}/technical-seo/ai-explain", headers=auth, json={"rule_id": "noindex_canonical_conflict"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["items"][0]["rule"] == "noindex_canonical_conflict" and out["items"][0]["urls"] == [f"{B}/m/"]
    assert any("not found in the crawl evidence" in d for d in out["dropped"])           # invented URL removed and reported
    assert out["ai"]["provider"] == "openai" and out["ai"]["usage"]["prompt_tokens"] == 1200
    assert "the AI only explains" in out["note"] and out["evidence"]["issues"][0]["rule"] == "noindex_canonical_conflict"
    assert _runs("ok") == runs_before + 1                                                 # recorded like every AI call


def test_answers_that_cite_no_evidence_or_promise_results_are_rejected(client, auth, fixture_site, monkeypatch):
    sid, _ = _project(client, auth, fixture_site, "Tech J2")
    seen = []
    mock_ai(monkeypatch, "{}", seen=seen)
    client.post(f"/api/sites/{sid}/technical-seo/ai-explain", headers=auth, json={})
    _pack, issue = _pack_ids(seen)
    a, b = issue["noindex_canonical_conflict"], issue["heading_empty"]
    other_issue_eid = b["evidence_ids"][0]
    bad = answer([
        {"issue": a["id"], "explanation": "Generic advice.", "steps": ["Do SEO."], "evidence": []},                     # no evidence
        {"issue": a["id"], "explanation": "x", "steps": ["y"], "evidence": [other_issue_eid]},                          # wrong issue's evidence
        {"issue": b["id"], "explanation": "Fix headings.", "steps": ["Add text."], "evidence": [other_issue_eid],
         "why_it_matters": "This will boost your rankings and guarantees page one."},                                   # promise
        {"issue": "I99", "explanation": "Invented issue", "steps": ["z"], "evidence": ["E1"]}])
    mock_ai(monkeypatch, bad)
    r = client.post(f"/api/sites/{sid}/technical-seo/ai-explain", headers=auth, json={})
    assert r.status_code == 502 and "grounded in this crawl" in r.text


def test_unsupported_numbers_are_flagged_and_promising_summaries_dropped(client, auth, fixture_site, monkeypatch):
    sid, _ = _project(client, auth, fixture_site, "Tech J3")
    seen = []
    mock_ai(monkeypatch, "{}", seen=seen)
    client.post(f"/api/sites/{sid}/technical-seo/ai-explain", headers=auth, json={})
    _pack, issue = _pack_ids(seen)
    b = issue["heading_empty"]
    ans = answer([{"issue": b["id"], "explanation": "One heading on the page is empty; 73% of visitors use screen readers.",
                   "steps": ["Add text to the empty H2."], "evidence": [b["evidence_ids"][0]]}],
                 summary="Fixing this guarantees first page of Google.")
    mock_ai(monkeypatch, ans)
    out = client.post(f"/api/sites/{sid}/technical-seo/ai-explain", headers=auth, json={}).json()
    assert out["summary"] is None and "summary promised results" in " ".join(out["dropped"])
    assert "73%" in out["numbers_to_verify"]


def test_provider_failures_are_shown_and_nothing_replaces_them(client, auth, fixture_site, monkeypatch):
    from app.ai_providers.errors import AIUnavailableError
    sid, cid = _project(client, auth, fixture_site, "Tech J4")
    with session_scope() as db:
        before = db.scalar(select(func.count()).select_from(Issue).where(Issue.crawl_id == cid))
    errors_before = _runs("error")
    mock_ai(monkeypatch, "", error=AIUnavailableError("Groq is down"))
    r = client.post(f"/api/sites/{sid}/technical-seo/ai-explain", headers=auth, json={})
    assert r.status_code == 502 and "Groq is down" in r.text and "items" not in r.text
    assert _runs("error") == errors_before + 1
    mock_ai(monkeypatch, "", config_error="No AI provider is configured for this task.")
    r = client.post(f"/api/sites/{sid}/technical-seo/ai-explain", headers=auth, json={})
    assert r.status_code == 400 and "No AI provider" in r.text
    mock_ai(monkeypatch, "not json at all")
    r = client.post(f"/api/sites/{sid}/technical-seo/ai-explain", headers=auth, json={})
    assert r.status_code == 502 and "valid JSON" in r.text
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(Issue).where(Issue.crawl_id == cid)) == before  # AI never adds findings


def test_ai_explain_needs_findings_and_respects_isolation(client, auth, fixture_site, monkeypatch):
    mock_ai(monkeypatch, "{}")
    sid = site(client, auth, fixture_site, "Tech J5")
    crawl(sid, [page(f"{B}/"), page(f"{B}/a/")], [(f"{B}/", f"{B}/a/")])
    r = client.post(f"/api/sites/{sid}/technical-seo/ai-explain", headers=auth, json={"rule_id": "meta_nofollow"})
    assert r.status_code == 422 and "no findings to explain" in r.text
    assert client.post(f"/api/sites/{sid}/technical-seo/ai-explain", headers=auth, json={"rule_id": "nope"}).status_code == 404
    other = user(client, "tech-j-other@example.com")
    assert client.post(f"/api/sites/{sid}/technical-seo/ai-explain", headers=other, json={}).status_code == 404
