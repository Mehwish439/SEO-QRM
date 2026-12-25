import { MapPin } from "lucide-react";
import type { ReactNode } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip as ChartTooltip, XAxis, YAxis } from "recharts";
import { Badge, Tooltip } from "./ui";

/** Plain-language explanations shown next to each metric. */
export const HELP = {
  volume: "Average Monthly Searches: the estimated number of searches for this keyword per month in the project’s market (its location and language), from Google Ads (Keyword Planner).",
  competition: "Competition: how many advertisers bid on this keyword in Google Ads. It is advertiser competition, not how hard it is to rank organically.",
  bid: "Top-of-page bid: what advertisers have paid to show an ad at the top of Google for this keyword (low and high range). It is an advertising cost, not the cost of ranking organically.",
  difficulty: "Keyword Difficulty (estimate, 0–100): how hard it may be to rank organically, estimated from the search results: well-known sites, home pages, pages with the keyword in the title, and how long the ranking pages are. No backlink data is used, so it is not comparable to Ahrefs or Semrush.",
  intent: "Search intent: what the searcher wants. Informational: learning. Commercial investigation: comparing providers. Transactional: ready to buy, book or ask for a quote. Local commercial: a provider in a place. Navigational: another company’s website. Branded: your own name. Based on the wording, the search results and your Business Profile; “?” marks an uncertain label.",
  tier: "Primary: the main keyword of its topic. Secondary: a close variation. Long-tail: a longer, more specific search (4+ words).",
  priority: "Priority combines relevance to your services, search intent, measured demand (Google Ads, Search Console), competitors and estimated difficulty. Hover “Why this score” in the details for the exact points.",
  visibility: "Observed positions in a sample of searches made through your SearXNG search provider. This is not traffic.",
} as const;

export const PRIORITY_TONE: Record<string, string> = { Critical: "red", High: "orange", Medium: "amber", Low: "gray", critical: "red", high: "orange", medium: "amber", low: "gray" };
export const INTENT_TONE: Record<string, string> = { transactional: "green", commercial: "blue", informational: "purple", navigational: "gray" };
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

export const NA = "Not available";
export const show = (v: unknown, fmt?: (x: any) => string) => (v === null || v === undefined || v === "" ? NA : fmt ? fmt(v) : String(v));
export const money = (v: number) => `$${v.toFixed(2)}`;
export const int = (v: number) => v.toLocaleString("en-US");

export function Label({ children, help }: { children: ReactNode; help?: string }) {
  return <span className="inline-flex items-center gap-1">{children}{help && <Tooltip text={help} />}</span>;
}

export function PriorityBadge({ priority }: { priority: string }) {
  return <Badge tone={PRIORITY_TONE[priority] ?? "gray"} title={HELP.priority}>{priority}</Badge>;
}

export function IntentBadge({ intent, by }: { intent: string; by?: string }) {
  return <Badge tone={INTENT_TONE[intent] ?? "gray"} title={`${HELP.intent}${by ? ` Labelled by ${by === "AI" ? "AI (an estimate)" : "rules"}.` : ""}`}>{intent}</Badge>;
}

export const INTENT_CLASS_TONE: Record<string, string> = {
  transactional: "green", local_commercial: "teal", commercial_investigation: "blue", informational: "purple", navigational: "gray", branded: "gray",
};

/** One of the six intent classes; "?" when the evidence is thin or conflicting (the reasons are in the title). */
export function IntentClassBadge({ r }: { r: any }) {
  if (!r.intent_class) return <IntentBadge intent={r.intent} by={r.intent_by ?? r.classified_by} />;
  const d = r.intent_detail ?? {};
  return <Badge tone={INTENT_CLASS_TONE[r.intent_class] ?? "gray"} title={`${d.explanation ?? ""} Labelled by ${r.intent_by ?? "rules"}.`}>
    {r.intent_label}{r.intent_uncertain ? " ?" : ""}</Badge>;
}

/** The opportunity score's inputs: points, source and whether each input was measured, observed, estimated or missing. */
export function ScoreBreakdown({ detail }: { detail?: any }) {
  if (!detail?.components) return null;
  const kind = (k: string) => (k === "measured" || k === "fact" ? "measured" : k === "unavailable" ? "unavailable" : k === "estimate" || k === "observed" ? "estimate" : "estimate");
  return (
    <div className="space-y-1 text-xs" data-testid="score-breakdown">
      <table className="w-full"><tbody>{detail.components.map((c: any) => (
        <tr key={c.factor} className="border-t border-line">
          <td className="py-0.5 pr-2">{c.factor}</td><td className="py-0.5 pr-2 tabular-nums">{c.points > 0 ? `+${c.points}` : c.points}{c.max ? ` / ${c.max}` : ""}</td>
          <td className="py-0.5 pr-2 text-fg-muted">{String(c.value)}</td><td className="py-0.5"><SourceBadge kind={kind(c.kind) as any} /></td>
        </tr>))}</tbody></table>
      <p>Confidence: <b>{detail.confidence}</b>{detail.missing?.length ? ` · missing: ${detail.missing.join(", ")}` : ""}</p>
      <p className="text-fg-muted">{detail.note}</p>
    </div>
  );
}

/** Where a number came from: measured by Google / this platform, an estimate, an AI guess, or not available. */
export function SourceBadge({ kind }: { kind: "measured" | "search_observed" | "business_profile" | "estimate" | "ai" | "unavailable" }) {
  const map = {
    measured: ["green", "measured", "Measured: reported by Google (Ads or Search Console) or by this platform's crawler."],
    search_observed: ["indigo", "search-observed", "Observed in Google search: Search Console figures or search results for that keyword or page."],
    business_profile: ["green", "verified by owner", "From the Business Profile facts the owner verified."],
    estimate: ["amber", "estimate", "An estimate from rules or search-result composition. Directional, not exact."],
    ai: ["purple", "AI guess", "Written or labelled by AI. Not Google data; check before relying on it."],
    unavailable: ["gray", "not available", "No data from the source. Shown as Not available, never as 0."],
  } as const;
  const [tone, text, title] = map[kind];
  return <Badge tone={tone} title={title}>{text}</Badge>;
}

export function LocationLine({ location, language }: { location?: string; language?: string }) {
  return (
    <span className="inline-flex items-center gap-1 text-sm text-fg-muted">
      <MapPin className="h-4 w-4 text-brand-600" aria-hidden /> {location ?? "The project’s market"}{language ? ` · ${language}` : ""}
    </span>
  );
}

/** "Source: Google Ads API · Chicago · English · retrieved 2026-12-09", or the reason the data is missing. */
export function DataSourceLine({ ads }: { ads?: any }) {
  if (!ads) return null;
  const ok = ads.status === "ok" || ads.status === "cached";
  return (
    <p className="text-xs text-fg-muted" data-testid="source-line">
      {ok ? <>Search volume, competition and bids: <b>{ads.name ?? "Google Ads API"}</b> · {ads.location} · {ads.language} · {ads.network ?? "Google Search"} · retrieved {String(ads.retrieved_at ?? "").slice(0, 10)}{ads.api_version ? ` · API ${ads.api_version}` : ""}</>
        : <>Search volume, competition and bids: <b>Not available</b>. {ads.reason}</>}
    </p>
  );
}

/** 12 months of Google Ads search volume. Months Google did not report are left empty, not drawn as 0. */
export function MonthlyChart({ monthly }: { monthly: { year: number; month: number; searches: number | null }[] }) {
  if (!monthly?.length) return <p className="text-xs text-fg-muted">12-month history: {NA} (Google Ads gave no monthly data for this keyword).</p>;
  const data = monthly.map((m) => ({ label: `${MONTHS[m.month - 1]} ${String(m.year).slice(2)}`, searches: m.searches }));
  return (
    <div className="h-40 w-full" role="img" aria-label="Monthly searches over the last 12 months (Google Ads)">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 4, right: 4, bottom: 0, left: -16 }}>
          <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="rgb(var(--chart-grid))" />
          <XAxis dataKey="label" tick={{ fontSize: 10 }} interval={0} angle={-30} textAnchor="end" height={36} />
          <YAxis tick={{ fontSize: 10 }} allowDecimals={false} />
          <ChartTooltip formatter={(v: any) => (v === null || v === undefined ? NA : int(Number(v)))} />
          <Bar dataKey="searches" name="Searches (Google Ads)" fill="#4f46e5" radius={[3, 3, 0, 0]} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

const KIND: Record<string, "measured" | "search_observed" | "business_profile" | "estimate" | "unavailable"> = {
  measured: "measured", search_observed: "search_observed", business_profile: "business_profile", estimate: "estimate", unavailable: "unavailable" };

/** The structured part of a recommendation: measured facts separated from estimates and AI wording. */
export function StructuredRec({ rec }: { rec: any }) {
  const has = rec.supporting_data?.length || rec.steps?.length || rec.current_situation;
  if (!has) return null;
  return (
    <div className="space-y-3 text-sm">
      {rec.current_situation && <Section title="Current situation"><p>{rec.current_situation}</p></Section>}
      {rec.supporting_data?.length > 0 && (
        <Section title="Supporting data">
          <table className="w-full text-left text-xs">
            <thead><tr className="text-fg-muted"><th className="py-1 pr-2 font-medium">Fact</th><th className="py-1 pr-2 font-medium">Value</th><th className="py-1 pr-2 font-medium">Type</th><th className="py-1 font-medium">Source</th></tr></thead>
            <tbody>{rec.supporting_data.map((d: any) => (
              <tr key={d.label} className="border-t border-line">
                <td className="py-1 pr-2">{d.label}</td><td className="py-1 pr-2 font-medium">{typeof d.value === "number" ? int(d.value) : show(d.value)}</td>
                <td className="py-1 pr-2"><SourceBadge kind={KIND[d.kind] ?? "estimate"} /></td><td className="py-1 text-fg-muted">{d.source}</td>
              </tr>))}</tbody>
          </table>
        </Section>
      )}
      {rec.steps?.length > 0 && <Section title="Implementation steps"><ol className="list-decimal space-y-1 pl-5">{rec.steps.map((s: string) => <li key={s} className="break-words">{s}</li>)}</ol></Section>}
      {rec.expected_benefit && <Section title="Expected SEO benefit"><p>{rec.expected_benefit} <SourceBadge kind="estimate" /></p></Section>}
      {rec.related_keywords?.length > 0 && <Section title="Related keywords"><div className="flex flex-wrap gap-1">{rec.related_keywords.map((k: string) => <Badge key={k}>{k}</Badge>)}</div></Section>}
      {rec.related_pages?.length > 0 && <Section title="Related pages"><ul className="space-y-0.5">{rec.related_pages.map((u: string) => <li key={u} className="break-all text-xs">{u}</li>)}</ul></Section>}
      <div className="flex flex-wrap gap-3 text-xs text-fg-muted">
        {rec.confidence && <span>Confidence: <b className="text-fg">{rec.confidence}</b></span>}
        {rec.evidence_source && <span>Evidence and source: {rec.evidence_source}</span>}
      </div>
    </div>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return <div><div className="mb-1 text-xs font-medium uppercase text-fg-muted">{title}</div>{children}</div>;
}
