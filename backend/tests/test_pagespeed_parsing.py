"""PageSpeed response parsing: every Lighthouse ``details`` shape, missing CrUX data and API error bodies."""
import httpx
import pytest

from app.integrations import pagespeed as psi
from app.integrations.pagespeed import NO_FIELD_DATA, parse_field, parse_lighthouse

# Shape returned by Lighthouse 12+ for document-latency-insight: ``items`` is a dict of named checks, not a list.
CHECKLIST_AUDIT = {
    "title": "Document request latency", "score": 0.5, "displayValue": "Est savings of 276 KiB", "metricSavings": {"LCP": 0, "FCP": 0},
    "details": {"type": "checklist", "items": {
        "noRedirects": {"value": True, "label": "Avoids redirects"},
        "usesCompression": {"value": False, "label": "No compression applied"},
        "serverResponseIsFast": {"value": True, "label": "Server responds quickly (observed 68 ms)"}},
        "debugData": {"type": "debugdata", "wastedBytes": 282441}},
}
NESTED_LIST_AUDIT = {
    "title": "Third parties", "score": 0.3, "details": {"type": "list", "items": [
        {"type": "table", "items": [{"entity": {"type": "link", "text": "Google Tag Manager", "url": "https://tagmanager.google.com"}, "totalBytes": 9000}]},
        {"type": "table", "items": [{"url": "https://cdn.example/a.js", "wastedBytes": 500, "wastedMs": "n/a"}]}]},
}


def _lhr(**audits):
    return {"lighthouseVersion": "12.8", "finalDisplayedUrl": "https://site.example/",
            "categories": {"performance": {"score": 0.33, "auditRefs": []}}, "audits": audits}


def test_checklist_items_dict_does_not_crash():
    out = parse_lighthouse(_lhr(**{"document-latency-insight": CHECKLIST_AUDIT}))
    rec = next(r for r in out["recommendations"] if r["id"] == "document-latency-insight")
    assert rec["items"] == [{"item": "No compression applied", "wasted_bytes": None, "wasted_ms": None, "total_bytes": None}]
    assert rec["display"] == "Est savings of 276 KiB" and rec["topic"] == "caching"
    assert out["parse_warnings"] == []


def test_nested_list_details_and_bad_numbers():
    rec = parse_lighthouse(_lhr(**{"third-parties-insight": NESTED_LIST_AUDIT}))["recommendations"][0]
    assert [i["item"] for i in rec["items"]] == ["https://tagmanager.google.com", "https://cdn.example/a.js"]
    assert rec["items"][1]["wasted_ms"] is None and rec["items"][1]["wasted_bytes"] == 500  # non-numeric value -> None, never 0


@pytest.mark.parametrize("lhr", [
    {"categories": None, "audits": None},
    {"categories": {"performance": {"score": "0.5"}, "seo": None}, "audits": {"x": None, "y": [], "z": {"score": 0.1, "details": "oops"}}},
    {"categories": {"seo": {"score": 1, "auditRefs": [None, {"id": "missing"}]}}, "audits": {"a": {"score": 0.2, "details": {"items": "text"}}}},
    {"runtimeError": "string not dict", "audits": {"largest-contentful-paint": {"numericValue": None}}},
])
def test_malformed_values_never_raise(lhr):
    out = parse_lighthouse(lhr, {"metrics": None})
    assert out["field"] == {} and out["field_message"] == NO_FIELD_DATA
    assert all(v is None or isinstance(v, int) for v in out["scores"].values())  # unreadable scores stay None, not 0


def test_no_crux_data_reports_message_not_zero():
    out = parse_lighthouse(_lhr(), {"initial_url": "https://site.example/"})  # what PSI returns for low-traffic pages
    assert out["field"] == {} and out["field_available"] is False and out["field_message"] == "No real-user field data available"
    assert parse_field(None) == {} and parse_field({"metrics": {"LARGEST_CONTENTFUL_PAINT_MS": {"percentile": None}}})["LCP"]["p75"] is None


def test_unreadable_audit_is_logged_and_reported(monkeypatch, caplog):
    real = psi._recommendation

    def boom(aid, a):
        if aid == "bad":
            raise TypeError("unexpected shape")
        return real(aid, a)
    monkeypatch.setattr(psi, "_recommendation", boom)
    out = parse_lighthouse(_lhr(bad={"score": 0.1}, **{"document-latency-insight": CHECKLIST_AUDIT}))
    assert out["parse_warnings"] == ["Audit 'bad' could not be read and was left out."]
    assert [r["id"] for r in out["recommendations"]] == ["document-latency-insight"]
    assert "could not parse audit bad" in caplog.text and "TypeError" in caplog.text  # traceback kept in the log


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.text = body if isinstance(body, str) else str(body)

    def json(self):
        if isinstance(self._body, str):
            raise ValueError("not json")
        return self._body


def _fake_get(resp):
    async def get(self, url, params=None):
        return resp
    return get


@pytest.mark.parametrize("strategy", ["mobile", "desktop"])
async def test_run_psi_full_response(monkeypatch, strategy):
    body = {"lighthouseResult": _lhr(**{"document-latency-insight": CHECKLIST_AUDIT}), "loadingExperience": {"initial_url": "x"},
            "originLoadingExperience": {"metrics": {"CUMULATIVE_LAYOUT_SHIFT_SCORE": {"percentile": 5, "category": "FAST"}}}}
    monkeypatch.setattr(httpx.AsyncClient, "get", _fake_get(_Resp(200, body)))
    out = await psi.run_psi("https://site.example/", strategy)
    assert out["strategy"] == strategy and out["scores"]["performance"] == 33
    assert out["field_message"] == NO_FIELD_DATA and out["origin_field"]["CLS"]["p75"] == 0.05


@pytest.mark.parametrize("status,body,expect", [
    (200, {"captchaResult": "CAPTCHA_NOT_NEEDED"}, "no Lighthouse result"),
    (200, "<html>", "no Lighthouse result"),
    (500, {"error": {"code": 500, "message": "Lighthouse returned error: FAILED_DOCUMENT_REQUEST"}}, "FAILED_DOCUMENT_REQUEST"),
    (400, ["not", "a", "dict"], "error 400"),
    (429, "<html>quota</html>", "Add a free API key"),
])
async def test_run_psi_errors_are_meaningful(monkeypatch, status, body, expect):
    monkeypatch.setattr(httpx.AsyncClient, "get", _fake_get(_Resp(status, body)))
    with pytest.raises(RuntimeError, match=expect):
        await psi.run_psi("https://site.example/", "mobile")


def test_api_run_handles_checklist_and_unexpected_errors(client, auth, monkeypatch, caplog):
    body = {"lighthouseResult": _lhr(**{"document-latency-insight": CHECKLIST_AUDIT}), "loadingExperience": {"initial_url": "x"}}
    monkeypatch.setattr(httpx.AsyncClient, "get", _fake_get(_Resp(200, body)))
    for strategy in ("mobile", "desktop"):
        r = client.post("/api/pagespeed/run", headers=auth, json={"url": "https://site.example/", "strategy": strategy})
        assert r.status_code == 200, r.text
        assert r.json()["field_message"] == NO_FIELD_DATA and r.json()["recommendations"][0]["items"][0]["item"] == "No compression applied"

    def broken(*a, **k):
        raise KeyError("lighthouseResult")
    monkeypatch.setattr(psi, "parse_lighthouse", broken)
    r = client.post("/api/pagespeed/run", headers=auth, json={"url": "https://site.example/"})
    assert r.status_code == 502 and "KeyError" in r.json()["detail"] and "server log" in r.json()["detail"]
    assert "PageSpeed run failed" in caplog.text


# ----------------------------------------------------------------------------- Lighthouse SEO score mapping
def _seo_lhr(seo_score, audits=None, refs=None):
    audits = audits if audits is not None else {
        "document-title": {"title": "Document has a `<title>` element", "score": 1, "scoreDisplayMode": "binary"},
        "meta-description": {"title": "Document does not have a meta description", "score": 0, "scoreDisplayMode": "binary",
                             "details": {"type": "table", "items": [{"node": {"snippet": "<head>"}}]}},
        "hreflang": {"title": "Document has a valid hreflang", "score": None, "scoreDisplayMode": "notApplicable"},
        "structured-data": {"title": "Structured data is valid", "score": None, "scoreDisplayMode": "manual"},
        "canonical": {"title": "Document has a valid rel=canonical", "score": None, "scoreDisplayMode": "error", "errorMessage": "boom"},
    }
    refs = refs if refs is not None else [{"id": k, "weight": 1} for k in audits]
    return {"lighthouseVersion": "12.8", "requestedUrl": "https://site.example/a", "finalDisplayedUrl": "https://site.example/a/",
            "fetchTime": "2026-12-01T10:00:00.000Z", "configSettings": {"formFactor": "desktop"},
            "categories": {"seo": {"title": "SEO", "score": seo_score, "auditRefs": refs},
                           "performance": {"title": "Performance", "score": 0.5, "auditRefs": []}},
            "audits": audits}


@pytest.mark.parametrize("raw,expected", [
    (1, 100), (1.0, 100), (0.92, 92), (0.5, 50), (0, 0), (0.0, 0),
    (0.125, 13), (0.785, 79), (0.995, 100), (0.004, 0), (0.29, 29), (0.57, 57),  # Lighthouse uses Math.round (half up)
    (None, None), ("0.9", None), (True, None),
])
def test_lighthouse_seo_score_mapping(raw, expected):
    assert psi.score_to_100(raw) == expected
    assert parse_lighthouse(_seo_lhr(raw))["scores"]["seo"] == expected


def test_scores_taken_from_api_unchanged_for_every_category():
    lhr = _seo_lhr(0.83)
    lhr["categories"].update({"accessibility": {"score": 0.71}, "best-practices": {"score": 1}})
    assert parse_lighthouse(lhr)["scores"] == {"seo": 83, "performance": 50, "accessibility": 71, "best-practices": 100}


def test_seo_category_lists_passed_failed_and_not_applicable_audits():
    out = parse_lighthouse(_seo_lhr(0.75))
    res = {a["id"]: a["result"] for a in out["category_audits"]["seo"]}
    assert res == {"document-title": "passed", "meta-description": "failed", "hreflang": "not_applicable",
                   "structured-data": "manual", "canonical": "error"}
    failed = next(a for a in out["category_audits"]["seo"] if a["id"] == "meta-description")
    assert failed["items"] == [{"item": "<head>", "wasted_bytes": None, "wasted_ms": None, "total_bytes": None}]
    assert next(a for a in out["category_audits"]["seo"] if a["id"] == "canonical")["error"] == "boom"
    assert out["category_titles"]["seo"] == "SEO"


def test_result_keeps_exact_url_device_and_timestamp():
    out = parse_lighthouse(_seo_lhr(1))
    assert out["requested_url"] == "https://site.example/a" and out["final_url"] == "https://site.example/a/"
    assert out["form_factor"] == "desktop" and out["fetch_time"] == "2026-12-01T10:00:00.000Z"


async def test_run_psi_maps_seo_score_and_metadata(monkeypatch):
    body = {"id": "https://site.example/a", "analysisUTCTimestamp": "2026-12-01T10:00:05.000Z", "lighthouseResult": _seo_lhr(0.92),
            "loadingExperience": {"id": "https://site.example/", "origin_fallback": True, "overall_category": "FAST",
                                  "metrics": {"LARGEST_CONTENTFUL_PAINT_MS": {"percentile": 1800, "category": "FAST"}}},
            "originLoadingExperience": {"metrics": {"LARGEST_CONTENTFUL_PAINT_MS": {"percentile": 1800, "category": "FAST"}}}}
    monkeypatch.setattr(httpx.AsyncClient, "get", _fake_get(_Resp(200, body)))
    out = await psi.run_psi("https://site.example/a", "desktop")
    assert out["scores"]["seo"] == 92 and out["strategy"] == "desktop" and out["analysis_utc"] == "2026-12-01T10:00:05.000Z"
    # origin data PSI substituted for the page is never presented as this URL's field data, and lab data never fills the gap
    assert out["field"] == {} and out["field_available"] is False and out["field_origin_fallback"] is True
    assert out["origin_field"]["LCP"]["p75"] == 1800


# ----------------------------------------------------------------------------- cross-check with the crawler
def _store_result(crawled, path, data, site=True):
    from app.db import session_scope
    from app.models import PageSpeedResult, Site
    with session_scope() as db:
        owner = db.get(Site, crawled["site"]["id"]).owner_id
        r = PageSpeedResult(site_id=crawled["site"]["id"] if site else None, owner_id=owner, url=crawled["base"] + path,
                            strategy="mobile", source="psi_api", data=data)
        db.add(r)
        db.flush()
        return r.id


def test_crosscheck_compares_lighthouse_with_crawler(client, auth, crawled):
    audits = {"document-title": {"title": "Has title", "score": 1, "scoreDisplayMode": "binary"},
              "meta-description": {"title": "Has description", "score": 1, "scoreDisplayMode": "binary"},
              "image-alt": {"title": "Alt", "score": None, "scoreDisplayMode": "notApplicable"},
              "is-crawlable": {"title": "Crawlable", "score": 1, "scoreDisplayMode": "binary"}}
    data = parse_lighthouse(_seo_lhr(1, audits))
    rid = _store_result(crawled, "/missing-title", data)
    r = client.get(f"/api/pagespeed/{rid}/crosscheck", headers=auth)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["available"] and out["page"]["url"].endswith("/missing-title")
    checks = {c["key"]: c for c in out["checks"]}
    # Lighthouse passed the title on this (simulated) test but the crawler's HTML has none: shown as a disagreement
    assert checks["title"]["lighthouse"]["result"] == "passed" and checks["title"]["crawler"]["ok"] is False
    assert checks["title"]["agreement"] == "differs"
    assert checks["image_alt"]["agreement"] == "not_compared"
    assert checks["headings"]["lighthouse"]["result"] == "not_run"
    # a pass on one URL is not a site-wide pass: the site-wide count comes from the crawl
    assert checks["title"]["site_wide"]["pages_affected"] >= 1 and checks["title"]["site_wide"]["pages_checked"] > 1
    assert checks["image_alt"]["site_wide"]["pages_affected"] >= 1


def test_crosscheck_old_result_and_unknown_site(client, auth, crawled):
    rid = _store_result(crawled, "/", {"scores": {"seo": 100}, "category_issues": {"seo": []}}, site=False)
    out = client.get(f"/api/pagespeed/{rid}/crosscheck", headers=auth).json()
    assert out["site"]["id"] == crawled["site"]["id"]  # matched by host
    assert all(c["lighthouse"]["result"] == "unknown" for c in out["checks"])  # older results never assumed to pass
    assert client.get("/api/pagespeed/999999/crosscheck", headers=auth).status_code == 404


def test_site_seo_overview_is_separate_and_labelled(client, auth, crawled):
    out = client.get(f"/api/sites/{crawled['site']['id']}/seo-overview", headers=auth).json()
    assert out["technical"]["score"] is not None and out["technical"]["crawl_id"] is not None
    assert out["content"]["score"] is None  # no content score is computed: never invented
    assert out["content"]["issues"] >= 1
    assert out["keywords"]["has_data"] in (True, False)
    assert {c["key"] for c in out["site_wide_checks"]} == {"title", "meta_description", "headings", "image_alt", "indexing", "canonical"}
    assert all(t["url"] for t in out["lighthouse"]["tests"])
