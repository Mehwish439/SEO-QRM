import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { api } from "../lib/api";
import { Badge, Button, Card, Details, ErrorBox, Notice, SkeletonRows } from "./ui";

const NA = "Not available";
const when = (v?: string | null) => (v ? String(v).slice(0, 16).replace("T", " ") : NA);
const OPP: Record<string, string> = { improve_page: "Improve a page", new_content: "New content", monitor: "Monitor", none: "No action" };
const PRIO_TONE: Record<string, string> = { high: "red", medium: "amber", low: "gray", none: "gray" };

/** Live Google Trends (Trending Now RSS) for the project's country: cached feed, relevance to this business, and what to do. */
export function TrendsIntel({ siteId }: { siteId: number }) {
  const qc = useQueryClient();
  const q = useQuery<any>({ queryKey: ["trends", siteId], queryFn: () => api.get(`/sites/${siteId}/trends`) });
  const refresh = useMutation({ mutationFn: () => api.post<any>(`/sites/${siteId}/trends/refresh`, {}), onSuccess: () => qc.invalidateQueries({ queryKey: ["trends", siteId] }) });
  if (q.isLoading) return <Card title="Google Trends"><SkeletonRows rows={4} /></Card>;
  if (q.error) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  const d = q.data;
  if (!d?.feed || !d.market || !Array.isArray(d.relevant)) return null;
  const f = d.feed;
  return (
    <Card title="Google Trends: live trending searches" description={`${d.source} · ${d.market.country} (${d.market.geo}) · from the project's market: ${d.market.source}`}
      actions={<Button size="sm" icon={<RefreshCw className="h-3.5 w-3.5" />} loading={refresh.isPending} onClick={() => refresh.mutate()}>Refresh now</Button>}>
      <p className="text-xs text-slate-500" data-testid="trends-status">
        Feed: <Badge tone={f.status === "available" ? "green" : f.status === "error" ? "red" : "gray"}>{f.status.replace("_", " ")}</Badge> · last refresh {when(f.last_success_at)} · next {when(f.next_refresh_at)}
        {" "}(every {d.settings.rss_minutes} min) · last analysis {when(d.last_analysis_at)}{d.ai ? ` · AI: ${d.ai.used ? `${d.ai.provider} ${d.ai.model}` : d.ai.reason}` : ""}
      </p>
      {f.last_error && <Notice tone="warn">Last refresh failed: {f.last_error} (retrying automatically).</Notice>}
      {refresh.error && <ErrorBox error={refresh.error} />}
      {refresh.data?.feed?.skipped && <p className="text-xs text-slate-500">{refresh.data.feed.skipped}</p>}
      <div className="mt-2 text-sm font-medium">Relevant to this business</div>
      {d.relevant.length === 0 ? <p className="text-xs text-slate-500" data-testid="no-relevant">None of the current trending searches relates to this business's services, keywords, pages or Search Console queries. Popular topics are not recommended on popularity alone.</p> :
        <div className="overflow-x-auto"><table className="w-full text-left text-xs" data-testid="relevant-trends"><thead className="text-slate-500"><tr>
          <th className="p-1.5">Trending search</th><th className="p-1.5">Traffic</th><th className="p-1.5">Published</th><th className="p-1.5">Why it matters</th><th className="p-1.5">Opportunity</th><th className="p-1.5">Priority</th></tr></thead>
          <tbody>{d.relevant.map((t: any) => <tr key={t.term} className="border-t border-slate-100 align-top dark:border-slate-800">
            <td className="p-1.5 font-medium">{t.term}{t.target_keyword && <div className="font-normal text-slate-500">target: “{t.target_keyword}”</div>}</td>
            <td className="p-1.5">{t.traffic ?? NA}</td><td className="p-1.5">{when(t.published)}</td>
            <td className="max-w-md p-1.5">{t.why}{t.page && <div className="break-all text-slate-500">{t.page}</div>}<div className="text-slate-400">{t.method === "ai" ? "checked by AI" : t.note}</div></td>
            <td className="p-1.5">{OPP[t.opportunity] ?? t.opportunity}</td>
            <td className="p-1.5"><Badge tone={PRIO_TONE[t.priority] ?? "gray"}>{t.priority}</Badge> <span className="text-slate-400">conf. {t.confidence}</span></td></tr>)}</tbody></table></div>}
      <Details summary={`Latest trending searches in ${d.market.country} (${d.latest.length})`} className="mt-2">
        {d.latest.length === 0 ? <p className="text-xs text-slate-500">No cached trends yet: the feed refreshes automatically, or use Refresh now.</p> :
          <ul className="space-y-1 text-xs" data-testid="latest-trends">{d.latest.map((t: any) => <li key={t.term}>
            <span className="font-medium">{t.term}</span> · {t.traffic ?? NA} · {when(t.published)}{t.relevant === false ? " · not relevant" : t.relevant ? " · relevant" : ""}
            {t.news?.length > 0 && <span className="text-slate-500"> · {t.news.slice(0, 2).map((n: any, i: number) => <a key={i} className="underline" href={n.url} target="_blank" rel="noreferrer">{n.source || "news"}</a>).reduce((a: any, b: any) => [a, ", ", b])}</span>}
          </li>)}</ul>}
      </Details>
      <p className="mt-2 text-[11px] text-slate-500">{d.limits} {d.keyword_interest.reason}</p>
    </Card>
  );
}
