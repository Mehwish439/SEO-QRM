"""Stage 4 content generation: blog articles, service pages, landing pages, product descriptions and location pages, written by the
configured AI provider from this project's evidence (``content.sources``) and saved as a *suggested* change for human review.

Reused, not rebuilt: the provider manager and AI run recording (``ai_providers``), the draft shape and Markdown rendering of competitor
gap drafts (``services.gap_report``), the unsupported-number/name checks (``optimization.optimizer``) and the change workflow
(``optimization.workflow``: versions, approval bound to the exact text, audit log).

Never: a template or rule-based text when the provider fails (the error is returned and nothing is saved), facts the evidence does
not contain (they must be written as [PLACEHOLDER: ...]), or publishing. A new draft can only become a WordPress *draft* after
approval (``wordpress.drafts``); going live is done by a person in WordPress admin.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from ..models import OptChange, Site, User
from . import sources

TASK = "content_generation"
SYSTEM = (
    "You are a careful website copywriter inside the QRM SEO Platform. You write for the business described in EVIDENCE, in its voice, "
    "for the people searching the target keyword. Ground every factual statement in an EVIDENCE item and cite its id. Never invent "
    "services, products, locations, prices, years, client numbers, results, awards, reviews, guarantees, team names or statistics: "
    "write [PLACEHOLDER: what the owner must fill in] instead. Items marked verified=false were detected on the website but not confirmed "
    "by the owner: mention them only with a [PLACEHOLDER: confirm ...] note. Competitor items are topics to consider, never text to copy or "
    "paraphrase. Do not promise rankings, traffic or results. Do not stuff keywords: use the keyword where it reads naturally. "
    "No word-count targets: cover what the searcher needs. Reply with one JSON object only."
)
SHAPES = {
    "blog_article": ("an SEO blog article that fully answers the search. Give: title (30-60 characters), meta_description (120-155 "
                     "characters), h1, intro that answers the main question in its first two sentences, 4-8 sections (H2 and body), an FAQ of "
                     "the questions searchers ask (only if relevant), and a short call to action pointing to the related service page."),
    "service_page": ("a service page for ONE service of this business that matches the keyword. Give: title, meta_description, h1, intro "
                     "(what the service is and who it is for), sections such as what is included, how it works, who it suits, why this "
                     "business (only evidenced reasons), an FAQ, and a call to action to the contact page."),
    "landing_page": ("a conversion landing page for the keyword: title, meta_description, h1, intro with the main benefit, 3-6 focused "
                     "sections (benefits, what you get, how to start), an FAQ that removes doubts, and one clear call to action."),
    "product_description": ("a product description for ONE product of this business that matches the keyword: title, meta_description, "
                            "h1, intro (what it is and who it is for), sections for features and benefits that the evidence supports, "
                            "an optional short FAQ and a call to action. Prices, sizes and specifications only from EVIDENCE."),
    "location_page": ("a location landing page for the service in the LOCATION given (a place recorded in EVIDENCE). Give: title, "
                      "meta_description, h1, intro, sections on the service in that area, how the business serves it and how to get in "
                      "touch, an FAQ and a call to action. Never name other towns, addresses or service areas that EVIDENCE does not contain."),
}
JSON_SPEC = ('{"title": str, "meta_description": str, "h1": str, "intro": str, "sections": [{"h2": str, "content": str, '
             '"evidence": [ids]}], "faq": [{"q": str, "a": str, "evidence": [ids]}], "cta": str, "internal_links": [{"anchor": str, '
             '"url": str, "reason": str}], "evidence_used": [ids]}')


class ContentError(ValueError):
    def __init__(self, message: str, status: int = 422, blockers: list[str] | None = None):
        super().__init__(message)
        self.status = status
        self.blockers = blockers or []


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:70] or "new-page"


def suggested_url(site: Site, keyword: str, taken: list[str] | tuple[str, ...] = ()) -> str:
    """A new address for new content; never one a page of the project already uses (that page would be overwritten or duplicated)."""
    u = urlsplit(site.url)
    used = {sources._norm_url(t) for t in taken}
    base = f"{u.scheme}://{u.netloc}/{_slug(keyword)}"
    url, n = f"{base}/", 2
    while sources._norm_url(url) in used:
        url, n = f"{base}-{n}/", n + 1
    return url


def prompt_data(ev: dict, *, location: dict | None = None, max_pages: int = 40) -> dict:
    return {"business": ev["site"]["name"], "website": ev["site"]["url"], "keyword": ev.get("keyword"),
            "EVIDENCE": [{k: i.get(k) for k in ("id", "kind", "text", "url", "verified")} for i in ev["items"]],
            "SITE_PAGES": [{"id": p["id"], "url": p["url"], "title": p["title"], "h2": p["h2"][:6]} for p in ev["pages"][:max_pages]],
            "LOCATION": location["text"] if location else None, "not_available": ev["missing"]}


def build_prompt(ctype: str, ev: dict, *, location: dict | None = None, notes: str = "") -> str:
    k = ev["keyword"]
    task = (f"TASK: Write {SHAPES[ctype]}\nTarget keyword: “{k['keyword']}” (search intent: {k['intent_label']}, from {k['intent_source']}). "
            f"Secondary keywords (use only where natural): {', '.join(k['secondary']) or 'none'}.\n")
    rules = ("RULES: Cite EVIDENCE ids (S, R, L, A, C, G, P items) for each section and FAQ answer. Internal links: only URLs from SITE_PAGES. "
             "Anything 'not_available' lists is unknown: do not guess it.\n")
    extra = f"OWNER NOTES (instructions, not facts): {notes.strip()[:500]}\n" if notes.strip() else ""
    return (task + rules + extra + "Reply with JSON only: " + JSON_SPEC + "\n\nDATA (JSON):\n"
            + json.dumps(prompt_data(ev, location=location), ensure_ascii=False, default=str)[:24000])


async def ask_json(db: Session, user: User, task: str, prompt: str, *, system: str, provider: str | None, model: str | None,
                   max_tokens: int = 6000) -> tuple[dict, dict]:
    """(parsed JSON object, run meta). One retry when the answer is not JSON. Provider errors propagate (AIConfigError, AIError):
    the caller reports them; there is no fallback text."""
    from ..ai_providers import manager, usage
    from ..ai_providers import runs as ai_runs
    from ..integrations import ai

    cfg = manager.resolve(db, user, task, provider, model)
    ai_runs.labelled(cfg, task)
    ai_runs.last_run.set(None)
    tokens: dict = {"prompt_tokens": None, "completion_tokens": None, "calls": 0}

    async def call(text: str) -> str:
        usage.reset()
        out = await ai.complete(cfg, text, system=system, max_tokens=max_tokens)
        used = usage.last.get() or {}
        tokens["calls"] += 1
        for k in ("prompt_tokens", "completion_tokens"):
            if used.get(k) is not None:
                tokens[k] = (tokens[k] or 0) + used[k]
        return out

    parsed = ai_runs.json_object(await call(prompt))
    if not isinstance(parsed, dict):
        ai_runs.annotate((ai_runs.last_run.get() or {}).get("run_uid"), {"schema_valid": False})
        parsed = ai_runs.json_object(await call(prompt + "\n\nYour previous answer was not valid JSON. Reply with the JSON object only."))
    run = ai_runs.last_run.get() or {}
    meta = {"provider": run.get("provider") or cfg.get("provider"), "model": run.get("model") or cfg.get("model"), "run_uid": run.get("run_uid"),
            "prompt_version": run.get("prompt_version") or ai_runs.prompt_version(task), "usage": tokens}
    if not isinstance(parsed, dict):
        ai_runs.annotate(run.get("run_uid"), {"schema_valid": False})
        raise ContentError("The AI provider did not return valid JSON twice; nothing was saved. Try again or choose another model.", 502)
    return parsed, meta


def _s(v) -> str | None:
    return str(v).strip() if isinstance(v, str | int | float) and str(v).strip() else None


def clean(parsed: dict, ev: dict) -> tuple[dict, list[str]]:
    """Well-formed parts only; cited ids kept when they exist; internal links only to this project's crawled pages."""
    known = sources.evidence_ids(ev)
    unknown: set[str] = set()

    def cites(x) -> list[str]:
        ids = [str(i).strip() for i in (x if isinstance(x, list) else []) if str(i).strip()]
        unknown.update(i for i in ids if i not in known)
        return [i for i in dict.fromkeys(ids) if i in known]

    own = {p["url"]: p for p in ev["pages"]}
    d = {"title": _s(parsed.get("title")), "meta_description": _s(parsed.get("meta_description")), "h1": _s(parsed.get("h1")),
         "intro": _s(parsed.get("intro")),
         "sections": [{"h2": _s(x.get("h2")), "content": _s(x.get("content")), "evidence": cites(x.get("evidence"))}
                      for x in parsed.get("sections") or [] if isinstance(x, dict) and _s(x.get("h2")) and _s(x.get("content"))][:12],
         "faq": [{"q": _s(x.get("q")), "a": _s(x.get("a")), "evidence": cites(x.get("evidence"))}
                 for x in parsed.get("faq") or [] if isinstance(x, dict) and _s(x.get("q")) and _s(x.get("a"))][:8],
         "cta": _s(parsed.get("cta")),
         "internal_links": [{"anchor": _s(x.get("anchor")), "url": x["url"], "reason": _s(x.get("reason"))}
                            for x in parsed.get("internal_links") or [] if isinstance(x, dict) and x.get("url") in own and _s(x.get("anchor"))][:10]}
    d["evidence_used"] = sorted(set(cites(parsed.get("evidence_used"))) | {i for s in d["sections"] + d["faq"] for i in s["evidence"]})
    dropped = [x.get("url") for x in parsed.get("internal_links") or [] if isinstance(x, dict) and x.get("url") not in own]
    notes = ([f"Ignored evidence ids that do not exist: {', '.join(sorted(unknown))}."] if unknown else []) + \
            ([f"Removed links to pages that are not on this website's crawl: {', '.join(str(u) for u in dropped[:5])}."] if dropped else [])
    return d, notes


def checks(content: str, ev: dict, extra: dict | None = None) -> dict:
    """Numbers and names the evidence does not contain, and placeholders the owner must fill (list numbering is not a claim)."""
    from ..optimization import optimizer

    ground = sources.grounding(ev) + " " + json.dumps(extra or {}, ensure_ascii=False, default=str)
    nums = optimizer.unsupported_numbers(re.sub(r"(?m)^\s*\d+[.)]\s", "", content), ground)
    return {"numbers_to_verify": list(dict.fromkeys(n.rstrip(".,") for n in nums if n.rstrip(".,"))),
            "names_to_verify": optimizer.unsupported_names(content, ground),
            "placeholders": sorted(set(re.findall(r"\[PLACEHOLDER:[^\]]+\]", content)))}


def save_change(db: Session, site: Site, user: User, *, element: str, url: str, original: str, content: str, rationale: str, meta: dict,
                details: dict, target_query: str | None = None, note: str = "") -> OptChange:
    from ..ai_providers import runs as ai_runs
    from ..optimization import workflow

    label = f"{meta.get('provider')}:{meta.get('model')}"
    ch = OptChange(site_id=site.id, url=url[:2048], element=element, original_value=original, proposed_value=content, rationale=rationale[:1000],
                   target_query=(target_query or None) and target_query[:500], high_impact=False, status="suggested", source="ai", ai_provider=label[:60],
                   created_by=user.id, **ai_runs.change_fields(), details={"studio": True, "ai": meta, **details})
    db.add(ch)
    db.flush()
    workflow.record_version(db, ch, "original", original, None, "From the latest crawl of your website" if original != "Not on your website" else "New content")
    workflow.record_version(db, ch, "proposed", content, user.id, note or f"Written by AI ({label}) in Content Studio from project evidence")
    workflow.log(db, site.id, "change", ch.id, "created", user.id, None, "suggested", note or f"Content Studio: {element}")
    return ch


NEW_CONTENT_BLOCKER = ("New content: after approval, create an unpublished WordPress draft from Content Studio. Publishing it is done by a "
                       "person in WordPress admin; the platform never publishes new content.")


async def generate(db: Session, site: Site, user: User, *, ctype: str, keyword: str, location: str | None = None, notes: str = "",
                   provider: str | None = None, model: str | None = None) -> dict:
    from . import quality

    if ctype not in SHAPES:
        raise ContentError(f"Unknown content type '{ctype}'. Choose one of: {', '.join(SHAPES)}.")
    ev = sources.gather(db, site, keyword=keyword)
    block = sources.blockers(ev, ctype, location=location)
    if block:
        raise ContentError("Not enough project evidence to write this content: " + " ".join(block), 422, block)
    loc = sources.matching_location(ev, location) if ctype == "location_page" else None
    parsed, meta = await ask_json(db, user, TASK, build_prompt(ctype, ev, location=loc, notes=notes), system=SYSTEM, provider=provider, model=model)
    draft, notes_out = clean(parsed, ev)
    if not draft["h1"] or len(draft["sections"]) < (1 if ctype == "product_description" else 2):
        raise ContentError("The AI answer had no usable heading or too few sections; nothing was saved. Try again or choose another model.", 502)
    if not draft["evidence_used"]:
        raise ContentError("The AI answer cited none of the project evidence, so it cannot be trusted as grounded; nothing was saved. "
                           "Try again or choose another model.", 502)
    from ..services import gap_report

    content = gap_report.to_markdown(draft)
    found = checks(content, ev, {"location": loc})
    url = suggested_url(site, keyword, [p["url"] for p in ev["pages"]])
    report = quality.check(db, site, ctype=ctype, draft=draft, content=content, ev=ev, found=found)
    used = [i for i in ev["items"] if i["id"] in draft["evidence_used"]]
    ch = save_change(db, site, user, element=ctype, url=url, original="Not on your website", content=content, meta=meta, target_query=keyword,
                     rationale=f"{sources.CONTENT_TYPES[ctype]} for “{ev['keyword']['keyword']}” ({ev['keyword']['intent_label']} intent), written from "
                               f"{len(used)} evidence item(s) of this project.",
                     details={"content_type": ctype, "keyword": ev["keyword"], "location": loc["text"] if loc else None, "draft": draft,
                              "evidence": used, "missing": ev["missing"], "notes": notes_out, "quality": report, "suggested_url": url,
                              "publishable": False, "publish_blocker": NEW_CONTENT_BLOCKER, **found})
    db.commit()
    from ..api.optimization import change_out

    return {"change": change_out(ch, []), "draft": draft, "content": content, "quality": report, "evidence": used, "missing": ev["missing"],
            "notes": notes_out, "ai": meta, **found}


__all__ = ["SHAPES", "ContentError", "ask_json", "build_prompt", "checks", "clean", "generate", "save_change", "suggested_url"]
