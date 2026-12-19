# ruff: noqa: F811  - pytest fixtures imported from test_wordpress_elementor are injected as parameters
"""Change History, follow-ups (day 10 / 28 / 90) and SEO Performance Monitoring.

Uses the fake WordPress + Elementor site; Search Console and GA4 figures are inserted as stored rows (as an import would). A
follow-up must only read WordPress, report later manual edits without overwriting them, and never call a result an improvement
without enough data.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta

from app.db import session_scope
from app.models import Alert, Ga4Link, Ga4Row, GscRow, WpOperation, WpPage, WpSnapshot, utcnow
from app.wordpress import followup
from tests import fake_elementor as fe
from tests import fake_wordpress as fake
from tests.conftest import wait_for_job
from tests.test_wordpress import _approve, _publish
from tests.test_wordpress_elementor import elp, wp_server  # noqa: F401 - fixtures


def _published(client, auth, elp):
    h = elp["recs"][("heading", "Skin Rejuvenation")]
    _approve(client, auth, h["id"])
    op = _publish(client, auth, h["id"])
    assert op["status"] == "verified"
    return op


def _age(op_id, days):
    with session_scope() as db:
        op = db.get(WpOperation, op_id)
        op.finished_at = utcnow() - timedelta(days=days)
        db.commit()


def _gsc(site_id, url, published, window, page_before, page_after, site_before, site_after):
    """Daily 'page' rows: the page and one other page of the project, spread evenly over both windows."""
    with session_scope() as db:
        for i in range(1, window + 1):
            for day, p, s in ((published - timedelta(days=i), page_before, site_before), (published + timedelta(days=i), page_after, site_after)):
                db.add(GscRow(site_id=site_id, dataset="page", source="api", day=day, page=url, clicks=p[0] / window,
                              impressions=p[1] / window, position=8.0))
                db.add(GscRow(site_id=site_id, dataset="page", source="api", day=day, page=url.rstrip("/") + "-other/",
                              clicks=(s[0] - p[0]) / window, impressions=(s[1] - p[1]) / window, position=12.0))
        db.commit()


def _run(op_id, key, **kw):
    return asyncio.run(followup.run(op_id, key, refresh_data=False, use_ai=False, **kw))


def test_schedule_and_day10_followup_reads_only(client, auth, elp):
    op = _published(client, auth, elp)
    with session_scope() as db:
        states = [c["state"] for c in followup.schedule(db, db.get(WpOperation, op["id"]))]
    assert states == ["scheduled", "scheduled", "scheduled"]
    _age(op["id"], 11)
    with session_scope() as db:
        assert (op["id"], "early") in followup.due_operations(db)
    writes = len(fake.STATE["writes"])
    out = _run(op["id"], "early")
    assert out["live_state"] == "as_published" and out["outcome"] == "not_available"
    assert len(fake.STATE["writes"]) == writes  # a follow-up never writes to WordPress
    with session_scope() as db:
        snap = db.get(WpSnapshot, out["snapshot_id"])
        k = snap.keywords
        assert snap.kind == "followup_10" and k["window_days"] == 7 and k["gsc"]["status"] == "not_available"
        assert k["ga4"]["status"] == "not_available" and "Not available" in k["indexing"]["reason"]
        assert k["audit_comparison"] is not None and "Result: Not available" in k["summary"]
        assert db.query(Alert).filter(Alert.title.like("Day 10 early signal ready%")).count() == 1
        assert [c["state"] for c in followup.schedule(db, db.get(WpOperation, op["id"]))] == ["done", "scheduled", "scheduled"]


def test_manual_edit_after_publishing_is_reported_not_overwritten(client, auth, elp):
    op = _published(client, auth, elp)
    t = fe.current_tree(fake.STATE)
    t[0]["elements"][1]["settings"]["title"] = "<b>Edited by the clinic</b>"
    fe.save(fake.STATE, fe.PAGE, t)
    out = _run(op["id"], "early", manual=True)
    assert out["live_state"] == "changed_since"
    assert fe.current_tree(fake.STATE)[0]["elements"][1]["settings"]["title"] == "<b>Edited by the clinic</b>"
    with session_scope() as db:
        k = db.get(WpSnapshot, out["snapshot_id"]).keywords
        assert k["live"]["current"] == "<b>Edited by the clinic</b>" and "never overwritten" in k["live"]["detail"]
        assert k["manual"] and k["early_run"]
    hist = client.get(f"/api/sites/{elp['site']['id']}/wordpress/change-history", headers=auth).json()["items"]
    assert hist[0]["live_state"] == "changed_since"


def test_early_signal_is_never_called_an_improvement(client, auth, elp):
    op = _published(client, auth, elp)
    _age(op["id"], 11)
    with session_scope() as db:
        o = db.get(WpOperation, op["id"])
        pub, url, sid = o.finished_at.date(), db.get(WpPage, o.wp_page_id).link, o.site_id
    # page impressions x3 while the project stays flat: a strong rise, but only 7 days
    _gsc(sid, url, pub, 7, (20, 300), (60, 900), (200, 3000), (240, 3600))
    out = _run(op["id"], "early")
    assert out["outcome"] == "early_up"
    with session_scope() as db:
        k = db.get(WpSnapshot, out["snapshot_id"]).keywords
        assert "Early signal only" in k["outcome_explanation"] and k["gsc"]["page_before"]["impressions"] == 300
        assert any(c["kind"] == "not_tracked" for c in k["gsc"]["confounders"])


def test_day28_assessment_measurable_and_insufficient(client, auth, elp):
    op = _published(client, auth, elp)
    _age(op["id"], 32)
    with session_scope() as db:
        o = db.get(WpOperation, op["id"])
        pub, url, sid = o.finished_at.date(), db.get(WpPage, o.wp_page_id).link, o.site_id
    _gsc(sid, url, pub, 28, (40, 1000), (120, 3000), (400, 10000), (480, 12000))
    out = _run(op["id"], "assessment")
    assert out["outcome"] == "improved"
    with session_scope() as db:
        k = db.get(WpSnapshot, out["snapshot_id"]).keywords
        assert "not proof" in k["outcome_explanation"] and k["gsc"]["assessment"]["ci95"][0] > 0
        db.query(GscRow).filter(GscRow.site_id == sid).delete()
        db.commit()
    _gsc(sid, url, pub, 28, (1, 20), (2, 30), (400, 10000), (480, 12000))
    assert _run(op["id"], "assessment")["outcome"] == "insufficient_data"


def test_ga4_without_tracking_is_not_available_not_zero(client, auth, elp):
    op = _published(client, auth, elp)
    _age(op["id"], 32)
    with session_scope() as db:
        o = db.get(WpOperation, op["id"])
        pub = o.finished_at.date()
        db.add(Ga4Link(site_id=o.site_id, property_id="1", property_name="Main site", synced_start=pub - timedelta(days=60),
                       synced_end=pub + timedelta(days=40)))
        db.add(Ga4Row(site_id=o.site_id, report="landing", day=pub, dim="/somewhere-else/", channel="Direct", sessions=5))
        db.commit()
    out = _run(op["id"], "assessment")
    with session_scope() as db:
        ga = db.get(WpSnapshot, out["snapshot_id"]).keywords["ga4"]
    assert ga["status"] == "not_available" and "GA4 tag may be missing" in ga["reason"]


def test_rollback_stops_monitoring_and_history_records_everything(client, auth, elp):
    op = _published(client, auth, elp)
    r = client.post(f"/api/wordpress/operations/{op['id']}/rollback", headers=auth, json={})
    wait_for_job(client, auth, r.json()["job_id"])
    _age(op["id"], 40)
    with session_scope() as db:
        assert [c["state"] for c in followup.schedule(db, db.get(WpOperation, op["id"]))] == ["stopped"] * 3
        assert not [d for d in followup.due_operations(db) if d[0] == op["id"]]
    hist = client.get(f"/api/sites/{elp['site']['id']}/wordpress/change-history", headers=auth).json()["items"]
    pub = next(h for h in hist if h["kind"] == "publish")
    rb = next(h for h in hist if h["kind"] == "rollback")
    assert pub["previous_value"] == "<b>Skin Rejuvenation</b>" and pub["new_value"] == "<b>Holistic Skin Rejuvenation Treatments</b>"
    assert pub["recommendation_id"] and pub["verified"] and pub["backup_snapshot_id"] and pub["page_url"].endswith("/holistic-skin-care/")
    assert pub["rollback"]["operation_id"] == rb["operation_id"] and not pub["can_rollback"]
    assert rb["rolls_back_operation_id"] == pub["operation_id"] and "hd00001" in pub["method"]
    r = client.post(f"/api/wordpress/operations/{op['id']}/followups/early/run", headers=auth, json={})
    assert r.status_code == 409


def test_performance_api_manual_run_and_ai_report(client, auth, elp, monkeypatch):
    op = _published(client, auth, elp)
    from app.ai_providers import manager
    from app.integrations import ai
    prompts = []

    async def fake_complete(cfg, prompt, system=None, max_tokens=2048):
        prompts.append(prompt)
        return "Not enough data yet to judge this change. Next: wait for the day-28 assessment."
    monkeypatch.setattr(ai, "complete", fake_complete)
    monkeypatch.setattr(manager, "resolve", lambda db, user, task, provider=None, model=None: {"provider": "fake", "model": "m"})
    perf = client.get(f"/api/sites/{elp['site']['id']}/wordpress/performance", headers=auth).json()
    assert perf["items"][0]["checkpoints"][0]["state"] == "scheduled" and "not proof" in perf["method"]
    assert "No GA4 property is linked to this project." in perf["coverage"]["problems"]
    r = client.post(f"/api/wordpress/operations/{op['id']}/followups/early/run", headers=auth, json={})
    assert r.status_code == 202
    wait_for_job(client, auth, r.json()["job_id"])
    d = client.get(f"/api/wordpress/operations/{op['id']}/followups", headers=auth).json()
    f = d["followups"][0]
    assert f["report"]["available"] and "wait for the day-28" in f["report"]["text"] and f["early_run"]
    assert "never invent numbers" in prompts[0] and "FACTS" in prompts[0]
    assert d["checkpoints"][0]["state"] == "done"
    cov = client.get(f"/api/sites/{elp['site']['id']}/analytics-coverage", headers=auth).json()
    assert cov["scope"]["path"] == "/" and cov["search_console"]["property"] is None
