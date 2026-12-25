"""One competitor business, many service pages: the overview groups by business (registrable domain), page-level analysis keeps every
page as its own record. No network: pages are fakes."""
import asyncio

from app.keywords import insights
from app.services import competitors as comp

from .test_competitor_discovery import CONTACT, _fetcher, _page


def row(competitor, page, keyword, position, words=None, gap="No clear content gap found.", action="Monitor without changes"):
    return {"competitor": competitor, "page": page, "position": position, "keyword": keyword, "topic": page.rsplit("/", 2)[-2],
            "intent": "commercial", "coverage": {"words": words, "headings": 5 if words else None}, "our_page": None, "our_words": None,
            "content_gap": gap, "action": action, "evidence": "observed"}


VERVE = [row("vervemarketinggroup.com", "https://vervemarketinggroup.com/web-design-services/", "website redesign chicago", 4, 900,
             "Topics on their page that yours does not mention: Responsive design", "Add relevant headings"),
         row("vervemarketinggroup.com", "https://vervemarketinggroup.com/seo-agency-services/", "seo marketing agency chicago", 2, 1500,
             "Their page is longer (1500 vs 600 words).", "Expand existing content")]


def test_one_competitor_with_two_service_pages_is_one_business_with_both_pages():
    groups = insights.group_by_competitor(VERVE)
    assert len(groups) == 1 and groups[0]["competitor"] == "vervemarketinggroup.com" and groups[0]["page_count"] == 2
    pages = {p["page"]: p for p in groups[0]["pages"]}
    assert set(pages) == {r["page"] for r in VERVE}
    # each service page keeps its own analysis: words, headings, gap and action are not merged
    seo = pages["https://vervemarketinggroup.com/seo-agency-services/"]
    web = pages["https://vervemarketinggroup.com/web-design-services/"]
    assert seo["coverage"]["words"] == 1500 and web["coverage"]["words"] == 900
    assert seo["searches"][0]["action"] == "Expand existing content" and web["searches"][0]["action"] == "Add relevant headings"
    assert groups[0]["pages"][0]["page"].endswith("/seo-agency-services/")  # best position first


def test_the_same_page_found_through_several_searches_is_one_page_with_each_search():
    rows = [row("zolqix.com", "https://zolqix.com/services/facebook-ads/", "facebook ads chicago", 3, 800),
            row("zolqix.com", "https://www.zolqix.com/services/facebook-ads", "instagram ads chicago", 6, None)]  # www, no slash
    g = insights.group_by_competitor(rows)
    assert len(g) == 1 and g[0]["page_count"] == 1 and g[0]["search_count"] == 2
    p = g[0]["pages"][0]
    assert [s["keyword"] for s in p["searches"]] == ["facebook ads chicago", "instagram ads chicago"]
    assert p["coverage"]["words"] == 800  # the fetched analysis of the page is kept


def test_different_competitors_with_similar_names_stay_separate():
    rows = VERVE + [row("verve-marketing.com", "https://verve-marketing.com/seo/", "seo chicago", 5),
                    row("vervemarketinggroup.co.uk", "https://vervemarketinggroup.co.uk/seo/", "seo chicago", 7)]
    names = [g["competitor"] for g in insights.group_by_competitor(rows)]
    assert sorted(names) == ["verve-marketing.com", "vervemarketinggroup.co.uk", "vervemarketinggroup.com"]


def test_grouping_drops_nothing_and_leaves_the_page_level_rows_unchanged():
    rows = VERVE + [row("pilotdigital.com", "https://pilotdigital.com/", "seo chicago", 1), row("pilotdigital.com",
                    "https://pilotdigital.com/services/ppc-management/", "ppc management chicago", 2)]
    before = [dict(r) for r in rows]
    groups = insights.group_by_competitor(rows)
    assert rows == before  # page-level records are untouched (Recommendations reads them)
    assert sum(len(p["searches"]) for g in groups for p in g["pages"]) == len(rows)
    assert insights.page_key("https://WWW.Rival.com/seo/") == insights.page_key("https://rival.com/seo") == "rival.com/seo"
    assert insights.page_key("https://rival.com/seo/") != insights.page_key("https://rival.com/web-design/")


def test_discovery_finds_one_business_through_several_searches_with_each_service_page():
    inp = comp.discovery_inputs({"services": ["SEO", "Web Design"], "audience": [], "categories": []},
                                {"places": ["chicago"], "country": "us", "country_name": "United States",
                                 "country_source": "the verified address in the Business Profile"}, True)
    ld = [{"@type": "ProfessionalService", "name": "Verve", "address": {"addressLocality": "Chicago", "addressRegion": "IL"}}]
    pages = {"https://verve-example.com/": _page("Verve Marketing Group | SEO and Web Design Chicago", "Get a free quote. 1 Main St, Chicago, IL 60601",
                                          CONTACT, ld, ["SEO", "Web Design"])}
    serp = {"seo chicago": [{"position": 2, "url": "https://verve-example.com/seo-agency-services/", "title": "SEO Agency Services | Verve"}],
            "web design chicago": [{"position": 4, "url": "https://www.verve-example.com/web-design-services/", "title": "Web Design Services | Verve"}]}
    out = asyncio.run(comp.discover(serp, "ours.test", inp, set(), fetch=_fetcher(pages)))
    assert [c["domain"] for c in out["competitors"]] == ["verve-example.com"]  # one business, not one per search or per page
    rp = out["competitors"][0]["ranking_pages"]
    assert {p["url"] for p in rp} == {"https://verve-example.com/seo-agency-services/", "https://www.verve-example.com/web-design-services/"}
    rows = insights.competitor_comparison(out["competitors"], {}, {}, {})
    assert len(rows) == 2 and len(insights.group_by_competitor(rows)) == 1  # two page records, one business in the overview


def test_saved_competitor_stays_one_record_with_the_owners_decision(client, auth):
    from app.db import session_scope
    from app.models import Competitor
    site = client.post("/api/sites", headers=auth, json={"name": "Group", "url": "https://grouping-owner.test/"}).json()
    v = {"domain": "verve.test", "name": "Verve", "website": "https://verve.test/", "location": "Chicago", "type": "Direct",
         "services_in_common": ["SEO", "Web Design"], "classification": "direct", "category": "direct",
         "ranking_pages": [{"query": "seo chicago", "position": 2, "url": "https://verve.test/seo-agency-services/"},
                           {"query": "web design chicago", "position": 4, "url": "https://verve.test/web-design-services/"}]}
    with session_scope() as db:
        comp.refresh_saved(db, site["id"], {"market": "Chicago", "competitors": [v]}, set())
        row_ = db.query(Competitor).filter_by(site_id=site["id"], domain="verve.test").one()
        row_.details = dict(row_.details, decision="rejected")
    with session_scope() as db:
        comp.refresh_saved(db, site["id"], {"market": "Chicago", "competitors": [v]}, set())
        rows = db.query(Competitor).filter_by(site_id=site["id"], domain="verve.test").all()
        assert len(rows) == 1 and rows[0].details["decision"] == "rejected"
        assert len(rows[0].details["ranking_pages"]) == 2  # both service pages stay on the one record


def test_the_same_business_cannot_be_added_twice_per_project_but_other_projects_are_independent(client, auth):
    a = client.post("/api/sites", headers=auth, json={"name": "A", "url": "https://iso-a.test/"}).json()
    b = client.post("/api/sites", headers=auth, json={"name": "B", "url": "https://iso-b.test/"}).json()
    r1 = client.post(f"/api/sites/{a['id']}/competitors", headers=auth, json={"url": "https://vervemarketinggroup.com/web-design-services/"})
    assert r1.status_code == 201, r1.text
    r2 = client.post(f"/api/sites/{a['id']}/competitors", headers=auth, json={"url": "https://www.vervemarketinggroup.com/seo-agency-services/"})
    assert r2.status_code == 409 and "already one of this project's competitors" in r2.json()["detail"]
    assert client.post(f"/api/sites/{b['id']}/competitors", headers=auth, json={"url": "https://vervemarketinggroup.com/"}).status_code == 201
    other = client.post("/api/auth/register", json={"email": "group-other@example.com", "password": "correct horse battery"})
    h2 = {"Authorization": f"Bearer {other.json()['access_token']}"}
    assert client.get(f"/api/sites/{a['id']}/competitors", headers=h2).status_code in (403, 404)
    names = [c["domain"] for c in client.get(f"/api/sites/{a['id']}/competitors", headers=auth).json()["competitors"]]
    assert names.count("vervemarketinggroup.com") == 1
