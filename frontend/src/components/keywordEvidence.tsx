import { Badge, Card } from "./ui";

/** Metric states sent by the backend (app/keywords/evidence.py). A value is shown only for AVAILABLE, ESTIMATED and STALE: never 0 for missing data. */
export const STATE_LABEL: Record<string, { label: string; tone: "green" | "amber" | "gray" | "red" | "blue" }> = {
  AVAILABLE: { label: "Measured", tone: "green" },
  ESTIMATED: { label: "Estimate", tone: "amber" },
  STALE: { label: "Stale", tone: "amber" },
  NO_DATA: { label: "No data", tone: "gray" },
  NOT_CHECKED: { label: "Not checked", tone: "gray" },
  UNAVAILABLE: { label: "Unavailable", tone: "gray" },
};

const ROWS: [string, string, (v: any) => string][] = [
  ["intent", "Search intent", (v) => String(v)],
  ["impressions", "Impressions (Search Console)", (v) => Math.round(v).toLocaleString("en-US")],
  ["position", "Average position", (v) => String(v)],
  ["ctr", "CTR", (v) => `${(v * 100).toFixed(1)}%`],
  ["clicks", "Clicks", (v) => Math.round(v).toLocaleString("en-US")],
  ["search_volume", "Avg. monthly searches", (v) => Math.round(v).toLocaleString("en-US")],
  ["difficulty", "SEO difficulty", (v) => `${v}/100`],
  ["competition", "Verified competitors ranking", (v) => String(v)],
  ["trend", "Trending now (RSS)", (v) => String(v)],
];

const FIT: Record<string, string> = {
  verified_service: "Verified service", related: "Related topic", brand: "Your brand", not_verified: "Not a verified service",
  not_offered: "Not offered", unverified_profile: "Fit not confirmed",
};

export function MetricLine({ name, m }: { name: string; m: any }) {
  const row = ROWS.find((r) => r[0] === name);
  const st = STATE_LABEL[m?.status] ?? STATE_LABEL.UNAVAILABLE;
  const hasValue = m && m.value !== null && m.value !== undefined && ["AVAILABLE", "ESTIMATED", "STALE"].includes(m.status);
  const why = [m?.method, m?.source, m?.retrieved ? `retrieved ${String(m.retrieved).slice(0, 10)}` : null, m?.confidence ? `${m.confidence} confidence` : null, m?.explanation]
    .filter(Boolean).join(" · ");
  return (
    <div className="flex items-baseline justify-between gap-2 border-b border-slate-100 py-1 last:border-0 dark:border-slate-800" data-testid={`metric-${name}`} title={why}>
      <dt className="text-xs text-slate-500">{row?.[1] ?? name}</dt>
      <dd className="flex items-center gap-1.5 text-right text-sm font-medium">
        <span>{hasValue ? row![2](m.value) : "Not available"}</span>
        <Badge tone={st.tone}>{st.label}</Badge>
      </dd>
    </div>
  );
}

/** Compact keyword panel: what is measured, what is estimated and what cannot be measured, then one recommendation. */
export function KeywordEvidence({ r }: { r: any }) {
  const m = r.metrics ?? {};
  const rec = r.recommendation ?? {};
  const fit = r.service_fit ?? {};
  const gaps = ROWS.filter(([k]) => m[k] && !["AVAILABLE", "ESTIMATED", "STALE"].includes(m[k].status)).map(([k, label]) => `${label}: ${m[k].explanation ?? "not available"}`);
  return (
    <div className="grid gap-4 text-sm lg:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)]" data-testid="keyword-evidence">
      <dl>{ROWS.map(([k]) => m[k] && <MetricLine key={k} name={k} m={m[k]} />)}</dl>
      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge tone={fit.status === "verified_service" ? "green" : fit.status === "not_offered" || fit.status === "not_verified" ? "red" : "gray"}>{FIT[fit.status] ?? fit.status}</Badge>
          <Badge tone={r.confidence === "high" ? "green" : r.confidence === "medium" ? "blue" : "gray"}>Confidence: {r.confidence === "not_applicable" ? "n/a" : r.confidence}</Badge>
          {(rec.priority_groups ?? []).slice(0, 3).map((g: any) => <Badge key={g.rank} tone="blue">{g.label}</Badge>)}
        </div>
        <p data-testid="rec-action"><b>Recommended action:</b> {rec.action}</p>
        <p className="text-xs text-slate-600 dark:text-slate-300">{fit.explanation}</p>
        <p className="text-xs"><b>Page:</b> <span className="break-all">{rec.page_coverage?.url ?? "No matching page yet"}</span>{rec.page_coverage?.reason ? ` · ${rec.page_coverage.reason}` : ""}</p>
        <p className="text-xs"><b>Demand:</b> {rec.demand}</p>
        {rec.competition && <p className="text-xs"><b>Competition:</b> {rec.competition}</p>}
        {rec.evidence?.length > 0 && <p className="text-xs"><b>Evidence:</b> {rec.evidence.join(" · ")}</p>}
        {rec.opportunity && <p className="text-xs"><b>Why it matters:</b> {rec.opportunity}</p>}
        {gaps.length > 0 && <details className="text-xs text-slate-500"><summary className="cursor-pointer">What could not be measured ({gaps.length})</summary>
          <ul className="mt-1 list-disc space-y-0.5 pl-4">{gaps.map((g) => <li key={g}>{g}</li>)}</ul></details>}
      </div>
    </div>
  );
}

/** Report level: keywords in evidence order (verified services first, then commercial, local, weak positions, ...) and the ones rejected. */
export function EvidenceSummary({ report }: { report: any }) {
  const order: string[] = report.recommended_order ?? [];
  const rejected: { keyword: string; reason: string }[] = report.rejected_keywords ?? [];
  if (!report.metric_states) return null;
  const rows = new Map<string, any>((report.keywords ?? []).map((r: any) => [r.keyword, r]));
  return (
    <Card title="Recommended keywords, by evidence" description="Ordered by: verified service, commercial intent, local service, impressions with weak positions, improvable pages, supporting topics, genuine gaps. Scores are unchanged.">
      {order.length === 0 ? <p className="text-sm text-slate-500">No keyword has enough evidence of fit to recommend yet. Build and verify the Business Profile so services can be matched.</p> :
        <ol className="list-decimal space-y-1 pl-5 text-sm" data-testid="recommended-order">{order.slice(0, 10).map((k) => {
          const r = rows.get(k) ?? {};
          return <li key={k}><b>{k}</b> <span className="text-xs text-slate-500">· {r.recommendation?.action} · confidence {r.confidence}{r.recommendation?.priority_groups?.[0] ? ` · ${r.recommendation.priority_groups[0].label}` : ""}</span></li>;
        })}</ol>}
      {rejected.length > 0 && <details className="mt-3 text-sm" data-testid="rejected-keywords"><summary className="cursor-pointer text-xs font-medium text-slate-600">Not recommended: {rejected.length} keyword(s) for services the business does not offer or has not verified</summary>
        <ul className="mt-1 space-y-0.5 pl-4 text-xs">{rejected.slice(0, 30).map((x) => <li key={x.keyword}><b>{x.keyword}</b>: {x.reason}</li>)}</ul></details>}
    </Card>
  );
}
