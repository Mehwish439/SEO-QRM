import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Compass, ListPlus, Target } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Card, Details, ErrorBox, Field, Input, Notice, Spinner, Url } from "./ui";
import { api } from "../lib/api";
import { useJob } from "../lib/context";

/** Automatic SERP Intelligence: discovered queries, SERP samples, competitors, matching pages, gaps, priority and confidence. */
export interface Opportunity {
  id: string; query: string; kind: string; kind_label: string; intent: string; local: boolean; service: string | null;
  relevance: "verified_service" | "website_service" | "measured" | "website_content"; why_relevant: string; sources: { source: string; detail: string }[];
  search_console: { impressions: number; clicks: number; position: number | null; page: string | null } | null;
  serp: { provider: string | null; collected_at: string | null; results: number; status: string; error: string | null; from_previous_run: string | null; note: string };
  own_results: { position: number; url: string }[];
  competitors: { position: number; url: string; domain: string; title: string; page_type: string; known_competitor: boolean;
    category?: string; category_label?: string; category_reason?: string }[];
  relevant_results?: number; excluded_results?: Record<string, number>;
  formats: Record<string, number>; common_topics: { topic: string; results: number }[];
  matching_page: { url: string; title: string | null; type_label: string; match: string } | null; content_gaps: string[];
  action: { type: string; label: string; detail: string; page?: string; new_page: boolean };
  priority: "High" | "Medium" | "Low"; confidence: "High" | "Medium" | "Low"; confidence_reason: string; value: string[]; metrics_note: string;
}
export interface DiscoveryResult {
  status: "completed" | "partial" | "search_failed" | "no_search_provider" | "no_queries"; message: string; provider: string | null;
  market: { country: string; lang: string; country_name: string; country_source: string; assumed: boolean };
  missing: string[]; inputs: { services: string[]; places: string[]; has_profile: boolean; pages: number; gsc_queries: number; keyword_job: number | null };
  opportunities: Opportunity[]; rejected: { query: string; reason: string }[]; more_queries: { query: string }[]; queries_considered: number;
  started_at: string; finished_at?: string; metrics_note: string;
}
interface Runs { latest: { job_id: number; status: string; result_status: string | null; message: string | null } | null;
  shown: { job_id: number; created_at: string; result: DiscoveryResult } | null; kept_previous: boolean }

const TONE: Record<string, string> = { High: "green", Medium: "amber", Low: "gray" };
const REL: Record<string, [string, string]> = {
  verified_service: ["Verified service", "green"], website_service: ["Website service", "green"], measured: ["Search Console", "blue"], website_content: ["Website content", "gray"],
};
const CAT: Record<string, string> = { direct_competitor: "red", indirect_competitor: "amber", directory: "gray" };
const SRC: Record<string, string> = { business_profile: "Business Profile", search_console: "Search Console", keyword_research: "Keyword research" };
const day = (s: string | null | undefined) => (s ? s.slice(0, 10) : "Not available");

function OpportunityRow({ o, picked, onPick }: { o: Opportunity; picked: boolean; onPick: (v: boolean) => void }) {
  const [open, setOpen] = useState(false);
  return (
    <li className="py-2" data-testid="opportunity">
      <div className="flex items-start gap-2">
        <input type="checkbox" aria-label={`Select ${o.query}`} className="mt-1" checked={picked} onChange={(e) => onPick(e.target.checked)} />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <button type="button" className="text-left font-medium text-ink hover:text-brand-700 dark:text-slate-100" onClick={() => setOpen((v) => !v)} aria-expanded={open}>{o.query}</button>
            <Badge>{o.kind_label}</Badge><Badge tone="indigo">{o.intent}</Badge>
            <Badge tone={REL[o.relevance][1]} title={o.why_relevant}>{REL[o.relevance][0]}</Badge>
            <Badge tone={TONE[o.priority]}>{o.priority} priority</Badge>
            <Badge tone={TONE[o.confidence]} title={o.confidence_reason}>{o.confidence} confidence</Badge>
          </div>
          <p className="text-[13px] text-fg-muted"><span className="font-medium text-accent-700 dark:text-accent-400">{o.action.label}: </span>{o.action.detail}</p>
          <p className="text-xs text-fg-muted">
            {o.matching_page ? <>Page: <span className="break-all">{o.matching_page.url}</span> ({o.matching_page.match}) · </> : "No matching page · "}
            {o.serp.results ? `${o.serp.results} results · ${o.serp.provider} · ${day(o.serp.collected_at)}${o.serp.from_previous_run ? " (previous run)" : ""}`
              : o.serp.status === "failed" ? `Not collected: ${o.serp.error ?? "provider failed"}` : o.serp.status === "not_collected" ? "Results not collected" : "No results returned"}
          </p>
          {open && <div className="mt-2 space-y-2 rounded-lg border border-line p-2 text-[13px]">
            <div><span className="text-fg-muted">Why relevant: </span>{o.why_relevant}</div>
            <div className="flex flex-wrap gap-1"><span className="text-fg-muted">Found in: </span>{o.sources.map((s, i) => <Badge key={i} tone="indigo" title={s.detail}>{SRC[s.source] ?? s.source}</Badge>)}</div>
            <ul className="list-disc pl-5 text-fg">{o.value.map((v) => <li key={v}>{v}</li>)}</ul>
            {o.content_gaps.length > 0 && <div><span className="text-fg-muted">Content gaps: </span>{o.content_gaps.join(", ")}</div>}
            {o.common_topics.length > 0 && <div><span className="text-fg-muted">Common topics in results: </span>{o.common_topics.map((t) => `${t.topic} (${t.results})`).join(", ")}</div>}
            {Object.keys(o.formats).length > 0 && <div><span className="text-fg-muted">Result formats: </span>{Object.entries(o.formats).map(([k, n]) => `${k} ${n}`).join(" · ")}</div>}
            {o.own_results.length > 0 && <div><span className="text-fg-muted">Your site in this sample: </span>position {o.own_results[0].position} (<span className="break-all">{o.own_results[0].url}</span>)</div>}
            {o.competitors.length > 0 && <div><div className="text-fg-muted">Competing results</div>
              <ol className="space-y-0.5">{o.competitors.slice(0, 8).map((c) => <li key={c.url} className="flex flex-wrap items-center gap-1 text-xs">
                <span className="tabular-nums text-fg-subtle">#{c.position}</span><Url href={c.url} className="text-xs" />
                {c.category_label ? <Badge tone={CAT[c.category ?? ""] ?? "gray"} title={c.category_reason}>{c.category_label}</Badge> : <Badge>{c.page_type}</Badge>}
                {c.known_competitor && <Badge tone="red">saved competitor</Badge>}</li>)}</ol></div>}
            {o.excluded_results && Object.keys(o.excluded_results).length > 0 && <div className="text-xs text-fg-muted" data-testid="excluded-results">
              Set aside as not relevant to this search: {Object.entries(o.excluded_results).map(([k, n]) => `${n} ${k.toLowerCase()}`).join(", ")}</div>}
            <p className="text-xs text-fg-muted">{o.serp.note} {o.metrics_note}</p>
          </div>}
        </div>
      </div>
    </li>
  );
}

export function SerpDiscovery({ siteId }: { siteId: number | null }) {
  const qc = useQueryClient();
  const [country, setCountry] = useState("");
  const [lang, setLang] = useState("");
  const [jobId, setJobId] = useState<number | null>(null);
  const [picked, setPicked] = useState<Record<string, boolean>>({});
  const [added, setAdded] = useState<string | null>(null);
  const runs = useQuery<Runs>({ queryKey: ["serp-discovery", siteId], enabled: !!siteId, queryFn: () => api.get(`/sites/${siteId}/serp/discover`) });
  const job = useJob(jobId, () => { setJobId(null); void qc.invalidateQueries({ queryKey: ["serp-discovery", siteId] }); });
  const start = useMutation({
    mutationFn: () => api.post<{ job_id: number }>(`/sites/${siteId}/serp/discover`, { country: country.trim().toLowerCase() || null, lang: lang.trim().toLowerCase() || null }),
    onSuccess: (d) => { setJobId(d.job_id); setPicked({}); setAdded(null); },
  });
  const shown = runs.data?.shown ?? null;
  const r = shown?.result;
  const ids = Object.keys(picked).filter((k) => picked[k]);
  const add = useMutation({
    mutationFn: (target: "growth_plan" | "keywords") => api.post<{ message: string }>(`/sites/${siteId}/serp/discover/${shown!.job_id}/add`, { ids, target }),
    onSuccess: (d) => { setAdded(d.message); setPicked({}); },
  });
  if (!siteId) return null;
  const running = !!jobId && (!job || ["queued", "running"].includes(job.status));
  return (
    <Card title="Discover SERP Opportunities" actions={<Compass className="h-4 w-4 text-fg-subtle" />}
      description="Finds relevant searches from this project's verified Business Profile, Search Console and keyword research, then collects results from your configured free search provider. No keywords to type.">
      <div className="space-y-3">
        <div className="flex flex-wrap items-end gap-2">
          <Field label="Country"><Input className="w-20" value={country} onChange={(e) => setCountry(e.target.value)} maxLength={2} placeholder={r?.market.country ?? "auto"} /></Field>
          <Field label="Language"><Input className="w-20" value={lang} onChange={(e) => setLang(e.target.value)} maxLength={5} placeholder={r?.market.lang ?? "auto"} /></Field>
          <Button variant="primary" icon={<Compass className="h-4 w-4" />} loading={start.isPending || running} disabled={running} onClick={() => start.mutate()}>
            {r ? "Discover again" : "Discover SERP Opportunities"}</Button>
          <span className="text-xs text-fg-muted">Empty country or language: the project's saved market is used.</span>
        </div>
        {start.error && <ErrorBox error={start.error} />}
        {running && <Spinner label={job?.message ?? "Discovering queries and collecting results…"} />}
        {job?.status === "failed" && <Notice tone="warn">Discovery failed: {job.error ?? "unknown error"}. Previous results are kept.</Notice>}
        {r && <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2 text-xs text-fg-muted">
            <span>Run #{shown!.job_id} · {day(r.finished_at ?? r.started_at)} · {r.provider ?? "no provider"} · {r.market.country_name} / {r.market.lang}
              {r.market.assumed ? " (assumed)" : ""}</span>
            <span>· {r.opportunities.length} selected of {r.queries_considered} considered</span>
          </div>
          {runs.data?.kept_previous && <Notice tone="warn">The latest refresh did not collect results ({runs.data.latest?.message ?? "it failed"}). Showing the last successful run.</Notice>}
          <Notice tone={r.status === "completed" ? "info" : "warn"}>{r.message}</Notice>
          {r.missing.length > 0 && <Notice tone="warn"><div className="font-medium">Missing information (nothing was invented to fill it)</div>
            <ul className="list-disc pl-4">{r.missing.map((m) => <li key={m}>{m}</li>)}</ul></Notice>}
          {r.opportunities.length > 0 && <>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs text-fg-muted">{ids.length} selected</span>
              <Button size="sm" icon={<ListPlus className="h-3.5 w-3.5" />} disabled={!ids.length} loading={add.isPending && add.variables === "keywords"} onClick={() => add.mutate("keywords")}>Add to keyword list</Button>
              <Button size="sm" icon={<Target className="h-3.5 w-3.5" />} disabled={!ids.length} loading={add.isPending && add.variables === "growth_plan"} onClick={() => add.mutate("growth_plan")}>Add to Growth Plan</Button>
            </div>
            {added && <Notice tone="success">{added}</Notice>}
            {add.error && <ErrorBox error={add.error} />}
            <ul className="divide-y divide-line">
              {r.opportunities.map((o) => <OpportunityRow key={o.id} o={o} picked={!!picked[o.id]} onPick={(v) => setPicked((p) => ({ ...p, [o.id]: v }))} />)}
            </ul>
          </>}
          {r.rejected.length > 0 && <Details summary={`${r.rejected.length} queries left out, with the reason`}>
            <ul className="text-xs text-fg-muted">{r.rejected.slice(0, 40).map((x, i) => <li key={i}><span className="font-medium">{x.query}</span>: {x.reason}</li>)}</ul>
          </Details>}
          <p className="text-xs text-fg-muted">{r.metrics_note}</p>
        </div>}
        {!r && !running && runs.isSuccess && <p className="text-sm text-fg-muted">No discovery run yet for this project.</p>}
      </div>
    </Card>
  );
}
