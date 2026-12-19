"""Growth Plan: structured sections from measured data; keyword variations grouped per page; new-page ideas checked against
existing pages (no duplicates, no services the site never mentions); competitor brand words are not topics."""
from __future__ import annotations

from collections import Counter

from app.db import session_scope
from app.models import Competitor, Crawl, Page, Recommendation, utcnow
from app.services import competitors as comp
from app.services import growth_plan
from tests.test_page_report import _setup
from tests.test_qrm import new_user

SECTIONS = {"analytics", "technical", "search_console", "existing_pages", "new_pages", "content", "competitors", "internal_linking", "conversion", "roadmap", "tracking", "serp", "ai_recommendations",
            "clusters", "content_strategy", "ctr", "competitor_strategy",  # Stage 3 sections
            "trends"}  # Google Trends intelligence
FILLER = " ".join(["Helpful explanation for business owners about websites and search."] * 30)


def _add(site_id, u, extra_recs=()):
    with session_scope() as db:
        for rule, url, title, kws in extra_recs:
            db.add(Recommendation(site_id=site_id, rule_id=rule, url=url, title=title, category="keywords", severity="medium", priority=50, status="pending",
                                  source="keywords", related_keywords=kws, details={"cluster": kws[0]}))


def _rival(site_id):
    with session_scope() as db:
        c = Competitor(site_id=site_id, name="Seven Seas Web Design", url="https://sevenseaswebdesign.test/", domain="sevenseaswebdesign.test")
        db.add(c)
        db.flush()
        cr = Crawl(site_id=site_id, competitor_id=c.id, status="completed", start_url="x", finished_at=utcnow(), pages_crawled=4, stats={})
        db.add(cr)
        db.flush()
        for i, (path, title, heads) in enumerate([
            ("/", "Seven Seas Web Design", []),
            ("/wordpress-malware-removal/", "WordPress Malware Removal", ["How malware gets in", "Cleanup steps"]),
            ("/blog/how-to-choose-a-ppc-agency/", "How to choose a PPC agency in 2026", ["Questions to ask"]),
            ("/the-seven-seas-advantage/", "The Seven Seas Advantage", ["Why us"]),
        ]):
            db.add(Page(crawl_id=cr.id, url="https://sevenseaswebdesign.test" + path, status_code=200, is_html=True, indexable=True, title=title, h1=title,
                        word_count=800, pagerank=1 - i / 10, text=FILLER, data={"headings": [{"level": 1, "text": title}] + [{"level": 2, "text": h} for h in heads]}))


def test_plan_has_every_section_and_exact_numbers(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "gp-a@example.com")
    r = client.get(f"/api/sites/{site['id']}/growth-plan", headers=h)
    assert r.status_code == 200, r.text
    p = r.json()
    assert set(p["sections"]) == SECTIONS
    assert set(p["cards"]) == {"health_score", "critical_issues", "high_priority_opportunities", "existing_pages_to_improve", "new_page_opportunities",
                               "commercial_keyword_opportunities", "pending_actions", "organic_sessions",
                               "topic_clusters", "content_opportunities", "technical_tasks", "quick_wins"}
    qs = {q["query"]: q for q in p["sections"]["search_console"]["queries"]}
    q = qs["ppc management chicago"]
    assert (q["impressions"], q["clicks"], q["ranking_url"]) == (90, 2, u["ppc"])  # both pages' exact rows, 28-day window only
    assert q["current_title"] == "PPC Management | Acme" and q["current_h1"] == "Acme PPC Management"
    assert q["cannibalised"] is True and {x["page"] for x in q["pages"]} == {u["ppc"], u["svc"]}
    assert "not search volume" in p["sections"]["search_console"]["note"]
    assert any(n.startswith("Google Analytics 4: not connected") for n in p["data_notes"])
    for item in p["sections"]["existing_pages"]["items"] + p["sections"]["technical"]["items"]:
        assert {"title", "url", "priority", "reason", "evidence", "steps", "effort", "status"} <= set(item)
    assert {t["window"] for t in p["sections"]["roadmap"]["tasks"]} <= {"1-30", "31-60", "61-90"}
    assert all({"owner", "completion", "dependencies", "instructions"} <= set(t) for t in p["sections"]["roadmap"]["tasks"])
    assert client.get(f"/api/sites/{site['id']}/growth-plan", headers=new_user(client, "gp-a2@example.com")).status_code == 404  # another account


def test_keyword_variations_are_one_item_per_page(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "gp-b@example.com")
    _add(site["id"], u, [("kw:chicago-ppc", u["ppc"], "Strengthen ppc for chicago ppc", ["chicago ppc", "chicago ppc agency"])])
    items = client.get(f"/api/sites/{site['id']}/growth-plan", headers=h).json()["sections"]["existing_pages"]["items"]
    ppc = [i for i in items if i["url"] == u["ppc"]]
    assert len(ppc) == 1, "two keyword recommendations for the same page are one item"
    assert len(ppc[0]["recommendation_ids"]) == 2 and {"chicago ppc agency", "ppc management chicago"} <= set(ppc[0]["keyword_variations"])
    assert ppc[0]["page_report"] == u["ppc"] and ppc[0]["performance"]["impressions"] == 116
    assert any("Meta description" in s for s in ppc[0]["steps"])  # the real page has no meta description


def test_new_pages_are_checked_against_existing_pages(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "gp-c@example.com")
    _add(site["id"], u, [("kw:seo-services", "new-page:seo-services", "Create a page for “seo services”", ["seo services"]),
                         ("kw:underwater-welding", "new-page:underwater-welding", "Create a page for “underwater welding”", ["underwater welding"])])
    _rival(site["id"])
    p = client.get(f"/api/sites/{site['id']}/growth-plan", headers=h).json()
    new = {i["topic"]: i for i in p["sections"]["new_pages"]["items"]}
    assert new["seo services"]["classification"] == "existing_page_improvement" and new["seo services"]["closest_page"] == u["svc"]
    assert new["underwater welding"]["classification"] == "not_relevant"  # never mentioned on the site, no Search Console demand
    assert "confirm you offer it" in " ".join(new["underwater welding"]["evidence"])
    assert "The Seven Seas Advantage" not in new  # a page about the competitor's own brand is not an idea
    assert p["cards"]["new_page_opportunities"] == sum(1 for i in new.values() if i["classification"] not in ("existing_page_improvement", "not_relevant"))
    rows = {x["topic"]: x for x in p["sections"]["competitors"]["items"]}
    assert rows["The Seven Seas Advantage"]["classification"] == "no_relevant_opportunity"
    assert rows["WordPress Malware Removal"]["classification"] == "missing_service" and rows["WordPress Malware Removal"]["offers_service"] == "not found on your site"
    assert rows["How to choose a PPC agency in 2026"]["page_type"] in ("blog", "informational")


def test_competitor_brand_words_are_not_topic_gaps():
    own = Counter({"web design": 3, "chicago": 2, "seo": 4, "design": 3, "web": 3})
    noise = comp.brand_noise("Seven Seas Web Design & Digital Agency Chicago", "sevenseaswebdesign.com", own)
    assert noise("seven seas") and noise("portfolio seven") and noise("seas")
    assert not noise("malware removal") and not noise("chicago web")  # generic words in a business name are kept


def test_article_titles_are_not_service_pages():
    assert growth_plan.is_article("How Much Does a Small Business Website Cost in Chicago?")
    assert growth_plan.is_article("Contractor Website Design Lake County IL: 7 Proven Fixes")
    assert not growth_plan.is_article("WordPress Malware Removal & Hacked Site Repair")
    assert growth_plan.competitor_page_type("https://x.test/website-cost-chicago/", "How much does a website cost in Chicago?") == "informational"
