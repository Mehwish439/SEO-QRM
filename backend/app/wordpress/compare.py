"""Before/after comparison of a published change, and Search Console performance around it.

Technical comparison: two single-page audits (``wordpress.audit``) of the same public URL, made with the same rules and formula,
one in the backup snapshot taken just before publishing and one after. Issues are compared by rule: resolved (only before),
introduced (only after), remaining (both). An audit score change is a technical measurement only; it says nothing about Google
rankings.

Search performance (kept separate): Search Console clicks/impressions/CTR/position for the page (and the target query) in equal
windows before and after the publish date, judged relative to the whole site with ``optimization.results.verdict``. Search Console
data arrives with a delay of about 2-3 days and Google needs time to recrawl; until the after-window is fully covered the status
is "waiting", and with too little data it is "insufficient_data". Never "improved" without the interval clearing zero.
"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy.orm import Session

from ..models import WpOperation, WpSnapshot
from ..optimization import results
from ..optimization.opportunities import norm_url

WINDOWS = (7, 14, 28, 90)
VERDICT_LABEL = {"improved": "improved", "declined": "declined", "no_clear_change": "stable", "insufficient_data": "insufficient_data"}


def _issues(snap: WpSnapshot) -> dict[str, dict]:
    return {i["rule_id"]: {k: i.get(k) for k in ("rule_id", "title", "severity", "category")} for i in (snap.audit or {}).get("issues") or []}


def _diff_list(before: list, after: list, key) -> dict:
    b, a = {key(x): x for x in before}, {key(x): x for x in after}
    return {"added": [a[k] for k in a if k not in b][:50], "removed": [b[k] for k in b if k not in a][:50]}


def build(before: WpSnapshot, after: WpSnapshot, op: WpOperation) -> dict:
    ba, aa = before.audit or {}, after.audit or {}
    bp, ap = before.public or {}, after.public or {}
    bi, ai = _issues(before), _issues(after)
    scores_ok = ba.get("ok") and aa.get("ok") and ba.get("score") is not None and aa.get("score") is not None
    note = []
    if not scores_ok:
        note.append("A score difference is not available: " + "; ".join(
            x for x in ((("Before: " + ba.get("error", "not audited")) if not ba.get("ok") else ""),
                        (("After: " + aa.get("error", "not audited")) if not aa.get("ok") else "")) if x))
    meta = {}
    for f in ("title", "meta_description", "canonical", "meta_robots", "h1"):
        if bp.get(f) != ap.get(f):
            meta[f] = {"before": bp.get(f), "after": ap.get(f)}
    bw, aw = before.wp or {}, after.wp or {}
    alt_b = {i["src"]: i.get("alt") for i in bp.get("images") or []}
    alt_a = {i["src"]: i.get("alt") for i in ap.get("images") or []}
    images = [{"src": s, "before": alt_b.get(s), "after": alt_a.get(s)} for s in alt_a if s in alt_b and alt_b.get(s) != alt_a.get(s)]
    changes = {
        "metadata": meta,
        "headings": _diff_list(bp.get("headings") or [], ap.get("headings") or [], lambda h: (h["level"], h["text"])),
        "internal_links": _diff_list(bp.get("internal_links") or [], ap.get("internal_links") or [], lambda x: (norm_url(x["url"]), x.get("anchor"))),
        "images": images[:50],
        "word_count": {"before": bp.get("word_count"), "after": ap.get("word_count")},
        "wordpress_fields": op.fields or {},
        "wp_title": {"before": bw.get("title"), "after": aw.get("title")} if bw.get("title") != aw.get("title") else None,
        "content_changed": (bw.get("content_hash") != aw.get("content_hash")) if bw.get("content_hash") else None,
    }
    expected = [f for f, v in (op.fields or {}).items() if v.get("public_check") == "not_visible"]
    if expected:
        note.append("The public page does not show the published value yet for: " + ", ".join(expected) +
                    ". A page cache or CDN may still serve the old page; re-run the comparison later.")
    return {
        "before_score": ba.get("score") if scores_ok else None, "after_score": aa.get("score") if scores_ok else None,
        "score_delta": round(aa["score"] - ba["score"], 1) if scores_ok else None,
        "resolved": [bi[k] for k in bi if k not in ai], "introduced": [ai[k] for k in ai if k not in bi],
        "remaining": [ai[k] for k in ai if k in bi], "changes": changes,
        "note": " ".join(note) or "Technical audit comparison only (same rules and formula before and after). It does not measure Google rankings.",
    }


def performance(db: Session, site_id: int, url: str, published: date, window: int, query: str | None = None) -> dict:
    if window not in WINDOWS:
        raise ValueError(f"window must be one of {WINDOWS}")
    hi = results.latest_day(db, site_id)
    b_s, b_e = published - timedelta(days=window), published - timedelta(days=1)
    a_s, a_e = published + timedelta(days=1), published + timedelta(days=window)
    out = {"window_days": window, "published_on": published.isoformat(), "url": url, "query": query,
           "before_period": [b_s.isoformat(), b_e.isoformat()], "after_period": [a_s.isoformat(), a_e.isoformat()],
           "data_until": hi.isoformat() if hi else None,
           "note": "Search Console data arrives 2-3 days late and Google needs time to recrawl the page. Search performance is measured "
                   "separately from the technical audit, relative to the whole site; it does not prove the change caused a difference."}
    if hi is None:
        return {**out, "status": "insufficient_data", "reason": "No Search Console data is stored for this project."}
    if hi < a_e:
        return {**out, "status": "waiting", "reason": f"Needs Search Console data up to {a_e.isoformat()}; stored data ends {hi.isoformat()}."}
    before, after = results._window_figures(db, site_id, b_s, b_e, url), results._window_figures(db, site_id, a_s, a_e, url)  # noqa: SLF001
    sb, sa = results._window_figures(db, site_id, b_s, b_e), results._window_figures(db, site_id, a_s, a_e)  # noqa: SLF001
    v = results.verdict(before, after, sb, sa)
    res = {**out, "before": before, "after": after, "site_before": sb, "site_after": sa, "assessment": v,
           "status": VERDICT_LABEL.get(v["verdict"], v["verdict"]), "reason": v["reason"]}
    if query:
        res["query_before"] = results._window_figures(db, site_id, b_s, b_e, url, query)  # noqa: SLF001
        res["query_after"] = results._window_figures(db, site_id, a_s, a_e, url, query)  # noqa: SLF001
    return res
