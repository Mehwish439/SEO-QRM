"""Competitor discovery audit: engine-level partial answers (SearXNG engines blocked by a CAPTCHA or timing out while others answer)
no longer freeze the saved competitor list, the gap report's location pages are recognised in every market (no hardcoded city),
and one project's market never reaches another project's searches. Mocked search and fetches only: no live engine or website."""
from __future__ import annotations

from app.api import keyword_agent as ka
from app.db import session_scope
from app.models import Competitor
from app.services import competitors as comp
from app.services import gap_report
from tests.test_competitor_real_discovery import _mkt, _run


def _engine_partial(urls):
    """Every search answers with results from the working engines while CAPTCHA / timeout engines fail (the live SearXNG state)."""
    async def search(cfg, q, country="us", lang="en", num=10):
        return {"results": [{"position": i + 1, "url": u, "title": f"{q} - result", "snippet": "SEO agency in Chicago"} for i, u in enumerate(urls)],
                "raw_count": len(urls), "engines_answered": ["bing", "google cse"], "partial": True, "http_status": 200, "execution_ms": 5,
                "engines_failed": [{"engine": "duckduckgo", "reason": "CAPTCHA"}, {"engine": "mojeek", "reason": "timeout"}]}
    return search


URLS = ["https://loopseo.com/seo", "https://prairiemarketing.com/", "https://nowhereseo.com/", "https://chicagobakery.com/",
        "https://www.yelp.com/search?seo"]


# ------------------------------------------------------------------------------------------------ completeness of a run
def test_searches_answered_by_the_working_engines_make_a_complete_run(monkeypatch):
    (disc, _s, block), warnings = _run(monkeypatch, search=_engine_partial(URLS))
    ps = block["provider_status"]
    assert block["status"] == "ran" and disc["competitors"]
    assert ps["searches_failed"] == 0 and ps["searches_empty"] == 0 and ps["partial"] is True  # still reported, for transparency
    assert ps["engines_unavailable"] == ["duckduckgo", "mojeek"]
    assert ka.run_complete(ps) is True
    assert not any("failed" in w for w in warnings)


def test_failed_or_empty_searches_still_keep_earlier_competitors():
    assert ka.run_complete({"searches_failed": 1, "searches_empty": 0}) is False
    assert ka.run_complete({"searches_failed": 0, "searches_empty": 2}) is False
    assert ka.run_complete({"searches_ok": 5, "searches_failed": 0, "searches_empty": 0, "partial": True}) is True
    assert ka.run_complete(None) is True and ka.run_complete({}) is True


def _site(client, auth, name: str, url: str) -> int:
    r = client.post("/api/sites", headers=auth, json={"name": name, "url": url})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_blocked_engines_no_longer_freeze_a_full_competitor_list(client, auth, monkeypatch):
    """Ten active competitors from an earlier run and a new run whose searches all succeed through the working engines. Without the
    owner's selection nothing is retired (one run is no evidence) and the limit is reported; once the owner selects the unconfirmed
    ones for retirement, the new verified competitors fit (the retired rows are kept, never deleted)."""
    (disc, _s, block), _w = _run(monkeypatch, search=_engine_partial(URLS))
    assert ka.run_complete(block["provider_status"]) is True
    sid = _site(client, auth, "Frozen list", "https://frozen-list-example.com/")
    with session_scope() as db:
        for i in range(10):
            db.add(Competitor(site_id=sid, name=f"old{i}", url=f"https://old{i}.example/", domain=f"old{i}.example", source="keyword_research",
                              kind="Direct", details={"status": "active", "discovery_version": comp.DISCOVERY_VERSION}))
        db.add(Competitor(site_id=sid, name="mine", url="https://mine.example/", domain="mine.example", source="keyword_research", kind="Direct",
                          details={"status": "active", "discovery_version": comp.DISCOVERY_VERSION, "decision": "kept"}))
        db.flush()
        merge_only = comp.refresh_saved(db, sid, disc, set(), complete=True)
        assert merge_only["no_longer_active"] == 0 and merge_only["not_saved_limit_10"] >= 1
        assert sum(comp.is_active(c) for c in db.query(Competitor).filter(Competitor.site_id == sid)) == 11  # no active one added
        olds = {f"old{i}.example" for i in range(10)}
        out = comp.refresh_saved(db, sid, disc, set(), complete=True, retire=olds | {"mine.example"})
        rows = {c.domain: c for c in db.query(Competitor).filter(Competitor.site_id == sid)}
        assert out["saved"] >= 1 and out["no_longer_active"] == 10 and out["not_saved_limit_10"] == 0
        assert comp.is_active(rows["loopseo.com"]) and len(rows) == 11 + merge_only["saved"] + out["saved"]  # nothing deleted
        assert not any(comp.is_active(rows[d]) for d in olds)
        assert comp.is_active(rows["mine.example"])  # kept by the owner: never retired, even when named
        db.rollback()


# ------------------------------------------------------------------------------------------------ market isolation
def test_two_projects_run_one_after_the_other_never_share_a_market(monkeypatch):
    seen: list[str] = []

    def recording(urls):
        inner = _engine_partial(urls)

        async def search(cfg, q, country="us", lang="en", num=10):
            seen.append(f"{country}|{q}")
            return await inner(cfg, q, country, lang, num)
        return search

    leeds = _mkt(saved={"country": "gb", "lang": "en", "cities": ["Leeds"], "coverage": "city"}, country="gb")
    (_d, a, block_a), _w = _run(monkeypatch, mkt=leeds, search=recording(URLS))
    first = list(seen)
    seen.clear()
    (_d, b, block_b), _w = _run(monkeypatch, search=recording(URLS))  # the Chicago project
    assert a and b and all("leeds" in q and "chicago" not in q for q in a) and all("chicago" in q and "leeds" not in q for q in b)
    assert all(s.startswith("gb|") for s in first) and all(s.startswith("us|") for s in seen)
    assert block_a["target_market"]["country"] == "gb" and block_b["target_market"]["country"] == "us"


def test_no_saved_location_is_reported_instead_of_invented(monkeypatch):
    calls: list[str] = []

    async def search(cfg, q, country="us", lang="en", num=10):
        calls.append(q)
        return {"results": [], "raw_count": 0}
    (disc, searched, block), _w = _run(monkeypatch, mkt=_mkt(saved={}), search=search)
    assert block["status"] == "needs_input" and searched == {} and calls == [] and disc["competitors"] == []
    assert block["missing"] and any("market" in m.lower() for m in block["missing"])


# ------------------------------------------------------------------------------------------------ gap report location pages
def _is_location(path: str) -> bool:
    pat = next(p for k, _l, p in gap_report.PAGE_TYPES if k == "locations")
    return gap_report._has_type(path, pat)  # noqa: SLF001


def test_location_pages_are_recognised_in_every_market_not_one_city():
    for path in ("/seo-toronto/", "/web-design-lahore/", "/plumber-st-louis-mo/", "/seo-karachi/", "/web-design-chicago-il/",
                 "/ppc-new-york-city/", "/dentist-calgary/", "/locations/", "/service-areas/"):
        assert _is_location(path), path
    for path in ("/blog/how-to-seo/", "/services/seo/", "/web-design-mobile/", "/about-us/", "/web-design-il/", "/case-studies/"):
        assert not _is_location(path), path
