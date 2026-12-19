import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ChangeModal, MeasurementTable, OpportunityModal } from "../components/optimization";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
function mount(ui: JSX.Element) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });

const change = (o: any = {}) => ({
  id: 7, opportunity_id: 3, url: "https://demo.test/about/", element: "title", element_label: "Title tag", original_value: "About", proposed_value: "About Demo Co | Demo",
  rationale: "r", details: {}, target_query: "demo co", high_impact: false, status: "suggested", source: "ai", ai_provider: "groq:llama", applied_via: null, applied_at: null,
  baseline: {}, created_at: "2026-12-01T10:00:00", updated_at: "2026-12-01T10:00:00", allowed_transitions: ["under_review", "approved", "rejected"], editable: true,
  can_publish_automatically: false, publish_note: "No connected integration can write to the website. Publish the approved text yourself, then mark it applied.",
  variations: [
    { id: 1, label: "A", value: "About Demo Co | Demo", rationale: "uses the query", selected: true,
      metrics: { measure: 20, unit: "characters", recommended: [30, 60], within_recommended: false, query_words_covered: "2/2", target_query: "demo co" } },
    { id: 2, label: "B", value: "Who We Are at Demo Co, the Friendly Demo Company | Demo", rationale: "longer", selected: false,
      metrics: { measure: 55, unit: "characters", recommended: [30, 60], within_recommended: true, query_words_covered: "2/2", target_query: "demo co", numbers_not_in_page_data: ["40%"] } },
  ],
  versions: [{ id: 1, kind: "original", value: "About", note: "Value seen by the latest crawl", created_at: "2026-12-01T10:00:00", change_id: 7 }],
  element_history: [], log: [], measurements: [], ...o,
});

describe("ChangeModal", () => {
  it("shows the original next to each variation with measured text metrics and an approximate preview", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(change())));
    mount(<ChangeModal id={7} onClose={() => {}} />);
    expect(await screen.findByText("Original (latest crawl)")).toBeTruthy();
    expect(screen.getByText("Variation A")).toBeTruthy();
    expect(screen.getByText("Variation B")).toBeTruthy();
    expect(screen.getByText("20 characters (outside range)")).toBeTruthy();
    expect(screen.getByText("55 characters")).toBeTruthy();
    expect(screen.getByText("numbers not found on the page: 40%")).toBeTruthy();
    expect(screen.getAllByText(/approximate preview/).length).toBe(2);
    expect(screen.getByText(/cannot write|No connected integration can write/)).toBeTruthy();
    expect(screen.getByText("AI-written · groq:llama")).toBeTruthy();
  });

  it("only lets a user mark a change published after confirming they published it", async () => {
    const posts: any[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") { posts.push(JSON.parse(String(init.body))); return json(change({ status: "applied", allowed_transitions: ["monitoring", "reverted"] })); }
      return json(change({ status: "approved", allowed_transitions: ["applied", "under_review", "rejected"], editable: false }));
    }));
    mount(<ChangeModal id={7} onClose={() => {}} />);
    fireEvent.click(await screen.findByText("Mark as published…"));
    const confirm = screen.getByText("Confirm").closest("button")!;
    expect(confirm.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText(/I have published this exact text/));
    expect(confirm.disabled).toBe(false);
    fireEvent.click(confirm);
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].to).toBe("applied");
    expect(posts[0].applied_on).toMatch(/^\d{4}-\d{2}-\d{2}$/);
  });

  it("requires explicit confirmation before approving a high-impact change", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(change({ element: "canonical", element_label: "canonical", high_impact: true, variations: [] }))));
    mount(<ChangeModal id={7} onClose={() => {}} />);
    fireEvent.click(await screen.findByText("Approve"));
    const confirm = screen.getByText("Confirm").closest("button")!;
    expect(confirm.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText(/I confirm this change to indexing/));
    expect(confirm.disabled).toBe(false);
  });

  it("renders an internal link from the stored paragraph without injecting HTML", async () => {
    const para = "Read our guide about demo services before you start.";
    vi.stubGlobal("fetch", vi.fn(async () => json(change({
      element: "internal_link", element_label: "Internal link", original_value: para, variations: [],
      proposed_value: para.replace("demo services", '<a href="https://demo.test/services/">demo services</a>'),
      details: { paragraph: para, anchor: "demo services", target_url: "https://demo.test/services/", source_url: "https://demo.test/about/" },
    }))));
    mount(<ChangeModal id={7} onClose={() => {}} />);
    const a = await screen.findByRole("link", { name: "demo services" });
    expect(a.getAttribute("href")).toBe("https://demo.test/services/");
    expect(screen.getByText("Current paragraph (read live)")).toBeTruthy();
  });
});

describe("OpportunityModal", () => {
  it("labels measured and estimated evidence and says impact is an estimate", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({
      id: 3, type: "striking_distance", type_label: "Query close to page one", url: "https://demo.test/about/", query: "demo co", title: "“demo co” ranks at position 9",
      summary: "s", data_sources: ["gsc"], priority: 80, difficulty: "moderate", impact: "medium", impact_basis: "About 12 more clicks", confidence: "medium",
      confidence_reason: "One window", high_impact_change: false, status: "open", ai_explanation: null, ai_provider: null, first_seen_at: "2026-12-01T10:00:00",
      last_seen_at: "2026-12-01T10:00:00", resolved_at: null, changes_list: [], log: [], suggested_element: "title",
      evidence: [{ label: "Impressions (28 days)", value: 300, source: "Search Console", kind: "measured" },
        { label: "Extra clicks", value: 12, source: "generic CTR curve", kind: "estimate" }, { label: "LCP", value: null, source: "PageSpeed", kind: "measured" }],
    })));
    mount(<OpportunityModal id={3} elements={{ title: "Title tag" }} onClose={() => {}} onOpenChange={() => {}} />);
    expect(await screen.findByText("impact medium (estimate)")).toBeTruthy();
    expect(screen.getAllByText("measured").length).toBe(2);
    expect(screen.getByText("estimate")).toBeTruthy();
    expect(screen.getByText("Not available")).toBeTruthy();
    expect(screen.getByText("Generate with AI")).toBeTruthy();
    expect(screen.getByText("Find internal link spots for this page")).toBeTruthy();
  });
});

describe("MeasurementTable", () => {
  it("shows waiting windows and never shows 0 for missing CTR", () => {
    const fig = (c: number, i: number) => ({ start: "2026-10-01", end: "2026-10-28", clicks: c, impressions: i, ctr: i ? c / i : null, position: i ? 5 : null, days_with_data: 28, days: 28 });
    render(<MeasurementTable measurements={[
      { window_days: 7, status: "measured", verdict: "insufficient_data", before: { ...fig(0, 0), assessment: { reason: "Needs at least 10 clicks" } }, after: fig(0, 0), site_before: fig(10, 100), site_after: fig(10, 100), confounders: [], measured_at: "" },
      { window_days: 28, status: "waiting", verdict: "", before: {} as any, after: {} as any, site_before: {} as any, site_after: {} as any, confounders: [{ kind: "waiting", detail: "Needs Search Console data up to 2027-01-01." }], measured_at: "" },
    ]} />);
    expect(screen.getAllByText(/Not available/).length).toBeGreaterThan(0);
    expect(screen.getByText("Not enough data")).toBeTruthy();
    expect(screen.getByText(/Waiting: Needs Search Console data up to 2027-01-01/)).toBeTruthy();
  });
});
