import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 7, name: "Demo", url: "https://demo.test/", domain: "demo.test" }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
import Backlinks from "../pages/Backlinks";
import BacklinkGaps from "../pages/backlinks/Gaps";
import BacklinkImports from "../pages/backlinks/Imports";
import LinkOpportunities from "../pages/backlinks/Opportunities";
import Outreach from "../pages/backlinks/Outreach";
import BacklinkOverview from "../pages/backlinks/Overview";
import BacklinkSources from "../pages/backlinks/Sources";
import BacklinkStrategy from "../pages/backlinks/Strategy";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const wrap = (el: ReactElement) => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter>{el}</MemoryRouter></QueryClientProvider>);

type Route = (url: string, init?: RequestInit) => unknown;
function api(routes: Record<string, Route>, calls: { method: string; url: string; body?: unknown }[] = []) {
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ method: init?.method ?? "GET", url: String(url), body: init?.body });
    const path = String(url).split("?")[0];
    for (const [k, fn] of Object.entries(routes).sort((a, b) => b[0].length - a[0].length)) if (path.endsWith(k)) { const r = fn(String(url), init); return r instanceof Response ? r : json(r); }
    return json({ detail: "not mocked" }, 404);
  }));
  return calls;
}

const cat = (label: string, o: object) => ({ label, note: `${label} note`, ...o });
const categories = {
  confirmed: cat("Confirmed backlink", { links: 3, domains: 2 }), previously_confirmed: cat("Previously confirmed, not recently verified", { links: 1, domains: 1 }),
  imported_unverified: cat("Imported, unverified", { links: 40, domains: 12 }), discovered_opportunity: cat("Discovered opportunity", { prospects: 9 }),
  potential_competitor_link: cat("Potential competitor link", { prospects: 4 }), internal_link: cat("Internal link", { links: null, crawl_id: null }),
};
const prospect = (o: object = {}) => ({
  id: 5, domain: "mentionsite.com", source_url: "https://mentionsite.com/review", title: "Demo review", category: "unlinked_mentions", category_label: "Unlinked brand mention",
  evidence: [{ kind: "search_result", source: "SearXNG discovered", query: "\"Demo\" -site:demo.test", url: "https://mentionsite.com/review", text: "We worked with Demo", at: "2026-12-24T10:00:00" },
    { kind: "page_check", source: "Crawler detected", url: "https://mentionsite.com/review", text: "The page mentions your business but has no link to your website.", at: "2026-12-24T10:01:00" }],
  relevance: "Mentions your business.", matched_terms: [], target_url: "https://demo.test/", target_reason: "Brand mentions are usually linked to the homepage.",
  approach: "Ask the page owner whether they would add a link.", competitor_domains: [], links_to_site: false, verification: "page_checked", verification_label: "Page checked by QRM",
  priority: "high", priority_score: 61, priority_detail: { score: 61, components: [{ factor: "Acquisition potential of this opportunity type", points: 25 }], basis: "QRM's transparent score. Not a domain authority, traffic or link-value estimate." },
  confidence: "high", effort: "low", status: "discovered", status_label: "Discovered", allowed_transitions: ["qualified", "rejected"], source: "SearXNG discovered",
  record_kind: "Discovered opportunity", is_gap: false, contact_name: null, contact_email: null, contact_url: null, contacted_at: null, follow_up_at: null, response_at: null,
  response_summary: "", notes: "", backlink_id: null, follow_up_due: false, discovered_at: "2026-12-24T10:00:00", last_seen_at: "2026-12-24T10:00:00",
  history: [{ id: 1, kind: "discovered", from_status: null, to_status: "discovered", note: "Found by discovery job #4", at: "2026-12-24T10:00:00", changes: {} }], ...o });
const prospects = (items = [prospect()]) => ({ items, total: items.length, page: 1, per_page: 50, counts: { status: { discovered: 1, qualified: 2 }, category: {}, priority: {} },
  statuses: {}, categories: { unlinked_mentions: "Unlinked brand mention", resource_pages: "Resource page" }, verification: { page_checked: "Page checked by QRM", search_result: "Search result only" } });

describe("Backlink Intelligence", () => {
  it("overview shows every data category on its own, Not available for missing data, and starts discovery", async () => {
    const calls = api({
      "/backlink-intel/overview": () => ({ categories, prospects: {}, competitor_gaps: { total: 4, gaps: 3 }, top_prospects: [prospect()], follow_ups_due: [], strategies: 2,
        running_jobs: { backlink_discovery: null, backlink_strategies: null, backlink_verify: null }, last_discovery: null, last_strategy_run: null, last_verification: null,
        ai: { enabled: true, provider: "groq", model: "llama-3.3-70b" }, note: "Each category is counted on its own." }),
      "/backlink-intel/discover": () => ({ job_id: 9 }), "/jobs/9": () => ({ id: 9, status: "running", progress: 0.3, message: "Searching 2 of 11" }),
    });
    wrap(<BacklinkOverview />);
    await screen.findByTestId("categories");
    expect(screen.getByTestId("category-confirmed").textContent).toContain("3links");
    expect(screen.getByTestId("category-imported_unverified").textContent).toContain("40links");
    expect(screen.getByTestId("category-discovered_opportunity").textContent).toContain("9prospects");
    expect(screen.getByTestId("category-internal_link").textContent).toContain("Not available");
    expect(screen.queryByText(/53/)).toBeNull(); // no total that adds categories together
    expect(screen.getByTestId("next-actions").textContent).toContain("mentionsite.com");
    // a gap is only a seen competitor link; mention-only prospects are counted apart, never as "competitor-linked"
    expect(screen.getByTestId("gap-summary").textContent).toContain("3 verified (competitor link seen) · 4 competitor prospects");
    fireEvent.click(screen.getByRole("button", { name: /Run discovery/ }));
    await screen.findByText("Searching 2 of 11");
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/sites/7/backlink-intel/discover"))).toBe(true);
  });

  it("opportunities: filters reach the API, the drawer shows labelled evidence and records workflow steps", async () => {
    let current = prospect();
    const calls = api({
      "/sites/7/link-prospects": () => prospects([current]),
      "/link-prospects/5": () => current,
      "/link-prospects/5/status": (_u, init) => { const b = JSON.parse(String(init?.body)); current = prospect({ status: b.status, status_label: "Qualified", allowed_transitions: ["approved", "discovered", "rejected"] }); return current; },
    });
    wrap(<LinkOpportunities />);
    const table = await screen.findByTestId("prospect-list");
    fireEvent.change(screen.getByLabelText("Category"), { target: { value: "unlinked_mentions" } });
    await waitFor(() => expect(calls.some((c) => c.url.includes("/link-prospects?") && c.url.includes("category=unlinked_mentions"))).toBe(true));
    fireEvent.click(within(table).getByText("mentionsite.com"));
    const drawer = await screen.findByTestId("prospect-detail");
    expect(within(drawer).getByText(/Discovery evidence, not a confirmed backlink/)).toBeTruthy();
    const ev = within(drawer).getByTestId("prospect-evidence");
    expect(within(ev).getByText("SearXNG discovered")).toBeTruthy();
    expect(within(ev).getByText("Crawler detected")).toBeTruthy();
    expect(ev.textContent).toContain("Search: “\"Demo\" -site:demo.test”");
    expect(within(drawer).getByTestId("prospect-score").textContent).toContain("+25");
    expect(within(drawer).queryByRole("button", { name: "Mark as contacted" })).toBeNull(); // not approved yet
    fireEvent.click(within(drawer).getByRole("button", { name: "Qualify" }));
    await waitFor(() => expect(within(screen.getByTestId("prospect-detail")).getByRole("button", { name: "Approve for outreach" })).toBeTruthy());
    const post = calls.find((c) => c.method === "POST" && c.url.endsWith("/link-prospects/5/status"));
    expect(JSON.parse(String(post?.body)).status).toBe("qualified");
  });

  it("rejecting a prospect needs a reason", async () => {
    api({ "/sites/7/link-prospects": () => prospects(), "/link-prospects/5": () => prospect() });
    wrap(<LinkOpportunities />);
    fireEvent.click(within(await screen.findByTestId("prospect-list")).getByText("mentionsite.com"));
    const drawer = await screen.findByTestId("prospect-detail");
    fireEvent.click(within(drawer).getByRole("button", { name: "Reject" }));
    const form = within(drawer).getByTestId("status-form");
    const confirm = within(form).getByRole("button", { name: "Confirm" }) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);
    fireEvent.change(within(form).getByLabelText(/Why reject/), { target: { value: "Not relevant" } });
    expect(confirm.disabled).toBe(false);
  });

  it("imports: preview first, then commit; history lists every import with its source", async () => {
    const preview = { files: [{ file: "Latest links.csv", format: "gsc_latest_links", format_label: "Search Console links export (linking pages)", provider: "gsc_export",
      provider_label: "GSC reported", headers: ["Linking page", "Last crawled"], mapping: { source_url: "Linking page", discovered_at: "Last crawled" }, auto_mapping: {},
      rows_total: 5, valid_count: 2, duplicates_in_file: 1, duplicates_existing: 0, invalid: 2, warnings: ["No target column: the linked page on your website is unknown until the links are verified."],
      sample: [{ source_url: "https://news.example.org/story", target_url: null, anchor: null, rel: null, nofollow: null, discovered_at: "2026-11-30T00:00:00" }],
      problems: [{ row: 3, kind: "invalid", reason: "Source is not a valid http(s) URL: ftp://files.example.com/a" }], aggregates: {} }],
      fields: { source_url: "Source URL", target_url: "Target URL" }, totals: { rows_total: 5, valid: 2, duplicates_in_file: 1, duplicates_existing: 0, invalid: 2 },
      note: "Nothing has been imported yet." };
    const calls = api({
      "/backlink-intel/imports/preview": () => preview,
      "/sites/7/backlink-intel/imports": (_u, init) => (init?.method === "POST" ? { added: 2, duplicates: 1, invalid: 2, imports: [] }
        : { items: [{ id: 1, created_at: "2026-12-24T10:00:00", filename: "Latest links.csv", provider_label: "GSC reported", format_label: "Search Console links export (linking pages)",
          rows_total: 5, added: 2, duplicates: 1, invalid: 2, summary_only: false }], formats: {}, fields: {} }),
    });
    const { container } = wrap(<BacklinkImports />);
    await screen.findByTestId("import-history");
    expect(within(screen.getByTestId("import-history")).getByText("GSC reported")).toBeTruthy();
    const input = container.querySelector("input[type=file]") as HTMLInputElement;
    fireEvent.change(input, { target: { files: [new File(["Linking page\n"], "Latest links.csv", { type: "text/csv" })] } });
    const pv = await screen.findByTestId("import-preview");
    expect(within(pv).getByTestId("preview-counts").textContent).toContain("2 valid");
    expect(within(pv).getByTestId("import-problems").textContent).toContain("Row 3");
    expect(calls.filter((c) => c.method === "POST" && c.url.endsWith("/imports")).length).toBe(0); // the preview wrote nothing
    fireEvent.click(screen.getByRole("button", { name: "Import" }));
    await screen.findByText(/Imported: 2 new links/);
    const post = calls.find((c) => c.method === "POST" && c.url.endsWith("/sites/7/backlink-intel/imports"));
    expect(post?.body instanceof FormData).toBe(true);
  });

  it("data sources show each provider with its record label, state and limitation", async () => {
    api({ "/backlink-intel/sources": () => ({ categories: { confirmed: "Confirmed backlink", internal_link: "Internal link" }, labels: {}, sources: [
      { id: "gsc", label: "Google Search Console", purpose: "Google-reported backlink information", record_label: "GSC reported", connection: "connected", available: false,
        last_success: null, records: 0, errors: [], limitations: "The Search Console API has no Links report endpoint.", next_action: "Import a Search Console links export" },
      { id: "searxng", label: "SearXNG", purpose: "Public discovery and link prospects", record_label: "SearXNG discovered", connection: "configured", available: true,
        last_success: "2026-12-24T10:00:00", records: 13, errors: ["Bing engine timed out"], limitations: "Search results are discovery evidence.", next_action: "Run discovery",
        working_engines: ["google cse"], blocked_engines: ["bing"] },
      { id: "ai", label: "AI provider", purpose: "Evidence analysis and strategy", record_label: "AI assessed", connection: "not_configured", available: false, last_success: null,
        records: null, errors: ["No AI provider is configured."], limitations: "Never presented as verified facts.", next_action: "Configure an AI provider" }] }) });
    wrap(<BacklinkSources />);
    const s = await screen.findByTestId("sources");
    expect(within(s).getByText("GSC reported")).toBeTruthy();
    expect(within(s).getByText("AI assessed")).toBeTruthy();
    expect(s.textContent).toContain("no Links report endpoint");
    expect(s.textContent).toContain("Not applicable");
    expect(s.textContent).toContain("Bing engine timed out");
    expect(within(s).getByText("Not configured")).toBeTruthy();
  });

  it("AI strategy: generation is disabled without a provider, and the reason is shown", async () => {
    api({ "/backlink-intel/strategies": () => ({ items: [], total: 0, counts: {}, categories: [], statuses: [], running_job_id: null, last_run: null,
      ai: { enabled: false, reason: "No AI provider is configured." } }) });
    wrap(<BacklinkStrategy />);
    expect((await screen.findByTestId("ai-provider")).textContent).toContain("No AI provider is configured.");
    expect((screen.getByRole("button", { name: /Generate strategies/ }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("No link-building strategies yet")).toBeTruthy();
  });

  it("AI strategy: a failed run shows the provider's error", async () => {
    api({ "/backlink-intel/strategies": () => ({ items: [], total: 0, counts: {}, categories: [], statuses: [], running_job_id: null,
      last_run: { job_id: 3, status: "failed", error: "groq failed: rate limited. No strategies were saved; the evidence is unchanged.", result: {}, finished_at: "2026-12-24T10:00:00" },
      ai: { enabled: true, provider: "groq", model: "llama-3.3-70b" } }) });
    wrap(<BacklinkStrategy />);
    expect((await screen.findByTestId("last-run")).textContent).toContain("groq failed: rate limited");
  });

  it("competitor gap groups sites by verified competitor and says what was actually seen", async () => {
    api({ "/backlink-intel/gaps": () => ({ note: "A gap is a site that appears to link to a verified competitor.", total: 1, gaps: 1,
      verified_competitors: [{ name: "Rival", domain: "rival.example" }],
      competitors: [{ competitor: "rival.example", link_seen: 1, mentioned_only: 0, already_links_to_you: 0,
        prospects: [prospect({ id: 6, domain: "gapsite.org", category: "competitor_gap", category_label: "Competitor backlink gap", verification: "link_seen", verification_label: "Link seen on the page by QRM" })] }] }) });
    wrap(<BacklinkGaps />);
    const g = await screen.findByTestId("gap-group");
    expect(within(g).getByText("gapsite.org")).toBeTruthy();
    expect(within(g).getByText("Link seen on the page by QRM")).toBeTruthy();
    expect(screen.getByText("Rival · rival.example")).toBeTruthy();
  });

  it("profile keeps confirmed, previously confirmed and imported links apart and shows quality signals", async () => {
    api({
      "/backlinks/summary": () => ({ total: 44, referring_domains: 15, follow: 10, nofollow: 4, rel_unknown: 30, statuses: {}, origins: {}, top_domains: [], top_anchors: [],
        anchor_types: {}, top_targets: [], broken_targets: [], opportunities: [], coverage_note: "x", crawl_used_for_targets: 3 }),
      "/backlink-intel/profile": () => ({ categories, by_source: { "GSC reported": 30, "CSV imported": 14 }, not_found_on_last_check: 1, last_verification_at: null,
        last_import_at: "2026-12-24T10:00:00", coverage_note: "Only links in your imported datasets and links QRM verified are shown." }),
      "/sites/7/backlinks": () => ({ total: 1, page: 1, per_page: 50, items: [{ id: 1, source_url: "https://news.example.org/story", source_domain: "example.org", target_url: null,
        anchor: null, nofollow: null, origin: "gsc_export", source: "GSC reported", status: "unverified", http_status: null, category: "imported_unverified",
        category_label: "Imported, unverified", first_seen: "2026-12-24T10:00:00", last_checked: null }] }),
      "/backlink-intel/risk": () => ({ signals: [{ id: "exact_match_anchors", severity: "review", title: "Many exact-match service anchors", detail: "7 of 12 links…", evidence: [] }],
        domains_to_review: [], checked_links: 44, note: "Signals are prompts for a person to look, not verdicts." }),
    });
    wrap(<Backlinks />);
    const stats = await screen.findByTestId("profile-stats");
    await waitFor(() => expect(stats.textContent).toContain("2 referring domains")); // confirmed: 3 links from 2 domains
    const value = (label: string) => within(stats).getByTitle(label).parentElement?.nextElementSibling?.textContent;
    expect(value("Confirmed backlinks")).toBe("3");
    expect(value("Previously confirmed")).toBe("1");
    expect(value("Imported, unverified")).toBe("40");
    expect(stats.textContent).toContain("12 referring domains");
    expect(stats.textContent).not.toContain("44"); // the mixed total is not shown as a backlink count
    await waitFor(() => expect(screen.getAllByText("Imported, unverified", { selector: "span" }).length).toBeGreaterThan(1)); // label + the row's category badge
    fireEvent.click(screen.getByRole("tab", { name: /Quality & risk/ }));
    const q = await screen.findByTestId("quality-signals");
    expect(q.textContent).toContain("Many exact-match service anchors");
    expect(q.textContent).toContain("not verdicts");
  });

  it("an empty profile still shows the crawler's internal links, labelled as not backlinks", async () => {
    api({
      "/backlinks/summary": () => ({ total: 0, referring_domains: 0, statuses: {}, origins: {}, top_domains: [], top_anchors: [], anchor_types: {}, top_targets: [], broken_targets: [], opportunities: [] }),
      "/backlink-intel/profile": () => ({ categories, by_source: {}, coverage_note: "x" }),
      "/backlink-intel/internal": () => ({ available: true, crawl_id: 1, internal_links: 2612, html_pages: 65, broken_internal: 41, orphan_pages: [], orphans_detectable: true,
        broken_examples: [{ target_url: "https://demo.test/gone/", status: 404, source_url: "https://demo.test/blog/" }], most_linked: [], weakly_linked: [], note: "Internal links connect pages of this website." }),
    });
    wrap(<Backlinks />);
    expect(await screen.findByText("No backlink data imported yet")).toBeTruthy();
    const internal = await screen.findByTestId("internal-links");
    expect(internal.textContent).toContain("2,612");
    expect(within(screen.getByTestId("broken-internal")).getByText("HTTP 404")).toBeTruthy();
    expect(internal.textContent).toContain("Showing 1 of 41");
    expect(screen.getByRole("heading", { name: /Internal links/ }).textContent).toContain("not backlinks");
  });

  it("outreach tabs follow the workflow order and open on Qualified", async () => {
    api({ "/sites/7/link-prospects": () => prospects([]) });
    wrap(<Outreach />);
    await screen.findByTestId("outreach-list");
    const tabs = screen.getAllByRole("tab").map((t) => t.textContent?.replace(/\d+$/, ""));
    expect(tabs).toEqual(["Discovered", "Qualified", "Approved", "Contacted", "Follow-up required", "Response received", "Link acquired", "Rejected"]);
    expect(screen.getByRole("tab", { selected: true }).textContent).toContain("Qualified");
  });
});
