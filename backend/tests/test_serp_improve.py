"""SERP recommendations upgrade: page-specific suggested content, schema analysis, AI drafting checks and the approval workflow."""

from __future__ import annotations

import json

from app.serp import improve
from tests.test_serp import COMPETITORS, KW, OWN, RESULTS, fake_search, page, run  # noqa: F401  (fake_search is a fixture)

SMM_URL = f"https://{OWN}/social-media-marketing-services/"


def smm_page(chicago=True, h1=False, blocks=None, text_extra=""):
    """A page like the live social media page: no H1, its first heading is an H2."""
    head = "Social Media Marketing Agency Chicago" if chicago else "Social Media Marketing Agency"
    p = page(f"{head} - QRM", [(2, head), (2, "Planning the Experience"), (2, "Frequently Asked Questions")],
             text=(f"{head} As a full-service social media team, we make your brand not just seen, but remembered. "
                   "They came in, restructured our campaigns, and we saw a 25% increase in sales. "
                   "We create a unique social media strategy and content plan tailored to your company. " + text_extra))
    if not h1:
        p["headings"] = p["headings"][1:]
        p["h1"] = None
    p["jsonld_blocks"] = blocks or []
    p["internal_link_urls"] = []
    return p


def recs(out):
    return {r["id"]: r for r in out["recommendations"]}


# ----------------------------------------------------------------------------- text helpers
def test_city_is_removed_anywhere_and_service_name_is_clean():
    assert improve.strip_city("Social Media Marketing Agency Chicago") == ("Social Media Marketing Agency", "Chicago")
    assert improve.strip_city("Data Driven Chicago PPC Agency") == ("Data Driven PPC Agency", "Chicago")
    assert improve.strip_city("SEO Services") == ("SEO Services", None)
    assert improve.service_name("Data Driven Chicago PPC Agency") == "PPC"
    assert improve.service_name("Social Media Marketing Agency") == "Social Media Marketing"


def test_testimonials_and_glued_headings_are_never_reused_as_page_sentences():
    out = improve.sentences("Planning the Experience Strategy We create a unique social media strategy for your company. "
                            "They came in, restructured our campaigns, and we saw a 25% increase in sales. "
                            "Shabaz SarfrazCEO - SSS Ltd had an excellent experience with the team here.")
    assert out == ["We create a unique social media strategy for your company."]


# ----------------------------------------------------------------------------- the selected page decides the content
def test_missing_h1_promotes_the_existing_heading_with_a_page_based_intro():
    out = run(SMM_URL, smm_page(), keyword="marketing services in chicago")
    h1 = recs(out)["h1-missing"]
    assert h1["priority_label"] == "High" and h1["element"] == "h1"
    assert h1["suggested"]["parts"]["h1"] == "Social Media Marketing Agency in Chicago"
    assert h1["suggested"]["parts"]["existing_heading"] == "Social Media Marketing Agency Chicago"
    intro = h1["suggested"]["parts"]["intro"]
    assert "full-service social media team" in intro and "25%" not in intro  # page sentences only, never a testimonial
    for k in ("issue", "current", "improvement", "where", "why", "benefit", "effort", "evidence", "basis"):
        assert h1[k], k


def test_location_is_used_only_when_the_page_names_it():
    out = run(SMM_URL, smm_page(chicago=False), keyword="social media marketing chicago")
    h1 = recs(out)["h1-missing"]
    assert "Chicago" not in h1["suggested"]["parts"]["h1"]
    assert any("not included" in n for n in h1["suggested"]["notes"])


def test_recommendations_change_with_the_selected_page():
    a = run(SMM_URL, smm_page(), keyword=KW)
    b = run(f"https://{OWN}/services/ppc-management/", page("PPC Management Services | QRM", [(2, "Google Ads Management in Chicago")],
                                                           text="ppc management chicago google ads campaigns"), keyword=KW)
    assert {r["page"] for r in a["recommendations"]} == {SMM_URL}
    assert {r["page"] for r in b["recommendations"]} == {f"https://{OWN}/services/ppc-management/"}
    assert "h1-missing" in recs(a) and "h1-missing" not in recs(b)


def test_gap_evidence_comes_only_from_direct_competitors():
    out = run(f"https://{OWN}/services/ppc-management/", page("PPC Management Services | QRM", [(2, "Google Ads Management in Chicago")],
                                                             text="ppc management chicago google ads"))
    gaps = [r for r in out["recommendations"] if r["id"].startswith("gap-")]
    assert gaps and out["content"]["evidence_basis"] == "Direct business competitors"
    for g in gaps:
        assert g["basis"] == "Competitor evidence"
        assert all("clutch.co" not in u and "delta.example" not in u for u in g["evidence_urls"])
        assert g["suggested"]["parts"]["h2"]


def test_limited_competitor_evidence_is_stated_and_no_gap_is_claimed():
    only_one = {k: v for k, v in COMPETITORS.items() if "alpha" in k}
    out = run(f"https://{OWN}/services/ppc-management/", page("PPC Management Services | QRM", [(2, "Google Ads")], text="ppc management chicago"), pages=only_one)
    assert out["content"]["limited_evidence"].startswith("Limited competitor evidence")
    assert not [r for r in out["recommendations"] if r["basis"] == "Competitor evidence"]


# ----------------------------------------------------------------------------- structured data
ORG_GRAPH = json.dumps({"@context": "https://schema.org", "@graph": [
    {"@type": "Organization", "@id": f"https://{OWN}/#organization", "name": "Quality Resource Marketing", "url": f"https://{OWN}/"},
    {"@type": "WebPage", "@id": SMM_URL, "publisher": {"@id": f"https://{OWN}/#organization"}}]})
ORG_AGAIN = json.dumps({"@context": "https://schema.org", "@type": "Organization", "name": "Quality Resource Marketing", "url": f"https://{OWN}",
                        "sameAs": ["https://www.facebook.com/qrm"]})
OTHER_ORG = json.dumps({"@context": "https://schema.org", "@type": "Organization", "name": "Google Partners", "url": "https://partners.example/"})
LOCAL = json.dumps({"@context": "https://schema.org", "@type": "LocalBusiness", "name": "Quality Resource Marketing", "address": {"addressLocality": "Bloomingdale"}})


def test_duplicate_organization_keeps_the_connected_graph_and_merges_extra_properties():
    a = improve.schema_duplicates({"jsonld_blocks": [ORG_GRAPH, ORG_AGAIN]}, ["Organization"])
    e = a["entities"][0]
    assert e["verdict"] == "duplicate" and e["keep_block"] == 1 and e["remove_blocks"] == [2]
    assert e["merge"] == {"sameAs": ["https://www.facebook.com/qrm"]}
    assert a["blocks"][0]["in_graph"] and "Organization" in a["blocks"][1]["types"]


def test_different_organizations_are_valid_and_kept():
    e = improve.schema_duplicates({"jsonld_blocks": [ORG_GRAPH, OTHER_ORG]}, ["Organization"])["entities"][0]
    assert e["verdict"] == "different_entities"
    assert improve.schema_duplicates({"jsonld_blocks": []}, ["Organization"])["entities"][0]["verdict"] == "unknown"


def test_service_schema_uses_the_existing_organization_and_never_invents_the_area():
    out = run(SMM_URL, smm_page(blocks=[ORG_GRAPH, LOCAL]), keyword="marketing services in chicago")
    svc = recs(out)["schema-service"]
    data = svc["suggested"]["parts"]["jsonld"]
    assert data["@type"] == "Service" and data["provider"] == {"@id": f"https://{OWN}/#organization"} and data["url"] == SMM_URL
    assert data["name"] == "Social Media Marketing"
    assert data["areaServed"] == "[CONFIRM: Chicago]"  # named on the page, but never asserted as served
    assert "[CONFIRM: Chicago]" in svc["suggested"]["confirm"]


# ----------------------------------------------------------------------------- internal links
def test_internal_links_use_only_site_urls_and_skip_archives_and_linked_pages():
    mine = smm_page()
    mine["internal_link_urls"] = [f"{OWN}/already-linked-social-media-marketing"]
    site_pages = [{"url": f"https://{OWN}/social-media-marketing-guide/", "title": "Social Media Marketing Guide | QRM", "h1": None},
                  {"url": f"https://{OWN}/author/admin/", "title": "Social Media Marketing posts by admin", "h1": None},
                  {"url": f"https://{OWN}/already-linked-social-media-marketing/", "title": "Social Media Marketing Tips", "h1": None},
                  {"url": f"https://{OWN}/pasta/", "title": "Pasta", "h1": None}]
    from app.serp.analyzer import analyse
    out = analyse("marketing services in chicago", RESULTS, dict(COMPETITORS), [], SMM_URL, site_domain=OWN, mine=mine, target_status={"source": "live"},
                  provider="searxng", raw_features={}, search_ok=True, collected_at="2026-12-11T12:00:00+00:00", site_pages=site_pages)
    links = recs(out)["internal-links"]["suggested"]["parts"]["links"]
    assert [lk["url"] for lk in links] == [f"https://{OWN}/social-media-marketing-guide/"]
    assert [c["url"] for c in out["link_candidates"]] == [f"https://{OWN}/social-media-marketing-guide/", f"https://{OWN}/pasta/"]


# ----------------------------------------------------------------------------- AI drafting is checked against the page
def _result():
    out = run(f"https://{OWN}/services/ppc-management/", page("PPC Management Services | QRM", [(2, "Google Ads Management in Chicago"), (2, "Industries We Serve")],
                                                             text="ppc management chicago google ads campaigns for 12 clients", schema=["Organization", "FAQPage"]))
    out["page_snapshot"]["internal_link_urls"] = [f"{OWN}/contact"]
    out["link_candidates"] = [{"url": f"https://{OWN}/seo/", "title": "SEO"}]
    return out


def test_clean_ai_drops_ungrounded_items_and_flags_invented_details():
    res = _result()
    gap = next(g for g in res["content"]["gaps"])
    parsed = {"recommendations": [{"id": "not-a-rec", "paragraphs": ["x"]}],
              "brief": {"title": "PPC Management in Chicago | QRM", "meta_description": "word " * 60, "h1": "PPC Management in Chicago",
                        "intro": f"We offer {gap['topic']} and increased leads by 40% for Acme Corp.",
                        "sections": [{"heading": "Google Ads Management in Chicago", "text": "dup"}, {"heading": "New Section", "text": "t", "basis": "page"}],
                        "internal_links": [{"url": f"https://{OWN}/seo/", "anchor": "SEO"}, {"url": "https://elsewhere.example/", "anchor": "x"},
                                           {"url": f"https://{OWN}/contact", "anchor": "Contact"}],
                        "schema": [{"type": "FAQPage", "why": "x"}, {"type": "Service", "why": "y"}], "faqs": [], "outline": [], "priority_order": []}}
    out = improve.clean_ai(parsed, res)
    assert out["recommendations"] == {}
    assert [s["heading"] for s in out["brief"]["sections"]] == ["New Section"]
    assert [lk["url"] for lk in out["brief"]["internal_links"]] == [f"https://{OWN}/seo/"]
    assert [s["type"] for s in out["brief"]["schema"]] == ["Service"]
    assert len(out["brief"]["meta_description"]) <= 165 and not out["brief"]["meta_description"].endswith("wor")
    assert "40%" in out["numbers_to_verify"] and "Acme Corp" in out["names_to_verify"]
    assert any(gap["topic"].lower() in c.lower() for c in out["claims_to_verify"])
    assert len(out["dropped"]) == 4


def test_clean_ai_flags_placeholders_the_ai_filled_in():
    res = _result()
    rid = next(r["id"] for r in res["recommendations"] if "[CONFIRM:" in (r.get("suggested") or {}).get("content", ""))
    out = improve.clean_ai({"recommendations": [{"id": rid, "paragraphs": ["We help dentists and lawyers grow."]}], "brief": {}}, res)
    assert any("fills them in" in c for c in out["claims_to_verify"])


def test_ai_prompt_lists_what_the_page_does_not_offer_and_existing_schema():
    data = improve.ai_data(_result())
    assert data["not_offered_on_page"] and "FAQPage" in data["existing_schema_types"]
    assert "never state or imply that the business offers them" in improve.AI_SYSTEM


# ----------------------------------------------------------------------------- API: review state, AI plan, approval workflow
def _analyse(client, auth, crawled):
    site_id, base = crawled["site"]["id"], crawled["base"]
    r = client.post("/api/serp/analyze", headers=auth, json={"keyword": KW, "site_id": site_id, "target_url": f"{base}/"})
    assert r.status_code == 200, r.text
    return r.json()


def test_review_edit_and_send_for_approval(client, auth, crawled, fake_search):  # noqa: F811
    rep = _analyse(client, auth, crawled)
    rid = rep["report_id"]
    with_element = [r for r in rep["recommendations"] if r.get("element") and r.get("suggested")]
    assert with_element
    rec = with_element[0]
    r = client.patch(f"/api/serp/reports/{rid}/recommendations/{rec['id']}", headers=auth, json={"reviewed": True})
    assert r.status_code == 200 and r.json()["reviewed"] is True
    assert client.patch(f"/api/serp/reports/{rid}/recommendations/nope", headers=auth, json={"reviewed": True}).status_code == 404

    blocked = client.post(f"/api/serp/reports/{rid}/recommendations/{rec['id']}/change", headers=auth, json={"content": "<h2>X</h2><p>[CONFIRM: fact]</p>"})
    assert blocked.status_code == 422
    assert client.post(f"/api/serp/reports/{rid}/recommendations/{rec['id']}/change", headers=auth, json={"version": "ai"}).status_code == 400

    client.patch(f"/api/serp/reports/{rid}/recommendations/{rec['id']}", headers=auth, json={"edited_content": "<h2>Edited</h2><p>Real facts.</p>"})
    made = client.post(f"/api/serp/reports/{rid}/recommendations/{rec['id']}/change", headers=auth, json={})
    assert made.status_code == 201, made.text
    ch = made.json()["change"]
    assert ch["status"] == "suggested" and ch["proposed_value"] == "<h2>Edited</h2><p>Real facts.</p>" and ch["can_publish_automatically"] is False
    assert "Nothing was changed on your website" in made.json()["message"]
    saved = client.get(f"/api/serp/reports/{rid}", headers=auth).json()
    assert saved["rec_state"][rec["id"]]["reviewed"] is True and saved["rec_state"][rec["id"]]["change_id"] == ch["id"]
    # the saved analysis itself is unchanged apart from the review state
    assert [r["id"] for r in saved["recommendations"]] == [r["id"] for r in rep["recommendations"]]


def test_ai_page_improvement_is_cleaned_and_saved(client, auth, crawled, fake_search, monkeypatch):  # noqa: F811
    from app.integrations import ai

    rep = _analyse(client, auth, crawled)
    rec = next(r for r in rep["recommendations"] if r.get("element") == "h1") if any(r.get("element") == "h1" for r in rep["recommendations"]) else rep["recommendations"][0]
    seen = {}

    async def fake_complete(cfg, prompt, system=ai.SYSTEM_PROMPT, max_tokens=2048):
        seen["prompt"], seen["system"] = prompt, system
        return json.dumps({"recommendations": [{"id": rec["id"], "heading": "Better Heading", "paragraphs": ["A paragraph."]}],
                           "brief": {"title": "T", "h1": "H", "intro": "Intro.", "internal_links": [{"url": "https://elsewhere.example/", "anchor": "x"}]}})

    monkeypatch.setattr(ai, "complete", fake_complete)
    monkeypatch.setattr("app.ai_providers.manager.resolve", lambda *a, **k: {"provider": "ollama", "model": "m"})
    r = client.post(f"/api/serp/reports/{rep['report_id']}/ai-improve", headers=auth, json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["provider"] == "ollama" and "check every fact" in body["label"]
    assert body["recommendations"][rec["id"]]["heading"] == "Better Heading" and body["brief"]["internal_links"] == []
    assert "DATA (JSON)" in seen["prompt"] and "Never invent services" in seen["system"]
    saved = client.get(f"/api/serp/reports/{rep['report_id']}", headers=auth).json()
    assert saved["ai_improvement"]["brief"]["h1"] == "H"

    async def bad(cfg, prompt, system=None, max_tokens=0):
        return "not json"

    monkeypatch.setattr(ai, "complete", bad)
    r = client.post(f"/api/serp/reports/{rep['report_id']}/ai-improve", headers=auth, json={})
    assert r.status_code == 502
    assert client.get(f"/api/serp/reports/{rep['report_id']}", headers=auth).json()["ai_improvement"]["brief"]["h1"] == "H"  # previous plan kept
