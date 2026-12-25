import { Bot as BotIcon } from "lucide-react";
import { Link } from "react-router-dom";
import { Card, EmptyState, Notice, PageHeader } from "../components/ui";
import { AiRunPanel } from "../components/AiRecommendations";
import { useSite } from "../lib/context";

const COVERAGE = [
  ["Titles, meta descriptions, headings (H1-H6)", "length, missing, duplicate, skipped levels"], ["Images", "missing alt text, size, legacy formats"],
  ["Links and redirects", "broken internal/external links, redirect chains and loops"], ["Canonicals, robots.txt, XML sitemaps", "missing, conflicting, blocked, not in sitemap"],
  ["Structured data", "invalid JSON-LD, missing required properties"], ["Indexability and crawlability", "noindex, orphan pages, click depth"],
  ["Mobile and speed signals", "viewport, render-blocking resources, response time (Core Web Vitals field data via Page Speed + API key)"],
  ["Duplicate content", "exact and near-duplicate pages, duplicate metadata"], ["Security and international", "HTTPS, mixed content, hreflang"],
];

export default function Agent() {
  const { site, crawlId } = useSite();
  if (!site) return <EmptyState title="Add a website first" />;
  return (
    <>
      <PageHeader icon={<BotIcon />} title="AI SEO Agent" description="How the AI reads your pages and evidence to write recommendations" />
      {!crawlId && <div className="mb-3"><Notice tone="warn">No completed crawl yet for {site.name}. <Link className="underline" to="/crawler">Run one first</Link>.</Notice></div>}
      <AiRunPanel siteId={site.id} />
      <p className="mt-2 text-sm"><Link className="underline" to="/recommendations">Open AI Recommendations</Link> to review, edit and approve what the AI wrote.</p>
      <div className="mt-5"><Card title="What the crawler checks (deterministic, not AI)" description="95 audit rules; their findings are evidence for the AI and are listed separately as crawler findings">
        <ul className="grid gap-2 md:grid-cols-2">{COVERAGE.map(([a, b]) => <li key={a} className="text-sm"><b>{a}</b><div className="text-xs text-fg-muted">{b}</div></li>)}</ul>
        <p className="mt-3 text-xs text-fg-muted">Impact and effort are estimates. The platform does not predict rankings or traffic changes.</p></Card></div>
    </>
  );
}
