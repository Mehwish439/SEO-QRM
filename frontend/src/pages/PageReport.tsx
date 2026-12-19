import { FileText as FileTextIcon } from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, RefreshCw, Wand2 } from "lucide-react";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { BeforeAfter } from "../components/diff";
import { Ga4PageBlock } from "../components/ga4";
import { Markdown } from "../components/markdown";
import { ChangeModal, StatusBadge as ChangeStatusBadge } from "../components/optimization";
import { Badge, Button, Card, Details, EmptyState, ErrorBox, Input, Notice, PageHeader, Spinner, StatStrip, Url } from "../components/ui";
import { api } from "../lib/api";
import { useSite } from "../lib/context";

export interface Check { element: string; label: string; status: "good" | "improve" | "missing" | "not_available"; current: string; finding: string; evidence: string }
interface Query { query: string; clicks: number; impressions: number; ctr: number | null; position: number | null; intent: string; cannibalised: boolean;
  also_shown: { page: string; impressions: number; position: number | null }[] }
interface Cov { query: string; on_page: boolean; missing_words: string[]; in_headings: boolean }
interface ChangeRow { id: number; element: string; status: string; source: string; proposed_value: string; original_value: string | null; created_at: string;
  checks?: { numbers_to_verify: string[]; names_to_verify: string[]; placeholders: string[] } }
interface Report {
  available: boolean; message?: string; url: string; live_error: string | null; data_notes: string[];
  page: { title: string | null; meta_description: string | null; h1: string | null; headings: { level: number; text: string }[]; intro: string | null; intro_source: string;
    word_count: number; ctas: { text: string; destination: string }[]; internal_links_in_count: number | null; internal_links_out_count: number; template_headings_hidden?: number;
    images: { src: string; alt: string | null; template?: boolean }[]; images_missing_alt: number; schema_types: string[]; source: string; live_differences?: string[] };
  search_console: { available: boolean; message?: string; start?: string; end?: string; queries?: Query[]; query_count?: number; note?: string;
    page_totals?: { clicks: number; impressions: number; ctr: number | null; position: number | null; note: string };
    keywords?: { exact: { keyword: string; impressions_this_page: number; clicks_this_page: number; position_this_page: number | null; impressions_all_pages: number; ranking_pages: string[] | null }[];
      cluster_impressions_this_page: number; cluster_impressions_all_pages: number; page_impressions_all_queries: number; note: string } };
  coverage: Cov[]; checks: Check[]; schema_suggestions: { type: string; why: string; required: string[] }[];
  link_opportunities: { source_url: string; source_title: string | null; anchor: string; destination: string; placement: string; reason: string }[];
  changes: ChangeRow[]; recommendation?: { id: number; title: string; keywords: string[] }; analytics?: any;
}
const CHECK_TONE: Record<string, [string, string]> = { good: ["green", "Good"], improve: ["amber", "Needs work"], missing: ["red", "Missing"], not_available: ["gray", "Not available"] };
const NA = "Not available";
const fmt = (n: number | null | undefined, d = 0) => (n == null ? NA : n.toLocaleString(undefined, { maximumFractionDigits: d }));
const GEN_LABEL: Record<string, string> = { title: "title", meta_description: "meta description", h1: "H1", intro: "introduction", faq: "FAQ",
  sections: "sections", cta: "calls to action", schema: "structured data", internal_links: "internal links" };
const CHANGE_ELEMENT: Record<string, string> = { sections: "section", internal_links: "internal_link" };

/** Page-level optimisation report: the page as it is, the exact searches it is shown for, and drafts for each element. */
export default function PageReport() {
  const { site } = useSite();
  const [params, setParams] = useSearchParams();
  const url = params.get("url") ?? "";
  const recId = params.get("rec");
  const [draftUrl, setDraftUrl] = useState(url);
  const [live, setLive] = useState(false);
  const [open, setOpen] = useState<number | null>(null);
  const qc = useQueryClient();
  const key = ["page-report", site?.id, url, recId, live];
  const q = useQuery({ queryKey: key, enabled: !!site && !!url,
    queryFn: () => api.get<Report>(`/sites/${site!.id}/page-report`, { url, live, ...(recId ? { rec_id: recId } : {}) }) });
  const gen = useMutation({
    mutationFn: (v: { element: string; schema_type?: string; target_query?: string }) =>
      api.post<{ changes: { id: number }[]; message?: string }>(`/sites/${site!.id}/page-report/generate`, { url, rec_id: recId ? Number(recId) : null, ...v }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["page-report", site?.id, url] }); qc.invalidateQueries({ queryKey: ["recs"] }); },
  });
  if (!site) return <EmptyState title="Add a website first" />;
  const r = q.data;
  const latest = (el: string) => r?.changes.find((c) => c.element === (CHANGE_ELEMENT[el] ?? el) && c.status !== "rejected");
  const GenButton = ({ element, label, schema_type }: { element: string; label?: string; schema_type?: string }) => (
    <Button size="sm" variant="primary" icon={<Wand2 className="h-3.5 w-3.5" />} loading={gen.isPending && gen.variables?.element === element && gen.variables?.schema_type === schema_type}
      disabled={gen.isPending} onClick={() => gen.mutate({ element, schema_type })}>{label ?? `Generate ${GEN_LABEL[element]}`}</Button>);
  const genError = (element: string) => gen.error && gen.variables?.element === element ? <div className="mt-2"><ErrorBox error={gen.error} /></div> : null;
  const Draft = ({ element }: { element: string }) => {
    const c = latest(element);
    return c ? <div className="mt-2 rounded-lg border border-purple-200 p-3 dark:border-purple-900">
      <div className="mb-1 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
        <span>Draft #{c.id} · {c.source === "ai" ? "AI-written, review it" : c.source === "rule" ? "built from the page data" : "by you"}</span>
        <span className="flex items-center gap-2"><ChangeStatusBadge status={c.status} /><Button size="sm" onClick={() => setOpen(c.id)}>Review, edit, approve</Button></span></div>
      {(c.checks?.numbers_to_verify.length || c.checks?.names_to_verify.length) ? <Notice tone="warn">Check before publishing: these are not in your page's data
        {c.checks.numbers_to_verify.length ? ` · numbers: ${c.checks.numbers_to_verify.join(", ")}` : ""}{c.checks.names_to_verify.length ? ` · names: ${c.checks.names_to_verify.join(", ")}` : ""}.
        Keep them only if they are true for your business.</Notice> : null}
      {element === "schema" ? <pre className="overflow-x-auto rounded bg-slate-50 p-2 font-mono text-xs dark:bg-slate-900">{c.proposed_value}</pre>
        : <Markdown text={c.proposed_value} className="text-sm" />}
    </div> : null;
  };
  const sc = r?.search_console;
  return (
    <>
      <PageHeader icon={<FileTextIcon />} title="Page report" description="What the page contains now, the exact searches it is shown for, and the changes to make: each one drafted for your review, nothing published." />
      <Card>
        <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); setParams(draftUrl ? { url: draftUrl, ...(recId ? { rec: recId } : {}) } : {}); }}>
          <Input className="min-w-[18rem] flex-1" aria-label="Page URL" placeholder={`${site.url.replace(/\/$/, "")}/a-page/`} value={draftUrl} onChange={(e) => setDraftUrl(e.target.value)} />
          <Button type="submit" variant="primary">Open report</Button>
          {url && <Button type="button" icon={<RefreshCw className="h-4 w-4" />} loading={q.isFetching && live} onClick={() => setLive(true)} title="Fetch the page now as well as using the latest crawl">Read the live page</Button>}
        </form>
      </Card>
      {!url && <EmptyState title="Choose a page" description="Enter a URL of your website, or open a report from a recommendation or the Growth Plan." />}
      {q.isLoading && <Spinner label="Reading the page and its Search Console data…" />}
      {q.error && <ErrorBox error={q.error} onRetry={() => q.refetch()} />}
      {r && !r.available && <Notice tone="warn">{r.message}</Notice>}
      {r?.available && (
        <div className="mt-4 space-y-4">
          <div className="flex flex-wrap items-center gap-2 text-sm"><Url href={r.url} /><a href={r.url} target="_blank" rel="noreferrer" className="text-slate-500" aria-label="Open page"><ExternalLink className="h-4 w-4" /></a>
            <Badge>{r.page.source === "live" ? "read live just now" : "from the latest crawl"}</Badge>
            {r.recommendation && <Badge tone="blue" title={r.recommendation.title}>for recommendation #{r.recommendation.id}</Badge>}</div>
          {r.live_error && <Notice tone="warn">{r.live_error}</Notice>}
          {!!r.page.live_differences?.length && <Notice tone="warn">The live page differs from the crawl in: {r.page.live_differences.join(", ")}. Run a new crawl before relying on these values.</Notice>}
          {r.data_notes.length > 0 && <Notice><ul className="list-disc pl-5">{r.data_notes.map((n) => <li key={n}>{n}</li>)}</ul></Notice>}
          <StatStrip items={[
            { label: `Impressions${sc?.start ? ` (${sc.start} – ${sc.end})` : ""}`, value: sc?.available ? fmt(sc.page_totals?.impressions) : NA, tooltip: sc?.page_totals?.note },
            { label: "Clicks", value: sc?.available ? fmt(sc.page_totals?.clicks) : NA },
            { label: "CTR", value: sc?.page_totals?.ctr != null ? `${sc.page_totals.ctr}%` : NA },
            { label: "Avg. position", value: fmt(sc?.page_totals?.position, 1), tooltip: "Impression-weighted, over this page's queries" },
            { label: "Queries", value: sc?.available ? fmt(sc.query_count) : NA },
            { label: "Words", value: fmt(r.page.word_count) },
            { label: "Pages linking here", value: fmt(r.page.internal_links_in_count) },
          ]} />

          <Card title="A. Current page analysis" description="Each element checked against the page's own Search Console queries. Status is measured; suggestions below are drafts.">
            <div className="overflow-x-auto"><table className="w-full text-left text-sm">
              <thead className="text-xs text-slate-500"><tr><th className="p-2">Element</th><th className="p-2">Current</th><th className="p-2">Status</th><th className="p-2">What to do and why</th></tr></thead>
              <tbody>{r.checks.map((c) => <tr key={c.element} className="border-t border-slate-100 align-top dark:border-slate-800">
                <td className="p-2 font-medium">{c.label}</td>
                <td className="max-w-xs break-words p-2 text-xs">{c.current}</td>
                <td className="p-2"><Badge tone={CHECK_TONE[c.status][0]}>{CHECK_TONE[c.status][1]}</Badge></td>
                <td className="p-2 text-xs">{c.finding}{c.evidence && <div className="mt-0.5 text-slate-500">Evidence: {c.evidence}</div>}</td></tr>)}</tbody></table></div>
          </Card>

          <Card title="B. Title, meta description and H1" description="Current value next to the latest draft. Drafts use the page's text and its top Search Console query.">
            <div className="space-y-4">{(["title", "meta_description", "h1", "intro"] as const).map((el) => {
              const c = latest(el);
              const cur = el === "intro" ? r.page.intro : r.page[el];
              return <div key={el}>
                <div className="mb-1 flex flex-wrap items-center justify-between gap-2"><span className="text-sm font-medium capitalize">{GEN_LABEL[el]}</span>
                  <span className="flex items-center gap-2">{c && <><ChangeStatusBadge status={c.status} /><Button size="sm" onClick={() => setOpen(c.id)}>Review variations</Button></>}
                    <GenButton element={el} label={c ? "Generate again" : undefined} /></span></div>
                <BeforeAfter rows={[{ current: cur ?? "(missing)", suggested: c?.proposed_value ?? null }]} suggestedLabel={c ? "Suggested (AI draft)" : "Suggested"}
                  missingSuggestion={`Not drafted yet: use “Generate ${GEN_LABEL[el]}”`} />
                {el === "intro" && <p className="mt-1 text-xs text-slate-500">Current introduction from the {r.page.intro_source}.</p>}
                {genError(el)}</div>;
            })}</div>
          </Card>

          <Card title="Search Console: queries for this exact page" description={sc?.available ? `${sc.start} to ${sc.end}. ${sc.note}` : undefined}>
            {!sc?.available ? <p className="text-sm text-slate-500">{sc?.message}</p> : !sc.queries?.length ? <p className="text-sm text-slate-500">{sc.message}</p> : (
              <div className="overflow-x-auto"><table className="w-full text-left text-xs">
                <thead className="text-slate-500"><tr><th className="p-1.5">Query</th><th className="p-1.5">Intent (estimate)</th><th className="p-1.5 text-right">Impr.</th><th className="p-1.5 text-right">Clicks</th>
                  <th className="p-1.5 text-right">CTR</th><th className="p-1.5 text-right">Position</th><th className="p-1.5">On the page?</th><th className="p-1.5">Also shown in Google</th></tr></thead>
                <tbody>{sc.queries.slice(0, 30).map((x) => { const cv = r.coverage.find((c) => c.query === x.query); return (
                  <tr key={x.query} className="border-t border-slate-100 align-top dark:border-slate-800">
                    <td className="p-1.5 font-medium">{x.query}</td><td className="p-1.5">{x.intent}</td><td className="p-1.5 text-right">{fmt(x.impressions)}</td>
                    <td className="p-1.5 text-right">{fmt(x.clicks)}</td><td className="p-1.5 text-right">{x.ctr != null ? `${x.ctr}%` : NA}</td><td className="p-1.5 text-right">{fmt(x.position, 1)}</td>
                    <td className="p-1.5">{!cv ? NA : cv.on_page ? (cv.in_headings ? <Badge tone="green">in a heading</Badge> : <Badge>in the text</Badge>) : <Badge tone="amber">missing: {cv.missing_words.join(", ")}</Badge>}</td>
                    <td className="p-1.5">{x.also_shown.length ? x.also_shown.map((o) => <div key={o.page} title="Several of your pages are shown for this query (possible cannibalisation)"><Url href={o.page} /> ({o.impressions})</div>) : "—"}</td></tr>); })}</tbody></table></div>)}
            {sc?.keywords && <Details className="mt-3" summary="Keyword group of the recommendation: exact vs cluster vs page impressions">
              <p className="mb-2 text-xs text-slate-500">{sc.keywords.note}</p>
              <StatStrip items={[{ label: "Cluster, this page", value: fmt(sc.keywords.cluster_impressions_this_page) }, { label: "Cluster, all pages", value: fmt(sc.keywords.cluster_impressions_all_pages) },
                { label: "Page, all queries", value: fmt(sc.keywords.page_impressions_all_queries) }]} />
              <table className="mt-2 w-full text-left text-xs"><thead className="text-slate-500"><tr><th className="p-1">Exact keyword</th><th className="p-1 text-right">Impr. this page</th><th className="p-1 text-right">Position</th><th className="p-1 text-right">Impr. all pages</th><th className="p-1">Ranking page(s)</th></tr></thead>
                <tbody>{sc.keywords.exact.map((e) => <tr key={e.keyword} className="border-t border-slate-100 dark:border-slate-800"><td className="p-1">{e.keyword}</td>
                  <td className="p-1 text-right">{fmt(e.impressions_this_page)}</td><td className="p-1 text-right">{fmt(e.position_this_page, 1)}</td><td className="p-1 text-right">{fmt(e.impressions_all_pages)}</td>
                  <td className="p-1">{e.ranking_pages ? e.ranking_pages.map((p) => <div key={p}><Url href={p} /></div>) : "Ranking page not identified (no impressions in this period)"}</td></tr>)}</tbody></table>
            </Details>}
          </Card>

          <Ga4PageBlock ga={r.analytics} gsc={sc} />

          <Card title="C. Content: sections to add or expand" description="Drafted from the page's own text and the searches it does not answer yet. Each section says exactly where it goes."
            actions={<GenButton element="sections" label={latest("sections") ? "Generate again" : "Generate sections"} />}>
            <div className="text-xs text-slate-500">Current outline ({r.page.headings.length} content headings{r.page.template_headings_hidden ? `; ${r.page.template_headings_hidden} site-wide template headings hidden` : ""}):</div>
            <ol className="mt-1 list-decimal pl-5 text-sm">{r.page.headings.map((h, i) => <li key={i} className={h.level === 3 ? "ml-4 text-slate-600" : ""}>{h.text}</li>)}</ol>
            {genError("sections")}<Draft element="sections" />
            <div className="mt-3 flex flex-wrap gap-2"><GenButton element="faq" label={latest("faq") ? "Generate FAQ again" : "Generate FAQ"} /></div>
            {genError("faq")}<Draft element="faq" />
          </Card>

          <Card title="D. Calls to action" description="Exact wording and placement. No invented testimonials, ratings, guarantees or results."
            actions={<GenButton element="cta" label={latest("cta") ? "Generate again" : "Suggest CTAs"} />}>
            {r.page.ctas.length ? <ul className="text-sm">{r.page.ctas.map((c, i) => <li key={i}>“{c.text}” → <Url href={c.destination} /></li>)}</ul>
              : <p className="text-sm text-slate-500">No contact, quote or booking link found on this page.</p>}
            {genError("cta")}<Draft element="cta" />
          </Card>

          <Card title="E. Internal links" description="Pages of your site (from the crawl) that mention this page's topic but do not link to it yet."
            actions={<GenButton element="internal_links" label="Create link changes" />}>
            <p className="mb-2 text-xs text-slate-500">{fmt(r.page.internal_links_in_count)} page(s) link here; this page links to {fmt(r.page.internal_links_out_count)} internal page(s). “Create link changes” re-reads the source pages live and saves each link as a suggested change.</p>
            {r.link_opportunities.length ? <div className="overflow-x-auto"><table className="w-full text-left text-xs">
              <thead className="text-slate-500"><tr><th className="p-1.5">Source page</th><th className="p-1.5">Where (text on that page)</th><th className="p-1.5">Anchor</th><th className="p-1.5">Destination</th><th className="p-1.5">Why</th></tr></thead>
              <tbody>{r.link_opportunities.map((o) => <tr key={o.source_url} className="border-t border-slate-100 align-top dark:border-slate-800">
                <td className="p-1.5"><Url href={o.source_url} /></td><td className="max-w-xs p-1.5 italic">{o.placement}</td><td className="p-1.5 font-medium">{o.anchor}</td>
                <td className="p-1.5"><Url href={o.destination} /></td><td className="p-1.5">{o.reason}</td></tr>)}</tbody></table></div>
              : <p className="text-sm text-slate-500">No unlinked mentions of this page's queries, H1 or title were found on other crawled pages.</p>}
            {genError("internal_links")}
          </Card>

          <Card title="F. Images and structured data">
            <div className="grid gap-4 md:grid-cols-2">
              <div><div className="mb-1 text-sm font-medium">Images ({r.page.images.length})</div>
                {r.page.images.filter((i) => !i.template && !(i.alt ?? "").trim()).length ? <ul className="space-y-1 text-xs">{r.page.images.filter((i) => !i.template && !(i.alt ?? "").trim()).map((i) => <li key={i.src} className="break-all">
                  <span className="font-mono">{i.src}</span> <Badge tone="amber">no alt text</Badge></li>)}</ul> : <p className="text-xs text-slate-500">Every content image has alt text.</p>}
                <p className="mt-1 text-xs text-slate-500">Alt text must describe what the image actually shows; the platform cannot see images, so it does not write alt text for existing ones.</p></div>
              <div><div className="mb-1 text-sm font-medium">Structured data on the page</div>
                <div className="flex flex-wrap gap-1">{r.page.schema_types.length ? r.page.schema_types.map((t) => <Badge key={t}>{t}</Badge>) : <span className="text-xs text-slate-500">None found</span>}</div>
                {r.schema_suggestions.map((s) => <div key={s.type} className="mt-2 rounded-lg border border-slate-200 p-2 text-xs dark:border-slate-700">
                  <div className="flex items-center justify-between gap-2"><b>{s.type}</b>{["Service", "BreadcrumbList"].includes(s.type) && <GenButton element="schema" schema_type={s.type} label="Build JSON-LD" />}</div>
                  <p className="mt-1">{s.why}</p><p className="mt-1 text-slate-500">Required: {s.required.join("; ")}</p></div>)}
                {genError("schema")}<Draft element="schema" />
              </div>
            </div>
          </Card>

          {r.changes.length > 0 && <Card title="Drafts for this page" description="Approve, edit or reject each one. Approved changes are published by you; a later crawl verifies them.">
            <ul className="divide-y divide-slate-100 text-sm dark:divide-slate-800">{r.changes.map((c) => <li key={c.id} className="flex flex-wrap items-center justify-between gap-2 py-1.5">
              <span>#{c.id} · {c.element.replace("_", " ")} <span className="text-xs text-slate-500">({new Date(c.created_at).toLocaleDateString()})</span></span>
              <span className="flex items-center gap-2"><ChangeStatusBadge status={c.status} /><Button size="sm" onClick={() => setOpen(c.id)}>Open</Button></span></li>)}</ul>
            <p className="mt-2 text-xs text-slate-500">All changes: <Link className="underline" to="/changes">Changes</Link></p>
          </Card>}
        </div>)}
      {gen.isSuccess && <Notice tone="success">Saved as a suggested change. Nothing has been changed on your website.</Notice>}
      {open !== null && <ChangeModal id={open} onClose={() => { setOpen(null); qc.invalidateQueries({ queryKey: ["page-report", site.id, url] }); }} />}
    </>
  );
}
