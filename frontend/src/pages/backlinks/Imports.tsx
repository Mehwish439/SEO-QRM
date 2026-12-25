import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileUp } from "lucide-react";
import { useState } from "react";
import { Button, Card, type Column, DataTable, Details, Drawer, EmptyState, ErrorBox, FileButton, NeedsCrawl, Notice, Select, Spinner } from "../../components/ui";
import { api } from "../../lib/api";
import { useSite } from "../../lib/context";
import { BlHeader, day, num, SourceBadge } from "./shared";

type Mappings = Record<string, Record<string, string>>;

function send(path: string, file: File, mappings: Mappings) {
  const form = new FormData();
  form.append("file", file);
  if (Object.keys(mappings).length) form.append("mappings", JSON.stringify(mappings));
  return api.post<any>(path, form);
}

function Problems({ rows }: { rows: { row: number; kind: string; reason: string }[] }) {
  if (!rows.length) return null;
  return (
    <ul className="max-h-48 space-y-0.5 overflow-y-auto text-xs" data-testid="import-problems">
      {rows.map((p, i) => <li key={i} className="break-words"><span className="tabular-nums text-fg-subtle">Row {p.row}</span>{" "}
        <span className={p.kind === "duplicate" ? "text-fg-muted" : "text-red-700 dark:text-red-300"}>{p.reason}</span></li>)}
    </ul>
  );
}

export default function BacklinkImports() {
  const { site } = useSite();
  const qc = useQueryClient();
  const sid = site?.id;
  const [file, setFile] = useState<File | null>(null);
  const [mappings, setMappings] = useState<Mappings>({});
  const [detail, setDetail] = useState<number | null>(null);
  const hist = useQuery<any>({ queryKey: ["bl-imports", sid], enabled: !!sid, queryFn: () => api.get(`/sites/${sid}/backlink-intel/imports`) });
  const preview = useMutation({ mutationFn: (a: { f: File; m: Mappings }) => send(`/sites/${sid}/backlink-intel/imports/preview`, a.f, a.m) });
  const commit = useMutation({
    mutationFn: () => send(`/sites/${sid}/backlink-intel/imports`, file as File, mappings),
    onSuccess: () => { setFile(null); preview.reset(); setMappings({}); void qc.invalidateQueries({ queryKey: ["bl-imports", sid] }); void qc.invalidateQueries({ queryKey: ["bl-overview", sid] }); },
  });
  const det = useQuery<any>({ queryKey: ["bl-import", detail], enabled: detail !== null, queryFn: () => api.get(`/backlink-imports/${detail}`) });
  if (!site) return <NeedsCrawl hasSite={false} />;
  const choose = (f: File) => { setFile(f); setMappings({}); commit.reset(); preview.mutate({ f, m: {} }); };
  const remap = (name: string, field: string, header: string, current: Record<string, string>) => {
    const next = { ...mappings, [name]: { ...current, [field]: header } };
    if (!header) delete next[name][field];
    setMappings(next);
    if (file) preview.mutate({ f: file, m: next });
  };
  const p = preview.data;
  const fields = (p?.fields ?? {}) as Record<string, string>;
  const columns: Column<any>[] = [
    { key: "date", header: "Imported", render: (i) => day(i.created_at) },
    { key: "file", header: "File", render: (i) => <span className="block max-w-[14rem] break-all">{i.filename}</span> },
    { key: "src", header: "Source", render: (i) => <SourceBadge label={i.provider_label} /> },
    { key: "fmt", header: "Format", render: (i) => <span className="block max-w-[14rem] whitespace-normal">{i.format_label}</span> },
    { key: "rows", header: "Rows", align: "right", render: (i) => num(i.rows_total) },
    { key: "added", header: "Added", align: "right", render: (i) => (i.summary_only ? "Summary only" : num(i.added)) },
    { key: "dup", header: "Duplicates", align: "right", render: (i) => num(i.duplicates) },
    { key: "inv", header: "Invalid", align: "right", render: (i) => num(i.invalid) },
  ];
  return (
    <div>
      <BlHeader icon={<FileUp />} title="Backlink Imports" description="Preview, validate and import backlink datasets. Every import is kept with its source."
        actions={<FileButton label="Choose file" accept=".csv,.tsv,.txt,.zip" loading={preview.isPending} onFile={choose} />} />
      <div className="space-y-3">
        <Card title="Google Search Console links" description="The Search Console API has no Links report endpoint, so Google's link data is imported from its export">
          <ol className="list-decimal space-y-0.5 pl-5 text-xs text-fg-muted">
            <li>In Search Console, open <b>Links</b>.</li>
            <li>Choose <b>Export external links</b> → <b>Latest links</b> or <b>More sample links</b> (linking pages), or <b>Export</b> for the summary tables (a ZIP works).</li>
            <li>Choose the file here. QRM recognises the export and labels the rows <SourceBadge label="GSC reported" />.</li>
          </ol>
          <p className="mt-2 text-[11px] text-fg-subtle">Search Console shows a sample of the links Google knows, not every link. Other tools' CSV files are labelled “CSV imported”.</p>
        </Card>
        {preview.error && <ErrorBox error={preview.error} />}
        {commit.error && <ErrorBox error={commit.error} />}
        {commit.data && <Notice tone="success">Imported: {num(commit.data.added)} new links, {num(commit.data.duplicates)} duplicates skipped (stored rows were not changed), {num(commit.data.invalid)} invalid rows.</Notice>}
        {p && file && (
          <Card title={`Preview: ${file.name}`} description={p.note} actions={<Button variant="primary" loading={commit.isPending} disabled={!p.totals.valid && !p.files.some((x: any) => x.summary_rows)} onClick={() => commit.mutate()}>Import</Button>}>
            <div className="space-y-4" data-testid="import-preview">
              {p.files.map((x: any) => (
                <div key={x.file} className="space-y-2 rounded-md border border-line p-2.5">
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <span className="break-all font-medium text-fg">{x.file}</span>
                    <SourceBadge label={x.provider_label} />
                    <span className="text-fg-muted">{x.format_label}</span>
                  </div>
                  {x.summary_rows !== undefined ? <p className="text-xs text-fg-muted">{num(x.summary_rows)} summary rows. Kept with the import as report data; not stored as individual backlinks.</p> : (<>
                    <p className="text-xs text-fg-muted" data-testid="preview-counts">{num(x.rows_total)} rows · <b className="text-fg">{num(x.valid_count)} valid</b> · {num(x.duplicates_existing)} already stored · {num(x.duplicates_in_file)} repeated in the file · {num(x.invalid)} invalid</p>
                    <Details summary="Column mapping">
                      <div className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                        {Object.entries(fields).map(([f, label]) => (
                          <label key={f} className="text-xs"><span className="mb-0.5 block text-fg-muted">{label}</span>
                            <Select aria-label={`${x.file}: ${label}`} value={x.mapping[f] ?? ""} onChange={(e) => remap(x.file, f, e.target.value, x.mapping)}>
                              <option value="">Not in this file</option>
                              {x.headers.map((h: string) => <option key={h} value={h}>{h}</option>)}
                            </Select></label>))}
                      </div>
                    </Details>
                    {x.warnings.map((w: string) => <p key={w} className="text-xs text-amber-700 dark:text-amber-300">{w}</p>)}
                    {x.sample.length > 0 && <div className="overflow-x-auto"><table className="w-full min-w-max text-left text-xs">
                      <thead><tr className="text-fg-muted"><th className="px-2 py-1">Source</th><th className="px-2 py-1">Target</th><th className="px-2 py-1">Anchor</th><th className="px-2 py-1">Rel</th><th className="px-2 py-1">Date</th></tr></thead>
                      <tbody>{x.sample.slice(0, 10).map((r: any, i: number) => <tr key={i} className="border-t border-line">
                        <td className="max-w-[16rem] break-all px-2 py-1">{r.source_url}</td><td className="max-w-[12rem] break-all px-2 py-1">{r.target_url ?? "Not in file"}</td>
                        <td className="px-2 py-1">{r.anchor ?? ""}</td><td className="px-2 py-1">{r.rel ?? (r.nofollow === null ? "Not known" : "")}</td><td className="px-2 py-1">{day(r.discovered_at)}</td></tr>)}</tbody>
                    </table></div>}
                    <Problems rows={x.problems} />
                  </>)}
                </div>))}
            </div>
          </Card>
        )}
        <Card padded={false} title="Import history" description="Every committed import, newest first">
          {hist.isLoading ? <Spinner /> : hist.error ? <div className="p-3"><ErrorBox error={hist.error} onRetry={() => hist.refetch()} /></div> : (
            <div data-testid="import-history"><DataTable dense columns={columns} rows={hist.data?.items ?? []} rowKey={(i) => i.id} onRowClick={(i) => setDetail(i.id)}
              empty={<EmptyState title="No imports yet" description="Choose a Search Console links export or a backlink CSV to start." />} /></div>)}
        </Card>
      </div>
      <Drawer open={detail !== null} onClose={() => setDetail(null)} title={det.data?.filename ?? "Import"} subtitle={det.data ? `${det.data.provider_label} · ${day(det.data.created_at)}` : undefined}>
        {det.isLoading && <Spinner />}
        {det.error && <ErrorBox error={det.error} />}
        {det.data && <div className="space-y-3 text-xs">
          <p className="text-fg-muted">{det.data.format_label}. {num(det.data.rows_total)} rows: {num(det.data.added)} added, {num(det.data.duplicates)} duplicates, {num(det.data.invalid)} invalid.
            {" "}{num(det.data.rows_still_stored)} rows from this import are stored now.</p>
          <p className="break-words text-fg-muted">Column mapping: {Object.entries(det.data.mapping ?? {}).map(([k, v]) => `${k} ← ${v}`).join(" · ") || "none"}</p>
          <Problems rows={det.data.problems ?? []} />
        </div>}
      </Drawer>
    </div>
  );
}
