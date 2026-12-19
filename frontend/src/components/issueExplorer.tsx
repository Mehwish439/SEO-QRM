/** Issues explorer: confirmed problems by severity, unverified findings apart, and checks with no findings. */
import { useQuery } from "@tanstack/react-query";
import clsx from "clsx";
import { ArrowRight, CheckCircle2, ChevronDown, CircleHelp, ExternalLink } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { fmtInt, SEVERITIES, shortUrl, titleCase } from "../lib/format";
import { AREAS, areaOf, type Breakdown, fmtPoints, plainText, type RuleGroup, type RuleImpact, UNVERIFIED_RULES } from "../lib/scoring";
import { IssueDetails } from "../pages/IssueDetail";
import { Badge, Card, EmptyState, ErrorBox, SearchInput, Select, SeverityBadge, Spinner } from "./ui";

type Segment = (typeof SEVERITIES)[number] | "unverified" | "passed";
const SORTS = { impact: "Score impact", pages: "Pages affected", severity: "Severity", name: "Name" } as const;

function Evidence({ crawlId, ruleId, base }: { crawlId: number; ruleId: string; base?: string }) {
  const q = useQuery<any>({ queryKey: ["issue-evidence", crawlId, ruleId], queryFn: () => api.get(`/crawls/${crawlId}/issues/${ruleId}`, { per_page: 5 }) });
  if (q.isLoading) return <Spinner label="Loading affected URLs…" />;
  if (q.error) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  const items: any[] = q.data.items ?? [];
  return (
    <div>
      <ul className="divide-y divide-slate-100 rounded-lg border border-slate-200 dark:divide-slate-800 dark:border-slate-800">
        {items.map((it, i) => (
          <li key={i} className="space-y-1 p-2.5">
            {it.url ? (
              <div className="flex flex-wrap items-center gap-2 text-sm">
                {it.page_id ? <Link to={`/pages/${crawlId}/${it.page_id}`} className="break-all font-medium text-brand-700 hover:underline dark:text-brand-300">{shortUrl(it.url, base)}</Link>
                  : <span className="break-all font-medium">{shortUrl(it.url, base)}</span>}
                <a href={it.url} target="_blank" rel="noopener noreferrer nofollow" className="text-slate-400 hover:text-slate-700" aria-label={`Open ${it.url} in a new tab`}><ExternalLink className="h-3.5 w-3.5" /></a>
              </div>
            ) : <div className="text-sm font-medium">Whole site</div>}
            {it.details && Object.keys(it.details).length > 0 && <IssueDetails details={it.details} base={base} />}
          </li>
        ))}
      </ul>
      <Link to={`/audit/issues/${ruleId}`} className="mt-2 inline-flex items-center gap-1 text-sm font-medium text-brand-700 hover:underline dark:text-brand-300">
        {q.data.total > items.length ? `See all ${fmtInt(q.data.total)} affected URLs` : "Open the full issue page"} <ArrowRight className="h-3.5 w-3.5" />
      </Link>
    </div>
  );
}

function IssueRow({ r, crawlId, base, scoreKnown }: { r: RuleImpact | (RuleGroup & Partial<RuleImpact>); crawlId: number; base?: string; scoreKnown: boolean }) {
  const [open, setOpen] = useState(false);
  const pages = r.scope === "site" ? null : (r.pagesTotal ?? r.count);
  const unverified = UNVERIFIED_RULES.has(r.id);
  return (
    <li>
      <button onClick={() => setOpen(!open)} aria-expanded={open}
        className="grid w-full grid-cols-[1fr_auto] items-start gap-3 px-4 py-3 text-left hover:bg-slate-50 focus:outline-none focus-visible:bg-slate-50 dark:hover:bg-slate-800/40 dark:focus-visible:bg-slate-800/40">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            {unverified ? <Badge tone="amber">needs verification</Badge> : <SeverityBadge severity={r.severity} />}
            <span className="font-medium text-slate-900 dark:text-slate-100">{r.title}</span>
            <Badge>{areaOf(r.category).label}</Badge>
          </div>
          <p className="mt-1 text-sm text-slate-600 dark:text-slate-300">{plainText(r)}</p>
        </div>
        <div className="flex items-center gap-3 text-right">
          <div>
            <div className="text-sm font-semibold tabular-nums text-slate-900 dark:text-slate-100">{pages === null ? "Site-wide" : `${fmtInt(pages)} page${pages === 1 ? "" : "s"}`}</div>
            <div className="text-xs text-slate-500 dark:text-slate-400">
              {!scoreKnown ? "score effect loading" : r.countsInScore ? `−${fmtPoints(r.points ?? 0)} points` : "not in score"}
            </div>
          </div>
          <ChevronDown className={clsx("h-4 w-4 shrink-0 text-slate-400 transition-transform", open && "rotate-180")} />
        </div>
      </button>
      {open && (
        <div className="grid gap-3 border-t border-slate-100 bg-slate-50/60 px-4 py-4 text-sm dark:border-slate-800 dark:bg-slate-900/40 lg:grid-cols-2">
          <div className="space-y-3">
            <div><h4 className="text-xs font-semibold uppercase tracking-wide text-slate-500">Why it matters</h4><p className="mt-1 text-slate-700 dark:text-slate-300">{r.description}</p></div>
            <div><h4 className="text-xs font-semibold uppercase tracking-wide text-slate-500">Recommended fix</h4><p className="mt-1 text-slate-700 dark:text-slate-300">{r.fix}</p></div>
            <div><h4 className="text-xs font-semibold uppercase tracking-wide text-slate-500">Effect on the score</h4>
              <p className="mt-1 text-slate-700 dark:text-slate-300">{scoreKnown ? r.why : "Loading…"}</p></div>
            <p className="text-xs text-slate-500">Engine category: {titleCase(r.category)} · {fmtInt(r.count)} finding{r.count === 1 ? "" : "s"} in this crawl</p>
          </div>
          <div><h4 className="mb-1 text-xs font-semibold uppercase tracking-wide text-slate-500">Evidence from the crawl</h4><Evidence crawlId={crawlId} ruleId={r.id} base={base} /></div>
        </div>
      )}
    </li>
  );
}

export function IssueExplorer({ crawlId, groups, breakdown, base, area, onArea }: {
  crawlId: number; groups: RuleGroup[]; breakdown: Breakdown | undefined; base?: string; area: string; onArea: (a: string) => void;
}) {
  const catalogue = useQuery<RuleGroup[]>({ queryKey: ["rules"], queryFn: () => api.get("/rules"), staleTime: Infinity });
  const [segment, setSegment] = useState<Segment | "all">("all");
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState<keyof typeof SORTS>("impact");
  const impact = useMemo(() => new Map((breakdown?.rules ?? []).map((r) => [r.id, r])), [breakdown]);
  const rows = groups.map((g) => impact.get(g.id) ?? g) as (RuleImpact | RuleGroup)[];
  const seg = (r: { id: string; severity: string }): Segment => (UNVERIFIED_RULES.has(r.id) ? "unverified" : r.severity as Segment);
  const fired = new Set(groups.map((g) => g.id));
  const passed = (catalogue.data ?? []).filter((r) => !fired.has(r.id));
  const counts: Record<string, number> = { all: groups.filter((g) => !UNVERIFIED_RULES.has(g.id)).length, passed: passed.length };
  rows.forEach((r) => { counts[seg(r)] = (counts[seg(r)] ?? 0) + 1; });

  const needle = search.trim().toLowerCase();
  const matches = (r: RuleGroup) => (!area || areaOf(r.category).id === area)
    && (!needle || [r.title, r.description, plainText(r)].some((t) => t?.toLowerCase().includes(needle)));
  const sevOrder = (s: string) => SEVERITIES.indexOf(s as any);
  const sorted = rows.filter((r) => (segment === "all" ? seg(r) !== "unverified" : seg(r) === segment) && matches(r)).sort((a: any, b: any) =>
    sort === "name" ? a.title.localeCompare(b.title)
      : sort === "severity" ? sevOrder(a.severity) - sevOrder(b.severity) || b.count - a.count
        : sort === "pages" ? (b.pagesTotal ?? b.count) - (a.pagesTotal ?? a.count)
          : (b.points ?? 0) - (a.points ?? 0) || sevOrder(a.severity) - sevOrder(b.severity));

  const segs: { id: Segment | "all"; label: string }[] = [
    { id: "all", label: "All confirmed" }, ...SEVERITIES.map((s) => ({ id: s as Segment, label: titleCase(s) })),
    { id: "unverified", label: "Needs verification" }, { id: "passed", label: "No issues found" },
  ];
  return (
    <Card padded={false} title="Issues explorer" description="Confirmed problems by severity; unconfirmed ones under “Needs verification”">
      <div className="flex gap-1 overflow-x-auto border-b border-slate-100 px-3 pt-2 dark:border-slate-800" role="tablist" aria-label="Issue groups">
        {segs.map((s) => (
          <button key={s.id} role="tab" aria-selected={segment === s.id} onClick={() => setSegment(s.id)}
            className={clsx("-mb-px flex items-center gap-1.5 whitespace-nowrap border-b-2 px-3 py-2 text-sm font-medium transition",
              segment === s.id ? "border-brand-600 text-brand-700 dark:border-brand-400 dark:text-brand-300" : "border-transparent text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-slate-200")}>
            {s.label}<span className="rounded-full bg-slate-100 px-1.5 text-xs text-slate-600 dark:bg-slate-800 dark:text-slate-300">{counts[s.id] ?? 0}</span>
          </button>
        ))}
      </div>
      {segment !== "passed" && (
        <div className="flex flex-wrap items-center gap-2 border-b border-slate-100 p-3 dark:border-slate-800">
          <SearchInput value={search} onChange={setSearch} placeholder="Search issues…" />
          <Select value={area} onChange={(e) => onArea(e.target.value)} className="!w-auto" aria-label="Area filter">
            <option value="">All areas</option>{AREAS.map((a) => <option key={a.id} value={a.id}>{a.label}</option>)}
          </Select>
          <Select value={sort} onChange={(e) => setSort(e.target.value as keyof typeof SORTS)} className="!w-auto" aria-label="Sort issues">
            {Object.entries(SORTS).map(([k, v]) => <option key={k} value={k}>Sort: {v}</option>)}
          </Select>
          <span className="ml-auto text-xs text-slate-500 dark:text-slate-400">{sorted.length} issue type{sorted.length === 1 ? "" : "s"}</span>
        </div>
      )}
      {segment === "unverified" && sorted.length > 0 && (
        <p className="flex items-start gap-2 border-b border-amber-100 bg-amber-50 px-4 py-2 text-xs text-amber-900 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-200">
          <CircleHelp className="mt-0.5 h-3.5 w-3.5 shrink-0" />These were re-checked but gave no clear answer (blocked, timed out or refused). They may work; confirm them in a browser before acting.
        </p>
      )}
      {segment === "passed" ? (
        catalogue.isLoading ? <Spinner /> : (
          <div>
            <p className="border-b border-slate-100 px-4 py-2 text-xs text-slate-500 dark:border-slate-800 dark:text-slate-400">
              No finding in this crawl. Some checks only apply in certain cases (e.g. hreflang on multilingual sites).
            </p>
            <ul className="grid gap-x-6 gap-y-1.5 p-4 text-sm sm:grid-cols-2 lg:grid-cols-3">
              {passed.filter((r) => !area || areaOf(r.category).id === area).map((r) => (
                <li key={r.id} className="flex items-start gap-2 text-slate-700 dark:text-slate-300"><CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />{r.title}</li>
              ))}
            </ul>
          </div>
        )
      ) : !sorted.length ? (
        <EmptyState title={groups.length ? "Nothing matches" : "No issues found"} description={groups.length ? "Try another group, area or search." : "The crawl did not trigger any audit rule."} />
      ) : (
        <ul className="divide-y divide-slate-100 dark:divide-slate-800">
          {sorted.map((r) => <IssueRow key={r.id} r={r} crawlId={crawlId} base={base} scoreKnown={!!breakdown} />)}
        </ul>
      )}
    </Card>
  );
}
