import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 7, name: "IMC", url: "https://demo.test/imc", domain: "demo.test", gsc_property: null }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
import { NAV } from "../components/Layout";
import { ToastProvider } from "../components/ui";
import AiKeywords from "../pages/AiKeywords";
import SeoStrategy from "../pages/SeoStrategy";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const wrap = (ui: JSX.Element) => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ToastProvider><MemoryRouter>{ui}</MemoryRouter></ToastProvider></QueryClientProvider>);
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

function server(routes: Record<string, (body: any, url: string) => Response>) {
  const calls: { method: string; url: string; body: any }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET"; const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, url, body });
    const h = routes[`${method} ${url.split("?")[0]}`];
    return h ? h(body, url) : json({ detail: "not found" }, 404);
  }));
  return calls;
}

const sources = {
  search_console: { status: "not set", reason: "No Search Console property is selected for this project.", data_from: null, data_to: null, last_sync: null },
  searxng: { status: "configured", provider: "searxng", note: "Results are observed in a SearXNG sample: not Google rankings and not traffic." },
  google_ads: { status: "not set", reason: "Missing: Google Ads customer ID", market: "United States", language: "English", last_used: null },
  google_trends: { status: "not_configured", reason: "Google Trends is not enabled.", provider: "Google Trends", last_success: null },
  crawl: { status: "available", last: "2026-12-17T05:50:00" }, business_profile: { status: "available", version: 3, built_at: "2026-12-17T06:00:00" },
  ai: { status: "available", provider: "ollama", model: "llama3.1" }, keyword_research: { last_run: "2026-12-17T07:00:00" },
  market: { label: "United States", language_name: "English", assumed: false },
};
const detail = { score: 42, confidence: "low", missing: ["Search Console", "Google Ads search volume"], note: "QRM opportunity score (0-100): not a keyword difficulty.",
  components: [{ factor: "Topic match with your pages", points: 25, max: 25, value: "100% of its words appear", source: "crawl", kind: "measured" },
    { factor: "Monthly searches", points: 0, max: 15, value: "Not available: Google Ads data is not available", source: "Google Ads", kind: "unavailable" }] };
const item = { rank: 1, band: "missing_page", band_label: "Missing service or location page", title: "Create a service page for “acupuncture irvine”", keyword: "acupuncture irvine",
  keywords: ["acupuncture irvine", "irvine acupuncture clinic"], intent: "Local commercial", intent_uncertain: true, target_page: "New location page",
  evidence_source: ["Business Profile", "Website crawl"], current_performance: null, current_performance_note: "Not available: Search Console is not connected for this project.",
  problem: "No page on your site matches this search.", action: "Write a location page.", why_it_matters: "Without a page the site cannot rank for it.",
  expected_benefit: "Measured demand: 30 Search Console impressions. No ranking or traffic is promised.", difficulty: "High: a new page", confidence: "low", priority: "Medium",
  measurement: "Search Console: impressions for “acupuncture irvine” on the new page, 28 days before and after.", score: 42, score_detail: detail };
const strategy = {
  available: true, job_id: 23, created_at: "2026-12-17T07:00:00", market: { label: "Irvine, California, United States", language_name: "English" },
  scope: { rule: "Only URLs under /imc/ on demo.test" }, strategy: [item], score_note: "QRM opportunity score: our own estimate.", warnings: ["Google Ads is not set up."],
  note: "Suggestions only. Nothing here changes your website.", applies_changes: false,
  opportunities: {
    missing_pages: { label: "Missing pages", explain: "Demand and no page.", available: true, total: 1, items: [{ keyword: "acupuncture irvine", intent: "Local commercial", intent_uncertain: true, page: null, clicks: null, impressions: null, position: null, volume: null, reason: "no page" }] },
    near_page_one: { label: "Near page one", explain: "Position 11-20.", available: false, reason: "Search Console is not connected for this project, so these categories cannot be measured.", items: [], total: 0 },
  },
};

describe("SEO Strategy", () => {
  it("is in the navigation", () => {
    expect(NAV.flatMap((s) => s.items).some((i) => i.to === "/strategy" && i.label === "SEO Strategy")).toBe(true);
  });

  it("shows data sources, the ranked plan with every field, and unavailable categories with the reason", async () => {
    const calls = server({ "GET /api/sites/7/data-sources": () => json(sources), "GET /api/sites/7/seo-strategy": () => json(strategy) });
    wrap(<SeoStrategy />);
    expect(await screen.findByTestId("data-sources")).toHaveTextContent("No Search Console property is selected");
    expect(screen.getByTestId("data-sources")).toHaveTextContent("not Google rankings");
    fireEvent.click(await screen.findByText("Create a service page for “acupuncture irvine”"));
    const li = screen.getByTestId("plan-item");
    for (const text of ["New location page", "No page on your site matches", "Write a location page.", "Not available: Search Console is not connected",
      "High: a new page", "Business Profile, Website crawl", "Search Console: impressions", "No ranking or traffic is promised", "Local commercial ?"]) expect(li).toHaveTextContent(text);
    expect(screen.getByTestId("score-breakdown")).toHaveTextContent("missing: Search Console, Google Ads search volume");
    expect(screen.getByText(/Suggestions only/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /Keyword opportunities/ }));
    fireEvent.click(screen.getByRole("button", { name: /Near page one/ }));
    expect(await screen.findByText(/Search Console is not connected for this project, so these categories/)).toBeInTheDocument();
    expect(calls.every((c) => c.method === "GET")).toBe(true);  // the page only reads
  });

  it("explains when there is no strategy yet", async () => {
    server({ "GET /api/sites/7/data-sources": () => json(sources), "GET /api/sites/7/seo-strategy": () => json({ available: false, reason: "No keyword research yet. Run it on the Keyword Research page." }) });
    wrap(<SeoStrategy />);
    expect(await screen.findByText("No keyword research yet. Run it on the Keyword Research page.")).toBeInTheDocument();
  });
});

describe("Keyword research market and AI switch", () => {
  const market = { market: { country: "us", lang: "en", country_name: "United States", language_name: "English", country_source: "the pages' language attribute", lang_source: "the pages' language attribute", assumed: false, location: null, label: "United States" },
    saved: {}, derived: {}, page_languages: {}, countries: [{ code: "gb", name: "United Kingdom" }, { code: "us", name: "United States" }], languages: [{ code: "en", name: "English" }, { code: "es", name: "Spanish" }] };

  it("saves the project's market and sends use_ai=false when AI is switched off", async () => {
    const calls = server({
      "GET /api/sites/7/keyword-research": () => json([]), "GET /api/sites/7/keyword-research/status": () => json({ "Completed crawl": "Yes" }),
      "GET /api/google-ads/status": () => json({ client_configured: false, connected: false, missing: ["x"], auth: "oauth" }),
      "GET /api/sites/7/market": () => json(market),
      "PUT /api/sites/7/market": (b) => json({ ...market, saved: b, market: { ...market.market, country: "gb", country_name: "United Kingdom", label: "United Kingdom", country_source: "the project's saved market" } }),
      "POST /api/sites/7/keyword-research": () => json({ job_id: 5 }, 202),
    });
    wrap(<AiKeywords />);
    expect(await screen.findByTestId("market")).toHaveTextContent("Researching United States");
    fireEvent.change(screen.getByLabelText("Country"), { target: { value: "gb" } });
    await waitFor(() => expect(calls.some((c) => c.method === "PUT" && c.body?.country === "gb")).toBe(true));
    expect(await screen.findByText(/Researching/)).toHaveTextContent("United Kingdom");
    expect(screen.getByTestId("ai-privacy")).toHaveTextContent("sent to the AI provider");
    fireEvent.click(screen.getByLabelText("Use AI"));
    expect(screen.getByTestId("ai-privacy")).toHaveTextContent("nothing is sent to an AI provider");
    fireEvent.click(screen.getByRole("button", { name: /Start AI Keyword Research/ }));
    await waitFor(() => expect(calls.find((c) => c.method === "POST")?.body).toMatchObject({ use_ai: false }));
    expect(document.body.textContent).not.toMatch(/Chicago/);
  });
});
