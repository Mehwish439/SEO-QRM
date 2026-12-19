# IMC crawl scope audit

**Date:** 2026-12-16
**Status:** investigation only. No code, configuration, crawl data or website was changed.
**Project:** IMC (site id 3)
**Crawl examined:** #10, completed 2026-12-16 10:07 (stored time). It is the only IMC crawl.

## Summary

The IMC audit is almost entirely an audit of the main QRM website:

- **Pages:** 80 of the 82 pages in IMC crawl #10 are QRM pages from `https://qualityresource.net/` outside `/imc/`. Only 2 are IMC URLs: `/imc` (a redirect) and `/imc/`.
- **Issues and recommendations:** 626 of 639 issues, and 626 of 639 recommendations, belong to QRM pages.
- **Scores:** the IMC scores (legacy v1 74.5, Site Health v2 63.0) are calculated over 66 scored pages, of which at most 1 is an IMC page.

**Root cause (verified in the code and in the crawl records).** The crawler decides what belongs to a project by **hostname only**. IMC and QRM share the hostname `qualityresource.net`, so to the crawler every QRM page "belongs" to IMC.

The QRM pages entered the IMC crawl through the sitemap:

1. `robots.txt` lives at the domain root.
2. It lists QRM's sitemap, `https://qualityresource.net/sitemap_index.xml`.
3. The crawler read that sitemap, found 58 QRM URLs, and treated them as IMC pages.
4. Links on those pages added 22 more QRM pages.

IMC's own sitemap location under `/imc/` was never requested.

The QRM project is not affected. Its crawls (#1, #3, #4) contain no IMC pages and no links to `/imc`.

## 1. Project configuration

| Field | Stored value |
|---|---|
| `sites.id` | 3 |
| `sites.name` | IMC |
| `sites.url` | `https://qualityresource.net/imc` (correct IMC address, without the trailing slash) |
| `sites.domain` | `qualityresource.net`, the **same** as the QRM project (site id 1) |
| `sites.gsc_property` | not set |
| `sites.crawl_config` | max_urls 500, use_sitemaps true, respect_robots true, include_subdomains false, render_js false, no include or exclude patterns |
| crawl #10 `start_url` | `https://qualityresource.net/imc` |

The saved URL is correct. The problem is in how the crawler interprets it.

## 2. What crawl #10 contains

### Pages by scope

| Scope | Pages | How they were found |
|---|---|---|
| IMC (`/imc` or `/imc/…`) | 2 | `start` (1), `redirect` (1) |
| QRM root (outside `/imc/`) | 80 | `sitemap` (58), `link` (22) |
| Other hosts | 0 | – |

HTTP status of the QRM root pages: 200 (65), 404 (11), 301 (4). All 80 have depth "none", meaning they were not reached by following links from the IMC start page.

### Correct URLs discovered

| URL | Result |
|---|---|
| `https://qualityresource.net/imc` | 301 to `https://qualityresource.net/imc/` (WordPress adds the trailing slash) |
| `https://qualityresource.net/imc/` | 200, title "Integrative Medical Center – Excellence in Healthcare", canonical `https://qualityresource.net/imc/` (correct), 194 words, Site Health v1 page score 89.8, 12 issues |

The IMC homepage's HTML contains 3 links, all pointing to `/imc` or `/imc/`. There are no links to other IMC pages and none to the QRM site. The crawl did not render JavaScript (`render_js` false). So, from the stored HTML, the crawler could not find any IMC child pages by following links. If IMC has more pages, they could only be found through IMC's own sitemap, which was never fetched. Whether IMC has more pages, and where its sitemap is, has not been checked on the live site.

### Incorrect URLs discovered (QRM pages inside the IMC audit)

These are examples; all 80 are in `pages` where `crawl_id = 10`.

- `https://qualityresource.net/`, "Digital Marketing Agency in Chicago – QualityResource…"
- `https://qualityresource.net/about-us/`
- `https://qualityresource.net/free-quote/`
- `https://qualityresource.net/blog/`
- `https://qualityresource.net/ppc-management-services/google-ads-services-2/`
- `https://qualityresource.net/ppc-management-services/facebook-ads-services/`
- `https://qualityresource.net/ppc-management-services/instagram-ads-services/`
- `https://qualityresource.net/social-media-marketing-services/`
- `https://qualityresource.net/5-simple-steps-for-your-business-branding/` and the other 20 blog posts from `post-sitemap.xml`
- 11 QRM URLs answering 404, and 4 answering 301

### Sitemaps fetched by the IMC crawl

| Sitemap | Kind | URLs | Found through |
|---|---|---|---|
| `https://qualityresource.net/sitemap_index.xml` | index | 4 | `robots.txt` |
| `https://qualityresource.net/post-sitemap.xml` | urlset | 21 | the index |
| `https://qualityresource.net/page-sitemap.xml` | urlset | 30 | the index |
| `https://qualityresource.net/category-sitemap.xml` | urlset | 6 | the index |
| `https://qualityresource.net/author-sitemap.xml` | urlset | 1 | the index |

All 58 sitemap URLs are QRM URLs, and all 58 were crawled as IMC pages. No sitemap under `/imc/` was requested.

### Links, issues, recommendations and scores

| Measure | QRM root | IMC |
|---|---|---|
| Links, by source page | 2,612 to QRM root, plus 109 external | 3 (to IMC only) |
| Issues | 626 | 13 |
| Pending recommendations (site 3) | 626 | 13 |
| Scored pages | at least 65 | 1 |

- The crawl-level link figures are 2,615 internal links, 41 broken internal links and 89 links needing verification. Almost all of them come from QRM pages.
- Scores of crawl #10: legacy v1 74.5, Site Health v2 63.0, over 66 scored pages. Both are effectively QRM scores.
- One of the 13 IMC issues is itself wrong. `not_in_sitemap` on `/imc/` was raised because the only sitemap checked was QRM's.
- Some IMC issues apply to the whole host and are legitimate for IMC, because IMC is served from the same host. For example, `hsts_missing` comes from the HTTPS response headers.

## 3. How the crawler decides scope

### Start URL and normalisation
- **Code:** `app/crawler/engine.py`, `Crawler.__init__` (normalises the start URL with `normalize_url`) and `app/crawler/urls.py`, `normalize_url`.
- **Behaviour:** the path `/imc` is kept in the start URL, but it is not used for scope.

### Scope check (root cause)
- **Code:** `app/crawler/urls.py`, `Scope.contains`.

```python
def contains(self, url):
    h = strip_www(host_of(url))
    if h == self.host:          # hostname only; the path is never compared
        return True
```

`Crawler.in_scope()` (engine.py) wraps this check. Every scope decision goes through `in_scope()`, so every discovery route accepts any `qualityresource.net` URL:

| Discovery route | Code (engine.py) | Effect for IMC |
|---|---|---|
| Internal links | `_process`: `is_internal = self.in_scope(target)`, then enqueue | Links to QRM pages are classified as internal and crawled |
| Sitemap seeding | `run`: `for loc in self.sitemap.urls: if ... self.in_scope(loc): self.enqueue(loc, None, "sitemap")` | **58 QRM URLs were added this way** |
| Canonical URLs | `_process`: `if parsed.canonical ... and self.in_scope(parsed.canonical): enqueue` | A canonical pointing out of `/imc/` would be crawled. This did not happen: the IMC canonical is correct |
| hreflang URLs | `_process`: same pattern as canonical | Same risk. Not observed |
| Redirects | `_process`: `if self.in_scope(res.redirect_to): enqueue` | A redirect from `/imc/…` to `/…` would be followed into QRM. Not observed: `/imc` redirects to `/imc/` |
| Redirected start URL | `_process`: `extra_hosts` (adds the target host when the start URL redirects to another host) | Host-based only. A start URL redirecting out of `/imc/` on the same host would not be detected |

### Sitemap discovery
- **Code:** `app/crawler/sitemaps.py`, `discover_sitemaps`, and `Crawler.robots_for`.
- **Behaviour:**
  - Sitemaps come from `robots.txt`, which is always at the domain root.
  - When `robots.txt` lists none, the crawler tries `{origin}/sitemap.xml` and `{origin}/sitemap_index.xml`, where origin is the scheme plus host with no path.
  - A subdirectory project's own sitemap (for example `/imc/sitemap_index.xml` or `/imc/wp-sitemap.xml`) is therefore never tried.

### Robots
- `robots.txt` is fetched from the origin. That is correct: robots.txt rules apply to the whole host (RFC 9309).
- The same file lists QRM's sitemap, which is fine for QRM but leaks into IMC.

### Analysis
- **Code:** `app/audit/analysis.py`, `analyse_crawl`.
- **Behaviour:** this step scores everything the crawl stored. It does no filtering of its own, so the scope error flows directly into:
  - issues;
  - page counts;
  - orphan and inlink calculations;
  - sitemap coverage;
  - the v1 and Site Health v2 scores;
  - recommendations;
  - the AI SEO agent summary;
  - the growth plan.

## 4. Other features affected by the shared domain

These are outside the crawler. Each matches a page to the project by the registrable domain, which is the same for IMC and QRM.

| Feature | Code | Effect for IMC |
|---|---|---|
| SERP "your own result" detection | `app/serp/insight.py`: `is_own(url, site_domain)`; `app/api/tools.py`: `_site_domain()` | A QRM page ranking in search results is counted as IMC's own result |
| Keyword research seeds | `app/api/keyword_agent.py`, around line 184 (titles from the latest crawl) | IMC seeds come from QRM page titles while crawl #10 is the latest IMC crawl |
| Search Console | `sites.gsc_property` is empty for IMC | Nothing is wrong yet. A subdirectory site needs a URL-prefix property `https://qualityresource.net/imc/`, not the domain property, or it would show QRM data |

## 5. WordPress synchronisation

- **WordPress Automation (`wp_connections`):** no connection exists for IMC (site 3), and `wp_pages` is empty. No IMC synchronisation has run, so no wrong REST API base is in use.
  - `app/wordpress/client.py`, `normalize_base`, keeps sub-directory paths. An IMC connection would use `https://qualityresource.net/imc/wp-json/`.
- **Integrations → WordPress connector (`plugin_connections`):** one connection exists, for user 1 (status connected, last tested 2026-12-16 10:00:50 stored time). This connector belongs to the user account, not to a project, so it is not tied to IMC.
  - Its stored site address is inside the encrypted credentials. I did not decrypt it.
  - The fix that keeps `/imc` in this connector's requests is in the codebase but not yet deployed.
- **Live check (from the previous task, unauthenticated):** `https://qualityresource.net/wp-json/` is "Quality Resource Marketing" and `https://qualityresource.net/imc/wp-json/` is "Integrative Medical Center". These are two separate WordPress installs, which confirms that IMC must be treated as its own site.

## 6. Canonical URLs and links that leave `/imc/`

| Check | Result in crawl #10 |
|---|---|
| IMC page canonical | `https://qualityresource.net/imc/`, which is correct |
| IMC links leaving `/imc/` | none. All 3 links point to `/imc` or `/imc/` |
| Redirects leaving `/imc/` | none. `/imc` redirects to `/imc/` |
| QRM pages in the crawl | canonicals point to QRM root URLs (59) or are missing (21). Expected for QRM pages, but they should not be in this crawl |

**Conclusion:** IMC's own pages do not send the crawler out of `/imc/`. The leak comes entirely from the root `robots.txt` sitemap plus the host-only scope check.

## 7. Recommended fixes (not implemented; need approval)

1. **Path-aware scope**
   - **Code:** `app/crawler/urls.py`, `Scope`.
   - Derive a path prefix from the start URL. `/imc` becomes `/imc/`; a root start URL gives no restriction.
   - A URL is in scope only if the host matches **and** its path is the prefix itself or starts with the prefix.
   - Example: `/imc` and `/imc/…` are in scope; `/imcfoo` and `/` are not.
   - Because every route uses `in_scope()`, this one change fixes links, sitemap seeding, canonical, hreflang and redirect handling together.
   - Root-installed projects keep exactly today's behaviour.
2. **Scope-safe redirects of the start URL**
   - If the start URL redirects outside its path prefix (for example `/imc` to `/`), do not widen the scope silently.
   - Record it as a clear finding, for example "the start URL redirects outside the project scope".
   - The existing other-host handling (`extra_hosts`) stays.
3. **Project sitemap discovery**
   - **Code:** `app/crawler/sitemaps.py`.
   - For a sub-directory project, also try `{base}/sitemap_index.xml`, `{base}/wp-sitemap.xml` (WordPress core) and `{base}/sitemap.xml`.
   - Keep the `robots.txt` sitemaps, but count their out-of-scope URLs separately as "outside project scope". Do not crawl them and do not report them as errors.
4. **Sitemap-based issues only when a sitemap covers the project**
   - `not_in_sitemap` and sitemap coverage should apply only when a sitemap covering the project scope was found.
   - Otherwise report "no sitemap found for this project". This avoids the false `not_in_sitemap` on `/imc/`.
5. **Out-of-scope links**
   - Links to the same host but outside the prefix (for example IMC linking to QRM) should be classified as "outside project scope".
   - Their status can still be checked like external links, but they should not count as internal links, orphan inputs or internal broken links.
6. **Path-aware ownership outside the crawler**
   - SERP `is_own` and keyword seeding should compare against the project URL prefix, not only the registrable domain.
   - This is a separate change and can be scheduled after the crawler fix.
7. **Show the scope in the UI**
   - Show "Crawl scope: https://qualityresource.net/imc/ and pages below it" on the crawl settings and audit pages.
8. **Existing data**
   - Do not delete crawl #10 or its recommendations.
   - After the fix is approved and deployed, run a new IMC audit. It becomes the latest crawl, so the Dashboard, audit page, scores and new recommendations will use IMC pages only.
   - The 626 pending recommendations for QRM URLs on site 3 can be dismissed through the app's normal workflow, with your approval. They should not be deleted.

**Possible interim mitigation (untested):** add an include pattern such as `https://qualityresource.net/imc/` to the IMC project's crawl settings.

- **What it would fix:** the existing include filter (`Crawler._wanted`) would stop QRM pages from being queued, including sitemap seeds.
- **What it would not fix:**
  - links to QRM would still be classified as internal;
  - the sitemap report would still describe QRM's sitemap;
  - the false `not_in_sitemap` issue would remain.

So it is only a partial workaround. I have not changed the settings.

## 8. Regression tests to add with the fix

All tests use the local fixture website. No live site is crawled.

**Scope unit tests (`Scope`)**
- `https://h.test/imc`: `/imc`, `/imc/`, `/imc/page/` and `/imc/?p=1` are in scope; `/`, `/blog/`, `/imcfoo/` and `/im` are not.
- A root start URL (`https://h.test/`) behaves exactly as today, including the `www` handling and `include_subdomains`.

**Crawler integration test (fixture site)**
- Serve two "installs" on one host: a root site whose `robots.txt` lists a root sitemap, and a `/imc/` site with its own `wp-sitemap.xml`.
- A crawl of `/imc`:
  - stores only `/imc…` pages;
  - finds the IMC sitemap;
  - lists the root sitemap's URLs as outside project scope (not crawled, not errors);
  - raises no `not_in_sitemap` issue on IMC pages covered by the IMC sitemap.
- Same-host links from IMC to root are classified as outside scope and are not counted as internal or broken internal links.
- Canonical, hreflang and redirect targets outside `/imc/` are not crawled, and a redirect from `/imc/x` to `/x` is reported.
- The start URL `/imc` redirecting to `/imc/` stays in scope. The start URL redirecting to `/` is reported and does not widen the scope.

**Root and regression checks**
- A root project crawl of the same fixture is unchanged: the same pages, issues and score as before the fix.
- Analysis, issues, recommendations, page counts, Site Health v2 coverage and both scores for the `/imc` crawl are calculated only from `/imc…` pages.
- The existing crawler, audit, Site Health and competitor tests all still pass.

## Evidence method

- **Database:** read-only queries against `backend/data/seotoolkit.db`, opened with `mode=ro`. Tables used:
  - `sites`, `crawls`, `pages`, `links`, `issues`, `recommendations`;
  - `wp_connections`, `wp_pages`, `plugin_connections`, `monitors`.
- **Code:** read only:
  - `app/crawler/engine.py`, `urls.py`, `sitemaps.py`;
  - `app/audit/analysis.py`;
  - `app/serp/insight.py`;
  - `app/api/tools.py`, `keyword_agent.py`;
  - `app/wordpress/client.py`, `plugins/builtin.py`.
- **Live site:** no requests were made in this investigation. The two WordPress REST index results quoted in section 5 come from the previously approved unauthenticated requests.
- **Not changed:** code, configuration, the database, crawl data, the live website, WordPress and credentials.
