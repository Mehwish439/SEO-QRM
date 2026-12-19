"""Page optimisation report: the page is read before anything is suggested, Search Console numbers are exact per query and page,
and every generated element is saved as a suggested change for review (never published).

Crawl, links and Search Console rows are written to the database directly so the numbers are deterministic. AI HTTP is mocked."""
from __future__ import annotations

import json
from datetime import date, timedelta

import httpx

from app.ai_providers import providers as ai_prov
from app.db import session_scope
from app.models import Crawl, GscRow, Link, Page, Recommendation, Site, utcnow
from tests.test_qrm import new_user

END = date(2026, 12, 5)
INTRO = ("Tired of wasted ad spend? We manage pay per click campaigns for Chicago companies and report every lead. "
         "Our team plans, builds and optimises Google Ads accounts.")
TEXT = ("Acme PPC Management " + INTRO + " Our process starts with an audit of your account. "
        + " ".join(["We write ads, set budgets and track conversions for local businesses."] * 25))
BLOG_TEXT = ("Choosing an agency is hard. Many owners compare ppc management providers before they hire one. " + " ".join(["More advice here."] * 40))


def _setup(client, fixture_site, email, gsc=True):
    h = new_user(client, email)
    site = client.post("/api/sites", headers=h, json={"name": "Acme", "url": fixture_site.url + "/"}).json()
    b = f"https://acme-pr-{site['id']}.test"
    ppc, home, blog, contact, svc = b + "/ppc-management/", b + "/", b + "/blog/choosing-an-agency/", b + "/contact/", b + "/seo/"
    footer = [{"level": 2, "text": "Newsletter"}, {"level": 3, "text": "630 000 0000"}]
    with session_scope() as db:
        db.get(Site, site["id"]).url = b + "/"
        c = Crawl(site_id=site["id"], status="completed", start_url=b + "/", finished_at=utcnow(), pages_crawled=5, stats={})
        db.add(c)
        db.flush()
        pages = {}
        for url, title, h1, meta, heads, text, extra in [
            (ppc, "PPC Management | Acme", "Acme PPC Management", None,
             [{"level": 3, "text": "93%"}, {"level": 2, "text": "Our Process"}, {"level": 2, "text": "Why Work With Us"}, {"level": 2, "text": "FAQ"}],
             TEXT, {"images": [{"src": b + "/logo.png", "alt": ""}, {"src": b + "/team.jpg", "alt": ""}, {"src": b + "/chart.png", "alt": "Results chart"}],
                    "jsonld": [{"@context": "https://schema.org", "@type": "Organization", "name": "Acme"}]}),
            (home, "Acme digital marketing", "Acme", "Digital marketing for Chicago companies.", [], "Welcome to Acme. " + " ".join(["We help local firms."] * 30),
             {"images": [{"src": b + "/logo.png", "alt": ""}]}),
            (blog, "Choosing an agency", "Choosing an agency", "Advice.", [{"level": 2, "text": "Questions to ask"}], BLOG_TEXT,
             {"images": [{"src": b + "/logo.png", "alt": ""}]}),
            (contact, "Contact Acme", "Contact us", "Get in touch.", [], "Call or write to us. " + " ".join(["Office hours apply."] * 20), {}),
            (svc, "SEO services | Acme", "SEO services", "SEO.", [], "We do SEO. " + " ".join(["Search engine optimisation work."] * 30),
             {"images": [{"src": b + "/logo.png", "alt": ""}]}),
        ]:
            p = Page(crawl_id=c.id, url=url, status_code=200, is_html=True, indexable=True, title=title, h1=h1, meta_description=meta,
                     word_count=len(text.split()), pagerank=0.5, text=text,
                     data={"headings": [{"level": 1, "text": h1}] + heads + footer, **extra})
            db.add(p)
            db.flush()
            pages[url] = p
        for src, dst, anchor in [(ppc, contact, "Request a Free Audit"), (ppc, svc, "SEO services"), (home, ppc, "PPC"), (svc, ppc, "PPC management"),
                                 (home, contact, "Contact"), (blog, home, "Home")]:
            db.add(Link(crawl_id=c.id, source_page_id=pages[src].id, source_url=src, target_url=dst, anchor=anchor, kind="a", is_internal=True,
                        target_status=200))
        if gsc:
            rows = [(ppc, "ppc management chicago", 40, 1, 12.0), (ppc, "chicago ppc consultant", 10, 0, 25.0), (svc, "ppc management chicago", 5, 0, 60.0),
                    (ppc, "ppc management", 8, 0, 30.0), (svc, "seo chicago", 30, 2, 9.0)]
            for i in range(2):  # two days so sums are tested
                for page, q, imp, clk, pos in rows:
                    db.add(GscRow(site_id=site["id"], dataset="query_page", day=END - timedelta(days=i), query=q, page=page, clicks=clk,
                                  impressions=imp, position=pos))
            db.add(GscRow(site_id=site["id"], dataset="query_page", day=END - timedelta(days=60), query="ppc management chicago", page=ppc,
                          clicks=50, impressions=999, position=3.0))  # outside the 28-day window: must not be counted
        rec = Recommendation(site_id=site["id"], rule_id="kw:ppc-management-chicago", url=ppc, title=f"Strengthen {ppc} for “ppc management chicago”",
                             category="keywords", severity="high", priority=70, status="pending", source="keywords",
                             related_keywords=["ppc management chicago", "ppc management", "ppc management chicago il"])
        db.add(rec)
        db.flush()
        rid = rec.id
    return h, site, {"ppc": ppc, "home": home, "blog": blog, "contact": contact, "svc": svc, "rec": rid}


def _report(client, h, site, url, **params):
    return client.get(f"/api/sites/{site['id']}/page-report", headers=h, params={"url": url, **params})


def test_report_reads_the_actual_page(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "pr-a@example.com")
    r = _report(client, h, site, u["ppc"])
    assert r.status_code == 200, r.text
    p = r.json()["page"]
    assert (p["title"], p["h1"], p["meta_description"]) == ("PPC Management | Acme", "Acme PPC Management", None)
    heads = [x["text"] for x in p["headings"]]
    assert heads == ["Our Process", "Why Work With Us", "FAQ"]  # numeric "93%" and site-wide footer headings are not content
    assert p["template_headings_hidden"] >= 2
    assert p["intro"].startswith("Tired of wasted ad spend?")
    assert p["ctas"] == [{"text": "Request a Free Audit", "destination": u["contact"]}]
    assert p["internal_links_in_count"] == 2 and {x["url"] for x in p["internal_links_in"]} == {u["home"], u["svc"]}
    assert p["images_missing_alt"] == 1  # team.jpg; the logo is on every page (template) and is not counted
    assert p["schema_types"] == ["Organization"]


def test_search_console_is_exact_per_query_and_page(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "pr-b@example.com")
    rep = _report(client, h, site, u["ppc"], rec_id=u["rec"]).json()
    g = rep["search_console"]
    assert g["available"] and g["end"] == END.isoformat() and g["start"] == (END - timedelta(days=27)).isoformat()
    top = g["queries"][0]
    assert (top["query"], top["impressions"], top["clicks"], top["position"], top["ctr"]) == ("ppc management chicago", 80, 2, 12.0, 2.5)
    assert top["cannibalised"] and top["also_shown"][0]["page"] == u["svc"]  # the other page shown for the same query
    assert "seo chicago" not in [q["query"] for q in g["queries"]]  # another page's query is not this page's
    assert g["page_totals"]["impressions"] == 116 and g["page_totals"]["clicks"] == 2
    k = g["keywords"]
    ex = {e["keyword"]: e for e in k["exact"]}
    assert ex["ppc management chicago"]["impressions_this_page"] == 80 and ex["ppc management chicago"]["impressions_all_pages"] == 90
    assert ex["ppc management chicago il"]["impressions_this_page"] == 0 and ex["ppc management chicago il"]["ranking_pages"] is None
    assert k["cluster_impressions_this_page"] == 96 and k["page_impressions_all_queries"] == 116  # exact, cluster and page kept apart
    assert "not search volume" in g["note"]
    cov = {c["query"]: c for c in rep["coverage"]}
    assert cov["chicago ppc consultant"]["missing_words"] == ["consultant"] and cov["ppc management chicago"]["on_page"]
    assert rep["recommendation"]["id"] == u["rec"]


def test_checks_cite_the_data(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "pr-c@example.com")
    checks = {c["element"]: c for c in _report(client, h, site, u["ppc"]).json()["checks"]}
    assert checks["meta_description"]["status"] == "missing" and checks["meta_description"]["current"] == "Not available"
    assert checks["title"]["status"] == "improve" and "ppc management chicago" in checks["title"]["finding"]
    assert checks["sections"]["status"] == "improve" and "consultant" in checks["sections"]["finding"]
    assert checks["cta"]["status"] == "good" and checks["images"]["status"] == "improve"
    assert checks["internal_links"]["status"] == "improve"  # 2 linking pages


def test_link_opportunities_use_real_pages_only(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "pr-d@example.com")
    ops = _report(client, h, site, u["ppc"]).json()["link_opportunities"]
    assert ops, "the blog post mentions 'ppc management' without linking"
    o = ops[0]
    assert o["source_url"] == u["blog"] and o["destination"] == u["ppc"] and o["anchor"].lower() == "ppc management"
    assert "ppc management" in o["placement"].lower()
    assert u["svc"] not in [x["source_url"] for x in ops]  # already links to the page


def test_missing_data_is_stated(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "pr-e@example.com", gsc=False)
    rep = _report(client, h, site, u["ppc"]).json()
    assert rep["search_console"]["available"] is False and "Search Console" in rep["search_console"]["message"]
    assert any("Search Console" in n for n in rep["data_notes"])
    assert {c["element"]: c for c in rep["checks"]}["sections"]["status"] == "not_available"
    missing = _report(client, h, site, f"https://acme-pr-{site['id']}.test/not-crawled/").json()
    assert missing["available"] is False and "No analysis was made" in missing["message"]
    other = new_user(client, "pr-e2@example.com")
    assert _report(client, other, site, u["ppc"]).status_code == 404


def _mock_ai(monkeypatch, client, h, answers):
    seen = []

    def handler(req: httpx.Request):
        body = json.loads(req.content)
        seen.append(body)
        prompt = body["messages"][-1]["content"]
        key = next(k for k in answers if k in prompt)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answers[key])}, "finish_reason": "stop"}]})

    monkeypatch.setattr(ai_prov, "make_client", lambda t: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=t))
    client.put("/api/ai/providers/groq", headers=h, json={"api_key": "gsk_test0123456789abcdefghij"})
    client.put("/api/ai/routes", headers=h, json={"default": {"provider": "groq"}})
    return seen


def test_generate_sections_with_placement_saved_for_review(client, fixture_site, monkeypatch):
    h, site, u = _setup(client, fixture_site, "pr-f@example.com")
    seen = _mock_ai(monkeypatch, client, h, {"Write 2-4 sections": {"sections": [
        {"action": "add", "h2": "PPC consultant support in Chicago", "content": "Need a PPC consultant? Our team reviews your account in Lincoln Park. We cut costs by 40%.",
         "insert_after": "Our Process", "expands": None, "reason": "‘chicago ppc consultant’ has 20 impressions and the word is not on the page",
         "image": {"topic": "Team reviewing a Google Ads account", "alt": "Acme team reviewing a Google Ads account"},
         "internal_link": {"anchor": "PPC consultant", "url": "https://elsewhere.test/x"}},
        {"action": "expand", "h2": "How our process works", "content": "We audit, build and optimise. See our SEO services too.", "insert_after": "Nowhere",
         "expands": "Our Process", "reason": "", "image": None, "internal_link": {"anchor": "SEO services", "url": u["svc"]}},
        {"action": "add", "h2": "Account managers", "content": "Your account manager reports monthly.", "insert_after": "FAQ", "expands": None, "reason": "",
         "image": None, "internal_link": {"anchor": "account manager", "url": u["ppc"]}}]}})
    r = client.post(f"/api/sites/{site['id']}/page-report/generate", headers=h, json={"url": u["ppc"], "element": "sections", "rec_id": u["rec"]})
    assert r.status_code == 200, r.text
    ch = r.json()["changes"][0]
    prompt = seen[0]["messages"][-1]["content"]
    assert "Our Process" in prompt and "chicago ppc consultant" in prompt and "Never invent testimonials" in prompt
    assert ch["status"] == "suggested" and ch["element"] == "section" and ch["can_publish_automatically"] is False
    secs = ch["details"]["sections"]
    assert secs[0]["placement_verified"] and secs[0]["internal_link"] is None  # links outside the website are dropped
    assert secs[1]["action"] == "expand" and not secs[1]["placement_verified"] and secs[1]["internal_link"]["url"] == u["svc"]
    assert secs[2]["internal_link"] is None  # a link from the page to itself is dropped
    assert "Add after the section “Our Process”" in ch["proposed_value"] and "choose the place yourself" in ch["proposed_value"]
    assert "40%" in ch["details"]["numbers_to_verify"]  # a number the page never published
    assert ch["details"]["names_to_verify"] == ["Lincoln Park"]  # a place the page never mentions
    assert "Do not name places" in prompt
    assert "- Our Process" in ch["original_value"]
    with session_scope() as db:
        assert db.get(Recommendation, u["rec"]).status == "in_progress"  # drafted, not applied
    rep = _report(client, h, site, u["ppc"]).json()
    assert rep["changes"][0]["id"] == ch["id"] and rep["changes"][0]["status"] == "suggested"


def test_generate_cta_schema_and_refusals(client, fixture_site, monkeypatch):
    h, site, u = _setup(client, fixture_site, "pr-g@example.com")
    _mock_ai(monkeypatch, client, h, {"Improve the calls to action": {"ctas": [
        {"text": "Get a free PPC audit", "placement": "top", "destination": u["contact"], "reason": "commercial queries"},
        {"text": "Book a call", "placement": "Why Work With Us", "destination": "https://invented.test/book", "reason": ""}]}})
    gen = lambda el, url=u["ppc"]: client.post(f"/api/sites/{site['id']}/page-report/generate", headers=h, json={"url": url, "element": el})  # noqa: E731
    cta = gen("cta").json()["changes"][0]
    assert cta["element"] == "cta" and cta["details"]["ctas"][0]["destination"] == u["contact"]
    assert cta["details"]["ctas"][1]["destination"] is None and "[PLACEHOLDER" in cta["proposed_value"]  # invented URL replaced
    sch = gen("schema").json()["changes"][0]
    assert sch["source"] == "rule" and sch["ai_provider"] is None and sch["details"]["schema_type"] == "Service"
    block = json.loads(sch["proposed_value"].split("\n", 1)[1].rsplit("\n", 1)[0])
    assert block["@type"] == "Service" and block["name"] == "Acme PPC Management" and "PLACEHOLDER" in block["areaServed"]
    bad = gen("title", f"https://acme-pr-{site['id']}.test/not-crawled/")
    assert bad.status_code == 422 and "not in the latest crawl" in bad.json()["detail"]
    assert gen("nonsense").status_code == 422


def test_keyword_recommendation_opens_the_page_report(client, fixture_site, monkeypatch):
    h, site, u = _setup(client, fixture_site, "pr-h@example.com")
    recs = client.get(f"/api/sites/{site['id']}/recommendations", headers=h, params={"group": "potential"}).json()
    rec = next(x for x in recs["items"] if x["id"] == u["rec"])
    a = rec["action"]
    assert a["drafting"] == "page_report" and a["page_report_url"] == u["ppc"]
    assert {"location": "Title tag", "current": "PPC Management | Acme", "suggested": None} in a["pairs"]
    assert "No exact replacement" not in json.dumps(a)
    seen = _mock_ai(monkeypatch, client, h, {"alternative versions": {"variations": [
        {"text": "PPC Management in Chicago that turns ad spend into leads.", "rationale": "covers the top query"}]}})
    r = client.post(f"/api/recommendations/{u['rec']}/draft-change", headers=h, json={"element": "meta_description", "variations": 1})
    assert r.status_code == 200, r.text
    ch = r.json()["change"]
    assert ch["element"] == "meta_description" and ch["target_query"] == "ppc management chicago" and ch["status"] == "suggested"
    assert ch["details"]["recommendation_id"] == u["rec"]
    assert "PPC Management | Acme" in seen[0]["messages"][-1]["content"]  # the prompt carries the real page
