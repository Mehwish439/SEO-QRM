import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 7, name: "Demo", url: "https://demo.test/", domain: "demo.test" }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
vi.mock("recharts", async (orig) => ({ ...(await orig<typeof import("recharts")>()), ResponsiveContainer: ({ children }: { children: JSX.Element }) => <div>{children}</div> }));
import GrowthPlan from "../pages/GrowthPlan";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const brief = { id: "br:audit", h1: "Google Shopping Ads Audit", objective: "Turn searches into enquiries.", target_audience: ["Not available: add a verified audience to the Business Profile."],
  outline: [{ h2: "What the audit covers", h3: ["Feed quality"] }], outline_note: "", questions: ["How long does an audit take?"], questions_note: "",
  internal_links: [{ from: "this page", to: "https://demo.test/ppc/", anchor: "PPC management" }], cta: { text: "Request an audit", destination: "https://demo.test/contact/" },
  competitor_insights: ["rival.test has a page for this search."], facts_to_confirm: ["Confirm the business offers this service before publishing."] };
const task = (over: object) => ({ id: "t", kind: "page", window: "1-30", title: "Improve PPC page", url: "https://demo.test/ppc/", keyword: "ppc management", priority: "high", effort: "medium",
  owner: "SEO", instructions: ["Rewrite the title"], dependencies: [], completion: "Done", expected_benefit: "More qualified visits are likely; no figure is promised.",
  success_measure: "Search Console impressions and CTR for the page", score: 64, why_now: "Ranked by business relevance and opportunity.", quick_win: false, ...over });
const plan = {
  cards: { health_score: 72, critical_issues: 0, high_priority_opportunities: 1, existing_pages_to_improve: 1, new_page_opportunities: 1, commercial_keyword_opportunities: 3, pending_actions: 2,
    topic_clusters: 1, content_opportunities: 1, technical_tasks: 1, quick_wins: 1 },
  strategy: { overview: { status: "limited", basis: "Search Console queries", limits: ["Run keyword research for search volume and competitor gaps."] }, stage2: { available: false },
    safety: "Planning only: nothing here changes your website." },
  executive_summary: [], data_notes: [], generated_for: {},
  sections: {
    technical: { items: [{ id: "t1", section: "technical", title: "Missing canonical", url: "https://demo.test/a/", priority: "medium", reason: "r", evidence: [], steps: [], effort: "low", status: "pending",
      category: "technical", business_impact: "Search engines may index a duplicate.", certainty: "Confirmed by the crawl", verification: "Recrawl the page." }], broken_links: [] },
    search_console: { note: "", cannibalised: [], queries: [] },
    existing_pages: { items: [{ id: "e1", section: "existing_pages", title: "Improve PPC", url: "https://demo.test/ppc/", priority: "high", reason: "r", evidence: [], steps: [], effort: "medium",
      status: "pending", category: "existing_pages", primary_keyword: "ppc management", supporting_keywords: ["ppc agency"], problems: ["Title does not name the main search"],
      recommended_headings: { h1: "PPC Management", h2: ["Our process", "FAQ"] }, confidence: "medium" }] },
    new_pages: { items: [] }, content: { queries: [], note: "" }, competitors: { items: [], note: "" },
    internal_linking: { weak_pages: [], broken_internal: [], navigation: [],
      plan: [{ id: "l1", source: "https://demo.test/blog/ads/", destination: "https://demo.test/ppc/", anchor: "PPC management", relationship: "supporting → pillar", reason: "Same topic", confidence: "high" }],
      orphans: [{ page: "https://demo.test/old/", suggestion: "Link it from a related page." }] },
    conversion: { items: [], note: "" },
    clusters: { note: "Grouped from searches.", items: [{ id: "c1", name: "ppc management", main_topic: "PPC management", kind: "service", keyword_count: 4, intent_label: "Commercial",
      primary_keyword: "ppc management", supporting_keywords: ["ppc agency"], pillar_page: "https://demo.test/ppc/", pillar_note: "Best match", supporting_pages: ["https://demo.test/blog/ads/"],
      missing_content: [{ type: "Supporting article", keyword: "ppc cost" }], cannibalisation: [], impressions: 1200, opportunity_score: null, opportunity_score_note: "Needs Stage 2 research",
      business_relevance: "high", business_relevance_note: "", confidence: "medium" }] },
    content_strategy: { note: "", items: [{ id: "cs1", title: "Google Shopping Ads Audit", content_type: "Service page", priority: "medium", confidence: "low", opportunity_score: 48,
      url: "https://demo.test/google-shopping-ads-audit/", primary_keyword: "google shopping ads audit", search_intent: "Commercial", cluster: null, effort: "high", brief }] },
    ctr: { note: "", items: [] }, competitor_strategy: { sets: {}, note: "" },
    roadmap: { note: "Capacity 4 tasks per window.", capacity_per_window: 4,
      tasks: [task({ id: "a", quick_win: true }), task({ id: "r", kind: "review", window: "61-90", title: "Review results", url: null, keyword: null, score: 0 })],
      backlog: [task({ id: "b", title: "Extra blog idea", priority: "low", score: 22 })] },
    tracking: { period: null, current: null, previous: null, changes_by_status: {}, measurements: [], note: "Observational.",
      baseline: { recorded: false, note: "No baseline yet.", items: [], missing_metrics: ["Google Analytics 4 is not connected"] } },
  },
};

function setup(extra?: (url: string, init?: RequestInit) => Response | undefined) {
  const calls: { url: string; method?: string }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url: String(url), method: init?.method });
    return extra?.(String(url), init) ?? json(plan);
  }));
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={qc}><MemoryRouter><GrowthPlan /></MemoryRouter></QueryClientProvider>);
  return calls;
}

describe("Growth Plan: Stage 3 strategy", () => {
  it("shows the overview, clusters, page plan, linking plan, technical impact and roadmap fields", async () => {
    setup();
    expect(await screen.findByText(/Strategy limited: based on Search Console queries/)).toBeInTheDocument();
    for (const s of ["Topic clusters", "Content strategy"]) expect(screen.getByRole("link", { name: s })).toBeInTheDocument();
    expect(screen.getByText("Quick wins").parentElement?.textContent).toContain("1");
    const cl = screen.getByTestId("clusters");
    expect(within(cl).getByText("PPC management")).toBeInTheDocument();
    expect(within(cl).getByText(/Supporting article: “ppc cost”/)).toBeInTheDocument();
    expect(within(cl).getByTitle("Needs Stage 2 research").textContent).toBe("Not available");  // no score is not shown as 0
    const details = screen.getAllByTestId("plan-details");
    expect(details.some((d) => d.textContent?.includes("Confirmed by the crawl") && d.textContent.includes("Recrawl the page."))).toBe(true);
    expect(details.some((d) => d.textContent?.includes("Title does not name the main search") && d.textContent.includes("H2: Our process"))).toBe(true);
    const lp = screen.getByTestId("link-plan");
    expect(within(lp).getByText("/blog/ads/")).toBeInTheDocument();
    expect(within(lp).getByText("“PPC management”")).toBeInTheDocument();
    expect(screen.getByText(/Orphan pages \(1\)/)).toBeInTheDocument();
    expect(screen.getByText("quick win")).toBeInTheDocument();
    expect(screen.getAllByText(/Ranked by business relevance/).length).toBeGreaterThan(0);
    expect(screen.getByText(/Backlog \(1\)/)).toBeInTheDocument();
  });

  it("shows a brief with facts to confirm, and AI suggestions that are not saved", async () => {
    const calls = setup((url) => url.includes("/ai") ? json({ outline: [{ h2: "Feed checks", h3: [] }], questions: [], provider: "openai", model: "gpt-test",
      prompt_version: "content_brief/v1", note: "Suggestions only." }) : undefined);
    const b = await screen.findByTestId("brief");
    expect(within(b).getByText(/Confirm the business offers this service/)).toBeInTheDocument();
    expect(within(b).getByText(/Not available: add a verified audience/)).toBeInTheDocument();
    fireEvent.click(within(b).getByRole("button", { name: "Suggest headings with AI" }));
    const ai = await screen.findByTestId("ai-brief");
    expect(ai.textContent).toContain("content_brief/v1");
    expect(ai.textContent).toContain("Feed checks");
    expect(calls.find((c) => c.url.includes("/growth-plan/briefs/br%3Aaudit/ai"))?.method).toBe("POST");
  });

  it("shows an AI refusal as an error", async () => {
    setup((url) => url.includes("/ai") ? json({ detail: "Privacy settings do not allow sending website data." }, 400) : undefined);
    const b = await screen.findByTestId("brief");
    fireEvent.click(within(b).getByRole("button", { name: "Suggest headings with AI" }));
    expect(await screen.findByText(/Privacy settings do not allow/)).toBeInTheDocument();
  });

  it("records a baseline on request and shows the missing metrics", async () => {
    const calls = setup((url, init) => url.endsWith("/growth-plan/baseline") && init?.method === "POST" ? json({ recorded_at: "2026-12-18T10:00:00", tasks: 1 }) : undefined);
    const bl = await screen.findByTestId("baseline");
    expect(bl.textContent).toContain("Google Analytics 4 is not connected");
    fireEvent.click(within(bl).getByRole("button", { name: "Record baseline" }));
    await vi.waitFor(() => expect(calls.some((c) => c.url.endsWith("/sites/7/growth-plan/baseline") && c.method === "POST")).toBe(true));
  });
});
