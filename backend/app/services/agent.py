"""AI SEO Agent and Action Center: turns audit findings into recommendations and tracks them through to verification.

Findings come from our own crawler (measured). Impact and difficulty are heuristic *estimates*; nothing here predicts rankings or traffic.
Statuses: pending -> in_progress -> applied -> verified (only through a later crawl), or rejected.
"""
from __future__ import annotations

import json
from collections import Counter
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit.rules import RULES
from ..models import Crawl, Issue, Page, Recommendation, utcnow

STATUSES = ("pending", "planned", "in_progress", "applied", "verified", "rejected")
USER_SETTABLE = ("pending", "planned", "in_progress", "applied", "rejected")
# shown as New, Planned, In Progress, Completed (applied; verified once a recrawl confirms it) and Dismissed
STATUS_LABEL = {"pending": "New", "planned": "Planned", "in_progress": "In Progress", "applied": "Completed", "verified": "Completed (verified)",
                "rejected": "Dismissed"}
EDITABLE = ("title", "fix", "priority", "severity")  # the assigned page is kept in details: the URL is part of the row's identity  # "verified" is only ever set by comparing crawls
BASE_PRIORITY = {"critical": 85, "high": 65, "medium": 40, "low": 15}
IMPACT = {"critical": "high", "high": "high", "medium": "medium", "low": "low"}
EASY = {"content", "social", "html", "images", "url"}
HARD = {"availability", "performance", "architecture", "security", "international"}
MAX_PER_SYNC = 5000
PRIORITY_LABEL = {"critical": "Critical", "high": "High", "medium": "Medium", "low": "Low"}
FINDING_FIELDS = ("title", "category", "severity", "priority", "impact", "difficulty", "problem", "why", "fix", "details", "current_situation",
                  "supporting_data", "steps", "expected_benefit", "related_keywords", "related_pages", "confidence", "evidence_source", "ai_suggestion", "ai_provider")


def difficulty_for(category: str, rule_id: str) -> str:
    if rule_id in ("robots_blocks_site", "noindex", "canonical_missing", "sitemap_missing", "robots_missing"):
        return "easy"
    return "easy" if category in EASY else "hard" if category in HARD else "moderate"


def priority_for(severity: str, affected_urls: int) -> int:
    return min(100, BASE_PRIORITY.get(severity, 10) + min(10, affected_urls.bit_length()))


def _problem(rule_title: str, details: dict) -> str:
    bits = [f"{k}: {v}" for k, v in (details or {}).items() if isinstance(v, str | int | float) and str(v)][:4]
    return rule_title + (" (" + "; ".join(bits)[:300] + ")" if bits else "")


def sync_recommendations(db: Session, site_id: int, crawl: Crawl) -> dict[str, int]:
    """Create/refresh recommendations from ``crawl`` and detect fixes and regressions against earlier state."""
    issues = db.execute(select(Issue.rule_id, Issue.url, Issue.details).where(Issue.crawl_id == crawl.id)).all()
    per_rule = Counter(r for r, _u, _d in issues)
    crawled = set(db.scalars(select(Page.url).where(Page.crawl_id == crawl.id)))
    # only audit recommendations: keyword and competitor findings are not re-checked by a crawl
    existing = {(r.rule_id, r.url): r for r in db.scalars(select(Recommendation).where(Recommendation.site_id == site_id, Recommendation.source == "audit"))}
    seen: set[tuple[str, str]] = set()
    out = Counter()
    for rule_id, url, details in issues:
        rule = RULES.get(rule_id)
        if rule is None or (rule_id, url) in seen:
            continue
        seen.add((rule_id, url))
        rec = existing.get((rule_id, url))
        if rec is None:
            if len(existing) + out["created"] >= MAX_PER_SYNC:
                out["skipped_cap"] += 1
                continue
            db.add(Recommendation(site_id=site_id, rule_id=rule_id, url=url[:2048], title=rule.title, severity=rule.severity, category=rule.category,
                                  priority=priority_for(rule.severity, per_rule[rule_id]), impact=IMPACT[rule.severity],
                                  difficulty=difficulty_for(rule.category, rule_id), problem=_problem(rule.title, details), why=rule.description,
                                  fix=rule.fix, details=details or {}, first_seen_crawl_id=crawl.id, last_seen_crawl_id=crawl.id))
            out["created"] += 1
            continue
        rec.last_seen_crawl_id, rec.detected_fixed, rec.details = crawl.id, False, details or {}
        rec.priority = priority_for(rule.severity, per_rule[rule_id])
        if rec.status == "verified":
            rec.status, rec.verification, rec.verified_crawl_id = "pending", "regressed", None
            out["regressed"] += 1
        elif rec.status == "applied" and rec.applied_at and crawl.finished_at and crawl.finished_at > rec.applied_at:
            rec.verification = "still_present"  # re-checked after being applied, the issue is still there
            out["still_present"] += 1
        out["updated"] += 1
    for key, rec in existing.items():
        if key in seen or rec.status in ("rejected", "verified"):
            continue
        if rec.url not in crawled:
            if rec.status == "applied":
                rec.verification = "not_recrawled"
            continue
        rec.detected_fixed = True  # the issue is gone from a crawl that did cover the URL
        out["detected_fixed"] += 1
        if rec.status == "applied":
            if rec.applied_at and crawl.finished_at and crawl.finished_at > rec.applied_at:
                rec.status, rec.verification, rec.verified_crawl_id = "verified", "confirmed_absent", crawl.id
                out["verified"] += 1
            else:
                rec.verification = "awaiting_recrawl"
    db.flush()
    return dict(out)


def set_status(rec: Recommendation, status: str) -> None:
    if status not in USER_SETTABLE:
        raise ValueError("Status can be pending, planned, in_progress, applied or rejected. 'verified' is set automatically by a later crawl.")
    if status == "applied" and rec.status != "applied":
        rec.applied_at, rec.verification = utcnow(), "awaiting_recrawl"
    if status != "applied" and rec.status in ("applied", "verified"):
        rec.applied_at, rec.verification, rec.verified_crawl_id = None, "", None
    rec.status = status


def edit(rec: Recommendation, changes: dict[str, Any], user_id: int) -> None:
    """The user's edits to a recommendation (title, recommended change, priority, assigned page, severity). The previous values are
    kept so the change can be reviewed, and edited fields are not overwritten by later runs."""
    det = dict(rec.details or {})
    before = dict(det.get("before_edit") or {})
    log_ = list(det.get("edit_log") or [])
    edited = set(det.get("edited_fields") or [])
    for k, v in changes.items():
        if k not in EDITABLE or v is None or getattr(rec, k) == v:
            continue
        before.setdefault(k, getattr(rec, k))
        log_.append({"field": k, "from": getattr(rec, k), "to": v, "by": user_id, "at": utcnow().isoformat(timespec="seconds")})
        setattr(rec, k, v)
        edited.add(k)
    page = changes.get("assigned_page")
    if page is not None and page != det.get("assigned_page"):
        log_.append({"field": "assigned_page", "from": det.get("assigned_page"), "to": page or None, "by": user_id, "at": utcnow().isoformat(timespec="seconds")})
        det["assigned_page"] = page or None
    det.update(before_edit=before, edit_log=log_[-30:], edited_fields=sorted(edited))
    rec.details = det


def rec_out(r: Recommendation) -> dict[str, Any]:
    return {"id": r.id, "site_id": r.site_id, "rule_id": r.rule_id, "url": r.url, "title": r.title, "severity": r.severity, "category": r.category,
            "priority": r.priority, "impact": r.impact, "difficulty": r.difficulty, "status": r.status, "problem": r.problem, "why": r.why,
            "fix": r.fix, "ai_suggestion": r.ai_suggestion, "ai_provider": r.ai_provider, "notes": r.notes, "detected_fixed": r.detected_fixed,
            "verification": r.verification, "applied_at": r.applied_at.isoformat() if r.applied_at else None,
            "verified_crawl_id": r.verified_crawl_id, "first_seen_crawl_id": r.first_seen_crawl_id, "last_seen_crawl_id": r.last_seen_crawl_id,
            "updated_at": r.updated_at.isoformat(), "source": r.source or "audit", "priority_label": PRIORITY_LABEL.get(r.severity, r.severity.title()),
            "current_situation": r.current_situation, "supporting_data": r.supporting_data or [], "steps": r.steps or [],
            "expected_benefit": r.expected_benefit, "related_keywords": r.related_keywords or [], "related_pages": r.related_pages or [],
            "confidence": r.confidence, "evidence_source": r.evidence_source or ("Site audit by this platform's crawler" if (r.source or "audit") == "audit" else None),
            "status_label": STATUS_LABEL.get(r.status, r.status), "assigned_page": (r.details or {}).get("assigned_page"),
            "edited_fields": (r.details or {}).get("edited_fields") or [], "before_edit": (r.details or {}).get("before_edit") or {},
            "competitor_intel": (r.details or {}).get("competitor_intel"), "generated_by": generated_by(r),
            "ai_analysis": ai_analysis(r)}


GENERATED_BY = {"ai": "AI", "audit": "Crawler finding (not AI)", "keywords": "Older rule-based suggestion (not AI)",
                "competitors": "Older rule-based suggestion (not AI)", "serp": "SERP analysis suggestion (rule-based, not AI)"}


def generated_by(r: Recommendation) -> str:
    return GENERATED_BY.get(r.source or "audit", "Rule-based (not AI)")


def ai_analysis(r: Recommendation) -> dict | None:
    """The AI engine's full recommendation (only for recommendations it wrote): provider, model, run, element, exact current and
    proposed text, complete content, keywords, internal links, priority reasoning, impact estimate, confidence and validation."""
    d = r.details or {}
    if r.source != "ai" or not isinstance(d.get("ai"), dict):
        return None
    return {**d["ai"], "provider": d.get("provider"), "model": d.get("model"), "run_uid": d.get("run_uid"), "prompt_version": d.get("prompt_version"),
            "generated_at": d.get("generated_at"), "fell_back_from": d.get("fell_back_from"), "prioritisation": d.get("prioritisation")}


def page_context(db: Session, crawl_id: int | None, url: str) -> dict[str, Any]:
    if not crawl_id:
        return {"url": url}
    p = db.scalar(select(Page).where(Page.crawl_id == crawl_id, Page.url == url))
    if p is None:
        return {"url": url}
    text = db.scalar(select(Page.text).where(Page.id == p.id)) or ""
    heads = [f"H{h['level']}: {h['text']}" for h in ((p.data or {}).get("headings") or [])[:30]]
    return {"url": url, "title": p.title, "meta_description": p.meta_description, "h1": p.h1, "word_count": p.word_count, "headings": heads,
            "content_excerpt": text[:3000]}


NO_VAGUE = ("Never write generic advice such as \"improve SEO\", \"optimize content\", \"improve keywords\" or \"fix website performance\": "
            "every point must name the page, the element and the exact change. ")


def search_data(db: Session, site_id: int, url: str) -> dict[str, Any]:
    """Measured search data for one page, from stored Search Console rows only. Sources that are not connected say so."""
    from ..optimization.optimizer import page_queries

    queries = page_queries(db, site_id, url)
    return {"search_console_queries": queries or "Not available (no Search Console data stored for this page)",
            "ga4": "Not available (not connected)"}


def suggestion_prompt(rec: Recommendation, page: dict, search: dict | None = None, intelligence: dict | None = None) -> str:
    data = {"issue": {"rule": rec.title, "severity": rec.severity, "explanation": rec.why, "standard_fix": rec.fix, "details": rec.details},
            "page": page, "search_data": search or {}}
    if intelligence:  # shared intelligence layer: page type, the deterministic analysis, project context and history
        data = {**intelligence, "search_data": search or {}, "page_content": page}
    return ("TASK: Write the concrete, ready-to-use change for this issue on this page. First read page_intelligence and analysis in DATA: "
            "they say what kind of page this is and which action suits it (for example an archive or default sample post needs an "
            "indexability or removal decision, not more text). Follow that action unless DATA clearly contradicts it, and then say why. "
            "Use the verified business facts in project.business only; never present unverified assumptions as facts. "
            "If history shows similar recommendations were rejected, take the notes into account. Answer in exactly these labelled lines:\n"
            "Location: <page URL and the element or tag>\nCurrent version: <exactly what is there now, copied from DATA, or 'Not available'>\n"
            "Suggested version: <the exact replacement text, tag, URL or snippet to paste>\nWhy: <one sentence, based on DATA>\n"
            "Alternatives considered: <one or two other options and why this one is better>\nRisks: <dependencies or risks, or 'None'>\n"
            "Expected benefit: <one sentence>\nHow to confirm: <one sentence>\nConfidence: <High, Medium or Low, and what limits it>\n"
            "Use only facts present in DATA; never invent metrics. Keep titles under 60 characters and descriptions under 155 characters, and state "
            "the character counts. Do not promise ranking or traffic changes. " + NO_VAGUE + "\n\nDATA (JSON):\n" + json.dumps(data, ensure_ascii=False, default=str)[:20000])


def upsert_findings(db: Session, site_id: int, source: str, findings: list[dict]) -> dict[str, int]:
    """Create or refresh keyword / competitor recommendations in the same workflow as audit ones.

    Each finding is keyed by ``rule_id`` + ``url``. The user's status and notes are kept; the facts are refreshed.
    Findings from an earlier run that are no longer produced are left as they are (the user may be working on them)."""
    existing = {(r.rule_id, r.url): r for r in db.scalars(select(Recommendation).where(Recommendation.site_id == site_id, Recommendation.source == source))}
    out = Counter()
    for f in findings:
        key = (f["rule_id"][:60], f["url"][:2048])
        rec = existing.get(key)
        values = {k: f[k] for k in FINDING_FIELDS if k in f}
        values["title"] = values.get("title", "")[:200]
        if rec is None:
            db.add(Recommendation(site_id=site_id, rule_id=key[0], url=key[1], source=source, **values))
            out["created"] += 1
        else:
            edited = set((rec.details or {}).get("edited_fields") or [])  # the user's own edits survive a rerun
            for k, v in values.items():
                if k in edited:
                    continue
                if k == "details":
                    keep = {x: (rec.details or {})[x] for x in ("edited_fields", "before_edit", "edit_log", "assigned_page") if x in (rec.details or {})}
                    v = {**(v or {}), **keep}
                setattr(rec, k, v)
            out["updated"] += 1
    db.flush()
    return dict(out)
