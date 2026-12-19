import { LineChart as LineChartIcon } from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BarChart3, ExternalLink, RefreshCw, Sparkles, Trash2, Unplug } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip as ChartTooltip, XAxis, YAxis } from "recharts";
import {
  Badge, Button, Card, chartColors, Checkbox, type Column, DataBadge, DataTable, Details, EmptyState, ErrorBox, Field, FileButton, Input, Modal, NeedsCrawl, Notice,
  PageHeader, Pagination, ProgressBar, SearchInput, Select, Spinner, Stat, Tabs, Url, AiText,
} from "../components/ui";
import { api, ApiError } from "../lib/api";
import { type Job, type Site, useJob, useSite } from "../lib/context";
import { fmtDate, fmtDateTime, fmtInt, fmtNum, fmtPct, shortUrl } from "../lib/format";

const PER_PAGE = 25;
const dash = <span className="text-slate-400">–</span>;

/* ------------------------------------------------------------------ connection */
function ConnectionPanel({ site, onData }: { site: Site; onData: () => void }) {
  const qc = useQueryClient();
  const { refresh } = useSite();
  const [days, setDays] = useState(90);
  const [property, setProperty] = useState(site.gsc_property ?? "");
  const [jobId, setJobId] = useState<number | null>(null);
  const [syncResult, setSyncResult] = useState<Job | null>(null);
  useEffect(() => setProperty(site.gsc_property ?? ""), [site.id, site.gsc_property]);

  const status = useQuery({ queryKey: ["gsc-status"], queryFn: () => api.get("/gsc/status"), refetchOnWindowFocus: true });
  const connected = !!status.data?.connected;
  const revoked = status.data?.state === "revoked";  // Google refused the stored authorisation: reconnect, nothing else is reset
  const epoch = (s?: number | null) => (s ? new Date(s * 1000).toISOString() : null);
  const expiresAt = epoch(status.data?.grant_expires_at);
  const properties = useQuery({ queryKey: ["gsc-properties"], queryFn: () => api.get<any[]>("/gsc/properties"), enabled: connected, retry: false });
  const connect = useMutation({
    mutationFn: () => api.get("/gsc/auth-url"),
    onSuccess: (r) => { window.open(r.url, "_blank", "noopener"); },
  });
  const disconnect = useMutation({
    mutationFn: () => api.post("/gsc/disconnect"),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["gsc-status"] }); qc.removeQueries({ queryKey: ["gsc-properties"] }); },
  });
  const saveProperty = useMutation({ mutationFn: (p: string) => api.patch(`/sites/${site.id}`, { gsc_property: p }), onSuccess: refresh });
  const sync = useMutation({
    mutationFn: () => api.post(`/sites/${site.id}/gsc/sync`, { days }),
    onSuccess: (r) => { setSyncResult(null); setJobId(r.job_id); },
  });
  const job = useJob(jobId, (j) => { setJobId(null); setSyncResult(j); onData(); });

  const list: any[] = properties.data ?? [];
  const options = property && !list.some((p) => p.property === property) ? [{ property, permission: null }, ...list] : list;
  const dirty = property !== (site.gsc_property ?? "");
  const syncing = sync.isPending || !!jobId;
  const validDays = Number.isInteger(days) && days >= 3 && days <= 480;

  return (
    <Card title="Google Search Console API" description="Read-only, own OAuth client, stored locally"
      actions={status.data ? <Badge tone={connected ? "green" : revoked ? "red" : "gray"}>{connected ? "connected" : revoked ? "reconnect needed" : "not connected"}</Badge> : undefined}>
      {status.isLoading ? <Spinner /> : status.error ? <ErrorBox error={status.error} onRetry={() => status.refetch()} /> : !status.data.client_configured ? (
        <div className="space-y-2 text-sm text-slate-600 dark:text-slate-300">
          <p>No Google OAuth client is configured. An administrator needs to add a client ID and secret under <Link to="/settings" className="font-medium text-brand-700 hover:underline dark:text-brand-300">Settings</Link>.</p>
          <p>When creating the OAuth client (type "Web application") in Google Cloud Console, register this authorised redirect URI:</p>
          <code className="block break-all rounded-md bg-slate-100 px-2 py-1.5 font-mono text-xs text-slate-800 dark:bg-slate-800 dark:text-slate-200">{status.data.redirect_uri}</code>
          <p className="text-xs text-slate-500 dark:text-slate-400">You can use CSV import instead; it needs no Google credentials.</p>
        </div>
      ) : !connected ? (
        <div className="space-y-3">
          {revoked ? (
            <Notice tone="warn">
              Google no longer accepts the stored Search Console authorisation{status.data.revoked_at ? ` (refused ${fmtDateTime(epoch(status.data.revoked_at))})` : ""}.
              {status.data.time_limited ? " Google limits authorisations to 7 days while the app's OAuth consent screen is in Testing mode; publish it to Production in Google Cloud Console to stop this recurring." : ""}
              {" "}Reconnect with a Google account that can access the property. Synced data{site.gsc_property ? <> and the selected property (<span className="font-mono">{site.gsc_property}</span>)</> : null} are kept.
            </Notice>
          ) : (
            <p className="text-sm text-slate-600 dark:text-slate-300">Sign in with a Google account that has access to your Search Console property. Google opens in a new tab; this panel updates when you come back.</p>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="primary" icon={<ExternalLink className="h-4 w-4" />} loading={connect.isPending} onClick={() => connect.mutate()}>{revoked ? "Reconnect Google Search Console" : "Connect Google Search Console"}</Button>
            <Button variant="ghost" icon={<RefreshCw className="h-4 w-4" />} loading={status.isFetching} onClick={() => status.refetch()}>Check connection</Button>
          </div>
          {connect.error && <ErrorBox error={connect.error} />}
          <p className="text-xs text-slate-500 dark:text-slate-400">Redirect URI registered for the OAuth client must be <code className="break-all font-mono">{status.data.redirect_uri}</code>.</p>
        </div>
      ) : (
        <div className="space-y-3">
          {status.data.via === "google_analytics" && (
            <Notice tone="info">Using the Google Analytics connection of this account, which also grants Search Console access. Reconnect Search Console to give it its own authorisation.</Notice>
          )}
          {status.data.time_limited && (
            <Notice tone="warn">
              Google limits this authorisation to 7 days (OAuth consent screen in Testing mode){expiresAt ? `; it expires around ${fmtDateTime(expiresAt)}` : ""}. Publish the consent screen to Production in Google Cloud Console, or reconnect before then.
              <span className="ml-2"><Button size="sm" variant="ghost" icon={<ExternalLink className="h-3.5 w-3.5" />} loading={connect.isPending} onClick={() => connect.mutate()}>Reconnect</Button></span>
            </Notice>
          )}
          {connect.error && <ErrorBox error={connect.error} />}
          {properties.error && <ErrorBox error={properties.error} onRetry={() => properties.refetch()} />}
          <div className="grid gap-3 md:grid-cols-12 md:items-end">
            <Field label={`Property for ${site.name}`} className="md:col-span-6" hint={properties.isLoading ? "Loading your properties…" : !list.length && !properties.error ? "This Google account has no Search Console properties." : undefined}>
              <Select value={property} onChange={(e) => setProperty(e.target.value)} disabled={properties.isLoading}>
                <option value="">Select a property…</option>
                {options.map((p) => <option key={p.property} value={p.property}>{p.property}{p.permission ? ` (${p.permission})` : ""}</option>)}
              </Select>
            </Field>
            <div className="md:col-span-2">
              <Button className="w-full" loading={saveProperty.isPending} disabled={!dirty} onClick={() => saveProperty.mutate(property)}>Save property</Button>
            </div>
            <Field label="Days to sync" className="md:col-span-2">
              <Input type="number" min={3} max={480} value={days} onChange={(e) => setDays(Number(e.target.value))} />
            </Field>
            <div className="md:col-span-2">
              <Button className="w-full" variant="primary" icon={<RefreshCw className="h-4 w-4" />} loading={syncing} disabled={!site.gsc_property || dirty || !validDays}
                title={!site.gsc_property || dirty ? "Save a property first" : undefined} onClick={() => sync.mutate()}>Sync now</Button>
            </div>
          </div>
          {saveProperty.error && <ErrorBox error={saveProperty.error} />}
          {sync.error && <ErrorBox error={sync.error} />}
          {jobId && <ProgressBar value={job?.progress ?? 0} label={job?.message ?? "Starting sync…"} />}
          {syncResult && (syncResult.status === "completed" ? (
            <Notice tone="success">
              Synced {syncResult.result?.property} from {fmtDate(syncResult.result?.start)} to {fmtDate(syncResult.result?.end)}: {Object.entries((syncResult.result?.rows ?? {}) as Record<string, number>).map(([k, v]) => `${fmtInt(v)} ${k.replace("_", "/")} rows`).join(", ")}. Search Console data lags about two days.
            </Notice>
          ) : <ErrorBox error={syncResult.error ?? `Sync ${syncResult.status}.`} />)}
          <div className="flex items-center justify-between border-t border-slate-100 pt-2 dark:border-slate-800">
            <span className="text-xs text-slate-500 dark:text-slate-400">Disconnect removes tokens; synced data is kept.</span>
            <Button size="sm" variant="ghost" icon={<Unplug className="h-3.5 w-3.5" />} loading={disconnect.isPending} onClick={() => disconnect.mutate()}>Disconnect</Button>
          </div>
          {disconnect.error && <ErrorBox error={disconnect.error} />}
        </div>
      )}
    </Card>
  );
}

function ImportPanel({ site, onData }: { site: Site; onData: () => void }) {
  const [replace, setReplace] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const importCsv = useMutation({ mutationFn: (file: File) => api.upload(`/sites/${site.id}/gsc/import`, file, { replace }), onSuccess: onData });
  const clear = useMutation({
    mutationFn: () => api.del(`/sites/${site.id}/gsc/data`),
    onSuccess: () => { setConfirm(false); importCsv.reset(); onData(); },
  });
  return (
    <Card title="Import CSV" description="No Google credentials needed">
      <div className="space-y-2.5 text-sm text-slate-600 dark:text-slate-300">
        <Details summary="Accepted files">
          <p>
            Search Console performance exports (Queries.csv, Pages.csv, Countries.csv, Devices.csv, Dates.csv) or any CSV with
            <span className="font-medium"> Clicks</span> and <span className="font-medium">Impressions</span> plus one of
            <span className="font-medium"> Query, Page, Country, Device, Search appearance</span> or <span className="font-medium">Date</span> (YYYY-MM-DD). <span className="font-medium">Position</span> is optional.
          </p>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">Trends and period comparisons need a Date column. One file at a time.</p>
        </Details>
        <Checkbox label="Replace previously imported rows of the same kind" checked={replace} onChange={setReplace} hint="Otherwise rows are appended, which double-counts if you import the same file twice." />
        <div className="flex flex-wrap items-center gap-2">
          <FileButton label="Import CSV" loading={importCsv.isPending} onFile={(f) => importCsv.mutate(f)} />
          <Button variant="ghost" icon={<Trash2 className="h-4 w-4" />} onClick={() => setConfirm(true)}>Delete imported data</Button>
        </div>
        {importCsv.error && <ErrorBox error={importCsv.error} />}
        {importCsv.data && (
          <Notice tone="success">
            Imported {fmtInt(importCsv.data.rows)} rows into the {String(importCsv.data.dataset).replace("_", "/")} dataset (dimensions: {(importCsv.data.dimensions ?? []).join(", ")}). {importCsv.data.has_dates ? "The file has dates, so trends are available." : "The file has no dates, so trend charts and period comparisons are not available for it."}
          </Notice>
        )}
      </div>
      <Modal open={confirm} onClose={() => setConfirm(false)} title="Delete Search Console data?"
        footer={<>
          <Button onClick={() => setConfirm(false)}>Cancel</Button>
          <Button variant="danger" loading={clear.isPending} onClick={() => clear.mutate()}>Delete data</Button>
        </>}>
        <p className="text-sm text-slate-600 dark:text-slate-300">This permanently removes all stored Search Console rows for {site.name}, both imported from CSV and synced through the API. You can import or sync again afterwards.</p>
        {clear.error && <div className="mt-3"><ErrorBox error={clear.error} /></div>}
      </Modal>
    </Card>
  );
}

/* ------------------------------------------------------------------ performance */
function Change({ now, before, kind }: { now: number | null; before: number | null | undefined; kind: "relative" | "points" | "position" }) {
  if (now === null || before === null || before === undefined) return <span>No previous-period data</span>;
  const diff = now - before;
  let text: string;
  if (kind === "relative") {
    if (!before) return <span>No previous-period data</span>;
    text = `${diff >= 0 ? "+" : ""}${((diff / before) * 100).toFixed(1)}%`;
  } else if (kind === "points") {
    text = `${diff >= 0 ? "+" : ""}${(diff * 100).toFixed(2)} pp`;
  } else {
    text = `${diff >= 0 ? "+" : ""}${diff.toFixed(1)}`;
  }
  const good = kind === "position" ? diff < 0 : diff > 0;
  const flat = Math.abs(diff) < 1e-9;
  return (
    <span>
      <span className={flat ? "" : good ? "font-medium text-emerald-600 dark:text-emerald-400" : "font-medium text-red-600 dark:text-red-400"}>{text}</span> vs previous period
    </span>
  );
}

function DimensionTable({ rows, label, isUrl, siteUrl, emptyHint }: { rows: any[]; label: string; isUrl?: boolean; siteUrl?: string; emptyHint: string }) {
  const [q, setQ] = useState("");
  const [page, setPage] = useState(1);
  const needle = q.trim().toLowerCase();
  const visible = needle ? rows.filter((r) => String(r.key).toLowerCase().includes(needle)) : rows;
  const columns: Column<any>[] = [
    { key: "key", header: label, render: (r) => (isUrl ? <Url href={r.key} label={shortUrl(r.key, siteUrl)} className="block max-w-lg" /> : <span className="block max-w-lg break-words font-medium text-slate-900 dark:text-slate-100">{r.key}</span>) },
    { key: "clicks", header: "Clicks", align: "right", render: (r) => fmtInt(r.clicks) },
    { key: "impressions", header: "Impressions", align: "right", render: (r) => fmtInt(r.impressions) },
    { key: "ctr", header: "CTR", align: "right", render: (r) => fmtPct(r.ctr) },
    { key: "position", header: "Avg position", align: "right", render: (r) => (r.position === null ? dash : fmtNum(r.position)) },
  ];
  if (!rows.length) return <EmptyState title={`No ${label.toLowerCase()} data`} description={emptyHint} />;
  return (
    <>
      {rows.length > 10 && <div className="border-b border-slate-100 p-3 dark:border-slate-800"><SearchInput value={q} onChange={(v) => { setQ(v); setPage(1); }} placeholder={`Filter ${label.toLowerCase()}…`} /></div>}
      <DataTable dense columns={columns} rows={visible.slice((page - 1) * PER_PAGE, page * PER_PAGE)} rowKey={(r) => r.key} />
      {visible.length > 0 && <Pagination page={page} perPage={PER_PAGE} total={visible.length} onPage={setPage} />}
    </>
  );
}

type PerfTab = "queries" | "pages" | "countries" | "devices" | "appearance";

function Performance({ site }: { site: Site }) {
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [tab, setTab] = useState<PerfTab>("queries");
  const perf = useQuery({
    queryKey: ["gsc", site.id, "performance", start, end],
    queryFn: () => api.get(`/sites/${site.id}/gsc/performance`, { start, end }),
    placeholderData: (prev) => prev,
  });
  const invalidRange = !!start && !!end && start > end;

  if (perf.isLoading) return <Card><Spinner /></Card>;
  if (perf.error) return <ErrorBox error={perf.error} onRetry={() => perf.refetch()} />;
  const d = perf.data;
  if (!d?.has_data) {
    return <Card><EmptyState icon={<BarChart3 className="h-6 w-6" />} title="No Search Console data yet"
      description="Connect and sync, or import a performance CSV above." /></Card>;
  }
  const t = d.totals ?? {};
  const p = d.previous;
  const range = d.range ?? {};
  const hasPrev = !!p && (p.impressions > 0 || p.clicks > 0);

  return (
    <div className="space-y-3">
      <Card padded={false}
        title={<span className="inline-flex items-center gap-2">Performance <DataBadge kind="measured" /></span>}
        description={d.dated ? `${fmtDate(range.start)} to ${fmtDate(range.end)} · data available ${fmtDate(range.available_start)} to ${fmtDate(range.available_end)}` : "The stored data has no dates, so totals cover everything imported."}
        actions={d.dated ? (
          <div className="flex flex-wrap items-center gap-2">
            <Input type="date" aria-label="Start date" className="h-8 w-auto text-xs" value={start} min={range.available_start ?? undefined} max={range.available_end ?? undefined} onChange={(e) => setStart(e.target.value)} />
            <span className="text-xs text-slate-400">to</span>
            <Input type="date" aria-label="End date" className="h-8 w-auto text-xs" value={end} min={range.available_start ?? undefined} max={range.available_end ?? undefined} onChange={(e) => setEnd(e.target.value)} />
            {(start || end) && <Button size="sm" variant="ghost" onClick={() => { setStart(""); setEnd(""); }}>Reset</Button>}
          </div>
        ) : undefined}>
        <div className="space-y-3 p-3.5">
          {invalidRange && <Notice tone="warn">The start date is after the end date.</Notice>}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Stat label="Clicks" value={fmtInt(t.clicks)} hint={d.dated ? <Change now={t.clicks} before={hasPrev ? p.clicks : null} kind="relative" /> : undefined} />
            <Stat label="Impressions" value={fmtInt(t.impressions)} hint={d.dated ? <Change now={t.impressions} before={hasPrev ? p.impressions : null} kind="relative" /> : undefined} />
            <Stat label="CTR" value={fmtPct(t.ctr)} hint={d.dated ? <Change now={t.ctr} before={hasPrev ? p.ctr : null} kind="points" /> : undefined} />
            <Stat label="Avg position" value={t.position === null || t.position === undefined ? "–" : fmtNum(t.position)} tooltip="Impression-weighted average. Lower is better."
              hint={d.dated ? <Change now={t.position ?? null} before={hasPrev ? p.position : null} kind="position" /> : undefined} />
          </div>
          {d.dated ? ((d.series ?? []).length ? (
            // Two measures on very different scales: two small charts, never one chart with two y-axes.
            <div className="grid gap-3 lg:grid-cols-2">
              {([["clicks", "Clicks", chartColors[0]], ["impressions", "Impressions", chartColors[3]]] as const).map(([key, label, color]) => (
                <figure key={key} className="min-w-0">
                  <figcaption className="mb-1 flex items-center gap-1.5 text-xs font-medium text-slate-600 dark:text-slate-300"><span className="h-0.5 w-3 rounded" style={{ background: color }} />{label} per day</figcaption>
                  <ResponsiveContainer width="100%" height={170}>
                    <LineChart data={d.series} margin={{ top: 4, right: 8, left: 0, bottom: 0 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#94a3b833" vertical={false} />
                      <XAxis dataKey="date" tick={{ fontSize: 11, fill: "#94a3b8" }} tickLine={false} minTickGap={32} tickFormatter={(v: string) => v.slice(5)} />
                      <YAxis tick={{ fontSize: 11, fill: "#94a3b8" }} tickLine={false} axisLine={false} width={44} allowDecimals={false} />
                      <ChartTooltip contentStyle={{ background: "#0f172a", border: "none", borderRadius: 8, color: "#f8fafc", fontSize: 12 }} labelFormatter={(v) => fmtDate(String(v))}
                        formatter={(value: any) => [fmtInt(Number(value)), label]} />
                      <Line type="monotone" dataKey={key} name={label} stroke={color} strokeWidth={2} dot={false} />
                    </LineChart>
                  </ResponsiveContainer>
                </figure>
              ))}
            </div>
          ) : <EmptyState title="No rows in this date range" description="Choose a range inside the available data." />) : (
            <Notice>No dates in the stored rows, so no trend or period comparison. Sync, or import a CSV with a Date column.</Notice>
          )}
          <SyncFacts d={d} />
          {d.note && <Notice>{d.note}</Notice>}
        </div>
      </Card>

      <Card padded={false}>
        <div className="px-3 pt-2">
          <Tabs<PerfTab> value={tab} onChange={setTab} tabs={[
            { id: "queries", label: "Queries", count: (d.queries ?? []).length },
            { id: "pages", label: "Pages", count: (d.pages ?? []).length },
            { id: "countries", label: "Countries", count: (d.countries ?? []).length },
            { id: "devices", label: "Devices", count: (d.devices ?? []).length },
            { id: "appearance", label: "Search appearance", count: (d.appearance ?? []).length },
          ]} />
        </div>
        {tab === "queries" && <DimensionTable key="q" rows={d.queries ?? []} label="Query" emptyHint="The stored data has no query dimension. Import Queries.csv or sync through the API." />}
        {tab === "pages" && <DimensionTable key="p" rows={d.pages ?? []} label="Page" isUrl siteUrl={site.url} emptyHint="The stored data has no page dimension. Import Pages.csv or sync through the API." />}
        {tab === "countries" && <DimensionTable key="c" rows={d.countries ?? []} label="Country" emptyHint="No country data. Import Countries.csv or sync through the API." />}
        {tab === "devices" && <DimensionTable key="d" rows={d.devices ?? []} label="Device" emptyHint="No device data. Import Devices.csv or sync through the API." />}
        {tab === "appearance" && <DimensionTable key="a" rows={d.appearance ?? []} label="Search appearance" emptyHint="No search-appearance data. It is reported only when Google shows special result types for your site." />}
      </Card>
    </div>
  );
}

/* ------------------------------------------------------------------ insights */
type InsightTab = "opportunities" | "declining_queries" | "declining_pages" | "new_queries" | "lost_queries" | "cannibalisation";

function PagedTable({ columns, rows, rowKey, empty }: { columns: Column<any>[]; rows: any[]; rowKey: (r: any, i: number) => string | number; empty: ReactNode }) {
  const [page, setPage] = useState(1);
  if (!rows.length) return <>{empty}</>;
  return (
    <>
      <DataTable dense columns={columns} rows={rows.slice((page - 1) * PER_PAGE, page * PER_PAGE)} rowKey={rowKey} />
      <Pagination page={page} perPage={PER_PAGE} total={rows.length} onPage={setPage} />
    </>
  );
}

function AiDecline({ siteId }: { siteId: number }) {
  const run = useMutation({ mutationFn: () => api.post("/ai/run", { task: "ranking_decline", site_id: siteId }) });
  return (
    <Card title="AI explanation of declines" description="From declining and lost queries plus audit findings"
      actions={<Button size="sm" icon={<Sparkles className="h-3.5 w-3.5" />} loading={run.isPending} onClick={() => run.mutate()}>Explain decline with AI</Button>}>
      {run.isPending ? <Spinner label="Generating…" /> : run.error ? (
        <div className="space-y-2">
          <ErrorBox error={run.error} onRetry={() => run.mutate()} />
          {run.error instanceof ApiError && run.error.status === 400 && (
            <p className="text-xs text-slate-500 dark:text-slate-400">This needs an AI provider configured in <Link to="/settings" className="font-medium text-brand-700 hover:underline dark:text-brand-300">Settings</Link> and dated Search Console data covering two comparison periods.</p>
          )}
        </div>
      ) : run.data ? (
        <div className="space-y-3">
          <AiText text={run.data.output} />
          <p className="border-t border-slate-100 pt-2 text-xs text-slate-500 dark:border-slate-800 dark:text-slate-400">{run.data.provider}{run.data.model ? ` · ${run.data.model}` : ""}. {run.data.grounding}</p>
        </div>
      ) : <p className="text-sm text-slate-500 dark:text-slate-400">Ask the configured language model for likely causes and next steps, grounded in the measured data.</p>}
    </Card>
  );
}

function Insights({ site }: { site: Site }) {
  const [days, setDays] = useState(28);
  const [tab, setTab] = useState<InsightTab>("opportunities");
  const ins = useQuery({ queryKey: ["gsc", site.id, "insights", days], queryFn: () => api.get(`/sites/${site.id}/gsc/insights`, { days }), placeholderData: (prev) => prev });

  if (ins.isLoading) return <Card><Spinner /></Card>;
  if (ins.error) return <ErrorBox error={ins.error} onRetry={() => ins.refetch()} />;
  const d = ins.data;
  if (!d?.has_data) {
    return <Card title="Insights"><EmptyState title="No query data for insights" description="Needs query-level rows: sync or import Queries.csv." /></Card>;
  }

  const pos = (v: number | null | undefined) => (v === null || v === undefined ? dash : fmtNum(v));
  const keyCell = (isUrl: boolean) => (r: any) => (isUrl ? <Url href={r.key} label={shortUrl(r.key, site.url)} className="block max-w-md" /> : <span className="block max-w-md break-words font-medium text-slate-900 dark:text-slate-100">{r.key}</span>);
  const oppColumns: Column<any>[] = [
    { key: "type", header: "Type", render: (o) => <Badge tone={o.type === "striking distance" ? "blue" : "purple"}>{o.type}</Badge> },
    { key: "query", header: "Query", render: keyCell(false) },
    { key: "impressions", header: "Impressions", align: "right", render: (o) => fmtInt(o.impressions) },
    { key: "clicks", header: "Clicks", align: "right", render: (o) => fmtInt(o.clicks) },
    { key: "position", header: "Avg position", align: "right", render: (o) => pos(o.position) },
    { key: "extra", header: <span className="inline-flex items-center gap-1.5">Extra clicks <DataBadge kind="estimated" /></span>, align: "right",
      render: (o) => <span className="font-semibold text-slate-900 dark:text-slate-100">+{fmtInt(o.estimated_extra_clicks)}</span> },
    { key: "basis", header: "Basis of the estimate", render: (o) => <span className="block max-w-xs whitespace-normal text-xs text-slate-500 dark:text-slate-400">{o.basis}</span> },
  ];
  const declineColumns = (isUrl: boolean): Column<any>[] => [
    { key: "key", header: isUrl ? "Page" : "Query", render: keyCell(isUrl) },
    { key: "change", header: "Click change", align: "right", render: (r) => <span className="font-semibold text-red-600 dark:text-red-400">{fmtInt(r.click_change)}</span> },
    { key: "clicks", header: "Clicks now / before", align: "right", render: (r) => `${fmtInt(r.clicks)} / ${fmtInt(r.previous_clicks)}` },
    { key: "impressions", header: "Impressions now / before", align: "right", render: (r) => `${fmtInt(r.impressions)} / ${fmtInt(r.previous_impressions)}` },
    { key: "position", header: "Position now / before", align: "right", render: (r) => <>{pos(r.position)} / {pos(r.previous_position)}</> },
  ];
  const plainColumns: Column<any>[] = [
    { key: "key", header: "Query", render: keyCell(false) },
    { key: "clicks", header: "Clicks", align: "right", render: (r) => fmtInt(r.clicks) },
    { key: "impressions", header: "Impressions", align: "right", render: (r) => fmtInt(r.impressions) },
    { key: "ctr", header: "CTR", align: "right", render: (r) => fmtPct(r.ctr) },
    { key: "position", header: "Avg position", align: "right", render: (r) => pos(r.position) },
  ];
  const cannibalColumns: Column<any>[] = [
    { key: "query", header: "Query", render: (c) => <span className="block max-w-xs break-words font-medium text-slate-900 dark:text-slate-100">{c.query}</span> },
    { key: "impressions", header: "Impressions", align: "right", render: (c) => fmtInt(c.impressions) },
    { key: "pages", header: "Pages sharing the impressions", render: (c) => (
      <ul className="space-y-1">
        {(c.pages ?? []).map((pg: any) => (
          <li key={pg.page} className="flex flex-wrap items-baseline gap-x-2">
            <Url href={pg.page} label={shortUrl(pg.page, site.url)} />
            <span className="text-xs tabular-nums text-slate-500 dark:text-slate-400">{fmtInt(pg.impressions)} impr. · {fmtInt(pg.clicks)} clicks · pos. {pg.position ?? "–"}</span>
          </li>
        ))}
      </ul>
    ) },
  ];
  const needDated = (what: string) => <EmptyState title={d.dated ? `No ${what}` : "Needs two comparison periods"}
    description={d.dated ? `Nothing qualified in the last ${d.window_days} days compared with the ${d.window_days} days before.` : `Comparing periods needs dated data covering at least ${d.window_days * 2} days. Sync more days, import a longer dated export, or choose a shorter window.`} />;

  return (
    <div className="space-y-3">
      <Card padded={false} title={<span className="inline-flex items-center gap-2">Insights <DataBadge kind="measured" /></span>}
        description={d.dated ? `Last ${d.window_days} days compared with the ${d.window_days} days before` : "Derived from the stored query data"}
        actions={<Select className="h-8 w-auto text-xs" value={days} onChange={(e) => setDays(Number(e.target.value))} aria-label="Comparison window">
          {[7, 14, 28, 56, 90].map((n) => <option key={n} value={n}>{n}-day window</option>)}
        </Select>}>
        <div className="px-3 pt-2">
          <Tabs<InsightTab> value={tab} onChange={setTab} tabs={[
            { id: "opportunities", label: "Opportunities", count: (d.opportunities ?? []).length },
            { id: "declining_queries", label: "Declining queries", count: (d.declining_queries ?? []).length },
            { id: "declining_pages", label: "Declining pages", count: (d.declining_pages ?? []).length },
            { id: "new_queries", label: "New queries", count: (d.new_queries ?? []).length },
            { id: "lost_queries", label: "Lost queries", count: (d.lost_queries ?? []).length },
            { id: "cannibalisation", label: "Cannibalisation", count: (d.cannibalisation ?? []).length },
          ]} />
        </div>
        {tab === "opportunities" && (
          <>
            <div className="px-3 pb-3"><Notice>“Extra clicks” is an estimate from a generic CTR-by-position curve; treat it as directional. Everything else is measured by Google.</Notice></div>
            <PagedTable key="o" columns={oppColumns} rows={d.opportunities ?? []} rowKey={(o, i) => `${o.key}-${i}`}
              empty={<EmptyState title="No opportunities found" description="No query with 20+ impressions in positions 4–20 or with low top-3 CTR." />} />
          </>
        )}
        {tab === "declining_queries" && <PagedTable key="dq" columns={declineColumns(false)} rows={d.declining_queries ?? []} rowKey={(r) => r.key} empty={needDated("declining queries")} />}
        {tab === "declining_pages" && <PagedTable key="dp" columns={declineColumns(true)} rows={d.declining_pages ?? []} rowKey={(r) => r.key} empty={needDated("declining pages")} />}
        {tab === "new_queries" && <PagedTable key="nq" columns={plainColumns} rows={d.new_queries ?? []} rowKey={(r) => r.key} empty={needDated("new queries")} />}
        {tab === "lost_queries" && <PagedTable key="lq" columns={plainColumns} rows={d.lost_queries ?? []} rowKey={(r) => r.key} empty={needDated("lost queries")} />}
        {tab === "cannibalisation" && (
          <>
            <div className="px-3 pb-3"><Notice>Queries where 2+ pages each get ≥20% of impressions (min. 50), all stored data. Needs query+page rows (API sync).</Notice></div>
            <PagedTable key="cn" columns={cannibalColumns} rows={d.cannibalisation ?? []} rowKey={(c) => c.query}
              empty={<EmptyState title="No cannibalisation detected" description="No query split across pages (or rows lack query+page)." />} />
          </>
        )}
      </Card>
      <AiDecline siteId={site.id} />
    </div>
  );
}

type OAuthState = { kind: "working" | "ok" | "error"; message?: string } | null;

/** Google sends the browser back with a one-time code in the URL fragment. It is exchanged here, with the
 *  signed-in user's token, so a consent link started by someone else cannot attach its Google account to you. */
function useOAuthReturn(onDone: () => void): OAuthState {
  const [state, setState] = useState<OAuthState>(null);
  const navigate = useNavigate();
  useEffect(() => {
    const params = new URLSearchParams(window.location.hash.replace(/^#/, ""));
    const code = params.get("gsc_code");
    const oauthState = params.get("gsc_state");
    const err = params.get("gsc_error");
    if (!code && !oauthState && !err) return;
    window.history.replaceState(null, "", window.location.pathname); // keep the code out of the address bar and history
    if (err) { setState({ kind: "error", message: "The Google connection was cancelled." }); return; }
    if (!code || !oauthState) return;
    setState({ kind: "working" });
    api.post<{ connected: boolean; kind?: string; analytics_granted?: boolean }>("/gsc/exchange", { code, state: oauthState })
      .then((r) => {
        // Google Analytics 4 also shares the client and redirect URI; it is managed in Settings → Integrations
        if (r?.kind === "ga4") { setState(null); navigate(`/settings#ga4=${r.analytics_granted === false ? "scope_missing" : "connected"}`, { replace: true }); return; }
        // Google Ads uses the same OAuth client and redirect URI; its result belongs on the keyword research page
        if (r?.kind === "ads") { setState(null); navigate("/ai-keywords#ads=connected", { replace: true }); return; }
        setState({ kind: "ok" }); onDone();
      })
      .catch((e) => setState({ kind: "error", message: e instanceof ApiError ? e.message : "Could not complete the Google connection." }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return state;
}

export default function SearchConsole() {
  const { site } = useSite();
  const qc = useQueryClient();
  const oauth = useOAuthReturn(() => {
    void qc.invalidateQueries({ queryKey: ["gsc-status"] });
    void qc.invalidateQueries({ queryKey: ["gsc-properties"] });
  });
  if (!site) return <NeedsCrawl hasSite={false} />;
  const onData = () => {
    void qc.invalidateQueries({ queryKey: ["gsc", site.id] });
    void qc.invalidateQueries({ queryKey: ["keywords", site.id] });
  };
  return (
    <div>
      <PageHeader icon={<LineChartIcon />} title="Google Search Console"
        description="Clicks, impressions, CTR and position measured by Google" />
      <div className="space-y-3">
        {oauth?.kind === "working" && <Notice>Finishing the Google connection…</Notice>}
        {oauth?.kind === "ok" && <Notice tone="success">Search Console connected.</Notice>}
        {oauth?.kind === "error" && <ErrorBox error={oauth.message ?? "The Google connection failed."} />}
        <div className="grid gap-3 xl:grid-cols-2">
          <ConnectionPanel key={`c-${site.id}`} site={site} onData={onData} />
          <ImportPanel key={`i-${site.id}`} site={site} onData={onData} />
        </div>
        <Performance key={`p-${site.id}`} site={site} />
        <Insights key={`n-${site.id}`} site={site} />
      </div>
    </div>
  );
}


/** Where the numbers come from: property type, last successful sync, stored history and anonymised queries (never shown as zero). */
export function SyncFacts({ d }: { d: any }) {
  const s = d.sync ?? {};
  const anon = d.anonymised_queries;
  const pt = d.page_totals;
  return (
    <dl className="grid gap-x-4 gap-y-1 text-xs text-slate-600 sm:grid-cols-2 dark:text-slate-300" data-testid="gsc-sync-facts">
      <div><dt className="inline font-medium">Property: </dt><dd className="inline">{s.property ?? "Not selected"}{s.property_kind ? ` (${s.property_kind === "domain" ? "Domain property" : "URL-prefix property"})` : ""}</dd></div>
      <div><dt className="inline font-medium">Last successful sync: </dt><dd className="inline">{s.last_success_at ? `${fmtDateTime(s.last_success_at)}${s.last_success_period ? ` · ${fmtDate(s.last_success_period.start)} to ${fmtDate(s.last_success_period.end)}` : ""}` : "Not available (no successful sync recorded)"}</dd></div>
      {s.last_attempt_status === "failed" && <div className="sm:col-span-2 text-red-700 dark:text-red-400"><dt className="inline font-medium">Last sync failed: </dt><dd className="inline">{s.last_error || "No error message"}</dd></div>}
      <div><dt className="inline font-medium">Stored history: </dt><dd className="inline">{s.stored_period?.start ? `${fmtDate(s.stored_period.start)} to ${fmtDate(s.stored_period.end)}` : "Not available"}</dd></div>
      <div><dt className="inline font-medium">Page-level totals (incl. anonymised queries): </dt><dd className="inline">{pt ? `${fmtInt(pt.clicks)} clicks · ${fmtInt(pt.impressions)} impressions` : "Not available (no page-level data synced)"}</dd></div>
      {anon && <div className="sm:col-span-2"><dt className="inline font-medium">Anonymised queries: </dt><dd className="inline">{fmtInt(anon.impressions)} impressions ({fmtPct(anon.share)}) are in the page totals but not in the query table. {anon.explanation}</dd></div>}
    </dl>
  );
}
