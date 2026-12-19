"""Evidence-based SEO scores per project: six separate measurements instead of one Site Health number.

A. Technical SEO Health      Site Health v2, unchanged (crawl-based technical issue types; see app/audit/site_health.py).
B. On-Page SEO Quality       per-page checks: titles, descriptions, headings, image alt text, internal links, target keyword in title/H1.
C. Content Quality           per-page depth, uniqueness, structure and real (non-placeholder) content, plus site-level service and
                             supporting-content coverage when a Business Profile / topic clusters exist.
D. Search Visibility         Search Console only: page-one share, CTR against typical CTR, pages with impressions, change on the
                             previous period. No Search Console data -> Not available (never 0).
E. Keyword & Intent Coverage business keywords (Stage 2 research, or Search Console queries) with a suitable page, the right page type
                             for the intent, ranking within the top 20 and no cannibalisation.
F. Overall SEO Readiness     weighted average of the available scores; Not available unless real search evidence (D or E) exists,
                             because technical and on-page checks alone cannot show that a site is SEO-optimised.

Rules: a check whose data is missing is "not applicable" - it lowers coverage and confidence, it never passes. Unverified data never
earns points. Google Trends never changes these scores (it is opportunity evidence for the strategy, not health). Read only.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import site_health
from ..integrations.gsc import expected_ctr
from ..keywords import strategy as kw
from ..models import GscRow, Page, Site
from ..optimization.opportunities import norm_url
from . import page_report, site_profile, site_scope
from .competitors import latest_crawl

NA = "Not available"
WEIGHTS = {"technical": 20, "on_page": 20, "content": 20, "visibility": 25, "keywords": 15}
LABELS = {"technical": "Technical SEO Health", "on_page": "On-Page SEO Quality", "content": "Content Quality", "visibility": "Search Visibility",
          "keywords": "Keyword & Intent Coverage", "overall": "Overall SEO Readiness"}
DEFAULT_CONTENT = re.compile(r"\b(hello world|sample page|lorem ipsum|uncategori[sz]ed|just another \w+ site|coming soon|under construction)\b", re.I)
ARCHIVE_PATH = re.compile(r"/(author|category|tag|page)/", re.I)
# per-page On-Page checks: id -> (label, weight)
ON_PAGE = {"title_present": ("Has a title", 3), "title_length": ("Title 30-65 characters", 1), "title_unique": ("Title not used by another page", 1),
           "meta_present": ("Has a meta description", 2), "meta_length": ("Meta description 70-160 characters", 1),
           "meta_unique": ("Meta description not used by another page", 1), "h1_single": ("Exactly one H1", 2),
           "headings": ("At least two content subheadings (H2/H3)", 1), "img_alt": ("Content images have alt text", 1),
           "inlinks": ("Linked from another page (not orphaned)", 1), "keyword_in_title": ("Target keyword in the title or H1", 2)}
CONTENT = {"depth": ("Enough text for the page type", 3), "unique": ("Text not duplicated on another page", 2),
           "structure": ("Text organised under subheadings", 1), "real_content": ("Real content (not a placeholder or archive page)", 3)}
MIN_WORDS = {"article": 600, "service": 400, "homepage": 300, "transactional": 300, "other": 300}


def _pct(x: float | None) -> float | None:
    return None if x is None else round(100 * x, 1)


def _confidence(coverage: float | None, pages: int, min_pages: int = 20) -> str:
    if coverage is None or coverage < 0.5 or pages < 5:
        return "low"
    return "high" if coverage >= 0.85 and pages >= min_pages else "medium"


def _score(name: str, value: float | None, *, explanation: str, coverage: float | None, confidence: str, issues: list[dict], improvements: list[str],
           reason: str | None = None, **extra) -> dict:
    return {"key": name, "label": LABELS[name], "score": None if value is None else round(value, 1), "explanation": explanation,
            "coverage": _pct(coverage), "confidence": confidence if value is not None else "none", "issues": issues[:6], "improvements": improvements[:5],
            "not_available_reason": reason if value is None else None, **extra}


def _content_heads(p: Page, tmpl: set[str]) -> list[str]:
    return [(h.get("text") or "").strip() for h in (p.data or {}).get("headings") or []
            if h.get("level") in (2, 3) and (h.get("text") or "").strip() and (h.get("text") or "").strip().lower() not in tmpl]


def _check_table(results: dict[str, dict[str, bool | None]], spec: dict, pages: dict[str, Page]) -> tuple[float | None, float, list[dict], dict[str, float]]:
    """Site score = mean of page scores (weighted share of applicable checks passed). Coverage = applicable checks / all checks."""
    page_scores, issues = {}, []
    applicable = total = 0
    fails: dict[str, list[str]] = defaultdict(list)
    for url, res in results.items():
        got = wsum = 0.0
        for cid, (_, w) in spec.items():
            total += 1
            v = res.get(cid)
            if v is None:
                continue
            applicable += 1
            wsum += w
            got += w * float(v)
            if v is not True and float(v) < 1:
                fails[cid].append(url)
        page_scores[url] = 100 * got / wsum if wsum else None
    vals = [v for v in page_scores.values() if v is not None]
    for cid, urls in sorted(fails.items(), key=lambda kv: -(len(kv[1]) * spec[kv[0]][1])):
        n_app = sum(1 for r in results.values() if r.get(cid) is not None)
        issues.append({"check": cid, "title": spec[cid][0], "failed": len(urls), "applicable": n_app, "examples": urls[:3]})
    return (sum(vals) / len(vals) if vals else None), (applicable / total if total else 0.0), issues, page_scores


# ============================================================================ A. technical
def technical(crawl) -> dict:
    s = site_health.summary(crawl) if crawl else None
    if not s or s.get("score") is None:
        return _score("technical", None, explanation=site_health.FORMULA_TEXT, coverage=None, confidence="none", issues=[], improvements=[],
                      reason="No completed crawl with a Site Health v2 score." if not s else (s.get("status_reason") or "Site Health is not available."))
    if s.get("legacy"):  # a crawl made before Site Health v2: its stored score, clearly labelled; inputs unknown
        return _score("technical", s["score"], explanation=f"{site_health.LEGACY_LABEL} from crawl #{crawl.id}. " + site_health.LEGACY_NOTE
                      + " Run a new crawl for a Site Health v2 score with its full breakdown.", coverage=None, confidence="low", issues=[],
                      improvements=["Run a new crawl to get Site Health v2 with coverage and deductions"], pages_checked=None, notices=[],
                      status="legacy", legacy=True)
    d = site_health.detail(crawl) or {}
    cur = d.get("current") or {}
    n = cur.get("scored_pages") or 0
    ded = cur.get("deductions") or []
    cov = (cur.get("coverage") or {}).get("percent")
    issues = [{"check": x["rule"], "title": x["title"], "failed": x["affected"], "applicable": n, "points": round(x["points"], 2), "severity": x["severity"]}
              for x in ded]
    notices = cur.get("notices") or []
    expl = (f"Site Health v2 = 100 − {round(cur.get('points_total') or 0, 1)} points over {n} checked page(s). Each technical issue type deducts at most "
            f"its weight (critical 20, high 8, medium 2, low 0.75) however many pages it affects, and notices never deduct "
            f"({len(notices)} notice type(s) here). It measures technical problems found by the crawler, not whether pages target keywords, "
            "have useful content or get search traffic.")
    return _score("technical", s["score"], explanation=expl, coverage=(cov or 0) / 100, confidence=_confidence((cov or 0) / 100, n),
                  issues=issues, improvements=[f"Fix “{x['title']}” on {x['affected'] or 'all'} page(s)" for x in ded[:5]],
                  pages_checked=n, notices=[{"title": x["title"], "affected": x["affected"]} for x in notices], status=s.get("status"))


# ============================================================================ B. on-page and C. content
def page_checks(db: Session, site: Site, crawl, pages: dict[str, Page], targets: dict[str, str]) -> tuple[dict, dict]:
    tmpl, timgs = page_report.template_headings(db, crawl), page_report.template_images(db, crawl)
    titles = Counter((p.title or "").strip().lower() for p in pages.values() if (p.title or "").strip())
    metas = Counter((p.meta_description or "").strip().lower() for p in pages.values() if (p.meta_description or "").strip())
    hashes = Counter(p.content_hash for p in pages.values() if p.content_hash)
    home = site_scope.path_prefix(site.url)
    on, ct = {}, {}
    for url, p in pages.items():
        heads = _content_heads(p, tmpl)
        h1s = sum(1 for h in (p.data or {}).get("headings") or [] if h.get("level") == 1 and (h.get("text") or "").strip())
        imgs = [i for i in (p.data or {}).get("images") or [] if i.get("src") and i.get("src") not in timgs]
        t, m = (p.title or "").strip(), (p.meta_description or "").strip()
        target = targets.get(url)
        tw = page_report._stems(target) if target else set()
        has = page_report._stems(f"{t} {p.h1 or ''}")
        kind = kw.page_kind(p.url, p.title, home)
        on[url] = {"title_present": bool(t), "title_length": (30 <= len(t) <= 65) if t else False, "title_unique": titles[t.lower()] == 1 if t else False,
                   "meta_present": bool(m), "meta_length": (70 <= len(m) <= 160) if m else False, "meta_unique": metas[m.lower()] == 1 if m else False,
                   "h1_single": h1s == 1, "headings": len(heads) >= 2, "img_alt": (all((i.get("alt") or "").strip() for i in imgs) if imgs else None),
                   "inlinks": (p.inlinks or 0) > 0 or kind == "homepage",
                   "keyword_in_title": (len(tw & has) / len(tw) >= 0.6) if tw else None}
        placeholder = bool(DEFAULT_CONTENT.search(f"{t} {p.h1 or ''}")) or bool(ARCHIVE_PATH.search(urlsplit(p.url).path or ""))
        need = MIN_WORDS.get(kind, 300)
        ct[url] = {"depth": min(1.0, (p.word_count or 0) / need), "unique": (hashes[p.content_hash] == 1) if p.content_hash else None,
                   "structure": len(heads) >= max(2, (p.word_count or 0) // 400), "real_content": not placeholder}
    return on, ct


def on_page(on: dict, pages: dict, targets: dict) -> dict:
    if not on:
        return _score("on_page", None, explanation="", coverage=None, confidence="none", issues=[], improvements=[],
                      reason="No crawled, indexable HTML page in this project.")
    val, cov, issues, ps = _check_table(on, ON_PAGE, pages)
    kw_cov = sum(1 for r in on.values() if r["keyword_in_title"] is not None) / len(on)
    expl = (f"Average of {len(on)} page score(s). Each page earns the weighted share of {len(ON_PAGE)} checks it passes; checks without data "
            f"(no content images, no target keyword) are left out, not counted as passed. Target keyword known for {round(100 * kw_cov)}% of pages.")
    return _score("on_page", val, explanation=expl, coverage=cov, confidence=_confidence(cov, len(on)) if kw_cov >= 0.3 else "low", issues=issues,
                  improvements=[f"{i['title']}: fix {i['failed']} of {i['applicable']} page(s)" for i in issues], page_scores=ps,
                  keyword_check_coverage=_pct(kw_cov))


def content(ct: dict, pages: dict, services: list[str], cls: list[dict], site_text: str) -> dict:
    if not ct:
        return _score("content", None, explanation="", coverage=None, confidence="none", issues=[], improvements=[],
                      reason="No crawled, indexable HTML page in this project.")
    val, cov, issues, ps = _check_table(ct, CONTENT, pages)
    parts, site_checks = [(val, 0.7)], []
    if services:
        text = page_report._stems(site_text)
        covered = [s for s in services if page_report._stems(s) and len(page_report._stems(s) & text) / len(page_report._stems(s)) >= 0.6]
        share = len(covered) / len(services)
        parts.append((100 * share, 0.15))
        site_checks.append({"check": "services", "title": "Verified services described on the site", "value": _pct(share),
                            "missing": [s for s in services if s not in covered][:5]})
        if share < 1:
            issues.append({"check": "services", "title": "Verified services not described on any page", "failed": len(services) - len(covered),
                           "applicable": len(services), "examples": [s for s in services if s not in covered][:3]})
    real = [c for c in cls if c.get("pillar_page")]
    if real:
        share = sum(1 for c in real if c["supporting_pages"] and not c["missing_content"]) / len(real)
        parts.append((100 * share, 0.15))
        site_checks.append({"check": "supporting", "title": "Topics with supporting content and no missing pages", "value": _pct(share)})
    total_w = sum(w for _, w in parts)
    score = sum(v * w for v, w in parts) / total_w if val is not None else None
    site_cov = (0.7 * cov + 0.15 * bool(services) + 0.15 * bool(real))
    missing = [x for x, ok in (("verified services (no Business Profile)", services), ("topic clusters (no keyword data)", real)) if not ok]
    expl = (f"Page checks on {len(ct)} page(s): text depth for the page type (articles 600, service pages 400, other pages 300 words), uniqueness, "
            "subheadings and real content (placeholder posts and archive pages fail)" + (". Site checks: " + ", ".join(c["title"].lower() for c in site_checks) if site_checks else "")
            + (f". Not measured: {', '.join(missing)}." if missing else "."))
    return _score("content", score, explanation=expl, coverage=site_cov, confidence=_confidence(site_cov, len(ct)), issues=issues,
                  improvements=[f"{i['title']}: {i['failed']} of {i['applicable']}" for i in issues], page_scores=ps, site_checks=site_checks)


# ============================================================================ D. visibility
def page_totals(db: Session, site_id: int, owns, lo, hi) -> dict | None:
    """Clicks and impressions from Search Console's page-level data for the project's own pages and the same dates (None when not synced).
    Page-level totals include clicks on queries Google does not report one by one, so they are higher than the query-level sum."""
    if lo is None:
        return None
    rows = db.execute(select(GscRow.page, GscRow.clicks, GscRow.impressions).where(GscRow.site_id == site_id, GscRow.dataset == "page",
                                                                                    GscRow.day.between(lo, hi))).all()
    rows = [r for r in rows if r[0] and owns(r[0])]
    if not rows:
        return None
    return {"clicks": round(sum(r[1] or 0 for r in rows)), "impressions": round(sum(r[2] or 0 for r in rows))}


def visibility(db: Session, site: Site, owns, n_indexable: int) -> dict:
    from .growth_plan import gsc_rows
    lo, hi, rows = gsc_rows(db, site.id)
    rows = [r for r in rows if r["page"] is None or owns(r["page"])]
    if not rows:
        why = ("Search Console is not set up for this project." if not site.gsc_property else
               "No Search Console data for this project's pages yet: sync Search Console.")
        return _score("visibility", None, explanation="Measured only from Google Search Console.", coverage=None, confidence="none", issues=[],
                      improvements=["Connect Search Console for this project and sync it"] if not site.gsc_property else ["Sync Search Console"], reason=why)
    _, _, prev = gsc_rows(db, site.id, end_offset=28)
    prev = [r for r in prev if r["page"] is None or owns(r["page"])]
    imps = sum(r["impressions"] for r in rows)
    clicks = sum(r["clicks"] for r in rows)
    pos_imps = [(r["position"], r["impressions"]) for r in rows if r["position"]]
    avg_pos = sum(p * i for p, i in pos_imps) / sum(i for _, i in pos_imps) if pos_imps else None
    top10 = sum(i for p, i in pos_imps if p <= 10) / imps if imps else 0.0
    exp_clicks = sum(expected_ctr(p) / 100 * i for p, i in pos_imps)
    ctr_ratio = min(1.0, clicks / exp_clicks) if exp_clicks else None
    with_imps = {norm_url(r["page"]) for r in rows if r["page"] and r["impressions"] > 0}
    page_cov = min(1.0, len(with_imps) / n_indexable) if n_indexable else None
    comps = [("Impressions on page one (positions 1-10)", top10, 35), ("Clicks compared with typical CTR for the positions", ctr_ratio, 20),
             ("Indexable pages that appear in Google", page_cov, 25)]
    trend = None
    if prev:
        p_clicks, p_imps = sum(r["clicks"] for r in prev), sum(r["impressions"] for r in prev)
        if p_imps:
            change = ((imps - p_imps) / p_imps + ((clicks - p_clicks) / p_clicks if p_clicks else 0)) / (2 if p_clicks else 1)
            trend = max(0.0, min(1.0, 0.5 + change))
    comps.append(("Change on the previous 28 days (0.5 = no change)", trend, 20))
    have = [(v, w) for _, v, w in comps if v is not None]
    score = 100 * sum(v * w for v, w in have) / sum(w for _, w in have)
    cov = sum(w for _, w in have) / 100
    issues = [{"check": label, "title": label, "value": _pct(v)} for label, v, _ in comps if v is not None and v < 0.5]
    page_level = page_totals(db, site.id, owns, lo, hi)
    metrics = {"period": f"{lo} to {hi}", "clicks": clicks, "impressions": imps, "ctr": round(100 * clicks / imps, 2) if imps else None,
               "average_position": round(avg_pos, 1) if avg_pos else None, "queries": len({r["query"] for r in rows}), "pages_with_impressions": len(with_imps),
               "level": "query", "query_level": {"clicks": clicks, "impressions": imps}, "page_level": page_level}
    pl = (f"Page-level totals for the same pages and dates: {page_level['clicks']} clicks, {page_level['impressions']} impressions. Page-level totals are "
          "higher because Google leaves rare and anonymised queries out of query-level data; the score uses the query-level figures because it needs "
          "each query's position." if page_level else "Page-level totals: Not available (no page-level Search Console data synced for these dates).")
    expl = (f"From Search Console query-level data, {metrics['period']}: {clicks} clicks, {imps} impressions, average position {metrics['average_position']} "
            f"(the queries Google reports). {pl} "
            "Score = weighted page-one share, CTR against typical CTR, share of indexable pages seen in Google and change on the previous period.")
    return _score("visibility", score, explanation=expl, coverage=cov, confidence="high" if imps >= 1000 and cov >= 0.95 else "medium" if imps >= 100 else "low",
                  issues=issues, improvements=[f"Improve: {i['title'].lower()} ({i['value']}%)" for i in issues], metrics=metrics,
                  components=[{"label": label, "value": _pct(v), "weight": w} for label, v, w in comps])


# ============================================================================ E. keywords
def keyword_basis(s2: dict, kws: list[dict]) -> dict:
    """Whether the keywords are independent evidence of what the business should rank for. Research seeded from the website's own page
    titles (no Business Profile) and never seen in Search Console is circular: those titles always "target" keywords made from them."""
    rep = s2.get("report") or {} if s2.get("available") else {}
    has_gsc = any(k.get("impressions") for k in kws)
    from_titles = bool(rep) and (rep.get("profile") or {}).get("source") != "Business Profile"
    placeholders = [x for x in rep.get("seeds") or [] if DEFAULT_CONTENT.search(str(x))]
    return {"from_titles": from_titles, "search_console": has_gsc, "placeholder_seeds": placeholders,
            "circular": from_titles and not has_gsc, "seeds": (rep.get("seeds") or [])[:10]}


def keyword_coverage(kws: list[dict], source: str, home_path: str, pages: dict[str, Page], places: tuple[str, ...] = (), basis: dict | None = None) -> dict:
    """Coverage per business TOPIC (keyword cluster), not per keyword: twenty variations of one phrase are one topic. A topic counts as
    covered only when its page really targets it (its main words in the title or H1) or Search Console shows that page ranking.
    Keywords made only from the website's own page titles are not evidence (see ``keyword_basis``): then the score is Not available."""
    from .trends_intel import GENERIC
    basis = basis or {}
    if basis.get("circular"):
        dflt = f" (including default website content: {', '.join(basis['placeholder_seeds'])})" if basis.get("placeholder_seeds") else ""
        return _score("keywords", None, explanation="", coverage=None, confidence="none", issues=[],
                      improvements=["Build the Business Profile with the services the business really offers", "Connect Search Console",
                                    "Then run Keyword Research again"],
                      reason=(f"Not enough independent evidence: {source} had no Business Profile and no Search Console data, so its keywords were made "
                              f"from this website's own page titles{dflt}. Checking whether those same titles target them would be circular."),
                      basis=basis)
    if basis.get("from_titles") and basis.get("search_console"):
        kws = [k for k in kws if k.get("impressions")]  # only keywords people really searched count when the seeds came from page titles
    biz = [k for k in kws if k["intent"] in kw.COMMERCIAL_CLASSES or k.get("service")]
    if not biz:
        return _score("keywords", None, explanation="", coverage=None, confidence="none", issues=[], improvements=["Run Keyword Research for this project"],
                      reason="No business keywords: run Keyword Research (or connect Search Console) for this project.")
    place_stems = set().union(*[page_report._stems(p) for p in places]) if places else set()
    topics: dict[str, list[dict]] = defaultdict(list)
    for k in biz:
        topics[k.get("cluster") or k["keyword"]].append(k)
    rows, measured = [], False
    for name, members in topics.items():
        head = max(members, key=lambda k: ((k.get("score") or 0) * 10 + (k.get("impressions") or 0), -len(k["keyword"])))
        mapped = Counter(k["page"] for k in members if k["page"] and k["decision"] != "create")
        page = mapped.most_common(1)[0][0] if mapped else None
        p = pages.get(norm_url(page)) if page else None
        words = page_report._stems(name) - GENERIC - place_stems or page_report._stems(head["keyword"]) - GENERIC
        targeted = bool(p and words and len(words & page_report._stems(f"{p.title or ''} {p.h1 or ''}")) / len(words) >= 0.6)
        pos = [k["position"] for k in members if k.get("position") and k["page"] and norm_url(k["page"]) == norm_url(page or "")]
        measured = measured or bool(pos)
        ranks = bool(pos) and min(pos) <= 20
        rows.append({"topic": name, "keyword": head["keyword"], "intent": head["intent"], "page": page, "targeted": targeted or ranks,
                     "fits": bool(p) and kw.fits(head["intent"], kw.page_kind(p.url, p.title, home_path)), "ranks": ranks if pos else None,
                     "competing": any(len(k.get("cannibalisation") or []) >= 2 for k in members), "keywords": len(members)})
    n = len(rows)
    covered = [r for r in rows if r["targeted"]]
    comps = [("Business topics with a page that targets them (title/H1 or ranking)", len(covered) / n, 45),
             ("Their page type suits the search intent", sum(r["fits"] for r in covered) / len(covered) if covered else 0.0, 25),
             ("Topics ranking in the top 20 (Search Console)", sum(bool(r["ranks"]) for r in rows) / n if measured else None, 20),
             ("Topics without competing pages", 1 - sum(r["competing"] for r in rows) / n, 10)]
    have = [(v, w) for _, v, w in comps if v is not None]
    score = 100 * sum(v * w for v, w in have) / sum(w for _, w in have)
    cov = sum(w for _, w in have) / 100
    missing = sorted([r for r in rows if not r["targeted"]], key=lambda r: -r["keywords"])
    issues = [{"check": label, "title": label, "value": _pct(v)} for label, v, _ in comps if v is not None and v < 0.6]
    stage2 = source.startswith("Stage 2")
    target_pages = {norm_url(r["page"]) for r in rows if r["page"]}
    narrow = len(target_pages) <= 1
    conf = "low" if n < 5 or not stage2 or narrow else "high" if measured and n >= 10 else "medium"
    expl = (f"{n} business topic(s) ({len(biz)} keywords) from {source}: {len(covered)} have a page that targets them"
            + (f", {sum(bool(r['ranks']) for r in rows)} rank in the top 20" if measured else "; ranking not measured (no Search Console positions)")
            + (". Few topics were researched, so this says little about the whole business." if n < 5 else
               f". Every researched topic points to {'one page' if target_pages else 'no page'}: the research does not cover the rest of the business."
               if narrow else "."))
    return _score("keywords", score, explanation=expl, coverage=cov, confidence=conf, issues=issues,
                  improvements=[f"Target “{r['keyword']}” on " + (f"{r['page']} (add it to the title and H1)" if r["page"] else "a new page") for r in missing[:5]],
                  business_keywords=len(biz), topics=rows[:40], unmapped=[r["keyword"] for r in missing[:10]],
                  components=[{"label": label, "value": _pct(v), "weight": w} for label, v, w in comps])


# ============================================================================ F. overall and build
def overall(scores: dict[str, dict]) -> dict:
    have = {k: s for k, s in scores.items() if s["score"] is not None}
    search = [k for k in ("visibility", "keywords") if k in have and not (k == "keywords" and have[k]["confidence"] == "low")]
    missing = [LABELS[k] for k in WEIGHTS if k not in have]
    if not search or not all(k in have for k in ("technical", "on_page", "content")):
        why = ("Not enough search evidence: Search Visibility is not available and Keyword & Intent Coverage is "
               + ("not available" if "keywords" not in have else "low-confidence") + ", so technical and on-page checks alone cannot show that the "
               "site is SEO-ready." if not search else "Not enough evidence: " + ", ".join(missing) + " not available.")
        return _score("overall", None, explanation="Weighted average of the available scores (technical 20, on-page 20, content 20, visibility 25, keywords 15).",
                      coverage=None, confidence="none", issues=[], improvements=[], reason=why, missing=missing)
    w = sum(WEIGHTS[k] for k in have)
    score = sum(have[k]["score"] * WEIGHTS[k] for k in have) / w
    confs = [have[k]["confidence"] for k in have]
    conf = "low" if "low" in confs or w < 100 else "medium" if "medium" in confs else "high"
    weakest = sorted(have.values(), key=lambda s: s["score"])[:2]
    return _score("overall", score, explanation=f"Weighted average of {len(have)} available score(s) covering {w}% of the evidence weights"
                  + (f"; missing: {', '.join(missing)}" if missing else "") + ".", coverage=w / 100, confidence=conf,
                  issues=[{"check": s["key"], "title": f"{s['label']} is {s['score']}", "value": s["score"]} for s in weakest],
                  improvements=[x for s in weakest for x in s["improvements"][:2]], missing=missing)


def build(db: Session, site: Site) -> dict:
    from . import growth_strategy
    from . import market as market_service
    from .growth_plan import gsc_rows
    owns = site_scope.matcher(db, site)
    crawl = latest_crawl(db, site.id)
    pages: dict[str, Page] = {}
    if crawl is not None:
        pages = {norm_url(p.url): p for p in db.scalars(select(Page).where(Page.crawl_id == crawl.id, Page.is_html.is_(True), Page.indexable.is_(True),
                                                                          Page.status_code == 200)) if owns(p.url)}
    prof = site_profile.current(db, site.id)
    secs = ((prof.profile if prof else None) or {}).get("sections") or {}
    services = [str(i.get("value")).strip() for s in ("services", "products") for i in secs.get(s) or []
                if isinstance(i, dict) and i.get("kind") == "fact" and str(i.get("value") or "").strip()]
    mkt = market_service.resolve(db, site, profile=prof.profile if prof else None)
    home = site_scope.path_prefix(site.url)
    titles = {p.url: p.title for p in pages.values()}
    s2 = growth_strategy.stage2(db, site)
    _, _, rows = gsc_rows(db, site.id)
    rows = [r for r in rows if r["page"] is None or owns(r["page"])]
    kws = growth_strategy.keywords(db, site, s2, rows, owns, tuple(mkt["places"]), titles, home)
    source = f"Stage 2 keyword research #{s2['job_id']}" if s2["available"] else "Search Console queries (no Stage 2 research)"
    cls = growth_strategy.clusters(kws, pages, titles, home, services, s2["available"]) if kws else []
    targets: dict[str, str] = {}
    for k in sorted(kws, key=lambda k: -((k.get("impressions") or 0) + (k.get("score") or 0))):
        if k["page"] and k["decision"] != "create":
            targets.setdefault(norm_url(k["page"]), k["keyword"])
    on, ct = page_checks(db, site, crawl, pages, targets) if crawl else ({}, {})
    site_text = " ".join(f"{p.title or ''} {p.h1 or ''} " + " ".join(_content_heads(p, set())) for p in pages.values())
    scores = {"technical": technical(crawl), "on_page": on_page(on, pages, targets), "content": content(ct, pages, services, cls, site_text),
              "visibility": visibility(db, site, owns, len(pages)),
              "keywords": keyword_coverage(kws, source, home, pages, tuple(mkt["places"]), keyword_basis(s2, kws))}
    scores["overall"] = overall(scores)
    worst = sorted(((u, (scores["on_page"].get("page_scores") or {}).get(u), (scores["content"].get("page_scores") or {}).get(u)) for u in pages),
                   key=lambda x: (x[1] or 0) + (x[2] or 0))[:8]
    return {"site_id": site.id, "crawl_id": crawl.id if crawl else None, "scope": site_scope.describe(db, site), "scores": scores,
            "pages": [{"url": pages[u].url, "on_page": round(a, 1) if a is not None else None, "content": round(b, 1) if b is not None else None,
                       "words": pages[u].word_count, "title": pages[u].title} for u, a, b in worst],
            "evidence": {"pages_scored": len(pages), "keyword_source": source if kws else None, "business_profile": bool(prof),
                         "verified_services": len(services), "search_console_rows": len(rows), "market": mkt["label"]},
            "note": ("Separate measurements: a technically healthy site is not automatically SEO-optimised. Missing data is shown as Not available "
                     "and never counted as a pass. Google Trends does not change these scores."),
            "method": {k: LABELS[k] for k in LABELS}, "_kws": kws, "_on": on, "_ct": ct}


def public(r: dict) -> dict:
    return {k: v for k, v in r.items() if not k.startswith("_")}


# ============================================================================ diagnosis (deterministic, then optional AI wording)
QUESTIONS = ("why_score", "technically_good", "seo_not_done", "missing_elements", "pages_to_fix", "keywords_to_target", "content_to_create",
             "fix_first", "evidence")
Q_LABELS = {"why_score": "Why is the Site Health score what it is?", "technically_good": "What is already technically good?",
            "seo_not_done": "What SEO work has not been done?", "missing_elements": "Which important SEO elements are missing?",
            "pages_to_fix": "Which pages need the most attention?", "keywords_to_target": "Which keywords should the website target?",
            "content_to_create": "What content should be created?", "fix_first": "What should be fixed first?",
            "evidence": "What evidence supports this?"}


def _ans(q: str, points: list[str], basis: str, verified: bool = True) -> dict:
    return {"question": q, "label": Q_LABELS[q], "points": [p for p in points if p][:8] or [NA], "basis": basis, "verified": verified}


def diagnosis(r: dict) -> list[dict]:
    s, ev = r["scores"], r["evidence"]
    t, on, ct, vis, kwc = s["technical"], s["on_page"], s["content"], s["visibility"], s["keywords"]
    crawl = f"crawl #{r['crawl_id']}" if r["crawl_id"] else "no crawl"
    out = []
    if t["score"] is not None:
        capped = [i for i in t["issues"] if i["failed"] and i["failed"] >= max(1, (t.get("pages_checked") or 1) // 2)]
        out.append(_ans("why_score", [t["explanation"]] + [f"“{i['title']}” affects {i['failed']} of {i['applicable']} page(s) but deducts only {i['points']} point(s)"
                                                          for i in capped[:3]], f"Site Health v2 record of {crawl}"))
    else:
        out.append(_ans("why_score", [t["not_available_reason"]], crawl))
    good = []
    if t["score"] is not None and not t.get("legacy"):
        if not any(i["severity"] in ("critical", "high") for i in t["issues"]):
            good.append("No critical or high-severity technical issue was found")
        good.append(f"{t['coverage']}% of discovered URLs could be checked")
    good += [f"{c[0]}: every applicable page passes" for cid, c in ON_PAGE.items()
             if on.get("issues") is not None and not any(i["check"] == cid for i in on["issues"]) and any(v.get(cid) is not None for v in r["_on"].values())]
    out.append(_ans("technically_good", good, crawl))
    not_done = [f"{i['title']}: {i['failed']} of {i['applicable']} page(s) fail" for i in (on.get("issues") or []) + (ct.get("issues") or [])
                if i.get("applicable") and i["failed"] / i["applicable"] >= 0.5]
    if kwc["score"] is None:
        not_done.append("No keyword targeting evidence: " + (kwc["not_available_reason"] or ""))
    out.append(_ans("seo_not_done", not_done, f"page checks of {crawl}"))
    missing = [f"{n['title']} on {n['affected']} page(s)" for n in t.get("notices") or []]
    if vis["score"] is None:
        missing.append("Search performance data: " + vis["not_available_reason"])
    if not ev["business_profile"]:
        missing.append("A Business Profile (verified services and audience): service coverage is not measured")
    out.append(_ans("missing_elements", missing, f"{crawl}, Search Console and Business Profile status"))
    out.append(_ans("pages_to_fix", [f"{p['url']}: on-page {p['on_page']}, content {p['content']}, {p['words']} words" for p in r["pages"][:5]],
                    "lowest page scores in this assessment"))
    kws = r["_kws"]
    biz = sorted([k for k in kws if k["intent"] in kw.COMMERCIAL_CLASSES or k.get("service")],
                 key=lambda k: -((k.get("score") or 0) * 10 + (k.get("impressions") or 0)))
    out.append(_ans("keywords_to_target", [f"“{k['keyword']}” ({k['intent_label']})" + (f" → {k['page']}" if k["page"] and k["decision"] != "create" else " → no suitable page yet")
                                           + (f", opportunity score {k['score']}" if k.get("score") is not None else "") for k in biz[:8]],
                    ev["keyword_source"] or "no keyword data", verified=bool(biz)))
    create = [k for k in biz if k["decision"] == "create" or not k["page"]]
    out.append(_ans("content_to_create", [f"A {k.get('new_page_type') or 'page'} for “{k['keyword']}”" for k in create[:5]],
                    ev["keyword_source"] or "no keyword data", verified=bool(create)))
    order = []
    for cid in ("real_content", "meta_present", "h1_single", "depth", "title_present", "keyword_in_title", "headings", "inlinks"):
        i = next((x for x in (on.get("issues") or []) + (ct.get("issues") or []) if x["check"] == cid), None)
        if i:
            order.append(f"{i['title']} ({i['failed']} page(s), e.g. {', '.join(i['examples'][:2])})")
    if vis["score"] is None:
        order.append("Connect and sync Search Console for this project to measure visibility")
    if kwc["score"] is None:
        order.append("Run Keyword Research to choose target keywords for each page")
    out.append(_ans("fix_first", order, "check weight × pages affected"))
    out.append(_ans("evidence", [f"Crawl: {ev['pages_scored']} indexable page(s) assessed ({crawl})",
                                 f"Keywords: {ev['keyword_source'] or NA}", f"Search Console rows (28 days): {ev['search_console_rows'] or NA}",
                                 f"Business Profile: {'yes' if ev['business_profile'] else NA}; verified services: {ev['verified_services']}",
                                 f"Market: {ev['market']}"], "data used by this assessment"))
    return out


def ai_facts(r: dict, diag: list[dict]) -> dict:
    sc = {k: {f: v.get(f) for f in ("label", "score", "explanation", "coverage", "confidence", "not_available_reason", "issues")} for k, v in r["scores"].items()}
    return {"scores": sc, "pages": r["pages"], "evidence": r["evidence"], "findings": {d["question"]: d["points"] for d in diag}}


async def ai_diagnosis(db: Session, user, site: Site, r: dict, provider: str | None = None, model: str | None = None) -> dict:
    """Plain-language answers written by the AI from the measured facts only. Answers with numbers that are not in the facts are dropped.
    Sent: scores, check results, page URLs/titles and keywords of this project. Nothing is saved or applied."""
    import json as _json

    from ..ai_providers import manager
    from ..ai_providers import runs as ai_runs
    from ..integrations import ai
    from ..keywords.insights import _numbers
    diag = diagnosis(r)
    facts = ai_facts(r, diag)
    facts_text = _json.dumps(facts, ensure_ascii=False, default=str)
    cfg = manager.resolve(db, user, "seo_diagnosis", provider, model)
    ai_runs.labelled(cfg, "seo_diagnosis")
    prompt = ("You are an SEO consultant explaining a measured SEO assessment to the site owner. Answer each question in at most two short "
              "sentences using ONLY the facts. Say 'Not available' when the facts do not answer it. Mark each answer verified=true only when it "
              "restates facts; verified=false when it is your interpretation. Do not invent numbers, rankings, traffic, competitors or services.\n"
              f"Questions: {_json.dumps(Q_LABELS)}\n"
              'Reply with one JSON object only: {"answers": [{"question": <key>, "answer": str, "verified": bool}]}\n'
              f"FACTS: {facts_text}")
    ai_runs.last_run.set(None)
    answer = await ai.complete(cfg, prompt, max_tokens=1800)
    run = ai_runs.last_run.get() or {}
    parsed = ai_runs.json_object(answer)
    ok = isinstance(parsed, dict) and isinstance(parsed.get("answers"), list)
    known, out, dropped = _numbers(facts_text), [], 0
    for a in parsed.get("answers") or [] if ok else []:
        txt = " ".join(str(a.get("answer") or "").split())[:500] if isinstance(a, dict) else ""
        if not isinstance(a, dict) or a.get("question") not in Q_LABELS or not txt or not (_numbers(txt) <= known):
            dropped += 1
            continue
        out.append({"question": a["question"], "label": Q_LABELS[a["question"]], "answer": txt, "verified": bool(a.get("verified"))})
    ai_runs.annotate(run.get("run_uid"), {"schema_valid": ok, "no_unsupported_claims": dropped == 0})
    if not ok:
        raise ValueError("The AI reply was not in the expected format; nothing was used.")
    return {"answers": out, "dropped": dropped, "provider": run.get("provider") or cfg.get("provider"), "model": run.get("model") or cfg.get("model"),
            "prompt_version": run.get("prompt_version") or ai_runs.prompt_version("seo_diagnosis"), "run_uid": run.get("run_uid"),
            "note": "AI wording of the measured facts. Answers marked as interpretation are not verified. Nothing is saved or applied."
                    + (f" {dropped} answer(s) were removed (numbers not in the facts, or badly formed)." if dropped else "")}
