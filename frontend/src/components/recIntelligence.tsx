import { Badge } from "./ui";

/** Shared intelligence analysis returned with every recommendation (backend: app/intelligence). */
export interface Dimension { result: "pass" | "partial" | "fail"; reason: string; label: string; method: string }
export interface SourceState { source: string; state: "AVAILABLE" | "UNAVAILABLE" | "NOT_CHECKED" | "NO_DATA" | "STALE" | "ESTIMATED"; detail: string; updated: string | null }
export interface AiQualityResult { checks: Record<string, boolean>; problems: string[]; passed: boolean; verdict: "show" | "revise" | "manual_review" }
export interface Analysis {
  page: { type: string; label: string; reason: string; confidence: string; role: string; action: string; action_label: string; action_reason: string;
    words: number | null; inlinks: number | null; indexable: boolean | null; status: number | null };
  search: { impressions: number | null; clicks: number | null; top_queries: { query: string }[]; keywords: { keyword: string }[]; period: string | null };
  scope: { level: "page" | "template"; pages: number };
  what: string; where: string; evidence: string[]; why: string; cause: string; action: string; why_this_action: string; alternatives: string[];
  benefit: string; difficulty: string; risks: string[]; verify: string; adjusted?: string | null;
  history: { status: string; similar_rejected: number; rejection_notes: string[]; similar_done: number; message?: string };
  classification: string; classification_label: string; sources: SourceState[];
  quality: { dimensions: Record<string, Dimension>; verdict: string; verdict_reason: string; confidence: "High" | "Medium" | "Low"; note: string };
  confidence: "High" | "Medium" | "Low"; ai_quality?: AiQualityResult;
}

export const CLASS_TONE: Record<string, string> = {
  confirmed_issue: "red", potential_issue: "amber", ai_opportunity: "purple", strategic: "indigo", manual_review: "orange",
  already_implemented: "green", verification_pending: "blue",
};
const STATE_TONE: Record<string, string> = { AVAILABLE: "green", STALE: "amber", ESTIMATED: "amber", NO_DATA: "gray", NOT_CHECKED: "gray", UNAVAILABLE: "red" };
const STATE_TEXT: Record<string, string> = { AVAILABLE: "Available", STALE: "Stale", ESTIMATED: "Estimated", NO_DATA: "No data", NOT_CHECKED: "Not checked", UNAVAILABLE: "Not available" };
const RESULT_TONE: Record<string, string> = { pass: "green", partial: "amber", fail: "red" };
const CONF_TONE: Record<string, string> = { High: "green", Medium: "amber", Low: "red" };
const VERDICT_TEXT: Record<string, string> = {
  show: "Passes the quality checks", revised: "Adjusted to the page's role", manual_review: "Needs a human decision",
  already_implemented: "Already implemented", verification_pending: "Waiting for verification",
};

export function ClassBadge({ a }: { a: Analysis }) {
  return <Badge tone={CLASS_TONE[a.classification] ?? "gray"} title={a.quality.verdict_reason}>{a.classification_label}</Badge>;
}

export function ConfidenceBadge({ a }: { a: Analysis }) {
  return <Badge tone={CONF_TONE[a.confidence]} title="How well the data supports this recommendation (separate from priority)">{a.confidence} confidence</Badge>;
}

function Label({ children }: { children: React.ReactNode }) {
  return <div className="text-[11px] font-medium uppercase tracking-wide text-slate-500 dark:text-slate-400">{children}</div>;
}

/** Page role and scope: what kind of page this is, what should happen to it, and whether the fix is one template change. */
export function PageRole({ a }: { a: Analysis }) {
  return (
    <div className="space-y-1.5 rounded-lg border border-slate-200 p-3 text-[13px] dark:border-slate-700" data-testid="page-role">
      <div className="flex flex-wrap items-center gap-1.5">
        <Badge tone="indigo" title={a.page.reason}>{a.page.label}</Badge>
        <Badge tone={a.page.confidence === "low" ? "amber" : "gray"}>type confidence: {a.page.confidence}</Badge>
        <Badge tone="blue" title={a.page.action_reason}>Page action: {a.page.action_label}</Badge>
        {a.scope.level === "template" && <Badge tone="purple" title="The same issue is on most crawled pages: fix it once">Template issue · {a.scope.pages} pages</Badge>}
      </div>
      <p className="text-slate-600 dark:text-slate-300">{a.page.role} {a.page.action_reason}</p>
    </div>
  );
}

/** Cause, the analysed action, why this action, alternatives, risks and how to verify. */
export function Reasoning({ a, standardFix }: { a: Analysis; standardFix: string }) {
  return (
    <div className="space-y-2.5 text-[13px]" data-testid="reasoning">
      <div><Label>Cause</Label><p className="text-slate-800 dark:text-slate-200">{a.cause}</p></div>
      <div><Label>Recommended action</Label><p className="text-slate-800 dark:text-slate-200">{a.action}</p>
        {a.adjusted && <p className="mt-0.5 text-xs text-amber-700 dark:text-amber-400">Adjusted for this page: {a.adjusted}</p>}
        {standardFix && a.action !== standardFix && !a.action.includes(standardFix) &&
          <p className="mt-0.5 text-xs text-slate-500">Standard fix for this check: {standardFix}</p>}</div>
      {a.why_this_action && <div><Label>Why this action</Label><p className="text-slate-700 dark:text-slate-300">{a.why_this_action}</p></div>}
      {a.alternatives?.length > 0 && <div><Label>Alternatives considered</Label>
        <ul className="list-disc pl-5 text-slate-700 dark:text-slate-300">{a.alternatives.map((x) => <li key={x}>{x}</li>)}</ul></div>}
      <div className="grid gap-2 sm:grid-cols-2">
        <div><Label>Difficulty</Label><p>{a.difficulty}</p></div>
        <div><Label>How to verify</Label><p className="text-slate-700 dark:text-slate-300">{a.verify}</p></div>
      </div>
      {a.risks?.length > 0 && <div><Label>Risks</Label><ul className="list-disc pl-5 text-slate-700 dark:text-slate-300">{a.risks.map((x) => <li key={x}>{x}</li>)}</ul></div>}
      {a.history?.message && <p className="rounded-md bg-amber-50 px-2 py-1.5 text-xs text-amber-800 dark:bg-amber-950/40 dark:text-amber-300">{a.history.message}</p>}
    </div>
  );
}

/** Evidence lines and the state of every data source (never shows 0 for a source that supplied nothing). */
export function EvidenceSources({ a }: { a: Analysis }) {
  return (
    <div className="space-y-2 text-[13px]" data-testid="evidence-sources">
      <ul className="list-disc space-y-0.5 pl-5 text-slate-700 dark:text-slate-300">{a.evidence.map((e) => <li key={e}>{e}</li>)}</ul>
      <ul className="space-y-1">
        {a.sources.map((s) => <li key={s.source} className="flex flex-wrap items-center gap-1.5">
          <Badge tone={STATE_TONE[s.state] ?? "gray"}>{STATE_TEXT[s.state] ?? s.state}</Badge>
          <span className="font-medium">{s.source}</span><span className="text-xs text-slate-500">{s.detail}{s.updated ? ` · ${s.updated}` : ""}</span></li>)}
      </ul>
    </div>
  );
}

/** The seven deterministic quality dimensions, the verdict and the confidence. */
export function QualityPanel({ a }: { a: Analysis }) {
  const q = a.quality;
  return (
    <div className="space-y-2 text-[13px]" data-testid="quality-panel">
      <div className="flex flex-wrap items-center gap-1.5"><ConfidenceBadge a={a} />
        <Badge tone={q.verdict === "show" ? "green" : q.verdict === "manual_review" ? "orange" : "blue"}>{VERDICT_TEXT[q.verdict] ?? q.verdict}</Badge>
        <span className="text-xs text-slate-500">{q.verdict_reason}</span></div>
      <ul className="grid gap-1 sm:grid-cols-2">
        {Object.entries(q.dimensions).map(([k, d]) => <li key={k} className="flex items-start gap-1.5" title={d.reason}>
          <Badge tone={RESULT_TONE[d.result]}>{d.result}</Badge><span><span className="font-medium">{d.label}</span>
            <span className="block text-xs text-slate-500">{d.reason}</span></span></li>)}
      </ul>
      <p className="text-xs text-slate-500">{q.note}</p>
    </div>
  );
}

/** Deterministic checks of a stored AI answer: grounded numbers, no generic advice, no invented metrics or promises. */
export function AiQualityNote({ q }: { q?: AiQualityResult }) {
  if (!q) return null;
  if (q.passed) return <p className="text-xs text-emerald-700 dark:text-emerald-400" data-testid="ai-quality">Checked: numbers match the data, no generic advice, no invented metrics or promises.</p>;
  return (
    <div className="rounded-md bg-amber-50 px-2 py-1.5 text-xs text-amber-800 dark:bg-amber-950/40 dark:text-amber-300" data-testid="ai-quality">
      <div className="font-medium">{q.verdict === "manual_review" ? "Review before using: this AI answer failed a factual check" : "This AI answer needs revising"}</div>
      <ul className="list-disc pl-4">{q.problems.map((p) => <li key={p}>{p}</li>)}</ul>
    </div>
  );
}
