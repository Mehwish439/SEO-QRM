"""Stage 5, component 6: structured data accuracy (false positives, rich-result wording, Microdata, RDFa, conflicts)."""
from __future__ import annotations

import re

from app.audit.page_checks import check_page
from app.audit.rules import RULES
from app.audit.schema_validator import SPECS, conflicts, features_for, validate_jsonld, validate_microdata
from app.crawler.parser import parse_html

from .technical_helpers import crawl, issues, page, site, urls_with

B = "https://shop.test"
CTX = "https://schema.org"


def errors(items):
    return [f["message"] for f in validate_jsonld(items)["findings"] if f["level"] == "error"]


def warnings(items):
    return [f["message"] for f in validate_jsonld(items)["findings"] if f["level"] == "warning"]


# ----------------------------------------------------------------------------- false positives removed
def test_types_without_a_search_feature_have_no_required_properties():
    for t in ("Organization", "WebPage", "Service", "Person", "Article", "BlogPosting", "HowTo", "PostalAddress"):
        assert errors([{"@context": CTX, "@type": t}]) == [], t
        assert SPECS[t]["required"] == [], t


def test_site_wide_organization_and_website_markup_produce_no_recommended_noise():
    org = {"@context": CTX, "@type": "Organization", "name": "Acme", "url": "https://acme.test"}  # no logo, sameAs, contactPoint
    web = {"@context": CTX, "@type": "WebSite", "name": "Acme", "url": "https://acme.test"}       # no publisher
    assert warnings([org, web]) == [] and errors([org, web]) == []


def test_bare_id_references_are_not_validated_as_incomplete_items():
    article = {"@context": CTX, "@type": "BlogPosting", "headline": "H", "image": "i", "datePublished": "2026-01-01",
               "dateModified": "2026-01-02", "author": {"@type": "Person", "@id": "#me"},
               "publisher": {"@type": "Organization", "@id": "#org"}}
    graph_ref = {"@context": CTX, "@type": "LocalBusiness", "@id": "#biz"}  # flattened @graph node that only points elsewhere
    assert errors([article, graph_ref]) == []


def test_real_missing_required_properties_are_still_reported_with_their_feature():
    msgs = errors([{"@context": CTX, "@type": "Product", "description": "No name"}])
    assert "Product: missing required name (listed as required for Google's Product snippet feature)" in msgs
    assert any(m.startswith("Product: needs at least one of offers, review, aggregateRating") for m in msgs)
    assert errors([{"@context": CTX, "@type": "Event", "name": "E"}]) == [
        "Event: missing required startDate, location (listed as required for Google's Event feature)"]
    assert errors([{"@context": CTX, "@type": "Restaurant", "name": "R"}])  # LocalBusiness subtype still needs an address


def test_price_range_is_never_prompted_for():
    biz = {"@context": CTX, "@type": "LocalBusiness", "name": "A", "address": "x", "telephone": "1", "openingHoursSpecification": [],
           "geo": {}, "url": "u", "image": "i"}
    assert not [w for w in warnings([biz]) if "priceRange" in w]
    assert "priceRange" in SPECS["LocalBusiness"]["recommended"]  # still offered by the generator when the information exists


def test_recommended_notes_remain_for_types_whose_appearance_depends_on_them():
    w = warnings([{"@context": CTX, "@type": "Product", "name": "P", "offers": {"@type": "Offer", "price": "1", "priceCurrency": "EUR"}}])
    assert any(m.startswith("Product: missing recommended") for m in w)


def test_no_message_or_rule_text_claims_rich_result_eligibility():
    claims = re.compile(r"(eligible for|qualif(y|ies) for|will (get|show|appear)|rich results? (guaranteed|enabled))", re.I)
    samples = [{"@context": CTX, "@type": t} for t in SPECS]
    texts = [f["message"] for f in validate_jsonld(samples)["findings"]]
    texts += [RULES[r].description for r in ("schema_missing_required", "schema_missing_recommended", "microdata_missing_required")]
    for t in texts:
        if claims.search(t):
            assert re.search(r"(does not|never|not) (by itself )?make", t, re.I), t
    assert all("eligib" not in f["feature"].lower() for f in features_for(list(SPECS)))


# ----------------------------------------------------------------------------- formats
MICRO_RDFA = b"""<!doctype html><html lang="en"><head><title>Shop</title></head><body>
<div itemscope itemtype="https://schema.org/Product">
  <span itemprop="description">Nice</span>
  <div itemprop="offers" itemscope itemtype="https://schema.org/Offer"><span itemprop="price">5</span></div>
</div>
<div vocab="https://schema.org/" typeof="LocalBusiness"><span property="name">Acme</span></div>
<p typeof="schema:Event https://schema.org/MusicEvent">x</p>
</body></html>"""


def test_parser_reads_rdfa_types_and_microdata_properties_per_item():
    p = parse_html(MICRO_RDFA, "https://shop.test/p")
    assert p.rdfa_types == ["LocalBusiness", "Event", "MusicEvent"]
    assert p.microdata == [{"type": "https://schema.org/Product", "props": ["description", "offers"]}]  # 'price' belongs to the Offer
    msgs = [f["message"] for f in validate_microdata(p.microdata)]
    assert any(m.startswith("Product: missing required name") for m in msgs)


def test_a_page_with_only_rdfa_is_not_reported_as_having_no_structured_data():
    html = b'<!doctype html><html lang="en"><head><title>T</title></head><body><div vocab="https://schema.org/" typeof="Organization">x</div></body></html>'
    p = parse_html(html, "https://shop.test/r")
    ids = {r for r, _ in check_page("https://shop.test/r", p, status=200, headers={}, size=len(html), elapsed_ms=10, indexable=True,
                                    directives=set())}
    assert "schema_none" not in ids


def test_malformed_microdata_and_rdfa_never_crash():
    html = b'<html><body><div itemscope><span itemprop="">x</span></div><div typeof="  ">y</div><div itemscope itemtype="">z</div></body></html>'
    p = parse_html(html, "https://shop.test/m")
    assert p.rdfa_types == [] and validate_microdata(p.microdata) == []
    assert validate_microdata([None, "x", {"type": None}]) == []


# ----------------------------------------------------------------------------- conflicts
def test_conflicting_entities():
    same_id = [{"@type": "Organization", "@id": "#o", "name": "Acme"}, {"@type": "Organization", "@id": "#o", "name": "Acme Ltd"}]
    assert conflicts(same_id) == ["@id #o is declared with different names: Acme, Acme Ltd"]
    two_faq = [{"@type": "FAQPage", "mainEntity": []}, {"@type": "FAQPage", "mainEntity": []}]
    assert "2 separate FAQPage items" in conflicts(two_faq)[0]
    orgs = [{"@type": "Organization", "name": "Acme"}, {"@type": "LocalBusiness", "name": "Other Co"}]
    assert conflicts(orgs)[0].startswith("Several organisation entities")


def test_legitimate_markup_is_not_a_conflict():
    ok = [{"@type": "Organization", "@id": "#a", "name": "Acme"}, {"@type": "Organization", "@id": "#partner", "name": "Partner"},
          {"@type": "Organization", "@id": "#a"},                               # reference to #a
          {"@type": "WebSite", "@id": "#site", "name": "Acme"}, {"@type": "BreadcrumbList"}, {"@type": "BreadcrumbList"}]
    assert conflicts(ok) == []
    assert conflicts([]) == [] and conflicts(["nope", 3, None]) == []


def test_analysis_lists_microdata_and_conflict_findings_without_scoring_them(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech E1")
    pages = [page(f"{B}/"),
             page(f"{B}/p/", data={"microdata": [{"type": "https://schema.org/Product", "props": ["description"]}],
                                   "microdata_types": ["https://schema.org/Product"]}),
             page(f"{B}/c/", data={"jsonld": [{"@type": "Organization", "@id": "#o", "name": "A"}, {"@type": "Person", "@id": "#o", "name": "A"}]}),
             page(f"{B}/fine/", data={"jsonld": [{"@context": CTX, "@type": "Organization", "name": "Acme"}]})]
    cid = crawl(sid, pages, [(f"{B}/", p["url"]) for p in pages[1:]])
    assert urls_with(cid, "microdata_missing_required") == {f"{B}/p/"}
    found = issues(cid, "schema_conflicting_entities")
    assert [i["url"] for i in found] == [f"{B}/c/"] and "different types" in found[0]["details"]["problems"][0]


def test_schema_report_shows_formats_features_and_never_implies_eligibility(client, auth, crawled):
    r = client.get(f"/api/crawls/{crawled['crawl_id']}/schema", headers=auth).json()
    assert "does not mean a page will get a rich result" in r["note"] and "never implied" in r["features_note"]
    good = next(p for p in r["pages"] if p["url"].endswith("/good-schema"))
    assert good["formats"] == ["JSON-LD"] and {"type": "FAQPage", "feature": SPECS["FAQPage"]["feature"]} in good["related_features"]
    home = next(p for p in r["pages"] if p["url"].rstrip("/") == crawled["base"])
    assert not [m for m in home["problems"] if "Organization" in m or "WebSite" in m]  # site-wide markup is valid
