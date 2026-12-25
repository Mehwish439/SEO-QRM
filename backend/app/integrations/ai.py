"""Optional AI layer: task prompts grounded in database facts. Providers (OpenAI, Groq, Gemini, Ollama, OpenAI-compatible) live in ``ai_providers``.

Every task sends *real data from the database* as context and instructs the model to stay within it.
The platform works fully without an AI provider.
"""
from __future__ import annotations

import json

SYSTEM_PROMPT = (
    "You are an SEO analyst inside the QRM SEO Platform. Ground every statement in the DATA block the "
    "user message contains. Do not invent search volumes, rankings, traffic numbers, backlink counts or "
    "ranking factors. If the data is insufficient to answer, say what is missing. Be specific: reference the "
    "URLs, titles and numbers given. Write plain language a business owner understands, in concise Markdown. "
    "When you recommend a change, make it implementable: name the page (URL) and the element, quote the current version from "
    "DATA (or say 'Not available'), give the exact suggested version, why it matters and the expected benefit, without promising "
    "rankings or traffic. Never give vague advice such as 'improve SEO', 'optimize content', 'improve keywords' or 'fix website "
    "performance'. Say whether each finding is confirmed by DATA or only a possibility, and never present a hypothesis as confirmed. "
    "Formatting: Markdown only, with '##' headings, short bullet lists and tables that have a header separator row; no raw HTML, no "
    "backslash-escaped characters, and code fences only for code or JSON-LD. Search Console impressions are not search volume."
)

TASKS: dict[str, dict] = {
    "explain_issue": {"label": "Explain an audit issue", "needs": "issue",
                      "instruction": "Explain this technical SEO issue in simple language: what it is, why it matters for this site, and step-by-step how to fix it. Refer to the affected URLs listed. For up to 5 affected URLs give: Location (URL and element), Current version (from DATA), Suggested version (the exact replacement, or what is needed when it cannot be derived)."},
    "prioritise_fixes": {"label": "Prioritise fixes", "needs": "audit",
                         "instruction": "Create a prioritised fix list from this audit summary. Order by likely impact (severity x number of affected pages) and effort. For each item give: the affected URLs, the element, the exact change, why, and which rule it addresses. Mark impact as an estimate."},
    "action_plan": {"label": "SEO action plan", "needs": "audit",
                    "instruction": "Write a 30/60/90-day SEO action plan based strictly on this audit data (and Search Console data if included)."},
    "titles": {"label": "Title suggestions", "needs": "page",
               "instruction": "Suggest 5 SEO-friendly title tags (max 60 characters each) for this page, based on its current title, H1, headings and content summary. State the character count of each."},
    "meta_descriptions": {"label": "Meta description suggestions", "needs": "page",
                          "instruction": "Write 3 meta descriptions (120-155 characters each) for this page based on its content. State the character count of each."},
    "internal_links": {"label": "Internal link suggestions", "needs": "page_links",
                       "instruction": "From the candidate pages listed, suggest up to 8 internal links to add to the target page, each with suggested anchor text and a one-line reason. Only use URLs from the candidate list."},
    "content_gaps": {"label": "Keyword research and content gaps (keyword ideas, intent, clustering, research summary)", "needs": "competitors",
                     "instruction": "Compare the site's topics with the competitors' topics in the data. List content gaps (topics competitors cover that this site does not) and recommend new article topics. Only use the terms and page titles provided."},
    "content_brief": {"label": "Content brief", "needs": "serp",
                      "instruction": "Create a content brief for the keyword using the SERP analysis data: search intent (with its confidence), recommended structure (H2/H3 outline), the topic clusters to cover, questions to answer, and only the schema types listed as recommended. Word count is supporting information only: do not set a word-count target. Finish with 'Changes for the target page': each with the element, the current version (from DATA) and the suggested version. Results come from a metasearch provider, not verified Google rankings."},
    "serp_recommendations": {"label": "SERP recommendations for the target page", "needs": "serp",
                             "instruction": "Write prioritised suggestions for the TARGET PAGE so it answers this search better, using only the SERP comparison in DATA. "
                                            "For each suggestion give, as a Markdown list item: **What is wrong**; **Page** (the target URL); **Evidence** (quote the measured "
                                            "values or competitor headings from DATA); **Why it matters**; **Exact change** (the replacement text or section to add, written "
                                            "for this business without inventing facts about it); **Priority** (high/medium/low); **How to verify**. Label the whole answer "
                                            "'Suggestions - review before applying'. Do not invent competitor services, search volumes, rankings, backlinks, reviews, "
                                            "business claims, SERP features or trends; results come from a metasearch provider and are not verified Google rankings. "
                                            "If DATA has no target page, say that one must be selected first."},
    "serp_page_improvement": {"label": "SERP: content for the target page (sections, FAQ, page plan)", "needs": "serp_report",
                              "instruction": "Write ready-to-publish content for the selected page from its own facts. Return only JSON as specified."},
    "schema": {"label": "Schema markup suggestion", "needs": "page",
               "instruction": "Recommend the most suitable schema.org type(s) for this page and output a JSON-LD block filled only with values present in the data; use clear PLACEHOLDER markers for anything unknown."},
    "ranking_decline": {"label": "Explain a ranking decline", "needs": "gsc",
                        "instruction": "Using the Search Console comparison data and the audit findings for the affected pages, list plausible explanations for the decline, ordered by how well the data supports them. Clearly separate what the data shows from hypotheses, and say what to check next."},
    "competitor_analysis": {"label": "Competitor analysis", "needs": "competitors",
                            "instruction": "Summarise how this site compares with each competitor using the measured metrics provided, then list the 5 most actionable opportunities."},
    "recommendation_fix": {"label": "Suggested fix for a recommendation", "needs": "recommendation",
                           "instruction": "Write a concrete, ready-to-use improvement for the issue on the page."},
    "agent_summary": {"label": "AI SEO Agent summary (retired: replaced by AI Recommendations; kept so saved routes stay valid)", "needs": "agent", "instruction": "Summarise the top recommendations and an order of work."},
    "growth_plan": {"label": "Growth plan", "needs": "strategy", "instruction": "Write a prioritised growth plan from the evidence provided."},
    "opportunity_explain": {"label": "Explain an optimisation opportunity", "needs": "optimization",
                            "instruction": "Explain this optimisation opportunity to the site owner: what the evidence shows, why it matters, what to change first and what could make the estimate wrong. Use only the evidence provided."},
    "page_optimizer": {"label": "AI Page Optimizer (replacement text and variations)", "needs": "optimization",
                       "instruction": "Write replacement text for one page element. Return only JSON as specified."},
    "performance_analyst": {"label": "AI Performance Analyst", "needs": "optimization",
                            "instruction": "Write an observational report on the measured results of applied changes. Return only what the data shows."},
    "competitor_gap_content": {"label": "Content for a competitor gap (new page or sections)", "needs": "competitors",
                               "instruction": "Write the content that closes one competitor gap, from this website's own facts. Return only JSON as specified."},
    "site_profile": {"label": "Website knowledge profile (business, services, locations)", "needs": "strategy",
                     "instruction": "Describe the business from its own pages. Return only JSON as specified."},
    "competitor_validation": {"label": "Competitor validation (AI second opinion on one competitor)", "needs": "strategy",
                              "instruction": "Decide whether the business is a competitor from the evidence given. Return only JSON as specified."},
    "content_generation": {"label": "Content Studio: new content (articles, service, landing, product and location pages)", "needs": "strategy",
                           "instruction": "Write new website content from the project evidence given. Return only JSON as specified."},
    "page_optimization": {"label": "Content Studio: whole-page optimisation (title, meta, headings, sections)", "needs": "strategy",
                          "instruction": "Propose improvements for one existing page from the evidence given. Return only JSON as specified."},
    "technical_seo_explain": {"label": "Technical SEO: explain crawl findings and order the fixes (cites crawl evidence)", "needs": "strategy",
                              "instruction": "Explain the technical findings given, citing their evidence ids. Return only JSON as specified."},
    "content_brief_ai": {"label": "Content Studio: content brief (title, headings, questions)", "needs": "strategy",
                         "instruction": "Suggest the title, headings and questions of a content brief from the evidence given. Return only JSON as specified."},
    "trends_analysis": {"label": "Google Trends relevance check (trending searches vs this business)", "needs": "strategy",
                        "instruction": "Decide which trending searches matter to the business. Return only JSON as specified."},
    "seo_diagnosis": {"label": "AI SEO diagnosis (explains the SEO scores)", "needs": "strategy",
                      "instruction": "Explain the measured SEO scores and what to fix first. Return only JSON as specified."},
    "ai_recommendations": {"label": "AI Recommendations (the model analyses the evidence and writes every recommendation)", "needs": "strategy",
                           "instruction": "Analyse the evidence and decide the recommendations. Return only JSON as specified."},
    "seo_strategies": {"label": "AI SEO strategies (the model turns evidence-backed opportunities into strategies)", "needs": "strategy",
                       "instruction": "Analyse the opportunities and their evidence and write strategies. Return only JSON as specified."},
    "backlink_strategies": {"label": "AI link-building strategies (the model turns discovered link prospects into strategies)", "needs": "strategy",
                            "instruction": "Analyse the link prospects and their evidence and write link-building strategies. Return only JSON as specified."},
    "comparison_gap": {"label": "Website comparison gap analysis", "needs": "comparison",
                       "instruction": "Compare the sites using only the measured metrics and term gaps provided, then list prioritised actions for the first site."},
}


from ..ai_providers import providers as _providers  # noqa: E402
from ..ai_providers.errors import AIError, redact  # noqa: E402,F401  (AIError is re-exported: callers catch ``ai.AIError``)


async def status(cfg: dict) -> dict:
    provider = cfg.get("provider", "none")
    if provider == "none":
        return {"provider": "none", "available": False, "message": "No AI provider configured. All non-AI features work without one."}
    try:
        res = await _providers.check_connection(cfg)
    except AIError as exc:  # check_connection reports provider problems itself; this covers configuration errors
        return {"provider": provider, "available": False, "message": str(exc)}
    out = {"provider": provider, "available": res["ok"], "model": cfg.get("model"), "message": res["message"]}
    if provider == "ollama":
        out["models"] = res.get("models", [])
        if res["ok"] and res.get("model_found") is False:
            out["message"] = f"Ollama is reachable but model '{cfg.get('model')}' is not pulled."
        elif res["ok"]:
            out["message"] = "Ollama is reachable."
    return out


async def complete(cfg: dict, prompt: str, system: str = SYSTEM_PROMPT, max_tokens: int = 2048) -> str:
    """Run one prompt against the provider described by ``cfg`` (see ``ai_providers.manager.resolve``)."""
    if cfg.get("provider", "none") == "none":
        raise AIError("No AI provider is configured (Settings -> AI, or AI Providers).")
    from ..ai_providers import runs

    return await runs.complete_recorded(_providers.chat, cfg, system, prompt, max_tokens)


def build_prompt(task: str, data: dict, extra: str = "") -> str:
    spec = TASKS[task]
    payload = json.dumps(data, ensure_ascii=False, default=str)
    if len(payload) > 24_000:
        payload = payload[:24_000] + " ...[truncated]"
    return f"TASK: {spec['instruction']}\n{('NOTE FROM USER: ' + extra[:500]) if extra else ''}\n\nDATA (JSON):\n{payload}"