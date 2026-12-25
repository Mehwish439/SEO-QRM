/** Technical SEO tab of Site Audit (Stage 5): prioritised findings with evidence, method, confidence and history, plus an
 *  optional AI explanation that is checked against the crawl evidence. Read-only: nothing here crawls, edits or publishes. */
import { keepPreviousData, useMutation, useQuery } from "@tanstack/react-query";
import { Sparkles } from "lucide-react";
import { useState } from "react";
import { api } from "../lib/api";
import { fmtDate, fmtInt, shortUrl, titleCase } from "../lib/format";
import { AiMeta, StudioError } from "./contentStudio";
import {
  Badge, Button, Card, Details, Drawer, EmptyState, ErrorBox, FilterBar, Notice, Pagination, PriorityIndicator, SearchInput, Select,
  SeverityBadge, SkeletonRows, StatStrip, Url,
} from "./ui";

const STATUS_TONE: Record<string, string> = { new: "red", recurring: "amber", still_present: "gray", new_check: "purple", resolved: "green", page_gone: "gray" };
const CONF_TONE: Record<string, string> = { high: "green", medium: "blue", low: "amber", unconfirmed: "gray" };
const NA = "Not available";

type Fact = { label: string; value: unknown };
type Evidence = { facts: Fact[]; items: Record<string, { url: string; note?: string | null }[]>; urls: string[] };

function EvidenceView({ ev, base }: { ev?: Evidence; base?: string }) {
  if (!ev || (!ev.facts?.length && !Object.keys(ev.items ?? {}).length)) return <span className="text-xs text-fg-subtle">No details recorded</span>;
  return (
    <div className="space-y-1 text-xs text-fg-muted">
      {ev.facts?.map((f, i) => <div key={i}><span className="text-fg-subtle">{f.label}:</span> {f.value == null || f.value === "" ? NA : String(f.value)}</div>)}
      {Object.entries(ev.items ?? {}).map(([k, list]) => (
        <div key={k}><span className="text-fg-subtle">{titleCase(k)}:</span>
          <ul className="ml-4 list-disc">{list.slice(0, 5).map((x, i) => <li key={i} className="break-all">{shortUrl(x.url, base)}{x.note ? ` (${x.note})` : ""}</li>)}</ul>
          {list.length > 5 && <span className="text-fg-subtle">+{fmtInt(list.length - 5)} more</span>}
        </div>
      ))}
    </div>
  );
}

function IssueDrawer({ siteId, crawlId, issue, base, onClose }: { siteId: number; crawlId: number; issue: any; base?: string; onClose: () => void }) {
  const [page, setPage] = useState(1);
  const q = useQuery<any>({
    queryKey: ["technical-affected", siteId, crawlId, issue.rule, page],
    queryFn: () => api.get(`/sites/${siteId}/technical-seo/issues/${encodeURIComponent(issue.rule)}`, { crawl_id: crawlId, page, per_page: 25 }),
    placeholderData: keepPreviousData,
  });
  const m = issue.meta;
  return (
    <Drawer open onClose={onClose} title={issue.title} subtitle={`${fmtInt(issue.affected_count)} affected · ${titleCase(issue.category)}`}>
      <div className="space-y-3 text-sm" data-testid="technical-drawer">
        <div className="flex flex-wrap items-center gap-2">
          <PriorityIndicator priority={issue.priority} /><SeverityBadge severity={issue.severity} />
          <Badge tone={STATUS_TONE[issue.status]} title={issue.status_reason ?? undefined}>{issue.status_label}</Badge>
          <Badge tone={CONF_TONE[m.confidence]} title={m.confidence_reason}>Confidence: {m.confidence_label}</Badge>
          {!issue.scored && <Badge title="Shown as a finding; it does not change the Site Health score.">Not scored</Badge>}
        </div>
        <div data-testid="priority-reasons"><div className="text-xs font-medium text-fg-muted">Why this priority</div>
          <ul className="ml-4 list-disc text-fg">{issue.priority_reasons.map((r: string) => <li key={r}>{r}</li>)}</ul></div>
        <p className="text-fg">{issue.description}</p>
        <div><div className="text-xs font-medium text-fg-muted">Possible impact</div><p className="text-fg">{m.impact}</p></div>
        <div><div className="text-xs font-medium text-fg-muted">How to fix</div><p className="text-fg">{issue.fix}</p></div>
        <div data-testid="method"><div className="text-xs font-medium text-fg-muted">How it was detected</div>
          <p className="text-fg">{m.method_label}: {m.method_detail}</p>
          <p className="text-xs text-fg-muted">Check it yourself: {m.verify}</p></div>
        <div className="text-xs text-fg-muted">First detected {issue.first_detected ? fmtDate(issue.first_detected) : NA} · last detected {issue.last_detected ? fmtDate(issue.last_detected) : NA}
          {issue.count_change != null && ` · ${issue.count_change > 0 ? "+" : ""}${fmtInt(issue.count_change)} vs previous crawl`}</div>
        <Card title="Affected URLs" padded={false}>
          {q.isLoading ? <SkeletonRows rows={4} /> : q.error ? <ErrorBox error={q.error} onRetry={() => q.refetch()} /> : (
            <div className={q.isPlaceholderData ? "opacity-60" : ""}>
              <ul className="divide-y divide-line">
                {q.data.items.map((i: any) => (
                  <li key={i.url} className="p-3" data-testid="affected-row">
                    <div className="flex flex-wrap items-center gap-2"><Url href={i.url} label={shortUrl(i.url, base)} />
                      {i.importance?.important && <Badge tone="blue" title={(i.importance.why ?? []).join("; ")}>Important page</Badge>}
                      <Badge tone={STATUS_TONE[i.status]}>{i.status_label}</Badge>
                      <span className="text-xs text-fg-subtle">since {i.first_detected ? fmtDate(i.first_detected) : NA}</span></div>
                    <div className="mt-1"><EvidenceView ev={i.evidence} base={base} /></div>
                    {i.confidence_note && <p className="mt-1 text-xs text-amber-700 dark:text-amber-400">{i.confidence_note}</p>}
                  </li>
                ))}
              </ul>
              <Pagination page={page} perPage={q.data.per_page} total={q.data.total} onPage={setPage} />
            </div>
          )}
        </Card>
        <AiExplain siteId={siteId} crawlId={crawlId} ruleId={issue.rule} base={base} />
      </div>
    </Drawer>
  );
}

export function AiExplain({ siteId, crawlId, ruleId, base }: { siteId: number; crawlId: number; ruleId?: string; base?: string }) {
  const run = useMutation<any>({ mutationFn: () => api.post(`/sites/${siteId}/technical-seo/ai-explain`, { crawl_id: crawlId, rule_id: ruleId ?? null }) });
  const out = run.data;
  return (
    <Card title={ruleId ? "AI explanation" : "AI explanation of the top findings"}
      description="Optional. Uses your configured AI provider. The AI only explains findings above and must cite their evidence; it never adds findings."
      actions={<Button size="sm" icon={<Sparkles className="h-4 w-4" />} loading={run.isPending} onClick={() => run.mutate()}>{out ? "Ask again" : "Explain with AI"}</Button>}>
      {run.error ? <StudioError error={run.error} /> : null}
      {out && (
        <div className="space-y-3 text-sm" data-testid="ai-explain">
          {out.summary && <p className="text-fg">{out.summary}</p>}
          {out.items.map((it: any) => (
            <div key={it.issue} className="rounded-lg border border-line p-3">
              <div className="flex items-center gap-2 font-medium"><PriorityIndicator priority={it.priority} />{it.title}</div>
              <p className="mt-1 text-fg">{it.explanation}</p>
              {it.why_it_matters && <p className="mt-1 text-fg-muted">{it.why_it_matters}</p>}
              <ol className="ml-5 mt-1 list-decimal text-fg">{it.steps.map((s: string, i: number) => <li key={i}>{s}</li>)}</ol>
              {it.verify && <p className="mt-1 text-xs text-fg-muted">Verify: {it.verify}</p>}
              <p className="mt-1 text-xs text-fg-muted">Evidence cited: {it.evidence.join(", ")}{it.urls.length ? ` · ${it.urls.map((u: string) => shortUrl(u, base)).join(", ")}` : ""}</p>
            </div>
          ))}
          {out.cannot_determine?.length > 0 && <Details summary="What the evidence cannot show"><ul className="ml-4 list-disc">{out.cannot_determine.map((c: string) => <li key={c}>{c}</li>)}</ul></Details>}
          {out.numbers_to_verify?.length > 0 && <Notice tone="warn"><span data-testid="numbers-to-verify">Numbers not found in the crawl evidence; check before using: {out.numbers_to_verify.join(", ")}</span></Notice>}
          {out.dropped?.length > 0 && <Details summary={`${out.dropped.length} part(s) of the AI answer were removed`}><ul className="ml-4 list-disc">{out.dropped.map((d: string, i: number) => <li key={i}>{d}</li>)}</ul></Details>}
          <p className="text-xs text-fg-muted">{out.note}</p>
          <AiMeta ai={out.ai} />
        </div>
      )}
    </Card>
  );
}

function Performance({ perf }: { perf: any }) {
  if (!perf?.available) return <Notice>{perf?.message ?? "Core Web Vitals: Not available."}</Notice>;
  return (
    <Card title="Performance (latest PageSpeed results)" description={`${perf.field_label}. ${perf.lab_label}.`} padded={false}>
      <div className="overflow-x-auto" data-testid="performance">
        <table className="w-full text-xs">
          <thead className="text-left text-fg-muted"><tr><th className="p-2">URL</th><th className="p-2">Device</th><th className="p-2">Field data (real users, p75)</th><th className="p-2">Lab test</th></tr></thead>
          <tbody>{perf.results.map((r: any) => (
            <tr key={r.id} className="border-t border-line align-top">
              <td className="break-all p-2">{shortUrl(r.url)}<div className="text-fg-subtle">{r.measured_at ? fmtDate(r.measured_at) : NA}</div></td>
              <td className="p-2">{titleCase(r.strategy)}</td>
              <td className="p-2">{r.field.available ? r.field.metrics.map((m: any) => <div key={m.metric}>{m.metric}: {m.available ? `${m.value}${m.unit ? ` ${m.unit}` : ""}` : NA}</div>) : <span className="text-fg-subtle">{r.field.message ?? NA}</span>}</td>
              <td className="p-2">{r.lab.available ? r.lab.metrics.map((m: any) => <div key={m.metric}>{m.metric}: {m.available ? `${m.value}${m.unit ? ` ${m.unit}` : ""}` : NA}</div>) : <span className="text-fg-subtle">{NA}</span>}</td>
            </tr>))}</tbody>
        </table>
      </div>
    </Card>
  );
}

export function TechnicalSeo({ siteId, crawlId, base }: { siteId: number; crawlId: number; base?: string }) {
  const [category, setCategory] = useState("");
  const [priority, setPriority] = useState("");
  const [status, setStatus] = useState("");
  const [search, setSearch] = useState("");
  const [open, setOpen] = useState<any>(null);
  const q = useQuery<any>({
    queryKey: ["technical-seo", siteId, crawlId, category, priority, status, search],
    queryFn: () => api.get(`/sites/${siteId}/technical-seo`, { crawl_id: crawlId, category: category || undefined, priority: priority || undefined, status: status || undefined, q: search || undefined }),
    placeholderData: keepPreviousData,
  });
  if (q.isLoading) return <SkeletonRows rows={6} />;
  if (q.error) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  const d = q.data;
  const bp = d.counts.by_priority;
  const active = !!(category || priority || status || search);
  const reset = () => { setCategory(""); setPriority(""); setStatus(""); setSearch(""); };

  return (
    <div className="space-y-3" data-testid="technical-seo">
      <StatStrip items={[
        { label: "Issue types", value: fmtInt(d.counts.issue_types) },
        { label: "Critical / high priority", value: `${fmtInt(bp.critical)} / ${fmtInt(bp.high)}`, tone: bp.critical ? "bad" : bp.high ? "warn" : undefined },
        { label: "New since last crawl", value: d.previous_crawl ? fmtInt(d.counts.by_status.new ?? 0) : NA, tooltip: "Needs a previous crawl to compare with." },
        { label: "Resolved", value: d.previous_crawl ? fmtInt(d.counts.resolved) : NA },
        { label: "Pages crawled", value: fmtInt(d.crawl.pages) },
      ]} />
      {d.limitations?.length > 0 && (
        <Notice tone="info"><ul className="ml-4 list-disc" data-testid="limitations">{d.limitations.map((l: string) => <li key={l}>{l}</li>)}</ul></Notice>
      )}
      <Card title="Technical findings" description={d.priority_note} padded={false}>
        <div className="border-b border-line px-4 py-2.5">
          <FilterBar active={active} onReset={reset}>
            <Select aria-label="Category" value={category} onChange={(e) => setCategory(e.target.value)}>
              <option value="">All categories</option>{Object.keys(d.counts.by_category ?? {}).sort().map((c: string) => <option key={c} value={c}>{titleCase(c)}</option>)}
            </Select>
            <Select aria-label="Priority" value={priority} onChange={(e) => setPriority(e.target.value)}>
              <option value="">All priorities</option>{["critical", "high", "medium", "low"].map((p) => <option key={p} value={p}>{titleCase(p)}</option>)}
            </Select>
            <Select aria-label="Status" value={status} onChange={(e) => setStatus(e.target.value)}>
              <option value="">Any status</option>{["new", "recurring", "still_present", "new_check"].map((s) => <option key={s} value={s}>{titleCase(s)}</option>)}
            </Select>
            <SearchInput value={search} onChange={setSearch} placeholder="Search findings…" />
          </FilterBar>
        </div>
        {d.issues.length === 0 ? <EmptyState title={active ? "No findings match these filters" : "No technical findings in this crawl"} /> : (
          <ul className={`divide-y divide-line ${q.isPlaceholderData ? "opacity-60" : ""}`}>
            {d.issues.map((i: any) => (
              <li key={i.rule}>
                <button data-testid="technical-row" onClick={() => setOpen(i)} className="flex w-full flex-wrap items-center gap-x-3 gap-y-1 p-3 text-left hover:bg-surface-3">
                  <PriorityIndicator priority={i.priority} className="w-20" />
                  <span className="min-w-[12rem] flex-1 font-medium text-fg">{i.title}</span>
                  <Badge>{titleCase(i.category)}</Badge>
                  <Badge tone={STATUS_TONE[i.status]}>{i.status_label}</Badge>
                  <Badge tone={CONF_TONE[i.meta.confidence]} title={i.meta.confidence_reason}>{i.meta.confidence_label}</Badge>
                  <span className="w-28 shrink-0 whitespace-nowrap text-right text-xs tabular-nums text-fg-muted">{fmtInt(i.affected_count)} affected{i.important_affected ? ` · ${fmtInt(i.important_affected)} key` : ""}</span>
                  <span className="basis-full pl-[5.75rem] text-xs text-fg-muted">{i.priority_reasons[0]}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
        {active && <p className="p-3 text-xs text-fg-muted">Showing {fmtInt(d.filtered?.shown)} of {fmtInt(d.filtered?.total)} issue types.</p>}
      </Card>
      {d.resolved?.length > 0 && (
        <Details summary={`Resolved since the previous crawl (${d.resolved.length})`}>
          <ul className="space-y-1 text-sm" data-testid="resolved">{d.resolved.map((r: any) => (
            <li key={r.rule}><Badge tone={STATUS_TONE[r.status]}>{r.status_label}</Badge> {r.title} <span className="text-xs text-fg-muted">({fmtInt(r.previous_count)} before){r.note ? ` · ${r.note}` : ""}</span></li>
          ))}</ul>
        </Details>
      )}
      <AiExplain siteId={siteId} crawlId={crawlId} base={base} />
      <Performance perf={d.performance} />
      <Details summary="Changes in detection logic">
        <ul className="space-y-1 text-xs text-fg-muted" data-testid="detection-changes">
          {d.detection_changes.map((c: any) => <li key={c.version}><span className="font-medium">{c.version}</span> ({c.date}): {c.change}</li>)}
        </ul>
      </Details>
      {open && <IssueDrawer siteId={siteId} crawlId={crawlId} issue={open} base={base} onClose={() => setOpen(null)} />}
    </div>
  );
}
