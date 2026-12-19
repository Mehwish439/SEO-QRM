import { useQuery } from "@tanstack/react-query";
import {
  Activity, AlertOctagon, CheckCircle2, FileText, Gauge, Globe, LayoutDashboard, ListChecks, Loader2, MousePointerClick, Plus, Search, ShieldCheck,
  Sparkles, Target, TrendingDown, TrendingUp, Eye,
} from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Bar, BarChart, CartesianGrid, Cell, Legend, Pie, PieChart, ResponsiveContainer, Tooltip as ChartTooltip, XAxis, YAxis } from "recharts";
import { axisTick, Sparkline, tooltipProps, tooltipStyle, TrendChart } from "../components/charts";
import { Ga4Dashboard } from "../components/ga4";
import {
  Badge, Button, Card, chartSemantic, Delta, EmptyState, ErrorBox, Input, MetricCard, PageHeader, PriorityIndicator, ProgressBar, ScoreRing,
  SectionHeading, SegmentedControl, SeverityBadge, SkeletonCards, SkeletonRows, useShowMore,
} from "../components/ui";
import { api } from "../lib/api";
import { type Site, useSite } from "../lib/context";
import { ScopeCorrectedBadge } from "../components/crawlScope";
import { ScoreLabel } from "../components/siteHealth";
import { SeoScores } from "../components/seoScores";
import { headlineOf } from "../lib/scoring";
import { fmtDate, fmtInt, fmtNum, fmtPct, SEVERITIES, SEVERITY_COLOR, shortUrl, timeAgo, titleCase } from "../lib/format";

const STATUS_CLASS_COLOR: Record<string, string> = { "2xx": "#0d9488", "3xx": "#4f46e5", "4xx": "#d97706", "5xx": "#dc2626", error: "#991b1b", blocked: "#64748b" };
const JOB_TONE: Record<string, string> = { completed: "green", running: "blue", queued: "gray", failed: "red", cancelled: "amber" };
const linkClass = "text-xs font-medium text-brand-700 hover:underline dark:text-brand-300";
const CHART_H = 200;
const NoChart = ({ text, action }: { text: string; action?: React.ReactNode }) => (
  <div className="flex h-28 flex-col items-center justify-center gap-2 text-center text-xs text-slate-500 dark:text-slate-400">{text}{action}</div>
);

/* ------------------------------------------------------------------ date ranges */
type RangeId = "7" | "28" | "90" | "180" | "custom";
const RANGES: { id: RangeId; label: string; title: string }[] = [
  { id: "7", label: "7 days", title: "Last 7 days" }, { id: "28", label: "28 days", title: "Last 28 days" },
  { id: "90", label: "3 months", title: "Last 3 months" }, { id: "180", label: "6 months", title: "Last 6 months" }, { id: "custom", label: "Custom", title: "Custom date range" },
];
const addDays = (iso: string, n: number) => { const d = new Date(`${iso}T00:00:00Z`); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); };
const spanDays = (a: string, b: string) => Math.round((Date.parse(`${b}T00:00:00Z`) - Date.parse(`${a}T00:00:00Z`)) / 86400000) + 1;

/* ------------------------------------------------------------------ multi-site cards */
function SiteCard({ s, selected, onSelect }: { s: Site; selected: boolean; onSelect: () => void }) {
  const sev = s.last_crawl?.issues_by_severity;
  return (
    <div className={`rounded-xl border bg-white p-4 shadow-card transition dark:bg-slate-900 ${selected ? "border-brand-500 ring-1 ring-brand-500/30 dark:border-brand-400" : "border-slate-200/90 hover:border-slate-300 dark:border-slate-800"}`}>
      <div className="flex items-start gap-3">
        <ScoreRing score={headlineOf(s.last_crawl)} size={64} />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <h3 className="truncate text-sm font-semibold text-ink dark:text-slate-100">{s.name}</h3>
            {selected && <Badge tone="indigo">selected</Badge>}
          </div>
          <div className="truncate text-xs text-slate-500 dark:text-slate-400">{s.domain}</div>
          {s.last_crawl?.health && <ScoreLabel health={s.last_crawl.health} className="mt-1" />}
          <div className="mt-2 flex flex-wrap gap-1">
            {sev ? SEVERITIES.map((k) => (
              <span key={k} title={`${k} issues`} className="inline-flex items-center gap-1 rounded-md bg-slate-100 px-1.5 py-0.5 text-xs tabular-nums text-slate-700 dark:bg-slate-800 dark:text-slate-300">
                <span className="h-1.5 w-1.5 rounded-full" style={{ background: SEVERITY_COLOR[k] }} />{fmtInt(sev[k] ?? 0)}
              </span>
            )) : <span className="text-xs text-slate-500 dark:text-slate-400">No completed crawl yet</span>}
          </div>
        </div>
      </div>
      <div className="mt-3 flex items-center justify-between gap-2 border-t border-slate-100 pt-2 text-xs text-slate-500 dark:border-slate-800 dark:text-slate-400">
        {s.active_crawl ? (
          <Link to="/crawler" onClick={onSelect} className="inline-flex items-center gap-1.5 font-medium text-brand-700 hover:underline dark:text-brand-300"><Loader2 className="h-3.5 w-3.5 animate-spin" /> crawling…</Link>
        ) : <span>Last crawl: {s.last_crawl ? timeAgo(s.last_crawl.finished_at) : "never"}</span>}
        {selected ? <Link to={s.last_crawl ? "/audit" : "/crawler"} className="font-medium text-brand-700 hover:underline dark:text-brand-300">{s.last_crawl ? "Open audit" : "Start a crawl"}</Link>
          : <button onClick={onSelect} className="font-medium text-brand-700 hover:underline dark:text-brand-300">Select</button>}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ search performance (Search Console) */
function useGsc(site: Site, range: RangeId, custom: { start: string; end: string }) {
  // The unfiltered call returns the last 28 days of stored data and the available date span; other ranges are anchored on that span.
  const base = useQuery<any>({ queryKey: ["gsc", site.id, "performance", "", ""], queryFn: () => api.get(`/sites/${site.id}/gsc/performance`) });
  const avail = base.data?.range ?? {};
  const end: string | undefined = range === "custom" ? custom.end || avail.available_end : avail.available_end;
  const start: string | undefined = range === "custom" ? custom.start || undefined : end ? addDays(end, -(Number(range) - 1)) : undefined;
  const valid = !!start && !!end && start <= end;
  const isDefault = range === "28";
  const cur = useQuery<any>({ queryKey: ["gsc", site.id, "performance", start, end], enabled: !!base.data?.dated && valid && !isDefault,
    queryFn: () => api.get(`/sites/${site.id}/gsc/performance`, { start, end }) });
  const data = isDefault ? base.data : cur.data;
  const effStart: string | undefined = data?.range?.start ?? start;
  const effEnd: string | undefined = data?.range?.end ?? end;
  // Only compare when the whole previous period lies inside the stored data; otherwise its totals would be artificially low.
  const span = effStart && effEnd ? spanDays(effStart, effEnd) : 0;
  const prevStart = effStart ? addDays(effStart, -span) : undefined;
  const prevEnd = effStart ? addDays(effStart, -1) : undefined;
  const comparable = !!prevStart && !!avail.available_start && prevStart >= avail.available_start;
  const prev = useQuery<any>({ queryKey: ["gsc", site.id, "performance", prevStart, prevEnd], enabled: !!data?.dated && comparable,
    queryFn: () => api.get(`/sites/${site.id}/gsc/performance`, { start: prevStart, end: prevEnd }) });
  return { base, data, loading: base.isLoading || (!isDefault && cur.isLoading), error: base.error ?? cur.error, prev: comparable ? prev.data : undefined, comparable, valid, avail };
}

function SearchPerformance({ site, range, custom }: { site: Site; range: RangeId; custom: { start: string; end: string } }) {
  const g = useGsc(site, range, custom);
  const d = g.data;
  const series = useMemo(() => {
    const cur: any[] = d?.series ?? [];
    const before: any[] = g.prev?.series ?? [];
    // align the previous period day by day (day 1 with day 1) so both lines share one time axis
    return cur.map((p, i) => ({ ...p, label: fmtDate(p.date), ctr_pct: p.ctr * 100,
      prev_clicks: before[i]?.clicks ?? null, prev_impressions: before[i]?.impressions ?? null, prev_ctr_pct: before[i] ? before[i].ctr * 100 : null, prev_position: before[i]?.position ?? null }));
  }, [d, g.prev]);
  if (g.loading) return <SkeletonCards count={4} />;
  if (g.error) return <ErrorBox error={g.error} onRetry={() => g.base.refetch()} />;
  if (!g.base.data?.has_data) {
    return (
      <Card><EmptyState icon={<Search />} title="No Search Console data yet"
        description="Connect Google Search Console to see your actual search queries, clicks and impressions. Data is downloaded from your own Search Console property."
        action={<Link to="/search-console"><Button variant="primary" size="sm">Connect Search Console</Button></Link>} /></Card>
    );
  }
  if (range === "custom" && !g.valid) return <Card><EmptyState title="Choose a valid date range" description="Pick a start date that is on or before the end date, inside the available data." /></Card>;
  if (!d) return <SkeletonCards count={4} />;
  const t = d.totals ?? {};
  const p = g.prev?.totals;
  const cmp = g.comparable ? undefined : "No previous-period data";
  const compareLine = g.comparable && g.prev ? { compareName: "Previous period" } : null;
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
        <MetricCard label="Organic clicks" icon={<MousePointerClick />} value={fmtInt(t.clicks)} tooltip="Clicks from Google Search results to your site (Search Console)."
          delta={cmp ? <span className="text-slate-400">{cmp}</span> : <Delta now={t.clicks} before={p?.clicks} />} chart={<Sparkline data={series} dataKey="clicks" color={chartSemantic.primary} label="Clicks trend" />} />
        <MetricCard label="Search impressions" icon={<Eye />} value={fmtInt(t.impressions)} tooltip="How often your pages were shown in Google Search results."
          delta={cmp ? <span className="text-slate-400">{cmp}</span> : <Delta now={t.impressions} before={p?.impressions} />} chart={<Sparkline data={series} dataKey="impressions" color={chartSemantic.primary} label="Impressions trend" />} />
        <MetricCard label="Average CTR" icon={<Target />} value={t.impressions ? fmtPct(t.ctr, 2) : null} tooltip="Clicks divided by impressions. Low CTR at a good position usually means the title or description could be more compelling."
          delta={cmp ? <span className="text-slate-400">{cmp}</span> : <Delta now={t.ctr} before={p?.ctr} format="points" />} chart={<Sparkline data={series} dataKey="ctr_pct" color={chartSemantic.positive} label="CTR trend" />} />
        <MetricCard label="Average position" icon={<TrendingUp />} value={t.position === null || t.position === undefined ? null : fmtNum(t.position, 1)} tooltip="Impression-weighted average ranking position. Lower is better."
          delta={cmp ? <span className="text-slate-400">{cmp}</span> : <Delta now={t.position} before={p?.position} goodWhen="down" format="absolute" />} chart={<Sparkline data={series} dataKey="position" color={chartSemantic.warning} label="Position trend" />} />
      </div>
      {series.length > 1 && (
        <div className="grid gap-3 lg:grid-cols-2">
          <Card title="Organic clicks over time" description={compareLine ? "Dashed line: the previous period of the same length" : "Daily clicks from Google Search"}>
            <TrendChart data={series} dataKey="clicks" name="Clicks" compareKey={compareLine ? "prev_clicks" : undefined} format={(v) => fmtInt(v)} integer />
          </Card>
          <Card title="Search impressions over time" description={compareLine ? "Dashed line: the previous period of the same length" : "Daily impressions in Google Search"}>
            <TrendChart data={series} dataKey="impressions" name="Impressions" compareKey={compareLine ? "prev_impressions" : undefined} format={(v) => fmtInt(v)} integer />
          </Card>
          <Card title="Click-through rate" description="Daily clicks ÷ impressions">
            <TrendChart data={series} dataKey="ctr_pct" name="CTR" color={chartSemantic.positive} compareKey={compareLine ? "prev_ctr_pct" : undefined} format={(v) => `${v.toFixed(1)}%`} />
          </Card>
          <Card title="Average position" description="Lower is better; the axis is inverted so up means improving">
            <TrendChart data={series} dataKey="position" name="Position" color={chartSemantic.warning} area={false} reversed compareKey={compareLine ? "prev_position" : undefined} format={(v) => v.toFixed(1)} />
          </Card>
        </div>
      )}
      <KeywordPerformance queries={d.queries ?? []} />
    </div>
  );
}

function KeywordPerformance({ queries }: { queries: any[] }) {
  const top = [...queries].sort((a, b) => b.clicks - a.clicks || b.impressions - a.impressions).slice(0, 8);
  return (
    <Card title="Keyword performance" description="Top Search Console queries in this period, by clicks" padded={false} actions={<Link to="/search-console" className={linkClass}>All queries</Link>}>
      {!top.length ? <NoChart text="No query rows in this period." /> : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[560px] text-sm">
            <thead><tr className="border-b border-slate-200 bg-slate-50/80 text-[11px] uppercase tracking-wide text-slate-500 dark:border-slate-800 dark:bg-slate-800/40 dark:text-slate-400">
              <th className="px-4 py-2 text-left font-medium">Query</th><th className="px-3 py-2 text-right font-medium">Clicks</th><th className="px-3 py-2 text-right font-medium">Impressions</th>
              <th className="px-3 py-2 text-right font-medium">CTR</th><th className="px-4 py-2 text-right font-medium">Position</th></tr></thead>
            <tbody>{top.map((q) => (
              <tr key={q.key} className="border-b border-slate-100 last:border-0 dark:border-slate-800/70">
                <td className="max-w-xs truncate px-4 py-2 font-medium text-ink dark:text-slate-100" title={q.key}>{q.key}</td>
                <td className="px-3 py-2 text-right tabular-nums">{fmtInt(q.clicks)}</td><td className="px-3 py-2 text-right tabular-nums">{fmtInt(q.impressions)}</td>
                <td className="px-3 py-2 text-right tabular-nums">{q.impressions ? fmtPct(q.ctr, 1) : "Not available"}</td>
                <td className="px-4 py-2 text-right tabular-nums">{q.position === null || q.position === undefined ? "Not available" : fmtNum(q.position, 1)}</td>
              </tr>))}</tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

/* ------------------------------------------------------------------ keyword trends (latest AI keyword research run) */
function TrendsInsights({ site }: { site: Site }) {
  const runs = useQuery<any[]>({ queryKey: ["kwr-runs", site.id], queryFn: () => api.get(`/sites/${site.id}/keyword-research`) });
  const last = (runs.data ?? []).find((r) => r.status === "completed");
  const job = useQuery<any>({ queryKey: ["kwr-job", last?.id, last?.status], enabled: !!last, queryFn: () => api.get(`/jobs/${last.id}`) });
  const kws: any[] = (job.data?.result?.keywords ?? []).filter((k: any) => !k.off_topic);
  const rising = kws.filter((k) => k.trend === "rising");
  const falling = kws.filter((k) => k.trend === "falling" || k.declining);
  return (
    <Card title="Keyword trends" description="From your latest AI keyword research run" actions={<Link to="/ai-keywords" className={linkClass}>Open research</Link>}>
      {runs.isLoading || job.isLoading ? <SkeletonRows rows={4} /> : !last ? (
        <NoChart text="Run AI keyword research to see rising and falling searches, Google Trends interest and search intent." action={<Link to="/ai-keywords" className={linkClass}>Start keyword research</Link>} />
      ) : (
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-2">
            <div className="rounded-lg bg-accent-50 px-3 py-2 dark:bg-accent-900/30"><div className="flex items-center gap-1 text-xs text-accent-800 dark:text-accent-300"><TrendingUp className="h-3.5 w-3.5" />Rising</div><div className="text-lg font-semibold tabular-nums text-ink dark:text-slate-100">{fmtInt(rising.length)}</div></div>
            <div className="rounded-lg bg-red-50 px-3 py-2 dark:bg-red-950/30"><div className="flex items-center gap-1 text-xs text-red-700 dark:text-red-300"><TrendingDown className="h-3.5 w-3.5" />Falling or losing clicks</div><div className="text-lg font-semibold tabular-nums text-ink dark:text-slate-100">{fmtInt(falling.length)}</div></div>
          </div>
          {rising.length > 0 && <ul className="space-y-1 text-sm">{rising.slice(0, 5).map((k) => (
            <li key={k.keyword} className="flex items-center justify-between gap-2"><span className="truncate" title={k.keyword}>{k.keyword}</span>
              <span className="shrink-0 text-xs text-slate-500 dark:text-slate-400">{typeof k.trend_score === "number" ? `Trends interest ${k.trend_score}/100` : k.intent ? titleCase(k.intent) : ""}</span></li>))}</ul>}
          <p className="text-[11px] leading-snug text-slate-500 dark:text-slate-400">Direction comes from Google Ads monthly history where available. Google Trends interest is relative (0–100) and is not search volume. Run from {timeAgo(last.created_at)}.</p>
        </div>
      )}
    </Card>
  );
}

/* ------------------------------------------------------------------ site health */
function useSiteOverview(site: Site) {
  return useQuery<any>({ queryKey: ["overview", site.id], queryFn: () => api.get(`/sites/${site.id}/overview`), refetchInterval: site.active_crawl ? 5000 : false });
}

function HealthKpis({ site, qrm }: { site: Site; qrm: any }) {
  const ov = useSiteOverview(site);
  const content = useQuery<any>({ queryKey: ["recs", site.id, "content-pending"], queryFn: () => api.get(`/sites/${site.id}/recommendations`, { category: "content", status: "pending", per_page: 1 }) });
  const siteRecs = useQuery<any>({ queryKey: ["recs", site.id, "counts"], queryFn: () => api.get(`/sites/${site.id}/recommendations`, { per_page: 1 }) });
  const speed = useQuery<any[]>({ queryKey: ["pagespeed-history", site.id], queryFn: () => api.get("/pagespeed/history", { site_id: site.id, limit: 50 }) });
  if (ov.isLoading) return <SkeletonCards count={6} className="lg:grid-cols-6" />;
  const latest = ov.data?.latest;
  const history: any[] = ov.data?.history ?? [];
  const health = latest?.health ?? null;
  const prevEntry = history.length > 1 ? history[history.length - 2] : null;
  const formulaChanged = !!(prevEntry && health && prevEntry.version !== health.version);
  const scopeChanged = !!(prevEntry && latest?.scope_corrected);  // a crawl scope correction is not an SEO improvement or decline
  const prevScore = prevEntry && !formulaChanged && !scopeChanged ? prevEntry.score : null;  // never subtract scores of different formulas or scopes
  const sev = latest?.stats?.issues_by_severity ?? {};
  const mobile = (speed.data ?? []).find((r) => r.strategy === "mobile" && typeof r.scores?.performance === "number");
  const score = latest ? headlineOf(latest) : null;
  const overall = qrm?.health;
  const tone = (v: number | null | undefined, good = 85, ok = 65) => (v === null || v === undefined ? undefined : v >= good ? "good" : v >= ok ? "warn" : "bad");
  return (
    <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
      <MetricCard label="Overall SEO health" icon={<ShieldCheck />} value={qrm?.health_score ?? null} tone={tone(qrm?.health_score, 80, 60)}
        tooltip={overall?.version === 1 ? "Average legacy v1 score of the latest audit of every website (no Site Health v2 audit yet)."
          : "Average Site Health v2 score of the latest audit of every website. Scores from different formulas are never averaged together."}
        hint={qrm ? `${overall?.label ?? "Score"} · ${overall?.sites_scored ?? 0} of ${qrm.sites} website${qrm.sites === 1 ? "" : "s"}${overall?.mixed_versions ? ` · ${overall.legacy_sites.length} still on legacy v1` : ""}` : undefined} />
      <MetricCard label={health?.legacy ? "Technical score (legacy v1)" : "Site Health v2"} icon={<Activity />} value={score === null ? null : fmtNum(score, 0)} tone={tone(score)} to="/audit"
        tooltip={health?.legacy ? "Legacy v1 score of a crawl made before Site Health v2 (original inputs not recorded). The next audit uses Site Health v2."
          : "Site Health v2 of the latest completed crawl: errors and warnings deduct by severity and spread; notices never do. Not Semrush's or Google's formula."}
        delta={prevScore !== null && score !== null ? <Delta now={score} before={prevScore} format="absolute" />
          : scopeChanged ? <span className="text-xs text-amber-700 dark:text-amber-400" title={(latest.scope_correction_reasons ?? []).join("\n")}>scope corrected, not comparable</span>
          : formulaChanged ? <span className="text-xs text-amber-700 dark:text-amber-400">formula changed, not comparable</span> : undefined}
        hint={latest ? `${health && health.status !== "complete" && !health.legacy ? `${health.status === "provisional" ? "Provisional" : "Not available"} · ` : ""}Crawl ${timeAgo(latest.finished_at)}` : "Run a crawl"} />
      <MetricCard label="Content SEO" icon={<FileText />} value={content.data ? fmtInt(content.data.total) : null} to="/recommendations"
        tooltip="Pending content recommendations (titles, headings, descriptions, thin content). The platform does not compute a separate content score."
        hint="pending content fixes" tone={content.data ? (content.data.total ? "warn" : "good") : undefined} />
      <MetricCard label="Critical / high issues" icon={<AlertOctagon />} value={latest ? `${fmtInt(sev.critical ?? 0)} / ${fmtInt(sev.high ?? 0)}` : null} to="/audit"
        tone={latest ? (sev.critical ? "bad" : sev.high ? "warn" : "good") : undefined} hint={latest ? "latest crawl" : "Run a crawl"} />
      <MetricCard label="Open recommendations" icon={<ListChecks />} value={siteRecs.data ? fmtInt((siteRecs.data.by_status?.pending ?? 0) + (siteRecs.data.by_status?.in_progress ?? 0)) : null}
        to="/recommendations" hint="pending or in progress" />
      <MetricCard label="Mobile performance" icon={<Gauge />} value={mobile ? mobile.scores.performance : null} tone={tone(mobile?.scores?.performance, 90, 50)} to="/pagespeed"
        tooltip="Lighthouse performance score of the most recent mobile PageSpeed test for this website." hint={mobile ? `PageSpeed ${timeAgo(mobile.created_at)}` : "No PageSpeed test yet"} />
    </div>
  );
}

function SiteHealthCharts({ site }: { site: Site }) {
  const q = useSiteOverview(site);
  if (q.isLoading) return <SkeletonCards count={3} className="lg:grid-cols-3" />;
  if (q.error) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  const latest = q.data.latest;
  if (!latest) {
    return (
      <Card><EmptyState icon={<Activity />} title={site.active_crawl ? "First crawl in progress" : "No completed crawl yet"}
        description={site.active_crawl ? "Scores, issues and charts appear here as soon as the crawl finishes." : "Run a website crawl to discover technical SEO issues and start tracking your score."}
        action={<Link to="/crawler"><Button size="sm" variant="primary">{site.active_crawl ? "View progress" : "Start a crawl"}</Button></Link>} /></Card>
    );
  }
  const stats: Record<string, any> = latest.stats ?? {};
  // v1 and v2 are separate series, so a line never joins scores of different formulas
  const history: any[] = (q.data.history ?? []).map((h: any) => ({ ...h, label: h.date ? fmtDate(h.date) : `#${h.id}`,
    score_v2: h.version === 2 ? h.score : null, score_v1: h.version === 1 ? h.score : null }));
  const hasV1 = history.some((h) => h.score_v1 !== null), hasV2 = history.some((h) => h.score_v2 !== null);
  const corrected = history.filter((h) => h.scope_corrected).map((h) => `#${h.id}`);
  const statusData = Object.entries(stats.status_classes ?? {}).map(([name, value]) => ({ name, value: Number(value) })).sort((a, b) => a.name.localeCompare(b.name));
  return (
    <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
      <Card title="SEO score history" description={<>{hasV1 && hasV2 ? "Site Health v2 and legacy v1 shown as separate lines (different formulas)" : hasV2 ? "Site Health v2 per completed crawl" : "Legacy v1 score per completed crawl"}
        {corrected.length > 0 && <span className="mt-1 flex items-center gap-1.5"><ScopeCorrectedBadge /> at {corrected.join(", ")}: the move there reflects the crawl scope, not SEO work</span>}</>}>
        {history.length < 2 ? <NoChart text="The trend appears after the second completed crawl." />
          : <TrendChart data={history} dataKey={hasV2 ? "score_v2" : "score_v1"} name={hasV2 ? "Site Health v2" : "Legacy v1 score"}
            compareKey={hasV1 && hasV2 ? "score_v1" : undefined} compareName="Legacy v1 score" area={false} domain={[0, 100]} format={(v) => fmtNum(v, 0)} height={CHART_H} />}
      </Card>
      <Card title="Issues by severity" description="Per completed crawl">
        {!history.length ? <NoChart text="No data" /> : (
          <ResponsiveContainer width="100%" height={CHART_H}>
            <BarChart data={history} margin={{ top: 8, right: 8, bottom: 0, left: -12 }}>
              <CartesianGrid strokeDasharray="3 3" vertical={false} />
              <XAxis dataKey="label" tick={axisTick} tickLine={false} axisLine={false} minTickGap={24} />
              <YAxis allowDecimals={false} tick={axisTick} tickLine={false} axisLine={false} />
              <ChartTooltip {...tooltipProps} cursor={{ fill: "#94a3b81a" }} />
              <Legend iconType="circle" iconSize={8} wrapperStyle={{ fontSize: 11 }} />
              {SEVERITIES.map((s) => <Bar key={s} dataKey={s} name={titleCase(s)} stackId="sev" fill={SEVERITY_COLOR[s]} maxBarSize={36} />)}
            </BarChart>
          </ResponsiveContainer>
        )}
      </Card>
      <Card title="HTTP status" description={`Latest crawl · ${fmtInt(stats.total_urls ?? latest.pages_crawled)} URLs · ${fmtInt(stats.indexable_pages)} indexable`}>
        {!statusData.length ? <NoChart text="No data" /> : (
          <ResponsiveContainer width="100%" height={CHART_H}>
            <PieChart>
              <Pie data={statusData} dataKey="value" nameKey="name" innerRadius={50} outerRadius={74} paddingAngle={2} stroke="none">
                {statusData.map((d) => <Cell key={d.name} fill={STATUS_CLASS_COLOR[d.name] ?? "#64748b"} />)}
              </Pie>
              <ChartTooltip contentStyle={tooltipStyle} itemStyle={{ color: "#f1f5f9" }} />
              <Legend iconType="circle" iconSize={8} wrapperStyle={{ fontSize: 11 }} />
            </PieChart>
          </ResponsiveContainer>
        )}
      </Card>
    </div>
  );
}

/* ------------------------------------------------------------------ recommendations, improvements, speed, competitors */
function RecommendationSummary({ qrm }: { qrm: any }) {
  const recs = qrm.recommendations;
  const by: Record<string, number> = recs.by_status ?? {};
  const total = Object.values(by).reduce((a, b) => a + Number(b), 0);
  const order: [string, string, string][] = [["pending", "Pending", "bg-slate-300 dark:bg-slate-600"], ["in_progress", "In progress", "bg-blue-500"], ["applied", "Applied", "bg-amber-400"], ["verified", "Verified", "bg-accent-600"], ["rejected", "Dismissed", "bg-slate-200 dark:bg-slate-700"]];
  return (
    <Card title="AI recommendations" description="Status of every recommendation, and the most important open ones" actions={<Link to="/recommendations" className={linkClass}>Open workspace</Link>}>
      {total > 0 ? (
        <>
          <div className="flex h-2 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800" role="img" aria-label="Recommendation status distribution">
            {order.map(([k, , cls]) => by[k] ? <div key={k} className={`${cls} border-r-2 border-white last:border-0 dark:border-slate-900`} style={{ width: `${(by[k] / total) * 100}%` }} title={`${k}: ${by[k]}`} /> : null)}
          </div>
          <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs text-slate-600 dark:text-slate-300">
            {order.map(([k, label, cls]) => <span key={k} className="inline-flex items-center gap-1"><span className={`h-2 w-2 rounded-full ${cls}`} />{label} <b className="tabular-nums">{fmtInt(by[k] ?? 0)}</b></span>)}
          </div>
        </>
      ) : null}
      <ul className="mt-3 divide-y divide-slate-100 dark:divide-slate-800">
        {recs.top.slice(0, 5).map((r: any) => (
          <li key={r.id} className="flex items-start gap-3 py-2">
            <PriorityIndicator priority={r.severity} className="mt-0.5 w-20 shrink-0" />
            <div className="min-w-0"><div className="text-sm font-medium text-ink dark:text-slate-100">{r.title}</div>
              <div className="truncate text-xs text-slate-500 dark:text-slate-400" title={r.url}>{r.site} · {shortUrl(r.url)}</div></div>
          </li>
        ))}
        {!recs.top.length && <li className="py-2 text-sm text-slate-500">No open recommendations. Run the AI SEO Agent after a crawl.</li>}
      </ul>
    </Card>
  );
}

function RecentImprovements({ site }: { site: Site }) {
  const q = useQuery<any>({ queryKey: ["recs", site.id, "applied-dash"], queryFn: () => api.get(`/sites/${site.id}/recommendations`, { group: "applied", sort: "updated", per_page: 6 }) });
  const items: any[] = q.data?.items ?? [];
  return (
    <Card title="Recent improvements" description="Changes you marked as published; a later crawl verifies them" actions={<Link to="/recommendations" className={linkClass}>View all</Link>}>
      {q.isLoading ? <SkeletonRows rows={4} /> : q.error ? <ErrorBox error={q.error} /> : !items.length ? (
        <NoChart text="No applied improvements yet. Approve and publish a recommendation, then mark it as published." />
      ) : (
        <ul className="divide-y divide-slate-100 dark:divide-slate-800">{items.map((r) => (
          <li key={r.id} className="flex items-start gap-2 py-2">
            {r.status === "verified" ? <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-accent-600" /> : <Loader2 className="mt-0.5 h-4 w-4 shrink-0 text-amber-500" />}
            <div className="min-w-0"><div className="text-sm text-ink dark:text-slate-100">{r.title}</div>
              <div className="truncate text-xs text-slate-500 dark:text-slate-400">{r.status === "verified" ? "Verified by a later crawl" : "Awaiting verification"} · {shortUrl(r.url)}</div></div>
          </li>))}</ul>
      )}
    </Card>
  );
}

function PageSpeedOverview({ site }: { site: Site }) {
  const q = useQuery<any[]>({ queryKey: ["pagespeed-history", site.id], queryFn: () => api.get("/pagespeed/history", { site_id: site.id, limit: 50 }) });
  const latestBy = (s: string) => (q.data ?? []).find((r) => r.strategy === s);
  return (
    <Card title="PageSpeed" description="Most recent Lighthouse test per device" actions={<Link to="/pagespeed" className={linkClass}>Run a test</Link>}>
      {q.isLoading ? <SkeletonRows rows={3} /> : !(q.data ?? []).length ? (
        <NoChart text="No PageSpeed tests for this website yet." action={<Link to="/pagespeed" className={linkClass}>Test your homepage</Link>} />
      ) : (
        <div className="grid grid-cols-2 gap-3">
          {["mobile", "desktop"].map((s) => {
            const r = latestBy(s);
            return (
              <div key={s} className="rounded-lg border border-slate-100 p-3 text-center dark:border-slate-800">
                <div className="mb-1 text-xs font-medium text-slate-500 dark:text-slate-400">{titleCase(s)}</div>
                {r ? <><ScoreRing score={r.scores?.performance} size={76} label="perf." /><div className="mt-1 text-[11px] text-slate-500 dark:text-slate-400">LCP {r.lab?.LCP?.value ? `${(r.lab.LCP.value / 1000).toFixed(1)} s` : "Not available"} · {timeAgo(r.created_at)}</div></>
                  : <div className="py-6 text-xs text-slate-400">Not tested</div>}
              </div>
            );
          })}
        </div>
      )}
    </Card>
  );
}

function CompetitorOverview({ site }: { site: Site }) {
  const q = useQuery<any>({ queryKey: ["competitors", site.id, "dash"], queryFn: () => api.get(`/sites/${site.id}/competitors`) });
  const list: any[] = q.data?.competitors ?? [];
  return (
    <Card title="Competitors" description="Crawled competitor sites and topic overlap with yours" actions={<Link to="/competitors" className={linkClass}>Compare</Link>}>
      {q.isLoading ? <SkeletonRows rows={4} /> : q.error ? <ErrorBox error={q.error} /> : !list.length ? (
        <NoChart text="Add competitors to compare pages, content gaps and shared topics." action={<Link to="/competitors" className={linkClass}>Add a competitor</Link>} />
      ) : (
        <ul className="divide-y divide-slate-100 dark:divide-slate-800">{list.slice(0, 5).map((c) => (
          <li key={c.id} className="flex items-center gap-3 py-2">
            <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-slate-100 text-xs font-semibold uppercase text-slate-600 dark:bg-slate-800 dark:text-slate-300">{(c.name || c.domain || "?").slice(0, 2)}</span>
            <div className="min-w-0 flex-1"><div className="truncate text-sm font-medium text-ink dark:text-slate-100">{c.name}</div>
              <div className="truncate text-xs text-slate-500 dark:text-slate-400">{c.domain} · {c.profile ? `${fmtInt(c.profile.urls_crawled)} pages · crawled ${timeAgo(c.profile.crawled_at)}` : c.crawl_running ? "crawling…" : "not crawled yet"}</div></div>
            <div className="text-right text-xs text-slate-500 dark:text-slate-400">{c.profile?.keyword_overlap ? <><b className="tabular-nums text-ink dark:text-slate-100">{fmtInt(c.profile.keyword_overlap.shared_terms)}</b> shared topics</> : null}</div>
          </li>))}</ul>
      )}
    </Card>
  );
}

function CrawlActivity({ qrm, jobs }: { qrm: any; jobs: any[] }) {
  const shownJobs = useShowMore(jobs, 4);
  return (
    <Card title="Recent crawl activity" description="Audits and background jobs" padded={false}>
      <ul className="divide-y divide-slate-100 dark:divide-slate-800">
        {qrm.recent_audits.slice(0, 4).map((a: any) => (
          <li key={`a${a.id}`} className="flex items-center justify-between gap-2 px-4 py-2 text-sm">
            <span className="min-w-0 truncate">{a.site} <span className="text-xs text-slate-500">audit #{a.id}</span> {a.scope_corrected && <ScopeCorrectedBadge />}</span>
            <span className="flex shrink-0 items-center gap-2 text-xs text-slate-500"><Badge tone={JOB_TONE[a.status] ?? "gray"}>{a.status}</Badge>{a.status !== "completed" ? "–" : a.score === null ? "Not available" : `${a.legacy ? "Legacy v1 " : "Site Health v2 "}${a.score}`} · {timeAgo(a.at)}</span>
          </li>
        ))}
        {shownJobs.visible.map((j) => (
          <li key={`j${j.id}`} className="px-4 py-2">
            <div className="flex items-center gap-2"><span className="text-sm text-ink dark:text-slate-100">{titleCase(j.kind)}</span><Badge tone={JOB_TONE[j.status] ?? "gray"}>{j.status}</Badge>
              <span className="ml-auto whitespace-nowrap text-xs text-slate-500 dark:text-slate-400">{timeAgo(j.finished_at ?? j.created_at)}</span></div>
            {j.status === "running" ? <div className="mt-1.5"><ProgressBar value={j.progress ?? 0} label={j.message ?? "Working…"} /></div>
              : j.error ? <div className="mt-0.5 break-words text-xs text-red-600 dark:text-red-400">{j.error}</div> : null}
          </li>
        ))}
        {!qrm.recent_audits.length && !jobs.length && <li className="px-4 py-6 text-center text-sm text-slate-500">No crawls yet. <Link to="/crawler" className={linkClass}>Start one</Link></li>}
      </ul>
      {shownJobs.toggle}
    </Card>
  );
}

function Alerts({ alerts }: { alerts: any[] }) {
  const shown = useShowMore(alerts, 5);
  return (
    <Card title="Recent alerts" padded={false} actions={<Link to="/monitoring" className={linkClass}>All alerts</Link>}>
      {!alerts.length ? <NoChart text="No alerts. Monitors raise them when something changes." /> : (<>
        <ul className="divide-y divide-slate-100 dark:divide-slate-800">
          {shown.visible.map((a) => (
            <li key={a.id} className="flex items-start gap-3 px-4 py-2">
              <SeverityBadge severity={a.severity} />
              <div className="min-w-0 flex-1">
                <div className={`break-words text-sm ${a.read ? "text-slate-600 dark:text-slate-400" : "font-medium text-ink dark:text-slate-100"}`}>{a.title}</div>
                <div className="text-xs text-slate-500 dark:text-slate-400">{a.site ?? "Unknown site"} · {timeAgo(a.created_at)}</div>
              </div>
              {!a.read && <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-brand-500" title="Unread" />}
            </li>
          ))}
        </ul>{shown.toggle}</>
      )}
    </Card>
  );
}

/* ------------------------------------------------------------------ page */
export default function Dashboard() {
  const q = useQuery({
    queryKey: ["dashboard"],
    queryFn: () => api.get("/dashboard"),
    refetchInterval: (query) => {
      const d = query.state.data;
      return d && (d.sites.some((s: Site) => s.active_crawl) || d.jobs.some((j: any) => j.status === "running" || j.status === "queued")) ? 4000 : false;
    },
  });
  if (q.isLoading) return <><PageHeader title="Dashboard" icon={<LayoutDashboard />} /><SkeletonCards count={6} className="lg:grid-cols-6" /></>;
  if (q.error) return <><PageHeader title="Dashboard" icon={<LayoutDashboard />} /><ErrorBox error={q.error} onRetry={() => q.refetch()} /></>;
  return <DashboardBody sites={q.data.sites} alerts={q.data.alerts} jobs={q.data.jobs} />;
}

function DashboardBody({ sites, alerts, jobs }: { sites: Site[]; alerts: any[]; jobs: any[] }) {
  const { site, setSiteId } = useSite();
  const navigate = useNavigate();
  const [range, setRange] = useState<RangeId>("28");
  const [custom, setCustom] = useState({ start: "", end: "" });
  const qrm = useQuery<any>({ queryKey: ["qrm-dashboard"], queryFn: () => api.get("/qrm/dashboard"), refetchInterval: 30000 });

  if (!sites.length) {
    return (
      <>
        <PageHeader title="Dashboard" icon={<LayoutDashboard />} />
        <Card>
          <EmptyState icon={<Globe />} title="Add your first website" description="Add a website and run a crawl to see its SEO score, issues and trends here."
            action={<Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => navigate("/sites")}>Add website</Button>} />
        </Card>
      </>
    );
  }

  return (
    <>
      <PageHeader title="Dashboard" icon={<LayoutDashboard />}
        description={site ? <>SEO overview for <span className="font-medium text-slate-700 dark:text-slate-200">{site.name}</span> · {site.domain}</> : "SEO overview"}
        actions={<Button size="sm" icon={<Plus className="h-4 w-4" />} onClick={() => navigate("/sites")}>Manage websites</Button>} />
      <div className="space-y-6">
        {sites.length > 1 && (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {sites.map((s) => <SiteCard key={s.id} s={s} selected={site?.id === s.id} onSelect={() => setSiteId(s.id)} />)}
          </div>
        )}

        {site && (
          <section aria-label="SEO health">
            <SectionHeading title="SEO health" description="Latest audit, recommendations and page speed" />
            {qrm.error ? <ErrorBox error={qrm.error} onRetry={() => qrm.refetch()} /> : <HealthKpis site={site} qrm={qrm.data} />}
          </section>
        )}

        {site && (
          <section aria-label="Search performance">
            <SectionHeading title="Search performance" description="Google Search Console data for the selected period, compared with the previous period of the same length"
              actions={<>
                <SegmentedControl label="Date range" options={RANGES} value={range} onChange={setRange} />
                {range === "custom" && <span className="flex items-center gap-1">
                  <Input type="date" aria-label="Custom start date" className="h-8 w-auto text-xs" value={custom.start} onChange={(e) => setCustom((c) => ({ ...c, start: e.target.value }))} />
                  <span className="text-xs text-slate-400">to</span>
                  <Input type="date" aria-label="Custom end date" className="h-8 w-auto text-xs" value={custom.end} onChange={(e) => setCustom((c) => ({ ...c, end: e.target.value }))} />
                </span>}
              </>} />
            <SearchPerformance key={site.id} site={site} range={range} custom={custom} />
          </section>
        )}

        {site && <section aria-label="SEO scores"><SeoScores key={site.id} siteId={site.id} /></section>}

        {site && (
          <section aria-label="Site health trends">
            <SectionHeading title="Technical health" description="Score and issues per crawl" actions={<Link to="/audit" className={linkClass}>Open site audit</Link>} />
            <SiteHealthCharts site={site} />
          </section>
        )}

        {site && qrm.data && (
          <section aria-label="Opportunities" className="grid items-start gap-3 lg:grid-cols-3">
            <div className="lg:col-span-2"><RecommendationSummary qrm={qrm.data} /></div>
            <TrendsInsights site={site} />
            <RecentImprovements site={site} />
            <PageSpeedOverview site={site} />
            <CompetitorOverview site={site} />
          </section>
        )}

        {site && (
          <section aria-label="Analytics">
            <SectionHeading title="Analytics" description="Google Analytics 4: organic traffic and conversions" />
            <Ga4Dashboard key={site.id} site={site} />
          </section>
        )}

        <section aria-label="Activity" className="grid grid-cols-1 items-start gap-3 lg:grid-cols-2">
          {qrm.data ? <CrawlActivity qrm={qrm.data} jobs={jobs} /> : <Card title="Recent crawl activity"><SkeletonRows /></Card>}
          <Alerts alerts={alerts} />
        </section>

        {qrm.data?.scheduled_audits?.length > 0 && (
          <Card title="Scheduled audits" actions={<Link to="/monitoring" className={linkClass}>Manage</Link>}>
            <ul className="grid gap-1 text-sm sm:grid-cols-2">{qrm.data.scheduled_audits.map((m: any) => <li key={m.id} className="flex justify-between gap-2"><span>{m.site} · every {m.interval_hours} h</span>
              <span className="text-xs text-slate-500">{m.enabled ? `next ${m.next_run ? timeAgo(m.next_run).replace(" ago", "") : "soon"}` : "paused"}{m.last_status ? ` · last ${m.last_status}` : ""}</span></li>)}</ul>
          </Card>
        )}
        <p className="flex items-center gap-1.5 text-[11px] text-slate-400"><Sparkles className="h-3 w-3" />All figures come from your crawls, Search Console, Google Analytics and PageSpeed tests. Nothing is estimated unless labelled.</p>
      </div>
    </>
  );
}
