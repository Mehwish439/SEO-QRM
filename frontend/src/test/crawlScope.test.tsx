import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 7, name: "Demo", url: "https://demo.test/imc/", domain: "demo.test" }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
vi.mock("recharts", async (orig) => ({ ...(await orig<typeof import("recharts")>()), ResponsiveContainer: ({ children }: { children: JSX.Element }) => <div>{children}</div> }));
import { AuditHistory } from "../components/auditHistory";
import { type CrawlScope, CrawlScopeCard, ScopeChangeNotice } from "../components/crawlScope";
import { ScoreChangeCard } from "../components/siteHealth";
import type { SiteHealthPayload } from "../lib/scoring";
import Changes from "../pages/Changes";

const scope = (o: Partial<CrawlScope> = {}): CrawlScope => ({
  configured_url: "https://demo.test/imc/", scheme: "https", hostname: "demo.test", port: null, detected: true, mode: "directory", directory: "/imc/",
  canonical_origin: "https://demo.test", description: "Only URLs under /imc/ on demo.test (and its www twin)", note: null, duplicate_hosts: [],
  start_redirect_outside: null, sitemap_urls_outside_project: 4, limit_reached: false,
  settings: { include_subdomains: false, respect_robots: true, use_sitemaps: true, max_urls: 500, include_patterns: [], exclude_patterns: [] },
  counts: { discovered: 12, crawled: 9, excluded: 3, excluded_robots: 1, excluded_duplicates: 2, out_of_scope: 22, out_of_scope_by_route: { links: 18, sitemap: 4 } },
  out_of_scope_examples: { links: ["https://demo.test/about/"] }, ...o,
});
const legacyScope = scope({ detected: false, mode: "legacy", directory: null, canonical_origin: null, description: "Whole host demo.test (crawled before scope detection)",
  note: "Crawled before scope detection: the whole host was crawled.",
  counts: { discovered: 82, crawled: 82, excluded: null, excluded_robots: null, excluded_duplicates: null, out_of_scope: null, out_of_scope_by_route: {} }, out_of_scope_examples: {} });
const reasons = ["The crawl is now limited to the project directory /imc/; the earlier crawl covered the whole host."];
const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
function mount(ui: JSX.Element) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>);
}
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe("CrawlScopeCard", () => {
  it("shows the configured URL, detected scope, settings and URL counts", () => {
    render(<CrawlScopeCard scope={scope()} />);
    const card = screen.getByTestId("crawl-scope");
    expect(screen.getByText("Only URLs under /imc/ on demo.test (and its www twin)")).toBeInTheDocument();
    for (const t of ["https://demo.test/imc/", "demo.test", "/imc/", "https", "12", "9", "3", "22"]) expect(within(card).getAllByText(t).length).toBeGreaterThan(0);
    expect(within(card).getByText(/Subdomains not included/)).toBeInTheDocument();
    expect(within(card).getByText("Out-of-scope references by route")).toBeInTheDocument();
    expect(screen.queryByText("Scope corrected")).toBeNull();
  });

  it("legacy crawls say 'Not recorded' / 'Not available', never 0", () => {
    render(<CrawlScopeCard scope={legacyScope} />);
    const card = screen.getByTestId("crawl-scope");
    expect(within(card).getAllByText("Not recorded").length).toBe(2);  // directory and out-of-scope
    expect(within(card).getByText("Not available")).toBeInTheDocument();  // excluded
    expect(within(card).queryByText("0")).toBeNull();
    expect(within(card).getByText(/the whole host was crawled/)).toBeInTheDocument();
  });

  it("labels the first crawl after a correction and explains why", () => {
    render(<CrawlScopeCard scope={scope()} corrected reasons={reasons} />);
    expect(screen.getByText("Scope corrected")).toBeInTheDocument();
    expect(screen.getByText(/not an SEO improvement or decline/i)).toBeInTheDocument();
    expect(screen.getByText(reasons[0])).toBeInTheDocument();
  });

  it("renders nothing for competitor crawls (no scope)", () => {
    const { container } = render(<CrawlScopeCard scope={null} />);
    expect(container).toBeEmptyDOMElement();
    const n = render(<ScopeChangeNotice change={{ changed: false, reasons: [], note: null }} />);
    expect(n.container).toBeEmptyDOMElement();
  });
});

describe("Score change across a scope correction", () => {
  it("ScoreChangeCard warns instead of showing a delta", () => {
    const sh = { summary: null, detail: null, formula: "", previous: { id: 10, version: 2, label: "Site Health v2", legacy: false, score: 63, status: "complete",
      original_score: 63, adjusted: false, adjustments: 0, provenance: "original", legacy_v1_score: 74.5 },
    change: { change: null, formula_changed: false, scope_changed: true, scope_reasons: reasons, items: [],
      note: "Crawl scope corrected: the score change reflects what was crawled, not an SEO improvement or decline." } } as unknown as SiteHealthPayload;
    render(<MemoryRouter><ScoreChangeCard sh={sh} /></MemoryRouter>);
    expect(screen.getByText(/Different crawl scope/)).toBeInTheDocument();
    expect(screen.getByText(reasons[0])).toBeInTheDocument();
    expect(screen.queryByText(/^\+/)).toBeNull();
  });

  it("audit history labels the corrected audit and never shows its score change", async () => {
    const points = [
      { id: 10, date: "2026-12-01T10:00:00Z", score: 63, version: 2, pages: 82, issues_by_severity: { critical: 0, high: 5, medium: 0, low: 0 }, scope_corrected: false },
      { id: 11, date: "2026-12-10T10:00:00Z", score: 91, version: 2, pages: 5, issues_by_severity: { critical: 0, high: 0, medium: 0, low: 0 }, scope_corrected: true, scope_correction_reasons: reasons },
    ];
    const compare = { available: true, baseline: { id: 10, date: points[0].date, score: 63, pages: 82, health: null }, latest: { id: 11, date: points[1].date, score: 91, pages: 5, health: null },
      score_change: { change: null, formula_changed: false, scope_changed: true, note: "Crawl scope corrected", items: [] },
      scope_change: { changed: true, reasons, note: "Crawl scope changed between these audits.", pages_removed_outside_latest_scope: 77, issues_on_pages_outside_latest_scope: 5 },
      indicators: [], issues: { new: { count: 0, by_severity: {}, items: [], on_existing_pages: 0, on_newly_crawled_pages: 0 }, fixed: { count: 0, by_severity: {}, items: [] },
        unchanged: { count: 0, by_severity: {}, items: [] }, page_removed: { count: 5, items: [] } } };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.includes("/history/trend")) return json({ points, windows: [7, 14, 30] });
      if (url.includes("/history/compare")) return json(compare);
      return json({ issues: [{ id: "title_missing", title: "Title missing", severity: "high", category: "content", previous: 5, current: 0, change: -5 }] });
    }));
    mount(<AuditHistory siteId={7} crawlId={11} />);
    expect(await screen.findByText(/Different crawl scope: not an SEO improvement or decline/)).toBeInTheDocument();
    expect(screen.getByText(/77 page\(s\) from the earlier audit are outside the later scope/)).toBeInTheDocument();
    expect(screen.getAllByText("Scope corrected").length).toBeGreaterThanOrEqual(2);  // score tile + table badge (+ chart legend)
    expect(screen.getByText("scope corrected")).toBeInTheDocument();  // change column: no +28 delta
    expect(screen.queryByText("+28")).toBeNull();
    expect(screen.getByText(/not colour-coded as better or worse/)).toBeInTheDocument();
  });

  it("Change Monitoring shows the scope warning and neutral tones", async () => {
    const d = { available: true, window_days: 7, exact_window: true, days_between: 9, window_note: null,
      baseline: { id: 10, date: "2026-12-01T10:00:00Z", score: 63, health: null }, latest: { id: 11, date: "2026-12-10T10:00:00Z", score: 91, health: null },
      score_change: { change: null, formula_changed: false, scope_changed: true, note: "Crawl scope corrected", items: [] },
      scope_change: { changed: true, reasons, note: "Crawl scope changed between these audits.", pages_removed_outside_latest_scope: 77 },
      indicators: [{ indicator: "score", before: 63, after: 91, change: null, direction: "scope_changed", note: "Crawl scope corrected" }],
      issues: { new: { count: 2, by_severity: {}, items: [], on_existing_pages: 0, on_newly_crawled_pages: 2 }, fixed: { count: 0, by_severity: {}, items: [] },
        unchanged: { count: 0, by_severity: {}, items: [] }, page_removed: { count: 5, items: [] } },
      pages: { added: [], removed: [], added_count: 0, removed_count: 77, changed: [], changed_count: 0, improved: [], deteriorated: [] },
      recommendations: { by_status: {}, verified_by_latest_crawl: 0, detected_gone_but_unconfirmed: 0, note: "" } };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => (url.includes("/history/trend") ? json({ points: [], windows: [7, 14, 30] }) : json(d))));
    mount(<Changes />);
    expect(await screen.findByText(/Different crawl scope/)).toBeInTheDocument();
    expect(screen.getByText("Crawl scope corrected: not comparable")).toBeInTheDocument();
    expect(screen.getByText(/0 on pages in both audits, 2 on newly crawled pages/)).toBeInTheDocument();
    expect(screen.getAllByText("scope corrected").length).toBeGreaterThan(0);  // indicator badge
  });
});
