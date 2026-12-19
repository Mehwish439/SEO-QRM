import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertOctagon, Bot, Check, Eye, FileSearch, Flame, ListChecks, ShieldCheck, Upload, Wand2, X } from "lucide-react";
import { Link } from "react-router-dom";
import { Fragment, useState } from "react";
import {
  AiText, Badge, Button, Card, Checkbox, Details, Drawer, EmptyState, ErrorBox, ExportMenu, Field, FilterBar, Input, MetricCard, Notice, PageHeader, Pagination, PRIORITY_STYLE,
  PriorityIndicator, SearchInput, Select, SeverityBadge, SkeletonCards, SkeletonRows, Tabs, Textarea, Url,
} from "../components/ui";
import { StructuredRec } from "../components/keywordResearch";
import { BeforeAfter } from "../components/diff";
import { AiQualityNote, ClassBadge, ConfidenceBadge, EvidenceSources, PageRole, QualityPanel, Reasoning, type Analysis } from "../components/recIntelligence";
import { ChangeModal, StatusBadge as ChangeStatusBadge, type Change } from "../components/optimization";
import { api } from "../lib/api";
import { useSite } from "../lib/context";
import { fmtInt, titleCase } from "../lib/format";

interface ActionChange { id: number; status: string; source: string; ai_provider: string | null; element: string; original_value: string | null; proposed_value: string; high_impact: boolean; applied_at: string | null }
interface Action {
  element: string | null; location: string; current: string | null; suggested: string | null; pairs: { location: string; current: string; suggested: string | null }[];
  note: string; drafting: "ai" | "rule" | "page_report" | null; page_report_url?: string; finding_type: "confirmed" | "potential" | "applied"; expected_benefit: string; change: ActionChange | null;
  can_publish_automatically: boolean; publish_note: string; analysis?: Analysis;
}
interface Rec {
  id: number; url: string; title: string; severity: string; category: string; priority: number; impact: string; difficulty: string; status: string; rule_id: string; source: string;
  problem: string; why: string; fix: string; ai_suggestion: string | null; ai_provider: string | null; notes: string; detected_fixed: boolean; verification: string;
  action?: Action; status_label?: string; assigned_page?: string | null; edited_fields?: string[]; before_edit?: Record<string, unknown>;
  competitor_intel?: Record<string, any> | null;
}
const STATUS_TONE: Record<string, string> = { pending: "gray", planned: "indigo", in_progress: "blue", applied: "amber", verified: "green", rejected: "red" };
const STATUSES = ["pending", "planned", "in_progress", "applied", "verified", "rejected"];
/** The workflow names: New, Planned, In Progress, Completed (verified once a later crawl confirms it), Dismissed. */
export const STATUS_LABEL: Record<string, string> = { pending: "New", planned: "Planned", in_progress: "In Progress", applied: "Completed", verified: "Completed (verified)",
  rejected: "Dismissed" };
const statusLabel = (s: string) => STATUS_LABEL[s] ?? titleCase(s);

/** The user's own edits (kept on later runs) with the previous values, so the change stays reviewable. */
function EditRec({ rec, onSave, busy }: { rec: Rec; onSave: (body: object) => void; busy: boolean }) {
  const [f, setF] = useState({ title: rec.title, fix: rec.fix, priority: rec.priority, severity: rec.severity, assigned_page: rec.assigned_page ?? "" });
  const changed = f.title !== rec.title || f.fix !== rec.fix || f.priority !== rec.priority || f.severity !== rec.severity || f.assigned_page !== (rec.assigned_page ?? "");
  return (
    <div className="space-y-2">
      <div className="grid gap-2 sm:grid-cols-2">
        <Field label="Title"><Input aria-label="Edit title" value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} /></Field>
        <Field label="Assigned page" hint="The page of your website this work applies to"><Input aria-label="Assigned page" placeholder="https://…" value={f.assigned_page} onChange={(e) => setF({ ...f, assigned_page: e.target.value })} /></Field>
        <Field label="Priority (0-100)"><Input aria-label="Edit priority" type="number" min={0} max={100} value={f.priority} onChange={(e) => setF({ ...f, priority: Number(e.target.value) })} /></Field>
        <Field label="Severity"><Select aria-label="Edit severity" value={f.severity} onChange={(e) => setF({ ...f, severity: e.target.value })}>
          {["critical", "high", "medium", "low"].map((x) => <option key={x} value={x}>{titleCase(x)}</option>)}</Select></Field>
      </div>
      <Field label="Recommended change"><Textarea aria-label="Edit recommended change" rows={3} value={f.fix} onChange={(e) => setF({ ...f, fix: e.target.value })} /></Field>
      <Button size="sm" variant="primary" disabled={!changed || busy} loading={busy} onClick={() => onSave({ title: f.title, fix: f.fix, priority: f.priority, severity: f.severity, assigned_page: f.assigned_page })}>Save edits</Button>
      {(rec.edited_fields ?? []).length > 0 && (
        <div className="text-xs text-slate-500">Edited by you: {rec.edited_fields!.join(", ")}. Later runs keep your edits.
          <ul className="list-disc pl-4">{Object.entries(rec.before_edit ?? {}).map(([k, v]) => <li key={k}>{k} was: {String(v)}</li>)}</ul></div>)}
    </div>
  );
}

const INTEL_FIELDS: [string, string][] = [["service", "Service"], ["keyword", "Keyword"], ["location", "Location"], ["your_url", "Your page"], ["competitor", "Competitor"],
  ["competitor_url", "Competitor page"], ["difference", "Observed difference"], ["why", "Why it matters"], ["action", "Action"], ["title_meta", "Title / meta"],
  ["priority", "Priority"], ["confidence", "Confidence"], ["difficulty", "Difficulty"], ["effort", "Effort"], ["measurement", "How to measure"]];
function IntelBlock({ ci }: { ci: Record<string, any> }) {
  return (
    <dl className="grid grid-cols-[9rem_1fr] gap-x-2 gap-y-0.5 text-xs">
      {INTEL_FIELDS.map(([k, label]) => <Fragment key={k}><dt className="text-slate-500">{label}</dt><dd>{ci[k] === null || ci[k] === undefined || ci[k] === "" ? "Not available" : String(ci[k])}</dd></Fragment>)}
      <dt className="text-slate-500">Impact</dt><dd>{ci.impact?.value} ({ci.impact?.note})</dd>
      <dt className="text-slate-500">Content changes</dt><dd><ul className="list-disc pl-4">{(ci.content_changes ?? []).map((c: string) => <li key={c}>{c}</li>)}</ul></dd>
      <dt className="text-slate-500">Evidence</dt><dd><ul className="list-disc pl-4">{(ci.evidence ?? []).map((c: string) => <li key={c}>{c}</li>)}</ul></dd>
      <dt className="text-slate-500">Data</dt><dd>{(ci.data_kinds ?? []).join(", ")}</dd>
    </dl>
  );
}
const VERIFY_TEXT: Record<string, string> = {
  awaiting_recrawl: "Waiting for a new crawl to confirm", confirmed_absent: "Confirmed: a later crawl no longer finds the issue",
  still_present: "A later crawl still finds the issue", not_recrawled: "URL was not covered by the latest crawl", regressed: "The issue came back after verification",
};
type Group = "confirmed" | "potential" | "ai" | "applied";
const GROUPS: { id: Group; label: string }[] = [
  { id: "confirmed", label: "Confirmed issues" }, { id: "potential", label: "Potential issues" }, { id: "ai", label: "AI suggestions" }, { id: "applied", label: "Applied improvements" },
];
const FINDING: Record<string, [string, string, string]> = {
  confirmed: ["Confirmed issue", "red", "Measured by the crawler on this page"],
  potential: ["Potential issue", "amber", "Not proven: the crawler got no clear answer, or the finding is an estimate from data"],
  applied: ["Applied improvement", "green", "Marked as published; a later crawl verifies it"],
};

function Section({ label, children }: { label: string; children: React.ReactNode }) {
  return <div><div className="text-[11px] font-medium uppercase tracking-wide text-slate-500 dark:text-slate-400">{label}</div><div className="mt-0.5 leading-relaxed text-slate-800 dark:text-slate-200">{children}</div></div>;
}

/** Numbered part of the detail panel: issue, why, evidence, change, before/after, benefit, implementation, verification. */
function Step({ n, title, children }: { n: number; title: string; children: React.ReactNode }) {
  return (
    <section className="relative pl-9">
      <span className="absolute left-0 top-0 flex h-6 w-6 items-center justify-center rounded-full bg-brand-50 text-xs font-semibold text-brand-700 ring-1 ring-inset ring-brand-600/15 dark:bg-brand-500/15 dark:text-brand-200">{n}</span>
      <h3 className="mb-1.5 text-sm font-semibold text-ink dark:text-slate-100">{title}</h3>
      {children}
    </section>
  );
}

/** Problem, location, why, recommended change, current vs suggested (diff), expected benefit, and the approval actions. */
function Detail({ rec, onClose }: { rec: Rec; onClose: () => void }) {
  const qc = useQueryClient();
  const [notes, setNotes] = useState(rec.notes);
  const [changeId, setChangeId] = useState<number | null>(null);
  const [dismissing, setDismissing] = useState(false);
  const invalidate = () => { qc.invalidateQueries({ queryKey: ["recs"] }); qc.invalidateQueries({ queryKey: ["opt-changes"] }); };
  const [cur, setCur] = useState<Rec>(rec);
  const patch = useMutation({ mutationFn: (body: object) => api.patch<Rec>(`/recommendations/${rec.id}`, body), onSuccess: (r) => { setCur(r); invalidate(); } });
  const suggest = useMutation({ mutationFn: () => api.post<Rec>(`/recommendations/${rec.id}/ai-suggest`), onSuccess: (r) => { setCur(r); invalidate(); } });
  const draft = useMutation({ mutationFn: () => api.post<{ change: Change; recommendation: Rec }>(`/recommendations/${rec.id}/draft-change`, {}),
    onSuccess: (r) => { setCur(r.recommendation); invalidate(); } });
  const approve = useMutation({ mutationFn: (id: number) => api.post<Change>(`/changes/${id}/status`, { to: "approved", note: "Approved from Recommendations" }),
    onSuccess: () => reload() });
  // an empty PATCH changes nothing and returns the recommendation with its current action and change state
  const reload = () => api.patch<Rec>(`/recommendations/${rec.id}`, {}).then((r) => { setCur(r); invalidate(); }).catch(() => invalidate());
  const a = cur.action;
  const ch = a?.change ?? null;
  const rows = a?.pairs?.length ? a.pairs : [{ location: null, current: ch?.original_value ?? a?.current ?? null, suggested: ch?.proposed_value ?? a?.suggested ?? null }];
  const suggestedLabel = ch ? <span className="inline-flex items-center gap-1">Suggested <Badge tone={ch.source === "ai" ? "purple" : "gray"}>{ch.source === "ai" ? "AI-written, review it" : ch.source === "rule" ? "from crawl data" : "by you"}</Badge></span>
    : a?.suggested ? <span className="inline-flex items-center gap-1">Suggested <Badge>from crawl data</Badge></span> : "Suggested";
  const open = cur.status !== "rejected" && cur.status !== "verified";
  return (
    <Drawer open onClose={onClose} title={cur.title} width="max-w-3xl"
      subtitle={<span className="flex flex-wrap items-center gap-x-2 gap-y-1"><Url href={cur.url} className="text-xs" /><span>· {titleCase(cur.category ?? "")}</span><span>· source: {titleCase(cur.source ?? "")}</span></span>}>
      <div className="space-y-5 text-sm">
        <div className="flex flex-wrap items-center gap-2"><PriorityIndicator priority={cur.severity} /><SeverityBadge severity={cur.severity} />
          {a?.analysis ? <><ClassBadge a={a.analysis} /><ConfidenceBadge a={a.analysis} /></>
            : a && <Badge tone={FINDING[a.finding_type][1]} title={FINDING[a.finding_type][2]}>{FINDING[a.finding_type][0]}</Badge>}
          <Badge tone={STATUS_TONE[cur.status]}>{statusLabel(cur.status)}</Badge>
          <Badge title="Estimate, not a ranking prediction">impact {cur.impact}</Badge><Badge>difficulty {cur.difficulty}</Badge><Badge>priority {cur.priority}</Badge></div>
        <Step n={1} title="What is the issue?">
          <div className="grid gap-3 sm:grid-cols-2">
            <Section label="Problem">{cur.problem}</Section>
            <Section label="Location"><Url href={cur.url} />{a && <div className="text-xs text-slate-500">{a.location}</div>}</Section>
          </div>
          {a?.analysis && <div className="mt-3"><PageRole a={a.analysis} /></div>}
        </Step>
        <Step n={2} title="Why does it matter?"><Section label="Why it matters">{cur.why}</Section></Step>
        <Step n={3} title="What evidence supports it?">
          <ul className="space-y-1.5 text-[13px] text-slate-700 dark:text-slate-300">
            <li><span className="text-slate-500">Finding: </span>{a ? FINDING[a.finding_type][2] : cur.source === "audit" ? "Detected by the crawler" : `From ${titleCase(cur.source ?? "")} data`}</li>
            <li><span className="text-slate-500">Check: </span><code className="rounded bg-slate-100 px-1 text-xs dark:bg-slate-800">{cur.rule_id ?? "–"}</code> · {titleCase(cur.source ?? "")}</li>
            {(a?.current ?? ch?.original_value) && <li><span className="text-slate-500">Current value: </span><span className="break-words">{(ch?.original_value ?? a?.current ?? "").split("\n")[0]}</span></li>}
            {cur.detected_fixed && <li className="text-accent-700 dark:text-accent-400">The latest crawl no longer finds this issue.</li>}
            <li className="flex flex-wrap items-center gap-1"><span className="text-slate-500">Data sources: </span>
              {dataSources(cur).map((d) => <Badge key={d} tone="indigo">{d}</Badge>)}</li>
          </ul>
          {a?.analysis && <div className="mt-2"><EvidenceSources a={a.analysis} /></div>}
        </Step>
        <Step n={4} title="What exactly should be changed?">{a?.analysis ? <Reasoning a={a.analysis} standardFix={cur.fix} />
          : <Section label="Recommended change">{cur.fix}</Section>}{a?.note && <p className="mt-1 text-xs text-slate-500">{a.note}</p>}</Step>

        {a && <Step n={5} title="Before and after"><div>
          <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs font-medium uppercase text-slate-500">Current and suggested version</div>
            {ch && <span className="flex items-center gap-1 text-xs text-slate-500">Change #{ch.id}: <ChangeStatusBadge status={ch.status} /></span>}</div>
          <BeforeAfter rows={rows} suggestedLabel={suggestedLabel}
            missingSuggestion={a.drafting === "ai" ? "Not drafted yet: use “Draft the replacement”" : a.drafting === "page_report" ? "Open the page report to draft each element from the page's content"
              : "No exact replacement can be derived from the data: follow the recommended change"} />
          {ch && ch.status !== "applied" && !["monitoring", "successful", "not_improved"].includes(ch.status) &&
            <p className="mt-1 text-xs text-amber-700 dark:text-amber-400">Suggested only: nothing has been changed on your website.</p>}
          {ch?.applied_at && <p className="mt-1 text-xs text-emerald-700 dark:text-emerald-400">Marked as published by you; a later crawl verifies it.</p>}
        </div></Step>}
        {a && <Step n={6} title="What benefit can you expect?"><Section label="Expected benefit">{a.expected_benefit}</Section></Step>}
        {a?.analysis && <Details summary={<>Quality check · {a.analysis.confidence} confidence</>}><QualityPanel a={a.analysis} /></Details>}
        <StructuredRec rec={cur} />
        {cur.competitor_intel && <Details summary="Competitor evidence (all fields)"><IntelBlock ci={cur.competitor_intel} /></Details>}
        <Details summary="Edit, set priority or assign a page"><EditRec rec={cur} busy={patch.isPending} onSave={(b) => patch.mutate(b)} /></Details>

        {a && open && <Step n={7} title="Implementation"><div className="rounded-lg border border-slate-200 p-3 dark:border-slate-700">
          <div className="mb-2 text-xs font-medium uppercase text-slate-500">Actions</div>
          <div className="flex flex-wrap gap-2">
            {a.drafting === "page_report" && <Link to={`/page-report?url=${encodeURIComponent(a.page_report_url ?? cur.url)}&rec=${cur.id}`}>
              <Button size="sm" variant="primary" icon={<FileSearch className="h-3.5 w-3.5" />}>Open the page report</Button></Link>}
            {!ch && a.drafting && a.drafting !== "page_report" && <Button size="sm" variant="primary" icon={<Wand2 className="h-3.5 w-3.5" />} loading={draft.isPending} onClick={() => draft.mutate()}>
              {a.drafting === "ai" ? "Draft the replacement (AI)" : "Create this change for approval"}</Button>}
            {ch && <Button size="sm" icon={<Eye className="h-3.5 w-3.5" />} onClick={() => setChangeId(ch.id)}>Preview and edit</Button>}
            {ch && ["suggested", "under_review"].includes(ch.status) && (ch.high_impact
              ? <Button size="sm" icon={<Check className="h-3.5 w-3.5" />} onClick={() => setChangeId(ch.id)} title="Affects indexing or URLs: approve in the preview with explicit confirmation">Approve…</Button>
              : <Button size="sm" variant="primary" icon={<Check className="h-3.5 w-3.5" />} loading={approve.isPending} onClick={() => approve.mutate(ch.id)}>Approve</Button>)}
            {ch?.status === "approved" && <Button size="sm" variant="primary" icon={<Check className="h-3.5 w-3.5" />} onClick={() => setChangeId(ch.id)}>Mark as published…</Button>}
            <Button size="sm" icon={<Upload className="h-3.5 w-3.5" />} disabled title={a.publish_note}>Publish to website</Button>
            <Button size="sm" icon={<X className="h-3.5 w-3.5" />} onClick={() => setDismissing(true)}>Dismiss</Button>
          </div>
          <p className="mt-2 text-xs text-slate-500">{a.publish_note}</p>
          {dismissing && <div className="mt-2 flex flex-wrap items-center gap-2 rounded-lg bg-slate-50 p-2 dark:bg-slate-800">
            <span>Dismiss this recommendation{ch && ["suggested", "under_review", "approved"].includes(ch.status) ? " and reject its suggested change" : ""}?</span>
            <Button size="sm" variant="danger" loading={patch.isPending} onClick={async () => {
              if (ch && ["suggested", "under_review", "approved"].includes(ch.status)) await api.post(`/changes/${ch.id}/status`, { to: "rejected", note: "Recommendation dismissed" }).catch(() => null);
              patch.mutate({ status: "rejected" }); setDismissing(false);
            }}>Dismiss</Button><Button size="sm" onClick={() => setDismissing(false)}>Cancel</Button></div>}
          {(draft.error || approve.error) && <div className="mt-2"><ErrorBox error={draft.error ?? approve.error} /></div>}
        </div>
          <ol className="mt-2 list-decimal space-y-0.5 pl-5 text-xs text-slate-500 dark:text-slate-400">
            <li>Review the suggested version and edit it if needed.</li><li>Approve it, then publish the change on your website yourself.</li>
            <li>Mark it as published; the next crawl verifies whether the issue is gone.</li></ol></Step>}

        <Details summary={<>AI explanation{cur.ai_provider ? ` · ${cur.ai_provider}` : ""} (optional)</>}>
          <div className="mb-1 flex justify-end"><Button size="sm" loading={suggest.isPending} icon={<Bot className="h-3.5 w-3.5" />} onClick={() => suggest.mutate()}>{cur.ai_suggestion ? "Regenerate" : "Generate"}</Button></div>
          {cur.ai_suggestion && <div className="mb-1"><AiQualityNote q={a?.analysis?.ai_quality} /></div>}
          {cur.ai_suggestion ? <AiText text={cur.ai_suggestion} className="rounded-lg bg-slate-50 px-3 py-2 dark:bg-slate-800" />
            : <p className="text-slate-500">Not generated. The AI writes location, current and suggested version from this page's crawl and Search Console data.</p>}
          {suggest.error && <ErrorBox error={suggest.error} />}
        </Details>
        <Step n={8} title="Verification status">
        <div className="space-y-2">
        {cur.verification ? <Notice tone={cur.verification === "confirmed_absent" ? "success" : "info"}>{VERIFY_TEXT[cur.verification]}</Notice>
          : <p className="text-[13px] text-slate-500 dark:text-slate-400">{cur.status === "verified" ? "Verified by a later crawl." : "Not verified yet. Verification runs after you mark the change as applied and the site is crawled again."}</p>}
        {cur.detected_fixed && cur.status !== "verified" && <Notice>The latest crawl no longer shows this issue (detected change). It is confirmed once you mark it applied and a later crawl re-checks it.</Notice>}
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Status" hint="“Verified” is set automatically by a later crawl.">
            <Select value={cur.status === "verified" ? "applied" : cur.status} onChange={(e) => patch.mutate({ status: e.target.value })}>
              {STATUSES.filter((s) => s !== "verified").map((s) => <option key={s} value={s}>{statusLabel(s)}</option>)}</Select></Field>
          <Field label="Notes"><Textarea rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} onBlur={() => notes !== cur.notes && patch.mutate({ notes })} /></Field>
        </div>
        </div>
        </Step>
        {patch.error && <ErrorBox error={patch.error} />}
      </div>
      {changeId !== null && <ChangeModal id={changeId} onClose={() => { setChangeId(null); reload(); }} />}
    </Drawer>
  );
}

const SOURCES = [["audit", "Site audit"], ["keywords", "Keywords"], ["competitors", "Competitors"], ["serp", "SERP analysis"]] as const;
const SORTS = [["priority", "Highest opportunity"], ["severity", "Severity"], ["updated", "Recently updated"]] as const;

/** One recommendation as a scannable card: priority, title, page, category, explanation, evidence, confidence, opportunity, status. */
function RecCard({ r, onOpen }: { r: Rec; onOpen: () => void }) {
  const a = r.action; const sug = a?.change?.proposed_value ?? a?.suggested;
  const p = PRIORITY_STYLE[r.severity] ?? PRIORITY_STYLE.low;
  const finding = a ? FINDING[a.finding_type] : null;
  return (
    <li>
      <button type="button" onClick={onOpen} className="group relative flex w-full flex-col gap-2 overflow-hidden rounded-xl border border-slate-200/90 bg-white py-3 pl-5 pr-4 text-left shadow-card transition hover:border-brand-300 hover:shadow-raised focus-visible:ring-2 dark:border-slate-800 dark:bg-slate-900 dark:hover:border-brand-700 sm:flex-row sm:items-start sm:gap-4">
        <span className={`absolute inset-y-0 left-0 w-1 ${p.bar}`} aria-hidden />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <PriorityIndicator priority={r.severity} />
            <Badge>{titleCase(r.category ?? "")}</Badge>
            {a?.analysis ? <><ClassBadge a={a.analysis} /><Badge tone="indigo" title={a.analysis.page.reason}>{a.analysis.page.label}</Badge>
              {a.analysis.scope.level === "template" && <Badge tone="purple">Template · {a.analysis.scope.pages} pages</Badge>}</>
              : finding && <Badge tone={finding[1]} title={finding[2]}>{finding[0]}</Badge>}
            {a?.change?.source === "ai" && <Badge tone="purple" title="AI-written: review before approving">AI draft</Badge>}
          </div>
          <div className="mt-1 font-medium text-ink group-hover:text-brand-700 dark:text-slate-100 dark:group-hover:text-brand-300">{r.title}</div>
          <div className="truncate text-xs text-slate-500 dark:text-slate-400" title={r.url}>{r.url}{a && <span className="text-slate-400"> · {a.location}</span>}</div>
          <p className="mt-1 line-clamp-1 text-[13px] text-slate-600 dark:text-slate-300" title={r.problem}><span className="text-slate-400">Evidence: </span>{r.problem}</p>
          {sug ? <p className="line-clamp-1 text-[13px] text-slate-600 dark:text-slate-300" title={sug}><span className="font-medium text-accent-700 dark:text-accent-400">Change to: </span>{sug.split("\n")[0]}</p>
            : <p className="line-clamp-1 text-[13px] text-slate-600 dark:text-slate-300" title={a?.analysis?.action ?? r.fix}><span className="font-medium text-accent-700 dark:text-accent-400">Fix: </span>{a?.analysis?.action ?? r.fix}</p>}
        </div>
        <div className="flex shrink-0 flex-row items-center gap-4 sm:w-44 sm:flex-col sm:items-end sm:gap-1.5">
          <div className="text-right" title="Opportunity score: priority from severity, issue type and page importance (0–100). An estimate, not a ranking prediction.">
            <div className="text-[11px] text-slate-500 dark:text-slate-400">Opportunity</div>
            <div className="flex items-center gap-1.5"><span className="h-1.5 w-14 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800"><span className="block h-full rounded-full bg-brand-500" style={{ width: `${Math.max(4, Math.min(100, r.priority))}%` }} /></span>
              <span className="text-sm font-semibold tabular-nums text-ink dark:text-slate-100">{r.priority}</span></div>
          </div>
          <div className="text-[11px] text-slate-500 dark:text-slate-400">Impact {r.impact} · effort {r.difficulty}</div>
          <div className="flex flex-col items-end gap-0.5"><Badge tone={STATUS_TONE[r.status]}>{statusLabel(r.status)}</Badge>
            {r.detected_fixed && r.status !== "verified" && <span className="text-[11px] text-slate-500">issue no longer detected</span>}</div>
        </div>
      </button>
    </li>
  );
}

/** Every data source behind a recommendation: the module that produced it plus each source named in its evidence. */
export function dataSources(rec: any): string[] {
  const base: Record<string, string> = { audit: "QRM website crawler", keywords: "AI keyword research", competitors: "Competitor analysis" };
  const out = [base[rec.source ?? "audit"] ?? titleCase(rec.source ?? "")];
  for (const e of String(rec.evidence_source ?? "").split(";")) { const t = e.trim(); if (t && !out.includes(t)) out.push(t); }
  for (const d of rec.supporting_data ?? []) {
    const name = String(d?.source ?? "").split(" (")[0].split(",")[0].trim();
    if (name && d?.kind !== "unavailable" && !/^This research$|not connected/i.test(name) && !out.includes(name)) out.push(name);
  }
  return out;
}

export default function Recommendations() {
  const { site } = useSite();
  const qc = useQueryClient();
  const [status, setStatus] = useState(""); const [severity, setSeverity] = useState(""); const [q, setQ] = useState(""); const [page, setPage] = useState(1);
  const [category, setCategory] = useState(""); const [source, setSource] = useState(""); const [sort, setSort] = useState("priority");
  const [useAi, setUseAi] = useState(false); const [open, setOpen] = useState<Rec | null>(null);
  const [group, setGroup] = useState<Group>("confirmed");
  const key = ["recs", site?.id, group, status, severity, category, source, sort, q, page];
  const list = useQuery({ queryKey: key, enabled: !!site, placeholderData: (prev) => prev,
    queryFn: () => api.get(`/sites/${site!.id}/recommendations`, { group, status, severity, category, source, sort, q, page, per_page: 25 }) });
  const run = useMutation({ mutationFn: () => api.post(`/sites/${site!.id}/agent/run`, { use_ai: useAi }), onSuccess: () => qc.invalidateQueries({ queryKey: ["recs"] }) });
  const verify = useMutation({ mutationFn: () => api.post(`/sites/${site!.id}/recommendations/verify`), onSuccess: () => qc.invalidateQueries({ queryKey: ["recs"] }) });
  if (!site) return <EmptyState title="Add a website first" />;
  const d = list.data;
  const reset = (fn: () => void) => { fn(); setPage(1); };
  const filtered = !!(status || severity || category || source || q);
  const byStatus: Record<string, number> = d?.by_status ?? {};
  const total = Object.values(byStatus).reduce((x, y) => x + Number(y), 0);
  const openSev: Record<string, number> = d?.open_by_severity ?? {};
  return (
    <>
      <PageHeader title="AI Recommendations" icon={<ListChecks />} description="Prioritised, evidence-based actions for each page, tracked from suggestion to verified improvement. Nothing changes on your website without your approval."
        actions={<><Checkbox label="With AI summary" checked={useAi} onChange={setUseAi} /><ExportMenu formats={[{ label: "CSV", path: `/sites/${site.id}/recommendations/export`, query: { format: "csv" } }, { label: "Excel", path: `/sites/${site.id}/recommendations/export`, query: { format: "xlsx" } }]} />
          <Button loading={verify.isPending} onClick={() => verify.mutate()}>Verify against latest crawl</Button>
          <Button variant="primary" loading={run.isPending} icon={<Bot className="h-4 w-4" />} onClick={() => run.mutate()}>Run AI SEO Agent</Button></>} />
      {run.error && <div className="mb-3"><ErrorBox error={run.error} /></div>}
      {run.data && <div className="mb-3 space-y-3"><Notice tone="success">Analysed crawl #{run.data.crawl_id}: {run.data.sync.created ?? 0} new, {run.data.sync.detected_fixed ?? 0} issue(s) no longer detected, {run.data.sync.verified ?? 0} verified.
        {run.data.summary_error && <> AI summary unavailable: {run.data.summary_error}</>}</Notice>
        {run.data.summary && <Card title={`AI summary · ${run.data.provider}`}><AiText text={run.data.summary} /></Card>}</div>}
      {verify.data && <div className="mb-3"><Notice tone="success">Re-checked against crawl #{verify.data.crawl_id}: {verify.data.sync.verified ?? 0} verified, {verify.data.sync.still_present ?? 0} still present.</Notice></div>}
      {list.isLoading ? <><SkeletonCards count={5} className="lg:grid-cols-5" /><Card className="mt-4"><SkeletonRows rows={6} /></Card></> : list.error ? <ErrorBox error={list.error} onRetry={() => list.refetch()} /> : d && (
        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5">
            <MetricCard label="Total recommendations" icon={<ListChecks />} value={fmtInt(total)} hint={`${fmtInt((byStatus.pending ?? 0) + (byStatus.planned ?? 0) + (byStatus.in_progress ?? 0))} open`} />
            <MetricCard label="Critical issues" icon={<AlertOctagon />} value={fmtInt(openSev.critical ?? 0)} tone={openSev.critical ? "bad" : "good"} hint="open" />
            <MetricCard label="High-priority opportunities" icon={<Flame />} value={fmtInt(openSev.high ?? 0)} tone={openSev.high ? "warn" : undefined} hint="open" />
            <MetricCard label="Applied" icon={<Check />} value={fmtInt(byStatus.applied ?? 0)} hint="published, awaiting verification" tooltip="Recommendations you marked as published. Approved changes waiting to be published are listed under Change Monitoring." />
            <MetricCard label="Verified improvements" icon={<ShieldCheck />} value={fmtInt(byStatus.verified ?? 0)} tone={byStatus.verified ? "good" : undefined} hint="confirmed by a later crawl" />
          </div>
          <Card padded={false}>
            <div className="px-4 pt-2"><Tabs tabs={GROUPS.map((g) => ({ ...g, count: d.by_group?.[g.id] ?? null }))} value={group} onChange={(g) => reset(() => setGroup(g))} /></div>
            <div className="space-y-3 px-4 pb-4">
              {group === "potential" && <Notice>Not proven problems: the crawler got no clear answer, or the finding is an estimate from keyword or competitor data. Check before acting.</Notice>}
              {group === "ai" && <Notice>AI-written replacements wait for your review. Nothing is changed on your website until you publish it yourself and mark it as published.</Notice>}
              <FilterBar active={filtered} onReset={() => reset(() => { setStatus(""); setSeverity(""); setCategory(""); setSource(""); setQ(""); })}>
                <SearchInput value={q} onChange={(v) => reset(() => setQ(v))} placeholder="Search issue or target page URL" />
                <Select aria-label="Priority" className="w-auto" value={severity} onChange={(e) => reset(() => setSeverity(e.target.value))}><option value="">All priorities</option>
                  {["critical", "high", "medium", "low"].map((s) => <option key={s} value={s}>{titleCase(s)}</option>)}</Select>
                <Select aria-label="Category" className="w-auto" value={category} onChange={(e) => reset(() => setCategory(e.target.value))}><option value="">All categories</option>
                  {(d.categories ?? []).map((c: string) => <option key={c} value={c}>{titleCase(c)}</option>)}</Select>
                <Select aria-label="Status" className="w-auto" value={status} onChange={(e) => reset(() => setStatus(e.target.value))}><option value="">All statuses</option>
                  {STATUSES.map((s) => <option key={s} value={s}>{statusLabel(s)} ({byStatus[s] ?? 0})</option>)}</Select>
                <Select aria-label="Source" className="w-auto" value={source} onChange={(e) => reset(() => setSource(e.target.value))}><option value="">All sources</option>
                  {SOURCES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</Select>
                <Select aria-label="Sort" className="w-auto sm:ml-auto" value={sort} onChange={(e) => reset(() => setSort(e.target.value))}>
                  {SORTS.map(([v, l]) => <option key={v} value={v}>Sort: {l}</option>)}</Select>
              </FilterBar>
              <p className="text-xs text-slate-500 dark:text-slate-400">Confidence: the tabs separate issues confirmed by the crawler from potential issues and AI suggestions. {fmtInt(d.total)} match{d.total === 1 ? "es" : ""}.</p>
              {(d.items as Rec[]).length ? (
                <ul className={`space-y-2 transition-opacity ${list.isFetching ? "opacity-60" : ""}`}>{(d.items as Rec[]).map((r) => <RecCard key={r.id} r={r} onOpen={() => setOpen(r)} />)}</ul>
              ) : <EmptyState icon={<ListChecks />} title={filtered ? "No recommendations match these filters" : "No recommendations yet"}
                description={filtered ? "Clear the filters or choose another tab." : "Run a website crawl, then the AI SEO Agent, to get prioritised recommendations for each page."} />}
            </div>
            <div className="border-t border-slate-100 dark:border-slate-800"><Pagination page={page} perPage={25} total={d.total} onPage={setPage} /></div>
          </Card>
          <p className="text-xs text-slate-500">{d.estimate_note}</p>
        </div>)}
      {open && <Detail rec={open} onClose={() => setOpen(null)} />}
    </>
  );
}
