"""Side-by-side comparison of several sites (your sites and competitors) built from each target's latest completed crawl.

All numbers are measured by our own crawler and limited by each crawl's URL cap. No traffic, ranking or backlink numbers are invented.
"""
from __future__ import annotations

from collections import Counter
from statistics import median

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Competitor, Page, Site, User
from . import competitors as comp

# metric -> (label, higher is better)
METRICS = {"score": ("SEO health score", True), "indexable_pages": ("Indexable pages", True), "avg_word_count": ("Average words per page", True),
           "avg_title_length": ("Average title length", None), "avg_description_length": ("Average description length", None),
           "pages_missing_description": ("Pages missing a meta description", False), "avg_h2_per_page": ("H2 headings per page", True),
           "avg_images_per_page": ("Images per page", None), "avg_internal_links_out": ("Internal links per page", True),
           "avg_depth": ("Average click depth", False), "avg_response_ms": ("Average response time (ms)", False), "sitemap_urls": ("URLs in sitemap", True)}


def _targets(db: Session, user: User, site_ids: list[int], competitor_ids: list[int]) -> list[dict]:
    out = []
    for sid in site_ids:
        s = db.get(Site, sid)
        if s is None or s.owner_id != user.id:
            raise LookupError(f"Site {sid} not found")
        out.append({"kind": "site", "id": s.id, "name": s.name, "url": s.url, "crawl": comp.latest_crawl(db, s.id)})
    for cid in competitor_ids:
        c = db.get(Competitor, cid)
        s = db.get(Site, c.site_id) if c else None
        if c is None or s is None or s.owner_id != user.id:
            raise LookupError(f"Competitor {cid} not found")
        out.append({"kind": "competitor", "id": c.id, "name": c.name, "url": c.url, "crawl": comp.latest_crawl(db, c.site_id, c.id)})
    return out


def _samples(db: Session, crawl_id: int, n: int = 8) -> list[dict]:
    rows = db.execute(select(Page.url, Page.title, Page.meta_description, Page.h1).where(Page.crawl_id == crawl_id, Page.indexable.is_(True))
                      .order_by(Page.pagerank.desc()).limit(n)).all()
    return [{"url": u, "title": t, "description": d, "h1": h} for u, t, d, h in rows]


def compare_sites(db: Session, user: User, site_ids: list[int], competitor_ids: list[int]) -> dict:
    targets = _targets(db, user, site_ids, competitor_ids)
    if len(targets) < 2:
        raise ValueError("Select at least two websites (yours and/or competitors) to compare.")
    entities, terms = [], []
    for t in targets:
        crawl = t.pop("crawl")
        if crawl is None:
            entities.append({**t, "has_crawl": False, "profile": None, "samples": []})
            terms.append(Counter())
            continue
        prof = comp.crawl_profile(db, crawl)
        terms.append(prof.pop("_terms"))
        prof.pop("_page_terms")
        entities.append({**t, "has_crawl": True, "profile": prof, "samples": _samples(db, crawl.id),
                         "issues_by_severity": prof.get("issues_by_severity", {})})
    base_terms = terms[0]
    gaps, shared_missing = [], Counter()
    for e, tc in zip(entities[1:], terms[1:], strict=True):
        missing = sorted(((w, df) for w, df in tc.items() if w not in base_terms and df >= 2), key=lambda x: (-x[1], x[0]))
        gaps.append({"vs": e["name"], "terms_you_lack": [{"term": w, "pages": df} for w, df in missing[:40]]})
        for w, _df in missing:
            shared_missing[w] += 1
    common_gaps = [{"term": w, "covered_by_sites": n} for w, n in shared_missing.most_common(30) if n >= 2]
    table = []
    for key, (label, higher_better) in METRICS.items():
        vals = [(e["profile"] or {}).get(key) if e["has_crawl"] else None for e in entities]
        if key == "avg_response_ms":
            vals = [(e["profile"] or {}).get("avg_response_ms") if e["has_crawl"] else None for e in entities]
        nums = [v for v in vals if isinstance(v, int | float)]
        best = None
        if higher_better is not None and len(nums) >= 2 and len(set(nums)) > 1:
            best = max(nums) if higher_better else min(nums)
        table.append({"metric": key, "label": label, "values": vals, "best": best, "higher_is_better": higher_better,
                      "median": round(median(nums), 1) if nums else None})
    base = entities[0]
    strengths, weaknesses = [], []
    if base["has_crawl"]:
        for row in table:
            v, nums = row["values"][0], [x for x in row["values"] if isinstance(x, int | float)]
            if row["higher_is_better"] is None or not isinstance(v, int | float) or len(nums) < 2 or len(set(nums)) == 1:
                continue
            if v == row["best"]:
                strengths.append(f"{row['label']}: {v} (best of {len(nums)})")
            elif (v < row["median"]) == bool(row["higher_is_better"]) and v != row["median"]:
                weaknesses.append(f"{row['label']}: {v} vs median {row['median']}")
    competitor_strengths = []
    for i, e in enumerate(entities[1:], start=1):
        for row in table:
            v = row["values"][i]
            if v is not None and row["best"] is not None and v == row["best"] and row["values"][0] != v:
                competitor_strengths.append(f"{e['name']} leads on {row['label']}: {v}")
    return {"base": base["name"], "entities": entities, "metrics": table, "term_gaps": gaps, "gaps_shared_by_competitors": common_gaps,
            "your_strengths": strengths, "your_weaknesses": weaknesses, "competitor_strengths": competitor_strengths[:20],
            "missing_crawls": [e["name"] for e in entities if not e["has_crawl"]],
            "notes": ["The first selected site is the reference ('you'). Term gaps use words and phrases from page titles and H1s (measured topical overlap, not ranking keywords).",
                      "Ranking keywords, traffic and backlink totals of other sites are not available without paid datasets and are not estimated here."]}
