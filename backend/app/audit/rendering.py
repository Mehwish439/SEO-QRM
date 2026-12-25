"""JavaScript and rendering evidence.

Two kinds of evidence, never mixed up:

* Source-HTML signals (every crawl): an empty JavaScript app container, many scripts and very little text in the HTML the
  server returned. These suggest the page depends on JavaScript; they do not prove what a search engine renders.
* Raw versus rendered comparison (only when a crawl ran with JavaScript rendering, which needs Playwright): what changed
  between the served HTML and the DOM after scripts ran.

Nothing here claims how Google renders or indexes a page.
"""
from __future__ import annotations

from typing import Any

# Thresholds for "looks built by JavaScript" from source HTML alone (conservative to avoid false positives).
JS_MAX_WORDS = 150        # with an empty app container
JS_SHELL_WORDS = 50       # without one: almost no text...
JS_SHELL_SCRIPTS = 8      # ...and many external scripts
# A rendered page "adds substantial content" when it has this many more words than the served HTML, and at least double.
RENDER_EXTRA_WORDS = 150
RENDER_EXTRA_LINKS = 5

SIGNAL_FIELDS = ("title", "meta_description", "canonical", "meta_robots", "h1")

NOT_RENDERED_NOTE = ("JavaScript rendering was not enabled for this crawl, so content added by scripts was not checked. Pages are "
                     "assessed from the HTML the server returned.")


def js_dependent(word_count: int | None, signals: dict | None) -> dict | None:
    """Evidence that a page's served HTML is a JavaScript shell, or None. ``signals``: app_root_empty, scripts, headings."""
    s = signals or {}
    words = word_count or 0
    root = s.get("app_root_empty")
    scripts = s.get("scripts") or 0
    if root and words < JS_MAX_WORDS:
        return {"app_root_empty": root, "words": words, "scripts": scripts,
                "reason": f"The {root} container is empty in the served HTML and the page has only {words} words of text."}
    if words < JS_SHELL_WORDS and scripts >= JS_SHELL_SCRIPTS and not s.get("headings"):
        return {"app_root_empty": None, "words": words, "scripts": scripts,
                "reason": f"The served HTML has {words} words, no headings and {scripts} external scripts."}
    return None


def _h1(parsed: Any) -> str | None:
    return next((h["text"] for h in getattr(parsed, "headings", []) or [] if h.get("level") == 1 and h.get("text")), None)


def _value(parsed: Any, name: str) -> str | None:
    v = _h1(parsed) if name == "h1" else getattr(parsed, name, None)
    return v.strip() if isinstance(v, str) and v.strip() else None


def _links(parsed: Any) -> set[str]:
    return {lk["url"] for lk in getattr(parsed, "links", []) or [] if isinstance(lk, dict) and lk.get("url")}


def render_diff(raw: Any, rendered: Any) -> dict:
    """Compare the parse of the served HTML with the parse of the rendered DOM (both crawler ParsedPage objects)."""
    only_after, changed = [], []
    for f in SIGNAL_FIELDS:
        a, b = _value(raw, f), _value(rendered, f)
        if a is None and b is not None:
            only_after.append({"field": f, "rendered": b[:200]})
        elif a is not None and b is not None and a != b:
            changed.append({"field": f, "raw": a[:200], "rendered": b[:200]})
    raw_links, ren_links = _links(raw), _links(rendered)
    added = sorted(ren_links - raw_links)
    return {"words_raw": getattr(raw, "word_count", 0) or 0, "words_rendered": getattr(rendered, "word_count", 0) or 0,
            "links_raw": len(raw_links), "links_rendered": len(ren_links), "links_only_rendered": len(added),
            "links_only_rendered_sample": added[:20], "only_after_render": only_after, "changed": changed}


def significant(diff: dict | None) -> list[str]:
    """Plain reasons why a raw/rendered difference matters, or [] when it does not."""
    if not diff:
        return []
    out = []
    wr, wd = diff.get("words_raw") or 0, diff.get("words_rendered") or 0
    if wd - wr >= RENDER_EXTRA_WORDS and wd >= 2 * max(wr, 1):
        out.append(f"Main text grows from {wr} to {wd} words after rendering.")
    if (diff.get("links_only_rendered") or 0) >= RENDER_EXTRA_LINKS:
        out.append(f"{diff['links_only_rendered']} links appear only after rendering.")
    for item in diff.get("only_after_render") or []:
        out.append(f"The {item['field'].replace('_', ' ')} appears only after rendering.")
    return out


def signal_changes(diff: dict | None) -> list[dict]:
    """Indexing signals that scripts change (canonical, robots, title...): conflicting instructions."""
    return [c for c in (diff or {}).get("changed") or [] if c.get("field") in SIGNAL_FIELDS]
