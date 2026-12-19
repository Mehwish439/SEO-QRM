# Site Health v2

Site Health v2 is the score shown for your **own** website audits. It is this platform's own formula. Some of its ideas resemble public descriptions of commercial site-health scores, but it is **not** Semrush's or Google's formula and does not claim to match either.

The code is in `backend/app/audit/site_health.py`; the tests are in `backend/tests/test_site_health.py` and `backend/tests/test_site_health_history.py`.

## Where each score is used

| Score | Used for |
|---|---|
| **Site Health v2** | Your own crawls: Dashboard, Site Audit, audit history, monitoring alerts, Growth Plan, audit PDF/CSV/XLSX, AI SEO agent summary, AI audit task context |
| **Legacy v1 score** (`crawls.score`) | Every competitor screen: competitor crawls, comparison, profiles, competitor PDF and AI strategy evidence. Competitors are always compared v1 against v1. Own crawls made before v2 also show it, labelled "Legacy v1 score". |

Every score on screen carries its label ("Site Health v2" or "Legacy v1 score"). The two formulas are never subtracted from each other. When a v2 audit follows a v1 audit, the app shows "Formula changed (v1 → v2): the scores are not directly comparable" instead of a change.

## Formula

1. **Each issue type counts once**, however many pages it appears on.
2. **Errors and Warnings deduct points:** `weight × (0.5 + 0.5 × √share)`.
   - `share` = affected URLs ÷ scored pages, capped at 1.
   - Site-wide issue types count as share 1.
   - Weights by severity: critical 20, high 8, medium 2, low 0.75.
   - So one affected page costs half the weight, and every page affected costs the full weight.
3. **Notices and Not-verified findings never deduct.**
4. `score = clamp(100 − Σ deductions, 0, 100)`, rounded to 0.1.

**Tiers** (from `rules.py`): 23 Errors, 47 Warnings, 25 Notices, 4 Not verified.

**Scored pages** are the same pages the v1 score uses (`analysis.counts_in_score`).

**Example (10 scored pages):** a critical issue on 1 page deducts 20 × (0.5 + 0.5 × √0.1) = 13.2 points. A high-severity site-wide issue deducts 8 points. The score is 100 − 21.2 = **78.8**.

## Coverage

Every discovered URL falls into one state:

| State | Meaning |
|---|---|
| assessed | fetched with a definitive answer |
| blocked | disallowed by robots.txt |
| failed | the fetch errored |
| unverified | timeout, 429, or not re-checked in time |
| restricted | the server answered 401 or 403 |

- Only assessed URLs count as checked.
- A finding on a URL that was not assessed becomes *Not verified* and never deducts.
- `coverage % = assessed ÷ discovered`.

How coverage sets the score's status:

| Coverage | Status | What is shown |
|---|---|---|
| ≥ 90% and the crawl did not hit its page limit | **Complete** | the score |
| 50% up to 90%, or the page limit was reached | **Provisional** | the score, labelled Provisional |
| < 50% | **Not available** | "Not available" (never 0) |

- When the page limit was reached, Undiscovered is shown as "Unknown (page limit reached)".
- Sitemap coverage (sitemap URLs reached ÷ sitemap URLs) is shown separately and does not change the status.

## Related findings

Findings caused by the same root URL are grouped for display. For example, a missing page can show up as a broken internal link, a non-indexable URL in the sitemap, and a canonical target. Each issue type still deducts separately.

## History and re-checks

- Each own crawl stores `stats.site_health.original` when it completes. That record is never modified afterwards.
- A re-check (link re-check, marking a false positive, withdrawing one) updates `current`. It also appends an adjustment to `adjustments`: time, reason, user, URL, v1 and v2 before and after, status before and after, and which issue types changed. The UI shows the original score next to the adjusted one.
- Own crawls made before v2 keep their stored v1 score and are labelled "Legacy v1 score":
  - Their original scoring inputs were not recorded, so their provenance is "unknown".
  - On the first re-check, the existing values are frozen in `stats.legacy_snapshot`; later re-checks are appended to `stats.legacy_adjustments`.
  - A v2 value calculated for display (`recalculated`) is never stored or shown as an original.
- Competitor crawls follow the pre-existing code path unchanged: no `site_health` block, and re-checks update `crawls.score` as before.

## Limitations

- **Small sites with many issues reach 0 quickly.** Five critical issue types, each on one page, already deduct at least 50 points. The deliberately flawed test fixture site scores 0.0 (its v1 score is 75.4).
- **The competitor re-check endpoints still overwrite the competitor v1 score in place.** This is existing behaviour, kept unchanged on purpose.
- **The monitor list summary** (`/api/monitors`) returns an unlabelled score. The Monitoring page shows a labelled score only when it matches the site's latest crawl.
- **The WordPress page audit** and the Competitors page "Technical health score" still use v1. They were not changed.
- **Issue rows can still change on re-check** (existing behaviour). The scoring inputs are preserved in the `original` record and the legacy snapshot instead.
