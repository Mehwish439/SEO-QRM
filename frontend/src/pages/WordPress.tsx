/** AI Optimization > WordPress Automation.
 *  Connect a WordPress site (Application Password only), sync its pages, generate AI recommendations, review and approve them,
 *  publish approved versions with verification, and compare before/after. Every number comes from the backend; nothing is
 *  published without human approval. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Plug, RefreshCw, ShieldCheck, Sparkles, Unplug } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link } from "react-router-dom";
import {
  Badge, Button, Card, ConfirmDialog, DataTable, EmptyState, ErrorBox, Field, Input, Notice, PageHeader, Pagination, ProgressBar, SearchInput,
  Select, Spinner, StatStrip, Tabs, Textarea, Url, useToast,
} from "../components/ui";
import { ChangeHistory, SeoMonitoring } from "../components/monitoring";
import { StatusBadge } from "../components/optimization";
import {
  type Comparison, ComparisonView, Delta, NA, type Operation, OperationDrawer, OpStatus, PublishStatusBadge, PublishStatusLegend, ReviewDrawer, TYPE_LABEL,
  type WpChange,
} from "../components/wordpress";
import { api, fieldErrors } from "../lib/api";
import { useJob, useSite } from "../lib/context";
import { fmtDateTime, fmtInt, timeAgo, titleCase } from "../lib/format";

type Tab = "overview" | "connection" | "pages" | "recommendations" | "publishing" | "history" | "monitoring" | "results";
const CONN_STATUS: Record<string, [string, string]> = {
  connected: ["green", "Connected"], error: ["red", "Connection error"], untested: ["gray", "Not tested"], disconnected: ["gray", "Disconnected"],
};
const na = (v: number | null | undefined) => (v === null || v === undefined ? NA : fmtInt(v));

function JobProgress({ jobId, onDone }: { jobId: number | null; onDone: () => void }) {
  const job = useJob(jobId, onDone);
  if (!jobId || !job || ["completed", "cancelled"].includes(job.status)) return null;
  if (job.status === "failed") return <Notice tone="warn">Background job failed: {job.message || "unknown error"}</Notice>;
  return <ProgressBar value={job.progress} label={job.message ?? "Working…"} />;
}

/* ------------------------------------------------------------------ overview */
function Overview({ siteId, go }: { siteId: number; go: (t: Tab) => void }) {
  const q = useQuery({ queryKey: ["wp-overview", siteId], queryFn: () => api.get<any>(`/sites/${siteId}/wordpress/overview`) });
  const all = useQuery({ queryKey: ["wp-connections"], queryFn: () => api.get<{ items: any[] }>("/wordpress/connections") });
  if (q.isLoading) return <Spinner />;
  if (q.error) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  const o = q.data;
  if (!o.connection) return (
    <EmptyState icon={<Plug className="h-6 w-6" />} title="No WordPress site connected to this project"
      description="Connect with a WordPress Application Password. Nothing is changed on your site until you approve a recommendation and press Publish."
      action={<Button variant="primary" onClick={() => go("connection")}>Connect WordPress</Button>} />);
  return (
    <div className="space-y-4">
      <StatStrip items={[
        { label: "Connected websites", value: fmtInt(o.connected_websites) }, { label: "Synced pages", value: fmtInt(o.synced_pages) },
        { label: "Pages analysed", value: fmtInt(o.pages_analyzed) }, { label: "Recommendations", value: fmtInt(o.recommendations_generated) },
        { label: "Pending approval", value: fmtInt(o.pending_approvals), tone: o.pending_approvals ? "warn" : undefined },
        { label: "Approved", value: fmtInt(o.approved) }, { label: "Rejected", value: fmtInt(o.rejected) },
      ]} />
      <StatStrip items={[
        { label: "Published & verified", value: fmtInt(o.published), tone: o.published ? "good" : undefined },
        { label: "Publishing now", value: fmtInt(o.publishing) },
        { label: "Failed / conflicts", value: fmtInt(o.failed), tone: o.failed ? "bad" : undefined },
        { label: "Rolled back", value: fmtInt(o.rolled_back) },
        { label: "Avg. audit score change", value: o.average_score_change === null ? NA : <Delta value={o.average_score_change} />, tooltip: o.score_note },
      ]} />
      <p className="text-xs text-slate-500">{o.score_note} Based on {fmtInt(o.comparisons)} comparison(s).</p>
      {(all.data?.items.length ?? 0) > 1 && (
        <Card title="All connected WordPress sites" padded={false}>
          <DataTable dense rows={all.data!.items} rowKey={(r) => r.id} columns={[
            { key: "p", header: "Project", render: (r) => r.project }, { key: "u", header: "WordPress", render: (r) => <Url href={r.base_url} /> },
            { key: "s", header: "Status", render: (r) => <Badge tone={CONN_STATUS[r.status]?.[0]}>{CONN_STATUS[r.status]?.[1] ?? r.status}</Badge> },
            { key: "l", header: "Last sync", render: (r) => (r.last_sync_at ? timeAgo(r.last_sync_at) : "Never") },
          ]} />
        </Card>)}
    </div>
  );
}

/* ------------------------------------------------------------------ connection */
function Connection({ siteId }: { siteId: number }) {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["wp-conn", siteId], queryFn: () => api.get<any>(`/sites/${siteId}/wordpress`) });
  const c = q.data?.connection;
  const [form, setForm] = useState<{ base_url: string; username: string; app_password: string } | null>(null);
  const [confirmDisconnect, setConfirmDisconnect] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; message: string } | null>(null);
  const invalidate = () => { qc.invalidateQueries({ queryKey: ["wp-conn", siteId] }); qc.invalidateQueries({ queryKey: ["wp-overview", siteId] }); qc.invalidateQueries({ queryKey: ["wp-connections"] }); };
  const save = useMutation({ mutationFn: (body: object) => api.put<any>(`/sites/${siteId}/wordpress`, body),
    onSuccess: (r) => { setTestResult(r.test); invalidate(); if (r.test?.ok) setForm(null); } });
  const test = useMutation({ mutationFn: () => api.post<any>(`/sites/${siteId}/wordpress/test`), onSuccess: (r) => { setTestResult(r.test); invalidate(); } });
  const disconnect = useMutation({ mutationFn: () => api.del(`/sites/${siteId}/wordpress`), onSuccess: () => { setConfirmDisconnect(false); invalidate(); toast("Disconnected. Synced data and history are kept."); } });
  const errs = save.error ? fieldErrors(save.error) : {};
  const editing = form ?? (!c ? { base_url: "", username: "", app_password: "" } : null);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!editing) return;
    save.mutate({ base_url: editing.base_url.trim(), username: editing.username.trim(), app_password: editing.app_password.trim() || null });
  };
  if (q.isLoading) return <Spinner />;
  if (q.error) return <ErrorBox error={q.error} />;
  return (
    <div className="grid gap-4 lg:grid-cols-3">
      <div className="space-y-4 lg:col-span-2">
        {c && !form && (
          <Card title={c.site_name || "WordPress site"} description={<Url href={c.base_url} />}
            actions={<Badge tone={CONN_STATUS[c.status]?.[0]}>{CONN_STATUS[c.status]?.[1] ?? c.status}</Badge>}>
            <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
              <div><dt className="text-xs text-slate-500">User</dt><dd>{c.username}{c.user?.roles?.length ? ` (${c.user.roles.join(", ")})` : ""}</dd></div>
              <div><dt className="text-xs text-slate-500">Credentials</dt><dd>{c.credential_hint ?? "None saved"}</dd></div>
              <div><dt className="text-xs text-slate-500">SEO plugin</dt><dd>{c.seo_plugin ? titleCase(c.seo_plugin) : "None detected"}</dd></div>
              <div><dt className="text-xs text-slate-500">Companion plugin</dt><dd>{c.companion?.active ? `Active (v${c.companion.version})` : "Not installed"}</dd></div>
              <div><dt className="text-xs text-slate-500">Elementor publishing</dt><dd>{!c.companion?.active ? "Needs the companion plugin 1.1" : c.companion.elementor?.supported ? `Supported (Elementor ${c.companion.elementor.version})` : c.companion.elementor ? "Elementor not active or too old" : "Update the companion plugin to 1.1"}</dd></div>
              <div><dt className="text-xs text-slate-500">SEO fields we can write</dt><dd>{c.seo_writable.length ? c.seo_writable.join(", ") : "None"}</dd></div>
              <div><dt className="text-xs text-slate-500">Can edit</dt><dd>{[c.can_edit_pages && "pages", c.can_edit_posts && "posts"].filter(Boolean).join(", ") || "Nothing"}{c.can_read_drafts ? " · reads drafts" : ""}</dd></div>
              <div><dt className="text-xs text-slate-500">Last tested</dt><dd>{c.last_tested_at ? fmtDateTime(c.last_tested_at) : "Never"}</dd></div>
              <div><dt className="text-xs text-slate-500">Last sync</dt><dd>{c.last_sync_at ? fmtDateTime(c.last_sync_at) : "Never"}</dd></div>
            </dl>
            {c.last_error && <div className="mt-3"><Notice tone="warn">{c.last_error}</Notice></div>}
            {c.advice.length > 0 && <ul className="mt-3 list-disc space-y-1 pl-5 text-xs text-slate-600 dark:text-slate-400">{c.advice.map((a: string) => <li key={a}>{a}</li>)}</ul>}
            <div className="mt-4 flex flex-wrap gap-2">
              <Button icon={<ShieldCheck className="h-4 w-4" />} loading={test.isPending} disabled={c.status === "disconnected"} onClick={() => test.mutate()}>Test connection</Button>
              <Button onClick={() => setForm({ base_url: c.base_url, username: c.username, app_password: "" })}>{c.status === "disconnected" ? "Reconnect" : "Edit / reconnect"}</Button>
              {c.status !== "disconnected" && <Button variant="danger" icon={<Unplug className="h-4 w-4" />} onClick={() => setConfirmDisconnect(true)}>Disconnect</Button>}
            </div>
          </Card>)}
        {editing && (
          <Card title={c ? "Reconnect WordPress" : "Connect WordPress"} description="Uses the WordPress REST API over HTTPS with an Application Password.">
            <form onSubmit={submit} className="space-y-3" aria-label="WordPress connection">
              <Field label="WordPress site address" hint={errs.base_url}><Input aria-label="WordPress site address" placeholder="https://example.com" value={editing.base_url} onChange={(e) => setForm({ ...editing, base_url: e.target.value })} required /></Field>
              <Field label="WordPress username" hint={errs.username}><Input aria-label="WordPress username" autoComplete="off" value={editing.username} onChange={(e) => setForm({ ...editing, username: e.target.value })} required /></Field>
              <Field label="Application Password" hint={c ? "Leave empty to keep the saved Application Password." : "Create it in WordPress: Users → Profile → Application Passwords. 24 characters, spaces allowed."}>
                <Input aria-label="Application Password" type="password" autoComplete="new-password" value={editing.app_password} onChange={(e) => setForm({ ...editing, app_password: e.target.value })} required={!c} />
              </Field>
              <Notice tone="warn">Never enter your main WordPress login password. Only an Application Password is accepted; it is stored encrypted and never shown again.</Notice>
              {save.error && <ErrorBox error={save.error} />}
              <div className="flex gap-2"><Button type="submit" variant="primary" loading={save.isPending}>Save & test</Button>{form && <Button onClick={() => setForm(null)}>Cancel</Button>}</div>
            </form>
          </Card>)}
        {testResult && <Notice tone={testResult.ok ? "success" : "warn"}>{testResult.message}</Notice>}
        {test.error && <ErrorBox error={test.error} />}
      </div>
      <Card title="Companion plugin (optional)" description="Needed to write Yoast or Rank Math SEO titles, descriptions and canonicals.">
        <p className="text-sm text-slate-600 dark:text-slate-400">AIOSEO supports title and description writes through its own REST fields. Yoast and Rank Math do not expose SEO fields for writing, so the small QRM SEO Connector plugin adds a secured endpoint (Editor capability checks, sanitised input).</p>
        <Button className="mt-3" icon={<Download className="h-4 w-4" />} onClick={() => api.download("/wordpress/companion-plugin", undefined, "qrm-seo-connector.zip")}>Download plugin (.zip)</Button>
        <p className="mt-2 text-xs text-slate-500">Install it on a staging site first. Without it, those fields are listed as “not writable” and never reported as synced or published.</p>
      </Card>
      <ConfirmDialog open={confirmDisconnect} danger title="Disconnect WordPress?" confirmLabel="Disconnect" loading={disconnect.isPending}
        message="The saved Application Password is deleted. Synced pages, recommendations, backups and history are kept. You can also revoke the Application Password in WordPress."
        onConfirm={() => disconnect.mutate()} onCancel={() => setConfirmDisconnect(false)} />
    </div>
  );
}

/* ------------------------------------------------------------------ pages */
function Pages({ siteId, onAnalyzed }: { siteId: number; onAnalyzed: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [search, setSearch] = useState("");
  const [type, setType] = useState("");
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<number[]>([]);
  const [note, setNote] = useState("");
  const [syncJob, setSyncJob] = useState<number | null>(null);
  const [analyzeJob, setAnalyzeJob] = useState<number | null>(null);
  const conn = useQuery({ queryKey: ["wp-conn", siteId], queryFn: () => api.get<any>(`/sites/${siteId}/wordpress`) });
  const q = useQuery({ queryKey: ["wp-pages", siteId, search, type, page], queryFn: () => api.get<{ total: number; items: any[] }>(`/sites/${siteId}/wordpress/pages`, { q: search || undefined, wp_type: type || undefined, page, per_page: 25 }) });
  const runs = useQuery({ queryKey: ["wp-syncs", siteId], queryFn: () => api.get<{ items: any[] }>(`/sites/${siteId}/wordpress/sync-runs`) });
  const sync = useMutation({ mutationFn: (mode: string) => api.post<{ job_id: number }>(`/sites/${siteId}/wordpress/sync`, { mode }), onSuccess: (r) => setSyncJob(r.job_id) });
  const analyze = useMutation({ mutationFn: () => api.post<{ job_id: number }>(`/sites/${siteId}/wordpress/analyze`, { page_ids: selected, note }), onSuccess: (r) => setAnalyzeJob(r.job_id) });
  const audit = useMutation({ mutationFn: (id: number) => api.post<any>(`/wordpress/pages/${id}/audit`), onSuccess: () => qc.invalidateQueries({ queryKey: ["wp-pages", siteId] }) });
  const elCheck = useMutation({ mutationFn: (id: number) => api.post<{ page: any }>(`/wordpress/pages/${id}/elementor/check`),
    onSuccess: (r) => { qc.invalidateQueries({ queryKey: ["wp-pages", siteId] }); qc.invalidateQueries({ queryKey: ["wp-recs"] });
      toast(r.page?.elementor?.error ? `Elementor content not readable: ${r.page.elementor.error}` : "Elementor content checked (read only)"); } });
  const last = runs.data?.items[0];
  const connected = conn.data?.connection?.status === "connected";
  const toggle = (id: number) => setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : s.length >= 50 ? s : [...s, id]));
  return (
    <div className="space-y-3">
      {!connected && <Notice tone="warn">Connect and test WordPress before syncing.</Notice>}
      <div className="flex flex-wrap items-center gap-2">
        <Button icon={<RefreshCw className="h-4 w-4" />} disabled={!connected || !!syncJob} loading={sync.isPending} onClick={() => sync.mutate("incremental")}>Sync changes</Button>
        <Button disabled={!connected || !!syncJob} onClick={() => sync.mutate("full")}>Full sync</Button>
        {last && <span className="text-xs text-slate-500">Last sync {timeAgo(last.finished_at ?? last.started_at)}: <Badge tone={last.status === "completed" ? "green" : last.status === "failed" ? "red" : "amber"}>{titleCase(last.status)}</Badge>{" "}
          {fmtInt(last.counts?.created ?? 0)} new · {fmtInt(last.counts?.updated ?? 0)} updated{last.counts?.removed ? ` · ${fmtInt(last.counts.removed)} removed` : ""}</span>}
      </div>
      <JobProgress jobId={syncJob} onDone={() => { setSyncJob(null); qc.invalidateQueries({ queryKey: ["wp-pages", siteId] }); runs.refetch(); qc.invalidateQueries({ queryKey: ["wp-overview", siteId] }); }} />
      {sync.error && <ErrorBox error={sync.error} />}
      {last?.errors?.length > 0 && <Notice tone="warn">Last sync reported {last.errors.length} problem(s): {last.errors.slice(0, 3).map((e: any) => e.message ?? String(e)).join(" · ")}</Notice>}
      {last?.counts?.unsupported_seo_fields && Object.keys(last.counts.unsupported_seo_fields).length > 0 && (
        <Notice>Not readable from this site (shown as “{NA}”): {Object.entries(last.counts.unsupported_seo_fields).map(([f, r]) => `${f}: ${r}`).join(" · ")}</Notice>)}
      <div className="flex flex-wrap items-center gap-2">
        <div className="w-64"><SearchInput value={search} onChange={(v) => { setSearch(v); setPage(1); }} placeholder="Search title or URL…" /></div>
        <Select aria-label="Type" value={type} onChange={(e) => { setType(e.target.value); setPage(1); }} className="w-32"><option value="">All types</option><option value="page">Pages</option><option value="post">Posts</option></Select>
      </div>
      {selected.length > 0 && (
        <Card>
          <div className="flex flex-wrap items-end gap-2">
            <div className="min-w-64 flex-1"><Field label={`Generate AI recommendations for ${selected.length} page(s)`}><Input aria-label="Instructions for the AI" placeholder="Optional instructions, e.g. focus on boiler servicing" value={note} onChange={(e) => setNote(e.target.value)} /></Field></div>
            <Button variant="primary" icon={<Sparkles className="h-4 w-4" />} loading={analyze.isPending} disabled={!!analyzeJob} onClick={() => analyze.mutate()}>Analyse with AI</Button>
            <Button onClick={() => setSelected([])}>Clear</Button>
          </div>
          <p className="mt-1 text-xs text-slate-500">Each page is audited live, then the AI suggests changes using measured data only. Suggestions wait for your approval.</p>
        </Card>)}
      <JobProgress jobId={analyzeJob} onDone={() => { setAnalyzeJob(null); setSelected([]); qc.invalidateQueries({ queryKey: ["wp-pages", siteId] }); qc.invalidateQueries({ queryKey: ["wp-recs"] }); toast("Analysis finished — review the recommendations"); onAnalyzed(); }} />
      {analyze.error && <ErrorBox error={analyze.error} />}{audit.error && <ErrorBox error={audit.error} />}{elCheck.error && <ErrorBox error={elCheck.error} />}
      {q.isLoading ? <Spinner /> : q.error ? <ErrorBox error={q.error} /> : (
        <Card padded={false}>
          <DataTable dense rows={q.data!.items} rowKey={(r) => r.id}
            empty={<EmptyState title="No synced pages" description={connected ? "Run a sync to read pages and posts from WordPress." : "Connect WordPress first."} />}
            columns={[
              { key: "sel", header: "", width: "2rem", render: (r) => <input type="checkbox" aria-label={`Select ${r.title}`} disabled={r.removed} checked={selected.includes(r.id)} onChange={() => toggle(r.id)} /> },
              { key: "t", header: "Page", render: (r) => <div className="max-w-md"><div className="truncate font-medium">{r.title || "(no title)"}</div><Url href={r.link} className="text-xs" /></div> },
              { key: "ty", header: "Type", render: (r) => <div className="text-xs">{titleCase(r.wp_type)}{r.elementor?.is_elementor && (
                <div className="mt-0.5 flex items-center gap-1"><Badge tone="purple" title={r.elementor.error ?? (r.elementor.checked_at ? `Checked ${fmtDateTime(r.elementor.checked_at)}` : undefined)}>Elementor</Badge>
                  <button type="button" className="text-[10px] text-brand-700 underline dark:text-brand-300" disabled={elCheck.isPending}
                    onClick={(e) => { e.stopPropagation(); elCheck.mutate(r.id); }}>{r.elementor.checked ? "re-check" : "check content"}</button></div>)}</div> },
              { key: "s", header: "Status", render: (r) => r.removed ? <Badge tone="gray">Removed</Badge> : <Badge tone={r.status === "publish" ? "green" : "gray"}>{titleCase(r.status)}</Badge> },
              { key: "seo", header: "SEO title / description", render: (r) => <div className="max-w-xs text-xs"><div className="truncate">{r.seo_title ?? <span className="text-slate-400">{NA}</span>}</div><div className="truncate text-slate-500">{r.meta_description ?? NA}</div></div> },
              { key: "w", header: "Words", align: "right", render: (r) => fmtInt(r.word_count) },
              { key: "a", header: "Audit", align: "right", render: (r) => r.audit_score === null ? (r.status === "publish" && !r.removed ? <Button size="sm" loading={audit.isPending && audit.variables === r.id} onClick={() => audit.mutate(r.id)}>Audit</Button> : <span className="text-slate-400">{NA}</span>) : <span title={r.audit_at ? fmtDateTime(r.audit_at) : undefined}>{r.audit_score}/100</span> },
              { key: "r", header: "Recs", align: "right", render: (r) => { const n = Object.values(r.recommendations ?? {}).reduce((a: number, b: any) => a + b, 0) as number; return n ? fmtInt(n) : "–"; } },
              { key: "m", header: "Modified", render: (r) => <span className="text-xs">{r.modified_gmt ? fmtDateTime(r.modified_gmt + "Z") : NA}</span> },
            ]} />
          <div className="p-2"><Pagination page={page} perPage={25} total={q.data!.total} onPage={setPage} /></div>
        </Card>)}
    </div>
  );
}

/* ------------------------------------------------------------------ recommendations */
function Recommendations({ siteId, openOp }: { siteId: number; openOp: (id: number) => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [status, setStatus] = useState("open");
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<number[]>([]);
  const [open, setOpen] = useState<number | null>(null);
  const [bulkReject, setBulkReject] = useState(false);
  const [reason, setReason] = useState("");
  const [bulkResult, setBulkResult] = useState<string | null>(null);
  const [confirmPublish, setConfirmPublish] = useState(false);
  const statusParam = status === "open" ? undefined : status;
  const q = useQuery({ queryKey: ["wp-recs", siteId, status, page], queryFn: () => api.get<{ total: number; items: WpChange[] }>(`/sites/${siteId}/wordpress/recommendations`, { status: statusParam, page, per_page: 50 }) });
  const rows = (q.data?.items ?? []).filter((r) => status !== "open" || ["suggested", "under_review", "approved"].includes(r.status));
  const refresh = () => { qc.invalidateQueries({ queryKey: ["wp-recs"] }); qc.invalidateQueries({ queryKey: ["wp-overview", siteId] }); };
  const bulk = useMutation({ mutationFn: (body: object) => api.post<{ results: { id: number; ok: boolean; error?: string }[] }>(`/sites/${siteId}/changes/bulk-status`, body),
    onSuccess: (r) => { const ok = r.results.filter((x) => x.ok).length; const bad = r.results.filter((x) => !x.ok);
      setBulkResult(`${ok} updated${bad.length ? `; ${bad.length} skipped: ${bad.slice(0, 3).map((b) => `#${b.id} ${b.error}`).join(" · ")}` : ""}`);
      setSelected([]); setBulkReject(false); setReason(""); refresh(); } });
  const publish = useMutation({ mutationFn: (ids: number[]) => api.post<{ job_id: number | null; results: { change_id: number; ok: boolean; error?: string; operation_id?: number }[] }>(`/sites/${siteId}/wordpress/publish`, { change_ids: ids }),
    onSuccess: (r) => { const ok = r.results.filter((x) => x.ok).length; const bad = r.results.filter((x) => !x.ok);
      setBulkResult(`${ok} sent for publishing${bad.length ? `; ${bad.length} not sent: ${bad.slice(0, 3).map((b) => `#${b.change_id} ${b.error}`).join(" · ")}` : ""}`);
      setSelected([]); setConfirmPublish(false); refresh(); qc.invalidateQueries({ queryKey: ["wp-ops"] }); toast("Publishing started — see Publishing history"); } });
  const chosen = rows.filter((r) => selected.includes(r.id));
  const approvable = chosen.filter((r) => r.allowed_transitions.includes("approved") && !r.high_impact);
  const publishable = chosen.filter((r) => r.status === "approved" && r.approval_valid && r.can_publish_automatically);
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <Select aria-label="Status filter" className="w-48" value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); setSelected([]); }}>
          <option value="open">Needs action</option><option value="suggested">Suggested</option><option value="under_review">Under review</option><option value="approved">Approved</option>
          <option value="applied">Published</option><option value="rejected">Rejected</option><option value="reverted">Rolled back</option><option value="all">All</option>
        </Select>
        {selected.length > 0 && <>
          <span className="text-xs text-slate-500">{selected.length} selected</span>
          <Button size="sm" disabled={!approvable.length} loading={bulk.isPending} onClick={() => bulk.mutate({ ids: approvable.map((r) => r.id), to: "approved" })}>Approve ({approvable.length})</Button>
          <Button size="sm" onClick={() => setBulkReject(true)}>Reject…</Button>
          <Button size="sm" disabled={!publishable.length} onClick={() => setConfirmPublish(true)}>Publish several… ({publishable.length})</Button>
        </>}
      </div>
      <PublishStatusLegend />
      <p className="text-xs text-slate-500">Approval applies to one exact version. Open a recommendation to review and publish it on its own (recommended). High-impact changes (canonical) must be approved one at a time from the review panel. Nothing is sent to WordPress until you press Publish.</p>
      {bulkResult && <Notice>{bulkResult}</Notice>}
      {bulk.error && <ErrorBox error={bulk.error} />}{publish.error && <ErrorBox error={publish.error} />}
      {q.isLoading ? <Spinner /> : q.error ? <ErrorBox error={q.error} /> : (
        <Card padded={false}>
          <DataTable dense rows={rows} rowKey={(r) => r.id} onRowClick={(r) => setOpen(r.id)}
            empty={<EmptyState title="No recommendations" description="Select pages on the Pages tab and press “Analyse with AI”." />}
            columns={[
              { key: "sel", header: "", width: "2rem", render: (r) => <input type="checkbox" aria-label={`Select recommendation ${r.id}`} checked={selected.includes(r.id)} onClick={(e) => e.stopPropagation()} onChange={() => setSelected((s) => (s.includes(r.id) ? s.filter((x) => x !== r.id) : [...s, r.id]))} /> },
              { key: "p", header: "Page", render: (r) => <div className="max-w-[14rem]"><div className="truncate text-xs font-medium">{r.page_title ?? r.url}</div></div> },
              { key: "e", header: "Change", render: (r) => <span className="text-xs">{TYPE_LABEL[r.element] ?? r.element_label}{r.high_impact && <Badge tone="red">high impact</Badge>}</span> },
              { key: "c", header: "Current → suggested", render: (r) => <div className="max-w-md text-xs"><div className="truncate text-slate-500 line-through decoration-slate-300">{r.original_value || "(empty)"}</div><div className="truncate">{r.proposed_value}</div></div> },
              { key: "k", header: "Keyword", render: (r) => <span className="text-xs">{r.target_query ?? NA}</span> },
              { key: "cf", header: "Confidence", render: (r) => <span className="text-xs">{r.details?.confidence ? titleCase(r.details.confidence) : NA}</span> },
              { key: "s", header: "Status", render: (r) => <div className="flex items-center gap-1"><StatusBadge status={r.status} /><span className="text-[10px] text-slate-400">v{r.version}</span></div> },
              { key: "pub", header: "Publishing", render: (r) => <PublishStatusBadge c={r} /> },
            ]} />
          <div className="p-2"><Pagination page={page} perPage={50} total={q.data!.total} onPage={setPage} /></div>
        </Card>)}
      {open !== null && <ReviewDrawer id={open} onClose={() => setOpen(null)} onPublished={(op: Operation) => { setOpen(null); openOp(op.id); }} />}
      <ConfirmDialog open={bulkReject} danger title={`Reject ${selected.length} recommendation(s)`} confirmLabel="Reject" loading={bulk.isPending}
        message={<div className="space-y-2"><p>The reason is saved with each recommendation.</p><Textarea aria-label="Bulk rejection reason" rows={3} value={reason} onChange={(e) => setReason(e.target.value)} /></div>}
        onConfirm={() => reason.trim() && bulk.mutate({ ids: selected, to: "rejected", note: reason })} onCancel={() => setBulkReject(false)} />
      <ConfirmDialog open={confirmPublish} danger title={`Publish ${publishable.length} change(s) to the live website?`} confirmLabel={`Publish ${publishable.length} change(s)`} loading={publish.isPending}
        message={<div className="space-y-2"><p>Each change below is written to WordPress, read back to verify it, and can be rolled back. Publishing one change at a time from its review panel is the default; use this only for changes you have each checked.</p>
          <ul className="max-h-64 space-y-1 overflow-auto text-xs">{publishable.map((r) => (
            <li key={r.id} className="rounded bg-slate-50 p-1.5 dark:bg-slate-800/50"><span className="font-medium">#{r.id} {TYPE_LABEL[r.element] ?? r.element_label}</span> · {r.page_title ?? r.url}
              <div className="truncate text-slate-500 line-through">{r.original_value || "(empty)"}</div><div className="truncate">{r.proposed_value}</div></li>))}</ul></div>}
        onConfirm={() => publish.mutate(publishable.map((r) => r.id))} onCancel={() => setConfirmPublish(false)} />
    </div>
  );
}

/* ------------------------------------------------------------------ publishing */
function Publishing({ siteId, openOp }: { siteId: number; openOp: (id: number) => void }) {
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);
  const q = useQuery({ queryKey: ["wp-ops", siteId, status, page], queryFn: () => api.get<{ total: number; items: Operation[] }>(`/sites/${siteId}/wordpress/operations`, { status: status || undefined, page, per_page: 50 }),
    refetchInterval: (query) => (query.state.data?.items.some((o) => ["queued", "running"].includes(o.status)) ? 2000 : false) });
  return (
    <div className="space-y-3">
      <Select aria-label="Operation status" className="w-56" value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }}>
        <option value="">All operations</option><option value="verified">Published & verified</option><option value="failed">Failed</option><option value="conflict">Conflict</option>
        <option value="verification_failed">Not saved by WordPress</option><option value="running">Publishing</option>
      </Select>
      {q.isLoading ? <Spinner /> : q.error ? <ErrorBox error={q.error} /> : (
        <Card padded={false}>
          <DataTable dense rows={q.data!.items} rowKey={(r) => r.id} onRowClick={(r) => openOp(r.id)}
            empty={<EmptyState title="Nothing published yet" description="Approved recommendations appear here once you publish them." />}
            columns={[
              { key: "w", header: "When", render: (r) => <span className="text-xs">{fmtDateTime(r.created_at)}</span> },
              { key: "k", header: "Action", render: (r) => <span className="text-xs">{r.kind === "rollback" ? "Rollback" : "Publish"}{r.element ? ` · ${TYPE_LABEL[r.element] ?? r.element}` : ""}</span> },
              { key: "p", header: "Page", render: (r) => <div className="max-w-xs truncate text-xs">{r.page_title ?? r.url ?? NA}</div> },
              { key: "s", header: "Result", render: (r) => <OpStatus status={r.status} /> },
              { key: "e", header: "Detail", render: (r) => <div className="max-w-xs truncate text-xs text-slate-500">{r.error ?? (r.status === "verified" ? "Read back from WordPress and matched" : "")}</div> },
              { key: "id", header: "Operation ID", render: (r) => <code className="text-[10px]">{r.op_uid.slice(0, 8)}</code> },
            ]} />
          <div className="p-2"><Pagination page={page} perPage={50} total={q.data!.total} onPage={setPage} /></div>
        </Card>)}
    </div>
  );
}

/* ------------------------------------------------------------------ results */
function Results({ siteId, openOp }: { siteId: number; openOp: (id: number) => void }) {
  const q = useQuery({ queryKey: ["wp-comparisons", siteId], queryFn: () => api.get<{ items: Comparison[] }>(`/sites/${siteId}/wordpress/comparisons`) });
  const [expanded, setExpanded] = useState<number | null>(null);
  if (q.isLoading) return <Spinner />;
  if (q.error) return <ErrorBox error={q.error} />;
  const items = q.data!.items;
  if (!items.length) return <EmptyState title="No before/after results yet" description="A comparison is recorded after each verified publish: the page is audited before and after with the same scoring." />;
  return (
    <div className="space-y-3">
      <Notice>Scores come from the same single-page technical audit before and after. A higher audit score does not mean Google rankings improved; open an operation to see Search Console performance separately.</Notice>
      {items.map((c) => (
        <Card key={c.id} title={c.page_title || c.url || NA} description={<span className="text-xs">{c.element ? TYPE_LABEL[c.element] ?? c.element : "Change"} · measured {fmtDateTime(c.updated_at)}</span>}
          actions={<div className="flex items-center gap-2"><span className="text-sm tabular-nums">{c.before_score ?? NA} → {c.after_score ?? NA}</span><Delta value={c.score_delta} />
            <Button size="sm" onClick={() => setExpanded(expanded === c.id ? null : c.id)}>{expanded === c.id ? "Hide" : "Details"}</Button>
            <Button size="sm" onClick={() => openOp(c.operation_id)}>Operation</Button></div>}>
          <div className="text-xs text-slate-500">{c.resolved.length} resolved · {c.introduced.length} new · {c.remaining.length} remaining</div>
          {expanded === c.id && <div className="mt-3"><ComparisonView c={c} /></div>}
        </Card>))}
    </div>
  );
}

/* ------------------------------------------------------------------ page */
export default function WordPressPage() {
  const { site } = useSite();
  const [tab, setTab] = useState<Tab>("overview");
  const [op, setOp] = useState<number | null>(null);
  if (!site) return (
    <div><PageHeader title="WordPress Automation" /><EmptyState title="No project selected" description="Create or select a project first." action={<Link to="/sites"><Button variant="primary">Projects</Button></Link>} /></div>);
  return (
    <div className="space-y-4">
      <PageHeader title="WordPress Automation" icon={<Plug className="h-5 w-5" />}
        description="Sync WordPress pages, review AI recommendations, and publish only what you approve. Every publish is backed up, verified and can be rolled back." />
      <Tabs value={tab} onChange={setTab} tabs={[
        { id: "overview", label: "Overview" }, { id: "connection", label: "Connection" }, { id: "pages", label: "Synced pages" },
        { id: "recommendations", label: "AI recommendations" }, { id: "publishing", label: "Publishing history" }, { id: "history", label: "Change history" }, { id: "monitoring", label: "SEO monitoring" },
        { id: "results", label: "Before / after" },
      ]} />
      {tab === "overview" && <Overview siteId={site.id} go={setTab} />}
      {tab === "connection" && <Connection siteId={site.id} />}
      {tab === "pages" && <Pages siteId={site.id} onAnalyzed={() => setTab("recommendations")} />}
      {tab === "recommendations" && <Recommendations siteId={site.id} openOp={setOp} />}
      {tab === "publishing" && <Publishing siteId={site.id} openOp={setOp} />}
      {tab === "history" && <ChangeHistory siteId={site.id} openOp={setOp} />}
      {tab === "monitoring" && <SeoMonitoring siteId={site.id} openOp={setOp} />}
      {tab === "results" && <Results siteId={site.id} openOp={setOp} />}
      {op !== null && <OperationDrawer id={op} onClose={() => setOp(null)} />}
    </div>
  );
}

