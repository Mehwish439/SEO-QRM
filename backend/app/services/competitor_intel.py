"""Competitor intelligence: per-service competitor analysis, keyword / SERP comparison, gaps and evidence-based recommendations.

Everything here is read from stored evidence and nothing is invented:
- competitors and their per-service relationships come from discovery (each verified on its own website);
- technical, on-page and content figures come from crawls of this project and of each competitor (measured);
- rankings come from dated SERP observations saved by discovery (``SerpReport`` rows with ``result.kind == "observation"``): a
  position is the search provider's sample on that date, never a permanent ranking, and a missing site is "not in the sample";
- Search Console rows (measured) are used when the project has them;
- backlinks for competitors are not available: no reliable source is configured, so no figure is shown.
Every number says where it came from (``data_kind``: measured, serp_observed, ai_inferred, estimated, unavailable).
Recommendations are made only for services verified in the Business Profile; topics competitors cover that are not one of the
project's verified services are listed separately as business expansion opportunities."""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..crawler.urls import registrable_domain
from ..models import Backlink, Competitor, GscRow, Job, SerpReport, Site, utcnow
from . import competitors as comp_service
from . import service_detect, site_profile

latest_crawl = comp_service.latest_crawl

DATA_KINDS = {
    "measured": "Measured from a crawl or Search Console",
    "serp_observed": "Observed in the search provider's sample on the date shown (not a guaranteed Google ranking)",
    "ai_inferred": "Inferred by AI; check it",
    "estimated": "Estimate from rules, not a forecast",
    "unavailable": "Not available from any configured source",
}
SAMPLE_NOTE = "Position in the search provider's sample on the observation date. One observation is not a permanent ranking."
BACKLINKS_UNAVAILABLE = ("Not available: no reliable backlink source is configured for competitor websites. Backlink counts are never "
                         "estimated.")
STALE_DAYS = 30


# ============================================================================ inputs
def verified_services(profile: dict | None) -> list[dict]:
    """The project's verified services (owner-verified, from settings or verified from the website), with their supporting page."""
    out, seen = [], set()
    for sec in ("services", "products"):
        for it in ((profile or {}).get("sections") or {}).get(sec) or []:
            if not isinstance(it, dict) or not site_profile.is_verified(it, sec):
                continue
            k = service_detect.key(it["value"])
            if k in seen:
                continue
            seen.add(k)
            page = (it.get("evidence") or {}).get("page_url") or next((s.get("url") for s in it.get("sources") or [] if s.get("url")), None)
            out.append({"name": it["value"], "category": it.get("category") or it["value"], "page_url": page, "origin": it.get("origin"),
                        "needs_recheck": bool(it.get("needs_recheck"))})
    return out


def detected_only(profile: dict | None) -> list[str]:
    return [it["value"] for sec in ("services", "products") for it in ((profile or {}).get("sections") or {}).get(sec) or []
            if isinstance(it, dict) and site_profile.is_detected(it, sec)]


def match_service(text: str, services: list[dict]) -> dict | None:
    """The verified service a page or keyword is about: every identifying word of the service appears in the text."""
    words = {service_detect.stem(w) for w in re.findall(r"[a-z0-9]+", (text or "").lower())}
    best = None
    for s in services:
        k = service_detect.key(s["name"])
        if k and k <= words and (best is None or len(k) > len(service_detect.key(best["name"]))):
            best = s
    return best


def _pos_of(results: list[dict], domain: str) -> tuple[int | None, str | None]:
    for r in results or []:
        if registrable_domain(urlsplit(r.get("url") or "").hostname or "") == domain:
            return r.get("position"), r.get("url")
    return None, None


# ============================================================================ keyword / SERP comparison
def observations(db: Session, site: Site, days: int = 365) -> dict[str, list[SerpReport]]:
    since = utcnow() - timedelta(days=days)
    by_kw: dict[str, list[SerpReport]] = defaultdict(list)
    for r in db.scalars(select(SerpReport).where(SerpReport.site_id == site.id, SerpReport.collected_at >= since).order_by(SerpReport.collected_at)):
        if (r.result or {}).get("kind") == "observation":
            by_kw[r.keyword.lower()].append(r)
    return by_kw


def gsc_for(db: Session, site: Site, keywords: list[str]) -> dict:
    """Search Console figures (measured) for the observed keywords; ``available`` is False when the project has no Search Console data."""
    has = db.scalar(select(func.count()).select_from(GscRow).where(GscRow.site_id == site.id, GscRow.dataset == "query_page"))
    if not has:
        return {"available": False}
    out: dict[str, dict] = {}
    rows = db.execute(select(func.lower(GscRow.query), func.sum(GscRow.impressions), func.sum(GscRow.clicks),
                             func.sum(GscRow.position * GscRow.impressions), func.max(GscRow.day))
                      .where(GscRow.site_id == site.id, GscRow.dataset == "query_page", func.lower(GscRow.query).in_([k.lower() for k in keywords]))
                      .group_by(func.lower(GscRow.query))).all() if keywords else []
    for q, imp, clicks, wpos, last in rows:
        out[q] = {"impressions": imp, "clicks": clicks, "position": round(wpos / imp, 1) if imp and wpos is not None else None,
                  "until": last.isoformat() if last else None}
    return {"available": True, "rows": out}


def serp_comparison(db: Session, site: Site, comps: list[Competitor], services: list[dict]) -> dict:
    own = registrable_domain(urlsplit(site.url).hostname or "")
    obs = observations(db, site)
    gsc = gsc_for(db, site, list(obs))
    rows = []
    for kw, reps in obs.items():
        last, prev = reps[-1], (reps[-2] if len(reps) > 1 else None)
        res = (last.result or {}).get("results") or []
        pres = ((prev.result or {}).get("results") or []) if prev else None
        own_pos, own_url = _pos_of(res, own)
        own_prev = _pos_of(pres, own)[0] if pres is not None else None
        rivals = []
        for c in comps:
            p, u = _pos_of(res, c.domain)
            pp = _pos_of(pres, c.domain)[0] if pres is not None else None
            if p is not None or pp is not None:
                rivals.append({"id": c.id, "name": c.name, "domain": c.domain, "position": p, "url": u,
                               "title": next((r.get("title") for r in res if r.get("url") == u), None), "previous_position": pp})
        svc = (last.result or {}).get("service")
        vsvc = next((s for s in services if svc and service_detect.key(s["name"]) == service_detect.key(svc)), None) or match_service(kw, services)
        g = (gsc.get("rows") or {}).get(kw) if gsc["available"] else None
        state = "shared" if own_pos and any(r["position"] for r in rivals) else "missing" if any(r["position"] for r in rivals) else \
            "yours_only" if own_pos else "neither"
        rows.append({
            "keyword": last.keyword, "service": vsvc["name"] if vsvc else svc, "service_verified": bool(vsvc), "place": (last.result or {}).get("place"),
            "country": last.country, "provider": last.provider, "observed_at": last.collected_at.isoformat() if last.collected_at else None,
            "previous_observed_at": prev.collected_at.isoformat() if prev and prev.collected_at else None, "observations": len(reps),
            "sample_size": len(res), "state": state,
            "you": {"position": own_pos, "url": own_url, "previous_position": own_prev,
                    "change": (own_prev - own_pos) if own_pos and own_prev else None,
                    "label": f"#{own_pos}" if own_pos else f"Not in the top {len(res)} of the sample"},
            "competitors": sorted(rivals, key=lambda r: r["position"] or 99),
            "search_console": ({"data_kind": "measured", **g} if g else {"data_kind": "measured", "impressions": None, "note": "No Search Console rows for this query."})
            if gsc["available"] else {"data_kind": "unavailable", "note": "No Search Console data for this project."},
            "volume": {"data_kind": "unavailable", "value": None, "note": "Search volume is not available from a configured source."},
            "data_kind": "serp_observed",
        })
    rows.sort(key=lambda r: ({"missing": 0, "shared": 1, "yours_only": 2, "neither": 3}[r["state"]], r["keyword"]))
    counts = {k: sum(r["state"] == k for r in rows) for k in ("shared", "missing", "yours_only", "neither")}
    return {"rows": rows, "counts": counts, "note": SAMPLE_NOTE, "search_console_available": gsc["available"]}


# ============================================================================ competitor website analysis
def _site_figures(db: Session, site: Site, competitor: Competitor | None) -> dict:
    crawl = latest_crawl(db, site.id, competitor.id if competitor else None)
    if crawl is None:
        return {"status": "not_crawled", "data_kind": "unavailable",
                "reason": "Not crawled yet: crawl this website to measure its technical, on-page and content SEO." if competitor else "Crawl your website first."}
    p = comp_service.crawl_profile(db, crawl)
    p.pop("_terms", None)
    p.pop("_page_terms", None)
    schema = p.get("schema_types") or {}
    return {"status": "measured", "data_kind": "measured", "crawl_id": crawl.id, "crawled_at": p["crawled_at"],
            "partial": bool(p.get("limit_reached")),
            "technical": {"health_score": p["score"], "urls_crawled": p["urls_crawled"], "indexable_pages": p["indexable_pages"],
                          "issues_by_severity": p["issues_by_severity"], "avg_response_ms": p["avg_response_ms"], "sitemap_urls": p["sitemap_urls"],
                          "avg_depth": p["avg_depth"]},
            "on_page": {"avg_title_length": p["avg_title_length"], "avg_description_length": p["avg_description_length"],
                        "pages_missing_description": p["pages_missing_description"], "avg_h2_per_page": p["avg_h2_per_page"],
                        "avg_images_per_page": p["avg_images_per_page"]},
            "content": {"avg_word_count": p["avg_word_count"], "indexable_pages": p["indexable_pages"], "avg_internal_links_out": p["avg_internal_links_out"]},
            "local": {"local_business_schema": any("business" in t.lower() or t.lower() in ("organization", "localbusiness") for t in schema),
                      "schema_types": sorted(schema)[:15]}}


def analysis(db: Session, site: Site, comps: list[Competitor]) -> dict:
    own = _site_figures(db, site, None)
    own_links = db.scalar(select(func.count()).select_from(Backlink).where(Backlink.site_id == site.id)) or 0
    own["backlinks"] = ({"data_kind": "measured", "rows": own_links, "note": "Backlinks imported or checked for your website."} if own_links
                        else {"data_kind": "unavailable", "rows": None, "note": "No backlink data for your website."})
    out = []
    for c in comps:
        fig = _site_figures(db, site, c)
        ev = (c.details or {}).get("evidence") or {}
        loc = ev.get("location") or {}
        fig["local"] = {**(fig.get("local") or {}), "stated_location": c.location or None, "serves_market": loc.get("match"),
                        "location_source": loc.get("source"), "data_kind": "measured" if loc else "unavailable"}
        fig["backlinks"] = {"data_kind": "unavailable", "rows": None, "note": BACKLINKS_UNAVAILABLE}
        out.append({"id": c.id, "name": c.name, "domain": c.domain, "url": c.url, **fig})
    return {"you": own, "competitors": out}


# ============================================================================ gaps
def _gid(*parts: str) -> str:
    return hashlib.sha1("|".join(p or "" for p in parts).encode()).hexdigest()[:12]


def gaps(db: Session, site: Site, comps: list[Competitor], cmp: dict, services: list[dict], content: dict | None) -> list[dict]:
    """Each gap names the competitor, its page, the keyword or topic, your page, the observed difference and its evidence."""
    by_id = {c.id: c for c in comps}
    out: list[dict] = []
    for row in cmp["rows"]:
        svc = next((s for s in services if s["name"] == row["service"]), None)
        for r in row["competitors"]:
            if not r["position"]:
                continue
            you = row["you"]["position"]
            if you and you <= r["position"]:
                continue
            diff = (f"{r['name']} is #{r['position']} for “{row['keyword']}”; your site is "
                    + (f"#{you}" if you else f"not in the top {row['sample_size']}") + f" (search sample of {row['observed_at'][:10]}).")
            out.append({
                "id": _gid("kw", row["keyword"], r["domain"]), "type": "keyword" if not you else "position", "service": row["service"],
                "service_verified": row["service_verified"], "keyword": row["keyword"], "location": row["place"],
                "competitor": {"id": r["id"], "name": r["name"], "domain": r["domain"]}, "competitor_url": r["url"], "competitor_page": r.get("title"),
                "your_page": row["you"]["url"] or (svc or {}).get("page_url"), "difference": diff,
                "evidence": [f"{row['provider']} search sample, {row['country'].upper()}, observed {row['observed_at'][:10]} ({row['observations']} observation(s))",
                             f"{r['name']} ranking page: {r['url']}"] + ([f"Search Console: {row['search_console'].get('impressions')} impressions, average position "
                                                                       f"{row['search_console'].get('position')}"] if row["search_console"].get("impressions") else []),
                "why": "Customers searching for this service in your market see this competitor and not you.",
                "action": (f"Strengthen {row['you']['url'] or (svc or {}).get('page_url')} for “{row['keyword']}”" if (row["you"]["url"] or (svc or {}).get("page_url"))
                           else f"Create a page for “{row['keyword']}”"),
                "data_kind": "serp_observed", "observed_at": row["observed_at"],
            })
    for kind, items in (("missing_page", (content or {}).get("missing_pages") or []), ("missing_section", (content or {}).get("missing_sections") or [])):
        for it in items:
            tp = it.get("their_page") or {}
            c = by_id.get((it.get("competitor") or {}).get("id"))
            if c is None:
                continue
            topic = f"{tp.get('title') or ''} {tp.get('h1') or ''}"
            svc = match_service(topic, services)
            out.append({
                "id": _gid(kind, tp.get("url") or "", (it.get("your_page") or {}).get("url") or ""), "type": kind, "service": svc["name"] if svc else None,
                "service_verified": bool(svc), "keyword": None, "topic": tp.get("h1") or tp.get("title"), "location": None,
                "competitor": {"id": c.id, "name": c.name, "domain": c.domain}, "competitor_url": tp.get("url"), "competitor_page": tp.get("title"),
                "your_page": (it.get("your_page") or {}).get("url") or (svc or {}).get("page_url"), "difference": it.get("evidence"),
                "missing_headings": it.get("missing_headings") or [], "word_gap": it.get("word_gap"),
                "evidence": [f"Crawl of {c.domain}: {tp.get('url')} ({tp.get('words') or 'unknown'} words)"]
                            + ([f"Your page: {(it.get('your_page') or {}).get('url')}"] if it.get("your_page") else []),
                "why": ("A competitor covers this topic and your website does not." if kind == "missing_page"
                        else "A competitor's page on the same topic answers questions your page leaves out."),
                "action": it.get("action"), "data_kind": "measured", "observed_at": None,
            })
    for it in (content or {}).get("missing_schema") or []:
        out.append({"id": _gid("schema", it["schema_type"]), "type": "missing_schema", "service": None, "service_verified": False, "keyword": None,
                    "topic": f"{it['schema_type']} structured data", "location": None, "competitor": {"id": None, "name": ", ".join(it["competitors"][:3]), "domain": None},
                    "competitor_url": None, "competitor_page": None, "your_page": site.url,
                    "difference": f"{len(it['competitors'])} competitor(s) use {it['schema_type']} structured data on {it['pages']} page(s); your website does not.",
                    "evidence": [f"Crawls of {', '.join(it['competitors'][:5])}"], "why": "Structured data helps search engines understand the business and its pages.",
                    "action": it["action"], "data_kind": "measured", "observed_at": None, "site_wide": True})
    return out


# ============================================================================ recommendations
PRIORITY_SCORE = {"high": 75, "medium": 50, "low": 25}


def _priority(g: list[dict]) -> str:
    best = min((x.get("rank") or 99) for x in g)
    if any(x["type"] == "keyword" for x in g) and (len({x["competitor"]["domain"] for x in g}) >= 2 or best <= 3):
        return "high"
    if any(x["type"] in ("keyword", "position", "missing_page") for x in g):
        return "medium"
    return "low"


def recommendations(gap_list: list[dict], services: list[dict], market_label: str | None) -> tuple[list[dict], list[dict], dict]:
    """Group gaps into recommendations (one per service + keyword or topic), only for verified services. Gaps about topics that are
    not a verified service become business expansion opportunities; site-wide gaps become one recommendation each."""
    groups: dict[tuple, list[dict]] = defaultdict(list)
    expansion: dict[str, dict] = {}
    skipped_unverified = 0
    for g in gap_list:
        if g.get("site_wide"):
            groups[("site", g["id"])].append(g)
        elif g["service_verified"]:
            groups[(g["service"], g.get("keyword") or g.get("topic") or "", g["type"] if g["type"] == "missing_section" else "")].append(g)
        elif g["type"] == "missing_page" and not g.get("keyword"):
            key = " ".join(sorted(service_detect.key(g.get("topic") or ""))) or (g.get("topic") or "")
            e = expansion.setdefault(key, {"id": _gid("exp", key), "topic": g.get("topic"), "competitors": [], "pages": [], "data_kind": "measured",
                                           "note": "A competitor offers or covers this and it is not one of your verified services. Add it to the "
                                                   "Business Profile only if you offer it; no recommendation is made until then."})
            if g["competitor"]["name"] not in e["competitors"]:
                e["competitors"].append(g["competitor"]["name"])
            if g.get("competitor_url") and len(e["pages"]) < 3:
                e["pages"].append(g["competitor_url"])
        else:
            skipped_unverified += 1
    for g in gap_list:
        g["rank"] = next((int(m.group(1)) for m in [re.search(r"#(\d+)", g.get("difference") or "")] if m), None)
    recs = []
    for key, g in groups.items():
        first = g[0]
        comps = list(dict.fromkeys(x["competitor"]["name"] for x in g if x["competitor"]["name"]))
        prio = _priority(g)
        your = next((x["your_page"] for x in g if x.get("your_page")), None)
        kw = first.get("keyword")
        topic = kw or first.get("topic") or ""
        kinds = sorted({x["data_kind"] for x in g})
        heads = list(dict.fromkeys(h for x in g for h in x.get("missing_headings") or []))[:8]
        if first["type"] in ("keyword", "position"):
            title = f"{'Improve' if your else 'Create'} a page for “{kw}”" + (f" ({first['service']})" if first.get("service") else "")
            changes = ([f"Cover what the ranking competitor pages cover: {', '.join(x['competitor_url'] for x in g if x.get('competitor_url'))[:400]}"]
                       + [f"Make the service and the location ({market_label or 'your market'}) explicit in the H1 and opening paragraph."])
            title_meta = f"Include “{kw}” naturally in the title tag and meta description of {your or 'the new page'}."
            effort, difficulty = ("medium", "moderate") if your else ("high", "hard")
            measure = f"Re-run competitor discovery and compare the next search observation for “{kw}”; check Search Console impressions for the query."
        elif first["type"] == "missing_section":
            title = f"Add the missing sections to {your}" if your else f"Cover “{topic}”"
            changes = [f"Add a section: {h}" for h in heads] or [first.get("action") or ""]
            title_meta = "Keep the title and meta description; update them only if the new sections change the page's focus."
            effort, difficulty = "medium", "moderate"
            measure = "Recrawl your website: the gap report should no longer list these sub-topics; then watch the page's Search Console queries."
        elif first["type"] == "missing_page":
            title = f"Create a page about “{topic}”" + (f" ({first['service']})" if first.get("service") else "")
            changes = [first.get("action") or "Create a new page", "Link to it from the service page and the menu."]
            title_meta = f"Write a title and meta description that name “{topic}” and your market."
            effort, difficulty = "high", "moderate"
            measure = "Recrawl both websites: the gap should disappear; then track the new page in Search Console."
        else:
            title = first.get("action") or first.get("topic") or "Close a competitor gap"
            changes = [first.get("action") or ""]
            title_meta = "No title or meta change needed."
            effort, difficulty = "low", "easy"
            measure = "Recrawl your website and confirm the structured data is detected."
        rid = "ci:" + _gid(*[str(k) for k in key])
        recs.append({
            "id": rid, "title": title[:200], "service": first.get("service"), "keyword": kw, "location": first.get("location") or market_label,
            "your_url": your, "competitor": ", ".join(comps[:4]) or None, "competitor_url": next((x["competitor_url"] for x in g if x.get("competitor_url")), None),
            "difference": first.get("difference"), "evidence": list(dict.fromkeys(e for x in g for e in x.get("evidence") or []))[:8],
            "why": first.get("why"), "action": first.get("action"), "content_changes": [c for c in changes if c], "title_meta": title_meta,
            "priority": prio, "impact": {"value": prio, "data_kind": "estimated", "note": "Estimate from the evidence, not a ranking or traffic forecast."},
            "confidence": "high" if len(comps) >= 2 or "measured" in kinds else "medium", "difficulty": difficulty, "effort": effort, "measurement": measure,
            "data_kinds": kinds, "gap_ids": [x["id"] for x in g], "competitors_count": len(comps),
        })
    recs.sort(key=lambda r: (-PRIORITY_SCORE[r["priority"]], -r["competitors_count"], r["title"]))
    meta = {"skipped_unverified_service": skipped_unverified, "verified_services": len(services)}
    return recs, sorted(expansion.values(), key=lambda e: -len(e["competitors"])), meta


def as_findings(recs: list[dict], site: Site) -> list[dict]:
    """Recommendation rows (source "competitors"), keyed by a stable id so a rerun refreshes instead of duplicating."""
    sev = {"high": "high", "medium": "medium", "low": "low"}
    out = []
    for r in recs:
        out.append({
            "rule_id": r["id"], "url": r["your_url"] or site.url, "title": r["title"], "category": "competitors", "severity": sev[r["priority"]],
            "priority": PRIORITY_SCORE[r["priority"]], "impact": r["priority"], "difficulty": r["difficulty"] if r["difficulty"] in ("easy", "moderate", "hard") else "moderate",
            "problem": r["difference"] or r["title"], "why": r["why"] or "", "fix": r["action"] or "", "current_situation": r["difference"],
            "supporting_data": [{"label": "Evidence", "value": e, "source": "competitor intelligence",
                                 "kind": "measured" if "measured" in r["data_kinds"] else "serp_observed"} for e in r["evidence"]],
            "steps": r["content_changes"] + [r["title_meta"], "How to measure: " + r["measurement"]],
            "expected_benefit": r["impact"]["note"], "related_keywords": [r["keyword"]] if r["keyword"] else [],
            "related_pages": [u for u in (r["your_url"], r["competitor_url"]) if u], "confidence": r["confidence"],
            "evidence_source": ", ".join(DATA_KINDS[k] for k in r["data_kinds"]),
            "details": {"competitor_intel": {k: r[k] for k in ("service", "keyword", "location", "your_url", "competitor", "competitor_url", "difference",
                                                                "evidence", "why", "action", "content_changes", "title_meta", "priority", "impact",
                                                                "confidence", "difficulty", "effort", "measurement", "data_kinds", "gap_ids")}},
        })
    return out


# ============================================================================ freshness and the report
def freshness(db: Session, site: Site, cmp: dict, ana: dict) -> dict:
    jobs = db.scalars(select(Job).where(Job.site_id == site.id, Job.kind.in_(("competitor_discovery", "keyword_research"))).order_by(Job.id.desc()).limit(20)).all()
    last = jobs[0] if jobs else None
    ok = next((j for j in jobs if j.status == "completed" and ((j.result or {}).get("competitor_discovery") or {}).get("status") == "ran"), None)
    obs_dates = [r["observed_at"] for r in cmp["rows"] if r["observed_at"]]
    newest = max(obs_dates) if obs_dates else None
    failed = []
    if last is not None and last is not ok:
        cd = (last.result or {}).get("competitor_discovery") or {}
        failed.append({"check": "competitor discovery", "status": cd.get("status") or last.status, "error": cd.get("error") or (last.result or {}).get("error"),
                       "at": last.created_at.isoformat()})
    not_crawled = [c["name"] for c in ana["competitors"] if c["status"] == "not_crawled"]
    if not_crawled:
        failed.append({"check": "competitor crawls", "status": "missing", "error": f"Not crawled: {', '.join(not_crawled[:6])}", "at": None})
    stale = bool(newest) and newest < (utcnow() - timedelta(days=STALE_DAYS)).isoformat()
    return {"last_attempt": last.created_at.isoformat() if last else None, "last_attempt_status": last.status if last else None,
            "last_success": ok.created_at.isoformat() if ok else None, "newest_observation": newest, "stale": stale, "stale_after_days": STALE_DAYS,
            "failed_checks": failed, "partial": bool(failed) or any(c.get("partial") for c in ana["competitors"])}


def report(db: Session, site: Site, include_content: bool = True) -> dict:
    from . import gap_report, market

    row = site_profile.current(db, site.id)
    profile = row.profile if row else None
    services = verified_services(profile)
    every = db.scalars(select(Competitor).where(Competitor.site_id == site.id).order_by(Competitor.id)).all()
    comps = [c for c in every if comp_service.is_active(c)]
    mk = market.resolve(db, site, profile=profile)
    label = mk.get("label")
    cmp = serp_comparison(db, site, comps, services)
    ana = analysis(db, site, comps)
    content = gap_report.report(db, site) if include_content else None
    gap_list = gaps(db, site, comps, cmp, services, content if (content or {}).get("available") else None)
    recs, expansion, meta = recommendations(gap_list, services, label)
    from .settings_store import get_setting
    serp_provider = (get_setting(db, "serp") or {}).get("provider", "none")
    profiles = []
    for c in every:
        rf = comp_service.review_fields(c)
        profiles.append({"id": c.id, "name": c.name, "domain": c.domain, "url": c.url, "location": c.location, "source": c.source or "manual",
                         "status": rf["status"], "active": rf["active"], "classification": rf["classification"], "by_service": rf["by_service"],
                         "history": rf["history"], "why": (c.details or {}).get("why"), "verified_at": c.verified_at.isoformat() if c.verified_at else None,
                         "created_at": c.created_at.isoformat() if c.created_at else None})
    return {
        "site": {"id": site.id, "name": site.name, "url": site.url}, "market": label,
        "services": services, "detected_not_verified": detected_only(profile),
        "competitors": profiles, "analysis": ana, "comparison": cmp, "gaps": gap_list, "recommendations": recs, "expansion": expansion,
        "meta": meta, "content_gaps": {"available": bool((content or {}).get("available")), "reason": (content or {}).get("reason")},
        "sources": {"search": {"provider": serp_provider, "available": serp_provider != "none"},
                    "search_console": {"available": cmp["search_console_available"]},
                    "crawls": {"you": ana["you"]["status"] == "measured", "competitors_crawled": sum(c["status"] == "measured" for c in ana["competitors"])},
                    "backlinks": {"available": False, "note": BACKLINKS_UNAVAILABLE}},
        "freshness": freshness(db, site, cmp, ana), "data_kinds": DATA_KINDS,
    }
