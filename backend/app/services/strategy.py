"""Growth Plan: one view that combines every measured signal the platform has (audit, Search Console, search intent, competitors)
into prioritised actions, plus an optional AI-written plan built only from that evidence.

Nothing here predicts rankings, traffic or revenue. "Estimated extra clicks" come from Search Console's own numbers and a generic
click-through curve and are labelled as estimates. Google Trends has no free official API and is not used."""
from __future__ import annotations

import json
from collections import Counter

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..integrations import gsc
from ..keywords.research import classify_intent
from ..models import Recommendation, Site
from . import agent
from . import competitors as comp

COMMERCIAL = ("commercial", "transactional")


def _intent(q: str) -> str:
    return classify_intent(q)["intent"]


def gather(db: Session, site: Site) -> dict:
    crawl = comp.latest_crawl(db, site.id)
    gaps: list[str] = []
    ev: dict = {"site": {"name": site.name, "url": site.url, "score": crawl.score if crawl else None,
                         "issues_by_severity": (crawl.stats or {}).get("issues_by_severity", {}) if crawl else {}}}
    if crawl is None:
        gaps.append("No completed crawl yet: run a crawl for technical findings and competitor comparison.")
    if crawl is not None and not db.scalar(select(func.count()).select_from(Recommendation).where(Recommendation.site_id == site.id)):
        agent.sync_recommendations(db, site.id, crawl)  # first use after an older crawl: build the recommendations now
    top = db.scalars(select(Recommendation).where(Recommendation.site_id == site.id, Recommendation.source == "audit",
                                                  Recommendation.status.in_(("pending", "planned", "in_progress")))
                     .order_by(Recommendation.priority.desc(), Recommendation.id).limit(40)).all()
    seen, technical = set(), []
    for r in top:  # one line per issue type so the plan is not 40 copies of the same fix
        if r.rule_id in seen:
            continue
        seen.add(r.rule_id)
        n = db.scalar(select(func.count()).select_from(Recommendation).where(
            Recommendation.site_id == site.id, Recommendation.source == "audit", Recommendation.rule_id == r.rule_id,
            Recommendation.status.in_(("pending", "planned", "in_progress"))))
        technical.append({"issue": r.title, "severity": r.severity, "priority": r.priority, "pages_affected": n, "example_url": r.url, "fix": r.fix})
        if len(technical) >= 8:
            break
    ev["technical"] = technical
    ins = gsc.insights(db, site.id, 28)
    if not ins.get("has_data"):
        gaps.append("No Search Console data: connect Search Console and sync (or import a CSV) to get query opportunities and declines.")
        ev["search_console"] = None
    else:
        opp = [{"query": o["key"], "position": round(o["position"], 1), "impressions": o["impressions"], "clicks": o["clicks"], "type": o["type"],
                "estimated_extra_clicks": o["estimated_extra_clicks"], "intent": _intent(o["key"])} for o in ins["opportunities"][:15]]
        newq = [{"query": q["key"], "impressions": q["impressions"], "intent": _intent(q["key"])} for q in ins.get("new_queries", [])[:10]]
        ev["search_console"] = {"opportunities": opp, "new_queries": newq,
                                "declining_queries": [{"query": d["key"], "clicks": d["clicks"], "previous_clicks": d["previous_clicks"]} for d in ins.get("declining_queries", [])[:8]],
                                "cannibalisation": [{"query": c["query"], "impressions": c["impressions"], "pages": [p["page"] for p in c["pages"][:3]]}
                                                    for c in ins.get("cannibalisation", [])[:5]],
                                "intent_mix": dict(Counter(o["intent"] for o in opp + newq))}
        if not ins.get("dated"):
            gaps.append("Search Console data has too little date range to detect declines (needs about 2x the window).")
    cmp = comp.compare(db, site)
    ev["competitors"] = []
    for c in cmp["competitors"]:
        p = c.get("profile")
        if not p:
            continue
        ko = p.get("keyword_overlap") or {}
        ev["competitors"].append({"name": c["name"], "url": c["url"], "score": p.get("score"), "avg_word_count": p.get("avg_word_count"),
                                  "topics_you_lack": [g["term"] for g in ko.get("gaps", [])[:15]],
                                  "pages_to_learn_from": [{"title": o["title"], "topics": o["topics_you_lack"]} for o in (p.get("content_opportunities") or [])[:5]]})
    if not ev["competitors"]:
        gaps.append("No crawled competitors: add competitors under Competitor Analysis and crawl them for content-gap suggestions.")
    ci = db.scalars(select(Recommendation).where(Recommendation.site_id == site.id, Recommendation.rule_id.like("ci:%"),
                                                 Recommendation.status.in_(("pending", "planned", "in_progress")))
                    .order_by(Recommendation.priority.desc(), Recommendation.id).limit(8)).all()
    ev["competitor_intelligence"] = [{"title": r.title, "service": ((r.details or {}).get("competitor_intel") or {}).get("service"),
                                      "keyword": ((r.details or {}).get("competitor_intel") or {}).get("keyword"),
                                      "observed_difference": ((r.details or {}).get("competitor_intel") or {}).get("difference"),
                                      "action": r.fix} for r in ci]
    gaps.append("Google Trends and search volume are not included (no free official API); use Search Console impressions as the demand signal.")
    ev["data_gaps"] = gaps
    return ev


def actions(ev: dict) -> list[dict]:
    """Rule-based, evidence-linked actions: usable with no AI provider at all."""
    out: list[dict] = []
    for t in ev["technical"][:5]:
        out.append({"area": "Technical", "priority": t["priority"], "effort": "see fix", "action": f"{t['issue']} on {t['pages_affected']} page(s): {t['fix']}",
                    "evidence": f"Audit finding, severity {t['severity']}, e.g. {t['example_url']}"})
    sc = ev.get("search_console")
    if sc:
        for o in sc["opportunities"][:6]:
            how = ("Rewrite the title and meta description to earn more clicks" if o["type"] == "low CTR for position"
                   else "Strengthen the ranking page: expand content for this topic, add internal links with this query as anchor text, improve title and H1")
            out.append({"area": "Search opportunity", "priority": 60 + min(30, o["estimated_extra_clicks"] // 5), "effort": "low-medium",
                        "action": f"“{o['query']}” ({o['intent']} intent): {how}.",
                        "evidence": f"Position {o['position']}, {o['impressions']} impressions, {o['clicks']} clicks in 28 days; about +{o['estimated_extra_clicks']} clicks is an estimate, not a forecast"})
        for d in sc["declining_queries"][:3]:
            out.append({"area": "Recovery", "priority": 70, "effort": "medium", "action": f"Investigate the drop for “{d['query']}”: check the ranking page for changes, lost links, or a competitor now outranking it.",
                        "evidence": f"Clicks {d['previous_clicks']} → {d['clicks']} versus the previous period"})
        for c in sc["cannibalisation"][:2]:
            out.append({"area": "Cannibalisation", "priority": 55, "effort": "medium", "action": f"Several pages compete for “{c['query']}”: pick one main page, merge or differentiate the others, and link to the main one.",
                        "evidence": f"{c['impressions']} impressions split across {', '.join(c['pages'])}"})
        mix = sc["intent_mix"]
        if sum(mix.get(i, 0) for i in COMMERCIAL):
            out.append({"area": "Leads and clients", "priority": 65, "effort": "low-medium",
                        "action": "Queries with buying intent are already showing up: make sure the pages that rank for them have a clear offer, proof (reviews, case studies), pricing or quote information and a visible contact call-to-action.",
                        "evidence": f"Intent mix of top queries: {mix}"})
    for c in ev["competitors"][:3]:
        if c["topics_you_lack"]:
            out.append({"area": "Content gap", "priority": 58, "effort": "medium-high",
                        "action": f"Create or expand content on topics {c['name']} covers and you do not: {', '.join(c['topics_you_lack'][:6])}. Match each topic to its search intent before writing.",
                        "evidence": f"Terms found in {c['name']}'s page titles and headings but not yours (measured topical overlap, not ranking keywords)"})
    out.sort(key=lambda a: -a["priority"])
    return out


def prompt(site: Site, ev: dict, acts: list[dict]) -> str:
    return ("TASK: Write a practical growth plan for this website owner whose goal is to rank better and win more clients. Use ONLY the evidence in DATA. "
            "Structure: (1) the 3 most important themes; (2) a 30/60/90-day order of work; (3) specific pages/content to create or improve, each with the search intent it "
            "should satisfy; (4) ways to turn visitors into enquiries (calls to action, trust signals), based on the intent mix; (5) what to measure and re-check, "
            "including re-crawling to verify fixes. Mention which evidence is missing (see data_gaps) and what to connect to improve the plan. Do not promise or predict "
            "rankings, traffic or revenue; estimates in DATA are rough and must be described as such.\n\nDATA (JSON):\n"
            + json.dumps({"evidence": ev, "rule_based_actions": acts[:15]}, ensure_ascii=False, default=str)[:24000])
