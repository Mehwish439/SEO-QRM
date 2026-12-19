# QRM AI SEO Strategist: architecture assessment and phased plan

Status: Stages 1 and 2 implemented (2026-12-17); Stages 3-5 not started. Written 2026-12-17 after a full inspection of the codebase. Nothing below is implemented yet unless
it is listed under "Exists".

## 1. Architecture assessment

Stack: FastAPI + SQLAlchemy + Alembic (head `0011`, 38 tables), SQLite (PostgreSQL smoke-tested), React/Vite/TypeScript,
background `jobs`, a WordPress companion plugin (QRM SEO Connector 1.1.0). Tests: 771 backend, 153 frontend, all passing.

| Brief phase | Exists (reuse) | Missing or incomplete |
|---|---|---|
| 1 Website understanding | Crawl data (`pages`), SERP intent (`serp/insight.py`), keyword agent "reads the website" for its own run only | **No stored business profile.** Nothing reusable separates crawled facts from AI assumptions |
| 2 Crawler accuracy | `crawler/` (GET fallback, 13 link-status classes, robots, sitemaps, Playwright render), 95 audit rules, `audit/site_health.py`, accuracy reports in `docs/` | Image byte sizes, mobile signals and the "JS-rendered content missing" check need auditing against the brief. Per-issue `confidence` is not stored everywhere. Crawler plan steps 7–9 are still **not approved** |
| 3 GSC / SearXNG | GSC datasets query_page/page/country/device/appearance, `/imc/` scoping (`services/site_scope.py`), URL Inspection; SearXNG SERP reports labelled "not verified Google rankings" | GSC connection is **revoked** (needs your sign-in). No query×country / query×device dataset. Observed SERP position is not exposed consistently as "observed" in every UI |
| 4 Keyword research | `api/keyword_agent.py` (Google Ads volume/competition only, labelled difficulty estimate), `keywords/insights.py`, Google Trends datasource, GSC opportunities in `optimization/opportunities.py` | **Location is fixed to Chicago/English.** Near-page-one, low-CTR, declining and no-target-page signals live in three modules and are not merged into one keyword list with an opportunity score |
| 5 Strategy engine | `services/growth_plan.py` (structured plan from measured data), `optimization/opportunities.py` (impact estimate + confidence), `services/gap_report.py`, `services/actions.py` | No single ranked action plan scored by expected value that uses business relevance, conversion relevance and risk. Plan items are not linked to the approval/publish workflow |
| 6 On-page AI | `optimization/optimizer.py` (A/B/C variations), `wordpress/recommend.py`, `serp/improve.py`, `services/page_report.py`; fact-sheet number filtering in `keywords/insights.py` | Model and **prompt version are not stored** on recommendations (only `ai_provider`). No "best variation + why" field. Brand-voice and fact preservation are not checked by rules after generation |
| 7 Plugin native SEO | Plugin 1.1: SEO read/write via Yoast/Rank Math/AIOSEO bridges, Elementor read/patch/restore | **No native QRM metadata or head output** (title, description, canonical, robots, OG, Twitter, schema) and no conflict detection |
| 8 Publishing | Approval per version, backup, conflict detection, verification, rollback, Elementor heading/text/icon-list, media alt; individual publish default (done yesterday) | Internal links, schema, canonical/robots without an SEO plugin, text-editor paragraphs in all widget shapes |
| 9 Accuracy testing | `tests/fixture_site.py` (planted-problem site), manual accuracy reports | **No benchmark module**: no labelled dataset, no precision/recall/F1 runs, no recommendation-quality records or human review |
| 10 Monitoring | `wordpress/followup.py` day 10/28/90, live-value check, GSC/GA4/indexing/audit, AI report, rollback stops monitoring | "Not indexed, so rankings can't be assessed yet" is not applied to the outcome. No auto-revert (correct, keep) |
| 11 Dashboard | `pages/Dashboard.tsx` (health, GSC metrics), WordPress tabs: Change history, SEO monitoring | No compact view combining strategy, keyword opportunities, publishing and monitoring |
| 12 AI providers | Ollama, Groq, Gemini, OpenAI, OpenAI-compatible and **Claude already supported**; per-task routing; privacy check before external calls | No fallback by design (an error is reported, no other provider is tried). JSON validation varies by task |
| 13/14 Testing, deployment | Strong existing suite; Alembic; staging run done for Elementor | Benchmarks (phase 9) and a written staging procedure for plugin 1.2 |

### Defects found during inspection
1. Keyword research is fixed to Chicago/English. That is wrong for other projects and conflicts with the "no hard-coding" rule.
2. Recommendations don't record the model or prompt version, so their quality can't be compared later.
3. Monitoring outcomes ignore indexing state.
4. `PROJECT_STATUS.md` is out of date: it still lists URL Inspection and Google Trends as not implemented.

## 2. Phased plan

Each stage ends with: tests (full backend + frontend), a fingerprint of the live database (unchanged), a report, then a stop for your review.
Nothing is published and no live WordPress site is changed at any stage.

### Stage 1: Foundations (brief phases 1, 12, part of 6)
- **Migration 0012 (additive only), after a backup of the live database:**
  - New tables: `site_profiles`, `ai_runs` (provider, model, prompt version, task, input hash, validation result), `benchmark_sets`, `benchmark_labels`, `benchmark_runs`.
  - New nullable columns on `opt_changes`: `ai_model`, `prompt_version`, `ai_run_id`.
  - Nothing is dropped or renamed. I'll check that downgrade works.
- **Website knowledge profile:** built from crawl data (services from headings and nav, locations from address/schema/text, main service pages from links and depth, existing GSC queries) plus an AI summary. Every field is tagged `fact` (with source URL and quote) or `assumption`, and you can edit or confirm it. The keyword research, strategy and recommendation prompts reuse it.
- **AI runs:** every AI call goes through one recorder that stores the model and prompt version and validates JSON output. Fallback is opt-in per task, and only to providers that pass the same privacy check.

### Stage 2: Keyword research and strategy (brief phases 3, 4, 5)
- Keyword research takes its location and language from the profile, which removes the Chicago default.
- One merged keyword table:
  - Search Console signals: near page one, low CTR, declining.
  - SearXNG observed positions, labelled "observed".
  - Google Ads volume and competition, shown only when Ads returns them.
  - Trends, competitor gaps and the "no suitable target page" check.
- Each keyword gets an opportunity score that states its inputs. Volume is never filled in.
- One ranked action plan, built on the existing growth plan and opportunities modules. The eight categories in your brief score by expected value × confidence ÷ risk. Every item states what, why, evidence, keyword, page, expected benefit (labelled estimate), risk and how it will be measured. Each item links to "Generate change", which feeds the existing approval workflow.

### Stage 3: On-page generation and plugin 1.2 (brief phases 6, 7, 8)
- **Rule checks after generation:**
  - Keyword stuffing and repetition limits.
  - No new numbers or claims missing from the profile or the page.
  - Existing links and facts kept.
  - "Best variation + reason" stored with each recommendation.
- **Plugin 1.2.0, the same plugin (no second plugin):**
  - Native QRM post meta for title, description, canonical, robots, OG, Twitter and JSON-LD, on the homepage, pages, posts and custom post types.
  - Head output only where a QRM value exists.
  - Detects Yoast, Rank Math, AIOSEO, SEOPress and theme-printed tags, and doesn't output a tag that is already printed. Conflicts are reported in the REST response.
  - Existing 1.1 endpoints unchanged.
- **New publish targets:** native SEO fields, schema, internal links (Elementor text and classic content), and more text-editor shapes. Unsupported elements show their reason. Each target gets backup, conflict detection, verification and rollback tests.
- **Staging:** run the full end-to-end test on the scratch WordPress, on Elementor 3.33 as well as 4.4. I'll also write `docs/STAGING_PLUGIN_1.2.md`.

### Stage 4: Accuracy and quality benchmarks (brief phase 9)
- **Crawler benchmark:**
  - A labelled set: the planted-problem fixture site plus pages you label by hand.
  - The runner compares crawler output to the labels and reports precision, recall, F1, false positives/negatives and unverified results per rule.
  - No accuracy percentage is shown until labels exist.
- **Recommendation benchmark:**
  - Rule-based checks: grounding, duplicates, unsupported claims, length and keyword relevance.
  - Your accept/reject decisions, recorded with model and prompt version.
  - Optional LLM review, labelled as such and never the only signal.
- Read-only: the benchmark code can't call the publishing code (enforced by a test).

### Stage 5: Monitoring and dashboard (brief phases 10, 11)
- **Monitoring:** if the page isn't indexed, the outcome becomes "Not indexed: rankings can't be assessed yet", and a not-indexed page's ranking results are left out. No auto-revert.
- **Dashboard:** six compact sections (health, Google performance, keyword opportunities, strategy, publishing, monitoring), built from the endpoints above, with short figures and links, not AI paragraphs.
- Update `PROJECT_STATUS.md` and `KNOWN_LIMITATIONS.md`.

## 3. Decisions needed before starting
1. Approve migration 0012 (additive, backup first).
2. AI fallback: opt-in per task (recommended), or keep "no fallback".
3. Plugin 1.2 when another SEO plugin is active: QRM stores values but doesn't print tags that plugin already prints, and reports the conflict (recommended).
4. Crawler steps 7–9 from the earlier crawl-scope plan: still not approved. Stage 1–5 work avoids them unless you approve them.

## 4. Blockers outside the code
- Search Console must be reconnected (your browser sign-in) before any GSC-based result is real.
- IMC has no GA4 tag.
- Google Ads API access (developer token + customer ID) decides whether volume is available at all. Without it, volume shows as "Not available".

## 5. Stage 1 implementation record (2026-12-17)

- Migration `0012` (additive): tables `ai_runs`, `ai_task_fallbacks`, `site_profiles`; nullable columns `opt_changes.ai_model`,
  `prompt_version`, `ai_run_uid`. Benchmark tables were moved to Stage 4 (not needed yet). Applied to the live database; all 38
  existing tables compared before/after (row counts and content hashes): unchanged.
- AI run records: `app/ai_providers/runs.py`, hooked into `integrations.ai.complete` (every AI call in the app goes through it).
  Prompt versions: `runs.PROMPT_VERSIONS` (increase a task's number when its prompt changes). API: `GET /api/ai/runs`,
  `GET /api/ai/runs/{run_uid}`. UI: AI Providers → AI run log.
- Optional fallback: `AiTaskFallback`, `manager.set_fallback` / `_attach_fallback`; off by default; same privacy check; never used
  for an explicitly chosen provider or for configuration errors. API: `GET /api/ai/fallbacks`, `PUT /api/ai/fallbacks/{task}`.
  UI: AI Providers → Fallback provider per task.
- Knowledge profile: `app/services/site_profile.py`, API `app/api/site_profile.py` (`GET/PUT /api/sites/{id}/profile`,
  `POST /api/sites/{id}/profile/build`, `GET /api/sites/{id}/profile/versions/{v}`), UI page "Business Profile" (`/profile`).
  `site_profile.for_prompt()` is the helper Stage 2 will use in keyword research, the strategy and recommendations; Stage 1
  does not change any existing prompt.

## 6. Stage 2 implementation record (2026-12-17)

No database migration (head stays 0012). New: `services/market.py` (each project's country, language and optional Google Ads
location, stored in the settings table under a key that includes the project's creation time), `keywords/strategy.py` (six intent
classes, keyword-to-page mapping, explainable opportunity score, opportunity categories, ranked plan), `pages/SeoStrategy.tsx`.
Extended: `api/keyword_agent.py` (research run uses the market, the Business Profile, the project's path scope, validated and
versioned AI prompts, and stores `market`, `opportunities`, `strategy`, `intent_classes` in the report; endpoints
`/sites/{id}/market`, `/market/locations`, `/seo-strategy`, `/data-sources`), `serp/insight.py` and `keywords/research.py` (project
places instead of a fixed city), `integrations/keyword_data.py` (Chicago constant removed; source line names the real market),
`ai_providers/runs.py` (per-prompt versions: keyword_seeds, keyword_intent, keyword_wording, keyword_summary), `site_scope.matcher`.
Nothing in Stage 2 writes to WordPress, edits pages, changes approval statuses or marks anything applied; the strategy endpoints are
read-only (GET). Tests: `backend/tests/test_stage2.py`, `frontend/src/test/seoStrategy.test.tsx`.
