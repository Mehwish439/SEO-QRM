"""SERP analysis: flexible target page, own-site exclusion, classification, intent, difficulty, features, topic gaps, schema rules,
fetch failures and persistence. The search provider and page fetches are faked: no live search or website is contacted."""
from __future__ import annotations

import pytest

from app.serp import analyzer, insight
from app.serp.analyzer import analyse, clean_results, fetch_problem

KW = "chicago ppc management"
OWN = "qrm.example"


def page(title, heads=(), text="", schema=(), cta=1, trust=(), wc=900, faq=False, breadcrumb=False):
    hs = [{"level": 1, "text": title}] + [{"level": lv, "text": t} for lv, t in heads]
    return {"status": 200, "title": title, "word_count": wc, "headings": hs, "text": text or " ".join(t for _, t in heads),
            "schema_types": list(schema), "schema_top_level": list(schema), "schema_findings": [], "schema_org_names": [],
            "cta_count": cta, "trust_signals": list(trust), "has_breadcrumb": breadcrumb, "visible_faq": faq, "address_found": False,
            "fetch": {"ok": True, "class": "ok", "message": "Fetched and analysed live."}}


PROCESS = [(2, "How Our Google Ads Management Process Works"), (2, "PPC Pricing and Management Fees")]
COMPETITORS = {
    "https://alpha-ppc.example/chicago-ppc-management/": page("Chicago PPC Management Agency | Alpha", PROCESS + [(2, "Google Ads Audit for Chicago Businesses")],
                                                             text="chicago ppc management google ads process pricing fees case studies", trust=["case studies or results"]),
    "https://beta-ads.example/ppc-management-chicago": page("PPC Management Chicago - Beta Ads", [(2, "Our Google Ads Management Process"), (2, "PPC Management Pricing & Fees"),
                                                                                              (2, "Why choose Beta Ads?")], text="chicago ppc management google ads"),
    "https://gamma.example/": page("Gamma Digital | Chicago PPC Management Company", [(2, "Google Ads Management Process Explained"), (2, "Landing Page Optimization Services")],
                                   text="chicago ppc management"),
}
RESULTS = [
    {"position": 1, "url": "https://clutch.co/agencies/ppc/chicago", "title": "Top 10 PPC Agencies in Chicago (2026) - Clutch", "snippet": "Find the best PPC companies in Chicago"},
    {"position": 2, "url": "https://alpha-ppc.example/chicago-ppc-management/", "title": "Chicago PPC Management Agency | Alpha", "snippet": "PPC management for Chicago businesses"},
    {"position": 3, "url": f"https://{OWN}/", "title": "Quality Resource Marketing | Chicago Digital Marketing", "snippet": "Chicago PPC management and SEO"},
    {"position": 4, "url": "https://beta-ads.example/ppc-management-chicago", "title": "PPC Management Chicago - Beta Ads", "snippet": "Get a free PPC audit in Chicago"},
    {"position": 5, "url": "https://blog.delta.example/blog/what-is-ppc-management", "title": "What Is PPC Management? A Guide", "snippet": "Learn how PPC management works"},
    {"position": 6, "url": "https://gamma.example/", "title": "Gamma Digital | Chicago PPC Management Company", "snippet": "Chicago PPC management company"},
    {"position": 7, "url": f"https://{OWN}/services/ppc-management/", "title": "PPC Management Services | QRM", "snippet": "Pay-per-click management in Chicago"},
    {"position": 8, "url": "https://recipes.example/pasta", "title": "Best Pasta Recipes", "snippet": "Easy pasta dinners"},
]


def run(target=None, mine=None, pages=None, results=RESULTS, keyword=KW, provider="searxng", raw=None, ok=True):
    pages = dict(COMPETITORS if pages is None else pages)
    return analyse(keyword, results, pages, [], target, site_domain=OWN, mine=mine, target_status={"source": "live"} if mine else None,
                   provider=provider, raw_features=raw or {}, search_ok=ok, collected_at="2026-12-11T12:00:00+00:00")


MY_HOME = page("Quality Resource Marketing | Chicago Digital Marketing", [(2, "Our Services"), (2, "Why Work With Us")], text="chicago marketing agency", cta=2)
MY_PPC = page("PPC Management Services | QRM", [(2, "Google Ads Management in Chicago"), (2, "Industries We Serve")],
              text="ppc management chicago google ads campaigns", cta=1, schema=["Service"], breadcrumb=True)


# ----------------------------------------------------------------------------- A, B: the selected page is respected
def test_a_homepage_selected_is_kept():
    out = run(f"https://{OWN}/", MY_HOME)
    assert out["target"]["url"] == f"https://{OWN}/" and out["target"]["analysed"] and out["target"]["page_type"] == "homepage"
    assert all(r["page"] == f"https://{OWN}/" for r in out["recommendations"])
    assert "Organization" in [s["type"] for s in out["schema"]["recommended"]]  # homepage without Organization markup
    assert "Service" not in [s["type"] for s in out["schema"]["recommended"]]  # Service is for service pages, not the homepage


def test_b_service_page_selected_even_though_homepage_ranks_higher():
    url = f"https://{OWN}/services/ppc-management/"
    out = run(url, MY_PPC)
    assert out["target"]["url"] == url and out["target"]["title"] == "PPC Management Services | QRM"
    assert out["own_pages"]["target_position"] == 7
    assert any("cannibalisation" in n for n in out["own_pages"]["notes"])  # two own pages in the results are explained
    assert all(r["page"] == url for r in out["recommendations"])


def test_target_not_analysed_is_never_replaced():
    out = run(f"https://{OWN}/missing-page/", None)
    assert out["target"]["url"] == f"https://{OWN}/missing-page/" and out["target"]["analysed"] is False
    assert [r["id"] for r in out["recommendations"]] == ["target-not-analysed"]
    assert out["content"]["gaps"] == [] and "No target page" in out["content"]["note"]


# ----------------------------------------------------------------------------- E, F: own site and result classes
def test_e_own_site_is_never_a_competitor():
    out = run(f"https://{OWN}/", MY_HOME)
    own = [r for r in out["results"] if r["category"] == "own"]
    assert {r["position"] for r in own} == {3, 7} and not any(r["included"] for r in own)
    assert [p["position"] for p in out["own_pages"]["ranking"]] == [3, 7]
    assert all(OWN not in g["competitors_discuss"] for g in out["content"]["gaps"])


def test_f_mixed_result_types_are_classified():
    out = run(f"https://{OWN}/", MY_HOME)
    cat = {r["position"]: r["category"] for r in out["results"]}
    assert cat[1] == "directory_listing" and cat[5] == "informational_article" and cat[8] == "irrelevant"
    assert cat[2] == cat[4] == cat[6] == "direct_competitor"
    included = {r["position"] for r in out["results"] if r["included"]}
    assert included == {2, 4, 6}  # only fetched competitor pages count; each exclusion carries a reason
    assert all(r["inclusion_reason"] for r in out["results"])


def test_intent_is_local_service_with_evidence():
    out = run(f"https://{OWN}/", MY_HOME)
    it = out["intent"]
    assert it["intent"] == "local" and it["label"] == "Local service" and 0 < it["confidence"] <= 1
    assert any(e["source"] == "keyword wording" and "chicago" in e["signal"] for e in it["evidence"])
    assert any(e["source"] == "result titles and snippets" for e in it["evidence"])


# ----------------------------------------------------------------------------- content gaps are topics, not words
def test_topic_gaps_replace_raw_word_gaps():
    out = run(f"https://{OWN}/", MY_HOME)
    topics = [g["topic"] for g in out["content"]["gaps"]]
    assert any("Process" in t for t in topics) and any("Pricing" in t or "Fees" in t for t in topics)
    for raw in ("Ads", "Google", "Paid", "Every", "Spend", "Team"):
        assert raw not in topics
    g = next(g for g in out["content"]["gaps"] if "Process" in g["topic"])
    assert g["domain_count"] == 3 and g["status"] == "missing"
    for key in ("competitors_discuss", "my_page_covers", "missing", "why_it_matters", "where_it_fits"):
        assert g[key]
    assert "Why choose" not in " ".join(topics)  # single-site, brand headings are not topics


def test_i_more_words_but_topics_already_covered():
    mine = page("Chicago PPC Management | QRM", [(2, "How Our Google Ads Management Process Works"), (2, "PPC Management Pricing and Fees"),
                                                (2, "Google Ads Audit"), (2, "Landing Page Optimization")], wc=400, cta=1, trust=["awards"])
    pages = {u: {**p, "word_count": 3000} for u, p in COMPETITORS.items()}
    out = run(f"https://{OWN}/services/ppc-management/", mine, pages=pages)
    assert out["content"]["gaps"] == []
    assert out["content"]["word_count"] == {"mine": 400, "competitor_median": 3000, "note": out["content"]["word_count"]["note"]}
    assert "not a ranking factor" in out["content"]["word_count"]["note"]
    assert not any("word" in r["title"].lower() for r in out["recommendations"])  # no word-count target is ever recommended


# ----------------------------------------------------------------------------- G: fetch failures
def test_g_competitor_fetch_failures_are_reported_not_empty():
    pages = dict(COMPETITORS)
    pages["https://beta-ads.example/ppc-management-chicago"] = {"status": 403, "error": "HTTP 403", "fetch": {"ok": False, "class": "access_denied", "message": "HTTP 403"}}
    pages["https://gamma.example/"] = {"status": None, "error": "timeout", "fetch": {"ok": False, "class": "timeout", "message": "timeout"}}
    out = run(f"https://{OWN}/", MY_HOME, pages=pages)
    failed = {f["position"]: f["class"] for f in out["data_quality"]["pages_failed"]}
    assert failed == {4: "access_denied", 6: "timeout"}
    beta = next(r for r in out["results"] if r["position"] == 4)
    assert beta["included"] is False and "not treated as an empty page" in beta["inclusion_reason"] and beta["word_count"] is None
    assert out["data_quality"]["included_in_competitor_metrics"] == 1


@pytest.mark.parametrize("status, error, html, cls", [
    (403, None, True, "access_denied"), (429, None, True, "rate_limited"), (418, None, True, "rate_limited"), (404, None, True, "not_found"),
    (503, None, True, "server_error"), (None, "timeout", False, "timeout"), (None, "invalid URL", False, "blocked_or_invalid"), (200, None, False, "not_html"),
])
def test_fetch_problem_classes(status, error, html, cls):
    assert fetch_problem(status, error, html)[0] == cls


# ----------------------------------------------------------------------------- H: SERP features, four states
def test_h_searxng_without_features_never_claims_absence():
    out = run(f"https://{OWN}/", MY_HOME, raw={"answers": False, "infoboxes": False, "suggestions": False})
    states = {f["feature"]: f["status"] for f in out["serp_features"]}
    assert states["Related searches (SearXNG suggestions)"] == "not_detected"
    assert states["Featured snippet"] == "not_supported" and states["People also ask"] == "not_supported" and states["Local pack (map)"] == "not_supported"
    assert "detected" not in states.values()
    failed = insight.features("searxng", None, False)
    assert {f["status"] for f in failed} == {"could_not_check"}


# ----------------------------------------------------------------------------- J: schema already present
def test_j_recommended_schema_already_exists():
    out = run(f"https://{OWN}/services/ppc-management/", MY_PPC)
    sch = out["schema"]
    assert "Service" in [p["type"] for p in sch["already_present"]] and "Service" not in [r["type"] for r in sch["recommended"]]
    assert "BreadcrumbList" in [r["type"] for r in sch["recommended"]]  # breadcrumb visible, not marked up
    assert "FAQPage" not in [r["type"] for r in sch["recommended"]]  # no visible FAQ
    assert "Article" not in [r["type"] for r in sch["recommended"]] and "Person" not in [r["type"] for r in sch["recommended"]]


def test_schema_duplicates_and_conflicts_are_detected():
    mine = {**MY_PPC, "schema_types": ["Service", "Article"], "schema_top_level": ["Service", "Service", "Article"], "schema_org_names": ["QRM", "Quality Resource"]}
    sch = run(f"https://{OWN}/services/ppc-management/", mine)["schema"]
    assert sch["duplicates"] == ["Service"] and len(sch["conflicts"]) == 2


# ----------------------------------------------------------------------------- K: unclear intent
def test_k_unclear_intent():
    results = [{"position": 1, "url": "https://planet.example/mercury", "title": "Mercury", "snippet": "The smallest planet"},
               {"position": 2, "url": "https://cars.example/", "title": "Mercury", "snippet": "Car brand"}]
    out = analyse("mercury", results, {}, [], None, provider="searxng", raw_features={}, collected_at="2026-12-11T12:00:00+00:00")
    assert out["intent"]["intent"] == "unclear" and out["intent"]["label"] == "Unclear" and out["intent"]["explanation"]


# ----------------------------------------------------------------------------- difficulty
def test_difficulty_is_explained_and_labelled():
    out = run(f"https://{OWN}/", MY_HOME)
    d = out["difficulty"]
    assert d["label"] == "QRM's estimated difficulty" and d["status"] == "estimated" and 0 <= d["score"] <= 100
    assert {f["id"] for f in d["factors"]} >= {"relevance", "service_pages", "domain_concentration", "authority_indicators", "local_competition"}
    assert all(f["evidence"] and f["explanation"] for f in d["factors"]) and "backlink" in d["method"].lower()


def test_difficulty_insufficient_data():
    out = run(None, None, results=RESULTS[:3], pages={})
    assert out["difficulty"]["score"] is None and out["difficulty"]["status"] == "insufficient_data" and out["difficulty"]["level"] == "Not available"


# ----------------------------------------------------------------------------- recommendations
def test_recommendations_are_complete_and_grounded():
    out = run(f"https://{OWN}/", MY_HOME)
    assert out["recommendations"]
    for r in out["recommendations"]:
        assert {"title", "page", "evidence", "why", "change", "priority", "verify", "source", "label"} <= set(r)
        assert r["evidence"] and r["priority"] in ("critical", "high", "medium", "low") and "Suggestion" in r["label"]


def test_dedupe_and_redirect_variants():
    res, dup = clean_results([{"url": "https://www.a.example/x/?utm_source=n"}, {"url": "http://a.example/x"}, {"url": "ftp://a.example/"},
                              {"url": "https://b.example/"}], 10)
    assert [r["url"] for r in res] == ["https://www.a.example/x/?utm_source=n", "https://b.example/"] and dup == 1
    assert [r["position"] for r in res] == [1, 2]


def test_canonical_duplicates_count_once():
    pages = dict(COMPETITORS)
    pages["https://gamma.example/"] = {**pages["https://gamma.example/"], "canonical": "https://alpha-ppc.example/chicago-ppc-management/"}
    pages["https://alpha-ppc.example/chicago-ppc-management/"] = {**pages["https://alpha-ppc.example/chicago-ppc-management/"],
                                                                  "canonical": "https://alpha-ppc.example/chicago-ppc-management/"}
    out = run(f"https://{OWN}/", MY_HOME, pages=pages)
    gamma = next(r for r in out["results"] if r["position"] == 6)
    assert gamma["included"] is False and "canonical" in gamma["inclusion_reason"]



# ----------------------------------------------------------------------------- accuracy fixes found in the live validation (docs/SERP_ACCURACY_VALIDATION.md)
@pytest.mark.parametrize("title,is_list", [
    ("Top Web Design Companies in Chicago - Dec 2026", True),
    ("15 Chicago SEO and SEM Agencies to Know | Built In", True),
    ("Best PPC Agencies: Top 11 Digital Marketing Partners", True),
    ("15 Best Chicago, IL Pay-Per-Click (PPC) Agencies", True),
    ("Seo Services in Chicago | Quality Resource Marketing", False),  # one business's service page, not a list
    ("Social Media Agency Chicago | Facebook Ads Agency | Harp | Top 20 in Chicago Area", False),  # a boast, not a ranked list
    ("How to find your next PPC agency: 12 top tips - Search Engine Land", False),  # a tips article, not a list of businesses
])
def test_ranked_list_titles(title, is_list):
    assert (insight.page_type("https://x.example/some-page/", title)[0] == "directory") is is_list


def test_plugin_article_markup_on_a_business_page_is_not_an_article():
    url = "https://llt.example/chicago-web-design-and-development/"
    title = "Chicago Web Design & Development - LLT Group"
    assert insight.page_type(url, title, {"schema_types": ["Article", "WebPage"], "cta_count": 4})[0] != "article"
    assert insight.page_type(url, title, {"schema_types": ["Article"], "cta_count": 0})[0] == "article"
    assert insight.page_type(url, title, {"schema_types": ["BlogPosting"], "cta_count": 4})[0] == "article"
    # Yoast-style Article markup on a URL that names the service stays a service page
    assert insight.page_type("https://s.example/service/chicago-ppc-agency/", "Chicago PPC", {"schema_types": ["Article"], "cta_count": 0})[0] == "service"


def test_editorial_guide_on_a_directory_domain_is_an_article():
    assert insight.page_type("https://clutch.co/resources/how-to-choose-a-ppc-agency", "How to Choose a PPC Agency")[0] == "article"
    assert insight.page_type("https://clutch.co/agencies/ppc/chicago", "Top PPC Agencies in Chicago")[0] == "directory"
    assert insight.page_type("https://www.designrush.com/agency/paid-media-pay-per-click/hiring-guide", "Hiring Guide: How to Choose a PPC Agency")[0] == "article"
    assert insight.page_type("https://www.yelp.com/search?find_desc=Web+Design", "TOP 10 BEST Web Design in Chicago, IL - (2026 Guide)")[0] == "directory"
    # a ranked list published under /articles/ is still a list
    assert insight.page_type("https://www.builtinchicago.org/articles/chicago-seo-agency-sem", "15 Chicago SEO and SEM Agencies to Know")[0] == "directory"


@pytest.mark.parametrize("text,ok", [
    ("How much do local SEO services cost?", True),
    ("Do you require long-term contracts for SEO?", True),
    ("Ready to grow your business with PPC?", False),      # call to action
    ("Not sure where your store stands?", False),          # call to action
    ("What Makes Our PPC Services Stand Out?", False),     # self-promotion
    ("Why Choose a Google Premier Partner?", False),       # self-promotion
    ("How We Measure ROAS and True Campaign Performance", False),  # statement, no question mark
    ("Why SEO Still Matters for Small Businesses", False),          # blog title, no question mark
    ("Where is your Chicago office?", False),              # about the competitor's business, not the searcher's problem
    ("“What are your contract terms and exit process?”", True),  # quoted question
])
def test_real_questions(text, ok):
    assert insight.real_question(text) is ok


@pytest.mark.parametrize("keyword,text,missing", [
    ("chicago ppc management", "Data Driven Chicago PPC Agency", []),          # provider nouns are not the service
    ("web design company chicago", "Website Design & Development Services in Chicago", []),  # "website" names "web"
    ("chicago ppc management", "Pay Per Click Management in Chicago", []),     # spelled-out synonym
    ("chicago ppc management", "Digital Marketing Agency in Chicago", ["ppc"]),
])
def test_title_and_h1_topic_words(keyword, text, missing):
    assert insight.missing_topic_words(insight.keyword_parts(keyword), text) == missing


def test_synonyms_and_other_services_are_not_gaps():
    parts = insight.keyword_parts(KW)
    assert {"pay", "click"} <= set(parts["synonym_stems"])
    pages = {
        "https://a.example/ppc/": page("Chicago PPC Management | A", [(2, "Pay Per Click Management Experts"), (2, "Search Engine Optimization Services"),
                                                                       (2, "Bing Ads Campaign Setup")]),
        "https://b.example/ppc/": page("PPC Management Chicago | B", [(2, "Pay-Per-Click Management Done Right"), (2, "Search Engine Optimization for Chicago"),
                                                                       (2, "Microsoft Bing Ads Campaigns")]),
    }
    rows = [{"url": u, "_page": pg, "included": True} for u, pg in pages.items()]
    mine = page("Chicago PPC Management", [(2, "Google Ads")], text="chicago ppc management google ads")
    out = insight.content_comparison(rows, mine, parts, {"intent": "local"}, "https://qrm.example/ppc/")
    topics = [g["topic"].lower() for g in out["gaps"]]
    assert not any("pay per click" in t or "pay-per-click" in t or "search engine optimization" in t for t in topics), topics
    assert any("bing" in t for t in topics)
    assert [o["service"] for o in out["other_services"]] == ["SEO"]
    assert not any("search engine optimization" in c["topic"].lower() for c in out["covered_topics"])


def test_statistic_counters_and_blog_widgets_are_not_topics():
    parts = insight.keyword_parts(KW)
    pages = {
        "https://a.example/ppc/": page("Chicago PPC Management | A", [(2, "80% Organic Traffic Growth"), (2, "Social Media & Advertising Insights")]),
        "https://b.example/ppc/": page("PPC Management Chicago | B", [(2, "80% Organic Traffic"), (2, "Social Media & Advertising Insights")]),
    }
    clusters = insight.topic_clusters([{"url": u, "_page": pg} for u, pg in pages.items()], parts)
    assert clusters == []


def test_summary_boxes_are_not_topics_and_list_numbers_are_dropped():
    parts = insight.keyword_parts("how to choose a ppc agency")
    pages = {"https://a.example/blog/x/": page("How to choose a PPC agency", [(2, "Key Takeaways"), (2, "2. Account Access and Data Ownership")]),
             "https://b.example/blog/y/": page("Choosing a PPC agency", [(2, "Key Takeaways"), (2, "Step 4: Account Access and Ownership")])}
    clusters = insight.topic_clusters([{"url": u, "_page": pg} for u, pg in pages.items()], parts)
    assert [c["topic"] for c in clusters] == ["Account Access and Ownership"]


def test_trust_signals_include_review_badges_and_years_of_experience():
    assert insight.TRUST_PATTERNS["testimonials or reviews"].search("Source: Clutch Reviews")
    assert insight.TRUST_PATTERNS["experience or track record"].search("0 + Years of Designing Websites")


def test_intent_confidence_is_never_certain():
    parts = insight.keyword_parts("local seo services")
    rows = [{"url": f"https://s{i}.example/local-seo/", "title": "Local SEO Services", "page_type": "service", "category": "direct_competitor"} for i in range(7)]
    res = insight.intent("local seo services", rows, parts)
    assert res["confidence"] is not None and res["confidence"] <= 0.9


def test_missing_h1_is_reported_as_missing():
    parts = insight.keyword_parts("how to choose a ppc agency")
    mine = {**page("How to Choose the Right PPC Management Agency"), "h1": None, "title": "How to Choose the Right PPC Management Agency"}
    recs = insight.recommendations("https://qrm.example/blog/x/", mine, {}, parts, {"intent": "informational"}, {"aspects": [], "gaps": []},
                                   {"available": False}, {}, "now")
    assert [r["id"] for r in recs] == ["h1-missing"]



def test_heading_text_keeps_line_breaks_as_spaces():
    from app.crawler.parser import parse_html
    p = parse_html(b"<html><body><h2>Real businesses<br>Real results</h2><h2>Pay<span>Per</span>Click</h2></body></html>", "https://x.example/")
    assert [h["text"] for h in p.headings] == ["Real businesses Real results", "PayPerClick"]


def test_same_service_under_another_name_is_not_another_service():
    parts = insight.keyword_parts("facebook ads agency chicago")
    pages = {"https://a.example/fb/": page("Facebook Ads Agency Chicago | A", [(2, "Social Media Marketing Management Plans")]),
             "https://b.example/fb/": page("Facebook Ads Chicago | B", [(2, "Social Media Marketing That Converts")])}
    clusters = insight.topic_clusters([{"url": u, "_page": pg} for u, pg in pages.items()], parts)
    assert all(c["other_service"] is None for c in clusters)
    parts = insight.keyword_parts(KW)
    clusters = insight.topic_clusters([{"url": u, "_page": pg} for u, pg in pages.items()], parts)
    assert [c["other_service"] for c in clusters] == ["Social media"]

# ----------------------------------------------------------------------------- API: C, D, persistence, page list, Growth Plan
@pytest.fixture
def fake_search(monkeypatch, crawled):
    base = crawled["base"]
    own = [{"position": 1, "url": f"{base}/about", "title": "About", "snippet": ""}]
    calls = []

    async def search(settings, keyword, country="us", lang="en", num=10):
        calls.append(keyword)
        return {"provider": "searxng", "results": own + RESULTS[:2], "features": [], "raw_features": {}, "collected_at": "2026-12-11T12:00:00+00:00",
                "query": {"keyword": keyword, "country": country, "lang": lang}, "duplicates_removed": 0, "notes": [], "note": "n"}

    async def fetch(urls, limit=10):
        out = {}
        for u in urls:
            out[u] = COMPETITORS.get(u) or ({**MY_HOME, "title": "Fixture page"} if u.startswith(base) else
                                           {"status": 403, "error": "HTTP 403", "fetch": {"ok": False, "class": "access_denied", "message": "HTTP 403"}})
        return out

    monkeypatch.setattr(analyzer, "search", search)
    monkeypatch.setattr(analyzer, "fetch_pages", fetch)
    return calls


def test_c_manual_url_is_validated_against_the_site(client, auth, crawled, fake_search):
    site_id, base = crawled["site"]["id"], crawled["base"]
    bad = client.post("/api/serp/analyze", headers=auth, json={"keyword": KW, "site_id": site_id, "target_url": "https://other.example/page"})
    assert bad.status_code == 422 and "must be on the selected website" in bad.json()["detail"]
    ok = client.post("/api/serp/analyze", headers=auth, json={"keyword": KW, "site_id": site_id, "target_url": f"{base}/not-crawled-yet"})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["target"]["url"] == f"{base}/not-crawled-yet" and body["target"]["source"] == "live" and body["report_id"]
    assert next(r for r in body["results"] if r["url"] == f"{base}/about")["category"] == "own"


def test_d_different_target_page_per_keyword_is_saved(client, auth, crawled, fake_search):
    site_id, base = crawled["site"]["id"], crawled["base"]
    a = client.post("/api/serp/analyze", headers=auth, json={"keyword": "kw one", "site_id": site_id, "target_url": f"{base}/"}).json()
    b = client.post("/api/serp/analyze", headers=auth, json={"keyword": "kw two", "site_id": site_id, "target_url": f"{base}/about"}).json()
    reports = client.get(f"/api/serp/reports?site_id={site_id}", headers=auth).json()
    by_kw = {r["keyword"]: r for r in reports}
    assert by_kw["kw one"]["target_url"] == f"{base}/" and by_kw["kw two"]["target_url"] == f"{base}/about"
    assert by_kw["kw one"]["collected_at"].startswith("2026-12-11T12:00")
    saved = client.get(f"/api/serp/reports/{b['report_id']}", headers=auth).json()
    assert saved["target"]["url"] == f"{base}/about" and saved["query"]["keyword"] == "kw two"
    other = client.post("/api/auth/register", json={"email": "serp-other@example.com", "password": "correct horse battery"}).json()
    assert client.get(f"/api/serp/reports/{a['report_id']}", headers={"Authorization": f"Bearer {other['access_token']}"}).status_code == 404


def test_page_list_from_crawl_is_searchable(client, auth, crawled):
    site_id = crawled["site"]["id"]
    allp = client.get(f"/api/serp/pages?site_id={site_id}", headers=auth).json()
    assert allp["source"] == "crawl" and allp["total"] > 1 and all("url" in p and "title" in p for p in allp["pages"])
    some = client.get(f"/api/serp/pages?site_id={site_id}&q=about", headers=auth).json()
    assert some["pages"] and all("about" in (p["url"] + (p["title"] or "")).lower() for p in some["pages"])


def test_suggestions_become_growth_plan_actions(client, auth, crawled, fake_search):
    site_id, base = crawled["site"]["id"], crawled["base"]
    rep = client.post("/api/serp/analyze", headers=auth, json={"keyword": KW, "site_id": site_id, "target_url": f"{base}/"}).json()
    ids = [r["id"] for r in rep["recommendations"]][:2]
    assert ids
    r = client.post(f"/api/serp/reports/{rep['report_id']}/actions", headers=auth, json={"ids": ids})
    assert r.status_code == 200 and r.json()["created"] == len(ids) and "Nothing was changed" in r.json()["message"]
    recs = client.get(f"/api/sites/{site_id}/recommendations?source=serp", headers=auth)
    assert recs.status_code == 200
    assert client.post(f"/api/serp/reports/{rep['report_id']}/actions", headers=auth, json={"ids": ["nope"]}).status_code == 404


def test_serp_brief_uses_saved_report(client, auth, crawled, fake_search, monkeypatch):
    from app.integrations import ai

    site_id, base = crawled["site"]["id"], crawled["base"]
    rep = client.post("/api/serp/analyze", headers=auth, json={"keyword": KW, "site_id": site_id, "target_url": f"{base}/"}).json()
    seen = {}

    async def fake_complete(cfg, prompt, system=ai.SYSTEM_PROMPT, max_tokens=2048):
        seen["prompt"] = prompt
        return "ok"

    monkeypatch.setattr(ai, "complete", fake_complete)
    monkeypatch.setattr("app.ai_providers.manager.resolve", lambda *a, **k: {"provider": "ollama", "model": "m"})
    r = client.post("/api/ai/run", headers=auth, json={"task": "serp_recommendations", "keyword": KW, "serp": {"report_id": rep["report_id"], "tampered": True}})
    assert r.status_code == 200, r.text
    assert "target_page" in seen["prompt"] and "not verified Google rankings" in seen["prompt"] and "tampered" not in seen["prompt"]


def test_visible_faq_needs_an_faq_heading_or_real_question_headings():
    from app.crawler.parser import parse_html
    u = "https://x.example/"
    statements = b"<html><body><h1>Agency</h1><h2>How We Work</h2><h2>What We Do</h2><h2>Why Clients Stay</h2><h2>Ready to talk?</h2></body></html>"
    assert analyzer.page_record(parse_html(statements, u), u, u)["visible_faq"] is False
    faq = b"<html><body><h1>Agency</h1><h2>Have Questions? We Have Answers.</h2><h3>How much does it cost?</h3></body></html>"
    assert analyzer.page_record(parse_html(faq, u), u, u)["visible_faq"] is True
