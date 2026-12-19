import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { CoverageCard, RelatedFindings, ScoreChangeCard, ScoreLabel, scoreText, SiteHealthOverview } from "../components/siteHealth";
import { breakdownFromHealth, headlineOf, type HealthRecord, type HealthSummary, type RuleGroup, type SiteHealthPayload } from "../lib/scoring";

// 10 scored pages. Critical on 1 page: 20 × (0.5 + 0.5 × √0.1) = 13.162; high, site-wide: 8. 100 − 21.162 = 78.8 (backend value).
const rec = (o: Partial<HealthRecord> = {}): HealthRecord => ({
  version: 2, score: 78.8, computed_score: 78.8, status: "complete", status_reason: "All discovered URLs checked", scored_pages: 10, points_total: 21.162,
  weights: { critical: 20, high: 8, medium: 2, low: 0.75 },
  coverage: { discovered: 12, assessed: 11, blocked: 1, unverified: 0, restricted: 0, failed: 0, percent: 91.7, limit_reached: false, undiscovered: 0 },
  sitemap: { urls: 8, reached: 6, not_reached: 2, percent: 75 },
  counts: { error: { types: 1, findings: 1 }, warning: { types: 1, findings: 1 }, notice: { types: 2, findings: 5 }, not_verified: { types: 1, findings: 1 } },
  deductions: [
    { rule: "broken_internal_link", title: "Broken internal links", tier: "error", severity: "critical", category: "links", affected: 1, site_wide: false, share: 0.1, weight: 20, factor: 0.658, points: 13.162 },
    { rule: "no_https", title: "Site not served over HTTPS", tier: "warning", severity: "high", category: "security", affected: 1, site_wide: true, share: 1, weight: 8, factor: 1, points: 8 },
  ],
  notices: [{ rule: "missing_alt", title: "Images without alt text", tier: "notice", severity: "low", category: "content", affected: 4, site_wide: false }],
  not_verified: [{ rule: "page_unverified", title: "Page could not be verified", tier: "not_verified", severity: "medium", category: "availability", affected: 1, site_wide: false, reason: "not verified" }],
  related: [{ url: "https://fixture.test/missing", urls_involved: 3, rules: [
    { rule: "broken_internal_link", title: "Broken internal links", tier: "error", urls: 2 },
    { rule: "sitemap_non_indexable", title: "Sitemap lists a non-indexable URL", tier: "warning", urls: 1 }] }],
  ...o,
});
const summary = (o: Partial<HealthSummary> = {}): HealthSummary => ({
  version: 2, label: "Site Health v2", legacy: false, score: 78.8, status: "complete", status_reason: null, original_score: 78.8, adjusted: false,
  adjustments: 0, provenance: "original", legacy_v1_score: 84.3, ...o,
});
const legacy: HealthSummary = { version: 1, label: "Legacy v1 score", legacy: true, score: 71.6, status: "legacy", original_score: 71.6, adjusted: false,
  adjustments: 0, provenance: "legacy_snapshot", provenance_note: "Calculated with the previous formula; original inputs unknown.", legacy_v1_score: 71.6 };
const payload = (o: Partial<SiteHealthPayload> = {}, r = rec()): SiteHealthPayload => ({
  summary: summary({ score: r.score, status: r.status as HealthSummary["status"], status_reason: r.status_reason }),
  detail: { current: r, original: r, adjustments: [], formula: "Site Health v2: this platform's own formula, not Semrush's or Google's formula." },
  previous: null, change: null, formula: "Site Health v2: this platform's own formula, not Semrush's or Google's formula.", ...o,
});
const crawl = { id: 42, finished_at: "2026-12-01T10:00:00Z", score: 84.3 };
const mount = (ui: JSX.Element) => render(<MemoryRouter>{ui}</MemoryRouter>);
const g = (id: string, severity: RuleGroup["severity"]): RuleGroup => ({ id, title: id, severity, category: "links", scope: "page", description: "d", fix: "f", count: 1 });

describe("SiteHealthOverview", () => {
  it("shows the backend score with its label, tiers and the separate legacy v1 score", () => {
    mount(<SiteHealthOverview crawl={crawl} sh={payload()} siteUrl="https://fixture.test/" breakdown={undefined} />);
    const box = screen.getByTestId("site-health-score");
    expect(within(box).getByRole("img", { name: /78\.8 out of 100/ })).toBeInTheDocument();
    expect(within(box).getByText("Site Health v2")).toBeInTheDocument();
    const tiers = screen.getByLabelText("Issue types by tier");
    for (const t of ["Errors", "Warnings", "Notices", "Not verified"]) expect(within(tiers).getByText(t)).toBeInTheDocument();
    expect(within(tiers).getByText("never reduce the score")).toBeInTheDocument();
    expect(within(tiers).getByText("not counted as checked")).toBeInTheDocument();
    expect(screen.getByText("11 of 12")).toBeInTheDocument();
    expect(screen.getByText("Legacy v1 score")).toBeInTheDocument();
    expect(screen.getByText("84.3")).toBeInTheDocument();
  });

  it("says Not available instead of 0 below 50% coverage", () => {
    const r = rec({ score: null, status: "not_available", status_reason: "Only 40% of discovered URLs were checked",
      coverage: { ...rec().coverage, assessed: 4, discovered: 10, percent: 40 } });
    mount(<SiteHealthOverview crawl={crawl} sh={payload({}, r)} siteUrl="https://fixture.test/" breakdown={undefined} />);
    const box = screen.getByTestId("site-health-score");
    expect(within(box).getAllByText("Not available").length).toBeGreaterThan(0);
    expect(within(box).getByRole("img", { name: "No score" })).toBeInTheDocument();
    expect(screen.queryByText(/^0(\.0)?$/)).toBeNull();
  });

  it("marks a provisional score", () => {
    const r = rec({ status: "provisional", status_reason: "Page limit reached" });
    mount(<SiteHealthOverview crawl={crawl} sh={payload({}, r)} siteUrl="https://fixture.test/" breakdown={undefined} />);
    expect(screen.getAllByText("Provisional").length).toBeGreaterThan(0);
    expect(screen.getByText("Provisional: Page limit reached")).toBeInTheDocument();
  });

  it("explains the calculation from stored deductions and confirms it matches", () => {
    const r = rec();
    const b = breakdownFromHealth([g("broken_internal_link", "critical"), g("no_https", "high"), g("missing_alt", "low")], r, 78.8);
    expect(b.reconciled).toBe(true);
    expect(b.computedScore).toBe(78.8);
    mount(<SiteHealthOverview crawl={crawl} sh={payload({}, r)} siteUrl="https://fixture.test/" breakdown={b} />);
    fireEvent.click(screen.getByRole("button", { name: /How was this score calculated/ }));
    expect(screen.getByText("matches the stored score")).toBeInTheDocument();
    expect(screen.getByText("site-wide")).toBeInTheDocument();
    expect(screen.getByText("20 × 0.66")).toBeInTheDocument();
    expect(screen.getByText(/Notices \(no effect on the score\)/)).toBeInTheDocument();
    expect(screen.getByText(/not Semrush's or Google's formula/)).toBeInTheDocument();
  });

  it("flags a breakdown that does not add up instead of hiding it", () => {
    expect(breakdownFromHealth([], rec(), 70).reconciled).toBe(false);
  });

  it("shows the original score and the adjustment log after a re-check", () => {
    const r = rec({ score: 92.1, computed_score: 92.1 });
    const sh = payload({ detail: { current: r, original: rec(), formula: "f",
      adjustments: [{ at: "2026-12-02T09:00:00Z", reason: "marked false positive", url: "https://fixture.test/missing", v2_before: 78.8, v2_after: 92.1 }] } });
    sh.summary = summary({ score: 92.1, original_score: 78.8, adjusted: true, adjustments: 1 });
    mount(<SiteHealthOverview crawl={crawl} sh={sh} siteUrl="https://fixture.test/" breakdown={undefined} />);
    expect(screen.getByText(/Original score at completion/)).toBeInTheDocument();
    expect(screen.getByText("adjusted")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /How was this score calculated/ }));
    expect(screen.getByText(/marked false positive/)).toBeInTheDocument();
  });
});

describe("CoverageCard", () => {
  it("lists every URL state and keeps sitemap coverage separate", () => {
    mount(<CoverageCard rec={rec({ coverage: { discovered: 20, assessed: 12, blocked: 2, unverified: 3, restricted: 1, failed: 2, percent: 60, limit_reached: true, undiscovered: "unknown" } })} />);
    expect(document.body.textContent).toContain("12 of 20 discovered URLs · 60%");
    for (const l of ["Checked successfully", "Blocked by robots.txt", "Failed", "Unverified", "Access restricted"]) expect(screen.getByText(l)).toBeInTheDocument();
    expect(screen.getByText("Unknown (page limit reached)")).toBeInTheDocument();
    expect(screen.getByText(/6 of 8 sitemap URLs reached \(75%\)/)).toBeInTheDocument();
  });

  it("says Not available when there is no sitemap", () => {
    mount(<CoverageCard rec={rec({ sitemap: null })} />);
    expect(screen.getByText("Not available (no sitemap URLs found)")).toBeInTheDocument();
    expect(screen.getByText("None: the crawl finished")).toBeInTheDocument();
  });
});

describe("ScoreChangeCard", () => {
  it("never shows a delta across formulas", () => {
    const sh = payload({ previous: { id: 7, ...legacy }, change: { change: null, formula_changed: true, note: "Formula changed (v1 → v2).", items: [] } });
    mount(<ScoreChangeCard sh={sh} />);
    expect(screen.getByText(/Formula changed \(v1 → v2\)/)).toBeInTheDocument();
    expect(screen.getByText(/Legacy v1 score of 71\.6/)).toBeInTheDocument();
    expect(screen.queryByText(/Score change/)).toBeNull();
  });

  it("explains a v2-to-v2 change per issue type", () => {
    const sh = payload({ previous: { id: 8, ...summary({ score: 70 }) }, change: { change: 8.8, formula_changed: false, note: null,
      items: [{ rule: "no_https", title: "Site not served over HTTPS", kind: "resolved", points: 8, affected_before: 1, affected_after: 0 }] } });
    mount(<ScoreChangeCard sh={sh} />);
    expect(screen.getByText("Resolved")).toBeInTheDocument();
    expect(screen.getByText((_, el) => el?.tagName === "SPAN" && el.textContent === "+8")).toBeInTheDocument();
  });
});

describe("RelatedFindings", () => {
  it("groups findings by root URL and keeps each issue type", () => {
    mount(<RelatedFindings rec={rec()} base="https://fixture.test" />);
    expect(screen.getByText("Broken internal links · 2")).toBeInTheDocument();
    expect(screen.getByText("Sitemap lists a non-indexable URL · 1")).toBeInTheDocument();
  });
});

describe("labels", () => {
  it("labels legacy and v2 scores and never shows 0 for a missing score", () => {
    mount(<><ScoreLabel health={legacy} /><ScoreLabel health={summary({ status: "provisional" })} /></>);
    expect(screen.getByText("Legacy v1 score")).toBeInTheDocument();
    expect(screen.getByText("Site Health v2")).toBeInTheDocument();
    expect(screen.getByText("Provisional")).toBeInTheDocument();
    expect(scoreText(summary({ score: null, status: "not_available" }))).toBe("Not available");
    expect(headlineOf({ score: 84.3, health: summary() })).toBe(78.8);
    expect(headlineOf({ score: 84.3, health: summary({ score: null }) })).toBeNull();
    expect(headlineOf({ score: 71.6 })).toBe(71.6);
  });
});
