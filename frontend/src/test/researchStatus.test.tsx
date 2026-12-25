import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ResearchStatus } from "../components/researchStatus";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const wrap = (ui: JSX.Element) => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>);

const marketMissing = { what: "Target market", detail: "No target market is saved for this project.", fix: "Open AI Keywords > Market and save the country.", where: "market" };
const status = (o: any = {}) => ({
  market: { status: "missing", label: null, missing: [marketMissing] },
  keyword_research: { status: "limited", summary: "Keyword research runs, but without a confirmed target market: no search volumes and no local keywords.",
    missing: [marketMissing, { what: "Google Ads (optional)", detail: "Search volume, CPC and competition show “Not available”; they are never estimated.", optional: true }],
    metrics: { search_volume: "Not available (Google Ads not connected; never estimated)", difficulty: "Estimated from search-result evidence", impressions: "Search Console" } },
  competitor_discovery: { status: "blocked", summary: "Competitor discovery cannot run until the missing items are fixed.", missing: [marketMissing], can_retry: false,
    active_competitors: 4, last_run: null },
  search_infrastructure: { status: "degraded", provider: "searxng", label: "SearXNG", url: "http://localhost:8888", summary: "Some recent searches failed or returned nothing usable.",
    working_engines: ["bing"], blocked_engines: ["google"], missing: [{ what: "Blocked search engines", detail: "google: Suspended: CAPTCHA", fix: "Run the engine check." }] },
  ...o });

describe("Research status", () => {
  it("shows three separate statuses, what is missing and how to fix it, and blocks retry until the market is saved", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(status())));
    wrap(<ResearchStatus siteId={1} />);
    await screen.findByTestId("research-status");
    expect(screen.getByTestId("kw-summary").textContent).toContain("without a confirmed target market");
    expect(screen.getByTestId("kw-missing").textContent).toContain("How to fix: Open AI Keywords > Market");
    expect(screen.getByTestId("kw-missing").textContent).toContain("Optional: Google Ads");
    expect(screen.getByTestId("kw-metrics").textContent).toContain("never estimated");
    expect(screen.getByTestId("cd-missing").textContent).toContain("Missing: Target market");
    const overview = screen.getByTestId("si-overview").textContent ?? "";
    expect(overview).toContain("Blocked engines1google");  // count and names in the infrastructure overview
    expect(overview).toContain("Working engines1bing");
    expect(overview).toContain("http://localhost:8888");
    expect(screen.getByText("Active competitors kept: 4")).toBeTruthy();
    expect((screen.getByRole("button", { name: /Run discovery/ }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("retries discovery once configuration is fixed, keeping earlier data", async () => {
    const calls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push(`${init?.method ?? "GET"} ${url}`);
      if (String(url).includes("/competitors/refresh/preview")) return json({ job_id: 9 }, 202);
      return json(status({ competitor_discovery: { status: "failed", summary: "The last discovery found no usable search results, so nothing was concluded. Saved competitors were kept.",
        missing: [], can_retry: true, active_competitors: 3, last_run: { job_id: 8, status: "completed" }, outcome: { key: "provider_failure", label: "Search provider failure" } } }));
    }));
    wrap(<ResearchStatus siteId={1} />);
    fireEvent.click(await screen.findByRole("button", { name: /Retry discovery/ }));
    await screen.findByText(/Nothing is saved until you review and apply/);
    expect(calls.some((c) => c.startsWith("POST") && c.includes("/sites/1/competitors/refresh/preview"))).toBe(true);
    expect(calls.some((c) => c.includes("/apply") || c.includes("/competitors/discover"))).toBe(false);  // only a preview: nothing is applied
    expect(calls.some((c) => c.includes("DELETE"))).toBe(false);
  });

  it("dates the last discovery run", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(status({ competitor_discovery: { status: "ready", summary: "Competitor discovery can run.", missing: [], can_retry: true,
      active_competitors: 8, last_run: { job_id: 12, status: "completed", created_at: "2026-12-20T10:00:00", finished_at: "2026-12-20T10:02:10" },
      outcome: { key: "verified", label: "8 verified competitor(s) found." } } }))));
    wrap(<ResearchStatus siteId={1} />);
    const line = (await screen.findByTestId("cd-last-run")).textContent ?? "";
    expect(line).toMatch(/^Last run \(.*2026.*\): 8 verified competitor\(s\) found\.$/);
  });

  it("checks each search engine and shows which work and why the others fail", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (String(url).includes("/serp/engines")) return json({ available: true, check: { summary: "1 of 3 engine(s) returned results: bing.", usable: true, engines: [
        { engine: "bing", status: "working", results: 10, reason: null, fix: null, ms: 900 },
        { engine: "google", status: "captcha", results: 0, reason: "Suspended: CAPTCHA", fix: "The engine showed a CAPTCHA.", ms: 300 },
        { engine: "brave", status: "timeout", results: 0, reason: "timeout", fix: "Raise outgoing.request_timeout.", ms: 3000 }] } });
      return json(status());
    }));
    wrap(<ResearchStatus siteId={1} />);
    fireEvent.click(await screen.findByRole("button", { name: /Check each engine/ }));
    const table = await screen.findByTestId("engine-table");
    expect(table.textContent).toContain("CAPTCHA (suspended)");
    expect(table.textContent).toContain("Timeout");
    expect(table.textContent).toContain("Not available");  // a failed engine's result count is never shown as 0
    expect(screen.getByTestId("engine-summary").textContent).toContain("1 of 3");
  });

  it("renders nothing for an unexpected answer instead of crashing", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ something: "else" })));
    const { container } = wrap(<ResearchStatus siteId={1} />);
    await waitFor(() => expect(container.querySelector("[role=status]")).toBeNull());
    expect(screen.queryByTestId("research-status")).toBeNull();
  });
});
