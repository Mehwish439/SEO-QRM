"""Approve -> publish -> verify: only approved changes can be marked published, and a published change is verified only by a
fresh check of the live page (never by approval or by marking it published). The live fetch is replaced by a stub."""
from __future__ import annotations

from types import SimpleNamespace

from app.optimization import verify
from tests.test_page_report import _setup
from tests.test_qrm import new_user

LIVE = {"ok": True, "url": "https://x.test/p/", "title": "PPC Management in Chicago | Acme", "meta_description": "Plan, build and grow.", "h1": "PPC Management",
        "headings": ["PPC Management", "PPC consultant support in Chicago", "FAQ"],
        "paragraphs": ["Need a PPC consultant in Chicago? Our team reviews your Google Ads account and fixes wasted spend."],
        "text": "Need a PPC consultant in Chicago? Our team reviews your Google Ads account and fixes wasted spend.",
        "links": [{"url": "https://x.test/contact/", "anchor": "Get a free PPC audit"}, {"url": "https://x.test/ppc/", "anchor": "ppc management"}],
        "schema_types": ["Organization", "Service"]}


def ch(element, value, **details):
    return SimpleNamespace(element=element, proposed_value=value, details=details)


def test_checks_compare_the_approved_value_with_the_live_page():
    assert verify.check(ch("title", "PPC Management in Chicago | Acme"), LIVE)["status"] == "verified"
    r = verify.check(ch("meta_description", "A different description."), LIVE)
    assert r["status"] == "not_found" and r["found"] == "Plan, build and grow."
    assert verify.check(ch("intro", "Need a PPC consultant in Chicago? Our team reviews your Google Ads account and fixes wasted spend."), LIVE)["status"] == "verified"
    assert verify.check(ch("internal_link", "x", target_url="https://x.test/ppc/", anchor="PPC management"), LIVE)["status"] == "verified"
    assert verify.check(ch("internal_link", "x", target_url="https://x.test/ppc/", anchor="pay per click"), LIVE)["status"] == "partial"
    assert verify.check(ch("schema", "{}", schema_type="Service"), LIVE)["status"] == "verified"
    assert verify.check(ch("cta", "x", ctas=[{"text": "Get a free PPC audit"}, {"text": "Book a call"}]), LIVE)["status"] == "partial"
    sec = "**Where:** Add after “Our Process”\n\n## PPC consultant support in Chicago\n\nNeed a PPC consultant in Chicago? Our team reviews your Google Ads account."
    assert verify.check(ch("section", sec), LIVE)["status"] == "verified"
    assert verify.check(ch("section", "## Pricing\n\nPlans start at a price."), LIVE)["status"] == "not_found"


def test_publish_and_verify_flow(client, fixture_site, monkeypatch):
    h, site, u = _setup(client, fixture_site, "verify-a@example.com")
    change = client.post(f"/api/sites/{site['id']}/page-report/generate", headers=h, json={"url": u["ppc"], "element": "schema"}).json()["changes"][0]
    cid = change["id"]
    # suggested: cannot be published (applied) or verified yet
    assert client.post(f"/api/changes/{cid}/status", headers=h, json={"to": "applied"}).status_code == 422
    r = client.post(f"/api/changes/{cid}/verify", headers=h)
    assert r.status_code == 422 and "Only changes marked as published" in r.json()["detail"]
    assert client.post(f"/api/changes/{cid}/status", headers=h, json={"to": "approved"}).status_code == 200
    assert client.post(f"/api/changes/{cid}/verify", headers=h).status_code == 422  # approved is not published
    applied = client.post(f"/api/changes/{cid}/status", headers=h, json={"to": "applied", "note": "Published by hand"}).json()
    assert applied["status"] == "applied" and applied["applied_via"] == "manual" and "verification" not in (applied["details"] or {})

    async def down(url):
        return {"ok": False, "error": "HTTP 503"}

    monkeypatch.setattr(verify, "fetch_live", down)
    v = client.post(f"/api/changes/{cid}/verify", headers=h).json()["verification"]
    assert v["status"] == "could_not_check" and "Nothing was concluded" in v["detail"]

    async def without(url):
        return {**LIVE, "schema_types": ["Organization"]}

    monkeypatch.setattr(verify, "fetch_live", without)
    v = client.post(f"/api/changes/{cid}/verify", headers=h).json()
    assert v["verification"]["status"] == "not_found" and v["change"]["status"] == "applied"  # verification never changes the workflow status

    async def live(url):
        assert url == u["ppc"]
        return LIVE

    monkeypatch.setattr(verify, "fetch_live", live)
    out = client.post(f"/api/sites/{site['id']}/changes/verify-published", headers=h).json()
    assert out == {"checked": 1, "by_status": {"verified": 1}}
    got = client.get(f"/api/changes/{cid}", headers=h).json()
    assert got["details"]["verification"]["status"] == "verified" and got["details"]["verification"]["method"] == "live fetch"
    assert [x["status"] for x in got["details"]["verification_history"]] == ["could_not_check", "not_found", "verified"]
    assert client.post(f"/api/changes/{cid}/verify", headers=new_user(client, "verify-b@example.com")).status_code == 404  # another account
