import { Link2 as Link2Icon } from "lucide-react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link2, ShieldCheck, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { Cell, Legend, Pie, PieChart, ResponsiveContainer, Tooltip as ChartTooltip } from "recharts";
import {
  Badge, Button, Card, chartColors, type Column, DataBadge, DataTable, EmptyState, ErrorBox, ExportMenu, Modal, NeedsCrawl, Notice,
  PageHeader, Pagination, ProgressBar, SearchInput, Select, Spinner, Stat, StatusCode, Tabs, Url, Details,
} from "../components/ui";
import { api } from "../lib/api";
import { type Job, useJob, useSite } from "../lib/context";
import { fmtDate, fmtInt, shortUrl, timeAgo } from "../lib/format";
import { InternalLinks, QualitySignals } from "./backlinks/ProfileExtras";
import { BacklinkNav, CategoryBadge, SourceBadge } from "./backlinks/shared";

type Tab = "links" | "domains" | "anchors" | "targets" | "opportunities" | "quality" | "internal";
const PER_PAGE = 50;
const STATUS_TONE: Record<string, string> = { live: "green", lost: "red", unverified: "gray", source_error: "orange" };
const FALLBACK_COVERAGE = "Only links present in imported datasets are shown. This is not a complete picture of the web's links to your site.";

function RelBadge({ nofollow }: { nofollow: boolean | null }) {
  return nofollow === null || nofollow === undefined ? <Badge title="The imported file had no rel information and the link has not been verified">unknown</Badge>
    : nofollow ? <Badge tone="amber">nofollow</Badge> : <Badge tone="green">follow</Badge>;
}

function LinksTab({ siteId, siteUrl }: { siteId: number; siteUrl: string }) {
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [rel, setRel] = useState("");
  const [category, setCategory] = useState("");
  const [source, setSource] = useState("");
  const [page, setPage] = useState(1);
  const list = useQuery({
    queryKey: ["backlinks", siteId, "list", q, status, rel, category, source, page],
    queryFn: () => api.get(`/sites/${siteId}/backlinks`, { q, status, rel, category, source, page, per_page: PER_PAGE }),
    placeholderData: keepPreviousData,
  });
  const columns: Column<any>[] = [
    { key: "source", header: "Linking page", render: (b) => (
      <div className="max-w-sm">
        <Url href={b.source_url} label={shortUrl(b.source_url)} />
        <div className="text-xs text-fg-muted">{b.source_domain}{String(b.origin).endsWith("domain-level") && " · domain-level row (no page URL in the import)"}</div>
      </div>
    ) },
    { key: "target", header: "Target", render: (b) => (b.target_url ? <Url href={b.target_url} label={shortUrl(b.target_url, siteUrl)} className="block max-w-xs" /> : <span className="text-fg-subtle">–</span>) },
    { key: "anchor", header: "Anchor", render: (b) => (b.anchor ? <span className="block max-w-xs break-words">{b.anchor}</span> : <span className="text-fg-subtle">–</span>) },
    { key: "rel", header: "Rel", render: (b) => <RelBadge nofollow={b.nofollow} /> },
    { key: "status", header: "Status", tooltip: "Set by Verify links: live = link found on the page, lost = page loads but no link, source_error = page could not be loaded",
      render: (b) => <span className="inline-flex items-center gap-1"><Badge tone={STATUS_TONE[b.status] ?? "gray"}>{String(b.status).replace("_", " ")}</Badge>{b.http_status ? <StatusCode code={b.http_status} /> : null}</span> },
    { key: "category", header: "Category", render: (b) => <CategoryBadge id={b.category} label={b.category_label} /> },
    { key: "origin", header: "Source", render: (b) => <SourceBadge label={b.source} /> },
    { key: "first", header: "First seen", tooltip: "When the row was first imported into this toolkit", render: (b) => fmtDate(b.first_seen) },
    { key: "checked", header: "Last checked", render: (b) => (b.last_checked ? timeAgo(b.last_checked) : <span className="text-fg-subtle">never</span>) },
  ];
  return (
    <Card padded={false}>
      <div className="flex flex-wrap items-center gap-2 border-b border-line p-3">
        <SearchInput value={q} onChange={(v) => { setQ(v); setPage(1); }} placeholder="Search URL or anchor…" />
        <Select className="w-auto" value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }} aria-label="Filter by status">
          <option value="">All statuses</option>
          <option value="live">Live</option>
          <option value="lost">Lost</option>
          <option value="unverified">Unverified</option>
          <option value="source_error">Source error</option>
        </Select>
        <Select className="w-auto" value={category} onChange={(e) => { setCategory(e.target.value); setPage(1); }} aria-label="Filter by category">
          <option value="">All stored categories</option>
          <option value="confirmed">Confirmed backlink</option>
          <option value="previously_confirmed">Previously confirmed</option>
          <option value="imported_unverified">Imported, unverified</option>
        </Select>
        <Select className="w-auto" value={source} onChange={(e) => { setSource(e.target.value); setPage(1); }} aria-label="Filter by source">
          <option value="">All sources</option>
          <option value="gsc_export">GSC reported</option>
          <option value="csv">CSV imported</option>
          <option value="searxng">SearXNG discovered (verified on page)</option>
          <option value="outreach">Recorded from outreach</option>
        </Select>
        <Select className="w-auto" value={rel} onChange={(e) => { setRel(e.target.value); setPage(1); }} aria-label="Filter by rel">
          <option value="">Follow + nofollow</option>
          <option value="follow">Follow</option>
          <option value="nofollow">Nofollow</option>
        </Select>
      </div>
      {list.isLoading ? <Spinner /> : list.error ? <div className="p-3"><ErrorBox error={list.error} onRetry={() => list.refetch()} /></div> : (
        <>
          <DataTable dense columns={columns} rows={list.data?.items ?? []} rowKey={(b) => b.id}
            empty={<EmptyState title="No links match" description="Change the search or filters." />} />
          <Pagination page={page} perPage={PER_PAGE} total={list.data?.total ?? 0} onPage={setPage} />
        </>
      )}
    </Card>
  );
}

export default function Backlinks() {
  const { site } = useSite();
  const qc = useQueryClient();
  const siteId = site?.id;
  const [tab, setTab] = useState<Tab>("links");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [jobId, setJobId] = useState<number | null>(null);
  const [verifyResult, setVerifyResult] = useState<Job | null>(null);

  const summary = useQuery({ queryKey: ["backlinks", siteId, "summary"], queryFn: () => api.get(`/sites/${siteId}/backlinks/summary`), enabled: !!siteId });
  const prof = useQuery<any>({ queryKey: ["backlinks", siteId, "profile"], queryFn: () => api.get(`/sites/${siteId}/backlink-intel/profile`), enabled: !!siteId });
  const refresh = () => void qc.invalidateQueries({ queryKey: ["backlinks", siteId] });
  const verify = useMutation({
    mutationFn: () => api.post(`/sites/${siteId}/backlinks/verify`),
    onSuccess: (r) => { setVerifyResult(null); setJobId(r.job_id); },
  });
  const clear = useMutation({
    mutationFn: () => api.del(`/sites/${siteId}/backlinks`),
    onSuccess: () => { setConfirmDelete(false); setVerifyResult(null); refresh(); },
  });
  const job = useJob(jobId, (j) => { setJobId(null); setVerifyResult(j); refresh(); });

  if (!site) return <NeedsCrawl hasSite={false} />;

  const s = summary.data;
  const total: number = s?.total ?? 0;
  const statuses = (s?.statuses ?? {}) as Record<string, number>;
  const anchorTypes = Object.entries((s?.anchor_types ?? {}) as Record<string, number>).map(([name, value]) => ({ name, value }));
  const verifying = verify.isPending || !!jobId;

  const domainColumns: Column<any>[] = [
    { key: "domain", header: "Referring domain", render: (d) => <Url href={`https://${d.domain}`} label={d.domain} /> },
    { key: "n", header: "Backlinks", align: "right", render: (d) => fmtInt(d.backlinks) },
    { key: "first", header: "First seen", tooltip: "Earliest import date for this domain", render: (d) => fmtDate(d.first_seen) },
  ];
  const anchorColumns: Column<any>[] = [
    { key: "anchor", header: "Anchor text", render: (a) => <span className="block max-w-md break-words">{a.anchor}</span> },
    { key: "n", header: "Links", align: "right", render: (a) => fmtInt(a.count) },
    { key: "share", header: "Share", align: "right", render: (a) => (total ? `${((a.count / total) * 100).toFixed(1)}%` : "–") },
  ];
  const targetColumns: Column<any>[] = [
    { key: "url", header: "Linked page on your site", render: (t) => <Url href={t.url} label={shortUrl(t.url, site.url)} className="block max-w-lg" /> },
    { key: "n", header: "Backlinks", align: "right", render: (t) => fmtInt(t.backlinks) },
    { key: "status", header: "Status in latest crawl", render: (t) => !t.in_crawl ? <Badge title="This URL was not reached by the latest crawl">not in crawl</Badge>
      : <span className="inline-flex items-center gap-1.5"><StatusCode code={t.status} error="no response" />{(t.status === null || t.status >= 400) && <Badge tone="red">broken</Badge>}</span> },
  ];
  const oppColumns: Column<any>[] = [
    { key: "type", header: "Type", render: (o) => <Badge tone="orange">{o.type}</Badge> },
    { key: "url", header: "Page", render: (o) => <Url href={o.url} label={shortUrl(o.url, site.url)} className="block max-w-sm" /> },
    { key: "n", header: "Backlinks", align: "right", render: (o) => fmtInt(o.backlinks) },
    { key: "action", header: "Recommended action", render: (o) => <span className="block max-w-md whitespace-normal">{o.action}</span> },
  ];

  return (
    <div>
      <PageHeader icon={<Link2Icon />} title="Backlink Profile"
        description="Analyse and verify your backlink data · no estimated link index, no authority scores"
        actions={<>
          <Link to="/backlinks/imports"><Button>Import</Button></Link>
          <Button icon={<ShieldCheck className="h-4 w-4" />} loading={verifying} disabled={!total} onClick={() => verify.mutate()}>Verify links</Button>
          <ExportMenu formats={[
            { label: "CSV", path: `/sites/${site.id}/backlinks/export`, query: { format: "csv" } },
            { label: "Excel (XLSX)", path: `/sites/${site.id}/backlinks/export`, query: { format: "xlsx" } },
          ]} />
          <Button variant="ghost" icon={<Trash2 className="h-4 w-4" />} disabled={!total} onClick={() => setConfirmDelete(true)}>Delete all</Button>
        </>} />

      <BacklinkNav />
      <div className="space-y-3">
        <Notice tone="warn">
          <p className="font-medium">{prof.data?.coverage_note ?? s?.coverage_note ?? FALLBACK_COVERAGE}</p>
          <p className="mt-1">Imported datasets only. Rows are <DataBadge kind="imported" /> until Verify links makes status, anchor and rel <DataBadge kind="measured" />.</p>
        </Notice>

        {verify.error && <ErrorBox error={verify.error} onRetry={() => verify.mutate()} />}
        {jobId && <Card><ProgressBar value={job?.progress ?? 0} label={job?.message ?? "Starting verification…"} /></Card>}
        {verifyResult && (verifyResult.status === "completed" ? (
          <Notice tone="success">Verification finished: {fmtInt(verifyResult.result?.checked ?? 0)} linking pages checked, {fmtInt(verifyResult.result?.live ?? 0)} live, {fmtInt(verifyResult.result?.lost ?? 0)} lost, {fmtInt(verifyResult.result?.source_error ?? 0)} could not be loaded. Each run checks up to 300 links, least recently checked first.</Notice>
        ) : <ErrorBox error={verifyResult.error ?? `Verification ${verifyResult.status}.`} />)}

        {summary.isLoading ? <Card><Spinner /></Card> : summary.error ? <ErrorBox error={summary.error} onRetry={() => summary.refetch()} /> : !total ? (
          <>
          <Card>
            <EmptyState icon={<Link2 className="h-6 w-6" />} title="No backlink data imported yet"
              description="Import a links file to analyse and verify it."
              action={<Link to="/backlinks/imports"><Button variant="primary">Import a links file</Button></Link>} />
            <div className="mx-auto max-w-2xl border-t border-line px-2 pb-4 pt-4 text-sm text-fg-muted">
              <h3 className="font-semibold text-fg">How to get a links export from Google Search Console</h3>
              <ol className="mt-2 list-decimal space-y-1 pl-5">
                <li>Open Search Console and select your property.</li>
                <li>Go to <span className="font-medium">Links</span> in the left menu.</li>
                <li>Press <span className="font-medium">Export external links</span> (top right) and choose <span className="font-medium">More sample links</span> or <span className="font-medium">Latest links</span>, then download as CSV.</li>
                <li>Import the file on the Import History page: QRM recognises the export and labels it “GSC reported”.</li>
              </ol>
              <Details summary="Other CSV formats" className="mt-2"><p className="text-xs text-fg-muted">
                Any CSV works if it has a source column (e.g. "Source URL", "Linking page", "Referring page URL") or a "Site" column. Optional columns: target ("Target URL", "Target page"), anchor ("Anchor text") and rel ("Nofollow", "Link type"). Files listing only linking sites are stored as domain-level rows and cannot be verified.
              </p></Details>
            </div>
          </Card>
          {/* crawler data does not depend on imported backlinks: keep it reachable while the profile is still empty */}
          <section className="space-y-2" aria-labelledby="internal-links-heading">
            <h2 id="internal-links-heading" className="text-sm font-semibold text-fg">Internal links <span className="font-normal text-fg-muted">· links between your own pages, not backlinks</span></h2>
            <InternalLinks siteId={site.id} />
          </section>
          </>
        ) : (
          <>
            <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6" data-testid="profile-stats">
              <Stat label="Confirmed backlinks" value={fmtInt(prof.data?.categories?.confirmed?.links ?? 0)} tooltip="Found on the linking page by QRM in the last 90 days"
                hint={`${fmtInt(prof.data?.categories?.confirmed?.domains ?? 0)} referring domains`} />
              <Stat label="Previously confirmed" value={fmtInt(prof.data?.categories?.previously_confirmed?.links ?? 0)} tooltip="Found before, not confirmed in the last 90 days"
                hint={`${fmtInt(prof.data?.not_found_on_last_check ?? 0)} not found on the last check`} />
              <Stat label="Imported, unverified" value={fmtInt(prof.data?.categories?.imported_unverified?.links ?? 0)} tooltip="In an imported dataset, not yet found by QRM on the page"
                hint={`${fmtInt(prof.data?.categories?.imported_unverified?.domains ?? 0)} referring domains`} />
              <Stat label="Follow / nofollow" value={<>{fmtInt(s.follow)} <span className="text-fg-subtle">/</span> {fmtInt(s.nofollow)}</>} hint={`${fmtInt(s.rel_unknown)} with unknown rel`} />
              <Stat label="Sources" value={fmtInt(Object.keys(prof.data?.by_source ?? {}).length)}
                hint={Object.entries((prof.data?.by_source ?? {}) as Record<string, number>).map(([o, c]) => `${o}: ${fmtInt(c)}`).join(" · ") || "Not available"} />
              <Stat label="Last verification" value={prof.data?.last_verification_at ? timeAgo(prof.data.last_verification_at) : "Never"} hint={prof.data?.last_import_at ? `Last import ${fmtDate(prof.data.last_import_at)}` : "No import yet"} />
            </div>

            <Tabs<Tab> value={tab} onChange={setTab} tabs={[
              { id: "links", label: "Links", count: total },
              { id: "domains", label: "Referring domains", count: s.referring_domains },
              { id: "anchors", label: "Anchors" },
              { id: "targets", label: "Link targets", count: (s.broken_targets ?? []).length ? (s.top_targets ?? []).length : undefined },
              { id: "opportunities", label: "Reclaim", count: (s.opportunities ?? []).length },
              { id: "quality", label: "Quality & risk" },
              { id: "internal", label: "Internal links" },
            ]} />

            {tab === "quality" && <QualitySignals siteId={site.id} />}
            {tab === "internal" && <InternalLinks siteId={site.id} />}

            {tab === "links" && <LinksTab siteId={site.id} siteUrl={site.url} />}

            {tab === "domains" && (
              <Card padded={false} title="Referring domains" description="Top 100 domains by number of imported links">
                <DataTable dense columns={domainColumns} rows={s.top_domains ?? []} rowKey={(d) => d.domain} />
              </Card>
            )}

            {tab === "anchors" && (
              <div className="grid gap-3 lg:grid-cols-3">
                <Card title={<span className="inline-flex items-center gap-2">Anchor types <DataBadge kind="estimated" /></span>} description="Classified by simple rules from the anchor text and your domain name">
                  {anchorTypes.length ? (
                    <ResponsiveContainer width="100%" height={260}>
                      <PieChart>
                        <Pie data={anchorTypes} dataKey="value" nameKey="name" innerRadius={55} outerRadius={85} paddingAngle={2} stroke="none">
                          {anchorTypes.map((_, i) => <Cell key={i} fill={chartColors[i % chartColors.length]} />)}
                        </Pie>
                        <ChartTooltip contentStyle={{ background: "#0f172a", border: "none", borderRadius: 8, fontSize: 12 }} itemStyle={{ color: "#f8fafc" }} />
                        <Legend wrapperStyle={{ fontSize: 12 }} />
                      </PieChart>
                    </ResponsiveContainer>
                  ) : <EmptyState title="No anchor text" description="No anchors imported; run Verify links to read them." />}
                </Card>
                <Card padded={false} className="lg:col-span-2" title="Anchor texts" description="Top 100 anchors">
                  <div className="max-h-[32rem] overflow-y-auto">
                    <DataTable dense columns={anchorColumns} rows={s.top_anchors ?? []} rowKey={(a) => a.anchor}
                      empty={<EmptyState title="No anchor text" description="No anchors imported; run Verify links to read them." />} />
                  </div>
                </Card>
              </div>
            )}

            {tab === "targets" && (
              <div className="space-y-3">
                {s.crawl_used_for_targets ? (
                  (s.broken_targets ?? []).length > 0 && <Notice tone="warn">{s.broken_targets.length} linked page{s.broken_targets.length === 1 ? " is" : "s are"} broken in your latest crawl. Links pointing to them pass no value until the pages are restored or redirected.</Notice>
                ) : <Notice>No completed crawl of this site yet, so the status of linked pages is unknown. <Link to="/crawler" className="font-medium underline">Run a crawl</Link> to find broken link targets.</Notice>}
                <Card padded={false} title="Link targets" description="Pages on your site that receive imported backlinks (top 100)">
                  <DataTable dense columns={targetColumns} rows={s.top_targets ?? []} rowKey={(t) => t.url}
                    empty={<EmptyState title="No target URLs" description="Targets unknown; run Verify links to detect them." />} />
                </Card>
              </div>
            )}

            {tab === "opportunities" && (
              <Card padded={false} title="Opportunities" description="Link reclamation: backlinks pointing at pages that are broken in your latest crawl">
                <DataTable columns={oppColumns} rows={s.opportunities ?? []} rowKey={(o) => o.url}
                  empty={<EmptyState title="No opportunities found" description={s.crawl_used_for_targets ? "None of the linked pages is broken in your latest crawl." : "Run a crawl of your site so broken link targets can be detected."} />} />
              </Card>
            )}
          </>
        )}
      </div>

      <Modal open={confirmDelete} onClose={() => setConfirmDelete(false)} title="Delete all backlinks?"
        footer={<>
          <Button onClick={() => setConfirmDelete(false)}>Cancel</Button>
          <Button variant="danger" loading={clear.isPending} onClick={() => clear.mutate()}>Delete {fmtInt(total)} backlinks</Button>
        </>}>
        <p className="text-sm text-fg-muted">This permanently removes every imported backlink and all verification results for {site.name}. You can import the files again afterwards.</p>
        {clear.error && <div className="mt-3"><ErrorBox error={clear.error} /></div>}
      </Modal>
    </div>
  );
}
