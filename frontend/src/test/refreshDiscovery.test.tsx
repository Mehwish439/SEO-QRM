import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { RefreshDiscovery } from "../components/competitorReview";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const wrap = (ui: JSX.Element) => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>);

const readiness = { services: [], review: { removed: [], renamed: {}, added: [], confirmed: false, saved_at: null }, crawl_id: 3, pages: 20, min_confidence: 0.6,
  services_used: ["SEO"], ready: true, missing: [], queries: [],
  target_market: { saved: true, country: "us", country_name: "United States", lang: "en", region: null, cities: ["springfield"], coverage: "city",
    service_areas: ["springfield"], label: "Springfield (United States)" },
  search_provider: { provider: "searxng", configured: true, health: { status: "ok" } } };

const saved = (domain: string, o: any = {}) => ({ id: domain.length, domain, name: domain, status: "active", decision: null, source: "keyword_research", location: "Springfield, IL",
  services: ["SEO"], why: `${domain} offers SEO`, checked_at: "2026-12-20T10:00:00", missed_runs: 0, ...o });
const found = (domain: string, o: any = {}) => ({ domain, name: domain, website: `https://${domain}/`, classification: "direct", category_label: "Direct competitor",
  location: "Springfield, IL", services: ["SEO"], why: `Its own website lists SEO`, evidence_pages: [], provisional: false, status_if_saved: "active", fits: true, selected: true, ...o });

const plan = (o: any = {}) => ({
  limit: 3, active_now: 3, limit_reached: true, complete: true,
  limit_note: "The limit of 3 active competitors is reached: 1 new competitor(s) do not fit. Select competitors to retire below to make room, or reject ones you do not compete with.",
  reverify: [{ ...saved("www.loop.test"), action: "re-verify", found: found("loop.test") }],
  new: [found("fresh.test", { fits: false, selected: false })],
  duplicates: [{ domain: "loop.test", saved_as: "www.loop.test", reason: "The same website as the saved competitor www.loop.test: its evidence is merged into that record." }],
  retire_candidates: [{ ...saved("old.test"), recommended: false, missed_runs_if_applied: 1,
    reason: "Not found in this run's 4 search(es); not confirmed by 1 complete run(s) in a row. One run is not enough evidence: search results change between runs. Not recommended yet.",
    evidence: { why_it_was_saved: "old.test offers SEO in Springfield", location: "Springfield, IL", services: ["SEO"], evidence_pages: ["https://old.test/seo"], last_verified: "2026-12-20T10:00:00", market: "Springfield" } }],
  protected: [{ ...saved("kept.test", { decision: "kept" }), reason: "Kept by you" }],
  skipped: [], ...o });

function mockApi({ latest = null as any, planBody = plan() } = {}) {
  const calls: { method: string; url: string; body?: any }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    calls.push({ method, url: String(url), body: init?.body ? JSON.parse(String(init.body)) : undefined });
    if (String(url).includes("/competitors/refresh/latest")) return json({ preview: latest, limit: 3 });
    if (String(url).includes("/competitors/refresh/preview")) return json({ job_id: 5 }, 202);
    if (String(url).includes("/jobs/5")) return json({ id: 5, status: "completed", progress: 1, created_at: "2026-12-24T09:00:00",
      result: { preview: true, plan: planBody, competitor_discovery: { status: "ran", rejected: [], counts: {} }, applied_at: null } });
    if (String(url).includes("/apply")) return json({ applied_at: "2026-12-24T09:05:00", saved_competitors: { saved: 1, updated: 1, no_longer_active: 1, not_saved_limit_10: 0 },
      added: ["fresh.test"], retired: ["old.test"], limit: 3 });
    if (String(url).includes("/competitors/services")) return json(readiness);
    return json({}, 404);
  }));
  return calls;
}

describe("Competitor refresh preview", () => {
  it("previews without saving and shows re-verified, new, retirement candidates with reasons and evidence, duplicates and kept ones", async () => {
    const calls = mockApi();
    wrap(<RefreshDiscovery siteId={1} onDone={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: /Preview refresh/ }));
    const review = await screen.findByTestId("refresh-review");
    expect(within(review).getByText(/nothing saved yet/)).toBeTruthy();
    expect(screen.getByTestId("refresh-limit-note").textContent).toContain("The limit of 3 active competitors is reached");
    expect(screen.getByTestId("refresh-limit").textContent).toBe("Active competitors: 3 now → 3 after applying · limit 3");
    const retire = screen.getByTestId("retire-old.test");
    expect((within(retire).getByRole("checkbox") as HTMLInputElement).checked).toBe(false);  // nothing is retired unless you select it
    expect(within(retire).getByText("not recommended")).toBeTruthy();
    expect(retire.textContent).toContain("One run is not enough evidence");
    expect(retire.textContent).toContain("old.test offers SEO in Springfield");
    expect(retire.textContent).toContain("https://old.test/seo");
    expect(screen.getByTestId("refresh-duplicates").textContent).toContain("merged into that record");
    expect(screen.getByTestId("refresh-protected").textContent).toContain("Kept by you");
    expect(screen.getByTestId("refresh-new").textContent).toContain("does not fit in the limit");
    expect(calls.some((c) => c.url.includes("/apply") || c.url.includes("/competitors/discover") || c.method === "DELETE")).toBe(false);
  });

  it("applies only after explicit confirmation, sending exactly the selection", async () => {
    const calls = mockApi();
    const onDone = vi.fn();
    wrap(<RefreshDiscovery siteId={1} onDone={onDone} />);
    fireEvent.click(screen.getByRole("button", { name: /Preview refresh/ }));
    await screen.findByTestId("refresh-review");
    fireEvent.click(within(screen.getByTestId("retire-old.test")).getByRole("checkbox"));
    fireEvent.click(within(screen.getByTestId("refresh-new")).getByRole("checkbox"));
    expect(screen.getByTestId("refresh-limit").textContent).toBe("Active competitors: 3 now → 3 after applying · limit 3");
    fireEvent.click(screen.getByRole("button", { name: /Apply selected changes/ }));
    expect(await screen.findByText("Apply the competitor refresh?")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByText("Apply the competitor refresh?")).toBeNull());
    expect(calls.some((c) => c.url.includes("/apply"))).toBe(false);  // cancelled: nothing sent
    fireEvent.click(screen.getByRole("button", { name: /Apply selected changes/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Apply changes" }));
    expect((await screen.findByTestId("refresh-applied")).textContent).toContain("Nothing was deleted");
    const sent = calls.filter((c) => c.url.includes("/apply"));
    expect(sent).toHaveLength(1);
    expect(sent[0].url).toContain("/sites/1/competitors/refresh/5/apply");
    expect(sent[0].body).toEqual({ confirm: true, add: ["fresh.test"], retire: ["old.test"] });
    expect(onDone).toHaveBeenCalled();
  });

  it("blocks a selection that would pass the limit and says how many to retire", async () => {
    mockApi();
    wrap(<RefreshDiscovery siteId={1} onDone={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: /Preview refresh/ }));
    await screen.findByTestId("refresh-review");
    fireEvent.click(within(screen.getByTestId("refresh-new")).getByRole("checkbox"));
    expect(screen.getByTestId("refresh-over").textContent).toContain("would make 4 active competitors; the limit is 3. Select 1 more to retire");
    expect((screen.getByRole("button", { name: /Apply selected changes/ }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("resumes an unapplied preview and ignores applied or expired ones", async () => {
    mockApi({ latest: { job_id: 5, status: "completed", created_at: "2026-12-24T09:00:00", expired: false, applied_at: null, plan: plan(), competitor_discovery: { status: "ran", rejected: [], counts: {} } } });
    const { unmount } = wrap(<RefreshDiscovery siteId={1} onDone={() => {}} />);
    expect(await screen.findByTestId("refresh-review")).toBeTruthy();
    unmount();
    mockApi({ latest: { job_id: 5, status: "completed", expired: false, applied_at: "2026-12-24T09:05:00", plan: plan() } });
    const second = wrap(<RefreshDiscovery siteId={1} onDone={() => {}} />);
    await waitFor(() => expect(second.container.querySelector("[data-testid='refresh-discovery']")).toBeTruthy());
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByTestId("refresh-review")).toBeNull();
    second.unmount();
    mockApi({ latest: { job_id: 5, status: "completed", expired: true, applied_at: null, plan: plan() } });
    wrap(<RefreshDiscovery siteId={1} onDone={() => {}} />);
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByTestId("refresh-review")).toBeNull();
  });
});
