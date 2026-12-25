"""Link prospects and the outreach workflow. QRM never sends a message: 'Contacted' records that a person contacted the site
themselves, and it can only follow an explicit approval."""
from __future__ import annotations

import re
from datetime import date
from urllib.parse import urlsplit

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..crawler.urls import normalize_url, registrable_domain, strip_www
from ..models import Backlink, LinkProspect, LinkProspectEvent, Site
from . import link_discovery

STATUSES = {"discovered": "Discovered", "qualified": "Qualified", "approved": "Approved", "contacted": "Contacted",
            "follow_up": "Follow-up required", "responded": "Response received", "acquired": "Link acquired", "rejected": "Rejected"}
TRANSITIONS = {
    "discovered": ("qualified", "rejected"),
    "qualified": ("approved", "discovered", "rejected"),
    "approved": ("contacted", "qualified", "rejected"),  # contact only after a person approved the prospect
    "contacted": ("follow_up", "responded", "rejected"),
    "follow_up": ("contacted", "responded", "rejected"),
    "responded": ("acquired", "follow_up", "rejected"),
    "acquired": (),
    "rejected": ("discovered",),
}
EDITABLE = ("contact_name", "contact_email", "contact_url", "target_url", "approach", "contacted_at", "follow_up_at", "response_at",
            "response_summary", "priority")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
VERIFICATION = {"search_result": "Search result only", "page_checked": "Page checked by QRM", "link_seen": "Link seen on the page by QRM",
                "unreachable": "Page could not be fetched"}


class OutreachError(ValueError):
    pass


def out(p: LinkProspect, events: list[LinkProspectEvent] | None = None) -> dict:
    d = {k: getattr(p, k) for k in ("id", "site_id", "domain", "source_url", "title", "category", "origin", "evidence", "relevance", "matched_terms",
                                     "target_url", "target_reason", "approach", "competitor_domains", "links_to_site", "verification", "priority",
                                     "priority_score", "priority_detail", "confidence", "effort", "status", "contact_name", "contact_email",
                                     "contact_url", "response_summary", "notes", "backlink_id", "job_id")}
    d.update({"category_label": link_discovery.CATEGORIES.get(p.category, p.category), "status_label": STATUSES.get(p.status, p.status),
              "verification_label": VERIFICATION.get(p.verification, p.verification), "allowed_transitions": list(TRANSITIONS.get(p.status, ())),
              "source": "SearXNG discovered" if p.origin == "searxng" else "Added by a person",
              "record_kind": "Potential competitor link" if p.category == "competitor_gap" else "Discovered opportunity",
              # a gap only when QRM saw the competitor link on the page and your site is not linked there
              "is_gap": p.category == "competitor_gap" and p.verification == "link_seen" and p.links_to_site is not True,
              "contacted_at": p.contacted_at.isoformat() if p.contacted_at else None, "follow_up_at": p.follow_up_at.isoformat() if p.follow_up_at else None,
              "response_at": p.response_at.isoformat() if p.response_at else None,
              "follow_up_due": bool(p.follow_up_at and p.follow_up_at <= date.today() and p.status in ("contacted", "follow_up")),
              "discovered_at": p.discovered_at.isoformat(timespec="seconds"), "last_seen_at": p.last_seen_at.isoformat(timespec="seconds"),
              "updated_at": p.updated_at.isoformat(timespec="seconds") if p.updated_at else None})
    if events is not None:
        d["history"] = [{"id": e.id, "kind": e.kind, "from_status": e.from_status, "to_status": e.to_status, "changes": e.changes, "note": e.note,
                         "user_id": e.user_id, "at": e.created_at.isoformat(timespec="seconds")} for e in events]
    return d


def events_of(db: Session, pid: int) -> list[LinkProspectEvent]:
    return list(db.scalars(select(LinkProspectEvent).where(LinkProspectEvent.prospect_id == pid).order_by(LinkProspectEvent.id)))


def _event(db: Session, p: LinkProspect, user_id: int | None, kind: str, note: str = "", changes: dict | None = None,
           from_status: str | None = None, to_status: str | None = None) -> None:
    db.add(LinkProspectEvent(prospect_id=p.id, site_id=p.site_id, user_id=user_id, kind=kind, note=(note or "").strip()[:4000],
                             changes=changes or {}, from_status=from_status, to_status=to_status))


def listing(db: Session, site_id: int, *, category: str | None = None, status: str | None = None, priority: str | None = None,
            confidence: str | None = None, verification: str | None = None, q: str | None = None, gaps_only: bool = False,
            page: int = 1, per_page: int = 50) -> dict:
    cond = [LinkProspect.site_id == site_id]
    if category:
        cond.append(LinkProspect.category == category)
    if status:
        cond.append(LinkProspect.status == status)
    if priority:
        cond.append(LinkProspect.priority == priority)
    if confidence:
        cond.append(LinkProspect.confidence == confidence)
    if verification:
        cond.append(LinkProspect.verification == verification)
    if gaps_only:
        cond += [LinkProspect.category == "competitor_gap", or_(LinkProspect.links_to_site.is_(None), LinkProspect.links_to_site.is_(False))]
    if q:
        like = f"%{q.strip()}%"
        cond.append(or_(LinkProspect.domain.ilike(like), LinkProspect.title.ilike(like), LinkProspect.source_url.ilike(like)))
    total = db.scalar(select(func.count()).select_from(LinkProspect).where(*cond)) or 0
    rows = db.scalars(select(LinkProspect).where(*cond).order_by(LinkProspect.priority_score.desc(), LinkProspect.id)
                      .offset((page - 1) * per_page).limit(per_page))
    all_site = [LinkProspect.site_id == site_id]
    return {"total": total, "page": page, "per_page": per_page, "items": [out(p) for p in rows],
            "counts": {"status": dict(db.execute(select(LinkProspect.status, func.count()).where(*all_site).group_by(LinkProspect.status)).all()),
                       "category": dict(db.execute(select(LinkProspect.category, func.count()).where(*all_site).group_by(LinkProspect.category)).all()),
                       "priority": dict(db.execute(select(LinkProspect.priority, func.count()).where(*all_site).group_by(LinkProspect.priority)).all())},
            "statuses": STATUSES, "categories": link_discovery.CATEGORIES, "verification": VERIFICATION}


def gaps(db: Session, site_id: int) -> dict:
    every = list(db.scalars(select(LinkProspect).where(LinkProspect.site_id == site_id, LinkProspect.category == "competitor_gap")
                            .order_by(LinkProspect.priority_score.desc())))
    rows = [p for p in every if p.status != "rejected"]  # rejected prospects keep their history but are not shown as gaps
    by: dict[str, dict] = {}
    for p in rows:
        for c in p.competitor_domains or ["(competitor not identified)"]:
            g = by.setdefault(c, {"competitor": c, "link_seen": 0, "mentioned_only": 0, "already_links_to_you": 0, "prospects": []})
            if p.links_to_site:
                g["already_links_to_you"] += 1
            elif p.verification == "link_seen":
                g["link_seen"] += 1
            else:
                g["mentioned_only"] += 1
            g["prospects"].append(out(p))
    return {"competitors": sorted(by.values(), key=lambda g: (-g["link_seen"], g["competitor"])),
            "total": len(rows), "rejected": len(every) - len(rows), "gaps": sum(1 for p in rows if p.verification == "link_seen" and p.links_to_site is not True),
            "note": ("A gap is a site where QRM fetched the page and found a link to a verified competitor, and no link to your website. "
                     "'Mentioned only' sites name a competitor without linking to it: prospects, not gaps. Neither proves the site would link to you.")}


def _date(v) -> date | None:
    if v in (None, ""):
        return None
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError as exc:
        raise OutreachError(f"Not a date: {v}") from exc


def _site_url(site: Site, url: str | None, field: str) -> str | None:
    if not url:
        return None
    u = normalize_url(url, site.url)
    host = strip_www(urlsplit(u or "").hostname or "")
    if not u or registrable_domain(host) != registrable_domain(strip_www(urlsplit(site.url).hostname or "")):
        raise OutreachError(f"The {field} must be a page on this project's website.")
    return u


def change_status(db: Session, site: Site, p: LinkProspect, user_id: int, to: str, note: str = "", **extra) -> LinkProspect:
    if to not in STATUSES:
        raise OutreachError(f"Unknown status: {to}")
    if to not in TRANSITIONS.get(p.status, ()):
        why = " A prospect must be approved by a person before it is marked as contacted." if to == "contacted" else ""
        raise OutreachError(f"Cannot move from {STATUSES[p.status]} to {STATUSES[to]}.{why}")
    if to == "rejected" and not note.strip():
        raise OutreachError("Say why the prospect is rejected.")
    changes = {}
    if to == "contacted":
        p.contacted_at = _date(extra.get("contacted_at")) or date.today()
        changes["contacted_at"] = p.contacted_at.isoformat()
    if to == "follow_up":
        p.follow_up_at = _date(extra.get("follow_up_at"))
        if not p.follow_up_at:
            raise OutreachError("Choose the follow-up date.")
        changes["follow_up_at"] = p.follow_up_at.isoformat()
    if to == "responded":
        p.response_at = _date(extra.get("response_at")) or date.today()
        if extra.get("response_summary"):
            p.response_summary = str(extra["response_summary"])[:4000]
        changes["response_at"] = p.response_at.isoformat()
    old = p.status
    p.status = to
    _event(db, p, user_id, "status", note, changes, old, to)
    db.commit()
    return p


def edit(db: Session, site: Site, p: LinkProspect, user_id: int, data: dict, reason: str = "") -> LinkProspect:
    changes = {}
    for k, v in data.items():
        if k not in EDITABLE:
            continue
        if k == "contact_email" and v:
            v = str(v).strip()
            if not EMAIL.match(v):
                raise OutreachError("That is not a valid email address.")
        if k == "contact_url" and v:
            u = normalize_url(str(v).strip() if "://" in str(v) else "https://" + str(v).strip())
            if not u or urlsplit(u).scheme not in ("http", "https"):
                raise OutreachError("The contact page must be an http(s) URL.")
            v = u
        if k == "target_url":
            v = _site_url(site, v, "target page")
        if k in ("contacted_at", "follow_up_at", "response_at"):
            v = _date(v)
        if k == "priority":
            if v not in ("high", "medium", "low"):
                raise OutreachError("Priority must be high, medium or low.")
            if not reason.strip():
                raise OutreachError("Say why you change QRM's priority.")
            p.priority_detail = {**(p.priority_detail or {}), "override": {"from": p.priority, "to": v, "reason": reason.strip()[:500]}}
        if isinstance(v, str):
            v = v.strip()[:4000] or None
        before = getattr(p, k)
        if before != v:
            changes[k] = {"from": before.isoformat() if isinstance(before, date) else before, "to": v.isoformat() if isinstance(v, date) else v}
            setattr(p, k, v if v is not None or k not in ("approach", "response_summary") else "")
    if changes:
        _event(db, p, user_id, "edit", reason, changes)
        db.commit()
    return p


def add_note(db: Session, p: LinkProspect, user_id: int, note: str) -> LinkProspect:
    if not note.strip():
        raise OutreachError("The note is empty.")
    stamp = date.today().isoformat()
    p.notes = ((p.notes or "") + f"\n[{stamp}] {note.strip()}").strip()[:20000]
    _event(db, p, user_id, "note", note)
    db.commit()
    return p


def record_acquired(db: Session, site: Site, p: LinkProspect, user_id: int, source_url: str, target_url: str | None = None,
                    anchor: str | None = None, note: str = "") -> dict:
    """The person reports the link went live. It is stored as a backlink 'Recorded from outreach', unverified until the
    verification job finds it on the page."""
    if p.status not in ("responded", "acquired") and "acquired" not in TRANSITIONS.get(p.status, ()):
        raise OutreachError("Record an acquired link after the site responded.")
    src = normalize_url(source_url.strip() if "://" in source_url else "https://" + source_url.strip())
    if not src or urlsplit(src).scheme not in ("http", "https"):
        raise OutreachError("The linking page must be an http(s) URL.")
    if registrable_domain(strip_www(urlsplit(src).hostname or "")) == registrable_domain(strip_www(urlsplit(site.url).hostname or "")):
        raise OutreachError("The linking page is on your own website: that is an internal link.")
    tgt = _site_url(site, target_url or p.target_url, "target page")
    existing = db.scalar(select(Backlink).where(Backlink.site_id == site.id, Backlink.source_url == src, Backlink.target_url == tgt))
    if existing is None:
        existing = Backlink(site_id=site.id, source_url=src, source_domain=registrable_domain(strip_www(urlsplit(src).hostname or "")),
                            target_url=tgt, anchor=(anchor or "").strip()[:500] or None, origin="outreach", confidence="medium")
        db.add(existing)
        db.flush()
    p.backlink_id = existing.id
    old = p.status
    if p.status != "acquired":
        p.status = "acquired"
    _event(db, p, user_id, "acquired", note, {"backlink_id": existing.id, "source_url": src, "target_url": tgt}, old, "acquired")
    db.commit()
    return {"prospect": out(p, events_of(db, p.id)), "backlink_id": existing.id,
            "note": "Recorded as a backlink from outreach. Run 'Verify links' so QRM confirms it on the page."}
