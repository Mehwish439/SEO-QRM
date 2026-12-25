"""Link-opportunity discovery with the configured search provider (SearXNG), plus page checks through the SSRF-safe fetcher.

Queries are built only from this project's own data (Business Profile / website services, business categories, the saved target
market, the brand and its verified competitors). Every result is discovery evidence: a prospect stores the search query, result and
provider it came from. A prospect only says a link exists ("link seen") when QRM fetched that page and found the link on it.

Prospects are de-duplicated per (domain, category). A re-run adds evidence and refreshes QRM's own fields but never changes a person's
outreach status, notes or contact details. Nothing here contacts anybody.
"""
from __future__ import annotations

import asyncio
import re
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..audit.page_checks import THIN_WORDS
from ..crawler.fetcher import Fetcher
from ..crawler.parser import parse_html
from ..crawler.urls import registrable_domain, strip_www
from ..db import session_scope
from ..intelligence import pages as page_types
from ..models import Backlink, Job, LinkProspect, LinkProspectEvent, Page, Site, utcnow
from ..serp import relevance
from . import directory_detect

KIND = "backlink_discovery"
CATEGORIES = {
    "industry_publications": "Industry publication", "relevant_blogs": "Relevant blog", "resource_pages": "Resource page",
    "associations": "Professional association", "partnerships": "Relevant partnership", "guest_contribution": "Guest contribution",
    "unlinked_mentions": "Unlinked brand mention", "broken_links": "Broken-link replacement", "competitor_gap": "Competitor backlink gap",
    "local_organizations": "Local organization or publication",
}
BASE_SCORE = {"unlinked_mentions": 25, "broken_links": 22, "competitor_gap": 18, "resource_pages": 18, "associations": 15, "local_organizations": 15,
              "partnerships": 13, "guest_contribution": 12, "industry_publications": 10, "relevant_blogs": 10}
EFFORT = {"unlinked_mentions": "low", "resource_pages": "low", "broken_links": "medium", "associations": "medium", "partnerships": "medium",
          "local_organizations": "medium", "competitor_gap": "medium", "relevant_blogs": "medium", "guest_contribution": "high", "industry_publications": "high"}
APPROACH = {
    "unlinked_mentions": "The page already mentions the business without linking. Ask the page owner whether they would add a link to the page named.",
    "broken_links": "The page links to a page that no longer works. Offer your relevant page as a replacement for the broken link.",
    "competitor_gap": "This site appears to link to a competitor. Review what it links to and whether your page offers the same or better value before asking.",
    "resource_pages": "A curated list of resources. Suggest your page if it genuinely helps the list's readers.",
    "associations": "Check the membership or listing criteria. Join or apply only if the business qualifies.",
    "partnerships": "Look for an existing business relationship (supplier, client, partner) that could reference your work.",
    "guest_contribution": "Read the contribution guidelines and pitch a useful, original article idea. Do not offer payment for links.",
    "industry_publications": "Offer expert commentary, data or a story that is newsworthy for the publication's readers.",
    "relevant_blogs": "Build a relationship first (comment, share). Offer a resource or insight relevant to the blog's topic.",
    "local_organizations": "Check for sponsorships, events, member listings or local news that relate to the business.",
}
EXCLUDE_DOMAINS = set(directory_detect.SOCIAL) | {
    "google.com", "bing.com", "duckduckgo.com", "yahoo.com", "wikipedia.org", "wikimedia.org", "amazon.com", "ebay.com", "reddit.com",
    "quora.com", "medium.com", "github.com", "stackoverflow.com", "apple.com", "microsoft.com", "wordpress.com", "blogspot.com",
}
# Never link opportunities: sites that sell link placements (QRM never buys links), classified-ads sites, and contact-data /
# people-search brokers. Matched on the registrable domain; classified sites by brand label, since they run one domain per country.
PAID_LINK_DOMAINS = {
    "adsy.com", "linkpanda.com", "collaborator.pro", "whitepress.com", "getfluence.com", "prposting.com", "linksmanagement.com", "seoclerks.com",
    "fiverr.com", "legiit.com", "icopify.co", "accessily.com", "rhinorank.io", "loganix.com", "authority.builders",
}
CLASSIFIED_LABELS = {"olx", "craigslist", "gumtree", "kijiji", "quikr", "avito", "leboncoin", "mercadolibre", "subito", "marktplaats", "dubizzle",
                     "jiji", "locanto", "adpost", "oodle", "geebo", "milanuncios", "wallapop", "willhaben", "sahibinden", "bazos"}
CONTACT_DATA_DOMAINS = {
    "rocketreach.co", "rocketreach.com", "zoominfo.com", "apollo.io", "lusha.com", "signalhire.com", "contactout.com", "hunter.io", "leadiq.com",
    "seamless.ai", "uplead.com", "adapt.io", "datanyze.com", "snov.io", "clearbit.com", "kaspr.io", "cognism.com", "lead411.com", "getprospect.com",
    "voilanorbert.com", "skrapp.io", "anymailfinder.com", "spokeo.com", "whitepages.com", "beenverified.com", "truepeoplesearch.com",
    "fastpeoplesearch.com", "emailformat.com",
}
PAID_LINK_TEXT = re.compile(r"\b(?:buy|purchase|order)\s+(?:high[- ]quality\s+|dofollow\s+|do-follow\s+|guest\s+|sponsored\s+)?"
                            r"(?:backlinks?|links|guest\s+posts?|sponsored\s+posts?|link\s+placements?)\b|\bsponsored\s+post\s+marketplace\b|"
                            r"\bprice\s+per\s+(?:post|link|article)\b|\bpaid\s+guest\s+posts?\b", re.I)
# Business-data / company-profile databases (profiles of companies, not editorial pages): never link opportunities.
COMPANY_DATA_DOMAINS = {"dnb.com", "opencorporates.com", "bizapedia.com", "crunchbase.com", "buzzfile.com", "corporationwiki.com", "owler.com",
                        "pitchbook.com", "cbinsights.com", "craft.co", "bizstanding.com", "companiesmarketcap.com"}
COMPANY_PROFILE_PATH = re.compile(r"/profiles?/compan(?:y|ies)/|/(?:company|organization|organisation)-profile/", re.I)
# Link farms, link exchanges and link-submission pages.
# Strong signals only: "submit your site" alone is common on genuine resource pages that accept suggestions, which stay opportunities.
LINK_FARM_TEXT = re.compile(r"\blink\s+exchanges?\b|\breciprocal\s+links?\b|\bfree\s+(?:directory|link)\s+submissions?\b|\bpost\s+your\s+links?\b|"
                            r"\blink\s+farms?\b", re.I)
# Pages that are never suggested as the target of a link: archives (author, tag, category, date), paginated listings, internal search
# results (also recognised by the app's own page classifier, page_types.ARCHIVES) and pages under THIN_WORDS words.
ARCHIVE_PAGE = re.compile(r"/(?:author|authors|tag|tags)/|/page/\d+/?$|[?&](?:paged?|p|s)=|/search(?:/|$)", re.I)
MAX_QUERIES = 24
FETCH_LIMIT = 30
COMPETITORS_PER_RUN = 4  # rotated across runs (see run()), so every verified competitor is searched in turn
BROKEN_CHECK_PAGES = 4
BROKEN_CHECK_LINKS = 12
MAX_EVIDENCE = 12


# ----------------------------------------------------------------------------- brand and competitor names
_LEGAL_SUFFIX = re.compile(r"[,\s]+(?:llc|l\.l\.c\.|inc\.?|ltd\.?|limited|corp\.?|co\.?|gmbh|plc|pty)\s*$", re.I)


def _clean_name(name: str) -> str:
    return _LEGAL_SUFFIX.sub("", re.sub(r"[®™©]", "", name or "")).strip(" ,.-")


def distinctive(name: str) -> bool:
    """Whether a name is specific enough to identify the business by itself in page text. Short names and acronyms ("QRM") are not:
    many unrelated organisations share them."""
    n = _clean_name(name)
    letters = re.sub(r"[^A-Za-z0-9]", "", n)
    return len(letters) >= 6 and not (n.isupper() and " " not in n)


def brand_terms(inp: dict) -> list[str]:
    """Terms that identify this business in page text: the domain, its name label when distinctive, and distinctive business names
    (Business Profile, site name). An acronym on its own never counts."""
    domain = (inp.get("domain") or "").lower()
    terms = [domain] if domain else []
    label = domain.split(".")[0] if domain else ""
    if len(label) >= 6:
        terms.append(label)
    for n in [*(inp.get("brand_names") or []), inp.get("site_name") or ""]:
        if n and distinctive(n) and _clean_name(n).lower() not in terms:
            terms.append(_clean_name(n).lower())
    return terms


def competitor_terms(domain: str, inp: dict) -> list[str]:
    name = (inp.get("competitor_names") or {}).get(domain) or ""
    label = domain.split(".")[0]
    terms = [domain.lower()] + ([label.lower()] if len(label) >= 6 else [])
    if name and distinctive(name) and _clean_name(name).lower() not in terms:
        terms.append(_clean_name(name).lower())
    return terms


def own_site_title(title: str, terms: list[str]) -> bool:
    """Whether a page title's site-name part ("Request a quote | Search SEO Chicago") is the competitor: its own website under
    another domain, not a third party that could link to you."""
    parts = [x.strip() for x in re.split(r"\s[|–—-]\s", title or "") if x.strip()]
    return len(parts) > 1 and mentions(parts[-1], terms) and len(parts[-1]) <= 60


def mentions(text: str, terms: list[str]) -> bool:
    """Whole-word, case-insensitive match of any term (domains and multi-word names alike)."""
    t = (text or "").lower()
    return any(re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", t) for term in terms if term)


# ----------------------------------------------------------------------------- queries from the project's own data
def build_queries(inp: dict, categories: list[str] | None = None, limit: int = MAX_QUERIES, competitor_offset: int = 0) -> tuple[list[dict], list[str]]:
    """[(query, category, why)] and notes on what could not be built (missing data is said, never guessed). Verified competitors are
    searched COMPETITORS_PER_RUN at a time starting at ``competitor_offset`` (wrapping), so repeated runs cover all of them; a run limited
    to competitor gaps searches as many as the query limit allows."""
    want = set(categories or CATEGORIES)
    services = [s for s in inp.get("services") or [] if isinstance(s, str) and s.strip()][:3]
    industry = next((c for c in inp.get("categories") or [] if isinstance(c, str) and c.strip()), None) or (services[0] if services else None)
    places = [p for p in inp.get("places") or [] if isinstance(p, str) and p.strip()]
    place = places[0] if places else None
    brand = (inp.get("site_name") or "").strip()
    domain = inp.get("domain") or ""
    notes = []
    q: list[dict] = []

    def add(cat: str, text: str, why: str) -> None:
        if cat in want and text and text.lower() not in {x["query"].lower() for x in q}:
            q.append({"query": text, "category": cat, "why": why})

    if domain:
        names = [_clean_name(n) for n in [*(inp.get("brand_names") or []), brand] if n and distinctive(n)]
        for n in list(dict.fromkeys(names))[:1]:
            add("unlinked_mentions", f'"{n}" -site:{domain}', f"Pages naming {n} outside your website")
        add("unlinked_mentions", f'"{domain}" -site:{domain}', f"Pages naming {domain} outside your website")
        short = [n for n in [*(inp.get("brand_names") or []), brand] if n and not distinctive(n)]
        if short and not names and "unlinked_mentions" in want:
            notes.append(f"The business name '{short[0]}' is too short or ambiguous to identify the business in other pages; only {domain} was "
                         "searched for mentions. Add the full business name to the Business Profile to search for it.")
    comps = sorted(inp.get("competitor_domains") or [])
    if comps:
        per_run = min(len(comps), limit) if want == {"competitor_gap"} else min(len(comps), COMPETITORS_PER_RUN)
        start = competitor_offset % len(comps)
        for c in (comps[start:] + comps[:start])[:per_run]:
            add("competitor_gap", f'"{c}" -site:{c}', f"Pages that mention the verified competitor {c}")
    if not services:
        notes.append("No services in the Business Profile or detected on the website: topic-based discovery (publications, blogs, resource pages, "
                     "associations, guest contributions) cannot run. Build the Business Profile first.")
    for s in services[:2]:
        add("resource_pages", f"{s} resources", f"Resource lists about {s}")
        add("relevant_blogs", f"{s} blog", f"Blogs writing about {s}")
    if industry:
        add("industry_publications", f"{industry} industry news", f"Publications covering {industry}")
        add("associations", f"{industry} association", f"Associations for {industry}")
        add("guest_contribution", f'{industry} "write for us"', f"Sites in {industry} that accept contributions")
        add("partnerships", f"{industry} partners", f"Partnership pages in {industry}")
    if services:
        add("guest_contribution", f"{services[0]} guest post guidelines", f"Contribution guidelines about {services[0]}")
        add("resource_pages", f"{services[0]} useful links", f"Link lists about {services[0]}")
    if place and industry:
        add("local_organizations", f"{place} business association", f"Business organizations in {place}")
        add("local_organizations", f"{place} {industry} news", f"Local news about {industry} in {place}")
    elif not place:
        notes.append("No target-market location saved: local organizations are not searched.")
    if "competitor_gap" in want and not inp.get("competitor_domains"):
        notes.append("No active verified competitors: competitor backlink gaps cannot be searched. Review competitors first.")
    return q[:limit], notes


# ----------------------------------------------------------------------------- page checks (tests replace fetch_page)
async def fetch_page(url: str) -> dict:
    async with Fetcher(timeout_s=15, retries=1, delay_s=0.2, concurrency=2) as f:
        res = await f.fetch_following(url, max_body=3_000_000)
    if res.status != 200 or not res.is_html:
        return {"ok": False, "status": res.status, "error": res.error or f"HTTP {res.status}"}
    p = await asyncio.to_thread(parse_html, res.body, res.final_url or url, res.headers.get("content-type", ""))
    return {"ok": True, "status": 200, "final_url": res.final_url or url, "title": p.title or "", "text": (p.text or "")[:60000],
            "links": [{"url": lk["url"], "anchor": lk.get("anchor") or "", "nofollow": bool(lk.get("nofollow") or lk.get("sponsored") or lk.get("ugc"))}
                      for lk in p.links if lk.get("kind", "a") == "a"][:2000]}


async def link_status(urls: list[str]) -> dict[str, int | None]:
    """HTTP status of outbound links (a definite 404/410-style answer counts as broken; network errors stay unknown)."""
    out: dict[str, int | None] = {}
    async with Fetcher(timeout_s=10, retries=0, delay_s=0.2, concurrency=4) as f:
        async def one(u: str) -> None:
            try:
                r = await f.fetch_following(u, method="GET", max_body=200_000)
                out[u] = r.status
            except Exception:  # noqa: BLE001 - unknown, never counted as broken
                out[u] = None
        await asyncio.gather(*(one(u) for u in urls))
    return out


def _host(url: str) -> str:
    return strip_www((urlsplit(url).hostname or "").lower())


def _dom(url: str) -> str:
    h = _host(url)
    return registrable_domain(h) or h


def _excluded(domain: str, inp: dict) -> str | None:
    if not domain:
        return "no domain"
    if domain == inp.get("domain"):
        return "your own website"
    if domain in (inp.get("competitor_domains") or set()):
        return "a verified competitor"
    if domain in EXCLUDE_DOMAINS or any(domain.endswith("." + d) for d in EXCLUDE_DOMAINS):
        return "search engine, social network or large platform"
    if domain in PAID_LINK_DOMAINS:
        return "sells link placements (QRM never buys links)"
    if domain.split(".")[0] in CLASSIFIED_LABELS:
        return "classified-ads site"
    if domain in CONTACT_DATA_DOMAINS:
        return "contact-data / people-search site"
    if domain in COMPANY_DATA_DOMAINS:
        return "business-data / company-profile database"
    if directory_detect.is_known(domain):
        return f"directory / marketplace ({directory_detect.category(domain)})"
    return None


def target_pages(pages: list[dict], words: dict[str, int] | None = None) -> list[dict]:
    """Pages that may be suggested as a link target: never archives, paginated listings, internal search results or default CMS
    content, and (when the crawl measured it) never a thin page under THIN_WORDS words, the homepage excepted."""
    out = []
    for p in pages:
        u = urlsplit(p.get("url") or "")
        if not p.get("url") or ARCHIVE_PAGE.search(u.path + ("?" + u.query if u.query else "")):
            continue
        if p.get("type") in page_types.ARCHIVES or p.get("type") == "default_content":
            continue
        n = (words or {}).get(p["url"])
        if n is not None and n < THIN_WORDS and u.path not in ("", "/"):
            continue
        out.append(p)
    return out


def home_page(pages: list[dict], words: dict[str, int] | None = None) -> str | None:
    ok = target_pages(pages, words)
    home = next((p for p in ok if urlsplit(p["url"]).path in ("", "/")), None)
    return (home or (ok[0] if ok else None) or {}).get("url")


def _match_page(words: set[str], pages: list[dict], page_words: dict[str, int] | None = None) -> tuple[str | None, str]:
    """The best matching page of your website, or none. A service, location, landing or product page needs one shared topic word;
    any other page two, so a single common word never makes an unrelated page the target."""
    best, best_key = None, (0, 0)
    for p in target_pages(pages, page_words):
        have = relevance._stems(" ".join(filter(None, [p.get("title"), p.get("h1")])))  # noqa: SLF001 - shared stemming
        n = len(words & have)
        commercial = p.get("type") in page_types.COMMERCIAL
        if n < (1 if commercial else 2):
            continue
        key = (n, 1 if commercial else 0)
        if key > best_key:
            best, best_key = p, key
    best_n = best_key[0]
    if best is None:
        return None, "No crawled page of your website matches this prospect's topic. Consider whether a suitable page exists before outreach."
    return best["url"], f"Your page '{best.get('title') or best['url']}' shares {best_n} topic word(s) with this prospect."


def score(cat: str, share: float | None, verified: str, n_queries: int, target: bool, domain: str, n_competitors: int = 0,
          already_links: bool = False) -> dict:
    comp = [("Topical relevance", round(min(30, (share or 0) * 30))),
            ("Acquisition potential of this opportunity type", BASE_SCORE.get(cat, 10) + (min(8, 4 * (n_competitors - 1)) if n_competitors > 1 else 0)),
            ("Evidence quality", {"link_seen": 20, "page_checked": 12}.get(verified, 8 if n_queries > 1 else 4)),
            ("A matching page on your website", 10 if target else 0)]
    if domain.endswith((".org", ".edu", ".gov")) or ".gov." in domain or ".edu." in domain or ".ac." in domain:
        comp.append(("Non-commercial domain (.org / .edu / .gov)", 5))
    if EFFORT.get(cat) == "high":
        comp.append(("High effort to acquire", -5))
    if already_links:
        comp.append(("Already links to your website", -15))
    total = max(0, min(100, sum(v for _k, v in comp)))
    conf = "high" if verified == "link_seen" or (verified == "page_checked" and cat in ("unlinked_mentions", "broken_links")) else \
        "medium" if verified == "page_checked" or n_queries > 1 else "low"
    return {"score": total, "priority": "high" if total >= 60 else "medium" if total >= 40 else "low", "confidence": conf,
            "components": [{"factor": k, "points": v} for k, v in comp],
            "basis": "QRM's transparent score. Not a domain authority, traffic or link-value estimate."}


# ----------------------------------------------------------------------------- the job
async def run(ctx, site_id: int, user_id: int, categories: list[str] | None = None, max_queries: int = MAX_QUERIES, fetch_limit: int = FETCH_LIMIT) -> dict:
    from ..serp import analyzer, discovery
    from . import competitors as comp_service
    from . import site_profile
    from .settings_store import get_setting

    ctx.update(0.02, "Loading the business profile, market and competitors", force=True)
    with session_scope() as db:
        site = db.get(Site, site_id)
        inp = discovery.load_inputs(db, site, None, None)
        serp_cfg = get_setting(db, "serp")
        linked_domains = {d for (d,) in db.execute(select(Backlink.source_domain).where(Backlink.site_id == site_id).distinct())}
        prof = site_profile.current(db, site_id)
        inp["brand_names"] = [i["value"] for i in ((prof.profile or {}).get("sections") or {}).get("business", [])
                              if isinstance(i, dict) and i.get("kind") != "rejected" and i.get("label") == "Business name" and isinstance(i.get("value"), str)] \
            if prof is not None else []
        inp["competitor_names"] = {c.domain: c.name for c in comp_service.active_competitors(db, site_id) if c.domain}
        page_words = {u: n for u, n in db.execute(select(Page.url, Page.word_count).where(Page.crawl_id == inp["crawl_id"]))} \
            if inp.get("crawl_id") else {}
        prior_runs = db.scalar(select(func.count()).select_from(Job).where(Job.site_id == site_id, Job.kind == KIND, Job.status == "completed")) or 0
    if serp_cfg.get("provider", "none") == "none":
        raise RuntimeError("No search provider is configured. Set up SearXNG under Search & Trends Data Sources; nothing was searched.")
    queries, notes = build_queries(inp, categories, max_queries, competitor_offset=prior_runs * COMPETITORS_PER_RUN)
    if not queries:
        raise RuntimeError("No discovery query could be built from this project's data. " + " ".join(notes))
    mkt = inp["market"]
    found, status = await discovery.collect(serp_cfg, queries, mkt["country"], mkt["lang"], market_key=inp.get("market_key"),
                                            progress=lambda i, n, q: ctx.update(0.05 + 0.5 * i / max(n, 1), f"Searching {i + 1} of {n}: {q}"))
    if status["searched"] == 0:
        raise RuntimeError(f"The search provider failed before any result: {status['failed']}. No prospects were changed.")
    topic = relevance.topic_words(" ".join(inp["services"][:5] + list(inp.get("categories") or [])[:2]), tuple(inp.get("places") or ()))
    own_terms = brand_terms(inp)
    cands: dict[tuple[str, str], dict] = {}
    excluded: dict[str, int] = {}
    rejected: dict[str, int] = {}  # candidates dropped after QRM read the page

    def drop(bucket: dict, why: str) -> None:
        bucket[why] = bucket.get(why, 0) + 1
    for q in queries:
        res = found.get(q["query"]) or {}
        for r in res.get("results") or []:
            url = r.get("url") or ""
            d = _dom(url)
            why = _excluded(d, inp)
            if why:
                excluded[why] = excluded.get(why, 0) + 1
                continue
            text = " ".join(filter(None, [r.get("title"), r.get("snippet")]))
            share, matched, _ = relevance.topic_share(topic, text)
            cat = q["category"]
            if PAID_LINK_TEXT.search(text):
                drop(excluded, "offers paid links or sponsored posts")
                continue
            if LINK_FARM_TEXT.search(text):
                drop(excluded, "link farm, link exchange or link-submission page")
                continue
            if COMPANY_PROFILE_PATH.search(urlsplit(url).path):
                drop(excluded, "business-data / company-profile page")
                continue
            if cat == "unlinked_mentions" and not mentions(text + " " + url, own_terms):
                drop(excluded, "the result does not name the business")
                continue
            if cat == "competitor_gap":
                terms = competitor_terms(q["query"].split('"')[1], inp)
                if not mentions(text + " " + url, terms):
                    drop(excluded, "the result does not mention the competitor")
                    continue
                if own_site_title(r.get("title") or "", terms):
                    drop(excluded, "the competitor's own website under another domain")
                    continue
            if cat not in ("unlinked_mentions", "competitor_gap") and not matched:
                excluded["no topic overlap with your services"] = excluded.get("no topic overlap with your services", 0) + 1
                continue
            c = cands.setdefault((d, cat), {"domain": d, "category": cat, "url": url, "title": r.get("title") or "", "share": share, "matched": matched,
                                            "evidence": [], "queries": set(), "competitors": set()})
            if (share or 0) > (c["share"] or 0):
                c.update(url=url, title=r.get("title") or "", share=share, matched=matched)
            c["queries"].add(q["query"])
            if cat == "competitor_gap":
                c["competitors"].add(q["query"].split('"')[1])
            c["evidence"].append({"kind": "search_result", "source": "SearXNG discovered" if res.get("provider") == "searxng" else f"{analyzer.PROVIDERS.get(res.get('provider'), res.get('provider'))} search",
                                  "query": q["query"], "url": url, "title": (r.get("title") or "")[:200], "text": (r.get("snippet") or "")[:300],
                                  "at": res.get("collected_at") or utcnow().isoformat(timespec="seconds")})
    order = sorted(cands.values(), key=lambda c: ({"unlinked_mentions": 0, "competitor_gap": 1, "resource_pages": 2}.get(c["category"], 3), -(c["share"] or 0)))
    to_check = order[:fetch_limit]
    ctx.update(0.6, f"Checking {len(to_check)} pages for links and mentions")
    pages: dict[str, dict] = {}
    sem = asyncio.Semaphore(4)

    async def check(c: dict) -> None:
        async with sem:
            try:
                pages[c["url"]] = await fetch_page(c["url"])
            except Exception as exc:  # noqa: BLE001 - one unreachable page never stops the others
                pages[c["url"]] = {"ok": False, "error": type(exc).__name__}
    await asyncio.gather(*(check(c) for c in to_check))
    site_dom = inp["domain"]
    broken: list[dict] = []
    resource_pages = [c for c in to_check if c["category"] == "resource_pages" and pages.get(c["url"], {}).get("ok")][:BROKEN_CHECK_PAGES]
    out_links = {c["url"]: [lk for lk in pages[c["url"]]["links"] if _dom(lk["url"]) not in (c["domain"], site_dom)][:BROKEN_CHECK_LINKS] for c in resource_pages}
    if out_links:
        ctx.update(0.75, "Checking outbound links of resource pages for broken links")
        st = await link_status(sorted({lk["url"] for links in out_links.values() for lk in links}))
        for c in resource_pages:
            dead = [lk for lk in out_links[c["url"]] if (st.get(lk["url"]) or 0) in (404, 410)]
            if dead:
                broken.append({**c, "category": "broken_links", "evidence": c["evidence"] + [
                    {"kind": "broken_link", "source": "Crawler detected", "url": lk["url"], "text": f"Links to {lk['url']} (anchor '{lk['anchor'][:80]}'), "
                     f"which answered HTTP {st[lk['url']]} when QRM checked it.", "at": utcnow().isoformat(timespec="seconds")} for lk in dead[:5]],
                    "dead_anchor": " ".join(lk["anchor"] for lk in dead[:3]), "queries": set(c["queries"]), "competitors": set()})
    verified_links = 0
    finals = []
    for c in order + broken:
        page = pages.get(c["url"])
        verification, links_to_site = "search_result", (True if c["domain"] in linked_domains else None)
        comp_seen: list[str] = []
        if c["domain"] in linked_domains:
            c["evidence"].append({"kind": "dataset", "source": "Backlink data", "text": f"{c['domain']} is already in your stored backlink data.",
                                  "at": utcnow().isoformat(timespec="seconds")})
        if page is not None and not page.get("ok"):
            verification = "unreachable"
        elif page and page.get("ok"):
            verification = "page_checked"
            ours = [lk for lk in page["links"] if _dom(lk["url"]) == site_dom]
            comp_seen = sorted({_dom(lk["url"]) for lk in page["links"] if _dom(lk["url"]) in (inp.get("competitor_domains") or set())})
            links_to_site = bool(ours) or links_to_site or False
            now = utcnow().isoformat(timespec="seconds")
            if ours:
                c["evidence"].append({"kind": "page_check", "source": "Crawler detected", "url": c["url"], "at": now,
                                      "text": f"The page links to your website ({ours[0]['url']}) when QRM fetched it."})
                verified_links += _record_backlink(site_id, c["url"], ours[0], page.get("title"))
            page_text = " ".join([page.get("title") or "", page.get("text") or ""])
            if c["category"] == "competitor_gap":
                if any(own_site_title(page.get("title") or "", competitor_terms(d, inp)) for d in c["competitors"]):
                    drop(rejected, "the fetched page is the competitor's own website under another domain")
                    continue
                named = [d for d in sorted(c["competitors"]) if mentions(page_text, competitor_terms(d, inp))]
                if comp_seen:
                    verification = "link_seen"
                    c["evidence"].append({"kind": "page_check", "source": "Crawler detected", "url": c["url"], "at": now,
                                          "text": f"The page links to {', '.join(comp_seen)} when QRM fetched it."})
                elif named:
                    c["evidence"].append({"kind": "page_check", "source": "Crawler detected", "url": c["url"], "at": now,
                                          "text": f"QRM fetched the page: it names {', '.join(named)} but has no link to it."})
                else:
                    drop(rejected, "the fetched page neither names nor links to the competitor")
                    continue
            elif c["category"] == "unlinked_mentions":
                if mentions(page_text, own_terms):
                    c["evidence"].append({"kind": "page_check", "source": "Crawler detected", "url": c["url"], "at": now,
                                          "text": "The page names your business" + (" and already links to you." if ours else " but has no link to your website.")})
                else:
                    drop(rejected, "the fetched page does not name the business")
                    continue  # the search snippet named the brand, the page itself does not: not an unlinked mention
            else:
                if c["category"] in ("guest_contribution", "partnerships") and PAID_LINK_TEXT.search(page_text[:20000]):
                    drop(rejected, "the fetched page offers paid links or sponsored posts")
                    continue
                if LINK_FARM_TEXT.search(page_text[:20000]):
                    drop(rejected, "the fetched page is a link farm, link exchange or link-submission page")
                    continue
                if not relevance.topic_share(topic, page_text[:20000])[1]:
                    drop(rejected, "the fetched page has no topic overlap with your services")
                    continue
        if c["category"] == "unlinked_mentions" and links_to_site:
            continue  # already a link, recorded as a verified backlink above when seen
        words = relevance._stems(" ".join([c["title"], c.get("dead_anchor", ""), *(e.get("text", "") for e in c["evidence"][:3])]))  # noqa: SLF001
        target, reason = (home_page(inp["pages"], page_words), "Brand mentions are usually linked to the homepage.") \
            if c["category"] == "unlinked_mentions" else _match_page(words, inp["pages"], page_words)
        comps = sorted(set(comp_seen) | c["competitors"])
        sc = score(c["category"], c["share"], verification, len(c["queries"]), bool(target), c["domain"], len(comps), bool(links_to_site))
        finals.append({**c, "verification": verification, "links_to_site": links_to_site, "competitor_domains": comps, "target_url": target,
                       "target_reason": reason, "score": sc})
    ctx.update(0.9, f"Saving {len(finals)} prospects")
    with session_scope() as db:
        new, updated = _save(db, site_id, user_id, getattr(ctx, "job_id", None), finals)
    return {"queries": len(queries), "searched": status["searched"], "provider": status["provider"], "search_failed": status["failed"],
            "partial_answers": status["partial"], "engines_failed": status["engines_failed"], "results_excluded": excluded,
            "pages_rejected": rejected, "competitors_searched": [q["query"].split('"')[1] for q in queries if q["category"] == "competitor_gap"],
            "pages_checked": len(pages), "pages_unreachable": sum(1 for p in pages.values() if not p.get("ok")), "broken_link_pages": len(broken),
            "prospects_new": new, "prospects_updated": updated, "verified_backlinks_found": verified_links, "notes": notes,
            "queries_run": [{"query": q["query"], "category": q["category"], "status": (found.get(q["query"]) or {}).get("status", "not_searched"),
                             "results": len((found.get(q["query"]) or {}).get("results") or [])} for q in queries]}


def _record_backlink(site_id: int, source_url: str, link: dict, title: str | None) -> int:
    """QRM fetched the page and found the link: a confirmed backlink (labelled as found during discovery). Existing rows are kept."""
    with session_scope() as db:
        exists = db.scalar(select(Backlink.id).where(Backlink.site_id == site_id, Backlink.source_url == source_url))
        if exists:
            return 0
        now = utcnow()
        db.add(Backlink(site_id=site_id, source_url=source_url, source_domain=_dom(source_url), target_url=link["url"], anchor=(link["anchor"] or "")[:500] or None,
                        nofollow=link["nofollow"], rel="nofollow" if link["nofollow"] else "", origin="searxng", status="live", http_status=200,
                        last_checked=now, verified_live_at=now, confidence="high", source_title=(title or "")[:500] or None))
    return 1


def _merge_evidence(old: list, new: list) -> list:
    seen = {(e.get("kind"), e.get("query"), e.get("url"), e.get("text")) for e in old}
    out = list(old)
    for e in new:
        k = (e.get("kind"), e.get("query"), e.get("url"), e.get("text"))
        if k not in seen:
            out.append(e)
            seen.add(k)
    return out[-MAX_EVIDENCE:]


def _save(db: Session, site_id: int, user_id: int, job_id: int | None, finals: list[dict]) -> tuple[int, int]:
    new = updated = 0
    now = utcnow()
    for c in finals:
        p = db.scalar(select(LinkProspect).where(LinkProspect.site_id == site_id, LinkProspect.domain == c["domain"], LinkProspect.category == c["category"]))
        sc = c["score"]
        fields = {"source_url": c["url"][:2048], "title": (c["title"] or "")[:500], "relevance": _relevance_text(c), "matched_terms": c["matched"][:20],
                  "target_url": c["target_url"], "target_reason": c["target_reason"], "approach": APPROACH[c["category"]],
                  "competitor_domains": c["competitor_domains"], "links_to_site": c["links_to_site"], "verification": c["verification"],
                  "priority": sc["priority"], "priority_score": sc["score"], "priority_detail": sc, "confidence": sc["confidence"],
                  "effort": EFFORT[c["category"]], "last_seen_at": now, "job_id": job_id}
        if p is None:
            p = LinkProspect(site_id=site_id, domain=c["domain"], category=c["category"], origin="searxng", evidence=c["evidence"][-MAX_EVIDENCE:],
                             created_by=user_id, discovered_at=now, **fields)
            db.add(p)
            db.flush()
            db.add(LinkProspectEvent(prospect_id=p.id, site_id=site_id, user_id=user_id, kind="discovered", to_status=p.status or "discovered",
                                     note=f"Found by discovery job #{job_id}" if job_id else "Found by discovery", changes={}))
            new += 1
        else:
            for k, v in fields.items():
                setattr(p, k, v)
            p.evidence = _merge_evidence(p.evidence or [], c["evidence"])
            db.add(LinkProspectEvent(prospect_id=p.id, site_id=site_id, user_id=user_id, kind="rediscovered",
                                     note=f"Seen again by discovery job #{job_id}" if job_id else "Seen again", changes={}))
            updated += 1
    return new, updated


def _relevance_text(c: dict) -> str:
    parts = []
    if c["matched"]:
        parts.append(f"Shares the topic words {', '.join(c['matched'][:6])} with your services.")
    if c["category"] == "competitor_gap" and c["competitor_domains"]:
        parts.append(f"Associated with {', '.join(c['competitor_domains'][:4])} (verified competitor{'s' if len(c['competitor_domains']) > 1 else ''}).")
    if c["category"] == "unlinked_mentions":
        parts.append("Mentions your business.")
    if len(c["queries"]) > 1:
        parts.append(f"Found by {len(c['queries'])} different searches.")
    return " ".join(parts) or "Found by a search built from your business data; topical overlap could not be measured."

