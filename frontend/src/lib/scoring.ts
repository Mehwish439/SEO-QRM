/**
 * Transparent view of the site score, rebuilt from data the API already returns.
 *
 * The backend (backend/app/audit/analysis.py `score_pages`) computes:
 *   page score = max(0, 100 - sum of PAGE_PENALTY[severity] for every distinct rule on the page)
 *   site score = average page score over the pages that count - sum of SITE_PENALTY[severity] for site-wide rules
 * Pages that "do not count" are stored with score = null (no answer, 401/403/429, not verified, a 404 that is only a link target).
 *
 * Nothing here is a new score. `computeBreakdown` re-derives the stored score from the stored page scores and
 * attributes the deduction to rules. If the result does not match the stored score, `reconciled` is false and the
 * UI shows that instead of numbers.
 *
 * Own-site crawls completed after the Site Health v2 update carry their score and every deduction from the backend
 * (backend/app/audit/site_health.py). `breakdownFromHealth` only displays those stored numbers; the v1 rebuild above is
 * used solely for legacy crawls, which are always labelled "Legacy v1 score".
 */
import { useQuery } from "@tanstack/react-query";
import { api } from "./api";
import type { Severity } from "./format";

/** Same values as backend/app/audit/rules.py. The reconciliation check catches any drift. */
export const PAGE_PENALTY: Record<Severity, number> = { critical: 25, high: 10, medium: 4, low: 1 };
export const SITE_PENALTY: Record<Severity, number> = { critical: 10, high: 5, medium: 2, low: 0.5 };

/** Score bands already used for the colour of every score in the app (format.ts scoreColor). */
export function healthOf(score: number | null | undefined): { label: string; tone: "good" | "warn" | "bad" | "none"; text: string } {
  if (score === null || score === undefined) return { label: "Not scored", tone: "none", text: "No score for this crawl." };
  if (score >= 85) return { label: "Good", tone: "good", text: "Few problems. Keep fixing what is left and re-audit after changes." };
  if (score >= 65) return { label: "Needs improvement", tone: "warn", text: "Several problems are holding the site back. Start with the list under “What should I fix first?”." };
  return { label: "Poor", tone: "bad", text: "Serious problems affect many pages. Fix the critical and high issues first." };
}

/** Findings that are not confirmed problems: shown apart from confirmed issues. */
export const UNVERIFIED_RULES = new Set(["link_unverified", "page_unverified", "page_access_restricted"]);

/** The engine has 16 categories; the dashboard groups them into 7 areas. Each area lists its engine categories. */
export const AREAS: { id: string; label: string; categories: string[]; about: string }[] = [
  { id: "technical", label: "Technical SEO", categories: ["availability", "redirects", "security", "url", "html", "structured_data", "international"],
    about: "Pages answer correctly, redirects, HTTPS, clean URLs, valid HTML and structured data." },
  { id: "onpage", label: "On-Page SEO", categories: ["content", "social"], about: "Titles, descriptions, headings, content quality and share previews." },
  { id: "performance", label: "Performance", categories: ["performance"], about: "How fast the server answers and how heavy pages are." },
  { id: "mobile", label: "Mobile SEO", categories: ["mobile"], about: "Whether pages work and can be read on phones." },
  { id: "structure", label: "Site Structure", categories: ["links", "architecture"], about: "Internal links, broken links and how easy pages are to reach." },
  { id: "indexability", label: "Indexability", categories: ["indexability", "sitemap"], about: "Whether search engines are allowed and helped to index pages." },
  { id: "images", label: "Image Optimization", categories: ["images"], about: "Broken, heavy or undescribed images." },
];
export const areaOf = (category: string) => AREAS.find((a) => a.categories.includes(category)) ?? AREAS[0];

/** Plain-English one-liners. The rule's own description stays available as "Why it matters". */
export const PLAIN: Record<string, string> = {
  http_5xx: "The server failed with an error when this page was requested, so nobody could see it.",
  http_4xx: "Some links lead to pages that cannot be found or accessed.",
  fetch_error: "The page could not be loaded at all.",
  page_unverified: "The page did not answer clearly (for example it timed out), even when re-checked. It may be fine; check it yourself.",
  page_access_restricted: "The server refused the crawler (401/403). Visitors may still see the page; search engines may not.",
  slow_response: "The server takes a long time to start sending these pages. Slow pages frustrate visitors.",
  html_too_large: "The page's HTML is very large, which makes it slow to download and process.",
  redirect_loop: "These URLs redirect in a circle and never reach a page.",
  redirect_chain: "These URLs pass through several redirects before reaching the final page.",
  redirect_temporary: "These URLs use a temporary redirect where a permanent one is usually intended.",
  redirect_broken: "These URLs redirect to a page that does not work.",
  link_to_redirect: "Your own links point to an old address that redirects. Linking to the final address is faster.",
  meta_refresh: "The page uses a timed browser redirect instead of a proper server redirect.",
  broken_internal_link: "Pages on your site link to pages that do not exist (404/410). Visitors hit a dead end.",
  broken_external_link: "Your pages link to other websites' pages that no longer exist.",
  link_unverified: "Some links could not be confirmed: the other site blocked the check or did not answer. They may still work.",
  broken_image: "Some images do not load, so visitors see an empty space.",
  nofollow_internal: "Some of your own links tell search engines not to follow them.",
  empty_anchor: "Some links have no visible text, so people and search engines cannot tell where they lead.",
  orphan_page: "These pages have no internal links pointing to them. Visitors and search engines may struggle to discover them.",
  deep_page: "These pages are many clicks away from the home page, so they are hard to reach.",
  single_inlink: "These pages are linked from only one other page.",
  noindex: "These pages ask search engines not to show them in results.",
  blocked_by_robots: "robots.txt stops search engines from visiting these URLs.",
  robots_blocks_site: "robots.txt blocks search engines from the whole site.",
  robots_missing: "The site has no robots.txt file.",
  robots_unreachable: "robots.txt returns a server error, which can stop search engines from crawling.",
  robots_syntax: "robots.txt contains lines search engines cannot understand.",
  canonical_missing: "The page does not say which address is its main version.",
  canonical_multiple: "The page names more than one main version, which confuses search engines.",
  canonical_broken: "The page names a main version that does not work or cannot be indexed.",
  canonical_invalid: "The page's main-version address is not a valid URL.",
  canonicalised: "The page says another address is its main version, so it will not appear in results itself.",
  canonical_chain: "The page's main version points on to yet another address.",
  pagination_canonical: "A page in a series points to the first page as its main version, hiding the later pages.",
  title_missing: "The page has no title, which is what search results show as the headline.",
  title_multiple: "The page has more than one title tag.",
  title_too_long: "The page title is too long and will be cut off in search results.",
  title_too_short: "The page title is very short and may not describe the page well.",
  title_duplicate: "Several pages share the same title, so they are hard to tell apart in search results.",
  description_missing: "The page has no meta description, so search engines pick their own snippet text.",
  description_multiple: "The page has more than one meta description.",
  description_too_long: "The meta description is too long and will be cut off in search results.",
  description_too_short: "The meta description is very short.",
  description_duplicate: "Several pages share the same meta description.",
  h1_missing: "The page has no main heading (H1) telling readers what it is about.",
  h1_multiple: "The page has more than one main heading (H1).",
  h1_duplicate: "Several pages use the same main heading.",
  heading_skipped: "Headings jump levels (for example H2 to H4), which makes the structure harder to follow.",
  thin_content: "The page has very little text.",
  duplicate_content: "These pages have the same content as other pages.",
  near_duplicate_content: "These pages are almost identical to other pages.",
  lang_missing: "The page does not declare its language.",
  url_too_long: "The address is very long.",
  url_uppercase: "The address contains capital letters, which can create duplicate addresses.",
  url_underscores: "The address uses underscores instead of hyphens between words.",
  url_many_params: "The address has many query parameters.",
  url_non_ascii: "The address contains special or encoded characters.",
  url_double_slash: "The address contains a double slash.",
  not_https: "The page is served without HTTPS encryption.",
  mixed_content: "A secure page loads some files over insecure HTTP.",
  insecure_form: "A form sends its data over insecure HTTP.",
  https_not_enforced: "The insecure http:// version of the site does not redirect to https://.",
  host_variants: "Both the www and non-www addresses show the site, creating duplicates.",
  hsts_missing: "The site does not tell browsers to always use HTTPS (HSTS header).",
  img_alt_missing: "Some images have no description (alt text) for screen readers and search engines.",
  img_no_dimensions: "Some images have no width and height, so the page jumps while loading.",
  img_large: "Some image files are very large and slow the page down.",
  img_legacy_format: "Images use older formats; WebP or AVIF would be smaller.",
  viewport_missing: "The page is not set up for phone screens.",
  viewport_not_responsive: "The page is not set to fit phone screens.",
  viewport_zoom_disabled: "Mobile users cannot zoom in on your website. This can make reading difficult.",
  doctype_missing: "The page does not declare that it is an HTML5 document.",
  html_structure: "The page's HTML structure is invalid.",
  duplicate_ids: "Several elements on the page share the same ID.",
  charset_missing: "The page does not declare its text encoding.",
  render_blocking: "Many scripts must load before the page can be shown.",
  favicon_missing: "The site has no small icon for browser tabs.",
  og_missing: "The page has no preview information for social media shares.",
  og_incomplete: "The page's social media preview information is incomplete.",
  twitter_card_missing: "The page has no X/Twitter preview card.",
  schema_invalid_json: "The page's structured data contains invalid code.",
  schema_missing_required: "Structured data is missing fields that rich results require.",
  schema_missing_recommended: "Structured data is missing fields search engines recommend.",
  schema_structure: "Structured data is built incorrectly.",
  schema_none: "The page has no structured data.",
  hreflang_invalid: "A language tag (hreflang) uses an invalid value.",
  hreflang_no_return: "Language versions do not link back to each other.",
  hreflang_no_self: "The page's language tags do not include itself.",
  hreflang_no_x_default: "Language tags have no default version.",
  hreflang_broken: "A language tag points to a page that does not work.",
  hreflang_conflict: "Language tags contradict each other.",
  hreflang_lang_mismatch: "The page's declared language differs from its language tags.",
  intl_duplicate: "Different language versions show the same content.",
  sitemap_missing: "No XML sitemap was found to help search engines discover pages.",
  sitemap_invalid: "The XML sitemap has errors.",
  sitemap_not_in_robots: "robots.txt does not point to the sitemap.",
  sitemap_non_indexable: "The sitemap lists pages that cannot be indexed.",
  not_in_sitemap: "These pages are missing from the sitemap.",
};
export const plainText = (rule: { id: string; description?: string }) => PLAIN[rule.id] ?? rule.description ?? "";

export interface RuleGroup { id: string; title: string; severity: Severity; category: string; scope: "page" | "site"; description: string; fix: string; count: number }
export interface PageScoreRow { id: number; score: number | null }
export interface RuleImpact extends RuleGroup { pagesTotal: number; pagesScored: number; points: number; countsInScore: boolean; why: string }
export interface Breakdown {
  version?: 1 | 2;
  scoredPages: number; unscoredPages: number; avgPageScore: number | null; sitePenalty: number; computedScore: number | null;
  storedScore: number | null; reconciled: boolean; attributed: number; rules: RuleImpact[];
  areas: { id: string; label: string; about: string; categories: string[]; points: number; issues: number; bySeverity: Record<Severity, number>; rules: RuleImpact[] }[];
}

/** Pure: rebuilds the score from page scores and the pages each rule affects. */
export function computeBreakdown(groups: RuleGroup[], pages: PageScoreRow[], pagesByRule: Record<string, PageScoreRow[]>, storedScore: number | null): Breakdown {
  const scored = pages.filter((p) => p.score !== null && p.score !== undefined);
  const n = scored.length;
  const avg = n ? scored.reduce((a, p) => a + (p.score as number), 0) / n : null;
  const sitePenalty = groups.filter((g) => g.scope === "site").reduce((a, g) => a + SITE_PENALTY[g.severity], 0);
  const rules: RuleImpact[] = groups.map((g) => {
    if (g.scope === "site") {
      return { ...g, pagesTotal: 0, pagesScored: 0, points: SITE_PENALTY[g.severity], countsInScore: true, why: "Site-wide check: deducted once from the site score." };
    }
    const affected = pagesByRule[g.id] ?? [];
    const inScore = affected.filter((p) => p.score !== null && p.score !== undefined).length;
    const points = n ? (inScore * PAGE_PENALTY[g.severity]) / n : 0;
    const why = inScore ? `${PAGE_PENALTY[g.severity]} points on each of ${inScore} scored page${inScore === 1 ? "" : "s"}, averaged over ${n} pages.`
      : "Not counted: the affected URLs are not scored (no clear answer, access refused, or a missing page already counted on the pages that link to it).";
    return { ...g, pagesTotal: affected.length, pagesScored: inScore, points, countsInScore: inScore > 0, why };
  }).sort((a, b) => b.points - a.points || b.count - a.count);
  const computed = avg === null ? null : Math.round(Math.max(0, avg - sitePenalty) * 10) / 10;
  const attributed = rules.reduce((a, r) => a + r.points, 0);
  // Exact when no page score was clamped at 0: deductions then add up to (100 - average) + site penalty.
  const sumsUp = avg === null || Math.abs(attributed - (100 - avg + sitePenalty)) < 0.01;
  const reconciled = computed !== null && storedScore !== null && Math.abs(computed - storedScore) < 0.05 && sumsUp;
  const areas = AREAS.map((a) => {
    const rs = rules.filter((r) => a.categories.includes(r.category));
    const bySeverity = { critical: 0, high: 0, medium: 0, low: 0 } as Record<Severity, number>;
    rs.forEach((r) => { bySeverity[r.severity] += r.count; });
    return { ...a, points: rs.reduce((x, r) => x + r.points, 0), issues: rs.reduce((x, r) => x + r.count, 0), bySeverity, rules: rs };
  });
  return { scoredPages: n, unscoredPages: pages.length - n, avgPageScore: avg, sitePenalty, computedScore: computed, storedScore, reconciled, attributed, rules, areas };
}

async function allPages(crawlId: number, rule?: string): Promise<PageScoreRow[]> {
  const out: PageScoreRow[] = [];
  for (let page = 1; page < 200; page++) {
    const r = await api.get<{ items: PageScoreRow[]; total: number }>(`/crawls/${crawlId}/pages`, { per_page: 500, page, ...(rule ? { rule } : {}) });
    out.push(...r.items.map((p) => ({ id: p.id, score: p.score })));
    if (out.length >= r.total || !r.items.length) break;
  }
  return out;
}

/** Loads page scores and the pages behind each page-level rule (existing endpoints), then computes the breakdown. */
export function useScoreBreakdown(crawlId: number | null, groups: RuleGroup[] | undefined, storedScore: number | null | undefined) {
  return useQuery({
    queryKey: ["score-breakdown", crawlId, groups?.map((g) => `${g.id}:${g.count}`).join(","), storedScore],
    enabled: crawlId !== null && !!groups,
    staleTime: 60_000,
    queryFn: async () => {
      const pageRules = groups!.filter((g) => g.scope === "page");
      const pages = await allPages(crawlId!);
      const byRule: Record<string, PageScoreRow[]> = {};
      for (let i = 0; i < pageRules.length; i += 6) {  // a few requests at a time
        const chunk = pageRules.slice(i, i + 6);
        const res = await Promise.all(chunk.map((g) => allPages(crawlId!, g.id)));
        chunk.forEach((g, j) => { byRule[g.id] = res[j]; });
      }
      return computeBreakdown(groups!, pages, byRule, storedScore ?? null);
    },
  });
}

export const fmtPoints = (p: number) => (p === 0 ? "0" : p < 0.05 ? "<0.1" : p.toFixed(1));

/* ------------------------------------------------------------------ Site Health v2 (own-site crawls) */
export type Tier = "error" | "warning" | "notice" | "not_verified";
export const TIER_LABEL: Record<Tier, string> = { error: "Errors", warning: "Warnings", notice: "Notices", not_verified: "Not verified" };
export const TIER_ONE: Record<Tier, string> = { error: "Error", warning: "Warning", notice: "Notice", not_verified: "Not verified" };
export const STATUS_LABEL: Record<string, string> = { complete: "Complete", provisional: "Provisional", not_available: "Not available", legacy: "Legacy v1" };

export interface HealthSummary {
  version: 1 | 2; label: string; legacy: boolean; score: number | null; status: "complete" | "provisional" | "not_available" | "legacy";
  status_reason?: string | null; computed_score?: number | null; original_score: number | null; original_status?: string; adjusted: boolean;
  adjustments: number; provenance: "original" | "adjusted" | "legacy_snapshot"; provenance_note?: string; legacy_v1_score: number | null;
  counts?: Record<Tier, { types: number; findings: number }>; coverage?: Coverage; sitemap?: { urls: number; reached: number; not_reached: number; percent: number } | null;
}
export interface Coverage {
  discovered: number; assessed: number; blocked: number; unverified: number; restricted: number; failed: number; percent: number | null;
  limit_reached: boolean; undiscovered: number | "unknown";
}
export interface Deduction {
  rule: string; title: string; tier: Tier; severity: Severity; category: string; affected: number; site_wide: boolean;
  share: number; weight: number; factor: number; points: number;
}
export interface HealthRecord {
  version: 2; score: number | null; computed_score: number | null; status: string; status_reason: string; scored_pages: number; points_total: number;
  weights: Record<Severity, number>; coverage: Coverage; sitemap: HealthSummary["sitemap"]; counts: Record<Tier, { types: number; findings: number }>;
  deductions: Deduction[]; notices: Omit<Deduction, "share" | "weight" | "factor" | "points">[];
  not_verified: (Omit<Deduction, "share" | "weight" | "factor" | "points"> & { reason: string })[];
  related: { url: string; urls_involved: number; rules: { rule: string; title: string; tier: Tier; urls: number }[] }[];
}
export interface ChangeItem { rule: string; title: string; kind: "new" | "resolved" | "worse" | "better"; points: number; affected_before: number; affected_after: number }
export interface HealthChange { change: number | null; formula_changed: boolean; scope_changed?: boolean; scope_reasons?: string[]; note: string | null; items: ChangeItem[] }
export interface SiteHealthPayload {
  summary: HealthSummary | null;
  detail: { current: HealthRecord; original: HealthRecord; adjustments: any[]; formula: string } | null;
  previous: ({ id: number } & HealthSummary) | null; change: HealthChange | null; formula: string;
  /** Crawl scope difference against the previous audit (step 6): scope-caused changes are never SEO improvements or declines. */
  scope_change?: { changed: boolean; reasons: string[]; note: string | null } | null;
}

/** The headline score every own-site screen shows: Site Health v2, or the stored legacy v1 score. */
export const headlineOf = (c: { score: number | null; health?: HealthSummary | null } | null | undefined): number | null =>
  c ? (c.health ? c.health.score : c.score) : null;

/** Score-effect view of a v2 crawl built only from the backend's stored deductions (nothing is recalculated). */
export function breakdownFromHealth(groups: RuleGroup[], rec: HealthRecord, storedScore: number | null): Breakdown {
  const ded = new Map(rec.deductions.map((d) => [d.rule, d]));
  const notice = new Set(rec.notices.map((d) => d.rule));
  const nv = new Map(rec.not_verified.map((d) => [d.rule, d]));
  const n = rec.scored_pages;
  const rules: RuleImpact[] = groups.map((g) => {
    const d = ded.get(g.id);
    if (d) {
      const why = d.site_wide
        ? `${TIER_ONE[d.tier]} (${d.severity}), site-wide: full weight ${d.weight} deducted once.`
        : `${TIER_ONE[d.tier]} (${d.severity}) on ${d.affected} of ${n} scored page${n === 1 ? "" : "s"}: weight ${d.weight} × ${d.factor.toFixed(2)} = −${fmtPoints(d.points)}.`;
      return { ...g, pagesTotal: d.affected, pagesScored: d.affected, points: d.points, countsInScore: d.points > 0, why };
    }
    const why = notice.has(g.id) ? "Notice: listed for information. Notices never reduce the score."
      : nv.has(g.id) ? "Not verified: the check could not confirm this, so it never reduces the score and is never counted as checked."
        : g.id === "http_4xx" ? "Counted once on the pages that link to these missing URLs (broken internal links), not again here."
          : "Does not affect the score.";
    return { ...g, pagesTotal: g.count, pagesScored: 0, points: 0, countsInScore: false, why };
  }).sort((a, b) => b.points - a.points || b.count - a.count);
  const attributed = rec.deductions.reduce((a, d) => a + d.points, 0);
  const rebuilt = n ? Math.round(Math.max(0, Math.min(100, 100 - attributed)) * 10) / 10 : null;
  const reconciled = rebuilt !== null && rec.computed_score !== null && Math.abs(rebuilt - rec.computed_score) < 0.05
    && (storedScore === null ? rec.score === null : Math.abs(storedScore - rebuilt) < 0.05);
  const areas = AREAS.map((a) => {
    const rs = rules.filter((r) => a.categories.includes(r.category));
    const bySeverity = { critical: 0, high: 0, medium: 0, low: 0 } as Record<Severity, number>;
    rs.forEach((r) => { bySeverity[r.severity] += r.count; });
    return { ...a, points: rs.reduce((x, r) => x + r.points, 0), issues: rs.reduce((x, r) => x + r.count, 0), bySeverity, rules: rs };
  });
  return { version: 2, scoredPages: n, unscoredPages: Math.max(0, rec.coverage.discovered - n), avgPageScore: null,
    sitePenalty: rec.deductions.filter((d) => d.site_wide).reduce((a, d) => a + d.points, 0), computedScore: rec.computed_score,
    storedScore, reconciled, attributed, rules, areas };
}
