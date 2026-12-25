import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { useState } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip as ChartTooltip, XAxis, YAxis } from "recharts";
import { api } from "../lib/api";
import { NA, PriorityBadge, SourceBadge, int } from "./keywordResearch";
import { Badge, Button, Card, ClampText, Details, EmptyState, ErrorBox, Notice, Spinner, StatStrip } from "./ui";

const KIND: Record<string, "measured" | "estimate" | "ai" | "unavailable"> = {
  actual: "measured", calculated: "estimate", estimated: "estimate", "AI-inferred": "ai", unavailable: "unavailable",
};

/* ------------------------------------------------------------------ distribution chart: one series, counts per bucket */

type StatState = { kind: "measured" | "calculated" | "ai_inferred" | "provisional" | "unavailable" | "not_run"; label: string; reason: string | null };
const STAT_ROWS: [string, string][] = [["total_keywords", "Keywords"], ["primary", "Primary"], ["long_tail", "Long-tail"], ["local", "Local"],
  ["commercial", "Commercial"], ["rising", "Rising"], ["declining", "Declining"], ["with_volume", "With search volume"],
  ["missing_volume", "Missing search volume"], ["competitors_analyzed", "Competitors analysed"], ["content_gaps", "Content gaps"], ["high_priority", "High priority"]];
/** Headline numbers with what kind of number each is. A count whose source did not run or returned nothing shows
 *  "Not available" / "Not run" with the reason, never 0. */
export function statItems(stats: Record<string, number>, states?: Record<string, StatState> | null) {
  return STAT_ROWS.map(([key, label]) => {
    const st = states?.[key];
    const value = st?.kind === "unavailable" ? "Not available" : st?.kind === "not_run" ? "Not run"
      : st?.kind === "provisional" ? `${int(stats[key])} (provisional)` : int(stats[key]);
    const tip = st ? `${st.label}${st.reason ? `: ${st.reason}` : ""}` : undefined;
    return { label, value, tooltip: tip, tone: (st?.kind === "unavailable" || st?.kind === "not_run" ? "warn" : undefined) as "warn" | undefined };
  });
}

export function DistChart({ title, data, label }: { title: string; data: { name: string; count: number }[]; label: string }) {
  const any = data.some((d) => d.count > 0);
  return (
    <Card title={title}>
      {!any ? <p className="text-sm text-fg-muted">{NA}: no data for this chart in this report.</p> :
        <div className="h-52" role="img" aria-label={label}><ResponsiveContainer width="100%" height="100%">
          <BarChart data={data} margin={{ left: 0, right: 8, top: 8 }}>
            <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="rgb(var(--chart-grid))" />
            <XAxis dataKey="name" tick={{ fontSize: 10 }} interval={0} /><YAxis allowDecimals={false} tick={{ fontSize: 10 }} width={28} />
            <ChartTooltip formatter={(v: number) => [int(v), "keywords"]} cursor={{ fill: "rgba(148,163,184,0.15)" }} />
            <Bar dataKey="count" fill="#4f46e5" radius={[4, 4, 0, 0]} maxBarSize={48} />
          </BarChart></ResponsiveContainer></div>}
    </Card>
  );
}

export function distributions(rows: any[]) {
  const kws = rows.filter((r) => !r.off_topic);
  const count = (f: (r: any) => boolean) => kws.filter(f).length;
  const has = (v: any) => v !== null && v !== undefined;
  return {
    intent: ["transactional", "commercial", "informational", "navigational"].map((i) => ({ name: i, count: count((r) => r.intent === i) })),
    difficulty: [
      { name: "Easy 0-29", count: count((r) => has(r.difficulty) && r.difficulty < 30) },
      { name: "Medium 30-59", count: count((r) => has(r.difficulty) && r.difficulty >= 30 && r.difficulty < 60) },
      { name: "Hard 60+", count: count((r) => has(r.difficulty) && r.difficulty >= 60) },
      { name: "Not measured", count: count((r) => !has(r.difficulty)) }],
    opportunity: [0, 20, 40, 60, 80].map((lo) => ({ name: `${lo}-${lo + 19 + (lo === 80 ? 1 : 0)}`, count: count((r) => r.score >= lo && (lo === 80 ? r.score <= 100 : r.score < lo + 20)) })),
  };
}

/* ------------------------------------------------------------------ executive summary */
function List({ title, items }: { title: string; items?: string[] }) {
  if (!items?.length) return null;
  return <div><div className="text-xs font-medium uppercase text-fg-muted">{title}</div><ul className="list-disc pl-5 text-sm">{items.map((x) => <li key={x}>{x}</li>)}</ul></div>;
}

const INSIGHTS: [string, string][] = [["primary", "Most promising"], ["commercial", "High-intent (commercial)"], ["long_tail", "Valuable long-tail"],
  ["local", "Local"], ["rising", "Rising"], ["declining", "Declining"], ["low_ctr", "Impressions but low CTR"], ["monitor", "Worth monitoring"]];

export function SummaryPanel({ siteId, jobId, report }: { siteId: number; jobId: number; report: any }) {
  const qc = useQueryClient();
  const [local, setLocal] = useState<any>(null);
  const regen = useMutation({ mutationFn: () => api.post<any>(`/sites/${siteId}/keyword-research/${jobId}/summary`),
    onSuccess: (d) => { setLocal(d); qc.invalidateQueries({ queryKey: ["kwr-job", jobId] }); } });
  const s = local ?? report.executive_summary;
  const stats = s?.stats ?? report.stats;
  const button = <Button size="sm" icon={<RefreshCw className="h-3.5 w-3.5" />} loading={regen.isPending} onClick={() => regen.mutate()}>{s ? "Regenerate summary" : "Write summary"}</Button>;
  if (!s) return <Card title="AI research summary" actions={button}><p className="text-sm text-fg-muted">This report has no summary yet.</p>{regen.error && <ErrorBox error={regen.error} />}</Card>;
  return (
    <Card title={<span className="inline-flex flex-wrap items-center gap-2">AI research summary <SourceBadge kind={s.by === "AI" ? "ai" : "estimate"} />
      <span className="text-xs font-normal text-fg-muted">{s.by === "AI" ? `written by ${s.provider}` : "data only (no AI)"} · {String(s.generated_at).slice(0, 16).replace("T", " ")}</span></span>}
      actions={button}>
      <div className="space-y-3">
        {regen.error && <ErrorBox error={regen.error} />}
        {s.ai_status === "failed" && <Notice tone="warn">{s.note}</Notice>}
        {s.ai_status === "disabled" && <Notice>{s.note}</Notice>}
        <ClampText lines={3} className="rounded-lg bg-slate-50 px-3 py-2 text-sm leading-relaxed dark:bg-slate-950/40"><span data-testid="executive-paragraph">{s.executive_paragraph}</span></ClampText>
        {stats && <StatStrip items={statItems(stats, report.stat_states)} />}
        {s.recommendations?.length > 0 && <div><div className="mb-1.5 text-xs font-medium uppercase text-fg-muted">Priority recommendations</div>
          <ul className="grid gap-2 md:grid-cols-2 xl:grid-cols-3">{s.recommendations.map((r: any, i: number) => (
            <li key={i} className="rounded-lg border border-line px-3 py-2">
              <div className="flex items-start gap-2"><PriorityBadge priority={r.priority} /><span className="text-sm font-medium text-fg">{r.what}</span></div>
              {r.target && <div className="mt-1 truncate text-xs text-fg-muted" title={r.target}>Keyword: <span className="text-fg">{r.target}</span></div>}
              <Details summary="Details" className="mt-1"><dl className="space-y-1 text-xs">
                {r.why && <div><dt className="inline font-medium">Why: </dt><dd className="inline">{r.why}</dd></div>}
                {r.page && <div className="break-all"><dt className="inline font-medium">Page: </dt><dd className="inline">{r.page}</dd></div>}
                {r.benefit && <div><dt className="inline font-medium">Expected benefit: </dt><dd className="inline">{r.benefit}</dd></div>}
              </dl></Details>
            </li>))}</ul></div>}
        <Details summary="Full analysis: overview, opportunities, weaknesses, competitors, keyword insights">
        <div className="grid gap-3 lg:grid-cols-2">
          <div className="space-y-3"><div className="text-xs font-medium uppercase text-fg-muted">Overall</div><p className="text-sm">{s.overview}</p>
            <List title="Main opportunities" items={s.opportunities} /><List title="Main weaknesses" items={s.weaknesses} />
            <List title="Competitor findings" items={s.competitor_insights} /></div>
          <div className="space-y-2"><div className="text-xs font-medium uppercase text-fg-muted">Keyword insights</div>
            {INSIGHTS.filter(([k]) => s.keyword_insights?.[k]?.length).map(([k, l]) => <div key={k} className="text-sm"><b>{l}:</b>{" "}
              <span className="inline-flex flex-wrap gap-1">{s.keyword_insights[k].map((w: string) => <Badge key={w}>{w}</Badge>)}</span></div>)}
            {!INSIGHTS.some(([k]) => s.keyword_insights?.[k]?.length) && <p className="text-sm text-fg-muted">No keyword stands out with the data available.</p>}</div>
        </div>
        </Details>
        <Details summary="Data coverage and limitations">
          <ul className="list-disc pl-5 text-xs">{(s.limitations ?? []).map((x: string) => <li key={x}>{x}</li>)}</ul>
          <p className="mt-1 text-xs text-fg-muted">{s.note}</p></Details>
      </div>
    </Card>
  );
}

/* ------------------------------------------------------------------ provenance */
export function ProvenanceTable({ rows }: { rows?: any[] }) {
  if (!rows?.length) return null;
  return (
    <Card title="Where each number comes from" padded={false}>
      <div className="overflow-x-auto"><table className="w-full text-left text-xs">
        <thead className="bg-slate-50 text-slate-500 dark:bg-slate-900"><tr>{["Metric", "Source", "Type", "Retrieved", "Location / language", "Date range", "Limitation"].map((h) => <th key={h} className="p-2 font-medium">{h}</th>)}</tr></thead>
        <tbody>{rows.map((r) => <tr key={r.metric} className="border-t border-line align-top">
          <td className="p-2 font-medium">{r.metric}<div className="font-normal text-fg-muted">{r.note}</div></td><td className="p-2">{r.provider}</td>
          <td className="p-2"><SourceBadge kind={KIND[r.kind] ?? "estimate"} /> <span className="text-fg-muted">{r.kind}</span></td>
          <td className="p-2">{r.retrieved_at ? String(r.retrieved_at).slice(0, 16).replace("T", " ") : "—"}</td>
          <td className="p-2">{[r.location, r.language].filter(Boolean).join(" · ") || "—"}</td><td className="p-2">{r.date_range ?? "—"}</td>
          <td className="p-2">{r.limitation ?? "—"}</td></tr>)}</tbody>
      </table></div>
    </Card>
  );
}

/* ------------------------------------------------------------------ gaps */
export function GapsTab({ gaps }: { gaps?: any[] }) {
  const [type, setType] = useState("");
  if (!gaps) return <Notice tone="warn">This report was made before gap analysis existed. Run the research again.</Notice>;
  if (!gaps.length) return <EmptyState title="No gaps found" description="None found with current data. More sources find more gaps." />;
  const counts = Object.entries(gaps.reduce((a: Record<string, number>, g) => ({ ...a, [g.type]: (a[g.type] ?? 0) + 1 }), {})).map(([name, count]) => ({ name, count: count as number }));
  const shown = gaps.filter((g) => !type || g.type === type);
  return (
    <div className="space-y-3">
      <Card title="Gaps by type">
        <div className="h-56" role="img" aria-label="Keyword gaps by type"><ResponsiveContainer width="100%" height="100%">
          <BarChart data={counts} layout="vertical" margin={{ left: 8, right: 16 }}>
            <CartesianGrid strokeDasharray="3 3" horizontal={false} stroke="rgb(var(--chart-grid))" /><XAxis type="number" allowDecimals={false} tick={{ fontSize: 10 }} />
            <YAxis type="category" dataKey="name" width={210} tick={{ fontSize: 10 }} />
            <ChartTooltip formatter={(v: number) => [int(v), "gaps"]} cursor={{ fill: "rgba(148,163,184,0.15)" }} />
            <Bar dataKey="count" fill="#4f46e5" radius={[0, 4, 4, 0]} maxBarSize={28} />
          </BarChart></ResponsiveContainer></div>
      </Card>
      <Card padded={false}>
        <div className="flex flex-wrap items-center gap-2 p-3">
          <select className="rounded border border-line-strong bg-transparent px-2 py-1 text-sm" value={type} onChange={(e) => setType(e.target.value)} aria-label="Gap type">
            <option value="">All gap types</option>{counts.map((c) => <option key={c.name}>{c.name}</option>)}</select>
          <span className="text-xs text-fg-muted">{shown.length} shown</span>
        </div>
        <div className="overflow-x-auto"><table className="w-full text-left text-sm">
          <thead className="bg-slate-50 text-xs text-slate-500 dark:bg-slate-900"><tr>{["Keyword", "Gap", "Details", "Recommended action", "Priority", "Your page", "Evidence"].map((h) => <th key={h} className="p-2 font-medium">{h}</th>)}</tr></thead>
          <tbody>{shown.map((g, i) => <tr key={i} className="border-t border-line align-top">
            <td className="p-2 font-medium">{g.keyword}</td><td className="p-2"><Badge>{g.type}</Badge></td><td className="p-2 text-xs">{g.detail}</td>
            <td className="p-2">{g.action}</td><td className="p-2"><PriorityBadge priority={g.priority} /></td>
            <td className="break-all p-2 text-xs">{g.our_page ?? "None"}</td><td className="p-2 text-xs text-fg-muted">{g.evidence}</td></tr>)}</tbody>
        </table></div>
      </Card>
    </div>
  );
}

/* ------------------------------------------------------------------ competitor pages */
/** One page however its address was written: lower-case host without "www.", no fragment, no trailing slash. */
export function pageKey(url: string): string {
  try {
    const u = new URL(url);
    return `${u.hostname.toLowerCase().replace(/^www\./, "")}${u.pathname.replace(/\/{2,}/g, "/").replace(/\/+$/, "") || "/"}${u.search}`;
  } catch { return (url || "").toLowerCase(); }
}

/** The page-level comparison rows grouped for display: each competitor business once (by its domain, never by a similar name), each of
 * its service pages once, with every search the page was seen for and that search's own analysis. Nothing is dropped. Used for
 * reports saved before the server grouped them itself. */
export function groupComparison(rows: any[]): any[] {
  const groups = new Map<string, { competitor: string; pages: Map<string, any>; searches: Set<string> }>();
  for (const r of rows) {
    const dom = String(r.competitor ?? "").toLowerCase().replace(/^www\./, "");
    const g = groups.get(dom) ?? { competitor: dom, pages: new Map(), searches: new Set<string>() };
    groups.set(dom, g);
    const key = pageKey(r.page);
    const pg = g.pages.get(key) ?? { page: r.page, topic: r.topic, coverage: r.coverage, searches: [] as any[] };
    g.pages.set(key, pg);
    if (pg.coverage?.words == null && r.coverage?.words != null) pg.coverage = r.coverage;
    pg.searches.push({ keyword: r.keyword, position: r.position, intent: r.intent, our_page: r.our_page, our_words: r.our_words, content_gap: r.content_gap, action: r.action });
    g.searches.add(r.keyword);
  }
  const best = (p: any) => Math.min(...p.searches.map((s: any) => s.position ?? 99));
  return [...groups.values()].map((g) => {
    const pages = [...g.pages.values()].sort((a, b) => best(a) - best(b));
    return { competitor: g.competitor, pages, page_count: pages.length, search_count: g.searches.size, best_position: Math.min(...pages.map(best)) };
  }).sort((a, b) => a.best_position - b.best_position || a.competitor.localeCompare(b.competitor));
}

export function ComparisonTable({ rows, groups }: { rows?: any[]; groups?: any[] }) {
  if (!rows?.length && !groups?.length) return null;
  const list = groups?.length ? groups : groupComparison(rows ?? []);
  return (
    <Card title="Competitor pages compared with yours" padded={false}
      description="Each competitor once, with its service pages underneath. Position and title observed in results; words and headings from their fetched page">
      <div className="overflow-x-auto"><table className="w-full text-left text-xs" data-testid="competitor-page-table">
        <thead className="bg-slate-50 text-slate-500 dark:bg-slate-900"><tr>{["Their page", "Page topic", "Their coverage", "Keyword", "Intent", "Your page", "Content gap", "Recommended action"].map((h) => <th key={h} className="p-2 font-medium">{h}</th>)}</tr></thead>
        {list.map((g) => <tbody key={g.competitor} data-testid={`competitor-group-${g.competitor}`}>
          <tr className="border-t-2 border-slate-200 bg-slate-50/60 dark:border-slate-700 dark:bg-slate-900/40">
            <td colSpan={8} className="p-2"><span className="font-semibold text-fg">{g.competitor}</span>
              <span className="ml-2 text-fg-muted">{g.page_count} {g.page_count === 1 ? "page" : "service pages"} · seen in {g.search_count} {g.search_count === 1 ? "search" : "searches"}</span></td></tr>
          {g.pages.map((p: any) => p.searches.map((s: any, i: number) => <tr key={pageKey(p.page) + s.keyword} className="border-t border-line align-top" data-testid="competitor-page-row">
            {i === 0 && <>
              <td rowSpan={p.searches.length} className="break-all p-2 pl-4"><a className="text-brand-700 hover:underline" href={p.page} target="_blank" rel="noreferrer noopener">{p.page}</a></td>
              <td rowSpan={p.searches.length} className="p-2">{p.topic}</td>
              <td rowSpan={p.searches.length} className="p-2">{p.coverage?.words == null ? NA : `${int(p.coverage.words)} words, ${p.coverage.headings} headings`}</td></>}
            <td className="p-2">{s.keyword}<div className="text-fg-muted">seen at #{s.position}</div></td><td className="p-2">{s.intent ?? NA}</td>
            <td className="break-all p-2">{s.our_page ?? "None"}{s.our_words ? <div className="text-fg-muted">{int(s.our_words)} words</div> : null}</td>
            <td className="p-2">{s.content_gap}</td><td className="p-2">{s.action}</td></tr>))}
        </tbody>)}
      </table></div>
    </Card>
  );
}

/* ------------------------------------------------------------------ Settings: provider status */
const TONE: Record<string, "green" | "amber" | "gray" | "red"> = { configured: "green", available: "green", not_configured: "gray", not_available: "amber", unavailable: "red" };

export function KeywordProvidersCard() {
  const q = useQuery<any[]>({ queryKey: ["kw-providers"], queryFn: () => api.get("/keyword-research/providers") });
  return (
    <Card title="Keyword research data providers" description="Each missing source means less data, shown as “Not available”">
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} onRetry={() => q.refetch()} />}
      <ul className="grid gap-2 text-sm md:grid-cols-2 xl:grid-cols-3">{(q.data ?? []).map((p) => <li key={p.name} className="rounded-lg border border-line px-3 py-2">
        <div className="flex flex-wrap items-center gap-2"><b>{p.name}</b><Badge tone={TONE[p.status] ?? "gray"}>{String(p.status).replace("_", " ")}</Badge>{p.optional && <span className="text-xs text-fg-muted">optional</span>}</div>
        <div className="text-xs text-fg-muted">{p.provides}</div>
        <div className="line-clamp-2 break-words text-xs" title={p.detail}>{p.detail}{p.link && <> <a className="underline" href={p.link} target="_blank" rel="noreferrer noopener">Apply for access</a></>}</div>
      </li>)}</ul>
    </Card>
  );
}
