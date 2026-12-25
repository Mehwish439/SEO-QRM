import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 7, name: "Demo", url: "https://demo.test/", domain: "demo.test" }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
import Strategies from "../pages/Strategies";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const wrap = () => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter><Strategies /></MemoryRouter></QueryClientProvider>);

const comps = [{ factor: "Business value", points: 25, max: 25, why: "Transactional intent, matches a verified service" },
  { factor: "Search opportunity", points: 20, max: 25, why: "507 impressions" }];
const opp = { id: "op:1", kind: "page", category: "keyword_opportunities", category_label: "Keyword opportunities", title: "Improve the PPC page",
  problem: "Shown for 34 searches on positions 4-20.", urls: ["https://demo.test/ppc/"], keywords: ["ppc chicago"],
  evidence: [{ text: "“ppc chicago”: 80 impressions, 0 clicks, position 12.2", source: "Search Console 2026-11-24 to 2026-12-21" }], score: 57, priority: "high",
  score_detail: comps, why_priority: "Ranked by business value and search opportunity.", effort: "medium", confidence: "high", dependencies: [], success_measure: null,
  suggested_steps: ["Rewrite the title."] };
const strategy = (o: object = {}) => ({ id: 11, site_id: 7, title: "Win the PPC searches near page one", category: "keyword_opportunities", category_label: "Keyword opportunities",
  objective: "More clicks from searches the PPC page already appears for.", problem: "Shown but not clicked.",
  evidence: [{ ref: "O1.E1", text: "“ppc chicago”: 80 impressions, 0 clicks, position 12.2", source: "Search Console 2026-11-24 to 2026-12-21", opportunity_id: "op:1", opportunity: "Improve the PPC page" }],
  urls: ["https://demo.test/ppc/"], keywords: ["ppc chicago"], actions: ["Rewrite the title and description.", "Add an FAQ section."], dependencies: ["Fix the H1 first."],
  success_criteria: ["Search Console clicks for the page, 28 days after publishing."], impact_direction: "Should earn more clicks.", difficulty: "low", priority: "high",
  priority_score: 57, priority_detail: { score: 57, components: comps, why: "Ranked by business value and search opportunity.", from_opportunity: "Improve the PPC page",
    basis: "QRM priority score of the highest-scoring opportunity this strategy cites." },
  ai_priority: "medium", ai_priority_reason: "Snippet work is quick.", opportunity_ids: ["op:1"], status: "new", status_label: "New", outcome: null, notes: "", edited: false,
  origin: "AI-generated", ai_provider: "groq", ai_model: "llama-3.3-70b", prompt_version: "seo_strategies/v1", baseline: null, job_id: 3,
  allowed_transitions: ["under_review", "approved", "rejected"], editable: true, created_at: "2026-12-24T10:00:00", updated_at: null, started_at: null, completed_at: null,
  history: [{ id: 1, kind: "created", from_status: null, to_status: "new", changes: { provider: "groq", model: "llama-3.3-70b" }, note: "", user_id: 1, created_at: "2026-12-24T10:00:00" }], ...o });
const dashboard = (o: object = {}) => ({ opportunities: { total: 47, high: 5, medium: 22, low: 20 }, categories: [{ id: "keyword_opportunities", label: "Keyword opportunities", count: 8 }],
  performance: { search_console: { period: { start: "2026-11-24", end: "2026-12-21" }, current: { impressions: 5906, clicks: 7, ctr: 0.12 }, previous: { impressions: 3775, clicks: 6, ctr: 0.16 } },
    site_health: { current: 64.1, previous: null }, note: "Observed changes, not proof of cause." },
  sources: [{ source: "search_console", label: "Google Search Console", state: "available", detail: "Query-page data" },
    { source: "search_volume", label: "Search volume", state: "unavailable", detail: "No free official source." }],
  strategies: { all: 1, awaiting_approval: 1, in_progress: 0, completed: 0, by_status: {}, high_priority_open: 1 }, tables_ready: true,
  next_actions: [{ type: "strategy", id: 11, action: "Review", title: "Win the PPC searches near page one", priority: "high", status: "new" }], ...o });
const status = (o: object = {}) => ({ ai: { enabled: true, provider: "groq", model: "llama-3.3-70b" }, running_job_id: null, last_run: null, tables_ready: true, ...o });
const list = (items = [strategy()]) => ({ items, total: items.length, counts: {}, categories: [{ id: "keyword_opportunities", label: "Keyword opportunities", count: 1 }],
  statuses: [{ id: "new", label: "New" }, { id: "approved", label: "Approved" }] });

function api(routes: Record<string, (url: string, init?: RequestInit) => unknown>, calls: string[] = []) {
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push(`${init?.method ?? "GET"} ${url}`);
    const path = String(url).split("?")[0];
    for (const [k, fn] of Object.entries(routes).sort((a, b) => b[0].length - a[0].length)) if (path.endsWith(k)) { const r = fn(String(url), init); return r instanceof Response ? r : json(r); }
    return json({ detail: "not mocked" }, 404);
  }));
  return calls;
}
const base = (extra: Record<string, (url: string, init?: RequestInit) => unknown> = {}) => ({
  "/strategy-engine/status": () => status(), "/strategy-engine/dashboard": () => dashboard(), "/sites/7/strategies": () => list(),
  "/strategy-engine/opportunities": () => ({ opportunities: [opp], categories: [{ id: "keyword_opportunities", label: "Keyword opportunities", count: 1 }], coverage: { "op:1": [11] },
    scoring: "QRM priority score orders the work." }),
  "/strategies/11": () => strategy(),
  ...extra,
});

describe("AI Strategies", () => {
  it("shows the dashboard figures, performance with Not available for missing data, next actions and the provider", async () => {
    api(base());
    wrap();
    await screen.findByTestId("strategy-list");
    const stat = (label: string) => screen.getAllByText(label).find((el) => el.tagName === "DT")!.parentElement?.textContent;
    expect(stat("Opportunities")).toContain("47");
    expect(screen.getByText("Awaiting approval").parentElement?.textContent).toContain("1");
    const perf = screen.getByTestId("performance").textContent ?? "";
    expect(perf).toContain("5,906"); expect(perf).toContain("64.1/100");
    expect(screen.getByTestId("ai-provider").textContent).toContain("groq · llama-3.3-70b");
    expect(screen.getByTestId("next-actions").textContent).toContain("Review: Win the PPC searches near page one");
    expect(within(screen.getByTestId("strategy-list")).getByText("New")).toBeTruthy();
  });

  it("passes the filters to the API", async () => {
    const calls = api(base());
    wrap();
    await screen.findByTestId("strategy-list");
    fireEvent.change(screen.getByLabelText("Priority"), { target: { value: "high" } });
    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "approved" } });
    fireEvent.change(screen.getByLabelText("Created from"), { target: { value: "2026-12-01" } });
    await waitFor(() => expect(calls.some((c) => c.includes("/sites/7/strategies") && c.includes("priority=high") && c.includes("status=approved") && c.includes("date_from=2026-12-01"))).toBe(true));
  });

  it("lists opportunities with their evidence, sources and score breakdown", async () => {
    api(base());
    wrap();
    fireEvent.click(await screen.findByRole("tab", { name: /Opportunities/ }));
    const row = await screen.findByTestId("opportunity");
    expect(row.textContent).toContain("Improve the PPC page"); expect(row.textContent).toContain("Has a strategy");
    fireEvent.click(within(row).getByText("Improve the PPC page"));
    expect(screen.getByTestId("evidence").textContent).toContain("Search Console 2026-11-24 to 2026-12-21");
    expect(screen.getByTestId("score-detail").textContent).toContain("Business value");
    fireEvent.click(screen.getByRole("tab", { name: /Data sources/ }));
    expect(screen.getByTestId("sources").textContent).toContain("Search volumeUnavailable");
  });

  it("starts one generation job and shows a failed run's real error", async () => {
    let jobDone = false;
    const calls = api(base({
      "/strategy-engine/generate": () => json({ job_id: 5, provider: "groq", model: "llama-3.3-70b" }, 202),
      "/jobs/5": () => { jobDone = true; return { id: 5, kind: "seo_strategies", status: "failed", progress: 1, message: null, error: "groq failed: Rate limit reached. No strategies were saved; the evidence is unchanged.", result: {} }; },
      "/strategy-engine/status": () => status(jobDone ? { last_run: { job_id: 5, status: "failed", error: "groq failed: Rate limit reached. No strategies were saved; the evidence is unchanged.", result: {}, finished_at: "2026-12-24T10:05:00" } } : {}),
    }));
    wrap();
    fireEvent.click(await screen.findByRole("button", { name: /Generate strategies/ }));
    await waitFor(() => expect(screen.getByTestId("last-run").textContent).toContain("Rate limit reached"));
    expect(calls.filter((c) => c.startsWith("POST") && c.includes("/generate")).length).toBe(1);
  });

  it("disables generation and says why when AI is not configured", async () => {
    api(base({ "/strategy-engine/status": () => status({ ai: { enabled: false, reason: "No AI provider is configured." } }) }));
    wrap();
    await screen.findByText(/AI is disabled: No AI provider is configured/);
    expect((screen.getByRole("button", { name: /Generate strategies/ }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("opens a strategy with evidence, pages, priority reasoning and history, and approves it", async () => {
    const calls = api(base({ "/strategies/11/status": (_u, init) => strategy({ status: JSON.parse(String(init?.body)).to, status_label: "Approved", allowed_transitions: ["in_progress"] }) }));
    wrap();
    fireEvent.click(await within(await screen.findByTestId("strategy-list")).findByText("Win the PPC searches near page one"));
    const d = await screen.findByTestId("strategy-detail");
    expect(d.textContent).toContain("QRM score 57/100"); expect(d.textContent).toContain("AI suggested: medium");
    expect(d.textContent).toContain("O1.E1"); expect(d.textContent).toContain("Rewrite the title and description.");
    expect(d.textContent).toContain("A direction, not a forecast");
    expect(screen.getByTestId("history").textContent).toContain("Created by groq (llama-3.3-70b)");
    fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(calls.some((c) => c === "POST /api/strategies/11/status")).toBe(true));
    await screen.findByRole("button", { name: "Start implementation" });
  });

  it("requires a reason to reject and sends edits with the priority reason", async () => {
    const bodies: any[] = [];
    api(base({
      "/strategies/11/status": (_u, init) => { bodies.push(JSON.parse(String(init?.body))); return strategy({ status: "rejected", status_label: "Rejected", allowed_transitions: ["under_review"], editable: false }); },
      "/strategies/11": (_u, init) => { if (init?.method === "PATCH") { bodies.push(JSON.parse(String(init.body))); return strategy({ priority: "low", edited: true }); } return strategy(); },
    }));
    wrap();
    fireEvent.click(await within(await screen.findByTestId("strategy-list")).findByText("Win the PPC searches near page one"));
    await screen.findByTestId("strategy-detail");
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.change(screen.getByDisplayValue("High"), { target: { value: "low" } });
    fireEvent.change(await screen.findByLabelText(/Why change the priority/), { target: { value: "Waiting for the redesign" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(bodies[0]).toMatchObject({ priority: "low", priority_reason: "Waiting for the redesign", actions: ["Rewrite the title and description.", "Add an FAQ section."] }));
    fireEvent.click(await screen.findByRole("button", { name: "Reject" }));
    const dialog = await screen.findByRole("dialog", { name: "Reject this strategy" });
    const confirm = within(dialog).getByRole("button", { name: "Reject" }) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);
    fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: "Not a service we offer" } });
    fireEvent.click(confirm);
    await waitFor(() => expect(bodies[1]).toEqual({ to: "rejected", note: "Not a service we offer" }));
  });

  it("shows the before/after measurement with its caveat once implementation started", async () => {
    api(base({
      "/strategies/11/measurement": () => ({ status: "collecting", days_after: 21, message: "21 of 28 days after completion are available.", before_period: { start: "2026-10-01", end: "2026-10-21" },
        after_period: { start: "2026-11-01", end: "2026-11-21" }, totals: { clicks: { before: 10, after: 15, change: 5, change_pct: 50 }, impressions: { before: 400, after: 380, change: -20, change_pct: -5 },
          ctr: { before: 0.025, after: 0.0395, change: 0.0145, change_pct: 58 }, position: { before: null, after: 9.1, change: null, change_pct: null } },
        health: { before: null, after: { score: 70 }, note: null }, note: "Observational comparison: the change happened after the work, which does not prove the work caused it.",
        position_note: "A lower position number is better.", keywords: [], keywords_visibility: null }),
      "/strategies/11": () => strategy({ status: "completed", status_label: "Completed", started_at: "2026-10-22T00:00:00", completed_at: "2026-10-31T00:00:00", allowed_transitions: ["needs_reassessment"], editable: false }),
    }));
    wrap();
    fireEvent.click(await within(await screen.findByTestId("strategy-list")).findByText("Win the PPC searches near page one"));
    const m = await screen.findByTestId("measurement");
    expect(m.textContent).toContain("21 of 28 days"); expect(m.textContent).toContain("+5 (+50%)");
    expect(m.textContent).toContain("Not available");  // no position before: never shown as 0
    expect(m.textContent).toContain("does not prove");
    expect(screen.getByRole("button", { name: "Successful" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();  // completed strategies are locked
  });

  it("says when strategy storage is not migrated yet, while still showing the evidence", async () => {
    api(base({ "/strategy-engine/dashboard": () => dashboard({ tables_ready: false, strategies: null, next_actions: [] }), "/strategy-engine/status": () => status({ tables_ready: false }) }));
    wrap();
    await screen.findByText(/migration 0013 runs the next time the backend starts/);
    expect(screen.getByText("Awaiting approval").parentElement?.textContent).toContain("Not available");
    expect((screen.getByRole("button", { name: /Generate strategies/ }) as HTMLButtonElement).disabled).toBe(true);
  });
});
