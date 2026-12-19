# SERP Analysis: Accuracy Validation Report

Date: 2026-12-11 · Site: `https://qualityresource.net` · Provider: self-hosted SearXNG (`http://localhost:8888`), country US, language en.

The analyses ran against a **copy** of the application database (the live database was not written to). Every analysis is real: live SearXNG
results and live fetches of every result page and target page. Nothing below is simulated.

**This report does not claim 100% accuracy.** It lists what was checked, what was right, what was wrong, what was fixed, and what cannot be
verified with free data.

## 1. Method

1. Eight analyses (6 keywords, 7 different target pages, one keyword against three different targets) were run through the real API
   (`POST /api/serp/analyze`). The set was run six times (rounds B to G, 48 analyses) while fixing the problems found.
2. Each result was reviewed by hand: URL, title, the category the tool assigned and its stated reason. Where the label was in doubt, the
   page itself was fetched and read (the target pages' H1s, trust signals, structured data blocks and FAQ sections, the disputed
   competitor pages).
3. Each content gap, question and recommendation was judged **relevant**, **weak** or **irrelevant** to the selected page and keyword.
4. Metrics that have no free ground truth (difficulty, intent confidence) are reported as **unverifiable** rather than scored.

"Manually checked" means checked against the live pages and the result list SearXNG returned. It does **not** mean checked against a
Google results page: no free, permitted way to retrieve Google's own result page exists, so positions are SearXNG positions.

## 2. Analyses

| # | Keyword | Selected target page | Target kept | Analysed |
|---|---|---|---|---|
| 1 | chicago ppc management | `/` (homepage) | yes | yes, live |
| 2 | chicago ppc management | `/ppc-management-services/` | yes | yes, live |
| 3 | chicago ppc management | `/ppc-management-services/google-ads-services-2/` | yes | yes, live |
| 4 | seo services chicago | `/seo/` | yes | yes, live |
| 5 | web design company chicago | `/website-design/` | yes | yes, live |
| 6 | local seo services | `/seo/local-seo-services/` | yes | yes, live |
| 7 | how to choose a ppc agency | `/how-to-choose-the-right-ppc-management-agency-for-your-business/` (blog post) | yes | yes, live |
| 8 | facebook ads agency chicago | `/ppc-management-services/facebook-ads-services/` | yes | yes, live |

In all 48 analyses (6 rounds × 8) the selected page was kept, even when a different page of the site ranked higher. A URL on a different
domain was rejected with HTTP 422 (tested in the first round).

## 3. Results: what was correct

- **Own site never counted as a competitor.** Every `qualityresource.net` result was labelled "Your website" and excluded from metrics.
- **Cannibalisation detected correctly.** When `/ppc-management-services/google-ads-services-2/` was the target, the tool reported that a
  different own page (`/ppc-management-services/`) appears for the keyword (position 3 in one run, 9 in another), and recommended
  choosing one main page. When the PPC page itself was the target, no such warning appeared (correct).
- **Failed fetches reported, never treated as empty.** Across the final run, 59 of 80 result pages were fetched; 16 refused access
  (HTTP 403, e.g. clutch.co, goodfirms.co, coalitiontechnologies.com), 4 limited automated requests (HTTP 418/429, digitalthirdcoast.com),
  1 returned a server error. Each is listed with its reason and excluded from competitor metrics.
- **Duplicate structured data is real.** The site's pages carry 5 JSON-LD blocks: Yoast's graph plus separate Organization and WebSite
  blocks. The "duplicate Organization / WebSite" finding was confirmed in the page source.
- **Missing H1 on the blog post is real.** The page HTML contains no `<h1>` element; the tool says "The page has no main heading (H1)".
- **The homepage title and H1 do not name PPC.** "Digital Marketing Agency in Chicago" / "Top Digital Marketing Agency in Chicago" do not
  contain the service searched for; the recommendation is correct for this keyword (the better fix is the cannibalisation advice: use the
  PPC page).
- **SERP features** are reported as *Not supported* (10 Google-specific features) or *Not detected* (3 that SearXNG can report). Nothing
  is reported as "absent from Google".

## 4. Classification of results

Final run (G), 80 results, judged by hand:

| Verdict | Count | Results |
|---|---|---|
| Correct | 76 | e.g. ranked lists on clutch.co / goodfirms / designrush / expertise.com / builtinchicago "15 … Agencies to Know" → directory or listing; agency service pages → direct competitor; semrush.com blog → informational article |
| Incorrect | 3 | `brightlocal.com` (a software platform, not an agency) → direct competitor; `seoservicesislamabad.pk` (a Pakistani agency) in a US search → direct competitor; DesignRush "Hiring Guide: How to Choose a PPC Agency" → directory (**fixed after the run**, covered by a unit test) |
| Debatable | 1 | A Reddit thread → "Directory or listing". Excluding it is right, but the label does not describe a forum discussion |

Classification errors found in earlier rounds and fixed:

| Problem (round) | Cause | Fix |
|---|---|---|
| sevenseaswebdesign `/service/…` labelled article (B) | Yoast adds `Article` markup to ordinary pages | `Article` markup counts only without service signals and with fewer than 2 calls to action; `BlogPosting`/`NewsArticle` still mean article |
| harpinteractive "… Top 20 in Chicago Area" labelled ranked list (B) | "Top 20" treated as a list | "Top N" must introduce a plural provider noun ("Top 20 agencies") |
| Own pages "Seo Services in Chicago", "Web Design & Development Services in Chicago" labelled directory (C) | "Services in" matched as a list | Only plural provider nouns (agencies, companies, firms…) followed by "in" mark a list |
| clutch.co `/resources/how-to-…` labelled directory (B) | Directory domain rule ran first | Editorial URLs or how-to titles on directory domains are articles (lists still win) |
| Search Engine Land "12 top tips" labelled ranked list (F) | "12 top" matched | "N top/best" followed by tips/ways/steps/ideas is not a list |
| slimmarty "Search Engine Optimization (SEO) in Chicago" only 50% relevant (F) | "services" required in the title | Relevance ignores provider nouns (services, agency, company, management…) and accepts spelled-out synonyms |

## 5. Search intent

| Keyword | Tool's intent (confidence) | Manual judgement |
|---|---|---|
| chicago ppc management | Local service (0.62); one round Commercial investigation (0.50) with local as secondary | Correct. The round that differed had a different SearXNG result set (5 directories) |
| seo services chicago | Local service (0.51) | Correct |
| web design company chicago | Local service (0.50) / Commercial investigation (0.50) between rounds | Borderline; half the results are directories. Low confidence shown correctly |
| local seo services | Commercial investigation (0.78–0.83) | Debatable. The searcher wants to hire a provider; there is no location, so "Local service" does not apply, and the taxonomy has no non-local "hire a service" class |
| how to choose a ppc agency | Informational (0.51–0.70) | Correct |
| facebook ads agency chicago | Local service (0.43–0.57) | Correct, with appropriately low confidence |

Fixed: one analysis reported confidence **1.0** because all evidence pointed one way. Confidence is now the evidence share capped at 0.9
and reduced when the total evidence is thin.

**Unverifiable:** the confidence numbers are rule-based; there is no free ground truth for "true" intent.

## 6. Content gaps

Final runs, judged by hand:

| Verdict | Gaps |
|---|---|
| Relevant | LinkedIn Ads, Bing PPC ads, Performance Max campaigns, Landing page optimisation (PPC pages); Google Business Profile optimisation, local Maps (SEO page); Local keyword and content strategy (local SEO); Conversion API (Facebook ads); red flags when hiring an agency, questions to ask an agency, contract terms and exit process, agency pricing models (blog post) |
| Weak | "How Our Web Design Process Works" (a generic process section; the label keeps the competitor's "Our"); "Content Strategy + Production" (local SEO, plausible but generic) |
| Irrelevant (final runs) | None observed in the last round |

Irrelevant gaps found in earlier rounds and fixed:

- "Search Engine Optimization" as a gap or covered topic for a PPC keyword → other services are listed separately as "Other services
  competitors offer", never as gaps.
- "Pay Per Click Management" for "ppc management" → spelled-out synonyms are not gaps.
- "Paid Search FAQs", "Key Takeaways", "Social Media & Advertising Insights" → FAQ headings, summary boxes and blog widgets are not topics.
- "80% Organic Traffic" → statistic counters are not topics.
- "Account Configuration: Getting your ads running" (two unrelated headings grouped by "ads" + "running") → generic verbs no longer
  join clusters.
- "Real businessesReal results" → the shared HTML parser now inserts a space at `<br>` and block elements inside headings.
- "2. Account Access and Ownership" → list numbering is removed from labels.
- A question heading shown as a gap → question headings go to the Questions list.
- "Social media advertising" labelled a *different* service for "facebook ads agency" → Facebook/Meta ads are treated as social media
  advertising.

## 7. Questions competitors answer

Relevant examples: "How much do Chicago SEO services cost for a small business?", "Do you require long-term contracts for SEO?", "What is
the minimum budget for Google Ads in Chicago?", "Do you need access to my Facebook page?".

Removed by fixes: calls to action ("Ready to grow…?", "Not sure where your store stands?"), self-promotion ("What Makes Our PPC
Services Stand Out?", "Why Choose a Google Premier Partner?"), statements without a question mark ("How We Measure ROAS"), office
details ("Where is your Chicago office?"), widget text ("Not found what you're looking for?").

Still imperfect:

- Off-topic FAQs from a competitor in another business: "What is included in a business address service?" (intelligentoffice.com,
  a virtual-office company ranking for "local seo services").
- Short competitor brand names are not recognised ("Can LP support multi location businesses?", brand "LP").
- Related-post titles phrased as questions can appear ("What Does the TikTok Sale Mean for Advertisers?", one round of the blog-post analysis).

## 8. Recommendations

Final run: 38 suggestions over 8 analyses.

| Type | Count | Judgement |
|---|---|---|
| Duplicate structured data | 7 | Correct (verified in page source) |
| Service markup missing | 6 | Reasonable, low priority, with the condition "only if the page really sells this service" |
| FAQPage markup missing (homepage) | 1 | **Unsupported. Fixed after the run**: the homepage has no FAQ; "visible FAQ" was inferred from headings such as "How We…". It now needs an FAQ heading or at least 3 headings ending in "?" |
| Missing topic | 14 | 12 relevant, 2 weak (see section 6) |
| Questions to answer | 4 | Mostly relevant (see section 7) |
| H1 | 3 | 2 correct (homepage, blog post without H1); 1 partially correct: "Google Ads Services That Actually Work" does not say "PPC", but Google Ads *is* PPC |
| Title | 1 | Correct (homepage for a PPC keyword) |
| Cannibalisation | 1 | Correct |

Recommendations removed in earlier rounds as unsupported: "title does not name the service" for "Data Driven Chicago PPC Agency" and
"Web Design & Development Services in Chicago" (provider nouns required); "H1 does not state the service" for "Website Design &
Development…" ("website" now names "web"); "page type does not match" for the site's own service pages (wrong page type); "No trust
signals were detected" on `/seo/local-seo-services/`, which shows a Clutch reviews badge and a "Years of…" counter.

Every recommendation is labelled "Suggestion (review before applying)". Nothing is applied automatically.

## 9. Metrics that cannot be verified

- **QRM's estimated difficulty** (42–64 across all rounds). It is a weighted share of observable SERP traits, shown with each factor.
  There is no free ground truth to compare it with, and it uses no backlinks, search volume or domain authority. In the final run seven of
  eight scores fall between 52 and 60, so it separates easy and hard keywords only coarsely.
- **Intent confidence:** see section 5.
- **Positions:** SearXNG positions, not Google positions.
- **Search volume, backlinks, domain authority, click-through rate:** shown as *Not available*, never estimated.

## 10. SearXNG limitations observed

- **Results vary between runs.** For "chicago ppc management" the own PPC page appeared at position 3 in one run, 9 in another and
  not at all in a third; directories made up 2 to 5 of 10 results. Single-run conclusions about position are unreliable.
- **Engines fail silently.** Wikidata and DuckDuckGo regularly did not answer; the report shows "Some SearXNG engines did not answer…"
  and keeps the partial results.
- **Result order is a merge of several engines,** not Google's ranking; the report says so on every analysis.
- **No Google SERP features** (People Also Ask, local pack, ads) are available; they are shown as *Not supported*.
- **No real geo-targeting.** Country/language are passed to SearXNG, but results such as a Pakistani agency still appear in a US search.
- Many directories block automated fetches (HTTP 403/418/429); this does not affect classification but reduces competitor coverage.

## 11. Known remaining errors (not fixed)

- Software vendors (BrightLocal) are classified as agencies.
- No country check on result domains (`.pk` agency in a US search).
- Forum threads are labelled "Directory or listing".
- Off-topic or related-post questions occasionally appear (section 7).
- Gap labels may keep a competitor's wording ("How Our Web Design Process Works").
- Google Ads vs PPC: brand-specific service names are not treated as synonyms of the generic service.

## 12. Tests

Every fix above has a regression test in `backend/tests/test_serp.py` using the real titles, headings and questions observed in these
runs (ranked lists, plugin Article markup, editorial pages on directory domains, real questions, title/H1 topic words, synonyms and other
services, statistic counters and widgets, summary boxes and list numbering, trust signals, intent confidence, missing H1, heading line
breaks, visible FAQ).
