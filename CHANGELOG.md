# Changelog

All notable changes are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
uses [Semantic Versioning](https://semver.org/).

## 0.2.0 - QRM SEO Platform (in progress)

### Added
- **Site Health v2** for your own website audits. See `docs/SITE_HEALTH_SCORE.md`.
  - Formula: each issue type counts once and deducts `weight × (0.5 + 0.5 × √share)`, with weights 20/8/2/0.75 by severity. Errors and Warnings deduct; Notices and Not-verified findings never do.
  - Coverage:
    - Every discovered URL is counted in the coverage figure; blocked, failed, unverified and restricted URLs are never counted as checked.
    - The score's status is Complete, Provisional or Not available, depending on coverage.
    - Sitemap coverage is shown separately.
  - History:
    - The original record of each crawl is immutable; re-checks append adjustments.
    - Crawls made before v2 are labelled "Legacy v1 score", with unknown provenance.
  - Comparisons: v1 and v2 are never compared directly. A "formula changed" note is shown instead, and monitoring sends a "Scoring formula updated" alert instead of a drop alert.
  - Competitor features are unchanged and keep the legacy v1 score.
  - No database schema change.

- **AI Provider Manager**: OpenAI, Groq and Google Gemini alongside Ollama / OpenAI-compatible. Per-user API keys (encrypted at rest, write-only), connection test, live model list, per-task provider routing, retry/backoff on rate limits, typed errors for auth, rate-limit and token-limit failures, key redaction. Migration `0002`.

- **WordPress Automation with human-approved publishing** (AI Optimization → WordPress Automation, `/wordpress`). See `docs/WORDPRESS_AUTOMATION.md`.
  - **Connection:**
    - One WordPress site per project, using the REST API with an Application Password over HTTPS. The main WordPress password is refused.
    - Credentials are encrypted and write-only.
    - Includes test, reconnect, disconnect (history kept), capability report and least-privilege advice.
  - **Sync:**
    - Full or incremental (`modified_after`), reading pages, posts and drafts with pagination, retries and Retry-After.
    - Reads SEO title, description, canonical and robots from AIOSEO, Yoast (`yoast_head_json`) or Rank Math (`getHead`). Fields that cannot be read are listed as unsupported, never reported as synced.
  - **Companion plugin** `wordpress-plugin/qrm-seo-connector`: writes Yoast and Rank Math SEO fields through a capability-checked endpoint. Downloadable from the app. Not yet run on a real WordPress.
  - **AI recommendations:**
    - Use the configured providers and measured data only. Every recommendation has 12 fields, including evidence, unavailable data, risks and confidence.
    - The AI's quoted "current" value is replaced by the measured one.
    - Content changes are exact-fragment patches that preserve block markup.
  - **Approval:**
    - Bound to the exact version, so any edit or AI revision withdraws it.
    - Bulk approve and reject; rejection needs a reason.
    - Canonical changes need explicit confirmation.
  - **Publishing pipeline:**
    - Unique operation IDs and per-approval idempotency.
    - Conflict check, backup snapshot, single-field write, read-back verification and publication-status check.
    - No automatic write retries; a timeout is resolved by reading back.
    - Distinct conflict, permission, authentication, rate-limit and not-saved results.
    - A public visibility check for each field.
  - **Page builders:** content changes on Elementor, Beaver Builder, Bricks and Oxygen pages are marked manual-only and refused.
  - **Before/after:** single-page audit with the unchanged scoring formula, reporting resolved, new and remaining issues, the score difference and element changes. Search Console page performance over 7/14/28/90 days is reported separately.
  - **Rollback:** from insert-only snapshots, with verification and an overwrite confirmation when the field was edited later.
  - **Database:** migration `0011` adds 6 tables and new `opt_changes` columns; it is reversible.
  - **Tests:** 26 backend tests against a local fake WordPress and 11 frontend tests.

- **Search & Trends Data Sources** (Settings › Integrations, `/settings/data-sources`). Administrators manage data providers from the frontend.
  - **Provider registry** in `app/datasources/`: every provider validates its configuration, tests the connection, fetches data and normalizes it into a shared schema. Results are stored in `data_source_items`, which keeps the original fields and the source. The frontend builds each form from the registry, so new provider types need no frontend change.
  - **Google Trends:**
    - Trending Now RSS: free, no key, official default URL, country, language and refresh interval.
    - Official Trends API: alpha, invitation only; you supply the endpoint and key.
    - Unofficial connector: labelled unreliable; Google currently answers HTTP 429.
  - **Google Autocomplete:** endpoint limited to Google hosts, request limit and delay.
  - **Wikipedia Pageviews.**
  - **Search Console:** a status card for the existing integration, with property selection and per-site sync. It is not duplicated.
  - **Custom JSON API providers:**
    - Supports none, API key, bearer or basic authentication, plus headers and query parameters.
    - Mapping from the response to normalized fields is plain field lookup; no code is evaluated.
    - Requests go to public HTTPS addresses only, with no redirects and a 2 MB response limit.
  - **Credentials:**
    - Encrypted with the existing Fernet key and write-only: responses show `********`.
    - Can be replaced or removed, and are redacted from errors and logs.
  - **Permissions and scheduling:** management requires an administrator. A scheduler synchronizes each enabled source on its refresh interval.
  - **Recommendations:** keyword recommendations attach matching signals as labelled supporting data, and the recommendation panel lists every data source behind a recommendation.
  - Migration `0010`.
- **PageSpeed SEO scoring integration.**
  - Every Lighthouse audit is now stored with its own result: passed, failed, not applicable, check manually or could not run. Results also store the exact requested and final URL, the device Lighthouse confirms, the test time and the source.
  - A permanent explanation under the Lighthouse SEO score, shown even at 100/100.
  - New `GET /api/pagespeed/{id}/crosscheck` compares a result's title, meta description, heading, image alt, indexing and canonical checks with the crawler's findings for the same URL and for the whole site.
  - New `GET /api/sites/{id}/seo-overview` returns website-wide figures, each labelled with its source and kept separate from single-URL reports. Content SEO has no score and is reported as issue counts.
  - Category scores now round half up, as Lighthouse does (0.125 shows as 13, not 12).
  - When PSI substitutes origin data for a URL with too little traffic (`origin_fallback`), it is no longer shown as that URL's field data.

### Changed
- **UI/UX modernisation across the whole frontend.** No features, routes, permissions or API calls were removed.
  - **Design tokens** (`tailwind.config.js`): `brand` is Indigo (#4F46E5), with new `navy` (#172554), `accent` teal (#0D9488) and `ink` (#172033) tokens. Self-hosted Inter font (`@fontsource-variable/inter`, no CDN). Card and raised shadows, fade and slide animations, and a skeleton shimmer. Animations are disabled when the OS asks for reduced motion.
  - **Shared components** (`components/ui.tsx`):
    - new: `MetricCard`, `Delta` (previous-period change, coloured by whether it is an improvement; "No previous-period data" instead of 0), `PriorityIndicator`, `Skeleton`/`SkeletonCards`/`SkeletonRows`, `Drawer`, `ConfirmDialog`, `ToastProvider`/`useToast`, `Breadcrumbs`, `SectionHeading`, `FilterBar`, `SegmentedControl`;
    - extended: `PageHeader` takes `icon` and `breadcrumbs`;
    - new badge tones: `indigo` and `teal`; `blue` now means informational.
  - **Charts** (`components/charts.tsx`):
    - shared tooltip and axis styles, replacing eight per-page copies;
    - `TrendChart` with an optional previous-period line (never a dual axis), and `Sparkline`;
    - a categorical palette validated for colour-blind separation and contrast in light and dark mode.
  - **Navigation:**
    - sidebar grouped into Overview, Research, SEO Audit, Optimization, Monitoring, Integrations and Settings, listing only existing modules;
    - collapsible to icons, with tooltips, and the state is remembered;
    - active indicator, mobile drawer and skip link;
    - header with breadcrumbs, website switcher, alerts, theme toggle (saved, and applied before first paint) and an account menu.
  - **Dashboard:**
    - SEO health cards: overall health, technical score with change since the last crawl, pending content fixes, critical and high issues, open recommendations, mobile performance;
    - Search Console clicks, impressions, CTR and position for 7 days, 28 days, 3 months, 6 months or a custom range, compared with the previous period only when that period lies fully inside the stored data;
    - charts with a previous-period line, a top-queries table, keyword trends from the latest AI keyword research run, the recommendation status mix, recent improvements, PageSpeed per device, competitors, crawl activity and alerts;
    - empty states ask the user to connect a data source or run a crawl instead of showing zeros.
  - **AI Recommendations:**
    - summary cards: total, critical, high priority, applied, verified;
    - server-side filters for priority, category, status and source, plus search and sort;
    - cards showing priority, page, category, confidence, evidence, opportunity score and status;
    - a side-panel detail in eight numbered steps (issue, why, evidence, change, before/after, benefit, implementation, verification) that keeps every existing action.
  - **Site Audit:** "Issues at a glance": critical, warnings, opportunities and checks with no issues, plus fix progress.
  - **PageSpeed:**
    - a plain-language explanation under each metric;
    - a mobile vs desktop comparison of the same URL;
    - recommendations split into Opportunities and Diagnostics.
  - **Login:** a two-panel sign-in screen.
  - **Every page:** headers carry the module icon and the sidebar name.
  - **API:** `GET /crawls/{id}/issues` returns `checks_total` (number of audit checks), so the UI can count checks with no issues.

### Added (continued)
- **SERP analysis: flexible target page and accuracy** (reuses the existing SERP module and SearXNG; no paid APIs).
  - **Target page.** Pick it from the crawl or sitemap (searchable by URL or title) or type a URL, which is checked against the website.
    Each keyword can have its own page, and the last page used for a keyword is filled in again.
  - **Fetching the target.** The target is fetched live, with the crawl copy as a fallback. It is never silently replaced, and the report
    says whether it was analysed.
  - **Saved reports.** Each analysis is saved with its target (`serp_reports`, migration `0009`). New endpoints:
    `GET /serp/pages`, `GET /serp/reports`, `GET`/`DELETE /serp/reports/{id}` and `POST /serp/reports/{id}/actions`.
  - **Collection.** Results are normalised and deduplicated (tracking parameters, redirects, canonical URLs). The report stores the
    collection date and source, and notes engines that did not answer.
  - **Fetch failures.** 403/404/418/429/5xx, timeouts and blocked or invalid URLs are reported and never treated as empty pages.
  - **Classification.** Results are labelled: your website, direct competitors, relevant service pages, informational articles,
    directories/listings, irrelevant. The report shows which results count in competitor metrics.
  - **Intent.** Informational, commercial investigation, transactional, navigational, local service or Unclear, with confidence,
    explanation and evidence.
  - **Difficulty.** "QRM's estimated difficulty" from seven explained factors, or "Insufficient data".
  - **SERP features.** Each is shown as detected, not detected, not supported or could not check.
  - **Content.** Topic-cluster gaps say what competitors discuss, what your page covers, what is missing, why it matters and where it fits.
    Other services competitors offer are listed separately, never as gaps.
  - **Schema.** Existing, duplicate, invalid, incomplete and conflicting markup is reported. Recommendations follow page-type rules and
    are never copied from competitors.
  - **Cannibalisation.** Warns when other pages of the site appear for the keyword.
  - **Recommendations.** Each one gives the page, evidence, why, the exact change, priority and how to verify it. They can be sent to the
    Growth Plan as actions, and the AI brief uses the saved report.
  - **UI.** Tabs: Overview, My Target Page, Search Intent, Competitors, Content Gaps, SERP Features, Keyword Difficulty, Recommendations,
    Data Quality.
  - **Live validation.** 48 real analyses on 7 target pages; the problems found were fixed and are covered by tests. See
    `docs/SERP_ACCURACY_VALIDATION.md`.
- **Anthropic Claude provider** (optional, paid; `docs/AI_PROVIDER_CLAUDE.md`).
  - **API.** Official `anthropic` SDK through the existing provider interface.
  - **Key.** Encrypted and write-only, masked in the UI; save, update, remove and test from the provider card.
  - **Models.** Configurable, with a live model list and a clear message for retired models.
  - **Errors.** Typed messages for an invalid key, billing or credits, rate limits, network, timeout, unsupported model and outages.
  - **Provider choice.** The selected provider is never switched silently.
  - **Privacy.** New setting "Allow hosted AI providers".
  - **Display.** Provider cards now show the same status details (key state, model, routing) for every provider.
- **Crawler parser:** heading text now keeps a space at `<br>` and block elements ("Real businesses<br>Real results").

- **Google Analytics 4 integration** (read-only, free Google Analytics Data API; setup in `docs/GA4_SETUP.md`).
  - **OAuth.** Reuses the existing Google OAuth client, the `/api/gsc/callback` redirect URI and the signed one-time state. It adds only the `analytics.readonly` scope, with incremental authorisation, so Search Console stays connected.
  - **Token handling.** Tokens are refreshed automatically. Revoked or expired refresh tokens are detected and reported ("Connect again").
  - **Environment fallback.** `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` / `GOOGLE_REDIRECT_URI` work as a fallback for the client, and `GOOGLE_ANALYTICS_ENABLED` switches the integration on or off.
  - **Settings card** (Settings → Integrations → Google Analytics 4):
    - connect, reconnect and disconnect;
    - property dropdown from the Admin API, with manual property-ID entry as a fallback;
    - access check before a property is saved;
    - test connection, sync now and last-sync state.
  - **Data and sync.**
    - Daily data for the overview, landing pages by channel, channels, devices and countries.
    - GA4's own totals for 7/28/30/90 days, because users are not additive.
    - Incremental and full sync with no duplicate rows. Failures are recorded with a readable error.
    - Scheduled sync via a new "GA4 sync" monitor.
    - Migration `0008` (new tables `ga4_links`, `ga4_rows` only).
  - **Dashboard.** GA4 section with metric cards, the daily sessions vs organic sessions chart, channels, landing pages (linked to the page report), devices and countries, date filters, source and range.
  - **Page Report.** GA4 per URL (path matching ignores host, query and trailing slash) next to Search Console, plus evidence-based engagement, key-event and tracking-gap checks.
  - **Growth Plan.** "Visitor behaviour" section: weak organic engagement, impressions with few clicks, visitors without key events, growing or declining landing pages. Each item shows its evidence, and low engagement is never treated as proof of poor content.
  - **AI drafts.** Page Report AI drafts receive GA4 metrics labelled by source, with a rule against inventing traffic, conversion or revenue figures.
  - **Display rules.** Metrics GA4 did not return show as "Not available", never 0.
- **GA4 metric requests fixed.**
  - The compatibility check returns every incompatible metric of a property (advertising, e-commerce, cohort, Search Console). That whole list used to be shown as "unavailable" metrics; it is now limited to the metrics actually requested.
  - Reports request only core traffic metrics.
  - A refused optional metric triggers a retry that keeps the supported ones, and each report records ok / partial / no data / error.
  - One report failing no longer stops the others; permission, quota and network errors still stop the sync.
  - The UI shows one short message and the metrics that loaded.
  - Average engagement time (engagement time ÷ active users) was added.
  - Automatically collected events marked as key events (such as `first_visit`) are flagged.
- **OAuth tokens encrypted at rest**: private token storage (Search Console, Google Ads, GA4) now uses the same Fernet encryption as AI provider keys; tokens stored earlier are still read and are encrypted on their next write.
- **AI SEO Agent and Action Center**: recommendations per issue and URL with statuses and crawl-based verification; AI suggestions per recommendation; CSV/Excel export; refreshed automatically after every crawl and scheduled audit. Migration `0003`.
- **Change Monitoring**: 7/14/30-day (or explicit pair) audit comparison, per-URL history, trend, CSV export.
- **Website Comparison**: multi-site and competitor metric table, term gaps, AI gap analysis, CSV export.
- **Plugin architecture** with encrypted credentials and drop-in extensions; WordPress, Shopify, Bing Webmaster and signed custom webhook plugins; alerts are pushed to webhooks.
- Aggregate **dashboard** (health score, trend, issue totals, recommendations, recent and scheduled audits) and a 13-section navigation.

- **Link verification classes and false positives**: every checked link is shown as Broken (verified 404/410), Redirected, Blocked, Timeout, Server error (5xx), Needs verification or Working, with original and final URL, status, redirect chain, request method and check date. Users can open, recheck, mark a link as a false positive with a note (the evidence is saved with the decision), and withdraw it. Decisions are per site, never deleted (withdrawing keeps the history), and only active decisions take a link out of the broken/unverified counts. Migration `0007` (new table only).
- **Actionable recommendations**: each recommendation shows problem, location (page and element), why it matters, recommended change, current vs suggested version with the differences highlighted, and expected benefit (no ranking promises). They are grouped into confirmed issues, potential issues, AI suggestions and applied improvements. "Draft the replacement" creates a *suggested* change in the AI Optimization approval workflow: text is drafted by the AI optimizer, and tags, URLs and link targets that follow from crawl data are derived without AI. Approving a change does not mark it applied; publishing is confirmed by the user, which then sets the recommendation to applied (verified by a later crawl).
- **Competitor gap report** (Competitors page): page-by-page comparison of your crawl with each competitor's crawl. Lists pages you don't have (with a suggested URL and the topics to cover), sections missing on your existing pages, page types (portfolio, pricing, FAQ ...), structured-data types, questions competitors answer that your site does not, and topics only you cover. "Write the content (AI)" drafts the actual page, sections, FAQ answers or JSON-LD from your own website's facts (competitor pages supply topics only, never wording); unknown facts are left as highlighted placeholders and unpublished numbers are flagged. Each draft is saved as a suggested change for approval; nothing is published.
- **SERP Analysis**: "Changes for your page" table (problem, location, current, suggested change, evidence) built from the measured gaps.
- **Page report** (`/page-report?url=`): for any page, reads what it contains now (latest crawl, optional live fetch): title, meta description, H1, content headings (site-wide template headings hidden), introduction, calls to action, internal links in and out, images and alt text, structured data. It lists the page's exact Search Console queries (date range, impressions, clicks, CTR, position, intent, other pages shown for the same query), keeps exact-query, keyword-group and page totals separate, and checks each element against that data. Each element can be generated on request (title, meta description, H1, introduction, FAQ, sections with an exact insertion point, calls to action, internal links from real crawled pages, Service/Breadcrumb JSON-LD built from page facts); every draft is saved as a suggested change. Keyword recommendations ("Strengthen <page> for <keyword>") now open this report instead of "No exact replacement can be derived". Pages that are neither crawled nor fetchable are reported as not analysed.
- **Growth Plan** rebuilt as one structured plan: summary cards, executive summary, website health (grouped issues, confirmed broken links with source/anchor/status/fix/verification), Search Console query-to-page mapping with cannibalisation and "Ranking page not identified", existing pages grouped by page (keyword variations merged), new pages checked against existing pages and classified (missing service page, supporting article, location landing page, portfolio, improve existing page, not relevant), content opportunities, competitor gaps classified by page type and verdict, internal linking, conversion checks, a 30/60/90-day roadmap (owner, effort, dependencies, completion criteria) and performance tracking. Section navigation, filters and expandable evidence; the AI narrative is optional.
- **Verification of published changes**: "Verify on the live page" fetches the page and compares it with the approved text (verified, partly found, not found, could not check), keeping a history. Approving or marking a change as published never verifies it. Copyable manual publishing instructions (the WordPress and Shopify integrations are read-only).
- **SERP Analysis: AI Recommendations upgrade** (`backend/app/serp/improve.py`). Each recommendation is for the selected target page only and shows:
  - title, priority (Critical/High/Medium/Low) and implementation effort;
  - the problem, the current page content, the solution and where to add it;
  - why to do it and the expected benefit (no ranking promises);
  - the evidence (URL, HTML element or competitor heading with its source URL) and the basis: target page audit, competitor evidence, or page audit and search intent (not verified by competitors);
  - ready-to-use suggested content (heading, paragraph, FAQ, title, meta description, links or JSON-LD).

  The content is built from the page's own text and headings:
  - **Missing H1.** Promotes the existing first heading, and writes an introduction from sentences already on the page.
  - **Location.** Named only when the page names it.
  - **Testimonials and glued headings.** Never reused as page text.
  - **Facts only the business knows.** Left as `[CONFIRM: ...]` markers.

  Competitor gaps use only direct business competitors (comparable articles for informational searches). With fewer than 2 comparable pages the report says "Limited competitor evidence" and claims no gap as competitor-verified.

  **Duplicate schema:** the actual JSON-LD blocks are shown. Same-entity duplicates (keep the connected `@graph` item, merge properties that exist only in the removed block) are told apart from different valid entities.

  **Service JSON-LD:** references the existing Organization `@id`. `areaServed` is never taken from an address without confirmation.

  **Internal links:** only to crawled pages of the site that are not linked yet (no author, category or tag archives).

  **Per-recommendation actions:** copy, edit, mark as reviewed, add to Growth Plan, and "Send for approval", which creates a *suggested* change in the existing approval workflow, is refused while `[CONFIRM]` markers remain, and never publishes anything.

  **AI page improvement plan** (replaces the two generic AI cards on that tab): title, meta, H1, H2/H3 outline, introduction, missing sections, FAQs, internal links, schema and priority order, plus AI versions of the recommendations. The AI output is checked against the saved page:
  - **Removed:** unknown recommendation ids, links outside the site or already on the page, sections the page already has, and schema types already present.
  - **Listed for review:** numbers and names not found on the page, competitor-only services mentioned as if offered, `[CONFIRM]` placeholders the AI filled in, and sentences with several details absent from the page.
  - **Sending AI text for approval** requires choosing the AI version explicitly.

  New endpoints:
  - `PATCH /serp/reports/{id}/recommendations/{rec_id}`
  - `POST /serp/reports/{id}/ai-improve`
  - `POST /serp/reports/{id}/recommendations/{rec_id}/change`

  New AI task `serp_page_improvement`. Saved analyses keep working; older ones show their original fields.
- **Safe Markdown rendering** for all AI output (headings, lists, tables, links, code), with HTML never executed and escapes cleaned.

### Fixed
- **PageSpeed `unhashable type: 'slice'`**: Lighthouse 12 "checklist" audits (e.g. `document-latency-insight`) return `details.items` as a dict, which the parser sliced like a list. The run failed whenever such an audit scored below 90, for any site. The parser now handles every `details` shape (table, opportunity, nested list, checklist) and null or non-numeric values. Failed checks are listed as affected items. An audit that still cannot be read is logged with its traceback and named in `parse_warnings` instead of failing the run. Pages without CrUX data show "No real-user field data available" (`field_message`). Unexpected errors are logged with a traceback and returned as a clear 502. A 200 response without a Lighthouse result now raises a clear error.
- Competitor "topics you lack" no longer lists the competitor's own brand words (e.g. "seven", "seas", "portfolio seven").
- AI drafts flag capitalised names (places, laws, tools) that the page data never mentions, next to the existing unpublished-number warning; drafts never link a page to itself.

### Changed
- AI prompts require location, current and suggested version for every recommended change, forbid generic advice, and must separate confirmed findings from hypotheses. Recommendation suggestions now include the page's stored Search Console queries; GA4 is stated as not available.
- Rebranded from OpenSEOSuite to **QRM SEO Platform** (UI title, sidebar, sign-in, logo/favicon, API title, user agent, Docker image name, docs). Environment prefix `SEO_`, the `seotoolkit.db` file name, Python package layout and all database records are unchanged, so existing installations upgrade in place.
- The default crawler user agent is now `QRMSEOPlatform/0.2`. Set `SEO_USER_AGENT` to keep the old value if sites allow-list it.

## [0.1.0] - Unreleased

First development release.

### Security
Result of the pre-release security review (details: `docs/SECURITY_REVIEW.md`).
- JavaScript rendering: every browser request is vetted and performed with redirects disabled; WebSockets blocked; frame URLs re-checked;
  Chromium sandbox on by default (`SEO_RENDER_SANDBOX`).
- Local Lighthouse: administrator-only, one run at a time, final URL re-checked, errors no longer echoed.
- `robots.txt` rules and crawl filters use a linear-time matcher instead of regular expressions (a hostile `robots.txt` or pattern could
  freeze the server).
- Request-body size limit enforced before bodies are read; overall deadline and minimum transfer rate per fetch; per-account job cap;
  links-per-page cap; hostile HTML parsed off the event loop.
- Search Console OAuth: `state` is single-use and bound to the signed-in account; the code is exchanged by the app with the user's token.
- Accounts: registration closed after the first account by default; atomic first-admin creation; per-account login lockout; password
  change invalidates older sessions; trusted-proxy aware rate limiting (`SEO_TRUSTED_PROXIES`); secret key file created owner-only.
- Web: Permissions-Policy, COOP/CORP, HSTS over HTTPS, `Cache-Control: no-store` on the API, narrow CSP for the API docs, only `http(s)`
  links are clickable; static-file requests are vetted before touching the filesystem (UNC path leak on Windows).
- SSRF guard: deprecated IPv6 ranges refused; startup failure instead of a silently inactive guard.
- Dependencies: Vite 6, Vitest 4, React Router 7 (8 npm advisories, 2 critical, resolved); GitHub Actions pinned by SHA; Dependabot and a
  scheduled security workflow added; Docker Compose binds to `127.0.0.1`, drops capabilities and sets `no-new-privileges`.

### Fixed
- Crawls could lose up to 40 pages from their totals when the last database batch was still being written as the crawl finished
  (found by CI as an occasional 460-of-500 failure on slower disks).
- `docker compose up -d` failed on a fresh checkout because the optional PostgreSQL service required a password even when it was not
  started. PostgreSQL is now an optional override file, `docker-compose.postgres.yml`, and CI smoke-tests both variants.

### Changed
- The product is named **OpenSEOSuite** (README, UI, licence holder, API title).
- **Crawl include/exclude patterns are no longer regular expressions.** They are plain text with `*` wildcards and optional `^` / `$`
  anchors (for example `/blog/*`, `?sort=`, `.pdf$`).
- `SEO_ALLOW_REGISTRATION` now defaults to `false` (the first account can always be created).
- Docker Compose publishes the port on `127.0.0.1` by default (`SEO_BIND=0.0.0.0` to expose it).
- `/api/auth/password` returns a fresh token; older tokens stop working.
- `/api/gsc/callback` now redirects into the app; the exchange happens at `POST /api/gsc/exchange`.

### Added (documentation)
- README banner, badges, 23 screenshots from a real instance (`scripts/capture_screenshots.py`), comparison table and security section.

### Added
- **Crawler**: asyncio crawler with RFC 9309 robots.txt handling, sitemap discovery (index, gzip, text), depth/URL limits, per-host
  throttling with crawl-delay, retries honouring Retry-After, include/exclude patterns, optional subdomains, external-link and image
  checks, optional Playwright rendering, cancellation.
- **Audit**: 95 rules across availability, redirects, links, indexability, content, URL, security, images, mobile, HTML, social,
  structured data, international and sitemap categories; page and site scores; crawl comparison.
- **Site analysis**: internal PageRank, click depth, orphan detection, exact and near-duplicate content (SimHash), canonical and
  hreflang cross-checks, sitemap consistency.
- **Modules**: internal linking (with link graph and link opportunities), sitemap manager and generator, schema validator and
  generator, PageSpeed Insights + local Lighthouse, international SEO, local SEO, keyword research (suggestions, intent, clustering,
  page mapping, cannibalisation, Keyword Planner import), SERP analysis (SearXNG, Google CSE, Brave, manual), content optimizer,
  competitor comparison, backlink import and verification, Search Console (OAuth and CSV), monitoring with alerts, optional AI layer
  (Ollama or OpenAI-compatible).
- **Reports**: PDF audit report, PDF competitor report, XLSX workbooks, CSV, JSON, generated XML sitemap.
- **Platform**: FastAPI REST API with OpenAPI docs, SQLite/PostgreSQL via SQLAlchemy and Alembic migrations, in-process job runner and
  scheduler, React/TypeScript dashboard with light and dark themes.
- **Security**: connection-level SSRF guard, Argon2id passwords, JWT auth, per-user data isolation, rate limiting, security headers,
  upload restrictions, formula-injection-safe exports.
- **Tooling**: 221 backend tests including an end-to-end audit of a deliberately flawed test website, frontend tests, CI workflow,
  Dockerfile and Compose file.
