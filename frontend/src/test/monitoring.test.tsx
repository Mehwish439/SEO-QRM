import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ChangeHistory, FollowupView, SeoMonitoring } from "../components/monitoring";
import { ToastProvider } from "../components/ui";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const wrap = (ui: JSX.Element) => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ToastProvider><MemoryRouter>{ui}</MemoryRouter></ToastProvider></QueryClientProvider>);
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

function server(routes: Record<string, (body: any, url: string) => Response>) {
  const calls: { method: string; url: string; body: any }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET"; const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, url, body });
    const h = routes[`${method} ${url.split("?")[0]}`];
    return h ? h(body, url) : json({ detail: "not found" }, 404);
  }));
  return calls;
}

const row = (over: object = {}) => ({
  operation_id: 9, op_uid: "abcd1234-0000", kind: "publish", status: "verified", error: null, wp_page_id: 3, page_url: "https://wp.example.com/heat/", page_title: "Heat",
  recommendation_id: 41, element: "heading", field: "elementor", method: "Elementor widget heading 1a2b (title)", previous_value: "Old heading", new_value: "Heat Pump Installation",
  published_at: "2026-12-02T10:00:05", created_at: "2026-12-02T10:00:00", verified: true, public_check: "visible", backup_snapshot_id: 12, rollback: null,
  rolls_back_operation_id: null, can_rollback: true, live_state: "as_published", live_checked_at: "2026-12-12T10:00:00", ...over,
});
const cp = (key: string, label: string, state: string, over: object = {}) => ({
  key, label, day: { early: 10, assessment: 28, trend: 90 }[key], runs_on_day: 10, window_days: 7, due_at: "2026-12-12T10:00:05", state, snapshot_id: null, ran_at: null,
  outcome: null, outcome_label: null, live_state: null, stopped_reason: state === "stopped" ? "Rolled back on 2026-12-05; monitoring of this change stopped." : null, ...over,
});
const coverage = {
  scope: { host: "wp.example.com", path: "/imc", excluded_paths: [], rule: "Only URLs under /imc/ on wp.example.com" },
  search_console: { property: null, connected: true, revoked: true, datasets: {} },
  ga4: { linked: false, property_id: null, property_name: null, rows: 0, synced: [null, null], connected: true },
  problems: ["Google no longer accepts the Search Console connection: connect Search Console again.", "No GA4 property is linked to this project."],
};

describe("Change history", () => {
  it("lists previous and new values, verification, live state and rollback; rollback opens the operation", async () => {
    server({ "GET /api/sites/7/wordpress/change-history": () => json({ total: 2, items: [
      row(), row({ operation_id: 10, kind: "rollback", rolls_back_operation_id: 8, can_rollback: false, recommendation_id: null }),
    ] }) });
    const openOp = vi.fn();
    wrap(<ChangeHistory siteId={7} openOp={openOp} />);
    expect((await screen.findAllByText("Old heading")).length).toBe(2);
    expect(screen.getAllByText("Heat Pump Installation").length).toBe(2);
    expect(screen.getByText("Still live as published")).toBeInTheDocument();
    expect(screen.getByText("Rollback of #8")).toBeInTheDocument();
    expect(screen.getByText("Recommendation #41")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Roll back…" }));
    expect(openOp).toHaveBeenCalledWith(9);
  });
});

describe("SEO monitoring", () => {
  it("shows checkpoints, distinguishes an early signal, lists coverage problems and runs a checkpoint on request", async () => {
    const calls = server({
      "GET /api/sites/7/wordpress/performance": () => json({ items: [row({ checkpoints: [
        cp("early", "Early signal (day 10)", "done", { ran_at: "2026-12-12T11:00:00", outcome: "early_up", outcome_label: "Early signal: up" }),
        cp("assessment", "Assessment (day 28)", "due"), cp("trend", "Trend (day 90)", "scheduled", { due_at: "2027-03-05T10:00:05" }),
      ] })], counts: { done: 1, due: 1, scheduled: 1 }, coverage, method: "Results show associations, not proof that a change caused them.",
        checkpoints: [{ key: "early", label: "Early signal (day 10)", day: 10, runs_on_day: 10, window_days: 7 }] }),
      "GET /api/sites/7/analytics-coverage": () => json(coverage),
      "POST /api/wordpress/operations/9/followups/assessment/run": () => json({ job_id: 77 }, 202),
      "GET /api/jobs/77": () => json({ id: 77, status: "running", progress: 0.1, message: "Reading" }),
    });
    wrap(<SeoMonitoring siteId={7} openOp={() => {}} />);
    expect(await screen.findByText(/not proof that a change caused them/)).toBeInTheDocument();
    expect(screen.getByText("Early signal: up")).toBeInTheDocument();
    expect(screen.queryByText("Measurable improvement")).not.toBeInTheDocument();
    expect(await screen.findByText("Connection revoked by Google")).toBeInTheDocument();
    expect(screen.getByText("No GA4 property is linked to this project.")).toBeInTheDocument();
    expect(screen.getAllByText(/Only URLs under \/imc\//).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Run now" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/followups/assessment/run"))).toBe(true));
    expect(calls.some((c) => c.method !== "GET" && c.url.includes("/publish"))).toBe(false);
  });

  it("stops monitoring a rolled-back change and offers no run button for it", async () => {
    server({
      "GET /api/sites/7/wordpress/performance": () => json({ items: [row({ rollback: { operation_id: 10, op_uid: "x", at: "2026-12-05T10:00:00" }, can_rollback: false,
        checkpoints: [cp("early", "Early signal (day 10)", "stopped"), cp("assessment", "Assessment (day 28)", "stopped"), cp("trend", "Trend (day 90)", "stopped")] })],
        counts: { stopped: 3 }, coverage, method: "m", checkpoints: [] }),
      "GET /api/sites/7/analytics-coverage": () => json(coverage),
    });
    wrap(<SeoMonitoring siteId={7} openOp={() => {}} />);
    expect((await screen.findAllByText("Stopped (rolled back)")).length).toBe(3);
    expect(screen.queryByRole("button", { name: /Run (now|early|again)/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Optimise further…" })).not.toBeInTheDocument();
  });

  it("'Optimise further' asks first, then requests new recommendations for that page only (nothing is published)", async () => {
    const calls = server({
      "GET /api/sites/7/wordpress/performance": () => json({ items: [row({ checkpoints: [cp("early", "Early signal (day 10)", "scheduled")] })], counts: { scheduled: 1 }, coverage, method: "m", checkpoints: [] }),
      "GET /api/sites/7/analytics-coverage": () => json(coverage),
      "POST /api/sites/7/wordpress/analyze": () => json({ job_id: 5 }, 202),
      "GET /api/jobs/5": () => json({ id: 5, status: "running", progress: 0.2, message: "Analysing" }),
    });
    wrap(<SeoMonitoring siteId={7} openOp={() => {}} />);
    fireEvent.click(await screen.findByRole("button", { name: "Optimise further…" }));
    const dialog = await screen.findByRole("dialog");
    expect(calls.some((c) => c.method === "POST")).toBe(false);
    fireEvent.click(within(dialog).getByRole("button", { name: "Analyse page" }));
    await waitFor(() => expect(calls.find((c) => c.url.endsWith("/wordpress/analyze"))?.body).toMatchObject({ page_ids: [3] }));
  });
});

describe("Follow-up result", () => {
  it("shows unavailable data as 'Not available' with the reason, never as zero", () => {
    wrap(<FollowupView f={{ id: 1, label: "Assessment (day 28)", created_at: "2026-12-30T10:00:00", outcome: "not_available", outcome_explanation: "No data.",
      live: { state: "changed_since", detail: "The value was changed in WordPress after publishing." },
      gsc: { status: "not_available", reason: "No Search Console data is stored for this project." },
      ga4: { status: "not_available", reason: "No GA4 property is linked to this project." }, indexing: { reason: "Not available: Search Console is not linked to this project." },
      report: { available: false, reason: "No AI provider is available for reports: none configured" }, notes: [] }} />);
    expect(screen.getAllByText("Not available").length).toBeGreaterThan(0);
    expect(screen.getByText("Changed in WordPress since")).toBeInTheDocument();
    expect(screen.getByText(/No Search Console data is stored/)).toBeInTheDocument();
    expect(screen.getByText(/No AI provider is available/)).toBeInTheDocument();
    expect(screen.queryByText(/\b0 clicks\b/)).not.toBeInTheDocument();
  });
});
