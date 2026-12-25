"""Competitor comparison built from crawls of the user's site and of each competitor (all values measured
by our own crawler unless labelled as estimates)."""
from __future__ import annotations

import asyncio
import re
from collections import Counter
from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..crawler.urls import registrable_domain
from ..models import Competitor, Crawl, Page, Site, utcnow
from ..serp import insight, relevance
from ..text import content_tokens, stem, term_counts
from . import competitor_validation, directory_detect, synonyms


def latest_crawl(db: Session, site_id: int, competitor_id: int | None = None) -> Crawl | None:
    q = select(Crawl).where(Crawl.site_id == site_id, Crawl.status == "completed")
    q = q.where(Crawl.competitor_id == competitor_id) if competitor_id else q.where(Crawl.competitor_id.is_(None))
    return db.scalar(q.order_by(Crawl.id.desc()))


def crawl_profile(db: Session, crawl: Crawl) -> dict:
    """Measured facts about one crawl plus a term profile (document frequency of terms in titles and H1s)."""
    rows = db.execute(select(Page.url, Page.title, Page.h1, Page.meta_description, Page.word_count, Page.inlinks, Page.outlinks,
                             Page.depth, Page.pagerank, Page.data)
                      .where(Page.crawl_id == crawl.id, Page.indexable.is_(True)).limit(5000)).all()
    terms: Counter = Counter()
    page_terms = []
    h2_total = img_total = 0
    for url, title, h1, _desc, _wc, _in, _out, _depth, pr, data in rows:
        tc = set(term_counts(f"{title or ''} . {h1 or ''}", max_n=2))
        terms.update(tc)
        page_terms.append((url, title, pr, tc))
        heads = (data or {}).get("headings") or []
        h2_total += sum(1 for h in heads if h.get("level") == 2)
        img_total += len((data or {}).get("images") or [])
    n = len(rows)
    stats = crawl.stats or {}
    titles = [len(r[1]) for r in rows if r[1]]
    descs = [len(r[3]) for r in rows if r[3]]
    return {
        "crawl_id": crawl.id, "crawled_at": crawl.finished_at.isoformat() if crawl.finished_at else None,
        "score": crawl.score, "urls_crawled": stats.get("total_urls", crawl.pages_crawled), "limit_reached": stats.get("limit_reached", False),
        "indexable_pages": n, "sitemap_urls": (stats.get("sitemap") or {}).get("url_count", 0),
        "sitemap_files": len((stats.get("sitemap") or {}).get("files", [])),
        "avg_word_count": round(sum(r[4] for r in rows) / n) if n else 0,
        "avg_title_length": round(sum(titles) / len(titles)) if titles else 0,
        "avg_description_length": round(sum(descs) / len(descs)) if descs else 0,
        "pages_missing_description": sum(1 for r in rows if not r[3]),
        "avg_internal_links_out": round(sum(r[6] for r in rows) / n, 1) if n else 0,
        "avg_inlinks": round(sum(r[5] for r in rows) / n, 1) if n else 0,
        "avg_depth": round(sum(r[7] for r in rows if r[7] is not None) / max(1, sum(1 for r in rows if r[7] is not None)), 1),
        "avg_h2_per_page": round(h2_total / n, 1) if n else 0, "avg_images_per_page": round(img_total / n, 1) if n else 0,
        "issues_by_severity": stats.get("issues_by_severity", {}),
        "schema_types": (stats.get("schema") or {}).get("types", {}),
        "avg_response_ms": stats.get("avg_response_ms"),
        "_terms": terms, "_page_terms": page_terms,
    }


def brand_noise(name: str | None, domain: str | None, own_terms: Counter):
    """A predicate for terms that are a competitor's brand, not topics this website lacks.

    A word is "brand" when it is part of the competitor's name or domain (e.g. "seven", "seas" in sevenseaswebdesign.com) and this
    website never uses it; generic words in a business name ("web", "design") are kept because this website uses them too."""
    own_words = {w for t in own_terms for w in t.split()}
    label = (domain or "").split(".")[0].lower()
    name_words = set(re.findall(r"[a-z0-9]+", (name or "").lower()))

    def brand(w: str) -> bool:
        return w not in own_words and len(w) >= 3 and (w in name_words or w in label)

    return lambda term: any(brand(w) for w in term.split())


def classification_of(c: Competitor) -> str | None:
    d = c.details or {}
    return d.get("classification_override") or d.get("classification") or ({"Direct": "direct", "Indirect": "indirect"}.get(c.kind or "") if c.kind else None)


def services_of(c: Competitor) -> list[dict]:
    """Per-service relationships with the owner's per-service overrides applied (a service set to "none" is dropped)."""
    d = c.details or {}
    ov = d.get("service_overrides") or {}
    rows = [dict(r, classification=ov.get(r["service"], r["classification"]), overridden=r["service"] in ov)
            for r in d.get("by_service") or [] if isinstance(r, dict) and r.get("service")]
    have = {r["service"] for r in rows}
    rows += [{"service": s, "offers": "owner", "site_evidence": [], "serp": [], "best_position": None, "classification": k, "overridden": True}
             for s, k in ov.items() if s not in have and k != "none"]
    return [r for r in rows if r["classification"] != "none"]


def review_fields(c: Competitor) -> dict:
    """Status, the owner's decision and the stored evidence of one saved competitor (for the Competitors page)."""
    d = c.details or {}
    return {"status": status_of(c), "active": is_active(c), "reason": d.get("reason"), "decision": d.get("decision"), "decided_at": d.get("decided_at"),
            "evidence": d.get("evidence"), "market": d.get("market"), "discovery_version": d.get("discovery_version"), "checked_at": d.get("checked_at"),
            "classification": classification_of(c), "classification_override": d.get("classification_override"), "by_service": services_of(c),
            "history": (d.get("history") or [])[-10:], "category": d.get("category"), "category_label": d.get("category_label"),
            "geo_confidence": d.get("geo_confidence"), "verification": d.get("verification"), "analysis": d.get("analysis"),
            "found_via": d.get("found_via") or [], "validation": d.get("validation")}


def compare(db: Session, site: Site) -> dict:
    own_crawl = latest_crawl(db, site.id)
    every = db.scalars(select(Competitor).where(Competitor.site_id == site.id).order_by(Competitor.id)).all()
    competitors = [c for c in every if is_active(c)]
    own = crawl_profile(db, own_crawl) if own_crawl else None
    own_terms: Counter = own["_terms"] if own else Counter()
    out_comp = []
    for c in competitors:
        crawl = latest_crawl(db, site.id, c.id)
        running = db.scalar(select(func.count()).select_from(Crawl).where(Crawl.competitor_id == c.id, Crawl.status.in_(("queued", "running"))))
        entry = {"id": c.id, "name": c.name, "url": c.url, "domain": c.domain, "crawl_running": bool(running), "profile": None,
                 "source": c.source or "manual", "kind": c.kind, "location": c.location, "services": c.services or [],
                 "why": (c.details or {}).get("why"), "verified_at": c.verified_at.isoformat() if c.verified_at else None, **review_fields(c)}
        if crawl:
            prof = crawl_profile(db, crawl)
            their: Counter = prof.pop("_terms")
            pages = prof.pop("_page_terms")
            if own:
                noise = brand_noise(c.name, c.domain, own_terms)  # "seven", "seas", "portfolio seven": the rival's name, not a topic
                shared = [t for t in their if t in own_terms]
                gaps = sorted(((t, df) for t, df in their.items() if t not in own_terms and df >= 2 and not noise(t)), key=lambda x: (-x[1], x[0]))
                unique = sorted(((t, df) for t, df in own_terms.items() if t not in their and df >= 2), key=lambda x: -x[1])
                union = len(set(their) | set(own_terms))
                opportunities = []
                for url, title, pr, tc in sorted(pages, key=lambda p: -(p[2] or 0)):
                    missing = [t for t in tc if " " in t and t not in own_terms and not noise(t)]
                    if missing and title:
                        opportunities.append({"url": url, "title": title, "internal_pagerank": pr, "topics_you_lack": missing[:5]})
                    if len(opportunities) >= 25:
                        break
                prof["keyword_overlap"] = {
                    "shared_terms": len(shared), "overlap_share": round(len(shared) / union, 3) if union else 0,
                    "top_shared": sorted(shared, key=lambda t: -(their[t] + own_terms[t]))[:30],
                    "gaps": [{"term": t, "competitor_pages": df} for t, df in gaps[:60]],
                    "your_unique_terms": [{"term": t, "your_pages": df} for t, df in unique[:30]],
                    "method": "Terms from page titles and H1 headings of crawled indexable pages (measured). "
                              "Shows topical overlap, not ranking keywords.",
                }
                prof["content_opportunities"] = opportunities
            entry["profile"] = prof
        out_comp.append(entry)
    if own:
        own.pop("_terms"), own.pop("_page_terms")
    return {
        "site": {"id": site.id, "name": site.name, "url": site.url, "profile": own},
        "competitors": out_comp,
        "limit": competitor_limit(),
        "inactive_competitors": [{"id": c.id, "name": c.name, "url": c.url, "domain": c.domain, "source": c.source or "manual", "kind": c.kind,
                                  "location": c.location, "services": c.services or [], "why": (c.details or {}).get("why"),
                                  "verified_at": c.verified_at.isoformat() if c.verified_at else None, **review_fields(c)} for c in every if not is_active(c)],
        "notes": [
            "All figures come from this toolkit's own crawls and are limited by each crawl's URL cap.",
            "Indexed-page counts are not verifiable without search-engine data; sitemap size and indexable crawled pages are shown instead.",
            "Ranking keywords, traffic and backlink totals of competitors are not available without proprietary datasets.",
        ],
    }


# ============================================================================ competitor discovery (AI Keyword Research)
# Competitors are real businesses that offer the same or closely related services. Directories, marketplaces and
# "top 10 agencies" list pages are never competitors: they are only used as sources to find companies. A company is shown
# only after its own website was fetched and services in common were found on it.
DIRECTORY_DOMAINS = directory_detect.KNOWN  # known directories / marketplaces of every industry (data); unknown ones are caught by structure
_LIST_TITLE = directory_detect.LIST_TITLE
_LIST_PATH = directory_detect.LIST_PATH
_GENERIC = {"servic", "manag", "solut", "compani", "agenc", "busi", "onlin", "custom", "small", "local", "best", "top", "general"}
_ADDRESS = re.compile(r"\b((?:[A-Z][a-z]+\s){0,2}[A-Z][a-z]+),\s*([A-Z]{2})\s+\d{5}\b")  # "City, ST 12345"
# Titles written as questions, guides, lists or dated posts are articles, not service pages (shared with the Growth Plan).
ARTICLE_TITLE = re.compile(r"\?|^(how|what|why|when|which|who|should|can|do|does|is|are|top|best|\d+)\b|\b(guide|tips|signs|checklist|mistakes|ways|"
                           r"reasons|step-by-step|explained|vs\.?|versus|red flags|ideas|examples|trends|the real cost|lessons|how to|what happened|what is|what are|comparing|comparison)\b|\b20\d\d\b|:\s*\d+\s",
                           re.I)
INFO_TITLE = re.compile(r"\?|" + insight.ARTICLE_TITLE.pattern, re.I)
ARTICLE_PATH = re.compile(r"/(blog|blogs|news|articles?|posts?|guides?|resources|learn|insights|magazine|wiki)(/|$)", re.I)
COMMERCIAL_LINK = re.compile(r"\b(contact|get a quote|free quote|request a quote|quote|pricing|prices|book|booking|schedule|hire|get started|consultation|"
                             r"our services|services|buy|shop|order|call us)\b", re.I)
BUSINESS_TYPES = ("LocalBusiness", "ProfessionalService", "Service", "Store", "Product", "Offer", "HomeAndConstructionBusiness", "MedicalBusiness",
                  "LegalService", "FinancialService", "AutomotiveBusiness", "FoodEstablishment", "HealthAndBeautyBusiness")


def is_article(title: str | None) -> bool:
    """Titles written as questions, guides, lists or dated posts are articles, not service pages."""
    return bool(ARTICLE_TITLE.search(title or ""))


def looks_informational(evidence: list[dict], home: dict) -> bool:
    """A website that only appears with articles and shows no sign of selling anything (no contact, quote, pricing or booking link,
    no business or service structured data) is an informational site: a source of content ideas, not a competitor for customers."""
    # questions, guides and definitions only: "Best Bakery" or "Top Plumbers" are business names and list titles, not articles
    if not evidence or not all(INFO_TITLE.search(e.get("title") or "") or ARTICLE_PATH.search(urlsplit(e.get("url") or "").path or "") for e in evidence):
        return False
    types = {t for x in _jsonld_items(home.get("jsonld") or []) for t in ([x.get("@type")] if isinstance(x.get("@type"), str) else x.get("@type") or [])}
    if any(t in BUSINESS_TYPES or str(t).endswith("Business") for t in types):
        return False
    return not any(COMMERCIAL_LINK.search(lk.get("anchor") or "") for lk in home.get("links") or [])


PLATFORM_DOMAINS = {"facebook.com", "instagram.com", "linkedin.com", "x.com", "twitter.com", "youtube.com", "tiktok.com", "pinterest.com",
                    "reddit.com", "quora.com", "medium.com", "wikipedia.org", "wikimedia.org", "wikidata.org", "zhihu.com", "apple.com",
                    "microsoft.com", "github.com", "stackoverflow.com", "stackexchange.com", "whatsapp.com", "meta.com", "threads.net", "tumblr.com",
                    "vimeo.com", "archive.org", "fb.com", "fb.me", "m.me", "messenger.com", "wa.me", "t.me", "youtu.be", "goo.gl", "bit.ly",
                    "linktr.ee", "wikihow.com", "fandom.com", "imdb.com"}
SEARCH_BRANDS = {"google", "bing", "yahoo", "duckduckgo", "baidu", "yandex", "ask", "aol", "ecosia", "qwant", "naver", "seznam", "startpage", "mojeek"}


def is_platform(domain: str) -> bool:
    """Search engines (any country domain: google.com.pk), social networks, video sites, forums and encyclopedias."""
    return domain in PLATFORM_DOMAINS or domain.split(".")[0] in SEARCH_BRANDS


def classify_source(domain: str, url: str = "", title: str = "") -> str:
    """'platform' (search engines, social, video, forums, encyclopedias: never a source of competitors), 'directory' (business
    directories, marketplaces, media), 'list page' (a ranking/list article on another site) or 'candidate'."""
    if is_platform(domain):
        return "platform"
    if directory_detect.is_known(domain):
        return "directory"
    if _LIST_TITLE.search(title or "") or _LIST_PATH.search(urlsplit(url).path or ""):
        return "list page"
    return "candidate"


def extract_listed_companies(page_url: str, links: list[dict], skip: set[str], limit: int = 15) -> list[str]:
    """Company websites linked from a directory or list page (each one still has to be verified)."""
    own = registrable_domain(urlsplit(page_url).hostname or "")
    brand = own.split(".")[0][:6]  # the directory's own sister sites (a regional edition linking to the network's other editions) are not listed companies
    out: list[str] = []
    for lk in links:
        d = registrable_domain(urlsplit(lk.get("url") or "").hostname or "")
        if d and d != own and d not in skip and d not in out and classify_source(d) == "candidate" and (lk.get("anchor") or "").strip() \
                and not (len(brand) >= 5 and d.startswith(brand)):
            out.append(d)
        if len(out) >= limit:
            break
    return out


def _sig(text: str) -> set[str]:
    return {stem(t) for t in content_tokens(text)}


def services_in_common(our_services: list[str], corpus: str, places: tuple[str, ...] = ()) -> list[str]:
    """Our services whose distinctive words all (or, for names of 4+ words, at least three quarters) appear on the competitor's pages."""
    have = _sig(corpus)
    low = f" {corpus.lower()} "
    out = []
    for s in our_services:
        words = _sig(re.sub(r"\(.*?\)", " ", s)) - _GENERIC - {w for p in places for w in _sig(p)}  # "Irvine SEO" matches on "SEO"
        acronyms = {a.lower() for a in re.findall(r"\(([A-Z]{2,6})\)", s)}
        if acronyms and any(f" {a} " in low or f"{a}," in low for a in acronyms):
            out.append(s)
        elif words and sum(w in have for w in words) / len(words) >= (1 if len(words) <= 3 else 0.75):
            out.append(s)
    return out


def _jsonld_items(docs: list) -> list[dict]:
    out: list[dict] = []
    stack = list(docs)
    while stack:
        d = stack.pop()
        if isinstance(d, list):
            stack.extend(d)
        elif isinstance(d, dict):
            out.append(d)
            stack.extend(v for k, v in d.items() if k in ("@graph", "address", "location", "publisher", "provider") and isinstance(v, dict | list))
    return out


def find_location(jsonld: list, text: str) -> str | None:
    for item in _jsonld_items(jsonld):
        city, region = item.get("addressLocality"), item.get("addressRegion")
        if isinstance(city, str) and city.strip():
            return f"{city.strip()}, {region.strip()}" if isinstance(region, str) and region.strip() else city.strip()
    m = _ADDRESS.search(text or "")
    return f"{m.group(1).strip()}, {m.group(2)} (mentioned on the website)" if m else None


def company_name(jsonld: list, title: str | None, domain: str) -> str:
    brand = domain.split(".")[0].replace("-", "")
    for item in _jsonld_items(jsonld):
        t = item.get("@type")
        types = t if isinstance(t, list) else [t]
        name = item.get("name")
        if any(str(x) in ("Organization", "LocalBusiness", "ProfessionalService", "Corporation", "MarketingAgency") for x in types) and isinstance(name, str):
            words = [w for w in re.findall(r"[a-z0-9]+", name.lower()) if len(w) >= 3]
            if any(w in brand for w in words) or re.sub(r"[^a-z0-9]", "", name.lower()) in brand:
                return name.strip()[:120]  # a structured-data name unrelated to the domain is often a branch city, not the company
    parts = [p.strip() for p in re.split(r"\s[|–—-]\s|\s[|]\s?|:\s", title or "") if p.strip()]
    for p in parts:
        if brand and brand in p.lower().replace(" ", "").replace("-", ""):
            return p[:120]
    return domain[:120]  # a title part without the brand is often a place or a slogan, not the company name


def looks_like_directory(page: dict, domain: str, url: str | None = None) -> dict:
    """Whether a fetched page shows a directory / listing / marketplace structure (see directory_detect): {is_directory, signals, ...}."""
    return directory_detect.assess(page, domain, url)


def classify_competitor(common: list[str], our_services: list[str]) -> str | None:
    """Direct: at least 3 of our services (or at least half of them) also on their site. Indirect: 1 or 2. None: not a competitor."""
    if not common:
        return None
    return "Direct" if len(common) >= 3 or len(common) >= max(1, len(our_services)) / 2 else "Indirect"


async def fetch_parsed(urls: list[str], limit: int = 40) -> dict[str, dict]:
    """Fetch pages through the SSRF-safe fetcher and keep what verification needs."""
    from ..crawler.fetcher import Fetcher
    from ..crawler.parser import parse_html

    out: dict[str, dict] = {}
    async with Fetcher(timeout_s=15, retries=1, delay_s=0.2, concurrency=5) as fetcher:
        async def one(url: str) -> None:
            res = await fetcher.fetch_following(url, max_body=3_000_000)
            if res.status == 200 and res.is_html:
                p = await asyncio.to_thread(parse_html, res.body, res.final_url or url, res.headers.get("content-type", ""))
                out[url] = {"status": 200, "final_url": res.final_url or url, "title": p.title, "meta_description": p.meta_description,
                            "headings": p.headings[:120], "links": p.links[:400], "jsonld": p.jsonld, "text": p.text[:20000], "word_count": p.word_count}
            else:
                out[url] = {"status": res.status, "error": res.error or f"HTTP {res.status}"}
        await asyncio.gather(*(one(u) for u in list(dict.fromkeys(urls))[:limit]))
    return out


_DETAIL = re.compile(r"service|what-we-do|solutions|contact|about|location|treatment|practice|areas?-we-serve", re.I)

# ============================================================================ service-and-location discovery (version 2)
# Seeds are the project's verified services and its target market only. Page titles, blog posts and generic phrases are never
# used: a WordPress sample post ("Hello World!") once became a "service" and brought programming websites in as competitors.
DISCOVERY_VERSION = 2
PLACEHOLDER = re.compile(
    r"^\W*(hello world|sample page|sample post|uncategori[sz]ed|lorem ipsum( dolor)?|coming soon|under construction|just another wordpress site|"
    r"my (wordpress|wp) (site|blog)|test( page| post)?|untitled|privacy policy|cookie policy|terms( and conditions| of (use|service))?|"
    r"home( page)?|blog|news|about( us)?|contact( us)?|my account|cart|checkout|shop|search( results)?|page not found|404|welcome|"
    r"archives?|author|category|tag|login|log in|register|sitemap)\W*$", re.I)
GENERIC_CATEGORY = {"organization", "website", "webpage", "person", "thing", "place", "corporation", "localbusiness", "brand", "creativework"}
NEWS_DOMAINS = {"nytimes.com", "washingtonpost.com", "cnn.com", "bbc.co.uk", "bbc.com", "theguardian.com", "reuters.com", "apnews.com", "usatoday.com",
                "foxnews.com", "nbcnews.com", "cbsnews.com", "go.com", "latimes.com", "wsj.com", "bloomberg.com", "cnbc.com", "npr.org",
                "huffpost.com", "dawn.com", "thehindu.com", "indiatimes.com", "cbc.ca", "patch.com", "healthline.com",
                "webmd.com", "verywellhealth.com", "medicalnewstoday.com"}
DEV_DOMAINS = {"github.com", "gitlab.com", "bitbucket.org", "stackoverflow.com", "stackexchange.com", "w3schools.com", "geeksforgeeks.org",
               "dev.to", "python.org", "dlang.org", "rust-lang.org", "golang.org", "go.dev", "php.net", "mozilla.org",
               "npmjs.com", "pypi.org", "tutorialspoint.com", "programiz.com", "microsoft.com", "oracle.com", "helloworld.org",
               "freecodecamp.org", "codecademy.com", "replit.com", "jsfiddle.net", "codepen.io", "wordpress.org"}
DEV_SIGNAL = re.compile(r"\b(programming languages?|compilers?|source code|open[- ]source|documentation|api reference|code examples?|tutorials?|"
                        r"syntax|hello,? world program|github|sdk|standard library|developers?)\b", re.I)
_PHONE = re.compile(r"(\+\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}")
MIN_SCORE = 60


def is_placeholder(text: str | None) -> bool:
    """Default WordPress/CMS content and navigation labels: never a business service, a search seed or a competitor match."""
    return bool(PLACEHOLDER.match(" ".join((text or "").replace("!", " ").split())))


def _model_block(model: dict | None) -> dict:
    """The business model as competitor discovery reports and uses it (see ``business_model``); "unknown" when nothing was determined."""
    m = model or {}
    noun = m.get("provider_noun") or None
    return {"model": m.get("model") or "unknown", "label": m.get("label") or "Not determined", "confidence": m.get("confidence") or 0.0,
            "source": m.get("source") or "none", "reason": m.get("reason") or "The business model was not determined.",
            "secondary": m.get("secondary"), "uncertain": bool(m.get("uncertain")), "conflict": m.get("conflict"),
            "provider_noun": noun if isinstance(noun, dict) else None}


def _model_note(bm: dict) -> str | None:
    if bm["model"] == "unknown":
        return ("Business model not determined: " + bm["reason"] + " Searches use the offering names and the target market only, "
                "without a business-type word (no 'company', 'store' or 'software' is assumed).")
    if bm.get("uncertain"):
        return "Business model uncertain: " + bm["reason"]
    return None


def discovery_inputs(lists: dict, market: dict, has_profile: bool, model: dict | None = None) -> dict:
    """What competitor discovery may search for: the Business Profile's verified services and categories, and the project's
    target market. Missing information is reported, never filled in."""
    raw = list(lists.get("services") or [])
    services = list(dict.fromkeys(" ".join(s.split()) for s in raw if 1 <= len(s.split()) <= 6 and not is_placeholder(s)))
    ignored = [s for s in raw if is_placeholder(s)]
    cats = [c for c in lists.get("categories") or [] if c.replace(" ", "").lower() not in GENERIC_CATEGORY and not is_placeholder(c)]
    places = [p for p in market.get("places") or [] if p]
    # state / province codes of the verified locations ("Springfield, XY" -> XY): a same-named town in another region is not the market
    countries = {"US", "UK", "GB", "CA", "AU", "PK", "IN", "NZ", "IE", "DE", "FR"}
    regions = sorted({m for loc in lists.get("locations") or [] for m in re.findall(r",\s*([A-Z]{2})\b", str(loc)) if m not in countries}
                     | ({str(market["region"]).upper()} if re.fullmatch(r"[A-Za-z]{2}", str(market.get("region") or "")) else set()))
    src = market.get("country_source") or ""
    country_set = src.startswith(("the verified address", "the project's saved market", "chosen for this research run"))
    missing = []
    bm = _model_block(model)
    products = {" ".join(str(x).split()).lower() for x in lists.get("products") or []}
    kinds = {s: "product" for s in services if s.lower() in products}
    if not has_profile:  # the Business Profile is optional: discovery runs from the website's services and the saved market without it
        return {"version": DISCOVERY_VERSION, "ready": False, "missing": [], "services": [], "ignored_placeholders": [], "categories": [],
                "places": places[:6], "regions": regions, "country": market.get("country"), "country_name": market.get("country_name"),
                "country_level": not places, "audience": [], "market_label": market.get("country_name"), "business_model": bm,
                "offering_kinds": {}, "notes": [],
                "skipped": "No Business Profile: optional. Discovery uses the services detected on the website and the saved target market."}
    if not services:
        missing.append("Verified services: verify (or add) the services the business actually offers in its Business Profile.")
    if not places and not country_set:
        missing.append("Verified target location: verify the address or a service area in the Business Profile, or save the project's "
                       f"target market (the country {market.get('country_name')} currently comes from {src or 'no evidence'}, which is not verified).")
    return {"version": DISCOVERY_VERSION, "ready": not missing, "missing": missing, "services": services, "ignored_placeholders": ignored,
            "categories": list(dict.fromkeys(cats))[:3], "places": places[:6], "regions": regions, "country": market.get("country"),
            "country_name": market.get("country_name"), "country_level": not places, "audience": list(lists.get("audience") or [])[:5],
            "business_model": bm, "offering_kinds": kinds, "notes": [n for n in [_model_note(bm)] if n],
            "market_label": (", ".join(p.title() for p in places[:2]) + f" ({market.get('country_name')})") if places else market.get("country_name")}


def provisional_inputs(detected: list[dict], market: dict, min_confidence: float = 0.6, model: dict | None = None) -> dict:
    """The website path: services detected on the project's website (and reviewed by the user, when they did) plus the target market
    the owner explicitly saved. No Business Profile is needed. Detected locations, <html lang>, hosting, IP and domain endings are
    never used as the market, and a missing market is reported, never filled in with another location."""
    from . import geo_data
    from .market import COUNTRY_NAMES

    svc = [d for d in detected or [] if ((d.get("confidence") or 0) >= min_confidence or d.get("status") == "added")
           and not is_placeholder(d.get("name"))]
    plans = [d["name"] for d in svc if d.get("kind") == "plan"]  # pricing plans are compared with competitors later, never searched for
    svc = [d for d in svc if d.get("kind") != "plan"]
    bm = _model_block(model)
    services = list(dict.fromkeys(" ".join(d["name"].split()) for d in svc if 1 <= len(d["name"].split()) <= 6))[:8]
    saved = market.get("saved") or {}
    comp = saved.get("competitor") or {}
    country = market.get("explicit_country")
    region = (comp.get("region") or saved.get("region")) if country else None
    cities = list(comp.get("cities") or saved.get("cities") or []) if country else []
    coverage = comp.get("coverage") or saved.get("coverage") or ("city" if cities else "state" if region else "country" if country else None)
    places = [p for p in market.get("explicit_areas") or [] if p]
    missing = []
    if not services:
        missing.append("Website services: no service was detected on the website with enough confidence "
                       f"(at least {int(min_confidence * 100)}%). Crawl the service pages, or add your services in the service review.")
    if not country:
        missing.append("Saved target market: save the country (and the city, region or service areas you target) in AI Keywords > Market. "
                       "Nothing is inferred from the server, IP address, page language or a default, and no other location is substituted.")
    cname = COUNTRY_NAMES.get(country or "", (country or "").upper() or None)
    rname = geo_data.region_name(country, region) if region else None
    confirmed = bool(svc) and all(d.get("confirmed") or d.get("status") == "added" for d in svc if d["name"] in services)
    return {"version": DISCOVERY_VERSION, "ready": not missing, "missing": missing, "services": services, "ignored_placeholders": [],
            "categories": [], "places": places[:6], "cities": [c.lower() for c in cities][:3],
            "regions": [region.upper()] if region and re.fullmatch(r"[A-Za-z]{2}", region) else [],
            "region": region, "region_name": rname, "coverage": coverage, "country": country, "country_name": cname,
            "country_level": not places, "lang": market.get("lang"), "audience": [], "provisional": not confirmed,
            "services_confirmed": confirmed, "business_model": bm, "plans_not_searched": plans,
            "offering_kinds": {d["name"]: d.get("kind") for d in svc if d["name"] in services and d.get("kind")},
            "notes": [n for n in [_model_note(bm)] if n],
            "detected_used": [{k: d.get(k) for k in ("name", "normalized", "original", "confidence", "source_url", "method", "status", "kind")}
                              for d in svc if d["name"] in services],
            "market_label": (", ".join(p.title() for p in places[:2]) + (f" ({cname})" if cname else "")) if places else cname}


NEAR_ME = re.compile(r"\bnear\s+me\b|\bnearby\b|\bclose\s+to\s+me\b", re.I)


def query_services(services: list[str], limit: int = 10) -> list[tuple[str, str]]:
    """(service, how it is searched) for the distinct services: "Facebook Ads Services" is searched as "Facebook Ads". General services
    come first and a service already covered by a more general one ("Local SEO Services" by "SEO") is searched only if room is left."""
    from . import service_detect

    items = []
    for svc in services:
        core = " ".join(re.sub(r"\b(services?)\b", " ", svc, flags=re.I).replace("&", " & ").split()).strip(" &-") or svc
        items.append((svc, core, service_detect.key(core)))
    items.sort(key=lambda x: (len(x[2]), services.index(x[0])))
    chosen: list[tuple[str, str, frozenset]] = []
    later: list[tuple[str, str, frozenset]] = []
    for it in items:
        if any(it[2] == c[2] for c in chosen):
            continue
        (later if any(c[2] and c[2] < it[2] for c in chosen) else chosen).append(it)
    return [(a, b) for a, b, _k in (chosen + later)[:limit]]


# How customers search for each kind of business, by the offering's kind or the business model. Phrases a buyer types, chosen from what
# the business is; the location is always the saved target market's (never a default). "{o}" is the offering, "{n}" the business's own
# word for itself when it has one.
SOFTWARE_WORDS = re.compile(r"\b(software|platform|app|apps|tool|tools|system|systems|saas|crm|erp|suite)\b", re.I)
VENUE_WORDS = re.compile(r"\b(restaurant|cafe|bistro|bar|pub|bakery|pizzeria|diner|grill|kitchen|eatery|steakhouse|brewery)\b", re.I)
SHOP_NOUNS = {"store", "shop", "boutique", "online store"}
MAKER_NOUNS = {"manufacturer", "supplier", "distributor", "wholesaler"}


def _pattern_for(kind: str | None, model: str) -> str:
    """Which way an offering is searched: by its own kind when the website shows it, else by the business model."""
    if kind in ("software", "software_feature"):
        return "saas"
    if kind == "menu":
        return "restaurant"
    if kind in ("product", "product_category"):
        return model if model in ("ecommerce", "manufacturer", "marketplace") else "product"
    if kind == "service" and model in ("ecommerce", "saas", "manufacturer", "restaurant"):
        return "service"  # a shop's repair service is searched as a service
    return model if model in ("service", "ecommerce", "saas", "manufacturer", "restaurant", "marketplace") else "unknown"


def _phrasings(core: str, pattern: str, noun: str | None, local: bool) -> list[tuple[str, str | None, str]]:
    """(phrase, added word, why) for one offering. The base phrase (the offering alone) always comes first."""
    has = lambda w: re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", core, re.I) is not None  # noqa: E731
    out = [(core, None, "the offering as the website names it")]
    if pattern == "service":
        if noun and noun not in SHOP_NOUNS | MAKER_NOUNS | {"software", "app", "platform", "marketplace"} and not has(noun):
            out.append((f"{core} {noun}", noun, f"the business calls itself a {noun}"))
    elif pattern == "ecommerce":
        word = noun if noun in SHOP_NOUNS else ("store" if local else "online store")
        if not has(word):
            out.append((f"{core} {word}", word, "online store: shoppers search for a store" + (f" (the site calls itself a {noun})" if noun == word else "")))
        out.append((f"buy {core} online" if not local else f"buy {core}", "buy", "online store: buyers search to buy the product"))
    elif pattern == "saas":
        if not SOFTWARE_WORDS.search(core):
            word = noun if noun in ("software", "platform", "app") else "software"
            out.append((f"{core} {word}", word, "software / SaaS: buyers search for software that does this"))
    elif pattern == "manufacturer":
        word = noun if noun in MAKER_NOUNS else "manufacturer"
        out.append((f"{core} {word}", word, "manufacturer: buyers search for who makes or supplies it"))
        if word != "supplier":
            out.append((f"{core} supplier", "supplier", "manufacturer: trade buyers also search for suppliers"))
    elif pattern == "restaurant":
        if not VENUE_WORDS.search(core):
            word = noun if noun and VENUE_WORDS.search(noun) else "restaurant"
            out.append((f"{core} {word}", word, "restaurant: diners search for the cuisine or dish with a place to eat"))
    elif pattern == "marketplace":
        if not has("marketplace"):
            out.append((f"{core} marketplace", "marketplace", "platform / marketplace: users search for where to find or sell it"))
    # "product" (products on a non-shop site) and "unknown": the offering alone, nothing assumed
    return out


def build_queries(inp: dict, limit: int = 14) -> list[dict]:
    """Searches a customer of THIS business would type, built from its offerings, its business model (``business_model``), the kind of
    each offering, its verified audience and the saved target market's coverage. A service firm is searched as "[service] [City]" and
    "[service] [its own word: agency / clinic / law firm] [City]"; a shop as "buy [product] online [Country]"; software as "[feature]
    software"; a manufacturer as "[product] manufacturer / supplier [Country]"; a restaurant as "[cuisine] restaurant [City]". When the
    model is unknown only the offering and the place are used. Never "near me", never a location that was not saved. Each query keeps
    its service, place, original wording, intent and the reason for every added word."""
    svc = query_services(inp["services"])
    places, country = inp["places"], inp["country_name"]
    bm = inp.get("business_model") or _model_block(None)
    model = bm.get("model") or "unknown"
    noun = ((bm.get("provider_noun") or {}).get("noun") or None) if isinstance(bm.get("provider_noun"), dict) else None
    kinds = inp.get("offering_kinds") or {}
    out: list[dict] = []

    def add(q: str, service: str | None, place: str | None, intent: str, modifier: str | None = None, why: str | None = None,
            pattern: str | None = None) -> None:
        original = " ".join(q.split())
        q = original.lower()
        if q and not NEAR_ME.search(q) and all(o["query"] != q for o in out):
            out.append({"query": q, "original": original, "service": service, "place": place, "intent": intent, "coverage": cov,
                        "business_model": model, "pattern": pattern, "modifier": modifier, "modifier_reason": why})
    cov = inp.get("coverage") or ("city" if places else "country")
    city, region, rname = (inp.get("cities") or [None])[0], inp.get("region"), inp.get("region_name")
    if not region and inp.get("regions"):
        region = inp["regions"][0]
    city = city or (places[0] if places and cov in ("city", "city_surrounding", "custom") else None)
    if cov in ("city", "city_surrounding", "custom") and city:
        place, label, intent, local = city, city.title(), "local", True
    elif cov == "state" and rname:
        place, label, intent, local = rname.lower(), rname, "regional", False
    elif country:
        place, label, intent, local = country.lower(), country, "national", False
    else:
        return []  # no saved market: nothing is searched and no location is assumed
    phr = {s_: (_pattern_for(kinds.get(s_), model), _phrasings(core, _pattern_for(kinds.get(s_), model), noun, local)) for s_, core in svc}
    # 1. every offering in the market, as the website names it
    for s_, core in svc:
        add(f"{core} {label}", s_, place, intent, pattern=phr[s_][0])
    # 2. the most important offerings with the word buyers of this kind of business add
    for s_, _core in svc[:3]:
        pat, variants = phr[s_]
        for text, mod, why in variants[1:]:
            if pat == "saas" and not local:
                add(text, s_, None, "commercial", mod, why + " (software is bought across the market, so no city is added)", pat)
            add(f"{text} {label}", s_, place, "transactional" if mod == "buy" else "commercial", mod, why, pat)
    # 3. city markets: the region code and the other saved service areas
    if local:
        if region:
            for s_, core in svc[:1]:
                add(f"{core} {label} {region.upper()}", s_, place, "local", pattern=phr[s_][0])
        for area in [p for p in places if p != city][:2]:
            for s_, core in svc[:2]:
                add(f"{core} {area.title()}", s_, area, "local", pattern=phr[s_][0])
    # 4. the verified audience ("bookkeeping for restaurants"): only from the Business Profile, never guessed
    for aud in [a for a in inp.get("audience") or [] if 1 <= len(str(a).split()) <= 4][:1]:
        for s_, core in svc[:1]:
            add(f"{core} for {aud} {label}", s_, place, "commercial", f"for {aud}", "the verified audience in the Business Profile", phr[s_][0])
    for cat in inp.get("categories", [])[:2]:
        add(f"{cat} {label}", None, place, intent, pattern="category")
    return out[:limit]


def _signals(docs: list[dict]) -> list[tuple[str, str, str]]:
    """Places on a website where a business names what it offers: titles, meta descriptions, headings and link text."""
    out = []
    for d in docs:
        url = d.get("final_url") or ""
        out += [(url, "title", d.get("title") or ""), (url, "meta description", d.get("meta_description") or "")]
        out += [(url, "heading", h.get("text") or "") for h in d.get("headings") or []]
        out += [(url, "link", lk.get("anchor") or "") for lk in d.get("links") or [] if len(lk.get("anchor") or "") <= 80]
    return [x for x in out if x[2].strip()]


def _service_words(service: str, places: tuple[str, ...]) -> tuple[set[str], set[str]]:
    words = _sig(re.sub(r"\(.*?\)", " ", service)) - _GENERIC - {w for p in places for w in _sig(p)}
    return words, {a.lower() for a in re.findall(r"\(([A-Z]{2,6})\)", service)}


def _synonym_patterns(service: str) -> list[re.Pattern]:
    """Other wordings of a service: an acronym spelled out ("PPC Management" also matches "pay-per-click management") and spelled-out
    words abbreviated ("Search Engine Optimization" also matches "SEO"). Generic: built from the service's own letters."""
    out = []
    words = [w for w in re.findall(r"[A-Za-z]+", service)]
    for w in words:
        if re.fullmatch(r"[A-Z]{2,6}", w):  # acronym -> its spelled-out form, with the rest of the service name nearby
            spelled = r"[\s-]+".join(rf"{c}\w*" for c in w.lower())
            out.append(re.compile(rf"\b{spelled}\b", re.I))  # "pay-per-click" is PPC whatever follows (management, advertising, ads)
    core = [w for w in words if w.lower() not in {"and", "of", "for", "the", "services", "service", "company", "agency"}]
    if 2 <= len(core) <= 6 and not any(re.fullmatch(r"[A-Z]{2,6}", w) for w in core):
        out.append(re.compile(rf"\b{''.join(w[0] for w in core)}\b", re.I))
    return out + list(synonyms.patterns(service))  # other wordings for any industry (synonyms.py): never a bare partial term


def service_evidence(services: list[str], docs: list[dict], places: tuple[str, ...] = ()) -> list[dict]:
    """For each project service: where the candidate's own pages name it. Strong = named in a title, meta description, heading or
    link (how a business lists what it offers); weak = only somewhere in the body text."""
    sigs = _signals(docs)
    body = " . ".join((d.get("text") or "")[:8000] for d in docs)
    have_body, low_body = _sig(body), f" {body.lower()} "
    out = []
    for s in services:
        words, acr = _service_words(s, places)
        if not words and not acr:
            continue
        need = 1 if len(words) <= 3 else 0.75

        alt = _synonym_patterns(s)

        def hit(text: str, words=words, acr=acr, need=need, alt=alt, svc=s) -> bool:
            low = f" {text.lower()} "
            return bool(acr and any(f" {a} " in low or f"{a}," in low for a in acr)) or bool(words and sum(w in _sig(text) for w in words) / len(words) >= need) \
                or any(rx.search(text) for rx in alt) or synonyms.matches(svc, text)
        where = list({(u, t.lower()): {"url": u, "field": f, "text": t[:140]} for u, f, t in sigs if hit(t)}.values())
        if where:
            out.append({"service": s, "strength": "strong", "where": where[:4], "mentions": len(where)})
        elif (words and sum(w in have_body for w in words) / len(words) >= need) or (acr and any(f" {a} " in low_body for a in acr)) \
                or any(rx.search(body) for rx in alt):
            out.append({"service": s, "strength": "weak", "where": [{"url": docs[0].get("final_url") or "", "field": "body text", "text": ""}], "mentions": 1})
    return out


def _has(place: str, text: str) -> bool:
    return bool(re.search(rf"\b{re.escape(place)}\b", text))


def _other_region(place: str, text: str, regions: list[str]) -> bool:
    """True when every mention of the place names a different state/province ("Springfield, AB" for a business in Springfield, XY)."""
    if not regions:
        return False
    found = re.findall(rf"\b(?i:{re.escape(place)})\b,?\s*([A-Z]{{2}})\b", text)
    return bool(found) and not any(f.upper() in regions for f in found)


def location_evidence(jsonld: list, docs: list[dict], inp: dict) -> dict:
    """Whether the candidate serves the project's market, from its own address, service area or wording. A same-named place in
    another state or province (when the project's region is known) does not count."""
    places, country, regions = inp["places"], (inp.get("country") or "").lower(), inp.get("regions") or []
    stated = find_location(jsonld, " ".join((d.get("text") or "")[:20000] for d in docs))
    areas = []
    for item in _jsonld_items(jsonld):
        a = item.get("areaServed")
        for x in (a if isinstance(a, list) else [a]):
            n = x.get("name") if isinstance(x, dict) else x
            if isinstance(n, str) and n.strip():
                areas.append(n.strip())
    sig_text = " . ".join(t for _u, _f, t in _signals(docs)).lower()
    body = " ".join((d.get("text") or "")[:20000] for d in docs).lower()
    raw_sig = " . ".join(t for _u, _f, t in _signals(docs))
    raw_body = " ".join((d.get("text") or "")[:20000] for d in docs)
    whole = " . ".join([stated or "", *areas, raw_sig, raw_body])
    for p in places:
        if stated and _has(p, stated.lower()) and not _other_region(p, stated, regions):
            return {"match": "local", "level": "has_location", "place": p, "value": stated, "source": "address on its website"}
        hit = [a for a in areas if _has(p, a.lower()) and not _other_region(p, a, regions)]
        if hit:
            return {"match": "local", "level": "serves_city", "place": p, "value": ", ".join(hit[:3]), "source": "service area in its structured data"}
    for p in places:
        if _other_region(p, whole, regions):  # the site names this place only with another state/province: bare mentions are that place too
            continue
        if _has(p, sig_text) or len(re.findall(rf"\b{re.escape(p)}\b", body)) >= 2:
            if stated and not _has(p, stated.lower()):
                # it targets the place (a landing page, a heading) but its own address is elsewhere: a wider-area competitor
                return {"match": "mentioned", "level": "targets_city", "place": p, "value": stated,
                        "source": f"names {p.title()} on its website, but its address is {stated}"}
            return {"match": "local", "level": "mentions_city", "place": p, "value": f"Mentions {p.title()}",
                    "source": "names the place in its titles, headings or text"}
    rname = (inp.get("region_name") or "").lower()
    if rname and not inp.get("country_level"):  # serves the project's state / region (not the city itself): a wider-area competitor
        code = (inp.get("region") or "").upper()
        in_area = [a for a in areas if _has(rname, a.lower())]
        if (stated and (_has(rname, stated.lower()) or (code and re.search(rf",\s*{code}\b", stated)))) or in_area \
                or _has(rname, sig_text) or len(re.findall(rf"\b{re.escape(rname)}\b", body)) >= 2:
            return {"match": "region", "level": "serves_region", "place": inp.get("region_name"), "value": stated or ", ".join(in_area[:2]) or f"Mentions {inp.get('region_name')}",
                    "source": "names the state / region on its website (not the city)"}
    cname = (inp.get("country_name") or "").lower()
    if not inp.get("country_level") and re.search(r"\b(nationwide|nationally|across the (country|nation)|all 50 states|clients (across|throughout) the"
                                                  + (rf"|across (the )?{re.escape(cname)}|throughout (the )?{re.escape(cname)}" if cname else "") + r")\b",
                                                  sig_text + " " + body[:20000]):
        return {"match": "national", "level": "wider", "place": inp.get("country_name"), "value": stated or "Serves clients nationwide",
                "source": "says it serves clients nationwide (not specifically your city)"}
    if inp.get("country_level") and country:
        countries = {str(i.get("addressCountry") or "").lower() for i in _jsonld_items(jsonld) if isinstance(i.get("addressCountry"), str)}
        names = {"us": {"us", "usa", "united states"}, "gb": {"gb", "uk", "united kingdom"}}.get(country, {country, (inp.get("country_name") or "").lower()})
        tld = (urlsplit(docs[0].get("final_url") or "").hostname or "").rsplit(".", 1)[-1].lower()
        if countries & names or (tld == country and country != "us") or (country == "us" and stated and re.search(r", [A-Z]{2}\b", stated)):
            return {"match": "country", "level": "serves_country", "place": inp.get("country_name"), "value": stated or inp.get("country_name"),
                    "source": "address or domain in the target country"}
    other = next((p for p in places if _other_region(p, whole, regions)), None)
    return {"match": None, "level": "none", "place": None, "value": stated or "Not found on the website", "source": None,
            **({"other_region": f"{other.title()} in another state or province (yours: {', '.join(regions)})"} if other else {})}


def _types(jsonld: list) -> set[str]:
    return {str(t) for x in _jsonld_items(jsonld) for t in ([x.get("@type")] if isinstance(x.get("@type"), str) else x.get("@type") or [])}


def business_evidence(jsonld: list, docs: list[dict]) -> list[str]:
    out = []
    biz = sorted(t for t in _types(jsonld) if t in BUSINESS_TYPES or t.endswith(("Business", "Service", "Clinic", "Agency", "Physician", "Dentist")))
    if biz:
        out.append(f"business structured data ({', '.join(biz[:3])})")
    links = sorted({m.group(0).lower() for d in docs for lk in d.get("links") or [] for m in [COMMERCIAL_LINK.search(lk.get("anchor") or "")] if m})
    if links:
        out.append(f"customer links ({', '.join(links[:4])})")
    if any(_PHONE.search((d.get("text") or "")[:20000]) for d in docs):
        out.append("a phone number")
    return out


def site_kind(domain: str, home: dict) -> str | None:
    """Websites that are never competitors whatever they rank for: programming/reference, news and media."""
    if domain in DEV_DOMAINS:
        return "programming or reference website"
    if domain in NEWS_DOMAINS:
        return "news or health-information publisher"
    head = " . ".join([home.get("title") or "", home.get("meta_description") or ""] + [h.get("text") or "" for h in (home.get("headings") or [])[:15]])
    if len({m.group(0).lower().rstrip("s") for m in DEV_SIGNAL.finditer(head)}) >= 2:
        return "programming or reference website"
    if "NewsMediaOrganization" in _types(home.get("jsonld") or []):
        return "news or media website"
    return None


def score_candidate(svc: list[dict], services: list[str], loc: dict, audience_hits: list[str], audience: list[str], business: list[str]) -> dict:
    """0-100 relevance from service overlap (50), geography (30), audience (10, only when the profile names an audience) and business
    evidence (10). Parts that could not be assessed are left out of the maximum, never counted as passed."""
    strong = [e for e in svc if e["strength"] == "strong"]
    base = max(1, min(3, len(services)))
    parts = {"service_overlap": round(50 * min(1.0, (len(strong) + 0.25 * (len(svc) - len(strong))) / base), 1),
             "geography": {"local": 30.0, "country": 18.0, "region": 18.0, "mentioned": 18.0, "national": 12.0, "search_only": 12.0}.get(loc["match"] or "", 0.0),
             "business_evidence": 10.0 if business else 0.0}
    maxi = {"service_overlap": 50, "geography": 30, "business_evidence": 10}
    if audience:
        parts["audience"] = round(10 * len(audience_hits) / len(audience), 1)
        maxi["audience"] = 10
    return {"score": round(100 * sum(parts.values()) / sum(maxi.values()), 1), "parts": parts, "max": maxi,
            "audience": "assessed" if audience else "Not assessed: the Business Profile names no target audience."}


def _audience_hits(audience: list[str], corpus: str, places: tuple[str, ...]) -> list[str]:
    have = _sig(corpus)
    out = []
    for a in audience:
        words = _service_words(a, places)[0]
        if words and sum(w in have for w in words) / len(words) >= 0.6:
            out.append(a)
    return out


CLASSIFICATIONS = ("direct", "indirect", "related", "directory")
GEO_CONFIDENCE = {"has_location": "high", "serves_city": "high", "mentions_city": "medium", "targets_city": "medium", "serves_region": "medium", "serves_country": "medium", "wider": "low",
                  "search_only": "low"}  # a bare mention without an address found: where the business is remains unknown


def offer_analysis(docs: list[dict], our_services: list[str], places: tuple[str, ...] = ()) -> dict:
    """What a verified competitor offers, from its own pages: the services and solutions it names in its menu and headings, which of
    them the project also offers and which it does not, its important pages and its content topics. Evidence only, no metrics."""
    from . import service_detect

    ours = {service_detect.key(s) for s in our_services}
    labels: list[tuple[str, str]] = []
    for d in docs:
        url = d.get("final_url") or ""
        labels += [(lk.get("anchor") or "", lk.get("url") or url) for lk in d.get("links") or []
                   if OFFER_PATH.search(urlsplit(lk.get("url") or "").path or "")]
    offered: dict[frozenset, dict] = {}
    for text, url in labels:
        t = " ".join(text.split())
        if not service_detect.usable(t, set()) or len(t.split()) > 5 or is_article(t) or SERVICE_NOISE.search(t) or t.endswith((".", "!")) \
                or any(_has(p, t.lower()) for p in places):
            continue
        k = service_detect.key(t, {w for p in places for w in p.split()})
        offered.setdefault(k, {"name": t, "url": url})
    shared = [v["name"] for k, v in offered.items() if any(k and o and (k <= o or o <= k) for o in ours)]  # one wording contains the other
    missing = [v for k, v in offered.items() if v["name"] not in shared]
    topics = list(dict.fromkeys(" ".join((h.get("text") or "").split()) for d in docs for h in d.get("headings") or []
                                if 2 <= len((h.get("text") or "").split()) <= 8))[:10]
    return {"services_offered": [v["name"] for v in offered.values()][:20], "shared_with_you": shared[:15],
            "not_offered_by_you": missing[:10], "important_pages": [d.get("final_url") for d in docs if d.get("final_url")][:6],
            "content_topics": topics, "metrics": "Traffic, rankings, search volume and backlinks are not available from free sources and are not estimated."}


OFFER_PATH = re.compile(r"/(services?|solutions?|what-we-do|capabilities|expertise|offerings?)/[^/]+", re.I)
SERVICE_NOISE = re.compile(r"\b(contact|about|careers?|team|blog|news|privacy|terms|login|cart|faq|testimonials?|reviews?|portfolio|case stud|"
                           r"our work|clients?|partners?|locations?|get started|free|call|email|subscribe|newsletter|menu|home)\b", re.I)
# every candidate ends in one category with its reason: verified ones are direct / indirect; the rest say why they were not counted
CLASS_LABEL = {"direct": "Direct competitor", "indirect": "Indirect competitor", "directory": "Directory / aggregator (never a competitor)",
               "informational": "Informational", "irrelevant": "Irrelevant", "unverified": "Unverified (potential competitor)"}
REJECT_CLASS = {"unreadable": "unverified", "weak_match": "unverified", "low_relevance": "unverified", "location_unverified": "unverified",
                "excluded_type": "irrelevant", "not_a_business": "irrelevant", "no_service_overlap": "irrelevant", "outside_market": "irrelevant",
                "not_competitor": "irrelevant"}


def service_relationships(svc: list[dict], serp_evidence: list[dict], query_meta: dict[str, dict] | None, local: bool) -> list[dict]:
    """How a competitor relates to each of the project's services, with the evidence: where its own website names the service and
    where it was observed in the searches for that service. direct = names the service in a title, heading, link or description and
    serves the local market; indirect = names it but serves the market only more widely (e.g. nationally); related = only a passing
    mention, or seen in that service's searches without naming it."""
    out: dict[str, dict] = {}
    for e in svc:
        strong = e["strength"] == "strong"
        out[e["service"]] = {"service": e["service"], "offers": e["strength"], "site_evidence": e["where"][:3], "serp": [],
                             "classification": ("direct" if local else "indirect") if strong else "related"}
    for ev in serp_evidence:
        s = ((query_meta or {}).get(ev["query"]) or {}).get("service")
        if not s:
            continue
        row = out.setdefault(s, {"service": s, "offers": "not_shown", "site_evidence": [], "serp": [], "classification": "related"})
        row["serp"].append({"query": ev["query"], "position": ev["position"], "url": ev["url"], "title": ev.get("title") or ""})
    for row in out.values():
        row["serp"].sort(key=lambda x: x["position"])
        row["best_position"] = row["serp"][0]["position"] if row["serp"] else None
    return sorted(out.values(), key=lambda r: (CLASSIFICATIONS.index(r["classification"]), r["service"].lower()))


async def discover(serp_results: dict[str, list[dict]], own_domain: str, our_services: list[str] | dict, excluded: set[str] | None = None,
                   fetch=fetch_parsed, max_candidates: int = 18, places: tuple[str, ...] = (), query_meta: dict[str, dict] | None = None,
                   max_listed: int = 12) -> dict:
    """Find and verify competitors from the search results of the service-and-location queries.

    ``our_services`` is the dict from ``discovery_inputs`` or, for older callers, a plain list of verified services (then ``places``
    is the target market). A business is kept only when its own website shows business evidence, names one of the project's
    services where a business lists its offer (title, heading, link or description) more than once, and serves the project's
    market. Search position alone never qualifies anyone. Every decision keeps its evidence."""
    inp = our_services if isinstance(our_services, dict) else {
        "services": [s for s in our_services if not is_placeholder(s)], "places": list(places), "regions": [], "country_level": not places, "country": None,
        "country_name": None, "audience": [], "market_label": ", ".join(p.title() for p in places) or None}
    services = inp["services"]
    places = tuple(inp["places"])
    excluded = excluded or set()
    skip = excluded | {own_domain}
    candidates: dict[str, dict] = {}
    sources: dict[str, dict] = {}
    junk: list[dict] = []
    platforms: Counter = Counter()
    seen_by_domain: dict[str, dict] = {}  # every non-platform, non-junk domain seen: the organic (search) competitors
    for q, results in serp_results.items():
        words = relevance.topic_words(q, places)
        for r in results:
            d = registrable_domain(urlsplit(r["url"]).hostname or "")
            if not d or d in skip:
                continue
            kind = classify_source(d, r["url"], r.get("title") or "")
            if kind == "platform":
                platforms[d] += 1
                continue
            text = f"{r.get('title') or ''} . {r.get('snippet') or ''} . {urlsplit(r['url']).path.replace('-', ' ')} . {d.replace('-', ' ')}"
            share = relevance.topic_share(words, text)[0]
            if r.get("snippet") and share is not None and share < 0.5:
                # the engine returned a page that does not mention what was searched for: search-engine junk, never a candidate
                junk.append({"domain": d, "url": r["url"], "query": q, "title": (r.get("title") or "")[:120],
                             "reason": "search-engine junk: the result does not mention what was searched for"})
                continue
            ev = {"query": q, "position": r["position"], "url": r["url"], "title": r.get("title") or ""}
            if kind != "directory":
                o = seen_by_domain.setdefault(d, {"domain": d, "evidence": [], "articles": 0})
                o["evidence"].append(ev)
                on_topic = relevance.topic_share(words, ev["title"])[0]
                o["articles"] += bool((INFO_TITLE.search(ev["title"]) or ARTICLE_PATH.search(urlsplit(r["url"]).path or "")) and (on_topic or 0) >= 0.5)
            if kind == "candidate":
                candidates.setdefault(d, {"domain": d, "evidence": []})["evidence"].append(ev)
            else:
                src = sources.setdefault(d, {"domain": d, "kind": kind, "pages": [], "companies_found": []})
                if r["url"] not in src["pages"]:
                    src["pages"].append(r["url"])
                if kind == "list page":  # a list article on a company's own site: the company itself is a candidate too
                    candidates.setdefault(d, {"domain": d, "evidence": []})["evidence"].append(ev)
    # directories and list pages only help find names: every company they link to is verified on its own website below
    list_pages = [u for s in sources.values() for u in s["pages"][:2]][:8]
    fetched = await fetch(list_pages) if list_pages else {}
    for s in sources.values():
        for u in s["pages"][:2]:
            page = fetched.get(u) or {}
            for d in extract_listed_companies(page.get("final_url") or u, page.get("links") or [], skip | set(sources)):
                s["companies_found"].append(d)
                candidates.setdefault(d, {"domain": d, "evidence": [], "found_via": []}).setdefault("found_via", []).append(s["domain"])
    found = [c for c in candidates.values() if c["evidence"]]
    listed = [c for c in candidates.values() if not c["evidence"]]  # named only by a directory or list page: verified on their own budget
    ranked = sorted(found, key=lambda c: (-len({e["query"] for e in c["evidence"]}), min(e["position"] for e in c["evidence"])))[:max_candidates]
    ranked += sorted(listed, key=lambda c: -len(set(c.get("found_via") or [])))[:max_listed]
    home = {c["domain"]: f"https://{c['domain']}/" for c in ranked}
    # the page the search engine returned, when it is not the homepage: a directory's listing page shows its structure best
    landing = {c["domain"]: u for c in ranked for u in [next((e["url"] for e in c["evidence"] if (urlsplit(e["url"]).path or "/") != "/"), None)] if u}
    pages = await fetch(list(dict.fromkeys(list(home.values()) + list(landing.values())))) if home else {}
    detail_urls: dict[str, list[str]] = {}
    for c in ranked:
        p = pages.get(home[c["domain"]]) or {}
        links = [lk["url"] for lk in p.get("links") or []
                 if registrable_domain(urlsplit(lk.get("url") or "").hostname or "") == c["domain"] and _DETAIL.search(urlsplit(lk["url"]).path or "")]
        detail_urls[c["domain"]] = list(dict.fromkeys(links))[:3]
    extra = await fetch([u for v in detail_urls.values() for u in v]) if any(detail_urls.values()) else {}
    verified, unverified = [], []

    def reject(c: dict, category: str, reason: str, facts: dict | None = None) -> None:
        cls = REJECT_CLASS.get(category, "unverified")
        unverified.append({"domain": c["domain"], "category": category, "classification": cls, "classification_label": CLASS_LABEL[cls],
                           "reason": reason, "queries": sorted({e["query"] for e in c["evidence"]}),
                           "evidence_urls": sorted({e["url"] for e in c["evidence"]})[:3], **({"evidence": facts} if facts else {})})
    for c in ranked:
        p = pages.get(home[c["domain"]]) or {}
        if p.get("status") != 200:
            reject(c, "unreadable", f"website could not be read ({p.get('error') or 'no response'})")
            continue
        p = dict(p, final_url=p.get("final_url") or home[c["domain"]])
        verdict = looks_like_directory(p, c["domain"], home[c["domain"]])
        lp = pages.get(landing.get(c["domain"]) or "") or {}
        if not verdict["is_directory"] and lp.get("status") == 200:
            v2 = looks_like_directory(lp, c["domain"], landing[c["domain"]])
            verdict = v2 if v2["is_directory"] else verdict
        if verdict["is_directory"]:  # a directory, listing or marketplace by its page structure: a source of names, never a competitor
            sources.setdefault(c["domain"], {"domain": c["domain"], "kind": "directory", "pages": [home[c["domain"]]], "companies_found": [],
                                             "classification": "directory", "detection": verdict["method"], "signals": verdict["signals"],
                                             "reason": verdict["reason"]})
            continue
        if looks_informational(c["evidence"], p):
            sources.setdefault(c["domain"], {"domain": c["domain"], "kind": "informational", "pages": [e["url"] for e in c["evidence"]][:3], "companies_found": [],
                                             "note": "Appears only with articles and shows no contact, quote, pricing or booking link: a content source, not a competitor."})
            continue
        kind_ = site_kind(c["domain"], p)
        if kind_:
            reject(c, "excluded_type", f"{kind_[0].upper()}{kind_[1:]}: never a business competitor.")
            continue
        docs = [p] + [dict(extra[u], final_url=extra[u].get("final_url") or u) for u in detail_urls[c["domain"]] if (extra.get(u) or {}).get("status") == 200]
        jsonld = [x for d in docs for x in d.get("jsonld") or []]
        business = business_evidence(jsonld, docs)
        svc = service_evidence(services, docs, places)
        strong = [e for e in svc if e["strength"] == "strong"]
        loc = location_evidence(jsonld, docs, inp)
        corpus = " ".join((d.get("title") or "") + " " + (d.get("text") or "")[:6000] for d in docs)
        hits = _audience_hits(inp.get("audience") or [], corpus, places)
        score = score_candidate(svc, services, loc, hits, inp.get("audience") or [], business)
        facts = {"services": svc, "location": loc, "business": business, "audience_matched": hits, "score": score}
        if not business:
            reject(c, "not_a_business", "Its website shows no sign of a business: no business structured data, no contact, quote or booking link and no phone number.", facts)
            continue
        if not strong:
            reject(c, "no_service_overlap", "None of your services is named in its titles, headings, links or descriptions"
                   + (" (only a passing mention in body text)." if svc else "."), facts)
            continue
        if sum(e["mentions"] for e in strong) < 2:
            reject(c, "weak_match", f"Only one weak sign of overlap (“{strong[0]['service']}” named once): one match is not enough.", facts)
            continue
        local_searches = {e["query"] for e in c["evidence"] if ((query_meta or {}).get(e["query"]) or {}).get("place") or places}
        if not loc["match"] and not loc.get("other_region") and loc["value"] == "Not found on the website" and len(local_searches) >= 2:
            # no location on its website, but it is found repeatedly in the market's searches: a business competitor whose geography is
            # not confirmed (geographic confidence low), not a rejection
            loc = dict(loc, match="search_only", level="search_only", source=f"seen in {len(local_searches)} searches for your market; "
                       "no address or service area on its website", place=(places[0] if places else None))
            facts["location"] = loc
        if not loc["match"] and not loc.get("other_region") and loc["value"] == "Not found on the website":
            reject(c, "location_unverified", f"It offers your services, but its website shows no address, service area or mention of "
                   f"{inp.get('market_label') or 'your market'} (ranking for a local search does not prove it serves the area). "
                   "A potential competitor, not verified.", facts)
            continue
        if not loc["match"]:
            reject(c, "outside_market", (f"It serves {loc['other_region']}, not your market (stated location: {loc['value']})." if loc.get("other_region") else
                                         f"No address, service area or mention of {inp.get('market_label') or 'your market'} on its website "
                                         f"(stated location: {loc['value']})."), facts)
            continue
        if score["score"] < MIN_SCORE:
            reject(c, "low_relevance", f"Relevance {score['score']}/100 is below {MIN_SCORE}.", facts)
            continue
        common = [e["service"] for e in strong]
        direct = loc["match"] == "local" and (len(common) >= 2 or len(common) >= max(1, len(services)) / 2)  # local + 2 shared services
        wider = loc["match"] in ("region", "national", "search_only", "mentioned")
        geo = GEO_CONFIDENCE.get(loc.get("level") or "", "unknown")
        seen_q = {e["query"] for e in c["evidence"]}
        positions = [e["position"] for e in c["evidence"]]
        # Stage 3 validation: is it the same kind of business? (a different business model meeting the same need is indirect; a
        # marketplace is not a competitor; thin or conflicting evidence waits for the owner's review)
        val = competitor_validation.validate(inp.get("business_model"), competitor_validation.candidate_model(docs), strong_services=common,
                                             services=services, location_match=loc["match"], relevance=score["score"],
                                             rule_classification="direct" if direct else "indirect" if wider else "related")
        if val["verdict"] == "not_competitor":
            reject(c, "not_competitor", " ".join(val["reasons"][1:]), dict(facts, validation=val))
            continue
        if val["model_relation"] == "different" and direct:
            direct, wider = False, True
        by_service = service_relationships(svc, c["evidence"], query_meta, loc["match"] == "local")
        why = (f"Its own website lists {len(common)} of your {len(services)} services ({', '.join(common[:4])}{'…' if len(common) > 4 else ''}) "
               f"and serves {(loc['place'] or 'your market').title()} ({loc['source']}); relevance {score['score']}/100.")
        verified.append({
            "domain": c["domain"], "name": company_name(jsonld, p.get("title"), c["domain"]), "website": p.get("final_url") or home[c["domain"]],
            "location": loc["value"], "local": loc["match"] == "local",
            "services_in_common": common, "matching_services": common, "type": "Direct" if direct else "Indirect",
            "classification": "direct" if direct else "indirect" if wider else "related", "category": "direct" if direct else "indirect",
            "category_label": CLASS_LABEL["direct" if direct else "indirect"], "location_level": loc.get("level"),
            "geo_confidence": geo, "verification": "verified on its own website", "last_checked": _now(),
            "analysis": offer_analysis(docs, services, places), "confidence": round(score["score"] / 100, 2), "why": why, "ranking_pages": sorted(c["evidence"], key=lambda e: e["position"]),
            "overlapping_keywords": sorted(seen_q), "found_via": sorted(set(c.get("found_via") or [])),
            "visibility": {"searches_seen": len(seen_q), "searches_checked": len(serp_results),
                           "average_position": round(sum(positions) / len(positions), 1) if positions else None,
                           "source": "Observed positions in the SearXNG sample of your discovery searches. Not traffic."},
            "evidence_pages": [d.get("final_url") for d in docs if d.get("final_url")], "by_service": by_service,
            "evidence": dict(facts, market=inp.get("market_label"), discovery_version=DISCOVERY_VERSION),
            "validation": val, "needs_review": val["needs_review"],
        })
    verified.sort(key=lambda v: (v["type"] != "Direct", -v["evidence"]["score"]["score"], -v["visibility"]["searches_seen"]))
    for src in sources.values():  # directories, marketplaces and list pages: never counted as competitors
        src.setdefault("classification", "directory" if src.get("kind") in ("directory", "list page", "list_page", "marketplace") else src.get("kind"))
    vdom = {v["domain"] for v in verified}
    # organic (search) competitors: websites that rank for the market's searches, whatever their business; content competitors: those
    # that rank with articles. Both are separate from business competitors and never include directories or platforms.
    organic = sorted(({"domain": d, "searches_seen": len({e["query"] for e in o["evidence"]}),
                       "best_position": min(e["position"] for e in o["evidence"]), "verified_business_competitor": d in vdom,
                       "pages": sorted({e["url"] for e in o["evidence"]})[:3]}
                      for d, o in seen_by_domain.items() if d not in sources or sources[d].get("kind") == "list page"),
                     key=lambda x: (-x["searches_seen"], x["best_position"]))
    content = [{"domain": d, "articles": o["articles"], "pages": sorted({e["url"] for e in o["evidence"]
                                                                         if INFO_TITLE.search(e["title"]) or ARTICLE_PATH.search(urlsplit(e["url"]).path or "")})[:3]}
               for d, o in seen_by_domain.items() if o["articles"]]
    return {"competitors": verified, "sources": sorted(sources.values(), key=lambda s: -len(s["pages"])), "unverified": unverified,
            "organic_competitors": [o for o in organic if o["searches_seen"] >= 2 or o["best_position"] <= 3][:15],
            "content_competitors": sorted(content, key=lambda x: -x["articles"])[:10], "junk": junk[:40],
            "platforms_ignored": dict(platforms.most_common(15)), "market": inp.get("market_label"), "version": DISCOVERY_VERSION}


# ============================================================================ saved competitors: active, inactive and owner decisions
# Discovery never deletes rows. Each auto-discovered row carries a status in ``details``; the owner's keep/reject decision always
# wins. Only active rows feed Competitor Analysis, gap reports, monitoring and recommendations.
def _now() -> str:
    return utcnow().isoformat(timespec="seconds")


def status_of(c: Competitor) -> str:
    d = c.details or {}
    if d.get("decision") in ("kept", "rejected"):
        return d["decision"]
    if d.get("classification_override") == "directory":  # a directory or list site is never ranked as a competitor
        return "directory"
    if (c.source or "manual") != "keyword_research":
        return "active"
    if d.get("discovery_version") != DISCOVERY_VERSION:
        return d.get("status") if d.get("status") in ("inactive", "needs_review") else "needs_review"
    return d.get("status") or "active"


def is_active(c: Competitor) -> bool:
    return status_of(c) in ("active", "kept")


def active_competitors(db: Session, site_id: int, limit: int | None = None) -> list[Competitor]:
    rows = [c for c in db.scalars(select(Competitor).where(Competitor.site_id == site_id).order_by(Competitor.id)) if is_active(c)]
    return rows[:limit] if limit else rows


def legacy_reason(c: Competitor) -> tuple[str, str]:
    """Why a competitor saved by the earlier discovery is no longer active: (status, reason)."""
    svcs = [s for s in c.services or [] if isinstance(s, str)]
    if svcs and all(is_placeholder(s) for s in svcs):
        return "inactive", f"Matched only default website content ({', '.join(svcs)}), which is not a business service."
    if c.domain in DEV_DOMAINS or c.domain in NEWS_DOMAINS:
        return "inactive", "A programming, reference or news website: never a business competitor."
    return "needs_review", ("Found by the earlier discovery method, which used page titles instead of verified Business Profile services and "
                            "did not check the target location. It needs re-verification, or keep it yourself.")


def competitor_limit() -> int:
    """Active competitors allowed per project (SEO_COMPETITOR_LIMIT, default 10)."""
    from ..config import get_settings

    return get_settings().competitor_limit


# A competitor missing from one run is never retired on that evidence: searches are samples and differ from run to run. A proposed
# retirement is only recommended once this many complete runs in a row (every search answered) did not confirm it, and even then
# it happens only when the owner selects it in the refresh preview.
MISSED_RECOMMEND = 2


def host_key(domain: str | None) -> str:
    """One key per website: "www.acme.com" and "acme.com" are the same; different sub-domains (shop.wixsite.com) stay different."""
    d = (domain or "").strip().lower().rstrip(".")
    return d[4:] if d.startswith("www.") else d


def _saveable(v: dict, excluded: set[str]) -> bool:
    return not (v["domain"] in excluded or directory_detect.is_known(v["domain"]) or is_platform(v["domain"])
                or v.get("classification") == "directory")  # never saved as a competitor


def _new_status(v: dict) -> str:
    """The status a discovered competitor gets when saved: a provisional company verified on its own website as a direct or
    indirect competitor is active; a weaker provisional match, or one validation could not decide, waits for review."""
    verified_company = v.get("category") in ("direct", "indirect")
    return "needs_review" if (v.get("provisional") and not verified_company) or v.get("needs_review") else "active"


def _retirable(c: Competitor) -> bool:
    """An active competitor that discovery itself saved, with no decision by the owner: the only kind a refresh may propose to retire."""
    d = c.details or {}
    return ((c.source or "manual") == "keyword_research" and not d.get("decision") and d.get("discovery_version") == DISCOVERY_VERSION
            and d.get("status") == "active" and is_active(c))


def _brief_found(v: dict) -> dict:
    ev = v.get("evidence") or {}
    return {"domain": v["domain"], "name": v.get("name"), "website": v.get("website"), "classification": v.get("classification"),
            "category_label": v.get("category_label"), "location": v.get("location"), "services": v.get("services_in_common") or [],
            "why": v.get("why"), "geo_confidence": v.get("geo_confidence"), "score": (ev.get("score") or {}).get("score"),
            "evidence_pages": (v.get("evidence_pages") or [])[:3], "provisional": bool(v.get("provisional")), "status_if_saved": _new_status(v)}


def _brief_saved(c: Competitor) -> dict:
    d = c.details or {}
    return {"id": c.id, "domain": c.domain, "name": c.name, "url": c.url, "source": c.source or "manual", "status": status_of(c),
            "decision": d.get("decision"), "classification": classification_of(c), "location": c.location, "services": c.services or [],
            "why": d.get("why"), "checked_at": d.get("checked_at"), "missed_runs": int(d.get("missed_runs") or 0)}


def plan_refresh(rows: list[Competitor], discovery: dict, excluded: set[str], complete: bool, searches: int | None = None,
                 limit: int | None = None) -> dict:
    """What applying a discovery run would change, without changing anything: saved competitors it re-verifies, new ones it would
    add (and whether they fit in the limit), duplicates, protected rows, and the competitors it could retire, each with the reason
    and the evidence stored for it. Nothing is selected for retirement by default."""
    limit = limit or competitor_limit()
    by_dom = {c.domain: c for c in rows}
    by_reg: dict[str, list[Competitor]] = {}
    for c in rows:
        by_reg.setdefault(host_key(c.domain), []).append(c)
    reverify, new, duplicates, skipped = [], [], [], []
    confirmed: set[str] = set()
    for v in discovery.get("competitors") or []:
        dom = v["domain"]
        row = by_dom.get(dom)
        if not _saveable(v, excluded):
            why = ("rejected by you" if row is not None and (row.details or {}).get("decision") == "rejected" else
                   "excluded from discovery" if dom in excluded else "a directory, marketplace or platform: never a competitor")
            skipped.append({"domain": dom, "name": v.get("name"), "reason": why})
            continue
        twins = [c for c in by_reg.get(host_key(dom), []) if c.domain != dom]
        if row is None and twins:  # the same website with or without "www.": merged, never added twice
            row = twins[0]
            duplicates.append({"domain": dom, "saved_as": row.domain, "saved_id": row.id,
                               "reason": f"The same website as the saved competitor {row.domain}: its evidence is merged into that record."})
        if row is not None:
            confirmed.add(row.domain)
            st = status_of(row)
            reverify.append({**_brief_saved(row), "found": _brief_found(v),
                             "action": "re-verify" if is_active(row) else "re-verify (stays as you decided)" if (row.details or {}).get("decision")
                             else "re-verify and reactivate" if _new_status(v) == "active" else "re-verify",
                             "was": st})
        else:
            new.append(_brief_found(v))
    for reg, group in by_reg.items():  # saved twice under different host names
        if len(group) > 1 and reg:
            duplicates.append({"domain": ", ".join(sorted(c.domain for c in group)), "saved_as": group[0].domain, "saved_id": group[0].id,
                               "reason": "Saved more than once (with and without www.). Reject the extra record."})
    protected, retire = [], []
    for c in rows:
        d = c.details or {}
        if c.domain in confirmed:
            continue
        if is_active(c) and (d.get("decision") == "kept" or (c.source or "manual") != "keyword_research"):
            protected.append({**_brief_saved(c), "reason": "Kept by you" if d.get("decision") == "kept" else "Added by you",
                              "note": "Never retired by discovery."})
        elif _retirable(c):
            missed = int(d.get("missed_runs") or 0) + (1 if complete else 0)
            if not complete:
                reason = ("Not found in this run, but some searches failed or returned nothing usable, so its absence is no evidence "
                          "against it. Not recommended.")
            else:
                reason = (f"Not found in this run's {searches} search(es)" if searches else "Not found in this run's searches") + \
                         f"; not confirmed by {missed} complete run(s) in a row (it was last verified {str(d.get('checked_at') or 'on an unknown date')[:10]})."
                reason += " Recommended for retirement." if missed >= MISSED_RECOMMEND else \
                    " One run is not enough evidence: search results change between runs. Not recommended yet."
            ev = d.get("evidence") or {}
            retire.append({**_brief_saved(c), "missed_runs_if_applied": missed, "recommended": complete and missed >= MISSED_RECOMMEND, "reason": reason,
                           "evidence": {"why_it_was_saved": d.get("why"), "location": (ev.get("location") or {}).get("value") or c.location,
                                        "services": [s.get("service") for s in ev.get("services") or [] if isinstance(s, dict)][:8] or (c.services or []),
                                        "evidence_pages": (d.get("evidence_pages") or [])[:3], "last_verified": d.get("checked_at"),
                                        "market": d.get("market"), "found_in_this_run": False}})
    active_now = sum(1 for c in rows if is_active(c))
    reactivating = sum(1 for r in reverify if r["action"] == "re-verify and reactivate")
    slots = max(0, limit - active_now - reactivating)
    fit = 0
    for n in new:
        takes = n["status_if_saved"] == "active"
        n["fits"] = (fit < slots) if takes else True
        n["selected"] = n["fits"]
        fit += takes and n["fits"]
    over = [n["domain"] for n in new if not n["fits"]]
    return {"limit": limit, "active_now": active_now, "slots_free": max(0, limit - active_now), "complete": complete,
            "limit_reached": active_now + reactivating >= limit or bool(over),
            "limit_note": (f"The limit of {limit} active competitors is reached: {len(over)} new competitor(s) do not fit. Select competitors to "
                           "retire below to make room, or reject ones you do not compete with." if over else
                           f"The limit of {limit} active competitors is reached." if active_now + reactivating >= limit else None),
            "reverify": reverify, "new": new, "duplicates": duplicates, "retire_candidates": retire, "protected": protected, "skipped": skipped,
            "summary": {"active_now": active_now, "reverify": len(reverify), "new": len(new), "new_over_limit": len(over), "duplicates": len(duplicates),
                        "retire_candidates": len(retire), "retire_recommended": sum(r["recommended"] for r in retire), "protected": len(protected)}}


def refresh_saved(db: Session, site_id: int, discovery: dict | None, excluded: set[str], complete: bool = True,
                  retire: set[str] | None = None, add: set[str] | None = None, user_id: int | None = None) -> dict:
    """Apply a discovery run to the saved competitors by merging: competitors it found are re-verified (their evidence refreshed,
    the owner's decisions and history kept) and new ones are added while they fit in the limit. Nothing is deleted.

    Saved competitors it did not find are never retired automatically: in a complete run (every search answered) their miss is
    counted (``missed_runs``), and only the domains in ``retire`` - chosen by the owner in the refresh preview - become inactive.
    ``add`` limits which new competitors are added (None: all that fit). With ``discovery=None`` (discovery could not run) only rows
    saved by the earlier discovery method are re-checked."""
    now = _now()
    limit = competitor_limit()
    retire = set(retire or ())
    rows = {c.domain: c for c in db.scalars(select(Competitor).where(Competitor.site_id == site_id))}
    by_reg = {host_key(d): c for d, c in sorted(rows.items(), key=lambda x: x[1].id, reverse=True)}
    saved = updated = skipped = retired = 0
    confirmed: set[str] = set()
    if discovery is not None:
        retiring = {d for d in retire if d in rows and _retirable(rows[d])}
        active_n = sum(1 for d, c in rows.items() if is_active(c) and d not in retiring)
        for v in discovery["competitors"]:
            if not _saveable(v, excluded):
                continue
            row = rows.get(v["domain"]) or by_reg.get(host_key(v["domain"]))  # "www." twin: merged into one record
            if row is None and add is not None and v["domain"] not in add:
                continue
            details = {k: v.get(k) for k in ("why", "ranking_pages", "overlapping_keywords", "visibility", "evidence_pages", "evidence",
                                             "classification", "confidence", "paths", "provisional", "by_service", "category", "category_label",
                                             "geo_confidence", "location_level", "verification", "analysis", "found_via", "validation")}
            verified_company = v.get("category") in ("direct", "indirect")
            details.update(status=_new_status(v), discovery_version=DISCOVERY_VERSION, market=discovery.get("market"), checked_at=now,
                           missed_runs=0, last_confirmed_at=now)
            if v.get("needs_review") and not v.get("provisional"):
                details["reason"] = "Validation could not decide: " + " ".join((v.get("validation") or {}).get("reasons", [])[1:])
            if v.get("provisional"):
                details["reason"] = ("Provisional: verified on its own website, found by the services detected on your website (not yet confirmed) "
                                     "and the saved target market. Confirm your services to firm it up." if verified_company else
                                     "Provisional: found only by the website-detected services and the saved target market. "
                                     "Keep it to use it, or verify your services in the Business Profile.")
            if row is not None:
                old = row.details or {}
                if old.get("decision"):
                    details.update(decision=old["decision"], decided_at=old.get("decided_at"), decided_by=old.get("decided_by"))
                for k in ("classification_override", "service_overrides", "history"):  # the owner's classification survives a rerun
                    if old.get(k):
                        details[k] = old[k]
                prev_services = {r.get("service") for r in old.get("by_service") or [] if isinstance(r, dict)}
                details["history"] = (list(old.get("history") or []) + [{"checked_at": now, "classification": v.get("classification"),
                                       "services": sorted(r["service"] for r in v.get("by_service") or [] if r["classification"] != "related"),
                                       "new_services": sorted({r["service"] for r in v.get("by_service") or []} - prev_services) if prev_services else [],
                                       "average_position": (v.get("visibility") or {}).get("average_position")}])[-20:]
                if not is_active(row) and details.get("decision") != "rejected" and details["status"] == "active":
                    if active_n >= limit:  # reactivating it would pass the limit: refreshed, but left as it was
                        details["status"] = old.get("status") if old.get("status") in ("inactive", "needs_review") else "needs_review"
                        details["reason"] = f"Found again, but the limit of {limit} active competitors is reached."
                        skipped += 1
                    else:
                        active_n += 1
                row.kind, row.location, row.services, row.details, row.verified_at = v["type"], v["location"][:255], v["services_in_common"], details, utcnow()
                updated += 1
                confirmed.add(row.domain)
            elif details["status"] != "active" or active_n < limit:
                db.add(Competitor(site_id=site_id, name=v["name"][:255], url=v["website"][:2048], domain=v["domain"], source="keyword_research",
                                  kind=v["type"], location=v["location"][:255], services=v["services_in_common"], details=details, verified_at=utcnow()))
                active_n += details["status"] == "active"
                saved += 1
                confirmed.add(v["domain"])
            else:
                skipped += 1
    for d, row in rows.items():
        if d in confirmed or (row.source or "manual") != "keyword_research":
            continue
        det = dict(row.details or {})
        if det.get("decision"):  # the owner decided: discovery never overrides it
            continue
        if det.get("discovery_version") == DISCOVERY_VERSION:
            if discovery is None or det.get("status") != "active":
                continue
            if d in retire:  # chosen by the owner in the refresh preview
                missed = int(det.get("missed_runs") or 0) + (1 if complete else 0)
                det.update(status="inactive", missed_runs=missed, checked_at=now, retired_at=now, retired_by=user_id,
                           reason=f"Retired by you on {now[:10]} after reviewing the refresh preview (not confirmed by {missed} complete run(s) in a row).")
                det["history"] = (list(det.get("history") or []) + [{"checked_at": now, "event": "retired", "by": user_id, "missed_runs": missed}])[-20:]
                retired += 1
            elif complete:  # counted, never retired on one run's evidence
                det.update(missed_runs=int(det.get("missed_runs") or 0) + 1, last_missed_at=now)
            else:
                continue
        elif det.get("status") in ("inactive", "needs_review"):
            continue
        else:
            st, why = legacy_reason(row)
            det.update(status=st, reason=why, checked_at=now)
            retired += 1
        row.details = det
    db.flush()
    # "not_saved_limit_10" keeps its name for API clients; it counts competitors left out by the configured limit
    return {"saved": saved, "updated": updated, "not_saved_limit_10": skipped, "no_longer_active": retired}


def decide(db: Session, comp: Competitor, decision: str | None, user_id: int) -> None:
    """The owner's keep/reject decision (None clears it). Rejected domains are also left out of future discovery."""
    det = dict(comp.details or {})
    if decision is None:
        for k in ("decision", "decided_at", "decided_by"):
            det.pop(k, None)
    else:
        det.update(decision=decision, decided_at=_now(), decided_by=user_id)
    comp.details = det
    db.flush()


def classify(db: Session, comp: Competitor, classification: str | None, user_id: int, service: str | None = None) -> None:
    """The owner's classification (direct, indirect, related, directory; None clears it), for the competitor as a whole or for one
    service ("none" removes the relationship for that service). Discovery reruns never override it."""
    if classification is not None and classification not in CLASSIFICATIONS + (("none",) if service else ()):
        raise ValueError("Classification must be direct, indirect, related or directory" + (" (or none for a service)." if service else "."))
    det = dict(comp.details or {})
    if service:
        ov = dict(det.get("service_overrides") or {})
        if classification is None:
            ov.pop(service, None)
        else:
            ov[service[:120]] = classification
        det["service_overrides"] = ov
    elif classification is None:
        det.pop("classification_override", None)
    else:
        det["classification_override"] = classification
    det.update(classified_at=_now(), classified_by=user_id)
    if not service and classification in ("direct", "indirect"):
        comp.kind = classification.title()
    comp.details = det
    db.flush()


def record_observations(db: Session, site_id: int, owner_id: int, searched: dict[str, list[dict]], query_meta: dict[str, dict] | None,
                        country: str | None, lang: str | None, provider: str, market_label: str | None) -> int:
    """Keep every competitor-discovery search as a dated SERP observation (one per query per day), so rankings are compared over
    time instead of being read from a single search. Returns how many were saved."""
    from ..models import SerpReport
    today = utcnow().date()
    n = 0
    for q, results in searched.items():
        if not results:
            continue
        same_day = db.scalars(select(SerpReport).where(SerpReport.site_id == site_id, SerpReport.keyword == q[:200],
                                                       SerpReport.collected_at >= datetime.combine(today, datetime.min.time()))).all()
        if any((r.result or {}).get("kind") == "observation" for r in same_day):
            continue
        meta = (query_meta or {}).get(q) or {}
        db.add(SerpReport(owner_id=owner_id, site_id=site_id, keyword=q[:200], country=(country or "us")[:2], lang=(lang or "en")[:2], provider=provider[:20],
                          collected_at=utcnow(), result={"kind": "observation", "source": "competitor discovery", "service": meta.get("service"),
                                                         "place": meta.get("place"), "market": market_label,
                                                         "results": [{"position": r.get("position"), "url": r.get("url"), "title": r.get("title") or ""}
                                                                     for r in results[:20]],
                                                         "note": "One observation from the search provider's sample on this date. Not a Google ranking guarantee."}))
        n += 1
    db.flush()
    return n


def rejected_domains(db: Session, site_id: int) -> set[str]:
    return {c.domain for c in db.scalars(select(Competitor).where(Competitor.site_id == site_id)) if (c.details or {}).get("decision") == "rejected"}
