/** Competitor Intelligence: per-service competitors in the saved market, the keyword / SERP comparison, gaps, evidence-based
 *  recommendations (verified services only) and business expansion opportunities. Everything shown comes from the backend's stored
 *  evidence; values that no source provides are shown as "Not available", never as 0. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Badge, Button, Card, ErrorBox, Input, Notice, Select, Spinner, StatStrip, Tabs, useToast } from "./ui";
import { api } from "../lib/api";
import { fmtDateTime } from "../lib/format";

type Comp = { id: number; name: string; domain: string; url: string; location: string | null; status: string; active: boolean; classification: string | null;
  by_service: { service: string; offers: string; classification: string; best_position: number | null; overridden?: boolean; serp: { query: string; position: number; url: string }[];
    site_evidence: { url: string; field: string; text: string }[] }[]; history: { checked_at: string; new_services?: string[]; average_position?: number | null }[];
  why: string | null; verified_at: string | null };
type Row = { keyword: string; service: string | null; service_verified: boolean; place: string | null; country: string; provider: string; observed_at: string | null;
  previous_observed_at: string | null; observations: number; sample_size: number; state: string;
  you: { position: number | null; url: string | null; previous_position: number | null; change: number | null; label: string };
  competitors: { id: number; name: string; domain: string; position: number | null; url: string | null; previous_position: number | null }[];
  search_console: { data_kind: string; impressions?: number | null; position?: number | null; note?: string } };
type Gap = { id: string; type: string; service: string | null; keyword: string | null; topic?: string | null; competitor: { id: number | null; name: string; domain: string | null };
  competitor_url: string | null; competitor_page: string | null; your_page: string | null; difference: string | null; evidence: string[]; why: string; action: string | null;
  data_kind: string; location: string | null };
type Rec = { id: string; title: string; service: string | null; keyword: string | null; location: string | null; your_url: string | null; competitor: string | null;
  competitor_url: string | null; difference: string | null; evidence: string[]; why: string | null; action: string | null; content_changes: string[]; title_meta: string;
  priority: "high" | "medium" | "low"; impact: { value: string; data_kind: string; note: string }; confidence: string; difficulty: string; effort: string; measurement: string;
  data_kinds: string[] };
type Fig = { status: string; reason?: string; crawled_at?: string | null; partial?: boolean; technical?: any; on_page?: any; content?: any; local?: any; backlinks?: any };
export type IntelReport = {
  market: string | null; services: { name: string; category: string; page_url: string | null; needs_recheck: boolean }[]; detected_not_verified: string[];
  competitors: Comp[]; analysis: { you: Fig; competitors: (Fig & { id: number; name: string; domain: string })[] };
  comparison: { rows: Row[]; counts: Record<string, number>; note: string; search_console_available: boolean };
  gaps: Gap[]; recommendations: Rec[]; expansion: { id: string; topic: string | null; competitors: string[]; pages: string[]; note: string }[];
  meta: { skipped_unverified_service: number; verified_services: number }; content_gaps: { available: boolean; reason: string | null };
  sources: { search: { provider: string; available: boolean }; search_console: { available: boolean }; crawls: { you: boolean; competitors_crawled: number };
    backlinks: { available: boolean; note: string } };
  freshness: { last_attempt: string | null; last_attempt_status: string | null; last_success: string | null; newest_observation: string | null; stale: boolean;
    failed_checks: { check: string; status: string; error: string | null }[]; partial: boolean };
  data_kinds: Record<string, string>;
};

const NA = <span className="text-slate-400">Not available</span>;
const KIND_TONE: Record<string, string> = { measured: "green", serp_observed: "blue", ai_inferred: "amber", estimated: "amber", unavailable: "gray" };
const KIND_LABEL: Record<string, string> = { measured: "Measured", serp_observed: "SERP observed", ai_inferred: "AI inferred", estimated: "Estimated", unavailable: "Unavailable" };
const CLASS_TONE: Record<string, string> = { direct: "red", indirect: "amber", related: "blue", directory: "gray" };
export function KindBadge({ kind, titles }: { kind: string; titles?: Record<string, string> }) {
  return <Badge tone={KIND_TONE[kind] ?? "gray"} title={titles?.[kind]}>{KIND_LABEL[kind] ?? kind}</Badge>;
}
const uniq = (xs: (string | null | undefined)[]) => Array.from(new Set(xs.filter((x): x is string => !!x))).sort();
const val = (v: unknown) => (v === null || v === undefined ? NA : String(v));

type Filters = { competitor: string; service: string; country: string; place: string; keyword: string; priority: string; state: string };
const EMPTY: Filters = { competitor: "", service: "", country: "", place: "", keyword: "", priority: "", state: "" };

export function filterRows(rows: Row[], f: Filters): Row[] {
  return rows.filter((r) => (!f.service || r.service === f.service) && (!f.country || r.country === f.country) && (!f.place || r.place === f.place)
    && (!f.keyword || r.keyword.includes(f.keyword.toLowerCase())) && (!f.state || r.state === f.state)
    && (!f.competitor || r.competitors.some((c) => c.domain === f.competitor)));
}

function ClassifyControl({ siteId, comp, service, value, onDone }: { siteId: number; comp: Comp; service?: string; value: string | null; onDone: () => void }) {
  const m = useMutation({ mutationFn: (v: string) => api.put(`/sites/${siteId}/competitors/${comp.id}/classification`, { classification: v || null, service: service ?? null }),
    onSuccess: onDone });
  return (
    <Select aria-label={`Classification of ${comp.name}${service ? ` for ${service}` : ""}`} className="h-7 w-32 text-xs" value={value ?? ""} disabled={m.isPending}
      onChange={(e) => m.mutate(e.target.value)}>
      <option value="">{service ? "As found" : "As found"}</option><option value="direct">Direct</option><option value="indirect">Indirect</option>
      <option value="related">Related</option>{service ? <option value="none">Not a competitor here</option> : <option value="directory">Directory</option>}
    </Select>
  );
}

export default function CompetitorIntel({ siteId }: { siteId: number }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [tab, setTab] = useState<"overview" | "competitors" | "keywords" | "gaps" | "recs" | "expansion">("overview");
  const [f, setF] = useState<Filters>(EMPTY);
  const q = useQuery({ queryKey: ["competitor-intel", siteId], queryFn: () => api.get<IntelReport>(`/sites/${siteId}/competitor-intelligence`) });
  const refresh = () => void qc.invalidateQueries({ queryKey: ["competitor-intel", siteId] });
  const save = useMutation({ mutationFn: () => api.post<{ saved: Record<string, number>; recommendations: number }>(`/sites/${siteId}/competitor-intelligence/recommendations`),
    onSuccess: (r) => toast(`Saved to Recommendations: ${r.saved.created ?? 0} new, ${r.saved.updated ?? 0} refreshed`) });
  const sched = useQuery({ queryKey: ["competitor-schedule", siteId], queryFn: () => api.get<{ days: number; next: string | null }>(`/sites/${siteId}/competitors/schedule`) });
  const setSched = useMutation({ mutationFn: (days: number) => api.put(`/sites/${siteId}/competitors/schedule`, { days }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["competitor-schedule", siteId] }); toast("Schedule saved"); } });
  const d = q.data;
  const rows = useMemo(() => (d ? filterRows(d.comparison.rows, f) : []), [d, f]);
  if (q.isLoading) return <Card><Spinner /></Card>;
  if (q.error) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  if (!d) return null;
  const gaps = d.gaps.filter((g) => (!f.service || g.service === f.service) && (!f.competitor || g.competitor.domain === f.competitor)
    && (!f.keyword || (g.keyword ?? g.topic ?? "").toLowerCase().includes(f.keyword.toLowerCase())));
  const recs = d.recommendations.filter((r) => (!f.service || r.service === f.service) && (!f.priority || r.priority === f.priority)
    && (!f.keyword || (r.keyword ?? r.title).toLowerCase().includes(f.keyword.toLowerCase()))
    && (!f.competitor || (r.competitor ?? "").includes(d.competitors.find((c) => c.domain === f.competitor)?.name ?? "\u0000")));
  const active = d.competitors.filter((c) => c.active);
  const fr = d.freshness;
  return (
    <Card title="Competitor Intelligence" description={`Competitors per verified service in ${d.market ?? "your market (not set)"}, compared with your website. Built only from stored evidence: discovery, crawls, dated search observations and Search Console.`}
      actions={<Button size="sm" variant="primary" loading={save.isPending} disabled={!d.recommendations.length} onClick={() => save.mutate()}>Save recommendations</Button>}>
      {!d.services.length && <Notice tone="warn">No verified services yet. Verify services in the <Link className="underline" to="/profile">Business Profile</Link>: recommendations are made only for verified services.</Notice>}
      {!d.market && <Notice tone="warn">No target market is saved. Set it in the Business Profile so competitor research uses the right location.</Notice>}
      {fr.failed_checks.length > 0 && <Notice tone="warn"><ul className="list-disc pl-4 text-xs">{fr.failed_checks.map((c, i) => <li key={i}>{c.check}: {c.status}{c.error ? ` · ${c.error}` : ""}</li>)}</ul></Notice>}
      {save.error && <ErrorBox error={save.error} />}
      <StatStrip className="mb-3" items={[
        { label: "Verified services", value: String(d.services.length), tone: d.services.length ? "good" : "warn" },
        { label: "Active competitors", value: String(active.length) },
        { label: "Searches observed", value: d.comparison.rows.length ? String(d.comparison.rows.length) : "Not available" },
        { label: "Missing (they rank, you don't)", value: d.comparison.rows.length ? String(d.comparison.counts.missing ?? 0) : "Not available", tone: d.comparison.counts.missing ? "warn" : undefined },
        { label: "Gaps", value: String(d.gaps.length) },
        { label: "Recommendations", value: String(d.recommendations.length) },
      ]} />
      <div className="mb-2 flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
        <span>Last success: {fr.last_success ? fmtDateTime(fr.last_success) : "never"}</span>
        <span>· Last attempt: {fr.last_attempt ? `${fmtDateTime(fr.last_attempt)} (${fr.last_attempt_status})` : "never"}</span>
        <span>· Newest search observation: {fr.newest_observation ? fmtDateTime(fr.newest_observation) : "none"}{fr.stale ? " (stale)" : ""}</span>
        <span>· Search: {d.sources.search.available ? d.sources.search.provider : "not configured"}</span>
        <span>· Search Console: {d.sources.search_console.available ? "available" : "no data"}</span>
        <span>· Backlinks: not available</span>
        {fr.partial && <Badge tone="amber">Partial results</Badge>}
        <Select aria-label="Refresh schedule" className="h-7 w-44 text-xs" value={String(sched.data?.days ?? 0)} onChange={(e) => setSched.mutate(Number(e.target.value))}>
          <option value="0">No scheduled refresh</option><option value="7">Refresh weekly</option><option value="14">Refresh every 2 weeks</option><option value="30">Refresh monthly</option>
        </Select>
      </div>
      <div className="mb-3 grid gap-2 sm:grid-cols-4 lg:grid-cols-7" role="group" aria-label="Filters">
        <Select aria-label="Filter by competitor" value={f.competitor} onChange={(e) => setF({ ...f, competitor: e.target.value })}>
          <option value="">All competitors</option>{active.map((c) => <option key={c.id} value={c.domain}>{c.name}</option>)}</Select>
        <Select aria-label="Filter by service" value={f.service} onChange={(e) => setF({ ...f, service: e.target.value })}>
          <option value="">All services</option>{d.services.map((s) => <option key={s.name} value={s.name}>{s.name}</option>)}</Select>
        <Select aria-label="Filter by country" value={f.country} onChange={(e) => setF({ ...f, country: e.target.value })}>
          <option value="">All countries</option>{uniq(d.comparison.rows.map((r) => r.country)).map((c) => <option key={c} value={c}>{c.toUpperCase()}</option>)}</Select>
        <Select aria-label="Filter by city or area" value={f.place} onChange={(e) => setF({ ...f, place: e.target.value })}>
          <option value="">All cities / areas</option>{uniq(d.comparison.rows.map((r) => r.place)).map((c) => <option key={c} value={c}>{c}</option>)}</Select>
        <Input aria-label="Filter by keyword" placeholder="Keyword" value={f.keyword} onChange={(e) => setF({ ...f, keyword: e.target.value })} />
        <Select aria-label="Filter by priority" value={f.priority} onChange={(e) => setF({ ...f, priority: e.target.value })}>
          <option value="">All priorities</option><option value="high">High</option><option value="medium">Medium</option><option value="low">Low</option></Select>
        <Select aria-label="Filter by status" value={f.state} onChange={(e) => setF({ ...f, state: e.target.value })}>
          <option value="">All search states</option><option value="missing">They rank, you don't</option><option value="shared">Both rank</option>
          <option value="yours_only">Only you rank</option><option value="neither">Neither</option></Select>
      </div>
      <Tabs value={tab} onChange={setTab} tabs={[{ id: "overview", label: "Overview" }, { id: "competitors", label: "Competitors", count: active.length },
        { id: "keywords", label: "Keywords & SERP", count: rows.length }, { id: "gaps", label: "Gaps", count: gaps.length },
        { id: "recs", label: "Recommendations", count: recs.length }, { id: "expansion", label: "Business expansion", count: d.expansion.length }]} />
      {tab === "overview" && <Overview d={d} />}
      {tab === "competitors" && <CompetitorProfiles siteId={siteId} d={d} onDone={refresh} />}
      {tab === "keywords" && <KeywordTable rows={rows} note={d.comparison.note} />}
      {tab === "gaps" && <GapList gaps={gaps} titles={d.data_kinds} />}
      {tab === "recs" && <RecList recs={recs} skipped={d.meta.skipped_unverified_service} titles={d.data_kinds} />}
      {tab === "expansion" && (
        d.expansion.length ? <ul className="space-y-2 text-sm">{d.expansion.map((e) => (
          <li key={e.id} className="rounded border border-slate-200 p-2 dark:border-slate-700"><b>{e.topic ?? "Topic"}</b> <KindBadge kind="measured" titles={d.data_kinds} />
            <div className="text-xs text-slate-500">Covered by: {e.competitors.join(", ")}</div>
            {e.pages.map((p) => <div key={p} className="truncate text-xs"><a className="text-brand-700 underline dark:text-brand-300" href={p} target="_blank" rel="noreferrer noopener">{p}</a></div>)}
            <div className="text-[11px] text-slate-500">{e.note}</div></li>))}</ul>
          : <p className="text-xs text-slate-500">No expansion opportunities found{d.content_gaps.available ? "." : `: ${d.content_gaps.reason ?? "crawl competitors to compare their topics."}`}</p>
      )}
    </Card>
  );
}

function Overview({ d }: { d: IntelReport }) {
  const y = d.analysis.you;
  const cols = [{ name: "You", f: y }, ...d.analysis.competitors.map((c) => ({ name: c.name, f: c as Fig }))];
  const metrics: [string, (f: Fig) => unknown][] = [
    ["Health score", (f) => f.technical?.health_score], ["Indexable pages", (f) => f.technical?.indexable_pages], ["Avg response (ms)", (f) => f.technical?.avg_response_ms],
    ["Avg words per page", (f) => f.content?.avg_word_count], ["Avg title length", (f) => f.on_page?.avg_title_length],
    ["Pages missing a meta description", (f) => f.on_page?.pages_missing_description], ["LocalBusiness / Organization schema", (f) => (f.local?.local_business_schema === undefined ? null : f.local.local_business_schema ? "Yes" : "No")],
    ["Backlinks", (f) => f.backlinks?.rows],
  ];
  return (
    <div className="space-y-2">
      <div className="text-xs text-slate-500">Verified services: {d.services.map((s) => s.name).join(", ") || "none"}{d.detected_not_verified.length ? ` · detected, not verified (not used): ${d.detected_not_verified.join(", ")}` : ""}</div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-max text-left text-sm">
          <thead><tr className="border-b text-xs text-slate-500"><th className="px-2 py-1">Measured <KindBadge kind="measured" titles={d.data_kinds} /></th>{cols.map((c) => <th key={c.name} className="px-2 py-1 text-right">{c.name}</th>)}</tr></thead>
          <tbody>
            {metrics.map(([label, get]) => (
              <tr key={label} className="border-b border-slate-100 dark:border-slate-800"><td className="px-2 py-1 text-slate-600">{label}</td>
                {cols.map((c) => <td key={c.name} className="px-2 py-1 text-right tabular-nums">{c.f.status !== "measured" && label !== "Backlinks" ? <span className="text-slate-400" title={c.f.reason}>Not crawled</span> : val(get(c.f))}</td>)}</tr>))}
          </tbody>
        </table>
      </div>
      <p className="text-[11px] text-slate-500">{d.sources.backlinks.note}</p>
    </div>
  );
}

function CompetitorProfiles({ siteId, d, onDone }: { siteId: number; d: IntelReport; onDone: () => void }) {
  if (!d.competitors.length) return <p className="text-xs text-slate-500">No competitors yet. Run discovery (below) or add one yourself.</p>;
  return (
    <ul className="space-y-2">
      {d.competitors.map((c) => (
        <li key={c.id} className="rounded border border-slate-200 p-2 text-sm dark:border-slate-700">
          <div className="flex flex-wrap items-center gap-2">
            <b>{c.name}</b><a className="text-xs text-brand-700 underline dark:text-brand-300" href={c.url} target="_blank" rel="noreferrer noopener">{c.domain}</a>
            {c.classification && <Badge tone={CLASS_TONE[c.classification] ?? "gray"}>{c.classification}</Badge>}
            <Badge tone={c.active ? "green" : "gray"}>{c.status}</Badge>
            {c.location && <span className="text-xs text-slate-500">{c.location}</span>}
            <span className="ml-auto"><ClassifyControl siteId={siteId} comp={c} value={null} onDone={onDone} /></span>
          </div>
          {c.why && <div className="text-xs text-slate-500">{c.why}</div>}
          {c.by_service.length > 0 && (
            <table className="mt-1 w-full text-xs">
              <thead><tr className="text-slate-500"><th className="text-left">Service</th><th className="text-left">Relationship</th><th className="text-left">Evidence on their site</th><th className="text-left">Seen in searches</th><th /></tr></thead>
              <tbody>{c.by_service.map((s) => (
                <tr key={s.service} className="border-t border-slate-100 dark:border-slate-800">
                  <td>{s.service}</td><td><Badge tone={CLASS_TONE[s.classification] ?? "gray"}>{s.classification}{s.overridden ? " (yours)" : ""}</Badge></td>
                  <td className="max-w-xs truncate">{s.site_evidence[0] ? `${s.site_evidence[0].field}: “${s.site_evidence[0].text}”` : s.offers === "owner" ? "Set by you" : "Not shown on their site"}</td>
                  <td>{s.serp.length ? s.serp.slice(0, 2).map((x) => `#${x.position} “${x.query}”`).join("; ") : "Not observed"}</td>
                  <td><ClassifyControl siteId={siteId} comp={c} service={s.service} value={s.overridden ? s.classification : null} onDone={onDone} /></td>
                </tr>))}</tbody>
            </table>)}
          {c.history.length > 1 && <div className="mt-1 text-[11px] text-slate-500">History: {c.history.slice(-3).map((h) => `${h.checked_at.slice(0, 10)}${h.average_position ? ` avg #${h.average_position}` : ""}${h.new_services?.length ? ` +${h.new_services.join(", ")}` : ""}`).join(" → ")}</div>}
        </li>))}
    </ul>
  );
}

function KeywordTable({ rows, note }: { rows: Row[]; note: string }) {
  if (!rows.length) return <p className="text-xs text-slate-500">No search observations yet. Run competitor discovery: each search is saved with its date, location and source.</p>;
  return (
    <div className="overflow-x-auto">
      <p className="mb-1 text-[11px] text-slate-500">{note} Search volume is not available from a configured source.</p>
      <table className="w-full min-w-max text-left text-xs">
        <thead><tr className="border-b text-slate-500"><th className="px-1">Keyword</th><th className="px-1">Service</th><th className="px-1">Location</th><th className="px-1">You</th>
          <th className="px-1">Competitors</th><th className="px-1">Search Console</th><th className="px-1">Observed</th><th className="px-1">Source</th></tr></thead>
        <tbody>{rows.map((r) => (
          <tr key={r.keyword} className="border-b border-slate-100 dark:border-slate-800">
            <td className="px-1 font-medium">{r.keyword}</td><td className="px-1">{r.service ?? NA}{r.service && !r.service_verified ? " (not verified)" : ""}</td>
            <td className="px-1">{[r.place, r.country.toUpperCase()].filter(Boolean).join(", ")}</td>
            <td className="px-1">{r.you.label}{r.you.change ? <span className={r.you.change > 0 ? "text-emerald-600" : "text-red-600"}> ({r.you.change > 0 ? "+" : ""}{r.you.change})</span> : null}</td>
            <td className="px-1">{r.competitors.length ? r.competitors.map((c) => `${c.name} ${c.position ? `#${c.position}` : "not in sample"}${c.previous_position && c.position && c.previous_position !== c.position ? ` (was #${c.previous_position})` : ""}`).join("; ") : "None in sample"}</td>
            <td className="px-1">{r.search_console.data_kind === "unavailable" ? NA : r.search_console.impressions != null ? `${r.search_console.impressions} impr., pos ${r.search_console.position ?? "?"}` : "No rows"}</td>
            <td className="px-1">{r.observed_at ? r.observed_at.slice(0, 10) : NA} · {r.observations} obs.</td><td className="px-1">{r.provider}</td>
          </tr>))}</tbody>
      </table>
    </div>
  );
}

function GapList({ gaps, titles }: { gaps: Gap[]; titles: Record<string, string> }) {
  if (!gaps.length) return <p className="text-xs text-slate-500">No gaps found in the stored evidence.</p>;
  return (
    <ul className="space-y-2 text-sm">{gaps.map((g) => (
      <li key={g.id} className="rounded border border-slate-200 p-2 dark:border-slate-700">
        <div className="flex flex-wrap items-center gap-2"><b>{g.keyword ?? g.topic ?? g.type}</b><KindBadge kind={g.data_kind} titles={titles} />
          {g.service && <Badge tone="blue">{g.service}</Badge>}<span className="text-xs text-slate-500">{g.competitor.name}</span></div>
        <div className="text-xs">{g.difference}</div>
        <div className="text-[11px] text-slate-500">Their page: {g.competitor_url ? <a className="underline" href={g.competitor_url} target="_blank" rel="noreferrer noopener">{g.competitor_page || g.competitor_url}</a> : NA}
          {" · "}Your page: {g.your_page ?? "none yet"}</div>
        <div className="text-[11px] text-slate-500">Why: {g.why} · Action: {g.action}</div>
        <ul className="list-disc pl-4 text-[11px] text-slate-500">{g.evidence.map((e) => <li key={e}>{e}</li>)}</ul>
      </li>))}</ul>
  );
}

function RecList({ recs, skipped, titles }: { recs: Rec[]; skipped: number; titles: Record<string, string> }) {
  return (
    <div className="space-y-2">
      {skipped > 0 && <Notice>{skipped} gap(s) concern services that are detected but not verified: no recommendation is made for them until you verify the service.</Notice>}
      {!recs.length ? <p className="text-xs text-slate-500">No recommendations: there is no gap for a verified service in the stored evidence.</p> : (
        <ul className="space-y-2 text-sm">{recs.map((r) => (
          <li key={r.id} className="rounded border border-slate-200 p-2 dark:border-slate-700">
            <div className="flex flex-wrap items-center gap-2"><b>{r.title}</b><Badge tone={r.priority === "high" ? "red" : r.priority === "medium" ? "amber" : "gray"}>{r.priority}</Badge>
              {r.data_kinds.map((k) => <KindBadge key={k} kind={k} titles={titles} />)}</div>
            <dl className="mt-1 grid grid-cols-[9rem_1fr] gap-x-2 text-xs">
              <dt className="text-slate-500">Service / keyword</dt><dd>{r.service ?? "Site-wide"}{r.keyword ? ` · “${r.keyword}”` : ""}</dd>
              <dt className="text-slate-500">Location</dt><dd>{r.location ?? NA}</dd>
              <dt className="text-slate-500">Your page</dt><dd>{r.your_url ?? "None yet"}</dd>
              <dt className="text-slate-500">Competitor</dt><dd>{r.competitor ?? NA}{r.competitor_url ? <> · <a className="underline" href={r.competitor_url} target="_blank" rel="noreferrer noopener">{r.competitor_url}</a></> : null}</dd>
              <dt className="text-slate-500">Difference</dt><dd>{r.difference}</dd>
              <dt className="text-slate-500">Why it matters</dt><dd>{r.why}</dd>
              <dt className="text-slate-500">Action</dt><dd>{r.action}</dd>
              <dt className="text-slate-500">Content changes</dt><dd><ul className="list-disc pl-4">{r.content_changes.map((c) => <li key={c}>{c}</li>)}</ul></dd>
              <dt className="text-slate-500">Title / meta</dt><dd>{r.title_meta}</dd>
              <dt className="text-slate-500">Impact</dt><dd>{r.impact.value} <span className="text-slate-500">({r.impact.note})</span></dd>
              <dt className="text-slate-500">Confidence / difficulty / effort</dt><dd>{r.confidence} / {r.difficulty} / {r.effort}</dd>
              <dt className="text-slate-500">How to measure</dt><dd>{r.measurement}</dd>
              <dt className="text-slate-500">Evidence</dt><dd><ul className="list-disc pl-4">{r.evidence.map((e) => <li key={e}>{e}</li>)}</ul></dd>
            </dl>
          </li>))}</ul>)}
      <p className="text-[11px] text-slate-500">Save them to manage status (New, Planned, In Progress, Completed, Dismissed), edit them, set priority, assign a page and draft changes for approval on the <Link className="underline" to="/recommendations">Recommendations</Link> page. Nothing is published automatically.</p>
    </div>
  );
}
