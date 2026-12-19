/** Google Analytics 4: connection card (Settings → Integrations), dashboard report and the per-page block of the page report.
 *  Every number comes from the backend's stored GA4 data; a value GA4 did not provide is shown as "Not available", never 0. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BarChart3, ExternalLink, RefreshCw } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip as ChartTooltip, XAxis, YAxis } from "recharts";
import { api } from "../lib/api";
import { type Site, useJob, useSite } from "../lib/context";
import { fmtDate, fmtDateTime, fmtInt } from "../lib/format";
import { Badge, Button, Card, chartColors, DataTable, Details, EmptyState, ErrorBox, Field, Input, Notice, Select, Spinner, StatStrip } from "./ui";
import { axisTick, tooltipStyle } from "./charts";

export const NA = "Not available";
export const gaInt = (v: number | null | undefined) => (v === null || v === undefined ? NA : fmtInt(v));
export const gaPct = (v: number | null | undefined) => (v === null || v === undefined ? NA : `${(v * 100).toFixed(1)}%`);
export function gaDuration(sec: number | null | undefined): string {
  if (sec === null || sec === undefined) return NA;
  const s = Math.round(sec);
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
}

export interface Ga4Metrics {
  total_users: number | null; active_users: number | null; new_users: number | null; sessions: number | null; engaged_sessions: number | null;
  engagement_seconds: number | null; views: number | null; key_events: number | null; engagement_rate: number | null; avg_engagement_seconds: number | null;
  avg_engagement_per_user?: number | null;
}

/** "Source: Google Analytics 4 · property … · 2026-11-08 to 2026-12-05 · synced …" shown on every GA4 report. */
export function Ga4Source({ r }: { r: { source?: string; property_id?: string | null; property_name?: string | null; start: string; end: string; last_sync_at?: string | null } }) {
  return (
    <p className="text-xs text-slate-500 dark:text-slate-400">
      Source: {r.source ?? "Google Analytics 4"}{r.property_id ? ` · property ${r.property_name ? `${r.property_name} (${r.property_id})` : r.property_id}` : ""}
      {" · "}{fmtDate(r.start)} to {fmtDate(r.end)}{r.last_sync_at ? ` · last synced ${fmtDateTime(r.last_sync_at)}` : ""}
    </p>
  );
}

const STATE_BADGE: Record<string, [string, string]> = {
  connected: ["green", "connected"], not_connected: ["gray", "not connected"], revoked: ["red", "access revoked"], scope_missing: ["amber", "permission missing"],
};

/* ------------------------------------------------------------------ Settings → Integrations → Google Analytics 4 */
export function Ga4Card() {
  const qc = useQueryClient();
  const { site } = useSite();
  const [returned] = useState(() => new URLSearchParams(window.location.hash.replace(/^#/, "")).get("ga4"));
  useEffect(() => { if (returned) window.history.replaceState(null, "", window.location.pathname); }, [returned]);
  const status = useQuery<any>({ queryKey: ["ga4-status"], queryFn: () => api.get("/ga4/status"), refetchOnWindowFocus: true });
  const st = status.data;
  const connected = st?.state === "connected";
  const connect = useMutation({ mutationFn: () => api.get<{ url: string }>("/ga4/auth-url"), onSuccess: (r) => { window.open(r.url, "_blank", "noopener"); } });
  const disconnect = useMutation({
    mutationFn: () => api.post<{ message: string }>("/ga4/disconnect"),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["ga4-status"] }); qc.removeQueries({ queryKey: ["ga4-properties"] }); void qc.invalidateQueries({ queryKey: ["plugins"] }); },
  });
  const [badge, label] = STATE_BADGE[st?.state ?? "not_connected"] ?? STATE_BADGE.not_connected;
  return (
    <Card title={<span className="inline-flex items-center gap-2"><BarChart3 className="h-4 w-4 text-amber-600" aria-hidden />Google Analytics 4</span>}
      description="Import website traffic and conversion data"
      actions={st ? <Badge tone={st.enabled ? badge : "gray"}>{st.enabled ? label : "turned off"}</Badge> : undefined}>
      {returned === "connected" && <div className="mb-3"><Notice tone="success">Google Analytics connected. Choose the GA4 property for this site below.</Notice></div>}
      {returned === "scope_missing" && <div className="mb-3"><Notice tone="warn">Google did not grant the Analytics permission. Connect again and leave “See and download your Google Analytics data” ticked.</Notice></div>}
      {status.isLoading ? <Spinner /> : status.error ? <ErrorBox error={status.error} onRetry={() => status.refetch()} /> : !st.enabled ? (
        <Notice>Google Analytics 4 is turned off on this server (GOOGLE_ANALYTICS_ENABLED=false).</Notice>
      ) : !st.client_configured ? (
        <div className="space-y-2 text-sm text-slate-600 dark:text-slate-300">
          <p>No Google OAuth client is configured. GA4 uses the same client as Search Console: an administrator adds it in the Google Search Console card above
            (or sets GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET on the server).</p>
          <SetupSteps redirect={st.redirect_uri} />
        </div>
      ) : (
        <div className="space-y-3">
          <p className="text-sm text-slate-600 dark:text-slate-300">{st.why}</p>
          {st.state === "revoked" && <Notice tone="warn">Google no longer accepts this connection (access was removed or the authorisation expired). Connect again.</Notice>}
          {st.state === "scope_missing" && <Notice tone="warn">The Analytics permission was not granted. Connect again and allow read-only Analytics access.</Notice>}
          <div className="flex flex-wrap items-center gap-2">
            <Button variant={connected ? "secondary" : "primary"} icon={<ExternalLink className="h-4 w-4" />} loading={connect.isPending} onClick={() => connect.mutate()}>
              {connected ? "Reconnect Google account" : "Connect Google Account"}</Button>
            <Button variant="ghost" icon={<RefreshCw className="h-4 w-4" />} loading={status.isFetching} onClick={() => status.refetch()}>Check connection</Button>
            {connected && <Button variant="danger" loading={disconnect.isPending} onClick={() => confirm("Disconnect Google Analytics? Imported data stays; Search Console is not affected.") && disconnect.mutate()}>Disconnect</Button>}
          </div>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Google opens in a new tab and asks only for read-only Analytics access ({st.scope.replace("https://www.googleapis.com/auth/", "")}). Permissions you already gave,
            such as Search Console, are kept. {st.connected_at ? `Connected ${fmtDateTime(new Date(st.connected_at * 1000).toISOString())}.` : ""}
            {st.client_source === "environment" ? " OAuth client: from the server environment." : ""}
          </p>
          {connect.error && <ErrorBox error={connect.error} />}
          {disconnect.data && <Notice>{disconnect.data.message}</Notice>}
          {connected && (site ? <PropertyPanel key={site.id} site={site} /> : <Notice>Add a website to choose its GA4 property.</Notice>)}
          <SetupSteps redirect={st.redirect_uri} />
        </div>
      )}
    </Card>
  );
}

function SetupSteps({ redirect }: { redirect: string }) {
  const ext = (href: string, text: string) => <a href={href} target="_blank" rel="noreferrer" className="font-medium text-brand-700 hover:underline dark:text-brand-300">{text}</a>;
  return (
    <Details summary="Google Cloud setup" className="text-xs">
      <ol className="list-decimal space-y-1 pl-5 text-xs text-slate-600 dark:text-slate-400">
        <li>In the Google Cloud project of your OAuth client, enable the {ext("https://console.cloud.google.com/apis/library/analyticsdata.googleapis.com", "Google Analytics Data API")} and
          the {ext("https://console.cloud.google.com/apis/library/analyticsadmin.googleapis.com", "Google Analytics Admin API")} (the Admin API lists your properties; without it, enter the property ID by hand).</li>
        <li>OAuth consent screen → Data access: add the scope <code>…/auth/analytics.readonly</code>. While the app is in “Testing”, add each Google account under Test users.</li>
        <li>The OAuth client (type Web application) keeps the same redirect URI as Search Console: <code className="break-all">{redirect}</code>, and your app address as an authorised JavaScript origin.</li>
        <li>For use by people outside your test users, publish the consent screen; Google may require verification for the Analytics scope. QRM is not Google-verified unless you complete that verification for your own project.</li>
      </ol>
    </Details>
  );
}

function PropertyPanel({ site }: { site: Site }) {
  const qc = useQueryClient();
  const info = useQuery<any>({ queryKey: ["ga4-site", site.id], queryFn: () => api.get(`/sites/${site.id}/ga4`) });
  const props = useQuery<any>({ queryKey: ["ga4-properties"], queryFn: () => api.get("/ga4/properties"), retry: false });
  const link = info.data?.link;
  const [choice, setChoice] = useState("");
  const [manual, setManual] = useState("");
  const [jobId, setJobId] = useState<number | null>(null);
  const [syncDone, setSyncDone] = useState<any>(null);
  useEffect(() => { setChoice(link?.property_id ?? ""); }, [link?.property_id]);
  const refresh = () => { void qc.invalidateQueries({ queryKey: ["ga4-site", site.id] }); void qc.invalidateQueries({ queryKey: ["ga4-report", site.id] }); };
  const list: any[] = props.data?.properties ?? [];
  const select = useMutation({
    mutationFn: (pid: string) => {
      const p = list.find((x) => x.property_id === pid);
      return api.put(`/sites/${site.id}/ga4/property`, { property_id: pid, property_name: p?.display_name ?? "", account_name: p?.account_name ?? "" });
    },
    onSuccess: () => { setManual(""); refresh(); },
  });
  const test = useMutation({ mutationFn: () => api.post<any>(`/sites/${site.id}/ga4/test`), onSuccess: refresh });
  const remove = useMutation({ mutationFn: () => api.del(`/sites/${site.id}/ga4/property`), onSuccess: refresh });
  const sync = useMutation({ mutationFn: (body: object) => api.post<{ job_id: number }>(`/sites/${site.id}/ga4/sync`, body), onSuccess: (r) => { setSyncDone(null); setJobId(r.job_id); } });
  const job = useJob(jobId, (j) => { setJobId(null); setSyncDone(j); refresh(); });
  const syncing = sync.isPending || !!jobId;
  if (info.isLoading) return <Spinner />;
  if (info.error) return <ErrorBox error={info.error} onRetry={() => info.refetch()} />;
  const options = link && !list.some((p) => p.property_id === link.property_id) ? [{ property_id: link.property_id, display_name: link.property_name || link.property_id, account_name: link.account_name }, ...list] : list;
  return (
    <div className="space-y-3 rounded-lg border border-slate-200 p-3 dark:border-slate-800">
      <div className="text-sm font-medium text-slate-900 dark:text-slate-100">Property for {site.name}</div>
      {props.error && <Notice tone="warn">Could not list your GA4 properties: {props.error instanceof Error ? props.error.message : "error"} Enter the property ID by hand instead.</Notice>}
      <div className="grid gap-3 md:grid-cols-12 md:items-end">
        <Field label="Select GA4 property" className="md:col-span-7" hint={props.isLoading ? "Loading your properties…" : !list.length && !props.error ? "This Google account cannot see any GA4 property." : undefined}>
          <Select value={choice} onChange={(e) => setChoice(e.target.value)} disabled={props.isLoading}>
            <option value="">Select a property…</option>
            {options.map((p) => <option key={p.property_id} value={p.property_id}>{p.display_name} ({p.property_id}){p.account_name ? ` · ${p.account_name}` : ""}</option>)}
          </Select>
        </Field>
        <div className="md:col-span-5"><Button variant="primary" disabled={!choice || choice === link?.property_id} loading={select.isPending && !manual} onClick={() => select.mutate(choice)}>Use this property</Button></div>
      </div>
      <Details summary="Enter the property ID by hand" className="text-xs">
        <div className="mt-2 flex flex-wrap items-end gap-2">
          <Field label="GA4 property ID" hint="Numeric, from GA4 → Admin → Property details (not the G-… measurement ID).">
            <Input value={manual} onChange={(e) => setManual(e.target.value)} placeholder="123456789" inputMode="numeric" className="!w-48" />
          </Field>
          <Button disabled={!manual.trim()} loading={select.isPending && !!manual} onClick={() => select.mutate(manual.trim())}>Check and use</Button>
        </div>
      </Details>
      {select.error && <ErrorBox error={select.error} />}
      {link ? (
        <div className="space-y-2 text-sm">
          <div className="flex flex-wrap gap-x-4 gap-y-1 text-slate-700 dark:text-slate-300">
            <span>Property: <b>{link.property_name || "—"}</b> <code className="text-xs">{link.property_id}</code></span>
            {link.time_zone && <span className="text-xs text-slate-500">Time zone {link.time_zone}</span>}
            <span className="text-xs text-slate-500">Last sync: {link.last_sync_at ? fmtDateTime(link.last_sync_at) : "never"}
              {link.synced_start ? ` · data ${fmtDate(link.synced_start)} to ${fmtDate(link.synced_end)}` : ""}</span>
            <Badge tone={SYNC_TONE[link.last_sync_status] ?? "gray"}>{SYNC_TEXT[link.last_sync_status] ?? link.last_sync_status}</Badge>
          </div>
          {link.key_events_configured && !link.key_events_configured.length && <Notice tone="warn">No key events are marked in this property, so conversions will show as not available. Mark the events that matter as key events in GA4 → Admin → Events.</Notice>}
          {link.partial_message && <Notice>{link.partial_message}</Notice>}
          {link.last_error && <Notice tone="warn">{link.last_error}</Notice>}
          <ImportedMetrics reports={link.reports} />
          <div className="flex flex-wrap gap-2">
            <Button loading={test.isPending} onClick={() => test.mutate()}>Test connection</Button>
            <Button variant="primary" icon={<RefreshCw className="h-4 w-4" />} loading={syncing} onClick={() => sync.mutate({})}>Sync now</Button>
            <Button loading={syncing} onClick={() => sync.mutate({ days: 90 })} title="Re-import the last 90 days">Re-import 90 days</Button>
            <Button variant="ghost" loading={remove.isPending} onClick={() => confirm("Remove this property from the site? Its imported GA4 data for this site is deleted.") && remove.mutate()}>Remove property</Button>
          </div>
          {syncing && <p className="text-xs text-slate-500">{job?.message ?? "Importing from Google Analytics…"}</p>}
          {test.data && <Notice tone="success">{test.data.message}</Notice>}
          {(test.error || sync.error || remove.error) && <ErrorBox error={test.error ?? sync.error ?? remove.error} />}
          {syncDone?.status === "completed" && <Notice tone="success">Imported {syncDone.result.start} to {syncDone.result.end}. See it on the <Link to="/" className="font-medium underline">Dashboard</Link>.</Notice>}
          {syncDone?.status === "failed" && <ErrorBox error={(syncDone.error ?? "The sync failed.").replace(/^Ga4Error: /, "")} />}
        </div>
      ) : <p className="text-xs text-slate-500">No property chosen yet. Choosing one runs a test request with your Google access first.</p>}
    </div>
  );
}

const SYNC_TONE: Record<string, string> = { ok: "green", partial: "amber", error: "red", never: "gray" };
const SYNC_TEXT: Record<string, string> = { ok: "sync ok", partial: "sync partly done", error: "sync failed", never: "not synced" };
const REPORT_TONE: Record<string, string> = { ok: "green", partial: "amber", no_data: "gray", error: "red" };
interface ReportStatus { label: string; status: string; status_text: string; loaded: string[]; not_supported: string[]; message: string | null }

/** Which metrics each GA4 report actually returned, in plain words (never raw API metric names). */
export function ImportedMetrics({ reports }: { reports?: Record<string, ReportStatus> }) {
  const list = Object.values(reports ?? {});
  if (!list.length) return null;
  return (
    <Details summary="Metrics imported in the last sync" className="text-xs">
      <ul className="mt-1 space-y-1">
        {list.map((r) => (
          <li key={r.label} className="flex flex-wrap items-baseline gap-x-2">
            <span className="font-medium text-slate-800 dark:text-slate-200">{r.label}</span>
            <Badge tone={REPORT_TONE[r.status] ?? "gray"}>{r.status_text}</Badge>
            {r.loaded.length > 0 && r.status !== "no_data" && <span className="text-slate-600 dark:text-slate-400">{r.loaded.join(", ")}</span>}
            {r.not_supported.length > 0 && <span className="text-slate-500">· not supported here: {r.not_supported.join(", ")}</span>}
          </li>
        ))}
      </ul>
    </Details>
  );
}

/* ------------------------------------------------------------------ dashboard */
const RANGES = [7, 28, 30, 90];

export function Ga4Dashboard({ site }: { site: Site }) {
  const [days, setDays] = useState(28);
  const [custom, setCustom] = useState<{ start: string; end: string } | null>(null);
  const [draft, setDraft] = useState({ start: "", end: "" });
  const qs = custom ? `start=${custom.start}&end=${custom.end}` : `days=${days}`;
  const q = useQuery<any>({ queryKey: ["ga4-report", site.id, qs], queryFn: () => api.get(`/sites/${site.id}/ga4/report?${qs}`) });
  const head = (
    <div className="flex flex-wrap items-center gap-1">
      {RANGES.map((n) => <Button key={n} size="sm" variant={!custom && days === n ? "primary" : "ghost"} onClick={() => { setCustom(null); setDays(n); }}>{n} days</Button>)}
      <Input type="date" aria-label="Custom start date" value={draft.start} onChange={(e) => setDraft({ ...draft, start: e.target.value })} className="!w-36 !py-1 text-xs" />
      <Input type="date" aria-label="Custom end date" value={draft.end} onChange={(e) => setDraft({ ...draft, end: e.target.value })} className="!w-36 !py-1 text-xs" />
      <Button size="sm" variant={custom ? "primary" : "ghost"} disabled={!draft.start || !draft.end} onClick={() => setCustom(draft)}>Apply</Button>
    </div>
  );
  const r = q.data;
  return (
    <Card title="Google Analytics 4" description="Traffic, engagement and key events measured by GA4" actions={r?.available ? head : undefined}>
      {q.isLoading ? <Spinner /> : q.error ? <ErrorBox error={q.error} onRetry={() => q.refetch()} /> : !r.available ? (
        <EmptyState icon={<BarChart3 className="h-6 w-6" />} title="No Google Analytics 4 data" description={`${r.reason} Connect Google Analytics and choose a property in Settings → Integrations.`}
          action={<Link to="/settings" className="text-sm font-medium text-brand-700 hover:underline dark:text-brand-300">Open Settings</Link>} />
      ) : <Ga4Body r={r} origin={site.url.replace(/\/+$/, "")} />}
    </Card>
  );
}

function Ga4Body({ r, origin }: { r: any; origin: string }) {
  const t: Ga4Metrics = r.totals;
  const d = r.definitions ?? {};
  const org = r.organic as (Ga4Metrics & { name: string }) | null;
  return (
    <div className="space-y-3">
      <Ga4Source r={r} />
      <StatStrip items={[
        { label: "Users", value: gaInt(t.total_users), tooltip: d.total_users },
        { label: "Active users", value: gaInt(t.active_users), tooltip: d.active_users },
        { label: "New users", value: gaInt(t.new_users), tooltip: d.new_users },
        { label: "Sessions", value: gaInt(t.sessions), tooltip: d.sessions },
        { label: "Engaged sessions", value: gaInt(t.engaged_sessions), tooltip: d.engaged_sessions },
        { label: "Engagement rate", value: gaPct(t.engagement_rate), tooltip: d.engagement_rate },
        { label: "Avg. engagement time", value: gaDuration(t.avg_engagement_per_user), tooltip: d.avg_engagement_per_user },
        { label: "Avg. engagement / session", value: gaDuration(t.avg_engagement_seconds), tooltip: d.avg_engagement_seconds },
        { label: "Views", value: gaInt(t.views), tooltip: d.views },
        { label: "Key events", value: gaInt(t.key_events), tooltip: d.key_events },
        { label: "Organic sessions", value: org ? gaInt(org.sessions) : NA, tooltip: "Sessions in GA4's “Organic Search” default channel group." },
      ]} />
      {r.notes?.map((n: string) => <Notice key={n}>{n}</Notice>)}
      <ImportedMetrics reports={r.metric_status} />
      <div className="grid gap-3 xl:grid-cols-2">
        <div>
          <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-slate-500">Sessions per day</h3>
          {r.trend.length ? (
            <ResponsiveContainer width="100%" height={200}>
              <LineChart data={r.trend} margin={{ top: 8, right: 12, bottom: 4, left: -16 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" vertical={false} />
                <XAxis dataKey="date" tick={axisTick} tickFormatter={(v) => String(v).slice(5)} minTickGap={24} />
                <YAxis tick={axisTick} allowDecimals={false} />
                <ChartTooltip contentStyle={tooltipStyle} />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Line type="monotone" dataKey="sessions" name="All sessions" stroke={chartColors[0]} strokeWidth={2} dot={false} />
                <Line type="monotone" dataKey="organic_sessions" name="Organic search sessions" stroke={chartColors[1]} strokeWidth={2} dot={false} />
              </LineChart>
            </ResponsiveContainer>
          ) : <p className="py-8 text-center text-xs text-slate-500">No daily data in this range.</p>}
        </div>
        <div>
          <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-slate-500">Acquisition by channel</h3>
          <MetricTable rows={r.channels} nameLabel="Channel" />
        </div>
      </div>
      <div>
        <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-slate-500">Top landing pages (all channels)</h3>
        <MetricTable rows={r.landing_pages.slice(0, 15)} nameLabel="Landing page" origin={origin} />
      </div>
      <div className="grid gap-3 xl:grid-cols-2">
        <div><h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-slate-500">Devices</h3><MetricTable rows={r.devices} nameLabel="Device" /></div>
        <div><h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-slate-500">Countries</h3><MetricTable rows={r.countries.slice(0, 10)} nameLabel="Country" /></div>
      </div>
    </div>
  );
}

function MetricTable({ rows, nameLabel, origin }: { rows: (Ga4Metrics & { name: string })[]; nameLabel: string; origin?: string }) {
  const cell = (v: ReactNode) => <span className="tabular-nums">{v}</span>;
  return (
    <DataTable dense rows={rows} rowKey={(x) => x.name} empty="No data in this range."
      columns={[
        { key: "name", header: nameLabel, render: (x) => origin && x.name.startsWith("/") ? <Link to={`/page-report?url=${encodeURIComponent(origin + x.name)}`} title="Open the page report" className="break-all text-brand-700 hover:underline dark:text-brand-300">{x.name}</Link> : <span className="break-all">{x.name}</span> },
        { key: "sessions", header: "Sessions", render: (x) => cell(gaInt(x.sessions)) },
        { key: "users", header: "Users", render: (x) => cell(gaInt(x.total_users)) },
        { key: "views", header: "Views", render: (x) => cell(gaInt(x.views)) },
        { key: "er", header: "Engagement", render: (x) => cell(gaPct(x.engagement_rate)) },
        { key: "time", header: "Avg. time", render: (x) => cell(gaDuration(x.avg_engagement_seconds)) },
        { key: "ke", header: "Key events", render: (x) => cell(gaInt(x.key_events)) },
      ]} />
  );
}

/* ------------------------------------------------------------------ page report block */
export function Ga4PageBlock({ ga, gsc }: { ga: any; gsc?: any }) {
  if (!ga) return null;
  if (!ga.available) {
    return (
      <Card title="Visitor behaviour (Google Analytics 4)">
        <p className="text-sm text-slate-600 dark:text-slate-300">{ga.reason}</p>
        <Link to="/settings" className="mt-1 inline-block text-xs font-medium text-brand-700 hover:underline dark:text-brand-300">Settings → Integrations → Google Analytics 4</Link>
      </Card>
    );
  }
  const org = ga.organic, all = ga.all_channels, prev = ga.previous?.organic;
  const delta = prev && prev.sessions ? ((org.sessions ?? 0) - prev.sessions) / prev.sessions : null;
  return (
    <Card title="Visitor behaviour (Google Analytics 4)" description={`Sessions that started on ${ga.matched_paths.join(", ")}`}>
      <div className="space-y-2">
        <Ga4Source r={ga} />
        <StatStrip items={[
          { label: "Organic sessions", value: gaInt(org.sessions), tooltip: "Landing sessions from GA4's Organic Search channel" },
          { label: "Organic users", value: gaInt(org.users), tooltip: "From GA4's own total for the period; not available for other ranges or when several paths match" },
          { label: "Engagement rate (organic)", value: gaPct(org.engagement_rate), tooltip: ga.definitions?.engagement_rate },
          { label: "Site organic average", value: gaPct(ga.site_engagement_rate) },
          { label: "Avg. engagement / session", value: gaDuration(org.avg_engagement_seconds) },
          { label: "Key events (organic)", value: gaInt(org.key_events) },
          { label: "All-channel sessions", value: gaInt(all.sessions) },
          { label: "Change vs previous period", value: delta === null ? NA : `${delta >= 0 ? "+" : ""}${(delta * 100).toFixed(0)}%`,
            tone: delta === null ? undefined : delta >= 0 ? "good" : "warn" },
        ]} />
        {gsc?.available && gsc.page_totals && (
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Search Console for comparison: {fmtInt(gsc.page_totals.clicks)} clicks and {fmtInt(gsc.page_totals.impressions)} impressions ({fmtDate(gsc.start)} to {fmtDate(gsc.end)}).
            Clicks and GA4 sessions are counted differently and are never identical.
          </p>
        )}
        {ga.notes?.map((n: string) => <Notice key={n}>{n}</Notice>)}
      </div>
    </Card>
  );
}
