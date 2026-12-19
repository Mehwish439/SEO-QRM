"""Competitor Intelligence: per-service relationships, classification overrides, dated SERP observations, the keyword comparison,
gaps, expansion opportunities (no template recommendations: those come from the AI engine), recommendation management and project isolation.

Data is written to the test database directly (no live search, crawl or AI calls)."""
from __future__ import annotations

from datetime import timedelta

from app.db import session_scope
from app.models import Competitor, Crawl, Page, Recommendation, SerpReport, Site, utcnow
from app.services import competitor_intel as intel
from app.services import competitors as comp
from tests.test_business_profile_v2 import _build, _make_site
from tests.test_qrm import new_user

RIVAL = "rivalstudio.test"


def _obs(sid, uid, kw, service, results, days_ago):
    return SerpReport(owner_id=uid, site_id=sid, keyword=kw, country="us", lang="en", provider="searxng", collected_at=utcnow() - timedelta(days=days_ago),
                      result={"kind": "observation", "service": service, "place": "springfield", "results": results})


def _setup(client, fixture_site, email):
    h, sid, b, _crawl = _make_site(client, fixture_site, email)
    _build(client, h, sid)
    with session_scope() as db:
        site = db.get(Site, sid)
        uid = site.owner_id
        c = Competitor(site_id=sid, name="Rival Studio", url=f"https://{RIVAL}/", domain=RIVAL, source="keyword_research", kind="Direct",
                       location="Springfield, IL", services=["Web Design"],
                       details={"status": "active", "discovery_version": comp.DISCOVERY_VERSION, "classification": "direct",
                                "evidence": {"location": {"match": "local", "source": "address", "value": "Springfield, IL"}},
                                "by_service": [{"service": "Web Design", "offers": "strong", "classification": "direct", "best_position": 2,
                                                "site_evidence": [{"url": f"https://{RIVAL}/web-design/", "field": "heading", "text": "Web Design"}],
                                                "serp": [{"query": "web design in springfield", "position": 2, "url": f"https://{RIVAL}/web-design/", "title": "Web Design"}]}]})
        db.add(c)
        db.flush()
        cid = c.id
        db.add_all([
            _obs(sid, uid, "web design in springfield", "Web Design",
                 [{"position": 1, "url": "https://directory.test/x", "title": "Top 10"}, {"position": 2, "url": f"https://{RIVAL}/web-design/", "title": "Web Design | Rival"}], 9),
            _obs(sid, uid, "web design in springfield", "Web Design",
                 [{"position": 1, "url": "https://directory.test/x", "title": "Top 10"}, {"position": 2, "url": f"https://{RIVAL}/web-design/", "title": "Web Design | Rival"},
                  {"position": 3, "url": "https://other.test/", "title": "Other"}], 1),
            _obs(sid, uid, "seo in springfield", "SEO", [{"position": 1, "url": b + "/search-engine-optimization/", "title": "SEO"},
                                                         {"position": 4, "url": f"https://{RIVAL}/seo/", "title": "SEO | Rival"}], 1),
        ])
        cr = Crawl(site_id=sid, competitor_id=cid, status="completed", start_url=f"https://{RIVAL}/", finished_at=utcnow(), pages_crawled=3, stats={})
        db.add(cr)
        db.flush()
        text = " ".join(["We film and edit promotional videos for local companies."] * 40)
        for url, title, h1 in ((f"https://{RIVAL}/", "Rival Studio", "Rival Studio"),
                               (f"https://{RIVAL}/video-production/", "Video Production | Rival", "Video Production"),
                               (f"https://{RIVAL}/web-design/", "Web Design | Rival", "Web Design Services")):
            db.add(Page(crawl_id=cr.id, url=url, status_code=200, is_html=True, indexable=True, title=title, h1=h1, word_count=400, text=text,
                        pagerank=0.5, depth=1, data={"headings": [{"level": 1, "text": h1}, {"level": 2, "text": "Our process"}]}))
    return h, sid, cid, b


def test_report_compares_serp_observations_and_writes_no_template_recommendations(client, fixture_site):
    h, sid, cid, b = _setup(client, fixture_site, "ci-report@example.com")
    r = client.get(f"/api/sites/{sid}/competitor-intelligence", headers=h)
    assert r.status_code == 200, r.text
    rep = r.json()
    names = {s["name"] for s in rep["services"]}
    assert {"Web Design", "PPC Management"} <= names and "Logo Design" not in names
    rows = {x["keyword"]: x for x in rep["comparison"]["rows"]}
    web = rows["web design in springfield"]
    assert web["state"] == "missing" and web["observations"] == 2 and web["you"]["position"] is None
    assert web["you"]["label"] == "Not in the top 3 of the sample"  # unavailable is never shown as 0
    assert web["competitors"][0]["domain"] == RIVAL and web["competitors"][0]["position"] == 2 and web["competitors"][0]["previous_position"] == 2
    assert web["volume"]["value"] is None and web["volume"]["data_kind"] == "unavailable"
    assert web["search_console"]["data_kind"] == "unavailable"
    seo = rows["seo in springfield"]
    assert seo["state"] == "shared" and seo["you"]["position"] == 1
    # gaps: the rival ranks where you do not; where you are ahead there is no gap
    kw_gaps = [g for g in rep["gaps"] if g["type"] in ("keyword", "position")]
    assert [g["keyword"] for g in kw_gaps] == ["web design in springfield"]
    g = kw_gaps[0]
    assert g["competitor"]["domain"] == RIVAL and g["competitor_url"] == f"https://{RIVAL}/web-design/" and g["your_page"] == b + "/web-design/"
    assert "#2" in g["difference"] and g["data_kind"] == "serp_observed" and g["evidence"]
    # no template recommendations: the gaps are evidence for AI Recommendations
    assert "recommendations" not in rep and "AI Recommendations" in rep["recommendations_note"]
    assert not hasattr(intel, "recommendations") and not hasattr(intel, "as_findings")
    # a topic a competitor covers that is not a verified service is reported as an expansion opportunity (a fact)
    assert any("video production" in (e["topic"] or "").lower() and "Rival Studio" in e["competitors"] for e in rep["expansion"])
    # analysis: measured from crawls, backlinks never estimated
    a = rep["analysis"]["competitors"][0]
    assert a["status"] == "measured" and a["backlinks"]["rows"] is None and a["backlinks"]["data_kind"] == "unavailable"
    assert rep["sources"]["backlinks"]["available"] is False
    assert rep["freshness"]["newest_observation"]


def test_existing_recommendations_keep_their_edits_and_the_template_save_endpoint_is_gone(client, fixture_site):
    h, sid, _cid, _b = _setup(client, fixture_site, "ci-recs@example.com")
    assert client.post(f"/api/sites/{sid}/competitor-intelligence/recommendations", headers=h).status_code in (404, 405)
    with session_scope() as db:  # an older rule-based row stays and can still be managed
        rec = Recommendation(site_id=sid, source="competitors", rule_id="ci:legacy", url="https://example.test/", title="Older suggestion",
                             severity="medium", category="competitors", priority=50, impact="medium", difficulty="moderate", status="pending",
                             problem="p", why="w", fix="f", details={"competitor_intel": {"service": "Web Design"}})
        db.add(rec)
        db.flush()
        rid = rec.id
    r = client.patch(f"/api/recommendations/{rid}", headers=h, json={"status": "planned", "title": "My own wording", "priority": 90,
                                                                       "assigned_page": "https://example.test/page/"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "planned" and out["status_label"] == "Planned" and out["title"] == "My own wording"
    assert out["generated_by"] == "Older rule-based suggestion (not AI)" and out["ai_analysis"] is None
    assert out["assigned_page"] == "https://example.test/page/" and "title" in out["edited_fields"] and out["before_edit"]["title"] == "Older suggestion"
    with session_scope() as db:
        rec = db.get(Recommendation, rid)
        assert rec.title == "My own wording" and rec.priority == 90 and rec.status == "planned"
        assert rec.details["assigned_page"] == "https://example.test/page/" and rec.details.get("competitor_intel")
    assert client.patch(f"/api/recommendations/{rid}", headers=h, json={"assigned_page": "not a url"}).status_code == 422


def test_classification_override_survives_rediscovery_and_directory_is_not_ranked(client, fixture_site):
    h, sid, cid, _b = _setup(client, fixture_site, "ci-class@example.com")
    r = client.put(f"/api/sites/{sid}/competitors/{cid}/classification", headers=h, json={"classification": "none", "service": "Web Design"})
    assert r.status_code == 200 and r.json()["by_service"] == []
    r = client.put(f"/api/sites/{sid}/competitors/{cid}/classification", headers=h, json={"classification": "indirect", "service": "Web Design"})
    assert r.json()["by_service"][0]["classification"] == "indirect" and r.json()["by_service"][0]["overridden"]
    # a rerun of discovery refreshes the evidence but keeps the owner's classification
    disc = {"market": "Springfield", "competitors": [{"domain": RIVAL, "name": "Rival Studio", "website": f"https://{RIVAL}/", "location": "Springfield, IL",
                                                      "services_in_common": ["Web Design"], "type": "Direct", "classification": "direct",
                                                      "by_service": [{"service": "Web Design", "offers": "strong", "classification": "direct", "serp": [], "site_evidence": []}]}]}
    with session_scope() as db:
        comp.refresh_saved(db, sid, disc, set())
    with session_scope() as db:
        c = db.get(Competitor, cid)
        assert comp.services_of(c)[0]["classification"] == "indirect" and c.details["history"]
    r = client.put(f"/api/sites/{sid}/competitors/{cid}/classification", headers=h, json={"classification": "directory"})
    assert r.json()["status"] == "directory" and r.json()["active"] is False
    rep = client.get(f"/api/sites/{sid}/competitor-intelligence", headers=h).json()
    assert rep["comparison"]["rows"][0]["competitors"] == []  # a directory is never ranked as a competitor
    assert client.put(f"/api/sites/{sid}/competitors/{cid}/classification", headers=h, json={"classification": "bogus"}).status_code == 422


def test_observations_are_saved_once_per_day_and_kept_out_of_serp_analyses(client, fixture_site):
    h, sid, _cid, _b = _setup(client, fixture_site, "ci-obs@example.com")
    with session_scope() as db:
        uid = db.get(Site, sid).owner_id
        n1 = comp.record_observations(db, sid, uid, {"logo design springfield": [{"position": 1, "url": "https://a.test/", "title": "A"}], "empty": []},
                                      {"logo design springfield": {"service": "Logo Design", "place": "springfield"}}, "us", "en", "searxng", "Springfield")
        n2 = comp.record_observations(db, sid, uid, {"logo design springfield": [{"position": 1, "url": "https://a.test/", "title": "A"}]}, None, "us", "en",
                                      "searxng", "Springfield")
    assert (n1, n2) == (1, 0)
    listed = client.get(f"/api/serp/reports?site_id={sid}", headers=h).json()
    assert listed == []


def test_service_relationships_classify_from_evidence():
    svc = [{"service": "Web Design", "strength": "strong", "where": [{"url": "u", "field": "heading", "text": "Web Design"}], "mentions": 2},
           {"service": "SEO", "strength": "weak", "where": [], "mentions": 1}]
    ev = [{"query": "ppc in springfield", "position": 5, "url": "https://r.test/ppc", "title": "PPC"}]
    rows = {r["service"]: r for r in comp.service_relationships(svc, ev, {"ppc in springfield": {"service": "PPC Management"}}, local=True)}
    assert rows["Web Design"]["classification"] == "direct" and rows["SEO"]["classification"] == "related"
    assert rows["PPC Management"]["offers"] == "not_shown" and rows["PPC Management"]["best_position"] == 5
    national = comp.service_relationships(svc[:1], [], None, local=False)
    assert national[0]["classification"] == "indirect"


def test_intelligence_is_isolated_per_project(client, fixture_site):
    _h, sid, _cid, _b = _setup(client, fixture_site, "ci-owner@example.com")
    other = new_user(client, "ci-other@example.com")
    assert client.get(f"/api/sites/{sid}/competitor-intelligence", headers=other).status_code == 404
    with session_scope() as db:
        assert intel.observations(db, db.get(Site, sid))  # the owner's project has observations


def test_competitor_refresh_schedule_is_per_project(client, fixture_site):
    h, sid, _cid, _b = _setup(client, fixture_site, "ci-sched@example.com")
    assert client.get(f"/api/sites/{sid}/competitors/schedule", headers=h).json()["days"] == 0
    r = client.put(f"/api/sites/{sid}/competitors/schedule", headers=h, json={"days": 14})
    assert r.status_code == 200 and r.json()["days"] == 14 and r.json()["next"]
    assert client.put(f"/api/sites/{sid}/competitors/schedule", headers=h, json={"days": 400}).status_code == 422
    other = new_user(client, "ci-sched-other@example.com")
    assert client.get(f"/api/sites/{sid}/competitors/schedule", headers=other).status_code == 404
    assert client.put(f"/api/sites/{sid}/competitors/schedule", headers=h, json={"days": 0}).json()["next"] is None
