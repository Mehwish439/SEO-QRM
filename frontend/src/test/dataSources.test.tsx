import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { breadcrumbsFor } from "../components/Layout";
import { ToastProvider } from "../components/ui";
import DataSources, { validate } from "../pages/DataSources";
import { dataSources } from "../pages/Recommendations";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const wrap = (ui: JSX.Element) => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ToastProvider><MemoryRouter>{ui}</MemoryRouter></ToastProvider></QueryClientProvider>);
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const F = (name: string, label: string, type = "text", extra: object = {}) => ({ name, label, type, required: false, default: null, options: [], help: "", placeholder: "", min: null, max: null, show_when: null, ...extra });
const trendsType = {
  type: "google_trends", name: "Google Trends", description: "", category: "trends", pricing: "free", icon: "trending", managed: false, multiple: false, warnings: ["unofficial is unreliable"], docs_url: "",
  fields: [
    F("method", "Integration method", "select", { required: true, default: "rss", options: [{ value: "rss", label: "RSS" }, { value: "official", label: "Official API" }] }),
    F("rss_url", "RSS feed URL", "url", { default: "https://trends.google.com/trending/rss", show_when: { field: "method", values: ["rss"] } }),
    F("country", "Country / region", "select", { required: true, default: "US", options: [{ value: "US", label: "United States" }, { value: "CA", label: "Canada" }] }),
    F("api_endpoint", "API endpoint", "url", { show_when: { field: "method", values: ["official"] } }),
    F("api_key", "API key or token", "secret", { show_when: { field: "method", values: ["official"] } }),
    F("refresh_minutes", "Refresh interval", "select", { default: "720", options: [{ value: "0", label: "Manual only" }, { value: "720", label: "Every 12 hours" }] }),
  ],
};
const customType = { type: "custom_api", name: "Custom API provider", description: "", category: "custom", pricing: "free", icon: "plug", managed: false, multiple: true, warnings: [], docs_url: "",
  fields: [F("display_name", "Provider name", "text", { required: true }), F("base_url", "API base URL", "url", { required: true }),
    F("auth_type", "Authentication", "select", { default: "none", options: [{ value: "none", label: "None" }, { value: "bearer", label: "Bearer token" }] }),
    F("secret", "API key, token or password", "secret", { required: true, show_when: { field: "auth_type", values: ["bearer"] } }),
    F("term_field", "Term field", "text", { required: true, default: "term" })] };
const trends = { key: "google_trends", provider: "google_trends", name: "Google Trends", description: "Trending searches", category: "trends", pricing: "free", icon: "trending",
  managed: false, custom: false, enabled: false, status: "not_tested", last_error: null, last_success_at: null, last_sync: {}, next_sync_at: null, warnings: [], items: 0,
  can_manage: true, config: { method: "rss", rss_url: "https://trends.google.com/trending/rss", country: "US", refresh_minutes: "720" }, secrets: { api_key: { set: false, masked: null } } };
const gsc = { key: "search_console", provider: "search_console", name: "Google Search Console", description: "Your queries", category: "search_console", pricing: "free", icon: "chart",
  managed: true, enabled: true, status: "not_connected", connected: false, client_configured: true, sites: [{ id: 1, name: "Demo", property: null, rows: 0 }], warnings: [] };

function server(over: Partial<Record<string, (req: Request, body: any) => Response>> = {}, admin = true) {
  const calls: { method: string; url: string; body: any }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET"; const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, url, body });
    const k = `${method} ${url.split("?")[0]}`;
    if (over[k]) return over[k]!(new Request("http://x" + url), body);
    if (k === "GET /api/datasources") return json({ sources: [trends, gsc], can_manage: admin, provider_types: admin ? [trendsType, customType] : [] });
    return json({}, 404);
  }));
  return calls;
}

describe("Search & Trends Data Sources", () => {
  it("lists providers with type, pricing, status and enables Google Trends RSS without an API key", async () => {
    const calls = server({
      "PUT /api/datasources/google_trends/config": (_r, body) => json({ source: { ...trends, enabled: body.enabled ?? true, status: "connected", config: { ...trends.config, ...body.config } },
        test: { ok: true, message: "Connected. 20 items received." } }),
    });
    wrap(<DataSources />);
    const card = await screen.findByTestId("source-google_trends");
    expect(within(card).getByText("Free")).toBeInTheDocument();
    expect(within(card).getByText("Not tested")).toBeInTheDocument();
    expect(within(card).getByText(/Last successful sync: Never/)).toBeInTheDocument();
    // the Google Trends form is open on first visit; RSS needs no key and shows the official default URL
    const form = screen.getByRole("form", { name: "Google Trends configuration" });
    expect(within(form).getByLabelText("RSS feed URL")).toHaveValue("https://trends.google.com/trending/rss");
    expect(within(form).queryByLabelText("API key or token")).not.toBeInTheDocument();
    fireEvent.change(within(form).getByLabelText("Country / region"), { target: { value: "CA" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save configuration" }));
    expect(await screen.findByText("Saved. Connected. 20 items received.")).toBeInTheDocument();
    const put = calls.find((c) => c.method === "PUT")!;
    expect(put.body.enabled).toBe(true);
    expect(put.body.config).toMatchObject({ method: "rss", country: "CA", rss_url: "https://trends.google.com/trending/rss" });
    expect(put.body.secrets).toEqual({});
  });

  it("shows the API key field for the official API and validates before sending", async () => {
    const calls = server();
    wrap(<DataSources />);
    const form = await screen.findByRole("form", { name: "Google Trends configuration" });
    fireEvent.change(within(form).getByLabelText("Integration method"), { target: { value: "official" } });
    expect(within(form).getByLabelText("API key or token")).toBeInTheDocument();
    fireEvent.change(within(form).getByLabelText("API endpoint"), { target: { value: "not a url" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save configuration" }));
    expect(await within(form).findByText("Enter a full address starting with https://")).toBeInTheDocument();
    expect(calls.some((c) => c.method === "PUT")).toBe(false);
  });

  it("tests, syncs and shows a server error for one field", async () => {
    const calls = server({
      "POST /api/datasources/google_trends/test": () => json({ source: { ...trends, status: "error", last_error: "The service is rate-limiting requests (HTTP 429)." },
        test: { ok: false, message: "The service is rate-limiting requests (HTTP 429)." } }),
      "POST /api/datasources/google_trends/sync": () => json({ source: { ...trends, status: "connected", last_success_at: "2026-12-12T10:00:00" }, sync: { ok: true, stored: 20 } }),
      "PUT /api/datasources/google_trends/config": () => json({ detail: { message: "Check the highlighted fields.", field_errors: { rss_url: "This provider only connects to trends.google.com." } } }, 422),
    });
    wrap(<DataSources />);
    const card = await screen.findByTestId("source-google_trends");
    fireEvent.click(within(card).getByRole("button", { name: "Test connection" }));
    expect((await screen.findAllByText("The service is rate-limiting requests (HTTP 429).")).length).toBeGreaterThan(0);
    fireEvent.click(within(card).getByRole("button", { name: "Sync now" }));
    expect(await screen.findByText("Synchronized: 20 items stored.")).toBeInTheDocument();
    expect(within(card).getByText(/Last successful sync: .*2026/)).toBeInTheDocument();
    const form = screen.getByRole("form", { name: "Google Trends configuration" });
    fireEvent.change(within(form).getByLabelText("RSS feed URL"), { target: { value: "https://evil.example/rss" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save configuration" }));
    expect(await within(form).findByText("This provider only connects to trends.google.com.")).toBeInTheDocument();
    expect(calls.filter((c) => c.method === "POST").map((c) => c.url)).toEqual(["/api/datasources/google_trends/test", "/api/datasources/google_trends/sync"]);
  });

  it("adds a custom provider; the token is write-only and the saved value is only shown masked", async () => {
    const saved = { ...trends, key: "custom:partner", provider: "custom_api", name: "Partner", custom: true, icon: "plug", category: "custom",
      config: { display_name: "Partner", base_url: "https://api.partner.example", auth_type: "bearer", term_field: "term" }, secrets: { secret: { set: true, masked: "********" } } };
    const calls = server({ "POST /api/datasources/custom": () => json({ source: saved, test: { ok: true, message: "Connected. 2 items received." } }) });
    wrap(<DataSources />);
    fireEvent.click(await screen.findByRole("button", { name: "Add provider" }));
    const form = screen.getByRole("form", { name: "Custom API provider configuration" });
    fireEvent.change(within(form).getByLabelText("Provider name"), { target: { value: "Partner" } });
    fireEvent.change(within(form).getByLabelText("API base URL"), { target: { value: "https://api.partner.example" } });
    fireEvent.change(within(form).getByLabelText("Authentication"), { target: { value: "bearer" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save configuration" }));
    expect(await within(form).findByText("Required.")).toBeInTheDocument(); // token missing
    fireEvent.change(within(form).getByLabelText("API key, token or password"), { target: { value: "tok-123456" } });
    expect(within(form).getByLabelText("API key, token or password")).toHaveAttribute("type", "password");
    fireEvent.click(within(form).getByRole("button", { name: "Save configuration" }));
    await waitFor(() => expect(calls.some((c) => c.url === "/api/datasources/custom")).toBe(true));
    const post = calls.find((c) => c.url === "/api/datasources/custom")!;
    expect(post.body.secrets).toEqual({ secret: "tok-123456" }) ;
    expect(await screen.findByText("Partner: Saved. Connected. 2 items received.")).toBeInTheDocument();
    expect(localStorage.length === 0 || !Object.values(localStorage).some((v) => String(v).includes("tok-123456"))).toBe(true);
  });

  it("is read-only for non-administrators and shows the Search Console status without duplicating it", async () => {
    server({}, false);
    wrap(<DataSources />);
    expect(await screen.findByText(/Only administrators can change data sources/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Configure" })).not.toBeInTheDocument();
    const sc = screen.getByTestId("source-search_console");
    expect(within(sc).getByText("Not connected")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Connect on the Search Console page/ })).toHaveAttribute("href", "/search-console");
  });

  it("validates fields, places the page under Integrations and names each recommendation's data sources", () => {
    expect(validate(trendsType.fields as any, { method: "official", country: "" }, {}, {})).toEqual({ country: "Required." });
    expect(validate(customType.fields as any, { display_name: "x", base_url: "https://a", auth_type: "bearer", term_field: "t" }, {}, { secret: { set: true } })).toEqual({});
    expect(breadcrumbsFor("/settings/data-sources")).toEqual([{ label: "Integrations" }, { label: "Search & Trends Data Sources", to: "/settings/data-sources" }]);
    expect(breadcrumbsFor("/settings").slice(-1)[0]?.label).toBe("General Settings");
    expect(dataSources({ source: "keywords", evidence_source: "Google Search Console; Google Trends",
      supporting_data: [{ source: "Wikipedia Pageviews (fetched 2026-12-01)", kind: "measured" }, { source: "Google Ads not connected", kind: "unavailable" }] }))
      .toEqual(["AI keyword research", "Google Search Console", "Google Trends", "Wikipedia Pageviews"]);
    expect(dataSources({ source: "audit" })).toEqual(["QRM website crawler"]);
  });
});
