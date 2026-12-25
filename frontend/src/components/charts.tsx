/** Shared chart styling and building blocks so every chart in the product looks and behaves the same.
 *  Colours come from the validated palettes in ui.tsx; values are always the backend's real figures. */
import { useEffect, useState } from "react";
import {
  Area, AreaChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip as RTooltip, XAxis, YAxis,
} from "recharts";
import { chartColors, chartColorsDark, chartSemantic } from "./ui";

export const tooltipStyle = { background: "rgb(var(--inverse))", border: "0", borderRadius: "var(--radius-md)", color: "rgb(var(--inverse-fg))", fontSize: 12, boxShadow: "var(--shadow-overlay)", padding: "6px 10px" } as const;
export const tooltipLabelStyle = { color: "rgb(var(--inverse-fg) / 0.75)", marginBottom: 2, fontWeight: 500 } as const;
export const tooltipItemStyle = { color: "rgb(var(--inverse-fg))", padding: 0 } as const;
export const axisTick = { fontSize: 11, fill: "rgb(var(--chart-axis))" } as const;
/** Spread these into <ChartTooltip /> for the shared look (theme tokens: follows light and dark mode). */
export const tooltipProps = { contentStyle: tooltipStyle, labelStyle: tooltipLabelStyle, itemStyle: tooltipItemStyle, cursor: { stroke: "rgb(var(--chart-axis))", strokeDasharray: "3 3" } } as const;

/** True while the dark theme is active; follows the class on <html>, so every chart updates when the user toggles it. */
export function useIsDark(): boolean {
  const [dark, setDark] = useState(() => typeof document !== "undefined" && document.documentElement.classList.contains("dark"));
  useEffect(() => {
    const el = document.documentElement;
    const obs = new MutationObserver(() => setDark(el.classList.contains("dark")));
    obs.observe(el, { attributes: true, attributeFilter: ["class"] });
    return () => obs.disconnect();
  }, []);
  return dark;
}

export function useChartColors(): string[] {
  return useIsDark() ? chartColorsDark : chartColors;
}

export type ValueFormat = (v: number) => string;

/** One metric over time, optionally with the previous period drawn as a muted dashed line on the same scale.
 *  Never two different measures on one chart (no dual axes). */
export function TrendChart({ data, dataKey, name, color = chartSemantic.primary, compareKey, compareName = "Previous period", height = 200,
  format = (v) => v.toLocaleString(), reversed = false, domain, area = true, xKey = "label", integer = false }: {
  data: Record<string, any>[]; dataKey: string; name: string; color?: string; compareKey?: string; compareName?: string; height?: number;
  format?: ValueFormat; reversed?: boolean; domain?: [number | "auto" | "dataMin" | "dataMax", number | "auto" | "dataMin" | "dataMax"]; area?: boolean; xKey?: string; integer?: boolean;
}) {
  const gid = `grad-${dataKey}-${color.replace("#", "")}`;
  const common = (
    <>
      <CartesianGrid strokeDasharray="3 3" vertical={false} />
      <XAxis dataKey={xKey} tick={axisTick} tickLine={false} axisLine={false} minTickGap={28} />
      <YAxis tick={axisTick} tickLine={false} axisLine={false} width={48} reversed={reversed} domain={domain ?? ["auto", "auto"]} tickFormatter={(v) => format(Number(v))} allowDecimals={!integer} />
      <RTooltip {...tooltipProps} formatter={(v: number, n: string) => [v === null || v === undefined ? "Not available" : format(Number(v)), n]} />
      {compareKey && <Legend iconType="plainline" iconSize={14} wrapperStyle={{ fontSize: 11, paddingTop: 4 }} />}
    </>
  );
  return (
    <div style={{ height }} role="img" aria-label={`${name} over time`}>
      <ResponsiveContainer width="100%" height="100%">
        {area ? (
          <AreaChart data={data} margin={{ top: 6, right: 8, bottom: 0, left: 0 }}>
            <defs>
              <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={color} stopOpacity={0.18} /><stop offset="100%" stopColor={color} stopOpacity={0} />
              </linearGradient>
            </defs>
            {common}
            {compareKey && <Area type="monotone" dataKey={compareKey} name={compareName} stroke={chartSemantic.muted} strokeDasharray="4 3" strokeWidth={1.5} fill="none" dot={false} isAnimationActive={false} connectNulls />}
            <Area type="monotone" dataKey={dataKey} name={name} stroke={color} strokeWidth={2} fill={`url(#${gid})`} dot={false} activeDot={{ r: 4, strokeWidth: 2 }} isAnimationActive={false} connectNulls />
          </AreaChart>
        ) : (
          <LineChart data={data} margin={{ top: 6, right: 8, bottom: 0, left: 0 }}>
            {common}
            {compareKey && <Line type="monotone" dataKey={compareKey} name={compareName} stroke={chartSemantic.muted} strokeDasharray="4 3" strokeWidth={1.5} dot={false} isAnimationActive={false} connectNulls />}
            <Line type="monotone" dataKey={dataKey} name={name} stroke={color} strokeWidth={2} dot={data.length < 20 ? { r: 3 } : false} activeDot={{ r: 4 }} isAnimationActive={false} connectNulls />
          </LineChart>
        )}
      </ResponsiveContainer>
    </div>
  );
}

/** Tiny trend line for metric cards and table cells; no axes, values in the tooltip only via the parent's label. */
export function Sparkline({ data, dataKey, color = chartSemantic.primary, height = 40, label }: { data: Record<string, any>[]; dataKey: string; color?: string; height?: number; label?: string }) {
  if (data.filter((d) => typeof d[dataKey] === "number").length < 2) return null;
  return (
    <div style={{ height }} role="img" aria-label={label ?? "Trend"}>
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ top: 2, right: 2, bottom: 2, left: 2 }}>
          <Line type="monotone" dataKey={dataKey} stroke={color} strokeWidth={1.75} dot={false} isAnimationActive={false} connectNulls />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
