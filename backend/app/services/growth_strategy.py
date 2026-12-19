"""SEO Growth Strategy (Stage 3): turns the Stage 2 keyword research (intent, keyword-to-page mapping, opportunity scores, competitors)
and the measured site data the Growth Plan already gathers (crawl, audit, Search Console, GA4, competitor crawls) into one plan:
topic clusters, existing-page improvement plans, new content with writer briefs, an internal linking plan, technical tasks with
their business impact, a competitor view, a prioritised 30/60/90-day roadmap and baseline tracking.

Planning only. Nothing here writes to the website, edits metadata, creates or publishes pages, or changes a recommendation or approval
status. The one write is the baseline snapshot the user asks for (a settings row of its own, ``growth_baseline:<site id>``).
Every item names its evidence; a missing input is named, never filled in. Scores are QRM's own ordering estimates, not Google metrics,
and no traffic, ranking or revenue figure is promised.
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter, defaultdict
from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..crawler.urls import registrable_domain
from ..integrations.gsc import expected_ctr
from ..keywords import research
from ..keywords import strategy as kw
from ..models import Job, Link, Setting, Site, utcnow
from ..optimization.opportunities import norm_url
from ..text import content_tokens, is_question, stem
from . import gap_report, page_report, site_profile, site_scope, trends_intel
from . import market as market_service

KIND = "keyword_research"
NA = "Not available"
COMMERCIAL = set(kw.COMMERCIAL_CLASSES)
WINDOWS = ("1-30", "31-60", "61-90")
NO_PROMISE = "Estimate only: no rankings, clicks, traffic or revenue are promised."
QUALITY = ["Write from the business's own facts; mark anything not confirmed as [PLACEHOLDER: ...].",
           "No invented reviews, prices, guarantees, results, credentials or service areas.",
           "Answer the main search in the first paragraph, then go deeper.",
           "Original wording only: competitor pages are research, never a source of text.",
           "One page per search intent: link to the existing pages named below instead of repeating them."]


def _id(prefix: str, *parts) -> str:
    return f"{prefix}:{hashlib.sha1('|'.join(str(p) for p in parts).encode()).hexdigest()[:12]}"


def _stems(text: str) -> set[str]:
    return {stem(t) for t in content_tokens(text or "")}


def _title(text: str) -> str:
    text = re.sub(r"\s*\([^)]*\)|\b(in\s+)?20\d\d\b", "", text or "").strip(" :-")
    small = {"a", "an", "and", "or", "the", "of", "for", "in", "on", "to", "with", "near", "vs"}
    words = (text or "").split()
    return " ".join(w if w.isupper() and len(w) <= 4 else (w if i and w in small else w[:1].upper() + w[1:]) for i, w in enumerate(words))


# ============================================================================ inputs
def stage2(db: Session, site: Site) -> dict:
    """The latest Stage 2 keyword research of this project (never another project's)."""
    # created_at guard: a deleted project's jobs are kept (no foreign key) and SQLite can give its id to a new project
    job = db.scalars(select(Job).where(Job.site_id == site.id, Job.kind == KIND, Job.status == "completed", Job.created_at >= site.created_at)
                     .order_by(Job.id.desc()).limit(1)).first()
    if job is None:
        return {"available": False, "reason": "No keyword research yet for this project: clusters and content ideas below come from Search Console "
                "queries only, without search-result intent, Google Ads demand, competitors or opportunity scores. Run Keyword Research."}
    rep = job.result or {}
    base = {"job_id": job.id, "created_at": job.created_at.isoformat()}
    if "strategy" not in rep:
        return {**base, "available": False, "reason": f"The latest keyword research (#{job.id}) was made before the Stage 2 engine, so clusters and content "
                "ideas below come from Search Console queries only. Run Keyword Research again for the full analysis."}
    return {**base, "available": True, "report": rep}


def keywords(db: Session, site: Site, s2: dict, rows: list[dict], owns, places: tuple[str, ...], titles: dict[str, str | None], home_path: str) -> list[dict]:
    """One keyword list for the plan: the Stage 2 rows when the research exists, otherwise Search Console queries classified and mapped
    with the same Stage 2 rules (no score: that needs the research inputs). Pages outside the project are never used."""
    out: list[dict] = []
    if s2["available"]:
        for r in s2["report"].get("keywords") or []:
            if r.get("off_topic"):
                continue
            m, g = r.get("mapping") or {}, r.get("gsc") or {}
            cls = r.get("intent_class") or "informational"
            out.append({"keyword": r["keyword"], "cluster": r.get("cluster") or r["keyword"], "intent": cls,
                        "intent_label": r.get("intent_label") or kw.INTENT_CLASSES[cls]["label"], "uncertain": bool(r.get("intent_uncertain")),
                        "page": m.get("page") if m.get("page") and owns(m["page"]) else None, "decision": m.get("decision") or "monitor",
                        "new_page_type": m.get("new_page_type"), "cannibalisation": [p for p in m.get("cannibalisation") or [] if owns(p)],
                        "impressions": g.get("impressions"), "clicks": g.get("clicks"), "position": g.get("position"), "volume": r.get("volume"),
                        "score": r.get("score"), "confidence": (r.get("score_detail") or {}).get("confidence"), "service": r.get("service_match"),
                        "competitors": sorted((r.get("competitor_pages") or {}).keys()), "declining": bool(r.get("declining")),
                        "ranking_pages": [(p, None) for p in m.get("cannibalisation") or [] if owns(p)],
                        "other_places": (r.get("intent_detail") or {}).get("other_places") or [], "source": "keyword research"})
        return out
    by_q: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if r["page"] is None or owns(r["page"]):
            by_q[" ".join(r["query"].split())].append(r)
    domain = registrable_domain(urlsplit(site.url).hostname or "")
    cluster = {k: c["label"] for c in research.cluster_by_leader(list(by_q), places=places) for k in c["keywords"]}
    for q, items in by_q.items():
        imps, clicks = sum(x["impressions"] for x in items), sum(x["clicks"] for x in items)
        pos = round(sum((x["position"] or 0) * x["impressions"] for x in items) / imps, 1) if imps else None
        with_page = sorted([x for x in items if x["page"]], key=lambda x: -x["impressions"])
        cls = kw.classify(q, rules=research.intent_labels(q, places), brand=kw.is_brand(q, domain, site.name), serp=None, ai_intent=None, service=None,
                          places=places)
        g = {"impressions": imps, "clicks": clicks, "position": pos}
        row = {"gsc_pages": [{"page": x["page"], "impressions": x["impressions"]} for x in with_page if x["impressions"] >= 5],
               "target_url": with_page[0]["page"] if with_page else None, "gsc": g, "volume": None, "off_topic": False, "service_match": None}
        m = kw.map_keyword(row, cls, titles, home_path, services_known=False)
        out.append({"keyword": q, "cluster": cluster.get(q, q), "intent": cls["class"], "intent_label": cls["label"], "uncertain": cls["uncertain"],
                    "page": m["page"], "decision": m["decision"], "new_page_type": m["new_page_type"], "cannibalisation": m["cannibalisation"],
                    "impressions": imps, "clicks": clicks, "position": pos, "volume": None, "score": None, "confidence": "low", "service": None,
                    "competitors": [], "declining": False, "other_places": cls.get("other_places") or [], "source": "Search Console",
                    "ranking_pages": [(x["page"], x["impressions"]) for x in with_page if x["impressions"] >= 5]})
    return out


# ============================================================================ topic clusters
TOPIC_KIND = {"local_commercial": "Local topic", "transactional": "Service topic", "commercial_investigation": "Service topic", "informational": "Informational topic"}


def clusters(kws: list[dict], pages: dict, titles: dict[str, str | None], home_path: str, services: list[str], stage2_ok: bool, limit: int = 25) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for k in kws:
        if k["intent"] not in ("branded", "navigational"):
            groups[k["cluster"]].append(k)
    out = []
    for label, members in groups.items():
        ranked = sorted(members, key=lambda m: (-(m["impressions"] or 0), -(m["volume"] or 0), -(m["score"] or 0)))
        primary = ranked[0]
        demand = sum(m["impressions"] or 0 for m in members)
        volume = sum(m["volume"] or 0 for m in members) if any(m["volume"] is not None for m in members) else None
        if not demand and not volume and not stage2_ok:
            continue
        intent = Counter(m["intent"] for m in members).most_common(1)[0][0]
        weight: Counter = Counter()
        for m in members:
            if m["page"] and norm_url(m["page"]) in pages and m["decision"] != "create":
                weight[m["page"]] += (m["impressions"] or 0) + 1
        pillar = weight.most_common(1)[0][0] if weight else None
        if pillar and kw.page_kind(pillar, titles.get(pillar), home_path) == "homepage":
            total = sum(weight.values())
            better = [p for p, w in weight.most_common() if p != pillar and w >= 0.25 * total
                      and kw.fits(intent, kw.page_kind(p, titles.get(p), home_path))]
            if better:
                pillar = better[0]  # the home page mentions everything; a dedicated page is the better pillar
        kind = kw.page_kind(pillar, titles.get(pillar), home_path) if pillar else None
        also = Counter(weight)  # other project pages that also rank for the topic's searches support the pillar
        for m in members:
            for p, imp in m.get("ranking_pages") or []:
                if norm_url(p) in pages and norm_url(p) != norm_url(m["page"] or ""):
                    also[p] += imp or 1
        supporting = [p for p, _ in also.most_common(8) if norm_url(p) != norm_url(pillar or "")][:6]
        creates: dict[str, list[str]] = defaultdict(list)
        for m in members:
            if m["decision"] == "create" and not m["other_places"]:
                creates[m["new_page_type"] or "page"].append(m["keyword"])
        missing = [{"type": t, "keyword": ks[0], "keywords": ks[:8]} for t, ks in creates.items()]
        cannibal = sorted({p for m in members for p in m["cannibalisation"]})
        svc = [m for m in members if m["service"]]
        if services:
            rel = "high" if svc else ("medium" if intent in COMMERCIAL else "low")
            rel_note = (f"matches the verified service “{svc[0]['service']}”" if svc else "names no verified service in the Business Profile")
        else:
            rel, rel_note = ("medium" if intent in COMMERCIAL else "supporting"), "Not checked: no verified services in a Business Profile"
        scores = [m["score"] for m in members if m["score"] is not None]
        uncertain = sum(m["uncertain"] for m in members) > len(members) / 2
        confidence = "low" if not demand and not volume else ("high" if stage2_ok and not uncertain else "medium")
        if pillar and (kind is None or kw.fits(intent, kind)):
            pillar_note = f"Use {pillar} as the pillar page: it already gets most of this topic's impressions."
        elif pillar and missing:
            pillar_note = (f"{pillar} gets the impressions but is a {kind} page; {kw.INTENT_CLASSES[intent]['label'].lower()} searches need a "
                           f"{missing[0]['type']}: create it and make it the pillar.")
        elif missing:
            pillar_note = f"No page covers this topic: a new {missing[0]['type']} would be the pillar."
        else:
            pillar_note = "No page and no measured demand yet: monitor." if not pillar else f"Use {pillar} as the pillar page."
        out.append({
            "id": _id("cl", label), "name": label, "main_topic": _title(label), "kind": TOPIC_KIND.get(intent, "Topic"),
            "role": "primary" if intent in COMMERCIAL else "supporting", "primary_keyword": primary["keyword"],
            "supporting_keywords": [m["keyword"] for m in ranked[1:11]], "keyword_count": len(members), "intent": intent,
            "intent_label": kw.INTENT_CLASSES[intent]["label"], "pillar_page": pillar, "pillar_page_type": kind, "pillar_note": pillar_note,
            "supporting_pages": supporting, "reusable_pages": ([pillar] if pillar else []) + supporting, "missing_content": missing,
            "links": [{"source": p, "destination": pillar, "anchor": primary["keyword"]} for p in supporting] if pillar else [],
            "cannibalisation": cannibal, "impressions": demand, "volume": volume, "business_relevance": rel, "business_relevance_note": rel_note,
            "opportunity_score": max(scores) if scores else None,
            "opportunity_score_note": None if scores else "Not available: needs the Stage 2 keyword research (run Keyword Research).",
            "confidence": confidence, "evidence": [f"{len(members)} keyword(s), {demand} Search Console impressions"
                                                  + (f", {volume} monthly searches (Google Ads)" if volume else "")]})
    out.sort(key=lambda c: (-(c["opportunity_score"] or 0), -c["impressions"], -(c["volume"] or 0)))
    return out[:limit]


# ============================================================================ existing pages
def page_plans(db: Session, site: Site, crawl, pages: dict, existing: list[dict], kws: list[dict], titles: dict, home_path: str, tmpl, timgs) -> None:
    """Adds the page improvement plan to each Growth Plan "existing page" item (in place): keywords, assessment, problems, headings,
    content additions, internal links, benefit, confidence and measurement. Grounded in the crawled page and its search data."""
    by_page: dict[str, list[dict]] = defaultdict(list)
    for k in kws:
        if k["page"]:
            by_page[norm_url(k["page"])].append(k)
    for it in existing:
        pg = pages.get(norm_url(it["url"]))
        if pg is None or crawl is None:
            continue
        facts = page_report.page_facts(db, crawl, pg, tmpl, timgs)
        mine = sorted(by_page.get(norm_url(it["url"]), []), key=lambda m: (-(m["impressions"] or 0), -(m["score"] or 0)))
        queries = it.get("queries") or []
        primary = mine[0]["keyword"] if mine else (queries[0]["query"] if queries else None)
        supporting = [m["keyword"] for m in mine[1:9]] or [q["query"] for q in queries[1:9]]
        kind = kw.page_kind(pg.url, pg.title, home_path)
        cov = page_report.coverage(facts, [{"query": q, "impressions": 0} for q in [primary, *supporting] if q], pg.text)
        uncovered = [c["query"] for c in cov if not c["on_page"]]
        h2 = [h["text"] for h in facts["headings"] if h["level"] == 2]
        h1_ok = bool(primary) and _stems(primary) <= _stems(facts["h1"] or "")
        mismatch = [m for m in mine if m["intent"] not in ("branded", "navigational") and not kw.fits(m["intent"], kind)]
        problems = list(it.get("issues") or [])
        if primary and not h1_ok:
            problems.append(f"The H1 does not name the main search “{primary}”.")
        if uncovered:
            problems.append(f"{len(uncovered)} search(es) the page is shown for are not covered in its text: " + ", ".join(f"“{q}”" for q in uncovered[:4]) + ".")
        if mismatch:
            problems.append(f"{len(mismatch)} search(es) mapped here want {mismatch[0]['intent_label'].lower()} content but this is a {kind} page.")
        if kind in ("service", "homepage") and not facts["ctas"]:
            problems.append("No contact, quote or booking link was found on this page.")
        if facts["images_missing_alt"]:
            problems.append(f"{facts['images_missing_alt']} content image(s) have no alt text.")
        if not facts["schema_types"]:
            problems.append("No structured data was found on the page.")
        imps = (it.get("performance") or {}).get("impressions") or 0
        pos = (it.get("performance") or {}).get("position")
        it.update(
            primary_keyword=primary, supporting_keywords=supporting, page_type=kind,
            assessment={"title": facts["title"], "title_length": len(facts["title"] or ""), "meta_description_length": len(facts["meta_description"] or ""),
                        "h1": facts["h1"], "h1_count": facts["h1_count"], "h2_count": len(h2), "word_count": facts["word_count"],
                        "internal_links_in": facts["internal_links_in_count"], "images_missing_alt": facts["images_missing_alt"],
                        "schema_types": facts["schema_types"], "calls_to_action": len(facts["ctas"]),
                        "freshness": f"Crawled {facts['crawled_at'][:10]}; the page's own update date is not recorded" if facts.get("crawled_at") else NA},
            problems=problems,
            recommended_improvements=[s for s in it.get("steps") or [] if not s.startswith("Open the page report")],
            content_additions=[f"Add a section that answers “{q}” (it is shown in Google for it)." for q in uncovered[:5]],
            recommended_headings={"h1": facts["h1"] if h1_ok or not primary else f"An H1 that names “{primary}” (now: {facts['h1'] or 'none'})",
                                  "h2": h2[:8] + [f"New: {_title(q)}" for q in uncovered[:4]]},
            link_suggestions=page_report.link_opportunities(db, site, crawl, pg, limit=3),
            expected_benefit=(f"Shown {imps} times in 28 days at average position {pos}: answering these searches better is the opportunity. {NO_PROMISE}"
                              if imps else f"Not measurable yet: no Search Console impressions for this page. {NO_PROMISE}"),
            difficulty=it.get("effort"),
            confidence="high" if imps and mine and mine[0]["source"] == "keyword research" else "medium" if imps else "low",
            measurement=(f"Search Console for {pg.url}: clicks, impressions, CTR and position" + (f" for “{primary}”" if primary else "")
                         + ", 28 days before the change against 28 days after it is published. Record the baseline first."))


def ctr_fixes(qmap: list[dict], owns) -> list[dict]:
    """Page-one searches clicked far less than is typical for their position: the title and description are the fix."""
    by_page: dict[str, list[dict]] = defaultdict(list)
    for q in qmap:
        pos, ctr = q.get("position"), q.get("ctr")
        if q.get("ranking_url") and owns(q["ranking_url"]) and pos and pos <= 10 and q["impressions"] >= 50 and ctr is not None \
                and ctr / 100 < 0.5 * expected_ctr(pos):
            by_page[q["ranking_url"]].append(q)
    out = []
    for url, qs in by_page.items():
        qs.sort(key=lambda q: -q["impressions"])
        top = qs[0]
        out.append({"id": _id("ctr", url), "url": url, "keyword": top["query"], "queries": [{k: q[k] for k in ("query", "impressions", "clicks", "ctr", "position")} for q in qs[:5]],
                    "current_title": top.get("current_title"), "impressions": sum(q["impressions"] for q in qs), "clicks": sum(q["clicks"] for q in qs),
                    "position": top["position"], "expected_ctr": round(expected_ctr(top["position"]) * 100, 1),
                    "issue": f"“{top['query']}”: CTR {top['ctr']}% at position {top['position']}; about {expected_ctr(top['position']):.1%} is typical there (generic curve).",
                    "action": "Rewrite the title tag and meta description so they answer this search; generate drafts in the page report and approve them."})
    return sorted(out, key=lambda x: -x["impressions"])


# ============================================================================ new content and briefs
def _content_type(classification: str, keyword: str, intent: str) -> str:
    if classification == "missing_service_page":
        return "Service page"
    if classification == "location_landing_page":
        return "Location page"
    if classification == "portfolio_case_study":
        return "Case study"
    if re.search(r"\b(vs|versus|compare|comparison|alternatives?)\b", keyword):
        return "Comparison page"
    if intent in COMMERCIAL and re.search(r"\b(best|top|cost|price|pricing|cheap|affordable)\b", keyword):
        return "Commercial landing page"
    return "Educational resource" if is_question(keyword) or re.search(r"\b(guide|how|what|why)\b", keyword) else "Supporting article"


CONTACT_ORDER = ("contact", "quote", "consult", "request", "book", "schedule")
NOT_PUBLIC = re.compile(r"admin|login|account|wp-|cart|checkout", re.I)


def _contact(pages: dict) -> str | None:
    """The page a call to action should point to: a public contact page first, then quote/consultation/booking pages; never admin or login paths."""
    found = []
    for p in pages.values():
        path = urlsplit(p.url).path or ""
        if p.indexable and page_report.CTA_PATH.search(path) and not NOT_PUBLIC.search(path):
            rank = next((i for i, w in enumerate(CONTACT_ORDER) if w in path.lower()), len(CONTACT_ORDER))
            found.append((rank, -(p.inlinks or 0), len(path), p.url))
    return min(found)[3] if found else None


def brief(p: dict, cl: dict | None, site: Site, audience: list[str], contact: str | None, s2_comp: list[str]) -> dict:
    primary = p["primary_keyword"]
    supporting = [k for k in (p.get("related_keywords") or []) + ((cl or {}).get("supporting_keywords") or []) if k != primary]
    supporting = list(dict.fromkeys(supporting))[:10]
    questions = [k for k in [primary, *supporting] if is_question(k)][:8]
    head = _stems(primary)
    topics = list(dict.fromkeys(_title(k) for k in supporting if k not in questions and _stems(k) - head))[:6]
    ctype = _content_type(p["classification"], primary, p.get("intent_class") or "")
    commercial = ctype in ("Service page", "Location page", "Commercial landing page", "Case study")
    pillar = (cl or {}).get("pillar_page")
    outline = [{"h2": t, "h3": []} for t in topics]
    if ctype == "Location page":
        outline.append({"h2": "The area you serve [confirm the exact service area]", "h3": []})
    if questions:
        outline.append({"h2": "Frequently asked questions", "h3": [_title(q.rstrip("?")) + "?" for q in questions]})
    links = []
    if pillar and norm_url(pillar) != norm_url(p.get("url") or ""):
        links += [{"from": "this page", "to": pillar, "anchor": (cl or {}).get("primary_keyword") or primary, "why": "the pillar page of this topic"},
                  {"from": pillar, "to": "this page", "anchor": primary, "why": "the pillar links to its supporting content"}]
    elif p.get("closest_page"):
        links.append({"from": p["closest_page"], "to": "this page", "anchor": primary, "why": "the closest related page on your site"})
    if commercial and contact:
        links.append({"from": "this page", "to": contact, "anchor": "Contact us", "why": "the next step for a visitor ready to act"})
    confirm = []
    if not p.get("offered_evidence"):
        confirm.append(f"Confirm the business offers “{primary}”: no page of the site mentions it yet.")
    if ctype == "Location page":
        confirm.append("Confirm the business serves this area before publishing.")
    insights = []
    if p.get("competitor_evidence"):
        insights.append(p["competitor_evidence"])
    insights += [f"{d} appears for this search in the SearXNG sample (not Google rankings)" for d in s2_comp[:3]]
    return {
        "id": _id("br", p["slug"] or primary), "title": _title(primary), "target_url": p.get("url"), "slug": p.get("slug"), "content_type": ctype,
        "primary_keyword": primary, "supporting_keywords": supporting, "search_intent": p.get("intent_label") or p.get("intent"),
        "target_audience": audience or [f"{NA}: add the target audience to the Business Profile (verified facts only)."],
        "objective": (f"Win enquiries from people looking for “{primary}”" if commercial else
                      f"Answer “{primary}” and send readers on to " + (pillar or "the related service page")),
        "h1": _title(primary), "outline": outline, "questions": questions,
        "questions_note": None if questions else "No question searches were recorded for this topic (Search Console / keyword research).",
        "topics": topics, "internal_links": links,
        "outline_note": None if outline else "No keyword data for sub-topics yet: plan the sections from the business's own knowledge "
                                             "(and the competitor topic list, as research only).",
        "cta": ({"text": "Request a quote" if commercial else "Read about the service", "destination": contact if commercial else pillar or NA}),
        "competitor_insights": insights or [f"{NA}: no competitor evidence for this topic."], "quality_requirements": QUALITY,
        "facts_to_confirm": confirm, "effort": "high (needs the business's own facts)" if commercial else "medium",
        "opportunity_score": p.get("score"), "confidence": p.get("confidence"), "evidence": p.get("evidence") or [],
        "note": "A brief for a human writer. Nothing is written or published automatically.",
    }


def content_strategy(new: list[dict], cls: list[dict], kws: list[dict], own: list, site: Site, audience: list[str], pages: dict,
                     s2_places: tuple[str, ...] = ()) -> list[dict]:
    """New content that does not exist yet: the Growth Plan's checked new-page ideas plus Stage 2 'create' decisions, one per search
    intent (a topic already proposed, or already covered by an existing page, is not proposed twice)."""
    from . import growth_plan  # same duplicate check as the Growth Plan (import here: growth_plan imports this module)

    contact = _contact(pages)
    by_kw = {k["keyword"]: k for k in kws}
    cl_of = {k: c for c in cls for k in [c["primary_keyword"], *c["supporting_keywords"]]}
    props, seen = [], []
    for n in new:
        if n["classification"] in ("existing_page_improvement", "not_relevant"):
            continue
        k = by_kw.get(n["primary_keyword"]) or {}
        props.append({**n, "intent_class": k.get("intent"), "intent_label": k.get("intent_label") or n.get("intent"), "score": k.get("score"),
                      "confidence": k.get("confidence") or ("medium" if n.get("offered_evidence") else "low"),
                      "competitor_evidence": next((e for e in n["evidence"] if " has http" in e), None), "source": n["category"]})
        seen.append(_stems(n["topic"]))
    for c in cls:
        for miss in c["missing_content"]:
            topic = _stems(miss["keyword"])
            if not topic or any(len(topic & s) / len(topic | s) >= 0.6 for s in seen):
                continue
            k = by_kw.get(miss["keyword"]) or {}
            imps = sum((by_kw.get(x) or {}).get("impressions") or 0 for x in miss["keywords"])
            base = kw.INTENT_CLASSES[k.get("intent") or "informational"]["base"]
            kind, best, score, offered = growth_plan.classify_new(topic, own, base, None, imps > 0 or bool(k.get("volume")), k.get("intent") == "informational",
                                                                  text=miss["keyword"], places=tuple(s2_places))
            if kind in ("existing_page_improvement", "not_relevant"):
                continue
            if miss["type"] == "location page":
                kind = "location_landing_page"
            seen.append(topic)
            slug = gap_report._slug(miss["keyword"])
            origin = f"{urlsplit(site.url).scheme}://{urlsplit(site.url).netloc}{site_scope.path_prefix(site.url)}"
            props.append({"classification": kind, "classification_label": growth_plan.NEW_LABEL[kind], "primary_keyword": miss["keyword"],
                          "related_keywords": miss["keywords"][1:], "topic": miss["keyword"], "slug": f"/{slug}/", "url": f"{origin}/{slug}/",
                          "intent_class": k.get("intent"), "intent_label": k.get("intent_label"), "intent": base, "score": k.get("score"),
                          "confidence": k.get("confidence") or "low", "offered_evidence": offered, "closest_page": best.url if best else None,
                          "evidence": [f"{k.get('source', 'keyword research').capitalize()}: no page suits this search ({imps} impressions in the data"
                                       + (f", {k['volume']} monthly searches (Google Ads)" if k.get("volume") else "") + ")",
                                       f"Closest page: {best.url} ({round(score * 100)}% of the topic words)" if best else "No page on your site covers these words"],
                          "priority": "high" if imps >= 100 and offered else "medium", "source": "keyword research"})
    out = []
    for p in props:
        cl = cl_of.get(p["primary_keyword"])
        b = brief(p, cl, site, audience, contact, (by_kw.get(p["primary_keyword"]) or {}).get("competitors") or [])
        out.append({"id": _id("nc", p["slug"] or p["primary_keyword"]), "title": b["title"], "url": p.get("url"), "slug": p.get("slug"),
                    "content_type": b["content_type"], "classification": p["classification"], "primary_keyword": p["primary_keyword"],
                    "supporting_keywords": b["supporting_keywords"], "search_intent": b["search_intent"], "target_audience": b["target_audience"],
                    "business_objective": b["objective"], "h1": b["h1"], "outline": b["outline"], "questions": b["questions"], "topics": b["topics"],
                    "internal_links": b["internal_links"], "cta": b["cta"], "competitor_insights": b["competitor_insights"], "effort": b["effort"],
                    "opportunity_score": p.get("score"), "confidence": p.get("confidence"), "priority": p.get("priority", "medium"),
                    "facts_to_confirm": b["facts_to_confirm"], "evidence": p.get("evidence") or [], "cluster": cl["name"] if cl else None,
                    "offered_evidence": p.get("offered_evidence") or [], "brief": b})
    return out


def brief_markdown(b: dict) -> str:
    lines = [f"# Content brief: {b['title']}", "", f"- **Target URL:** {b['target_url'] or NA}", f"- **Content type:** {b['content_type']}",
             f"- **Primary keyword:** {b['primary_keyword']}", f"- **Supporting keywords:** {', '.join(b['supporting_keywords']) or NA}",
             f"- **Search intent:** {b['search_intent'] or NA}", f"- **Target audience:** {'; '.join(b['target_audience'])}",
             f"- **Objective:** {b['objective']}", "", f"## H1\n{b['h1']}", "", "## Outline"]
    for s in b["outline"] or [{"h2": NA, "h3": []}]:
        lines.append(f"- H2: {s['h2']}")
        lines += [f"  - H3: {h}" for h in s["h3"]]
    lines += ["", "## Questions to answer"] + ([f"- {q}" for q in b["questions"]] or [f"- {b['questions_note']}"])
    lines += ["", "## Internal links"] + ([f"- From {x['from']} to {x['to']} with “{x['anchor']}” ({x['why']})" for x in b["internal_links"]] or [f"- {NA}"])
    lines += ["", f"## Call to action\n{b['cta']['text']} → {b['cta']['destination']}", "", "## Competitor research (topics only)"]
    lines += [f"- {x}" for x in b["competitor_insights"]]
    lines += ["", "## Confirm before writing"] + ([f"- {x}" for x in b["facts_to_confirm"]] or ["- Nothing extra."])
    lines += ["", "## Quality requirements"] + [f"- {x}" for x in b["quality_requirements"]] + ["", f"_{b['note']}_"]
    return "\n".join(lines)


# ============================================================================ internal linking
def link_plan(db: Session, crawl, pages: dict, cls: list[dict], weak: list[dict], per_page: int = 3) -> dict:
    """Links between pages that both exist in the latest crawl and are not linked yet: supporting page -> pillar of the same topic,
    unlinked mentions of weak pages, and orphan pages (in the sitemap, no internal link). Capped per source and destination."""
    if crawl is None:
        return {"links": [], "orphans": []}
    have = {(norm_url(s), norm_url(t)) for s, t in db.execute(select(Link.source_url, Link.target_url).where(
        Link.crawl_id == crawl.id, Link.kind == "a", Link.is_internal.is_(True)))}
    out, n_src, n_dst = [], Counter(), Counter()

    def add(src: str, dst: str, anchor: str, rel: str, reason: str, conf: str) -> None:
        s, d = norm_url(src), norm_url(dst)
        if s == d or s not in pages or d not in pages or (s, d) in have or n_src[s] >= per_page or n_dst[d] >= per_page:
            return
        if any(norm_url(x["source"]) == s and norm_url(x["destination"]) == d for x in out):
            return
        n_src[s] += 1
        n_dst[d] += 1
        out.append({"id": _id("ln", s, d), "source": pages[s].url, "destination": pages[d].url, "anchor": anchor, "relationship": rel, "reason": reason,
                    "expected_benefit": "Shows Google which page is the main one for the topic and passes link value to it; helps visitors find it. " + NO_PROMISE,
                    "confidence": conf, "evidence": f"Crawl #{crawl.id}: both pages exist and the source does not link to the destination."})

    for w in weak:
        for sg in w.get("suggestions") or []:
            add(sg["source_url"], w["page"], sg["anchor"], "The source mentions the topic without linking", w["reason"], "high")
    for c in cls:
        for lk in c["links"]:
            add(lk["source"], lk["destination"], lk["anchor"], f"Supporting page → pillar of “{c['name']}”",
                f"Both pages get impressions for searches in the topic “{c['name']}”; the pillar should receive the link.", "medium")
    pillar_of = {norm_url(p): c for c in cls for p in c["supporting_pages"]}
    orphans = []
    for p in pages.values():
        if p.inlinks == 0 and p.indexable and (p.in_sitemap or p.found_via == "sitemap"):
            c = pillar_of.get(norm_url(p.url))
            orphans.append({"page": p.url, "evidence": f"Listed in the sitemap but no crawled page links to it (crawl #{crawl.id}).",
                            "suggested_source": c["pillar_page"] if c else None,
                            "suggestion": f"Link it from {c['pillar_page']}" if c else "Link it from the most closely related page or a hub page."})
            if c:
                add(c["pillar_page"], p.url, c["primary_keyword"], "Orphan page in the same topic", "It is in the sitemap but nothing links to it.", "medium")
    return {"links": out, "orphans": orphans[:20]}


# ============================================================================ technical tasks
def technical_plan(tech: list[dict], rows: list[dict], key_urls: set[str], gsc_ok: bool) -> None:
    """Adds business impact (Search Console impressions on the affected URLs, key pages affected) and the verification method (in place)."""
    imps = Counter()
    for r in rows:
        if r["page"]:
            imps[norm_url(r["page"])] += r["impressions"]
    for t in tech:
        urls = t.get("urls") or ([t["url"]] if t.get("url") else [])
        hit = sum(imps.get(norm_url(u), 0) for u in urls)
        key = [u for u in urls if norm_url(u) in key_urls]
        if not gsc_ok:
            impact = f"{NA}: no Search Console data to weigh the affected URLs."
        elif hit:
            impact = f"The {len(urls)} affected URL(s) were shown {hit} times in Google in 28 days" + (f"; {len(key)} of them are pages in this plan." if key else ".")
        else:
            impact = "The affected URLs had no Search Console impressions in 28 days: lower business impact."
        confirmed = t.get("finding_type") == "confirmed"
        t.update(affected_urls=len(urls), search_impressions_affected=hit if gsc_ok else None, key_pages_affected=key[:10], business_impact=impact,
                 confirmed=confirmed, certainty="Confirmed by the crawler" if confirmed else "Potential issue: check it before acting",
                 verification=(t.get("steps") or [""])[-1] or "Run a new crawl.")


# ============================================================================ competitors
def competitor_strategy(s2: dict, crawl_items: list[dict], kws: list[dict]) -> dict:
    rep = s2.get("report") or {}
    comps, dirs = rep.get("competitors") or [], rep.get("directories") or []

    def c_out(c: dict) -> dict:
        return {"domain": c["domain"], "name": c.get("name"), "type": c.get("type"), "location": c.get("location"), "local": bool(c.get("local")),
                "services_in_common": (c.get("services_in_common") or [])[:6], "why": c.get("why"),
                "searches_seen": (c.get("visibility") or {}).get("searches_seen")}

    def d_out(d: dict) -> dict:
        return {"domain": d["domain"], "kind": d.get("kind"), "pages": (d.get("pages") or [])[:3], "note": d.get("note")}

    sets = {"direct": [c_out(c) for c in comps if c.get("type") == "Direct"], "local": [c_out(c) for c in comps if c.get("local")],
            "industry": [c_out(c) for c in comps if c.get("type") == "Indirect"],
            "directories": [d_out(d) for d in dirs if d.get("kind") == "directory"], "listings": [d_out(d) for d in dirs if d.get("kind") == "list page"],
            "informational": [d_out(d) for d in dirs if d.get("kind") == "informational"]}
    gaps = [{"keyword": k["keyword"], "intent": k["intent_label"], "competitors": k["competitors"][:4], "decision": k["decision"], "your_page": k["page"],
             "action": ("Covered by a new-content proposal below." if k["decision"] == "create" else
                        f"Strengthen {k['page']} for it." if k["page"] else "Monitor: no measured demand yet.")}
            for k in kws if k["competitors"] and not k["impressions"]][:25]
    relevant = [c for c in crawl_items if c["classification"] not in ("no_relevant_opportunity",)][:25]
    reasons = []
    if not s2["available"]:
        reasons.append(s2["reason"])
    elif not comps:
        err = ((rep.get("data_sources") or {}).get("search_results") or {}).get("error")
        reasons.append(f"Stage 2 found no verified competitors{f' (search results unavailable: {err})' if err else ''}.")
    if not crawl_items:
        reasons.append("No competitor has been crawled, so page-level content gaps are not available (Competitor Analysis).")
    return {"available": bool(comps or crawl_items), "reasons": reasons, "sets": sets, "keyword_gaps": gaps, "content_gaps": relevant,
            "note": "From a SearXNG search sample and our own crawls of competitors' public pages. QRM has no access to competitors' rankings, "
                    "traffic or conversions; directories, list pages and informational sites are kept apart from service providers."}


# ============================================================================ prioritisation and roadmap
def _log_points(v: float | None, k: float, cap: int) -> int:
    return min(cap, round(k * math.log10(1 + v))) if v else 0


def score_task(*, intent: str | None, service: bool, pillar: bool, imps: float | None, volume: float | None, clicks: float | None, declining: bool,
               tech: str | None, page_type: str | None, effort: str, confidence: str | None, trend: dict | None = None) -> tuple[int, list[dict]]:
    comps = []

    def add(factor: str, pts: int, mx: int, why: str) -> None:
        comps.append({"factor": factor, "points": pts, "max": mx, "why": why})

    biz = (15 if intent in COMMERCIAL else 5 if intent == "informational" else 0) + (10 if service else 5 if pillar else 0)
    add("Business value", min(25, biz), 25, ", ".join(x for x in (kw.INTENT_CLASSES[intent]["label"] + " intent" if intent in kw.INTENT_CLASSES else "",
                                                                    "matches a verified service" if service else "pillar page" if pillar else "") if x) or "no business signal")
    opp = max(_log_points(imps, 8, 25), _log_points(volume, 7, 25))
    add("Search opportunity", opp, 25, f"{int(imps or 0)} impressions" + (f", {int(volume)} monthly searches" if volume else "") if (imps or volume) else "no measured demand")
    hist = min(10, _log_points(clicks, 4, 10) + (3 if declining else 0))
    add("Historical performance", hist, 10, (f"{int(clicks or 0)} clicks to protect" if clicks else "no clicks yet") + ("; clicks falling" if declining else ""))
    tp = {"confirmed_high": 20, "confirmed_medium": 12, "confirmed_low": 6, "potential": 4}.get(tech or "", 0)
    add("Technical importance", tp, 20, {"confirmed_high": "confirmed high-severity issue", "confirmed_medium": "confirmed medium-severity issue",
                                         "confirmed_low": "confirmed low-severity issue", "potential": "potential issue (not proven)"}.get(tech or "", "not a technical task"))
    conv = {"service": 10, "transactional": 10, "homepage": 6, "other": 5, "article": 3}.get(page_type or "", 5 if intent in COMMERCIAL else 2)
    add("Conversion relevance", conv, 10, f"{page_type or 'page'} for {'buying' if intent in COMMERCIAL else 'research'} searches")
    eff = {"low": 10, "medium": 5, "high": 0}.get(effort, 5)
    add("Implementation effort", eff, 10, f"{effort} effort")
    if trend:  # one evidence source among many: small and capped, never more than business value
        add("Trend signal", 5, 5, f"trending now in {trend['geo']} (Google Trends, {trend['traffic'] or 'traffic not given'})")
    total = sum(c["points"] for c in comps)
    if confidence == "low":
        total = round(total * 0.8)
        comps.append({"factor": "Confidence", "points": 0, "max": 0, "why": "low confidence: score reduced by 20%"})
    return min(100, total), comps


def _why(comps: list[dict]) -> str:
    top = sorted([c for c in comps if c["max"] and c["factor"] != "Trend signal"], key=lambda c: -(c["points"] / c["max"]))[:2]
    trend = next((c for c in comps if c["factor"] == "Trend signal"), None)
    return "Ranked by " + " and ".join(f"{c['factor'].lower()} ({c['why']})" for c in top) + (f"; also {trend['why']}" if trend else "") + "."


def roadmap(tech: list[dict], ctr: list[dict], existing: list[dict], content: list[dict], links: dict, cls: list[dict], comp: dict,
            n_pages: int, kws: list[dict]) -> dict:
    """Tasks for days 1-30 (high impact: critical technical issues, page-one CTR, near-page-one and service pages), 31-60 (content and
    architecture: supporting content, topic clusters, internal links) and 61-90 (expansion: new service and location pages, competitor
    gaps, measurement). Capacity follows the size of the site; what does not fit goes to the backlog instead of being forced in."""
    by_kw = {k["keyword"]: k for k in kws}
    pillars = {norm_url(c["pillar_page"]) for c in cls if c["pillar_page"]}
    tech_by_url: dict[str, list[dict]] = defaultdict(list)
    tasks: list[dict] = []

    def task(kind, title, url, keyword, effort, owner, instructions, window, benefit, measure, completion, deps=None, conf=None, priority=None, **sc):
        tr = (by_kw.get(keyword) or {}).get("trend_evidence") if keyword else None
        s, comps = score_task(effort=effort, confidence=conf, trend=tr, **sc)
        tasks.append({"id": _id("t", kind, url, keyword, title), "kind": kind, "title": title, "url": url, "keyword": keyword, "effort": effort, "owner": owner,
                      "instructions": instructions, "window": window, "expected_benefit": benefit, "success_measure": measure, "completion": completion,
                      "dependencies": deps or [], "confidence": conf or "medium", "score": s, "score_detail": comps, "why_now": _why(comps),
                      "priority": priority or ("high" if s >= 55 else "medium" if s >= 35 else "low"),
                      "quick_win": effort == "low" and s >= 35 and conf != "low", "trend_evidence": tr})
        return tasks[-1]

    for t in tech:
        sev = "confirmed_" + t["priority"] if t.get("confirmed") else "potential"
        quick = t.get("confirmed") and t["effort"] == "low"
        win = "1-30" if t.get("confirmed") and (t["priority"] == "high" or quick) else "31-60" if t["priority"] != "low" else "61-90"
        x = task("technical", t["title"], t["url"], None, t["effort"], "Developer / site admin", t["steps"], win,
                 t.get("business_impact") or "Removes a crawl or indexing obstacle.", "A new crawl no longer finds the issue on the listed URLs.",
                 "Status Verified after the next crawl.", conf="high" if t.get("confirmed") else "low", intent=None, service=False, pillar=False,
                 imps=t.get("search_impressions_affected"), volume=None, clicks=None, declining=False, tech=sev, page_type=None)
        if t.get("category") in kw.TECH_CATEGORIES:  # indexability, availability, redirects: they stop the page ranking at all
            for u in t.get("urls") or [t["url"]]:
                if u:
                    tech_by_url[norm_url(u)].append(x)
    for c in ctr:
        k = by_kw.get(c["keyword"]) or {}
        task("ctr", f"Rewrite the title and description of {c['url']}", c["url"], c["keyword"], "low", "SEO / content writer",
             [c["issue"], c["action"]], "1-30", f"More of the {c['impressions']} impressions can turn into clicks when the snippet answers the search. {NO_PROMISE}",
             f"CTR for “{c['keyword']}” towards about {c['expected_ctr']}% (typical for position {c['position']}), 28 days after publishing.",
             "New title and description approved, published and seen in a new crawl.", conf="high", intent=k.get("intent"), service=bool(k.get("service")),
             pillar=norm_url(c["url"]) in pillars, imps=c["impressions"], volume=None, clicks=c["clicks"], declining=bool(k.get("declining")), tech=None,
             page_type="service")
    for e in existing:
        perf = e.get("performance") or {}
        k = by_kw.get(e.get("primary_keyword") or "") or {}
        near = (perf.get("position") or 99) <= 20
        deps = [f"First: {x['title']}" for x in tech_by_url.get(norm_url(e["url"]), [])]
        task("page", e["title"], e["url"], e.get("primary_keyword"), "medium", "SEO / content writer", e["steps"],
             "1-30" if (near or e["priority"] == "high") and not deps else "31-60", e.get("expected_benefit") or NO_PROMISE,
             e.get("measurement") or "Search Console before/after.", "Approved changes published and confirmed by a new crawl.", deps,
             conf=e.get("confidence"), intent=k.get("intent"), service=bool(k.get("service")), pillar=norm_url(e["url"]) in pillars,
             imps=perf.get("impressions"), volume=k.get("volume"), clicks=perf.get("clicks"), declining=bool(k.get("declining")), tech=None,
             page_type=e.get("page_type"))
    for c in cls:
        if len(c["cannibalisation"]) >= 2 and c["pillar_page"]:
            task("cluster", f"Make {c['pillar_page']} the one page for “{c['name']}”", c["pillar_page"], c["primary_keyword"], "medium", "SEO",
                 [f"{len(c['cannibalisation'])} pages get impressions for the same searches: {', '.join(c['cannibalisation'][:4])}.",
                  f"Keep {c['pillar_page']} as the main page; refocus the others on their own topic or merge them (with a 301) after review.",
                  "Point internal links for this topic to the main page."], "31-60",
                 f"One clear page for the topic instead of several competing ones. {NO_PROMISE}",
                 "Search Console shows one main page for these searches 28 days later.", "Changes approved and published; a new crawl confirms the links.",
                 conf=c["confidence"], intent=c["intent"], service=c["business_relevance"] == "high", pillar=True, imps=c["impressions"], volume=c["volume"],
                 clicks=None, declining=False, tech=None, page_type=c["pillar_page_type"])
    by_dst: dict[str, list[dict]] = defaultdict(list)
    for lk in links["links"]:
        by_dst[lk["destination"]].append(lk)
    for dst, lks in by_dst.items():
        task("links", f"Add {len(lks)} internal link(s) to {dst}", dst, lks[0]["anchor"], "low", "SEO",
             [f"On {x['source']}, link “{x['anchor']}” to {dst} ({x['relationship'].lower()})." for x in lks], "31-60", lks[0]["expected_benefit"],
             "The next crawl counts the new links to the page.", "Links published and found by a new crawl.", conf=lks[0]["confidence"],
             intent=None, service=False, pillar=norm_url(dst) in pillars, imps=None, volume=None, clicks=None, declining=False, tech=None, page_type=None)
    for n in content:
        k = by_kw.get(n["primary_keyword"]) or {}
        service_like = n["classification"] in ("missing_service_page", "location_landing_page", "portfolio_case_study")
        deps = list(n["facts_to_confirm"])
        task("content", f"{n['content_type']}: {n['title']}", n["url"], n["primary_keyword"], "high" if service_like else "medium",
             "Content writer", [f"Write it from the brief (outline, questions, links, CTA): {n['slug']}.", "Edit and approve the draft; publish it yourself.",
                                "Add the internal links listed in the brief."], "61-90" if service_like else "31-60",
             f"A page for searches no page of yours targets yet. {NO_PROMISE}", "The page is indexed and shows impressions in Search Console within 8 weeks.",
             "Published, linked from the related pages and crawled without issues.", deps, conf=n["confidence"], intent=k.get("intent"),
             service=bool(k.get("service")), pillar=False, imps=k.get("impressions"), volume=k.get("volume"), clicks=None, declining=False, tech=None,
             page_type="service" if service_like else "article")
    for g in [x for x in comp.get("content_gaps") or [] if x["classification"] == "weak_existing_page"][:5]:
        task("competitor", f"Add missing sub-topics to {g['closest_page']}", g["closest_page"], None, "medium", "Content writer",
             [g["action"], f"Seen on {g['competitor_url']} ({g['competitor']}): {g['missing']}."], "61-90",
             f"Covers sub-topics a crawled competitor covers on the same subject. {NO_PROMISE}", "Search Console for the page, 28 days before/after.",
             "Sections approved and published.", conf="medium", intent=None, service=False, pillar=norm_url(g["closest_page"] or "") in pillars,
             imps=None, volume=None, clicks=None, declining=False, tech=None, page_type=None)
    cap = 4 if n_pages < 30 else 6 if n_pages < 200 else 8
    plan, backlog, carry = [], [], []
    for i, w in enumerate(WINDOWS):
        cand = sorted(carry + [t for t in tasks if t["window"] == w], key=lambda t: -t["score"])
        keep, carry = cand[:cap], cand[cap:]
        for t in keep:
            if t["window"] != w:
                t["moved_from"] = t["window"]
                t["window"] = w
        plan += keep
        if i == len(WINDOWS) - 1:
            backlog = carry
    for a, b in zip(plan, plan[1:], strict=False):
        if a["window"] == b["window"]:
            diff = max(a["score_detail"][:6], key=lambda c: c["points"] - next((x["points"] for x in b["score_detail"] if x["factor"] == c["factor"]), 0))
            a["before_next"] = f"Before “{b['title']}” ({a['score']} vs {b['score']}): more {diff['factor'].lower()}."
    if plan:
        plan.append({"id": _id("t", "review"), "kind": "review", "title": "Compare results with the recorded baseline", "url": None, "keyword": None,
                     "effort": "low", "owner": "SEO", "instructions": ["Open Performance tracking: compare each finished task with its baseline.",
                                                                        "Keep what worked; re-plan what did not move after 28 days."],
                     "window": "61-90", "expected_benefit": "Decisions based on measured change, not assumptions.",
                     "success_measure": "Every finished task has a measured change or a named missing metric.", "completion": "Review done.",
                     "dependencies": ["A baseline recorded before the work started"], "confidence": "high", "score": 0, "score_detail": [],
                     "why_now": "Always last: measures the work above.", "priority": "medium", "quick_win": False})
    return {"tasks": plan, "backlog": backlog, "capacity_per_window": cap,
            "quick_wins": [t["id"] for t in plan if t.get("quick_win")],
            "note": f"Up to {cap} tasks per 30 days for a site of {n_pages} crawled pages; the rest wait in the backlog. Scores order the work "
                    "(QRM estimate from business value, search opportunity, history, technical importance, conversion relevance, effort and confidence)."}


# ============================================================================ performance measurement
def baseline_key(site_id: int) -> str:
    return f"growth_baseline:{site_id}"


def metrics(rows: list[dict], url: str | None, keyword: str | None, ga_paths: dict | None) -> dict:
    """Search Console figures for the page (and the keyword on that page) over the plan's 28-day window; GA4 organic sessions when connected."""
    out: dict = {}
    if url:
        mine = [r for r in rows if r["page"] and norm_url(r["page"]) == norm_url(url)]
        i, c = sum(r["impressions"] for r in mine), sum(r["clicks"] for r in mine)
        out["page"] = {"impressions": i, "clicks": c, "ctr": round(100 * c / i, 2) if i else None,
                       "position": round(sum((r["position"] or 0) * r["impressions"] for r in mine) / i, 1) if i else None}
        if keyword:
            q = [r for r in mine if r["query"] == keyword]
            qi, qc = sum(r["impressions"] for r in q), sum(r["clicks"] for r in q)
            out["keyword"] = {"impressions": qi, "clicks": qc, "ctr": round(100 * qc / qi, 2) if qi else None,
                              "position": round(sum((r["position"] or 0) * r["impressions"] for r in q) / qi, 1) if qi else None}
        if ga_paths is not None:
            from ..integrations import ga4
            out["organic_sessions"] = (ga_paths.get(ga4.normalise_path(url)) or {}).get("sessions")
    return out


TARGET = {"technical": "Not found by the next crawl.", "ctr": "CTR towards the typical rate for its position.", "page": "Average position 10 or better for the main search.",
          "cluster": "One main page receives the topic's impressions.", "links": "The new links are found by the next crawl.",
          "content": "Indexed and showing impressions within 8 weeks.", "competitor": "More impressions for the page's searches."}


def tracking(db: Session, site: Site, tasks: list[dict], rows: list[dict], period: tuple[str, str], ga_paths: dict | None) -> dict:
    row = db.get(Setting, baseline_key(site.id))
    saved = row.value if row and isinstance(row.value, dict) else None
    if saved and datetime.fromisoformat(saved["recorded_at"]) < site.created_at.replace(microsecond=0):
        saved = None  # recorded for an earlier, deleted project that had the same id
    missing = [] if rows else ["Search Console data (connect and sync it)"]
    if ga_paths is None:
        missing.append("Google Analytics 4 organic sessions and conversions (not connected for this site)")
    if not saved:
        return {"recorded": False, "missing_metrics": missing, "items": [],
                "note": "No baseline recorded yet. Record it before starting the work, so the change can be measured afterwards."}
    items = []
    for tid, b in (saved.get("tasks") or {}).items():
        now = metrics(rows, b.get("url"), b.get("keyword"), ga_paths)
        change, miss = {}, []
        for level in ("page", "keyword"):
            before, after = (b.get("metrics") or {}).get(level), now.get(level)
            if not before or not after:
                continue
            change[level] = {k: (round(after[k] - before[k], 2) if after.get(k) is not None and before.get(k) is not None else None)
                             for k in ("impressions", "clicks", "ctr", "position")}
            miss += [f"{level} {k}" for k in ("ctr", "position") if after.get(k) is None or before.get(k) is None]
        items.append({"task_id": tid, "title": b.get("title"), "url": b.get("url"), "keyword": b.get("keyword"), "kind": b.get("kind"),
                      "target": TARGET.get(b.get("kind") or "", "Measured change"), "baseline": b.get("metrics"), "current": now, "change": change,
                      "missing_metrics": miss + ([] if b.get("url") else ["no page to measure"]), "in_current_plan": tid in {t["id"] for t in tasks}})
    return {"recorded": True, "recorded_at": saved.get("recorded_at"), "baseline_period": saved.get("period"), "current_period": {"start": period[0], "end": period[1]},
            "items": items, "missing_metrics": missing,
            "note": "Observational before/after figures, not a controlled test: seasonality, Google updates and other changes also move them. "
                    "A change is shown only where both periods have data."}


def record_baseline(db: Session, site: Site, tasks: list[dict], rows: list[dict], period: tuple[str, str], ga_paths: dict | None) -> dict:
    """Store today's figures for every roadmap task (one settings row per project; recording again replaces it)."""
    snap = {"recorded_at": utcnow().isoformat(timespec="seconds"), "period": {"start": period[0], "end": period[1]},
            "tasks": {t["id"]: {"title": t["title"], "url": t["url"], "keyword": t["keyword"], "kind": t["kind"],
                                "metrics": metrics(rows, t["url"], t["keyword"], ga_paths)} for t in tasks if t["kind"] != "review"}}
    row = db.get(Setting, baseline_key(site.id))
    if row is None:
        db.add(Setting(key=baseline_key(site.id), value=snap))
    else:
        row.value = snap
    return snap


# ============================================================================ entry point
def ga_paths_for(db: Session, site: Site, ga: dict) -> dict | None:
    if not ga.get("available"):
        return None
    from ..integrations import ga4
    return ga4.landing_trends(db, site.id, 28).get("current") or {}


def build(db: Session, site: Site, *, crawl, pages: dict, rows: list[dict], period: tuple[str, str], qmap: list[dict], tech: list[dict],
          existing: list[dict], new: list[dict], links: dict, own: list, comp: list[dict], tmpl, timgs, ga: dict) -> dict:
    owns = site_scope.matcher(db, site)
    rows = [r for r in rows if r["page"] is None or owns(r["page"])]
    prof_row = site_profile.current(db, site.id)
    prof = prof_row.profile if prof_row else None
    mkt = market_service.resolve(db, site, profile=prof)
    places = tuple(mkt["places"])
    secs = (prof or {}).get("sections") or {}

    def verified(sec: str) -> list[str]:
        return [str(i.get("value")).strip() for i in secs.get(sec) or [] if isinstance(i, dict) and i.get("kind") == "fact" and str(i.get("value") or "").strip()]

    services, audience = verified("services") + verified("products"), verified("audience")
    s2 = stage2(db, site)
    home_path = site_scope.path_prefix(site.url)
    titles = {p.url: p.title for p in pages.values()}
    kws = keywords(db, site, s2, rows, owns, places, titles, home_path)
    trends = trends_intel.relevant(db, site)  # cached analysis only: building the plan never fetches the feed
    for k in kws:
        k["trend_evidence"] = trends_intel.match(k["keyword"], trends) if trends else None
    cls = clusters(kws, pages, titles, home_path, services, s2["available"])
    for c in cls:
        c["trend_evidence"] = next((k["trend_evidence"] for k in kws if k["trend_evidence"] and k["keyword"] in [c["primary_keyword"], *c["supporting_keywords"]]), None)
    page_plans(db, site, crawl, pages, existing, kws, titles, home_path, tmpl, timgs)
    for e in existing:
        e["trend_evidence"] = trends_intel.match(e.get("primary_keyword") or "", trends) if trends else None
    ctr = ctr_fixes(qmap, owns)
    content = content_strategy(new, cls, kws, own, site, audience, pages, places)
    for n in content:
        n["trend_evidence"] = trends_intel.match(n["primary_keyword"], trends) if trends else None
        if n["trend_evidence"]:
            n["brief"]["trend_evidence"] = n["trend_evidence"]
    lp = link_plan(db, crawl, pages, cls, links.get("weak_pages") or [])
    key_urls = {norm_url(u) for u in [c["pillar_page"] for c in cls if c["pillar_page"]] + [e["url"] for e in existing]}
    technical_plan(tech, rows, key_urls, bool(rows))
    cs = competitor_strategy(s2, comp, kws)
    road = roadmap(tech, ctr, existing, content, lp, cls, cs, len(pages), kws)
    gp = ga_paths_for(db, site, ga)
    track = tracking(db, site, road["tasks"], rows, period, gp)
    limits = [x for x in (None if s2["available"] else s2["reason"], None if rows else "No Search Console data for this project.",
                          None if crawl else "No completed crawl.", None if services else "No verified services in a Business Profile: business relevance is not checked.")
              if x]
    overview = {"actionable_opportunities": len(road["tasks"]) - (1 if road["tasks"] else 0) + len(road["backlog"]),
                "high_priority": sum(t["priority"] == "high" for t in road["tasks"] + road["backlog"]), "pages_to_improve": len(existing),
                "new_content": len(content), "technical_tasks": len(tech), "topic_clusters": len(cls), "quick_wins": len(road["quick_wins"]),
                "status": "complete" if not limits else "limited", "limits": limits,
                "basis": f"Stage 2 keyword research #{s2.get('job_id')}" if s2["available"] else "Search Console queries, crawl and audit (no Stage 2 research)"}
    return {"stage2": {k: v for k, v in s2.items() if k != "report"}, "overview": overview, "clusters": cls, "ctr": ctr, "content": content,
            "trends": trend_section(db, site, trends, road),
            "link_plan": lp, "competitor_strategy": cs, "roadmap": road, "tracking": track,
            "market": {"label": mkt["label"], "places": list(places)}}


def trend_section(db: Session, site: Site, trends: list[dict], road: dict) -> dict:
    """Relevant Google Trends (cached analysis) with what to do about each and when. Trends inform timing and priority; they never
    replace business relevance and never change technical health."""
    m = trends_intel.geo_for(db, site)
    linked = {t["trend_evidence"]["term"] for t in road["tasks"] + road["backlog"] if t.get("trend_evidence")}
    items = []
    for t in trends[:15]:
        action = {"improve_page": f"Update {t['page']}" if t.get("page") else "Update the closest existing page",
                  "new_content": f"Plan timely content for “{t.get('target_keyword') or t['term']}”", "monitor": "Monitor: no action yet"}.get(t["opportunity"], "No action")
        items.append({**trends_intel.evidence(t), "opportunity": t["opportunity"], "action": action, "page": t.get("page"),
                      "target_keyword": t.get("target_keyword"), "related_service": t.get("related_service"),
                      "suggested_window": "1-30" if t["opportunity"] in ("improve_page", "new_content") and t["priority"] == "high" else "31-60"
                      if t["opportunity"] in ("improve_page", "new_content") else None, "in_roadmap": t["term"] in linked})
    return {"geo": m["geo"], "country": m["country"], "items": items, "source": trends_intel.SOURCE, "limits": trends_intel.RSS_LIMITS,
            "keyword_interest": trends_intel.INTEREST_NA, "seasonality": "Not available: seasonal patterns need keyword interest history (official Trends API).",
            "note": "Trends add timing and a small priority signal to tasks that already have business evidence; popularity alone never creates a task."}


# ============================================================================ optional AI help for a brief
CLAIM = re.compile(r"\b(award|certified|certification|accredited|licensed|guarantee\w*|years of experience|#\s?1|number one|best in|top[- ]rated|"
                   r"testimonial|review(s|ed)? by|trusted by|leading)\b", re.I)


def ai_prompt(b: dict, profile_text: str) -> str:
    import json as _json
    facts = {k: b[k] for k in ("title", "content_type", "primary_keyword", "supporting_keywords", "search_intent", "questions", "topics", "outline")}
    return ("You help plan a web page for a human writer. Suggest extra section headings and questions for the brief below.\n"
            "Rules: use only the topic, keywords and business facts given; no numbers, prices, statistics, results, awards, credentials, reviews "
            "or claims about the business; do not repeat headings already in the outline; at most 6 sections and 8 questions.\n"
            'Reply with one JSON object: {"outline": [{"h2": str, "h3": [str]}], "questions": [str]}\n'
            f"Brief: {_json.dumps(facts, ensure_ascii=False)}\nVerified business facts:\n{profile_text or 'none recorded'}")


def validate_ai(parsed, b: dict, facts_text: str) -> tuple[dict, int, bool]:
    """Keep only well-formed, short suggestions without numbers or business claims that are not in the facts."""
    from ..keywords.insights import _numbers
    known = _numbers(facts_text)
    have = {o["h2"].lower() for o in b["outline"]}
    ok = isinstance(parsed, dict) and isinstance(parsed.get("outline", []), list) and isinstance(parsed.get("questions", []), list)
    dropped = 0

    def clean(t) -> str | None:
        nonlocal dropped
        if not isinstance(t, str) or not t.strip() or len(t) > 160 or not (_numbers(t) <= known) or (CLAIM.search(t) and not CLAIM.search(facts_text)):
            dropped += 1
            return None
        return " ".join(t.split())

    outline, questions = [], []
    for o in (parsed.get("outline") or [])[:6] if ok else []:
        h2 = clean(o.get("h2")) if isinstance(o, dict) else None
        if h2 and h2.lower() not in have:
            outline.append({"h2": h2, "h3": [x for x in (clean(h) for h in (o.get("h3") or [])[:5] if isinstance(o.get("h3"), list)) if x]})
    for q in (parsed.get("questions") or [])[:8] if ok else []:
        if (c := clean(q)):
            questions.append(c)
    return {"outline": outline, "questions": questions}, dropped, ok


async def ai_brief(db: Session, user, site: Site, b: dict, provider: str | None = None, model: str | None = None) -> dict:
    """AI suggestions for one brief through the existing provider manager (routes, privacy rules, fallback and run tracking apply).
    Sent: the brief's keywords and outline and the verified Business Profile summary. Nothing is saved or published."""
    from ..ai_providers import manager
    from ..ai_providers import runs as ai_runs
    from ..integrations import ai

    cfg = manager.resolve(db, user, "growth_plan", provider, model)
    ai_runs.labelled(cfg, "content_brief")
    prof = site_profile.current(db, site.id)
    profile_text = site_profile.for_prompt(prof.profile) if prof else ""
    prompt = ai_prompt(b, profile_text)
    ai_runs.last_run.set(None)
    answer = await ai.complete(cfg, prompt, max_tokens=1500)
    run = ai_runs.last_run.get() or {}
    parsed = ai_runs.json_object(answer)
    out, dropped, ok = validate_ai(parsed, b, prompt)
    ai_runs.annotate(run.get("run_uid"), {"schema_valid": ok, "no_unsupported_claims": dropped == 0})
    if not ok:
        raise ValueError("The AI reply was not in the expected format; nothing was used.")
    return {**out, "dropped": dropped, "provider": run.get("provider") or cfg.get("provider"), "model": run.get("model") or cfg.get("model"),
            "prompt_version": run.get("prompt_version") or ai_runs.prompt_version("content_brief"), "run_uid": run.get("run_uid"),
            "note": "AI suggestions: check each one. They are not saved into the plan and nothing is published."
                    + (f" {dropped} suggestion(s) were removed (numbers or claims not in the facts, or badly formed)." if dropped else "")}
