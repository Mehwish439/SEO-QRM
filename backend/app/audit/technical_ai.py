"""AI interpretation of technical SEO findings (Stage 5).

Detection stays deterministic (audit/analysis.py, audit/technical_checks.py). The AI only explains findings that already
exist: it receives an evidence pack built from the stored findings of one crawl, must cite that pack, and its answer is
validated before anyone sees it. Provider failures propagate unchanged (no fallback text), and nothing is saved apart from
the AI run record the provider layer keeps for every call.
"""
from __future__ import annotations

import json
import re

from ..content.generate import ContentError, ask_json
from ..services import technical_issues as ti
from . import technical_meta as tm

TASK = "technical_seo_explain"
MAX_ISSUES = 8
URLS_PER_ISSUE = 5

SYSTEM = (
    "You are a technical SEO analyst explaining crawl findings to the site owner. Use ONLY the EVIDENCE given: issues (I ids) "
    "and evidence items (E ids) that the crawler recorded. Never invent errors, URLs, metrics, counts or crawl results, and "
    "never mention a URL that is not in the evidence. Every explanation must cite the E ids it relies on. Be specific to these "
    "pages; do not give generic advice that the evidence does not support. Do not promise rankings, traffic or timelines, and do "
    "not claim how Google renders or indexes a page. If the evidence is not enough to say something, put it in cannot_determine. "
    "Reply with JSON only."
)
JSON_SPEC = (
    'Return exactly this JSON shape: {"summary": "2-3 sentences on what to fix first and why", '
    '"items": [{"issue": "I1", "explanation": "what is wrong on these pages", "why_it_matters": "cautious, no promises", '
    '"steps": ["concrete step", "..."], "evidence": ["E1", "E2"], "urls": ["only URLs from the evidence"], '
    '"verify": "how to confirm the fix"}], "order": ["I1", "I2"], "cannot_determine": ["what the evidence cannot show"]}'
)
NOTE = ("AI interpretation of the findings above. The findings, URLs and evidence come from the crawl; the AI only explains "
        "them, and its answer was checked against that evidence.")
_PROMISE = re.compile(r"\b(guarantee[sd]?|will (rank|boost|increase|double|improve your rank)|rank(ing)? #?1\b|first page of google|"
                      r"skyrocket|instantly)\b", re.I)
_NUM = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)?%?")


def evidence_pack(view: dict, rule_id: str | None = None) -> dict:
    """Issues and evidence items with ids, built from the deterministic technical view of one crawl."""
    issues = [i for i in view["issues"] if rule_id is None or i["rule"] == rule_id][:MAX_ISSUES]
    pack_issues, items, urls = [], [], set()
    n = 0
    for k, i in enumerate(issues, 1):
        iid = f"I{k}"
        ev_ids = []
        for sample in i["evidence_sample"][:URLS_PER_ISSUE] or [{"url": u, "facts": [], "items": {}, "urls": []} for u in i["affected_urls"][:URLS_PER_ISSUE]]:
            n += 1
            eid = f"E{n}"
            ev_ids.append(eid)
            related = sample.get("urls") or []
            urls.update([sample["url"], *related])
            items.append({"id": eid, "issue": iid, "url": sample["url"], "facts": sample.get("facts") or [],
                          "related_urls": related[:10],
                          "listed": {k2: [x for x in v[:5]] for k2, v in (sample.get("items") or {}).items()}})
        urls.update(i["affected_urls"])
        pack_issues.append({"id": iid, "rule": i["rule"], "title": i["title"], "category": i["category"], "severity": i["severity"],
                            "priority": i["priority_label"], "priority_reasons": i["priority_reasons"],
                            "status": i["status_label"], "affected_pages": i["affected_count"],
                            "affected_urls": i["affected_urls"][:10], "more_urls": max(0, i["affected_count"] - 10),
                            "detected_by": i["meta"]["method_label"], "confidence": i["meta"]["confidence_label"],
                            "confidence_reason": i["meta"]["confidence_reason"], "rule_fix": i["fix"], "evidence_ids": ev_ids})
    return {"site_crawl": {"crawl_id": view["crawl"]["id"], "date": view["crawl"]["finished_at"], "pages": view["crawl"]["pages"],
                           "page_limit_reached": view["crawl"]["limit_reached"], "javascript_rendered": view["crawl"]["rendered"]},
            "limitations": view.get("limitations") or [], "issues": pack_issues, "evidence": items, "_urls": sorted(urls)}


def _text(v, cap: int = 1200) -> str | None:
    return v.strip()[:cap] if isinstance(v, str) and v.strip() else None


def clean_answer(parsed: dict, pack: dict) -> dict:
    """Keep only grounded, promise-free explanations. Raises ContentError when nothing usable is left."""
    issues = {i["id"]: i for i in pack["issues"]}
    evidence = {e["id"]: e for e in pack["evidence"]}
    known_urls = set(pack["_urls"])
    pack_text = json.dumps({k: v for k, v in pack.items() if k != "_urls"})
    dropped, numbers = [], set()
    out_items = []
    for raw in parsed.get("items") or []:
        if not isinstance(raw, dict):
            continue
        iid = raw.get("issue")
        if iid not in issues:
            dropped.append(f"An explanation for an unknown issue ({str(iid)[:20]}) was removed.")
            continue
        cited = [e for e in raw.get("evidence") or [] if isinstance(e, str) and e in evidence and evidence[e]["issue"] == iid]
        if not cited:
            dropped.append(f"The explanation of {issues[iid]['title']} cited no evidence from the crawl and was removed.")
            continue
        texts = {"explanation": _text(raw.get("explanation")), "why_it_matters": _text(raw.get("why_it_matters"), 800),
                 "verify": _text(raw.get("verify"), 500)}
        steps = [s for s in (_text(x, 400) for x in (raw.get("steps") or [])[:8] if isinstance(x, str)) if s]
        if not texts["explanation"] or not steps:
            dropped.append(f"The explanation of {issues[iid]['title']} was incomplete and was removed.")
            continue
        joined = " ".join([*(t for t in texts.values() if t), *steps])
        if _PROMISE.search(joined):
            dropped.append(f"The explanation of {issues[iid]['title']} promised results and was removed.")
            continue
        urls = [u for u in raw.get("urls") or [] if isinstance(u, str)]
        bad = [u for u in urls if u not in known_urls]
        if bad:
            dropped.append(f"{len(bad)} URL(s) not found in the crawl evidence were removed from {issues[iid]['title']}.")
        numbers.update(x for x in _NUM.findall(joined) if x not in pack_text)
        i = issues[iid]
        out_items.append({"issue": iid, "rule": i["rule"], "title": i["title"], "priority": i["priority"], **texts, "steps": steps,
                          "evidence": cited, "urls": [u for u in urls if u in known_urls][:20]})
    if not out_items:
        raise ContentError("The AI answer did not include any explanation grounded in this crawl's evidence, so nothing is shown. "
                           "Try again or choose another model.", 502)
    summary = _text(parsed.get("summary"), 800)
    if summary and _PROMISE.search(summary):
        summary, _ = None, dropped.append("The summary promised results and was removed.")
    if summary:
        numbers.update(x for x in _NUM.findall(summary) if x not in pack_text)
    valid = {it["issue"] for it in out_items}
    order = [x for x in parsed.get("order") or [] if x in valid] or [it["issue"] for it in out_items]
    cannot = [c for c in (_text(x, 300) for x in (parsed.get("cannot_determine") or [])[:6] if isinstance(x, str)) if c]
    return {"summary": summary, "items": out_items, "order": list(dict.fromkeys(order)), "cannot_determine": cannot,
            "dropped": dropped, "numbers_to_verify": sorted(numbers)}


async def explain(db, user, site, crawl, *, rule_id: str | None = None, provider: str | None = None, model: str | None = None) -> dict:
    view = ti.build(db, site, crawl, owner_id=user.id)
    pack = evidence_pack(view, rule_id)
    if not pack["issues"]:
        raise ContentError("There are no findings to explain in this crawl" + (" for that issue." if rule_id else "."), 422)
    visible = {k: v for k, v in pack.items() if k != "_urls"}
    prompt = f"EVIDENCE:\n{json.dumps(visible, ensure_ascii=False)}\n\n{JSON_SPEC}"
    parsed, meta = await ask_json(db, user, TASK, prompt, system=SYSTEM, provider=provider, model=model, max_tokens=4000)
    result = clean_answer(parsed, pack)
    return {**result, "ai": meta, "evidence": visible, "note": NOTE, "crawl_id": crawl.id,
            "detection_note": "Findings are detected by fixed rules; the AI never adds or removes findings.",
            "methods": {i["rule"]: tm.method_of(i["rule"]) for i in pack["issues"]}}
