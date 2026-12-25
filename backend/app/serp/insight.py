"""Judgement layer of the SERP analysis: result classification, search intent, QRM's estimated difficulty, SERP features,
topic-level content gaps, schema review and evidence-based recommendations.

Everything here is rule-based and explainable: each output carries the evidence it was derived from. Nothing is invented:
search volume, backlinks and domain authority are never estimated (no free source exists), and a value that cannot be
measured is reported as unavailable instead of 0.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from statistics import median
from urllib.parse import urlsplit

from ..crawler.urls import registrable_domain
from ..keywords.research import INTENT_SIGNALS
from ..text import content_tokens, is_question, stem

NOT_AVAILABLE = "Not available"

# --------------------------------------------------------------------------------------------------- vocabularies
LOCAL_PHRASES = ("near me", "nearby", "in my area", "open now", "closest", "directions")
US_STATES = ("alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware", "florida", "georgia", "hawaii",
             "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine", "maryland", "massachusetts", "michigan",
             "minnesota", "mississippi", "missouri", "montana", "nebraska", "nevada", "new hampshire", "new jersey", "new mexico", "new york",
             "north carolina", "north dakota", "ohio", "oklahoma", "oregon", "pennsylvania", "rhode island", "south carolina", "south dakota",
             "tennessee", "texas", "utah", "vermont", "virginia", "washington", "west virginia", "wisconsin", "wyoming")
CITIES = ("chicago", "houston", "phoenix", "philadelphia", "san antonio", "san diego", "dallas", "austin", "jacksonville", "fort worth",
          "columbus", "charlotte", "indianapolis", "san francisco", "seattle", "denver", "nashville", "oklahoma city", "boston", "el paso",
          "portland", "las vegas", "detroit", "memphis", "louisville", "baltimore", "milwaukee", "albuquerque", "tucson", "fresno",
          "sacramento", "kansas city", "atlanta", "miami", "raleigh", "omaha", "minneapolis", "tulsa", "cleveland", "tampa", "orlando",
          "pittsburgh", "cincinnati", "st louis", "new orleans", "salt lake city", "naperville", "schaumburg", "evanston", "oak brook",
          "los angeles", "new york city", "nyc", "brooklyn", "toronto", "vancouver", "london", "manchester", "sydney", "melbourne", "dubai",
          "karachi", "lahore", "islamabad", "mumbai", "delhi", "bangalore", "singapore")
SERVICE_TERMS = ("service", "services", "agency", "agencies", "company", "companies", "management", "consultant", "consultants", "consulting",
                 "firm", "firms", "specialist", "specialists", "expert", "experts", "provider", "providers", "contractor", "contractors",
                 "marketing", "solutions", "repair", "installation", "cleaning", "lawyer", "attorney", "dentist", "plumber")
INVESTIGATION_TERMS = ("best", "top", "review", "reviews", "vs", "versus", "compare", "comparison", "alternative", "alternatives", "rated",
                       "pros and cons", "worth it", "ranking", "rankings")
DIRECTORY_DOMAINS = {
    "clutch.co", "upcity.com", "designrush.com", "expertise.com", "goodfirms.co", "sortlist.com", "themanifest.com", "bbb.org", "yelp.com",
    "thumbtack.com", "angi.com", "angieslist.com", "yellowpages.com", "g2.com", "capterra.com", "agencyspotter.com", "builtin.com",
    "linkedin.com", "facebook.com", "instagram.com", "indeed.com", "glassdoor.com", "crunchbase.com", "mapquest.com",
    "manta.com", "superpages.com", "trustpilot.com", "agencyvista.com", "digitalagencynetwork.com", "topseos.com", "semrush.com",
    "reddit.com", "quora.com", "tripadvisor.com", "houzz.com", "homeadvisor.com", "bark.com", "fiverr.com", "upwork.com", "sitejabber.com",
}
REFERENCE_DOMAINS = {"wikipedia.org", "youtube.com", "medium.com", "forbes.com", "investopedia.com", "hubspot.com", "britannica.com"}
AUTHORITY_DOMAINS = DIRECTORY_DOMAINS | REFERENCE_DOMAINS | {
    "amazon.com", "google.com", "microsoft.com", "apple.com", "nytimes.com", "bbc.com", "bbc.co.uk", "cnn.com", "theguardian.com",
    "github.com", "stackoverflow.com", "imdb.com", "ebay.com", "walmart.com", "etsy.com", "healthline.com", "webmd.com", "mayoclinic.org",
    "nih.gov", "shopify.com", "wordstream.com", "neilpatel.com", "moz.com", "searchengineland.com", "ahrefs.com",
}
ARTICLE_PATH = re.compile(r"/(blog|blogs|news|insights|articles?|resources|guides?|learn|knowledge|academy|wiki|posts?|how-to|what-is|tips)(/|-|$)", re.I)
TRANSACTION_PATH = re.compile(r"/(pricing|prices|plans|buy|shop|store|product|products|cart|checkout|order|quote|get-a-quote|free-quote)(/|-|$)", re.I)
ARTICLE_TITLE = re.compile(r"^(how|what|why|when|where|which|who|is|are|can|do|does|should)\b|\b(guide|tutorial|tips|explained|definition|meaning|examples?|checklist|ideas)\b", re.I)
# Plural provider nouns mark a list of businesses ("Top Web Design Companies in Chicago"); "Services in Chicago" is one business's page.
PROVIDER_NOUNS = r"(agencies|companies|firms|consultants|experts|providers|partners|designers|developers|marketers|contractors|specialists)"
LIST_TITLE = re.compile(r"\b(top|best)\s+\d+\s+(?:[\w&-]+\s+){0,3}(" + PROVIDER_NOUNS[1:-1] + r"|services|tools|options|picks|platforms|software)\b"
                        r"|\b\d+\s+(best|top)\b(?!\s+(tips|ways|ideas|reasons|steps|questions|mistakes|tricks|strategies|tactics))|\blist of\b|\b" + PROVIDER_NOUNS + r"\s+(in|near|to know)\b"
                        r"|^\d+\s+(?:[\w,&-]+\s+){0,5}" + PROVIDER_NOUNS + r"\b", re.I)
CTA_TEXT = re.compile(r"\b(contact|call|quote|get started|book|schedule|request|consult\w*|talk to|speak|let'?s talk|hire|enquir\w*|inquir\w*|free audit|"
                      r"free consultation|get a proposal|sign up|start now)\b", re.I)
TRUST_PATTERNS = {
    "testimonials or reviews": re.compile(r"\b(testimonials?|client reviews?|customer reviews?|what (our )?clients say|(clutch|google|yelp|trustpilot|g2) reviews?|"
                                          r"reviews? on (clutch|google|yelp|trustpilot)|\d(\.\d)?\s*(out of 5|stars?|★))", re.I),
    "case studies or results": re.compile(r"\b(case stud(y|ies)|success stor(y|ies)|client results|portfolio)\b", re.I),
    "certifications or partner badges": re.compile(r"\b(certified|certification|google partner|premier partner|meta business partner|microsoft advertising partner|accredited)\b", re.I),
    "awards": re.compile(r"\b(award[- ]winning|awards?)\b", re.I),
    "experience or track record": re.compile(r"\b(\d+\+?\s+years|years of (experience|\w+ing)|since (19|20)\d\d|founded in (19|20)\d\d)\b", re.I),
    "named team or people": re.compile(r"\b(meet (the|our) team|our team|founder|ceo)\b", re.I),
}
FAQ_HEAD = re.compile(r"\b(faq|faqs|frequently asked|questions)\b", re.I)
BOILERPLATE_HEAD = re.compile(
    r"^(contact( us)?|get in touch|subscribe|newsletter|follow us|recent posts|related (posts|articles)|categories|tags|share( this)?|leave a "
    r"(reply|comment)|comments?|menu|search|footer|navigation|quick links|useful links|resources|sitemap|privacy|terms|cookies?|blog|"
    r"latest news|our (clients|partners|locations|offices)|locations|careers|about( us)?|let'?s talk|ready to .*|get started.*|request .*"
    r"|schedule .*|call (us|now).*|free .*(audit|consultation|quote|proposal)|thank you.*|we'?re hiring.*|testimonials?|what (our )?clients say.*"
    r"|reviews?|awards?|case stud(y|ies)|our work|portfolio|meet (the|our) team|(our )?team|faqs?|frequently asked questions"
    r"|.*\binsights|.*\b(latest|recent) (posts|articles|news)|from (the|our) blog|key takeaways?|summary|conclusion|in conclusion|final thoughts"
    r"|table of contents|contents|tl;?dr|share this (post|article)|about the author|written by.*)$", re.I)
GENERIC_STEMS = {stem(w) for w in ("our", "we", "your", "you", "us", "service", "services", "company", "agency", "best", "top", "get", "help",
                                    "need", "learn", "more", "today", "why", "how", "what", "choose", "work", "works", "with", "can", "will",
                                    "make", "new", "one", "find", "start", "here", "about", "also", "provide", "offer", "trusted", "expert",
                                    "experts", "leading", "professional", "team", "business", "businesses", "solution", "solutions", "run",
                                    "running", "getting", "doing", "really", "actually", "finally", "stop")}
# Words that describe the kind of provider, not the service itself: "Chicago PPC Agency" names the service of "chicago ppc management".
MODIFIER_STEMS = {stem(w) for w in ("service", "services", "agency", "agencies", "company", "companies", "management", "firm", "firms",
                                     "provider", "providers", "consultant", "consultants", "consulting", "expert", "experts", "specialist",
                                     "specialists", "solutions", "near", "me", "best", "top")}
INTENT_LABEL = {"informational": "Informational", "commercial": "Commercial investigation", "transactional": "Transactional",
                "navigational": "Navigational", "local": "Local service", "unclear": "Unclear"}
CATEGORY_LABEL = {"own": "Your website", "direct_competitor": "Direct competitor", "relevant_service_page": "Relevant service page",
                  "informational_article": "Informational article", "directory_listing": "Directory or listing",
                  "irrelevant": "Irrelevant or weakly related"}


def location_terms(keyword: str, places: tuple[str, ...] = ()) -> list[str]:
    """Location words in the keyword: "near me" phrases, the project's own places (from its market and Business Profile) and a
    general list of large cities and US states."""
    kw = " ".join(re.findall(r"[a-z0-9]+", keyword.lower()))
    extra = tuple(" ".join(re.findall(r"[a-z0-9]+", p.lower())) for p in places if p)
    return list(dict.fromkeys(p for p in LOCAL_PHRASES + extra + CITIES + US_STATES if p and f" {p} " in f" {kw} "))


# Spelled-out forms of abbreviations: a heading that only restates the keyword ("Pay Per Click Management" for "ppc management") is not a gap.
SYNONYMS = {"ppc": "pay per click paid search", "seo": "search engine optimization optimisation", "sem": "search engine marketing",
            "smm": "social media marketing", "cro": "conversion rate optimization optimisation", "ppc management": "paid search management",
            "facebook": "meta instagram social media", "meta": "facebook instagram social media"}
# Other services agencies list on service pages. A shared heading about one of these is a different offer, not a gap for this keyword.
OTHER_SERVICES = {"SEO": "search engine optimization optimisation seo local", "Web design": "web website design development developer wordpress",
                  "Social media": "social media marketing management", "Email marketing": "email marketing newsletter",
                  "Content marketing": "content marketing writing copywriting", "Branding": "branding brand identity logo",
                  "PPC / paid search": "ppc pay per click paid search management", "Video production": "video production"}
# The words that name each service; a keyword (or its synonyms) using one of them is about that service, so it is not "another" service.
OTHER_SERVICE_NAMES = {"SEO": "seo", "Web design": "web website design", "Social media": "social media", "Email marketing": "email newsletter",
                       "Content marketing": "content copywriting", "Branding": "branding brand logo", "PPC / paid search": "ppc pay per click",
                       "Video production": "video"}


def keyword_parts(keyword: str, places: tuple[str, ...] = ()) -> dict:
    """Core topic stems (without location words), their spelled-out synonyms and the location words, used for every relevance test."""
    locs = location_terms(keyword, places)
    loc_stems = {stem(t) for loc in locs for t in re.findall(r"[a-z0-9]+", loc)}
    stems = [stem(t) for t in content_tokens(keyword)]
    core = [s for s in dict.fromkeys(stems) if s not in loc_stems and s not in {stem(p) for p in ("near", "me")}]
    low = " ".join(re.findall(r"[a-z0-9]+", keyword.lower()))
    syn = {stem(t) for k, v in SYNONYMS.items() if f" {k} " in f" {low} " for t in content_tokens(v)}
    return {"core": core, "locations": locs, "location_stems": sorted(loc_stems), "synonym_stems": sorted(syn - set(core))}


def _stems(text: str | None) -> set[str]:
    return {stem(t) for t in content_tokens(text or "")}


def relevance(parts: dict, *texts: str | None) -> float | None:
    """Share of the keyword's service words found in the texts (provider nouns ignored, spelled-out synonyms accepted)."""
    core = parts["core"]
    if not core:
        return None
    words = [s for s in core if s not in MODIFIER_STEMS] or list(core)
    return round(1 - len(missing_topic_words(parts, " ".join(t or "" for t in texts))) / len(words), 2)


def missing_topic_words(parts: dict, text: str | None) -> list[str]:
    """Core topic words absent from ``text``. Provider nouns (agency, company, services...) are ignored when the keyword has other words,
    and an abbreviation counts as present when its spelled-out form is ("pay per click" for "ppc")."""
    have = _stems(text)
    words = [s for s in parts["core"] if s not in MODIFIER_STEMS] or list(parts["core"])
    out = []
    for s in words:
        alt = {stem(t) for k, v in SYNONYMS.items() if stem(k) == s for t in content_tokens(v)}
        prefixed = len(s) >= 3 and any(h.startswith(s) for h in have)  # "website" names "web"
        if s not in have and not prefixed and not (alt and len(alt & have) >= 2):
            out.append(s)
    return out


def location_match(parts: dict, *texts: str | None) -> bool | None:
    if not parts["locations"]:
        return None
    low = " ".join(t or "" for t in texts).lower()
    return any(loc in low for loc in parts["locations"] if loc not in LOCAL_PHRASES) or any(p in low for p in parts["locations"] if p in LOCAL_PHRASES)


def domain_of(url: str) -> str:
    return registrable_domain(urlsplit(url).hostname or "")


def is_own(url: str, site_domain: str | None) -> bool:
    return bool(site_domain) and domain_of(url) == site_domain


# --------------------------------------------------------------------------------------------------- page type and classification
def page_type(url: str, title: str | None, page: dict | None = None) -> tuple[str, str]:
    """(type, reason). Types: homepage, article, directory, transactional, service, other."""
    parts = urlsplit(url)
    path, dom = parts.path or "/", domain_of(url)
    schema = set((page or {}).get("schema_types") or [])
    if title and LIST_TITLE.search(title):
        return "directory", f"the title is a ranked list ('{LIST_TITLE.search(title).group(0)}')"
    if re.search(r"/[\w-]*(directory|directories|listings?)(/|$)", path, re.I):
        return "directory", "the URL path marks it as a directory or listing"
    if dom in DIRECTORY_DOMAINS and dom not in ("reddit.com", "quora.com") and (ARTICLE_PATH.search(path) or (title and ARTICLE_TITLE.search(title))):
        return "article", f"an editorial guide on {dom} (the URL or title marks it as an article, not a listing)"
    if dom in DIRECTORY_DOMAINS:
        return "directory", f"{dom} is a directory, review or social platform"
    if path in ("", "/"):
        return "homepage", "the URL is the site's homepage"
    if dom in REFERENCE_DOMAINS:
        return "article", f"{dom} publishes reference or editorial content"
    if ARTICLE_PATH.search(path):
        return "article", "the URL path marks it as a blog post or guide"
    if title and ARTICLE_TITLE.search(title):
        return "article", "the title reads like a guide or question"
    if TRANSACTION_PATH.search(path):
        return "transactional", "the URL is a pricing, product or quote page"
    words = set(re.findall(r"[a-z]+", (path + " " + (title or "")).lower()))
    if words & (set(SERVICE_TERMS) | {"ppc", "seo", "ads", "agency"}) or schema & {"Service", "ProfessionalService", "LocalBusiness"}:
        return "service", "the URL or title names a service"
    if schema & {"BlogPosting", "NewsArticle"}:
        return "article", "BlogPosting or NewsArticle markup"
    if "Article" in schema and (page or {}).get("cta_count", 0) < 2:  # WordPress SEO plugins add Article to ordinary pages too
        return "article", "Article markup, no service signal in the URL or title and few calls to action"
    if (page or {}).get("cta_count"):
        return "service", "the page has calls to action"
    return "other", "no clear page-type signal"


def classify(rows: list[dict], parts: dict, intent_id: str | None, site_domain: str | None, market: dict | None = None) -> dict:
    """Assign each result a category and decide whether it counts in competitor metrics. Mutates ``rows``.

    ``market`` (optional: {places, region, region_name, country, country_name, lang}) is the project's target SEO market. With it,
    a result from another country (country-code domain, country name or script) is irrelevant, and for a keyword without a
    location the market's places decide local relevance. Without it the classification is unchanged."""
    from . import relevance as rel_mod

    ctx = rel_mod.context("", places=market.get("places") or (), region=market.get("region"), region_name=market.get("region_name"),
                          country=market.get("country"), country_name=market.get("country_name"), lang=market.get("lang")) if market else None
    market_parts = {**parts, "locations": list(ctx["places"])} if ctx and ctx["places"] and not parts["locations"] else None
    for r in rows:
        page = r.get("_page") or {}
        ptype, why = page_type(r["url"], r.get("title"), page)
        rel = relevance(parts, r.get("title"), r.get("snippet"), r.get("h1"))
        if page.get("status") == 200:
            rel_page = relevance(parts, r.get("title"), r.get("h1"), " ".join(h["text"] for h in page.get("headings", [])[:30]))
            rel = max(rel or 0, rel_page or 0) if rel is not None else rel_page
        loc = location_match(market_parts or parts, r.get("title"), r.get("snippet"), page.get("text", "")[:4000] if page else "")
        foreign = rel_mod.location(r["url"], f"{r.get('title') or ''} . {r.get('snippet') or ''}", ctx) if ctx else None
        r.update(page_type=ptype, page_type_reason=why, relevance=rel, location_match=loc,
                 **({"location_basis": "the project's target market"} if market_parts else {}))
        if is_own(r["url"], site_domain):
            cat, reason = "own", "same registrable domain as the selected website"
        elif foreign and foreign["status"] == "foreign":
            cat, reason = "irrelevant", f"outside the project's target market: {foreign['reason']}"
        elif ptype == "directory":
            cat, reason = "directory_listing", why
        elif ptype == "article":
            cat, reason = "informational_article", why
        elif rel is not None and rel < 0.34:
            cat, reason = "irrelevant", f"only {int((rel or 0) * 100)}% of the keyword's topic words appear in its title, snippet or H1"
        elif ptype in ("service", "homepage", "transactional") and (rel is None or rel >= 0.67) and loc is not False:
            cat, reason = "direct_competitor", ("a business page targeting this topic" + (" and location" if loc else ""))
        elif ptype in ("service", "homepage", "transactional", "other"):
            cat = "relevant_service_page"
            reason = "a business page on a related topic" + (" but for another location (or no location mentioned)" if loc is False else "")
        else:
            cat, reason = "irrelevant", why
        r["category"], r["category_label"], r["category_reason"] = cat, CATEGORY_LABEL[cat], reason
    wanted = {"direct_competitor", "relevant_service_page"} | ({"informational_article"} if intent_id in ("informational", "unclear") else set())
    fetched = [r for r in rows if r["category"] in wanted and r.get("fetched")]
    widened = False
    if len(fetched) < 2 and intent_id not in ("informational", "unclear"):
        wanted |= {"informational_article"}
        widened = True
    for r in rows:
        if r["category"] == "own":
            inc, why = False, "your own page: never counted as a competitor"
        elif r["category"] not in wanted:
            inc, why = False, f"{CATEGORY_LABEL[r['category']].lower()}: not a page competing for this intent"
        elif not r.get("fetched"):
            inc, why = False, "the page could not be fetched; it is not treated as an empty page"
        else:
            inc, why = True, "fetched " + CATEGORY_LABEL[r["category"]].lower() + (" (articles added because fewer than 2 service pages could be fetched)"
                                                                                    if widened and r["category"] == "informational_article" else "")
        r["included"], r["inclusion_reason"] = inc, why
    counts = Counter(r["category"] for r in rows)
    return {"counts": {CATEGORY_LABEL[k]: counts.get(k, 0) for k in CATEGORY_LABEL}, "included": sum(1 for r in rows if r["included"]),
            "widened_to_articles": widened}


# --------------------------------------------------------------------------------------------------- intent
def intent(keyword: str, rows: list[dict], parts: dict) -> dict:
    """Search intent from four signal groups: keyword wording, result titles/snippets, result page types and SERP patterns."""
    score: Counter = Counter()
    evidence: list[dict] = []

    def add(intent_id: str, weight: float, source: str, signal: str) -> None:
        score[intent_id] += weight
        evidence.append({"supports": intent_id, "supports_label": INTENT_LABEL[intent_id], "source": source, "signal": signal, "weight": round(weight, 2)})

    kw = " " + " ".join(re.findall(r"[a-z0-9]+", keyword.lower())) + " "
    found = lambda words: [w for w in words if f" {w} " in kw]  # noqa: E731
    if hits := found(INTENT_SIGNALS["transactional"]):
        add("transactional", 2.0 * min(len(hits), 2), "keyword wording", "buying words: " + ", ".join(hits))
    if hits := found(INVESTIGATION_TERMS):
        add("commercial", 2.0 * min(len(hits), 2), "keyword wording", "comparison words: " + ", ".join(hits))
    service_hits = found(SERVICE_TERMS)
    if service_hits:
        add("commercial", 1.0, "keyword wording", "service words: " + ", ".join(service_hits))
    if hits := found(INTENT_SIGNALS["navigational"]):
        add("navigational", 2.0, "keyword wording", "navigation words: " + ", ".join(hits))
    info = found(tuple(w for w in INTENT_SIGNALS["informational"] if w not in ("is", "are", "can", "does", "should")))
    if info:
        add("informational", 2.0 * min(len(info), 2), "keyword wording", "question or learning words: " + ", ".join(info))
    if parts["locations"]:
        near = [p for p in parts["locations"] if p in LOCAL_PHRASES]
        add("local", 3.0 if near else 2.0, "keyword wording", "location: " + ", ".join(parts["locations"]))
        if service_hits:
            add("local", 1.0, "keyword wording", "a service combined with a location")
    others = [r for r in rows if r.get("category") != "own"][:10]
    n = len(others)
    if n:
        types = Counter(r.get("page_type") for r in others)
        if types["article"]:
            add("informational", 0.5 * types["article"], "result page types", f"{types['article']} of {n} results are articles or guides")
        if types["directory"]:
            add("commercial", 0.5 * types["directory"], "result page types", f"{types['directory']} of {n} results are directories or ranked lists")
        biz = types["service"] + types["homepage"]
        if biz:
            add("commercial", 0.3 * biz, "result page types", f"{biz} of {n} results are business service pages or homepages")
        if types["transactional"]:
            add("transactional", 0.6 * types["transactional"], "result page types", f"{types['transactional']} of {n} results are pricing, product or quote pages")
        if parts["locations"]:
            local_biz = sum(1 for r in others if r.get("page_type") in ("service", "homepage") and r.get("location_match"))
            if local_biz:
                add("local", 0.4 * local_biz, "result page types", f"{local_biz} business page(s) mention the location")
        texts = [f"{r.get('title') or ''} {r.get('snippet') or ''}".lower() for r in others]
        patterns = (("informational", r"\b(how|what|why|guide|tips|explained)\b", "question or guide wording"),
                    ("commercial", r"\b(best|top|review|reviews|compare|vs)\b", "best/top/review wording"),
                    ("transactional", r"\b(price|prices|pricing|cost|buy|quote|free consultation)\b", "price/quote wording"))
        for iid, rx, label in patterns:
            c = sum(1 for t in texts if re.search(rx, t))
            if c >= 3:
                add(iid, 1.0, "result titles and snippets", f"{c} of {n} titles/snippets use {label}")
        if parts["locations"]:
            c = sum(1 for r in others if r.get("location_match"))
            if c >= 3:
                add("local", 1.0, "result titles and snippets", f"{c} of {n} results mention the location")
        doms = Counter(domain_of(r["url"]) for r in others)
        dom, cnt = doms.most_common(1)[0]
        brand = dom.split(".")[0]
        if cnt >= 3 or (len(brand) >= 4 and brand in kw.replace(" ", "")):
            add("navigational", 2.0, "SERP pattern", f"{dom} holds {cnt} result(s)" + (" and its name is in the keyword" if brand in kw.replace(" ", "") else ""))
    total = sum(score.values())
    ranked = score.most_common()
    if not ranked or total < 2.0:
        return {"intent": "unclear", "label": INTENT_LABEL["unclear"], "confidence": None, "secondary": None, "evidence": evidence,
                "signals": [], "explanation": "Too little evidence to name an intent: the keyword has no clear intent words and the results are mixed or missing.",
                "method": "rule-based, from keyword wording, result titles/snippets, page types and SERP patterns"}
    top, top_score = ranked[0]
    second = ranked[1] if len(ranked) > 1 else (None, 0.0)
    conf = round(min(0.9, top_score / total) * min(1.0, total / 5.0), 2)  # thin evidence lowers confidence; never shown as certain
    if conf < 0.4 and top_score - second[1] < 1.0:
        return {"intent": "unclear", "label": INTENT_LABEL["unclear"], "confidence": conf, "secondary": None, "evidence": evidence,
                "signals": [e["signal"] for e in evidence],
                "explanation": f"Signals conflict: {INTENT_LABEL[top]} ({top_score:.1f}) and {INTENT_LABEL[second[0]]} ({second[1]:.1f}) are close, so no intent is claimed.",
                "method": "rule-based, from keyword wording, result titles/snippets, page types and SERP patterns"}
    sec = second[0] if second[0] and second[1] >= 0.5 * top_score else None
    sources = sorted({e["source"] for e in evidence if e["supports"] == top})
    return {"intent": top, "label": INTENT_LABEL[top], "confidence": conf, "secondary": sec, "secondary_label": INTENT_LABEL.get(sec or ""),
            "evidence": sorted(evidence, key=lambda e: -e["weight"]), "signals": [e["signal"] for e in evidence if e["supports"] == top],
            "explanation": f"{INTENT_LABEL[top]} intent, supported by {', '.join(sources)}" + (f"; {INTENT_LABEL[sec].lower()} signals are also strong." if sec else "."),
            "method": "rule-based, from keyword wording, result titles/snippets, page types and SERP patterns"}


# --------------------------------------------------------------------------------------------------- difficulty
DIFFICULTY_WEIGHTS = {"relevance": 25, "service_pages": 15, "domain_concentration": 10, "title_heading_optimisation": 20,
                      "authority_indicators": 15, "result_types": 5, "local_competition": 10}


def difficulty(rows: list[dict], parts: dict, intent_id: str) -> dict:
    """QRM's estimated difficulty (0-100) with every factor shown. Not Google's metric, not comparable to Ahrefs/Semrush KD, and
    unrelated to the audit health score. No backlink, traffic or domain-authority data is used: none is available for free."""
    others = [r for r in rows if r.get("category") != "own"][:10]
    n = len(others)
    # Evidence labels: "Measured" is never used here because no free source measures keyword difficulty; the score is either a
    # "Calculated estimate" from the observed results or "Insufficient evidence".
    base = {"label": "QRM's estimated difficulty", "method": "Weighted share of observable SERP traits. No backlinks, search volume or domain authority are used.",
            "disclaimer": "An estimate made by this platform from the analysed results; it is not a Google metric and not comparable to the audit score."}
    if n < 5:
        return {**base, "score": None, "status": "insufficient_data", "evidence_label": "Insufficient evidence", "level": NOT_AVAILABLE, "factors": [],
                "reason": f"Insufficient data: only {n} competing result(s) were collected (5 or more are needed)."}
    factors = []

    def factor(fid: str, label: str, value: float | None, evidence: str, explanation: str) -> None:
        w = DIFFICULTY_WEIGHTS[fid]
        factors.append({"id": fid, "label": label, "weight": w, "value": None if value is None else round(value, 2),
                        "points": None if value is None else round(w * value, 1), "evidence": evidence, "explanation": explanation})

    rels = [r["relevance"] for r in others if r.get("relevance") is not None]
    factor("relevance", "Relevance of the ranking pages", sum(rels) / len(rels) if rels else None,
           f"average {int(100 * sum(rels) / len(rels))}% of the keyword's topic words in titles/snippets/H1" if rels else NOT_AVAILABLE,
           "The more precisely the ranking pages match the keyword, the harder they are to displace.")
    focused = {"direct_competitor"} | ({"informational_article"} if intent_id == "informational" else set())
    dedicated = sum(1 for r in others if r.get("category") in focused)
    factor("service_pages", "Dedicated pages for this topic", dedicated / n, f"{dedicated} of {n} results",
           "Results built specifically for this search are stronger competition than loosely related pages.")
    doms = Counter(domain_of(r["url"]) for r in others)
    multi = sum(c for c in doms.values() if c > 1)
    factor("domain_concentration", "Domain diversity", multi / n, f"{len(doms)} different domains; {multi} position(s) held by domains appearing more than once",
           "When a few sites hold several positions they are strongly associated with the topic; many different sites means more openings.")
    fetched = [r for r in others if r.get("included") and r.get("fetched")]
    if len(fetched) >= 3 and parts["core"]:
        opt = sum(1 for r in fetched if set(parts["core"]) <= _stems(r.get("title")) and set(parts["core"]) <= _stems(r.get("h1")))
        factor("title_heading_optimisation", "Title and heading optimisation", opt / len(fetched), f"{opt} of {len(fetched)} fetched competitor pages use every topic word in both title and H1",
               "Pages that target the keyword in title and main heading are harder to outrank.")
    else:
        factor("title_heading_optimisation", "Title and heading optimisation", None, f"{NOT_AVAILABLE}: fewer than 3 competitor pages could be fetched",
               "Needs fetched pages; excluded from the score.")
    big = sum(1 for r in others if domain_of(r["url"]) in AUTHORITY_DOMAINS or (urlsplit(r["url"]).hostname or "").endswith((".gov", ".edu")))
    factor("authority_indicators", "Large well-known sites present", big / n, f"{big} of {n} results are on large directories, platforms or publishers",
           "An indicator only: no backlink or domain-authority data is available, so the platform only notes whether well-known large sites rank.")
    homes = sum(1 for r in others if r.get("page_type") == "homepage")
    factor("result_types", "Homepages ranking", homes / n, f"{homes} of {n} results are homepages",
           "Homepages usually rank on the strength of the whole site, which is harder to match with a single page.")
    if parts["locations"]:
        lm = sum(1 for r in others if r.get("location_match"))
        factor("local_competition", "Local competition", lm / n, f"{lm} of {n} results mention the location",
               "Many results targeting the same location means established local competitors.")
    available = [f for f in factors if f["points"] is not None]
    weight = sum(f["weight"] for f in available)
    possible = sum(f["weight"] for f in factors)
    if weight < 0.7 * possible:
        return {**base, "score": None, "status": "insufficient_data", "evidence_label": "Insufficient evidence", "level": NOT_AVAILABLE, "factors": factors,
                "reason": "Insufficient data: too many factors could not be measured (see the factor list)."}
    score = round(100 * sum(f["points"] for f in available) / weight)
    level = "High" if score >= 60 else "Moderate" if score >= 35 else "Low"
    return {**base, "score": score, "status": "estimated", "evidence_label": "Calculated estimate", "level": level, "factors": factors,
            "calculation": f"sum of points ({sum(f['points'] for f in available):.1f}) / sum of weights measured ({weight}) x 100"
                           + ("; factors marked Not available are left out" if weight < possible else "")}


# --------------------------------------------------------------------------------------------------- SERP features
GOOGLE_FEATURES = ("Featured snippet", "People also ask", "Local pack (map)", "Ads", "Sitelinks", "Image pack", "Video carousel",
                   "Top stories", "AI overview", "Knowledge panel (Google)")


def features(provider: str, raw: dict | None, ok: bool) -> list[dict]:
    """Four states per feature: detected, not_detected, not_supported (the provider cannot report it) or could_not_check."""
    raw = raw or {}
    out: list[dict] = []
    if not ok:
        return [{"feature": f, "status": "could_not_check", "note": "The search provider did not answer, so nothing could be checked."} for f in GOOGLE_FEATURES]
    if provider == "searxng":
        for name, key, note in (("Related searches (SearXNG suggestions)", "suggestions", "Suggestions from SearXNG's engines, not Google's 'related searches' box."),
                                ("Infobox (Wikipedia/Wikidata via SearXNG)", "infoboxes", "SearXNG's own infobox, not Google's knowledge panel."),
                                ("Direct answer (SearXNG answerers)", "answers", "Answers from SearXNG plugins, not Google's featured snippet.")):
            out.append({"feature": name, "status": "detected" if raw.get(key) else "not_detected", "note": note})
        out += [{"feature": f, "status": "not_supported", "note": "SearXNG does not report Google's result-page features, so this is unknown (not absent)."}
                for f in GOOGLE_FEATURES]
    elif provider == "brave":
        for name, key in (("FAQ", "faq"), ("Infobox", "infobox"), ("Videos", "videos"), ("News", "news"), ("Discussions", "discussions"), ("Local results", "locations")):
            out.append({"feature": f"{name} (Brave)", "status": "detected" if raw.get(key) else "not_detected", "note": "As reported by the Brave Search API, not Google."})
        out += [{"feature": f, "status": "not_supported", "note": "Brave does not report Google's features."} for f in GOOGLE_FEATURES]
    elif provider == "google_cse":
        out.append({"feature": "Spelling suggestion", "status": "detected" if raw.get("spelling") else "not_detected", "note": "As reported by Programmable Search."})
        out += [{"feature": f, "status": "not_supported", "note": "Google Programmable Search does not return result-page features."} for f in GOOGLE_FEATURES]
    else:
        out += [{"feature": f, "status": "not_supported", "note": "Result URLs were entered manually; no result-page features are available."} for f in GOOGLE_FEATURES]
    return out


# --------------------------------------------------------------------------------------------------- topics and content comparison
def _brand_tokens(url: str) -> set[str]:
    label = domain_of(url).split(".")[0]
    return {label} | {p for p in re.split(r"[-_]", label) if len(p) >= 4}


def _heading_stems(text: str, parts: dict, brands: set[str]) -> set[str]:
    out = set()
    for t in content_tokens(text):
        if len(t) < 3 or any(t in b for b in brands if len(t) >= 4):
            continue
        s = stem(t)
        if s in GENERIC_STEMS or s in parts["core"] or s in parts["location_stems"] or s in parts.get("synonym_stems", ()):
            continue
        out.add(s)
    return out


SELF_QUESTION = re.compile(r"\b(our|we|us)\b|^why (choose|hire|work with|partner with|trust|pick)\b"
                           r"|\byour\s+(\w+\s+)?(office|offices|phone|hours|address|location|team|staff)\b|\b(phone number|office hours|open on)\b", re.I)
CTA_HEAD = re.compile(r"^(ready|looking|need|want|running|interested|thinking|struggling|tired|let'?s|get|call|contact|schedule|book|request|start|"
                      r"not sure|unsure|still (not sure|deciding|unsure)|not found|can'?t find|didn'?t find|(do you |got a |have a )(new )?(project|idea)|have questions|any questions)\b", re.I)
QUESTION_START = re.compile(r"^(who|what|when|where|why|how|which|can|does|do|is|are|will|should)\b", re.I)


def real_question(text: str) -> bool:
    """A heading that asks a searcher's question: not a call to action ("Ready to grow?") and not a statement ("What We Automate")."""
    t = (text or "").strip().strip("\"'“”‘’«»").strip()
    if not 15 < len(t) < 140 or CTA_HEAD.match(t) or SELF_QUESTION.search(t):
        return False
    # A question mark is required: "How We Measure ROAS" and blog titles such as "Why SEO Still Matters" are statements.
    return t.endswith("?") and (bool(QUESTION_START.match(t)) or len(t.split()) >= 4)


def _covers(core: set[str], have: set[str]) -> bool:
    need = max(1, math.ceil(0.6 * len(core)))
    return len(core & have) >= need


def topic_clusters(comp: list[dict], parts: dict) -> list[dict]:
    """Group competitors' H2/H3 headings into topics that at least two different competitor domains cover."""
    items = []
    for r in comp:
        page = r["_page"]
        heads = [h for h in page.get("headings", []) if h.get("level") in (2, 3)]
        brands = _brand_tokens(r["url"])
        for i, h in enumerate(heads):
            text = re.sub(r"^(step\s+)?\d{1,2}[.):]\s+", "", re.sub(r"\s+", " ", (h.get("text") or "")).strip(" :|-–"), flags=re.I)  # "2. Account Access" -> "Account Access"
            if not 6 <= len(text) <= 120 or BOILERPLATE_HEAD.match(text) or re.match(r"^[\d\s%+.,$:/()#-]+$", text) \
                    or re.match(r"^[$#]?\d[\d.,]*\s*(%|\+|x|k|m)?\s*\w", text) and len(text.split()) <= 4 \
                    or (FAQ_HEAD.search(text) and len(text.split()) <= 6) or CTA_HEAD.match(text):
                continue
            st = _heading_stems(text, parts, brands)
            if len(st) < 2 and not (len(st) == 1 and is_question(text)):
                continue
            items.append({"text": text, "stems": st, "domain": domain_of(r["url"]), "url": r["url"], "relpos": i / max(1, len(heads) - 1),
                          "brands": brands, "question": is_question(text)})
    clusters: list[dict] = []
    for it in items:
        best = None
        for c in clusters:
            for m in c["members"]:
                shared = len(it["stems"] & m["stems"])
                jac = shared / len(it["stems"] | m["stems"])
                if shared >= 2 or (shared >= 1 and jac >= 0.5):
                    best = c
                    break
            if best:
                break
        if best is None:
            clusters.append({"members": [it]})
        else:
            best["members"].append(it)
    out = []
    for c in clusters:
        doms = sorted({m["domain"] for m in c["members"]})
        if len(doms) < 2:
            continue
        cnt = Counter(s for m in c["members"] for s in m["stems"])
        core = {s for s, k in cnt.items() if k >= max(2, math.ceil(len(c["members"]) / 2))} or {s for s, _ in cnt.most_common(2)}
        cands = sorted(c["members"], key=lambda m: (-len(core & m["stems"]), any(b in m["text"].lower() for b in m["brands"]), len(m["text"])))
        label = next((m["text"] for m in cands if not any(b in m["text"].lower() for b in m["brands"] if len(b) >= 4)), None)
        if label is None:
            label = "Topic: " + ", ".join(sorted(core))
        elif label.isupper():
            label = label.title()
        kw_stems = (set(parts["core"]) - MODIFIER_STEMS) | set(parts.get("synonym_stems", ()))
        other = next((name for name, words in OTHER_SERVICES.items()
                      if len(core & _stems(words)) >= max(1, math.ceil(0.6 * len(core))) and not (_stems(OTHER_SERVICE_NAMES[name]) & kw_stems)), None)
        out.append({"topic": label, "core_terms": sorted(core), "domains": doms, "domain_count": len(doms),
                    "examples": [{"domain": m["domain"], "heading": m["text"], "url": m["url"]} for m in c["members"]][:6],
                    "relpos": round(median(m["relpos"] for m in c["members"]), 2), "question": all(m["question"] for m in c["members"]),
                    "other_service": other})
    return sorted(out, key=lambda c: (-c["domain_count"], c["relpos"]))


def coverage(cluster: dict, mine: dict, parts: dict) -> tuple[str, str]:
    core = set(cluster["core_terms"])
    for h in mine.get("headings", []):
        if h.get("level") in (1, 2, 3, 4) and _covers(core, _stems(h.get("text"))):
            return "covered", f"your heading '{h['text']}'"
    if len(core & _stems(mine.get("text", ""))) >= max(1, math.ceil(0.8 * len(core))):
        return "partial", "mentioned in your page text, but without its own section"
    return "missing", "not found in your headings or text"


def where_it_fits(cluster: dict, mine: dict) -> str:
    h2 = [h["text"] for h in mine.get("headings", []) if h.get("level") == 2]
    if not h2:
        return "As a new H2 section (your page has no H2 headings yet)."
    idx = min(len(h2) - 1, max(0, round(cluster["relpos"] * len(h2)) - 1))
    where = "near the top of the page" if cluster["relpos"] < 0.3 else "in the middle of the page" if cluster["relpos"] < 0.7 else "towards the end of the page"
    return f"As a new H2 section after '{h2[idx]}' (competitors place it {where})."


def content_comparison(rows: list[dict], mine: dict | None, parts: dict, intent_res: dict, target_url: str | None) -> dict:
    # Evidence comes from direct business competitors only (never directories, listings or ranking articles). For an informational
    # search the comparable pages are articles, and they are labelled as such.
    used = [r.get("category") for r in rows if r.get("included")]
    # articles are the comparable pages for an informational search, an article target, or an unclear search where articles dominate the results
    informational = intent_res.get("intent") == "informational" or (mine or {}).get("page_type") == "article" or \
        (intent_res.get("intent") == "unclear" and used.count("informational_article") > used.count("direct_competitor"))
    cats = ("direct_competitor", "informational_article") if informational else ("direct_competitor",)
    comp = [r for r in rows if r.get("included") and r.get("category", "direct_competitor") in cats]
    clusters = topic_clusters(comp, parts)
    counts = [r["_page"].get("word_count") for r in comp if r["_page"].get("word_count")]
    out: dict = {"competitors_compared": len(comp), "topics_found": len(clusters), "evidence_categories": cats,
                 "evidence_basis": "Comparable articles (informational search)" if informational else "Direct business competitors",
                 "limited_evidence": ("Limited competitor evidence: fewer than 2 comparable pages could be fetched, so no gap is claimed as competitor-verified. "
                                      "Suggestions below come from the page audit and the search intent.") if len(comp) < 2 else None, "gaps": [], "covered_topics": [], "other_services": [], "questions": [], "aspects": [],
                 "word_count": {"mine": None, "competitor_median": int(median(counts)) if counts else None,
                                "note": "Supporting information only: word count is not a ranking factor and no word-count target is set."}}
    if mine is None:
        out["note"] = "No target page was analysed, so gaps cannot be measured. Select a target page and run the analysis again."
        return out
    out["word_count"]["mine"] = mine.get("word_count")
    n = len(comp)
    for c in clusters:
        if c["other_service"]:
            out["other_services"].append({"service": c["other_service"], "topic": c["topic"], "domains": c["domains"],
                                          "note": "Competitors also list this service. It is a different offer, not a gap for this keyword."})
            continue
        state, where_found = coverage(c, mine, parts)
        if state == "covered":
            out["covered_topics"].append({"topic": c["topic"], "covered_by": where_found, "domain_count": c["domain_count"]})
            continue
        if c["question"] or real_question(c["topic"]):
            continue  # questions are listed separately
        eg = "; ".join(f"{e['domain']}: '{e['heading']}'" for e in c["examples"][:3])
        out["gaps"].append({
            "topic": c["topic"], "status": state, "domain_count": c["domain_count"], "competitors_compared": n,
            "competitors_discuss": f"{c['domain_count']} of {n} compared competitors have a section on this ({eg}).",
            "my_page_covers": where_found.capitalize() + ".", "missing": "A section that explains this topic for your own service." if state == "missing"
            else "A dedicated, clearly headed section (the subject is only mentioned in passing).",
            "why_it_matters": f"Several competing pages ({', '.join(c['domains'][:4])}) treat this as part of the answer to '{' '.join(parts['core'] + parts['locations'])}'. "
                              "Covering it, if it applies to your service, makes your page a more complete answer. This is not a ranking guarantee.",
            "where_it_fits": where_it_fits(c, mine), "core_terms": c["core_terms"], "examples": c["examples"]})
    seen = set()
    for r in comp:
        for h in r["_page"].get("headings", []):
            t = (h.get("text") or "").strip()
            brands = _brand_tokens(r["url"])
            if real_question(t) and t.lower() not in seen and not any(b in t.lower().replace(" ", "") for b in brands if len(b) >= 4):
                seen.add(t.lower())
                st = _heading_stems(t, parts, brands)
                if st and not _covers(st, _stems(" ".join(x["text"] for x in mine.get("headings", [])))) and len(st & _stems(mine.get("text", ""))) < max(1, math.ceil(0.8 * len(st))):
                    out["questions"].append({"question": t, "domain": domain_of(r["url"])})
    out["questions"] = out["questions"][:10]
    out["aspects"] = _aspects(comp, mine, parts, intent_res, clusters)
    return out


def _share(items: list, pred) -> tuple[int, int]:
    return sum(1 for i in items if pred(i)), len(items)


def _aspects(comp: list[dict], mine: dict, parts: dict, intent_res: dict, clusters: list[dict]) -> list[dict]:
    rows: list[dict] = []

    def row(aspect: str, mine_v: str, comp_v: str, status: str, note: str = "") -> None:
        rows.append({"aspect": aspect, "mine": mine_v, "competitors": comp_v, "status": status, "note": note})

    types = Counter(r.get("page_type") for r in comp)
    dominant = types.most_common(1)[0][0] if types else None
    my_type = mine.get("page_type")
    if dominant:
        biz = {"service", "homepage", "transactional"}
        match = my_type == dominant or (my_type in biz and dominant in biz)
        row("Search intent match", f"{my_type} page", f"mostly {dominant} pages ({types[dominant]} of {len(comp)})",
            "good" if match else "needs_improvement", "" if match else "The page type differs from what ranks: check that this is the right page for the keyword.")
    title_ok = not missing_topic_words(parts, mine.get("title")) if parts["core"] else None
    h1_ok = bool(mine.get("h1")) and not missing_topic_words(parts, mine.get("h1")) if parts["core"] else None
    k, t = _share(comp, lambda r: not missing_topic_words(parts, r.get("title")))
    row("Service relevance (title)", "names the topic" if title_ok else "missing topic words" if title_ok is False else NOT_AVAILABLE,
        f"{k} of {t} name the topic", "good" if title_ok else "needs_improvement" if title_ok is False else "not_available")
    row("Main heading (H1)", mine.get("h1") or "No H1 found", "", "good" if h1_ok else "missing" if not mine.get("h1") else "needs_improvement",
        "" if h1_ok else "The H1 should say plainly what the page offers, using the keyword's topic words.")
    if parts["locations"]:
        loc = location_match(parts, mine.get("title"), mine.get("h1"), mine.get("text", "")[:6000])
        k, t = _share(comp, lambda r: r.get("location_match"))
        row("Location relevance", "location mentioned" if loc else "location not mentioned", f"{k} of {t} mention it", "good" if loc else "missing")
    if clusters:
        cov = sum(1 for c in clusters if coverage(c, mine, parts)[0] == "covered")
        row("Subtopics covered", f"{cov} of {len(clusters)} common topics", "topics shared by 2+ competitors",
            "good" if cov >= 0.7 * len(clusters) else "needs_improvement")
    h2s = [len([h for h in r["_page"].get("headings", []) if h.get("level") == 2]) for r in comp]
    mine_h2 = len([h for h in mine.get("headings", []) if h.get("level") == 2])
    if h2s:
        med = median(h2s)
        row("Structure (H2 sections)", str(mine_h2), f"median {med:g}", "good" if mine_h2 >= 0.6 * med else "needs_improvement",
            "Sections make the page easier to scan; the count is a guide, not a target.")
    k, t = _share(comp, lambda r: (r["_page"].get("cta_count") or 0) > 0)
    mc = mine.get("cta_count")
    row("Calls to action", f"{mc} found" if mc is not None else NOT_AVAILABLE, f"{k} of {t} have at least one",
        "good" if mc else "missing" if mc == 0 else "not_available")
    my_trust = mine.get("trust_signals") or []
    k, t = _share(comp, lambda r: bool(r["_page"].get("trust_signals")))
    row("Trust signals", ", ".join(my_trust) if my_trust else "none detected", f"{k} of {t} show at least one",
        "good" if my_trust else "needs_improvement" if k else "not_available", "Detected by wording only (e.g. 'case study', 'certified'); verify on the page.")
    my_schema = mine.get("schema_types") or []
    comp_schema = Counter(s for r in comp for s in r["_page"].get("schema_types", []))
    row("Structured data", ", ".join(my_schema) or "none", ", ".join(f"{s} ({c})" for s, c in comp_schema.most_common(5)) or "none",
        "good" if my_schema else "needs_improvement", "See Schema recommendations: competitor types are not copied automatically.")
    wc = [r["_page"].get("word_count") for r in comp if r["_page"].get("word_count")]
    if wc:
        row("Word count (supporting info only)", str(mine.get("word_count") or NOT_AVAILABLE), f"median {int(median(wc))}", "info",
            "Not a target: covering the topics above matters more than length.")
    return rows


# --------------------------------------------------------------------------------------------------- schema
ADDRESS = re.compile(r"\b\d{2,6}\s+[A-Z][\w.]*(\s+[A-Z][\w.]*){0,4}\s+(St|Street|Ave|Avenue|Blvd|Boulevard|Rd|Road|Dr|Drive|Ln|Lane|Way|Suite|Ste|Plaza|Pkwy|Parkway)\b")


def schema_review(mine: dict | None, rows: list[dict], intent_id: str) -> dict:
    """Existing, duplicate, invalid, incomplete and conflicting markup on the target page, plus recommendations it qualifies for."""
    comp_types = Counter(s for r in rows if r.get("included") for s in r["_page"].get("schema_types", []))
    competitor_note = {"types": dict(comp_types.most_common(10)),
                       "note": "Shown for information. A type is recommended only when your page qualifies for it, never because competitors use it."}
    if mine is None:
        return {"available": False, "reason": "No target page was analysed.", "competitors": competitor_note}
    norm = lambda t: str(t).removeprefix("https://schema.org/").removeprefix("http://schema.org/")  # noqa: E731
    have = list(dict.fromkeys(norm(t) for t in (mine.get("schema_types") or [])))
    top = [norm(t) for t in (mine.get("schema_top_level") or [])]
    dup = sorted(t for t, c in Counter(top).items() if c > 1)
    findings = mine.get("schema_findings") or []
    invalid = [f for f in findings if f.get("level") in ("error", "structure")]
    incomplete = [f for f in findings if f.get("level") == "warning"]
    conflicts = []
    names = mine.get("schema_org_names") or []
    if len(set(n.lower() for n in names)) > 1:
        conflicts.append(f"Organization/LocalBusiness markup uses different names: {', '.join(sorted(set(names)))}.")
    ptype = mine.get("page_type")
    if ptype in ("service", "transactional") and set(have) & {"Article", "BlogPosting", "NewsArticle"}:
        conflicts.append("Article markup on a service page: Article is for editorial content, not a service offer.")
    if ptype == "article" and "Service" in have:
        conflicts.append("Service markup on an article: describe the article, and keep Service on the service page.")
    recs, present = [], []

    def want(t: str, why: str, required: list[str]) -> None:
        if t in have or (t == "Article" and set(have) & {"BlogPosting", "NewsArticle"}) or (t == "Organization" and "LocalBusiness" in have):
            present.append({"type": t, "note": "Already present: no change needed."})
        else:
            recs.append({"type": t, "why": why, "required": required})

    if ptype in ("service", "transactional") and intent_id in ("commercial", "local", "transactional", "unclear"):
        want("Service", "The page describes a service you offer. Add it only if the page really sells this service.",
             ["name", "description", "provider (your Organization)", "areaServed (only areas you really serve)", "url"])
    if mine.get("has_breadcrumb"):
        want("BreadcrumbList", "A breadcrumb trail is visible on the page; marking it up describes the page's place in the site.",
             ["itemListElement: position, name, item for each level shown"])
    if mine.get("visible_faq"):
        want("FAQPage", "The page shows a visible FAQ section. Mark up only questions and answers that are visible.",
             ["mainEntity: Question (name) + acceptedAnswer (text) per visible question"])
    if ptype == "article":
        want("Article", "The page is an article or guide.", ["headline", "author (a real person or your organization)", "datePublished", "image"])
    if ptype == "homepage":
        want("Organization", "Your homepage is the natural place to describe your business once.", ["name", "url", "logo", "sameAs (real profiles only)"])
    if intent_id == "local" and ptype in ("homepage",) and mine.get("address_found") and "LocalBusiness" not in have:
        recs.append({"type": "LocalBusiness", "why": "Local intent and a street address is shown on the page. Use it only if customers can visit or you serve from this address.",
                     "required": ["name", "address (exactly as shown)", "telephone", "url", "areaServed"]})
    shown = list(dict.fromkeys(top)) or have
    return {"available": True, "existing": shown, "all_types": have, "duplicates": dup, "invalid": invalid[:10], "incomplete": incomplete[:10], "conflicts": conflicts,
            "recommended": recs, "already_present": present, "competitors": competitor_note,
            "rules": "Person is suggested only for pages about a real person (author or team profile); FAQPage only for visible FAQs; Article only for articles."}


# --------------------------------------------------------------------------------------------------- own pages and cannibalisation
def own_pages(rows: list[dict], target_url: str | None) -> dict:
    mine = [r for r in rows if r.get("category") == "own"]
    out = {"ranking": [{"position": r["position"], "url": r["url"], "title": r.get("title")} for r in mine], "notes": []}
    t = (target_url or "").rstrip("/")
    target_rank = next((r["position"] for r in mine if r["url"].rstrip("/") == t), None) if t else None
    out["target_position"] = target_rank
    others = [r for r in mine if r["url"].rstrip("/") != t]
    if len(mine) >= 2:
        out["notes"].append(f"{len(mine)} of your pages appear for this keyword ({', '.join(r['url'] for r in mine)}). That can mean they compete with each other "
                            "(possible cannibalisation); check that one page is clearly the main page for this topic and the others link to it.")
    if t and others and target_rank is None:
        out["notes"].append(f"Your selected target page does not appear in these results, but {others[0]['url']} does (position {others[0]['position']}). "
                            "Decide which page should rank; optimising both for the same keyword can split relevance.")
    return out


# --------------------------------------------------------------------------------------------------- recommendations
def recommendations(target_url: str | None, mine: dict | None, target_status: dict, parts: dict, intent_res: dict, content: dict,
                    schema: dict, own: dict, collected: str) -> list[dict]:
    """Evidence-based suggestions. Each one: what is wrong, which page, evidence, why, the exact change, priority and how to verify."""
    if not target_url:
        return []
    src = f"SERP comparison collected {collected}"
    out: list[dict] = []

    def rec(rid: str, title: str, evidence: list[str], why: str, change: str, priority: str, verify: str) -> None:
        out.append({"id": rid, "title": title, "page": target_url, "evidence": evidence, "why": why, "change": change, "priority": priority,
                    "verify": verify, "source": src, "label": "Suggestion (review before applying)"})

    if mine is None:
        rec("target-not-analysed", "The target page could not be analysed", [target_status.get("message") or "The page could not be fetched."],
            "Without the page's content no comparison is possible; nothing was assumed about it.", "Check that the URL loads publicly, then run the analysis again.",
            "high", "The Data Quality section shows the target page as analysed.")
        return out
    kw = " ".join(parts["core"] + parts["locations"])
    title_missing = missing_topic_words(parts, mine.get("title"))
    h1_missing = missing_topic_words(parts, mine.get("h1"))
    if title_missing:
        missing = title_missing
        rec("title-topic", "The title does not name the searched service", [f"Current title: '{mine.get('title') or 'none'}'", f"Missing topic word(s): {', '.join(missing)}"],
            "The title is the main signal of what the page is about and is what searchers see in the results.",
            f"Rewrite the title (under 60 characters) so it plainly names the service ({kw}) and your brand, e.g. '<Service> in <City> | <Brand>' using your real wording.",
            "high", "View the page source after publishing: the <title> contains the topic words.")
    if not mine.get("h1"):
        rec("h1-missing", "The page has no main heading (H1)", ["No <h1> element was found in the page HTML."],
            "Visitors and search engines read the H1 to confirm what the page is about.",
            f"Add one H1 that plainly states the page topic ({kw}).", "medium", "Re-run this analysis: the target page shows an H1.")
    elif h1_missing:
        rec("h1-topic", "The main heading (H1) does not state the topic", [f"Current H1: '{mine.get('h1')}'", f"Missing topic word(s): {', '.join(h1_missing)}"],
            "Visitors and search engines read the H1 to confirm they are on the right page.",
            f"Change the H1 to a plain statement of the service ({kw}).", "medium", "Re-run this analysis: the H1 row shows 'good'.")
    if parts["locations"] and not location_match(parts, mine.get("title"), mine.get("h1"), mine.get("text", "")[:6000]):
        rec("location", "The page does not mention the searched location", [f"Searched location: {', '.join(parts['locations'])}", "Not found in the title, H1 or first part of the text."],
            "For a local search, pages that say where the service is offered match the request better.",
            "If you serve this location, say so in the title or H1 and in the opening paragraph (only if true).", "high", "The Location relevance row shows 'good'.")
    for a in content.get("aspects", []):
        if a["aspect"] == "Search intent match" and a["status"] == "needs_improvement":
            rec("intent-mismatch", "The page type does not match what ranks for this keyword", [f"Your page: {a['mine']}", f"Results: {a['competitors']}",
                f"Search intent: {intent_res.get('label')}"],
                "Search engines rank pages that fit the searcher's goal; a different page type rarely ranks well for it.",
                "Use (or create) a page of the type that ranks, or pick a keyword that fits this page.", "high", "Re-run this analysis with the chosen page.")
        if a["aspect"] == "Calls to action" and a["status"] == "missing":
            rec("cta", "No call to action was found on the page", [f"Competitors: {a['competitors']}"],
                "Visitors who are ready to act need an obvious next step.", "Add a clear contact or quote link near the top and after the main sections.",
                "medium", "The Calls to action row shows at least one.")
        if a["aspect"] == "Trust signals" and a["status"] == "needs_improvement":
            rec("trust", "No trust signals were detected", [f"Competitors: {a['competitors']}"],
                "Proof such as real client results or certifications helps visitors choose a provider.",
                "Add real, verifiable proof (case studies, reviews, certifications). Never add invented reviews or claims.", "low",
                "The Trust signals row lists what was detected.")
    for g in content.get("gaps", [])[:6]:
        rec(f"gap-{stem(g['topic'])[:40]}", f"Missing topic: {g['topic']}", [g["competitors_discuss"], f"Your page: {g['my_page_covers']}"],
            g["why_it_matters"], f"{g['missing']} {g['where_it_fits']} Write it about your own service; do not copy competitor text.",
            "medium" if g["domain_count"] >= 3 else "low", "Re-run this analysis: the topic moves to 'covered'.")
    if content.get("questions"):
        qs = content["questions"][:5]
        rec("questions", "Questions competitors answer that your page does not", [f"{q['domain']}: {q['question']}" for q in qs],
            "Answering the questions searchers have makes the page more useful.", "Answer the questions that apply to your service in a short FAQ or within sections.",
            "low", "Re-run this analysis: the questions are no longer listed.")
    for s in schema.get("recommended", []) if schema.get("available") else []:
        rec(f"schema-{s['type'].lower()}", f"{s['type']} markup is missing", [f"Existing markup: {', '.join(schema.get('existing') or []) or 'none'}"],
            s["why"], f"Add {s['type']} JSON-LD with: {'; '.join(s['required'])}. Use only true values.", "low",
            "Test the page in Google's Rich Results Test or Schema Markup Validator.")
    if schema.get("available") and (schema.get("duplicates") or schema.get("invalid") or schema.get("conflicts")):
        ev = ([f"Duplicate type(s): {', '.join(schema['duplicates'])}"] if schema.get("duplicates") else []) + \
             [f.get("message", "") for f in schema.get("invalid", [])[:3]] + schema.get("conflicts", [])
        rec("schema-fix", "Existing structured data has problems", ev, "Invalid or conflicting markup can be ignored by search engines.",
            "Fix or remove the duplicate, invalid or conflicting items listed.", "medium", "Validate the page again in the Schema Markup Validator.")
    if own.get("notes") and len(own.get("ranking", [])) >= 1 and own.get("target_position") is None and own["ranking"]:
        rec("cannibalisation", "Another of your pages appears for this keyword", own["notes"],
            "Two pages targeting the same search can split relevance.", "Choose one main page; link to it from the other with descriptive anchor text.",
            "high", "Re-run the analysis: only the chosen page appears.")
    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(out, key=lambda r: order[r["priority"]])


def collected_label(ts: str | None) -> str:
    return (ts or "")[:16].replace("T", " ") + " UTC" if ts else "at an unknown time"

