import { Sparkles as SparklesIcon } from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Badge, Button, Card, Checkbox, DataTable, ErrorBox, Field, Input, Notice, PageHeader, Pagination, Select, Spinner } from "../components/ui";
import { fmtDateTime } from "../lib/format";
import { api, errorMessage } from "../lib/api";

interface Provider {
  id: string; label: string; user_configurable: boolean; configured: boolean; has_key: boolean; model: string | null;
  default_model: string; suggested_models: string[]; docs_url: string; note: string; is_default: boolean; updated_at?: string | null;
}
interface Route { provider: string; model?: string | null }
interface Listing { providers: Provider[]; routes: { default: Route | null; tasks: Record<string, Route> }; tasks: Record<string, string>; notice: string }
interface TestResult { ok: boolean; message: string; models: string[]; error_type?: string }

/** One status line per provider, identical for every provider: connection state, key state and model in use. */
export function providerStatus(p: Provider, test: TestResult | null | undefined): { label: string; tone: "green" | "amber" | "red" | "gray" } {
  if (!p.configured) return { label: "Not configured", tone: "gray" };
  if (!test) return { label: "Configured · not tested", tone: "amber" };
  return test.ok ? { label: "Connected", tone: "green" } : { label: "Connection failed", tone: "red" };
}

function ProviderCard({ p }: { p: Provider }) {
  const qc = useQueryClient();
  const [key, setKey] = useState("");
  const [model, setModel] = useState(p.model ?? "");
  const [result, setResult] = useState<TestResult | null>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: ["ai-providers"] });
  const save = useMutation({
    mutationFn: () => api.put(`/ai/providers/${p.id}`, { api_key: key || undefined, model }),
    onSuccess: () => { setKey(""); refresh(); },
  });
  const test = useMutation({
    mutationFn: () => api.post<TestResult>(`/ai/providers/${p.id}/test`, { api_key: key || undefined, model: model || undefined }),
    onSuccess: (r) => { setResult(r); if (r.ok && r.models.length) qc.setQueryData(["ai-models", p.id, p.has_key], r); },
  });
  const remove = useMutation({ mutationFn: () => api.del(`/ai/providers/${p.id}`), onSuccess: () => { setResult(null); setModel(""); refresh(); } });
  // Load the provider's real model list automatically once a key is stored (listing models consumes no tokens).
  const auto = useQuery({
    queryKey: ["ai-models", p.id, p.has_key], enabled: p.user_configurable && p.has_key, staleTime: 5 * 60_000, retry: false,
    queryFn: () => api.post<TestResult>(`/ai/providers/${p.id}/test`, {}),
  });
  const live = (result?.ok ? result.models : null) ?? (auto.data?.ok ? auto.data.models : null) ?? [];
  const models = live.length ? live : p.suggested_models;
  const missing = !!model && live.length > 0 && !live.includes(model);
  const status = providerStatus(p, result ?? (p.has_key ? auto.data : null));
  const keyState = !p.user_configurable ? "Administrator setting (Settings → AI provider)" : p.has_key ? "Stored, encrypted (never shown)" : "No key saved";

  return (
    <Card title={p.label} description={p.note}
      actions={<Badge tone={status.tone}>{status.label}</Badge>}>
      <dl className="mb-3 grid grid-cols-[auto,1fr] gap-x-3 gap-y-1 text-xs text-slate-600 dark:text-slate-300" data-testid={`provider-summary-${p.id}`}>
        <dt className="font-medium">Key</dt><dd>{keyState}</dd>
        <dt className="font-medium">Model</dt><dd>{p.model || (p.configured ? `${p.default_model || "Not set"} (default)` : "Not set")}</dd>
        {p.is_default && <><dt className="font-medium">Routing</dt><dd>Default provider for AI tasks</dd></>}
      </dl>
      {!p.user_configurable ? (
        <p className="text-sm text-slate-600 dark:text-slate-300">Endpoint and credentials for this provider are managed by an administrator under Settings → AI provider.</p>
      ) : (
        <div className="space-y-3">
          <Field label="API key" hint={p.has_key ? "A key is stored (encrypted). Leave empty to keep it, or paste a new one to replace it." : "Stored encrypted and never shown again."}>
            <Input type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)} placeholder={p.has_key ? "••••••••••••" : "Paste your API key"} />
          </Field>
          <Field label="Model" hint={live.length ? `${live.length} models available for your key.` : auto.isLoading ? "Loading your models…" : "Press “Test connection” to load the models your key can use."}>
            {live.length ? (
              <Select value={model} onChange={(e) => setModel(e.target.value)}>
                <option value="">Default ({p.default_model})</option>
                {missing && <option value={model}>{model} (not available for your key)</option>}
                {models.map((m) => <option key={m} value={m}>{m}</option>)}
              </Select>
            ) : (
              <>
                <Input list={`models-${p.id}`} value={model} onChange={(e) => setModel(e.target.value)} placeholder={p.default_model} />
                <datalist id={`models-${p.id}`}>{models.map((m) => <option key={m} value={m} />)}</datalist>
              </>
            )}
          </Field>
          <div className="flex flex-wrap gap-2">
            <Button variant="primary" loading={save.isPending} disabled={!p.has_key && !key} onClick={() => save.mutate()}>{p.has_key ? "Update" : "Save"}</Button>
            <Button loading={test.isPending} disabled={!p.has_key && !key} onClick={() => test.mutate()}>Test connection</Button>
            {p.has_key && <Button variant="danger" loading={remove.isPending} onClick={() => { if (confirm(`Remove the stored ${p.label} key?`)) remove.mutate(); }}>Remove key</Button>}
            <a className="ml-auto self-center text-xs text-brand-700 hover:underline dark:text-brand-300" href={p.docs_url} target="_blank" rel="noreferrer noopener">Get a key</a>
          </div>
          {result && <Notice tone={result.ok ? "success" : "warn"}>{result.message}</Notice>}
          {(save.error || test.error || remove.error) && <ErrorBox error={save.error ?? test.error ?? remove.error} />}
        </div>
      )}
    </Card>
  );
}

function Routing({ data }: { data: Listing }) {
  const qc = useQueryClient();
  const usable = data.providers.filter((p) => p.configured);
  const [def, setDef] = useState(data.routes.default?.provider ?? "");
  const [tasks, setTasks] = useState<Record<string, string>>(Object.fromEntries(Object.entries(data.routes.tasks).map(([t, r]) => [t, r.provider])));
  const save = useMutation({
    mutationFn: () => api.put("/ai/routes", {
      default: def ? { provider: def } : null,
      tasks: Object.fromEntries(Object.entries(tasks).filter(([, v]) => v).map(([t, v]) => [t, { provider: v }])),
    }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["ai-providers"] }),
  });
  if (usable.length === 0) return <Notice>Configure at least one provider above to choose which one handles each AI task.</Notice>;
  const options = usable.map((p) => <option key={p.id} value={p.id}>{p.label}</option>);
  return (
    <Card title="Provider per task" description="A default, plus optional per-task overrides">
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Default provider"><Select value={def} onChange={(e) => setDef(e.target.value)}><option value="">Instance default</option>{options}</Select></Field>
        {Object.entries(data.tasks).map(([task, label]) => (
          <Field key={task} label={label}>
            <Select value={tasks[task] ?? ""} onChange={(e) => setTasks({ ...tasks, [task]: e.target.value })}><option value="">Use default</option>{options}</Select>
          </Field>
        ))}
      </div>
      <div className="mt-4"><Button variant="primary" loading={save.isPending} onClick={() => save.mutate()}>Save routing</Button></div>
      {save.isSuccess && <div className="mt-3"><Notice tone="success">Routing saved.</Notice></div>}
      {save.error && <div className="mt-3"><ErrorBox error={save.error} /></div>}
    </Card>
  );
}

type Fallback = { provider: string; model: string | null; enabled: boolean };

/** Optional per-task fallback: off unless enabled; used only when the routed provider fails at call time. */
function Fallbacks({ data }: { data: Listing }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["ai-fallbacks"], queryFn: () => api.get<{ fallbacks: Record<string, Fallback>; note: string }>("/ai/fallbacks") });
  const save = useMutation({ mutationFn: ({ task, body }: { task: string; body: object }) => api.put(`/ai/fallbacks/${task}`, body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["ai-fallbacks"] }) });
  const usable = data.providers.filter((p) => p.configured);
  if (usable.length < 2) return null;
  const fb: Record<string, Fallback> = q.data?.fallbacks && typeof q.data.fallbacks === "object" ? q.data.fallbacks : {};
  return (
    <Card title="Fallback provider per task (optional)" description={q.data?.note}>
      {q.isLoading ? <Spinner /> : (
        <div className="grid gap-3 sm:grid-cols-2">
          {Object.entries(data.tasks).map(([task, label]) => {
            const cur = fb[task];
            return (
              <div key={task} className="flex items-end gap-2">
                <Field label={label} className="flex-1">
                  <Select aria-label={`Fallback for ${label}`} value={cur?.provider ?? ""}
                    onChange={(e) => save.mutate({ task, body: e.target.value ? { provider: e.target.value, enabled: cur?.enabled ?? false } : { provider: null } })}>
                    <option value="">No fallback</option>{usable.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
                  </Select>
                </Field>
                {cur && <Checkbox label="On" checked={cur.enabled} onChange={(v) => save.mutate({ task, body: { provider: cur.provider, model: cur.model, enabled: v } })} />}
              </div>);
          })}
        </div>)}
      {save.error && <div className="mt-3"><ErrorBox error={save.error} /></div>}
    </Card>
  );
}

type Run = { run_uid: string; task: string; provider: string; model: string | null; prompt_version: string; status: string; error: string | null;
  duration_ms: number; fallback_of: string | null; validation: { checks?: Record<string, unknown>; passed?: boolean }; created_at: string };

/** The latest AI calls of this account: provider, model, prompt version, validation. Never shows keys or prompts. */
function Runs() {
  const [page, setPage] = useState(1);
  const q = useQuery({ queryKey: ["ai-runs", page], queryFn: () => api.get<{ total: number; items: Run[] }>("/ai/runs", { page, per_page: 20 }) });
  return (
    <Card title="AI run log" description="Every AI answer with the provider, model and prompt version that produced it, and whether it passed validation" padded={false}>
      {q.isLoading ? <Spinner /> : q.error ? <ErrorBox error={q.error} /> : (
        <>
          <DataTable dense rows={Array.isArray(q.data?.items) ? q.data!.items : []} rowKey={(r) => r.run_uid} empty={<p className="p-3 text-xs text-slate-500">No AI calls yet.</p>} columns={[
            { key: "w", header: "When", render: (r) => <span className="text-xs">{fmtDateTime(r.created_at)}</span> },
            { key: "t", header: "Task", render: (r) => <span className="text-xs">{r.task}</span> },
            { key: "p", header: "Provider / model", render: (r) => <span className="text-xs">{r.provider}{r.model ? `:${r.model}` : ""}{r.fallback_of && <Badge tone="purple">fallback</Badge>}</span> },
            { key: "v", header: "Prompt", render: (r) => <code className="text-[10px]">{r.prompt_version}</code> },
            { key: "s", header: "Result", render: (r) => r.status === "error" ? <Badge tone="red" title={r.error ?? undefined}>Failed</Badge>
              : <Badge tone={r.validation?.passed ? "green" : "amber"} title={JSON.stringify(r.validation?.checks ?? {})}>{r.validation?.passed ? "Valid" : "Failed validation"}</Badge> },
            { key: "d", header: "Time", align: "right", render: (r) => <span className="text-xs tabular-nums">{(r.duration_ms / 1000).toFixed(1)} s</span> },
          ]} />
          <div className="p-2"><Pagination page={page} perPage={20} total={q.data?.total ?? 0} onPage={setPage} /></div>
        </>)}
    </Card>
  );
}

export default function AiProviders() {
  const { data, error, isLoading } = useQuery({ queryKey: ["ai-providers"], queryFn: () => api.get<Listing>("/ai/providers") });
  if (isLoading) return <Spinner />;
  if (error || !data) return <ErrorBox error={error ?? new Error(errorMessage(error))} />;
  return (
    <div className="space-y-3">
      <PageHeader icon={<SparklesIcon />} title="AI Providers" description="Your own API keys, and which provider runs each AI feature" />
      <Notice>{data.notice}</Notice>
      <div className="grid items-start gap-3 lg:grid-cols-2 2xl:grid-cols-3">{data.providers.map((p) => <ProviderCard key={p.id + String(p.has_key)} p={p} />)}</div>
      <Routing key={JSON.stringify(data.routes)} data={data} />
      <Fallbacks data={data} />
      <Runs />
    </div>
  );
}