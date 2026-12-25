import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Lightbulb } from "lucide-react";
import { useState } from "react";
import { Badge, Card, type Column, DataTable, EmptyState, ErrorBox, FilterBar, NeedsCrawl, Pagination, PriorityIndicator, SearchInput, Select, Spinner } from "../../components/ui";
import { api } from "../../lib/api";
import { useSite } from "../../lib/context";
import { BlHeader, type Prospect, ProspectDrawer, STATUS_LABEL, STATUS_TONE, VERIFY_TONE } from "./shared";

const PER_PAGE = 50;

export function ProspectTable({ rows, onOpen, empty }: { rows: Prospect[]; onOpen: (id: number) => void; empty: React.ReactNode }) {
  const columns: Column<Prospect>[] = [
    { key: "domain", header: "Website", render: (p) => <span className="block max-w-[16rem]"><span className="block break-all font-medium text-fg">{p.domain}</span>
      <span className="block truncate text-[11px] text-fg-subtle" title={p.title}>{p.title}</span></span> },
    { key: "cat", header: "Category", render: (p) => <Badge tone="gray">{p.category_label}</Badge> },
    { key: "ver", header: "Evidence", render: (p) => <Badge tone={VERIFY_TONE[p.verification] ?? "gray"}>{p.verification_label}</Badge> },
    { key: "pri", header: "Priority", render: (p) => <span className="inline-flex items-center gap-1.5"><PriorityIndicator priority={p.priority} /><span className="tabular-nums text-fg-subtle">{p.priority_score}</span></span> },
    { key: "conf", header: "Confidence", render: (p) => p.confidence },
    { key: "effort", header: "Effort", render: (p) => p.effort },
    { key: "status", header: "Status", render: (p) => <Badge tone={STATUS_TONE[p.status] ?? "gray"}>{p.status_label}</Badge> },
  ];
  return <DataTable dense columns={columns} rows={rows} rowKey={(p) => p.id} onRowClick={(p) => onOpen(p.id)} empty={empty} />;
}

export default function LinkOpportunities() {
  const { site } = useSite();
  const sid = site?.id;
  const [f, setF] = useState({ category: "", priority: "", confidence: "", verification: "", status: "", q: "" });
  const [page, setPage] = useState(1);
  const [open, setOpen] = useState<number | null>(null);
  const params = { ...Object.fromEntries(Object.entries(f).filter(([, v]) => v)), page, per_page: PER_PAGE };
  const list = useQuery<any>({ queryKey: ["link-prospects", sid, params], enabled: !!sid, placeholderData: keepPreviousData,
    queryFn: () => api.get(`/sites/${sid}/link-prospects`, params) });
  if (!site) return <NeedsCrawl hasSite={false} />;
  const set = (k: keyof typeof f, v: string) => { setF({ ...f, [k]: v }); setPage(1); };
  const d = list.data;
  return (
    <div>
      <BlHeader icon={<Lightbulb />} title="Link Opportunities" description="Websites found by SearXNG discovery, scored transparently. Prospects, not backlinks." />
      <Card padded={false}>
        <FilterBar className="border-b border-line p-3" active={Object.values(f).some(Boolean)} onReset={() => { setF({ category: "", priority: "", confidence: "", verification: "", status: "", q: "" }); setPage(1); }}>
          <SearchInput value={f.q} onChange={(v) => set("q", v)} placeholder="Search website or title…" />
          <Select className="w-auto" aria-label="Category" value={f.category} onChange={(e) => set("category", e.target.value)}>
            <option value="">All categories</option>
            {Object.entries((d?.categories ?? {}) as Record<string, string>).map(([id, l]) => <option key={id} value={id}>{l}</option>)}
          </Select>
          <Select className="w-auto" aria-label="Priority" value={f.priority} onChange={(e) => set("priority", e.target.value)}>
            <option value="">Any priority</option><option value="high">High</option><option value="medium">Medium</option><option value="low">Low</option>
          </Select>
          <Select className="w-auto" aria-label="Confidence" value={f.confidence} onChange={(e) => set("confidence", e.target.value)}>
            <option value="">Any confidence</option><option value="high">High</option><option value="medium">Medium</option><option value="low">Low</option>
          </Select>
          <Select className="w-auto" aria-label="Evidence" value={f.verification} onChange={(e) => set("verification", e.target.value)}>
            <option value="">Any evidence</option>
            {Object.entries((d?.verification ?? {}) as Record<string, string>).map(([id, l]) => <option key={id} value={id}>{l}</option>)}
          </Select>
          <Select className="w-auto" aria-label="Status" value={f.status} onChange={(e) => set("status", e.target.value)}>
            <option value="">Any status</option>
            {Object.entries(STATUS_LABEL).map(([id, l]) => <option key={id} value={id}>{l}</option>)}
          </Select>
        </FilterBar>
        {list.isLoading ? <Spinner /> : list.error ? <div className="p-3"><ErrorBox error={list.error} onRetry={() => list.refetch()} /></div> : (
          <div data-testid="prospect-list">
            <ProspectTable rows={d?.items ?? []} onOpen={setOpen}
              empty={<EmptyState title={Object.values(f).some(Boolean) ? "No prospects match" : "No link opportunities yet"}
                description={Object.values(f).some(Boolean) ? "Change the filters." : "Run discovery on the Overview page to search for opportunities from your business data."} />} />
            <Pagination page={page} perPage={PER_PAGE} total={d?.total ?? 0} onPage={setPage} />
          </div>
        )}
      </Card>
      <ProspectDrawer id={open} onClose={() => setOpen(null)} />
    </div>
  );
}
