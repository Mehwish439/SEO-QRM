import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 7, name: "Demo", url: "https://demo.test/", domain: "demo.test" }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
vi.mock("recharts", async (orig) => ({ ...(await orig<typeof import("recharts")>()), ResponsiveContainer: ({ children }: { children: JSX.Element }) => <div>{children}</div> }));
import { Ga4Card, Ga4Dashboard, Ga4PageBlock, gaDuration, gaInt, gaPct } from "../components/ga4";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const wrap = (ui: JSX.Element) => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>);
const site = { id: 7, name: "Demo", url: "https://demo.test/", domain: "demo.test" } as any;
const status = (over: object) => ({ enabled: true, client_configured: true, client_source: "settings", redirect_uri: "http://localhost:8000/api/gsc/callback",
  scope: "https://www.googleapis.com/auth/analytics.readonly", why: "Read-only access to import traffic.", state: "not_connected", connected: false, scope_granted: false,
  search_console_scope_granted: false, connected_at: null, ...over });
const metrics = (over: object = {}) => ({ total_users: null, active_users: null, new_users: null, sessions: 110, engaged_sessions: 60, engagement_seconds: 3300, views: 220,
  key_events: null, engagement_rate: 0.545, avg_engagement_seconds: 30, ...over });

describe("GA4 formatting", () => {
  it("never shows 0 for a missing value", () => {
    expect(gaInt(null)).toBe("Not available");
    expect(gaPct(undefined)).toBe("Not available");
    expect(gaDuration(null)).toBe("Not available");
    expect(gaInt(0)).toBe("0");
    expect(gaDuration(75)).toBe("1m 15s");
  });
});

describe("Ga4Card", () => {
  it("offers Connect with the read-only explanation when not connected", async () => {
    const calls: string[] = [];
    const open = vi.fn();
    vi.stubGlobal("open", open);
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      calls.push(String(url));
      if (String(url).includes("/ga4/auth-url")) return json({ url: "https://accounts.google.com/o/oauth2/v2/auth?scope=analytics.readonly" });
      return json(status({}));
    }));
    wrap(<Ga4Card />);
    expect(await screen.findByText("Read-only access to import traffic.")).toBeInTheDocument();
    expect(screen.getByText("Import website traffic and conversion data")).toBeInTheDocument();
    expect(screen.getByText("not connected")).toBeInTheDocument();
    expect(screen.queryByText(/planned/i)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Connect Google Account/ }));
    await waitFor(() => expect(open).toHaveBeenCalledWith("https://accounts.google.com/o/oauth2/v2/auth?scope=analytics.readonly", "_blank", "noopener"));
    expect(calls.some((u) => u.includes("/sites/7/ga4"))).toBe(false); // no property panel before connecting
  });

  it("lists properties, shows sync state, tests the connection and starts a sync", async () => {
    const calls: { url: string; method: string; body?: string }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      const u = String(url);
      calls.push({ url: u, method: init?.method ?? "GET", body: init?.body as string | undefined });
      if (u.endsWith("/ga4/status")) return json(status({ state: "connected", connected: true, scope_granted: true, connected_at: 1765400000 }));
      if (u.endsWith("/ga4/properties")) return json({ properties: [{ property_id: "123456789", display_name: "Demo site", account_name: "Demo account", property_type: "" }] });
      if (u.endsWith("/sites/7/ga4")) return json({ has_data: true, periods: [7, 28, 30, 90], link: { property_id: "123456789", property_name: "Demo site", account_name: "Demo account",
        last_sync_at: "2026-12-10T08:00:00", last_sync_status: "partial", last_error: null, synced_start: "2026-09-11", synced_end: "2026-12-09", time_zone: "America/Chicago",
        key_events_configured: [], notes: [], partial_message: "Some optional Analytics metrics are not supported by this report. Your available traffic data has still been imported.",
        reports: { overview: { label: "Overview", status: "partial", status_text: "Imported (some optional metrics not supported)", loaded: ["Sessions", "Users"], not_supported: ["Key events"], message: null },
          country: { label: "Countries", status: "no_data", status_text: "No data in this period", loaded: ["Sessions"], not_supported: [], message: null } } } });
      if (u.endsWith("/ga4/test")) return json({ ok: true, message: "Connected to GA4 property 123456789 (Demo site). Last 7 days: 77 sessions." });
      if (u.endsWith("/ga4/sync")) return json({ job_id: 5 }, 202);
      if (u.includes("/jobs/5")) return json({ id: 5, status: "running", progress: 0.1, message: "Downloading Google Analytics 4 data", result: {}, error: null });
      return json({});
    }));
    wrap(<Ga4Card />);
    expect(await screen.findByText("Property for Demo")).toBeInTheDocument();
    expect(await screen.findByRole("option", { name: /Demo site \(123456789\)/ })).toBeInTheDocument();
    expect(screen.getByText("sync partly done")).toBeInTheDocument();
    expect(screen.getByText(/No key events are marked/)).toBeInTheDocument();
    expect(screen.getByText(/Some optional Analytics metrics are not supported by this report/)).toBeInTheDocument();
    expect(screen.getByText("Sessions, Users")).toBeInTheDocument();  // the metrics that loaded, in plain words
    expect(screen.getByText(/not supported here: Key events/)).toBeInTheDocument();
    expect(screen.getByText("No data in this period")).toBeInTheDocument();
    expect(screen.queryByText(/keyEvents|advertiser|cohort/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Test connection" }));
    expect(await screen.findByText(/Last 7 days: 77 sessions/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Sync now/ }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/sites/7/ga4/sync") && c.method === "POST")).toBe(true));
    expect(screen.getByRole("button", { name: "Disconnect" })).toBeInTheDocument();
  });

  it("explains a revoked connection", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(status({ state: "revoked" }))));
    wrap(<Ga4Card />);
    expect(await screen.findByText("access revoked")).toBeInTheDocument();
    expect(screen.getByText(/Google no longer accepts this connection/)).toBeInTheDocument();
  });
});

describe("Ga4Dashboard", () => {
  it("shows source, date range, Not available user counts, channels and landing pages linked to the page report", async () => {
    const urls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      urls.push(String(url));
      return json({ available: true, source: "Google Analytics 4 (Data API)", property_id: "123456789", property_name: "Demo site", start: "2026-11-12", end: "2026-12-09",
        days: 28, last_sync_at: "2026-12-10T08:00:00", custom: false, totals: metrics(), organic: { name: "Organic Search", ...metrics({ sessions: 80 }) },
        trend: [{ date: "2026-12-08", sessions: 4, organic_sessions: 3 }, { date: "2026-12-09", sessions: 5, organic_sessions: 2 }],
        channels: [{ name: "Organic Search", ...metrics({ sessions: 80 }) }], landing_pages: [{ name: "/ppc/", ...metrics({ sessions: 30 }) }], landing_pages_organic: [],
        devices: [], countries: [], key_events_configured: [], definitions: { engagement_rate: "Engagement rate: engaged sessions ÷ sessions." },
        notes: ["User counts are not available for this range."], periods: [7, 28, 30, 90] });
    }));
    wrap(<Ga4Dashboard site={site} />);
    expect(await screen.findByText(/Source: Google Analytics 4 \(Data API\) · property Demo site \(123456789\)/)).toBeInTheDocument();
    const stat = (label: string) => screen.getAllByText(label).find((el) => el.tagName === "DT")!.parentElement?.textContent;
    expect(stat("Users")).toContain("Not available"); // GA4 users are not added up across days
    expect(stat("Key events")).toContain("Not available"); // no key events marked: never 0
    expect(screen.getByText("Organic sessions").parentElement?.textContent).toContain("80");
    expect(screen.getByText("User counts are not available for this range.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "/ppc/" })).toHaveAttribute("href", "/page-report?url=https%3A%2F%2Fdemo.test%2Fppc%2F");
    fireEvent.click(screen.getByRole("button", { name: "90 days" }));
    await waitFor(() => expect(urls.some((u) => u.includes("days=90"))).toBe(true));
  });

  it("shows an empty state with the reason when nothing was imported", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ available: false, reason: "No GA4 property is selected for this site.", start: "2026-11-12", end: "2026-12-09" })));
    wrap(<Ga4Dashboard site={site} />);
    expect(await screen.findByText("No Google Analytics 4 data")).toBeInTheDocument();
    expect(screen.getByText(/No GA4 property is selected for this site/)).toBeInTheDocument();
  });
});

describe("Ga4PageBlock", () => {
  it("shows GA4 next to Search Console for the page, with the change vs the previous period", () => {
    wrap(<Ga4PageBlock gsc={{ available: true, start: "2026-11-08", end: "2026-12-05", page_totals: { clicks: 12, impressions: 900 } }} ga={{
      available: true, source: "Google Analytics 4 (Data API)", property_id: "1", start: "2026-11-12", end: "2026-12-09", matched_paths: ["/ppc/"],
      organic: { ...metrics({ sessions: 40, key_events: 0 }), users: null }, all_channels: metrics({ sessions: 55 }), previous: { organic: metrics({ sessions: 20 }) },
      site_engagement_rate: 0.6, notes: [], definitions: {} }} />);
    expect(screen.getByText("Visitor behaviour (Google Analytics 4)")).toBeInTheDocument();
    expect(screen.getByText("Organic users").parentElement?.textContent).toContain("Not available");
    expect(screen.getByText("Key events (organic)").parentElement?.textContent).toContain("0");
    expect(screen.getByText("Change vs previous period").parentElement?.textContent).toContain("+100%");
    expect(screen.getByText(/12 clicks and 900 impressions/)).toBeInTheDocument();
  });

  it("says why GA4 is unavailable", () => {
    wrap(<Ga4PageBlock ga={{ available: false, reason: "No GA4 data has been imported for this site yet." }} />);
    expect(screen.getByText("No GA4 data has been imported for this site yet.")).toBeInTheDocument();
  });
});
