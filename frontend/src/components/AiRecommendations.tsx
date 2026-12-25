import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bot, RefreshCw } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { AiText, Badge, Button, Card, Details, ErrorBox, Input, Notice, ProgressBar, Url } from "./ui";
import { api } from "../lib/api";
import { useJob } from "../lib/context";

/** Status of AI Recommendations: whether AI is enabled (provider and model), the last run and how many recommendations it wrote. */
export interface AiStatus {
  ai: { enabled: boolean; reason?: string; provider?: string; model?: string; fallback?: { provider: string; model: string } | null };
  last_run: Record<string, any>;
  running_job_id: number | null;
  ai_recommendations: { total: number; by_status: Record<string, number> };
}

const SOURCE_LABEL: Record<string, string> = {
  business_profile: "Business Profile (verified services)", crawl: "Website crawl", audit_issues: "Crawler issues", keyword_research: "Keyword research",
  keyword_clusters: "Keyword clusters", search_console: "Search Console", serp: "Search results (SERP)", competitor_intelligence: "Competitor intelligence",
  pagespeed: "PageSpeed", internal_links: "Internal links", existing_recommendations: "Existing recommendations",
};
const RUN_TONE: Record<string, string> = { ok: "green", partial: "amber", failed: "red", disabled: "gray" };
const RUN_LABEL: Record<string, string> = { ok: "Succeeded", partial: "Partly succeeded", failed: "Failed", disabled: "AI disabled" };
const fmt = (s?: string | null) => (s ? new Date(s).toLocaleString() : "Not available");

/** Runs the AI analysis and shows exactly what happened: provider, model, status, pages, data sources, counts, failed batches and errors.
 * There is no rule-based fallback: when AI is disabled or fails, nothing is generated and the reason is shown. */
export function AiRunPanel({ siteId }: { siteId: number }) {
  const qc = useQueryClient();
  const [urls, setUrls] = useState("");
  const [jobId, setJobId] = useState<number | null>(null);
  const status = useQuery<AiStatus>({ queryKey: ["ai-rec-status", siteId], queryFn: () => api.get(`/sites/${siteId}/ai-recommendations/status`) });
  const run = useMutation({
    mutationFn: () => api.post<{ job_id: number }>(`/sites/${siteId}/ai-recommendations/run`, { urls: urls.split(/\s+/).filter((u) => /^https?:\/\//.test(u)) }),
    onSuccess: (r) => setJobId(r.job_id),
  });
  const refresh = useMutation({ mutationFn: () => api.post(`/sites/${siteId}/agent/run`, {}), onSuccess: () => qc.invalidateQueries({ queryKey: ["recs"] }) });
  const job = useJob(jobId ?? status.data?.running_job_id, () => { qc.invalidateQueries({ queryKey: ["ai-rec-status", siteId] }); qc.invalidateQueries({ queryKey: ["recs"] }); });
  const s = status.data;
  const last = s?.last_run ?? {};
  const running = !!job && ["queued", "running"].includes(job.status);
  return (
    <Card title="AI Recommendations engine" description="Reads your pages, Search Console, keyword research, competitor gaps and Business Profile, then writes each recommendation. No rule-based fallback.">
      {status.error ? <ErrorBox error={status.error} onRetry={() => status.refetch()} /> : !s?.ai ? <p className="text-sm text-fg-muted">{status.isLoading ? "Loading…" : "AI status not available."}</p> : (
        <div className="space-y-3 text-sm" data-testid="ai-run-panel">
          {s.ai.enabled
            ? <div className="flex flex-wrap items-center gap-2"><Badge tone="purple">AI enabled</Badge><span>Provider <b>{s.ai.provider}</b> · model <b>{s.ai.model}</b></span>
                {s.ai.fallback && <span className="text-xs text-fg-muted">(fallback: {s.ai.fallback.provider} · {s.ai.fallback.model})</span>}</div>
            : <Notice tone="warn"><b>AI is disabled.</b> {s.ai.reason} No recommendations are generated without AI. <Link className="underline" to="/ai-providers">Set up an AI provider</Link></Notice>}
          <div className="flex flex-wrap items-end gap-2">
            <label className="min-w-[16rem] flex-1 text-xs text-fg-muted">Pages to analyse (optional; one URL per line or space, otherwise the pages with the most evidence)
              <Input value={urls} onChange={(e) => setUrls(e.target.value)} placeholder="https://example.com/services/page/" /></label>
            <Button variant="primary" icon={<Bot className="h-4 w-4" />} loading={run.isPending || running} disabled={!s.ai.enabled || running} onClick={() => run.mutate()}>
              {last.status === "failed" ? "Retry AI analysis" : "Run AI analysis"}</Button>
            <Button icon={<RefreshCw className="h-4 w-4" />} loading={refresh.isPending} onClick={() => refresh.mutate()} title="Deterministic crawler checks, not AI">Refresh crawler findings (not AI)</Button>
          </div>
          {run.error && <ErrorBox error={run.error} />}
          {refresh.data && <Notice tone="success">Crawler findings refreshed from crawl #{(refresh.data as any).crawl_id}: {(refresh.data as any).sync?.created ?? 0} new (deterministic checks, not AI).</Notice>}
          {running && <ProgressBar value={Math.round((job!.progress ?? 0) * 100)} label={job!.message ?? "AI analysis running"} />}
          {job?.status === "failed" && <Notice tone="warn"><b>The AI analysis failed:</b> {job.error}. Existing recommendations were kept; nothing was generated instead.</Notice>}
          <RunSummary last={last} total={s.ai_recommendations?.total ?? 0} />
        </div>)}
    </Card>
  );
}

function RunSummary({ last, total }: { last: Record<string, any>; total: number }) {
  if (!last.status) return <p className="text-xs text-fg-muted">No AI analysis has run for this project yet. {total ? `${total} AI recommendation(s) saved.` : ""}</p>;
  const sources = Object.entries(last.sources ?? {});
  return (
    <div className="rounded-lg border border-line p-3" data-testid="ai-last-run">
      <div className="mb-2 flex flex-wrap items-center gap-2 text-xs">
        <span className="font-medium uppercase text-fg-muted">Last run</span><Badge tone={RUN_TONE[last.status] ?? "gray"}>{RUN_LABEL[last.status] ?? last.status}</Badge>
        {last.provider && <span>{last.provider} · {last.model}</span>}{last.fell_back_from && <Badge tone="amber">fell back from {String(last.fell_back_from)}</Badge>}
        <span className="text-fg-muted">finished {fmt(last.finished_at)}</span>
      </div>
      <dl className="grid grid-cols-[11rem_1fr] gap-x-2 gap-y-1 text-xs">
        <dt className="text-fg-muted">Recommendations generated</dt><dd>{last.generated ?? 0}{last.created !== undefined && ` (${last.created} new, ${last.updated} updated)`} · {total} AI recommendation(s) saved in total</dd>
        <dt className="text-fg-muted">Pages analysed</dt><dd>{(last.pages_analyzed ?? []).length ? <ul>{last.pages_analyzed.map((u: string) => <li key={u}><Url href={u} /></li>)}</ul> : "None"}</dd>
        <dt className="text-fg-muted">Data sources</dt><dd className="flex flex-wrap gap-1">{sources.map(([k, v]) => <Badge key={k} tone={v ? "indigo" : "gray"} title={v ? "Used" : "Not available for this project"}>{SOURCE_LABEL[k] ?? k}{v ? "" : ": not available"}</Badge>)}</dd>
        <dt className="text-fg-muted">Failed batches</dt><dd>{(last.failed_batches ?? []).length ? <ul className="list-disc pl-4">{last.failed_batches.map((b: any) => <li key={b.n}>{b.url}: {b.error}</li>)}</ul> : "None"}</dd>
        <dt className="text-fg-muted">Rejected by validation</dt><dd data-testid="ai-validator">{(() => {
          const notes = (last.batches ?? []).flatMap((b: any) => (b.dropped ?? []).map((d: string) => `${b.url}: ${d}`));
          return notes.length ? <Details summary={`${notes.length} item(s) rejected or removed (inaccurate figures, wrong claims, mixed categories…)`}>
            <ul className="list-disc pl-4">{notes.map((n: string, i: number) => <li key={i} className="break-words">{n}</li>)}</ul></Details> : "Nothing";
        })()}</dd>
        <dt className="text-fg-muted">Prioritisation</dt><dd>{last.prioritisation ? (last.prioritisation.status === "ok" ? `Ranked by AI: ${last.prioritisation.summary}`
          : last.prioritisation.status === "partial" ? `Partly ranked by AI (${last.prioritisation.placed} of ${last.prioritisation.of}; the rest keep the page analysis priority): ${last.prioritisation.summary}` : `Not completed: ${last.prioritisation.error ?? last.prioritisation.status}`) : "Not available"}</dd>
        <dt className="text-fg-muted">Last successful analysis</dt><dd>{fmt(last.last_success_at)}</dd>
        {last.error && <><dt className="text-fg-muted">Error</dt><dd className="text-red-700 dark:text-red-400">{last.error}</dd></>}
        {last.reason && <><dt className="text-fg-muted">Reason</dt><dd>{last.reason}</dd></>}
      </dl>
    </div>
  );
}

/** The AI's full recommendation: problem, evidence, exact current and proposed text, complete content, keywords, links, steps,
 * priority reasoning, impact estimate, confidence and validation. */
export function AiAnalysis({ ai }: { ai: Record<string, any> }) {
  const imp = ai.expected_impact ?? {};
  return (
    <div className="space-y-3 rounded-lg border border-purple-200 p-3 text-sm dark:border-purple-900" data-testid="ai-analysis">
      <div className="flex flex-wrap items-center gap-2 text-xs"><Badge tone="purple">AI-generated</Badge><span>{ai.provider} · {ai.model}</span>
        <span className="text-fg-muted">{fmt(ai.generated_at)} · prompt v{ai.prompt_version}</span>{ai.fell_back_from && <Badge tone="amber">fell back from {String(ai.fell_back_from)}</Badge>}</div>
      {ai.assessment && <p className="text-fg"><span className="text-fg-muted">AI assessment of the page: </span>{ai.assessment}</p>}
      <dl className="grid grid-cols-[9rem_1fr] gap-x-2 gap-y-1.5 text-[13px]">
        {ai.category && <><dt className="text-fg-muted">Category</dt><dd data-testid="ai-category">{ai.category}</dd></>}
        {ai.objective && <><dt className="text-fg-muted">Objective</dt><dd>{ai.objective}</dd></>}
        <dt className="text-fg-muted">Where</dt><dd>{ai.element || "Not available"}</dd>
        <dt className="text-fg-muted">Current</dt><dd className="whitespace-pre-wrap break-words">{ai.current}</dd>
        <dt className="text-fg-muted">Proposed</dt><dd className="whitespace-pre-wrap break-words font-medium">{ai.proposed || <span className="font-normal text-fg-muted">No replacement text: the complete content or the implementation steps below are the change.</span>}
          {ai.checks?.proposed_length !== undefined && <span className="ml-1 text-xs font-normal text-fg-muted">({ai.checks.proposed_length} characters)</span>}</dd>
        {ai.checks?.length_warning && <><dt className="text-fg-muted">Length check</dt><dd className="text-amber-700 dark:text-amber-400">{ai.checks.length_warning}</dd></>}
        {ai.checks?.numbers_to_verify && <><dt className="text-fg-muted">Verify</dt><dd className="text-amber-700 dark:text-amber-400">Numbers not found in the data: {ai.checks.numbers_to_verify.join(", ")}. Confirm them before publishing.</dd></>}
        {ai.checks?.facts_to_confirm && <><dt className="text-fg-muted">Confirm facts</dt><dd className="text-amber-700 dark:text-amber-400" data-testid="ai-facts">
          Not found in the project data, so the owner must confirm or remove them before publishing: {ai.checks.facts_to_confirm.join("; ")}</dd></>}
        <dt className="text-fg-muted">Keywords</dt><dd>{ai.keywords?.primary ?? "None"}{ai.keywords?.secondary?.length ? ` · also: ${ai.keywords.secondary.join(", ")}` : ""}</dd>
        <dt className="text-fg-muted">Priority reason</dt><dd>{ai.prioritisation?.reason ?? ai.priority_reason}{ai.prioritisation?.score !== undefined && ai.prioritisation?.score !== null && ` (AI score ${ai.prioritisation.score}/100)`}</dd>
        {ai.prioritisation?.why_now && <><dt className="text-fg-muted">Why now</dt><dd>{ai.prioritisation.why_now}</dd></>}
        {(ai.prioritisation?.depends_on?.length > 0 || ai.depends_on?.length > 0) && <><dt className="text-fg-muted">Depends on</dt>
          <dd data-testid="ai-depends">{(ai.prioritisation?.depends_on?.length ? ai.prioritisation.depends_on : ai.depends_on).join("; ")}</dd></>}
        <dt className="text-fg-muted">Expected outcome</dt><dd>{imp.level ?? "Not available"}: {imp.outcome ?? imp.estimate ?? "Not estimated."} <span className="text-xs text-fg-muted">{imp.note}</span></dd>
        {imp.uncertainty && <><dt className="text-fg-muted">Uncertainty</dt><dd>{imp.uncertainty}</dd></>}
        {ai.checks?.forecast_removed && <><dt className="text-fg-muted">Forecast removed</dt>
          <dd className="text-amber-700 dark:text-amber-400" data-testid="ai-forecast-removed">The AI gave a numeric forecast the data does not support; it was removed: “{ai.checks.forecast_removed}”</dd></>}
        <dt className="text-fg-muted">Effort · confidence</dt><dd>{ai.effort ?? "Not available"} · {ai.confidence ?? "Not available"}</dd>
      </dl>
      {ai.full_content && <Details summary="Complete content to add (ready to use)" defaultOpen><AiText text={ai.full_content} className="rounded bg-surface-2 px-3 py-2" /></Details>}
      {ai.internal_links?.length > 0 && <div><div className="text-xs font-medium uppercase text-fg-muted">Internal links</div>
        <ul className="mt-1 space-y-1 text-[13px]">{ai.internal_links.map((l: any, i: number) => <li key={i}>From <Url href={l.source_url} /> to <Url href={l.destination_url} />, anchor “{l.anchor_text}”{l.sentence && <>: <i>{l.sentence}</i></>}</li>)}</ul></div>}
      {ai.technical_steps?.length > 0 && <div><div className="text-xs font-medium uppercase text-fg-muted">Implementation steps</div><ol className="mt-1 list-decimal pl-5 text-[13px]">{ai.technical_steps.map((t: string) => <li key={t}>{t}</li>)}</ol></div>}
      {ai.validation_steps?.length > 0 && <div><div className="text-xs font-medium uppercase text-fg-muted">How to validate</div><ul className="mt-1 list-disc pl-5 text-[13px]">{ai.validation_steps.map((t: string) => <li key={t}>{t}</li>)}</ul></div>}
      <p className="text-xs text-fg-muted">AI-generated: review it before approving. Nothing is published to your website automatically.</p>
    </div>
  );
}
