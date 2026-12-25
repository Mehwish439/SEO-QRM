"""schema.org JSON-LD validation and template generation.

Required/recommended properties follow Google's public rich-result documentation where a rich
result exists for the type, and otherwise sensible schema.org practice. This is a pragmatic
validator, not a full schema.org vocabulary checker (see KNOWN_LIMITATIONS.md).
"""
from __future__ import annotations

import json
from typing import Any

# type -> required / recommended properties, and the Google search feature the type relates to (if any).
#
# schema.org itself defines no required properties. "required" is only filled in for types whose Google search feature
# documentation lists required properties; for every other type it is empty, so a missing property there is never an
# error. "warn" marks types whose search appearance depends on the recommended properties: only those get
# "missing recommended" notes (site-wide Organization / WebSite markup does not). None of this tests rich-result
# eligibility, which also depends on content, policies and the search engine's own choice.
SPECS: dict[str, dict[str, Any]] = {
    "Organization": {"required": [], "recommended": ["name", "url", "logo", "sameAs", "contactPoint"], "feature": None, "warn": False},
    "LocalBusiness": {"required": ["name", "address"], "recommended": ["telephone", "openingHoursSpecification", "geo", "url", "image", "priceRange"],
                      "feature": "Local business details", "warn": True,
                      "quiet": ["priceRange"]},  # optional and not applicable to every business: never prompted for
    "Product": {"required": ["name"], "recommended": ["image", "description", "offers", "brand", "sku", "aggregateRating", "review"],
                "any_of": [["offers", "review", "aggregateRating"]], "feature": "Product snippet", "warn": True},
    "Offer": {"required": ["price", "priceCurrency"], "recommended": ["availability", "url", "priceValidUntil"], "feature": "Product snippet", "warn": True},
    "AggregateRating": {"required": ["ratingValue"], "recommended": ["bestRating"], "any_of": [["reviewCount", "ratingCount"]],
                        "feature": "Review snippet", "warn": True},
    "Review": {"required": ["author", "reviewRating"], "recommended": ["datePublished", "reviewBody"], "feature": "Review snippet", "warn": True},
    "Article": {"required": [], "recommended": ["headline", "image", "datePublished", "dateModified", "author", "publisher"],
                "feature": "Article", "warn": True},
    "BlogPosting": {"required": [], "recommended": ["headline", "image", "datePublished", "dateModified", "author", "publisher"],
                    "feature": "Article", "warn": True},
    "NewsArticle": {"required": [], "recommended": ["headline", "image", "datePublished", "dateModified", "author", "publisher"],
                    "feature": "Article", "warn": True},
    "BreadcrumbList": {"required": ["itemListElement"], "recommended": [], "feature": "Breadcrumb", "warn": False},
    "ListItem": {"required": ["position"], "recommended": ["name", "item"], "feature": "Breadcrumb", "warn": False},
    "FAQPage": {"required": ["mainEntity"], "recommended": [], "feature": "FAQ (Google shows it only for some government and health sites)",
                "warn": False},
    "Question": {"required": ["name", "acceptedAnswer"], "recommended": [], "feature": "FAQ", "warn": False},
    "Answer": {"required": ["text"], "recommended": [], "feature": "FAQ", "warn": False},
    "WebSite": {"required": ["name", "url"], "recommended": ["potentialAction", "publisher"], "feature": "Site name", "warn": False},
    "WebPage": {"required": [], "recommended": ["name", "url", "description", "isPartOf"], "feature": None, "warn": False},
    "Service": {"required": [], "recommended": ["name", "provider", "description", "areaServed", "serviceType"], "feature": None, "warn": False},
    "Person": {"required": [], "recommended": ["name", "url", "jobTitle", "sameAs", "image"], "feature": None, "warn": False},
    "Event": {"required": ["name", "startDate", "location"], "recommended": ["endDate", "description", "image", "offers", "organizer", "eventStatus"],
              "feature": "Event", "warn": True},
    "PostalAddress": {"required": [], "recommended": ["streetAddress", "addressLocality", "postalCode", "addressCountry"], "feature": None, "warn": False},
    "VideoObject": {"required": ["name", "thumbnailUrl", "uploadDate"], "recommended": ["description", "contentUrl", "duration"],
                    "feature": "Video", "warn": True},
    "Recipe": {"required": ["name", "image"], "recommended": ["author", "recipeIngredient", "recipeInstructions", "totalTime"],
               "feature": "Recipe", "warn": True},
    "JobPosting": {"required": ["title", "description", "datePosted", "hiringOrganization", "jobLocation"],
                   "recommended": ["validThrough", "employmentType", "baseSalary"], "feature": "Job posting", "warn": True},
    # Google retired HowTo rich results in 2023: validated as plain schema.org (nothing required).
    "HowTo": {"required": [], "recommended": ["name", "step", "image", "totalTime"], "feature": None, "warn": False},
    "SoftwareApplication": {"required": ["name"], "recommended": ["offers", "aggregateRating", "applicationCategory", "operatingSystem"],
                            "any_of": [["aggregateRating", "review"]], "feature": "Software app", "warn": True},
}
NOT_ELIGIBILITY = ("These checks use a subset of schema.org and Google's documented requirements. Passing them does not mean a page "
                   "will get a rich result; failing a recommended property does not prevent one.")
# Subtypes validated with their parent's spec.
PARENTS = {
    "Restaurant": "LocalBusiness", "Store": "LocalBusiness", "Dentist": "LocalBusiness", "MedicalBusiness": "LocalBusiness",
    "ProfessionalService": "LocalBusiness", "LegalService": "LocalBusiness", "AutoRepair": "LocalBusiness",
    "Hotel": "LocalBusiness", "LodgingBusiness": "LocalBusiness", "HomeAndConstructionBusiness": "LocalBusiness",
    "RealEstateAgent": "LocalBusiness", "TechArticle": "Article", "Corporation": "Organization",
    "NGO": "Organization", "EducationalOrganization": "Organization", "OnlineStore": "Organization",
    "AboutPage": "WebPage", "ContactPage": "WebPage", "CollectionPage": "WebPage", "ItemPage": "WebPage",
    "ProfilePage": "WebPage", "FAQPage": "FAQPage", "MusicEvent": "Event", "BusinessEvent": "Event",
    "Festival": "Event", "ProductGroup": "Product",
}
LOCAL_TYPES = {"LocalBusiness"} | {k for k, v in PARENTS.items() if v == "LocalBusiness"}


def _types(item: dict) -> list[str]:
    t = item.get("@type")
    if isinstance(t, str):
        return [t.rsplit("/", 1)[-1]]
    if isinstance(t, list):
        return [x.rsplit("/", 1)[-1] for x in t if isinstance(x, str)]
    return []


def _present(item: dict, prop: str) -> bool:
    v = item.get(prop)
    return v not in (None, "", [], {})


def is_reference(item: dict) -> bool:
    """A node that only points at an entity defined elsewhere ({"@type": "Organization", "@id": "#org"}): nothing to validate."""
    return bool(item.get("@id")) and all(k.startswith("@") for k in item)


def spec_for(t: str) -> dict | None:
    return SPECS.get(t) or SPECS.get(PARENTS.get(t, ""))


def validate_item(item: Any, path: str = "", top_level: bool = True, depth: int = 0) -> list[dict]:
    """Return findings: {level: error|warning|structure, type, path, message, properties}."""
    findings: list[dict] = []
    if not isinstance(item, dict):
        return [{"level": "structure", "type": None, "path": path or "$", "message": "JSON-LD item is not an object"}]
    if not top_level and is_reference(item):
        return findings
    types = _types(item)
    if top_level:
        ctx = item.get("@context")
        ctx_text = json.dumps(ctx) if ctx is not None else ""
        if not ctx:
            findings.append({"level": "structure", "type": ",".join(types) or None, "path": path or "$",
                             "message": "Missing @context (expected https://schema.org)"})
        elif "schema.org" not in ctx_text:
            findings.append({"level": "structure", "type": ",".join(types) or None, "path": path or "$",
                             "message": f"Unexpected @context {ctx_text[:80]}"})
    if not types:
        if top_level or any(k for k in item if not k.startswith("@")):
            if top_level:
                findings.append({"level": "structure", "type": None, "path": path or "$", "message": "Item has no @type"})
        return findings
    reference_only = is_reference(item)  # a top-level @graph node can also be a bare reference
    for t in types:
        spec = spec_for(t)
        if not spec or reference_only:
            continue
        why = f" (listed as required for Google's {spec['feature']} feature)" if spec.get("feature") else ""
        missing = [p for p in spec["required"] if not _present(item, p)]
        if missing:
            findings.append({"level": "error", "type": t, "path": path or "$", "properties": missing, "feature": spec.get("feature"),
                             "message": f"{t}: missing required {', '.join(missing)}{why}"})
        for group in spec.get("any_of", []):
            if not any(_present(item, p) for p in group):
                findings.append({"level": "error", "type": t, "path": path or "$", "properties": group, "feature": spec.get("feature"),
                                 "message": f"{t}: needs at least one of {', '.join(group)}{why}"})
        quiet = set(spec.get("quiet") or ())
        rec = [p for p in spec["recommended"] if p not in quiet and not _present(item, p)] if top_level and spec.get("warn") else []
        if rec:
            findings.append({"level": "warning", "type": t, "path": path or "$", "properties": rec,
                             "message": f"{t}: missing recommended {', '.join(rec)}"})
    if depth < 6:
        for key, value in item.items():
            if key.startswith("@"):
                continue
            children = value if isinstance(value, list) else [value]
            for i, child in enumerate(children[:50]):
                if isinstance(child, dict) and child.get("@type"):
                    findings.extend(validate_item(child, f"{path or '$'}.{key}[{i}]" if isinstance(value, list) else f"{path or '$'}.{key}", False, depth + 1))
    return findings


def validate_jsonld(items: list) -> dict:
    """Validate parsed JSON-LD items; return {types, findings, errors, warnings}."""
    findings: list[dict] = []
    types: list[str] = []
    for i, item in enumerate(items):
        if isinstance(item, dict):
            types.extend(_types(item))
        findings.extend(validate_item(item, f"$[{i}]"))
    return {
        "types": list(dict.fromkeys(types)),
        "findings": findings,
        "errors": sum(1 for f in findings if f["level"] in ("error", "structure")),
        "warnings": sum(1 for f in findings if f["level"] == "warning"),
    }


def features_for(types: list[str]) -> list[dict]:
    """The Google search feature each type relates to: context only, never a claim that the page qualifies."""
    out = []
    for t in dict.fromkeys(types):
        spec = spec_for(t)
        if spec and spec.get("feature"):
            out.append({"type": t, "feature": spec["feature"]})
    return out


def validate_microdata(items: list[dict]) -> list[dict]:
    """Microdata items ({type, props}) checked against the same required properties as JSON-LD."""
    findings = []
    for i, it in enumerate(items or []):
        if not isinstance(it, dict):
            continue
        props = set(it.get("props") or [])
        t = (it.get("type") or "").rstrip("/").rsplit("/", 1)[-1]
        spec = spec_for(t)
        if not spec:
            continue
        why = f" (listed as required for Google's {spec['feature']} feature)" if spec.get("feature") else ""
        missing = [p for p in spec["required"] if p not in props]
        if missing:
            findings.append({"level": "error", "type": t, "path": f"microdata[{i}]", "properties": missing,
                             "message": f"{t}: missing required {', '.join(missing)}{why}"})
        for group in spec.get("any_of", []):
            if not props & set(group):
                findings.append({"level": "error", "type": t, "path": f"microdata[{i}]", "properties": group,
                                 "message": f"{t}: needs at least one of {', '.join(group)}{why}"})
    return findings


ORG_FAMILY = {"Organization", "Corporation", "NGO", "EducationalOrganization", "OnlineStore"} | {"LocalBusiness"}


def conflicts(items: list) -> list[str]:
    """Conflicting entities among a page's top-level JSON-LD nodes (after @graph flattening)."""
    out: list[str] = []
    by_id: dict[str, list[dict]] = {}
    faq = 0
    org_names: dict[str, set[str]] = {}
    for it in items or []:
        if not isinstance(it, dict) or is_reference(it):
            continue
        if isinstance(it.get("@id"), str):
            by_id.setdefault(it["@id"], []).append(it)
        types = set(_types(it))
        if "FAQPage" in types:
            faq += 1
        name = it.get("name") if isinstance(it.get("name"), str) else None
        fam = {t for t in types if t in ORG_FAMILY or PARENTS.get(t) in ORG_FAMILY}
        if fam and name and name.strip() and not it.get("@id"):
            org_names.setdefault("organization", set()).add(name.strip())
    for node_id, nodes in by_id.items():
        if len(nodes) < 2:
            continue
        type_sets = {tuple(sorted(_types(n))) for n in nodes}
        names = {n["name"].strip() for n in nodes if isinstance(n.get("name"), str) and n["name"].strip()}
        if len(type_sets) > 1:
            out.append(f"@id {node_id} is declared with different types: {', '.join('/'.join(t) or '(none)' for t in sorted(type_sets))}")
        if len(names) > 1:
            out.append(f"@id {node_id} is declared with different names: {', '.join(sorted(names))}")
    if faq > 1:
        out.append(f"{faq} separate FAQPage items on one page (a page should have one)")
    names = org_names.get("organization", set())
    if len(names) > 1:
        out.append(f"Several organisation entities without @id and with different names: {', '.join(sorted(names))}")
    return out


def all_types(items: list) -> list[str]:
    out: list[str] = []

    def walk(node, depth=0):
        if isinstance(node, dict) and depth < 6:
            out.extend(_types(node))
            for v in node.values():
                walk(v, depth + 1)
        elif isinstance(node, list):
            for v in node[:50]:
                walk(v, depth + 1)

    walk(items)
    return list(dict.fromkeys(out))


TEMPLATES: dict[str, dict] = {
    "Organization": {"@type": "Organization", "name": "", "url": "", "logo": "", "sameAs": [""],
                     "contactPoint": {"@type": "ContactPoint", "telephone": "", "contactType": "customer service"}},
    "LocalBusiness": {"@type": "LocalBusiness", "name": "", "image": "", "url": "", "telephone": "", "priceRange": "",
                      "address": {"@type": "PostalAddress", "streetAddress": "", "addressLocality": "", "addressRegion": "", "postalCode": "", "addressCountry": ""},
                      "geo": {"@type": "GeoCoordinates", "latitude": "", "longitude": ""},
                      "openingHoursSpecification": [{"@type": "OpeningHoursSpecification", "dayOfWeek": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"], "opens": "09:00", "closes": "17:00"}]},
    "Product": {"@type": "Product", "name": "", "image": [""], "description": "", "sku": "", "brand": {"@type": "Brand", "name": ""},
                "offers": {"@type": "Offer", "url": "", "priceCurrency": "USD", "price": "", "availability": "https://schema.org/InStock"}},
    "Article": {"@type": "Article", "headline": "", "image": [""], "datePublished": "", "dateModified": "",
                "author": {"@type": "Person", "name": "", "url": ""}, "publisher": {"@type": "Organization", "name": "", "logo": {"@type": "ImageObject", "url": ""}}},
    "BlogPosting": {"@type": "BlogPosting", "headline": "", "image": [""], "datePublished": "", "dateModified": "",
                    "author": {"@type": "Person", "name": "", "url": ""}, "publisher": {"@type": "Organization", "name": "", "logo": {"@type": "ImageObject", "url": ""}}},
    "BreadcrumbList": {"@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": 1, "name": "Home", "item": ""}, {"@type": "ListItem", "position": 2, "name": "", "item": ""}]},
    "FAQPage": {"@type": "FAQPage", "mainEntity": [{"@type": "Question", "name": "", "acceptedAnswer": {"@type": "Answer", "text": ""}}]},
    "WebSite": {"@type": "WebSite", "name": "", "url": "",
                "potentialAction": {"@type": "SearchAction", "target": {"@type": "EntryPoint", "urlTemplate": "https://example.com/search?q={search_term_string}"}, "query-input": "required name=search_term_string"}},
    "WebPage": {"@type": "WebPage", "name": "", "url": "", "description": "", "isPartOf": {"@type": "WebSite", "name": "", "url": ""}},
    "Service": {"@type": "Service", "name": "", "serviceType": "", "description": "", "provider": {"@type": "Organization", "name": ""}, "areaServed": ""},
    "Person": {"@type": "Person", "name": "", "url": "", "image": "", "jobTitle": "", "worksFor": {"@type": "Organization", "name": ""}, "sameAs": [""]},
    "Event": {"@type": "Event", "name": "", "startDate": "", "endDate": "", "eventStatus": "https://schema.org/EventScheduled",
              "eventAttendanceMode": "https://schema.org/OfflineEventAttendanceMode",
              "location": {"@type": "Place", "name": "", "address": {"@type": "PostalAddress", "streetAddress": "", "addressLocality": "", "postalCode": "", "addressCountry": ""}},
              "description": "", "image": [""], "organizer": {"@type": "Organization", "name": "", "url": ""},
              "offers": {"@type": "Offer", "url": "", "price": "", "priceCurrency": "USD", "availability": "https://schema.org/InStock"}},
}


def _fill(template: Any, values: dict[str, Any]) -> Any:
    if isinstance(template, dict):
        out = {}
        for k, v in template.items():
            if k in values and values[k] not in (None, ""):
                out[k] = values[k]
            else:
                out[k] = _fill(v, values.get(k, {}) if isinstance(values.get(k), dict) else {})
        return out
    return template


def generate_template(schema_type: str, values: dict[str, Any] | None = None) -> dict:
    if schema_type not in TEMPLATES:
        raise KeyError(schema_type)
    doc = {"@context": "https://schema.org"}
    doc.update(_fill(TEMPLATES[schema_type], values or {}))
    return doc


def recommend_types(page: dict) -> list[dict]:
    """Suggest schema types from observable page signals. ``page`` needs url, title, depth, types, text flags."""
    have = set(page.get("types", []))
    recs: list[dict] = []
    url = (page.get("url") or "").lower()
    if page.get("depth") == 0:
        if not have & {"Organization", "LocalBusiness", "Corporation"}:
            recs.append({"type": "Organization", "reason": "Home page without Organization markup"})
        if "WebSite" not in have:
            recs.append({"type": "WebSite", "reason": "Home page without WebSite markup"})
    elif "BreadcrumbList" not in have and (page.get("depth") or 0) >= 1:
        recs.append({"type": "BreadcrumbList", "reason": "Inner page without breadcrumb markup"})
    if any(s in url for s in ("/blog/", "/news/", "/article", "/post")) and not have & {"Article", "BlogPosting", "NewsArticle"}:
        recs.append({"type": "BlogPosting", "reason": "URL looks like an article"})
    if any(s in url for s in ("/product", "/shop/", "/item/")) and "Product" not in have:
        recs.append({"type": "Product", "reason": "URL looks like a product page"})
    if page.get("question_headings", 0) >= 3 and "FAQPage" not in have:
        recs.append({"type": "FAQPage", "reason": f"{page['question_headings']} headings are phrased as questions"})
    if any(s in url for s in ("/contact", "/location", "/store")) and not have & LOCAL_TYPES:
        recs.append({"type": "LocalBusiness", "reason": "Contact/location page without LocalBusiness markup"})
    if any(s in url for s in ("/service",)) and "Service" not in have:
        recs.append({"type": "Service", "reason": "URL looks like a service page"})
    if any(s in url for s in ("/event",)) and "Event" not in have:
        recs.append({"type": "Event", "reason": "URL looks like an event page"})
    return recs
