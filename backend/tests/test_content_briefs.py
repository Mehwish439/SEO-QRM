"""Stage 4 content briefs (POST /sites/{id}/content/briefs): data part from project evidence, optional validated AI suggestions,
provider failure shown (never replaced), missing keyword data and project isolation."""
from __future__ import annotations

import json

from tests.test_content_generation import mock_ai
from tests.test_content_sources import make_project
from tests.test_qrm import new_user


def test_brief_is_built_from_project_data(client, auth, fixture_site):
    h, sid, b, *_ = make_project(client, fixture_site, "cb-1@example.com", rejected=("rejected-agency.com",))
    r = client.post(f"/api/sites/{sid}/content/briefs", headers=h, json={"keyword": "web design services"})
    assert r.status_code == 200, r.text
    br = r.json()["brief"]
    assert br["primary_keyword"] == "web design services" and br["supporting_keywords"] == ["website design cost"]
    assert "Commercial" in br["search_intent"] and "keyword research" in br["search_intent"]
    # the keyword already maps to a page of the site: improve it instead of writing a competing page
    assert br["content_type_key"] == "page_optimization" and b + "/web-design/" in br["content_type_reason"]
    assert [g["competitor"] for g in br["competitor_gaps"]] == ["rival-design.com"]  # the rejected competitor is left out
    assert {"h2": "Process", "h3": []} in br["outline"] and {"h2": "Maintenance", "h3": []} in br["outline"]
    assert all(x["to"].startswith(b) or x["to"] == "this page" for x in br["internal_links"])
    assert any(x["to"] == b + "/contact/" for x in br["internal_links"])
    assert "word count" not in json.dumps(br).lower() and "words" not in json.dumps(br["outline"]).lower()  # no length targets
    assert br["ai"] == {"status": "not_requested"} and "(no AI)" in br["note"]
    md = r.json()["markdown"]
    assert md.startswith("# Content brief: Web Design Services") and "## Questions to answer" in md


def test_new_topic_gets_a_content_type_from_intent(client, auth, fixture_site):
    h, sid, *_ = make_project(client, fixture_site, "cb-2@example.com")
    br = client.post(f"/api/sites/{sid}/content/briefs", headers=h, json={"keyword": "how to plan a website"}).json()["brief"]
    assert br["content_type_key"] == "blog_article" and br["target_url"] is None


def test_missing_keyword_data_is_reported(client, auth, fixture_site):
    h, sid, *_ = make_project(client, fixture_site, "cb-3@example.com", research=False)
    br = client.post(f"/api/sites/{sid}/content/briefs", headers=h, json={"keyword": "website maintenance plans"}).json()["brief"]
    assert br["supporting_keywords"] == [] and "rule-based" in br["search_intent"]
    assert any(m.startswith("Keyword data:") for m in br["missing"])
    assert br["competitor_insights"][0].startswith("Not available")


def test_ai_suggestions_are_validated(client, auth, fixture_site, monkeypatch):
    h, sid, *_ = make_project(client, fixture_site, "cb-4@example.com")
    answer = json.dumps({"title": "Web Design Services That Win Enquiries",
                         "outline": [{"h2": "What our web design includes", "h3": ["Planning", "Award-winning designers"]},
                                     {"h2": "Trusted by 500 firms", "h3": []}],
                         "questions": ["How long does a website take?", "Why are we rated number one?"]})
    mock_ai(monkeypatch, answer)
    br = client.post(f"/api/sites/{sid}/content/briefs", headers=h, json={"keyword": "how to plan a website", "use_ai": True}).json()["brief"]
    ai = br["ai"]
    assert ai["status"] == "ok" and ai["title"] == "Web Design Services That Win Enquiries"
    assert [o["h2"] for o in ai["outline"]] == ["What our web design includes"] and ai["outline"][0]["h3"] == ["Planning"]
    assert ai["questions"] == ["How long does a website take?"] and ai["dropped"] == 3  # invented numbers and claims removed
    assert ai["usage"]["prompt_tokens"] == 1200


def test_ai_failure_is_shown_not_replaced(client, auth, fixture_site, monkeypatch):
    from app.ai_providers.errors import AIRateLimitError

    h, sid, *_ = make_project(client, fixture_site, "cb-5@example.com")
    mock_ai(monkeypatch, "", error=AIRateLimitError("Gemini daily limit reached", 3600))
    br = client.post(f"/api/sites/{sid}/content/briefs", headers=h, json={"keyword": "how to plan a website", "use_ai": True}).json()["brief"]
    assert br["ai"]["status"] == "failed" and "Gemini daily limit" in br["ai"]["error"] and "title" not in br["ai"]
    mock_ai(monkeypatch, "", config_error="No AI provider is configured.")
    br = client.post(f"/api/sites/{sid}/content/briefs", headers=h, json={"keyword": "how to plan a website", "use_ai": True}).json()["brief"]
    assert br["ai"]["status"] == "unavailable"


def test_brief_needs_a_crawl_and_respects_isolation(client, auth, fixture_site):
    h, sid, *_ = make_project(client, fixture_site, "cb-6@example.com")
    other = new_user(client, "cb-6b@example.com")
    assert client.post(f"/api/sites/{sid}/content/briefs", headers=other, json={"keyword": "web design services"}).status_code in (403, 404)
    empty = client.post("/api/sites", headers=other, json={"name": "Empty", "url": "https://empty-cb6.com/"}).json()["id"]
    r = client.post(f"/api/sites/{empty}/content/briefs", headers=other, json={"keyword": "web design services"})
    assert r.status_code == 422 and "run a crawl first" in r.text
