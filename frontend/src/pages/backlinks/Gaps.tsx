import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Search, Swords } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { Badge, Button, Card, EmptyState, ErrorBox, NeedsCrawl, Notice, ProgressBar, Spinner } from "../../components/ui";
import { api } from "../../lib/api";
import { type Job, useJob, useSite } from "../../lib/context";
import { ProspectTable } from "./Opportunities";
import { DiscoveryResult } from "./Overview";
import { BlHeader, num, ProspectDrawer } from "./shared";

export default function BacklinkGaps() {
  const { site } = useSite();
  const qc = useQueryClient();
  const sid = site?.id;
  const [open, setOpen] = useState<number | null>(null);
  const [jobId, setJobId] = useState<number | null>(null);
  const [finished, setFinished] = useState<Job | null>(null);
  const g = useQuery<any>({ queryKey: ["bl-gaps", sid], enabled: !!sid, queryFn: () => api.get(`/sites/${sid}/backlink-intel/gaps`) });
  const run = useMutation({ mutationFn: () => api.post(`/sites/${sid}/backlink-intel/discover`, { categories: ["competitor_gap"] }), onSuccess: (r) => { setFinished(null); setJobId(r.job_id); } });
  const job = useJob(jobId, (j) => { setJobId(null); setFinished(j); void qc.invalidateQueries({ queryKey: ["bl-gaps", sid] }); });
  if (!site) return <NeedsCrawl hasSite={false} />;
  const d = g.data;
  const noComps = d && d.verified_competitors.length === 0;
  return (
    <div>
      <BlHeader icon={<Swords />} title="Competitor Backlink Gap" description="Sites that appear to link to your verified competitors and have no known link to you"
        actions={<Button variant="primary" icon={<Search className="h-4 w-4" />} loading={run.isPending || !!jobId} disabled={!!noComps} onClick={() => run.mutate()}>Search competitor links</Button>} />
      <div className="space-y-3">
        {g.isLoading && <Card><Spinner /></Card>}
        {g.error && <ErrorBox error={g.error} onRetry={() => g.refetch()} />}
        {run.error && <ErrorBox error={run.error} />}
        {job && !["completed", "failed", "cancelled"].includes(job.status) && <Card><ProgressBar value={job.progress ?? 0} label={job.message ?? "Searching…"} /></Card>}
        {finished && <DiscoveryResult job={finished} />}
        {d && (<>
          <Notice tone="warn">{d.note}</Notice>
          <Card title="Verified competitors used" description="Only competitors you verified are searched. Discovery never adds new competitors.">
            {noComps ? <EmptyState title="No active verified competitors" description={<>Review competitors first. <Link className="underline" to="/competitors">Open Competitors</Link></>} />
              : <div className="flex min-w-0 flex-wrap gap-1.5 [&>span]:max-w-full" data-testid="verified-competitors">
                  {/* long names truncate inside the card on narrow screens; the full name stays in the tooltip */}
                  {d.verified_competitors.map((c: any) => <Badge key={c.domain} tone="gray" title={`${c.name} · ${c.domain}`}><span className="min-w-0 truncate">{c.name} · {c.domain}</span></Badge>)}
                </div>}
          </Card>
          {d.competitors.length === 0 && !noComps && <Card><EmptyState title="No competitor-linked sites found yet" description="Search competitor links to look for pages that mention or link to them." /></Card>}
          {d.competitors.map((c: any) => (
            <Card key={c.competitor} padded={false} title={c.competitor}
              description={<span className="flex flex-wrap gap-x-3 gap-y-1">
                <span>Link seen on page: <b className="tabular-nums">{num(c.link_seen)}</b></span>
                <span>Mentioned only: <b className="tabular-nums">{num(c.mentioned_only)}</b></span>
                <span>Already links to you: <b className="tabular-nums">{num(c.already_links_to_you)}</b></span>
              </span>}>
              <div data-testid="gap-group"><ProspectTable rows={c.prospects} onOpen={setOpen} empty={<EmptyState title="Nothing here" />} /></div>
            </Card>
          ))}
        </>)}
      </div>
      <ProspectDrawer id={open} onClose={() => setOpen(null)} />
    </div>
  );
}
