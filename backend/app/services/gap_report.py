"""Competitor gap report: exactly what competitors' websites have that this website does not, where it should go on this
website, and (on request) the content to add, drafted by AI from this website's own facts.

Everything in the report is measured from this platform's own crawls of both websites (page titles, H1/H2/H3 headings,
word counts, structured data, URLs). Nothing is estimated from rankings or traffic. Competitor wording is used only as a
list of topics; drafts never copy it, and facts this website has not published are left as [PLACEHOLDER: ...].
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit.schema_validator import all_types
from ..models import Crawl, Page, Site
from ..serp import insight
from ..text import content_tokens, is_question, stem
from . import geo_data
from .competitors import active_competitors, latest_crawl

MATCH = 0.34  # title/H1 similarity above which a competitor page is "about the same thing" as one of ours
COVERED = 0.6  # share of a heading's words that must appear on our page for its topic to count as covered
MIN_WORDS = 150
MAX_PAGES = 1500
SKIP_PATH = re.compile(r"/(privacy|terms|cookie|legal|disclaimer|accessibility|login|log-in|sign-?in|sign-?up|register|cart|checkout|account|"
                       r"wp-admin|wp-login|feed|tag|tags|author|search|sitemap|thank-?you|404)(/|$)|/page/\d+/?$", re.I)


def _place_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


_NOT_PLACES = {"", "mobile"}  # place names that are also everyday words at the end of a slug ("/web-design-mobile/")
# Every state, province and city the platform knows (all markets alike, never one project's), as URL slugs: "/web-design-toronto/",
# "/seo-lahore/" and "/plumber-st-louis-mo/" are location-targeted pages. A trailing two-letter region code is allowed after the place.
_PLACE_SLUGS = sorted(({_place_slug(n) for regs in geo_data.REGIONS.values() for n in regs.values()}
                      | {_place_slug(c) for regs in geo_data.CITIES.values() for cs in regs.values() for c in cs}
                      | {_place_slug(c) for c in insight.CITIES}) - _NOT_PLACES, key=len, reverse=True)
LOCATION_SLUG = r"-(" + "|".join(re.escape(p) for p in _PLACE_SLUGS) + r")(-[a-z]{2})?$"
# Page types are recognised from whole URL path segments (e.g. /pricing/), so a blog post whose slug merely mentions "cost" is not a pricing page.
PAGE_TYPES: list[tuple[str, str, re.Pattern]] = [
    ("pricing", "Pricing / packages page", re.compile(r"^(pricing|prices|packages|plans|rates)$")),
    ("case_studies", "Case studies / portfolio", re.compile(r"^(case-?stud(y|ies)|portfolio|our-work|work|projects|success-stories|results)$")),
    ("testimonials", "Testimonials / reviews page", re.compile(r"^(testimonials?|reviews|client-reviews|what-our-clients-say)$")),
    ("faq", "FAQ page", re.compile(r"^(faqs?|frequently-asked-questions)$")),
    ("about", "About / team page", re.compile(r"^(about|about-us|team|our-team|our-story|who-we-are|leadership)$")),
    ("blog", "Blog / resources", re.compile(r"^(blog|resources|insights|articles|news|guides)$")),
    ("locations", "Location-targeted pages (city or state in the URL)", re.compile(r"^(locations?|service-areas?|areas-we-serve)$|" + LOCATION_SLUG)),
    ("industries", "Industry pages", re.compile(r"^(industries|industry|sectors|who-we-serve)$")),
    ("process", "Process / how-we-work page", re.compile(r"^(process|our-process|how-we-work|approach|our-approach)$")),
    ("careers", "Careers page", re.compile(r"^(careers?|jobs|join-us|join-our-team)$")),
    ("contact", "Contact / quote page", re.compile(r"^(contact|contact-us|get-a-quote|request-a-quote|free-quote|consultation)$")),
    ("free_offer", "Free audit / tool offer", re.compile(r"^free-(audit|analysis|consultation|review|seo-audit|website-audit)$|audit-tool|calculator|grader")),
]
LISTING = re.compile(r"^/(blog|news|resources|insights|articles|category|categories|services?|portfolio)/?$", re.I)


def _has_type(path: str, pat: re.Pattern) -> bool:
    return any(pat.search(seg) for seg in path.lower().strip("/").split("/") if seg)


# Navigation and widget headings are not topics.
GENERIC_HEADINGS = re.compile(r"^(table of contents|contents|in this article|related (posts|articles)|recent posts|categories|tags|share( this)?( post)?|"
                              r"leave a (reply|comment)|comments?|subscribe|newsletter|search|follow us|about the author|you may also like|"
                              r"read more|quick links|contact us|get in touch|menu)\W*$", re.I)


def _boilerplate(pages: list) -> set[str]:
    """Headings repeated on many pages of one site (footer, sidebar, call-to-action blocks): not content."""
    df = Counter(h.lower() for p in pages for h in set(p.heads))
    return {h for h, c in df.items() if c >= 3 and c / max(1, len(pages)) >= 0.15}


WORTH_SCHEMA = {"Organization", "LocalBusiness", "ProfessionalService", "Service", "FAQPage", "Review", "AggregateRating", "Product",
                "Offer", "HowTo", "Article", "BlogPosting", "BreadcrumbList", "VideoObject", "Person", "Event", "Course"}


@dataclass
class P:
    url: str
    path: str
    title: str
    h1: str
    heads: list[str]
    words: int
    schema: list[str]
    core: set[str] = field(default_factory=set)
    text_stems: set[str] = field(default_factory=set)


def _stems(text: str) -> set[str]:
    return {stem(t) for t in content_tokens(text or "")}


def _site_noise(pages: list[P], domain: str, name: str) -> set[str]:
    """Words that appear on most of a site's titles (brand, city, boilerplate) carry no topic."""
    noise = _stems(domain.replace(".", " ").replace("-", " ")) | _stems(name)
    df = Counter(s for p in pages for s in _stems(p.title))
    noise |= {s for s, c in df.items() if len(pages) >= 5 and c / len(pages) > 0.4}
    return noise


def load_pages(db: Session, crawl: Crawl, with_text: bool = False) -> list[P]:
    cols = [Page.url, Page.title, Page.h1, Page.word_count, Page.data] + ([Page.text] if with_text else [])
    rows = db.execute(select(*cols).where(Page.crawl_id == crawl.id, Page.indexable.is_(True), Page.is_html.is_(True))
                      .order_by(Page.pagerank.desc()).limit(MAX_PAGES)).all()
    out = []
    for r in rows:
        url, title, h1, words, data = r[0], r[1] or "", r[2] or "", r[3] or 0, r[4] or {}
        path = urlsplit(url).path or "/"
        heads = [h["text"].strip() for h in data.get("headings") or [] if h.get("level") in (2, 3) and h.get("text")][:40]
        p = P(url=url, path=path, title=title, h1=h1, heads=heads, words=words, schema=all_types(data.get("jsonld") or []))
        if with_text:
            p.text_stems = _stems(" ".join([title, h1, " ".join(heads), (r[5] or "")[:60000]]))
        out.append(p)
    return out


def _topic_page(p: P) -> bool:
    return p.path not in ("", "/") and not SKIP_PATH.search(p.path) and not LISTING.search(p.path) and p.words >= MIN_WORDS and bool(p.title or p.h1)


def _jac(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _slug(text: str) -> str:
    words = [w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in {"the", "a", "an", "and", "of", "for", "in", "to", "your", "our", "with"}]
    return "-".join(words[:6]) or "new-page"


def _gid(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


def _page_out(p: P | None) -> dict | None:
    if p is None:
        return None
    return {"url": p.url, "title": p.title or None, "h1": p.h1 or None, "headings": p.heads[:15], "words": p.words, "schema": p.schema}


def report(db: Session, site: Site) -> dict:
    own_crawl = latest_crawl(db, site.id)
    if own_crawl is None:
        return {"available": False, "reason": "Crawl your website first: the report compares your crawled pages with your competitors' crawled pages."}
    comps = active_competitors(db, site.id)
    crawled = [(c, cr) for c in comps if (cr := latest_crawl(db, site.id, c.id)) is not None]
    if not crawled:
        return {"available": False, "reason": "No competitor has been crawled yet. Crawl at least one competitor (Competitor Analysis → Crawl)."}
    own_all = load_pages(db, own_crawl, with_text=True)
    own = [p for p in own_all if _topic_page(p)]
    own_noise = _site_noise(own_all, urlsplit(site.url).hostname or "", site.name)
    for p in own_all:
        p.core = _stems(f"{p.title} {p.h1}") - own_noise
    base = f"{urlsplit(site.url).scheme}://{urlsplit(site.url).netloc}"
    own_schema = {t for p in own_all for t in p.schema}
    own_words = set().union(*(p.text_stems for p in own_all)) if own_all else set()
    their_cores: list[set[str]] = []
    own_types = {k: [p.url for p in own_all if _has_type(p.path, pat)] for k, _l, pat in PAGE_TYPES}

    missing_pages: list[dict] = []
    sections: list[dict] = []
    type_gaps: dict[str, dict] = {}
    schema_gaps: dict[str, dict] = {}
    questions: dict[str, dict] = {}
    competitors_out = []
    for comp, cr in crawled:
        theirs_all = load_pages(db, cr)
        noise = _site_noise(theirs_all, comp.domain, comp.name)
        theirs = [p for p in theirs_all if _topic_page(p)]
        boiler = _boilerplate(theirs_all)
        brand = [b for b in {" ".join(comp.name.lower().split()[:2]), comp.domain.split(".")[0].lower()} if len(b) > 3]
        for tp in theirs_all:
            tp.heads = [h for h in tp.heads if h.lower() not in boiler and not GENERIC_HEADINGS.match(h.strip()) and not any(b in h.lower() or b in h.lower().replace(" ", "") for b in brand)]
        competitors_out.append({"id": comp.id, "name": comp.name, "domain": comp.domain, "crawl_id": cr.id, "pages": len(theirs_all),
                                "crawled_at": cr.finished_at.isoformat() if cr.finished_at else None,
                                "limit_reached": bool((cr.stats or {}).get("limit_reached"))})
        cinfo = {"id": comp.id, "name": comp.name, "domain": comp.domain}
        for tp in theirs:
            tp.core = _stems(f"{tp.title} {tp.h1}") - noise
            their_cores.append(tp.core)
            if not tp.core:
                continue
            best, score = None, 0.0
            for op in own:
                s = _jac(tp.core, op.core)
                if s > score:
                    best, score = op, s
            if best is not None and score >= MATCH:
                missing = [h for h in tp.heads if (hs := _stems(h) - noise) and len(hs & best.text_stems) / len(hs) < COVERED]
                if missing:
                    sections.append({"id": _gid("section", tp.url, best.url), "kind": "missing_section", "competitor": cinfo,
                                     "their_page": _page_out(tp), "your_page": _page_out(best), "missing_headings": missing[:10],
                                     "similarity": round(score, 2), "word_gap": tp.words - best.words,
                                     "action": f"Add {min(len(missing), 10)} section(s) to your page {best.url}",
                                     "evidence": f"{comp.name}'s page on the same topic covers {len(missing)} sub-topic(s) that your page does not mention "
                                                 f"(compared with your page's headings and text)."})
            else:
                missing_pages.append({"id": _gid("page", tp.url), "kind": "missing_page", "competitor": cinfo, "their_page": _page_out(tp),
                                      "your_page": _page_out(best) if best is not None and score > 0.15 else None, "similarity": round(score, 2),
                                      "suggested_url": f"{base}/{_slug(tp.h1 or tp.title)}/", "_core": tp.core,
                                      "action": "Create a new page", "evidence": f"{comp.name} has a page about this topic; no page on your website "
                                                                                    f"has a title or H1 about it (closest match {round(score * 100)}%)."})
            for h in tp.heads:
                if is_question(h) and 15 < len(h) < 140:
                    hs = _stems(h) - noise - own_noise
                    if hs and len(hs & own_words) / len(hs) < COVERED:
                        q = questions.setdefault(h.lower(), {"question": h, "competitors": {}, "pages": []})
                        q["competitors"][comp.name] = True
                        if len(q["pages"]) < 3:
                            q["pages"].append(tp.url)
        for key, label, pat in PAGE_TYPES:
            examples = [p.url for p in theirs_all if _has_type(p.path, pat)]
            if examples and not own_types[key]:
                g = type_gaps.setdefault(key, {"id": _gid("type", key), "kind": "missing_page_type", "page_type": key, "label": label,
                                               "competitors": [], "examples": [], "suggested_url": f"{base}/{key.replace('_', '-')}/",
                                               "action": f"Create this page type: {label}"})
                g["competitors"].append(comp.name)
                g["examples"].extend(examples[:2])
        their_schema = Counter(t for p in theirs_all for t in set(p.schema))
        for t, n in their_schema.items():
            if t in WORTH_SCHEMA and t not in own_schema:
                g = schema_gaps.setdefault(t, {"id": _gid("schema", t), "kind": "missing_schema", "schema_type": t, "competitors": [], "pages": 0,
                                               "action": f"Add {t} structured data (JSON-LD)"})
                g["competitors"].append(comp.name)
                g["pages"] += n

    # the same missing topic at several competitors is one gap, listed with every competitor that has it
    clusters: list[dict] = []
    for m in sorted(missing_pages, key=lambda m: -(m["their_page"]["words"] or 0)):
        for c in clusters:
            if _jac(c["_core"], m["_core"]) >= 0.5:
                if m["competitor"]["name"] not in [x["competitor"]["name"] for x in c["also"]] and m["competitor"]["name"] != c["competitor"]["name"]:
                    c["also"].append({"competitor": m["competitor"], "their_page": m["their_page"]})
                break
        else:
            clusters.append({**m, "also": []})
    for c in clusters:
        c.pop("_core", None)
        c["competitor_count"] = 1 + len(c["also"])
    clusters.sort(key=lambda c: (-c["competitor_count"], -(c["their_page"]["words"] or 0)))
    sections.sort(key=lambda s: (-len(s["missing_headings"]), -s["word_gap"]))
    q_list = sorted(({"id": _gid("q", k), "kind": "missing_questions", "question": v["question"], "competitors": sorted(v["competitors"]),
                      "pages": v["pages"]} for k, v in questions.items()), key=lambda q: -len(q["competitors"]))
    # what this website has that none of the crawled competitors cover: keep it, link to it, build on it
    strengths = [_page_out(p) for p in own if p.core and max((_jac(p.core, c) for c in their_cores), default=0) < MATCH][:20]
    return {
        "available": True, "site": {"id": site.id, "name": site.name, "url": site.url, "crawl_id": own_crawl.id, "pages": len(own_all)},
        "competitors": competitors_out,
        "missing_pages": clusters[:40], "missing_sections": sections[:40], "missing_page_types": list(type_gaps.values()),
        "missing_schema": sorted(schema_gaps.values(), key=lambda g: -len(g["competitors"])), "missing_questions": q_list[:30],
        "your_strengths": strengths,
        "counts": {"missing_pages": len(clusters), "missing_sections": len(sections), "missing_page_types": len(type_gaps),
                   "missing_schema": len(schema_gaps), "missing_questions": len(q_list), "your_strengths": len(strengths)},
        "method": ("Measured from the latest crawl of your website and of each competitor. A competitor page counts as covered when one of "
                   f"your pages has a title/H1 with at least {int(MATCH * 100)}% of the same topic words (brand and city words removed). "
                   f"A sub-topic counts as covered when {int(COVERED * 100)}% of its heading words appear on your matching page. "
                   "Only crawled pages are compared: pages beyond a crawl's URL limit are not seen."),
    }


def find_item(rep: dict, gap_id: str) -> dict | None:
    for key in ("missing_pages", "missing_sections", "missing_page_types", "missing_schema", "missing_questions"):
        for it in rep.get(key) or []:
            if it["id"] == gap_id:
                return it
    return None


# ----------------------------------------------------------------------------- content drafting (AI, on request)
def site_facts(db: Session, site: Site, crawl_id: int, focus_url: str | None = None) -> dict:
    """Facts this website has published, for grounding: its pages (titles), home page description and the focus page's text."""
    rows = db.execute(select(Page.url, Page.title, Page.meta_description).where(Page.crawl_id == crawl_id, Page.indexable.is_(True), Page.is_html.is_(True))
                      .order_by(Page.pagerank.desc()).limit(60)).all()
    home = next((r for r in rows if urlsplit(r[0]).path in ("", "/")), None)
    facts = {"business": site.name, "website": site.url, "home_description": home[2] if home else None,
             "pages": [{"url": u, "title": t} for u, t, _d in rows if t][:50]}
    if focus_url:
        text = db.scalar(select(Page.text).where(Page.crawl_id == crawl_id, Page.url == focus_url)) or ""
        facts["page_to_extend_text"] = text[:6000]
    return facts


def draft_prompt(item: dict, facts: dict) -> str:
    kind = item["kind"]
    if kind == "missing_section":
        task = (f"Write the new sections to ADD to the page {item['your_page']['url']} (title: {item['your_page']['title']!r}). "
                "Cover each heading in 'missing_topics'. For each section give an H2 (reworded for this business) and 80-180 words of body text. "
                "Say after which existing heading of the page each section belongs ('insert_after', one of the page's headings or 'end').")
    elif kind == "missing_questions":
        task = "Write an FAQ block answering 'missing_topics' (questions) for this business: each answer 40-90 words."
    elif kind == "missing_schema":
        task = (f"Write a {item['schema_type']} JSON-LD block for this business using only facts in SITE; use [PLACEHOLDER: ...] for unknown values. "
                "Put the JSON-LD in one section's 'content'.")
    else:
        task = ("Write a complete new page for this business on the topic in 'topic'. Give: title (30-60 characters), meta_description (120-155 "
                "characters), h1, an intro (60-120 words), 4-7 sections each with an H2 and 80-200 words, an FAQ of 3-5 questions with 40-90 word "
                "answers, and a call to action. Cover the sub-topics in 'missing_topics' where they fit this business.")
    data = {"topic": (item.get("their_page") or {}).get("h1") or (item.get("their_page") or {}).get("title") or item.get("label") or item.get("question"),
            "missing_topics": item.get("missing_headings") or ([item["question"]] if item.get("question") else None)
            or (item.get("their_page") or {}).get("headings") or [],
            "competitor_example_headings": [h for x in [item.get("their_page") or {}] + [a["their_page"] for a in item.get("also") or []] for h in x.get("headings", [])][:30],
            "SITE": facts}
    return ("TASK: " + task + "\nRULES: Write in the voice of the business in SITE, about its own services. Use only facts present in SITE. "
            "Competitor headings are a list of TOPICS only: never copy or paraphrase competitor sentences. Any fact you would need but SITE "
            "does not contain (prices, years, numbers of clients, guarantees, team names, locations, results) must be written as "
            "[PLACEHOLDER: what to fill in]. No invented statistics, awards, reviews or results. No promises of rankings or traffic. "
            "Internal links: only URLs listed in SITE.pages.\n"
            "Reply with JSON only: {\"title\": str|null, \"meta_description\": str|null, \"h1\": str|null, \"intro\": str|null, "
            "\"sections\": [{\"h2\": str, \"content\": str, \"insert_after\": str|null}], \"faq\": [{\"q\": str, \"a\": str}], "
            "\"cta\": str|null, \"internal_links\": [{\"anchor\": str, \"url\": str}]}\n\nDATA (JSON):\n"
            + json.dumps(data, ensure_ascii=False, default=str)[:24000])


def to_markdown(d: dict) -> str:
    out = []
    if d.get("title"):
        out.append(f"Title tag: {d['title']}")
    if d.get("meta_description"):
        out.append(f"Meta description: {d['meta_description']}")
    if d.get("h1"):
        out.append(f"\n# {d['h1']}")
    if d.get("intro"):
        out.append(f"\n{d['intro']}")
    for s in d.get("sections") or []:
        where = f"  (insert after: {s['insert_after']})" if s.get("insert_after") else ""
        out.append(f"\n## {s.get('h2', '')}{where}\n\n{s.get('content', '')}")
    if d.get("faq"):
        out.append("\n## Frequently asked questions")
        out.extend(f"\n### {f.get('q', '')}\n\n{f.get('a', '')}" for f in d["faq"])
    if d.get("cta"):
        out.append(f"\n{d['cta']}")
    if d.get("internal_links"):
        out.append("\nInternal links to add: " + "; ".join(f"“{x['anchor']}” → {x['url']}" for x in d["internal_links"]))
    return "\n".join(out).strip()


def clean_draft(d: dict, facts: dict) -> dict:
    """Keep only well-formed parts and internal links that exist on this website."""
    own = {p["url"] for p in facts.get("pages") or []}
    s = lambda v: str(v).strip() if isinstance(v, str | int | float) and str(v).strip() else None  # noqa: E731
    return {
        "title": s(d.get("title")), "meta_description": s(d.get("meta_description")), "h1": s(d.get("h1")), "intro": s(d.get("intro")),
        "sections": [{"h2": s(x.get("h2")), "content": s(x.get("content")), "insert_after": s(x.get("insert_after"))}
                     for x in d.get("sections") or [] if isinstance(x, dict) and s(x.get("h2")) and s(x.get("content"))][:10],
        "faq": [{"q": s(x.get("q")), "a": s(x.get("a"))} for x in d.get("faq") or [] if isinstance(x, dict) and s(x.get("q")) and s(x.get("a"))][:8],
        "cta": s(d.get("cta")),
        "internal_links": [{"anchor": s(x.get("anchor")), "url": x["url"]} for x in d.get("internal_links") or []
                           if isinstance(x, dict) and x.get("url") in own and s(x.get("anchor"))][:8],
    }
