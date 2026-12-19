import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 7, name: "Demo", url: "https://demo.test/", domain: "demo.test" }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
vi.mock("recharts", async (orig) => ({ ...(await orig<typeof import("recharts")>()), ResponsiveContainer: ({ children }: { children: JSX.Element }) => <div>{children}</div> }));
import GrowthPlan from "../pages/GrowthPlan";

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const item = (over: object) => ({ id: "x", section: "existing_pages", title: "Improve PPC", url: "https://demo.test/ppc/", priority: "high", reason: "Shown for 3 searches.",
  evidence: ["“ppc chicago”: 80 impressions"], steps: ["Meta description: missing"], effort: "medium", status: "pending", category: "existing_pages", ...over });
const plan = {
  cards: { health_score: 72, critical_issues: 2, high_priority_opportunities: 3, existing_pages_to_improve: 1, new_page_opportunities: 1, commercial_keyword_opportunities: null, pending_actions: 9 },
  executive_summary: ["Health score 72/100 from the latest crawl."], data_notes: ["Google Analytics 4 is not connected."], generated_for: { search_console: { start: "2026-11-08", end: "2026-12-05" } },
  sections: {
    technical: { items: [item({ id: "t1", section: "technical", title: "Broken internal links (3 URLs)", priority: "high", finding_type: "confirmed" })],
      broken_links: [{ source_page: "https://demo.test/a/", destination: "https://demo.test/gone/", anchor: "Old page", status: 404, internal: true, fix: "Point it elsewhere.", verification: "Recheck." }] },
    search_console: { note: "Impressions are not search volume.", cannibalised: [], queries: [{ query: "ppc chicago", intent: "commercial", impressions: 80, clicks: 2, ctr: 2.5, position: 12,
      ranking_url: "https://demo.test/ppc/", ranking_url_label: null, current_title: "PPC | Demo", current_h1: "PPC", cannibalised: false, pages: [] },
      { query: "orphan query", intent: "informational", impressions: 5, clicks: 0, ctr: 0, position: 50, ranking_url: null, ranking_url_label: "Ranking page not identified", current_title: null, current_h1: null, cannibalised: false, pages: [] }] },
    existing_pages: { items: [item({ id: "e1", page_report: "https://demo.test/ppc/", recommendation_ids: [5], performance: { impressions: 80, clicks: 2, ctr: 2.5, position: 12 } })] },
    new_pages: { items: [item({ id: "n1", section: "new_pages", title: "Supporting article: Choosing an agency", classification: "supporting_article", classification_label: "Supporting article",
      topic: "Choosing an agency", related_keywords: ["choosing an agency"], slug: "/choosing-agency/", primary_keyword: "choosing an agency", intent: "informational", gap_id: null }),
      item({ id: "n2", section: "new_pages", title: "Not relevant unless you offer it: Welding", classification: "not_relevant", classification_label: "Not relevant unless you offer it" })] },
    content: { queries: [], note: "n" }, competitors: { items: [], note: "Research only." },
    internal_linking: { weak_pages: [], broken_internal: [{}], navigation: [] }, conversion: { items: [], note: "n" },
    roadmap: { tasks: [{ window: "1-30", title: "Broken internal links (3 URLs)", url: "https://demo.test/a/", priority: "high", effort: "low", owner: "Developer / site admin", instructions: ["Fix"], dependencies: [], completion: "A new crawl no longer finds this issue." }] },
    tracking: { period: null, current: null, previous: null, changes_by_status: {}, measurements: [], note: "Observational." },
  },
};

describe("GrowthPlan", () => {
  it("shows cards, sections and evidence, hides irrelevant ideas, links to the page report and drafts a new page", async () => {
    const calls: { url: string; body?: string }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url: String(url), body: init?.body as string | undefined });
      if (String(url).includes("new-page-draft")) return json({ change: { id: 44 } });
      return json(plan);
    }));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}><MemoryRouter><GrowthPlan /></MemoryRouter></QueryClientProvider>);
    expect(await screen.findByText("72/100")).toBeInTheDocument();
    expect(screen.getByText("Commercial keyword opportunities").parentElement?.textContent).toContain("Not available");  // null is not shown as 0
    for (const s of ["Executive summary", "Website health", "Search Console", "Existing pages", "New pages", "Competitors", "Internal linking", "Conversion", "30/60/90 roadmap", "Tracking"])
      expect(screen.getByRole("link", { name: s })).toBeInTheDocument();
    expect(screen.getByText("Ranking page not identified")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open page report" })).toHaveAttribute("href", "/page-report?url=https%3A%2F%2Fdemo.test%2Fppc%2F&rec=5");
    expect(screen.queryByText("Not relevant unless you offer it: Welding")).toBeNull();
    fireEvent.click(screen.getByText("Show ideas marked not relevant"));
    expect(screen.getByText("Not relevant unless you offer it: Welding")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Priority"), { target: { value: "low" } });
    expect(screen.queryByText("Broken internal links (3 URLs)", { selector: "div" })).toBeNull();
    fireEvent.change(screen.getByLabelText("Priority"), { target: { value: "" } });
    fireEvent.click(screen.getAllByRole("button", { name: "Generate full draft (AI)" })[0]);
    expect(await screen.findByText(/Saved as suggested change #44 \(not published\)/)).toBeInTheDocument();
    expect(JSON.parse(calls.find((c) => c.url.includes("new-page-draft"))!.body!)).toMatchObject({ topic: "Choosing an agency", keywords: ["choosing an agency"] });
  });
});
