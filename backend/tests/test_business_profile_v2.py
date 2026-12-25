"""Business Profile, website service detection, location separation, two-path competitor discovery, report stat states and
provider readiness.

Crawls, pages and links are written to the test database directly so detection is deterministic; search results and competitor
websites are mocked (no live calls). The live read-only validation against the real projects is a separate script."""
from __future__ import annotations

import asyncio

from app.db import session_scope
from app.keywords import evidence, insights
from app.models import Competitor, Crawl, Job, Link, Page, Site, utcnow
from app.services import competitors as comp
from app.services import market, readiness, service_detect, site_profile
from tests.conftest import wait_for_job
from tests.test_competitor_discovery import CONTACT, _fetcher, _page
from tests.test_qrm import new_user

WORDS = " ".join(["We plan, build and look after this work for local businesses every week."] * 20)


def _make_site(client, fixture_site, email, *, lang="en-US", extra_pages=()):
    """A project on its own domain with one crawl: a home page with a services section and JSON-LD address, three service pages
    linked from the menu on every page, a blog article (also linked from every page), a thin utility page and a contact page."""
    h = new_user(client, email)
    site = client.post("/api/sites", headers=h, json={"name": "Brightside Studio", "url": fixture_site.url + "/"}).json()
    b = f"https://brightside-{site['id']}.test"
    home, web, seo, ppc = b + "/", b + "/web-design/", b + "/search-engine-optimization/", b + "/ppc-management/"
    blog, thin, contact, about = b + "/ten-tips-for-better-websites/", b + "/staff-scheduler/", b + "/contact/", b + "/about-us/"
    ld = [{"@context": "https://schema.org", "@type": "LocalBusiness", "name": "Brightside Studio",
           "address": {"@type": "PostalAddress", "streetAddress": "1 Elm St", "addressLocality": "Springfield", "addressRegion": "IL",
                       "postalCode": "62701", "addressCountry": "US"}}]
    rows = [
        (home, "Brightside Studio | Web Design in Springfield", "Web design and marketing in Springfield", "Websites and marketing for small firms.",
         [{"level": 2, "text": "Our Services"}, {"level": 3, "text": "Web Design"}, {"level": 3, "text": "Search Engine Optimization (SEO)"},
          {"level": 3, "text": "Logo Design"}, {"level": 2, "text": "Testimonials"}, {"level": 3, "text": "Great team"}], ld, None),
        (web, "Web Design Services | Brightside Studio", "Web Design Services in Springfield", "Web design.", [], ld, None),
        (seo, "SEO Services | Brightside Studio", "SEO Services", "SEO.", [], ld, None),
        (ppc, "PPC Management | Brightside Studio", "PPC Management", "PPC.", [], ld, None),
        (blog, "Ten Tips for Better Websites", "Ten Tips for Better Websites", "Tips.", [{"level": 2, "text": "Introduction"}],
         [{"@context": "https://schema.org", "@type": "Article", "headline": "Ten Tips"}], None),
        (thin, "Staff Scheduler", "Staff scheduler", None, [], [], 40),
        (contact, "Contact Brightside Studio", "Contact us", "Get in touch.", [], [], None),
        (about, "About Us | Brightside Studio", "About us", "About.", [], [], None),
        *extra_pages,
    ]
    with session_scope() as db:
        db.get(Site, site["id"]).url = home
        c = Crawl(site_id=site["id"], status="completed", start_url=home, finished_at=utcnow(), pages_crawled=len(rows), stats={})
        db.add(c)
        db.flush()
        ids = {}
        for url, title, h1, meta, heads, jsonld, words in rows:
            text = (WORDS if words is None else "Login. " * words) + (" Visit us at 1 Elm St, Springfield, IL 62701." if url == contact else "")
            p = Page(crawl_id=c.id, url=url, status_code=200, is_html=True, indexable=True, title=title, h1=h1, meta_description=meta,
                     word_count=len(text.split()), pagerank=1.0 if url == home else 0.5, text=text, lang=lang, depth=0 if url == home else 1,
                     inlinks=5, data={"headings": [{"level": 1, "text": h1}] + heads, "jsonld": jsonld})
            db.add(p)
            db.flush()
            ids[url] = p.id
        menu = [(web, "Web Design"), (seo, "SEO"), (ppc, "PPC Management"), (blog, "Ten Tips for Better Websites"), (about, "About Us"),
                (contact, "Contact Us"), (home, "Home")]
        for src in ids:
            for dst, anchor in menu:
                if dst in ids and dst != src:
                    db.add(Link(crawl_id=c.id, source_page_id=ids[src], source_url=src, target_url=dst, anchor=anchor, kind="a", is_internal=True,
                                target_status=200))
        crawl_id = c.id
    return h, site["id"], b, crawl_id


def _build(client, h, sid, use_ai=False):
    r = client.post(f"/api/sites/{sid}/profile/build", headers=h, json={"use_ai": use_ai})
    assert r.status_code == 202, r.text
    job = wait_for_job(client, h, r.json()["job_id"])
    assert job["status"] == "completed" and "error" not in job["result"], job
    return client.get(f"/api/sites/{sid}/profile", headers=h).json()


# ----------------------------------------------------------------------------------------------------------- service detection
def test_service_detection_extracts_dedupes_and_scores(client, fixture_site):
    _h, sid, b, _c = _make_site(client, fixture_site, "bp-detect@example.com")
    with session_scope() as db:
        res = service_detect.from_crawl(db, db.get(Site, sid))
    by = {s["name"]: s for s in res["services"]}
    names = {s["name"].lower() for s in res["services"]}
    # menu + service page + homepage section, merged: "SEO" == "Search Engine Optimization (SEO)" == "SEO Services"
    assert "seo" in names and not any("search engine optimization" in n for n in names) and "seo services" not in names
    assert set(by["SEO"]["sources"]) == {"menu", "homepage_section", "page_heading"} and by["SEO"]["confidence"] >= 0.9
    assert by["Web Design"]["confidence"] >= 0.8 and by["Web Design"]["page"] == b + "/web-design/" and by["Web Design"]["primary_suggested"]
    assert by["PPC Management"]["sources"] == ["menu", "page_heading"]
    # only on the homepage (no page, no menu): kept, but with lower confidence and no primary suggestion
    assert by["Logo Design"]["sources"] == ["homepage_section"] and by["Logo Design"]["confidence"] < 0.75 and not by["Logo Design"]["primary_suggested"]
    # navigation, blog articles (Article schema), generic headings and thin utility pages are not services
    for bad in ("about us", "contact us", "home", "ten tips for better websites", "testimonials", "great team", "staff scheduler", "introduction"):
        assert bad not in names, bad
    # evidence: supporting URLs and snippets on every service; sorted by confidence
    assert all(s["evidence"] and s["evidence"][0]["url"].startswith(b) and s["evidence"][0]["snippet"] for s in res["services"])
    confs = [s["confidence"] for s in res["services"]]
    assert confs == sorted(confs, reverse=True)
    # locations: the JSON-LD address and the contact-page address; html lang (en-US) is never a location
    labels = {(loc["label"], loc["value"]) for loc in res["locations"]}
    assert any(lbl == "Address" and "Springfield" in v for lbl, v in labels)
    assert not any("united states" in v.lower() or v.lower() == "us" for _l, v in labels)


def test_unit_helpers_drop_generic_and_merge_acronyms():
    brand = {"acme"}
    assert not service_detect.usable("Read more", brand) and not service_detect.usable("Acme", brand)
    assert not service_detect.usable("How to choose an agency", brand) and service_detect.usable("Roof repair", brand)
    assert service_detect.key("SEO Services in Chicago", {"chicago"}) == service_detect.key("seo")
    assert service_detect.acronym("Pay Per Click Management (PPC)") == "ppc"
    assert service_detect.strip_brand("Shopify Web Design | Acme Marketing", brand) == "Shopify Web Design"


# ----------------------------------------------------------------------------------------------------------- profile: detected vs verified
def test_profile_keeps_detected_separate_and_owner_decisions_survive_a_rebuild(client, fixture_site):
    h, sid, _b, _c = _make_site(client, fixture_site, "bp-profile@example.com")
    out = _build(client, h, sid)
    secs = out["profile"]["profile"]["sections"]
    svc = {i["value"]: i for i in secs["services"]}
    assert svc and all(0 < i["confidence"] <= 0.95 and i["sources"] for i in svc.values())
    # services with a dedicated page the site's own menu presents as an offer are verified automatically, with the evidence
    for name, path in (("Web Design", "/web-design/"), ("PPC Management", "/ppc-management/")):
        it = svc[name]
        assert it["kind"] == "fact" and it["origin"] == "website_verified" and it["evidence"]["page_url"].endswith(path)
        assert it["verification_reason"].startswith("Dedicated page") and it["verified_at"] and it["category"]
    # a homepage heading without its own page is only detected; the blog article and the thin utility page are not services
    assert svc["Logo Design"]["kind"] == "detected" and "No dedicated page" in svc["Logo Design"]["note"]
    assert not any("tips" in v.lower() or "scheduler" in v.lower() for v in svc)
    loc = [i for i in secs["locations"] if "Springfield" in i["value"]]
    assert loc and all(i["kind"] == "detected" for i in loc)
    kd = out["key_details"]
    assert kd["primary_services"] == [] and kd["detected_services"] >= 1 and kd["address"]["status"] == "detected"
    assert kd["target_market"]["status"] == "missing" and kd["name"]["value"] == "Brightside Studio"

    web, logo, ppc = svc["Web Design"], svc["Logo Design"], svc["PPC Management"]
    r = client.put(f"/api/sites/{sid}/profile", headers=h, json={"ops": [
        {"op": "verify", "section": "services", "id": web["id"]},
        {"op": "set_role", "section": "services", "id": web["id"], "value": "primary"},
        {"op": "set_role", "section": "services", "id": ppc["id"], "value": "secondary"},
        {"op": "reject", "section": "services", "id": logo["id"]},
        {"op": "edit", "section": "locations", "id": loc[0]["id"], "value": "1 Elm St, Springfield, IL, 62701, US"},
        {"op": "add", "section": "services", "value": "Website hosting", "role": "secondary"}]})
    assert r.status_code == 200, r.text
    s2 = {i["value"]: i for i in r.json()["profile"]["sections"]["services"]}
    assert s2["Web Design"]["kind"] == "fact" and s2["Web Design"]["origin"] == "owner" and s2["Web Design"]["role"] == "primary"
    assert s2["PPC Management"]["kind"] == "fact" and s2["PPC Management"]["role"] == "secondary"  # choosing a role verifies it
    assert s2["Logo Design"]["kind"] == "rejected" and s2["Website hosting"]["role"] == "secondary"
    assert client.put(f"/api/sites/{sid}/profile", headers=h, json={"ops": [
        {"op": "set_role", "section": "services", "id": web["id"], "value": "boss"}]}).status_code == 422

    # recheck / rebuild: owner decisions are kept and the rejected service is not proposed again
    again = _build(client, h, sid)
    s3 = {i["value"]: i for i in again["profile"]["profile"]["sections"]["services"]}
    assert s3["Web Design"]["origin"] == "owner" and s3["Web Design"]["role"] == "primary"
    assert s3["Logo Design"]["kind"] == "rejected" and s3["Website hosting"]["origin"] == "owner"
    assert again["profile"]["profile"]["owner_decisions_kept"] >= 5
    kd = again["key_details"]
    assert [x["value"] for x in kd["primary_services"]] == ["Web Design"]
    assert {x["value"] for x in kd["secondary_services"]} == {"PPC Management", "Website hosting"}
    assert kd["address"]["status"] == "verified"
    verified = site_profile.values(again["profile"]["profile"], ("services",))
    assert {"Web Design", "PPC Management", "Website hosting"} <= set(verified) and "Logo Design" not in verified


def test_recheck_reports_a_meaningful_change_after_a_new_crawl(client, fixture_site):
    h, sid, b, _c = _make_site(client, fixture_site, "bp-recheck@example.com")
    _build(client, h, sid)
    assert client.get(f"/api/sites/{sid}/profile", headers=h).json()["recheck"]["needed"] is False
    with session_scope() as db:  # a newer crawl: the PPC page is gone and a new service page is linked from every page
        c = Crawl(site_id=sid, status="completed", start_url=b + "/", finished_at=utcnow(), pages_crawled=3, stats={})
        db.add(c)
        db.flush()
        pages = {}
        for url, title, h1 in ((b + "/", "Brightside Studio", "Brightside"), (b + "/web-design/", "Web Design | Brightside Studio", "Web Design"),
                               (b + "/video-production/", "Video Production | Brightside Studio", "Video Production")):
            p = Page(crawl_id=c.id, url=url, status_code=200, is_html=True, indexable=True, title=title, h1=h1, word_count=300, pagerank=0.5,
                     text=WORDS, depth=0 if url == b + "/" else 1, data={"headings": [{"level": 1, "text": h1}]})
            db.add(p)
            db.flush()
            pages[url] = p.id
        for src in pages:
            for dst, anchor in ((b + "/web-design/", "Web Design"), (b + "/video-production/", "Video Production")):
                if dst != src:
                    db.add(Link(crawl_id=c.id, source_page_id=pages[src], source_url=src, target_url=dst, anchor=anchor, kind="a", is_internal=True))
    rc = client.get(f"/api/sites/{sid}/profile", headers=h).json()["recheck"]
    assert rc["needed"] and rc["meaningful"] and "Video Production" in rc["new_services"] and "PPC Management" in rc["no_longer_found"]


def test_profiles_and_detection_are_isolated_per_project(client, fixture_site):
    h, sid, _b, _c = _make_site(client, fixture_site, "bp-iso-a@example.com")
    _build(client, h, sid)
    h2 = new_user(client, "bp-iso-b@example.com")
    other = client.post("/api/sites", headers=h2, json={"name": "Other", "url": fixture_site.url + "/other/"}).json()
    assert client.get(f"/api/sites/{sid}/profile", headers=h2).status_code == 404
    assert client.get(f"/api/sites/{sid}/profile/detect", headers=h2).status_code == 404
    assert client.put(f"/api/sites/{sid}/profile", headers=h2, json={"ops": [{"op": "add", "section": "services", "value": "x"}]}).status_code == 404
    mine = client.get(f"/api/sites/{other['id']}/profile", headers=h2).json()
    assert mine["profile"] is None and mine["key_details"]["primary_services"] == [] and mine["key_details"]["address"]["status"] == "missing"
    assert client.get(f"/api/sites/{other['id']}/profile/detect", headers=h2).status_code == 409  # no crawl: nothing borrowed from another project
    # the same user's second project never sees the first project's profile
    second = client.post("/api/sites", headers=h, json={"name": "Second", "url": fixture_site.url + "/second/"}).json()
    assert client.get(f"/api/sites/{second['id']}/profile", headers=h).json()["profile"] is None


# ----------------------------------------------------------------------------------------------------------- location separation
def test_html_lang_is_never_a_business_location_and_fields_stay_separate(client, fixture_site):
    h, sid, _b, _c = _make_site(client, fixture_site, "bp-loc@example.com", lang="en-US")
    with session_scope() as db:
        site = db.get(Site, sid)
        d = market.derive(db, site, None)
        assert d["lang"] == "en" and d["lang_region"] == "us" and d["country"] is None  # en-US: spelling, not an address
        m = market.resolve(db, site)
        assert m["assumed"] and not m["country_verified"]
    _build(client, h, sid)
    mk = client.get(f"/api/sites/{sid}/market", headers=h).json()
    locs = mk["locations"]
    assert locs["website_language"]["value"] == "en" and "says nothing about where the business is" in locs["website_language"]["note"]
    assert locs["physical_location"][0]["status"] == "unverified" and "Springfield" in locs["physical_location"][0]["value"]
    assert locs["target_market"]["status"] == "missing" and locs["competitor_location"]["status"] == "missing"
    assert mk["market"]["country_source"].startswith("unverified: a location detected") and not mk["market"]["country_verified"]
    # the owner saves the target market (several areas) and a different competitor research location
    r = client.put(f"/api/sites/{sid}/market", headers=h, json={"country": "us", "lang": "en", "areas": ["Springfield", "Peoria", "springfield"],
                                                               "competitor": {"country": "us", "areas": ["Chicago"]}})
    assert r.status_code == 200, r.text
    locs = r.json()["locations"]
    assert locs["target_market"]["areas"] == ["Springfield", "Peoria"] and locs["target_market"]["status"] == "verified"
    assert locs["competitor_location"]["areas"] == ["Chicago"] and r.json()["market"]["country_verified"]
    assert {"springfield", "peoria"} <= set(r.json()["market"]["places"])
    # saving without areas keeps them; an all-empty save (older screens) clears everything
    r = client.put(f"/api/sites/{sid}/market", headers=h, json={"country": "us", "lang": "en"})
    assert r.json()["saved"]["areas"] == ["Springfield", "Peoria"]
    client.put(f"/api/sites/{sid}/market", headers=h, json={})
    assert client.get(f"/api/sites/{sid}/market", headers=h).json()["saved"] == {}


# ----------------------------------------------------------------------------------------------------------- competitor discovery paths
RIVAL = {"https://rivalweb.com/": _page("Rival Web | Web Design Springfield", "Rival Web, 9 Oak St, Springfield, IL 62701. Web design and SEO for local firms.",
                                        CONTACT, headings=["Web Design", "SEO", "Web Design packages"]),
         "https://www.yelp.com/search?web": _page("Best Web Design in Springfield", links=[])}


def _serp(cfg, q, country="us", lang="en", num=10):
    async def go():
        return {"results": [{"position": 1, "url": "https://rivalweb.com/web-design", "title": "Web Design Springfield - Rival Web"},
                            {"position": 2, "url": "https://www.yelp.com/search?web", "title": "Best Web Design in Springfield - Yelp"}]}
    return go()


def _discover(lists, mkt, has_profile, detected, monkeypatch, provider="searxng"):
    from app.api import keyword_agent as ka
    from app.serp import analyzer as serp

    real = comp.discover
    monkeypatch.setattr(serp, "search", _serp)
    monkeypatch.setattr(comp, "discover", lambda *a, **k: real(*a, fetch=_fetcher(RIVAL), **k))
    warnings: list[str] = []
    out = asyncio.run(ka.discover_competitors(lists, mkt, has_profile, "brightside.test", {"provider": provider}, set(), None, warnings, detected))
    return out, warnings


def _mkt(saved=None, places=(), source="assumed: no evidence and no saved market"):
    return {"country": "us", "lang": "en", "country_name": "United States", "country_source": source, "places": list(places), "saved": saved or {}}


def test_neither_path_can_run_lists_exactly_what_is_missing(monkeypatch):
    lists = {"services": [], "detected_services": [], "locations": []}
    (disc, _s, block), warnings = _discover(lists, _mkt(), False, [], monkeypatch)
    assert block["status"] == "needs_input" and disc["competitors"] == []
    assert block["paths"]["verified"]["status"] == "skipped" and block["paths"]["provisional"]["status"] == "not_ready"
    text = " ".join(block["missing"])
    # only what the website path needs: a Business Profile is never listed as a requirement
    assert "Business Profile" not in text and "Website services" in text and "Saved target market" in text
    assert "html lang" not in text.lower() and warnings and warnings[0].startswith("Competitor discovery did not run")


def test_provisional_path_runs_without_a_profile_and_is_labelled(monkeypatch):
    lists = {"services": [], "detected_services": [], "locations": []}
    detected = [{"name": "Web Design", "confidence": 0.85}, {"name": "SEO", "confidence": 0.95}, {"name": "Logo Design", "confidence": 0.5}]
    mkt = _mkt(saved={"country": "us", "areas": ["Springfield"]}, source="the project's saved market")
    (disc, _s, block), _w = _discover(lists, mkt, False, detected, monkeypatch)
    pb = block["paths"]["provisional"]
    assert block["status"] == "ran" and block["provisional"] and pb["status"] == "ran" and block["paths"]["verified"]["status"] == "skipped"
    assert pb["inputs"]["services"] == ["Web Design", "SEO"] and pb["inputs"]["places"] == ["springfield"]  # low-confidence service left out
    assert [d["name"] for d in pb["inputs"]["detected_used"]] == ["Web Design", "SEO"]
    rival = disc["competitors"][0]
    assert rival["domain"] == "rivalweb.com" and rival["provisional"] and rival["paths"] == ["provisional"]
    assert rival["classification"] in ("direct", "related") and 0 < rival["confidence"] <= 1 and rival["matching_services"]
    # the directory only helps find names: excluded from the competitor counts
    assert "yelp.com" not in [c["domain"] for c in disc["competitors"]] and block["counts"]["directories_excluded"] >= 1


def test_detected_location_alone_never_enables_the_provisional_path(monkeypatch):
    lists = {"services": [], "detected_services": [], "locations": []}
    mkt = _mkt(places=[], source="unverified: the address detected on the website (confirm it in the Business Profile)")
    (_d, _s, block), _w = _discover(lists, mkt, True, [{"name": "Web Design", "confidence": 0.9}], monkeypatch)
    assert block["paths"]["provisional"]["status"] == "not_ready" and any("Saved target market" in m for m in block["missing"])


def test_verified_path_wins_over_provisional_for_the_same_competitor(monkeypatch):
    lists = {"services": ["Web Design", "SEO"], "detected_services": [{"name": "PPC Management", "confidence": 0.85}], "locations": []}
    mkt = _mkt(saved={"country": "us", "areas": ["Springfield"]}, places=["springfield"], source="the project's saved market")
    (disc, _s, block), _w = _discover(lists, mkt, True, None, monkeypatch)
    assert block["paths"]["verified"]["status"] == "ran" and not block["provisional"]
    rival = disc["competitors"][0]
    assert not rival["provisional"] and "verified" in rival["paths"]


def test_provisional_competitors_are_saved_for_review_not_active(client, fixture_site):
    h, sid, _b, _c = _make_site(client, fixture_site, "bp-save@example.com")
    v = {"domain": "rivalweb.com", "name": "Rival Web", "website": "https://rivalweb.com/", "location": "Springfield, IL", "services_in_common": ["Web Design"],
         "type": "Indirect", "classification": "related", "confidence": 0.7, "paths": ["provisional"], "provisional": True, "why": "x"}
    with session_scope() as db:
        res = comp.refresh_saved(db, sid, {"competitors": [v], "market": "Springfield"}, set())
        row = db.query(Competitor).filter(Competitor.site_id == sid, Competitor.domain == "rivalweb.com").one()
        assert res["saved"] == 1 and comp.status_of(row) == "needs_review" and not comp.is_active(row)
        assert row.details["provisional"] and "Provisional" in row.details["reason"]
        assert comp.active_competitors(db, sid) == []


# ----------------------------------------------------------------------------------------------------------- report stat states
def _report(ads_status="error", gsc=False, cd=None, interest=False):
    return {"keywords": [{"keyword": "web design", "volume": None}], "data_sources": {"google_ads": {"status": ads_status, "reason": "Google Ads customer 1 is not active"},
            "search_console": {"available": gsc}, "ai": {"used": False}}, "trends": {"keyword_interest": {"available": interest, "reason": "RSS only"}},
            "competitor_discovery": cd}


def test_stat_states_never_turn_unknown_into_zero():
    st = insights.stat_states(_report(cd={"status": "needs_profile", "missing": ["Verified services: verify them."]}))
    assert st["with_volume"]["kind"] == "unavailable" and "not active" in st["with_volume"]["reason"]
    assert st["rising"]["kind"] == "unavailable" and st["declining"]["kind"] == "unavailable"
    assert st["competitors_analyzed"]["kind"] == "not_run" and "Verified services" in st["competitors_analyzed"]["reason"]
    assert st["missing_volume"]["kind"] == "calculated" and "Google Ads did not return data" in st["missing_volume"]["reason"]
    assert st["total_keywords"]["kind"] == "calculated"
    ok = insights.stat_states(_report("ok", gsc=True, cd={"status": "ran", "provisional": True}))
    assert ok["with_volume"]["kind"] == "measured" and ok["rising"]["kind"] == "calculated" and ok["declining"]["kind"] == "measured"
    assert ok["competitors_analyzed"]["kind"] == "provisional"
    # older stored reports get the states when shown (the stored report is unchanged)
    old = _report(cd=None)
    shown = evidence.enrich(old)
    assert shown["stat_states"]["competitors_analyzed"]["kind"] == "not_run" and "stat_states" not in old


# ----------------------------------------------------------------------------------------------------------- readiness
def test_readiness_separates_configured_from_working(client, fixture_site, monkeypatch):
    from app.services.settings_store import set_setting

    h, sid, _b, _c = _make_site(client, fixture_site, "bp-ready@example.com")
    with session_scope() as db:
        uid = db.get(Site, sid).owner_id
        set_setting(db, "serp", {"provider": "searxng", "searxng_url": "http://searx.test"})
        db.add(Job(kind="keyword_research", status="completed", site_id=sid, owner_id=uid, finished_at=utcnow(),
                   result={"data_sources": {"google_ads": {"status": "error", "reason": "Google Ads customer 1 is not active"},
                                            "search_results": {"searches": 0, "error": "no results"},
                                            "autocomplete": {"google": {"status": "ok", "suggestions": 12, "error": None},
                                                             "bing": {"status": "ok", "suggestions": 8, "error": None}}},
                           "warnings": ["duckduckgo autocomplete: ConnectTimeout: "]}))

    async def blocked(url, client=None):
        return {"status": "empty", "results": 0, "unresponsive": ["duckduckgo: CAPTCHA", "google: Suspended: too many requests"], "error": None}
    monkeypatch.setattr(readiness, "searxng_check", blocked)
    try:
        st = client.get(f"/api/sites/{sid}/keyword-research/status", headers=h).json()
        by = {p["key"]: p for p in st["providers"]}
        assert by["crawl"]["state"] == "available" and by["crawl"]["ready"]
        assert by["search"]["state"] == "temporarily_unavailable" and "CAPTCHA" in by["search"]["detail"] and not by["search"]["ready"]
        assert by["google_ads"]["state"] in ("failed", "not_configured")
        assert by["autocomplete_google"]["state"] == "available" and by["autocomplete_duckduckgo"]["state"] == "failed"
        assert "ConnectTimeout" in by["autocomplete_duckduckgo"]["error"]
        assert st["readiness"]["available"] == sum(p["state"] == "available" for p in st["providers"]) < len(st["providers"])
        # older screens still get the flat keys
        assert {"Completed crawl", "Search Console data", "Search provider", "AI provider", "Google Ads"} <= set(st)
        assert st["Search provider"].startswith("Temporarily unavailable")
        assert all(set(p) >= {"state", "last_check", "last_success", "last_data_at", "error", "action"} for p in st["providers"])
    finally:
        with session_scope() as db:
            set_setting(db, "serp", {"provider": "none"})


# ----------------------------------------------------------------------------------------------------------- project shapes (QRM / IMC / CIF)
def test_sub_folder_project_only_detects_its_own_services(client, fixture_site):
    """A project that is a folder of a bigger site (like /imc/ under the agency's domain) never takes the parent site's services."""
    h = new_user(client, "bp-folder@example.com")
    site = client.post("/api/sites", headers=h, json={"name": "Clinic", "url": fixture_site.url + "/"}).json()
    b = f"https://agency-{site['id']}.test"
    own = [(b + "/clinic/", "Clinic", "Holistic clinic"), (b + "/clinic/facials/", "Facials | Clinic", "Facials"),
           (b + "/clinic/massage/", "Massage | Clinic", "Massage")]
    parent = [(b + "/", "Agency", "Agency"), (b + "/seo/", "SEO | Agency", "SEO"), (b + "/web-design/", "Web Design | Agency", "Web Design")]
    with session_scope() as db:
        db.get(Site, site["id"]).url = b + "/clinic/"
        c = Crawl(site_id=site["id"], status="completed", start_url=b + "/clinic/", finished_at=utcnow(), pages_crawled=6, stats={})
        db.add(c)
        db.flush()
        ids = {}
        for url, title, h1 in own + parent:
            p = Page(crawl_id=c.id, url=url, status_code=200, is_html=True, indexable=True, title=title, h1=h1, word_count=300, pagerank=0.5,
                     text=WORDS, depth=1, data={"headings": [{"level": 1, "text": h1}]})
            db.add(p)
            db.flush()
            ids[url] = p.id
        for src in ids:
            for dst, anchor in [(u, h1) for u, _t, h1 in own[1:] + parent[1:]]:
                if dst != src:
                    db.add(Link(crawl_id=c.id, source_page_id=ids[src], source_url=src, target_url=dst, anchor=anchor, kind="a", is_internal=True))
    with session_scope() as db:
        names = {s["name"] for s in service_detect.from_crawl(db, db.get(Site, site["id"]))["services"]}
    assert {"Facials", "Massage"} <= names and not names & {"SEO", "Web Design"}


def test_country_code_domain_is_only_an_unverified_hint(client, fixture_site):
    h = new_user(client, "bp-cctld@example.com")
    site = client.post("/api/sites", headers=h, json={"name": "Foundation", "url": fixture_site.url + "/"}).json()
    with session_scope() as db:
        s = db.get(Site, site["id"])
        s.url = f"https://foundation-{site['id']}.ca/"
        db.flush()
        m = market.resolve(db, s)
        assert m["country"] == "ca" and m["country_source"].startswith("unverified: the domain's country code") and not m["country_verified"]
    inp = comp.discovery_inputs({"services": ["Weekend school"]}, m, True)
    assert not inp["ready"] and "not verified" in inp["missing"][0]


def test_address_parts_are_read_not_guessed():
    assert site_profile.address_parts("129 Fairfield Way Suite 306B, Bloomingdale, IL, 60108, US") == {"country": "US", "region": "IL", "city": "Bloomingdale"}
    assert site_profile.address_parts("100 Second St W, Cornwall, ON, K6J 1G4, CA") == {"country": "CA", "region": "ON", "city": "Cornwall"}
    assert site_profile.address_parts("Toronto, Ontario") == {}  # no region code: the city is not guessed
    assert site_profile.address_parts("1 High St, Leeds, West Yorkshire, LS1 1AA, GB") == {"country": "GB"}


def test_profiles_built_before_detection_ask_for_a_recheck(client, fixture_site):
    h, sid, _b, crawl_id = _make_site(client, fixture_site, "bp-oldprof@example.com")
    from app.models import SiteProfile
    with session_scope() as db:  # a profile stored by the earlier builder: same crawl, no "detection" record, services as schema facts
        db.add(SiteProfile(site_id=sid, version=1, origin="build", crawl_id=crawl_id, stats={},
                           profile={"built_from": {"crawl_id": crawl_id}, "sections": {"services": [], "locations": [
                               {"id": "loc-1", "label": "Address (schema.org)", "value": "1 Elm St, Springfield, IL, 62701, US", "kind": "fact", "origin": "schema", "sources": []},
                               {"id": "loc-1", "label": "Address (schema.org)", "value": "1 Elm St, Springfield, IL, 62701, US", "kind": "fact", "origin": "schema", "sources": []}]}}))
    out = client.get(f"/api/sites/{sid}/profile", headers=h).json()
    assert out["recheck"]["needed"] and out["recheck"]["meaningful"] and "before services were detected" in out["recheck"]["reason"]
    assert out["key_details"]["address"]["status"] == "detected" and out["key_details"]["city"]["value"] == "Springfield"
    locs = client.get(f"/api/sites/{sid}/market", headers=h).json()["locations"]
    assert len(locs["physical_location"]) == 1 and locs["physical_location"][0]["status"] == "unverified"
