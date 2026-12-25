"""Stage 4 unpublished WordPress drafts (POST /changes/{id}/wordpress-draft) against the local fake WordPress site (never a real one).

Covers: human approval required, approval must match the current text, quality failures block, the draft is always unpublished,
existing pages are never written, idempotency, WordPress refusing, a site that publishes anyway is flagged, the publisher never
re-runs a draft operation, project isolation."""
from __future__ import annotations

import asyncio
import copy

import pytest

from app.db import session_scope
from app.models import OptChange, Site, WpOperation, WpPage
from app.wordpress import drafts
from app.wordpress.client import WpClient, WPError
from tests import fake_wordpress as fake
from tests.fixture_site import FixtureServer
from tests.test_content_quality import GOOD
from tests.test_qrm import new_user
from tests.test_wordpress import _connect


@pytest.fixture(scope="module")
def wp_server():
    srv = FixtureServer(asgi=fake.app).start()
    yield srv
    srv.stop()


@pytest.fixture
def wp(wp_server, client, auth):
    """A fresh fake site (All in One SEO) and a new project pointing at it (same set-up as test_wordpress)."""
    from app.api import wordpress as wp_api

    wp_api._limits._hits.clear()
    fake.reset("aioseo")
    fake.STATE["base"] = wp_server.url
    n = len(client.get("/api/sites", headers=auth).json())
    r = client.post("/api/sites", headers=auth, json={"name": f"WP draft {n}", "url": wp_server.url + "/"})
    assert r.status_code == 201, r.text
    return {"site": r.json(), "url": wp_server.url}


def _studio_change(site_id: int, user_id: int, text: str = GOOD, element: str = "service_page", studio: bool = True) -> int:
    with session_scope() as db:
        ch = OptChange(site_id=site_id, url=db.get(Site, site_id).url.rstrip("/") + "/web-design-services/", element=element,
                       original_value="Not on your website", proposed_value=text, rationale="test", status="suggested", source="ai", created_by=user_id,
                       details={"studio": studio, "content_type": element if studio else None, "suggested_url": "https://x.test/web-design-services/",
                                "keyword": {"keyword": "web design services", "intent": "commercial_investigation", "intent_label": "Commercial",
                                            "intent_source": "test", "secondary": []}})
        db.add(ch)
        db.flush()
        return ch.id


def _owner(site_id):
    with session_scope() as db:
        return db.get(Site, site_id).owner_id


def _approve(client, h, cid):
    r = client.post(f"/api/changes/{cid}/status", headers=h, json={"to": "approved"})
    assert r.status_code == 200, r.text


def _existing():
    return {k: copy.deepcopy(v) for k, v in fake.STATE["items"].items() if k[1] < 100}


def test_approval_is_required_and_the_draft_is_unpublished(client, auth, wp):
    assert _connect(client, auth, wp).status_code == 200
    sid = wp["site"]["id"]
    cid = _studio_change(sid, _owner(sid))
    before = _existing()
    r = client.post(f"/api/changes/{cid}/wordpress-draft", headers=auth, json={"wp_type": "page"})
    assert r.status_code == 409 and r.json()["detail"]["kind"] == "approval"
    assert not [w for w in fake.STATE["writes"] if w.get("create")]  # nothing was sent before approval
    _approve(client, auth, cid)
    r = client.post(f"/api/changes/{cid}/wordpress-draft", headers=auth, json={"wp_type": "page"})
    assert r.status_code == 201, r.text
    out = r.json()
    d = out["draft"]
    assert out["created"] and d["status"] == "draft" and d["verified"] and "wp-admin/post.php" in d["edit_url"]
    creates = [w for w in fake.STATE["writes"] if w.get("create")]
    assert len(creates) == 1 and creates[0]["body"]["status"] == "draft"
    assert creates[0]["body"]["title"] == "Web Design Services for Small Firms" and "<h2>How we work</h2>" in creates[0]["body"]["content"]
    assert creates[0]["body"]["slug"] == "web-design-services"
    new = fake.STATE["items"][("page", d["wp_id"])]
    assert new["status"] == "draft" and new["seo"]["title"].startswith("Web Design Services for Small Firms")  # SEO metadata on the draft
    assert d["seo_written"] == ["description", "title"]
    assert _existing() == before  # existing pages are never updated or overwritten
    assert {w["key"] for w in fake.STATE["writes"]} <= {("page", None), ("page", d["wp_id"])}
    with session_scope() as db:
        op = db.query(WpOperation).filter(WpOperation.change_id == cid).one()
        assert op.kind == "create_draft" and op.status == "verified" and "app_password" not in str(op.fields).lower()
        page = db.get(WpPage, d["wp_page_id"])
        assert page.status == "draft" and page.wp_id == d["wp_id"] and page.site_id == sid
        ch = db.get(OptChange, cid)
        assert ch.status == "approved" and ch.details["wp_draft"]["wp_id"] == d["wp_id"]  # not marked applied: nothing is live
    again = client.post(f"/api/changes/{cid}/wordpress-draft", headers=auth, json={"wp_type": "page"}).json()
    assert again["created"] is False and len([w for w in fake.STATE["writes"] if w.get("create")]) == 1  # idempotent


def test_reopened_change_needs_approval_again(client, auth, wp):
    _connect(client, auth, wp)
    sid = wp["site"]["id"]
    cid = _studio_change(sid, _owner(sid))
    _approve(client, auth, cid)
    assert client.post(f"/api/changes/{cid}/status", headers=auth, json={"to": "under_review"}).status_code == 200
    r = client.post(f"/api/changes/{cid}/wordpress-draft", headers=auth)
    assert r.status_code == 409 and r.json()["detail"]["kind"] == "approval"


def test_failed_quality_checks_block_the_draft(client, auth, wp):
    _connect(client, auth, wp)
    sid = wp["site"]["id"]
    bad = GOOD + "\n\nThis page will rank your business on the first page and we guarantee results."
    cid = _studio_change(sid, _owner(sid), text=bad)
    _approve(client, auth, cid)
    r = client.post(f"/api/changes/{cid}/wordpress-draft", headers=auth)
    assert r.status_code == 409 and r.json()["detail"]["kind"] == "quality" and "Ranking promises" in r.json()["detail"]["message"]
    assert not [w for w in fake.STATE["writes"] if w.get("create")]


def test_wordpress_refusal_and_a_site_that_publishes_anyway(client, auth, wp):
    _connect(client, auth, wp)
    sid = wp["site"]["id"]
    cid = _studio_change(sid, _owner(sid))
    _approve(client, auth, cid)
    fake.STATE["faults"]["forbid_create"] = True
    r = client.post(f"/api/changes/{cid}/wordpress-draft", headers=auth)
    assert r.status_code == 502
    assert "did not create the draft" in r.json()["detail"]["message"]
    with session_scope() as db:
        assert db.query(WpOperation).filter(WpOperation.change_id == cid).count() == 0
        assert db.get(OptChange, cid).status == "approved"
    fake.STATE["faults"] = {"force_publish": True}  # a misbehaving site: we sent draft, it reports publish
    out = client.post(f"/api/changes/{cid}/wordpress-draft", headers=auth).json()
    assert [w for w in fake.STATE["writes"] if w.get("create")][-1]["body"]["status"] == "draft"
    assert out["operation"]["status"] == "needs_review" and "not draft" in out["operation"]["error"]
    assert out["draft"]["verified"] is False


def test_only_new_studio_content_and_a_connection(client, auth, wp):
    sid = wp["site"]["id"]
    cid = _studio_change(sid, _owner(sid))
    _approve(client, auth, cid)
    r = client.post(f"/api/changes/{cid}/wordpress-draft", headers=auth)
    assert r.status_code == 409 and r.json()["detail"]["kind"] == "connection"  # no WordPress connected yet
    title = _studio_change(sid, _owner(sid), text="New title", element="title", studio=False)
    _approve(client, auth, title)
    assert client.post(f"/api/changes/{title}/wordpress-draft", headers=auth).status_code == 409


def test_isolation(client, auth, wp):
    _connect(client, auth, wp)
    sid = wp["site"]["id"]
    cid = _studio_change(sid, _owner(sid))
    _approve(client, auth, cid)
    other = new_user(client, "wpd-other@example.com")
    assert client.post(f"/api/changes/{cid}/wordpress-draft", headers=other).status_code == 404
    assert not [w for w in fake.STATE["writes"] if w.get("create")]


def test_client_never_creates_anything_but_a_draft():
    c = WpClient("https://wp.example.com", "u", "abcdEFGHijklMNOPqrstUVWX")
    for body in ({"title": "x", "status": "publish"}, {"title": "x", "status": "future"}, {"title": "x", "id": 10}):
        with pytest.raises(WPError, match="unpublished WordPress draft"):
            asyncio.run(c.create_item("page", body))


def test_publisher_never_runs_a_draft_operation(client, auth, wp):
    from app.wordpress import publish

    _connect(client, auth, wp)
    sid = wp["site"]["id"]
    cid = _studio_change(sid, _owner(sid))
    _approve(client, auth, cid)
    out = client.post(f"/api/changes/{cid}/wordpress-draft", headers=auth).json()
    with session_scope() as db:
        op_id = db.query(WpOperation.id).filter(WpOperation.change_id == cid).scalar()
    writes = len(fake.STATE["writes"])
    res = asyncio.run(publish.run(op_id))
    assert "not run by the publisher" in res["error"] and len(fake.STATE["writes"]) == writes
    assert out["operation"]["kind"] == "create_draft"


def test_markdown_to_wordpress_keeps_only_own_links():
    md = ("Title tag: T\nMeta description: M\n\n# Heading one\n\nIntro with [our page](https://a.com/web/) and [elsewhere](https://evil.example/).\n\n"
          "## Section <b>bold</b>\n\nText & more.\n\nInternal links to add: “Web” → https://a.com/web/; “Bad” → https://evil.example/")
    doc = drafts.to_wordpress(md, "https://a.com", ["https://a.com/web/"])
    assert doc["title"] == "Heading one" and doc["seo_title"] == "T" and doc["meta_description"] == "M"
    assert '<a href="https://a.com/web/">our page</a>' in doc["content"] and "evil.example" not in doc["content"]
    assert "<h2>Section &lt;b&gt;bold&lt;/b&gt;</h2>" in doc["content"] and "Text &amp; more." in doc["content"]
