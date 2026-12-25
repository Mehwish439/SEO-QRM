import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TechnicalSeo } from "../components/technicalSeo";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const wrap = (ui: JSX.Element) => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);

function routes(table: Record<string, (body: any, url: URL) => Response>) {
  const calls: { key: string; body: any; url: URL }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://localhost");
    const key = `${(init?.method ?? "GET").toUpperCase()} ${url.pathname.replace(/^\/api/, "")}`;
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ key, body, url });
    const h = table[key];
    return h ? h(body, url) : json({ detail: `unmocked ${key}` }, 404);
  }));
  return calls;
}

const meta = { method_label: "HTML source", method_detail: "Read from the page's HTML.", verify: "View the page source.", confidence: "high",
  confidence_label: "High", confidence_reason: "Read directly from the HTML.", impact: "Search engines may ignore one of the signals." };
const issue = { rule: "noindex_canonical_conflict", title: "Noindex with a canonical to another page", category: "indexability", severity: "medium",
  description: "Conflicting signals.", fix: "Keep one signal.", scored: false, priority: "high", priority_label: "High",
  priority_reasons: ["Stored severity: medium.", "Raised one level: affects an important page."], meta, affected_count: 2, important_affected: 1,
  affected_urls: ["https://a.com/m/", "https://a.com/n/"], status: "new", status_label: "New", status_reason: null,
  first_detected: "2026-12-20T10:00:00", last_detected: "2026-12-20T10:00:00", count_change: null };
const view = (o: any = {}) => ({
  crawl: { id: 7, pages: 80, finished_at: "2026-12-20T10:00:00", limit_reached: false, rendered: false }, previous_crawl: null,
  counts: { issue_types: 1, by_priority: { critical: 0, high: 1, medium: 0, low: 0 }, by_status: { new: 1 }, resolved: 0, by_category: { indexability: 2 } },
  issues: [issue], resolved: [], filtered: { shown: 1, total: 1 }, priority_note: "Priority is computed from the evidence; stored severity is unchanged.",
  limitations: ["JavaScript was not rendered in this crawl.", "No PageSpeed results for this project yet: Core Web Vitals are not available."],
  performance: { available: false, results: [], message: "No PageSpeed results for this project yet. Run a test on the PageSpeed page; nothing is estimated in the meantime." },
  detection_changes: [{ version: "5.6", date: "2026-12-23", change: "Schema checks no longer claim rich-result requirements." }], ...o });

describe("Technical SEO tab (Stage 5)", () => {
  it("lists findings with priority, its reason, status and confidence, and shows unavailable data as unavailable", async () => {
    routes({ "GET /sites/1/technical-seo": () => json(view()) });
    wrap(<TechnicalSeo siteId={1} crawlId={7} base="https://a.com" />);
    const row = await screen.findByTestId("technical-row");
    expect(row.textContent).toContain("Noindex with a canonical");
    expect(row.textContent).toContain("High");
    expect(row.textContent).toContain("Stored severity: medium.");
    expect(row.textContent).toContain("New");
    expect(screen.getByTestId("limitations").textContent).toContain("JavaScript was not rendered");
    expect(screen.getByText(/nothing is estimated/)).toBeTruthy();
    // no previous crawl: "new since last crawl" and "resolved" are Not available, never 0
    expect(screen.getAllByText("Not available").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByTestId("detection-changes").textContent).toContain("rich-result");
  });

  it("opens a finding with its method, every priority reason and per-URL evidence", async () => {
    routes({
      "GET /sites/1/technical-seo": () => json(view()),
      "GET /sites/1/technical-seo/issues/noindex_canonical_conflict": () => json({ total: 1, page: 1, per_page: 25, items: [{
        url: "https://a.com/m/", page_id: 3, status: "new", status_label: "New", first_detected: "2026-12-20T10:00:00",
        importance: { important: true, why: ["Linked from the start page"] }, confidence_note: null,
        evidence: { facts: [{ label: "Meta robots", value: "noindex" }, { label: "Canonical URL", value: null }], items: {}, urls: [] } }] }),
    });
    wrap(<TechnicalSeo siteId={1} crawlId={7} base="https://a.com" />);
    fireEvent.click(await screen.findByTestId("technical-row"));
    const drawer = await screen.findByTestId("technical-drawer");
    expect(screen.getByTestId("priority-reasons").textContent).toContain("Raised one level");
    expect(screen.getByTestId("method").textContent).toContain("View the page source");
    const affected = await screen.findByTestId("affected-row");
    expect(affected.textContent).toContain("Meta robots: noindex");
    expect(affected.textContent).toContain("Canonical URL: Not available");
    expect(affected.textContent).toContain("Important page");
    expect(drawer.textContent).toContain("Not scored");
  });

  it("passes filters to the server", async () => {
    const calls = routes({ "GET /sites/1/technical-seo": () => json(view()) });
    wrap(<TechnicalSeo siteId={1} crawlId={7} />);
    await screen.findByTestId("technical-row");
    fireEvent.change(screen.getByLabelText("Priority"), { target: { value: "high" } });
    await waitFor(() => expect(calls.some((c) => c.url.searchParams.get("priority") === "high")).toBe(true));
    expect(calls.every((c) => c.url.searchParams.get("crawl_id") === "7")).toBe(true);
  });

  it("shows the grounded AI explanation with its provider, and the provider error (no fallback) when AI fails", async () => {
    let fail = true;
    const calls = routes({
      "GET /sites/1/technical-seo": () => json(view()),
      "POST /sites/1/technical-seo/ai-explain": () => fail ? json({ detail: "Groq is down" }, 502) : json({
        summary: "Fix the conflicting signals first.", items: [{ issue: "I1", rule: issue.rule, title: issue.title, priority: "high",
          explanation: "/m/ says noindex but names / as canonical.", why_it_matters: null, steps: ["Remove one signal."], verify: "Re-crawl.",
          evidence: ["E1"], urls: ["https://a.com/m/"] }], cannot_determine: [], dropped: ["1 URL(s) not found in the crawl evidence were removed."],
        numbers_to_verify: ["73%"], note: "AI interpretation of the findings above.",
        ai: { provider: "groq", model: "llama", prompt_version: "technical_seo_explain/v1", usage: { prompt_tokens: 900, completion_tokens: 300 } } }),
    });
    wrap(<TechnicalSeo siteId={1} crawlId={7} base="https://a.com" />);
    await screen.findByTestId("technical-row");
    fireEvent.click(screen.getByText("Explain with AI"));
    expect(await screen.findByText(/Groq is down/)).toBeTruthy();
    expect(screen.queryByTestId("ai-explain")).toBeNull();
    fail = false;
    fireEvent.click(screen.getByText("Explain with AI"));
    const out = await screen.findByTestId("ai-explain");
    expect(out.textContent).toContain("Evidence cited: E1");
    expect(screen.getByTestId("numbers-to-verify").textContent).toContain("73%");
    expect(screen.getByTestId("ai-meta").textContent).toContain("groq:llama");
    expect(calls.find((c) => c.key === "POST /sites/1/technical-seo/ai-explain")?.body).toMatchObject({ crawl_id: 7, rule_id: null });
  });
});
