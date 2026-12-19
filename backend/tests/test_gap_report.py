"""Competitor gap report: what competitors have that the site does not, where it goes, and AI-drafted content for review.

Crawls are written to the database directly so the comparison is deterministic. The AI provider's HTTP is mocked."""
from __future__ import annotations

import json

import httpx

from app.ai_providers import providers as ai_prov
from app.db import session_scope
from app.models import Competitor, Crawl, Page, Site, utcnow
from tests.test_qrm import new_user

FILLER = " ".join(["Helpful explanation for business owners about websites and search."] * 30)


def _crawl(site_id, competitor_id, pages):
    with session_scope() as db:
        c = Crawl(site_id=site_id, competitor_id=competitor_id, status="completed", start_url="x", finished_at=utcnow(), pages_crawled=len(pages),
                  stats={})
        db.add(c)
        db.flush()
        for i, (url, title, h1, heads, extra) in enumerate(pages):
            db.add(Page(crawl_id=c.id, url=url, status_code=200, is_html=True, indexable=True, title=title, h1=h1, word_count=extra.get("words", 600),
                        pagerank=1.0 - i / 100, text=extra.get("text", FILLER),
                        data={"headings": [{"level": 1, "text": h1}] + [{"level": 2, "text": h} for h in heads], "jsonld": extra.get("jsonld", [])}))
        return c.id


def _setup(client, fixture_site, email):
    h = new_user(client, email)
    site = client.post("/api/sites", headers=h, json={"name": "Acme Web", "url": fixture_site.url + "/"}).json()
    b, r = f"https://acme-{site['id']}.test", "https://rival.test"
    with session_scope() as db:  # its own address, so other tests' "latest crawl of the fixture site" lookups are unaffected
        db.get(Site, site["id"]).url = b + "/"
    _crawl(site["id"], None, [
        (b + "/", "Acme Web home", "Acme Web", [], {}),
        (b + "/web-design/", "Web Design Services", "Web Design Services", ["Custom websites", "Responsive design"],
         {"text": "We build custom websites with responsive design for local companies. " + FILLER}),
        (b + "/brand-strategy/", "Brand Strategy Workshops", "Brand Strategy Workshops", ["Positioning sessions"], {}),
    ])
    with session_scope() as db:
        comp = Competitor(site_id=site["id"], name="Rival Studio", url=r + "/", domain="rival.test")
        db.add(comp)
        db.flush()
        cid = comp.id
    footer = "Quick Links"
    _crawl(site["id"], cid, [
        (r + "/", "Rival Studio", "Rival Studio", [footer], {}),
        (r + "/website-design/", "Website Design Services | Rival Studio", "Website Design Services",
         ["Custom websites", "Website maintenance plans", footer, "Does Rival Studio offer hosting?"], {}),
        (r + "/wordpress-malware-removal/", "WordPress Malware Removal | Rival Studio", "WordPress Malware Removal",
         ["How malware gets in", "Cleanup steps", "What does malware removal cost?", footer], {"jsonld": [{"@context": "https://schema.org", "@type": "Service"}], "words": 1400}),
        (r + "/pricing/", "Pricing | Rival Studio", "Pricing", ["Starter plan", footer], {}),
        (r + "/blog/the-real-cost-of-hiring/", "The real cost of hiring a designer", "The real cost of hiring a designer", ["Budgeting", footer], {}),
    ])
    return h, site, b


def test_gap_report_lists_exact_gaps_from_crawls(client, fixture_site):
    h, site, b = _setup(client, fixture_site, "gaps-a@example.com")
    r = client.get(f"/api/sites/{site['id']}/competitors/gaps", headers=h).json()
    assert r["available"] and r["competitors"][0]["name"] == "Rival Studio"
    pages = {m["their_page"]["url"].rsplit("/", 2)[-2]: m for m in r["missing_pages"]}
    malware = pages["wordpress-malware-removal"]
    assert malware["your_page"] is None and malware["action"] == "Create a new page"
    assert malware["suggested_url"] == b + "/wordpress-malware-removal/"
    assert "website-design" not in pages  # your /web-design/ page covers it
    sect = next(s for s in r["missing_sections"] if s["your_page"]["url"] == b + "/web-design/")
    assert sect["missing_headings"] == ["Website maintenance plans"]  # "Custom websites" is covered; footer and brand headings are ignored
    types = {t["page_type"] for t in r["missing_page_types"]}
    assert "pricing" in types and "careers" not in types  # a blog slug mentioning "hiring" is not a careers page
    assert [s["schema_type"] for s in r["missing_schema"]] == ["Service"]
    qs = [q["question"] for q in r["missing_questions"]]
    assert "What does malware removal cost?" in qs and not any("Rival" in q for q in qs)
    assert any(s["url"] == b + "/brand-strategy/" for s in r["your_strengths"])  # a topic no competitor covers
    other = new_user(client, "gaps-other@example.com")
    assert client.get(f"/api/sites/{site['id']}/competitors/gaps", headers=other).status_code == 404


def test_gap_report_needs_crawls(client, fixture_site):
    h = new_user(client, "gaps-empty@example.com")
    site = client.post("/api/sites", headers=h, json={"name": "Empty", "url": fixture_site.url + "/"}).json()
    r = client.get(f"/api/sites/{site['id']}/competitors/gaps", headers=h).json()
    assert r["available"] is False and "Crawl your website first" in r["reason"]


def test_draft_content_is_grounded_and_saved_as_suggestion(client, fixture_site, monkeypatch):
    h, site, b = _setup(client, fixture_site, "gaps-b@example.com")
    seen = []
    answer = {"title": "WordPress Malware Removal | Acme Web", "meta_description": "Hacked WordPress site? Acme Web removes malware and secures your site.",
              "h1": "WordPress Malware Removal", "intro": "If your WordPress site was hacked, Acme Web cleans it.",
              "sections": [{"h2": "How we remove malware", "content": "We scan files and the database. Pricing starts at $349.", "insert_after": None},
                           {"h2": "Response time", "content": "We respond within [PLACEHOLDER: your response time].", "insert_after": None}],
              "faq": [{"q": "How long does cleanup take?", "a": "[PLACEHOLDER: typical cleanup time]"}],
              "cta": "Contact Acme Web today.",
              "internal_links": [{"anchor": "web design", "url": b + "/web-design/"}, {"anchor": "invented", "url": "https://elsewhere.test/x"}]}

    def handler(req: httpx.Request):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}, "finish_reason": "stop"}]})

    monkeypatch.setattr(ai_prov, "make_client", lambda t: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=t))
    client.put("/api/ai/providers/groq", headers=h, json={"api_key": "gsk_test0123456789abcdefghij"})
    client.put("/api/ai/routes", headers=h, json={"default": {"provider": "groq"}})
    rep = client.get(f"/api/sites/{site['id']}/competitors/gaps", headers=h).json()
    gid = next(m["id"] for m in rep["missing_pages"] if "malware" in m["their_page"]["url"])
    assert client.post(f"/api/sites/{site['id']}/competitors/gaps/nope/draft", headers=h, json={}).status_code == 404
    r = client.post(f"/api/sites/{site['id']}/competitors/gaps/{gid}/draft", headers=h, json={})
    assert r.status_code == 200, r.text
    out = r.json()
    prompt = seen[0]["messages"][-1]["content"]
    assert "never copy or paraphrase competitor sentences" in prompt and "[PLACEHOLDER" in prompt and b + "/web-design/" in prompt
    assert "## How we remove malware" in out["content"] and "Title tag: WordPress Malware Removal | Acme Web" in out["content"]
    assert out["draft"]["internal_links"] == [{"anchor": "web design", "url": b + "/web-design/"}]  # links to other sites are dropped
    assert any(n.startswith("$349") for n in out["numbers_to_verify"])  # a price the website never published is flagged
    assert any("response time" in p for p in out["placeholders"])
    ch = out["change"]
    assert ch["status"] == "suggested" and ch["element"] == "new_page" and ch["url"] == b + "/wordpress-malware-removal/"
    assert ch["original_value"] == "Not on your website" and ch["can_publish_automatically"] is False
    # a section gap is drafted for the existing page, with its current headings as the "current version"
    sid = next(s["id"] for s in rep["missing_sections"])
    sec = client.post(f"/api/sites/{site['id']}/competitors/gaps/{sid}/draft", headers=h, json={}).json()["change"]
    assert sec["element"] == "section" and sec["url"] == b + "/web-design/" and "- Custom websites" in sec["original_value"]
    assert "We build custom websites" in seen[-1]["messages"][-1]["content"]  # the page's own text grounds the new sections
