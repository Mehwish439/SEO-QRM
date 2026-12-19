"""Google Trends intelligence: Trending Now RSS per project country, cache and refresh schedule, deduplication, relevance checks
(word match, then AI validated against the facts), Stage 2/3 evidence and project isolation. No network: the feed and the AI are faked."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

import pytest

from app.datasources.base import Item, SourceError
from app.datasources.google_trends import GoogleTrends
from app.db import session_scope
from app.models import AiRun, DataSourceItem, Setting, Site, utcnow
from app.services import market as market_service
from app.services import trends_intel as ti
from tests.test_page_report import _setup
from tests.test_qrm import new_user

HT = "https://trends.google.com/trending/rss"
RSS = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:ht="{HT}" version="2.0"><channel><title>Daily Search Trends</title>
<item><title>ppc management agency</title><ht:approx_traffic>500+</ht:approx_traffic><pubDate>Fri, 18 Dec 2026 06:20:00 -0800</pubDate>
  <ht:news_item><ht:news_item_title>Agencies change PPC management for Google Ads</ht:news_item_title><ht:news_item_url>https://news.test/a</ht:news_item_url>
  <ht:news_item_source>News Test</ht:news_item_source></ht:news_item></item>
<item><title>famous singer tour</title><ht:approx_traffic>1M+</ht:approx_traffic><pubDate>Fri, 18 Dec 2026 05:00:00 -0800</pubDate></item>
</channel></rss>""".encode()


def _items(geo="US", terms=(("ppc management agency", "500+"), ("famous singer tour", "1M+"))):
    when = datetime(2026, 12, 18, 14, 0)
    return [Item(metric="trending_search", term=t, value=None, value_label=v, geo=geo, observed_at=when,
                 raw={"news": [{"title": "Agencies change PPC management for Google Ads", "url": "https://news.test/a", "source": "N"}] if "ppc" in t else []})
            for t, v in terms]


def _feed(monkeypatch, calls: list, items=None, fail: Exception | None = None):
    async def fetch(self, config, creds):
        calls.append(config["country"])
        if fail:
            raise fail
        return {"method": "rss", "url": "x", "xml": RSS}
    monkeypatch.setattr(GoogleTrends, "fetch", fetch)
    if items is not None:
        monkeypatch.setattr(GoogleTrends, "normalize", lambda self, raw, cfg: items(cfg["country"]))


def _fake_ai(monkeypatch, reply: dict | str, sent: list):
    from app.ai_providers import manager, providers

    def resolve(db, user, task, provider=None, model=None):
        return {"provider": "openai", "model": "gpt-test", "api_key": "sk-secret-test", "_task": task, "_owner_id": user.id}

    async def chat(cfg, system, prompt, max_tokens=2048):
        sent.append(prompt)
        return reply if isinstance(reply, str) else json.dumps(reply)
    monkeypatch.setattr(manager, "resolve", resolve)
    monkeypatch.setattr(providers, "chat", chat)


# ============================================================================ feed: parsing, countries, failures, cache, schedule, dedupe
def test_rss_parsing_keeps_traffic_time_news_and_source():
    p = GoogleTrends()
    items = p.normalize({"method": "rss", "xml": RSS, "url": "u"}, {"country": "GB"})
    first = items[0]
    assert [i.term for i in items] == ["ppc management agency", "famous singer tour"]
    assert first.value_label == "500+" and first.value == 500 and first.geo == "GB" and first.observed_at == datetime(2026, 12, 18, 14, 20)
    assert first.raw["news"][0]["url"] == "https://news.test/a" and items[1].raw["news"] == []
    with pytest.raises(SourceError):
        p.normalize({"method": "rss", "xml": b"<html>not rss", "url": "u"}, {"country": "US"})


def test_country_comes_from_each_project_market(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "tr-geo@example.com")
    assert ti.norm_geo("uk") == "GB" and ti.norm_geo("pk") == "PK" and ti.norm_geo(None) == "US"
    p = GoogleTrends()
    for geo in ("US", "GB", "CA", "PK", "IN"):
        assert p.rss_url({"country": geo}).endswith(f"geo={geo}")
    with session_scope() as db:
        s = db.get(Site, site["id"])
        assert ti.geo_for(db, s)["geo"] == "US"  # no evidence: the market's assumed default
        market_service.save(db, s, "pk", "en", None)
        assert ti.geo_for(db, s)["geo"] == "PK"


def test_refresh_caches_dedupes_and_schedules(client, fixture_site, monkeypatch):
    calls: list = []
    _feed(monkeypatch, calls)
    r = asyncio.run(ti.refresh("GB", force=True))
    assert r["ok"] and r["new"] == 2 and calls == ["GB"]
    with session_scope() as db:
        st = ti.feed_state(db, "GB")
        assert st["last_success_at"] and st["failures"] == 0 and not ti.is_due(db, "GB")
        assert datetime.fromisoformat(st["next_refresh_at"]) - datetime.fromisoformat(st["last_success_at"]) == timedelta(minutes=30)
        st["last_attempt_at"] = (utcnow() - timedelta(minutes=10)).isoformat()
        st["next_refresh_at"] = (utcnow() - timedelta(minutes=1)).isoformat()
        db.get(Setting, "trends_feed:GB").value = st
    assert asyncio.run(ti.refresh("GB"))["seen_again"] == 2  # due again: same trends are updated, never stored twice
    with session_scope() as db:
        rows = db.query(DataSourceItem).filter(DataSourceItem.source_key == "google_trends_rss:GB").all()
        assert len(rows) == 2 and all(r.raw["source"] == ti.SOURCE and r.raw["first_seen"] and r.raw["last_seen"] for r in rows)
    assert "skipped" in asyncio.run(ti.refresh("GB", force=True))  # a manual refresh within 5 minutes uses the cache
    assert asyncio.run(ti.refresh("GB"))["skipped"] == "Not due yet." and calls == ["GB", "GB"]


def test_feed_failure_is_recorded_with_backoff_and_pages_still_work(client, fixture_site, monkeypatch):
    h, site, u = _setup(client, fixture_site, "tr-fail@example.com")
    calls: list = []
    _feed(monkeypatch, calls, fail=SourceError("The service is rate-limiting requests (HTTP 429). Try again later."))
    r = asyncio.run(ti.refresh("CA", force=True))
    assert r["ok"] is False and "429" in r["error"]
    with session_scope() as db:
        st = ti.feed_state(db, "CA")
        assert st["failures"] == 1 and "429" in st["last_error"] and st.get("last_success_at") is None
        assert datetime.fromisoformat(st["next_refresh_at"]) - datetime.fromisoformat(st["last_attempt_at"]) == timedelta(minutes=60)
    v = client.get(f"/api/sites/{site['id']}/trends", headers=h)
    assert v.status_code == 200 and v.json()["latest"] == [] and v.json()["feed"]["status"] in ("not_fetched", "error")


def test_dashboard_reads_the_cache_and_never_fetches(client, fixture_site, monkeypatch):
    h, site, u = _setup(client, fixture_site, "tr-cache@example.com")
    calls: list = []
    _feed(monkeypatch, calls)
    v = client.get(f"/api/sites/{site['id']}/trends", headers=h).json()
    assert calls == []  # rendering the dashboard never hits the feed
    assert v["keyword_interest"]["available"] is False and "closed alpha" in v["keyword_interest"]["reason"]
    assert "not search volume" in v["limits"] and v["market"]["geo"] == "US"


# ============================================================================ relevance: business words first, AI validated
def test_only_business_related_trends_go_to_the_ai_and_answers_are_validated(client, fixture_site, monkeypatch):
    h, site, u = _setup(client, fixture_site, "tr-ai@example.com")
    with session_scope() as db:
        ti.store(db, "US", _items())
    sent: list = []
    _fake_ai(monkeypatch, {"trends": [
        {"term": "ppc management agency", "relevant": True, "why": "Matches the PPC management page and the query “ppc management chicago”.",
         "related_service": None, "page_url": u["ppc"], "opportunity": "improve_page", "target_keyword": "ppc management agency",
         "priority": "high", "confidence": "medium"},
        {"term": "famous singer tour", "relevant": True, "why": "Popular.", "opportunity": "new_content", "priority": "high", "confidence": "high"},
        {"term": "invented trend", "relevant": True, "why": "x", "opportunity": "new_content"}]}, sent)
    res = asyncio.run(ti.analyse(site["id"]))
    assert res["new_trends"] == 2 and res["candidates"] == 1 and res["ai"]["used"] and res["ai"]["dropped"] == 2
    assert "famous singer tour" not in sent[0] and "ppc management agency" in sent[0]  # popularity alone never reaches the AI
    with session_scope() as db:
        s = db.get(Site, site["id"])
        rel = ti.relevant(db, s)
        assert [r["term"] for r in rel] == ["ppc management agency"]
        assert rel[0]["method"] == "ai" and rel[0]["page"] == u["ppc"] and rel[0]["opportunity"] == "improve_page" and rel[0]["evidence"]
        other = (db.get(Setting, f"trends_analysis:{site['id']}").value["analysed"])["US|famous singer tour"]
        assert other["relevant"] is False and other["method"] == "rules"
        run = db.query(AiRun).filter(AiRun.run_uid == res["ai"]["run_uid"]).one()
        assert run.task == "trends_analysis" and run.prompt_version == "trend_relevance/v1" and run.validation["checks"]["no_unsupported_claims"] is False
    again = asyncio.run(ti.analyse(site["id"]))
    assert again["new_trends"] == 0 and len(sent) == 1  # each trend is analysed once per project: no repeated AI calls


def test_ai_cannot_point_to_another_project_or_add_numbers(client, fixture_site, monkeypatch):
    h, site, u = _setup(client, fixture_site, "tr-ai2@example.com")
    with session_scope() as db:
        ti.store(db, "US", _items(terms=(("ppc management agency", "500+"),)))
    _fake_ai(monkeypatch, {"trends": [{"term": "ppc management agency", "relevant": True, "why": "Searches grew 340% this week.",
                                       "page_url": "https://other.test/x", "opportunity": "improve_page"}]}, [])
    res = asyncio.run(ti.analyse(site["id"]))
    assert res["ai"]["dropped"] == 1  # an invented figure: the answer is dropped and the word match is kept
    with session_scope() as db:
        r = db.get(Setting, f"trends_analysis:{site['id']}").value["analysed"]["US|ppc management agency"]
        assert r["method"] == "rules" and r["page"] is None and "340" not in r["why"]


def test_privacy_refusal_means_word_match_only(client, fixture_site, monkeypatch):
    from app.ai_providers import manager, providers
    from app.ai_providers.errors import AIConfigError
    h, site, u = _setup(client, fixture_site, "tr-priv@example.com")
    with session_scope() as db:
        ti.store(db, "US", _items())

    def refuse(*a, **k):
        raise AIConfigError("Privacy settings do not allow sending website data to hosted AI providers.")
    sent = []
    monkeypatch.setattr(manager, "resolve", refuse)
    monkeypatch.setattr(providers, "chat", lambda *a, **k: sent.append(1))
    res = asyncio.run(ti.analyse(site["id"]))
    assert res["ai"]["used"] is False and "Privacy" in res["ai"]["reason"] and not sent
    with session_scope() as db:
        rel = ti.relevant(db, db.get(Site, site["id"]))
        assert rel and rel[0]["method"] == "rules" and rel[0]["confidence"] == "low" and "not checked by AI" in rel[0]["note"]


# ============================================================================ Stage 3, scores, isolation, settings
def test_trends_feed_stage3_as_one_signal_and_never_change_scores(client, fixture_site, monkeypatch):
    h, site, u = _setup(client, fixture_site, "tr-s3@example.com")
    before_scores = client.get(f"/api/sites/{site['id']}/seo-scores", headers=h).json()["scores"]
    plan0 = client.get(f"/api/sites/{site['id']}/growth-plan", headers=h).json()
    with session_scope() as db:
        ti.store(db, "US", _items(terms=(("ppc management chicago", "200+"),)))
    _fake_ai(monkeypatch, {"trends": [{"term": "ppc management chicago", "relevant": True, "why": "Matches the PPC management page.",
                                       "page_url": u["ppc"], "opportunity": "improve_page", "target_keyword": "ppc management chicago",
                                       "priority": "high", "confidence": "medium"}]}, [])
    asyncio.run(ti.analyse(site["id"]))
    plan = client.get(f"/api/sites/{site['id']}/growth-plan", headers=h).json()
    tr = plan["sections"]["trends"]
    assert tr["items"][0]["term"] == "ppc management chicago" and tr["items"][0]["suggested_window"] == "1-30" and tr["items"][0]["in_roadmap"]
    assert "Not available" in tr["seasonality"] and "closed alpha" in tr["keyword_interest"]
    t0 = {t["id"]: t for t in plan0["sections"]["roadmap"]["tasks"]}
    hit = [t for t in plan["sections"]["roadmap"]["tasks"] if t.get("trend_evidence")]
    assert hit and all(t["score"] - t0[t["id"]]["score"] <= 5 for t in hit if t["id"] in t0)
    assert all("trending now in US" in t["why_now"] and t["why_now"].startswith("Ranked by") for t in hit)
    assert client.get(f"/api/sites/{site['id']}/seo-scores", headers=h).json()["scores"] == before_scores  # trends never change the scores


def test_projects_are_isolated(client, fixture_site, monkeypatch):
    h, site, u = _setup(client, fixture_site, "tr-iso@example.com")
    h2, site2, u2 = _setup(client, fixture_site, "tr-iso2@example.com")
    with session_scope() as db:
        market_service.save(db, db.get(Site, site2["id"]), "nz", "en", None)
        ti.store(db, "US", _items(terms=(("ppc management agency", "500+"),)))
        ti.store(db, "NZ", _items("NZ", terms=(("seo services nz", "200+"),)))
    _fake_ai(monkeypatch, "not json", [])
    asyncio.run(ti.analyse(site["id"]))
    asyncio.run(ti.analyse(site2["id"]))
    a = client.get(f"/api/sites/{site['id']}/trends", headers=h).json()
    b = client.get(f"/api/sites/{site2['id']}/trends", headers=h2).json()
    ta, tb = {t["term"] for t in a["latest"]}, {t["term"] for t in b["latest"]}
    assert a["market"]["geo"] == "US" and b["market"]["geo"] == "NZ"
    assert "ppc management agency" in ta and "seo services nz" not in ta and tb == {"seo services nz"}  # each project sees only its country
    assert a["ai"]["used"] is False and "expected format" in a["ai"]["reason"]  # a bad AI reply: word matching only, nothing invented
    assert client.get(f"/api/sites/{site['id']}/trends", headers=h2).status_code == 404
    assert client.post(f"/api/sites/{site['id']}/trends/refresh", headers=h2).status_code == 404
    with session_scope() as db:  # a deleted project's analysis never reaches a new project with the same id
        row = db.get(Setting, f"trends_analysis:{site['id']}")
        row.value = {**row.value, "site_created_at": "2020-01-01T00:00:00"}
    with session_scope() as db:
        assert ti.relevant(db, db.get(Site, site["id"])) == []


def test_schedule_settings_are_admin_only_and_bounded(client):
    from app.models import User
    admin = new_user(client, "tr-admin@example.com")
    other = new_user(client, "tr-user@example.com")
    with session_scope() as db:  # make this test's own account the administrator (independent of test order)
        db.query(User).filter(User.email == "tr-admin@example.com").one().is_admin = True
        db.query(User).filter(User.email == "tr-user@example.com").one().is_admin = False
    assert client.get("/api/trends/settings", headers=other).status_code == 403
    assert client.put("/api/trends/settings", headers=admin, json={"rss_minutes": 5}).status_code == 422
    r = client.put("/api/trends/settings", headers=admin, json={"rss_minutes": 60, "ai_analysis": False})
    assert r.status_code == 200 and r.json() == {"rss_minutes": 60, "ai_analysis": False, "ai_candidates": 15}
    client.put("/api/trends/settings", headers=admin, json={"rss_minutes": 30, "ai_analysis": True})


def test_background_tick_refreshes_due_countries_and_analyses(client, fixture_site, monkeypatch):
    h, site, u = _setup(client, fixture_site, "tr-tick@example.com")
    calls: list = []
    _feed(monkeypatch, calls, items=lambda geo: _items(geo, terms=(("ppc management agency", "500+"),)))
    with session_scope() as db:
        for row in db.query(Setting).filter(Setting.key.like("trends_feed:%")):
            row.value = {**row.value, "next_refresh_at": (utcnow() - timedelta(minutes=1)).isoformat(), "last_attempt_at": None}
    from app.ai_providers import manager
    from app.ai_providers.errors import AIConfigError
    monkeypatch.setattr(manager, "resolve", lambda *a, **k: (_ for _ in ()).throw(AIConfigError("no provider")))
    out = asyncio.run(ti.run_due())
    assert "US" in calls and any(o.get("site_id") == site["id"] and o["relevant"] >= 1 for o in out)
    n = len(calls)
    asyncio.run(ti.run_due())
    assert len(calls) == n  # nothing is due: no fetch
