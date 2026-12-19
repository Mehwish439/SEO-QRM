import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 1, name: "QRM", url: "https://demo.test/", domain: "demo.test", gsc_property: "sc-domain:demo.test" }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
import { ToastProvider } from "../components/ui";
import SearchConsole from "../pages/SearchConsole";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const wrap = (ui: JSX.Element) => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ToastProvider><MemoryRouter>{ui}</MemoryRouter></ToastProvider></QueryClientProvider>);
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

function server(routes: Record<string, () => Response>) {
  const calls: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${url.split("?")[0]}`;
    calls.push(key);
    return routes[key] ? routes[key]() : json({ detail: "not found" }, 404);
  }));
  return calls;
}
const base = { client_configured: true, redirect_uri: "http://localhost:8000/api/gsc/callback", connected_at: null };

describe("Search Console connection", () => {
  it("shows a refused authorisation as 'reconnect needed' with a reconnect button, keeping the selected property", async () => {
    const calls = server({
      "GET /api/gsc/status": () => json({ ...base, state: "revoked", connected: false, via: null, revoked_at: 1797396060, revoked_reason: "invalid_grant", grant_expires_at: null, time_limited: true }),
      "GET /api/gsc/auth-url": () => json({ url: "https://accounts.google.com/o/oauth2/v2/auth?x=1" }),
    });
    const open = vi.spyOn(window, "open").mockReturnValue(null);
    wrap(<SearchConsole />);
    expect(await screen.findByText("reconnect needed")).toBeTruthy();
    expect(screen.getByText(/no longer accepts the stored Search Console authorisation/)).toBeTruthy();
    expect(screen.getByText(/Testing mode/)).toBeTruthy();
    expect(screen.getAllByText("sc-domain:demo.test").length).toBeGreaterThan(0);  // the saved property is shown, not cleared
    expect(screen.queryByText("connected")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Reconnect Google Search Console/ }));
    await waitFor(() => expect(calls).toContain("GET /api/gsc/auth-url"));
    await waitFor(() => expect(open).toHaveBeenCalled());
    expect(calls).not.toContain("POST /api/gsc/disconnect");  // reconnecting never resets the integration
    expect(calls.some((c) => c.startsWith("DELETE"))).toBe(false);
  });

  it("warns about a 7-day authorisation and a borrowed Google Analytics grant while connected", async () => {
    server({
      "GET /api/gsc/status": () => json({ ...base, state: "connected", connected: true, via: "google_analytics", revoked_at: null, revoked_reason: null, grant_expires_at: 1797574620, time_limited: true }),
      "GET /api/gsc/properties": () => json([{ property: "sc-domain:demo.test", permission: "siteOwner" }]),
    });
    wrap(<SearchConsole />);
    expect(await screen.findByText("connected")).toBeTruthy();
    expect(screen.getByText(/Using the Google Analytics connection/)).toBeTruthy();
    expect(screen.getByText(/limits this authorisation to 7 days/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Reconnect" })).toBeTruthy();
    expect(await screen.findByRole("option", { name: /sc-domain:demo.test \(siteOwner\)/ })).toBeTruthy();
  });
});
