"""Stage 2 verification fixes: no built-in city or state, informational websites kept apart from competitors, local competitors flagged
from the project's own places, Search Console countries and devices used only where they belong to the project, and verified
Business Profile categories counted as on-topic. No network: every fetch is faked."""
from __future__ import annotations

import asyncio
import re
from datetime import date, timedelta
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"


def _page(title, text="", links=(), jsonld=()):
    return {"status": 200, "final_url": None, "title": title, "meta_description": "", "headings": [], "links": list(links), "jsonld": list(jsonld), "text": text}


# ============================================================================ no hard-coded market
def test_no_city_or_state_is_built_into_research_logic():
    """Place names are allowed only in data lists of known websites (directories, media); the logic and texts use the project's market."""
    logic = ["api/keyword_agent.py", "keywords/research.py", "keywords/strategy.py", "keywords/insights.py", "services/market.py", "services/growth_plan.py"]
    for f in logic:
        assert not re.search(r"chicago|illinois", (APP / f).read_text(encoding="utf-8"), re.I), f
    comp = (APP / "services/competitors.py").read_text(encoding="utf-8")
    code = re.sub(r"DIRECTORY_DOMAINS[^)]*\)", "", comp, flags=re.S)  # the known-directory list is data, not logic
    assert not re.search(r"chicago|illinois|\bIL\b", code, re.I)


def test_keyword_findings_name_the_projects_market():
    from app.api.keyword_agent import keyword_findings
    base = {"label": "acupuncture", "head": "acupuncture", "keywords": ["acupuncture"], "total_volume": None, "impressions": 40, "size": 1,
            "main_intent": "commercial", "local": True, "matching_page": None, "priority": "High", "score": 60, "action": "Create a page"}
    rows = {"acupuncture": {"keyword": "acupuncture", "difficulty": None}}
    f = keyword_findings([base], rows, {"location": "Irvine", "language": "English"}, False, "Irvine, California, United States")[0]
    assert "Irvine, California" in f["problem"] and any("Irvine, California" in s for s in f["steps"])
    assert "chicago" not in str(f).lower()
    other = keyword_findings([base], rows, {}, False, "Lahore, Pakistan")[0]
    assert "Lahore, Pakistan" in other["problem"]


def test_clusters_ignore_the_projects_own_places_only():
    from app.keywords.research import cluster_by_leader
    kws = ["irvine acupuncture", "acupuncture", "irvine massage", "massage"]
    by = {k: c["label"] for c in cluster_by_leader(kws, places=("irvine",)) for k in c["keywords"]}
    assert by["irvine acupuncture"] == by["acupuncture"] and by["irvine massage"] == by["massage"]
    assert by["acupuncture"] != by["massage"]  # the shared place name no longer glues two services together
    plain = {k: c["label"] for c in cluster_by_leader(["chicago seo", "seo", "chicago ppc"]) for k in c["keywords"]}
    assert plain["chicago seo"] != plain["seo"] or plain["chicago ppc"] != plain["seo"]  # "chicago" is not special without a project place


# ============================================================================ competitor separation
def test_informational_sites_are_sources_not_competitors_and_local_rivals_are_flagged():
    from app.services.competitors import discover, looks_informational

    pages = {
        "https://wellnessblog.com/": _page("Wellness Blog", "Acupuncture, massage therapy and cupping explained for everyone.",
                                           [{"url": "https://wellnessblog.com/about", "anchor": "About"}, {"url": "https://wellnessblog.com/newsletter", "anchor": "Newsletter"}]),
        "https://rivalclinic.com/": _page("Rival Clinic", "Acupuncture, massage therapy and cupping. 5 Main St, Irvine, CA 92618",
                                          [{"url": "https://rivalclinic.com/contact", "anchor": "Contact us"}, {"url": "https://rivalclinic.com/acupuncture", "anchor": "Acupuncture"},
                                           {"url": "https://rivalclinic.com/cupping", "anchor": "Cupping"}]),
        "https://farclinic.com/": _page("Far Clinic", "Acupuncture, massage therapy and cupping. 9 Oak Ave, Austin, TX 73301",
                                        [{"url": "https://farclinic.com/book", "anchor": "Book now"}, {"url": "https://farclinic.com/acupuncture", "anchor": "Acupuncture"},
                                         {"url": "https://farclinic.com/cupping", "anchor": "Cupping"}]),
    }

    async def fetch(urls, limit=40):
        return {u: dict(pages.get(u) or {"status": 404, "error": "HTTP 404"}, final_url=u) for u in urls}

    serp = {"acupuncture irvine": [
        {"position": 1, "url": "https://wellnessblog.com/blog/what-is-acupuncture", "title": "What Is Acupuncture? A Complete Guide"},
        {"position": 2, "url": "https://rivalclinic.com/acupuncture", "title": "Acupuncture in Irvine | Rival Clinic"},
        {"position": 3, "url": "https://farclinic.com/acupuncture", "title": "Acupuncture | Far Clinic"}]}
    ours = ["Acupuncture", "Massage therapy", "Cupping"]
    out = asyncio.run(discover(serp, "ours.com", ours, set(), fetch=fetch, places=("irvine",)))
    comps = {c["domain"]: c for c in out["competitors"]}
    assert set(comps) == {"rivalclinic.com"} and comps["rivalclinic.com"]["local"] is True
    far = next(u for u in out["unverified"] if u["domain"] == "farclinic.com")  # same services, outside the target market
    assert far["category"] == "outside_market" and "Austin, TX" in far["reason"]
    info = [s for s in out["sources"] if s["kind"] == "informational"]
    assert [s["domain"] for s in info] == ["wellnessblog.com"] and "not a competitor" in info[0]["note"]
    # a business that writes articles is still a business: a quote link or business structured data keeps it a candidate
    ev = [{"url": "https://x.com/blog/tips", "title": "10 Tips for Back Pain"}]
    assert looks_informational(ev, _page("X", links=[{"url": "https://x.com/a", "anchor": "About"}]))
    assert not looks_informational(ev, _page("X", links=[{"url": "https://x.com/q", "anchor": "Get a quote"}]))
    assert not looks_informational(ev, _page("X", jsonld=[{"@type": "MedicalBusiness", "name": "X"}]))
    assert not looks_informational([{"url": "https://x.com/acupuncture", "title": "Acupuncture Clinic"}], _page("X"))


def test_place_names_in_service_names_do_not_decide_competition():
    from app.services.competitors import services_in_common
    ours = ["Irvine Acupuncture", "Irvine Massage Therapy"]
    corpus = "We offer acupuncture and massage therapy."
    assert services_in_common(ours, corpus, places=("irvine",)) == ours
    assert services_in_common(ours, corpus) == []  # without the project's places the city word must also appear


# ============================================================================ Search Console countries and devices
def test_gsc_audience_whole_property_only_with_market_share(client, auth):
    from app.db import session_scope
    from app.integrations import gsc
    from app.models import GscRow

    root = client.post("/api/sites", headers=auth, json={"name": "Aud root", "url": "https://aud.example/"}).json()
    sub = client.post("/api/sites", headers=auth, json={"name": "Aud sub", "url": "https://aud.example/clinic/"}).json()
    end = date.today() - timedelta(days=3)
    try:
        with session_scope() as db:
            for country, imp in (("usa", 300), ("pak", 100)):
                db.add(GscRow(site_id=root["id"], dataset="country", day=end, country=country, clicks=3, impressions=imp, source="api"))
            db.add(GscRow(site_id=root["id"], dataset="device", day=end, device="mobile", clicks=2, impressions=250, source="api"))
            db.add(GscRow(site_id=root["id"], dataset="device", day=end, device="desktop", clicks=4, impressions=150, source="api"))
        with session_scope() as db:
            a = gsc.audience(db, root["id"], "us", True)
            assert a["available"] and a["market_country"] == "usa" and a["market_share"] == 0.75
            assert [c["key"] for c in a["countries"]] == ["usa", "pak"] and a["devices"][0]["key"] == "mobile"
            assert gsc.audience(db, root["id"], "zz", True)["market_share"] is None  # unknown code: not guessed
            assert gsc.audience(db, root["id"], "us", False)["available"] is False  # a folder project never gets property-wide figures
            assert gsc.audience(db, sub["id"], "us", True)["available"] is False  # no data synced for it
        # the root project now shares its host with /clinic: its country data would include the other project, so not available
        ds = client.get(f"/api/sites/{root['id']}/data-sources", headers=auth).json()
        assert ds["search_console_audience"]["available"] is False
        assert client.get(f"/api/sites/{sub['id']}/data-sources", headers=auth).json()["search_console_audience"]["available"] is False
    finally:
        with session_scope() as db:
            db.query(GscRow).filter(GscRow.site_id == root["id"]).delete()
        client.delete(f"/api/sites/{sub['id']}", headers=auth)
        client.delete(f"/api/sites/{root['id']}", headers=auth)


def test_profile_lists_use_verified_audience_and_category_only():
    from app.api.keyword_agent import _profile_lists
    prof = {"sections": {
        "business": [{"kind": "fact", "value": "Acupuncture clinic"}, {"kind": "assumption", "value": "Spa"}],
        "audience": [{"kind": "fact", "value": "Adults with chronic pain"}, {"kind": "assumption", "value": "Athletes"}],
        "services": [{"kind": "fact", "value": "Acupuncture"}, {"kind": "assumption", "value": "Yoga"}]}}
    lists = _profile_lists(prof)
    assert lists["business"] == ["Acupuncture clinic"] and lists["audience"] == ["Adults with chronic pain"]
    assert lists["services"] == ["Acupuncture"] and lists["assumed_services"] == ["Yoga"]
