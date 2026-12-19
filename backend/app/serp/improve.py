"""Page improvement layer of the SERP analysis: turns findings into complete, page-specific recommendations.

Every recommendation carries: title, priority (Critical/High/Medium/Low), the issue found, the page's current content, the
recommended improvement, ready-to-use suggested content, where to add it, why, the realistic benefit, the effort and the evidence.

Suggested content is built only from verified data: the selected page's own title, headings, sentences, links and JSON-LD, the
website's own URLs (latest crawl) and the headings of fetched direct competitors. Anything only the business owner can know is
marked ``[CONFIRM: ...]`` instead of being invented. Optional AI drafting (``ai_prompt`` / ``clean_ai``) rewrites these drafts into
finished prose and is checked against the same data.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

from ..text import content_tokens, stem
from . import insight

PRIORITY_LABEL = {"critical": "Critical", "high": "High", "medium": "Medium", "low": "Low"}
ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
ACRONYMS = {"seo", "ppc", "sem", "smm", "cro", "ai", "ui", "ux", "b2b", "b2c", "crm", "cms", "faq", "faqs", "roi", "gbp", "usa", "us", "llc"}
SEPARATORS = re.compile(r"\s+[|\-–—:•·]\s+")
BAD_SENTENCE = re.compile(r"cookie|all rights reserved|©|click here|privacy policy|terms of (use|service)|subscribe|\|", re.I)
PROCESS_HEAD = re.compile(r"\b(process|how (it|we) works?|our approach|step|steps|methodology|what to expect|getting started|how we do it)\b", re.I)
SERVICES_HEAD = re.compile(r"\b(services|what we (offer|do)|what'?s included|solutions we|our offerings?)\b", re.I)
AUDIENCE_RX = re.compile(r"\b(who (we|it'?s|this is) (help|serve|for|work with)|industries|businesses we|clients we|ideal for|is this right for)\b", re.I)
DIFF_HEAD = re.compile(r"\b(why (choose|work with|us|hire)|what (sets|makes)|benefits|advantages?|difference|why .* (agency|company|team))\b", re.I)
ZERO_WIDTH = re.compile(r"[\u200b-\u200d\u2060\ufeff]")
ARCHIVE_URL = re.compile(r"/(author|category|tag|tags|page/\d+|feed|wp-json|search)(/|$)|[?&](p|s|page_id)=", re.I)
CAP_RUN = re.compile(r"(?:\b[A-Z][\w&'’-]*\s+){4,}[A-Z]")  # 5+ capitalised words in a row: menu or heading text, not a sentence
# client voice (testimonials, reviews): never reused as the business's own description, process or answer
GLUED_HEADING = re.compile(r"(?<=[a-z])\s+(?=(?:We|Our|You|Your)\s+[a-z])")
GLUED_NAME = re.compile(r"[a-z][A-Z]{2,}|\b(CEO|CMO|CTO|COO)\b")  # "Shabaz SarfrazCEO": a reviewer name glued to a job title
TESTIMONIAL = re.compile(r"\b(founder|owner|director)\s*[-–,]|\b(they|their team|the team) (came|helped|did|were|took|made|delivered)\b"
                         r"|\bwe (saw|finally|were|felt|have seen|got|had)\b|\b(highly recommend|excellent experience|great experience|pleasure to work|"
                         r"thank you|thanks to|couldn'?t be happier|so happy|exceeded our)\b|\b(our|my) (sales|business|revenue|leads|traffic) (grew|increased|doubled)", re.I)
LEAD_MODIFIER = re.compile(r"^(data[- ]driven|results?[- ]driven|best|top|leading|professional|expert|affordable|trusted|award[- ]winning|full[- ]service|"
                           r"premier|reliable|experienced|custom|strategic)\s+", re.I)
CONTACT_URL = re.compile(r"/(contact|contact-us|get-a-quote|quote|consultation|book|schedule)(/|$)", re.I)


# --------------------------------------------------------------------------------------------------- small text helpers
def tidy(text: str) -> str:
    """Readable heading casing: all-lower or ALL-CAPS text becomes Title Case; known acronyms stay upper case."""
    t = re.sub(r"\s+", " ", ZERO_WIDTH.sub("", text or "")).strip(" |-–—:•·")
    if t and (t.islower() or t.isupper() or re.search(r"\b(Seo|Ppc|Sem|Faq)\b", t)):
        t = " ".join(w.capitalize() if w.lower() not in ("and", "of", "for", "in", "the", "to", "a", "an", "on", "with") or i == 0 else w.lower()
                     for i, w in enumerate(t.lower().split()))
    return " ".join(w.upper() if w.lower().strip("(),.") in ACRONYMS else w for w in t.split())


def _stems(text: str | None) -> set[str]:
    return {stem(t) for t in content_tokens(text or "")}


def main_text(mine: dict) -> str:
    """The page text from its first heading on, with every heading turned into a hard break: menus that themes render outside
    <nav>/<header> come before the first heading, and headings must never be glued to the sentence after them."""
    text = ZERO_WIDTH.sub("", mine.get("text") or "")
    heads = [ZERO_WIDTH.sub("", h.get("text") or "").strip() for h in mine.get("headings", []) if len((h.get("text") or "").strip()) >= 6]
    if heads:
        first = text.find(heads[0])
        if 0 <= first < len(text) // 2:
            text = text[first:]
    for h in sorted(set(heads), key=len, reverse=True):
        text = text.replace(h, " ¶ ")
    return text


def sentences(text: str, limit: int = 4000) -> list[str]:
    """Clean, complete sentences (pass ``main_text(page)``): 40-260 characters, ending in punctuation, not menu or heading text."""
    out = []
    for chunk in (text or "")[:limit].split("¶"):
        for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9“\"‘])", chunk):
            s = s.strip()
            glue = list(GLUED_HEADING.finditer(s))
            if glue:  # "Planning the Experience Strategy We create ...": a styled heading (not an <h*> tag) glued to the sentence
                s = s[glue[-1].end():]
            if 40 <= len(s) <= 260 and 7 <= len(s.split()) <= 45 and s[-1] in ".!?" and not BAD_SENTENCE.search(s) and not s.isupper() \
                    and not CAP_RUN.search(s) and "?" not in s[:-1] and not TESTIMONIAL.search(s) and not GLUED_NAME.search(s):
                out.append(s)
    return out


def _first_segment(title: str | None, brand_words: set[str]) -> str | None:
    segs = [s for s in SEPARATORS.split(title or "") if s.strip()]
    segs = [s for s in segs if not (_stems(s) and _stems(s) <= brand_words)]
    return segs[0].strip() if segs else None


def brand(mine: dict, url: str) -> str:
    """The business name: the Organization/LocalBusiness name in the page's markup, else the title suffix, else the domain."""
    names = mine.get("schema_org_names") or []
    if names:
        return names[0]
    segs = [s.strip() for s in SEPARATORS.split(mine.get("title") or "") if s.strip()]
    label = insight.domain_of(url).split(".")[0]
    if len(segs) > 1 and (label[:5] in segs[-1].lower().replace(" ", "") or len(segs[-1].split()) <= 5):
        return segs[-1]
    return label.replace("-", " ").title()


# --------------------------------------------------------------------------------------------------- context
def context(url: str | None, keyword: str, parts: dict, intent_res: dict, mine: dict | None, content: dict, schema: dict, own: dict,
            rows: list[dict], site_pages: list[dict] | None, collected: str) -> dict:
    """Everything the recommendation builders may use. ``rows`` still carry their fetched ``_page`` here."""
    comp = []
    for r in rows:
        if r.get("included") and r.get("_page") and r.get("category") in content.get("evidence_categories", ("direct_competitor",)):
            comp.append({"url": r["url"], "domain": insight.domain_of(r["url"]), "category": r.get("category"), "title": r.get("title"),
                         "h1": r.get("h1"), "headings": [{"level": h.get("level"), "text": h.get("text")} for h in r["_page"].get("headings", [])[:80]]})
    ctx = {"url": url, "keyword": keyword, "parts": parts, "intent": intent_res, "mine": mine, "content": content, "schema": schema, "own": own,
           "competitors": comp, "site_pages": site_pages, "collected": collected}
    if mine is not None and url:
        ctx["brand"] = brand(mine, url)
        ctx["phrase"], ctx["phrase_source"] = topic_phrase(mine, parts, ctx["brand"], keyword)
        ctx["location_verified"] = bool(parts["locations"]) and bool(insight.location_match(parts, mine.get("title"), mine.get("h1"), mine.get("text", "")[:30000]))
        city = next((loc for loc in parts["locations"] if loc not in insight.LOCAL_PHRASES), None)
        page_city = next((c for _, c in [strip_city(tidy(x or "")) for x in (mine.get("h1"), mine.get("title"))] if c), None)
        # a place is used only when the page itself names it: the searched city if the page mentions it, else the city in the page's own heading
        ctx["city"] = tidy(city) if city and ctx["location_verified"] else page_city
        ctx["phrase_loc"] = f"{ctx['phrase']} in {ctx['city']}" if ctx["city"] else ctx["phrase"]
        ctx["topic_stems"] = (_stems(ctx["phrase"]) | set(parts["core"])) - insight.GENERIC_STEMS - insight.MODIFIER_STEMS - set(parts["location_stems"])
    return ctx


def topic_phrase(mine: dict, parts: dict, brand_name: str, keyword: str = "") -> tuple[str, str]:
    """The service as the page itself words it (H1 or title), so headings read naturally; the keyword's own words otherwise."""
    bw = _stems(brand_name)
    cands = []
    for src, text in (("H1", mine.get("h1")), ("title", _first_segment(mine.get("title"), bw))):
        if text and 3 <= len(text) <= 70:
            cands.append((len(insight.missing_topic_words(parts, text)), src, text))
    cands.sort(key=lambda c: c[0])
    if cands and cands[0][0] == 0:
        return strip_city(tidy(cands[0][2]))[0], f"your page's {cands[0][1]}"
    words = [w for w in re.findall(r"[A-Za-z0-9+&']+", keyword or "") if w]
    if not words:
        words = [w for w in re.findall(r"[a-z0-9]+", " ".join(parts["core"]))]
    loc = {t for loc in parts["locations"] for t in loc.split()}
    kept = [w for w in words if w.lower() not in loc and w.lower() not in ("in", "near", "me", "for", "the", "best", "top")]
    return tidy(" ".join(kept)), "the keyword (your page does not name the service yet)"


def strip_city(phrase: str) -> tuple[str, str | None]:
    """'Social Media Marketing Agency Chicago' -> ('Social Media Marketing Agency', 'Chicago'): the place is added back as 'in Chicago'."""
    for city in sorted(insight.CITIES + insight.US_STATES, key=len, reverse=True):
        m = re.search(rf"(?:,?\s+(?:in|near|for)\s+|\s+){re.escape(city)}(?:,?\s+[A-Z]{{2}})?\s*$", phrase, re.I)
        if m and m.start() > 0:
            return phrase[:m.start()].strip(" ,"), tidy(city)
    for city in sorted(insight.CITIES, key=len, reverse=True):  # 'Data Driven Chicago PPC Agency' -> 'Data Driven PPC Agency'
        m = re.search(rf"(?<![\w-]){re.escape(city)}(?![\w-])\s+", phrase, re.I)
        rest = (phrase[:m.start()] + phrase[m.end():]).strip() if m else ""
        if m and len(rest.split()) >= 2:
            return re.sub(r"\s+", " ", rest), tidy(city)
    return phrase, None


def service_name(phrase: str) -> str:
    """The service itself, without the provider noun or praise: 'Data Driven PPC Agency' -> 'PPC'."""
    name = re.sub(r"\s+(agency|agencies|company|companies|firm|experts?|specialists?)$", "", strip_city(phrase)[0], flags=re.I).strip() or phrase
    return LEAD_MODIFIER.sub("", name).strip() or name


def _short_topic(phrase: str) -> str:
    return re.sub(r"\s+(services?|agency|company|solutions)$", "", phrase, flags=re.I).strip() or phrase


def intro_sentences(ctx: dict, n: int = 3, max_words: int = 90) -> list[str]:
    """Sentences from the top of the page that are about the topic: the material an introduction can be built from."""
    sents = sentences(main_text(ctx["mine"]), 6000)
    topical = [s for s in sents if _stems(s) & ctx["topic_stems"]]
    out, words = [], 0
    for s in topical or sents[:2]:
        if words + len(s.split()) > max_words:
            break
        out.append(s)
        words += len(s.split())
        if len(out) >= n:
            break
    return out


def _supporting(ctx: dict, stems: set[str], n: int = 2) -> list[str]:
    """Sentences on the page about the given words. The words the page's own topic already covers ('ads' on an ads page) cannot prove a
    sentence is about a sub-topic, so every distinctive word must be there; with no distinctive word, two topic words are needed."""
    stems = set(stems) - insight.GENERIC_STEMS
    distinct = stems - ctx["topic_stems"] - set(ctx["parts"]["core"])
    if distinct:
        need, pool = (len(distinct) if len(distinct) <= 2 else max(2, round(0.75 * len(distinct)))), distinct
    else:
        need, pool = min(2, len(stems)), stems
    if not pool or need < 1:
        return []
    return [s for s in sentences(main_text(ctx["mine"]), 30000) if len(_stems(s) & pool) >= need][:n]


def _heads(mine: dict, levels=(2, 3, 4)) -> list[str]:
    return [h["text"] for h in mine.get("headings", []) if h.get("level") in levels and h.get("text")]


def _has_heading(mine: dict, rx: re.Pattern) -> str | None:
    return next((h for h in _heads(mine, (1, 2, 3, 4)) if rx.search(h)), None)


def _norm_path(u: str) -> str:
    p = urlsplit(u)
    return f"{(p.hostname or '').removeprefix('www.')}{p.path.rstrip('/') or '/'}"


# --------------------------------------------------------------------------------------------------- recommendation shape
def make(rid: str, ctx: dict, *, title: str, priority: str, issue: str, current: str, improvement: str, content: str, fmt: str,
         where: str, why: str, benefit: str, effort: str, evidence: list[str], basis: str, verify: str, element: str | None = None,
         parts: dict | None = None, confirm: list[str] | None = None, notes: list[str] | None = None, evidence_urls: list[str] | None = None) -> dict:
    confirm = confirm if confirm is not None else sorted(set(re.findall(r"\[CONFIRM:[^\]]+\]", content)))
    return {"id": rid, "title": title, "page": ctx["url"], "priority": priority, "priority_label": PRIORITY_LABEL[priority],
            "issue": issue, "current": current, "improvement": improvement,
            "suggested": {"format": fmt, "content": content, "parts": parts or {}, "confirm": confirm, "notes": notes or []},
            "where": where, "why": why, "benefit": benefit, "effort": effort, "evidence": evidence, "evidence_urls": evidence_urls or [ctx["url"]],
            "basis": basis, "verify": verify, "element": element,
            # older fields kept for the Growth Plan / Action Center and saved analyses
            "change": improvement, "source": f"SERP comparison collected {ctx['collected']}", "label": "Suggestion (review before applying)"}


AUDIT = "Target page audit"
COMPETITOR = "Competitor evidence"
INTENT = "Page audit and search intent (not verified by competitors)"


# --------------------------------------------------------------------------------------------------- builders
def rec_title(ctx: dict, base: dict | None) -> dict | None:
    mine = ctx["mine"]
    cur = (mine.get("title") or "").strip()
    missing = insight.missing_topic_words(ctx["parts"], cur)
    if cur and not missing and 25 <= len(cur) <= 65:
        return None
    b = ctx["brand"]
    cands = [f"{ctx['phrase_loc']} | {b}", f"{ctx['phrase_loc']} – {b}", ctx["phrase_loc"], f"{ctx['phrase']} | {b}"]
    best = next((c for c in cands if len(c) <= 60), ctx["phrase_loc"][:60])
    issue = ("The page has no <title> element." if not cur else
             f"The title does not name the searched topic (missing: {', '.join(missing)})." if missing else
             f"The title is {len(cur)} characters; search results usually cut titles at about 60.")
    return make("title-topic", ctx, title="Rewrite the page title so it names the service", priority="critical" if not cur else "high" if missing else "medium",
                issue=issue, current=f"“{cur}” ({len(cur)} characters)" if cur else "No title", improvement="Replace the <title> with the suggested text (keep it under 60 characters).",
                content=best, fmt="title", parts={"length": len(best), "alternatives": [c for c in cands if c != best and len(c) <= 65][:2]},
                where="The <title> tag in the page <head> (in WordPress: the SEO title field of your SEO plugin for this page).",
                why=f"The title is the clickable headline in search results and a main signal of the page's topic. It uses {ctx['phrase_source']} so it matches what the page is about"
                    + (f", and names {ctx['city']} because the page mentions it." if ctx["phrase_loc"] != ctx["phrase"] else "."),
                benefit="A title that plainly names the service can make the listing more relevant and easier to choose. It does not guarantee a higher position.",
                effort="Low", evidence=[f"Current title: “{cur or 'none'}”", f"Keyword: {ctx['keyword']}"], basis=AUDIT, element="title",
                verify="View the page source after publishing: the <title> shows the new text.")


def rec_meta(ctx: dict) -> dict | None:
    mine = ctx["mine"]
    cur = (mine.get("meta_description") or "").strip()
    ok_topic = not insight.missing_topic_words(ctx["parts"], cur)
    if cur and ok_topic and 70 <= len(cur) <= 165:
        return None
    sents = intro_sentences(ctx, n=3, max_words=60)
    draft = ""
    for s in sents:
        if len(draft) + len(s) + 1 > 158:
            break
        draft = (draft + " " + s).strip()
    if not draft:
        draft = f"{ctx['phrase_loc']} from {ctx['brand']}. [CONFIRM: one sentence on what is included and who it is for.]"
        notes = ["Your page has no sentence about the topic short enough to reuse, so the description needs your input."]
    else:
        notes = ["Built from sentences already on your page. Use “Write with AI” for a smoother version."]
    issue = ("The page has no meta description, so search engines choose a snippet themselves." if not cur else
             "The meta description does not mention the service." if not ok_topic else f"The meta description is {len(cur)} characters (aim for 120–155).")
    return make("meta-description", ctx, title="Write a meta description for this page", priority="medium", issue=issue,
                current=f"“{cur}” ({len(cur)} characters)" if cur else "No meta description",
                improvement="Add the suggested meta description (120–155 characters is a good length).", content=draft, fmt="meta_description",
                parts={"length": len(draft)}, notes=notes,
                where="The meta description field in the page <head> (in WordPress: the SEO plugin's meta description for this page).",
                why="The description is often shown under the title in search results; a clear summary helps people decide to click.",
                benefit="Can improve how attractive the listing is. Search engines may still show different text.", effort="Low",
                evidence=[f"Current meta description: “{cur or 'none'}”"], basis=AUDIT, element="meta_description",
                verify="View the page source: <meta name=\"description\"> contains the new text.")


def rec_h1(ctx: dict, missing: bool) -> dict:
    mine = ctx["mine"]
    h1 = mine.get("h1")
    intro = intro_sentences(ctx)
    intro_text = " ".join(intro) if intro else (f"[CONFIRM: two or three sentences saying what your {ctx['phrase'].lower()} include and who they are for, "
                                                "using only facts about your business.]")
    content = f"<h1>{ctx['phrase_loc']}</h1>\n<p>{intro_text}</p>"
    notes = [f"Why this heading: it uses {ctx['phrase_source']} (“{ctx['phrase']}”), so it states the subject of this page in words visitors recognise."]
    if ctx["city"]:
        notes.append(f"{ctx['city']} is included because your page already names it.")
    elif ctx["parts"]["locations"]:
        notes.append(f"{tidy(ctx['parts']['locations'][0])} is not included: the page does not mention it. Add it only if you really serve that area.")
    notes.append("Introduction: assembled from sentences already on your page." if intro else "Introduction: needs your input (no suitable sentence on the page).")
    if missing:
        top = next((h for h in mine.get("headings", [])[:3] if h.get("level") in (2, 3) and not insight.missing_topic_words(ctx["parts"], h.get("text"))), None)
        if top:
            notes.insert(0, f"Your page already shows “{tidy(top['text'])}” as its first heading (an H{top['level']}). Turning that heading into the H1 is enough; "
                            "do not add a second heading with the same words.")
        return make("h1-missing", ctx, title="Add a clear main heading (H1)", priority="high", issue="No <h1> element was found in the fetched HTML of the page.",
                    current=(f"No H1. The first heading is an H{top['level']}: “{tidy(top['text'])}”." if top else "No H1.")
                    + (" The page then says: “" + intro[0][:140] + "”" if intro else ""),
                    improvement=(f"Change the H{top['level']} “{tidy(top['text'])}” into the H1 and word it as below." if top else
                                 "Add one H1 at the top of the main content, followed by a short introduction."), content=content, fmt="html",
                    parts={"h1": ctx["phrase_loc"], "intro": intro_text, "existing_heading": tidy(top["text"]) if top else None}, notes=notes,
                    where=(f"Replace the H{top['level']} “{tidy(top['text'])}” at the top of the main content (in WordPress: change that heading block's level to H1)."
                           if top else "At the beginning of the main page content, above the introductory paragraph (in WordPress: the page's first heading block, set to H1)."),
                    why="The H1 tells visitors and search engines what the page is about; without one, the page's topic is less clear.",
                    benefit="Makes the page topic clearer and gives the content a logical structure. It is one signal among many, not a ranking guarantee.",
                    effort="Low", evidence=[f"{ctx['url']}: no <h1> in the HTML"], basis=AUDIT, element="h1",
                    verify="Re-run this analysis: the target page shows the new H1.")
    return make("h1-topic", ctx, title="Make the main heading (H1) state the service", priority="medium",
                issue=f"The H1 does not name the searched topic (missing: {', '.join(insight.missing_topic_words(ctx['parts'], h1))}).",
                current=f"H1: “{h1}”", improvement=f"Use “{ctx['phrase_loc']}” as the H1. Keep the current line “{h1}” as a subheading or opening sentence if you like its tone.",
                content=content, fmt="html", parts={"h1": ctx["phrase_loc"], "intro": intro_text}, notes=notes,
                where="Replace the current H1 at the top of the main content.", why="A heading that names the service confirms to visitors that they are on the right page.",
                benefit="Clearer topic for visitors and search engines; it does not guarantee a higher position.", effort="Low",
                evidence=[f"Current H1: “{h1}”", f"Keyword: {ctx['keyword']}"], basis=AUDIT, element="h1",
                verify="Re-run this analysis: the H1 row shows 'good'.")


def _sub_headings(page_heads: list[dict], heading: str) -> list[str]:
    """The headings a competitor placed under one of its headings (its H3s under the H2)."""
    idx = next((i for i, h in enumerate(page_heads) if (h.get("text") or "").strip() == heading.strip()), None)
    if idx is None:
        return []
    lvl, out = page_heads[idx].get("level") or 2, []
    for h in page_heads[idx + 1:]:
        if (h.get("level") or 9) <= lvl:
            break
        out.append(h.get("text") or "")
    return out


def rec_gap(ctx: dict, gap: dict, i: int) -> dict:
    pages = {c["url"]: c for c in ctx["competitors"]}
    subs: list[str] = []
    for ex in gap.get("examples", []):
        brands = insight._brand_tokens(ex["url"])
        for s in _sub_headings(pages.get(ex["url"], {}).get("headings", []), ex["heading"]):
            s = tidy(s)
            if 4 <= len(s) <= 80 and not any(b in s.lower().replace(" ", "") for b in brands if len(b) >= 4) and s.lower() not in [x.lower() for x in subs]:
                subs.append(s)
    heading = tidy(gap["topic"])
    support = _supporting(ctx, set(gap.get("core_terms") or []))
    body = ("Expand what your page already says into this section:\n" + "\n".join(f"“{s}”" for s in support)) if support else \
        f"[CONFIRM: 2–3 sentences on how you handle {heading.lower()} for clients. Use “Write with AI” for a draft based on your page.]"
    outline = "\n".join(f"<h3>{s}</h3>" for s in subs[:5])
    content = f"<h2>{heading}</h2>\n<p>{body}</p>" + (f"\n{outline}" if outline else "")
    ev = [f"{e['domain']}: “{e['heading']}” ({e['url']})" for e in gap.get("examples", [])[:4]]
    return make(f"gap-{i}-{stem(gap['topic'])[:30]}", ctx, title=f"Add a section: {heading}", priority="medium" if gap["domain_count"] >= 3 else "low",
                issue=f"{gap['competitors_discuss']} Your page: {gap['my_page_covers'].rstrip('.').lower()}.",
                current=gap["my_page_covers"], improvement=gap["missing"], content=content, fmt="html",
                parts={"h2": heading, "h3": subs[:5], "paragraph": body}, notes=["H3 ideas are the sub-topics competitors list under this heading: keep only those you really offer."] if subs else [],
                where=gap["where_it_fits"], why=gap["why_it_matters"],
                benefit="Answers a question visitors comparing providers are likely to have; makes the page a more complete answer. Not a ranking guarantee.",
                effort="Medium", evidence=ev, evidence_urls=[e["url"] for e in gap.get("examples", [])[:4]], basis=COMPETITOR, element="section",
                verify="Re-run this analysis: the topic moves to 'covered'.")


def rec_services(ctx: dict) -> dict | None:
    mine = ctx["mine"]
    if _has_heading(mine, SERVICES_HEAD):
        return None
    me = _norm_path(ctx["url"]).rstrip("/") + "/"
    children = []
    for p in ctx.get("site_pages") or []:
        np = _norm_path(p["url"])
        if np.startswith(me) and np.rstrip("/") + "/" != me:
            name = _first_segment(p.get("title"), _stems(ctx["brand"])) or p.get("h1")
            if name:
                children.append({"name": tidy(name), "url": p["url"]})
    phrase = ctx["phrase"]
    h2 = f"What Our {phrase} Include" if re.search(r"services?$", phrase, re.I) else f"Our {phrase} Services"
    if children:
        items = "\n".join(f"<h3><a href=\"{c['url']}\">{c['name']}</a></h3>\n<p>[CONFIRM: one sentence on what {c['name'].lower()} covers.]</p>" for c in children[:6])
        note = "The sub-services are the pages that sit under this page on your website, so they are services you offer."
    else:
        own_h3 = [tidy(h) for h in _heads(mine, (3,))][:6]
        if own_h3:
            items = "\n".join(f"<h3>{h}</h3>" for h in own_h3)
            note = "The items are the H3 headings already on your page; group them under one services heading."
        else:
            items = "<ul>\n  <li>[CONFIRM: a service you provide]</li>\n  <li>[CONFIRM: another service you provide]</li>\n</ul>"
            note = "No sub-services could be verified from your website, so list only the ones you really provide."
    intro = intro_sentences(ctx, n=1, max_words=40)
    para = intro[0] if intro else f"[CONFIRM: one sentence introducing the {_short_topic(phrase).lower()} services you provide.]"
    return make("section-services", ctx, title="Add a section that lists the services on this page", priority="medium",
                issue="The page has no heading that lists or explains the individual services it offers.", current="Current headings: " + ("; ".join(_heads(mine)[:8]) or "none"),
                improvement=f"Add an H2 “{h2}” with one short sub-section per service you provide.", content=f"<h2>{h2}</h2>\n<p>{para}</p>\n{items}", fmt="html",
                parts={"h2": h2, "subsections": [c["name"] for c in children[:6]]}, notes=[note],
                where="After the introduction, before any process, FAQ or contact section.",
                why="Visitors looking for a provider want to see quickly what is included; a clear list also links to the detailed service pages.",
                benefit="Helps visitors find the service they need and strengthens links to related pages.", effort="Medium",
                evidence=[f"No services heading on {ctx['url']}"] + [f"Sub-page: {c['url']}" for c in children[:3]], basis=INTENT, element="section",
                verify="The page shows the new section and links to the sub-service pages.")


def rec_process(ctx: dict) -> dict | None:
    mine = ctx["mine"]
    if _has_heading(mine, PROCESS_HEAD):
        return None
    topic = _short_topic(service_name(ctx["phrase"]))
    h2 = f"How Our {topic} Process Works"
    support = [s for s in sentences(main_text(mine), 30000) if re.search(r"\b(steps?|process|we start|we begin|onboard(ing)?|kick-?off|first,|after that|once (you|we) (sign|approve|agree))\b", s, re.I)][:3]
    steps = "\n".join(f"  <li><strong>[CONFIRM: step {n} name]</strong>: [CONFIRM: what happens and what the client receives]</li>" for n in range(1, 5))
    body = ("Your page already describes parts of the process; organise them into steps:\n" + "\n".join(f"“{s}”" for s in support)) if support else \
        "[CONFIRM: one sentence on how working with you starts.]"
    return make("section-process", ctx, title="Explain how the service works, step by step", priority="low",
                issue="The page does not explain the process or what happens after a visitor gets in touch.", current="No process or 'how it works' heading.",
                improvement=f"Add an H2 “{h2}” with 3–5 numbered steps you really follow.", content=f"<h2>{h2}</h2>\n<p>{body}</p>\n<ol>\n{steps}\n</ol>", fmt="html",
                parts={"h2": h2}, where="After the services section and before the FAQ.",
                why="Explaining the steps reduces uncertainty for people deciding whether to contact you.",
                benefit="Helps visitors understand what to expect, which can support enquiries. No ranking effect is promised.", effort="Medium",
                evidence=[f"No heading on {ctx['url']} mentions a process, steps or approach"], basis=INTENT, element="section",
                verify="The page shows the process section with your real steps.",
                notes=["The steps are placeholders on purpose: only you know your real process."])


def rec_audience(ctx: dict) -> dict | None:
    mine = ctx["mine"]
    if AUDIENCE_RX.search(" ".join(_heads(mine, (1, 2, 3, 4))) + " " + mine.get("text", "")[:30000]):
        return None
    h2 = f"Who Our {_short_topic(service_name(ctx['phrase']))} Services Are For"
    return make("section-audience", ctx, title="Say who the service is for", priority="low",
                issue="The page does not say which businesses or situations the service suits.", current="No audience or industries section found in headings or text.",
                improvement=f"Add a short H2 “{h2}” naming the types of clients you really work with.",
                content=f"<h2>{h2}</h2>\n<p>[CONFIRM: one sentence on the businesses you usually help.]</p>\n<ul>\n  <li>[CONFIRM: client type or industry]</li>\n  <li>[CONFIRM: client type or industry]</li>\n</ul>",
                fmt="html", parts={"h2": h2}, where="After the introduction or after the services section.",
                why="Visitors decide faster when they recognise themselves in the description.", benefit="Makes the page more relevant to the right visitors.",
                effort="Low", evidence=[f"No audience wording found on {ctx['url']}"], basis=INTENT, element="section",
                verify="The section names real client types.", notes=["Fill in only client types you can stand behind."])


def rec_differentiators(ctx: dict) -> dict | None:
    mine = ctx["mine"]
    if _has_heading(mine, DIFF_HEAD):
        return None
    proof = []
    for label, rx in insight.TRUST_PATTERNS.items():
        s = next((x for x in sentences(main_text(mine), 30000) if rx.search(x)), None)
        if s:
            proof.append((label, s))
    h2 = f"Why Choose {ctx['brand']} for {_short_topic(service_name(ctx['phrase']))}"
    items = "\n".join(f"  <li>{s}</li>" for _, s in proof[:4]) or "  <li>[CONFIRM: a real, verifiable reason clients choose you]</li>\n  <li>[CONFIRM: another real reason]</li>"
    return make("section-why", ctx, title="Add a 'why choose us' section with real proof", priority="low",
                issue="The page has no section explaining what makes your service different.", current="No 'why choose us' or benefits heading.",
                improvement=f"Add an H2 “{h2}” with 3–4 points backed by facts that are already true.", content=f"<h2>{h2}</h2>\n<ul>\n{items}\n</ul>", fmt="html",
                parts={"h2": h2, "proof_found": [lbl for lbl, _ in proof]},
                notes=["Points are sentences already on your page that mention proof (" + ", ".join(lbl for lbl, _ in proof[:4]) + ")." if proof else
                       "No proof statements were found on the page; add only facts you can verify. Never add invented reviews or awards."],
                where="Before the FAQ or the final call to action.", why="People comparing providers look for reasons to choose one; proof builds trust.",
                benefit="Can make the page more persuasive to visitors. No ranking effect is promised.", effort="Medium",
                evidence=[f"Trust wording on the page: {', '.join(lbl for lbl, _ in proof) or 'none detected'}"], basis=INTENT, element="section",
                verify="The section lists only verifiable facts.")


def rec_faq(ctx: dict, competitor_questions: list[dict]) -> dict | None:
    mine = ctx["mine"]
    qs = []
    page_stems = _stems(main_text(mine)[:30000]) | _stems(" ".join(_heads(mine, (1, 2, 3, 4))))
    for q in competitor_questions[:10]:
        st = _stems(q["question"]) - insight.GENERIC_STEMS - {stem(w) for w in ("what", "how", "why", "when", "who", "which", "doe", "does", "can", "should")}
        # only questions about this page's topic, or whose words all appear on the page: 'What is direct mail?' does not belong on a social media page
        if insight.CTA_HEAD.match(q["question"]) or not (st & ctx["topic_stems"] or (st and st <= page_stems)):
            continue
        if len(qs) >= 6:
            break
        ans = next(iter(_supporting(ctx, st, 1)), None) if st else None
        qs.append({"question": q["question"], "answer": ans or "[CONFIRM: a 2–3 sentence answer based on how you really work.]",
                   "answer_source": "a sentence on your page" if ans else "needs your input", "asked_by": q["domain"]})
    if not qs:
        return None
    has_faq = bool(mine.get("visible_faq"))
    content = ("<h2>Frequently Asked Questions</h2>\n" if not has_faq else "") + "\n".join(f"<h3>{x['question']}</h3>\n<p>{x['answer']}</p>" for x in qs)
    return make("faq", ctx, title="Answer the questions customers ask" + (" in your FAQ" if has_faq else " in a short FAQ"), priority="low",
                issue=f"{len(qs)} question(s) that competing pages answer are not answered on your page.",
                current="Your page has an FAQ section, without these questions." if has_faq else "No FAQ section on the page.",
                improvement="Add these questions with short, factual answers" + (" to your existing FAQ." if has_faq else " in an FAQ section."),
                content=content, fmt="html", parts={"faqs": qs},
                notes=["Questions come from competitor pages; keep only those that apply to you. Answers marked CONFIRM need your input.",
                       "Add FAQPage markup only after the questions and answers are visible on the page."],
                where="In the existing FAQ section." if has_faq else "Near the end of the page, before the final call to action.",
                why="These are questions people ask before hiring a provider; answering them removes doubts.",
                benefit="Makes the page a more complete answer for visitors. Not a ranking guarantee.", effort="Medium",
                evidence=[f"{x['asked_by']}: “{x['question']}”" for x in qs], basis=COMPETITOR, element="faq",
                verify="Re-run this analysis: the questions are no longer listed.")


def rec_cta(ctx: dict) -> dict | None:
    mine = ctx["mine"]
    if mine.get("cta_count") is None or mine.get("cta_count", 0) > 0:
        return None
    contact = next((p["url"] for p in ctx.get("site_pages") or [] if CONTACT_URL.search(urlsplit(p["url"]).path)), None)
    href = contact or "[CONFIRM: your contact page URL]"
    text = f"<p>Want to discuss your {_short_topic(ctx['phrase']).lower()} needs? Get in touch with {ctx['brand']}.</p>\n<a class=\"button\" href=\"{href}\">Contact us</a>"
    return make("cta", ctx, title="Add a clear call to action", priority="medium", issue="No contact, quote or booking link was found on the page.",
                current="No call-to-action link detected.", improvement="Add a short invitation and a button linking to your contact page, near the top and after the main sections.",
                content=text, fmt="html", where="After the introduction and again at the end of the page.",
                why="Visitors who are ready to act need an obvious next step.", benefit="Makes it easier for interested visitors to contact you.",
                effort="Low", evidence=[f"No call-to-action anchor text on {ctx['url']}"] + ([f"Contact page: {contact}"] if contact else []), basis=AUDIT, element="section",
                verify="The page shows the button and it opens the contact page.")


def rec_internal_links(ctx: dict) -> dict | None:
    pages = ctx.get("site_pages")
    mine = ctx["mine"]
    if not pages:
        return None
    linked = {_norm_path(u) for u in mine.get("internal_link_urls") or []}
    me = _norm_path(ctx["url"])
    heads = _heads(mine, (2, 3))
    bw = _stems(ctx["brand"])
    scored = []
    for p in pages:
        np = _norm_path(p["url"])
        if np == me or np in linked or CONTACT_URL.search(urlsplit(p["url"]).path) or ARCHIVE_URL.search(p["url"]):
            continue
        name = _first_segment(p.get("title"), bw) or p.get("h1")
        if not name:
            continue
        st = _stems(name) - insight.GENERIC_STEMS - insight.MODIFIER_STEMS
        shared = st & ctx["topic_stems"]
        child = np.startswith(me.rstrip("/") + "/")
        parent = me.startswith(np.rstrip("/") + "/") and np.count("/") >= 1 and urlsplit(p["url"]).path not in ("", "/")
        if not (len(shared) >= 2 or (shared and len(st) <= 2) or child or parent):
            continue
        sec = max(heads, key=lambda h: len(_stems(h) & (st - ctx["topic_stems"])) * 2 + len(_stems(h) & st), default=None)
        sec = sec if sec and _stems(sec) & st else None
        scored.append((2 * child + parent + len(shared), {"url": p["url"], "anchor": tidy(name), "where": f"In the section “{sec}”" if sec else
                                                           "In the introduction or the services section", "reason": "a page under this one" if child else
                                                           "the parent page of this one" if parent else f"shares the topic ({', '.join(sorted(shared))})"}))
    best = [x for _, x in sorted(scored, key=lambda s: -s[0])][:5]
    if not best:
        return None
    content = "\n".join(f"- {b['where']}: link the words “{b['anchor']}” to {b['url']}" for b in best)
    return make("internal-links", ctx, title="Link to related pages on your website", priority="low",
                issue=f"{len(best)} related page(s) of your website are not linked from this page.",
                current=f"The page links to {len(linked)} internal URL(s).", improvement="Add the links below with descriptive anchor text, where the topic is mentioned.",
                content=content, fmt="links", parts={"links": best}, where="As described for each link.",
                why="Internal links help visitors reach related services and help search engines understand how your pages relate.",
                benefit="Better navigation between related services; spreads internal link value to them.", effort="Low",
                evidence=[f"{b['url']} ({b['reason']}) is not linked from {ctx['url']}" for b in best], evidence_urls=[b["url"] for b in best],
                basis=AUDIT, element="internal_link", verify="The links appear on the page after the next crawl.",
                notes=["Only URLs that exist in your latest crawl are suggested."])


# --------------------------------------------------------------------------------------------------- structured data
def _blocks(mine: dict) -> list[dict]:
    out = []
    for i, raw in enumerate(mine.get("jsonld_blocks") or []):
        try:
            doc = json.loads(raw)
        except ValueError:
            out.append({"index": i + 1, "valid": False, "raw": raw[:1500], "entities": []})
            continue
        graph = isinstance(doc, dict) and isinstance(doc.get("@graph"), list)
        items = doc["@graph"] if graph else (doc if isinstance(doc, list) else [doc])
        ents = [e for e in items if isinstance(e, dict)]
        out.append({"index": i + 1, "valid": True, "graph": graph, "raw": json.dumps(doc, indent=2, ensure_ascii=False)[:2500], "entities": ents})
    return out


def _types(e: dict) -> list[str]:
    t = e.get("@type")
    return [str(x).removeprefix("https://schema.org/").removeprefix("http://schema.org/") for x in (t if isinstance(t, list) else [t]) if x]


def schema_duplicates(mine: dict, dup_types: list[str]) -> dict:
    """Which duplicated entities are the same thing described twice (fix) and which are different, valid entities (keep)."""
    blocks = _blocks(mine)
    out = {"blocks": [{"index": b["index"], "types": sorted({t for e in b["entities"] for t in _types(e)}), "in_graph": b.get("graph", False), "json": b["raw"]}
                      for b in blocks], "entities": []}
    for t in dup_types:
        found = [(b, e) for b in blocks for e in b["entities"] if t in _types(e)]
        ident = lambda e: ((e.get("name") or "").strip().lower(), (str(e.get("url") or "").rstrip("/").lower()))  # noqa: E731
        same = len({ident(e) for _, e in found}) == 1 and found and any(ident(found[0][1]))
        keep = next(((b, e) for b, e in found if b.get("graph") or e.get("@id")), found[0] if found else None)
        if not found:
            out["entities"].append({"type": t, "verdict": "unknown", "explanation": "The raw JSON-LD blocks are not available (crawl copy); check the page source."})
            continue
        if not same:
            out["entities"].append({"type": t, "verdict": "different_entities", "explanation": f"The {t} items describe different things ({'; '.join(filter(None, (e.get('name') for _, e in found)))}); "
                                    "this is valid and needs no change."})
            continue
        kb, ke = keep
        extra = {}
        for _b, e in found:
            if e is ke:
                continue
            for k, v in e.items():
                if k not in ke and not k.startswith("@"):
                    extra[k] = v
        out["entities"].append({"type": t, "verdict": "duplicate", "keep_block": kb["index"], "remove_blocks": [b["index"] for b, e in found if e is not ke],
                                "name": ke.get("name"), "explanation": f"{len(found)} {t} items describe the same {t.lower()} (“{ke.get('name')}”). Keep the one in block {kb['index']}"
                                + (" (the connected @graph, which other items reference by @id)" if kb.get("graph") else "") + " and remove the separate one(s).",
                                "merge": extra})
    return out


def rec_schema_fix(ctx: dict, base: dict) -> dict | None:
    sch, mine = ctx["schema"], ctx["mine"]
    analysis = schema_duplicates(mine, sch.get("duplicates") or [])
    real = [e for e in analysis["entities"] if e["verdict"] == "duplicate"]
    other = [f.get("message", "") for f in sch.get("invalid", [])[:3]] + sch.get("conflicts", [])
    if not real and not other and not any(e["verdict"] == "unknown" for e in analysis["entities"]):
        return None
    lines = []
    for e in real:
        lines.append(f"{e['type']}: keep block {e['keep_block']}, remove block(s) {', '.join(map(str, e['remove_blocks']))}.")
        if e["merge"]:
            lines.append(f"Before removing, move these properties into the {e['type']} item you keep (they exist only in the removed block):\n"
                         + json.dumps(e["merge"], indent=2, ensure_ascii=False))
    lines += [f"Fix: {x}" for x in other] + [e["explanation"] for e in analysis["entities"] if e["verdict"] in ("unknown", "different_entities")]
    return make("schema-fix", ctx, title="Remove duplicated structured data" if real else "Fix problems in the existing structured data",
                priority="medium", issue="; ".join([f"{e['type']} is described more than once" for e in real] + other) or "Structured data needs checking.",
                current=f"{len(analysis['blocks'])} JSON-LD block(s) on the page: " + "; ".join(f"block {b['index']}: {', '.join(b['types']) or 'unreadable'}" for b in analysis["blocks"]),
                improvement="Keep one connected description of each entity; remove the duplicate blocks (usually added by a theme or a second plugin).",
                content="\n\n".join(lines), fmt="text", parts=analysis,
                notes=["Valid connected entities (for example Organization referenced by WebPage) are not duplicates and are kept.",
                       "In WordPress the separate block usually comes from the theme or a second SEO/schema plugin: disable its Organization/WebSite output there."],
                where="In the page <head> (theme or plugin settings that output JSON-LD).",
                why="Two different descriptions of the same business can confuse search engines about which one to use.",
                benefit="Cleaner, consistent structured data. It does not by itself change rankings.", effort="Medium",
                evidence=base.get("evidence", []) + [e["explanation"] for e in real], basis=AUDIT, element="schema",
                verify="Test the page in the Schema Markup Validator: each entity appears once.")


def _org_ref(mine: dict) -> tuple[dict, list[str]]:
    for b in _blocks(mine):
        for e in b["entities"]:
            if set(_types(e)) & {"Organization", "LocalBusiness", "ProfessionalService", "Corporation"}:
                if e.get("@id"):
                    return {"@id": e["@id"]}, []
                return {k: v for k, v in (("@type", _types(e)[0]), ("name", e.get("name")), ("url", e.get("url"))) if v}, []
    names = mine.get("schema_org_names") or []
    if names:
        return {"@type": "Organization", "name": names[0], "url": "[CONFIRM: your homepage URL]"}, ["provider url"]
    return {"@type": "Organization", "name": "[CONFIRM: business name]", "url": "[CONFIRM: your homepage URL]"}, ["provider name", "provider url"]


def _area_served(mine: dict) -> tuple[str | None, str | None]:
    """An explicit areaServed in the page's markup, else the address locality (which is only a hint, not an area served)."""
    locality = None
    for b in _blocks(mine):
        for e in b["entities"]:
            area = e.get("areaServed")
            if isinstance(area, str) and area.strip():
                return area.strip(), "areaServed"
            if isinstance(area, dict) and area.get("name"):
                return area["name"], "areaServed"
            addr = e.get("address")
            if isinstance(addr, dict) and addr.get("addressLocality") and not locality:
                locality = addr["addressLocality"]
    return locality, "address" if locality else None


def rec_schema_service(ctx: dict, base: dict) -> dict:
    mine = ctx["mine"]
    provider, confirm = _org_ref(mine)
    desc = (mine.get("meta_description") or "").strip() or (intro_sentences(ctx, 1, 40) or ["[CONFIRM: one-sentence description of the service]"])[0]
    area, area_kind = _area_served(mine)
    name = service_name(ctx["phrase"])
    data = {"@context": "https://schema.org", "@type": "Service", "name": name, "serviceType": name, "description": desc,
            "provider": provider, "url": ctx["url"]}
    notes = ["name / serviceType: from your page's " + ctx["phrase_source"].removeprefix("your page's "),
             "description: " + ("your meta description" if mine.get("meta_description") else "a sentence on your page"),
             "provider: " + ("your existing Organization markup (referenced by @id)" if "@id" in provider else "your Organization markup" if not confirm else "needs your input")]
    if area and area_kind == "areaServed":
        data["areaServed"] = area
        notes.append(f"areaServed: “{area}” from your existing markup.")
    elif ctx.get("city"):
        data["areaServed"] = f"[CONFIRM: {ctx['city']}]"
        notes.append(f"areaServed: your page names {ctx['city']}" + (f" and your address is in {area}" if area else "") + "; confirm the areas you serve before publishing.")
    elif area:
        data["areaServed"] = f"[CONFIRM: {area}]"
        notes.append(f"areaServed: your business address is in {area}; an address is not the same as the area you serve, so confirm it.")
    else:
        notes.append("areaServed: left out (no served area could be verified).")
    code = "<script type=\"application/ld+json\">\n" + json.dumps(data, indent=2, ensure_ascii=False) + "\n</script>"
    return make("schema-service", ctx, title="Add Service structured data", priority="low", issue="The page describes a service but has no Service markup.",
                current="Existing markup: " + (", ".join(ctx["schema"].get("existing") or []) or "none"),
                improvement="Add the JSON-LD below to this page only (not site-wide).", content=code, fmt="json-ld", parts={"jsonld": data}, notes=notes,
                where="In the page <head> or at the end of the page content (in WordPress: a custom HTML block or your schema plugin's Service type for this page).",
                why="Service markup describes what is offered, by whom and where, in a form search engines can read.",
                benefit="Clearer machine-readable description of the service. It does not produce a rich result by itself and does not guarantee rankings.",
                effort="Low", evidence=base.get("evidence", []), basis=AUDIT, element="schema",
                verify="Paste the page URL into the Schema Markup Validator: a Service item without errors.")


# --------------------------------------------------------------------------------------------------- assembly
def build(base: list[dict], ctx: dict) -> list[dict]:
    """Complete recommendations for the selected page: the detector findings in ``base`` plus page-audit opportunities."""
    if ctx["mine"] is None or not ctx["url"]:
        return [{**r, "priority_label": PRIORITY_LABEL.get(r["priority"], r["priority"]), "issue": r["evidence"][0] if r.get("evidence") else r["title"],
                 "current": "Not available: the page could not be analysed.", "improvement": r["change"], "suggested": None, "where": "Not available",
                 "benefit": "Not available", "effort": "Low", "basis": AUDIT, "evidence_urls": [r["page"]], "element": None} for r in base]
    by_id = {r["id"]: r for r in base}
    out: list[dict] = []
    t = rec_title(ctx, by_id.get("title-topic"))
    if t:
        out.append(t)
    m = rec_meta(ctx)
    if m:
        out.append(m)
    if "h1-missing" in by_id:
        out.append(rec_h1(ctx, True))
    elif "h1-topic" in by_id:
        out.append(rec_h1(ctx, False))
    gaps = ctx["content"].get("gaps") or []
    for i, g in enumerate(gaps[:6]):
        out.append(rec_gap(ctx, g, i))
    service_page = (ctx["mine"].get("page_type") in ("service", "transactional", "homepage")
                    and ctx["intent"].get("intent") in ("local", "commercial", "transactional", "unclear"))
    if service_page:
        for fn in (rec_services, rec_process, rec_audience, rec_differentiators):
            r = fn(ctx)
            if r:
                out.append(r)
    f = rec_faq(ctx, ctx["content"].get("questions") or [])
    if f:
        out.append(f)
    c = rec_cta(ctx)
    if c:
        out.append(c)
    il = rec_internal_links(ctx)
    if il:
        out.append(il)
    if "schema-fix" in by_id:
        s = rec_schema_fix(ctx, by_id["schema-fix"])
        if s:
            out.append(s)
    for r in base:
        if r["id"] == "schema-service":
            out.append(rec_schema_service(ctx, r))
        elif r["id"].startswith("schema-") and r["id"] != "schema-fix":
            out.append(_generic(ctx, r, element="schema", where="In the page <head> (your SEO or schema plugin)."))
        elif r["id"] in ("location", "intent-mismatch", "cannibalisation", "trust"):
            out.append(_generic(ctx, r))
    return sorted(out, key=lambda r: ORDER[r["priority"]])


def _generic(ctx: dict, r: dict, element: str | None = None, where: str | None = None) -> dict:
    """Findings that need a decision rather than text (cannibalisation, intent mismatch...): explained in the same format."""
    content, fmt, conf = r["change"], "text", None
    if r["id"] == "cannibalisation":
        other = next((o for o in (ctx["own"].get("ranking") or []) if o["url"].rstrip("/") != (ctx["url"] or "").rstrip("/")), None)
        if other:
            content = (f"Decide which page is the main page for “{ctx['keyword']}”.\nIf it is {ctx['url']}: on {other['url']} add a sentence such as "
                       f"“Read more about our <a href=\"{ctx['url']}\">{ctx['phrase']}</a>.” and keep that page focused on its own topic.\n"
                       f"If it is {other['url']}: run this analysis again with that page as the target.")
    elif r["id"] == "location" and ctx.get("city"):
        content = f"[CONFIRM: only if true] {ctx['brand']} provides {ctx['phrase'].lower()} for businesses in {ctx['city']}."
    elif r["id"] == "trust":
        content = "Add real, verifiable proof, for example:\n- [CONFIRM: a client result you may publish]\n- [CONFIRM: a certification or partner badge you hold]\n- [CONFIRM: a client testimonial with permission]"
    return make(r["id"], ctx, title=r["title"], priority=r["priority"], issue=r["evidence"][0] if r.get("evidence") else r["title"],
                current="; ".join(r.get("evidence", [])[:3]) or "Not available", improvement=r["change"], content=content, fmt=fmt,
                where=where or "See the suggested content.", why=r["why"], benefit="Removes a mismatch between the page and the search; no ranking guarantee.",
                effort="Medium", evidence=r.get("evidence", []), basis=AUDIT, verify=r["verify"], element=element, confirm=conf)


# --------------------------------------------------------------------------------------------------- AI drafting
AI_SYSTEM = (
    "You are an SEO copy editor inside the QRM SEO Platform. You write ready-to-publish page content for ONE page of the user's own website. "
    "Use only facts present in DATA (the page's own text, headings and links, and the competitor headings given as evidence). Never invent services, "
    "prices, numbers, years, locations, awards, certifications, client names, reviews or guarantees. When a fact is needed and DATA does not contain it, "
    "write [CONFIRM: what is needed] instead. Write natural, readable English for visitors; no keyword stuffing, no repeated phrases, no hype. "
    "Do not repeat sections the page already has. Mention a location only if DATA.target_page.location_verified is true. "
    "DATA.not_offered_on_page lists topics competitors cover that the page does not mention: never state or imply that the business offers them "
    "(not in the title, meta description, H1, intro or FAQ answers); in a section about such a topic, start with [CONFIRM: do you offer this?]. "
    "Process steps, client types, results and timeframes must come from the page text; otherwise write a [CONFIRM: ...] marker. "
    "Do not suggest schema types listed in DATA.existing_schema_types. Reply with JSON only."
)


def ai_data(result: dict) -> dict:
    """What the model may use: the saved snapshot of the target page, verified competitor evidence and the rule-based drafts."""
    snap = result.get("page_snapshot") or {}
    content = result.get("content") or {}
    return {"keyword": result.get("keyword"), "country": (result.get("query") or {}).get("country"), "language": (result.get("query") or {}).get("lang"),
            "search_intent": (result.get("intent") or {}).get("label"),
            "target_page": {k: snap.get(k) for k in ("url", "title", "meta_description", "h1", "headings", "brand", "topic_phrase", "location_verified", "text")},
            "competitor_evidence": {"basis": content.get("evidence_basis"), "limited": content.get("limited_evidence"),
                                    "gaps": [{"topic": g.get("topic"), "competitor_headings": [f"{e['domain']}: {e['heading']}" for e in g.get("examples", [])[:4]]}
                                             for g in (content.get("gaps") or [])[:6]],
                                    "questions": [q.get("question") for q in (content.get("questions") or [])[:8]]},
            "not_offered_on_page": [g.get("topic") for g in (content.get("gaps") or [])[:6] if g.get("topic")],
            "existing_schema_types": (result.get("schema") or {}).get("existing") or [],
            "internal_link_candidates": result.get("link_candidates") or [],
            "recommendations": [{"id": r["id"], "title": r["title"], "issue": r.get("issue"), "draft": (r.get("suggested") or {}).get("content", "")[:1500]}
                                for r in result.get("recommendations") or [] if r.get("suggested") and r.get("element") in ("h1", "intro", "section", "faq", "meta_description", "title")]}


def ai_prompt(result: dict) -> str:
    data = json.dumps(ai_data(result), ensure_ascii=False)
    if len(data) > 26_000:
        data = data[:26_000] + " ...[truncated]"
    return (
        "TASK: Improve the selected target page for the keyword. Return one JSON object with two keys.\n"
        "1. \"recommendations\": for each item in DATA.recommendations, an object {\"id\": same id, \"heading\": suggested heading or null, "
        "\"paragraphs\": [finished paragraphs, 1-3, each 40-90 words], \"subsections\": [{\"heading\", \"text\"}] (only for services, process or gap "
        "sections; only sub-topics supported by DATA), \"faqs\": [{\"question\", \"answer\"}] (only for the FAQ item; answers 2-3 sentences), "
        "\"title\": text or null (title item only, max 60 characters), \"meta_description\": text or null (meta item only, 120-155 characters)}.\n"
        "2. \"brief\": the page improvement plan: {\"title\", \"meta_description\", \"h1\", \"outline\": [{\"h2\", \"h3\": []}], \"intro\": paragraph, "
        "\"sections\": [{\"heading\", \"text\", \"basis\": \"page\" or \"competitors\"}] (missing sections only), \"faqs\": [{\"question\", \"answer\"}], "
        "\"internal_links\": [{\"url\" (ONLY from DATA.internal_link_candidates), \"anchor\", \"where\"}], \"schema\": [{\"type\", \"why\"}], "
        "\"priority_order\": [short steps, most important first]}.\n"
        "Rewrite the drafts into finished text; keep every [CONFIRM: ...] marker where a fact is missing.\n\n"
        f"DATA (JSON):\n{data}"
    )


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def clean_ai(parsed: dict, result: dict) -> dict:
    """Keep only what is grounded: known recommendation ids, existing internal URLs, headings the page does not already have.
    Numbers and names that the data does not contain are listed for review (never silently trusted)."""
    from ..optimization import optimizer

    snap = result.get("page_snapshot") or {}
    existing = {_norm(re.sub(r"^H\d:\s*", "", h)) for h in snap.get("headings") or []}
    allowed_urls = {c["url"].rstrip("/") for c in result.get("link_candidates") or []}
    already_linked = {_norm_path(u) for u in snap.get("internal_link_urls") or []}
    have_schema = {t.lower() for t in (result.get("schema") or {}).get("existing") or []}
    ids = {r["id"] for r in result.get("recommendations") or []}
    grounding = json.dumps(ai_data(result), ensure_ascii=False)
    dropped: list[str] = []

    def text_list(v) -> list[str]:
        return [str(x).strip() for x in (v if isinstance(v, list) else [v] if v else []) if str(x).strip()][:4]

    recs = {}
    for item in parsed.get("recommendations") or []:
        if not isinstance(item, dict) or item.get("id") not in ids:
            continue
        subs = [{"heading": str(s.get("heading") or "").strip(), "text": str(s.get("text") or "").strip()} for s in item.get("subsections") or [] if isinstance(s, dict)]
        faqs = [{"question": str(f.get("question") or "").strip(), "answer": str(f.get("answer") or "").strip()} for f in item.get("faqs") or [] if isinstance(f, dict)]
        recs[item["id"]] = {"heading": (str(item.get("heading")).strip() if item.get("heading") else None), "paragraphs": text_list(item.get("paragraphs")),
                            "subsections": [s for s in subs if s["heading"]][:6], "faqs": [f for f in faqs if f["question"] and f["answer"]][:8],
                            "title": (str(item.get("title")).strip()[:70] if item.get("title") else None),
                            "meta_description": (str(item.get("meta_description")).strip()[:170] if item.get("meta_description") else None)}
    b = parsed.get("brief") if isinstance(parsed.get("brief"), dict) else {}
    links = []
    for lk in b.get("internal_links") or []:
        u = str(lk.get("url") or "").rstrip("/") if isinstance(lk, dict) else ""
        if u and (_norm_path(u) in already_linked or ARCHIVE_URL.search(u)):
            dropped.append(f"Internal link to {lk.get('url')} (the page already links to it, or it is an archive page)")
        elif u in allowed_urls:
            links.append({"url": lk["url"], "anchor": str(lk.get("anchor") or "").strip(), "where": str(lk.get("where") or "").strip()})
        elif isinstance(lk, dict):
            dropped.append(f"Internal link to {lk.get('url')} (not a page found on your website)")
    sections = []
    for s in b.get("sections") or []:
        if not isinstance(s, dict) or not s.get("heading"):
            continue
        if _norm(s["heading"]) in existing:
            dropped.append(f"Section “{s['heading']}” (the page already has this heading)")
            continue
        sections.append({"heading": str(s["heading"]).strip(), "text": str(s.get("text") or "").strip(), "basis": s.get("basis") if s.get("basis") in ("page", "competitors") else "page"})
    schema_items = []
    for sc in b.get("schema") or []:
        if isinstance(sc, dict) and sc.get("type"):
            if str(sc["type"]).lower() in have_schema:
                dropped.append(f"Schema type {sc['type']} (already on the page)")
            else:
                schema_items.append({"type": str(sc["type"]), "why": str(sc.get("why") or "")})
    brief = {"title": _cut(b.get("title"), 70), "meta_description": _cut(b.get("meta_description"), 165),
             "h1": str(b.get("h1") or "").strip() or None,
             "outline": [{"h2": str(o.get("h2") or "").strip(), "h3": [str(x).strip() for x in (o.get("h3") or []) if str(x).strip()][:6]}
                         for o in b.get("outline") or [] if isinstance(o, dict) and o.get("h2")][:12],
             "intro": str(b.get("intro") or "").strip() or None, "sections": sections[:10],
             "faqs": [{"question": str(f.get("question") or "").strip(), "answer": str(f.get("answer") or "").strip()} for f in b.get("faqs") or []
                      if isinstance(f, dict) and f.get("question") and f.get("answer")][:8],
             "internal_links": links[:8], "schema": schema_items[:4],
             "priority_order": [str(x).strip() for x in b.get("priority_order") or [] if str(x).strip()][:10]}
    fields = _texts({"recs": recs, "brief": brief})  # one field per line: a field's first word is a sentence start, not a name
    plain = re.sub(r"\[CONFIRM:[^\]]*\]\s*", "\n", "\n".join(t for path, t in fields if not re.search(r"internal_links|priority_order|outline", path)))
    loc_ok = bool(snap.get("location_verified"))
    location_flags = [loc for loc in (result.get("keyword_parts") or {}).get("locations", []) if not loc_ok and loc.lower() in plain.lower()]
    return {"recommendations": recs, "brief": brief, "dropped": dropped,
            "numbers_to_verify": optimizer.unsupported_numbers(re.sub(r"(?m)^\s*\d+[.)]\s", "", plain), grounding),
            "names_to_verify": list(dict.fromkeys(n for line in plain.splitlines() for n in optimizer.unsupported_names(line, grounding)))[:15],
            "claims_to_verify": _service_claims(fields, result) + _filled_placeholders(recs, result) + _novel_sentences(fields, grounding),
            "location_flags": [f"Mentions {tidy(x)}, which your page does not mention: keep it only if you serve that area." for x in location_flags]}


def _filled_placeholders(recs: dict, result: dict) -> list[str]:
    """The rule-based draft asked for the user's input ([CONFIRM: ...]) but the AI version has no marker left: the AI may have made the facts up."""
    drafts = {r["id"]: r for r in result.get("recommendations") or []}
    out = []
    for rid, ai in recs.items():
        draft = ((drafts.get(rid) or {}).get("suggested") or {}).get("content") or ""
        if "[CONFIRM:" in draft and "[CONFIRM:" not in json.dumps(ai, ensure_ascii=False):
            out.append(f"“{drafts[rid]['title']}”: the draft needed your facts, but the AI text fills them in. Check every statement before using it.")
    return out


def _novel_sentences(fields: list[tuple[str, str]], grounding: str) -> list[str]:
    """AI sentences with several specific words that appear nowhere in the page data (likely invented details)."""
    have = _stems(grounding)
    out = []
    for path, text in fields:
        if not CLAIM_FIELDS.match(path) and not re.search(r"\.sections\[\d+\]\.text$|\.subsections\[\d+\]\.text$", path):
            continue
        for sent in re.split(r"(?<=[.!?])\s+", re.sub(r"\[CONFIRM:[^\]]*\]", " ", text)):
            st = _stems(sent) - insight.GENERIC_STEMS
            novel = sorted(st - have)
            if len(novel) >= 3 and len(novel) >= 0.3 * len(st):
                out.append(f"Check: “{sent.strip()[:160]}” (not found on your page: {', '.join(novel[:5])})")
    return list(dict.fromkeys(out))[:8]


def _cut(v, n: int) -> str | None:
    """Trim to n characters at a word boundary (never mid-word)."""
    t = str(v or "").strip()
    if len(t) > n:
        t = t[:n].rsplit(" ", 1)[0].rstrip(" ,;:–-")
    return t or None


def _texts(obj, path: str = "") -> list[tuple[str, str]]:
    """Every text value with its path, e.g. ('brief.intro', '...')."""
    if isinstance(obj, dict):
        return [x for k, v in obj.items() for x in _texts(v, f"{path}.{k}" if path else str(k))]
    if isinstance(obj, list):
        return [x for i, v in enumerate(obj) for x in _texts(v, f"{path}[{i}]")]
    return [(path, obj.strip())] if isinstance(obj, str) and obj.strip() else []


CLAIM_FIELDS = re.compile(r"^brief\.(title|meta_description|h1|intro|faqs\[\d+\]\.answer)$|^recs\.[^.]+\.(title|meta_description|paragraphs\[\d+\]|faqs\[\d+\]\.answer)$")
FIELD_LABEL = {"title": "title", "meta_description": "meta description", "h1": "H1", "intro": "introduction"}


def _service_claims(fields: list[tuple[str, str]], result: dict) -> list[str]:
    """Places where the AI text names a topic that competitors cover but the target page does not (a service the business may not offer)."""
    snap = result.get("page_snapshot") or {}
    page = _stems(" ".join([snap.get("text") or "", snap.get("title") or "", snap.get("h1") or ""] + list(snap.get("headings") or [])))
    out = []
    for g in (result.get("content") or {}).get("gaps") or []:
        words = set(g.get("core_terms") or []) - page - insight.GENERIC_STEMS
        if not words:
            continue
        for path, text in fields:
            if path.startswith("recs.gap-") or not CLAIM_FIELDS.match(path):
                continue
            if words <= _stems(text):
                where = FIELD_LABEL.get(path.split(".")[-1], "FAQ answer" if "faqs" in path else "suggested text")
                msg = f"The {where} mentions “{tidy(g['topic'])}”, which your page does not mention: keep it only if you really offer it."
                if msg not in out:
                    out.append(msg)
    return out[:10]


def snapshot(url: str | None, mine: dict | None, ctx: dict) -> dict | None:
    """The target page as analysed, saved with the report so AI drafting and later reviews use the same data."""
    if mine is None or not url:
        return None
    return {"url": url, "title": mine.get("title"), "meta_description": mine.get("meta_description"), "h1": mine.get("h1"),
            "headings": [f"H{h['level']}: {h['text']}" for h in mine.get("headings", [])[:60]], "text": (mine.get("text") or "")[:9000],
            "internal_link_urls": (mine.get("internal_link_urls") or [])[:300], "brand": ctx.get("brand"), "topic_phrase": ctx.get("phrase"),
            "location_verified": ctx.get("location_verified"), "jsonld_blocks": len(mine.get("jsonld_blocks") or [])}


def link_candidates(ctx: dict) -> list[dict]:
    if ctx.get("mine") is None or not ctx.get("site_pages"):
        return []
    me = _norm_path(ctx["url"])
    linked = {_norm_path(u) for u in ctx["mine"].get("internal_link_urls") or []}
    pages = [p for p in ctx["site_pages"] if _norm_path(p["url"]) not in (linked | {me}) and not ARCHIVE_URL.search(p["url"])]
    # pages about the same topic first, so the model sees relevant targets within the limit
    pages.sort(key=lambda p: -len(_stems(f"{p.get('title') or ''} {p.get('h1') or ''}") & ctx.get("topic_stems", set())))
    return [{"url": p["url"], "title": p.get("title")} for p in pages][:60]
