import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { IssueExplorer } from "../components/issueExplorer";
import { ScoreCalculation } from "../components/auditScore";
import { computeBreakdown, healthOf, plainText, type RuleGroup } from "../lib/scoring";

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });
const g = (o: Partial<RuleGroup>): RuleGroup => ({ id: "x", title: "X", severity: "low", category: "content", scope: "page", description: "d", fix: "f", count: 1, ...o });

// page 1: critical A (75) · page 2: critical A + low B (74) · page 3: clean (100) · page 4: not scored, has high C · site: low D
const groups = [g({ id: "a", title: "Broken links", severity: "critical", category: "links", count: 2 }), g({ id: "b", count: 1 }),
  g({ id: "c", severity: "high", category: "availability", count: 1 }), g({ id: "d", scope: "site", category: "security", count: 1 })];
const pages = [{ id: 1, score: 75 }, { id: 2, score: 74 }, { id: 3, score: 100 }, { id: 4, score: null }];
const byRule = { a: [pages[0], pages[1]], b: [pages[1]], c: [pages[3]] };

describe("computeBreakdown", () => {
  it("rebuilds the stored score and attributes every point", () => {
    const b = computeBreakdown(groups, pages, byRule, 82.5);
    expect(b.scoredPages).toBe(3);
    expect(b.avgPageScore).toBeCloseTo(83, 6);
    expect(b.sitePenalty).toBe(0.5);
    expect(b.computedScore).toBe(82.5);
    expect(b.reconciled).toBe(true);
    const r = Object.fromEntries(b.rules.map((x) => [x.id, x]));
    expect(r.a.points).toBeCloseTo(50 / 3, 6);
    expect(r.b.points).toBeCloseTo(1 / 3, 6);
    expect(r.c.points).toBe(0);
    expect(r.c.countsInScore).toBe(false);
    expect(r.d.points).toBe(0.5);
    expect(b.attributed).toBeCloseTo(100 - 83 + 0.5, 6);
    expect(b.areas.find((x) => x.id === "structure")!.points).toBeCloseTo(50 / 3, 6);
    expect(b.areas.find((x) => x.id === "technical")!.issues).toBe(2); // availability + security
  });

  it("reports a mismatch instead of hiding it", () => {
    expect(computeBreakdown(groups, pages, byRule, 80).reconciled).toBe(false);
  });

  it("uses the app's existing score bands", () => {
    expect(healthOf(85).label).toBe("Good");
    expect(healthOf(74.3).label).toBe("Needs improvement");
    expect(healthOf(40).label).toBe("Poor");
    expect(healthOf(null).label).toBe("Not scored");
  });

  it("explains issues in plain English", () => {
    expect(plainText({ id: "viewport_zoom_disabled" })).toBe("Mobile users cannot zoom in on your website. This can make reading difficult.");
    expect(plainText({ id: "orphan_page" })).toMatch(/no internal links pointing to them/);
    expect(plainText({ id: "http_4xx" })).toBe("Some links lead to pages that cannot be found or accessed.");
    expect(plainText({ id: "unknown_rule", description: "Backend text" })).toBe("Backend text");
  });
});

function mount(ui: JSX.Element) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>);
}

describe("ScoreCalculation", () => {
  it("shows the formula with the real numbers and confirms they match", () => {
    const b = computeBreakdown(groups, pages, byRule, 82.5);
    mount(<ScoreCalculation crawl={{ score: 82.5 }} breakdown={b} state={{ isLoading: false, error: null }} />);
    expect(screen.getByText("matches the stored score")).toBeInTheDocument();
    expect(screen.getByText(/83 − 0.5 =/)).toBeInTheDocument();
    const row = screen.getByText("Broken links").closest("tr")!;
    expect(within(row).getByText("−16.7")).toBeInTheDocument();
  });
});

describe("IssueExplorer", () => {
  it("keeps findings that need verification apart from confirmed problems", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => String(url).includes("/rules")
      ? json([{ id: "a" }, { id: "title_missing", title: "Missing title tag", category: "content", severity: "high" }])
      : json({ total: 1, items: [{ page_id: 9, url: "https://demo.test/page/", details: { status: 404 } }] })));
    const all = [...groups, g({ id: "link_unverified", title: "Links that need verification", category: "links", count: 4 })];
    const b = computeBreakdown(all, pages, { ...byRule, link_unverified: [pages[0]] }, 81.8);
    mount(<IssueExplorer crawlId={3} groups={all} breakdown={b} base="https://demo.test/" area="" onArea={() => {}} />);
    expect(screen.queryByText("Links that need verification")).toBeNull();
    fireEvent.click(screen.getByRole("tab", { name: /Needs verification/ }));
    expect(screen.getByText("Links that need verification")).toBeInTheDocument();
    expect(screen.getByText(/may work; confirm them in a browser/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: /Critical/ }));
    fireEvent.click(screen.getByRole("button", { name: /Broken links/ }));
    expect(await screen.findByRole("link", { name: "/page/" })).toHaveAttribute("href", "/pages/3/9");
    expect(screen.getByText(/25 points on each of 2 scored pages/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: /No issues found/ }));
    expect(await screen.findByText("Missing title tag")).toBeInTheDocument();
  });
});
