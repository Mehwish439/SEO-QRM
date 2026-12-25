import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw, Sparkles, Target } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { EvidenceList, ScoreDetail, STATUS_LABEL, StrategyDrawer, STATUS_TONE, type Opportunity, type Strategy } from "../components/strategyDetail";
import {
  Badge, BadgeList, Button, Card, Delta, Details, EmptyState, ErrorBox, FilterBar, Input, Notice, PageHeader, PriorityIndicator, ProgressBar,
  SearchInput, Select, Spinner, StatStrip, Tabs, Url,
} from "../components/ui";
import { api } from "../lib/api";
import { useJob, useSite } from "../lib/context";

const NA = "Not available";
const n = (v: number | null | undefined) => (v === null || v === undefined ? NA : v.toLocaleString());
const day = (v?: string | null) => (v ? String(v).slice(0, 10) : NA);
const SOURCE_TONE: Record<string, string> = { available: "green", no_data: "gray", unavailable: "amber" };
const SOURCE_LABEL: Record<string, string> = { available: "Available", no_data: "No data", unavailable: "Unavailable" };

function OpportunityRow({ o, covered, onOpen }: { o: Opportunity; covered?: number[]; onOpen: (id: number) => void }) {
  return (
    <li className="rounded-lg border border-line bg-surface" data-testid="opportunity">
      <Details className="px-3 py-2" summary={
        <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-1">
          <PriorityIndicator priority={o.priority} />
          <span className="min-w-0 flex-1 break-words text-[13px] font-medium text-fg">{o.title}</span>
          <Badge tone="gray">{o.category_label}</Badge>
          <span className="text-[11px] tabular-nums text-fg-subtle" title="QRM priority score (0-100)">Score {o.score}</span>
          {covered?.length ? <Badge tone="green">Has a strategy</Badge> : null}
        </span>}>
        <div className="mt-2 space-y-2.5">
          <p className="break-words text-xs text-fg">{o.problem}</p>
          <EvidenceList items={o.evidence} />
          {o.urls.length > 0 && <div className="space-y-0.5 text-xs">{o.urls.slice(0, 6).map((u) => <div key={u} className="min-w-0 break-all"><Url href={u} /></div>)}</div>}
          {o.keywords.length > 0 && <BadgeList items={o.keywords} max={8} />}
          <ScoreDetail components={o.score_detail} why={o.why_priority} />
          {o.suggested_steps.length > 0 && <div className="text-xs"><p className="font-medium text-fg">Suggested by the data</p>
            <ul className="list-disc pl-4 text-fg-muted">{o.suggested_steps.map((s) => <li key={s} className="break-words">{s}</li>)}</ul></div>}
          {o.dependencies.length > 0 && <p className="break-words text-xs text-amber-700 dark:text-amber-300">Depends on: {o.dependencies.join(" · ")}</p>}
          {covered?.length ? <p className="text-xs text-fg-muted">Strategy {covered.map((id) => <button key={id} className="mr-1 text-tint-700 underline dark:text-tint-300" onClick={() => onOpen(id)}>#{id}</button>)}</p> : null}
        </div>
      </Details>
    </li>
  );
}

function GenerateCard({ siteId, status, onStarted, job }: { siteId: number; status: any; onStarted: (id: number) => void; job: any }) {
  const qc = useQueryClient();
  const gen = useMutation({ mutationFn: () => api.post<{ job_id: number }>(`/sites/${siteId}/strategy-engine/generate`, {}),
    onSuccess: (r) => { onStarted(r.job_id); qc.invalidateQueries({ queryKey: ["strategy-status", siteId] }); } });
  const ai = status?.ai;
  const last = status?.last_run;
  const running = !!job && !["completed", "failed", "cancelled"].includes(job.status);
  return (
    <Card title="AI strategy generation" description="Your configured AI analyses the opportunities and writes strategies; every claim is checked against the evidence">
      {!ai ? <Spinner label="Checking AI…" /> : ai.enabled
        ? <p className="text-xs text-fg-muted" data-testid="ai-provider">Provider: <span className="font-medium text-fg">{ai.provider}</span>{ai.model ? ` · ${ai.model}` : ""}
            <Link to="/ai-providers" className="ml-1 text-tint-700 underline dark:text-tint-300">Change</Link></p>
        : <Notice tone="warn">AI is disabled: {ai.reason} <Link to="/ai-providers" className="underline">AI Providers</Link></Notice>}
      <div className="mt-2.5">
        <Button variant="primary" icon={<Sparkles className="h-4 w-4" />} disabled={!ai?.enabled || running || !status?.tables_ready} loading={gen.isPending || running}
          onClick={() => gen.mutate()}>Generate strategies</Button>
      </div>
      {running && <div className="mt-2.5"><ProgressBar value={(job.progress ?? 0) * 100} label={job.message ?? "Working…"} /></div>}
      {gen.error && <div className="mt-2"><ErrorBox error={gen.error} /></div>}
      {!running && last && <div className="mt-2.5 text-xs" data-testid="last-run">
        {last.status === "failed"
          ? <Notice tone="warn"><span className="font-medium">Last run failed ({day(last.finished_at)}):</span> <span className="break-words">{last.error}</span></Notice>
          : <p className="text-fg-muted">Last run {day(last.finished_at)}: {last.result?.message ?? `${last.result?.generated ?? 0} strategy(ies) saved by ${last.result?.provider ?? "AI"}${last.result?.model ? ` (${last.result.model})` : ""}, from ${last.result?.opportunities_sent ?? 0} of ${last.result?.opportunities_total ?? 0} opportunities.`}</p>}
        {last.result?.rejected?.length > 0 && <Details className="mt-1.5" summary={<span className="text-fg-muted">{last.result.rejected.length} answer(s) rejected by the evidence checks</span>}>
          <ul className="mt-1 space-y-1">{last.result.rejected.map((r: any, i: number) => <li key={i} className="break-words"><span className="font-medium text-fg">{r.title}</span>: <span className="text-fg-muted">{r.reasons.join("; ")}</span></li>)}</ul>
        </Details>}
        {last.result?.duplicates?.length > 0 && <p className="mt-1 text-fg-subtle">Skipped as duplicates: {last.result.duplicates.join("; ")}</p>}
      </div>}
    </Card>
  );
}

function PerformanceCard({ perf }: { perf: any }) {
  const sc = perf?.search_console ?? {};
  const cur = sc.current, prev = sc.previous;
  const h = perf?.site_health ?? {};
  const row = (label: string, now: number | null | undefined, before: number | null | undefined, fmt: (v: number) => string, goodWhen: "up" | "down" = "up") => (
    <div className="flex items-baseline justify-between gap-2 py-1">
      <span className="text-xs text-fg-muted">{label}</span>
      <span className="flex items-baseline gap-2"><span className="text-[13px] font-medium tabular-nums text-fg">{now === null || now === undefined ? NA : fmt(now)}</span>
        {now !== null && now !== undefined && <Delta now={now} before={before} goodWhen={goodWhen} />}</span>
    </div>
  );
  return (
    <Card title="Recent SEO performance" description={sc.period ? `Search Console ${sc.period.start} to ${sc.period.end} vs the previous 28 days` : "Search Console not connected"}>
      <div className="divide-y divide-line" data-testid="performance">
        {row("Clicks", cur?.clicks, prev?.clicks, (v) => v.toLocaleString())}
        {row("Impressions", cur?.impressions, prev?.impressions, (v) => v.toLocaleString())}
        {row("CTR", cur?.ctr, prev?.ctr, (v) => `${v}%`)}
        {row("Site Health", h.current, h.previous, (v) => `${v}/100`)}
      </div>
      <p className="mt-1.5 text-[11px] text-fg-subtle">{perf?.note}</p>
    </Card>
  );
}

function NextActions({ items, onOpen, onOpportunities }: { items: any[]; onOpen: (id: number) => void; onOpportunities: () => void }) {
  return (
    <Card title="Recommended next actions">
      {!items.length ? <p className="text-xs text-fg-muted">Nothing waiting. Generate strategies from the opportunities below.</p> : (
        <ol className="space-y-1.5" data-testid="next-actions">
          {items.map((a) => (
            <li key={`${a.type}-${a.id}`} className="flex min-w-0 items-start gap-2 text-xs">
              <PriorityIndicator priority={a.priority} className="mt-0.5 shrink-0" />
              <button className="min-w-0 break-words text-left text-fg hover:underline" onClick={() => (a.type === "strategy" ? onOpen(a.id) : onOpportunities())}>
                <span className="font-medium">{a.action}:</span> {a.title}
              </button>
            </li>
          ))}
        </ol>
      )}
    </Card>
  );
}

export default function Strategies() {
  const { site } = useSite();
  const qc = useQueryClient();
  const sid = site?.id;
  const [tab, setTab] = useState<"strategies" | "opportunities" | "sources">("strategies");
  const [open, setOpen] = useState<number | null>(null);
  const [jobId, setJobId] = useState<number | null>(null);
  const [f, setF] = useState({ status: "", category: "", priority: "", q: "", date_from: "", date_to: "" });
  const [oc, setOc] = useState("");
  const status = useQuery<any>({ queryKey: ["strategy-status", sid], enabled: !!sid, queryFn: () => api.get(`/sites/${sid}/strategy-engine/status`) });
  const dash = useQuery<any>({ queryKey: ["strategy-dashboard", sid], enabled: !!sid, queryFn: () => api.get(`/sites/${sid}/strategy-engine/dashboard`) });
  const opps = useQuery<any>({ queryKey: ["strategy-opps", sid], enabled: !!sid && tab === "opportunities", queryFn: () => api.get(`/sites/${sid}/strategy-engine/opportunities`) });
  const params = Object.fromEntries(Object.entries(f).filter(([, v]) => v));
  const list = useQuery<any>({ queryKey: ["strategies", sid, params], enabled: !!sid && !!dash.data?.tables_ready, placeholderData: keepPreviousData,
    queryFn: () => api.get(`/sites/${sid}/strategies`, params) });
  useEffect(() => { if (status.data?.running_job_id) setJobId(status.data.running_job_id); }, [status.data?.running_job_id]);
  const refresh = () => ["strategy-status", "strategy-dashboard", "strategy-opps", "strategies"].forEach((k) => qc.invalidateQueries({ queryKey: [k, sid] }));
  const job = useJob(jobId, () => { setJobId(null); refresh(); });
  const shownOpps: Opportunity[] = useMemo(() => (opps.data?.opportunities ?? []).filter((o: Opportunity) => !oc || o.category === oc), [opps.data, oc]);
  if (!site) return <EmptyState title="Add a website first" action={<Link to="/sites"><Button variant="primary">Projects</Button></Link>} />;
  const d = dash.data;
  const counts = d?.strategies;
  const cats: { id: string; label: string; count: number }[] = d?.categories ?? [];
  const active = Object.values(f).some(Boolean);
  return (
    <>
      <PageHeader icon={<Target />} title="AI Strategies"
        description="Opportunities found in your own data, turned into strategies by your configured AI. You review, approve and track each one; nothing is published or changed automatically."
        actions={<Button icon={<RefreshCw className="h-4 w-4" />} loading={dash.isFetching} onClick={() => {
          api.get(`/sites/${sid}/strategy-engine/opportunities`, { refresh: true }).finally(refresh); }}>Refresh evidence</Button>} />
      {dash.isLoading && <Spinner label="Collecting evidence from your crawl, Search Console, keyword research and competitors…" />}
      {dash.error && <ErrorBox error={dash.error} onRetry={() => dash.refetch()} />}
      {d && <div className="space-y-4">
        {!d.tables_ready && <Notice tone="warn">Strategy storage is not set up yet: migration 0013 runs the next time the backend starts. Opportunities and evidence below are already available.</Notice>}
        <StatStrip items={[
          { label: "Opportunities", value: n(d.opportunities.total), tooltip: "Evidence-backed opportunities found in this project's data" },
          { label: "High priority", value: n(d.opportunities.high), tone: d.opportunities.high ? "warn" : undefined, tooltip: "QRM priority score 55 or more" },
          { label: "Awaiting approval", value: n(counts?.awaiting_approval), tooltip: "Strategies that are new or under review" },
          { label: "In progress", value: n(counts?.in_progress) },
          { label: "Completed", value: n(counts?.completed) },
        ]} />
        <div className="grid gap-3 lg:grid-cols-3">
          <GenerateCard siteId={site.id} status={status.data} job={job} onStarted={setJobId} />
          <PerformanceCard perf={d.performance} />
          <NextActions items={d.next_actions ?? []} onOpen={setOpen} onOpportunities={() => setTab("opportunities")} />
        </div>
        <Tabs value={tab} onChange={setTab} tabs={[
          { id: "strategies", label: "Strategies", count: counts?.all ?? null },
          { id: "opportunities", label: "Opportunities", count: d.opportunities.total },
          { id: "sources", label: "Data sources" },
        ]} />
        {tab === "strategies" && <div className="space-y-3">
          <FilterBar active={active} onReset={() => setF({ status: "", category: "", priority: "", q: "", date_from: "", date_to: "" })}>
            <SearchInput value={f.q} onChange={(q) => setF({ ...f, q })} placeholder="Search title, page or keyword" />
            <Select aria-label="Category" value={f.category} onChange={(e) => setF({ ...f, category: e.target.value })}>
              <option value="">All categories</option>
              {[...new Map([...cats, ...(list.data?.categories ?? [])].map((c: any) => [c.id, c])).values()].map((c: any) => <option key={c.id} value={c.id}>{c.label}</option>)}
            </Select>
            <Select aria-label="Priority" value={f.priority} onChange={(e) => setF({ ...f, priority: e.target.value })}>
              <option value="">All priorities</option><option value="high">High</option><option value="medium">Medium</option><option value="low">Low</option>
            </Select>
            <Select aria-label="Status" value={f.status} onChange={(e) => setF({ ...f, status: e.target.value })}>
              <option value="">All statuses</option>
              {Object.entries(STATUS_LABEL).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
            </Select>
            <Input type="date" aria-label="Created from" className="w-auto" value={f.date_from} onChange={(e) => setF({ ...f, date_from: e.target.value })} />
            <Input type="date" aria-label="Created to" className="w-auto" value={f.date_to} onChange={(e) => setF({ ...f, date_to: e.target.value })} />
          </FilterBar>
          {list.isLoading && <Spinner />}
          {list.error && <ErrorBox error={list.error} />}
          {list.data && (list.data.items.length === 0
            ? <EmptyState title={active ? "No strategy matches these filters" : "No strategies yet"}
                description={active ? undefined : "Generate strategies: your AI provider analyses the opportunities and their evidence."} />
            : <ul className="divide-y divide-line overflow-hidden rounded-xl border border-line bg-surface" data-testid="strategy-list">
                {list.data.items.map((s: Strategy) => (
                  <li key={s.id}>
                    <button className="flex w-full min-w-0 flex-col gap-1 px-3.5 py-2.5 text-left transition-colors hover:bg-surface-2 sm:flex-row sm:items-center sm:gap-3" onClick={() => setOpen(s.id)}>
                      <span className="w-20 shrink-0"><PriorityIndicator priority={s.priority} /></span>
                      <span className="min-w-0 flex-1">
                        <span className="block break-words text-[13px] font-medium text-fg">{s.title}</span>
                        <span className="block truncate text-[11px] text-fg-subtle">{s.category_label} · {s.urls.length} page(s) · {day(s.created_at)} · {s.ai_provider}{s.edited ? " · edited" : ""}</span>
                      </span>
                      <Badge tone={STATUS_TONE[s.status] ?? "gray"}>{s.status_label}</Badge>
                    </button>
                  </li>
                ))}
              </ul>)}
        </div>}
        {tab === "opportunities" && <div className="space-y-3">
          {opps.isLoading && <Spinner label="Collecting evidence…" />}
          {opps.error && <ErrorBox error={opps.error} />}
          {opps.data && <>
            <FilterBar active={!!oc} onReset={() => setOc("")}>
              <Select aria-label="Opportunity category" value={oc} onChange={(e) => setOc(e.target.value)}>
                <option value="">All categories ({opps.data.opportunities.length})</option>
                {opps.data.categories.map((c: any) => <option key={c.id} value={c.id}>{c.label} ({c.count})</option>)}
              </Select>
            </FilterBar>
            <p className="text-xs text-fg-muted">{opps.data.scoring}</p>
            {shownOpps.length === 0 ? <EmptyState title="No opportunity with evidence" description="Run a crawl and connect Search Console: opportunities come only from measured data." />
              : <ul className="space-y-2">{shownOpps.map((o) => <OpportunityRow key={o.id} o={o} covered={opps.data.coverage?.[o.id]} onOpen={setOpen} />)}</ul>}
          </>}
        </div>}
        {tab === "sources" && <Card title="Evidence sources" description="What the engine could use for this project. Missing sources are never filled in.">
          <ul className="grid gap-2 sm:grid-cols-2" data-testid="sources">
            {d.sources.map((s: any) => (
              <li key={s.source} className="min-w-0 rounded-lg border border-line px-2.5 py-2">
                <div className="flex items-start justify-between gap-2"><span className="text-[13px] font-medium text-fg">{s.label}</span>
                  <Badge tone={SOURCE_TONE[s.state] ?? "gray"}>{SOURCE_LABEL[s.state] ?? s.state}</Badge></div>
                <p className="mt-0.5 break-words text-xs text-fg-muted">{s.detail}</p>
              </li>
            ))}
          </ul>
        </Card>}
      </div>}
      <StrategyDrawer id={open} onClose={() => setOpen(null)} onChanged={refresh} />
    </>
  );
}
