import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SerpDiscovery } from "../components/serpDiscovery";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const wrap = (ui: JSX.Element) => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>);

const opp = (o: any = {}) => ({
  id: "q1", query: "ppc management springfield", kind: "location", kind_label: "Location-based", intent: "commercial", local: true, service: "PPC management",
  relevance: "verified_service", why_relevant: "Matches the verified service “PPC management”.", sources: [{ source: "business_profile", detail: "verified service" }],
  search_console: null, serp: { provider: "searxng", collected_at: "2026-12-18T10:00:00+00:00", results: 5, status: "collected", error: null, from_previous_run: null,
    note: "Positions are the order of searxng's answer for this query, not verified Google rankings." },
  own_results: [{ position: 3, url: "https://agency.test/ppc/" }],
  competitors: [{ position: 1, url: "https://rival.test/ppc/", domain: "rival.test", title: "Rival", page_type: "service", known_competitor: true }],
  formats: { service: 3, directory: 1 }, common_topics: [{ topic: "audits", results: 4 }],
  matching_page: { url: "https://agency.test/ppc/", title: "PPC", type_label: "Service page", match: "its title, headings and text cover the search" },
  content_gaps: ["audits"], action: { type: "optimize", label: "Optimise the existing page", detail: "Make it the focus of https://agency.test/ppc/.", page: "https://agency.test/ppc/", new_page: false },
  priority: "High", confidence: "High", confidence_reason: "Full page of results.", value: ["Directly about a service the business offers (PPC management)."],
  metrics_note: "Search volume, CPC and keyword difficulty are not available from free sources and are not estimated here.", ...o });

const result = (o: any = {}) => ({ status: "completed", message: "1 of 1 queries returned results from searxng.", provider: "searxng",
  market: { country: "us", lang: "en", country_name: "United States", country_source: "saved", assumed: false }, missing: [],
  inputs: { services: ["PPC management"], places: ["springfield"], has_profile: true, pages: 4, gsc_queries: 0, keyword_job: null },
  opportunities: [opp()], rejected: [{ query: "agency reviews", reason: "Branded search" }], more_queries: [], queries_considered: 9,
  started_at: "2026-12-18T10:00:00+00:00", finished_at: "2026-12-18T10:01:00+00:00", metrics_note: "Search volume, CPC and keyword difficulty are not available.", ...o });

describe("Discover SERP Opportunities", () => {
  it("starts discovery with only country and language, then shows queries, intent, pages, gaps, priority, confidence and source", async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    let done = false;
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url: String(url), init });
      if (String(url).endsWith("/serp/discover") && init?.method === "POST") return json({ job_id: 55 });
      if (String(url).includes("/jobs/55")) { done = true; return json({ id: 55, kind: "serp_discovery", status: "completed", progress: 1, message: null, error: null, result: {} }); }
      if (String(url).includes("/discover/55/add")) return json({ created: 1, updated: 0, message: "Added to the Action Center and the Growth Plan as suggestions. Nothing was changed on your website." });
      if (String(url).endsWith("/serp/discover")) return json(done ? { latest: { job_id: 55 }, shown: { job_id: 55, created_at: "x", result: result() }, kept_previous: false }
        : { latest: null, shown: null, kept_previous: false, history: [] });
      return json({});
    }));
    wrap(<SerpDiscovery siteId={7} />);
    expect(await screen.findByText("No discovery run yet for this project.")).toBeInTheDocument();
    expect(screen.queryByLabelText(/Keyword/)).toBeNull(); // no keyword entry
    fireEvent.change(screen.getByLabelText("Country"), { target: { value: "US" } });
    fireEvent.click(screen.getByRole("button", { name: "Discover SERP Opportunities" }));
    await waitFor(() => expect(calls.some((c) => c.init?.method === "POST" && JSON.parse(String(c.init.body)).country === "us")).toBe(true));
    expect(await screen.findByText("ppc management springfield")).toBeInTheDocument();
    for (const t of ["Location-based", "commercial", "Verified service", "High priority", "High confidence"]) expect(screen.getByText(t)).toBeInTheDocument();
    expect(screen.getByText(/Optimise the existing page/)).toBeInTheDocument();
    expect(screen.getByText(/5 results · searxng · 2026-12-18/)).toBeInTheDocument();
    fireEvent.click(screen.getByText("ppc management springfield"));
    expect(screen.getByText(/not verified Google rankings/)).toBeInTheDocument();
    expect(screen.getByText("saved competitor")).toBeInTheDocument();
    expect(screen.getByText(/Content gaps:/)).toBeInTheDocument();
    // review, then add to the Growth Plan
    expect(screen.getByRole("button", { name: "Add to Growth Plan" })).toBeDisabled();
    fireEvent.click(screen.getByLabelText("Select ppc management springfield"));
    fireEvent.click(screen.getByRole("button", { name: "Add to Growth Plan" }));
    expect(await screen.findByText(/Nothing was changed on your website/)).toBeInTheDocument();
    const add = calls.find((c) => c.url.includes("/discover/55/add"))!;
    expect(JSON.parse(String(add.init!.body))).toEqual({ ids: ["q1"], target: "growth_plan" });
  });

  it("labels qualified results by category and says how many unrelated results were set aside", async () => {
    const comps = [
      { position: 1, url: "https://acme.test/seo-chicago/", domain: "acme.test", title: "Acme", page_type: "service", known_competitor: false,
        category: "direct_competitor", category_label: "Direct competitor", category_reason: "offers the searched service in Chicago" },
      { position: 2, url: "https://clutch.co/seo-firms/chicago", domain: "clutch.co", title: "Top 10", page_type: "directory", known_competitor: false,
        category: "directory", category_label: "Directory or aggregator", category_reason: "it competes for the search but is not a business competitor" }];
    vi.stubGlobal("fetch", vi.fn(async () => json({ latest: { job_id: 8 }, shown: { job_id: 8, created_at: "x",
      result: result({ opportunities: [opp({ competitors: comps, relevant_results: 3, excluded_results: { Irrelevant: 2, "Social platform": 1 } })] }) }, kept_previous: false })));
    wrap(<SerpDiscovery siteId={7} />);
    fireEvent.click(await screen.findByText("ppc management springfield"));
    expect(screen.getByText("Direct competitor")).toHaveAttribute("title", "offers the searched service in Chicago");
    expect(screen.getByText("Directory or aggregator")).toBeInTheDocument();
    expect(screen.getByTestId("excluded-results")).toHaveTextContent("Set aside as not relevant to this search: 2 irrelevant, 1 social platform");
  });

  it("explains missing information and a kept previous run", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ latest: { job_id: 9, message: "The search provider failed (CAPTCHA)." },
      shown: { job_id: 8, created_at: "x", result: result({ status: "completed", missing: ["Business Profile: none has been built for this project."],
        opportunities: [opp({ serp: { ...opp().serp, from_previous_run: "2026-12-01T00:00:00+00:00" } })] }) }, kept_previous: true })));
    wrap(<SerpDiscovery siteId={7} />);
    expect(await screen.findByText(/Showing the last successful run/)).toBeInTheDocument();
    expect(screen.getByText(/CAPTCHA/)).toBeInTheDocument();
    expect(screen.getByText(/nothing was invented/)).toBeInTheDocument();
    expect(screen.getByText(/Business Profile: none has been built/)).toBeInTheDocument();
    expect(screen.getByText(/\(previous run\)/)).toBeInTheDocument();
    expect(screen.getByText(/1 queries left out/)).toBeInTheDocument();
  });
});
