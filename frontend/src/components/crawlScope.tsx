/** Crawl scope: what a crawl covered, the "Scope corrected" label, and the warning shown when two audits covered different URLs.
 *  Everything comes from the backend's stored scope summary; nothing is recalculated here. */
import { Crosshair } from "lucide-react";
import type { ReactNode } from "react";
import { fmtInt } from "../lib/format";
import { Badge, Card, Notice } from "./ui";

export interface CrawlScope {
  configured_url: string; scheme: string | null; hostname: string | null; port: number | null;
  detected: boolean; mode: "directory" | "host" | "legacy"; directory: string | null; canonical_origin: string | null;
  description: string; note: string | null; duplicate_hosts: string[]; start_redirect_outside: string | null;
  sitemap_urls_outside_project: number | null; limit_reached: boolean;
  settings: { include_subdomains: boolean; respect_robots: boolean; use_sitemaps: boolean; max_urls: number | null; include_patterns: string[]; exclude_patterns: string[] };
  counts: { discovered: number | null; crawled: number | null; excluded: number | null; excluded_robots: number | null; excluded_duplicates: number | null;
    out_of_scope: number | null; out_of_scope_by_route: Record<string, number> };
  out_of_scope_examples: Record<string, string[]>;
}
export interface ScopeChange { changed: boolean; reasons: string[]; note: string | null }

export const SCOPE_CORRECTED_TEXT = "First audit after a crawl scope correction. Score and issue changes against earlier audits reflect what was crawled, not SEO improvements or declines.";
const ROUTE: Record<string, string> = { links: "Links", canonicals: "Canonical tags", redirects: "Redirects", hreflang: "Hreflang", sitemap: "Sitemaps" };
const na = (v: number | null | undefined, missing = "Not available") => (v === null || v === undefined ? missing : fmtInt(v));

export function ScopeCorrectedBadge({ reasons }: { reasons?: string[] }) {
  return <Badge tone="amber" title={[SCOPE_CORRECTED_TEXT, ...(reasons ?? [])].join("\n")}>Scope corrected</Badge>;
}

/** Shown wherever two audits are compared and their scopes differ. */
export function ScopeChangeNotice({ change, children }: { change: ScopeChange | null | undefined; children?: ReactNode }) {
  if (!change?.changed) return null;
  return (
    <Notice tone="warn">
      <div className="font-medium">Different crawl scope: not an SEO improvement or decline</div>
      <p className="mt-0.5">{change.note}</p>
      {change.reasons.length > 0 && <ul className="mt-1 list-disc pl-5">{change.reasons.map((r) => <li key={r}>{r}</li>)}</ul>}
      {children}
    </Notice>
  );
}

function Item({ label, value, hint }: { label: string; value: ReactNode; hint?: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-slate-500 dark:text-slate-400">{label}</dt>
      <dd className="truncate text-sm font-semibold tabular-nums text-slate-900 dark:text-slate-100" title={typeof value === "string" ? value : undefined}>{value}</dd>
      {hint && <dd className="text-[11px] text-slate-500 dark:text-slate-400">{hint}</dd>}
    </div>
  );
}

/** Compact card: configured URL, detected scope, settings and URL counts for one own crawl. */
export function CrawlScopeCard({ scope, corrected, reasons }: { scope: CrawlScope | null | undefined; corrected?: boolean; reasons?: string[] }) {
  if (!scope) return null;
  const c = scope.counts, st = scope.settings;
  const routes = Object.entries(c.out_of_scope_by_route ?? {}).filter(([, n]) => n > 0);
  return (
    <Card title={<span className="inline-flex items-center gap-2"><Crosshair className="h-4 w-4 text-slate-400" />Crawl scope {corrected && <ScopeCorrectedBadge reasons={reasons} />}</span>}
      description={scope.description}>
      <div className="space-y-3" data-testid="crawl-scope">
        {corrected && <ScopeChangeNotice change={{ changed: true, reasons: reasons ?? [], note: SCOPE_CORRECTED_TEXT }} />}
        <dl className="grid grid-cols-2 gap-x-4 gap-y-2 sm:grid-cols-4">
          <Item label="Configured URL" value={scope.configured_url} />
          <Item label="Hostname" value={scope.hostname ?? "Not available"} hint={scope.port ? `port ${scope.port}` : undefined} />
          <Item label="Directory" value={scope.directory ?? "Not recorded"} hint={scope.mode === "directory" ? "Only this directory is crawled" : scope.mode === "host" ? "Whole host" : "Crawled before scope detection"} />
          <Item label="Scheme" value={scope.scheme ?? "Not available"} hint={scope.canonical_origin ? `Preferred: ${scope.canonical_origin}` : undefined} />
        </dl>
        <dl className="grid grid-cols-2 gap-x-4 gap-y-2 sm:grid-cols-4" aria-label="URL counts">
          <Item label="Discovered" value={na(c.discovered)} />
          <Item label="Crawled" value={na(c.crawled)} hint={scope.limit_reached ? "page limit reached" : undefined} />
          <Item label="Excluded" value={na(c.excluded)}
            hint={c.excluded === null ? undefined : `${na(c.excluded_robots)} robots.txt · ${na(c.excluded_duplicates, "n/a")} duplicate copies`} />
          <Item label="Out of scope" value={na(c.out_of_scope, "Not recorded")} hint={c.out_of_scope === null ? "Not tracked before scope detection" : "references seen, not crawled"} />
        </dl>
        <p className="text-xs text-slate-500 dark:text-slate-400">
          Subdomains {st.include_subdomains ? "included" : "not included"} · robots.txt {st.respect_robots ? "respected" : "ignored"} · sitemaps {st.use_sitemaps ? "used" : "not used"}
          {st.max_urls ? ` · up to ${fmtInt(st.max_urls)} URLs` : ""}
          {st.include_patterns.length + st.exclude_patterns.length > 0 ? ` · ${st.include_patterns.length} include / ${st.exclude_patterns.length} exclude pattern(s) (URLs skipped by patterns are not counted)` : ""}
          {scope.duplicate_hosts.length > 0 && ` · duplicate copies not crawled: ${scope.duplicate_hosts.join(", ")}`}
        </p>
        {scope.note && <p className="text-xs text-amber-700 dark:text-amber-400">{scope.note}</p>}
        {scope.start_redirect_outside && <p className="text-xs text-amber-700 dark:text-amber-400">The project address redirects outside the project ({scope.start_redirect_outside}); the crawl was not widened.</p>}
        {routes.length > 0 && (
          <details className="rounded-lg border border-slate-200 text-sm dark:border-slate-800">
            <summary className="cursor-pointer px-3 py-1.5 text-xs font-medium">Out-of-scope references by route</summary>
            <ul className="divide-y divide-slate-100 border-t border-slate-100 dark:divide-slate-800 dark:border-slate-800">
              {routes.map(([r, n]) => (
                <li key={r} className="px-3 py-1.5 text-xs">
                  <span className="font-medium">{ROUTE[r] ?? r}</span>: {fmtInt(n)}
                  {(scope.out_of_scope_examples[r] ?? []).slice(0, 3).map((u) => <div key={u} className="truncate text-slate-500">{u}</div>)}
                </li>
              ))}
            </ul>
          </details>
        )}
      </div>
    </Card>
  );
}
