"""Stage 4 quality and safety checks (app.content.quality, POST /changes/{id}/quality): keyword relevance, search intent, readability,
repetition, unsupported claims, ranking promises, duplicate content within the project, missing headings and metadata, internal link
relevance. The checks never claim that content will rank."""
from __future__ import annotations

from app.content import quality, sources
from app.content.generate import checks
from app.db import session_scope
from app.models import Site
from tests.test_content_generation import draft_json, mock_ai
from tests.test_content_sources import BODY, make_project
from tests.test_qrm import new_user


def _report(sid, content, draft, *, ctype="service_page", keyword="web design services"):
    with session_scope() as db:
        site = db.get(Site, sid)
        ev = sources.gather(db, site, keyword=keyword, with_growth=False)
        return quality.check(db, site, ctype=ctype, draft=draft, content=content, ev=ev, found=checks(content, ev)), ev


def _by(rep):
    return {c["id"]: c for c in rep["checks"]}


GOOD = ("Title tag: Web Design Services for Small Firms | Brightside\nMeta description: Web design services for small firms by Brightside "
        "Studio, with planned pages and copy written with you. Ask for a quote today.\n\n# Web Design Services for Small Firms\n\n"
        "We help small firms launch a clear website and plan each page with you.\n\n## What our web design services include\n\n"
        "We plan the pages, write the copy with you and check every page before launch. You get a site that is easy to update.\n\n"
        "## How we work\n\nWe talk about your goals first. Then we design, build and test the site with you.\n\n"
        "## Planning the pages\n\nEvery project starts with a short call about the people you serve and the questions they ask before they "
        "get in touch. From that conversation we sketch a simple map of the pages, decide which page answers which question and agree on the "
        "tone of voice. You see the plan before any design work begins, so nothing surprises you later.\n\n"
        "## Writing and design\n\nWe draft the copy together, because you know your customers best. Our designers then shape each page around "
        "that copy, keeping layouts calm, readable on phones and quick to load. Images are chosen to explain, not to decorate.\n\n"
        "## Testing before launch\n\nBefore the site goes live we check forms, links and page titles, read every page on a phone and a laptop, and "
        "fix anything that feels slow or unclear. After launch you receive a short guide that explains how to edit text and add new pages yourself.\n\n"
        "## Looking after the site\n\nMany owners prefer to leave updates to us. We can keep plugins current, back up the site and make small "
        "changes when your opening hours or offers change, so the website stays accurate without taking up your week.")


def test_a_clean_draft_passes_and_never_promises_rankings(client, auth, fixture_site):
    _h, sid, b, *_ = make_project(client, fixture_site, "cq-1@example.com")
    draft = {"title": "Web Design Services for Small Firms | Brightside", "meta_description": "x" * 130, "h1": "Web Design Services for Small Firms",
             "sections": [{"h2": "What our web design services include", "evidence": ["S1"]}, {"h2": "How we work", "evidence": ["P2"]}],
             "internal_links": [{"anchor": "web design", "url": b + "/web-design/", "reason": "service page"}]}
    rep, _ = _report(sid, GOOD, draft)
    c = _by(rep)
    assert c["kw_title"]["status"] == "pass" and c["kw_h1"]["status"] == "pass" and c["intent"]["status"] == "pass"
    assert c["repetition"]["status"] == "pass" and c["promises"]["status"] == "pass" and c["duplicate"]["status"] == "pass"
    assert c["links"]["status"] == "pass" and c["grounding"]["status"] == "pass"
    assert rep["counts"]["fail"] == 0, [x for x in rep["checks"] if x["status"] == "fail"]
    assert "length" not in c  # no word-count target
    assert rep["verdict"] == "review" and "does not guarantee rankings" in rep["note"]


def test_stuffing_repetition_promises_and_claims_are_caught(client, auth, fixture_site):
    _h, sid, b, *_ = make_project(client, fixture_site, "cq-2@example.com")
    stuffed = ("Title tag: Web design services\n\n# Web design services\n\n" + "Web design services web design services. " * 12
               + "\n\nWe are an award-winning, certified team trusted by leading brands. This will rank your site on the first page. "
               "Our search volume data shows 9,000 monthly searches. We plan the pages, write the copy with you and check every page before launch. "
               "We plan the pages, write the copy with you and check every page before launch.")
    rep, _ = _report(sid, stuffed, {"title": "Web design services", "meta_description": None, "h1": "Web design services",
                                    "sections": [{"h2": "Untitled", "evidence": []}], "internal_links": []})
    c = _by(rep)
    assert c["kw_density"]["status"] == "fail" and c["kw_density"]["label"] == "Keyword stuffing"
    assert c["repetition"]["status"] == "warn"
    assert c["promises"]["status"] == "fail" and "search volume" in c["promises"]["detail"]
    assert c["unsupported"]["status"] == "warn" and "award" in c["unsupported"]["detail"] and "9,000" in c["unsupported"]["detail"]
    assert c["missing_meta_description"]["status"] == "fail" and c["grounding"]["status"] == "warn"
    assert rep["verdict"] == "needs_changes"


def test_intent_mismatch_and_unrelated_links_are_flagged(client, auth, fixture_site):
    _h, sid, b, *_ = make_project(client, fixture_site, "cq-3@example.com")
    draft = {"title": "Web design services guide", "meta_description": "y" * 130, "h1": "Web design services",
             "sections": [], "internal_links": [{"anchor": "web design", "url": b + "/web-design/", "reason": "related"},
                                                 {"anchor": "bananas", "url": b + "/seo-services/", "reason": "fruit"}]}
    rep, _ = _report(sid, GOOD, draft, ctype="blog_article")  # a commercial search answered with an article
    c = _by(rep)
    assert c["intent"]["status"] == "warn" and "service or comparison page" in c["intent"]["fix"]
    assert c["links"]["status"] == "warn" and "bananas" in c["links"]["detail"] and "“web design”" not in c["links"]["detail"]


def test_duplicate_content_within_the_project_only(client, auth, fixture_site):
    _h, sid, b, *_ = make_project(client, fixture_site, "cq-4@example.com")
    _h2, sid2, *_ = make_project(client, fixture_site, "cq-4b@example.com")
    copied = "Title tag: Copy\n\n# Web Design Services\n\n" + BODY * 6
    rep, _ = _report(sid, copied, {"title": "Copy", "meta_description": "z" * 130, "h1": "Web Design Services", "sections": [], "internal_links": []})
    dup = _by(rep)["duplicate"]
    assert dup["status"] == "fail" and b + "/" in dup["detail"]
    assert all(d["url"].startswith(b) for d in rep["duplicates"])  # never another project's pages
    rep2, _ = _report(sid2, GOOD, {"title": "t", "meta_description": "m" * 130, "h1": "h", "sections": [], "internal_links": []})
    assert _by(rep2)["duplicate"]["status"] == "pass"


def test_duplicate_of_another_draft_and_recheck_after_edit(client, auth, fixture_site, monkeypatch):
    h, sid, b, *_ = make_project(client, fixture_site, "cq-5@example.com")
    mock_ai(monkeypatch, draft_json(b))
    first = client.post(f"/api/sites/{sid}/content/generate", headers=h, json={"content_type": "service_page", "keyword": "web design services"}).json()
    second = client.post(f"/api/sites/{sid}/content/generate", headers=h, json={"content_type": "landing_page", "keyword": "web design services"}).json()
    dup = next(c for c in second["quality"]["checks"] if c["id"] == "duplicate")
    assert dup["status"] == "fail" and any(d.get("change_id") == first["change"]["id"] for d in second["quality"]["duplicates"])
    cid = second["change"]["id"]
    r = client.patch(f"/api/changes/{cid}", headers=h, json={"proposed_value": GOOD})
    assert r.status_code == 200
    rq = client.post(f"/api/changes/{cid}/quality", headers=h)
    assert rq.status_code == 200
    assert next(c for c in rq.json()["quality"]["checks"] if c["id"] == "duplicate")["status"] == "pass"
    ch = client.get(f"/api/changes/{cid}", headers=h).json()
    assert ch["details"]["quality"] == rq.json()["quality"] and ch["proposed_value"] == GOOD and ch["status"] == "suggested"
    other = new_user(client, "cq-5b@example.com")
    assert client.post(f"/api/changes/{cid}/quality", headers=other).status_code == 404
