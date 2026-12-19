import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 7, name: "QRM", url: "https://demo.test/", domain: "demo.test", gsc_property: null }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
import { statItems } from "../components/keywordInsights";
import { ToastProvider } from "../components/ui";
import { DiscoveryPaths } from "../pages/AiKeywords";
import Profile, { itemState } from "../pages/Profile";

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

const labels = { services: "Services", locations: "Locations and service area" };
const profile = {
  id: 1, version: 4, origin: "build", crawl_id: 2, created_at: "2026-12-19T10:00:00", stats: { facts: 3, assumptions: 0, detected: 2, verified: 1, rejected: 1 },
  ai_run_uid: null, ai_provider: null, ai_model: null, prompt_version: null, note: "", section_labels: labels,
  profile: {
    built_from: { crawl_id: 2, pages: 65 }, ai: { used: false, reason: "AI was not requested." }, unavailable: {}, owner_decisions_kept: 2,
    sections: {
      services: [
        { id: "s1", label: "Service (detected on the website)", value: "SEO", kind: "detected", origin: "website", confidence: 0.95, suggested_role: "primary",
          sources: [{ url: "https://demo.test/seo/", quote: "“SEO” links to this page from 64 of 65 pages" }], note: "Found in: site menu link. Not verified by the owner." },
        { id: "s2", label: "Service", value: "Website Design", kind: "fact", origin: "owner", role: "primary", sources: [], note: "Verified by the owner." },
        { id: "s3", label: "Service", value: "Logo Design", kind: "rejected", origin: "owner", sources: [], note: "Rejected by the owner." },
      ],
      locations: [{ id: "l1", label: "Address (schema.org)", value: "129 Fairfield Way, Bloomingdale, IL, 60108, US", kind: "detected", origin: "schema", confidence: 0.8, sources: [], note: "" }],
    },
  },
};
const keyDetails = {
  name: { value: "Quality Resource Marketing", status: "from_website" }, website: { value: "https://demo.test/", status: "from_settings" },
  description: { value: null, status: "missing" }, business_type: { value: "LocalBusiness", status: "from_website" },
  primary_services: [{ value: "Website Design", status: "verified" }], secondary_services: [], other_verified_services: [], detected_services: 1,
  address: { value: "129 Fairfield Way, Bloomingdale, IL, 60108, US", status: "detected" }, city: { value: "Bloomingdale", status: "detected" },
  region: { value: "IL", status: "detected" }, country: { value: "US", status: "detected" }, service_areas: [], target_market: { value: null, status: "missing" },
};
const market = {
  saved: {}, countries: [{ code: "us", name: "United States" }, { code: "ca", name: "Canada" }],
  locations: {
    website_language: { value: "en", note: "The pages declare the spelling variant 'en-us'; it says nothing about where the business is.", source: "html lang" },
    physical_location: [{ value: "129 Fairfield Way, Bloomingdale, IL, 60108, US", status: "unverified" }], service_areas: [],
    detected_service_areas: [{ value: "Chicago", status: "unverified" }], target_market: { country: null, areas: [], status: "missing" },
    competitor_location: { country: null, areas: [], status: "missing", source: null },
  },
};

describe("Business Profile: detected vs verified", () => {
  it("labels detected items with confidence, shows key details and the separate location fields", async () => {
    server({
      "GET /api/sites/7/profile": () => json({ profile, section_labels: labels, versions: [], key_details: keyDetails,
        recheck: { needed: true, meaningful: true, latest_crawl_id: 3, built_from_crawl_id: 2, new_services: ["Video Production"], no_longer_found: [] } }),
      "GET /api/sites/7/market": () => json(market),
    });
    wrap(<Profile />);
    const seo = (await screen.findByText("SEO")).closest("li")!;
    expect(within(seo).getByText("Detected · 95%")).toBeInTheDocument();
    expect(within(seo).getByText("(suggested primary)")).toBeInTheDocument();
    const web = screen.getAllByText("Website Design").find((e) => e.closest("li"))!.closest("li")!;
    expect(within(web).getByText("Verified")).toBeInTheDocument();
    expect(within(web).getByRole("combobox", { name: "Role of Website Design" })).toHaveValue("primary");
    expect(within(web).getAllByText("Primary").some((e) => e.tagName === "SPAN")).toBe(true);
    expect(screen.queryByText("Logo Design")).not.toBeInTheDocument(); // rejected items are folded away
    expect(screen.getByText("Show 1 rejected")).toBeInTheDocument();
    expect(screen.getByText("Key details")).toBeInTheDocument();
    expect(screen.getByText(/Services changed: new: Video Production/)).toBeInTheDocument();
    expect(await screen.findByText(/says nothing about where the business is/)).toBeInTheDocument();
    expect(screen.getByText(/Detected, not verified: Chicago/)).toBeInTheDocument();
    expect(screen.getAllByText("Not set").length).toBe(2); // target market and competitor location are not guessed
  });

  it("verify, reject and role changes are explicit owner edits", async () => {
    const calls = server({
      "GET /api/sites/7/profile": () => json({ profile, section_labels: labels, versions: [], key_details: keyDetails, recheck: null }),
      "PUT /api/sites/7/profile": () => json({ ...profile, version: 5, origin: "edit" }),
      "GET /api/sites/7/market": () => json(market),
      "PUT /api/sites/7/market": (b) => json({ ...market, saved: b }),
    });
    wrap(<Profile />);
    fireEvent.click(await screen.findByRole("button", { name: "Verify SEO" }));
    await waitFor(() => expect(calls.filter((c) => c.method === "PUT").slice(-1)[0]?.body).toEqual({ ops: [{ op: "verify", section: "services", id: "s1" }] }));
    fireEvent.click(screen.getByRole("button", { name: /^Reject 129 Fairfield/ }));
    await waitFor(() => expect(calls.filter((c) => c.method === "PUT").slice(-1)[0]?.body).toEqual({ ops: [{ op: "reject", section: "locations", id: "l1" }] }));
    fireEvent.change(screen.getByRole("combobox", { name: "Role of SEO" }), { target: { value: "secondary" } });
    await waitFor(() => expect(calls.filter((c) => c.method === "PUT").slice(-1)[0]?.body).toEqual({ ops: [{ op: "set_role", section: "services", id: "s1", value: "secondary" }] }));
    // the owner saves the target market explicitly
    fireEvent.click(await screen.findByRole("button", { name: "Set target market" }));
    fireEvent.change(screen.getByRole("combobox", { name: "Target country" }), { target: { value: "us" } });
    fireEvent.change(screen.getByRole("textbox", { name: "Target areas" }), { target: { value: "Chicago, Bloomingdale" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls.find((c) => c.method === "PUT" && c.url.endsWith("/market"))?.body)
      .toMatchObject({ country: "us", areas: ["Chicago", "Bloomingdale"], competitor: { country: null, areas: [] } }));
  });

  it("treats older website-read facts in services and locations as detected", () => {
    const base = { id: "x", label: "L", value: "V", sources: [], note: "" };
    expect(itemState({ ...base, kind: "fact", origin: "schema" }, "services")).toBe("detected");
    expect(itemState({ ...base, kind: "fact", origin: "schema" }, "business")).toBe("website");
    expect(itemState({ ...base, kind: "fact", origin: "owner" }, "locations")).toBe("verified");
  });
});

describe("Keyword report stat states", () => {
  it("never shows 0 for a source that did not run", () => {
    const stats = { total_keywords: 489, primary: 10, long_tail: 300, local: 40, commercial: 100, rising: 0, declining: 0, with_volume: 0, missing_volume: 489,
      competitors_analyzed: 0, content_gaps: 83, high_priority: 12 };
    const states = {
      with_volume: { kind: "unavailable", label: "Not available", reason: "No search volumes: Google Ads customer is not active" },
      rising: { kind: "unavailable", label: "Not available", reason: "Needs search history" },
      competitors_analyzed: { kind: "not_run", label: "Not run", reason: "Competitor discovery did not run: Verified services" },
      total_keywords: { kind: "calculated", label: "Calculated", reason: null },
    } as any;
    const items = statItems(stats, states);
    const by = Object.fromEntries(items.map((i) => [i.label, i]));
    expect(by["With search volume"].value).toBe("Not available");
    expect(by["Rising"].value).toBe("Not available");
    expect(by["Competitors analysed"].value).toBe("Not run");
    expect(by["Competitors analysed"].tooltip).toMatch(/Verified services/);
    expect(by["Keywords"].value).toBe("489");
    // a report without states (older) keeps the numbers
    expect(statItems(stats, null)[0].value).toBe("489");
  });
});

describe("Competitor discovery paths", () => {
  it("shows what each path used or is missing", () => {
    render(<DiscoveryPaths paths={{
      verified: { label: "Verified profile (path A)", status: "not_ready", missing: ["Verified services: verify them in the Business Profile."], inputs: {} },
      provisional: { label: "Website-detected services + saved market (path B)", status: "ran", found: 3, provisional: true, market: "Chicago (United States)",
        missing: [], inputs: { services: ["SEO", "Website Design"] } },
    }} />);
    expect(screen.getByText(/could not run/)).toBeInTheDocument();
    expect(screen.getByText("Verified services: verify them in the Business Profile.")).toBeInTheDocument();
    expect(screen.getByText(/3 found \(provisional\)/)).toBeInTheDocument();
    expect(screen.getByText(/Inputs: SEO, Website Design · market Chicago/)).toBeInTheDocument();
  });
});

describe("Business Profile: website verification, evidence and the market picker", () => {
  const verified = {
    id: "v1", label: "Service (verified on the website)", value: "PPC Management Services", kind: "fact", origin: "website_verified", category: "PPC Management Services",
    verified_at: "2026-12-18", verification_reason: "Dedicated page that names the service, linked from the site menu.",
    evidence: { page_url: "https://demo.test/ppc/", page_title: "PPC Management | QRM", heading: "PPC Management Services", excerpt: "We manage PPC campaigns.",
      method: "site menu link", detection_method: "rules (no AI)" },
    sources: [{ url: "https://demo.test/ppc/", quote: "" }], note: "",
  };
  const flagged = { ...verified, id: "v2", value: "Website Maintenance Services", category: "Website Maintenance Services",
    needs_recheck: { reason: "Kept as verified, but the supporting page answered HTTP 404 in the latest crawl. Recheck it.", since: "2026-12-19" } };
  const added = { id: "o1", label: "Service", value: "Video Production", kind: "fact", origin: "owner", sources: [], note: "Added by the owner on 2026-12-19." };
  const prof = { ...profile, profile: { ...profile.profile,
    ai: { used: true, partial: true, reason: "1 of 2 AI batches failed; the profile uses the 1 that succeeded plus website detection.",
      budget: { input_tokens: 3000, output_tokens: 1200, tokens_per_minute: 6000 }, coverage: { pages_total: 65, pages_sent: 30, duplicates: 4, pages_skipped: 0 },
      batches: [{ n: 1, status: "ok", groups: ["SEO"] }, { n: 2, status: "failed", error: "Groq asks to wait 30 s.", groups: ["PPC"] }], verified: 3, items: 4 },
    sections: { ...profile.profile.sections, services: [verified, flagged, added] } } };
  const mk = { ...market, locations: { ...market.locations,
    registered_address: { value: "129 Fairfield Way, Bloomingdale, IL, 60108, US", status: "unverified", confirmation: "detected" },
    suggested_market: { country: "us", region: "IL", region_name: "Illinois", cities: ["Chicago"], coverage: "city_surrounding",
      label: "Chicago, Illinois, United States and surrounding areas", evidence: [{ what: "The website names Chicago as a service area.", url: null }],
      note: "Suggested from the website only. It is used once you confirm (save) it." } } };

  it("shows verified-on-website services with evidence, recheck flags, manual additions and AI batch status", async () => {
    server({
      "GET /api/sites/7/profile": () => json({ profile: prof, section_labels: labels, versions: [], key_details: keyDetails, recheck: null }),
      "GET /api/sites/7/market": () => json(mk),
    });
    wrap(<Profile />);
    const ppc = (await screen.findByText("PPC Management Services", { selector: "span.font-medium" })).closest("li")!;
    expect(within(ppc).getByText("Verified (website)")).toBeInTheDocument();
    fireEvent.click(within(ppc).getByRole("button", { name: "View evidence" }));
    expect(within(ppc).getByText("PPC Management | QRM")).toBeInTheDocument();
    expect(within(ppc).getByText("“We manage PPC campaigns.”")).toBeInTheDocument();
    expect(within(ppc).getByText(/linked from the site menu/)).toBeInTheDocument();
    const maint = screen.getByText("Website Maintenance Services", { selector: "span.font-medium" }).closest("li")!;
    expect(within(maint).getByText(/Needs recheck \(since 2026-12-19\).*HTTP 404/)).toBeInTheDocument();
    expect(within(maint).getByText("Verified (website)")).toBeInTheDocument();
    const vid = screen.getByText("Video Production", { selector: "span.font-medium" }).closest("li")!;
    expect(within(vid).getByText("Manually added")).toBeInTheDocument();
    expect(screen.getByText("Batch 1: ok")).toBeInTheDocument();
    expect(screen.getByText("Batch 2: failed")).toBeInTheDocument();
    expect(screen.getByText(/1 of 2 AI batches failed/)).toBeInTheDocument();
    expect(screen.getByText(/30 of 65 pages sent, 4 duplicate/)).toBeInTheDocument();
  });

  it("suggests a market without saving it, and saves state, cities and coverage only when confirmed", async () => {
    const calls = server({
      "GET /api/sites/7/profile": () => json({ profile: prof, section_labels: labels, versions: [], key_details: keyDetails, recheck: null }),
      "GET /api/sites/7/market": () => json(mk),
      "GET /api/market/options": (_b, url) => json({ countries: [], coverage: [{ code: "city", name: "City only" }, { code: "city_surrounding", name: "City and surrounding areas" }],
        regions: url.includes("country=us") ? [{ code: "IL", name: "Illinois" }, { code: "IN", name: "Indiana" }] : [],
        cities: url.includes("region=IL") ? ["Bloomingdale", "Chicago", "Naperville"] : [] }),
      "PUT /api/sites/7/market": (b) => json({ ...mk, saved: b }),
    });
    wrap(<Profile />);
    expect(await screen.findByText("Chicago, Illinois, United States and surrounding areas")).toBeInTheDocument();
    expect(screen.getByText(/\(detected\)/)).toBeInTheDocument(); // the registered address is only detected
    expect(calls.some((c) => c.method === "PUT")).toBe(false); // a suggestion is never saved by itself
    fireEvent.click(screen.getByRole("button", { name: "Review and confirm" }));
    expect(await screen.findByRole("option", { name: "Naperville" })).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Target state or region" })).toHaveValue("IL");
    fireEvent.change(screen.getByRole("combobox", { name: "Add a city" }), { target: { value: "Naperville" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls.find((c) => c.method === "PUT" && c.url.endsWith("/market"))?.body)
      .toMatchObject({ country: "us", region: "IL", cities: ["Chicago", "Naperville"], coverage: "city_surrounding" }));
  });
});
