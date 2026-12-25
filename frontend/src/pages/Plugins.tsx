import { Plug as PlugIcon } from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Badge, Button, Card, ErrorBox, Field, Input, Modal, Notice, PageHeader, Spinner } from "../components/ui";
import { api } from "../lib/api";
import { fmtDateTime } from "../lib/format";

interface PField { name: string; label: string; secret: boolean; required: boolean; placeholder: string; has_value: boolean; value: string | null }
interface Plug {
  id: string; name: string; description: string; category: string; plugin_status: string; status: string; docs_url: string; limitations: string;
  can_import: boolean; can_notify: boolean; fields: PField[]; last_tested_at: string | null; last_error: string | null; last_import: any;
}
const TONE: Record<string, string> = { connected: "green", error: "red", untested: "amber", not_connected: "gray", planned: "purple" };

function ConnectModal({ p, onClose }: { p: Plug; onClose: () => void }) {
  const qc = useQueryClient();
  const [vals, setVals] = useState<Record<string, string>>(Object.fromEntries(p.fields.filter((f) => !f.secret).map((f) => [f.name, f.value ?? ""])));
  const save = useMutation({ mutationFn: () => api.put(`/plugins/${p.id}`, { credentials: vals }), onSuccess: () => { qc.invalidateQueries({ queryKey: ["plugins"] }); onClose(); } });
  return (
    <Modal open onClose={onClose} title={`Connect ${p.name}`} footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={save.isPending} onClick={() => save.mutate()}>Save</Button></>}>
      <div className="space-y-3">{p.fields.map((f) => (
        <Field key={f.name} label={f.label + (f.required ? "" : " (optional)")} hint={f.secret && f.has_value ? "Stored encrypted. Leave empty to keep it." : undefined}>
          <Input type={f.secret ? "password" : "text"} autoComplete="off" placeholder={f.secret && f.has_value ? "••••••••" : f.placeholder} value={vals[f.name] ?? ""} onChange={(e) => setVals({ ...vals, [f.name]: e.target.value })} /></Field>))}
        <p className="text-xs text-fg-muted">{p.limitations}</p>{save.error && <ErrorBox error={save.error} />}</div>
    </Modal>
  );
}

function PluginCard({ p }: { p: Plug }) {
  const qc = useQueryClient();
  const [edit, setEdit] = useState(false);
  const done = () => qc.invalidateQueries({ queryKey: ["plugins"] });
  const test = useMutation({ mutationFn: () => api.post(`/plugins/${p.id}/test`), onSuccess: done });
  const imp = useMutation({ mutationFn: () => api.post(`/plugins/${p.id}/import`), onSuccess: done });
  const off = useMutation({ mutationFn: () => api.del(`/plugins/${p.id}`), onSuccess: done });
  const connected = p.status !== "not_connected" && p.status !== "planned";
  return (
    <Card title={p.name} description={p.description} actions={<Badge tone={TONE[p.status]}>{p.status.replace("_", " ")}</Badge>}>
      <p className="mb-2 line-clamp-2 text-xs text-fg-muted" title={p.limitations}>{p.limitations}</p>
      {p.plugin_status === "available" && <div className="flex flex-wrap gap-2">
        <Button variant={connected ? "secondary" : "primary"} onClick={() => setEdit(true)}>{connected ? "Edit" : "Connect"}</Button>
        {connected && <Button loading={test.isPending} onClick={() => test.mutate()}>Test connection</Button>}
        {connected && p.can_import && <Button loading={imp.isPending} onClick={() => imp.mutate()}>Import data</Button>}
        {connected && <Button variant="danger" loading={off.isPending} onClick={() => confirm(`Disconnect ${p.name}?`) && off.mutate()}>Disconnect</Button>}</div>}
      {p.plugin_status === "managed" && <p className="text-sm">Managed in the app: open <b>{p.id === "google_search_console" ? "Search Console" : p.id === "google_analytics_4" ? "Settings → Integrations → Google Analytics 4" : "Page Speed / General Settings"}</b>.</p>}
      {p.last_tested_at && <p className="mt-2 text-xs text-fg-muted">Last tested {fmtDateTime(p.last_tested_at)}</p>}
      {p.last_error && <div className="mt-2"><Notice tone="warn">{p.last_error}</Notice></div>}
      {test.data?.ok && <div className="mt-2"><Notice tone="success">{test.data.message}</Notice></div>}
      {p.last_import?.message && <div className="mt-2"><Notice>{p.last_import.message}</Notice></div>}
      {(test.error || imp.error) && <div className="mt-2"><ErrorBox error={test.error ?? imp.error} /></div>}
      {edit && <ConnectModal p={p} onClose={() => setEdit(false)} />}
    </Card>
  );
}

export default function Plugins() {
  const q = useQuery({ queryKey: ["plugins"], queryFn: () => api.get<{ plugins: Plug[]; notice: string }>("/plugins") });
  if (q.isLoading) return <Spinner />;
  if (q.error) return <ErrorBox error={q.error} />;
  return (
    <>
      <PageHeader icon={<PlugIcon />} title="Platform Connections" description="WordPress, Shopify and other tools connected to this project" />
      <div className="mb-3"><Notice>{q.data!.notice}</Notice></div>
      <div className="grid items-start gap-3 lg:grid-cols-2 2xl:grid-cols-3">{q.data!.plugins.map((p) => <PluginCard key={p.id} p={p} />)}</div>
    </>
  );
}
