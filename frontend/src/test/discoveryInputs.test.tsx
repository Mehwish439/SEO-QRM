import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DiscoveryInputs, DiscoveryOutcome } from "../components/discoveryInputs";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const wrap = (ui: JSX.Element) => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>);

const svc = (o: any = {}) => ({ name: "SEO", normalized: "seo", original: "SEO", confidence: 0.85, source_url: "https://agency.test/seo/", evidence: [],
  method: "rule-based", sources: ["site menu link"], status: "detected", confirmed: false, ...o });
const readiness = (o: any = {}) => ({
  services: [svc(), svc({ name: "Pay Per Click", normalized: "pay per click", confidence: 0.7 }), svc({ name: "Logo Design", normalized: "logo design", confidence: 0.45 })],
  review: { removed: [], renamed: {}, added: [], confirmed: false, saved_at: null }, crawl_id: 3, pages: 20, min_confidence: 0.6,
  services_used: ["SEO", "Pay Per Click"], ready: true, missing: [],
  target_market: { saved: true, country: "us", country_name: "United States", lang: "en", region: "IL", region_name: "Illinois", cities: ["chicago"], coverage: "city",
    service_areas: ["chicago"], label: "Chicago (United States)" },
  queries: [{ query: "seo chicago", original: "SEO Chicago", service: "SEO" }],
  search_provider: { provider: "searxng", configured: true, health: { status: "ok", requests: 4, successes: 4, rate_limits: 0, timeouts: 0, paused_for_seconds: null } }, ...o });

describe("Competitor discovery inputs (no Business Profile)", () => {
  it("shows detected services with confidence, the saved market, the provider and the queries; no Business Profile prompt", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(readiness())));
    wrap(<DiscoveryInputs siteId={1} />);
    await screen.findByTestId("detected-services");
    expect(screen.getByText("SEO")).toBeTruthy();
    expect(screen.getAllByText(/85%/).length).toBeGreaterThan(0);
    expect(screen.getByTestId("target-market").textContent).toContain("Chicago (United States)");
    expect(screen.getByTestId("provider-status").textContent).toContain("searxng");
    expect(screen.getByText("1 searches it will run")).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/Business Profile/);
  });

  it("shows the business model with its evidence, offering kinds and why each search word was added", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(readiness({
      services: [svc({ name: "Hiking Boots", normalized: "hiking boots", kind: "product_category", kind_label: "Product category" })], services_used: ["Hiking Boots"],
      business_model: { model: "ecommerce", label: "Online store / retailer", confidence: 0.9, source: "website", reason: "Online store / retailer: wording: add to cart.",
        uncertain: false, provider_noun: { noun: "online store" } }, notes: [], plans_not_searched: [],
      queries: [{ query: "buy hiking boots online united states", original: "buy Hiking Boots online United States", service: "Hiking Boots", modifier: "buy",
        modifier_reason: "online store: buyers search to buy the product" }] }))));
    wrap(<DiscoveryInputs siteId={1} />);
    const line = await screen.findByTestId("business-model");
    expect(line.textContent).toContain("Online store / retailer");
    expect(line.textContent).toContain("website signals");
    expect(line.textContent).toContain("online store");
    expect(screen.getByText("Product category")).toBeTruthy();
    fireEvent.click(screen.getByText("1 searches it will run"));
    expect(document.body.textContent).toContain("buyers search to buy the product");
  });

  it("says the business model was not determined instead of guessing one", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(readiness({
      business_model: { model: "unknown", label: "Not determined", confidence: 0, source: "website", reason: "The website's pages do not show clearly what kind of business it is." },
      notes: ["Business model not determined: searches use the offering names and the target market only."], plans_not_searched: ["Starter"] }))));
    wrap(<DiscoveryInputs siteId={1} />);
    const line = await screen.findByTestId("business-model");
    expect(line.textContent).toContain("Not determined");
    expect(screen.getByTestId("business-model-note").textContent).toContain("offering names and the target market only");
    expect(line.textContent).toContain("Starter");
    expect(line.textContent).not.toMatch(/company|Online store|Software/);
  });

  it("says plainly when the market is not saved or no service was detected, and never substitutes a location", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(readiness({ services: [], services_used: [], ready: false, queries: [],
      missing: ["Website services: no service was detected.", "Saved target market: save the country."], target_market: { saved: false } }))));
    wrap(<DiscoveryInputs siteId={1} />);
    await screen.findByTestId("no-services");
    expect(screen.getByTestId("market-missing")).toBeTruthy();
    expect(screen.getByTestId("discovery-missing-inputs").textContent).toContain("Saved target market");
  });

  it("removes a detected service and adds one through the review API", async () => {
    const bodies: any[] = [];
    vi.stubGlobal("fetch", vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.method === "PUT") { bodies.push(JSON.parse(String(init.body))); return json(readiness()); }
      return json(readiness());
    }));
    wrap(<DiscoveryInputs siteId={1} />);
    await screen.findByTestId("detected-services");
    fireEvent.click(screen.getByLabelText("Remove Logo Design"));
    await waitFor(() => expect(bodies.length).toBe(1));
    expect(bodies[0].removed).toEqual(["logo design"]);
    fireEvent.change(screen.getByLabelText("Add a service"), { target: { value: "Content Marketing" } });
    fireEvent.click(screen.getByText("Add"));
    await waitFor(() => expect(bodies.length).toBe(2));
    expect(bodies[1].added).toEqual(["Content Marketing"]);
  });
});

describe("Competitor discovery outcome", () => {
  it("distinguishes raw results, candidates and verified competitors, with provider status and categories", () => {
    wrap(<DiscoveryOutcome cd={{ status: "ran", market: "Chicago", target_market: { label: "Chicago (United States)" },
      counts: { raw_results: 40, candidates: 6, verified: 2, direct: 1, indirect: 1, unverified: 2, irrelevant: 2, directories_excluded: 3, informational: 1 },
      provider_status: { provider: "searxng", searches_ok: 3, searches_empty: 1, searches_failed: 1, partial: true },
      query_status: [{ query: "seo chicago", service: "SEO", status: "ok", results: 9, engines_answered: ["bing"], engines_failed: [{ engine: "google" }], execution_ms: 800 },
        { query: "ppc chicago", service: "PPC", status: "failed", error: "timeout" }],
      rejected: [{ domain: "far.test", classification: "unverified", classification_label: "Unverified (potential competitor)", reason: "no location on its website" }] }} />);
    expect(screen.getByText("Verified (partial: some searches failed)")).toBeTruthy();
    expect(screen.getByTestId("discovery-counts").textContent).toContain("40 raw results → 6 candidate websites → 2 verified");
    expect(screen.getByTestId("discovery-provider").textContent).toContain("1 failed (partial results kept)");
    expect(screen.getByText("Unverified (potential competitor)")).toBeTruthy();
  });

  it("reports missing inputs and an unavailable provider as states, not as zero competitors", () => {
    const { unmount } = wrap(<DiscoveryOutcome cd={{ status: "needs_input", missing: ["Saved target market: save the country."] }} />);
    expect(screen.getByText("Inputs missing")).toBeTruthy();
    unmount();
    wrap(<DiscoveryOutcome cd={{ status: "search_failed", error: "SearXNG unreachable" }} />);
    expect(screen.getByText("Search provider unavailable")).toBeTruthy();
  });
});

describe("Blocked search engines are not failed searches", () => {
  it("names the engines that did not answer without calling the run partial when every search answered", () => {
    wrap(<DiscoveryOutcome cd={{ status: "ran", counts: { raw_results: 140, candidates: 9, verified: 3, direct: 2, indirect: 1 },
      provider_status: { provider: "searxng", searches_ok: 14, searches_empty: 0, searches_failed: 0, partial: true, engines_unavailable: ["brave", "duckduckgo", "mojeek"] } }} />);
    expect(screen.getByText("Verified competitors found")).toBeTruthy();
    const line = screen.getByTestId("discovery-provider").textContent ?? "";
    expect(line).toContain("14 searches answered, 0 with no usable results, 0 failed");
    expect(line).not.toContain("partial results kept");
    expect(line).toContain("engines that did not answer (the others were used): brave, duckduckgo, mojeek");
  });
});

describe("Competitor results show companies, not directories", () => {
  it("uses the run outcome and keeps directories, platforms and junk in a separate diagnostic line", () => {
    wrap(<DiscoveryOutcome cd={{ status: "ran", outcome: { key: "irrelevant_results", label: "The search engines returned mostly unrelated pages; this does not mean no competitors exist." },
      counts: { raw_results: 200, candidates: 0, verified: 0, directories_excluded: 9, platforms: 40, junk: 60 } }} />);
    expect(screen.getByText(/does not mean no competitors exist/)).toBeTruthy();
    expect(screen.getByTestId("discovery-diagnostics").textContent).toContain("9 directories / list pages, 40 search-engine and social-platform results, 60 unrelated");
    expect(screen.getByTestId("discovery-counts").textContent).not.toMatch(/directories/);
  });
});
