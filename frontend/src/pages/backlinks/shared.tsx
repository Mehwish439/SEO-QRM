import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { NavLink } from "react-router-dom";
import { Badge, Button, Drawer, ErrorBox, Field, Input, Notice, PageHeader, PriorityIndicator, Spinner, Textarea, Url } from "../../components/ui";
import { api } from "../../lib/api";

export const NA = "Not available";
export const num = (v: number | null | undefined) => (v === null || v === undefined ? NA : v.toLocaleString());
export const day = (v?: string | null) => (v ? String(v).slice(0, 10) : NA);

export const BL_NAV: { to: string; label: string }[] = [
  { to: "/backlinks", label: "Overview" },
  { to: "/backlinks/profile", label: "Profile" },
  { to: "/backlinks/gaps", label: "Competitor Gap" },
  { to: "/backlinks/opportunities", label: "Opportunities" },
  { to: "/backlinks/strategy", label: "AI Strategy" },
  { to: "/backlinks/outreach", label: "Outreach" },
  { to: "/backlinks/sources", label: "Data Sources" },
  { to: "/backlinks/imports", label: "Import History" },
];

/** The section's own navigation: a compact strip that scrolls inside itself on narrow screens (the page never overflows). */
export function BacklinkNav() {
  return (
    <nav aria-label="Backlinks sections" className="-mx-1 mb-3 overflow-x-auto">
      <ul className="flex min-w-max gap-1 px-1">
        {BL_NAV.map((n) => (
          <li key={n.to}>
            <NavLink end to={n.to} className={({ isActive }) => `block rounded-md px-2.5 py-1 text-xs font-medium ${isActive ? "bg-surface-2 text-fg ring-1 ring-line" : "text-fg-muted hover:bg-surface-2 hover:text-fg"}`}>
              {n.label}
            </NavLink>
          </li>
        ))}
      </ul>
    </nav>
  );
}

export function BlHeader({ title, description, icon, actions }: { title: string; description: ReactNode; icon: ReactNode; actions?: ReactNode }) {
  return (<><PageHeader icon={icon} title={title} description={description} actions={actions} /><BacklinkNav /></>);
}

const SOURCE_TONE: Record<string, string> = {
  "GSC reported": "blue", "CSV imported": "gray", "SearXNG discovered": "amber", "Crawler detected": "teal", "AI assessed": "violet",
  "Recorded from outreach": "indigo", "Backlink data": "gray", "Added by a person": "gray",
};
export function SourceBadge({ label }: { label: string }) {
  return <Badge tone={SOURCE_TONE[label] ?? "gray"} title="Where this record comes from">{label}</Badge>;
}

const CATEGORY_TONE: Record<string, string> = {
  confirmed: "green", previously_confirmed: "amber", imported_unverified: "gray", discovered_opportunity: "blue", potential_competitor_link: "purple", internal_link: "teal",
};
export function CategoryBadge({ id, label }: { id: string; label: string }) {
  return <Badge tone={CATEGORY_TONE[id] ?? "gray"}>{label}</Badge>;
}

export const VERIFY_TONE: Record<string, string> = { link_seen: "green", page_checked: "blue", search_result: "gray", unreachable: "amber" };

export interface Evidence { kind: string; source?: string; text?: string; title?: string; query?: string; url?: string; at?: string }
export interface Prospect {
  id: number; domain: string; source_url: string; title: string; category: string; category_label: string; evidence: Evidence[]; relevance: string;
  matched_terms: string[]; target_url: string | null; target_reason: string; approach: string; competitor_domains: string[]; links_to_site: boolean | null;
  verification: string; verification_label: string; priority: string; priority_score: number;
  priority_detail: { score?: number; components?: { factor: string; points: number }[]; basis?: string; override?: { from: string; to: string; reason: string } };
  confidence: string; effort: string; status: string; status_label: string; allowed_transitions: string[]; source: string; record_kind: string; is_gap: boolean;
  contact_name: string | null; contact_email: string | null; contact_url: string | null; contacted_at: string | null; follow_up_at: string | null;
  response_at: string | null; response_summary: string; notes: string; backlink_id: number | null; follow_up_due: boolean; discovered_at: string; last_seen_at: string;
  history?: { id: number; kind: string; from_status: string | null; to_status: string | null; note: string; at: string; changes: Record<string, unknown> }[];
}

export const STATUS_TONE: Record<string, string> = {
  discovered: "gray", qualified: "blue", approved: "indigo", contacted: "amber", follow_up: "orange", responded: "teal", acquired: "green", rejected: "red",
};
export const STATUS_LABEL: Record<string, string> = {
  discovered: "Discovered", qualified: "Qualified", approved: "Approved", contacted: "Contacted", follow_up: "Follow-up required",
  responded: "Response received", acquired: "Link acquired", rejected: "Rejected",
};
const ACTION_LABEL: Record<string, string> = {
  qualified: "Qualify", approved: "Approve for outreach", contacted: "Mark as contacted", follow_up: "Needs follow-up", responded: "Record response",
  acquired: "Link acquired", rejected: "Reject", discovered: "Back to discovered",
};

export function EvidenceItems({ items }: { items: Evidence[] }) {
  if (!items.length) return <p className="text-xs text-fg-muted">No evidence stored.</p>;
  return (
    <ul className="space-y-1.5" data-testid="prospect-evidence">
      {items.map((e, i) => (
        <li key={i} className="rounded-md border border-line bg-surface-2/50 px-2.5 py-1.5 text-xs">
          <div className="flex flex-wrap items-center gap-1.5">
            {e.source && <SourceBadge label={e.source} />}
            {e.query && <span className="break-words text-fg-muted">Search: “{e.query}”</span>}
            {e.at && <span className="text-fg-subtle">{day(e.at)}</span>}
          </div>
          {(e.text || e.title) && <p className="mt-1 break-words text-fg">{e.text || e.title}</p>}
          {e.url && <div className="mt-0.5 min-w-0 break-all"><Url href={e.url} /></div>}
        </li>
      ))}
    </ul>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return <section className="space-y-1.5"><h3 className="text-2xs font-semibold uppercase tracking-[0.04em] text-fg-muted">{title}</h3>{children}</section>;
}

/** Prospect detail with the outreach workflow. Nothing here sends a message: every step records what a person did. */
export function ProspectDrawer({ id, onClose }: { id: number | null; onClose: () => void }) {
  const qc = useQueryClient();
  const q = useQuery<Prospect>({ queryKey: ["prospect", id], enabled: id !== null, queryFn: () => api.get(`/link-prospects/${id}`) });
  const [pending, setPending] = useState<string | null>(null);
  const [form, setForm] = useState<Record<string, string>>({});
  const [contact, setContact] = useState<Record<string, string> | null>(null);
  const [note, setNote] = useState("");
  const done = (p: Prospect) => {
    qc.setQueryData(["prospect", id], p);
    void qc.invalidateQueries({ queryKey: ["link-prospects"] });
    void qc.invalidateQueries({ queryKey: ["bl-overview"] });
    setPending(null); setForm({}); setContact(null); setNote("");
  };
  const status = useMutation({ mutationFn: (b: Record<string, string>) => api.post<Prospect>(`/link-prospects/${id}/status`, b), onSuccess: done });
  const edit = useMutation({ mutationFn: (b: Record<string, string | null>) => api.patch<Prospect>(`/link-prospects/${id}`, b), onSuccess: done });
  const addNote = useMutation({ mutationFn: () => api.post<Prospect>(`/link-prospects/${id}/notes`, { note }), onSuccess: done });
  const acquired = useMutation({ mutationFn: (b: Record<string, string>) => api.post<{ prospect: Prospect }>(`/link-prospects/${id}/acquired`, b), onSuccess: (r) => done(r.prospect) });
  const p = q.data;
  const err = status.error || edit.error || addNote.error || acquired.error;

  const needs = (to: string) => to === "rejected" || to === "contacted" || to === "follow_up" || to === "responded";
  const submit = () => {
    if (!pending) return;
    const body: Record<string, string> = { status: pending, note: form.note ?? "" };
    if (form.date) body[pending === "contacted" ? "contacted_at" : pending === "follow_up" ? "follow_up_at" : "response_at"] = form.date;
    if (form.summary) body.response_summary = form.summary;
    status.mutate(body);
  };
  return (
    <Drawer open={id !== null} onClose={onClose} title={p ? p.domain : "Prospect"} subtitle={p ? `${p.category_label} · ${p.record_kind}` : undefined}>
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} />}
      {p && (
        <div className="space-y-4" data-testid="prospect-detail">
          {err && <ErrorBox error={err} />}
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
            <PriorityIndicator priority={p.priority} />
            <span className="text-fg-muted">QRM score {p.priority_score}/100</span>
            <Badge tone={VERIFY_TONE[p.verification] ?? "gray"}>{p.verification_label}</Badge>
            <span className="text-fg-muted">Confidence: {p.confidence}</span>
            <span className="text-fg-muted">Effort: {p.effort}</span>
            <Badge tone={STATUS_TONE[p.status] ?? "gray"}>{p.status_label}</Badge>
          </div>
          <Notice tone="info">Discovery evidence, not a confirmed backlink. QRM never contacts anyone: the steps below record what you do yourself.</Notice>
          <Section title="Source">
            <div className="min-w-0 break-all text-xs"><Url href={p.source_url} label={p.title || p.source_url} /></div>
            <p className="break-words text-xs text-fg">{p.relevance}</p>
            {p.competitor_domains.length > 0 && <p className="break-words text-xs text-fg-muted">Associated competitors: {p.competitor_domains.join(", ")}</p>}
            <p className="text-xs text-fg-muted">Links to your website: {p.links_to_site === null ? "Not checked" : p.links_to_site ? "Yes (already a link)" : "No link found"}</p>
          </Section>
          <Section title="Suggested target page">
            {p.target_url ? <div className="min-w-0 break-all text-xs"><Url href={p.target_url} /></div> : <p className="text-xs text-fg-muted">None matched.</p>}
            <p className="break-words text-xs text-fg-muted">{p.target_reason}</p>
          </Section>
          <Section title="Suggested approach (rule-based, not AI)"><p className="break-words text-[13px] text-fg">{p.approach}</p></Section>
          <Section title="Why this priority">
            <ul className="space-y-0.5 text-xs" data-testid="prospect-score">
              {(p.priority_detail.components ?? []).map((c) => <li key={c.factor} className="flex justify-between gap-3"><span className="break-words text-fg-muted">{c.factor}</span><span className="tabular-nums">{c.points > 0 ? `+${c.points}` : c.points}</span></li>)}
            </ul>
            {p.priority_detail.basis && <p className="text-[11px] text-fg-subtle">{p.priority_detail.basis}</p>}
            {p.priority_detail.override && <p className="text-xs text-fg-muted">Changed by a person from {p.priority_detail.override.from} to {p.priority_detail.override.to}: {p.priority_detail.override.reason}</p>}
          </Section>
          <Section title={`Evidence (${p.evidence.length})`}><EvidenceItems items={p.evidence} /></Section>

          <Section title="Outreach">
            <div className="grid gap-1 text-xs sm:grid-cols-2">
              <span className="text-fg-muted">Contact: {p.contact_name || NA}</span>
              <span className="break-all text-fg-muted">Email: {p.contact_email || NA}</span>
              <span className="break-all text-fg-muted">Contact page: {p.contact_url ? <Url href={p.contact_url} /> : NA}</span>
              <span className="text-fg-muted">Contacted: {day(p.contacted_at)}</span>
              <span className={p.follow_up_due ? "font-medium text-amber-700 dark:text-amber-300" : "text-fg-muted"}>Follow-up: {day(p.follow_up_at)}{p.follow_up_due ? " (due)" : ""}</span>
              <span className="text-fg-muted">Response: {day(p.response_at)}</span>
            </div>
            {p.response_summary && <p className="break-words text-xs text-fg">{p.response_summary}</p>}
            {contact ? (
              <div className="space-y-2 rounded-md border border-line p-2">
                <p className="text-[11px] text-fg-subtle">Only details you found yourself. QRM never looks up or guesses contact information.</p>
                <div className="grid gap-2 sm:grid-cols-2">
                  <Field label="Contact name"><Input value={contact.contact_name ?? ""} onChange={(e) => setContact({ ...contact, contact_name: e.target.value })} /></Field>
                  <Field label="Contact email"><Input type="email" value={contact.contact_email ?? ""} onChange={(e) => setContact({ ...contact, contact_email: e.target.value })} /></Field>
                  <Field label="Contact page URL"><Input value={contact.contact_url ?? ""} onChange={(e) => setContact({ ...contact, contact_url: e.target.value })} /></Field>
                  <Field label="Target page on your site"><Input value={contact.target_url ?? ""} onChange={(e) => setContact({ ...contact, target_url: e.target.value })} /></Field>
                </div>
                <div className="flex justify-end gap-2">
                  <Button size="sm" onClick={() => setContact(null)}>Cancel</Button>
                  <Button size="sm" variant="primary" loading={edit.isPending} onClick={() => edit.mutate(contact)}>Save</Button>
                </div>
              </div>
            ) : <Button size="sm" onClick={() => setContact({ contact_name: p.contact_name ?? "", contact_email: p.contact_email ?? "", contact_url: p.contact_url ?? "", target_url: p.target_url ?? "" })}>Edit contact and target</Button>}
          </Section>

          {pending ? (
            <div className="space-y-2 rounded-md border border-line p-2" data-testid="status-form">
              <p className="text-xs font-medium text-fg">{ACTION_LABEL[pending] ?? pending}</p>
              {pending === "contacted" && <p className="text-[11px] text-fg-subtle">Records that you contacted the site yourself. QRM sends nothing.</p>}
              {(pending === "contacted" || pending === "follow_up" || pending === "responded") && (
                <Field label={pending === "follow_up" ? "Follow-up date" : pending === "contacted" ? "Date contacted" : "Date of response"}>
                  <Input type="date" value={form.date ?? ""} onChange={(e) => setForm({ ...form, date: e.target.value })} />
                </Field>)}
              {pending === "responded" && <Field label="What did they say?"><Textarea rows={2} value={form.summary ?? ""} onChange={(e) => setForm({ ...form, summary: e.target.value })} /></Field>}
              <Field label={pending === "rejected" ? "Why reject this prospect? (required)" : "Note (optional)"}>
                <Textarea rows={2} value={form.note ?? ""} onChange={(e) => setForm({ ...form, note: e.target.value })} />
              </Field>
              <div className="flex justify-end gap-2">
                <Button size="sm" onClick={() => { setPending(null); setForm({}); }}>Cancel</Button>
                <Button size="sm" variant={pending === "rejected" ? "danger" : "primary"} loading={status.isPending}
                  disabled={(pending === "rejected" && !(form.note ?? "").trim()) || (pending === "follow_up" && !form.date)} onClick={submit}>Confirm</Button>
              </div>
            </div>
          ) : (
            <div className="flex flex-wrap gap-2" data-testid="prospect-actions">
              {p.allowed_transitions.filter((t) => t !== "acquired").map((t) => (
                <Button key={t} size="sm" variant={t === "rejected" ? "ghost" : t === "approved" ? "primary" : "secondary"}
                  onClick={() => (needs(t) ? setPending(t) : status.mutate({ status: t, note: "" }))}>{ACTION_LABEL[t] ?? t}</Button>
              ))}
            </div>
          )}
          {p.status === "approved" && <p className="text-[11px] text-fg-subtle">Approved by a person. You can now contact the site yourself and record it here.</p>}
          {p.allowed_transitions.includes("acquired") && <AcquiredForm target={p.target_url} saving={acquired.isPending} onSave={(b) => acquired.mutate(b)} />}

          <Section title="Notes">
            {p.notes ? <pre className="whitespace-pre-wrap break-words font-sans text-xs text-fg">{p.notes}</pre> : <p className="text-xs text-fg-muted">No notes yet.</p>}
            <div className="flex gap-2"><Input aria-label="New note" value={note} onChange={(e) => setNote(e.target.value)} placeholder="Add a note…" />
              <Button size="sm" disabled={!note.trim()} loading={addNote.isPending} onClick={() => addNote.mutate()}>Add</Button></div>
          </Section>
          <Section title="History">
            <ul className="space-y-1 text-xs" data-testid="prospect-history">
              {(p.history ?? []).map((h) => (
                <li key={h.id} className="break-words text-fg-muted">
                  <span className="tabular-nums text-fg-subtle">{day(h.at)}</span>{" "}
                  {h.kind === "status" ? `${STATUS_LABEL[h.from_status ?? ""] ?? h.from_status} → ${STATUS_LABEL[h.to_status ?? ""] ?? h.to_status}` : h.kind}
                  {h.note ? `: ${h.note}` : ""}
                </li>))}
            </ul>
          </Section>
        </div>
      )}
    </Drawer>
  );
}

function AcquiredForm({ target, saving, onSave }: { target: string | null; saving: boolean; onSave: (b: Record<string, string>) => void }) {
  const [b, setB] = useState<Record<string, string>>({ source_url: "", target_url: target ?? "", anchor: "" });
  return (
    <div className="space-y-2 rounded-md border border-line p-2" data-testid="acquired-form">
      <p className="text-xs font-medium text-fg">Record the acquired link</p>
      <p className="text-[11px] text-fg-subtle">Saved as a backlink “Recorded from outreach”. It stays unverified until Verify links finds it on the page.</p>
      <div className="grid gap-2 sm:grid-cols-2">
        <Field label="Linking page URL"><Input value={b.source_url} onChange={(e) => setB({ ...b, source_url: e.target.value })} /></Field>
        <Field label="Your page it links to"><Input value={b.target_url} onChange={(e) => setB({ ...b, target_url: e.target.value })} /></Field>
        <Field label="Anchor text"><Input value={b.anchor} onChange={(e) => setB({ ...b, anchor: e.target.value })} /></Field>
      </div>
      <div className="flex justify-end"><Button size="sm" variant="primary" loading={saving} disabled={!b.source_url.trim()} onClick={() => onSave(b)}>Save link</Button></div>
    </div>
  );
}
