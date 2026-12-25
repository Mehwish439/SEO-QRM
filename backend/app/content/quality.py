"""Stage 4 quality and safety checks for generated content. Deterministic: no second model is asked.

Reused: ``content.optimizer.analyse_content`` (keyword placement, keyword stuffing, headings, metadata, readability), the claim,
promise and invented-metric patterns of ``intelligence.quality`` and ``services.growth_strategy``, the unsupported-number/name checks
of ``optimization.optimizer`` and the crawler's SimHash. New here: intent fit per content type, repeated sentences, duplicate content
against this project's own pages and drafts, internal-link relevance and uncited sections.

Each check is pass / warn / fail with the reason. The result never says or implies that content will rank: these are editorial checks.
"""
from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import OptChange, Page, Site
from ..text import content_tokens, sentences, stem, tokens

NOTE = "Editorial checks only: passing them does not guarantee rankings, traffic or results."
CONTENT_INTENTS = {
    "blog_article": {"informational"},
    "service_page": {"commercial_investigation", "transactional", "local_commercial", "commercial"},
    "landing_page": {"commercial_investigation", "transactional", "local_commercial", "commercial"},
    "product_description": {"transactional", "commercial_investigation", "commercial"},
    "location_page": {"local_commercial", "commercial_investigation", "transactional", "commercial"},
}
FIT_HINT = {"informational": "an explanatory article", "commercial_investigation": "a service or comparison page",
            "transactional": "a service, product or landing page", "local_commercial": "a location or service page", "navigational": "the page the brand search wants",
            "branded": "the brand's own page", "commercial": "a service or landing page"}
KEEP = ("kw_title", "title_length", "kw_description", "description_length", "h1", "kw_h1", "kw_intro", "kw_subheadings", "kw_density",
        "subheadings", "heading_order", "readability", "sentence_length")  # the word-count check is left out on purpose: no length targets
GROUP = {"kw_title": "keyword", "kw_h1": "keyword", "kw_intro": "keyword", "kw_subheadings": "keyword", "kw_description": "metadata",
         "kw_density": "keyword", "title_length": "metadata", "description_length": "metadata", "h1": "headings", "subheadings": "headings",
         "heading_order": "headings", "readability": "readability", "sentence_length": "readability"}
DUP_FAIL, DUP_WARN = 0.5, 0.25
SHINGLE = 5


def _c(cid: str, group: str, label: str, status: str, detail: str, fix: str = "") -> dict:
    return {"id": cid, "group": group, "label": label, "status": status, "detail": detail, "fix": fix if status != "pass" else ""}


def shingles(text: str, n: int = SHINGLE) -> set[str]:
    w = tokens(text or "")
    return {" ".join(w[i:i + n]) for i in range(max(len(w) - n + 1, 0))}


def containment(draft: set[str], other: set[str]) -> float:
    """Share of the draft's word sequences that also appear in the other text."""
    return len(draft & other) / len(draft) if draft else 0.0


def duplicates(db: Session, site: Site, text: str, *, exclude_change: int | None = None, exclude_url: str | None = None) -> list[dict]:
    """This project's own crawled pages and Content Studio drafts that share much of the draft's wording (never other projects)."""
    from ..crawler.parser import simhash64, tokenize
    from ..services.competitors import latest_crawl

    mine = shingles(text)
    sh = simhash64(tokenize(text))
    out = []
    crawl = latest_crawl(db, site.id)
    if crawl is not None:
        for url, ptext, psh in db.execute(select(Page.url, Page.text, Page.simhash).where(Page.crawl_id == crawl.id, Page.is_html.is_(True)).limit(500)):
            if exclude_url and url.rstrip("/") == exclude_url.rstrip("/"):
                continue
            share = containment(mine, shingles(ptext or ""))
            close = bool(sh and psh) and bin(int(sh, 16) ^ int(psh, 16)).count("1") <= 3
            if share >= DUP_WARN or close:
                out.append({"kind": "page", "url": url, "share": round(share, 2), "simhash_match": close})
    q = select(OptChange.id, OptChange.url, OptChange.proposed_value, OptChange.details).where(OptChange.site_id == site.id, OptChange.status != "rejected")
    for cid, url, val, details in db.execute(q):
        if cid == exclude_change or not (details or {}).get("studio") or (details or {}).get("content_type") in (None, "page_optimization"):
            continue
        share = containment(mine, shingles(val or ""))
        if share >= DUP_WARN:
            out.append({"kind": "draft", "change_id": cid, "url": url, "share": round(share, 2), "simhash_match": False})
    return sorted(out, key=lambda d: -d["share"])[:5]


def repeated_sentences(text: str) -> list[str]:
    seen: dict[str, int] = {}
    for s in sentences(text):
        k = " ".join(tokens(s))
        if len(k.split()) >= 6:
            seen[k] = seen.get(k, 0) + 1
    return [k for k, n in seen.items() if n > 1]


def _stems(text: str | None) -> set[str]:
    return {stem(t) for t in content_tokens(text or "")}


def link_relevance(links: list[dict], ev: dict) -> list[dict]:
    """Links whose anchor and reason share no topic word with the destination page (title, H1, H2s, URL)."""
    pages = {p["url"]: p for p in ev["pages"]}
    bad = []
    for lk in links:
        p = pages.get(lk.get("url"))
        if p is None:
            bad.append({**lk, "why": "not a crawled page of this website"})
            continue
        dest = _stems(" ".join([p.get("title") or "", p.get("h1") or "", " ".join(p.get("h2") or []), re.sub(r"[/_-]+", " ", p["url"])]))
        if not (_stems(lk.get("anchor")) | _stems(lk.get("reason"))) & dest:
            bad.append({**lk, "why": "the anchor text shares no topic with the destination page"})
    return bad


def claims(content: str, grounding: str) -> dict:
    from ..intelligence.quality import INVENTED_METRIC, PROMISE
    from ..services.growth_strategy import CLAIM

    def found(pat: re.Pattern, text: str) -> set[str]:
        return {m.group(0).lower() for m in pat.finditer(text)}

    body = re.sub(r"\[PLACEHOLDER:[^\]]+\]", " ", content)
    return {"promises": sorted(found(PROMISE, body)), "metrics": sorted(found(INVENTED_METRIC, body) - found(INVENTED_METRIC, grounding)),
            "claims": sorted(found(CLAIM, body) - found(CLAIM, grounding))}


def check(db: Session, site: Site, *, ctype: str, draft: dict, content: str, ev: dict, found: dict, change_id: int | None = None,
          exclude_url: str | None = None) -> dict:
    """Quality report for one draft (a new page or a page optimisation)."""
    from ..content.optimizer import analyse_content
    from . import sources

    k = ev.get("keyword") or {}
    keyword = k.get("keyword") or ""
    out: list[dict] = []
    if keyword:
        body = re.sub(r"(?mi)^(Title tag|Meta description|Internal links to add):.*$", "", content)  # metadata lines are not body text
        a = analyse_content(body, keyword, title=draft.get("title"), meta_description=draft.get("meta_description"),
                            secondary_keywords=(k.get("secondary") or [])[:5])
        for c in a["checks"]:
            if c["id"] in KEEP:
                status = c["status"]
                if c["id"] == "kw_density" and status == "fail":
                    c = {**c, "label": "Keyword stuffing", "recommendation": "The keyword is repeated too often: rewrite some mentions naturally."}
                out.append(_c(c["id"], GROUP[c["id"]], c["label"], status, c["detail"], c.get("recommendation") or ""))
        secondary = [c for c in a["checks"] if c["id"].startswith("secondary:")]
        if secondary:
            miss = [c["label"].split(": ", 1)[1] for c in secondary if c["status"] != "pass"]
            out.append(_c("secondary", "keyword", "Secondary keywords", "pass" if not miss else "warn",
                          f"{len(secondary) - len(miss)} of {len(secondary)} used", "Cover where natural: " + ", ".join(miss)))
    else:
        out.append(_c("keyword", "keyword", "Target keyword", "warn", "No target keyword: keyword relevance was not checked.",
                      "Give the page a target keyword (Search Console or keyword research)."))
    for field, label in (("title", "Title tag"), ("meta_description", "Meta description"), ("h1", "H1 heading")):
        if not draft.get(field):
            out.append(_c(f"missing_{field}", "metadata" if field != "h1" else "headings", f"{label} present", "fail", f"No {label.lower()}.",
                          f"Write the {label.lower()}."))
    if ctype in CONTENT_INTENTS and k.get("intent"):
        fit = k["intent"] in CONTENT_INTENTS[ctype]
        out.append(_c("intent", "intent", "Search intent fit", "pass" if fit else "warn",
                      f"“{keyword}” has {k.get('intent_label') or k['intent']} intent ({k.get('intent_source')}); this is a {sources.CONTENT_TYPES[ctype].lower()}.",
                      f"Searchers with this intent usually want {FIT_HINT.get(k['intent'], 'a different page type')}: consider that content type instead."))
    rep = repeated_sentences(re.sub(r"(?m)^#+\s.*$", "", content))
    out.append(_c("repetition", "readability", "Repeated sentences", "pass" if not rep else "warn",
                  f"{len(rep)} sentence(s) appear more than once" if rep else "No sentence is repeated", "Remove or rewrite the repeated sentences."))
    ground = sources.grounding(ev)
    cl = claims(content, ground)
    if cl["promises"] or cl["metrics"]:
        out.append(_c("promises", "facts", "Ranking promises and invented metrics", "fail",
                      "Found: " + ", ".join(cl["promises"] + cl["metrics"]), "Remove them: no result can be promised and these figures are not in the evidence."))
    else:
        out.append(_c("promises", "facts", "Ranking promises and invented metrics", "pass", "None found"))
    unsupported = (found.get("numbers_to_verify") or []) + (found.get("names_to_verify") or []) + cl["claims"]
    out.append(_c("unsupported", "facts", "Unsupported factual claims", "pass" if not unsupported else "warn",
                  ("Not in the project evidence: " + ", ".join(unsupported[:12])) if unsupported else "Every number, name and claim is in the evidence",
                  "Verify each one with the owner or replace it with a [PLACEHOLDER: ...]."))
    if found.get("placeholders"):
        out.append(_c("placeholders", "facts", "Facts to fill in", "warn", f"{len(found['placeholders'])} [PLACEHOLDER] marker(s)",
                      "Fill in every placeholder with a confirmed fact (or remove the sentence) before publishing."))
    sections = draft.get("sections") or []
    if sections and any("evidence" in s for s in sections):
        uncited = [s["h2"] for s in sections if not s.get("evidence")]
        out.append(_c("grounding", "facts", "Sections grounded in evidence", "pass" if not uncited else "warn",
                      f"{len(sections) - len(uncited)} of {len(sections)} sections cite project evidence",
                      "Check these sections against the business's facts: " + "; ".join(uncited[:5])))
    dups = duplicates(db, site, content, exclude_change=change_id, exclude_url=exclude_url) if ctype != "page_optimization" else []
    worst = dups[0]["share"] if dups else 0
    out.append(_c("duplicate", "duplicate", "Duplicate content in this project", "fail" if worst >= DUP_FAIL else "warn" if dups else "pass",
                  ("Shares wording with: " + "; ".join(f"{d['url']} ({round(d['share'] * 100)}%)" for d in dups[:3])) if dups
                  else "No page or draft of this project shares its wording", "Rewrite the overlapping parts or improve the existing page instead."))
    links = draft.get("internal_links") or []
    bad = link_relevance(links, ev)
    out.append(_c("links", "links", "Internal link relevance", "pass" if links and not bad else "warn",
                  (f"{len(bad)} of {len(links)} link(s) look unrelated: " + "; ".join(f"“{b.get('anchor')}” → {b.get('url')} ({b['why']})" for b in bad[:4]))
                  if bad else f"{len(links)} relevant internal link(s)" if links else "No internal links",
                  "Link only to closely related pages of this website." if bad else "Add links to the related service or contact page."))
    counts = {s: sum(1 for c in out if c["status"] == s) for s in ("pass", "warn", "fail")}
    return {"checks": out, "counts": counts, "duplicates": dups, "verdict": "needs_changes" if counts["fail"] else "review",
            "verdict_label": ("Fix the failed checks before approving." if counts["fail"] else "Ready for human review."), "note": NOTE}


def draft_from_markdown(content: str) -> dict:
    """The parts the checks need, from an edited Markdown draft (the owner may rewrite the text before approving)."""
    title = re.search(r"(?mi)^Title tag:\s*(.+)$", content)
    meta = re.search(r"(?mi)^Meta description:\s*(.+)$", content)
    h1 = re.search(r"(?m)^#\s+(.+)$", content)
    sections = [{"h2": m.group(1).strip(), "content": ""} for m in re.finditer(r"(?m)^##\s+(.+)$", content)]
    links = [{"anchor": a, "url": u} for a, u in re.findall(r"“([^”]+)” → (\S+?)(?:;|$)", content, re.M)]
    return {"title": title.group(1).strip() if title else None, "meta_description": meta.group(1).strip() if meta else None,
            "h1": h1.group(1).strip() if h1 else None, "sections": sections, "internal_links": links}


__all__ = ["NOTE", "check", "claims", "containment", "draft_from_markdown", "duplicates", "link_relevance", "repeated_sentences", "shingles"]
