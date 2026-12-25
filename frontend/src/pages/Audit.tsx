import { Bug as BugIcon } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { AlertOctagon, AlertTriangle, CheckCircle2, FileDown, Lightbulb } from "lucide-react";
import { useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { AuditHistory } from "../components/auditHistory";
import { AreaCards, FixFirst, ScoreOverview } from "../components/auditScore";
import { IssueExplorer } from "../components/issueExplorer";
import { LinkHealth } from "../components/linkChecks";
import { CrawlScopeCard } from "../components/crawlScope";
import { CoverageCard, RelatedFindings, ScoreChangeCard, SiteHealthOverview } from "../components/siteHealth";
import { TechnicalSeo } from "../components/technicalSeo";
import { Button, Card, ErrorBox, ExportMenu, KeyValue, NeedsCrawl, PageHeader, Spinner, Tabs } from "../components/ui";
import { api, errorMessage } from "../lib/api";
import { type CrawlSummary, useSite } from "../lib/context";
import { fmtDateTime, fmtInt, fmtMs } from "../lib/format";
import { breakdownFromHealth, type RuleGroup, type SiteHealthPayload, type Tier, TIER_LABEL, UNVERIFIED_RULES, useScoreBreakdown } from "../lib/scoring";

type TabId = "overview" | "issues" | "technical" | "history";

function CrawlInfo({ crawlId }: { crawlId: number }) {
  const q = useQuery<any>({ queryKey: ["crawl", crawlId], queryFn: () => api.get(`/crawls/${crawlId}`) });
  if (!q.data) return null;
  const s = q.data.stats ?? {};
  const cfg = q.data.config ?? {};
  const classes = Object.entries(s.status_classes ?? {}).map(([k, v]) => `${v} × ${k}`).join(" · ");
  return (
    <Card title="Crawl information">
      <KeyValue items={[
        ["Started at", q.data.start_url],
        ["Finished", fmtDateTime(q.data.finished_at)],
        ["URLs crawled", `${fmtInt(s.total_urls ?? q.data.pages_crawled)}${s.limit_reached ? " (page limit reached)" : ""}`],
        ["HTML pages", `${fmtInt(s.html_pages)} · ${fmtInt(s.indexable_pages)} indexable`],
        ["HTTP answers", classes || undefined],
        ["Average response", s.avg_response_ms ? `${fmtMs(s.avg_response_ms)} (measured)` : undefined],
        ["Links checked", s.links ? `${fmtInt(s.links.internal)} internal · ${fmtInt(s.links.external)} external` : undefined],
        ["Settings", `max ${fmtInt(cfg.max_urls)} URLs · ${fmtInt(cfg.concurrency)} at a time · ${cfg.respect_robots ? "respects" : "ignores"} robots.txt${cfg.render_js ? " · JavaScript rendered" : ""}`],
      ]} />
    </Card>
  );
}

export default function Audit() {
  const { site, crawlId, loading } = useSite();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const tab = (["overview", "issues", "technical", "history"].includes(params.get("tab") ?? "") ? params.get("tab") : "overview") as TabId;
  const setTab = (t: TabId) => setParams((p) => { p.set("tab", t); return p; }, { replace: true });
  const [area, setArea] = useState(params.get("area") ?? "");
  const [pdfBusy, setPdfBusy] = useState(false);
  const [pdfError, setPdfError] = useState<string | null>(null);
  const q = useQuery<any>({ queryKey: ["issues", crawlId], queryFn: () => api.get(`/crawls/${crawlId}/issues`), enabled: crawlId !== null });
  const crawls = useQuery<CrawlSummary[]>({ queryKey: ["crawls", site?.id], queryFn: () => api.get(`/sites/${site!.id}/crawls`), enabled: !!site });
  const groups: RuleGroup[] | undefined = q.data?.groups;
  const sh: SiteHealthPayload | undefined = q.data?.site_health;
  const v2 = !!sh?.detail;
  // Site Health v2: show the backend's stored deductions. Legacy v1 crawls: rebuild the v1 breakdown as before.
  const v2Breakdown = useMemo(() => (v2 && groups ? breakdownFromHealth(groups, sh!.detail!.current, sh!.summary?.score ?? null) : undefined), [v2, groups, sh]);
  const v1 = useScoreBreakdown(v2 ? null : crawlId, groups, q.data?.crawl?.score);
  const breakdown = v2 ? { data: v2Breakdown, isLoading: false, error: null as unknown, refetch: () => undefined } : v1;

  if (loading) return <Spinner />;
  if (!site || crawlId === null) {
    return <><PageHeader icon={<BugIcon />} title="Site Audit" /><NeedsCrawl hasSite={!!site} running={!!site?.active_crawl} /></>;
  }

  const downloadPdf = async () => {
    setPdfBusy(true);
    setPdfError(null);
    try {
      await api.download(`/crawls/${crawlId}/report.pdf`, undefined, "seo-audit.pdf");
    } catch (e) {
      setPdfError(errorMessage(e));
    } finally {
      setPdfBusy(false);
    }
  };

  const header = (
    <PageHeader icon={<BugIcon />} title="Site Audit" description={<>Latest crawl of <span className="font-medium text-fg">{site.name}</span></>}
      actions={<>
        <Button icon={<FileDown className="h-4 w-4" />} loading={pdfBusy} onClick={downloadPdf}>PDF report</Button>
        <ExportMenu label="Export" formats={[
          { label: "Issues (CSV)", path: `/crawls/${crawlId}/export`, query: { dataset: "issues", format: "csv" } },
          { label: "Issues (Excel)", path: `/crawls/${crawlId}/export`, query: { dataset: "issues", format: "xlsx" } },
          { label: "Broken and unverified links (CSV)", path: `/crawls/${crawlId}/export`, query: { dataset: "broken_links", format: "csv" } },
          { label: "Full audit (Excel)", path: `/crawls/${crawlId}/export`, query: { dataset: "all", format: "xlsx" } },
        ]} />
      </>} />
  );
  if (q.isLoading) return <>{header}<Spinner /></>;
  if (q.error) return <>{header}<ErrorBox error={q.error} onRetry={() => q.refetch()} /></>;

  const crawl = q.data.crawl;
  const previous = (crawls.data ?? []).find((c) => c.status === "completed" && c.id < crawl.id) ?? null;
  const confirmed = (groups ?? []).filter((g) => !UNVERIFIED_RULES.has(g.id)).length;
  const unverified = (groups ?? []).filter((g) => UNVERIFIED_RULES.has(g.id)).reduce((a, g) => a + g.count, 0);
  const openArea = (a: string) => { setArea(a); setTab("issues"); };
  const scopeChange = sh?.scope_change ?? null;

  return (
    <>
      {header}
      {pdfError && <div className="mb-3"><ErrorBox error={pdfError} onRetry={downloadPdf} /></div>}
      <Tabs<TabId> value={tab} onChange={setTab} tabs={[
        { id: "overview", label: "Overview" },
        { id: "issues", label: "Issues", count: confirmed },
        { id: "technical", label: "Technical SEO" },
        { id: "history", label: "History & comparison" },
      ]} />

      {tab === "overview" && (
        <div className="space-y-3">
          {v2 ? <SiteHealthOverview crawl={crawl} sh={sh!} siteUrl={site.url} breakdown={breakdown.data} />
            : <ScoreOverview crawl={crawl} bySeverity={q.data.by_severity ?? {}} siteUrl={site.url} previous={previous}
              breakdown={breakdown.data} breakdownState={{ isLoading: breakdown.isLoading, error: breakdown.error }} scopeChanged={!!scopeChange?.changed} />}
          <CrawlScopeCard scope={crawl.scope} corrected={!!scopeChange?.changed} reasons={scopeChange?.reasons} />
          <IssueGroups groups={groups ?? []} checksTotal={q.data.checks_total} siteId={site.id} onOpen={() => setTab("issues")} byTier={v2} />
          {v2 && <div className="grid items-start gap-3 lg:grid-cols-2"><ScoreChangeCard sh={sh!} /><CoverageCard rec={sh!.detail!.current} /></div>}
          {v2 && <RelatedFindings rec={sh!.detail!.current} base={site.url} />}
          {unverified > 0 && (
            <button onClick={() => setTab("issues")} className="w-full rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-left text-[13px] text-amber-900 hover:bg-amber-100 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-100">
              {fmtInt(unverified)} unconfirmed finding{unverified === 1 ? "" : "s"} (blocked or no answer): see “Needs verification”.
            </button>
          )}
          {breakdown.data && <FixFirst breakdown={breakdown.data} siteId={site.id} />}
          {breakdown.isLoading ? <Card title="Score by area"><Spinner label="Working out each area's share…" /></Card>
            : breakdown.data ? <AreaCards breakdown={breakdown.data} onOpenArea={openArea} />
              : breakdown.error ? <ErrorBox error={breakdown.error} onRetry={() => breakdown.refetch()} /> : null}
          <div className="grid items-start gap-3 lg:grid-cols-2">
            <LinkHealth crawlId={crawlId} onOpen={(rule) => navigate(`/audit/issues/${rule}`)} />
            <CrawlInfo crawlId={crawlId} />
          </div>
        </div>
      )}

      {tab === "issues" && (
        <IssueExplorer crawlId={crawlId} groups={groups ?? []} breakdown={breakdown.data} base={site.url} area={area}
          onArea={(a) => { setArea(a); setParams((p) => { if (a) p.set("area", a); else p.delete("area"); return p; }, { replace: true }); }} />
      )}

      {tab === "technical" && <TechnicalSeo siteId={site.id} crawlId={crawlId} base={site.url} />}

      {tab === "history" && <AuditHistory siteId={site.id} crawlId={crawlId} base={site.url} />}
      <p className="mt-4 text-xs text-fg-subtle">Data: crawl #{crawl.id}. Only effort labels are estimates.</p>
    </>
  );
}

/** Issues grouped the way people read them: critical, warnings, opportunities and checks with no issues, plus fix progress. */
function IssueGroups({ groups, checksTotal, siteId, onOpen, byTier = false }: { groups: RuleGroup[]; checksTotal?: number; siteId: number; onOpen: () => void; byTier?: boolean }) {
  const recs = useQuery<any>({ queryKey: ["recs", siteId, "audit-progress"], queryFn: () => api.get(`/sites/${siteId}/recommendations`, { per_page: 1 }) });
  const sum = (sev: string[]) => { const g = groups.filter((x) => sev.includes(x.severity)); return { checks: g.length, pages: g.reduce((a, x) => a + x.count, 0) }; };
  const crit = sum(["critical"]); const warn = sum(["high", "medium"]); const opp = sum(["low"]);
  const passed = typeof checksTotal === "number" ? Math.max(0, checksTotal - groups.length) : null;
  const by: Record<string, number> = recs.data?.by_status ?? {};
  const resolved = (by.applied ?? 0) + (by.verified ?? 0);
  const unresolved = (by.pending ?? 0) + (by.in_progress ?? 0);
  const tier = (t: Tier) => { const g = groups.filter((x: any) => x.tier === t); return { checks: g.length, pages: g.reduce((a, x) => a + x.count, 0) }; };
  const tierCards = (["error", "warning", "notice", "not_verified"] as Tier[]).map((t) => {
    const v = tier(t);
    return { label: TIER_LABEL[t], value: v.checks, sub: `${fmtInt(v.pages)} affected${t === "notice" ? " · no score effect" : t === "not_verified" ? " · not counted as checked" : ""}`,
      cls: { error: "text-red-600 dark:text-red-400", warning: "text-amber-600 dark:text-amber-400", notice: "text-blue-600 dark:text-blue-400", not_verified: "text-fg-muted" }[t],
      icon: { error: <AlertOctagon className="h-4 w-4" />, warning: <AlertTriangle className="h-4 w-4" />, notice: <Lightbulb className="h-4 w-4" />, not_verified: <CheckCircle2 className="h-4 w-4" /> }[t] };
  });
  const cards: { label: string; value: number | null; sub: string; cls: string; icon: React.ReactNode }[] = byTier ? tierCards : [
    { label: "Critical", value: crit.checks, sub: `${fmtInt(crit.pages)} affected`, cls: "text-red-600 dark:text-red-400", icon: <AlertOctagon className="h-4 w-4" /> },
    { label: "Warnings", value: warn.checks, sub: `${fmtInt(warn.pages)} affected`, cls: "text-amber-600 dark:text-amber-400", icon: <AlertTriangle className="h-4 w-4" /> },
    { label: "Opportunities", value: opp.checks, sub: `${fmtInt(opp.pages)} affected`, cls: "text-blue-600 dark:text-blue-400", icon: <Lightbulb className="h-4 w-4" /> },
    { label: "No issues found", value: passed, sub: passed === null ? "Not available" : `of ${fmtInt(checksTotal)} checks`, cls: "text-accent-700 dark:text-accent-400", icon: <CheckCircle2 className="h-4 w-4" /> },
  ];
  return (
    <Card title="Issues at a glance" description={byTier ? "Issue types in the latest crawl by Site Health tier. Notices and unverified findings never reduce the score."
      : "Checks with issues in the latest crawl, grouped by severity. Click a group to inspect affected pages."}>
      <div className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-line bg-line lg:grid-cols-4">
        {cards.map((c) => (
          <button key={c.label} type="button" onClick={onOpen} className="bg-surface px-3 py-2.5 text-left transition-colors hover:bg-surface-2 focus-visible:relative">
            <div className={`flex items-center gap-1.5 text-xs font-semibold ${c.cls}`}>{c.icon}{c.label}</div>
            <div className="mt-0.5 text-xl font-semibold tracking-tight tabular-nums text-fg">{c.value === null ? <span className="text-base text-fg-subtle">Not available</span> : fmtInt(c.value)}<span className="ml-1 text-xs font-normal text-fg-muted">{c.value === null ? "" : c.value === 1 ? "check" : "checks"}</span></div>
            <div className="text-xs text-fg-muted">{c.sub}</div>
          </button>
        ))}
      </div>
      {resolved + unresolved > 0 && (
        <div className="mt-4">
          <div className="mb-1 flex justify-between text-xs text-fg-muted"><span>Fix progress (recommendations)</span>
            <span><b className="tabular-nums">{fmtInt(resolved)}</b> applied or verified · <b className="tabular-nums">{fmtInt(unresolved)}</b> open</span></div>
          <div className="flex h-2 overflow-hidden rounded-full bg-surface-3" role="progressbar" aria-valuenow={Math.round((resolved / (resolved + unresolved)) * 100)} aria-valuemin={0} aria-valuemax={100} aria-label="Fix progress">
            <div className="h-full rounded-full bg-accent-600 transition-all duration-500" style={{ width: `${(resolved / (resolved + unresolved)) * 100}%` }} />
          </div>
        </div>
      )}
    </Card>
  );
}
