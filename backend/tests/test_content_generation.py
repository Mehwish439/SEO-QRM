"""Stage 4 content generation (app.content.generate, POST /sites/{id}/content/generate): every content type, provider success and
failure, malformed and ungrounded answers, missing keyword data, insufficient evidence and project isolation.

The AI provider is mocked at ``providers.chat`` so the real recording path (AI runs, token usage, health) runs; no live calls."""
from __future__ import annotations

import json

import pytest

from app.db import session_scope
from app.models import AiRun, OptChange
from tests.test_content_sources import make_project
from tests.test_qrm import new_user


def draft_json(b: str, *, extra: str = "", cite=("S1", "P2"), link: str | None = None, h1="Web Design for Small Firms") -> str:
    return json.dumps({
        "title": "Web Design Services for Small Firms | Brightside", "meta_description": "Web design for small firms by Brightside Studio: "
        "planned pages, copy written with you and checks before launch. Ask for a quote.",
        "h1": h1, "intro": "Brightside Studio designs and builds websites for small firms." + extra,
        "sections": [{"h2": "What is included", "content": "We plan the pages, write the copy with you and check every page before launch.",
                      "evidence": list(cite)},
                     {"h2": "How we work", "content": "We look after the site every month after launch. [PLACEHOLDER: monthly plan details]",
                      "evidence": ["P2"]}],
        "faq": [{"q": "Do you write the copy?", "a": "Yes, the team writes the copy with you.", "evidence": ["P2"]}],
        "cta": "Ask for a quote on the contact page.",
        "internal_links": [{"anchor": "contact Brightside", "url": link or b + "/contact/", "reason": "contact page"},
                           {"anchor": "invented", "url": "https://elsewhere.example/page/", "reason": "not ours"}],
        "evidence_used": list(cite)})


def mock_ai(monkeypatch, answers, *, error=None, config_error=None, seen=None):
    """answers: one string or a list returned in order. Records prompts in ``seen``."""
    from app.ai_providers import manager, providers, usage
    from app.ai_providers.errors import AIConfigError

    queue = list(answers) if isinstance(answers, list) else [answers]

    def resolve(db, user, task, provider=None, model=None):
        if config_error:
            raise AIConfigError(config_error)
        return {"provider": "openai", "model": "gpt-test", "_task": task, "_owner_id": user.id}

    async def chat(cfg, system, prompt, max_tokens=2048):
        if seen is not None:
            seen.append({"system": system, "prompt": prompt})
        if error:
            raise error
        usage.record(1200, 800, "stop")
        return queue.pop(0) if len(queue) > 1 else queue[0]

    monkeypatch.setattr(manager, "resolve", resolve)
    monkeypatch.setattr(providers, "chat", chat)


def _changes(sid):
    with session_scope() as db:
        return db.query(OptChange).filter(OptChange.site_id == sid).count()


def _runs(task, status=None):
    with session_scope() as db:
        q = db.query(AiRun).filter(AiRun.task == task)
        return q.filter(AiRun.status == status).count() if status else q.count()


@pytest.mark.parametrize("ctype,kwargs", [
    ("blog_article", {"keyword": "how to plan a website"}),
    ("service_page", {"keyword": "web design services"}),
    ("landing_page", {"keyword": "web design services"}),
    ("product_description", {"keyword": "website care plan"}),
    ("location_page", {"keyword": "web design springfield", "location": "Springfield"}),
])
def test_each_content_type_is_written_from_evidence_and_saved_as_a_suggestion(client, auth, fixture_site, monkeypatch, ctype, kwargs):
    h, sid, b, *_ = make_project(client, fixture_site, f"cg-{ctype}@example.com", products=("Website Care Plan",), rejected=("rejected-agency.com",))
    seen: list = []
    cite = ("R1", "P2") if ctype == "product_description" else ("L1", "S1") if ctype == "location_page" else ("S1", "P2")
    mock_ai(monkeypatch, draft_json(b, cite=cite), seen=seen)
    before = _runs("content_generation", "ok")
    r = client.post(f"/api/sites/{sid}/content/generate", headers=h, json={"content_type": ctype, **kwargs})
    assert r.status_code == 201, r.text
    out = r.json()
    ch = out["change"]
    assert ch["status"] == "suggested" and ch["element"] == ctype and ch["original_value"] == "Not on your website"
    assert ch["details"]["publishable"] is False and "WordPress admin" in ch["details"]["publish_blocker"]
    assert ch["details"]["ai"]["usage"] == {"prompt_tokens": 1200, "completion_tokens": 800, "calls": 1}
    assert _runs("content_generation", "ok") == before + 1  # the AI run is recorded
    assert [x["url"] for x in out["draft"]["internal_links"]] == [b + "/contact/"]  # a link outside the website is dropped
    assert any("not on this website" in n for n in out["notes"])
    assert out["quality"]["checks"] and "does not guarantee" in out["quality"]["note"]
    prompt = seen[0]["prompt"]
    assert "EVIDENCE" in prompt
    assert "rejected-agency.com" not in prompt  # the owner's rejected competitor is never sent to the model
    assert "Never invent" in seen[0]["system"]
    if ctype == "location_page":
        assert '"LOCATION": "Springfield"' in prompt


def test_provider_failure_is_reported_and_nothing_is_saved(client, auth, fixture_site, monkeypatch):
    from app.ai_providers.errors import AIUnavailableError

    h, sid, *_ = make_project(client, fixture_site, "cg-fail@example.com")
    mock_ai(monkeypatch, "", error=AIUnavailableError("Groq is down"))
    errors_before = _runs("content_generation", "error")
    r = client.post(f"/api/sites/{sid}/content/generate", headers=h, json={"content_type": "service_page", "keyword": "web design services"})
    assert r.status_code == 502 and "Groq is down" in r.text
    assert _changes(sid) == 0  # no template or fallback text is saved
    assert _runs("content_generation", "error") == errors_before + 1


def test_no_provider_configured_is_a_clear_error(client, auth, fixture_site, monkeypatch):
    h, sid, *_ = make_project(client, fixture_site, "cg-noprov@example.com")
    mock_ai(monkeypatch, "", config_error="No AI provider is configured for Content Studio.")
    r = client.post(f"/api/sites/{sid}/content/generate", headers=h, json={"content_type": "blog_article", "keyword": "how to plan a website"})
    assert r.status_code == 400 and "No AI provider" in r.text and _changes(sid) == 0


def test_malformed_or_ungrounded_answers_are_rejected(client, auth, fixture_site, monkeypatch):
    h, sid, b, *_ = make_project(client, fixture_site, "cg-bad@example.com")
    body = {"content_type": "service_page", "keyword": "web design services"}
    mock_ai(monkeypatch, ["Here is your page!", "Still not JSON"])
    r = client.post(f"/api/sites/{sid}/content/generate", headers=h, json=body)
    assert r.status_code == 502 and "valid JSON" in r.text
    mock_ai(monkeypatch, ["not json", draft_json(b)])  # the retry succeeds
    assert client.post(f"/api/sites/{sid}/content/generate", headers=h, json=body).status_code == 201
    mock_ai(monkeypatch, draft_json(b, cite=("X9",)).replace('"evidence": ["P2"]', '"evidence": []'))
    r = client.post(f"/api/sites/{sid}/content/generate", headers=h, json=body)
    assert r.status_code == 502 and "cited none of the project evidence" in r.text
    assert _changes(sid) == 1


def test_insufficient_evidence_refuses_before_calling_the_provider(client, auth, fixture_site, monkeypatch):
    h, sid, *_ = make_project(client, fixture_site, "cg-thin@example.com", services=(), products=(), locations=())
    seen: list = []
    mock_ai(monkeypatch, "{}", seen=seen)
    for ctype, extra in (("service_page", {}), ("product_description", {}), ("location_page", {"location": "Springfield"})):
        r = client.post(f"/api/sites/{sid}/content/generate", headers=h, json={"content_type": ctype, "keyword": "web design services", **extra})
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["blockers"]
    assert seen == [] and _changes(sid) == 0
    r = client.post(f"/api/sites/{sid}/content/generate", headers=h, json={"content_type": "press_release", "keyword": "x y"})
    assert r.status_code == 422 and "Unknown content type" in r.text


def test_missing_keyword_data_is_written_with_the_gap_reported(client, auth, fixture_site, monkeypatch):
    h, sid, b, *_ = make_project(client, fixture_site, "cg-nokw@example.com", research=False)
    seen: list = []
    mock_ai(monkeypatch, draft_json(b), seen=seen)
    r = client.post(f"/api/sites/{sid}/content/generate", headers=h, json={"content_type": "blog_article", "keyword": "website maintenance tips"})
    assert r.status_code == 201
    out = r.json()
    assert any(m.startswith("Keyword data:") for m in out["missing"]) and "rule-based estimate" in seen[0]["prompt"]
    assert out["change"]["details"]["keyword"]["in_research"] is False


def test_unsupported_numbers_are_flagged_for_verification(client, auth, fixture_site, monkeypatch):
    h, sid, b, *_ = make_project(client, fixture_site, "cg-num@example.com")
    mock_ai(monkeypatch, draft_json(b, extra=" We have helped 340 clients since 2009."))
    out = client.post(f"/api/sites/{sid}/content/generate", headers=h, json={"content_type": "service_page", "keyword": "web design services"}).json()
    assert {"340", "2009"} <= set(out["numbers_to_verify"])
    unsupported = next(c for c in out["quality"]["checks"] if c["id"] == "unsupported")
    assert unsupported["status"] == "warn" and "340" in unsupported["detail"]
    assert out["placeholders"] == ["[PLACEHOLDER: monthly plan details]"]


def test_projects_are_isolated(client, auth, fixture_site, monkeypatch):
    _h, sid, b, *_ = make_project(client, fixture_site, "cg-iso-a@example.com")
    other = new_user(client, "cg-iso-b@example.com")
    seen: list = []
    mock_ai(monkeypatch, draft_json(b), seen=seen)
    r = client.post(f"/api/sites/{sid}/content/generate", headers=other, json={"content_type": "service_page", "keyword": "web design services"})
    assert r.status_code in (403, 404) and seen == []
    assert client.get(f"/api/sites/{sid}/content/sources", headers=other).status_code in (403, 404)


def test_drafts_list_shows_only_this_projects_new_content(client, auth, fixture_site, monkeypatch):
    h, sid, b, *_ = make_project(client, fixture_site, "cg-list@example.com")
    h2, sid2, b2, *_ = make_project(client, fixture_site, "cg-list-b@example.com")
    mock_ai(monkeypatch, draft_json(b))
    cid = client.post(f"/api/sites/{sid}/content/generate", headers=h, json={"content_type": "service_page", "keyword": "web design services"}).json()["change"]["id"]
    items = client.get(f"/api/sites/{sid}/content/drafts", headers=h).json()["items"]
    assert [i["id"] for i in items] == [cid] and items[0]["details"]["quality"]["checks"]
    assert client.get(f"/api/sites/{sid2}/content/drafts", headers=h2).json()["items"] == []
    assert client.get(f"/api/sites/{sid}/content/drafts", headers=h2).status_code in (403, 404)
