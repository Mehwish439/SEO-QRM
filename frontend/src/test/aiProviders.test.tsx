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
});
