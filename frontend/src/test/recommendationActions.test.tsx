import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { BeforeAfter, diffWords } from "../components/diff";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 7, name: "Demo", url: "https://demo.test", domain: "demo.test" }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
import Recommendations from "../pages/Recommendations";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
function mount(ui: JSX.Element) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>);
}
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });

describe("diffWords", () => {
  it("marks exactly the words that differ", () => {
    const d = diffWords("Cheap shoes for sale", "Running shoes for sale online");
    expect(d.before.filter((p) => p.kind === "removed").map((p) => p.text.trim())).toEqual(["Cheap"]);
    expect(d.after.filter((p) => p.kind === "added").map((p) => p.text.trim()).join(" ")).toBe("Running online");
    expect(diffWords("same", "same").after).toEqual([{ text: "same", kind: "same" }]);
  });

  it("renders a current | suggested table and says when no suggestion exists", () => {
    const { container } = render(<BeforeAfter rows={[{ current: "Old title here", suggested: "New title here" }, { location: "link", current: "https://a.test/x (404)", suggested: null }]}
      missingSuggestion="Choose a replacement page" />);
    expect(container.querySelector("del")).toHaveTextContent("Old");
    expect(container.querySelector("ins")).toHaveTextContent("New");
    expect(screen.getByText("Choose a replacement page")).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Current" })).toBeInTheDocument();
  });
});

const action = (o: any = {}) => ({ element: "title", location: "Title tag", current: "Shoes | Shop", suggested: null, pairs: [], note: "", drafting: "ai",
  finding_type: "confirmed", expected_benefit: "Search results show an accurate snippet. This is an expected effect, not a guaranteed ranking or traffic change.",
  change: null, can_publish_automatically: false, publish_note: "No connected integration can write to the website.", ...o });
const rec = (o: any = {}) => ({ id: 5, rule_id: "title_too_short", source: "audit", url: "https://demo.test/shoes", title: "Title too short", severity: "low", category: "content",
  priority: 30, impact: "low", difficulty: "easy", status: "pending", problem: "Title too short (length: 12)", why: "Short titles describe the page poorly.",
  fix: "Write a 30-60 character title.", ai_suggestion: null, ai_provider: null, notes: "", detected_fixed: false, verification: "", action: action(), ...o });
const list = (items: any[]) => ({ total: items.length, page: 1, per_page: 25, items, by_status: { pending: 1, in_progress: 0, applied: 0, verified: 0, rejected: 0 },
  by_group: { confirmed: 1, potential: 2, ai: 0, applied: 0 }, open_by_severity: {}, categories: [], estimate_note: "Estimates." });

describe("Actionable recommendations", () => {
  it("shows problem, location, why, change, current vs suggested and benefit; drafting creates a suggested change only", async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    const drafted = rec({ status: "in_progress", action: action({ change: { id: 41, status: "suggested", source: "ai", ai_provider: "groq:x", element: "title",
      original_value: "Shoes | Shop", proposed_value: "Running Shoes for Trail and Road | Shop", high_impact: false, applied_at: null } }) });
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url: String(url), init });
      if (String(url).includes("/draft-change")) return json({ change: { id: 41 }, recommendation: drafted });
      if (String(url).includes("/changes/41/status")) return json({ id: 41, status: "approved" });
      if (init?.method === "PATCH") return json(drafted);
      return json(list([rec()]));
    }));
    mount(<Recommendations />);
    // AI recommendations are the default tab; crawler findings (not AI) are a separate tab
    expect(await screen.findByRole("tab", { name: /AI recommendations/ })).toHaveAttribute("aria-selected", "true");
    expect(calls.some((c) => c.url.includes("group=ai_generated"))).toBe(true);
    fireEvent.click(screen.getByRole("tab", { name: /Crawler findings \(not AI\)/ }));
    await waitFor(() => expect(calls.some((c) => c.url.includes("group=confirmed"))).toBe(true));
    fireEvent.click(await screen.findByText("Title too short"));
    const dlg = await screen.findByRole("dialog");
    const d = within(dlg);
    for (const label of ["Problem", "Location", "Why it matters", "Recommended change", "Current and suggested version", "Expected benefit", "Actions"]) expect(d.getByText(label)).toBeInTheDocument();
    expect(d.getByText("Confirmed issue")).toBeInTheDocument();
    expect(d.getByText("Title tag")).toBeInTheDocument();
    expect(d.getByText(/not a guaranteed ranking/)).toBeInTheDocument();
    expect(d.getByText(/Not drafted yet/)).toBeInTheDocument();
    expect(d.getByRole("button", { name: "Publish to website" })).toBeDisabled();

    fireEvent.click(d.getByRole("button", { name: "Draft the replacement (AI)" }));
    expect(await d.findByText("AI-written, review it")).toBeInTheDocument();
    expect(d.getByText(/Suggested only: nothing has been changed on your website/)).toBeInTheDocument();
    expect(dlg.querySelector("ins")).toHaveTextContent("Running");

    fireEvent.click(d.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(calls.some((c) => c.url.includes("/changes/41/status") && JSON.parse(String(c.init?.body)).to === "approved")).toBe(true));
    expect(calls.some((c) => c.url.includes("/changes/") && c.url.includes("/status") && JSON.parse(String(c.init?.body)).to === "applied")).toBe(false); // approving never claims it was published
  });

  it("separates potential issues and explains that they are not proven", async () => {
    const calls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => { calls.push(String(url)); return json(list([rec({ rule_id: "link_unverified", title: "Links that need verification", action: action({ finding_type: "potential", element: null, drafting: null, location: "Links on this page" }) })])); }));
    mount(<Recommendations />);
    fireEvent.click(await screen.findByRole("tab", { name: /Potential issues/ }));
    expect(await screen.findByText(/Not proven problems/)).toBeInTheDocument();
    await waitFor(() => expect(calls.some((u) => u.includes("group=potential"))).toBe(true));
  });
});
