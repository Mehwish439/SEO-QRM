/** Content Studio (Stage 4): tabs of the Content page. Generate new content, optimise an existing page, build a brief, find internal
 *  links and manage drafts. Everything is written from project evidence by the configured AI provider; nothing is published. Editing,
 *  approving and rejecting reuse the existing change workflow (ChangeModal). A WordPress draft is created only after approval and is
 *  never published by the platform. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, api } from "../lib/api";
import { fmtInt } from "../lib/format";
import { BeforeAfter } from "./diff";
import { Markdown } from "./markdown";
import { type Change, ChangeModal, CHANGE_STATUS_TONE, STATUS_LABEL } from "./optimization";
import { Badge, Button, Card, Checkbox, Details, EmptyState, ErrorBox, Field, Input, Notice, Select, Spinner, Textarea, Url } from "./ui";

export const CONTENT_TYPES: Record<string, string> = {
  blog_article: "SEO blog article", service_page: "Service page", landing_page: "Landing page", product_description: "Product description",
  location_page: "Location landing page",
};
const STATUS_TONE: Record<string, string> = { pass: "green", warn: "amber", fail: "red" };
const STATUS_TEXT: Record<string, string> = { pass: "Pass", warn: "Check", fail: "Fail" };

/** Blockers sent by the server when the evidence is too thin (422), shown as a list instead of a generic error. */
export function StudioError({ error }: { error: unknown }) {
  if (!error) return null;
  const blockers = error instanceof ApiError && error.detail && typeof error.detail === "object" ? (error.detail as any).blockers : null;
  if (Array.isArray(blockers) && blockers.length) {
    return (
      <div data-testid="studio-blockers" className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-200">
        <div className="font-medium">Not enough project evidence: nothing was generated.</div>
        <ul className="mt-1 list-disc pl-5">{blockers.map((b: string) => <li key={b}>{b}</li>)}</ul>
      </div>);
  }
  return <ErrorBox error={error} />;
}

export function AiMeta({ ai }: { ai?: any }) {
  if (!ai) return null;
  const u = ai.usage ?? {};
  const tokens = u.prompt_tokens != null || u.completion_tokens != null
    ? `${fmtInt(u.prompt_tokens ?? 0)} in / ${fmtInt(u.completion_tokens ?? 0)} out tokens` : "tokens not reported by the provider";
  return <p className="text-xs text-fg-muted" data-testid="ai-meta">Written by AI: {ai.provider}:{ai.model} · {tokens} · prompt {ai.prompt_version}</p>;
}

export function QualityPanel({ report }: { report?: any }) {
  if (!report) return null;
  const order = { fail: 0, warn: 1, pass: 2 } as Record<string, number>;
  const checks = [...(report.checks ?? [])].sort((a, b) => order[a.status] - order[b.status]);
  return (
    <div data-testid="quality-panel" className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <Badge tone={report.verdict === "needs_changes" ? "red" : "green"}>{report.verdict_label}</Badge>
        <span className="text-xs text-fg-muted">{report.counts?.pass ?? 0} pass · {report.counts?.warn ?? 0} to check · {report.counts?.fail ?? 0} failed</span>
      </div>
      <ul className="divide-y divide-line text-sm">
        {checks.map((c: any) => (
          <li key={c.id} className="py-1.5">
            <div className="flex items-baseline gap-2"><Badge tone={STATUS_TONE[c.status]}>{STATUS_TEXT[c.status]}</Badge><span className="font-medium">{c.label}</span></div>
            <div className="break-words text-xs text-fg-muted">{c.detail}</div>
            {c.fix && <div className="text-xs text-fg"><span className="font-medium">Fix:</span> {c.fix}</div>}
          </li>))}
      </ul>
      <p className="text-xs italic text-fg-muted">{report.note}</p>
    </div>);
}

function VerifyLists({ r }: { r: any }) {
  const rows: [string, string[]][] = [["Numbers not in the evidence", r.numbers_to_verify ?? []], ["Names not in the evidence", r.names_to_verify ?? []],
    ["Facts to fill in", r.placeholders ?? []]];
  if (!rows.some(([, v]) => v.length)) return null;
  return (
    <Notice tone="warn">
      <div className="space-y-1 text-sm" data-testid="verify-lists">
        {rows.filter(([, v]) => v.length).map(([k, v]) => <div key={k}><span className="font-medium">{k}:</span> {v.join(", ")}</div>)}
      </div>
    </Notice>);
}

/** What the project's content can be written from. */
export function EvidencePanel({ siteId, keyword }: { siteId: number; keyword?: string }) {
  const q = useQuery({ queryKey: ["content-sources", siteId, keyword ?? ""], queryFn: () => api.get<any>(`/sites/${siteId}/content/sources`, keyword ? { keyword } : undefined) });
  if (q.isLoading) return <Spinner label="Reading project evidence…" />;
  if (q.error) return <ErrorBox error={q.error} />;
  const s = q.data;
  return (
    <div data-testid="evidence-panel" className="space-y-2 text-sm">
      <div className="flex flex-wrap gap-1.5">
        <Badge tone={s.pages ? "green" : "red"}>{s.pages ? `${fmtInt(s.pages)} crawled pages` : "No crawl"}</Badge>
        <Badge tone={s.services.length ? "green" : "amber"}>{s.services.length} services</Badge>
        <Badge tone={s.products.length ? "green" : "gray"}>{s.products.length} products</Badge>
        <Badge tone={s.locations.length ? "green" : "gray"}>{s.locations.length} locations</Badge>
        {s.keyword && <Badge tone={s.keyword.in_research ? "green" : "amber"}>{s.keyword.in_research ? "keyword in research" : "keyword not in research"}</Badge>}
      </div>
      {s.missing.length > 0 && <Details summary={`Not available (${s.missing.length})`}><ul className="list-disc pl-5 text-xs text-fg-muted">{s.missing.map((m: string) => <li key={m}>{m}</li>)}</ul></Details>}
    </div>);
}

/* ------------------------------------------------------------------ generate */
export function GenerateTab({ siteId }: { siteId: number }) {
  const qc = useQueryClient();
  const [ctype, setCtype] = useState("service_page");
  const [keyword, setKeyword] = useState("");
  const [location, setLocation] = useState("");
  const [notes, setNotes] = useState("");
  const [open, setOpen] = useState<number | null>(null);
  const src = useQuery({ queryKey: ["content-sources", siteId, ""], queryFn: () => api.get<any>(`/sites/${siteId}/content/sources`) });
  const gen = useMutation({
    mutationFn: () => api.post<any>(`/sites/${siteId}/content/generate`, { content_type: ctype, keyword: keyword.trim(), location: location || null, notes }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["content-drafts", siteId] }),
  });
  const blockers: string[] = src.data?.content_types?.[ctype]?.blockers ?? [];
  const r = gen.data;
  return (
    <div className="grid gap-3 lg:grid-cols-2">
      <div className="min-w-0 space-y-3">
        <Card title="Generate content" description="Written by your AI provider from this project's evidence. Saved as a suggestion: nothing is published.">
          <div className="space-y-3">
            <Field label="Content type">
              <Select aria-label="Content type" value={ctype} onChange={(e) => setCtype(e.target.value)}>
                {Object.entries(CONTENT_TYPES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </Select>
            </Field>
            <Field label="Target keyword"><Input aria-label="Target keyword" value={keyword} onChange={(e) => setKeyword(e.target.value)} placeholder="e.g. web design services" /></Field>
            {ctype === "location_page" && (
              <Field label="Location" hint="Only places recorded in the Business Profile">
                <Select aria-label="Location" value={location} onChange={(e) => setLocation(e.target.value)}>
                  <option value="">Choose a location</option>
                  {(src.data?.locations ?? []).map((l: string) => <option key={l} value={l}>{l}</option>)}
                </Select>
              </Field>)}
            <Field label="Notes for the writer (optional)" hint="Instructions, not facts: facts come from the project evidence">
              <Textarea rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} />
            </Field>
            {blockers.length > 0 && <Notice tone="warn"><ul className="list-disc pl-5 text-sm">{blockers.map((b) => <li key={b}>{b}</li>)}</ul></Notice>}
            <Button variant="primary" loading={gen.isPending} disabled={keyword.trim().length < 2 || blockers.length > 0} onClick={() => gen.mutate()}>Generate</Button>
            <StudioError error={gen.error} />
          </div>
        </Card>
        <Card title="Project evidence"><EvidencePanel siteId={siteId} /></Card>
      </div>
      <div className="min-w-0 space-y-3">
        {gen.isPending ? <Card><Spinner label="Writing from project evidence…" /></Card>
          : !r ? <Card><EmptyState title="No draft yet" description="Choose a content type and keyword, then Generate. The draft is checked for quality and saved for review." /></Card>
          : (
            <>
              <Card title="Draft (suggested)" actions={<Button size="sm" onClick={() => setOpen(r.change.id)}>Edit / approve</Button>}>
                <AiMeta ai={r.ai} />
                <p className="mb-2 text-xs text-fg-muted">Suggested address: <Url href={r.change.url} /></p>
                <div data-testid="draft-preview"><Markdown text={r.content} className="text-sm" /></div>
              </Card>
              <VerifyLists r={r} />
              <Card title="Quality checks"><QualityPanel report={r.quality} /></Card>
              <Card title={`Evidence used (${r.evidence.length})`}>
                <ul className="space-y-1 text-xs">{r.evidence.map((e: any) => <li key={e.id}><Badge>{e.id}</Badge> {e.text} <span className="text-fg-muted">({e.source})</span></li>)}</ul>
                {r.notes?.length > 0 && <p className="mt-2 text-xs text-fg-muted">{r.notes.join(" ")}</p>}
              </Card>
            </>)}
      </div>
      {open != null && <ChangeModal id={open} onClose={() => setOpen(null)} />}
    </div>);
}

/* ------------------------------------------------------------------ optimise an existing page */
export function OptimizeTab({ siteId }: { siteId: number }) {
  const [url, setUrl] = useState("");
  const [keyword, setKeyword] = useState("");
  const [notes, setNotes] = useState("");
  const [open, setOpen] = useState<number | null>(null);
  const run = useMutation({ mutationFn: () => api.post<any>(`/sites/${siteId}/content/optimize-page`, { url: url.trim(), keyword: keyword.trim() || null, notes }) });
  const r = run.data;
  return (
    <div className="space-y-3">
      <Card title="Optimise an existing page" description="Every element at once, each with its reason. Each proposal is saved as its own suggested change; the live page is not touched.">
        <div className="grid gap-3 md:grid-cols-3">
          <Field label="Page URL (from the latest crawl)"><Input aria-label="Page URL" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://…" /></Field>
          <Field label="Target keyword (optional)" hint="Default: the research keyword mapped to the page, else its top Search Console query"><Input aria-label="Page keyword" value={keyword} onChange={(e) => setKeyword(e.target.value)} /></Field>
          <Field label="Notes (optional)"><Input value={notes} onChange={(e) => setNotes(e.target.value)} /></Field>
        </div>
        <div className="mt-3"><Button variant="primary" loading={run.isPending} disabled={!/^https?:\/\//.test(url.trim())} onClick={() => run.mutate()}>Analyse and propose</Button></div>
        <div className="mt-2"><StudioError error={run.error} /></div>
      </Card>
      {run.isPending && <Card><Spinner label="Reading the page and writing proposals…" /></Card>}
      {r && (
        <>
          <Card title="Original and proposed" description={r.keyword ? `Target search: “${r.keyword.keyword}” (${r.keyword.intent_label} intent, ${r.keyword.intent_source})` : "No target keyword known for this page"}>
            <AiMeta ai={r.ai} />
            <div data-testid="side-by-side"><BeforeAfter rows={r.comparison.map((c: any) => ({ location: c.label, current: c.current, suggested: c.proposed }))} suggestedLabel="Proposed" /></div>
            <ul className="mt-3 space-y-2 text-sm" data-testid="reasons">
              {r.comparison.map((c: any) => (
                <li key={c.change_id} className="flex flex-wrap items-baseline justify-between gap-2 border-t border-line pt-2">
                  <span className="min-w-0"><span className="font-medium">{c.label}:</span> {c.reason} {c.evidence.length > 0 && <span className="text-xs text-fg-muted">(evidence {c.evidence.join(", ")})</span>}</span>
                  <Button size="sm" onClick={() => setOpen(c.change_id)}>Review</Button>
                </li>))}
            </ul>
            {r.wordpress && <p className="mt-2 text-xs text-fg-muted">{r.wordpress.note}</p>}
          </Card>
          <div className="grid gap-3 lg:grid-cols-2">
            <Card title="Assessment">
              <dl className="space-y-1 text-sm">
                {([["keyword_coverage", "Keyword coverage"], ["intent_alignment", "Search intent"], ["clarity", "Clarity and usefulness"]] as [string, string][]).map(([k, label]) => (
                  <div key={k}><dt className="inline font-medium">{label}: </dt><dd className="inline">{r.assessment[k] ?? "Not available"}</dd></div>))}
              </dl>
              {r.assessment.structure?.length > 0 && <ul className="mt-2 list-disc pl-5 text-sm">{r.assessment.structure.map((s: string) => <li key={s}>{s}</li>)}</ul>}
            </Card>
            <Card title="Quality of the proposed page"><QualityPanel report={r.quality} /></Card>
          </div>
          <LinkTables data={r.internal_links} />
        </>)}
      {open != null && <ChangeModal id={open} onClose={() => setOpen(null)} />}
    </div>);
}

/* ------------------------------------------------------------------ brief */
export function BriefTab({ siteId }: { siteId: number }) {
  const [keyword, setKeyword] = useState("");
  const [useAi, setUseAi] = useState(false);
  const [copied, setCopied] = useState(false);
  const run = useMutation({ mutationFn: () => api.post<any>(`/sites/${siteId}/content/briefs`, { keyword: keyword.trim(), use_ai: useAi }) });
  const b = run.data?.brief;
  const ai = b?.ai;
  return (
    <div className="space-y-3">
      <Card title="Content brief" description="From project data; optional AI suggestions are validated and labelled. No word-count targets.">
        <div className="flex flex-col gap-3 md:flex-row md:items-end">
          <Field label="Primary keyword" className="flex-1"><Input aria-label="Brief keyword" value={keyword} onChange={(e) => setKeyword(e.target.value)} /></Field>
          <Checkbox label="Add AI suggestions" checked={useAi} onChange={setUseAi} />
          <Button variant="primary" loading={run.isPending} disabled={keyword.trim().length < 2} onClick={() => run.mutate()}>Create brief</Button>
        </div>
        <div className="mt-2"><StudioError error={run.error} /></div>
      </Card>
      {b && (
        <div className="grid gap-3 lg:grid-cols-2" data-testid="brief">
          <Card title={b.title} actions={<Button size="sm" onClick={() => navigator.clipboard?.writeText(run.data.markdown).then(() => setCopied(true))}>{copied ? "Copied" : "Copy as Markdown"}</Button>}>
            <dl className="space-y-1 text-sm">
              <div><dt className="inline font-medium">Recommended content: </dt><dd className="inline">{b.content_type} <span className="text-xs text-fg-muted">({b.content_type_reason})</span></dd></div>
              <div><dt className="inline font-medium">Search intent: </dt><dd className="inline">{b.search_intent}</dd></div>
              <div><dt className="inline font-medium">Secondary keywords: </dt><dd className="inline">{b.supporting_keywords.join(", ") || "Not available"}</dd></div>
              <div><dt className="inline font-medium">Suggested title / H1: </dt><dd className="inline">{b.h1}</dd></div>
            </dl>
            <h4 className="mt-3 text-sm font-medium">Recommended headings</h4>
            {b.outline.length ? <ul className="list-disc pl-5 text-sm">{b.outline.map((o: any) => <li key={o.h2}>{o.h2}{o.h3.length > 0 && <ul className="list-[circle] pl-5">{o.h3.map((h: string) => <li key={h}>{h}</li>)}</ul>}</li>)}</ul>
              : <p className="text-sm text-fg-muted">Not available: no sub-topics in the project data.</p>}
            <h4 className="mt-3 text-sm font-medium">Questions to answer</h4>
            {b.questions.length ? <ul className="list-disc pl-5 text-sm">{b.questions.map((q: string) => <li key={q}>{q}</li>)}</ul> : <p className="text-sm text-fg-muted">{b.questions_note}</p>}
            <p className="mt-3 text-xs italic text-fg-muted">{b.note}</p>
          </Card>
          <div className="space-y-3">
            <Card title="Competitor content gaps">
              {b.competitor_gaps.length ? <ul className="space-y-1 text-sm">{b.competitor_gaps.map((g: any) => <li key={g.page}><span className="font-medium">{g.competitor}</span>: {g.gap}</li>)}</ul>
                : <p className="text-sm text-fg-muted">{b.competitor_insights[0]}</p>}
            </Card>
            <Card title="Internal links">
              <ul className="space-y-1 text-sm">{b.internal_links.map((l: any, i: number) => <li key={i}>From {l.from} to {l.to} with “{l.anchor}” <span className="text-xs text-fg-muted">({l.why})</span></li>)}</ul>
            </Card>
            {b.facts_to_confirm.length > 0 && <Notice tone="warn"><ul className="list-disc pl-5 text-sm">{b.facts_to_confirm.map((f: string) => <li key={f}>{f}</li>)}</ul></Notice>}
            {ai?.status === "ok" && (
              <Card title="AI suggestions (review each one)">
                <AiMeta ai={ai} />
                {ai.title && <p className="text-sm"><span className="font-medium">Title:</span> {ai.title}</p>}
                <ul className="list-disc pl-5 text-sm">{ai.outline.map((o: any) => <li key={o.h2}>{o.h2}</li>)}{ai.questions.map((q: string) => <li key={q}>{q}</li>)}</ul>
                {ai.note && <p className="text-xs text-fg-muted">{ai.note}</p>}
              </Card>)}
            {ai && ["failed", "unavailable", "rejected"].includes(ai.status) && (
              <div data-testid="brief-ai-error" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800 dark:border-red-900 dark:bg-red-950/40 dark:text-red-200">
                AI suggestions not available: {ai.error} The brief above is built from project data only.
              </div>)}
          </div>
        </div>)}
    </div>);
}

/* ------------------------------------------------------------------ internal links */
function LinkTables({ data }: { data?: any }) {
  if (!data) return null;
  const table = (rows: any[], title: string) => (
    <Card padded={false} title={`${title} (${rows.length})`}>
      {rows.length ? (
        <table className="w-full table-fixed text-left text-sm">
          <thead className="bg-slate-50 text-xs text-slate-500 dark:bg-slate-900"><tr><th className="p-2">Source page</th><th className="p-2">Destination page</th><th className="p-2">Anchor text</th><th className="p-2">Reason</th></tr></thead>
          <tbody>{rows.map((l, i) => (
            <tr key={i} className="border-t border-line align-top">
              <td className="break-words p-2 text-xs">{l.source}</td><td className="break-words p-2 text-xs">{l.destination}</td><td className="p-2">“{l.anchor}”</td><td className="p-2 text-xs text-fg-muted">{l.reason}</td>
            </tr>))}</tbody>
        </table>) : <p className="p-3 text-sm text-fg-muted">No related page found: unrelated pages are never suggested.</p>}
    </Card>);
  return (
    <div className="space-y-3" data-testid="link-tables">
      {table(data.incoming, "Pages that should link here")}
      {table(data.outgoing, "Pages this one should link to")}
      <p className="text-xs italic text-fg-muted">{data.note}</p>
    </div>);
}

export function LinksTab({ siteId }: { siteId: number }) {
  const [url, setUrl] = useState("");
  const [keyword, setKeyword] = useState("");
  const run = useMutation({ mutationFn: () => api.post<any>(`/sites/${siteId}/content/internal-links`, { url: url.trim(), keyword: keyword.trim() || null }) });
  return (
    <div className="space-y-3">
      <Card title="Internal linking suggestions" description="Related pages of this project only, with anchor text and the reason. Nothing is inserted.">
        <div className="flex flex-col gap-3 md:flex-row md:items-end">
          <Field label="Page URL" className="flex-1"><Input aria-label="Links page URL" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://…" /></Field>
          <Field label="Topic keyword (optional)"><Input value={keyword} onChange={(e) => setKeyword(e.target.value)} /></Field>
          <Button variant="primary" loading={run.isPending} disabled={!/^https?:\/\//.test(url.trim())} onClick={() => run.mutate()}>Find links</Button>
        </div>
        <div className="mt-2"><StudioError error={run.error} /></div>
      </Card>
      <LinkTables data={run.data} />
    </div>);
}

/* ------------------------------------------------------------------ drafts */
function DraftRow({ c, siteId, onOpen }: { c: Change; siteId: number; onOpen: (id: number) => void }) {
  const qc = useQueryClient();
  const [wpType, setWpType] = useState("page");
  const [links, setLinks] = useState(false);
  const refresh = () => qc.invalidateQueries({ queryKey: ["content-drafts", siteId] });
  const recheck = useMutation({ mutationFn: () => api.post<any>(`/changes/${c.id}/quality`), onSuccess: refresh });
  const draft = useMutation({ mutationFn: () => api.post<any>(`/changes/${c.id}/wordpress-draft`, { wp_type: wpType }), onSuccess: refresh });
  const lk = useQuery({ queryKey: ["draft-links", c.id], queryFn: () => api.post<any>(`/sites/${siteId}/content/internal-links`, { change_id: c.id }), enabled: links });
  const d = c.details ?? {};
  const q = d.quality;
  const wp = d.wp_draft;
  const approved = c.status === "approved" && (c as any).approval_valid !== false;
  return (
    <li className="space-y-2 py-3" data-testid="draft-row">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{CONTENT_TYPES[c.element] ?? c.element_label}</span>
        <span className="text-sm text-fg-muted">“{d.keyword?.keyword ?? c.target_query}”</span>
        <Badge tone={CHANGE_STATUS_TONE[c.status]}>{STATUS_LABEL[c.status] ?? c.status}</Badge>
        {q && <Badge tone={q.verdict === "needs_changes" ? "red" : "green"}>{q.counts?.fail ? `${q.counts.fail} quality check(s) failed` : "quality: ready for review"}</Badge>}
        {wp ? <Badge tone={wp.verified ? "purple" : "amber"}>WordPress draft #{wp.wp_id} ({wp.status})</Badge> : <Badge>Not in WordPress</Badge>}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" onClick={() => onOpen(c.id)}>Preview, edit, approve</Button>
        <Button size="sm" loading={recheck.isPending} onClick={() => recheck.mutate()}>Re-check quality</Button>
        <Button size="sm" onClick={() => setLinks((v) => !v)}>{links ? "Hide links" : "Internal links"}</Button>
        {!wp && (
          <>
            <Select aria-label="WordPress type" value={wpType} onChange={(e) => setWpType(e.target.value)} className="w-28"><option value="page">Page</option><option value="post">Post</option></Select>
            <Button size="sm" variant="primary" disabled={!approved} loading={draft.isPending} onClick={() => draft.mutate()}
              title={approved ? "Creates an unpublished draft in WordPress" : "Approve the content first"}>Create WordPress draft</Button>
          </>)}
      </div>
      {!approved && !wp && <p className="text-xs text-fg-muted">A WordPress draft can be created only after you approve the content.</p>}
      {wp && (
        <p className="text-xs text-fg-muted" data-testid="wp-draft-info">
          Unpublished draft in WordPress. <a className="text-brand-600 underline" href={wp.edit_url} target="_blank" rel="noreferrer">Open it in WordPress admin</a>,
          fill any placeholders and publish it yourself: the platform never publishes new content.{wp.seo_note ? ` ${wp.seo_note}` : ""}
        </p>)}
      <StudioError error={draft.error ?? recheck.error} />
      {links && (lk.isLoading ? <Spinner /> : lk.error ? <ErrorBox error={lk.error} /> : <LinkTables data={lk.data} />)}
    </li>);
}

export function DraftsTab({ siteId }: { siteId: number }) {
  const [open, setOpen] = useState<number | null>(null);
  const q = useQuery({ queryKey: ["content-drafts", siteId], queryFn: () => api.get<{ items: Change[] }>(`/sites/${siteId}/content/drafts`) });
  return (
    <Card title="Drafts and approval" description="Suggested → approved → unpublished WordPress draft → published by you in WordPress admin.">
      {q.isLoading ? <Spinner /> : q.error ? <ErrorBox error={q.error} />
        : !q.data?.items.length ? <EmptyState title="No drafts yet" description="Content you generate appears here for review." />
        : <ul className="divide-y divide-line">{q.data.items.map((c) => <DraftRow key={c.id} c={c} siteId={siteId} onOpen={setOpen} />)}</ul>}
      {open != null && <ChangeModal id={open} onClose={() => { setOpen(null); q.refetch(); }} />}
    </Card>);
}
