/* Safe Markdown for AI output: headings, paragraphs, bold/italic/code, lists, tables, quotes, rules, fenced code and http(s) links.
   Builds React elements only (no innerHTML), so HTML in AI text is never executed: stray tags are removed, <br> becomes a line
   break, entities are decoded, and backslash escapes (\*, \|, \#) are undone. Malformed input degrades to plain paragraphs. */
import { Fragment, ReactNode } from "react";

const ENTITIES: Record<string, string> = { "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": "\"", "&#39;": "'", "&apos;": "'", "&nbsp;": " " };

/** Text cleanup outside code blocks: HTML tags, entities, markdown escapes. */
export function cleanAiText(s: string): string {
  return s.replace(/<(script|style)\b[^>]*>[\s\S]*?<\/\1\s*>/gi, "").replace(/<br\s*\/?>/gi, "\n").replace(/<\/(p|div|li|h[1-6]|tr)>/gi, "\n")
    .replace(/<\/?[a-z][^>\n]{0,200}>/gi, "").replace(/&(amp|lt|gt|quot|#39|apos|nbsp);/g, (m) => ENTITIES[m] ?? m)
    .replace(/\\([*_#|`[\]()>\-+.!~])/g, (_m, c: string) => String.fromCharCode(0xe000 + c.charCodeAt(0)));  // escaped: kept literal
}

/** Escaped characters are held as private-use code points while parsing and turned back into the plain character at the end. */
const restore = (s: string) => s.replace(/[\ue000-\ue0ff]/g, (c) => String.fromCharCode(c.charCodeAt(0) - 0xe000));

const INLINE = /(\*\*[^*\n]+\*\*|__[^_\n]+__|`[^`\n]+`|\[[^\]\n]+\]\((?:[^()\s]|\([^()\s]*\))+\)|(?<![\w*])\*[^*\s][^*\n]*\*(?![\w*])|(?<![\w])_[^_\s][^_\n]*_(?![\w]))/g;

export function inline(text: string, key = ""): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0, i = 0;
  for (const m of text.matchAll(INLINE)) {
    const t = m[0], at = m.index ?? 0;
    if (at > last) out.push(restore(text.slice(last, at)));
    const k = `${key}-${i++}`;
    if (t.startsWith("**") || t.startsWith("__")) out.push(<strong key={k}>{inline(t.slice(2, -2), k)}</strong>);
    else if (t.startsWith("`")) out.push(<code key={k} className="rounded bg-slate-100 px-1 font-mono text-[0.85em] dark:bg-slate-800">{restore(t.slice(1, -1))}</code>);
    else if (t.startsWith("[")) {
      const lm = /^\[([^\]]+)\]\(((?:[^()\s]|\([^()\s]*\))+)\)$/.exec(t);
      const href = lm?.[2] ?? "";
      out.push(/^https?:\/\//i.test(href)
        ? <a key={k} href={href} target="_blank" rel="noreferrer noopener" className="text-brand-700 underline dark:text-brand-300">{restore(lm?.[1] ?? "")}</a>
        : <Fragment key={k}>{restore(lm?.[1] ?? t)}</Fragment>);
    } else out.push(<em key={k}>{inline(t.slice(1, -1), k)}</em>);
    last = at + t.length;
  }
  if (last < text.length) out.push(restore(text.slice(last)));
  return out;
}

const cells = (line: string) => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
const isSep = (line: string) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line);
const LIST = /^\s*(?:[-*+•]|\d+[.)])\s+/;

/** Parse Markdown into React blocks. Exported for tests. */
export function renderMarkdown(src: string): ReactNode[] {
  const lines = (src || "").replace(/\r\n?/g, "\n").split("\n");
  const blocks: ReactNode[] = [];
  let para: string[] = [];
  const flush = () => {
    if (para.length) blocks.push(<p key={`p${blocks.length}`} className="my-1.5">{para.map((l, j) => <Fragment key={j}>{j > 0 && <br />}{inline(l, `p${blocks.length}-${j}`)}</Fragment>)}</p>);
    para = [];
  };
  let i = 0;
  while (i < lines.length) {
    const raw = lines[i];
    if (/^\s*```/.test(raw)) {  // fenced code: shown verbatim (JSON-LD, HTML snippets), never interpreted
      flush();
      const code: string[] = [];
      i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) code.push(lines[i++]);
      i++;
      blocks.push(<pre key={`c${blocks.length}`} className="my-2 overflow-x-auto rounded-lg bg-slate-100 p-2 font-mono text-xs dark:bg-slate-800">{code.join("\n")}</pre>);
      continue;
    }
    const line = cleanAiText(raw);
    const k = `b${blocks.length}`;
    if (!line.trim()) { flush(); i++; continue; }
    const h = /^\s*(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line);
    if (h) {
      flush();
      const cls = h[1].length <= 2 ? "mt-3 mb-1 text-base font-semibold" : "mt-2 mb-1 text-sm font-semibold";
      blocks.push(<div key={k} role="heading" aria-level={Math.min(6, h[1].length + 1)} className={cls}>{inline(h[2], k)}</div>);
      i++; continue;
    }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { flush(); blocks.push(<hr key={k} className="my-3 border-slate-200 dark:border-slate-700" />); i++; continue; }
    if (line.includes("|") && i + 1 < lines.length && isSep(lines[i + 1])) {
      flush();
      const head = cells(line);
      const rows: string[][] = [];
      i += 2;
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) rows.push(cells(cleanAiText(lines[i++])));
      blocks.push(
        <div key={k} className="my-2 overflow-x-auto rounded-lg border border-slate-200 dark:border-slate-700">
          <table className="w-full text-left text-xs"><thead className="bg-slate-50 dark:bg-slate-900"><tr>{head.map((c, j) => <th key={j} className="p-1.5 font-medium">{inline(c, `${k}h${j}`)}</th>)}</tr></thead>
            <tbody>{rows.map((r, ri) => <tr key={ri} className="border-t border-slate-100 align-top dark:border-slate-800">
              {head.map((_, j) => <td key={j} className="p-1.5">{inline(r[j] ?? "", `${k}${ri}-${j}`)}</td>)}</tr>)}</tbody></table></div>);
      continue;
    }
    if (LIST.test(line)) {
      flush();
      const ordered = /^\s*\d+[.)]/.test(line);
      const items: string[] = [];
      while (i < lines.length && lines[i].trim() && (LIST.test(cleanAiText(lines[i])) || /^\s{2,}\S/.test(lines[i]))) {
        const l = cleanAiText(lines[i]);
        if (LIST.test(l)) items.push(l.replace(LIST, "")); else items[items.length - 1] += " " + l.trim();
        i++;
      }
      const cls = "my-1.5 space-y-0.5 pl-5 " + (ordered ? "list-decimal" : "list-disc");
      const lis = items.map((t, j) => <li key={j}>{inline(t, `${k}-${j}`)}</li>);
      blocks.push(ordered ? <ol key={k} className={cls}>{lis}</ol> : <ul key={k} className={cls}>{lis}</ul>);
      continue;
    }
    if (/^\s*>\s?/.test(line)) {
      flush();
      const q: string[] = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) q.push(cleanAiText(lines[i++]).replace(/^\s*>\s?/, ""));
      blocks.push(<blockquote key={k} className="my-2 border-l-2 border-slate-300 pl-3 text-slate-600 dark:border-slate-600 dark:text-slate-400">{inline(q.join(" "), k)}</blockquote>);
      continue;
    }
    para.push(line.trim());
    i++;
  }
  flush();
  return blocks;
}

export function Markdown({ text, className }: { text: string; className?: string }) {
  return <div className={className}>{renderMarkdown(text)}</div>;
}
