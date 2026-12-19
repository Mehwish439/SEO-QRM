/** Site score overview, its calculation, the seven areas, and "What should I fix first?". All figures come from the API. */
import { useQuery } from "@tanstack/react-query";
import clsx from "clsx";
import {
  AlertTriangle, ArrowRight, Calculator, CheckCircle2, ChevronDown, Code2, FileText, Gauge, Image as ImageIcon, Network, ScanSearch, Smartphone,
  TrendingDown, TrendingUp, Minus,
} from "lucide-react";
import { type ReactNode, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { type CrawlSummary } from "../lib/context";
import { fmtDateTime, fmtInt, fmtNum, scoreColor, SEVERITIES, SEVERITY_COLOR, type Severity } from "../lib/format";
import { type Breakdown, fmtPoints, healthOf, PAGE_PENALTY, plainText, type RuleImpact, SITE_PENALTY, UNVERIFIED_RULES } from "../lib/scoring";
import { Badge, Card, Details, Notice, SeverityBadge, Spinner, Tooltip, Url } from "./ui";

export const AREA_ICON: Record<string, ReactNode> = {
  technical: <Code2 className="h-4 w-4" />, onpage: <FileText className="h-4 w-4" />, performance: <Gauge className="h-4 w-4" />,
  mobile: <Smartphone className="h-4 w-4" />, structure: <Network className="h-4 w-4" />, indexability: <ScanSearch className="h-4 w-4" />,
  images: <ImageIcon className="h-4 w-4" />,
};

const toneText = { good: "text-emerald-700 dark:text-emerald-400", warn: "text-amber-700 dark:text-amber-400", bad: "text-red-700 dark:text-red-400", none: "text-slate-500" };

/** Large score ring with one decimal, as stored. */
export function BigScore({ score, size = 128 }: { score: number | null | undefined; size?: number }) {
  const stroke = 10;
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  const pct = score === null || score === undefined ? 0 : Math.max(0, Math.min(100, score)) / 100;
  return (
    <div className="relative inline-flex shrink-0 items-center justify-center" style={{ width: size, height: size }}
      role="img" aria-label={score === null || score === undefined ? "No score" : `SEO score ${fmtNum(score, 1)} out of 100`}>
      <svg width={size} height={size} className="-rotate-90">
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" strokeWidth={stroke} className="stroke-slate-100 dark:stroke-slate-800" />
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" strokeWidth={stroke} strokeLinecap="round" stroke={scoreColor(score)}
          strokeDasharray={c} strokeDashoffset={c * (1 - pct)} className="transition-[stroke-dashoffset] duration-700 ease-out motion-reduce:transition-none" />
      </svg>
      <div className="absolute text-center">
        <div className="text-3xl font-semibold tabular-nums tracking-tight text-slate-900 dark:text-slate-50">{score === null || score === undefined ? "–" : fmtNum(score, 1)}</div>
        <div className="text-xs text-slate-500 dark:text-slate-400">out of 100</div>
      </div>
    </div>
  );
}

export function Delta({ value, unit = "" }: { value: number | null; unit?: string }) {
  if (value === null) return <span className="text-slate-400">–</span>;
  if (Math.abs(value) < 0.05) return <span className="inline-flex items-center gap-1 text-slate-500"><Minus className="h-3.5 w-3.5" />no change</span>;
  const up = value > 0;
  const Icon = up ? TrendingUp : TrendingDown;
  return (
    <span className={clsx("inline-flex items-center gap-1 font-medium tabular-nums", up ? "text-emerald-700 dark:text-emerald-400" : "text-red-700 dark:text-red-400")}>
      <Icon className="h-3.5 w-3.5" aria-hidden />{up ? "+" : ""}{fmtNum(value, 1)}{unit}
    </span>
  );
}

/** Horizontal bar of issue counts per severity (labels carry the meaning; colour is secondary). */
export function SeverityBar({ counts, className }: { counts: Record<string, number>; className?: string }) {
  const total = SEVERITIES.reduce((a, s) => a + (counts[s] ?? 0), 0);
  if (!total) return <div className={clsx("h-1.5 rounded-full bg-slate-100 dark:bg-slate-800", className)} />;
  return (
    <div className={clsx("flex h-1.5 gap-0.5 overflow-hidden rounded-full", className)} role="img"
      aria-label={SEVERITIES.map((s) => `${counts[s] ?? 0} ${s}`).join(", ")}>
      {SEVERITIES.filter((s) => counts[s]).map((s) => <div key={s} style={{ width: `${((counts[s] ?? 0) / total) * 100}%`, background: SEVERITY_COLOR[s] }} title={`${counts[s]} ${s}`} />)}
    </div>
  );
}

/** The score, its health band, crawl facts, previous audit, and an expandable calculation. */
export function ScoreOverview({ crawl, bySeverity, siteUrl, previous, breakdown, breakdownState, scopeChanged = false }: {
  crawl: any; bySeverity: Record<string, number>; siteUrl: string; previous: CrawlSummary | null; scopeChanged?: boolean;
  breakdown: Breakdown | undefined; breakdownState: { isLoading: boolean; error: unknown };
}) {
  const [open, setOpen] = useState(false);
  const health = healthOf(crawl.score);
  const total = SEVERITIES.reduce((a, s) => a + (bySeverity[s] ?? 0), 0);
  // a crawl scope correction changes what was crawled: the two scores are never subtracted
  const change = !scopeChanged && previous?.score !== null && previous?.score !== undefined && crawl.score !== null ? crawl.score - previous.score : null;
  return (
    <Card padded={false}>
      <div className="grid gap-5 p-4 md:grid-cols-[auto_1fr]">
        <div className="flex flex-col items-center gap-1">
          <BigScore score={crawl.score} />
          <span className={clsx("text-sm font-semibold", toneText[health.tone])}>{health.label}</span>
          {crawl.health?.legacy && <Badge tone="gray" title={crawl.health.provenance_note}>Legacy v1 score</Badge>}
        </div>
        <div className="min-w-0 space-y-3">
          <div>
            <p className="text-sm text-slate-600 dark:text-slate-300">{health.text}</p>
            {crawl.health?.legacy && <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">{crawl.health.provenance_note} Audits run from now on use Site Health v2.</p>}
            <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
              <Url href={siteUrl} /> · audited {fmtDateTime(crawl.finished_at)} · crawl #{crawl.id}
            </p>
          </div>
          <dl className="grid grid-cols-2 gap-x-6 gap-y-2 sm:grid-cols-3">
            <Fact label="Pages crawled" value={fmtInt(crawl.pages_crawled)} />
            <Fact label="Issues found" value={fmtInt(total)} hint="One rule on one URL each" />
            <Fact label="Previous audit" value={previous ? (previous.score === null ? "–" : fmtNum(previous.score, 1)) : "None yet"}
              hint={previous ? <>{fmtDateTime(previous.finished_at)} · {scopeChanged ? <span className="text-amber-700 dark:text-amber-400">scope corrected, not comparable</span> : <Delta value={change} />}</> : "Re-audit to compare"} />
          </dl>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            {SEVERITIES.map((s) => (
              <div key={s} className="rounded-lg border border-slate-200 px-3 py-1.5 dark:border-slate-800">
                <div className="flex items-center gap-1.5 text-xs capitalize text-slate-500 dark:text-slate-400">
                  <span className="h-2 w-2 rounded-full" style={{ background: SEVERITY_COLOR[s] }} aria-hidden />{s}
                </div>
                <div className="text-base font-semibold tabular-nums text-slate-900 dark:text-slate-100">{fmtInt(bySeverity[s] ?? 0)}</div>
              </div>
            ))}
          </div>
        </div>
      </div>
      <button onClick={() => setOpen(!open)} aria-expanded={open}
        className="flex w-full items-center gap-2 border-t border-slate-100 px-4 py-2 text-left text-sm font-medium text-brand-700 hover:bg-slate-50 dark:border-slate-800 dark:text-brand-300 dark:hover:bg-slate-800/40">
        <Calculator className="h-4 w-4" /> How was this score calculated?
        <ChevronDown className={clsx("ml-auto h-4 w-4 transition-transform", open && "rotate-180")} />
      </button>
      {open && <div className="border-t border-slate-100 p-4 dark:border-slate-800"><ScoreCalculation crawl={crawl} breakdown={breakdown} state={breakdownState} /></div>}
    </Card>
  );
}

function Fact({ label, value, hint }: { label: string; value: ReactNode; hint?: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-slate-500 dark:text-slate-400">{label}</dt>
      <dd className="text-base font-semibold tabular-nums text-slate-900 dark:text-slate-100">{value}</dd>
      {hint && <dd className="text-xs text-slate-500 dark:text-slate-400">{hint}</dd>}
    </div>
  );
}

export function ScoreCalculation({ crawl, breakdown, state }: { crawl: any; breakdown: Breakdown | undefined; state: { isLoading: boolean; error: unknown } }) {
  const [showAll, setShowAll] = useState(false);
  if (state.isLoading) return <Spinner label="Rebuilding the score from page records…" />;
  if (state.error || !breakdown) return <Notice tone="warn">The calculation could not be loaded. The score itself ({fmtNum(crawl.score, 1)}) is unaffected.</Notice>;
  const b = breakdown;
  const all = b.rules.filter((r) => r.points > 0);
  const top = showAll ? all : all.slice(0, 10);
  return (
    <div className="space-y-3 text-sm">
      <ol className="space-y-2 text-slate-700 dark:text-slate-300">
        <li><span className="font-medium text-slate-900 dark:text-slate-100">1. Each page starts at 100.</span> Every distinct problem on the page removes points by severity:
          {" "}{SEVERITIES.map((s) => `${s} ${PAGE_PENALTY[s]}`).join(" · ")}. A problem counts once per page, however often it appears there.</li>
        <li><span className="font-medium text-slate-900 dark:text-slate-100">2. Page scores are averaged.</span> {fmtInt(b.scoredPages)} pages count;
          {" "}{fmtInt(b.unscoredPages)} do not (redirects, pages that gave no clear answer, and missing pages already counted on the pages linking to them).
          {b.avgPageScore !== null && <> Average page score: <b className="tabular-nums">{fmtNum(b.avgPageScore, 2)}</b>.</>}</li>
        <li><span className="font-medium text-slate-900 dark:text-slate-100">3. Site-wide problems are subtracted once:</span>
          {" "}{SEVERITIES.map((s) => `${s} ${SITE_PENALTY[s]}`).join(" · ")}. This crawl: <b className="tabular-nums">−{fmtNum(b.sitePenalty, 1)}</b>.</li>
        <li><span className="font-medium text-slate-900 dark:text-slate-100">Result:</span>{" "}
          <span className="tabular-nums">{fmtNum(b.avgPageScore, 2)} − {fmtNum(b.sitePenalty, 1)} = <b>{fmtNum(b.computedScore, 1)}</b></span>
          {b.reconciled
            ? <span className="ml-2 inline-flex items-center gap-1 text-xs text-emerald-700 dark:text-emerald-400"><CheckCircle2 className="h-3.5 w-3.5" />matches the stored score</span>
            : <span className="ml-2 inline-flex items-center gap-1 text-xs text-amber-700 dark:text-amber-400"><AlertTriangle className="h-3.5 w-3.5" />does not match the stored score ({fmtNum(crawl.score, 1)}); the breakdown below may be incomplete</span>}
        </li>
      </ol>
      <div>
        <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">Where the {fmtNum(100 - (b.computedScore ?? 0), 1)} points went</h3>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="text-xs text-slate-500 dark:text-slate-400"><tr>
              <th className="py-1.5 pr-3 font-medium">Problem</th><th className="py-1.5 pr-3 font-medium">Severity</th>
              <th className="py-1.5 pr-3 text-right font-medium">Pages counted</th><th className="py-1.5 text-right font-medium">Points</th></tr></thead>
            <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
              {top.map((r) => (
                <tr key={r.id}>
                  <td className="py-1.5 pr-3"><Link to={`/audit/issues/${r.id}`} className="text-slate-800 hover:underline dark:text-slate-200">{r.title}</Link></td>
                  <td className="py-1.5 pr-3"><SeverityBadge severity={r.severity} /></td>
                  <td className="py-1.5 pr-3 text-right tabular-nums">{r.scope === "site" ? "site-wide" : fmtInt(r.pagesScored)}</td>
                  <td className="py-1.5 text-right font-medium tabular-nums">−{fmtPoints(r.points)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {all.length > 10 && (
          <button onClick={() => setShowAll(!showAll)} className="mt-2 text-sm font-medium text-brand-700 hover:underline dark:text-brand-300">
            {showAll ? "Show the top 10 only" : `Show all ${all.length} problems`}
          </button>
        )}
        <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">Points = penalty × pages counted ÷ {fmtInt(b.scoredPages)} scored pages. Figures are rounded; they add up to the full deduction.</p>
      </div>
    </div>
  );
}

/** The seven areas: exact points each removes, issue counts and the main problems. No per-area score is invented. */
export function AreaCards({ breakdown, onOpenArea }: { breakdown: Breakdown; onOpenArea: (areaId: string) => void }) {
  const totalPts = breakdown.areas.reduce((x, a) => x + a.points, 0) || 1;
  return (
    <Card title="Score by area" description="Points each area removes from the site score"
      actions={<Tooltip text="There is no separate 0–100 score per area. Each card shows the exact points that area's problems remove from the site score; the bar is its share of the total deduction." />}>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {breakdown.areas.map((a) => {
          const main = a.rules.filter((r) => !UNVERIFIED_RULES.has(r.id)).slice(0, 2);
          return (
            <button key={a.id} onClick={() => onOpenArea(a.id)}
              className="group flex flex-col rounded-lg border border-slate-200 p-3 text-left transition hover:border-brand-400 hover:shadow-sm focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 dark:border-slate-800">
              <div className="flex items-center gap-2 text-sm font-semibold text-slate-900 dark:text-slate-100">
                <span className="text-slate-500 dark:text-slate-400">{AREA_ICON[a.id]}</span>{a.label}
                <ArrowRight className="ml-auto h-3.5 w-3.5 text-slate-300 transition group-hover:text-brand-500" />
              </div>
              <div className="mt-1 flex items-baseline gap-1.5">
                <span className="text-lg font-semibold tabular-nums text-slate-900 dark:text-slate-100">{a.points ? `−${fmtPoints(a.points)}` : "0"}</span>
                <span className="text-xs text-slate-500 dark:text-slate-400">pts · {fmtInt(a.issues)} issue{a.issues === 1 ? "" : "s"}</span>
                <span className="ml-auto text-[11px] tabular-nums text-slate-500 dark:text-slate-400" title="Share of total deduction">{Math.round((a.points / totalPts) * 100)}%</span>
              </div>
              <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800" role="progressbar" aria-label={`${a.label}: share of total deduction`}
                aria-valuenow={Math.round((a.points / totalPts) * 100)} aria-valuemin={0} aria-valuemax={100}>
                <div className="h-full rounded-full bg-slate-500 transition-[width] duration-500 dark:bg-slate-400" style={{ width: `${(a.points / totalPts) * 100}%` }} />
              </div>
              <SeverityBar counts={a.bySeverity} className="mt-1.5" />
              <ul className="mt-1.5 space-y-0.5 text-xs text-slate-600 dark:text-slate-300">
                {main.length ? main.map((r) => <li key={r.id} className="truncate">• {r.title} ({fmtInt(r.count)})</li>)
                  : <li className="text-slate-400">No problems found here</li>}
              </ul>
              {main[0] && <p className="mt-1 line-clamp-1 text-xs text-slate-500 dark:text-slate-400" title={main[0].fix}><span className="font-medium">Next: </span>{main[0].fix}</p>}
            </button>
          );
        })}
      </div>
    </Card>
  );
}

const EFFORT_TONE: Record<string, string> = { easy: "green", moderate: "amber", hard: "red" };

/** Ranked by the exact points each problem removes, then pages affected, then severity. Unverified findings are excluded. */
export function FixFirst({ breakdown, siteId }: { breakdown: Breakdown; siteId: number }) {
  const recs = useQuery<any>({ queryKey: ["recs-effort", siteId], queryFn: () => api.get(`/sites/${siteId}/recommendations`, { source: "audit", per_page: 500 }) });
  const effort: Record<string, string> = {};
  (recs.data?.items ?? []).forEach((r: any) => { if (r.rule_id && r.difficulty) effort[r.rule_id] = r.difficulty; });
  const order = { critical: 0, high: 1, medium: 2, low: 3 } as Record<Severity, number>;
  const ranked: RuleImpact[] = breakdown.rules.filter((r) => !UNVERIFIED_RULES.has(r.id) && r.countsInScore)
    .sort((a, b) => b.points - a.points || b.pagesTotal - a.pagesTotal || order[a.severity] - order[b.severity]).slice(0, 5);
  return (
    <Card title="What should I fix first?" padded={false} description="Ranked by score points removed, then pages affected and severity"
      actions={<Tooltip text="“Points” is this problem's share of the current score deduction; fixing it removes that deduction at the next audit. Rankings depend on many other factors. Effort labels are estimates." />}>
      {!ranked.length ? <div className="p-4 text-sm text-slate-500">Nothing that affects the score was found.</div> : (
        <ol className="divide-y divide-slate-100 dark:divide-slate-800">
          {ranked.map((r, i) => (
            <li key={r.id} className="grid gap-x-3 gap-y-1 px-3.5 py-2.5 sm:grid-cols-[1.5rem_1fr_auto]">
              <span className="flex h-6 w-6 items-center justify-center rounded-full bg-slate-100 text-xs font-semibold text-slate-700 dark:bg-slate-800 dark:text-slate-200">{i + 1}</span>
              <div className="min-w-0 space-y-0.5">
                <div className="flex flex-wrap items-center gap-2">
                  <Link to={`/audit/issues/${r.id}`} className="font-semibold text-slate-900 hover:underline dark:text-slate-100">{r.title}</Link>
                  <SeverityBadge severity={r.severity} />
                  {effort[r.id] && <Badge tone={EFFORT_TONE[effort[r.id]]} title="Heuristic estimate from the issue type">{effort[r.id]} fix (estimate)</Badge>}
                </div>
                <p className="text-sm text-slate-700 dark:text-slate-300">{plainText(r)}</p>
                <p className="text-sm text-slate-600 dark:text-slate-400"><span className="font-medium text-slate-700 dark:text-slate-300">Fix: </span>{r.fix}</p>
                <Details summary="Why it matters"><p className="text-sm text-slate-600 dark:text-slate-400">{r.description}</p></Details>
              </div>
              <div className="text-sm sm:text-right">
                <div className="font-semibold tabular-nums text-slate-900 dark:text-slate-100">{r.scope === "site" ? "Site-wide" : `${fmtInt(r.pagesTotal)} page${r.pagesTotal === 1 ? "" : "s"}`}</div>
                <div className="text-xs text-slate-500 dark:text-slate-400">−{fmtPoints(r.points)} points</div>
                <Link to={`/audit/issues/${r.id}`} className="mt-1 inline-flex items-center gap-1 text-xs font-medium text-brand-700 hover:underline dark:text-brand-300">See pages <ArrowRight className="h-3 w-3" /></Link>
              </div>
            </li>
          ))}
        </ol>
      )}
    </Card>
  );
}
