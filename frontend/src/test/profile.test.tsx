import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/context", async (orig) => ({
  ...(await orig<typeof import("../lib/context")>()),
  useSite: () => ({ site: { id: 7, name: "IMC", url: "https://demo.test/imc", domain: "demo.test", gsc_property: null }, crawlId: 3, sites: [], loading: false, setSiteId: () => {}, refresh: () => {} }),
}));
import { NAV } from "../components/Layout";
import { ToastProvider } from "../components/ui";
import AiProviders from "../pages/AiProviders";
import Profile from "../pages/Profile";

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

const labels = { business: "Business", services: "Services", visibility: "Organic search visibility" };
const profile = {
  id: 1, version: 2, origin: "build", crawl_id: 10, created_at: "2026-12-17T10:00:00", stats: { facts: 2, assumptions: 1 }, ai_run_uid: "u1",
  ai_provider: "ollama", ai_model: "llama3.1", prompt_version: "site_profile/v1", note: "", section_labels: labels,
  profile: {
    built_from: { crawl_id: 10, pages: 6, scope: "Only URLs under /imc/ on demo.test" },
    ai: { used: true, items: 2, verified: 1, not_stated: ["opening hours"] },
    unavailable: { visibility: "No Search Console data is stored for this project, so organic visibility is not available." },
    sections: {
      business: [{ id: "bus-1", label: "Business name", value: "Holistic Skin Care", kind: "fact", origin: "schema", sources: [{ url: "https://demo.test/imc/", quote: "JSON-LD Organization" }], note: "" }],
      services: [
        { id: "ser-1", label: "Service", value: "Facials", kind: "fact", origin: "ai_verified", sources: [{ url: "https://demo.test/imc/skin/", quote: "We offer facials" }], note: "Quote checked on the page." },
        { id: "ser-2", label: "Service", value: "Botox", kind: "assumption", origin: "ai", sources: [], note: "AI suggestion, not verified: The quote was not found on the cited page." },
      ],
    },
  },
};

describe("Business Profile", () => {
  it("is in the navigation", () => {
    expect(NAV.find((s) => s.section === "Overview")!.items.some((i) => i.to === "/profile")).toBe(true);
  });

  it("shows facts with their sources apart from assumptions, and 'Not available' with the reason", async () => {
    server({ "GET /api/sites/7/profile": () => json({ profile, section_labels: labels, versions: [{ version: 2, origin: "build", created_at: "2026-12-17T10:00:00", stats: {} }] }) });
    wrap(<Profile />);
    expect(await screen.findByText("Holistic Skin Care")).toBeInTheDocument();
    const services = screen.getByText("Facials").closest("li")!;
    // a service read from the website is detected, not verified, until the owner verifies it (older profiles stored it as a "fact")
    expect(within(services).getByText(/^Detected/)).toBeInTheDocument();
    expect(within(services).getByRole("button", { name: "Verify Facials" })).toBeInTheDocument();
    expect(within(services).getByText("https://demo.test/imc/skin/")).toBeInTheDocument();
    expect(within(services).getByText(/We offer facials/)).toBeInTheDocument();
    const botox = screen.getByText("Botox").closest("li")!;
    expect(within(botox).getByText("Assumption")).toBeInTheDocument();
    expect(within(botox).getByText(/not verified/)).toBeInTheDocument();
    expect(screen.getByText(/Not available: No Search Console data/)).toBeInTheDocument();
    expect(screen.getByText(/1\/2 AI statements verified/)).toBeInTheDocument();
    expect(screen.getByText(/do not state: opening hours/)).toBeInTheDocument();
  });

  it("confirming an assumption saves a new version; building with AI asks first", async () => {
    const calls = server({
      "GET /api/sites/7/profile": () => json({ profile, section_labels: labels, versions: [] }),
      "PUT /api/sites/7/profile": () => json({ ...profile, version: 3, origin: "edit" }),
      "POST /api/sites/7/profile/build": () => json({ job_id: 9 }, 202),
      "GET /api/jobs/9": () => json({ id: 9, status: "running", progress: 0.4, message: "AI is reading the pages" }),
    });
    wrap(<Profile />);
    fireEvent.click(await screen.findByRole("button", { name: "Confirm Botox" }));
    await waitFor(() => expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ ops: [{ op: "confirm", section: "services", id: "ser-2" }] }));
    fireEvent.click(screen.getByRole("button", { name: "Build with AI" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/privacy settings allow/)).toBeInTheDocument();
    expect(calls.some((c) => c.url.endsWith("/profile/build"))).toBe(false);
    fireEvent.click(within(dialog).getByRole("button", { name: "Build with AI" }));
    await waitFor(() => expect(calls.find((c) => c.url.endsWith("/profile/build"))?.body).toEqual({ use_ai: true }));
  });

  it("offers a build when no profile exists", async () => {
    server({ "GET /api/sites/7/profile": () => json({ profile: null, section_labels: labels, versions: [] }) });
    wrap(<Profile />);
    expect(await screen.findByText("No profile yet")).toBeInTheDocument();
  });
});

describe("AI Providers: fallback and run log", () => {
  const provider = (id: string, label: string) => ({ id, label, user_configurable: true, configured: true, has_key: true, model: null, default_model: "m",
    suggested_models: [], docs_url: "", note: "", is_default: false });
  it("lists runs with provider, model, prompt version and validation; fallback starts off", async () => {
    const calls = server({
      "GET /api/ai/providers": () => json({ providers: [provider("openai", "OpenAI"), provider("groq", "Groq")], routes: { default: null, tasks: {} },
        tasks: { titles: "Title suggestions" }, notice: "Keys are yours." }),
      "GET /api/ai/fallbacks": () => json({ fallbacks: {}, note: "A fallback is used only when the routed provider fails." }),
      "PUT /api/ai/fallbacks/titles": (b) => json({ task: "titles", fallback: b }),
      "GET /api/ai/runs": () => json({ total: 2, items: [
        { run_uid: "a", task: "site_profile", provider: "groq", model: "llama", prompt_version: "site_profile/v1", status: "ok", error: null, duration_ms: 1500,
          fallback_of: "b", validation: { checks: { json_parses: true }, passed: true }, created_at: "2026-12-17T10:00:00" },
        { run_uid: "b", task: "site_profile", provider: "openai", model: "gpt-4o-mini", prompt_version: "site_profile/v1", status: "error", error: "down",
          duration_ms: 300, fallback_of: null, validation: { checks: {}, passed: false }, created_at: "2026-12-17T09:59:59" }] }),
      "GET /api/ai/providers/openai/models": () => json({ models: [] }), "GET /api/ai/providers/groq/models": () => json({ models: [] }),
    });
    wrap(<AiProviders />);
    expect(await screen.findByText("AI run log")).toBeInTheDocument();
    expect(await screen.findByText("groq:llama")).toBeInTheDocument();
    expect(screen.getAllByText("site_profile/v1").length).toBe(2);
    expect(screen.getByText("Valid")).toBeInTheDocument();
    expect(screen.getByText("Failed")).toBeInTheDocument();
    expect(screen.getByText("fallback")).toBeInTheDocument();
    const select = await screen.findByRole("combobox", { name: "Fallback for Title suggestions" });
    expect(select).toHaveValue("");
    fireEvent.change(select, { target: { value: "groq" } });
    await waitFor(() => expect(calls.find((c) => c.method === "PUT" && c.url.includes("/ai/fallbacks/titles"))?.body).toEqual({ provider: "groq", enabled: false }));
  });
});
