import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

const site = { id: 7, name: "Demo", url: "https://demo.test/", domain: "demo.test", last_crawl: null, active_crawl: null };
vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site, crawlId: 3, sites: [site], loading: false, setSiteId: () => {}, refresh: () => {} }),
  useAuth: () => ({ user: { email: "owner@demo.test", is_admin: true }, loading: false, logout: vi.fn(), login: vi.fn(), register: vi.fn() }),
}));
vi.mock("recharts", async (orig) => ({ ...(await orig<typeof import("recharts")>()), ResponsiveContainer: ({ children }: { children: JSX.Element }) => <div>{children}</div> }));
import Layout, { breadcrumbsFor, NAV } from "../components/Layout";
import { Delta, Drawer, MetricCard, PriorityIndicator, ToastProvider, useToast } from "../components/ui";
import Dashboard from "../pages/Dashboard";
import Recommendations from "../pages/Recommendations";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const wrap = (ui: JSX.Element, path = "/") => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter></QueryClientProvider>);
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });

describe("Navigation", () => {
  it("groups existing modules, marks the active page and gives breadcrumbs", () => {
    expect(NAV.map((g) => g.section)).toEqual(["Overview", "Research", "SEO Audit", "Backlinks", "Optimization", "Monitoring", "Integrations", "Settings"]);
    expect(breadcrumbsFor("/backlinks/opportunities")).toEqual([{ label: "Backlinks" }, { label: "Link Opportunities", to: "/backlinks/opportunities" }]);
    expect(breadcrumbsFor("/pagespeed")).toEqual([{ label: "SEO Audit" }, { label: "PageSpeed", to: "/pagespeed" }]);
    expect(breadcrumbsFor("/settings", "#account").slice(-1)[0]?.label).toBe("Account Settings");
    expect(breadcrumbsFor("/settings").slice(-1)[0]?.label).toBe("General Settings");
    expect(breadcrumbsFor("/audit/issues/title_missing").map((c) => c.label)).toEqual(["SEO Audit", "Site Audit", "Issue detail"]);
    vi.stubGlobal("fetch", vi.fn(async () => json({ unread: 0, items: [] })));
    wrap(<Layout><p>content</p></Layout>, "/pagespeed");
    const nav = screen.getByRole("navigation", { name: "Main" });
    expect(within(nav).getByRole("link", { name: /PageSpeed/ })).toHaveAttribute("aria-current", "page");
    expect(within(nav).getByRole("link", { name: /Dashboard/ })).not.toHaveAttribute("aria-current");
  });

  it("collapses to icons with tooltips and remembers the choice", () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ unread: 0, items: [] })));
    const { unmount } = wrap(<Layout><p>content</p></Layout>);
    fireEvent.click(screen.getByRole("button", { name: "Collapse sidebar" }));
    expect(localStorage.getItem("seotk.sidebar.collapsed")).toBe("1");
    const link = within(screen.getByRole("navigation", { name: "Main" })).getByRole("link", { name: "SERP Analysis" });
    fireEvent.mouseEnter(link);
    expect(screen.getByRole("tooltip")).toHaveTextContent("SERP Analysis");
    unmount();
    wrap(<Layout><p>content</p></Layout>);
    expect(screen.getByRole("button", { name: "Expand sidebar" })).toBeInTheDocument();
  });

  it("opens the mobile menu and the account menu", () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ unread: 3, items: [] })));
    wrap(<Layout><p>content</p></Layout>);
    fireEvent.click(screen.getByRole("button", { name: "Open menu" }));
    expect(screen.getByRole("button", { name: "Close menu" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Account menu" }));
    expect(screen.getByRole("menuitem", { name: /Sign out/ })).toBeInTheDocument();
    expect(screen.getByText("owner@demo.test")).toBeInTheDocument();
  });
});

describe("Metric components", () => {
  it("never turns missing data into zero", () => {
    render(<MetricCard label="Clicks" value={null} />);
    expect(screen.getByText("Not available")).toBeInTheDocument();
    render(<Delta now={120} before={undefined} />);
    expect(screen.getByText("No previous-period data")).toBeInTheDocument();
  });

  it("colours a change by whether it is an improvement", () => {
    const { container } = render(<><Delta now={4.2} before={6.0} goodWhen="down" format="absolute" /><Delta now={80} before={100} /></>);
    const [pos, clicks] = Array.from(container.querySelectorAll("span.inline-flex"));
    expect(pos).toHaveTextContent("-1.8"); expect(pos).toHaveTextContent("(improvement)");
    expect(clicks).toHaveTextContent("-20.0%"); expect(clicks).toHaveTextContent("(decline)");
  });

  it("shows priority with a text label, not colour alone", () => {
    render(<PriorityIndicator priority="critical" />);
    expect(screen.getByText("Critical")).toBeInTheDocument();
  });

  it("drawer is a dialog that closes on Escape; toasts announce results", async () => {
    const onClose = vi.fn();
    render(<Drawer open onClose={onClose} title="Details"><p>body</p></Drawer>);
    expect(screen.getByRole("dialog", { name: "Details" })).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalled();
    function Fire() { const t = useToast(); return <button onClick={() => t("Copied")}>go</button>; }
    render(<ToastProvider><Fire /></ToastProvider>);
    act(() => { fireEvent.click(screen.getByText("go")); });
    expect(await screen.findByRole("status")).toHaveTextContent("Copied");
  });
});

const dash = { sites: [site], alerts: [], jobs: [] };
const qrm = { health_score: 72, sites: 1, monitored_pages: 10, issues_by_severity: {}, competitors: 0, trend: [], recent_audits: [], scheduled_audits: [],
  recommendations: { by_status: { pending: 3, in_progress: 1, applied: 0, verified: 2, rejected: 0 }, top: [] } };
function dashFetch(gsc: (params: URLSearchParams) => unknown) {
  return vi.fn(async (url: string) => {
    const u = new URL(String(url), "http://x");
    if (u.pathname === "/api/dashboard") return json(dash);
    if (u.pathname === "/api/qrm/dashboard") return json(qrm);
    if (u.pathname.endsWith("/gsc/performance")) return json(gsc(u.searchParams));
    if (u.pathname.endsWith("/overview")) return json({ latest: null, history: [] });
    if (u.pathname.endsWith("/recommendations")) return json({ total: 0, items: [], by_status: {}, by_group: {}, open_by_severity: {}, categories: [] });
    if (u.pathname.endsWith("/keyword-research") || u.pathname === "/api/pagespeed/history") return json([]);
    if (u.pathname.endsWith("/competitors")) return json({ competitors: [] });
    if (u.pathname.includes("/ga4")) return json({ enabled: false, connected: false, state: "not_connected" });
    return json({});
  });
}

describe("Dashboard", () => {
  it("asks to connect Search Console instead of showing empty metrics", async () => {
    vi.stubGlobal("fetch", dashFetch(() => ({ has_data: false })));
    wrap(<Dashboard />);
    expect(await screen.findByText(/Connect Google Search Console to see your actual search queries/)).toBeInTheDocument();
    expect(await screen.findByText("72")).toBeInTheDocument(); // real health score
  });

  it("compares with the previous period only when that period is inside the stored data", async () => {
    const day = (d: string, clicks: number) => ({ date: d, clicks, impressions: clicks * 10, ctr: 0.1, position: 5 });
    const fetchMock = dashFetch((p) => {
      const start = p.get("start");
      if (start === "2026-01-01") return { has_data: true, dated: true, range: { start: "2026-01-01", end: "2026-01-07", available_start: "2025-12-01", available_end: "2026-01-07" },
        totals: { clicks: 50, impressions: 500, ctr: 0.1, position: 5 }, series: [day("2026-01-01", 5), day("2026-01-02", 6)], queries: [] };
      if (start === "2025-12-25") return { has_data: true, dated: true, range: { start: "2025-12-25", end: "2025-12-31" }, totals: { clicks: 40, impressions: 400, ctr: 0.1, position: 6 }, series: [], queries: [] };
      return { has_data: true, dated: true, range: { start: "2025-12-11", end: "2026-01-07", available_start: "2025-12-01", available_end: "2026-01-07" },
        totals: { clicks: 200, impressions: 2000, ctr: 0.1, position: 5 }, series: [day("2026-01-06", 7), day("2026-01-07", 8)], queries: [{ key: "seo agency", clicks: 9, impressions: 90, ctr: 0.1, position: 3.2 }] };
    });
    vi.stubGlobal("fetch", fetchMock);
    wrap(<Dashboard />);
    expect(await screen.findByText("seo agency")).toBeInTheDocument();
    // 28 days: the previous 28 days start before 2025-12-01, so no comparison is claimed
    expect(screen.getAllByText("No previous-period data").length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("radio", { name: "7 days" }));
    expect((await screen.findAllByText("+25.0%")).length).toBe(2); // clicks 50 vs 40 and impressions 500 vs 400
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes("start=2025-12-25") && String(u).includes("end=2025-12-31"))).toBe(true);
  });
});

describe("Recommendations workspace", () => {
  it("sends every filter and the sort to the server", async () => {
    const calls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      calls.push(String(url));
      return json({ total: 0, page: 1, per_page: 25, items: [], by_status: { pending: 2, in_progress: 0, applied: 1, verified: 4, rejected: 0 }, by_group: { confirmed: 0, potential: 0, ai: 0, applied: 0 },
        open_by_severity: { critical: 1, high: 2 }, categories: ["content", "technical"], estimate_note: "Estimates." });
    }));
    wrap(<Recommendations />);
    expect(await screen.findByText("Verified improvements")).toBeInTheDocument();
    expect(screen.getByText("7")).toBeInTheDocument(); // total of all statuses
    fireEvent.change(screen.getByLabelText("Priority"), { target: { value: "high" } });
    fireEvent.change(screen.getByLabelText("Category"), { target: { value: "content" } });
    fireEvent.change(screen.getByLabelText("Source"), { target: { value: "serp" } });
    fireEvent.change(screen.getByLabelText("Sort"), { target: { value: "updated" } });
    await waitFor(() => expect(calls.some((u) => u.includes("severity=high") && u.includes("category=content") && u.includes("source=serp") && u.includes("sort=updated"))).toBe(true));
    expect(screen.getByText("No recommendations match these filters")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Clear filters/ }));
    await waitFor(() => expect(calls[calls.length - 1]).not.toContain("severity=high"));
  });
});
