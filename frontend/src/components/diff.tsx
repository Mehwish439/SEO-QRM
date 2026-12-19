/* Before/after comparison with the exact differences highlighted (word level). Used for recommendations and changes. */
import { ReactNode } from "react";

export type DiffPart = { text: string; kind: "same" | "removed" | "added" };

/** Word-level diff (longest common subsequence over words and whitespace). Long inputs fall back to a whole-value diff. */
export function diffWords(a: string, b: string): { before: DiffPart[]; after: DiffPart[] } {
  const x = a.split(/(\s+)/).filter((t) => t !== "");
  const y = b.split(/(\s+)/).filter((t) => t !== "");
  if (x.length * y.length > 250_000) {
    return a === b ? { before: [{ text: a, kind: "same" }], after: [{ text: b, kind: "same" }] }
      : { before: [{ text: a, kind: "removed" }], after: [{ text: b, kind: "added" }] };
  }
  const n = x.length, m = y.length;
  const L: number[][] = Array.from({ length: n + 1 }, () => new Array(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) L[i][j] = x[i] === y[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
  const before: DiffPart[] = [], after: DiffPart[] = [];
  const push = (arr: DiffPart[], text: string, kind: DiffPart["kind"]) => {
    const last = arr[arr.length - 1];
    if (last && last.kind === kind) last.text += text; else arr.push({ text, kind });
  };
  let i = 0, j = 0;
  while (i < n && j < m) {
    if (x[i] === y[j]) { push(before, x[i], "same"); push(after, y[j], "same"); i++; j++; }
    else if (L[i + 1][j] >= L[i][j + 1]) push(before, x[i++], "removed");
    else push(after, y[j++], "added");
  }
  while (i < n) push(before, x[i++], "removed");
  while (j < m) push(after, y[j++], "added");
  return { before, after };
}

function Parts({ parts }: { parts: DiffPart[] }) {
  return <>{parts.map((p, k) => p.kind === "same" ? <span key={k}>{p.text}</span>
    : p.kind === "removed" ? <del key={k} className="rounded bg-red-100 text-red-800 decoration-red-400 dark:bg-red-950/50 dark:text-red-300">{p.text}</del>
    : <ins key={k} className="rounded bg-emerald-100 text-emerald-800 no-underline dark:bg-emerald-950/50 dark:text-emerald-300">{p.text}</ins>)}</>;
}

const NA = <span className="italic text-slate-400">Not available</span>;

/** Current | Suggested table. ``rows`` lists one pair per affected item; a null suggestion says what is needed instead. */
export function BeforeAfter({ rows, suggestedLabel = "Suggested", missingSuggestion }: {
  rows: { location?: string | null; current: string | null; suggested: string | null }[]; suggestedLabel?: ReactNode; missingSuggestion?: ReactNode;
}) {
  const withLocation = rows.some((r) => r.location);
  return (
    <div className="overflow-x-auto rounded-lg border border-slate-200 dark:border-slate-700">
      <table className="w-full table-fixed text-left text-sm">
        <thead className="bg-slate-50 text-xs text-slate-500 dark:bg-slate-900 dark:text-slate-400"><tr>
          {withLocation && <th className="w-32 p-2 font-medium">Where</th>}
          <th className="p-2 font-medium">Current</th><th className="p-2 font-medium">{suggestedLabel}</th></tr></thead>
        <tbody>{rows.map((r, k) => {
          const d = r.current != null && r.suggested != null ? diffWords(r.current, r.suggested) : null;
          return (
            <tr key={k} className="border-t border-slate-100 align-top dark:border-slate-800">
              {withLocation && <td className="p-2 text-xs text-slate-500">{r.location}</td>}
              <td className="whitespace-pre-wrap break-words p-2 font-mono text-xs">{d ? <Parts parts={d.before} /> : r.current ?? NA}</td>
              <td className="whitespace-pre-wrap break-words p-2 font-mono text-xs">{d ? <Parts parts={d.after} />
                : r.suggested ?? <span className="font-sans italic text-slate-500">{missingSuggestion ?? "Not available"}</span>}</td>
            </tr>);
        })}</tbody>
      </table>
    </div>
  );
}
