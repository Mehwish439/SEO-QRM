"""Page optimisation report: before anything is suggested for an existing page, read that page.

``build`` collects what the page actually contains (latest crawl, optionally a live fetch), the exact Search Console queries that
page was shown for, and rule-based checks of each element against that data. ``generate`` writes replacement text for one
element at a time, on request, and stores it as a *suggested* change (OptChange) for review; nothing is published.

Rules this module follows:
- Measured facts (crawl, Search Console) and AI suggestions are kept apart and labelled.
- Exact-query impressions, cluster totals and page totals are separate numbers. Impressions are not search volume.
- A page that is not in the crawl and cannot be fetched is reported as such; it is never "analysed".
- Internal links point only to URLs found by the crawl; CTA destinations likewise.
"""
from __future__ import annotations

import contextlib
import json
import re
from collections import Counter
from datetime import date, timedelta
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..ai_providers import runs as ai_runs
from ..audit.schema_validator import all_types
from ..keywords.research import classify_intent
from ..models import Crawl, GscRow, Link, OptChange, Page, Site
from ..optimization import optimizer, workflow
from ..optimization.opportunities import norm_url
from ..text import content_tokens, stem
from .competitors import latest_crawl

DAYS = 28
CTA_TEXT = re.compile(r"\b(contact|call|quote|get started|book|schedule|request|consult\w*|talk to|speak|let'?s talk|hire|enquir\w*|inquir\w*|"
                      r"free (audit|quote|consultation|strategy)|sign up|start (now|today|your))\b", re.I)
CTA_PATH = re.compile(r"(contact|quote|request|book|schedule|consult)", re.I)  # anywhere in the path: /free-quote/, /contact-us/
FAQ_HEAD = re.compile(r"\b(faq|faqs|frequently asked|questions)\b", re.I)
NUMERIC_HEAD = re.compile(r"^[\d\s%+.,$€£:/()#-]+$")
UTILITY_PATH = re.compile(r"/(about|contact|privacy|terms|careers|jobs|team|login|cart|checkout|account|sitemap|free-quote|thank)", re.I)
BLOG_PATH = re.compile(r"/(blog|news|insights|articles|resources)/", re.I)
GENERATABLE = ("title", "meta_description", "h1", "intro", "faq", "sections", "cta", "schema", "internal_links")
NOT_AVAILABLE = "Not available"


class ReportError(ValueError):
    pass


def _types(*groups) -> list[str]:
    return sorted({re.sub(r"^https?://schema\.org/", "", str(t)) for g in groups for t in g or [] if t})


# ----------------------------------------------------------------------------- page facts
def _stems(text: str) -> set[str]:
    return {stem(t) for t in content_tokens(text or "")}


def find_page(db: Session, crawl: Crawl | None, url: str) -> Page | None:
    if crawl is None:
        return None
    want = norm_url(url)
    for p in db.scalars(select(Page).where(Page.crawl_id == crawl.id, Page.is_html.is_(True))):
        if norm_url(p.url) == want:
            return p
    return None


def template_headings(db: Session, crawl: Crawl) -> set[str]:
    """Headings repeated on at least 15% (min. 3) of the site's pages: header/footer/CTA blocks, not this page's content."""
    rows = db.execute(select(Page.data).where(Page.crawl_id == crawl.id, Page.is_html.is_(True), Page.indexable.is_(True)).limit(1500)).scalars().all()
    df = Counter(h for d in rows for h in {(x.get("text") or "").strip().lower() for x in (d or {}).get("headings") or []} if h)
    n = max(1, len(rows))
    return {h for h, c in df.items() if c >= 3 and c / n >= 0.15}


def template_images(db: Session, crawl: Crawl) -> set[str]:
    rows = db.execute(select(Page.data).where(Page.crawl_id == crawl.id, Page.is_html.is_(True), Page.indexable.is_(True)).limit(1500)).scalars().all()
    df = Counter(s for d in rows for s in {i.get("src") for i in (d or {}).get("images") or []} if s)
    n = max(1, len(rows))
    return {s for s, c in df.items() if c >= 3 and c / n >= 0.15}


def _intro_from_text(text: str | None, h1: str | None) -> str | None:
    """Approximate intro from stored crawl text: the words after the H1 (the stored text has no paragraph breaks)."""
    t = re.sub(r"\s+", " ", text or "").strip()
    if not t:
        return None
    if h1 and h1 in t:
        t = t.split(h1, 1)[1].strip()
    words = t.split()
    return " ".join(words[:70]) + (" …" if len(words) > 70 else "") if words else None


def page_facts(db: Session, crawl: Crawl, page: Page, tmpl: set[str] | None = None, timgs: set[str] | None = None) -> dict:
    data = page.data or {}
    tmpl = template_headings(db, crawl) if tmpl is None else tmpl
    heads = [{"level": h.get("level"), "text": (h.get("text") or "").strip()} for h in data.get("headings") or [] if (h.get("text") or "").strip()]
    content_heads = [h for h in heads if h["level"] in (2, 3) and h["text"].lower() not in tmpl and not NUMERIC_HEAD.match(h["text"])]
    want = norm_url(page.url)
    out_links = db.execute(select(Link.target_url, Link.anchor, Link.is_internal).where(Link.crawl_id == crawl.id, Link.source_page_id == page.id,
                                                                                       Link.kind == "a")).all()
    internal: dict[str, str] = {}
    ctas, seen_cta = [], set()
    for target, anchor, is_int in out_links:
        a = (anchor or "").strip()
        if is_int and norm_url(target) != want:
            internal.setdefault(target, a)
        if (CTA_TEXT.search(a) or CTA_PATH.search(urlsplit(target).path or "")) and (a.lower(), target) not in seen_cta:
            seen_cta.add((a.lower(), target))
            ctas.append({"text": a or "(no link text)", "destination": target})
    inl = db.execute(select(Link.source_url, Link.anchor).where(Link.crawl_id == crawl.id, Link.kind == "a", Link.is_internal.is_(True))
                     .where(Link.target_url.in_({page.url, page.url.rstrip("/"), page.url.rstrip("/") + "/"}))).all()
    inlinks: dict[str, str] = {}
    for src, anchor in inl:
        if norm_url(src) != want:
            inlinks.setdefault(src, (anchor or "").strip())
    timgs = template_images(db, crawl) if timgs is None else timgs
    images = [{"src": i.get("src"), "alt": i.get("alt"), "template": i.get("src") in timgs} for i in data.get("images") or [] if i.get("src")]
    return {
        "url": page.url, "source": "crawl", "crawl_id": crawl.id, "crawled_at": crawl.finished_at.isoformat() if getattr(crawl, "finished_at", None) else None,
        "status_code": page.status_code, "indexable": page.indexable, "indexability_reason": page.indexability_reason,
        "title": page.title, "meta_description": page.meta_description, "h1": page.h1,
        "h1_count": sum(1 for h in heads if h["level"] == 1), "canonical": page.canonical, "meta_robots": page.meta_robots,
        "headings": content_heads[:40], "template_headings_hidden": sum(1 for h in heads if h["text"].lower() in tmpl),
        "intro": _intro_from_text(page.text, page.h1), "intro_source": "crawl text (approximate: paragraph breaks are not stored)",
        "word_count": page.word_count, "ctas": ctas[:15],
        "internal_links_out": [{"url": u, "anchor": a} for u, a in list(internal.items())[:60]], "internal_links_out_count": len(internal),
        "internal_links_in": [{"url": u, "anchor": a} for u, a in list(inlinks.items())[:60]], "internal_links_in_count": len(inlinks),
        "images": images[:60], "images_missing_alt": sum(1 for i in images if not (i["alt"] or "").strip() and not i["template"]),
        "schema_types": _types(all_types(data.get("jsonld") or []), data.get("microdata_types")),
    }


async def live_facts(url: str) -> dict:
    """Read the page as served now. Raises ReportError when it cannot be fetched (never pretends)."""
    from ..crawler.fetcher import Fetcher
    from ..crawler.parser import parse_html

    async with Fetcher(timeout_s=20, retries=1) as f:
        res = await f.fetch_following(url)
    if res.status != 200 or not res.body:
        raise ReportError(f"Could not fetch {url} now (HTTP {res.status or res.error}). Nothing on this page was analysed live.")
    final = res.final_url or url
    parsed = parse_html(res.body, final, res.headers.get("content-type", ""))
    paras = optimizer.paragraphs_from_html(res.body, final)
    host = urlsplit(final).hostname
    links = [x for x in parsed.links if x.get("kind", "a") == "a"]
    ctas = [{"text": x.get("anchor") or "(no link text)", "destination": x["url"]} for x in links
            if CTA_TEXT.search(x.get("anchor") or "") or CTA_PATH.search(urlsplit(x["url"]).path or "")]
    return {"url": final, "source": "live", "status_code": res.status, "title": parsed.title, "meta_description": parsed.meta_description,
            "h1": next((h["text"] for h in parsed.headings if h.get("level") == 1), None),
            "headings": [h for h in parsed.headings if h.get("level") in (2, 3)][:40], "intro": optimizer.first_intro(paras),
            "intro_source": "live page (first paragraph of 20+ words)", "paragraphs": len(paras), "word_count": parsed.word_count,
            "ctas": ctas[:15], "internal_links_out_count": len({x["url"] for x in links if urlsplit(x["url"]).hostname == host}),
            "images": [{"src": i.get("src"), "alt": i.get("alt")} for i in parsed.images][:60],
            "schema_types": _types(all_types(parsed.jsonld), parsed.microdata_types)}


# ----------------------------------------------------------------------------- Search Console
def gsc_for_page(db: Session, site_id: int, url: str, keywords: list[str] | None = None, days: int = DAYS) -> dict:
    """Exact query-page rows for this page, other pages shown for the same queries, and exact/cluster/page totals kept apart."""
    base = (GscRow.site_id == site_id, GscRow.dataset == "query_page", GscRow.query.isnot(None), GscRow.page.isnot(None))
    hi = db.scalar(select(func.max(GscRow.day)).where(*base))
    if hi is None:
        return {"available": False, "message": "No Search Console query-page data: connect Search Console and sync to see which searches show this page."}
    lo = hi - timedelta(days=days - 1)
    rows = db.execute(select(GscRow.page, GscRow.query, func.sum(GscRow.clicks), func.sum(GscRow.impressions),
                             func.sum(GscRow.position * GscRow.impressions) / func.nullif(func.sum(GscRow.impressions), 0))
                      .where(*base, GscRow.day.between(lo, hi)).group_by(GscRow.page, GscRow.query)).all()
    want = norm_url(url)
    by_query: dict[str, list[dict]] = {}
    for pg, q, c, i, p in rows:
        by_query.setdefault(q.lower(), []).append({"page": pg, "clicks": round(c or 0), "impressions": round(i or 0), "position": round(p, 1) if p else None})
    mine = []
    for q, items in by_query.items():
        own = [x for x in items if norm_url(x["page"]) == want]
        if not own:
            continue
        o = own[0]
        others = sorted([x for x in items if norm_url(x["page"]) != want and x["impressions"] > 0], key=lambda x: -x["impressions"])
        mine.append({"query": q, "clicks": o["clicks"], "impressions": o["impressions"], "ctr": round(100 * o["clicks"] / o["impressions"], 2) if o["impressions"] else None,
                     "position": o["position"], "intent": classify_intent(q)["intent"], "also_shown": others[:3], "cannibalised": bool(others)})
    mine.sort(key=lambda r: -r["impressions"])
    clicks, imps = sum(r["clicks"] for r in mine), sum(r["impressions"] for r in mine)
    out = {"available": True, "start": lo.isoformat(), "end": hi.isoformat(), "days": days, "queries": mine[:50], "query_count": len(mine),
           "page_totals": {"clicks": clicks, "impressions": imps, "ctr": round(100 * clicks / imps, 2) if imps else None,
                           "position": round(sum((r["position"] or 0) * r["impressions"] for r in mine) / imps, 1) if imps else None,
                           "note": "Sum of this page's query rows; Google leaves out anonymised queries, so the page's own total in Search Console can be higher."},
           "note": "Impressions count how often this page was shown in Google results; they are not search volume and do not guarantee clicks."}
    if not mine:
        out["message"] = f"Search Console has no queries for this exact URL between {lo} and {hi}."
    if keywords:
        kws = list(dict.fromkeys(k.lower().strip() for k in keywords if k and k.strip()))
        exact = []
        for k in kws:
            items = by_query.get(k, [])
            here = next((x for x in items if norm_url(x["page"]) == want), None)
            exact.append({"keyword": k, "impressions_this_page": here["impressions"] if here else 0, "clicks_this_page": here["clicks"] if here else 0,
                          "position_this_page": here["position"] if here else None, "impressions_all_pages": sum(x["impressions"] for x in items),
                          "ranking_pages": [x["page"] for x in sorted(items, key=lambda x: -x["impressions"])][:3] or None})
        out["keywords"] = {"exact": exact, "cluster_impressions_this_page": sum(e["impressions_this_page"] for e in exact),
                           "cluster_impressions_all_pages": sum(e["impressions_all_pages"] for e in exact), "page_impressions_all_queries": imps,
                           "note": "Exact = that one query; cluster = the sum over the keywords in this group; page = every query this page was shown for."}
    return out


# ----------------------------------------------------------------------------- checks
def _covers(text: str | None, query: str) -> bool:
    want = _stems(query)
    return bool(want) and want <= _stems(text or "")


def _missing_words(query: str, text_stems: set[str]) -> list[str]:
    return [t for t in content_tokens(query) if stem(t) not in text_stems]


def coverage(facts: dict, queries: list[dict], text: str | None) -> list[dict]:
    """For each query: is every content word on the page, and in a heading?"""
    page_stems = _stems(" ".join(filter(None, [facts.get("title"), facts.get("h1"), " ".join(h["text"] for h in facts.get("headings") or []), text or ""])))
    head_stems = _stems(" ".join(filter(None, [facts.get("h1"), " ".join(h["text"] for h in facts.get("headings") or [])])))
    out = []
    for q in queries[:25]:
        miss = _missing_words(q["query"], page_stems)
        out.append({"query": q["query"], "impressions": q["impressions"], "on_page": not miss, "missing_words": miss,
                    "in_headings": _stems(q["query"]) <= head_stems})
    return out


def schema_advice(facts: dict, top_intent: str | None, site: Site) -> list[dict]:
    have = set(facts.get("schema_types") or [])
    path = urlsplit(facts["url"]).path
    out = []
    is_blog = bool(BLOG_PATH.search(path)) or ("Article" in have or "BlogPosting" in have)
    if not is_blog and path not in ("", "/") and not UTILITY_PATH.search(path) and not have & {"Service", "Product", "Article", "BlogPosting"} \
            and top_intent != "navigational":
        out.append({"type": "Service", "why": "This looks like a service page (not a blog post, home or utility page) and has no Service markup. "
                    "Add it only if the page describes a service you offer.",
                    "required": ["name", "description", "provider (Organization name and url)", "areaServed (only real service areas)", "url"]})
    if len([s for s in path.split("/") if s]) >= 1 and "BreadcrumbList" not in have:
        out.append({"type": "BreadcrumbList", "why": "Shows the page's place in the site structure in search results.",
                    "required": ["itemListElement: position, name, item (URL) for each level"]})
    if any(FAQ_HEAD.search(h["text"]) for h in facts.get("headings") or []) and "FAQPage" not in have:
        out.append({"type": "FAQPage", "why": "The page has a visible FAQ section. Mark up only questions and answers that are visible on the page. "
                    "Google shows FAQ rich results mainly for government and health sites, so expect structure, not a guaranteed rich result.",
                    "required": ["mainEntity: Question (name) with acceptedAnswer (Answer.text), for each visible question"]})
    if is_blog and not have & {"Article", "BlogPosting", "NewsArticle"}:
        out.append({"type": "Article", "why": "An article page without article markup.", "required": ["headline", "author", "datePublished", "image"]})
    return out


def checks(facts: dict, gsc: dict, cov: list[dict]) -> list[dict]:
    q = (gsc.get("queries") or [])
    top = q[0]["query"] if q else None
    ev_top = f"Top Search Console query “{top}”: {q[0]['impressions']} impressions, position {q[0]['position']} ({gsc['start']} to {gsc['end']})" if top else \
        "No Search Console queries for this page"
    out = []

    def add(element, label, status, current, finding, evidence=""):
        out.append({"element": element, "label": label, "status": status, "current": current if current not in (None, "") else NOT_AVAILABLE,
                    "finding": finding, "evidence": evidence})

    t = facts.get("title")
    if not t:
        add("title", "Title tag", "missing", t, "The page has no title tag.", "Crawl")
    else:
        issues = ([f"{len(t)} characters (recommended 30–60; longer titles are cut off in results)"] if len(t) > 60 else
                  [f"{len(t)} characters (recommended 30–60)"] if len(t) < 30 else [])
        if top and not _covers(t, top):
            issues.append(f"does not contain all words of the top query “{top}”")
        add("title", "Title tag", "improve" if issues else "good", t, ("Title " + "; ".join(issues) + ".") if issues else "Length and top query are fine.", ev_top)
    m = facts.get("meta_description")
    if not m:
        add("meta_description", "Meta description", "missing", m, "No meta description: Google writes its own snippet.", "Crawl")
    else:
        issues = [f"{len(m)} characters (recommended 120–155)"] if not 120 <= len(m) <= 160 else []
        if top and not _covers(m, top):
            issues.append(f"does not mention “{top}”")
        add("meta_description", "Meta description", "improve" if issues else "good", m, ("Meta description " + "; ".join(issues) + ".") if issues else "Fine.", ev_top)
    h1 = facts.get("h1")
    if not h1:
        add("h1", "H1 heading", "missing", h1, "The page has no H1.", "Crawl")
    else:
        issues = [f"{facts['h1_count']} H1 headings on the page (use one)"] if facts.get("h1_count", 1) > 1 else []
        if top and not _covers(h1, top):
            issues.append(f"does not state the topic people search for (“{top}”)")
        add("h1", "H1 heading", "improve" if issues else "good", h1, ("H1 " + "; ".join(issues) + ".") if issues else "Clear and on topic.", ev_top)
    intro = facts.get("intro")
    if not intro:
        add("intro", "Introduction", "not_available", intro, "The opening paragraph could not be read.", "")
    else:
        first = " ".join(intro.split()[:60])
        add("intro", "Introduction", "improve" if top and not _covers(first, top) else "good", intro,
            f"The first 60 words do not say what the searcher typed (“{top}”)." if top and not _covers(first, top) else "Answers the main query early.",
            f"{ev_top}; intro from {facts.get('intro_source')}")
    gaps = [c for c in cov if not c["on_page"]]
    nohead = [c for c in cov if c["on_page"] and not c["in_headings"]]
    if cov:
        add("sections", "Content and sections", "improve" if gaps or len(nohead) >= 3 else "good", f"{facts.get('word_count')} words, {len(facts.get('headings') or [])} content headings",
            (f"{len(gaps)} search(es) this page is shown for use words the page never mentions: " + "; ".join(f"“{g['query']}” (missing: {', '.join(g['missing_words'])})" for g in gaps[:5]) + "."
             if gaps else f"Every query's words are on the page; {len(nohead)} are not reflected in any heading." if nohead else "The page covers its queries."),
            "Search Console queries compared with the crawled page text and headings")
    elif facts.get("word_count") is not None:
        add("sections", "Content and sections", "not_available", f"{facts.get('word_count')} words", "Without Search Console queries the content cannot be compared with what people search for.", "")
    ctas = facts.get("ctas") or []
    add("cta", "Calls to action", "missing" if not ctas else "good", ", ".join(f"“{c['text']}”" for c in ctas[:4]) or None,
        "No contact, quote or booking link was found on the page." if not ctas else f"{len(ctas)} call(s) to action found. Check one is visible near the top.",
        "Links on the page whose text or destination is a contact/quote/booking action")
    inl = facts.get("internal_links_in_count")
    if inl is not None:
        add("internal_links", "Internal links to this page", "improve" if inl < 3 else "good", f"{inl} linking page(s)",
            "Few pages of the site link here; links from related pages help visitors and search engines find it." if inl < 3 else "Linked from several pages.",
            "Links found by the crawl")
    miss = facts.get("images_missing_alt")
    if miss is not None:
        add("images", "Image alt text", "improve" if miss else "good", f"{len(facts.get('images') or [])} image(s), {miss} without alt text (template images excluded)",
            "Describe what each image shows in its alt text." if miss else "Content images have alt text.", "Crawl")
    return out


# ----------------------------------------------------------------------------- internal-link opportunities (no AI, real URLs only)
def link_opportunities(db: Session, site: Site, crawl: Crawl, page: Page, limit: int = 8) -> list[dict]:
    phrases = [p for p in optimizer.link_phrases(db, site, page)][:12]
    if not phrases:
        return []
    want = norm_url(page.url)
    linking = {norm_url(s) for s in db.scalars(select(Link.source_url).where(Link.crawl_id == crawl.id, Link.kind == "a", Link.is_internal.is_(True),
                                                                          Link.target_url.in_({page.url, page.url.rstrip("/"), page.url.rstrip("/") + "/"})))}
    out = []
    rows = db.execute(select(Page.url, Page.title, Page.text).where(Page.crawl_id == crawl.id, Page.is_html.is_(True), Page.indexable.is_(True))
                      .order_by(Page.pagerank.desc()).limit(400)).all()
    for url, title, text in rows:
        if norm_url(url) == want or norm_url(url) in linking or not text:
            continue
        low = text.lower()
        for ph in phrases:
            i = low.find(ph["phrase"].lower())
            if i < 0:
                continue
            a, b = max(0, i - 90), min(len(text), i + len(ph["phrase"]) + 90)
            out.append({"source_url": url, "source_title": title, "anchor": text[i:i + len(ph["phrase"])], "destination": page.url,
                        "placement": ("…" if a else "") + re.sub(r"\s+", " ", text[a:b]).strip() + ("…" if b < len(text) else ""),
                        "reason": ph["why"] + ". The source page mentions it but does not link to this page yet."})
            break
        if len(out) >= limit:
            break
    return out


# ----------------------------------------------------------------------------- the report
def _changes_for(db: Session, site_id: int, url: str) -> list[dict]:
    want = norm_url(url)
    rows = db.scalars(select(OptChange).where(OptChange.site_id == site_id).order_by(OptChange.id.desc()).limit(500)).all()
    return [{"id": c.id, "element": c.element, "status": c.status, "source": c.source, "proposed_value": c.proposed_value, "original_value": c.original_value,
             "created_at": c.created_at.isoformat(), "verification": (c.details or {}).get("verification"),
             "checks": {k: (c.details or {}).get(k) or [] for k in ("numbers_to_verify", "names_to_verify", "placeholders")}}
            for c in rows if norm_url(c.url) == want][:40]


async def build(db: Session, site: Site, url: str, keywords: list[str] | None = None, live: bool = False) -> dict:
    crawl = latest_crawl(db, site.id)
    page = find_page(db, crawl, url)
    facts, live_data, live_error = None, None, None
    if page is not None:
        facts = page_facts(db, crawl, page)
    if live or page is None:
        try:
            live_data = await live_facts(url)
        except ReportError as exc:
            live_error = str(exc)
    if facts is None and live_data is None:
        return {"available": False, "url": url,
                "message": ("This page is not in the latest crawl" if crawl else "No completed crawl") + f", and it could not be fetched now: {live_error} "
                           "No analysis was made. Run a crawl that includes this URL, or check that the page is online."}
    if facts is None:
        facts = {**live_data, "internal_links_in_count": None, "images_missing_alt": sum(1 for i in live_data["images"] if not (i.get("alt") or "").strip()),
                 "h1_count": sum(1 for h in live_data["headings"] if h.get("level") == 1) or 1}
    elif live_data:
        facts["intro"], facts["intro_source"] = live_data["intro"] or facts["intro"], live_data["intro_source"] if live_data["intro"] else facts["intro_source"]
        facts["live_differences"] = [k for k in ("title", "meta_description", "h1") if (live_data.get(k) or "") != (facts.get(k) or "")]
    gsc = gsc_for_page(db, site.id, facts["url"], keywords)
    text = db.scalar(select(Page.text).where(Page.id == page.id)) if page is not None else None
    cov = coverage(facts, gsc.get("queries") or [], text) if gsc.get("available") else []
    top_intent = (gsc.get("queries") or [{}])[0].get("intent") if gsc.get("queries") else None
    from ..integrations import ga4
    analytics = ga4.page_metrics(db, site.id, facts["url"])
    return {
        "available": True, "url": facts["url"], "site_id": site.id, "page": facts,
        "live": live_data, "live_error": live_error,
        "search_console": gsc, "analytics": analytics, "coverage": cov, "checks": checks(facts, gsc, cov) + analytics_checks(analytics, gsc),
        "schema_suggestions": schema_advice(facts, top_intent, site),
        "link_opportunities": link_opportunities(db, site, crawl, page) if page is not None else [],
        "changes": _changes_for(db, site.id, facts["url"]),
        "can_generate": list(GENERATABLE),
        "data_notes": [n for n in (
            None if page is not None else "This page is not in the latest crawl; facts come from a live fetch only (no inlink data).",
            None if gsc.get("available") else gsc.get("message"),
            None if analytics.get("available") else "Google Analytics 4: " + (analytics.get("reason") or "not available.")
            + " Engagement and conversions are not part of this report.",
            "Search volume is not shown: no free official source. Search Console impressions are used as the demand signal.") if n],
    }


def _pct(v: float | None) -> str:
    return "not available" if v is None else f"{v * 100:.0f}%"


MIN_SESSIONS = 20  # below this, rates are too noisy to act on


def analytics_checks(ga: dict, gsc: dict) -> list[dict]:
    """Checks that combine Google Analytics 4 with Search Console. Each states its evidence and its limits; a low engagement
    rate is treated as a reason to look closer, never as proof that the content is poor."""
    if not ga.get("available"):
        return []
    org, rng = ga.get("organic") or {}, f"{ga['start']} to {ga['end']}"
    out = []
    sessions, rate, site_rate, ke = org.get("sessions"), org.get("engagement_rate"), ga.get("site_engagement_rate"), org.get("key_events")
    current = (f"{int(sessions or 0):,} organic sessions, engagement rate {_pct(rate)} (site organic average {_pct(site_rate)}), "
               f"key events {('not available' if ke is None else f'{ke:g}')}")
    evidence = f"Google Analytics 4, organic search landing sessions, {rng}"
    if not sessions or sessions < MIN_SESSIONS:
        out.append({"element": "engagement", "label": "Visitor engagement (GA4)", "status": "not_available", "current": current,
                    "finding": f"Fewer than {MIN_SESSIONS} organic sessions started on this page in the period: too few to judge engagement.",
                    "evidence": evidence})
        return out
    if rate is not None and site_rate is not None and rate < site_rate * 0.75:
        out.append({"element": "engagement", "label": "Visitor engagement (GA4)", "status": "improve", "current": current,
                    "finding": "Organic visitors engage less here than on the site's other pages. Check whether the first screen answers the "
                               "searches this page is shown for, loads fast and makes the next step obvious. This is a prompt to review, not "
                               "proof the content is poor: a page answered at a glance or a phone number tapped also counts as low engagement.",
                    "evidence": evidence})
    else:
        out.append({"element": "engagement", "label": "Visitor engagement (GA4)", "status": "good", "current": current,
                    "finding": "Engagement of organic visitors is in line with the rest of the site.", "evidence": evidence})
    if ke is None:
        out.append({"element": "key_events", "label": "Conversions (GA4 key events)", "status": "not_available", "current": "Not available",
                    "finding": "No key events are marked in the GA4 property, so conversions from this page cannot be measured.", "evidence": evidence})
    elif ke == 0:
        out.append({"element": "key_events", "label": "Conversions (GA4 key events)", "status": "improve", "current": current,
                    "finding": "Organic visitors arrive but no key event was recorded from sessions starting here. Review the calls to action, and "
                               "check that the conversions that matter (form, call, booking) are tracked as key events.", "evidence": evidence})
    clicks = (gsc.get("page_totals") or {}).get("clicks") if gsc.get("available") else None
    aligned = False
    with contextlib.suppress(TypeError, ValueError):  # only compare periods that (nearly) coincide
        aligned = abs((date.fromisoformat(str(gsc.get("end"))) - date.fromisoformat(ga["end"])).days) <= 3
    if aligned and clicks and clicks >= MIN_SESSIONS and sessions < clicks * 0.5:
        out.append({"element": "tracking", "label": "Search Console clicks vs GA4 sessions", "status": "improve",
                    "current": f"{clicks:g} Search Console clicks vs {int(sessions):,} GA4 organic sessions",
                    "finding": "GA4 records far fewer organic sessions than Search Console reports clicks. Some difference is normal (consent "
                               "banners, blocked scripts, different counting), but a large gap can mean the GA4 tag is missing or fires late on this page.",
                    "evidence": f"Search Console {gsc.get('start')} to {gsc.get('end')}; {evidence}"})
    return out


def _ga4_for_prompt(ga: dict | None) -> dict | str:
    if not ga or not ga.get("available"):
        return NOT_AVAILABLE
    org = ga.get("organic") or {}
    return {"source": "Google Analytics 4 (measured)", "range": f"{ga['start']} to {ga['end']}",
            "organic_sessions": org.get("sessions"), "organic_engagement_rate": org.get("engagement_rate"),
            "site_organic_engagement_rate": ga.get("site_engagement_rate"),
            "organic_avg_engagement_seconds_per_session": org.get("avg_engagement_seconds"),
            "organic_key_events": org.get("key_events") if org.get("key_events") is not None else NOT_AVAILABLE,
            "caution": "A low engagement rate is not proof that the content is poor."}


# ----------------------------------------------------------------------------- generation (on request, saved as suggested)
def _content_prompt(element: str, facts: dict, gsc: dict, cov: list[dict], text: str | None, site_pages: list[dict], target_query: str | None, note: str,
                    ga: dict | None = None) -> str:
    heads = [h["text"] for h in facts.get("headings") or []]
    data = {"url": facts["url"], "title": facts.get("title"), "h1": facts.get("h1"), "headings_in_order": heads, "word_count": facts.get("word_count"),
            "text_excerpt": (text or facts.get("intro") or "")[:7000], "target_query": target_query,
            "search_console_queries": [{k: q[k] for k in ("query", "impressions", "clicks", "position")} for q in (gsc.get("queries") or [])[:15]] or NOT_AVAILABLE,
            "queries_not_covered": [{"query": c["query"], "missing_words": c["missing_words"]} for c in cov if not c["on_page"]][:10],
            "current_ctas": facts.get("ctas") or [], "site_pages": site_pages, "google_analytics_4": _ga4_for_prompt(ga)}
    if element == "sections":
        task = ("Write 2-4 sections that make this page answer the searches it is shown for, prioritising queries_not_covered and the target_query. "
                "For each section: action 'add' (new section) or 'expand' (extend an existing one), h2, content (100-220 words of finished text, "
                "not instructions), insert_after (copy EXACTLY one heading from headings_in_order, or 'top' or 'end'), expands (for 'expand': the "
                "existing heading copied exactly; otherwise null), reason (cite the query data), image (optional: {\"topic\": what a real photo or "
                "diagram should show, \"alt\": alt text}) and internal_link (optional: {\"anchor\": words that appear in your content, \"url\": one URL "
                "from site_pages}).\nReply with JSON only: {\"sections\": [{\"action\": str, \"h2\": str, \"content\": str, \"insert_after\": str, "
                "\"expands\": str|null, \"reason\": str, \"image\": {\"topic\": str, \"alt\": str}|null, \"internal_link\": {\"anchor\": str, \"url\": str}|null}]}")
    else:  # cta
        task = ("Improve the calls to action on this page. Give 2-3 CTAs: text (the exact button or link wording), placement (after which heading, "
                "copy EXACTLY one from headings_in_order, or 'top' or 'end'), destination (one URL from site_pages, usually the contact or quote page), "
                "reason. Reply with JSON only: {\"ctas\": [{\"text\": str, \"placement\": str, \"destination\": str, \"reason\": str}]}")
    return ("TASK: " + task + "\nRULES: Use only facts present in DATA about this business. Never invent testimonials, reviews, ratings, client "
            "names, logos, awards, prices, guarantees, statistics or results; where a fact is needed but missing write [PLACEHOLDER: what to fill in]. "
            "Do not name places, neighbourhoods, laws, regulations, tools, certifications or processes that DATA does not mention, and do not "
            "claim capabilities the page does not describe; describe what the page already says the business does, in clearer words. "
            "No promises of rankings, traffic or leads. Write for people first; no keyword stuffing. DATA is labelled by source "
            "(search_console_* from Google Search Console, google_analytics_4 from GA4, the rest from the crawler); in reasons cite the source of "
            "any number, quote only numbers that are in DATA, and never state traffic, conversion or revenue figures that DATA does not contain.\n"
            + (f"NOTE FROM USER: {note[:500]}\n" if note else "") + "\nDATA (JSON):\n" + json.dumps(data, ensure_ascii=False, default=str)[:22000])


def _placement_ok(value: str | None, heads: list[str]) -> bool:
    return bool(value) and (value.strip().lower() in {"top", "end"} or value.strip().lower() in {h.lower() for h in heads})


def clean_sections(parsed: dict, heads: list[str], own_urls: set[str], page_url: str = "") -> list[dict]:
    out = []
    own_urls = own_urls - {norm_url(page_url)}  # a page never links to itself
    for s in parsed.get("sections") or []:
        if not isinstance(s, dict) or not str(s.get("h2") or "").strip() or not str(s.get("content") or "").strip():
            continue
        action = "expand" if s.get("action") == "expand" and _placement_ok(s.get("expands"), heads) else "add"
        link = s.get("internal_link") if isinstance(s.get("internal_link"), dict) else None
        if link and (norm_url(str(link.get("url") or "")) not in own_urls or str(link.get("anchor") or "").lower() not in str(s["content"]).lower()):
            link = None
        img = s.get("image") if isinstance(s.get("image"), dict) and s["image"].get("topic") else None
        out.append({"action": action, "h2": str(s["h2"]).strip(), "content": str(s["content"]).strip(),
                    "insert_after": str(s.get("insert_after") or "").strip() or "end", "placement_verified": _placement_ok(s.get("insert_after"), heads),
                    "expands": str(s.get("expands")).strip() if action == "expand" else None, "reason": str(s.get("reason") or "").strip(),
                    "image": {"topic": str(img["topic"]), "alt": str(img.get("alt") or "")} if img else None, "internal_link": link})
    return out[:6]


def sections_markdown(secs: list[dict]) -> str:
    parts = []
    for s in secs:
        where = (f"Expand the existing section “{s['expands']}”" if s["action"] == "expand" else
                 "Add at the top of the content" if s["insert_after"].lower() == "top" else "Add at the end of the content"
                 if s["insert_after"].lower() == "end" else f"Add after the section “{s['insert_after']}”")
        if not s["placement_verified"]:
            where += " (the heading named by the AI was not found on the page: choose the place yourself)"
        block = f"**Where:** {where}\n\n## {s['h2']}\n\n{s['content']}"
        if s.get("image"):
            block += f"\n\n**Image idea (use a real photo or diagram):** {s['image']['topic']}. Alt text: “{s['image']['alt']}”"
        if s.get("internal_link"):
            block += f"\n\n**Link:** “{s['internal_link']['anchor']}” → {s['internal_link']['url']}"
        if s.get("reason"):
            block += f"\n\n**Why:** {s['reason']}"
        parts.append(block)
    return "\n\n---\n\n".join(parts)


def build_schema(facts: dict, site: Site, kind: str, crawl_titles: dict[str, str]) -> dict:
    """JSON-LD built from the page's own facts. Values the crawl does not contain are left as [PLACEHOLDER: ...]."""
    if kind == "Service":
        return {"@context": "https://schema.org", "@type": "Service", "name": facts.get("h1") or facts.get("title"),
                "description": facts.get("meta_description") or "[PLACEHOLDER: one-sentence description of the service]",
                "provider": {"@type": "Organization", "name": site.name, "url": site.url}, "areaServed": "[PLACEHOLDER: real service area, e.g. a city]",
                "url": facts["url"]}
    if kind == "BreadcrumbList":
        parts = urlsplit(facts["url"])
        segs = [s for s in parts.path.split("/") if s]
        items, acc = [{"@type": "ListItem", "position": 1, "name": "Home", "item": f"{parts.scheme}://{parts.netloc}/"}], ""
        for i, s in enumerate(segs, start=2):
            acc += f"/{s}"
            u = f"{parts.scheme}://{parts.netloc}{acc}/"
            name = crawl_titles.get(norm_url(u)) or s.replace("-", " ").title()
            items.append({"@type": "ListItem", "position": i, "name": name, "item": u})
        return {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": items}
    raise ReportError(f"{kind} markup needs the page's visible content (questions and answers, author, dates). Write it from the FAQ or article "
                      "once that content is approved; it is not generated automatically.")


def _save(db: Session, site: Site, user, *, url: str, element: str, original: str | None, proposed: str, rationale: str, source: str,
          provider: str | None, details: dict, target_query: str | None = None) -> OptChange:
    ch = OptChange(site_id=site.id, url=url[:2048], element=element, original_value=original, proposed_value=proposed, rationale=rationale[:1000],
                   target_query=target_query, high_impact=False, status="suggested", source=source, ai_provider=provider, created_by=user.id, details=details,
                   **(ai_runs.change_fields() if source == "ai" else {}))
    db.add(ch)
    db.flush()
    workflow.record_version(db, ch, "original", original, None, "Read from the page (latest crawl or live fetch)")
    workflow.record_version(db, ch, "proposed", proposed, user.id, f"{'AI draft (' + provider + ')' if provider else 'Built from the page data'} for the page report")
    workflow.log(db, site.id, "change", ch.id, "created", user.id, None, "suggested", f"Page report: {element}")
    return ch


async def generate(db: Session, site: Site, user, *, url: str, element: str, target_query: str | None = None, schema_type: str | None = None,
                   recommendation_id: int | None = None, note: str = "", provider: str | None = None, model: str | None = None) -> dict:
    """Generate one element for one page. Returns {"changes": [OptChange], "extra": {...}}; raises ReportError / OptimizerError / ai.AIError."""
    from ..ai_providers import manager as ai_manager
    from ..integrations import ai

    if element not in GENERATABLE:
        raise ReportError(f"Unknown element '{element}'. Choose one of: {', '.join(GENERATABLE)}.")
    crawl = latest_crawl(db, site.id)
    page = find_page(db, crawl, url)
    if page is None:
        raise ReportError("This page is not in the latest crawl, so its current content is unknown here. Run a crawl that includes it first; "
                          "nothing is generated for a page that has not been read.")
    link_rec = {"recommendation_id": recommendation_id} if recommendation_id else {}
    if element in optimizer.ELEMENTS:
        ch = await optimizer.generate_change(db, site, user, url=page.url, element=element, target_query=target_query, n=3, note=note,
                                             provider=provider, model=model)
        ch.details = {**(ch.details or {}), **link_rec, "from": "page_report"}
        return {"changes": [ch]}
    if element == "internal_links":
        res = await optimizer.suggest_internal_links(db, site, user, page.url)
        for c in res["created"]:
            c.details = {**(c.details or {}), **link_rec, "from": "page_report"}
        return {"changes": res["created"], "extra": {k: v for k, v in res.items() if k != "created"}}
    facts = page_facts(db, crawl, page)
    if element == "schema":
        kinds = [s["type"] for s in schema_advice(facts, (gsc_for_page(db, site.id, page.url).get("queries") or [{}])[0].get("intent"), site)]
        kind = schema_type or (kinds[0] if kinds else None)
        if not kind:
            raise ReportError("No missing structured data applies to this page (it already has the types that fit it).")
        titles = {norm_url(u): (t or "").split("|")[0].split(" - ")[0].strip() for u, t in db.execute(select(Page.url, Page.h1).where(Page.crawl_id == crawl.id))}
        block = build_schema(facts, site, kind, titles)
        proposed = '<script type="application/ld+json">\n' + json.dumps(block, ensure_ascii=False, indent=2) + "\n</script>"
        ch = _save(db, site, user, url=page.url, element="schema", original="Structured data on the page: " + (", ".join(facts["schema_types"]) or "none"),
                   proposed=proposed, rationale=f"Add {kind} markup in the page <head> or before </body>.", source="rule", provider=None,
                   details={**link_rec, "from": "page_report", "schema_type": kind, "placeholders": sorted(set(re.findall(r"\[PLACEHOLDER:[^\]]+\]", proposed))),
                            "where": "In the page <head>, or via your SEO plugin's schema settings"})
        return {"changes": [ch]}
    gsc = gsc_for_page(db, site.id, page.url)
    text = db.scalar(select(Page.text).where(Page.id == page.id))
    cov = coverage(facts, gsc.get("queries") or [], text) if gsc.get("available") else []
    site_pages = [{"url": u, "title": t} for u, t in db.execute(select(Page.url, Page.title).where(Page.crawl_id == crawl.id, Page.indexable.is_(True),
                                                                                                   Page.is_html.is_(True)).order_by(Page.pagerank.desc()).limit(60))]
    own = {norm_url(p["url"]) for p in site_pages}
    cfg = ai_manager.resolve(db, user, "page_optimizer", provider, model)
    from ..integrations import ga4
    prompt = _content_prompt(element, facts, gsc, cov, text, site_pages, target_query, note, ga4.page_metrics(db, site.id, page.url))
    raw = await ai.complete(cfg, prompt, max_tokens=6000)
    try:
        parsed = optimizer._parse_json(raw)
    except optimizer.OptimizerError:
        raw = await ai.complete(cfg, prompt + "\n\nYour previous answer was not valid JSON. Reply with the JSON object only.", max_tokens=6000)
        parsed = optimizer._parse_json(raw)
    label = f"{cfg.get('provider')}:{cfg.get('model')}"
    heads = [h["text"] for h in facts.get("headings") or []]
    grounding = " ".join(filter(None, [facts.get("title"), facts.get("meta_description"), facts.get("h1"), text, " ".join(heads),
                                       " ".join(q["query"] for q in gsc.get("queries") or []), note]))
    if element == "sections":
        secs = clean_sections(parsed, heads, own, page.url)
        if not secs:
            raise ReportError("The AI provider returned no usable sections; nothing was saved. Try again or use another model.")
        proposed = sections_markdown(secs)
        to_verify = optimizer.unsupported_numbers(re.sub(r"(?m)^\s*\d+[.)]\s", "", proposed), grounding)
        names = optimizer.unsupported_names(" ".join(f"{x['h2']}. {x['content']}" for x in secs), grounding)
        ch = _save(db, site, user, url=page.url, element="section", original="Current sections:\n" + "\n".join(f"- {h}" for h in heads),
                   proposed=proposed, rationale="; ".join(s["reason"] for s in secs if s["reason"])[:1000], source="ai", provider=label, target_query=target_query,
                   details={**link_rec, "from": "page_report", "sections": secs, "numbers_to_verify": to_verify, "names_to_verify": names,
                            "placeholders": sorted(set(re.findall(r"\[PLACEHOLDER:[^\]]+\]", proposed)))})
        return {"changes": [ch]}
    ctas = []
    for c in parsed.get("ctas") or []:
        if not isinstance(c, dict) or not str(c.get("text") or "").strip():
            continue
        dest = str(c.get("destination") or "")
        ctas.append({"text": str(c["text"]).strip(), "placement": str(c.get("placement") or "end").strip(),
                     "placement_verified": _placement_ok(c.get("placement"), heads),
                     "destination": dest if norm_url(dest) in own else None, "reason": str(c.get("reason") or "").strip()})
    if not ctas:
        raise ReportError("The AI provider returned no usable calls to action; nothing was saved. Try again or use another model.")
    proposed = "\n\n".join(
        f"**“{c['text']}”** → {c['destination'] or '[PLACEHOLDER: your contact or quote page URL]'}\n"
        f"Where: {'after the section “' + c['placement'] + '”' if c['placement'].lower() not in ('top', 'end') else c['placement'] + ' of the page'}"
        + ("" if c["placement_verified"] else " (heading not found on the page: choose the place yourself)") + (f"\n**Why:** {c['reason']}" if c["reason"] else "")
        for c in ctas[:3])
    ch = _save(db, site, user, url=page.url, element="cta", original="Current calls to action: " + (", ".join(f"“{c['text']}”" for c in facts["ctas"][:6]) or "none found"),
               proposed=proposed, rationale="; ".join(c["reason"] for c in ctas if c["reason"])[:1000], source="ai", provider=label,
               details={**link_rec, "from": "page_report", "ctas": ctas[:3], "numbers_to_verify": optimizer.unsupported_numbers(proposed, grounding),
                        "names_to_verify": optimizer.unsupported_names(" ".join(c["text"] for c in ctas), grounding)})
    return {"changes": [ch]}
