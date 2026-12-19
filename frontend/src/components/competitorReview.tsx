import { useMutation } from "@tanstack/react-query";
import { Check, RefreshCw, X } from "lucide-react";
import { useState } from "react";
import { api } from "../lib/api";
import { type Job, useJob } from "../lib/context";
import { Badge, Button, Card, Details, ErrorBox, Notice, ProgressBar } from "./ui";

const NA = "Not available";
const STATUS: Record<string, [string, string]> = {
  active: ["green", "verified"], kept: ["blue", "kept by you"], rejected: ["red", "rejected by you"],
  needs_review: ["amber", "needs review"], inactive: ["gray", "inactive"],
};

/** Keep or reject a competitor candidate yourself. Nothing is deleted; a rejected website is left out of future discovery. */
export function DecisionButtons({ siteId, comp, onChanged }: { siteId: number; comp: any; onChanged: () => void }) {
  const set = useMutation({ mutationFn: (decision: string | null) => api.put(`/sites/${siteId}/competitors/${comp.id}/decision`, { decision }), onSuccess: onChanged });
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      {comp.decision ? <Button size="sm" variant="ghost" loading={set.isPending} onClick={() => set.mutate(null)}>Undo {comp.decision === "kept" ? "keep" : "reject"}</Button> : <>
        {!comp.active && <Button size="sm" icon={<Check className="h-3.5 w-3.5" />} loading={set.isPending && set.variables === "kept"} onClick={() => set.mutate("kept")}>Keep</Button>}
        <Button size="sm" variant="ghost" icon={<X className="h-3.5 w-3.5" />} loading={set.isPending && set.variables === "rejected"} onClick={() => set.mutate("rejected")}
          aria-label={`Reject ${comp.name}`}>Reject</Button>
      </>}
      {set.error && <ErrorBox error={set.error} />}
    </span>
  );
}

/** Classification, overlapping services, location, why it qualifies and the evidence from its own website. */
export function CompetitorFacts({ comp }: { comp: any }) {
  const ev = comp.evidence;
  const [tone, label] = STATUS[comp.status] ?? ["gray", comp.status];
  return (
    <div className="space-y-1 text-xs text-slate-600 dark:text-slate-300" data-testid={`facts-${comp.domain}`}>
      <div className="flex flex-wrap items-center gap-1.5">
        {comp.kind && <Badge tone={comp.kind === "Direct" ? "purple" : "gray"}>{comp.kind} competitor</Badge>}
        {comp.source !== "manual" && <Badge tone={tone}>{label}</Badge>}
        {comp.source === "manual" && <Badge>added by you</Badge>}
        <span>Location: {comp.location || NA}</span>
        {comp.market && <span className="text-slate-400">· searched in {comp.market}</span>}
      </div>
      {comp.services?.length > 0 && <div>Overlapping services: {comp.services.join(", ")}</div>}
      {comp.why && <div>{comp.why}</div>}
      {comp.reason && <div className="text-amber-700 dark:text-amber-400">{comp.reason}</div>}
      {ev && <Details summary="Evidence from its website">
        <ul className="list-disc space-y-0.5 pl-4">
          {(ev.services ?? []).map((s: any) => <li key={s.service}>{s.service}: {s.strength === "strong"
            ? s.where.map((w: any) => `${w.field} “${w.text}”`).join("; ") : "only in body text (not counted)"}</li>)}
          <li>Location: {ev.location?.match ? `${ev.location.value} (${ev.location.source})` : `not matched (${ev.location?.value ?? NA})`}</li>
          <li>Business: {(ev.business ?? []).join("; ") || "no evidence"}</li>
          {ev.score && <li>Relevance {ev.score.score}/100: {Object.entries(ev.score.parts).map(([k, v]) => `${k.replace("_", " ")} ${v}/${ev.score.max[k]}`).join(", ")}. {ev.score.audience !== "assessed" ? ev.score.audience : ""}</li>}
        </ul>
      </Details>}
    </div>
  );
}

/** Candidates that are not active: retired by discovery, needing review, or rejected by you. Kept for history, never deleted. */
export function InactiveCompetitors({ siteId, items, onChanged }: { siteId: number; items: any[]; onChanged: () => void }) {
  if (!items.length) return null;
  return (
    <Card padded={false} title={`Not active (${items.length})`}
      description="Earlier candidates that were not confirmed by the service-and-location discovery, or that you rejected. They are not used anywhere; keep one if you know it is a real competitor.">
      <ul className="divide-y divide-slate-100 dark:divide-slate-800" data-testid="inactive-competitors">
        {items.map((c) => (
          <li key={c.id} className="flex flex-wrap items-start justify-between gap-2 px-3.5 py-2">
            <div className="min-w-0">
              <div className="text-sm font-medium text-slate-900 dark:text-slate-100">{c.name} <span className="font-normal text-slate-500">{c.domain}</span></div>
              <CompetitorFacts comp={c} />
            </div>
            <DecisionButtons siteId={siteId} comp={c} onChanged={onChanged} />
          </li>
        ))}
      </ul>
    </Card>
  );
}

/** Re-run competitor discovery on its own (verified services x target location). Never deletes anything. */
export function RefreshDiscovery({ siteId, onDone }: { siteId: number; onDone: () => void }) {
  const [jobId, setJobId] = useState<number | null>(null);
  const [result, setResult] = useState<any>(null);
  const job = useJob(jobId, (j: Job) => { setJobId(null); setResult(j.status === "completed" ? j.result : { error: j.error ?? "The refresh did not finish." }); onDone(); });
  const start = useMutation({ mutationFn: () => api.post(`/sites/${siteId}/competitors/discover`, {}), onSuccess: (r) => { setResult(null); setJobId(r.job_id); } });
  const cd = result?.competitor_discovery;
  return (
    <div className="space-y-1.5 px-3.5 py-2 text-xs" data-testid="refresh-discovery">
      <Button size="sm" icon={<RefreshCw className="h-3.5 w-3.5" />} loading={start.isPending || !!jobId} onClick={() => start.mutate()}>Re-verify competitors</Button>
      <span className="ml-2 text-slate-500">Searches for your Business Profile's verified services in your target location and checks each business on its own website.</span>
      {jobId && <ProgressBar value={job?.progress ?? 0} label={job?.message ?? "Starting…"} />}
      {start.error && <ErrorBox error={start.error} />}
      {result?.error && <ErrorBox error={result.error} />}
      {cd?.status === "needs_profile" && <Notice tone="warn">Discovery did not run: <ul className="list-disc pl-5">{cd.missing.map((m: string) => <li key={m}>{m}</li>)}</ul></Notice>}
      {cd?.status === "ran" && cd.provisional && <Notice>Provisional: found from services detected on your website (not verified) and your saved target market. New ones wait for your review under “Needs review”.</Notice>}
      {cd && cd.status !== "needs_profile" && <p>{cd.status === "ran" ? `Searched in ${cd.market}: ${result.competitors.length} verified, ${cd.rejected.length} rejected.` : `Discovery stopped: ${cd.error ?? cd.status}.`}
        {" "}{result.saved_competitors.no_longer_active ? `${result.saved_competitors.no_longer_active} earlier candidate(s) are no longer active.` : ""}</p>}
      {cd?.status === "needs_profile" && result.saved_competitors.no_longer_active > 0 && <p>{result.saved_competitors.no_longer_active} earlier candidate(s) are no longer active (see “Not active”).</p>}
    </div>
  );
}
