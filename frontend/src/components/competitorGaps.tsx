/* What competitors have that this website does not: exact pages, sections, page types, structured data and questions,
   where each belongs on this website, and AI-drafted content (saved as a suggested change, never published). */
import { useMutation, useQuery } from "@tanstack/react-query";
import { Copy, PenLine } from "lucide-react";
import { type ReactNode, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { fmtInt, shortUrl } from "../lib/format";
import { Badge, Button, Card, Details, EmptyState, ErrorBox, Notice, Spinner, StatStrip, Tabs, Url, useShowMore } from "./ui";

type Kind = "missing_pages" | "missing_sections" | "missing_page_types" | "missing_schema" | "missing_questions" | "your_strengths";
const TABS: { id: Kind; label: string }[] = [
  { id: "missing_pages", label: "Pages you don't have" }, { id: "missing_sections", label: "Sections missing on your pages" },
  { id: "missing_page_types", label: "Page types" }, { id: "missing_schema", label: "Structured data" },
  { id: "missing_questions", label: "Questions" }, { id: "your_strengths", label: "What only you have" },
];

/** Text with [PLACEHOLDER: ...] marked, so nothing unknown is published by accident. */
export function WithPlaceholders({ text }: { text: string }) {
  return <>{text.split(/(\[PLACEHOLDER:[^\]]+\])/g).map((part, i) => part.startsWith("[PLACEHOLDER:")
    ? <mark key={i} className="rounded bg-amber-100 px-0.5 text-amber-900 dark:bg-amber-900/40 dark:text-amber-200">{part}</mark> : <span key={i}>{part}</span>)}</>;
}

function Col({ label, children }: { label: string; children: ReactNode }) {
  return <div className="min-w-0"><div className="mb-0.5 text-[11px] font-medium uppercase text-slate-500">{label}</div><div className="text-sm">{children}</div></div>;
}

function Headings({ items, max = 6 }: { items: string[]; max?: number }) {
  if (!items?.length) return <span className="text-slate-500">No H2/H3 headings</span>;
  return (
    <ul className="list-disc space-y-0.5 pl-4 text-xs text-slate-600 dark:text-slate-300">
      {items.slice(0, max).map((h, i) => <li key={i}>{h}</li>)}
      {items.length > max && <li className="list-none text-slate-400">+{items.length - max} more</li>}
    </ul>
  );
}

function DraftView({ res }: { res: any }) {
  const d = res.draft;
  const [copied, setCopied] = useState(false);
  return (
    <div className="mt-2 space-y-2 rounded-lg border border-purple-200 bg-purple-50/40 p-3 dark:border-purple-900 dark:bg-purple-950/20">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 text-xs"><Badge tone="purple">AI-written draft: review before use</Badge>
          <span className="text-slate-600 dark:text-slate-300">Saved as suggested change #{res.change.id} (not published).</span>
          <Link to="/optimization" className="font-medium text-brand-600 hover:underline dark:text-brand-400">Review and approve in AI Optimization →</Link></div>
        <Button size="sm" icon={<Copy className="h-3.5 w-3.5" />} onClick={() => { navigator.clipboard?.writeText(res.content); setCopied(true); }}>{copied ? "Copied" : "Copy all"}</Button>
      </div>
      {res.placeholders?.length > 0 && <Notice tone="warn">Fill in {res.placeholders.length} placeholder(s) with your real details before publishing: the AI was told never to invent facts your website has not published.</Notice>}
      {res.numbers_to_verify?.length > 0 && <Notice tone="warn">Check these numbers; they are not on your website: {res.numbers_to_verify.join(", ")}</Notice>}
      {res.names_to_verify?.length > 0 && <Notice tone="warn">Check these names; they are not on your website: {res.names_to_verify.join(", ")}. Keep them only if they are true for your business.</Notice>}
      <div className="space-y-2 text-sm">
        {d.title && <div><span className="text-xs text-slate-500">Title tag ({d.title.length} chars): </span><span className="font-medium"><WithPlaceholders text={d.title} /></span></div>}
        {d.meta_description && <div><span className="text-xs text-slate-500">Meta description ({d.meta_description.length} chars): </span><WithPlaceholders text={d.meta_description} /></div>}
        {d.h1 && <h3 className="text-base font-semibold">H1: <WithPlaceholders text={d.h1} /></h3>}
        {d.intro && <p className="whitespace-pre-wrap"><WithPlaceholders text={d.intro} /></p>}
        {d.sections?.map((s: any, i: number) => (
          <div key={i}><div className="font-semibold">H2: <WithPlaceholders text={s.h2} />{s.insert_after && <span className="ml-1 text-xs font-normal text-slate-500">(insert after “{s.insert_after}”)</span>}</div>
            <p className="whitespace-pre-wrap text-slate-700 dark:text-slate-300"><WithPlaceholders text={s.content} /></p></div>))}
        {d.faq?.length > 0 && <div><div className="font-semibold">FAQ</div>{d.faq.map((f: any, i: number) => (
          <div key={i} className="mt-1"><div className="font-medium"><WithPlaceholders text={f.q} /></div><p className="text-slate-700 dark:text-slate-300"><WithPlaceholders text={f.a} /></p></div>))}</div>}
        {d.cta && <p className="font-medium"><WithPlaceholders text={d.cta} /></p>}
        {d.internal_links?.length > 0 && <div className="text-xs text-slate-600 dark:text-slate-300">Internal links to add: {d.internal_links.map((l: any, i: number) => <span key={i}>{i > 0 && "; "}“{l.anchor}” → <Url href={l.url} label={shortUrl(l.url)} /></span>)}</div>}
      </div>
    </div>
  );
}

function DraftButton({ siteId, gapId, label = "Write the content (AI)" }: { siteId: number; gapId: string; label?: string }) {
  const m = useMutation({ mutationFn: () => api.post<any>(`/sites/${siteId}/competitors/gaps/${gapId}/draft`, {}) });
  return (
    <div>
      {!m.data && <Button size="sm" variant="primary" icon={<PenLine className="h-3.5 w-3.5" />} loading={m.isPending} onClick={() => m.mutate()}>{label}</Button>}
      {m.error && <div className="mt-2"><ErrorBox error={m.error} /></div>}
      {m.data && <DraftView res={m.data} />}
    </div>
  );
}

function Item({ children }: { children: ReactNode }) {
  return <li className="space-y-2 py-3 first:pt-0 last:pb-0">{children}</li>;
}

function List<T>({ items, render, empty }: { items: T[]; render: (it: T) => ReactNode; empty: string }) {
  const more = useShowMore(items, 8);
  if (!items.length) return <EmptyState title={empty} />;
  return <><ul className="divide-y divide-slate-100 dark:divide-slate-800">{more.visible.map(render)}</ul>{more.toggle}</>;
}

export function CompetitorGaps({ siteId }: { siteId: number }) {
  const [tab, setTab] = useState<Kind>("missing_pages");
  const q = useQuery<any>({ queryKey: ["competitor-gaps", siteId], queryFn: () => api.get(`/sites/${siteId}/competitors/gaps`) });
  if (q.isLoading) return <Card title="What competitors have that you don't"><Spinner /></Card>;
  if (q.error) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  const r = q.data;
  if (!r.available) return <Card title="What competitors have that you don't"><EmptyState title="Not available yet" description={r.reason} /></Card>;
  const c = r.counts;
  return (
    <Card title="What competitors have that you don't" description={`Compared page by page: your ${fmtInt(r.site.pages)} crawled pages vs ${r.competitors.map((x: any) => `${x.name} (${fmtInt(x.pages)})`).join(", ")}`}>
      <StatStrip items={[
        { label: "Pages you don't have", value: fmtInt(c.missing_pages), tone: c.missing_pages ? "warn" : undefined },
        { label: "Pages missing sections", value: fmtInt(c.missing_sections) }, { label: "Page types", value: fmtInt(c.missing_page_types) },
        { label: "Structured data types", value: fmtInt(c.missing_schema) }, { label: "Unanswered questions", value: fmtInt(c.missing_questions) },
        { label: "Topics only you cover", value: fmtInt(c.your_strengths), tone: "good" },
      ]} />
      {r.competitors.some((x: any) => x.limit_reached) && <p className="mt-2 text-xs text-amber-700 dark:text-amber-400">A competitor crawl stopped at its URL limit: pages beyond it were not compared.</p>}
      <div className="mt-3"><Tabs tabs={TABS.map((t) => ({ ...t, count: c[t.id] }))} value={tab} onChange={setTab} /></div>

      {tab === "missing_pages" && <List items={r.missing_pages} empty="Every crawled competitor topic has a matching page on your website" render={(m: any) => (
        <Item key={m.id}>
          <div className="flex flex-wrap items-center gap-2"><span className="font-semibold">{m.their_page.h1 || m.their_page.title}</span>
            <Badge tone={m.competitor_count > 1 ? "red" : "amber"}>{m.competitor_count} competitor{m.competitor_count > 1 ? "s" : ""}</Badge></div>
          <div className="grid gap-3 md:grid-cols-3">
            <Col label="They have"><div>{m.competitor.name}: <Url href={m.their_page.url} label={shortUrl(m.their_page.url)} /></div>
              <div className="text-xs text-slate-500">{fmtInt(m.their_page.words)} words · {m.their_page.headings.length} sections</div>
              {m.also.map((a: any) => <div key={a.their_page.url} className="text-xs">{a.competitor.name}: <Url href={a.their_page.url} label={shortUrl(a.their_page.url)} /></div>)}
              <Details summary="Their sections (topics only)" className="mt-1"><Headings items={m.their_page.headings} max={20} /></Details></Col>
            <Col label="You have">{m.your_page ? <><span className="text-slate-500">Closest ({Math.round(m.similarity * 100)}% match, not the same topic): </span><Url href={m.your_page.url} label={shortUrl(m.your_page.url)} /></>
              : <span className="font-medium text-red-700 dark:text-red-400">No page on your website covers this</span>}</Col>
            <Col label="Exactly what to do"><div className="font-medium">Create a new page</div><div className="break-all text-xs">Suggested URL: {m.suggested_url}</div>
              <div className="mt-1 text-xs text-slate-500">Cover these topics in your own words:</div><Headings items={m.their_page.headings} max={5} /></Col>
          </div>
          <DraftButton siteId={siteId} gapId={m.id} label="Write this page (AI)" />
        </Item>)} />}

      {tab === "missing_sections" && <List items={r.missing_sections} empty="Your pages cover the sub-topics of matching competitor pages" render={(s: any) => (
        <Item key={s.id}>
          <div className="grid gap-3 md:grid-cols-3">
            <Col label="Your page"><Url href={s.your_page.url} label={shortUrl(s.your_page.url)} /><div className="text-xs text-slate-500">{fmtInt(s.your_page.words)} words</div>
              <Details summary="Your current sections" className="mt-1"><Headings items={s.your_page.headings} max={20} /></Details></Col>
            <Col label="Their page on the same topic">{s.competitor.name}: <Url href={s.their_page.url} label={shortUrl(s.their_page.url)} /><div className="text-xs text-slate-500">{fmtInt(s.their_page.words)} words</div></Col>
            <Col label="Exactly what to do"><div className="font-medium">Add these sections to your page:</div><Headings items={s.missing_headings} max={10} /></Col>
          </div>
          <p className="text-xs text-slate-500">{s.evidence}</p>
          <DraftButton siteId={siteId} gapId={s.id} label="Write these sections (AI)" />
        </Item>)} />}

      {tab === "missing_page_types" && <List items={r.missing_page_types} empty="You have every page type your competitors have" render={(t: any) => (
        <Item key={t.id}>
          <div className="grid gap-3 md:grid-cols-3">
            <Col label="Missing on your website"><span className="font-semibold">{t.label}</span></Col>
            <Col label="They have">{t.competitors.join(", ")}{t.examples.slice(0, 3).map((u: string) => <div key={u} className="text-xs"><Url href={u} label={shortUrl(u)} /></div>)}</Col>
            <Col label="Exactly what to do"><div className="font-medium">{t.action}</div><div className="break-all text-xs">Suggested URL: {t.suggested_url}</div></Col>
          </div>
          <DraftButton siteId={siteId} gapId={t.id} label="Write this page (AI)" />
        </Item>)} />}

      {tab === "missing_schema" && <List items={r.missing_schema} empty="You use every structured-data type your competitors use" render={(s: any) => (
        <Item key={s.id}>
          <div className="grid gap-3 md:grid-cols-3">
            <Col label="Missing on your website"><span className="font-semibold">{s.schema_type}</span> structured data</Col>
            <Col label="They have">{s.competitors.join(", ")} · on {fmtInt(s.pages)} page(s)</Col>
            <Col label="Exactly what to do"><div className="font-medium">{s.action}</div><div className="text-xs text-slate-500">Only where it describes what the page really shows.</div></Col>
          </div>
          <DraftButton siteId={siteId} gapId={s.id} label="Write the JSON-LD (AI)" />
        </Item>)} />}

      {tab === "missing_questions" && <List items={r.missing_questions} empty="Your pages already cover the questions competitors answer" render={(x: any) => (
        <Item key={x.id}>
          <div className="grid gap-3 md:grid-cols-3">
            <Col label="Question they answer"><span className="font-semibold">{x.question}</span></Col>
            <Col label="Where">{x.competitors.join(", ")}{x.pages.map((u: string) => <div key={u} className="text-xs"><Url href={u} label={shortUrl(u)} /></div>)}</Col>
            <Col label="Exactly what to do"><div className="font-medium">Answer it in an FAQ on your most relevant page</div><div className="text-xs text-slate-500">Not found in any heading or text of your crawled pages.</div></Col>
          </div>
          <DraftButton siteId={siteId} gapId={x.id} label="Write the answer (AI)" />
        </Item>)} />}

      {tab === "your_strengths" && <List items={r.your_strengths} empty="Competitors cover all of your topics" render={(p: any) => (
        <Item key={p.url}>
          <div className="flex flex-wrap items-center justify-between gap-2"><div><span className="font-medium">{p.h1 || p.title}</span> <Url href={p.url} label={shortUrl(p.url)} /></div>
            <span className="text-xs text-slate-500">{fmtInt(p.words)} words · no crawled competitor has a page on this topic: keep it, link to it from related pages</span></div>
        </Item>)} />}

      <Details summary="How this is measured" className="mt-3"><p className="text-xs text-slate-500">{r.method} Drafts use your website's own pages as the only source of facts; competitor pages provide topics, never wording. Unknown facts are left as placeholders.</p></Details>
    </Card>
  );
}
