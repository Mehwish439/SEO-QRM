import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 7, name: "Demo", url: "https://demo.test", domain: "demo.test" }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
import CompetitorIntel, { filterRows } from "../components/CompetitorIntel";
import { ToastProvider } from "../components/ui";
import Recommendations from "../pages/Recommendations";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const wrap = (ui: JSX.Element) => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ToastProvider><MemoryRouter>{ui}</MemoryRouter></ToastProvider></QueryClientProvider>);
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const row = (o: any = {}) => ({ keyword: "web design in springfield", service: "Web Design", service_verified: true, place: "springfield", country: "us", provider: "searxng",
  observed_at: "2026-12-18T10:00:00", previous_observed_at: "2026-12-10T10:00:00", observations: 2, sample_size: 3, state: "missing",
  you: { position: null, url: null, previous_position: null, change: null, label: "Not in the top 3 of the sample" },
  competitors: [{ id: 1, name: "Rival Studio", domain: "rival.test", position: 2, url: "https://rival.test/web/", previous_position: 4 }],
  search_console: { data_kind: "unavailable", note: "No Search Console data for this project." }, ...o });
const report = {
  market: "Springfield, Illinois, United States", services: [{ name: "Web Design", category: "Web Design", page_url: "https://demo.test/web/", needs_recheck: false }],
  detected_not_verified: ["Logo Design"],
  competitors: [{ id: 1, name: "Rival Studio", domain: "rival.test", url: "https://rival.test/", location: "Springfield, IL", status: "active", active: true, classification: "direct",
    by_service: [{ service: "Web Design", offers: "strong", classification: "direct", best_position: 2, serp: [{ query: "web design in springfield", position: 2, url: "https://rival.test/web/" }],
      site_evidence: [{ url: "https://rival.test/web/", field: "heading", text: "Web Design" }] }], history: [], why: "Lists your services.", verified_at: null }],
  analysis: { you: { status: "measured", technical: { health_score: 81, indexable_pages: 40 }, content: { avg_word_count: 700 }, on_page: {}, local: { local_business_schema: true },
    backlinks: { data_kind: "unavailable", rows: null } },
    competitors: [{ id: 1, name: "Rival Studio", domain: "rival.test", status: "not_crawled", reason: "Not crawled yet", backlinks: { data_kind: "unavailable", rows: null } }] },
  comparison: { rows: [row(), row({ keyword: "seo in chicago", service: "SEO", place: "chicago", state: "shared", you: { position: 1, url: "https://demo.test/seo/", previous_position: 3, change: 2, label: "#1" },
    competitors: [{ id: 2, name: "Other", domain: "other.test", position: 5, url: "https://other.test/", previous_position: null }] })],
    counts: { missing: 1, shared: 1, yours_only: 0, neither: 0 }, note: "Position in the search provider's sample on the observation date.", search_console_available: false },
  gaps: [{ id: "g1", type: "keyword", service: "Web Design", keyword: "web design in springfield", competitor: { id: 1, name: "Rival Studio", domain: "rival.test" },
    competitor_url: "https://rival.test/web/", competitor_page: "Web Design | Rival", your_page: "https://demo.test/web/", difference: "Rival Studio is #2; your site is not in the top 3.",
    evidence: ["searxng search sample, US, observed 2026-12-18"], why: "Customers see them, not you.", action: "Strengthen https://demo.test/web/", data_kind: "serp_observed", location: "springfield" }],
  recommendations: [{ id: "ci:1", title: "Improve a page for “web design in springfield” (Web Design)", service: "Web Design", keyword: "web design in springfield", location: "springfield",
    your_url: "https://demo.test/web/", competitor: "Rival Studio", competitor_url: "https://rival.test/web/", difference: "Rival Studio is #2; your site is not in the top 3.",
    evidence: ["searxng search sample"], why: "Customers see them, not you.", action: "Strengthen the page", content_changes: ["Cover what the ranking page covers"],
    title_meta: "Include the keyword in the title.", priority: "medium", impact: { value: "medium", data_kind: "estimated", note: "Estimate, not a forecast." },
    confidence: "medium", difficulty: "moderate", effort: "medium", measurement: "Compare the next observation.", data_kinds: ["serp_observed"] }],
  expansion: [{ id: "e1", topic: "Video Production", competitors: ["Rival Studio"], pages: ["https://rival.test/video/"], note: "Not one of your verified services." }],
  meta: { skipped_unverified_service: 2, verified_services: 1 }, content_gaps: { available: true, reason: null },
  sources: { search: { provider: "searxng", available: true }, search_console: { available: false }, crawls: { you: true, competitors_crawled: 0 },
    backlinks: { available: false, note: "Not available: no reliable backlink source is configured for competitor websites." } },
  freshness: { last_attempt: "2026-12-18T10:00:00", last_attempt_status: "completed", last_success: "2026-12-18T10:00:00", newest_observation: "2026-12-18T10:00:00", stale: false,
    failed_checks: [{ check: "competitor crawls", status: "missing", error: "Not crawled: Rival Studio" }], partial: true },
  data_kinds: { measured: "Measured", serp_observed: "Observed", estimated: "Estimate", unavailable: "Not available" },
};

function server(extra: Record<string, (b: any) => Response> = {}) {
  const calls: { method: string; url: string; body: any }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET"; const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, url, body });
    const key = `${method} ${url.split("?")[0]}`;
    if (extra[key]) return extra[key](body);
    if (key === "GET /api/sites/7/competitor-intelligence") return json(report);
    if (key === "GET /api/sites/7/competitors/schedule") return json({ days: 0, next: null });
    return json({ detail: "not found" }, 404);
  }));
  return calls;
}

describe("Competitor Intelligence dashboard", () => {
  it("shows evidence, freshness and unavailable values without inventing numbers", async () => {
    server();
    wrap(<CompetitorIntel siteId={7} />);
    expect(await screen.findByText(/Competitors per verified service in Springfield, Illinois/)).toBeInTheDocument();
    expect(screen.getByText(/Not crawled: Rival Studio/)).toBeInTheDocument();
    expect(screen.getByText("Partial results")).toBeInTheDocument();
    expect(screen.getByText(/Backlinks: not available/)).toBeInTheDocument();
    // overview: the uncrawled competitor is not shown as 0
    expect(screen.getAllByText("Not crawled").length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("tab", { name: /Keywords & SERP/ }));
    const tr = screen.getByText("web design in springfield").closest("tr")!;
    expect(within(tr).getByText("Not in the top 3 of the sample")).toBeInTheDocument();
    expect(within(tr).getByText(/Rival Studio #2 \(was #4\)/)).toBeInTheDocument();
    expect(within(tr).getByText("Not available")).toBeInTheDocument(); // no Search Console data is not 0
    fireEvent.click(screen.getByRole("tab", { name: /Recommendations/ }));
    expect(screen.getByText(/2 gap\(s\) concern services that are detected but not verified/)).toBeInTheDocument();
    expect(screen.getByText("Include the keyword in the title.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /Business expansion/ }));
    expect(screen.getByText("Video Production")).toBeInTheDocument();
  });

  it("filters by service, city and state, and reclassifies a competitor per service", async () => {
    const calls = server({ "PUT /api/sites/7/competitors/1/classification": (b) => json({ id: 1, ...b }) });
    wrap(<CompetitorIntel siteId={7} />);
    await screen.findByText(/Competitors per verified service/);
    fireEvent.click(screen.getByRole("tab", { name: /Keywords & SERP/ }));
    fireEvent.change(screen.getByRole("combobox", { name: "Filter by city or area" }), { target: { value: "chicago" } });
    expect(screen.queryByText("web design in springfield")).not.toBeInTheDocument();
    expect(screen.getByText("seo in chicago")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /^Competitors/ }));
    fireEvent.change(screen.getByRole("combobox", { name: "Classification of Rival Studio for Web Design" }), { target: { value: "indirect" } });
    await waitFor(() => expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ classification: "indirect", service: "Web Design" }));
    expect(filterRows(report.comparison.rows as any, { competitor: "", service: "", country: "", place: "", keyword: "", priority: "", state: "missing" }).map((r) => r.keyword))
      .toEqual(["web design in springfield"]);
  });

  it("saves recommendations to the workflow only when asked", async () => {
    const calls = server({ "POST /api/sites/7/competitor-intelligence/recommendations": () => json({ saved: { created: 1 }, recommendations: 1 }) });
    wrap(<CompetitorIntel siteId={7} />);
    await screen.findByText(/Competitors per verified service/);
    expect(calls.some((c) => c.method === "POST")).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Save recommendations" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/competitor-intelligence/recommendations"))).toBe(true));
  });
});

describe("Recommendation management", () => {
  const rec = { id: 9, rule_id: "ci:abc", source: "competitors", url: "https://demo.test/web/", title: "Improve a page", severity: "medium", category: "competitors", priority: 50,
    impact: "medium", difficulty: "moderate", status: "planned", status_label: "Planned", problem: "Rival is #2", why: "Customers see them.", fix: "Strengthen it.", ai_suggestion: null,
    ai_provider: null, notes: "", detected_fixed: false, verification: "", assigned_page: null, edited_fields: [], before_edit: {},
    competitor_intel: { service: "Web Design", keyword: "web design in springfield", location: "springfield", your_url: "https://demo.test/web/", competitor: "Rival Studio",
      competitor_url: "https://rival.test/web/", difference: "Rival is #2", why: "x", action: "y", title_meta: "z", priority: "medium", confidence: "medium", difficulty: "moderate",
      effort: "medium", measurement: "m", impact: { value: "medium", note: "Estimate" }, content_changes: ["c"], evidence: ["e"], data_kinds: ["serp_observed"] } };
  it("uses New / Planned / In Progress / Completed / Dismissed and sends edits for review", async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url: String(url), init });
      if (init?.method === "PATCH") return json({ ...rec, ...JSON.parse(String(init.body || "{}")), edited_fields: ["title"], before_edit: { title: "Improve a page" } });
      return json({ total: 1, page: 1, per_page: 25, items: [rec], by_status: { pending: 0, planned: 1, in_progress: 0, applied: 0, verified: 0, rejected: 0 },
        by_group: { confirmed: 1, potential: 0, ai: 0, applied: 0 }, open_by_severity: {}, categories: [], estimate_note: "" });
    }));
    wrap(<Recommendations />);
    fireEvent.click(await screen.findByText("Improve a page"));
    const d = within(await screen.findByRole("dialog"));
    expect(d.getAllByText("Planned").length).toBeGreaterThan(0);
    const status = d.getByRole("combobox", { name: /Status/ }) as HTMLSelectElement;
    expect(Array.from(status.options).map((o) => o.text)).toEqual(["New", "Planned", "In Progress", "Completed", "Dismissed"]);
    expect(d.getByText("Competitor evidence (all fields)")).toBeInTheDocument();
    fireEvent.click(d.getByText("Edit, set priority or assign a page"));
    fireEvent.change(d.getByRole("textbox", { name: "Edit title" }), { target: { value: "Rewrite the web design page" } });
    fireEvent.change(d.getByRole("textbox", { name: "Assigned page" }), { target: { value: "https://demo.test/web-design/" } });
    fireEvent.click(d.getByRole("button", { name: "Save edits" }));
    await waitFor(() => expect(calls.some((c) => c.init?.method === "PATCH" && JSON.parse(String(c.init.body)).title === "Rewrite the web design page"
      && JSON.parse(String(c.init.body)).assigned_page === "https://demo.test/web-design/")).toBe(true));
    expect(await d.findByText(/title was: Improve a page/)).toBeInTheDocument();
  });
});
