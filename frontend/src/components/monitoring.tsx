/** Change History, SEO Performance Monitoring and analytics data coverage for WordPress publishing.
 *  Change History: every live change with its previous and new value, publication time, verification and rollback.
 *  Monitoring: the day-10 / day-28 / day-90 follow-ups of each verified publish. Early signals, insufficient data and measurable
 *  results are labelled differently, and results are never presented as proof that a change caused them. Nothing here writes to
 *  WordPress; rollback opens the existing operation drawer with its own confirmation. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Play, RefreshCw, Sparkles } from "lucide-react";
import { useState } from "react";
import {
  AiText, Badge, Button, Card, ConfirmDialog, DataTable, Details, EmptyState, ErrorBox, Notice, Pagination, ProgressBar, Select, Spinner, StatStrip,
  Textarea, Url, useToast,
} from "./ui";
import { NA, OpStatus, TYPE_LABEL } from "./wordpress";
import { api } from "../lib/api";
import { useJob } from "../lib/context";
import { fmtDateTime, fmtInt, fmtPct } from "../lib/format";

export const OUTCOME: Record<string, [string, string]> = {
  waiting_for_data: ["gray", "Waiting for data"], insufficient_data: ["amber", "Insufficient data"], not_available: ["gray", "Not available"],
  early_up: ["blue", "Early signal: up"], early_down: ["blue", "Early signal: down"], early_flat: ["blue", "Early signal: no clear change"],
  improved: ["green", "Measurable improvement"], declined: ["red", "Measurable decline"], no_clear_change: ["gray", "No measurable change"],
};
export const CHECKPOINT_STATE: Record<string, [string, string]> = {
  scheduled: ["gray", "Scheduled"], due: ["amber", "Due"], done: ["green", "Done"], stopped: ["gray", "Stopped (rolled back)"],
};
export const LIVE_STATE: Record<string, [string, string]> = {
  as_published: ["green", "Still live as published"], changed_since: ["amber", "Changed in WordPress since"], unreadable: ["gray", "Could not check"],
};

export type Checkpoint = {
  key: string; label: string; day: number; runs_on_day: number; window_days: number; due_at: string; state: string; snapshot_id: number | null;
  ran_at: string | null; outcome: string | null; outcome_label: string | null; live_state: string | null; stopped_reason: string | null;
};
export type HistoryRow = {
  operation_id: number; op_uid: string; kind: string; status: string; error: string | null; wp_page_id: number; page_url: string | null; page_title: string | null;
  recommendation_id: number | null; element: string | null; field: string | null; method: string | null; previous_value: string | null; new_value: string | null;
  published_at: string | null; created_at: string; verified: boolean; public_check: string | null; backup_snapshot_id: number | null;
  rollback: { operation_id: number; op_uid: string; at: string | null } | null; rolls_back_operation_id: number | null; can_rollback: boolean;
  live_state: string | null; live_checked_at: string | null; checkpoints?: Checkpoint[];
};

const tone = (map: Record<string, [string, string]>, k: string | null | undefined, fallback = NA) =>
  k && map[k] ? <Badge tone={map[k][0]}>{map[k][1]}</Badge> : <span className="text-xs text-slate-400">{fallback}</span>;
export const OutcomeBadge = ({ outcome }: { outcome: string | null | undefined }) => tone(OUTCOME, outcome, "Not run yet");
const day = (iso: string | null | undefined) => (iso ? fmtDateTime(iso).split(",")[0] : NA);

function JobLine({ jobId, onDone }: { jobId: number | null; onDone: () => void }) {
  const job = useJob(jobId, onDone);
  if (!jobId || !job || ["completed", "cancelled"].includes(job.status)) return null;
  if (job.status === "failed") return <Notice tone="warn">Follow-up failed: {job.message || "unknown error"}</Notice>;
  return <ProgressBar value={job.progress} label={job.message ?? "Working…"} />;
}

/* ------------------------------------------------------------------ data coverage */
export function DataCoverage({ siteId }: { siteId: number }) {
  const [tags, setTags] = useState(false);
  const q = useQuery({ queryKey: ["analytics-coverage", siteId, tags], queryFn: () => api.get<any>(`/sites/${siteId}/analytics-coverage`, { check_tags: tags || undefined }) });
  const c = q.data;
  return (
    <Card title="Analytics data for this project" description={c?.scope?.rule}
      actions={<Button size="sm" icon={<RefreshCw className="h-4 w-4" />} loading={q.isFetching && tags} onClick={() => (tags ? q.refetch() : setTags(true))}>Check tracking tags</Button>}>
      {q.isLoading && <Spinner />}{q.error && <ErrorBox error={q.error} />}
      {c && (
        <div className="space-y-2 text-sm">
          <dl className="grid gap-x-6 gap-y-2 sm:grid-cols-2">
            <div><dt className="text-xs text-slate-500">Search Console</dt>
              <dd>{!c.search_console.connected ? "Not connected" : c.search_console.revoked ? <Badge tone="red">Connection revoked by Google</Badge> : <Badge tone="green">Connected</Badge>}
                {" "}{c.search_console.property ? <code className="text-xs">{c.search_console.property}</code> : <span className="text-xs text-slate-500">no property chosen</span>}</dd>
              <dd className="text-xs text-slate-500">{Object.keys(c.search_console.datasets).length
                ? Object.entries(c.search_console.datasets).map(([d, v]: [string, any]) => `${d}: ${fmtInt(v.rows)} rows (${v.from} – ${v.to})`).join(" · ") : "No stored Search Console data"}</dd></div>
            <div><dt className="text-xs text-slate-500">GA4</dt>
              <dd>{c.ga4.linked ? <>{c.ga4.property_name ?? "Property"} <code className="text-xs">{c.ga4.property_id}</code></> : "No property linked"}</dd>
              <dd className="text-xs text-slate-500">{c.ga4.linked ? `${fmtInt(c.ga4.rows)} rows${c.ga4.synced[0] ? ` (${c.ga4.synced[0]} – ${c.ga4.synced[1]})` : ""}` : ""}</dd></div>
          </dl>
          <p className="text-xs text-slate-500">Search Console and GA4 figures for this project are filtered to: {c.scope.rule}.</p>
          {c.tags && (
            <div className="text-xs"><span className="font-medium">Tracking tags on public pages: </span>
              {Object.entries(c.tags).map(([u, t]: [string, any]) => <div key={u} className="truncate"><Url href={u} className="text-xs" />: {Array.isArray(t) ? (t.length ? t.join(", ") : "none found") : t}</div>)}</div>)}
          {c.problems.length > 0 && <Notice tone="warn"><ul className="list-disc pl-4">{c.problems.map((p: string) => <li key={p}>{p}</li>)}</ul></Notice>}
        </div>)}
    </Card>
  );
}

/* ------------------------------------------------------------------ change history */
export function ChangeHistory({ siteId, openOp }: { siteId: number; openOp: (id: number) => void }) {
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);
  const q = useQuery({ queryKey: ["wp-history", siteId, status, page], queryFn: () => api.get<{ total: number; items: HistoryRow[] }>(`/sites/${siteId}/wordpress/change-history`, { status: status || undefined, page, per_page: 50 }) });
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <Select aria-label="Change history filter" className="w-56" value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }}>
          <option value="">All changes</option><option value="live">Published & verified</option><option value="failed,conflict,verification_failed">Failed or not saved</option>
        </Select>
        <span className="text-xs text-slate-500">Every change sent to WordPress, with the value before and after. Open a row for the full steps, backup and rollback.</span>
      </div>
      {q.isLoading ? <Spinner /> : q.error ? <ErrorBox error={q.error} /> : (
        <Card padded={false}>
          <DataTable dense rows={q.data!.items} rowKey={(r) => r.operation_id} onRowClick={(r) => openOp(r.operation_id)}
            empty={<EmptyState title="No live changes yet" description="Changes appear here once you publish an approved recommendation." />}
            columns={[
              { key: "w", header: "Published", render: (r) => <span className="text-xs">{r.published_at ? fmtDateTime(r.published_at) : `Started ${fmtDateTime(r.created_at)}`}</span> },
              { key: "p", header: "Page", render: (r) => <div className="max-w-[14rem]"><div className="truncate text-xs font-medium">{r.page_title || NA}</div>{r.page_url && <Url href={r.page_url} className="text-[10px]" />}</div> },
              { key: "c", header: "Change", render: (r) => <div className="text-xs">{r.kind === "rollback" ? <Badge tone="purple">Rollback of #{r.rolls_back_operation_id}</Badge> : TYPE_LABEL[r.element ?? ""] ?? r.element ?? NA}
                {r.recommendation_id && <div className="text-[10px] text-slate-500">Recommendation #{r.recommendation_id}</div>}
                {r.method && <div className="max-w-[12rem] truncate text-[10px] text-slate-500" title={r.method}>{r.method}</div>}</div> },
              { key: "v", header: "Previous → new value", render: (r) => <div className="max-w-sm text-xs"><div className="truncate text-slate-500 line-through decoration-slate-300" title={r.previous_value ?? ""}>{r.previous_value || "(empty)"}</div>
                <div className="truncate" title={r.new_value ?? ""}>{r.new_value || "(empty)"}</div></div> },
              { key: "s", header: "Verification", render: (r) => <div className="space-y-0.5"><OpStatus status={r.status} />
                {r.public_check === "not_visible" && <div className="text-[10px] text-amber-700">Not yet visible on the public page</div>}
                {r.error && <div className="max-w-[12rem] truncate text-[10px] text-slate-500" title={r.error}>{r.error}</div>}</div> },
              { key: "l", header: "Live now", render: (r) => r.kind !== "publish" || !r.verified ? <span className="text-xs text-slate-400">–</span> : r.rollback ? <Badge tone="gray">Rolled back</Badge>
                : <div>{tone(LIVE_STATE, r.live_state, "Not checked yet")}{r.live_checked_at && <div className="text-[10px] text-slate-500">checked {day(r.live_checked_at)}</div>}</div> },
              { key: "r", header: "Rollback", render: (r) => r.rollback ? <span className="text-xs">Rolled back {r.rollback.at ? fmtDateTime(r.rollback.at) : ""}</span>
                : r.can_rollback ? <Button size="sm" onClick={(e) => { e.stopPropagation(); openOp(r.operation_id); }}>Roll back…</Button>
                : <span className="text-xs text-slate-400">{r.backup_snapshot_id ? `Backup #${r.backup_snapshot_id}` : "–"}</span> },
            ]} />
          <div className="p-2"><Pagination page={page} perPage={50} total={q.data!.total} onPage={setPage} /></div>
        </Card>)}
    </div>
  );
}

/* ------------------------------------------------------------------ one follow-up */
const fig = (f: any) => (f ? `${fmtInt(f.impressions)} impr. · ${fmtInt(f.clicks)} clicks · CTR ${f.ctr === null ? NA : fmtPct(f.ctr)} · pos. ${f.position ?? NA}` : NA);
const interval = (a: any) => (a?.ci95 ? ` (${fmtPct(a.relative_change)}; approx. 95% interval ${fmtPct(a.ci95[0])} to ${fmtPct(a.ci95[1])})` : "");

export function FollowupView({ f }: { f: any }) {
  const g = f.gsc ?? {}; const ga = f.ga4 ?? {}; const idx = f.indexing ?? {}; const a = f.audit_comparison;
  return (
    <div className="space-y-3 text-sm">
      <div className="flex flex-wrap items-center gap-2"><OutcomeBadge outcome={f.outcome} /><span className="text-xs text-slate-500">{f.label} · run {fmtDateTime(f.created_at)}</span>
        {f.early_run && <Badge tone="amber">Run before it was due</Badge>}{f.manual && !f.early_run && <Badge>Run manually</Badge>}{f.late && <Badge>Ran late</Badge>}</div>
      <p className="text-xs">{f.outcome_explanation}</p>
      <div><div className="text-xs font-medium">Live value</div><div className="flex flex-wrap items-center gap-2 text-xs">{tone(LIVE_STATE, f.live?.state)}<span className="text-slate-500">{f.live?.detail}</span></div></div>
      <div>
        <div className="text-xs font-medium">Google Search Console</div>
        {g.status === "measured" ? (
          <div className="space-y-0.5 text-xs">
            <div>Page before ({g.before_period?.join(" – ")}): {fig(g.page_before)}</div>
            <div>Page after ({g.after_period?.join(" – ")}): {fig(g.page_after)}</div>
            <div className="text-slate-500">Whole project: {fig(g.site_before)} → {fig(g.site_after)}</div>
            <div>{g.assessment?.reason}{interval(g.assessment)}</div>
            {g.query_before && <div className="text-slate-500">Target keyword: {fig(g.query_before)} → {fig(g.query_after)}</div>}
            {g.confounders?.length > 0 && <ul className="list-disc pl-4 text-slate-500">{g.confounders.map((c: any, i: number) => <li key={i}>{c.detail}</li>)}</ul>}
          </div>) : <p className="text-xs text-slate-500">{OUTCOME[g.status]?.[1] ?? NA}: {g.reason ?? NA}</p>}
      </div>
      <div>
        <div className="text-xs font-medium">GA4 ({ga.metric ?? "organic sessions"})</div>
        {ga.status === "measured" ? (
          <div className="text-xs">Page: {fmtInt(ga.page_before.sessions)} → {fmtInt(ga.page_after.sessions)} · project: {fmtInt(ga.site_before.sessions)} → {fmtInt(ga.site_after.sessions)}
            <div>{ga.assessment?.reason}</div></div>) : <p className="text-xs text-slate-500">{OUTCOME[ga.status]?.[1] ?? NA}: {ga.reason ?? NA}</p>}
      </div>
      <div><div className="text-xs font-medium">Indexing (URL Inspection)</div>
        <p className="text-xs text-slate-500">{idx.coverage_state ? `${idx.coverage_state}${idx.last_crawl_time ? ` · last crawled ${fmtDateTime(idx.last_crawl_time)}` : ""}${idx.google_canonical && idx.google_canonical !== idx.user_canonical ? ` · Google chose canonical ${idx.google_canonical}` : ""}` : idx.reason ?? NA}</p></div>
      <div><div className="text-xs font-medium">Page audit</div>
        <p className="text-xs text-slate-500">{a ? `Score ${a.before_score ?? NA} → ${a.after_score ?? NA}; ${(a.resolved ?? []).length} issue(s) resolved, ${(a.introduced ?? []).length} new.` : f.audit_error ?? NA}</p></div>
      <div><div className="text-xs font-medium">AI report</div>
        {f.report?.available ? <><AiText text={f.report.text} className="text-xs" /><p className="text-[10px] text-slate-400">Written by {f.report.provider} from the figures above only.</p></>
          : <p className="text-xs text-slate-500">{f.report?.reason ?? NA}</p>}</div>
      {f.notes?.length > 0 && <ul className="list-disc pl-4 text-xs text-slate-500">{f.notes.map((n: string) => <li key={n}>{n}</li>)}</ul>}
    </div>
  );
}

function Followups({ opId }: { opId: number }) {
  const q = useQuery({ queryKey: ["wp-followups", opId], queryFn: () => api.get<any>(`/wordpress/operations/${opId}/followups`) });
  if (q.isLoading) return <Spinner />;
  if (q.error) return <ErrorBox error={q.error} />;
  const items = q.data!.followups as any[];
  if (!items.length) return <p className="text-xs text-slate-500">No follow-up has run yet.</p>;
  return <div className="space-y-4">{items.map((f) => <div key={f.id} className="rounded-lg border border-slate-200 p-3 dark:border-slate-800"><FollowupView f={f} /></div>)}</div>;
}

/* ------------------------------------------------------------------ monitoring */
function MonitorCard({ r, siteId, openOp }: { r: HistoryRow; siteId: number; openOp: (id: number) => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [job, setJob] = useState<number | null>(null);
  const [optimise, setOptimise] = useState<string | null>(null);
  const [analyzeJob, setAnalyzeJob] = useState<number | null>(null);
  const run = useMutation({ mutationFn: (key: string) => api.post<{ job_id: number }>(`/wordpress/operations/${r.operation_id}/followups/${key}/run`, { use_ai: true }), onSuccess: (x) => setJob(x.job_id) });
  const analyze = useMutation({ mutationFn: (note: string) => api.post<{ job_id: number }>(`/sites/${siteId}/wordpress/analyze`, { page_ids: [r.wp_page_id], note }),
    onSuccess: (x) => { setOptimise(null); setAnalyzeJob(x.job_id); } });
  const cps = r.checkpoints ?? [];
  const last = [...cps].reverse().find((c) => c.state === "done");
  const next = cps.find((c) => c.state === "due" || c.state === "scheduled");
  const stopped = cps.some((c) => c.state === "stopped");
  const defaultNote = `Follow-up of the ${TYPE_LABEL[r.element ?? ""] ?? r.element ?? "change"} published ${day(r.published_at)}: ${last?.outcome_label ?? "no follow-up result yet"}. Suggest further improvements for this page; keep what is working.`;
  return (
    <Card title={r.page_title || r.page_url || NA}
      description={<span className="text-xs">{TYPE_LABEL[r.element ?? ""] ?? r.element ?? "Change"} · published {r.published_at ? fmtDateTime(r.published_at) : NA}{r.page_url && <> · <Url href={r.page_url} className="text-xs" /></>}</span>}
      actions={<div className="flex flex-wrap items-center gap-2">
        {stopped ? <Badge tone="gray">Rolled back</Badge> : tone(LIVE_STATE, r.live_state, "Live value not checked yet")}
        <Button size="sm" onClick={() => openOp(r.operation_id)}>Change details</Button></div>}>
      <div className="space-y-3">
        <div className="max-w-2xl text-xs"><span className="text-slate-500 line-through decoration-slate-300">{r.previous_value || "(empty)"}</span> → <span>{r.new_value || "(empty)"}</span></div>
        <div className="grid gap-2 sm:grid-cols-3">
          {cps.map((c) => (
            <div key={c.key} className="rounded-lg border border-slate-200 p-2 text-xs dark:border-slate-800">
              <div className="flex items-center justify-between gap-1"><span className="font-medium">{c.label}</span>{tone(CHECKPOINT_STATE, c.state)}</div>
              <div className="mt-1 text-slate-500">{c.state === "done" ? `Ran ${day(c.ran_at)}` : c.state === "stopped" ? c.stopped_reason : `Due ${day(c.due_at)}`} · {c.window_days}-day windows</div>
              {c.state === "done" && <div className="mt-1"><OutcomeBadge outcome={c.outcome} /></div>}
              {c.state !== "stopped" && (
                <Button size="sm" className="mt-2" icon={<Play className="h-3 w-3" />} loading={run.isPending && run.variables === c.key} disabled={!!job}
                  onClick={() => run.mutate(c.key)}>{c.state === "done" ? "Run again" : c.state === "due" ? "Run now" : "Run early"}</Button>)}
            </div>))}
        </div>
        {next && next.state === "scheduled" && <p className="text-xs text-slate-500">Runs automatically on {day(next.due_at)} while the platform is running. Running a checkpoint early labels its result as an early run.</p>}
        <JobLine jobId={job} onDone={() => { setJob(null); qc.invalidateQueries({ queryKey: ["wp-performance", siteId] }); qc.invalidateQueries({ queryKey: ["wp-followups", r.operation_id] }); qc.invalidateQueries({ queryKey: ["wp-history"] }); toast("Follow-up finished"); }} />
        <JobLine jobId={analyzeJob} onDone={() => { setAnalyzeJob(null); qc.invalidateQueries({ queryKey: ["wp-recs"] }); toast("New recommendations are waiting for review on the AI recommendations tab"); }} />
        {run.error && <ErrorBox error={run.error} />}{analyze.error && <ErrorBox error={analyze.error} />}
        <div className="flex flex-wrap gap-2">
          {!stopped && <Button size="sm" icon={<Sparkles className="h-4 w-4" />} disabled={!!analyzeJob} onClick={() => setOptimise(defaultNote)}>Optimise further…</Button>}
        </div>
        {cps.some((c) => c.state === "done") && <Details summary="Follow-up results"><Followups opId={r.operation_id} /></Details>}
      </div>
      <ConfirmDialog open={optimise !== null} title="Ask the AI for further recommendations?" confirmLabel="Analyse page" loading={analyze.isPending}
        message={<div className="space-y-2"><p>The page is audited again and the AI suggests new changes. They wait for your review and approval; nothing is published.</p>
          <Textarea aria-label="Instructions for the AI" rows={3} value={optimise ?? ""} onChange={(e) => setOptimise(e.target.value)} /></div>}
        onConfirm={() => analyze.mutate(optimise ?? "")} onCancel={() => setOptimise(null)} />
    </Card>
  );
}

export function SeoMonitoring({ siteId, openOp }: { siteId: number; openOp: (id: number) => void }) {
  const q = useQuery({ queryKey: ["wp-performance", siteId], queryFn: () => api.get<any>(`/sites/${siteId}/wordpress/performance`) });
  const d = q.data;
  return (
    <div className="space-y-3">
      <DataCoverage siteId={siteId} />
      {q.isLoading && <Spinner />}{q.error && <ErrorBox error={q.error} onRetry={() => q.refetch()} />}
      {d && <>
        <Notice>{d.method}</Notice>
        <StatStrip items={[
          { label: "Changes monitored", value: fmtInt(d.items.filter((r: HistoryRow) => !(r.checkpoints ?? []).some((c) => c.state === "stopped")).length) },
          { label: "Follow-ups due", value: fmtInt(d.counts.due ?? 0), tone: d.counts.due ? "warn" : undefined },
          { label: "Scheduled", value: fmtInt(d.counts.scheduled ?? 0) }, { label: "Completed", value: fmtInt(d.counts.done ?? 0) },
        ]} />
        <p className="text-xs text-slate-500">Checkpoints: {d.checkpoints.map((c: any) => `${c.label} (runs on day ${c.runs_on_day}, ${c.window_days} days before vs after)`).join(" · ")}.</p>
        {d.items.length === 0
          ? <EmptyState title="Nothing to monitor yet" description="Monitoring starts automatically when a published change is verified on WordPress." />
          : d.items.map((r: HistoryRow) => <MonitorCard key={r.operation_id} r={r} siteId={siteId} openOp={openOp} />)}
      </>}
    </div>
  );
}
