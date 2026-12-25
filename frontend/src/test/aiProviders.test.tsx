import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import AiProviders from "../pages/AiProviders";

const listing = {
  notice: "Keys are encrypted.",
  tasks: { titles: "Title suggestions" },
  routes: { default: null, tasks: {} },
  providers: [
    { id: "openai", label: "OpenAI", user_configurable: true, configured: true, has_key: true, model: "gpt-4o-mini", default_model: "gpt-4o-mini", suggested_models: [], docs_url: "https://x.test", note: "", is_default: false },
    { id: "groq", label: "Groq", user_configurable: true, configured: false, has_key: false, model: null, default_model: "llama", suggested_models: [], docs_url: "https://x.test", note: "", is_default: false },
    { id: "ollama", label: "Ollama (local)", user_configurable: false, configured: false, has_key: false, model: null, default_model: "llama3.1", suggested_models: [], docs_url: "https://x.test", note: "", is_default: false },
  ],
};

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><AiProviders /></QueryClientProvider>);
}

afterEach(() => { vi.restoreAllMocks(); localStorage.clear(); });

describe("AiProviders page", () => {
  it("lists providers without ever showing a stored key and sends a new key to the API", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => new Response(JSON.stringify(init?.method === "PUT" ? listing.providers[1] : listing), { status: 200, headers: { "content-type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    renderPage();
    expect((await screen.findAllByText("OpenAI")).length).toBeGreaterThan(0);
    expect(screen.getAllByText("Groq").length).toBeGreaterThan(0);
    expect(screen.getByText(/managed by an administrator/i)).toBeInTheDocument();
    const keyInputs = screen.getAllByPlaceholderText(/API key|•/);
    expect(keyInputs.every((i) => (i as HTMLInputElement).type === "password")).toBe(true);
    expect((keyInputs[0] as HTMLInputElement).value).toBe("");
    fireEvent.change(screen.getByPlaceholderText("Paste your API key"), { target: { value: "gsk_example_key_123" } });
    expect(screen.getByRole("button", { name: "Update" })).toBeInTheDocument(); // OpenAI already has a key: Update, never shown
    fireEvent.click(screen.getByRole("button", { name: "Save" })); // Groq has no key yet
    await waitFor(() => expect(fetchMock.mock.calls.some(([u, i]) => u === "/api/ai/providers/groq" && (i as RequestInit).method === "PUT")).toBe(true));
    const put = fetchMock.mock.calls.find(([, i]) => (i as RequestInit)?.method === "PUT")!;
    expect(JSON.parse((put[1] as RequestInit).body as string).api_key).toBe("gsk_example_key_123");
  });

  it("shows Anthropic Claude like every other provider: status, key state, model, cost note and a failed test", async () => {
    const claude = { id: "anthropic", label: "Anthropic Claude", user_configurable: true, configured: true, has_key: true, model: "claude-opus-5-5",
      default_model: "claude-opus-5-5", suggested_models: ["claude-opus-5-5"], docs_url: "https://console.anthropic.com", note: "Paid API: every request is billed by Anthropic.", is_default: true };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (String(url).includes("/anthropic/test")) return new Response(JSON.stringify({ ok: false, message: "Anthropic Claude rejected the API key (HTTP 401).", models: [] }), { status: 200, headers: { "content-type": "application/json" } });
      return new Response(JSON.stringify({ ...listing, providers: [claude] }), { status: 200, headers: { "content-type": "application/json" } });
    }));
    renderPage();
    const summary = await screen.findByTestId("provider-summary-anthropic");
    expect(summary.textContent).toContain("Stored, encrypted (never shown)");
    expect(summary.textContent).toContain("claude-opus-5-5");
    expect(summary.textContent).toContain("Default provider for AI tasks");
    expect(screen.getByText(/billed by Anthropic/)).toBeInTheDocument();
    expect(await screen.findByText("Connection failed")).toBeInTheDocument();
    for (const name of ["Update", "Test connection", "Remove key"]) expect(screen.getByRole("button", { name })).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/sk-ant-/);
  });

  const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
  const groqKeyed = { id: "groq", label: "Groq", user_configurable: true, configured: true, has_key: true, model: "openai/gpt-oss-120b", model_in_use: "openai/gpt-oss-120b",
    default_model: "llama", suggested_models: [], docs_url: "https://x.test", note: "", is_default: true, health: null };
  const health = (over: object) => ({ status: "unknown", model: "openai/gpt-oss-120b", connection: { ok: null, tested_at: null }, generation: { ok: null, checked_at: null },
    last_ok_at: null, last_error: null, error_kind: null, rate_limit: null, limits: null, blocked: null, ...over });

  it("clears the old result when a new key is saved and automatically tests the saved key, including generation", async () => {
    const tests: unknown[] = [];
    let saved = false;
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      if (String(url).includes("/groq/test")) {
        const body = JSON.parse(String(init?.body ?? "{}"));
        tests.push(body);
        if (!saved) return json({ ok: false, message: "Groq rejected the API key (HTTP 401).", models: [] }); // the old key
        return json({ ok: true, message: "Connected to Groq.", models: ["openai/gpt-oss-120b"], model: "openai/gpt-oss-120b",
          generation: { ok: true, model: "openai/gpt-oss-120b", message: "OK" },
          health: health({ status: "ok", connection: { ok: true, tested_at: "2026-12-22T10:00:00+00:00" }, generation: { ok: true, checked_at: "2026-12-22T10:00:00+00:00" } }) });
      }
      if (init?.method === "PUT") { saved = true; return json(groqKeyed); }
      if (String(url).includes("/ai/fallbacks")) return json({ fallbacks: {}, note: "" });
      return json({ ...listing, providers: [groqKeyed] });
    }));
    renderPage();
    expect(await screen.findByText("Connection failed")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Test connection" }));
    expect(await screen.findByText("Groq rejected the API key (HTTP 401).")).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText("••••••••••••"), { target: { value: "gsk_new_key_0123456789" } });
    expect(screen.queryByText("Groq rejected the API key (HTTP 401).")).toBeNull(); // typing a new key hides the old key's result at once
    fireEvent.click(screen.getByRole("button", { name: "Update" }));
    expect(await screen.findByText("Connected · generation working")).toBeInTheDocument();
    const auto = tests[tests.length - 1] as { api_key?: string; generate?: boolean };
    expect(auto.generate).toBe(true);
    expect(auto.api_key).toBeUndefined(); // the saved key is tested; the key is never sent back from the browser twice
    expect(screen.queryByText("Groq rejected the API key (HTTP 401).")).toBeNull();
    expect(screen.getByTestId("model-in-use-groq").textContent).toBe("openai/gpt-oss-120b");
    expect(screen.getByTestId("generation-groq").textContent).toContain("Working");
    expect(document.body.textContent).not.toContain("gsk_new_key_0123456789");
  });

  it("shows a working connection with exhausted generation quota as rate limited, with the quota category and reset time", async () => {
    const limited = { ...groqKeyed, health: health({ status: "rate_limited", connection: { ok: true, tested_at: "2026-12-22T10:00:00+00:00" }, generation: { ok: false, checked_at: "2026-12-22T10:00:00+00:00" },
      rate_limit: { category: "tokens per day", retry_after_seconds: 1764, reset_at: "2026-12-22T10:29:24+00:00", quota_exhausted: true, reset_known: true },
      blocked: { reason: "rate_limited", until: "2026-12-22T10:29:24+00:00", message: "it is rate limited" } }) };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (String(url).includes("/groq/test")) return json({ ok: true, message: "Connected to Groq.", models: ["openai/gpt-oss-120b"] });
      if (String(url).includes("/ai/fallbacks")) return json({ fallbacks: {}, note: "" });
      return json({ ...listing, providers: [limited] });
    }));
    renderPage();
    expect(await screen.findByText("Rate limited")).toBeInTheDocument();
    const rate = screen.getByTestId("rate-limit-groq").textContent ?? "";
    expect(rate).toContain("tokens per day limit quota exhausted");
    expect(rate).toContain("resets");
    expect(screen.queryByText("Connected · generation working")).toBeNull();
  });

  it("explains which fallbacks are really used and flags tasks whose fallback is the same provider", async () => {
    const gemini = { ...groqKeyed, id: "gemini", label: "Google Gemini", model: "gemini-3.5-flash", model_in_use: "gemini-3.5-flash", is_default: false };
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (String(url).includes("/test")) return json({ ok: true, message: "Connected.", models: [] });
      if (String(url).includes("/ai/fallbacks") && init?.method === "PUT") return json({ task: "*", fallback: {} });
      if (String(url).includes("/ai/fallbacks")) return json({ fallbacks: { titles: { provider: "groq", model: null, enabled: true } }, note: "", default_task: "*",
        review: [{ task: "seo", label: { label: "SEO advice", needs: "site", instruction: "x" }, primary: { provider: "groq", model: null }, fallbacks: [], state: "no_fallback", note: null },
          { task: "titles", label: "Title suggestions", primary: { provider: "groq", model: "openai/gpt-oss-120b" }, fallbacks: [], state: "misconfigured",
          note: "The fallback for Title suggestions (Groq) is the same provider and account as the task's route, so it cannot help when that provider is rate limited or rejects the key; it is skipped." }] });
      return json({ ...listing, providers: [groqKeyed, gemini] });
    });
    vi.stubGlobal("fetch", fetchMock);
    renderPage();
    const review = await screen.findByTestId("fallback-review");
    expect(review.textContent).toContain("fallback skipped");
    expect(review.textContent).toContain("same provider and account");
    expect(screen.getByText(/2 of 2 tasks have no usable fallback/)).toBeInTheDocument();
    expect(review.textContent).toContain("SEO advice"); // a task definition object as label is shown by its label, never crashes the page
    fireEvent.change(screen.getByLabelText("Fallback for all tasks"), { target: { value: "gemini" } });
    await waitFor(() => expect(fetchMock.mock.calls.some(([u, i]) => String(u).endsWith("/ai/fallbacks/*") && (i as RequestInit)?.method === "PUT")).toBe(true));
    const put = fetchMock.mock.calls.find(([u, i]) => String(u).endsWith("/ai/fallbacks/*") && (i as RequestInit)?.method === "PUT")!;
    expect(JSON.parse((put[1] as RequestInit).body as string)).toEqual({ provider: "gemini", enabled: true });
  });
});
