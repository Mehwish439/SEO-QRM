import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Gauge, Loader2, XCircle } from "lucide-react";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip as ChartTooltip, XAxis, YAxis } from "recharts";
import {
  Badge, Button, Card, chartColors, type Column, DataBadge, DataTable, EmptyState, ErrorBox, Field, Input, Notice, PageHeader,
  ScoreRing, Select, Spinner, Tabs, Url,
} from "../components/ui";
import { api } from "../lib/api";
import { useSite } from "../lib/context";
import { fmtBytes, fmtDateTime, fmtMs, scoreColor, shortUrl, titleCase } from "../lib/format";
import { axisTick, tooltipStyle } from "../components/charts";
import { AuditResults, CrawlerCrossCheck, LighthouseSeoExplanation, SiteSeoOverview } from "./pagespeedSeo";

const CATEGORIES: [string, string][] = [["performance", "Performance"], ["accessibility", "Accessibility"], ["best-practices", "Best practices"], ["seo", "Lighthouse SEO"]];
const FIELD_ORDER = ["LCP", "INP", "CLS", "FCP", "TTFB"];
const METRIC_NAME: Record<string, string> = {
  LCP: "Largest Contentful Paint", INP: "Interaction to Next Paint", CLS: "Cumulative Layout Shift", FCP: "First Contentful Paint",
  TTFB: "Time to First Byte", TBT: "Total Blocking Time", "Speed Index": "Speed Index", TTI: "Time to Interactive", "TTFB (document)": "Server response time",
};
/** What each metric means for a visitor, in plain language. */
const METRIC_HELP: Record<string, string> = {
  LCP: "How long until the main content is visible", INP: "How quickly the page reacts to taps and clicks", CLS: "How much the layout jumps while loading",
  FCP: "How long until anything appears", TTFB: "How long the server takes to start responding", TBT: "How long the page is too busy to respond",
  "Speed Index": "How quickly the visible area fills in", TTI: "When the page becomes reliably usable", "TTFB (document)": "How long the server takes to send the page",
};
const TOPIC_ORDER = ["images", "javascript", "css", "render-blocking", "caching", "server", "layout", "other"];
const TOPIC_LABEL: Record<string, string> = {
  images: "Images", javascript: "JavaScript", css: "CSS", "render-blocking": "Render-blocking resources", caching: "Caching & compression",
  server: "Server & network", layout: "Layout stability & page weight", other: "Other",
};
const SOURCE_LABEL: Record<string, string> = { psi_api: "PageSpeed Insights API", local_lighthouse: "Local Lighthouse" };

const ratingTone = (rating: string | null | undefined) => (rating === "good" ? "green" : rating === "needs improvement" ? "amber" : rating === "poor" ? "red" : "gray");
const ratingText = (rating: string | null | undefined) =>
  rating === "good" ? "text-emerald-600 dark:text-emerald-400" : rating === "needs improvement" ? "text-amber-600 dark:text-amber-400" : rating === "poor" ? "text-red-600 dark:text-red-400" : "text-slate-900 dark:text-slate-50";
const metricValue = (label: string, value: number | null | undefined) => (value === null || value === undefined ? "–" : label === "CLS" ? value.toFixed(2) : fmtMs(value));
/** Lighthouse descriptions contain Markdown links and code ticks; show them as plain text. */
const plain = (s: string | null | undefined) => (s ?? "").replace(/\[([^\]]+)\]\([^)]+\)/g, "$1").replace(/`/g, "");

function MetricTile({ label, value, rating, sub }: { label: string; value: string; rating?: string | null; sub?: string }) {
  return (
    <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-semibold text-slate-700 dark:text-slate-200" title={METRIC_NAME[label]}>{label}</span>
        {rating && <Badge tone={ratingTone(rating)}>{rating}</Badge>}
      </div>
      <div className={`mt-1 text-xl font-semibold tabular-nums ${ratingText(rating)}`}>{value}</div>
      <div className="mt-0.5 text-xs leading-snug text-slate-500 dark:text-slate-400" title={METRIC_NAME[label]}>{sub ?? METRIC_HELP[label] ?? METRIC_NAME[label] ?? ""}</div>
    </div>
  );
}

function FieldData({ result }: { result: any }) {
  const page: Record<string, any> = result.field ?? {};
  const origin: Record<string, any> = result.origin_field ?? {};
  const hasPage = Object.keys(page).length > 0;
  const hasOrigin = Object.keys(origin).length > 0;
  const data = hasPage ? page : origin;
  const labels = FIELD_ORDER.filter((l) => data[l]);
  const cwvPass = ["LCP", "INP", "CLS"].every((l) => data[l]?.rating === "good");
  return (
    <Card title="Core Web Vitals: field data" description="75th percentile of real Chrome users over the last 28 days (Chrome UX Report)"
      actions={hasPage || hasOrigin ? <DataBadge kind="measured" /> : <DataBadge kind="unavailable" />}>
      {!hasPage && !hasOrigin ? (
        <EmptyState icon={<Gauge className="h-6 w-6" />} title={result.field_message ?? "No real-user field data available"}
          description={result.source === "local_lighthouse"
            ? "Local Lighthouse runs produce lab data only. Run the test through the PageSpeed Insights API to see real-user Core Web Vitals."
            : "The Chrome UX Report only covers pages and origins with enough real-user traffic. This URL has not reached that threshold, so only lab data is shown below. Lab data is a simulation, not what your visitors experienced."} />
      ) : (
        <div className="space-y-3">
          {!hasPage && <Notice tone="warn">This URL has too little traffic for page-level field data. The values below are for the whole origin (all pages of the site).</Notice>}
          <div className="flex flex-wrap items-center gap-2 text-sm text-slate-700 dark:text-slate-300">
            {["LCP", "INP", "CLS"].every((l) => data[l]) ? (
              cwvPass ? <><CheckCircle2 className="h-4 w-4 text-emerald-600" /> Core Web Vitals assessment: <strong>passed</strong></>
                : <><XCircle className="h-4 w-4 text-red-600" /> Core Web Vitals assessment: <strong>failed</strong></>
            ) : <span className="text-slate-500 dark:text-slate-400">Not all three Core Web Vitals (LCP, INP, CLS) are available, so no pass/fail assessment is shown.</span>}
            {hasPage && result.field_overall && <Badge tone={result.field_overall === "fast" ? "green" : result.field_overall === "average" ? "amber" : "red"}>overall: {result.field_overall}</Badge>}
          </div>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5">
            {labels.map((l) => <MetricTile key={l} label={l} value={metricValue(l, data[l].p75)} rating={data[l].rating} />)}
          </div>
        </div>
      )}
    </Card>
  );
}

const isOpportunity = (r: any) => !!(r.savings_ms || r.savings_bytes || Object.values(r.metric_savings ?? {}).some((v) => typeof v === "number" && v > 0));

function Recommendations({ recs, empty }: { recs: any[]; empty?: string }) {
  const topics = TOPIC_ORDER.filter((t) => recs.some((r) => (TOPIC_ORDER.includes(r.topic) ? r.topic : "other") === t));
  const [open, setOpen] = useState<string | null>(null);
  if (!recs.length) return <EmptyState title="Nothing to fix here" description={empty ?? "Lighthouse found no audits scoring below 90 for this page."} />;
  return (
    <div className="space-y-3">
      {topics.map((topic) => {
        const group = recs.filter((r) => (TOPIC_ORDER.includes(r.topic) ? r.topic : "other") === topic);
        return (
          <section key={topic}>
            <h3 className="mb-2 flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">
              {TOPIC_LABEL[topic]} <span className="rounded-full bg-slate-100 px-1.5 text-slate-600 dark:bg-slate-800 dark:text-slate-300">{group.length}</span>
            </h3>
            <ul className="divide-y divide-slate-100 rounded-lg border border-slate-200 dark:divide-slate-800 dark:border-slate-800">
              {group.map((r) => {
                const expanded = open === r.id;
                const savings = Object.entries((r.metric_savings ?? {}) as Record<string, number>);
                return (
                  <li key={r.id} className="p-3">
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-2">
                          <span className="h-2 w-2 shrink-0 rounded-full" style={{ background: scoreColor(r.score === null || r.score === undefined ? null : r.score * 100) }} aria-hidden />
                          <span className="text-sm font-medium text-slate-900 dark:text-slate-100">{plain(r.title)}</span>
                        </div>
                        <p className="mt-0.5 line-clamp-2 text-xs leading-relaxed text-slate-600 dark:text-slate-400" title={plain(r.description)}>{plain(r.description)}</p>
                      </div>
                      <div className="flex flex-wrap items-center gap-1">
                        {r.savings_ms ? <Badge tone="orange" title="Estimated load-time saving">save ~{fmtMs(r.savings_ms)}</Badge> : null}
                        {r.savings_bytes ? <Badge tone="orange" title="Estimated transfer-size saving">save ~{fmtBytes(r.savings_bytes)}</Badge> : null}
                        {!r.savings_ms && !r.savings_bytes && r.display ? <Badge>{r.display}</Badge> : null}
                      </div>
                    </div>
                    <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-500 dark:text-slate-400">
                      {(r.expected_impact ?? []).length > 0 && (
                        <span className="flex flex-wrap items-center gap-1">Expected to improve:
                          {savings.length ? savings.map(([m, v]) => <Badge key={m} tone="blue" title={METRIC_NAME[m] ?? m}>{m}{typeof v === "number" ? ` −${m === "CLS" ? v.toFixed(2) : fmtMs(v)}` : ""}</Badge>)
                            : r.expected_impact.map((m: string) => <Badge key={m} tone="blue">{m}</Badge>)}
                        </span>
                      )}
                      {(r.items ?? []).length > 0 && (
                        <button className="font-medium text-brand-700 hover:underline dark:text-brand-300" aria-expanded={expanded} onClick={() => setOpen(expanded ? null : r.id)}>
                          {expanded ? "Hide" : "Show"} {r.items.length} affected item{r.items.length === 1 ? "" : "s"}
                        </button>
                      )}
                    </div>
                    {expanded && (
                      <ul className="mt-2 space-y-1 rounded-md bg-slate-50 p-2 text-xs dark:bg-slate-950">
                        {r.items.map((it: any, i: number) => (
                          <li key={i} className="flex flex-wrap items-start justify-between gap-2">
                            <code className="min-w-0 flex-1 break-all text-slate-700 dark:text-slate-300">{it.item}</code>
                            <span className="shrink-0 tabular-nums text-slate-500 dark:text-slate-400">
                              {[it.wasted_ms ? `−${fmtMs(it.wasted_ms)}` : null, it.wasted_bytes ? `−${fmtBytes(it.wasted_bytes)}` : null, it.total_bytes ? `${fmtBytes(it.total_bytes)} total` : null].filter(Boolean).join(" · ")}
                            </span>
                          </li>
                        ))}
                      </ul>
                    )}
                  </li>
                );
              })}
            </ul>
          </section>
        );
      })}
    </div>
  );
}

/** Latest stored mobile and desktop runs of the same URL side by side; a device that was never tested says so. */
function DeviceComparison({ result, history }: { result: any; history: any[] }) {
  const same = history.filter((h) => h.url === result.url);
  const latest = (s: string) => (result.strategy === s ? result : same.find((h) => h.strategy === s));
  const rows: [string, string, (r: any) => any, (v: any) => string][] = [
    ["performance", "Performance", (r) => r.scores?.performance, (v) => String(v)], ["seo", "SEO", (r) => r.scores?.seo, (v) => String(v)],
    ["lcp", "LCP (lab)", (r) => r.lab?.LCP?.value, (v) => metricValue("LCP", v)], ["cls", "CLS (lab)", (r) => r.lab?.CLS?.value, (v) => metricValue("CLS", v)],
    ["tbt", "TBT (lab)", (r) => r.lab?.TBT?.value, (v) => metricValue("TBT", v)],
  ];
  const m = latest("mobile"); const d = latest("desktop");
  if (!m && !d) return null;
  return (
    <Card title="Mobile and desktop" description="Latest test of this URL on each device. Google mainly uses the mobile version for ranking.">
      <div className="overflow-x-auto">
        <table className="w-full min-w-[420px] text-sm">
          <thead><tr className="text-left text-[11px] uppercase tracking-wide text-slate-500 dark:text-slate-400"><th className="py-1.5 font-medium">Metric</th>
            <th className="py-1.5 text-right font-medium">Mobile</th><th className="py-1.5 text-right font-medium">Desktop</th></tr></thead>
          <tbody>{rows.map(([k, label, get, fmt]) => (
            <tr key={k} className="border-t border-slate-100 dark:border-slate-800"><td className="py-1.5 text-slate-600 dark:text-slate-300">{label}</td>
              {[m, d].map((r, i) => { const v = r ? get(r) : null; return <td key={i} className="py-1.5 text-right font-medium tabular-nums">{r ? (v === null || v === undefined ? <span className="text-slate-400">Not available</span> : fmt(v)) : <span className="text-xs font-normal text-slate-400">Not tested</span>}</td>; })}</tr>))}
          </tbody>
        </table>
      </div>
      <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">{m ? `Mobile tested ${fmtDateTime(m.created_at)}` : "Mobile not tested yet"} · {d ? `desktop tested ${fmtDateTime(d.created_at)}` : "desktop not tested yet"}. Lab values vary between runs.</p>
    </Card>
  );
}

/** Exactly which URL, device, source and time a result belongs to. */
function TestDetails({ result }: { result: any }) {
  const requested = result.requested_url ?? result.url;
  const final = result.final_url ?? requested;
  const redirected = final && requested && final.replace(/\/$/, "") !== requested.replace(/\/$/, "");
  const device = result.strategy ?? result.form_factor;
  const mismatch = result.form_factor && result.strategy && result.form_factor !== result.strategy;
  const rows: [string, React.ReactNode][] = [
    ["Tested URL", <Url key="u" href={requested} />],
    ...(redirected ? [["Final URL", <Url key="f" href={final} />] as [string, React.ReactNode]] : []),
    ["Device", <span key="d">{titleCase(device ?? "")}{result.form_factor && !mismatch ? " (confirmed by Lighthouse)" : ""}</span>],
    ["Source", SOURCE_LABEL[result.source] ?? result.source],
    ["Tested at", fmtDateTime(result.fetch_time ?? result.created_at)],
    ...(result.lighthouse_version ? [["Lighthouse", result.lighthouse_version] as [string, React.ReactNode]] : []),
  ];
  return (
    <div className="mb-4">
      <dl className="grid grid-cols-1 gap-x-6 gap-y-1 text-sm sm:grid-cols-2 lg:grid-cols-3" data-testid="test-details">
        {rows.map(([k, v]) => (
          <div key={k} className="flex min-w-0 gap-2"><dt className="shrink-0 text-slate-500 dark:text-slate-400">{k}:</dt><dd className="min-w-0 truncate font-medium text-slate-800 dark:text-slate-200">{v}</dd></div>
        ))}
      </dl>
      {mismatch && <div className="mt-2"><Notice tone="warn">Lighthouse reports the {result.form_factor} form factor for this {result.strategy} test.</Notice></div>}
    </div>
  );
}

function Result({ result, history = [] }: { result: any; history?: any[] }) {
  const lab: Record<string, any> = result.lab ?? {};
  return (
    <div className="space-y-3">
      <Card title="Lighthouse scores for this URL" description="Scores exactly as returned by Lighthouse. They apply only to the URL and device below.">
        <TestDetails result={result} />
        {result.runtime_error && <div className="mb-3"><Notice tone="warn">Lighthouse reported a problem while loading the page: {result.runtime_error}</Notice></div>}
        {(result.parse_warnings ?? []).length > 0 && <div className="mb-3"><Notice tone="warn">Some Lighthouse audits could not be read and are not shown: {result.parse_warnings.join(" ")}</Notice></div>}
        <div className="grid grid-cols-2 justify-items-center gap-3 sm:grid-cols-4">
          {CATEGORIES.map(([id, label]) => (
            <div key={id} className="flex flex-col items-center gap-2 text-center">
              <ScoreRing score={result.scores?.[id]} size={104} label="/ 100" />
              <span className="text-sm font-medium text-slate-700 dark:text-slate-200">{label}</span>
            </div>
          ))}
        </div>
        <LighthouseSeoExplanation result={result} />
      </Card>
      <FieldData result={result} />
      <DeviceComparison result={result} history={history} />
      <Card title="Lab metrics" description="One simulated load · for debugging, not field data" actions={<DataBadge kind="measured" />}>
        {Object.keys(lab).length === 0 ? <EmptyState title="No lab metrics" description="The Lighthouse run returned no metric values." /> : (
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7">
            {Object.entries(lab).map(([label, m]) => <MetricTile key={label} label={label} value={m.display ?? metricValue(label, m.value)} rating={m.rating} />)}
          </div>
        )}
      </Card>
      <Card title="Opportunities" description="Fixes with an estimated time or size saving, largest first" actions={<DataBadge kind="estimated" />}>
        <Recommendations recs={(result.recommendations ?? []).filter(isOpportunity)} empty="Lighthouse estimated no time or size savings for this page." />
      </Card>
      <Card title="Diagnostics" description="Other audits scoring below 90: no direct saving estimate, but worth reviewing">
        <Recommendations recs={(result.recommendations ?? []).filter((r: any) => !isOpportunity(r))} empty="No other audits scored below 90." />
      </Card>
      <AuditResults key={result.id} result={result} />
      <CrawlerCrossCheck resultId={result.id} />
    </div>
  );
}

export default function PageSpeed() {
  const { site } = useSite();
  const qc = useQueryClient();
  const status = useQuery({ queryKey: ["pagespeed-status"], queryFn: () => api.get("/pagespeed/status") });
  const [url, setUrl] = useState<string | null>(null);
  const [strategy, setStrategy] = useState<"mobile" | "desktop">("mobile");
  const [source, setSource] = useState<"psi" | "local">("psi");
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [elapsed, setElapsed] = useState(0);
  const resultRef = useRef<HTMLDivElement>(null);
  const effectiveUrl = url ?? site?.url ?? "";
  const siteId = site?.id;

  useEffect(() => { setUrl(null); setSelectedId(null); }, [siteId]);

  const history = useQuery({ queryKey: ["pagespeed-history", siteId ?? null], queryFn: () => api.get<any[]>("/pagespeed/history", { site_id: siteId, limit: 100 }) });
  const detail = useQuery({ queryKey: ["pagespeed-result", selectedId], queryFn: () => api.get(`/pagespeed/${selectedId}`), enabled: selectedId !== null, staleTime: Infinity });
  const run = useMutation({
    mutationFn: () => api.post("/pagespeed/run", { url: effectiveUrl.trim(), strategy, source, site_id: siteId ?? null }),
    onSuccess: (data) => {
      qc.setQueryData(["pagespeed-result", data.id], data);
      setSelectedId(data.id);
      void qc.invalidateQueries({ queryKey: ["pagespeed-history"] });
      void qc.invalidateQueries({ queryKey: ["seo-overview"] });
    },
  });
  useEffect(() => {
    if (!run.isPending) return;
    setElapsed(0);
    const t = setInterval(() => setElapsed((s) => s + 1), 1000);
    return () => clearInterval(t);
  }, [run.isPending]);

  const localAvailable = !!status.data?.local_lighthouse;
  useEffect(() => { if (status.data && !localAvailable && source === "local") setSource("psi"); }, [status.data, localAvailable, source]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    run.mutate();
  };

  const rows: any[] = history.data ?? [];
  const chart = [...rows].reverse().filter((r) => typeof r.scores?.performance === "number")
    .map((r) => ({ t: fmtDateTime(r.created_at), [r.strategy]: r.scores.performance, url: r.url }));
  const strategies = Array.from(new Set(rows.map((r) => r.strategy as string)));
  const scoreCell = (v: number | null | undefined) => (v === null || v === undefined ? <span className="text-slate-400">–</span> : <span className="font-medium tabular-nums" style={{ color: scoreColor(v) }}>{v}</span>);
  const columns: Column<any>[] = [
    { key: "when", header: "Tested", render: (r) => <span className={r.id === selectedId ? "font-semibold text-brand-700 dark:text-brand-300" : ""}>{fmtDateTime(r.created_at)}</span> },
    { key: "url", header: "URL", render: (r) => <span className="block max-w-xs truncate" title={r.url}>{shortUrl(r.url, site?.url)}</span> },
    { key: "strategy", header: "Device", render: (r) => <Badge>{r.strategy}</Badge> },
    { key: "source", header: "Source", render: (r) => SOURCE_LABEL[r.source] ?? r.source },
    { key: "perf", header: "Perf.", align: "right", render: (r) => scoreCell(r.scores?.performance) },
    { key: "a11y", header: "A11y", align: "right", render: (r) => scoreCell(r.scores?.accessibility) },
    { key: "bp", header: "Best pr.", align: "right", render: (r) => scoreCell(r.scores?.["best-practices"]) },
    { key: "seo", header: "LH SEO", align: "right", render: (r) => scoreCell(r.scores?.seo) },
    { key: "lcp", header: "LCP (lab)", align: "right", render: (r) => metricValue("LCP", r.lab?.LCP?.value) },
    { key: "cls", header: "CLS (lab)", align: "right", render: (r) => metricValue("CLS", r.lab?.CLS?.value) },
  ];

  return (
    <>
      <PageHeader title="PageSpeed" icon={<Gauge />} description="Lighthouse scores, real-user Core Web Vitals and prioritised fixes for any public URL, on mobile and desktop" />

      {siteId ? <div className="mb-3"><SiteSeoOverview siteId={siteId} /></div> : null}

      <div className="mb-3 grid gap-3 lg:grid-cols-3">
        <Card title="Run a test" className="lg:col-span-2">
          <form onSubmit={submit} className="space-y-3">
            <div className="grid gap-3 sm:grid-cols-4">
              <Field label="URL" className="sm:col-span-4">
                <Input type="url" required value={effectiveUrl} onChange={(e) => setUrl(e.target.value)} placeholder="https://example.com/" disabled={run.isPending} />
              </Field>
              <Field label="Device" className="sm:col-span-1">
                <Select value={strategy} onChange={(e) => setStrategy(e.target.value as "mobile" | "desktop")} disabled={run.isPending}>
                  <option value="mobile">Mobile</option>
                  <option value="desktop">Desktop</option>
                </Select>
              </Field>
              <Field label="Source" className="sm:col-span-3" hint={!localAvailable && status.data ? "Local Lighthouse is not installed on the server." : undefined}>
                <Select value={source} onChange={(e) => setSource(e.target.value as "psi" | "local")} disabled={run.isPending}>
                  <option value="psi">PageSpeed Insights API (lab + field data, public URLs only)</option>
                  <option value="local" disabled={!localAvailable}>Local Lighthouse (lab data only){localAvailable ? "" : " (unavailable)"}</option>
                </Select>
              </Field>
            </div>
            <div className="flex flex-wrap items-center gap-3">
              <Button type="submit" variant="primary" loading={run.isPending} icon={<Gauge className="h-4 w-4" />}>{run.isPending ? "Testing…" : "Run test"}</Button>
              {run.isPending && (
                <span className="inline-flex items-center gap-2 text-sm text-slate-600 dark:text-slate-300" role="status">
                  <Loader2 className="h-4 w-4 animate-spin" /> Lighthouse is loading and measuring the page. This usually takes 15 to 60 seconds ({elapsed} s).
                </span>
              )}
            </div>
            {run.error ? <ErrorBox error={run.error} onRetry={() => run.mutate()} /> : null}
          </form>
        </Card>
        <Card title="Data sources">
          {status.isLoading ? <Spinner /> : status.error ? <ErrorBox error={status.error} onRetry={() => status.refetch()} /> : (
            <div className="space-y-3 text-sm">
              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-700 dark:text-slate-300">PageSpeed Insights API key</span>
                {status.data.psi_key_configured ? <Badge tone="green">configured</Badge> : <Badge tone="amber">not set</Badge>}
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-700 dark:text-slate-300">Local Lighthouse CLI</span>
                {localAvailable ? <Badge tone="green">available</Badge> : <Badge>not installed</Badge>}
              </div>
              <ul className="list-disc space-y-1 pl-4 text-xs text-slate-500 dark:text-slate-400">
                {(status.data.notes ?? []).map((n: string, i: number) => <li key={i}>{n}</li>)}
              </ul>
              {!status.data.psi_key_configured && <Link to="/settings" className="text-xs font-medium text-brand-700 hover:underline dark:text-brand-300">Add an API key in Settings</Link>}
            </div>
          )}
        </Card>
      </div>

      <div className="mb-4 scroll-mt-4" ref={resultRef}>
        {run.isPending ? (
          <Card><Spinner label={`Running Lighthouse on ${shortUrl(effectiveUrl)}… ${elapsed} s`} /></Card>
        ) : selectedId === null ? (
          <Card><EmptyState icon={<Gauge className="h-6 w-6" />} title="No result selected" description="Run a test above, or pick an earlier run from the history below." /></Card>
        ) : detail.isLoading ? <Card><Spinner label="Loading result…" /></Card>
          : detail.error ? <ErrorBox error={detail.error} onRetry={() => detail.refetch()} />
          : detail.data ? <Result result={detail.data} history={rows} /> : null}
      </div>

      <Card padded={false} title="History" description={site ? `Earlier runs for ${site.name}. Click a row to open it.` : "Your earlier runs. Click a row to open it."}>
        {history.isLoading ? <Spinner /> : history.error ? <div className="p-4"><ErrorBox error={history.error} onRetry={() => history.refetch()} /></div> : (
          <>
            {chart.length > 1 && (
              <div className="border-b border-slate-100 p-4 dark:border-slate-800">
                <div className="mb-2 text-xs font-medium uppercase tracking-wide text-slate-500 dark:text-slate-400">Performance score over time</div>
                <div className="h-56" role="img" aria-label="Performance score over time">
                  <ResponsiveContainer width="100%" height="100%">
                    <LineChart data={chart} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#94a3b833" vertical={false} />
                      <XAxis dataKey="t" tick={axisTick} tickLine={false} axisLine={{ stroke: "#94a3b855" }} minTickGap={40} />
                      <YAxis domain={[0, 100]} tick={axisTick} tickLine={false} axisLine={false} width={36} />
                      <ChartTooltip contentStyle={tooltipStyle} labelStyle={{ color: "#f8fafc" }} itemStyle={{ color: "#f8fafc" }} />
                      {strategies.length > 1 && <Legend wrapperStyle={{ fontSize: 12 }} />}
                      {strategies.map((s, i) => (
                        <Line key={s} type="monotone" dataKey={s} name={`${titleCase(s)} performance`} stroke={chartColors[i % chartColors.length]} strokeWidth={2}
                          dot={{ r: 3 }} activeDot={{ r: 5 }} connectNulls isAnimationActive={false} />
                      ))}
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              </div>
            )}
            <DataTable columns={columns} rows={rows} rowKey={(r) => r.id} dense onRowClick={(r) => { setSelectedId(r.id); resultRef.current?.scrollIntoView?.({ behavior: "smooth", block: "start" }); }}
              empty={<EmptyState title="No runs yet" description="Results of every test you run are kept here so you can track changes over time." />} />
          </>
        )}
      </Card>
    </>
  );
}
