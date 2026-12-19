"""Evaluation suite for the shared intelligence layer (app/intelligence).

Deterministic fixtures only, no live calls. The page cases mirror real problems found on live projects (a WordPress
install with its default "Hello world!" post, sample page, author/category archives and a thin homepage; a service
site whose theme repeats the same issue on every page) without hardcoding any domain.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import date, datetime
from types import SimpleNamespace

import httpx
import pytest

from app.intelligence import pages as P
from app.intelligence import reasoning as R
from app.intelligence.context import NO_DATA, NOT_CHECKED, UNAVAILABLE, ProjectContext
from app.intelligence.quality import validate_ai_text

HOME = "https://example.org/clinic/"


# ------------------------------------------------------------------------------------------------- fixtures
def make_ctx(*, services=(), locations=(), pages_crawled=7, rule_pages=None, gsc=None, queries=None, keywords=None,
             rejected=None, done=None, gsc_property=None, profile=True) -> ProjectContext:
    """A ProjectContext filled from plain data (no database), so every case is reproducible."""
    ctx = ProjectContext.__new__(ProjectContext)
    ctx.site = SimpleNamespace(id=1, url=HOME, gsc_property=gsc_property)
    ctx.home_path = "/clinic"
    ctx.profile = {"services": list(services)} if profile else None
    ctx.profile_date = "2026-12-01" if profile else None
    ctx.services, ctx.locations, ctx.audience, ctx.assumed_services = list(services), list(locations), [], []
    ctx.crawl = SimpleNamespace(id=10, finished_at=datetime(2026, 12, 10))
    ctx.gsc_range = (date(2026, 9, 1), date(2026, 12, 14)) if gsc else (None, None)
    ctx.gsc_period = "the last 90 days" if gsc else None
    ctx.gsc_stale = False
    ctx.gsc_pages = {k.rstrip("/").lower(): v for k, v in (gsc or {}).items()}
    ctx.gsc_queries = defaultdict(list, {k.rstrip("/").lower(): v for k, v in (queries or {}).items()})
    ctx.kw_job = SimpleNamespace(id=32, created_at=datetime(2026, 12, 12)) if keywords is not None else None
    ctx.kw_by_page = {k.rstrip("/").lower(): v for k, v in (keywords or {}).items()}
    ctx.competitors = []
    ctx.rejected_by_rule = defaultdict(list, rejected or {})
    ctx.done_by_rule = Counter(done or {})
    ctx.pages_crawled = pages_crawled
    ctx.rule_pages = Counter(rule_pages or {})
    return ctx


def page(url, *, title="", h1=None, words=300, inlinks=3, status=200, indexable=True, jsonld=None):
    return SimpleNamespace(url=url, status_code=status, indexable=indexable, title=title, h1=h1, word_count=words, meta_description=None,
                           inlinks=inlinks, canonical=url, meta_robots=None, data={"jsonld": jsonld or [], "headings": []})


def rec(url, rule_id, *, source="audit", status="pending", category="content", ai=None, notes=None, supporting=None):
    from app.audit.rules import RULES

    r = RULES.get(rule_id)
    return SimpleNamespace(id=1, url=url, rule_id=rule_id, source=source, status=status, notes=notes, verification=None, details={"words": 40},
                           supporting_data=supporting, severity="medium", priority=50, impact="medium", problem=r.title if r else "Finding", why=r.description if r else "Why",
                           fix=r.fix if r else "Do this", current_situation=None, title=r.title if r else "Finding", difficulty=None,
                           category=r.category if r else category, ai_suggestion=ai, steps=None, evidence_source=None, expected_benefit=None)


def run(r, p, ctx):
    return R.analyse(r, p, ctx)


# ------------------------------------------------------------------------------------------------- page intelligence
@pytest.mark.parametrize("url,title,h1,expected", [
    (HOME, "Clinic", None, "homepage"),
    (HOME + "2025/10/22/hello-world/", "Hello world!", "Hello world!", "default_content"),
    (HOME + "sample-page/", "Sample Page", "Archives", "default_content"),
    (HOME + "author/admin/", "admin, Author", None, "author_archive"),
    (HOME + "category/uncategorized/", "Uncategorized", None, "category_archive"),
    (HOME + "tag/news/", "news", None, "tag_archive"),
    (HOME + "2025/10/", "October 2025", None, "date_archive"),
    (HOME + "page/2/", "Blog – Page 2", None, "pagination"),
    (HOME + "?s=skin", "Search", None, "search"),
    (HOME + "contact/", "Contact", None, "static"),
    (HOME + "privacy-policy/", "Privacy Policy", None, "static"),
])
def test_page_type_classification(url, title, h1, expected):
    assert P.classify(url, title, h1, home_path="/clinic")["type"] == expected


def test_service_and_location_need_verified_profile_facts():
    url = HOME + "acupuncture/"
    assert P.classify(url, "Acupuncture", "Acupuncture", home_path="/clinic", services=["Acupuncture"])["type"] == "service"
    # without a verified service or measured commercial evidence the type is not guessed
    unknown = P.classify(url, "Acupuncture", "Acupuncture", home_path="/clinic")
    assert unknown["type"] in ("unknown", "blog_post", "static") and unknown["confidence"] != "high"
    hinted = P.classify(url, "Acupuncture", None, home_path="/clinic", commercial_hint="Search Console shows the commercial query “acupuncture clinic”")
    assert hinted["type"] == "service" and hinted["confidence"] == "medium"
    assert P.classify(HOME + "locations/springfield/", "Springfield", None, home_path="/clinic", locations=["Springfield"])["type"] == "location"


def test_schema_type_lists_do_not_break_classification():
    p = page(HOME + "shop/oil/", jsonld=[{"@type": ["Product", "Thing"]}, {"@type": "Offer"}, "not-a-dict"])
    info = R._page_info(p)
    assert info["schema_types"] == ["Offer", "Product", "Thing"]
    assert P.classify(p.url, "Oil", None, home_path="/clinic", page={"schema_types": info["schema_types"]})["type"] == "product"


def test_word_count_is_never_the_only_factor():
    # 42 words on an archive, a static page or an unknown page is not a content problem by itself
    assert P.content_need("author_archive", 42)["problem"] is False
    assert P.content_need("static", 42)["problem"] is False
    assert P.content_need("unknown", 42)["problem"] is None
    assert P.content_need("service", 120)["problem"] is True
    assert P.content_need("service", 900)["problem"] is False


@pytest.mark.parametrize("ptype,kw,expected", [
    ("service", {"status": 301}, "review_redirect"),
    ("service", {"status": 404}, "manual_review"),
    ("default_content", {}, "manual_review"),
    ("author_archive", {"impressions": None}, "review_indexability"),
    ("service", {"indexable": False}, "review_indexability"),
    ("service", {"words": 120}, "expand"),
    ("service", {"inlinks": 0}, "internally_link"),
    ("service", {"has_h1": False}, "restructure"),
    ("static", {}, "retain"),
    ("service", {}, "optimize"),
])
def test_page_actions(ptype, kw, expected):
    args = {"status": 200, "indexable": True, "words": 900, "inlinks": 4, "impressions": 50, "has_h1": True, **kw}
    assert P.page_action(ptype, **args)["action"] == expected


# ------------------------------------------------------------------------------------------------- reasoning on real-world cases
def test_default_wordpress_post_is_manual_review_not_expand():
    ctx = make_ctx()
    a = run(rec(HOME + "2025/10/22/hello-world/", "thin_content"), page(HOME + "2025/10/22/hello-world/", title="Hello world!", h1="Hello world!", words=75), ctx)
    assert a["page"]["type"] == "default_content" and a["page"]["action"] == "manual_review"
    assert a["classification"] == "manual_review" and a["quality"]["verdict"] == "manual_review"
    assert "expand" not in a["action"].lower().split()[:3]
    assert "nothing is deleted automatically" in a["action"].lower()


def test_archive_thin_content_becomes_indexability_review():
    ctx = make_ctx()
    a = run(rec(HOME + "author/admin/", "thin_content"), page(HOME + "author/admin/", title="admin", words=42), ctx)
    assert a["page"]["type"] == "author_archive" and a["page"]["action"] == "review_indexability"
    assert a["quality"]["verdict"] == "revised" and "noindex" in a["action"].lower()
    assert a["quality"]["dimensions"]["business_relevance"]["result"] == "fail"


def test_thin_homepage_uses_verified_services_and_queries_only():
    ctx = make_ctx(services=["Acupuncture", "Herbal medicine"], gsc={HOME: {"impressions": 120.0, "clicks": 3.0}},
                   queries={HOME: [{"query": "integrative clinic", "impressions": 80, "clicks": 2, "position": 14.2}]})
    a = run(rec(HOME, "thin_content"), page(HOME, title="Clinic", words=194, h1=None), ctx)
    assert a["page"]["type"] == "homepage" and a["page"]["action"] == "expand"
    assert "Acupuncture" in a["action"] and "integrative clinic" in a["action"]
    assert any("120 impressions" in e for e in a["evidence"])
    assert a["confidence"] in ("High", "Medium")


def test_thin_homepage_without_profile_says_facts_are_missing():
    a = run(rec(HOME, "thin_content"), page(HOME, title="Clinic", words=194), make_ctx(profile=False))
    srcs = {s["source"]: s["state"] for s in a["sources"]}
    assert srcs["Business Profile"] == UNAVAILABLE and srcs["Search Console"] == UNAVAILABLE and srcs["Keyword research"] == NOT_CHECKED
    assert a["quality"]["dimensions"]["business_relevance"]["result"] == "partial"


def test_unknown_page_gets_conditional_advice():
    url = HOME + "holistic-skin-care/"
    a = run(rec(url, "thin_content"), page(url, title="Holistic Skin Care", words=120), make_ctx())
    assert a["page"]["type"] == "unknown" and a["page"]["confidence"] == "low"
    assert a["classification"] in ("potential_issue", "manual_review", "confirmed_issue")
    assert "if" in a["action"].lower()  # advice depends on the page's purpose, which the data cannot confirm


def test_template_issue_is_one_fix_not_n_identical_tasks():
    ctx = make_ctx(pages_crawled=65, rule_pages={"viewport_zoom_disabled": 65})
    url = HOME + "about-our-team/"
    a = run(rec(url, "viewport_zoom_disabled"), page(url, title="Team"), ctx)
    assert a["scope"]["level"] == "template" and a["scope"]["pages"] == 65
    assert "once" in a["action"] and "65" in a["action"]
    assert a["quality"]["dimensions"]["strategic_value"]["result"] == "pass"


def test_content_rules_are_never_template_issues():
    ctx = make_ctx(pages_crawled=6, rule_pages={"thin_content": 6, "description_missing": 6})
    for rule in ("thin_content", "description_missing"):
        a = run(rec(HOME + "acupuncture/", rule), page(HOME + "acupuncture/", title="Acupuncture", words=120), make_ctx(**{**{}, "pages_crawled": 6,
                                                                                                                      "rule_pages": ctx.rule_pages}))
        assert a["scope"]["level"] == "page", rule


def test_snippet_rule_on_low_value_page_asks_for_decision_first():
    url = HOME + "category/uncategorized/"
    a = run(rec(url, "description_missing"), page(url, title="Uncategorized", words=42), make_ctx())
    assert a["action"].startswith("First decide the page's future")


def test_snippet_rule_reflects_measured_queries():
    url = HOME + "acupuncture/"
    ctx = make_ctx(services=["Acupuncture"], gsc={url: {"impressions": 300.0, "clicks": 4.0}},
                   queries={url: [{"query": "acupuncture near me", "impressions": 200, "clicks": 3, "position": 9.0}]})
    a = run(rec(url, "description_missing"), page(url, title="Acupuncture", h1="Acupuncture", words=800), ctx)
    assert "acupuncture near me" in a["action"]


def test_redirect_and_noindex_pages():
    url = HOME + "old/"
    a = run(rec(url, "description_missing"), page(url, status=301), make_ctx())
    assert a["page"]["action"] == "review_redirect"
    b = run(rec(HOME + "acupuncture/", "description_missing"), page(HOME + "acupuncture/", indexable=False, title="Acupuncture"), make_ctx(services=["Acupuncture"]))
    assert b["page"]["action"] == "review_indexability" and b["quality"]["dimensions"]["seo_relevance"]["result"] == "fail"
    assert b["quality"]["verdict"] in ("manual_review", "revised")


def test_every_recommendation_answers_the_twelve_questions():
    a = run(rec(HOME + "acupuncture/", "h1_missing"), page(HOME + "acupuncture/", title="Acupuncture", h1=None), make_ctx(services=["Acupuncture"]))
    for key in ("what", "where", "evidence", "why", "cause", "action", "why_this_action", "alternatives", "benefit", "difficulty", "risks", "verify"):
        assert key in a and a[key] not in (None, ""), key
    assert set(a["quality"]["dimensions"]) == {"evidence_quality", "business_relevance", "seo_relevance", "specificity", "factual_accuracy",
                                               "actionability", "strategic_value"}
    assert a["confidence"] in ("High", "Medium", "Low")
    assert "priority" in a["quality"]["note"].lower()  # quality is reported separately from priority


def test_benefit_never_promises_rankings():
    a = run(rec(HOME + "acupuncture/", "h1_missing"), page(HOME + "acupuncture/", title="Acupuncture"), make_ctx())
    from app.intelligence.quality import PROMISE

    assert not PROMISE.search(a["benefit"]) and "will rank" not in a["benefit"].lower()
    assert "guarantee" in a["benefit"].lower()  # the existing no-guarantee note is kept


# ------------------------------------------------------------------------------------------------- history
def test_rejection_elsewhere_is_reported_but_not_treated_as_proof():
    ctx = make_ctx(rejected={"h1_missing": [{"url": HOME + "other/", "note": "theme shows logo as H1"}]})
    a = run(rec(HOME + "acupuncture/", "h1_missing"), page(HOME + "acupuncture/", title="Acupuncture"), ctx)
    assert a["history"]["similar_rejected"] == 1 and "theme shows logo as H1" in a["history"]["message"]
    assert "not proof" in a["history"]["message"]
    assert a["quality"]["verdict"] != "already_implemented"


def test_applied_and_verified_are_not_recommended_again():
    p = page(HOME + "acupuncture/", title="Acupuncture")
    applied = run(rec(p.url, "h1_missing", status="applied"), p, make_ctx())
    verified = run(rec(p.url, "h1_missing", status="verified"), p, make_ctx())
    assert applied["classification"] == "verification_pending" and applied["quality"]["verdict"] == "verification_pending"
    assert verified["classification"] == "already_implemented" and verified["quality"]["verdict"] == "already_implemented"


def test_analysis_does_not_modify_the_record():
    r = rec(HOME + "acupuncture/", "h1_missing", status="rejected", notes="kept")
    before = dict(vars(r))
    run(r, page(r.url, title="Acupuncture"), make_ctx())
    assert vars(r) == before


# ------------------------------------------------------------------------------------------------- keyword / competitor findings
def test_keyword_finding_is_strategic_and_uses_supporting_data():
    url = HOME + "acupuncture/"
    r = rec(url, "kw:acupuncture-clinic", source="keywords", supporting=[{"label": "Search Console impressions", "value": 1941}])
    a = run(r, page(url, title="Acupuncture"), make_ctx(services=["Acupuncture"], keywords={}))
    assert a["classification"] == "strategic"
    assert a["quality"]["dimensions"]["evidence_quality"]["result"] == "pass"
    assert any("1941" in e for e in a["evidence"])


def test_finding_without_data_is_not_overstated():
    r = rec("Content gap: acupuncture for migraines", "kw:gap", source="keywords")
    a = run(r, None, make_ctx())
    assert a["page"]["type"] == "unknown" and a["quality"]["dimensions"]["evidence_quality"]["result"] == "partial"
    assert a["quality"]["dimensions"]["specificity"]["result"] == "fail"


# ------------------------------------------------------------------------------------------------- AI answer validation
DATA = json.dumps({"page": HOME + "acupuncture/", "words": 120, "impressions": 1941, "position": 27.50, "query": "acupuncture clinic"})


def test_valid_ai_answer_passes():
    text = ("Location: <title> of https://example.org/clinic/acupuncture/\nCurrent version: Acupuncture\n"
            "Suggested version: Acupuncture Clinic – Treatments and First Visit\nWhy: the page has 1,941 impressions at position 27.5 "
            "for “acupuncture clinic”.")
    q = validate_ai_text(text, url=HOME + "acupuncture/", data_blob=DATA, required_labels=("Location", "Suggested version"))
    assert q["passed"], q["problems"]


@pytest.mark.parametrize("text,problem", [
    ("Location: acupuncture\nSuggested version: x\nImprove SEO and create high-quality content.", "Generic advice"),
    ("Location: acupuncture\nSuggested version: x\nThis keyword has a search volume of 5,400.", "metrics that are not in the data"),
    ("Location: acupuncture\nSuggested version: x\nThe page gets 8,200 impressions.", "Numbers not found"),
    ("Location: acupuncture\nSuggested version: x\nThis will rank on the first page.", "Promises"),
    ("Suggested version: x\nacupuncture", "Missing parts: Location"),
    ("Location: the homepage\nSuggested version: x", "Does not name the page"),
])
def test_bad_ai_answers_are_caught(text, problem):
    q = validate_ai_text(text, url=HOME + "acupuncture/", data_blob=DATA, required_labels=("Location", "Suggested version"))
    assert not q["passed"] and any(problem in p for p in q["problems"]), q["problems"]


def test_invented_metric_and_ungrounded_number_need_manual_review():
    q = validate_ai_text("Location: acupuncture\nSuggested version: x\nKeyword difficulty is 71.", url=HOME + "acupuncture/", data_blob=DATA,
                         required_labels=("Location",))
    assert q["verdict"] == "manual_review"


def test_metric_in_the_data_is_allowed():
    blob = json.dumps({"search volume": "Not available", "impressions": 300})
    assert validate_ai_text("Search volume is not available; Search Console shows 300 impressions.", url=None, data_blob=blob)["passed"]


def test_longer_answer_is_not_better_by_itself():
    short = "Location: acupuncture\nSuggested version: Acupuncture Clinic – First Visit"
    long_generic = short + "\n" + "You should improve SEO and create high-quality content for users. " * 10
    a = validate_ai_text(short, url=HOME + "acupuncture/", data_blob=DATA, required_labels=("Location", "Suggested version"))
    b = validate_ai_text(long_generic, url=HOME + "acupuncture/", data_blob=DATA, required_labels=("Location", "Suggested version"))
    assert a["passed"] and not b["passed"]


def test_ai_data_carries_page_intelligence_and_history():
    ctx = make_ctx(services=["Acupuncture"], rejected={"thin_content": [{"url": HOME + "x/", "note": "seasonal page"}]})
    p = page(HOME + "author/admin/", title="admin", words=42)
    d = R.ai_data(rec(p.url, "thin_content"), p, ctx)
    assert d["page_intelligence"]["type"] == "author_archive" and d["page_intelligence"]["action"] == "review_indexability"
    assert d["project"]["business"]["verified_services"] == ["Acupuncture"]
    assert "unverified_assumptions" in d["project"]["business"]
    assert d["history"]["similar_rejected"] == 1


def test_source_states_for_a_url_without_data():
    ctx = make_ctx(gsc={HOME: {"impressions": 10.0, "clicks": 0.0}}, keywords={}, gsc_property="sc-domain:example.org")
    srcs = {s["source"]: s for s in ctx.sources(HOME + "nothing-here/")}
    assert srcs["Search Console"]["state"] == NO_DATA and srcs["Keyword research"]["state"] == NO_DATA
    assert srcs["SERP / competitors"]["state"] == NOT_CHECKED


# ------------------------------------------------------------------------------------------------- through the API (database-backed)
def test_recommendations_api_returns_analysis_and_isolates_projects(client, auth, crawled):
    from app.db import session_scope
    from app.intelligence.context import ProjectContext as PC
    from app.models import GscRow, Site

    sid = crawled["site"]["id"]
    items = client.get(f"/api/sites/{sid}/recommendations", headers=auth, params={"per_page": 50}).json()["items"]
    assert items
    for it in items:
        a = it["action"]["analysis"]
        assert a["classification"] in R.CLASSIFICATIONS and a["quality"]["verdict"] and a["confidence"] in ("High", "Medium", "Low")
        assert a["page"]["type"] in P.TYPES and {s["source"] for s in a["sources"]} >= {"Website crawl", "Search Console"}
    # another project's Search Console data never reaches this project's context
    other = client.post("/api/sites", headers=auth, json={"name": "Isolation other", "url": "https://other.example.net/"}).json()
    with session_scope() as db:
        db.add(GscRow(site_id=other["id"], dataset="query_page", day=date(2026, 12, 1), query="secret query", page="https://other.example.net/",
                      clicks=1, impressions=99, position=3.0))
        db.flush()
        ctx = PC(db, db.get(Site, sid))
        assert "secret query" not in json.dumps(ctx.prompt_block(), default=str)
        assert all("other.example.net" not in k for k in ctx.gsc_pages)
        own = PC(db, db.get(Site, other["id"]))
        assert own.gsc_for("https://other.example.net/")["impressions"] == 99
    client.delete(f"/api/sites/{other['id']}", headers=auth)


def test_ai_suggest_prompt_includes_intelligence_and_quality_is_recorded(client, auth, crawled, monkeypatch):
    from app.ai_providers import providers as ai_prov

    sid = crawled["site"]["id"]
    seen = []

    def handler(req: httpx.Request):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "Location: page\nSuggested version: x\nImprove SEO."},
                                                      "finish_reason": "stop"}]})

    monkeypatch.setattr(ai_prov, "make_client", lambda t: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=t))
    client.put("/api/ai/providers/groq", headers=auth, json={"api_key": "gsk_test0123456789abcdefghij"})
    client.put("/api/ai/routes", headers=auth, json={"default": {"provider": "groq"}})
    try:
        r = client.get(f"/api/sites/{sid}/recommendations", headers=auth, params={"q": "title"}).json()["items"][0]
        out = client.post(f"/api/recommendations/{r['id']}/ai-suggest", headers=auth)
        assert out.status_code == 200
        prompt = seen[0]["messages"][1]["content"]
        assert "page_intelligence" in prompt and "verified_services" in prompt and "Alternatives considered" in prompt
        # the generic answer is stored as-is (no silent rewrite) and the deterministic check flags it
        again = client.get(f"/api/sites/{sid}/recommendations", headers=auth, params={"q": "title"}).json()["items"]
        mine = next(i for i in again if i["id"] == r["id"])
        q = mine["action"]["analysis"]["ai_quality"]
        assert not q["passed"] and any("Generic advice" in p for p in q["problems"])
        # generic /ai/run returns a quality block too, with the project context in the prompt
        gen = client.post("/api/ai/run", headers=auth, json={"task": "prioritise_fixes", "site_id": sid})
        assert gen.status_code == 200, gen.text
        assert gen.json()["quality"]["checks"]["no_generic_advice"] is False
        assert "project_context" in seen[-1]["messages"][1]["content"]
    finally:
        client.put("/api/ai/routes", headers=auth, json={})
        client.delete("/api/ai/providers/groq", headers=auth)
