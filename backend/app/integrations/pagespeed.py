"""PageSpeed Insights API client, Lighthouse report parsing and optional local Lighthouse runs."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import shutil
from urllib.parse import urlsplit

import httpx

from ..config import get_settings
from ..security.ssrf import resolve_and_check, validate_url

PSI_ENDPOINT = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
CATEGORIES = ("performance", "accessibility", "best-practices", "seo")
LAB_METRICS = {
    "first-contentful-paint": "FCP", "largest-contentful-paint": "LCP", "cumulative-layout-shift": "CLS",
    "total-blocking-time": "TBT", "speed-index": "Speed Index", "interactive": "TTI",
    "server-response-time": "TTFB (document)",
}
FIELD_METRICS = {
    "LARGEST_CONTENTFUL_PAINT_MS": "LCP", "INTERACTION_TO_NEXT_PAINT": "INP", "CUMULATIVE_LAYOUT_SHIFT_SCORE": "CLS",
    "FIRST_CONTENTFUL_PAINT_MS": "FCP", "EXPERIMENTAL_TIME_TO_FIRST_BYTE": "TTFB",
}
# audit id -> topic used to group recommendations in the UI
TOPICS = {
    "images": ("modern-image-formats", "uses-optimized-images", "uses-responsive-images", "offscreen-images",
               "efficient-animated-content", "unsized-images", "image-delivery-insight", "lcp-lazy-loaded", "prioritize-lcp-image"),
    "javascript": ("unused-javascript", "unminified-javascript", "bootup-time", "mainthread-work-breakdown", "legacy-javascript",
                   "duplicated-javascript", "third-party-summary", "long-tasks", "legacy-javascript-insight", "third-parties-insight"),
    "css": ("unused-css-rules", "unminified-css"),
    "render-blocking": ("render-blocking-resources", "render-blocking-insight", "font-display", "font-display-insight"),
    "caching": ("uses-long-cache-policy", "cache-insight", "uses-text-compression", "document-latency-insight"),
    "server": ("server-response-time", "redirects", "uses-rel-preconnect", "uses-http2", "modern-http-insight"),
    "layout": ("layout-shifts", "layout-shift-elements", "cls-culprits-insight", "dom-size", "dom-size-insight", "total-byte-weight"),
}
_TOPIC_OF = {aid: topic for topic, ids in TOPICS.items() for aid in ids}
IMPACT = {"LCP": "Largest Contentful Paint", "FCP": "First Contentful Paint", "TBT": "Total Blocking Time (proxy for INP)",
          "CLS": "Cumulative Layout Shift", "INP": "Interaction to Next Paint"}


def _rating(metric: str, value: float | None) -> str | None:
    limits = {"LCP": (2500, 4000), "INP": (200, 500), "CLS": (0.1, 0.25), "FCP": (1800, 3000), "TTFB": (800, 1800),
              "TBT": (200, 600), "Speed Index": (3400, 5800), "TTI": (3800, 7300), "TTFB (document)": (800, 1800)}
    if value is None or metric not in limits:
        return None
    good, poor = limits[metric]
    return "good" if value <= good else "needs improvement" if value <= poor else "poor"


NO_FIELD_DATA = "No real-user field data available"
log = logging.getLogger("seo.pagespeed")


def score_to_100(score) -> int | None:
    """Map a Lighthouse category score (0-1) to the 0-100 number Google shows.

    Lighthouse's own report uses JavaScript ``Math.round(score * 100)`` (round half up); Python's ``round`` rounds half
    to even, which would show e.g. 0.125 as 12 instead of Google's 13. ``None`` (category not run / errored) stays
    ``None``; a real 0 stays 0."""
    s = _num(score)
    if s is None:
        return None
    return int(math.floor(s * 100 + 0.5 + 1e-9))


# Lighthouse ``scoreDisplayMode`` -> result shown to the user.  Scored audits pass at >= 0.9, as in Lighthouse's report.
AUDIT_RESULTS = ("failed", "passed", "not_applicable", "manual", "informative", "error")


def audit_result(a: dict) -> str:
    mode = a.get("scoreDisplayMode")
    if mode == "notApplicable":
        return "not_applicable"
    if mode == "manual":
        return "manual"
    if mode == "informative":
        return "informative"
    if mode == "error" or a.get("errorMessage"):
        return "error"
    score = _num(a.get("score"))
    if score is None:
        return "error" if mode in ("binary", "numeric", "metricSavings") else "informative"
    return "passed" if score >= 0.9 else "failed"


def _category_audits(cats: dict, audits: dict) -> dict:
    """Every audit referenced by each category with its individual result (passed / failed / not applicable / ...)."""
    out = {}
    for name, c in cats.items():
        rows = []
        for ref in _dict(c).get("auditRefs") or []:
            ref = _dict(ref)
            rid = ref.get("id")
            if not isinstance(rid, str) or rid not in audits:
                continue
            a = _dict(audits.get(rid))
            result = audit_result(a)
            rows.append({
                "id": rid, "title": a.get("title"), "description": str(a.get("description") or "").split(" [Learn")[0],
                "result": result, "score": _num(a.get("score")), "display": a.get("displayValue"),
                "weight": _num(ref.get("weight")), "group": ref.get("group"),
                "error": a.get("errorMessage") if isinstance(a.get("errorMessage"), str) else None,
                "items": _detail_items(_dict(a.get("details"))) if result == "failed" else [],
            })
        out[name] = rows
    return out


def _dict(v) -> dict:
    return v if isinstance(v, dict) else {}


def _num(v) -> float | None:
    return v if isinstance(v, int | float) and not isinstance(v, bool) else None


def _item_label(it: dict) -> str | None:
    for v in (it.get("url"), _dict(it.get("node")).get("snippet"), it.get("entity"), it.get("label"), _dict(it.get("source")).get("url")):
        if isinstance(v, dict):  # e.g. {"type": "link", "text": ..., "url": ...}
            v = v.get("url") or v.get("text")
        if isinstance(v, str) and v:
            return v
    return None


def _detail_items(details: dict, limit: int = 8) -> list[dict]:
    """Affected items from any Lighthouse ``details`` shape.

    ``table``/``opportunity`` hold a list of rows; ``list`` holds a list of nested tables; ``checklist`` (newer insight
    audits such as ``document-latency-insight``) holds a *dict* of named checks, of which the failed ones are listed."""
    raw = details.get("items")
    rows: list[dict] = []
    if isinstance(raw, dict):
        for key, check in raw.items():
            if isinstance(check, dict) and check.get("value") is False:
                rows.append({"item": str(check.get("label") or key)[:300], "wasted_bytes": None, "wasted_ms": None, "total_bytes": None})
        return rows[:limit]
    if not isinstance(raw, list):
        return rows
    for it in raw:
        if len(rows) >= limit:
            break
        if not isinstance(it, dict):
            continue
        if "items" in it and isinstance(it.get("type"), str):  # nested details block inside a "list"
            rows += _detail_items(it, limit - len(rows))
            continue
        label = _item_label(it)
        if label:
            rows.append({"item": label[:300], "wasted_bytes": _num(it.get("wastedBytes")), "wasted_ms": _num(it.get("wastedMs")),
                         "total_bytes": _num(it.get("totalBytes"))})
    return rows[:limit]


def _recommendation(aid: str, a: dict) -> dict | None:
    score = _num(a.get("score"))
    metric_savings = {k: v for k, v in _dict(a.get("metricSavings")).items() if _num(v)}
    if a.get("scoreDisplayMode") in ("notApplicable", "manual", "informative") and not metric_savings:
        return None
    if score is None or score >= 0.9 or aid in LAB_METRICS or aid in ("metrics", "final-screenshot"):
        return None
    details = _dict(a.get("details"))
    savings_ms = _num(details.get("overallSavingsMs"))
    savings_bytes = _num(details.get("overallSavingsBytes"))
    return {
        "id": aid, "title": a.get("title"), "description": str(a.get("description") or "").split(" [Learn")[0],
        "topic": _TOPIC_OF.get(aid, "other"), "score": score, "display": a.get("displayValue"),
        "savings_ms": round(savings_ms) if savings_ms else None, "savings_bytes": round(savings_bytes) if savings_bytes else None,
        "metric_savings": metric_savings, "expected_impact": [IMPACT.get(k, k) for k in metric_savings], "items": _detail_items(details),
    }


def parse_field(loading_experience: dict | None) -> dict:
    """CrUX field metrics (p75). Empty when the page/origin has too little real-user traffic: never zero-filled."""
    field = {}
    metrics = _dict(_dict(loading_experience).get("metrics"))
    for key, label in FIELD_METRICS.items():
        m = metrics.get(key)
        if not isinstance(m, dict):
            continue
        v = _num(m.get("percentile"))
        if label == "CLS" and v is not None:
            v = v / 100
        field[label] = {"p75": v, "unit": "" if label == "CLS" else "ms", "category": str(m.get("category") or "").lower().replace("_", " "),
                        "rating": _rating(label, v)}
    return field


def parse_lighthouse(lhr: dict, loading_experience: dict | None = None) -> dict:
    """Reduce a Lighthouse result (from PSI or the CLI) to scores, metrics and prioritised recommendations.

    Tolerates missing/null values and every ``details`` shape; an audit that still cannot be read is logged with its
    traceback and named in ``parse_warnings`` instead of failing the whole report."""
    lhr = _dict(lhr)
    cats = _dict(lhr.get("categories"))
    audits = _dict(lhr.get("audits"))
    scores = {}
    for name, c in cats.items():
        scores[name] = score_to_100(_dict(c).get("score"))
    lab = {}
    for aid, label in LAB_METRICS.items():
        a = _dict(audits.get(aid))
        v = _num(a.get("numericValue"))
        if v is not None:
            lab[label] = {"value": round(v, 3) if label == "CLS" else round(v), "unit": "" if label == "CLS" else "ms",
                          "display": a.get("displayValue"), "rating": _rating(label, v)}
    field = parse_field(loading_experience)
    recs, warnings = [], []
    for aid, a in audits.items():
        try:
            rec = _recommendation(aid, _dict(a))
        except Exception:  # noqa: BLE001 - logged with traceback and reported, the rest of the report is still valid
            log.exception("PageSpeed: could not parse audit %s", aid)
            warnings.append(f"Audit '{aid}' could not be read and was left out.")
            continue
        if rec:
            recs.append(rec)
    recs.sort(key=lambda r: (-(r["savings_ms"] or 0) - sum(v for v in r["metric_savings"].values() if isinstance(v, int | float)),
                             r["score"] if r["score"] is not None else 1))
    category_issues = {}
    for name, c in cats.items():
        if name == "performance":
            continue
        failed = []
        for ref in _dict(c).get("auditRefs") or []:
            rid = _dict(ref).get("id")
            a = _dict(audits.get(rid))
            sc = _num(a.get("score"))
            if sc is not None and sc < 0.9 and a.get("scoreDisplayMode") == "binary":
                failed.append({"id": rid, "title": a.get("title"), "description": str(a.get("description") or "").split(" [Learn")[0]})
        category_issues[name] = failed
    overall = _dict(loading_experience).get("overall_category")
    try:
        category_audits = _category_audits(cats, audits)
    except Exception:  # noqa: BLE001 - the audit list is supplementary; the scores above are still valid
        log.exception("PageSpeed: could not list category audits")
        warnings.append("The individual audit list could not be read.")
        category_audits = {}
    form_factor = _dict(_dict(lhr.get("configSettings"))).get("formFactor")
    return {
        "requested_url": lhr.get("requestedUrl"),
        "final_url": lhr.get("finalDisplayedUrl") or lhr.get("finalUrl") or lhr.get("requestedUrl"),
        "form_factor": form_factor if isinstance(form_factor, str) else None,
        "category_titles": {name: _dict(c).get("title") for name, c in cats.items()},
        "category_audits": category_audits,
        "lighthouse_version": lhr.get("lighthouseVersion"), "fetch_time": lhr.get("fetchTime"),
        "scores": scores, "lab": lab, "field": field,
        "field_available": bool(field), "field_overall": overall.lower() if isinstance(overall, str) and overall else None,
        "field_message": None if field else NO_FIELD_DATA,
        "recommendations": recs[:40], "category_issues": category_issues,
        "runtime_error": _dict(lhr.get("runtimeError")).get("message"),
        "parse_warnings": warnings,
    }


async def run_psi(url: str, strategy: str = "mobile", api_key: str = "") -> dict:
    """Call the PageSpeed Insights v5 API. Works without a key at a low anonymous quota."""
    validate_url(url, allow_private=False)  # PSI can only test public URLs
    params: list[tuple[str, str]] = [("url", url), ("strategy", strategy)]
    params += [("category", c) for c in CATEGORIES]
    if api_key:
        params.append(("key", api_key))
    async with httpx.AsyncClient(timeout=120) as client:
        r = await client.get(PSI_ENDPOINT, params=params)
    try:
        data = r.json()
    except ValueError:
        data = None
    if r.status_code != 200:
        err = _dict(_dict(data).get("error"))
        msg = err.get("message") if isinstance(err.get("message"), str) else r.text[:300]
        hint = " Add a free API key in Settings to raise the quota." if r.status_code == 429 and not api_key else ""
        raise RuntimeError(f"PageSpeed Insights API error {r.status_code}: {msg}{hint}")
    if not isinstance(data, dict) or not isinstance(data.get("lighthouseResult"), dict):
        raise RuntimeError("PageSpeed Insights returned no Lighthouse result for this URL. Try again; if it repeats, the page may block Google's test agent.")
    out = parse_lighthouse(data["lighthouseResult"], data.get("loadingExperience"))
    out["origin_field"] = parse_field(data.get("originLoadingExperience"))
    out["analysis_utc"] = data.get("analysisUTCTimestamp") if isinstance(data.get("analysisUTCTimestamp"), str) else None
    # With too little page traffic PSI puts the *origin's* data in loadingExperience and flags it: never present that as
    # data for this URL (the origin values are still shown separately, labelled as origin-wide).
    out["field_origin_fallback"] = bool(_dict(data.get("loadingExperience")).get("origin_fallback"))
    if out["field_origin_fallback"]:
        out.update(field={}, field_available=False, field_overall=None, field_message=NO_FIELD_DATA)
    out["source"] = "psi_api"
    out["strategy"] = strategy
    return out


_lighthouse_slot = asyncio.Semaphore(1)


def lighthouse_path() -> str | None:
    return shutil.which("lighthouse")


async def run_local_lighthouse(url: str, strategy: str = "mobile", timeout_s: int = 180) -> dict:
    """Run the Lighthouse CLI if installed (``npm i -g lighthouse``; needs Chrome). Lab data only."""
    exe = lighthouse_path()
    if not exe:
        raise RuntimeError("Lighthouse CLI not found. Install Node.js and run: npm install -g lighthouse")
    s = get_settings()
    validate_url(url, s.allow_private_networks)
    parts = urlsplit(url)
    await resolve_and_check(parts.hostname or "", parts.port or (443 if parts.scheme == "https" else 80), s.allow_private_networks)
    # Chrome refuses to start as root without --no-sandbox (containers); everywhere else keep its sandbox on.
    flags = "--headless=new" + (" --no-sandbox" if hasattr(os, "geteuid") and os.geteuid() == 0 else "")
    args = [exe, url, "--output=json", "--quiet", f"--chrome-flags={flags}",
            "--only-categories=performance,accessibility,best-practices,seo"]
    if strategy == "desktop":
        args.append("--preset=desktop")
    async with _lighthouse_slot:  # a full Chrome per run: never more than one at a time
        proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        except TimeoutError:
            proc.kill()
            raise RuntimeError("Local Lighthouse run timed out") from None
    if proc.returncode != 0 or not stdout.strip():
        log.warning("lighthouse failed: %s", stderr.decode("utf-8", "replace")[-400:])
        raise RuntimeError("Lighthouse failed. See the server log for details.")
    report = json.loads(stdout)
    # Chrome follows redirects on its own: refuse results from a page that ended up somewhere non-public.
    final = report.get("finalDisplayedUrl") or report.get("finalUrl") or url
    validate_url(final, s.allow_private_networks)
    fparts = urlsplit(final)
    await resolve_and_check(fparts.hostname or "", fparts.port or (443 if fparts.scheme == "https" else 80), s.allow_private_networks)
    out = parse_lighthouse(report)
    out["source"] = "local_lighthouse"
    out["strategy"] = strategy
    return out
