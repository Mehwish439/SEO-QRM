import { useQuery } from "@tanstack/react-query";
import { Database } from "lucide-react";
import { Badge, Card, ErrorBox, NeedsCrawl, Spinner } from "../../components/ui";
import { api } from "../../lib/api";
import { useSite } from "../../lib/context";
import { BlHeader, CategoryBadge, day, num, SourceBadge } from "./shared";

const CONN_TONE: Record<string, string> = { connected: "green", configured: "green", available: "green", not_connected: "gray", not_configured: "amber", revoked: "red" };
const CONN_LABEL: Record<string, string> = { connected: "Connected", configured: "Configured", available: "Available", not_connected: "Not connected",
  not_configured: "Not configured", revoked: "Access revoked" };

export default function BacklinkSources() {
  const { site } = useSite();
  const sid = site?.id;
  const q = useQuery<any>({ queryKey: ["bl-sources", sid], enabled: !!sid, queryFn: () => api.get(`/sites/${sid}/backlink-intel/sources`) });
  if (!site) return <NeedsCrawl hasSite={false} />;
  return (
    <div>
      <BlHeader icon={<Database />} title="Backlink Data Sources" description="What each source provides, its state and its limits" />
      {q.isLoading && <Card><Spinner /></Card>}
      {q.error && <ErrorBox error={q.error} onRetry={() => q.refetch()} />}
      {q.data && (
        <div className="space-y-3">
          <div className="grid gap-3 md:grid-cols-2" data-testid="sources">
            {q.data.sources.map((s: any) => (
              <Card key={s.id} title={s.label} description={s.purpose} actions={<Badge tone={CONN_TONE[s.connection] ?? "gray"}>{CONN_LABEL[s.connection] ?? s.connection}</Badge>}>
                <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
                  <dt className="text-fg-muted">Records labelled</dt><dd><SourceBadge label={s.record_label} /></dd>
                  <dt className="text-fg-muted">Data available</dt><dd>{s.available ? "Yes" : "No"}</dd>
                  <dt className="text-fg-muted">Last successful</dt><dd>{day(s.last_success)}</dd>
                  <dt className="text-fg-muted">Records</dt><dd className="tabular-nums">{s.records === null ? "Not applicable" : num(s.records)}</dd>
                  {s.provider && <><dt className="text-fg-muted">Provider</dt><dd className="break-words">{s.provider} · {s.model ?? "default model"}</dd></>}
                  {s.working_engines?.length > 0 && <><dt className="text-fg-muted">Working engines</dt><dd className="break-words">{s.working_engines.join(", ")}</dd></>}
                  {s.blocked_engines?.length > 0 && <><dt className="text-fg-muted">Blocked engines</dt><dd className="break-words">{s.blocked_engines.join(", ")}</dd></>}
                  <dt className="text-fg-muted">Next action</dt><dd className="break-words">{s.next_action}</dd>
                </dl>
                {s.errors.length > 0 && <div className="mt-2 space-y-1">{s.errors.map((e: string) => <p key={e} className="break-words text-xs text-red-700 dark:text-red-300">{e}</p>)}</div>}
                <p className="mt-2 break-words text-[11px] leading-snug text-fg-subtle">{s.limitations}</p>
              </Card>
            ))}
          </div>
          <Card title="Data categories" description="Kept apart everywhere and never added together">
            <div className="flex flex-wrap gap-1.5">{Object.entries(q.data.categories as Record<string, string>).map(([id, l]) => <CategoryBadge key={id} id={id} label={l} />)}</div>
          </Card>
        </div>
      )}
    </div>
  );
}
