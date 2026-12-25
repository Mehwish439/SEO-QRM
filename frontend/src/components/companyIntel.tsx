/** Per-company competitor intelligence and ranked opportunities. Everything comes from crawls, the pages read during verification and
 *  saved search samples; each item links its page. Traffic, volume and backlinks are never shown because no free source measures them. */
import { Badge, Details } from "./ui";
import { fmtDateTime } from "../lib/format";

type PageSum = { url: string; title?: string; h1?: string; meta_description?: boolean; words?: number; h2?: number; inlinks?: number } | null;
type Item = { name: string; url: string | null; confidence: string; evidence?: string };
export type Company = {
  id: number; name: string; domain: string; url: string; category: string | null; category_label: string | null; geo_confidence: string | null;
  verification: string | null; checked_at: string | null;
  source: { kind: string; pages_analyzed: number; partial: boolean; crawled_at?: string | null; note?: string };
  services: Item[]; products: Item[]; industries: Item[]; markets: { name: string; source: string; confidence: string }[];
  landing_pages: PageSum[]; content_topics: { topic: string; url: string }[];
  keyword_evidence: { keyword: string; position: number; url: string; your_position: number | null; observed_at: string | null; provider: string }[];
  comparison: { shared: { service: string; yours: string; their_page: PageSum; your_page: PageSum; differences: string[]; confidence: string }[];
    they_offer_you_dont: Item[]; you_offer_they_dont: Item[]; content_gaps: { topic: string; url: string; confidence: string; evidence: string }[] };
  completeness: { complete: boolean; missing: string[]; note: string };
};
export type Opportunity = { type: string; title: string; competitors: string[]; evidence: string[]; confidence: string; priority: string; priority_reason: string;
  note?: string; your_page?: string; differences?: string[] };

const CONF_TONE: Record<string, string> = { high: "green", medium: "amber", low: "gray" };
const Conf = ({ c }: { c: string }) => <Badge tone={CONF_TONE[c] ?? "gray"} title="Confidence of the evidence">{c}</Badge>;
const A = ({ href, children }: { href: string | null | undefined; children?: React.ReactNode }) =>
  href ? <a className="break-all text-brand-700 hover:underline dark:text-brand-300" href={href} target="_blank" rel="noreferrer noopener">{children ?? href}</a> : <span className="text-fg-subtle">no page</span>;
const OPP_LABEL: Record<string, string> = { keyword: "Search visibility", missing_page: "Missing page", strengthen_page: "Strengthen a page",
  new_offering: "Offering you don't have", content_topic: "Content topic" };

function ItemList({ items, empty }: { items: Item[]; empty: string }) {
  if (!items.length) return <span className="text-fg-subtle">{empty}</span>;
  return <ul className="space-y-0.5">{items.map((x) => <li key={`${x.name}${x.url}`}>{x.name} <Conf c={x.confidence} /> <A href={x.url}>page</A></li>)}</ul>;
}

function CompanyCard({ c }: { c: Company }) {
  const cmp = c.comparison;
  return (
    <li className="rounded border border-line p-3 text-xs" data-testid={`company-${c.domain}`}>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <b>{c.name}</b> <A href={c.url}>{c.domain}</A>
        {c.category_label && <Badge tone={c.category === "direct" ? "red" : "amber"}>{c.category_label}</Badge>}
        {c.geo_confidence && <Badge tone={CONF_TONE[c.geo_confidence] ?? "gray"} title="Location confidence">location {c.geo_confidence}</Badge>}
        {c.source.partial && <Badge tone="amber">Partial analysis</Badge>}
      </div>
      <div className="mt-0.5 text-fg-muted">
        {c.verification ?? "verified on its own website"} · {c.checked_at ? `checked ${fmtDateTime(c.checked_at)}` : "check date not recorded"} ·{" "}
        {c.source.kind === "crawl" ? `${c.source.pages_analyzed} crawled pages analysed` : c.source.note}
      </div>
      <div className="mt-2 grid gap-3 md:grid-cols-3">
        <div><div className="font-medium text-fg-muted">Services & products</div><ItemList items={[...c.services, ...c.products]} empty="None identified" /></div>
        <div><div className="font-medium text-fg-muted">Industries</div><ItemList items={c.industries} empty="None identified" />
          <div className="mt-1 font-medium text-fg-muted">Markets</div>
          {c.markets.length ? <ul>{c.markets.map((m) => <li key={m.name}>{m.name} <Conf c={m.confidence} /> <span className="text-fg-subtle">({m.source})</span></li>)}</ul> : <span className="text-fg-subtle">Not stated on its website</span>}</div>
        <div><div className="font-medium text-fg-muted">Search evidence (saved samples)</div>
          {c.keyword_evidence.length ? <ul>{c.keyword_evidence.slice(0, 8).map((k) => <li key={k.keyword}>“{k.keyword}”: #{k.position} · you {k.your_position ? `#${k.your_position}` : "not in sample"} <span className="text-fg-subtle">({k.provider}, {(k.observed_at ?? "").slice(0, 10)})</span></li>)}</ul>
            : <span className="text-fg-subtle">Not seen in the saved search samples</span>}</div>
      </div>
      <Details summary={`Compared with you: ${cmp.shared.length} shared, ${cmp.they_offer_you_dont.length} only they offer, ${cmp.you_offer_they_dont.length} only you offer, ${cmp.content_gaps.length} content gaps`}>
        <div className="space-y-2" data-testid="company-comparison">
          <div><b>Overlapping services</b>{cmp.shared.length ? <ul className="mt-0.5 space-y-1">{cmp.shared.map((s) => (
            <li key={s.service}>{s.service} ↔ your “{s.yours}” <Conf c={s.confidence} /> · theirs <A href={s.their_page?.url}>{s.their_page?.words != null ? `${s.their_page.words} words` : "page"}</A> · yours <A href={s.your_page?.url}>{s.your_page?.words != null ? `${s.your_page.words} words` : "page"}</A>
              {s.differences.length > 0 && <ul className="list-disc pl-4 text-fg-muted">{s.differences.map((d) => <li key={d}>{d}</li>)}</ul>}</li>))}</ul> : <span className="text-fg-subtle"> none found</span>}</div>
          <div><b>They offer, you don't</b> <ItemList items={cmp.they_offer_you_dont} empty="none found" /></div>
          <div><b>You offer, they don't</b> <ItemList items={cmp.you_offer_they_dont} empty="none found" /></div>
          <div><b>Content topics missing from your site</b>{cmp.content_gaps.length ? <ul>{cmp.content_gaps.map((g) => <li key={g.url}>{g.topic} <Conf c={g.confidence} /> <A href={g.url}>article</A></li>)}</ul> : <span className="text-fg-subtle"> none found</span>}</div>
          {c.landing_pages.length > 0 && <div><b>Important pages</b> (most linked internally)<ul>{c.landing_pages.map((p) => p && <li key={p.url}><A href={p.url}>{p.title || p.url}</A> <span className="text-fg-subtle">{p.words} words · {p.h2} H2 · {p.inlinks} internal links · meta description {p.meta_description ? "yes" : "no"}</span></li>)}</ul></div>}
          {c.content_topics.length > 0 && <div><b>Their content topics</b> (articles, not services): {c.content_topics.map((t) => t.topic).join(" · ")}</div>}
          <p className="text-fg-muted">{c.completeness.note}{c.completeness.missing.length ? ` Missing: ${c.completeness.missing.join(", ")}.` : ""}</p>
        </div>
      </Details>
    </li>
  );
}

export function CompanyIntel({ companies }: { companies: Company[] }) {
  if (!companies.length) return <p className="text-xs text-fg-muted">No verified competitor companies yet. Run competitor discovery; directories and platforms are never listed here.</p>;
  const direct = companies.filter((c) => c.category === "direct");
  const indirect = companies.filter((c) => c.category !== "direct");
  return (
    <div className="space-y-3">
      {[["Direct competitors", direct], ["Indirect competitors", indirect]].map(([label, list]) => (
        <section key={label as string} aria-label={label as string}>
          <h3 className="mb-1 text-sm font-semibold">{label as string} ({(list as Company[]).length})</h3>
          {(list as Company[]).length ? <ul className="space-y-2">{(list as Company[]).map((c) => <CompanyCard key={c.id} c={c} />)}</ul> : <p className="text-xs text-fg-subtle">None verified.</p>}
        </section>
      ))}
    </div>
  );
}

export function Opportunities({ items }: { items: Opportunity[] }) {
  if (!items.length) return <p className="text-xs text-fg-muted">No opportunities found yet. They appear once competitors are verified and crawled, or seen in the saved search samples.</p>;
  return (
    <ul className="space-y-2 text-xs" data-testid="opportunities">
      {items.map((o) => (
        <li key={`${o.type}${o.title}`} className="rounded border border-line p-2">
          <div className="flex flex-wrap items-center gap-2 text-sm"><b>{o.title}</b><Badge tone="blue">{OPP_LABEL[o.type] ?? o.type}</Badge>
            <Badge tone={o.priority === "high" ? "red" : o.priority === "medium" ? "amber" : "gray"} title={o.priority_reason}>{o.priority} priority</Badge><Conf c={o.confidence} /></div>
          <div className="text-fg-muted">Competitors: {o.competitors.join(", ")}{o.your_page ? <> · your page <A href={o.your_page} /></> : null}</div>
          {o.differences && o.differences.length > 0 && <ul className="list-disc pl-4">{o.differences.map((d) => <li key={d}>{d}</li>)}</ul>}
          <div>Evidence: {o.evidence.map((e) => <div key={e} className="truncate">{e.startsWith("http") ? <A href={e.split(" ")[0]}>{e}</A> : e}</div>)}</div>
          {o.note && <div className="text-[11px] text-fg-muted">{o.note}</div>}
        </li>
      ))}
    </ul>
  );
}
