import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Sparkles } from "lucide-react";
import { useState } from "react";
import { type Strategy, StrategyDrawer, STATUS_TONE } from "../../components/strategyDetail";
import { Badge, Button, Card, EmptyState, ErrorBox, NeedsCrawl, Notice, PriorityIndicator, ProgressBar, Spinner } from "../../components/ui";
import { api } from "../../lib/api";
import { useJob, useSite } from "../../lib/context";
import { BlHeader, day, SourceBadge } from "./shared";

export default function BacklinkStrategy() {
  const { site } = useSite();
  const qc = useQueryClient();
  const sid = site?.id;
  const [open, setOpen] = useState<number | null>(null);
  const [jobId, setJobId] = useState<number | null>(null);
  const q = useQuery<any>({ queryKey: ["bl-strategies", sid], enabled: !!sid, queryFn: () => api.get(`/sites/${sid}/backlink-intel/strategies`) });
  const refresh = () => void qc.invalidateQueries({ queryKey: ["bl-strategies", sid] });
  const gen = useMutation({ mutationFn: () => api.post(`/sites/${sid}/backlink-intel/strategies/generate`, {}), onSuccess: (r) => setJobId(r.job_id) });
  const job = useJob(jobId ?? q.data?.running_job_id, () => { setJobId(null); refresh(); });
  if (!site) return <NeedsCrawl hasSite={false} />;
  const d = q.data;
  const running = gen.isPending || !!jobId || !!d?.running_job_id;
  const last = d?.last_run;
  return (
    <div>
      <BlHeader icon={<Sparkles />} title="AI Link-Building Strategy" description="Strategies written by your configured AI provider from the discovered evidence"
        actions={<Button variant="primary" icon={<Sparkles className="h-4 w-4" />} loading={running} disabled={!d?.ai?.enabled} onClick={() => gen.mutate()}>Generate strategies</Button>} />
      <div className="space-y-3">
        {q.isLoading && <Card><Spinner /></Card>}
        {q.error && <ErrorBox error={q.error} onRetry={() => q.refetch()} />}
        {gen.error && <ErrorBox error={gen.error} />}
        {d && (<>
          <Card>
            <div className="flex flex-wrap items-center gap-2 text-xs" data-testid="ai-provider">
              <SourceBadge label="AI assessed" />
              {d.ai.enabled ? <span className="text-fg-muted">Provider: <b className="text-fg">{d.ai.provider}</b> · Model: <b className="text-fg">{d.ai.model ?? "default"}</b></span>
                : <span className="text-amber-700 dark:text-amber-300">{d.ai.reason}</span>}
            </div>
            <p className="mt-2 text-xs text-fg-muted">The AI only sees prospects with their search and page-check evidence plus your stored backlink facts. Answers citing evidence that does not exist,
              naming numbers not in the data, inventing authority scores, contact details or paid-link tactics are rejected. If the provider fails, nothing is saved.</p>
            {job && !["completed", "failed", "cancelled"].includes(job.status) && <div className="mt-2"><ProgressBar value={job.progress ?? 0} label={job.message ?? "Starting…"} /></div>}
            {last && <div className="mt-2 space-y-1 text-xs" data-testid="last-run">
              <p className="text-fg-muted">Last run {day(last.finished_at)}: {last.status === "completed" ? `${last.result.generated ?? 0} saved from ${last.result.prospects_sent ?? 0} prospects` : "failed"}</p>
              {last.status === "failed" && <ErrorBox error={last.error} />}
              {last.result?.message && <p className="text-fg-muted">{last.result.message}</p>}
              {(last.result?.rejected ?? []).length > 0 && <details><summary className="cursor-pointer text-fg-muted">{last.result.rejected.length} answer(s) rejected by the evidence checks</summary>
                <ul className="mt-1 list-disc pl-4">{last.result.rejected.map((r: any, i: number) => <li key={i} className="break-words">{r.title}: {r.reasons.join("; ")}</li>)}</ul></details>}
            </div>}
          </Card>
          <Notice tone="info">Each strategy joins the AI Strategies workflow: review, approve, track and measure it there or here. Nothing is sent or published.</Notice>
          {d.items.length === 0 ? <Card><EmptyState title="No link-building strategies yet" description="Run discovery first, then generate strategies from the prospects." /></Card> : (
            <ul className="space-y-2" data-testid="bl-strategy-list">
              {d.items.map((s: Strategy) => (
                <li key={s.id}>
                  <button className="w-full rounded-lg border border-line bg-surface px-3 py-2 text-left hover:bg-surface-2" onClick={() => setOpen(s.id)}>
                    <span className="flex flex-wrap items-center gap-2">
                      <PriorityIndicator priority={s.priority} />
                      <span className="min-w-0 flex-1 break-words text-[13px] font-medium text-fg">{s.title}</span>
                      <Badge tone={STATUS_TONE[s.status] ?? "gray"}>{s.status_label}</Badge>
                    </span>
                    <span className="mt-1 block break-words text-xs text-fg-muted">
                      {(s.details?.source_domains ?? []).join(", ") || "Source not named"} → {s.details?.target_page ?? "target page not chosen"}
                    </span>
                  </button>
                </li>))}
            </ul>)}
        </>)}
      </div>
      <StrategyDrawer id={open} onClose={() => setOpen(null)} onChanged={refresh} />
    </div>
  );
}
