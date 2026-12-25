"""Directory, listing and marketplace detection for competitor discovery, for any industry.

A directory is recognised by how its page is built, not by the industry it serves:
- claim-your-listing / add-your-business wording (a directory asks businesses to list themselves);
- many outbound links to different company websites, and "Visit website" buttons;
- many internal listing / profile pages (``/biz/...``, ``/listing/...``, ``/profile/...``);
- ratings for many different businesses on one page (structured data or repeated review counts);
- marketplace wording (sold by, third-party sellers, compare quotes from, hire a pro, providers near you);
- a list or search-results title ("Top 10 ...", "Find ... near", "Directory") or a search-results page in structured data.

One signal is never enough: a page is a directory only with enough weight from at least two different kinds of signal, so a real
company's own service menu, product grid, team or location pages, partner logos or dealer locator do not make it a directory.

``KNOWN`` lists widely used directories, marketplaces, review and booking sites across industries. It is data that saves a fetch, not
the rule: an unknown directory is still caught by its structure. It names no city or region and favours no industry.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from ..crawler.urls import registrable_domain

KNOWN_BY_CATEGORY: dict[str, set[str]] = {
    "business directory / reviews": {
        "yelp.com", "yellowpages.com", "yp.com", "bbb.org", "manta.com", "superpages.com", "citysearch.com", "mapquest.com", "foursquare.com",
        "nextdoor.com", "hotfrog.com", "cylex.us.com", "chamberofcommerce.com", "alignable.com", "trustpilot.com", "sitejabber.com", "birdeye.com",
        "crunchbase.com", "zoominfo.com", "dnb.com", "opencorporates.com", "bizapedia.com", "kompass.com", "europages.com", "yell.com",
        "cylex.co.uk", "thomsonlocal.com", "yellowpages.ca", "truelocal.com.au", "justdial.com", "sulekha.com", "brownbook.net", "n49.com",
    },
    "agency / professional-services directory": {
        "clutch.co", "goodfirms.co", "goodfirms.com", "sortlist.com", "sortlist.co.uk", "upcity.com", "designrush.com", "themanifest.com",
        "agencyspotter.com", "digitalagencynetwork.com", "topseos.com", "topdevelopers.co", "techreviewer.co", "agencyvista.com", "expertise.com",
        "50pros.com", "visualobjects.com", "selectedfirms.co",
    },
    "home services / construction": {
        "thumbtack.com", "angi.com", "angieslist.com", "homeadvisor.com", "houzz.com", "porch.com", "bark.com", "buildzoom.com", "networx.com",
        "checkatrade.com", "ratedpeople.com", "mybuilder.com", "trustatrader.com", "hipages.com.au", "homestars.com", "fixr.com", "modernize.com",
    },
    "healthcare": {
        "healthgrades.com", "zocdoc.com", "vitals.com", "ratemds.com", "doctor.com", "sharecare.com", "wellness.com", "castleconnolly.com",
        "practo.com", "doctolib.fr", "doctoralia.com", "psychologytoday.com", "findatopdoc.com", "md.com",
    },
    "legal": {
        "avvo.com", "justia.com", "findlaw.com", "lawyers.com", "martindale.com", "superlawyers.com", "nolo.com", "legalmatch.com", "lawinfo.com",
        "bestlawyers.com", "upcounsel.com",
    },
    "travel / hospitality / food": {
        "tripadvisor.com", "booking.com", "expedia.com", "hotels.com", "kayak.com", "trivago.com", "agoda.com", "airbnb.com", "vrbo.com",
        "opentable.com", "zomato.com", "viator.com", "getyourguide.com", "priceline.com", "hostelworld.com", "orbitz.com", "travelocity.com",
        "skyscanner.net", "grubhub.com", "doordash.com", "ubereats.com", "seamless.com", "deliveroo.co.uk", "just-eat.co.uk", "menupages.com",
        "allmenus.com", "theknot.com", "weddingwire.com", "eventbrite.com",
    },
    "software reviews / marketplaces": {
        "g2.com", "capterra.com", "getapp.com", "softwareadvice.com", "trustradius.com", "producthunt.com", "alternativeto.net", "saasworthy.com",
        "sourceforge.net", "softwaresuggest.com", "crozdesk.com", "financesonline.com",
    },
    "e-commerce / B2B marketplace": {
        "amazon.com", "ebay.com", "etsy.com", "aliexpress.com", "alibaba.com", "rakuten.com", "mercadolibre.com", "flipkart.com", "indiamart.com",
        "tradeindia.com", "made-in-china.com", "thomasnet.com", "globalsources.com",
    },
    "freelance / jobs": {
        "fiverr.com", "upwork.com", "freelancer.com", "99designs.com", "peopleperhour.com", "toptal.com", "indeed.com", "glassdoor.com",
        "ziprecruiter.com", "monster.com", "simplyhired.com", "builtin.com", "dribbble.com", "behance.net",
    },
    "real estate / automotive": {
        "zillow.com", "realtor.com", "trulia.com", "redfin.com", "rightmove.co.uk", "zoopla.co.uk", "apartments.com", "loopnet.com",
        "cars.com", "autotrader.com", "cargurus.com", "edmunds.com", "kbb.com",
    },
    "social / publisher / website platform": {
        "linkedin.com", "facebook.com", "instagram.com", "x.com", "twitter.com", "youtube.com", "tiktok.com", "pinterest.com", "reddit.com",
        "quora.com", "medium.com", "wikipedia.org", "google.com", "apple.com", "bing.com", "yahoo.com", "inc.com", "forbes.com",
        "entrepreneur.com", "businessinsider.com", "mirrorreview.com", "hubspot.com", "semrush.com", "wix.com", "squarespace.com", "shopify.com",
        "wordpress.com", "godaddy.com",
    },
}
KNOWN: set[str] = set().union(*KNOWN_BY_CATEGORY.values())
# brands that run the same directory / marketplace under many country domains (amazon.co.uk, tripadvisor.ca, yelp.de ...)
KNOWN_BRANDS = {"amazon", "ebay", "etsy", "tripadvisor", "yelp", "yellowpages", "expedia", "indeed", "trustpilot", "aliexpress", "glassdoor",
                "booking", "doctolib", "doctoralia", "practo", "justdial", "mercadolibre", "rakuten", "agoda", "trivago", "kayak"}
SOCIAL = {"facebook.com", "instagram.com", "linkedin.com", "x.com", "twitter.com", "youtube.com", "tiktok.com", "pinterest.com", "google.com",
          "apple.com", "wa.me", "whatsapp.com", "t.me", "youtu.be", "goo.gl", "bit.ly", "vimeo.com", "maps.app.goo.gl"}


def category(domain: str) -> str | None:
    """The kind of known directory / marketplace a registrable domain is, else None."""
    d = (domain or "").lower().removeprefix("www.")
    for cat, doms in KNOWN_BY_CATEGORY.items():
        if d in doms:
            return cat
    if d.split(".")[0] in KNOWN_BRANDS and "." in d:
        return "known directory / marketplace (country domain)"
    return None


def is_known(domain: str) -> bool:
    return category(domain) is not None


# ------------------------------------------------------------------------------------------------ page structure
LIST_TITLE = re.compile(
    r"\b(top|best)\s+\d+\b|\b\d+\s+(best|top|leading)\b|\blist of\b|\bdirectory\b|\brankings?\b|\breviews?\s+of\b|"
    r"\bcompare\s+(the\s+)?(best|top)\b|\b(find|browse|search)\s+(the\s+)?(best\s+|top\s+|local\s+)?[a-z]+(\s[a-z]+)?\s+(in|near)\b|"
    r"\b(top|best|leading)\s+(?:[a-z&-]+\s+){0,3}[a-z]+s\s+(in|near)\b", re.I)  # "Top <plural> in <place>": any industry
LIST_PATH = re.compile(r"/(directory|directories|list|lists|rankings?|listing|listings|biz)(/|$)|/(top|best)-", re.I)
CLAIM = re.compile(
    r"\bclaim\s+(this|your)\s+(business|listing|profile|page|practice|company)\b|\badd\s+(your|a)\s+(business|listing|company|practice)\b|"
    r"\blist\s+your\s+(business|company|practice|property|product|app|services?|venue|restaurant|hotel)\b|\bget\s+listed\b|"
    r"\bis\s+this\s+your\s+(business|company|practice|listing)\b|\bunclaimed\b|\bsuggest\s+an\s+edit\b|\bupdate\s+this\s+listing\b|"
    r"\bbusiness\s+owners?\s*[?:]\s*(log\s*in|claim|sign\s*up)", re.I)
MARKETPLACE = re.compile(
    r"\bsold\s+by\b|\bships\s+from\b|\bthird[- ]party\s+sellers?\b|\bbecome\s+a\s+(seller|vendor|partner\s+pro)\b|\bsell\s+on\s+[a-z]+\b|"
    r"\bseller\s+(ratings?|profile|information)\b|\bcompare\s+(quotes|prices|offers|rates)\s+from\b|\bget\s+(matched|free\s+quotes)\s+(with|from)\b|"
    r"\brequest\s+quotes\s+from\b|\bhire\s+(an?\s+)?((top|local|top[- ]rated|trusted|vetted)\s+)*(pro|pros|professionals?|experts?|freelancers?)\b|"
    r"\btop[- ]rated\s+(pros|professionals|providers|freelancers)\b|\bproviders\s+near\s+you\b|\bbook\s+(online\s+)?with\s+(top|local)\b|"
    r"\bfind\s+(a|the\s+best|top|local)\s+(?!location|office|store|branch|clinic|dealer|distributor|retailer|reseller|stockist|showroom)"
    r"[a-z]+(\s[a-z]+)?\s+near\s+(you|me)\b", re.I)
VISIT_SITE = re.compile(r"^\s*(visit|view|go\s+to|open)\s+(the\s+)?(web\s*site|site|homepage)\b|^\s*website\s*$", re.I)
REVIEW_COUNT = re.compile(r"\b\d[\d,]*\s+(reviews|ratings)\b", re.I)
# generic listing words only: a company's own team, location, product, doctor or attorney pages never count
PROFILE_PATH = re.compile(r"^/(biz|profile|profiles|listing|listings|company|companies|provider|providers|vendor|vendors|business|businesses|"
                          r"member|members|pro|pros|directory|place|places|firm|firms|agency|agencies)/([^/?#]+)", re.I)
OWN_PAGE_SLUGS = {"about", "about-us", "team", "our-team", "careers", "jobs", "contact", "contact-us", "press", "news", "history", "leadership",
                  "partners", "locations", "blog", "mission", "values", "culture", "investors", "faq", "privacy", "terms", "sustainability"}
RATED_TYPES = re.compile(r"(Business|Organization|Service|Physician|Dentist|Attorney|Clinic|Hotel|Restaurant|Store|Agency|Contractor|"
                         r"Lodging|SoftwareApplication|Place)$")
MIN_WEIGHT = 5


def _host(url: str) -> str:
    return registrable_domain(urlsplit(url or "").hostname or "")


def _items(jsonld: list) -> list[dict]:
    out, stack = [], list(jsonld or [])
    while stack:
        x = stack.pop()
        if isinstance(x, list):
            stack.extend(x)
        elif isinstance(x, dict):
            out.append(x)
            for k in ("@graph", "itemListElement", "item", "mainEntity"):
                if isinstance(x.get(k), list | dict):
                    stack.append(x[k])
    return out


def _types(x: dict) -> list[str]:
    t = x.get("@type")
    return [str(i) for i in (t if isinstance(t, list) else [t]) if i]


def signals(page: dict, domain: str) -> list[dict]:
    """The directory signals one fetched page shows: [{signal, weight, detail}]."""
    own = (domain or "").lower()
    links = [lk for lk in page.get("links") or [] if isinstance(lk, dict)]
    text = " ".join([page.get("title") or "", page.get("meta_description") or "",
                     " ".join((h.get("text") if isinstance(h, dict) else str(h)) or "" for h in page.get("headings") or []),
                     " ".join(lk.get("anchor") or "" for lk in links), (page.get("text") or "")[:40000]])
    out: list[dict] = []

    claims = sorted({m.group(0).lower() for m in CLAIM.finditer(text)})
    if claims:
        out.append({"signal": "claim_listing", "weight": 3, "detail": "asks businesses to list or claim themselves: " + ", ".join(claims[:3])})

    external = {}
    for lk in links:
        d = _host(lk.get("url") or "")
        if d and d != own and d not in SOCIAL and not is_known(d) and (lk.get("anchor") or "").strip():
            external.setdefault(d, lk.get("anchor"))
    if len(external) >= 12:
        out.append({"signal": "outbound_companies", "weight": 3 if len(external) >= 25 else 2,
                    "detail": f"links out to {len(external)} different websites (e.g. {', '.join(sorted(external)[:4])})"})
    visits = sum(bool(VISIT_SITE.search(lk.get("anchor") or "")) for lk in links)
    if visits >= 4:
        out.append({"signal": "visit_website_buttons", "weight": 2, "detail": f"{visits} “Visit website” links"})

    profiles = set()
    for lk in links:
        u = urlsplit(lk.get("url") or "")
        if (not u.hostname or _host(lk["url"]) == own):
            m = PROFILE_PATH.match(u.path or "")
            if m and m.group(2).lower() not in OWN_PAGE_SLUGS:
                profiles.add(m.group(0).lower())
    if len(profiles) >= 10:
        out.append({"signal": "listing_profiles", "weight": 2, "detail": f"{len(profiles)} listing / profile pages (e.g. {sorted(profiles)[0]})"})

    items = _items(page.get("jsonld") or [])
    rated = {str(x.get("name") or x.get("url") or id(x)).strip().lower() for x in items
             if (x.get("aggregateRating") or x.get("review")) and any(RATED_TYPES.search(t) for t in _types(x))}
    listed_sites = {_host(str(x.get("url") or "")) for x in items if any(RATED_TYPES.search(t) for t in _types(x)) and x.get("url")} - {own, ""}
    if len(rated) >= 4:
        out.append({"signal": "multi_business_ratings", "weight": 3, "detail": f"ratings for {len(rated)} different businesses in structured data"})
    elif len(listed_sites) >= 4:
        out.append({"signal": "multi_business_ratings", "weight": 3, "detail": f"structured data lists {len(listed_sites)} businesses on other websites"})
    else:
        counts = len(REVIEW_COUNT.findall(text))
        if counts >= 6:
            out.append({"signal": "repeated_review_counts", "weight": 2, "detail": f"{counts} separate review counts on one page"})

    market = sorted({m.group(0).lower() for m in MARKETPLACE.finditer(text)})
    if market:
        out.append({"signal": "marketplace", "weight": 3 if len(market) >= 3 else 2, "detail": "marketplace wording: " + ", ".join(market[:3])})

    head = " ".join([page.get("title") or ""] + [(h.get("text") if isinstance(h, dict) else str(h)) or "" for h in (page.get("headings") or [])[:3]])
    lt = LIST_TITLE.search(head)
    if lt or LIST_PATH.search(urlsplit(page.get("final_url") or "").path or ""):
        out.append({"signal": "list_title", "weight": 2, "detail": f"list or search-results title (“{lt.group(0)}”)" if lt else "list / directory URL"})
    if any("SearchResultsPage" in _types(x) for x in items):
        out.append({"signal": "search_results_page", "weight": 2, "detail": "structured data marks it as a search-results page"})
    return out


GROUP = {"claim_listing": "claim", "outbound_companies": "outbound", "visit_website_buttons": "outbound", "listing_profiles": "profiles",
         "multi_business_ratings": "ratings", "repeated_review_counts": "ratings", "marketplace": "marketplace", "list_title": "list",
         "search_results_page": "list"}


def assess(page: dict | None, domain: str, url: str | None = None) -> dict:
    """{is_directory, weight, kinds, signals, reason, category} for a domain and (optionally) one of its fetched pages. Known directories
    are recognised by domain; any other site only by its page structure: weight >= 5 from at least two kinds of signal."""
    cat = category(domain)
    if cat:
        return {"is_directory": True, "weight": None, "kinds": [], "signals": [], "category": cat, "method": "known",
                "reason": f"{domain} is a known {cat} site."}
    sig = signals(dict(page or {}, final_url=(page or {}).get("final_url") or url), domain) if page else []
    kinds = sorted({GROUP[s["signal"]] for s in sig})
    weight = sum(s["weight"] for s in sig)
    is_dir = weight >= MIN_WEIGHT and len(kinds) >= 2
    return {"is_directory": is_dir, "weight": weight, "kinds": kinds, "signals": sig, "category": "directory / listing (page structure)" if is_dir else None,
            "method": "structure", "reason": ("Directory or listing site: " + "; ".join(s["detail"] for s in sig) + ".") if is_dir else None}


__all__ = ["KNOWN", "KNOWN_BY_CATEGORY", "LIST_PATH", "LIST_TITLE", "assess", "category", "is_known", "signals"]
