import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 7, name: "QRM", url: "https://demo.test/", domain: "demo.test", gsc_property: null }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
import AiKeywords, { sortRows } from "../pages/AiKeywords";
import SearchConsole from "../pages/SearchConsole";

// jsdom has no ResizeObserver; Recharts' ResponsiveContainer needs one
(globalThis as any).ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} };

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
function mount(ui: JSX.Element, path = "/ai-keywords") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={[path]}>
    <Routes><Route path="/ai-keywords" element={ui} /><Route path="/search-console" element={ui} /><Route path="*" element={<div>other page</div>} /></Routes>
  </MemoryRouter></QueryClientProvider>);
}
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); window.location.hash = ""; });

const monthly = Array.from({ length: 12 }, (_, i) => ({ year: 2026, month: i + 1, searches: 100 + i }));
const kw = (o: any) => ({ keyword: "x", cluster: "seo", intent: "commercial", intent_by: "rules", local: true, brand: false, tier: "primary", off_topic: false, volume: null, monthly: [],
  competition: null, competition_index: null, bid_low: null, bid_high: null, trend: null, difficulty: null, difficulty_detail: null, score: 50, why: ["+20 commercial intent"],
  priority: "Medium", target_url: null, gsc: null, sources: ["autocomplete"], competitor_pages: {}, cannibalisation: [], action: "Monitor Keyword", recommended_page: null, gap: false, ...o });
const REPORT = {
  schema_version: 2, location: { name: "Chicago, Illinois, United States" }, language: { name: "English" }, warnings: ["Google Trends (unofficial) unavailable: HTTPStatusError"],
  summary: { keywords: 2, off_topic: 1, with_volume: 1, total_volume: 880, high_priority: 1, clusters: 1, competitors: 1, gaps: 0 },
  data_sources: { google_ads: { status: "ok", name: "Google Ads API (Keyword Planner)", location: "Chicago, Illinois, United States", language: "English", network: "Google Search", retrieved_at: "2026-12-09T10:00:00", api_version: "v26" }, search_results: { provider: "searxng", error: null } },
  keywords: [kw({ keyword: "seo agency chicago", volume: 880, monthly, competition: "HIGH", competition_index: 87, bid_low: 4.12, bid_high: 21.5, difficulty: 62, difficulty_detail: { label: "hard" }, priority: "High", score: 80, action: "Create New Landing Page" }),
    kw({ keyword: "ppc help chicago" }), kw({ keyword: "church crm integrations", off_topic: true, priority: "Low", action: "Ignore (off-topic)" })],
  clusters: [{ label: "seo", keywords: ["seo agency chicago"], size: 2, total_volume: 880, volume_measured_for: 1, main_intent: "commercial", local: true, matching_page: null, impressions: 0, action: "Create a new landing page", score: 80, priority: "High" }],
  competitors: [{ domain: "rival.example", name: "Rival Agency", website: "https://rival.example/", type: "Direct", location: "Chicago, IL", services_in_common: ["SEO", "PPC", "Web design"], why: "Its website offers 3 of your services",
    overlapping_keywords: ["seo agency chicago"], ranking_pages: [{ query: "seo agency chicago", position: 2, url: "https://rival.example/seo", title: "t" }], found_via: [],
    visibility: { searches_seen: 1, searches_checked: 10, average_position: 2, source: "Observed positions in the SearXNG sample of your seed searches. Not traffic." } }],
  directories: [{ domain: "clutch.co", kind: "directory", pages: ["https://clutch.co/x"], companies_found: ["a.com"] }], unverified_competitors: 2,
  saved_competitors: { saved: 1, updated: 0, not_saved_limit_10: 0 }, services: ["SEO", "PPC"], profile: null,
};
const REC = { id: 9, title: "Create a page for “seo”", category: "keywords", priority: 80, priority_label: "High", confidence: "high", status: "pending", problem: "No page targets it", why: "Matters",
  fix: "Create a new landing page", current_situation: "No page on your website targets “seo”.", supporting_data: [{ label: "Average monthly searches (cluster total)", value: 880, source: "Google Ads API, Chicago", kind: "measured" },
    { label: "Main search intent", value: "commercial", source: "AI label or rules", kind: "estimate" }], steps: ["Create one page focused on “seo agency chicago”."], expected_benefit: "Estimate, not a forecast.",
  related_keywords: ["seo agency chicago"], related_pages: [], evidence_source: "Google Ads API; website crawl", ai_suggestion: "A short plain explanation.", ai_provider: "groq:gpt" };

function api(adsStatus: any = { client_configured: true, connected: true, connected_via: "app", customer_id: "1234567890", login_customer_id: null, missing: [], redirect_uri: "http://x/api/gsc/callback" }) {
  return vi.fn(async (url: string, init?: RequestInit) => {
    if (url.startsWith("/api/google-ads/status")) return json(adsStatus);
    if (url.includes("/keyword-research/status")) return json({ "Completed crawl": "Yes", "Search provider": "Not responding: SearXNG at http://localhost:8888. Restart it, then check again." });
    if (url.includes("/google-ads/test")) return json({ ok: false, reason: "The Google account you connected cannot open Google Ads customer 1234567890." });
    if (url.endsWith("/keyword-research")) return json([{ id: 4, status: "completed", progress: 1, created_at: "2026-12-09T10:00:00" }]);
    if (url.startsWith("/api/jobs/4")) return json({ id: 4, status: "completed", result: REPORT });
    if (url.includes("/recommendations")) return json({ items: url.includes("source=keywords") ? [REC] : [] });
    return json({}, init?.method ? 200 : 404);
  });
}

describe("AI Keyword Research", () => {
  it("sorts missing values last in both data and order", () => {
    const rows = [{ keyword: "a", volume: null }, { keyword: "b", volume: 10 }, { keyword: "c", volume: 0 }, { keyword: "d", volume: 500 }];
    expect(sortRows(rows, "volume").map((r) => r.keyword)).toEqual(["d", "b", "c", "a"]);
  });

  it("shows Google data with its source, and Not available instead of 0", async () => {
    vi.stubGlobal("fetch", api());
    mount(<AiKeywords />);
    expect(await screen.findByTestId("source-line")).toHaveTextContent("Google Ads API (Keyword Planner) · Chicago, Illinois, United States · English · Google Search · retrieved 2026-12-09");
    expect(screen.getByText("Not responding: SearXNG at http://localhost:8888. Restart it, then check again.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /^Keywords/ }));
    const table = await screen.findByRole("table");
    const row = within(table).getByText("ppc help chicago").closest("tr")!;
    expect(within(row).getAllByText("Not available").length).toBeGreaterThanOrEqual(3);
    expect(within(row).queryByText("0")).toBeNull();
    expect(within(table).queryByText("church crm integrations")).toBeNull(); // off-topic queries have their own view
    const good = within(table).getByText("seo agency chicago").closest("tr")!;
    expect(within(good).getByText("880")).toBeInTheDocument();
    expect(within(good).getByText("$4.12 – $21.50")).toBeInTheDocument();
    fireEvent.click(good);
    expect(good.nextElementSibling).toHaveTextContent("Searches per month, last 12 months (Google Ads)"); // details open under the row
    expect(screen.getByRole("img", { name: /Monthly searches over the last 12 months/ })).toBeInTheDocument();
  });

  it("lists verified competitors and keeps directories apart", async () => {
    vi.stubGlobal("fetch", api());
    mount(<AiKeywords />);
    fireEvent.click(await screen.findByRole("tab", { name: /^Competitors/ }));
    expect(screen.getByText("Rival Agency")).toBeInTheDocument();
    expect(screen.getByText("Direct")).toBeInTheDocument();
    expect(screen.getByText(/Seen in 1 of 10 searches, average position 2/)).toBeInTheDocument();
    expect(screen.getByText(/Not traffic/)).toBeInTheDocument();
    expect(screen.getByText(/clutch.co \(directory\)/)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: /clutch/i })).toBeNull();
  });

  it("shows structured recommendations with measured facts apart from AI wording", async () => {
    vi.stubGlobal("fetch", api());
    mount(<AiKeywords />);
    fireEvent.click(await screen.findByRole("tab", { name: /^Recommendations/ }));
    fireEvent.click(await screen.findByText("Create a page for “seo”"));
    expect(screen.getByText("Supporting data")).toBeInTheDocument();
    expect(screen.getByText("measured")).toBeInTheDocument();
    expect(screen.getAllByText("AI guess").length).toBeGreaterThan(0);
    expect(screen.getByText("Implementation steps")).toBeInTheDocument();
    expect(screen.getByText(/AI-written from the facts above/)).toBeInTheDocument();
  });

  it("Google Ads panel: client missing, then a refusal explained in plain words", async () => {
    vi.stubGlobal("fetch", api({ client_configured: false, connected: false, connected_via: null, customer_id: null, login_customer_id: null, missing: ["Google OAuth client ID"], redirect_uri: "http://x/api/gsc/callback" }));
    const { unmount } = mount(<AiKeywords />);
    expect(await screen.findByText(/The Google OAuth client is missing/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Connect Google Ads" })).toBeDisabled();
    unmount();
    vi.stubGlobal("fetch", api());
    mount(<AiKeywords />);
    fireEvent.click(await screen.findByRole("button", { name: "Test with real data" }));
    expect(await screen.findByText(/cannot open Google Ads customer 1234567890/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Disconnect" })).toBeInTheDocument();
  });
});

describe("Google Ads service account", () => {
  const base = { client_configured: true, connected: false, connected_via: null, customer_id: "1234567890", login_customer_id: null, missing: [], redirect_uri: "x" };

  it("saves the key file path and shows which service account is used, never the key", async () => {
    const fetchMock = api({ ...base, auth: "oauth", service_account: null, service_account_file_saved: null, can_set_key_file: true });
    const inner = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => (url === "/api/google-ads/service-account"
      ? json({ ...base, auth: "service_account", can_set_key_file: true, service_account_file_saved: "C:\\keys\\ads.json",
        service_account: { file: "C:\\keys\\ads.json", valid: true, client_email: "qrm-ads@p.iam.gserviceaccount.com", problem: null, source: "app" } })
      : inner(url, init)));
    vi.stubGlobal("fetch", fetchMock);
    mount(<AiKeywords />);
    fireEvent.change(await screen.findByLabelText("Service account key file path"), { target: { value: '"C:\\keys\\ads.json"' } });
    fireEvent.click(screen.getByRole("button", { name: "Save key file" }));
    expect(await screen.findByText("qrm-ads@p.iam.gserviceaccount.com")).toBeInTheDocument();
    expect(screen.getByText("service account")).toBeInTheDocument();
    const put = fetchMock.mock.calls.find(([u]) => u === "/api/google-ads/service-account")!;
    expect(JSON.parse(String((put[1] as RequestInit).body))).toEqual({ path: '"C:\\keys\\ads.json"' });
  });

  it("explains a key file problem, and is read-only for accounts that are not the administrator", async () => {
    vi.stubGlobal("fetch", api({ ...base, auth: "service_account", can_set_key_file: false, service_account_file_saved: null,
      service_account: { file: "C:\\x.json", valid: false, client_email: null, problem: "The service account key file was not found: C:\\x.json.", source: "environment" } }));
    mount(<AiKeywords />);
    expect(await screen.findByText(/The service account key file was not found/)).toBeInTheDocument();
    expect(screen.getByLabelText("Service account key file path")).toBeDisabled();
    expect(screen.getByText(/Only the administrator can set a key file/)).toBeInTheDocument();
    expect(screen.getByText("service account problem")).toBeInTheDocument();
  });
});

describe("Search Console OAuth return", () => {
  it("sends a Google Ads connection to AI Keyword Research without the Search Console message", async () => {
    window.location.hash = "#gsc_code=abc&gsc_state=xyz";
    const fetchMock = vi.fn(async (url: string) => (url === "/api/gsc/exchange" ? json({ connected: true, kind: "ads" }) : json({})));
    vi.stubGlobal("fetch", fetchMock);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={["/search-console"]}>
      <Routes><Route path="/search-console" element={<SearchConsole />} /><Route path="/ai-keywords" element={<div>AI keyword page</div>} /></Routes>
    </MemoryRouter></QueryClientProvider>);
    expect(await screen.findByText("AI keyword page")).toBeInTheDocument();
    expect(fetchMock.mock.calls.filter(([u]) => u === "/api/gsc/exchange")).toHaveLength(1);
    expect(screen.queryByText("Search Console connected.")).toBeNull();
  });

  it("still confirms a Search Console connection", async () => {
    window.location.hash = "#gsc_code=abc&gsc_state=xyz";
    vi.stubGlobal("fetch", vi.fn(async (url: string) => (url === "/api/gsc/exchange" ? json({ connected: true, kind: "gsc" }) : json({}))));
    mount(<SearchConsole />, "/search-console");
    expect(await screen.findByText("Search Console connected.")).toBeInTheDocument();
  });
});

describe("Research summary, gaps, filters", () => {
  const SUMMARY = { by: "AI", provider: "groq:llama", generated_at: "2026-12-09T10:00:00", executive_paragraph: "Your PPC page gets impressions but few clicks.",
    overview: "Targets PPC in Chicago.", opportunities: ["Improve the PPC title"], weaknesses: [], competitor_insights: ["Rival covers web design."],
    keyword_insights: { primary: ["seo agency chicago"], low_ctr: ["ppc help chicago"] }, limitations: ["Google Trends interest is not available."], note: "n",
    recommendations: [{ priority: "High", what: "Rewrite the title", why: "400 impressions, 2 clicks", target: "ppc help chicago", page: "https://demo.test/ppc", benefit: "More clicks" }],
    stats: { total_keywords: 2, primary: 2, long_tail: 0, local: 2, commercial: 2, rising: 0, declining: 0, with_volume: 1, missing_volume: 1, competitors_analyzed: 1, content_gaps: 1, high_priority: 1 } };
  const many = Array.from({ length: 60 }, (_, i) => kw({ keyword: `kw ${String(i).padStart(2, "0")}`, score: 100 - i, volume: i < 5 ? 10 : null }));
  const R2 = { ...REPORT, keywords: many, executive_summary: SUMMARY,
    gaps: [{ keyword: "ppc help chicago", type: "Impressions but few clicks", detail: "400 impressions, 2 clicks (CTR 0.5%)", action: "Improve title and meta description", priority: "High", our_page: "https://demo.test/ppc", our_position: 7, competitors: [], evidence: "Google Search Console" }],
    competitor_comparison: [{ competitor: "rival.example", page: "https://rival.example/seo", position: 2, keyword: "seo agency chicago", topic: "SEO Chicago", intent: "commercial", coverage: { words: null, headings: null }, our_page: null, our_words: null, content_gap: "You have no page for this search.", action: "Create a new page" }],
    provenance: [{ metric: "Google Trends interest (0-100)", provider: "Google Trends API (official, alpha)", kind: "unavailable", limitation: "closed alpha", note: "Relative interest, never search volume." }] };
  function api2() {
    const inner = api().getMockImplementation()!;
    return vi.fn(async (url: string, init?: RequestInit) => {
      if (url.startsWith("/api/jobs/4")) return json({ id: 4, status: "completed", result: R2 });
      if (url.includes("/keyword-research/4/summary")) return json({ ...SUMMARY, executive_paragraph: "A fresh summary from the same data." });
      return inner(url, init);
    });
  }

  it("shows the executive summary near the top and regenerates it", async () => {
    const f = api2();
    vi.stubGlobal("fetch", f);
    mount(<AiKeywords />);
    expect(await screen.findByTestId("executive-paragraph")).toHaveTextContent("Your PPC page gets impressions but few clicks.");
    expect(screen.getByText("Rewrite the title")).toBeInTheDocument();
    expect(screen.getByText("Missing search volume")).toBeInTheDocument();
    expect(screen.getByText(/never search volume/)).toBeInTheDocument(); // provenance table on the overview
    fireEvent.click(screen.getByRole("button", { name: "Regenerate summary" }));
    await waitFor(() => expect(screen.getByTestId("executive-paragraph")).toHaveTextContent("A fresh summary from the same data."));
    expect(f.mock.calls.some(([u, i]) => String(u).endsWith("/keyword-research/4/summary") && (i as RequestInit)?.method === "POST")).toBe(true);
  });

  it("lists gaps with their recommended action, and the competitor page comparison", async () => {
    vi.stubGlobal("fetch", api2());
    mount(<AiKeywords />);
    fireEvent.click(await screen.findByRole("tab", { name: /^Gaps/ }));
    expect(screen.getByText("Improve title and meta description")).toBeInTheDocument();
    expect(screen.getByText("400 impressions, 2 clicks (CTR 0.5%)")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /^Competitors/ }));
    const table = screen.getByText("You have no page for this search.").closest("table")!;
    expect(within(table).getByText("You have no page for this search.")).toBeInTheDocument();
    expect(within(table).getAllByText("Not available").length).toBeGreaterThan(0); // their page was not fetched: not 0
  });

  it("pages through keywords and filters by search-volume availability", async () => {
    vi.stubGlobal("fetch", api2());
    mount(<AiKeywords />);
    fireEvent.click(await screen.findByRole("tab", { name: /^Keywords/ }));
    expect(screen.getByText("Page 1 of 2")).toBeInTheDocument();
    expect(screen.queryByText("kw 55")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.getByText("kw 55")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Search volume"), { target: { value: "yes" } });
    expect(screen.queryByText("Page 1 of 2")).toBeNull();
    expect(screen.getByText("5 shown · “Not available” sorts last")).toBeInTheDocument();
  });
});

describe("Data source readiness", () => {
  it("counts only tested providers that return data; configured or failing ones are not ready", async () => {
    const base = api();
    const providers = [
      { key: "crawl", name: "Completed crawl", state: "available", ready: true, detail: "Crawl #2: 80 pages.", last_check: "2026-12-19T10:00:00", last_success: "2026-12-19T06:00:00", last_data_at: "2026-12-19T06:00:00", error: null, action: null, required: true },
      { key: "search", name: "Search results (SearXNG)", state: "temporarily_unavailable", ready: false, detail: "SearXNG is running but returned no results: duckduckgo: CAPTCHA", last_check: "2026-12-19T10:00:00", last_success: null, last_data_at: null, error: null, action: "Enable working engines in SearXNG", required: false },
      { key: "google_ads", name: "Google Ads (search volume)", state: "failed", ready: false, detail: "Google Ads customer 1 is not active", last_check: "2026-12-19T06:00:00", last_success: null, last_data_at: null, error: "not active", action: "Check the Google Ads account", required: false },
      { key: "autocomplete_duckduckgo", name: "DuckDuckGo autocomplete", state: "failed", ready: false, detail: "duckduckgo autocomplete: ConnectTimeout", last_check: "2026-12-19T06:00:00", last_success: null, last_data_at: null, error: "ConnectTimeout", action: "Retried on the next run.", required: false },
      { key: "ai", name: "AI provider", state: "configured", ready: false, detail: "groq is configured but has not been used yet.", last_check: null, last_success: null, last_data_at: null, error: null, action: null, required: false },
    ];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => url.includes("/keyword-research/status")
      ? json({ "Completed crawl": "Yes", "Search provider": "searxng at http://localhost:8888", "AI provider": "Configured", "Google Ads": "Connected", providers })
      : base(url, init)));
    mount(<AiKeywords />);
    expect(await screen.findByText("1 of 5 ready")).toBeInTheDocument();
    const sources = within(screen.getByTestId("data-sources"));
    expect(sources.getByText("Temporarily unavailable")).toBeInTheDocument();
    expect(sources.getByText("Configured, not tested")).toBeInTheDocument();
    expect(sources.getAllByText("Failed").length).toBe(2);
    expect(sources.getAllByText("Available").length).toBe(1);
    expect(screen.getByTestId("data-sources").firstElementChild?.textContent).not.toContain("Available");  // what needs attention comes first
    expect(screen.getByTestId("sources-progress").textContent).toContain("1 / 5 ready");
    expect(screen.getByText("duckduckgo autocomplete: ConnectTimeout")).toBeInTheDocument();
    expect(screen.getByText(/last success 2026-12-19 06:00/)).toBeInTheDocument();
  });
});
