import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 7, name: "Demo", url: "https://demo.test", domain: "demo.test" }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
import Changes from "../pages/Changes";
import Comparison from "../pages/Comparison";
import Plugins from "../pages/Plugins";
import Recommendations from "../pages/Recommendations";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
function mount(ui: JSX.Element) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>);
}
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });

describe("QRM pages", () => {
  it("Recommendations lists items and lets the user mark one applied", async () => {
    const rec = { id: 5, url: "https://demo.test/a", title: "Title tag is missing", severity: "high", category: "content", priority: 71, impact: "high", difficulty: "easy", status: "pending",
      problem: "Title missing", why: "Titles matter", fix: "Add a title", ai_suggestion: null, ai_provider: null, notes: "", detected_fixed: true, verification: "" };
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "PATCH") return json({ ...rec, status: "applied", verification: "awaiting_recrawl" });
      return json({ total: 1, page: 1, per_page: 25, items: [rec], by_status: { pending: 1, in_progress: 0, applied: 0, verified: 0, rejected: 0 }, open_by_severity: {}, categories: [], estimate_note: "Impact and difficulty are heuristic estimates." });
    });
    vi.stubGlobal("fetch", fetchMock);
    mount(<Recommendations />);
    expect(await screen.findByText("Title tag is missing")).toBeInTheDocument();
    expect(screen.getByText("issue no longer detected")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Title tag is missing"));
    expect(await screen.findByText(/detected change/i)).toBeInTheDocument();
    expect(screen.getByText(/set automatically by a later crawl/i)).toBeInTheDocument();
    fireEvent.change(screen.getByDisplayValue("Pending"), { target: { value: "applied" } });
    await waitFor(() => expect(fetchMock.mock.calls.some(([u, i]) => u === "/api/recommendations/5" && (i as RequestInit).method === "PATCH")).toBe(true));
  });

  it("Change Monitoring explains when history is insufficient", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => json(url.includes("trend") ? { points: [], windows: [7, 14, 30] } : { available: false, reason: "At least two completed audits are needed to compare." })));
    mount(<Changes />);
    expect(await screen.findByText(/two completed audits/i)).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "14 days" })).toBeInTheDocument();
  });

  it("Comparison needs two websites before it can run", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ sites: [{ id: 1, name: "Mine", url: "u", crawled: true }, { id: 2, name: "Other", url: "u2", crawled: true }], competitors: [] })));
    mount(<Comparison />);
    const btn = await screen.findByRole("button", { name: "Compare" });
    expect(btn).toBeDisabled();
    fireEvent.click(screen.getByLabelText("Mine")); fireEvent.click(screen.getByLabelText("Other"));
    expect(btn).toBeEnabled();
  });

  it("Plugins shows planned integrations as not connectable and never shows secrets", async () => {
    const base = { description: "d", category: "x", docs_url: "", limitations: "Read-only.", can_import: false, can_notify: false, last_tested_at: null, last_error: null, last_import: null };
    vi.stubGlobal("fetch", vi.fn(async () => json({ notice: "Credentials are encrypted.", plugins: [
      { ...base, id: "wordpress", name: "WordPress", plugin_status: "available", status: "connected", fields: [{ name: "app_password", label: "Application password", secret: true, required: true, placeholder: "", has_value: true, value: null }] },
      { ...base, id: "google_analytics_4", name: "Google Analytics 4", plugin_status: "planned", status: "planned", fields: [] }] })));
    mount(<Plugins />);
    expect(await screen.findByText("WordPress")).toBeInTheDocument();
    expect(screen.getAllByText("planned").length).toBeGreaterThan(0);
    expect(screen.queryAllByRole("button", { name: "Connect" })).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    expect((screen.getByPlaceholderText("••••••••") as HTMLInputElement).type).toBe("password");
  });
});
