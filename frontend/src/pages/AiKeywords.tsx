import { TrendingUp as TrendingUpIcon } from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, FileDown, Link2, Play, PlugZap, RefreshCw, Unplug } from "lucide-react";
import { Fragment, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip as ChartTooltip, XAxis, YAxis } from "recharts";
import {
  DataSourceLine, HELP, IntentBadge, IntentClassBadge, Label, LocationLine, MonthlyChart, NA, PriorityBadge, ScoreBreakdown, SourceBadge, StructuredRec, int, money, show,
} from "../components/keywordResearch";
import { ComparisonTable, DistChart, GapsTab, ProvenanceTable, SummaryPanel, distributions } from "../components/keywordInsights";
import { EvidenceSummary, KeywordEvidence } from "../components/keywordEvidence";
import { DiscoveryOutcome } from "../components/discoveryInputs";
import { ResearchStatus } from "../components/researchStatus";
import { OfferAnalysis } from "../components/competitorReview";
import { Badge, Button, Card, Details, EmptyState, ErrorBox, Field, Input, Notice, PageHeader, ProgressBar, Select, Spinner, StatStrip, Tabs, AiText } from "../components/ui";
import { api } from "../lib/api";
import { useSite } from "../lib/context";

const ACTIONS: Record<string, string> = {
  "Optimize Existing Page": "Get more clicks: improve the title and description", "Improve Existing Content": "Rank higher: strengthen your page",
  "Create New Landing Page": "Create a new service page", "Create Blog Article": "Write a blog article", "Monitor Keyword": "Nothing to do now: keep watching",
  "Ignore (off-topic)": "Not about your services: ignore", "Consolidate Pages": "Choose one page: several of yours compete",
};
const VIEWS: [string, string, (r: any) => boolean][] = [
  ["all", "All keywords", (r) => !r.off_topic], ["high", "Do these first", (r) => r.priority === "High" && !r.off_topic],
  ["gap", "Competitors have, you don’t", (r) => !!r.gap], ["have", "Already in Google for you", (r) => !!r.gsc && !r.off_topic],
  ["up", "Searches rising", (r) => r.trend === "rising"], ["down", "Losing clicks", (r) => !!r.declining], ["off", "Off-topic Search Console queries", (r) => !!r.off_topic],
];
const SORTS: [string, string][] = [["score", "Most important first"], ["volume", "Most searched first"], ["bid_high", "Highest ad bid first"],
  ["competition_index", "Most ad competition first"], ["difficulty", "Hardest first"], ["keyword", "A to Z"]];
type Tab = "overview" | "keywords" | "clusters" | "gaps" | "competitors" | "recommendations";
const DIFF: [string, string, (d: any) => boolean][] = [["easy", "Easy (0-29)", (d) => d !== null && d !== undefined && d < 30],
  ["medium", "Medium (30-59)", (d) => d !== null && d !== undefined && d >= 30 && d < 60], ["hard", "Hard (60+)", (d) => d !== null && d !== undefined && d >= 60],
  ["none", "Not measured", (d) => d === null || d === undefined]];
const PAGE = 50;
type Provider = { key: string; name: string; state: string; ready: boolean; detail: string; last_check: string | null; last_success: string | null;
  last_data_at: string | null; error: string | null; action: string | null; required: boolean };
const STATE_LABEL: Record<string, string> = { configured: "Configured, not tested", temporarily_unavailable: "Temporarily unavailable", failed: "Failed",
  not_configured: "Not configured", stale: "Stale" };
const fmtWhen = (iso: string) => String(iso).slice(0, 16).replace("T", " ");
const SOURCE_TONE: Record<string, string> = { failed: "red", temporarily_unavailable: "amber", stale: "amber", configured: "gray", not_configured: "gray" };
const INTENT_OPTIONS: [string, string][] = [["informational", "Informational"], ["commercial_investigation", "Commercial investigation"], ["transactional", "Transactional"],
  ["local_commercial", "Local commercial"], ["navigational", "Navigational"], ["branded", "Branded"]];
const MAPPING: Record<string, string> = { improve: "Improve the existing page", create: "Create a new page", consolidate: "Choose one of your competing pages",
  monitor: "Watch", ignore: "Ignore" };

/** Missing values always sort last, whatever the direction. */
export function sortRows(rows: any[], key: string): any[] {
  return [...rows].sort((a, b) => {
    if (key === "keyword") return String(a.keyword).localeCompare(String(b.keyword));
    const x = key === "bid_high" ? a.bid_high ?? a.cpc : a[key];
    const y = key === "bid_high" ? b.bid_high ?? b.cpc : b[key];
    const nx = x === null || x === undefined, ny = y === null || y === undefined;
    if (nx || ny) return nx === ny ? 0 : nx ? 1 : -1;
    return Number(y) - Number(x);
  });
}

export default function AiKeywords() {
  const { site } = useSite();
  const [picked, setPicked] = useState<number>();
  const [tab, setTab] = useState<Tab>("overview");
  const [exclude, setExclude] = useState<string[]>([]);
  const [refresh, setRefresh] = useState(false);
  const [useAi, setUseAi] = useState(true);
  const [scheduled, setScheduled] = useState<string | null>(null);
  const [adsReturn] = useState(() => window.location.hash.includes("ads=connected"));
  useEffect(() => { if (adsReturn) window.history.replaceState(null, "", window.location.pathname); }, [adsReturn]);
  useEffect(() => { setExclude([]); setPicked(undefined); }, [site?.id]);
  const runs = useQuery<any[]>({ queryKey: ["kwr", site?.id], enabled: !!site, refetchInterval: (q) => ((q.state.data ?? []).some((r: any) => ["queued", "running"].includes(r.status)) ? 2000 : 15000),
    queryFn: () => api.get(`/sites/${site!.id}/keyword-research`) });
  const setup = useQuery<any>({ queryKey: ["kwr-setup", site?.id], enabled: !!site, staleTime: 600000, queryFn: () => api.get(`/sites/${site!.id}/keyword-research/status`) });
  const qc = useQueryClient();
  const liveTest = useMutation({ mutationFn: () => api.get<any>(`/sites/${site!.id}/keyword-research/status?test=true`),
    onSuccess: (d) => qc.setQueryData(["kwr-setup", site?.id], d) });
  const start = useMutation({ mutationFn: () => api.post(`/sites/${site!.id}/keyword-research`, { exclude, refresh, use_ai: useAi }), onSuccess: () => { setPicked(undefined); runs.refetch(); } });
  const schedule = useMutation({ mutationFn: (days: number) => api.put(`/sites/${site!.id}/keyword-research/schedule`, { days }),
    onSuccess: (_d, days) => setScheduled(days ? `Saved: the research will run again every ${days === 7 ? "week" : "month"}.` : "Saved: automatic research is off.") });
  const mine = runs.data ?? [];
  const run = mine.find((r) => r.id === picked) ?? mine[0];
  const job = useQuery<any>({ queryKey: ["kwr-job", run?.id, run?.status], enabled: run?.status === "completed", queryFn: () => api.get(`/jobs/${run.id}`) });
  if (!site) return <EmptyState title="Add a website first" description="Add your website under Sites, crawl it, then come back here." />;
  const busy = ["queued", "running"].includes(run?.status);
  const report = run?.status === "completed" ? job.data?.result : undefined;
  // Per-provider tested state when the server reports it: only "available" (tested and returning data) counts as ready.
  const providers: Provider[] | undefined = Array.isArray(setup.data?.providers) ? setup.data.providers : undefined;
  const checks = providers
    ? providers.map((p) => ({ name: p.name, value: p.detail, ok: p.state === "available", state: p.state, provider: p }))
    : Object.entries(setup.data ?? {}).filter(([, v]) => typeof v === "string")
      .map(([name, value]) => ({ name, value: String(value), ok: /^(Yes|searxng at)/.test(String(value)), state: undefined as string | undefined, provider: undefined as Provider | undefined }));
  const ready = checks.filter((c) => c.ok).length;
  // Folded once everything is ready; opens by itself while something still needs setup.
  const setupOpen = !setup.data || ready < checks.length || adsReturn;
  return (
    <>
      <PageHeader icon={<TrendingUpIcon />} title="AI Keywords & Trends" description={<>What your customers search for, and what to do about it · no keywords needed{report?.location && <> · <LocationLine location={report.location.name} language={report.language?.name} /></>} · <Link className="underline" to="/strategy">SEO Strategy</Link></>} />
      <div className="space-y-3">
        {adsReturn && <Notice tone="success">Google Ads connected. Click “Test with real data” to see what Google returns.</Notice>}
        <ResearchStatus siteId={site.id} />
        <Details key={setupOpen ? "open" : "closed"} defaultOpen={setupOpen}
          className="rounded-xl border border-line bg-surface px-3.5 py-2.5 shadow-sm"
          summary={<span className="text-sm font-semibold text-fg">Step 1: Data sources{setup.data && <span className="ml-2 font-normal text-fg-muted">{ready} of {checks.length} ready</span>}</span>}>
        <div className="mt-2 space-y-3">
          <Card title="What is ready" description="Only a crawl is required; each missing item means less data"
            actions={<div className="flex flex-wrap gap-2">
              <Button size="sm" icon={<RefreshCw className="h-3.5 w-3.5" />} loading={setup.isFetching} onClick={() => setup.refetch()}>Check again</Button>
              {providers && <Button size="sm" variant="ghost" loading={liveTest.isPending} onClick={() => liveTest.mutate()}>Test autocomplete now</Button>}</div>}>
            {setup.isLoading && <Spinner label="Checking…" />}
            {setup.error && <ErrorBox error={setup.error} onRetry={() => setup.refetch()} />}
            {checks.length > 0 && <div className="mb-2.5 flex items-center gap-2.5" data-testid="sources-progress">
              <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-surface-3" role="progressbar" aria-valuemin={0} aria-valuemax={checks.length} aria-valuenow={ready}
                aria-label="Data sources ready"><div className="h-full rounded-full bg-emerald-500 dark:bg-emerald-400" style={{ width: `${(ready / checks.length) * 100}%` }} /></div>
              <span className="shrink-0 text-xs tabular-nums text-fg-muted">{ready} / {checks.length} ready</span></div>}
            <ul className="grid gap-2 sm:grid-cols-2 2xl:grid-cols-3" data-testid="data-sources">
              {[...checks].sort((a, b) => Number(a.ok) - Number(b.ok)).map(({ name, value, ok, state, provider }) => {
                const [tone, label] = ok ? ["green", "Available"] : state ? [SOURCE_TONE[state] ?? "amber", STATE_LABEL[state] ?? state] : ["amber", "Needs setup"];
                return (
                  <li key={name} className={`min-w-0 rounded-lg border px-2.5 py-2 ${ok ? "border-line bg-surface" : "border-amber-200 bg-amber-50/40 dark:border-amber-500/25 dark:bg-amber-500/[0.06]"}`}>
                    <div className="flex items-start justify-between gap-2">
                      <span className="min-w-0 break-words text-[13px] font-medium leading-snug text-fg">{name}</span>
                      <span className="shrink-0"><Badge tone={tone}>{label}</Badge></span>
                    </div>
                    <p className="mt-0.5 break-words text-xs text-fg-muted">{value}</p>
                    {provider && (provider.last_success || provider.last_data_at || provider.last_check) && <p className="mt-0.5 break-words text-[11px] text-fg-subtle">
                      {[provider.last_check && `Checked ${fmtWhen(provider.last_check)}`, provider.last_success && `last success ${fmtWhen(provider.last_success)}`,
                        provider.last_data_at && `data from ${fmtWhen(provider.last_data_at)}`].filter(Boolean)
                        .map((t, i) => <Fragment key={i}>{i > 0 && " · "}<span className="whitespace-nowrap">{t}</span></Fragment>)}</p>}
                    {provider?.action && !ok && <p className="mt-1 break-words text-[11px] font-medium text-amber-700 dark:text-amber-300">What to do: {provider.action}</p>}
                  </li>);
              })}
            </ul>
          </Card>
          <GoogleAdsPanel siteId={site.id} onChange={() => setup.refetch()} />
        </div>
        </Details>
        <Card title={`Step 2: Research ${site.name}`}>
          <div className="flex flex-wrap items-end gap-3">
            <MarketPicker siteId={site.id} />
            <Field label="Repeat automatically">
              <Select defaultValue="" onChange={(e) => schedule.mutate(Number(e.target.value))} aria-label="Repeat automatically">
                <option value="" disabled>Choose</option><option value="0">Off</option><option value="7">Every week</option><option value="30">Every month</option>
              </Select>
            </Field>
            <label className="flex items-center gap-2 pb-2 text-sm" title="Otherwise Google Ads data under 7 days old is reused"><input type="checkbox" checked={refresh} onChange={(e) => setRefresh(e.target.checked)} /> Fetch fresh Google Ads data</label>
            <label className="flex items-center gap-2 pb-2 text-sm"><input type="checkbox" checked={useAi} onChange={(e) => setUseAi(e.target.checked)} /> Use AI</label>
            <Button variant="primary" icon={<Play className="h-4 w-4" />} loading={start.isPending} disabled={busy} onClick={() => start.mutate()}>Start AI Keyword Research</Button>
          </div>
          <p className="mt-2 text-xs text-fg-muted" data-testid="ai-privacy">{useAi
            ? "With AI on, your Business Profile summary (or, without a profile, page URLs, titles and descriptions), the market and the keyword list are sent to the AI provider set for this task. Untick “Use AI” to keep everything on this server."
            : "AI is off: nothing is sent to an AI provider; intent labels and wording are rule-based."}</p>
          {scheduled && <p className="mt-2 text-xs text-emerald-700 dark:text-emerald-400">{scheduled}</p>}
          {schedule.error && <ErrorBox error={schedule.error} />}
          {start.error && <ErrorBox error={start.error} />}
          {busy && <div className="mt-3 space-y-1 text-sm"><ProgressBar value={run.progress * 100} label={run.message ?? "Working…"} />
            <button className="text-xs underline" onClick={() => api.post(`/jobs/${run.id}/cancel`).then(() => runs.refetch())}>Cancel</button></div>}
          {run?.status === "failed" && <Notice tone="warn">The last research failed: {run.error}. Fix the item above, then start again.</Notice>}
          {mine.length > 1 && <label className="mt-3 block text-sm">Earlier reports{" "}
            <Select value={run?.id} onChange={(e) => setPicked(Number(e.target.value))} aria-label="Earlier reports">{mine.map((r) => <option key={r.id} value={r.id}>{r.created_at.slice(0, 16).replace("T", " ")}, report {r.id} ({r.status})</option>)}</Select></label>}
        </Card>
        {runs.isLoading && <Spinner />}
        {!runs.isLoading && !run && <EmptyState title="No research yet" description="Click “Start AI Keyword Research” (a few minutes; you can leave this page)." />}
        {run?.status === "completed" && job.isLoading && <Spinner label="Loading the report…" />}
        {job.error && <ErrorBox error={job.error} onRetry={() => job.refetch()} />}
        {report && <Report siteId={site.id} jobId={run.id} report={report} tab={tab} setTab={setTab} exclude={exclude} setExclude={setExclude} />}
      </div>
    </>
  );
}

/* ------------------------------------------------------------------ the project's market */
function MarketPicker({ siteId }: { siteId: number }) {
  const qc = useQueryClient();
  const m = useQuery<any>({ queryKey: ["market", siteId], queryFn: () => api.get(`/sites/${siteId}/market`) });
  const [q, setQ] = useState("");
  const [found, setFound] = useState<any>(null);
  const save = useMutation({ mutationFn: (body: any) => api.put(`/sites/${siteId}/market`, body), onSuccess: (d) => { qc.setQueryData(["market", siteId], d); setFound(null); setQ(""); } });
  const look = useMutation({ mutationFn: () => api.get<any>(`/sites/${siteId}/market/locations?q=${encodeURIComponent(q)}&country=${m.data?.market?.country ?? ""}`), onSuccess: setFound });
  if (!m.data?.market) return <Field label="Market">{m.error ? <ErrorBox error={m.error} /> : m.isLoading ? <Spinner /> : <span className="text-sm">{NA}</span>}</Field>;
  const mk = m.data.market, saved = m.data.saved ?? {};
  const countries: any[] = Array.isArray(m.data.countries) ? m.data.countries : [], languages: any[] = Array.isArray(m.data.languages) ? m.data.languages : [];
  const body = (patch: any) => ({ country: saved.country ?? null, lang: saved.lang ?? null, location: saved.location ?? null, ...patch });
  return (
    <div className="space-y-1" data-testid="market">
      <div className="flex flex-wrap items-end gap-2">
        <Field label="Country">
          <Select aria-label="Country" value={saved.country ?? ""} onChange={(e) => save.mutate(body({ country: e.target.value || null, location: null }))}>
            <option value="">{`Automatic (${mk.country_name})`}</option>{countries.map((c: any) => <option key={c.code} value={c.code}>{c.name}</option>)}
          </Select>
        </Field>
        <Field label="Language">
          <Select aria-label="Language" value={saved.lang ?? ""} onChange={(e) => save.mutate(body({ lang: e.target.value || null }))}>
            <option value="">{`Automatic (${mk.language_name})`}</option>{languages.map((l: any) => <option key={l.code} value={l.code}>{l.name}</option>)}
          </Select>
        </Field>
        <Field label="City or region (optional)">
          <div className="flex gap-1">
            <Input aria-label="Find a location" value={q} onChange={(e) => setQ(e.target.value)} placeholder={mk.location?.name ?? "Whole country"} className="w-44" />
            <Button size="sm" disabled={q.trim().length < 2} loading={look.isPending} onClick={() => look.mutate()}>Find</Button>
            {mk.location && <Button size="sm" variant="ghost" onClick={() => save.mutate(body({ location: null }))}>Clear</Button>}
          </div>
        </Field>
      </div>
      {found && !found.available && <p className="text-xs text-amber-700">{found.reason}</p>}
      {found?.available && <div className="flex flex-wrap gap-1">{found.locations.length ? found.locations.map((l: any) =>
        <Button key={l.id} size="sm" onClick={() => save.mutate(body({ location: l }))}>{l.canonical_name ?? l.name} ({l.type})</Button>) : <span className="text-xs">No match from Google.</span>}</div>}
      <p className="text-xs text-fg-muted">Researching <b>{mk.label}</b> · {mk.language_name}. Country: {mk.country_source}; language: {mk.lang_source}.
        {mk.assumed && <span className="text-amber-700"> No evidence for the market: choose it here.</span>}</p>
      {save.error && <ErrorBox error={save.error} />}
    </div>
  );
}

/* ------------------------------------------------------------------ Google Ads connection */
function GoogleAdsPanel({ siteId, onChange }: { siteId: number; onChange: () => void }) {
  const qc = useQueryClient();
  const status = useQuery<any>({ queryKey: ["google-ads-status"], queryFn: () => api.get("/google-ads/status") });
  const [cid, setCid] = useState("");
  const [mid, setMid] = useState("");
  const [keyFile, setKeyFile] = useState("");
  useEffect(() => { if (status.data) { setCid(status.data.customer_id ?? ""); setMid(status.data.login_customer_id ?? ""); } }, [status.data?.customer_id, status.data?.login_customer_id]);
  useEffect(() => { setKeyFile(status.data?.service_account_file_saved ?? ""); }, [status.data?.service_account_file_saved]);
  const done = (d: any) => { qc.setQueryData(["google-ads-status"], d); onChange(); };
  const save = useMutation({ mutationFn: () => api.put("/google-ads/settings", { customer_id: cid, login_customer_id: mid || null }), onSuccess: done });
  const connect = useMutation({ mutationFn: () => api.get<{ url: string }>("/google-ads/auth-url"), onSuccess: (d) => { window.location.href = d.url; } });
  const disconnect = useMutation({ mutationFn: () => api.post("/google-ads/disconnect"), onSuccess: done });
  const test = useMutation({ mutationFn: () => api.post<any>(`/sites/${siteId}/google-ads/test`) });
  const saveKey = useMutation({ mutationFn: (path: string) => api.put("/google-ads/service-account", { path }), onSuccess: (d) => { done(d); test.reset(); } });
  const s = status.data;
  const sa = s?.auth === "service_account" ? s.service_account : null;
  return (
    <Card title="Google Ads (search volume, competition, bids)" description="Free, via your own Google Ads account · nothing estimated"
      actions={s ? (sa ? <Badge tone={sa.valid ? "green" : "amber"}>{sa.valid ? "service account" : "service account problem"}</Badge>
        : <Badge tone={s.connected || s.connected_via === "environment" ? "green" : "gray"}>{s.connected ? "connected" : s.connected_via === "environment" ? "via server settings" : "not connected"}</Badge>) : undefined}>
      {status.isLoading && <Spinner />}
      {status.error && <ErrorBox error={status.error} onRetry={() => status.refetch()} />}
      {s && <div className="space-y-3 text-sm">
        {!s.client_configured && <Notice tone="warn">The Google OAuth client is missing. Add the client ID and secret in <Link className="underline" to="/settings">Settings</Link> (Search Console section); Google Ads uses the same client.</Notice>}
        <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
          <Field label="Customer ID" hint="10 digits, top of Google Ads"><Input value={cid} onChange={(e) => setCid(e.target.value)} placeholder="123-456-7890" className="w-36" aria-label="Customer ID" /></Field>
          <Field label="Manager ID (optional)" hint="Only if you reach the account through a manager account"><Input value={mid} onChange={(e) => setMid(e.target.value)} placeholder="123-456-7890" className="w-36" aria-label="Manager ID" /></Field>
          <Button type="submit" loading={save.isPending}>Save</Button>
        </form>
        {save.error && <ErrorBox error={save.error} />}
        <div className="flex flex-wrap gap-2">
          {!s.connected && <Button variant="primary" icon={<PlugZap className="h-4 w-4" />} disabled={!s.client_configured} loading={connect.isPending} onClick={() => connect.mutate()}>Connect Google Ads</Button>}
          {s.connected && <Button icon={<Unplug className="h-4 w-4" />} loading={disconnect.isPending} onClick={() => { if (window.confirm("Disconnect Google Ads? Search Console stays connected.")) disconnect.mutate(); }}>Disconnect</Button>}
          <Button icon={<Link2 className="h-4 w-4" />} disabled={s.missing.length > 0} loading={test.isPending} onClick={() => test.mutate()}>Test with real data</Button>
        </div>
        {connect.error && <ErrorBox error={connect.error} />}
        <div className="rounded-lg border border-line p-3">
          <div className="mb-1 font-medium">Or sign in with a service account</div>
          <p className="mb-2 text-xs text-fg-muted">Instead of “Connect Google Ads”. Enter the full path of the service account JSON key file on the computer that runs QRM. The file stays where it is; only its path is saved, for your account. When set, it is used instead of the browser connection.</p>
          <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); saveKey.mutate(keyFile); }}>
            <Field label="Key file path" className="min-w-[16rem] flex-1"><Input value={keyFile} onChange={(e) => setKeyFile(e.target.value)} disabled={!s.can_set_key_file}
              placeholder="C:\keys\qrm-google-ads.json" aria-label="Service account key file path" /></Field>
            <Button type="submit" disabled={!s.can_set_key_file || !keyFile.trim()} loading={saveKey.isPending && saveKey.variables !== ""}>Save key file</Button>
            {s.service_account_file_saved && <Button disabled={!s.can_set_key_file} loading={saveKey.isPending && saveKey.variables === ""} onClick={() => { setKeyFile(""); saveKey.mutate(""); }}>Remove</Button>}
          </form>
          {!s.can_set_key_file && <p className="mt-1 text-xs text-fg-muted">Only the administrator can set a key file, because it reads a file on the server.</p>}
          {saveKey.error && <ErrorBox error={saveKey.error} />}
          {sa && (sa.valid
            ? <p className="mt-2 text-xs">Using service account <b>{sa.client_email}</b>{sa.source === "environment" ? " (from GOOGLE_ADS_SERVICE_ACCOUNT_FILE)" : ""}. Add this email as a user in Google Ads (Admin → Access and security) if you have not yet.</p>
            : <Notice tone="warn">{sa.problem}</Notice>)}
        </div>
        {s.missing.length > 0 && <p className="text-xs text-fg-muted">Still needed: {s.missing.join("; ")}.</p>}
        {test.data && <AdsTestResult r={test.data} />}
        {test.error && <ErrorBox error={test.error} />}
        <details className="rounded-lg border border-line p-2 text-xs">
          <summary className="cursor-pointer font-medium">What Google Cloud needs (once)</summary>
          <ol className="mt-2 list-decimal space-y-1 pl-5 text-fg-muted">
            <li>Enable the <b>Google Ads API</b> in the same Google Cloud project as your Search Console OAuth client.</li>
            <li>On the OAuth consent screen, add the scope <code>https://www.googleapis.com/auth/adwords</code>.</li>
            <li>While the app is in <b>Testing</b>, add your Gmail address as a test user. (Google then expires the connection after 7 days; reconnect here when that happens.)</li>
            <li>Have API access approved for the project: <b>Explorer</b> first; if keyword ideas are refused, apply for <b>Basic</b>.</li>
            <li>The redirect URI stays the Search Console one: <code className="break-all">{s.redirect_uri}</code></li>
          </ol>
        </details>
      </div>}
    </Card>
  );
}

function AdsTestResult({ r }: { r: any }) {
  if (!r.ok) return <Notice tone="warn"><b>Google refused:</b> {r.reason}</Notice>;
  const c = r.counts;
  const rows: [string, number][] = [["Average monthly searches", c.with_average_monthly_searches], ["12-month history", c.with_12_month_history], ["Competition", c.with_competition],
    ["Competition index", c.with_competition_index], ["Low top-of-page bid", c.with_low_top_of_page_bid], ["High top-of-page bid", c.with_high_top_of_page_bid]];
  return (
    <div className="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-xs dark:border-emerald-900 dark:bg-emerald-950/30">
      <p className="mb-1 font-medium">Google returned {int(c.keywords)} keyword ideas for {r.location.short} ({r.language.name}), API {r.api_version}, {String(r.retrieved_at).slice(0, 16).replace("T", " ")}.</p>
      {r.location_check?.canonical_name && <p className="mb-1">Location confirmed by Google: {r.location_check.canonical_name} (ID {r.location_check.id}).</p>}
      <ul className="grid grid-cols-2 gap-x-4">{rows.map(([k, v]) => <li key={k}>{k}: <b>{int(v)}</b> of {int(c.keywords)}</li>)}</ul>
      <p className="mt-1 text-fg-muted">Seeds used: {r.seeds.join(", ")}</p>
    </div>
  );
}

/* ------------------------------------------------------------------ report */
function Report({ siteId, jobId, report, tab, setTab, exclude, setExclude }: { siteId: number; jobId: number; report: any; tab: Tab; setTab: (t: Tab) => void; exclude: string[]; setExclude: (f: (x: string[]) => string[]) => void }) {
  const v2 = report.schema_version === 2;
  const kws: any[] = report.keywords ?? [];
  const recs = useQuery<any>({ queryKey: ["kwr-recs", siteId, jobId], enabled: v2, queryFn: async () => {
    const [a, b] = await Promise.all([api.get<any>(`/sites/${siteId}/recommendations`, { source: "keywords", per_page: 50 }), api.get<any>(`/sites/${siteId}/recommendations`, { source: "competitors", per_page: 20 })]);
    return [...a.items, ...b.items].sort((x, y) => y.priority - x.priority);
  } });
  const tabs: { id: Tab; label: string; count?: number | null }[] = [
    { id: "overview", label: "Overview" }, { id: "keywords", label: "Keywords", count: kws.filter((k) => !k.off_topic).length },
    { id: "clusters", label: "Clusters", count: report.clusters?.length ?? null }, { id: "gaps", label: "Gaps", count: report.gaps?.length ?? null }, { id: "competitors", label: "Competitors", count: v2 ? report.competitors.length : null },
    { id: "recommendations", label: "Recommendations", count: recs.data?.length ?? null }];
  return (
    <div className="space-y-3">
      {!v2 && <Notice tone="warn">Older report: unverified competitors, no Google Ads data or topics. Run the research again.</Notice>}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Tabs tabs={tabs} value={tab} onChange={setTab} />
        <div className="flex gap-2">
          <Button size="sm" icon={<FileDown className="h-3.5 w-3.5" />} onClick={() => api.download(`/sites/${siteId}/keyword-research/${jobId}/export`, { format: "xlsx" }, "keyword-research.xlsx")}>Excel</Button>
          <Button size="sm" icon={<FileDown className="h-3.5 w-3.5" />} onClick={() => api.download(`/sites/${siteId}/keyword-research/${jobId}/export`, { format: "csv" }, "keyword-research.csv")}>CSV</Button>
        </div>
      </div>
      <DataSourceLine ads={report.data_sources?.google_ads} />
      {tab === "overview" && <>{v2 && <SummaryPanel siteId={siteId} jobId={jobId} report={report} />}<Overview report={report} go={setTab} /></>}
      {tab === "keywords" && <KeywordsTab rows={kws} />}
      {tab === "clusters" && <ClustersTab clusters={report.clusters ?? []} />}
      {tab === "gaps" && <GapsTab gaps={report.gaps} />}
      {tab === "competitors" && <CompetitorsTab report={report} exclude={exclude} setExclude={setExclude} />}
      {tab === "recommendations" && <RecommendationsTab q={recs} />}
    </div>
  );
}

function Overview({ report, go }: { report: any; go: (t: Tab) => void }) {
  const s = report.summary ?? {};
  const kws: any[] = (report.keywords ?? []).filter((k: any) => !k.off_topic);
  const topVol = kws.filter((k) => k.volume !== null && k.volume !== undefined).sort((a, b) => b.volume - a.volume).slice(0, 10);
  const first = kws.filter((k) => k.priority === "High").slice(0, 5);
  const dist = distributions(kws);
  const comps = (report.competitors ?? []).filter((c: any) => c.overlapping_keywords).map((c: any) => ({ name: c.name, keywords: c.overlapping_keywords.length }));
  // The AI summary strip above already shows keyword, priority and competitor counts; repeat them only when it is absent.
  const summarised = report.schema_version === 2 && !!(report.executive_summary?.stats ?? report.stats);
  const figures = [
    !summarised && { label: "Keywords found", value: int(s.keywords ?? kws.length) },
    { label: "With Google search volume", value: s.with_volume !== undefined ? `${int(s.with_volume)} of ${int(s.keywords ?? kws.length)}` : NA, tooltip: HELP.volume },
    { label: "Monthly searches (measured total)", value: show(s.total_volume, int), tooltip: "Sum of Google Ads average monthly searches over the keywords that have a number. Keywords without data are not counted as 0." },
    !summarised && { label: "Do these first", value: int(s.high_priority ?? 0), tone: s.high_priority ? "good" as const : undefined, tooltip: HELP.priority },
    { label: "Topics", value: int(s.clusters ?? 0) },
    !summarised && { label: "Verified competitors", value: int(s.competitors ?? 0), tooltip: "Companies whose own website shows services like yours. Directories are never counted." },
  ].filter(Boolean) as { label: string; value: string; tooltip?: string; tone?: "good" }[];
  return (
    <div className="space-y-3">
      <StatStrip items={figures} />
      {report.profile && <Card title={<span className="inline-flex items-center gap-2">How AI understands your business <SourceBadge kind="ai" /></span>}>
        <p className="text-sm">{report.profile.niche}. Customers: {report.profile.audience}</p>
        {report.services?.length > 0 && <div className="mt-2 flex flex-wrap gap-1">{report.services.map((x: string) => <Badge key={x}>{x}</Badge>)}</div>}
      </Card>}
      <div className="grid gap-3 xl:grid-cols-2">
        <Card title="Do these first" actions={<Button size="sm" variant="ghost" onClick={() => go("keywords")}>All keywords</Button>}>
          {first.length === 0 ? <p className="text-sm text-fg-muted">No high-priority keywords. Connect Google Ads and Search Console for measured demand, then run again.</p> :
            <ul className="space-y-1.5 text-sm">{first.map((k) => <li key={k.keyword} className="flex flex-wrap items-center gap-2"><b>{k.keyword}</b><IntentBadge intent={k.intent} by={k.intent_by} />
              <span className="text-fg-muted">{ACTIONS[k.action] ?? k.action}</span><span className="ml-auto text-xs">{k.volume !== null && k.volume !== undefined ? `${int(k.volume)} searches/month` : `searches: ${NA}`}</span></li>)}</ul>}
        </Card>
        <Card title={<Label help={HELP.volume}>Most searched keywords (Google Ads, {report.location?.short ?? "project market"})</Label>}>
          {topVol.length === 0 ? <p className="text-sm text-fg-muted">{NA}: Google Ads returned no search volumes for this report. See the source line above for the reason.</p> :
            <div className="h-64" role="img" aria-label="Most searched keywords"><ResponsiveContainer width="100%" height="100%">
              <BarChart data={topVol.map((k) => ({ name: k.keyword, searches: k.volume }))} layout="vertical" margin={{ left: 8, right: 16 }}>
                <CartesianGrid strokeDasharray="3 3" horizontal={false} /><XAxis type="number" tick={{ fontSize: 10 }} /><YAxis type="category" dataKey="name" width={170} tick={{ fontSize: 10 }} />
                <ChartTooltip /><Bar dataKey="searches" fill="#4f46e5" radius={[0, 3, 3, 0]} />
              </BarChart></ResponsiveContainer></div>}
        </Card>
      </div>
      <div className="grid gap-3 lg:grid-cols-3">
        <DistChart title="Search intent" label="Keywords by search intent" data={dist.intent} />
        <DistChart title="SEO difficulty (estimate)" label="Keywords by SEO difficulty" data={dist.difficulty} />
        <DistChart title="Opportunity score" label="Keywords by opportunity score" data={dist.opportunity} />
      </div>
      {comps.length > 0 && <Card title="Competitors: searches where they were seen (sample)">
        <div className="h-56" role="img" aria-label="Competitor keyword overlap"><ResponsiveContainer width="100%" height="100%">
          <BarChart data={comps} layout="vertical" margin={{ left: 8, right: 16 }}>
            <CartesianGrid strokeDasharray="3 3" horizontal={false} stroke="rgb(var(--chart-grid))" /><XAxis type="number" allowDecimals={false} tick={{ fontSize: 10 }} />
            <YAxis type="category" dataKey="name" width={170} tick={{ fontSize: 10 }} />
            <ChartTooltip formatter={(v: number) => [int(v), "keywords where they appear"]} /><Bar dataKey="keywords" fill="#4f46e5" radius={[0, 4, 4, 0]} maxBarSize={24} />
          </BarChart></ResponsiveContainer></div>
        <p className="text-xs text-fg-muted">Seen in this research's search-result sample; not their traffic or volumes.</p>
      </Card>}
      <EvidenceSummary report={report} />
      <ProvenanceTable rows={report.provenance} />
      {report.warnings?.length > 0 && <Card title="What is missing, and how to fix it">
        <ul className="list-disc space-y-1 pl-5 text-sm">{report.warnings.map((w: string) => <li key={w}>{w}</li>)}</ul>
      </Card>}
    </div>
  );
}

function KeywordsTab({ rows }: { rows: any[] }) {
  const [view, setView] = useState("all");
  const [q, setQ] = useState("");
  const [intent, setIntent] = useState("");
  const [tier, setTier] = useState("");
  const [prio, setPrio] = useState("");
  const [local, setLocal] = useState(false);
  const [diff, setDiff] = useState("");
  const [vol, setVol] = useState("");
  const [sort, setSort] = useState("score");
  const [open, setOpen] = useState<string | null>(null);
  const [page, setPage] = useState(0);
  const match = VIEWS.find((v) => v[0] === view)![2];
  const diffTest = DIFF.find((d) => d[0] === diff)?.[2];
  const shown = useMemo(() => sortRows(rows.filter((r) => match(r) && (!intent || r.intent === intent || r.intent_class === intent) && (!tier || r.tier === tier || (r.types ?? []).includes(tier))
    && (!prio || r.priority === prio) && (!local || r.local) && (!diffTest || diffTest(r.difficulty))
    && (!vol || (vol === "yes") === (r.volume !== null && r.volume !== undefined))
    && `${r.keyword} ${r.cluster ?? ""}`.toLowerCase().includes(q.toLowerCase())), sort), [rows, view, q, intent, tier, prio, local, diff, vol, sort]);
  useEffect(() => setPage(0), [view, q, intent, tier, prio, local, diff, vol, sort]);
  const pages = Math.max(1, Math.ceil(shown.length / PAGE));
  return (
    <Card padded={false}>
      <div className="space-y-3 p-4">
        <div className="flex flex-wrap gap-2">{VIEWS.map(([id, label, test]) => <button key={id} aria-pressed={view === id} onClick={() => setView(id)}
          className={`rounded-lg border px-3 py-1.5 text-left text-sm ${view === id ? "border-brand-500 bg-brand-50 dark:bg-brand-900/30" : "border-line"}`}>
          <b>{rows.filter(test).length}</b> {label}</button>)}</div>
        <div className="flex flex-wrap items-center gap-2">
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search keywords" aria-label="Search keywords" className="w-48" />
          <Select value={intent} onChange={(e) => setIntent(e.target.value)} aria-label="Intent"><option value="">All intents</option>{INTENT_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</Select>
          <Select value={tier} onChange={(e) => setTier(e.target.value)} aria-label="Type"><option value="">All types</option>{["primary", "secondary", "long-tail", "branded", "question"].map((x) => <option key={x}>{x}</option>)}</Select>
          <Select value={prio} onChange={(e) => setPrio(e.target.value)} aria-label="Priority"><option value="">All priorities</option>{["High", "Medium", "Low"].map((x) => <option key={x}>{x}</option>)}</Select>
          <Select value={diff} onChange={(e) => setDiff(e.target.value)} aria-label="Difficulty"><option value="">Any difficulty</option>{DIFF.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</Select>
          <Select value={vol} onChange={(e) => setVol(e.target.value)} aria-label="Search volume"><option value="">Any search volume data</option><option value="yes">Has Google Ads volume</option><option value="no">No volume data</option></Select>
          <label className="flex items-center gap-1 text-sm"><input type="checkbox" checked={local} onChange={(e) => setLocal(e.target.checked)} /> Local searches only</label>
          <Select value={sort} onChange={(e) => setSort(e.target.value)} aria-label="Sort">{SORTS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</Select>
          <span className="text-xs text-fg-muted">{shown.length} shown · “{NA}” sorts last</span>
        </div>
      </div>
      {shown.length === 0 ? <p className="p-4 text-sm text-fg-muted">No keywords match. Choose another view above or clear the filters.</p> :
        <div className="overflow-x-auto"><table className="w-full text-left text-sm">
          <thead className="bg-slate-50 text-xs text-slate-500 dark:bg-slate-900"><tr>
            <th className="p-2 font-medium">Keyword</th><th className="p-2 font-medium">Location</th><th className="p-2 font-medium"><Label help={HELP.priority}>Opportunity</Label></th><th className="p-2 font-medium"><Label help={HELP.intent}>Intent</Label></th>
            <th className="p-2 font-medium"><Label help={HELP.volume}>Avg. monthly searches</Label></th><th className="p-2 font-medium"><Label help={HELP.competition}>Competition</Label></th>
            <th className="p-2 font-medium"><Label help={HELP.bid}>Top-of-page bid</Label></th><th className="p-2 font-medium"><Label help={HELP.difficulty}>SEO difficulty</Label></th><th className="p-2 font-medium">Trend</th><th className="p-2 font-medium">Your position</th><th className="p-2 font-medium">What to do</th>
          </tr></thead>
          <tbody>{shown.slice(page * PAGE, page * PAGE + PAGE).map((r) => <Fragment key={r.keyword}>
            <tr className="cursor-pointer border-t border-slate-100 hover:bg-slate-50 dark:border-slate-800 dark:hover:bg-slate-900" onClick={() => setOpen(open === r.keyword ? null : r.keyword)} aria-expanded={open === r.keyword}>
              <td className="p-2 font-medium"><span className="inline-flex items-center gap-1">{open === r.keyword ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}{r.keyword}</span>
                <div className="mt-0.5 flex flex-wrap gap-1">{r.tier && <Badge title={HELP.tier}>{r.tier}</Badge>}{r.local && <Badge tone="blue">local</Badge>}{r.brand && <Badge>your brand</Badge>}</div></td>
              <td className="p-2 text-xs">{r.local ? show(r.location_name) : `${r.country ?? NA} (${r.location_name ?? NA} data)`}</td>
              <td className="p-2"><PriorityBadge priority={r.priority} /> <span className="text-xs text-fg-muted">{r.score}</span></td>
              <td className="p-2"><IntentClassBadge r={r} /></td>
              <td className="p-2">{show(r.volume, int)}</td>
              <td className="p-2">{show(r.competition)}{r.competition_index !== null && r.competition_index !== undefined && <span className="text-xs text-fg-muted"> ({r.competition_index}/100)</span>}</td>
              <td className="p-2">{r.bid_low !== undefined || r.bid_high !== undefined ? (r.bid_low === null && r.bid_high === null ? NA : `${show(r.bid_low, money)} – ${show(r.bid_high, money)}`) : show(r.cpc, money)}</td>
              <td className="p-2">{show(r.difficulty)}</td>
              <td className="p-2 text-xs">{show(r.trend)}</td>
              <td className="p-2 text-xs">{r.gsc?.position !== undefined && r.gsc?.position !== null ? r.gsc.position : NA}</td>
              <td className="p-2 text-xs">{ACTIONS[r.action] ?? r.action}</td>
            </tr>
            {open === r.keyword && <tr className="bg-slate-50/60 dark:bg-slate-900/60"><td colSpan={11} className="p-3"><KeywordDetails r={r} /></td></tr>}
          </Fragment>)}</tbody>
        </table>
          {pages > 1 && <div className="flex items-center justify-center gap-2 p-3 text-sm">
            <Button size="sm" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</Button>
            <span>Page {page + 1} of {pages}</span>
            <Button size="sm" disabled={page + 1 >= pages} onClick={() => setPage(page + 1)}>Next</Button></div>}
        </div>}
    </Card>
  );
}

function KeywordDetails({ r }: { r: any }) {
  const ads = r.volume !== null && r.volume !== undefined ? "measured" : "unavailable";
  if (r.metrics) {
    return (
      <div className="space-y-3">
        <KeywordEvidence r={r} />
        {(r.monthly ?? []).length > 0 && <div><div className="text-xs font-medium uppercase text-fg-muted">Searches per month (Google Ads)</div><MonthlyChart monthly={r.monthly} /></div>}
        {r.score_detail && <Details summary="How the opportunity score was calculated"><ScoreBreakdown detail={r.score_detail} /></Details>}
      </div>
    );
  }
  return (
    <div className="grid gap-3 text-sm lg:grid-cols-2">
      <div className="space-y-2">
        <dl className="grid grid-cols-2 gap-2">
          <Fact k="Avg. monthly searches" v={show(r.volume, int)} kind={ads} />
          <Fact k="Competition (advertisers)" v={`${show(r.competition)}${r.competition_index !== null && r.competition_index !== undefined ? ` · index ${r.competition_index}` : ""}`} kind={r.competition ? "measured" : "unavailable"} />
          <Fact k="Top-of-page bid, low" v={show(r.bid_low, money)} kind={r.bid_low !== null && r.bid_low !== undefined ? "measured" : "unavailable"} />
          <Fact k="Top-of-page bid, high" v={show(r.bid_high ?? r.cpc, money)} kind={(r.bid_high ?? r.cpc) !== null && (r.bid_high ?? r.cpc) !== undefined ? "measured" : "unavailable"} />
          <Fact k="Keyword difficulty" v={r.difficulty === null || r.difficulty === undefined ? `${NA}${r.difficulty_detail ? "" : " (only the top 30 keywords are checked, and only with search results)"}` : `${r.difficulty} (${r.difficulty_detail?.label ?? "estimate"})`} kind={r.difficulty === null || r.difficulty === undefined ? "unavailable" : "estimate"} />
          <Fact k="Search intent" v={`${r.intent_label ?? r.intent}${r.intent_uncertain ? " (uncertain)" : ""}`} kind={(r.intent_by ?? r.classified_by) === "AI" ? "ai" : "estimate"} />
          <Fact k="Your Google position" v={r.gsc?.position !== undefined && r.gsc?.position !== null ? `${r.gsc.position} (${int(r.gsc.impressions)} impressions)` : NA} kind={r.gsc ? "measured" : "unavailable"} />
          <Fact k="Searches trend (from Google Ads history)" v={show(r.trend)} kind={r.trend ? "estimate" : "unavailable"} />
          <Fact k="CTR (Search Console)" v={r.ctr !== null && r.ctr !== undefined ? `${(r.ctr * 100).toFixed(1)}%` : NA} kind={r.ctr !== null && r.ctr !== undefined ? "measured" : "unavailable"} />
          <Fact k="Google Trends interest (0-100)" v={`${NA}: Google Trends API not available`} kind="unavailable" />
        </dl>
        <p><b>Your page:</b> <span className="break-all">{r.target_url ?? "No matching page yet"}</span></p>
        {r.recommended_page && r.recommended_page !== r.target_url && <p><b>Recommended page:</b> <span className="break-all">{r.recommended_page}</span></p>}
        {r.cannibalisation?.length > 0 && <p className="text-xs text-amber-700">Several of your pages compete for this keyword: {r.cannibalisation.join(", ")}</p>}
        {r.intent_detail && <p className="text-xs"><b>Why this intent:</b> {r.intent_detail.explanation} <span className="text-fg-muted">Evidence: {(r.intent_detail.evidence ?? []).map((e: any) => `${e.source}: ${e.signal}`).join("; ")}</span></p>}
        {r.mapping && <p className="text-xs" data-testid="mapping"><b>Page decision: {MAPPING[r.mapping.decision] ?? r.mapping.decision}.</b> {r.mapping.reason}{r.mapping.page_source ? ` (page from ${r.mapping.page_source})` : ""}</p>}
        <p className="text-xs text-fg-muted">Found in: {(r.sources ?? []).join(", ")}{r.volume_source ? ` · volume: ${r.volume_source} (${r.location_name ?? "project market"})` : ""}</p>
      </div>
      <div className="space-y-2">
        <div><div className="text-xs font-medium uppercase text-fg-muted">Searches per month, last 12 months (Google Ads)</div><MonthlyChart monthly={r.monthly ?? []} /></div>
        <div><div className="text-xs font-medium uppercase text-fg-muted">Why this score</div>{r.score_detail ? <ScoreBreakdown detail={r.score_detail} /> :
          <ul className="list-disc pl-5 text-xs">{(r.why ?? []).map((w: string) => <li key={w}>{w}</li>)}</ul>}</div>
        {Object.keys(r.competitor_pages ?? {}).length > 0 && <div><div className="text-xs font-medium uppercase text-fg-muted">Competitor pages</div>
          {Object.entries(r.competitor_pages).map(([d, u]) => <p key={d} className="break-all text-xs">{d}: {String(u)}</p>)}</div>}
      </div>
    </div>
  );
}

function Fact({ k, v, kind }: { k: string; v: string; kind: "measured" | "estimate" | "ai" | "unavailable" }) {
  return <div><dt className="text-xs text-fg-muted">{k}</dt><dd className="flex flex-wrap items-center gap-1 font-medium">{v} <SourceBadge kind={kind} /></dd></div>;
}

function ClustersTab({ clusters }: { clusters: any[] }) {
  if (!clusters.length) return <EmptyState title="No topics in this report" description="Topics appear in reports made by the current version. Run the research again." />;
  return (
    <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">{clusters.map((c) => (
      <Card key={c.label} title={<span className="flex flex-wrap items-center gap-2">{c.label} <PriorityBadge priority={c.priority} /></span>}>
        <dl className="grid grid-cols-2 gap-2 text-sm">
          <div><dt className="text-xs text-fg-muted"><Label help={HELP.volume}>Monthly searches (total)</Label></dt><dd className="font-medium">{show(c.total_volume, int)}</dd>
            <dd className="text-[11px] text-fg-muted">measured for {c.volume_measured_for} of {c.size} keywords</dd></div>
          <div><dt className="text-xs text-fg-muted">Main intent</dt><dd><IntentBadge intent={c.main_intent} /> {c.local && <Badge tone="blue">local</Badge>}</dd></div>
          <div><dt className="text-xs text-fg-muted">Search Console impressions</dt><dd className="font-medium">{int(c.impressions)}</dd></div>
          <div><dt className="text-xs text-fg-muted">Matching page</dt><dd className="break-all text-xs">{c.matching_page ?? "None yet"}</dd></div>
        </dl>
        <p className="mt-2 text-sm"><b>Recommended:</b> {c.action}</p>
        {c.page_type && <p className="text-xs"><b>Page type:</b> {c.page_type} · <b>Target:</b> <span className="break-all">{c.target_url}</span></p>}
        {c.page_note && <p className="text-xs text-fg-muted">{c.page_note}</p>}
        {c.questions?.length > 0 && <p className="text-xs"><b>Questions:</b> {c.questions.join("; ")}</p>}
        <div className="mt-2 flex flex-wrap gap-1">{c.keywords.slice(0, 8).map((k: string) => <Badge key={k}>{k}</Badge>)}{c.size > 8 && <span className="text-xs text-fg-muted">+{c.size - 8} more</span>}</div>
      </Card>))}
    </div>
  );
}

const PATH_STATUS: Record<string, string> = { ran: "ran", not_ready: "could not run", skipped: "not needed", no_search_provider: "no search provider",
  search_failed: "search results unavailable", failed: "failed" };
/** The website path (detected services + saved market) and the optional Business Profile path: what each used, or what it is missing. */
export function DiscoveryPaths({ paths }: { paths: Record<string, any> }) {
  return (
    <ul className="mt-1 space-y-1 text-xs" data-testid="discovery-paths">{["provisional", "verified"].filter((k) => paths[k]).map((k) => {
      const p = paths[k];
      return <li key={k}><b>{p.label}</b>: {PATH_STATUS[p.status] ?? p.status}{p.status === "ran" ? ` · ${p.found} found${p.provisional ? " (provisional)" : ""}` : ""}
        {p.error && <> ({p.error})</>}{p.note && <> · {p.note}</>}
        {p.status === "ran" && <div className="text-fg-muted">Inputs: {(p.inputs?.services ?? []).join(", ") || "none"}{p.market ? ` · market ${p.market}` : ""}</div>}
        {p.missing?.length > 0 && <ul className="list-disc pl-5">{p.missing.map((m: string) => <li key={m}>{m}</li>)}</ul>}</li>;
    })}</ul>);
}

function DiscoveryStatus({ cd }: { cd: any }) {
  if (cd.status === "needs_profile" || cd.status === "needs_input") return (
    <Notice tone="warn"><div data-testid="discovery-missing">Competitor discovery did not run. It searches for the services detected on your website in your saved target market, and this is missing:
      <ul className="mt-1 list-disc pl-5">{cd.missing.map((m: string) => <li key={m}>{m}</li>)}</ul>
      {cd.inputs?.ignored_placeholders?.length > 0 && <div className="mt-1 text-xs">Ignored as default website content: {cd.inputs.ignored_placeholders.join(", ")}.</div>}
      <Link className="text-xs underline" to="/competitors">Review the detected services</Link></div></Notice>);
  return (
    <details className="text-sm" data-testid="discovery-status">
      <summary className="cursor-pointer">Searched in {cd.market ?? "Not available"} for {cd.inputs?.services?.length ?? 0} {cd.provisional ? "detected (not confirmed)" : "confirmed"} service(s): {cd.searches_run} searches, {cd.rejected?.length ?? 0} candidates rejected
        {cd.counts && <> · {cd.counts.direct} direct, {cd.counts.related} related{cd.counts.provisional ? `, ${cd.counts.provisional} provisional` : ""}, {cd.counts.directories_excluded} directories excluded</>}</summary>
      {cd.paths && <DiscoveryPaths paths={cd.paths} />}
      <DiscoveryOutcome cd={cd} />
      <p className="mt-1 text-xs text-fg-muted">{cd.method}</p>
      <div className="mt-1 text-xs">Searches: {(cd.queries ?? []).map((q: any) => q.query).join(" · ") || "none"}</div>
      {cd.rejected?.length > 0 && <ul className="mt-1 list-disc pl-5 text-xs">{cd.rejected.map((r: any) => <li key={r.domain}>{r.domain}: {r.reason}</li>)}</ul>}
    </details>);
}

function CompetitorsTab({ report, exclude, setExclude }: { report: any; exclude: string[]; setExclude: (f: (x: string[]) => string[]) => void }) {
  if (report.schema_version !== 2) return <Notice tone="warn">This older report did not verify competitors (it listed directories such as Clutch). Run the research again.</Notice>;
  const comps: any[] = report.competitors ?? [];
  const toggle = (d: string) => setExclude((x) => (x.includes(d) ? x.filter((y) => y !== d) : [...x, d]));
  const src = report.data_sources?.search_results;
  const cd = report.competitor_discovery;
  return (
    <div className="space-y-3">
      {cd && <DiscoveryStatus cd={cd} />}
      <Notice>Competitors are companies whose own website offers services like yours. Directories and “top 10” lists are only used to find companies; they are never competitors. Visibility is the position seen in a sample of searches, not traffic.</Notice>
      {src?.error && <Notice tone="warn">Search results were unavailable ({src.error}). Restart the search provider, then run the research again.</Notice>}
      {comps.length === 0 ? <EmptyState title="No verified competitors" description={cd?.status === "needs_profile" || cd?.status === "needs_input" ? "Competitor discovery needs services detected on your website and a saved target market (see above)."
        : cd?.outcome?.label ?? (src?.error || cd?.error ? "Competitors need search results." : "No company in the search results could be verified on its own website; this does not mean no competitors exist.")} /> :
        <div className="space-y-3">{comps.map((c) => (
          <Card key={c.domain} title={<span className="flex flex-wrap items-center gap-2">{c.name} <Badge tone={c.type === "Direct" ? "red" : "amber"}>{c.category_label ?? (c.classification === "related" ? "Related" : c.type)}</Badge>
            {c.geo_confidence && <Badge tone={c.geo_confidence === "high" ? "green" : c.geo_confidence === "medium" ? "amber" : "gray"} title="How sure the location evidence is that it serves your market">location {c.geo_confidence}</Badge>}
            {c.provisional && <Badge tone="gray" title="Found from services detected on your website that you have not confirmed yet. Confirm them before relying on it.">Provisional</Badge>}
            {typeof c.confidence === "number" && <span className="text-xs font-normal text-fg-muted">confidence {Math.round(c.confidence * 100)}%</span>}</span>}
            description={<a href={c.website} target="_blank" rel="noreferrer noopener" className="break-all text-brand-700 hover:underline">{c.website}</a>}
            actions={<label className="flex items-center gap-1 text-xs"><input type="checkbox" checked={!exclude.includes(c.domain)} onChange={() => toggle(c.domain)} /> Keep as competitor</label>}>
            <dl className="grid gap-3 text-sm md:grid-cols-2">
              <div><dt className="text-xs text-fg-muted">Location</dt><dd>{c.location}</dd></div>
              <div><dt className="text-xs text-fg-muted"><Label help={HELP.visibility}>Visibility (sample)</Label></dt><dd>Seen in {c.visibility.searches_seen} of {c.visibility.searches_checked} searches{c.visibility.average_position !== null ? `, average position ${c.visibility.average_position}` : ""}<div className="text-[11px] text-fg-muted">{c.visibility.source}</div></dd></div>
              <div className="md:col-span-2"><dt className="text-xs text-fg-muted">Services in common</dt><dd className="flex flex-wrap gap-1">{c.services_in_common.map((x: string) => <Badge key={x}>{x}</Badge>)}</dd></div>
              <div className="md:col-span-2"><dt className="text-xs text-fg-muted">Why it is a competitor</dt><dd>{c.why}</dd></div>
              {c.evidence && <div className="md:col-span-2"><dt className="text-xs text-fg-muted">Evidence from its website</dt><dd><ul className="list-disc pl-4 text-xs">
                {c.evidence.services.filter((x: any) => x.strength === "strong").map((x: any) => <li key={x.service}>{x.service}: {x.where.map((w: any) => `${w.field} “${w.text}”`).join("; ")}</li>)}
                <li>Location: {c.evidence.location.value} ({c.evidence.location.source})</li><li>Business: {c.evidence.business.join("; ")}</li>
                {c.found_via?.length > 0 && <li>Found through: {c.found_via.join(", ")} (then verified on its own website)</li>}</ul></dd></div>}
              {c.analysis && <div className="md:col-span-2"><OfferAnalysis a={c.analysis} /></div>}
              {c.overlapping_keywords.length > 0 && <div className="md:col-span-2"><dt className="text-xs text-fg-muted">Overlapping keywords</dt><dd className="flex flex-wrap gap-1">{c.overlapping_keywords.slice(0, 15).map((x: string) => <Badge key={x} tone="blue">{x}</Badge>)}</dd></div>}
              {c.ranking_pages.length > 0 && <div className="md:col-span-2"><dt className="text-xs text-fg-muted">Ranking pages</dt>
                <dd><ul className="space-y-0.5 text-xs">{c.ranking_pages.slice(0, 6).map((p: any) => <li key={p.query + p.url} className="break-all">#{p.position} for “{p.query}”: {p.url}</li>)}</ul></dd></div>}
            </dl>
          </Card>))}</div>}
      <ComparisonTable rows={report.competitor_comparison} groups={report.competitor_page_groups} />
      {exclude.length > 0 && <Notice>{exclude.length} unticked. They will be left out the next time you run the research.</Notice>}
      {report.saved_competitors && <p className="text-xs text-fg-muted">Saved to <Link className="underline" to="/competitors">Competitor Analysis</Link>: {report.saved_competitors.saved} new, {report.saved_competitors.updated} updated{report.saved_competitors.not_saved_limit_10 ? `, ${report.saved_competitors.not_saved_limit_10} not saved (limit of 10)` : ""}.</p>}
      {cd?.organic_competitors?.length > 0 && <Details summary={`Organic search competitors (${cd.organic_competitors.length}): websites that rank for your market's searches`}>
        <ul className="list-disc pl-5 text-xs" data-testid="organic-competitors">{cd.organic_competitors.map((o: any) => <li key={o.domain}>{o.domain}: seen in {o.searches_seen} search(es), best position {o.best_position}{o.verified_business_competitor ? " · also a verified business competitor" : ""}</li>)}</ul></Details>}
      {cd?.content_competitors?.length > 0 && <Details summary={`Content competitors (${cd.content_competitors.length}): sites ranking with articles`}>
        <ul className="list-disc pl-5 text-xs" data-testid="content-competitors">{cd.content_competitors.map((o: any) => <li key={o.domain}>{o.domain}: {o.pages.join(", ")}</li>)}</ul></Details>}
      {(report.directories?.length > 0 || report.unverified_competitors > 0) && <details className="text-sm">
        <summary className="cursor-pointer">Directories and list pages used as sources ({report.directories?.length ?? 0}); {report.unverified_competitors ?? 0} companies could not be verified and are not shown</summary>
        <ul className="mt-2 list-disc pl-5 text-xs">{(report.directories ?? []).map((d: any) => <li key={d.domain}>{d.domain} ({d.kind}): {d.companies_found.length} companies found through it</li>)}</ul>
      </details>}
    </div>
  );
}

function RecommendationsTab({ q }: { q: any }) {
  const [open, setOpen] = useState<number | null>(null);
  if (q.isLoading) return <Spinner />;
  if (q.error) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  const items: any[] = q.data ?? [];
  if (!items.length) return <EmptyState title="No keyword recommendations yet" description="Needs measured demand: connect Google Ads or Search Console, then re-run." />;
  return (
    <div className="space-y-2">
      <p className="text-xs text-fg-muted">These are also listed under <Link className="underline" to="/recommendations">Recommendations</Link>, where you can mark them in progress or applied.</p>
      {items.map((r) => (
        <Card key={r.id} padded={false}>
          <button className="flex w-full flex-wrap items-center gap-2 p-3 text-left" onClick={() => setOpen(open === r.id ? null : r.id)} aria-expanded={open === r.id}>
            {open === r.id ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
            <PriorityBadge priority={r.priority_label} /><span className="font-medium">{r.title}</span>
            <Badge>{r.category}</Badge>{r.confidence && <Badge title="How much of this is backed by measured data">confidence {r.confidence}</Badge>}<Badge>{r.status.replace("_", " ")}</Badge>
          </button>
          {open === r.id && <div className="space-y-3 border-t border-line p-3 text-sm">
            <div><div className="text-xs font-medium uppercase text-fg-muted">Problem identified</div><p>{r.problem}</p></div>
            <div><div className="text-xs font-medium uppercase text-fg-muted">Why this matters</div><p>{r.why}</p></div>
            <div><div className="text-xs font-medium uppercase text-fg-muted">Recommended action</div><p>{r.fix}</p></div>
            <StructuredRec rec={r} />
            {r.ai_suggestion && <div className="rounded-lg bg-violet-50 px-3 py-2 dark:bg-violet-950/30"><div className="mb-1 flex items-center gap-2 text-xs font-medium uppercase text-fg-muted">In plain words <SourceBadge kind="ai" /><span className="normal-case">AI-written from the facts above ({r.ai_provider})</span></div><AiText text={r.ai_suggestion} /></div>}
          </div>}
        </Card>))}
    </div>
  );
}
