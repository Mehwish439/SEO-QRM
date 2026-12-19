import { useQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, Compass } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { NA, PriorityBadge, ScoreBreakdown, int, show } from "../components/keywordResearch";
import { Badge, Card, EmptyState, ErrorBox, Notice, PageHeader, Spinner, Tabs } from "../components/ui";
import { TrendsIntel } from "../components/trendsIntel";
import { api } from "../lib/api";
import { useSite } from "../lib/context";

const STATUS_TONE: Record<string, string> = { available: "green", configured: "green", "not set": "gray", "not connected": "amber", "no data": "amber",
  "not run": "amber", "not built": "amber", unavailable: "red", error: "red", not_configured: "gray", "unavailable for this market": "amber" };
const day = (v?: string | null) => (v ? String(v).slice(0, 16).replace("T", " ") : NA);
const pct = (v?: number | null) => (v === null || v === undefined ? NA : `${(v * 100).toFixed(1)}%`);

/** Where the property is seen in Google: countries and devices from Search Console (whole-property data only). */
export function Audience({ a, market }: { a: any; market: string }) {
  if (!a) return null;
  if (!a.available) return <p className="mt-1 text-xs text-slate-500" data-testid="gsc-audience">Search Console countries and devices: {NA}. {a.reason}</p>;
  const list = (xs: any[]) => xs.map((x) => `${x.key} ${pct(x.share)}`).join(" · ");
  return (
    <p className="mt-1 text-xs text-slate-500" data-testid="gsc-audience">
      Search Console impressions {a.start} to {a.end}: {market} {pct(a.market_share)}{a.market_share === null ? ` (${a.market_share_note})` : ""} · top countries {list(a.countries.slice(0, 4))} · devices {list(a.devices)}
    </p>
  );
}

/** What the research can use for this project, and when each source was last updated. */
export function DataSourceStatus({ siteId }: { siteId: number }) {
  const q = useQuery<any>({ queryKey: ["data-sources", siteId], queryFn: () => api.get(`/sites/${siteId}/data-sources`) });
  if (q.isLoading) return <Spinner label="Checking data sources…" />;
  if (q.error) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  const d = q.data;
  const rows: [string, any, string][] = [
    ["Google Search Console", d.search_console, d.search_console.data_to ? `data ${d.search_console.data_from} to ${d.search_console.data_to} · last sync ${day(d.search_console.last_sync)}` : d.search_console.reason ?? ""],
    ["Search results (SearXNG)", d.searxng, d.searxng.note],
    ["Google Ads", d.google_ads, d.google_ads.reason ?? `${d.google_ads.market} · ${d.google_ads.language} · last used ${day(d.google_ads.last_used)}`],
    ["Google Trends", d.google_trends, d.google_trends.reason ?? `last success ${day(d.google_trends.last_success)}`],
    ["Website crawl", d.crawl, `last ${day(d.crawl.last)}`],
    ["Business Profile", d.business_profile, d.business_profile.version ? `version ${d.business_profile.version} · ${day(d.business_profile.built_at)}` : "Build it on the Business Profile page."],
    ["AI provider", d.ai, d.ai.provider ? `${d.ai.provider} ${d.ai.model ?? ""}` : d.ai.reason ?? ""],
  ];
  return (
    <Card title="Data sources" description={`Market: ${d.market.label} · ${d.market.language_name}${d.market.assumed ? " (assumed: set it on Keyword Research)" : ""}`}>
      <table className="w-full text-sm" data-testid="data-sources"><tbody>{rows.map(([name, s, detail]) => (
        <tr key={name} className="border-t border-slate-100 dark:border-slate-800">
          <td className="py-1 pr-2 font-medium">{name}</td><td className="py-1 pr-2"><Badge tone={STATUS_TONE[s.status] ?? "gray"}>{s.status}</Badge></td>
          <td className="py-1 text-xs text-slate-500">{detail}</td>
        </tr>))}</tbody></table>
      <p className="mt-1 text-xs text-slate-500">Last keyword research: {day(d.keyword_research.last_run)}</p>
      <Audience a={d.search_console_audience} market={d.market.country_name} />
    </Card>
  );
}

function PlanItem({ item }: { item: any }) {
  const [open, setOpen] = useState(false);
  const perf = item.current_performance;
  return (
    <li className="border-t border-slate-100 py-2 dark:border-slate-800" data-testid="plan-item">
      <button className="flex w-full items-start gap-2 text-left" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span className="w-6 shrink-0 text-right text-sm tabular-nums text-slate-500">{item.rank}.</span>
        {open ? <ChevronDown className="mt-0.5 h-4 w-4 shrink-0" /> : <ChevronRight className="mt-0.5 h-4 w-4 shrink-0" />}
        <span className="flex-1">
          <span className="font-medium">{item.title}</span>
          <span className="mt-0.5 flex flex-wrap items-center gap-1">
            <Badge tone="indigo">{item.band_label}</Badge><PriorityBadge priority={item.priority} /><Badge title="How sure the evidence is">confidence: {item.confidence}</Badge>
            {item.intent && <Badge tone="blue" title="Search intent of the main keyword">{item.intent}{item.intent_uncertain ? " ?" : ""}</Badge>}
          </span>
        </span>
      </button>
      {open && (
        <dl className="ml-14 mt-2 grid gap-x-4 gap-y-1.5 text-sm md:grid-cols-2">
          <div><dt className="text-xs text-slate-500">Target page</dt><dd className="break-all">{item.target_page}</dd></div>
          <div><dt className="text-xs text-slate-500">Keywords</dt><dd>{item.keywords.join(", ")}</dd></div>
          <div className="md:col-span-2"><dt className="text-xs text-slate-500">Problem</dt><dd>{item.problem}</dd></div>
          <div className="md:col-span-2"><dt className="text-xs text-slate-500">Recommended action</dt><dd>{item.action}</dd></div>
          <div><dt className="text-xs text-slate-500">Why it matters</dt><dd>{item.why_it_matters}</dd></div>
          <div><dt className="text-xs text-slate-500">Expected benefit</dt><dd>{item.expected_benefit}</dd></div>
          <div><dt className="text-xs text-slate-500">Current performance</dt><dd>{perf ? `${int(perf.clicks)} clicks · ${int(perf.impressions)} impressions · CTR ${pct(perf.ctr)} · position ${show(perf.position)} (${perf.source}${perf.period ? `, ${perf.period}` : ""})` : item.current_performance_note ?? NA}</dd></div>
          <div><dt className="text-xs text-slate-500">Difficulty (effort)</dt><dd>{item.difficulty}</dd></div>
          <div><dt className="text-xs text-slate-500">Evidence</dt><dd>{item.evidence_source.join(", ")}</dd></div>
          <div><dt className="text-xs text-slate-500">How to measure</dt><dd>{item.measurement}</dd></div>
          {item.score_detail?.components && <div className="md:col-span-2"><dt className="text-xs text-slate-500">Opportunity score {item.score}/100 for “{item.keyword}”</dt><dd><ScoreBreakdown detail={item.score_detail} /></dd></div>}
        </dl>
      )}
    </li>
  );
}

function Opportunities({ cats }: { cats: Record<string, any> }) {
  const keys = Object.keys(cats);
  const [pick, setPick] = useState(keys[0]);
  const c = cats[pick];
  return (
    <Card title="Keyword opportunities">
      <div className="mb-2 flex flex-wrap gap-1">{keys.map((k) => (
        <button key={k} onClick={() => setPick(k)} aria-pressed={pick === k}
          className={`rounded-md border px-2 py-1 text-xs ${pick === k ? "border-brand-500 bg-brand-50 dark:bg-brand-950" : "border-slate-200 dark:border-slate-700"}`}>
          {cats[k].label} <b>{cats[k].available ? cats[k].total : NA}</b></button>))}</div>
      {c && <p className="mb-2 text-xs text-slate-500">{c.explain}</p>}
      {c && !c.available && <Notice tone="warn">{c.reason}</Notice>}
      {c?.available && (c.items.length === 0 ? <p className="text-sm text-slate-500">Nothing in this category.</p> :
        <div className="overflow-x-auto"><table className="w-full text-left text-sm" data-testid="opportunities">
          <thead className="text-xs text-slate-500"><tr><th className="p-1.5">Keyword</th><th className="p-1.5">Intent</th><th className="p-1.5">Your page</th><th className="p-1.5">Clicks</th>
            <th className="p-1.5">Impressions</th><th className="p-1.5">Position</th><th className="p-1.5">Monthly searches</th><th className="p-1.5">Why</th></tr></thead>
          <tbody>{c.items.map((i: any) => (
            <tr key={i.keyword} className="border-t border-slate-100 dark:border-slate-800">
              <td className="p-1.5 font-medium">{i.keyword}</td><td className="p-1.5 text-xs">{show(i.intent)}{i.intent_uncertain ? " ?" : ""}</td>
              <td className="max-w-xs break-all p-1.5 text-xs">{show(i.page)}</td><td className="p-1.5">{show(i.clicks, int)}</td><td className="p-1.5">{show(i.impressions, int)}</td>
              <td className="p-1.5">{show(i.position)}</td><td className="p-1.5">{show(i.volume, int)}</td><td className="p-1.5 text-xs">{i.reason}</td>
            </tr>))}</tbody></table></div>)}
    </Card>
  );
}

export default function SeoStrategy() {
  const { site } = useSite();
  const [tab, setTab] = useState<"plan" | "opportunities">("plan");
  const q = useQuery<any>({ queryKey: ["seo-strategy", site?.id], enabled: !!site, queryFn: () => api.get(`/sites/${site!.id}/seo-strategy`) });
  if (!site) return <EmptyState title="Add a website first" description="Add your website under Sites, crawl it and run keyword research." />;
  const d = q.data;
  return (
    <>
      <PageHeader icon={<Compass />} title="SEO Strategy" description="One ranked plan from your keyword research · suggestions only: nothing here changes your website" />
      <div className="space-y-3">
        <DataSourceStatus siteId={site.id} />
        <TrendsIntel key={site.id} siteId={site.id} />
        {q.isLoading && <Spinner />}
        {q.error && <ErrorBox error={q.error} onRetry={() => q.refetch()} />}
        {d && !d.available && <EmptyState title="No strategy yet" description={d.reason} action={<Link className="underline" to="/ai-keywords">Open Keyword Research</Link>} />}
        {d?.available && <>
          <p className="text-xs text-slate-500">From keyword research of {day(d.created_at)} · {d.market?.label} · {d.market?.language_name}{d.scope?.rule ? ` · ${d.scope.rule}` : ""}. {d.note}</p>
          <Tabs value={tab} onChange={setTab} tabs={[{ id: "plan", label: "Ranked plan", count: d.strategy.length },
            { id: "opportunities", label: "Keyword opportunities", count: null }]} />
          {tab === "plan" && <Card title="What to do, in order" description={d.score_note}>
            {d.strategy.length === 0 ? <p className="text-sm text-slate-500">No actions with enough evidence yet. Connect Search Console or Google Ads, or build the Business Profile, then run keyword research again.</p> :
              <ol>{d.strategy.map((i: any) => <PlanItem key={`${i.band}-${i.rank}`} item={i} />)}</ol>}
          </Card>}
          {tab === "opportunities" && <Opportunities cats={d.opportunities} />}
          {d.warnings?.length > 0 && <Card title="Limits of this research"><ul className="list-disc pl-5 text-sm">{d.warnings.map((w: string) => <li key={w}>{w}</li>)}</ul></Card>}
        </>}
      </div>
    </>
  );
}
