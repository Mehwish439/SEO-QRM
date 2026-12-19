"""Website business knowledge profile: what the business is, built from the website's own crawled pages first.

Kinds of item, never mixed:
- ``fact``: read from the site itself (crawled text, JSON-LD, page structure), from stored Search Console rows, from the
  project's settings, or confirmed by the owner. Every crawl or AI fact carries its source URL and the exact quote it was
  checked against.
- ``detected``: a service, product or location the website appears to state (structured data, the site menu, service pages,
  a quote the AI found on a page). It carries a confidence score and its evidence, and it is *not* verified: only the owner
  verifies it (it then becomes a ``fact`` with origin "owner"). Detected items may steer provisional work that says so, never
  verified work.
- ``assumption``: an interpretation (search intent, brand voice, a service the AI named without a verifiable quote). Shown and
  stored as an assumption until the owner confirms it.
- ``rejected``: a detected item the owner said is wrong. It is kept (hidden) so a recheck does not propose it again.

The AI is optional. It proposes values with a quote and the URL it came from; the quote is checked against the stored text of
that page, and only a value whose quote is found (and whose words appear in it) becomes a fact. Everything else stays an
assumption with the reason. Nothing is invented to fill a gap: a section with no evidence is listed as unavailable with the
reason.

Profiles are versioned: every build or owner edit inserts a new ``SiteProfile`` row, older versions stay unchanged.
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import unicodedata
from collections import Counter
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import GscRow, Page, Site, SiteProfile, utcnow
from . import site_scope

SCHEMA = 1
SECTIONS: dict[str, str] = {
    "business": "Business", "services": "Services", "products": "Products", "audience": "Target audience",
    "locations": "Locations and service area", "main_pages": "Main service pages", "supporting_content": "Supporting content",
    "keyword_targets": "Existing keyword targeting", "architecture": "Website architecture", "internal_linking": "Internal linking",
    "search_intent": "Search intent of main pages", "competitors": "Competitors", "visibility": "Organic search visibility",
    "brand_voice": "Brand voice",
}
ORG_TYPES = ("organization", "business", "corporation", "store", "restaurant", "physician", "dentist", "clinic", "attorney",
             "agency", "service", "practice", "medical", "hospital", "school", "church", "mosque", "ngo")
BLOG_SEGMENTS = {"blog", "news", "articles", "article", "insights", "resources", "guides", "guide", "posts", "post", "learn", "library"}
ARTICLE_TYPES = {"article", "blogposting", "newsarticle", "techarticle", "report"}
MAX_PAGES = 500
AI_PAGES = 25
# Sections whose website-read values are only *detected* until the owner verifies them.
DETECTED_SECTIONS = ("services", "products", "locations")
VERIFIED_ORIGINS = ("owner", "settings", "gsc", "website_verified")  # website_verified: strong evidence on the site itself
ROLES = ("primary", "secondary")


class ProfileError(RuntimeError):
    pass


# ----------------------------------------------------------------------------- helpers
def _norm(s: str | None) -> str:
    s = unicodedata.normalize("NFKC", s or "").replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-").replace(" ", " ")
    return " ".join(s.lower().split())


def _words(s: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", _norm(s)) if len(w) > 2]


def _id(section: str, value: str) -> str:
    return section[:3] + "-" + hashlib.sha1(f"{section}|{_norm(value)}".encode()).hexdigest()[:10]


def item(section: str, label: str, value: str, kind: str, origin: str, sources: list[dict] | None = None, note: str = "",
         confidence: float | None = None) -> dict:
    out = {"id": _id(section, f"{label}|{value}"), "label": label, "value": str(value).strip()[:500], "kind": kind, "origin": origin,
           "sources": [{"url": s.get("url"), "quote": (s.get("quote") or "")[:300]} for s in (sources or [])][:5], "note": note[:300]}
    if confidence is not None:
        out["confidence"] = round(float(confidence), 2)
    return out


def is_verified(it: dict, section: str) -> bool:
    """A value the project can rely on. Services, products and locations need the owner's confirmation or strong direct evidence on
    the business's own website (origin ``website_verified``, see service_detect); older profiles stored website-read values in those
    sections as facts: those count as detected, not verified."""
    if not isinstance(it, dict) or it.get("kind") != "fact":
        return False
    return section not in DETECTED_SECTIONS or it.get("origin") in VERIFIED_ORIGINS


def is_detected(it: dict, section: str) -> bool:
    return isinstance(it, dict) and section in DETECTED_SECTIONS and (
        it.get("kind") == "detected" or (it.get("kind") == "fact" and it.get("origin") not in VERIFIED_ORIGINS))


def values(profile: dict | None, sections: tuple[str, ...] | list[str], state: str = "verified") -> list[str]:
    """Distinct values of ``sections`` that are verified (default) or only detected."""
    secs = (profile or {}).get("sections") or {}
    test = is_verified if state == "verified" else is_detected
    out = [str(i.get("value") or "").strip() for sec in sections for i in secs.get(sec) or [] if test(i, sec) and str(i.get("value") or "").strip()]
    return list(dict.fromkeys(out))


def _types(block: Any) -> list[str]:
    t = block.get("@type") if isinstance(block, dict) else None
    return [str(x) for x in (t if isinstance(t, list) else [t]) if x]


def _jsonld_blocks(data: dict) -> list[dict]:
    out = []
    for b in data.get("jsonld") or []:
        if isinstance(b, dict) and isinstance(b.get("@graph"), list):
            out += [g for g in b["@graph"] if isinstance(g, dict)]
        elif isinstance(b, dict):
            out.append(b)
    return out


def _rel_path(site: Site, url: str) -> str:
    path = urlsplit(url).path or "/"
    pre = site_scope.path_prefix(site.url)
    return path[len(pre):] or "/" if pre and path.startswith(pre) else path


def _segment(site: Site, url: str) -> str:
    parts = [p for p in _rel_path(site, url).split("/") if p]
    return parts[0].lower() if parts else ""


# ----------------------------------------------------------------------------- evidence
def collect(db: Session, site: Site) -> dict:
    """Everything the profile is built from, read once (own crawls only; competitor crawls are never used)."""
    from ..api.deps import latest_crawl

    crawl = latest_crawl(db, site.id)
    if crawl is None:
        raise ProfileError("No completed crawl of this website yet. Run a crawl first: the profile is built from the crawled pages.")
    rows = db.scalars(select(Page).where(Page.crawl_id == crawl.id, Page.is_html.is_(True), Page.status_code == 200)
                      .order_by(Page.pagerank.desc()).limit(MAX_PAGES)).all()
    pages = []
    for p in rows:
        if not site_scope.owns_url(db, site, p.url):
            continue
        d = p.data or {}
        pages.append({"url": p.url, "title": p.title or "", "h1": p.h1 or "", "meta": p.meta_description or "", "text": p.text or "",
                      "headings": [h.get("text", "") for h in d.get("headings") or [] if isinstance(h, dict)][:40],
                      "jsonld": _jsonld_blocks(d), "og": d.get("og") or {}, "depth": p.depth, "inlinks": p.inlinks or 0,
                      "pagerank": p.pagerank or 0.0, "found_via": p.found_via, "in_sitemap": p.in_sitemap, "indexable": p.indexable,
                      "words": p.word_count or 0})
    if not pages:
        raise ProfileError("The latest crawl has no readable pages (HTTP 200, HTML) inside this project's address.")
    hi = db.scalar(select(func.max(GscRow.day)).where(GscRow.site_id == site.id, GscRow.dataset.in_(("query_page", "page"))))
    gsc: dict = {"until": hi.isoformat() if hi else None, "queries": [], "totals": None}
    if hi:
        lo = hi - timedelta(days=27)
        q = db.execute(select(GscRow.query, GscRow.page, func.sum(GscRow.clicks), func.sum(GscRow.impressions))
                       .where(GscRow.site_id == site.id, GscRow.dataset == "query_page", GscRow.day.between(lo, hi), GscRow.query.is_not(None))
                       .group_by(GscRow.query, GscRow.page).order_by(func.sum(GscRow.impressions).desc()).limit(300)).all()
        gsc["queries"] = [{"query": a, "page": b, "clicks": round(c or 0), "impressions": round(i or 0)} for a, b, c, i in q
                          if b is None or site_scope.owns_url(db, site, b)]
        t = db.execute(select(func.sum(GscRow.clicks), func.sum(GscRow.impressions), func.count(func.distinct(GscRow.day)))
                       .where(GscRow.site_id == site.id, GscRow.dataset == "page", GscRow.day.between(lo, hi))).one()
        if not t[2]:
            t = db.execute(select(func.sum(GscRow.clicks), func.sum(GscRow.impressions), func.count(func.distinct(GscRow.day)))
                           .where(GscRow.site_id == site.id, GscRow.dataset == "query_page", GscRow.day.between(lo, hi))).one()
        gsc["totals"] = {"from": lo.isoformat(), "to": hi.isoformat(), "clicks": round(t[0] or 0), "impressions": round(t[1] or 0), "days": t[2] or 0}
    from . import service_detect
    from .competitors import active_competitors
    comps = [{"name": c.name, "url": c.url} for c in active_competitors(db, site.id)]
    return {"crawl_id": crawl.id, "crawl_at": (crawl.finished_at or crawl.created_at).isoformat(), "pages": pages, "gsc": gsc, "competitors": comps,
            "scope": site_scope.describe(db, site), "detected": service_detect.from_crawl(db, site, crawl.id)}


# ----------------------------------------------------------------------------- rule-based sections (facts from the crawl)
def rule_sections(site: Site, ev: dict) -> tuple[dict[str, list[dict]], dict[str, str]]:
    from ..keywords.research import classify_intent

    pages = ev["pages"]
    s: dict[str, list[dict]] = {k: [] for k in SECTIONS}
    unavailable: dict[str, str] = {}
    home = min(pages, key=lambda p: (len(_rel_path(site, p["url"]).strip("/")), -p["pagerank"]))

    # JSON-LD: business name, address, service area, offered services
    for p in sorted(pages, key=lambda p: p is not home):
        for b in p["jsonld"]:
            types = [t.lower() for t in _types(b)]
            if not any(any(o in t for o in ORG_TYPES) for t in types):
                continue
            src = [{"url": p["url"], "quote": f"JSON-LD {'/'.join(_types(b))}"}]
            if isinstance(b.get("name"), str) and b["name"].strip():
                s["business"].append(item("business", "Business name", b["name"], "fact", "schema", src))
            for t in _types(b):
                s["business"].append(item("business", "Declared type (schema.org)", t, "fact", "schema", src))
            addrs = b.get("address") if isinstance(b.get("address"), list) else [b.get("address")]
            for a in addrs:
                if isinstance(a, dict):
                    parts = [str(a.get(k)).strip() for k in ("streetAddress", "addressLocality", "addressRegion", "postalCode", "addressCountry")
                             if isinstance(a.get(k), str | int) and str(a.get(k)).strip()]
                    if parts:
                        s["locations"].append(item("locations", "Address (schema.org)", ", ".join(parts), "detected", "schema", src,
                                                   "Stated in the site's structured data; not verified by the owner.", 0.8))
            areas = b.get("areaServed") if isinstance(b.get("areaServed"), list) else [b.get("areaServed")]
            for a in areas:
                name = a.get("name") if isinstance(a, dict) else a
                if isinstance(name, str) and name.strip():
                    s["locations"].append(item("locations", "Service area (schema.org)", name, "detected", "schema", src,
                                               "Stated in the site's structured data; not verified by the owner.", 0.75))
            for key in ("makesOffer", "hasOfferCatalog", "availableService", "medicalSpecialty", "knowsAbout"):
                vals = b.get(key) if isinstance(b.get(key), list) else [b.get(key)]
                for v in vals:
                    entries = v["itemListElement"] if isinstance(v, dict) and isinstance(v.get("itemListElement"), list) else [v]
                    for x in entries:
                        if isinstance(x, dict):
                            x = x["itemOffered"] if isinstance(x.get("itemOffered"), dict) else x
                            name = x.get("name")
                        else:
                            name = x
                        if isinstance(name, str) and 2 < len(name.strip()) < 120:
                            s["services"].append(item("services", f"Service (schema.org {key})", name, "detected", "schema", src,
                                                      "Stated in the site's structured data; not verified by the owner.", 0.85))
    og_name = next((p["og"].get(k) for p in [home] for k in ("og:site_name", "site_name") if isinstance(p["og"], dict) and p["og"].get(k)), None)
    if og_name:
        s["business"].append(item("business", "Site name (Open Graph)", og_name, "fact", "crawl", [{"url": home["url"], "quote": f"og:site_name {og_name}"}]))
    if home["title"]:
        s["business"].append(item("business", "Home page title", home["title"], "fact", "crawl", [{"url": home["url"], "quote": home["title"]}]))
    if home.get("meta"):
        s["business"].append(item("business", "Description (home page meta description)", home["meta"], "fact", "crawl",
                                  [{"url": home["url"], "quote": home["meta"]}]))
    # Services the website states. Strong direct evidence (a dedicated page the site presents as an offer) verifies a service
    # automatically; everything else is detected for the owner to review. Near-duplicates ("SEO" / "SEO Services") merge.
    from . import service_detect as sd
    det = ev.get("detected") or {}
    crawl_day = (ev.get("crawl_at") or "")[:10] or utcnow().strftime("%Y-%m-%d")
    by_key = {sd.key(i["value"]): i for i in s["services"]}
    for d in det.get("services") or []:
        ver = d.get("verification") or {}
        verified = d.get("status") == "verified"
        srcs = [{"url": e["url"], "quote": e["snippet"]} for e in d["evidence"]]
        note = ("Verified automatically from the website: " + ver.get("reason", "") if verified else
                "Found in: " + ", ".join(d["source_labels"]) + ". Not verified: " + ver.get("reason", "needs the owner's review."))
        it = item("services", "Service (verified on the website)" if verified else "Service (detected on the website)", d["name"],
                  "fact" if verified else "detected", "website_verified" if verified else "website", srcs, note, d["confidence"])
        it["evidence"] = {k: ver.get(k) for k in ("page_url", "page_title", "heading", "excerpt", "method") if ver.get(k)}
        it["evidence"]["detection_method"] = "rules (no AI)"
        it["category"] = d.get("category") or d["name"]
        if verified:
            it["verified_at"] = crawl_day
            it["verification_reason"] = ver.get("reason")
        if d["primary_suggested"]:
            it["suggested_role"] = "primary"
        cur = by_key.get(sd.key(d["name"]))
        if cur is None:
            s["services"].append(it)
            by_key[sd.key(d["name"])] = it
        else:  # e.g. a schema-declared service: keep its value, add the website evidence and the stronger status
            cur["sources"] = (cur["sources"] + [x for x in srcs if x not in cur["sources"]])[:5]
            for k in ("evidence", "category", "verified_at", "verification_reason", "suggested_role"):
                if it.get(k):
                    cur[k] = it[k]
            if verified:
                cur.update(kind="fact", origin="website_verified", label=it["label"], note=it["note"],
                           confidence=max(cur.get("confidence") or 0, it["confidence"]))
    have = {_norm(i["value"]) for i in s["locations"]}
    for d in det.get("locations") or []:
        if _norm(d["value"]) in have or (d["label"] == "Address" and any(_norm(d["value"]) in h or h in _norm(d["value"]) for h in have)):
            continue
        it = item("locations", f"{d['label']} (detected on the website)", d["value"], "detected", "website",
                  [{"url": e["url"], "quote": e["snippet"]} for e in d["evidence"]],
                  "Found in: " + ", ".join(sorted({e["where"] for e in d["evidence"]})) + ". Not verified by the owner.", d["confidence"])
        if d.get("parts"):
            it["parts"] = {k: v for k, v in d["parts"].items() if v}
        s["locations"].append(it)

    # Structure: main pages, supporting content, architecture, internal linking
    def is_article(p: dict) -> bool:
        return _segment(site, p["url"]) in BLOG_SEGMENTS or any(t.lower() in ARTICLE_TYPES for b in p["jsonld"] for t in _types(b))

    articles = [p for p in pages if is_article(p)]
    main = [p for p in pages if not is_article(p) and p is not home and (p["depth"] or 0) <= 2 and p["indexable"]][:10]
    for p in main:
        s["main_pages"].append(item("main_pages", "Main page", p["h1"] or p["title"] or p["url"], "fact", "crawl",
                                    [{"url": p["url"], "quote": p["h1"] or p["title"]}], f"{p['inlinks']} internal links in, depth {p['depth']}"))
        if p["h1"] or p["title"]:
            s["keyword_targets"].append(item("keyword_targets", "Page targets (title / H1)", p["h1"] or p["title"], "fact", "crawl",
                                             [{"url": p["url"], "quote": p["title"]}]))
        intent = classify_intent(p["h1"] or p["title"] or "")
        s["search_intent"].append(item("search_intent", p["url"], intent["intent"], "assumption", "rule", [{"url": p["url"], "quote": p["h1"] or p["title"]}],
                                       f"Rule-based estimate from the heading wording (confidence {intent['confidence']}); not measured."))
    if not main:
        unavailable["main_pages"] = "No indexable pages at depth 1-2 other than the home page and articles were found in the crawl."
    for p in articles[:15]:
        s["supporting_content"].append(item("supporting_content", "Article", p["h1"] or p["title"] or p["url"], "fact", "crawl",
                                            [{"url": p["url"], "quote": p["h1"] or p["title"]}], f"{p['words']} words"))
    if not articles:
        unavailable["supporting_content"] = "No blog, news or article pages were found in the crawl."
    seg = Counter(_segment(site, p["url"]) or "(top level)" for p in pages)
    s["architecture"].append(item("architecture", "Pages crawled", str(len(pages)), "fact", "crawl", [], f"HTTP 200 HTML pages of crawl #{ev['crawl_id']}"))
    for name, n in seg.most_common(8):
        s["architecture"].append(item("architecture", "Section", f"/{name}/: {n} page(s)" if name != "(top level)" else f"Top level: {n} page(s)", "fact", "crawl"))
    depth = Counter(p["depth"] for p in pages if p["depth"] is not None)
    if depth:
        s["architecture"].append(item("architecture", "Click depth", ", ".join(f"depth {d}: {n}" for d, n in sorted(depth.items())), "fact", "crawl"))
    orphans = [p for p in pages if p["inlinks"] == 0 and p is not home]
    s["internal_linking"].append(item("internal_linking", "Pages with no internal links in", str(len(orphans)), "fact", "crawl",
                                      [{"url": p["url"], "quote": ""} for p in orphans[:5]], "Found only through the sitemap or redirects."))
    for p in sorted(pages, key=lambda p: -p["inlinks"])[:5]:
        s["internal_linking"].append(item("internal_linking", "Most linked page", p["h1"] or p["title"] or p["url"], "fact", "crawl",
                                          [{"url": p["url"], "quote": ""}], f"{p['inlinks']} internal links in"))

    # Search Console
    gsc = ev["gsc"]
    if gsc["totals"]:
        t = gsc["totals"]
        s["visibility"].append(item("visibility", "Google Search (28 days)", f"{t['impressions']} impressions, {t['clicks']} clicks", "fact", "gsc", [],
                                    f"Search Console {t['from']} to {t['to']}, {t['days']} day(s) with data, filtered to {ev['scope']['rule']}."))
        for q in gsc["queries"][:15]:
            s["keyword_targets"].append(item("keyword_targets", "Search Console query", q["query"], "fact", "gsc",
                                             [{"url": q["page"], "quote": ""}], f"{q['impressions']} impressions, {q['clicks']} clicks (28 days)"))
    else:
        unavailable["visibility"] = "No Search Console data is stored for this project, so organic visibility is not available."
    for c in ev["competitors"]:
        s["competitors"].append(item("competitors", c["name"] or c["url"], c["url"], "fact", "settings", [], "Added to this project as a competitor."))
    if not ev["competitors"]:
        unavailable["competitors"] = "No competitors are configured for this project."
    return s, unavailable


# ----------------------------------------------------------------------------- AI part (optional)
AI_FIELDS = ("business_name", "business_model", "purpose", "services", "products", "audience", "locations")
AI_TARGET = {"business_name": ("business", "Business name"), "business_model": ("business", "Business model"),
             "purpose": ("business", "Website purpose"), "services": ("services", "Service"), "products": ("products", "Product"),
             "audience": ("audience", "Audience"), "locations": ("locations", "Location")}


AI_INSTRUCTION_CHARS = 1100  # the fixed instruction text of ai_prompt
CHARS_PER_TOKEN = 4  # a conservative estimate for English text; used only to keep requests under the configured budget


def _boilerplate(pages: list[dict]) -> set[str]:
    """Sentences repeated on at least half of the pages (menus, footers, cookie notices): sent once at most, never per page."""
    from collections import Counter
    n = len(pages)
    cnt: Counter = Counter()
    for p in pages:
        cnt.update({_norm(x) for x in re.split(r"(?<=[.!?])\s+", " ".join((p.get("text") or "").split())) if len(x) > 20})
    return {k for k, c in cnt.items() if n >= 4 and c >= n / 2}


def page_summary(p: dict, boiler: set[str], text_chars: int = 500) -> str:
    sents = [x for x in re.split(r"(?<=[.!?])\s+", " ".join((p.get("text") or "").split())) if _norm(x) not in boiler]
    text = " ".join(sents)[:text_chars]
    heads = " | ".join(dict.fromkeys(h for h in p.get("headings") or [] if h))[:300]
    return f"URL: {p['url']}\nTITLE: {p['title']}\nH1: {p['h1']}\nHEADINGS: {heads}\nMETA: {p.get('meta') or ''}\nTEXT: {text}"


def ai_batches(site: Site, ev: dict, budget: dict) -> tuple[list[dict], dict]:
    """Compact, deduplicated page summaries in batches that each fit ``budget["input_tokens"]``; at most ``budget["max_calls"]``
    batches. Pages are grouped by detected service (its supporting pages first), then the home page, then by importance.
    Returns (batches [{pages, group, prompt, hash, est_tokens}], {pages_total, pages_sent, pages_skipped, duplicates})."""
    pages = list(ev["pages"])
    boiler = _boilerplate(pages)
    service_of: dict[str, str] = {}
    for d in (ev.get("detected") or {}).get("services") or []:
        for e in d.get("evidence") or []:
            service_of.setdefault((e.get("url") or "").rstrip("/"), d.get("category") or d["name"])
    home = min(pages, key=lambda p: (len(_rel_path(site, p["url"]).strip("/")), -p["pagerank"])) if pages else None
    order = sorted(pages, key=lambda p: (p is not home, p["url"].rstrip("/") not in service_of, service_of.get(p["url"].rstrip("/"), ""), -p["pagerank"]))
    seen, summaries, dups = set(), [], 0
    for p in order:
        sm = page_summary(p, boiler)
        sig = hashlib.sha1(_norm(sm.split("\n", 1)[1]).encode()).hexdigest()  # same content under another URL is sent once
        if sig in seen:
            dups += 1
            continue
        seen.add(sig)
        summaries.append((service_of.get(p["url"].rstrip("/"), "General pages" if p is not home else "Home page"), sm))
    cap = max(1500, int(budget["input_tokens"]) * CHARS_PER_TOKEN - AI_INSTRUCTION_CHARS)
    batches: list[dict] = []
    cur: list[tuple[str, str]] = []
    for grp, sm in summaries:
        sm = sm[:cap]
        if cur and sum(len(x[1]) + 2 for x in cur) + len(sm) > cap:
            batches.append(cur)
            cur = []
        cur.append((grp, sm))
    if cur:
        batches.append(cur)
    kept = batches[: max(1, int(budget["max_calls"]))]
    out = []
    for b in kept:
        body = "\n\n".join(f"GROUP: {g}\n{sm}" for g, sm in b)
        prompt = ai_prompt(site, ev, body)
        out.append({"pages": [sm.split("\n", 1)[0][5:] for _g, sm in b], "groups": sorted({g for g, _ in b}), "prompt": prompt,
                    "hash": hashlib.sha1(body.encode()).hexdigest()[:16], "est_tokens": len(prompt) // CHARS_PER_TOKEN})
    sent = sum(len(b["pages"]) for b in out)
    return out, {"pages_total": len(pages), "pages_sent": sent, "pages_skipped": len(summaries) - sent, "duplicates": dups}


def merge_parsed(answers: list[dict]) -> dict:
    """Merge several batch answers into one: lists concatenated (deduplicated by value), the first non-empty single value kept."""
    out: dict = {}
    for a in answers:
        for k, v in a.items():
            if isinstance(v, list):
                have = {_norm(str(x.get("value") if isinstance(x, dict) else x)) for x in out.setdefault(k, [])}
                out[k] += [x for x in v if _norm(str(x.get("value") if isinstance(x, dict) else x)) not in have]
            elif v and not out.get(k):
                out[k] = v
    return out


def ai_prompt(site: Site, ev: dict, body: str | None = None) -> str:
    if body is None:
        pages = sorted(ev["pages"], key=lambda p: -p["pagerank"])[:AI_PAGES]
        body = "\n\n".join(page_summary(p, set(), 700) for p in pages)
    return (
        "Describe the business behind this website using ONLY the pages below. For every value give the URL of the page it comes "
        "from and a short quote (5-25 words) copied EXACTLY from that page's TITLE, H1, HEADINGS, META or TEXT. If the pages do not "
        "state something, leave it out: do not guess services, qualifications, statistics, prices, locations or customer benefits.\n"
        'Return only JSON: {"business_name": {"value": str, "url": str, "quote": str} | null, "business_model": {...} | null, '
        '"purpose": {...} | null, "services": [{"value": str, "url": str, "quote": str}], "products": [...], "audience": [...], '
        '"locations": [...], "brand_voice": str | null, "not_stated": [str]}\n'
        "brand_voice is your short description of the writing style (it is stored as an interpretation). not_stated lists what a "
        "business profile would normally include but these pages do not say.\n\n" + body)


def verify(value: str, url: str | None, quote: str | None, pages_by_url: dict[str, dict]) -> tuple[bool, str]:
    """Is ``quote`` really on ``url``, and does it support ``value``? (True, "") or (False, reason)."""
    if not quote or len(_norm(quote)) < 3:
        return False, "No quote was given."
    page = pages_by_url.get((url or "").rstrip("/")) or pages_by_url.get(url or "")
    if page is None:
        return False, "The cited URL is not one of the crawled pages."
    hay = _norm(" ".join([page["title"], page["h1"], page["meta"], " ".join(page["headings"]), page["text"]]))
    if _norm(quote).strip(" .\"'") not in hay:
        return False, "The quote was not found on the cited page."
    want = set(_words(value))
    if want and len(want & set(_words(quote))) / len(want) < 0.6:
        return False, "The quote is on the page, but the value is an interpretation of it rather than what it says."
    return True, ""


def ai_sections(parsed: dict, ev: dict) -> tuple[dict[str, list[dict]], dict]:
    pages_by_url = {}
    for p in ev["pages"]:
        pages_by_url[p["url"]] = p
        pages_by_url[p["url"].rstrip("/")] = p
    out: dict[str, list[dict]] = {k: [] for k in SECTIONS}
    n_items = n_verified = 0
    for field in AI_FIELDS:
        raw = parsed.get(field)
        for v in (raw if isinstance(raw, list) else [raw]):
            if not isinstance(v, dict) or not str(v.get("value") or "").strip():
                continue
            n_items += 1
            section, label = AI_TARGET[field]
            ok, why = verify(str(v["value"]), v.get("url"), v.get("quote"), pages_by_url)
            n_verified += ok
            src = [{"url": v.get("url"), "quote": str(v.get("quote") or "")}] if v.get("url") else []
            kind = ("detected" if section in DETECTED_SECTIONS else "fact") if ok else "assumption"
            out[section].append(item(section, label, str(v["value"]), kind, "ai_verified" if ok else "ai", src,
                                     ("Quote checked on the page; not verified by the owner." if section in DETECTED_SECTIONS else "Quote checked on the page.")
                                     if ok else f"AI suggestion, not verified: {why}", 0.7 if kind == "detected" else None))
    if isinstance(parsed.get("brand_voice"), str) and parsed["brand_voice"].strip():
        out["brand_voice"].append(item("brand_voice", "Writing style", parsed["brand_voice"], "assumption", "ai", [],
                                       "AI interpretation of the pages' wording."))
    not_stated = [str(x)[:200] for x in parsed.get("not_stated") or [] if isinstance(x, str | int)][:15]
    return out, {"items": n_items, "verified": n_verified, "not_stated": not_stated}


def merge(base: dict[str, list[dict]], extra: dict[str, list[dict]]) -> dict[str, list[dict]]:
    """Add ``extra`` items; a value already present (same section and normalised value) keeps the stronger kind and both sources."""
    for sec, items in extra.items():
        have = {_norm(i["value"]): i for i in base.setdefault(sec, [])}
        for it in items:
            cur = have.get(_norm(it["value"]))
            if cur is None:
                base[sec].append(it)
                have[_norm(it["value"])] = it
            else:
                cur["sources"] = (cur["sources"] + [s for s in it["sources"] if s not in cur["sources"]])[:5]
                if STRENGTH.get(it["kind"], 0) > STRENGTH.get(cur["kind"], 0):
                    cur.update(kind=it["kind"], origin=it["origin"], note=it["note"])
                if it.get("confidence") is not None and cur["kind"] == "detected":
                    cur["confidence"] = round(min(0.95, max(cur.get("confidence") or 0, it["confidence"]) + 0.05), 2)
    for sec in base:  # remove exact duplicates from the rule pass itself
        seen, uniq = set(), []
        for it in base[sec]:
            if it["id"] not in seen:
                seen.add(it["id"])
                uniq.append(it)
        base[sec] = uniq
    return base


STRENGTH = {"assumption": 0, "detected": 1, "fact": 2}


def counts(sections: dict[str, list[dict]]) -> dict:
    flat = [(sec, i) for sec, v in sections.items() for i in v]
    return {"facts": sum(i["kind"] == "fact" for _, i in flat), "assumptions": sum(i["kind"] == "assumption" for _, i in flat),
            "detected": sum(is_detected(i, sec) for sec, i in flat), "verified": sum(is_verified(i, sec) and sec in DETECTED_SECTIONS for sec, i in flat),
            "rejected": sum(i["kind"] == "rejected" for _, i in flat)}


def carry_over(sections: dict[str, list[dict]], previous: dict | None, crawl_status: dict[str, int] | None = None) -> int:
    """Keep the owner's decisions from the previous version: verified, corrected, added and rejected items (and roles) survive a
    rebuild; a rejected value is never proposed again. A service verified from the website whose evidence is missing from the new
    crawl (page failed, moved or not crawled) keeps its status and is flagged for recheck instead of disappearing.
    Returns how many decisions were carried."""
    from . import service_detect as sd
    n = 0
    for sec, items in ((previous or {}).get("sections") or {}).items():
        if sec not in sections:
            continue
        for old in items:
            if isinstance(old, dict) and old.get("origin") == "website_verified":
                cur = sections[sec]
                if not any(sd.key(i["value"]) == sd.key(old["value"]) for i in cur):
                    page = (old.get("evidence") or {}).get("page_url")
                    code = (crawl_status or {}).get(page) if page else None
                    why = (f"the supporting page answered HTTP {code} in the latest crawl" if code and code != 200 else
                           "the supporting page was not in the latest crawl" if page and code is None else
                           "the latest crawl no longer shows the website evidence")
                    cur.append({**old, "needs_recheck": {"reason": f"Kept as verified, but {why}. Recheck it.",
                                                         "since": utcnow().strftime("%Y-%m-%d")}})
                continue
            if not isinstance(old, dict) or not (old.get("origin") == "owner" or old.get("kind") == "rejected"):
                continue
            cur = sections[sec]
            idx = next((k for k, i in enumerate(cur) if i["id"] == old["id"] or _norm(i["value"]) == _norm(old["value"])
                        or (old.get("was") and _norm(i["value"]) == _norm(old["was"]))), None)
            if idx is None:
                cur.append(dict(old))
            else:
                fresh = cur[idx]
                cur[idx] = {**old, "sources": (old.get("sources") or []) or fresh.get("sources") or []}
            n += 1
    return n


# ----------------------------------------------------------------------------- build / read / edit
DEFAULT_AI_BUDGET = {"input_tokens": 3000, "output_tokens": 1200, "max_calls": 4, "tokens_per_minute": 6000}


async def _pause(seconds: float) -> None:  # tests replace this
    await asyncio.sleep(seconds)


async def read_with_ai(cfg: dict, batches: list[dict], budget: dict, reuse: dict, progress=None) -> dict:
    """Run the batches one by one within the token budget. Unchanged batches reuse the previous answer (no call). An answer
    that is not a JSON object is retried once with a stricter instruction; a request too large for the model is split in two;
    a rate limit that outlasts the provider's own retries (and the task's fallback provider) stops the remaining batches, keeping
    what was read. Never reports success for a batch that failed."""
    import time

    from ..ai_providers import runs
    from ..ai_providers.errors import AIError, AIRateLimitError, AITokenLimitError
    from ..integrations import ai

    log_: list[dict] = []
    answers: list[dict] = []
    window: list[tuple[float, int]] = []  # (time, tokens) of calls in the last minute, to stay under tokens_per_minute
    queue = list(batches)
    stop_reason = None
    i = 0
    while queue:
        b = queue.pop(0)
        i += 1
        entry = {"n": i, "pages": len(b["pages"]), "groups": b["groups"], "est_tokens": b["est_tokens"], "hash": b["hash"]}
        if stop_reason:
            log_.append({**entry, "status": "skipped", "error": stop_reason})
            continue
        if b["hash"] in reuse:
            answers.append(reuse[b["hash"]])
            log_.append({**entry, "status": "reused", "parsed": reuse[b["hash"]], "note": "Pages unchanged since the last build: previous answer reused."})
            continue
        if progress:
            progress(0.3 + 0.5 * (i - 1) / max(1, len(batches)), f"AI is reading pages (batch {i} of {len(batches)})")
        need = b["est_tokens"] + int(budget["output_tokens"])
        now = time.monotonic()
        window = [(t, n) for t, n in window if now - t < 60]
        if window and sum(n for _t, n in window) + need > budget["tokens_per_minute"]:
            wait = 60 - (now - window[0][0]) + 1
            entry["paced_s"] = round(wait)
            await _pause(wait)
        prompt, tries = b["prompt"], 0
        while True:
            tries += 1
            try:
                answer = await ai.complete(cfg, prompt, max_tokens=int(budget["output_tokens"]))
                window.append((time.monotonic(), need))
                run = runs.last_run.get()
                parsed = runs.json_object(answer)
                if isinstance(parsed, dict):
                    runs.annotate(run and run["run_uid"], {"schema_valid": True, "batch": i})
                    answers.append(parsed)
                    log_.append({**entry, "status": "ok", "provider": cfg.get("provider"), "model": cfg.get("model"), "tries": tries,
                                 "run_uid": run and run["run_uid"], "parsed": parsed, "fell_back_from": cfg.get("_fell_back_from")})
                    break
                runs.annotate(run and run["run_uid"], {"schema_valid": False, "batch": i})
                if tries >= 2:
                    log_.append({**entry, "status": "failed", "error": "The answer was not a JSON object (also after a retry).", "tries": tries,
                                 "provider": cfg.get("provider")})
                    break
                prompt = b["prompt"] + "\n\nYour previous answer was not valid JSON. Return ONLY the JSON object, with no other text."
            except AITokenLimitError as exc:
                if len(b["pages"]) > 1 and tries == 1:  # split the batch in two and try the halves
                    queue[0:0] = split_batch(b)
                    log_.append({**entry, "status": "split", "error": str(exc)[:300]})
                else:
                    log_.append({**entry, "status": "failed", "error": str(exc)[:300], "provider": cfg.get("provider")})
                break
            except AIRateLimitError as exc:
                stop_reason = f"Stopped after a rate limit: {str(exc)[:200]}"
                log_.append({**entry, "status": "failed", "error": str(exc)[:300], "provider": cfg.get("provider"), "tries": tries})
                break
            except AIError as exc:
                log_.append({**entry, "status": "failed", "error": str(exc)[:300], "provider": cfg.get("provider"), "tries": tries})
                break
    ok = [x for x in log_ if x["status"] in ("ok", "reused")]
    failed = [x for x in log_ if x["status"] in ("failed", "skipped")]
    last_ok = next((x for x in reversed(log_) if x["status"] == "ok"), None)
    info = {"used": bool(ok), "partial": bool(ok) and bool(failed), "provider": (last_ok or {}).get("provider") or (cfg.get("provider") if ok else None),
            "model": (last_ok or {}).get("model"), "run_uid": (last_ok or {}).get("run_uid"), "fell_back_from": (last_ok or {}).get("fell_back_from"),
            "budget": budget, "batches": log_, "answers": answers,
            "calls": sum(x["status"] == "ok" for x in log_) + sum(x.get("tries", 1) - 1 for x in log_ if x["status"] == "ok")}
    if not ok:
        info["reason"] = "The AI provider did not return usable results: " + "; ".join(x.get("error") or x["status"] for x in failed[:3]) + \
            " Only website detection (no AI) was used."
    elif failed:
        info["reason"] = f"{len(failed)} of {len(log_)} AI batches failed; the profile uses the {len(ok)} that succeeded plus website detection."
    return info


def split_batch(b: dict) -> list[dict]:
    """Two halves of a batch (by page), with their own prompts."""
    parts = b["prompt"].split("\n\nGROUP: ")
    head, blocks = parts[0], ["GROUP: " + x for x in parts[1:]]
    mid = max(1, len(blocks) // 2)
    out = []
    for chunk in (blocks[:mid], blocks[mid:]):
        if not chunk:
            continue
        body = "\n\n".join(chunk)
        out.append({"pages": [c.split("\nURL: ", 1)[1].split("\n", 1)[0] for c in chunk if "\nURL: " in c], "groups": b["groups"],
                    "prompt": head + "\n\n" + body, "hash": hashlib.sha1(body.encode()).hexdigest()[:16], "est_tokens": (len(head) + len(body)) // CHARS_PER_TOKEN})
    return out


async def build(site_id: int, user_id: int, use_ai: bool = True, progress=None) -> dict:
    """Build a new profile version for ``site_id``. Reads the database and (optionally) one AI call; writes one new row."""
    from ..ai_providers import manager as ai_manager
    from ..ai_providers import runs
    from ..ai_providers.errors import AIError
    from ..db import session_scope
    from ..models import User

    with session_scope() as db:
        site = db.get(Site, site_id)
        if site is None:
            raise ProfileError("Project not found.")
        ev = collect(db, site)
        sections, unavailable = rule_sections(site, ev)
        cfg, ai_info = None, {"used": False}
        if use_ai:
            try:
                cfg = ai_manager.resolve(db, db.get(User, user_id), "site_profile")
                if cfg.get("provider", "none") == "none":
                    cfg, ai_info = None, {"used": False, "reason": "No AI provider is configured."}
            except AIError as exc:
                cfg, ai_info = None, {"used": False, "reason": str(exc)}
        else:
            ai_info = {"used": False, "reason": "AI was not requested."}
        from .settings_store import get_setting
        budget = {**DEFAULT_AI_BUDGET, **{k: v for k, v in get_setting(db, "site_profile_ai").items() if isinstance(v, int | float) and v > 0}}
        batches, coverage = ai_batches(site, ev, budget) if cfg else ([], {})
        prev_row = current(db, site_id)
        reuse = {b.get("hash"): b.get("parsed") for b in (((prev_row.profile or {}).get("ai") or {}).get("batches") or []) if prev_row
                 and isinstance(b, dict) and b.get("status") in ("ok", "reused") and isinstance(b.get("parsed"), dict)} if prev_row else {}
        site_url = site.url
    # The AI calls run outside any database transaction.
    if cfg:
        ai_info = await read_with_ai(cfg, batches, budget, reuse, progress)
        ai_info["coverage"] = coverage
        if ai_info["answers"]:
            extra, stats = ai_sections(merge_parsed(ai_info["answers"]), ev)
            sections = merge(sections, extra)
            ai_info.update(stats)
            for b in ai_info["batches"]:
                if b["status"] == "ok" and b.get("run_uid"):
                    runs.annotate(b["run_uid"], {"quotes_verified": f"{stats['verified']}/{stats['items']}"})
        ai_info.pop("answers", None)
    for sec in ("services", "audience", "locations", "products", "business"):
        if not sections.get(sec) and sec not in unavailable:
            unavailable[sec] = ("Not detected in the site's structured data, menu, service pages or headings"
                                + ("; the AI found no verifiable statement on the pages." if ai_info.get("used")
                                   else "; add it yourself, or run the build with an AI provider to read the page text."))
    with session_scope() as db:
        prev = current(db, site_id)
        codes = {u: c for u, c in db.execute(select(Page.url, Page.status_code).where(Page.crawl_id == ev["crawl_id"]))} if ev["crawl_id"] else {}
        carried = carry_over(sections, prev.profile if prev else None, codes)
    profile = {"schema": SCHEMA, "site_url": site_url, "built_from": {"crawl_id": ev["crawl_id"], "crawl_at": ev["crawl_at"], "pages": len(ev["pages"]),
               "search_console_until": ev["gsc"]["until"], "scope": ev["scope"]["rule"]}, "sections": sections, "unavailable": unavailable, "ai": ai_info,
               "owner_decisions_kept": carried,
               "detection": {"services": len((ev.get("detected") or {}).get("services") or []),
                             "locations": len((ev.get("detected") or {}).get("locations") or []), "method": "rules (no AI)"}}
    with session_scope() as db:
        row = SiteProfile(site_id=site_id, version=_next_version(db, site_id), origin="build", crawl_id=ev["crawl_id"], profile=profile,
                          stats=counts(sections), ai_run_uid=ai_info.get("run_uid"), ai_provider=ai_info.get("provider"),
                          ai_model=ai_info.get("model"), prompt_version=runs.prompt_version("site_profile") if ai_info.get("used") else None,
                          created_by=user_id)
        db.add(row)
        db.flush()
        return out(row)


def _next_version(db: Session, site_id: int) -> int:
    return (db.scalar(select(func.max(SiteProfile.version)).where(SiteProfile.site_id == site_id)) or 0) + 1


def current(db: Session, site_id: int) -> SiteProfile | None:
    return db.scalar(select(SiteProfile).where(SiteProfile.site_id == site_id).order_by(SiteProfile.version.desc()))


def out(row: SiteProfile) -> dict:
    return {"id": row.id, "site_id": row.site_id, "version": row.version, "origin": row.origin, "crawl_id": row.crawl_id, "created_at": row.created_at.isoformat(),
            "stats": row.stats, "ai_run_uid": row.ai_run_uid, "ai_provider": row.ai_provider, "ai_model": row.ai_model,
            "prompt_version": row.prompt_version, "note": row.note, "profile": row.profile, "section_labels": SECTIONS}


EDIT_OPS = ("confirm", "verify", "edit", "remove", "add", "reject", "set_role")


def edit(db: Session, site_id: int, user_id: int, ops: list[dict], note: str = "") -> SiteProfile:
    """Apply owner edits to the current version and store the result as a new version. Owner statements become facts with
    origin "owner"; a crawl fact can be removed or corrected but its original stays in the older version."""
    import copy

    base = current(db, site_id)
    if base is None:
        raise ProfileError("Build the profile first.")
    prof = copy.deepcopy(base.profile)
    secs = prof.setdefault("sections", {})
    stamp = utcnow().strftime("%Y-%m-%d")
    for op in ops:
        kind, sec = op.get("op"), op.get("section")
        if kind not in EDIT_OPS or sec not in SECTIONS:
            raise ProfileError(f"Unknown edit: {kind} in {sec}.")
        items = secs.setdefault(sec, [])
        target = next((i for i in items if i["id"] == op.get("id")), None)
        if kind in ("confirm", "verify", "edit", "remove", "reject", "set_role") and target is None:
            raise ProfileError(f"Item {op.get('id')} is not in section {sec} of the current version.")
        if kind in ("confirm", "verify"):
            target.update(kind="fact", origin="owner", note=f"Verified by the owner on {stamp}. " + str(target.get("note", ""))[:200])
        elif kind == "remove":
            items.remove(target)
        elif kind == "reject":
            target.update(kind="rejected", origin="owner", note=f"Rejected by the owner on {stamp}: not offered / not correct. A recheck will not propose it again.")
            target.pop("role", None)
        elif kind == "set_role":
            role = str(op.get("value") or "").strip().lower()
            if role not in (*ROLES, "none"):
                raise ProfileError("The role must be primary, secondary or none.")
            if sec not in ("services", "products"):
                raise ProfileError("Only services and products have a primary / secondary role.")
            if role == "none":
                target.pop("role", None)
            else:
                target["role"] = role
            if target["kind"] != "fact" or target.get("origin") != "owner":  # choosing a role is the owner's statement that it is offered
                target.update(kind="fact", origin="owner", note=f"Verified by the owner on {stamp} (role set). " + str(target.get("note", ""))[:200])
        elif kind == "edit":
            value = str(op.get("value") or "").strip()
            if not value:
                raise ProfileError("An edited value cannot be empty.")
            target.update(value=value[:500], kind="fact", origin="owner", was=target.get("was") or target["value"][:200],
                          note=f"Corrected by the owner on {stamp}; was: {target['value'][:200]}")
        else:
            value = str(op.get("value") or "").strip()
            if not value:
                raise ProfileError("A new value cannot be empty.")
            new = item(sec, str(op.get("label") or SECTIONS[sec])[:80], value, "fact", "owner", [], f"Added by the owner on {stamp}.")
            if any(i["id"] == new["id"] for i in items):
                raise ProfileError("That value is already in this section.")
            if sec in ("services", "products"):  # near-duplicates ("SEO Services" vs "SEO service") are one service
                from . import service_detect as sd
                twin = next((i for i in items if i["kind"] != "rejected" and sd.key(i["value"]) == sd.key(value)), None)
                if twin is not None:
                    raise ProfileError(f"“{twin['value']}” is already in this section; edit it instead of adding a near-duplicate.")
            if sec in ("services", "products") and str(op.get("role") or "") in ROLES:
                new["role"] = op["role"]
            items.append(new)
    for sec, items in secs.items():
        if items:
            prof.setdefault("unavailable", {}).pop(sec, None)
    row = SiteProfile(site_id=site_id, version=_next_version(db, site_id), origin="edit", crawl_id=base.crawl_id, profile=prof, stats=counts(secs),
                      ai_run_uid=base.ai_run_uid, ai_provider=base.ai_provider, ai_model=base.ai_model, prompt_version=base.prompt_version,
                      note=note[:500], created_by=user_id)
    db.add(row)
    db.flush()
    return row


def for_prompt(profile: dict, max_items: int = 12) -> str:
    """Compact text of a profile for other AI prompts: facts and assumptions in separate lists, so a prompt can tell them apart."""
    facts, assumptions = [], []
    for sec, label in SECTIONS.items():
        for it in [i for i in (profile.get("sections") or {}).get(sec, []) if i.get("kind") != "rejected"][:max_items]:
            line = f"- {label}: {it['label']}: {it['value']}"
            (facts if is_verified(it, sec) else assumptions).append(line + (" (detected on the website, not verified)" if is_detected(it, sec) else ""))
    return ("VERIFIED FACTS (from the website, Search Console, settings or the owner):\n" + ("\n".join(facts) or "- none")
            + "\n\nASSUMPTIONS (not verified; never present these as facts):\n" + ("\n".join(assumptions) or "- none"))


# ----------------------------------------------------------------------------- key details and recheck
def _status(it: dict, sec: str) -> str:
    if is_verified(it, sec) and it.get("origin") == "owner":
        return "verified"
    if is_verified(it, sec) and it.get("origin") == "website_verified":
        return "verified_website"
    if is_verified(it, sec):
        return "from_settings" if it.get("origin") in ("settings", "gsc") else "from_website"
    return "detected" if is_detected(it, sec) else it.get("kind", "assumption")


def address_parts(value: str | None) -> dict:
    """City / region / country from a written address ("1 Elm St, Springfield, IL, 62701, US"); only what is written, never guessed."""
    segs = [x.strip() for x in str(value or "").split(",") if x.strip()]
    out: dict = {}
    if segs and re.fullmatch(r"[A-Za-z]{2}|[A-Za-z .]{4,}", segs[-1]) and len(segs) >= 3:
        from .market import COUNTRY_WORDS
        if segs[-1].lower() in COUNTRY_WORDS:
            out["country"] = segs.pop().upper() if len(segs[-1]) == 2 else segs.pop()
    segs = [x for x in segs if not re.fullmatch(r"[\dA-Z]{3,4}\s?[\dA-Z]{3}|\d{4,6}(-\d{4})?", x)]  # postal codes
    if segs and re.fullmatch(r"[A-Z]{2}", segs[-1]):  # "City, ST" is unambiguous; without a region code the city is not guessed
        out["region"] = segs.pop()
        if segs and not any(ch.isdigit() for ch in segs[-1]):
            out["city"] = segs[-1]
    return out


def key_details(profile: dict | None, site: Site, saved_market: dict | None = None) -> dict:
    """The business details other features rely on, each with where it came from and whether the owner verified it.
    A missing value is reported as missing, never filled in."""
    secs = (profile or {}).get("sections") or {}

    def first(sec: str, label_re: str, prefer_owner: bool = True) -> dict | None:
        cands = [i for i in secs.get(sec) or [] if isinstance(i, dict) and i.get("kind") != "rejected" and re.search(label_re, str(i.get("label") or ""), re.I)]
        cands.sort(key=lambda i: (not (prefer_owner and i.get("origin") == "owner"), STRENGTH.get(i.get("kind"), 0) * -1))
        return cands[0] if cands else None

    def field(it: dict | None, sec: str) -> dict:
        if it is None:
            return {"value": None, "status": "missing", "id": None, "section": sec}
        return {"value": it["value"], "status": _status(it, sec), "id": it["id"], "section": sec, "confidence": it.get("confidence"),
                "source": (it.get("sources") or [{}])[0].get("url")}
    svc = [i for sec in ("services", "products") for i in secs.get(sec) or [] if isinstance(i, dict) and i.get("kind") != "rejected"]
    primary = [i for i in svc if i.get("role") == "primary"]
    secondary = [i for i in svc if i.get("role") == "secondary"]
    unassigned_verified = [i for i in svc if is_verified(i, "services") and not i.get("role")]
    locs = [i for i in secs.get("locations") or [] if isinstance(i, dict) and i.get("kind") != "rejected"]
    addr = next((i for i in sorted(locs, key=lambda i: i.get("origin") != "owner") if re.search(r"address", str(i.get("label")), re.I)), None)
    parts = (addr or {}).get("parts") or address_parts((addr or {}).get("value"))
    areas = list({_norm(i["value"]): i for i in locs if re.search(r"area|serv|city|region|location", str(i.get("label")), re.I)
                  and not re.search(r"address", str(i.get("label")), re.I)}.values())
    name = first("business", r"business name") or first("business", r"site name")
    desc = first("business", r"purpose|description|business model")
    btype = first("business", r"business model|declared type|type")
    mk = saved_market or {}
    return {
        "name": field(name, "business") if name else {"value": site.name, "status": "from_settings", "id": None, "section": "business"},
        "website": {"value": site.url, "status": "from_settings", "id": None, "section": None},
        "description": field(desc, "business"),
        "business_type": field(btype, "business"),
        "primary_services": [field(i, "services") for i in primary],
        "secondary_services": [field(i, "services") for i in secondary],
        "other_verified_services": [field(i, "services") for i in unassigned_verified],
        "detected_services": len([i for i in svc if is_detected(i, "services")]),
        "address": field(addr, "locations"),
        "city": {"value": parts.get("city"), "status": _status(addr, "locations") if addr and parts.get("city") else "missing"},
        "region": {"value": parts.get("region"), "status": _status(addr, "locations") if addr and parts.get("region") else "missing"},
        "country": {"value": parts.get("country"), "status": _status(addr, "locations") if addr and parts.get("country") else "missing"},
        "service_areas": [field(i, "locations") for i in areas],
        "target_market": {"value": ", ".join(x for x in [mk.get("country", "").upper() if mk.get("country") else "", *(mk.get("areas") or [])] if x) or None,
                          "status": "verified" if mk.get("country") or mk.get("areas") else "missing"},
    }


def recheck(db: Session, site: Site, row: SiteProfile | None) -> dict | None:
    """Has a newer crawl changed what the website says it offers? Compares rule-based detection on the latest crawl with the
    profile version (read only). ``meaningful`` is true when a service appears or disappears."""
    from ..api.deps import latest_crawl
    from . import service_detect

    if row is None:
        return None
    built = ((row.profile or {}).get("built_from") or {}).get("crawl_id")
    crawl = latest_crawl(db, site.id)
    old_method = "detection" not in (row.profile or {})  # built before website service detection existed
    if crawl is None or (crawl.id == built and not old_method):
        return {"needed": False, "latest_crawl_id": crawl.id if crawl else None, "built_from_crawl_id": built}
    det = service_detect.from_crawl(db, site, crawl.id)
    secs = (row.profile or {}).get("sections") or {}
    known = {service_detect.key(i["value"]) for sec in ("services", "products") for i in secs.get(sec) or [] if isinstance(i, dict)}
    now = {service_detect.key(d["name"]): d["name"] for d in det["services"] if d["confidence"] >= service_detect.PROVISIONAL_CONFIDENCE}
    detected_before = {service_detect.key(i["value"]): i["value"] for i in secs.get("services") or []
                       if is_detected(i, "services") or (isinstance(i, dict) and i.get("origin") == "website_verified")}
    added = [n for k, n in now.items() if k not in known]
    missing = [v for k, v in detected_before.items() if k not in now and k not in {service_detect.key(d["name"]) for d in det["services"]}]
    return {"needed": True, "meaningful": bool(added or missing), "latest_crawl_id": crawl.id, "built_from_crawl_id": built,
            "new_services": added[:15], "no_longer_found": missing[:15],
            "reason": ("This profile was built before services were detected from the site menu, service pages and headings."
                       if old_method and crawl.id == built else "A newer crawl exists.")}
