"""Reading and patching WordPress post content safely.

Content is edited as the raw string WordPress stores (block-editor comments and formatting included): a patch finds exactly one
fragment (a heading, a paragraph or an <img> tag) and replaces only that fragment. The result of every patch is a pair
``(old_fragment, new_fragment)`` so publishing can verify it by reading the content back, and rollback can reverse it exactly.
Nothing is re-serialised, so the rest of the page is byte-for-byte unchanged.

Proposed values are validated before use: plain-text fields may not contain markup, and paragraph text may only contain a small
set of inline tags (links, emphasis) with safe URLs.
"""
from __future__ import annotations

import html
import re
from urllib.parse import urljoin, urlsplit

import lxml.html
from lxml import etree

INLINE_TAGS = {"a", "strong", "em", "b", "i", "br", "code"}
LINK_ATTRS = {"href", "title", "rel"}
_HEADING = r"<h{level}\b[^>]*>(.*?)</h{level}\s*>"
_PARA = re.compile(r"<p\b[^>]*>(.*?)</p\s*>", re.S | re.I)
_IMG = re.compile(r"<img\b[^>]*>", re.I)
_ATTR = r'\b{name}\s*=\s*("([^"]*)"|\'([^\']*)\')'
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class ContentError(ValueError):
    """The proposed value is unsafe, or the content no longer contains exactly the fragment to change."""

    def __init__(self, message: str, kind: str = "validation") -> None:
        super().__init__(message)
        self.kind = kind  # validation | not_found | ambiguous


# ----------------------------------------------------------------------------- text helpers
def text_of(fragment: str) -> str:
    """Visible text of an HTML fragment, whitespace collapsed and entities decoded."""
    if not fragment or not fragment.strip():
        return ""
    try:
        node = lxml.html.fragment_fromstring(fragment, create_parent="div")
        txt = node.text_content()
    except (etree.ParserError, ValueError):
        txt = html.unescape(re.sub(r"<[^>]+>", " ", fragment))
    return " ".join(txt.split())


def norm(text: str | None) -> str:
    return " ".join(html.unescape(text or "").split()).casefold()


# ----------------------------------------------------------------------------- validation
def clean_plain(value: str, label: str, max_len: int = 1000) -> str:
    v = " ".join((value or "").split())
    if not v:
        raise ContentError(f"The {label} cannot be empty.")
    if _CONTROL.search(value or ""):
        raise ContentError(f"The {label} contains control characters.")
    if re.search(r"<\s*[a-zA-Z/!?]", v):
        raise ContentError(f"HTML is not allowed in the {label}; write plain text.")
    if len(v) > max_len:
        raise ContentError(f"The {label} is longer than {max_len} characters.")
    return v


def safe_href(href: str, base_url: str | None = None) -> bool:
    href = (href or "").strip()
    if href.startswith("#") or (href.startswith("/") and not href.startswith("//")):
        return True
    p = urlsplit(href)
    return p.scheme in ("http", "https") and bool(p.netloc)


def clean_inline(value: str, label: str = "paragraph", max_len: int = 5000) -> str:
    """Paragraph text with optional <a href>, <strong>, <em>, <b>, <i>, <br>, <code>. Anything else (scripts, event handlers,
    javascript: URLs, iframes, styles, block elements) is refused, never silently stripped."""
    v = (value or "").strip()
    if not v:
        raise ContentError(f"The {label} cannot be empty.")
    if _CONTROL.search(v):
        raise ContentError(f"The {label} contains control characters.")
    if len(v) > max_len:
        raise ContentError(f"The {label} is longer than {max_len} characters.")
    if "<!--" in v or "<?" in v:
        raise ContentError(f"Comments and processing instructions are not allowed in the {label}.")
    try:
        root = lxml.html.fragment_fromstring(f"<div>{v}</div>")
    except (etree.ParserError, ValueError) as exc:
        raise ContentError(f"The {label} is not valid HTML.") from exc
    for el in root.iter():
        if el is root:
            continue
        tag = el.tag if isinstance(el.tag, str) else ""
        if tag not in INLINE_TAGS:
            raise ContentError(f"<{tag or 'unknown'}> is not allowed in the {label}. Allowed: links, bold, italic, line breaks.")
        for name, val in el.attrib.items():
            if tag != "a" or name not in LINK_ATTRS:
                raise ContentError(f"The attribute '{name}' is not allowed in the {label}.")
            if name == "href" and not safe_href(val):
                raise ContentError(f"The link '{val[:80]}' is not an http(s) or site-relative address.")
    return v


# ----------------------------------------------------------------------------- analysis
def analyse(content_raw: str, base_url: str) -> dict:
    """Headings, images (with alt and media id), internal links, paragraphs and word count of the stored content."""
    out = {"headings": [], "images": [], "internal_links": [], "paragraphs": [], "word_count": 0}
    if not (content_raw or "").strip():
        return out
    try:
        root = lxml.html.fragment_fromstring(content_raw, create_parent="div")
    except (etree.ParserError, ValueError):
        return out
    host = urlsplit(base_url).netloc.lower().removeprefix("www.")
    for el in root.iter():
        tag = el.tag if isinstance(el.tag, str) else ""
        if re.fullmatch(r"h[1-6]", tag):
            t = " ".join(el.text_content().split())
            if t:
                out["headings"].append({"level": int(tag[1]), "text": t})
        elif tag == "img":
            cls = el.get("class") or ""
            m = re.search(r"wp-image-(\d+)", cls)
            out["images"].append({"src": el.get("src") or "", "alt": el.get("alt"), "media_id": int(m.group(1)) if m else None})
        elif tag == "a" and el.get("href"):
            href = urljoin(base_url + "/", el.get("href"))
            p = urlsplit(href)
            if p.scheme in ("http", "https") and p.netloc.lower().removeprefix("www.") == host:
                out["internal_links"].append({"url": href, "anchor": " ".join(el.text_content().split())})
        elif tag == "p":
            t = " ".join(el.text_content().split())
            if t:
                out["paragraphs"].append(t)
    out["word_count"] = len(root.text_content().split())
    if not out["paragraphs"]:  # classic editor: paragraphs are blank-line separated text (wpautop adds <p> when rendering)
        plain = re.sub(r"<[^>]+>", "", content_raw)
        out["paragraphs"] = [" ".join(b.split()) for b in re.split(r"\n\s*\n", plain) if len(b.split()) >= 3][:200]
    return out


# ----------------------------------------------------------------------------- patches
def _one(matches: list[re.Match], what: str) -> re.Match:
    if not matches:
        raise ContentError(f"The {what} was not found in the current WordPress content.", "not_found")
    if len(matches) > 1:
        raise ContentError(f"The {what} appears {len(matches)} times in the content; it cannot be changed unambiguously.", "ambiguous")
    return matches[0]


def _replace_inner(m: re.Match, new_inner: str) -> str:
    full = m.group(0)
    start, end = m.start(1) - m.start(0), m.end(1) - m.start(0)
    return full[:start] + new_inner + full[end:]


def patch_heading(content: str, level: int, old_text: str, new_text: str) -> tuple[str, str]:
    if not 1 <= int(level) <= 6:
        raise ContentError("Heading level must be 1-6.")
    new_text = clean_plain(new_text, "heading", 300)
    pat = re.compile(_HEADING.format(level=int(level)), re.S | re.I)
    m = _one([m for m in pat.finditer(content) if norm(text_of(m.group(1))) == norm(old_text)], f"H{level} “{old_text[:80]}”")
    return m.group(0), _replace_inner(m, html.escape(new_text, quote=False))


def _paragraph_matches(content: str, old_text: str) -> list[re.Match]:
    return [m for m in _PARA.finditer(content) if norm(text_of(m.group(1))) == norm(old_text)]


def patch_paragraph(content: str, old_text: str, new_value: str) -> tuple[str, str]:
    new_value = clean_inline(new_value)
    matches = _paragraph_matches(content, old_text)
    if matches:
        m = _one(matches, "paragraph")
        return m.group(0), _replace_inner(m, new_value)
    # classic editor (no <p> in the stored content): the exact text block, once
    if old_text and content.count(old_text) == 1:
        return old_text, new_value
    raise ContentError("The paragraph was not found in the current WordPress content.", "not_found")


def _attr(tag: str, name: str) -> str | None:
    m = re.search(_ATTR.format(name=name), tag, re.I)
    return None if m is None else html.unescape(m.group(2) if m.group(2) is not None else m.group(3))


def patch_image_alt(content: str, src: str, alt: str) -> tuple[str, str]:
    alt = clean_plain(alt, "alt text", 300)
    m = _one([m for m in _IMG.finditer(content) if (_attr(m.group(0), "src") or "") == src], f"image {src[:120]}")
    tag = m.group(0)
    esc = html.escape(alt, quote=True)
    if re.search(_ATTR.format(name="alt"), tag, re.I):
        new = re.sub(_ATTR.format(name="alt"), f'alt="{esc}"', tag, count=1, flags=re.I)
    else:
        new = re.sub(r"^<img\b", f'<img alt="{esc}"', tag, count=1, flags=re.I)
    return tag, new


def _wrap_first(inner: str, anchor: str, href: str) -> str | None:
    """Wrap the first occurrence of ``anchor`` that is in plain text (not inside an existing link) with a link."""
    parts = re.split(r"(<[^>]+>)", inner)
    in_link = 0
    pat = re.compile(r"(?<!\w)" + re.escape(anchor) + r"(?!\w)", re.I)
    for i, part in enumerate(parts):
        if part.startswith("<"):
            if re.match(r"<a\b", part, re.I):
                in_link += 1
            elif re.match(r"</a\s*>", part, re.I):
                in_link = max(0, in_link - 1)
            continue
        if in_link:
            continue
        m = pat.search(part)
        if m:
            link = f'<a href="{html.escape(href, quote=True)}">{m.group(0)}</a>'
            parts[i] = part[:m.start()] + link + part[m.end():]
            return "".join(parts)
    return None


def patch_internal_link(content: str, paragraph_text: str, anchor: str, href: str) -> tuple[str, str]:
    anchor = clean_plain(anchor, "anchor text", 120)
    if not safe_href(href):
        raise ContentError("The link target must be an http(s) or site-relative address.")
    m = _one(_paragraph_matches(content, paragraph_text), "paragraph for the link")
    new_inner = _wrap_first(m.group(1), anchor, href)
    if new_inner is None:
        raise ContentError(f"The anchor text “{anchor}” is not in that paragraph outside an existing link.", "not_found")
    return m.group(0), _replace_inner(m, new_inner)


def apply(content: str, old_fragment: str, new_fragment: str) -> str:
    n = content.count(old_fragment)
    if n != 1:
        raise ContentError("The part of the content to change " + ("is no longer there." if n == 0 else f"appears {n} times."),
                           "not_found" if n == 0 else "ambiguous")
    return content.replace(old_fragment, new_fragment, 1)
