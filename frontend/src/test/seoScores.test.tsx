import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SeoScores } from "../components/seoScores";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const sc = (key: string, label: string, score: number | null, over: object = {}) => ({ key, label, score, explanation: `${label} explained`, coverage: score === null ? null : 85,
  confidence: score === null ? "none" : "medium", issues: [], improvements: [], not_available_reason: score === null ? `${label}: no data` : null, ...over });
const data = {
  note: "Separate measurements: a technically healthy site is not automatically SEO-optimised.",
  scores: {
    technical: sc("technical", "Technical SEO Health", 87.2, { issues: [{ check: "description_missing", title: "Missing meta description", failed: 6, applicable: 6, points: 2 }] }),
    on_page: sc("on_page", "On-Page SEO Quality", 53.3, { confidence: "low", improvements: ["Has a meta description: fix 6 of 6 page(s)"] }),
    content: sc("content", "Content Quality", 38.3),
    visibility: sc("visibility", "Search Visibility", null, { not_available_reason: "Search Console is not set up for this project." }),
    keywords: sc("keywords", "Keyword & Intent Coverage", 85.9, { confidence: "low" }),
    overall: sc("overall", "Overall SEO Readiness", null, { not_available_reason: "Not enough search evidence." }),
  },
  diagnosis: [{ question: "why_score", label: "Why is the Site Health score what it is?", points: ["“Missing meta description” affects 6 of 6 page(s) but deducts only 2.0 point(s)"], basis: "crawl #10", verified: true }],
};

function setup(extra?: (url: string) => Response | undefined) {
  const calls: { url: string; method?: string }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => { calls.push({ url: String(url), method: init?.method }); return extra?.(String(url)) ?? json(data); }));
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><SeoScores siteId={3} /></QueryClientProvider>);
  return calls;
}

describe("SEO scores", () => {
  it("shows six separate scores, Not available with the reason instead of 0, coverage and confidence", async () => {
    setup();
    const t = await screen.findByTestId("seo-scores");
    expect(within(screen.getByTestId("score-technical")).getByText("87.2")).toBeInTheDocument();
    const vis = screen.getByTestId("score-visibility");
    expect(within(vis).getAllByText("Not available").length).toBe(2);  // score and coverage
    expect(vis.textContent).toContain("Search Console is not set up");
    expect(vis.textContent).not.toMatch(/\b0(\.0)?\b/);
    expect(within(screen.getByTestId("score-on_page")).getByText("low")).toBeInTheDocument();
    expect(t.textContent).toContain("85%");
    expect(screen.getByText(/Overall SEO readiness: Not enough search evidence/)).toBeInTheDocument();
    expect(screen.getByTestId("diagnosis").textContent).toContain("deducts only 2.0 point(s)");
  });

  it("asks the AI only on request and marks interpretations", async () => {
    const calls = setup((url) => url.includes("ai-diagnosis") ? json({ answers: [{ question: "fix_first", label: "What should be fixed first?", answer: "Add meta descriptions.", verified: false }],
      provider: "openai", model: "gpt-test", prompt_version: "seo_diagnosis/v1", note: "Nothing is saved." }) : undefined);
    await screen.findByTestId("seo-scores");
    expect(calls.some((c) => c.url.includes("ai-diagnosis"))).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Explain with AI" }));
    const ai = await screen.findByTestId("ai-diagnosis");
    expect(ai.textContent).toContain("seo_diagnosis/v1");
    expect(within(ai).getByText("interpretation")).toBeInTheDocument();
  });
});
