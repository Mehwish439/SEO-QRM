import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Badge, Card, Details, EmptyState, ErrorBox, Notice, Spinner, Url } from "../../components/ui";
import { api } from "../../lib/api";
import { num, SourceBadge } from "./shared";

const SEVERITY: Record<string, [string, string]> = { review: ["amber", "Review"], info: ["gray", "For information"], not_checked: ["gray", "Not checked"] };

/** Quality and risk signals with their evidence. Signals prompt a person to look; nothing is labelled toxic or disavowed. */
export function QualitySignals({ siteId }: { siteId: number }) {
  const q = useQuery<any>({ queryKey: ["backlinks", siteId, "risk"], queryFn: () => api.get(`/sites/${siteId}/backlink-intel/risk`) });
  if (q.isLoading) return <Card><Spinner /></Card>;
  if (q.error) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  const d = q.data;
  return (
    <div className="space-y-3" data-testid="quality-signals">
      <Notice tone="info">{d.note}</Notice>
      {d.signals.length === 0 ? <Card><EmptyState title="No signals" description={d.checked_links ? `${num(d.checked_links)} links checked: nothing stood out.` : "No backlink data to analyse yet."} /></Card> : (
        <ul className="space-y-2">
          {d.signals.map((s: any) => (
            <li key={s.id} className="rounded-lg border border-line bg-surface px-3 py-2">
              <Details summary={<span className="flex min-w-0 flex-1 flex-wrap items-center gap-2"><Badge tone={SEVERITY[s.severity]?.[0] ?? "gray"}>{SEVERITY[s.severity]?.[1] ?? s.severity}</Badge>
                <span className="min-w-0 flex-1 break-words text-[13px] font-medium text-fg">{s.title}</span></span>}>
                <p className="mt-2 break-words text-xs text-fg">{s.detail}</p>
                {s.evidence.length > 0 && <ul className="mt-1.5 space-y-0.5 text-xs">{s.evidence.map((e: any, i: number) => (
                  <li key={i} className="flex min-w-0 flex-wrap items-center gap-x-2 break-all">
                    {e.source_url && <Url href={e.source_url} />}{e.url && <Url href={e.url} />}{e.domain && <span>{e.domain}</span>}
                    {e.anchor && <span className="text-fg-muted">“{e.anchor}”</span>}{e.title && <span className="text-fg-muted">{e.title}</span>}
                    {e.links !== undefined && <span className="text-fg-muted">{num(e.links)} links</span>}{e.status && <span className="text-fg-muted">{e.status}{e.http_status ? ` (HTTP ${e.http_status})` : ""}</span>}
                    {e.source && <SourceBadge label={e.source} />}
                  </li>))}</ul>}
              </Details>
            </li>))}
        </ul>)}
      {d.domains_to_review.length > 0 && (
        <Card title="Domains to review" description="Two or more independent signals point at these domains. Open the pages before deciding anything.">
          <ul className="space-y-1 text-xs">{d.domains_to_review.map((r: any) => <li key={r.domain} className="break-words"><b>{r.domain}</b> · {num(r.links)} links · {r.signals.join(", ")}</li>)}</ul>
        </Card>)}
    </div>
  );
}

/** Internal links from the crawler, shown apart from backlinks. */
export function InternalLinks({ siteId }: { siteId: number }) {
  const q = useQuery<any>({ queryKey: ["backlinks", siteId, "internal"], queryFn: () => api.get(`/sites/${siteId}/backlink-intel/internal`) });
  if (q.isLoading) return <Card><Spinner /></Card>;
  if (q.error) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  const d = q.data;
  if (!d.available) return <Card><EmptyState title="No crawl yet" description={<>{d.reason} <Link className="underline" to="/crawler">Open the crawler</Link></>} /></Card>;
  return (
    <div className="space-y-3" data-testid="internal-links">
      <Notice tone="info"><span className="inline-flex flex-wrap items-center gap-1.5"><SourceBadge label="Crawler detected" /> {d.note}</span></Notice>
      <div className="grid grid-cols-2 gap-2 md:grid-cols-4 text-xs">
        <div className="rounded-lg border border-line bg-surface p-2.5"><p className="text-fg-muted">Internal links</p><p className="text-lg font-semibold tabular-nums">{num(d.internal_links)}</p></div>
        <div className="rounded-lg border border-line bg-surface p-2.5"><p className="text-fg-muted">HTML pages</p><p className="text-lg font-semibold tabular-nums">{num(d.html_pages)}</p></div>
        <div className="rounded-lg border border-line bg-surface p-2.5"><p className="text-fg-muted">Broken internal links</p><p className="text-lg font-semibold tabular-nums">{num(d.broken_internal)}</p></div>
        <div className="rounded-lg border border-line bg-surface p-2.5"><p className="text-fg-muted">Orphan pages</p>
          <p className="text-lg font-semibold tabular-nums">{d.orphans_detectable ? num(d.orphan_pages.length) : "Not detectable"}</p></div>
      </div>
      {!d.orphans_detectable && <p className="text-[11px] text-fg-subtle">Orphan pages are only detectable when the crawl also read the sitemap (pages listed there but linked from nowhere).</p>}
      <div className="grid gap-3 lg:grid-cols-2">
        <Card title="Broken internal links" description={`Crawl #${d.crawl_id}`}>
          {d.broken_examples.length === 0 ? <p className="text-xs text-fg-muted">None found.</p> : <>
            {/* one entry per broken link: the URL on its own line, then status and the page that links to it */}
            <ul className="divide-y divide-line text-xs" data-testid="broken-internal">{d.broken_examples.slice(0, 20).map((b: any, i: number) => (
              <li key={i} className="min-w-0 py-1.5 first:pt-0 last:pb-0">
                <div className="break-all"><Url href={b.target_url} /></div>
                <div className="mt-0.5 flex min-w-0 gap-1 text-fg-muted"><span className="shrink-0 whitespace-nowrap font-medium">HTTP {b.status ?? "error"}</span><span className="shrink-0">· from</span><span className="min-w-0 break-all">{b.source_url}</span></div>
              </li>))}</ul>
            {d.broken_internal > Math.min(20, d.broken_examples.length) && <p className="mt-2 text-[11px] text-fg-subtle">Showing {Math.min(20, d.broken_examples.length)} of {num(d.broken_internal)}. The full list is in the <Link className="underline" to="/audit">Site Audit</Link>.</p>}
          </>}
        </Card>
        <Card title="Weakly linked pages" description="Pages with a single internal link: candidates for more internal links">
          {d.weakly_linked.length === 0 ? <p className="text-xs text-fg-muted">None found.</p> : <ul className="space-y-1 text-xs">{d.weakly_linked.slice(0, 20).map((p: any) => (
            <li key={p.url} className={p.title ? "break-words" : "break-all"}><Url href={p.url} label={p.title || p.url} /></li>))}</ul>}
          <p className="mt-2 text-xs"><Link className="text-tint-700 underline dark:text-tint-300" to="/internal-links">Open Internal Linking for suggestions</Link></p>
        </Card>
      </div>
    </div>
  );
}
