import { Search as SearchIcon } from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { History, ListPlus, RefreshCw, Search, Sparkles } from "lucide-react";
import { type FormEvent, type ReactNode, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  Badge, Button, Card, Details, EmptyState, ErrorBox, Field, Input, Notice, PageHeader, Spinner, StatStrip, Tabs, Textarea, Url,
} from "../components/ui";
import { api, ApiError } from "../lib/api";
import { useSite } from "../lib/context";
import { SerpDiscovery } from "../components/serpDiscovery";
import { fmtInt } from "../lib/format";

const NA = "Not available";
export const STATUS_LABEL: Record<string, string> = { good: "Good", needs_improvement: "Needs improvement", missing: "Missing", partial: "Partial",
  not_available: NA, could_not_analyse: "Could not analyse", info: "Supporting info" };
const STATUS_TONE: Record<string, string> = { good: "green", needs_improvement: "amber", missing: "red", partial: "amber", not_available: "gray", could_not_analyse: "gray", info: "blue" };
export const FEATURE_LABEL: Record<string, string> = { detected: "Detected", not_detected: "Not detected", not_supported: "Not supported by the provider", could_not_check: "Could not check" };
const FEATURE_TONE: Record<string, string> = { detected: "green", not_detected: "gray", not_supported: "amber", could_not_check: "red" };
const CAT_TONE: Record<string, string> = { own: "blue", direct_competitor: "red", relevant_service_page: "amber", informational_article: "purple", directory_listing: "gray", irrelevant: "gray" };
const PRIO_TONE: Record<string, string> = { critical: "red", high: "orange", medium: "amber", low: "gray" };
type Section = "overview" | "target" | "intent" | "competitors" | "gaps" | "features" | "difficulty" | "recommendations" | "quality";

interface PageOption { url: string; title: string | null; indexable: boolean | null }
interface PageList { source: "crawl" | "sitemap" | "none"; total: number; pages: PageOption[]; message?: string; crawled_at?: string | null }
interface SavedReport { id: number; keyword: string; target_url: string | null; collected_at: string | null; created_at: string; intent: string | null; difficulty: number | null; provider: string }

function parseLines(text: string): string[] {
  return Array.from(new Set(text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean)));
}

const hostOf = (u: string) => { try { return new URL(/^https?:\/\//i.test(u) ? u : `https://${u}`).hostname.replace(/^www\./, ""); } catch { return ""; } };
/** Client-side hint only; the server validates the URL against the website's registrable domain. */
export function onSite(url: string, siteUrl: string | undefined): boolean {
  if (!siteUrl) return true;
  const h = hostOf(url), s = hostOf(siteUrl);
  return !!h && (h === s || h.endsWith(`.${s}`) || s.endsWith(`.${h}`));
}
const when = (iso: string | null | undefined) => (iso ? new Date(iso).toLocaleString() : NA);

/** Choose the page to compare: search the crawl (or sitemap) by URL or title, or type a URL on the website. Never auto-replaced. */
export function TargetPicker({ siteId, siteUrl, value, onChange }: { siteId: number | null; siteUrl?: string; value: string; onChange: (url: string) => void }) {
  const [q, setQ] = useState("");
  const [openState, setOpen] = useState(false);
  const open = openState || !value; // with no page selected the list stays open, so a page can always be chosen
  const [manual, setManual] = useState("");
  const list = useQuery({ queryKey: ["serp-pages", siteId, q], enabled: !!siteId && open, staleTime: 60_000,
    queryFn: () => api.get<PageList>(`/serp/pages?site_id=${siteId}&limit=30${q.trim() ? `&q=${encodeURIComponent(q.trim())}` : ""}`) });
  const manualBad = !!manual.trim() && !onSite(manual, siteUrl);
  if (!siteId) return <Notice>Add a website to choose a target page from its crawl. You can still analyse a keyword without one.</Notice>;
  return (
    <div className="space-y-2" data-testid="target-picker">
      {value ? (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-brand-200 bg-brand-50/60 p-2 text-sm dark:border-brand-900 dark:bg-brand-950/30">
          <div className="min-w-0"><div className="text-xs font-medium uppercase tracking-wide text-slate-500">Selected target page</div><Url href={value} /></div>
          <div className="flex gap-1">
            <Button size="sm" type="button" onClick={() => setOpen(!open)}>{open ? "Close" : "Change"}</Button>
            <Button size="sm" type="button" variant="ghost" onClick={() => onChange("")}>Clear</Button>
          </div>
        </div>
      ) : <p className="text-xs text-slate-500">No target page selected: results and competitors are analysed, but nothing is compared with your page.</p>}
      {open && (
        <div className="space-y-2 rounded-lg border border-slate-200 p-2 dark:border-slate-800">
          <Input aria-label="Search your pages" placeholder="Search your pages by URL or title" value={q} onChange={(e) => setQ(e.target.value)} />
          {list.isLoading ? <Spinner label="Loading your pages…" /> : list.error ? <ErrorBox error={list.error} /> : list.data && (
            <>
              <p className="text-xs text-slate-500">{list.data.source === "crawl" ? `From the latest crawl (${when(list.data.crawled_at)}); ${list.data.total} page(s) match.` : list.data.message}</p>
              <ul className="max-h-64 divide-y divide-slate-100 overflow-y-auto dark:divide-slate-800">
                {list.data.pages.map((p) => (
                  <li key={p.url}><button type="button" className={`w-full px-2 py-1.5 text-left text-sm hover:bg-slate-50 dark:hover:bg-slate-800 ${p.url === value ? "bg-brand-50 dark:bg-brand-950/40" : ""}`}
                    onClick={() => { onChange(p.url); setOpen(false); }}>
                    <div className="truncate font-medium">{p.title || <span className="text-slate-400">No title</span>}</div>
                    <div className="truncate text-xs text-slate-500">{p.url}</div>
                  </button></li>))}
                {!list.data.pages.length && <li className="p-2 text-xs text-slate-500">No page matches. Enter the URL below if it is not in the crawl.</li>}
              </ul>
            </>
          )}
          <div className="flex flex-wrap items-end gap-2">
            <Field label="Or enter a URL on this website" className="min-w-[16rem] flex-1" hint={manualBad ? `This URL is not on ${hostOf(siteUrl ?? "")}.` : "Pages missing from the crawl are fetched live."}>
              <Input aria-label="Target page URL" value={manual} onChange={(e) => setManual(e.target.value)} placeholder={`${siteUrl ?? "https://example.com"}/your-page/`} />
            </Field>
            <Button type="button" disabled={!manual.trim() || manualBad} onClick={() => { onChange(manual.trim()); setManual(""); setOpen(false); }}>Use this URL</Button>
          </div>
        </div>
      )}
    </div>
  );
}

function Label({ status }: { status: string }) {
  return <Badge tone={STATUS_TONE[status] ?? "gray"}>{STATUS_LABEL[status] ?? status}</Badge>;
}

function Overview({ r }: { r: any }) {
  const d = r.difficulty ?? {};
  const dq = r.data_quality ?? {};
  return (
    <Card title="Overview" description={`Keyword “${r.keyword}” · ${dq.provider ?? r.source?.provider} · collected ${when(dq.collected_at)}`}>
      <StatStrip items={[
        { label: "Search intent", value: r.intent?.label ?? NA, tooltip: r.intent?.explanation },
        { label: "Intent confidence", value: r.intent?.confidence == null ? NA : `${Math.round(r.intent.confidence * 100)}%` },
        { label: "QRM's estimated difficulty", value: d.score == null ? NA : `${d.score}/100 (${d.level})`, tooltip: d.disclaimer },
        { label: "Competitors compared", value: fmtInt(dq.included_in_competitor_metrics ?? 0) },
        { label: "Topic gaps", value: r.target?.analysed ? fmtInt((r.content?.gaps ?? []).length) : NA },
        { label: "Your pages in results", value: fmtInt((r.own_pages?.ranking ?? []).length) },
      ]} />
      <div className="mt-3"><Notice tone="warn">Results come from {r.source?.provider === "manual" ? "URLs you entered" : "your search provider (SearXNG metasearch)"}, not verified Google rankings. Google may show different pages and positions. Scores here are QRM's estimates with the evidence shown in each section.</Notice></div>
    </Card>
  );
}

function TargetSection({ r, onChange }: { r: any; onChange: () => void }) {
  const t = r.target;
  const own = r.own_pages ?? { ranking: [], notes: [] };
  return (
    <Card title="My target page" actions={<Button size="sm" icon={<RefreshCw className="h-3.5 w-3.5" />} onClick={onChange}>Change page and rerun</Button>}>
      {!t ? <p className="text-sm text-slate-500">No target page was selected for this analysis.</p> : (
        <div className="space-y-2 text-sm">
          <div className="flex flex-wrap items-center gap-2"><Url href={t.url} />
            <Badge tone={t.analysed ? (t.source === "live" ? "green" : "amber") : "red"}>{t.analysed ? (t.source === "live" ? "Analysed live" : "Analysed from the crawl copy") : "Could not analyse"}</Badge></div>
          {t.message && <p className="text-xs text-slate-500">{t.message}</p>}
          {t.analysed && <dl className="grid grid-cols-[auto,1fr] gap-x-3 gap-y-1 text-xs">
            <dt className="font-medium">Title</dt><dd>{t.title || "No title"}</dd>
            <dt className="font-medium">H1</dt><dd>{t.h1 || "No H1"}</dd>
            <dt className="font-medium">Page type</dt><dd>{t.page_type}</dd>
            <dt className="font-medium">Word count</dt><dd>{fmtInt(t.word_count)} (supporting info only)</dd>
            <dt className="font-medium">H2 sections</dt><dd>{(t.h2 ?? []).length ? t.h2.join(" · ") : "None"}</dd>
            <dt className="font-medium">Structured data</dt><dd>{(t.schema_types ?? []).join(", ") || "None"}</dd>
            <dt className="font-medium">Calls to action</dt><dd>{t.cta_count == null ? NA : t.cta_count}</dd>
            <dt className="font-medium">Trust signals</dt><dd>{(t.trust_signals ?? []).join(", ") || "None detected"}</dd>
          </dl>}
        </div>)}
      <div className="mt-3 border-t border-slate-100 pt-2 text-sm dark:border-slate-800">
        <div className="font-medium">Your pages in these results</div>
        {own.ranking.length ? <ul className="mt-1 list-disc pl-5 text-xs">{own.ranking.map((p: any) => <li key={p.url}>#{p.position} <Url href={p.url} /></li>)}</ul>
          : <p className="text-xs text-slate-500">None of your pages appear in the collected results.</p>}
        {own.notes.map((n: string) => <div key={n} className="mt-2"><Notice tone="warn">{n}</Notice></div>)}
      </div>
    </Card>
  );
}

function IntentSection({ it }: { it: any }) {
  return (
    <Card title="Search intent" description={it?.method}>
      <div className="flex flex-wrap items-center gap-2 text-sm"><Badge tone={it?.intent === "unclear" ? "gray" : "purple"}>{it?.label ?? NA}</Badge>
        <span>Confidence: {it?.confidence == null ? NA : `${Math.round(it.confidence * 100)}%`}</span>
        {it?.secondary_label && <span className="text-slate-500">Also: {it.secondary_label}</span>}</div>
      <p className="mt-2 text-sm">{it?.explanation}</p>
      <Details summary={`Evidence (${(it?.evidence ?? []).length})`} className="mt-2">
        <table className="w-full text-left text-xs"><thead className="text-slate-500"><tr><th className="p-1">Supports</th><th className="p-1">Source</th><th className="p-1">Signal</th><th className="p-1 text-right">Weight</th></tr></thead>
          <tbody>{(it?.evidence ?? []).map((e: any, i: number) => <tr key={i} className="border-t border-slate-100 dark:border-slate-800"><td className="p-1">{e.supports_label}</td><td className="p-1">{e.source}</td><td className="p-1">{e.signal}</td><td className="p-1 text-right">{e.weight}</td></tr>)}</tbody></table>
      </Details>
    </Card>
  );
}

function Competitors({ r }: { r: any }) {
  const counts = Object.entries((r.classification?.counts ?? {}) as Record<string, number>).filter(([, c]) => c);
  return (
    <Card padded={false} title={`Results and competitors (${(r.results ?? []).length})`}
      description={`Included in competitor calculations: ${r.classification?.included ?? 0}. ${counts.map(([k, c]) => `${k}: ${c}`).join(" · ")}`}>
      <div className="overflow-x-auto"><table className="w-full text-left text-xs">
        <thead className="text-slate-500"><tr><th className="p-2">#</th><th className="p-2">Result</th><th className="p-2">Class</th><th className="p-2">Counted?</th><th className="p-2 text-right">Relevance</th><th className="p-2">Fetch</th><th className="p-2 text-right">Words</th><th className="p-2 text-right">H2</th></tr></thead>
        <tbody>{(r.results ?? []).map((x: any) => (
          <tr key={x.url} className="border-t border-slate-100 align-top dark:border-slate-800">
            <td className="p-2">{x.position}</td>
            <td className="max-w-md p-2"><div className="font-medium">{x.title || <span className="text-slate-400">No title</span>}</div><Url href={x.url} className="text-xs" />
              {x.source && <div className="text-[11px] text-slate-400">via {x.source}</div>}</td>
            <td className="p-2"><Badge tone={CAT_TONE[x.category] ?? "gray"} title={x.category_reason}>{x.category_label}</Badge><div className="mt-0.5 text-[11px] text-slate-500">{x.page_type}</div></td>
            <td className="max-w-[14rem] p-2"><Badge tone={x.included ? "green" : "gray"}>{x.included ? "Yes" : "No"}</Badge><div className="mt-0.5 text-[11px] text-slate-500">{x.inclusion_reason}</div></td>
            <td className="p-2 text-right">{x.relevance == null ? NA : `${Math.round(x.relevance * 100)}%`}</td>
            <td className="p-2">{x.fetch?.ok ? <Badge tone="green">ok</Badge> : <Badge tone={x.fetch?.class === "not_requested" ? "gray" : "red"} title={x.fetch?.message}>{x.fetch?.class ?? NA}</Badge>}</td>
            <td className="p-2 text-right">{x.word_count == null ? NA : fmtInt(x.word_count)}</td>
            <td className="p-2 text-right">{x.h2_count ?? NA}</td>
          </tr>))}</tbody></table></div>
    </Card>
  );
}

function Gaps({ r }: { r: any }) {
  const c = r.content ?? {};
  if (!r.target?.analysed) return <Card title="Content gaps"><p className="text-sm text-slate-500">{c.note ?? "Select a target page that can be analysed to see content gaps."}</p></Card>;
  return (
    <div className="space-y-3">
      <Card title={`Topic gaps (${(c.gaps ?? []).length})`} description={`Topics that at least two of the ${c.competitors_compared} compared competitors cover, checked against your page.`}>
        {(c.gaps ?? []).length ? <ul className="space-y-2">{c.gaps.map((g: any) => (
          <li key={g.topic} className="rounded-lg border border-slate-200 p-2 text-sm dark:border-slate-800">
            <div className="flex flex-wrap items-center justify-between gap-2"><span className="font-medium">{g.topic}</span><Label status={g.status} /></div>
            <dl className="mt-1 grid grid-cols-[auto,1fr] gap-x-3 gap-y-0.5 text-xs">
              <dt className="font-medium">Competitors discuss</dt><dd>{g.competitors_discuss}</dd>
              <dt className="font-medium">Your page covers</dt><dd>{g.my_page_covers}</dd>
              <dt className="font-medium">What is missing</dt><dd>{g.missing}</dd>
              <dt className="font-medium">Why it matters</dt><dd>{g.why_it_matters}</dd>
              <dt className="font-medium">Where it fits</dt><dd>{g.where_it_fits}</dd>
            </dl>
          </li>))}</ul> : <p className="text-sm text-slate-500">No topic shared by two or more competitors is missing from your page.</p>}
        {(c.covered_topics ?? []).length > 0 && <Details summary={`Topics your page already covers (${c.covered_topics.length})`} className="mt-2">
          <ul className="list-disc pl-5 text-xs">{c.covered_topics.map((t: any) => <li key={t.topic}>{t.topic}: {t.covered_by}</li>)}</ul></Details>}
      </Card>
      {(c.questions ?? []).length > 0 && <Card title="Questions competitors answer that your page does not">
        <ul className="list-disc pl-5 text-sm">{c.questions.map((q: any) => <li key={q.question}>{q.question} <span className="text-xs text-slate-500">({q.domain})</span></li>)}</ul></Card>}
      <Card padded={false} title="Page comparison" description={c.word_count?.note}>
        <div className="overflow-x-auto"><table className="w-full text-left text-xs"><thead className="text-slate-500"><tr><th className="p-2">Aspect</th><th className="p-2">Your page</th><th className="p-2">Competitors</th><th className="p-2">Status</th><th className="p-2">Note</th></tr></thead>
          <tbody>{(c.aspects ?? []).map((a: any) => <tr key={a.aspect} className="border-t border-slate-100 align-top dark:border-slate-800"><td className="p-2 font-medium">{a.aspect}</td><td className="p-2">{a.mine}</td><td className="p-2">{a.competitors}</td><td className="p-2"><Label status={a.status} /></td><td className="p-2 text-slate-500">{a.note}</td></tr>)}</tbody></table></div>
      </Card>
      <SchemaCard s={r.schema} />
    </div>
  );
}

function SchemaCard({ s }: { s: any }) {
  if (!s?.available) return null;
  return (
    <Card title="Structured data (schema)" description={s.rules}>
      <div className="space-y-2 text-sm">
        <div>Existing on your page: {(s.existing ?? []).join(", ") || "none"}</div>
        {(s.already_present ?? []).map((p: any) => <div key={p.type} className="text-xs"><Badge tone="green">{p.type}</Badge> {p.note}</div>)}
        {(s.recommended ?? []).map((x: any) => <div key={x.type} className="rounded border border-slate-200 p-2 text-xs dark:border-slate-800"><Badge tone="amber">{x.type}</Badge> {x.why}<div className="mt-1 text-slate-500">Fields: {x.required.join("; ")}</div></div>)}
        {!(s.recommended ?? []).length && <p className="text-xs text-slate-500">No additional schema type is recommended for this page.</p>}
        {[...(s.duplicates ?? []).map((d: string) => `Duplicate ${d} markup`), ...(s.conflicts ?? []), ...(s.invalid ?? []).map((f: any) => f.message)].map((m: string) => <Notice key={m} tone="warn">{m}</Notice>)}
        <Details summary="Schema on competitor pages (information only)"><p className="text-xs">{Object.entries(s.competitors?.types ?? {}).map(([t, c]) => `${t} (${c})`).join(", ") || "None"}. {s.competitors?.note}</p></Details>
      </div>
    </Card>
  );
}

function Features({ r }: { r: any }) {
  return (
    <Card padded={false} title="SERP features" description={r.feature_note}>
      <table className="w-full text-left text-xs"><tbody>{(r.serp_features ?? []).map((f: any) => (
        <tr key={f.feature} className="border-t border-slate-100 dark:border-slate-800"><td className="p-2 font-medium">{f.feature}</td>
          <td className="p-2"><Badge tone={FEATURE_TONE[f.status] ?? "gray"}>{FEATURE_LABEL[f.status] ?? f.status}</Badge></td><td className="p-2 text-slate-500">{f.note}</td></tr>))}</tbody></table>
    </Card>
  );
}

function DifficultySection({ d }: { d: any }) {
  return (
    <Card title="QRM's estimated difficulty" description={d?.disclaimer}>
      {d?.score == null ? <p className="text-sm">{NA}: {d?.reason}</p>
        : <div className="text-sm"><span className="text-2xl font-semibold tabular-nums">{d.score}</span>/100 · <Badge tone={d.level === "High" ? "red" : d.level === "Moderate" ? "amber" : "green"}>{d.level}</Badge></div>}
      {(d?.factors ?? []).length > 0 && <table className="mt-3 w-full text-left text-xs"><thead className="text-slate-500"><tr><th className="p-1">Factor</th><th className="p-1">Evidence</th><th className="p-1 text-right">Points</th></tr></thead>
        <tbody>{d.factors.map((f: any) => <tr key={f.id} className="border-t border-slate-100 align-top dark:border-slate-800"><td className="p-1 font-medium" title={f.explanation}>{f.label}<div className="font-normal text-slate-500">{f.explanation}</div></td>
          <td className="p-1">{f.evidence}</td><td className="p-1 text-right tabular-nums">{f.points == null ? NA : `${f.points} / ${f.weight}`}</td></tr>)}</tbody></table>}
      <Details summary="How this is calculated" className="mt-2"><p className="text-xs text-slate-500">{d?.method} {d?.calculation}</p></Details>
    </Card>
  );
}

const BASIS_TONE: Record<string, string> = { "Target page audit": "blue", "Competitor evidence": "purple" };
const hasConfirm = (t: string | null | undefined) => /\[CONFIRM:/.test(t ?? "");

/** The AI version of one recommendation as plain HTML/text (same shape the backend sends for approval). */
export function aiText(x: any, a: any): string | null {
  if (!a) return null;
  if (x.element === "title") return a.title ?? null;
  if (x.element === "meta_description") return a.meta_description ?? null;
  const tag = x.element === "h1" ? "h1" : "h2";
  const out: string[] = [];
  if (a.heading) out.push(`<${tag}>${a.heading}</${tag}>`);
  for (const p of a.paragraphs ?? []) out.push(`<p>${p}</p>`);
  for (const s of a.subsections ?? []) out.push(`<h3>${s.heading}</h3>`, ...(s.text ? [`<p>${s.text}</p>`] : []));
  for (const f of a.faqs ?? []) out.push(`<h3>${f.question}</h3>`, `<p>${f.answer}</p>`);
  return out.join("\n") || null;
}

function Recommendations({ r, siteId }: { r: any; siteId: number | null }) {
  const qc = useQueryClient();
  const [picked, setPicked] = useState<string[]>([]);
  const [states, setStates] = useState<Record<string, any>>(r.rec_state ?? {});
  const [ai, setAi] = useState<any>(r.ai_improvement ?? null);
  useEffect(() => { setStates(r.rec_state ?? {}); setAi(r.ai_improvement ?? null); setPicked([]); }, [r.report_id]); // eslint-disable-line react-hooks/exhaustive-deps
  const add = useMutation({ mutationFn: () => api.post<{ message: string }>(`/serp/reports/${r.report_id}/actions`, { ids: picked }),
    onSuccess: () => { setPicked([]); void qc.invalidateQueries({ queryKey: ["growth-plan"] }); } });
  const recs = r.recommendations ?? [];
  const c = r.content ?? {};
  const canAct = !!(r.report_id && siteId);
  return (
    <div className="space-y-3">
      <Card title={`Recommendations (${recs.length})`}
        description={<>Suggestions for {r.target?.url ? <Url href={r.target.url} /> : "the selected page"} only, with the content to add. Review each one: nothing is changed on your website automatically.</>}
        actions={canAct ? <Button size="sm" variant="primary" icon={<ListPlus className="h-3.5 w-3.5" />} disabled={!picked.length} loading={add.isPending}
          onClick={() => add.mutate()}>Add selected to Growth Plan</Button> : undefined}>
        {c.evidence_basis && <p className="mb-2 text-xs text-slate-500">Competitor evidence: {c.evidence_basis}{c.competitors_compared != null ? ` (${c.competitors_compared} compared)` : ""}.</p>}
        {c.limited_evidence && <div className="mb-2"><Notice tone="warn">{c.limited_evidence}</Notice></div>}
        {!recs.length ? <p className="text-sm text-slate-500">{r.target ? "No change is suggested by the measured comparison." : "Select a target page to get suggestions for it."}</p> : (
          <ul className="space-y-2">{recs.map((x: any) => (
            <RecCard key={x.id} x={x} r={r} canAct={canAct} state={states[x.id] ?? {}} aiRec={ai?.recommendations?.[x.id]}
              picked={picked.includes(x.id)} onPick={(on) => setPicked(on ? [...picked, x.id] : picked.filter((p) => p !== x.id))}
              onState={(s) => setStates((cur) => ({ ...cur, [x.id]: { ...(cur[x.id] ?? {}), ...s } }))} />))}</ul>)}
        {add.data && <div className="mt-2"><Notice tone="success">{add.data.message} <Link className="underline" to="/growth">Open the Growth Plan</Link></Notice></div>}
        {add.error && <div className="mt-2"><ErrorBox error={add.error} /></div>}
      </Card>
      <AiPlan r={r} ai={ai} onDone={setAi} />
    </div>
  );
}

function RecCard({ x, r, canAct, state, aiRec, picked, onPick, onState }: {
  x: any; r: any; canAct: boolean; state: any; aiRec: any; picked: boolean; onPick: (on: boolean) => void; onState: (s: any) => void;
}) {
  const qc = useQueryClient();
  const s = x.suggested;
  const ai = aiText(x, aiRec);
  const versions = [
    ...(state.edited_content ? [{ id: "edited", label: "Your edit", text: state.edited_content as string }] : []),
    ...(s ? [{ id: "rule", label: "Suggested", text: s.content as string }] : []),
    ...(ai ? [{ id: "ai", label: "AI version", text: ai }] : []),
  ];
  const [ver, setVer] = useState<string>(versions[0]?.id ?? "rule");
  const shown = versions.find((v) => v.id === ver) ?? versions[0];
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [copied, setCopied] = useState(false);
  const url = `/serp/reports/${r.report_id}/recommendations/${encodeURIComponent(x.id)}`;
  const patch = useMutation({ mutationFn: (body: any) => api.patch<any>(url, body), onSuccess: (d) => { onState(d); setEditing(false); } });
  const growth = useMutation({ mutationFn: () => api.post<{ message: string }>(`/serp/reports/${r.report_id}/actions`, { ids: [x.id] }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["growth-plan"] }) });
  const send = useMutation({ mutationFn: () => api.post<{ message: string; change: any }>(`${url}/change`, { version: shown?.id }),
    onSuccess: (d) => onState({ change_id: d.change?.id }) });
  const confirmLeft = hasConfirm(shown?.text);
  const canSend = canAct && !!x.element && !!s && !!r.target_url;
  return (
    <li className="rounded-lg border border-slate-200 p-3 text-sm dark:border-slate-800">
      <div className="flex items-start gap-2">
        {canAct && <input type="checkbox" className="mt-1" aria-label={`Select ${x.title}`} checked={picked} onChange={(e) => onPick(e.target.checked)} />}
        <div className="min-w-0 flex-1 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-medium">{x.title}</span>
            <span className="flex flex-wrap gap-1">
              <Badge tone={PRIO_TONE[x.priority] ?? "gray"}>{x.priority_label ?? x.priority}</Badge>
              {x.effort && <Badge tone="gray">Effort: {x.effort}</Badge>}
              {x.basis && <Badge tone={BASIS_TONE[x.basis] ?? "gray"}>{x.basis}</Badge>}
              {state.reviewed && <Badge tone="green">Reviewed</Badge>}
              <Badge tone="gray">{x.label}</Badge>
            </span>
          </div>
          {x.issue && <p className="text-xs"><b>Problem:</b> {x.issue}</p>}
          {x.improvement && <p className="text-xs"><b>Solution:</b> {x.improvement}</p>}
          {shown && (
            <div>
              <div className="mb-1 flex flex-wrap items-center gap-1 text-xs">
                <b>Suggested content</b>
                {versions.length > 1 && versions.map((v) => (
                  <button key={v.id} type="button" onClick={() => setVer(v.id)} aria-pressed={v.id === shown.id}
                    className={`rounded px-1.5 py-0.5 ${v.id === shown.id ? "bg-slate-800 text-white dark:bg-slate-200 dark:text-slate-900" : "bg-slate-100 dark:bg-slate-800"}`}>{v.label}</button>))}
              </div>
              {editing ? (
                <div className="space-y-1">
                  <Textarea aria-label="Edit suggested content" rows={10} value={draft} onChange={(e) => setDraft(e.target.value)} className="font-mono text-xs" />
                  <div className="flex gap-1"><Button size="sm" variant="primary" loading={patch.isPending} onClick={() => patch.mutate({ edited_content: draft })}>Save edit</Button>
                    <Button size="sm" onClick={() => setEditing(false)}>Cancel</Button></div>
                </div>
              ) : <pre className="max-h-80 overflow-auto whitespace-pre-wrap rounded bg-slate-50 p-2 font-mono text-xs dark:bg-slate-950">{shown.text}</pre>}
              {confirmLeft && <p className="mt-1 text-xs text-amber-700 dark:text-amber-300">Parts marked [CONFIRM: …] need facts only you know. Replace them (Edit suggestion) before sending this for approval.</p>}
              {shown.id === "ai" && <p className="mt-1 text-xs text-slate-500">AI-written: check every statement against your business before using it.</p>}
              {(s?.notes ?? []).length > 0 && <ul className="mt-1 list-disc pl-5 text-xs text-slate-500">{s.notes.map((n: string) => <li key={n}>{n}</li>)}</ul>}
            </div>)}
          <Details summary="Details: current content, where to add it, why, benefit and evidence">
            <dl className="grid grid-cols-[auto,1fr] gap-x-3 gap-y-1 text-xs">
              {x.current && <><dt className="font-medium">Current page content</dt><dd className="whitespace-pre-wrap">{x.current}</dd></>}
              {x.where && <><dt className="font-medium">Where to add it</dt><dd>{x.where}</dd></>}
              <dt className="font-medium">Why implement</dt><dd>{x.why}</dd>
              {x.benefit && <><dt className="font-medium">Expected benefit</dt><dd>{x.benefit}</dd></>}
              {!s && x.change && <><dt className="font-medium">Change</dt><dd>{x.change}</dd></>}
              <dt className="font-medium">Evidence</dt><dd><ul className="list-disc pl-4">{(x.evidence ?? []).map((e: string) => <li key={e}>{e}</li>)}</ul>
                {(x.evidence_urls ?? []).length > 0 && <div className="mt-1 space-y-0.5">{x.evidence_urls.map((u: string) => <div key={u} className="truncate"><Url href={u} /></div>)}</div>}</dd>
              <dt className="font-medium">How to verify</dt><dd>{x.verify}</dd>
              <dt className="font-medium">Page</dt><dd className="truncate"><Url href={x.page} /></dd>
            </dl>
            <p className="mt-1 text-[11px] text-slate-400">{x.source}</p>
          </Details>
          <div className="flex flex-wrap gap-1">
            {shown && <Button size="sm" onClick={() => { navigator.clipboard?.writeText(shown.text).then(() => setCopied(true)).catch(() => setCopied(false)); }}>{copied ? "Copied" : "Copy suggested content"}</Button>}
            {shown && canAct && !editing && <Button size="sm" onClick={() => { setDraft(shown.text); setEditing(true); }}>Edit suggestion</Button>}
            {canAct && <Button size="sm" loading={growth.isPending} onClick={() => growth.mutate()}>Add to Growth Plan</Button>}
            {canAct && <Button size="sm" loading={patch.isPending && !editing} onClick={() => patch.mutate({ reviewed: !state.reviewed })}>{state.reviewed ? "Mark as not reviewed" : "Mark as reviewed"}</Button>}
            {canSend && <Button size="sm" variant="primary" disabled={confirmLeft || !!state.change_id} loading={send.isPending}
              title={confirmLeft ? "Replace the [CONFIRM: …] parts first" : "Creates a suggested change for approval. Nothing is published automatically."}
              onClick={() => send.mutate()}>{state.change_id ? "Sent for approval" : "Send for approval"}</Button>}
          </div>
          {state.change_id && <Notice tone="success">{send.data?.message ?? "Sent to the approval workflow as a suggested change. Nothing was changed on your website."} <Link className="underline" to="/changes">Open Changes</Link></Notice>}
          {growth.data && <Notice tone="success">{growth.data.message}</Notice>}
          {[patch.error, growth.error, send.error].filter(Boolean).map((e, i) => <ErrorBox key={i} error={e} />)}
        </div>
      </div>
    </li>
  );
}

function AiPlan({ r, ai, onDone }: { r: any; ai: any; onDone: (d: any) => void }) {
  const run = useMutation({ mutationFn: () => api.post<any>(`/serp/reports/${r.report_id}/ai-improve`, {}), onSuccess: onDone });
  const b = ai?.brief;
  const ready = !!(r.report_id && r.page_snapshot);
  const warnings: string[] = [...(ai?.claims_to_verify ?? []), ...(ai?.location_flags ?? [])];
  return (
    <Card title="AI page improvement plan"
      description="Turns the recommendations into finished text for this page: title, meta description, H1, outline, introduction, missing sections, FAQs, internal links and schema. Uses the AI provider set for this task; hosted providers bill the key owner per request."
      actions={<Button size="sm" icon={<Sparkles className="h-3.5 w-3.5" />} disabled={!ready} loading={run.isPending} onClick={() => run.mutate()}>{ai ? "Write again" : "Write the plan"}</Button>}>
      {!ready && <p className="text-sm text-slate-500">Available for analyses with an analysed target page. Run the analysis again with a target page to use it.</p>}
      {run.isPending && <Spinner label="Writing…" />}
      {run.error && <div className="space-y-2"><ErrorBox error={run.error} onRetry={() => run.mutate()} />
        {run.error instanceof ApiError && run.error.status === 400 && <p className="text-xs text-slate-500">AI is optional. The provider you selected was not replaced by another one. <Link to="/ai-providers" className="underline">AI Providers</Link></p>}</div>}
      {ai && !run.isPending && (
        <div className="space-y-3 text-sm">
          <Notice tone="warn">{ai.label} Written by {ai.provider}{ai.model ? ` · ${ai.model}` : ""}{ai.generated_at ? ` on ${when(ai.generated_at)}` : ""}.</Notice>
          {warnings.length > 0 && <div><div className="text-xs font-medium">Check before publishing</div><ul className="list-disc pl-5 text-xs text-amber-800 dark:text-amber-200">{warnings.map((w) => <li key={w}>{w}</li>)}</ul></div>}
          {((ai.numbers_to_verify ?? []).length > 0 || (ai.names_to_verify ?? []).length > 0) && <p className="text-xs text-slate-600 dark:text-slate-300">
            {(ai.numbers_to_verify ?? []).length > 0 && <>Numbers not found on your page: {ai.numbers_to_verify.join(", ")}. </>}
            {(ai.names_to_verify ?? []).length > 0 && <>Names not found on your page: {ai.names_to_verify.join(", ")}.</>}</p>}
          {(ai.dropped ?? []).length > 0 && <Details summary={`Removed from the AI answer (${ai.dropped.length})`}><ul className="list-disc pl-5 text-xs">{ai.dropped.map((d: string) => <li key={d}>{d}</li>)}</ul></Details>}
          {b && <dl className="grid grid-cols-[auto,1fr] gap-x-3 gap-y-2 text-xs">
            {b.title && <><dt className="font-medium">Title</dt><dd>{b.title} <span className="text-slate-400">({b.title.length} characters)</span></dd></>}
            {b.meta_description && <><dt className="font-medium">Meta description</dt><dd>{b.meta_description} <span className="text-slate-400">({b.meta_description.length} characters)</span></dd></>}
            {b.h1 && <><dt className="font-medium">H1</dt><dd>{b.h1}</dd></>}
            {(b.outline ?? []).length > 0 && <><dt className="font-medium">H2/H3 structure</dt><dd><ul className="list-disc pl-4">{b.outline.map((o: any) => <li key={o.h2}>{o.h2}
              {(o.h3 ?? []).length > 0 && <ul className="list-[circle] pl-4">{o.h3.map((h: string) => <li key={h}>{h}</li>)}</ul>}</li>)}</ul></dd></>}
            {b.intro && <><dt className="font-medium">Introduction</dt><dd className="whitespace-pre-wrap">{b.intro}</dd></>}
            {(b.sections ?? []).length > 0 && <><dt className="font-medium">Missing sections</dt><dd className="space-y-2">{b.sections.map((s: any) => <div key={s.heading}>
              <div className="font-medium">{s.heading} <Badge tone={s.basis === "competitors" ? "purple" : "blue"}>{s.basis === "competitors" ? "From competitor evidence" : "From your page"}</Badge></div>
              <p className="whitespace-pre-wrap">{s.text}</p></div>)}</dd></>}
            {(b.faqs ?? []).length > 0 && <><dt className="font-medium">FAQs</dt><dd className="space-y-1">{b.faqs.map((f: any) => <div key={f.question}><div className="font-medium">{f.question}</div><p>{f.answer}</p></div>)}</dd></>}
            {(b.internal_links ?? []).length > 0 && <><dt className="font-medium">Internal links</dt><dd><ul className="list-disc pl-4">{b.internal_links.map((l: any) => <li key={l.url}>“{l.anchor}” → <Url href={l.url} />{l.where ? ` (${l.where})` : ""}</li>)}</ul></dd></>}
            {(b.schema ?? []).length > 0 && <><dt className="font-medium">Schema</dt><dd><ul className="list-disc pl-4">{b.schema.map((s: any) => <li key={s.type}><b>{s.type}</b>: {s.why}</li>)}</ul></dd></>}
            {(b.priority_order ?? []).length > 0 && <><dt className="font-medium">Priority order</dt><dd><ol className="list-decimal pl-4">{b.priority_order.map((p: string) => <li key={p}>{p}</li>)}</ol></dd></>}
          </dl>}
          {Object.keys(ai.recommendations ?? {}).length > 0 && <p className="text-xs text-slate-500">AI versions of {Object.keys(ai.recommendations).length} recommendation(s) are shown above under “AI version”.</p>}
        </div>)}
      {!ai && !run.isPending && !run.error && ready && <p className="text-sm text-slate-500">Nothing written yet. The AI uses only your page's saved text, verified competitor evidence and your site's own URLs; missing facts are marked [CONFIRM: …].</p>}
    </Card>
  );
}

function Quality({ r }: { r: any }) {
  const dq = r.data_quality ?? {};
  return (
    <Card title="Data quality">
      <dl className="grid grid-cols-[auto,1fr] gap-x-3 gap-y-1 text-xs">
        <dt className="font-medium">Provider</dt><dd>{dq.provider}</dd>
        <dt className="font-medium">Collected</dt><dd>{when(dq.collected_at)}</dd>
        <dt className="font-medium">Query</dt><dd>“{r.query?.keyword}” · country {r.query?.country?.toUpperCase()} · language {r.query?.lang}</dd>
        <dt className="font-medium">Results collected</dt><dd>{dq.results_collected} ({r.source?.duplicates_removed ?? 0} duplicate(s) removed)</dd>
        <dt className="font-medium">Pages fetched</dt><dd>{dq.pages_fetched}; counted as competitors: {dq.included_in_competitor_metrics}</dd>
        <dt className="font-medium">Not available</dt><dd>{(dq.not_available ?? []).join(", ")}</dd>
      </dl>
      {(r.source?.notes ?? []).map((n: string) => <div key={n} className="mt-2"><Notice>{n}</Notice></div>)}
      {(dq.pages_failed ?? []).length > 0 && <div className="mt-2"><div className="text-xs font-medium">Pages that could not be fetched (not treated as empty pages)</div>
        <ul className="list-disc pl-5 text-xs">{dq.pages_failed.map((f: any) => <li key={f.url}>#{f.position} <Url href={f.url} />: {f.reason}</li>)}</ul></div>}
      <ul className="mt-2 list-disc pl-5 text-xs text-slate-500">{(dq.limitations ?? []).map((l: string) => <li key={l}>{l}</li>)}</ul>
    </Card>
  );
}

export function SerpReportView({ r, siteId, onChangeTarget }: { r: any; siteId: number | null; onChangeTarget: () => void }) {
  const [tab, setTab] = useState<Section>("overview");
  const body: Record<Section, ReactNode> = {
    overview: <Overview r={r} />, target: <TargetSection r={r} onChange={onChangeTarget} />, intent: <IntentSection it={r.intent} />,
    competitors: <Competitors r={r} />, gaps: <Gaps r={r} />, features: <Features r={r} />, difficulty: <DifficultySection d={r.difficulty} />,
    recommendations: <Recommendations r={r} siteId={siteId} />, quality: <Quality r={r} />,
  };
  return (
    <div className="space-y-3">
      <Tabs value={tab} onChange={setTab} tabs={[
        { id: "overview", label: "Overview" }, { id: "target", label: "My Target Page" }, { id: "intent", label: "Search Intent" },
        { id: "competitors", label: "Competitors", count: r.classification?.included ?? null }, { id: "gaps", label: "Content Gaps", count: r.target?.analysed ? (r.content?.gaps ?? []).length : null },
        { id: "features", label: "SERP Features" }, { id: "difficulty", label: "Keyword Difficulty" },
        { id: "recommendations", label: "Recommendations", count: (r.recommendations ?? []).length }, { id: "quality", label: "Data Quality" }]} />
      {body[tab]}
    </div>
  );
}

export default function Serp() {
  const { site } = useSite();
  const siteId = site?.id ?? null;
  const providers = useQuery({ queryKey: ["serp-providers"], queryFn: () => api.get<any>("/serp/providers") });
  const [keyword, setKeyword] = useState("");
  const [country, setCountry] = useState("us");
  const [lang, setLang] = useState("en");
  const [target, setTarget] = useState("");
  const [urlText, setUrlText] = useState("");
  const [loaded, setLoaded] = useState<any>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const qc = useQueryClient();

  const kw = keyword.trim();
  // remember a different target page per keyword: prefill the page last used for this keyword (the user can change it)
  const last = useQuery({ queryKey: ["serp-reports", siteId, kw.toLowerCase()], enabled: !!siteId && kw.length > 2, staleTime: 30_000,
    queryFn: () => api.get<SavedReport[]>(`/serp/reports?site_id=${siteId}&keyword=${encodeURIComponent(kw)}&limit=1`) });
  const lastTarget = last.data?.[0]?.target_url ?? null;
  useEffect(() => { if (lastTarget && !target) setTarget(lastTarget); }, [lastTarget]); // eslint-disable-line react-hooks/exhaustive-deps
  const history = useQuery({ queryKey: ["serp-reports", siteId], enabled: !!siteId, queryFn: () => api.get<SavedReport[]>(`/serp/reports?site_id=${siteId}&limit=15`) });

  const urls = parseLines(urlText);
  const configured: string | undefined = providers.data?.configured;
  const hasProvider = !!configured && configured !== "none";
  const analyze = useMutation({
    mutationFn: () => api.post<any>("/serp/analyze", { keyword: kw, country: country.trim().toLowerCase(), lang: lang.trim().toLowerCase(), urls,
      site_id: siteId, target_url: target || null }),
    onSuccess: (d) => { setLoaded(d); void qc.invalidateQueries({ queryKey: ["serp-reports"] }); },
  });
  const open = useMutation({ mutationFn: (id: number) => api.get<any>(`/serp/reports/${id}`), onSuccess: (d) => {
    setLoaded(d); setKeyword(d.query?.keyword ?? d.keyword); setTarget(d.query?.target_url ?? ""); } });
  const r = loaded;
  const canSubmit = !!kw && urls.length <= 20 && (hasProvider || urls.length > 0);
  const submit = (e: FormEvent) => { e.preventDefault(); if (canSubmit) analyze.mutate(); };

  return (
    <div>
      <PageHeader icon={<SearchIcon />} title="SERP Analysis" description="Discover search opportunities automatically, or compare one of your pages with the results for a keyword" />
      <div className="space-y-3">
        <SerpDiscovery siteId={siteId} />
        <Card title="Analyse a keyword" description={site ? `Website: ${site.url}. Its pages are never counted as competitors.` : "No website selected."}>
          <form ref={formRef} onSubmit={submit} className="space-y-3">
            <div className="grid gap-3 sm:grid-cols-[1fr,6rem,6rem]">
              <Field label="Keyword"><Input value={keyword} onChange={(e) => setKeyword(e.target.value)} placeholder="e.g. chicago ppc management" required maxLength={200} /></Field>
              <Field label="Country"><Input value={country} onChange={(e) => setCountry(e.target.value)} maxLength={2} /></Field>
              <Field label="Language"><Input value={lang} onChange={(e) => setLang(e.target.value)} maxLength={2} /></Field>
            </div>
            <Field label="Target page (the page you want to rank for this keyword)" hint={lastTarget && target === lastTarget ? "Pre-filled with the page you used last time for this keyword." : undefined}>
              <TargetPicker siteId={siteId} siteUrl={site?.url} value={target} onChange={setTarget} />
            </Field>
            <Details summary="Paste result URLs manually (optional)">
              <Textarea rows={3} value={urlText} onChange={(e) => setUrlText(e.target.value)} placeholder="One URL per line, in ranking order (max 20)" />
            </Details>
            {!hasProvider && !urls.length && <Notice tone="warn">No search provider is configured. Add SearXNG under <Link className="underline" to="/settings">Settings</Link>, or paste result URLs.</Notice>}
            <div className="flex flex-wrap items-center gap-2">
              <Button type="submit" variant="primary" icon={<Search className="h-4 w-4" />} loading={analyze.isPending} disabled={!canSubmit}>Analyse</Button>
              {target ? <span className="text-xs text-slate-500">Compared page: <span className="break-all">{target}</span></span> : null}
            </div>
          </form>
        </Card>

        {(analyze.error || open.error) && <ErrorBox error={analyze.error ?? open.error} />}
        {analyze.isPending ? <Card><Spinner label="Searching, fetching pages and comparing… (up to a minute)" /></Card>
          : r ? <SerpReportView key={r.report_id ?? r.keyword} r={r} siteId={siteId} onChangeTarget={() => formRef.current?.scrollIntoView({ behavior: "smooth" })} />
          : <EmptyState title="No analysis yet" description="Enter a keyword, choose your target page and press Analyse." />}

        {siteId && <Card title="Saved analyses" actions={<History className="h-4 w-4 text-slate-400" />}>
          {history.data?.length ? <ul className="divide-y divide-slate-100 text-sm dark:divide-slate-800">{history.data.map((h) => (
            <li key={h.id} className="flex flex-wrap items-center justify-between gap-2 py-1.5">
              <div className="min-w-0"><span className="font-medium">{h.keyword}</span> <span className="text-xs text-slate-500">· {when(h.collected_at ?? h.created_at)} · {h.intent ?? NA} · difficulty {h.difficulty ?? NA}</span>
                <div className="truncate text-xs text-slate-500">{h.target_url ?? "No target page"}</div></div>
              <Button size="sm" loading={open.isPending && open.variables === h.id} onClick={() => open.mutate(h.id)}>Open</Button>
            </li>))}</ul> : <p className="text-sm text-slate-500">Analyses you run are saved here with their target page and collection date.</p>}
        </Card>}
      </div>
    </div>
  );
}
