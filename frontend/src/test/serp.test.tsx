import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 7, name: "QRM", url: "https://qualityresource.net/", domain: "qualityresource.net" }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
import Serp, { SerpReportView, TargetPicker, onSite } from "../pages/Serp";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const wrap = (ui: JSX.Element) => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>);
const PAGES = { source: "crawl", total: 2, crawled_at: "2026-12-10T10:00:00", pages: [
  { url: "https://qualityresource.net/", title: "Quality Resource Marketing", indexable: true },
  { url: "https://qualityresource.net/ppc-management/", title: "PPC Management Services", indexable: true }] };

const REPORT = {
  report_id: 41, keyword: "chicago ppc management", query: { keyword: "chicago ppc management", country: "us", lang: "en", site_id: 7, target_url: "https://qualityresource.net/ppc-management/" },
  source: { provider: "searxng", notes: ["SearXNG combines several search engines."], duplicates_removed: 1 },
  intent: { intent: "local", label: "Local service", confidence: 0.62, explanation: "Local service intent, supported by keyword wording.", evidence: [{ supports_label: "Local service", source: "keyword wording", signal: "location: chicago", weight: 2 }] },
  difficulty: { label: "QRM's estimated difficulty", score: null, status: "insufficient_data", level: "Not available", reason: "Insufficient data: only 3 competing result(s).", factors: [], disclaimer: "An estimate." },
  target: { url: "https://qualityresource.net/ppc-management/", analysed: true, source: "live", title: "PPC Management Services", h1: "PPC", h2: [], word_count: 500, page_type: "service", schema_types: [], cta_count: 2, trust_signals: [] },
  own_pages: { ranking: [{ position: 3, url: "https://qualityresource.net/" }], notes: ["Your selected target page does not appear in these results."] },
  classification: { included: 2, counts: { "Direct competitor": 2 } },
  results: [{ position: 1, url: "https://alpha.example/", title: "Alpha", category: "direct_competitor", category_label: "Direct competitor", included: true, inclusion_reason: "fetched", page_type: "service", relevance: 1, fetch: { ok: true }, word_count: 900, h2_count: 4 },
    { position: 2, url: "https://beta.example/", title: "Beta", category: "direct_competitor", category_label: "Direct competitor", included: false, inclusion_reason: "the page could not be fetched; it is not treated as an empty page", page_type: "service", relevance: 1, fetch: { ok: false, class: "access_denied", message: "HTTP 403" }, word_count: null, h2_count: null }],
  content: { competitors_compared: 2, gaps: [{ topic: "How Our Google Ads Management Process Works", status: "missing", competitors_discuss: "2 of 2 compared competitors have a section on this.", my_page_covers: "Not found.", missing: "A section.", why_it_matters: "Because.", where_it_fits: "After 'Intro'." }],
    covered_topics: [], questions: [], aspects: [{ aspect: "Calls to action", mine: "2 found", competitors: "2 of 2", status: "good", note: "" }], word_count: { note: "Supporting information only." } },
  schema: { available: true, existing: ["Service"], already_present: [{ type: "Service", note: "Already present: no change needed." }], recommended: [], duplicates: [], conflicts: [], invalid: [], competitors: { types: {} }, rules: "rules" },
  serp_features: [{ feature: "Featured snippet", status: "not_supported", note: "unknown" }, { feature: "Related searches (SearXNG suggestions)", status: "not_detected", note: "n" }],
  recommendations: [{ id: "gap-x", title: "Missing topic: process", page: "https://qualityresource.net/ppc-management/", evidence: ["2 of 2 competitors"], why: "w", change: "c", priority: "medium", verify: "v", source: "SERP comparison", label: "Suggestion (review before applying)" }],
  data_quality: { provider: "searxng", collected_at: "2026-12-11T12:00:00+00:00", results_collected: 2, pages_fetched: 1, included_in_competitor_metrics: 1,
    pages_failed: [{ position: 2, url: "https://beta.example/", reason: "HTTP 403", class: "access_denied" }], not_available: ["Search volume", "Backlinks"], limitations: ["Not verified Google rankings."] },
};

describe("onSite", () => {
  it("accepts the website and its subdomains only", () => {
    expect(onSite("https://www.qualityresource.net/x", "https://qualityresource.net/")).toBe(true);
    expect(onSite("qualityresource.net/ppc", "https://qualityresource.net/")).toBe(true);
    expect(onSite("https://competitor.com/", "https://qualityresource.net/")).toBe(false);
  });
});

describe("TargetPicker", () => {
  it("lists crawled pages with titles, selects one and rejects URLs on other domains", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(PAGES)));
    const onChange = vi.fn();
    wrap(<TargetPicker siteId={7} siteUrl="https://qualityresource.net/" value="" onChange={onChange} />);
    fireEvent.click(await screen.findByText("PPC Management Services"));
    expect(onChange).toHaveBeenCalledWith("https://qualityresource.net/ppc-management/");
    fireEvent.change(screen.getByLabelText("Target page URL"), { target: { value: "https://other.com/page" } });
    expect(screen.getByRole("button", { name: "Use this URL" })).toBeDisabled();
    expect(screen.getByText(/is not on qualityresource.net/)).toBeInTheDocument();
  });
});

describe("SerpReportView", () => {
  it("shows the nine sections with honest labels", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({})));
    wrap(<SerpReportView r={REPORT} siteId={7} onChangeTarget={() => {}} />);
    for (const t of ["Overview", "My Target Page", "Search Intent", "Competitors", "Content Gaps", "SERP Features", "Keyword Difficulty", "Recommendations", "Data Quality"])
      expect(screen.getByRole("tab", { name: new RegExp(t) })).toBeInTheDocument();
    expect(screen.getByText(/not verified Google rankings/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /SERP Features/ }));
    expect(screen.getByText("Not supported by the provider")).toBeInTheDocument();
    expect(screen.getByText("Not detected")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /Keyword Difficulty/ }));
    expect(screen.getByText(/Not available: Insufficient data/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /Content Gaps/ }));
    expect(screen.getByText("How Our Google Ads Management Process Works")).toBeInTheDocument();
    expect(screen.getByText(/Already present: no change needed/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /Competitors/ }));
    expect(screen.getByText(/not treated as an empty page/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /My Target Page/ }));
    expect(screen.getByText("Analysed live")).toBeInTheDocument();
    expect(screen.getByText(/does not appear in these results/)).toBeInTheDocument();
  });

  it("sends chosen suggestions to the Growth Plan", async () => {
    const posts: { url: string; body: string }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") posts.push({ url: String(url), body: String(init.body) });
      return json({ created: 1, updated: 0, message: "Added to the Action Center and the Growth Plan as suggestions. Nothing was changed on your website." });
    }));
    wrap(<SerpReportView r={REPORT} siteId={7} onChangeTarget={() => {}} />);
    fireEvent.click(screen.getByRole("tab", { name: /Recommendations/ }));
    expect(screen.getByText("Suggestion (review before applying)")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: /Add selected to Growth Plan/ }));
    await screen.findByText(/Nothing was changed on your website/);
    expect(posts[0].url).toContain("/serp/reports/41/actions");
    expect(JSON.parse(posts[0].body)).toEqual({ ids: ["gap-x"] });
  });
});

const REC = {
  id: "h1-missing", title: "Add a clear main heading (H1)", page: "https://qualityresource.net/ppc-management/", priority: "high", priority_label: "High",
  issue: "No <h1> element was found in the fetched HTML of the page.", current: "No H1.", improvement: "Add one H1 at the top of the main content.",
  suggested: { format: "html", content: "<h1>PPC Management in Chicago</h1>\n<p>We manage Google Ads campaigns.</p>", parts: {}, confirm: [], notes: ["Chicago is included because your page already names it."] },
  where: "At the beginning of the main page content.", why: "The H1 tells visitors what the page is about.", benefit: "Clearer topic; not a ranking guarantee.",
  effort: "Low", evidence: ["https://qualityresource.net/ppc-management/: no <h1> in the HTML"], evidence_urls: ["https://qualityresource.net/ppc-management/"],
  basis: "Target page audit", verify: "Re-run this analysis.", element: "h1", change: "Add one H1", source: "SERP comparison", label: "Suggestion (review before applying)",
};
const REC_CONFIRM = { ...REC, id: "section-audience", title: "Say who the service is for", priority: "low", priority_label: "Low", element: "section",
  basis: "Page audit and search intent (not verified by competitors)",
  suggested: { ...REC.suggested, content: "<h2>Who Our PPC Services Are For</h2>\n<p>[CONFIRM: one sentence on the businesses you usually help.]</p>", notes: [] } };
const FULL = { ...REPORT, target_url: "https://qualityresource.net/ppc-management/", page_snapshot: { url: "https://qualityresource.net/ppc-management/" },
  content: { ...REPORT.content, evidence_basis: "Direct business competitors", limited_evidence: "Limited competitor evidence: fewer than 2 comparable pages could be fetched." },
  recommendations: [REC, REC_CONFIRM] };

describe("Recommendations", () => {
  it("shows the full suggestion with content, evidence and the limited-evidence notice", () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({})));
    wrap(<SerpReportView r={FULL} siteId={7} onChangeTarget={() => {}} />);
    fireEvent.click(screen.getByRole("tab", { name: /Recommendations/ }));
    expect(screen.getByText(/Limited competitor evidence/)).toBeInTheDocument();
    expect(screen.getByText("High")).toBeInTheDocument();
    expect(screen.getAllByText("Effort: Low")).toHaveLength(2);
    expect(screen.getByText(/PPC Management in Chicago/)).toBeInTheDocument();
    expect(screen.getAllByText("At the beginning of the main page content.").length).toBeGreaterThan(0);
    expect(screen.getAllByText(/no <h1> in the HTML/).length).toBeGreaterThan(0);
    expect(screen.getByText(/need facts only you know/)).toBeInTheDocument();
  });

  it("sends a suggestion for approval, blocks [CONFIRM] content and marks reviewed", async () => {
    const calls: { url: string; method: string; body: any }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url: String(url), method: init?.method ?? "GET", body: init?.body ? JSON.parse(String(init.body)) : null });
      if (String(url).endsWith("/change")) return json({ change: { id: 9, status: "suggested" }, message: "Sent to the approval workflow as a suggested change. Nothing was changed on your website." }, 201);
      if (init?.method === "PATCH") return json({ id: "h1-missing", reviewed: true });
      return json({});
    }));
    wrap(<SerpReportView r={FULL} siteId={7} onChangeTarget={() => {}} />);
    fireEvent.click(screen.getByRole("tab", { name: /Recommendations/ }));
    const send = screen.getAllByRole("button", { name: /Send for approval/ });
    expect(send[1]).toBeDisabled();
    fireEvent.click(send[0]);
    await screen.findByText(/Nothing was changed on your website/);
    const post = calls.find((c) => c.url.endsWith("/change"))!;
    expect(post.url).toContain("/serp/reports/41/recommendations/h1-missing/change");
    expect(post.body).toEqual({ version: "rule" });
    fireEvent.click(screen.getAllByRole("button", { name: "Mark as reviewed" })[0]);
    await screen.findByText("Reviewed");
    expect(calls.find((c) => c.method === "PATCH")!.body).toEqual({ reviewed: true });
  });

  it("shows the saved AI plan with its warnings and the AI version of a recommendation", () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({})));
    const ai = { provider: "groq", model: "m", label: "AI-written suggestion: check every fact before publishing.", generated_at: "2026-12-11T10:00:00",
      numbers_to_verify: ["40%"], names_to_verify: [], location_flags: [], dropped: ["Schema type FAQPage (already on the page)"],
      claims_to_verify: ["The introduction mentions “LinkedIn Ads”, which your page does not mention: keep it only if you really offer it."],
      recommendations: { "h1-missing": { heading: "Chicago PPC Management", paragraphs: ["AI intro paragraph."], subsections: [], faqs: [] } },
      brief: { title: "PPC Management in Chicago | QRM", meta_description: null, h1: "PPC Management in Chicago", outline: [{ h2: "How It Works", h3: [] }], intro: "Intro.",
        sections: [], faqs: [{ question: "How long?", answer: "[CONFIRM: timeframe]" }], internal_links: [], schema: [], priority_order: ["Fix the H1"] } };
    wrap(<SerpReportView r={{ ...FULL, ai_improvement: ai }} siteId={7} onChangeTarget={() => {}} />);
    fireEvent.click(screen.getByRole("tab", { name: /Recommendations/ }));
    expect(screen.getByText(/LinkedIn Ads/)).toBeInTheDocument();
    expect(screen.getByText(/Numbers not found on your page: 40%/)).toBeInTheDocument();
    expect(screen.getByText("PPC Management in Chicago | QRM")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "AI version" }));
    expect(screen.getByText(/AI intro paragraph/)).toBeInTheDocument();
    expect(screen.getByText(/check every statement/)).toBeInTheDocument();
  });
});

describe("Serp page", () => {
  it("pre-fills the page used last time for this keyword and sends the selected target", async () => {
    const posts: any[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      const u = String(url);
      if (init?.method === "POST") { posts.push(JSON.parse(String(init.body))); return json(REPORT); }
      if (u.includes("/serp/providers")) return json({ configured: "searxng", providers: {} });
      if (u.includes("/serp/reports") && u.includes("keyword=")) return json([{ id: 40, keyword: "chicago ppc management", target_url: "https://qualityresource.net/ppc-management/", collected_at: null, created_at: "2026-12-10T00:00:00", intent: null, difficulty: null, provider: "searxng" }]);
      if (u.includes("/serp/reports")) return json([]);
      if (u.includes("/serp/pages")) return json(PAGES);
      return json({});
    }));
    wrap(<Serp />);
    fireEvent.change(screen.getByPlaceholderText(/chicago ppc management/), { target: { value: "chicago ppc management" } });
    await screen.findByText(/Pre-filled with the page you used last time/);
    fireEvent.click(screen.getByRole("button", { name: "Analyse" }));
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]).toMatchObject({ keyword: "chicago ppc management", site_id: 7, target_url: "https://qualityresource.net/ppc-management/" });
    expect(await screen.findByRole("tab", { name: /Overview/ })).toBeInTheDocument();
  });
});
