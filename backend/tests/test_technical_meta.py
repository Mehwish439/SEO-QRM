"""Stage 5, component 1: the technical evidence and metadata layer (read-time only; no stored data changes)."""
from __future__ import annotations

import re

from app.audit import technical_meta as tm
from app.audit.rules import NOT_VERIFIED_RULES, RULES, rule_dict


def test_every_rule_has_a_method_confidence_and_cautious_impact():
    for rid in RULES:
        m = tm.meta(rid)
        assert m["method"] in tm.METHODS, rid
        assert m["confidence"] in tm.CONFIDENCE_LABELS, rid
        assert m["impact"] and m["verify"] and m["confidence_reason"], rid


def test_impact_wording_never_promises_results():
    banned = re.compile(r"\b(will (rank|improve|increase|boost)|boosts?|rank(s)? higher|skyrocket|instantly|\d+ ?%)", re.I)
    texts = list(tm.CATEGORY_IMPACT.values()) + list(tm.RULE_IMPACT.values()) + [m["detail"] for m in tm.METHODS.values()]
    for t in texts:
        assert not banned.search(t), t
        if "guarantee" in t.lower():
            assert re.search(r"(never|not a|no|not) guarantee", t, re.I), t  # only negated


def test_meta_does_not_change_stored_severity_or_rule_text():
    before = {rid: rule_dict(rid) for rid in RULES}
    for rid in RULES:
        tm.meta(rid, limit_reached=True, rendered=False, js_dependent=True)
    assert before == {rid: rule_dict(rid) for rid in RULES}


def test_unconfirmed_checks_are_never_reported_as_confident():
    for rid in NOT_VERIFIED_RULES:
        assert tm.confidence(rid)[0] == "unconfirmed"


def test_page_limit_lowers_confidence_only_for_link_coverage_findings():
    assert tm.confidence("orphan_page", limit_reached=True)[0] == "low"
    assert tm.confidence("orphan_page")[0] == "medium"
    assert tm.confidence("http_4xx", limit_reached=True)[0] == "high"  # a 404 is a 404 however far the crawl got


def test_missing_elements_on_script_built_pages_are_low_confidence_without_rendering():
    assert tm.confidence("h1_missing", rendered=False, js_dependent=True)[0] == "low"
    level, reason = tm.confidence("h1_missing", rendered=False)
    assert level == "high" and "JavaScript was not rendered" in reason
    assert tm.confidence("h1_missing", rendered=True, js_dependent=True)[0] == "high"


def test_evidence_lists_only_what_is_stored():
    d = {"count": 1, "links": [{"url": "https://a.test/old/", "status": 404, "error": None, "category": "broken", "anchor": "Old page"}]}
    ev = tm.evidence("broken_internal_link", d)
    assert ev["urls"] == ["https://a.test/old/"]
    assert ev["facts"] == [{"label": "Count", "value": "1"}]
    item = ev["items"]["links"][0]
    assert item["url"] == "https://a.test/old/" and "404" in item["note"] and "None" not in item["note"]
    assert tm.evidence("h1_missing", {}) == {"facts": [], "items": {}, "urls": []}
    assert tm.evidence("h1_missing", None)["facts"] == []


def test_evidence_collects_redirect_canonical_and_duplicate_targets():
    assert tm.evidence("redirect_temporary", {"status": 302, "target": "https://a.test/new"})["urls"] == ["https://a.test/new"]
    assert tm.evidence("canonical_chain", {"canonical": "https://a.test/b", "points_to": "https://a.test/c"})["urls"] == [
        "https://a.test/b", "https://a.test/c"]
    dup = tm.evidence("title_duplicate", {"value": "Home", "count": 2, "other_urls": ["https://a.test/x"]})
    assert dup["urls"] == ["https://a.test/x"] and {"label": "Shared value", "value": "Home"} in dup["facts"]
    link = tm.evidence("link_to_redirect", {"links": [{"url": "https://a.test/a", "status": 301, "final": "https://a.test/b"}]})
    assert link["urls"] == ["https://a.test/a", "https://a.test/b"]


def test_malformed_details_do_not_crash_or_invent_values():
    weird = {"links": ["not a url", 5, None, {"anchor": "x"}], "chain": "oops", "status": None, "other_urls": [None, 3]}
    ev = tm.evidence("broken_internal_link", weird)
    assert ev["urls"] == []
    assert all(f["value"] != "None" for f in ev["facts"])
    assert [i["url"] for i in ev["items"]["links"]] == [None, None, None, None]


def test_issue_endpoints_return_meta_and_evidence(client, auth, crawled):
    cid = crawled["crawl_id"]
    summary = client.get(f"/api/crawls/{cid}/issues", headers=auth).json()
    g = next(x for x in summary["groups"] if x["id"] == "broken_internal_link")
    assert g["meta"]["method"] == "link_check" and g["meta"]["confidence"] == "high"
    assert g["severity"] == RULES["broken_internal_link"].severity  # stored severity is untouched
    detail = client.get(f"/api/crawls/{cid}/issues/broken_internal_link", headers=auth).json()
    assert detail["meta"]["impact"]
    assert detail["items"] and all("evidence" in i and "details" in i for i in detail["items"])
    assert any(i["evidence"]["urls"] for i in detail["items"])


def test_issue_endpoints_stay_isolated_between_users(client, auth, crawled):
    r = client.post("/api/auth/register", json={"email": "tech-meta-other@example.com", "password": "another password 123"})
    if r.status_code == 409:
        r = client.post("/api/auth/login", json={"email": "tech-meta-other@example.com", "password": "another password 123"})
    other = {"Authorization": f"Bearer {r.json()['access_token']}"}
    cid = crawled["crawl_id"]
    assert client.get(f"/api/crawls/{cid}/issues", headers=other).status_code == 404
    assert client.get(f"/api/crawls/{cid}/issues/broken_internal_link", headers=other).status_code == 404
