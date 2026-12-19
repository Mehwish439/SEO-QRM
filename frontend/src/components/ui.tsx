/** Shared UI kit. Every page composes these so the product looks and behaves consistently. */
import clsx from "clsx";
import { AlertTriangle, ArrowDownRight, ArrowUpRight, CheckCircle2, ChevronDown, ChevronLeft, ChevronRight, Download, HelpCircle, Inbox, Info, Loader2, Minus, Search, X } from "lucide-react";
import {
  type ButtonHTMLAttributes, createContext, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes, useCallback, useContext, useEffect, useRef, useState,
} from "react";
import { Link } from "react-router-dom";
import { api, errorMessage } from "../lib/api";
import { scoreColor, type Severity } from "../lib/format";
import { renderMarkdown } from "./markdown";

/* ------------------------------------------------------------------ layout primitives */
export function PageHeader({ title, description, actions, breadcrumbs, icon }: {
  title: string; description?: ReactNode; actions?: ReactNode; breadcrumbs?: Crumb[]; icon?: ReactNode;
}) {
  return (
    <div className="mb-5 animate-fade-in">
      {breadcrumbs && breadcrumbs.length > 0 && <Breadcrumbs items={breadcrumbs} className="mb-1.5" />}
      <div className="flex flex-wrap items-end justify-between gap-x-4 gap-y-3">
        <div className="flex min-w-0 items-start gap-3">
          {icon && <span className="mt-0.5 hidden h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-brand-50 text-brand-600 ring-1 ring-inset ring-brand-600/10 dark:bg-brand-500/10 dark:text-brand-300 sm:flex [&>svg]:h-5 [&>svg]:w-5">{icon}</span>}
          <div className="min-w-0">
            <h1 className="text-[22px] font-semibold leading-tight tracking-tight text-ink dark:text-slate-50">{title}</h1>
            {description && <p className="mt-1 max-w-3xl text-sm text-slate-500 dark:text-slate-400">{description}</p>}
          </div>
        </div>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </div>
    </div>
  );
}

export interface Crumb { label: string; to?: string }

export function Breadcrumbs({ items, className }: { items: Crumb[]; className?: string }) {
  return (
    <nav aria-label="Breadcrumb" className={clsx("text-xs text-slate-500 dark:text-slate-400", className)}>
      <ol className="flex flex-wrap items-center gap-1">
        {items.map((c, i) => (
          <li key={`${c.label}-${i}`} className="flex items-center gap-1">
            {i > 0 && <ChevronRight className="h-3 w-3 text-slate-300 dark:text-slate-600" aria-hidden />}
            {c.to && i < items.length - 1 ? <Link to={c.to} className="hover:text-slate-800 hover:underline dark:hover:text-slate-200">{c.label}</Link>
              : <span aria-current={i === items.length - 1 ? "page" : undefined} className={i === items.length - 1 ? "font-medium text-slate-700 dark:text-slate-200" : ""}>{c.label}</span>}
          </li>
        ))}
      </ol>
    </nav>
  );
}

/** Small uppercase heading that separates groups of cards on long pages. */
export function SectionHeading({ title, description, actions }: { title: ReactNode; description?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="mb-2.5 mt-1 flex flex-wrap items-end justify-between gap-2">
      <div className="min-w-0">
        <h2 className="text-[13px] font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400">{title}</h2>
        {description && <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}

export function Card({ title, description, actions, children, className, padded = true }: {
  title?: ReactNode; description?: ReactNode; actions?: ReactNode; children?: ReactNode; className?: string; padded?: boolean;
}) {
  return (
    <section className={clsx("min-w-0 rounded-xl border border-slate-200/90 bg-white shadow-card dark:border-slate-800 dark:bg-slate-900", className)}>
      {(title || actions) && (
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 px-4 py-3 dark:border-slate-800">
          <div className="min-w-0">
            {title && <h2 className="text-sm font-semibold text-ink dark:text-slate-100">{title}</h2>}
            {description && <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">{description}</p>}
          </div>
          {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
        </header>
      )}
      <div className={padded ? "p-4" : ""}>{children}</div>
    </section>
  );
}

export function Stat({ label, value, hint, tone, tooltip }: { label: string; value: ReactNode; hint?: ReactNode; tone?: "good" | "warn" | "bad"; tooltip?: string }) {
  return (
    <div className="rounded-xl border border-slate-200/90 bg-white px-4 py-3 shadow-card dark:border-slate-800 dark:bg-slate-900">
      <div className="flex items-center gap-1 text-[11px] font-medium uppercase tracking-wide text-slate-500 dark:text-slate-400">
        {label}
        {tooltip && <Tooltip text={tooltip} />}
      </div>
      <div className={clsx("mt-1 text-[22px] font-semibold leading-tight tracking-tight tabular-nums",
        tone === "good" ? "text-emerald-600 dark:text-emerald-400" : tone === "warn" ? "text-amber-600 dark:text-amber-400"
        : tone === "bad" ? "text-red-600 dark:text-red-400" : "text-slate-900 dark:text-slate-50")}>{value}</div>
      {hint && <div className="mt-0.5 truncate text-xs text-slate-500 dark:text-slate-400" title={typeof hint === "string" ? hint : undefined}>{hint}</div>}
    </div>
  );
}

/* ------------------------------------------------------------------ buttons & inputs */
type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "secondary" | "ghost" | "danger"; size?: "sm" | "md"; loading?: boolean; icon?: ReactNode };

export function Button({ variant = "secondary", size = "md", loading, icon, children, className, disabled, ...rest }: ButtonProps) {
  return (
    <button
      {...rest}
      disabled={disabled || loading}
      className={clsx(
        "inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-lg font-medium transition-colors duration-150 active:translate-y-px focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 focus-visible:ring-offset-1 disabled:cursor-not-allowed disabled:opacity-50 dark:focus-visible:ring-offset-slate-900",
        size === "sm" ? "h-8 px-2.5 text-xs" : "h-9 px-3.5 text-sm",
        variant === "primary" && "bg-brand-600 text-white shadow-sm hover:bg-brand-700 dark:bg-brand-500 dark:hover:bg-brand-400",
        variant === "secondary" && "border border-slate-200 bg-white text-slate-700 shadow-sm hover:border-slate-300 hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800",
        variant === "ghost" && "text-slate-600 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800",
        variant === "danger" && "bg-red-600 text-white hover:bg-red-700",
        className,
      )}
    >
      {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : icon}
      {children}
    </button>
  );
}

const fieldBase =
  "rounded-lg border border-slate-300 bg-white px-3 text-sm text-slate-900 placeholder:text-slate-400 focus:border-brand-500 focus:outline-none focus:ring-2 focus:ring-brand-500/20 disabled:opacity-60 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100";
const fieldClass = `h-9 w-full ${fieldBase}`;
/** Default height/width unless the caller sets its own: without a class merger, "w-full" would otherwise beat "w-auto". */
const fieldFor = (className?: string) => clsx(
  !/(^|\s)!?(sm:|md:|lg:)?(w-|max-w-none)/.test(className ?? "") && "w-full",
  !/(^|\s)!?h-/.test(className ?? "") && "h-9", fieldBase, className);

export function Input({ className, ...rest }: InputHTMLAttributes<HTMLInputElement>) {
  return <input {...rest} className={fieldFor(className)} />;
}

export function Select({ className, children, ...rest }: SelectHTMLAttributes<HTMLSelectElement>) {
  return <select {...rest} className={clsx(fieldFor(className), "pr-8")}>{children}</select>;
}

export function Textarea({ className, ...rest }: React.TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea {...rest} className={clsx(fieldClass, "h-auto py-2 leading-relaxed", className)} />;
}

export function Field({ label, hint, children, className }: { label: string; hint?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <label className={clsx("block", className)}>
      <span className="mb-1 block text-xs font-medium text-slate-600 dark:text-slate-300">{label}</span>
      {children}
      {hint && <span className="mt-1 block text-xs text-slate-500 dark:text-slate-400">{hint}</span>}
    </label>
  );
}

export function Checkbox({ label, checked, onChange, hint }: { label: string; checked: boolean; onChange: (v: boolean) => void; hint?: string }) {
  return (
    <label className="flex cursor-pointer items-start gap-2 text-sm text-slate-700 dark:text-slate-200">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)}
        className="mt-0.5 h-4 w-4 rounded border-slate-300 text-brand-600 focus:ring-brand-500 dark:border-slate-600 dark:bg-slate-900" />
      <span>{label}{hint && <span className="block text-xs text-slate-500 dark:text-slate-400">{hint}</span>}</span>
    </label>
  );
}

export function SearchInput({ value, onChange, placeholder = "Search…" }: { value: string; onChange: (v: string) => void; placeholder?: string }) {
  const [local, setLocal] = useState(value);
  useEffect(() => setLocal(value), [value]);
  useEffect(() => {
    const t = setTimeout(() => local !== value && onChange(local), 300);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [local]);
  return (
    <div className="relative w-full max-w-xs">
      <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-slate-400" />
      <Input value={local} onChange={(e) => setLocal(e.target.value)} placeholder={placeholder} className="pl-8" aria-label={placeholder} />
    </div>
  );
}

/* ------------------------------------------------------------------ badges */
const toneClass: Record<string, string> = {
  gray: "bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300",
  red: "bg-red-50 text-red-700 ring-1 ring-inset ring-red-600/20 dark:bg-red-950/50 dark:text-red-300",
  orange: "bg-orange-50 text-orange-700 ring-1 ring-inset ring-orange-600/20 dark:bg-orange-950/50 dark:text-orange-300",
  amber: "bg-amber-50 text-amber-800 ring-1 ring-inset ring-amber-600/20 dark:bg-amber-950/50 dark:text-amber-300",
  green: "bg-emerald-50 text-emerald-700 ring-1 ring-inset ring-emerald-600/20 dark:bg-emerald-950/50 dark:text-emerald-300",
  blue: "bg-blue-50 text-blue-700 ring-1 ring-inset ring-blue-600/20 dark:bg-blue-950/50 dark:text-blue-300",
  indigo: "bg-brand-50 text-brand-700 ring-1 ring-inset ring-brand-600/20 dark:bg-brand-500/15 dark:text-brand-200",
  teal: "bg-accent-50 text-accent-700 ring-1 ring-inset ring-accent-600/20 dark:bg-accent-900/40 dark:text-accent-300",
  purple: "bg-violet-50 text-violet-700 ring-1 ring-inset ring-violet-600/20 dark:bg-violet-950/50 dark:text-violet-300",
};

export function Badge({ tone = "gray", children, title }: { tone?: keyof typeof toneClass | string; children: ReactNode; title?: string }) {
  return <span title={title} className={clsx("inline-flex items-center whitespace-nowrap rounded-md px-1.5 py-0.5 text-xs font-medium", toneClass[tone] ?? toneClass.gray)}>{children}</span>;
}

export function SeverityBadge({ severity }: { severity: Severity | string }) {
  const tone = { critical: "red", high: "orange", medium: "amber", low: "gray" }[severity] ?? "gray";
  return <Badge tone={tone}>{severity}</Badge>;
}

export function StatusCode({ code, error }: { code: number | null | undefined; error?: string | null }) {
  if (code === null || code === undefined) return <Badge tone="red" title={error ?? undefined}>{error ? "error" : "–"}</Badge>;
  const tone = code < 300 ? "green" : code < 400 ? "blue" : code < 500 ? "orange" : "red";
  return <Badge tone={tone}>{code}</Badge>;
}

/** Makes the provenance of a number explicit: measured data, an estimate, imported by the user, or unavailable. */
export function DataBadge({ kind }: { kind: "measured" | "estimated" | "imported" | "unavailable" }) {
  const map = {
    measured: ["green", "Measured directly by this toolkit or by Google Search Console"],
    estimated: ["amber", "An estimate derived from heuristics. Treat as directional, not exact"],
    imported: ["blue", "Taken from a file you imported"],
    unavailable: ["gray", "No legitimate free data source exists, so no value is shown"],
  } as const;
  return <Badge tone={map[kind][0]} title={map[kind][1]}>{kind}</Badge>;
}

export function Tooltip({ text }: { text: string }) {
  return (
    <span className="group relative inline-flex" tabIndex={0}>
      <HelpCircle className="h-3.5 w-3.5 cursor-help text-slate-400 hover:text-slate-600 dark:hover:text-slate-300" aria-label={text} />
      <span role="tooltip" className="pointer-events-none absolute bottom-full left-1/2 z-50 mb-1.5 hidden w-56 -translate-x-1/2 rounded-md bg-slate-900 px-2 py-1.5 text-xs font-normal normal-case leading-snug tracking-normal text-white shadow-lg group-hover:block group-focus:block dark:bg-slate-700">
        {text}
      </span>
    </span>
  );
}

/* ------------------------------------------------------------------ states */
export function Spinner({ label = "Loading…" }: { label?: string }) {
  return (
    <div className="flex items-center justify-center gap-2 py-8 text-sm text-slate-500 dark:text-slate-400" role="status">
      <Loader2 className="h-4 w-4 animate-spin" /> {label}
    </div>
  );
}

export function ErrorBox({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  return (
    <div role="alert" className="flex items-start gap-3 rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800 dark:border-red-900 dark:bg-red-950/40 dark:text-red-200">
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
      <div className="min-w-0 flex-1 break-words">{typeof error === "string" ? error : errorMessage(error)}</div>
      {onRetry && <Button size="sm" onClick={onRetry}>Retry</Button>}
    </div>
  );
}

export function Notice({ tone = "info", children }: { tone?: "info" | "warn" | "success"; children: ReactNode }) {
  return (
    <div className={clsx("rounded-lg border px-3 py-2 text-[13px] leading-snug",
      tone === "info" && "border-brand-200 bg-brand-50 text-brand-900 dark:border-brand-900 dark:bg-brand-900/20 dark:text-brand-100",
      tone === "warn" && "border-amber-200 bg-amber-50 text-amber-900 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-100",
      tone === "success" && "border-emerald-200 bg-emerald-50 text-emerald-900 dark:border-emerald-900 dark:bg-emerald-950/30 dark:text-emerald-100")}>
      {children}
    </div>
  );
}

export function EmptyState({ title, description, action, icon }: { title: string; description?: ReactNode; action?: ReactNode; icon?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center px-6 py-10 text-center">
      <div className="mb-3 rounded-xl bg-slate-100 p-2.5 text-slate-500 ring-1 ring-inset ring-slate-200 dark:bg-slate-800 dark:text-slate-400 dark:ring-slate-700 [&>svg]:h-5 [&>svg]:w-5">{icon ?? <Inbox className="h-5 w-5" />}</div>
      <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">{title}</h3>
      {description && <p className="mt-1 max-w-md text-sm text-slate-500 dark:text-slate-400">{description}</p>}
      {action && <div className="mt-3">{action}</div>}
    </div>
  );
}

export function ProgressBar({ value, label }: { value: number; label?: string }) {
  const pct = Math.max(0, Math.min(100, Math.round(value * 100)));
  return (
    <div>
      <div className="h-2 w-full overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
        <div className="h-full rounded-full bg-brand-600 transition-all duration-500" style={{ width: `${pct}%` }} />
      </div>
      {label && <div className="mt-1 flex justify-between text-xs text-slate-500 dark:text-slate-400"><span>{label}</span><span>{pct}%</span></div>}
    </div>
  );
}

export function ScoreRing({ score, size = 96, label = "score" }: { score: number | null | undefined; size?: number; label?: string }) {
  const r = (size - 10) / 2;
  const c = 2 * Math.PI * r;
  const pct = score === null || score === undefined ? 0 : Math.max(0, Math.min(100, score)) / 100;
  return (
    <div className="relative inline-flex items-center justify-center" style={{ width: size, height: size }} title={`${label}: ${score ?? "n/a"}`}>
      <svg width={size} height={size} className="-rotate-90">
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" strokeWidth="8" className="stroke-slate-200 dark:stroke-slate-800" />
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" strokeWidth="8" strokeLinecap="round" stroke={scoreColor(score)} strokeDasharray={c} strokeDashoffset={c * (1 - pct)} />
      </svg>
      <div className="absolute text-center">
        <div className="text-xl font-semibold tabular-nums text-slate-900 dark:text-slate-50">{score === null || score === undefined ? "–" : Math.round(score)}</div>
        <div className="text-[10px] uppercase tracking-wide text-slate-500">{label}</div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ tabs / modal */
export function Tabs<T extends string>({ tabs, value, onChange }: { tabs: { id: T; label: string; count?: number | null }[]; value: T; onChange: (id: T) => void }) {
  return (
    <div className="mb-3 flex gap-1 overflow-x-auto overflow-y-hidden border-b border-slate-200 [scrollbar-width:none] dark:border-slate-800 [&::-webkit-scrollbar]:hidden" role="tablist">
      {tabs.map((t) => (
        <button key={t.id} role="tab" aria-selected={value === t.id} onClick={() => onChange(t.id)}
          className={clsx("-mb-px flex items-center gap-1.5 whitespace-nowrap border-b-2 px-3 py-2 text-sm font-medium transition-colors duration-150",
            value === t.id ? "border-brand-600 text-brand-700 dark:border-brand-400 dark:text-brand-300"
              : "border-transparent text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-slate-200")}>
          {t.label}
          {t.count !== undefined && t.count !== null && <span className="rounded-full bg-slate-100 px-1.5 text-xs text-slate-600 dark:bg-slate-800 dark:text-slate-300">{t.count}</span>}
        </button>
      ))}
    </div>
  );
}

export function Modal({ open, onClose, title, children, wide, footer }: { open: boolean; onClose: () => void; title: string; children: ReactNode; wide?: boolean; footer?: ReactNode }) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-slate-900/50 p-4 backdrop-blur-sm sm:p-8" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div role="dialog" aria-modal="true" aria-label={title} className={clsx("w-full animate-fade-in rounded-xl border border-slate-200 bg-white shadow-xl dark:border-slate-700 dark:bg-slate-900", wide ? "max-w-4xl" : "max-w-lg")}>
        <header className="flex items-center justify-between border-b border-slate-100 px-4 py-3 dark:border-slate-800">
          <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">{title}</h2>
          <button onClick={onClose} aria-label="Close" className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700 dark:hover:bg-slate-800"><X className="h-4 w-4" /></button>
        </header>
        <div className="max-h-[75vh] overflow-y-auto p-4">{children}</div>
        {footer && <footer className="flex justify-end gap-2 border-t border-slate-100 px-4 py-3 dark:border-slate-800">{footer}</footer>}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ table */
export interface Column<T> {
  key: string;
  header: ReactNode;
  render: (row: T) => ReactNode;
  align?: "left" | "right" | "center";
  sortKey?: string; // server-side sort key; makes the header clickable
  width?: string;
  tooltip?: string;
}

export function DataTable<T>({ columns, rows, rowKey, onRowClick, sort, order, onSort, empty, dense }: {
  columns: Column<T>[]; rows: T[]; rowKey: (row: T, index: number) => string | number; onRowClick?: (row: T) => void;
  sort?: string; order?: "asc" | "desc"; onSort?: (key: string) => void; empty?: ReactNode; dense?: boolean;
}) {
  if (!rows.length) return <>{empty ?? <EmptyState title="Nothing to show" description="No rows match the current filters." />}</>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-max border-collapse text-left text-sm">
        <thead>
          <tr className="border-b border-slate-200 bg-slate-50/80 text-xs uppercase tracking-wide text-slate-500 dark:border-slate-800 dark:bg-slate-800/40 dark:text-slate-400">
            {columns.map((c) => (
              <th key={c.key} style={{ width: c.width }} className={clsx("px-3 py-1.5 text-[11px] font-medium", c.align === "right" && "text-right", c.align === "center" && "text-center")}>
                <span className="inline-flex items-center gap-1">
                  {c.sortKey && onSort ? (
                    <button className="inline-flex items-center gap-1 uppercase hover:text-slate-800 dark:hover:text-slate-200" onClick={() => onSort(c.sortKey!)}>
                      {c.header}{sort === c.sortKey && <span aria-hidden>{order === "desc" ? "↓" : "↑"}</span>}
                    </button>
                  ) : c.header}
                  {c.tooltip && <Tooltip text={c.tooltip} />}
                </span>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={rowKey(row, i)} onClick={onRowClick ? () => onRowClick(row) : undefined}
              className={clsx("border-b border-slate-100 transition-colors last:border-0 hover:bg-slate-50/60 dark:border-slate-800/70 dark:hover:bg-slate-800/30", onRowClick && "cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-800/50")}>
              {columns.map((c) => (
                <td key={c.key} className={clsx("px-3 align-top text-slate-700 dark:text-slate-300", dense ? "py-1" : "py-2", c.align === "right" && "text-right tabular-nums", c.align === "center" && "text-center")}>
                  {c.render(row)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Pagination({ page, perPage, total, onPage }: { page: number; perPage: number; total: number; onPage: (p: number) => void }) {
  const pages = Math.max(1, Math.ceil(total / perPage));
  if (total <= perPage) return <div className="px-3 py-2 text-xs text-slate-500 dark:text-slate-400">{total.toLocaleString()} row{total === 1 ? "" : "s"}</div>;
  return (
    <div className="flex items-center justify-between gap-3 px-3 py-2 text-xs text-slate-500 dark:text-slate-400">
      <span>{((page - 1) * perPage + 1).toLocaleString()}–{Math.min(page * perPage, total).toLocaleString()} of {total.toLocaleString()}</span>
      <div className="flex items-center gap-1">
        <Button size="sm" variant="ghost" disabled={page <= 1} onClick={() => onPage(page - 1)} aria-label="Previous page"><ChevronLeft className="h-4 w-4" /></Button>
        <span className="tabular-nums">Page {page} / {pages}</span>
        <Button size="sm" variant="ghost" disabled={page >= pages} onClick={() => onPage(page + 1)} aria-label="Next page"><ChevronRight className="h-4 w-4" /></Button>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ misc */
/** Crawled pages control these strings: only http(s) URLs may become links ("javascript:" and "data:" must not). */
export const isHttpUrl = (s: string) => /^https?:\/\//i.test(s.trim());

export function Url({ href, label, className }: { href: string; label?: string; className?: string }) {
  if (!isHttpUrl(href)) {
    return <span title={href} className={clsx("break-all text-slate-700 dark:text-slate-300", className)}>{label ?? href}</span>;
  }
  return (
    <a href={href} target="_blank" rel="noopener noreferrer nofollow" onClick={(e) => e.stopPropagation()} title={href}
      className={clsx("break-all text-brand-700 hover:underline dark:text-brand-300", className)}>{label ?? href}</a>
  );
}

/** Export button with a format menu. `formats` maps a label to the download request. */
export function ExportMenu({ formats, label = "Export" }: { formats: { label: string; path: string; query?: Record<string, any> }[]; label?: string }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const close = (e: MouseEvent) => ref.current && !ref.current.contains(e.target as Node) && setOpen(false);
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);
  const run = async (f: { path: string; query?: Record<string, any> }) => {
    setOpen(false);
    setBusy(true);
    setError(null);
    try {
      await api.download(f.path, f.query);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="relative" ref={ref}>
      <Button icon={<Download className="h-4 w-4" />} loading={busy} onClick={() => (formats.length === 1 ? run(formats[0]) : setOpen((o) => !o))} aria-haspopup="menu" aria-expanded={open}>{label}</Button>
      {open && (
        <div role="menu" className="absolute right-0 z-40 mt-1 w-52 overflow-hidden rounded-lg border border-slate-200 bg-white py-1 shadow-lg dark:border-slate-700 dark:bg-slate-900">
          {formats.map((f) => (
            <button key={f.label} role="menuitem" onClick={() => run(f)} className="block w-full px-3 py-2 text-left text-sm text-slate-700 hover:bg-slate-50 dark:text-slate-200 dark:hover:bg-slate-800">{f.label}</button>
          ))}
        </div>
      )}
      {error && <div className="absolute right-0 z-40 mt-1 w-64 rounded-md bg-red-600 px-2 py-1.5 text-xs text-white shadow">{error}</div>}
    </div>
  );
}

export function KeyValue({ items }: { items: [ReactNode, ReactNode][] }) {
  return (
    <dl className="divide-y divide-slate-100 text-sm dark:divide-slate-800">
      {items.map(([k, v], i) => (
        <div key={i} className="grid grid-cols-3 gap-3 py-1.5">
          <dt className="text-slate-500 dark:text-slate-400">{k}</dt>
          <dd className="col-span-2 break-words text-slate-800 dark:text-slate-200">{v ?? "–"}</dd>
        </div>
      ))}
    </dl>
  );
}

export function FileButton({ onFile, label = "Import CSV", accept = ".csv,.tsv,.txt", loading }: { onFile: (f: File) => void; label?: string; accept?: string; loading?: boolean }) {
  const ref = useRef<HTMLInputElement>(null);
  return (
    <>
      <input ref={ref} type="file" accept={accept} hidden onChange={(e) => { const f = e.target.files?.[0]; if (f) onFile(f); e.target.value = ""; }} />
      <Button loading={loading} onClick={() => ref.current?.click()}>{label}</Button>
    </>
  );
}

/** Shown by site-scoped pages when no site exists or no crawl has completed yet. */
export function NeedsCrawl({ hasSite, running }: { hasSite: boolean; running?: boolean }) {
  return (
    <Card>
      <EmptyState
        title={!hasSite ? "Add a website first" : running ? "Crawl in progress" : "No completed crawl yet"}
        description={!hasSite ? "Add a site under Websites, then run a crawl to populate this view."
          : running ? "This view fills in automatically when the running crawl finishes." : "Start a crawl from the Crawler page to populate this view."}
        action={<a href={hasSite ? "/crawler" : "/sites"} className="text-sm font-medium text-brand-700 hover:underline dark:text-brand-300">{hasSite ? "Go to Crawler" : "Go to Websites"}</a>}
      />
    </Card>
  );
}

const STRIP_COLS: Record<number, string> = { 1: "sm:grid-cols-1", 2: "sm:grid-cols-2", 3: "sm:grid-cols-3", 4: "sm:grid-cols-4", 5: "sm:grid-cols-4 lg:grid-cols-5",
  6: "sm:grid-cols-3 lg:grid-cols-6", 7: "sm:grid-cols-4 lg:grid-cols-7", 8: "sm:grid-cols-4 lg:grid-cols-8" };

/** Many small figures in one bordered strip: the compact alternative to a wall of Stat cards. */
export function StatStrip({ items, className }: { items: { label: string; value: ReactNode; tooltip?: string; tone?: "good" | "warn" | "bad" }[]; className?: string }) {
  return (
    <dl className={clsx("grid min-w-0 grid-cols-2 gap-px overflow-hidden rounded-lg border border-slate-200 bg-slate-200 dark:border-slate-800 dark:bg-slate-800",
      "max-sm:[&>*:last-child:nth-child(odd)]:col-span-2", // no empty cell on phones
      items.length > 8 ? "sm:grid-cols-4 lg:grid-cols-6" : STRIP_COLS[items.length] ?? "", className)}>
      {items.map((it) => (
        <div key={it.label} className="bg-white px-3 py-1.5 dark:bg-slate-900">
          <dt className="flex items-center gap-1 truncate text-[11px] text-slate-500 dark:text-slate-400">{it.label}{it.tooltip && <Tooltip text={it.tooltip} />}</dt>
          <dd className={clsx("text-base font-semibold tabular-nums", it.tone === "good" ? "text-emerald-600 dark:text-emerald-400" : it.tone === "warn" ? "text-amber-600 dark:text-amber-400"
            : it.tone === "bad" ? "text-red-600 dark:text-red-400" : "text-slate-900 dark:text-slate-100")}>{it.value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** First `max` labels as badges, then "+N" carrying the rest in its tooltip. Keeps table rows one or two lines tall. */
export function BadgeList({ items, max = 5, tone = "gray", extra, label = (s) => s }: { items: string[]; max?: number; tone?: string; extra?: ReactNode; label?: (s: string) => string }) {
  const [open, setOpen] = useState(false);
  const shown = open ? items : items.slice(0, max);
  const rest = items.length - max;
  return (
    <div className="flex max-w-sm flex-wrap gap-1">
      {shown.map((t, i) => <Badge key={`${i}-${t}`} tone={tone} title={label(t) !== t ? t : undefined}>{label(t)}</Badge>)}
      {extra}
      {rest > 0 && (
        <button type="button" title={open ? "Show fewer" : items.slice(max).map(label).join(", ")} aria-expanded={open}
          onClick={(e) => { e.stopPropagation(); setOpen((v) => !v); }}
          className="rounded-md bg-slate-100 px-1.5 py-0.5 text-xs font-medium text-slate-600 hover:bg-slate-200 dark:bg-slate-800 dark:text-slate-300">{open ? "less" : `+${rest}`}</button>
      )}
    </div>
  );
}

/** Collapsible block for secondary detail (explanations, setup help, full AI text). Closed by default. */
export function Details({ summary, children, defaultOpen, className }: { summary: ReactNode; children: ReactNode; defaultOpen?: boolean; className?: string }) {
  return (
    <details open={defaultOpen} className={clsx("group text-sm", className)}>
      <summary className="flex cursor-pointer list-none items-center gap-1 text-xs font-medium text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-slate-200 [&::-webkit-details-marker]:hidden">
        <ChevronDown className="h-3.5 w-3.5 -rotate-90 transition group-open:rotate-0" />{summary}
      </summary>
      <div className="mt-2">{children}</div>
    </details>
  );
}

/** Shows the first `limit` items and a "Show all" toggle; nothing is removed, only folded. */
export function useShowMore<T>(items: T[], limit: number) {
  const [all, setAll] = useState(false);
  const visible = all || items.length <= limit ? items : items.slice(0, limit);
  const toggle = items.length > limit ? (
    <button type="button" onClick={() => setAll((v) => !v)} className="px-3 py-2 text-xs font-medium text-brand-700 hover:underline dark:text-brand-300">
      {all ? "Show fewer" : `Show all ${items.length.toLocaleString()}`}
    </button>
  ) : null;
  return { visible, toggle };
}

/** AI-written text, rendered as safe Markdown (no HTML execution); long output is folded with "Show full text"; nothing is cut from the DOM. */
export function AiText({ text, className, mono }: { text: string; className?: string; mono?: boolean }) {
  const [open, setOpen] = useState(false);
  const long = text.length > 600 || text.split("\n").length > 10;
  return (
    <div className={className}>
      <div className={clsx("prose-ai break-words text-sm text-slate-700 dark:text-slate-300", mono ? "whitespace-pre-wrap font-mono text-xs" : "", long && !open && "max-h-44 overflow-hidden [mask-image:linear-gradient(to_bottom,black_70%,transparent)]")}>
        {mono ? text : renderMarkdown(text)}</div>
      {long && <button type="button" onClick={() => setOpen((v) => !v)} className="mt-1 text-xs font-medium text-brand-700 hover:underline dark:text-brand-300">{open ? "Show less" : "Show full text"}</button>}
    </div>
  );
}

/** Long text (AI output, explanations) clamped to a few lines with a More/Less toggle. */
export function ClampText({ children, lines = 3, className }: { children: ReactNode; lines?: 2 | 3 | 4; className?: string }) {
  const [open, setOpen] = useState(false);
  const clamp = { 2: "line-clamp-2", 3: "line-clamp-3", 4: "line-clamp-4" }[lines];
  return (
    <div className={className}>
      <div className={clsx(!open && clamp)}>{children}</div>
      <button type="button" onClick={() => setOpen((v) => !v)} className="mt-0.5 text-xs font-medium text-brand-700 hover:underline dark:text-brand-300">{open ? "Less" : "More"}</button>
    </div>
  );
}

/** Categorical chart palette in fixed order (indigo, teal, amber, pink, sky, lime), validated for colour-blind separation and
 *  contrast on the white card surface; `chartColorsDark` is the same order stepped for the slate-900 dark surface. Red is
 *  reserved for negative trends and critical status and is never a series colour. */
export const chartColors = ["#4f46e5", "#0d9488", "#d97706", "#db2777", "#0284c7", "#65a30d", "#64748b"];
export const chartColorsDark = ["#6366f1", "#0d9488", "#d97706", "#ec4899", "#0ea5e9", "#65a30d", "#94a3b8"];
/** Semantic chart colours: primary metric, positive, warning, negative. */
export const chartSemantic = { primary: "#4f46e5", positive: "#0d9488", warning: "#d97706", negative: "#dc2626", muted: "#94a3b8" } as const;

/* ------------------------------------------------------------------ metric cards and comparisons */
/** Change versus the previous period. `goodWhen` says which direction is an improvement (position: lower is better).
 *  Renders nothing misleading: no previous value means "No previous-period data", not a 0 % change. */
export function Delta({ now, before, goodWhen = "up", format = "percent", className }: {
  now: number | null | undefined; before: number | null | undefined; goodWhen?: "up" | "down"; format?: "percent" | "points" | "absolute"; className?: string;
}) {
  if (now === null || now === undefined || before === null || before === undefined) return <span className={clsx("text-xs text-slate-400", className)}>No previous-period data</span>;
  const diff = now - before;
  if (format === "percent" && before === 0) return <span className={clsx("text-xs text-slate-400", className)}>{now === 0 ? "No change" : "New this period"}</span>;
  const flat = Math.abs(diff) < 1e-9;
  const better = goodWhen === "up" ? diff > 0 : diff < 0;
  const text = format === "percent" ? `${diff > 0 ? "+" : ""}${((diff / Math.abs(before)) * 100).toFixed(1)}%`
    : format === "points" ? `${diff > 0 ? "+" : ""}${(diff * 100).toFixed(2)} pp` : `${diff > 0 ? "+" : ""}${Number(diff.toFixed(1)).toLocaleString()}`;
  const Icon = flat ? Minus : diff > 0 ? ArrowUpRight : ArrowDownRight;
  return (
    <span className={clsx("inline-flex items-center gap-0.5 text-xs font-medium tabular-nums",
      flat ? "text-slate-500 dark:text-slate-400" : better ? "text-accent-700 dark:text-accent-400" : "text-red-600 dark:text-red-400", className)}
      title={`Previous period: ${Number(before.toFixed(4)).toLocaleString()}`}>
      <Icon className="h-3.5 w-3.5" aria-hidden />{flat ? "No change" : text}
      <span className="sr-only">{flat ? "" : better ? " (improvement)" : " (decline)"}</span>
    </span>
  );
}

/** Headline figure with optional icon, comparison, footnote and a small chart slot. Missing values must be passed as
 *  null so the card shows "Not available" instead of a zero. */
export function MetricCard({ label, value, icon, delta, hint, tooltip, tone, chart, to, unavailable = "Not available", className }: {
  label: string; value: ReactNode | null | undefined; icon?: ReactNode; delta?: ReactNode; hint?: ReactNode; tooltip?: string;
  tone?: "good" | "warn" | "bad"; chart?: ReactNode; to?: string; unavailable?: string; className?: string;
}) {
  const missing = value === null || value === undefined || value === "";
  const body = (
    <>
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 items-center gap-1 text-xs font-medium leading-snug text-slate-500 dark:text-slate-400">
          <span className="line-clamp-2">{label}</span>{tooltip && <Tooltip text={tooltip} />}
        </div>
        {icon && <span className="shrink-0 rounded-md bg-slate-100 p-1.5 text-slate-500 dark:bg-slate-800 dark:text-slate-400 [&>svg]:h-3.5 [&>svg]:w-3.5">{icon}</span>}
      </div>
      <div className={clsx("mt-1.5 font-semibold leading-tight tracking-tight tabular-nums", missing ? "text-base text-slate-400 dark:text-slate-500" : "text-[26px]",
        !missing && (tone === "good" ? "text-accent-700 dark:text-accent-400" : tone === "warn" ? "text-amber-600 dark:text-amber-400" : tone === "bad" ? "text-red-600 dark:text-red-400" : "text-ink dark:text-slate-50"))}>
        {missing ? unavailable : value}
      </div>
      {(delta || hint) && <div className="mt-1 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-slate-500 dark:text-slate-400">{delta}{hint && <span className="line-clamp-2">{hint}</span>}</div>}
      {chart && <div className="mt-2 h-10">{chart}</div>}
    </>
  );
  const cls = clsx("block min-w-0 rounded-xl border border-slate-200/90 bg-white px-4 py-3.5 shadow-card dark:border-slate-800 dark:bg-slate-900", to && "transition hover:border-brand-300 hover:shadow-raised dark:hover:border-brand-700", className);
  return to ? <Link to={to} className={cls}>{body}</Link> : <div className={cls}>{body}</div>;
}

/** Thin coloured bar at the start of a card or row, plus a text label, so priority is never shown by colour alone. */
export const PRIORITY_STYLE: Record<string, { bar: string; text: string; label: string }> = {
  critical: { bar: "bg-red-600", text: "text-red-700 dark:text-red-400", label: "Critical" },
  high: { bar: "bg-orange-500", text: "text-orange-700 dark:text-orange-400", label: "High" },
  medium: { bar: "bg-amber-400", text: "text-amber-700 dark:text-amber-400", label: "Medium" },
  low: { bar: "bg-slate-300 dark:bg-slate-600", text: "text-slate-600 dark:text-slate-400", label: "Low" },
};

export function PriorityIndicator({ priority, className }: { priority: string; className?: string }) {
  const p = PRIORITY_STYLE[priority] ?? PRIORITY_STYLE.low;
  const level = { critical: 4, high: 3, medium: 2, low: 1 }[priority] ?? 1;
  return (
    <span className={clsx("inline-flex items-center gap-1.5 text-xs font-semibold", p.text, className)} title={`${p.label} priority`}>
      <span className="flex items-end gap-px" aria-hidden>
        {[1, 2, 3, 4].map((i) => <span key={i} className={clsx("w-1 rounded-sm", i <= level ? p.bar : "bg-slate-200 dark:bg-slate-700")} style={{ height: 4 + i * 2 }} />)}
      </span>
      {p.label}
    </span>
  );
}

/* ------------------------------------------------------------------ loading skeletons */
export function Skeleton({ className }: { className?: string }) {
  return <div className={clsx("skeleton", className ?? "h-4 w-full")} aria-hidden />;
}

export function SkeletonCards({ count = 4, className }: { count?: number; className?: string }) {
  return (
    <div className={clsx("grid grid-cols-2 gap-3 lg:grid-cols-4", className)} role="status" aria-label="Loading">
      {Array.from({ length: count }, (_, i) => (
        <div key={i} className="rounded-xl border border-slate-200/90 bg-white p-4 shadow-card dark:border-slate-800 dark:bg-slate-900">
          <Skeleton className="h-3 w-24" /><Skeleton className="mt-3 h-7 w-20" /><Skeleton className="mt-2 h-3 w-32" />
        </div>
      ))}
    </div>
  );
}

export function SkeletonRows({ rows = 5 }: { rows?: number }) {
  return (
    <div className="space-y-2.5 p-4" role="status" aria-label="Loading">
      {Array.from({ length: rows }, (_, i) => <Skeleton key={i} className={clsx("h-4", i % 3 === 2 ? "w-2/3" : "w-full")} />)}
    </div>
  );
}

/* ------------------------------------------------------------------ filters */
/** One row of filters above a list or chart; wraps on small screens. */
export function FilterBar({ children, className, onReset, active }: { children: ReactNode; className?: string; onReset?: () => void; active?: boolean }) {
  return (
    <div className={clsx("flex flex-wrap items-center gap-2", className)} role="group" aria-label="Filters">
      {children}
      {onReset && active && <Button size="sm" variant="ghost" onClick={onReset} icon={<X className="h-3.5 w-3.5" />}>Clear filters</Button>}
    </div>
  );
}

/** Mutually exclusive options shown as a compact button group (date ranges, device, view mode). */
export function SegmentedControl<T extends string>({ options, value, onChange, label, size = "sm" }: {
  options: { id: T; label: string; title?: string }[]; value: T; onChange: (v: T) => void; label: string; size?: "sm" | "md";
}) {
  return (
    <div role="radiogroup" aria-label={label} className="inline-flex max-w-full overflow-x-auto rounded-lg border border-slate-200 bg-slate-100/70 p-0.5 dark:border-slate-700 dark:bg-slate-800/60">
      {options.map((o) => (
        <button key={o.id} type="button" role="radio" aria-checked={value === o.id} title={o.title} onClick={() => onChange(o.id)}
          className={clsx("whitespace-nowrap rounded-md font-medium transition-colors duration-150", size === "sm" ? "px-2.5 py-1 text-xs" : "px-3 py-1.5 text-sm",
            value === o.id ? "bg-white text-ink shadow-sm dark:bg-slate-900 dark:text-slate-50" : "text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-slate-200")}>
          {o.label}
        </button>
      ))}
    </div>
  );
}

/* ------------------------------------------------------------------ drawer & confirmation */
/** Side panel for detail views; keeps the list visible behind it on wide screens. Closes on Escape and backdrop click. */
export function Drawer({ open, onClose, title, subtitle, children, footer, width = "max-w-2xl" }: {
  open: boolean; onClose: () => void; title: string; subtitle?: ReactNode; children: ReactNode; footer?: ReactNode; width?: string;
}) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => { window.removeEventListener("keydown", onKey); document.body.style.overflow = prev; };
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-slate-900/40 backdrop-blur-[2px]" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div role="dialog" aria-modal="true" aria-label={title} className={clsx("flex h-full w-full animate-slide-in-right flex-col border-l border-slate-200 bg-white shadow-2xl dark:border-slate-800 dark:bg-slate-900", width)}>
        <header className="flex items-start justify-between gap-3 border-b border-slate-100 px-5 py-4 dark:border-slate-800">
          <div className="min-w-0">
            <h2 className="text-base font-semibold leading-snug text-ink dark:text-slate-50">{title}</h2>
            {subtitle && <div className="mt-1 text-xs text-slate-500 dark:text-slate-400">{subtitle}</div>}
          </div>
          <button onClick={onClose} aria-label="Close" className="rounded-md p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200"><X className="h-4 w-4" /></button>
        </header>
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">{children}</div>
        {footer && <footer className="flex flex-wrap justify-end gap-2 border-t border-slate-100 px-5 py-3 dark:border-slate-800">{footer}</footer>}
      </div>
    </div>
  );
}

export function ConfirmDialog({ open, title, message, confirmLabel = "Confirm", danger, loading, onConfirm, onCancel }: {
  open: boolean; title: string; message: ReactNode; confirmLabel?: string; danger?: boolean; loading?: boolean; onConfirm: () => void; onCancel: () => void;
}) {
  return (
    <Modal open={open} onClose={onCancel} title={title}
      footer={<><Button onClick={onCancel}>Cancel</Button><Button variant={danger ? "danger" : "primary"} loading={loading} onClick={onConfirm}>{confirmLabel}</Button></>}>
      <div className="text-sm leading-relaxed text-slate-600 dark:text-slate-300">{message}</div>
    </Modal>
  );
}

/* ------------------------------------------------------------------ toasts */
type ToastTone = "success" | "error" | "info";
interface ToastItem { id: number; tone: ToastTone; text: ReactNode }
const ToastCtx = createContext<(text: ReactNode, tone?: ToastTone) => void>(() => {});

/** Short confirmations of completed actions ("Copied", "Saved"). Errors that need attention stay inline as ErrorBox. */
export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const seq = useRef(0);
  const push = useCallback((text: ReactNode, tone: ToastTone = "success") => {
    const id = ++seq.current;
    setItems((xs) => [...xs.slice(-3), { id, tone, text }]);
    setTimeout(() => setItems((xs) => xs.filter((x) => x.id !== id)), tone === "error" ? 7000 : 3500);
  }, []);
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div className="pointer-events-none fixed bottom-4 right-4 z-[60] flex w-[min(360px,calc(100vw-2rem))] flex-col gap-2" aria-live="polite">
        {items.map((t) => (
          <div key={t.id} role={t.tone === "error" ? "alert" : "status"} className="pointer-events-auto flex animate-fade-in items-start gap-2 rounded-lg border border-slate-200 bg-white px-3 py-2.5 text-sm text-slate-700 shadow-raised dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100">
            {t.tone === "success" ? <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-accent-600" /> : t.tone === "error" ? <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red-600" /> : <Info className="mt-0.5 h-4 w-4 shrink-0 text-blue-600" />}
            <div className="min-w-0 flex-1 break-words">{t.text}</div>
            <button onClick={() => setItems((xs) => xs.filter((x) => x.id !== t.id))} aria-label="Dismiss" className="text-slate-400 hover:text-slate-700 dark:hover:text-slate-200"><X className="h-3.5 w-3.5" /></button>
          </div>
        ))}
      </div>
    </ToastCtx.Provider>
  );
}

export const useToast = () => useContext(ToastCtx);
