"""Relevance of one search result to a project's search, before anything is called a competitor or an opportunity.

``analyzer.clean_results`` only makes result URLs valid and unique. This module decides whether a result is *about* the search:
it compares the result's title, snippet and URL with the searched query, the project's verified services and its target market
(the saved SEO market: cities / region / country), checks that the result fits the search intent, and names what kind of
result it is (service provider, directory, informational page, news, social platform, own site).

Everything is explainable: each result gets the four component scores, a category and the reasons. Missing evidence is never
counted as a pass: a result that does not show its location scores 0 for location and is not called local; a component that
cannot be assessed (no verified services, no target places) is left out of the maximum instead.

Two thresholds decide categories, both shares of the search's distinctive topic words (location and provider words such as
"services" or "agency" are not topic words; spelled-out synonyms count, e.g. "search engine optimization" for "seo"):
- below ONE_THIRD (fewer than one in three topic words): the result is not about the search -> irrelevant;
- at least TWO_THIRDS (two of three, both of two, the only one): the result is about the search -> it can be a direct competitor.
They are the same cut-offs ``insight.classify`` uses for the SERP Analyzer, so both screens agree.

Only search-result data (title, snippet, URL) is used here: a page is never fetched. A direct competitor found this way is a
"SERP competitor"; the Competitors page still verifies businesses on their own websites (``services.competitors.discover``).
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from ..crawler.urls import registrable_domain
from ..text import content_tokens, stem
from . import insight

ONE_THIRD = 0.34
TWO_THIRDS = 0.67
WEIGHTS = {"query": 40, "service": 25, "location": 20, "intent": 15}  # the search first, then the business's own offer, then market, then fit
CATEGORY_LABEL = {"own": "Your website", "direct_competitor": "Direct competitor", "indirect_competitor": "Indirect competitor",
                  "directory": "Directory or aggregator", "informational": "Informational page", "news": "News article",
                  "social": "Social platform", "irrelevant": "Irrelevant"}
QUALIFIED = ("direct_competitor", "indirect_competitor", "directory", "informational")  # results relevant to the search
COMPETITORS = ("direct_competitor", "indirect_competitor", "directory")  # results competing for the search (directories are SERP competitors only)

# Related phrasing for common service words: a result that says "search engine optimization" is about "seo". Keyed by the word as
# searched; each entry is a phrase whose words must all appear. Generic service vocabulary only, nothing project-specific.
RELATED = {
    "seo": ("search engine optimization", "search engine optimisation", "organic search", "search ranking"),
    "ppc": ("pay per click", "paid search", "google ads", "adwords", "paid advertising"),
    "sem": ("search engine marketing", "paid search"),
    "smm": ("social media marketing",), "cro": ("conversion rate optimization", "conversion rate optimisation"),
    "web": ("website",), "website": ("web site", "web"),
    "design": ("designer", "designers"), "developer": ("development",), "development": ("developer", "developers"),
    "marketing": ("marketer", "marketers", "advertising"), "advertising": ("ads", "marketing"),
    "lawyer": ("attorney", "law firm", "legal"), "attorney": ("lawyer", "law firm", "legal"),
    "dentist": ("dental",), "dental": ("dentist",), "plumber": ("plumbing",), "plumbing": ("plumber",),
    "roofer": ("roofing",), "roofing": ("roofer",), "electrician": ("electrical",), "accountant": ("accounting", "cpa"),
    "accounting": ("accountant", "bookkeeping", "cpa"), "cleaning": ("cleaner", "cleaners"), "repair": ("repairs", "fix"),
    "hvac": ("heating", "air conditioning"), "realtor": ("real estate",), "consultant": ("consulting",), "consulting": ("consultant",),
}
_RELATED = {stem(k): [{stem(t) for t in content_tokens(p)} for p in v] for k, v in RELATED.items()}
SOCIAL_DOMAINS = {"facebook.com", "instagram.com", "linkedin.com", "x.com", "twitter.com", "pinterest.com", "tiktok.com", "youtube.com",
                  "threads.net", "snapchat.com", "vimeo.com", "nextdoor.com"}
FORUM_DOMAINS = {"reddit.com", "quora.com", "stackexchange.com", "stackoverflow.com"}
OFFER = re.compile(r"\b(contact|call|quote|hire|book|schedule|consult(ation|ing)?|get started|free (audit|consultation|estimate|quote)|"
                   r"request|pricing|our services|we (help|offer|provide|specialize)|agency|company|firm|services)\b", re.I)
NEWS_PATH = re.compile(r"/(news|story|stories|press|press-release|\d{4}/\d{2})/", re.I)
# Country names that are also US states, places or common words: never read as "another country" on their own.
AMBIGUOUS_COUNTRIES = {"georgia", "jersey", "chad", "jordan", "turkey", "guinea", "niger", "mali", "togo", "cuba", "panama", "lebanon",
                       "peru", "chile", "china", "india", "wales", "america"}


def _norm(text: str | None) -> str:
    return " " + " ".join(re.findall(r"[a-z0-9]+", (text or "").lower())) + " "


def _stems(text: str | None) -> set[str]:
    return {stem(t) for t in content_tokens(text or "")}


def topic_words(text: str, places: tuple[str, ...] = ()) -> list[str]:
    """Distinctive topic stems of a query or service: no location words, no provider nouns ("services", "agency")."""
    parts = insight.keyword_parts(text, places)
    words = [s for s in parts["core"] if s not in insight.MODIFIER_STEMS]
    return words or list(parts["core"])


def topic_share(words: list[str], text: str | None) -> tuple[float | None, list[str], list[str]]:
    """(share of ``words`` present, present, missing). A word counts when its stem, a word starting with it ("website" for "web")
    or every word of one of its related phrases appears."""
    if not words:
        return None, [], []
    have = _stems(text)
    found, missing = [], []
    for w in words:
        ok = w in have or (len(w) >= 3 and any(h.startswith(w) for h in have)) or any(p <= have for p in _RELATED.get(w, ()))
        (found if ok else missing).append(w)
    return round(len(found) / len(words), 2), found, missing


def context(query: str, *, services: list[str] | tuple = (), places: list[str] | tuple = (), region: str | None = None,
            region_name: str | None = None, country: str | None = None, country_name: str | None = None, lang: str | None = None,
            intent: str | None = None, own_domain: str | None = None, known_competitors: set[str] | None = None) -> dict:
    """Everything a result is compared with. ``places`` are the target market's place names (lower case), never the user's location."""
    places_t = tuple(p.lower() for p in places if p)
    names = {k: v.lower() for k, v in _country_names().items()}
    return {"query": query, "query_words": topic_words(query, places_t),
            "services": [(s, topic_words(s, places_t)) for s in services if s],
            "places": places_t, "region": (region or "").upper() or None, "region_name": (region_name or "").lower() or None,
            "country": (country or "").lower() or None, "country_name": (country_name or names.get((country or "").lower(), "")).lower() or None,
            "lang": (lang or "").lower() or None, "intent": intent, "own_domain": own_domain, "known": set(known_competitors or ())}


def _country_names() -> dict[str, str]:
    from ..services.market import COUNTRY_NAMES
    return COUNTRY_NAMES


def _cctld_country(host: str) -> str | None:
    from ..services.market import CCTLD
    return CCTLD.get(host.rsplit(".", 1)[-1]) if "." in host else None


def location(url: str, text: str, ctx: dict) -> dict:
    """Where the result says it is for. status: match (a target place), region (the target state / region only), other_location (a
    different city or state), foreign (another country's domain, country name or script), not_stated, or not_assessed."""
    host = (urlsplit(url).hostname or "").lower()
    low = _norm(text + " " + host.replace(".", " ") + " " + (urlsplit(url).path or "").replace("-", " ").replace("/", " "))
    places = ctx["places"]
    hit = next((p for p in places if f" {_norm(p).strip()} " in low), None)
    if hit:
        return {"status": "match", "place": hit, "reason": f"names the target market ({hit.title()})"}
    region = ctx["region_name"] and f" {ctx['region_name']} " in low or (ctx["region"] and re.search(rf"(,\s*|\b){ctx['region']}\b", text or ""))
    letters = re.findall(r"[^\W\d_]", text or "")
    if ctx["lang"] == "en" and len(letters) >= 12 and sum(1 for ch in letters if ord(ch) > 0x24F) / len(letters) > 0.3:
        return {"status": "foreign", "place": None, "reason": "written mostly in a non-Latin script while the market's language is English"}
    tld_country = _cctld_country(host)
    if ctx["country"] and tld_country and tld_country != ctx["country"]:
        return {"status": "foreign", "place": None, "reason": f"a .{host.rsplit('.', 1)[-1]} domain ({_country_names().get(tld_country, tld_country)}) "
                                                              f"while the market is {(ctx['country_name'] or ctx['country']).title()}"}
    market_country = ctx["country_name"] and f" {_norm(ctx['country_name']).strip()} " in low
    if ctx["country"] and not (region or market_country):
        other = next((n for c, n in ((c, _norm(n).strip()) for c, n in _country_names().items())
                      if c != ctx["country"] and n and n not in AMBIGUOUS_COUNTRIES and f" {n} " in low), None)
        if other:
            return {"status": "foreign", "place": None, "reason": f"about another country ({other.title()})"}
    if region:
        return {"status": "region", "place": ctx["region_name"] or ctx["region"],
                "reason": f"names the target state / region ({(ctx['region_name'] or ctx['region']).title()}) but not the target city"}
    if places:
        other_place = next((p for p in insight.CITIES + insight.US_STATES if p not in places and p != ctx["region_name"] and f" {p} " in low), None)
        if other_place:
            return {"status": "other_location", "place": other_place, "reason": f"names another location ({other_place.title()}), not the target market"}
        return {"status": "not_stated", "place": None, "reason": "does not say where it serves (not evidence that it is local)"}
    return {"status": "not_assessed", "place": None, "reason": "the project has no target city or area, so local relevance is not assessed"}


def kind(url: str, title: str, snippet: str, result_type: str | None = None) -> tuple[str, str]:
    """What the result is: service_provider, directory, informational, news, social or unclear, with the reason."""
    from ..services import competitors as comp

    dom = registrable_domain(urlsplit(url).hostname or "")
    if dom in SOCIAL_DOMAINS or result_type in ("social", "video"):
        return "social", f"{dom} is a social or video platform"
    if dom in comp.NEWS_DOMAINS or result_type == "news" or (NEWS_PATH.search(urlsplit(url).path or "") and not OFFER.search(title or "")):
        return "news", f"{dom} publishes news" if dom in comp.NEWS_DOMAINS else "the provider or URL marks it as a news article"
    if dom in FORUM_DOMAINS or dom in comp.DEV_DOMAINS or result_type in ("forum", "academic", "technical", "file"):
        return "informational", f"{dom} is a forum, reference or file result"
    ptype, why = insight.page_type(url, title)
    if ptype == "directory" or comp.directory_detect.is_known(dom):
        return "directory", why if ptype == "directory" else f"{dom} is a directory, marketplace or review site"
    if ptype == "article":
        return "informational", why
    if ptype in ("service", "homepage", "transactional"):
        return "service_provider", why
    if OFFER.search(f"{title} {snippet}"):
        return "service_provider", "the title or snippet offers a service (contact, quote, services, agency...)"
    return "unclear", "no sign in the title, snippet or URL that it offers anything or explains the topic"


def evaluate(result: dict, ctx: dict) -> dict:
    """The relevance record for one result: score 0-100, its four components, kind, category and reasons."""
    url, title, snippet = result.get("url") or "", result.get("title") or "", result.get("snippet") or ""
    dom = registrable_domain(urlsplit(url).hostname or "")
    path_words = (urlsplit(url).path or "").replace("-", " ").replace("_", " ").replace("/", " ")
    text = f"{title} . {snippet} . {path_words}"
    q_share, q_found, q_missing = topic_share(ctx["query_words"], text)
    svc_best: tuple[float, str | None] = (0.0, None)
    for name, words in ctx["services"]:
        share = topic_share(words, text)[0]
        if share is not None and share > svc_best[0]:
            svc_best = (share, name)
    services_assessed = bool(ctx["services"])
    loc = location(url, f"{title} . {snippet}", ctx)
    k, k_why = kind(url, title, snippet, result.get("result_type"))
    offers = k == "service_provider" and bool(OFFER.search(f"{title} {snippet}"))
    info_search = ctx["intent"] == "informational"
    intent_points = (15 if (k == "informational") else 8 if k == "service_provider" else 0) if info_search else \
        (15 if offers else 8 if k in ("service_provider", "directory") else 0)
    parts = {"query": round(WEIGHTS["query"] * (q_share or 0), 1), "intent": float(intent_points)}
    maxi = {"query": WEIGHTS["query"], "intent": WEIGHTS["intent"]}
    if services_assessed:
        parts["service"] = round(WEIGHTS["service"] * svc_best[0], 1)
        maxi["service"] = WEIGHTS["service"]
    if loc["status"] != "not_assessed":
        parts["location"] = {"match": 20.0, "region": 10.0}.get(loc["status"], 0.0)
        maxi["location"] = WEIGHTS["location"]
    score = round(100 * sum(parts.values()) / sum(maxi.values()))
    reasons = [f"{int(100 * (q_share or 0))}% of the search's topic words appear" + (f" (missing: {', '.join(q_missing)})" if q_missing else ""),
               k_why, loc["reason"]]
    if services_assessed:
        reasons.append(f"matches the verified service “{svc_best[1]}”" if svc_best[0] >= TWO_THIRDS else "does not name one of the verified services")
    known = dom in ctx["known"]
    # category: explicit rules, in this order; the aggregate score only orders results
    if ctx["own_domain"] and dom == ctx["own_domain"]:
        cat, why = "own", "your own website: never a competitor"
    elif q_share is not None and q_share < ONE_THIRD:
        cat, why = "irrelevant", f"not about the search: only {int(100 * q_share)}% of its topic words appear in the title, snippet or URL"
    elif loc["status"] == "foreign":
        cat, why = "irrelevant", f"outside the target market: {loc['reason']}"
    elif k == "social":
        cat, why = "social", k_why
    elif k == "news":
        cat, why = "news", k_why
    elif k == "directory":
        cat, why = "directory", f"{k_why}: it competes for the search but is not a business competitor"
    elif k == "informational":
        cat, why = "informational", f"{k_why}: it explains the topic, it does not offer the service"
    elif k == "unclear":
        cat, why = "irrelevant", k_why
    elif services_assessed and svc_best[0] < TWO_THIRDS:
        cat, why = "indirect_competitor", "a business page, but it does not name one of the verified services (a related offer)"
    elif (q_share or 0) < TWO_THIRDS:
        cat, why = "indirect_competitor", "a business page that only partly matches the search"
    elif loc["status"] == "other_location":
        cat, why = "indirect_competitor", f"offers the service but {loc['reason']}"
    elif loc["status"] in ("not_stated", "region") and not known:
        cat, why = "indirect_competitor", f"offers the service but {loc['reason']}; verify its market on the Competitors page"
    else:
        cat = "direct_competitor"
        why = ("offers the searched service" + (f" in {loc['place'].title()}" if loc["status"] == "match" else "")
               + ("; also a saved competitor" if known else "") + (" (location confirmed by the saved competitor record)" if known and loc["status"] != "match" else ""))
    return {"score": score, "parts": parts, "max": maxi, "kind": k, "category": cat, "category_label": CATEGORY_LABEL[cat], "category_reason": why,
            "query_match": q_share, "service_match": svc_best[1] if svc_best[0] >= TWO_THIRDS else None, "location": loc["status"],
            "offers_service": True if offers and cat == "direct_competitor" else False if k in ("informational", "news", "social", "directory") else None,
            "known_competitor": known, "qualified": cat in QUALIFIED, "reasons": reasons,
            "method": "Rule-based, from the result's title, snippet and URL only (the page was not fetched)."}


def evaluate_all(results: list[dict], ctx: dict) -> list[dict]:
    """Every result with its relevance record; the input list is not changed and nothing is dropped."""
    return [{**r, "relevance_check": evaluate(r, ctx)} for r in results]
