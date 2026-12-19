"""Stage 3: SEO Growth Strategy on top of the Growth Plan and the Stage 2 research. Topic clusters, page plans, new content with briefs,
internal linking between existing pages only, technical tasks with impact, competitor sets, a prioritised 30/60/90 roadmap, baseline
tracking and optional AI brief help. Planning only: nothing on the website, in the metadata or in any approval status changes.
No network: AI calls are faked."""
from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path

import pytest

from app.db import session_scope
from app.models import AiRun, GscRow, Job, Link, OptChange, Page, Recommendation, Setting, utcnow
from tests.test_page_report import END, _setup
from tests.test_qrm import new_user

APP = Path(__file__).resolve().parents[1] / "app"
STAGE3 = {"clusters", "content_strategy", "ctr", "competitor_strategy"}


def _plan(client, h, site):
    r = client.get(f"/api/sites/{site['id']}/growth-plan", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def _state(site_id):
    with session_scope() as db:
        return (sorted((r.id, r.status) for r in db.query(Recommendation).filter(Recommendation.site_id == site_id)),
                sorted((c.id, c.status) for c in db.query(OptChange).filter(OptChange.site_id == site_id)),
                sorted((p.url, p.title, p.meta_description, p.h1) for p in db.query(Page).join(Job, Job.id == Job.id, isouter=True)
                       .filter(Page.url.like(f"%acme-pr-{site_id}%")).limit(50)))


def _research(site_id, base, rows, competitors=(), directories=()):
    """A completed Stage 2 keyword research job for the project (the shape the research job stores)."""
    def row(keyword, intent="commercial_investigation", page=None, decision="improve", impressions=None, position=None, clicks=0, score=50,
            new_type=None, volume=None, comps=(), cluster=None, service=None):
        return {"keyword": keyword, "cluster": cluster or keyword, "intent_class": intent, "intent_label": intent.replace("_", " ").capitalize(),
                "intent_uncertain": False, "off_topic": False, "service_match": service, "volume": volume, "score": score,
                "score_detail": {"confidence": "medium"}, "gsc": {"impressions": impressions, "clicks": clicks, "position": position} if impressions else None,
                "mapping": {"page": page, "decision": decision, "new_page_type": new_type, "cannibalisation": []},
                "competitor_pages": {d: f"https://{d}/x" for d in comps}, "declining": False, "intent_detail": {"other_places": []}}
    with session_scope() as db:
        j = Job(site_id=site_id, kind="keyword_research", status="completed", progress=1.0, created_at=utcnow(),
                result={"schema_version": 2, "strategy": [], "keywords": [row(**r) for r in rows], "competitors": list(competitors),
                        "directories": list(directories), "data_sources": {"search_results": {"error": None}}})
        db.add(j)
        db.flush()
        return j.id


# ============================================================================ sections, read-only
def test_plan_adds_stage3_sections_and_changes_nothing(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "s3-a@example.com")
    before = _state(site["id"])
    p = _plan(client, h, site)
    assert STAGE3 <= set(p["sections"]) and {"topic_clusters", "content_opportunities", "technical_tasks", "quick_wins"} <= set(p["cards"])
    ov = p["strategy"]["overview"]
    assert ov["status"] == "limited" and any("keyword research" in x.lower() for x in ov["limits"]) and "Search Console" in ov["basis"]
    assert p["strategy"]["stage2"]["available"] is False
    assert "nothing here changes your website" in p["strategy"]["safety"].lower()
    assert _state(site["id"]) == before  # recommendation and approval statuses, change statuses and page data unchanged
    with session_scope() as db:
        assert db.get(Setting, f"growth_baseline:{site['id']}") is None  # building the plan writes no baseline


def test_clusters_from_search_console_when_there_is_no_research(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "s3-b@example.com")
    cl = {c["primary_keyword"]: c for c in _plan(client, h, site)["sections"]["clusters"]["items"]}
    c = next(c for k, c in cl.items() if "ppc" in k)
    assert c["pillar_page"] == u["ppc"] and c["opportunity_score"] is None and "Stage 2" in c["opportunity_score_note"]
    assert c["impressions"] > 0 and c["confidence"] in ("medium", "low") and c["intent_label"]
    for c in cl.values():  # every pillar and supporting page belongs to this project
        assert all(x.startswith(f"https://acme-pr-{site['id']}.test/") for x in c["reusable_pages"])


def test_stage2_research_drives_clusters_content_briefs_and_competitor_sets(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "s3-c@example.com")
    b = f"https://acme-pr-{site['id']}.test"
    _research(site["id"], b, [
        {"keyword": "ppc management chicago", "page": u["ppc"], "impressions": 80, "position": 12.0, "score": 66, "service": "PPC management",
         "cluster": "ppc management"},
        {"keyword": "ppc management", "page": u["ppc"], "impressions": 16, "position": 30.0, "score": 40, "cluster": "ppc management"},
        {"keyword": "google shopping ads audit", "decision": "create", "new_type": "service page", "volume": 90, "score": 48, "comps": ["rival.test"]},
        {"keyword": "how much does ppc management cost?", "intent": "informational", "decision": "create", "new_type": "supporting article",
         "volume": 40, "score": 30, "cluster": "ppc management"},
        {"keyword": "seo services", "page": "https://other-project.test/seo/", "impressions": 50, "position": 8.0},  # outside the project: never used
    ], competitors=[{"domain": "rival.test", "name": "Rival", "type": "Direct", "local": True, "location": "Springfield, IL", "services_in_common": ["PPC"]},
                    {"domain": "kin.test", "name": "Kin", "type": "Indirect", "local": False}],
       directories=[{"domain": "clutch.co", "kind": "directory", "pages": ["https://clutch.co/x"]},
                    {"domain": "wellness.test", "kind": "informational", "pages": ["https://wellness.test/blog/a"], "note": "content source"}])
    p = _plan(client, h, site)
    s = p["sections"]
    assert p["strategy"]["stage2"]["available"] is True and p["strategy"]["overview"]["basis"].startswith("Stage 2")
    assert "other-project.test" not in json.dumps(s)  # a page outside the project is never mapped, linked or proposed
    cl = next(c for c in s["clusters"]["items"] if c["name"] == "ppc management")
    assert cl["pillar_page"] == u["ppc"] and cl["opportunity_score"] == 66 and cl["business_relevance"] in ("high", "medium", "supporting")
    assert cl["primary_keyword"] == "ppc management chicago" and "ppc management" in cl["supporting_keywords"]
    content = {c["primary_keyword"]: c for c in s["content_strategy"]["items"]}
    audit = content["google shopping ads audit"]
    assert audit["content_type"] == "Service page" and audit["url"].startswith(b + "/") and audit["opportunity_score"] == 48
    assert any("Confirm the business offers" in x for x in audit["facts_to_confirm"])  # never assumes the service exists
    br = audit["brief"]
    assert {"title", "target_url", "primary_keyword", "supporting_keywords", "search_intent", "target_audience", "objective", "outline", "questions",
            "topics", "internal_links", "cta", "competitor_insights", "quality_requirements"} <= set(br)
    assert any("rival.test" in x for x in br["competitor_insights"]) and br["cta"]["destination"] == u["contact"]
    assert "Not available" in br["target_audience"][0]  # no verified audience in a Business Profile: named, not invented
    art = content["how much does ppc management cost?"]
    assert art["questions"] and art["content_type"] in ("Educational resource", "Commercial landing page", "Supporting article")
    assert any(lk["to"] == u["ppc"] for lk in art["internal_links"])  # the article supports the existing pillar instead of duplicating it
    assert all(not c["url"] or c["url"] not in {u["ppc"], u["svc"], u["home"]} for c in content.values())  # no page that already exists
    sets = s["competitor_strategy"]["sets"]
    assert [c["domain"] for c in sets["direct"]] == ["rival.test"] and [c["domain"] for c in sets["local"]] == ["rival.test"]
    assert [c["domain"] for c in sets["industry"]] == ["kin.test"] and [d["domain"] for d in sets["directories"]] == ["clutch.co"]
    assert [d["domain"] for d in sets["informational"]] == ["wellness.test"]
    assert "no access to competitors' rankings" in s["competitor_strategy"]["note"].lower()
    # one brief, readable for a writer, and only for this project's owner
    r = client.get(f"/api/sites/{site['id']}/growth-plan/briefs/{br['id']}", headers=h)
    assert r.status_code == 200 and r.json()["markdown"].startswith("# Content brief:") and "## Quality requirements" in r.json()["markdown"]
    assert client.get(f"/api/sites/{site['id']}/growth-plan/briefs/{br['id']}", headers=new_user(client, "s3-c2@example.com")).status_code == 404
    assert client.get(f"/api/sites/{site['id']}/growth-plan/briefs/br:nope", headers=h).status_code == 404


def test_page_plans_are_grounded_in_the_crawled_page(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "s3-d@example.com")
    items = {i["url"]: i for i in _plan(client, h, site)["sections"]["existing_pages"]["items"]}
    it = items[u["ppc"]]
    assert it["primary_keyword"] == "ppc management chicago" and "chicago ppc consultant" in it["supporting_keywords"]
    a = it["assessment"]
    assert a["title"] == "PPC Management | Acme" and a["h1"] == "Acme PPC Management" and a["images_missing_alt"] == 1 and "Organization" in a["schema_types"]
    assert it["recommended_headings"]["h2"][:3] == ["Our Process", "Why Work With Us", "FAQ"]
    assert it["measurement"].startswith("Search Console for " + u["ppc"]) and it["confidence"] in ("medium", "high", "low")
    assert "promised" in it["expected_benefit"] and it["problems"]


def test_internal_links_only_between_existing_unlinked_pages(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "s3-e@example.com")
    with session_scope() as db:  # an orphan page in the sitemap
        crawl_id = db.query(Page.crawl_id).filter(Page.url == u["ppc"]).scalar()
        db.add(Page(crawl_id=crawl_id, url=u["ppc"] + "google-ads/", status_code=200, is_html=True, indexable=True, in_sitemap=True, inlinks=0,
                    title="Google Ads", h1="Google Ads", word_count=300, text="Google Ads management.", data={}))
    s = _plan(client, h, site)["sections"]["internal_linking"]
    assert any(o["page"] == u["ppc"] + "google-ads/" for o in s["orphans"])
    with session_scope() as db:
        urls = {p.url for p in db.query(Page).filter(Page.crawl_id == crawl_id)}
        have = {(lk.source_url, lk.target_url) for lk in db.query(Link).filter(Link.crawl_id == crawl_id)}
    for lk in s["plan"]:
        assert lk["source"] in urls and lk["destination"] in urls and (lk["source"], lk["destination"]) not in have
        assert lk["anchor"] and lk["reason"] and lk["confidence"] and lk["relationship"]
    assert max([sum(1 for x in s["plan"] if x["destination"] == d) for d in {x["destination"] for x in s["plan"]}] or [0]) <= 3


def test_roadmap_prioritised_with_reasons_and_capacity(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "s3-f@example.com")
    with session_scope() as db:
        for i, rule in enumerate(["missing_meta_description", "missing_h1", "thin_content", "images_missing_alt", "large_images", "missing_canonical"]):
            db.add(Recommendation(site_id=site["id"], rule_id=rule, url=u["ppc"] if i % 2 else u["svc"], title=rule.replace("_", " ").capitalize(),
                                  category="content", severity="high" if i == 0 else "low", priority=80 - i, status="pending", source="audit",
                                  why="Found by the crawler.", fix="Fix it.", difficulty="easy"))
    p = _plan(client, h, site)
    road = p["sections"]["roadmap"]
    tasks = road["tasks"]
    assert tasks and tasks[-1]["kind"] == "review"
    assert {t["window"] for t in tasks} <= {"1-30", "31-60", "61-90"}
    need = {"title", "url", "keyword", "priority", "effort", "dependencies", "expected_benefit", "success_measure", "completion", "owner", "instructions",
            "score", "score_detail", "why_now"}
    assert all(need <= set(t) for t in tasks)
    work = [t for t in tasks if t["kind"] != "review"]
    assert road["capacity_per_window"] == 4 and all(sum(t["window"] == w for t in work) <= 4 for w in ("1-30", "31-60", "61-90"))
    for w in ("1-30", "31-60", "61-90"):
        scores = [t["score"] for t in work if t["window"] == w]
        assert scores == sorted(scores, reverse=True)
    assert any(t.get("before_next") for t in work) and all(t["why_now"].startswith("Ranked by") for t in work)
    tech = p["sections"]["technical"]["items"]
    assert tech and all({"business_impact", "certainty", "verification", "severity", "confirmed"} <= set(t) for t in tech)
    assert all(not re.search(r"\d+\s*(more )?(clicks|visitors|leads|sales)\b", t["expected_benefit"]) for t in work)  # no promised figures


def test_baseline_then_measured_change(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "s3-g@example.com")
    before = _state(site["id"])
    assert _plan(client, h, site)["sections"]["tracking"]["baseline"]["recorded"] is False
    r = client.post(f"/api/sites/{site['id']}/growth-plan/baseline", headers=h)
    assert r.status_code == 200 and r.json()["tasks"] > 0
    assert _state(site["id"]) == before  # only the baseline row is written
    with session_scope() as db:  # new Search Console data arrives for the ppc page
        db.add(GscRow(site_id=site["id"], dataset="query_page", day=END - timedelta(days=1), query="ppc management chicago", page=u["ppc"],
                      clicks=6, impressions=60, position=8.0))
    t = _plan(client, h, site)["sections"]["tracking"]["baseline"]
    assert t["recorded"] and t["items"] and any("Google Analytics 4" in m for m in t["missing_metrics"])
    page_items = [i for i in t["items"] if i["url"] == u["ppc"] and i["change"].get("page")]
    assert page_items and page_items[0]["change"]["page"]["impressions"] == 60 and page_items[0]["target"]
    assert client.post(f"/api/sites/{site['id']}/growth-plan/baseline", headers=new_user(client, "s3-g2@example.com")).status_code == 404


# ============================================================================ AI help for a brief
@pytest.fixture()
def brief_site(client, fixture_site):
    h, site, u = _setup(client, fixture_site, f"s3-ai-{id(object())}@example.com")
    _research(site["id"], "", [{"keyword": "google shopping ads audit", "decision": "create", "new_type": "service page", "volume": 90, "score": 48}])
    br = next(c["brief"] for c in _plan(client, h, site)["sections"]["content_strategy"]["items"] if c["primary_keyword"] == "google shopping ads audit")
    return h, site, br


def _fake_resolve(monkeypatch):
    from app.ai_providers import manager

    def resolve(db, user, task, provider=None, model=None):
        return {"provider": "openai", "model": "gpt-test", "api_key": "sk-secret-test", "_task": task, "_owner_id": user.id}
    monkeypatch.setattr(manager, "resolve", resolve)


def test_ai_brief_is_validated_recorded_and_not_saved(client, brief_site, monkeypatch):
    from app.ai_providers import providers
    h, site, br = brief_site
    _fake_resolve(monkeypatch)
    sent = {}

    async def chat(cfg, system, prompt, max_tokens=2048):
        sent["prompt"] = prompt
        return json.dumps({"outline": [{"h2": "What the audit checks", "h3": ["Feed quality", "Save 50% on ads"]},
                                       {"h2": "Award-winning audit team", "h3": []}],
                           "questions": ["How long does an audit take?", "Why do 9 out of 10 accounts waste budget?"]})
    monkeypatch.setattr(providers, "chat", chat)
    changes = _state(site["id"])
    r = client.post(f"/api/sites/{site['id']}/growth-plan/briefs/{br['id']}/ai", headers=h, json={})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["outline"] == [{"h2": "What the audit checks", "h3": ["Feed quality"]}] and d["questions"] == ["How long does an audit take?"]
    assert d["dropped"] == 3 and d["provider"] == "openai" and d["model"] == "gpt-test" and d["prompt_version"] == "content_brief/v1"
    assert "sk-secret-test" not in r.text and "google shopping ads audit" in sent["prompt"]
    with session_scope() as db:
        run = db.query(AiRun).filter(AiRun.run_uid == d["run_uid"]).one()
        assert run.task == "growth_plan" and run.prompt_version == "content_brief/v1" and run.site_id in (None, site["id"])
        assert run.validation["checks"]["schema_valid"] is True and run.validation["checks"]["no_unsupported_claims"] is False
    assert _state(site["id"]) == changes  # nothing saved as a change, nothing published


def test_ai_brief_provider_failure_and_privacy_refusal(client, brief_site, monkeypatch):
    from app.ai_providers import manager, providers
    from app.ai_providers.errors import AIConfigError, AIUnavailableError
    h, site, br = brief_site
    _fake_resolve(monkeypatch)

    async def down(cfg, system, prompt, max_tokens=2048):
        raise AIUnavailableError("provider down")
    monkeypatch.setattr(providers, "chat", down)
    r = client.post(f"/api/sites/{site['id']}/growth-plan/briefs/{br['id']}/ai", headers=h, json={})
    assert r.status_code >= 400 and "provider down" in r.text

    async def junk(cfg, system, prompt, max_tokens=2048):
        return "Sure! Here are some ideas."
    monkeypatch.setattr(providers, "chat", junk)
    r = client.post(f"/api/sites/{site['id']}/growth-plan/briefs/{br['id']}/ai", headers=h, json={})
    assert r.status_code == 422 and "nothing was used" in r.text

    def refuse(db, user, task, provider=None, model=None):
        raise AIConfigError("Privacy settings do not allow sending website data to hosted AI providers such as OpenAI.")
    monkeypatch.setattr(manager, "resolve", refuse)
    sent = []
    monkeypatch.setattr(providers, "chat", lambda *a, **k: sent.append(1))
    r = client.post(f"/api/sites/{site['id']}/growth-plan/briefs/{br['id']}/ai", headers=h, json={})
    assert r.status_code == 400 and "Privacy" in r.text and not sent


# ============================================================================ projects and scope
def test_folder_projects_get_their_own_urls_and_no_parent_pages(client, fixture_site):
    from app.services import growth_plan

    class P:
        def __init__(self, url, title, text):
            self.url, self.path, self.title, self.h1, self.heads = url, url.split(".test")[1], title, title, []
            self.text_stems = growth_plan._stems(text)

    own = [P("https://x.test/imc/massage/", "Massage therapy", "massage therapy for back pain"),
           P("https://x.test/imc/acupuncture/", "Acupuncture", "acupuncture sessions")]
    t = growth_plan._stems("Massage Therapy Springfield")
    assert growth_plan.classify_new(t, own, "commercial", None, True, False, text="Massage Therapy Springfield", places=("springfield",))[0] == "location_landing_page"
    t2 = growth_plan._stems("Integrative Massage Therapy")
    assert growth_plan.classify_new(t2, own, "commercial", None, True, False, text="Integrative Massage Therapy")[0] != "location_landing_page"

    class S:
        url, name = "https://x.test/imc/", "IMC"
    items = growth_plan.new_pages(S, own, [], {"missing_pages": [{"id": "g1", "their_page": {"url": "https://r.test/cupping/", "h1": "Cupping therapy"},
                                                                    "competitor": {"name": "R", "domain": "r.test"}}]}, {"cupping therapy": 30})
    assert items and all(i["url"] is None or i["url"].startswith("https://x.test/imc/") for i in items)
    terms = growth_plan.new_pages(S, own, [], {"missing_pages": [{"id": "g2", "their_page": {"url": "https://r.test/terms/", "h1": "Terms of Service"},
                                                                    "competitor": {"name": "R", "domain": "r.test"}}]}, {})
    assert terms == []  # legal and utility pages are never content ideas


def test_another_account_cannot_read_or_write_the_plan(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "s3-h@example.com")
    other = new_user(client, "s3-h2@example.com")
    assert client.get(f"/api/sites/{site['id']}/growth-plan", headers=other).status_code == 404
    assert client.post(f"/api/sites/{site['id']}/growth-plan/baseline", headers=other).status_code == 404


def test_stage3_never_touches_wordpress_or_live_metadata():
    for f in ("services/growth_strategy.py", "services/growth_plan.py"):
        src = (APP / f).read_text(encoding="utf-8")
        assert "wordpress" not in src.lower() and "publish(" not in src
        assert not re.search(r"\.(status|title|meta_description|h1)\s*=(?!=)|set_status\(", src)  # no status or metadata assignment


def test_other_ranking_pages_support_the_pillar_and_get_a_link(client, fixture_site):
    h, site, u = _setup(client, fixture_site, "s3-i@example.com")
    with session_scope() as db:  # the blog post also ranks for the pillar's main search
        for d in range(3):
            db.add(GscRow(site_id=site["id"], dataset="query_page", day=END - timedelta(days=d), query="ppc management chicago", page=u["blog"],
                          clicks=0, impressions=10, position=25.0))
        crawl_id = db.query(Page.crawl_id).filter(Page.url == u["ppc"]).scalar()
        linked = db.query(Link).filter(Link.crawl_id == crawl_id, Link.source_url == u["blog"], Link.target_url == u["ppc"]).count() > 0
    s = _plan(client, h, site)["sections"]
    c = next(c for c in s["clusters"]["items"] if c["pillar_page"] == u["ppc"])
    assert u["blog"] in c["supporting_pages"]
    plan = {(x["source"], x["destination"]) for x in s["internal_linking"]["plan"]}
    assert ((u["blog"], u["ppc"]) in plan) is (not linked)  # suggested only when the blog does not link to the pillar yet


def test_competitor_topics_and_calls_to_action_are_clean():
    from types import SimpleNamespace as NS

    from app.services import growth_strategy
    from app.services.growth_plan import clean_topic
    assert clean_topic("Generative Engine Optimization for Local Business | Guide") == "Generative Engine Optimization for Local Business"
    assert clean_topic("The Importance of Healthcare Website ADA Compliance in 2026") == "The Importance of Healthcare Website ADA Compliance"
    assert clean_topic("Best CRM Tools (Updated) - Rival Co") == "Best CRM Tools" and clean_topic("Cross-platform apps") == "Cross-platform apps"
    pg = lambda url, inl=1: NS(url=url, indexable=True, inlinks=inl)  # noqa: E731
    pages = {p.url: p for p in [pg("https://x.test/admin_scheduler/", 40), pg("https://x.test/free-quote/", 3), pg("https://x.test/contact-us/", 2)]}
    assert growth_strategy._contact(pages) == "https://x.test/contact-us/"
    del pages["https://x.test/contact-us/"]
    assert growth_strategy._contact(pages) == "https://x.test/free-quote/"
    assert growth_strategy._contact({"https://x.test/admin_scheduler/": pg("https://x.test/admin_scheduler/")}) is None


def test_a_deleted_projects_research_and_baseline_never_reach_a_new_project_with_the_same_id(client, fixture_site):
    """Jobs and settings have no foreign key to the project, and SQLite can give a deleted project's id to the next new one."""
    from datetime import datetime

    from app.models import Site
    h, site, u = _setup(client, fixture_site, "s3-j@example.com")
    _research(site["id"], "", [{"keyword": "google shopping ads audit", "decision": "create", "new_type": "service page", "volume": 90}])
    with session_scope() as db:  # as if the research and the baseline were made for an earlier project that had this id
        db.query(Job).filter(Job.site_id == site["id"]).update({Job.created_at: datetime(2020, 1, 1)})
        db.add(Setting(key=f"growth_baseline:{site['id']}", value={"recorded_at": "2020-01-01T00:00:00", "period": {}, "tasks": {}}))
        assert db.get(Site, site["id"]).created_at > datetime(2020, 1, 2)
    p = _plan(client, h, site)
    assert p["strategy"]["stage2"]["available"] is False and p["sections"]["tracking"]["baseline"]["recorded"] is False
    assert client.get(f"/api/sites/{site['id']}/seo-strategy", headers=h).json()["available"] is False
    assert client.get(f"/api/sites/{site['id']}/keyword-research", headers=h).json() == []
    with session_scope() as db:
        jid = db.query(Job.id).filter(Job.site_id == site["id"], Job.kind == "keyword_research").scalar()
    assert client.get(f"/api/sites/{site['id']}/keyword-research/{jid}/export", headers=h).status_code == 404
