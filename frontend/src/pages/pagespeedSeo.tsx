/** SEO-related parts of the PageSpeed module: what the Lighthouse SEO score means, the individual audit results, the
 * cross-check with the QRM crawler and the website-wide SEO overview (kept apart from single-URL reports). */
import { useQuery } from "@tanstack/react-query";
import { Activity, CheckCircle2, FileText, Globe2, HelpCircle, KeyRound, MinusCircle, ShieldCheck, Search, XCircle, AlertTriangle } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { Badge, Card, EmptyState, ErrorBox, MetricCard, Notice, SegmentedControl, Spinner, Tabs } from "../components/ui";
import { api } from "../lib/api";
import { fmtDateTime, fmtInt, fmtNum, fmtPct, shortUrl, timeAgo } from "../lib/format";

export const AUDIT_CATEGORIES: [string, string][] = [["seo", "SEO"], ["performance", "Performance"], ["accessibility", "Accessibility"], ["best-practices", "Best practices"]];
type Result = "failed" | "passed" | "not_applicable" | "manual" | "informative" | "error";
const RESULT_LABEL: Record<Result, string> = {
  failed: "Failed", passed: "Passed", not_applicable: "Not applicable", manual: "Check manually", informative: "Information", error: "Could not run",
};
const RESULT_ORDER: Result[] = ["failed", "passed", "not_applicable", "manual", "informative", "error"];
const plain = (s: string | null | undefined) => (s ?? "").replace(/\[([^\]]+)\]\([^)]+\)/g, "$1").replace(/`/g, "");

function ResultIcon({ result }: { result: string }) {
  if (result === "passed") return <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" aria-hidden />;
  if (result === "failed") return <XCircle className="h-4 w-4 shrink-0 text-red-600 dark:text-red-400" aria-hidden />;
  if (result === "error") return <AlertTriangle className="h-4 w-4 shrink-0 text-amber-600 dark:text-amber-400" aria-hidden />;
  if (result === "manual") return <HelpCircle className="h-4 w-4 shrink-0 text-blue-600 dark:text-blue-400" aria-hidden />;
  return <MinusCircle className="h-4 w-4 shrink-0 text-slate-400" aria-hidden />;
}

export function countResults(audits: any[] | undefined) {
  const c: Record<string, number> = {};
  for (const a of audits ?? []) c[a.result] = (c[a.result] ?? 0) + 1;
  return c;
}

/** Always shown under the Lighthouse SEO score, including at 100/100. */
export function LighthouseSeoExplanation({ result }: { result: any }) {
  const seo = result.category_audits?.seo as any[] | undefined;
  const c = countResults(seo);
  const score = result.scores?.seo;
  const scored = (c.passed ?? 0) + (c.failed ?? 0);
  return (
    <div className="mt-4 rounded-lg border border-slate-200 bg-slate-50 p-3 text-[13px] leading-relaxed text-slate-700 dark:border-slate-800 dark:bg-slate-950/40 dark:text-slate-300" data-testid="lighthouse-seo-explanation">
      <p className="font-medium text-slate-900 dark:text-slate-100">What the Lighthouse SEO score measures</p>
      <p className="mt-1">
        Lighthouse SEO is a small set of automated checks (such as a title, a meta description, crawlable links, a valid canonical and
        an indexable status) run on <strong>this one URL</strong>, on {result.strategy === "desktop" ? "desktop" : "mobile"}, at the time of the test.
        It does not measure rankings, keywords, content quality, backlinks, site structure or any other page of the website.
      </p>
      {seo ? (
        <p className="mt-1">
          This test: {scored} scored check{scored === 1 ? "" : "s"}, {c.passed ?? 0} passed and {c.failed ?? 0} failed
          {c.not_applicable ? `; ${c.not_applicable} not applicable` : ""}{c.manual ? `; ${c.manual} to check manually` : ""}{c.error ? `; ${c.error} could not run` : ""}.
        </p>
      ) : null}
      {score === 100 && (
        <p className="mt-1">
          <strong>100/100</strong> means this URL passed every automated check that applied to it. It is not proof that the whole website passes
          the same checks, or that its SEO is complete. Use the crawler comparison and the website-wide overview for the rest of the site.
        </p>
      )}
      {score === null || score === undefined ? <p className="mt-1">Lighthouse did not return an SEO score for this test, so none is shown.</p> : null}
    </div>
  );
}

/** Every audit of each Lighthouse category with its individual result. */
export function AuditResults({ result }: { result: any }) {
  const all: Record<string, any[]> | undefined = result.category_audits;
  const cats = AUDIT_CATEGORIES.filter(([id]) => all?.[id]?.length);
  const [tab, setTab] = useState(cats[0]?.[0] ?? "seo");
  const [filter, setFilter] = useState<"all" | Result>("all");
  if (!all || !cats.length) {
    const issues: Record<string, any[]> = result.category_issues ?? {};
    const old = AUDIT_CATEGORIES.filter(([id]) => id !== "performance" && issues[id]);
    return (
      <Card title="Individual Lighthouse audits" description="Results of each automated check in this test">
        <Notice tone="info">This result was saved before individual audit results were recorded, so only failed checks are available. Run the test again to see passed and not applicable checks.</Notice>
        {old.length > 0 && (
          <ul className="mt-3 divide-y divide-slate-100 dark:divide-slate-800">
            {old.flatMap(([id, label]) => issues[id].map((a) => (
              <li key={`${id}-${a.id}`} className="flex items-start gap-2 py-1.5 text-sm"><ResultIcon result="failed" /><span className="flex-1">{plain(a.title)}</span><Badge>{label}</Badge></li>
            )))}
          </ul>
        )}
      </Card>
    );
  }
  const active = cats.some(([id]) => id === tab) ? tab : cats[0][0];
  const audits = all[active] ?? [];
  const counts = countResults(audits);
  const shown = (filter === "all" ? audits : audits.filter((a) => a.result === filter))
    .slice().sort((a, b) => RESULT_ORDER.indexOf(a.result) - RESULT_ORDER.indexOf(b.result));
  const options = [{ id: "all" as const, label: `All (${audits.length})` },
    ...RESULT_ORDER.filter((r) => counts[r]).map((r) => ({ id: r, label: `${RESULT_LABEL[r]} (${counts[r]})` }))];
  return (
    <Card title="Individual Lighthouse audits" description="Each automated check in this test and its result. Lighthouse counts a scored check as passed at 90 or above.">
      <Tabs value={active} onChange={(v) => { setTab(v); setFilter("all"); }} tabs={cats.map(([id, label]) => ({ id, label }))} />
      <div className="mb-3"><SegmentedControl label="Filter audits by result" value={options.some((o) => o.id === filter) ? filter : "all"} onChange={setFilter} options={options} /></div>
      {shown.length === 0 ? <EmptyState title="No audits" description="No audits with this result." /> : (
        <ul className="divide-y divide-slate-100 dark:divide-slate-800" aria-label={`${active} audits`}>
          {shown.map((a) => (
            <li key={a.id} className="py-2">
              <div className="flex items-start gap-2">
                <ResultIcon result={a.result} />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-medium text-slate-900 dark:text-slate-100">{plain(a.title) || a.id}</span>
                    <Badge tone={a.result === "passed" ? "green" : a.result === "failed" ? "red" : a.result === "error" ? "amber" : "gray"}>{RESULT_LABEL[a.result as Result] ?? a.result}</Badge>
                    {a.display ? <span className="text-xs text-slate-500 dark:text-slate-400">{a.display}</span> : null}
                  </div>
                  {a.description && <p className="mt-0.5 line-clamp-2 text-xs leading-relaxed text-slate-600 dark:text-slate-400" title={plain(a.description)}>{plain(a.description)}</p>}
                  {a.error && <p className="mt-0.5 text-xs text-amber-700 dark:text-amber-300">Lighthouse error: {a.error}</p>}
                  {(a.items ?? []).length > 0 && (
                    <ul className="mt-1 space-y-0.5 rounded-md bg-slate-50 p-2 text-xs dark:bg-slate-950">
                      {a.items.map((it: any, i: number) => <li key={i}><code className="break-all text-slate-700 dark:text-slate-300">{it.item}</code></li>)}
                    </ul>
                  )}
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

const LH_LABEL: Record<string, [string, string]> = {
  passed: ["Passed", "green"], failed: ["Failed", "red"], not_applicable: ["Not applicable", "gray"], manual: ["Manual", "gray"],
  informative: ["Information", "gray"], error: ["Could not run", "amber"], not_run: ["Not part of this test", "gray"], unknown: ["Not recorded", "gray"],
};
const AGREEMENT: Record<string, [string, string]> = {
  agree: ["Agree", "green"], differs: ["Differ", "amber"], different_checks: ["Different checks", "blue"], not_compared: ["Not compared", "gray"],
};

/** This URL's Lighthouse SEO checks next to the crawler's findings for the same URL and for the whole site. */
export function CrawlerCrossCheck({ resultId }: { resultId: number }) {
  const q = useQuery({ queryKey: ["pagespeed-crosscheck", resultId], queryFn: () => api.get<any>(`/pagespeed/${resultId}/crosscheck`) });
  return (
    <Card title="Compared with the QRM crawler" description="Lighthouse checked this one URL. The crawler checked every page it found. A pass here does not mean other pages pass.">
      {q.isLoading ? <Spinner /> : q.error ? <ErrorBox error={q.error} onRetry={() => q.refetch()} /> : !q.data?.available ? (
        <EmptyState icon={<Search className="h-6 w-6" />} title="No crawl to compare with" description={q.data?.message}
          action={q.data?.reason === "no_crawl" ? <Link to="/crawler" className="text-sm font-medium text-brand-700 hover:underline dark:text-brand-300">Open the website crawler</Link> : undefined} />
      ) : (
        <div className="space-y-3">
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Crawl of {q.data.site?.name} finished {fmtDateTime(q.data.crawl.finished_at)} ({fmtInt(q.data.crawl.pages_crawled)} URLs).
            {q.data.crawl.older_than_test ? " The crawl is older than this test, so changes made since then are not reflected in the crawler columns." : ""}
          </p>
          {q.data.page_message && <Notice tone="warn">{q.data.page_message} Only site-wide counts are shown.</Notice>}
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] text-sm">
              <thead><tr className="text-left text-[11px] uppercase tracking-wide text-slate-500 dark:text-slate-400">
                <th className="py-1.5 pr-3 font-medium">Check</th><th className="py-1.5 pr-3 font-medium">Lighthouse (this URL)</th>
                <th className="py-1.5 pr-3 font-medium">Crawler (this URL)</th><th className="py-1.5 pr-3 font-medium">Crawler (whole site)</th><th className="py-1.5 font-medium">Result</th>
              </tr></thead>
              <tbody>
                {q.data.checks.map((c: any) => {
                  const [lhText, lhTone] = LH_LABEL[c.lighthouse.result] ?? [c.lighthouse.result, "gray"];
                  const [agText, agTone] = AGREEMENT[c.agreement] ?? [c.agreement, "gray"];
                  const sw = c.site_wide;
                  return (
                    <tr key={c.key} className="border-t border-slate-100 align-top dark:border-slate-800">
                      <td className="py-2 pr-3 font-medium text-slate-900 dark:text-slate-100">{c.label}</td>
                      <td className="py-2 pr-3"><Badge tone={lhTone}>{lhText}</Badge><p className="mt-1 max-w-[220px] text-xs text-slate-500 dark:text-slate-400">{c.lighthouse.checks}</p></td>
                      <td className="py-2 pr-3">
                        {c.crawler ? (
                          <>
                            <Badge tone={c.crawler.ok ? "green" : "red"}>{c.crawler.ok ? "Found" : "Issue"}</Badge>
                            {c.crawler.value && <p className="mt-1 max-w-[240px] break-words text-xs text-slate-600 dark:text-slate-300">{c.crawler.value}</p>}
                            {c.crawler.detail && <p className="mt-0.5 max-w-[240px] text-xs text-slate-500 dark:text-slate-400">{c.crawler.detail}</p>}
                            {(c.crawler.items ?? []).length > 0 && (
                              <ul className="mt-1 max-w-[240px] space-y-0.5 text-[11px] text-slate-500 dark:text-slate-400" aria-label={`${c.label}: affected items`}>
                                {c.crawler.items.map((it: string, i: number) => <li key={i} className="break-all"><code>{it || "(no src)"}</code></li>)}
                              </ul>
                            )}
                          </>
                        ) : <span className="text-xs text-slate-400">Not available</span>}
                      </td>
                      <td className="py-2 pr-3 text-xs text-slate-600 dark:text-slate-300">
                        {sw.pages_checked === null || sw.pages_checked === undefined ? "Not available"
                          : <>{fmtInt(sw.pages_affected)} of {fmtInt(sw.pages_checked)} HTML pages with an issue</>}
                      </td>
                      <td className="py-2"><Badge tone={agTone}>{agText}</Badge>{c.note && <p className="mt-1 max-w-[240px] text-xs text-slate-500 dark:text-slate-400">{c.note}</p>}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </Card>
  );
}

/** Website-wide picture: every score labelled with what it covers and where it comes from. */
export function SiteSeoOverview({ siteId }: { siteId: number }) {
  const q = useQuery({ queryKey: ["seo-overview", siteId], queryFn: () => api.get<any>(`/sites/${siteId}/seo-overview`) });
  if (q.isLoading) return <Card title="Website-wide SEO overview"><Spinner /></Card>;
  if (q.error) return <Card title="Website-wide SEO overview"><ErrorBox error={q.error} onRetry={() => q.refetch()} /></Card>;
  const d = q.data;
  const t = d.technical; const k = d.keywords; const lh = d.lighthouse;
  const tone = (v: number | null | undefined) => (v === null || v === undefined ? undefined : v >= 80 ? "good" : v >= 60 ? "warn" : "bad");
  const latestSeo = (s: string) => lh.tests.find((x: any) => x.strategy === s && typeof x.seo === "number");
  return (
    <Card title="Website-wide SEO overview" description={`${d.site.name}: covers the whole website. The single-URL PageSpeed reports below cover one URL each.`}>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-5">
        <MetricCard label="QRM overall SEO health" icon={<ShieldCheck />} value={d.overall_health.score === null ? null : fmtNum(d.overall_health.score, 1)} tone={tone(d.overall_health.score)}
          tooltip="Average technical SEO score of the latest crawl of every website in your account." hint={d.overall_health.sites_scored ? `${d.overall_health.sites_scored} website${d.overall_health.sites_scored === 1 ? "" : "s"} · from crawls` : "Run a crawl to calculate"} />
        <MetricCard label="Technical SEO score" icon={<Activity />} value={t.score === null ? null : fmtNum(t.score, 1)} tone={tone(t.score)} to="/audit"
          tooltip="Score of this website's latest completed crawl: average page score minus site-wide penalties."
          hint={t.finished_at ? `${fmtInt(t.html_pages)} HTML pages · crawled ${timeAgo(t.finished_at)}` : "Run a website crawl to discover technical SEO issues."} />
        <MetricCard label="Content SEO" icon={<FileText />} value={d.content.issues === null || d.content.issues === undefined ? null : `${fmtInt(d.content.issues)} issues`} to="/recommendations"
          tooltip="Content issues (titles, descriptions, headings, thin content) found by the latest crawl. No separate content score is calculated."
          hint={d.content.issues === null || d.content.issues === undefined ? "Run a crawl to check content" : `${fmtInt(d.content.pages_affected)} pages · ${fmtInt(d.content.pending_recommendations)} open recommendations`} />
        <MetricCard label="Keyword performance" icon={<KeyRound />} value={k.has_data ? `${fmtInt(k.totals.clicks)} clicks` : null} to="/search-console"
          tooltip="Google Search Console totals for the latest 28 days of imported data."
          hint={k.has_data ? `${fmtInt(k.totals.impressions)} impressions · CTR ${fmtPct(k.totals.ctr)} · position ${k.totals.position === null ? "Not available" : fmtNum(k.totals.position, 1)}`
            : "Connect Google Search Console to see your actual search queries, clicks and impressions."} />
        <MetricCard label="Lighthouse SEO (per URL)" icon={<Globe2 />} value={lh.urls_tested ? `${fmtInt(lh.urls_tested)} URL${lh.urls_tested === 1 ? "" : "s"} tested` : null}
          tooltip="Lighthouse SEO scores apply only to the URL and device tested. They are not a website score."
          hint={lh.urls_tested ? [latestSeo("mobile") ? `Mobile ${latestSeo("mobile").seo}` : null, latestSeo("desktop") ? `Desktop ${latestSeo("desktop").seo}` : null,
            lh.html_pages ? `of ${fmtInt(lh.html_pages)} crawled pages` : null].filter(Boolean).join(" · ") : "Run a PageSpeed test below"} />
      </div>
      {d.site_wide_checks.length > 0 ? (
        <div className="mt-4">
          <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">Site-wide checks from the latest crawl</h3>
          <div className="grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-6">
            {d.site_wide_checks.map((c: any) => (
              <div key={c.key} className="rounded-lg border border-slate-200 p-2.5 dark:border-slate-800">
                <div className="text-xs font-medium text-slate-600 dark:text-slate-300">{c.label}</div>
                <div className={`mt-0.5 text-lg font-semibold tabular-nums ${c.pages_affected ? "text-amber-600 dark:text-amber-400" : "text-emerald-600 dark:text-emerald-400"}`}>{fmtInt(c.pages_affected)}</div>
                <div className="text-[11px] text-slate-500 dark:text-slate-400">{c.pages_checked === null || c.pages_checked === undefined ? "pages with an issue" : `of ${fmtInt(c.pages_checked)} pages with an issue`}</div>
              </div>
            ))}
          </div>
        </div>
      ) : null}
      {lh.tests.length > 0 && (
        <details className="mt-3 text-sm">
          <summary className="cursor-pointer text-xs font-medium text-brand-700 dark:text-brand-300">Latest Lighthouse SEO score per tested URL</summary>
          <ul className="mt-2 divide-y divide-slate-100 dark:divide-slate-800">
            {lh.tests.map((x: any) => (
              <li key={x.id} className="flex flex-wrap items-center justify-between gap-2 py-1.5 text-xs">
                <span className="min-w-0 flex-1 truncate" title={x.url}>{shortUrl(x.url, d.site.url)}</span>
                <Badge>{x.strategy}</Badge>
                <span className="tabular-nums">SEO {x.seo ?? "Not available"}</span>
                <span className="text-slate-500 dark:text-slate-400">{fmtDateTime(x.tested_at)}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </Card>
  );
}
