/** Audit history: score trend from stored audits, and a comparison of any two audits (existing history and compare APIs). */
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip as ChartTooltip, XAxis, YAxis } from "recharts";
import { api } from "../lib/api";
import { fmtDate, fmtDateTime, fmtInt, fmtNum, SEVERITIES, SEVERITY_COLOR, shortUrl } from "../lib/format";
import { AREAS, areaOf } from "../lib/scoring";
import { AREA_ICON, Delta } from "./auditScore";
import { ScopeChangeNotice, ScopeCorrectedBadge } from "./crawlScope";
import { Badge, Card, type Column, DataTable, EmptyState, ErrorBox, Select, SeverityBadge, Spinner, Url } from "./ui";
import { axisTick, tooltipStyle } from "./charts";


interface TrendPoint { id: number; date: string; score: number | null; pages: number; issues_by_severity: Record<string, number>;
  version?: 1 | 2 | null; legacy?: boolean | null; status?: string | null; label?: string | null; adjusted?: boolean | null;
  scope_corrected?: boolean; scope_correction_reasons?: string[]; scope_mode?: string | null }

function Tile({ label, value, hint }: { label: string; value: React.ReactNode; hint?: React.ReactNode }) {
  return (
    <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
      <div className="text-xs text-slate-500 dark:text-slate-400">{label}</div>
      <div className="mt-0.5 text-xl font-semibold tabular-nums text-slate-900 dark:text-slate-100">{value}</div>
      {hint && <div className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">{hint}</div>}
    </div>
  );
}

export function AuditHistory({ siteId, crawlId, base }: { siteId: number; crawlId: number; base?: string }) {
  const navigate = useNavigate();
  const trend = useQuery<{ points: TrendPoint[] }>({ queryKey: ["history-trend", siteId], queryFn: () => api.get(`/sites/${siteId}/history/trend`) });
  const points = trend.data?.points ?? [];
  const latestDefault = points.find((p) => p.id === crawlId)?.id ?? points[points.length - 1]?.id ?? null;
  const [latest, setLatest] = useState<number | null>(null);
  const [baseline, setBaseline] = useState<number | null>(null);
  const cur = latest ?? latestDefault;
  const prevDefault = [...points].reverse().find((p) => cur !== null && p.id < cur)?.id ?? null;
  const base_ = baseline ?? prevDefault;
  const ready = cur !== null && base_ !== null && cur !== base_;
  const diff = useQuery<any>({ queryKey: ["history-compare", siteId, base_, cur], enabled: ready,
    queryFn: () => api.get(`/sites/${siteId}/history/compare`, { baseline_id: base_, latest_id: cur }) });
  const rules = useQuery<any>({ queryKey: ["compare", cur, base_], enabled: ready, queryFn: () => api.get(`/crawls/${cur}/compare/${base_}`) });

  if (trend.isLoading) return <Spinner />;
  if (trend.error) return <ErrorBox error={trend.error} onRetry={() => trend.refetch()} />;
  if (points.length < 2) {
    return <Card><EmptyState title="Only one audit so far" description="Run another audit to see the trend and what was fixed, new or remaining." /></Card>;
  }
  // Site Health v2 and legacy v1 are separate lines: scores of different formulas are never joined or subtracted
  const chart = points.map((p) => ({ name: fmtDate(p.date), id: p.id, v2: p.version === 2 ? p.score : null, v1: p.version !== 2 ? p.score : null, scope: !!p.scope_corrected }));
  const corrections = points.filter((p) => p.scope_corrected);
  const hasV1 = chart.some((c) => c.v1 !== null), hasV2 = chart.some((c) => c.v2 !== null);
  const rows = [...points].reverse().map((p, i, arr) => {
    const prev = arr[i + 1];
    const formulaChanged = !!prev && (prev.version ?? 1) !== (p.version ?? 1);
    const scopeChanged = !!prev && !!p.scope_corrected;  // never subtract scores across a crawl scope correction
    return { ...p, formulaChanged, scopeChanged,
      change: prev && !formulaChanged && !scopeChanged && p.score !== null && prev.score !== null ? p.score - (prev.score as number) : null };
  });
  const scoreStr = (p: TrendPoint) => (p.score === null ? "Not available" : `${fmtNum(p.score, 1)}${p.version === 2 ? "" : " (v1)"}`);
  const option = (p: TrendPoint) => <option key={p.id} value={p.id}>#{p.id} · {fmtDateTime(p.date)} · {scoreStr(p)}</option>;
  const sc = diff.data?.score_change;
  const scopeDiff = diff.data?.scope_change;

  // issue counts per area, before and after (counts of findings, not scores)
  const byArea = AREAS.map((a) => {
    const rs = (rules.data?.issues ?? []).filter((r: any) => areaOf(r.category).id === a.id);
    const before = rs.reduce((x: number, r: any) => x + r.previous, 0), after = rs.reduce((x: number, r: any) => x + r.current, 0);
    return { ...a, before, after, change: after - before };
  });
  const changedRules: any[] = (rules.data?.issues ?? []).filter((r: any) => r.change !== 0);
  const ruleCols: Column<any>[] = [
    { key: "sev", header: "Severity", render: (r) => <SeverityBadge severity={r.severity} /> },
    { key: "title", header: "Issue", render: (r) => <span className="font-medium text-slate-900 dark:text-slate-100">{r.title}</span> },
    { key: "prev", header: "Before", align: "right", render: (r) => fmtInt(r.previous) },
    { key: "cur", header: "After", align: "right", render: (r) => fmtInt(r.current) },
    { key: "chg", header: "Change", align: "right", render: (r) => <span className={scopeDiff?.changed ? "text-slate-500" : r.change < 0 ? "text-emerald-700 dark:text-emerald-400" : "text-red-700 dark:text-red-400"}>{r.change > 0 ? "+" : ""}{fmtInt(r.change)}</span> },
  ];

  return (
    <div className="space-y-3">
      <Card title="Score over time" description={`${points.length} completed audits${hasV1 && hasV2 ? " · Site Health v2 and legacy v1 are different formulas, shown as separate lines" : ""}`}
        actions={corrections.length > 0 ? <span className="inline-flex items-center gap-1.5 text-xs text-slate-500"><ScopeCorrectedBadge />
          {corrections.map((p) => `#${p.id}`).join(", ")}: score moves at these audits come from the crawl scope, not SEO work</span> : undefined}>
        <ResponsiveContainer width="100%" height={220}>
          <LineChart data={chart} margin={{ top: 8, right: 16, bottom: 0, left: -12 }}>
            <CartesianGrid stroke="#94a3b833" vertical={false} />
            <XAxis dataKey="name" tick={axisTick} tickLine={false} axisLine={false} />
            <YAxis domain={[0, 100]} ticks={[0, 25, 50, 75, 100]} tick={axisTick} tickLine={false} axisLine={false} />
            <ChartTooltip contentStyle={tooltipStyle} formatter={(v: any, n: any) => [v === null || v === undefined ? "Not available" : fmtNum(v, 1), n]} labelFormatter={(l, p: any) => `${l} · audit #${p?.[0]?.payload?.id ?? ""}${p?.[0]?.payload?.scope ? " · Scope corrected" : ""}`} />
            {hasV2 && <Line type="monotone" dataKey="v2" name="Site Health v2" stroke="#4f46e5" strokeWidth={2} dot={{ r: 4, strokeWidth: 2, fill: "#fff" }} activeDot={{ r: 6 }} isAnimationActive={false} connectNulls />}
            {hasV1 && <Line type="monotone" dataKey="v1" name="Legacy v1 score" stroke="#94a3b8" strokeDasharray="4 3" strokeWidth={2} dot={{ r: 3, strokeWidth: 2, fill: "#fff" }} isAnimationActive={false} connectNulls />}
          </LineChart>
        </ResponsiveContainer>
      </Card>

      <Card title="Compare two audits" padded={false}
        actions={<div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
          <Select value={base_ ?? ""} onChange={(e) => setBaseline(Number(e.target.value))} className="!w-auto" aria-label="Earlier audit">{points.map(option)}</Select>
          <span>→</span>
          <Select value={cur ?? ""} onChange={(e) => setLatest(Number(e.target.value))} className="!w-auto" aria-label="Later audit">{points.map(option)}</Select>
        </div>}>
        {!ready ? <p className="p-4 text-sm text-slate-500">Choose two different audits.</p>
          : diff.isLoading || rules.isLoading ? <Spinner /> : diff.error || rules.error ? <div className="p-4"><ErrorBox error={diff.error || rules.error} /></div>
            : !diff.data.available ? <p className="p-4 text-sm text-slate-500">{diff.data.reason}</p> : (
              <div className="space-y-3 p-4">
                <ScopeChangeNotice change={scopeDiff}>
                  {scopeDiff?.pages_removed_outside_latest_scope != null && (
                    <p className="mt-1">{fmtInt(scopeDiff.pages_removed_outside_latest_scope)} page(s) from the earlier audit are outside the later scope
                      ({fmtInt(scopeDiff.issues_on_pages_outside_latest_scope ?? 0)} issue(s) on them); they are listed as “gone with the page”, never as resolved.
                      New issues: {fmtInt(diff.data.issues.new.on_existing_pages ?? 0)} on pages in both audits, {fmtInt(diff.data.issues.new.on_newly_crawled_pages ?? 0)} on newly crawled pages.</p>
                  )}
                </ScopeChangeNotice>
                <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
                  <Tile label="Score" value={sc?.scope_changed ? <span className="text-sm text-amber-700 dark:text-amber-400">Scope corrected</span> : sc?.formula_changed ? <span className="text-sm text-amber-700 dark:text-amber-400">Formula changed</span> : <Delta value={sc ? sc.change : null} />}
                    hint={sc?.scope_changed ? `${scoreStr(diff.data.baseline)} → ${scoreStr(diff.data.latest)}: different crawl scope, not comparable`
                      : sc?.formula_changed ? `${diff.data.baseline.health?.label ?? "v1"} ${scoreStr(diff.data.baseline)} → ${diff.data.latest.health?.label ?? ""} ${scoreStr(diff.data.latest)}: not comparable`
                      : `${scoreStr(diff.data.baseline)} → ${scoreStr(diff.data.latest)}`} />
                  <Tile label="Issues resolved" value={fmtInt(diff.data.issues.fixed.count)} hint="Gone, page still exists" />
                  <Tile label="New issues" value={fmtInt(diff.data.issues.new.count)} />
                  <Tile label="Remaining" value={fmtInt(diff.data.issues.unchanged.count)} />
                  <Tile label="Gone with the page" value={fmtInt(diff.data.issues.page_removed.count)} hint="URL no longer crawled" />
                </div>
                <div>
                  <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">Issues by area (findings before → after){scopeDiff?.changed ? " · different scope: not colour-coded as better or worse" : ""}</h3>
                  <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                    {byArea.map((a) => (
                      <div key={a.id} className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 text-sm dark:border-slate-800">
                        <span className="text-slate-500">{AREA_ICON[a.id]}</span><span className="min-w-0 flex-1 truncate">{a.label}</span>
                        <span className="tabular-nums text-slate-500">{fmtInt(a.before)} → {fmtInt(a.after)}</span>
                        <span className={`w-10 text-right tabular-nums font-medium ${scopeDiff?.changed ? "text-slate-500" : a.change < 0 ? "text-emerald-700 dark:text-emerald-400" : a.change > 0 ? "text-red-700 dark:text-red-400" : "text-slate-400"}`}>{a.change > 0 ? "+" : ""}{fmtInt(a.change)}</span>
                      </div>
                    ))}
                  </div>
                </div>
                {(["new", "fixed"] as const).map((k) => diff.data.issues[k].count > 0 && (
                  <details key={k} className="rounded-lg border border-slate-200 dark:border-slate-800">
                    <summary className="cursor-pointer px-3 py-2 text-sm font-medium">{k === "new" ? "New issues" : "Resolved issues"} ({fmtInt(diff.data.issues[k].count)})
                      <span className="ml-2 inline-flex gap-2 text-xs font-normal text-slate-500">{SEVERITIES.map((s) => diff.data.issues[k].by_severity[s] ? <span key={s} style={{ color: SEVERITY_COLOR[s] }}>{diff.data.issues[k].by_severity[s]} {s}</span> : null)}</span></summary>
                    <ul className="max-h-72 divide-y divide-slate-100 overflow-y-auto border-t border-slate-100 text-sm dark:divide-slate-800 dark:border-slate-800">
                      {diff.data.issues[k].items.map((it: any, i: number) => (
                        <li key={i} className="flex flex-wrap items-center gap-2 px-3 py-1.5"><SeverityBadge severity={it.severity} /><span className="font-medium">{it.title}</span><Url href={it.url} label={shortUrl(it.url, base)} className="text-xs" /></li>
                      ))}
                    </ul>
                  </details>
                ))}
                <div className="rounded-lg border border-slate-200 dark:border-slate-800">
                  <div className="px-3 py-2 text-sm font-medium">Change per issue type</div>
                  <DataTable columns={ruleCols} rows={changedRules} rowKey={(r) => r.id} dense onRowClick={(r) => navigate(`/audit/issues/${r.id}`)}
                    empty={<EmptyState title="No change in issues" description="Every rule affects the same number of URLs in both audits." />} />
                </div>
              </div>
            )}
      </Card>

      <Card title="All audits" padded={false}>
        <DataTable rows={rows} rowKey={(r) => r.id} dense columns={[
          { key: "date", header: "Audit", render: (r) => <span className="inline-flex items-center gap-1.5">#{r.id} · {fmtDateTime(r.date)}{r.scope_corrected && <ScopeCorrectedBadge reasons={r.scope_correction_reasons} />}</span> },
          { key: "score", header: "Score", align: "right", render: (r) => (
            <span className="inline-flex items-center gap-1.5">
              <Badge tone={r.version === 2 ? "indigo" : "gray"} title={r.version === 2 ? "Site Health v2" : "Legacy v1 snapshot: original inputs not recorded"}>{r.version === 2 ? "v2" : "legacy v1"}</Badge>
              {r.version === 2 && r.status && r.status !== "complete" && <Badge tone="amber">{r.status === "provisional" ? "provisional" : "not available"}</Badge>}
              <span className="font-semibold">{r.score === null ? "Not available" : fmtNum(r.score, 1)}</span>
            </span>) },
          { key: "chg", header: "Change", align: "right", render: (r) => (r.scopeChanged ? <span className="text-xs text-amber-700 dark:text-amber-400">scope corrected</span>
            : r.formulaChanged ? <span className="text-xs text-amber-700 dark:text-amber-400">formula changed</span> : <Delta value={r.change} />) },
          { key: "pages", header: "Pages", align: "right", render: (r) => fmtInt(r.pages) },
          ...SEVERITIES.map((s) => ({ key: s, header: s, align: "right" as const, render: (r: TrendPoint) => fmtInt(r.issues_by_severity?.[s] ?? 0) })),
        ]} />
      </Card>
    </div>
  );
}
