import { Bot as BotIcon } from "lucide-react";
import { useMutation } from "@tanstack/react-query";
import { Bot } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { Button, Card, Checkbox, EmptyState, ErrorBox, Notice, PageHeader, SeverityBadge, AiText } from "../components/ui";
import { api } from "../lib/api";
import { useSite } from "../lib/context";

const COVERAGE = [
  ["Titles, meta descriptions, headings (H1-H6)", "length, missing, duplicate, skipped levels"], ["Images", "missing alt text, size, legacy formats"],
  ["Links and redirects", "broken internal/external links, redirect chains and loops"], ["Canonicals, robots.txt, XML sitemaps", "missing, conflicting, blocked, not in sitemap"],
  ["Structured data", "invalid JSON-LD, missing required properties"], ["Indexability and crawlability", "noindex, orphan pages, click depth"],
  ["Mobile and speed signals", "viewport, render-blocking resources, response time (Core Web Vitals field data via Page Speed + API key)"],
  ["Duplicate content", "exact and near-duplicate pages, duplicate metadata"], ["Security and international", "HTTPS, mixed content, hreflang"],
];

export default function Agent() {
  const { site, crawlId } = useSite();
  const [useAi, setUseAi] = useState(false);
  const run = useMutation({ mutationFn: () => api.post(`/sites/${site!.id}/agent/run`, { use_ai: useAi }) });
  if (!site) return <EmptyState title="Add a website first" />;
  return (
    <>
      <PageHeader icon={<BotIcon />} title="AI SEO Agent" description="Audit findings turned into prioritised fixes" />
      {!crawlId && <div className="mb-3"><Notice tone="warn">No completed crawl yet for {site.name}. <Link className="underline" to="/crawler">Run one first</Link>.</Notice></div>}
      <Card title={`Analyse ${site.name}`}>
        <div className="flex flex-wrap items-center gap-3">
          <Button variant="primary" loading={run.isPending} disabled={!crawlId} icon={<Bot className="h-4 w-4" />} onClick={() => run.mutate()}>Run AI SEO Agent</Button>
          <Checkbox label="Write an AI summary (needs an AI provider)" checked={useAi} onChange={setUseAi} />
        </div>
        {run.error && <div className="mt-3"><ErrorBox error={run.error} /></div>}
        {run.data && (
          <div className="mt-3 space-y-3">
            <Notice tone="success">Crawl #{run.data.crawl_id} analysed: {run.data.sync.created ?? 0} new recommendation(s), {run.data.sync.detected_fixed ?? 0} issue(s) no longer detected, {run.data.sync.verified ?? 0} verified. <Link className="underline" to="/recommendations">Open the Action Center</Link></Notice>
            {run.data.summary_error && <Notice tone="warn">AI summary unavailable: {run.data.summary_error}</Notice>}
            {run.data.summary && <div><div className="mb-1 text-xs font-medium uppercase text-slate-500">AI summary · {run.data.provider} · {run.data.model}</div><AiText text={run.data.summary} className="rounded-lg bg-slate-50 px-3 py-2 dark:bg-slate-800" /></div>}
            <div className="text-xs font-medium uppercase text-slate-500">Highest-priority open items</div>
            <ul className="space-y-2">{run.data.top.map((r: any) => (<li key={r.id} className="rounded-lg border border-slate-200 px-3 py-2 text-sm dark:border-slate-800"><div className="flex items-center gap-2"><SeverityBadge severity={r.severity} /><b>{r.title}</b></div>
              <div className="truncate text-xs text-slate-500">{r.url}</div><div className="mt-0.5 line-clamp-2" title={r.fix}><span className="font-medium">Fix: </span>{r.fix}</div></li>))}</ul>
          </div>)}
      </Card>
      <div className="mt-5"><Card title="What the agent inspects" description="95 audit rules; each finding has URL, severity, fix, impact and effort">
        <ul className="grid gap-2 md:grid-cols-2">{COVERAGE.map(([a, b]) => <li key={a} className="text-sm"><b>{a}</b><div className="text-xs text-slate-500">{b}</div></li>)}</ul>
        <p className="mt-3 text-xs text-slate-500">Impact and effort are estimates. The platform does not predict rankings or traffic changes.</p></Card></div>
    </>
  );
}
