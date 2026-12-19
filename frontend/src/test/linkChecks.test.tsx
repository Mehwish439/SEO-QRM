import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { kindOf, LinkChecks, LinkHealth } from "../components/linkChecks";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
function mount(ui: JSX.Element) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });

const link = (o: any) => ({ id: 1, source_url: "https://demo.test/blog/post/", source_page_id: 2, target_url: "https://demo.test/gone/", anchor: "Old page", nofollow: false, internal: true,
  status: 404, error: null, category: "broken", category_label: "Broken (404/410)", explanation: "Confirmed: the server says this page does not exist.",
  final_url: "https://demo.test/gone/", redirect_chain: [], checked_at: "2026-12-09T10:00:00", check_method: "GET", ...o });

describe("kindOf", () => {
  it("separates confirmed problems from unclear results", () => {
    expect(kindOf("broken")).toBe("Genuinely broken");
    expect(kindOf("redirect_loop")).toBe("Genuinely broken");
    expect(kindOf("redirected")).toBe("Redirect that could be updated");
    expect(kindOf("server_error")).toBe("Possibly temporary");
    expect(kindOf("timeout")).toBe("Possibly temporary");
    expect(kindOf("rate_limited")).toBe("Possibly temporary");
    expect(kindOf("blocked_by_robots")).toBe("Not checked");
    expect(kindOf(null)).toBe("Not checked");
    expect(kindOf("working")).toBe("Works");
  });
});

describe("LinkChecks", () => {
  it("shows source, destination, evidence, and rechecks a link", async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    let fixed = false;
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url: String(url), init });
      if (String(url).includes("/links/recheck")) {
        fixed = true;
        return json({ url: "https://demo.test/gone/", status: 200, category: "working", label: "Working", explanation: "The link works.", site_score: 90 });
      }
      return json({ total: 2, page: 1, per_page: 50, categories: {}, items: fixed ? [] : [
        link({}),
        link({ id: 2, target_url: "https://demo.test/old/", status: 301, category: "redirected", category_label: "Redirected", explanation: "Works through a redirect.",
          final_url: "https://demo.test/new/", redirect_chain: ["https://demo.test/new/"] }),
      ] });
    }));
    mount(<LinkChecks crawlId={3} ruleId="broken_internal_link" base="https://demo.test/" />);
    await screen.findByText("Links and evidence");
    expect(calls[0].url).toContain("/crawls/3/links");
    expect(calls[0].url).toContain("kind=broken");
    expect(calls[0].url).toContain("internal=true");
    const rows = screen.getAllByRole("row");
    const first = within(rows[1]);
    expect(first.getByText("Broken (404/410)")).toBeInTheDocument();
    expect(first.getByText("Genuinely broken")).toBeInTheDocument();
    expect(first.getByText(/Old page/)).toBeInTheDocument();
    expect(first.getByText(/Confirmed: the server/)).toBeInTheDocument();
    expect(first.getByText("Checked with GET")).toBeInTheDocument();
    expect(within(rows[2]).getByText("Redirect that could be updated")).toBeInTheDocument();
    expect(within(rows[2]).getByText("Redirects:")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Recheck https://demo.test/gone/" }));
    expect(await screen.findByRole("status")).toHaveTextContent("The link works.");
    const post = calls.find((c) => c.url.includes("/links/recheck"))!;
    expect(post.init?.method).toBe("POST");
    expect(JSON.parse(String(post.init?.body))).toEqual({ url: "https://demo.test/gone/" });
    await waitFor(() => expect(screen.getByText("No links")).toBeInTheDocument());
  });

  it("warns that an old crawl's links were never verified", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ total: 1, page: 1, per_page: 50, categories: {}, items: [link({ category: null, category_label: null, explanation: null, checked_at: null, check_method: null })] })));
    mount(<LinkChecks crawlId={3} ruleId="broken_internal_link" />);
    expect(await screen.findByText(/made before link verification existed/)).toBeInTheDocument();
    expect(screen.getByText("Not checked")).toBeInTheDocument();
  });

  it("renders nothing for rules that are not about links", () => {
    const f = vi.fn();
    vi.stubGlobal("fetch", f);
    const { container } = mount(<LinkChecks crawlId={3} ruleId="missing_title" />);
    expect(container).toBeEmptyDOMElement();
    expect(f).not.toHaveBeenCalled();
  });
});

describe("LinkHealth", () => {
  it("shows the seven classes; blocked, timeout and server errors are never counted as broken", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ total: 0, items: [], excluded_false_positive: 2, categories: {
      working: { count: 120, label: "Working" }, redirected: { count: 4, label: "Redirected" }, broken: { count: 11, label: "Broken" },
      access_restricted: { count: 5, label: "403" }, rate_limited: { count: 1, label: "429" }, timeout: { count: 2, label: "Timeout" },
      server_error: { count: 1, label: "Server error" }, connection_failed: { count: 3, label: "Connection" }, blocked_by_robots: { count: 3, label: "Blocked" } } })));
    const onOpen = vi.fn();
    mount(<LinkHealth crawlId={3} onOpen={onOpen} />);
    const tile = async (name: string) => (await screen.findByText(name)).closest("button")!;
    expect(await tile("Broken (verified 404/410)")).toHaveTextContent("11");
    expect(await tile("Blocked")).toHaveTextContent("9"); // 403 + 429 + robots.txt
    expect(await tile("Timeout")).toHaveTextContent("2");
    expect(await tile("Server error (5xx)")).toHaveTextContent("1");
    expect(await tile("Needs verification")).toHaveTextContent("3");
    expect(await tile("Redirected")).toHaveTextContent("4");
    expect(await tile("Excluded by you")).toHaveTextContent("2");
    fireEvent.click(await tile("Timeout"));
    expect(onOpen).toHaveBeenCalledWith("link_unverified");
    fireEvent.click(await tile("Broken (verified 404/410)"));
    expect(onOpen).toHaveBeenCalledWith("broken_internal_link");
    expect((await tile("Working"))).toBeDisabled();
  });
});

describe("False positives", () => {
  it("records a false positive with a note and the evidence, then lists the decision", async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    let decided = false;
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url: String(url), init });
      if (String(url).includes("/links/false-positive")) {
        decided = true;
        return json({ decision: { id: 1, active: true }, site_score: 91 });
      }
      return json({ total: 1, page: 1, per_page: 50, categories: {}, items: [link({ category: "access_restricted", category_label: "Access restricted (401/403)", status: 403,
        verification_class: "blocked", verification_label: "Blocked", explanation: "The server refused the crawler (401/403).",
        decision: decided ? { id: 1, active: true, decided_at: "2026-12-10T09:00:00", note: "Opens in my browser" } : null })] });
    }));
    mount(<LinkChecks crawlId={3} ruleId="link_unverified" />);
    await screen.findByText("Links and evidence");
    const row = within(screen.getAllByRole("row")[1]);
    expect(row.getByText("Blocked")).toBeInTheDocument();
    expect(row.getByText("Possibly temporary")).toBeInTheDocument();
    expect(row.getByText("Technical reason")).toBeInTheDocument();
    expect(row.getByText("Request method")).toBeInTheDocument();
    expect(row.getByRole("link", { name: "Open https://demo.test/gone/" })).toHaveAttribute("target", "_blank");

    fireEvent.click(row.getByRole("button", { name: "Mark false positive https://demo.test/gone/" }));
    const dialog = await screen.findByRole("dialog", { name: "Mark as a false positive" });
    expect(within(dialog).getByText(/403/)).toBeInTheDocument(); // the evidence the decision is based on
    fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: "Opens in my browser" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Exclude from the audit" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const post = calls.find((c) => c.url.includes("/links/false-positive"))!;
    expect(post.init?.method).toBe("POST");
    expect(JSON.parse(String(post.init?.body))).toEqual({ url: "https://demo.test/gone/", note: "Opens in my browser" });
    expect(await screen.findByText(/False positive: verified by you/)).toBeInTheDocument();
    expect(screen.getByText("Note: Opens in my browser")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Withdraw false positive https://demo.test/gone/" })).toBeInTheDocument();
  });

  it("offers no false-positive action for working links", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ total: 1, page: 1, per_page: 50, categories: {}, items: [link({ category: "redirected", status: 301, category_label: "Redirected (works)" })] })));
    mount(<LinkChecks crawlId={3} ruleId="link_to_redirect" />);
    await screen.findByText("Links and evidence");
    expect(screen.queryByRole("button", { name: /Mark false positive/ })).toBeNull();
  });
});

describe("IssueDetails verification", () => {
  it("says how a failing page was re-checked instead of printing raw data", async () => {
    const { IssueDetails } = await import("../pages/IssueDetail");
    render(<IssueDetails details={{ category: "timeout", verification: { first_attempt: { status: null, error: "timeout", at: "2026-12-10T08:00:00" },
      rechecked_at: null, recheck: "not re-checked: verification time limit reached", result: "timeout" } }} />);
    expect(screen.getByText("first attempt")).toBeInTheDocument();
    expect(screen.getByText("not re-checked: verification time limit reached")).toBeInTheDocument();
    expect(screen.queryByText(/\[object Object\]/)).toBeNull();
  });
});
