import { Scale as ScaleIcon } from "lucide-react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Bot } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Card, Checkbox, EmptyState, ErrorBox, Notice, PageHeader, Spinner, AiText } from "../components/ui";
import { api } from "../lib/api";

interface Opt { id: number; name: string; url: string; crawled: boolean; site?: string }

export default function Comparison() {
  const opts = useQuery({ queryKey: ["cmp-options"], queryFn: () => api.get<{ sites: Opt[]; competitors: Opt[] }>("/comparison/options") });
  const [sites, setSites] = useState<number[]>([]); const [comps, setComps] = useState<number[]>([]);
  const body = { site_ids: sites, competitor_ids: comps };
  const run = useMutation({ mutationFn: () => api.post("/comparison", body) });
  const gap = useMutation({ mutationFn: () => api.post("/comparison/ai", body) });
  const toggle = (list: number[], set: (v: number[]) => void, id: number) => set(list.includes(id) ? list.filter((x) => x !== id) : [...list, id]);
  if (opts.isLoading) return <Spinner />;
  if (opts.error) return <ErrorBox error={opts.error} />;
  const r = run.data;
  const csv = () => {
    if (!r) return;
    const names = r.entities.map((e: any) => e.name);
    const lines = [["Metric", ...names], ...r.metrics.map((m: any) => [m.label, ...m.values.map((v: any) => v ?? "")])].map((l) => l.map((c: any) => `"${String(c).replace(/"/g, '""')}"`).join(","));
    const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/csv" })); a.download = "website-comparison.csv"; a.click();
  };
  return (
    <>
      <PageHeader icon={<ScaleIcon />} title="Website Comparison" description="Latest crawls side by side; the first selected site is the reference"
        actions={r && <Button onClick={csv}>Export CSV</Button>} />
      <Card title="Choose websites" description="Select at least two. Competitors must have been crawled (Competitor Analysis page).">
        {!opts.data!.sites.length ? <EmptyState title="No websites yet" /> : (
          <div className="grid gap-3 md:grid-cols-2">
            <div><div className="mb-1 text-xs font-medium uppercase text-slate-500">Your websites</div>{opts.data!.sites.map((s) => (
              <Checkbox key={s.id} label={`${s.name}${s.crawled ? "" : " (not crawled)"}`} checked={sites.includes(s.id)} onChange={() => toggle(sites, setSites, s.id)} />))}</div>
            <div><div className="mb-1 text-xs font-medium uppercase text-slate-500">Competitors</div>{opts.data!.competitors.length ? opts.data!.competitors.map((c) => (
              <Checkbox key={c.id} label={`${c.name} · ${c.site}${c.crawled ? "" : " (not crawled)"}`} checked={comps.includes(c.id)} onChange={() => toggle(comps, setComps, c.id)} />)) : <p className="text-sm text-slate-500">None added yet.</p>}</div>
          </div>)}
        <div className="mt-4"><Button variant="primary" loading={run.isPending} disabled={sites.length + comps.length < 2} onClick={() => run.mutate()}>Compare</Button></div>
        {run.error && <div className="mt-3"><ErrorBox error={run.error} /></div>}
      </Card>
      {r && (
        <div className="mt-5 space-y-3">
          {r.missing_crawls.length > 0 && <Notice tone="warn">No completed crawl yet for: {r.missing_crawls.join(", ")}. Their columns are empty.</Notice>}
          <Card title="Metrics" description="Best value per row is highlighted. All numbers are measured by this platform's crawler." padded={false}>
            <div className="overflow-x-auto"><table className="w-full text-sm"><thead><tr className="border-b border-slate-100 text-left text-xs uppercase text-slate-500 dark:border-slate-800">
              <th className="px-4 py-2">Metric</th>{r.entities.map((e: any) => <th key={e.kind + e.id} className="px-4 py-2">{e.name}{e === r.entities[0] && <Badge tone="blue"> reference</Badge>}</th>)}</tr></thead>
              <tbody>{r.metrics.map((m: any) => (<tr key={m.metric} className="border-b border-slate-50 dark:border-slate-800/60"><td className="px-4 py-2">{m.label}</td>
                {m.values.map((v: any, i: number) => <td key={i} className={`px-4 py-2 tabular-nums ${m.best !== null && v === m.best ? "font-semibold text-emerald-600 dark:text-emerald-400" : ""}`}>{v ?? "–"}</td>)}</tr>))}</tbody></table></div>
          </Card>
          <div className="grid gap-3 md:grid-cols-3">
            {[["Your strengths", r.your_strengths], ["Where you trail", r.your_weaknesses], ["Competitor strengths", r.competitor_strengths]].map(([t, items]: any) => (
              <Card key={t} title={t}>{items.length ? <ul className="list-disc space-y-1 pl-4 text-sm">{items.map((x: string) => <li key={x}>{x}</li>)}</ul> : <p className="text-sm text-slate-500">Nothing notable.</p>}</Card>))}
          </div>
          <Card title="Missing topics and keyword opportunities" description="Competitor title/H1 terms your reference site lacks (not search volume)">
            {r.gaps_shared_by_competitors.length > 0 && <div className="mb-3"><div className="mb-1 text-xs font-medium uppercase text-slate-500">Covered by two or more others</div>
              <div className="flex flex-wrap gap-1">{r.gaps_shared_by_competitors.map((g: any) => <Badge key={g.term} tone="purple">{g.term}</Badge>)}</div></div>}
            {r.term_gaps.map((g: any) => (<div key={g.vs} className="mb-2"><div className="mb-1 text-xs font-medium uppercase text-slate-500">vs {g.vs}</div>
              <div className="flex flex-wrap gap-1">{g.terms_you_lack.slice(0, 25).map((t: any) => <Badge key={t.term}>{t.term} ({t.pages})</Badge>)}{!g.terms_you_lack.length && <span className="text-sm text-slate-500">No gaps found.</span>}</div></div>))}
          </Card>
          <Card title="AI gap analysis" actions={<Button loading={gap.isPending} icon={<Bot className="h-4 w-4" />} onClick={() => gap.mutate()}>Generate</Button>}>
            {gap.error && <ErrorBox error={gap.error} />}
            {gap.data ? <><AiText text={gap.data.output} /><p className="mt-2 text-xs text-slate-500">{gap.data.provider} · {gap.data.model} · {gap.data.grounding}</p></>
              : <p className="text-sm text-slate-500">Uses the measured data above and your configured AI provider to suggest prioritised actions.</p>}
          </Card>
          <ul className="list-disc pl-5 text-xs text-slate-500">{r.notes.map((n: string) => <li key={n}>{n}</li>)}</ul>
        </div>)}
    </>
  );
}
