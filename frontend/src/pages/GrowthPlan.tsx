import { Rocket as RocketIcon } from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bot, FileSearch, RefreshCw, Wand2 } from "lucide-react";
import { type ReactNode, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip as RTooltip, XAxis, YAxis } from "recharts";
import { AiText, Badge, Button, Card, Checkbox, Details, EmptyState, ErrorBox, Input, Notice, PageHeader, Select, Spinner, StatStrip, Url } from "../components/ui";
import { api } from "../lib/api";
import { useSite } from "../lib/context";
import type { HealthSummary } from "../lib/scoring";

export interface PlanItem {
  id: string; section: string; title: string; url: string | null; priority: "high" | "medium" | "low"; reason: string; evidence: string[]; steps: string[];
  effort: string; status: string; category: string; page_report?: string; classification?: string; classification_label?: string; gap_id?: string | null;
  primary_keyword?: string; related_keywords?: string[]; intent?: string; slug?: string; topic?: string; closest_page?: string | null; offered_evidence?: string[];
  performance?: { impressions: number; clicks: number; ctr: number | null; position: number | null }; keyword_variations?: string[]; recommendation_ids?: number[];
}
interface QueryRow { query: string; intent: string; impressions: number; clicks: number; ctr: number | null; position: number | null; ranking_url: string | null;
  ranking_url_label: string | null; current_title: string | null; current_h1: string | null; cannibalised: boolean; pages: { page: string; impressions: number; position: number | null }[] }
interface Task { id?: string; kind?: string; window: string; title: string; url: string | null; keyword?: string | null; priority: string; effort: string; owner: string; instructions: string[];
  dependencies: string[]; completion: string; expected_benefit?: string; success_measure?: string; score?: number; why_now?: string; quick_win?: boolean; before_next?: string; moved_from?: string; trend_evidence?: any }
export interface Plan {
  cards: Record<string, number | null>; health?: HealthSummary | null; strategy?: { overview: any; stage2: any; safety: string }; executive_summary: string[]; data_notes: string[]; generated_for: { search_console: { start: string; end: string } | null };
  sections: {
    technical: { items: PlanItem[]; broken_links: { source_page: string; destination: string; anchor: string; status: string | number; internal: boolean; fix: string; verification: string }[] };
    search_console: { queries: QueryRow[]; cannibalised: QueryRow[]; note: string };
    existing_pages: { items: PlanItem[] }; new_pages: { items: PlanItem[] }; content: { queries: QueryRow[]; note: string };
    competitors: { items: { id: string; competitor: string; competitor_url: string | null; page_type: string; topic: string; closest_page: string | null; similarity: number | null;
      missing: string; offers_service: string; classification: string; action: string }[]; note: string };
    internal_linking: { weak_pages: { page: string; inlinks: number; impressions: number; reason: string; suggestions: { source_url: string; anchor: string; placement: string; destination: string }[] }[];
      broken_internal: unknown[]; navigation: { page: string; depth: number; impressions: number; suggestion: string }[] };
    conversion: { items: { page: string; current_cta: string[] | null; recommended_cta: string | null; destination: string; placement: string; reason: string; notes: string[] }[]; note: string };
    analytics?: { available: boolean; reason?: string; items: PlanItem[]; source?: string; period?: { start: string; end: string }; organic_sessions?: number;
      previous_organic_sessions?: number | null; site_engagement_rate?: number | null; key_events_configured?: string[] | null; note?: string };
    roadmap: { tasks: Task[]; backlog?: Task[]; capacity_per_window?: number; note?: string };
    clusters?: { items: any[]; note: string }; content_strategy?: { items: any[]; note: string }; ctr?: { items: any[]; note: string }; competitor_strategy?: any; trends?: any;
    serp?: { items: { id: number; title: string; url: string; priority: string; status: string; why: string; change: string; keyword: string | null; source: string | null }[]; note: string };
    tracking: { period: { start: string; end: string } | null; current: { impressions: number; clicks: number; ctr: number | null } | null;
      previous: { impressions: number; clicks: number; ctr: number | null } | null; changes_by_status: Record<string, number>;
      measurements: { change_id: number; url: string; element: string; window_days: number; verdict: string; status: string }[]; note: string; baseline?: any };
  };
}

const NAV: [string, string][] = [["summary", "Executive summary"], ["ai-recs", "AI recommendations"], ["clusters", "Topic clusters"], ["technical", "Website health"], ["search", "Search Console"], ["existing", "Existing pages"],
  ["strategy", "Content strategy"], ["trends", "Google Trends"], ["new", "New pages"], ["content", "Content & keywords"], ["competitors", "Competitors"], ["links", "Internal linking"], ["analytics", "Visitor behaviour"], ["serp", "SERP suggestions"], ["conversion", "Conversion"],
  ["roadmap", "30/60/90 roadmap"], ["tracking", "Tracking"]];
const CONF_TONE: Record<string, string> = { high: "green", medium: "amber", low: "gray" };
const urlPath = (u?: string | null) => (u ? u.replace(/^https?:\/\/[^/]+/, "") || "/" : NA);
const PRIO_TONE: Record<string, string> = { high: "red", medium: "amber", low: "gray" };
const STATUS_TONE: Record<string, string> = { pending: "gray", in_progress: "blue", applied: "amber", verified: "green", rejected: "red" };
const NEW_TONE: Record<string, string> = { missing_service_page: "red", location_landing_page: "amber", supporting_article: "blue", portfolio_case_study: "purple",
  existing_page_improvement: "green", not_relevant: "gray" };
const COMP_LABEL: Record<string, string> = { missing_service: "Missing service (not on your site)", missing_service_page: "Missing service page", weak_existing_page: "Weak existing page",
  missing_supporting_article: "Missing supporting article", competitor_advantage: "Competitor advantage", no_relevant_opportunity: "No relevant opportunity" };
const NA = "Not available";
const n = (v: number | null | undefined, d = 0) => (v == null ? NA : v.toLocaleString(undefined, { maximumFractionDigits: d }));

function Section({ id, title, description, children }: { id: string; title: string; description?: ReactNode; children: ReactNode }) {
  return <section id={`gp-${id}`} className="scroll-mt-20"><Card title={title} description={description}>{children}</Card></section>;
}

export function ItemCard({ item, action }: { item: PlanItem; action?: ReactNode }) {
  return (
    <li className="rounded-lg border border-line p-3 text-sm">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1"><div className="font-medium">{item.title}</div>{item.url && <div className="truncate text-xs"><Url href={item.url} /></div>}</div>
        <div className="flex shrink-0 flex-wrap items-center gap-1">
          {item.classification_label && <Badge tone={NEW_TONE[item.classification ?? ""] ?? "gray"}>{item.classification_label}</Badge>}
          <Badge tone={PRIO_TONE[item.priority]}>{item.priority} priority</Badge><Badge>effort {item.effort}</Badge>
          <Badge tone={STATUS_TONE[item.status] ?? "gray"}>{item.status.replace("_", " ")}</Badge></div>
      </div>
      <p className="mt-1 text-fg-muted">{item.reason}</p>
      <Details className="mt-1" summary="Evidence and exact steps">
        <div className="grid gap-3 md:grid-cols-2">
          <div><div className="text-xs font-medium uppercase text-fg-muted">Evidence (measured)</div><ul className="mt-1 list-disc space-y-0.5 pl-5 text-xs">{item.evidence.map((e, i) => <li key={i} className="break-words">{e}</li>)}</ul></div>
          <div><div className="text-xs font-medium uppercase text-fg-muted">What to do</div><ol className="mt-1 list-decimal space-y-0.5 pl-5 text-xs">{item.steps.map((s, i) => <li key={i}>{s}</li>)}</ol></div>
        </div>
        {!!item.keyword_variations?.length && <p className="mt-2 text-xs text-fg-muted">Keyword variations grouped here: {item.keyword_variations.join(", ")}</p>}
        <PlanDetails item={item as any} />
      </Details>
      {action && <div className="mt-2 flex flex-wrap gap-2">{action}</div>}
    </li>
  );
}

/** Stage 3 details of a technical task or an existing-page plan (only the fields the item has). */
function PlanDetails({ item }: { item: any }) {
  if (!item.business_impact && !item.primary_keyword && !item.assessment) return null;
  return (
    <dl className="mt-2 grid gap-x-4 gap-y-1 text-xs md:grid-cols-2" data-testid="plan-details">
      {item.certainty && <div><dt className="text-fg-muted">Certainty</dt><dd>{item.certainty}</dd></div>}
      {item.business_impact && <div><dt className="text-fg-muted">Business impact</dt><dd>{item.business_impact}</dd></div>}
      {item.verification && <div className="md:col-span-2"><dt className="text-fg-muted">How to verify</dt><dd>{item.verification}</dd></div>}
      {item.primary_keyword && <div><dt className="text-fg-muted">Main search</dt><dd>{item.primary_keyword}</dd></div>}
      {!!item.supporting_keywords?.length && <div><dt className="text-fg-muted">Supporting searches</dt><dd>{item.supporting_keywords.join(", ")}</dd></div>}
      {item.assessment && <div className="md:col-span-2"><dt className="text-fg-muted">Current page</dt><dd>
        Title {item.assessment.title_length} chars · meta {item.assessment.meta_description_length || "none"} · H1 {item.assessment.h1 ?? "none"} · {item.assessment.h2_count} H2 · {n(item.assessment.word_count)} words · {item.assessment.internal_links_in} internal links in · {item.assessment.images_missing_alt} images without alt · schema {item.assessment.schema_types?.join(", ") || "none"} · {item.assessment.calls_to_action} calls to action</dd></div>}
      {!!item.problems?.length && <div className="md:col-span-2"><dt className="text-fg-muted">Problems found</dt><dd><ul className="list-disc pl-4">{item.problems.map((x: string) => <li key={x}>{x}</li>)}</ul></dd></div>}
      {item.recommended_headings && <div><dt className="text-fg-muted">Heading structure</dt><dd>H1: {item.recommended_headings.h1 ?? NA}<ul className="list-disc pl-4">{item.recommended_headings.h2.map((x: string) => <li key={x}>H2: {x}</li>)}</ul></dd></div>}
      {!!item.content_additions?.length && <div><dt className="text-fg-muted">Content to add</dt><dd><ul className="list-disc pl-4">{item.content_additions.map((x: string) => <li key={x}>{x}</li>)}</ul></dd></div>}
      {!!item.link_suggestions?.length && <div className="md:col-span-2"><dt className="text-fg-muted">Internal links to add</dt><dd>{item.link_suggestions.map((l: any) => `${urlPath(l.source_url)} → “${l.anchor}”`).join(" · ")}</dd></div>}
      {item.expected_benefit && <div><dt className="text-fg-muted">Expected benefit</dt><dd>{item.expected_benefit}</dd></div>}
      {item.measurement && <div><dt className="text-fg-muted">How to measure</dt><dd>{item.measurement}</dd></div>}
      {item.confidence && <div><dt className="text-fg-muted">Confidence</dt><dd><Badge tone={CONF_TONE[item.confidence] ?? "gray"}>{item.confidence}</Badge></dd></div>}
    </dl>
  );
}

function BriefPanel({ siteId, brief }: { siteId: number; brief: any }) {
  const ai = useMutation({ mutationFn: () => api.post<any>(`/sites/${siteId}/growth-plan/briefs/${encodeURIComponent(brief.id)}/ai`, {}) });
  const md = useMutation({ mutationFn: () => api.get<{ markdown: string }>(`/sites/${siteId}/growth-plan/briefs/${encodeURIComponent(brief.id)}`),
    onSuccess: (r) => { void navigator.clipboard?.writeText(r.markdown); } });
  return (
    <div className="space-y-1 text-xs" data-testid="brief">
      <p><b>H1:</b> {brief.h1} · <b>Objective:</b> {brief.objective}</p>
      <p><b>Audience:</b> {brief.target_audience.join("; ")}</p>
      <div><b>Outline:</b>{brief.outline.length ? <ul className="list-disc pl-4">{brief.outline.map((o: any) => <li key={o.h2}>{o.h2}{o.h3.length ? `: ${o.h3.join(" · ")}` : ""}</li>)}</ul> : <span> {brief.outline_note}</span>}</div>
      <p><b>Questions:</b> {brief.questions.length ? brief.questions.join(" · ") : brief.questions_note}</p>
      <p><b>Internal links:</b> {brief.internal_links.map((l: any) => `${l.from === "this page" ? "this page" : urlPath(l.from)} → ${l.to === "this page" ? "this page" : urlPath(l.to)} (“${l.anchor}”)`).join(" · ") || NA}</p>
      <p><b>CTA:</b> {brief.cta.text} → {brief.cta.destination}</p>
      <p><b>Competitor research:</b> {brief.competitor_insights.join(" · ")}</p>
      {brief.facts_to_confirm.length > 0 && <Notice tone="warn">{brief.facts_to_confirm.join(" ")}</Notice>}
      <div className="flex flex-wrap gap-2 pt-1">
        <Button size="sm" loading={md.isPending} onClick={() => md.mutate()}>Copy brief (Markdown)</Button>
        <Button size="sm" icon={<Bot className="h-3.5 w-3.5" />} loading={ai.isPending} onClick={() => ai.mutate()}>Suggest headings with AI</Button>
        {md.data && <span className="self-center text-emerald-700 dark:text-emerald-400">Copied.</span>}
      </div>
      {ai.error && <ErrorBox error={ai.error} />}
      {ai.data && <div className="rounded-md border border-purple-200 p-2 dark:border-purple-900" data-testid="ai-brief">
        <div className="text-fg-muted">AI suggestion · {ai.data.provider} · {ai.data.model} · {ai.data.prompt_version}. {ai.data.note}</div>
        <ul className="list-disc pl-4">{ai.data.outline.map((o: any) => <li key={o.h2}>{o.h2}{o.h3.length ? `: ${o.h3.join(" · ")}` : ""}</li>)}</ul>
        {ai.data.questions.length > 0 && <p>Questions: {ai.data.questions.join(" · ")}</p>}
      </div>}
    </div>
  );
}

function QueryTable({ rows }: { rows: QueryRow[] }) {
  return <div className="overflow-x-auto"><table className="w-full text-left text-xs">
    <thead className="text-fg-muted"><tr><th className="p-1.5">Query</th><th className="p-1.5">Ranking page (exact)</th><th className="p-1.5">Intent</th><th className="p-1.5 text-right">Impr.</th>
      <th className="p-1.5 text-right">Clicks</th><th className="p-1.5 text-right">CTR</th><th className="p-1.5 text-right">Pos.</th><th className="p-1.5">Current title / H1</th></tr></thead>
    <tbody>{rows.map((q) => <tr key={q.query} className="border-t border-line align-top">
      <td className="p-1.5 font-medium">{q.query}{q.cannibalised && <div><Badge tone="purple" title={q.pages.map((p) => `${p.page} (${p.impressions})`).join("\n")}>{q.pages.length} pages compete</Badge></div>}</td>
      <td className="max-w-[16rem] p-1.5">{q.ranking_url ? <Link className="text-brand-700 hover:underline dark:text-brand-300" to={`/page-report?url=${encodeURIComponent(q.ranking_url)}`}>{q.ranking_url.replace(/^https?:\/\/[^/]+/, "") || "/"}</Link> : q.ranking_url_label}</td>
      <td className="p-1.5">{q.intent}</td><td className="p-1.5 text-right">{n(q.impressions)}</td><td className="p-1.5 text-right">{n(q.clicks)}</td>
      <td className="p-1.5 text-right">{q.ctr != null ? `${q.ctr}%` : NA}</td><td className="p-1.5 text-right">{n(q.position, 1)}</td>
      <td className="max-w-xs p-1.5 text-fg-muted">{q.current_title ?? NA}<div className="text-fg-muted">H1: {q.current_h1 ?? NA}</div></td></tr>)}</tbody></table></div>;
}

function DraftNewPage({ siteId, item }: { siteId: number; item: PlanItem }) {
  const m = useMutation({ mutationFn: () => item.gap_id
    ? api.post<{ change: { id: number } }>(`/sites/${siteId}/competitors/gaps/${item.gap_id}/draft`, {})
    : api.post<{ change: { id: number } }>(`/sites/${siteId}/growth-plan/new-page-draft`, { topic: item.topic ?? item.title, keywords: item.related_keywords ?? [], url: item.url, intent: item.intent }) });
  return <>
    <Button size="sm" variant="primary" icon={<Wand2 className="h-3.5 w-3.5" />} loading={m.isPending} onClick={() => m.mutate()}>Generate full draft (AI)</Button>
    {m.data && <span className="text-xs text-emerald-700 dark:text-emerald-400">Saved as suggested change #{m.data.change.id} (not published). <Link className="underline" to="/changes">Review it</Link></span>}
    {m.error && <div className="w-full"><ErrorBox error={m.error} /></div>}
  </>;
}

function fmtMetric(m: any) {
  return m ? `${n(m.impressions)} impr. · ${n(m.clicks)} clicks · CTR ${m.ctr == null ? NA : `${m.ctr}%`} · pos. ${n(m.position, 1)}` : NA;
}

function Baseline({ siteId, b, onDone }: { siteId: number; b: any; onDone: () => void }) {
  const rec = useMutation({ mutationFn: () => api.post<any>(`/sites/${siteId}/growth-plan/baseline`, {}), onSuccess: onDone });
  if (!b) return null;
  return (
    <div className="mt-3 text-xs" data-testid="baseline">
      <div className="flex flex-wrap items-center gap-2">
        <span>{b.recorded ? `Baseline recorded ${String(b.recorded_at).slice(0, 16).replace("T", " ")} (${b.baseline_period?.start} – ${b.baseline_period?.end}).` : b.note}</span>
        <Button size="sm" loading={rec.isPending} onClick={() => rec.mutate()}>{b.recorded ? "Record a new baseline" : "Record baseline"}</Button>
      </div>
      {rec.error && <ErrorBox error={rec.error} />}
      {b.missing_metrics?.length > 0 && <p className="mt-1 text-fg-muted">Missing: {b.missing_metrics.join("; ")}.</p>}
      {b.recorded && b.items.length > 0 && <div className="mt-2 overflow-x-auto"><table className="w-full text-left"><thead className="text-fg-muted"><tr><th className="p-1.5">Task</th><th className="p-1.5">Target</th>
        <th className="p-1.5">Baseline (page)</th><th className="p-1.5">Now (page)</th><th className="p-1.5">Change</th></tr></thead>
        <tbody>{b.items.map((i: any) => <tr key={i.task_id} className="border-t border-line align-top"><td className="p-1.5">{i.title}<div className="text-fg-muted">{urlPath(i.url)}</div></td>
          <td className="p-1.5">{i.target}</td><td className="p-1.5">{fmtMetric(i.baseline?.page)}</td><td className="p-1.5">{fmtMetric(i.current?.page)}</td>
          <td className="p-1.5">{i.change?.page ? `${i.change.page.impressions >= 0 ? "+" : ""}${n(i.change.page.impressions)} impr., ${i.change.page.clicks >= 0 ? "+" : ""}${n(i.change.page.clicks)} clicks` : `${NA}${i.missing_metrics.length ? ` (${i.missing_metrics.join(", ")})` : ""}`}</td></tr>)}</tbody></table></div>}
      {b.recorded && <p className="mt-1 text-fg-muted">{b.note}</p>}
    </div>
  );
}

/** Growth Plan: one structured plan from measured data, with an optional AI narrative. */
export default function GrowthPlan() {
  const { site } = useSite();
  const qc = useQueryClient();
  const [useAi, setUseAi] = useState(false);
  const [q, setQ] = useState("");
  const [prio, setPrio] = useState("");
  const [status, setStatus] = useState("");
  const [cat, setCat] = useState("");
  const [showIrrelevant, setShowIrrelevant] = useState(false);
  const plan = useQuery({ queryKey: ["growth-plan", site?.id], enabled: !!site, queryFn: () => api.get<Plan>(`/sites/${site!.id}/growth-plan`) });
  const ai = useMutation({ mutationFn: () => api.post(`/sites/${site!.id}/strategy`, { use_ai: true }) });
  const filt = useMemo(() => (items: PlanItem[]) => items.filter((i) => (!q || `${i.url} ${i.title}`.toLowerCase().includes(q.toLowerCase()))
    && (!prio || i.priority === prio) && (!status || i.status === status) && (!cat || i.section === cat)), [q, prio, status, cat]);
  if (!site) return <EmptyState title="Add a website first" />;
  const d = plan.data;
  const s = d?.sections;
  const c = d?.cards ?? {};
  const chart = (s?.search_console.queries ?? []).slice(0, 10).map((x) => ({ query: x.query.length > 32 ? x.query.slice(0, 30) + "…" : x.query, impressions: x.impressions }));
  const newItems = filt(s?.new_pages.items ?? []).filter((i) => showIrrelevant || i.classification !== "not_relevant");
  return (
    <>
      <PageHeader icon={<RocketIcon />} title="Growth Plan" description="Page-level actions from your crawl, Search Console and competitor crawls. Nothing is published automatically."
        actions={<Button icon={<RefreshCw className="h-4 w-4" />} loading={plan.isFetching} onClick={() => qc.invalidateQueries({ queryKey: ["growth-plan", site.id] })}>Refresh</Button>} />
      {plan.isLoading && <Spinner label="Building the plan from your data…" />}
      {plan.error && <ErrorBox error={plan.error} onRetry={() => plan.refetch()} />}
      {d && s && <div className="space-y-4">
        <StatStrip items={[
          { label: d.health?.label ?? "Health score", value: c.health_score == null ? NA : `${c.health_score}/100${d.health?.status === "provisional" ? " (provisional)" : ""}`,
            tone: c.health_score == null ? undefined : c.health_score >= 80 ? "good" : c.health_score >= 60 ? "warn" : "bad",
            tooltip: d.health?.legacy ? "Legacy v1 score of a crawl made before Site Health v2" : d.health ? "Site Health v2 of the latest completed crawl" : undefined },
          { label: "Critical issues", value: n(c.critical_issues), tone: c.critical_issues ? "bad" : "good", tooltip: "High-severity technical issue types confirmed by the crawler" },
          { label: "High-priority opportunities", value: n(c.high_priority_opportunities) },
          { label: "Existing pages to improve", value: n(c.existing_pages_to_improve) },
          { label: "New page opportunities", value: n(c.new_page_opportunities), tooltip: "After the duplicate check; excludes ideas better handled on an existing page and topics your site never mentions" },
          { label: "Commercial keyword opportunities", value: n(c.commercial_keyword_opportunities), tooltip: "Buying-intent searches where you rank 4-30 (Search Console, 28 days)" },
          { label: "Pending actions", value: n(c.pending_actions), tooltip: "Open recommendations plus drafts awaiting review or publishing" },
          { label: "Organic sessions (GA4)", value: n(c.organic_sessions), tooltip: "Google Analytics 4, Organic Search landing sessions, last 28 synced days. Not available when GA4 is not connected." },
          { label: "Topic clusters", value: n(c.topic_clusters) }, { label: "New content ideas", value: n(c.content_opportunities) },
          { label: "Technical tasks", value: n(c.technical_tasks) }, { label: "Quick wins", value: n(c.quick_wins), tooltip: "Low effort, enough evidence, scored 35+" },
        ]} />
        {d.strategy && <Notice tone={d.strategy.overview.status === "complete" ? "success" : "warn"}>
          Strategy {d.strategy.overview.status}: based on {d.strategy.overview.basis}. {d.strategy.safety}
          {d.strategy.overview.limits.length > 0 && <ul className="mt-1 list-disc pl-5 text-xs">{d.strategy.overview.limits.map((x: string) => <li key={x}>{x}</li>)}</ul>}
        </Notice>}
        <nav aria-label="Plan sections" className="sticky top-0 z-10 -mx-1 flex gap-1 overflow-x-auto bg-slate-50/90 px-1 py-2 backdrop-blur dark:bg-slate-950/90">
          {NAV.map(([id, label]) => <a key={id} href={`#gp-${id}`} className="whitespace-nowrap rounded-full border border-line px-2.5 py-0.5 text-xs text-fg-muted transition-colors hover:bg-surface hover:text-fg dark:border-slate-700 dark:hover:bg-slate-800">{label}</a>)}
        </nav>
        <div className="flex flex-wrap items-center gap-2">
          <Input className="w-56" aria-label="Filter by page" placeholder="Filter by page or title" value={q} onChange={(e) => setQ(e.target.value)} />
          <Select className="!w-auto" aria-label="Category" value={cat} onChange={(e) => setCat(e.target.value)}><option value="">All categories</option><option value="technical">Technical</option><option value="existing_pages">Existing pages</option><option value="new_pages">New pages</option><option value="analytics">Visitor behaviour (GA4)</option></Select>
          <Select className="!w-auto" aria-label="Priority" value={prio} onChange={(e) => setPrio(e.target.value)}><option value="">All priorities</option><option value="high">High</option><option value="medium">Medium</option><option value="low">Low</option></Select>
          <Select className="!w-auto" aria-label="Status" value={status} onChange={(e) => setStatus(e.target.value)}><option value="">All statuses</option><option value="pending">Pending</option><option value="in_progress">In progress</option><option value="applied">Applied</option></Select>
        </div>

        <Section id="summary" title="Executive summary">
          <ul className="list-disc space-y-1 pl-5 text-sm">{d.executive_summary.map((x) => <li key={x}>{x}</li>)}</ul>
          {d.data_notes.length > 0 && <Details className="mt-2" summary={`Data that is missing or limited (${d.data_notes.length})`}><ul className="list-disc pl-5 text-xs">{d.data_notes.map((x) => <li key={x}>{x}</li>)}</ul></Details>}
          <div className="mt-3 flex flex-wrap items-center gap-2"><Checkbox label="Also write an AI narrative from this evidence (uses your AI provider)" checked={useAi} onChange={setUseAi} />
            {useAi && <Button size="sm" icon={<Bot className="h-3.5 w-3.5" />} loading={ai.isPending} onClick={() => ai.mutate()}>Write AI narrative</Button>}</div>
          {ai.error && <ErrorBox error={ai.error} />}
          {ai.data?.plan_error && <Notice tone="warn">AI narrative unavailable: {ai.data.plan_error}. The plan below is unaffected.</Notice>}
          {ai.data?.plan && <div className="mt-2 rounded-lg border border-purple-200 p-3 dark:border-purple-900"><div className="mb-1 text-xs text-fg-muted">AI narrative · {ai.data.provider} · {ai.data.model} (AI-written: check it against the measured items below)</div><AiText text={ai.data.plan} /></div>}
        </Section>

        <Section id="clusters" title="Topic clusters" description={s.clusters?.note}>
          {!s.clusters?.items.length ? <p className="text-sm text-fg-muted">Not available: needs Search Console queries or keyword research.</p> :
            <div className="overflow-x-auto"><table className="w-full text-left text-xs" data-testid="clusters"><thead className="text-fg-muted"><tr>
              <th className="p-1.5">Topic</th><th className="p-1.5">Intent</th><th className="p-1.5">Main search</th><th className="p-1.5">Pillar page</th><th className="p-1.5">Supporting pages</th>
              <th className="p-1.5">Missing content</th><th className="p-1.5 text-right">Impr.</th><th className="p-1.5 text-right">Score</th><th className="p-1.5">Relevance</th><th className="p-1.5">Confidence</th></tr></thead>
              <tbody>{s.clusters.items.map((x: any) => <tr key={x.id} className="border-t border-line align-top">
                <td className="p-1.5 font-medium">{x.main_topic}<div className="text-fg-muted">{x.kind} · {x.keyword_count} searches</div></td><td className="p-1.5">{x.intent_label}</td>
                <td className="p-1.5">{x.primary_keyword}{x.supporting_keywords.length > 0 && <div className="text-fg-muted">+ {x.supporting_keywords.slice(0, 3).join(", ")}</div>}</td>
                <td className="max-w-[14rem] p-1.5" title={x.pillar_note}>{x.pillar_page ? urlPath(x.pillar_page) : "None yet"}<div className="text-fg-muted">{x.pillar_note}</div></td>
                <td className="p-1.5">{x.supporting_pages.map(urlPath).join(", ") || "None"}</td>
                <td className="p-1.5">{x.missing_content.map((m: any) => `${m.type}: “${m.keyword}”`).join("; ") || "None"}{x.cannibalisation.length > 1 && <div><Badge tone="purple">{x.cannibalisation.length} pages compete</Badge></div>}</td>
                <td className="p-1.5 text-right">{n(x.impressions)}</td><td className="p-1.5 text-right" title={x.opportunity_score_note ?? undefined}>{x.opportunity_score ?? NA}</td>
                <td className="p-1.5" title={x.business_relevance_note}>{x.business_relevance}</td><td className="p-1.5"><Badge tone={CONF_TONE[x.confidence] ?? "gray"}>{x.confidence}</Badge></td></tr>)}</tbody></table></div>}
        </Section>

        {(!cat || cat === "technical") && <Section id="technical" title="Website health and technical SEO" description="Grouped by issue type. Only crawler-confirmed issues are labelled confirmed; blocked or timed-out URLs are never counted as broken.">
          {filt(s.technical.items).length ? <ul className="space-y-2">{filt(s.technical.items).map((i) => <ItemCard key={i.id} item={i}
            action={<Link to={`/recommendations`}><Button size="sm">Open in Recommendations</Button></Link>} />)}</ul> : <p className="text-sm text-fg-muted">No open technical issues match.</p>}
          {s.technical.broken_links.length > 0 && <Details className="mt-3" summary={`Broken links (${s.technical.broken_links.length}, confirmed by the link checker)`}>
            <div className="overflow-x-auto"><table className="w-full text-left text-xs"><thead className="text-fg-muted"><tr><th className="p-1.5">Source page</th><th className="p-1.5">Link text</th><th className="p-1.5">Destination</th><th className="p-1.5">Status</th><th className="p-1.5">Fix</th><th className="p-1.5">How to verify</th></tr></thead>
              <tbody>{s.technical.broken_links.slice(0, 100).map((b, i) => <tr key={i} className="border-t border-line align-top"><td className="p-1.5"><Url href={b.source_page} /></td>
                <td className="p-1.5">{b.anchor}</td><td className="p-1.5 break-all">{b.destination}</td><td className="p-1.5">{String(b.status)}</td><td className="p-1.5">{b.fix}</td><td className="p-1.5">{b.verification}</td></tr>)}</tbody></table></div></Details>}
        </Section>}

        <Section id="search" title="Search Console opportunities" description={d.generated_for.search_console ? `${d.generated_for.search_console.start} to ${d.generated_for.search_console.end}. ${s.search_console.note}` : "Search Console is not connected."}>
          {!s.search_console.queries.length ? <p className="text-sm text-fg-muted">Not available: no Search Console query-page data.</p> : <>
            <div className="h-64" aria-label="Impressions of the top 10 queries"><ResponsiveContainer width="100%" height="100%">
              <BarChart data={chart} layout="vertical" margin={{ left: 8, right: 16 }}><CartesianGrid horizontal={false} stroke="rgb(var(--chart-grid))" />
                <XAxis type="number" tick={{ fontSize: 11 }} /><YAxis type="category" dataKey="query" width={180} tick={{ fontSize: 11 }} />
                <RTooltip formatter={(v: number) => [v.toLocaleString(), "Impressions"]} /><Bar dataKey="impressions" fill="#4f46e5" radius={[0, 4, 4, 0]} barSize={14} /></BarChart></ResponsiveContainer></div>
            {s.search_console.cannibalised.length > 0 && <Notice tone="warn">{s.search_console.cannibalised.length} query(ies) show several of your pages with 10%+ of the impressions each (possible cannibalisation): {s.search_console.cannibalised.slice(0, 5).map((x) => x.query).join(", ")}.</Notice>}
            <Details className="mt-2" summary={`All queries (${s.search_console.queries.length})`} defaultOpen><QueryTable rows={s.search_console.queries.slice(0, 40)} /></Details></>}
        </Section>

        {(!cat || cat === "existing_pages") && <Section id="existing" title="Existing pages to improve" description="Grouped by page: keyword variations for the same page are one item. Open the page report for current vs suggested content.">
          {filt(s.existing_pages.items).length ? <ul className="space-y-2">{filt(s.existing_pages.items).map((i) => <ItemCard key={i.id} item={i} action={<>
            <Link to={`/page-report?url=${encodeURIComponent(i.url ?? "")}${i.recommendation_ids?.length ? `&rec=${i.recommendation_ids[0]}` : ""}`}>
              <Button size="sm" variant="primary" icon={<FileSearch className="h-3.5 w-3.5" />}>Open page report</Button></Link>
            {i.performance && <span className="self-center text-xs text-fg-muted">{n(i.performance.impressions)} impressions · {n(i.performance.clicks)} clicks · position {n(i.performance.position, 1)}</span>}</>} />)}</ul>
            : <p className="text-sm text-fg-muted">No page matches, or no Search Console data to find them.</p>}
        </Section>}

        {(!cat || cat === "new_pages") && <Section id="strategy" title="Content strategy" description={s.content_strategy?.note}>
          {!s.content_strategy?.items.length ? <p className="text-sm text-fg-muted">No new content is needed on the evidence: improve the existing pages above first.</p> :
            <ul className="space-y-2" data-testid="content-strategy">{s.content_strategy.items.filter((x: any) => (!q || `${x.url} ${x.title}`.toLowerCase().includes(q.toLowerCase())) && (!prio || x.priority === prio)).map((x: any) =>
              <li key={x.id} className="rounded-lg border border-line p-2 text-xs">
                <div className="flex flex-wrap items-start justify-between gap-2"><span className="font-medium">{x.title}</span>
                  <span className="flex flex-wrap gap-1"><Badge tone="indigo">{x.content_type}</Badge><Badge tone={PRIO_TONE[x.priority] ?? "gray"}>{x.priority}</Badge>
                    <Badge tone={CONF_TONE[x.confidence] ?? "gray"}>confidence {x.confidence ?? NA}</Badge><Badge>score {x.opportunity_score ?? NA}</Badge></span></div>
                <div className="text-fg-muted">{x.url ?? NA} · “{x.primary_keyword}” · {x.search_intent ?? NA}{x.cluster ? ` · topic ${x.cluster}` : ""} · effort {x.effort}</div>
                <Details summary="Writer brief"><BriefPanel siteId={site.id} brief={x.brief} /></Details>
              </li>)}</ul>}
        </Section>}

        {!cat && s.trends && <Section id="trends" title="Google Trends" description={s.trends.note}>
          {s.trends.items.length === 0 ? <p className="text-sm text-fg-muted" data-testid="gp-no-trends">No trending search in {s.trends.country} currently relates to this business. Trends are one signal: popularity alone never creates a task.</p> :
            <div className="overflow-x-auto"><table className="w-full text-left text-xs" data-testid="gp-trends"><thead className="text-fg-muted"><tr><th className="p-1.5">Trending search</th>
              <th className="p-1.5">Traffic</th><th className="p-1.5">Action</th><th className="p-1.5">When</th><th className="p-1.5">Why</th></tr></thead>
              <tbody>{s.trends.items.map((t: any) => <tr key={t.term} className="border-t border-line align-top"><td className="p-1.5 font-medium">{t.term}</td>
                <td className="p-1.5">{t.traffic ?? NA}</td><td className="p-1.5">{t.action}{t.in_roadmap && <div className="text-fg-muted">linked to a roadmap task</div>}</td>
                <td className="p-1.5">{t.suggested_window ? `days ${t.suggested_window}` : NA}</td><td className="max-w-md p-1.5">{t.why} <span className="text-fg-subtle">({t.method}, confidence {t.confidence})</span></td></tr>)}</tbody></table></div>}
          <p className="mt-1 text-[11px] text-fg-muted">{s.trends.source}. {s.trends.limits} {s.trends.seasonality}</p>
        </Section>}

        {(!cat || cat === "new_pages") && <Section id="new" title="New pages worth creating" description="Each idea was checked against your existing pages (titles, headings, text) before being listed. A competitor having a page is never enough on its own.">
          <Checkbox label="Show ideas marked not relevant" checked={showIrrelevant} onChange={setShowIrrelevant} />
          {newItems.length ? <ul className="mt-2 space-y-2">{newItems.map((i) => <ItemCard key={i.id} item={i} action={
            i.classification === "existing_page_improvement" && i.closest_page
              ? <Link to={`/page-report?url=${encodeURIComponent(i.closest_page)}`}><Button size="sm" icon={<FileSearch className="h-3.5 w-3.5" />}>Improve {i.closest_page.replace(/^https?:\/\/[^/]+/, "")} instead</Button></Link>
              : i.classification !== "not_relevant" ? <><span className="self-center text-xs text-fg-muted">Slug {i.slug} · keyword “{i.primary_keyword}” · {i.intent}</span><DraftNewPage siteId={site.id} item={i} /></> : undefined} />)}</ul>
            : <p className="mt-2 text-sm text-fg-muted">No new page ideas pass the checks.</p>}
        </Section>}

        <Section id="content" title="Content and keyword opportunities" description={s.content.note}>
          {s.content.queries.length ? <QueryTable rows={s.content.queries} /> : <p className="text-sm text-fg-muted">Not available: needs Search Console data.</p>}
        </Section>

        <Section id="competitors" title="Competitor analysis" description={s.competitors.note}>
          {!s.competitors.items.length ? <p className="text-sm text-fg-muted">Not available: crawl at least one competitor (<Link className="underline" to="/competitors">Competitor Analysis</Link>).</p> :
            <div className="overflow-x-auto"><table className="w-full text-left text-xs"><thead className="text-fg-muted"><tr><th className="p-1.5">Competitor page</th><th className="p-1.5">Type</th><th className="p-1.5">Topic</th>
              <th className="p-1.5">Closest page of yours</th><th className="p-1.5">What is missing</th><th className="p-1.5">You offer it?</th><th className="p-1.5">Verdict and action</th></tr></thead>
              <tbody>{s.competitors.items.slice(0, 60).map((x) => <tr key={x.id} className="border-t border-line align-top">
                <td className="max-w-[14rem] p-1.5">{x.competitor}{x.competitor_url && <div className="break-all text-fg-muted">{x.competitor_url}</div>}</td><td className="p-1.5">{x.page_type}</td><td className="p-1.5">{x.topic}</td>
                <td className="p-1.5">{x.closest_page ? <><Url href={x.closest_page} />{x.similarity != null && <span className="text-fg-muted"> ({Math.round(x.similarity * 100)}%)</span>}</> : "None"}</td>
                <td className="p-1.5">{x.missing}</td><td className="p-1.5">{x.offers_service}</td>
                <td className="p-1.5"><Badge tone={x.classification === "no_relevant_opportunity" ? "gray" : x.classification === "weak_existing_page" ? "amber" : "blue"}>{COMP_LABEL[x.classification] ?? x.classification}</Badge><div className="mt-0.5">{x.action}</div></td></tr>)}</tbody></table></div>}
        </Section>

        <Section id="links" title="Internal linking" description="Only pages found by the crawl are suggested as sources and destinations. Anchors are words already on the source page.">
          {s.internal_linking.weak_pages.length ? <ul className="space-y-2">{s.internal_linking.weak_pages.map((w) => <li key={w.page} className="rounded-lg border border-line p-2 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2"><Url href={w.page} /><Link to={`/page-report?url=${encodeURIComponent(w.page)}`}><Button size="sm">Page report</Button></Link></div>
            <p className="mt-1">{w.reason}</p>
            {w.suggestions.length ? <ul className="mt-1 list-disc pl-5">{w.suggestions.map((sg) => <li key={sg.source_url}>From <Url href={sg.source_url} />: link “{sg.anchor}” in “{sg.placement}”</li>)}</ul> : <p className="mt-1 text-fg-muted">No unlinked mentions found on other pages.</p>}</li>)}</ul>
            : <p className="text-sm text-fg-muted">Every page with Search Console impressions has 3 or more internal links pointing to it.</p>}
          <p className="mt-2 text-xs text-fg-muted">{s.internal_linking.broken_internal.length} confirmed broken internal link(s): see Website health. {s.internal_linking.navigation.length ? `${s.internal_linking.navigation.length} page(s) with impressions are 4+ clicks deep.` : ""}</p>
          {s.internal_linking.navigation.length > 0 && <ul className="mt-1 list-disc pl-5 text-xs">{s.internal_linking.navigation.map((x) => <li key={x.page}><Url href={x.page} />: {x.suggestion}</li>)}</ul>}
          {!!(s.internal_linking as any).plan?.length && <div className="mt-3 overflow-x-auto"><div className="mb-1 text-sm font-medium">Linking plan (both pages exist; not linked yet)</div>
            <table className="w-full text-left text-xs" data-testid="link-plan"><thead className="text-fg-muted"><tr><th className="p-1.5">From</th><th className="p-1.5">To</th><th className="p-1.5">Anchor text</th><th className="p-1.5">Relationship and reason</th><th className="p-1.5">Confidence</th></tr></thead>
              <tbody>{(s.internal_linking as any).plan.map((l: any) => <tr key={l.id} className="border-t border-line align-top"><td className="p-1.5">{urlPath(l.source)}</td><td className="p-1.5">{urlPath(l.destination)}</td>
                <td className="p-1.5">“{l.anchor}”</td><td className="p-1.5">{l.relationship}<div className="text-fg-muted">{l.reason}</div></td><td className="p-1.5"><Badge tone={CONF_TONE[l.confidence] ?? "gray"}>{l.confidence}</Badge></td></tr>)}</tbody></table></div>}
          {!!(s.internal_linking as any).orphans?.length && <Details className="mt-2" summary={`Orphan pages (${(s.internal_linking as any).orphans.length}): in the sitemap, no internal link`}>
            <ul className="list-disc pl-5 text-xs">{(s.internal_linking as any).orphans.map((o: any) => <li key={o.page}>{urlPath(o.page)}: {o.suggestion}</li>)}</ul></Details>}
        </Section>

        {(!cat || cat === "analytics") && <Section id="analytics" title="Visitor behaviour (Google Analytics 4)"
          description={s.analytics?.available ? `${s.analytics.source}, ${s.analytics.period?.start} to ${s.analytics.period?.end}. ${s.analytics.note}` : undefined}>
          {!s.analytics?.available ? <p className="text-sm text-fg-muted">{NA}: Google Analytics 4 is {s.analytics?.reason ?? "not connected."} <Link className="underline" to="/settings">Settings → Integrations</Link></p> : <>
            <StatStrip className="mb-2" items={[
              { label: "Organic sessions", value: n(s.analytics.organic_sessions) },
              { label: "Previous 28 days", value: n(s.analytics.previous_organic_sessions) },
              { label: "Site organic engagement rate", value: s.analytics.site_engagement_rate == null ? NA : `${(s.analytics.site_engagement_rate * 100).toFixed(1)}%` },
              { label: "Key events tracked", value: s.analytics.key_events_configured == null ? NA : s.analytics.key_events_configured.length ? s.analytics.key_events_configured.join(", ") : "None marked" },
            ]} />
            {filt(s.analytics.items).length ? <ul className="space-y-2">{filt(s.analytics.items).map((i) => <ItemCard key={i.id} item={i} action={i.url ?
              <Link to={`/page-report?url=${encodeURIComponent(i.url)}`}><Button size="sm" icon={<FileSearch className="h-3.5 w-3.5" />}>Open page report</Button></Link> : undefined} />)}</ul>
              : <p className="text-sm text-fg-muted">No page stands out in the GA4 data for this period.</p>}</>}
        </Section>}

        <Section id="ai-recs" title="AI recommendations" description={(s as any).ai_recommendations?.note ?? "Written by the configured AI model from your evidence."}>
          {(s as any).ai_recommendations?.items?.length ? <ul className="space-y-2" data-testid="growth-ai-recs">{(s as any).ai_recommendations.items.map((x: any) => <li key={x.id} className="rounded-lg border border-purple-200 p-2 text-xs dark:border-purple-900">
            <div className="flex flex-wrap items-start justify-between gap-2"><span className="font-medium">{x.title}</span>
              <span className="flex gap-1"><Badge tone="purple">AI-generated · {x.provider} · {x.model}</Badge><Badge tone={PRIO_TONE[x.priority] ?? "gray"}>{x.priority}</Badge><Badge tone={STATUS_TONE[x.status] ?? "gray"}>{x.status}</Badge></span></div>
            <div className="truncate"><Url href={x.url} />{x.element ? <span className="ml-1 text-fg-muted">· {x.element}</span> : null}</div>
            <p className="mt-1"><b>Problem:</b> {x.problem}</p><p><b>Change:</b> {x.change}</p>{x.priority_reason && <p className="text-fg-muted">Why now: {x.priority_reason}</p>}</li>)}</ul>
            : <p className="text-sm text-fg-muted">None yet. Run the AI analysis on the <Link className="underline" to="/recommendations">AI Recommendations</Link> page.</p>}
        </Section>
        <Section id="serp" title="SERP suggestions" description={s.serp?.note ?? "Suggestions you add from the SERP Analyzer appear here."}>
          {s.serp?.items.length ? <ul className="space-y-2">{s.serp.items.map((x) => <li key={x.id} className="rounded-lg border border-line p-2 text-xs">
            <div className="flex flex-wrap items-start justify-between gap-2"><span className="font-medium">{x.title}</span>
              <span className="flex gap-1"><Badge tone={PRIO_TONE[x.priority] ?? "gray"}>{x.priority}</Badge><Badge tone={STATUS_TONE[x.status] ?? "gray"}>{x.status}</Badge></span></div>
            <div className="truncate"><Url href={x.url} />{x.keyword ? <span className="ml-1 text-fg-muted">· keyword “{x.keyword}”</span> : null}</div>
            <p className="mt-1"><b>Change:</b> {x.change}</p><p className="text-fg-muted">{x.why}</p></li>)}</ul>
            : <p className="text-sm text-fg-muted">None yet. In the SERP Analyzer, choose suggestions and press “Add to Growth Plan”.</p>}
        </Section>

        <Section id="conversion" title="Conversion and lead generation" description={s.conversion.note}>
          {s.conversion.items.length ? <div className="overflow-x-auto"><table className="w-full text-left text-xs"><thead className="text-fg-muted"><tr><th className="p-1.5">Page</th><th className="p-1.5">Current CTA</th>
            <th className="p-1.5">Recommended CTA</th><th className="p-1.5">Placement</th><th className="p-1.5">Reason</th></tr></thead>
            <tbody>{s.conversion.items.map((x) => <tr key={x.page} className="border-t border-line align-top"><td className="p-1.5"><Url href={x.page} /></td>
              <td className="p-1.5">{x.current_cta?.map((t) => `“${t}”`).join(", ") ?? "None found"}</td>
              <td className="p-1.5">{x.recommended_cta ? <>“{x.recommended_cta}” → <span className="break-all">{x.destination}</span></> : "Keep the current one"}</td>
              <td className="p-1.5">{x.placement}</td><td className="p-1.5">{x.reason}<ul className="mt-0.5 list-disc pl-4 text-fg-muted">{x.notes.map((t) => <li key={t}>{t}</li>)}</ul></td></tr>)}</tbody></table></div>
            : <p className="text-sm text-fg-muted">Not available: needs a crawl and pages with Search Console impressions.</p>}
        </Section>

        <Section id="roadmap" title="30 / 60 / 90-day roadmap" description={`Days 1-30: high-impact fixes. Days 31-60: content and architecture. Days 61-90: expansion and measurement. ${s.roadmap.note ?? ""}`}>
          {!!s.ctr?.items.length && <Notice tone="info">{s.ctr.items.length} page(s) rank on page one but are clicked far less than usual: {s.ctr.items.slice(0, 3).map((x: any) => urlPath(x.url)).join(", ")} (title and description rewrites are in days 1-30).</Notice>}
          <div className="grid gap-3 lg:grid-cols-3">{["1-30", "31-60", "61-90"].map((w) => <div key={w}>
            <div className="mb-1 text-sm font-medium">Days {w}</div>
            <ul className="space-y-2">{s.roadmap.tasks.filter((t) => t.window === w).map((t, i) => <li key={i} className="rounded-lg border border-line p-2 text-xs">
              <div className="flex items-start justify-between gap-2"><span className="font-medium">{t.title}</span>
                <span className="flex shrink-0 gap-1">{t.quick_win && <Badge tone="green">quick win</Badge>}{t.trend_evidence && <Badge tone="purple" title={`${t.trend_evidence.term}: ${t.trend_evidence.why}`}>trending</Badge>}<Badge tone={PRIO_TONE[t.priority]}>{t.priority}</Badge>{t.score != null && t.kind !== "review" && <Badge title="QRM priority score (estimate)">{t.score}</Badge>}</span></div>
              {t.url && <div className="truncate"><Url href={t.url} /></div>}
              {t.keyword && <div className="text-fg-muted">Search: “{t.keyword}”</div>}
              {t.why_now && <div className="text-fg-muted">{t.why_now}{t.before_next ? ` ${t.before_next}` : ""}{t.moved_from ? ` (moved from days ${t.moved_from}: capacity)` : ""}</div>}
              <Details summary="Instructions"><ol className="list-decimal pl-4">{t.instructions.map((x, j) => <li key={j}>{x}</li>)}</ol>
                <p className="mt-1"><b>Owner:</b> {t.owner} · <b>Effort:</b> {t.effort}</p>
                {t.dependencies.length > 0 && <p><b>Depends on:</b> {t.dependencies.join("; ")}</p>}
                <p><b>Done when:</b> {t.completion}</p>
                {t.expected_benefit && <p><b>Expected benefit:</b> {t.expected_benefit}</p>}
                {t.success_measure && <p><b>Success measure:</b> {t.success_measure}</p>}</Details></li>)}</ul></div>)}</div>
          {!!s.roadmap.backlog?.length && <Details className="mt-2" summary={`Backlog (${s.roadmap.backlog.length}): beyond the capacity of these 90 days`}>
            <ul className="list-disc pl-5 text-xs">{s.roadmap.backlog.map((t) => <li key={t.id}>{t.title} · {t.priority} · score {t.score}</li>)}</ul></Details>}
        </Section>

        <Section id="tracking" title="Performance tracking" description={s.tracking.note}>
          {s.tracking.current ? <StatStrip items={[
            { label: `Impressions (${s.tracking.period?.start} – ${s.tracking.period?.end})`, value: n(s.tracking.current.impressions) },
            { label: "Previous 28 days", value: s.tracking.previous ? n(s.tracking.previous.impressions) : NA },
            { label: "Clicks", value: n(s.tracking.current.clicks) }, { label: "Previous clicks", value: s.tracking.previous ? n(s.tracking.previous.clicks) : NA },
          ]} /> : <p className="text-sm text-fg-muted">Not available: no Search Console data.</p>}
          <p className="mt-2 text-xs">Drafts and changes: {Object.entries(s.tracking.changes_by_status).map(([k, v]) => `${k.replace("_", " ")} ${v}`).join(" · ") || "none yet"}. <Link className="underline" to="/optimization">Results of published changes</Link></p>
          <Baseline siteId={site.id} b={s.tracking.baseline} onDone={() => qc.invalidateQueries({ queryKey: ["growth-plan", site.id] })} />
          {s.tracking.measurements.length > 0 && <ul className="mt-1 list-disc pl-5 text-xs">{s.tracking.measurements.map((m) => <li key={`${m.change_id}-${m.window_days}`}>Change #{m.change_id} ({m.element}) {m.window_days}-day window: {m.verdict || m.status}</li>)}</ul>}
        </Section>
      </div>}
    </>
  );
}
