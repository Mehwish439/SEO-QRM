"""AI SEO Strategy Engine, step 3: review, approval, progress, history and measurement of saved strategies.

Workflow: new -> under review -> approved -> in progress -> completed, with rejected and needs reassessment at the decision points.
Every status change, edit (field, before, after), note and outcome is appended to the strategy's history; history is never rewritten.
Nothing here publishes, applies or executes a change: the user performs the work and records it.

Measurement is observational. When implementation starts, the Search Console figures of the affected pages and keywords and the Site
Health score are recorded as the baseline; after completion the same figures are compared over equally long periods. A change after
completion can coincide with the work without being caused by it (seasonality, Google updates, other site changes), and the result says so.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Crawl, GscRow, SeoStrategy, SeoStrategyEvent, utcnow
from ..optimization.opportunities import norm_url
from . import strategy_engine as engine

STATUSES = {"new": "New", "under_review": "Under review", "approved": "Approved", "in_progress": "In progress", "completed": "Completed",
            "rejected": "Rejected", "needs_reassessment": "Needs reassessment"}
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "new": ("under_review", "approved", "rejected"),
    "under_review": ("approved", "rejected", "new"),
    "approved": ("in_progress", "under_review", "rejected"),
    "in_progress": ("completed", "needs_reassessment", "approved"),
    "completed": ("needs_reassessment",),
    "rejected": ("under_review",),
    "needs_reassessment": ("under_review", "approved", "in_progress", "rejected"),
}
EDITABLE = ("title", "objective", "problem", "actions", "dependencies", "success_criteria", "impact_direction", "difficulty", "urls", "keywords")
LOCKED = ("completed", "rejected")  # reopen first (needs reassessment / under review) to edit
OUTCOMES = {"successful": "Successful", "unsuccessful": "Unsuccessful", "needs_reassessment": "Needs reassessment"}
MEASURE_DAYS = 28


class StrategyError(ValueError):
    """A request the workflow does not allow; the message says why."""


# ----------------------------------------------------------------------------- serialisation
def event_out(e: SeoStrategyEvent) -> dict:
    return {"id": e.id, "kind": e.kind, "from_status": e.from_status, "to_status": e.to_status, "changes": e.changes or {}, "note": e.note,
            "user_id": e.user_id, "created_at": e.created_at.isoformat(timespec="seconds")}


def out(s: SeoStrategy, events: list[SeoStrategyEvent] | None = None) -> dict:
    d = {k: getattr(s, k) for k in ("id", "site_id", "title", "category", "objective", "problem", "evidence", "urls", "keywords", "actions", "dependencies",
                                     "success_criteria", "impact_direction", "difficulty", "priority", "priority_score", "priority_detail", "ai_priority",
                                     "ai_priority_reason", "opportunity_ids", "status", "outcome", "notes", "edited", "ai_provider", "ai_model",
                                     "prompt_version", "baseline", "job_id", "details")}
    d.update({"category_label": engine.CATEGORIES.get(s.category, s.category), "status_label": STATUSES.get(s.status, s.status),
              "allowed_transitions": list(TRANSITIONS.get(s.status, ())), "editable": s.status not in LOCKED,
              "created_at": s.created_at.isoformat(timespec="seconds"), "updated_at": s.updated_at.isoformat(timespec="seconds") if s.updated_at else None,
              "started_at": s.started_at.isoformat(timespec="seconds") if s.started_at else None,
              "completed_at": s.completed_at.isoformat(timespec="seconds") if s.completed_at else None,
              "origin": "AI-generated, edited by a person" if s.edited else "AI-generated"})
    if events is not None:
        d["history"] = [event_out(e) for e in events]
    return d


def events_of(db: Session, strategy_id: int) -> list[SeoStrategyEvent]:
    return list(db.scalars(select(SeoStrategyEvent).where(SeoStrategyEvent.strategy_id == strategy_id).order_by(SeoStrategyEvent.id)))


def _event(db: Session, s: SeoStrategy, user_id: int | None, kind: str, note: str = "", changes: dict | None = None,
           from_status: str | None = None, to_status: str | None = None) -> None:
    db.add(SeoStrategyEvent(strategy_id=s.id, site_id=s.site_id, user_id=user_id, kind=kind, note=(note or "").strip()[:4000], changes=changes or {},
                            from_status=from_status, to_status=to_status))


# ----------------------------------------------------------------------------- list and dashboard
def listing(db: Session, site_id: int, *, status: str | None = None, category: str | None = None, priority: str | None = None, q: str | None = None,
            date_from: date | None = None, date_to: date | None = None) -> dict:
    cond = [SeoStrategy.site_id == site_id]
    if status:
        cond.append(SeoStrategy.status.in_(status.split(",")))
    if category:
        cond.append(SeoStrategy.category.in_(category.split(",")))
    if priority:
        cond.append(SeoStrategy.priority.in_(priority.split(",")))
    if date_from:
        cond.append(SeoStrategy.created_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        cond.append(SeoStrategy.created_at < datetime.combine(date_to + timedelta(days=1), datetime.min.time()))
    rows = list(db.scalars(select(SeoStrategy).where(*cond).order_by(SeoStrategy.priority_score.desc(), SeoStrategy.id.desc())))
    if q:
        low = q.lower()
        rows = [s for s in rows if low in s.title.lower() or low in s.problem.lower() or any(low in u.lower() for u in s.urls or [])
                or any(low in k for k in s.keywords or [])]
    counts = dict(db.execute(select(SeoStrategy.status, func.count()).where(SeoStrategy.site_id == site_id).group_by(SeoStrategy.status)).all())
    cats = dict(db.execute(select(SeoStrategy.category, func.count()).where(SeoStrategy.site_id == site_id).group_by(SeoStrategy.category)).all())
    return {"items": [out(s) for s in rows], "total": len(rows),
            "counts": {"all": sum(counts.values()), "by_status": {k: counts.get(k, 0) for k in STATUSES},
                       "awaiting_approval": counts.get("new", 0) + counts.get("under_review", 0), "in_progress": counts.get("in_progress", 0),
                       "completed": counts.get("completed", 0), "high_priority_open": db.scalar(select(func.count()).select_from(SeoStrategy).where(
                           SeoStrategy.site_id == site_id, SeoStrategy.priority == "high", SeoStrategy.status.in_(engine.OPEN_STRATEGY))) or 0},
            "categories": [{"id": c, "label": engine.CATEGORIES.get(c, c), "count": n} for c, n in sorted(cats.items())],
            "statuses": [{"id": k, "label": v} for k, v in STATUSES.items()]}


def next_actions(db: Session, site_id: int, opportunities: list[dict], coverage: dict[str, list[int]], n: int = 5) -> list[dict]:
    """What to do next, in this order: strategies in progress, approved strategies to start, strategies awaiting review, then the
    highest-scoring opportunities no strategy covers yet."""
    out_: list[dict] = []
    order = (("in_progress", "Continue"), ("approved", "Start"), ("needs_reassessment", "Reassess"), ("under_review", "Review"), ("new", "Review"))
    for status, verb in order:
        for s in db.scalars(select(SeoStrategy).where(SeoStrategy.site_id == site_id, SeoStrategy.status == status)
                            .order_by(SeoStrategy.priority_score.desc(), SeoStrategy.id).limit(n)):
            out_.append({"type": "strategy", "id": s.id, "action": verb, "title": s.title, "priority": s.priority, "status": s.status})
            if len(out_) >= n:
                return out_
    for o in opportunities:
        if o["id"] not in coverage and o["priority"] in ("high", "medium"):
            out_.append({"type": "opportunity", "id": o["id"], "action": "Generate a strategy", "title": o["title"], "priority": o["priority"],
                         "category": o["category"]})
            if len(out_) >= n:
                break
    return out_


# ----------------------------------------------------------------------------- workflow
def change_status(db: Session, s: SeoStrategy, to: str, user_id: int, note: str = "") -> SeoStrategy:
    if to not in STATUSES:
        raise StrategyError(f"Unknown status '{to}'.")
    if to not in TRANSITIONS.get(s.status, ()):
        allowed = ", ".join(STATUSES[t] for t in TRANSITIONS.get(s.status, ())) or "none"
        raise StrategyError(f"A strategy that is {STATUSES[s.status].lower()} cannot move to {STATUSES[to].lower()}. Allowed: {allowed}.")
    if to == "rejected" and not (note or "").strip():
        raise StrategyError("Give a reason for rejecting the strategy: it is kept in the history.")
    before = s.status
    changes: dict[str, Any] = {}
    if to == "in_progress" and s.started_at is None:
        s.started_at = utcnow()
        s.baseline = baseline(db, s, s.started_at)
        changes["baseline_recorded"] = True
    if to == "completed":
        s.completed_at = utcnow()
    s.status = to
    _event(db, s, user_id, "status", note, changes, before, to)
    db.flush()
    return s


def edit(db: Session, s: SeoStrategy, fields: dict[str, Any], user_id: int, note: str = "") -> SeoStrategy:
    if s.status in LOCKED:
        raise StrategyError(f"A {STATUSES[s.status].lower()} strategy cannot be edited. Reopen it first (it keeps its history).")
    changes = {}
    for k, v in fields.items():
        if k not in EDITABLE or v is None:
            continue
        if k in ("actions", "dependencies", "success_criteria", "urls", "keywords"):
            v = [str(x).strip()[:2048 if k == "urls" else 600] for x in v if str(x).strip()][:20]
            if k in ("actions", "success_criteria") and not v:
                raise StrategyError(f"A strategy needs at least one entry in {k.replace('_', ' ')}.")
        elif k == "difficulty":
            if v not in ("low", "medium", "high"):
                raise StrategyError("Difficulty must be low, medium or high.")
        else:
            v = str(v).strip()[:200 if k == "title" else 4000]
            if not v and k in ("title", "objective", "problem"):
                raise StrategyError(f"{k.title()} cannot be empty.")
        if getattr(s, k) != v:
            changes[k] = {"before": getattr(s, k), "after": v}
            setattr(s, k, v)
    if "priority" in fields and fields["priority"]:
        p = fields["priority"]
        if p not in ("high", "medium", "low"):
            raise StrategyError("Priority must be high, medium or low.")
        reason = str(fields.get("priority_reason") or "").strip()
        if p != s.priority:
            if not reason:
                raise StrategyError("Give a reason when you change the priority: QRM's score and your reason are both kept.")
            changes["priority"] = {"before": s.priority, "after": p}
            s.priority_detail = {**(s.priority_detail or {}), "override": {"priority": p, "reason": reason[:1000], "user_id": user_id,
                                                                             "at": utcnow().isoformat(timespec="seconds")}}
            s.priority = p
    if not changes:
        return s
    s.edited = True
    _event(db, s, user_id, "edit", note, changes)
    db.flush()
    return s


def add_note(db: Session, s: SeoStrategy, note: str, user_id: int) -> SeoStrategy:
    note = (note or "").strip()
    if not note:
        raise StrategyError("The note is empty.")
    stamp = utcnow().strftime("%Y-%m-%d %H:%M")
    s.notes = (s.notes + "\n" if s.notes else "") + f"[{stamp}] {note[:4000]}"
    _event(db, s, user_id, "note", note)
    db.flush()
    return s


def record_outcome(db: Session, s: SeoStrategy, outcome: str, note: str, user_id: int) -> SeoStrategy:
    if outcome not in OUTCOMES:
        raise StrategyError("Outcome must be successful, unsuccessful or needs_reassessment.")
    if s.status not in ("completed", "needs_reassessment"):
        raise StrategyError("Record an outcome after the strategy is completed.")
    before = s.outcome
    s.outcome = outcome
    _event(db, s, user_id, "outcome", note, {"outcome": {"before": before, "after": outcome}})
    if outcome == "needs_reassessment" and s.status == "completed":
        change_status(db, s, "needs_reassessment", user_id, note or "Outcome: needs reassessment.")
    db.flush()
    return s


# ----------------------------------------------------------------------------- measurement
def _gsc_window(db: Session, site_id: int, ds: str, urls: set[str], keywords: set[str], lo: date, hi: date) -> dict:
    pages = engine.page_totals(db, site_id, lo, hi, ds)
    per_url = {u: pages.get(u) for u in urls}
    have = [p for p in per_url.values() if p]
    tot_c, tot_i = sum(p["clicks"] for p in have), sum(p["impressions"] for p in have)
    pw = sum((p["position"] or 0) * p["impressions"] for p in have if p["position"])
    kw: dict = {"available": bool(keywords)}
    if keywords:
        rows = db.execute(select(GscRow.query, func.sum(GscRow.clicks), func.sum(GscRow.impressions), func.sum(GscRow.position * GscRow.impressions))
                          .where(GscRow.site_id == site_id, GscRow.dataset == "query_page", GscRow.day.between(lo, hi), func.lower(GscRow.query).in_(keywords))
                          .group_by(GscRow.query)).all()
        ki = sum(i or 0 for _q, _c, i, _p in rows)
        kw.update({"keywords_with_impressions": len({q.lower() for q, _c, i, _p in rows if i}), "keywords_tracked": len(keywords),
                   "clicks": round(sum(c or 0 for _q, c, _i, _p in rows)), "impressions": round(ki),
                   "position": round(sum(p or 0 for *_x, p in rows) / ki, 1) if ki else None})
    return {"start": lo.isoformat(), "end": hi.isoformat(), "days": (hi - lo).days + 1,
            "totals": {"clicks": tot_c, "impressions": tot_i, "ctr": round(tot_c / tot_i, 4) if tot_i else None,
                       "position": round(pw / tot_i, 1) if tot_i and pw else None},
            "per_url": {(p or {}).get("url") or u: ({k: p[k] for k in ("clicks", "impressions", "position")} | {"ctr": round(p["clicks"] / p["impressions"], 4) if p["impressions"] else None}) if p else None
                        for u, p in per_url.items()},
            "keywords": kw}


def _health_at(db: Session, site_id: int, when: datetime, after: bool) -> dict | None:
    from ..audit import site_health
    cond = [Crawl.site_id == site_id, Crawl.competitor_id.is_(None), Crawl.status == "completed", Crawl.finished_at.isnot(None)]
    q = select(Crawl).where(*cond, Crawl.finished_at >= when).order_by(Crawl.finished_at.desc()) if after \
        else select(Crawl).where(*cond, Crawl.finished_at <= when).order_by(Crawl.finished_at.desc())
    c = db.scalars(q.limit(1)).first()
    if c is None:
        return None
    h = site_health.summary(c) or {}
    return {"crawl_id": c.id, "date": c.finished_at.isoformat(timespec="seconds"), "score": h.get("score")}


def baseline(db: Session, s: SeoStrategy, at: datetime) -> dict:
    """Measured state when implementation starts: Search Console for the 28 days before (affected pages and keywords) and the Site
    Health score of the latest crawl. Missing sources are named."""
    out_: dict[str, Any] = {"recorded_at": at.isoformat(timespec="seconds"), "health": _health_at(db, s.site_id, at, after=False)}
    ds = engine.page_dataset(db, s.site_id)
    if not ds:
        out_["search_console"] = None
        out_["search_console_note"] = "No Search Console data: connect and sync it to measure this strategy."
        return out_
    hi = min(at.date() - timedelta(days=1), db.scalar(select(func.max(GscRow.day)).where(GscRow.site_id == s.site_id, GscRow.dataset == ds)))
    lo = hi - timedelta(days=MEASURE_DAYS - 1)
    out_["search_console"] = _gsc_window(db, s.site_id, ds, {norm_url(u) for u in s.urls or []}, {k.lower() for k in s.keywords or []}, lo, hi)
    out_["dataset"] = ds
    return out_


def _delta(a, b) -> dict:
    if a is None or b is None:
        return {"before": a, "after": b, "change": None, "change_pct": None}
    return {"before": a, "after": b, "change": round(b - a, 4), "change_pct": round((b - a) / a * 100, 1) if a else None}


def measure(db: Session, s: SeoStrategy) -> dict:
    """Before/after comparison over equally long periods. Status: not_started, waiting (completed, no data after it yet), collecting
    (fewer than 28 days after completion), measured, or not_available (no Search Console data)."""
    note = ("Observational comparison: the change happened after the work, which does not prove the work caused it. Seasonality, Google "
            "updates and other changes to the site also move these numbers.")
    if s.started_at is None:
        return {"status": "not_started", "note": "Measurement starts when the strategy moves to In progress (the baseline is recorded then)."}
    base = s.baseline or {}
    res: dict[str, Any] = {"note": note, "baseline": base, "outcome": s.outcome, "urls": s.urls, "keywords": s.keywords}
    if s.completed_at is None:
        return {**res, "status": "in_progress", "message": "Baseline recorded. The comparison starts after the strategy is completed."}
    after_health = _health_at(db, s.site_id, s.completed_at, after=True)
    res["health"] = {"before": base.get("health"), "after": after_health,
                     "change": _delta((base.get("health") or {}).get("score"), (after_health or {}).get("score")),
                     "note": None if after_health else "No crawl after completion: run a crawl to compare the Site Health score."}
    ds = base.get("dataset") or engine.page_dataset(db, s.site_id)
    if not ds:
        return {**res, "status": "not_available", "message": "No Search Console data: clicks, impressions, CTR and position cannot be compared."}
    max_day = db.scalar(select(func.max(GscRow.day)).where(GscRow.site_id == s.site_id, GscRow.dataset == ds))
    start_after = s.completed_at.date() + timedelta(days=1)
    days = min(MEASURE_DAYS, (max_day - start_after).days + 1) if max_day else 0
    if days <= 0:
        return {**res, "status": "waiting", "message": f"Search Console has no data after completion yet (latest day {max_day}). Check again after "
                                                        f"{start_after + timedelta(days=MEASURE_DAYS + 3)}."}
    urls, kws = {norm_url(u) for u in s.urls or []}, {k.lower() for k in s.keywords or []}
    before_hi = s.started_at.date() - timedelta(days=1)
    before = _gsc_window(db, s.site_id, ds, urls, kws, before_hi - timedelta(days=days - 1), before_hi)  # same length as the after period
    after = _gsc_window(db, s.site_id, ds, urls, kws, start_after, start_after + timedelta(days=days - 1))
    comp = {k: _delta(before["totals"][k], after["totals"][k]) for k in ("clicks", "impressions", "ctr", "position")}
    kwc = {k: _delta(before["keywords"].get(k), after["keywords"].get(k)) for k in ("clicks", "impressions", "position", "keywords_with_impressions")} if kws else None
    per_url = [{"url": u, "before": before["per_url"].get(u), "after": after["per_url"].get(u)} for u in sorted(set(before["per_url"]) | set(after["per_url"]))]
    return {**res, "status": "measured" if days >= MEASURE_DAYS else "collecting", "days_after": days,
            "message": None if days >= MEASURE_DAYS else f"{days} of {MEASURE_DAYS} days after completion are available; both periods use {days} days. "
                                                         f"The full comparison is available from {start_after + timedelta(days=MEASURE_DAYS + 2)}.",
            "dataset": ds, "before_period": {"start": before["start"], "end": before["end"]}, "after_period": {"start": after["start"], "end": after["end"]},
            "totals": comp, "keywords_visibility": kwc, "per_url": per_url,
            "position_note": "A lower position number is better (1 is the top result)."}
