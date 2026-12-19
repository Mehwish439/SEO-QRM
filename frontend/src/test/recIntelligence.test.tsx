import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AiQualityNote, EvidenceSources, QualityPanel, type Analysis } from "../components/recIntelligence";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 7, name: "Demo", url: "https://demo.test/", domain: "demo.test" }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
import Recommendations from "../pages/Recommendations";

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const dims = (over: Record<string, string> = {}) => Object.fromEntries(["evidence_quality", "business_relevance", "seo_relevance", "specificity", "factual_accuracy",
  "actionability", "strategic_value"].map((k) => [k, { result: over[k] ?? "pass", reason: `${k} reason`, label: k.replace("_", " "), method: "deterministic" }]));

const analysis = (o: Partial<Analysis> = {}): Analysis => ({
  page: { type: "default_content", label: "Default CMS content", reason: "A default WordPress post", confidence: "high", role: "Placeholder content.",
    action: "manual_review", action_label: "Manual review", action_reason: "Decide whether this page should exist.", words: 75, inlinks: 1, indexable: true, status: 200 },
  search: { impressions: null, clicks: null, top_queries: [], keywords: [], period: null },
  scope: { level: "page", pages: 1 },
  what: "Thin content", where: "https://demo.test/hello-world/", evidence: ["Page: HTTP 200, indexable, 75 words"], why: "Why", cause: "This is the CMS's sample post.",
  action: "Decide whether this page should exist. Nothing is deleted automatically.", why_this_action: "Expanding a placeholder adds no value.",
  alternatives: ["Expand it into a real article"], benefit: "Removes low-value pages. Not a guarantee.", difficulty: "easy", risks: ["Redirect the URL if it has links"],
  verify: "Re-crawl after the change.", adjusted: "A default post is not a content gap.",
  history: { status: "pending", similar_rejected: 2, rejection_notes: [], similar_done: 0, message: "You rejected this kind of recommendation on 2 other page(s). That is not proof it is wrong here." },
  classification: "manual_review", classification_label: "Manual review required",
  sources: [{ source: "Website crawl", state: "AVAILABLE", detail: "Crawl #10", updated: "2026-12-10" }, { source: "Search Console", state: "UNAVAILABLE", detail: "No property", updated: null },
    { source: "Keyword research", state: "NOT_CHECKED", detail: "No run", updated: null }],
  quality: { dimensions: dims({ business_relevance: "fail", actionability: "partial" }) as any, verdict: "manual_review", verdict_reason: "A default post is not a content gap.",
    confidence: "Medium", note: "Quality is separate from priority." },
  confidence: "Medium", ...o,
});

const rec = (a: Analysis) => ({ id: 9, rule_id: "thin_content", source: "audit", url: "https://demo.test/hello-world/", title: "Thin content", severity: "medium", category: "content",
  priority: 40, impact: "medium", difficulty: "moderate", status: "pending", problem: "Thin content (75 words)", why: "Thin pages rank poorly.", fix: "Add useful content.",
  ai_suggestion: "Location: page\nSuggested version: x", ai_provider: "groq:x", notes: "", detected_fixed: false, verification: "",
  action: { element: null, location: "Main content", current: null, suggested: null, pairs: [], note: "", drafting: null, finding_type: "confirmed", expected_benefit: a.benefit,
    change: null, can_publish_automatically: false, publish_note: "Publish it yourself.", analysis: a } });

describe("Recommendation intelligence panel", () => {
  it("shows classification, page role, reasoning, sources, history and quality in the drawer", async () => {
    const a = analysis({ ai_quality: { checks: {}, problems: ["Generic advice: improve seo"], passed: false, verdict: "revise" } });
    vi.stubGlobal("fetch", vi.fn(async () => json({ total: 1, page: 1, per_page: 25, items: [rec(a)], by_status: { pending: 1 }, by_group: { confirmed: 1, potential: 0, ai: 0, applied: 0 },
      open_by_severity: {}, categories: [], estimate_note: "" })));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={qc}><MemoryRouter><Recommendations /></MemoryRouter></QueryClientProvider>);
    // the card shows the classification, the page type and the analysed action instead of the generic fix
    expect(await screen.findByText("Manual review required")).toBeInTheDocument();
    expect(screen.getByText("Default CMS content")).toBeInTheDocument();
    expect(screen.getByText(/Nothing is deleted automatically/)).toBeInTheDocument();
    fireEvent.click(screen.getByText("Thin content"));
    const d = within(await screen.findByRole("dialog"));
    expect(d.getByText("Manual review required")).toBeInTheDocument();
    expect(d.getAllByText("Medium confidence").length).toBeGreaterThan(0);
    expect(d.getByText("Page action: Manual review")).toBeInTheDocument();
    for (const t of ["Cause", "Recommended action", "Why this action", "Alternatives considered", "Risks", "How to verify"]) expect(d.getByText(t)).toBeInTheDocument();
    expect(d.getByText(/Standard fix for this check: Add useful content/)).toBeInTheDocument();
    expect(d.getByText(/not proof it is wrong here/)).toBeInTheDocument();
    expect(d.getAllByText("Not available").length).toBeGreaterThan(0);
    expect(d.getByText("Not checked")).toBeInTheDocument();
    expect(d.getByText(/Generic advice: improve seo/)).toBeInTheDocument();
  });

  it("renders the seven quality dimensions with the verdict", () => {
    render(<QualityPanel a={analysis()} />);
    expect(screen.getAllByText(/reason$/)).toHaveLength(7);
    expect(screen.getByText("fail")).toBeInTheDocument();
    expect(screen.getByText("Needs a human decision")).toBeInTheDocument();
    expect(screen.getByText(/separate from priority/)).toBeInTheDocument();
  });

  it("never shows a missing source as zero", () => {
    render(<EvidenceSources a={analysis()} />);
    expect(screen.queryByText("0")).toBeNull();
    expect(screen.getByText("Available")).toBeInTheDocument();
  });

  it("explains a passed and a failed AI check", () => {
    const { rerender } = render(<AiQualityNote q={{ checks: {}, problems: [], passed: true, verdict: "show" }} />);
    expect(screen.getByText(/numbers match the data/)).toBeInTheDocument();
    rerender(<AiQualityNote q={{ checks: {}, problems: ["Numbers not found in the data: 8200"], passed: false, verdict: "manual_review" }} />);
    expect(screen.getByText(/failed a factual check/)).toBeInTheDocument();
    expect(screen.getByText(/8200/)).toBeInTheDocument();
  });
});
