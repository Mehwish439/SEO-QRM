import { useMutation, useQuery } from "@tanstack/react-query";
import { Bot } from "lucide-react";
import { api } from "../lib/api";
import { Badge, Button, Card, Details, ErrorBox, Notice, SkeletonRows } from "./ui";

const NA = "Not available";
const ORDER = ["technical", "on_page", "content", "visibility", "keywords", "overall"];
const CONF_TONE: Record<string, string> = { high: "green", medium: "amber", low: "gray", none: "gray" };
const tone = (s: number | null) => (s === null ? "text-slate-400" : s >= 80 ? "text-emerald-700 dark:text-emerald-400" : s >= 50 ? "text-amber-700 dark:text-amber-400" : "text-red-700 dark:text-red-400");

/** Six separate, evidence-based SEO scores with coverage, confidence and the reasons behind each (Not available when evidence is missing). */
export function SeoScores({ siteId }: { siteId: number }) {
  const q = useQuery<any>({ queryKey: ["seo-scores", siteId], queryFn: () => api.get(`/sites/${siteId}/seo-scores`) });
  const ai = useMutation({ mutationFn: () => api.post<any>(`/sites/${siteId}/seo-scores/ai-diagnosis`, {}) });
  if (q.isLoading) return <Card title="SEO scores"><SkeletonRows rows={6} /></Card>;
  if (q.error) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  const d = q.data;
  if (!d?.scores || !Array.isArray(d.diagnosis)) return null;
  return (
    <Card title="SEO scores" description={d.note}>
      <div className="overflow-x-auto">
        <table className="w-full text-left text-sm" data-testid="seo-scores">
          <thead className="text-xs text-slate-500"><tr><th className="p-1.5">Measurement</th><th className="p-1.5 text-right">Score</th><th className="p-1.5">Confidence</th>
            <th className="p-1.5 text-right">Data coverage</th><th className="p-1.5">Why</th></tr></thead>
          <tbody>{ORDER.map((k) => { const s = d.scores[k]; return (
            <tr key={k} className={`border-t border-slate-100 align-top dark:border-slate-800 ${k === "overall" ? "font-medium" : ""}`} data-testid={`score-${k}`}>
              <td className="p-1.5">{s.label}{s.legacy && <div className="text-[11px] text-amber-700">legacy v1 snapshot</div>}</td>
              <td className={`p-1.5 text-right tabular-nums ${tone(s.score)}`}>{s.score === null ? NA : s.score}</td>
              <td className="p-1.5"><Badge tone={CONF_TONE[s.confidence] ?? "gray"}>{s.confidence === "none" ? "—" : s.confidence}</Badge></td>
              <td className="p-1.5 text-right tabular-nums">{s.coverage === null ? NA : `${s.coverage}%`}</td>
              <td className="max-w-xl p-1.5 text-xs text-slate-600 dark:text-slate-300">{s.score === null ? s.not_available_reason : s.explanation}
                {(s.issues?.length > 0 || s.improvements?.length > 0) && <Details summary="Major issues and improvements" className="mt-1">
                  {s.issues?.length > 0 && <ul className="list-disc pl-4">{s.issues.map((i: any) => <li key={i.check}>{i.title}{i.failed !== undefined && i.applicable ? `: ${i.failed} of ${i.applicable}` : i.value !== undefined && i.value !== null ? `: ${i.value}%` : ""}{i.points ? ` (−${i.points})` : ""}</li>)}</ul>}
                  {s.improvements?.length > 0 && <><div className="mt-1 font-medium">Recommended</div><ul className="list-disc pl-4">{s.improvements.map((x: string) => <li key={x}>{x}</li>)}</ul></>}
                </Details>}
              </td>
            </tr>); })}</tbody>
        </table>
      </div>
      <Details summary="SEO diagnosis (from the measured data)" className="mt-2">
        <dl className="space-y-1.5 text-xs" data-testid="diagnosis">{d.diagnosis.map((a: any) => (
          <div key={a.question}><dt className="font-medium">{a.label} <span className="font-normal text-slate-400">· {a.verified ? "verified" : "not enough data"} · {a.basis}</span></dt>
            <dd><ul className="list-disc pl-4">{a.points.map((p: string) => <li key={p}>{p}</li>)}</ul></dd></div>))}</dl>
        <div className="mt-2 flex items-center gap-2">
          <Button size="sm" icon={<Bot className="h-3.5 w-3.5" />} loading={ai.isPending} onClick={() => ai.mutate()}>Explain with AI</Button>
          <span className="text-[11px] text-slate-500">Sends the scores, check results, page URLs and keywords of this project to your AI provider. Nothing is saved.</span>
        </div>
        {ai.error && <ErrorBox error={ai.error} />}
        {ai.data && <div className="mt-2 rounded-md border border-purple-200 p-2 text-xs dark:border-purple-900" data-testid="ai-diagnosis">
          <div className="text-slate-500">{ai.data.provider} · {ai.data.model} · {ai.data.prompt_version}. {ai.data.note}</div>
          <ul className="mt-1 space-y-1">{ai.data.answers.map((a: any) => <li key={a.question}><b>{a.label}</b> {a.answer} {!a.verified && <Badge tone="amber">interpretation</Badge>}</li>)}</ul>
        </div>}
      </Details>
      {d.scores.overall.score === null && <Notice tone="warn">Overall SEO readiness: {d.scores.overall.not_available_reason}</Notice>}
    </Card>
  );
}
