"""Recommendation quality gate: deterministic checks, kept separate from priority.

Seven dimensions, each pass / partial / fail with the reason (never one opaque score):
evidence quality, business relevance, SEO relevance, specificity, factual accuracy, actionability, strategic value.
The verdict says what to do with the recommendation: show it, show it revised (the page context changed the action), send it to
manual review, or mark it already implemented. AI answers get the same treatment through ``validate_ai_text``: generic phrases,
missing locations, numbers that are not in the data and invented metrics are detected without asking another model.
"""
from __future__ import annotations

import re
from typing import Any

from . import pages as P
from .context import ProjectContext

GENERIC = re.compile(
    r"\b(improve (your |the )?(seo|content|user experience|ux|website|site)|optimi[sz]e (your |the )?(content|website|site|pages?)|"
    r"add (more |relevant )?keywords|improve internal linking|write more blogs?|publish more (blogs?|content)|add more headings|"
    r"enhance (your )?online presence|boost (your )?rankings?|improve (your )?rankings?|create (high[- ]quality|engaging|quality) content)\b", re.I)
INVENTED_METRIC = re.compile(r"\b(search volume|monthly searches|cpc|cost per click|keyword difficulty|domain authority|domain rating|\bDA\b|\bDR\b|"
                             r"backlinks?|traffic (will|would) (increase|grow|double))\b", re.I)
PROMISE = re.compile(r"\b(will|guarantee[sd]?) (rank|increase (your )?(traffic|rankings?)|reach (the )?first page|#1)\b", re.I)
NUMBER = re.compile(r"(?<![\w.,])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![\w])")
DIMENSIONS = ("evidence_quality", "business_relevance", "seo_relevance", "specificity", "factual_accuracy", "actionability", "strategic_value")
LABELS = {"evidence_quality": "Evidence quality", "business_relevance": "Business relevance", "seo_relevance": "SEO relevance", "specificity": "Specificity",
          "factual_accuracy": "Factual accuracy", "actionability": "Actionability", "strategic_value": "Strategic value"}


def _dim(result: str, reason: str, method: str = "deterministic") -> dict:
    return {"result": result, "reason": reason, "method": method}


def evaluate(rec: Any, a: dict, info: dict, ctx: ProjectContext) -> dict:
    ptype = a["page"]["type"]
    audit = (rec.source or "audit") == "audit"
    d: dict[str, dict] = {}
    measured = bool(rec.details) or bool(info)
    if not audit:
        d["evidence_quality"] = _dim("pass" if rec.supporting_data else "partial",
                                     "Supported by stored research data." if rec.supporting_data else "No supporting data stored with this finding.")
    elif rec.rule_id in {"link_unverified", "page_unverified", "page_access_restricted", "fetch_error", "near_duplicate_content"}:
        d["evidence_quality"] = _dim("partial", "The crawler got no clear answer (or the finding is a similarity estimate): not proven.")
    else:
        d["evidence_quality"] = _dim("pass" if measured else "partial", "Measured by the crawler on this URL." if measured else
                                     "The page is not in the latest crawl, so the finding cannot be re-checked.")
    if ptype in P.COMMERCIAL:
        d["business_relevance"] = _dim("pass" if ctx.services else "partial", "A page that brings in customers" + (
            "." if ctx.services else ", but the Business Profile has no verified services to confirm the offer."))
    elif ptype in P.ARCHIVES or ptype == "default_content":
        d["business_relevance"] = _dim("fail", f"A {a['page']['label'].lower()} has little or no business value.")
    else:
        d["business_relevance"] = _dim("partial", f"{a['page']['label']}: supporting role for the business.")
    if info and info.get("indexable") is False and rec.rule_id not in ("noindex", "canonical_broken", "canonical_invalid", "sitemap_non_indexable"):
        d["seo_relevance"] = _dim("fail", "The page is not indexable, so this on-page issue does not affect search results until that is resolved.")
    elif a.get("adjusted"):
        d["seo_relevance"] = _dim("partial", a["adjusted"])
    else:
        d["seo_relevance"] = _dim("pass", "Affects how this indexable page is crawled, understood or shown in search.")
    named = rec.url.startswith("http")
    concrete = not GENERIC.search(a.get("action") or "")
    d["specificity"] = _dim("pass" if named and concrete else "partial" if named else "fail",
                            "Names the URL, the element and the change." if named and concrete else
                            "Names the URL but the action is generic." if named else "Not tied to one URL.")
    d["factual_accuracy"] = _dim("pass", "Built only from stored crawl, Search Console, keyword and profile data; no AI claims.")
    if a["page"]["action"] == "manual_review" or a.get("adjusted") and "decide" in (a.get("action") or "").lower():
        d["actionability"] = _dim("partial", "Needs a human decision first (see the action).")
    else:
        d["actionability"] = _dim("pass", "A specific change the owner or developer can make.")
    strategic = bool(a["search"]["impressions"]) or bool(a["search"]["keywords"]) or a["scope"]["level"] == "template"
    d["strategic_value"] = _dim("pass" if strategic else "partial",
                                "Tied to measured search demand, mapped keywords or a site-wide fix." if strategic else
                                "Not linked to measured demand or a mapped keyword.")
    if rec.status == "verified":
        verdict, why = "already_implemented", "Verified by a later crawl: not recommended again."
    elif rec.status == "applied":
        verdict, why = "verification_pending", "Marked as applied; waiting for a re-crawl."
    elif a["page"]["action"] == "manual_review" and a.get("adjusted"):
        verdict, why = "manual_review", a["adjusted"]
    elif a.get("adjusted"):
        verdict, why = "revised", a["adjusted"]
    elif d["evidence_quality"]["result"] != "pass" or d["seo_relevance"]["result"] == "fail":
        verdict, why = "manual_review", d["seo_relevance"]["reason"] if d["seo_relevance"]["result"] == "fail" else d["evidence_quality"]["reason"]
    else:
        verdict, why = "show", "Passes the quality checks."
    fails = sum(x["result"] == "fail" for x in d.values())
    passes = sum(x["result"] == "pass" for x in d.values())
    conf = "High" if fails == 0 and passes >= 6 and a["page"]["confidence"] != "low" else "Low" if fails >= 2 or d["evidence_quality"]["result"] == "fail" else "Medium"
    return {"dimensions": {k: {**d[k], "label": LABELS[k]} for k in DIMENSIONS}, "verdict": verdict, "verdict_reason": why, "confidence": conf,
            "note": "Deterministic checks of the recommendation's own data. Quality is separate from priority."}


def validate_ai_text(text: str, *, url: str | None, data_blob: str, required_labels: tuple[str, ...] = ()) -> dict:
    """Checks of an AI answer that need no second model: grounded numbers, no generic advice, no invented metrics or promises,
    names the page, has the required labelled lines. Returns {checks, problems, passed, verdict}."""
    t = text or ""
    problems: list[str] = []
    generic = sorted({m.group(0).lower() for m in GENERIC.finditer(t)})
    if generic:
        problems.append("Generic advice: " + ", ".join(generic[:4]))
    invented = sorted({m.group(0).lower() for m in INVENTED_METRIC.finditer(t)} - _present(data_blob, INVENTED_METRIC))
    if invented:
        problems.append("Mentions metrics that are not in the data: " + ", ".join(invented[:4]))
    if PROMISE.search(t):
        problems.append("Promises rankings or traffic.")
    nums = {n.replace(",", "") for n in NUMBER.findall(t)}
    nums = {n for n in nums if len(n.split(".")[0]) >= 2 and not re.fullmatch(r"(19|20)\d\d", n)}
    blob_nums = {n.replace(",", "") for n in NUMBER.findall(data_blob or "")}
    blob_nums |= {n.rstrip("0").rstrip(".") for n in blob_nums if "." in n}  # 27.50 in the data may be written 27.5
    allowed = {str(x) for x in range(0, 161)}  # character counts and small counts the answer may compute itself
    ungrounded = sorted(n for n in nums if n not in blob_nums and n not in allowed)
    if ungrounded:
        problems.append("Numbers not found in the data: " + ", ".join(ungrounded[:5]))
    missing = [lbl for lbl in required_labels if not re.search(rf"(?im)^\W*{re.escape(lbl)}\W*:", t)]
    if missing:
        problems.append("Missing parts: " + ", ".join(missing))
    names_page = bool(url) and _names(url, t)
    if url and not names_page:
        problems.append("Does not name the page it is about.")
    checks = {"no_generic_advice": not generic, "no_invented_metrics": not invented, "no_promises": not PROMISE.search(t),
              "numbers_grounded": not ungrounded, "complete": not missing, "names_page": names_page or not url}
    passed = all(checks.values())
    serious = (not checks["no_invented_metrics"]) or (not checks["numbers_grounded"]) or (not checks["no_promises"])
    return {"checks": checks, "problems": problems, "passed": passed, "verdict": "show" if passed else "manual_review" if serious else "revise",
            "method": "deterministic"}


def _names(url: str, text: str) -> bool:
    """The answer names the page: its URL, its last path segment, or (for a whole domain) the domain's name written out."""
    u = url.rstrip("/")
    if u in text or u.replace("https://", "").replace("http://", "") in text:
        return True
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    seg = parts.path.rstrip("/").split("/")[-1]
    if seg and seg in text:
        return True
    label = (parts.hostname or "").removeprefix("www.").split(".")[0]
    return bool(label) and label in re.sub(r"[^a-z0-9]", "", text.lower())


def _present(blob: str, pattern: re.Pattern) -> set[str]:
    return {m.group(0).lower() for m in pattern.finditer(blob or "")}
