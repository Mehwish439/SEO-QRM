"""URL normalisation and scope helpers."""
from __future__ import annotations

import posixpath
import re
from functools import lru_cache
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import tldextract

_extract = tldextract.TLDExtract(suffix_list_urls=())  # bundled public-suffix snapshot, no network
_SKIP_SCHEMES = ("mailto:", "tel:", "javascript:", "data:", "sms:", "ftp:", "file:", "blob:", "about:", "callto:", "whatsapp:")
_ASSET_EXT = re.compile(
    r"\.(?:jpe?g|png|gif|webp|avif|svg|ico|bmp|tiff?|css|js|mjs|json|xml|rss|atom|pdf|zip|gz|rar|7z|tar|"
    r"mp[34]|avi|mov|wmv|webm|ogg|wav|flac|woff2?|ttf|eot|otf|docx?|xlsx?|pptx?|exe|dmg|apk|csv|txt)$",
    re.I,
)


_ESCAPE = re.compile(r"%([0-9A-Fa-f]{2})")
_UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")


def _normalize_escapes(path: str) -> str:
    """Upper-case percent-escapes and decode only unreserved characters (RFC 3986 6.2.2). Reserved escapes such as %2F
    and %25 are kept: decoding them would change which resource the URL names."""
    def one(m: re.Match) -> str:
        ch = chr(int(m.group(1), 16))
        return ch if ch in _UNRESERVED else f"%{m.group(1).upper()}"
    return _ESCAPE.sub(one, path)


def normalize_url(url: str, base: str | None = None) -> str | None:
    """Resolve against ``base``, drop fragments, lower-case scheme/host, remove default ports."""
    if not url:
        return None
    url = url.strip()
    if not url or url.startswith("#") or url.lower().startswith(_SKIP_SCHEMES):
        return None
    try:
        if base:
            url = urljoin(base, url)
        p = urlsplit(url)
        scheme = p.scheme.lower()
        if scheme not in ("http", "https") or not p.hostname:
            return None
        host = p.hostname.lower().rstrip(".")
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            pass
        port = p.port
    except ValueError:
        return None
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    netloc = host if port in (None, 80 if scheme == "http" else 443) else f"{host}:{port}"
    path = p.path or "/"
    if "/./" in path or "/../" in path or path.endswith(("/.", "/..")):
        trailing = path.endswith("/") or path.endswith(("/.", "/.."))
        path = posixpath.normpath(path)
        if trailing and not path.endswith("/"):
            path += "/"
    path = _normalize_escapes(quote(path, safe="/:@!$&'()*+,;=-._~%"))
    query = p.query.replace(" ", "%20")
    if len(netloc) + len(path) + len(query) > 2000:
        return None
    return urlunsplit((scheme, netloc, path, query, ""))


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def strip_www(host: str) -> str:
    return host[4:] if host.startswith("www.") else host


@lru_cache(maxsize=50_000)
def registrable_domain(host: str) -> str:
    ext = _extract(host)
    return (ext.top_domain_under_public_suffix or host).lower()


def looks_like_asset(url: str) -> bool:
    return bool(_ASSET_EXT.search(urlsplit(url).path))


def scope_prefix(path: str) -> str:
    """The directory a crawl is limited to, from the start URL's path alone: the path itself when it is an explicit directory
    ('/imc/', '/services/healthcare/'), otherwise '/' (the whole host, as before). A start path without a trailing slash
    ('/imc', '/home', '/blog/index.html') is ambiguous: the crawler narrows it to '/imc/' only when the server redirects
    '/imc' to '/imc/' (see ``Scope.narrow``), so a project entered with a page address keeps crawling the whole site."""
    path = path or "/"
    return path if path.endswith("/") else "/"


def _port(p) -> int | None:
    """The explicit, non-default port of a URL, or None (so http://h and https://h count as the same site)."""
    try:
        port = p.port
    except ValueError:
        return None
    return None if port == {"http": 80, "https": 443}.get((p.scheme or "").lower()) else port


class Scope:
    """Decides whether a URL belongs to the site being crawled.

    A URL is in scope when its host is the start host or its www/non-www twin (or, with ``include_subdomains``, any host of the
    registrable domain), its port is the start port, and - for the start host family - its path is inside the project directory
    (``scope_prefix``; '/' means the whole host).
    Directory boundaries are segment-based: '/imc/' contains '/imc' and '/imc/x' but never '/imc-old/'. Paths are compared
    case-sensitively, as servers may treat '/IMC/' as a different resource. Both http and https are accepted on in-scope hosts:
    the other scheme is normally a redirect, and the crawler decides from the server's answer whether it is a duplicate.
    ``path_scope=False`` keeps the original host-only behaviour (used for competitor crawls)."""

    def __init__(self, start_url: str, include_subdomains: bool = False, path_scope: bool = True) -> None:
        p = urlsplit(start_url)
        self.host = strip_www(host_of(start_url))
        self.domain = registrable_domain(self.host)
        self.include_subdomains = include_subdomains
        self.path_scope = path_scope
        self.port = _port(p) if path_scope else None
        self.prefix = scope_prefix(p.path) if path_scope else "/"

    def narrow(self, prefix: str) -> None:
        """Limit the scope to ``prefix`` (a directory ending in '/'); used when the start URL redirects to its directory form."""
        if self.path_scope and prefix.endswith("/"):
            self.prefix = prefix

    def in_prefix(self, path: str) -> bool:
        path = path or "/"
        return self.prefix == "/" or path == self.prefix[:-1] or path.startswith(self.prefix)

    def same_site(self, url: str) -> bool:
        """True for any URL on the start host or its www twin, whatever its path or port."""
        return strip_www(host_of(url)) == self.host

    def classify(self, url: str) -> str:
        """'internal' (crawl it), 'out_of_scope' (same host, outside the configured directory or port: record only) or 'external'."""
        p = urlsplit(url)
        h = strip_www((p.hostname or "").lower())
        if h == self.host:
            if self.path_scope and _port(p) != self.port:
                return "out_of_scope"
            return "internal" if self.in_prefix(p.path) else "out_of_scope"
        if self.include_subdomains and (h == self.domain or h.endswith("." + self.domain)):
            return "internal"
        return "external"

    def contains(self, url: str) -> bool:
        return self.classify(url) == "internal"
