import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { api } from "../lib/api";
import { type Job, useJob } from "../lib/context";
import { fmtDate } from "../lib/format";
import { DiscoveryInputs, DiscoveryOutcome } from "./discoveryInputs";
import { Badge, Button, Checkbox, ConfirmDialog, Details, ErrorBox, Notice, ProgressBar } from "./ui";

const NA = "Not available";
const NEEDS = ["needs_input", "needs_profile"]; // needs_profile: reports made before the Business Profile stopped being required

type Found = { domain: string; name?: string; website?: string; classification?: string; category_label?: string; location?: string; services: string[];
  why?: string; geo_confidence?: string; score?: number; evidence_pages: string[]; provisional: boolean; status_if_saved: string; fits: boolean; selected: boolean };
type Saved = { id: number; domain: string; name: string; status: string; decision?: string | null; source: string; location?: string | null; services: string[];
  why?: string | null; checked_at?: string | null; missed_runs: number };
type Retire = Saved & { reason: string; recommended: boolean; missed_runs_if_applied: number;
  evidence: { why_it_was_saved?: string | null; location?: string | null; services: string[]; evidence_pages: string[]; last_verified?: string | null; market?: string | null } };
type Plan = { limit: number; active_now: number; limit_reached: boolean; limit_note: string | null; complete: boolean;
  reverify: (Saved & { action: string; found: Found })[]; new: Found[]; duplicates: { domain: string; saved_as: string; reason: string }[];
  retire_candidates: Retire[]; protected: (Saved & { reason: string })[]; skipped: { domain: string; name?: string; reason: string }[] };
type Preview = { job_id: number; status: string; created_at?: string | null; expired?: boolean; applied_at?: string | null; plan: Plan | null;
  competitor_discovery?: any; warnings?: string[] };

const toPreview = (j: Job): Preview => ({ job_id: j.id, status: j.status, created_at: (j as any).created_at, expired: false, plan: null, ...(j.result ?? {}) });

/** Competitor refresh in two steps: a preview (discovery runs, nothing is saved) and, after review, applying only what you select.
 * Saved competitors are re-verified and merged, never replaced; none is retired unless you select it; kept and manually added
 * competitors are never touched. */
export function RefreshDiscovery({ siteId, onDone }: { siteId: number; onDone: () => void }) {
  const qc = useQueryClient();
  const [jobId, setJobId] = useState<number | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [applied, setApplied] = useState<any>(null);
  const latest = useQuery<{ preview: Preview | null; limit: number }>({ queryKey: ["competitor-refresh-latest", siteId], queryFn: () => api.get(`/sites/${siteId}/competitors/refresh/latest`) });
  useEffect(() => {  // resume a finished preview that was not applied yet
    const p = latest.data?.preview;
    if (!preview && p && p.status === "completed" && !p.applied_at && !p.expired && p.plan) setPreview(p);
  }, [latest.data]); // eslint-disable-line react-hooks/exhaustive-deps
  const job = useJob(jobId, (j: Job) => {
    setJobId(null);
    if (j.status === "completed") setPreview(toPreview(j));
    else setFailure(j.error ?? "The preview did not finish.");
  });
  const start = useMutation({ mutationFn: () => api.post<{ job_id: number }>(`/sites/${siteId}/competitors/refresh/preview`, {}),
    onSuccess: (r) => { setPreview(null); setFailure(null); setApplied(null); setJobId(r.job_id); } });
  const cd = preview?.competitor_discovery;
  return (
    <div className="space-y-1.5 px-3.5 py-2 text-xs" data-testid="refresh-discovery">
      <Button size="sm" icon={<RefreshCw className="h-3.5 w-3.5" />} loading={start.isPending || !!jobId} onClick={() => start.mutate()}>Preview refresh</Button>
      <span className="ml-2 text-fg-muted">Searches for your services in your saved market and checks each business on its own website. Nothing is saved until you review and apply the changes.</span>
      <Details summary="What discovery uses"><DiscoveryInputs siteId={siteId} /></Details>
      {jobId && <ProgressBar value={job?.progress ?? 0} label={job?.message ?? "Starting…"} />}
      {start.error && <ErrorBox error={start.error} />}
      {failure && <ErrorBox error={failure} />}
      {cd && NEEDS.includes(cd.status) && <Notice tone="warn">Discovery did not run: <ul className="list-disc pl-5">{(cd.missing ?? []).map((m: string) => <li key={m}>{m}</li>)}</ul></Notice>}
      {cd && !NEEDS.includes(cd.status) && <DiscoveryOutcome cd={cd} />}
      {cd && cd.status !== "ran" && !NEEDS.includes(cd.status) && <p>Discovery stopped: {cd.error ?? cd.status}. Nothing was changed.</p>}
      {applied && <Notice tone="success"><span data-testid="refresh-applied">Applied: {applied.saved_competitors?.saved ?? 0} added, {applied.saved_competitors?.updated ?? 0} re-verified, {applied.saved_competitors?.no_longer_active ?? 0} retired. Nothing was deleted.</span></Notice>}
      {preview?.plan && !preview.applied_at && <RefreshReview siteId={siteId} preview={preview} onApplied={(r) => {
        setApplied(r); setPreview(null); qc.invalidateQueries({ queryKey: ["competitor-refresh-latest", siteId] }); onDone(); }} />}
    </div>
  );
}

function Who({ c }: { c: { name?: string; domain: string } }) {
  return <><span className="font-medium text-fg">{c.name || c.domain}</span>{c.name && c.name !== c.domain && <span className="text-fg-muted"> {c.domain}</span>}</>;
}

/** The proposed changes of one preview, with your selection and an explicit confirmation before anything is saved. */
export function RefreshReview({ siteId, preview, onApplied }: { siteId: number; preview: Preview; onApplied: (result: any) => void }) {
  const plan = preview.plan as Plan;
  const [add, setAdd] = useState<Set<string>>(() => new Set(plan.new.filter((n) => n.selected).map((n) => n.domain)));
  const [retire, setRetire] = useState<Set<string>>(() => new Set());  // nothing is retired unless you select it
  const [confirming, setConfirming] = useState(false);
  const toggle = (s: Set<string>, set: (v: Set<string>) => void, d: string, on: boolean) => { const n = new Set(s); if (on) n.add(d); else n.delete(d); set(n); };
  const reactivating = plan.reverify.filter((r) => r.action === "re-verify and reactivate").length;
  const activeAfter = plan.active_now + reactivating - retire.size + plan.new.filter((n) => add.has(n.domain) && n.status_if_saved === "active").length;
  const over = activeAfter > plan.limit;
  const apply = useMutation({
    mutationFn: () => api.post(`/sites/${siteId}/competitors/refresh/${preview.job_id}/apply`, { confirm: true, add: [...add], retire: [...retire] }),
    onSuccess: (r) => { setConfirming(false); onApplied(r); },
    onError: () => setConfirming(false),
  });
  const summary = useMemo(() => [
    `${plan.reverify.length} re-verified`, `${add.size} added`, `${retire.size} retired`, `${plan.protected.length} kept as they are`,
  ].join(" · "), [plan, add, retire]);
  return (
    <div className="space-y-2 rounded-lg border border-line bg-surface-2/60 p-2.5" data-testid="refresh-review">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-semibold text-fg">Proposed changes</span>
        <Badge tone="blue">preview · nothing saved yet</Badge>
        {preview.created_at && <span className="text-fg-subtle">run {fmtDate(preview.created_at)}</span>}
        {!plan.complete && <Badge tone="amber">some searches failed</Badge>}
      </div>
      <p className="text-fg-muted" data-testid="refresh-limit">Active competitors: {plan.active_now} now → {activeAfter} after applying · limit {plan.limit}</p>
      {plan.limit_note && <Notice tone="warn"><span data-testid="refresh-limit-note">{plan.limit_note}</span></Notice>}
      {over && <Notice tone="warn"><span data-testid="refresh-over">Your selection would make {activeAfter} active competitors; the limit is {plan.limit}. Select {activeAfter - plan.limit} more to retire, or fewer to add.</span></Notice>}

      <Section title={`Re-verified (${plan.reverify.length})`} note="Saved competitors found again: their evidence is refreshed; your decisions and history are kept.">
        {plan.reverify.map((r) => <li key={r.domain}><Who c={r} /> · {r.action}{r.found.domain !== r.domain ? ` (found as ${r.found.domain})` : ""}{r.found.location ? ` · ${r.found.location}` : ""}</li>)}
      </Section>

      <Section title={`New (${plan.new.length})`} note="Found and verified on their own websites. Select the ones to add." testId="refresh-new">
        {plan.new.map((n) => <li key={n.domain} className="space-y-0.5">
          <Checkbox checked={add.has(n.domain)} onChange={(v) => toggle(add, setAdd, n.domain, v)} label={`Add ${n.name || n.domain} (${n.domain})`}
            hint={[n.category_label, n.location, n.services.slice(0, 4).join(", "), n.status_if_saved === "needs_review" ? "would wait for your review" : null,
              !n.fits ? "does not fit in the limit" : null].filter(Boolean).join(" · ")} />
          {n.why && <div className="pl-5 text-fg-muted">{n.why}</div>}
        </li>)}
      </Section>

      <Section title={`Could be retired (${plan.retire_candidates.length})`} note="Saved competitors this run did not find. Absence from one run is no evidence: none is selected. Retired competitors stay under “Not active” with their history." testId="refresh-retire">
        {plan.retire_candidates.map((r) => <li key={r.domain} className="space-y-0.5" data-testid={`retire-${r.domain}`}>
          <div className="flex flex-wrap items-center gap-1.5">
            <Checkbox checked={retire.has(r.domain)} onChange={(v) => toggle(retire, setRetire, r.domain, v)} label={`Retire ${r.name || r.domain} (${r.domain})`} />
            {r.recommended ? <Badge tone="amber">recommended</Badge> : <Badge>not recommended</Badge>}
          </div>
          <div className="pl-5 text-fg-muted">{r.reason}</div>
          <Details summary="Evidence it was saved on" className="pl-5">
            <ul className="list-disc space-y-0.5 pl-4">
              <li>Why it was saved: {r.evidence.why_it_was_saved || NA}</li>
              <li>Location: {r.evidence.location || NA}</li>
              <li>Services: {r.evidence.services.join(", ") || NA}</li>
              <li>Last verified: {r.evidence.last_verified ? fmtDate(r.evidence.last_verified) : NA}{r.evidence.market ? ` · searched in ${r.evidence.market}` : ""}</li>
              {r.evidence.evidence_pages.length > 0 && <li>Pages: {r.evidence.evidence_pages.map((u) => <a key={u} href={u} target="_blank" rel="noreferrer noopener" className="mr-2 break-all text-brand-700 hover:underline dark:text-brand-300">{u}</a>)}</li>}
              <li>Found in this run: no</li>
            </ul>
          </Details>
        </li>)}
      </Section>

      <Section title={`Duplicates (${plan.duplicates.length})`} note="The same website saved or found under another host name." testId="refresh-duplicates">
        {plan.duplicates.map((d) => <li key={d.domain + d.saved_as}>{d.domain}: {d.reason}</li>)}
      </Section>
      <Section title={`Kept as they are (${plan.protected.length})`} note="Kept by you or added by you: never retired by discovery." testId="refresh-protected">
        {plan.protected.map((p) => <li key={p.domain}><Who c={p} /> · {p.reason}</li>)}
      </Section>
      {plan.skipped.length > 0 && <Section title={`Not saved (${plan.skipped.length})`} note="Rejected by you, excluded, or not a company.">
        {plan.skipped.map((s) => <li key={s.domain}>{s.domain}: {s.reason}</li>)}</Section>}

      <div className="flex flex-wrap items-center gap-2 border-t border-line pt-2">
        <Button size="sm" variant="primary" disabled={over || apply.isPending} onClick={() => setConfirming(true)}>Apply selected changes</Button>
        <span className="text-fg-muted">{summary}</span>
      </div>
      {apply.error && <ErrorBox error={apply.error} />}
      <ConfirmDialog open={confirming} title="Apply the competitor refresh?" confirmLabel="Apply changes" loading={apply.isPending}
        onCancel={() => setConfirming(false)} onConfirm={() => apply.mutate()}
        message={<>This saves: {summary}.{retire.size > 0 && <> Retired: {[...retire].join(", ")} (kept under “Not active”, never deleted).</>} Kept and manually added competitors are not changed.</>} />
    </div>
  );
}

function Section({ title, note, children, testId }: { title: string; note: string; children: React.ReactNode; testId?: string }) {
  const items = Array.isArray(children) ? children : [children];
  return (
    <div data-testid={testId}>
      <div className="font-medium text-fg">{title}</div>
      <div className="text-fg-subtle">{note}</div>
      {items.length > 0 && <ul className="mt-1 space-y-1">{children}</ul>}
    </div>
  );
}
