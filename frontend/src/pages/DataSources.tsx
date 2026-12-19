/** Settings > Integrations > Search & Trends Data Sources.
 *  Every card and form is built from the provider registry the backend returns, so a new provider type needs no frontend change. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  BookOpen, Database, ExternalLink, LineChart, Plug, Plus, RefreshCw, Search, Settings2, ShieldAlert, Trash2, TrendingUp, Wifi, X,
} from "lucide-react";
import { type FormEvent, type ReactNode, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import {
  Badge, Button, Card, Checkbox, ConfirmDialog, EmptyState, ErrorBox, Field, Input, Notice, PageHeader, Select, Spinner, Textarea, useToast,
} from "../components/ui";
import { api, fieldErrors } from "../lib/api";
import { fmtDateTime, fmtInt, timeAgo } from "../lib/format";

type FieldDef = {
  name: string; label: string; type: string; required: boolean; default: any; options: { value: string; label: string }[];
  help: string; placeholder: string; min: number | null; max: number | null; show_when: { field: string; values: string[] } | null;
};
type ProviderType = { type: string; name: string; description: string; category: string; pricing: string; icon: string; managed: boolean; multiple: boolean;
  warnings: string[]; docs_url: string; fields: FieldDef[] };
type Source = Record<string, any>;

const ICONS: Record<string, ReactNode> = {
  trending: <TrendingUp className="h-5 w-5" />, search: <Search className="h-5 w-5" />, chart: <LineChart className="h-5 w-5" />,
  book: <BookOpen className="h-5 w-5" />, plug: <Plug className="h-5 w-5" />, database: <Database className="h-5 w-5" />,
};
const CATEGORY: Record<string, string> = { trends: "Trends", keywords: "Keyword suggestions", traffic: "Topic interest", search_console: "Search performance", custom: "Custom API" };
const PRICING: Record<string, [string, string]> = { free: ["Free", "green"], free_quota: ["Free with quota", "teal"], paid: ["Paid", "amber"] };
const STATUS: Record<string, [string, string]> = {
  connected: ["Connected", "green"], error: ["Error", "red"], not_tested: ["Not tested", "gray"], disabled: ["Disabled", "gray"],
  not_connected: ["Not connected", "amber"], not_configured: ["Not configured", "gray"], managed: ["Managed", "blue"],
};

const visible = (f: FieldDef, values: Record<string, any>) => !f.show_when || f.show_when.values.includes(String(values[f.show_when.field] ?? ""));

/** Client-side checks before anything is sent; the server validates again. */
export function validate(fields: FieldDef[], values: Record<string, any>, secrets: Record<string, string>, savedSecrets: Record<string, any>): Record<string, string> {
  const errors: Record<string, string> = {};
  for (const f of fields) {
    if (!visible(f, values)) continue;
    const v = values[f.name];
    if (f.type === "secret") {
      if (f.required && !secrets[f.name] && !savedSecrets?.[f.name]?.set) errors[f.name] = "Required.";
      continue;
    }
    const empty = v === undefined || v === null || v === "" || (Array.isArray(v) && v.length === 0);
    if (f.required && empty) errors[f.name] = "Required.";
    else if (!empty && f.type === "url" && !/^https?:\/\//i.test(String(v))) errors[f.name] = "Enter a full address starting with https://";
    else if (!empty && f.type === "number") {
      const n = Number(v);
      if (Number.isNaN(n)) errors[f.name] = "Enter a number.";
      else if ((f.min !== null && n < f.min) || (f.max !== null && n > f.max)) errors[f.name] = `Enter a value between ${f.min} and ${f.max}.`;
    }
  }
  return errors;
}

function KeyValueEditor({ value, onChange, id }: { value: { key: string; value: string }[]; onChange: (v: { key: string; value: string }[]) => void; id: string }) {
  const rows = value ?? [];
  return (
    <div className="space-y-1.5" id={id}>
      {rows.map((r, i) => (
        <div key={i} className="flex gap-1.5">
          <Input aria-label="Name" placeholder="Name" value={r.key} onChange={(e) => onChange(rows.map((x, j) => (j === i ? { ...x, key: e.target.value } : x)))} />
          <Input aria-label="Value" placeholder="Value" value={r.value} onChange={(e) => onChange(rows.map((x, j) => (j === i ? { ...x, value: e.target.value } : x)))} />
          <Button size="sm" variant="ghost" aria-label="Remove row" onClick={() => onChange(rows.filter((_, j) => j !== i))} icon={<X className="h-4 w-4" />} />
        </div>
      ))}
      <Button size="sm" variant="secondary" icon={<Plus className="h-3.5 w-3.5" />} onClick={() => onChange([...rows, { key: "", value: "" }])}>Add</Button>
    </div>
  );
}

function SecretInput({ f, saved, value, removed, onChange, onRemove, error }: {
  f: FieldDef; saved: any; value: string; removed: boolean; onChange: (v: string) => void; onRemove: (v: boolean) => void; error?: string;
}) {
  const isSet = saved?.set && !removed;
  return (
    <Field label={`${f.label}${f.required ? " *" : ""}`} hint={error ? <span className="text-red-600 dark:text-red-400">{error}</span> : f.help}>
      {isSet && !value && <div className="mb-1.5 flex items-center gap-2 text-xs text-slate-600 dark:text-slate-300">
        <Badge tone="green">Saved</Badge><code aria-label="Saved credential (masked)">{saved.masked}</code>
        <button type="button" className="font-medium text-red-600 hover:underline dark:text-red-400" onClick={() => onRemove(true)}>Remove</button>
      </div>}
      {removed && <div className="mb-1.5 flex items-center gap-2 text-xs text-amber-700 dark:text-amber-300">Will be removed when you save.
        <button type="button" className="font-medium text-brand-700 hover:underline dark:text-brand-300" onClick={() => onRemove(false)}>Undo</button></div>}
      <Input type="password" autoComplete="new-password" value={value} onChange={(e) => onChange(e.target.value)} aria-label={f.label}
        placeholder={isSet ? "Enter a new value to replace it" : f.placeholder || "Paste the key or token"} />
    </Field>
  );
}

/** Form generated from the provider's field definitions. */
function SourceForm({ type, source, onDone, onCancel }: { type: ProviderType; source: Source | null; onDone: (s: Source, msg: string, ok: boolean) => void; onCancel: () => void }) {
  const initial = useMemo(() => {
    const v: Record<string, any> = {};
    for (const f of type.fields) if (f.type !== "secret") v[f.name] = source?.config?.[f.name] ?? f.default ?? (f.type === "list" || f.type === "keyvalue" ? [] : "");
    return v;
  }, [type, source]);
  const [values, setValues] = useState<Record<string, any>>(initial);
  // a source that was never set up is enabled by saving its form; one an administrator disabled stays disabled
  const [enabled, setEnabled] = useState<boolean>(source ? !!source.enabled || (source.status === "not_tested" && !source.last_success_at) : true);
  const [secrets, setSecrets] = useState<Record<string, string>>({});
  const [removed, setRemoved] = useState<Record<string, boolean>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  useEffect(() => { setValues(initial); setSecrets({}); setRemoved({}); setErrors({}); }, [initial]);
  const set = (k: string, v: any) => setValues((s) => ({ ...s, [k]: v }));

  const save = useMutation({
    mutationFn: () => {
      const body = { enabled, config: values, secrets: Object.fromEntries(Object.entries(secrets).filter(([, v]) => v)),
        remove_secrets: Object.keys(removed).filter((k) => removed[k]) };
      return source ? api.put(`/datasources/${source.key}/config`, body) : api.post("/datasources/custom", body);
    },
    onSuccess: (r) => {
      setSecrets({}); setRemoved({});
      const t = r.test;
      onDone(r.source, t ? (t.ok ? `Saved. ${t.message}` : `Saved, but the connection test failed: ${t.message}`) : "Saved. The source is disabled, so it was not tested.", !t || t.ok);
    },
    onError: (e) => setErrors(fieldErrors(e)),
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const saved = Object.fromEntries(Object.entries(source?.secrets ?? {}).map(([k, v]) => [k, removed[k] ? { set: false } : v]));
    const errs = validate(type.fields, values, secrets, saved);
    setErrors(errs);
    if (Object.keys(errs).length === 0) save.mutate();
  };

  const err = (n: string) => errors[n] ? <span className="text-red-600 dark:text-red-400">{errors[n]}</span> : undefined;
  return (
    <form onSubmit={submit} className="space-y-3" aria-label={`${source?.name ?? type.name} configuration`} noValidate>
      <Checkbox label="Enabled" checked={enabled} onChange={setEnabled} hint="Enabled sources are synchronized on their refresh interval and used as evidence in recommendations." />
      <div className="grid gap-3 sm:grid-cols-2">
        {type.fields.filter((f) => visible(f, values)).map((f) => {
          const id = `f-${source?.key ?? "new"}-${f.name}`;
          const label = `${f.label}${f.required ? " *" : ""}`;
          const wide = ["url", "list", "keyvalue", "secret"].includes(f.type) || f.name === "method";
          if (f.type === "secret") return <div key={f.name} className="sm:col-span-2"><SecretInput f={f} saved={source?.secrets?.[f.name]} value={secrets[f.name] ?? ""} removed={!!removed[f.name]}
            error={errors[f.name]} onChange={(v) => setSecrets((s) => ({ ...s, [f.name]: v }))} onRemove={(v) => setRemoved((s) => ({ ...s, [f.name]: v }))} /></div>;
          if (f.type === "toggle") return <div key={f.name} className="sm:col-span-2"><Checkbox label={f.label} checked={!!values[f.name]} onChange={(v) => set(f.name, v)} hint={f.help} /></div>;
          return (
            <Field key={f.name} label={label} hint={err(f.name) ?? f.help} className={wide ? "sm:col-span-2" : undefined}>
              {f.type === "select" ? (
                <Select id={id} aria-label={f.label} value={String(values[f.name] ?? "")} onChange={(e) => set(f.name, e.target.value)}>
                  {f.options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
                </Select>
              ) : f.type === "list" ? (
                <Textarea id={id} aria-label={f.label} rows={3} placeholder={f.placeholder} value={(values[f.name] ?? []).join("\n")}
                  onChange={(e) => set(f.name, e.target.value.split(/\n|,/).map((x) => x.trim()).filter(Boolean))} />
              ) : f.type === "keyvalue" ? (
                <KeyValueEditor id={id} value={values[f.name] ?? []} onChange={(v) => set(f.name, v)} />
              ) : (
                <Input id={id} aria-label={f.label} type={f.type === "number" ? "number" : f.type === "url" ? "url" : "text"} placeholder={f.placeholder}
                  value={values[f.name] ?? ""} min={f.min ?? undefined} max={f.max ?? undefined} onChange={(e) => set(f.name, e.target.value)} />
              )}
            </Field>
          );
        })}
      </div>
      {save.error && Object.keys(fieldErrors(save.error)).length === 0 ? <ErrorBox error={save.error} /> : null}
      {Object.keys(errors).length > 0 && <Notice tone="warn">Check the highlighted fields.</Notice>}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" variant="primary" loading={save.isPending}>Save configuration</Button>
        <Button type="button" variant="ghost" onClick={onCancel}>Cancel</Button>
      </div>
    </form>
  );
}

function LatestData({ source }: { source: Source }) {
  const q = useQuery({ queryKey: ["datasource-items", source.key, source.last_success_at], queryFn: () => api.get(`/datasources/${encodeURIComponent(source.key)}/items`, { limit: 25 }) });
  if (q.isLoading) return <Spinner />;
  if (q.error) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  const items: any[] = q.data?.items ?? [];
  if (!items.length) return <EmptyState title="No data yet" description="Use Sync now to fetch data from this source." />;
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[480px] text-sm" aria-label={`Latest data from ${source.name}`}>
        <thead><tr className="text-left text-[11px] uppercase tracking-wide text-slate-500 dark:text-slate-400">
          <th className="py-1 pr-3 font-medium">Term</th><th className="py-1 pr-3 text-right font-medium">Value</th><th className="py-1 pr-3 font-medium">Unit</th>
          <th className="py-1 pr-3 font-medium">Region</th><th className="py-1 font-medium">Observed</th></tr></thead>
        <tbody>{items.map((i) => (
          <tr key={i.id} className="border-t border-slate-100 dark:border-slate-800">
            <td className="py-1 pr-3">{i.url ? <a href={i.url} target="_blank" rel="noreferrer noopener" className="text-brand-700 hover:underline dark:text-brand-300">{i.term}</a> : i.term}</td>
            <td className="py-1 pr-3 text-right tabular-nums">{i.value_label ?? (i.value === null ? "Not available" : fmtInt(i.value))}</td>
            <td className="py-1 pr-3 text-xs text-slate-500 dark:text-slate-400">{i.unit ?? ""}</td>
            <td className="py-1 pr-3 text-xs">{i.geo ?? ""}</td>
            <td className="py-1 text-xs text-slate-500 dark:text-slate-400">{i.observed_at ? fmtDateTime(i.observed_at) : fmtDateTime(i.fetched_at)}</td>
          </tr>))}</tbody>
      </table>
    </div>
  );
}

function SearchConsoleDetails({ source, onTest, testing }: { source: Source; onTest: () => void; testing: boolean }) {
  const qc = useQueryClient();
  const toast = useToast();
  const props = useQuery({ queryKey: ["gsc-properties"], queryFn: () => api.get<any[]>("/gsc/properties"), enabled: !!source.connected, retry: false });
  const setProp = useMutation({ mutationFn: ({ id, p }: { id: number; p: string }) => api.patch(`/sites/${id}`, { gsc_property: p }),
    onSuccess: () => { toast("Property saved"); void qc.invalidateQueries({ queryKey: ["datasources"] }); void qc.invalidateQueries({ queryKey: ["sites"] }); },
    onError: (e) => toast((e as Error).message, "error") });
  const sync = useMutation({ mutationFn: (id: number) => api.post(`/sites/${id}/gsc/sync`, { days: 90 }),
    onSuccess: () => toast("Search Console sync started. It runs in the background."), onError: (e) => toast((e as Error).message, "error") });
  return (
    <div className="space-y-3 text-sm">
      <dl className="grid gap-x-6 gap-y-1 sm:grid-cols-3">
        <div><dt className="text-xs text-slate-500 dark:text-slate-400">OAuth client</dt><dd>{source.client_configured ? "Configured" : "Not configured"}</dd></div>
        <div><dt className="text-xs text-slate-500 dark:text-slate-400">Google sign-in (your account)</dt><dd>{source.connected ? "Connected" : "Not connected"}</dd></div>
        <div><dt className="text-xs text-slate-500 dark:text-slate-400">Permission</dt><dd>{!source.connected ? "Not granted" : props.isLoading ? "Checking…" : props.error ? "Could not read properties" : `${props.data?.length ?? 0} propert${props.data?.length === 1 ? "y" : "ies"} readable`}</dd></div>
      </dl>
      {!source.connected && <Notice tone="info">Connect Google Search Console to see your actual search queries, clicks and impressions. The connection uses the existing Google sign-in on the Search Console page.</Notice>}
      {source.sites?.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[520px] text-sm">
            <thead><tr className="text-left text-[11px] uppercase tracking-wide text-slate-500 dark:text-slate-400">
              <th className="py-1 pr-3 font-medium">Website</th><th className="py-1 pr-3 font-medium">Property</th><th className="py-1 pr-3 font-medium">Stored data</th><th className="py-1 font-medium" /></tr></thead>
            <tbody>{source.sites.map((s: any) => (
              <tr key={s.id} className="border-t border-slate-100 dark:border-slate-800">
                <td className="py-1.5 pr-3">{s.name}</td>
                <td className="py-1.5 pr-3">{source.connected && props.data ? (
                  <Select aria-label={`Search Console property for ${s.name}`} value={s.property ?? ""} onChange={(e) => setProp.mutate({ id: s.id, p: e.target.value })} className="h-8">
                    <option value="">Not selected</option>
                    {props.data.map((p: any) => <option key={p.siteUrl} value={p.siteUrl}>{p.siteUrl}</option>)}
                  </Select>) : (s.property ?? <span className="text-slate-400">Not selected</span>)}</td>
                <td className="py-1.5 pr-3 text-xs">{s.rows ? `${fmtInt(s.rows)} rows${s.from ? ` · ${s.from} to ${s.to}` : ""}` : "None"}</td>
                <td className="py-1.5 text-right"><Button size="sm" variant="secondary" disabled={!source.connected || !s.property} loading={sync.isPending && sync.variables === s.id}
                  onClick={() => sync.mutate(s.id)} icon={<RefreshCw className="h-3.5 w-3.5" />}>Sync</Button></td>
              </tr>))}</tbody>
          </table>
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        <Link to="/search-console" className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800">
          <ExternalLink className="h-3.5 w-3.5" /> {source.connected ? "Manage connection" : "Connect on the Search Console page"}</Link>
        <Button size="sm" variant="secondary" onClick={onTest} loading={testing} disabled={!source.connected} icon={<Wifi className="h-3.5 w-3.5" />}>Test connection</Button>
      </div>
    </div>
  );
}

function ProviderCard({ source, type, canManage, defaultOpen }: { source: Source; type: ProviderType | undefined; canManage: boolean; defaultOpen?: boolean }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [open, setOpen] = useState(!!defaultOpen);
  const [showData, setShowData] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const refresh = () => qc.invalidateQueries({ queryKey: ["datasources"] });
  const update = (s: Source) => qc.setQueryData(["datasources"], (d: any) => (d ? { ...d, sources: d.sources.map((x: Source) => (x.key === s.key ? s : x)) } : d));
  const key = encodeURIComponent(source.key);
  const test = useMutation({ mutationFn: () => api.post(`/datasources/${key}/test`), onSuccess: (r) => { update(r.source); toast(r.test.message, r.test.ok ? "success" : "error"); },
    onError: (e) => toast((e as Error).message, "error") });
  const sync = useMutation({ mutationFn: () => api.post(`/datasources/${key}/sync`), onSuccess: (r) => {
    update(r.source); void qc.invalidateQueries({ queryKey: ["datasource-items", source.key] });
    toast(r.sync.ok ? `Synchronized: ${r.sync.stored} item${r.sync.stored === 1 ? "" : "s"} stored.` : `Sync failed: ${r.sync.error}`, r.sync.ok ? "success" : "error");
  }, onError: (e) => toast((e as Error).message, "error") });
  const toggle = useMutation({ mutationFn: (enabled: boolean) => api.put(`/datasources/${key}/config`, { enabled }),
    onSuccess: (r) => { update(r.source); toast(r.source.enabled ? (r.test ? (r.test.ok ? `Enabled. ${r.test.message}` : `Enabled, but the test failed: ${r.test.message}`) : "Enabled.") : "Disabled.", !r.test || r.test.ok ? "success" : "error"); },
    onError: (e) => { toast((e as Error).message, "error"); setOpen(true); } });
  const remove = useMutation({ mutationFn: () => api.del(`/datasources/${key}`), onSuccess: (r) => { setConfirm(false); void refresh(); toast(r.result === "deleted" ? "Provider deleted." : "Disconnected. Settings, credentials and stored data were cleared."); },
    onError: (e) => toast((e as Error).message, "error") });
  const [st, tone] = STATUS[source.status] ?? [source.status, "gray"];
  const [price, priceTone] = PRICING[source.pricing] ?? [source.pricing, "gray"];
  const hasConfig = !!source.config && Object.keys(source.config).length > 0;

  return (
    <Card>
      <div className="flex flex-wrap items-start gap-3" data-testid={`source-${source.key}`}>
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-brand-50 text-brand-700 dark:bg-brand-500/15 dark:text-brand-200">{ICONS[source.icon] ?? ICONS.database}</span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">{source.name}</h3>
            <Badge tone={priceTone}>{price}</Badge>
            <Badge tone={tone}>{st}</Badge>
            {!source.managed && <Badge tone={source.enabled ? "indigo" : "gray"}>{source.enabled ? "Enabled" : "Disabled"}</Badge>}
          </div>
          <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">{CATEGORY[source.category] ?? source.category} · {source.description}</p>
          {!source.managed && <p className="mt-1 text-xs text-slate-600 dark:text-slate-300">
            Last successful sync: {source.last_success_at ? `${fmtDateTime(source.last_success_at)} (${timeAgo(source.last_success_at)})` : "Never"}
            {source.last_sync?.ok === false && source.last_sync_at ? ` · last attempt ${timeAgo(source.last_sync_at)} failed` : ""}
            {source.next_sync_at ? ` · next ${fmtDateTime(source.next_sync_at)}` : ""}
            {source.items ? ` · ${fmtInt(source.items)} stored items` : ""}
          </p>}
          {source.last_error && <p className="mt-1 text-xs text-red-600 dark:text-red-400" role="status">{source.last_error}</p>}
        </div>
        {canManage && !source.managed && (
          <div className="flex flex-wrap items-center gap-1.5">
            <label className="mr-1 inline-flex cursor-pointer items-center gap-1.5 text-xs font-medium text-slate-600 dark:text-slate-300">
              <input type="checkbox" role="switch" aria-label={`Enable ${source.name}`} checked={!!source.enabled} disabled={toggle.isPending}
                onChange={(e) => toggle.mutate(e.target.checked)} className="h-4 w-4 rounded border-slate-300 text-brand-600" /> On
            </label>
            <Button size="sm" variant="secondary" icon={<Settings2 className="h-3.5 w-3.5" />} aria-expanded={open} onClick={() => setOpen(!open)}>Configure</Button>
            <Button size="sm" variant="secondary" icon={<Wifi className="h-3.5 w-3.5" />} loading={test.isPending} onClick={() => test.mutate()}>Test connection</Button>
            <Button size="sm" variant="secondary" icon={<RefreshCw className="h-3.5 w-3.5" />} loading={sync.isPending} onClick={() => sync.mutate()}>Sync now</Button>
            {(source.custom || hasConfig) && <Button size="sm" variant="ghost" aria-label={source.custom ? `Delete ${source.name}` : `Disconnect ${source.name}`} icon={<Trash2 className="h-3.5 w-3.5" />} onClick={() => setConfirm(true)}>
              {source.custom ? "Delete" : "Disconnect"}</Button>}
          </div>
        )}
      </div>
      {source.warnings?.length > 0 && open && (
        <ul className="mt-3 space-y-1 rounded-lg border border-amber-200 bg-amber-50 p-2.5 text-xs text-amber-900 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-100">
          {source.warnings.map((w: string, i: number) => <li key={i} className="flex gap-1.5"><ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" />{w}</li>)}
        </ul>
      )}
      {source.managed ? <div className="mt-3"><SearchConsoleDetails source={source} onTest={() => test.mutate()} testing={test.isPending} /></div> : null}
      {open && canManage && type && !source.managed && (
        <div className="mt-4 border-t border-slate-100 pt-4 dark:border-slate-800">
          <SourceForm type={type} source={source} onCancel={() => setOpen(false)} onDone={(s, msg, ok) => { update(s); toast(msg, ok ? "success" : "error"); }} />
        </div>
      )}
      {!source.managed && (
        <div className="mt-3">
          <button type="button" className="text-xs font-medium text-brand-700 hover:underline dark:text-brand-300" aria-expanded={showData} onClick={() => setShowData(!showData)}>
            {showData ? "Hide latest data" : "Show latest data"}</button>
          {showData && <div className="mt-2"><LatestData source={source} /></div>}
        </div>
      )}
      <ConfirmDialog open={confirm} danger loading={remove.isPending} title={source.custom ? `Delete ${source.name}?` : `Disconnect ${source.name}?`}
        message={source.custom ? "The provider, its credentials and its stored data will be deleted." : "Its settings and credentials are reset and its stored data is deleted. You can configure it again later."}
        confirmLabel={source.custom ? "Delete" : "Disconnect"} onConfirm={() => remove.mutate()} onCancel={() => setConfirm(false)} />
    </Card>
  );
}

export default function DataSources() {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["datasources"], queryFn: () => api.get("/datasources") });
  const [adding, setAdding] = useState(false);
  const types: Record<string, ProviderType> = Object.fromEntries(((q.data?.provider_types ?? []) as ProviderType[]).map((t) => [t.type, t]));
  const sources: Source[] = q.data?.sources ?? [];
  const multiple = Object.values(types).filter((t) => t.multiple);
  return (
    <>
      <PageHeader title="Search & Trends Data Sources" icon={<Database />} breadcrumbs={[{ label: "Settings", to: "/settings" }, { label: "Integrations" }, { label: "Search & Trends Data Sources" }]}
        description="Configure where trend, suggestion and interest data comes from. Credentials are encrypted on the server and never shown again." />
      {q.isLoading ? <Spinner /> : q.error ? <ErrorBox error={q.error} onRetry={() => q.refetch()} /> : (
        <div className="space-y-3">
          {!q.data.can_manage && <Notice tone="info">Only administrators can change data sources. You can see which sources are connected.</Notice>}
          <div className="grid grid-cols-3 gap-2 sm:gap-3">
            <Card><div className="text-xs text-slate-500 dark:text-slate-400">Enabled sources</div><div className="mt-1 text-2xl font-semibold tabular-nums">{sources.filter((s) => s.enabled && !s.managed).length}</div></Card>
            <Card><div className="text-xs text-slate-500 dark:text-slate-400">Connected</div><div className="mt-1 text-2xl font-semibold tabular-nums">{sources.filter((s) => s.status === "connected").length}</div></Card>
            <Card><div className="text-xs text-slate-500 dark:text-slate-400">With errors</div><div className={`mt-1 text-2xl font-semibold tabular-nums ${sources.some((s) => s.status === "error") ? "text-red-600 dark:text-red-400" : ""}`}>{sources.filter((s) => s.status === "error").length}</div></Card>
          </div>
          {sources.map((s) => <ProviderCard key={s.key} source={s} type={types[s.provider]} canManage={!!q.data.can_manage} defaultOpen={s.key === "google_trends" && !s.last_success_at && !!q.data.can_manage} />)}
          {q.data.can_manage && multiple.map((t) => (
            <Card key={t.type} title="Add a custom API provider" description="Connect any JSON API. Requests go only to public https addresses, never follow redirects, and responses are read as data only.">
              {adding ? <SourceForm type={t} source={null} onCancel={() => setAdding(false)} onDone={(s, msg, ok) => { setAdding(false); void qc.invalidateQueries({ queryKey: ["datasources"] }); toast(`${s.name}: ${msg}`, ok ? "success" : "error"); }} />
                : <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setAdding(true)}>Add provider</Button>}
            </Card>
          ))}
        </div>
      )}
    </>
  );
}
