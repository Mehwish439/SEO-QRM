"""Page intelligence: what a URL is, what role it plays for the business, and which kind of action suits it.

A word count alone never decides that a page is "thin": an author archive or a contact page does not need more text, a
service page usually needs much more useful information than 200 words. Page types reuse the platform's existing classifiers
(``serp.insight.page_type`` and the default-content pattern of the SEO scores) and add the CMS types those do not know.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

from ..serp import insight
from ..services.seo_scores import DEFAULT_CONTENT

TYPES = {
    "homepage": "Homepage", "service": "Service page", "location": "Location page", "landing": "Landing page", "blog_post": "Blog post or article",
    "static": "Static page (about, contact, legal)", "product": "Product page", "category_archive": "Category archive", "tag_archive": "Tag archive",
    "author_archive": "Author archive", "date_archive": "Date archive", "pagination": "Paginated listing", "search": "Internal search results",
    "default_content": "Default CMS content (never edited)", "unknown": "Unknown page type",
}
ARCHIVES = {"category_archive", "tag_archive", "author_archive", "date_archive", "pagination", "search"}
COMMERCIAL = {"homepage", "service", "location", "landing", "product"}
STATIC = re.compile(r"^/(about|about-us|contact|contact-us|privacy|privacy-policy|terms|terms-of-service|terms-and-conditions|cookies?|cookie-policy|"
                    r"disclaimer|accessibility|sitemap|faq|faqs|team|careers|jobs)(/|$)", re.I)
LOCATION_PATH = re.compile(r"/(locations?|areas?-we-serve|service-areas?|near-me|offices?)(/|$)", re.I)
LANDING_PATH = re.compile(r"/(lp|landing|go|offer|promo)(/|$)", re.I)
PRODUCT_PATH = re.compile(r"/(product|products|shop|store|item)/[^/]+", re.I)
DATE_ARCHIVE = re.compile(r"^/\d{4}(/\d{1,2}){0,2}/?$")
DATE_POST = re.compile(r"^/\d{4}/\d{1,2}(/\d{1,2})?/[^/]+")
# Minimum useful text by page type: a guide for "is this enough to satisfy the visitor", never a target to pad towards.
MIN_WORDS = {"homepage": 300, "service": 400, "location": 300, "landing": 250, "product": 150, "blog_post": 500}


def _rel(url: str, home_path: str) -> str:
    path = urlsplit(url).path or "/"
    if home_path and path.lower().startswith(home_path.lower()):
        path = path[len(home_path):] or "/"
    return "/" + path.strip("/") if path.strip("/") else "/"


def classify(url: str, title: str | None, h1: str | None = None, *, home_path: str = "", page: dict | None = None,
             services: list[str] | None = None, locations: list[str] | None = None, commercial_hint: str | None = None) -> dict:
    """{type, label, reason, confidence}. ``services``/``locations`` are the project's verified facts (optional); ``commercial_hint``
    names measured evidence that searchers use the page commercially (e.g. a commercial query or keyword mapped to it)."""
    parts = urlsplit(url)
    rel = _rel(url, home_path)
    text = f"{title or ''} {h1 or ''}"
    q = parse_qs(parts.query)

    def out(t: str, reason: str, conf: str = "high") -> dict:
        return {"type": t, "label": TYPES[t], "reason": reason, "confidence": conf}

    if "s" in q or re.search(r"/search(/|$)", rel, re.I):
        return out("search", "the URL is an internal search results page")
    if rel == "/":
        return out("homepage", "the URL is the project's home address")
    if re.search(r"/author/[^/]+", rel, re.I):
        return out("author_archive", "the URL is a WordPress author archive (/author/...)")
    if re.search(r"/(category|categories)/[^/]+", rel, re.I):
        return out("category_archive", "the URL is a category archive (/category/...)")
    if re.search(r"/tags?/[^/]+", rel, re.I):
        return out("tag_archive", "the URL is a tag archive (/tag/...)")
    if re.search(r"/page/\d+/?$", rel, re.I):
        return out("pagination", "the URL is page N of a listing (/page/N)")
    if DATE_ARCHIVE.match(rel):
        return out("date_archive", "the URL is a date archive (/YYYY/MM/)")
    if DEFAULT_CONTENT.search(text):  # after the archive checks: "Category: Uncategorized" is an archive, "Hello world!" a sample post
        return out("default_content", f"the title/H1 is default CMS content (“{DEFAULT_CONTENT.search(text).group(0)}”)")
    if re.match(r"^(author|category|tag|archives?)\b", (h1 or "").strip(), re.I) and len((h1 or "").split()) <= 4:
        return out("category_archive" if not (h1 or "").lower().startswith("author") else "author_archive",
                   f"the H1 “{h1}” is an archive heading", "medium")
    if DATE_POST.match(rel):
        return out("blog_post", "the URL has a /YYYY/MM/DD/slug blog path")
    if STATIC.match(rel):
        return out("static", f"the URL is a standard {STATIC.match(rel).group(1).replace('-', ' ')} page")
    if PRODUCT_PATH.search(rel) or "Product" in set((page or {}).get("schema_types") or []):
        return out("product", "the URL or markup marks it as a product page")
    if LANDING_PATH.search(rel):
        return out("landing", "the URL path marks it as a campaign landing page", "medium")
    low = f"{rel} {text}".lower().replace("-", " ")
    if LOCATION_PATH.search(rel) or any(loc and len(loc) > 3 and loc.split(",")[0].strip().lower() in low for loc in (locations or [])):
        return out("location", "the URL or title names a location the business serves", "medium")
    if any(s and all(w in low for w in re.findall(r"[a-z]{4,}", s.lower())[:3]) for s in (services or [])):
        return out("service", "the URL or title names a verified service")
    base, why = insight.page_type(url, title, page)
    if base in ("service", "transactional"):
        return out("service", why, "medium")
    if base == "article":
        return out("blog_post", why, "medium")
    if base == "homepage":
        return out("homepage", why)
    if commercial_hint:
        return out("service", f"no page-type signal in the URL or title, but {commercial_hint}", "medium")
    return out("unknown", "no reliable page-type signal in the URL, title, headings or markup", "low")


def content_need(ptype: str, words: int | None, impressions: float | None = None) -> dict:
    """Whether the amount of useful content is a problem for this kind of page, and why. Never a word-count target."""
    if words is None:
        return {"problem": None, "explanation": "The word count was not measured."}
    if ptype in ARCHIVES:
        return {"problem": False, "explanation": "Archive and listing pages exist to list other content; adding text to them rarely helps. "
                                                 "The question is whether they should be indexed at all."}
    if ptype == "default_content":
        return {"problem": True, "explanation": "Default CMS content (for example a sample post) adds nothing for visitors or search engines; "
                                                "it should be replaced with real content or removed, after human review."}
    if ptype == "static":
        return {"problem": False, "explanation": "Contact, legal and similar pages do not need long text; completeness (address, contact "
                                                 "options, required legal information) matters more than length."}
    need = MIN_WORDS.get(ptype)
    if need is None:
        return {"problem": None, "explanation": "The page type is unclear, so the content need cannot be judged reliably: review manually."}
    short = words < need
    demand = f" Search Console shows {int(impressions)} impressions for it, so searchers already land here." if impressions else ""
    return {"problem": short, "explanation": (f"{words} words is little for a {TYPES[ptype].lower()}: visitors usually need to learn what is offered, "
                                              f"for whom, how it works and how to take the next step.{demand}") if short else
            f"{words} words is a reasonable amount for a {TYPES[ptype].lower()}; improve usefulness rather than length."}


PAGE_ACTIONS = ("optimize", "expand", "restructure", "consolidate", "internally_link", "retain", "review_indexability", "review_redirect", "manual_review")
ACTION_LABEL = {"optimize": "Optimize", "expand": "Expand with useful information", "restructure": "Restructure", "consolidate": "Consolidate",
                "internally_link": "Add internal links", "retain": "Retain unchanged", "review_indexability": "Review indexability",
                "review_redirect": "Review redirect", "manual_review": "Manual review"}


def page_action(ptype: str, *, status: int | None, indexable: bool | None, words: int | None, inlinks: int | None,
                impressions: float | None = None, has_h1: bool = True) -> dict:
    """The kind of action that suits this page as a whole, with the reason. Suggestions only: nothing is deleted or changed."""
    if status and 300 <= status < 400:
        return {"action": "review_redirect", "reason": f"The URL answers HTTP {status} (a redirect): fix links that point to it rather than its content."}
    if status and status >= 400:
        return {"action": "manual_review", "reason": f"The URL answers HTTP {status}: decide whether to restore it or redirect it to its replacement."}
    if ptype == "default_content":
        return {"action": "manual_review", "reason": "Default CMS content: replace it with real content or remove it (and redirect it if it has links). "
                                                     "Requires your decision; nothing is deleted automatically."}
    if ptype in ARCHIVES:
        if indexable and not impressions:
            return {"action": "review_indexability", "reason": "An archive/listing page that is indexable but has no search impressions: consider "
                                                               "noindex (or removing the archive) so search engines focus on real pages."}
        return {"action": "retain", "reason": "An archive/listing page: keep it as it is unless it competes with real pages."}
    if indexable is False:
        return {"action": "review_indexability", "reason": "The page is not indexable: confirm this is intended before working on its content."}
    need = content_need(ptype, words, impressions)
    if need["problem"]:
        return {"action": "expand", "reason": need["explanation"]}
    if inlinks == 0 and ptype in COMMERCIAL | {"blog_post"}:
        return {"action": "internally_link", "reason": "No other page links here, so visitors and crawlers hardly reach it."}
    if not has_h1 and ptype in COMMERCIAL | {"blog_post"}:
        return {"action": "restructure", "reason": "The page has no H1: its main topic is not stated in the structure."}
    if ptype == "static":
        return {"action": "retain", "reason": "A static page: fix individual technical issues only."}
    if ptype == "unknown":
        return {"action": "manual_review", "reason": "The page type could not be determined reliably."}
    return {"action": "optimize", "reason": "The page has a clear role; improve the specific elements the audit found."}
