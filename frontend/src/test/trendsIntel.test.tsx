import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TrendsIntel } from "../components/trendsIntel";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const base = {
  market: { geo: "PK", country: "Pakistan", source: "the project's saved market" }, source: "Google Trends - Trending Now RSS (public feed)",
  feed: { status: "available", last_success_at: "2026-12-18T09:00:00", next_refresh_at: "2026-12-18T09:30:00", last_error: null },
  settings: { rss_minutes: 30 }, last_analysis_at: "2026-12-18T09:00:05", ai: { used: true, provider: "openai", model: "gpt-test" },
  latest: [{ term: "cricket score", traffic: "2M+", published: "2026-12-18T08:00:00", relevant: false, news: [{ url: "https://news.test/a", source: "Dawn" }] },
    { term: "web design lahore", traffic: "200+", published: "2026-12-18T07:00:00", relevant: true, news: [] }],
  relevant: [{ term: "web design lahore", traffic: "200+", published: "2026-12-18T07:00:00", why: "Matches the Web design service page.", page: "https://x.test/web-design/",
    method: "ai", opportunity: "improve_page", target_keyword: "web design lahore", priority: "high", confidence: "medium" }],
  limits: "Trending Now RSS lists what is trending in a country right now. It is not search volume.",
  keyword_interest: { available: false, reason: "Keyword interest over time: Not available. It needs the official Google Trends API." },
};

function setup(d: any, extra?: (url: string, init?: RequestInit) => Response | undefined) {
  const calls: { url: string; method?: string }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => { calls.push({ url: String(url), method: init?.method }); return extra?.(String(url), init) ?? json(d); }));
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><TrendsIntel siteId={5} /></QueryClientProvider>);
  return calls;
}

describe("Google Trends intelligence", () => {
  it("shows the project's country, feed status, relevant trends with the reason, and the limits of RSS", async () => {
    setup(base);
    expect(await screen.findByText(/Pakistan \(PK\)/)).toBeInTheDocument();
    expect(screen.getByTestId("trends-status").textContent).toContain("every 30 min");
    const rel = screen.getByTestId("relevant-trends");
    expect(rel.textContent).toContain("Matches the Web design service page.");
    expect(rel.textContent).toContain("Improve a page");
    expect(rel.textContent).not.toContain("cricket score");  // popular but not relevant: not recommended
    expect(screen.getByTestId("latest-trends").textContent).toContain("cricket score · 2M+");
    expect(screen.getByText(/It needs the official Google Trends API/)).toBeInTheDocument();
  });

  it("says so when nothing is relevant, shows a feed error, and refreshes on request", async () => {
    const calls = setup({ ...base, relevant: [], feed: { ...base.feed, status: "error", last_error: "HTTP 429" } },
      (url, init) => url.endsWith("/trends/refresh") && init?.method === "POST" ? json({ feed: { skipped: "Refreshed less than 5 minutes ago: using the cached data." }, analysis: {} }) : undefined);
    expect(await screen.findByTestId("no-relevant")).toBeInTheDocument();
    expect(screen.getByText(/Last refresh failed: HTTP 429/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Refresh now" }));
    expect(await screen.findByText(/using the cached data/)).toBeInTheDocument();
    expect(calls.some((c) => c.url.endsWith("/sites/5/trends/refresh") && c.method === "POST")).toBe(true);
  });
});
