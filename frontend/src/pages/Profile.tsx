/** Business Profile: what the website itself says about the business, built from the crawl (and optionally read by AI).
 *  Services, products and locations read from the website are *detected* (with a confidence score and evidence) and are never
 *  verified until the owner verifies them. Facts carry their source URL and the exact quote they were checked against;
 *  assumptions are labelled. Rejected items are kept so a recheck does not propose them again. Every build or edit is a new
 *  version; the owner's decisions are carried into each rebuild. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Building2, Check, MapPin, Pencil, Plus, RefreshCw, Sparkles, Trash2, X } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import {
  Badge, Button, Card, ConfirmDialog, EmptyState, ErrorBox, Input, Notice, PageHeader, ProgressBar, Select, Spinner, StatStrip, useToast,
} from "../components/ui";
import { api } from "../lib/api";
import { useJob, useSite } from "../lib/context";
import { fmtDateTime, fmtInt } from "../lib/format";

type Source = { url: string | null; quote: string };
type Kind = "fact" | "detected" | "assumption" | "rejected";
type Evidence = { page_url?: string | null; page_title?: string | null; heading?: string | null; excerpt?: string | null; method?: string | null;
  detection_method?: string | null };
type Item = { id: string; label: string; value: string; kind: Kind; origin: string; sources: Source[]; note: string; confidence?: number;
  role?: "primary" | "secondary"; suggested_role?: string; evidence?: Evidence; category?: string | null; verified_at?: string | null;
  verification_reason?: string | null; needs_recheck?: { reason: string; since: string } | null };
type ProfileRow = {
  id: number; version: number; origin: string; crawl_id: number | null; created_at: string;
  stats: { facts: number; assumptions: number; detected?: number; verified?: number; rejected?: number };
  ai_run_uid: string | null; ai_provider: string | null; ai_model: string | null; prompt_version: string | null; note: string;
  profile: { sections: Record<string, Item[]>; unavailable: Record<string, string>; ai: any; built_from: any; owner_decisions_kept?: number };
  section_labels: Record<string, string>;
};
type Field = { value: string | null; status: string; id?: string | null; section?: string | null; confidence?: number | null; source?: string | null };
type KeyDetails = {
  name: Field; website: Field; description: Field; business_type: Field; primary_services: Field[]; secondary_services: Field[];
  other_verified_services: Field[]; detected_services: number; address: Field; city: Field; region: Field; country: Field;
  service_areas: Field[]; target_market: Field;
};
type Recheck = { needed: boolean; meaningful?: boolean; reason?: string; latest_crawl_id: number | null; built_from_crawl_id: number | null; new_services?: string[]; no_longer_found?: string[] };
type Listing = { profile: ProfileRow | null; section_labels: Record<string, string>; versions: { version: number; origin: string; created_at: string; stats: any }[];
  key_details?: KeyDetails; recheck?: Recheck | null };
type Op = { op: "confirm" | "verify" | "edit" | "remove" | "add" | "reject" | "set_role"; section: string; id?: string; value?: string };

export const ORIGIN_LABEL: Record<string, string> = {
  crawl: "From the crawl", schema: "From structured data", gsc: "From Search Console", settings: "From project settings", website: "Detected on the website",
  ai_verified: "AI, quote checked on the page", ai: "AI suggestion", rule: "Rule-based estimate", owner: "Added or verified by you",
  website_verified: "Verified automatically from the website",
};
const DETECTED_SECTIONS = ["services", "products", "locations"];
const VERIFIED_ORIGINS = ["owner", "settings", "gsc", "website_verified"];
/** Older profiles stored website-read services and locations as "fact"; they are detected, not verified. A service is verified
 *  automatically ("auto") only with strong website evidence: a dedicated page that names it, backed by the menu, structured data or
 *  the home page's services section. */
export function itemState(it: Item, section: string): "verified" | "auto" | "website" | "detected" | "assumption" | "rejected" {
  if (it.kind === "rejected") return "rejected";
  if (it.kind === "assumption") return "assumption";
  if (it.kind === "detected" || (DETECTED_SECTIONS.includes(section) && !VERIFIED_ORIGINS.includes(it.origin))) return "detected";
  if (it.origin === "website_verified") return "auto";
  return it.origin === "owner" ? "verified" : "website";
}
const pct = (c?: number | null) => (c === undefined || c === null ? null : `${Math.round(c * 100)}%`);

function StateBadge({ it, section }: { it: Item; section: string }) {
  const s = itemState(it, section);
  if (s === "verified") return <Badge tone="green" title="Added or verified by you">{it.note?.startsWith("Added by the owner") ? "Manually added" : "Verified"}</Badge>;
  if (s === "auto") return <Badge tone="green" title={it.verification_reason ?? "Verified from strong website evidence"}>Verified (website)</Badge>;
  if (s === "website") return <Badge tone="blue" title="Read from the website, Search Console or settings">Fact</Badge>;
  if (s === "detected") return <Badge tone="amber" title="Found on the website; not verified until you verify it">Detected{pct(it.confidence) ? ` · ${pct(it.confidence)}` : ""}</Badge>;
  if (s === "rejected") return <Badge tone="gray">Rejected</Badge>;
  return <Badge tone="amber">Assumption</Badge>;
}

function EvidenceBox({ it }: { it: Item }) {
  const [open, setOpen] = useState(false);
  const e = it.evidence!;
  return (
    <div className="text-[11px] text-slate-500">
      <button type="button" className="underline" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? "Hide evidence" : "View evidence"}</button>
      {open && (
        <dl className="mt-1 grid grid-cols-[7rem_1fr] gap-x-2 rounded border border-slate-200 p-2 dark:border-slate-700">
          <dt>Page</dt><dd className="truncate"><a className="text-brand-700 underline dark:text-brand-300" href={e.page_url!} target="_blank" rel="noreferrer noopener">{e.page_url}</a></dd>
          <dt>Page title</dt><dd>{e.page_title || "Not available"}</dd>
          <dt>Heading</dt><dd>{e.heading || "Not available"}</dd>
          <dt>Excerpt</dt><dd>{e.excerpt ? `“${e.excerpt}”` : "Not available"}</dd>
          <dt>Found by</dt><dd>{[e.method, e.detection_method].filter(Boolean).join(" · ") || "Not available"}</dd>
          <dt>Reason</dt><dd>{it.verification_reason || it.note || "Not available"}</dd>
        </dl>)}
    </div>
  );
}

const BATCH_TONE: Record<string, "green" | "blue" | "amber" | "red" | "gray"> = { ok: "green", reused: "blue", split: "gray", failed: "red", skipped: "amber" };
export function AiBatches({ ai }: { ai: any }) {
  const bs: any[] = ai.batches ?? [];
  const cov = ai.coverage ?? {};
  return (
    <Notice tone={ai.partial || !ai.used ? "warn" : "info"}>
      <div className="space-y-1 text-xs">
        <div>AI read the pages in {bs.filter((b) => b.status !== "split").length} batch(es) within a budget of {fmtInt(ai.budget?.input_tokens)} input / {fmtInt(ai.budget?.output_tokens)} output tokens
          per call and {fmtInt(ai.budget?.tokens_per_minute)} tokens per minute{cov.pages_total !== undefined ? ` · ${fmtInt(cov.pages_sent)} of ${fmtInt(cov.pages_total)} pages sent, ${fmtInt(cov.duplicates)} duplicate(s) skipped${cov.pages_skipped ? `, ${fmtInt(cov.pages_skipped)} over the call limit` : ""}` : ""}.
          {ai.fell_back_from ? ` Fallback provider used (primary: ${ai.fell_back_from}).` : ""}</div>
        {ai.reason && <div>{ai.reason}</div>}
        <ul className="flex flex-wrap gap-1">
          {bs.map((b, i) => <li key={i}><Badge tone={BATCH_TONE[b.status] ?? "gray"} title={[b.groups?.join(", "), b.error, b.note].filter(Boolean).join(" · ")}>
            Batch {b.n}: {b.status}{b.paced_s ? ` (waited ${b.paced_s}s)` : ""}</Badge></li>)}
        </ul>
      </div>
    </Notice>
  );
}

function ItemRow({ it, section, onOp, busy }: { it: Item; section: string; onOp: (op: Op) => void; busy: boolean }) {
  const [editing, setEditing] = useState<string | null>(null);
  const st = itemState(it, section);
  const hasRole = section === "services" || section === "products";
  return (
    <li className="flex flex-wrap items-start gap-2 border-b border-slate-100 py-1.5 text-sm last:border-0 dark:border-slate-800">
      <StateBadge it={it} section={section} />
      <div className="min-w-0 flex-1">
        {editing !== null ? (
          <div className="flex gap-1">
            <Input aria-label={`Correct ${it.label}`} value={editing} onChange={(e) => setEditing(e.target.value)} />
            <Button size="sm" disabled={!editing.trim() || busy} onClick={() => { onOp({ op: "edit", section, id: it.id, value: editing }); setEditing(null); }}>Save</Button>
            <Button size="sm" variant="ghost" onClick={() => setEditing(null)}>Cancel</Button>
          </div>
        ) : <div><span className="text-xs text-slate-500">{it.label}: </span><span className="font-medium">{it.value}</span>
          {it.role && <> <Badge tone="blue">{it.role === "primary" ? "Primary" : "Secondary"}</Badge></>}
          {!it.role && it.suggested_role === "primary" && st === "detected" && <span className="ml-1 text-[11px] text-slate-500">(suggested primary)</span>}</div>}
        <div className="text-[11px] text-slate-500">{ORIGIN_LABEL[it.origin] ?? it.origin}{it.note ? ` · ${it.note}` : ""}
          {it.category && it.category !== it.value && <> · category: {it.category}</>}{it.verified_at && <> · verified {it.verified_at.slice(0, 10)}</>}</div>
        {it.needs_recheck && <div className="text-[11px] text-amber-600">Needs recheck (since {it.needs_recheck.since}): {it.needs_recheck.reason}</div>}
        {it.evidence?.page_url && <EvidenceBox it={it} />}
        {it.sources.filter((s) => s.url).map((s, i) => (
          <div key={i} className="truncate text-[11px] text-slate-500"><a className="text-brand-700 underline dark:text-brand-300" href={s.url!} target="_blank" rel="noreferrer noopener">{s.url}</a>
            {s.quote && <span title={s.quote}> · “{s.quote}”</span>}</div>))}
      </div>
      {editing === null && st !== "rejected" && (
        <div className="flex flex-wrap gap-1">
          {st === "assumption" && <Button size="sm" variant="ghost" icon={<Check className="h-3.5 w-3.5" />} disabled={busy} aria-label={`Confirm ${it.value}`} onClick={() => onOp({ op: "confirm", section, id: it.id })}>Confirm</Button>}
          {st === "detected" && <Button size="sm" variant="ghost" icon={<Check className="h-3.5 w-3.5" />} disabled={busy} aria-label={`Verify ${it.value}`} onClick={() => onOp({ op: "verify", section, id: it.id })}>Verify</Button>}
          {(st === "detected" || st === "assumption" || st === "auto") && DETECTED_SECTIONS.includes(section) &&
            <Button size="sm" variant="ghost" icon={<X className="h-3.5 w-3.5" />} disabled={busy} aria-label={`Reject ${it.value}`} onClick={() => onOp({ op: "reject", section, id: it.id })}>Reject</Button>}
          {hasRole && (
            <Select aria-label={`Role of ${it.value}`} className="h-7 w-28 text-xs" value={it.role ?? ""} disabled={busy}
              onChange={(e) => onOp({ op: "set_role", section, id: it.id, value: e.target.value || "none" })}>
              <option value="">No role</option><option value="primary">Primary</option><option value="secondary">Secondary</option>
            </Select>)}
          <Button size="sm" variant="ghost" icon={<Pencil className="h-3.5 w-3.5" />} disabled={busy} aria-label={`Correct ${it.value}`} onClick={() => setEditing(it.value)} />
          <Button size="sm" variant="ghost" icon={<Trash2 className="h-3.5 w-3.5" />} disabled={busy} aria-label={`Remove ${it.value}`} onClick={() => onOp({ op: "remove", section, id: it.id })} />
        </div>)}
      {st === "rejected" && <Button size="sm" variant="ghost" disabled={busy} aria-label={`Restore ${it.value}`} onClick={() => onOp({ op: "verify", section, id: it.id })}>Restore as verified</Button>}
    </li>
  );
}

function Section({ id, label, items, unavailable, onOp, busy }: { id: string; label: string; items: Item[]; unavailable?: string; onOp: (op: Op) => void; busy: boolean }) {
  const [adding, setAdding] = useState<string | null>(null);
  const [showRejected, setShowRejected] = useState(false);
  const live = items.filter((i) => i.kind !== "rejected");
  const rejected = items.filter((i) => i.kind === "rejected");
  const n = (s: string) => live.filter((i) => itemState(i, id) === s).length;
  const parts = [n("auto") && `${n("auto")} verified on the website`, n("verified") && `${n("verified")} verified by you`, n("website") && `${n("website")} fact(s)`, n("detected") && `${n("detected")} detected`,
    n("assumption") && `${n("assumption")} assumption(s)`, rejected.length && `${rejected.length} rejected`].filter(Boolean);
  return (
    <Card title={label} description={parts.length ? parts.join(" · ") : undefined}
      actions={<Button size="sm" variant="ghost" icon={<Plus className="h-3.5 w-3.5" />} aria-label={`Add to ${label}`} onClick={() => setAdding("")}>Add</Button>}>
      {live.length ? <ul>{live.map((it) => <ItemRow key={it.id} it={it} section={id} onOp={onOp} busy={busy} />)}</ul>
        : <p className="text-xs text-slate-500">Not available{unavailable ? `: ${unavailable}` : "."}</p>}
      {rejected.length > 0 && (
        <div className="mt-1">
          <button type="button" className="text-[11px] text-slate-500 underline" onClick={() => setShowRejected(!showRejected)}>
            {showRejected ? "Hide" : "Show"} {rejected.length} rejected</button>
          {showRejected && <ul>{rejected.map((it) => <ItemRow key={it.id} it={it} section={id} onOp={onOp} busy={busy} />)}</ul>}
        </div>)}
      {adding !== null && (
        <div className="mt-2 flex gap-1">
          <Input aria-label={`New value for ${label}`} placeholder="Something the website does not say but you know is true" value={adding} onChange={(e) => setAdding(e.target.value)} />
          <Button size="sm" disabled={!adding.trim() || busy} onClick={() => { onOp({ op: "add", section: id, value: adding }); setAdding(null); }}>Save</Button>
          <Button size="sm" variant="ghost" onClick={() => setAdding(null)}>Cancel</Button>
        </div>)}
    </Card>
  );
}

const STATUS_LABEL: Record<string, string> = { verified: "Verified", from_website: "From the website", from_settings: "From project settings",
  detected: "Detected, not verified", missing: "Missing", assumption: "Assumption" };
function FieldValue({ f }: { f: Field | undefined }) {
  if (!f || f.status === "missing" || !f.value) return <span className="text-slate-400">Not available</span>;
  return <span>{f.value} <span className={f.status === "verified" ? "text-[11px] text-emerald-600" : "text-[11px] text-amber-600"}>({STATUS_LABEL[f.status] ?? f.status})</span></span>;
}

function KeyDetailsCard({ kd }: { kd: KeyDetails }) {
  const list = (fs: Field[]) => (fs.length ? fs.map((f) => f.value).join(", ") : null);
  const none = (t: string) => <span className="text-slate-400">{t}</span>;
  const rows: [string, ReactNode][] = [
    ["Business name", <FieldValue f={kd.name} />], ["Website", kd.website.value], ["Description", <FieldValue f={kd.description} />],
    ["Business type", <FieldValue f={kd.business_type} />],
    ["Primary services", list(kd.primary_services) ?? none(`None chosen${kd.detected_services ? ` · ${kd.detected_services} detected services to review below` : ""}`)],
    ["Secondary services", list(kd.secondary_services) ?? none("None chosen")],
    ["Address", <FieldValue f={kd.address} />],
    ["City / region / country", [kd.city.value, kd.region.value, kd.country.value].filter(Boolean).join(", ") || none("Not available")],
    ["Service areas", list(kd.service_areas) ?? none("Not available")], ["Target market", <FieldValue f={kd.target_market} />],
  ];
  return (
    <Card title="Key details" description="What keyword research, competitor discovery and recommendations rely on. Only verified values steer verified work.">
      <dl className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-2">
        {rows.map(([k, v]) => <div key={k} className="flex gap-2"><dt className="w-40 shrink-0 text-xs text-slate-500">{k}</dt><dd className="min-w-0">{v}</dd></div>)}
      </dl>
    </Card>
  );
}

type Place = { value: string | null; status: string; confirmation?: string; source?: string | null; note?: string; label?: string };
type Suggested = { country: string; region: string | null; region_name: string | null; cities: string[]; coverage: string; label: string | null;
  evidence: { what: string; url: string | null }[]; note: string };
type Locations = {
  website_language: { value: string | null; note?: string | null; source?: string | null };
  physical_location: Place[];
  service_areas: { value: string; status: string; label?: string }[];
  detected_service_areas: { value: string; status: string }[];
  target_market: { country: string | null; areas: string[]; status: string; region?: string | null; region_name?: string | null; cities?: string[];
    coverage?: string | null; label?: string | null; confirmation?: string; verification?: string };
  competitor_location: { country: string | null; areas: string[]; status: string; source?: string | null; region?: string | null; cities?: string[]; coverage?: string | null };
  registered_address?: Place; physical_address?: Place; suggested_market?: Suggested | null;
};
type Opt = { code: string; name: string };
type MarketResp = { saved: any; locations: Locations; countries: Opt[]; coverage?: Opt[] };
type GeoOptions = { regions: Opt[]; cities: string[]; coverage: Opt[] };
export type LocForm = { country: string; region: string; cities: string[]; coverage: string; areas: string; compCountry: string; compAreas: string;
  registered: string; physical: string };

const CONFIRM_LABEL: Record<string, string> = { user_confirmed: "confirmed by you", independently_verified: "independently verified", detected: "detected",
  missing: "not set" };
function Conf({ c }: { c?: string }) {
  if (!c) return null;
  return <span className={c === "detected" || c === "missing" ? "text-[11px] text-amber-600" : "text-[11px] text-emerald-600"}>({CONFIRM_LABEL[c] ?? c})</span>;
}

/** Country, state / region and city pickers backed by /market/options, plus a free-text field for other cities. */
export function MarketPicker({ form, setForm, countries: known = [] }: { form: LocForm; setForm: (f: LocForm) => void; countries?: Opt[] }) {
  const geo = useQuery({ queryKey: ["geo-options", form.country, form.region], enabled: !!form.country,
    queryFn: () => api.get<GeoOptions>(`/market/options?country=${encodeURIComponent(form.country)}&region=${encodeURIComponent(form.region)}`) });
  const countries = useQuery({ queryKey: ["geo-options"], enabled: !known.length, queryFn: () => api.get<GeoOptions & { countries: Opt[] }>("/market/options") });
  const [other, setOther] = useState("");
  const regions = geo.data?.regions ?? [];
  const cities = geo.data?.cities ?? [];
  const coverage = geo.data?.coverage ?? countries.data?.coverage ?? [];
  const addCity = (c: string) => { const v = c.trim(); if (v && !form.cities.includes(v) && form.cities.length < 10) setForm({ ...form, cities: [...form.cities, v] }); };
  return (
    <>
      <Select aria-label="Target country" value={form.country} onChange={(e) => setForm({ ...form, country: e.target.value, region: "", cities: [] })}>
        <option value="">No country</option>{(known.length ? known : countries.data?.countries ?? []).map((c) => <option key={c.code} value={c.code}>{c.name}</option>)}</Select>
      {regions.length ? (
        <Select aria-label="Target state or region" value={form.region} onChange={(e) => setForm({ ...form, region: e.target.value })}>
          <option value="">No state / region</option>{regions.map((r) => <option key={r.code} value={r.code}>{r.name}</option>)}</Select>
      ) : <Input aria-label="Target state or region" placeholder="State / region (optional)" value={form.region} onChange={(e) => setForm({ ...form, region: e.target.value })} />}
      <Select aria-label="Coverage" value={form.coverage} onChange={(e) => setForm({ ...form, coverage: e.target.value })}>
        <option value="">Coverage: choose</option>{coverage.map((c) => <option key={c.code} value={c.code}>{c.name}</option>)}</Select>
      <div className="flex gap-1">
        {cities.length > 0 && (
          <Select aria-label="Add a city" value="" onChange={(e) => addCity(e.target.value)}>
            <option value="">Add a city…</option>{cities.filter((c) => !form.cities.includes(c)).map((c) => <option key={c} value={c}>{c}</option>)}</Select>)}
        <Input aria-label="Other city" placeholder={cities.length ? "Other city" : "City"} value={other} onChange={(e) => setOther(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") { addCity(other); setOther(""); } }} />
        <Button size="sm" variant="ghost" disabled={!other.trim()} onClick={() => { addCity(other); setOther(""); }}>Add</Button>
      </div>
      <div className="flex flex-wrap gap-1 sm:col-span-2" aria-label="Selected cities">
        {form.cities.length ? form.cities.map((c) => (
          <Badge key={c} tone="blue">{c} <button type="button" aria-label={`Remove ${c}`} className="ml-1" onClick={() => setForm({ ...form, cities: form.cities.filter((x) => x !== c) })}>×</button></Badge>))
          : <span className="text-[11px] text-slate-500">No cities selected</span>}
      </div>
    </>
  );
}

const split = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean);
export function marketBody(f: LocForm, saved: any) {
  return { country: f.country || null, lang: saved?.lang ?? null, location: saved?.location ?? null, areas: split(f.areas), region: f.region,
    cities: f.cities, coverage: f.coverage || null,
    competitor: { country: f.compCountry || null, areas: split(f.compAreas) },
    addresses: { registered: f.registered.trim() || null, physical: f.physical.trim() || null } };
}

function LocationCard({ siteId }: { siteId: number }) {
  const qc = useQueryClient();
  const toast = useToast();
  const m = useQuery({ queryKey: ["market", siteId], queryFn: () => api.get<MarketResp>(`/sites/${siteId}/market`) });
  const [form, setForm] = useState<LocForm | null>(null);
  const save = useMutation({
    mutationFn: (f: LocForm) => api.put<MarketResp>(`/sites/${siteId}/market`, marketBody(f, m.data?.saved)),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["market", siteId] }); qc.invalidateQueries({ queryKey: ["profile", siteId] }); setForm(null); toast("Target market saved"); },
  });
  if (!m.data?.locations) return null;
  const L = m.data.locations;
  const T = L.target_market;
  const sv = m.data.saved ?? {};
  const st = (s: string) => <span className={s === "verified" || s === "measured" ? "text-[11px] text-emerald-600" : "text-[11px] text-amber-600"}>({s})</span>;
  const place = (x: { country: string | null; areas: string[]; status: string; cities?: string[] }) =>
    x.status === "missing" ? "Not set" : [x.country?.toUpperCase(), ...(x.cities ?? []), ...x.areas].filter(Boolean).join(", ");
  const openForm = (sug?: Suggested) => setForm({
    country: sug?.country ?? T.country ?? "", region: sug?.region ?? T.region ?? "", cities: sug?.cities ?? T.cities ?? [], coverage: sug?.coverage ?? T.coverage ?? "",
    areas: T.areas.join(", "), compCountry: sv.competitor?.country ?? "", compAreas: (sv.competitor?.areas ?? []).join(", "),
    registered: sv.addresses?.registered ?? "", physical: sv.addresses?.physical ?? "" });
  const sug = L.suggested_market;
  return (
    <Card title="Location and target market" description="Kept apart on purpose: registered address, physical location, service areas, the target SEO market and where competitors are researched. The pages' language never says where the business is."
      actions={<Button size="sm" variant="ghost" icon={<MapPin className="h-3.5 w-3.5" />} onClick={() => openForm()}>Set target market</Button>}>
      {sug && !form && (
        <Notice>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span>Suggested target market: <b>{sug.label ?? sug.country.toUpperCase()}</b>. {sug.note}
              {sug.evidence.length > 0 && <span className="block text-slate-500">{sug.evidence.map((e) => e.what).join(" ")}</span>}</span>
            <Button size="sm" onClick={() => openForm(sug)}>Review and confirm</Button>
          </div>
        </Notice>)}
      <dl className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-2">
        <div><dt className="text-xs text-slate-500">Registered address</dt>
          <dd>{L.registered_address?.value ? <>{L.registered_address.value} <Conf c={L.registered_address.confirmation} /></> : "Not available"}</dd></div>
        <div><dt className="text-xs text-slate-500">Physical location</dt>
          <dd>{L.physical_address?.value ? <>{L.physical_address.value} <Conf c={L.physical_address.confirmation} /></>
            : L.physical_location[0]?.value ? <>{L.physical_location[0].value} {st(L.physical_location[0].status)}</> : "Not available"}</dd></div>
        <div><dt className="text-xs text-slate-500">Verified service areas</dt><dd>{L.service_areas.length ? L.service_areas.map((a) => a.value).join(", ") : "Not available"}
          {L.detected_service_areas.length > 0 && <div className="text-[11px] text-amber-600">Detected, not verified: {L.detected_service_areas.map((a) => a.value).join(", ")}</div>}</dd></div>
        <div><dt className="text-xs text-slate-500">Target SEO market</dt><dd>{T.status === "missing" ? "Not set" : T.label ?? place(T)} <Conf c={T.confirmation} />
          {T.verification && <div className="text-[11px] text-slate-500">{T.verification}</div>}</dd></div>
        <div><dt className="text-xs text-slate-500">Competitor research location</dt><dd>{place(L.competitor_location)}
          {L.competitor_location.source && <span className="text-[11px] text-slate-500"> · {L.competitor_location.source}</span>}</dd></div>
        <div><dt className="text-xs text-slate-500">Website language</dt><dd>{L.website_language.value ?? "Not available"}
          {L.website_language.note && <div className="text-[11px] text-slate-500">{L.website_language.note}</div>}</dd></div>
      </dl>
      {form && (
        <div className="mt-3 grid gap-2 sm:grid-cols-2">
          <MarketPicker form={form} setForm={setForm} countries={m.data.countries} />
          <Input aria-label="Target areas" placeholder="Surrounding or custom service areas, comma-separated" value={form.areas} onChange={(e) => setForm({ ...form, areas: e.target.value })} />
          <Select aria-label="Competitor research country" value={form.compCountry} onChange={(e) => setForm({ ...form, compCountry: e.target.value })}>
            <option value="">Same as the target market</option>{m.data.countries.map((c) => <option key={c.code} value={c.code}>{c.name}</option>)}</Select>
          <Input aria-label="Competitor research areas" placeholder="Only if different from the target areas" value={form.compAreas} onChange={(e) => setForm({ ...form, compAreas: e.target.value })} />
          <Input aria-label="Registered address" placeholder="Registered address (optional)" value={form.registered} onChange={(e) => setForm({ ...form, registered: e.target.value })} />
          <Input aria-label="Physical address" placeholder="Physical location, if different (optional)" value={form.physical} onChange={(e) => setForm({ ...form, physical: e.target.value })} />
          <div className="flex gap-2 sm:col-span-2">
            <Button size="sm" variant="primary" loading={save.isPending} onClick={() => save.mutate(form)}>Save</Button>
            <Button size="sm" variant="ghost" onClick={() => setForm(null)}>Cancel</Button></div>
          {save.error && <ErrorBox error={save.error} />}
        </div>)}
    </Card>
  );
}

export default function Profile() {
  const { site } = useSite();
  const qc = useQueryClient();
  const toast = useToast();
  const [job, setJob] = useState<number | null>(null);
  const [version, setVersion] = useState<number | null>(null);
  const [confirmAi, setConfirmAi] = useState(false);
  const q = useQuery({ queryKey: ["profile", site?.id], enabled: !!site, queryFn: () => api.get<Listing>(`/sites/${site!.id}/profile`) });
  const old = useQuery({ queryKey: ["profile-version", site?.id, version], enabled: !!site && version !== null,
    queryFn: () => api.get<ProfileRow>(`/sites/${site!.id}/profile/versions/${version}`) });
  const build = useMutation({ mutationFn: (use_ai: boolean) => api.post<{ job_id: number }>(`/sites/${site!.id}/profile/build`, { use_ai }),
    onSuccess: (r) => { setJob(r.job_id); setConfirmAi(false); } });
  const edit = useMutation({ mutationFn: (op: Op) => api.put<ProfileRow>(`/sites/${site!.id}/profile`, { ops: [op] }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["profile", site?.id] }); setVersion(null); toast("Saved as a new version"); } });
  const j = useJob(job, (done) => {
    setJob(null); qc.invalidateQueries({ queryKey: ["profile", site?.id] });
    toast(done.result?.error ? done.result.error : done.status === "completed" ? "Profile built" : `Build ${done.status}`);
  });
  if (!site) return <div><PageHeader title="Business Profile" /><EmptyState title="No project selected" action={<Link to="/sites"><Button variant="primary">Projects</Button></Link>} /></div>;
  const current = q.data?.profile;
  const shown = version !== null ? old.data : current;
  const labels = q.data?.section_labels ?? {};
  const p = shown?.profile;
  const rc = q.data?.recheck;
  const changes = rc ? [(rc.new_services ?? []).length ? `new: ${rc.new_services!.join(", ")}` : "",
    (rc.no_longer_found ?? []).length ? `no longer found: ${rc.no_longer_found!.join(", ")}` : ""].filter(Boolean).join("; ") : "";
  return (
    <div className="space-y-4">
      <PageHeader title="Business Profile" icon={<Building2 className="h-5 w-5" />}
        description="What this website says about the business. Services and locations found on the website are detected, with a confidence score and the pages they came from; nothing is verified until you verify it. Keyword research, competitor discovery and AI recommendations reuse this profile."
        actions={<div className="flex gap-2">
          <Button disabled={!!job} loading={build.isPending && build.variables === false} onClick={() => build.mutate(false)}>{current ? "Recheck website" : "Build from crawl"}</Button>
          <Button variant="primary" icon={<Sparkles className="h-4 w-4" />} disabled={!!job} onClick={() => setConfirmAi(true)}>Build with AI</Button></div>} />
      {job && j && <ProgressBar value={j.progress} label={j.message ?? "Working…"} />}
      {build.error && <ErrorBox error={build.error} />}{edit.error && <ErrorBox error={edit.error} />}
      {rc?.needed && (
        <Notice tone={rc.meaningful ? "warn" : "info"}>
          <div className="flex flex-wrap items-center gap-2">
            <span>{rc.latest_crawl_id !== rc.built_from_crawl_id ? `A newer crawl (#${rc.latest_crawl_id}) exists than the one this profile was built from (#${rc.built_from_crawl_id}).` : rc.reason}
              {rc.meaningful ? ` Services changed: ${changes}.` : " No service changes were found."} Your verified, corrected and rejected items are kept when you recheck.</span>
            <Button size="sm" icon={<RefreshCw className="h-3.5 w-3.5" />} disabled={!!job} onClick={() => build.mutate(false)}>Recheck now</Button>
          </div>
        </Notice>)}
      {q.isLoading ? <Spinner /> : q.error ? <ErrorBox error={q.error} /> : !current ? (
        <EmptyState icon={<Building2 className="h-6 w-6" />} title="No profile yet"
          description="Build it from the latest crawl: services are detected from the site menu, service pages, headings and structured data, and you review them. With an AI provider, the page text is also read; every AI statement is checked against the page it quotes." />
      ) : (
        <>
          <StatStrip items={[
            { label: "Verified services/locations", value: fmtInt(shown?.stats.verified ?? 0), tone: shown?.stats.verified ? "good" : undefined },
            { label: "Detected (to review)", value: shown?.stats.detected === undefined ? "Not available" : fmtInt(shown.stats.detected), tone: shown?.stats.detected ? "warn" : undefined },
            { label: "Facts", value: fmtInt(shown?.stats.facts ?? 0) },
            { label: "Assumptions", value: fmtInt(shown?.stats.assumptions ?? 0), tone: shown?.stats.assumptions ? "warn" : undefined },
            { label: "Version", value: `${shown?.version ?? ""} (${shown?.origin === "edit" ? "your edit" : "build"})` },
            { label: "Built from", value: p?.built_from ? `Crawl #${p.built_from.crawl_id}, ${fmtInt(p.built_from.pages)} pages` : "Not available" },
          ]} />
          <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
            <Select aria-label="Profile version" className="w-56" value={version ?? ""} onChange={(e) => setVersion(e.target.value ? Number(e.target.value) : null)}>
              <option value="">Current version</option>
              {q.data!.versions.slice(1).map((v) => <option key={v.version} value={v.version}>Version {v.version} · {v.origin} · {fmtDateTime(v.created_at)}</option>)}
            </Select>
            <span>{p?.ai?.used ? `AI: ${shown?.ai_provider}:${shown?.ai_model} · prompt ${shown?.prompt_version} · ${p.ai.verified}/${p.ai.items} AI statements verified on the page`
              : `AI not used${p?.ai?.reason ? `: ${p.ai.reason}` : ""}`}</span>
            {p?.built_from?.scope && <span>· {p.built_from.scope}</span>}
            {(p?.owner_decisions_kept ?? 0) > 0 && <span>· {p!.owner_decisions_kept} of your decisions carried over</span>}
          </div>
          {p?.ai?.batches?.length > 0 && <AiBatches ai={p!.ai} />}
          {version !== null && <Notice tone="warn">You are viewing an older version. Edits always apply to the current version.</Notice>}
          {(p?.ai?.not_stated?.length ?? 0) > 0 && <Notice>The pages do not state: {p!.ai.not_stated.join(", ")}.</Notice>}
          {q.data?.key_details && version === null && <KeyDetailsCard kd={q.data.key_details} />}
          <div className="grid items-start gap-3 lg:grid-cols-2">
            {Object.entries(labels).map(([id, label]) => (
              <Section key={id} id={id} label={label} items={p?.sections[id] ?? []} unavailable={p?.unavailable[id]} busy={edit.isPending || version !== null}
                onOp={(op) => edit.mutate(op)} />))}
          </div>
        </>)}
      <LocationCard siteId={site.id} />
      <ConfirmDialog open={confirmAi} title="Build the profile with AI?" confirmLabel="Build with AI" loading={build.isPending}
        message="Text from up to 25 crawled pages is sent to the AI provider routed for “Website knowledge profile” (Settings → AI Providers). Hosted providers are used only if privacy settings allow them. Nothing on the website is changed."
        onConfirm={() => build.mutate(true)} onCancel={() => setConfirmAi(false)} />
    </div>
  );
}
