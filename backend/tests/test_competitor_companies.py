"""Competitor discovery returns companies: directories, platforms and junk search results are never competitors."""
from __future__ import annotations

import asyncio

from sqlalchemy import select

from app.api import keyword_agent as ka
from app.db import session_scope
from app.models import Competitor
from app.serp import analyzer
from app.services import competitors as comp
from tests.test_competitor_discovery import CONTACT, _fetcher, _page
from tests.test_competitor_intel import _make_site

OURS = ["SEO", "PPC Management", "Web Design"]
PLACES = ("chicago",)


def _r(url, title, snippet="", pos=1):
    return {"position": pos, "url": url, "title": title, "snippet": snippet}


def _disc(serp, pages, **kw):
    return asyncio.run(comp.discover(serp, "ours.test", OURS, fetch=_fetcher(pages), places=PLACES, **kw))


CHICAGO_AGENCY = _page("Windy Digital | Pay-Per-Click and Search Engine Optimization", "Windy Digital, 1 N State St, Chicago, IL 60602. (312) 555-0101.",
                       CONTACT, headings=["Search Engine Optimization", "Pay-Per-Click Advertising", "Website Design"])


# directories are discovery sources only -------------------------------------------------------------------------------------
def test_directory_companies_are_extracted_and_verified_on_their_own_websites():
    directory = _page("Top SEO companies in Chicago", links=[{"url": "https://windydigital.com/", "anchor": "Windy Digital"},
                                                             {"url": "https://unreachable-agency.com/", "anchor": "Unreachable Agency"},
                                                             {"url": "https://www.facebook.com/x", "anchor": "Facebook"}])
    serp = {"seo company chicago": [_r("https://clutch.co/us/agencies/seo/chicago", "Top SEO Companies in Chicago", "SEO companies Chicago")]}
    out = _disc(serp, {"https://clutch.co/us/agencies/seo/chicago": directory, "https://windydigital.com/": CHICAGO_AGENCY})
    doms = [c["domain"] for c in out["competitors"]]
    assert doms == ["windydigital.com"]  # verified on its own website, not because a directory listed it
    assert "clutch.co" not in doms and all(c["domain"] != "facebook.com" for c in out["competitors"] + out["unverified"])
    assert out["competitors"][0]["found_via"] == ["clutch.co"]
    # a listed company whose website cannot be read stays an unverified candidate with a reason
    un = {u["domain"]: u for u in out["unverified"]}
    assert "unreachable-agency.com" in un and un["unreachable-agency.com"]["reason"]


def test_different_wording_is_not_rejected():
    # our "SEO" / "PPC Management" vs its "Search Engine Optimization" / "Pay-Per-Click Advertising"
    serp = {"seo chicago": [_r("https://windydigital.com/", "Windy Digital", "Chicago SEO agency")]}
    out = _disc(serp, {"https://windydigital.com/": CHICAGO_AGENCY})
    c = out["competitors"][0]
    assert c["domain"] == "windydigital.com" and c["category"] == "direct" and c["geo_confidence"] == "high"
    assert {"SEO", "PPC Management"} <= set(c["services_in_common"])


def test_platforms_and_search_engines_are_ignored_and_never_directories():
    serp = {"seo chicago": [_r("https://www.google.com/maps?q=seo", "SEO Chicago - Google Maps", "SEO Chicago"),
                            _r("https://www.facebook.com/windy", "Windy Digital | Facebook", "SEO Chicago"),
                            _r("https://www.reddit.com/r/SEO/x", "Best SEO agency in Chicago?", "SEO Chicago"),
                            _r("https://windydigital.com/", "Windy Digital", "Chicago SEO agency", 4)]}
    out = _disc(serp, {"https://windydigital.com/": CHICAGO_AGENCY})
    assert [c["domain"] for c in out["competitors"]] == ["windydigital.com"]
    assert {"google.com", "facebook.com", "reddit.com"} <= set(out["platforms_ignored"])
    assert not {d["domain"] for d in out["sources"]} & {"google.com", "facebook.com", "reddit.com"}
    assert comp.classify_source("meta.com") == "platform" and comp.classify_source("windydigital.com") == "candidate"


def test_junk_results_are_rejected_before_any_fetch():
    seen = []

    async def fetch(urls, limit=40):
        seen.extend(urls)
        return await _fetcher({"https://windydigital.com/": CHICAGO_AGENCY})(urls, limit)

    serp = {"seo company chicago": [_r("https://fbr.gov.pk/", "Federal Board of Revenue", "Income tax returns and customs duty"),
                                    _r("https://visitlofoten.com/", "Visit Lofoten", "Hiking and northern lights in Norway"),
                                    _r("https://windydigital.com/", "Windy Digital", "SEO company in Chicago")]}
    out = asyncio.run(comp.discover(serp, "ours.test", OURS, fetch=fetch, places=PLACES))
    assert {j["domain"] for j in out["junk"]} == {"fbr.gov.pk", "visitlofoten.com"}
    assert not any("fbr.gov.pk" in u or "visitlofoten" in u for u in seen)
    assert [c["domain"] for c in out["competitors"]] == ["windydigital.com"]


def test_regional_national_and_organic_competitors_are_separate_categories():
    national = _page("Nation SEO | SEO and PPC Management for businesses nationwide", "We serve clients nationwide across the United States.",
                     CONTACT, headings=["SEO", "PPC Management"])
    article = _page("What is SEO? A beginner's guide", "SEO stands for search engine optimization.")
    serp = {"seo chicago": [_r("https://nationseo.com/", "Nation SEO", "SEO agency", 1), _r("https://blogsite.com/blog/what-is-seo", "What is SEO? A guide", "SEO", 2)],
            "seo company chicago": [_r("https://nationseo.com/", "Nation SEO", "SEO company", 1), _r("https://windydigital.com/", "Windy Digital", "SEO company Chicago", 2)]}
    out = _disc(serp, {"https://nationseo.com/": national, "https://windydigital.com/": CHICAGO_AGENCY, "https://blogsite.com/blog/what-is-seo": article})
    by = {c["domain"]: c for c in out["competitors"]}
    assert by["windydigital.com"]["category"] == "direct"
    assert by["nationseo.com"]["category"] == "indirect" and by["nationseo.com"]["geo_confidence"] == "low"
    organic = {o["domain"] for o in out["organic_competitors"]}
    assert "nationseo.com" in organic  # ranks in two searches: an organic search competitor, recorded separately from the business category
    assert "blogsite.com" not in by and "blogsite.com" in {c["domain"] for c in out["content_competitors"]}


# persistence ---------------------------------------------------------------------------------------------------------------
def test_directories_and_platforms_are_never_saved(client, fixture_site):
    h, sid, _b, _crawl = _make_site(client, fixture_site, "cc-save@example.com")

    def found(dom, **extra):
        return {"domain": dom, "name": dom, "website": f"https://{dom}/", "location": "Chicago, IL", "type": "Direct", "services_in_common": ["SEO"],
                "why": "w", "ranking_pages": [], "overlapping_keywords": [], "visibility": {}, "evidence_pages": [], "evidence": {}, **extra}
    disc = {"competitors": [found("windydigital.com", category="direct", category_label="Direct competitor", geo_confidence="high",
                                  verification="verified on its own website", analysis={"services_offered": ["SEO"]}, found_via=["clutch.co"]),
                            found("clutch.co"), found("yelp.com"), found("facebook.com"), found("google.com")], "market": "Chicago (United States)"}
    with session_scope() as db:
        res = comp.refresh_saved(db, sid, disc, set())
    assert res["saved"] == 1
    with session_scope() as db:
        rows = db.scalars(select(Competitor).where(Competitor.site_id == sid)).all()
        assert [r.domain for r in rows] == ["windydigital.com"]
    saved = client.get(f"/api/sites/{sid}/competitors", headers=h).json()["competitors"][0]
    assert saved["category_label"] == "Direct competitor" and saved["geo_confidence"] == "high" and saved["found_via"] == ["clutch.co"]
    assert saved["analysis"] == {"services_offered": ["SEO"]}


# provider failure is never a false zero --------------------------------------------------------------------------------------
def test_outcome_distinguishes_failure_junk_candidates_and_verified():
    failed = [{"status": "failed"}, {"status": "failed"}]
    assert ka.discovery_outcome("ran", [], [], failed, [], 0)["key"] == "provider_failure"
    assert ka.discovery_outcome("search_failed", [], [], [], [], 0)["key"] == "provider_failure"
    assert ka.discovery_outcome("needs_input", [], [], [], [], 0)["key"] == "inputs_missing"
    assert ka.discovery_outcome("ran", [], [{"domain": "x"}], [{"status": "ok"}], [], 10)["key"] == "candidates_unverified"
    assert ka.discovery_outcome("ran", [], [], [{"status": "ok"}], [{}] * 8, 10)["key"] == "irrelevant_results"
    got = ka.discovery_outcome("ran", [{"domain": "a"}], [], [{"status": "ok"}, {"status": "failed"}], [], 10)
    assert got["key"] == "verified" and "partial" in got["label"]
    for key in ("provider_failure", "irrelevant_results", "no_companies"):
        label = {"provider_failure": ka.discovery_outcome("ran", [], [], failed, [], 0), "irrelevant_results": ka.discovery_outcome("ran", [], [], [{"status": "ok"}], [{}] * 8, 10),
                 "no_companies": ka.discovery_outcome("ran", [], [], [{"status": "ok"}], [], 10)}[key]["label"]
        assert "no competitors exist" not in label.lower().replace("does not mean no competitors exist", "")


def test_fallback_engines_are_asked_when_default_engines_return_junk(monkeypatch):
    calls = []

    async def search(cfg, q, country="us", lang="en", num=10):
        calls.append(cfg.get("searxng_engines"))
        if not cfg.get("searxng_engines"):
            return {"results": [_r("https://zhihu.com/q", "知乎", "unrelated"), _r("https://fbr.gov.pk/", "Tax", "customs")], "raw_count": 2,
                    "engines_answered": ["bing"], "engines_failed": [{"engine": "google"}], "partial": True}
        return {"results": [_r(f"https://agency{i}.com/", f"Agency {i} | SEO company Chicago", "SEO company in Chicago", i) for i in range(1, 5)],
                "raw_count": 4, "engines_answered": ["yahoo"], "engines_failed": [], "partial": False}

    async def engines(cfg):
        return ["bing", "google", "yahoo"]
    monkeypatch.setattr(analyzer, "search", search)
    monkeypatch.setattr(analyzer, "web_engines", engines)
    out = asyncio.run(ka.search_with_fallback({"provider": "searxng", "searxng_url": "http://searx.test"}, "seo company chicago", "us", "en", ["chicago"]))
    assert calls == [None, "bing,yahoo"]  # the engine that failed is not asked again
    assert out["fallback"]["used"] and out["relevant_results"] == 4 and out["results"][0]["url"] == "https://agency1.com/"
    assert set(out["engines_answered"]) == {"bing", "yahoo"}


def test_engines_that_keep_failing_are_skipped_for_the_rest_of_the_run(monkeypatch):
    calls = []

    async def search(cfg, q, country="us", lang="en", num=10):
        calls.append((q, cfg.get("searxng_engines")))
        if not cfg.get("searxng_engines"):
            return {"results": [_r("https://zhihu.com/q", "unrelated", "unrelated")], "raw_count": 1, "engines_answered": ["bing"],
                    "engines_failed": [{"engine": "google"}], "partial": True}
        return {"results": [_r(f"https://a{i}.com/", f"A{i} SEO company Chicago", "SEO company in Chicago", i) for i in range(1, 5)],
                "raw_count": 4, "engines_answered": ["yahoo"], "engines_failed": [], "partial": False}

    async def engines(cfg):
        return ["bing", "google", "yahoo"]
    monkeypatch.setattr(analyzer, "search", search)
    monkeypatch.setattr(analyzer, "web_engines", engines)
    cfg, state = {"provider": "searxng", "searxng_url": "http://searx.test"}, {}
    for q in ("seo company chicago", "seo agency chicago", "seo services chicago"):
        out = asyncio.run(ka.search_with_fallback(cfg, q, "us", "en", ["chicago"], state))
        assert out["relevant_results"] == 4
    # the first two searches asked the default engines first; the third went straight to the engines that worked
    assert [c[1] for c in calls] == [None, "bing,yahoo", None, "bing,yahoo", "bing,yahoo"]
    assert out["fallback"]["direct"] and "default engines skipped" in out["fallback"]["reason"]


def test_provisional_companies_verified_on_their_websites_are_active(client, fixture_site):
    """No manual service confirmation is needed: a company verified on its own website is an active competitor (marked provisional)."""
    _h, sid, _b, _crawl = _make_site(client, fixture_site, "cc-prov@example.com")
    base = {"website": "", "location": "Chicago, IL", "type": "Direct", "services_in_common": ["SEO"], "why": "w", "provisional": True, "paths": ["provisional"]}
    disc = {"competitors": [dict(base, domain="windydigital.com", name="Windy Digital", category="direct", classification="direct"),
                            dict(base, domain="weakmatch.com", name="Weak", type="Indirect", classification="related")], "market": "Chicago"}
    with session_scope() as db:
        comp.refresh_saved(db, sid, disc, set())
        rows = {r.domain: r for r in db.scalars(select(Competitor).where(Competitor.site_id == sid))}
        assert comp.is_active(rows["windydigital.com"]) and rows["windydigital.com"].details["provisional"]
        assert "verified on its own website" in rows["windydigital.com"].details["reason"]
        assert comp.status_of(rows["weakmatch.com"]) == "needs_review"  # a weak provisional match still waits for review


# ------------------------------------------------------------------------------------------------ validation follow-ups
def test_other_wordings_come_from_the_service_itself_not_an_industry_table():
    def same(a, b):
        return any(rx.search(b) for rx in comp._synonym_patterns(a))  # noqa: SLF001
    assert not hasattr(comp, "EQUIVALENT")  # no hard-coded synonym groups for one industry
    # generic: an acronym matches its spelled-out form and the reverse, in any industry
    assert same("PPC Management", "Pay-Per-Click Advertising") and same("Search Engine Optimization", "SEO audits")
    assert same("MRI Scans", "magnetic resonance imaging") and same("Customer Relationship Management", "a CRM for teams")
    assert not same("Paid Social", "PPC Management") and not same("Web Design", "Paid Search") and not same("Semantic SEO", "PPC")


def test_a_bare_mention_without_an_address_is_medium_location_confidence():
    market = {"places": ["chicago"], "country": "us", "country_name": "United States", "country_source": "the saved target market"}
    inp = comp.discovery_inputs({"services": ["SEO"]}, market, True)
    doc = [{"final_url": "https://x.com/", "title": "Chicago SEO agency", "text": "We help Chicago businesses grow.", "headings": [], "links": []}]
    loc = comp.location_evidence([], doc, inp)
    assert loc["match"] == "local" and loc["level"] == "mentions_city" and comp.GEO_CONFIDENCE[loc["level"]] == "medium"
    addressed = [{"@type": "ProfessionalService", "address": {"streetAddress": "1 Main St", "addressLocality": "Chicago", "addressRegion": "IL"}}]
    full = comp.location_evidence(addressed, doc, inp)
    assert full["level"] in ("has_location", "serves_city") and comp.GEO_CONFIDENCE[full["level"]] == "high"


def test_theme_demo_pages_and_navigation_hubs_are_not_offerings():
    from app.services import competitor_intel as intel

    def pg(url, title):
        return {"url": url, "title": title, "h1": "", "inlinks": 1, "pagerank": 0.1, "meta_description": True, "meta_length": 100, "words": 500, "h2": 2}
    pages = [pg("https://x.test/services/seo/", "SEO Services | X"), pg("https://x.test/markup-image-alignment/", "Markup: Image Alignment | X"),
             pg("https://x.test/template-comments/", "Template: Comments | X"), pg("https://x.test/sample-page/", "Sample Page | X"),
             pg("https://x.test/main-services/", "Main Services | X"), pg("https://x.test/press/", "Press | X"),
             pg("https://x.test/services/press-release-distribution/", "Press Release Distribution | X")]
    names = {v["name"] for kind in ("service", "product", "industry") for v in intel.offerings(pages)[kind].values()}
    assert names == {"SEO Services", "Press Release Distribution"}  # a real offer that starts with "Press" is kept


def test_your_general_service_is_kept_and_paired_with_the_closest_competitor_offer():
    from app.services import competitor_intel as intel
    from app.services import service_detect as sd
    pl = {"chicago"}
    mine = [{"name": n, "key": sd.key(n, pl)} for n in ("Ecommerce Website Design", "Website Design", "Website Redesign")]
    best = intel._best({"name": "Web Design Agency Chicago", "key": sd.key("Web Design Agency Chicago", pl)}, mine)  # noqa: SLF001
    assert best["name"] == "Website Design"  # not the first superset ("Ecommerce Website Design")
    assert sd.key("Chicago E-Commerce Website Design Company", pl) == sd.key("Ecommerce Website Design")


def test_own_offerings_keep_a_general_service_next_to_a_specialised_one(monkeypatch):
    from app.services import competitor_intel as intel
    monkeypatch.setattr(intel, "latest_crawl", lambda db, site_id, *a: None)
    services = [{"name": "Ecommerce Website Design"}, {"name": "Website Design"}, {"name": "SEO"}, {"name": "Local SEO Services"}]
    offs, _pages, _words = intel.own_offerings(None, type("S", (), {"id": 1})(), services, ("chicago",))
    assert {v["name"] for v in offs["service"].values()} == {"Ecommerce Website Design", "Website Design", "SEO", "Local SEO Services"}
