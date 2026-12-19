"""Verification of published changes: read the page now and check that the approved text is really there.

A change is "verified" only by a fresh check of the live page made after it was marked published; suggesting, approving or
marking a change as published never verifies it. Results are stored in ``OptChange.details["verification"]`` with what was
expected, what was found and when, so the history shows how each verdict was reached.

Statuses: verified (found as approved), partial (some parts found), not_found (the page does not show it), could_not_check
(the page could not be fetched: nothing is concluded).
"""
from __future__ import annotations

import json
import re

from ..models import OptChange, utcnow
from ..text import content_tokens, stem
from . import workflow
from .opportunities import norm_url

PUBLISHED = ("applied", "monitoring", "successful", "not_improved")


def _norm(text: str | None) -> str:
    return " ".join(re.sub(r"[|\-–—:·,.!?\"'“”‘’]+", " ", (text or "").lower()).split())


def _overlap(expected: str, found: str) -> float:
    want = {stem(t) for t in content_tokens(expected)}
    have = {stem(t) for t in content_tokens(found)}
    return len(want & have) / len(want) if want else 0.0


async def fetch_live(url: str) -> dict:
    """The live page's elements: title, meta description, H1, headings, paragraphs, links and structured-data types."""
    from ..audit.schema_validator import all_types
    from ..crawler.fetcher import Fetcher
    from ..crawler.parser import parse_html
    from .optimizer import paragraphs_from_html

    async with Fetcher(timeout_s=20, retries=1) as f:
        res = await f.fetch_following(url)
    if res.status != 200 or not res.body:
        return {"ok": False, "error": f"HTTP {res.status or res.error}"}
    final = res.final_url or url
    p = parse_html(res.body, final, res.headers.get("content-type", ""))
    return {"ok": True, "url": final, "title": p.title, "meta_description": p.meta_description,
            "h1": next((h["text"] for h in p.headings if h.get("level") == 1), None), "headings": [h["text"] for h in p.headings],
            "paragraphs": [x["text"] for x in paragraphs_from_html(res.body, final)], "text": p.text,
            "links": [{"url": x["url"], "anchor": x.get("anchor") or ""} for x in p.links], "schema_types": all_types(p.jsonld)}


def check(change: OptChange, live: dict) -> dict:
    """Compare the approved value with the live page. Pure function (tests call it directly)."""
    el, want, d = change.element, change.proposed_value or "", change.details or {}
    if el in ("title", "meta_description", "h1"):
        found = live.get(el)
        ok = _norm(found) == _norm(want)
        return {"status": "verified" if ok else "not_found", "expected": want, "found": found or "(missing)",
                "detail": "Matches the approved text." if ok else "The live page shows a different value."}
    if el == "intro":
        best = max(live["paragraphs"], key=lambda t: _overlap(want, t), default="")
        score = _overlap(want, best)
        return {"status": "verified" if score >= 0.9 else "partial" if score >= 0.5 else "not_found", "expected": want, "found": best or "(no paragraph)",
                "detail": f"{round(score * 100)}% of the approved wording is in the closest paragraph."}
    if el == "internal_link":
        target, anchor = norm_url(d.get("target_url") or ""), (d.get("anchor") or "").lower()
        hit = [x for x in live["links"] if norm_url(x["url"]) == target]
        ok = any(anchor and anchor in x["anchor"].lower() for x in hit)
        return {"status": "verified" if ok else "partial" if hit else "not_found", "expected": f"“{d.get('anchor')}” → {d.get('target_url')}",
                "found": "; ".join(f"“{x['anchor']}” → {x['url']}" for x in hit[:3]) or "(no link to the target)",
                "detail": "Link with the approved anchor found." if ok else "A link to the target exists with other text." if hit else "No link to the target on the page."}
    if el == "schema":
        want_type = d.get("schema_type") or (re.search(r'"@type"\s*:\s*"([^"]+)"', want) or [None, None])[1]
        ok = bool(want_type) and want_type in live["schema_types"]
        return {"status": "verified" if ok else "not_found", "expected": want_type, "found": ", ".join(live["schema_types"]) or "(no structured data)",
                "detail": f"{want_type} markup found." if ok else f"No {want_type} markup on the page."}
    if el == "cta":
        texts = [c.get("text", "") for c in d.get("ctas") or []]
        anchors = " | ".join(x["anchor"].lower() for x in live["links"])
        got = [t for t in texts if t and t.lower() in anchors]
        return {"status": "verified" if texts and len(got) == len(texts) else "partial" if got else "not_found", "expected": texts, "found": got,
                "detail": f"{len(got)} of {len(texts)} call(s) to action found as link text."}
    # section, faq, new_page: each heading of the draft must appear, and the body text must be largely present
    heads = [h.strip() for h in re.findall(r"(?m)^#{2,3}\s+(.+)$", want)] or [s.get("h2") for s in d.get("sections") or [] if s.get("h2")]
    live_heads = {_norm(h) for h in live["headings"]}
    found_heads = [h for h in heads if _norm(h) in live_heads]
    body = re.sub(r"(?m)^(#{1,3}\s.*|\*\*Where:.*|\*\*Image idea.*|\*\*Link:.*|\*\*Why:.*|_Why:.*_|---)$", "", want)
    score = _overlap(body, live.get("text") or "")
    if heads and len(found_heads) == len(heads) and score >= 0.8:
        status = "verified"
    elif found_heads or score >= 0.5:
        status = "partial"
    else:
        status = "not_found"
    return {"status": status, "expected": heads, "found": found_heads,
            "detail": f"{len(found_heads)} of {len(heads)} heading(s) found; {round(score * 100)}% of the draft's words are on the page."}


async def verify(db, change: OptChange, user_id: int | None, fetch=None) -> dict:
    if change.status not in PUBLISHED:
        raise workflow.WorkflowError("Only changes marked as published can be verified. Approve the change, publish it on your site, then mark it published.")
    url = (change.details or {}).get("source_url") if change.element == "internal_link" else None
    url = url or change.url
    live = await (fetch or fetch_live)(url)
    now = utcnow().isoformat()
    if not live.get("ok"):
        res = {"status": "could_not_check", "detail": f"The page could not be fetched ({live.get('error')}). Nothing was concluded; try again later.",
               "checked_at": now, "method": "live fetch", "url": url}
    else:
        res = {**check(change, live), "checked_at": now, "method": "live fetch", "url": live.get("url") or url}
    history = list((change.details or {}).get("verification_history") or [])[-9:] + [{k: res[k] for k in ("status", "checked_at")}]
    change.details = {**(change.details or {}), "verification": json.loads(json.dumps(res, default=str)), "verification_history": history}
    workflow.log(db, change.site_id, "change", change.id, "verify", user_id, note=f"{res['status']}: {res['detail']}"[:500])
    return res
