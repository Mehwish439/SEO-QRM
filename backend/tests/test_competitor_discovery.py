"""Competitor discovery from the Business Profile's verified services and the project's target market (discovery version 2).

Regression: IMC's WordPress sample post "Hello World!" was treated as a service and brought helloworld.org and dlang.org in as
competitors. Seeds now come only from verified services and locations, every candidate is verified on its own website, and saved
rows are retired through the normal refresh (never deleted). No network: pages are served by a fake fetcher."""
from __future__ import annotations

import asyncio

from app.db import session_scope
from app.models import Competitor
from app.services import competitors as comp
from tests.test_page_report import _setup


def _page(title, text="", links=(), jsonld=(), headings=(), meta=""):
    return {"status": 200, "final_url": None, "title": title, "meta_description": meta, "headings": [{"level": 2, "text": h} for h in headings],
            "links": list(links), "jsonld": list(jsonld), "text": text}


def _fetcher(pages: dict):
    async def fetch(urls, limit=40):
        return {u: dict(pages.get(u) or {"status": 404, "error": "HTTP 404"}, final_url=u) for u in urls}
    return fetch


def _inputs(services, places=("irvine",), audience=(), country="us", source="the verified address in the Business Profile"):
    market = {"places": list(places), "country": country, "country_name": "United States", "country_source": source}
    return comp.discovery_inputs({"services": list(services), "audience": list(audience), "categories": []}, market, has_profile=True)


CONTACT = [{"url": "https://x/contact", "anchor": "Contact us"}]


# 1 --------------------------------------------------------------------------------------------------------------------------
def test_imc_hello_world_can_never_find_programming_websites():
    inp = _inputs(["Hello World!", "Holistic skin care", "Sample Page"])
    assert inp["services"] == ["Holistic skin care"] and inp["ignored_placeholders"] == ["Hello World!", "Sample Page"]
    assert not any("hello" in q["query"] for q in comp.build_queries(inp))
    # even if a search for a real service returns them, programming/reference sites are rejected on their own evidence
    pages = {
        "https://helloworld.org/": _page("Hello World", "Hello world program examples in every programming language. Source code and tutorials.",
                                         CONTACT, headings=["Holistic skin care"]),
        "https://dlang.org/": _page("D Programming Language", "The D compiler, documentation and standard library.", headings=["Tutorials", "Documentation"]),
        "https://unknown-dev.net/": _page("Learn code", "x", headings=["Programming language tutorials", "Compiler documentation"]),
    }
    serp = {"holistic skin care in irvine": [{"position": i + 1, "url": u, "title": "x"} for i, u in enumerate(pages)]}
    out = asyncio.run(comp.discover(serp, "qualityresource.net", inp, set(), fetch=_fetcher(pages)))
    assert out["competitors"] == []
    assert {u["domain"]: u["category"] for u in out["unverified"]} == {"helloworld.org": "excluded_type", "dlang.org": "excluded_type",
                                                                         "unknown-dev.net": "excluded_type"}
    # the old (list) call form filters placeholders too
    old = asyncio.run(comp.discover(serp, "qualityresource.net", ["hello world!"], set(), fetch=_fetcher(pages), places=("irvine",)))
    assert old["competitors"] == []


# 2 --------------------------------------------------------------------------------------------------------------------------
def test_default_wordpress_content_is_never_a_service():
    for t in ("Hello world!", "hello world", "Sample Page", "Uncategorized", "Lorem ipsum", "Coming Soon", "Privacy Policy", "Home", "Contact Us", "Blog"):
        assert comp.is_placeholder(t), t
    for t in ("Holistic skin care", "Acupuncture", "Web design", "World travel insurance", "Home care services"):
        assert not comp.is_placeholder(t), t
    assert comp.legacy_reason(Competitor(domain="helloworld.org", services=["hello world!"]))[0] == "inactive"
    assert comp.legacy_reason(Competitor(domain="dlang.org", services=["something"]))[0] == "inactive"


# 3 --------------------------------------------------------------------------------------------------------------------------
def test_queries_come_from_services_and_target_locations():
    inp = comp.discovery_inputs({"services": ["Acupuncture", "Massage therapy"], "categories": ["Wellness clinic", "Organization"], "audience": []},
                                {"places": ["irvine", "orange county"], "country": "us", "country_name": "United States",
                                 "country_source": "the verified address in the Business Profile"}, True)
    qs = [q["query"] for q in comp.build_queries(inp)]
    # natural searches a customer types: "[service] [City]", service areas, categories; no fixed "company" word is added
    assert qs[:2] == ["acupuncture irvine", "massage therapy irvine"]
    assert "acupuncture orange county" in qs and "wellness clinic irvine" in qs and not any("company" in q for q in qs)
    assert not any("organization" in q for q in qs)  # a generic schema type is not a category
    # country-level market (saved by the owner): no city is invented
    nat = _inputs(["Bookkeeping"], places=(), source="the project's saved market")
    assert nat["ready"] and [q["query"] for q in comp.build_queries(nat)] == ["bookkeeping united states"]
    other = _inputs(["Bakery"], places=("leeds",), country="gb")
    assert all("leeds" in q["query"] for q in comp.build_queries(other))


# 4 + 5 ----------------------------------------------------------------------------------------------------------------------
def test_verification_classification_and_rejections():
    svc = ["Acupuncture", "Massage therapy", "Cupping", "Herbal medicine"]
    inp = _inputs(svc)
    ld = [{"@type": "MedicalBusiness", "name": "Rival Clinic", "address": {"addressLocality": "Irvine", "addressRegion": "CA"}}]
    pages = {
        # direct: same market, 3 of 4 services named in headings
        "https://rivalclinic.com/": _page("Rival Clinic | Acupuncture Irvine", "Call (949) 555-0100", CONTACT, ld,
                                          ["Acupuncture", "Massage therapy", "Cupping"]),
        # indirect: same market, one service, named in title and a heading
        "https://spa-irvine.com/": _page("Irvine Day Spa", "Facials. 1 Main St, Irvine, CA 92618", [{"url": "https://spa-irvine.com/book", "anchor": "Book now"}],
                                         headings=["Massage therapy", "Facials"], meta="Massage therapy in Irvine"),
        # same services, wrong market
        "https://farclinic.com/": _page("Far Clinic", "9 Oak Ave, Austin, TX 73301", CONTACT, headings=["Acupuncture", "Cupping", "Massage therapy"]),
        # services only in passing in body text
        "https://gym-irvine.com/": _page("Irvine Gym", "Our members sometimes ask about acupuncture. 2 Elm St, Irvine, CA 92618", CONTACT),
        # one single mention
        "https://salon-irvine.com/": _page("Irvine Hair Salon", "3 Oak St, Irvine, CA 92618", CONTACT, headings=["Cupping"]),
        # no sign of a business at all
        "https://hobby-irvine.com/": _page("Notes from Irvine", "Irvine. Irvine. My acupuncture diary.", headings=["Acupuncture", "Acupuncture again"]),
    }
    serp = {"acupuncture in irvine": [{"position": i + 1, "url": u + "page", "title": "Clinic"} for i, u in enumerate(pages)]}
    out = asyncio.run(comp.discover(serp, "ours.com", inp, set(), fetch=_fetcher(pages)))
    by = {c["domain"]: c for c in out["competitors"]}
    assert set(by) == {"rivalclinic.com", "spa-irvine.com"}
    assert by["rivalclinic.com"]["type"] == "Direct" and by["rivalclinic.com"]["services_in_common"] == ["Acupuncture", "Massage therapy", "Cupping"]
    assert by["spa-irvine.com"]["type"] == "Indirect" and by["spa-irvine.com"]["services_in_common"] == ["Massage therapy"]
    ev = by["rivalclinic.com"]["evidence"]
    assert ev["location"] == {"match": "local", "place": "irvine", "value": "Irvine, CA", "source": "address on its website", "level": "has_location"}
    assert ev["services"][0]["where"][0]["field"] == "title" and ev["business"] and ev["discovery_version"] == 2
    assert ev["score"]["score"] >= comp.MIN_SCORE and "Not assessed" in ev["score"]["audience"] and "audience" not in ev["score"]["max"]
    assert "relevance" in by["rivalclinic.com"]["why"] and by["rivalclinic.com"]["visibility"]["source"].endswith("Not traffic.")
    rej = {u["domain"]: u["category"] for u in out["unverified"]}
    assert rej == {"farclinic.com": "outside_market", "gym-irvine.com": "no_service_overlap", "salon-irvine.com": "weak_match",
                   "hobby-irvine.com": "not_a_business"}
    assert all(u["reason"] for u in out["unverified"])


# 6 --------------------------------------------------------------------------------------------------------------------------
def test_directories_and_list_pages_only_help_find_names():
    inp = _inputs(["Acupuncture", "Cupping"])
    pages = {
        "https://www.yelp.com/search?acupuncture": _page("Best Acupuncture in Irvine", links=[{"url": "https://listed-clinic.com/", "anchor": "Listed Clinic"}]),
        "https://listed-clinic.com/": _page("Listed Clinic", "Irvine, CA 92618", CONTACT, headings=["Acupuncture", "Cupping"]),
        "https://blog.example/top-10-acupuncturists-in-irvine": _page("Top 10 Acupuncturists in Irvine"),
    }
    serp = {"acupuncture in irvine": [
        {"position": 1, "url": "https://www.yelp.com/search?acupuncture", "title": "Best Acupuncture in Irvine - Yelp"},
        {"position": 2, "url": "https://blog.example/top-10-acupuncturists-in-irvine", "title": "Top 10 Acupuncturists in Irvine"}]}
    out = asyncio.run(comp.discover(serp, "ours.com", inp, set(), fetch=_fetcher(pages)))
    assert [c["domain"] for c in out["competitors"]] == ["listed-clinic.com"] and out["competitors"][0]["found_via"] == ["yelp.com"]
    assert {s["domain"]: s["kind"] for s in out["sources"]} == {"yelp.com": "directory", "blog.example": "list page"}


# 8 --------------------------------------------------------------------------------------------------------------------------
def test_missing_profile_information_is_reported_not_invented():
    none = comp.discovery_inputs({"services": []}, {"places": [], "country": "us", "country_name": "United States",
                                                    "country_source": "the pages' language attribute (<html lang=\"en-us\">)"}, has_profile=False)
    # no Business Profile: the profile path is optional and simply skipped; it never becomes a requirement
    assert not none["ready"] and none["missing"] == [] and "optional" in none["skipped"]
    empty = comp.discovery_inputs({"services": []}, {"places": [], "country": "us", "country_name": "United States",
                                                     "country_source": "the pages' language attribute (<html lang=\"en-us\">)"}, has_profile=True)
    assert not empty["ready"] and len(empty["missing"]) == 2 and empty["services"] == [] and empty["places"] == []
    assert "html lang" in empty["missing"][1]
    no_place = comp.discovery_inputs({"services": ["Acupuncture"]}, {"places": [], "country": "us", "country_name": "United States",
                                                                     "country_source": "the domain's country code (.us)"}, True)
    assert not no_place["ready"] and no_place["missing"][0].startswith("Verified target location") and "not verified" in no_place["missing"][0]


# 7 + saving through the refresh ---------------------------------------------------------------------------------------------
def test_refresh_retires_false_candidates_keeps_decisions_and_stays_per_project(client, fixture_site):
    h, a, _u = _setup(client, fixture_site, "cd-a@example.com")
    _h2, b, _u2 = _setup(client, fixture_site, "cd-b@example.com")
    with session_scope() as db:
        for sid, dom, svc in ((a["id"], "helloworld.org", ["hello world!"]), (a["id"], "oldrival.com", ["Excellence in healthcare"]),
                              (a["id"], "keptrival.com", ["x"]), (b["id"], "helloworld.org", ["hello world!"])):
            db.add(Competitor(site_id=sid, name=dom, url=f"https://{dom}/", domain=dom, source="keyword_research", kind="Indirect", services=svc, details={"why": "old"}))
        db.add(Competitor(site_id=a["id"], name="Manual", url="https://manual.com/", domain="manual.com"))
    cs = client.get(f"/api/sites/{a['id']}/competitors", headers=h).json()
    keep = next(c for c in cs["inactive_competitors"] if c["domain"] == "keptrival.com")
    r = client.put(f"/api/sites/{a['id']}/competitors/{keep['id']}/decision", headers=h, json={"decision": "kept"})
    assert r.status_code == 200 and r.json()["status"] == "kept"
    assert client.put(f"/api/sites/{b['id']}/competitors/{keep['id']}/decision", headers=_h2, json={"decision": "rejected"}).status_code == 404
    found = {"domain": "newrival.com", "name": "New Rival", "website": "https://newrival.com/", "location": "Irvine, CA", "type": "Direct",
             "services_in_common": ["Acupuncture"], "why": "w", "ranking_pages": [], "overlapping_keywords": [], "visibility": {}, "evidence_pages": [],
             "evidence": {"score": {"score": 90}}}
    with session_scope() as db:
        res = comp.refresh_saved(db, a["id"], {"competitors": [found], "market": "Irvine (United States)"}, set())
    assert res["saved"] == 1 and res["no_longer_active"] == 2
    cs = client.get(f"/api/sites/{a['id']}/competitors", headers=h).json()
    active = {c["domain"]: c for c in cs["competitors"]}
    inactive = {c["domain"]: c for c in cs["inactive_competitors"]}
    assert set(active) == {"manual.com", "keptrival.com", "newrival.com"}  # owner-added and owner-kept rows stay; nothing deleted
    assert inactive["helloworld.org"]["status"] == "inactive" and "default website content" in inactive["helloworld.org"]["reason"]
    assert inactive["oldrival.com"]["status"] == "needs_review" and active["newrival.com"]["market"] == "Irvine (United States)"
    # rejecting: inactive at once, excluded from future discovery of this project only
    nid = active["newrival.com"]["id"]
    assert client.put(f"/api/sites/{a['id']}/competitors/{nid}/decision", headers=h, json={"decision": "rejected"}).json()["active"] is False
    with session_scope() as db:
        assert comp.rejected_domains(db, a["id"]) == {"newrival.com"} and comp.rejected_domains(db, b["id"]) == set()
        assert db.query(Competitor).filter(Competitor.site_id == a["id"]).count() == 5
        other = db.query(Competitor).filter(Competitor.site_id == b["id"]).one()
        assert (other.details or {}).get("status") is None  # project B untouched by A's refresh
        # discovery could not run: only rows saved by the earlier method are re-checked, nothing is added
        assert comp.refresh_saved(db, b["id"], None, set()) == {"saved": 0, "updated": 0, "not_saved_limit_10": 0, "no_longer_active": 1}
        # the next discovery that does not confirm a version-2 competitor retires it
        res = comp.refresh_saved(db, a["id"], {"competitors": [], "market": "Irvine (United States)"}, set())
        assert res["no_longer_active"] == 0  # newrival was rejected by the owner: the decision stands, no change needed


# the competitor refresh job (the same discovery the keyword research runs) ----------------------------------------------------
def test_refresh_job_without_profile_reports_missing_and_retires_old_candidates(client, fixture_site):
    from tests.conftest import wait_for_job
    h, site, _u = _setup(client, fixture_site, "cd-job-a@example.com")
    with session_scope() as db:
        db.add(Competitor(site_id=site["id"], name="Hello World", url="https://helloworld.org/", domain="helloworld.org", source="keyword_research",
                          kind="Indirect", services=["hello world!"], details={"why": "old"}))
    r = client.post(f"/api/sites/{site['id']}/competitors/discover", headers=h)
    assert r.status_code == 202, r.text
    job = wait_for_job(client, h, r.json()["job_id"])
    assert job["status"] == "completed", job
    cd = job["result"]["competitor_discovery"]
    assert cd["status"] == "needs_input" and cd["queries"] == [] and cd["searches_run"] == 0
    assert cd["missing"] and not any("Business Profile" in m for m in cd["missing"])  # only website services / the saved market
    assert any(m.startswith("Saved target market") for m in cd["missing"])
    assert job["result"]["competitors"] == [] and job["result"]["saved_competitors"]["no_longer_active"] == 1
    cs = client.get(f"/api/sites/{site['id']}/competitors", headers=h).json()
    assert cs["competitors"] == [] and cs["inactive_competitors"][0]["domain"] == "helloworld.org"


def test_refresh_job_searches_verified_services_in_the_profile_location(client, fixture_site, monkeypatch):
    from types import SimpleNamespace as NS

    from app.serp import analyzer as serp
    from app.services import site_profile
    from app.services.settings_store import set_setting
    from tests.conftest import wait_for_job
    h, site, _u = _setup(client, fixture_site, "cd-job-b@example.com")
    # owner-verified services and address (path A)
    profile = {"sections": {"services": [{"value": "Acupuncture", "kind": "fact", "origin": "owner"}, {"value": "Hello world!", "kind": "fact", "origin": "owner"},
                                         {"value": "Reiki", "kind": "assumption"}],
                            "locations": [{"label": "Address (schema.org)", "value": "5 Main St, Irvine, CA, 92618, US", "kind": "fact", "origin": "owner"}]}}
    real_current = site_profile.current
    monkeypatch.setattr(site_profile, "current", lambda db, sid: NS(profile=profile, version=1) if sid == site["id"] else real_current(db, sid))
    searched = []

    async def fake_search(cfg, q, country="us", lang="en", num=10):
        searched.append((q, country))
        return {"results": [{"position": 1, "url": "https://rivalclinic.com/acupuncture", "title": "Acupuncture Irvine"}]}
    pages = {"https://rivalclinic.com/": _page("Rival Clinic | Acupuncture", "5 Oak St, Irvine, CA 92618", CONTACT, headings=["Acupuncture"])}
    real_discover = comp.discover
    monkeypatch.setattr(serp, "search", fake_search)
    monkeypatch.setattr(comp, "discover", lambda *a, **k: real_discover(*a, fetch=_fetcher(pages), **k))
    with session_scope() as db:
        set_setting(db, "serp", {"provider": "searxng", "searxng_url": "http://searx.test"})
    r = client.post(f"/api/sites/{site['id']}/competitors/discover", headers=h)
    assert r.status_code == 202, r.text
    job = wait_for_job(client, h, r.json()["job_id"])
    assert job["status"] == "completed", job
    cd = job["result"]["competitor_discovery"]
    assert cd["status"] == "ran" and cd["inputs"]["services"] == ["Acupuncture"] and cd["inputs"]["ignored_placeholders"] == ["Hello world!"]
    assert [q for q, _c in searched] == ["acupuncture irvine"] and {c for _q, c in searched} == {"us"}  # no "company" template
    assert cd["inputs"]["business_model"]["model"] == "unknown" and cd["inputs"]["notes"]  # not determined: reported, not guessed
    assert [c["domain"] for c in job["result"]["competitors"]] == ["rivalclinic.com"] and job["result"]["saved_competitors"]["saved"] == 1
    saved = client.get(f"/api/sites/{site['id']}/competitors", headers=h).json()["competitors"]
    assert saved[0]["status"] == "active" and saved[0]["market"] == "Irvine (United States)" and saved[0]["evidence"]["location"]["match"] == "local"


def test_a_same_named_town_in_another_region_is_not_the_market():
    market = {"places": ["bloomingdale"], "country": "us", "country_name": "United States", "country_source": "the verified address in the Business Profile"}
    inp = comp.discovery_inputs({"services": ["Web design"], "locations": ["129 Fairfield Way, Bloomingdale, IL, 60108, US"]}, market, True)
    assert inp["regions"] == ["IL"]
    ga = [{"@type": "ProfessionalService", "areaServed": ["Pooler, GA", "Bloomingdale, GA"]}]
    il = [{"@type": "ProfessionalService", "areaServed": ["Roselle, IL", "Bloomingdale, IL"]}]
    doc = [{"final_url": "https://x.com/", "title": "Web design", "text": "", "headings": [], "links": []}]
    assert comp.location_evidence(ga, doc, inp)["match"] is None
    bare = [{"final_url": "https://x.com/", "title": "Web design", "text": "Pooler Bloomingdale Savannah. Serving Bloomingdale.", "headings": [],
             "links": [{"url": "https://x.com/b", "anchor": "Bloomingdale, GA"}]}]
    assert comp.location_evidence([], bare, inp)["match"] is None  # bare mentions on a site that names Bloomingdale, GA are that town
    assert comp.location_evidence([], [dict(bare[0], links=[{"url": "https://x.com/b", "anchor": "Bloomingdale in the area"}])], inp)["match"] == "local"
    assert comp.location_evidence(il, doc, inp)["match"] == "local"
    unknown = dict(inp, regions=[])  # region not known: the place name alone still counts
    assert comp.location_evidence(ga, doc, unknown)["match"] == "local"
