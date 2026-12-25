"""Directory, listing and marketplace detection for any industry (app/services/directory_detect.py) and its use in competitor
discovery. Every directory below uses an unknown domain, so only its page structure can identify it; every genuine company below has
the features that used to cause false rejections (many service / product links, team or doctor pages, partner or dealer links,
"Top ... in <city>" titles, its own ratings). No network: pages are built in the test."""
from __future__ import annotations

import asyncio

import pytest

from app.db import session_scope
from app.models import Competitor
from app.services import competitors as comp
from app.services import directory_detect as dd
from tests.test_competitor_discovery import _fetcher


def page(title="", text="", links=(), jsonld=(), headings=(), meta=""):
    return {"status": 200, "title": title, "meta_description": meta, "headings": [{"level": 2, "text": h} for h in headings],
            "links": list(links), "jsonld": list(jsonld), "text": text}


def out_links(n, anchor="Visit website", stem="company"):
    return [{"url": f"https://{stem}{i}-example.com/", "anchor": anchor if anchor else f"{stem.title()} {i}"} for i in range(n)]


def own_links(domain, paths):
    return [{"url": f"https://{domain}{p}", "anchor": p.strip("/").replace("-", " ").title() or "Home"} for p in paths]


def rated(kind, n, external=True):
    return [{"@type": kind, "name": f"{kind} {i}", "url": f"https://{kind.lower()}{i}-example.com/" if external else None,
             "aggregateRating": {"@type": "AggregateRating", "ratingValue": 4.5, "reviewCount": 10 + i}} for i in range(n)]


# ------------------------------------------------------------------------------------------------ directories by structure
DIRECTORIES = {
    "marketing": ("agencyfinder-example.com", page("Top 25 Marketing Agencies Near You", "Compare agencies. Add your business for free.",
                                                     out_links(30))),
    "healthcare": ("docsnearby-example.com", page("Find a Dermatologist near you", "Are you a doctor? Claim your profile today.",
                                                  jsonld=[{"@type": "ItemList", "itemListElement": rated("Physician", 6)}])),
    "legal": ("counselindex-example.com", page("Personal injury attorneys", " ".join(f"Attorney {i}: 4.{i} stars, {10 + i} reviews." for i in range(8))
                                               + " Is this your practice? Update this listing.",
                                               own_links("counselindex-example.com", [f"/profile/attorney-{i}" for i in range(12)]))),
    "travel": ("staycompare-example.com", page("Hotels in Lisbon", "Compare prices from 200 booking sites.",
                                               out_links(14, anchor="", stem="hotel"), jsonld=rated("Hotel", 5))),
    "software": ("toolratings-example.com", page("Best CRM Software: Compare the Best Tools", "Read verified reviews.",
                                                 out_links(6), jsonld=rated("SoftwareApplication", 6))),
    "e-commerce marketplace": ("megabazaar-example.com", page("Wireless headphones", "Sold by AudioHub. Ships from Warehouse 3. "
                                                              "Third-party sellers offer this item. Become a seller. "
                                                              + " ".join(f"{100 + i} ratings" for i in range(8)))),
    "home services": ("prohire-example.com", page("Hire a local pro", "Get free quotes from top-rated pros. Hire a local pro today.",
                                                  own_links("prohire-example.com", [f"/pros/roofer-{i}" for i in range(12)]))),
    "B2B suppliers": ("supplierhub-example.com", page("Industrial valve suppliers", "List your company on our network.",
                                                      own_links("supplierhub-example.com", [f"/companies/supplier-{i}" for i in range(15)])
                                                      + out_links(20, anchor="", stem="supplier"))),
    "restaurants": ("eatlist-example.com", page("Restaurants open now", "Browse places to eat.",
                                                jsonld=[{"@type": "SearchResultsPage"}, *rated("Restaurant", 8)])),
}


@pytest.mark.parametrize("industry", sorted(DIRECTORIES))
def test_directories_of_every_industry_are_detected_by_structure(industry):
    domain, p = DIRECTORIES[industry]
    assert not dd.is_known(domain)  # unknown to the known-site list: only the page structure can tell
    v = dd.assess(p, domain, f"https://{domain}/search")
    assert v["is_directory"], (industry, v)
    assert v["method"] == "structure" and len(v["kinds"]) >= 2 and v["weight"] >= dd.MIN_WEIGHT and v["reason"]
    assert all(s["detail"] for s in v["signals"])  # the evidence is kept


@pytest.mark.parametrize("domain,cat", [("clutch.co", "agency"), ("healthgrades.com", "healthcare"), ("avvo.com", "legal"),
                                        ("tripadvisor.com", "travel"), ("tripadvisor.ca", "country domain"), ("g2.com", "software"),
                                        ("etsy.com", "e-commerce"), ("amazon.de", "country domain"), ("houzz.com", "home services"),
                                        ("zillow.com", "real estate"), ("upwork.com", "freelance")])
def test_known_directories_cover_many_industries(domain, cat):
    v = dd.assess(None, domain)
    assert v["is_directory"] and v["method"] == "known" and cat in v["category"]
    assert comp.classify_source(domain) == "directory"


def test_the_known_list_names_no_city_and_no_single_industry_dominates():
    assert not any("chicago" in d for d in dd.KNOWN)
    sizes = {k: len(v) for k, v in dd.KNOWN_BY_CATEGORY.items()}
    assert len(sizes) >= 10 and max(sizes.values()) < 0.25 * len(dd.KNOWN)


# ------------------------------------------------------------------------------------------------ genuine companies are kept
GENUINE = {
    "agency with many services": ("brightpath-example.com", page(
        "BrightPath | Branding, SEO & Web Design", "Call (555) 201-3344. Get a quote.",
        own_links("brightpath-example.com", [f"/services/service-{i}" for i in range(15)]
                  + ["/company/about", "/company/team", "/company/careers", "/company/press", "/company/contact", "/company/leadership"]),
        jsonld=[{"@type": "ProfessionalService", "name": "BrightPath", "aggregateRating": {"ratingValue": 4.9, "reviewCount": 87}}])),
    "online shop with a product grid": ("trailgear-example.com", page(
        "TrailGear | Hiking Boots & Outdoor Gear", " ".join(f"Boot model {i}, {12 + i} reviews, add to cart." for i in range(10)),
        own_links("trailgear-example.com", [f"/products/boot-{i}" for i in range(40)]),
        jsonld=[{"@type": "Product", "name": f"Boot {i}", "aggregateRating": {"ratingValue": 4.4, "reviewCount": 12 + i}} for i in range(10)])),
    "clinic with doctor profiles and locations": ("clearskin-example.com", page(
        "ClearSkin Dermatology", "Find a location near you. Book an appointment. Call (555) 330-1200.",
        own_links("clearskin-example.com", [f"/doctors/dr-{i}" for i in range(12)] + [f"/locations/site-{i}" for i in range(6)]),
        jsonld=[{"@type": "MedicalClinic", "name": "ClearSkin", "aggregateRating": {"ratingValue": 4.8, "reviewCount": 410}}])),
    "law firm with a list-like title": ("smithlaw-example.com", page(
        "Top Personal Injury Lawyers in Denver | Smith & Co", "Free consultation. 4.9 stars, 120 reviews.",
        own_links("smithlaw-example.com", [f"/attorneys/partner-{i}" for i in range(10)] + [f"/practice-areas/area-{i}" for i in range(8)]))),
    "software vendor with an integrations page": ("flowdesk-example.com", page(
        "FlowDesk Integrations", "Connect FlowDesk with the tools you use. Start a free trial.", out_links(30, anchor="", stem="partner"))),
    "manufacturer with a dealer locator": ("rivetworks-example.com", page(
        "Find a dealer | RivetWorks", "Find a dealer near you. Our authorised dealers stock the full range.",
        out_links(26, anchor="", stem="dealer") + out_links(5, stem="dealersite"))),
    "hotel group with its own hotels": ("seabreeze-example.com", page(
        "SeaBreeze Hotels & Resorts", "Book direct for the best rate.",
        own_links("seabreeze-example.com", [f"/hotels/resort-{i}" for i in range(12)]),
        jsonld=[{**h, "url": None} for h in rated("Hotel", 5, external=False)])),
}


@pytest.mark.parametrize("kind", sorted(GENUINE))
def test_genuine_companies_are_not_mistaken_for_directories(kind):
    domain, p = GENUINE[kind]
    v = dd.assess(p, domain, f"https://{domain}/")
    assert not v["is_directory"], (kind, v)


def test_one_signal_alone_never_makes_a_directory():
    # many outbound links alone (a partner page), or a list title alone (a law firm's boast), or ratings alone (a hotel group)
    for p in (page("Partners", links=out_links(40, anchor="")), page("Top 10 Plumbers in Leeds"), page("Hotels", jsonld=rated("Hotel", 6))):
        assert not dd.assess(p, "acme-example.com")["is_directory"]


# ------------------------------------------------------------------------------------------------ in competitor discovery
CONTACT = [{"url": "https://x/contact", "anchor": "Contact us"}]


def _r(url, title, snippet="Dermatology in Denver"):
    return {"position": 1, "url": url, "title": title, "snippet": snippet}


def test_discovery_keeps_structural_directories_as_sources_and_verifies_real_companies():
    clinic = page("Mile High Dermatology | Dermatology Clinic Denver", "Mile High Dermatology, 100 Main St, Denver, CO 80202. Call (303) 555-0100.",
                  CONTACT, headings=["Dermatology", "Medical Dermatology", "Cosmetic Dermatology"])
    weak_home = page("DocsNearby", "Healthcare made simple.")  # the homepage alone does not show it ...
    listing = DIRECTORIES["healthcare"][1]  # ... the listing page the search engine returned does
    serp = {"dermatology denver": [_r("https://milehighderm-example.com/", "Mile High Dermatology"),
                                   _r("https://docsnearby-example.com/dermatology/denver", "Dermatology near Denver")]}
    pages = {"https://milehighderm-example.com/": clinic, "https://docsnearby-example.com/": weak_home,
             "https://docsnearby-example.com/dermatology/denver": listing}
    out = asyncio.run(comp.discover(serp, "ours-example.com", ["Dermatology"], fetch=_fetcher(pages), places=("denver",)))
    assert [c["domain"] for c in out["competitors"]] == ["milehighderm-example.com"]
    src = {s["domain"]: s for s in out["sources"]}
    assert src["docsnearby-example.com"]["classification"] == "directory" and src["docsnearby-example.com"]["detection"] == "structure"
    assert src["docsnearby-example.com"]["signals"] and "Directory or listing site" in src["docsnearby-example.com"]["reason"]
    assert all(u["domain"] != "docsnearby-example.com" for u in out["unverified"])  # a source, not a rejected candidate


def test_a_company_with_a_large_service_menu_is_still_verified():
    shop = page("TrailGear | Hiking Boots Denver", "TrailGear, 9 Elm St, Denver, CO 80203. Call (303) 555-0199. Hiking boots and repairs.",
                CONTACT + own_links("trailgear-example.com", [f"/products/boot-{i}" for i in range(40)]),
                headings=["Hiking Boots", "Hiking Boots Repairs", "Shop"])
    serp = {"hiking boots denver": [_r("https://trailgear-example.com/", "TrailGear Hiking Boots", "Hiking boots in Denver")]}
    out = asyncio.run(comp.discover(serp, "ours-example.com", ["Hiking Boots"], fetch=_fetcher({"https://trailgear-example.com/": shop}),
                                    places=("denver",)))
    assert [c["domain"] for c in out["competitors"]] == ["trailgear-example.com"]


def test_a_directory_is_never_saved_as_a_competitor(client, auth, fixture_site):  # noqa: ARG001 - the owner (admin) registers first
    from tests.test_competitor_companies import _make_site

    _h, sid, _b, _crawl = _make_site(client, fixture_site, "dir-save@example.com")

    def found(dom, **extra):
        return {"domain": dom, "name": dom, "website": f"https://{dom}/", "location": "Denver, CO", "type": "Direct", "services_in_common": ["Dermatology"],
                "why": "w", "ranking_pages": [], "overlapping_keywords": [], "visibility": {}, "evidence_pages": [], "evidence": {}, **extra}
    disc = {"competitors": [found("milehighderm-example.com", category="direct"), found("docsnearby-example.com", classification="directory"),
                            found("healthgrades.com"), found("tripadvisor.co.uk")], "market": "Denver"}
    with session_scope() as db:
        assert comp.refresh_saved(db, sid, disc, set())["saved"] == 1
        assert [c.domain for c in db.query(Competitor).filter(Competitor.site_id == sid)] == ["milehighderm-example.com"]
