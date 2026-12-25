"""The services competitor discovery searches for: detected on the project's own website, then reviewed by the user.

Detection is rule-based on the latest crawl (``service_detect.from_crawl``; read only, nothing is re-crawled and no AI invents a
service). The user's review is stored per project: services they removed, renamed or added, and whether they confirmed the list.
The Business Profile is not needed for any of this.
"""
from __future__ import annotations

import re

from sqlalchemy.orm import Session

from ..models import Setting, Site, utcnow
from . import service_detect

MAX_ADDED = 20


def _key(site: Site) -> str:
    created = site.created_at.isoformat() if site.created_at else "unknown"  # per project: a re-created project never inherits a review
    return f"competitor_services:{site.id}:{created}"


def _name(v) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:80]


def review(db: Session, site: Site) -> dict:
    row = db.get(Setting, _key(site))
    v = dict(row.value) if row and isinstance(row.value, dict) else {}
    return {"removed": list(v.get("removed") or []), "renamed": dict(v.get("renamed") or {}), "added": list(v.get("added") or []),
            "confirmed": bool(v.get("confirmed")), "saved_at": v.get("saved_at")}


def save(db: Session, site: Site, removed: list[str] | None, renamed: dict[str, str] | None, added: list[str] | None, confirmed: bool) -> dict:
    """Replace the project's service review. Names are matched by their normalised wording."""
    rem = list(dict.fromkeys(service_detect.normalized(_name(r)) for r in removed or [] if _name(r)))
    ren = {service_detect.normalized(_name(k)): _name(v) for k, v in (renamed or {}).items() if _name(k) and _name(v)}
    add = []
    for a in added or []:
        n = _name(a)
        if n and len(n.split()) <= 6 and service_detect.normalized(n) not in {service_detect.normalized(x) for x in add}:
            add.append(n)
    if len(add) > MAX_ADDED:
        raise ValueError(f"At most {MAX_ADDED} services can be added.")
    value = {"removed": rem, "renamed": ren, "added": add, "confirmed": bool(confirmed), "saved_at": utcnow().isoformat(timespec="seconds")}
    row = db.get(Setting, _key(site))
    if row is None:
        db.add(Setting(key=_key(site), value=value))
    else:
        row.value = value
    db.flush()
    return value


def apply(detected: list[dict], rv: dict) -> list[dict]:
    """Detected services with the user's review applied: removed ones dropped, renamed ones relabelled (the detected wording and its
    evidence are kept), added ones appended with ``status: added``. Each service says whether the user confirmed it."""
    removed = set(rv.get("removed") or [])
    renamed = rv.get("renamed") or {}
    out, seen = [], set()
    for d in detected:
        norm = d.get("normalized") or service_detect.normalized(d["name"])
        if norm in removed:
            continue
        item = {"name": d["name"], "normalized": norm, "original": d.get("original") or d["name"], "confidence": d.get("confidence"),
                "source_url": d.get("source_url") or d.get("page"), "evidence": (d.get("evidence") or [])[:3],
                "method": d.get("method") or "rule-based detection from the crawled pages", "sources": d.get("source_labels") or d.get("sources") or [],
                "status": "detected", "confirmed": bool(rv.get("confirmed")), "kind": d.get("kind"), "kind_label": d.get("kind_label")}
        if norm in renamed:
            item.update(name=renamed[norm], normalized=service_detect.normalized(renamed[norm]), status="edited")
        if item["normalized"] in seen:
            continue
        seen.add(item["normalized"])
        out.append(item)
    for a in rv.get("added") or []:
        norm = service_detect.normalized(a)
        if norm not in seen and norm not in removed:
            seen.add(norm)
            out.append({"name": a, "normalized": norm, "original": a, "confidence": None, "source_url": None, "evidence": [],
                        "method": "added by the user", "sources": [], "status": "added", "confirmed": True})
    return out


def effective(db: Session, site: Site) -> dict:
    """{services, review, crawl_id, pages}: what competitor discovery will search for. Read only."""
    det = service_detect.from_crawl(db, site)
    rv = review(db, site)
    services = apply(det["services"], rv)
    return {"services": services, "review": rv, "crawl_id": det["crawl_id"], "pages": det["pages"], "business_model": det.get("business_model"),
            "usable": [s["name"] for s in services if s["status"] == "added" or (s["confidence"] or 0) >= service_detect.PROVISIONAL_CONFIDENCE],
            "min_confidence": service_detect.PROVISIONAL_CONFIDENCE}
