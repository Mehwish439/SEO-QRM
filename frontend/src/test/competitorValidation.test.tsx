import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CompetitorFacts } from "../components/competitorReview";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const wrap = (ui: JSX.Element) => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);

const validation = (o: any = {}) => ({
  verdict: "indirect", verdict_label: "Indirect competitor (same need, different business model)", confidence: 0.85, needs_review: false,
  model_relation: "different", our_model: { model: "service", label: "Service business" }, their_model: { model: "saas", label: "Software / SaaS" },
  reasons: ["Offerings in common: 2 of your 3 (SEO, PPC), named on its own pages.", "Different business model: it is software / saas, you are service business."],
  ai: { status: "not_requested" }, ...o });
const comp = (o: any = {}) => ({ id: 7, domain: "ranktool.test", name: "RankTool", source: "keyword_research", status: "active", kind: "Indirect",
  services: ["SEO"], validation: validation(), ...o });

describe("Competitor validation (Stage 3)", () => {
  it("shows the verdict, both business models and the reasons", () => {
    wrap(<CompetitorFacts comp={comp()} siteId={1} onChanged={() => {}} />);
    const v = screen.getByTestId("competitor-validation");
    expect(v.textContent).toContain("Indirect competitor (same need, different business model)");
    expect(v.textContent).toContain("its model: Software / SaaS");
    expect(v.textContent).toContain("yours: Service business");
    expect(v.textContent).toContain("Different business model");
    expect(screen.queryByTestId("ai-opinion")).toBeNull();
  });

  it("asks the AI only when the owner clicks, and labels its answer as AI", async () => {
    const fetchMock = vi.fn(async () => json({ id: 7, ai: { status: "ok" } }));
    vi.stubGlobal("fetch", fetchMock);
    const changed = vi.fn();
    wrap(<CompetitorFacts comp={comp()} siteId={1} onChanged={changed} />);
    expect(fetchMock).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Ask AI for a second opinion"));
    await waitFor(() => expect(changed).toHaveBeenCalled());
    expect(String((fetchMock.mock.calls[0] as any[])[0])).toContain("/sites/1/competitors/7/validate-ai");
  });

  it("shows a stored AI opinion as AI, and an AI failure plainly", () => {
    const ok = validation({ ai: { status: "ok", verdict: "direct", reason: "Both offer SEO.", agrees_with_rules: false, label: "AI second opinion: review before relying on it",
      provider: "gemini", model: "gemini-x", evidence_used: ["offer_0"] } });
    const { unmount } = wrap(<CompetitorFacts comp={comp({ validation: ok })} siteId={1} onChanged={() => {}} />);
    const ai = screen.getByTestId("ai-opinion");
    expect(ai.textContent).toContain("AI");
    expect(ai.textContent).toContain("disagrees with the rule-based verdict");
    expect(ai.textContent).toContain("review before relying on it");
    expect(screen.getByTestId("competitor-validation").textContent).toContain("Indirect competitor");  // the verdict is unchanged
    unmount();
    wrap(<CompetitorFacts comp={comp({ validation: validation({ ai: { status: "unavailable", error: "No AI provider is configured." } }) })} />);
    expect(screen.getByTestId("ai-opinion-error").textContent).toContain("No AI provider is configured.");
    expect(screen.queryByText("Ask AI for a second opinion")).toBeNull();  // no site context: no button
  });

  it("renders nothing for competitors saved before validation existed", () => {
    wrap(<CompetitorFacts comp={comp({ validation: undefined })} siteId={1} />);
    expect(screen.queryByTestId("competitor-validation")).toBeNull();
  });
});
