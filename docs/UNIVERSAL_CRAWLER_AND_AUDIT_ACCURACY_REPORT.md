# Universal crawler scope and audit accuracy

**Date:** 2026-12-16
**Status:** investigation only. No source code, project configuration, crawl record, score or website was changed.

**Evidence used:**
1. Read-only queries on the production database (`mode=ro`).
2. Source code tracing.
3. A controlled experiment: five projects crawled at the same time by the platform's real crawler, against a local multi-host fixture, on a brand-new scratch database (section 5).
4. The existing automated test suite (section 13).

Related report: `docs/IMC_CRAWL_SCOPE_AUDIT.md`, which covers the production IMC case in detail.

---

## Executive summary

| Website structure | Today | Evidence |
|---|---|---|
| Root domain | Works | experiment project A, production QRM/CIF crawls |
| Different domains (isolation) | Works | experiment project E; separate records per project |
| Subdomain (default) | Works: parent and sibling subdomains are not crawled | experiment project C |
| `www` and non-`www` | **Partly.** Both hosts are accepted as one site, but when the site does not redirect, every page is crawled twice | experiment A: 24 `www.` copies |
| Subdirectory (`/imc/`, `/blog/`) | **Broken.** The path is ignored | production IMC: 80 of 82 pages are root pages. Experiment B: 4 of 50 pages in scope |
| Subdomain + directory | **Broken** (same cause) | experiment D: 3 of 6 pages in scope |
| Directory boundary (`/imc/` vs `/imc-old/`) | **Broken** | experiment B crawled `/imc-old/`; D crawled `/products-old/` |
| "Include subdomains" option | All-or-nothing: from `blog.` it includes the parent and every sibling | unit probe |
| JavaScript-rendered sites | **Not available** in this installation: Playwright is not installed, and asking for rendering fails the crawl | `import playwright` fails |

**One root cause explains every confirmed scope defect.** `Scope.contains` in `app/crawler/urls.py` compares the hostname only. It ignores the path, scheme and port. Every route into the crawl queue relies on it:

- links;
- sitemap entries;
- canonical tags;
- hreflang;
- redirects.

So any URL on the same host is crawled, audited, scored and turned into recommendations.

**Project data is isolated correctly.** Crawl, page, issue and recommendation records always belong to the right project (`site_id`/`crawl_id`). What is wrong is the content of a path-scoped project's crawl, not mixing between projects.

---

## 1. Existing crawler architecture

```
Project (sites.url, crawl_config)
  → api/crawls.create_crawl → api/sites.start_crawl   (one active crawl per project/target, 409 otherwise)
  → jobs.start (background; ≤3 jobs at once, ≤8 per user)
  → crawler/engine.Crawler.run
      robots_for(start)            robots.txt from {scheme}://{host}/robots.txt (cached per origin)
      discover_sitemaps            sitemaps listed in robots.txt, else {origin}/sitemap.xml and /sitemap_index.xml
      enqueue(start)               ─┐
      _worker → _process(url)       │  every enqueue goes through enqueue():
         fetch (no redirect follow) │    dedupe (exact normalised URL), max_depth, include/exclude patterns,
         redirect → enqueue target  │    max_urls
         parse_html (<a href>)      │  but scope is checked by the caller with in_scope() = Scope.contains
         links → enqueue if in_scope│
         canonical / hreflang → enqueue if in_scope
      sitemap URLs → enqueue if in_scope (after the link crawl)
      _verify_deferred (slow re-check of timeouts/429/5xx), external link checks, image checks
  → audit/analysis.analyse_crawl   (issues, inlinks, orphans, duplicates, sitemap checks, v1 score, Site Health v2)
  → services/agent.sync_recommendations (recommendations from this crawl's issues, per site_id)
```

| Component | File | Scope-related behaviour |
|---|---|---|
| URL normalisation | `crawler/urls.py: normalize_url` | Lower-cases scheme and host, drops default ports and fragments, resolves `.`/`..`, normalises percent-escapes (RFC 3986). Keeps path case, trailing slashes and query strings as given. Caps URL length at 2,000 characters |
| Scope | `crawler/urls.py: Scope.contains` | `strip_www(host) == strip_www(start host)`. Optionally the whole registrable domain. **No path, scheme or port check** |
| Queue gate | `crawler/engine.py: enqueue` | Dedupe, `max_depth` (default 15), include/exclude patterns, `max_urls` (default 500, hard limit 200,000). It does **not** check scope itself: each caller must |
| Redirects | `engine._process` | One hop per fetch. The target is enqueued if in scope, otherwise recorded as an external redirect. A start URL redirecting to another host adds that host to `extra_hosts` |
| External links | `engine._process` | Recorded with `is_internal = False` and never followed. Optionally status-checked (`check_external_links`) |
| Robots | `crawler/robots.py`, `engine.robots_for` | Per origin. Respected by default. Blocked URLs are stored as blocked, never as checked |
| Sitemaps | `crawler/sitemaps.py: discover_sitemaps` | From robots.txt, or the origin's default locations. Indexes are followed, with XXE-safe parsing and size limits. **Never looks under a project path** |
| Parsing | `crawler/parser.py` | Links from `<a href>` only, honouring `<base href>` and `rel=nofollow` |
| JS rendering | `crawler/render.py` | Optional Playwright renderer. Not installed here |
| Analysis | `audit/analysis.py` | Uses everything the crawl stored. No scope filter of its own |

**Is there a central scope engine?** Partly. `Scope` is a single class, but it knows only hostnames, and the decision to call it is spread across six call sites in `engine.py`. `enqueue()`, the one place every URL passes through, does not check scope.

---

## 2. Supported website structures (verified)

- **Root domains:** crawl correctly within the host (production QRM and CIF crawls; experiment A).
- **Different domains:** a link or redirect to another domain is recorded but never crawled. In experiment A, `/redirect-out` (301 to `anotherbusiness.test`) was recorded and not followed.
- **Subdomains, by default:** in experiment C, links from `blog.` to the parent and to `shop.` were not crawled, and the crawl held 2 of 2 pages in scope.
- **Robots.txt:** `/private/` was blocked on both hosts in experiment A and stored as blocked, not as checked.
- **Redirect loops and chains:** handled. URLs are deduplicated, so a loop cannot repeat. Link checks use `fetch_following` (up to 10 hops, with loop detection).
- **Fragments:** dropped. **Default ports:** dropped. **Host case:** lower-cased. **Percent-encoding:** normalised.
- **Sitemap indexes and multiple sitemaps:** followed, up to the file and URL limits.
- **Infinite URL spaces:** bounded by `max_depth` and `max_urls`. In experiment A, a calendar generating `?page=n+1` stopped at depth 15 (28 pages across both hosts).
- **WordPress at the root, and Shopify or custom sites:** crawled as ordinary HTML. Nothing in the crawler assumes WordPress.

## 3. Unsupported or partly supported structures

| Structure | Status | Why |
|---|---|---|
| Subdirectory projects (`/imc/`, `/blog/`, `/services/healthcare/`) | Broken | Path ignored (section 4) |
| Subdomain + directory (`shop.example.com/products/`) | Broken | Same cause |
| `www` / non-`www` when the site serves both without redirecting | Duplicated | Both hosts are in scope and nothing picks one, so every page is crawled twice and duplicate-content issues are inflated |
| `http` / `https` both reachable | Possible duplicates | Scheme is not part of scope. An `http://` link to a site that answers 200 on http is crawled as a separate page |
| Ports | Not enforced | `https://example.com:8443/` counts as the same site as `https://example.com/` |
| Multilingual prefix projects (`/en/`) | Leaks | hreflang links to `/fr/` are in scope (host only) and are crawled |
| Selected subdomains (for example `blog.` and `shop.` only) | Not offered | `include_subdomains` means the entire registrable domain, parent included |
| JavaScript-rendered navigation | Not available | Playwright is not installed. With `render_js` on, the crawl fails with a clear error |
| Links not in `<a href>` (JS click handlers, `<area>`, `data-href`) | Not discovered | The parser reads `<a>` only |
| Faceted or query-parameter traps | Bounded, not prevented | No parameter normalisation or per-pattern budget. They consume the page budget until depth or `max_urls` stops them |

---

## 4. Confirmed crawl-scope defects

| # | Defect | Where URLs enter the queue | Confirmed by |
|---|---|---|---|
| D1 | **Path ignored by scope** | `urls.py: Scope.contains`, used by every route below | Production IMC; experiments B and D; unit probe (`/imc/` start accepts `/`, `/imc-old/`) |
| D2 | **Sitemap seeding leaks**: root sitemap URLs are crawled as project pages | `engine.run`: `for loc in self.sitemap.urls: if … in_scope(loc): enqueue(loc, None, "sitemap")` | Production IMC: 58 QRM pages. B: `/root-only/`. D: `/about-shop/`, `/products-old/` |
| D3 | **Link discovery leaks** to the root and siblings on the same host | `engine._process`: `is_internal = self.in_scope(target)` then `enqueue` | Production IMC: 22 QRM pages. B: `/`, `/About/`. D: `/cart/` |
| D4 | **Canonical tags leak** | `engine._process`: `if parsed.canonical … in_scope(...): enqueue(..., "canonical")` | B: `/imc/services/` canonical to `/about/`, which was crawled (`found_via=canonical`) |
| D5 | **Redirects leak** | `engine._process`: `if self.in_scope(res.redirect_to): enqueue(..., "redirect")` | B: `/imc/contact/` 301 to `/contact/`, which was crawled (`found_via=redirect`) |
| D6 | **Directory boundary**: `/imc/` vs `/imc-old/` | consequence of D1 | B: `/imc-old/`. D: `/products-old/` |
| D7 | **The project's own sitemap is never found** | `sitemaps.py: discover_sitemaps` (robots.txt or origin defaults only) | B: the IMC-only page `/imc/hidden/`, listed in `/imc/wp-sitemap.xml`, was not found. Production IMC: no `/imc/` sitemap requested |
| D8 | **`www` duplicates** when both hosts answer 200 | `strip_www` in `Scope`, with no canonical-host choice | A: 24 `www.` pages crawled alongside the same apex pages |
| D9 | **Start URL redirecting out of its path is not detected** | `engine._process`: `extra_hosts` logic is host-based | Code trace. Not triggered in production (`/imc` goes to `/imc/`) |
| D10 | **`include_subdomains` is too broad** | `Scope.contains`: whole registrable domain | Unit probe: from `blog.example.com` it accepts `example.com` and `shop.example.com` |

**Potential risks (not observed in production data):**
- Scheme and port are not part of scope (D8-like duplicates).
- hreflang leaks for language-prefix projects.
- Query-parameter traps consume the page budget.

## 5. Actual incorrect URLs and examples

### Production (read-only)

**IMC (site 3, crawl #10), start URL `https://qualityresource.net/imc`:**
- 80 of 82 pages are outside `/imc/`, for example:
  - `https://qualityresource.net/`
  - `/about-us/`, `/free-quote/`, `/blog/`
  - `/ppc-management-services/google-ads-services-2/`
  - 21 blog posts
  - 11 URLs answering 404
- 626 of 639 issues and 626 of 639 recommendations are for those pages.
- Scores: v1 74.5 and Site Health v2 63.0, over 66 scored pages, only 1 of them IMC.

**Other production crawls:**
- QRM crawls #1, #3 and #4 contain no `/imc` pages or links.
- The CIF crawl (#5) and the competitor crawls are root-domain crawls, unaffected by D1–D7.

### Controlled experiment (scratch database, local fixture, all projects crawled at the same time)

The five projects ran on one local port, with hosts mapped to 127.0.0.1 inside the experiment process only. Crawl settings: max 80 URLs, depth 15, robots respected. Script: `scratchpad/scope/scope_experiment.py`; results: `scope_results.json`.

| Project | Start URL | Pages | In intended scope | Issues (outside scope) | Recommendations (outside scope) | Notes |
|---|---|---|---|---|---|---|
| A root | `example.test/` | 51 | 27 apex pages, plus 24 `www.` duplicates | 549 (262 on `www.` copies) | 549 (262) | D8. The calendar trap stopped at depth 15 |
| B subdirectory | `example.test/imc` | 50 | **4** | 528 (**517**) | 528 (**517**) | D1–D7: root, `/imc-old/`, a canonical to `/about/`, a redirect to `/contact/`, the sitemap's `/root-only/`. The IMC-only sitemap page was missed |
| C subdomain | `blog.example.test/` | 2 | 2 | 15 (0) | 15 (0) | Parent and sibling links correctly not crawled |
| D subdomain + directory | `shop.example.test/products` | 6 | **3** | 36 (21) | 36 (21) | `/cart/`, `/products-old/`, the sitemap's `/about-shop/` |
| E other domain | `anotherbusiness.test/` | 2 | 2 | 14 (0) | 14 (0) | Isolated. A's external redirect into E was not followed |

Notes on how to read the table:
- For project A, `www.` pages are counted as outside the intended scope because they duplicate apex pages. They are inside the crawler's own scope.
- Project B's scores (v1 68.0, Site Health v2 72.5, over 43 scored pages) are effectively the root site's.

## 6. Multi-project isolation findings

| Check | Result |
|---|---|
| Independent crawl records | Yes: each crawl row has its project's `site_id`, and competitor crawls carry `competitor_id` |
| Independent page inventories | Yes by record (`pages.crawl_id`). **No by content** for path-scoped projects (D1–D7) |
| Issues belong to the right project | Yes by record (`issues.crawl_id`). Contaminated by content for path-scoped projects |
| Recommendations reference the right project | Yes by record. `sync_recommendations` reads only the project's own crawl issues. Contaminated by content for path-scoped projects |
| Scores use only the project's data | They use only the project's crawl, which for path-scoped projects contains another site's pages |
| Sitemap records leak between projects | Not between records, but a path-scoped project stores the root site's sitemap as its own (D2, D7) |
| Concurrent crawls | Five projects queued together completed without interfering (the job runner runs up to 3 at a time) |
| Duplicate crawl prevention | One queued or running crawl per project and target (HTTP 409 otherwise) |
| AI recommendations | Built from the project's own crawl (`latest_crawl` excludes competitor crawls), so they inherit the contamination for path-scoped projects |

**Shared-domain features outside the crawler (risks):**
- **SERP "own result":** `serp/insight.is_own` matches by registrable domain. For IMC, QRM pages ranking in search results count as IMC's own results. For a subdomain project, the parent and sibling subdomains count too.
- **Keyword seeds:** `keyword_agent.py` takes seeds from the latest crawl's titles, so contaminated crawls give contaminated seeds.
- **Search Console:** the property is chosen by the user, and rows are not filtered by page path. A domain property chosen for a subdirectory or subdomain project would show the whole domain's data. IMC has no property set yet.

## 7. SEO audit accuracy findings

All issue rules evaluate only pages the crawl actually fetched. Each issue stores the affected URL and the evidence. Unverified fetches (timeouts, 429, 5xx) are re-checked and never reported as broken, and blocked URLs are not counted as checked. The remaining problems are inherited scope errors plus two scope-sensitive rules:

| Module | Correctly scoped? | Finding |
|---|---|---|
| Technical audit, metadata, titles and descriptions, headings, content, images, schema | Per page, yes | The checks are accurate for the page fetched, but for path-scoped projects most fetched pages belong to another site |
| Broken internal links | Inherits D1/D3 | Links to the root site count as internal. In production IMC, 41 broken internal links all come from QRM pages |
| Internal linking, orphans, inlinks | Inherits D1/D2 | `orphan_page` flags pages that only an out-of-scope sitemap knew about. Inlink counts include another site's links |
| **`not_in_sitemap`** | **Defect** | Fires whenever any sitemap has URLs (`analysis.py`, `sitemap_has_urls and not p.in_sitemap`), even when that sitemap belongs to another site. Confirmed false on production IMC `/imc/`. 35 instances in experiment B |
| **Sitemap analysis** (`sitemap_missing`, `sitemap_not_in_robots`, `sitemap_non_indexable`, coverage) | **Defect for path projects** | Judged on the root site's sitemap. A subdirectory site with its own sitemap is reported on someone else's file |
| Duplicate content, titles, descriptions | Inflated by D8 | `www` copies are counted as duplicates of every page. The duplication is real (the site serves both hosts), but it is reported per page instead of once as a host issue |
| Robots.txt analysis | Correct | robots.txt is host-wide by standard (RFC 9309) |
| HSTS, `http_version` and `host_variant` site checks | Correct | They describe the host |
| Score (v1 and Site Health v2) | Inherits | Calculated from the crawl's pages, so it is wrong for path-scoped projects |
| AI SEO recommendations | Inherits | Built from the project's own crawl and issues |
| Competitor analysis | Unaffected | Competitors are root domains crawled into their own records. Comparisons use competitor crawls only |

**Answers to the six checks per issue:**
1. The affected URL exists: yes.
2. It was crawled: yes.
3. Real evidence: yes.
4. Not a false positive: false positives are `not_in_sitemap` and the sitemap checks for path projects, plus everything on out-of-scope pages.
5. Correct project: correct record, wrong content for path projects.
6. Duplicated incorrectly: inflated by D8.

## 8. WordPress integration findings

| Check | Finding |
|---|---|
| Root installs | Supported (`wordpress/client.normalize_base`) |
| Subdirectory installs | **WordPress Automation:** supported (the path is kept; covered by `test_wordpress.py`). **Integrations connector:** fixed in the codebase on 2026-12-16 to keep the path (`tests/test_wordpress_connector.py`); not yet deployed |
| REST base detection | `/wp-json/` with fallback to `?rest_route=`. Both keep the sub-directory (tested) |
| Pages and posts retrieval | Paginated with `X-WP-TotalPages`, edit context, with fallback to published-only |
| Mapping WordPress URLs to crawled URLs | By normalised URL (`optimizer.latest_page`), against the project's latest crawl. For a path project, the crawl may hold another site's pages, but a match still needs the exact URL, so nothing maps wrongly |
| Internal links inside WordPress content | **Defect (low):** `wordpress/content.analyse` treats any link on the same host as internal (host only, `content.py:116`). For a subdirectory install, links to the root site count as internal |
| Other WordPress on the same domain | Each connection stores its own base URL. Verified live (unauthenticated): `qualityresource.net/wp-json/` and `/imc/wp-json/` are different installs. IMC has no Automation connection |
| Canonical consistency | Not checked between WordPress and the crawl. A WordPress page whose canonical points outside the install is not flagged specially |

## 9. Performance and reliability findings

| Area | Finding |
|---|---|
| Depth and page limits | `max_depth` 15 (up to 100); `max_urls` 500 by default, capped by `crawl_max_urls_hard_limit` = 200,000 |
| Timeouts and retries | Per-request timeout of 20 s (2–120 s) and 2 retries (up to 5) with exponential backoff. 429 `Retry-After` honoured up to 30 s. Body size capped (`crawl_max_body_mb`), with a minimum transfer-rate deadline |
| Rate limiting | A minimum delay per host (`delay_ms`, default 200 ms), raised by robots `Crawl-delay`. Concurrency 5 (1–32) |
| Temporary failures | Timeouts, 403, 429 and 5xx are deferred and re-checked slowly before being reported (`_verify_deferred`) |
| Memory | URL sets (`depths`, `found_via`, the sitemap map up to `max(4 × max_urls, 5000)`) are held in memory. Pages are written in batches of 40. At 200,000 URLs this is hundreds of MB, and analysis then loads page data per crawl. Acceptable at the defaults; the hard limit is high for one process |
| Database | Indexes exist on (crawl_id, url), (crawl_id, status), links (crawl_id, target/internal) and issues (crawl_id, rule). `optimizer.latest_page` scans every HTML page of the crawl in Python for each lookup (O(n) per call), which would be slow on large crawls |
| Duplicate crawls | Prevented per project and target (409) |
| Interruption | On restart, queued or running crawls are marked failed ("Interrupted by a server restart"). Stored pages are kept, but **there is no resume**: a new crawl starts from scratch |
| Jobs | Up to 3 at once per server and 8 per user |
| Infinite spaces | Bounded only by depth and page limits. There is no per-pattern or query-parameter budget |

---

## 10. Proposed universal architecture

### A. One scope object, created from the project URL

Proposed as `crawler/scope.py`, replacing `Scope` in `urls.py`:

```
CrawlScope
  origin_scheme      https (http accepted as a redirect source only)
  hosts              {canonical host} + {www/non-www twin}, decided from a redirect probe at crawl start
  port               the start port (default ports normalised away)
  path_prefix        the directory of the start URL: "/" | "/imc/" | "/services/healthcare/"
  extra_hosts        explicitly approved hosts (opt-in list, replacing all-or-nothing include_subdomains)
  include / exclude  existing user patterns
  classify(url) -> "in_scope" | "external" | "same_host_out_of_scope" | "excluded" | "robots_blocked"
```

Rules:

1. **Path boundary.** A URL is in scope only if its path equals the prefix without the trailing slash (`/imc`) or starts with the prefix (`/imc/…`). Comparison is segment-based, so `/imc-old/` and `/imcfoo` are out.
   - A root prefix (`/`) keeps today's behaviour exactly.
   - **Deriving the prefix:** an entered URL without a trailing slash (`/imc`) is treated as the directory `/imc/` when it redirects there, which WordPress does. If it does not redirect, the user's entry is used as a directory, so `/services/healthcare` covers `/services/healthcare/…`.
2. **Host.** Exact host plus its `www` twin. When one twin redirects to the other, the target becomes canonical and the other is crawled once only, as a redirect. When both answer 200, keep the canonical one (the start host) and report one host-level duplicate issue instead of crawling the copy.
3. **Scheme and port.** `http://` URLs on the canonical host are treated as redirect sources and not crawled as separate pages. A different port is a different site.
4. **One gate.** `enqueue()` calls `scope.classify()` itself. Every route must pass it: the start URL, links, redirects, canonical, hreflang and sitemap. Callers no longer decide.
5. **Redirects.** A redirect target outside scope is recorded with its destination and never followed. A start URL that redirects outside its own scope fails clearly ("the start URL redirects to X, outside this project") instead of widening the scope. A different-host redirect at the start is only accepted when the target is the `www` twin.
6. **Canonical and hreflang outside scope.** Recorded as a reference and reported where relevant (for example "canonical points outside the project"), never crawled.
7. **Sitemaps.**
   - Discover from robots.txt, from the origin defaults, and from the project prefix: `{prefix}sitemap.xml`, `{prefix}sitemap_index.xml`, `{prefix}wp-sitemap.xml`.
   - Keep only in-scope entries. Count out-of-scope entries as "outside project scope" (informational).
   - A sitemap is "the project's sitemap" only if it contains in-scope URLs.
8. **Duplicate normalisation.** Keep today's RFC 3986 normalisation. Optionally strip common tracking parameters (`utm_*`, `gclid`, `fbclid`) when queuing, while still recording the original link. Path case stays significant (servers differ); duplicates are reported by content hash as today.
9. **Budgets.** Add an optional per-path-pattern and query-parameter budget to stop facet and calendar traps early.

### B. Analysis that respects scope
- Sitemap-based rules (`not_in_sitemap`, `orphan_page` via sitemap, `sitemap_missing`, coverage) use only sitemaps that contain in-scope URLs.
- Links to the same host but out of scope get their own category: not internal, not orphan inputs, not internal broken links. Their status can be checked like external links.
- Report a single `www`/scheme duplicate as one host-level issue.

### C. Path-aware ownership elsewhere
- `serp/insight.is_own`, keyword seeding and WordPress content link classification should use the project scope (host plus prefix), not the registrable domain.
- Show a warning when a domain-wide Search Console property is linked to a path or subdomain project.

### D. Transparency
- Store the resolved scope (`hosts`, `path_prefix`, canonical host) in `crawl.stats.scope`, and show it on the crawl and audit pages.

## 11. Required code changes and affected files

| Change | Files |
|---|---|
| New `CrawlScope`, with the old `Scope` kept as a thin wrapper for root projects | `app/crawler/urls.py` (or a new `app/crawler/scope.py`) |
| Single gate in `enqueue`; classify links, redirects, canonical, hreflang and sitemap; start-URL redirect handling; `www` twin handling | `app/crawler/engine.py` |
| Prefix sitemap discovery; out-of-scope entry accounting | `app/crawler/sitemaps.py` |
| Scope-aware sitemap rules and the out-of-scope link category | `app/audit/analysis.py`, `app/audit/rules.py` (new informational rules), `app/crawler/linkstatus.py` (category) |
| Path-aware ownership | `app/serp/insight.py`, `app/api/tools.py`, `app/api/keyword_agent.py`, `app/wordpress/content.py` |
| Scope shown in the UI | `frontend/src/pages/Audit.tsx`, `frontend/src/pages/Crawler.tsx` (read-only display) |
| `CrawlConfig`: optional `allowed_hosts` list replacing `include_subdomains` (kept for backward compatibility); optional parameter budget | `app/crawler/engine.py` (config model) |

No database schema change is needed: the scope lives in `crawl.config` and `crawl.stats`, which are JSON.

## 12. Regression test plan

All tests use local fixtures (multi-host via Host header, as in section 5). No live site.

| # | Area | Test |
|---|---|---|
| 1 | Root domain | Same pages, issues and score as before the change (golden comparison on the existing fixture site) |
| 2 | `www` / non-`www` | Twin redirects to apex: crawled once. Both answer 200: one copy, one host-level issue. Start on `www`: works |
| 3 | Subdomain | `blog.` crawl excludes the parent and siblings. The optional allowed-hosts list includes only the listed hosts |
| 4 | Subdirectory | `/imc` start: only `/imc` and `/imc/…` stored. Root links, sitemap entries, canonical and redirects are excluded and recorded |
| 5 | Nested directory | `/services/healthcare/` excludes `/services/` and `/services/other/` |
| 6 | Subdomain + directory | `shop.example.com/products/` excludes `/cart/` and `/products-old/` |
| 7 | Independent domains | No crawl of another domain through links or redirects |
| 8 | Path boundary | `/imc/` vs `/imc-old/`, `/imcfoo`, `/IMC/` (case-sensitive path), `/imc` (exact) and encoded `/imc%2F` |
| 9 | External redirect | Recorded with its destination, not followed. The start URL redirecting out of scope fails clearly |
| 10 | Canonical | An out-of-scope canonical is recorded and reported, not crawled |
| 11 | Sitemap scope | The prefix sitemap is found. Root sitemap entries are counted as out of scope. `not_in_sitemap` only uses the project's sitemap |
| 12 | Robots | Root robots.txt rules apply to the prefix. A blocked prefix gives a clear error |
| 13 | Normalisation | Fragments, default ports, percent-escapes, `.`/`..`, tracking parameters (if adopted) |
| 14 | Duplicates | `www` copy and query-parameter variants are counted correctly |
| 15 | Multi-project isolation | Projects A–E crawled at the same time. Each project's pages, issues, recommendations, sitemap records and scores contain only in-scope URLs |
| 16 | WordPress subdirectory | Connector and Automation use `/imc/wp-json/`. Content link classification uses the prefix |
| 17 | JS rendering | Skipped when Playwright is absent (existing `test_render.py` pattern). The scope gate also applies to rendered links |
| 18–20 | Page, issue and score counts | Exact expected counts for each fixture project |
| 21 | Interruption | A crawl interrupted at restart is marked failed, keeps its pages, and the next crawl starts cleanly |
| 22 | Large site | A synthetic 20,000-URL fixture within time and memory limits; the parameter-trap budget stops early |

## 13. Existing test results

Full backend suite, run during this investigation on its own temporary data directory: **703 passed, 2 skipped**, the same as the previous run.

The existing crawler tests cover root-domain crawling, robots, sitemaps (parsing, index, gzip, XXE), redirects, link verification and host-level scope (`test_units.py::test_scope_and_registrable_domain`). **No existing test covers subdirectory scope, sitemap scope or `www` duplicates**, which is why D1–D8 were not caught.

## 14. Backward compatibility risks

- **Root projects:** no behaviour change intended. Protected by a golden comparison test (plan #1).
- **Existing path-scoped projects (IMC):** the next crawl will hold far fewer pages, so scores will change sharply (production IMC: 82 pages down to probably about 2 or more, depending on IMC's own sitemap).
  - The history and monitoring screens should label the first post-fix crawl ("crawl scope corrected"), so the change is not read as an improvement or a drop. Site Health already refuses to compare across formula changes; the same pattern applies.
- **Old crawls and recommendations:** never rewritten. The roughly 626 IMC recommendations for QRM URLs stay pending until dismissed through the normal workflow (with approval) or marked "not seen in latest crawl" by the existing sync.
- **`www` handling:** sites that serve both hosts will show fewer pages and fewer duplicate issues, plus one host-level issue.
- **`include_subdomains` users:** keep today's meaning until they switch to an explicit host list. There is no silent narrowing.
- **Competitor crawls:** competitors are entered as root domains, so behaviour is unchanged. A competitor entered with a path would become path-scoped. That is arguably more correct, but it changes competitor results, and per the earlier Site Health conditions it needs your explicit approval.
- **Monitoring alerts:** a large page-count drop at the first corrected crawl must not raise false "pages disappeared" alerts (label it as a scope change).

## 15. Recommended implementation sequence

1. **Scope core:** add `CrawlScope` (path, host-twin, scheme and port rules) with unit tests (plan #8, #13). No behaviour change yet.
2. **Single gate:** wire it into `enqueue()` and all six discovery routes. Add the start-URL redirect handling. Fixture tests #3–#7, #9 and #10, plus the root golden test #1.
3. **Sitemap scope:** prefix discovery, in-scope filtering, and scope-aware `not_in_sitemap`, orphan and sitemap rules (#11).
4. **Out-of-scope link category** and the analysis changes (broken internal links, inlinks) (#18–#20).
5. **`www` twin consolidation** and the host-level duplicate issue (#2, #14).
6. **Transparency:** `stats.scope`, the UI display, and the "scope corrected" label for history and monitoring.
7. **Path-aware ownership** in SERP, keywords and WordPress content (#16), plus the Search Console property warning.
8. **Optional:** explicit allowed-hosts list, parameter budget, and the `latest_page` lookup optimisation (#22).
9. **Re-audit IMC** after deployment (with your approval), and review its new page set before dismissing old recommendations.

Each step is independently testable and keeps root-domain behaviour unchanged.
