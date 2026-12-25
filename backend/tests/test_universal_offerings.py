"""Stage 2: offerings and business models for any kind of business, competitor searches built from them, and synonym matching that
links real other wordings without linking unrelated offerings. Synthetic websites, no network."""
import re
from pathlib import Path

import pytest

from app.services import business_model as bm
from app.services import competitors as comp
from app.services import service_detect as sd
from app.services import synonyms


def pg(url, title, h1="", text="", jsonld=None, headings=None, depth=1):
    return {"url": url, "title": title, "h1": h1 or title, "depth": depth, "text": text or (title + " ") * 40, "words": 300,
            "headings": [{"tag": "h2", "text": h} for h in headings or []], "jsonld": jsonld or []}


def menu_links(base, pages, targets):
    return [{"source_url": p["url"], "target_url": base + t, "anchor": a} for p in pages for t, a in targets]


def market(country="us", coverage="country", cities=(), region=None):
    """A target market the owner saved (the only market competitor discovery uses)."""
    return {"explicit_country": country, "country": country, "lang": "en", "explicit_areas": list(cities),
            "saved": {"competitor": {"coverage": coverage, "cities": list(cities), "region": region}}}


def queries(offerings, model, mkt):
    inp = comp.provisional_inputs(offerings, mkt, model=model)
    return inp, [q["query"] for q in comp.build_queries(inp)]


def off(name, kind=None, confidence=0.9):
    return {"name": name, "confidence": confidence, "kind": kind}


# ---------------------------------------------------------------------------------------------------------------- the 8 industries
def test_ecommerce_store_products_and_categories_are_searched_as_products_to_buy():
    b = "https://trailhead.test"
    pages = [pg(b + "/", "Trailhead | Hiking Boots & Backpacks Online Store", "Outdoor gear", "Add to cart. Free shipping on orders over 50. " * 5, depth=0),
             pg(b + "/collections/hiking-boots", "Hiking Boots", text="Add to cart " * 30),
             pg(b + "/collections/backpacks", "Backpacks", text="Add to cart " * 30),
             pg(b + "/products/alpine-boot", "Alpine Boot", text="add to cart", jsonld=[{"@type": "Product", "name": "Alpine Boot", "offers": {"price": "120"}}]),
             pg(b + "/cart", "Cart", "Your cart")]
    links = menu_links(b, pages, (("/collections/hiking-boots", "Hiking Boots"), ("/collections/backpacks", "Backpacks"), ("/cart", "Cart")))
    found = sd.detect_services(pages, links, home_path="/", site_name="Trailhead", domain="trailhead.test", gsc_queries=[], places=[])
    kinds = {s["name"]: s["kind"] for s in found}
    assert kinds["Hiking Boots"] == "product_category" and kinds["Backpacks"] == "product_category" and kinds["Alpine Boot"] == "product"
    assert "Your cart" not in kinds  # a shop's cart page is not an offering
    model = bm.from_website(pages, links, found)
    assert model["model"] == "ecommerce" and model["provider_noun"]["noun"] == "online store" and model["evidence"]["ecommerce"]
    _inp, qs = queries([off("Hiking Boots", "product_category"), off("Backpacks", "product_category")], model, market())
    assert "buy hiking boots online united states" in qs and "hiking boots online store united states" in qs
    assert not any("company" in q for q in qs)


def test_saas_features_are_searched_as_software_and_plans_are_not_searched():
    b = "https://ledgerly.test"
    pages = [pg(b + "/", "Ledgerly - Invoicing Software for Small Businesses", "Invoicing software", "Start your free trial. No credit card required.",
                depth=0, jsonld=[{"@type": "SoftwareApplication", "name": "Ledgerly", "applicationCategory": "Accounting software",
                                  "featureList": ["Online invoicing", "Expense tracking"]}]),
             pg(b + "/features/online-invoicing", "Online Invoicing"), pg(b + "/features/expense-tracking", "Expense Tracking"),
             pg(b + "/pricing", "Pricing", text="Starter $9 per user / month. Growth $29 per user / month. Billed annually.",
                headings=["Starter", "Growth", "FAQ"])]
    links = menu_links(b, pages, (("/features/online-invoicing", "Online Invoicing"), ("/pricing", "Pricing")))
    found = sd.detect_services(pages, links, home_path="/", site_name="Ledgerly", domain="ledgerly.test", gsc_queries=[], places=[])
    kinds = {s["name"].lower(): s["kind"] for s in found}
    assert kinds["online invoicing"] == "software_feature" and kinds["accounting software"] == "software"
    assert kinds["starter"] == "plan" and kinds["growth"] == "plan" and "faq" not in kinds
    model = bm.from_website(pages, links, found)
    assert model["model"] == "saas"
    inp, qs = queries([off("Online invoicing", "software_feature"), off("Starter", "plan")], model, market("gb"))
    assert inp["plans_not_searched"] == ["Starter"] and not any("starter" in q for q in qs)
    assert "online invoicing software" in qs and "online invoicing software united kingdom" in qs
    _inp, qs2 = queries([off("Accounting software", "software")], model, market("gb"))
    assert not any("software software" in q for q in qs2)  # the word is not added twice


def test_healthcare_clinic_uses_its_own_word_for_itself():
    b = "https://brightsmile.test"
    pages = [pg(b + "/", "Bright Smile Dental Clinic | Family Dentist", "Family dentistry", "Book an appointment today.", depth=0,
                jsonld=[{"@type": "Dentist", "name": "Bright Smile", "availableService": [{"name": "Teeth Whitening"}, {"name": "Dental Implants"}]}])]
    model = bm.from_website(pages, [], [])
    assert model["model"] == "service" and model["provider_noun"]["noun"] == "dental clinic"
    _inp, qs = queries([off("Teeth Whitening", "service"), off("Dental Implants", "service")], model, market("ca", "city", ["toronto"]))
    assert "teeth whitening toronto" in qs and "teeth whitening dental clinic toronto" in qs and not any("company" in q for q in qs)


def test_legal_practice():
    b = "https://harpercole.test"
    pages = [pg(b + "/", "Harper & Cole Law Firm | Personal Injury Lawyers", "Injury lawyers", "Free consultation. Call today for help.", depth=0,
                jsonld=[{"@type": "LegalService", "name": "Harper & Cole"}])]
    model = bm.from_website(pages, [], [])
    assert model["model"] == "service" and model["provider_noun"]["noun"] == "law firm"
    _inp, qs = queries([off("Personal Injury"), off("Car Accident Claims")], model, market("au", "state", region="NSW"))
    assert qs and all("company" not in q for q in qs)
    assert any(q.startswith("personal injury law firm") for q in qs)


def test_manufacturer_products_are_searched_with_manufacturer_and_supplier():
    b = "https://apexplastics.test"
    pages = [pg(b + "/", "Apex Plastics - Injection Molding Manufacturer", "Precision plastic parts",
                "We manufacture precision parts. ISO 9001 certified. Request wholesale pricing; minimum order quantity applies.", depth=0),
             pg(b + "/products/enclosures", "Plastic Enclosures"), pg(b + "/capabilities", "Capabilities", text="OEM contract manufacturing " * 10)]
    model = bm.from_website(pages, [], [off("Plastic Enclosures", "product"), off("Custom Gears", "product")])
    assert model["model"] == "manufacturer" and model["provider_noun"]["noun"] == "manufacturer"
    _inp, qs = queries([off("Plastic Enclosures", "product")], model, market("de"))
    assert "plastic enclosures manufacturer germany" in qs and "plastic enclosures supplier germany" in qs
    assert not any(q.startswith("buy ") for q in qs)  # a manufacturer's product is not searched as a retail purchase


def test_home_services_contractor():
    b = "https://rapidflow.test"
    pages = [pg(b + "/", "Rapid Flow Plumbing | Licensed Plumber", "Emergency plumbing", "Get a free quote. Call now for same-day service.", depth=0,
                jsonld=[{"@type": "Plumber", "name": "Rapid Flow"}])]
    model = bm.from_website(pages, [], [])
    assert model["model"] == "service" and model["provider_noun"]["noun"] == "plumber"
    _inp, qs = queries([off("Drain Cleaning"), off("Water Heater Repair")], model, market("us", "city", ["austin"], "TX"))
    assert "drain cleaning austin" in qs and "drain cleaning plumber austin" in qs and "drain cleaning austin tx" in qs


def test_restaurant_cuisine_and_menu():
    b = "https://nonnas.test"
    pages = [pg(b + "/", "Nonna's Trattoria | Italian Restaurant", "Italian restaurant", "Book a table. Order online for pickup.", depth=0,
                jsonld=[{"@type": "Restaurant", "name": "Nonna's", "servesCuisine": ["Italian", "Pizza"]}]), pg(b + "/menu", "Our Menu", "Menu")]
    found = sd.detect_services(pages, [], home_path="/", site_name="Nonna's Trattoria", domain="nonnas.test", gsc_queries=[], places=[])
    assert {s["name"]: s["kind"] for s in found} == {"Italian": "menu", "Pizza": "menu"}
    model = bm.from_website(pages, [], found)
    assert model["model"] == "restaurant"
    _inp, qs = queries([off("Italian", "menu")], model, market("gb", "city", ["leeds"]))
    assert qs[:2] == ["italian leeds", "italian restaurant leeds"]


def test_marketing_agency():
    b = "https://northstar.test"
    pages = [pg(b + "/", "Northstar Digital - PPC & SEO Marketing Agency", "Growth marketing", "Get a free quote for your campaign.", depth=0,
                jsonld=[{"@type": "ProfessionalService", "name": "Northstar"}])]
    model = bm.from_website(pages, [], [])
    assert model["model"] == "service" and model["provider_noun"]["noun"] == "marketing agency"
    _inp, qs = queries([off("PPC Management"), off("SEO")], model, market("pk", "city", ["lahore"]))
    assert "ppc management lahore" in qs and "ppc management marketing agency lahore" in qs and not any("company" in q for q in qs)


def test_marketplace_platform():
    pages = [pg("https://handyhub.test/", "HandyHub - Find local handymen", "Hire a local pro", "Become a provider: list your services. Join as a pro.",
                depth=0)]
    model = bm.from_website(pages, [], [])
    assert model["model"] == "marketplace"
    _inp, qs = queries([off("Furniture Assembly")], model, market("us"))
    assert "furniture assembly marketplace united states" in qs


# ------------------------------------------------------------------------------------------------------------------------ synonyms
@pytest.mark.parametrize("ours,theirs", [
    ("PPC Management", "Paid Search Advertising"), ("Paid Search", "Search Engine Marketing (SEM)"), ("PPC", "pay-per-click campaigns"),
    ("Personal Injury Lawyer", "Personal Injury Attorneys"), ("HVAC Repair", "Heating and Cooling Repair"), ("Dentist", "Family Dentistry"),
    ("Search Engine Optimisation", "search engine optimization audits"), ("Tyres", "Tires and wheels"), ("CRM Software", "customer relationship management software"),
    ("Physiotherapy", "Physical Therapy"), ("Sneakers", "Trainers"), ("Point of Sale", "POS systems"), ("Injection Moulding", "injection molding"),
    ("Takeaway", "Takeout menu"), ("Plumber", "Plumbing services")])
def test_other_wordings_match_across_industries(ours, theirs):
    assert synonyms.matches(ours, theirs)


@pytest.mark.parametrize("ours,theirs", [
    ("Paid Search", "SEO Services"), ("Paid Social", "PPC Management"), ("PPC Management", "Paid Social"), ("Web Design", "Paid Search"),
    ("Semantic SEO", "PPC"), ("Dental Marketing", "Dentist in Austin"), ("Personal Injury Lawyer", "Divorce Attorney"), ("HVAC Repair", "Plumbing Repair"),
    ("POS Systems", "job position"), ("Hotel", "Hostel"), ("Car Repair", "Car Wash"), ("Roofing", "Plumbing"), ("CRM Software", "ERP Software"),
    ("Dentist", "Dental Marketing Agency"), ("Lawyer", "Attorney Marketing Services"), ("Takeout", "Pizza delivery")])
def test_unrelated_offerings_are_not_equivalent(ours, theirs):
    assert not synonyms.matches(ours, theirs)
    assert not synonyms.equivalent(ours, theirs)


def test_equivalence_is_not_transitive_and_keeps_the_rest_of_the_phrase():
    assert synonyms.equivalent("PPC Management", "Paid Search") and synonyms.equivalent("Attorney", "Lawyer")
    assert not synonyms.equivalent("Dental Marketing", "Dentist")  # "marketing" changes what is offered
    assert "dentistry marketing" in synonyms.variants("Dental Marketing") and "dentistry" not in synonyms.variants("Dental Marketing")
    for group in synonyms.GROUPS:  # no term belongs to two groups: groups can never chain into one another
        for other in synonyms.GROUPS:
            if other is not group:
                assert not set(map(synonyms.norm, group)) & set(map(synonyms.norm, other)), (group, other)


def test_competitor_evidence_uses_synonyms_but_not_unrelated_offerings():
    docs = [{"final_url": "https://rival.test/", "title": "Rival | Paid Search Advertising", "meta_description": "", "headings": [], "links": [], "text": ""}]
    assert comp.service_evidence(["PPC Management"], docs)[0]["strength"] == "strong"
    assert comp.service_evidence(["Paid Social"], docs) == [] and comp.service_evidence(["Web Design"], docs) == []
    clinic = [{"final_url": "https://dent.test/", "title": "Family Dentist", "meta_description": "", "headings": [], "links": [], "text": ""}]
    assert comp.service_evidence(["Dental Marketing"], clinic) == []  # a dentist is not a dental marketing competitor


# ------------------------------------------------------------------------------------------------------------- honest when unsure
def test_unknown_business_model_is_reported_and_adds_no_assumed_words():
    model = bm.from_website([pg("https://x.test/", "Welcome", "Hello", "We are passionate about quality.", depth=0)], [], [])
    assert model["model"] == "unknown" and model["confidence"] == 0.0 and "do not show clearly" in model["reason"]
    inp, qs = queries([off("Consulting")], model, market("us"))
    assert inp["business_model"]["model"] == "unknown" and any("not determined" in n for n in inp["notes"])
    assert qs == ["consulting united states"]  # the offering in the saved market, nothing else
    assert bm.from_website([], [], [])["model"] == "unknown"


def test_conflicting_signals_are_reported_as_uncertain():
    pages = [pg("https://mixed.test/", "Acme", "Acme", "Start your free trial. Request a demo. Get a free quote. Book an appointment.", depth=0,
                jsonld=[{"@type": "SoftwareApplication"}, {"@type": "ProfessionalService"}])]
    model = bm.from_website(pages, [], [])
    assert model["uncertain"] and model["secondary"] and "uncertain" in model["reason"]
    assert comp.provisional_inputs([off("Audits")], market(), model=model)["notes"]


def test_verified_profile_fact_wins_and_a_conflict_is_reported():
    web = bm.from_website([pg("https://s.test/", "Studio", "Studio", "Get a free quote. Book an appointment.", depth=0,
                              jsonld=[{"@type": "ProfessionalService"}])], [], [])
    out = bm.resolve(web, "An online retailer of handmade ceramics")
    assert out["model"] == "ecommerce" and out["source"] == "business_profile" and out["conflict"] and out["website_model"] == "service"
    unclear = bm.resolve(web, "We love what we do")
    assert unclear["model"] == "service" and "does not name a model" in unclear["reason"]


def test_no_saved_market_means_no_searches_and_no_default_country():
    model = bm.from_website([pg("https://p.test/", "Rapid Plumbing | Plumber", "Plumber", "Get a free quote.", depth=0,
                                jsonld=[{"@type": "Plumber"}])], [], [])
    inp = comp.provisional_inputs([off("Drain Cleaning")], {"explicit_country": None, "country": "us", "lang": "en", "saved": {}}, model=model)
    assert not inp["ready"] and any("Saved target market" in m for m in inp["missing"])
    assert inp["country"] is None and inp["country_name"] is None
    assert comp.build_queries(dict(inp, ready=True)) == []  # even if forced, nothing is searched without a market
    prof = comp.discovery_inputs({"services": ["Drain Cleaning"]}, {"places": [], "country": "us", "country_name": "United States",
                                                                     "country_source": "the pages' language attribute"}, True, model)
    assert not prof["ready"] and prof["missing"]


def test_missing_offerings_are_reported():
    inp = comp.provisional_inputs([off("Maybe Something", confidence=0.3)], market(), model=None)
    assert not inp["ready"] and any("Website services" in m for m in inp["missing"]) and inp["business_model"]["model"] == "unknown"


def test_verified_audience_shapes_a_query_and_guessed_audience_does_not():
    inp = comp.discovery_inputs({"services": ["Bookkeeping"], "audience": ["restaurants"]},
                                {"places": [], "country": "gb", "country_name": "United Kingdom", "country_source": "the project's saved market"}, True,
                                {"model": "service", "label": "Service business", "confidence": 0.8, "source": "website", "reason": "x"})
    qs = comp.build_queries(inp)
    aud = [q for q in qs if q["modifier"] == "for restaurants"]
    assert aud and aud[0]["query"] == "bookkeeping for restaurants united kingdom" and "Business Profile" in aud[0]["modifier_reason"]
    assert all(q["business_model"] == "service" for q in qs)


def test_every_added_word_says_where_it_came_from():
    model = {"model": "ecommerce", "label": "Online store / retailer", "confidence": 0.8, "source": "website", "reason": "x", "provider_noun": None}
    inp = comp.provisional_inputs([off("Yoga Mats", "product_category")], market("in"), model=model)
    for q in comp.build_queries(inp):
        assert (q["modifier"] is None) == (q["modifier_reason"] is None) and q["pattern"] == "ecommerce"


def test_new_modules_hardcode_no_location_or_project():
    root = Path(__file__).resolve().parents[1] / "app" / "services"
    for name in ("business_model.py", "synonyms.py"):
        src = (root / name).read_text(encoding="utf-8").lower()
        assert not re.search(r"chicago|illinois|united states|\bqrm\b|toronto|lahore", src), name


# ------------------------------------------------------------------------------------------- regressions found on a real project
def test_regression_generic_saas_wording_variations_count_once():
    """"integration", "integrations" and "uptime" are one weak generic signal, not three: alone they never decide the model."""
    pages = [pg(f"https://g.test/p{i}", f"Page {i}", text=w) for i, w in enumerate(["We offer integration.", "Many integrations.", "99.9% uptime.",
                                                                                      "Integrations with your tools.", "Cancel anytime."])]
    model = bm.from_website(pages, [], [])
    assert model["scores"]["saas"] == 1 and len({e["signal"] for e in model["evidence"]["saas"]}) == 1
    assert model["model"] == "unknown"  # weak generic wording alone is not evidence of a software business


def test_regression_marketing_agency_with_integration_and_uptime_wording_is_a_service_business():
    b = "https://agency.test"
    pages = [pg(b + "/", "Northstar | Digital Marketing Agency", "Grow with us", "Get a free quote. We handle CRM integrations and site uptime.", depth=0)]
    pages += [pg(b + f"/{s}/", t, text=f"{t}. Integrations with analytics. Uptime monitoring included. " * 5)
              for s, t in (("seo", "SEO Services"), ("ppc", "PPC Management"), ("web-design", "Website Design"), ("hosting", "Website Maintenance"))]
    offerings = [off(n, "service") for n in ("SEO", "PPC Management", "Website Design", "Website Maintenance", "Social Media Marketing")]
    model = bm.from_website(pages, [], offerings)
    assert model["model"] == "service" and not model.get("uncertain") and model["provider_noun"]["noun"] == "marketing agency"
    assert model["scores"]["service"] > model["scores"].get("saas", 0) and model["scores"].get("saas", 0) <= 2


def test_regression_wordpress_category_archive_is_not_a_product_category():
    b = "https://agency.test"
    pages = [pg(b + "/", "Northstar | Marketing Agency", "Marketing", "Get a free quote.", depth=0),
             pg(b + "/seo/", "SEO Services", "SEO Services", "Our SEO services. " * 40),
             pg(b + "/category/seo/", "SEO Archives", "Category: SEO", "Blog posts about SEO. " * 40)]
    links = menu_links(b, pages, (("/seo/", "SEO"),)) + [{"source_url": b + "/blog/", "target_url": b + "/category/seo/", "anchor": "SEO"}]
    assert sd.kind_from_url(b + "/category/seo/") is None and not sd.has_shop(pages, links)
    found = sd.detect_services(pages, links, home_path="/", site_name="Northstar", domain="agency.test", gsc_queries=[], places=[])
    assert all(s["kind"] != "product_category" for s in found)
    assert next(s for s in found if s["name"].lower().startswith("seo"))["kind"] == "service"


def test_regression_genuine_store_categories_are_still_product_categories():
    assert sd.kind_from_url("https://s.test/product-category/boots/") == "product_category"  # WooCommerce
    assert sd.kind_from_url("https://s.test/collections/boots") == "product_category"  # Shopify
    assert sd.kind_from_url("https://s.test/shop/category/boots/") == "product_category"  # a category under the shop folder
    assert sd.kind_from_url("https://s.test/category/boots/", shop=True) == "product_category"  # a store using /category/
    store = [pg("https://s.test/", "Boot Barn | Shop Boots", "Boots", "Add to cart. Proceed to checkout.", depth=0),
             pg("https://s.test/category/work-boots/", "Work Boots", text="Add to cart " * 30)]
    links = menu_links("https://s.test", store, (("/category/work-boots/", "Work Boots"),))
    assert sd.has_shop(store, links)
    found = sd.detect_services(store, links, home_path="/", site_name="Boot Barn", domain="s.test", gsc_queries=[], places=[])
    assert {s["name"]: s["kind"] for s in found}.get("Work Boots") == "product_category"


def test_regression_genuinely_mixed_evidence_stays_uncertain():
    # equally strong evidence both ways: software (schema + free trial) and service (schema + quote request), no word for itself
    pages = [pg("https://m.test/", "Acme", "Acme", "Start your free trial. Get a free quote.", depth=0,
                jsonld=[{"@type": "SoftwareApplication"}, {"@type": "ProfessionalService"}])]
    model = bm.from_website(pages, [], [])
    assert model["scores"]["saas"] == model["scores"]["service"] == 5
    assert model["uncertain"] and {model["model"], model["secondary"]} == {"saas", "service"} and model["confidence"] < 0.7
    assert "uncertain" in model["reason"]
