import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type React from "react";
import { RefreshCw, Search } from "lucide-react";
import { Badge, Button, Card, ErrorBox, Notice, Spinner } from "./ui";
import { api } from "../lib/api";
import { fmtDate } from "../lib/format";

type Missing = { what: string; detail?: string | null; fix?: string | null; where?: string | null; optional?: boolean; effect?: string };
type Area = { status: string; summary: string; missing: Missing[]; [k: string]: any };
type Status = { market: any; keyword_research: Area; competitor_discovery: Area; search_infrastructure: Area };
type EngineRow = { engine: string; status: string; results: number; reason: string | null; fix: string | null; ms: number };

const TONE: Record<string, string> = {
  ready: "green", ok: "green", running: "blue", limited: "amber", partial: "amber", degraded: "amber", not_checked: "gray", cooling_down: "amber",
  blocked: "red", failed: "red", failing: "red", not_configured: "red",
};
const LABEL: Record<string, string> = {
  ready: "Ready", ok: "Working", running: "Running", limited: "Limited", partial: "Partial", degraded: "Degraded", not_checked: "Not checked yet",
  cooling_down: "Paused", blocked: "Blocked", failed: "Failed", failing: "Failing", not_configured: "Not configured",
};
const ENGINE_LABEL: Record<string, string> = {
  working: "Working", no_results: "No results", captcha: "CAPTCHA (suspended)", rate_limited: "Rate limited", access_denied: "Access denied",
  suspended: "Suspended", timeout: "Timeout", network: "Unreachable", parse_error: "Unreadable answer", error: "Error",
};

function StatusBadge({ status }: { status: string }) {
  return <Badge tone={TONE[status] ?? "gray"}>{LABEL[status] ?? status}</Badge>;
}

function MissingList({ items, testId, columns }: { items?: Missing[]; testId: string; columns?: boolean }) {
  if (!Array.isArray(items) || !items.length) return null;
  return (
    <ul className={`mt-2 grid gap-1.5 text-xs ${columns ? "lg:grid-cols-2" : ""}`} data-testid={testId}>
      {items.map((m, i) => (
        <li key={`${m.what}-${i}`} className={`min-w-0 break-words ${columns ? "rounded-md border border-line bg-surface-2/60 px-2.5 py-1.5" : ""}`}>
          <b className={m.optional ? "text-fg-muted" : "text-amber-700 dark:text-amber-300"}>{m.optional ? "Optional: " : "Missing: "}{m.what}</b>
          {m.detail && <div className="text-fg-muted">{m.detail}</div>}
          {m.fix && <div className="text-fg">How to fix: {m.fix}</div>}
        </li>
      ))}
    </ul>
  );
}

// Status colours stay quiet: green works, amber is a temporary block (CAPTCHA, rate limit, suspension), gray is unavailable or
// answered nothing, red is reserved for real errors.
const ENGINE_TONE: Record<string, string> = {
  working: "green", captcha: "amber", rate_limited: "amber", suspended: "amber", access_denied: "amber",
  no_results: "gray", timeout: "gray", network: "gray", parse_error: "red", error: "red",
};
const COLS = "grid grid-cols-[minmax(0,1fr)_auto] gap-x-3 gap-y-0.5 sm:grid-cols-[minmax(6rem,8rem)_minmax(8.5rem,10rem)_minmax(4.5rem,6rem)_minmax(0,1fr)] sm:gap-y-0";

/** What each SearXNG engine did with a neutral test query: one compact row per engine on wide screens, stacked on narrow ones.
 * Long reasons and recovery steps wrap inside their cell and never widen the page. */
export function EngineTable({ rows }: { rows: EngineRow[] }) {
  return (
    <div className="mt-2 overflow-hidden rounded-lg border border-line text-xs" role="table" aria-label="Search engine check" data-testid="engine-table">
      <div className={`${COLS} hidden bg-surface-2 px-2.5 py-1.5 font-medium text-fg-muted sm:grid`} role="row">
        <span role="columnheader">Engine</span><span role="columnheader">Status</span><span role="columnheader">Results</span>
        <span role="columnheader">Explanation and how to recover</span>
      </div>
      {rows.map((r) => {
        const answered = r.status === "working" || r.status === "no_results";
        return (
          <div key={r.engine} className={`${COLS} border-t border-line px-2.5 py-1.5 [&:nth-child(2)]:border-t-0 sm:[&:nth-child(2)]:border-t`} role="row">
            <span role="cell" className="min-w-0 break-words font-medium text-fg">{r.engine}</span>
            <span role="cell" className="justify-self-end sm:justify-self-start"><Badge tone={ENGINE_TONE[r.status] ?? "gray"}>{ENGINE_LABEL[r.status] ?? r.status}</Badge></span>
            <span role="cell" className="col-span-2 text-fg-muted tabular-nums sm:col-span-1 sm:text-fg">
              <span className="sm:hidden">Results: </span>{answered ? r.results : "Not available"}
              {typeof r.ms === "number" && <span className="text-fg-subtle"> · {(r.ms / 1000).toFixed(1)} s</span>}
            </span>
            <span role="cell" className="col-span-2 min-w-0 break-words sm:col-span-1">
              {r.reason && <span className="block text-fg">{r.reason}</span>}
              {r.fix && <span className="block text-fg-muted">{r.fix}</span>}
              {!r.reason && !r.fix && <span className="text-fg-subtle">—</span>}
            </span>
          </div>
        );
      })}
    </div>
  );
}

function Fact({ label, children, tone }: { label: string; children: React.ReactNode; tone?: "good" | "warn" }) {
  return (
    <div className="min-w-0 bg-surface px-3 py-2">
      <dt className="text-[11px] font-medium uppercase tracking-wide text-fg-subtle">{label}</dt>
      <dd className={`mt-0.5 min-w-0 break-words text-[13px] font-medium ${tone === "good" ? "text-emerald-700 dark:text-emerald-400" : tone === "warn" ? "text-amber-700 dark:text-amber-300" : "text-fg"}`}>{children}</dd>
    </div>
  );
}

/** Keyword research, competitor discovery and the search infrastructure, each with its own status, what is missing and how to
 * resolve it. Retrying discovery never deletes earlier keyword, cluster or competitor data. */
export function ResearchStatus({ siteId }: { siteId: number }) {
  const qc = useQueryClient();
  const q = useQuery<Status>({ queryKey: ["research-status", siteId], queryFn: () => api.get(`/sites/${siteId}/research-status`),
    refetchInterval: (s) => (s.state.data?.competitor_discovery?.status === "running" ? 3000 : false) });
  const retry = useMutation({ mutationFn: () => api.post<any>(`/sites/${siteId}/competitors/refresh/preview`),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["research-status", siteId] }); } });
  const engines = useMutation({ mutationFn: () => api.get<any>("/serp/engines?test=true"),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["research-status", siteId] }) });
  if (q.isLoading) return <Spinner label="Checking research status…" />;
  if (q.error) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  const d = q.data;
  if (!d?.keyword_research || !d.competitor_discovery || !d.search_infrastructure) return null; // an older server: nothing to show
  const kw = d.keyword_research, cd = d.competitor_discovery, si = d.search_infrastructure;
  const check = engines.data?.check;
  // after an engine check its outcome is the freshest; otherwise what this server process has seen
  const working: string[] = check?.working ?? si.working_engines ?? [];
  const blocked: string[] = check?.blocked ?? si.blocked_engines ?? [];
  return (
    <div className="space-y-3" data-testid="research-status">
      <div className="grid gap-3 md:grid-cols-2">
        <Card title={<span className="flex flex-wrap items-center gap-2">Keyword research <StatusBadge status={kw.status} /></span>}>
          <p className="text-sm" data-testid="kw-summary">{kw.summary}</p>
          {d.market?.label && <p className="mt-1 break-words text-xs text-fg-muted">Target market: {d.market.label}</p>}
          {kw.metrics && <dl className="mt-2 grid gap-x-3 gap-y-0.5 text-xs sm:grid-cols-[auto_minmax(0,1fr)]" data-testid="kw-metrics">
            <dt className="text-fg-subtle">Search volume</dt><dd className="min-w-0 break-words text-fg-muted">{kw.metrics.search_volume}</dd>
            <dt className="text-fg-subtle">Difficulty</dt><dd className="min-w-0 break-words text-fg-muted">{kw.metrics.difficulty}</dd>
            <dt className="text-fg-subtle">Impressions</dt><dd className="min-w-0 break-words text-fg-muted">{kw.metrics.impressions}</dd></dl>}
          <MissingList items={kw.missing} testId="kw-missing" />
        </Card>
        <Card title={<span className="flex flex-wrap items-center gap-2">Competitor discovery <StatusBadge status={cd.status} /></span>}
          actions={<Button size="sm" icon={<RefreshCw className="h-3.5 w-3.5" />} disabled={!cd.can_retry} loading={retry.isPending} onClick={() => retry.mutate()}
            title={cd.can_retry ? "Run competitor discovery again" : "Fix the missing items first"}>{cd.last_run ? "Retry discovery" : "Run discovery"}</Button>}>
          <p className="text-sm" data-testid="cd-summary">{cd.summary}</p>
          {cd.outcome?.label && <p className="mt-1 break-words text-xs text-fg-muted" data-testid="cd-last-run">Last run{cd.last_run?.finished_at || cd.last_run?.created_at ? ` (${fmtDate(cd.last_run.finished_at ?? cd.last_run.created_at)})` : ""}: {cd.outcome.label}</p>}
          <p className="mt-1 text-xs text-fg-muted">Active competitors kept: {cd.active_competitors}</p>
          <MissingList items={cd.missing} testId="cd-missing" />
          {retry.isSuccess && <div className="mt-2"><Notice tone="success">Discovery preview started. Nothing is saved until you review and apply the proposed changes on the Competitors page.</Notice></div>}
          {retry.error && <ErrorBox error={retry.error} />}
        </Card>
      </div>
      <Card title={<span className="flex flex-wrap items-center gap-2">Search infrastructure <StatusBadge status={si.status} /></span>}
        actions={si.provider === "searxng" ? <Button size="sm" icon={<Search className="h-3.5 w-3.5" />} loading={engines.isPending} onClick={() => engines.mutate()}>Check each engine</Button> : undefined}>
        <p className="text-sm" data-testid="si-summary">{si.summary}</p>
        <dl className="mt-2 grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-line bg-line lg:grid-cols-4" data-testid="si-overview">
          <Fact label="Status" tone={si.status === "ok" ? "good" : ["degraded", "cooling_down", "failing", "not_configured"].includes(si.status) ? "warn" : undefined}>{LABEL[si.status] ?? si.status}</Fact>
          <Fact label="Endpoint">{si.url ? <span className="break-all font-normal">{si.url}</span> : <span className="font-normal text-fg-muted">{si.label ?? "Not configured"}</span>}</Fact>
          <Fact label="Working engines" tone={working.length ? "good" : undefined}>{working.length}
            {working.length > 0 && <span className="block break-words text-xs font-normal text-fg-muted">{working.join(", ")}</span>}</Fact>
          <Fact label="Blocked engines" tone={blocked.length ? "warn" : undefined}>{blocked.length}
            {blocked.length > 0 && <span className="block break-words text-xs font-normal text-fg-muted">{blocked.join(", ")}</span>}</Fact>
        </dl>
        {si.label && <p className="mt-1.5 text-[11px] text-fg-subtle">{si.label}</p>}
        <MissingList items={si.missing} testId="si-missing" columns />
        {engines.error && <ErrorBox error={engines.error} />}
        {check?.error && <div className="mt-2"><Notice tone="warn">{check.error}</Notice></div>}
        {check?.engines?.length > 0 && <div className="mt-3">
          <p className="text-xs font-medium text-fg" data-testid="engine-summary">{check.summary}</p>
          <EngineTable rows={check.engines} /></div>}
      </Card>
    </div>
  );
}
