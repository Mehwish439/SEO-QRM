import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link2, Search, ShieldCheck, Upload } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { Badge, Button, Card, EmptyState, ErrorBox, NeedsCrawl, Notice, PriorityIndicator, ProgressBar, Spinner } from "../../components/ui";
import { api } from "../../lib/api";
import { type Job, useJob, useSite } from "../../lib/context";
import { BlHeader, CategoryBadge, day, NA, num, type Prospect, ProspectDrawer, SourceBadge } from "./shared";

const ORDER = ["confirmed", "previously_confirmed", "imported_unverified", "discovered_opportunity", "potential_competitor_link", "internal_link"];

function CategoryCard({ id, c }: { id: string; c: any }) {
  const main = c.links !== undefined ? c.links : c.prospects;
  const unit = c.links !== undefined ? "links" : "prospects";
  return (
    <div className="min-w-0 rounded-lg border border-line bg-surface p-3" data-testid={`category-${id}`}>
      <CategoryBadge id={id} label={c.label} />
      <p className="mt-1.5 text-xl font-semibold tabular-nums text-fg">{main === null || main === undefined ? NA : num(main)}<span className="ml-1 text-xs font-normal text-fg-muted">{unit}</span></p>
      {c.domains !== undefined && <p className="text-xs text-fg-muted">{num(c.domains)} referring domains</p>}
      <p className="mt-1 break-words text-[11px] leading-snug text-fg-subtle">{c.note}</p>
    </div>
  );
}

export function DiscoveryResult({ job }: { job: Job }) {
  if (job.status !== "completed") return <ErrorBox error={job.error ?? `Discovery ${job.status}.`} />;
  const r = job.result ?? {};
  const excluded = Object.entries((r.results_excluded ?? {}) as Record<string, number>);
  return (
    <Notice tone={r.search_failed ? "warn" : "success"}>
      <p>Discovery finished: {num(r.searched)} of {num(r.queries)} searches answered, {num(r.pages_checked)} pages checked,
        {" "}{num(r.prospects_new)} new and {num(r.prospects_updated)} updated prospects, {num(r.verified_backlinks_found)} links to your site found on fetched pages.</p>
      {r.search_failed && <p className="mt-1">The search provider stopped answering: {r.search_failed}. Searches after that were not run.</p>}
      {excluded.length > 0 && <p className="mt-1 text-xs">Left out: {excluded.map(([k, v]) => `${v} × ${k}`).join(" · ")}</p>}
      {(r.notes ?? []).map((n: string) => <p key={n} className="mt-1 text-xs">{n}</p>)}
    </Notice>
  );
}

export default function BacklinkOverview() {
  const { site } = useSite();
  const qc = useQueryClient();
  const sid = site?.id;
  const [open, setOpen] = useState<number | null>(null);
  const [discJob, setDiscJob] = useState<number | null>(null);
  const [verJob, setVerJob] = useState<number | null>(null);
  const [finished, setFinished] = useState<Job | null>(null);
  const o = useQuery<any>({ queryKey: ["bl-overview", sid], enabled: !!sid, queryFn: () => api.get(`/sites/${sid}/backlink-intel/overview`) });
  const refresh = () => { void qc.invalidateQueries({ queryKey: ["bl-overview", sid] }); void qc.invalidateQueries({ queryKey: ["link-prospects"] }); };
  const discover = useMutation({ mutationFn: () => api.post(`/sites/${sid}/backlink-intel/discover`, {}), onSuccess: (r) => { setFinished(null); setDiscJob(r.job_id); } });
  const verify = useMutation({ mutationFn: () => api.post(`/sites/${sid}/backlinks/verify`), onSuccess: (r) => setVerJob(r.job_id) });
  const dj = useJob(discJob ?? o.data?.running_jobs?.backlink_discovery, (j) => { setDiscJob(null); setFinished(j); refresh(); });
  const vj = useJob(verJob ?? o.data?.running_jobs?.backlink_verify, () => { setVerJob(null); refresh(); });
  if (!site) return <NeedsCrawl hasSite={false} />;
  const d = o.data;
  const discovering = discover.isPending || !!discJob || !!d?.running_jobs?.backlink_discovery;
  const verifying = verify.isPending || !!verJob || !!d?.running_jobs?.backlink_verify;
  const storedLinks = d ? d.categories.confirmed.links + d.categories.previously_confirmed.links + d.categories.imported_unverified.links : 0;
  return (
    <div>
      <BlHeader icon={<Link2 />} title="Backlink Overview" description="Your backlink data, link prospects and outreach, each source labelled"
        actions={<>
          <Link to="/backlinks/imports"><Button icon={<Upload className="h-4 w-4" />}>Import</Button></Link>
          <Button icon={<ShieldCheck className="h-4 w-4" />} loading={verifying} disabled={!storedLinks} onClick={() => verify.mutate()}
            title="Fetch linking pages and confirm the link is still there">Verify links</Button>
          <Button variant="primary" icon={<Search className="h-4 w-4" />} loading={discovering} onClick={() => discover.mutate()}>Run discovery</Button>
        </>} />
      <div className="space-y-3">
        {o.isLoading && <Card><Spinner /></Card>}
        {o.error && <ErrorBox error={o.error} onRetry={() => o.refetch()} />}
        {discover.error && <ErrorBox error={discover.error} />}
        {verify.error && <ErrorBox error={verify.error} />}
        {dj && !["completed", "failed", "cancelled"].includes(dj.status) && <Card><ProgressBar value={dj.progress ?? 0} label={dj.message ?? "Starting discovery…"} /></Card>}
        {vj && !["completed", "failed", "cancelled"].includes(vj.status) && <Card><ProgressBar value={vj.progress ?? 0} label={vj.message ?? "Verifying links…"} /></Card>}
        {finished && <DiscoveryResult job={finished} />}
        {d && (<>
          <Notice tone="info">{d.note}</Notice>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-3" data-testid="categories">
            {ORDER.map((k) => <CategoryCard key={k} id={k} c={d.categories[k]} />)}
          </div>
          <div className="grid gap-3 lg:grid-cols-2">
            <Card title="Next actions" description="Highest-priority open prospects and follow-ups that are due">
              {d.follow_ups_due.length === 0 && d.top_prospects.length === 0 ? (
                <EmptyState title="No prospects yet" description="Run discovery to find link opportunities from your business data." />
              ) : (
                <ul className="divide-y divide-line" data-testid="next-actions">
                  {d.follow_ups_due.map((p: Prospect) => (
                    <li key={`f${p.id}`} className="flex flex-wrap items-center gap-2 py-1.5 text-xs">
                      <Badge tone="orange">Follow-up due {day(p.follow_up_at)}</Badge>
                      <button className="min-w-0 break-all text-left font-medium text-fg hover:underline" onClick={() => setOpen(p.id)}>{p.domain}</button>
                    </li>))}
                  {d.top_prospects.map((p: Prospect) => (
                    <li key={p.id} className="flex flex-wrap items-center gap-2 py-1.5 text-xs">
                      <PriorityIndicator priority={p.priority} />
                      <button className="min-w-0 flex-1 break-all text-left font-medium text-fg hover:underline" onClick={() => setOpen(p.id)}>{p.domain}</button>
                      <Badge tone="gray">{p.category_label}</Badge>
                      <span className="text-fg-subtle">{p.status_label}</span>
                    </li>))}
                </ul>)}
            </Card>
            <Card title="Activity" description="Last runs and AI strategies">
              <dl className="grid grid-cols-1 gap-x-4 gap-y-1.5 text-xs sm:grid-cols-2">
                <dt className="text-fg-muted">Last discovery</dt>
                <dd>{d.last_discovery ? `${day(d.last_discovery.finished_at)} · ${d.last_discovery.status}` : "Never run"}</dd>
                <dt className="text-fg-muted">Last verification</dt>
                <dd>{d.last_verification ? `${day(d.last_verification.finished_at)} · ${d.last_verification.status}` : "Never run"}</dd>
                <dt className="text-fg-muted">Competitor gaps</dt>
                <dd data-testid="gap-summary" title="A gap is a page where QRM saw a link to a verified competitor and none to your website">{num(d.competitor_gaps.gaps)} verified (competitor link seen) · {num(d.competitor_gaps.total)} competitor prospects <Link className="text-tint-700 underline dark:text-tint-300" to="/backlinks/gaps">View</Link></dd>
                <dt className="text-fg-muted">AI strategies</dt>
                <dd>{num(d.strategies)} <SourceBadge label="AI assessed" /> <Link className="text-tint-700 underline dark:text-tint-300" to="/backlinks/strategy">Open</Link></dd>
                <dt className="text-fg-muted">AI provider</dt>
                <dd className="break-words">{d.ai.enabled ? `${d.ai.provider} · ${d.ai.model ?? "default model"}` : d.ai.reason}</dd>
              </dl>
              {d.last_discovery?.status === "failed" && <div className="mt-2"><ErrorBox error={d.last_discovery.error} /></div>}
            </Card>
          </div>
        </>)}
      </div>
      <ProspectDrawer id={open} onClose={() => setOpen(null)} />
    </div>
  );
}
