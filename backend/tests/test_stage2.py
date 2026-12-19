"""Stage 2: keyword research and SEO strategy engine (market, Business Profile, six intent classes, page mapping, explainable score,
opportunity categories, the ranked plan, AI validation, isolation and the guarantee that nothing is published)."""
from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta

import pytest

from tests.conftest import wait_for_job


def _user(client, email: str) -> dict:
    r = client.post("/api/auth/register", json={"email": email, "password": "member password 123"})
    if r.status_code == 409:
        r = client.post("/api/auth/login", json={"email": email, "password": "member password 123"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _row(kw: str, **k) -> dict:
    base = {"keyword": kw, "off_topic": False, "volume": None, "gsc": None, "gsc_pages": [], "competitor_pages": {}, "difficulty": None,
            "trend": None, "declining": False, "target_url": None, "service_match": None, "cluster": None, "score": 50, "sources": []}
    return base | k


def _cls(kw: str, places=(), brand=False, serp=None, ai_intent=None, service=None):
    from app.keywords import research
    from app.keywords import strategy as st
    return st.classify(kw, rules=research.intent_labels(kw, places), brand=brand, serp=serp, ai_intent=ai_intent, service=service, places=places)


# ============================================================================ intent
def test_six_intent_classes_with_evidence_and_uncertainty():
    assert _cls("qualityresource", brand=True)["class"] == "branded"
    assert _cls("how does acupuncture work")["class"] == "informational"
    assert _cls("best acupuncture clinics reviews")["class"] == "commercial_investigation"
    assert _cls("buy acupuncture needles price")["class"] == "transactional"
    springfield = _cls("acupuncture clinic springfield", places=("springfield",))
    assert springfield["class"] == "local_commercial" and springfield["other_places"] == []
    near = _cls("acupuncture near me")
    assert near["class"] == "local_commercial"
    # a place that is not the project's: still local, but flagged, never treated as a confirmed service area
    away = _cls("acupuncture clinic houston", places=("springfield",))
    assert away["class"] == "local_commercial" and away["other_places"] == ["houston"] and any("not in your market" in e["signal"] for e in away["evidence"])
    # wording alone is not enough: results dominated by one site make it navigational, and the conflict is flagged
    serp = {"intent": "navigational", "confidence": 0.7, "explanation": "one domain holds most results"}
    nav = _cls("acupuncture guide", serp=serp)
    assert nav["class"] == "navigational" and nav["uncertain"] and "search results suggest navigational" in nav["explanation"]
    # mixed results: uncertain
    assert _cls("acupuncture", serp={"intent": "unclear", "confidence": None, "explanation": "mixed"})["uncertain"]
    # no wording signal, no results, but it names a verified service: commercial, flagged as an assumption
    svc = _cls("acupuncture therapy", service="Acupuncture")
    assert svc["class"] == "commercial_investigation" and svc["uncertain"] and any(e["kind"] == "fact" for e in svc["evidence"])
    # an AI label that disagrees is recorded as a reason for uncertainty
    assert "AI label" in _cls("best acupuncture clinics", ai_intent="informational")["explanation"]
    from app.keywords import strategy as st
    assert set(st.INTENT_CLASSES) == {"informational", "commercial_investigation", "transactional", "navigational", "local_commercial", "branded"}
    assert all(v["explain"] for v in st.INTENT_CLASSES.values())


def test_serp_intent_uses_result_evidence_and_project_places():
    from app.keywords import strategy as st
    results = [{"url": f"https://site{i}.example/blog/how-to-choose", "title": "How to choose an acupuncturist: a guide", "snippet": "tips"} for i in range(6)]
    si = st.serp_intent("acupuncturist", results, (), "mine.example")
    assert si["intent"] == "informational" and any(e["source"] == "result page types" for e in si["evidence"])
    assert st.serp_intent("x", None, (), "mine.example") is None
    from app.serp import insight
    assert insight.location_terms("dentist in springfield", ("Springfield",)) == ["springfield"]
    assert insight.keyword_parts("dentist springfield", ("springfield",))["locations"] == ["springfield"]


# ============================================================================ mapping
def test_keyword_to_page_mapping_improve_create_consolidate():
    from app.keywords import strategy as st
    titles = {"https://a.example/services/acupuncture": "Acupuncture services", "https://a.example/blog/what-is-acupuncture": "What is acupuncture?"}
    com = _cls("acupuncture services springfield", places=("springfield",))
    fit = st.map_keyword(_row("x", target_url="https://a.example/services/acupuncture"), com, titles, "", True)
    assert fit["decision"] == "improve" and fit["intent_match"] is True and fit["page_source"].startswith("on-page")
    # the page Google showed (Search Console) wins over the on-page estimate
    measured = st.map_keyword(_row("x", target_url="https://a.example/blog/what-is-acupuncture", gsc={"clicks": 1, "impressions": 30, "position": 12},
                                   gsc_page="https://a.example/services/acupuncture"), com, titles, "", True)
    assert measured["page"] == "https://a.example/services/acupuncture" and measured["page_source"].startswith("Search Console")
    # a commercial search whose only page is an article: a new page, with the reason
    mismatch = st.map_keyword(_row("x", target_url="https://a.example/blog/what-is-acupuncture", volume=90), com, titles, "", True)
    assert mismatch["decision"] == "create" and "a separate page fits better" in mismatch["reason"] and mismatch["new_page_type"] == "location page"
    # two pages with impressions: consolidate
    pages = [{"page": "https://a.example/p1", "impressions": 40, "clicks": 1}, {"page": "https://a.example/p2", "impressions": 20, "clicks": 0}]
    cons = st.map_keyword(_row("x", gsc_pages=pages, gsc={"clicks": 1, "impressions": 60, "position": 9}), com, titles, "", True)
    assert cons["decision"] == "consolidate" and cons["cannibalisation"] == ["https://a.example/p1", "https://a.example/p2"]
    # no page, no demand: watch; another city: never a new location page; no verified service: the caveat is stated
    assert st.map_keyword(_row("x"), com, titles, "", True)["decision"] == "monitor"
    away = _cls("acupuncture clinic houston", places=("springfield",))
    assert st.map_keyword(_row("x", volume=500), away, titles, "", True)["decision"] == "monitor"
    new = st.map_keyword(_row("x", volume=500), _cls("massage therapy services"), titles, "", True)
    assert new["decision"] == "create" and "only if you offer this service" in new["reason"]
    # a subdirectory project's own start page counts as its homepage
    assert st.page_kind("https://host.example/imc/", None, "/imc") == "homepage"


# ============================================================================ score
def test_score_is_explainable_and_missing_data_lowers_confidence():
    from app.keywords import strategy as st
    cls = _cls("acupuncture services")
    full = st.explain_score(_row("acupuncture services", volume=1200, gsc={"clicks": 5, "impressions": 400, "position": 12},
                                 competitor_pages={"r.example": "u"}, service_match="Acupuncture"), cls,
                            relevance=1.0, gsc_connected=True, ads_ok=True, serp_ok=True)
    assert full["score"] == sum(c["points"] for c in full["components"]) and full["missing"] == [] and "not a keyword difficulty" in full["note"]
    assert {c["source"] for c in full["components"]} >= {"Google Search Console", "Google Ads (Keyword Planner)", "Business Profile"}
    thin = st.explain_score(_row("acupuncture services"), cls, relevance=1.0, gsc_connected=False, ads_ok=False, serp_ok=False)
    assert thin["confidence"] == "low" and set(thin["missing"]) == {"Search Console", "Google Ads search volume", "search results"}
    assert all(c["points"] == 0 for c in thin["components"] if c["kind"] == "unavailable")  # missing data never scores
    assert thin["score"] < full["score"]
    off = st.explain_score(_row("x", off_topic=True), cls, relevance=0.1, gsc_connected=True, ads_ok=True, serp_ok=True)
    assert off["score"] == 0
    assert any(line.startswith("not scored") for line in st.why_lines(thin))


# ============================================================================ GSC categories and the plan
def _strategy_rows():
    from app.keywords import strategy as st
    rows = []
    specs = [
        ("acupuncture services", {"gsc": {"clicks": 40, "impressions": 900, "position": 6.0}, "volume": 300}, "https://a.example/services"),
        ("acupuncture clinic", {"gsc": {"clicks": 3, "impressions": 300, "position": 14.0}}, "https://a.example/clinic"),
        ("acupuncture prices", {"gsc": {"clicks": 1, "impressions": 500, "position": 3.0}}, "https://a.example/pricing"),
        ("acupuncture for back pain guide", {"volume": 200}, None),
        ("acupuncture therapy company", {"volume": 150, "competitor_pages": {"rival.example": "https://rival.example/a"}, "gap": True}, None),
        ("acupuncture treatment services", {"volume": 120}, None),
        ("cheap flights", {"gsc": {"clicks": 0, "impressions": 80, "position": 40.0}, "off_topic": True}, None),
        ("acupuncture cost", {"gsc": {"clicks": 2, "impressions": 120, "position": 8.0}, "declining": True,
                              "gsc_pages": [{"page": "https://a.example/pricing", "impressions": 70, "clicks": 1},
                                            {"page": "https://a.example/faq", "impressions": 50, "clicks": 1}]}, "https://a.example/pricing"),
    ]
    titles = {"https://a.example/services": "Acupuncture services", "https://a.example/clinic": "Our clinic", "https://a.example/pricing": "Prices",
              "https://a.example/faq": "FAQ"}
    for kw, extra, page in specs:
        r = _row(kw, target_url=page, **extra)
        cls = _cls(kw)
        r["intent_detail"], r["intent_class"], r["intent_label"], r["intent_uncertain"] = cls, cls["class"], cls["label"], cls["uncertain"]
        r["score_detail"] = st.explain_score(r, cls, relevance=0.1 if r["off_topic"] else 1.0, gsc_connected=True, ads_ok=True, serp_ok=True)
        r["score"] = r["score_detail"]["score"]
        r["mapping"] = st.map_keyword(r, cls, titles, "", True)
        r.setdefault("gap", False)
        rows.append(r)
    return rows


def test_gsc_opportunity_categories_and_missing_gsc():
    from app.keywords import strategy as st
    rows = _strategy_rows()
    cats = st.categories(rows, True)
    names = lambda c: [i["keyword"] for i in cats[c]["items"]]  # noqa: E731
    assert names("near_page_one") == ["acupuncture clinic"]
    assert "acupuncture prices" in names("low_ctr")
    assert names("declining") == ["acupuncture cost"] and names("cannibalisation") == ["acupuncture cost"]
    assert names("unexpected") == ["cheap flights"] and "acupuncture services" in names("top_clicks")
    assert "acupuncture therapy company" in names("competitor_gaps") and "acupuncture for back pain guide" in names("missing_pages")
    off = st.categories(rows, False, "No Search Console property is selected for this project.")
    assert all(not off[c]["available"] and off[c]["reason"].startswith("No Search Console") for c in st.GSC_CATEGORIES)
    assert off["missing_pages"]["available"] and off["missing_pages"]["items"]  # the rest still works


def test_ranked_plan_order_fields_and_no_duplicates():
    from app.keywords import strategy as st
    rows = _strategy_rows()
    issues = {"https://a.example/clinic": [{"rule_id": "noindex", "severity": "high", "category": "indexability"}]}
    plan = st.build_plan(rows, issues_by_url=issues, gsc_connected=True, period="2026-11-01 to 2026-11-28")
    bands = [i["band"] for i in plan]
    assert bands == sorted(bands, key=st.BAND_ORDER.get)  # the priority order of the brief
    assert bands[0] == "existing_page" and "technical" in bands and "missing_page" in bands and "supporting_content" in bands
    required = ("title", "keyword", "intent", "target_page", "evidence_source", "current_performance", "problem", "action", "why_it_matters",
                "expected_benefit", "difficulty", "confidence", "priority", "measurement")
    assert all(all(k in i for k in required) and i["problem"] and i["action"] for i in plan)
    non_tech = [k for i in plan if i["band"] != "technical" for k in i["keywords"]]
    assert len(non_tech) == len(set(non_tech))  # each keyword in one item
    # every title names one of the item's own keywords (never a keyword an earlier item took)
    assert all(any(k in i["title"] for k in i["keywords"]) for i in plan if i["band"] != "technical")
    keys = [(i["band"], i["target_page"]) for i in plan]
    assert len(keys) == len(set(keys))
    assert "cheap flights" not in non_tech  # off-topic: never in the plan
    # estimates are labelled as estimates; nothing promises rankings or traffic
    assert all("not a forecast" in i["expected_benefit"] for i in plan if "Estimate" in i["expected_benefit"])
    assert not any(w in i["expected_benefit"].lower() for i in plan for w in ("will rank", "guarantee", "will increase", "will bring"))
    no_gsc = st.build_plan(rows, issues_by_url={}, gsc_connected=False, period=None)
    assert no_gsc and all(i["current_performance"] is None and i["current_performance_note"] for i in no_gsc)
    assert not {"existing_page", "near_page_one", "low_ctr"} & {i["band"] for i in no_gsc}


# ============================================================================ market: locations and languages
def test_market_derivation_and_google_ads_targets(client, auth, crawled):
    from app.db import session_scope
    from app.models import Site
    from app.services import market

    with session_scope() as db:
        site = db.get(Site, crawled["site"]["id"])
        m = market.resolve(db, site)
        assert m["location"] is None and m["country_source"] and m["lang_source"]
        assert market.resolve(db, site, "gb", "en")["ads"] == {"geo_ids": [2826], "lang_id": 1000, "problem": None}
        assert market.resolve(db, site, "de", "de")["language_name"] == "German"
        bad = market.resolve(db, site, "jp", "ja")
        assert bad["ads"]["geo_ids"] == [] and "no built-in target" in bad["ads"]["problem"]  # never guessed
        prof = {"sections": {"locations": [{"kind": "fact", "origin": "owner", "label": "Address (schema.org)", "value": "1 High St, Leeds, West Yorkshire, LS1 1AA, GB"},
                                           {"kind": "assumption", "label": "Location", "value": "Manchester"}]}}
        assert market._profile_country(prof) == "gb"
        assert market.places(prof, None) == ["leeds", "west yorkshire"]  # verified only; the assumption is not used
        # read from the website but not confirmed by the owner (older profiles stored it as a schema "fact"): only an unverified hint
        unconfirmed = {"sections": {"locations": [{"kind": "fact", "origin": "schema", "label": "Address (schema.org)", "value": "1 High St, Leeds, GB"}]}}
        assert market._profile_country(unconfirmed) is None and market.places(unconfirmed, None) == []
        assert market._profile_country(unconfirmed, "detected") == "gb"
    r = client.put(f"/api/sites/{crawled['site']['id']}/market", headers=auth, json={"country": "pk", "lang": "ur"})
    assert r.status_code == 200 and r.json()["market"]["country"] == "pk" and r.json()["market"]["language_name"] == "Urdu"
    assert client.put(f"/api/sites/{crawled['site']['id']}/market", headers=auth, json={"location": {"id": "x", "name": "Nowhere"}}).status_code == 422
    client.put(f"/api/sites/{crawled['site']['id']}/market", headers=auth, json={})
    assert client.get(f"/api/sites/{crawled['site']['id']}/market", headers=auth).json()["saved"] == {}


def test_market_is_per_project_and_never_inherited_by_a_recreated_project(client, auth, fixture_site):
    a = client.post("/api/sites", headers=auth, json={"name": "Market A", "url": fixture_site.url + "/a/"}).json()
    b = client.post("/api/sites", headers=auth, json={"name": "Market B", "url": fixture_site.url + "/b/"}).json()
    client.put(f"/api/sites/{a['id']}/market", headers=auth, json={"country": "de", "lang": "de"})
    client.put(f"/api/sites/{b['id']}/market", headers=auth, json={"country": "ae", "lang": "ar"})
    assert client.get(f"/api/sites/{a['id']}/market", headers=auth).json()["market"]["country"] == "de"
    assert client.get(f"/api/sites/{b['id']}/market", headers=auth).json()["market"]["lang"] == "ar"
    assert client.delete(f"/api/sites/{b['id']}", headers=auth).status_code in (200, 204)
    c = client.post("/api/sites", headers=auth, json={"name": "Market C", "url": fixture_site.url + "/c/"}).json()
    assert client.get(f"/api/sites/{c['id']}/market", headers=auth).json()["saved"] == {}  # even when the id is reused
    other = _user(client, "stage2-other@example.com")
    for path in ("market", "seo-strategy", "data-sources", "market/locations?q=ab"):
        assert client.get(f"/api/sites/{a['id']}/{path}", headers=other).status_code == 404
    client.delete(f"/api/sites/{a['id']}", headers=auth)
    client.delete(f"/api/sites/{c['id']}", headers=auth)


def test_search_console_is_scoped_to_the_project_path(client, auth, crawled):
    from app.api.keyword_agent import declining, gsc_queries
    from app.db import session_scope
    from app.models import GscRow

    sid, base = crawled["site"]["id"], crawled["base"]
    day = date.today() - timedelta(days=3)
    with session_scope() as db:
        for q, page, imp in (("scoped query", f"{base}/imc/a", 40), ("Scoped  query", f"{base}/imc/a", 10), ("scoped query", f"{base}/imc/b", 30),
                             ("scoped query", f"{base}/other", 900)):
            db.add(GscRow(site_id=sid, dataset="query_page", day=day, query=q, page=page, clicks=1, impressions=imp, position=9))
    try:
        with session_scope() as db:
            mine, shared = gsc_queries(db, sid, lambda u: "/imc/" in u)
            assert mine["scoped query"]["impressions"] == 80 and mine["scoped query"]["page"] == f"{base}/imc/a"
            assert [(p["page"], p["impressions"]) for p in shared["scoped query"]] == [(f"{base}/imc/a", 50), (f"{base}/imc/b", 30)]  # spacing variants merged
            everything, _ = gsc_queries(db, sid)
            assert everything["scoped query"]["impressions"] == 980
            assert declining(db, sid, lambda u: "/imc/" in u) == set()
    finally:
        with session_scope() as db:
            db.query(GscRow).filter(GscRow.site_id == sid, GscRow.query.in_(("scoped query", "Scoped  query"))).delete()


# ============================================================================ AI: validation, grounding, failures, privacy
def test_ai_labels_are_validated_and_wording_must_not_add_numbers():
    from app.api import keyword_agent as ka
    labels, problems = ka.valid_labels({"seo audit": {"intent": "commercial", "relevant": True}, "SEO  Audit tool": {"intent": "buying", "relevant": True},
                                        "never asked": {"intent": "commercial", "relevant": True}, "x": "text"}, ["seo audit", "seo audit tool"])
    assert labels == {"seo audit": {"intent": "commercial", "relevant": True}} and len(problems) == 3
    assert ka.grounded("About 320 searches a month.", '{"volume": 320}') and not ka.grounded("Expect 45% more traffic.", '{"volume": 320}')
    findings = [{"rule_id": "kw:a", "title": "t", "current_situation": "320 monthly searches", "supporting_data": [], "fix": "f"},
                {"rule_id": "kw:b", "title": "t", "current_situation": "no data", "supporting_data": [], "fix": "f"}]

    async def fake(cfg, prompt, max_tokens=4096, prompt_id=None):
        return {"kw:a": "There are 320 searches each month.", "kw:b": "This will bring 1,000 visitors."}

    warnings: list = []
    orig = ka.ai_json
    ka.ai_json = fake
    try:
        asyncio.run(ka.ai_wording({"provider": "x", "model": "m"}, findings, warnings))
    finally:
        ka.ai_json = orig
    assert findings[0].get("ai_suggestion") and "ai_suggestion" not in findings[1] and any("not used" in w for w in warnings)


def test_prompt_versions_are_recorded_per_keyword_prompt(monkeypatch):
    from app.ai_providers import providers, runs
    from app.api import keyword_agent as ka
    from app.db import session_scope
    from app.models import AiRun

    async def chat(cfg, system, prompt, max_tokens=2048):
        kws = json.loads(prompt[prompt.index("Keywords: ") + 10: prompt.index("\nReply")])
        return json.dumps({k: {"intent": "commercial", "relevant": True} for k in kws})

    monkeypatch.setattr(providers, "chat", chat)
    cfg = {"provider": "openai", "model": "gpt-test", "_task": "content_gaps"}
    warnings: list = []
    got = asyncio.run(ka.classify_batches(cfg, "VERIFIED FACTS:\n- Services: acupuncture", ["acupuncture clinic"], warnings))
    assert got == {"acupuncture clinic": {"intent": "commercial", "relevant": True}} and not warnings
    assert runs.prompt_version("keyword_intent") == "keyword_intent/v1"
    with session_scope() as db:
        run = db.query(AiRun).filter(AiRun.prompt_version == "keyword_intent/v1").order_by(AiRun.id.desc()).first()
        assert run is not None and run.task == "content_gaps" and run.model == "gpt-test"
        assert run.validation["checks"]["schema_valid"] is True


def test_provider_failure_falls_back_to_rules(monkeypatch):
    from app.ai_providers import providers
    from app.ai_providers.errors import AIUnavailableError
    from app.api import keyword_agent as ka

    async def down(cfg, system, prompt, max_tokens=2048):
        raise AIUnavailableError("provider down")

    monkeypatch.setattr(providers, "chat", down)
    warnings: list = []
    assert asyncio.run(ka.classify_batches({"provider": "openai", "model": "m", "_task": "content_gaps"}, "facts", ["a b"], warnings)) == {}
    assert any("rule-based labels" in w for w in warnings)


# ============================================================================ the whole job: profile, market, privacy, read-only
@pytest.fixture(scope="module")
def s2(client, auth, fixture_site):
    """Its own project on the fixture website (so its profile, market and Search Console data affect no other test)."""
    site = client.post("/api/sites", headers=auth, json={"name": "Stage 2", "url": fixture_site.url + "/"}).json()
    r = client.post(f"/api/sites/{site['id']}/crawls", headers=auth, json={"delay_ms": 0, "concurrency": 8, "max_urls": 200, "exclude_patterns": ["/big/"]})
    assert wait_for_job(client, auth, r.json()["job_id"])["status"] == "completed"
    r = client.post(f"/api/sites/{site['id']}/profile/build", headers=auth, json={"use_ai": False})
    assert wait_for_job(client, auth, r.json()["job_id"])["status"] == "completed"
    client.put(f"/api/sites/{site['id']}/profile", headers=auth, json={"ops": [
        {"op": "add", "section": "services", "label": "Service", "value": "SEO audits"},
        {"op": "add", "section": "locations", "label": "Service area", "value": "Springfield"}]})
    client.put(f"/api/sites/{site['id']}/market", headers=auth, json={"country": "gb", "lang": "en"})
    yield site
    client.delete(f"/api/sites/{site['id']}", headers=auth)


def _no_network(monkeypatch, seen: dict):
    from app.keywords import research
    from app.serp import analyzer as serp

    async def fake_suggest(seed, lang="en", country="us", *a, **k):
        seen.setdefault("suggest", []).append((lang, country))
        return {"keywords": [{"keyword": f"{seed} springfield"}], "errors": {}}

    async def fake_search(cfg, q, country="us", lang="en", num=10):
        seen.setdefault("search", []).append((country, lang))
        raise serp.SerpError("search provider off in tests")

    monkeypatch.setattr(research, "suggest", fake_suggest)
    monkeypatch.setattr(serp, "search", fake_search)


def test_research_uses_the_profile_and_market_and_never_publishes(client, auth, s2, monkeypatch):
    from app.ai_providers import manager, providers
    from app.db import session_scope
    from app.models import GscRow, OptChange, Page, Recommendation

    sid = s2["id"]
    seen: dict = {}
    _no_network(monkeypatch, seen)
    prompts: list[str] = []

    async def chat(cfg, system, prompt, max_tokens=2048):
        prompts.append(prompt)
        if "Keywords: " in prompt:
            kws = json.loads(prompt[prompt.index("Keywords: ") + 10: prompt.index("\nReply")])
            return json.dumps({k: {"intent": "commercial", "relevant": True} for k in kws})
        return "not json"

    real_resolve = manager.resolve
    monkeypatch.setattr(manager, "resolve", lambda db, user, task, provider=None, model=None:
                        {"provider": "openai", "model": "gpt-test", "_task": task, "_owner_id": user.id})
    monkeypatch.setattr(providers, "chat", chat)
    with session_scope() as db:
        pages = [p.url for p in db.query(Page).filter(Page.is_html, Page.status_code == 200).all() if p.url.startswith(s2["url"])][:3]
        day = date.today() - timedelta(days=2)
        for q, page, clicks, imp, pos in (("seo audits springfield", pages[0], 2, 300, 13.0), ("test website for seo audits", pages[0], 40, 900, 5.0)):
            db.add(GscRow(site_id=sid, dataset="query_page", day=day, query=q, page=page, clicks=clicks, impressions=imp, position=pos))
        rec = Recommendation(site_id=sid, source="keywords", rule_id="kw:existing", url="", title="An approved suggestion", status="approved",
                             severity="medium", category="keywords")
        db.add(rec)
    with session_scope() as db:
        before = {r.id: r.status for r in db.query(Recommendation).filter(Recommendation.site_id == sid)}
        changes = db.query(OptChange).count()
    r = client.post(f"/api/sites/{sid}/keyword-research", headers=auth, json={"refresh": True})
    job = wait_for_job(client, auth, r.json()["job_id"])
    monkeypatch.setattr(manager, "resolve", real_resolve)
    assert job["status"] == "completed", job
    rep = job["result"]
    # market: the project's (gb / en) everywhere, nothing fixed to one city or language
    assert rep["market"]["country"] == "gb" and rep["location"] == {"id": 2826, "name": "United Kingdom", "short": "GB", "country": "gb", "type": "Country"}
    assert set(seen["suggest"]) == {("en", "gb")} and set(seen["search"]) == {("gb", "en")}
    assert "springfield" in rep["market"]["places"]
    assert not any("chicago" in p.lower() for p in prompts)
    # Business Profile: verified services feed the research, facts and assumptions stay separate in the AI context
    assert rep["data_sources"]["business_profile"]["version"] and rep["profile"]["source"] == "Business Profile"
    assert "SEO audits" in rep["services"]
    label_prompts = [p for p in prompts if "Keywords: " in p]
    assert label_prompts and all("VERIFIED FACTS" in p and "ASSUMPTIONS" in p and "Market: United Kingdom" in p for p in label_prompts)
    matched = [k for k in rep["keywords"] if k.get("service_match") == "SEO audits"]
    assert matched and all(k["intent_class"] in {"commercial_investigation", "transactional", "local_commercial", "informational", "navigational", "branded"}
                           for k in rep["keywords"])
    local = next(k for k in rep["keywords"] if k["keyword"] == "seo audits springfield")
    assert local["intent_class"] == "local_commercial" and local["mapping"]["decision"] in ("improve", "create", "monitor")
    # SearXNG unavailable: shown as a limitation, never as results; intent uses wording and the profile
    assert rep["data_sources"]["search_results"]["error"] and "not Google rankings" in rep["data_sources"]["search_results"]["note"]
    assert all("search results" not in (k["intent_by"] or "") for k in rep["keywords"])
    # Google Ads not set up: never a number
    assert all(k["volume"] is None and k["bid_high"] is None for k in rep["keywords"])
    assert all("Google Ads search volume" in k["score_detail"]["missing"] for k in rep["keywords"] if not k["off_topic"])
    # Search Console categories and the ranked plan
    assert rep["data_sources"]["search_console"]["available"] is True
    assert [i["keyword"] for i in rep["opportunities"]["near_page_one"]["items"]] == ["seo audits springfield"]
    plan = client.get(f"/api/sites/{sid}/seo-strategy", headers=auth).json()
    assert plan["available"] and plan["applies_changes"] is False and plan["strategy"]
    assert plan["strategy"][0]["rank"] == 1 and all(i["measurement"].startswith("Search Console") or i["band"] == "technical" for i in plan["strategy"])
    # the AI run log names each prompt
    runs = client.get("/api/ai/runs", headers=auth, params={"site_id": sid}).json()["items"]
    assert {"keyword_intent/v1"} <= {x["prompt_version"] for x in runs}
    # read only: no approval status changed, nothing applied, no change recorded
    with session_scope() as db:
        after = {r.id: r.status for r in db.query(Recommendation).filter(Recommendation.site_id == sid)}
        assert {k: after[k] for k in before} == before and after[rec_id(db, sid)] == "approved"
        assert db.query(OptChange).count() == changes
        assert not db.query(Recommendation).filter(Recommendation.site_id == sid, Recommendation.status == "applied").count()
    assert client.post(f"/api/sites/{sid}/seo-strategy", headers=auth).status_code == 405
    assert client.get(f"/api/sites/{sid}/data-sources", headers=auth).json()["search_console"]["status"] == "available"


def rec_id(db, sid: int) -> int:
    from app.models import Recommendation
    return db.query(Recommendation).filter(Recommendation.site_id == sid, Recommendation.rule_id == "kw:existing").one().id


def test_ai_switched_off_or_refused_sends_nothing(client, auth, s2, monkeypatch):
    from app.ai_providers import manager, providers
    from app.ai_providers.errors import AIConfigError

    seen: dict = {}
    _no_network(monkeypatch, seen)
    sent: list = []

    async def chat(cfg, system, prompt, max_tokens=2048):
        sent.append(prompt)
        return "{}"

    monkeypatch.setattr(providers, "chat", chat)
    r = client.post(f"/api/sites/{s2['id']}/keyword-research", headers=auth, json={"use_ai": False})
    rep = wait_for_job(client, auth, r.json()["job_id"])["result"]
    assert not sent and rep["data_sources"]["ai"]["used"] is False and any("AI was switched off" in w for w in rep["warnings"])

    def refuse(db, user, task, provider=None, model=None):
        raise AIConfigError("Hosted AI providers are not allowed by the privacy setting.")

    monkeypatch.setattr(manager, "resolve", refuse)
    r = client.post(f"/api/sites/{s2['id']}/keyword-research", headers=auth, json={})
    rep = wait_for_job(client, auth, r.json()["job_id"])["result"]
    assert not sent and any("privacy setting" in w for w in rep["warnings"])
    assert all(k["intent_by"] == "rules" for k in rep["keywords"])


def test_data_sources_show_missing_search_console_and_market(client, auth, crawled):
    d = client.get(f"/api/sites/{crawled['site']['id']}/data-sources", headers=auth).json()
    assert d["search_console"]["status"] in ("not set", "not connected", "no data", "available")
    assert d["google_trends"]["status"] and d["market"]["label"] and "searxng" in d and "google_ads" in d
    assert "token" not in json.dumps(d).lower() or "refresh_token" not in json.dumps(d)


def test_stage2_modules_do_not_touch_wordpress():
    import inspect

    from app.api import keyword_agent
    from app.keywords import strategy
    from app.services import market
    for mod in (strategy, market):
        assert "wordpress" not in inspect.getsource(mod).lower()
    assert "wordpress" not in inspect.getsource(keyword_agent).lower()  # the research job cannot reach the WordPress connector
    routes = [r for r in keyword_agent.router.routes if "seo-strategy" in r.path or "data-sources" in r.path]
    assert routes and all(r.methods == {"GET"} for r in routes)


def test_research_carries_google_trends_evidence_separately(client, auth, s2, monkeypatch):
    """A relevant trend (already analysed for this project) is attached to matching keywords and listed in its own block, labelled as
    Trending Now RSS: no history, no volume, nothing mixed into Search Console or search-result data."""
    from app.db import session_scope
    from app.models import Setting, Site, utcnow

    seen: dict = {}
    _no_network(monkeypatch, seen)
    now = utcnow().isoformat(timespec="seconds")
    with session_scope() as db:
        site = db.get(Site, s2["id"])
        db.merge(Setting(key=f"trends_analysis:{site.id}", value={"site_created_at": site.created_at.isoformat(), "geo": "GB", "analysed": {
            "GB|seo audits": {"term": "seo audits", "geo": "GB", "traffic": "200+", "published": now, "news": [], "first_seen": now, "analysed_at": now,
                              "method": "ai", "rule_level": "high", "relevant": True, "relevance": "high", "why": "Matches the verified service SEO audits.",
                              "related_service": "SEO audits", "page": None, "opportunity": "new_content", "target_keyword": "seo audits",
                              "priority": "high", "confidence": "medium", "evidence": ["verified service: “SEO audits”"], "note": None}}}))
    r = client.post(f"/api/sites/{s2['id']}/keyword-research", headers=auth, json={"use_ai": False})
    rep = wait_for_job(client, auth, r.json()["job_id"])["result"]
    tr = rep["trends"]
    assert tr["geo"] == "GB" and tr["source"].startswith("Google Trends - Trending Now RSS") and tr["keywords_with_trend"] >= 1
    assert tr["keyword_ideas"] == [{"keyword": "seo audits", "trend": "seo audits", "why": "Matches the verified service SEO audits.", "opportunity": "new_content"}]
    assert "Not available" in tr["seasonality"] and tr["keyword_interest"]["available"] is False
    hit = [k for k in rep["keywords"] if k.get("trend_evidence")]
    assert hit and all(k["trend_evidence"]["term"] == "seo audits" and k["trend_evidence"]["source"] == tr["source"] for k in hit)
    assert all(k["volume"] is None for k in hit)  # a trend never becomes a search volume
    assert rep["data_sources"]["google_trends_rss"]["geo"] == "GB" and rep["data_sources"]["google_trends_rss"]["relevant"] == 1
