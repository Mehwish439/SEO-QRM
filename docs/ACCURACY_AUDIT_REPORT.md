# QRM SEO Platform: Real-Data Accuracy Audit

**Date:** 16 December 2026.

**Scope:** both configured projects.

| Project | Site | Latest own crawl |
|---|---|---|
| QRM | qualityresource.net | Crawl 4, 11 Dec |
| cif | cornwallislamicfoundation.ca | Crawl 5, 11 Dec |

**Method:**
- Each stored result was compared with an independent observation of the real source: the live website, or the live Google APIs.
- **Live website checks:** a separate verifier written for this audit (`requests` plus BeautifulSoup `html.parser`). It shares no code with the platform's fetcher or its lxml parser.
- **Live Google checks:** the platform's stored credentials were used against a **scratch copy** of the database.
- No live database records were changed, no website was modified, and nothing was published to WordPress.
- No application code was changed for this audit.

**Rating labels:**

| Label | Meaning |
|---|---|
| VERIFIED | Matches an independent real source |
| PARTIALLY VERIFIED | Partly confirmed |
| NOT VERIFIED | No independent comparison was possible |
| INCORRECT | Confirmed wrong |
| STALE | Data is not current enough |
| MOCK / PLACEHOLDER | Sample or fabricated data being displayed |
| FAILED | Not functioning |

---

## 1. Summary

**The website audit is accurate:**
- Every stored page field checked matches the live site.
- No confirmed false positives were found among the audit findings checked.
- The score reproduces exactly by hand.

**The problems are in the external data layer:**
- **Search Console is disconnected, but the platform says "connected".** Google refuses the stored token (`invalid_grant`, "Token has been expired or revoked"). The stored data ends on 5 Dec.
- **Search Console headline totals are understated by about half.** "Organic clicks", "impressions", "CTR" and "position" are computed from query-level rows, which omit anonymised queries. For 8 Nov – 5 Dec the dashboard shows **8 clicks, 4,695 impressions and 0.17% CTR**. The property-level rows in the same database say **15 clicks, 5,077 impressions and 0.30% CTR**. The device breakdown on the same screen adds up to 15.
- **Google Ads does not work.** Google reports customer 9129421393 as not active. The platform correctly shows "Not available" and never invents volume.
- **SearXNG is not running**, so new SERP checks fail.
- **Both Google OAuth tokens expire every 7 days** (Google's "Testing" mode). GA4 will stop on about 18 Dec, as Search Console did on about 15 Dec.

**No mock or placeholder data was found** in stored production results.

**AI output is mostly grounded in page text**, with four concrete hallucination or misstatement examples (section 7).

---

## 2. Accuracy table

| Feature | Data source | Real data verified? | Result | Freshness | Issues |
|---|---|---|---|---|---|
| HTTP status codes | Crawler | Yes: 80/80 (site 1) and 188/188 (site 2) re-fetched | **VERIFIED** (80/80 and 181/181; 7 correctly skipped per robots.txt) | Crawls 5 days old | — |
| Titles, meta descriptions, canonical, meta robots, H1 | Crawler | Yes: 65 + 154 HTML pages | **VERIFIED** (site 1: 325/325 values; site 2: all match except 2 pages edited after the crawl) | 5 days | Site 2 is slightly **STALE** (2 edited pages) |
| Broken internal links / 4xx pages | Crawler | Yes, every link re-checked | **VERIFIED** (41/41 links, 11/11 pages) | 5 days | — |
| Broken images | Crawler | Yes | **VERIFIED** (5/5 still 404 and still on the page) | 5 days | — |
| Redirects | Crawler | Yes | **VERIFIED** (4/4 targets) | 5 days | — |
| XML sitemap / not-in-sitemap | Crawler | Yes, live sitemap index (58 URLs) | **VERIFIED** (0 mismatches) | 5 days | — |
| Missing description / H1, title length, duplicates, noindex, viewport, duplicate IDs, empty anchors, orphans, OG tags, heading order | Crawler rules | Yes, rule by rule | **VERIFIED** (all checked instances confirmed) | 5 days | See section 4 for methodology notes |
| Thin content / word count | Crawler | Yes | **PARTIALLY VERIFIED** | 5 days | Boilerplate is excluded by design, so counts are lower than whole-page counts (141 vs 306). A 300-word threshold on archive pages is debatable. |
| Slow response | Crawler | Yes | **VERIFIED** | 5 days | Live median 2.1 s; none of the 62 flagged pages is under 1 s |
| Structured data warnings | Crawler | Yes | **PARTIALLY VERIFIED** | 5 days | True per block, but misses the root cause: duplicate Organization and WebSite entities |
| Mobile usability | Crawler (viewport only) | Yes | **PARTIALLY VERIFIED** | 5 days | Only viewport checks exist; no rendering, tap-target or font tests |
| Technical SEO score | Crawler | Recomputed by hand | **VERIFIED** (74.4 = 74.4; 82.2 = 82.2) | 5 days | Notes in section 5 |
| Dashboard "Overall SEO health" | Crawls | Recomputed | **VERIFIED** ((74.4 + 82.2) / 2 = 78.3) | 5 days | Competitor crawls are correctly excluded |
| Search Console connection status | OAuth | Yes, live refresh attempt | **INCORRECT** | — | Shows "connected"; Google returns `invalid_grant` |
| Search Console clicks / impressions / CTR / position | Stored GSC rows | Internal property-level rows (live API refused) | **INCORRECT** | **STALE**: data through 5 Dec, last synced 8 Dec | Headline uses query-level rows, so it is about half of the property totals |
| Search Console pages / queries tables | Stored GSC rows | Live API unavailable | **NOT VERIFIED** | STALE | Query-level by nature; correctly labelled with a note |
| GA4 sessions, users, channels | GA4 Data API | Yes, live runReport for the same 28 days | **VERIFIED** (sessions 556 vs 558 live; users 489 vs 490; views 632 vs 636) | **STALE**: data through 10 Dec, synced 11 Dec | Small drift because GA4 was still processing recent days at sync time. The token expires about 18 Dec. |
| GA4 key events | GA4 | Yes | **VERIFIED**, with the platform's own warning | Stale | `first_visit` is configured as a key event, so 484 "key events" are mostly first visits; the platform warns about this |
| GA4 time zone | GA4 property | Yes | **VERIFIED** (America/Chicago) | — | — |
| Google Ads volume, competition, bids | Ads API | Yes, live call | **FAILED** | — | "Customer 9129421393 is not active (cancelled, or set-up not finished)". Values show "Not available"; nothing is invented. |
| Google Trends (RSS) | Trends RSS | Yes, live feed | **VERIFIED** | Snapshot every 12 h; the feed changes hourly | 4/4 overlapping items match (1 has grown since); labelled as lower-bound approximate searches, not volume |
| Google Trends (unofficial) | Unofficial | — | **FAILED** | — | Answers HTTP 429; the platform reports it as unavailable |
| Google Autocomplete source | Data source | — | **FAILED** (misconfigured) | — | Status "error: Check the highlighted fields" |
| PageSpeed Insights | PSI v5 API | Yes, 2 live calls | **VERIFIED**: parser matches the raw response exactly (4 categories plus LCP, CLS, TBT and FCP, on mobile and desktop) | Stored runs 4 days old | No real-user (CrUX) data exists for the site and the platform says so. Live: mobile 39 / 81 / 92 / 100 (stored 43 / 81 / 92 / 100). |
| SERP (SearXNG) | SearXNG | Live service down | **FAILED** (new checks); stored results **NOT VERIFIED** against Google | Stored 11 Dec | Positions are correctly disclaimed as not Google rankings; no duplicates |
| Competitor discovery | SearXNG plus competitor sites | Yes, sample | **PARTIALLY VERIFIED** | 9 Dec | Directories are correctly separated; 2 stored records are wrong (section 6); site 2 lists itself as its competitor |
| Keyword research metrics | GSC, SearXNG, Ads (absent) | Yes | **VERIFIED: no invented metrics** (578/578 keywords have null volume, competition and bids) | 9 Dec | Difficulty is labelled "estimated"; intent is labelled "AI" |
| AI page changes (16) | Groq gpt-oss-120b | Yes, claims checked on live pages | **PARTIALLY VERIFIED** | — | 4 hallucination or misstatement examples (section 7) |
| AI keyword recommendations (12) | Deterministic data plus AI text | Yes | **PARTIALLY VERIFIED** | — | AI text attributes cluster impressions to the page |
| Audit recommendations (2,027) | Crawler issues | Derived | **VERIFIED** (deterministic, issue-backed) | 5 days | — |
| WordPress automation | WP REST | No live site | **NOT VERIFIED** | — | Tested against a local fake site only |

---

## 3. Evidence

All credentials are redacted. Raw verifier output is kept outside the repository, in the session's scratch directory.

**Live site:**
- 80 URLs were re-fetched at 09:5x local time on 16 Dec.
- Status codes: 65 × 200, 4 × 301, 11 × 404. This is identical to the stored values.

**Search Console token refresh:**
```
POST https://oauth2.googleapis.com/token  grant_type=refresh_token  client_id=<redacted> refresh_token=<redacted>
→ HTTP 400 {"error": "invalid_grant", "error_description": "Token has been expired or revoked."}
```
The stored token has `refresh_token_expires_in = 604799` (7 days). `GET /api/gsc/status` would still return `"connected": true`, because `is_connected()` only checks that a token exists.

**GA4 runReport for 13 Nov – 10 Dec (live):**

| Metric | Live | Platform |
|---|---|---|
| sessions | 558 | 556 |
| totalUsers | 490 | 489 |
| activeUsers | 489 | 488 |
| newUsers | 485 | 484 |
| engagedSessions | 98 | 97 |
| screenPageViews | 636 | 632 |

Channel sessions, live vs platform: Direct 484 / 484, Referral 35 / 33, Organic Search 22 / 22, Unassigned 10 / 10, Organic Social 4 / 4, Paid Search 3 / 3.

**Google Ads `generateKeywordHistoricalMetrics`** (Chicago geo 1016367, English 1000):
→ the platform's error: "Google Ads customer 9129421393 is not active (cancelled, or set-up not finished)."

**PageSpeed Insights v5 `https://qualityresource.net/`:**
- Mobile: fetchTime 2026-12-16T05:14:12Z, raw categories 39 / 81 / 92 / 100, LCP 14,287.5 ms. The platform parse gives 39 / 81 / 92 / 100 and LCP 14,288 ms.
- Desktop: 74 / 80 / 96 / 100 on both.

**Google Trends RSS** (`trends.google.com/trending/rss?geo=US`): HTTP 200 with 10 items.
- Stored entries at 04:42 UTC: deni avdija 1000+, thunderbolts 1000+, kendall jenner 200+ and demar derozan 200+. All match the feed.
- demar derozan now shows 1000+ live.

---

## 4. Website audit: findings classified

**Confirmed issues (crawl 4, still present on 16 Dec):**

*Critical:*
- **21 pages with broken internal links (41 links).** Examples:
  - `/ecommerce-website-design/` → `/qualityresource/webcdesign/`
  - links to `/email-marketing/`, `/pay-per-click/` and `/search-engine-optimization/`, which all return 404.
- **11 linked or listed URLs return 404.**

*High:*
- **5 broken images**, for example `/wp-content/uploads/2024/04/ppc-marketing-1024x724.jpg` and the `/qualityresource/wp-content/…` paths, which come from an old site path.

*Medium:*
- **42 pages with no meta description.**
- **23 pages with no H1.**
- **11 orphan pages:** reachable only from the sitemap. Includes `/daily/`, `/weekly/`, `/monthly/`, `/admin_scheduler/` and `/staff_scheduler/`, which look like utility pages that probably shouldn't be public or indexed, plus 5 real service pages.
- **62 slow responses.**
- **11 large images.**
- **1 duplicate title pair:** `/seo/` and `/seo/ecommerce-seo-services/`.

*Low:*
- 24 titles over 60 characters.
- 65 pages with zoom disabled (`maximum-scale=1, user-scalable=0`).
- 18 pages with duplicate form-field IDs.
- 56 image links with an empty alt and no other accessible name.
- 41 skipped heading levels.
- 20 pages with incomplete Open Graph tags.
- 6 noindex archive pages (intentional).
- No HSTS header.

**Potential issues and methodology notes:**
- **`thin_content`** uses main-content words, with nav, header, footer, aside and form excluded, against a 300-word threshold. Category archives (for example `/category/ecommerce/` at 141 main-content words) are flagged. That is defensible, but it is a potential issue rather than a confirmed one.
- **`schema_missing_recommended`:** the home page has two Organization and two WebSite JSON-LD entities, probably from two plugins. The "missing sameAs" warning applies to one copy, while the other copy has it. The real issue, the duplicate entities, is not reported.
- **`link_unverified`** (21 pages): external links answering 403 to automated clients, such as clutch.co. These are informational. They still cost 1 point per page (section 5).

**False positives:** none confirmed among the ~445 issue instances checked rule by rule. Two that looked like false positives in my first pass (og tags on author pages, and empty anchors) were errors in my verifier, not in the platform.

### 4b. Site 2: cornwallislamicfoundation.ca (crawl 5, 188 URLs re-fetched)

**Status codes and fields:**
- Status codes match on **181/181** fetchable URLs.
- The other 7 (`/tag/…` and one `?utm_…` URL) were correctly not fetched: robots.txt disallows `/tag/` and `/*?`, and the platform marks them "blocked by robots.txt".
- Meta descriptions match on 161/161 pages. Title, canonical and robots match on all 154 non-blocked pages.
- H1 matches on 152/154 pages. The 2 differences look like content edited after the crawl, not extraction errors:
  - `/course/online-academic-studies/` now reads "Grades 1–12" instead of "1–8".
  - `/faq/` no longer has an H1.

  These count as **STALE**, not incorrect.

**Issues confirmed live:**

| Rule | Confirmed |
|---|---|
| description_missing | 134 / 134 |
| og_incomplete | 131 / 131 |
| heading_skipped | 149 / 150 (the 1 exception is the edited `/faq/` page) |
| title_too_long | 17 / 17 |
| noindex | 4 / 4 |
| h1_duplicate | 4 / 4 |
| h1_multiple | 1 / 1 |
| hsts_missing | confirmed |

**`thin_content`:** 4 confirmed outright. The other 6, such as short surah pages at 160–193 main-content words, are over 300 words only when the header, footer and navigation are counted. This is the same methodology note as for site 1.

---

## 5. SEO score verification

**The formula.** It is stated in the UI (Audit → scoring) and implemented in `audit/analysis.py:score_pages`:
- Each assessed page starts at 100.
- Each distinct rule that fires on the page subtracts 25 (critical), 10 (high), 4 (medium) or 1 (low).
- The site score is the average page score, minus 10, 5, 2 or 0.5 for each site-wide rule.
- Pages that couldn't be assessed (no response, 401/403/429), and 404 targets found only through links, are excluded.

**Manual recomputation** in plain SQL, without using platform code:

| Crawl | Manual | Stored | Page-score mismatches |
|---|---|---|---|
| 3 | 74.1 | 74.1 | 0 / 65 |
| 4 | 74.4 | 74.4 | 0 / 65 |
| 5 | 82.2 | 82.2 | 0 / 154 |
| 1 (8 Dec) | 71.6 | 71.6 | 15 page scores differ (stored under an earlier version of the rules; the site score still matches) |

**Worked examples from crawl 4:**
- **`/` = 87.** 100 − 13: slow_response is medium (4), plus 9 low rules (9 × 1).
- **`/seo-simplified-…/` = 56.** 100 − 44: broken internal link (25), missing description (4), missing H1 (4), slow response (4), plus 7 low rules (7 × 1).
- **Between crawls 3 and 4:** the score moved from 74.1 to 74.4 as 3 medium and 10 low instances were resolved. That is consistent with the formula.

**Observations (not errors in the arithmetic):**
1. A rule counts once per page, whatever the number of instances: 1 broken link costs the same as 10. This is documented, but it can hide progress.
2. `link_unverified` (an external site refusing automated checks) costs 1 point, although it isn't a confirmed defect.
3. Site-wide penalties apply only to the site score, and only `hsts_missing` fired (−0.5).
4. Wording: the score is labelled "Technical SEO score" or "SEO health". No screen calls it a Google ranking score. SERP and WordPress screens explicitly say it doesn't reflect Google rankings.

---

## 6. External data issues in detail

1. **Search Console status is INCORRECT and the connection FAILED.**
   - `is_connected()` returns True whenever a token record exists, even one that was already marked `revoked` (marked at 09:41 today by the running app).
   - Affected: `/gsc/status`, the data-source card, the plugin status and keyword-agent status.
   - Cause: Google's Testing-mode refresh tokens expire after 7 days. The same will happen to GA4 on about 18 Dec.
2. **Search Console headline totals are INCORRECT.** `integrations/gsc.py:performance()` computes totals and the daily series from `dataset='query_page'`. Google drops anonymised queries from query-level rows, so totals are understated.

   | Period | Clicks shown | Real clicks | Impressions shown | Real impressions |
   |---|---|---|---|---|
   | 28 days | 8 | 15 | 4,695 | 5,077 |
   | 90 days | 18 | 41 | 11,167 | 11,950 |

   - The CTR shown is 0.17% instead of 0.30%.
   - The position shown is 29.1 instead of about 27.9 (impression-weighted from property rows). Google's own property figure couldn't be fetched because the token is revoked.
   - A note exists on the Search Console page, but the Dashboard cards ("Organic clicks: clicks from Google Search results to your site") have no caveat.
3. **Freshness is STALE, with no warning.**
   - Search Console data ends 5 Dec; GA4 data ends 10 Dec.
   - No monitors are configured, so nothing re-syncs automatically.
   - The Dashboard's "Last 28 days" is anchored to the last stored day, not today. On 16 Dec it shows 8 Nov – 5 Dec with no stale-data warning. The date range is shown on the Search Console page, but not on the Dashboard cards.
4. **Google Ads FAILED** because of the account state. The platform's handling is correct.
5. **SearXNG FAILED:** the service at localhost:8888 is not running.
6. **Competitor records (INCORRECT stored values):**
   - `pilotdigital.com` is named **"Cincinnati"**, with location "Cincinnati, OH". The site title is "Pilot Digital: Chicago's Agency…", and the HQ is 4753 N Broadway, Chicago (Cincinnati is a second office).
   - `cliquestudios.com` has location **"Denver, CO"**. Its contact page says "Clique HQ … 20 N. Wacker Drive, Chicago, IL 60606".
   - The current extraction code returns the correct names, so these are leftovers from the 9 Dec run that are still displayed. Location still takes the first JSON-LD address, which is wrong for multi-office firms.
   - Site 2's only competitor is its own domain (manually added; the app allowed it).
7. **Plaintext secrets at rest:** the Google OAuth client secret and the PageSpeed API key sit unencrypted in the `settings` table. This is documented in `settings_store.py` and SECURITY.md, and the API masks them. OAuth tokens, AI keys and WordPress credentials are encrypted. No secret patterns were found in jobs, logs or recommendations.

---

## 7. AI hallucination audit

These are the 16 stored AI page changes (Groq `openai/gpt-oss-120b`). Most cited facts are real: 93% retention, 95% satisfaction, the 25% Clutch quote and "Founded in 2013" all appear on the live pages.

**Problems found:**

| # | Change | What the AI wrote | Reality | Type |
|---|---|---|---|---|
| 9 | Meta description, `/ppc-management-services/` | "…a **free strategy call** today" | The page offers a "Free PPC Audit"; no strategy call is mentioned anywhere | Invented offer, not flagged |
| 16 | FAQ, Facebook Ads page | "**Clients report** a 25% increase in online sales…" | One Clutch testimonial ("we saw a 25% increase") | Overgeneralisation presented as fact |
| 10 | Intro, PPC page | Rationale: "cites the 25% sales increase, 93% retention, and 95% satisfaction figures" | The proposed text contains none of them | Rationale contradicts output |
| Rec 584 | Keyword recommendation text | "The page … **currently has 1,941 Search Console impressions**" | 1,941 is the sum over the 38 keywords in the cluster. The page had 3,903 query-level impressions in 90 days, and no period is given. | Misattributed metric |

**What works:**
- The number-checking flags caught "100 %" (change #13) and "24 / 48" (#12) in new-page drafts.
- Volume is never invented: "Not available — Google Ads not connected" appears in every keyword recommendation.
- Expected benefit is labelled "Estimate, not a forecast".

**Gap:** number and claim flagging runs only on new-page drafts. Intro, FAQ and meta-description changes with figures (#10, #15, #16) carry no `numbers_to_verify`, and there is no claim check against the page text, which would have caught #9.

**No case found** of the AI inventing SEO issues, rankings or volumes, or of a change marked "applied" or "fixed" when it wasn't. Statuses are only `suggested` or `approved`; nothing is `applied`.

---

## 8. Features working correctly (verified)

- Crawler fetching, status codes, redirects and the sitemap.
- Metadata, heading and link extraction.
- Broken link and image detection.
- All checked audit rules.
- Score formula and arithmetic.
- Dashboard health aggregation (competitors excluded).
- PageSpeed parsing.
- GA4 import and aggregation, including the non-additive users handled correctly through period reports, the time zone, and the key-event warning.
- Google Trends RSS import and labelling.
- "Not available" handling for missing Google Ads metrics.
- Credential masking in API responses.
- No secrets in stored logs or job results.

---

## 9. Defects by severity

| Severity | Defect |
|---|---|
| **Critical** | D1: Search Console reported as "connected" while Google has revoked the token, so data silently stops updating. |
| **Critical** | D2: Search Console headline clicks, impressions and CTR are about 50% understated (query-level totals used as property totals) on the Dashboard and the Search Console page. |
| **High** | D3: Google OAuth in Testing mode, so every Google connection dies after 7 days (GA4 next, about 18 Dec). |
| **High** | D4: No automatic refresh and no stale-data warning. "Last 28 days" means "the 28 days before the last sync" (currently 11 days old). |
| **High** | D5: The Google Ads account is not active, so no search volume is available anywhere. This is an account issue, not a code issue. |
| **High** | D6: SearXNG is not running, so SERP, competitor and keyword-difficulty refreshes fail. This is environment, not code. |
| **Medium** | D7: AI text can invent offers or generalise testimonials; claim and number checks cover only new-page drafts (examples #9, #16). |
| **Medium** | D8: Stored competitor records with a wrong name and location (Pilot Digital, Clique Studios). The location heuristic takes the first JSON-LD address. |
| **Medium** | D9: OAuth client secret and PageSpeed key stored unencrypted at rest (masked in the API). |
| **Medium** | D10: Structured-data check misses duplicate entities, the actual root cause on qualityresource.net. |
| **Low** | D11: `link_unverified` (403 from third-party sites) penalises page scores. |
| **Low** | D12: AI rationale or text misstatements (#10 rationale; rec 584 misattributed impressions, and metric periods not stated). |
| **Low** | D13: A site can be added as its own competitor. |
| **Low** | D14: The Autocomplete data source is left in an error state, and the unofficial Trends connector always fails (429). |
| **Low** | D15: Crawl 1 page scores are from an older rule version (historical only). |

---

## 10. Prioritised correction plan

**Awaiting approval; nothing has been changed.**

1. **D1:**
   - Make `is_connected` return false when a token is marked `revoked`.
   - Return a `revoked` or `expired` status, with a "Reconnect" call to action, on every status surface.
   - Add a test.
2. **D2:**
   - Compute totals, the daily series, CTR and position from the property-level `device` dataset (date × device holds all clicks), or add a no-query date dataset.
   - Keep the query and page tables on `query_page`, with the existing note.
   - Add a Dashboard caveat.
   - Add a regression test with anonymised-query rows.
   - Display only; no scoring change.
3. **D3** (your action):
   - Publish the Google OAuth consent screen to "In production". This removes the 7-day refresh-token expiry that applies in "Testing" mode.
   - Until Google verifies the app, users see an "unverified app" warning and the app is capped at 100 users. That is acceptable for a single owner.
   - Then reconnect Search Console and GA4 once.
4. **D4:**
   - Show the "Data through …, synced …" date on Dashboard cards.
   - Warn when the latest data is more than 3 to 4 days behind the expected lag.
   - Offer to create the existing GSC and GA4 sync monitors (the scheduler already exists).
5. **D5 / D6** (your action):
   - Activate or finish setting up the Google Ads account (or use a different customer ID).
   - Start SearXNG (`docker compose -f docker-compose.searxng.yml up -d`).
6. **D7:**
   - Run the existing number-flagging on every AI change type.
   - Add a claim check: any offer, price, guarantee or statistic in the proposal must appear in the page text, or be flagged as "unverified" before approval.
7. **D8:**
   - Re-run competitor profiling to refresh stored names.
   - Prefer the HQ, or the address matching the target market, over the first JSON-LD address.
   - Show "multiple locations" when the site lists several.
8. **D9:** encrypt the instance secrets with the existing Fernet helper, keeping old plaintext rows readable during migration.
9. **D10–D15:** small rule and UI adjustments, done after the items above.

**Tests run during this session:** backend 638 passed and 2 skipped; frontend 125/125. **These suites use mocks and fixtures. They are not real integration tests.** The real-data checks are the live comparisons in this report.
