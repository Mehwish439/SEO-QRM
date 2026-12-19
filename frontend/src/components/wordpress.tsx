/* WordPress Automation building blocks: recommendation review drawer (side-by-side diff, edit, approve/reject, publish) and the
   operation drawer (publishing steps, retry, rollback, before/after comparison, Search Console performance). Every figure comes
   from the backend; unavailable values are shown as "Not available". */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, CircleDashed, Loader2, RotateCcw, Send, XCircle } from "lucide-react";
import { useState } from "react";
import { BeforeAfter } from "./diff";
import { type Change, EvidenceTable, StatusBadge } from "./optimization";
import { Badge, Button, ConfirmDialog, Drawer, ErrorBox, Notice, SegmentedControl, Spinner, Textarea, Url, useToast } from "./ui";
import { api, errorMessage } from "../lib/api";
import { fmtDateTime, fmtInt, fmtPct, titleCase } from "../lib/format";

export const NA = "Not available";
export const OP_STATUS: Record<string, [string, string]> = {
  queued: ["gray", "Queued"], running: ["blue", "Publishing"], verified: ["green", "Published & verified"], failed: ["red", "Failed"],
  conflict: ["amber", "Conflict: needs review"], verification_failed: ["red", "Not saved by WordPress"],
};
export const PERF_STATUS: Record<string, [string, string]> = {
  improved: ["green", "Improved"], declined: ["red", "Declined"], stable: ["gray", "Remained stable"], insufficient_data: ["gray", "Not enough data yet"],
  waiting: ["blue", "Waiting for Search Console data"],
};
export const TYPE_LABEL: Record<string, string> = {
  title: "SEO title", meta_description: "Meta description", h1: "H1 heading", heading: "Subheading", paragraph: "Paragraph",
  alt_text: "Image alt text", internal_link: "Internal link", canonical: "Canonical URL",
};

/* How a recommendation can reach the website: exactly one of three categories, always with the backend's exact reason. */
export const PUBLISH_STATUS: Record<string, [string, string, string]> = {
  auto: ["green", "Publishable automatically", "After approval it can be published from here; it is backed up first and read back to verify."],
  manual_review: ["amber", "Needs manual review", "It could be written, but a person should make this change in the page editor."],
  unsupported: ["gray", "Not supported", "It cannot be written on this site automatically."],
};
export function publishStatusOf(c: Pick<Change, "publish_status" | "can_publish_automatically">): string {
  return c.publish_status ?? (c.can_publish_automatically ? "auto" : "unsupported");
}
export function PublishStatusBadge({ c }: { c: Pick<Change, "publish_status" | "can_publish_automatically" | "publish_note"> }) {
  const [tone, label] = PUBLISH_STATUS[publishStatusOf(c)] ?? PUBLISH_STATUS.unsupported;
  return <Badge tone={tone} title={c.publish_note}>{label}</Badge>;
}
export function PublishStatusLegend() {
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-500" aria-label="Publishing categories">
      {Object.entries(PUBLISH_STATUS).map(([k, [tone, label, help]]) => <li key={k}><Badge tone={tone}>{label}</Badge> {help}</li>)}
    </ul>);
}

export interface WpChange extends Change {
  version: number; approved_version: number | null; approval_valid: boolean; rejection_reason: string | null; wp_page_id: number | null; page_title?: string | null;
}
export interface Step { name: string; status: string; detail: string; at: string }
export interface Operation {
  id: number; op_uid: string; kind: string; status: string; error: string | null; error_kind: string | null; attempts: number; change_id: number | null;
  steps: Step[]; fields: Record<string, { from: any; to: any; element?: string; public_check?: string }>; created_at: string; finished_at: string | null;
  can_retry: boolean; can_rollback: boolean; element: string | null; page_title: string | null; url: string | null; job_id: number | null; rolled_back?: boolean;
  verification: Record<string, any>;
}
interface Issue { rule_id: string; title: string; severity: string }
export interface Comparison {
  id: number; operation_id: number; before_score: number | null; after_score: number | null; score_delta: number | null; resolved: Issue[]; introduced: Issue[];
  remaining: Issue[]; changes: Record<string, any>; note: string; method: string; updated_at: string; page_title?: string; url?: string; op_uid?: string; element?: string | null;
}

export function OpStatus({ status }: { status: string }) {
  const [tone, label] = OP_STATUS[status] ?? ["gray", titleCase(status)];
  return <Badge tone={tone}>{label}</Badge>;
}

export function Delta({ value }: { value: number | null | undefined }) {
  if (value === null || value === undefined) return <span className="text-slate-400">{NA}</span>;
  const tone = value > 0 ? "text-emerald-700 dark:text-emerald-400" : value < 0 ? "text-red-700 dark:text-red-400" : "text-slate-600";
  return <span className={`font-semibold tabular-nums ${tone}`}>{value > 0 ? "+" : ""}{value} points</span>;
}

const Label = ({ children }: { children: React.ReactNode }) => <div className="mb-1 text-xs font-medium uppercase tracking-wide text-slate-500">{children}</div>;

/* ------------------------------------------------------------------ review */
export function ReviewDrawer({ id, onClose, onPublished }: { id: number; onClose: () => void; onPublished?: (op: Operation, jobId: number | null) => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["opt-change", id], queryFn: () => api.get<WpChange>(`/changes/${id}`) });
  const refresh = (c?: WpChange) => {
    if (c) qc.setQueryData(["opt-change", id], c);
    qc.invalidateQueries({ queryKey: ["wp-recs"] }); qc.invalidateQueries({ queryKey: ["wp-overview"] });
  };
  const [editing, setEditing] = useState<string | null>(null);
  const [rejecting, setRejecting] = useState(false);
  const [reason, setReason] = useState("");
  const [confirmHigh, setConfirmHigh] = useState(false);
  const [confirmPublish, setConfirmPublish] = useState(false);
  const edit = useMutation({ mutationFn: (v: string) => api.patch<WpChange>(`/changes/${id}`, { proposed_value: v }), onSuccess: (c) => { refresh(c); setEditing(null); toast("Suggestion saved as a new version"); } });
  const status = useMutation({ mutationFn: (body: object) => api.post<WpChange>(`/changes/${id}/status`, body),
    onSuccess: (c) => { refresh(c); setRejecting(false); setReason(""); toast(c.status === "approved" ? `Approved version ${c.approved_version}` : `Status: ${titleCase(c.status)}`); } });
  const publish = useMutation({ mutationFn: () => api.post<{ operation: Operation; job_id: number | null; already_existed: boolean }>(`/changes/${id}/publish`),
    onSuccess: (r) => { refresh(); qc.invalidateQueries({ queryKey: ["wp-ops"] }); setConfirmPublish(false); toast(r.already_existed ? "This approval was already sent; showing its operation" : "Publishing started"); onPublished?.(r.operation, r.job_id); } });
  const c = q.data;
  const d = c?.details ?? {};
  return (
    <Drawer open onClose={onClose} title={c ? `${TYPE_LABEL[c.element] ?? c.element_label} · #${c.id}` : "Recommendation"} subtitle={c ? <Url href={c.url} /> : undefined} width="max-w-3xl"
      footer={c && (
        <div className="flex flex-wrap items-center justify-end gap-2">
          {c.status !== "approved" && c.allowed_transitions.includes("rejected") && <Button onClick={() => setRejecting(true)}>Reject…</Button>}
          {c.allowed_transitions.includes("approved") && (
            <Button variant="primary" loading={status.isPending} disabled={c.high_impact && !confirmHigh} onClick={() => status.mutate({ to: "approved", confirm_high_impact: confirmHigh })}>
              Approve version {c.version}</Button>)}
          {c.status === "approved" && <Button onClick={() => status.mutate({ to: "under_review", note: "Approval withdrawn" })}>Withdraw approval</Button>}
          {c.status === "approved" && c.can_publish_automatically && (
            <Button variant="primary" icon={<Send className="h-4 w-4" />} loading={publish.isPending} disabled={!c.approval_valid} onClick={() => setConfirmPublish(true)}>Publish to WordPress…</Button>)}
        </div>)}>
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} />}
      {c && (
        <div className="space-y-4 text-sm">
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge status={c.status} /><Badge>version {c.version}</Badge>
            {c.approved_version && <Badge tone={c.approval_valid ? "purple" : "gray"}>approved v{c.approved_version}</Badge>}
            {d.confidence && <Badge tone={d.confidence === "high" ? "green" : d.confidence === "low" ? "gray" : "blue"}>{d.confidence} confidence</Badge>}
            {c.ai_provider && <Badge>AI: {c.ai_provider}</Badge>}{c.high_impact && <Badge tone="red">high impact</Badge>}
          </div>
          <div>
            <Label>Current vs suggested</Label>
            <BeforeAfter rows={[{ location: d.level ? `H${d.level}` : d.image_src ? "image" : null, current: c.original_value, suggested: editing ?? c.proposed_value }]} />
            {editing !== null ? (
              <div className="mt-2 space-y-2">
                <Textarea aria-label="Edit suggestion" rows={c.element === "paragraph" || c.element === "internal_link" ? 5 : 2} value={editing} onChange={(e) => setEditing(e.target.value)} />
                <div className="flex gap-2"><Button size="sm" variant="primary" loading={edit.isPending} onClick={() => edit.mutate(editing)}>Save as new version</Button><Button size="sm" onClick={() => setEditing(null)}>Cancel</Button></div>
                {edit.error && <ErrorBox error={edit.error} />}
              </div>
            ) : c.editable && <Button size="sm" className="mt-2" onClick={() => setEditing(c.proposed_value)}>Edit suggestion</Button>}
            {c.element === "internal_link" && <p className="mt-1 text-xs text-slate-500">Link “{d.anchor}” → <span className="break-all">{d.target_url}</span></p>}
          </div>
          <div className="grid gap-3 md:grid-cols-3">
            <div><Label>Target keyword</Label>{c.target_query ?? <span className="text-slate-400">{NA}</span>}</div>
            <div><Label>Search intent</Label>{d.search_intent ? titleCase(d.search_intent) : <span className="text-slate-400">{NA}</span>}</div>
            <div><Label>Publishing</Label><PublishStatusBadge c={c} />{c.publish_method && <div className="mt-1 text-xs text-slate-500">Method: {c.publish_method}</div>}</div>
          </div>
          <Notice tone={publishStatusOf(c) === "auto" ? "info" : "warn"}>
            <span className="font-medium">{(PUBLISH_STATUS[publishStatusOf(c)] ?? PUBLISH_STATUS.unsupported)[1]}: </span>{c.publish_note}</Notice>
          <div><Label>Why</Label><p>{c.rationale || NA}</p></div>
          <div className="grid gap-3 md:grid-cols-2">
            <div><Label>Expected benefit</Label><p>{d.expected_benefit || NA}</p></div>
            <div><Label>Potential risks</Label><p>{d.risks || NA}</p></div>
          </div>
          <div><Label>Evidence (measured)</Label>{(d.evidence ?? []).length ? <EvidenceTable evidence={d.evidence} /> : <p className="text-slate-500">No measured evidence beyond the page content.</p>}
            {(d.ai_evidence ?? []).length > 0 && <p className="mt-1 text-xs text-slate-500">The AI also cited: {d.ai_evidence.join(" · ")}</p>}</div>
          {(d.unavailable ?? []).length > 0 && <div><Label>Not available</Label><ul className="list-disc pl-5 text-xs text-slate-500">{d.unavailable.map((u: string) => <li key={u}>{u}</li>)}</ul></div>}
          {c.high_impact && c.allowed_transitions.includes("approved") && (
            <label className="flex items-start gap-2 rounded-lg bg-red-50 p-2 text-xs dark:bg-red-950/30"><input type="checkbox" checked={confirmHigh} onChange={(e) => setConfirmHigh(e.target.checked)} />
              I understand this changes indexing signals (canonical) and approve it explicitly.</label>)}
          {c.rejection_reason && <Notice tone="warn">Rejected: {c.rejection_reason}</Notice>}
          {status.error && <ErrorBox error={status.error} />}{publish.error && <ErrorBox error={publish.error} />}
          <p className="text-xs text-slate-500">Approval applies only to version {c.version}. Any edit or AI revision creates a new version and needs approval again. Nothing is published without approval.</p>
        </div>)}
      {c && <ConfirmDialog open={confirmPublish} danger title="Publish this change to the live website?" confirmLabel="Publish now" loading={publish.isPending}
        message={<div className="space-y-2 text-sm"><p>{TYPE_LABEL[c.element] ?? c.element_label} on <span className="break-all">{c.url}</span>{c.publish_method ? ` (${c.publish_method})` : ""}.</p>
          <BeforeAfter rows={[{ current: c.original_value || null, suggested: c.proposed_value }]} suggestedLabel="New value" />
          <p className="text-xs text-slate-500">A backup is saved first. If the value was edited in WordPress since approval, nothing is overwritten and the publish stops as a conflict. The result is read back from WordPress and can be rolled back.</p></div>}
        onConfirm={() => publish.mutate()} onCancel={() => setConfirmPublish(false)} />}
      <ConfirmDialog open={rejecting} title="Reject recommendation" confirmLabel="Reject" danger loading={status.isPending}
        message={<div className="space-y-2"><p>Give a reason (kept in the history).</p><Textarea aria-label="Rejection reason" rows={3} value={reason} onChange={(e) => setReason(e.target.value)} /></div>}
        onConfirm={() => reason.trim() && status.mutate({ to: "rejected", note: reason })} onCancel={() => setRejecting(false)} />
    </Drawer>
  );
}

/* ------------------------------------------------------------------ operation */
function StepIcon({ status }: { status: string }) {
  if (status === "ok") return <CheckCircle2 className="h-4 w-4 text-emerald-600" />;
  if (status === "failed") return <XCircle className="h-4 w-4 text-red-600" />;
  if (status === "running") return <Loader2 className="h-4 w-4 animate-spin text-blue-600" />;
  return <CircleDashed className="h-4 w-4 text-slate-400" />;
}

const STEP_LABEL: Record<string, string> = { connection: "Connection", validate: "Validate approval", latest: "Read latest page", conflict: "Conflict check", backup: "Backup snapshot",
  apply: "Send to WordPress", verify: "Read back & verify", record: "Record result", measure: "Audit & compare" };

function IssueList({ title, items, tone }: { title: string; items: Issue[]; tone: string }) {
  return (
    <div><Label>{title} ({items.length})</Label>
      {items.length === 0 ? <p className="text-xs text-slate-400">None</p> : <div className="flex flex-wrap gap-1">{items.map((i) => <Badge key={i.rule_id} tone={tone} title={i.severity}>{i.title}</Badge>)}</div>}
    </div>
  );
}

export function ComparisonView({ c }: { c: Comparison }) {
  const ch = c.changes ?? {};
  const meta = Object.entries(ch.metadata ?? {}) as [string, { before: string | null; after: string | null }][];
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-3 gap-2 text-center">
        <div className="rounded-lg border border-slate-200 p-2 dark:border-slate-700"><div className="text-xs text-slate-500">Before</div><div className="text-xl font-semibold tabular-nums">{c.before_score ?? NA}{c.before_score !== null && <span className="text-sm text-slate-400">/100</span>}</div></div>
        <div className="rounded-lg border border-slate-200 p-2 dark:border-slate-700"><div className="text-xs text-slate-500">After</div><div className="text-xl font-semibold tabular-nums">{c.after_score ?? NA}{c.after_score !== null && <span className="text-sm text-slate-400">/100</span>}</div></div>
        <div className="rounded-lg border border-slate-200 p-2 dark:border-slate-700"><div className="text-xs text-slate-500">Difference</div><div className="text-xl"><Delta value={c.score_delta} /></div></div>
      </div>
      <p className="text-xs text-slate-500">{c.note}</p>
      <div className="grid gap-3 md:grid-cols-3">
        <IssueList title="Resolved" items={c.resolved} tone="green" /><IssueList title="Newly introduced" items={c.introduced} tone="red" /><IssueList title="Remaining" items={c.remaining} tone="gray" />
      </div>
      {meta.length > 0 && <div><Label>Metadata changes (public page)</Label><BeforeAfter rows={meta.map(([k, v]) => ({ location: titleCase(k), current: v.before, suggested: v.after }))} suggestedLabel="After" /></div>}
      {(ch.headings?.added?.length || ch.headings?.removed?.length) ? <div><Label>Heading changes</Label>
        <ul className="text-xs">{ch.headings.removed.map((h: any, i: number) => <li key={`r${i}`} className="text-red-700 dark:text-red-400">− H{h.level} {h.text}</li>)}
          {ch.headings.added.map((h: any, i: number) => <li key={`a${i}`} className="text-emerald-700 dark:text-emerald-400">+ H{h.level} {h.text}</li>)}</ul></div> : null}
      {(ch.internal_links?.added?.length || ch.internal_links?.removed?.length) ? <div><Label>Internal link changes</Label>
        <ul className="break-all text-xs">{ch.internal_links.added.map((l: any, i: number) => <li key={i} className="text-emerald-700 dark:text-emerald-400">+ “{l.anchor}” → {l.url}</li>)}
          {ch.internal_links.removed.map((l: any, i: number) => <li key={`r${i}`} className="text-red-700 dark:text-red-400">− “{l.anchor}” → {l.url}</li>)}</ul></div> : null}
      {ch.images?.length > 0 && <div><Label>Image alt text changes</Label><BeforeAfter rows={ch.images.map((i: any) => ({ location: i.src.split("/").pop(), current: i.before, suggested: i.after }))} suggestedLabel="After" /></div>}
      {ch.word_count && <p className="text-xs text-slate-500">Words: {fmtInt(ch.word_count.before)} → {fmtInt(ch.word_count.after)}</p>}
      <details className="text-xs text-slate-500"><summary className="cursor-pointer">How the score is measured</summary><p className="mt-1">{c.method}</p></details>
    </div>
  );
}

function Performance({ opId }: { opId: number }) {
  const [win, setWin] = useState<"7" | "14" | "28" | "90">("28");
  const q = useQuery({ queryKey: ["wp-perf", opId, win], queryFn: () => api.get<any>(`/wordpress/operations/${opId}/performance`, { window: win }) });
  const r = q.data;
  const fig = (f: any) => f ? `${fmtInt(f.clicks)} clicks · ${fmtInt(f.impressions)} impr. · CTR ${f.ctr === null ? NA : fmtPct(f.ctr)} · pos. ${f.position ?? NA}` : NA;
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2"><Label>Google Search performance (separate from the audit)</Label>
        <SegmentedControl label="Window" value={win} onChange={setWin} options={[{ id: "7", label: "7d" }, { id: "14", label: "14d" }, { id: "28", label: "28d" }, { id: "90", label: "90d" }]} /></div>
      {q.isLoading && <Spinner />}{q.error && <ErrorBox error={q.error} />}
      {r && (
        <div className="space-y-1 text-sm">
          <div className="flex flex-wrap items-center gap-2"><Badge tone={PERF_STATUS[r.status]?.[0] ?? "gray"}>{PERF_STATUS[r.status]?.[1] ?? titleCase(r.status)}</Badge><span className="text-xs text-slate-500">{r.reason}</span></div>
          {r.before && <p className="text-xs">Before ({r.before_period.join(" – ")}): {fig(r.before)}<br />After ({r.after_period.join(" – ")}): {fig(r.after)}</p>}
          <p className="text-xs text-slate-500">{r.note}</p>
        </div>)}
    </div>
  );
}

export function OperationDrawer({ id, onClose }: { id: number; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["wp-op", id], queryFn: () => api.get<any>(`/wordpress/operations/${id}`),
    refetchInterval: (query) => (["queued", "running"].includes(query.state.data?.status) || ["queued", "running"].includes(query.state.data?.rollback?.status) ? 1500 : false) });
  const [rollingBack, setRollingBack] = useState(false);
  const after = () => { qc.invalidateQueries({ queryKey: ["wp-op", id] }); qc.invalidateQueries({ queryKey: ["wp-ops"] }); qc.invalidateQueries({ queryKey: ["wp-overview"] }); qc.invalidateQueries({ queryKey: ["wp-comparisons"] }); };
  const retry = useMutation({ mutationFn: () => api.post(`/wordpress/operations/${id}/retry`), onSuccess: () => { after(); toast("Retry started"); } });
  const rollback = useMutation({ mutationFn: (confirm_overwrite: boolean) => api.post(`/wordpress/operations/${id}/rollback`, { confirm_overwrite }),
    onSuccess: () => { after(); setRollingBack(false); toast("Rollback started"); } });
  const recompare = useMutation({ mutationFn: () => api.post(`/wordpress/operations/${id}/recompare`), onSuccess: () => { after(); toast("New after-snapshot taken"); } });
  const o = q.data;
  const conflictRollback = o?.rollback?.status === "conflict";
  return (
    <Drawer open onClose={onClose} title={o ? `${o.kind === "rollback" ? "Rollback" : "Publish"} · ${o.op_uid.slice(0, 8)}` : "Operation"} subtitle={o?.url ? <Url href={o.url} /> : undefined} width="max-w-3xl"
      footer={o && (
        <div className="flex flex-wrap justify-end gap-2">
          {o.can_retry && <Button loading={retry.isPending} onClick={() => retry.mutate()}>Retry</Button>}
          {o.status === "verified" && o.kind === "publish" && <Button loading={recompare.isPending} onClick={() => recompare.mutate()}>Re-check public page</Button>}
          {o.can_rollback && <Button variant="danger" icon={<RotateCcw className="h-4 w-4" />} onClick={() => setRollingBack(true)}>Roll back…</Button>}
        </div>)}>
      {q.isLoading && <Spinner />}{q.error && <ErrorBox error={q.error} />}
      {o && (
        <div className="space-y-4 text-sm">
          <div className="flex flex-wrap items-center gap-2"><OpStatus status={o.status} /><Badge>Operation ID {o.op_uid}</Badge><Badge>attempt {o.attempts}</Badge>
            {o.element && <Badge>{TYPE_LABEL[o.element] ?? o.element}</Badge>}</div>
          {o.error && <Notice tone="warn"><b>{titleCase(o.error_kind ?? "error")}:</b> {o.error}</Notice>}
          <ol className="space-y-1">{(o.steps as Step[]).map((s) => (
            <li key={s.name} className="flex items-start gap-2"><StepIcon status={s.status} /><div><span className="font-medium">{STEP_LABEL[s.name] ?? s.name}</span>
              {s.detail && <span className="text-xs text-slate-500"> · {s.detail}</span>}</div></li>))}</ol>
          {Object.entries(o.fields ?? {}).map(([f, v]: [string, any]) => (
            <div key={f}><Label>Sent to WordPress ({f})</Label><BeforeAfter rows={[{ current: v.from ?? null, suggested: v.to ?? null }]} suggestedLabel="Saved value" />
              {v.public_check === "not_visible" && <p className="mt-1 text-xs text-amber-700">Saved in WordPress, but the public page does not show it yet. Usually a page cache or CDN (re-check later); if it persists, the page may be rendered by a page builder or theme that ignores this field.</p>}</div>))}
          {o.rollback && <div className="flex flex-wrap items-center gap-2"><Label>Rollback</Label><OpStatus status={o.rollback.status} />{o.rollback.error && <span className="text-xs text-slate-500">{o.rollback.error}</span>}</div>}
          {o.comparison && <div><Label>Before and after</Label><ComparisonView c={o.comparison} /></div>}
          {o.kind === "publish" && o.status === "verified" && <Performance opId={o.id} />}
          {o.backup_snapshot && <p className="text-xs text-slate-500">Backup snapshot #{o.backup_snapshot.id} saved {fmtDateTime(o.backup_snapshot.created_at)} (never overwritten).</p>}
          {retry.error && <ErrorBox error={retry.error} />}{rollback.error && <ErrorBox error={rollback.error} />}{recompare.error && <ErrorBox error={recompare.error} />}
        </div>)}
      <ConfirmDialog open={rollingBack} danger title="Roll back this change in WordPress?" confirmLabel={conflictRollback ? "Overwrite and roll back" : "Roll back"} loading={rollback.isPending}
        message={conflictRollback ? "The value was edited again after publishing. Rolling back will overwrite that later edit with the original value from the backup."
          : "The original value from the backup snapshot is written back to WordPress and read back to verify it."}
        onConfirm={() => rollback.mutate(conflictRollback)} onCancel={() => setRollingBack(false)} />
    </Drawer>
  );
}

export const describeError = errorMessage;
