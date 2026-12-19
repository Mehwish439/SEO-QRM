/* AI optimisation: opportunity and change detail panels, the approval actions, the version history and measured results. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Bot, Check, History, Link2, Wand2 } from "lucide-react";
import { useState } from "react";
import { api } from "../lib/api";
import { Markdown } from "./markdown";
import { fmtDate, fmtDateTime, fmtInt, fmtPct, titleCase } from "../lib/format";
import { SourceBadge } from "./keywordResearch";
import { Badge, Button, Checkbox, ClampText, ErrorBox, Field, Input, Modal, Notice, Select, Spinner, Textarea, Url } from "./ui";

export interface Evidence { label: string; value: string | number | null; source: string; kind: "measured" | "estimate" }
export interface Opportunity {
  id: number; type: string; type_label: string; url: string | null; query: string | null; title: string; summary: string; evidence: Evidence[];
  data_sources: string[]; priority: number; difficulty: string; impact: string; impact_basis: string; confidence: string; confidence_reason: string;
  high_impact_change: boolean; status: string; ai_explanation: string | null; ai_provider: string | null; first_seen_at: string; last_seen_at: string;
  resolved_at: string | null; changes?: number;
}
export interface Variation { id: number; label: string; value: string; rationale: string; selected: boolean; metrics: Record<string, any> }
export interface Version { id: number; kind: string; value: string | null; note: string; created_at: string; change_id: number | null }
export interface LogEntry { id: number; entity: string; entity_id: number; action: string; from_status: string | null; to_status: string | null; note: string; created_at: string }
export interface Figures { start: string; end: string; clicks: number; impressions: number; ctr: number | null; position: number | null; days_with_data: number; days: number; assessment?: any; query?: Figures }
export interface Measurement { window_days: number; status: string; verdict: string; before: Figures; after: Figures; site_before: Figures; site_after: Figures; confounders: { kind: string; detail: string }[]; measured_at: string }
export interface Change {
  id: number; opportunity_id: number | null; url: string; element: string; element_label: string; original_value: string | null; proposed_value: string;
  rationale: string; details: Record<string, any>; target_query: string | null; high_impact: boolean; status: string; source: string; ai_provider: string | null;
  applied_via: string | null; applied_at: string | null; baseline: Record<string, any>; created_at: string; updated_at: string;
  allowed_transitions: string[]; editable: boolean; can_publish_automatically: boolean; publish_note: string;
  publish_status?: "auto" | "manual_review" | "unsupported"; publish_method?: string | null; publish_category?: string;
  variations?: Variation[]; versions?: Version[]; element_history?: Version[]; log?: LogEntry[]; measurements?: Measurement[];
  page_context?: { title: string | null; meta_description: string | null; h1: string | null } | null;
}

export const PUBLISH_LABEL: Record<string, string> = { auto: "Publishable automatically", manual_review: "Needs manual review", unsupported: "Not supported" };

export const CHANGE_STATUS_TONE: Record<string, string> = {
  suggested: "gray", under_review: "blue", approved: "purple", rejected: "red", applied: "amber", monitoring: "amber",
  successful: "green", not_improved: "gray", reverted: "red",
};
export const STATUS_LABEL: Record<string, string> = {
  suggested: "Suggested", under_review: "Under review", approved: "Approved", rejected: "Rejected", applied: "Applied", monitoring: "Monitoring",
  successful: "Successful", not_improved: "Not improved", reverted: "Reverted",
};
const ACTION_LABEL: Record<string, string> = {
  under_review: "Start review", approved: "Approve", rejected: "Reject", suggested: "Back to suggested", applied: "Mark as published…",
  monitoring: "Start monitoring", reverted: "Mark as reverted",
};
export const IMPACT_TONE: Record<string, string> = { high: "red", medium: "amber", low: "gray" };
export const VERDICT: Record<string, [string, string]> = {
  improved: ["green", "Improved"], declined: ["red", "Declined"], no_clear_change: ["gray", "No clear change"], insufficient_data: ["gray", "Not enough data"],
};

export function StatusBadge({ status }: { status: string }) {
  return <Badge tone={CHANGE_STATUS_TONE[status] ?? "gray"}>{STATUS_LABEL[status] ?? titleCase(status)}</Badge>;
}

function Label({ children }: { children: React.ReactNode }) {
  return <div className="mb-1 text-xs font-medium uppercase tracking-wide text-slate-500">{children}</div>;
}

export function EvidenceTable({ evidence }: { evidence: Evidence[] }) {
  return (
    <table className="w-full text-sm">
      <thead><tr className="text-left text-xs text-slate-500"><th className="py-1 pr-2 font-medium">Fact</th><th className="py-1 pr-2 font-medium">Value</th><th className="py-1 pr-2 font-medium">Type</th><th className="py-1 font-medium">Source</th></tr></thead>
      <tbody>{evidence.map((e, i) => (
        <tr key={i} className="border-t border-slate-100 align-top dark:border-slate-800">
          <td className="py-1 pr-2 text-slate-600 dark:text-slate-400">{e.label}</td>
          <td className="break-all py-1 pr-2 font-medium">{e.value === null || e.value === undefined || e.value === "" ? "Not available" : String(e.value)}</td>
          <td className="py-1 pr-2"><SourceBadge kind={e.kind === "measured" ? "measured" : "estimate"} /></td>
          <td className="py-1 text-xs text-slate-500">{e.source}</td>
        </tr>))}</tbody>
    </table>
  );
}

/* ------------------------------------------------------------------ opportunity */
export function OpportunityModal({ id, elements, onClose, onOpenChange }: { id: number; elements: Record<string, string>; onClose: () => void; onOpenChange: (id: number) => void }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["opt-opp", id], queryFn: () => api.get<Opportunity & { changes_list: Change[]; log: LogEntry[]; suggested_element: string | null }>(`/opportunities/${id}`) });
  const refresh = () => { qc.invalidateQueries({ queryKey: ["opt-opp", id] }); qc.invalidateQueries({ queryKey: ["opt-opps"] }); qc.invalidateQueries({ queryKey: ["opt-summary"] }); qc.invalidateQueries({ queryKey: ["opt-changes"] }); };
  const explain = useMutation({ mutationFn: () => api.post(`/opportunities/${id}/explain`), onSuccess: refresh });
  const setStatus = useMutation({ mutationFn: (status: string) => api.patch(`/opportunities/${id}`, { status }), onSuccess: refresh });
  const [element, setElement] = useState<string | null>(null);
  const [targetQuery, setTargetQuery] = useState<string | null>(null);
  const [n, setN] = useState(3);
  const optimize = useMutation({
    mutationFn: () => api.post<Change>(`/opportunities/${id}/optimize`, { element: element ?? q.data?.suggested_element ?? "title", target_query: targetQuery ?? q.data?.query ?? null, variations: n }),
    onSuccess: (c) => { refresh(); onOpenChange(c.id); },
  });
  const links = useMutation({ mutationFn: () => api.post<{ created: Change[]; checked_pages: number; candidates: number; skipped: { url: string; reason: string }[]; message?: string;
    ai_used: boolean; ai_provider?: string; ai_rejected?: { anchor: string; reason: string }[]; ai_error?: string; already_linking: number | null }>(`/opportunities/${id}/internal-links`, {}), onSuccess: refresh });
  const o = q.data;
  return (
    <Modal open onClose={onClose} title={o ? o.title : "Opportunity"} wide>
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} />}
      {o && (
        <div className="space-y-3 text-sm">
          <div className="flex flex-wrap items-center gap-2">
            <Badge>{o.type_label}</Badge><Badge tone={IMPACT_TONE[o.impact]} title="Estimated, not a ranking or traffic prediction">impact {o.impact} (estimate)</Badge>
            <Badge title={o.confidence_reason}>confidence {o.confidence}</Badge><Badge>difficulty {o.difficulty}</Badge><Badge>priority {o.priority}</Badge>
            <Badge tone={o.status === "open" ? "blue" : "gray"}>{titleCase(o.status)}</Badge>
          </div>
          {o.url && <div><Label>Page</Label><Url href={o.url} /></div>}
          <p>{o.summary}</p>
          {o.high_impact_change && <Notice tone="warn"><span className="inline-flex items-center gap-1 font-medium"><AlertTriangle className="h-4 w-4" />High-impact area.</span> May involve indexing, canonical, redirect or URL changes; approval needs explicit confirmation.</Notice>}
          <div><Label>Evidence ({o.data_sources.join(", ")})</Label><EvidenceTable evidence={o.evidence} /></div>
          <div className="grid gap-3 sm:grid-cols-2">
            <div><Label>Estimated impact: basis</Label><p className="text-slate-600 dark:text-slate-300">{o.impact_basis}</p></div>
            <div><Label>Confidence: why</Label><p className="text-slate-600 dark:text-slate-300">{o.confidence_reason}</p></div>
          </div>
          <div>
            <div className="mb-1 flex items-center justify-between"><Label>AI explanation {o.ai_provider && <span className="normal-case">· AI-written from the evidence above ({o.ai_provider})</span>}</Label>
              <Button size="sm" icon={<Bot className="h-3.5 w-3.5" />} loading={explain.isPending} onClick={() => explain.mutate()}>{o.ai_explanation ? "Regenerate" : "Explain with AI"}</Button></div>
            {o.ai_explanation ? <ClampText lines={4} className="rounded-lg bg-violet-50 px-3 py-2 dark:bg-violet-950/30"><Markdown text={o.ai_explanation} /></ClampText>
              : <p className="text-slate-500">Not generated. Optional: everything above is measured and works without AI.</p>}
            {explain.error && <ErrorBox error={explain.error} />}
          </div>
          {o.status === "open" && o.url && (
            <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-700">
              <Label>Create a concrete change (stays “Suggested” until you approve it)</Label>
              <div className="grid gap-2 sm:grid-cols-[1fr_1fr_auto_auto] sm:items-end">
                <Field label="Element"><Select value={element ?? o.suggested_element ?? "title"} onChange={(e) => setElement(e.target.value)}>
                  {Object.entries(elements).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</Select></Field>
                <Field label="Target query (optional)"><Input value={targetQuery ?? o.query ?? ""} onChange={(e) => setTargetQuery(e.target.value)} placeholder="from Search Console when available" /></Field>
                <Field label="Variations"><Select className="!w-auto" value={n} onChange={(e) => setN(Number(e.target.value))}>{[1, 2, 3, 4, 5].map((x) => <option key={x}>{x}</option>)}</Select></Field>
                <Button variant="primary" icon={<Wand2 className="h-4 w-4" />} loading={optimize.isPending} onClick={() => optimize.mutate()}>Generate with AI</Button>
              </div>
              {optimize.error && <div className="mt-2"><ErrorBox error={optimize.error} /></div>}
              {["internal_linking", "striking_distance", "query_not_targeted", "declining_page"].includes(o.type) && (
                <div className="mt-3 border-t border-slate-100 pt-3 dark:border-slate-800">
                  <Button icon={<Link2 className="h-4 w-4" />} loading={links.isPending} onClick={() => links.mutate()}>Find internal link spots for this page</Button>
                  <p className="mt-1 text-xs text-slate-500">Reads the live paragraphs of pages that do not link here yet. Exact matches of this page's search queries, H1 or title come first (no AI). If there are none, your AI provider picks paragraphs from related pages; an anchor is kept only when it is copied word for word from the paragraph.</p>
                  {links.data && <p className="mt-2">{links.data.created.length > 0
                    ? `${links.data.created.length} link suggestion(s) created from ${links.data.checked_pages} page(s) read${links.data.ai_used ? ` (paragraphs chosen by ${links.data.ai_provider})` : " (exact phrase matches)"}.`
                    : links.data.message}
                    {links.data.ai_rejected?.length ? ` ${links.data.ai_rejected.length} AI anchor(s) were rejected because they were not copied from the paragraph.` : ""}
                    {links.data.ai_error ? ` AI step not run: ${links.data.ai_error}` : ""}</p>}
                  {links.data?.skipped?.length ? <details className="mt-1 text-xs text-slate-500"><summary className="cursor-pointer">Pages checked without a suggestion ({links.data.skipped.length})</summary>
                    <ul className="mt-1 space-y-0.5">{links.data.skipped.map((s) => <li key={s.url}><span className="break-all">{s.url}</span>: {s.reason}</li>)}</ul></details> : null}
                  {links.error && <ErrorBox error={links.error} />}
                </div>)}
            </div>)}
          {o.changes_list.length > 0 && (
            <div><Label>Changes from this opportunity</Label>
              <ul className="space-y-1">{o.changes_list.map((c) => (
                <li key={c.id}><button className="flex w-full items-center gap-2 rounded px-2 py-1 text-left hover:bg-slate-50 dark:hover:bg-slate-800" onClick={() => onOpenChange(c.id)}>
                  <StatusBadge status={c.status} /><span className="font-medium">{c.element_label}</span><span className="truncate text-slate-500">{c.proposed_value}</span></button></li>))}</ul></div>)}
          <div className="flex items-center justify-between border-t border-slate-100 pt-3 text-xs text-slate-500 dark:border-slate-800">
            <span>First detected {fmtDateTime(o.first_seen_at)} · last confirmed {fmtDateTime(o.last_seen_at)}</span>
            {o.status === "open" ? <Button size="sm" loading={setStatus.isPending} onClick={() => setStatus.mutate("dismissed")}>Dismiss</Button>
              : o.status === "dismissed" ? <Button size="sm" loading={setStatus.isPending} onClick={() => setStatus.mutate("open")}>Re-open</Button> : null}
          </div>
          {setStatus.error && <ErrorBox error={setStatus.error} />}
        </div>)}
    </Modal>
  );
}

/* ------------------------------------------------------------------ change */
function SerpPreview({ url, title, description }: { url: string; title: string | null; description: string | null }) {
  const t = title ?? "";
  const d = description ?? "";
  return (
    <div className="rounded-lg border border-slate-200 bg-white p-3 dark:border-slate-700 dark:bg-slate-950">
      <div className="truncate text-xs text-slate-500">{url}</div>
      <div className="text-lg leading-snug text-[#1a0dab] dark:text-[#8ab4f8]">{t.length > 60 ? t.slice(0, 58) + "…" : t || <span className="italic text-slate-400">no title</span>}</div>
      <div className="text-sm text-slate-600 dark:text-slate-300">{d.length > 158 ? d.slice(0, 155) + "…" : d || <span className="italic text-slate-400">no description: Google picks text from the page</span>}</div>
    </div>
  );
}

function LinkPreview({ details }: { details: Record<string, any> }) {
  const para: string = details.paragraph ?? "";
  const anchor: string = details.anchor ?? "";
  const i = para.indexOf(anchor);
  if (i < 0) return <p>{para}</p>;
  return <p className="leading-relaxed">{para.slice(0, i)}<a className="font-medium text-brand-700 underline dark:text-brand-300" href={details.target_url} target="_blank" rel="noreferrer">{anchor}</a>{para.slice(i + anchor.length)}</p>;
}

function MetricLine({ m }: { m: Record<string, any> }) {
  return (
    <div className="mt-2 flex flex-wrap gap-1 text-xs">
      <Badge tone={m.within_recommended ? "green" : "amber"} title={`Recommended ${m.recommended?.[0]}–${m.recommended?.[1]} ${m.unit}`}>{m.measure} {m.unit}{m.within_recommended ? "" : " (outside range)"}</Badge>
      {m.query_words_covered && <Badge title={`Words of “${m.target_query}” present (stemmed)`}>query words {m.query_words_covered}</Badge>}
      {m.same_as_current && <Badge tone="amber">same as current</Badge>}
      {m.numbers_not_in_page_data?.length > 0 && (
        <Badge tone="red" title="These figures do not appear in the page text the AI was given. Verify them or remove them before approving.">
          numbers not found on the page: {m.numbers_not_in_page_data.join(", ")}</Badge>)}
    </div>
  );
}

const RICH = ["section", "faq", "new_page", "cta"];
const VERIFY_TONE: Record<string, [string, string]> = { verified: ["green", "Verified on the live page"], partial: ["amber", "Partly found"],
  not_found: ["red", "Not found on the live page"], could_not_check: ["gray", "Could not check"] };

/** Copyable instructions for publishing by hand: no connected integration can write to the website. */
function ManualApply({ c }: { c: Change }) {
  const [copied, setCopied] = useState(false);
  const where = c.element === "internal_link" ? `In the paragraph shown above on ${c.url}, link the words “${c.details?.anchor}” to ${c.details?.target_url}.`
    : c.element === "schema" ? `Add this JSON-LD to ${c.url} (in the <head>, or with your SEO plugin's custom schema field).`
    : `On ${c.url}, replace the ${c.element_label.toLowerCase()} with the approved text below.`;
  const text = `${where}\n\n${c.proposed_value}`;
  return (
    <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-700">
      <div className="flex items-center justify-between gap-2"><Label>How to publish (manual)</Label>
        <Button size="sm" onClick={() => { navigator.clipboard?.writeText(text).then(() => setCopied(true)).catch(() => setCopied(false)); }}>{copied ? "Copied" : "Copy instructions"}</Button></div>
      <p className="text-xs text-slate-500">Manual: the connected WordPress/Shopify integrations are read-only, so the platform cannot publish this for you.</p>
      <p className="mt-1 text-sm">{where}</p>
    </div>);
}

/** Fresh check of the live page; only published changes can be verified. */
function Verification({ c, onDone }: { c: Change; onDone: (c: Change) => void }) {
  const v = useMutation({ mutationFn: () => api.post<{ change: Change }>(`/changes/${c.id}/verify`), onSuccess: (r) => onDone(r.change) });
  const res = c.details?.verification as { status: string; detail: string; checked_at: string; expected?: unknown; found?: unknown } | undefined;
  const show = (x: unknown) => (Array.isArray(x) ? x.join("; ") : x == null ? "Not available" : String(x));
  return (
    <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-700">
      <div className="flex flex-wrap items-center justify-between gap-2"><Label>Verification</Label>
        <Button size="sm" loading={v.isPending} onClick={() => v.mutate()}>{res ? "Check again" : "Verify on the live page"}</Button></div>
      {res ? <div className="mt-1 space-y-1 text-sm"><Badge tone={VERIFY_TONE[res.status]?.[0]}>{VERIFY_TONE[res.status]?.[1] ?? res.status}</Badge>
        <span className="ml-2 text-xs text-slate-500">checked {fmtDateTime(res.checked_at)}</span><p>{res.detail}</p>
        {res.status !== "could_not_check" && <div className="grid gap-2 text-xs md:grid-cols-2"><div><b>Expected:</b> <span className="break-words">{show(res.expected)}</span></div>
          <div><b>Found:</b> <span className="break-words">{show(res.found)}</span></div></div>}</div>
        : <p className="mt-1 text-xs text-slate-500">Not verified yet. Marking a change as published does not verify it: the platform reads the live page to confirm.</p>}
      {v.error && <ErrorBox error={v.error} />}
    </div>);
}

export function ChangeModal({ id, onClose }: { id: number; onClose: () => void }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["opt-change", id], queryFn: () => api.get<Change>(`/changes/${id}`) });
  const done = (c: Change) => { qc.setQueryData(["opt-change", id], c); qc.invalidateQueries({ queryKey: ["opt-changes"] }); qc.invalidateQueries({ queryKey: ["opt-summary"] }); qc.invalidateQueries({ queryKey: ["opt-results"] }); };
  const select = useMutation({ mutationFn: (variation_id: number) => api.post<Change>(`/changes/${id}/select-variation`, { variation_id }), onSuccess: done });
  const edit = useMutation({ mutationFn: (proposed_value: string) => api.patch<Change>(`/changes/${id}`, { proposed_value }), onSuccess: (c) => { done(c); setEditing(null); } });
  const status = useMutation({ mutationFn: (body: object) => api.post<Change>(`/changes/${id}/status`, body), onSuccess: (c) => { done(c); setPending(null); } });
  const [editing, setEditing] = useState<string | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [confirmHigh, setConfirmHigh] = useState(false);
  const [published, setPublished] = useState(false);
  const [appliedOn, setAppliedOn] = useState(new Date().toISOString().slice(0, 10));
  const [note, setNote] = useState("");
  const c = q.data;
  const submit = () => pending && status.mutate({ to: pending, note, confirm_high_impact: confirmHigh, ...(pending === "applied" ? { applied_on: appliedOn } : {}) });
  return (
    <Modal open onClose={onClose} title={c ? `${c.element_label} · change #${c.id}` : "Change"} wide>
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} />}
      {c && (
        <div className="space-y-3 text-sm">
          <div className="flex flex-wrap items-center gap-2"><StatusBadge status={c.status} />
            <Badge>{c.source === "ai" ? `AI-written · ${c.ai_provider}` : c.source === "rule" ? "Found by rule (no AI)" : "Written by a user"}</Badge>
            {c.high_impact && <Badge tone="red">high impact</Badge>}{c.target_query && <Badge>query: {c.target_query}</Badge>}</div>
          <div><Label>Page to edit</Label><Url href={c.url} /></div>
          {c.element === "internal_link" ? (
            <div className="grid gap-3 md:grid-cols-2">
              <div><Label>Current paragraph (read live)</Label><p className="rounded-lg bg-slate-50 p-3 dark:bg-slate-800">{c.original_value}</p></div>
              <div><Label>With the proposed link</Label><div className="rounded-lg bg-emerald-50 p-3 dark:bg-emerald-950/30"><LinkPreview details={c.details} /></div>
                <p className="mt-1 text-xs text-slate-500">Anchor “{c.details.anchor}” → <span className="break-all">{c.details.target_url}</span>. {c.rationale}</p></div>
            </div>
          ) : (
            <>
              <div className="grid gap-3" style={{ gridTemplateColumns: `repeat(${1 + (c.variations?.length || 1)}, minmax(0, 1fr))` }}>
                <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-700"><Label>Original (latest crawl)</Label>
                  <p className="whitespace-pre-wrap">{c.original_value ?? <span className="italic text-slate-400">Not available</span>}</p>
                  {c.original_value && <div className="mt-2 text-xs text-slate-500">{c.original_value.length} characters</div>}</div>
                {(c.variations?.length ? c.variations : [{ id: 0, label: "Proposed", value: c.proposed_value, rationale: c.rationale, selected: true, metrics: {} } as Variation]).map((v) => (
                  <div key={v.id} className={`rounded-lg border p-3 ${v.selected ? "border-brand-500 ring-1 ring-brand-500" : "border-slate-200 dark:border-slate-700"}`}>
                    <div className="flex items-center justify-between"><Label>{v.label === "Proposed" ? "Proposed" : `Variation ${v.label}`}</Label>{v.selected && <Badge tone="blue"><Check className="mr-0.5 inline h-3 w-3" />selected</Badge>}</div>
                    {RICH.includes(c.element) ? <Markdown text={v.selected ? c.proposed_value : v.value} className="text-sm" />
                      : <p className="whitespace-pre-wrap">{v.selected ? c.proposed_value : v.value}</p>}
                    {v.metrics?.unit && <MetricLine m={v.metrics} />}
                    {v.rationale && <p className="mt-2 text-xs text-slate-500">{v.rationale}</p>}
                    {!v.selected && v.id > 0 && c.editable && <Button size="sm" className="mt-2" loading={select.isPending} onClick={() => select.mutate(v.id)}>Use this</Button>}
                  </div>))}
              </div>
              {(c.element === "title" || c.element === "meta_description") && (
                <div className="grid gap-3 md:grid-cols-2">
                  <div><Label>Search result now (approximate preview)</Label><SerpPreview url={c.url} title={c.element === "title" ? c.original_value : c.page_context?.title ?? null} description={c.element === "meta_description" ? c.original_value : c.page_context?.meta_description ?? null} /></div>
                  <div><Label>With the selected text (approximate preview)</Label><SerpPreview url={c.url} title={c.element === "title" ? c.proposed_value : c.page_context?.title ?? null} description={c.element === "meta_description" ? c.proposed_value : c.page_context?.meta_description ?? null} /></div>
                </div>)}
            </>
          )}
          {c.editable && (editing === null
            ? <Button size="sm" onClick={() => setEditing(c.proposed_value)}>Edit the selected text</Button>
            : <div className="space-y-2"><Textarea rows={c.element === "faq" || c.element === "intro" ? 8 : 3} value={editing} onChange={(e) => setEditing(e.target.value)} />
              <div className="flex gap-2"><Button size="sm" variant="primary" loading={edit.isPending} onClick={() => edit.mutate(editing)}>Save text</Button><Button size="sm" onClick={() => setEditing(null)}>Cancel</Button></div>
              {edit.error && <ErrorBox error={edit.error} />}</div>)}

          <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-700">
            <Label>Approval</Label>
            <Notice tone={c.publish_status && c.publish_status !== "auto" ? "warn" : "info"}>
              {c.publish_status && <span className="font-medium">{PUBLISH_LABEL[c.publish_status]}: </span>}{c.publish_note}</Notice>
            <div className="mt-2 flex flex-wrap gap-2">
              {c.allowed_transitions.map((t) => (
                <Button key={t} size="sm" variant={t === "approved" ? "primary" : "secondary"} onClick={() => { setPending(t); setConfirmHigh(false); setPublished(false); setNote(""); }}>{ACTION_LABEL[t] ?? titleCase(t)}</Button>))}
              {!c.allowed_transitions.length && <span className="text-slate-500">No manual actions. {c.status === "monitoring" ? "The result is set by the 28-day Search Console measurement." : ""}</span>}
            </div>
            {pending && (
              <div className="mt-3 space-y-2 rounded-lg bg-slate-50 p-3 dark:bg-slate-800">
                <div className="font-medium">{ACTION_LABEL[pending] ?? titleCase(pending)}: {STATUS_LABEL[c.status]} → {STATUS_LABEL[pending]}</div>
                {pending === "approved" && c.high_impact && <Checkbox label="I confirm this change to indexing, canonicals, URLs or redirects is intended" checked={confirmHigh} onChange={setConfirmHigh} />}
                {pending === "applied" && (<>
                  <Field label="Date it went live"><Input type="date" className="!w-auto" value={appliedOn} max={new Date().toISOString().slice(0, 10)} onChange={(e) => setAppliedOn(e.target.value)} /></Field>
                  <Checkbox label="I have published this exact text on the website myself" checked={published} onChange={setPublished} hint="The platform cannot write to your site; results are measured from this date." /></>)}
                {pending === "reverted" && <Notice tone="warn">Restore the original text on the website yourself; the platform only records the revert.</Notice>}
                <Field label="Note (kept in the approval log)"><Input value={note} onChange={(e) => setNote(e.target.value)} /></Field>
                <div className="flex gap-2">
                  <Button size="sm" variant="primary" loading={status.isPending} disabled={(pending === "applied" && !published) || (pending === "approved" && c.high_impact && !confirmHigh)} onClick={submit}>Confirm</Button>
                  <Button size="sm" onClick={() => setPending(null)}>Cancel</Button></div>
                {status.error && <ErrorBox error={status.error} />}
              </div>)}
          </div>

          {["approved", "applied", "monitoring", "successful", "not_improved"].includes(c.status) && <ManualApply c={c} />}
          {["applied", "monitoring", "successful", "not_improved"].includes(c.status) && <Verification c={c} onDone={done} />}

          {c.measurements && c.measurements.length > 0 && <div><Label>Measured results (before/after, not a randomised test)</Label><MeasurementTable measurements={c.measurements} /></div>}

          <details className="rounded-lg border border-slate-200 p-3 dark:border-slate-700">
            <summary className="flex cursor-pointer items-center gap-1 font-medium"><History className="h-4 w-4" />Version history and approval log</summary>
            <div className="mt-2 grid gap-3 md:grid-cols-2">
              <div><Label>Versions of this change</Label><ol className="space-y-2">{c.versions?.map((v) => (
                <li key={v.id} className="border-l-2 border-slate-200 pl-2 dark:border-slate-700"><div className="text-xs text-slate-500">{fmtDateTime(v.created_at)} · <b>{v.kind}</b> · {v.note}</div>
                  <div className="whitespace-pre-wrap break-words">{v.value ?? <span className="italic text-slate-400">none</span>}</div></li>))}</ol>
                {c.element_history && c.element_history.filter((v) => v.change_id !== c.id).length > 0 && (<>
                  <div className="mt-3"><Label>Other published versions of this element</Label></div>
                  <ol className="space-y-1">{c.element_history.filter((v) => v.change_id !== c.id).map((v) => <li key={v.id} className="text-xs"><span className="text-slate-500">{fmtDate(v.created_at)} · {v.kind} (change #{v.change_id}):</span> {v.value}</li>)}</ol></>)}
              </div>
              <div><Label>Approval log</Label><ol className="space-y-1">{c.log?.map((l) => (
                <li key={l.id} className="text-xs"><span className="text-slate-500">{fmtDateTime(l.created_at)}</span> · {l.action === "status" ? `${STATUS_LABEL[l.from_status ?? ""] ?? l.from_status} → ${STATUS_LABEL[l.to_status ?? ""] ?? l.to_status}` : l.action}{l.note ? `: ${l.note}` : ""}</li>))}</ol></div>
            </div>
          </details>
        </div>)}
    </Modal>
  );
}

/* ------------------------------------------------------------------ results */
const pctChange = (a: number, b: number) => (a ? (b - a) / a : null);

export function MeasurementTable({ measurements }: { measurements: Measurement[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead><tr className="text-left text-xs text-slate-500">
          <th className="py-1 pr-2 font-medium">Window</th><th className="py-1 pr-2 font-medium">Clicks before → after</th><th className="py-1 pr-2 font-medium">Impressions</th>
          <th className="py-1 pr-2 font-medium">CTR</th><th className="py-1 pr-2 font-medium">Position</th><th className="py-1 pr-2 font-medium">Whole site clicks</th><th className="py-1 font-medium">Verdict</th></tr></thead>
        <tbody>{measurements.map((m) => {
          if (m.status === "waiting") {
            return <tr key={m.window_days} className="border-t border-slate-100 dark:border-slate-800"><td className="py-1 pr-2">{m.window_days} days</td>
              <td colSpan={6} className="py-1 text-slate-500">Waiting: {m.confounders[0]?.detail}</td></tr>;
          }
          const a = m.before.assessment ?? {};
          const site = pctChange(m.site_before.clicks, m.site_after.clicks);
          return (
            <tr key={m.window_days} className="border-t border-slate-100 align-top dark:border-slate-800">
              <td className="py-1 pr-2">{m.window_days} days<div className="text-xs text-slate-500">{fmtDate(m.before.start)} – {fmtDate(m.after.end)}</div></td>
              <td className="py-1 pr-2">{fmtInt(m.before.clicks)} → {fmtInt(m.after.clicks)}</td>
              <td className="py-1 pr-2">{fmtInt(m.before.impressions)} → {fmtInt(m.after.impressions)}</td>
              <td className="py-1 pr-2">{m.before.ctr === null ? "Not available" : fmtPct(m.before.ctr)} → {m.after.ctr === null ? "Not available" : fmtPct(m.after.ctr)}</td>
              <td className="py-1 pr-2">{m.before.position ?? "Not available"} → {m.after.position ?? "Not available"}</td>
              <td className="py-1 pr-2">{site === null ? "Not available" : `${site >= 0 ? "+" : ""}${fmtPct(site)}`}</td>
              <td className="py-1"><Badge tone={VERDICT[m.verdict]?.[0]}>{VERDICT[m.verdict]?.[1] ?? m.verdict}</Badge>
                <div className="mt-0.5 text-xs text-slate-500">{a.reason}</div>
                {m.confounders.filter((x) => x.kind !== "not_tracked").map((x, i) => <div key={i} className="text-xs text-amber-700 dark:text-amber-400">⚠ {x.detail}</div>)}</td>
            </tr>);
        })}</tbody>
      </table>
      <p className="mt-1 text-xs text-slate-500">Search Console only. Page vs whole site over the same days (≈95% interval). Google updates, seasonality and competitors are not tracked.</p>
    </div>
  );
}
