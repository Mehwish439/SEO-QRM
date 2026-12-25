import { History as HistoryIcon } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip as ChartTooltip, XAxis, YAxis } from "recharts";
import { Badge, Button, Card, type Column, DataTable, EmptyState, ErrorBox, ExportMenu, Input, Notice, PageHeader, SeverityBadge, Spinner, Stat, Tabs, Url } from "../components/ui";
import { api } from "../lib/api";
import { ScopeChangeNotice } from "../components/crawlScope";
import { axisTick, tooltipProps, TrendChart } from "../components/charts";
import { useSite } from "../lib/context";
import { fmtDate, titleCase } from "../lib/format";

const DIR_TONE: Record<string, string> = { improved: "green", declined: "red", unchanged: "gray", unknown: "gray", formula_changed: "amber", scope_changed: "amber" };
const DIR_LABEL: Record<string, string> = { formula_changed: "formula changed", scope_changed: "scope corrected" };
type Win = "7" | "14" | "30";
type View = "issues" | "pages" | "url";
interface IssueRow { rule_id: string; title: string; severity: string; url: string }

function Trend({ siteId }: { siteId: number }) {
  const q = useQuery({ queryKey: ["trend", siteId], queryFn: () => api.get(`/sites/${siteId}/history/trend`) });
  const pts = (q.data?.points ?? []).map((p: any) => ({ ...p, label: fmtDate(p.date), ...p.issues_by_severity }));
  if (!pts.length) return null;
  return (
    <Card title="SEO score and issues over time" description="One point per completed audit. Score and issue counts use separate scales, so they are drawn side by side.">
      <div className="grid gap-4 lg:grid-cols-2">
        <div>
          <div className="mb-1 text-xs font-medium text-fg-muted">Score (0–100)</div>
          <TrendChart data={pts} dataKey="score" name="Score" area={false} domain={[0, 100]} height={220} format={(v) => v.toFixed(1)} />
        </div>
        <div>
          <div className="mb-1 text-xs font-medium text-fg-muted">Open issues by severity</div>
          <div className="h-[220px]" role="img" aria-label="Critical, high and medium issues over time"><ResponsiveContainer><LineChart data={pts} margin={{ top: 6, right: 8, bottom: 0, left: 0 }}>
            <CartesianGrid strokeDasharray="3 3" vertical={false} />
            <XAxis dataKey="label" tick={axisTick} tickLine={false} axisLine={false} minTickGap={28} />
            <YAxis tick={axisTick} tickLine={false} axisLine={false} width={40} allowDecimals={false} />
            <ChartTooltip {...tooltipProps} /><Legend iconType="plainline" iconSize={14} wrapperStyle={{ fontSize: 11, paddingTop: 4 }} />
            <Line dataKey="critical" name="Critical" stroke="#dc2626" strokeWidth={2} dot={pts.length < 20 ? { r: 3 } : false} isAnimationActive={false} />
            <Line dataKey="high" name="High" stroke="#ea580c" strokeWidth={2} dot={pts.length < 20 ? { r: 3 } : false} isAnimationActive={false} />
            <Line dataKey="medium" name="Medium" stroke="#ca8a04" strokeWidth={2} strokeDasharray="4 3" dot={pts.length < 20 ? { r: 3 } : false} isAnimationActive={false} />
          </LineChart></ResponsiveContainer></div>
        </div>
      </div>
    </Card>
  );
}

function UrlHistory({ siteId }: { siteId: number }) {
  const [url, setUrl] = useState(""); const [go, setGo] = useState("");
  const q = useQuery({ queryKey: ["urlhist", siteId, go], enabled: !!go, queryFn: () => api.get(`/sites/${siteId}/history/url`, { url: go }) });
  return (
    <Card title="Page-level change history" description="How a URL's title, description, H1, content and issues changed">
      <form className="mb-3 flex gap-2" onSubmit={(e) => { e.preventDefault(); setGo(url.trim()); }}><Input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://example.com/page" /><Button type="submit" variant="primary">Show history</Button></form>
      {q.isLoading && <Spinner />}{q.error && <ErrorBox error={q.error} />}
      {q.data && <ol className="space-y-2">{q.data.history.map((h: any) => (
        <li key={h.crawl_id} className="rounded-lg border border-line p-3 text-sm">
          <div className="flex items-center justify-between"><span className="font-medium">{fmtDate(h.date)} · audit #{h.crawl_id}</span>{h.present ? <Badge tone="gray">score {h.score ?? "–"}</Badge> : <Badge tone="red">not found</Badge>}</div>
          {h.present && <div className="mt-1 text-xs text-fg-muted"><div>Title: {h.title ?? "—"}</div><div>H1: {h.h1 ?? "—"} · {h.word_count} words · issues: {h.issues.length ? h.issues.join(", ") : "none"}</div></div>}
          {h.changes.length > 0 && <div className="mt-1 flex flex-wrap gap-1">{h.changes.map((c: string) => <Badge key={c} tone="amber">{c}</Badge>)}</div>}
        </li>))}</ol>}
    </Card>
  );
}

export default function Changes() {
  const { site } = useSite();
  const [win, setWin] = useState<Win>("14"); const [view, setView] = useState<View>("issues"); const [kind, setKind] = useState<"new" | "fixed" | "unchanged">("new");
  const q = useQuery({ queryKey: ["compare", site?.id, win], enabled: !!site, queryFn: () => api.get(`/sites/${site!.id}/history/compare`, { days: win }) });
  if (!site) return <EmptyState title="Add a website first" />;
  const d = q.data;
  const issueCols: Column<IssueRow>[] = [{ key: "s", header: "Severity", render: (r) => <SeverityBadge severity={r.severity} /> }, { key: "t", header: "Issue", render: (r) => r.title },
    { key: "u", header: "URL", render: (r) => <Url href={r.url} /> }];
  return (
    <>
      <PageHeader icon={<HistoryIcon />} title="Change Monitoring" description="Latest audit vs an earlier one: fixed, new and changed"
        actions={d?.available ? <ExportMenu formats={[{ label: "Issue changes (CSV)", path: `/sites/${site.id}/history/export`, query: { days: win } }]} /> : undefined} />
      <Tabs tabs={[{ id: "7" as Win, label: "7 days" }, { id: "14" as Win, label: "14 days" }, { id: "30" as Win, label: "30 days" }]} value={win} onChange={setWin} />
      {q.isLoading ? <Spinner /> : q.error ? <ErrorBox error={q.error} /> : !d?.available ? <Card><EmptyState title="Not enough history yet" description={d?.reason} /></Card> : (
        <div className="space-y-3">
          <Notice>Comparing audit #{d.baseline.id} ({fmtDate(d.baseline.date)}) with #{d.latest.id} ({fmtDate(d.latest.date)}), {d.days_between} days apart. {d.window_note}</Notice>
          <ScopeChangeNotice change={d.scope_change}>
            <p className="mt-1">New issues: {d.issues.new.on_existing_pages ?? 0} on pages in both audits, {d.issues.new.on_newly_crawled_pages ?? 0} on newly crawled pages.
              {d.scope_change?.pages_removed_outside_latest_scope != null && ` ${d.scope_change.pages_removed_outside_latest_scope} earlier page(s) are outside the current scope; their issues are not counted as fixed.`}</p>
          </ScopeChangeNotice>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Stat label="Score" value={`${d.baseline.score ?? "Not available"} → ${d.latest.score ?? "Not available"}`}
              tone={d.score_change?.scope_changed || d.score_change?.formula_changed || d.score_change?.change == null ? undefined : d.score_change.change >= 0 ? "good" : "bad"}
              hint={d.score_change?.scope_changed ? "Crawl scope corrected: not comparable" : d.score_change?.formula_changed ? `${d.baseline.health?.label ?? "Legacy v1"} → ${d.latest.health?.label ?? "Site Health v2"}: formula changed, not comparable`
                : d.latest.health?.label} />
            <Stat label="New issues" value={d.issues.new.count} tone={d.scope_change?.changed ? undefined : d.issues.new.count ? "bad" : "good"}
              hint={d.scope_change?.changed ? "different crawl scope" : undefined} />
            <Stat label="Issues no longer detected" value={d.issues.fixed.count} tone={d.scope_change?.changed ? undefined : "good"} hint="detected change, not proof of your fix" />
            <Stat label="Unchanged issues" value={d.issues.unchanged.count} />
          </div>
          <Trend siteId={site.id} />
          <Card title="Technical indicators" padded={false}>
            <DataTable dense rows={d.indicators} rowKey={(r: any) => r.indicator} columns={[
              { key: "n", header: "Indicator", render: (r: any) => titleCase(r.indicator) }, { key: "b", header: "Before", render: (r: any) => r.before ?? "–", align: "right" },
              { key: "a", header: "After", render: (r: any) => r.after ?? "–", align: "right" }, { key: "c", header: "Change", render: (r: any) => r.change ?? "–", align: "right" },
              { key: "d", header: "", render: (r: any) => <Badge tone={DIR_TONE[r.direction]} title={r.note}>{DIR_LABEL[r.direction] ?? r.direction}</Badge> }]} />
          </Card>
          <Card title="Recommendations" description={d.recommendations.note}>
            <div className="flex flex-wrap gap-2">{Object.entries(d.recommendations.by_status).map(([s, n]) => <Badge key={s}>{titleCase(s)}: {String(n)}</Badge>)}
              <Badge tone="green">Verified by the latest audit: {d.recommendations.verified_by_latest_crawl}</Badge>
              <Badge tone="amber">No longer detected, not confirmed: {d.recommendations.detected_gone_but_unconfirmed}</Badge></div>
          </Card>
          <Tabs tabs={[{ id: "issues" as View, label: "Issues" }, { id: "pages" as View, label: "Pages", count: d.pages.changed_count }, { id: "url" as View, label: "Single URL history" }]} value={view} onChange={setView} />
          {view === "issues" && <Card padded={false} actions={<div className="flex gap-1">{(["new", "fixed", "unchanged"] as const).map((k) => <Button key={k} size="sm" variant={kind === k ? "primary" : "secondary"} onClick={() => setKind(k)}>{titleCase(k)} ({d.issues[k].count})</Button>)}</div>}>
            <DataTable columns={issueCols} rows={d.issues[kind].items} rowKey={(r: IssueRow) => r.rule_id + r.url} dense empty={<span>Nothing in this group.</span>} />
            {kind === "fixed" && d.issues.page_removed.count > 0 && <p className="p-3 text-xs text-fg-muted">{d.issues.page_removed.count} further issue(s) disappeared only because their page is no longer found; they are not counted as fixed.</p>}</Card>}
          {view === "pages" && <div className="space-y-3">
            <div className="grid gap-3 sm:grid-cols-4"><Stat label="Pages added" value={d.pages.added_count} /><Stat label="Pages removed" value={d.pages.removed_count} /><Stat label="Improved" value={d.pages.improved.length} tone="good" /><Stat label="Deteriorated" value={d.pages.deteriorated.length} tone="bad" /></div>
            <Card padded={false} title="Changed pages"><DataTable dense rows={d.pages.changed} rowKey={(r: any) => r.url} columns={[
              { key: "u", header: "URL", render: (r: any) => <Url href={r.url} /> }, { key: "t", header: "Trend", render: (r: any) => <Badge tone={r.trend === "improved" ? "green" : r.trend === "deteriorated" ? "red" : "gray"}>{r.trend}</Badge> },
              { key: "s", header: "Score", render: (r: any) => `${r.score_before ?? "–"} → ${r.score_after ?? "–"}` },
              { key: "c", header: "What changed", render: (r: any) => <div className="flex flex-wrap gap-1">{Object.keys(r.changes).map((k) => <Badge key={k} tone="amber">{k}</Badge>)}</div> }]} empty={<span>No page changes.</span>} /></Card></div>}
          {view === "url" && <UrlHistory siteId={site.id} />}
        </div>)}
    </>
  );
}
