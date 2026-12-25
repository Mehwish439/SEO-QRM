"""What kind of business a website is (service provider, online store, software / SaaS, manufacturer, restaurant, marketplace), from the
business's own crawled pages and, when the owner verified it, the Business Profile's quoted "Business model" fact. No AI, no external
calls: it reads the crawl ``service_detect.from_crawl`` already loaded.

Every result carries the evidence it rests on (page, signal, snippet). When the signals are weak or conflict, the result says so:
``model`` is ``"unknown"`` with the reason, never a guessed default. The model only steers which words competitor searches add to an
offering ("buy ... online" for a shop, "... software" for SaaS, "... manufacturer" for a manufacturer); it never adds a location.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from urllib.parse import urlsplit

from . import directory_detect

MODELS = {"service": "Service business", "ecommerce": "Online store / retailer", "saas": "Software / SaaS", "manufacturer": "Manufacturer / supplier",
          "restaurant": "Restaurant / food & hospitality", "marketplace": "Platform / marketplace"}
MIN_SCORE = 4  # below this the website does not show what kind of business it is

SCHEMA_TYPES = {
    "ecommerce": {"product", "productgroup", "offercatalog", "store", "onlinestore", "clothingstore", "electronicsstore", "furniturestore",
                  "hardwarestore", "jewelrystore", "shoestore", "sportinggoodsstore", "bookstore", "petstore", "toystore", "hobbyshop"},
    "saas": {"softwareapplication", "webapplication", "mobileapplication"},
    "restaurant": {"restaurant", "foodestablishment", "cafeorcoffeeshop", "bakery", "barorpub", "fastfoodrestaurant", "icecreamshop", "winery",
                   "brewery", "menu"},
    "service": {"service", "professionalservice", "legalservice", "attorney", "dentist", "physician", "medicalbusiness", "medicalclinic",
                "homeandconstructionbusiness", "plumber", "electrician", "hvacbusiness", "roofingcontractor", "generalcontractor",
                "locksmith", "movingcompany", "accountingservice", "financialservice", "insuranceagency", "realestateagent", "autorepair",
                "beautysalon", "hairsalon", "dayspa", "healthandbeautybusiness", "veterinarycare", "childcare", "emergencyservice",
                "employmentagency", "travelagency", "notary", "physiotherapy", "optician", "marketingagency"},
}
# (model, weight, pattern) read in page text, titles and link text. Generic commerce words, not any one industry.
TEXT_SIGNALS = (
    ("ecommerce", 3, "cart / checkout wording", re.compile(r"\badd to (cart|bag|basket)\b|\bview (cart|bag|basket)\b|\bproceed to checkout\b", re.I)),
    ("ecommerce", 1, "shipping / stock wording", re.compile(r"\bfree (shipping|delivery) on orders\b|\bshipping (&|and) returns\b|\bin stock\b|\bout of stock\b", re.I)),
    ("saas", 2, "free trial / demo offer", re.compile(r"\b(start (your )?free trial|free \d{1,2}[- ]day trial|try (it )?free|sign up (for )?free|request a demo|book a demo|get a demo)\b", re.I)),
    ("saas", 2, "per-user subscription pricing", re.compile(r"\bper (user|seat)(\s*/\s*|\s+per\s+)?(month|mo)\b|\b(billed (monthly|annually|yearly))\b|/\s*user\s*/\s*mo(nth)?\b", re.I)),
    ("saas", 1, "generic software wording (integrations, uptime ...)", re.compile(r"\b(integrations?|api documentation|no credit card required|cancel anytime|uptime)\b", re.I)),
    ("manufacturer", 2, "manufacturing wording", re.compile(r"\b(we (design and )?manufacture|manufacturer of|manufacturing (facility|plant|capabilities)|our factory|"
                                   r"oem|odm|contract manufactur\w+|production line|fabrication)\b", re.I)),
    ("manufacturer", 2, "wholesale / distributor wording", re.compile(r"\b(wholesale (pricing|orders?|inquir\w+)|become a (distributor|dealer|stockist)|find a (distributor|dealer)|"
                                   r"minimum order( quantity)?|moq|bulk orders?)\b", re.I)),
    ("manufacturer", 1, "technical datasheet wording", re.compile(r"\b(datasheets?|spec(ification)? sheets?|technical data|iso 9001|cad (files|drawings))\b", re.I)),
    ("restaurant", 2, "reservation / menu / ordering wording", re.compile(r"\b(book a table|reserve a table|make a reservation|reservations|order (online|for pickup|delivery)|"
                                 r"takeout|takeaway|dine[- ]in|happy hour|our menu|view (the )?menu|food menu|drinks menu)\b", re.I)),
    ("marketplace", 2, "seller / provider sign-up wording", re.compile(r"\b(become a (seller|vendor|host|provider|partner)|sell on|list your (business|property|products?|services?)|"
                                  r"for (sellers|vendors|providers|hosts)|join as a (pro|provider|seller))\b", re.I)),
    ("service", 2, "quote / appointment / consultation request", re.compile(r"\b(get a (free )?quote|request a (free )?quote|free (estimate|consultation|quote)|book (an |your )?appointment|"
                              r"schedule (a |an |your )?(consultation|appointment|service|call|visit)|request (an )?appointment|"
                              r"call (us )?(today|now) for)\b", re.I)),
)
URL_SIGNALS = (
    ("ecommerce", 3, "cart / checkout page", re.compile(r"/(cart|basket|checkout|bag)(/|$)", re.I)),
    ("ecommerce", 1, "product / collection pages", re.compile(r"/(products?|collections?|shop|product-category)/[^/]+", re.I)),
    ("saas", 2, "feature / integration / docs pages", re.compile(r"/(features?|integrations?|changelog|docs|api)(/|$)", re.I)),
    ("saas", 1, "pricing page", re.compile(r"/(pricing|plans)(/|$)", re.I)),
    ("restaurant", 2, "menu / reservation pages", re.compile(r"/(menus?|our-menu|food-menu|reservations?|order-online)(/|$)", re.I)),
    ("manufacturer", 1, "capabilities / wholesale pages", re.compile(r"/(capabilities|industries-served|wholesale|distributors?|dealers?|oem)(/|$)", re.I)),
    ("service", 1, "service pages", re.compile(r"/(services?|practice-areas?|treatments?|our-services|what-we-do)(/|$)", re.I)),
)
# The word a business uses for itself is evidence of what it is ("... Marketing Agency", "... Law Firm", "... Online Store").
NOUN_MODEL = {**{n: "service" for n in ("law firm", "dental clinic", "dental practice", "medical clinic", "veterinary clinic", "animal hospital",
                                         "physical therapy clinic", "accounting firm", "marketing agency", "design studio", "auto shop", "body shop",
                                         "agency", "consultancy", "consultant", "lawyer", "attorney", "dentist", "clinic", "practice", "hospital",
                                         "contractor", "salon", "spa", "plumber", "electrician", "roofer", "mechanic", "garage")},
              **{n: "ecommerce" for n in ("online store", "store", "shop", "boutique")},
              **{n: "saas" for n in ("software", "app")},
              **{n: "manufacturer" for n in ("manufacturer", "supplier", "distributor", "wholesaler")},
              **{n: "restaurant" for n in ("restaurant", "cafe", "coffee shop", "bakery", "pizzeria", "bistro", "bar")},
              "marketplace": "marketplace"}
WEAK_CAP = 2  # weak, generic signals (weight 1) together add at most this much to a model: they never outweigh direct evidence
OFFER_KIND_MODEL = {"product": "ecommerce", "product_category": "ecommerce", "software": "saas", "software_feature": "saas", "plan": "saas",
                    "menu": "restaurant", "service": "service"}
# Wordings an owner uses for the business model in the Business Profile (a quoted, verified fact).
PROFILE_PATTERNS = (
    ("marketplace", re.compile(r"\b(market ?place|platform connecting|connects? (buyers|customers|clients) (with|and)|directory of)\b", re.I)),
    ("saas", re.compile(r"\b(saas|software as a service|software (company|product|platform)|subscription software|cloud[- ]based (software|platform)|app\b)", re.I)),
    ("manufacturer", re.compile(r"\b(manufactur\w+|oem|wholesale|distributor|factory|fabricat\w+)\b", re.I)),
    ("ecommerce", re.compile(r"\b(e-?commerce|online (store|shop|retailer)|retail(er)?|sells? .* online|d2c|direct[- ]to[- ]consumer|store)\b", re.I)),
    ("restaurant", re.compile(r"\b(restaurant|cafe|caf\u00e9|bakery|bistro|pizzeria|bar and grill|food truck|catering|takeaway)\b", re.I)),
    ("service", re.compile(r"\b(services?|agency|consultan\w+|firm|practice|clinic|contractor|provider|law office|studio)\b", re.I)),
)
# The word the business uses for itself ("agency", "law firm", "clinic", "boutique"), cross-industry. Ordered: a longer, more specific
# phrase first. "Company", "business" and "group" say nothing about the business and are never used.
PROVIDER_NOUNS = ("law firm", "dental clinic", "dental practice", "medical clinic", "veterinary clinic", "animal hospital", "physical therapy clinic",
                  "accounting firm", "marketing agency", "design studio", "coffee shop", "online store", "auto shop", "body shop",
                  "agency", "consultancy", "consultant", "lawyer", "attorney", "dentist", "clinic", "practice", "hospital", "contractor",
                  "studio", "salon", "spa", "restaurant", "cafe", "bakery", "pizzeria", "bistro", "bar", "store", "shop", "boutique",
                  "marketplace", "platform", "software", "app", "manufacturer", "supplier", "distributor", "wholesaler", "firm", "plumber",
                  "electrician", "roofer", "mechanic", "garage", "academy", "school", "gym", "hotel")
_NOUN_RX = [(n, re.compile(rf"(?<![a-z]){re.escape(n)}(s|es)?(?![a-z])", re.I)) for n in PROVIDER_NOUNS]


def _types(block: dict) -> set[str]:
    t = block.get("@type")
    return {str(x).lower() for x in (t if isinstance(t, list) else [t]) if x}


def _walk(blocks) -> list[dict]:
    out, stack = [], list(blocks or [])
    while stack:
        b = stack.pop()
        if isinstance(b, dict):
            out.append(b)
            stack += [v for k, v in b.items() if isinstance(v, (dict, list)) and k != "@context"]
        elif isinstance(b, list):
            stack += b
    return out


def provider_noun(pages: list[dict], home_path: str = "/") -> dict | None:
    """The word the business uses for itself, from its own homepage title / H1 and page titles: {noun, source, url}. None when the site
    never names what it is (then searches add no such word)."""
    home = next((p for p in pages if (urlsplit(p["url"]).path or "/").rstrip("/") + "/" == (home_path or "/").rstrip("/") + "/"), None) \
        or min(pages, key=lambda p: p.get("depth") or 0, default=None)
    if home is None:
        return None
    for field in ("title", "h1"):
        text = home.get(field) or ""
        for n, rx in _NOUN_RX:
            if rx.search(text):
                return {"noun": n, "source": f"the homepage {'title' if field == 'title' else 'H1'}", "url": home["url"], "text": text[:120]}
    counts: Counter = Counter()
    where: dict[str, str] = {}
    for p in pages[:60]:
        for n, rx in _NOUN_RX:
            if rx.search(p.get("title") or ""):
                counts[n] += 1
                where.setdefault(n, p["url"])
                break
    if counts:
        n, c = counts.most_common(1)[0]
        if c >= 3:
            return {"noun": n, "source": f"{c} page titles", "url": where[n], "text": n}
    return None


def from_website(pages: list[dict], links: list[dict] | None = None, offerings: list[dict] | None = None, home_path: str = "/") -> dict:
    """Score each business model on the crawled pages' structured data, URLs, link text and wording. Returns {model, label, confidence,
    scores, evidence, secondary, reason, provider_noun, source}."""
    scores: Counter = Counter()
    evidence: dict[str, list[dict]] = defaultdict(list)

    weak: Counter = Counter()
    strong: Counter = Counter()

    def hit(model: str, weight: int, signal: str, url: str | None, snippet: str, cap: int = 1) -> None:
        """Each signal category counts once, however many pages or wordings repeat it ("integration", "integrations" and "uptime"
        are one generic software signal). Repeats are kept only as extra evidence to show."""
        same = [e for e in evidence[model] if e["signal"] == signal]
        if same:
            if len(same) < 3:
                evidence[model].append({"signal": signal, "url": url, "snippet": snippet[:160]})
            return
        if weight <= 1:
            add = min(weight, WEAK_CAP - weak[model])
            weak[model] += add
        else:
            add = weight
            strong[model] += 1
        scores[model] += add
        evidence[model].append({"signal": signal, "url": url, "snippet": snippet[:160]})

    for p in pages:
        for b in _walk(p.get("jsonld")):
            for model, types in SCHEMA_TYPES.items():
                found = _types(b) & types
                if found:
                    hit(model, 3, "structured data type", p["url"], ", ".join(sorted(found)))
            if "offers" in b and _types(b) & {"product", "productgroup"}:
                hit("ecommerce", 2, "product with an offer / price in structured data", p["url"], str(b.get("name") or "")[:80])
        text = " ".join([p.get("title") or "", p.get("h1") or "", (p.get("text") or "")[:6000]])
        for model, weight, name, rx in TEXT_SIGNALS:
            m = rx.search(text)
            if m:
                hit(model, weight, name, p["url"], m.group(0))
        for model, weight, name, rx in URL_SIGNALS:
            m = rx.search(urlsplit(p["url"]).path or "")
            if m:
                hit(model, weight, name, p["url"], p["url"])
    for lk in links or []:
        target = urlsplit(lk.get("target_url") or "").path or ""
        for model, weight, name, rx in URL_SIGNALS[:1]:  # a cart / checkout link on the site
            if rx.search(target):
                hit(model, weight, name, lk.get("source_url"), lk.get("anchor") or target)
    home = [p for p in pages if (p.get("depth") or 0) == 0][:1]
    for p in home:
        m = directory_detect.MARKETPLACE.search(" ".join([p.get("title") or "", p.get("h1") or "", (p.get("text") or "")[:4000]]))
        if m:
            hit("marketplace", 2, "marketplace wording on the homepage", p["url"], m.group(0))
    kinds = Counter(o.get("kind") for o in offerings or [] if o.get("kind"))
    for kind, n in kinds.items():
        model = OFFER_KIND_MODEL.get(kind)
        if model and n >= 2:
            hit(model, 3 if n >= 5 else 2, f"offerings of kind {kind}", None, f"{n} detected offerings of kind {kind}")
    noun = provider_noun(pages, home_path)
    if noun and NOUN_MODEL.get(noun["noun"]):
        hit(NOUN_MODEL[noun["noun"]], 3, "the business's own word for itself", noun["url"], f"calls itself a {noun['noun']} ({noun['source']})")
    for m in list(scores):  # a model resting only on weak, generic wording is not evidence of anything
        if not strong[m]:
            scores[m] = min(scores[m], MIN_SCORE - 1)

    ranked = scores.most_common()
    base = {"scores": dict(scores), "evidence": {m: evidence[m][:6] for m in scores}, "provider_noun": noun, "source": "website"}
    if not ranked or ranked[0][1] < MIN_SCORE:
        why = ("No crawled pages to read." if not pages else
               "The website's pages do not show clearly what kind of business it is (no shop, software, menu, manufacturing or "
               f"service signals strong enough; best score {ranked[0][1] if ranked else 0} of the {MIN_SCORE} needed).")
        return {"model": "unknown", "label": "Not determined", "confidence": 0.0, "secondary": None, "reason": why, **base}
    top, top_s = ranked[0]
    second = ranked[1] if len(ranked) > 1 and ranked[1][1] >= MIN_SCORE else None
    close = bool(second and second[1] >= top_s * 0.75)
    conf = round(min(0.9, 0.45 + 0.05 * top_s) - (0.2 if close else 0), 2)
    reason = f"{MODELS[top]}: " + "; ".join(e["signal"] for e in evidence[top][:4]) + "."
    if close:
        reason += f" The site also shows {MODELS[second[0]].lower()} signals ({second[1]} vs {top_s}), so the model is uncertain."
    return {"model": top, "label": MODELS[top], "confidence": conf, "secondary": second[0] if second else None, "uncertain": close,
            "reason": reason, **base}


def from_profile_fact(text: str | None) -> str | None:
    """The model an owner-verified Business Profile wording names ("an e-commerce store selling ...", "a SaaS platform ..."), or None."""
    for model, rx in PROFILE_PATTERNS:
        if text and rx.search(text):
            return model
    return None


def resolve(website: dict | None, profile_fact: str | None = None) -> dict:
    """The business model competitor discovery uses: the owner-verified Business Profile fact when it names one (the website result is
    kept as corroboration), else the website's own signals. A conflict between the two is reported, not hidden."""
    web = website or {"model": "unknown", "label": "Not determined", "confidence": 0.0, "reason": "The website was not crawled.",
                      "evidence": {}, "scores": {}, "provider_noun": None, "source": "website", "secondary": None}
    pm = from_profile_fact(profile_fact)
    if pm:
        note = None
        if web.get("model") not in ("unknown", pm):
            note = f"The website's own signals point to {MODELS[web['model']].lower()}; the verified Business Profile fact is used."
        return {**web, "model": pm, "label": MODELS[pm], "confidence": 0.9, "source": "business_profile", "profile_fact": profile_fact[:200],
                "website_model": web.get("model"), "conflict": note,
                "reason": f"{MODELS[pm]}: the verified Business Profile says “{profile_fact[:120]}”." + (f" {note}" if note else "")}
    if profile_fact:
        return {**web, "profile_fact": profile_fact[:200], "reason": web.get("reason", "") +
                " The Business Profile's business model wording does not name a model this tool recognises, so the website's signals are used."}
    return dict(web)


__all__ = ["MODELS", "from_profile_fact", "from_website", "provider_noun", "resolve"]
