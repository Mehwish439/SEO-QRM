import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CompetitorFacts, InactiveCompetitors } from "../components/competitorReview";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const wrap = (ui: JSX.Element) => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);

const ACTIVE = {
  id: 1, name: "Rival Clinic", domain: "rivalclinic.com", source: "keyword_research", kind: "Direct", status: "active", active: true, location: "Irvine, CA",
  services: ["Acupuncture", "Cupping"], market: "Irvine (United States)", why: "Its own website lists 2 of your 3 services and serves Irvine.", decision: null,
  evidence: { services: [{ service: "Acupuncture", strength: "strong", where: [{ field: "heading", text: "Acupuncture" }] }, { service: "Herbal medicine", strength: "weak", where: [] }],
    location: { match: "local", value: "Irvine, CA", source: "address on its website" }, business: ["a phone number"],
    score: { score: 88.9, parts: { service_overlap: 50, geography: 30, business_evidence: 10 }, max: { service_overlap: 50, geography: 30, business_evidence: 10 },
      audience: "Not assessed: the Business Profile names no target audience." } },
};

describe("competitor review", () => {
  it("shows the classification, overlapping services, location, market, why and the website evidence", () => {
    wrap(<CompetitorFacts comp={ACTIVE} />);
    const f = screen.getByTestId("facts-rivalclinic.com");
    expect(within(f).getByText("Direct competitor")).toBeInTheDocument();
    expect(within(f).getByText("verified")).toBeInTheDocument();
    expect(f.textContent).toContain("Location: Irvine, CA");
    expect(f.textContent).toContain("searched in Irvine (United States)");
    expect(f.textContent).toContain("Overlapping services: Acupuncture, Cupping");
    expect(f.textContent).toContain("heading “Acupuncture”");
    expect(f.textContent).toContain("Herbal medicine: only in body text (not counted)");
    expect(f.textContent).toContain("Relevance 88.9/100");
  });

  it("lists retired candidates with the reason and lets the owner keep or reject them", async () => {
    const calls: { url: string; body: any }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => { calls.push({ url: String(url), body: JSON.parse(String(init?.body ?? "{}")) }); return json({}); }));
    const changed = vi.fn();
    wrap(<InactiveCompetitors siteId={3} onChanged={changed} items={[
      { id: 15, name: "Hello World", domain: "helloworld.org", source: "keyword_research", status: "inactive", active: false, services: ["hello world!"],
        reason: "Matched only default website content (hello world!), which is not a business service.", decision: null },
      { id: 18, name: "Endeavor Health", domain: "endeavorhealth.org", source: "keyword_research", status: "needs_review", active: false, services: [],
        reason: "Found by the earlier discovery method.", decision: null }]} />);
    const list = screen.getByTestId("inactive-competitors");
    expect(list.textContent).toContain("which is not a business service");
    expect(within(list).getByText("needs review")).toBeInTheDocument();
    fireEvent.click(within(list).getAllByRole("button", { name: "Keep" })[1]);
    await waitFor(() => expect(changed).toHaveBeenCalled());
    expect(calls[0]).toEqual({ url: expect.stringContaining("/sites/3/competitors/18/decision"), body: { decision: "kept" } });
    fireEvent.click(within(list).getByRole("button", { name: "Reject Hello World" }));
    await waitFor(() => expect(calls[1]?.body).toEqual({ decision: "rejected" }));
  });
});
