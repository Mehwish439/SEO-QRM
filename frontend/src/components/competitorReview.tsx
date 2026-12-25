import { useMutation } from "@tanstack/react-query";
import { Check, X } from "lucide-react";
import { api } from "../lib/api";
import { Badge, Button, Card, Details, ErrorBox } from "./ui";

const NA = "Not available";
const STATUS: Record<string, [string, string]> = {
  active: ["green", "verified"], kept: ["blue", "kept by you"], rejected: ["red", "rejected by you"],
  needs_review: ["amber", "needs review"], inactive: ["gray", "inactive"],
};

/** Keep or reject a competitor candidate yourself. Nothing is deleted; a rejected website is left out of future discovery. */
export function DecisionButtons({ siteId, comp, onChanged }: { siteId: number; comp: any; onChanged: () => void }) {
  const set = useMutation({ mutationFn: (decision: string | null) => api.put(`/sites/${siteId}/competitors/${comp.id}/decision`, { decision }), onSuccess: onChanged });
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      {comp.decision ? <Button size="sm" variant="ghost" loading={set.isPending} onClick={() => set.mutate(null)}>Undo {comp.decision === "kept" ? "keep" : "reject"}</Button> : <>
        {!comp.active && <Button size="sm" icon={<Check className="h-3.5 w-3.5" />} loading={set.isPending && set.variables === "kept"} onClick={() => set.mutate("kept")}>Keep</Button>}
        <Button size="sm" variant="ghost" icon={<X className="h-3.5 w-3.5" />} loading={set.isPending && set.variables === "rejected"} onClick={() => set.mutate("rejected")}
          aria-label={`Reject ${comp.name}`}>Reject</Button>
      </>}
      {set.error && <ErrorBox error={set.error} />}
    </span>
  );
}

/** Classification, overlapping services, location, why it qualifies and the evidence from its own website. */
export function CompetitorFacts({ comp, siteId, onChanged }: { comp: any; siteId?: number; onChanged?: () => void }) {
  const ev = comp.evidence;
  const [tone, label] = STATUS[comp.status] ?? ["gray", comp.status];
  return (
    <div className="space-y-1 text-xs text-fg-muted" data-testid={`facts-${comp.domain}`}>
      <div className="flex flex-wrap items-center gap-1.5">
        {comp.kind && <Badge tone={comp.kind === "Direct" ? "purple" : "gray"}>{comp.category_label ?? `${comp.kind} competitor`}</Badge>}
        {comp.geo_confidence && <Badge tone={comp.geo_confidence === "high" ? "green" : comp.geo_confidence === "medium" ? "amber" : "gray"}
          title="How sure the location evidence is that it serves your market">location {comp.geo_confidence}</Badge>}
        {comp.verification && <span className="text-fg-muted">{comp.verification}</span>}
        {comp.checked_at && <span className="text-fg-subtle">· checked {String(comp.checked_at).slice(0, 10)}</span>}
        {comp.source !== "manual" && <Badge tone={tone}>{label}</Badge>}
        {comp.source === "manual" && <Badge>added by you</Badge>}
        <span>Location: {comp.location || NA}</span>
        {comp.market && <span className="text-fg-subtle">· searched in {comp.market}</span>}
      </div>
      {comp.services?.length > 0 && <div>Overlapping services: {comp.services.join(", ")}</div>}
      {comp.why && <div>{comp.why}</div>}
      {comp.reason && <div className="text-amber-700 dark:text-amber-400">{comp.reason}</div>}
      <ValidationFacts v={comp.validation} siteId={siteId} compId={comp.id} onChanged={onChanged} />
      {ev && <Details summary="Evidence from its website">
        <ul className="list-disc space-y-0.5 pl-4">
          {(ev.services ?? []).map((s: any) => <li key={s.service}>{s.service}: {s.strength === "strong"
            ? s.where.map((w: any) => `${w.field} “${w.text}”`).join("; ") : "only in body text (not counted)"}</li>)}
          <li>Location: {ev.location?.match ? `${ev.location.value} (${ev.location.source})` : `not matched (${ev.location?.value ?? NA})`}</li>
          <li>Business: {(ev.business ?? []).join("; ") || "no evidence"}</li>
          {ev.score && <li>Relevance {ev.score.score}/100: {Object.entries(ev.score.parts).map(([k, v]) => `${k.replace("_", " ")} ${v}/${ev.score.max[k]}`).join(", ")}. {ev.score.audience !== "assessed" ? ev.score.audience : ""}</li>}
          {comp.found_via?.length > 0 && <li>Found through: {comp.found_via.join(", ")} (then verified on its own website)</li>}
        </ul>
      </Details>}
      {comp.analysis && <OfferAnalysis a={comp.analysis} />}
    </div>
  );
}

const VERDICT_TONE: Record<string, string> = { direct: "purple", indirect: "blue", not_competitor: "gray", needs_review: "amber" };
const AI_LABEL: Record<string, string> = { direct: "direct competitor", indirect: "indirect competitor", not_competitor: "not a competitor", unsure: "unsure" };

/** Stage 3 validation: the business models compared, the verdict with its reasons, and (on request) an AI second opinion that is
 * labelled as AI and never changes the verdict or your decision. */
export function ValidationFacts({ v, siteId, compId, onChanged }: { v: any; siteId?: number; compId?: number; onChanged?: () => void }) {
  if (!v || typeof v !== "object" || !v.verdict) return null;
  const ai = v.ai ?? {};
  const model = (m: any) => (m?.model && m.model !== "unknown" ? `${m.label}${m.uncertain ? " (uncertain)" : ""}` : "Not determined");
  return (
    <div className="space-y-0.5" data-testid="competitor-validation">
      <div className="flex flex-wrap items-center gap-1.5">
        <Badge tone={VERDICT_TONE[v.verdict] ?? "gray"}>{v.verdict_label}</Badge>
        {typeof v.confidence === "number" && <span className="text-fg-muted">confidence {Math.round(v.confidence * 100)}%</span>}
        <span className="text-fg-muted">· its model: {model(v.their_model)} · yours: {model(v.our_model)}</span>
      </div>
      <ul className="list-disc pl-4">{(v.reasons ?? []).map((r: string) => <li key={r}>{r}</li>)}</ul>
      {ai.status === "ok" ? <div data-testid="ai-opinion" className="rounded bg-surface-2 px-2 py-1">
          <Badge tone="blue">AI</Badge> <span className="font-medium">{AI_LABEL[ai.verdict] ?? ai.verdict}</span>{ai.agrees_with_rules === false ? " (disagrees with the rule-based verdict)" : ""}: {ai.reason}
          <div className="text-fg-muted">{ai.label} · {ai.provider}{ai.model ? ` / ${ai.model}` : ""} · evidence cited: {(ai.evidence_used ?? []).join(", ")}</div></div>
        : ai.status && ai.status !== "not_requested" ? <div className="text-amber-700 dark:text-amber-400" data-testid="ai-opinion-error">AI second opinion not available: {ai.error}</div> : null}
      {siteId && compId && <AskAi siteId={siteId} compId={compId} again={ai.status === "ok"} onChanged={onChanged} />}
    </div>
  );
}

/** The owner's request for an AI second opinion on one competitor (never automatic). */
function AskAi({ siteId, compId, again, onChanged }: { siteId: number; compId: number; again: boolean; onChanged?: () => void }) {
  const ask = useMutation({ mutationFn: () => api.post(`/sites/${siteId}/competitors/${compId}/validate-ai`, {}), onSuccess: () => onChanged?.() });
  return <span className="inline-flex flex-wrap items-center gap-1.5">
    <Button size="sm" variant="ghost" loading={ask.isPending} onClick={() => ask.mutate()}>{again ? "Ask AI again" : "Ask AI for a second opinion"}</Button>
    {ask.error && <ErrorBox error={ask.error} />}</span>;
}

/** What a verified competitor offers compared with you, from its own pages. No traffic, rankings or backlinks are estimated. */
export function OfferAnalysis({ a }: { a: any }) {
  return (
    <Details summary="Compared with you">
      <ul className="list-disc space-y-0.5 pl-4" data-testid="offer-analysis">
        <li>Services it lists: {(a.services_offered ?? []).join(", ") || NA}</li>
        <li>Also offered by you: {(a.shared_with_you ?? []).join(", ") || NA}</li>
        <li>Offered by it, not by you: {(a.not_offered_by_you ?? []).map((x: any) => x.name).join(", ") || "none found"}</li>
        {a.important_pages?.length > 0 && <li>Pages checked: {a.important_pages.map((u: string) => <a key={u} className="mr-2 break-all text-brand-700 hover:underline" href={u} target="_blank" rel="noreferrer noopener">{u}</a>)}</li>}
        {a.content_topics?.length > 0 && <li>Content topics: {a.content_topics.join(" · ")}</li>}
        <li className="text-fg-muted">{a.metrics}</li>
      </ul>
    </Details>
  );
}

/** Candidates that are not active: retired by discovery, needing review, or rejected by you. Kept for history, never deleted. */
export function InactiveCompetitors({ siteId, items, onChanged }: { siteId: number; items: any[]; onChanged: () => void }) {
  if (!items.length) return null;
  return (
    <Card padded={false} title={`Not active (${items.length})`}
      description="Earlier candidates that were not confirmed by the service-and-location discovery, or that you rejected. They are not used anywhere; keep one if you know it is a real competitor.">
      <ul className="divide-y divide-line" data-testid="inactive-competitors">
        {items.map((c) => (
          <li key={c.id} className="flex flex-wrap items-start justify-between gap-2 px-3.5 py-2">
            <div className="min-w-0">
              <div className="text-sm font-medium text-fg">{c.name} <span className="font-normal text-fg-muted">{c.domain}</span></div>
              <CompetitorFacts comp={c} siteId={siteId} onChanged={onChanged} />
            </div>
            <DecisionButtons siteId={siteId} comp={c} onChanged={onChanged} />
          </li>
        ))}
      </ul>
    </Card>
  );
}

// The competitor refresh (preview, review and confirmed apply) lives in its own module; re-exported for existing imports.
export { RefreshDiscovery } from "./competitorRefresh";
