import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ComparisonTable, groupComparison, pageKey } from "../components/keywordInsights";

const row = (competitor: string, page: string, keyword: string, position: number, o: any = {}) => ({
  competitor, page, keyword, position, topic: page, intent: "commercial", coverage: { words: null, headings: null }, our_page: null, our_words: null,
  content_gap: "No clear content gap found.", action: "Monitor without changes", ...o });

const VERVE = [
  row("vervemarketinggroup.com", "https://vervemarketinggroup.com/web-design-services/", "website redesign chicago", 4,
    { coverage: { words: 900, headings: 6 }, action: "Add relevant headings", content_gap: "Topics on their page that yours does not mention: Responsive design" }),
  row("vervemarketinggroup.com", "https://vervemarketinggroup.com/seo-agency-services/", "seo marketing agency chicago", 2,
    { coverage: { words: 1500, headings: 9 }, action: "Expand existing content", content_gap: "Their page is longer (1500 vs 600 words)." }),
];

describe("Competitor pages grouped by business", () => {
  it("shows one competitor once with its two service pages and each page's own analysis", () => {
    render(<ComparisonTable rows={VERVE} />);
    const groups = screen.getAllByTestId(/^competitor-group-/);
    expect(groups).toHaveLength(1);
    const g = within(groups[0]);
    expect(g.getByText("vervemarketinggroup.com")).toBeTruthy();
    expect(g.getByText(/2 service pages/)).toBeTruthy();
    expect(g.getAllByTestId("competitor-page-row")).toHaveLength(2);
    expect(g.getByText("1,500 words, 9 headings")).toBeTruthy();
    expect(g.getByText("900 words, 6 headings")).toBeTruthy();
    expect(g.getByText("Expand existing content")).toBeTruthy();
    expect(g.getByText("Add relevant headings")).toBeTruthy();
    expect(screen.getAllByText("vervemarketinggroup.com")).toHaveLength(1);  // the business name is not repeated per page
  });

  it("shows a competitor found through several searches once, and the same page once with each search", () => {
    const rows = [row("zolqix.com", "https://zolqix.com/services/facebook-ads/", "facebook ads chicago", 3),
      row("zolqix.com", "https://www.zolqix.com/services/facebook-ads", "instagram ads chicago", 6),
      row("zolqix.com", "https://zolqix.com/services/google-ads/", "google ads chicago", 5)];
    const [g, ...rest] = groupComparison(rows);
    expect(rest).toHaveLength(0);
    expect(g.page_count).toBe(2);
    expect(g.search_count).toBe(3);
    expect(g.pages[0].searches.map((s: any) => s.keyword)).toEqual(["facebook ads chicago", "instagram ads chicago"]);
    render(<ComparisonTable rows={rows} />);
    expect(screen.getByText(/seen in 3 searches/)).toBeTruthy();
  });

  it("keeps different competitors with similar names apart", () => {
    const groups = groupComparison([...VERVE, row("verve-marketing.com", "https://verve-marketing.com/seo/", "seo chicago", 5),
      row("vervemarketinggroup.co.uk", "https://vervemarketinggroup.co.uk/seo/", "seo chicago", 7)]);
    expect(groups.map((g) => g.competitor).sort()).toEqual(["verve-marketing.com", "vervemarketinggroup.co.uk", "vervemarketinggroup.com"]);
  });

  it("drops no page analysis and uses the server's grouping when the report has it", () => {
    const groups = groupComparison(VERVE);
    expect(groups[0].pages.reduce((n: number, p: any) => n + p.searches.length, 0)).toBe(VERVE.length);
    expect(pageKey("https://WWW.Rival.com/seo/")).toBe(pageKey("https://rival.com/seo"));
    expect(pageKey("https://rival.com/seo/")).not.toBe(pageKey("https://rival.com/web-design/"));
    const server = [{ competitor: "server-grouped.com", page_count: 1, search_count: 1, best_position: 1,
      pages: [{ page: "https://server-grouped.com/x/", topic: "X", coverage: { words: null, headings: null }, searches: [{ keyword: "x", position: 1, action: "Monitor without changes", content_gap: "-" }] }] }];
    render(<ComparisonTable rows={VERVE} groups={server} />);
    expect(screen.getByTestId("competitor-group-server-grouped.com")).toBeTruthy();
    expect(screen.queryByTestId("competitor-group-vervemarketinggroup.com")).toBeNull();
  });
});
