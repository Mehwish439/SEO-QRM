import { useQuery } from "@tanstack/react-query";
import clsx from "clsx";
import {
  Activity, BarChart3, Bell, Bot, Braces, Bug, ChevronDown, ChevronsLeft, ChevronsRight, FileSearch, FileText, FolderKanban, Gauge, History, KeyRound,
  Languages, LayoutDashboard, LineChart, Link2, ListChecks, ListTree, LogOut, MapPin, Menu, Moon, Network, PenLine, Plug, Rocket, Scale, Search,
  Settings, Sparkles, Sun, Swords, TrendingUp, UserRound, WandSparkles, X, ChevronRight,
  Building2, Compass, Database, Target, Unlink, Lightbulb, Send, FileUp,
} from "lucide-react";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { api } from "../lib/api";
import { useAuth, useSite, useTheme } from "../lib/context";
import { scoreColor } from "../lib/format";
import Logo from "./Logo";
import { Breadcrumbs, Select } from "./ui";
import { headlineOf } from "../lib/scoring";
import { accentFor, PageIconProvider } from "../lib/pageIdentity";

export interface NavItem { to: string; label: string; icon: ReactNode; hint?: string }
const I = "h-4 w-4";
/** Only modules that exist in the application are listed. Items with a hash open a section of a shared page. */
export const NAV: { section: string; items: NavItem[] }[] = [
  { section: "Overview", items: [
    { to: "/", label: "Dashboard", icon: <LayoutDashboard className={I} /> },
    { to: "/profile", label: "Business Profile", icon: <Building2 className={I} />, hint: "What the website says about the business: verified facts and AI assumptions" },
  ] },
  { section: "Research", items: [
    { to: "/keywords", label: "Keyword Research", icon: <KeyRound className={I} /> },
    { to: "/ai-keywords", label: "AI Keywords & Trends", icon: <TrendingUp className={I} />, hint: "AI keyword research with Google Trends interest" },
    { to: "/serp", label: "SERP Analysis", icon: <Search className={I} /> },
    { to: "/competitors", label: "Competitors", icon: <Swords className={I} /> },
    { to: "/comparison", label: "Website Comparison", icon: <Scale className={I} /> },
  ] },
  { section: "SEO Audit", items: [
    { to: "/audit", label: "Site Audit", icon: <Bug className={I} /> },
    { to: "/crawler", label: "Website Crawler", icon: <FileSearch className={I} /> },
    { to: "/pagespeed", label: "PageSpeed", icon: <Gauge className={I} /> },
    { to: "/sitemaps", label: "Sitemaps & Indexing", icon: <ListTree className={I} /> },
    { to: "/schema", label: "Schema Markup", icon: <Braces className={I} /> },
    { to: "/international", label: "International SEO", icon: <Languages className={I} /> },
    { to: "/local", label: "Local SEO", icon: <MapPin className={I} /> },
  ] },
  { section: "Backlinks", items: [
    { to: "/backlinks", label: "Backlink Overview", icon: <Link2 className={I} />, hint: "Backlink data, link prospects and outreach, each source labelled" },
    { to: "/backlinks/profile", label: "Backlink Profile", icon: <Unlink className={I} /> },
    { to: "/backlinks/gaps", label: "Competitor Gap", icon: <Swords className={I} />, hint: "Sites that appear to link to verified competitors" },
    { to: "/backlinks/opportunities", label: "Link Opportunities", icon: <Lightbulb className={I} /> },
    { to: "/backlinks/strategy", label: "AI Link Strategy", icon: <Sparkles className={I} /> },
    { to: "/backlinks/outreach", label: "Outreach Campaigns", icon: <Send className={I} />, hint: "Human-approved outreach tracking; QRM never sends messages" },
    { to: "/backlinks/sources", label: "Backlink Data Sources", icon: <Database className={I} /> },
    { to: "/backlinks/imports", label: "Import History", icon: <FileUp className={I} /> },
  ] },
  { section: "Optimization", items: [
    { to: "/recommendations", label: "AI Recommendations", icon: <ListChecks className={I} /> },
    { to: "/agent", label: "AI SEO Agent", icon: <Bot className={I} /> },
    { to: "/strategy", label: "SEO Strategy", icon: <Compass className={I} />, hint: "One ranked plan and keyword opportunities from your keyword research" },
    { to: "/growth", label: "Growth Plan", icon: <Rocket className={I} /> },
    { to: "/strategies", label: "AI Strategies", icon: <Target className={I} />, hint: "AI strategies from your evidence: review, approve, track and measure" },
    { to: "/optimization", label: "AI Optimization", icon: <WandSparkles className={I} /> },
    { to: "/wordpress", label: "WordPress Automation", icon: <Plug className={I} /> },
    { to: "/content", label: "Content Studio", icon: <PenLine className={I} /> },
    { to: "/internal-links", label: "Internal Linking", icon: <Network className={I} /> },
  ] },
  { section: "Monitoring", items: [
    { to: "/changes", label: "Change Monitoring", icon: <History className={I} /> },
    { to: "/monitoring", label: "Monitors & Alerts", icon: <Activity className={I} /> },
    { to: "/reports", label: "Reports", icon: <FileText className={I} /> },
  ] },
  { section: "Integrations", items: [
    { to: "/search-console", label: "Google Search Console", icon: <LineChart className={I} /> },
    { to: "/settings#google-analytics", label: "Google Analytics", icon: <BarChart3 className={I} /> },
    { to: "/plugins", label: "Platform Connections", icon: <Plug className={I} /> },
    { to: "/settings/data-sources", label: "Search & Trends Data Sources", icon: <Database className={I} />, hint: "Google Trends, Autocomplete, Wikipedia and custom APIs" },
    { to: "/ai-providers", label: "AI Providers", icon: <Sparkles className={I} /> },
  ] },
  { section: "Settings", items: [
    { to: "/sites", label: "Projects", icon: <FolderKanban className={I} />, hint: "Websites managed in this account" },
    { to: "/settings", label: "General Settings", icon: <Settings className={I} /> },
    { to: "/settings#account", label: "Account Settings", icon: <UserRound className={I} /> },
  ] },
];

/** Pages reached from inside a module (no sidebar entry) still get a meaningful breadcrumb. */
const CHILD_ROUTES: [RegExp, string, string][] = [
  [/^\/audit\/issues\//, "/audit", "Issue detail"],
  [/^\/pages\//, "/audit", "Page detail"],
  [/^\/page-report/, "/recommendations", "Page report"],
];

function isActive(item: NavItem, pathname: string, hash: string): boolean {
  const [path, h] = item.to.split("#");
  if (path === "/") return pathname === "/";
  if (h) return pathname === path && hash === `#${h}`;
  // a plain item is active on its own path unless a hash-specific sibling claims the current hash
  const claimed = NAV.some((g) => g.items.some((i) => i.to === `${path}${hash}` && hash));
  // nor when a more specific item matches (e.g. /settings/data-sources is not General Settings)
  const deeper = NAV.some((g) => g.items.some((i) => { const p = i.to.split("#")[0]; return p.length > path.length && p.startsWith(`${path}/`) && (pathname === p || pathname.startsWith(`${p}/`)); }));
  return (pathname === path || pathname.startsWith(`${path}/`)) && !claimed && !deeper;
}

export function breadcrumbsFor(pathname: string, hash = ""): { label: string; to?: string }[] {
  for (const [re, parent, label] of CHILD_ROUTES) if (re.test(pathname)) {
    for (const g of NAV) { const p = g.items.find((i) => i.to === parent); if (p) return [{ label: g.section }, { label: p.label, to: p.to }, { label }]; }
  }
  for (const g of NAV) for (const item of g.items) if (isActive(item, pathname, hash)) {
    return item.to === "/" ? [{ label: "Dashboard" }] : [{ label: g.section }, { label: item.label, to: item.to }];
  }
  return [];
}

/** Sidebar icon of the current page (child pages use their parent's), repeated in the page header. */
function iconFor(pathname: string, hash: string): ReactNode {
  for (const [re, parent] of CHILD_ROUTES) if (re.test(pathname)) return NAV.flatMap((g) => g.items).find((i) => i.to === parent)?.icon ?? null;
  for (const g of NAV) for (const item of g.items) if (isActive(item, pathname, hash)) return item.icon;
  return null;
}

const COLLAPSE_KEY = "seotk.sidebar.collapsed";
const GROUPS_KEY = "seotk.sidebar.closedGroups";

function Brand({ collapsed }: { collapsed: boolean }) {
  return (
    <Link to="/" className={clsx("flex min-w-0 items-center gap-2.5 rounded-lg", collapsed ? "justify-center" : "px-1")} aria-label="QRM SEO Platform home">
      <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-gradient-to-br from-brand-500 to-brand-700 text-white shadow-[0_2px_8px_-2px_rgb(79_70_229/0.6)]">
        <Logo className="h-3.5 w-3.5" />
      </span>
      {!collapsed && (
        <span className="min-w-0 leading-tight">
          <span className="block truncate text-[13px] font-semibold tracking-tight text-white">QRM SEO Platform</span>
        </span>
      )}
    </Link>
  );
}

function readClosedGroups(): string[] {
  try { return JSON.parse(localStorage.getItem(GROUPS_KEY) ?? "[]"); } catch { return []; }
}

function Sidebar({ collapsed, onToggle, mobile }: { collapsed: boolean; onToggle?: () => void; mobile?: boolean }) {
  const { pathname, hash } = useLocation();
  const [tip, setTip] = useState<{ label: string; top: number } | null>(null);
  const [closed, setClosed] = useState<string[]>(readClosedGroups);
  const toggleGroup = (section: string) => setClosed((xs) => {
    const next = xs.includes(section) ? xs.filter((x) => x !== section) : [...xs, section];
    try { localStorage.setItem(GROUPS_KEY, JSON.stringify(next)); } catch { /* private mode */ }
    return next;
  });
  return (
    <div className="flex h-full flex-col">
      <div className={clsx("flex h-12 shrink-0 items-center", collapsed ? "justify-center px-2" : "px-3")}><Brand collapsed={collapsed} /></div>
      <nav className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden px-2 pb-3 pt-1" aria-label="Main" onMouseLeave={() => setTip(null)}>
        {NAV.map((group) => {
          const hasActive = group.items.some((i) => isActive(i, pathname, hash));
          const open = collapsed || hasActive || !closed.includes(group.section);
          return (
            <div key={group.section} className="mb-3 last:mb-0">
              {collapsed ? <div className="mx-auto my-2 h-px w-5 bg-nav-line" aria-hidden />
                : (
                  <button type="button" onClick={() => toggleGroup(group.section)} aria-expanded={open} disabled={hasActive}
                    className="group/h flex w-full items-center gap-1 rounded-md px-2 pb-1 pt-0.5 text-left text-[10.5px] font-semibold uppercase tracking-[0.07em] text-nav-subtle transition-colors hover:text-nav-muted disabled:cursor-default disabled:hover:text-nav-subtle">
                    <span className="flex-1 truncate">{group.section}</span>
                    {!hasActive && <ChevronRight className={clsx("h-3 w-3 opacity-0 transition-[transform,opacity] group-hover/h:opacity-100", open && "rotate-90")} aria-hidden />}
                  </button>
                )}
              {open && (
                <ul className="space-y-px">
                  {group.items.map((item) => {
                    const active = isActive(item, pathname, hash);
                    return (
                      <li key={item.to} data-accent={accentFor(item.to.split("#")[0])}>
                        <Link to={item.to} aria-current={active ? "page" : undefined} aria-label={collapsed ? item.label : undefined} title={!collapsed ? item.hint : undefined}
                          onMouseEnter={(e) => collapsed && setTip({ label: item.label, top: e.currentTarget.getBoundingClientRect().top + 4 })}
                          onFocus={(e) => collapsed && setTip({ label: item.label, top: e.currentTarget.getBoundingClientRect().top + 4 })} onBlur={() => setTip(null)}
                          className={clsx("group relative flex items-center gap-2.5 rounded-md text-[13px] transition-colors duration-150",
                            collapsed ? "mx-auto h-8 w-8 justify-center" : "h-7 px-2",
                            active ? "bg-white/[0.09] font-medium text-white ring-1 ring-inset ring-white/[0.06]"
                              : "text-nav-muted hover:bg-white/[0.05] hover:text-nav-fg")}>
                          {active && !collapsed && <span className="absolute -left-2 top-1.5 bottom-1.5 w-[3px] rounded-r bg-tint-400" aria-hidden />}
                          <span className={clsx("shrink-0 transition-colors [&>svg]:h-[15px] [&>svg]:w-[15px]", active ? "text-tint-300" : "text-nav-subtle group-hover:text-tint-300")}>{item.icon}</span>
                          {!collapsed && <span className="truncate">{item.label}</span>}
                        </Link>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          );
        })}
      </nav>
      {!mobile && onToggle && (
        <div className="shrink-0 border-t border-nav-line p-2">
          <button onClick={onToggle} aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"} aria-expanded={!collapsed}
            className={clsx("flex h-8 w-full items-center gap-2 rounded-md text-xs font-medium text-nav-muted transition-colors hover:bg-white/[0.05] hover:text-nav-fg", collapsed ? "justify-center" : "px-2")}>
            {collapsed ? <ChevronsRight className="h-4 w-4" /> : <><ChevronsLeft className="h-4 w-4" />Collapse</>}
          </button>
        </div>
      )}
      {collapsed && tip && (
        <div role="tooltip" className="pointer-events-none fixed left-[60px] z-50 animate-fade-in whitespace-nowrap rounded-md bg-inverse px-2 py-1 text-xs font-medium text-inverse-fg shadow-overlay" style={{ top: tip.top }}>{tip.label}</div>
      )}
    </div>
  );
}

function UserMenu() {
  const { user, logout } = useAuth();
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const close = (e: MouseEvent) => ref.current && !ref.current.contains(e.target as Node) && setOpen(false);
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", close); document.removeEventListener("keydown", esc); };
  }, []);
  const initial = (user?.email ?? "?").charAt(0).toUpperCase();
  return (
    <div className="relative" ref={ref}>
      <button onClick={() => setOpen((o) => !o)} aria-haspopup="menu" aria-expanded={open} aria-label="Account menu"
        className="flex items-center gap-1 rounded-lg p-1 text-fg-muted transition-colors hover:bg-surface-3 hover:text-fg">
        <span className="flex h-6 w-6 items-center justify-center rounded-full bg-gradient-to-b from-brand-400 to-brand-600 text-[11px] font-semibold text-white">{initial}</span>
        <ChevronDown className="hidden h-3.5 w-3.5 sm:block" />
      </button>
      {open && (
        <div role="menu" className="absolute right-0 z-40 mt-1.5 w-60 animate-scale-in overflow-hidden rounded-lg border border-line bg-surface p-1 shadow-overlay">
          <div className="px-2.5 py-2">
            <div className="truncate text-[13px] font-medium text-fg">{user?.email}</div>
            <div className="text-xs text-fg-muted">{user?.is_admin ? "Administrator" : "Member"}</div>
          </div>
          <div className="my-1 h-px bg-line" />
          <Link role="menuitem" to="/settings#account" onClick={() => setOpen(false)} className="flex items-center gap-2 rounded-md px-2.5 py-1.5 text-[13px] text-fg transition-colors hover:bg-surface-3"><UserRound className="h-4 w-4 text-fg-subtle" />Account settings</Link>
          <button role="menuitem" onClick={logout} className="flex w-full items-center gap-2 rounded-md px-2.5 py-1.5 text-left text-[13px] text-fg transition-colors hover:bg-surface-3"><LogOut className="h-4 w-4 text-fg-subtle" />Sign out</button>
        </div>
      )}
    </div>
  );
}

export default function Layout({ children }: { children: ReactNode }) {
  const { sites, site, setSiteId } = useSite();
  const [dark, toggleTheme] = useTheme();
  const [open, setOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(() => { try { return localStorage.getItem(COLLAPSE_KEY) === "1"; } catch { return false; } });
  const location = useLocation();
  useEffect(() => setOpen(false), [location.pathname, location.hash]);
  useEffect(() => { try { localStorage.setItem(COLLAPSE_KEY, collapsed ? "1" : "0"); } catch { /* private mode */ } }, [collapsed]);
  useEffect(() => {
    if (!open) return;
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [open]);
  const { data: alerts } = useQuery({ queryKey: ["alerts", "unread"], queryFn: () => api.get("/alerts", { unread: true, per_page: 1 }), refetchInterval: 60_000 });
  const unread = alerts?.unread ?? 0;
  const crumbs = breadcrumbsFor(location.pathname, location.hash);
  const iconBtn = "relative flex h-8 w-8 items-center justify-center rounded-lg text-fg-muted transition-colors hover:bg-surface-3 hover:text-fg";
  const headline = site?.last_crawl ? headlineOf(site.last_crawl) : null;

  return (
    <div className="min-h-screen bg-canvas text-fg">
      <a href="#main" className="sr-only z-50 rounded-md bg-surface px-3 py-2 text-sm font-medium text-brand-700 shadow-overlay focus:not-sr-only focus:fixed focus:left-3 focus:top-3">Skip to content</a>
      <aside className={clsx("fixed inset-y-0 left-0 z-30 hidden border-r border-nav-line bg-nav transition-[width] duration-200 lg:block", collapsed ? "w-[56px]" : "w-56")}>
        <Sidebar collapsed={collapsed} onToggle={() => setCollapsed((c) => !c)} />
      </aside>
      {open && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div className="absolute inset-0 animate-fade-in bg-slate-950/40 backdrop-blur-[2px]" onClick={() => setOpen(false)} />
          <aside className="absolute inset-y-0 left-0 w-72 max-w-[85vw] animate-slide-in-right border-r border-nav-line bg-nav shadow-overlay [animation-direction:reverse]" role="dialog" aria-modal="true" aria-label="Navigation menu">
            <button className="absolute right-2 top-2 z-10 flex h-8 w-8 items-center justify-center rounded-md text-nav-muted hover:bg-white/[0.06] hover:text-white" onClick={() => setOpen(false)} aria-label="Close menu"><X className="h-4 w-4" /></button>
            <Sidebar collapsed={false} mobile />
          </aside>
        </div>
      )}
      <div data-accent={accentFor(location.pathname)} className={clsx("relative isolate transition-[padding] duration-200", collapsed ? "lg:pl-[56px]" : "lg:pl-56")}>
        {/* Soft wash of the feature's accent behind the page header: identifies the area without colouring the content. */}
        <div aria-hidden className="pointer-events-none absolute inset-x-0 top-0 -z-10 h-64 bg-gradient-to-b from-tint-100/70 via-tint-50/30 to-transparent dark:from-tint-500/[0.09] dark:via-tint-500/[0.03]" />
        <header className="sticky top-0 z-20 flex h-12 items-center gap-2 border-b border-line bg-surface/85 px-3 backdrop-blur-md supports-[backdrop-filter]:bg-surface/75 sm:px-5">
          <button className={clsx(iconBtn, "lg:hidden")} onClick={() => setOpen(true)} aria-label="Open menu"><Menu className="h-4 w-4" /></button>
          {sites.length > 0 ? (
            <div className="flex min-w-0 items-center gap-2">
              <Select aria-label="Selected website" value={site?.id ?? ""} onChange={(e) => setSiteId(Number(e.target.value))} className="h-7 max-w-[11rem] font-medium sm:max-w-[16rem]">
                {sites.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
              </Select>
              {site?.last_crawl && (headline !== null || site.last_crawl.health) && (
                <span className="hidden h-7 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-line bg-surface px-2 text-xs text-fg-muted shadow-card md:flex"
                  title={site.last_crawl.health?.legacy ? "Legacy v1 score of the latest completed crawl (previous formula)" : "Site Health v2 of the latest completed crawl"}>
                  <span className="h-1.5 w-1.5 rounded-full" style={{ background: scoreColor(headline) }} />
                  {site.last_crawl.health?.legacy ? "Legacy v1" : "Site Health v2"}{" "}
                  <span className="font-semibold tabular-nums text-fg">{headline === null ? "Not available" : headline.toFixed(1)}</span>
                </span>
              )}
              {site?.active_crawl && <Link to="/crawler" className="hidden h-7 items-center gap-1.5 rounded-lg bg-brand-50 px-2 text-xs font-medium text-brand-700 dark:bg-brand-500/15 dark:text-brand-200 sm:inline-flex"><span className="h-1.5 w-1.5 animate-pulse rounded-full bg-brand-500" />Crawling…</Link>}
            </div>
          ) : (
            <Link to="/sites" className="text-[13px] font-medium text-brand-700 hover:underline dark:text-brand-300">Add your first website</Link>
          )}
          {crumbs.length > 0 && <span className="hidden h-4 w-px bg-line xl:block" aria-hidden />}
          {crumbs.length > 0 && <Breadcrumbs items={crumbs} className="hidden min-w-0 xl:block" />}
          <div className="ml-auto flex items-center gap-0.5">
            <Link to="/monitoring?tab=alerts" className={iconBtn} aria-label={`Alerts (${unread} unread)`} title="Alerts">
              <Bell className="h-4 w-4" />
              {unread > 0 && <span className="absolute right-0.5 top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-red-600 px-1 text-[10px] font-semibold text-white ring-2 ring-surface">{unread > 99 ? "99+" : unread}</span>}
            </Link>
            <button onClick={toggleTheme} className={iconBtn} aria-label={dark ? "Switch to light mode" : "Switch to dark mode"} title={dark ? "Light mode" : "Dark mode"}>
              {dark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
            </button>
            <span className="mx-1 h-4 w-px bg-line" aria-hidden />
            <UserMenu />
          </div>
        </header>
        <main id="main" key={location.pathname} className="mx-auto max-w-[1440px] animate-fade-in overflow-x-clip px-3 py-4 sm:px-6 sm:py-5">
          <PageIconProvider value={iconFor(location.pathname, location.hash)}>{children}</PageIconProvider>
        </main>
      </div>
    </div>
  );
}
