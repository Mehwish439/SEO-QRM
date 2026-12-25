import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, X } from "lucide-react";
import { useState } from "react";
import { api } from "../lib/api";
import { Badge, Button, Details, ErrorBox, Notice, Spinner } from "./ui";

const NA = "Not available";
const pct = (c: number | null | undefined) => (typeof c === "number" ? `${Math.round(c * 100)}%` : null);

/** What competitor discovery will use: the services detected on the website (reviewable), the saved target market and the
 * search provider. No Business Profile is needed. */
export function DiscoveryInputs({ siteId }: { siteId: number }) {
  const qc = useQueryClient();
  const key = ["competitor-services", siteId];
  const q = useQuery<any>({ queryKey: key, queryFn: () => api.get(`/sites/${siteId}/competitors/services`) });
  const [add, setAdd] = useState("");
  const save = useMutation({
    mutationFn: (body: any) => api.put(`/sites/${siteId}/competitors/services`, body),
    onSuccess: (d) => qc.setQueryData(key, d),
  });
  if (q.isLoading) return <Spinner />;
  if (q.error) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  const d = q.data;
  const rv = d.review ?? { removed: [], renamed: {}, added: [], confirmed: false };
  const put = (patch: any) => save.mutate({ ...rv, ...patch });
  const remove = (s: any) => s.status === "added" ? put({ added: rv.added.filter((a: string) => a !== s.name) }) : put({ removed: [...rv.removed, s.normalized] });
  const tm = d.target_market ?? {};
  const prov = d.search_provider ?? {};
  return (
    <div className="space-y-2 text-xs" data-testid="discovery-inputs">
      <div>
        <div className="font-medium text-fg">Services detected on your website
          {rv.confirmed ? <Badge tone="green">confirmed by you</Badge> : <Badge tone="amber">not yet confirmed</Badge>}</div>
        {d.services.length === 0
          ? <Notice tone="warn"><span data-testid="no-services">No services were detected on the website{d.crawl_id ? "" : " (no completed crawl)"}. Add the services you offer below.</span></Notice>
          : <ul className="mt-1 space-y-0.5" data-testid="detected-services">{d.services.map((s: any) => (
            <li key={s.normalized} className="flex flex-wrap items-center gap-1.5">
              <span className={d.services_used.includes(s.name) ? "" : "text-fg-subtle line-through"} title={d.services_used.includes(s.name) ? "" : `Below ${pct(d.min_confidence)} confidence: not searched`}>{s.name}</span>
              <span className="text-fg-muted">{s.status === "added" ? "added by you" : `${pct(s.confidence) ?? NA} · ${(s.sources ?? []).join(", ") || s.method}`}</span>
              {s.kind_label && s.kind !== "service" && <Badge tone="gray">{s.kind_label}</Badge>}
              {s.status === "edited" && <span className="text-fg-muted">(detected as “{s.original}”)</span>}
              {s.source_url && <a className="break-all text-brand-700 hover:underline" href={s.source_url} target="_blank" rel="noreferrer noopener">evidence</a>}
              <button type="button" className="text-fg-subtle hover:text-red-600" aria-label={`Remove ${s.name}`} onClick={() => remove(s)}><X className="h-3 w-3" /></button>
            </li>))}</ul>}
        <form className="mt-1 flex flex-wrap items-center gap-1.5" onSubmit={(e) => { e.preventDefault(); if (add.trim()) { put({ added: [...rv.added, add.trim()] }); setAdd(""); } }}>
          <input aria-label="Add a service" value={add} onChange={(e) => setAdd(e.target.value)} placeholder="Add a service you offer"
            className="rounded border border-slate-300 px-1.5 py-0.5 text-xs dark:border-slate-700 dark:bg-slate-900" />
          <Button size="sm" type="submit" icon={<Plus className="h-3 w-3" />} disabled={!add.trim()}>Add</Button>
          {d.services.length > 0 && <Button size="sm" variant="ghost" loading={save.isPending} onClick={() => put({ confirmed: !rv.confirmed })}>
            {rv.confirmed ? "Unconfirm services" : "Confirm these services"}</Button>}
          {rv.removed.length > 0 && <Button size="sm" variant="ghost" onClick={() => put({ removed: [] })}>Restore {rv.removed.length} removed</Button>}
        </form>
        {save.error && <ErrorBox error={save.error} />}
      </div>
      <BusinessModelLine bm={d.business_model} notes={d.notes} plans={d.plans_not_searched} />
      <div data-testid="target-market"><span className="font-medium text-fg">Target market: </span>
        {tm.saved ? <>{tm.label ?? tm.country_name} <span className="text-fg-muted">({[tm.country?.toUpperCase(), tm.lang, tm.region, (tm.cities ?? []).join(" / "), tm.coverage].filter(Boolean).join(" · ")})</span></>
          : <span className="text-amber-700 dark:text-amber-400" data-testid="market-missing">Not saved. Save the country and the city, region or service areas you target in AI Keywords → Market; no location is guessed.</span>}</div>
      <div data-testid="provider-status"><span className="font-medium text-fg">Search provider: </span>
        {prov.configured ? <>{prov.provider} <ProviderHealth h={prov.health} /></> : <span className="text-amber-700 dark:text-amber-400">none configured (Settings → Search results). Discovery cannot search without one.</span>}</div>
      {d.ready ? <Details summary={`${d.queries.length} searches it will run`}><ul className="list-disc pl-4">{d.queries.map((x: any) => <li key={x.query}>{x.original ?? x.query} <span className="text-fg-muted">({x.service}{x.modifier_reason ? ` · “${x.modifier}”: ${x.modifier_reason}` : ""})</span></li>)}</ul></Details>
        : <ul className="list-disc pl-4 text-amber-700 dark:text-amber-400" data-testid="discovery-missing-inputs">{d.missing.map((m: string) => <li key={m}>{m}</li>)}</ul>}
    </div>
  );
}

/** The kind of business discovery searches for (shop, software, manufacturer, restaurant, service ...), with its evidence; "Not
 * determined" is shown as such and nothing is assumed in its place. */
function BusinessModelLine({ bm, notes, plans }: { bm: any; notes?: string[]; plans?: string[] }) {
  if (!bm || typeof bm !== "object") return null;
  const known = bm.model && bm.model !== "unknown";
  return (
    <div data-testid="business-model"><span className="font-medium text-fg">Business model: </span>
      {known ? <>{bm.label} <span className="text-fg-muted">({bm.source === "business_profile" ? "verified Business Profile" : "website signals"}
        {typeof bm.confidence === "number" ? ` · ${pct(bm.confidence)}` : ""}{bm.provider_noun?.noun ? ` · calls itself a “${bm.provider_noun.noun}”` : ""})</span>
        {bm.uncertain && <Badge tone="amber">uncertain</Badge>}</>
        : <span className="text-amber-700 dark:text-amber-400">Not determined</span>}
      <div className="text-fg-muted">{bm.reason}</div>
      {bm.conflict && <div className="text-amber-700 dark:text-amber-400">{bm.conflict}</div>}
      {(notes ?? []).filter((n) => n !== bm.reason).map((n) => <div key={n} className="text-amber-700 dark:text-amber-400" data-testid="business-model-note">{n}</div>)}
      {plans && plans.length > 0 && <div className="text-fg-muted">Pricing plans found ({plans.join(", ")}) are compared with competitors, not searched for.</div>}
    </div>);
}

function ProviderHealth({ h }: { h: any }) {
  if (!h) return null;
  const tone = h.status === "ok" ? "green" : h.status === "not_checked" ? "gray" : h.status === "degraded" ? "amber" : "red";
  return <span className="inline-flex flex-wrap items-center gap-1"><Badge tone={tone}>{h.status === "not_checked" ? "not used yet" : h.status.replace("_", " ")}</Badge>
    {h.requests > 0 && <span className="text-fg-muted">{h.successes}/{h.requests} requests answered{h.rate_limits ? `, ${h.rate_limits} rate-limited` : ""}{h.timeouts ? `, ${h.timeouts} timeouts` : ""}</span>}
    {h.paused_for_seconds ? <span className="text-red-700">paused {h.paused_for_seconds}s: {h.paused_because}</span> : null}</span>;
}

const CLS_TONE: Record<string, string> = { direct: "red", indirect: "amber", unverified: "gray", irrelevant: "gray", directory: "gray", informational: "blue" };

/** The outcome of one discovery run: what was searched, how the provider answered, and raw results → candidates → verified. */
export function DiscoveryOutcome({ cd }: { cd: any }) {
  if (!cd) return null;
  const c = cd.counts ?? {};
  const ps = cd.provider_status;
  const state = cd.outcome?.label ?? (cd.status === "needs_input" || cd.status === "needs_profile" ? "Inputs missing"
    : cd.status === "no_search_provider" ? "Search provider unavailable"
    : cd.status === "search_failed" ? "Search provider unavailable"
    : cd.status !== "ran" ? `Did not finish (${cd.error ?? cd.status})`
    : (c.verified ?? 0) > 0 ? (ps?.searches_failed ? "Verified (partial: some searches failed)" : "Verified competitors found")
    : (c.candidates ?? 0) > 0 ? "Candidates found but none verified"
    : "No relevant results");
  return (
    <div className="space-y-1 text-xs" data-testid="discovery-outcome">
      <div><b>{state}</b>{cd.target_market?.label ? ` · ${cd.target_market.label}` : cd.market ? ` · ${cd.market}` : ""}</div>
      {(cd.status === "needs_input" || cd.status === "needs_profile") && cd.missing?.length > 0 &&
        <ul className="list-disc pl-4 text-amber-700 dark:text-amber-400">{cd.missing.map((m: string) => <li key={m}>{m}</li>)}</ul>}
      {cd.status === "ran" && <div data-testid="discovery-counts">
        {c.raw_results !== undefined ? `${c.raw_results} raw results → ` : ""}{c.candidates ?? NA} candidate websites → {c.verified ?? NA} verified
        {c.verified !== undefined && <> ({c.direct ?? 0} direct, {c.indirect ?? 0} indirect{c.provisional ? `, ${c.provisional} provisional` : ""})</>}
        {" · "}{c.unverified ?? 0} unverified, {c.irrelevant ?? 0} irrelevant</div>}
      {cd.status === "ran" && <div className="text-fg-muted" data-testid="discovery-diagnostics">Not companies (never counted): {c.directories_excluded ?? 0} directories / list pages, {c.platforms ?? 0} search-engine and social-platform results, {c.junk ?? 0} unrelated (junk) results</div>}
      {ps && <div className="text-fg-muted" data-testid="discovery-provider">{ps.provider}: {ps.searches_ok} searches answered, {ps.searches_empty} with no usable results, {ps.searches_failed} failed{ps.searches_failed ? " (partial results kept)" : ""}{ps.engines_unavailable?.length ? ` · engines that did not answer (the others were used): ${ps.engines_unavailable.join(", ")}` : ""}</div>}
      {cd.query_status?.length > 0 && <Details summary={`Searches (${cd.query_status.length})`}><ul className="space-y-0.5">{cd.query_status.map((q: any) => (
        <li key={q.query}>“{q.query}” <span className="text-fg-muted">({q.service ?? "—"})</span>: {q.status === "failed" ? <span className="text-red-700">failed: {q.error}</span>
          : `${q.results} results${q.engines_answered?.length ? ` from ${q.engines_answered.join(", ")}` : ""}${q.engines_failed?.length ? `; engines failed: ${q.engines_failed.map((e: any) => e.engine).join(", ")}` : ""}${q.execution_ms != null ? ` · ${q.execution_ms} ms` : ""}${q.cached ? " · cached" : ""}`}</li>))}</ul></Details>}
      {cd.rejected?.length > 0 && <Details summary={`Not counted (${cd.rejected.length})`}><ul className="space-y-0.5" data-testid="discovery-rejected">{cd.rejected.map((r: any) => (
        <li key={r.domain + r.path}><Badge tone={CLS_TONE[r.classification] ?? "gray"}>{r.classification_label ?? r.category}</Badge> {r.domain}: {r.reason}</li>))}</ul></Details>}
    </div>
  );
}
