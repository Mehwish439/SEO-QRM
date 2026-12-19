/** Site Health v2 for own-site audits: score, status, coverage, why it changed, related findings, and the calculation.
 *  Every number comes from the backend's stored record (backend/app/audit/site_health.py); nothing is recalculated here. */
import clsx from "clsx";
import { AlertTriangle, Calculator, CheckCircle2, ChevronDown, History, Link2 } from "lucide-react";
import { type ReactNode, useState } from "react";
import { Link } from "react-router-dom";
import { fmtDateTime, fmtInt, fmtNum, shortUrl } from "../lib/format";
import {
  type Breakdown, fmtPoints, type HealthChange, type HealthRecord, type HealthSummary, healthOf, type SiteHealthPayload, STATUS_LABEL,
  type Tier, TIER_LABEL, TIER_ONE,
} from "../lib/scoring";
import { BigScore, Delta } from "./auditScore";
import { ScopeChangeNotice } from "./crawlScope";
import { Badge, Card, Notice, Tooltip, Url } from "./ui";

const STATUS_TONE: Record<string, string> = { complete: "green", provisional: "amber", not_available: "gray", legacy: "gray" };
const TIER_TONE: Record<Tier, string> = { error: "red", warning: "amber", notice: "blue", not_verified: "gray" };
const TIER_TEXT: Record<Tier, string> = {
  error: "text-red-600 dark:text-red-400", warning: "text-amber-600 dark:text-amber-400", notice: "text-blue-600 dark:text-blue-400",
  not_verified: "text-slate-500 dark:text-slate-400",
};
const toneText = { good: "text-emerald-700 dark:text-emerald-400", warn: "text-amber-700 dark:text-amber-400", bad: "text-red-700 dark:text-red-400", none: "text-slate-500" };

/** "Site Health v2 · Provisional" or "Legacy v1 score": always shown next to a score so the two are never confused. */
export function ScoreLabel({ health, className }: { health: HealthSummary | null | undefined; className?: string }) {
  if (!health) return null;
  return (
    <span className={clsx("inline-flex flex-wrap items-center gap-1", className)}>
      <Badge tone={health.legacy ? "gray" : "indigo"} title={health.legacy ? health.provenance_note : "Site Health v2: this platform's own formula"}>{health.label}</Badge>
      {!health.legacy && health.status !== "complete" && <Badge tone={STATUS_TONE[health.status]} title={health.status_reason ?? undefined}>{STATUS_LABEL[health.status]}</Badge>}
      {health.adjusted && <Badge tone="gray" title="Re-checked after the crawl completed; the original score is kept">adjusted</Badge>}
    </span>
  );
}

/** Text form of a headline score: never shows 0 when the score is not available. */
export function scoreText(health: HealthSummary | null | undefined, fallback: number | null = null): string {
  if (health) return health.score === null ? "Not available" : fmtNum(health.score, 1);
  return fallback === null ? "–" : fmtNum(fallback, 1);
}

export function SiteHealthOverview({ crawl, sh, siteUrl, breakdown }: { crawl: any; sh: SiteHealthPayload; siteUrl: string; breakdown: Breakdown | undefined }) {
  const [open, setOpen] = useState(false);
  const s = sh.summary!;
  const rec = sh.detail!.current;
  const band = healthOf(s.score);
  const prev = sh.previous;
  return (
    <Card padded={false}>
      <div className="grid gap-5 p-4 md:grid-cols-[auto_1fr]">
        <div className="flex flex-col items-center gap-1" data-testid="site-health-score">
          <BigScore score={s.score} />
          {s.score === null ? <span className="text-sm font-semibold text-slate-600 dark:text-slate-300">Not available</span>
            : <span className={clsx("text-sm font-semibold", toneText[band.tone])}>{band.label}</span>}
          <ScoreLabel health={s} className="justify-center" />
        </div>
        <div className="min-w-0 space-y-3">
          <div>
            <p className="text-sm text-slate-600 dark:text-slate-300">{s.score === null ? s.status_reason : band.text}</p>
            {s.status === "provisional" && <p className="mt-0.5 text-xs text-amber-700 dark:text-amber-400">Provisional: {s.status_reason}</p>}
            <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400"><Url href={siteUrl} /> · audited {fmtDateTime(crawl.finished_at)} · crawl #{crawl.id}</p>
          </div>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4" aria-label="Issue types by tier">
            {(["error", "warning", "notice", "not_verified"] as Tier[]).map((t) => (
              <div key={t} className="rounded-lg border border-slate-200 px-3 py-1.5 dark:border-slate-800">
                <div className={clsx("text-xs font-semibold", TIER_TEXT[t])}>{TIER_LABEL[t]}</div>
                <div className="text-base font-semibold tabular-nums text-slate-900 dark:text-slate-100">{fmtInt(rec.counts[t]?.types ?? 0)}
                  <span className="ml-1 text-xs font-normal text-slate-500">type{(rec.counts[t]?.types ?? 0) === 1 ? "" : "s"}</span></div>
                <div className="text-[11px] text-slate-500 dark:text-slate-400">{t === "notice" ? "never reduce the score" : t === "not_verified" ? "not counted as checked" : `${fmtInt(rec.counts[t]?.findings ?? 0)} affected URLs`}</div>
              </div>
            ))}
          </div>
          <dl className="grid grid-cols-2 gap-x-6 gap-y-2 sm:grid-cols-3">
            <Fact label="Pages checked" value={`${fmtInt(rec.coverage.assessed)} of ${fmtInt(rec.coverage.discovered)}`}
              hint={rec.coverage.percent === null ? "Not available" : `${fmtNum(rec.coverage.percent, 1)}% of discovered URLs`} />
            <Fact label="Previous audit" value={prev ? scoreText(prev) : "None yet"}
              hint={prev ? <>{prev.legacy ? "Legacy v1 · " : ""}<ChangeText change={sh.change} /></> : "Re-audit to compare"} />
            <Fact label="Legacy v1 score" value={s.legacy_v1_score === null ? "Not available" : fmtNum(s.legacy_v1_score, 1)}
              hint={<span>Previous formula, used in competitor comparison <Tooltip text="Competitor screens compare websites with the legacy v1 score, on both sides, so that comparison stays like-for-like. It is not Site Health v2." /></span>} />
          </dl>
          {s.adjusted && (
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Adjusted after {fmtInt(s.adjustments)} re-check{s.adjustments === 1 ? "" : "s"}. Original score at completion: <b className="tabular-nums">{scoreText({ ...s, score: s.original_score })}</b> (kept unchanged).
            </p>
          )}
        </div>
      </div>
      <button onClick={() => setOpen(!open)} aria-expanded={open}
        className="flex w-full items-center gap-2 border-t border-slate-100 px-4 py-2 text-left text-sm font-medium text-brand-700 hover:bg-slate-50 dark:border-slate-800 dark:text-brand-300 dark:hover:bg-slate-800/40">
        <Calculator className="h-4 w-4" /> How was this score calculated?
        <ChevronDown className={clsx("ml-auto h-4 w-4 transition-transform", open && "rotate-180")} />
      </button>
      {open && <div className="border-t border-slate-100 p-4 dark:border-slate-800"><HealthCalculation sh={sh} breakdown={breakdown} /></div>}
    </Card>
  );
}

function ChangeText({ change }: { change: HealthChange | null }) {
  if (!change) return null;
  if (change.scope_changed) return <span className="text-amber-700 dark:text-amber-400">scope corrected, not comparable</span>;
  if (change.formula_changed) return <span className="text-amber-700 dark:text-amber-400">formula changed, not comparable</span>;
  return <Delta value={change.change} />;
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

export function HealthCalculation({ sh, breakdown }: { sh: SiteHealthPayload; breakdown: Breakdown | undefined }) {
  const [showAll, setShowAll] = useState(false);
  const rec = sh.detail!.current;
  const all = rec.deductions;
  const top = showAll ? all : all.slice(0, 10);
  const w = rec.weights;
  return (
    <div className="space-y-3 text-sm">
      <ol className="space-y-2 text-slate-700 dark:text-slate-300">
        <li><span className="font-medium text-slate-900 dark:text-slate-100">1. Each issue type counts once.</span> Repeats on the same page, or across pages, do not multiply it.</li>
        <li><span className="font-medium text-slate-900 dark:text-slate-100">2. Errors and Warnings deduct by severity and spread:</span> weight × (0.5 + 0.5 × √share of the {fmtInt(rec.scored_pages)} scored pages).
          Weights: critical {w.critical} · high {w.high} · medium {w.medium} · low {w.low}. One page costs half the weight; every page costs the full weight. Site-wide checks count as every page.</li>
        <li><span className="font-medium text-slate-900 dark:text-slate-100">3. Notices and unverified findings never deduct,</span> and URLs that could not be checked are never counted as checked.</li>
        <li><span className="font-medium text-slate-900 dark:text-slate-100">Result:</span>{" "}
          <span className="tabular-nums">100 − {fmtNum(rec.points_total, 1)} = <b>{rec.computed_score === null ? "Not available" : fmtNum(rec.computed_score, 1)}</b></span>
          {rec.score === null && rec.computed_score !== null && <span className="ml-1 text-xs text-slate-500">(not shown as the score: {rec.status_reason})</span>}
          {breakdown && (breakdown.reconciled
            ? <span className="ml-2 inline-flex items-center gap-1 text-xs text-emerald-700 dark:text-emerald-400"><CheckCircle2 className="h-3.5 w-3.5" />matches the stored score</span>
            : <span className="ml-2 inline-flex items-center gap-1 text-xs text-amber-700 dark:text-amber-400"><AlertTriangle className="h-3.5 w-3.5" />the parts do not add up to the stored score</span>)}
        </li>
      </ol>
      {all.length > 0 && (
        <div>
          <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">Top issues affecting the score</h3>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="text-xs text-slate-500 dark:text-slate-400"><tr>
                <th className="py-1.5 pr-3 font-medium">Issue type</th><th className="py-1.5 pr-3 font-medium">Tier</th>
                <th className="py-1.5 pr-3 text-right font-medium">Pages</th><th className="py-1.5 pr-3 text-right font-medium">Weight × spread</th>
                <th className="py-1.5 text-right font-medium">Points</th></tr></thead>
              <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                {top.map((d) => (
                  <tr key={d.rule}>
                    <td className="py-1.5 pr-3"><Link to={`/audit/issues/${d.rule}`} className="text-slate-800 hover:underline dark:text-slate-200">{d.title}</Link></td>
                    <td className="py-1.5 pr-3"><Badge tone={TIER_TONE[d.tier]}>{TIER_ONE[d.tier]} · {d.severity}</Badge></td>
                    <td className="py-1.5 pr-3 text-right tabular-nums">{d.site_wide ? "site-wide" : fmtInt(d.affected)}</td>
                    <td className="py-1.5 pr-3 text-right tabular-nums text-slate-500">{d.weight} × {d.factor.toFixed(2)}</td>
                    <td className="py-1.5 text-right font-medium tabular-nums">−{fmtPoints(d.points)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {all.length > 10 && (
            <button onClick={() => setShowAll(!showAll)} className="mt-2 text-sm font-medium text-brand-700 hover:underline dark:text-brand-300">
              {showAll ? "Show the top 10 only" : `Show all ${all.length} issue types`}
            </button>
          )}
          <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">Points are rounded to 0.1; the score is calculated from the unrounded values.</p>
        </div>
      )}
      {rec.notices.length > 0 && (
        <p className="text-xs text-slate-600 dark:text-slate-400"><b>Notices (no effect on the score):</b> {rec.notices.map((n) => `${n.title} (${n.site_wide ? "site-wide" : fmtInt(n.affected)})`).join(" · ")}</p>
      )}
      {rec.not_verified.length > 0 && (
        <p className="text-xs text-slate-600 dark:text-slate-400"><b>Not verified (no effect on the score, not counted as checked):</b> {rec.not_verified.map((n) => `${n.title} (${fmtInt(n.affected)})`).join(" · ")}</p>
      )}
      <AdjustmentLog sh={sh} />
      <p className="text-xs text-slate-500 dark:text-slate-400">{sh.formula}</p>
    </div>
  );
}

function AdjustmentLog({ sh }: { sh: SiteHealthPayload }) {
  const adj = sh.detail?.adjustments ?? [];
  if (!adj.length) return null;
  return (
    <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
      <div className="mb-1 flex items-center gap-1.5 text-xs font-semibold text-slate-600 dark:text-slate-300"><History className="h-3.5 w-3.5" />Changes after the crawl completed (the original record is kept)</div>
      <ul className="space-y-0.5 text-xs text-slate-600 dark:text-slate-400">
        <li>Original at completion: <b className="tabular-nums">{sh.detail!.original.score === null ? "Not available" : fmtNum(sh.detail!.original.score, 1)}</b></li>
        {adj.map((a: any, i: number) => (
          <li key={i}>{fmtDateTime(a.at)} · {a.reason}{a.url ? <> · <span className="break-all">{a.url}</span></> : null}: {a.v2_before === null ? "Not available" : fmtNum(a.v2_before, 1)} → <b>{a.v2_after === null ? "Not available" : fmtNum(a.v2_after, 1)}</b></li>
        ))}
      </ul>
    </div>
  );
}

/** Which discovered URLs were checked, and which were not (never counted as checked). Sitemap coverage is shown separately. */
export function CoverageCard({ rec }: { rec: HealthRecord }) {
  const c = rec.coverage;
  const rows: [string, number | string, string][] = [
    ["Checked successfully", c.assessed, "Fetched with a definitive answer and analysed"],
    ["Blocked by robots.txt", c.blocked, "Not fetched: robots.txt disallows them"],
    ["Failed", c.failed, "The fetch failed (for example a certificate or protocol error)"],
    ["Unverified", c.unverified, "Timed out, rate-limited (429) or not re-checked in time"],
    ["Access restricted", c.restricted, "The server refused the crawler (401/403)"],
  ];
  return (
    <Card title="Crawl coverage" description="Every discovered URL counts. Only URLs checked successfully count as assessed."
      actions={<Badge tone={STATUS_TONE[rec.status]}>{STATUS_LABEL[rec.status]}</Badge>}>
      <div className="mb-1 flex justify-between text-xs text-slate-600 dark:text-slate-300">
        <span>Assessment coverage</span><span className="tabular-nums"><b>{fmtInt(c.assessed)}</b> of {fmtInt(c.discovered)} discovered URLs · {c.percent === null ? "Not available" : `${fmtNum(c.percent, 1)}%`}</span>
      </div>
      <div className="flex h-2 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800" role="progressbar" aria-label="Assessment coverage"
        aria-valuenow={c.percent ?? 0} aria-valuemin={0} aria-valuemax={100}>
        <div className="h-full rounded-full bg-accent-600" style={{ width: `${c.percent ?? 0}%` }} />
      </div>
      <p className="mt-1 text-[11px] text-slate-500 dark:text-slate-400">Complete at 90% or more with no page limit reached · Provisional from 50% · Not available below 50%.</p>
      <dl className="mt-3 grid grid-cols-1 gap-1 text-sm sm:grid-cols-2">
        {rows.map(([label, v, help]) => (
          <div key={label} className="flex items-center justify-between gap-2 rounded-md px-2 py-1 odd:bg-slate-50 dark:odd:bg-slate-800/40">
            <dt className="text-slate-600 dark:text-slate-300" title={help}>{label}</dt><dd className="font-semibold tabular-nums">{typeof v === "number" ? fmtInt(v) : v}</dd>
          </div>
        ))}
        <div className="flex items-center justify-between gap-2 rounded-md px-2 py-1 odd:bg-slate-50 dark:odd:bg-slate-800/40">
          <dt className="text-slate-600 dark:text-slate-300">Undiscovered</dt>
          <dd className="font-semibold">{c.limit_reached ? "Unknown (page limit reached)" : "None: the crawl finished"}</dd>
        </div>
      </dl>
      <div className="mt-3 border-t border-slate-100 pt-2 text-sm dark:border-slate-800">
        <span className="text-slate-600 dark:text-slate-300">Sitemap coverage (separate): </span>
        {rec.sitemap ? <b className="tabular-nums">{fmtInt(rec.sitemap.reached)} of {fmtInt(rec.sitemap.urls)} sitemap URLs reached ({fmtNum(rec.sitemap.percent, 1)}%)</b>
          : <span className="text-slate-500">Not available (no sitemap URLs found)</span>}
      </div>
    </Card>
  );
}

const KIND_LABEL: Record<string, string> = { new: "New", worse: "Worse", better: "Better", resolved: "Resolved" };

/** Why the score changed since the previous audit: per issue type, from the two stored records. */
export function ScoreChangeCard({ sh }: { sh: SiteHealthPayload }) {
  const prev = sh.previous, change = sh.change;
  if (!prev || !change) return null;
  return (
    <Card title="Why the score changed" description={`Compared with audit #${prev.id}`}>
      {change.scope_changed ? (
        <ScopeChangeNotice change={{ changed: true, reasons: change.scope_reasons ?? [], note: change.note }}>
          <p className="mt-1">The previous audit shows a {prev.label} of {scoreText(prev)}; it is kept as stored and is not subtracted from this score.</p>
        </ScopeChangeNotice>
      ) : change.formula_changed ? (
        <Notice tone="warn">{change.note} The previous audit shows a {prev.label} of {scoreText(prev)}; it is kept as stored and not converted.</Notice>
      ) : change.change === null ? <p className="text-sm text-slate-500">{change.note ?? "Not available"}</p> : !change.items.length ? (
        <p className="text-sm text-slate-500">No issue type changed its deduction. Score change: <Delta value={change.change} /></p>
      ) : (
        <>
          <p className="mb-2 text-sm text-slate-600 dark:text-slate-300">Score change: <Delta value={change.change} /></p>
          <ul className="divide-y divide-slate-100 text-sm dark:divide-slate-800">
            {change.items.slice(0, 12).map((i) => (
              <li key={i.rule} className="flex flex-wrap items-center gap-2 py-1.5">
                <Badge tone={i.points > 0 ? "green" : "red"}>{KIND_LABEL[i.kind]}</Badge>
                <Link to={`/audit/issues/${i.rule}`} className="min-w-0 flex-1 truncate font-medium text-slate-800 hover:underline dark:text-slate-200">{i.title}</Link>
                <span className="text-xs tabular-nums text-slate-500">{fmtInt(i.affected_before)} → {fmtInt(i.affected_after)} pages</span>
                <span className={clsx("w-14 text-right font-semibold tabular-nums", i.points > 0 ? "text-emerald-700 dark:text-emerald-400" : "text-red-700 dark:text-red-400")}>{i.points > 0 ? "+" : ""}{fmtNum(i.points, 1)}</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </Card>
  );
}

/** Findings that share one root URL, so several deductions can be understood together. Every deduction still counts. */
export function RelatedFindings({ rec, base }: { rec: HealthRecord; base?: string }) {
  if (!rec.related.length) return null;
  return (
    <Card title="Related findings" description="Several issue types caused by the same URL. Each one is still a separate deduction; fixing the root URL usually resolves them together.">
      <ul className="space-y-2">
        {rec.related.slice(0, 8).map((g) => (
          <li key={g.url} className="rounded-lg border border-slate-200 px-3 py-2 dark:border-slate-800">
            <div className="flex items-center gap-1.5 text-sm"><Link2 className="h-3.5 w-3.5 text-slate-400" /><Url href={g.url} label={shortUrl(g.url, base)} /></div>
            <div className="mt-1 flex flex-wrap gap-1.5">
              {g.rules.map((r) => <Badge key={r.rule} tone={TIER_TONE[r.tier]} title={`${TIER_ONE[r.tier]}: ${r.urls} URL(s)`}>{r.title} · {fmtInt(r.urls)}</Badge>)}
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}
