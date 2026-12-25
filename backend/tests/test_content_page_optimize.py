"""Stage 4 whole-page optimisation (POST /sites/{id}/content/optimize-page): side-by-side proposals with reasons, each saved as its own
suggested change; the crawled page and the live website are untouched; invalid proposals dropped; provider failure; isolation."""
from __future__ import annotations

import json

from app.db import session_scope
from app.models import OptChange, Page
from tests.test_content_generation import mock_ai
from tests.test_content_sources import make_project
from tests.test_qrm import new_user


def answer(b: str) -> str:
    return json.dumps({
        "title": {"proposed": "Web Design Services for Small Firms | Brightside Studio", "reason": "Matches the mapped search.", "evidence": ["K", "F"]},
        "meta_description": {"proposed": "Web design services for small firms: planned pages, copy written with you and checks before launch.",
                             "reason": "Current one does not mention the service.", "evidence": ["F"]},
        "h1": {"proposed": "Web Design", "reason": "unchanged", "evidence": ["F"]},
        "h2_changes": [{"current": "How we work", "proposed": "How our web design process works", "reason": "Uses the topic.", "evidence": ["C1"]},
                       {"current": "Not a heading here", "proposed": "X", "reason": "y", "evidence": []}],
        "missing_sections": [{"h2": "Website maintenance", "content": "We look after the site every month. [PLACEHOLDER: plan details]",
                              "insert_after": "Pricing", "reason": "Competitors cover maintenance.", "evidence": ["C1"]},
                             {"h2": "Pricing", "content": "dup", "reason": "already there", "evidence": []}],
        "structure": ["Move pricing below the process."], "keyword_coverage": "The keyword is missing from the title.",
        "intent_alignment": "Commercial intent: add a clear call to action.", "clarity": "Clear.",
        "internal_links": [{"anchor": "contact us", "url": b + "/contact/", "reason": "next step"},
                           {"anchor": "outside", "url": "https://other.example/", "reason": "no"}]})


def test_whole_page_proposals_are_side_by_side_and_saved_separately(client, auth, fixture_site, monkeypatch):
    h, sid, b, crawl_id, _uid = make_project(client, fixture_site, "po-1@example.com")
    seen: list = []
    mock_ai(monkeypatch, answer(b), seen=seen)
    r = client.post(f"/api/sites/{sid}/content/optimize-page", headers=h, json={"url": b + "/web-design/"})
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["keyword"]["keyword"] == "web design services" and out["keyword"]["in_research"]  # the research keyword mapped to the page
    els = [(c["element"], c["current"]) for c in out["comparison"]]
    assert els == [("title", "Web Design | Brightside Studio"), ("meta_description", "Web Design by Brightside."), ("heading", "How we work"),
                   ("section", None)]
    assert all(c["reason"] for c in out["comparison"])
    assert any("same as the current value" in d for d in out["dropped"]) and any("not a heading of this page" in d for d in out["dropped"])
    assert any("already has this heading" in d for d in out["dropped"])
    assert [x["url"] for x in out["assessment"]["internal_links"]] == [b + "/contact/"]
    assert all(c["status"] == "suggested" and c["details"]["content_type"] == "page_optimization" for c in out["changes"])
    assert out["changes"][2]["details"]["level"] == 2 and out["changes"][3]["details"]["insert_after"] == "Pricing"
    assert "Title tag: Web Design Services for Small Firms" in out["proposed_page"] and "## How our web design process works" in out["proposed_page"]
    assert out["quality"]["checks"] and out["internal_links"]["note"].startswith("Suggestions only")
    assert '"text":' in seen[0]["prompt"] and "How we work" in seen[0]["prompt"]
    with session_scope() as db:  # the crawled page is untouched and the changes belong to this project
        p = db.query(Page).filter(Page.crawl_id == crawl_id, Page.url == b + "/web-design/").one()
        assert p.title == "Web Design | Brightside Studio" and p.meta_description == "Web Design by Brightside."
        assert db.query(OptChange).filter(OptChange.site_id == sid).count() == 4


def test_page_must_be_in_this_projects_crawl(client, auth, fixture_site, monkeypatch):
    h, sid, b, *_ = make_project(client, fixture_site, "po-2@example.com")
    _h2, _sid2, b2, *_ = make_project(client, fixture_site, "po-2b@example.com")
    seen: list = []
    mock_ai(monkeypatch, answer(b), seen=seen)
    r = client.post(f"/api/sites/{sid}/content/optimize-page", headers=h, json={"url": b2 + "/web-design/"})
    assert r.status_code == 422 and "not in the latest crawl" in r.text and seen == []
    other = new_user(client, "po-2c@example.com")
    assert client.post(f"/api/sites/{sid}/content/optimize-page", headers=other, json={"url": b + "/web-design/"}).status_code in (403, 404)


def test_no_usable_or_ungrounded_proposals_save_nothing(client, auth, fixture_site, monkeypatch):
    h, sid, b, *_ = make_project(client, fixture_site, "po-3@example.com")
    mock_ai(monkeypatch, json.dumps({"title": {"proposed": "Web Design | Brightside Studio", "reason": "same", "evidence": ["F"]}}))
    r = client.post(f"/api/sites/{sid}/content/optimize-page", headers=h, json={"url": b + "/web-design/"})
    assert r.status_code == 502 and "no usable change" in r.text
    mock_ai(monkeypatch, json.dumps({"title": {"proposed": "A new title for this page", "reason": "better", "evidence": ["Z1"]}}))
    r = client.post(f"/api/sites/{sid}/content/optimize-page", headers=h, json={"url": b + "/web-design/"})
    assert r.status_code == 502 and "cited none" in r.text
    with session_scope() as db:
        assert db.query(OptChange).filter(OptChange.site_id == sid).count() == 0


def test_provider_failure_and_page_without_keyword(client, auth, fixture_site, monkeypatch):
    from app.ai_providers.errors import AIProvidersExhausted

    h, sid, b, *_ = make_project(client, fixture_site, "po-4@example.com", research=False)
    mock_ai(monkeypatch, "", error=AIProvidersExhausted("Every provider failed: groq (429), gemini (503)", []))
    r = client.post(f"/api/sites/{sid}/content/optimize-page", headers=h, json={"url": b + "/seo-services/"})
    assert r.status_code == 503 and "Every provider failed" in r.text
    seen: list = []
    mock_ai(monkeypatch, json.dumps({"meta_description": {"proposed": "SEO services for small firms by Brightside Studio.", "reason": "clearer",
                                                          "evidence": ["F"]}}), seen=seen)
    r = client.post(f"/api/sites/{sid}/content/optimize-page", headers=h, json={"url": b + "/seo-services/"})
    assert r.status_code == 201 and r.json()["keyword"] is None and "No target keyword is known" in seen[0]["prompt"]
    assert any(m.startswith("Target keyword: none known") for m in r.json()["missing"])
