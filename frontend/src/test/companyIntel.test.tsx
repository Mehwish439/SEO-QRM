import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { CompanyIntel, Opportunities, type Company } from "../components/companyIntel";

const base: Company = {
  id: 1, name: "Windy Digital", domain: "windydigital.com", url: "https://windydigital.com/", category: "direct", category_label: "Direct competitor",
  geo_confidence: "high", verification: "verified on its own website", checked_at: "2026-12-21T10:00:00",
  source: { kind: "crawl", pages_analyzed: 42, partial: false },
  services: [{ name: "PPC Management", url: "https://windydigital.com/services/ppc", confidence: "high" }],
  products: [], industries: [{ name: "Healthcare", url: "https://windydigital.com/industries/healthcare", confidence: "high" }],
  markets: [{ name: "Chicago, IL", source: "address on its website", confidence: "high" }], landing_pages: [], content_topics: [{ topic: "10 PPC tips", url: "https://windydigital.com/blog/ppc" }],
  keyword_evidence: [{ keyword: "ppc company chicago", position: 2, url: "https://windydigital.com/services/ppc", your_position: null, observed_at: "2026-12-21", provider: "searxng" }],
  comparison: { shared: [{ service: "PPC Management", yours: "PPC Services", their_page: { url: "https://windydigital.com/services/ppc", words: 1800 }, your_page: { url: "https://ours.test/ppc", words: 300 },
    differences: ["Their page has 1800 words; yours has 300."], confidence: "high" }],
    they_offer_you_dont: [{ name: "Video Production", url: "https://windydigital.com/video", confidence: "low" }], you_offer_they_dont: [], content_gaps: [] },
  completeness: { complete: true, missing: [], note: "Traffic and backlinks are never estimated." },
};

describe("Company intelligence", () => {
  it("separates direct and indirect companies and shows the evidence-based comparison", () => {
    render(<CompanyIntel companies={[base, { ...base, id: 2, name: "Nation SEO", domain: "nationseo.com", category: "indirect", category_label: "Indirect competitor", geo_confidence: "low" }]} />);
    expect(screen.getByRole("region", { name: "Direct competitors" }).textContent).toContain("Windy Digital");
    expect(screen.getByRole("region", { name: "Indirect competitors" }).textContent).toContain("Nation SEO");
    expect(screen.getAllByText(/42 crawled pages analysed/).length).toBe(2);
    expect(screen.getAllByText(/“ppc company chicago”: #2 · you not in sample/).length).toBe(2);
    fireEvent.click(screen.getAllByText(/Compared with you: 1 shared, 1 only they offer/)[0]);
    const cmp = screen.getAllByTestId("company-comparison")[0].textContent!;
    expect(cmp).toContain("Their page has 1800 words; yours has 300.");
    expect(cmp).toContain("Video Production");
    expect(screen.queryByText(/traffic:/i)).toBeNull();
  });

  it("never lists directories when there are no companies, and ranks opportunities with evidence", () => {
    const { unmount } = render(<CompanyIntel companies={[]} />);
    expect(screen.getByText(/directories and platforms are never listed here/)).toBeTruthy();
    unmount();
    render(<Opportunities items={[{ type: "new_offering", title: "Video Production", competitors: ["Windy Digital", "Nation SEO"], evidence: ["https://windydigital.com/video"],
      confidence: "high", priority: "high", priority_reason: "2 competitor(s)", note: "Create a page only if you offer it." }]} />);
    const t = screen.getByTestId("opportunities").textContent!;
    expect(t).toContain("high priority");
    expect(t).toContain("https://windydigital.com/video");
    expect(t).toContain("only if you offer it");
  });
});
