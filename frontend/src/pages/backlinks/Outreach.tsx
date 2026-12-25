import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Send } from "lucide-react";
import { useState } from "react";
import { Card, EmptyState, ErrorBox, NeedsCrawl, Notice, Pagination, Spinner, Tabs } from "../../components/ui";
import { api } from "../../lib/api";
import { useSite } from "../../lib/context";
import { ProspectTable } from "./Opportunities";
import { BlHeader, ProspectDrawer, STATUS_LABEL } from "./shared";

// tabs follow the workflow order; the page opens on "qualified", where the outreach queue starts
const PIPELINE = ["discovered", "qualified", "approved", "contacted", "follow_up", "responded", "acquired", "rejected"] as const;
type Stage = (typeof PIPELINE)[number];

export default function Outreach() {
  const { site } = useSite();
  const sid = site?.id;
  const [stage, setStage] = useState<Stage>("qualified");
  const [page, setPage] = useState(1);
  const [open, setOpen] = useState<number | null>(null);
  const params = { status: stage, page, per_page: 50 };
  const list = useQuery<any>({ queryKey: ["link-prospects", sid, "outreach", params], enabled: !!sid, placeholderData: keepPreviousData,
    queryFn: () => api.get(`/sites/${sid}/link-prospects`, params) });
  if (!site) return <NeedsCrawl hasSite={false} />;
  const counts = (list.data?.counts?.status ?? {}) as Record<string, number>;
  return (
    <div>
      <BlHeader icon={<Send />} title="Outreach Campaigns" description="Track prospects from qualification to an acquired link. QRM never sends messages." />
      <div className="space-y-3">
        <Notice tone="warn">Human approval is required before contact: a prospect can only be marked as contacted after it is approved. You write and send every message yourself;
          QRM records the dates, responses and links you report.</Notice>
        <div className="overflow-x-auto"><Tabs<Stage> value={stage} onChange={(s) => { setStage(s); setPage(1); }}
          tabs={PIPELINE.map((s) => ({ id: s, label: STATUS_LABEL[s], count: counts[s] ?? 0 }))} /></div>
        <Card padded={false}>
          {list.isLoading ? <Spinner /> : list.error ? <div className="p-3"><ErrorBox error={list.error} onRetry={() => list.refetch()} /></div> : (
            <div data-testid="outreach-list">
              <ProspectTable rows={list.data?.items ?? []} onOpen={setOpen}
                empty={<EmptyState title={`No prospects in “${STATUS_LABEL[stage]}”`} description="Open a prospect on Link Opportunities and qualify it to start a campaign." />} />
              <Pagination page={page} perPage={50} total={list.data?.total ?? 0} onPage={setPage} />
            </div>)}
        </Card>
      </div>
      <ProspectDrawer id={open} onClose={() => setOpen(null)} />
    </div>
  );
}
