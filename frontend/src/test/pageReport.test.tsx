import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanAiText, Markdown } from "../components/markdown";
import { AiText } from "../components/ui";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 7, name: "Demo", url: "https://demo.test/", domain: "demo.test" }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
import PageReport from "../pages/PageReport";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe("Markdown (AI output)", () => {
  it("renders headings, lists, bold and tables instead of raw markdown", () => {
    const { container } = render(<Markdown text={"## Plan\n\n**Do this** first:\n- one\n- two\n\n| Page | Change |\n|---|---|\n| /ppc/ | Add FAQ |"} />);
    expect(screen.getByRole("heading", { name: "Plan" })).toBeInTheDocument();
    expect(screen.getByText("Do this").tagName).toBe("STRONG");
    expect(container.querySelectorAll("li")).toHaveLength(2);
    const table = container.querySelector("table")!;
    expect(within(table).getByText("Add FAQ")).toBeInTheDocument();
    expect(container.textContent).not.toContain("|---|");
    expect(container.textContent).not.toContain("**");
  });

  it("never executes HTML and removes escapes and stray tags", () => {
    const { container } = render(<Markdown text={'Hello<script>alert(1)</script> <img src=x onerror="x()"> \\*not bold\\* line<br>two [bad](javascript:alert(1)) &amp; done'} />);
    expect(container.querySelector("script, img")).toBeNull();
    expect(container.querySelector("a")).toBeNull();  // only http(s) links become links
    expect(container.textContent).toContain("*not bold*");
    expect(container.textContent).toContain("& done");
    expect(cleanAiText("a<br/>b")).toBe("a\nb");
  });

  it("keeps fenced code verbatim and survives malformed input", () => {
    const { container } = render(<Markdown text={"```\n<script type=\"application/ld+json\">{}</script>\n```\n| broken | table\n**unclosed"} />);
    expect(container.querySelector("pre")!.textContent).toContain('<script type="application/ld+json">');
    expect(container.textContent).toContain("**unclosed");
  });

  it("AiText uses the renderer", () => {
    render(<AiText text={"# Title\n\n- item"} />);
    expect(screen.getByRole("heading", { name: "Title" })).toBeInTheDocument();
  });
});

const report = {
  available: true, url: "https://demo.test/ppc/", live_error: null, data_notes: ["Google Analytics 4 is not connected: engagement and conversions are not available."],
  page: { source: "crawl", title: "PPC | Demo", meta_description: null, h1: "PPC Management", intro: "We run ads.", intro_source: "crawl text", word_count: 900,
    headings: [{ level: 2, text: "Our Process" }, { level: 2, text: "FAQ" }], template_headings_hidden: 2, ctas: [{ text: "Get a quote", destination: "https://demo.test/contact/" }],
    internal_links_in_count: 2, internal_links_out_count: 5, images: [{ src: "https://demo.test/team.jpg", alt: "", template: false }], images_missing_alt: 1, schema_types: ["Organization"] },
  search_console: { available: true, start: "2026-11-08", end: "2026-12-05", query_count: 1, note: "Impressions are not search volume.",
    page_totals: { clicks: 2, impressions: 80, ctr: 2.5, position: 12, note: "n" },
    queries: [{ query: "ppc management chicago", clicks: 2, impressions: 80, ctr: 2.5, position: 12, intent: "commercial", cannibalised: true,
      also_shown: [{ page: "https://demo.test/seo/", impressions: 10, position: 60 }] }],
    keywords: { exact: [{ keyword: "ppc chicago il", impressions_this_page: 0, clicks_this_page: 0, position_this_page: null, impressions_all_pages: 0, ranking_pages: null }],
      cluster_impressions_this_page: 0, cluster_impressions_all_pages: 0, page_impressions_all_queries: 80, note: "Exact vs cluster vs page." } },
  coverage: [{ query: "ppc management chicago", on_page: false, missing_words: ["chicago"], in_headings: false }],
  checks: [{ element: "meta_description", label: "Meta description", status: "missing", current: "Not available", finding: "No meta description.", evidence: "Crawl" }],
  schema_suggestions: [{ type: "Service", why: "Service page.", required: ["name"] }],
  link_opportunities: [{ source_url: "https://demo.test/blog/x/", source_title: "Blog", anchor: "ppc management", destination: "https://demo.test/ppc/", placement: "…compare ppc management providers…", reason: "Query" }],
  changes: [] as unknown[], recommendation: { id: 5, title: "Strengthen", keywords: ["ppc chicago il"] },
};

describe("PageReport", () => {
  it("shows the real page, exact queries, missing data and drafts an element for review", async () => {
    const calls: { url: string; body?: string }[] = [];
    let changes: unknown[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url: String(url), body: init?.body as string | undefined });
      if (String(url).includes("/generate")) {
        changes = [{ id: 31, element: "meta_description", status: "suggested", source: "ai", proposed_value: "PPC management for Chicago firms.", original_value: null, created_at: "2026-12-11T00:00:00" }];
        return json({ changes: [{ id: 31 }] });
      }
      return json({ ...report, changes });
    }));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={["/page-report?url=https%3A%2F%2Fdemo.test%2Fppc%2F&rec=5"]}><PageReport /></MemoryRouter></QueryClientProvider>);
    expect(await screen.findByText("A. Current page analysis")).toBeInTheDocument();
    expect(calls[0].url).toContain("rec_id=5");
    expect(screen.getByText("No meta description.")).toBeInTheDocument();
    expect(screen.getByText("missing: chicago")).toBeInTheDocument();
    expect(screen.getByText("Ranking page not identified (no impressions in this period)")).toBeInTheDocument();
    expect(screen.getByText("…compare ppc management providers…")).toBeInTheDocument();
    expect(screen.getByText(/Google Analytics 4 is not connected/)).toBeInTheDocument();
    expect(screen.getAllByText("Not drafted yet: use “Generate meta description”").length).toBe(1);
    fireEvent.click(screen.getByRole("button", { name: "Generate meta description" }));
    expect(await screen.findByText("PPC management for Chicago firms.")).toBeInTheDocument();
    const gen = calls.find((c) => c.url.includes("/generate"))!;
    expect(JSON.parse(gen.body!)).toMatchObject({ element: "meta_description", url: "https://demo.test/ppc/", rec_id: 5 });
    expect(screen.getByText(/Nothing has been changed on your website/)).toBeInTheDocument();
  });

  it("says when the page could not be analysed", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ available: false, url: "x", message: "This page is not in the latest crawl, and it could not be fetched now. No analysis was made." })));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={["/page-report?url=https%3A%2F%2Fdemo.test%2Fgone%2F"]}><PageReport /></MemoryRouter></QueryClientProvider>);
    expect(await screen.findByText(/No analysis was made/)).toBeInTheDocument();
    expect(screen.queryByText("A. Current page analysis")).toBeNull();
  });
});
