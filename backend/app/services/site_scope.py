"""Which URLs belong to a project, so that analytics data of a shared Search Console / GA4 property is kept per project.

A project whose address has a path (``https://qualityresource.net/imc``) owns only the URLs under that path. A project at the
root of the same host (``https://qualityresource.net/``) owns everything on the host except the paths owned by the owner's other
projects. Search Console and GA4 imports apply these rules when they request data, so nothing from another project is stored.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Site


def _host(url: str) -> str:
    return (urlsplit(url or "").hostname or "").lower().removeprefix("www.")


def path_prefix(url: str) -> str:
    """'/imc' for https://example.com/imc/, '' for the root."""
    p = urlsplit(url or "").path or "/"
    return "" if p.strip("/") == "" else "/" + p.strip("/")


def sibling_prefixes(db: Session, site: Site) -> list[str]:
    """Paths under this project's path that belong to the owner's other projects on the same host."""
    mine, host = path_prefix(site.url), _host(site.url)
    out = []
    for other in db.scalars(select(Site).where(Site.owner_id == site.owner_id, Site.id != site.id)):
        p = path_prefix(other.url)
        if _host(other.url) == host and p and p != mine and p.startswith(mine + "/" if mine else "/"):
            out.append(p)
    return sorted(set(out))


def describe(db: Session, site: Site) -> dict:
    p, sib = path_prefix(site.url), sibling_prefixes(db, site)
    return {"host": _host(site.url), "path": p or "/", "excluded_paths": sib,
            "rule": (f"Only URLs under {p}/ on {_host(site.url)}" if p else f"All URLs on {_host(site.url)}")
                    + (f", except {', '.join(s + '/' for s in sib)} (other projects)" if sib else "")}


def owns_path(db: Session, site: Site, path: str) -> bool:
    path = "/" + (path or "").lstrip("/")
    p = path_prefix(site.url)
    if p and not (path == p or path.startswith(p + "/") or path.startswith(p + "?")):
        return False
    return not any(path == s or path.startswith(s + "/") or path.startswith(s + "?") for s in sibling_prefixes(db, site))


def owns_url(db: Session, site: Site, url: str) -> bool:
    if _host(url) != _host(site.url):
        return False
    s = urlsplit(url)
    return owns_path(db, site, s.path + (f"?{s.query}" if s.query else ""))


def matcher(db: Session, site: Site):
    """``owns_url`` for many URLs: the owner's other projects are read once."""
    host, mine, sib = _host(site.url), path_prefix(site.url), sibling_prefixes(db, site)

    def owns(url: str | None) -> bool:
        if not url or _host(url) != host:
            return False
        s = urlsplit(url)
        path = "/" + (s.path or "/").lstrip("/") + (f"?{s.query}" if s.query else "")
        if mine and not (path == mine or path.startswith(mine + "/") or path.startswith(mine + "?")):
            return False
        return not any(path == x or path.startswith(x + "/") or path.startswith(x + "?") for x in sib)
    return owns


def _alt(prefixes: list[str]) -> str:
    return "(" + "|".join(re.escape(x) for x in prefixes) + ")"


def gsc_filter(db: Session, site: Site) -> dict | None:
    """One Search Console page filter (RE2) for the project, or None when the whole property is the project's."""
    p, sib = path_prefix(site.url), sibling_prefixes(db, site)
    host = r"^https?://(www\.)?" + re.escape(_host(site.url))
    if p:  # Search Console allows one filter per dimension per group; sub-projects inside a sub-project are filtered locally
        return {"dimension": "page", "operator": "includingRegex", "expression": f"{host}{re.escape(p)}([/?#]|$)"}
    if sib:
        return {"dimension": "page", "operator": "excludingRegex", "expression": f"{host}{_alt(sib)}([/?#]|$)"}
    return None


def ga4_filter(db: Session, site: Site, dimension: str = "landingPage") -> dict | None:
    """A GA4 dimension filter on the landing page path for the project, or None when the whole property is the project's."""
    p, sib = path_prefix(site.url), sibling_prefixes(db, site)
    exprs = []
    if p:
        exprs.append({"filter": {"fieldName": dimension, "stringFilter": {"matchType": "FULL_REGEXP", "value": f"{re.escape(p)}([/?#].*)?"}}})
    if sib:
        exprs.append({"notExpression": {"filter": {"fieldName": dimension, "stringFilter": {"matchType": "FULL_REGEXP",
                                                                                             "value": f"{_alt(sib)}([/?#].*)?"}}}})
    if not exprs:
        return None
    return exprs[0] if len(exprs) == 1 else {"andGroup": {"expressions": exprs}}
