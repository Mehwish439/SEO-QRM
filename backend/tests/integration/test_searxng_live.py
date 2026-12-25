"""Live SearXNG integration suite: real HTTP requests, real results. Never part of the normal (offline) run.

Run it explicitly:

    SERP_INTEGRATION_TESTS=1 SEARXNG_URL=http://127.0.0.1:8888 .venv/Scripts/python.exe -m pytest -q -s -p no:cacheprovider tests/integration

Optional: SERP_INTEGRATION_VERIFY=1 also fetches the top candidate websites (read-only GETs through the SSRF-safe fetcher) to
verify them; SERP_INTEGRATION_REPORT=<path> writes the JSON report there. If SearXNG cannot be reached the tests are skipped with an
infrastructure reason (set SERP_INTEGRATION_REQUIRED=1 to make that a failure). Nothing is written to the database.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import httpx
import pytest

from app.serp import analyzer, relevance
from app.services import competitors as comp

ENABLED = os.environ.get("SERP_INTEGRATION_TESTS") == "1"
URL = (os.environ.get("SEARXNG_URL") or "http://127.0.0.1:8888").rstrip("/")
CFG = {"provider": "searxng", "searxng_url": URL}
# the market and services exactly as a saved market (us / en / IL / Chicago / city) and detected services would produce them
MARKET = {"country": "us", "lang": "en", "region": "IL", "region_name": "Illinois", "city": "chicago"}
QUERIES = [("seo agency chicago", "SEO"), ("ppc management chicago il", "PPC Management"),
           ("digital marketing agency chicago", "Digital Marketing"), ("web design company chicago", "Web Design")]
REPORT: dict = {"searxng_url": URL, "queries": [], "started_at": time.strftime("%Y-%m-%dT%H:%M:%S")}

pytestmark = pytest.mark.skipif(not ENABLED, reason="live SERP integration tests are off (set SERP_INTEGRATION_TESTS=1 to run them)")


def _infrastructure(reason: str):
    msg = f"INFRASTRUCTURE: {reason}"
    if os.environ.get("SERP_INTEGRATION_REQUIRED") == "1":
        pytest.fail(msg)
    pytest.skip(msg)


@pytest.fixture(scope="module", autouse=True)
def _reachable():
    try:
        r = httpx.get(f"{URL}/search", params={"q": "chicago", "format": "json"}, timeout=20)
    except httpx.HTTPError as exc:
        _infrastructure(f"SearXNG at {URL} is not reachable ({type(exc).__name__}: {exc})")
    if r.status_code == 403:
        _infrastructure(f"SearXNG at {URL} answered 403: the JSON format is disabled in its settings.yml (search.formats)")
    if r.status_code != 200:
        _infrastructure(f"SearXNG at {URL} answered HTTP {r.status_code}")
    analyzer.clear_cache()
    yield
    path = os.environ.get("SERP_INTEGRATION_REPORT")
    REPORT["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    REPORT["provider_health"] = analyzer.health("searxng")
    if path:
        Path(path).write_text(json.dumps(REPORT, indent=2, default=str), encoding="utf-8")
    print("\n=== SearXNG live report ===")
    for q in REPORT["queries"]:
        print(f"{q['query']!r}: status={q['status']} raw={q.get('raw')} kept={q.get('kept')} rejected_urls={q.get('rejected_urls')} "
              f"qualified={q.get('qualified')} engines_ok={q.get('engines_answered')} engines_failed={q.get('engines_failed')} ms={q.get('ms')}"
              + (f" error={q.get('error')}" if q.get("error") else ""))
    if "verification" in REPORT:
        v = REPORT["verification"]
        print(f"verification: candidates={v['candidates']} verified={v['verified']} rejected={v['rejected']} directories={v['directories']}")


def test_searxng_answers_valid_json_over_http():
    r = httpx.get(f"{URL}/search", params={"q": "seo agency chicago", "format": "json", "language": "en-US"}, timeout=30)
    assert r.status_code == 200 and "json" in r.headers.get("content-type", "")
    data = r.json()
    assert isinstance(data, dict) and isinstance(data.get("results"), list)
    REPORT["raw_probe"] = {"results": len(data["results"]), "unresponsive_engines": data.get("unresponsive_engines")}


async def test_chicago_queries_through_the_provider_pipeline():
    answered = 0
    for query, service in QUERIES:
        row: dict = {"query": query, "service": service}
        t0 = time.monotonic()
        try:
            out = await analyzer.search(CFG, query, MARKET["country"], MARKET["lang"], use_cache=False)
        except analyzer.SerpError as exc:
            row.update(status="failed", error_kind=exc.kind, error=str(exc)[:300], ms=round((time.monotonic() - t0) * 1000))
            REPORT["queries"].append(row)
            if exc.kind in ("rate_limited", "cooling_down", "suspended"):
                break  # never hammer a rate-limited provider
            continue
        # every kept URL is a clean, public http(s) URL; every dropped one has a reason
        for r in out["results"]:
            assert analyzer.url_problem(r["url"], public_only=True) is None, r["url"]
            assert r["domain"] and r["retrieved_at"]
        assert all(x.get("reason") for x in out["rejected_results"])
        ctx = relevance.context(query, services=[service], places=[MARKET["city"]], region=MARKET["region"], region_name=MARKET["region_name"],
                                country="us", country_name="United States", lang="en", intent="commercial")
        checked = relevance.evaluate_all(out["results"], ctx)
        qualified = [r for r in checked if r["relevance_check"]["qualified"]]
        row.update(status=out["status"], raw=out.get("raw_count"), kept=len(out["results"]), rejected_urls=len(out["rejected_results"]),
                   qualified=len(qualified), engines_answered=out.get("engines_answered"),
                   engines_failed=[f"{e['engine']} ({e['reason']})" for e in out.get("engines_failed") or []],
                   ms=out.get("execution_ms"), http_status=out.get("http_status"),
                   unwrapped=sum(1 for r in out["results"] if r.get("unwrapped_from")),
                   categories={c: sum(1 for r in checked if r["relevance_check"]["category"] == c) for c in
                               {r["relevance_check"]["category"] for r in checked}},
                   results=[{"url": r["url"], "title": r["title"][:120], "source": r.get("source"),
                             "category": r["relevance_check"]["category"], "score": r["relevance_check"]["score"]} for r in checked],
                   rejected=[{"url": x["url"][:200], "reason": x["reason"]} for x in out["rejected_results"][:20]])
        REPORT["queries"].append(row)
        answered += bool(out["results"])
    if not answered:
        failures = "; ".join(f"{q['query']}: {q.get('error') or q.get('status')}" for q in REPORT["queries"])
        _infrastructure(f"SearXNG answered, but no Chicago query returned results (all engines failed or empty): {failures}")
    assert answered >= 1


@pytest.mark.skipif(os.environ.get("SERP_INTEGRATION_VERIFY") != "1", reason="website verification is off (set SERP_INTEGRATION_VERIFY=1)")
async def test_candidates_are_verified_on_their_own_websites():
    searched = {q["query"]: [{"position": i + 1, "url": r["url"], "title": r["title"]} for i, r in enumerate(q["results"])]
                for q in REPORT["queries"] if q.get("results")}
    if not searched:
        pytest.skip("INFRASTRUCTURE: no live results to verify (see the previous test)")
    inp = {"services": ["SEO", "PPC Management", "Digital Marketing", "Web Design"], "places": ["chicago"], "cities": ["chicago"],
           "regions": ["IL"], "region": "IL", "region_name": "Illinois", "country": "us", "country_name": "United States", "country_level": False,
           "audience": [], "market_label": "Chicago (United States)"}
    meta = {q: {"service": s} for q, s in QUERIES}
    res = await comp.discover(searched, "example-own-site.invalid", inp, set(), max_candidates=8, query_meta=meta)
    REPORT["verification"] = {
        "candidates": len(res["competitors"]) + len(res["unverified"]), "verified": len(res["competitors"]), "rejected": len(res["unverified"]),
        "directories": sum(1 for s in res["sources"] if s.get("classification") == "directory"),
        "competitors": [{"domain": c["domain"], "category": c["category"], "location": c["location"], "services": c["services_in_common"],
                         "evidence_pages": c["evidence_pages"][:3]} for c in res["competitors"]],
        "not_counted": [{"domain": u["domain"], "classification": u["classification"], "reason": u["reason"]} for u in res["unverified"]]}
    for c in res["competitors"]:  # a verified competitor always carries website evidence for its services and location
        assert c["evidence"]["services"] and c["evidence"]["location"]["match"] and c["evidence_pages"]
