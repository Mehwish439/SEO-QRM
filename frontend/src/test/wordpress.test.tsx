import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 7, name: "QRM", url: "https://demo.test/", domain: "demo.test", gsc_property: null }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
import { NAV } from "../components/Layout";
import { ToastProvider } from "../components/ui";
import { ComparisonView, OperationDrawer, ReviewDrawer } from "../components/wordpress";
import WordPressPage from "../pages/WordPress";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const wrap = (ui: JSX.Element) => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ToastProvider><MemoryRouter>{ui}</MemoryRouter></ToastProvider></QueryClientProvider>);
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

type Handler = (body: any, url: string) => Response;
function server(routes: Record<string, Handler>) {
  const calls: { method: string; url: string; body: any }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET"; const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, url, body });
    const h = routes[`${method} ${url.split("?")[0]}`];
    return h ? h(body, url) : json({ detail: "not found" }, 404);
  }));
  return calls;
}

const conn = {
  id: 1, site_id: 7, base_url: "https://wp.example.com", username: "editor", status: "connected", has_credentials: true, credential_hint: "Application Password saved (hidden)",
  last_error: null, last_tested_at: "2026-12-01T10:00:00", last_sync_at: null, site_name: "Example WP", seo_plugin: "yoast", companion: { active: false },
  user: { id: 2, name: "editor", roles: ["editor"] }, can_read_drafts: true, can_edit_pages: true, can_edit_posts: true, seo_writable: [], advice: ["Install the companion plugin to write Yoast fields."],
  created_at: "2026-12-01T10:00:00",
};
const change = (over: object = {}) => ({
  id: 41, opportunity_id: null, url: "https://wp.example.com/heat/", element: "title", element_label: "Title", original_value: "Heat", proposed_value: "Heat Pump Installation | Example",
  rationale: "The title is 4 characters, below the 30-character minimum.", target_query: null, high_impact: false, status: "suggested", source: "ai", ai_provider: "ollama",
  applied_via: null, applied_at: null, baseline: {}, created_at: "2026-12-01T10:00:00", updated_at: "2026-12-01T10:00:00", allowed_transitions: ["under_review", "approved", "rejected"],
  editable: true, can_publish_automatically: true, publish_note: "", version: 1, approved_version: null, approval_valid: false, rejection_reason: null, wp_page_id: 3, page_title: "Heat",
  details: { confidence: "medium", search_intent: "commercial", expected_benefit: "Clearer search snippet", risks: "None significant", evidence: [{ label: "Title length", value: 4, source: "audit", kind: "measured" }],
    unavailable: ["Search volume: no free source configured"], ai_evidence: [] },
  ...over,
});
const op = (over: object = {}) => ({
  id: 9, op_uid: "abcd1234-0000-0000-0000-000000000000", kind: "publish", status: "verified", error: null, error_kind: null, attempts: 1, change_id: 41, wp_page_id: 3,
  fields: { title: { from: "Heat", to: "Heat Pump Installation | Example" } }, verification: {}, created_at: "2026-12-02T10:00:00", finished_at: "2026-12-02T10:00:05",
  steps: [{ name: "connection", status: "ok", detail: "", at: "" }, { name: "conflict", status: "ok", detail: "No changes since approval", at: "" }, { name: "verify", status: "ok", detail: "Read back matches", at: "" }],
  can_retry: false, can_rollback: true, element: "title", page_title: "Heat", url: "https://wp.example.com/heat/", job_id: 5, ...over,
});
const comparison = {
  id: 1, operation_id: 9, before_score: 71, after_score: 75, score_delta: 4, resolved: [{ rule_id: "title_too_short", title: "Title too short", severity: "medium" }],
  introduced: [], remaining: [{ rule_id: "img_alt", title: "Images missing alt text", severity: "low" }],
  changes: { metadata: { title: { before: "Heat", after: "Heat Pump Installation | Example" } }, headings: { added: [], removed: [] }, internal_links: { added: [], removed: [] }, images: [], word_count: { before: 120, after: 120 } },
  note: "Same single-page audit before and after.", method: "Single-page audit using the platform's scoring.", updated_at: "2026-12-02T10:00:06",
};

describe("WordPress Automation", () => {
  it("is in the Optimization navigation", () => {
    const section = NAV.find((s: any) => s.section === "Optimization")!;
    expect(section.items.some((i: any) => i.to === "/wordpress" && i.label === "WordPress Automation")).toBe(true);
  });

  it("shows an empty overview with a connect action and never invents numbers", async () => {
    server({ "GET /api/sites/7/wordpress/overview": () => json({ connection: null }), "GET /api/wordpress/connections": () => json({ items: [] }) });
    wrap(<WordPressPage />);
    expect(await screen.findByText("No WordPress site connected to this project")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Connect WordPress" })).toBeInTheDocument();
  });

  it("connects with an Application Password, warns about the main password and shows the test result", async () => {
    let saved: any = null;
    const calls = server({
      "GET /api/sites/7/wordpress/overview": () => json({ connection: null }), "GET /api/wordpress/connections": () => json({ items: [] }),
      "GET /api/sites/7/wordpress": () => json({ connection: saved, companion_plugin: {} }),
      "PUT /api/sites/7/wordpress": () => { saved = conn; return json({ connection: conn, test: { ok: true, message: "Connected to “Example WP” as editor." } }); },
    });
    wrap(<WordPressPage />);
    fireEvent.click(await screen.findByRole("tab", { name: "Connection" }));
    const form = await screen.findByRole("form", { name: "WordPress connection" });
    expect(screen.getByText(/Never enter your main WordPress login password/)).toBeInTheDocument();
    fireEvent.change(within(form).getByLabelText("WordPress site address"), { target: { value: " https://wp.example.com " } });
    fireEvent.change(within(form).getByLabelText("WordPress username"), { target: { value: "editor" } });
    fireEvent.change(within(form).getByLabelText("Application Password"), { target: { value: "abcd efgh ijkl mnop qrst uvwx" } });
    expect(within(form).getByLabelText("Application Password")).toHaveAttribute("type", "password");
    fireEvent.click(within(form).getByRole("button", { name: "Save & test" }));
    expect(await screen.findByText("Connected to “Example WP” as editor.")).toBeInTheDocument();
    expect(calls.find((c) => c.method === "PUT")!.body).toEqual({ base_url: "https://wp.example.com", username: "editor", app_password: "abcd efgh ijkl mnop qrst uvwx" });
    expect(await screen.findByText("Application Password saved (hidden)")).toBeInTheDocument();
    expect(screen.getByText("Install the companion plugin to write Yoast fields.")).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("abcd efgh");
  });

  it("shows a failed connection test as an error message", async () => {
    server({
      "GET /api/sites/7/wordpress/overview": () => json({ connection: conn }), "GET /api/wordpress/connections": () => json({ items: [] }),
      "GET /api/sites/7/wordpress": () => json({ connection: { ...conn, status: "error", last_error: "WordPress rejected the username or Application Password." } }),
      "POST /api/sites/7/wordpress/test": () => json({ connection: { ...conn, status: "error" }, test: { ok: false, message: "WordPress rejected the username or Application Password." } }),
    });
    wrap(<WordPressPage />);
    fireEvent.click(await screen.findByRole("tab", { name: "Connection" }));
    expect(await screen.findByText("Connection error")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Test connection" }));
    await waitFor(() => expect(screen.getAllByText("WordPress rejected the username or Application Password.").length).toBeGreaterThan(1));
  });

  it("lists synced pages with 'Not available' for unreadable SEO fields and starts a sync", async () => {
    const calls = server({
      "GET /api/sites/7/wordpress/overview": () => json({ connection: conn }), "GET /api/wordpress/connections": () => json({ items: [] }),
      "GET /api/sites/7/wordpress": () => json({ connection: conn }),
      "GET /api/sites/7/wordpress/sync-runs": () => json({ items: [] }),
      "GET /api/sites/7/wordpress/pages": () => json({ total: 1, items: [{ id: 3, wp_id: 10, wp_type: "page", status: "publish", title: "Heat", slug: "heat", link: "https://wp.example.com/heat/",
        modified_gmt: "2026-12-01T09:00:00", word_count: 120, synced_at: "", analyzed_at: null, removed: false, seo_title: null, meta_description: null, seo_source: null, audit_score: null, audit_at: null, recommendations: {} }] }),
      "POST /api/sites/7/wordpress/sync": () => json({ job_id: 77, sync_run_id: 1 }, 202),
      "GET /api/jobs/77": () => json({ id: 77, kind: "wordpress_sync", status: "running", progress: 40, message: "Reading pages" }),
    });
    wrap(<WordPressPage />);
    fireEvent.click(await screen.findByRole("tab", { name: "Synced pages" }));
    expect(await screen.findByText("Heat")).toBeInTheDocument();
    expect(screen.getAllByText("Not available").length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Sync changes" }));
    expect(await screen.findByText("Reading pages")).toBeInTheDocument();
    expect(calls.find((c) => c.method === "POST")!.body).toEqual({ mode: "incremental" });
  });

  it("bulk-rejects recommendations with a required reason and publishes only valid approvals", async () => {
    const calls = server({
      "GET /api/sites/7/wordpress/overview": () => json({ connection: conn }), "GET /api/wordpress/connections": () => json({ items: [] }),
      "GET /api/sites/7/wordpress/recommendations": () => json({ total: 2, items: [change(), change({ id: 42, status: "approved", version: 2, approved_version: 2, approval_valid: true, allowed_transitions: ["under_review", "applied"] })] }),
      "POST /api/sites/7/changes/bulk-status": (b) => json({ results: b.ids.map((id: number) => ({ id, ok: true })) }),
      "POST /api/sites/7/wordpress/publish": (b) => json({ job_id: 5, results: b.change_ids.map((id: number) => ({ change_id: id, ok: true })) }, 202),
    });
    wrap(<WordPressPage />);
    fireEvent.click(await screen.findByRole("tab", { name: "AI recommendations" }));
    expect((await screen.findAllByText("Heat Pump Installation | Example")).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByLabelText("Select recommendation 41"));
    fireEvent.click(screen.getByLabelText("Select recommendation 42"));
    expect(screen.getByRole("button", { name: "Publish several… (1)" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Approve (1)" })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "Reject…" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Reject" }));
    expect(calls.some((c) => c.url.includes("bulk-status"))).toBe(false); // no reason, nothing sent
    fireEvent.change(within(dialog).getByLabelText("Bulk rejection reason"), { target: { value: "Off brand" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Reject" }));
    await waitFor(() => expect(calls.find((c) => c.url.includes("bulk-status"))?.body).toEqual({ ids: [41, 42], to: "rejected", note: "Off brand" }));
    fireEvent.click(screen.getByLabelText("Select recommendation 42"));
    fireEvent.click(screen.getByRole("button", { name: "Publish several… (1)" }));
    const pub = await screen.findByRole("dialog");
    expect(within(pub).getByText(/#42/)).toBeInTheDocument(); // every change is listed before anything is sent
    expect(calls.some((c) => c.url.endsWith("/wordpress/publish"))).toBe(false);
    fireEvent.click(within(pub).getByRole("button", { name: "Publish 1 change(s)" }));
    await waitFor(() => expect(calls.find((c) => c.url.endsWith("/wordpress/publish"))?.body).toEqual({ change_ids: [42] }));
  });

  it("review drawer shows the diff, evidence, unavailable data, and approves the exact version", async () => {
    let current = change();
    const calls = server({
      "GET /api/changes/41": () => json(current),
      "POST /api/changes/41/status": (b) => { current = change({ status: b.to, approved_version: 1, approval_valid: true, allowed_transitions: ["under_review"] }); return json(current); },
    });
    wrap(<ReviewDrawer id={41} onClose={() => {}} />);
    expect(await screen.findByText("Current vs suggested")).toBeInTheDocument();
    expect(screen.getByText("Title length")).toBeInTheDocument();
    expect(screen.getByText("Search volume: no free source configured")).toBeInTheDocument();
    expect(screen.getByText("Commercial")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Publish to WordPress…" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Approve version 1" }));
    await waitFor(() => expect(calls.find((c) => c.method === "POST")!.body).toMatchObject({ to: "approved" }));
    expect(await screen.findByRole("button", { name: "Publish to WordPress…" })).toBeEnabled();
    expect(screen.getByText("approved v1")).toBeInTheDocument();
  });

  it("labels each recommendation automatic, manual review or unsupported, and publishes only the automatic one", async () => {
    const approved = { status: "approved", approval_valid: true, approved_version: 1, allowed_transitions: ["under_review"] };
    const items = [
      change({ id: 51, element: "heading", ...approved, publish_status: "auto", publish_method: "Elementor Heading widget (title)",
        publish_note: "Found once in an Elementor Heading widget; only its text setting is changed, existing formatting is kept." }),
      change({ id: 52, element: "paragraph", ...approved, can_publish_automatically: false, publish_status: "manual_review",
        publish_note: "“List Item #1” is Elementor's default placeholder text in an Elementor Icon List item." }),
      change({ id: 53, element: "meta_description", ...approved, can_publish_automatically: false, publish_status: "unsupported",
        publish_note: "No SEO plugin is active, so there is no field to write." }),
    ];
    const calls = server({
      "GET /api/sites/7/wordpress/overview": () => json({ connection: conn }), "GET /api/wordpress/connections": () => json({ items: [] }),
      "GET /api/sites/7/wordpress/recommendations": () => json({ total: 3, items }),
      "POST /api/sites/7/wordpress/publish": (b) => json({ job_id: 5, results: b.change_ids.map((id: number) => ({ change_id: id, ok: true })) }, 202),
    });
    wrap(<WordPressPage />);
    fireEvent.click(await screen.findByRole("tab", { name: "AI recommendations" }));
    const table = await screen.findByRole("table");
    expect(within(table).getByText("Publishable automatically")).toBeInTheDocument();
    expect(within(table).getByText("Needs manual review")).toHaveAttribute("title", expect.stringContaining("placeholder text"));
    expect(within(table).getByText("Not supported")).toHaveAttribute("title", "No SEO plugin is active, so there is no field to write.");
    expect(screen.getByLabelText("Publishing categories")).toBeInTheDocument();
    [51, 52, 53].forEach((id) => fireEvent.click(screen.getByLabelText(`Select recommendation ${id}`)));
    fireEvent.click(screen.getByRole("button", { name: "Publish several… (1)" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Publish 1 change(s)" }));
    await waitFor(() => expect(calls.find((c) => c.url.endsWith("/wordpress/publish"))?.body).toEqual({ change_ids: [51] }));
  });

  it("review drawer explains why a change needs manual review and offers no publish button", async () => {
    server({ "GET /api/changes/41": () => json(change({ status: "approved", approval_valid: true, approved_version: 1, allowed_transitions: ["under_review"],
      can_publish_automatically: false, publish_status: "unsupported",
      publish_note: "The image is Elementor's empty-image placeholder: no image is selected in this Image widget." })) });
    wrap(<ReviewDrawer id={41} onClose={() => {}} />);
    expect(await screen.findByText(/no image is selected in this Image widget/)).toBeInTheDocument();
    expect(screen.getAllByText(/Not supported/).length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: "Publish to WordPress…" })).not.toBeInTheDocument();
  });

  it("review drawer shows the publishing method for an automatic Elementor change", async () => {
    server({ "GET /api/changes/41": () => json(change({ status: "approved", approval_valid: true, approved_version: 1, allowed_transitions: ["under_review"],
      publish_status: "auto", publish_method: "Elementor Heading widget (title)", publish_note: "Found once in an Elementor Heading widget." })) });
    wrap(<ReviewDrawer id={41} onClose={() => {}} />);
    expect(await screen.findByText("Method: Elementor Heading widget (title)")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Publish to WordPress…" })).toBeEnabled();
  });

  it("asks for confirmation, showing the page and new value, before publishing one change", async () => {
    const calls = server({
      "GET /api/changes/41": () => json(change({ status: "approved", approval_valid: true, approved_version: 1, allowed_transitions: ["under_review"] })),
      "POST /api/changes/41/publish": () => json({ operation: op(), job_id: 5, already_existed: false }, 202),
    });
    wrap(<ReviewDrawer id={41} onClose={() => {}} />);
    fireEvent.click(await screen.findByRole("button", { name: "Publish to WordPress…" }));
    const dialog = await screen.findByRole("dialog", { name: /Publish this change to the live website/ });
    expect(within(dialog).getByText(/wp\.example\.com\/heat/)).toBeInTheDocument();
    expect(dialog.textContent).toMatch(/Heat\s*Pump\s*Installation/);
    expect(calls.some((c) => c.method === "POST")).toBe(false);
    fireEvent.click(within(dialog).getByRole("button", { name: "Publish now" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/changes/41/publish"))).toBe(true));
  });

  it("requires explicit confirmation before approving a high-impact canonical change", async () => {
    server({ "GET /api/changes/41": () => json(change({ element: "canonical", high_impact: true })) });
    wrap(<ReviewDrawer id={41} onClose={() => {}} />);
    const approve = await screen.findByRole("button", { name: "Approve version 1" });
    expect(approve).toBeDisabled();
    fireEvent.click(screen.getByRole("checkbox"));
    expect(approve).toBeEnabled();
  });

  it("operation drawer shows verified steps and the comparison, and rolls back after confirmation", async () => {
    const calls = server({
      "GET /api/wordpress/operations/9": () => json({ ...op(), comparison, rollback: null, backup_snapshot: { id: 4, created_at: "2026-12-02T10:00:01" } }),
      "GET /api/wordpress/operations/9/performance": () => json({ status: "waiting", reason: "Needs Search Console data up to 2026-12-30.", note: "Measured separately from the audit." }),
      "POST /api/wordpress/operations/9/rollback": () => json({ job_id: 6, operation: op({ id: 10, kind: "rollback", status: "queued" }) }, 202),
    });
    wrap(<OperationDrawer id={9} onClose={() => {}} />);
    expect(await screen.findByText("Published & verified")).toBeInTheDocument();
    expect(screen.getByText("Read back & verify")).toBeInTheDocument();
    expect(screen.getByText("+4 points")).toBeInTheDocument();
    expect(screen.getByText("Title too short")).toBeInTheDocument();
    expect(await screen.findByText("Waiting for Search Console data")).toBeInTheDocument();
    expect(screen.getByText(/Backup snapshot #4/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Roll back…" }));
    const dialogs = await screen.findAllByRole("dialog");
    const dialog = dialogs[dialogs.length - 1];
    fireEvent.click(within(dialog).getByRole("button", { name: "Roll back" }));
    await waitFor(() => expect(calls.find((c) => c.method === "POST")!.body).toEqual({ confirm_overwrite: false }));
  });

  it("shows a failed operation with its error and a retry button", async () => {
    const calls = server({
      "GET /api/wordpress/operations/9": () => json({ ...op({ status: "verification_failed", error: "WordPress accepted the request but the value was not saved.", error_kind: "verification", can_retry: true, can_rollback: false }), comparison: null, rollback: null }),
      "POST /api/wordpress/operations/9/retry": () => json({ job_id: 7, operation: op({ status: "queued" }) }, 202),
    });
    wrap(<OperationDrawer id={9} onClose={() => {}} />);
    expect(await screen.findByText("Not saved by WordPress")).toBeInTheDocument();
    expect(screen.getByText(/the value was not saved/)).toBeInTheDocument();
    expect(screen.queryByText("Published & verified")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/retry"))).toBe(true));
  });

  it("comparison shows 'Not available' when a score could not be measured", () => {
    wrap(<ComparisonView c={{ ...comparison, after_score: null, score_delta: null }} />);
    expect(screen.getAllByText("Not available").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("71")).toBeInTheDocument();
  });
});
