"""Six separate SEO scores: exact calculations, missing data shown as Not available (never a pass, never 0), coverage and confidence,
topic-based keyword coverage, the deterministic diagnosis and the validated AI diagnosis. Read only. No network."""
from __future__ import annotations

import json
from types import SimpleNamespace as NS

from app.audit import site_health
from app.db import session_scope
from app.models import AiRun, Crawl, Issue, OptChange, Page, Recommendation, Setting, Site
from app.services import seo_scores
from tests.test_page_report import _setup
from tests.test_qrm import new_user


def _scores(client, h, site):
    r = client.get(f"/api/sites/{site['id']}/seo-scores", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def test_six_separate_scores_with_coverage_confidence_and_explanations(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "sc-a@example.com")
    d = _scores(client, h, site)
    assert set(d["scores"]) == {"technical", "on_page", "content", "visibility", "keywords", "overall"}
    for s in d["scores"].values():
        assert {"label", "score", "explanation", "coverage", "confidence", "issues", "improvements", "not_available_reason"} <= set(s)
        assert (s["score"] is None) == (s["confidence"] == "none") and (s["score"] is None) == bool(s["not_available_reason"])
    assert d["scores"]["technical"]["score"] is None and "not available" in d["scores"]["technical"]["not_available_reason"].lower()
    vis = d["scores"]["visibility"]
    assert vis["score"] is not None and vis["metrics"]["impressions"] == 186 and vis["metrics"]["clicks"] == 6  # 2 days x (40+10+5+8+30) / (1+2)
    assert "Google Trends does not change these scores" in d["note"]
    assert [q["question"] for q in d["diagnosis"]] == list(seo_scores.QUESTIONS)


def test_on_page_formula_skips_missing_data_instead_of_passing_it():
    spec = {"a": ("A", 2), "b": ("B", 1), "c": ("C", 1)}
    val, cov, issues, ps = seo_scores._check_table({"u1": {"a": True, "b": True, "c": None}, "u2": {"a": False, "b": True, "c": True}}, spec, {})
    assert ps == {"u1": 100.0, "u2": 50.0} and val == 75.0  # u1: c not applicable (left out), u2: 2 of 4 weight points
    assert round(cov, 3) == round(5 / 6, 3) and issues == [{"check": "a", "title": "A", "failed": 1, "applicable": 2, "examples": ["u2"]}]


def test_placeholder_and_archive_pages_fail_content_and_missing_meta_fails_on_page(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "sc-b@example.com")
    with session_scope() as db:
        crawl_id = db.query(Page.crawl_id).filter(Page.url == u["ppc"]).scalar()
        for path, title in (("2025/10/22/hello-world/", "Hello world! – Acme"), ("category/uncategorized/", "Uncategorized – Acme")):
            db.add(Page(crawl_id=crawl_id, url=u["home"] + path, status_code=200, is_html=True, indexable=True, title=title, h1=title, word_count=40,
                        data={"headings": [{"level": 1, "text": title}]}))
    d = _scores(client, h, site)
    real = next(i for i in d["scores"]["content"]["issues"] if i["check"] == "real_content")
    assert real["failed"] == 2 and real["applicable"] == 7
    meta = next(i for i in d["scores"]["on_page"]["issues"] if i["check"] == "meta_present")
    assert meta["failed"] == 3 and u["ppc"].rstrip("/") in [x.rstrip("/") for x in meta["examples"]] + [u["ppc"].rstrip("/")]
    fix = next(q for q in d["diagnosis"] if q["question"] == "fix_first")
    assert fix["points"][0].startswith("Real content (not a placeholder or archive page) (2 page(s)")


def test_technical_score_is_site_health_v2_with_the_per_type_cap_explained(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "sc-c@example.com")
    with session_scope() as db:
        crawl = db.query(Crawl).filter(Crawl.site_id == site["id"]).one()
        ids = {p.url: p.id for p in db.query(Page).filter(Page.crawl_id == crawl.id)}
        for url in ids:  # every page misses a meta description: one medium issue type on 100% of pages
            db.add(Issue(crawl_id=crawl.id, page_id=ids[url], url=url, rule_id="description_missing", severity="medium", category="content", details={}))
        db.flush()
        site_health.record_original(db, crawl)
        headline = site_health.headline(crawl)
    t = _scores(client, h, site)["scores"]["technical"]
    assert headline == 98.0 and t["score"] == 98.0 and t["pages_checked"] == 5  # medium weight 2 x share factor 1.0: only 2 points for 5 of 5 pages
    why = next(q for q in _scores(client, h, site)["diagnosis"] if q["question"] == "why_score")
    assert "affects 5 of 5 page(s) but deducts only 2.0 point(s)" in " ".join(why["points"])


def test_legacy_crawl_is_labelled_not_presented_as_v2(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "sc-d@example.com")
    with session_scope() as db:
        db.query(Crawl).filter(Crawl.site_id == site["id"]).one().score = 74.4
    t = _scores(client, h, site)["scores"]["technical"]
    assert t["score"] == 74.4 and t["legacy"] and t["coverage"] is None and t["confidence"] == "low" and "Legacy v1" in t["explanation"]


def test_no_search_console_means_not_available_and_no_overall_from_technical_checks_alone(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "sc-e@example.com", gsc=False)
    d = _scores(client, h, site)
    vis, kw_, ov = d["scores"]["visibility"], d["scores"]["keywords"], d["scores"]["overall"]
    assert vis["score"] is None and vis["coverage"] is None and "Search Console" in vis["not_available_reason"]
    assert kw_["score"] is None and "Keyword Research" in kw_["not_available_reason"]
    assert ov["score"] is None and "technical and on-page checks alone cannot show" in ov["not_available_reason"]
    assert d["evidence"]["search_console_rows"] == 0
    assert any("Search performance data" in p for p in next(q for q in d["diagnosis"] if q["question"] == "missing_elements")["points"])


def test_keyword_coverage_counts_topics_and_flags_narrow_research():
    from app.optimization.opportunities import norm_url
    pages = {norm_url("https://x.test/skin/"): NS(url="https://x.test/skin/", title="Holistic Skin Care", h1="Holistic Skin Care")}
    kws = [{"keyword": f"holistic skin care {w}", "cluster": "holistic skin care", "intent": "local_commercial", "page": "https://x.test/skin/",
            "decision": "improve", "score": 30, "impressions": None, "position": None, "cannibalisation": []} for w in ("near me", "prices", "reviews", "clinic")]
    kws.append({"keyword": "naturopathy clinic", "cluster": "naturopathy clinic", "intent": "local_commercial", "page": None, "decision": "create",
                "score": 20, "impressions": None, "position": None, "cannibalisation": []})
    s = seo_scores.keyword_coverage(kws, "Stage 2 keyword research #1", "", pages)
    assert len(s["topics"]) == 2 and s["business_keywords"] == 5  # five keywords, two topics
    assert s["components"][0]["value"] == 50.0 and s["components"][2]["value"] is None  # ranking not measured: left out, not passed
    assert s["confidence"] == "low" and "Few topics" in s["explanation"] and s["unmapped"] == ["naturopathy clinic"]


def test_overall_needs_real_search_evidence():
    base = {"score": 80.0, "confidence": "medium", "improvements": [], "label": "x", "key": "x"}
    sc = {k: {**base, "key": k, "label": seo_scores.LABELS[k]} for k in ("technical", "on_page", "content")}
    sc["visibility"] = {**base, "key": "visibility", "label": "v", "score": None}
    sc["keywords"] = {**base, "key": "keywords", "label": "k", "confidence": "low"}
    assert seo_scores.overall(sc)["score"] is None
    sc["visibility"] = {**base, "key": "visibility", "label": "v", "score": 40.0}
    o = seo_scores.overall(sc)
    assert o["score"] == round((80 * 20 * 3 + 40 * 25 + 80 * 15) / 100, 1) and o["confidence"] == "low" and o["coverage"] == 100.0  # one low-confidence input


def test_scores_are_read_only_and_isolated(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "sc-f@example.com")
    with session_scope() as db:
        before = (sorted((r.id, r.status) for r in db.query(Recommendation).filter(Recommendation.site_id == site["id"])),
                  db.query(OptChange).count(), db.query(Setting).count(), [(p.title, p.meta_description) for p in db.query(Page).order_by(Page.id)])
    _scores(client, h, site)
    with session_scope() as db:
        after = (sorted((r.id, r.status) for r in db.query(Recommendation).filter(Recommendation.site_id == site["id"])),
                 db.query(OptChange).count(), db.query(Setting).count(), [(p.title, p.meta_description) for p in db.query(Page).order_by(Page.id)])
    assert before == after
    other = new_user(client, "sc-f2@example.com")
    assert client.get(f"/api/sites/{site['id']}/seo-scores", headers=other).status_code == 404
    assert client.post(f"/api/sites/{site['id']}/seo-scores/ai-diagnosis", headers=other, json={}).status_code == 404


def test_folder_project_scores_only_its_own_pages(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "sc-g@example.com")
    with session_scope() as db:
        s = db.get(Site, site["id"])
        crawl_id = db.query(Page.crawl_id).filter(Page.url == u["ppc"]).scalar()
        s.url = u["home"] + "imc/"
        db.add(Page(crawl_id=crawl_id, url=u["home"] + "imc/clinic/", status_code=200, is_html=True, indexable=True, title="Clinic", h1="Clinic",
                    meta_description="Our clinic.", word_count=500, data={"headings": [{"level": 1, "text": "Clinic"}]}))
    d = _scores(client, h, site)
    assert d["evidence"]["pages_scored"] == 1 and all("/imc/" in p["url"] for p in d["pages"])


# ============================================================================ AI diagnosis
def _fake_ai(monkeypatch, reply):
    from app.ai_providers import manager, providers

    def resolve(db, user, task, provider=None, model=None):
        return {"provider": "openai", "model": "gpt-test", "api_key": "sk-secret-test", "_task": task, "_owner_id": user.id}

    async def chat(cfg, system, prompt, max_tokens=2048):
        return reply if isinstance(reply, str) else json.dumps(reply)
    monkeypatch.setattr(manager, "resolve", resolve)
    monkeypatch.setattr(providers, "chat", chat)


def test_ai_diagnosis_keeps_only_grounded_answers_and_saves_nothing(client, fixture_site, monkeypatch):
    h, site, u = _setup(client, fixture_site, "sc-h@example.com")
    _fake_ai(monkeypatch, {"answers": [
        {"question": "seo_not_done", "answer": "Most pages have no meta description.", "verified": True},
        {"question": "fix_first", "answer": "Fixing this will bring 500 more visitors a month.", "verified": False},
        {"question": "made_up", "answer": "x", "verified": True}]})
    with session_scope() as db:
        n = (db.query(OptChange).count(), db.query(Recommendation).count())
    r = client.post(f"/api/sites/{site['id']}/seo-scores/ai-diagnosis", headers=h, json={})
    assert r.status_code == 200, r.text
    d = r.json()
    assert [a["question"] for a in d["answers"]] == ["seo_not_done"] and d["dropped"] == 2 and d["prompt_version"] == "seo_diagnosis/v1"
    assert "sk-secret-test" not in r.text
    with session_scope() as db:
        run = db.query(AiRun).filter(AiRun.run_uid == d["run_uid"]).one()
        assert run.task == "seo_diagnosis" and run.validation["checks"]["no_unsupported_claims"] is False
        assert (db.query(OptChange).count(), db.query(Recommendation).count()) == n


def test_ai_diagnosis_bad_reply_and_privacy_refusal(client, fixture_site, monkeypatch):
    from app.ai_providers import manager
    from app.ai_providers.errors import AIConfigError
    h, site, u = _setup(client, fixture_site, "sc-i@example.com")
    _fake_ai(monkeypatch, "Sure, here you go")
    assert client.post(f"/api/sites/{site['id']}/seo-scores/ai-diagnosis", headers=h, json={}).status_code == 422

    def refuse(*a, **k):
        raise AIConfigError("Privacy settings do not allow sending website data to hosted AI providers.")
    monkeypatch.setattr(manager, "resolve", refuse)
    r = client.post(f"/api/sites/{site['id']}/seo-scores/ai-diagnosis", headers=h, json={})
    assert r.status_code == 400 and "Privacy" in r.text


def test_keywords_made_from_the_sites_own_titles_are_not_coverage_evidence():
    titles = {"available": True, "job_id": 30, "report": {"profile": {"source": "AI reading of page titles (no Business Profile)"},
                                                           "seeds": ["integrative medical center", "hello world!", "sample page", "holistic skin care"]}}
    kws = [{"keyword": "holistic skin care near me", "intent": "local_commercial", "cluster": "holistic skin care", "page": "https://x.test/imc/holistic-skin-care/",
            "decision": "improve", "impressions": None, "score": 50}]
    b = seo_scores.keyword_basis(titles, kws)
    assert b["circular"] and b["placeholder_seeds"] == ["hello world!", "sample page"]
    s = seo_scores.keyword_coverage(kws, "Stage 2 keyword research #30", "/imc", {}, (), b)
    assert s["score"] is None and s["confidence"] == "none" and "circular" in s["not_available_reason"] and "hello world!" in s["not_available_reason"]
    profiled = {**titles, "report": {**titles["report"], "profile": {"source": "Business Profile"}}}
    assert not seo_scores.keyword_basis(profiled, kws)["circular"]
    seen = [dict(kws[0], impressions=40)]
    assert not seo_scores.keyword_basis(titles, seen)["circular"] and seo_scores.keyword_basis(titles, seen)["search_console"]
    assert not seo_scores.keyword_basis({"available": False}, kws)["circular"]  # Search Console queries only: never seeded from titles


def test_visibility_explains_query_level_and_page_level_totals_separately(client, fixture_site):
    from app.models import GscRow
    h, site, u = _setup(client, fixture_site, "sc-vis@example.com")
    vis = _scores(client, h, site)["scores"]["visibility"]
    m = vis["metrics"]
    assert m["level"] == "query" and m["query_level"] == {"clicks": m["clicks"], "impressions": m["impressions"]} and m["page_level"] is None
    assert "query-level data" in vis["explanation"] and "Page-level totals: Not available" in vis["explanation"]
    with session_scope() as db:
        days = sorted({r.day for r in db.query(GscRow).filter(GscRow.site_id == site["id"], GscRow.dataset == "query_page")})
        for d in days:
            db.add(GscRow(site_id=site["id"], dataset="page", day=d, page=u["ppc"], clicks=9, impressions=200, position=8.0))
            db.add(GscRow(site_id=site["id"], dataset="page", day=d, page="https://other-project.test/x/", clicks=99, impressions=999, position=3.0))
    vis = _scores(client, h, site)["scores"]["visibility"]
    m2 = vis["metrics"]
    lo, hi = m["period"].split(" to ")
    days = [d for d in days if lo <= d.isoformat() <= hi]  # only the score's 28-day window counts
    assert m2["page_level"] == {"clicks": 9 * len(days), "impressions": 200 * len(days)}  # another host's page is not this project's
    assert (m2["clicks"], m2["impressions"], vis["score"]) == (m["clicks"], m["impressions"], vis["score"])  # the score still uses query-level data
    assert f"{9 * len(days)} clicks, {200 * len(days)} impressions" in vis["explanation"] and "anonymised queries" in vis["explanation"]
