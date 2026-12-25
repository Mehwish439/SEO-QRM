import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { BriefTab, DraftsTab, GenerateTab, LinksTab, OptimizeTab } from "../components/contentStudio";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const wrap = (ui: JSX.Element) => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);

/** fetch mock routed by "METHOD path" (path without /api and query). */
function routes(table: Record<string, (body: any) => Response>) {
  const calls: { key: string; body: any }[] = [];
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://localhost");
    const key = `${(init?.method ?? "GET").toUpperCase()} ${url.pathname.replace(/^\/api/, "")}`;
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ key, body });
    const h = table[key];
    return h ? h(body) : json({ detail: `unmocked ${key}` }, 404);
  });
  vi.stubGlobal("fetch", fn);
  return calls;
}

const sources = (o: any = {}) => ({ crawl_id: 3, pages: 12, keyword: null, counts: {}, services: ["Web Design"], products: [], locations: ["Springfield"], missing: ["Search Console: not connected."],
  content_types: { service_page: { label: "Service page", blockers: [] }, product_description: { label: "Product description", blockers: ["No products are recorded for this business (Business Profile): a product description cannot be written without one."] },
    blog_article: { label: "Blog", blockers: [] }, landing_page: { label: "Landing", blockers: [] }, location_page: { label: "Location", blockers: [] } }, ...o });
const quality = { verdict: "review", verdict_label: "Ready for human review.", counts: { pass: 1, warn: 1, fail: 0 }, note: "Editorial checks only: passing them does not guarantee rankings, traffic or results.",
  checks: [{ id: "unsupported", label: "Unsupported factual claims", status: "warn", detail: "Not in the project evidence: 340", fix: "Verify each one." },
           { id: "intent", label: "Search intent fit", status: "pass", detail: "Commercial intent.", fix: "" }] };

describe("Content Studio (Stage 4)", () => {
  it("generates a draft and shows the preview, quality checks, AI provider and facts to verify", async () => {
    const calls = routes({
      "GET /sites/1/content/sources": () => json(sources()),
      "POST /sites/1/content/generate": () => json({ change: { id: 9, url: "https://a.com/web-design-services/" }, content: "# Web Design\n\nWe plan the pages.",
        draft: {}, quality, evidence: [{ id: "S1", text: "Web Design", source: "Business Profile (verified)" }], missing: [], notes: [],
        ai: { provider: "groq", model: "llama", prompt_version: "content_generation/v1", usage: { prompt_tokens: 1200, completion_tokens: 800 } },
        numbers_to_verify: ["340"], names_to_verify: [], placeholders: ["[PLACEHOLDER: prices]"] }, 201),
    });
    wrap(<GenerateTab siteId={1} />);
    await screen.findByTestId("evidence-panel");
    fireEvent.change(screen.getByLabelText("Target keyword"), { target: { value: "web design services" } });
    fireEvent.click(screen.getByText("Generate"));
    expect((await screen.findByTestId("draft-preview")).textContent).toContain("We plan the pages.");
    expect(screen.getByTestId("ai-meta").textContent).toContain("groq:llama");
    expect(screen.getByTestId("ai-meta").textContent).toContain("1,200 in / 800 out tokens");
    expect(screen.getByTestId("quality-panel").textContent).toContain("does not guarantee rankings");
    expect(screen.getByTestId("verify-lists").textContent).toContain("340");
    expect(screen.getByTestId("verify-lists").textContent).toContain("[PLACEHOLDER: prices]");
    expect(calls.find((c) => c.key === "POST /sites/1/content/generate")?.body).toMatchObject({ content_type: "service_page", keyword: "web design services" });
  });

  it("disables generation when the evidence is too thin and lists the server's blockers", async () => {
    routes({
      "GET /sites/1/content/sources": () => json(sources()),
      "POST /sites/1/content/generate": () => json({ detail: { message: "Not enough project evidence", blockers: ["No location evidence: the Business Profile records no location."] } }, 422),
    });
    wrap(<GenerateTab siteId={1} />);
    await screen.findByTestId("evidence-panel");
    fireEvent.change(screen.getByLabelText("Content type"), { target: { value: "product_description" } });
    expect(await screen.findByText(/No products are recorded/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Target keyword"), { target: { value: "care plan" } });
    expect((screen.getByText("Generate").closest("button") as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Content type"), { target: { value: "location_page" } });
    fireEvent.click(screen.getByText("Generate"));
    expect((await screen.findByTestId("studio-blockers")).textContent).toContain("No location evidence");
  });

  it("shows a provider failure instead of any generated text", async () => {
    routes({
      "GET /sites/1/content/sources": () => json(sources()),
      "POST /sites/1/content/generate": () => json({ detail: "Groq is rate limited until 14:00 UTC" }, 429),
    });
    wrap(<GenerateTab siteId={1} />);
    await screen.findByTestId("evidence-panel");
    fireEvent.change(screen.getByLabelText("Target keyword"), { target: { value: "web design" } });
    fireEvent.click(screen.getByText("Generate"));
    expect(await screen.findByText(/Groq is rate limited/)).toBeTruthy();
    expect(screen.queryByTestId("draft-preview")).toBeNull();
  });

  it("shows the original and proposed page side by side with a reason for each change", async () => {
    routes({ "POST /sites/1/content/optimize-page": () => json({
      keyword: { keyword: "web design services", intent_label: "Commercial", intent_source: "keyword research" }, ai: { provider: "openai", model: "gpt", usage: {} },
      comparison: [{ change_id: 5, element: "title", label: "SEO title", current: "Web Design | Brightside", proposed: "Web Design Services | Brightside", reason: "Matches the search.", evidence: ["K"] },
                   { change_id: 6, element: "section", label: "Missing section", current: null, proposed: "## Maintenance\n\nText", reason: "Competitors cover it.", evidence: ["C1"] }],
      assessment: { keyword_coverage: "Missing from the title.", intent_alignment: "Add a call to action.", clarity: null, structure: [], internal_links: [] },
      quality, internal_links: { incoming: [], outgoing: [], note: "Suggestions only: nothing is inserted." }, changes: [], dropped: [] }, 201) });
    wrap(<OptimizeTab siteId={1} />);
    fireEvent.change(screen.getByLabelText("Page URL"), { target: { value: "https://a.com/web-design/" } });
    fireEvent.click(screen.getByText("Analyse and propose"));
    const sbs = await screen.findByTestId("side-by-side");
    expect(sbs.textContent).toContain("Web Design | Brightside");
    expect(sbs.textContent).toContain("Services");
    expect(screen.getByTestId("reasons").textContent).toContain("Matches the search.");
    expect(screen.getByTestId("reasons").textContent).toContain("Competitors cover it.");
    expect(screen.getByText(/Clarity and usefulness/).parentElement?.textContent).toContain("Not available");
  });

  it("builds a brief from data and shows an AI failure clearly", async () => {
    routes({ "POST /sites/1/content/briefs": () => json({ markdown: "# Content brief", brief: {
      title: "Web Design Services", content_type: "Service page", content_type_reason: "Commercial intent", search_intent: "Commercial (keyword research)",
      supporting_keywords: ["website design cost"], h1: "Web Design Services", outline: [{ h2: "Process", h3: [] }], questions: [], questions_note: "No question searches were recorded.",
      competitor_gaps: [{ competitor: "rival.com", page: "https://rival.com/web/", gap: "Topics: Process" }], competitor_insights: [],
      internal_links: [{ from: "this page", to: "https://a.com/contact/", anchor: "Contact us", why: "next step" }], facts_to_confirm: [],
      note: "Built from project data (no AI).", ai: { status: "failed", error: "The AI provider failed: Gemini daily limit reached." } } }) });
    wrap(<BriefTab siteId={1} />);
    fireEvent.change(screen.getByLabelText("Brief keyword"), { target: { value: "web design services" } });
    fireEvent.click(screen.getByText("Create brief"));
    const b = await screen.findByTestId("brief");
    expect(b.textContent).toContain("Process");
    expect(b.textContent).toContain("rival.com");
    expect(b.textContent).toContain("website design cost");
    expect(screen.getByTestId("brief-ai-error").textContent).toContain("Gemini daily limit reached");
  });

  it("lists internal link suggestions with source, destination, anchor and reason", async () => {
    routes({ "POST /sites/1/content/internal-links": () => json({ note: "Suggestions only: nothing is inserted.",
      incoming: [{ source: "https://a.com/pricing/", destination: "https://a.com/web-design/", anchor: "web design", reason: "Same topic (web, design)." }], outgoing: [] }) });
    wrap(<LinksTab siteId={1} />);
    fireEvent.change(screen.getByLabelText("Links page URL"), { target: { value: "https://a.com/web-design/" } });
    fireEvent.click(screen.getByText("Find links"));
    const t = await screen.findByTestId("link-tables");
    expect(t.textContent).toContain("https://a.com/pricing/");
    expect(t.textContent).toContain("“web design”");
    expect(t.textContent).toContain("Same topic");
    expect(t.textContent).toContain("unrelated pages are never suggested");
  });

  it("only allows a WordPress draft after approval and says publishing is done in WordPress admin", async () => {
    const base = { url: "https://a.com/x/", element: "service_page", element_label: "Service page (new)", target_query: "web design", details: { keyword: { keyword: "web design" }, quality } };
    let items: any[] = [{ ...base, id: 1, status: "suggested", approval_valid: false }, { ...base, id: 2, status: "approved", approval_valid: true }];
    const calls = routes({
      "GET /sites/1/content/drafts": () => json({ items }),
      "POST /changes/2/wordpress-draft": () => {
        items = [items[0], { ...items[1], details: { ...base.details, wp_draft: { wp_id: 101, status: "draft", verified: true, edit_url: "https://a.com/wp-admin/post.php?post=101&action=edit" } } }];
        return json({ created: true, draft: items[1].details.wp_draft }, 201);
      },
    });
    wrap(<DraftsTab siteId={1} />);
    const rows = await screen.findAllByTestId("draft-row");
    const btn = (i: number) => rows[i].querySelector("button[title]") as HTMLButtonElement;
    expect(btn(0).disabled).toBe(true);
    expect(rows[0].textContent).toContain("only after you approve");
    expect(btn(1).disabled).toBe(false);
    fireEvent.click(btn(1));
    const info = await screen.findByTestId("wp-draft-info");
    expect(info.textContent).toContain("never publishes new content");
    expect(info.querySelector("a")?.getAttribute("href")).toContain("wp-admin/post.php?post=101");
    expect(calls.filter((c) => c.key.includes("wordpress-draft"))).toHaveLength(1);
    expect(calls.find((c) => c.key.includes("wordpress-draft"))?.body).toEqual({ wp_type: "page" });
  });
});
