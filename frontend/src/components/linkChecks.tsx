import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, CheckCircle2, ExternalLink, RefreshCw, Undo2 } from "lucide-react";
import { useState } from "react";
import { api } from "../lib/api";
import { fmtDate, fmtDateTime, fmtInt, shortUrl } from "../lib/format";
import { Badge, Button, Card, Details, EmptyState, ErrorBox, Field, Modal, Pagination, Spinner, StatusCode, Textarea, Url } from "./ui";

/** Link categories from the backend (crawler/linkstatus.py): only "broken" and "redirect_loop" are confirmed problems. */
export const CATEGORY_TONE: Record<string, string> = {
  working: "green", redirected: "blue", broken: "red", redirect_loop: "red", access_restricted: "amber", rate_limited: "amber",
  server_error: "amber", timeout: "amber", dns_failure: "amber", connection_failed: "amber", blocked_by_robots: "gray",
  needs_verification: "amber", invalid_url: "gray",
};
const CONFIRMED = new Set(["broken", "redirect_loop"]);
const OK = new Set(["working", "redirected"]);

/** The seven verification classes (mirror of CLASS_OF in crawler/linkstatus.py). Only "broken" is a confirmed broken link. */
export const CLASS_OF: Record<string, string> = {
  working: "working", redirected: "redirected", broken: "broken", redirect_loop: "broken",
  access_restricted: "blocked", rate_limited: "blocked", blocked_by_robots: "blocked",
  timeout: "timeout", server_error: "server_error",
  dns_failure: "needs_verification", connection_failed: "needs_verification", needs_verification: "needs_verification", invalid_url: "needs_verification",
};
export const CLASS_LABEL: Record<string, string> = {
  broken: "Broken (verified 404/410)", redirected: "Redirected", blocked: "Blocked", timeout: "Timeout",
  server_error: "Server error (5xx)", needs_verification: "Needs verification", working: "Working",
};
const CLASS_TONE: Record<string, string> = { broken: "red", redirected: "blue", blocked: "gray", timeout: "amber", server_error: "amber", needs_verification: "amber", working: "green" };

/** Which links an issue is about, as a query on /crawls/{id}/links. */
export const LINK_RULE_QUERY: Record<string, Record<string, string | boolean>> = {
  broken_internal_link: { kind: "broken", internal: true },
  broken_external_link: { kind: "broken", internal: false },
  link_unverified: { kind: "unverified" },
  link_to_redirect: { category: "redirected", internal: true },
  link_excluded: { kind: "excluded" },
};

export function kindOf(cat: string | null | undefined): "Genuinely broken" | "Redirect that could be updated" | "Possibly temporary" | "Not checked" | "Works" {
  if (!cat) return "Not checked";
  if (CONFIRMED.has(cat)) return "Genuinely broken";
  if (cat === "redirected") return "Redirect that could be updated";
  if (OK.has(cat)) return "Works";
  if (cat === "blocked_by_robots" || cat === "invalid_url") return "Not checked";
  return "Possibly temporary";
}

function Chain({ from, chain }: { from: string; chain: string[] }) {
  if (!chain?.length) return null;
  return (
    <span className="inline-flex flex-wrap items-center gap-x-1 gap-y-0.5 text-xs">
      {[from, ...chain].map((u, i) => <span key={i} className="inline-flex items-center gap-1">{i > 0 && <ArrowRight className="h-3 w-3 text-slate-400" />}<Url href={u} label={shortUrl(u)} /></span>)}
    </span>
  );
}

/** The result in words, also for crawls made before link verification (only the status code was stored then). */
const resultOf = (l: any) => l.verification_label ?? l.category_label ?? (l.status ? `HTTP ${l.status} (older crawl, not re-verified)` : "not checked");

function Decision({ d }: { d: any }) {
  return (
    <div className="mt-1 rounded-md border border-emerald-200 bg-emerald-50 px-2 py-1 text-xs text-emerald-800 dark:border-emerald-900 dark:bg-emerald-950/30 dark:text-emerald-300">
      <span className="font-medium">False positive: verified by you on {fmtDate(d.decided_at)}</span>. Excluded from the audit.
      {d.note && <div className="mt-0.5 text-emerald-700 dark:text-emerald-400">Note: {d.note}</div>}
    </div>
  );
}

/** Mark a link as a false positive (or withdraw that decision). The decision, the note and the evidence shown are recorded. */
function DecisionDialog({ crawlId, link, withdraw, onClose, onDone }: { crawlId: number; link: any; withdraw: boolean; onClose: () => void; onDone: () => void }) {
  const [note, setNote] = useState("");
  const m = useMutation({ mutationFn: () => api.post<any>(`/crawls/${crawlId}/links/false-positive${withdraw ? "/withdraw" : ""}`, { url: link.target_url, note }),
    onSuccess: () => { onDone(); onClose(); } });
  return (
    <Modal open onClose={onClose} title={withdraw ? "Withdraw the false-positive decision" : "Mark as a false positive"}
      footer={<><Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={m.isPending} onClick={() => m.mutate()}>{withdraw ? "Withdraw decision" : "Exclude from the audit"}</Button></>}>
      <div className="space-y-3 text-sm">
        <p className="break-all"><Url href={link.target_url} label={link.target_url} /></p>
        {withdraw ? <p>The link will count again according to its last check ({resultOf(link)}). The decision stays in the history.</p>
          : <>
            <p>Open the link in your browser first. If the page works, record that here: it stays listed as “excluded” but no longer counts as broken or unverified in this site’s audits, until you withdraw it.</p>
            <dl className="grid grid-cols-[auto,1fr] gap-x-3 gap-y-1 rounded-lg bg-slate-50 p-2 text-xs dark:bg-slate-800/50">
              <dt className="text-slate-500">Crawler result</dt><dd>{resultOf(link)}</dd>
              <dt className="text-slate-500">HTTP status</dt><dd>{link.status ?? "no answer"}{link.error ? ` · ${link.error}` : ""}</dd>
              <dt className="text-slate-500">Checked</dt><dd>{link.checked_at ? fmtDateTime(link.checked_at) : "–"}{link.check_method ? ` with ${link.check_method}` : ""}</dd>
            </dl>
            <p className="text-xs text-slate-500">This evidence is saved with your decision.</p>
          </>}
        <Field label="Note (optional)"><Textarea rows={2} maxLength={2000} value={note} onChange={(e) => setNote(e.target.value)}
          placeholder={withdraw ? "Why the decision is withdrawn" : "e.g. Opens normally in the browser; the server blocks crawlers"} /></Field>
        {m.error && <ErrorBox error={m.error} />}
      </div>
    </Modal>
  );
}

/** Every link behind a link issue: source page, destination, evidence, and actions (open, recheck, false positive). */
export function LinkChecks({ crawlId, ruleId, base }: { crawlId: number; ruleId: string; base?: string }) {
  const qc = useQueryClient();
  const [page, setPage] = useState(1);
  const [dialog, setDialog] = useState<{ link: any; withdraw: boolean } | null>(null);
  const filter = LINK_RULE_QUERY[ruleId];
  const q = useQuery<any>({ queryKey: ["link-checks", crawlId, ruleId, page], enabled: !!filter, placeholderData: keepPreviousData,
    queryFn: () => api.get(`/crawls/${crawlId}/links`, { ...filter, page, per_page: 50 }) });
  const refresh = () => {
    for (const k of ["link-checks", "link-health", "issue", "issues", "crawl"]) qc.invalidateQueries({ queryKey: [k, crawlId] });
    qc.invalidateQueries({ queryKey: ["link-decisions"] });
  };
  const recheck = useMutation({ mutationFn: (url: string) => api.post<any>(`/crawls/${crawlId}/links/recheck`, { url }), onSuccess: refresh });
  if (!filter) return null;
  if (q.isLoading) return <Spinner />;
  if (q.error) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  const items: any[] = q.data.items ?? [];
  const legacy = items.length > 0 && items.every((i) => !i.category);
  return (
    <Card title="Links and evidence" padded={false}
      description="Open a link to check it yourself; recheck it, or record a false positive with a note">
      {legacy && <p className="border-b border-amber-100 bg-amber-50 px-4 py-2 text-xs text-amber-800 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-300">
        This crawl was made before link verification existed: these links were not re-checked. Use “Recheck”, or run a new crawl.</p>}
      {recheck.error && <div className="p-3"><ErrorBox error={recheck.error} /></div>}
      {recheck.data && <p className="border-b border-slate-100 px-4 py-2 text-sm dark:border-slate-800" role="status">
        Rechecked <span className="break-all font-medium">{shortUrl(recheck.data.url, base)}</span>: <Badge tone={CATEGORY_TONE[recheck.data.category]}>{recheck.data.label}</Badge> {recheck.data.explanation}
        {recheck.data.decision && " It stays excluded: you marked it as a false positive."}</p>}
      {!items.length ? <EmptyState title="No links" description="No link of this kind in this crawl." /> :
        <div className="overflow-x-auto"><table className="w-full text-left text-sm">
          <thead className="bg-slate-50 text-xs text-slate-500 dark:bg-slate-900 dark:text-slate-400"><tr>
            {["Found on page", "Link points to", "Result", "Evidence", "Last checked", ""].map((h) => <th key={h} className="p-2 font-medium">{h}</th>)}</tr></thead>
          <tbody>{items.map((l) => {
            const cls = l.verification_class ?? CLASS_OF[l.category ?? ""];
            // links of crawls made before link categories existed (no category) are listed here because they count as broken
            const problem = !l.category || (!OK.has(l.category) && l.category !== "blocked_by_robots");
            return (
            <tr key={l.id} className="border-t border-slate-100 align-top dark:border-slate-800">
              <td className="max-w-[16rem] p-2"><Url href={l.source_url} label={shortUrl(l.source_url, base)} />
                {l.anchor && <div className="text-xs text-slate-500">anchor: “{l.anchor}”</div>}</td>
              <td className="max-w-[18rem] p-2"><Url href={l.target_url} label={shortUrl(l.target_url, base)} />
                <div className="text-xs text-slate-500">{l.internal ? "internal" : "external"}{l.nofollow ? " · nofollow" : ""}</div></td>
              <td className="p-2"><div className="flex flex-wrap items-center gap-1">
                {cls ? <Badge tone={l.decision ? "gray" : CLASS_TONE[cls]}>{l.verification_label ?? CLASS_LABEL[cls]}</Badge> : <Badge>not categorised</Badge>}
                {l.category && l.category_label && l.category_label !== (l.verification_label ?? CLASS_LABEL[cls]) && <Badge tone="gray">{l.category_label}</Badge>}
                <StatusCode code={l.status} error={l.error} /></div>
                <div className="mt-0.5 text-xs font-medium text-slate-600 dark:text-slate-300">{l.decision ? "Excluded: verified by you" : kindOf(l.category)}</div></td>
              <td className="max-w-[22rem] p-2 text-xs">
                {l.explanation && <p>{l.explanation}</p>}
                {l.redirect_chain?.length > 0 && <div className="mt-1"><span className="text-slate-500">Redirects: </span><Chain from={l.target_url} chain={l.redirect_chain} /></div>}
                {l.final_url && l.final_url !== l.target_url && !l.redirect_chain?.length && <div className="mt-1"><span className="text-slate-500">Final URL: </span><Url href={l.final_url} label={shortUrl(l.final_url, base)} /></div>}
                {l.check_method && <p className="mt-1 text-slate-500">Checked with {l.check_method}</p>}
                {l.decision && <Decision d={l.decision} />}
                <Details summary="Technical reason" className="mt-1">
                  <dl className="grid grid-cols-[auto,1fr] gap-x-2 gap-y-0.5 text-slate-600 dark:text-slate-300">
                    <dt className="text-slate-500">Original URL</dt><dd className="break-all">{l.target_url}</dd>
                    <dt className="text-slate-500">Final URL</dt><dd className="break-all">{l.final_url || "–"}</dd>
                    <dt className="text-slate-500">HTTP status</dt><dd>{l.status ?? "no answer"}</dd>
                    <dt className="text-slate-500">Error</dt><dd className="break-words">{l.error || "–"}</dd>
                    <dt className="text-slate-500">Redirect chain</dt><dd className="break-all">{l.redirect_chain?.length ? [l.target_url, ...l.redirect_chain].join(" → ") : "none"}</dd>
                    <dt className="text-slate-500">Request method</dt><dd>{l.check_method || "–"}</dd>
                    <dt className="text-slate-500">Category</dt><dd>{l.category ?? (l.status ? "none: crawl made before link verification" : "not checked")}</dd>
                  </dl>
                </Details></td>
              <td className="whitespace-nowrap p-2 text-xs">{l.checked_at ? fmtDateTime(l.checked_at) : "–"}</td>
              <td className="p-2"><div className="flex flex-col items-stretch gap-1">
                <a href={l.target_url} target="_blank" rel="noopener noreferrer" aria-label={`Open ${l.target_url}`}
                  className="inline-flex h-8 items-center justify-center gap-1.5 rounded-lg border border-slate-200 px-2.5 text-xs font-medium text-slate-700 hover:bg-slate-50 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800">
                  <ExternalLink className="h-3.5 w-3.5" />Open</a>
                <Button size="sm" icon={<RefreshCw className="h-3.5 w-3.5" />} loading={recheck.isPending && recheck.variables === l.target_url}
                  disabled={recheck.isPending} onClick={() => recheck.mutate(l.target_url)} aria-label={`Recheck ${l.target_url}`}>Recheck</Button>
                {l.decision ? <Button size="sm" icon={<Undo2 className="h-3.5 w-3.5" />} onClick={() => setDialog({ link: l, withdraw: true })}
                  aria-label={`Withdraw false positive ${l.target_url}`}>Withdraw</Button>
                  : problem && <Button size="sm" icon={<CheckCircle2 className="h-3.5 w-3.5" />} onClick={() => setDialog({ link: l, withdraw: false })}
                    aria-label={`Mark false positive ${l.target_url}`}>It works</Button>}
              </div></td>
            </tr>); })}</tbody>
        </table></div>}
      <Pagination page={page} perPage={q.data.per_page} total={q.data.total} onPage={setPage} />
      {dialog && <DecisionDialog crawlId={crawlId} link={dialog.link} withdraw={dialog.withdraw} onClose={() => setDialog(null)} onDone={refresh} />}
    </Card>
  );
}

/** Link health of a crawl in the seven verification classes. Only "Broken" is confirmed; blocked, timeout and unclear answers
 *  are listed separately and never counted as broken. Links you verified as false positives are counted on their own. */
export function LinkHealth({ crawlId, onOpen }: { crawlId: number; onOpen: (ruleId: string) => void }) {
  const [showExcluded, setShowExcluded] = useState(false);
  const q = useQuery<any>({ queryKey: ["link-health", crawlId], queryFn: () => api.get(`/crawls/${crawlId}/links`, { kind: "broken", per_page: 1 }) });
  const cats: Record<string, { count: number; label: string }> = q.data?.categories ?? {};
  const excluded: number = q.data?.excluded_false_positive ?? 0;
  if (q.isLoading || q.error || (!Object.keys(cats).length && !excluded)) return null;
  const sum = (cls: string) => Object.entries(cats).filter(([k]) => CLASS_OF[k] === cls).reduce((a, [, v]) => a + v.count, 0);
  const tiles: [string, number, string, string | null, string][] = [
    [CLASS_LABEL.working, sum("working"), "green", null, "ok"],
    [CLASS_LABEL.redirected, sum("redirected"), "blue", "link_to_redirect", "update"],
    [CLASS_LABEL.broken, sum("broken"), "red", "broken_internal_link", "fix"],
    [CLASS_LABEL.blocked, sum("blocked"), "gray", "link_unverified", "check"],
    [CLASS_LABEL.timeout, sum("timeout"), "amber", "link_unverified", "check"],
    [CLASS_LABEL.server_error, sum("server_error"), "amber", "link_unverified", "check"],
    [CLASS_LABEL.needs_verification, sum("needs_verification"), "amber", "link_unverified", "check"],
  ];
  return (
    <Card title="Link check" description="Only verified 404/410 counts as broken; blocked, timeout and unclear answers are never scored as broken">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 xl:grid-cols-8">{tiles.map(([label, n, tone, rule, badge]) => (
        <button key={label} disabled={!rule || !n} onClick={() => rule && onOpen(rule)}
          className="rounded-lg border border-slate-200 p-2.5 text-left enabled:hover:border-brand-400 disabled:cursor-default dark:border-slate-800">
          <div className="truncate text-xs text-slate-500" title={label}>{label}</div>
          <div className="mt-1 flex items-center gap-2 text-lg font-semibold tabular-nums">{fmtInt(n)} {n > 0 && <Badge tone={tone}>{badge}</Badge>}</div>
        </button>))}
        <button disabled={!excluded} onClick={() => setShowExcluded((v) => !v)} aria-expanded={showExcluded}
          className="rounded-lg border border-slate-200 p-2.5 text-left enabled:hover:border-brand-400 disabled:cursor-default dark:border-slate-800">
          <div className="truncate text-xs text-slate-500" title="Links you verified as false positives">Excluded by you</div>
          <div className="mt-1 text-lg font-semibold tabular-nums">{fmtInt(excluded)}</div>
        </button></div>
      {showExcluded && excluded > 0 && <div className="mt-3"><LinkChecks crawlId={crawlId} ruleId="link_excluded" /></div>}
    </Card>
  );
}
