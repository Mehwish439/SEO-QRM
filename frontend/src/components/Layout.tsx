import { useQuery } from "@tanstack/react-query";
import clsx from "clsx";
import {
  Activity, BarChart3, Bell, Bot, Braces, Bug, ChevronDown, ChevronsLeft, ChevronsRight, FileSearch, FileText, FolderKanban, Gauge, History, KeyRound,
  Languages, LayoutDashboard, LineChart, Link2, ListChecks, ListTree, LogOut, MapPin, Menu, Moon, Network, PenLine, Plug, Rocket, Scale, Search,
  Settings, Sparkles, Sun, Swords, TrendingUp, UserRound, WandSparkles, X,
  Building2, Compass, Database,
} from "lucide-react";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { api } from "../lib/api";
import { useAuth, useSite, useTheme } from "../lib/context";
import { scoreColor } from "../lib/format";
import Logo from "./Logo";
import { Breadcrumbs, Select } from "./ui";
import { headlineOf } from "../lib/scoring";

export interface NavItem { to: string; label: string; icon: ReactNode; hint?: string }
const I = "h-[18px] w-[18px]";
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
    { to: "/backlinks", label: "Backlinks", icon: <Link2 className={I} /> },
    { to: "/sitemaps", label: "Sitemaps & Indexing", icon: <ListTree className={I} /> },
    { to: "/schema", label: "Schema Markup", icon: <Braces className={I} /> },
    { to: "/international", label: "International SEO", icon: <Languages className={I} /> },
    { to: "/local", label: "Local SEO", icon: <MapPin className={I} /> },
  ] },
  { section: "Optimization", items: [
    { to: "/recommendations", label: "AI Recommendations", icon: <ListChecks className={I} /> },
    { to: "/agent", label: "AI SEO Agent", icon: <Bot className={I} /> },
    { to: "/strategy", label: "SEO Strategy", icon: <Compass className={I} />, hint: "One ranked plan and keyword opportunities from your keyword research" },
    { to: "/growth", label: "Growth Plan", icon: <Rocket className={I} /> },
    { to: "/optimization", label: "AI Optimization", icon: <WandSparkles className={I} /> },
    { to: "/wordpress", label: "WordPress Automation", icon: <Plug className={I} /> },
    { to: "/content", label: "Content Optimization", icon: <PenLine className={I} /> },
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
    { to: "/plugins", label: "WordPress, Shopify & more", icon: <Plug className={I} /> },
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

const COLLAPSE_KEY = "seotk.sidebar.collapsed";

function Brand({ collapsed }: { collapsed: boolean }) {
  return (
    <Link to="/" className={clsx("flex items-center gap-2.5", collapsed ? "justify-center" : "px-1.5")} aria-label="QRM SEO Platform home">
      <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-navy-950 text-white shadow-sm ring-1 ring-inset ring-white/10 dark:bg-brand-600"><Logo className="h-[18px] w-[18px]" /></span>
      {!collapsed && (
        <span className="min-w-0 leading-tight">
          <span className="block truncate text-sm font-semibold tracking-tight text-ink dark:text-slate-50">QRM SEO Platform</span>
          <span className="block truncate text-[11px] text-slate-500 dark:text-slate-400">AI-powered SEO management</span>
        </span>
      )}
    </Link>
  );
}

function Sidebar({ collapsed, onToggle, mobile }: { collapsed: boolean; onToggle?: () => void; mobile?: boolean }) {
  const { pathname, hash } = useLocation();
  const [tip, setTip] = useState<{ label: string; top: number } | null>(null);
  return (
    <div className="flex h-full flex-col">
      <div className={clsx("flex h-14 shrink-0 items-center border-b border-slate-200/80 dark:border-slate-800", collapsed ? "justify-center px-2" : "px-3")}><Brand collapsed={collapsed} /></div>
      <nav className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden px-2.5 py-3" aria-label="Main" onMouseLeave={() => setTip(null)}>
        {NAV.map((group) => (
          <div key={group.section} className="mb-4 last:mb-0">
            {collapsed ? <div className="mx-auto mb-1.5 h-px w-6 bg-slate-200 dark:bg-slate-800" aria-hidden />
              : <div className="mb-1 px-2.5 text-[10.5px] font-semibold uppercase tracking-[0.08em] text-slate-400 dark:text-slate-500">{group.section}</div>}
            <ul className="space-y-0.5">
              {group.items.map((item) => {
                const active = isActive(item, pathname, hash);
                return (
                  <li key={item.to}>
                    <Link to={item.to} aria-current={active ? "page" : undefined} aria-label={collapsed ? item.label : undefined} title={!collapsed ? item.hint : undefined}
                      onMouseEnter={(e) => collapsed && setTip({ label: item.label, top: e.currentTarget.getBoundingClientRect().top + 6 })}
                      onFocus={(e) => collapsed && setTip({ label: item.label, top: e.currentTarget.getBoundingClientRect().top + 6 })} onBlur={() => setTip(null)}
                      className={clsx("group relative flex items-center gap-2.5 rounded-lg text-[13px] transition-colors duration-150",
                        collapsed ? "h-9 justify-center" : "px-2.5 py-[7px]",
                        active ? "bg-brand-50 font-medium text-brand-700 dark:bg-brand-500/15 dark:text-brand-200"
                          : "text-slate-600 hover:bg-slate-100 hover:text-ink dark:text-slate-400 dark:hover:bg-slate-800/70 dark:hover:text-slate-100")}>
                      {active && <span className="absolute inset-y-1.5 left-0 w-[3px] rounded-r-full bg-brand-600 dark:bg-brand-400" aria-hidden />}
                      <span className={clsx("shrink-0", active ? "text-brand-600 dark:text-brand-300" : "text-slate-400 group-hover:text-slate-600 dark:text-slate-500 dark:group-hover:text-slate-300")}>{item.icon}</span>
                      {!collapsed && <span className="truncate">{item.label}</span>}
                    </Link>
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
      </nav>
      {!mobile && onToggle && (
        <div className="shrink-0 border-t border-slate-200/80 p-2.5 dark:border-slate-800">
          <button onClick={onToggle} aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"} aria-expanded={!collapsed}
            className={clsx("flex w-full items-center gap-2 rounded-lg py-1.5 text-xs font-medium text-slate-500 hover:bg-slate-100 hover:text-slate-800 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-slate-200", collapsed ? "justify-center" : "px-2.5")}>
            {collapsed ? <ChevronsRight className="h-4 w-4" /> : <><ChevronsLeft className="h-4 w-4" />Collapse</>}
          </button>
        </div>
      )}
      {collapsed && tip && (
        <div role="tooltip" className="pointer-events-none fixed left-[76px] z-50 animate-fade-in whitespace-nowrap rounded-md bg-slate-900 px-2 py-1 text-xs font-medium text-white shadow-lg dark:bg-slate-700" style={{ top: tip.top }}>{tip.label}</div>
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
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);
  const initial = (user?.email ?? "?").charAt(0).toUpperCase();
  return (
    <div className="relative" ref={ref}>
      <button onClick={() => setOpen((o) => !o)} aria-haspopup="menu" aria-expanded={open} aria-label="Account menu"
        className="flex items-center gap-1.5 rounded-lg p-1 pr-1.5 text-slate-600 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800">
        <span className="flex h-7 w-7 items-center justify-center rounded-full bg-brand-100 text-xs font-semibold text-brand-700 dark:bg-brand-500/20 dark:text-brand-200">{initial}</span>
        <ChevronDown className="hidden h-3.5 w-3.5 sm:block" />
      </button>
      {open && (
        <div role="menu" className="absolute right-0 z-40 mt-1.5 w-60 animate-fade-in overflow-hidden rounded-lg border border-slate-200 bg-white py-1 shadow-raised dark:border-slate-700 dark:bg-slate-900">
          <div className="border-b border-slate-100 px-3 py-2 dark:border-slate-800">
            <div className="truncate text-sm font-medium text-ink dark:text-slate-100">{user?.email}</div>
            <div className="text-xs text-slate-500 dark:text-slate-400">{user?.is_admin ? "Administrator" : "Member"}</div>
          </div>
          <Link role="menuitem" to="/settings#account" onClick={() => setOpen(false)} className="flex items-center gap-2 px-3 py-2 text-sm text-slate-700 hover:bg-slate-50 dark:text-slate-200 dark:hover:bg-slate-800"><UserRound className="h-4 w-4" />Account settings</Link>
          <button role="menuitem" onClick={logout} className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm text-slate-700 hover:bg-slate-50 dark:text-slate-200 dark:hover:bg-slate-800"><LogOut className="h-4 w-4" />Sign out</button>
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
  const { data: alerts } = useQuery({ queryKey: ["alerts", "unread"], queryFn: () => api.get("/alerts", { unread: true, per_page: 1 }), refetchInterval: 60_000 });
  const unread = alerts?.unread ?? 0;
  const crumbs = breadcrumbsFor(location.pathname, location.hash);
  const iconBtn = "relative rounded-lg p-2 text-slate-500 transition-colors hover:bg-slate-100 hover:text-slate-800 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-slate-100";

  return (
    <div className="min-h-screen bg-slate-50 text-ink dark:bg-slate-950 dark:text-slate-100">
      <a href="#main" className="sr-only z-50 rounded-md bg-white px-3 py-2 text-sm font-medium text-brand-700 shadow focus:not-sr-only focus:fixed focus:left-3 focus:top-3">Skip to content</a>
      <aside className={clsx("fixed inset-y-0 left-0 z-30 hidden border-r border-slate-200/80 bg-white transition-[width] duration-200 dark:border-slate-800 dark:bg-slate-900 lg:block", collapsed ? "w-[68px]" : "w-64")}>
        <Sidebar collapsed={collapsed} onToggle={() => setCollapsed((c) => !c)} />
      </aside>
      {open && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div className="absolute inset-0 bg-slate-900/50 backdrop-blur-[2px]" onClick={() => setOpen(false)} />
          <aside className="absolute inset-y-0 left-0 w-72 max-w-[85vw] animate-fade-in border-r border-slate-200 bg-white shadow-xl dark:border-slate-800 dark:bg-slate-900" aria-label="Navigation menu">
            <button className="absolute right-2 top-3.5 z-10 rounded-md p-1 text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800" onClick={() => setOpen(false)} aria-label="Close menu"><X className="h-5 w-5" /></button>
            <Sidebar collapsed={false} mobile />
          </aside>
        </div>
      )}
      <div className={clsx("transition-[padding] duration-200", collapsed ? "lg:pl-[68px]" : "lg:pl-64")}>
        <header className="sticky top-0 z-20 flex h-14 items-center gap-3 border-b border-slate-200/80 bg-white/85 px-3 backdrop-blur-md dark:border-slate-800 dark:bg-slate-900/85 sm:px-5">
          <button className={clsx(iconBtn, "lg:hidden")} onClick={() => setOpen(true)} aria-label="Open menu"><Menu className="h-5 w-5" /></button>
          {crumbs.length > 0 && <Breadcrumbs items={crumbs} className="hidden xl:block" />}
          {crumbs.length > 0 && <span className="hidden h-5 w-px bg-slate-200 dark:bg-slate-700 xl:block" aria-hidden />}
          {sites.length > 0 ? (
            <div className="flex min-w-0 items-center gap-2">
              <Select aria-label="Selected website" value={site?.id ?? ""} onChange={(e) => setSiteId(Number(e.target.value))} className="h-8 max-w-[11rem] text-[13px] sm:max-w-[16rem]">
                {sites.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
              </Select>
              {site?.last_crawl && (headlineOf(site.last_crawl) !== null || site.last_crawl.health) && (
                <span className="hidden items-center gap-1.5 rounded-md bg-slate-100 px-2 py-1 text-xs text-slate-600 dark:bg-slate-800 dark:text-slate-300 md:flex"
                  title={site.last_crawl.health?.legacy ? "Legacy v1 score of the latest completed crawl (previous formula)" : "Site Health v2 of the latest completed crawl"}>
                  <span className="h-2 w-2 rounded-full" style={{ background: scoreColor(headlineOf(site.last_crawl)) }} />
                  {site.last_crawl.health?.legacy ? "Legacy v1" : "Site Health v2"}{" "}
                  <span className="font-semibold tabular-nums">{headlineOf(site.last_crawl) === null ? "Not available" : headlineOf(site.last_crawl)!.toFixed(1)}</span>
                </span>
              )}
              {site?.active_crawl && <Link to="/crawler" className="hidden items-center gap-1.5 rounded-md bg-brand-50 px-2 py-1 text-xs font-medium text-brand-700 dark:bg-brand-500/15 dark:text-brand-200 sm:inline-flex"><span className="h-1.5 w-1.5 animate-pulse rounded-full bg-brand-500" />Crawling…</Link>}
            </div>
          ) : (
            <Link to="/sites" className="text-sm font-medium text-brand-700 hover:underline dark:text-brand-300">Add your first website</Link>
          )}
          <div className="ml-auto flex items-center gap-0.5">
            <Link to="/monitoring?tab=alerts" className={iconBtn} aria-label={`Alerts (${unread} unread)`} title="Alerts">
              <Bell className="h-[18px] w-[18px]" />
              {unread > 0 && <span className="absolute right-1 top-1 flex h-4 min-w-4 items-center justify-center rounded-full bg-red-600 px-1 text-[10px] font-semibold text-white ring-2 ring-white dark:ring-slate-900">{unread > 99 ? "99+" : unread}</span>}
            </Link>
            <button onClick={toggleTheme} className={iconBtn} aria-label={dark ? "Switch to light mode" : "Switch to dark mode"} title={dark ? "Light mode" : "Dark mode"}>
              {dark ? <Sun className="h-[18px] w-[18px]" /> : <Moon className="h-[18px] w-[18px]" />}
            </button>
            <span className="mx-1 h-5 w-px bg-slate-200 dark:bg-slate-700" aria-hidden />
            <UserMenu />
          </div>
        </header>
        <main id="main" key={location.pathname} className="mx-auto max-w-[1480px] animate-fade-in overflow-x-clip px-3 py-4 sm:px-6 sm:py-6">{children}</main>
      </div>
    </div>
  );
}
