"""Business Profile intelligence: token-budgeted AI batches, verified-service carry-over, and target-market places.

The AI provider is replaced by a fake ``ai.complete`` (no live calls). Pacing is checked through ``site_profile._pause``."""
from __future__ import annotations

import asyncio
import json

import pytest

from app.ai_providers.errors import AIRateLimitError, AITokenLimitError
from app.integrations import ai
from app.models import Site
from app.services import geo_data, market, site_profile

BUDGET = {"input_tokens": 1000, "output_tokens": 200, "max_calls": 4, "tokens_per_minute": 100_000}


def _batch(n: int, pages: int = 2) -> dict:
    blocks = "\n\n".join(f"GROUP: G{n}\nURL: https://x.test/p{n}-{k}/\nTITLE: t\nTEXT: words" for k in range(pages))
    prompt = "INSTRUCTIONS\n\n" + blocks
    return {"pages": [f"https://x.test/p{n}-{k}/" for k in range(pages)], "groups": [f"G{n}"], "prompt": prompt, "hash": f"h{n}",
            "est_tokens": len(prompt) // 4}


@pytest.fixture
def fake_ai(monkeypatch):
    calls: list[str] = []
    script: list = []

    async def complete(cfg, prompt, max_tokens=None, **kw):
        calls.append(prompt)
        step = script.pop(0) if script else json.dumps({"services": [{"value": f"S{len(calls)}"}]})
        if isinstance(step, Exception):
            raise step
        return step
    monkeypatch.setattr(ai, "complete", complete)
    pauses: list[float] = []

    async def pause(s):
        pauses.append(s)
    monkeypatch.setattr(site_profile, "_pause", pause)
    return {"calls": calls, "script": script, "pauses": pauses}


def run(batches, budget=BUDGET, reuse=None):
    return asyncio.run(site_profile.read_with_ai({"provider": "fake", "model": "m"}, batches, budget, reuse or {}))


def test_all_batches_read_and_merged(fake_ai):
    info = run([_batch(1), _batch(2)])
    assert info["used"] and not info["partial"]
    assert [b["status"] for b in info["batches"]] == ["ok", "ok"]
    merged = site_profile.merge_parsed(info["answers"])
    assert [s["value"] for s in merged["services"]] == ["S1", "S2"]


def test_unchanged_batch_reuses_previous_answer_without_a_call(fake_ai):
    info = run([_batch(1), _batch(2)], reuse={"h1": {"services": [{"value": "Old"}]}})
    assert [b["status"] for b in info["batches"]] == ["reused", "ok"]
    assert len(fake_ai["calls"]) == 1


def test_invalid_json_is_retried_once_then_reported_failed(fake_ai):
    fake_ai["script"] += ["not json", json.dumps({"services": []})]
    info = run([_batch(1)])
    assert info["batches"][0]["status"] == "ok" and info["batches"][0]["tries"] == 2
    fake_ai["script"] += ["nope", "still nope"]
    info = run([_batch(2)])
    assert info["batches"][0]["status"] == "failed" and not info["used"]
    assert "did not return usable results" in info["reason"]


def test_rate_limit_stops_remaining_batches_and_keeps_partial(fake_ai):
    fake_ai["script"] += [json.dumps({"services": [{"value": "A"}]}), AIRateLimitError("Groq asks to wait 30 s.", retry_after=30)]
    info = run([_batch(1), _batch(2), _batch(3)])
    assert [b["status"] for b in info["batches"]] == ["ok", "failed", "skipped"]
    assert info["used"] and info["partial"]
    assert "2 of 3 AI batches failed" in info["reason"]
    assert len(fake_ai["calls"]) == 2


def test_token_limit_splits_the_batch(fake_ai):
    fake_ai["script"] += [AITokenLimitError("Request too large: tokens per minute")]
    info = run([_batch(1, pages=4)])
    st = [b["status"] for b in info["batches"]]
    assert st == ["split", "ok", "ok"]
    halves = fake_ai["calls"][1:]
    assert all("INSTRUCTIONS" in h for h in halves) and sum(h.count("URL: ") for h in halves) == 4


def test_tokens_per_minute_is_respected(fake_ai):
    b1, b2 = _batch(1), _batch(2)
    tight = {**BUDGET, "tokens_per_minute": b1["est_tokens"] + BUDGET["output_tokens"] + 10}
    info = run([b1, b2], budget=tight)
    assert fake_ai["pauses"] and fake_ai["pauses"][0] > 0
    assert info["batches"][1].get("paced_s")


def test_never_reports_success_when_every_batch_fails(fake_ai):
    fake_ai["script"] += [AIRateLimitError("limit")]
    info = run([_batch(1), _batch(2)])
    assert not info["used"] and not info["partial"] and info["provider"] is None


def test_batches_fit_the_input_budget_and_dedupe_pages():
    site = Site(name="x", url="https://x.test/", domain="x.test")
    text = "Unique copy about this page. " * 40
    pages = [{"url": f"https://x.test/s{k}/", "title": f"T{k}", "h1": f"H{k}", "headings": [], "meta": "", "text": f"{k} {text}", "pagerank": 1 / (k + 1)}
             for k in range(12)]
    pages.append({**pages[3], "url": "https://x.test/copy-of-3/"})
    ev = {"pages": pages, "detected": {"services": []}, "jsonld": [], "gsc": {"queries": []}}
    budget = {**BUDGET, "input_tokens": 800, "max_calls": 3}
    batches, cov = site_profile.ai_batches(site, ev, budget)
    assert len(batches) <= 3
    assert cov["duplicates"] == 1
    cap = 800 * site_profile.CHARS_PER_TOKEN
    assert all(len(b["prompt"]) <= cap + 2000 for b in batches)  # instruction text plus the business context lines
    assert cov["pages_sent"] + cov["pages_skipped"] == 12


# --------------------------------------------------------------------------- verified services survive a rebuild
def _verified(value="Web Design", page="https://x.test/web-design/"):
    return site_profile.item("services", "Service (verified on the website)", value, "fact", "website_verified",
                             [{"url": page}]) | {"evidence": {"page_url": page}}


def test_failed_supporting_page_keeps_status_and_flags_recheck():
    prev = {"sections": {"services": [_verified()]}}
    sections = {"services": []}
    site_profile.carry_over(sections, prev, {"https://x.test/web-design/": 404})
    it = sections["services"][0]
    assert it["origin"] == "website_verified" and it["kind"] == "fact"
    assert "HTTP 404" in it["needs_recheck"]["reason"]


def test_missing_page_flags_recheck():
    sections = {"services": []}
    site_profile.carry_over(sections, {"sections": {"services": [_verified()]}}, {})
    assert "not in the latest crawl" in sections["services"][0]["needs_recheck"]["reason"]


def test_rejection_is_never_reversed_by_a_rebuild():
    rejected = site_profile.item("services", "Service", "Logo Design", "rejected", "owner")
    fresh = site_profile.item("services", "Service (verified on the website)", "Logo Design", "fact", "website_verified")
    sections = {"services": [fresh]}
    site_profile.carry_over(sections, {"sections": {"services": [rejected]}}, {})
    assert [i["kind"] for i in sections["services"]] == ["rejected"]


# --------------------------------------------------------------------------- target-market places
def test_geo_options_are_data_driven():
    o = geo_data.options("us", "IL")
    assert any(r["code"] == "IL" for r in o["regions"]) and "Chicago" in o["cities"]
    assert geo_data.options("zz")["regions"] == []


def test_market_places_follow_coverage():
    assert market.target_places("us", "IL", ["Chicago"], "city", []) [0].lower() == "chicago"
    wide = market.target_places("us", "IL", ["Chicago"], "state", [])
    assert any("illinois" in p.lower() for p in wide)
    assert market.market_label("us", "IL", ["Chicago"], "city_surrounding") == "Chicago, Illinois, United States and surrounding areas"
