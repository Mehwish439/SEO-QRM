# QRM SEO Platform — Phase 1: Repository Audit and Feature-Gap Report

Audited: the uploaded `OpenSEOSuite` repository (v0.1.0), source code only (the bundled `backend/.venv`, `frontend/dist` and
`data/*.db` were ignored). Baseline before any change: **218 backend tests passed, 1 skipped** (Linux, Python 3.12).

## 1. Architecture as found

| Layer | Technology | Notes |
|---|---|---|
| Backend | FastAPI, SQLAlchemy 2, Alembic, pydantic-settings | ~7,000 lines; routers `auth`, `sites`, `crawls`, `tools`, `integrations` under `/api` |
| Database | SQLite default, PostgreSQL via compose | One migration (`0001_initial_schema`), 16 tables |
| Jobs | In-process `asyncio` JobManager + `jobs` table | No Redis/Celery by design (ADR-003); per-user cap; concurrency semaphore |
| Scheduler | `monitoring.scheduler_loop`, 60 s tick over `monitors.next_run` | Runs inside the API process |
| Frontend | React 18, Vite, TypeScript, Tailwind, React Query, Recharts | 21 lazy-loaded pages, `ui.tsx` component kit, light/dark theme |
| Auth | JWT + Argon2id; first account becomes admin; `users.is_admin` | Only two roles: admin / user |
| Isolation | `Site.owner_id`; every site-scoped route calls `get_site_for` / `get_crawl_for` | Verified by existing cross-user tests |
| Security | SSRF guard, body/rate limits, security headers, masked settings | Reviewed in `docs/SECURITY_REVIEW.md` |
| Tests | 219 backend tests, 18 frontend tests | Fixture website with ~50 planted problems |

## 2. Feature status

### 2.1 Already implemented and working (reuse; do not rebuild)

- **Crawler** (`crawler/`): robots.txt, sitemaps, redirects, canonicals, JS rendering (Playwright), SSRF-safe fetcher, URL caps.
- **Audit engine** (`audit/`): 95 rules in four severities, each with explanation and fix; page and site scoring; duplicate and near-duplicate detection (simhash); hreflang; schema validation; orphan/deep pages; broken links/images.
- **Crawl history**: every crawl is stored; `GET /crawls/{id}/compare/{other}` returns score change, added/removed URLs and per-rule issue deltas.
- **Monitoring** (`services/monitoring.py`): uptime, recurring audit with score-drop and new-issue alerts, sitemap diff, metadata diff (title/description/canonical/robots/H1), competitor changes, Search Console keyword movement; alerts table and CSV export.
- **Competitors** (`services/competitors.py`): crawl each competitor, compare measured profiles, term-overlap gaps, content opportunities, PDF report.
- **Keywords**: autocomplete suggestions, clustering, intent, Keyword Planner CSV import, page mapping, cannibalisation.
- **SERP/content**: SERP analysis (SearXNG, Google CSE, Brave, manual URLs), content optimizer, schema generator/validator.
- **Integrations**: Google Search Console (OAuth + CSV import), PageSpeed Insights / local Lighthouse, backlinks (import + live verification), local-SEO citations.
- **Reports**: CSV, XLSX, JSON, PDF audit report, PDF competitor report, XML sitemap.
- **AI layer** (`integrations/ai.py`): 11 grounded tasks (explain issue, prioritise fixes, action plan, titles, meta descriptions, internal links, content gaps, brief, schema, ranking decline, competitor analysis).
- **Security, rate limiting, migrations, Docker/Compose, CI**.

### 2.2 Partially implemented or needs improvement

| Area | What exists | Gap |
|---|---|---|
| **AI providers** | `ollama` and one generic `openai_compatible` provider | **The brief says OpenAI is already integrated; it is not as a named provider.** An OpenAI-compatible URL can be pointed at OpenAI by hand, but there is no OpenAI/Groq/Gemini provider entry, no model list, no per-task selection, no rate-limit/token-limit handling (any non-200 becomes a generic error), and no connection test beyond `GET /models`. AI settings are instance-wide (admin only), not per user. |
| **Secret storage** | Secrets masked on read | Stored **unencrypted** in `settings` (documented in `settings_store.py`). Needs encryption at rest. |
| **Change tracking** | Crawl-to-crawl comparison, metadata monitor | No 7/14/30-day windows, no per-URL change history, no title/heading/content change detection across crawls, no fixed/new/unchanged per-URL issue lists (comparison is per rule count only), no charts. |
| **Duplicate-job prevention** | One active crawl per site; monitors guard re-entry | No generic de-duplication for other job kinds (AI runs, comparisons). |
| **Scheduled audits** | `audit` monitor, default every 168 h | Works; UI offers no 7/14/30-day presets or "run history" view. |
| **Keyword position tracking** | Via Search Console data only | No SERP-based rank tracker (needs a SERP provider key). |
| **Backlinks** | Import + verification of known links | No discovery; no free index exists. Must stay clearly labelled as imported data. |
| **Users/projects** | Users, `owner_id` isolation, admin flag | No projects/teams/members, no role beyond admin. |
| **Dashboard** | Per-site health, issues, alerts | No cross-site aggregate score, no trend charts across crawls, no recommendation or competitor widgets. |
| **Frontend tests** | 18 tests in one file | Thin; new pages need tests. |
| **Branding** | Consistent "OpenSEOSuite" naming | 20+ files reference it (UI, API title, docs, Docker, UA string, SVG assets). |

### 2.3 Missing (needs development)

1. **AI Provider Manager** with OpenAI, Groq and Gemini as first-class providers, encrypted keys, test connection, per-task routing.
2. **AI SEO Agent** that turns audit findings into per-issue records (problem, URL, severity, priority, why, fix, AI suggestion, impact, difficulty).
3. **Recommendations / Action Center** with statuses Pending, In Progress, Applied, Verified, Rejected and verification against later crawls.
4. **Website comparison** of several arbitrary sites side by side (competitor comparison exists but is anchored on one "own" site).
5. **Per-URL change history** and 7/14/30-day comparison views.
6. **Plugin/integration registry**: connect/disconnect, test, status, per-user credentials. Missing integrations: Google Analytics 4, Bing Webmaster Tools, Google Business Profile, WordPress, Shopify, custom webhooks. (GSC and PageSpeed exist but are not surfaced through a registry.)
7. **Core Web Vitals trend per URL** (single-run PageSpeed exists).
8. Mobile-usability checks beyond viewport meta; Core Web Vitals field data requires the PageSpeed/CrUX API.
9. Projects/teams and finer roles.
10. Notifications (e-mail/webhook), already listed in `KNOWN_LIMITATIONS.md`.

## 3. Reuse map

| New requirement | Reuse | Add |
|---|---|---|
| AI Provider Manager | `ai.complete/status`, `Setting`, `masked()` | `ai_providers` package, `AiCredential` table, Fernet encryption |
| AI SEO Agent | `RULES`, `Issue`, `_audit_context`, `ai.build_prompt` | `Recommendation` generation from issues + optional AI text |
| 14-day monitoring | `Crawl`, `Issue`, `Page`, `compare_crawls`, `audit` monitor | `services/history.py` (windowed diff per URL) |
| Competitor/site comparison | `competitors.crawl_profile` | N-site comparison endpoint |
| Plugins | `integrations/gsc.py`, `pagespeed.py` | `plugins/` registry with a base class |
| Action Center | `Issue`, `RULES[...].fix` | `Recommendation` table + verification service |
| Dashboard | `/dashboard`, `Dashboard.tsx`, Recharts | Trend and recommendation widgets |

## 4. Database changes planned (new migrations only; no existing table altered destructively)

- `0002_ai_credentials`: `ai_credentials(id, owner_id, provider, label, encrypted_key, base_url, default_model, created_at)` and `ai_task_routes(owner_id, task, provider, model)`.
- `0003_recommendations`: `recommendations(id, site_id, rule_id, url, status, priority, first_seen_crawl_id, last_seen_crawl_id, verified_crawl_id, ai_suggestion, notes, updated_at)`.
- `0004_page_snapshots`: `page_snapshots(crawl_id, url, title_hash, description_hash, h1, headings_hash, content_hash, ...)` (or derive from `pages`, which already holds these fields — to be confirmed in Phase 5).
- `0005_plugins`: `plugin_connections(id, owner_id, site_id, plugin, status, encrypted_credentials, config, last_tested_at, last_error)`.

## 5. External API dependencies and limits

| Capability | Dependency | Cost / limit |
|---|---|---|
| OpenAI, Groq, Gemini | User-supplied API keys | Billed by provider; Groq and Gemini offer limited free tiers whose terms change |
| Core Web Vitals field data | PageSpeed Insights API key | Free quota, shared anonymous quota is easily exhausted |
| Search Console, GA4, Business Profile | Google Cloud OAuth client owned by the operator | Free; requires app verification for production use |
| Bing Webmaster Tools | Bing API key | Free |
| WordPress | Application password or REST token | Free; read-only first |
| Shopify | Custom-app Admin API token | Free with a store |
| Keyword volumes, backlink discovery, competitor traffic | **None free** | Not implemented as measured data; stay "imported" or "unavailable" |

## 6. Priorities and effort (single developer, rough)

| Phase | Priority | Estimate |
|---|---|---|
| 2 Rebrand | High, low risk | 0.5 day |
| 3 AI Provider Manager | High | 2 days |
| 4 AI SEO Agent | High | 2 days |
| 5 Monitoring and 7/14/30-day history | High | 3 days |
| 6 Website comparison | Medium | 2 days |
| 7 Plugin architecture | Medium | 3 days (+1 day per integration) |
| 8 Recommendations / Action Center | High | 3 days |
| 9 Dashboard, tests, deployment | Medium | 3 days |

## 7. Risks found during the audit

- Windows-built `.venv` and a live `data/seotoolkit.db` with `.secret_key` are inside the uploaded archive. They should not be committed or shipped (the SQLite file may contain credentials and user data).
- Existing database filename `seotoolkit.db` and the `SEO_` environment prefix must stay unchanged so existing data and deployments keep working.
- Provider integrations cannot be verified against live services from this environment (no network access to OpenAI/Groq/Gemini and no keys); they will be tested with mocked HTTP only and labelled accordingly.
