import { Sparkles as SparklesIcon } from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Badge, Button, Card, Checkbox, DataTable, ErrorBox, Field, Input, Notice, PageHeader, Pagination, Select, Spinner } from "../components/ui";
import { fmtDateTime } from "../lib/format";
import { api, errorMessage } from "../lib/api";

export interface RateLimit { category?: string | null; retry_after_seconds?: number | null; reset_at?: string | null; quota_exhausted?: boolean; reset_known?: boolean }
export interface Limits { headers: Record<string, string>; requests_window: string; tokens_window: string }
export interface Health {
  status: string; model: string | null; connection: { ok: boolean | null; tested_at: string | null }; generation: { ok: boolean | null; checked_at: string | null };
  last_ok_at: string | null; last_error: string | null; error_kind: string | null; rate_limit: RateLimit | null; limits: Limits | null;
  blocked: { reason: string; until: string | null; message: string } | null;
}
interface Provider {
  id: string; label: string; user_configurable: boolean; configured: boolean; has_key: boolean; model: string | null;
  default_model: string; suggested_models: string[]; docs_url: string; note: string; is_default: boolean; updated_at?: string | null;
  model_in_use?: string | null; health?: Health | null;
}
interface Route { provider: string; model?: string | null }
interface Listing { providers: Provider[]; routes: { default: Route | null; tasks: Record<string, Route> }; tasks: Record<string, string>; notice: string }
interface Generation { ok: boolean; model?: string | null; message: string; error_type?: string; status_code?: number | null; rate_limit?: RateLimit | null; limits?: Limits | null }
interface TestResult { ok: boolean; message: string; models: string[]; error_type?: string; model?: string | null; generation?: Generation; health?: Health | null }
type Tone = "green" | "amber" | "red" | "gray";

/** One status line per provider. A working connection (listing models) is not the same as working generation (quota, model access). */
export function providerStatus(p: Provider, test: TestResult | null | undefined): { label: string; tone: Tone } {
  if (!p.configured) return { label: "Not configured", tone: "gray" };
  if (test && !test.ok) return { label: "Connection failed", tone: "red" };
  const h = test?.health ?? p.health ?? null;
  const gen = test?.generation;
  if (gen?.status_code === 429 || gen?.error_type === "AIRateLimitError" || h?.status === "rate_limited" || h?.blocked) return { label: "Rate limited", tone: "red" };
  if (gen?.error_type === "AIAuthError" || h?.status === "auth_failed") return { label: "Key rejected", tone: "red" };
  if (h?.status === "unavailable") return { label: "Provider unavailable", tone: "amber" };
  if (gen && !gen.ok) return { label: "Connected · generation failed", tone: "amber" };
  if (gen?.ok || h?.generation?.ok) return { label: "Connected · generation working", tone: "green" };
  if (test?.ok || h?.connection?.ok) return { label: "Connected · generation not checked", tone: "green" };
  return { label: "Configured · not tested", tone: "amber" };
}

/** "resets 22 Dec 2026, 14:05" / "reset time not reported": never invents a reset time. */
export function rateLimitText(r: RateLimit): string {
  const what = r.category ? `${r.category} limit` : "rate limit (category not reported)";
  const state = r.quota_exhausted ? "quota exhausted" : "limited";
  const reset = r.reset_at ? `resets ${fmtDateTime(r.reset_at)}` : r.retry_after_seconds ? `retry in ${Math.ceil(r.retry_after_seconds)} s` : "reset time not reported";
  return `${what} ${state} · ${reset}`;
}

function header(h: Record<string, string>, ...names: string[]): string | undefined {
  for (const n of names) if (h[n] !== undefined) return h[n];
  return undefined;
}

/** Remaining / limit from the provider's own rate-limit headers (OpenAI-style x-ratelimit-* or anthropic-ratelimit-*). */
export function limitsText(l: Limits): string[] {
  const h = l.headers ?? {};
  const out: string[] = [];
  const rr = header(h, "x-ratelimit-remaining-requests", "anthropic-ratelimit-requests-remaining");
  const rl = header(h, "x-ratelimit-limit-requests", "anthropic-ratelimit-requests-limit");
  const tr = header(h, "x-ratelimit-remaining-tokens", "anthropic-ratelimit-tokens-remaining");
  const tl = header(h, "x-ratelimit-limit-tokens", "anthropic-ratelimit-tokens-limit");
  const rReset = header(h, "x-ratelimit-reset-requests", "anthropic-ratelimit-requests-reset");
  const tReset = header(h, "x-ratelimit-reset-tokens", "anthropic-ratelimit-tokens-reset");
  if (rr !== undefined || rl !== undefined) out.push(`Requests: ${rr ?? "?"} of ${rl ?? "?"} left (${l.requests_window})${rReset ? ` · resets ${rReset}` : ""}`);
  if (tr !== undefined || tl !== undefined) out.push(`Tokens: ${tr ?? "?"} of ${tl ?? "?"} left (${l.tokens_window})${tReset ? ` · resets ${tReset}` : ""}`);
  return out;
}

function ProviderCard({ p }: { p: Provider }) {
  const qc = useQueryClient();
  const [key, setKey] = useState("");
  const [model, setModel] = useState(p.model ?? "");
  const [result, setResult] = useState<TestResult | null>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: ["ai-providers"] });
  // Results from an earlier key must never describe a new one: drop them and the cached model list.
  const forgetResults = () => { setResult(null); qc.removeQueries({ queryKey: ["ai-models", p.id] }); };
  const test = useMutation({
    mutationFn: (v: { generate: boolean; saved?: boolean }) =>
      api.post<TestResult>(`/ai/providers/${p.id}/test`, { api_key: v.saved ? undefined : key || undefined, model: model || undefined, generate: v.generate }),
    onMutate: () => setResult(null),
    onSuccess: (r) => { setResult(r); if (r.ok && r.models.length) qc.setQueryData(["ai-models", p.id, true], r); refresh(); },
  });
  const save = useMutation({
    mutationFn: () => api.put(`/ai/providers/${p.id}`, { api_key: key || undefined, model }),
    onMutate: forgetResults,
    // Test the credential that was just stored (connection and a one-word generation), so the status shown is about this key.
    onSuccess: () => { setKey(""); refresh(); test.mutate({ generate: true, saved: true }); },
  });
  const remove = useMutation({ mutationFn: () => api.del(`/ai/providers/${p.id}`), onSuccess: () => { forgetResults(); setModel(""); refresh(); } });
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
  const h = result?.health ?? p.health ?? null;
  const gen = result?.generation;
  const modelInUse = result?.model ?? p.model_in_use ?? p.model ?? (p.configured ? p.default_model : null);
  const testedAt = h?.connection?.tested_at ?? null;
  const genText = gen ? (gen.ok ? `Working (${gen.model ?? modelInUse})` : `Failed: ${gen.message}`)
    : h?.generation?.ok === true ? `Working${h.generation.checked_at ? ` · ${fmtDateTime(h.generation.checked_at)}` : ""}`
    : h?.generation?.ok === false ? `Failed${h.last_error ? `: ${h.last_error}` : ""}` : "Not checked";
  const rate = gen?.rate_limit ?? h?.rate_limit ?? null;
  const limits = gen?.limits ?? h?.limits ?? null;
  const limitLines = limits ? limitsText(limits) : [];

  return (
    <Card title={p.label} description={p.note}
      actions={<Badge tone={status.tone}>{status.label}</Badge>}>
      <dl className="mb-3 grid grid-cols-[auto,1fr] gap-x-3 gap-y-1 text-xs text-fg-muted" data-testid={`provider-summary-${p.id}`}>
        <dt className="font-medium">Key</dt><dd>{keyState}</dd>
        <dt className="font-medium">Model</dt><dd>{p.model || (p.configured ? `${p.default_model || "Not set"} (default)` : "Not set")}</dd>
        {p.configured && <><dt className="font-medium">Model in use</dt><dd data-testid={`model-in-use-${p.id}`}>{modelInUse || "Not available"}</dd></>}
        {p.configured && p.user_configurable && <>
          <dt className="font-medium">Last test</dt><dd>{testedAt ? fmtDateTime(testedAt) : "Not tested since the backend started"}</dd>
          <dt className="font-medium">Generation</dt><dd data-testid={`generation-${p.id}`}>{genText}</dd>
        </>}
        {rate && <><dt className="font-medium">Rate limit</dt><dd className="text-red-700 dark:text-red-300" data-testid={`rate-limit-${p.id}`}>{rateLimitText(rate)}</dd></>}
        {limitLines.length > 0 && <><dt className="font-medium">Limits</dt><dd>{limitLines.map((l) => <div key={l}>{l}</div>)}</dd></>}
        {p.is_default && <><dt className="font-medium">Routing</dt><dd>Default provider for AI tasks</dd></>}
      </dl>
      {!p.user_configurable ? (
        <p className="text-sm text-fg-muted">Endpoint and credentials for this provider are managed by an administrator under Settings → AI provider.</p>
      ) : (
        <div className="space-y-3">
          <Field label="API key" hint={p.has_key ? "A key is stored (encrypted). Leave empty to keep it, or paste a new one to replace it." : "Stored encrypted and never shown again."}>
            <Input type="password" autoComplete="off" value={key} onChange={(e) => { setKey(e.target.value); setResult(null); }} placeholder={p.has_key ? "••••••••••••" : "Paste your API key"} />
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
            <Button loading={test.isPending && !test.variables?.generate} disabled={(!p.has_key && !key) || test.isPending} onClick={() => test.mutate({ generate: false })}>Test connection</Button>
            <Button loading={test.isPending && !!test.variables?.generate} disabled={(!p.has_key && !key) || test.isPending} title="Sends one tiny request (a few tokens) to check that the model really answers"
              onClick={() => test.mutate({ generate: true })}>Test generation</Button>
            {p.has_key && <Button variant="danger" loading={remove.isPending} onClick={() => { if (confirm(`Remove the stored ${p.label} key?`)) remove.mutate(); }}>Remove key</Button>}
            <a className="ml-auto self-center text-xs text-brand-700 hover:underline dark:text-brand-300" href={p.docs_url} target="_blank" rel="noreferrer noopener">Get a key</a>
          </div>
          {test.isPending && <p className="text-xs text-fg-muted">Testing the {save.isSuccess ? "newly saved " : ""}credential…</p>}
          {result && <Notice tone={result.ok ? "success" : "warn"}>{result.message}</Notice>}
          {gen && <Notice tone={gen.ok ? "success" : "warn"}>{gen.ok ? `Generation works: ${gen.model ?? modelInUse} answered.` : `Connection works, but generation failed: ${gen.message}`}</Notice>}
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
type ReviewRow = { task: string; label: string | { label?: string }; primary: { provider: string; model: string | null } | null; fallbacks: { provider: string; model: string | null }[];
  state: "ok" | "misconfigured" | "no_fallback" | "error"; note: string | null };
type FallbackListing = { fallbacks: Record<string, Fallback>; note: string; default_task?: string; review?: ReviewRow[] };

/** Optional per-task fallback: off unless enabled; used only when the routed provider fails at call time. */
function Fallbacks({ data }: { data: Listing }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["ai-fallbacks"], queryFn: () => api.get<FallbackListing>("/ai/fallbacks") });
  const save = useMutation({ mutationFn: ({ task, body }: { task: string; body: object }) => api.put(`/ai/fallbacks/${encodeURIComponent(task)}`, body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["ai-fallbacks"] }) });
  const usable = data.providers.filter((p) => p.configured);
  if (usable.length < 2) return null;
  const fb: Record<string, Fallback> = q.data?.fallbacks && typeof q.data.fallbacks === "object" ? q.data.fallbacks : {};
  const all = q.data?.default_task ?? "*";
  // a label is text; tolerate a task definition object ({label, needs, instruction}) so the page can never crash on it
  const review = (Array.isArray(q.data?.review) ? q.data!.review : []).map((r) => ({ ...r, label: typeof r.label === "string" ? r.label : r.label?.label ?? r.task,
    fallbacks: Array.isArray(r.fallbacks) ? r.fallbacks : [] }));
  const nameOf = (id?: string | null) => data.providers.find((p) => p.id === id)?.label ?? id ?? "—";
  const problems = review.filter((r) => r.state !== "ok");
  return (
    <Card title="Fallback provider per task (optional)" description={q.data?.note}>
      {q.isLoading ? <Spinner /> : (<>
        <div className="mb-4 flex items-end gap-2 rounded border border-line p-3">
          <Field label="All tasks (tried after a task's own fallback)" className="flex-1">
            <Select aria-label="Fallback for all tasks" value={fb[all]?.provider ?? ""}
              onChange={(e) => save.mutate({ task: all, body: e.target.value ? { provider: e.target.value, enabled: true } : { provider: null } })}>
              <option value="">No fallback</option>{usable.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
            </Select>
          </Field>
          {fb[all] && <Checkbox label="On" checked={fb[all].enabled} onChange={(v) => save.mutate({ task: all, body: { provider: fb[all].provider, model: fb[all].model, enabled: v } })} />}
        </div>
        {review.length > 0 && (
          <div className="mb-4" data-testid="fallback-review">
            <p className="mb-1 text-xs font-medium">What really happens when a task's provider fails</p>
            {problems.length > 0 && <Notice tone="warn">{problems.length} of {review.length} tasks have no usable fallback: if their provider is rate limited or rejects the key, they fail with a clear error (nothing is invented).</Notice>}
            <ul className="mt-2 grid gap-x-4 gap-y-0.5 text-xs sm:grid-cols-2">
              {review.map((r) => (
                <li key={r.task} title={r.note ?? undefined}>
                  <span className="font-medium">{r.label}</span>: {r.primary ? `${nameOf(r.primary.provider)}${r.primary.model ? ` (${r.primary.model})` : ""}` : "not routed"}
                  {r.fallbacks.length ? ` → ${r.fallbacks.map((f) => nameOf(f.provider)).join(" → ")}` : <Badge tone={r.state === "error" ? "red" : "amber"}>{r.state === "misconfigured" ? "fallback skipped" : r.state === "error" ? "error" : "no fallback"}</Badge>}
                  {r.state !== "ok" && r.note && <div className="text-[11px] text-fg-muted">{r.note}</div>}
                </li>))}
            </ul>
          </div>)}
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
        </div></>)}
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
          <DataTable dense rows={Array.isArray(q.data?.items) ? q.data!.items : []} rowKey={(r) => r.run_uid} empty={<p className="p-3 text-xs text-fg-muted">No AI calls yet.</p>} columns={[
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
      <div className="grid items-start gap-3 lg:grid-cols-2 2xl:grid-cols-3">{data.providers.map((p) => <ProviderCard key={p.id} p={p} />)}</div>
      <Routing key={JSON.stringify(data.routes)} data={data} />
      <Fallbacks data={data} />
      <Runs />
    </div>
  );
}