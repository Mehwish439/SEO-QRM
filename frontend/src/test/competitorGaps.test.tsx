import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CompetitorGaps } from "../components/competitorGaps";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
function mount(ui: JSX.Element) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>);
}
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const page = (url: string, h1: string, headings: string[], words = 1400) => ({ url, title: h1, h1, headings, words, schema: [] });
const report = {
  available: true, site: { id: 7, name: "Acme", url: "https://acme.test/", crawl_id: 1, pages: 80 },
  competitors: [{ id: 1, name: "Rival", domain: "rival.test", crawl_id: 2, pages: 59, limit_reached: false }],
  missing_pages: [{ id: "g1", kind: "missing_page", competitor: { id: 1, name: "Rival", domain: "rival.test" }, competitor_count: 1, also: [],
    their_page: page("https://rival.test/wordpress-malware-removal/", "WordPress Malware Removal", ["How malware gets in", "Cleanup steps"]),
    your_page: null, similarity: 0.08, suggested_url: "https://acme.test/wordpress-malware-removal/", action: "Create a new page", evidence: "e" }],
  missing_sections: [{ id: "g2", kind: "missing_section", competitor: { id: 1, name: "Rival", domain: "rival.test" },
    their_page: page("https://rival.test/website-design/", "Website Design", ["Custom websites", "Maintenance plans"]),
    your_page: page("https://acme.test/web-design/", "Web Design", ["Custom websites"], 600), missing_headings: ["Maintenance plans"],
    similarity: 0.5, word_gap: 800, action: "Add 1 section(s)", evidence: "Rival's page covers 1 sub-topic your page does not mention." }],
  missing_page_types: [], missing_schema: [], missing_questions: [], your_strengths: [],
  counts: { missing_pages: 1, missing_sections: 1, missing_page_types: 0, missing_schema: 0, missing_questions: 0, your_strengths: 0 }, method: "Measured.",
};

describe("CompetitorGaps", () => {
  it("shows what they have, what you have and exactly what to do, then drafts the content as a suggestion", async () => {
    const calls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      calls.push(String(url));
      if (String(url).includes("/draft")) return json({ content: "x", placeholders: ["[PLACEHOLDER: your starting price]"], numbers_to_verify: ["$349"],
        change: { id: 12 }, draft: { title: "WordPress Malware Removal | Acme", meta_description: null, h1: "WordPress Malware Removal", intro: "Acme cleans hacked sites.",
          sections: [{ h2: "Pricing", content: "Plans start at [PLACEHOLDER: your starting price].", insert_after: null }], faq: [], cta: null, internal_links: [] } });
      return json(report);
    }));
    mount(<CompetitorGaps siteId={7} />);
    expect(await screen.findByText("WordPress Malware Removal")).toBeInTheDocument();
    expect(screen.getByText("No page on your website covers this")).toBeInTheDocument();
    expect(screen.getByText("Suggested URL: https://acme.test/wordpress-malware-removal/")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Write this page (AI)" }));
    expect(await screen.findByText(/Saved as suggested change #12 \(not published\)/)).toBeInTheDocument();
    expect(screen.getByText("[PLACEHOLDER: your starting price]").tagName).toBe("MARK");
    expect(screen.getByText(/not on your website: \$349/)).toBeInTheDocument();
    expect(calls.some((u) => u.endsWith("/sites/7/competitors/gaps/g1/draft"))).toBe(true);

    fireEvent.click(screen.getByRole("tab", { name: /Sections missing/ }));
    const sec = screen.getByText("Add these sections to your page:").closest("li")!;
    expect(within(sec).getAllByText("Maintenance plans").length).toBeGreaterThan(0);
  });

  it("says why the report is not available instead of showing empty results", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ available: false, reason: "No competitor has been crawled yet." })));
    mount(<CompetitorGaps siteId={7} />);
    expect(await screen.findByText("No competitor has been crawled yet.")).toBeInTheDocument();
  });
});
