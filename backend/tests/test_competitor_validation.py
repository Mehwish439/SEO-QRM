"""Stage 3: competitor validation (business-model comparison) and the optional AI second opinion. No network: pages are fakes and the
AI provider is mocked."""
import asyncio
import json

from app.services import competitor_validation as cv
from app.services import competitors as comp

from .test_competitor_discovery import CONTACT, _fetcher, _page

AGENCY = {"model": "service", "label": "Service business", "confidence": 0.85, "source": "website", "reason": "quote requests, service pages",
          "uncertain": False}
SHOP = {"model": "ecommerce", "label": "Online store / retailer", "confidence": 0.8, "source": "website", "reason": "cart and checkout",
        "uncertain": False}


def model(m, conf=0.8, uncertain=False, secondary=None):
    return {"model": m, "label": cv.business_model.MODELS.get(m, "Not determined"), "confidence": conf, "uncertain": uncertain,
            "secondary": secondary, "reason": f"{m} signals", "evidence": {m: [{"signal": "x", "url": "https://c.test/", "snippet": "x"}]}}


def val(ours, theirs, shared=("SEO", "PPC"), services=("SEO", "PPC", "Web Design"), loc="local", rule="direct", rel=80):
    return cv.validate(ours, theirs, strong_services=list(shared), services=list(services), location_match=loc, rule_classification=rule, relevance=rel)


# -------------------------------------------------------------------------------------------------------------------- the rules
def test_same_business_model_with_shared_offerings_is_direct():
    v = val(AGENCY, model("service"))
    assert v["verdict"] == "direct" and v["model_relation"] == "same" and not v["needs_review"] and v["confidence"] >= 0.8
    assert any("Same kind of business" in r for r in v["reasons"]) and v["offerings_in_common"] == ["SEO", "PPC"]


def test_software_tool_against_an_agency_is_indirect():
    v = val(AGENCY, model("saas", 0.85))
    assert v["verdict"] == "indirect" and v["model_relation"] == "different"
    assert any("Different business model" in r and "software" in r.lower() for r in v["reasons"])


def test_marketplace_is_not_a_competitor_and_unrelated_candidates_are_rejected_by_discovery():
    assert val(AGENCY, model("marketplace", 0.8))["verdict"] == "not_competitor"
    assert val(model("marketplace"), model("marketplace"))["verdict"] == "direct"  # a marketplace's rival marketplace is a competitor


def test_thin_or_conflicting_evidence_needs_review():
    # one of several offerings in common and no business model known for the candidate
    v = val(AGENCY, model("unknown", 0.0), shared=("SEO",))
    assert v["verdict"] == "needs_review" and v["needs_review"] and v["model_relation"] == "unknown"
    # the candidate's model is uncertain between two kinds, one of them ours
    v2 = val(AGENCY, model("saas", 0.5, uncertain=True, secondary="service"))
    assert v2["verdict"] == "needs_review" and v2["model_relation"] == "partly"
    # location only seen in searches, models differ: not enough to call it a competitor without the owner
    assert val(AGENCY, model("saas", 0.85), loc="search_only")["verdict"] == "needs_review"


def test_a_one_service_business_sharing_that_service_is_not_thin():
    v = val(model("unknown", 0.0), model("unknown", 0.0), shared=("Acupuncture",), services=("Acupuncture",))
    assert v["verdict"] == "direct" and not v["needs_review"]


def test_unknown_models_compare_offerings_and_market_only_and_say_so():
    v = val(model("unknown", 0.0), model("service"))
    assert v["verdict"] == "direct" and any("could not be determined for your business" in r for r in v["reasons"])


# -------------------------------------------------------------------------------------------------------------- inside discovery
def _discover(their_pages, ours=AGENCY):
    inp = comp.discovery_inputs({"services": ["SEO", "PPC Management", "Web Design"], "audience": [], "categories": []},
                                {"places": ["irvine"], "country": "us", "country_name": "United States",
                                 "country_source": "the verified address in the Business Profile"}, True, ours)
    serp = {"seo irvine": [{"position": i + 1, "url": u + "page", "title": "SEO Irvine"} for i, u in enumerate(their_pages)]}
    return asyncio.run(comp.discover(serp, "ours.test", inp, set(), fetch=_fetcher(their_pages)))


LD = [{"@type": "ProfessionalService", "name": "Rival", "address": {"addressLocality": "Irvine", "addressRegion": "CA"}}]


def test_discovery_keeps_a_same_model_rival_direct_and_records_the_validation():
    pages = {"https://rival.test/": _page("Rival Marketing Agency | SEO Irvine", "Get a free quote. 1 Main St, Irvine, CA 92618", CONTACT, LD,
                                          ["SEO", "PPC Management", "Web Design"])}
    out = _discover(pages)
    c = out["competitors"][0]
    assert c["type"] == "Direct" and c["validation"]["verdict"] == "direct" and c["validation"]["their_model"]["model"] == "service"
    assert c["validation"]["ai"] == {"status": "not_requested"} and c["needs_review"] is False


def test_discovery_downgrades_a_software_tool_to_indirect():
    ld = [{"@type": "SoftwareApplication", "name": "RankTool", "address": {"addressLocality": "Irvine", "addressRegion": "CA"}}]
    pages = {"https://ranktool.test/": _page("RankTool - SEO Software", "Start your free trial. $29 per user / month, billed annually. "
                                             "1 Main St, Irvine, CA 92618", CONTACT, ld, ["SEO", "PPC Management", "Web Design"])}
    out = _discover(pages)
    c = out["competitors"][0]
    assert c["validation"]["their_model"]["model"] == "saas" and c["validation"]["verdict"] == "indirect"
    assert c["type"] == "Indirect" and c["classification"] == "indirect"  # the rules alone would have called it direct


def test_discovery_rejects_a_marketplace_as_not_a_competitor():
    # passes the directory structure check (no listings on the page), but its own wording and name say it is a marketplace
    pages = {"https://sellwise.test/": _page("SellWise Marketplace | SEO and PPC", "Become a seller of SEO services. Get a free quote. "
                                             "1 Main St, Irvine, CA 92618", CONTACT, LD, ["SEO", "PPC Management", "Web Design"])}
    out = _discover(pages)
    assert not out["competitors"] and not out["sources"]  # decided by validation, not by the directory check
    rej = {u["domain"]: u for u in out["unverified"]}["sellwise.test"]
    assert rej["category"] == "not_competitor" and rej["classification"] == "irrelevant" and "marketplace" in rej["reason"]
    assert rej["evidence"]["validation"]["their_model"]["model"] == "marketplace"
    # a structural directory / marketplace page is still caught earlier, by the directory check
    listing = {"https://findpros.test/": _page("FindPros - SEO Marketplace", "Hire a local pro. Become a provider: list your services. "
                                               "Join as a pro. Get a free quote. 1 Main St, Irvine, CA 92618", CONTACT, LD,
                                               ["SEO", "PPC Management", "Web Design"])}
    assert [s_["classification"] for s_ in _discover(listing)["sources"]] == ["directory"]


def test_needs_review_candidates_are_saved_for_review_not_as_active(client, auth):
    from app.db import session_scope
    from app.models import Competitor
    site = client.post("/api/sites", headers=auth, json={"name": "Val", "url": "https://validation-owner.test/"}).json()
    disc = {"market": "Irvine", "competitors": [{
        "domain": "maybe.test", "name": "Maybe", "website": "https://maybe.test/", "location": "Irvine", "type": "Indirect",
        "services_in_common": ["SEO"], "classification": "indirect", "category": "indirect", "needs_review": True,
        "validation": val(AGENCY, model("unknown", 0.0), shared=("SEO",))}]}
    with session_scope() as db:
        comp.refresh_saved(db, site["id"], disc, set())
        row = db.query(Competitor).filter_by(site_id=site["id"], domain="maybe.test").one()
        assert row.details["status"] == "needs_review" and row.details["validation"]["verdict"] == "needs_review"
        assert "Validation could not decide" in row.details["reason"]
        row.details = dict(row.details, decision="kept")  # the owner's decision...
    with session_scope() as db:
        comp.refresh_saved(db, site["id"], disc, set())  # ...survives a rerun
        row = db.query(Competitor).filter_by(site_id=site["id"], domain="maybe.test").one()
        assert row.details["decision"] == "kept" and comp.is_active(row)


# ------------------------------------------------------------------------------------------------------- AI second opinion
DETAILS = {"validation": val(AGENCY, model("saas", 0.85)), "evidence": {
    "services": [{"service": "SEO", "strength": "strong", "where": [{"field": "title", "text": "RankTool - SEO Software"}]}],
    "location": {"value": "Irvine, CA", "match": "local"}}}


def test_ai_answers_are_checked_against_the_evidence():
    items = cv.evidence_items(DETAILS, ["SEO", "PPC"])
    ok, why = cv.check_ai({"verdict": "indirect", "reason": "It is software, not an agency.", "evidence_used": ["their_model", "offer_0"]}, items)
    assert ok == {"verdict": "indirect", "reason": "It is software, not an agency.", "evidence_used": ["their_model", "offer_0"]} and why is None
    assert cv.check_ai({"verdict": "rival", "reason": "x", "evidence_used": ["offer_0"]}, items)[0] is None  # unknown verdict
    assert cv.check_ai({"verdict": "direct", "reason": "Same.", "evidence_used": ["press_release"]}, items)[0] is None  # cites nothing given
    bad, why = cv.check_ai({"verdict": "direct", "reason": "It has 250 employees.", "evidence_used": ["offer_0"]}, items)
    assert bad is None and "numbers" in why  # a fact from outside the evidence
    assert cv.check_ai("not json", items)[0] is None


class _Db:
    def get(self, *_a):
        return None


class _Row:
    domain = "ranktool.test"
    details = DETAILS


class _Site:
    owner_id = 1
    domain = "ours.test"


def _ai(monkeypatch, answer=None, error=None, config_error=None):
    from app.ai_providers import manager, providers
    from app.ai_providers.errors import AIConfigError, AIUnavailableError

    def resolve(db, user, task):
        if config_error:
            raise AIConfigError(config_error)
        assert task == "competitor_validation"
        return {"provider": "openai", "model": "gpt-test", "_task": task}

    async def chat(cfg, system, prompt, max_tokens=2048):
        if error:
            raise AIUnavailableError(error)
        assert "EVIDENCE" in prompt and "ranktool.test" in prompt
        return answer
    monkeypatch.setattr(manager, "resolve", resolve)
    monkeypatch.setattr(providers, "chat", chat)
    return asyncio.run(cv.ai_review(_Db(), _Site(), _Row(), ["SEO", "PPC"]))


def test_ai_second_opinion_is_recorded_labelled_and_never_changes_the_verdict(monkeypatch):
    out = _ai(monkeypatch, json.dumps({"verdict": "direct", "reason": "Both offer SEO.", "evidence_used": ["offer_0"]}))
    assert out["status"] == "ok" and out["verdict"] == "direct" and out["agrees_with_rules"] is False
    assert out["prompt_version"] == "competitor_validation/v1" and "AI second opinion" in out["label"]
    assert DETAILS["validation"]["verdict"] == "indirect"  # the rule-based verdict is untouched


def test_ai_unavailable_failed_or_malformed_keeps_the_rules(monkeypatch):
    assert _ai(monkeypatch, config_error="No AI provider is configured.")["status"] == "unavailable"
    assert _ai(monkeypatch, error="provider down")["status"] == "failed"
    bad = _ai(monkeypatch, "I think they compete.")
    assert bad["status"] == "rejected" and "JSON" in bad["error"]


def test_ai_endpoint_needs_a_validated_competitor_and_respects_project_isolation(client, auth):
    from app.db import session_scope
    from app.models import Competitor
    site = client.post("/api/sites", headers=auth, json={"name": "Iso", "url": "https://iso-owner.test/"}).json()
    with session_scope() as db:
        old = Competitor(site_id=site["id"], name="Old", url="https://old.test/", domain="old.test", details={})
        db.add(old)
        db.flush()
        old_id = old.id
    r = client.post(f"/api/sites/{site['id']}/competitors/{old_id}/validate-ai", headers=auth)
    assert r.status_code == 409 and "not been validated" in r.json()["detail"]
    other = client.post("/api/auth/register", json={"email": "val-other@example.com", "password": "correct horse battery"})
    h2 = {"Authorization": f"Bearer {other.json()['access_token']}"}
    assert client.post(f"/api/sites/{site['id']}/competitors/{old_id}/validate-ai", headers=h2).status_code in (403, 404)
