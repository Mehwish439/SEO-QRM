import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { Badge, BadgeList, Button, Details, Drawer, ErrorBox, Field, Input, Modal, Notice, PriorityIndicator, Select, Spinner, Textarea, Url } from "./ui";

export interface Opportunity {
  id: string; kind: string; category: string; category_label: string; title: string; problem: string; urls: string[]; keywords: string[];
  evidence: { text: string; source: string }[]; score: number; priority: string; score_detail: { factor: string; points: number; max: number; why: string }[];
  why_priority: string; effort: string; confidence: string; dependencies: string[]; success_measure: string | null; suggested_steps: string[];
}

/** QRM's transparent priority score: every factor with its points and the reason. */
export function ScoreDetail({ components, why }: { components: Opportunity["score_detail"]; why?: string }) {
  return (
    <div className="text-xs">
      {why && <p className="mb-1.5 text-fg-muted">{why}</p>}
      <ul className="grid gap-x-4 gap-y-0.5 sm:grid-cols-2" data-testid="score-detail">
        {components.map((c) => (
          <li key={c.factor} className="flex min-w-0 items-baseline justify-between gap-2 border-b border-line/60 py-0.5">
            <span className="min-w-0 break-words text-fg-muted">{c.factor}: <span className="text-fg-subtle">{c.why}</span></span>
            <span className="shrink-0 tabular-nums text-fg">{c.max ? `${c.points}/${c.max}` : "-"}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function EvidenceList({ items }: { items: { text: string; source: string; ref?: string; opportunity?: string }[] }) {
  if (!items.length) return <p className="text-xs text-fg-muted">No evidence.</p>;
  return (
    <ul className="space-y-1 text-xs" data-testid="evidence">
      {items.map((e, i) => (
        <li key={`${e.ref ?? i}-${e.text}`} className="min-w-0 break-words rounded-md border border-line bg-surface-2/60 px-2.5 py-1.5">
          <span className="text-fg">{e.text}</span>
          <span className="mt-0.5 block text-[11px] text-fg-subtle">{e.ref ? `${e.ref} · ` : ""}{e.source}{e.opportunity ? ` · ${e.opportunity}` : ""}</span>
        </li>
      ))}
    </ul>
  );
}

export interface Strategy {
  id: number; site_id: number; title: string; category: string; category_label: string; objective: string; problem: string;
  evidence: { ref: string; text: string; source: string; opportunity_id: string; opportunity: string }[];
  urls: string[]; keywords: string[]; actions: string[]; dependencies: string[]; success_criteria: string[]; impact_direction: string;
  details?: { source_domains?: string[]; source_urls?: string[]; target_page?: string | null; anchor_text?: string | null; business_relevance?: string;
    confidence?: string; effort?: string; assessment?: string } | null;
  difficulty: string; priority: string; priority_score: number;
  priority_detail: { score?: number; components?: { factor: string; points: number; max: number; why: string }[]; why?: string; from_opportunity?: string;
    basis?: string; override?: { priority: string; reason: string; at: string } };
  ai_priority: string | null; ai_priority_reason: string | null; status: string; status_label: string; outcome: string | null; notes: string;
  edited: boolean; origin: string; ai_provider: string | null; ai_model: string | null; allowed_transitions: string[]; editable: boolean;
  created_at: string; started_at: string | null; completed_at: string | null;
  history?: { id: number; kind: string; from_status: string | null; to_status: string | null; changes: Record<string, any>; note: string; created_at: string }[];
}

export const STATUS_TONE: Record<string, string> = { new: "blue", under_review: "violet", approved: "cyan", in_progress: "amber", completed: "green",
  rejected: "gray", needs_reassessment: "amber" };
export const STATUS_LABEL: Record<string, string> = { new: "New", under_review: "Under review", approved: "Approved", in_progress: "In progress", completed: "Completed",
  rejected: "Rejected", needs_reassessment: "Needs reassessment" };
const ACTION: Record<string, string> = { under_review: "Send to review", approved: "Approve", in_progress: "Start implementation", completed: "Mark completed",
  rejected: "Reject", needs_reassessment: "Needs reassessment", new: "Back to new" };
const NA = "Not available";
const lines = (s: string) => s.split("\n").map((x) => x.trim()).filter(Boolean);
const fmt = (v: number | null | undefined, kind = "n") => (v === null || v === undefined ? NA : kind === "ctr" ? `${(v * 100).toFixed(2)}%` : v.toLocaleString());

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return <section className="space-y-1"><h3 className="text-[11px] font-semibold uppercase tracking-wide text-fg-subtle">{title}</h3>{children}</section>;
}

function List({ items, ordered }: { items: string[]; ordered?: boolean }) {
  if (!items.length) return <p className="text-xs text-fg-muted">None.</p>;
  const cls = `space-y-0.5 pl-4 text-[13px] text-fg ${ordered ? "list-decimal" : "list-disc"}`;
  const body = items.map((x, i) => <li key={`${i}-${x}`} className="break-words">{x}</li>);
  return ordered ? <ol className={cls}>{body}</ol> : <ul className={cls}>{body}</ul>;
}

function Measurement({ id }: { id: number }) {
  const q = useQuery<any>({ queryKey: ["strategy-measure", id], queryFn: () => api.get(`/strategies/${id}/measurement`) });
  if (q.isLoading) return <Spinner label="Measuring…" />;
  if (q.error) return <ErrorBox error={q.error} />;
  const m = q.data;
  const rows: [string, string, any][] = m.totals ? [["Clicks", "n", m.totals.clicks], ["Impressions", "n", m.totals.impressions], ["CTR", "ctr", m.totals.ctr],
    ["Average position", "n", m.totals.position]] : [];
  return (
    <div className="space-y-2 text-xs" data-testid="measurement">
      {m.message && <p className="text-fg-muted">{m.message}</p>}
      {m.before_period && <p className="text-fg-subtle">Before {m.before_period.start} to {m.before_period.end} · after {m.after_period.start} to {m.after_period.end} · affected pages only</p>}
      {rows.length > 0 && <div className="overflow-x-auto"><table className="w-full min-w-[20rem] text-left">
        <thead className="text-fg-subtle"><tr><th className="py-1 font-medium">Metric</th><th className="font-medium">Before</th><th className="font-medium">After</th><th className="font-medium">Change</th></tr></thead>
        <tbody className="tabular-nums">{rows.map(([label, kind, d]) => (
          <tr key={label} className="border-t border-line"><td className="py-1 text-fg-muted">{label}</td><td>{fmt(d.before, kind)}</td><td>{fmt(d.after, kind)}</td>
            <td>{d.change === null ? NA : `${d.change > 0 ? "+" : ""}${kind === "ctr" ? `${(d.change * 100).toFixed(2)} pp` : d.change.toLocaleString()}${d.change_pct !== null && kind !== "ctr" ? ` (${d.change_pct > 0 ? "+" : ""}${d.change_pct}%)` : ""}`}</td></tr>))}
        </tbody></table></div>}
      {m.position_note && rows.length > 0 && <p className="text-fg-subtle">{m.position_note}</p>}
      {m.keywords_visibility && <p className="text-fg-muted">Keywords ({m.keywords?.length}): impressions {fmt(m.keywords_visibility.impressions.before)} → {fmt(m.keywords_visibility.impressions.after)},
        keywords seen {fmt(m.keywords_visibility.keywords_with_impressions.before)} → {fmt(m.keywords_visibility.keywords_with_impressions.after)}</p>}
      {m.health && <p className="text-fg-muted">Site Health: {fmt(m.health.before?.score)} → {fmt(m.health.after?.score)}{m.health.note ? ` (${m.health.note})` : ""}</p>}
      {m.note && <p className="text-[11px] text-fg-subtle">{m.note}</p>}
    </div>
  );
}

function EditForm({ s, onSave, saving, onCancel }: { s: Strategy; onSave: (body: object) => void; saving: boolean; onCancel: () => void }) {
  const [v, setV] = useState({ title: s.title, objective: s.objective, problem: s.problem, actions: s.actions.join("\n"), success_criteria: s.success_criteria.join("\n"),
    dependencies: s.dependencies.join("\n"), difficulty: s.difficulty, priority: s.priority, priority_reason: "", note: "" });
  const set = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  return (
    <form className="space-y-2.5" onSubmit={(e) => { e.preventDefault(); onSave({ title: v.title, objective: v.objective, problem: v.problem, actions: lines(v.actions),
      success_criteria: lines(v.success_criteria), dependencies: lines(v.dependencies), difficulty: v.difficulty, note: v.note || undefined,
      ...(v.priority !== s.priority ? { priority: v.priority, priority_reason: v.priority_reason } : {}) }); }}>
      <Field label="Title"><Input value={v.title} onChange={set("title")} maxLength={200} /></Field>
      <Field label="Objective"><Textarea rows={2} value={v.objective} onChange={set("objective")} /></Field>
      <Field label="Problem"><Textarea rows={3} value={v.problem} onChange={set("problem")} /></Field>
      <Field label="Actions" hint="One per line"><Textarea rows={4} value={v.actions} onChange={set("actions")} /></Field>
      <Field label="Success criteria" hint="One per line"><Textarea rows={2} value={v.success_criteria} onChange={set("success_criteria")} /></Field>
      <Field label="Dependencies" hint="One per line"><Textarea rows={2} value={v.dependencies} onChange={set("dependencies")} /></Field>
      <div className="grid gap-2.5 sm:grid-cols-2">
        <Field label="Difficulty"><Select value={v.difficulty} onChange={set("difficulty")}><option value="low">Low</option><option value="medium">Medium</option><option value="high">High</option></Select></Field>
        <Field label="Priority"><Select value={v.priority} onChange={set("priority")}><option value="high">High</option><option value="medium">Medium</option><option value="low">Low</option></Select></Field>
      </div>
      {v.priority !== s.priority && <Field label="Why change the priority?" hint="QRM's score is kept next to your reason"><Input value={v.priority_reason} onChange={set("priority_reason")} required /></Field>}
      <Field label="Note for the history (optional)"><Input value={v.note} onChange={set("note")} /></Field>
      <div className="flex gap-2"><Button type="submit" variant="primary" loading={saving}>Save changes</Button><Button type="button" onClick={onCancel}>Cancel</Button></div>
    </form>
  );
}

function History({ items }: { items: NonNullable<Strategy["history"]> }) {
  return (
    <ol className="space-y-1.5 border-l border-line pl-3 text-xs" data-testid="history">
      {items.map((e) => (
        <li key={e.id} className="min-w-0 break-words">
          <span className="text-fg-subtle">{e.created_at.replace("T", " ")}</span>{" "}
          <span className="text-fg">{e.kind === "created" ? `Created by ${e.changes.provider ?? "AI"}${e.changes.model ? ` (${e.changes.model})` : ""}`
            : e.kind === "status" ? `${STATUS_LABEL[e.from_status ?? ""] ?? e.from_status} → ${STATUS_LABEL[e.to_status ?? ""] ?? e.to_status}${e.changes.baseline_recorded ? " (baseline recorded)" : ""}`
            : e.kind === "edit" ? `Edited ${Object.keys(e.changes).join(", ")}` : e.kind === "outcome" ? `Outcome: ${String(e.changes.outcome?.after ?? "").replace("_", " ")}` : "Note"}</span>
          {e.note && <span className="block text-fg-muted">{e.note}</span>}
        </li>
      ))}
    </ol>
  );
}

/** One strategy: evidence, pages, actions, priority reasoning, workflow, notes, measurement and history. Nothing here changes the website. */
export function StrategyDrawer({ id, onClose, onChanged }: { id: number | null; onClose: () => void; onChanged: () => void }) {
  const qc = useQueryClient();
  const q = useQuery<Strategy>({ queryKey: ["strategy", id], enabled: id !== null, queryFn: () => api.get(`/strategies/${id}`) });
  const [editing, setEditing] = useState(false);
  const [note, setNote] = useState("");
  const [pending, setPending] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  useEffect(() => { setEditing(false); setNote(""); setPending(null); }, [id]);
  const done = (s: Strategy) => { qc.setQueryData(["strategy", id], s); qc.invalidateQueries({ queryKey: ["strategy-measure", id] }); onChanged(); };
  const move = useMutation({ mutationFn: (b: { to: string; note?: string }) => api.post<Strategy>(`/strategies/${id}/status`, b), onSuccess: (s) => { done(s); setPending(null); setReason(""); } });
  const save = useMutation({ mutationFn: (b: object) => api.patch<Strategy>(`/strategies/${id}`, b), onSuccess: (s) => { done(s); setEditing(false); } });
  const addNote = useMutation({ mutationFn: () => api.post<Strategy>(`/strategies/${id}/notes`, { note }), onSuccess: (s) => { done(s); setNote(""); } });
  const outcome = useMutation({ mutationFn: (o: string) => api.post<Strategy>(`/strategies/${id}/outcome`, { outcome: o }), onSuccess: done });
  const s = q.data;
  const pd = s?.priority_detail ?? {};
  const err = move.error || save.error || addNote.error || outcome.error;
  return (
    <Drawer open={id !== null} onClose={onClose} title={s?.title ?? "Strategy"} width="max-w-3xl"
      subtitle={s && <span className="flex flex-wrap items-center gap-1.5"><Badge tone={STATUS_TONE[s.status] ?? "gray"}>{s.status_label}</Badge>
        <span>{s.category_label}</span><span>·</span><span>{s.origin}{s.ai_provider ? ` by ${s.ai_provider}${s.ai_model ? ` (${s.ai_model})` : ""}` : ""}</span></span>}
      footer={s && !editing ? <>
        {s.editable && <Button onClick={() => setEditing(true)}>Edit</Button>}
        {s.allowed_transitions.map((t) => <Button key={t} variant={t === "approved" || t === "in_progress" || t === "completed" ? "primary" : t === "rejected" ? "danger" : "secondary"}
          loading={move.isPending && move.variables?.to === t} onClick={() => (t === "rejected" ? setPending(t) : move.mutate({ to: t }))}>{ACTION[t] ?? t}</Button>)}
      </> : undefined}>
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} />}
      {s && (editing ? <EditForm s={s} saving={save.isPending} onCancel={() => setEditing(false)} onSave={(b) => save.mutate(b)} /> : (
        <div className="space-y-4" data-testid="strategy-detail">
          {err && <ErrorBox error={err} />}
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
            <PriorityIndicator priority={s.priority} />
            <span className="text-fg-muted">QRM score {s.priority_score}/100</span>
            {s.ai_priority && <span className="text-fg-muted">AI suggested: {s.ai_priority}</span>}
            <span className="text-fg-muted">Difficulty: {s.difficulty}</span>
          </div>
          <Notice tone="info">A plan for you to review. Nothing is published, applied or changed on the website from here.</Notice>
          <Section title="Objective"><p className="break-words text-[13px] text-fg">{s.objective}</p></Section>
          <Section title="Problem"><p className="break-words text-[13px] text-fg">{s.problem}</p></Section>
          {s.details && <Section title="Link building (AI assessed)">
            <div className="space-y-1.5 text-xs" data-testid="link-details">
              {!!s.details.source_domains?.length && <p className="break-words"><span className="text-fg-muted">Source websites: </span>{s.details.source_domains.join(", ")}</p>}
              <p className="break-all"><span className="text-fg-muted">Target page: </span>{s.details.target_page ? <Url href={s.details.target_page} /> : "Not chosen yet"}</p>
              {s.details.anchor_text && <p className="break-words"><span className="text-fg-muted">Suggested anchor: </span>{s.details.anchor_text}</p>}
              {s.details.business_relevance && <p className="break-words"><span className="text-fg-muted">Business relevance: </span>{s.details.business_relevance}</p>}
              <p className="text-fg-muted">AI confidence: {s.details.confidence ?? "Not available"} · Effort: {s.details.effort ?? "Not available"}</p>
              <p className="text-[11px] text-fg-subtle">The AI's reading of discovered evidence, not a verified fact. No link exists until QRM finds it on the page.</p>
            </div>
          </Section>}
          <Section title="Recommended actions"><List items={s.actions} ordered /></Section>
          <Section title={`Affected pages (${s.urls.length})`}>
            {s.urls.length ? <ul className="space-y-0.5 text-xs">{s.urls.map((u) => <li key={u} className="flex min-w-0 flex-wrap items-center gap-x-2 break-all"><Url href={u} />
              <Link className="text-tint-700 underline dark:text-tint-300" to={`/page-report?url=${encodeURIComponent(u)}`}>Page report</Link></li>)}</ul>
              : <p className="text-xs text-fg-muted">Site-wide: no single page.</p>}
          </Section>
          {s.keywords.length > 0 && <Section title="Keywords"><BadgeList items={s.keywords} max={12} /></Section>}
          <div className="grid gap-4 sm:grid-cols-2">
            <Section title="Expected direction of impact"><p className="break-words text-[13px] text-fg">{s.impact_direction}</p>
              <p className="text-[11px] text-fg-subtle">A direction, not a forecast: no ranking, traffic or revenue figure is promised.</p></Section>
            <Section title="Dependencies"><List items={s.dependencies} /></Section>
          </div>
          <Section title="How success is measured"><List items={s.success_criteria} /></Section>
          <Section title={`Evidence (${s.evidence.length})`}><EvidenceList items={s.evidence} /></Section>
          <Section title="Why this priority">
            {pd.components ? <ScoreDetail components={pd.components} why={pd.why} /> : <p className="text-xs text-fg-muted">{NA}</p>}
            {pd.basis && <p className="text-[11px] text-fg-subtle">{pd.basis}{pd.from_opportunity ? ` (${pd.from_opportunity})` : ""}</p>}
            {pd.override && <p className="text-xs text-amber-700 dark:text-amber-300">Changed to {pd.override.priority} by a person: {pd.override.reason}</p>}
            {s.ai_priority_reason && <p className="text-xs text-fg-muted">AI's view ({s.ai_priority}): {s.ai_priority_reason}</p>}
          </Section>
          {s.started_at && <Section title="Measurement"><Measurement id={s.id} /></Section>}
          {(s.status === "completed" || s.status === "needs_reassessment") && <Section title="Outcome">
            <p className="text-xs text-fg-muted">Your judgement, recorded in the history{s.outcome ? `: currently ${s.outcome.replace("_", " ")}` : ""}.</p>
            <div className="flex flex-wrap gap-2">{[["successful", "Successful"], ["unsuccessful", "Unsuccessful"], ["needs_reassessment", "Needs reassessment"]].map(([k, l]) =>
              <Button key={k} size="sm" variant={s.outcome === k ? "primary" : "secondary"} loading={outcome.isPending && outcome.variables === k} onClick={() => outcome.mutate(k)}>{l}</Button>)}</div>
          </Section>}
          <Section title="Implementation notes">
            {s.notes && <pre className="whitespace-pre-wrap break-words font-sans text-xs text-fg">{s.notes}</pre>}
            <div className="flex flex-col gap-2 sm:flex-row"><Input aria-label="Add a note" placeholder="What was done, by whom, where" value={note} onChange={(e) => setNote(e.target.value)} />
              <Button disabled={!note.trim()} loading={addNote.isPending} onClick={() => addNote.mutate()}>Add note</Button></div>
          </Section>
          {s.history && <Details summary={<span className="text-xs font-medium text-fg">History ({s.history.length})</span>} defaultOpen><History items={s.history} /></Details>}
        </div>))}
      <Modal open={pending === "rejected"} onClose={() => setPending(null)} title="Reject this strategy"
        footer={<><Button onClick={() => setPending(null)}>Cancel</Button><Button variant="danger" disabled={!reason.trim()} loading={move.isPending}
          onClick={() => move.mutate({ to: "rejected", note: reason })}>Reject</Button></>}>
        <Field label="Reason" hint="Kept in the history; the strategy can be reopened later"><Textarea rows={3} value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
      </Modal>
    </Drawer>
  );
}
