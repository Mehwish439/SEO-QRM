import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuditResults, CrawlerCrossCheck, LighthouseSeoExplanation, SiteSeoOverview } from "../pages/pagespeedSeo";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const wrap = (ui: JSX.Element) => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>);
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const seoAudits = [
  { id: "document-title", title: "Document has a `<title>` element", result: "passed", items: [] },
  { id: "meta-description", title: "Document does not have a meta description", result: "failed", items: [{ item: "<head>" }] },
  { id: "hreflang", title: "Document has a valid `hreflang`", result: "not_applicable", items: [] },
  { id: "structured-data", title: "Structured data is valid", result: "manual", items: [] },
];
const result = { id: 5, url: "https://demo.test/a", strategy: "mobile", source: "psi_api", scores: { seo: 100, performance: 61 },
  category_audits: { seo: seoAudits, accessibility: [{ id: "image-alt", title: "Images have alt", result: "failed", items: [] }] } };

describe("Lighthouse SEO score", () => {
  it("explains a 100/100 score as limited to this URL and its automated checks", () => {
    wrap(<LighthouseSeoExplanation result={result} />);
    const box = screen.getByTestId("lighthouse-seo-explanation");
    expect(box).toHaveTextContent("this one URL");
    expect(box).toHaveTextContent("does not measure rankings, keywords, content quality, backlinks");
    expect(box).toHaveTextContent("2 scored checks, 1 passed and 1 failed; 1 not applicable; 1 to check manually");
    expect(box).toHaveTextContent("not proof that the whole website passes");
  });

  it("is shown for lower scores and never invents a score", () => {
    wrap(<LighthouseSeoExplanation result={{ ...result, scores: { seo: null } }} />);
    expect(screen.getByTestId("lighthouse-seo-explanation")).toHaveTextContent("did not return an SEO score");
  });
});

describe("Individual audits", () => {
  it("lists passed, failed and not applicable checks and filters by result", () => {
    wrap(<AuditResults result={result} />);
    const list = screen.getByRole("list", { name: "seo audits" });
    expect(within(list).getAllByRole("listitem").length).toBeGreaterThanOrEqual(4);
    expect(within(list).getByText("Document has a <title> element")).toBeInTheDocument();
    expect(within(list).getByText("<head>")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: "Not applicable (1)" }));
    expect(within(screen.getByRole("list", { name: "seo audits" })).getByText("Document has a valid hreflang")).toBeInTheDocument();
    expect(screen.queryByText("Document has a <title> element")).not.toBeInTheDocument();
  });

  it("says older results only stored failed checks", () => {
    wrap(<AuditResults result={{ id: 1, scores: { seo: 90 }, category_issues: { seo: [{ id: "link-text", title: "Links lack descriptive text" }] } }} />);
    expect(screen.getByText(/only failed checks are available/)).toBeInTheDocument();
    expect(screen.getByText("Links lack descriptive text")).toBeInTheDocument();
  });
});

describe("Crawler cross-check and website overview", () => {
  it("shows Lighthouse, this URL in the crawl and the site-wide count side by side", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({
      available: true, site: { id: 7, name: "Demo" }, crawl: { id: 3, finished_at: "2026-12-01T10:00:00", pages_crawled: 40, older_than_test: true },
      page: { id: 9, url: "https://demo.test/a" }, page_message: null,
      checks: [{ key: "title", label: "Title tag", lighthouse: { result: "passed", checks: "The page has a non-empty <title>." },
        crawler: { ok: false, value: null, detail: "No <title> found in the crawled HTML." }, agreement: "differs", note: "The two tools saw different HTML.",
        site_wide: { pages_affected: 4, pages_checked: 30 } }],
    })));
    wrap(<CrawlerCrossCheck resultId={5} />);
    expect(await screen.findByText("Title tag")).toBeInTheDocument();
    expect(screen.getByText("4 of 30 HTML pages with an issue")).toBeInTheDocument();
    expect(screen.getByText("Differ")).toBeInTheDocument();
    expect(screen.getByText(/older than this test/)).toBeInTheDocument();
    expect(screen.getByText(/A pass here does not mean other pages pass/)).toBeInTheDocument();
  });

  it("labels each website-wide score and shows Not available instead of 0", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({
      site: { id: 7, name: "Demo", url: "https://demo.test/" }, overall_health: { score: 72.4, sites_scored: 2 },
      technical: { score: 81.2, finished_at: "2026-12-01T10:00:00", html_pages: 30 }, content: { score: null, issues: null, pages_affected: null, pending_recommendations: 0 },
      keywords: { has_data: false }, lighthouse: { tests: [{ id: 5, url: "https://demo.test/a", strategy: "mobile", seo: 100, tested_at: "2026-12-01T10:00:00" }], urls_tested: 1, html_pages: 30 },
      site_wide_checks: [{ key: "title", label: "Title tag", pages_affected: 4, pages_checked: 30 }],
    })));
    wrap(<SiteSeoOverview siteId={7} />);
    expect(await screen.findByText("QRM overall SEO health")).toBeInTheDocument();
    expect(screen.getByText("72.4")).toBeInTheDocument();
    expect(screen.getByText("81.2")).toBeInTheDocument();
    expect(screen.getByText("Lighthouse SEO (per URL)")).toBeInTheDocument();
    expect(screen.getByText("1 URL tested")).toBeInTheDocument();
    expect(screen.getByText(/Connect Google Search Console/)).toBeInTheDocument();
    expect(screen.getAllByText("Not available").length).toBeGreaterThanOrEqual(2); // content + keywords
    expect(screen.queryByText("0 clicks")).not.toBeInTheDocument();
  });
});
