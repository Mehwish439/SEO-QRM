"""Stage 4 evidence layer: everything one project knows that content may be written from, each item with an id the AI must cite.

Sources (all of them this project's own, never another project's):
- the latest crawl of the website (pages, titles, headings, the focus page's text);
- the Business Profile (verified and detected services, products, locations, audience);
- the latest keyword research (the keyword's intent, its cluster's secondary keywords, competitor service pages seen for it);
  competitors the owner rejected (or that are directories) are left out;
- Search Console queries of the focus page;
- the Growth Strategy's new-content ideas for the same topic.

Nothing here calls an AI provider or writes to the database. What is missing is reported in ``missing``; ``blockers`` says when the
evidence is too thin to write a given content type at all, so the caller refuses instead of letting a model fill the gap.
"""
from __future__ import annotations

import json
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Competitor, Page, Site
from ..text import content_tokens, stem

NA = "Not available"
CONTENT_TYPES = {
    "blog_article": "SEO blog article",
    "service_page": "Service page",
    "landing_page": "Landing page",
    "product_description": "Product description",
    "location_page": "Location landing page",
    "brief": "Content brief and outline",
}
MAX_PAGES = 80
FOCUS_TEXT = 6000


def _key(text: str | None) -> str:
    return " ".join((text or "").lower().split())


def stems(text: str | None) -> set[str]:
    return {stem(t) for t in content_tokens(text or "")}


def _overlap(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _norm_url(u: str | None) -> str:
    s = urlsplit((u or "").strip())
    return f"{(s.hostname or '').lower().removeprefix('www.')}{s.path.rstrip('/') or '/'}"


def h2s(page_data: dict | None, level: int = 2) -> list[str]:
    return [h["text"] for h in (page_data or {}).get("headings") or [] if isinstance(h, dict) and h.get("level") == level and h.get("text")]


def site_pages(db: Session, crawl_id: int, limit: int = MAX_PAGES) -> list[dict]:
    rows = db.execute(select(Page.url, Page.title, Page.h1, Page.meta_description, Page.data, Page.word_count, Page.simhash)
                      .where(Page.crawl_id == crawl_id, Page.indexable.is_(True), Page.is_html.is_(True))
                      .order_by(Page.pagerank.desc()).limit(limit)).all()
    return [{"url": u, "title": t, "h1": h1, "meta_description": m, "h2": h2s(d)[:12], "words": w, "simhash": sh}
            for u, t, h1, m, d, w, sh in rows]


def focus_page(db: Session, crawl_id: int, url: str) -> dict | None:
    want = _norm_url(url)
    for p in db.scalars(select(Page).where(Page.crawl_id == crawl_id, Page.is_html.is_(True))):
        if _norm_url(p.url) == want:
            return {"url": p.url, "title": p.title, "h1": p.h1, "meta_description": p.meta_description, "h2": h2s(p.data),
                    "h3": h2s(p.data, 3), "words": p.word_count, "indexable": p.indexable, "status": p.status_code,
                    "text": (p.text or "")[:FOCUS_TEXT]}
    return None


def excluded_domains(db: Session, site: Site) -> set[str]:
    """Competitors the owner rejected, or that are directories: their pages are never used as evidence."""
    from ..services.competitors import status_of

    return {c.domain for c in db.scalars(select(Competitor).where(Competitor.site_id == site.id)) if status_of(c) in ("rejected", "directory")}


def _profile_items(db: Session, site: Site) -> tuple[list[dict], list[str]]:
    from ..services import site_profile
    from ..services.competitor_intel import verified_services

    row = site_profile.current(db, site.id)
    prof = row.profile if row else None
    if not prof:
        return [], ["Business Profile: not built yet, so no verified services, products or locations (build it in Website Profile)."]
    items, missing = [], []
    for s in verified_services(prof):
        sec = "products" if s["name"] in site_profile.values(prof, ("products",)) else "services"
        items.append({"kind": "product" if sec == "products" else "service", "text": s["name"], "url": s.get("page_url"), "verified": True,
                      "source": "Business Profile (verified)"})
    seen = {_key(i["text"]) for i in items}
    for sec, kind in (("services", "service"), ("products", "product")):
        for v in site_profile.values(prof, (sec,), "detected"):
            if _key(v) not in seen:
                seen.add(_key(v))
                items.append({"kind": kind, "text": v, "url": None, "verified": False, "source": "Business Profile (detected, not verified)"})
    for state in ("verified", "detected"):
        for v in site_profile.values(prof, ("locations",), state):
            items.append({"kind": "location", "text": v, "url": None, "verified": state == "verified", "source": f"Business Profile ({state})"})
        for v in site_profile.values(prof, ("audience",), state):
            items.append({"kind": "audience", "text": v, "url": None, "verified": state == "verified", "source": f"Business Profile ({state})"})
    if not any(i["kind"] in ("service", "product") for i in items):
        missing.append("Business Profile: no services or products recorded.")
    if not any(i["kind"] == "location" for i in items):
        missing.append("Business Profile: no locations recorded, so location pages cannot be written.")
    return items, missing


def keyword_evidence(db: Session, site: Site, keyword: str, places: tuple[str, ...] = ()) -> tuple[dict, list[dict], list[str]]:
    """(keyword block, competitor page items, missing notes) from this project's latest keyword research."""
    from ..keywords import research
    from ..services import growth_strategy

    s2 = growth_strategy.stage2(db, site)
    rows = (s2.get("report") or {}).get("keywords") or [] if s2.get("available") else []
    row = next((r for r in rows if _key(r.get("keyword")) == _key(keyword)), None)
    if row is None:
        rule = research.intent_labels(keyword, places)
        intent = rule.get("intent") or "informational"
        block = {"keyword": keyword.strip(), "intent": intent, "intent_label": intent, "intent_source": "rule-based estimate (no keyword research data)",
                 "secondary": [], "cluster": None, "mapped_page": None, "impressions": None, "volume": None, "in_research": False}
        why = s2.get("reason") if not s2.get("available") else f"The latest keyword research (#{s2['job_id']}) does not contain “{keyword.strip()}”."
        return block, [], [f"Keyword data: {why} Intent is a rule-based estimate; no secondary keywords or competitor pages for it."]
    cluster = row.get("cluster") or row["keyword"]
    secondary = [r["keyword"] for r in rows if r is not row and not r.get("off_topic") and (r.get("cluster") or r["keyword"]) == cluster][:10]
    g = row.get("gsc") or {}
    block = {"keyword": row["keyword"], "intent": row.get("intent_class") or "informational", "intent_label": row.get("intent_label") or row.get("intent_class"),
             "intent_source": "keyword research" + (" (uncertain)" if row.get("intent_uncertain") else ""), "secondary": secondary, "cluster": cluster,
             "mapped_page": (row.get("mapping") or {}).get("page"), "impressions": g.get("impressions"), "volume": row.get("volume"), "in_research": True}
    skip = excluded_domains(db, site)
    wanted = {_key(k) for k in [row["keyword"], *secondary]}
    comp = []
    for c in (s2["report"].get("competitor_comparison") or []):
        if _key(c.get("keyword")) not in wanted or c.get("competitor") in skip:
            continue
        comp.append({"kind": "competitor_page", "text": f"{c.get('topic') or c.get('page')}: {c.get('content_gap') or ''}".strip(),
                     "url": c.get("page"), "verified": False, "competitor": c.get("competitor"), "keyword": c.get("keyword"),
                     "source": "Keyword research (search-result sample; topics only, never copy their text)"})
    missing = [] if comp else [f"Competitor pages: none observed for “{row['keyword']}” in the latest keyword research."]
    return block, comp[:12], missing


def growth_items(db: Session, site: Site, keyword: str) -> tuple[list[dict], list[str]]:
    """Growth Strategy new-content ideas about the same topic (built read-only; the plan is never saved here)."""
    from ..services import growth_plan

    try:
        plan = growth_plan.build(db, site)
    except Exception as exc:  # noqa: BLE001 - the plan is optional evidence; the reason is reported, never hidden
        db.rollback()
        return [], [f"Growth Strategy: could not be built ({type(exc).__name__}: {str(exc)[:120]})."]
    db.rollback()
    want = stems(keyword)
    out = []
    for it in ((plan.get("sections") or {}).get("content_strategy") or {}).get("items") or []:
        if _overlap(want, stems(it.get("primary_keyword"))) >= 0.5:
            out.append({"kind": "growth", "text": f"{it.get('content_type')}: {it.get('title')} - " + "; ".join(it.get("evidence") or [])[:400],
                        "url": it.get("url"), "verified": False, "source": "Growth Strategy",
                        "facts_to_confirm": it.get("facts_to_confirm") or []})
    return out[:3], ([] if out else [f"Growth Strategy: no new-content idea about “{keyword}”."])


def gather(db: Session, site: Site, *, keyword: str | None = None, url: str | None = None, with_growth: bool = True) -> dict:
    """All evidence for one piece of content. ``keyword``: the target search; ``url``: an existing page to optimise or extend."""
    from ..optimization.optimizer import page_queries
    from ..services.competitors import latest_crawl

    crawl = latest_crawl(db, site.id)
    out: dict = {"site": {"id": site.id, "name": site.name, "url": site.url}, "crawl_id": crawl.id if crawl else None, "keyword": None,
                 "pages": [], "focus": None, "items": [], "missing": [], "queries": []}
    if crawl is None:
        out["missing"].append("Website crawl: none yet. Content is written from the website's own pages, so run a crawl first.")
    else:
        out["pages"] = site_pages(db, crawl.id)
        if url:
            out["focus"] = focus_page(db, crawl.id, url)
            if out["focus"] is None:
                out["missing"].append(f"Page {url}: not in the latest crawl of this project.")
    if url:
        out["queries"] = page_queries(db, site.id, (out["focus"] or {}).get("url") or url)
        if not out["queries"]:
            out["missing"].append("Search Console: no queries recorded for this page.")
    items, miss = _profile_items(db, site)
    out["missing"] += miss
    places = tuple(i["text"] for i in items if i["kind"] == "location")
    if keyword and keyword.strip():
        block, comp, miss = keyword_evidence(db, site, keyword, places)
        out["keyword"] = block
        items += comp
        out["missing"] += miss
        if with_growth:
            g, miss = growth_items(db, site, keyword)
            items += g
            out["missing"] += miss
    prefix = {"service": "S", "product": "R", "location": "L", "audience": "A", "competitor_page": "C", "growth": "G"}
    counter: dict[str, int] = {}
    for it in items:
        p = prefix[it["kind"]]
        counter[p] = counter.get(p, 0) + 1
        it["id"] = f"{p}{counter[p]}"
    for n, p in enumerate(out["pages"], 1):
        p["id"] = f"P{n}"
    out["items"] = items
    return out


def of_kind(ev: dict, *kinds: str) -> list[dict]:
    return [i for i in ev["items"] if i["kind"] in kinds]


def evidence_ids(ev: dict) -> set[str]:
    return {i["id"] for i in ev["items"]} | {p["id"] for p in ev["pages"]} | ({"F"} if ev.get("focus") else set()) | ({"K"} if ev.get("keyword") else set())


def grounding(ev: dict) -> str:
    """All text the content may rely on (for the unsupported-number and unsupported-name checks)."""
    pages = [{k: p.get(k) for k in ("url", "title", "h1", "meta_description", "h2")} for p in ev["pages"]]
    return json.dumps({"site": ev["site"], "keyword": ev.get("keyword"), "items": ev["items"], "pages": pages, "focus": ev.get("focus"),
                       "queries": ev.get("queries")}, ensure_ascii=False, default=str)


def matching_location(ev: dict, location: str | None) -> dict | None:
    locs = of_kind(ev, "location")
    if not location:
        return locs[0] if len(locs) == 1 else None
    want = _key(location)
    return next((loc for loc in locs if want and (want in _key(loc["text"]) or _key(loc["text"]) in want)), None)


def blockers(ev: dict, ctype: str, *, location: str | None = None) -> list[str]:
    """Reasons the evidence is too thin to write ``ctype`` (empty: it may be written). Writing anyway would mean inventing facts."""
    out = []
    if ev["crawl_id"] is None or not ev["pages"]:
        out.append("No crawled pages for this project: run a crawl first, so the content can be written from the website's own facts.")
    if ctype != "page_optimization" and not ev.get("keyword"):
        out.append("A target keyword is required.")
    if ctype in ("service_page", "landing_page") and not of_kind(ev, "service", "product"):
        out.append("No services or products are recorded for this business (Business Profile), so a service or landing page would have to "
                   "invent what the business offers. Build or edit the Business Profile first.")
    if ctype == "product_description" and not of_kind(ev, "product"):
        out.append("No products are recorded for this business (Business Profile): a product description cannot be written without one.")
    if ctype == "location_page":
        if not of_kind(ev, "location"):
            out.append("No location evidence: the Business Profile records no location or service area, so a location page would invent one.")
        elif matching_location(ev, location) is None:
            out.append("Choose one of the locations recorded in the Business Profile: "
                       + ", ".join(i["text"] for i in of_kind(ev, "location")) + (f" (“{location}” is not one of them)." if location else "."))
    if ctype == "page_optimization" and not ev.get("focus"):
        out.append("The page is not in the latest crawl of this project: crawl it first.")
    return out


def summary(ev: dict) -> dict:
    """What is available, for the workspace (no page text)."""
    kinds: dict[str, int] = {}
    for i in ev["items"]:
        kinds[i["kind"]] = kinds.get(i["kind"], 0) + 1
    return {"crawl_id": ev["crawl_id"], "pages": len(ev["pages"]), "keyword": ev.get("keyword"), "counts": kinds,
            "services": [i["text"] for i in of_kind(ev, "service")], "products": [i["text"] for i in of_kind(ev, "product")],
            "locations": [i["text"] for i in of_kind(ev, "location")], "missing": ev["missing"],
            "content_types": {k: {"label": v, "blockers": blockers(ev, k) if ev.get("keyword") else
                                  [b for b in blockers(ev, k) if b != "A target keyword is required."]} for k, v in CONTENT_TYPES.items()}}



__all__ = ["CONTENT_TYPES", "NA", "blockers", "evidence_ids", "focus_page", "gather", "grounding", "matching_location", "of_kind", "site_pages",
           "stems", "summary"]
