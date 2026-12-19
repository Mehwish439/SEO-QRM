import { WandSparkles as WandSparklesIcon } from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bot, Gauge, Radar } from "lucide-react";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { type Change, ChangeModal, IMPACT_TONE, MeasurementTable, type Opportunity, OpportunityModal, STATUS_LABEL, StatusBadge, VERDICT } from "../components/optimization";
import { Badge, Button, Card, ClampText, type Column, DataTable, EmptyState, ErrorBox, NeedsCrawl, Notice, PageHeader, Pagination, SearchInput, Select, Spinner, Stat, Tabs, Url, chartColors, AiText } from "../components/ui";
import { api } from "../lib/api";
import { useSite } from "../lib/context";
import { fmtDateTime, shortUrl, timeAgo, titleCase } from "../lib/format";

type Tab = "overview" | "opportunities" | "changes" | "results" | "log";
interface Summary {
  opportunities: { total: number; by_status: Record<string, number>; open_by_type: Record<string, number>; open_by_impact: Record<string, number> };
  changes: { total: number; by_status: Record<string, number>; by_element: Record<string, number> };
  results: { by_window: Record<string, Record<string, number>> };
  last_detection: string | null; types: Record<string, string>; statuses: string[]; elements: Record<string, string>;
}
interface DetectResult { new: number; updated: number; reopened: number; resolved: number; found: number; not_evaluated: Record<string, string>; sources: any }

const CHANGE_GROUPS: { id: string; label: string; statuses: string }[] = [
  { id: "review", label: "Awaiting review", statuses: "suggested,under_review" },
  { id: "approved", label: "Approved, to publish", statuses: "approved" },
  { id: "live", label: "Published & monitoring", statuses: "applied,monitoring" },
  { id: "finished", label: "Measured", statuses: "successful,not_improved" },
  { id: "closed", label: "Rejected / reverted", statuses: "rejected,reverted" },
  { id: "all", label: "All", statuses: "all" },
];
const sum = (o: Record<string, number> | undefined, keys: string[]) => keys.reduce((a, k) => a + (o?.[k] ?? 0), 0);

function Overview({ s, detect, onTab }: { s: Summary; detect: DetectResult | null; onTab: (t: Tab) => void }) {
  const byType = Object.entries(s.opportunities.open_by_type).map(([k, v]) => ({ type: s.types[k] ?? k, count: v })).sort((a, b) => b.count - a.count);
  const ch = s.changes.by_status;
  const r28 = s.results.by_window["28"] ?? {};
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        <Stat label="Open opportunities" value={s.opportunities.by_status.open ?? 0} hint={`${s.opportunities.open_by_impact.high ?? 0} with high estimated impact`} />
        <Stat label="Awaiting review" value={sum(ch, ["suggested", "under_review"])} hint="suggested changes" />
        <Stat label="Approved" value={ch.approved ?? 0} hint="to publish on the site" />
        <Stat label="Monitoring" value={sum(ch, ["applied", "monitoring"])} hint="published, being measured" />
        <Stat label="Successful" value={ch.successful ?? 0} tone={(ch.successful ?? 0) > 0 ? "good" : undefined} hint="28-day result improved" tooltip="Set only by the 28-day Search Console measurement, adjusted for the whole site's trend." />
        <Stat label="Not improved" value={ch.not_improved ?? 0} hint="no clear gain or a decline" />
      </div>
      {detect && Object.keys(detect.not_evaluated).length > 0 && (
        <Notice tone="warn">Some opportunity types were not evaluated because their data is missing:
          <ul className="mt-1 list-disc pl-5">{Object.entries(detect.not_evaluated).map(([t, why]) => <li key={t}><b>{s.types[t] ?? t}</b>: {why}</li>)}</ul></Notice>)}
      <div className="grid gap-3 lg:grid-cols-[3fr_2fr]">
        <Card title="Open opportunities by type" description="From the latest crawl, Search Console rows and PageSpeed runs">
          {byType.length === 0 ? <EmptyState title="No open opportunities" description="Run detection to analyse the latest crawl and Search Console data." /> : (
            <div style={{ height: Math.max(140, byType.length * 24 + 24) }}>
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={byType} layout="vertical" margin={{ left: 8, right: 16, top: 4, bottom: 4 }}>
                  <CartesianGrid horizontal={false} strokeOpacity={0.15} />
                  <XAxis type="number" allowDecimals={false} tick={{ fontSize: 11 }} />
                  <YAxis type="category" dataKey="type" width={220} tick={{ fontSize: 11 }} />
                  <Tooltip cursor={{ fillOpacity: 0.06 }} formatter={(v: number) => [v, "open opportunities"]} />
                  <Bar dataKey="count" fill={chartColors[0]} radius={[0, 4, 4, 0]} barSize={14} />
                </BarChart>
              </ResponsiveContainer>
            </div>)}
          <div className="mt-2 text-right"><Button size="sm" onClick={() => onTab("opportunities")}>View opportunities</Button></div>
        </Card>
        <div className="space-y-3">
          <Card title="Lifecycle" description="Nothing is published automatically · hover a step for details">
            <ol className="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-sm">
              {[["Detect", "opportunities from measured data"], ["Suggest", "replacement text (AI) or link spots (rules)"], ["Approve", "high-impact changes need explicit confirmation"],
                ["Publish", "you publish on the site, then mark it applied"], ["Measure", "7 / 28 / 90 days of Search Console, against the whole-site trend"], ["Learn", "AI Performance Analyst reads the measured results"]]
                .map(([a, b], i) => <li key={a} className="flex items-center gap-1.5" title={b}>{i > 0 && <span className="text-slate-300" aria-hidden>→</span>}
                  <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-brand-50 text-xs font-semibold text-brand-700 dark:bg-brand-950 dark:text-brand-300">{i + 1}</span>
                  <span className="font-medium">{a}</span><span className="sr-only">: {b}</span></li>)}
            </ol>
          </Card>
          <Card title="28-day results">
            {Object.keys(r28).length === 0 ? <p className="text-sm text-slate-500">No published change has been measured yet.</p> : (
              <div className="flex flex-wrap gap-2">{Object.entries(r28).map(([k, v]) => <Badge key={k} tone={VERDICT[k]?.[0] ?? "gray"}>{VERDICT[k]?.[1] ?? titleCase(k)}: {v}</Badge>)}</div>)}
            <div className="mt-2 text-right"><Button size="sm" onClick={() => onTab("results")}>View results</Button></div>
          </Card>
        </div>
      </div>
    </div>
  );
}

function Opportunities({ siteId, s, onOpen }: { siteId: number; s: Summary; onOpen: (id: number) => void }) {
  const [status, setStatus] = useState("open"); const [type, setType] = useState(""); const [impact, setImpact] = useState(""); const [confidence, setConfidence] = useState("");
  const [difficulty, setDifficulty] = useState(""); const [q, setQ] = useState(""); const [sort, setSort] = useState("priority"); const [page, setPage] = useState(1);
  const params = { status, type: type || undefined, impact: impact || undefined, confidence: confidence || undefined, difficulty: difficulty || undefined, q: q || undefined, sort, page, per_page: 25 };
  const list = useQuery({ queryKey: ["opt-opps", siteId, params], queryFn: () => api.get<{ total: number; items: Opportunity[] }>(`/sites/${siteId}/opportunities`, params) });
  const reset = <T,>(fn: (v: T) => void) => (v: T) => { fn(v); setPage(1); };
  const cols: Column<Opportunity>[] = [
    { key: "p", header: "Priority", tooltip: "0-100 from estimated impact, Search Console impressions and confidence", render: (o) => <span className="font-semibold">{o.priority}</span>, align: "right" },
    // The type is shown only when the title does not already start with it.
    { key: "t", header: "Opportunity", render: (o) => <div className="min-w-0 max-w-[36rem]"><div className="truncate font-medium" title={o.title}>{o.title}</div>
      <div className="truncate text-xs text-slate-500" title={o.url ?? undefined}>{[o.title.startsWith(o.type_label) ? null : o.type_label, o.url ? shortUrl(o.url) : null].filter(Boolean).join(" · ")}</div></div> },
    { key: "i", header: "Impact", tooltip: "Estimated", render: (o) => <Badge tone={IMPACT_TONE[o.impact]}>{o.impact}</Badge> },
    { key: "c", header: "Confidence", render: (o) => <span title={o.confidence_reason}>{o.confidence}</span> },
    { key: "d", header: "Difficulty", render: (o) => o.difficulty },
    { key: "s", header: "Data", render: (o) => <span className="text-xs text-slate-500">{o.data_sources.join(", ")}</span> },
    { key: "ch", header: "Changes", render: (o) => (o.changes ? <Badge tone="blue">{o.changes}</Badge> : <span className="text-slate-400">–</span>), align: "right" },
  ];
  return (
    <Card padded={false}>
      <div className="flex flex-wrap items-center gap-2 border-b border-slate-100 px-3 py-2 dark:border-slate-800">
        <SearchInput value={q} onChange={reset(setQ)} placeholder="Search title, URL or query…" />
        <Select className="!h-8 !w-auto text-xs" value={status} onChange={(e) => reset(setStatus)(e.target.value)} aria-label="Status">
          {["open", "dismissed", "resolved", "all"].map((x) => <option key={x} value={x}>{titleCase(x)}</option>)}</Select>
        <Select className="!h-8 !w-auto text-xs" value={type} onChange={(e) => reset(setType)(e.target.value)} aria-label="Type"><option value="">All types</option>
          {Object.entries(s.types).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</Select>
        <Select className="!h-8 !w-auto text-xs" value={impact} onChange={(e) => reset(setImpact)(e.target.value)} aria-label="Impact"><option value="">Any impact</option>{["high", "medium", "low"].map((x) => <option key={x}>{x}</option>)}</Select>
        <Select className="!h-8 !w-auto text-xs" value={confidence} onChange={(e) => reset(setConfidence)(e.target.value)} aria-label="Confidence"><option value="">Any confidence</option>{["high", "medium", "low"].map((x) => <option key={x}>{x}</option>)}</Select>
        <Select className="!h-8 !w-auto text-xs" value={difficulty} onChange={(e) => reset(setDifficulty)(e.target.value)} aria-label="Difficulty"><option value="">Any difficulty</option>{["easy", "moderate", "hard"].map((x) => <option key={x}>{x}</option>)}</Select>
        <Select className="!h-8 !w-auto text-xs" value={sort} onChange={(e) => setSort(e.target.value)} aria-label="Sort"><option value="priority">Sort: priority</option><option value="impact">Sort: impact</option><option value="newest">Sort: newest</option></Select>
      </div>
      {list.isLoading ? <Spinner /> : list.error ? <ErrorBox error={list.error} /> : (
        <>
          <DataTable dense columns={cols} rows={list.data!.items} rowKey={(o) => o.id} onRowClick={(o) => onOpen(o.id)}
            empty={<EmptyState title="No opportunities match" description={s.opportunities.total ? "Change the filters." : "Run detection first."} />} />
          <Pagination page={page} perPage={25} total={list.data!.total} onPage={setPage} />
        </>)}
    </Card>
  );
}

function Changes({ siteId, s, onOpen }: { siteId: number; s: Summary; onOpen: (id: number) => void }) {
  const [group, setGroup] = useState("review"); const [element, setElement] = useState(""); const [page, setPage] = useState(1);
  const g = CHANGE_GROUPS.find((x) => x.id === group)!;
  const params = { status: g.statuses, element: element || undefined, page, per_page: 25 };
  const list = useQuery({ queryKey: ["opt-changes", siteId, params], queryFn: () => api.get<{ total: number; items: Change[] }>(`/sites/${siteId}/changes`, params) });
  const counts = s.changes.by_status;
  const cols: Column<Change>[] = [
    { key: "s", header: "Status", render: (c) => <StatusBadge status={c.status} /> },
    { key: "e", header: "Element", render: (c) => <span className="font-medium">{c.element_label}</span> },
    { key: "u", header: "Page", render: (c) => <span className="text-xs">{shortUrl(c.url)}</span> },
    { key: "v", header: "Proposed", render: (c) => <span className="line-clamp-2 max-w-xl text-sm">{c.element === "internal_link" ? `Link “${c.details.anchor}” → ${shortUrl(c.details.target_url)}` : c.proposed_value}</span> },
    { key: "src", header: "Source", render: (c) => <span className="text-xs text-slate-500">{c.source === "ai" ? "AI" : c.source === "rule" ? "rule" : "user"}</span> },
    { key: "d", header: "Updated", render: (c) => <span className="text-xs text-slate-500" title={fmtDateTime(c.updated_at)}>{timeAgo(c.updated_at)}</span> },
  ];
  return (
    <Card padded={false}>
      <div className="flex flex-wrap items-center gap-2 border-b border-slate-100 p-3 dark:border-slate-800">
        {CHANGE_GROUPS.map((x) => {
          const n = x.statuses === "all" ? s.changes.total : sum(counts, x.statuses.split(","));
          return <Button key={x.id} size="sm" variant={group === x.id ? "primary" : "secondary"} onClick={() => { setGroup(x.id); setPage(1); }}>{x.label} ({n})</Button>;
        })}
        <Select className="!h-8 !w-auto text-xs" value={element} onChange={(e) => { setElement(e.target.value); setPage(1); }} aria-label="Element"><option value="">All elements</option>
          {Object.entries({ ...s.elements, internal_link: "Internal link" }).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</Select>
      </div>
      {list.isLoading ? <Spinner /> : list.error ? <ErrorBox error={list.error} /> : (
        <>
          <DataTable columns={cols} rows={list.data!.items} rowKey={(c) => c.id} onRowClick={(c) => onOpen(c.id)}
            empty={<EmptyState title="No changes here" description="Open an opportunity and generate replacement text or find internal link spots." />} />
          <Pagination page={page} perPage={25} total={list.data!.total} onPage={setPage} />
        </>)}
    </Card>
  );
}

function Results({ siteId, onOpen }: { siteId: number; onOpen: (id: number) => void }) {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["opt-results", siteId], queryFn: () => api.get<{ items: (Change & { measured_url: string })[] }>(`/sites/${siteId}/optimization/results`) });
  const measure = useMutation({ mutationFn: () => api.post(`/sites/${siteId}/changes/measure`), onSuccess: () => { qc.invalidateQueries({ queryKey: ["opt-results"] }); qc.invalidateQueries({ queryKey: ["opt-summary"] }); } });
  const analyst = useMutation({ mutationFn: () => api.post<{ report: string; provider: string; changes_considered: number }>(`/sites/${siteId}/optimization/analyst`) });
  if (list.isLoading) return <Spinner />;
  if (list.error) return <ErrorBox error={list.error} />;
  const items = list.data!.items;
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">
        <Button icon={<Gauge className="h-4 w-4" />} loading={measure.isPending} onClick={() => measure.mutate()}>Measure now</Button>
        <Button icon={<Bot className="h-4 w-4" />} loading={analyst.isPending} onClick={() => analyst.mutate()} disabled={!items.length}>AI Performance Analyst</Button>
      </div>
      {measure.error && <ErrorBox error={measure.error} />}
      {analyst.error && <ErrorBox error={analyst.error} />}
      {analyst.data && <Card title="AI Performance Analyst" description={`AI-written from the measured results below (${analyst.data.provider}, ${analyst.data.changes_considered} change(s)) · observational, not proof of cause`}>
        <AiText text={analyst.data.report} /></Card>}
      {items.length === 0 ? <EmptyState title="No published changes yet" description="Approve, publish on your site, mark as published · measured at 7, 28 and 90 days" /> :
        items.map((c) => (
          <Card key={c.id} title={<button className="text-left hover:underline" onClick={() => onOpen(c.id)}>{c.element_label} · change #{c.id}</button> as any}
            description={<span>Published {c.applied_at ? c.applied_at.slice(0, 10) : "–"} · measured page <Url href={c.measured_url} /></span>} actions={<StatusBadge status={c.status} />}>
            <div className="mb-2 grid gap-2 text-xs md:grid-cols-2">
              <div className="rounded-lg bg-slate-50 p-2 dark:bg-slate-800"><b>Control (before):</b> <span className="break-words">{c.original_value ?? "Not available"}</span></div>
              <div className="rounded-lg bg-emerald-50 p-2 dark:bg-emerald-950/30"><b>Variant (after):</b> <span className="break-words">{c.proposed_value}</span></div></div>
            <p className="mb-1 text-xs text-slate-500">Monitored before/after comparison on the same page: not a randomised A/B test. No winner is declared until both periods have enough data.
              {c.details?.verification ? ` Live-page check: ${String((c.details.verification as { status: string }).status).replace("_", " ")}.` : " Not yet verified on the live page."}</p>
            {c.measurements?.length ? <MeasurementTable measurements={c.measurements} /> : <p className="text-sm text-slate-500">Not measured yet: press “Measure now”.</p>}
          </Card>))}
    </div>
  );
}

function Log({ siteId }: { siteId: number }) {
  const [page, setPage] = useState(1);
  const q = useQuery({ queryKey: ["opt-log", siteId, page], queryFn: () => api.get<{ total: number; items: any[] }>(`/sites/${siteId}/optimization/log`, { page, per_page: 100 }) });
  if (q.isLoading) return <Spinner />;
  if (q.error) return <ErrorBox error={q.error} />;
  return (
    <Card padded={false}>
      <DataTable rows={q.data!.items} rowKey={(r) => r.id} dense columns={[
        { key: "t", header: "When", render: (r) => <span className="text-xs">{fmtDateTime(r.created_at)}</span> },
        { key: "e", header: "Item", render: (r) => `${r.entity} #${r.entity_id}` },
        { key: "a", header: "Action", render: (r) => (r.action === "status" ? `${STATUS_LABEL[r.from_status] ?? r.from_status} → ${STATUS_LABEL[r.to_status] ?? r.to_status}` : titleCase(r.action)) },
        { key: "n", header: "Note", render: (r) => <span className="text-xs text-slate-500">{r.note}</span> },
        { key: "u", header: "By", render: (r) => <span className="text-xs text-slate-500">{r.user_id ? "user" : "system"}</span> },
      ]} empty={<EmptyState title="Nothing logged yet" />} />
      <div className="p-3"><Pagination page={page} perPage={100} total={q.data!.total} onPage={setPage} /></div>
    </Card>
  );
}

export default function Optimization() {
  const { site } = useSite();
  const qc = useQueryClient();
  const [params, setParams] = useSearchParams();
  const tab = (params.get("tab") as Tab) || "overview";
  const setTab = (t: Tab) => setParams((p) => { p.set("tab", t); return p; });
  const [opp, setOpp] = useState<number | null>(null);
  const [change, setChange] = useState<number | null>(null);
  const summary = useQuery({ queryKey: ["opt-summary", site?.id], queryFn: () => api.get<Summary>(`/sites/${site!.id}/optimization/summary`), enabled: !!site });
  const detect = useMutation({
    mutationFn: () => api.post<DetectResult>(`/sites/${site!.id}/opportunities/detect`),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["opt-summary"] }); qc.invalidateQueries({ queryKey: ["opt-opps"] }); },
  });
  const header = (
    <PageHeader icon={<WandSparklesIcon />} title="AI Optimization" description={<>Opportunities, reviewed replacement text and measured results · nothing is published automatically
      {summary.data && <span className="block text-xs">{summary.data.last_detection ? `Last detection ${fmtDateTime(summary.data.last_detection)}` : "Detection has not been run for this site yet."}</span>}</>}
      actions={site && <Button variant="primary" icon={<Radar className="h-4 w-4" />} loading={detect.isPending} onClick={() => detect.mutate()}>Detect opportunities</Button>} />
  );
  if (!site?.last_crawl) return <>{header}<NeedsCrawl hasSite={!!site} running={!!site?.active_crawl} /></>;
  const s = summary.data;
  return (
    <>
      {header}
      {detect.data && <div className="mb-3"><Notice tone="success">Detection finished: {detect.data.found} opportunities ({detect.data.new} new, {detect.data.resolved} no longer found, {detect.data.reopened} back again).</Notice></div>}
      {detect.error && <div className="mb-3"><ErrorBox error={detect.error} /></div>}
      {summary.isLoading && <Spinner />}
      {summary.error && <ErrorBox error={summary.error} />}
      {s && (
        <>
          <Tabs<Tab> value={tab} onChange={setTab} tabs={[
            { id: "overview", label: "Overview" }, { id: "opportunities", label: "Opportunities", count: s.opportunities.by_status.open ?? 0 },
            { id: "changes", label: "Changes & approvals", count: sum(s.changes.by_status, ["suggested", "under_review"]) },
            { id: "results", label: "Results", count: sum(s.changes.by_status, ["applied", "monitoring", "successful", "not_improved"]) }, { id: "log", label: "Activity log" }]} />
          {tab === "overview" && <Overview s={s} detect={detect.data ?? null} onTab={setTab} />}
          {tab === "opportunities" && <Opportunities siteId={site.id} s={s} onOpen={setOpp} />}
          {tab === "changes" && <Changes siteId={site.id} s={s} onOpen={setChange} />}
          {tab === "results" && <Results siteId={site.id} onOpen={setChange} />}
          {tab === "log" && <Log siteId={site.id} />}
          {opp !== null && <OpportunityModal id={opp} elements={s.elements} onClose={() => setOpp(null)} onOpenChange={(id) => { setOpp(null); setChange(id); }} />}
          {change !== null && <ChangeModal id={change} onClose={() => setChange(null)} />}
        </>)}
    </>
  );
}
