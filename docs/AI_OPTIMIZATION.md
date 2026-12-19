# AI Optimization: architecture, status and plan

The lifecycle is **Detect → Suggest → Review and approve → Publish → Measure → Learn**. Nothing is published automatically,
and every figure shown comes from the crawl, stored Search Console rows or stored PageSpeed results. When a source is
missing, the screen says "Not available" or "not evaluated"; nothing is filled in.

## 1. Architecture assessment (what existed and what is reused)

| Area | What exists | How the optimisation module uses it |
|---|---|---|
| AI providers | `ai_providers/manager.py`: per-user encrypted keys, per-task routing (Ollama, Groq, Gemini, OpenAI, OpenAI-compatible); `integrations/ai.py` holds the task prompts | Three new routable tasks: `opportunity_explain`, `page_optimizer`, `performance_analyst`. They appear in AI Provider Settings and can each be routed to a different provider. |
| Crawler and audit | `Crawl`, `Page` (title, meta, H1, headings, text, inlinks, response time), `Issue` with 99 rules | Source of crawl-based opportunities, of the "original" value of every change, and of internal-link candidates |
| Search Console | `GscRow` (query × page × day), `integrations/gsc.py` (aggregation, CTR curve) | Source of query opportunities and of before/after measurement. Reuses `expected_ctr`. |
| PageSpeed | `PageSpeedResult` (lab and field data) | Page-speed opportunities, when runs exist |
| Background jobs | `jobs.py` (asyncio jobs persisted in `jobs`), `services/monitoring.scheduler_loop` | Detection and measurement are fast enough to run synchronously (179 opportunities from 4,061 GSC rows in under a second). No new scheduler was needed. |
| Recommendations | `Recommendation` (audit issue → advice, status pending … verified) | Kept unchanged. The optimisation module adds *concrete replacement text* and measured outcomes; it does not replace the Action Center. |
| WordPress plugin | `plugins/builtin.py` reads pages and posts with an application password: `GET /wp-json/wp/v2/{pages,posts}`; test calls `users/me` | Read-only. Publishing is in **WordPress Automation** (`docs/WORDPRESS_AUTOMATION.md`). |
| Shopify plugin | Admin REST `2025-10`, token with `read_products` and `read_content` | **Read-only.** See section 4. |
| GA4 | Plugin entry with status "planned" | **Not implemented.** There is no GA4 data, so results use Search Console only and the screens say so. |
| Visitor-level testing | None (no tracking snippet or event endpoint) | Needed for conversion A/B tests. See section 5. |
| Frontend | React Router pages; the Recommendations, Changes (crawl history), Content Optimizer and Internal Linking pages are separate features | New page at `/optimization` (sidebar: AI Optimization). No existing page was replaced. |

## 2. Data model (migration 0006: new tables only, existing data untouched)

| Table | Purpose |
|---|---|
| `opt_opportunities` | One detected opportunity, with a stable fingerprint (type, URL, query), evidence `[{label, value, source, kind: measured\|estimate}]`, data sources, priority, difficulty, impact and its basis, confidence and its reason, a high-impact flag, status (open, dismissed, resolved) and an optional AI explanation |
| `opt_changes` | One proposed change to one element of one page: original value, proposed value, rationale, target query, status, source (ai, rule, manual), the AI provider used, applied date and how it was applied, and a Search Console baseline captured at publish time |
| `opt_variations` | Variations A to E of a change, each with metrics measured on the text itself and a selected flag |
| `opt_page_versions` | Version history of an element: original, proposed, applied, reverted |
| `opt_audit_log` | Append-only log of every status change, edit, variation choice, detection and AI call |
| `opt_measurements` | Before and after figures for 7, 28 and 90 days, the whole-site figures for the same days, confounders and a verdict |

Not created yet: `experiments`, `experiment_variants`, `experiment_events` (section 5).

## 3. What is implemented and tested

### Opportunities engine (`app/optimization/opportunities.py`)
The original list of 16 types was not available when this was written, so these 16 types were defined from the data
the platform actually holds:

| Data source | Types |
|---|---|
| Search Console | striking distance (position 4–20), low CTR for the position, impressions without clicks, declining page, declining query (two consecutive 28-day windows), cannibalisation |
| Search Console + crawl | query not targeted: the page earns impressions for a query its title and H1 don't mention |
| Crawl | title, meta description, headings, thin content, internal linking (weak or broken), structured data, images, page speed, indexability risk |

Rules that keep the output honest:
- **Calibrated impact.** Impact comes from the rule's severity. Traffic can raise a medium finding to high, never a low one.
- **Estimates are labelled.** Click estimates use a generic CTR curve and say so.
- **Confidence carries its reason.** For example, a decline that the whole site shares gets low confidence. A cannibalisation where every competing page already ranks in the top 3 also gets low confidence.
- **Template-wide problems become one item.** A technical rule that fires on at least 30% of pages (slow server, render-blocking scripts, legacy image formats) becomes one site-wide opportunity instead of dozens of per-page ones.
- **Indexability needs a reason.** Indexability problems are only flagged when the page has search visibility or is listed in the sitemap, because noindex may be deliberate. They are always marked high-impact.
- **Nothing is invented for missing sources.** A missing source returns `not_evaluated` with the reason, and opportunities of that type are never marked resolved.
- **Stable across runs.** Running detection again updates existing items, and an item a later analysis no longer finds becomes `resolved`. Dismissed items stay dismissed. The AI explanation is cleared when the evidence changes.

### AI Page Optimizer and variations (`app/optimization/optimizer.py`)
- **Elements:** title, meta description, H1, introduction paragraph and FAQ.
- **Prompt data:** the crawl's values, the page text, its 28-day Search Console queries and the opportunity's evidence. The prompt tells the model to use only facts present in the data.
- **What gets saved:**
  - Returned JSON is validated. A malformed reply is retried once; if it still fails, nothing is saved.
  - Variations that only restate the current text (case, spacing, separators) are dropped.
- **Measured on the text:**
  - Length against the recommended range.
  - Coverage of the target query's words.
  - "Same as current".
  - **Numbers not found on the page.** Any figure such as "40%", "3x" or "10,000" that is absent from the page data is flagged in red before approval.
- **Introduction original:** read from the live page's first real paragraph. Blocks that are mostly links (menus, even outside `<nav>`) are skipped.
- **Suggested element:** follows the evidence. If the title already contains the query, the suggestion is the introduction rather than a new title.

### Internal-link recommendations
1. **Exact pass (no AI).** Looks for this page's Search Console queries, H1 or title in the live paragraphs of indexable pages that don't link to it yet.
2. **AI pass (only when the exact pass finds nothing).** Your provider chooses among live paragraphs of related pages. Its anchor is accepted only if it is a word-for-word excerpt of that paragraph; invented anchors are rejected and counted.
3. **Per-item approval.** Each suggestion is a separate change showing the exact paragraph, the anchor and the target.

### Approval workflow (`app/optimization/workflow.py`)
Statuses: Suggested → Under review → Approved → Applied → Monitoring → Successful or Not improved. Rejected and Reverted are reachable from the appropriate states.
- **Editing.** Text can be edited only before approval.
- **High-impact elements** (URL, canonical, robots or noindex, redirect, hreflang) need `confirm_high_impact` to be approved, and are never applied automatically.
- **Applied** can only be set by a person after publishing, and only as `applied_via: manual`. The API refuses any other value, because no integration can write to a site. The UI requires ticking "I have published this exact text" and a go-live date, which cannot be in the future.
- **Successful and Not improved** are set only by the 28-day measurement, never by a user.
- **Revert** records the original value and reminds the user to restore it on the site. The platform does not change the site.

### Results and the AI Performance Analyst (`app/optimization/results.py`)
- **Windows.** Before is D−W to D−1 and after is D+1 to D+W, for W = 7, 28 and 90 days, from stored Search Console rows. An internal link is measured on the page it points to.
- **Verdict.** The page's change is divided by the whole site's change over the same days. An approximate 95% interval (Poisson) gives "improved", "declined" or "no clear change". With fewer than 10 clicks or 100 impressions in either period, the verdict is "not enough data", never a winner. Until Search Console data covers the after-window, the status is "waiting".
- **Confounders:**
  - another change to the same page in the window;
  - Search Console days missing;
  - a site-wide swing of 20% or more;
  - always: algorithm updates, seasonality and competitors are not tracked.
- **AI Performance Analyst.** It refuses to run until at least one window has completed. It receives only the measured figures and is told not to predict.

### Frontend (`/optimization`)
Tabs:
- **Overview:** counts, a chart of open opportunities by type, the lifecycle and 28-day results.
- **Opportunities:** filters for status, type, impact, confidence, difficulty, search and sort.
- **Changes & approvals:** grouped by stage.
- **Results:** measurement tables, "Measure now" and the AI Performance Analyst.
- **Activity log.**

The opportunity panel shows evidence with measured or estimate badges, the impact basis, the reason for the confidence, the AI explanation, AI generation and the internal-link search. The change panel shows the original and variations A, B and C side by side with metrics and an approximate search-result preview, editing, approval actions, the version history and the approval log.

### Tests
- `backend/tests/test_optimization.py` (15 tests): detection with and without Search Console data, stability across runs, resolve rules, ownership isolation, AI output validation, workflow rules, measurement against the site trend, link anchors that must come from the paragraph, and number flagging.
- `frontend/src/test/optimization.test.tsx` (6 tests).
- A live check on a copy of the real qualityresource.net database, with the user's Groq provider and the live site.

## 4. Publishing to WordPress and Shopify

**WordPress publishing is implemented** in AI Optimization → WordPress Automation. See `docs/WORDPRESS_AUTOMATION.md`. It follows the design below, with these differences:
- Writes go directly to the live item after a backup snapshot and are verified by reading back, rather than through drafts.
- Canonical changes are allowed, but only with explicit confirmation.

The proposal is kept here for reference. Shopify remains read-only.

### WordPress write workflow (original proposal)
1. **Separate write connection.** A WordPress application password belongs to a user whose role decides what it can do. Writing needs an Editor (or a custom role with `edit_pages`/`edit_posts`; `edit_published_*` to change live content). The write connection should be separate from the read connection, so a read-only credential can never write.
2. **Where each element lives:**
   - Body content (introduction, FAQ, internal-link paragraph): `POST /wp-json/wp/v2/{pages|posts}/{id}` with `content`. Matching the exact paragraph text first lets the platform refuse when the page has changed since the suggestion.
   - Title tag and meta description are usually owned by an SEO plugin (Yoast `_yoast_wpseo_title` and `_yoast_wpseo_metadesc`; Rank Math `rank_math_title` and `rank_math_description`). These meta keys are not exposed to the REST API by default, so a small companion plugin (or the SEO plugin's own REST support) has to register them with `register_post_meta(..., show_in_rest => true)`. This must be detected per site and shown as "cannot publish" when absent.
   - The H1 is often the post title (`title`), but page builders (Elementor, as on qualityresource.net) store it in builder data such as `_elementor_data`. Writing it through REST is unreliable, so H1 changes on builder pages stay manual.
3. **Draft first.** The platform creates a revision or draft (`status: draft`, or an autosave through `/autosaves`), shows the preview link, and only publishes after a second approval. The previous content is stored in `opt_page_versions` for rollback.
4. **Rollback.** The stored original is written back through the same endpoint, after checking that the live value still equals what the platform published.
5. **Never automated:** slug or URL, canonical, noindex, redirects and hreflang, whatever the permissions.

### Shopify write workflow (proposed)
- **Scopes.** It needs `write_content` (pages and blog articles) and `write_products` (product title, description, SEO fields). The current token has read scopes only.
- **SEO fields.** The title tag and meta description are `global.title_tag` and `global.description_tag` metafields, or the GraphQL `seo { title description }` input.
- **No drafts for live content.** The Admin API has no drafts for published pages, so the flow becomes preview in the platform, write, then read back to verify. Rollback writes the stored original.

## 5. Not implemented yet, and what each needs

| Capability | Missing piece |
|---|---|
| Conversion A/B tests with randomised allocation | A script on the website (variant assignment by cookie, swapping one element's text) and a public, rate-limited event endpoint (views and conversions) with a per-experiment token. Then tables `experiments`, `experiment_variants` and `experiment_events`; Wilson intervals and a two-proportion test with a minimum sample size; pause, stop, conclude and rollback. Installing the script is a change to the website, so it needs your decision. |
| SEO tests by sequential Search Console periods | Can build on the measurement code: a group of changed pages against comparable unchanged pages (difference-in-differences), with the same insufficient-data rule. |
| GA4 (engagement and conversions in results) | Extend the existing Google OAuth flow with the `analytics.readonly` scope on the *same* redirect URI, enable the Analytics Data API in your Cloud project, and pick a property. Until then results are Search Console only. |
| Publishing through Shopify | Section 4, plus write scopes on the Shopify token. (WordPress: implemented, see `docs/WORDPRESS_AUTOMATION.md`.) |
| Scheduled re-measurement | Today "Measure now" runs on demand. It can be added to the existing scheduler loop. |
