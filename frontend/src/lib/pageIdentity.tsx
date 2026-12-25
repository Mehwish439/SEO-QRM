/** Visual identity of each feature: one accent hue per area of the product, applied through `data-accent` (see index.css).
 *  Hues group related features so the user can tell at a glance where they are; status colours (green, amber, red) keep
 *  their meaning everywhere and are not affected. */
import { createContext, type ReactNode, useContext } from "react";

export type Accent = "indigo" | "blue" | "cyan" | "teal" | "violet" | "green";

const ACCENTS: [RegExp, Accent][] = [
  [/^\/$/, "indigo"],
  [/^\/profile/, "teal"],
  [/^\/(audit|crawler|pages\/|backlinks)/, "blue"],
  [/^\/(keywords|ai-keywords)/, "cyan"],
  [/^\/(serp|competitors|comparison)/, "blue"],
  [/^\/(content|recommendations|agent|optimization|page-report|ai-providers)/, "violet"],
  [/^\/(strategy|strategies|growth|internal-links)/, "teal"],
  [/^\/(search-console|pagespeed)/, "blue"],
  [/^\/(schema|international|sitemaps)/, "teal"],
  [/^\/local/, "green"],
  [/^\/(wordpress|plugins)/, "blue"],
  [/^\/(reports|monitoring|changes)/, "cyan"],
  [/^\/(settings|sites)/, "blue"],
];

export function accentFor(pathname: string): Accent {
  return ACCENTS.find(([re]) => re.test(pathname))?.[1] ?? "indigo";
}

/** The current page's sidebar icon, so the page header can repeat it in the feature's accent. */
const PageIconCtx = createContext<ReactNode>(null);
export const PageIconProvider = PageIconCtx.Provider;
export const usePageIcon = () => useContext(PageIconCtx);
