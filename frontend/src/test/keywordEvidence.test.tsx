import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { EvidenceSummary, KeywordEvidence } from "../components/keywordEvidence";
import { SyncFacts } from "../pages/SearchConsole";

const metric = (value: unknown, status: string, extra: Record<string, unknown> = {}) => ({ value, status, source: "src", retrieved: null, confidence: null, explanation: "why", ...extra });

const ROW = {
  keyword: "iso 9001 consulting bloomingdale", confidence: "high",
  service_fit: { status: "verified_service", service: "ISO 9001 consulting", explanation: "Matches the verified service “ISO 9001 consulting”." },
  metrics: {
    intent: metric("Local commercial", "ESTIMATED", { confidence: "medium" }),
    impressions: metric(80, "AVAILABLE"), clicks: metric(0, "AVAILABLE"), ctr: metric(null, "NO_DATA", { explanation: "No impressions, so CTR cannot be calculated." }),
    position: metric(18, "AVAILABLE"),
    search_volume: metric(null, "UNAVAILABLE", { explanation: "Google Ads is not set up. No free source provides search volume." }),
    difficulty: metric(41, "ESTIMATED", { method: "Calculated estimate" }),
    competition: metric(null, "NOT_CHECKED", { explanation: "This keyword was not searched in this run." }),
    trend: metric(null, "NO_DATA"),
  },
  recommendation: {
    action: "Improve Existing Content", demand: "Measured: 80 impressions in Search Console.", competition: "1 verified direct competitor(s) appear.",
    evidence: ["Business Profile: verified service “ISO 9001 consulting”", "Search Console: 80 impressions, position 18"],
    page_coverage: { url: "https://example.com/iso-9001/", decision: "improve", reason: "page matches" }, opportunity: "weak position",
    priority_groups: [{ rank: 1, label: "Matches a verified service" }], recommended: true,
  },
};

describe("keyword evidence panel", () => {
  it("shows measured, estimated and unavailable metrics with their state, never 0 for missing data", () => {
    render(<KeywordEvidence r={ROW} />);
    const vol = screen.getByTestId("metric-search_volume");
    expect(vol.textContent).toContain("Not available");
    expect(within(vol).getByText("Unavailable")).toBeInTheDocument();
    expect(vol.textContent).not.toMatch(/\b0\b/);
    expect(within(screen.getByTestId("metric-impressions")).getByText("Measured")).toBeInTheDocument();
    expect(screen.getByTestId("metric-impressions").textContent).toContain("80");
    expect(within(screen.getByTestId("metric-difficulty")).getByText("Estimate")).toBeInTheDocument();
    expect(screen.getByTestId("metric-ctr").textContent).toContain("Not available");
    expect(within(screen.getByTestId("metric-competition")).getByText("Not checked")).toBeInTheDocument();
    expect(screen.getByTestId("metric-clicks").textContent).toContain("0");  // a measured zero stays a zero
  });

  it("shows the recommendation, service fit, confidence and what could not be measured", () => {
    render(<KeywordEvidence r={ROW} />);
    expect(screen.getByTestId("rec-action").textContent).toContain("Improve Existing Content");
    expect(screen.getByText("Verified service")).toBeInTheDocument();
    expect(screen.getByText("Confidence: high")).toBeInTheDocument();
    expect(screen.getByText("Matches a verified service")).toBeInTheDocument();
    expect(screen.getByText(/What could not be measured \(4\)/)).toBeInTheDocument();
    expect(screen.getByText(/No free source provides search volume/)).toBeInTheDocument();
  });

  it("marks keywords for services the business does not offer as not recommended", () => {
    const off = { ...ROW, keyword: "alternative medicine near me", confidence: "not_applicable",
      service_fit: { status: "not_verified", service: null, explanation: "Asks for a service that is not among the verified services." },
      recommendation: { ...ROW.recommendation, action: "Confirm the service first: not in your verified services", priority_groups: [], recommended: false } };
    render(<KeywordEvidence r={off} />);
    expect(screen.getByText("Not a verified service")).toBeInTheDocument();
    expect(screen.getByText("Confidence: n/a")).toBeInTheDocument();
    expect(screen.getByTestId("rec-action").textContent).toContain("Confirm the service first");
  });

  it("lists the evidence order and the rejected keywords", () => {
    const report = { metric_states: {}, keywords: [ROW], recommended_order: [ROW.keyword],
      rejected_keywords: [{ keyword: "alternative medicine near me", reason: "Not among the verified services." }] };
    render(<EvidenceSummary report={report} />);
    expect(screen.getByTestId("recommended-order").textContent).toContain("iso 9001 consulting bloomingdale");
    expect(screen.getByTestId("rejected-keywords").textContent).toContain("alternative medicine near me");
  });

  it("renders nothing for an old report without evidence", () => {
    const { container } = render(<EvidenceSummary report={{ keywords: [] }} />);
    expect(container.textContent).toBe("");
  });
});

describe("Search Console sync facts", () => {
  it("shows property type, last successful sync, stored history and anonymised queries", () => {
    render(<MemoryRouter><SyncFacts d={{
      sync: { property: "sc-domain:example.com", property_kind: "domain", last_success_at: "2026-12-18T10:12:01", last_success_period: { start: "2026-09-18", end: "2026-12-16" },
        last_attempt_status: "completed", stored_period: { start: "2026-09-08", end: "2026-12-16" } },
      page_totals: { clicks: 16, impressions: 6361, ctr: 0.0025 }, anonymised_queries: { impressions: 704, share: 0.111, explanation: "Not zero." },
    }} /></MemoryRouter>);
    const f = screen.getByTestId("gsc-sync-facts");
    expect(f.textContent).toContain("Domain property");
    expect(f.textContent).toContain("6,361 impressions");
    expect(f.textContent).toContain("704 impressions (11.1%)");
  });

  it("says Not available instead of zero when there is no sync or page data", () => {
    render(<MemoryRouter><SyncFacts d={{ sync: { property: "https://example.com/", property_kind: "url_prefix", last_attempt_status: "failed", last_error: "Search Console API error 401" },
      page_totals: null, anonymised_queries: null }} /></MemoryRouter>);
    const f = screen.getByTestId("gsc-sync-facts");
    expect(f.textContent).toContain("URL-prefix property");
    expect(f.textContent).toContain("Not available (no successful sync recorded)");
    expect(f.textContent).toContain("Not available (no page-level data synced)");
    expect(f.textContent).toContain("Last sync failed: Search Console API error 401");
  });
});
