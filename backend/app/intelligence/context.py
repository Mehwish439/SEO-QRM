"""Project context for reasoning and for AI prompts: one project only, built once per request.

Joins what the platform already stores for the project — verified Business Profile facts, Search Console rows, the latest
keyword research mapping, active competitors and the recommendation history (statuses, notes, verification) — and states
for every source whether it was AVAILABLE, NO_DATA, NOT_CHECKED, UNAVAILABLE or STALE. Nothing from another project is read.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Crawl, GscRow, Job, Page, Recommendation, Site

AVAILABLE, UNAVAILABLE, NOT_CHECKED, NO_DATA, STALE, ESTIMATED = "AVAILABLE", "UNAVAILABLE", "NOT_CHECKED", "NO_DATA", "STALE", "ESTIMATED"
GSC_DAYS = 90
GSC_STALE_DAYS = 10
TEMPLATE_SHARE = 0.6  # an issue on at least 60% of the crawled pages (and 5+ pages) is a theme/template problem


def source(name: str, state: str, detail: str, updated: str | None = None) -> dict:
    return {"source": name, "state": state, "detail": detail, "updated": updated}


class ProjectContext:
    """Everything the reasoning needs about one project. Cheap to build: a handful of aggregate queries."""

    def __init__(self, db: Session, site: Site):
        from ..services import site_profile, site_scope

        self.site = site
        self.home_path = site_scope.path_prefix(site.url)
        prof = site_profile.current(db, site.id)
        self.profile = prof.profile if prof is not None else None
        self.profile_date = prof.created_at.date().isoformat() if prof is not None else None
        lists = _profile_lists(self.profile)
        self.services, self.locations, self.audience = lists["services"], lists["locations"], lists["audience"]
        self.assumed_services = lists["assumed_services"]
        self.crawl = db.scalar(select(Crawl).where(Crawl.site_id == site.id, Crawl.competitor_id.is_(None), Crawl.status == "completed")
                               .order_by(Crawl.id.desc()))
        self._load_gsc(db)
        self._load_keywords(db)
        self._load_history(db)
        self._load_rule_spread(db)

    # ------------------------------------------------------------------ loaders
    def _load_gsc(self, db: Session) -> None:
        lo, hi = db.execute(select(func.min(GscRow.day), func.max(GscRow.day)).where(GscRow.site_id == self.site.id)).one()
        self.gsc_range = (lo, hi)
        self.gsc_pages: dict[str, dict] = {}
        self.gsc_queries: dict[str, list[dict]] = defaultdict(list)
        if hi is None:
            return
        start = hi - timedelta(days=GSC_DAYS - 1)
        q = (select(GscRow.page, GscRow.query, func.sum(GscRow.clicks), func.sum(GscRow.impressions),
                    func.sum(GscRow.position * GscRow.impressions) / func.nullif(func.sum(GscRow.impressions), 0))
             .where(GscRow.site_id == self.site.id, GscRow.dataset == "query_page", GscRow.day >= start, GscRow.page.isnot(None))
             .group_by(GscRow.page, GscRow.query))
        for page, query, c, i, p in db.execute(q):
            key = _norm(page)
            agg = self.gsc_pages.setdefault(key, {"clicks": 0.0, "impressions": 0.0, "queries": 0})
            agg["clicks"] += c or 0
            agg["impressions"] += i or 0
            agg["queries"] += 1
            self.gsc_queries[key].append({"query": query, "clicks": round(c or 0), "impressions": round(i or 0), "position": round(p, 1) if p else None})
        for key in self.gsc_queries:
            self.gsc_queries[key].sort(key=lambda r: -r["impressions"])
        self.gsc_period = f"{start.isoformat()} to {hi.isoformat()}"
        self.gsc_stale = (date.today() - hi) > timedelta(days=GSC_STALE_DAYS)

    def _load_keywords(self, db: Session) -> None:
        self.kw_job = db.scalar(select(Job).where(Job.site_id == self.site.id, Job.kind == "keyword_research", Job.status == "completed",
                                                  Job.created_at >= self.site.created_at).order_by(Job.id.desc()))
        self.kw_by_page: dict[str, list[dict]] = defaultdict(list)
        res = self.kw_job.result if self.kw_job is not None and isinstance(self.kw_job.result, dict) else {}
        for r in res.get("keywords") or []:
            if not isinstance(r, dict) or r.get("off_topic"):
                continue
            page = (r.get("mapping") or {}).get("page") or r.get("target_url")
            if page:
                self.kw_by_page[_norm(page)].append({"keyword": r.get("keyword"), "intent": r.get("intent_label") or r.get("intent"),
                                                     "service": r.get("service_match"), "impressions": (r.get("gsc") or {}).get("impressions")})
        self.competitors = [c.get("domain") for c in res.get("competitors") or [] if isinstance(c, dict)][:10]

    def _load_history(self, db: Session) -> None:
        rows = db.execute(select(Recommendation.rule_id, Recommendation.status, Recommendation.notes, Recommendation.url)
                          .where(Recommendation.site_id == self.site.id)).all()
        self.rejected_by_rule: dict[str, list[dict]] = defaultdict(list)
        self.done_by_rule: Counter = Counter()
        for rule, status, notes, url in rows:
            if status == "rejected":
                self.rejected_by_rule[rule].append({"url": url, "note": (notes or "").strip()[:200]})
            elif status in ("applied", "verified"):
                self.done_by_rule[rule] += 1

    def _load_rule_spread(self, db: Session) -> None:
        self.pages_crawled = 0
        self.rule_pages: Counter = Counter()
        if self.crawl is None:
            return
        from ..models import Issue

        self.pages_crawled = db.scalar(select(func.count()).select_from(Page).where(Page.crawl_id == self.crawl.id, Page.is_html.is_(True),
                                                                                    Page.status_code == 200)) or 0
        for rule, n in db.execute(select(Issue.rule_id, func.count(func.distinct(Issue.url))).where(Issue.crawl_id == self.crawl.id).group_by(Issue.rule_id)):
            self.rule_pages[rule] = n

    # ------------------------------------------------------------------ queries
    def is_template_issue(self, rule_id: str) -> bool:
        n = self.rule_pages.get(rule_id, 0)
        return self.pages_crawled >= 5 and n >= 5 and n / self.pages_crawled >= TEMPLATE_SHARE

    def commercial_hint(self, url: str) -> str | None:
        """Measured evidence that searchers use this page commercially: a mapped commercial keyword or a commercial query."""
        for k in self.keywords_for(url, 10):
            if str(k.get("intent") or "").lower().startswith(("commercial", "transactional", "local commercial")):
                return f"keyword research maps the commercial search “{k['keyword']}” to it"
        for q in self.queries_for(url, 10):
            if any(w in (q["query"] or "").lower().split() for w in ("near", "services", "service", "clinic", "center", "centre", "company",
                                                                      "agency", "cost", "price", "prices", "treatment", "consultant", "hire")):
                return f"Search Console shows the commercial query “{q['query']}” for it"
        return None

    def gsc_for(self, url: str) -> dict | None:
        return self.gsc_pages.get(_norm(url))

    def queries_for(self, url: str, n: int = 5) -> list[dict]:
        return self.gsc_queries.get(_norm(url), [])[:n]

    def keywords_for(self, url: str, n: int = 5) -> list[dict]:
        return self.kw_by_page.get(_norm(url), [])[:n]

    def sources(self, url: str | None = None, *, uses_page: bool = True) -> list[dict]:
        """Which sources informed an analysis of ``url``, and in which state. Never claims a source that supplied nothing."""
        out = []
        if self.crawl is not None:
            out.append(source("Website crawl", AVAILABLE, f"Crawl #{self.crawl.id}", self.crawl.finished_at.date().isoformat() if self.crawl.finished_at else None))
        else:
            out.append(source("Website crawl", UNAVAILABLE, "No completed crawl"))
        if self.profile is None:
            out.append(source("Business Profile", UNAVAILABLE, "Not built yet: services and locations cannot be verified"))
        elif not self.services:
            out.append(source("Business Profile", NO_DATA, f"Built on {self.profile_date}, but it has no verified services", self.profile_date))
        else:
            out.append(source("Business Profile", AVAILABLE, f"{len(self.services)} verified service(s), {len(self.locations)} location(s)", self.profile_date))
        hi = self.gsc_range[1]
        if not self.site.gsc_property and hi is None:
            out.append(source("Search Console", UNAVAILABLE, "No Search Console property selected for this project"))
        elif hi is None:
            out.append(source("Search Console", NO_DATA, "Property selected but no data synced"))
        elif url is not None and self.gsc_for(url) is None:
            out.append(source("Search Console", NO_DATA, f"No impressions recorded for this URL in {self.gsc_period} (or only anonymised queries)", hi.isoformat()))
        else:
            out.append(source("Search Console", STALE if self.gsc_stale else AVAILABLE,
                              f"{self.gsc_period}" + (" (sync again: data is old)" if self.gsc_stale else ""), hi.isoformat()))
        if self.kw_job is None:
            out.append(source("Keyword research", NOT_CHECKED, "No keyword research run for this project yet"))
        elif url is not None and not self.keywords_for(url):
            out.append(source("Keyword research", NO_DATA, f"Run #{self.kw_job.id} mapped no keyword to this URL", self.kw_job.created_at.date().isoformat()))
        else:
            out.append(source("Keyword research", AVAILABLE, f"Run #{self.kw_job.id}", self.kw_job.created_at.date().isoformat()))
        out.append(source("SERP / competitors", NOT_CHECKED, "Not used for this finding (run a SERP analysis for the page's keyword)"))
        out.append(source("Recommendation history", AVAILABLE, "Statuses, notes and verification results of this project"))
        return out

    def prompt_block(self, url: str | None = None) -> dict[str, Any]:
        """Compact, project-only context for an AI prompt: verified facts kept apart from assumptions, no other project's data."""
        block: dict[str, Any] = {
            "business": {"verified_services": self.services[:12] or "Not available (no verified services in the Business Profile)",
                         "verified_locations": self.locations[:8] or "Not available", "audience": self.audience[:5] or "Not available",
                         "unverified_assumptions": self.assumed_services[:8], "rule": "Never present an unverified assumption as a fact."},
            "website": {"url": self.site.url, "pages_crawled": self.pages_crawled},
            "sources": [{k: s[k] for k in ("source", "state", "detail")} for s in self.sources(url)],
        }
        if url:
            block["search_console_queries_for_page"] = self.queries_for(url) or "No data for this URL"
            block["keywords_mapped_to_page"] = self.keywords_for(url) or "No data for this URL"
        return block


def _norm(url: str | None) -> str:
    return (url or "").split("#")[0].rstrip("/").lower()


def _profile_lists(profile: dict | None) -> dict:
    from ..api.keyword_agent import _profile_lists as lists  # the single definition of "verified facts by use"

    return lists(profile)


def for_site(db: Session, site: Site, cache: dict | None = None) -> ProjectContext:
    if cache is not None and site.id in cache:
        return cache[site.id]
    ctx = ProjectContext(db, site)
    if cache is not None:
        cache[site.id] = ctx
    return ctx


def dumps(block: dict) -> str:
    return json.dumps(block, ensure_ascii=False, default=str)
