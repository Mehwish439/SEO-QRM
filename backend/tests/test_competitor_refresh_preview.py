"""Competitor refresh with a preview: a dry run proposes changes (re-verify, new, duplicates, protected, retirement candidates with
reasons and evidence) and changes nothing; applying needs the owner's explicit confirmation, merges instead of replacing, retires
only selected competitors, never touches kept or manually added ones, and respects the configurable limit. Mocked search and
website fetches only: no live engine, website or AI provider."""
from __future__ import annotations

import hashlib
from datetime import timedelta

import pytest

from app.api import keyword_agent as ka
from app.config import get_settings
from app.db import session_scope
from app.models import Competitor, Job, SerpReport, Setting, utcnow
from app.services import competitors as comp
from tests.conftest import wait_for_job
from tests.test_competitor_discovery_audit import URLS, _engine_partial
from tests.test_competitor_real_discovery import _mkt, _run

OLD = [f"old{i}.example" for i in range(7)]


def _site(client, auth, name: str, url: str) -> int:
    r = client.post("/api/sites", headers=auth, json={"name": name, "url": url})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _seed(sid: int) -> None:
    """Ten active competitors (the default limit): seven saved by discovery, one saved as www.loopseo.com (the same website as a
    competitor the new run finds), one kept by the owner and one added by hand."""
    with session_scope() as db:
        for d in [*OLD, "www.loopseo.com"]:
            db.add(Competitor(site_id=sid, name=d, url=f"https://{d}/", domain=d, source="keyword_research", kind="Direct", location="Springfield, IL",
                              services=["SEO"], details={"status": "active", "discovery_version": comp.DISCOVERY_VERSION, "why": f"{d} offers SEO in Chicago",
                                                         "checked_at": "2026-12-20T10:00:00", "evidence_pages": [f"https://{d}/seo"],
                                                         "history": [{"checked_at": "2026-12-20T10:00:00", "classification": "direct"}]}))
        db.add(Competitor(site_id=sid, name="Kept", url="https://kept.example/", domain="kept.example", source="keyword_research", kind="Direct",
                          details={"status": "active", "discovery_version": comp.DISCOVERY_VERSION, "decision": "kept", "decided_by": 1}))
        db.add(Competitor(site_id=sid, name="Manual", url="https://manual.example/", domain="manual.example"))


def _snapshot(sid: int) -> tuple:
    with session_scope() as db:
        rows = [(c.id, c.domain, c.name, c.kind, c.location, repr(c.services), repr(sorted((c.details or {}).items())), str(c.verified_at))
                for c in db.query(Competitor).filter(Competitor.site_id == sid).order_by(Competitor.id)]
        serp = db.query(SerpReport).filter(SerpReport.site_id == sid).count()
        settings = repr(sorted((s.key, repr(s.value)) for s in db.query(Setting)))
    return hashlib.sha256(repr(rows).encode()).hexdigest(), len(rows), serp, hashlib.sha256(settings.encode()).hexdigest()


@pytest.fixture
def canned(monkeypatch):
    """The discovery of the real pipeline (mocked searches and websites), served to the preview and refresh jobs."""
    (disc, searched, block), _w = _run(monkeypatch, search=_engine_partial(URLS))
    assert block["status"] == "ran" and {c["domain"] for c in disc["competitors"]} >= {"loopseo.com", "prairiemarketing.com"}

    async def fake(ctx, site_id, user_id, warnings):
        return disc, searched, block, set(), {"mkt": _mkt(), "provider": "searxng"}
    monkeypatch.setattr(ka, "_discover_for_site", fake)
    return disc


def _preview(client, auth, sid: int) -> dict:
    r = client.post(f"/api/sites/{sid}/competitors/refresh/preview", headers=auth)
    assert r.status_code == 202, r.text
    job = wait_for_job(client, auth, r.json()["job_id"])
    assert job["status"] == "completed", job
    return job


def test_a_preview_proposes_changes_and_changes_nothing(client, auth, canned):
    sid = _site(client, auth, "Preview only", "https://preview-only-example.com/")
    _seed(sid)
    before = _snapshot(sid)
    job = _preview(client, auth, sid)
    assert _snapshot(sid) == before  # competitors, search observations and settings untouched
    plan = job["result"]["plan"]
    assert plan["limit"] == 10 and plan["active_now"] == 10 and plan["limit_reached"] and "limit of 10" in plan["limit_note"]
    assert [d["saved_as"] for d in plan["duplicates"]] == ["www.loopseo.com"]  # merged into the saved record, never added twice
    assert {r["domain"] for r in plan["reverify"]} == {"www.loopseo.com"} and plan["reverify"][0]["found"]["domain"] == "loopseo.com"
    new = {n["domain"]: n for n in plan["new"]}
    assert "prairiemarketing.com" in new and not new["prairiemarketing.com"]["fits"] and not new["prairiemarketing.com"]["selected"]
    assert {p["domain"] for p in plan["protected"]} == {"kept.example", "manual.example"}
    cands = {r["domain"]: r for r in plan["retire_candidates"]}
    assert set(cands) == set(OLD)  # neither kept, manual nor the re-verified twin is ever proposed
    for r in cands.values():  # absent from one run: proposed with reason and evidence, never recommended
        assert r["recommended"] is False and "Not recommended yet" in r["reason"] and r["missed_runs_if_applied"] == 1
        assert r["evidence"]["why_it_was_saved"] and r["evidence"]["evidence_pages"] and r["evidence"]["last_verified"] == "2026-12-20T10:00:00"
    latest = client.get(f"/api/sites/{sid}/competitors/refresh/latest", headers=auth).json()
    assert latest["preview"]["job_id"] == job["id"] and latest["preview"]["plan"]["summary"]["retire_candidates"] == 7
    assert "searched" not in latest["preview"] and "discovery" not in latest["preview"] and latest["limit"] == 10


def test_applying_needs_explicit_confirmation_and_valid_choices(client, auth, canned):
    sid = _site(client, auth, "Confirm", "https://confirm-example.com/")
    _seed(sid)
    job = _preview(client, auth, sid)
    before = _snapshot(sid)
    url = f"/api/sites/{sid}/competitors/refresh/{job['id']}/apply"
    assert client.post(url, headers=auth, json={"retire": [OLD[0]]}).status_code == 422  # no confirm: nothing changes
    r = client.post(url, headers=auth, json={"confirm": True, "retire": ["manual.example"]})
    assert r.status_code == 422 and "proposed for retirement" in r.json()["detail"]
    r = client.post(url, headers=auth, json={"confirm": True, "retire": ["kept.example"]})
    assert r.status_code == 422
    r = client.post(url, headers=auth, json={"confirm": True, "add": ["not-in-preview.example"]})
    assert r.status_code == 422 and "found in this preview" in r.json()["detail"]
    r = client.post(url, headers=auth, json={"confirm": True, "add": ["prairiemarketing.com"]})  # over the limit: refused, clearly
    assert r.status_code == 409 and "the limit is 10" in r.json()["detail"]
    other = _site(client, auth, "Other", "https://other-example.com/")
    assert client.post(f"/api/sites/{other}/competitors/refresh/{job['id']}/apply", headers=auth, json={"confirm": True}).status_code == 404
    assert _snapshot(sid) == before


def test_confirmed_apply_merges_keeps_decisions_and_retires_only_selected(client, auth, canned):
    sid = _site(client, auth, "Merge", "https://merge-example.com/")
    _seed(sid)
    job = _preview(client, auth, sid)
    url = f"/api/sites/{sid}/competitors/refresh/{job['id']}/apply"
    r = client.post(url, headers=auth, json={"confirm": True})  # defaults: re-verify, add what fits (nothing), retire nobody
    assert r.status_code == 200, r.text
    assert r.json()["retired"] == [] and r.json()["saved_competitors"]["no_longer_active"] == 0
    with session_scope() as db:
        rows = {c.domain: c for c in db.query(Competitor).filter(Competitor.site_id == sid)}
        seeded = [*OLD, "www.loopseo.com", "kept.example", "manual.example"]
        assert all(comp.is_active(rows[d]) for d in seeded)  # nothing retired on one run's evidence
        extra = set(rows) - set(seeded)  # only candidates that wait for review (they take no place in the limit) were added
        assert all(comp.status_of(rows[d]) == "needs_review" for d in extra) and sum(comp.is_active(c) for c in rows.values()) == 10
        assert all(rows[d].details["missed_runs"] == 1 for d in OLD)  # the miss is counted
        twin = rows["www.loopseo.com"].details
        assert twin["missed_runs"] == 0 and len(twin["history"]) == 2 and twin["evidence"]  # merged: re-verified, history kept
        assert rows["kept.example"].details["decision"] == "kept" and "missed_runs" not in rows["kept.example"].details
        assert db.query(SerpReport).filter(SerpReport.site_id == sid).count() > 0  # observations are saved only on apply
    assert client.post(url, headers=auth, json={"confirm": True}).status_code == 409  # a preview applies once

    second = _preview(client, auth, sid)  # missed by two complete runs in a row: now recommended, still not selected by default
    cands = {r["domain"]: r for r in second["result"]["plan"]["retire_candidates"]}
    assert all(c["recommended"] and "Recommended for retirement" in c["reason"] for c in cands.values())
    retire = OLD[:3]
    r = client.post(f"/api/sites/{sid}/competitors/refresh/{second['id']}/apply", headers=auth,
                    json={"confirm": True, "retire": retire, "add": ["prairiemarketing.com"]})
    assert r.status_code == 200, r.text
    with session_scope() as db:
        rows = {c.domain: c for c in db.query(Competitor).filter(Competitor.site_id == sid)}
        assert set(rows) >= set(seeded) | {"prairiemarketing.com"}  # one added, nothing deleted
        for d in retire:
            det = rows[d].details
            assert not comp.is_active(rows[d]) and det["status"] == "inactive" and det["reason"].startswith("Retired by you")
            assert det["history"][0]["checked_at"] == "2026-12-20T10:00:00" and det["history"][-1]["event"] == "retired"
        assert all(comp.is_active(rows[d]) for d in OLD[3:]) and comp.is_active(rows["prairiemarketing.com"])
        assert comp.is_active(rows["kept.example"]) and comp.is_active(rows["manual.example"])
        assert sum(comp.is_active(c) for c in rows.values()) == 8
        assert db.get(Job, second["id"]).result["applied"]["retire"] == sorted(retire)


def test_an_old_preview_cannot_be_applied(client, auth, canned):
    sid = _site(client, auth, "Old preview", "https://old-preview-example.com/")
    job = _preview(client, auth, sid)
    with session_scope() as db:
        db.get(Job, job["id"]).created_at = utcnow() - timedelta(hours=25)
    before = _snapshot(sid)
    r = client.post(f"/api/sites/{sid}/competitors/refresh/{job['id']}/apply", headers=auth, json={"confirm": True})
    assert r.status_code == 409 and "older than 24 hours" in r.json()["detail"]
    assert _snapshot(sid) == before


def test_the_competitor_limit_is_configurable(client, auth, canned, monkeypatch):
    monkeypatch.setattr(get_settings(), "competitor_limit", 3)
    sid = _site(client, auth, "Small limit", "https://small-limit-example.com/")
    for d in ("a.example", "b.example", "c.example"):
        assert client.post(f"/api/sites/{sid}/competitors", headers=auth, json={"url": f"https://{d}/"}).status_code == 201
    r = client.post(f"/api/sites/{sid}/competitors", headers=auth, json={"url": "https://d.example/"})
    assert r.status_code == 400 and "at most 3" in r.json()["detail"]
    assert client.get(f"/api/sites/{sid}/competitors", headers=auth).json()["limit"] == 3
    plan = _preview(client, auth, sid)["result"]["plan"]
    assert plan["limit"] == 3 and plan["limit_reached"] and all(not n["fits"] for n in plan["new"] if n["status_if_saved"] == "active")


def test_the_one_step_refresh_merges_but_never_retires(client, auth, canned):
    sid = _site(client, auth, "One step", "https://one-step-example.com/")
    _seed(sid)
    r = client.post(f"/api/sites/{sid}/competitors/discover", headers=auth)
    job = wait_for_job(client, auth, r.json()["job_id"])
    assert job["status"] == "completed" and job["result"]["saved_competitors"]["no_longer_active"] == 0
    with session_scope() as db:
        rows = {c.domain: c for c in db.query(Competitor).filter(Competitor.site_id == sid)}
        assert all(comp.is_active(rows[d]) for d in [*OLD, "www.loopseo.com", "kept.example", "manual.example"])
