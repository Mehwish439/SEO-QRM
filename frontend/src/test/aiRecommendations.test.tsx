import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 7, name: "Demo", url: "https://demo.test", domain: "demo.test" }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
import { AiRunPanel } from "../components/AiRecommendations";
import { ToastProvider } from "../components/ui";
import Recommendations from "../pages/Recommendations";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const wrap = (ui: JSX.Element) => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ToastProvider><MemoryRouter>{ui}</MemoryRouter></ToastProvider></QueryClientProvider>);
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const enabled = {
  ai: { enabled: true, provider: "gemini", model: "gemini-3.5-flash", fallback: null }, running_job_id: null, ai_recommendations: { total: 5, by_status: { pending: 5 } },
  last_run: { status: "partial", provider: "gemini", model: "gemini-3.5-flash", finished_at: "2026-12-19T10:00:00", generated: 5, created: 5, updated: 0,
    pages_analyzed: ["https://demo.test/services/"], sources: { crawl: true, search_console: true, pagespeed: false },
    failed_batches: [{ n: 2, url: "https://demo.test/about/", error: "Gemini timed out." }], prioritisation: { status: "ok", summary: "Fix the server first." },
    last_success_at: "2026-12-19T10:00:00" },
};

function server(status: object, extra: (url: string, init?: RequestInit) => Response | null = () => null) {
  const calls: { url: string; init?: RequestInit }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url: String(url), init });
    const e = extra(String(url), init);
    if (e) return e;
    if (String(url).includes("/ai-recommendations/status")) return json(status);
    return json({ detail: "not found" }, 404);
  }));
  return calls;
}

describe("AI Recommendations engine panel", () => {
  it("shows provider, model, status, pages, data sources, counts, failed batches and the last success", async () => {
    server(enabled);
    wrap(<AiRunPanel siteId={7} />);
    expect(await screen.findByText("AI enabled")).toBeInTheDocument();
    const last = screen.getByTestId("ai-last-run");
    expect(within(last).getByText("Partly succeeded")).toBeInTheDocument();
    expect(within(last).getByText(/5 \(5 new, 0 updated\)/)).toBeInTheDocument();
    expect(within(last).getByText("https://demo.test/services/")).toBeInTheDocument();
    expect(within(last).getByText(/https:\/\/demo.test\/about\/: Gemini timed out./)).toBeInTheDocument();
    expect(within(last).getByText("PageSpeed: not available")).toBeInTheDocument();
    expect(within(last).getByText(/Ranked by AI: Fix the server first./)).toBeInTheDocument();
  });

  it("says clearly when AI is disabled and cannot run", async () => {
    server({ ai: { enabled: false, reason: "No AI provider is configured." }, running_job_id: null, ai_recommendations: { total: 0, by_status: {} }, last_run: {} });
    wrap(<AiRunPanel siteId={7} />);
    expect(await screen.findByText("AI is disabled.")).toBeInTheDocument();
    expect(screen.getByText(/No recommendations are generated without AI/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Run AI analysis" })).toBeDisabled();
  });

  it("shows the provider error and offers a retry after a failed run", async () => {
    const calls = server({ ...enabled, last_run: { status: "failed", provider: "groq", model: "m", error: "Groq is rate limiting requests.", generated: 0, sources: {}, failed_batches: [] } },
      (url, init) => (url.includes("/ai-recommendations/run") && init?.method === "POST" ? json({ job_id: 99 }, 202)
        : url.includes("/jobs/99") ? json({ id: 99, status: "running", progress: 0.2, message: "AI is analysing", error: null, result: {} }) : null));
    wrap(<AiRunPanel siteId={7} />);
    expect(await screen.findByText("Groq is rate limiting requests.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry AI analysis" }));
    await waitFor(() => expect(calls.some((c) => c.url.includes("/ai-recommendations/run") && c.init?.method === "POST")).toBe(true));
  });
});

describe("AI-generated recommendations in the list", () => {
  const rec = { id: 3, rule_id: "ai:abc", source: "ai", url: "https://demo.test/services/", title: "Rewrite the title for “local seo company”", severity: "high", category: "metadata",
    priority: 90, impact: "high", difficulty: "easy", status: "pending", status_label: "New", problem: "Google shows the homepage for this search.", why: "w", fix: "Local SEO Company | Demo",
    ai_suggestion: null, ai_provider: "gemini:gemini-3.5-flash", notes: "", detected_fixed: false, verification: "", generated_by: "AI",
    ai_analysis: { provider: "gemini", model: "gemini-3.5-flash", generated_at: "2026-12-19T10:00:00", prompt_version: 1, element: "Title tag", current: "Local SEO Services",
      proposed: "Local SEO Company | Demo", full_content: "### FAQ\nAnswer.", keywords: { primary: "local seo company", secondary: [] },
      internal_links: [{ source_url: "https://demo.test/", destination_url: "https://demo.test/services/", anchor_text: "local SEO company", sentence: "Work with our local SEO company." }],
      technical_steps: ["Update the title in the SEO plugin."], priority_reason: "497 site-wide impressions show the homepage.", checks: { proposed_length: 24 },
      expected_impact: { level: "high", estimate: "May move the right page into results.", note: "AI estimate, not a forecast of rankings or traffic." },
      effort: "low", confidence: "high", validation_steps: ["Check the page source."], prioritisation: { reason: "Do first", score: 90 } } };

  it("marks AI recommendations and shows the AI's full analysis", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (String(url).includes("/ai-recommendations/status")) return json(enabled);
      return json({ total: 1, page: 1, per_page: 25, items: [rec], by_status: { pending: 1 }, by_group: { ai_generated: 1, confirmed: 0, potential: 0, ai: 0, applied: 0 },
        open_by_severity: {}, categories: [], estimate_note: "" });
    }));
    wrap(<Recommendations />);
    expect(await screen.findByRole("tab", { name: /AI recommendations/ })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tab", { name: /Crawler findings \(not AI\)/ })).toBeInTheDocument();
    fireEvent.click(await screen.findByText("Rewrite the title for “local seo company”"));
    const d = within(await screen.findByRole("dialog"));
    const ai = within(d.getByTestId("ai-analysis"));
    expect(ai.getByText("AI-generated")).toBeInTheDocument();
    expect(ai.getByText(/gemini · gemini-3.5-flash/)).toBeInTheDocument();
    expect(ai.getByText("Local SEO Services")).toBeInTheDocument();
    expect(ai.getByText(/\(24 characters\)/)).toBeInTheDocument();
    expect(ai.getByText(/AI estimate, not a forecast/)).toBeInTheDocument();
    expect(ai.getByText("Check the page source.")).toBeInTheDocument();
    expect(ai.getByText(/Work with our local SEO company./)).toBeInTheDocument();
  });
});

describe("AI recommendation quality fields", () => {
  const rec = { id: 4, rule_id: "ai:def", source: "ai", url: "https://demo.test/services/", title: "Fix the slow server response", severity: "high", category: "Website performance",
    priority: 86, impact: "high", difficulty: "moderate", status: "pending", status_label: "New", problem: "The crawler measured a 75092 ms server response.", why: "w",
    fix: "Enable full-page caching.", ai_suggestion: null, ai_provider: "groq:m", notes: "", detected_fixed: false, verification: "", generated_by: "AI",
    supporting_data: [{ label: "Crawl", value: "response_ms: 75092", source: "crawl", kind: "measured" },
                      { label: "Search Console", value: "This page: 6 impressions", source: "search_console", kind: "search_observed" }],
    ai_analysis: { provider: "groq", model: "m", generated_at: "2026-12-21T10:00:00", prompt_version: 2, category: "Website performance",
      objective: "Cut the server response time.", element: "Server", current: "75092 ms", proposed: "Enable full-page caching.", full_content: null,
      keywords: { primary: null, secondary: [] }, internal_links: [], technical_steps: ["Enable full-page caching."], depends_on: [],
      priority_reason: "Every page is slow.", checks: { forecast_removed: "TTFB under 1 s will lift rankings 20%." },
      expected_impact: { level: "high", outcome: "Pages respond quickly for visitors and crawlers.", uncertainty: "Hosting limits may remain.", note: "AI interpretation, not a forecast of rankings, traffic or conversions." },
      effort: "medium", confidence: "high", validation_steps: ["Re-crawl and compare response times."],
      prioritisation: { reason: "Blocks everything else.", score: 86, why_now: "Other fixes are slowed by it.", depends_on: ["Move to faster hosting"] } } };

  it("shows category, objective, why now, dependencies, outcome, uncertainty, removed forecasts and evidence kinds", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (String(url).includes("/ai-recommendations/status")) return json(enabled);
      return json({ total: 1, page: 1, per_page: 25, items: [rec], by_status: { pending: 1 }, by_group: { ai_generated: 1, confirmed: 0, potential: 0, ai: 0, applied: 0 },
        open_by_severity: {}, categories: [], estimate_note: "" });
    }));
    wrap(<Recommendations />);
    fireEvent.click(await screen.findByText("Fix the slow server response"));
    const d = within(await screen.findByRole("dialog"));
    const ai = within(d.getByTestId("ai-analysis"));
    expect(ai.getByTestId("ai-category")).toHaveTextContent("Website performance");
    expect(ai.getByText("Cut the server response time.")).toBeInTheDocument();
    expect(ai.getByText("Other fixes are slowed by it.")).toBeInTheDocument();
    expect(ai.getByTestId("ai-depends")).toHaveTextContent("Move to faster hosting");
    expect(ai.getByText(/Pages respond quickly for visitors and crawlers./)).toBeInTheDocument();
    expect(ai.getByText("Hosting limits may remain.")).toBeInTheDocument();
    expect(ai.getByTestId("ai-forecast-removed")).toHaveTextContent("lift rankings 20%");
    expect(ai.getByText(/AI score 86\/100/)).toBeInTheDocument();
    expect(d.getByText("search-observed")).toBeInTheDocument();
    expect(d.getAllByText("measured").length).toBeGreaterThan(0);
  });

  it("lists what the validator rejected and a partial prioritisation in the run summary", async () => {
    server({ ...enabled, last_run: { ...enabled.last_run, prioritisation: { status: "partial", placed: 1, of: 2, summary: "Server first." },
      batches: [{ n: 1, url: "https://demo.test/services/", status: "ok", dropped: ["#2: rejected: claim: calls TTFB/server response time a Core Web Vital"] }] } });
    wrap(<AiRunPanel siteId={7} />);
    const last = await screen.findByTestId("ai-last-run");
    expect(within(last).getByText(/1 item\(s\) rejected or removed/)).toBeInTheDocument();
    fireEvent.click(within(last).getByText(/1 item\(s\) rejected or removed/));
    expect(within(last).getByText(/calls TTFB\/server response time a Core Web Vital/)).toBeInTheDocument();
    expect(within(last).getByText(/Partly ranked by AI \(1 of 2/)).toBeInTheDocument();
  });
});
