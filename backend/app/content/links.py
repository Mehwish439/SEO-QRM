"""Stage 4 internal linking intelligence: which pages of the same project should link to a page or a new draft, and with what anchor.

Reused: ``optimization.optimizer.suggest_internal_links`` (exact source paragraph and anchor for an existing target page, saved as
``internal_link`` changes that go through the approval and WordPress publishing workflow) and the crawl's link graph. New here:
topic relevance between two pages of the project, suggestions for a draft that is not on the website yet, and a hard rule that a
suggestion never points to a page outside the project or to a page that shares no topic with the source.

Nothing is inserted: suggestions are returned for review; an approved link becomes an ``internal_link`` change.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Link, Site
from ..text import content_tokens, stem

CONTACT = re.compile(r"\b(contact|get[- ]in[- ]touch|quote|book|consult\w*|enquir\w*|inquir\w*)\b", re.I)
GENERIC = {stem(w) for w in ("page", "home", "service", "services", "about", "us", "our", "blog", "news", "website", "contact", "best", "top",
                             "guide", "info", "information", "company", "business")}
MIN_SCORE = 0.34


def _stems(text: str | None) -> set[str]:
    return {stem(t) for t in content_tokens(text or "")}


def _path_words(url: str) -> str:
    return re.sub(r"[/_\-.]+", " ", urlsplit(url).path)


def page_topic(p: dict) -> set[str]:
    return _stems(" ".join([p.get("title") or "", p.get("h1") or "", " ".join((p.get("h2") or [])[:6]), _path_words(p.get("url") or "")]))


def relevance(topic: set[str], p: dict) -> tuple[float, list[str]]:
    """(score, shared words): the share of the topic's meaningful words the page is about. Generic words never count."""
    want = topic - GENERIC
    shared = sorted(want & page_topic(p))
    return (len(shared) / len(want) if want else 0.0), shared


def _norm(u: str | None) -> str:
    s = urlsplit((u or "").strip())
    return f"{(s.hostname or '').lower().removeprefix('www.')}{s.path.rstrip('/') or '/'}"


def related_pages(pages: list[dict], text: str, *, exclude: str | None = None, limit: int = 5, min_score: float = MIN_SCORE) -> list[dict]:
    """Project pages about the same topic as ``text`` (a keyword, a heading list or a draft), best first."""
    topic = _stems(text)
    out = []
    for p in pages:
        if exclude and _norm(p["url"]) == _norm(exclude):
            continue
        score, shared = relevance(topic, p)
        if score >= min_score and shared:
            out.append({"url": p["url"], "title": p.get("title"), "score": round(score, 2), "shared": shared})
    return sorted(out, key=lambda x: (-x["score"], x["url"]))[:limit]


def contact_page(pages: list[dict]) -> dict | None:
    return next((p for p in pages if CONTACT.search(_path_words(p["url"])) or CONTACT.search(p.get("title") or "")), None)


def _anchor(p: dict, shared: list[str], keyword: str | None = None) -> str:
    label = (p.get("h1") or p.get("title") or "").split("|")[0].split(" - ")[0].strip()
    return label[:70] if label else (keyword or " ".join(shared))[:70]


def existing_links(db: Session, crawl_id: int) -> set[tuple[str, str]]:
    return {(_norm(s), _norm(t)) for s, t in db.execute(select(Link.source_url, Link.target_url).where(Link.crawl_id == crawl_id, Link.is_internal.is_(True)))}


def for_draft(ev: dict, *, title: str, keyword: str | None, draft_url: str, links_out: list[dict] | None = None, limit: int = 6) -> dict:
    """Links for a new draft: project pages that should link TO it (``incoming``) and pages it should link to (``outgoing``)."""
    text = " ".join([keyword or "", title or ""])
    rel = related_pages(ev["pages"], text, exclude=draft_url, limit=limit)
    by_url = {p["url"]: p for p in ev["pages"]}
    incoming = [{"source": r["url"], "destination": draft_url, "anchor": keyword or title, "reason":
                 f"{r['url']} is about the same topic ({', '.join(r['shared'])}); a link helps visitors and search engines find the new page.",
                 "score": r["score"]} for r in rel]
    outgoing = []
    for lk in links_out or []:
        p = by_url.get(lk.get("url"))
        if p is None:
            continue
        score, shared = relevance(_stems(f"{lk.get('anchor')} {lk.get('reason') or ''} {text}"), p)
        if shared:
            outgoing.append({"source": draft_url, "destination": p["url"], "anchor": lk.get("anchor"), "reason": lk.get("reason") or
                             f"Related topic: {', '.join(shared)}", "score": round(score, 2)})
    for r in rel[:3]:
        if all(o["destination"] != r["url"] for o in outgoing):
            p = by_url[r["url"]]
            outgoing.append({"source": draft_url, "destination": r["url"], "anchor": _anchor(p, r["shared"]), "score": r["score"],
                             "reason": f"Closely related page of this website ({', '.join(r['shared'])})."})
    c = contact_page(ev["pages"])
    if c and all(o["destination"] != c["url"] for o in outgoing):
        outgoing.append({"source": draft_url, "destination": c["url"], "anchor": "Contact us", "score": None,
                         "reason": "The next step for a visitor who is ready to get in touch."})
    return {"incoming": incoming, "outgoing": outgoing[:limit],
            "note": "Suggestions only: nothing is inserted. Add the links when the page is published (or approve them as changes)."}


def for_page(db: Session, site: Site, ev: dict, url: str, *, limit: int = 8) -> dict:
    """Links for an existing page: related pages that do not link to it yet (incoming) and related pages it does not link to (outgoing)."""
    focus = ev.get("focus")
    if focus is None:
        return {"incoming": [], "outgoing": [], "note": "The page is not in the latest crawl of this project."}
    have = existing_links(db, ev["crawl_id"]) if ev.get("crawl_id") else set()
    me = _norm(focus["url"])
    text = " ".join([(ev.get("keyword") or {}).get("keyword") or "", focus.get("title") or "", focus.get("h1") or ""])
    rel = related_pages(ev["pages"], text, exclude=focus["url"], limit=limit * 2)
    by_url = {p["url"]: p for p in ev["pages"]}
    incoming = [{"source": r["url"], "destination": focus["url"], "anchor": _anchor(focus, r["shared"], (ev.get("keyword") or {}).get("keyword")),
                 "score": r["score"], "reason": f"Same topic ({', '.join(r['shared'])}) and it does not link to this page yet."}
                for r in rel if (_norm(r["url"]), me) not in have][:limit]
    outgoing = [{"source": focus["url"], "destination": r["url"], "anchor": _anchor(by_url[r["url"]], r["shared"]), "score": r["score"],
                 "reason": f"Related page ({', '.join(r['shared'])}) this page does not link to yet."}
                for r in rel if (me, _norm(r["url"])) not in have][:limit]
    return {"incoming": incoming, "outgoing": outgoing,
            "note": "Suggestions only: nothing is inserted. Use 'Find exact placements' to create reviewable link changes for WordPress."}


__all__ = ["contact_page", "for_draft", "for_page", "related_pages", "relevance"]
