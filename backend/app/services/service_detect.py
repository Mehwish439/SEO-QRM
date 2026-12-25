"""Detect the services (and the location) a business states on its own website, from the latest crawl. No AI, no external calls.

Signals, strongest first:
- services declared in the site's structured data (JSON-LD ``makesOffer``, ``hasOfferCatalog``, ``availableService`` ...);
- the site-wide menu: link text repeated on most pages that points to a dedicated, non-article page;
- a homepage "services" section: the headings under "Our services", "What we do", "Treatments" ...;
- the title and H1 of a dedicated page (weak on its own).

Navigation, blog posts, archives, default CMS pages and generic labels ("Read more", "About us") are removed. Names that mean
the same service ("SEO" and "Search Engine Optimization (SEO)") are merged with their evidence. Every result carries the
supporting URLs and snippets and a confidence score.

Verification: a service is ``verified`` automatically only on strong, direct evidence from the business's own website - a
dedicated, non-article page about the service (its title / H1 / content names it) that the site itself presents as an offer:
linked from the site-wide menu, declared in its structured data, or listed in its homepage services section. A page title alone,
a blog mention or a word in an article never verifies a service: those stay ``detected`` for the owner to review.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any
from urllib.parse import urlsplit

from ..intelligence import pages as page_types
from ..text import stem
from . import business_model
from . import competitors as comp

MIN_CONFIDENCE = 0.45  # listed for review
PROVISIONAL_CONFIDENCE = 0.6  # usable for provisional (website-based) competitor discovery
BASE = {"schema": 0.85, "menu": 0.7, "homepage_section": 0.6, "pricing": 0.6, "page_heading": 0.45}
SOURCE_LABEL = {"schema": "structured data", "menu": "site menu link", "homepage_section": "homepage services section", "pricing": "pricing page plan",
                "page_heading": "page title / H1"}
# What kind of offering a detected name is, from where the website puts it (its folder) or how its structured data types it.
# Not tied to an industry: any shop, software company, manufacturer, restaurant or service business uses these structures.
KINDS = {"service": "Service", "product": "Product", "product_category": "Product category", "software": "Software product",
         "software_feature": "Software feature", "plan": "Subscription / pricing plan", "menu": "Menu / cuisine"}
SEARCHABLE_KINDS = ("service", "product", "product_category", "software", "software_feature", "menu")  # plans are compared, not searched
PRODUCT_SEGMENTS = {"products", "product", "collections", "collection", "product-category", "product-categories", "shop", "store", "catalog",
                    "catalogue", "range", "ranges", "equipment", "parts"}
# store category folders (WooCommerce /product-category/, Shopify /collections/): always a product category
CATEGORY_SEGMENTS = {"collections", "collection", "product-category", "product-categories"}
# generic folders also used by blogs (WordPress /category/seo/ is a post archive): a product category only under a shop folder
# (/shop/category/boots) or on a site that shows it sells products (cart, checkout, products with prices)
AMBIGUOUS_CATEGORY_SEGMENTS = {"category", "categories", "range", "ranges"}
SHOP_EVIDENCE = re.compile(r"\badd to (cart|bag|basket)\b|\bproceed to checkout\b", re.I)
FEATURE_SEGMENTS = {"features", "feature", "capabilities", "modules", "product-features"}
MENU_SEGMENTS = {"menu", "menus", "our-menu", "food-menu"}
PLAN_PAGE = re.compile(r"^/(pricing|plans|prices|price|subscriptions?)/?$", re.I)
PRICE = re.compile(r"(?:[$€£₹]|(?:usd|eur|gbp|pkr|inr|aed)\s?)\d[\d,.]*\s*(?:/\s*|per\s+)?(?:mo|month|yr|year|user|seat)?", re.I)
SOFTWARE_TYPES = {"softwareapplication", "webapplication", "mobileapplication"}
GENERIC = {
    "home", "about", "about us", "who we are", "contact", "contact us", "blog", "news", "services", "our services", "service", "learn more",
    "read more", "read more »", "view more", "see more", "more", "get a proposal", "free quote", "get a quote", "request a quote", "quote",
    "portfolio", "our work", "case studies", "testimonials", "reviews", "faq", "faqs", "careers", "jobs", "team", "meet the team", "our team",
    "privacy policy", "terms", "terms of service", "sitemap", "login", "log in", "sign in", "cart", "your cart", "shopping cart", "basket", "your basket", "bag", "checkout", "my account", "wishlist", "shop", "store", "book now", "get started",
    "leave a comment", "industries", "industries we serve", "who we help", "pricing", "resources", "insights", "events", "gallery",
    "locations", "location", "directions", "next", "previous", "menu", "search", "close", "skip to content", "back to top",
    "introduction", "conclusion", "summary", "overview", "table of contents", "related posts", "recent posts", "share", "comments",
    "fees", "prices", "courses", "our courses", "programs", "our programs", "programmes", "curriculum", "our curriculum", "products",
    "our products", "solutions", "our solutions", "treatments", "our treatments", "categories", "all services", "view all",
}
NOT_A_SERVICE = re.compile(r"^(view|see|learn|read|discover|explore|meet|click|download|watch|why|did you)\b|^(dr|mr|mrs|ms|prof)\.?\s", re.I)
ARTICLE_TYPES = {"article", "blogposting", "newsarticle", "techarticle", "report", "scholarlyarticle", "liveblogposting"}
MIN_SERVICE_WORDS = 100  # a dedicated service page says something; thin utility pages (schedulers, logins) do not
SECTION_HEAD = re.compile(r"\b(services|what we do|what we offer|we offer|our expertise|treatments|therapies|solutions|specialties|specialities|"
                          r"practice areas|programs|our work includes)\b", re.I)
SECTION_STOP = re.compile(r"\b(industr|testimonial|portfolio|case stud|team|about|contact|blog|insight|news|faq|review|client|partner|"
                          r"our work|projects|gallery|pricing)\w*", re.I)
FILLER = {"services", "service", "agency", "company", "companies", "professional", "expert", "experts", "best", "top", "the", "and", "our", "your",
          "for", "in", "of", "a", "an", "to", "with", "solutions", "solution", "provider", "providers", "&"}
TITLE_PLACE = re.compile(r"\b(?:in|near|serving)\s+([A-Z][a-z]+(?:[ -][A-Z][a-z]+){0,2})\b")
US_ADDRESS = re.compile(r"\b([A-Z][a-z]+(?: [A-Z][a-z]+){0,2}),\s*([A-Z]{2})\s+(\d{5}(?:-\d{4})?|[A-Z]\d[A-Z]\s?\d[A-Z]\d)\b")  # US ZIP or Canadian postal code
NOT_PLACES = {"January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December",
              "Google", "Facebook", "Instagram", "Search", "Business", "Order", "Addition", "Fact", "Case", "General", "Particular", "Touch",
              "Minutes", "Days", "The", "Your", "Our", "Today", "Time", "Action", "Mind", "Real", "Style", "Detail", "Short"}


# ------------------------------------------------------------------------------------------------- helpers
def _clean(text: str | None) -> str:
    t = re.sub(r"\s+", " ", (text or "").replace("​", " ")).strip(" -–—|:·•»«*†")
    return t


def _brand_words(site_name: str, domain: str) -> set[str]:
    label = domain.split(".")[0]
    words = set(re.findall(r"[a-z0-9]+", (site_name or "").lower())) | {label}
    return {w for w in words if len(w) >= 3}


def strip_brand(title: str, brand: set[str]) -> str:
    """'Shopify Web Design Services | Quality Resource Marketing' -> 'Shopify Web Design Services'."""
    parts = [p.strip() for p in re.split(r"\s[|–—-]\s|\s[|]\s?|\s?[|]\s", title or "") if p.strip()]
    keep = [p for p in parts if not (set(re.findall(r"[a-z0-9]+", p.lower())) & brand and len(p.split()) <= 6
                                     and any(w in brand for w in re.findall(r"[a-z0-9]+", p.lower())))]
    return _clean(keep[0] if keep else (parts[0] if parts else title))


def key(name: str, extra_filler: set[str] = frozenset()) -> frozenset[str]:
    """Words that identify a service, without filler, order or places: 'SEO Services in Chicago' == 'seo'."""
    words = re.findall(r"[a-z0-9]+", re.sub(r"\be[\s-]+commerce\b", "ecommerce", name.lower()))  # "E-Commerce" is "Ecommerce"
    out = frozenset(stem(w) for w in words if w not in FILLER and w not in extra_filler and len(w) > 1)
    return out or frozenset(stem(w) for w in words)


def acronym(name: str) -> str | None:
    m = re.search(r"\(([A-Z]{2,6})\)", name)
    return m.group(1).lower() if m else None


SERVICE_NOUNS = frozenset(stem(w) for w in ("management", "marketing", "consulting", "consultancy"))


def initials(name: str) -> set[str]:
    """'Pay Per Click Management' -> {'ppc', 'ppcm'}: initials of the words, with and without a generic service noun."""
    words = [w for w in re.findall(r"[A-Za-z]+", name) if w.lower() not in FILLER]
    core = [w for w in words if stem(w.lower()) not in SERVICE_NOUNS]
    return {"".join(w[0] for w in ws).lower() for ws in (words, core) if 2 <= len(ws) <= 6}


def bare_acronym(name: str) -> str | None:
    """'SEO' or 'PPC Management' -> 'seo' / 'ppc': a leading all-capitals word of 2-6 letters."""
    m = re.match(r"^([A-Z]{2,6})\b", name.strip())
    return m.group(1).lower() if m else None


def _single(k: frozenset[str]) -> bool:
    """One identifying word apart from a generic service noun: 'SEO', 'PPC Management' (not 'SEO Audits')."""
    return len(k - SERVICE_NOUNS) == 1


def normalized(name: str) -> str:
    """Canonical lower-case wording used for de-duplication and display keys: filler and places removed, words kept in order."""
    words = [w for w in re.findall(r"[a-z0-9&+]+", name.lower()) if w not in FILLER]
    return " ".join(words) or " ".join(re.findall(r"[a-z0-9]+", name.lower()))


def usable(name: str, brand: set[str]) -> bool:
    n = _clean(name)
    low = n.lower()
    if not n or low in GENERIC or len(n) < 3 or len(n.split()) > 8 or n.endswith("?"):
        return False
    if comp.is_placeholder(n) or comp.is_article(n) or re.fullmatch(r"[\d\W]+", n) or NOT_A_SERVICE.search(n):
        return False
    if set(re.findall(r"[a-z0-9]+", low)) <= brand | FILLER:  # only the brand name
        return False
    return not re.match(r"^(how|why|what|when|which|who|top \d+|\d+ )", low)


# ------------------------------------------------------------------------------------------------- services
def _excerpt(text: str, words: set[str], size: int = 220) -> str:
    """The first sentence of ``text`` that names the service (all of its content words), else ''."""
    for sent in re.split(r"(?<=[.!?])\s+", text or "")[:400]:
        toks = {stem(w) for w in re.findall(r"[a-z0-9]+", sent.lower())}
        if words and words <= toks and 6 <= len(sent.split()) <= 80:
            return sent.strip()[:size]
    return ""


def has_shop(pages: list[dict], links: list[dict] | None = None) -> bool:
    """Whether the website itself shows it sells products: a cart / checkout page or link, add-to-cart wording or a product with an offer."""
    for p in pages:
        path = urlsplit(p.get("url") or "").path.lower()
        if re.search(r"/(cart|basket|checkout)(/|$)", path) or SHOP_EVIDENCE.search((p.get("text") or "")[:6000]):
            return True
        for b in p.get("jsonld") or []:
            t = b.get("@type") if isinstance(b, dict) else None
            if isinstance(b, dict) and "offers" in b and {str(x).lower() for x in (t if isinstance(t, list) else [t])} & {"product", "productgroup"}:
                return True
    return any(re.search(r"/(cart|basket|checkout)(/|$)", urlsplit(lk.get("target_url") or "").path.lower()) for lk in links or [])


def _vote_kind(kinds: Counter, page_kind: str | None) -> str:
    """The offering's kind: what most of its findings say; on a tie, what its own dedicated page's folder says, else a service."""
    if not kinds:
        return page_kind or "service"
    top = kinds.most_common()
    tied = [k for k, n in top if n == top[0][1]]
    if len(tied) == 1:
        return tied[0]
    return page_kind if page_kind in tied else ("service" if "service" in tied else tied[0])


def kind_from_url(url: str | None, shop: bool = False) -> str | None:
    """The offering kind a page's folder implies: /collections/boots or /product-category/boots -> product_category, /products/x ->
    product, /features/x -> software_feature, /menu/x -> menu. A generic /category/x folder is a product category only under a shop
    folder or when ``shop`` (the site sells products); on other sites it is a blog archive. None when the folder says nothing."""
    segs = [x for x in (urlsplit(url or "").path or "/").lower().split("/") if x]
    if len(segs) < 1:
        return None
    first = segs[0]
    if first in CATEGORY_SEGMENTS or (first in PRODUCT_SEGMENTS and len(segs) >= 2 and segs[1] in CATEGORY_SEGMENTS | AMBIGUOUS_CATEGORY_SEGMENTS):
        return "product_category"
    if first in AMBIGUOUS_CATEGORY_SEGMENTS:
        return "product_category" if shop and len(segs) >= 2 else None
    if first in PRODUCT_SEGMENTS:
        return "product" if len(segs) >= 2 else None
    if first in FEATURE_SEGMENTS:
        return "software_feature" if len(segs) >= 2 else None
    if first in MENU_SEGMENTS:
        return "menu"
    return None


def verification(svc: dict, page: dict | None, is_dedicated: bool, key_stems: frozenset[str]) -> dict:
    """Whether the website's own evidence verifies ``svc`` (see the module docstring), with the reason and the evidence used."""
    srcs = set(svc["sources"])
    if page is None or not is_dedicated:
        return {"status": "detected", "reason": "No dedicated page about this service was found" + (
            " (it is only " + " and ".join(SOURCE_LABEL[s] for s in svc["sources"]) + ")." if srcs else ".")}
    head = " ".join([page.get("title") or "", page.get("h1") or ""] + [h.get("text", "") if isinstance(h, dict) else str(h)
                                                                       for h in (page.get("headings") or [])[:20]])
    head_stems = {stem(w) for w in re.findall(r"[a-z0-9]+", head.lower())}
    excerpt = _excerpt(page.get("text") or "", set(key_stems))
    names_it = bool(key_stems) and (key_stems <= head_stems or bool(excerpt))
    backing = srcs & {"menu", "schema", "homepage_section"}
    evidence = {"page_url": page["url"], "page_title": page.get("title") or "", "heading": page.get("h1") or "", "excerpt": excerpt,
                "method": [SOURCE_LABEL[s] for s in svc["sources"]], "words": page.get("words")}
    if names_it and backing:
        reason = (f"Dedicated page {page['url']} is about this service (" + ("title/H1/headings" if key_stems <= head_stems else "page text")
                  + " name it) and the website presents it as an offer: " + ", ".join(SOURCE_LABEL[s] for s in sorted(backing)) + ".")
        return {"status": "verified", "reason": reason, **evidence}
    why = "the page does not name the service in its title, headings or text" if not names_it else \
        "the site does not present it as an offer (not in its menu, structured data or homepage services section)"
    return {"status": "detected", "reason": f"A dedicated page exists ({page['url']}) but {why}.", **evidence}


def category_for(svc: dict, others: list[dict], name_of_path: dict[str, str]) -> str:
    """The service's group on the website itself: the detected service whose page is the closest parent folder of this service's
    page (e.g. /web-design/shopify/ under /web-design/), else the service itself."""
    sp = urlsplit(svc["page"]).path.rstrip("/") + "/" if svc.get("page") else ""
    parents = [q for q in name_of_path if sp and q != sp and q != "/" and sp.startswith(q)]
    return name_of_path[max(parents, key=len)] if parents else svc["name"]


def detect_services(pages: list[dict], links: list[dict], *, home_path: str, site_name: str, domain: str,
                    gsc_queries: list[str] | None = None, places: list[str] | None = None) -> list[dict]:
    """pages: [{url, title, h1, headings:[{level,text}] or [str], jsonld, depth}], links: [{source_url, target_url, anchor}] (internal).
    Returns detected services sorted by confidence: [{name, confidence, sources, evidence:[{url, where, snippet}], primary_suggested}]."""
    brand = _brand_words(site_name, domain)
    place_words = {w for p in places or [] for w in re.findall(r"[a-z]+", p.lower())}
    by_url = {p["url"].rstrip("/").lower(): p for p in pages}
    home = min(pages, key=lambda p: (len((urlsplit(p["url"]).path or "/").strip("/")), p.get("depth") or 0)) if pages else None
    found: list[dict] = []
    shop = has_shop(pages, links)  # extra evidence for generic /category/ folders (a store vs a blog archive)

    def add(name: str, source: str, url: str | None, where: str, snippet: str, page: str | None = None, kind: str | None = None) -> None:
        n = _clean(name)
        if usable(n, brand):
            found.append({"name": n, "source": source, "url": url, "where": where, "snippet": snippet[:200], "page": page,
                          "kind": kind or kind_from_url(page or url if source != "homepage_section" else None, shop)})

    # 1. structured data
    for p in pages:
        for b in p.get("jsonld") or []:
            for k in ("makesOffer", "hasOfferCatalog", "availableService", "medicalSpecialty"):
                vals = b.get(k) if isinstance(b, dict) and isinstance(b.get(k), list) else [b.get(k) if isinstance(b, dict) else None]
                for v in vals:
                    entries = v["itemListElement"] if isinstance(v, dict) and isinstance(v.get("itemListElement"), list) else [v]
                    for x in entries:
                        x = x.get("itemOffered") if isinstance(x, dict) and isinstance(x.get("itemOffered"), dict) else x
                        name = x.get("name") if isinstance(x, dict) else x
                        if isinstance(name, str):
                            add(name, "schema", p["url"], f"JSON-LD {k}", name)
    # products, software and menus declared in structured data (a shop's few product lines, an app, a restaurant's cuisine / menu sections)
    product_names: dict[str, str] = {}
    for p in pages:
        for b in p.get("jsonld") or []:
            if not isinstance(b, dict):
                continue
            types = {str(t).lower() for t in (b.get("@type") if isinstance(b.get("@type"), list) else [b.get("@type")]) if t}
            if types & {"product", "productgroup"} and isinstance(b.get("name"), str):
                product_names.setdefault(b["name"], p["url"])
            if types & SOFTWARE_TYPES:
                if isinstance(b.get("applicationCategory"), str) and not b["applicationCategory"].lower().endswith("application"):
                    add(b["applicationCategory"], "schema", p["url"], "JSON-LD applicationCategory", b["applicationCategory"], kind="software")
                feats = b.get("featureList")
                for f in (feats if isinstance(feats, list) else str(feats or "").split(",")):
                    if isinstance(f, str) and 1 <= len(f.split()) <= 5:
                        add(f, "schema", p["url"], "JSON-LD featureList", f, kind="software_feature")
            cuisines = b.get("servesCuisine")
            for c in (cuisines if isinstance(cuisines, list) else [cuisines]):
                if isinstance(c, str):
                    add(c, "schema", p["url"], "JSON-LD servesCuisine", c, kind="menu")
            menu = b.get("hasMenu")
            for sec in (menu.get("hasMenuSection") or [] if isinstance(menu, dict) else []):
                if isinstance(sec, dict) and isinstance(sec.get("name"), str):
                    add(sec["name"], "schema", p["url"], "JSON-LD hasMenuSection", sec["name"], kind="menu")
    if 0 < len(product_names) <= 15:  # a catalogue of thousands of products is described by its categories, not by every product
        for name, url in product_names.items():
            add(name, "schema", url, "JSON-LD Product", name, kind="product")
    # which pages are dedicated, non-article business pages
    kinds = {}
    for p in pages:
        cls = page_types.classify(p["url"], p.get("title"), p.get("h1"), home_path=home_path)
        kinds[p["url"].rstrip("/").lower()] = cls["type"]

    def dedicated(url: str) -> bool:
        t = kinds.get(url.rstrip("/").lower())
        p = by_url.get(url.rstrip("/").lower())
        if p is None or t in page_types.ARCHIVES or t in ("default_content", "static", "search", "blog_post", "homepage", "location"):
            return False
        segs = [s for s in (urlsplit(url).path or "/").lower().split("/") if s]
        types = {str(t).lower() for b in p.get("jsonld") or [] if isinstance(b, dict)
                 for t in (b.get("@type") if isinstance(b.get("@type"), list) else [b.get("@type")]) if t}
        if types & ARTICLE_TYPES or (p.get("words") is not None and p["words"] < MIN_SERVICE_WORDS):
            return False
        return not (segs and segs[0] in {"blog", "news", "articles", "article", "posts", "insights", "resources", "author", "tag", "category"}) \
            and not comp.is_article(p.get("title") or "")
    # 2. site-wide menu: link text that appears on many pages and points to a dedicated page
    n_pages = max(1, len({lk["source_url"] for lk in links}))
    anchor_pages: dict[tuple[str, str], set[str]] = defaultdict(set)
    for lk in links:
        a = _clean(lk.get("anchor"))
        if a and lk.get("target_url"):
            anchor_pages[(a, lk["target_url"].split("#")[0].rstrip("/").lower())].add(lk["source_url"])
    for (a, target), srcs in anchor_pages.items():
        share = len(srcs) / n_pages
        if (share >= 0.3 or len(srcs) >= 3 and n_pages <= 8) and target in by_url and (dedicated(target) or kind_from_url(target, shop)):
            # shop categories, feature pages and menus are often short listing pages: their folder says what they are
            add(a, "menu", by_url[target]["url"], "menu link text", f"“{a}” links to this page from {len(srcs)} of {n_pages} pages", page=target)
    # 3. homepage services section
    if home is not None:
        heads = [h if isinstance(h, dict) else {"level": 3, "text": h} for h in home.get("headings") or []]
        in_section, sec_level = False, 0
        for h in heads[:80]:
            text, lvl = _clean(h.get("text")), int(h.get("level") or 3)
            if SECTION_HEAD.search(text) and len(text.split()) <= 6:
                in_section, sec_level = True, lvl
                continue
            # the section is the headings *under* its title: a heading at the title's level (or higher) or a stop word ends it
            if in_section and (SECTION_STOP.search(text) or lvl <= sec_level):
                in_section = False
                continue
            if in_section:
                add(text, "homepage_section", home["url"], f"homepage heading under a services section (H{lvl})", text)
    # 3b. subscription / pricing plans: short headings next to prices on the pricing page (compared later, never searched for)
    for p in pages:
        if PLAN_PAGE.match(urlsplit(p["url"]).path or "") and len(PRICE.findall(p.get("text") or "")) >= 2:
            for h in [h if isinstance(h, dict) else {"text": h} for h in p.get("headings") or []][:30]:
                t = _clean(h.get("text"))
                if 1 <= len(t.split()) <= 3 and not PRICE.search(t) and not re.search(r"\b(faq|pricing|plans?|compare|questions)\b", t, re.I):
                    add(t, "pricing", p["url"], "plan heading on the pricing page", t, kind="plan")
    # 4. dedicated page title / H1
    for p in pages:
        if dedicated(p["url"]) and (p.get("depth") or 0) <= 3:
            name = strip_brand(p.get("h1") or "", brand) if p.get("h1") and len((p.get("h1") or "").split()) <= 7 else strip_brand(p.get("title") or "", brand)
            add(name, "page_heading", p["url"], "H1" if p.get("h1") and name in (p.get("h1") or "") else "title", p.get("h1") or p.get("title") or "",
                page=p["url"].rstrip("/").lower())
    # merge by meaning: same words, the same target page, or an acronym ("SEO" == "Search Engine Optimization (SEO)")
    groups: list[dict] = []
    for f in found:
        k = key(f["name"], place_words | brand)
        ac = acronym(f["name"])
        bare = bare_acronym(f["name"])
        ini = initials(f["name"])
        g = next((g for g in groups if k == g["key"] or (f["page"] and f["page"] == g.get("page") and f["source"] in ("menu", "page_heading")
                                                         and g["sources"] & {"menu", "page_heading"})
                  or (ac and frozenset({stem(ac)}) == g["key"]) or (g.get("acronym") and frozenset({stem(g["acronym"])}) == k)
                  # synonyms: "SEO" == "Search Engine Optimization", "PPC Management" == "Pay Per Click" (initials of the words)
                  or (bare and bare in g["initials"] and _single(k)) or (ini & g["bare"] and _single(g["key"]))), None)
        if g is None:
            g = {"key": k, "names": Counter(), "sources": set(), "evidence": [], "page": f["page"], "acronym": ac, "initials": set(), "bare": set(),
                 "kinds": Counter()}
            groups.append(g)
        g["initials"] |= ini
        if bare:
            g["bare"].add(bare)
        g["names"][(f["source"], f["name"])] += 1
        g["kinds"][f.get("kind") or "service"] += 1  # every finding votes: one stray folder does not relabel a service
        g["sources"].add(f["source"])
        g["page"] = g["page"] or f["page"]
        g["acronym"] = g["acronym"] or ac
        ev = {"url": f["url"], "where": f["where"], "snippet": f["snippet"]}
        if ev not in g["evidence"]:
            g["evidence"].append(ev)
    queries = [q.lower() for q in gsc_queries or []]
    out = []
    for g in groups:
        conf = max(BASE[s] for s in g["sources"]) + 0.1 * min(2, len(g["sources"]) - 1)
        stems = g["key"]
        if queries and any(stems <= {stem(w) for w in re.findall(r"[a-z0-9]+", q)} for q in queries[:300]):
            conf += 0.05
        conf = round(min(0.95, conf), 2)
        if conf < MIN_CONFIDENCE:
            continue
        # the clearest name: a menu label or schema name first, then the shortest heading
        order = {"schema": 0, "menu": 1, "homepage_section": 2, "pricing": 3, "page_heading": 4}
        name = sorted(g["names"], key=lambda sn: (order[sn[0]], len(sn[1])))[0][1]
        originals = list(dict.fromkeys(n for _s, n in g["names"]))
        svc = {"name": name, "normalized": normalized(name), "original": originals[0] if originals else name, "variants": originals[:5],
               "method": "rule-based detection from the crawled pages (" + ", ".join(SOURCE_LABEL[s] for s in sorted(g["sources"], key=lambda s: order[s])) + ")",
               "source_url": g["evidence"][0]["url"] if g["evidence"] else None,
               "confidence": conf, "sources": sorted(g["sources"], key=lambda s: order[s]),
               "source_labels": [SOURCE_LABEL[s] for s in sorted(g["sources"], key=lambda s: order[s])],
               "evidence": g["evidence"][:5], "page": g["evidence"][0]["url"] if g["page"] is None else by_url.get(g["page"], {}).get("url"),
               "primary_suggested": bool(g["page"]) and len(g["sources"]) >= 2 and conf >= 0.75,
               "kind": _vote_kind(g["kinds"], kind_from_url(g["page"], shop))}
        svc["kind_label"] = KINDS[svc["kind"]]
        dpage = by_url.get(g["page"]) if g["page"] else None
        svc["verification"] = verification(svc, dpage, bool(dpage) and dedicated(dpage["url"]), g["key"])
        svc["status"] = svc["verification"]["status"]
        out.append(svc)
    # a primary candidate is a well-supported service with its own page that is not a sub-page of another detected service page
    paths = {urlsplit(s["page"]).path.rstrip("/") + "/" for s in out if s["page"] and s["page"] != (home or {}).get("url")}
    for s in out:
        sp = urlsplit(s["page"]).path.rstrip("/") + "/" if s["page"] else ""
        if s["primary_suggested"] and any(sp != q and sp.startswith(q) and q != "/" for q in paths):
            s["primary_suggested"] = False
    name_of_path = {urlsplit(s["page"]).path.rstrip("/") + "/": s["name"] for s in out
                    if s["page"] and s["status"] == "verified" and s["page"] != (home or {}).get("url")}
    for s in out:
        s["category"] = category_for(s, out, name_of_path)
    out.sort(key=lambda s: (s["status"] != "verified", -s["confidence"], s["name"].lower()))
    return out[:40]


# ------------------------------------------------------------------------------------------------- locations
def detect_locations(pages: list[dict], *, home_path: str) -> list[dict]:
    """Addresses and service areas stated on the site: JSON-LD address / areaServed, a postal address in the text of contact-like
    pages, and a place repeated in page titles ("... in Springfield"). Detected only: the owner verifies them."""
    out: dict[str, dict] = {}

    def add(label: str, value: str, conf: float, url: str, where: str, snippet: str, parts: dict | None = None) -> None:
        v = _clean(value)
        if not v:
            return
        k = f"{label}|{v.lower()}"
        cur = out.setdefault(k, {"label": label, "value": v, "confidence": conf, "evidence": [], "parts": parts or {}})
        cur["confidence"] = round(min(0.95, max(cur["confidence"], conf) + (0.05 if cur["evidence"] else 0)), 2)
        if len(cur["evidence"]) < 5:
            cur["evidence"].append({"url": url, "where": where, "snippet": snippet[:200]})
    for p in pages:
        for b in p.get("jsonld") or []:
            if not isinstance(b, dict):
                continue
            addrs = b.get("address") if isinstance(b.get("address"), list) else [b.get("address")]
            for a in addrs:
                if isinstance(a, dict):
                    parts = {k: str(a.get(k)).strip() for k in ("streetAddress", "addressLocality", "addressRegion", "postalCode", "addressCountry")
                             if isinstance(a.get(k), str | int) and str(a.get(k)).strip()}
                    if parts:
                        add("Address", ", ".join(parts.values()), 0.8, p["url"], "JSON-LD address", ", ".join(parts.values()),
                            {"city": parts.get("addressLocality"), "region": parts.get("addressRegion"), "country": parts.get("addressCountry")})
            areas = b.get("areaServed") if isinstance(b.get("areaServed"), list) else [b.get("areaServed")]
            for a in areas:
                name = a.get("name") if isinstance(a, dict) else a
                if isinstance(name, str) and name.strip():
                    add("Service area", name, 0.75, p["url"], "JSON-LD areaServed", name)
        path = (urlsplit(p["url"]).path or "/").lower()
        if re.search(r"contact|about|location|find-us|visit", path) or path.rstrip("/") == home_path.rstrip("/"):
            for m in US_ADDRESS.finditer(p.get("text") or ""):
                city, region, zip_ = m.groups()
                if city.split()[-1] not in NOT_PLACES:
                    add("Address", f"{city}, {region} {zip_}", 0.6, p["url"], "address in the page text", m.group(0),
                        {"city": city, "region": region, "country": None})
    titles = Counter()
    where: dict[str, str] = {}
    for p in pages:
        for t in (p.get("title"), p.get("h1")):
            for m in TITLE_PLACE.finditer(t or ""):
                place = m.group(1)
                if place.split()[0] not in NOT_PLACES:
                    titles[place] += 1
                    where.setdefault(place, p["url"])
    for place, n in titles.most_common(3):
        if n >= 2:
            add("Service area", place, 0.5 if n < 4 else 0.55, where[place], f"named in {n} page titles or headings", f"“… in {place}” ({n} pages)")
    return sorted(out.values(), key=lambda x: -x["confidence"])[:12]


def from_crawl(db, site, crawl_id: int | None = None) -> dict[str, Any]:
    """Run both detections on the latest own crawl (or ``crawl_id``). Read-only."""
    from sqlalchemy import select

    from ..api.deps import latest_crawl
    from ..models import GscRow, Link, Page
    from . import site_profile, site_scope

    crawl = latest_crawl(db, site.id) if crawl_id is None else None
    cid = crawl_id or (crawl.id if crawl else None)
    if cid is None:
        return {"crawl_id": None, "services": [], "locations": [], "pages": 0, "business_model": business_model.from_website([], [], [])}
    owns = site_scope.matcher(db, site)
    rows = [p for p in db.scalars(select(Page).where(Page.crawl_id == cid, Page.is_html.is_(True), Page.status_code == 200)
                                  .order_by(Page.pagerank.desc()).limit(site_profile.MAX_PAGES)) if owns(p.url)]
    pages = [{"url": p.url, "title": p.title or "", "h1": p.h1 or "", "depth": p.depth, "text": p.text or "", "words": p.word_count,
              "headings": [h for h in (p.data or {}).get("headings") or [] if isinstance(h, dict)][:80],
              "jsonld": site_profile._jsonld_blocks(p.data or {})} for p in rows]
    urls = {p["url"] for p in pages}
    links = [{"source_url": s, "target_url": t, "anchor": a} for s, t, a in db.execute(
        select(Link.source_url, Link.target_url, Link.anchor).where(Link.crawl_id == cid, Link.is_internal.is_(True), Link.kind == "a",
                                                                    Link.anchor.isnot(None))) if s in urls]
    queries = [q for (q,) in db.execute(select(GscRow.query).where(GscRow.site_id == site.id, GscRow.dataset == "query_page",
                                                                    GscRow.query.isnot(None)).distinct().limit(400))]
    hp = site_scope.path_prefix(site.url)
    locs = detect_locations(pages, home_path=hp)
    places = [loc_["parts"].get("city") or loc_["value"] for loc_ in locs if loc_["label"] in ("Address", "Service area")]
    from ..crawler.urls import registrable_domain

    services = detect_services(pages, links, home_path=hp, site_name=site.name, domain=registrable_domain(urlsplit(site.url).hostname or ""),
                               gsc_queries=queries, places=places)
    model = business_model.from_website(pages, links, services, home_path=hp)  # the same crawl: nothing is fetched again
    return {"crawl_id": cid, "services": services, "locations": locs, "pages": len(pages), "business_model": model}
