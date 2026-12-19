"""Growth Plan: one structured plan built only from measured data (crawl, Search Console, Google Analytics 4 when connected,
competitor crawls, workflow records).

Sections: executive summary, technical SEO, Search Console opportunities, existing pages to improve, new pages to create,
content and keyword opportunities, competitor analysis, internal linking, visitor behaviour (GA4), conversion, 30/60/90-day roadmap, performance
tracking. Every recommendation has the same shape (title, exact URL, priority, reason, evidence, steps, effort, status) so the
UI can filter them. Nothing here predicts rankings, traffic or leads; Search Console impressions are a demand signal, not volume.

Data rules applied here: crawl findings back technical items; Search Console backs query and page claims; competitor crawls
back comparisons; a missing keyword overlap is never treated as proof that a service is missing; a page is suggested only after
the existing pages were searched for the same topic; anything unavailable is named in ``data_notes``.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..audit import site_health
from ..keywords.research import classify_intent
from ..models import Crawl, GscRow, OptChange, OptMeasurement, Page, Recommendation, Site
from ..optimization.opportunities import norm_url
from ..text import content_tokens, stem
from . import actions, gap_report, page_report
from .competitors import is_article, latest_crawl

DAYS = 28
COMMERCIAL = ("commercial", "transactional")
OPEN = ("pending", "planned", "in_progress")
PRIO = {"critical": "high", "high": "high", "medium": "medium", "low": "low", "info": "low"}
EFFORT = {"easy": "low", "moderate": "medium", "hard": "high"}
TESTIMONIAL = re.compile(r"\b(testimonial|reviews?|what our clients|clients say|client stories)\b", re.I)
TRUST = re.compile(r"\b(certified|certification|partner|award|accredited|years of experience|guarantee)\b", re.I)
LINK_RULES = ("broken_internal_link", "broken_external_link")
NOT_AVAILABLE = "Not available"


def _stems(text: str) -> set[str]:
    return {stem(t) for t in content_tokens(text or "")}


def _item(section: str, title: str, url: str | None, priority: str, reason: str, evidence: list[str], steps: list[str], effort: str,
          status: str = "pending", category: str = "", **extra) -> dict:
    return {"id": f"{section}:{hashlib.sha1(f'{title}|{url}'.encode()).hexdigest()[:12]}", "section": section, "title": title, "url": url, "priority": priority,
            "reason": reason, "evidence": [e for e in evidence if e], "steps": steps, "effort": effort, "status": status,
            "category": category or section, **extra}


# ----------------------------------------------------------------------------- Search Console (exact query-page rows)
def gsc_rows(db: Session, site_id: int, days: int = DAYS, end_offset: int = 0):
    base = (GscRow.site_id == site_id, GscRow.dataset == "query_page", GscRow.query.isnot(None))
    hi = db.scalar(select(func.max(GscRow.day)).where(*base))
    if hi is None:
        return None, None, []
    hi = hi - timedelta(days=end_offset)
    lo = hi - timedelta(days=days - 1)
    rows = db.execute(select(GscRow.query, GscRow.page, func.sum(GscRow.clicks), func.sum(GscRow.impressions),
                             func.sum(GscRow.position * GscRow.impressions) / func.nullif(func.sum(GscRow.impressions), 0))
                      .where(*base, GscRow.day.between(lo, hi)).group_by(GscRow.query, GscRow.page)).all()
    return lo, hi, [{"query": q.lower(), "page": p, "clicks": round(c or 0), "impressions": round(i or 0), "position": round(pos, 1) if pos else None}
                    for q, p, c, i, pos in rows]


def query_map(rows: list[dict], pages: dict[str, Page], limit: int = 60) -> list[dict]:
    """Query -> exact ranking URL(s), with cannibalisation when two or more pages each get 10%+ of a query's impressions."""
    by_q: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_q[r["query"]].append(r)
    out = []
    for q, items in by_q.items():
        imps = sum(x["impressions"] for x in items)
        clicks = sum(x["clicks"] for x in items)
        with_page = sorted([x for x in items if x["page"]], key=lambda x: -x["impressions"])
        top = with_page[0] if with_page else None
        pg = pages.get(norm_url(top["page"])) if top else None
        sharing = [x for x in with_page if imps and x["impressions"] / imps >= 0.1]
        out.append({"query": q, "intent": classify_intent(q)["intent"], "impressions": imps, "clicks": clicks,
                    "ctr": round(100 * clicks / imps, 2) if imps else None,
                    "position": round(sum((x["position"] or 0) * x["impressions"] for x in items) / imps, 1) if imps else None,
                    "ranking_url": top["page"] if top else None, "ranking_url_label": None if top else "Ranking page not identified",
                    "current_title": (pg.title if pg else NOT_AVAILABLE) if top else None, "current_h1": (pg.h1 if pg else NOT_AVAILABLE) if top else None,
                    "pages": [{"page": x["page"], "impressions": x["impressions"], "clicks": x["clicks"], "position": x["position"]} for x in with_page[:4]],
                    "cannibalised": len(sharing) >= 2})
    out.sort(key=lambda r: -r["impressions"])
    return out[:limit]


# ----------------------------------------------------------------------------- sections
def technical(db: Session, site: Site, crawl: Crawl | None) -> tuple[list[dict], list[dict]]:
    if crawl is None:
        return [], []
    recs = db.scalars(select(Recommendation).where(Recommendation.site_id == site.id, Recommendation.source == "audit",
                                                   Recommendation.status.in_(OPEN)).order_by(Recommendation.priority.desc(), Recommendation.id)).all()
    by_rule: dict[str, list[Recommendation]] = defaultdict(list)
    for r in recs:
        by_rule[r.rule_id].append(r)
    groups = sorted(by_rule.values(), key=lambda g: -g[0].priority)[:15]
    examples = [g[i] for g in groups for i in range(min(5, len(g)))]
    acts = actions.actions_for(db, examples)
    items, broken = [], []
    for g in groups:
        head = g[0]
        ft = actions.finding_type(head)
        ev = []
        for r in g[:5]:
            a = acts.get(r.id) or {}
            cur = (a.get("current") or "").split("\n")[0][:200]
            ev.append(f"{r.url}: {cur}" if cur else r.url)
        steps = [head.fix, f"Where: {(acts.get(head.id) or {}).get('location') or 'the page'}.",
                 "Verify: run a new crawl; the recommendation is marked Verified only when that crawl no longer finds the issue on these URLs."]
        items.append(_item("technical", f"{head.title}" + (f" ({len(g)} URLs)" if len(g) > 1 else ""), head.url, PRIO.get(head.severity, "medium"),
                           head.why, [f"{'Confirmed by the crawler' if ft == 'confirmed' else 'Potential issue (not proven)'}: {len(g)} URL(s)"] + ev,
                           [s for s in steps if s], EFFORT.get(head.difficulty, "medium"), head.status, head.category,
                           rule_id=head.rule_id, urls=[r.url for r in g[:25]], finding_type=ft, severity=head.severity, recommendation_ids=[r.id for r in g[:25]]))
    for r in by_rule.get("broken_internal_link", []) + by_rule.get("broken_external_link", []):
        for lk in (r.details or {}).get("links") or []:
            if not lk.get("url"):
                continue
            broken.append({"source_page": r.url, "destination": lk["url"], "anchor": lk.get("anchor") or "(no link text)",
                           "status": lk.get("status") or lk.get("error") or NOT_AVAILABLE, "internal": r.rule_id == "broken_internal_link",
                           "fix": "Point the link to the page that replaced it, or remove the link.",
                           "verification": "Recheck the link (Links → Recheck) or run a new crawl; it counts as fixed only when the check answers 2xx."})
    return items, broken[:200]


def existing_pages(db: Session, site: Site, crawl: Crawl | None, pages: dict[str, Page], rows: list[dict], kw_recs: list[Recommendation],
                   audit_by_url: dict[str, list[Recommendation]], tmpl: set[str], timgs: set[str], period: tuple[str, str], limit: int = 15) -> list[dict]:
    by_page: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if r["page"]:
            by_page[norm_url(r["page"])].append(r)
    recs_by_page: dict[str, list[Recommendation]] = defaultdict(list)
    for r in kw_recs:
        if actions.is_page_rec(r):
            recs_by_page[norm_url(r.url)].append(r)

    def opportunity(qs: list[dict]) -> int:
        return sum(q["impressions"] for q in qs if q["position"] and 3.5 < q["position"] <= 30)

    candidates = sorted(set(by_page) | set(recs_by_page), key=lambda u: -(opportunity(by_page.get(u, [])) + 50 * len(recs_by_page.get(u, []))))
    out = []
    for u in candidates:
        pg = pages.get(u)
        qs = sorted(by_page.get(u, []), key=lambda q: -q["impressions"])
        if pg is None or (not opportunity(qs) and not recs_by_page.get(u)):
            continue
        facts = page_report.page_facts(db, crawl, pg, tmpl, timgs)
        gsc = {"available": bool(qs), "start": period[0], "end": period[1], "queries": [{**q, "intent": classify_intent(q["query"])["intent"]} for q in qs]}
        cov = page_report.coverage(facts, gsc["queries"], db.scalar(select(Page.text).where(Page.id == pg.id)))
        checks = [c for c in page_report.checks(facts, gsc, cov) if c["status"] in ("improve", "missing")]
        imps, clicks = sum(q["impressions"] for q in qs), sum(q["clicks"] for q in qs)
        pos = round(sum((q["position"] or 0) * q["impressions"] for q in qs) / imps, 1) if imps else None
        grouped = recs_by_page.get(u, [])
        prio = "high" if opportunity(qs) >= 300 or any(r.severity == "high" for r in grouped) else "medium" if opportunity(qs) >= 50 or grouped else "low"
        audit = audit_by_url.get(u, [])
        steps = [f"{c['label']}: {c['finding']}" for c in checks] or ["The page passes the automatic checks; review the queries below for missing sub-topics."]
        steps.append("Open the page report to generate each change (current vs suggested) and approve it.")
        status = "in_progress" if any(r.status == "in_progress" for r in grouped) else "pending"
        out.append(_item(
            "existing_pages", f"Improve {pg.h1 or pg.title or pg.url}", pg.url, prio,
            f"Shown in Google for {len(qs)} search(es) with {imps} impressions in 28 days, average position {pos if pos is not None else NOT_AVAILABLE}: "
            "moving from page 2-3 to page 1 needs the page to answer these searches better.",
            [f"“{q['query']}”: {q['impressions']} impressions, {q['clicks']} clicks, position {q['position']}" for q in qs[:5]]
            + ([f"Groups {len(grouped)} keyword recommendation(s): " + "; ".join(sorted({(r.related_keywords or [r.title])[0] for r in grouped}))] if grouped else []),
            steps, "medium", status, "existing_pages",
            topic=pg.h1 or pg.title, queries=[{k: q[k] for k in ("query", "impressions", "clicks", "position")} for q in qs[:10]],
            performance={"impressions": imps, "clicks": clicks, "ctr": round(100 * clicks / imps, 2) if imps else None, "position": pos},
            seo_status={"open_audit_issues": len(audit), "issues": sorted({r.title for r in audit})[:8]},
            issues=[c["finding"] for c in checks], page_report=pg.url, recommendation_ids=[r.id for r in grouped],
            keyword_variations=sorted({k for r in grouped for k in (r.related_keywords or [])})[:20]))
        if len(out) >= limit:
            break
    return out


def _closest(topic: set[str], own: list) -> tuple[object | None, float]:
    """The page of this website whose title, H1 and headings contain most of the topic words (home, listing and archive pages
    excluded: they mention everything and are never the right place for one topic)."""
    best, score = None, 0.0
    for p in own:
        if p.path in ("", "/") or gap_report.SKIP_PATH.search(p.path) or gap_report.LISTING.search(p.path):
            continue  # thin pages still count: a short page on the topic should be improved, not duplicated
        ps = _stems(f"{p.title} {p.h1} {' '.join(p.heads)}")
        s = len(topic & ps) / len(topic) if topic else 0.0
        if s > score:
            best, score = p, s
    return best, score


def _offered(topic: set[str], own: list, share: float = 0.8) -> list[str]:
    """Pages of this website whose text contains most of the topic words: evidence the business offers or covers it
    (never proof on its own; the person confirms)."""
    if not topic:
        return []
    return [p.url for p in own if len(topic & p.text_stems) / len(topic) >= share][:5]


def clean_topic(text: str | None) -> str:
    """A competitor's heading as a topic: without the year, brackets or a " | Guide" / " - Brand" suffix (their page, not our topic)."""
    text = re.split(r"\s+[|\u2013\u2014-]\s+", text or "")[0]
    return re.sub(r"\s*\([^)]*\)|\s*\[[^\]]*\]|\b(in\s+|for\s+)?(19|20)\d\d\b", "", text).strip(" :-,") or (text or "").strip()


def _place_words(text: str, places: tuple[str, ...]) -> set[str]:
    """Stems of the words in ``text`` that name a place: the project's own places, a US state or a listed city, or "in/near <Place>"."""
    from ..serp import insight
    low = (text or "").lower()
    names = [p for p in (*places, *insight.US_STATES, *insight.CITIES) if re.search(rf"\b{re.escape(p)}\b", low)]
    names += re.findall(r"\b(?:in|near)\s+((?:[A-Z][a-z]+\s?){1,3})", text or "")
    return {stem(t) for n in names for t in content_tokens(n)}


def classify_new(topic: set[str], own: list, intent: str, page_type: str | None, has_demand: bool, article: bool, text: str = "",
                 places: tuple[str, ...] = ()) -> tuple[str, object | None, float, list[str]]:
    best, score = _closest(topic, own)
    if page_type == "blog" or article:
        offered = _offered(topic, own, 0.6)  # an article must fit topics the site already covers
        if best is not None and score >= 0.85:
            return "existing_page_improvement", best, score, offered
        return ("supporting_article" if offered or has_demand else "not_relevant"), best, score, offered
    offered = _offered(topic, own)
    if best is not None and score >= 0.75:
        return "existing_page_improvement", best, score, offered
    if page_type in ("case_studies",):
        return "portfolio_case_study", best, score, offered
    vocab = set().union(*(p.text_stems for p in own)) if own else set()
    known, unknown = topic & vocab, topic - vocab
    if (not offered and unknown and unknown & _place_words(text, places) and len(known) >= 2 and len(known) / len(topic) >= 0.5
            and (svc := _offered(known, own, 1.0))):
        # the service words are on your site, the rest (often a place name) is not: a location page, if you serve that place
        return "location_landing_page", best, score, svc
    if not offered and not has_demand:
        return "not_relevant", best, score, offered
    if page_type == "locations":
        return "location_landing_page", best, score, offered
    if intent == "informational":
        return "supporting_article", best, score, offered
    return "missing_service_page", best, score, offered


def _brand_words(gap: dict | None) -> set[str]:
    if not gap:
        return set()
    c = gap["competitor"]
    return {w for w in re.findall(r"[a-z]{3,}", f"{c['name']} {c['domain'].split('.')[0]}".lower())}


NEW_LABEL = {"missing_service_page": "Missing service page", "supporting_article": "Supporting article", "location_landing_page": "Location landing page (only if you serve that area)",
             "portfolio_case_study": "Portfolio / case study", "existing_page_improvement": "Improve an existing page instead", "not_relevant": "Not relevant unless you offer it"}


UTILITY_TOPIC = re.compile(r"\b(terms|privacy|cookies?|policy|policies|disclaimer|legal|imprint|sitemap|log ?in|sign ?in|sign ?up|register|"
                           r"account|cart|checkout|wishlist|404|page not found|thank you|accessibility statement|careers?|jobs?)\b", re.I)


def new_pages(site: Site, own: list, kw_recs: list[Recommendation], gaps: dict, demand: dict[str, int], places: tuple[str, ...] = ()) -> list[dict]:
    from .site_scope import path_prefix
    base = f"{urlsplit(site.url).scheme}://{urlsplit(site.url).netloc}{path_prefix(site.url)}"  # a folder project's new pages go in its folder
    out, seen = [], []
    cands = []
    for r in kw_recs:
        if (r.url or "").startswith("new-page:"):
            label = r.details.get("cluster") if r.details else None
            kws = r.related_keywords or []
            cands.append({"topic": label or (kws[0] if kws else r.title), "keywords": kws, "source": "keyword research", "rec": r, "page_type": None})
    for g in (gaps.get("missing_pages") or [])[:25]:
        tp = g["their_page"]
        cands.append({"topic": clean_topic(tp.get("h1") or tp.get("title")), "raw_topic": tp.get("h1") or tp.get("title"), "keywords": [], "source": "competitor", "gap": g,
                      "page_type": next((k for k, _l, pat in gap_report.PAGE_TYPES if gap_report._has_type(urlsplit(tp["url"]).path, pat)), None)})
    own_vocab = set().union(*(p.text_stems for p in own)) if own else set()
    for c in cands:
        if UTILITY_TOPIC.search(c["topic"] or ""):
            continue  # legal and utility pages (terms, privacy, login, cart...) are never growth content
        topic = _stems(c["topic"]) - _stems(site.name)
        if not topic or any(len(topic & s) / len(topic | s) >= 0.6 for s in seen):
            continue  # duplicate of a candidate already listed
        seen.append(topic)
        brand = {stem(w) for w in _brand_words(c.get("gap"))} - own_vocab
        if topic & brand:
            continue  # a page about the competitor itself ("The Seven Seas SEO Advantage") is not a topic for this website
        words = " ".join(c["keywords"][:1] or [c["topic"]])
        intent = classify_intent(words)["intent"]
        imps = sum(v for q, v in demand.items() if topic <= _stems(q))
        kind, best, score, offered = classify_new(topic, own, intent, c["page_type"], imps > 0, c["source"] == "competitor" and is_article(c.get("raw_topic") or c["topic"]),
                                                  text=c["topic"], places=places)
        ev = [f"Search Console: {imps} impressions in 28 days for searches containing these words" if imps else "Search Console: no impressions for these words yet"]
        if c["source"] == "competitor":
            g = c["gap"]
            ev.append(f"{g['competitor']['name']} has {g['their_page']['url']}" + (f" (also {len(g['also'])} more competitor(s))" if g.get("also") else ""))
        else:
            ev.append(f"Keyword research recommendation #{c['rec'].id}: {c['rec'].title}")
        ev.append(f"Closest page on your site: {best.url} ({round(score * 100)}% of the topic words in its title/headings)" if best else "No page on your site covers these words")
        ev.append(f"Your site mentions this topic on: {', '.join(offered[:3])}" if offered else
                  "Your site never mentions this topic: confirm you offer it before creating a page (a competitor having it is not proof).")
        slug = gap_report._slug(c["topic"])
        prio = "low" if kind in ("not_relevant",) else "high" if imps >= 100 and offered else "medium"
        if kind == "existing_page_improvement":
            steps = [f"Do not create a new page: {best.url} already covers this topic.", "Open its page report and add the missing sub-topics there."]
        elif kind == "not_relevant":
            steps = ["Skip unless your business actually offers this. If it does, describe it on an existing service page first."]
        else:
            steps = [f"Create {base}/{slug}/ focused on “{words}”.", "Generate the full draft (title, meta, H1, outline with content, FAQ, CTA, links), then edit and approve it.",
                     "Link to it from the closest related page and the main navigation or a hub page.", "Check Search Console for impressions 4-8 weeks after publishing."]
        out.append(_item("new_pages", f"{NEW_LABEL[kind]}: {c['topic']}", f"{base}/{slug}/" if kind not in ("existing_page_improvement", "not_relevant") else (best.url if best else None),
                         prio, "Searchers or competitors show demand for a topic no page of yours targets." if kind not in ("existing_page_improvement", "not_relevant")
                         else "Checked against your existing pages before suggesting anything new.", ev, steps,
                         "high" if kind in ("missing_service_page", "location_landing_page") else "medium", "pending", kind,
                         classification=kind, classification_label=NEW_LABEL[kind], slug=f"/{slug}/", primary_keyword=words,
                         related_keywords=c["keywords"][:10], intent=intent, offered_evidence=offered, closest_page=best.url if best else None,
                         similarity=round(score, 2), gap_id=c["gap"]["id"] if c.get("gap") else None, recommendation_id=c["rec"].id if c.get("rec") else None,
                         topic=c["topic"]))
    order = ["missing_service_page", "location_landing_page", "supporting_article", "portfolio_case_study", "existing_page_improvement", "not_relevant"]
    out.sort(key=lambda i: (order.index(i["classification"]), {"high": 0, "medium": 1, "low": 2}[i["priority"]]))
    return out[:30]


def competitor_page_type(url: str, title: str) -> str:
    path = urlsplit(url).path.lower()
    segs = [s for s in path.split("/") if s]
    def has(key: str) -> bool:
        pat = next(p for k, _l, p in gap_report.PAGE_TYPES if k == key)
        return any(pat.search(s) for s in segs)

    for key, label in (("pricing", "pricing"), ("case_studies", "case study / portfolio"), ("blog", "blog")):
        if has(key):
            return label
    if is_article(title):
        return "informational"
    if has("locations"):
        return "location"
    return "sub-service" if len(segs) >= 2 else "service"


def competitors(gaps: dict, own: list) -> list[dict]:
    if not gaps.get("available"):
        return []
    out = []
    own_vocab = set().union(*(p.text_stems for p in own)) if own else set()
    for g in gaps.get("missing_pages") or []:
        tp = g["their_page"]
        topic = _stems(tp.get("h1") or tp.get("title") or "")
        ptype = competitor_page_type(tp["url"], tp.get("h1") or tp.get("title") or "")
        offered = _offered(topic, own, 0.6 if ptype in ("blog", "informational") else 0.8)
        if topic & ({stem(w) for w in _brand_words(g)} - own_vocab):
            kind, action = "no_relevant_opportunity", "About the competitor itself (its brand name is in the title): nothing to copy."
        elif ptype in ("blog", "informational") and not offered:
            kind, action = "no_relevant_opportunity", "An article on a topic your website does not cover: skip unless it fits your services."
        elif ptype in ("blog", "informational"):
            kind, action = "missing_supporting_article", "Write a supporting article if the topic fits your audience; link it to the related service page."
        elif ptype == "case study / portfolio":
            kind, action = "competitor_advantage", "Publish real projects as case studies (only genuine client work)."
        elif offered:
            kind, action = "missing_service_page", f"You mention this service on {offered[0]} but have no dedicated page: create one."
        else:
            kind, action = "missing_service", "Your site never mentions this: only act if you offer it. A competitor having it is not evidence that you should."
        out.append({"id": g["id"], "competitor": g["competitor"]["name"], "competitor_url": tp["url"], "page_type": ptype, "topic": tp.get("h1") or tp.get("title"),
                    "closest_page": (g.get("your_page") or {}).get("url"), "similarity": g.get("similarity"), "missing": "A page about this topic",
                    "offers_service": "yes (mentioned on your site)" if offered else "not found on your site", "classification": kind, "action": action,
                    "also": [a["competitor"]["name"] for a in g.get("also") or []]})
    for s in gaps.get("missing_sections") or []:
        out.append({"id": s["id"], "competitor": s["competitor"]["name"], "competitor_url": s["their_page"]["url"],
                    "page_type": competitor_page_type(s["their_page"]["url"], s["their_page"].get("title") or ""), "topic": s["their_page"].get("h1"),
                    "closest_page": s["your_page"]["url"], "similarity": s["similarity"], "missing": "; ".join(s["missing_headings"][:6]),
                    "offers_service": "yes (you have a page on it)", "classification": "weak_existing_page",
                    "action": f"Add these sub-topics to {s['your_page']['url']} (in your own words; competitor text is research only)."})
    for t in gaps.get("missing_page_types") or []:
        out.append({"id": t["id"], "competitor": ", ".join(t["competitors"]), "competitor_url": (t["examples"] or [None])[0], "page_type": t["label"],
                    "topic": t["label"], "closest_page": None, "similarity": None, "missing": t["label"], "offers_service": "not applicable",
                    "classification": "competitor_advantage", "action": t["action"] + " (only with real content: no invented reviews or results)."})
    return out


def conversion(db: Session, crawl: Crawl | None, pages: dict[str, Page], items: list[dict], tmpl: set[str], timgs: set[str]) -> list[dict]:
    if crawl is None:
        return []
    contact = next((p.url for p in pages.values() if re.search(r"/(free-quote|get-a-quote|request-a-quote|quote|contact|contact-us)/?$", urlsplit(p.url).path)), None)
    out = []
    for it in items[:12]:
        pg = pages.get(norm_url(it["url"]))
        if pg is None or page_report.BLOG_PATH.search(urlsplit(pg.url).path):
            continue
        f = page_report.page_facts(db, crawl, pg, tmpl, timgs)
        heads = " ".join(h["text"] for h in f["headings"])
        quote = [c for c in f["ctas"] if page_report.CTA_PATH.search(urlsplit(c["destination"]).path or "")]
        checks = {
            "service_clarity": bool(f["h1"]) and bool(it.get("queries")) and bool(_stems(f["h1"] or "") & _stems(it["queries"][0]["query"])),
            "visible_cta": bool(f["ctas"]), "quote_option": bool(quote),
            "testimonials_section": bool(TESTIMONIAL.search(heads)), "trust_signals": sorted({m.lower() for m in TRUST.findall(pg.text or "")})[:5],
        }
        if not f["ctas"]:
            rec_cta, why = "Request a quote", "No contact, quote or booking link was found on this commercial page."
        elif not quote:
            rec_cta, why = "Request a quote", "The page has calls to action but none leads to a quote or contact page."
        else:
            rec_cta, why = None, "A quote/contact call to action exists; check it is visible without scrolling on mobile."
        out.append({"page": pg.url, "current_cta": [c["text"] for c in f["ctas"][:4]] or None, "recommended_cta": rec_cta,
                    "destination": (quote[0]["destination"] if quote else contact) or "[PLACEHOLDER: your contact page]",
                    "placement": "Directly below the H1 and again after the last content section" if rec_cta else "Keep; confirm it is above the fold",
                    "reason": why, "checks": checks,
                    "notes": ["Testimonials found: make sure every quote is from a real client." if checks["testimonials_section"] else
                              "No testimonial section: add one only with genuine client quotes.",
                              "Service area: confirm the page names the areas you actually serve."]})
    return out


def internal_linking(db: Session, site: Site, crawl: Crawl | None, pages: dict[str, Page], rows: list[dict], broken: list[dict]) -> dict:
    if crawl is None:
        return {"weak_pages": [], "broken_internal": [], "navigation": []}
    imps = Counter()
    for r in rows:
        if r["page"]:
            imps[norm_url(r["page"])] += r["impressions"]
    weak = []
    for u, n in imps.most_common(60):
        pg = pages.get(u)
        if pg is None or pg.inlinks >= 3 or not pg.indexable:
            continue
        ops = page_report.link_opportunities(db, site, crawl, pg, limit=3)
        weak.append({"page": pg.url, "inlinks": pg.inlinks, "impressions": n, "suggestions": ops,
                     "reason": f"Only {pg.inlinks} page(s) link here although Google showed it {n} times in 28 days."})
        if len(weak) >= 10:
            break
    nav = [{"page": p.url, "depth": p.depth, "impressions": imps.get(norm_url(p.url), 0),
            "suggestion": f"{p.depth} clicks from the home page: link it from a menu, hub or the closest service page."}
           for p in pages.values() if (p.depth or 0) >= 4 and p.indexable and imps.get(norm_url(p.url), 0) > 0][:10]
    return {"weak_pages": weak, "broken_internal": [b for b in broken if b["internal"]], "navigation": nav}


def tracking(db: Session, site_id: int) -> dict:
    lo, hi, now = gsc_rows(db, site_id)
    _plo, _phi, prev = gsc_rows(db, site_id, end_offset=DAYS) if hi else (None, None, [])

    def tot(rows):
        i, c = sum(r["impressions"] for r in rows), sum(r["clicks"] for r in rows)
        return {"impressions": i, "clicks": c, "ctr": round(100 * c / i, 2) if i else None}

    changes = Counter(s for (s,) in db.execute(select(OptChange.status).where(OptChange.site_id == site_id)))
    meas = db.execute(select(OptChange.id, OptChange.url, OptChange.element, OptMeasurement.window_days, OptMeasurement.verdict, OptMeasurement.status)
                      .join(OptMeasurement, OptMeasurement.change_id == OptChange.id).where(OptChange.site_id == site_id)
                      .order_by(OptMeasurement.measured_at.desc()).limit(20)).all()
    return {"period": {"start": lo.isoformat(), "end": hi.isoformat()} if hi else None, "current": tot(now) if hi else None,
            "previous": tot(prev) if prev else None, "changes_by_status": dict(changes),
            "measurements": [{"change_id": i, "url": u, "element": e, "window_days": w, "verdict": v, "status": s} for i, u, e, w, v, s in meas],
            "note": "Before/after comparisons are observational (not randomised tests): other changes, seasonality and Google updates also move these numbers."}


# ----------------------------------------------------------------------------- Google Analytics 4 (measured visitor behaviour)
GA_MIN = 20  # sessions below which rates are too noisy to act on


def _pct(v: float | None) -> str:
    return NOT_AVAILABLE if v is None else f"{v * 100:.0f}%"


def analytics(db: Session, site: Site, pages: dict[str, Page], rows: list[dict], gsc_period: tuple[str, str]) -> dict:
    """Items that need GA4: organic traffic with weak engagement, impressions with few clicks (with what visitors did),
    visitors without key events, and landing pages gaining or losing organic sessions. Each names its evidence."""
    from ..integrations import ga4

    tr = ga4.landing_trends(db, site.id, DAYS)
    if not tr.get("available"):
        return {"available": False, "items": [], "reason": "not connected for this site, or no data was imported yet "
                "(Settings → Integrations → Google Analytics 4)."}
    rng = f"{tr['start']} to {tr['end']}"
    src = f"Google Analytics 4, organic search landing sessions, {rng}"
    site_rate, cur, prev = tr.get("site_engagement_rate"), tr["current"], tr.get("previous")
    keys_known = tr.get("key_events_configured")
    by_path = {ga4.normalise_path(u): pg.url for u, pg in pages.items()}
    origin = site.url.rstrip("/")
    items: list[dict] = []

    def url_for(path: str) -> str:
        return by_path.get(path) or origin + path

    for path, m in sorted(cur.items(), key=lambda kv: -(kv[1].get("sessions") or 0)):
        s, rate = m.get("sessions") or 0, m.get("engagement_rate")
        if s < GA_MIN:
            continue
        url = url_for(path)
        facts = f"{int(s):,} organic sessions, engagement rate {_pct(rate)} (site organic average {_pct(site_rate)})"
        if rate is not None and site_rate is not None and rate < 0.75 * site_rate:
            items.append(_item("analytics", f"Organic visitors engage less on {path}", url, "medium",
                               "Visitors from Google engage noticeably less here than on the rest of the site. That is a reason to look closer, "
                               "not proof the content is poor: a contact page answered at a glance or a tapped phone number also shows as low "
                               "engagement. Compare the first screen with the searches the page is shown for.",
                               [f"{src}: {facts}."], ["Open the page report and compare the first screen with the top Search Console queries.",
                                                       "Check page speed on mobile (PageSpeed) and that the main call to action is visible without scrolling.",
                                                       "Re-check engagement 28 days after any change."], "medium", category="weak_engagement",
                               page_report_url=url))
        ke = m.get("key_events")
        real_keys = [k for k in (keys_known or []) if k not in ga4.AUTO_EVENTS]
        if real_keys and ke == 0 and s >= 50 and not page_report.BLOG_PATH.search(path):
            items.append(_item("analytics", f"Visitors but no key events on {path}", url, "medium",
                               "People arrive from Google but no key event (the conversions marked in GA4) was recorded from sessions starting here.",
                               [f"{src}: {facts}, key events 0.", f"Key events configured in GA4: {', '.join(keys_known)}."],
                               ["Check the page has a clear next step (quote, call, booking) that leads to a tracked key event.",
                                "Confirm in GA4 DebugView that the key event fires from this page.", "Generate a CTA draft in the page report."],
                               "low", category="no_key_events", page_report_url=url))
        if prev is not None:
            p = (prev.get(path) or {}).get("sessions") or 0
            if max(s, p) >= GA_MIN and p and abs(s - p) / p >= 0.3:
                up = s > p
                items.append(_item("analytics", f"{'Growing' if up else 'Declining'} organic landing page: {path}", url, "low" if up else "high",
                                   ("Organic sessions grew: link to it from related pages and keep it up to date." if up else
                                    "Organic sessions fell. Check Search Console for lost queries or positions, and whether the page changed."),
                                   [f"{src}: {int(s):,} organic sessions vs {int(p):,} in the previous {DAYS} days ({(s - p) / p * 100:+.0f}%)."],
                                   (["Add internal links from related pages.", "Refresh facts that may have changed."] if up else
                                    ["Compare its Search Console queries for both periods.", "Check the change log for edits to this page.",
                                     "Check for crawl issues on the URL in the latest audit."]), "low",
                                   category="improving" if up else "declining", page_report_url=url))
    # Shown in Google but rarely clicked; GA4 adds what the people who did click went on to do.
    by_page: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for r in rows:
        if r["page"]:
            t = by_page[ga4.normalise_path(r["page"])]
            t[0] += r["clicks"]
            t[1] += r["impressions"]
    for path, (clicks, imps) in sorted(by_page.items(), key=lambda kv: -kv[1][1])[:40]:
        if imps < 200 or clicks / imps >= 0.01:
            continue
        g = cur.get(path) or {}
        url = url_for(path)
        ev = [f"Google Search Console, {gsc_period[0]} to {gsc_period[1]}: {imps:,.0f} impressions, {clicks:,.0f} clicks "
              f"(CTR {clicks / imps * 100:.2f}%)."]
        if g.get("sessions"):
            ev.append(f"{src}: {int(g['sessions']):,} organic sessions, engagement rate {_pct(g.get('engagement_rate'))}.")
        items.append(_item("analytics", f"Shown in Google but rarely clicked: {path}", url, "medium",
                           "Google shows this page often but few people click. The title and description are what searchers see; make them "
                           "match the searches it appears for. Impressions are not search volume.",
                           ev, ["Open the page report to see the exact queries and draft a new title and meta description."], "low",
                           category="low_ctr", page_report_url=url))
    total = sum((m.get("sessions") or 0) for m in cur.values())
    prev_total = sum((m.get("sessions") or 0) for m in prev.values()) if prev is not None else None
    return {"available": True, "items": items, "source": tr["source"], "period": {"start": tr["start"], "end": tr["end"]},
            "organic_sessions": total, "previous_organic_sessions": prev_total, "site_engagement_rate": site_rate,
            "key_events_configured": keys_known,
            "note": "GA4 measures what visitors did after arriving; Search Console measures what happened in Google before the click. "
                    "Engagement rates are prompts to investigate, never proof of poor content."}


# ----------------------------------------------------------------------------- the plan
def serp_actions(db: Session, site: Site) -> dict:
    """Suggestions the user sent here from a SERP analysis (Action Center items with source 'serp'). Kept separate from audit and Search Console data."""
    recs = db.scalars(select(Recommendation).where(Recommendation.site_id == site.id, Recommendation.source == "serp", Recommendation.status.in_(OPEN))
                      .order_by(Recommendation.priority.desc(), Recommendation.id)).all()
    return {"items": [{"id": r.id, "title": r.title, "url": r.url, "priority": r.severity, "status": r.status, "why": r.why, "change": r.fix,
                       "keyword": (r.related_keywords or [None])[0], "source": r.evidence_source} for r in recs[:40]],
            "note": "Added by you from SERP analyses. Based on search-provider results (not verified Google rankings); review each before applying."}


def ai_actions(db: Session, site: Site) -> dict:
    """Open recommendations written by the configured AI model (AI Recommendations), with provider, model and the AI's reasoning."""
    recs = db.scalars(select(Recommendation).where(Recommendation.site_id == site.id, Recommendation.source == "ai", Recommendation.status.in_(OPEN))
                      .order_by(Recommendation.priority.desc(), Recommendation.id)).all()
    out = []
    for r in recs[:40]:
        d = r.details or {}
        a = d.get("ai") or {}
        out.append({"id": r.id, "title": r.title, "url": d.get("assigned_page") or r.url, "priority": r.severity, "status": r.status,
                    "problem": r.problem, "change": r.fix, "element": a.get("element"), "priority_reason": ((d.get("prioritisation") or {}).get("reason")
                                                                                                           or a.get("priority_reason")),
                    "keyword": (a.get("keywords") or {}).get("primary"), "provider": d.get("provider"), "model": d.get("model"),
                    "generated_at": d.get("generated_at")})
    return {"items": out, "note": "Written by the configured AI model from your crawl, Search Console, keyword research, competitor and Business "
                                  "Profile evidence. Review each one before applying; expected impact is the AI's estimate."}


def build(db: Session, site: Site) -> dict:
    crawl = latest_crawl(db, site.id)
    notes: list[str] = []
    pages: dict[str, Page] = {}
    tmpl: set[str] = set()
    timgs: set[str] = set()
    if crawl is None:
        notes.append("No completed crawl: technical findings, page contents and internal links are not available. Run a crawl.")
    else:
        pages = {norm_url(p.url): p for p in db.scalars(select(Page).where(Page.crawl_id == crawl.id, Page.is_html.is_(True)))}
        tmpl, timgs = page_report.template_headings(db, crawl), page_report.template_images(db, crawl)
    lo, hi, rows = gsc_rows(db, site.id)
    if hi is None:
        notes.append("No Search Console data: query opportunities, page performance and demand are not available. Connect Search Console and sync.")
    tech, broken = technical(db, site, crawl)
    kw_recs = db.scalars(select(Recommendation).where(Recommendation.site_id == site.id, Recommendation.rule_id.like("kw:%"),
                                                      Recommendation.status.in_(OPEN))).all()
    audit_by_url: dict[str, list[Recommendation]] = defaultdict(list)
    for r in db.scalars(select(Recommendation).where(Recommendation.site_id == site.id, Recommendation.source == "audit", Recommendation.status.in_(OPEN))):
        audit_by_url[norm_url(r.url)].append(r)
    qmap = query_map(rows, pages) if rows else []
    period = (lo.isoformat(), hi.isoformat()) if hi else ("", "")
    existing = existing_pages(db, site, crawl, pages, rows, kw_recs, audit_by_url, tmpl, timgs, period) if crawl else []
    own = gap_report.load_pages(db, crawl, with_text=True) if crawl else []
    try:
        gaps = gap_report.report(db, site) if crawl else {"available": False}
    except Exception as exc:  # noqa: BLE001 - a competitor problem must not hide the rest of the plan; it is reported, not swallowed
        gaps = {"available": False, "reason": f"Competitor comparison failed: {exc}"}
    if not gaps.get("available"):
        notes.append(gaps.get("reason") or "No crawled competitor: competitor analysis is not available.")
    demand = Counter()
    for r in rows:
        demand[r["query"]] += r["impressions"]
    from . import market as market_service
    from . import site_profile
    prof = site_profile.current(db, site.id)
    places = tuple(market_service.resolve(db, site, profile=prof.profile if prof else None)["places"])
    new = new_pages(site, own, kw_recs, gaps, demand, places)
    comp = competitors(gaps, own)
    links = internal_linking(db, site, crawl, pages, rows, broken)
    conv = conversion(db, crawl, pages, existing, tmpl, timgs)
    content = [q for q in qmap if q["position"] and 3.5 < q["position"] <= 30 and q["impressions"] >= 10][:25]
    commercial = [q for q in content if q["intent"] in COMMERCIAL]
    ga = analytics(db, site, pages, rows, period)
    from . import growth_strategy  # Stage 3: clusters, page plans, content briefs, link plan, prioritised roadmap, baseline tracking
    strat = growth_strategy.build(db, site, crawl=crawl, pages=pages, rows=rows, period=period, qmap=qmap, tech=tech, existing=existing, new=new,
                                  links=links, own=own, comp=comp, tmpl=tmpl, timgs=timgs, ga=ga)
    road = strat["roadmap"]
    if not ga["available"]:
        notes.append("Google Analytics 4: " + ga["reason"] + " Engagement and conversions are not part of this plan.")
    open_recs = db.scalar(select(func.count()).select_from(Recommendation).where(Recommendation.site_id == site.id, Recommendation.status.in_(OPEN))) or 0
    open_changes = db.scalar(select(func.count()).select_from(OptChange).where(OptChange.site_id == site.id,
                                                                            OptChange.status.in_(("suggested", "under_review", "approved")))) or 0
    critical = sum(1 for t in tech if t["priority"] == "high" and t.get("finding_type") == "confirmed")
    real_new = [n for n in new if n["classification"] not in ("existing_page_improvement", "not_relevant")]
    all_items = tech + existing + new + ga["items"]
    health = site_health.summary(crawl) if crawl else None
    cards = {"health_score": health["score"] if health else None, "critical_issues": critical,
             "high_priority_opportunities": sum(1 for i in all_items if i["priority"] == "high"), "existing_pages_to_improve": len(existing),
             "new_page_opportunities": len(real_new), "commercial_keyword_opportunities": len(commercial) if hi else None, "pending_actions": open_recs + open_changes,
             "organic_sessions": ga.get("organic_sessions") if ga["available"] else None,
             "topic_clusters": len(strat["clusters"]), "content_opportunities": len(strat["content"]), "technical_tasks": len(tech),
             "quick_wins": len(road["quick_wins"])}
    summary = [
        (f"{health['label']} {cards['health_score']}/100 from the latest crawl." if cards["health_score"] is not None
         else f"{health['label']}: not available (too few pages could be checked)." if health else "Health score: not available (no crawl)."),
        f"{critical} high-priority technical issue type(s) confirmed by the crawler; fix these first (days 1-30)." if crawl else "",
        f"{len(existing)} existing page(s) are shown in Google for searches they could answer better: the fastest content wins (days 31-60)." if existing else "",
        f"{len(commercial)} search(es) with buying intent rank on page 2-3 (position 4-30)." if commercial else "",
        f"{len(real_new)} new page idea(s) passed the duplicate check against your existing pages; confirm you offer each service before writing." if real_new else "",
        f"{len([b for b in broken if b['internal']])} confirmed broken internal link(s)." if broken else "",
        (f"Google Analytics 4: {int(ga['organic_sessions']):,} organic sessions from {ga['period']['start']} to {ga['period']['end']}"
         + (f" ({(ga['organic_sessions'] - ga['previous_organic_sessions']) / ga['previous_organic_sessions'] * 100:+.0f}% vs the previous {DAYS} days)"
            if ga.get("previous_organic_sessions") else "") + f"; {len(ga['items'])} page finding(s) based on visitor behaviour.") if ga["available"] else "",
        "No rankings, traffic or leads are promised: these are the changes the data supports.",
    ]
    notes += ["Search volume is not shown (no free official source); Search Console impressions are the demand signal. Impressions are not search volume.",
              "Cluster totals add up several queries; exact-query figures are shown separately in each page report."]
    return {
        "generated_for": {"site_id": site.id, "crawl_id": crawl.id if crawl else None, "search_console": {"start": lo.isoformat(), "end": hi.isoformat()} if hi else None},
        "cards": cards, "health": health, "executive_summary": [s for s in summary if s],
        "sections": {
            "technical": {"items": tech, "broken_links": broken},
            "search_console": {"queries": qmap, "cannibalised": [q for q in qmap if q["cannibalised"]][:15],
                               "note": "Exact query-page rows from Search Console for the period above. Impressions are not search volume and do not guarantee clicks."},
            "existing_pages": {"items": existing},
            "new_pages": {"items": new},
            "content": {"queries": content, "note": "Searches already showing your pages on positions 4-30: improving the ranking page is usually faster than a new page."},
            "competitors": {"items": comp, "competitors": gaps.get("competitors") or [],
                            "note": "Competitor pages are research only: never copy their text. A topic they cover is not proof that you offer it."},
            "internal_linking": {**links, "plan": strat["link_plan"]["links"], "orphans": strat["link_plan"]["orphans"]},
            "clusters": {"items": strat["clusters"], "note": "Topics built from your keyword research (or Search Console queries when there is none). "
                         "An existing page is reused as the pillar wherever one fits; a new page is proposed only where none does."},
            "content_strategy": {"items": strat["content"], "note": "New content only where no existing page fits the search intent. Each has a brief "
                                 "for a human writer; nothing is written or published automatically."},
            "ctr": {"items": strat["ctr"], "note": "Page-one searches clicked far less than is typical for their position (generic click-through curve)."},
            "competitor_strategy": strat["competitor_strategy"],
            "trends": strat["trends"],
            "analytics": ga,
            "conversion": {"items": conv, "note": "No invented reviews, prices, guarantees or results: add only what is true."},
            "roadmap": road,
            "tracking": {**tracking(db, site.id), "baseline": strat["tracking"]},
            "serp": serp_actions(db, site), "ai_recommendations": ai_actions(db, site),
        },
        "data_notes": notes + strat["overview"]["limits"],
        "strategy": {"overview": strat["overview"], "stage2": strat["stage2"], "market": strat["market"],
                     "safety": "Planning only: nothing here changes your website, its metadata or any approval status."},
    }
