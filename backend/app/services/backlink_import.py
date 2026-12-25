"""Backlink dataset imports: CSV (or a ZIP of CSVs) from Google Search Console's Links report export or any other tool.

The Search Console API has no endpoint for the Links report (it offers Search Analytics, Sitemaps, Sites and URL Inspection only), so
Google-reported links reach QRM as the export a person downloads from Search Console ("Export external links" / "Export"). Those files
are recognised by their headers and labelled "GSC reported"; anything else is "CSV imported".

Every import is previewed first (nothing is written), then committed as one ``BacklinkImport`` with its mapping, counts and the rows it
refused and why. An existing backlink is never overwritten: a row that is already stored is skipped and reported as a duplicate.
"""
from __future__ import annotations

import csv
import io
import ipaddress
import re
import zipfile
from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..crawler.urls import normalize_url, registrable_domain, strip_www
from ..models import Backlink, BacklinkImport, Site

MAX_ROWS = 200_000
MAX_PROBLEMS = 200
ZIP_MAX_FILES = 12
ZIP_MAX_BYTES = 60 * 1024 * 1024

FIELDS: dict[str, str] = {
    "source_url": "Source URL", "source_domain": "Source domain", "target_url": "Target URL", "anchor": "Anchor text",
    "link_type": "Link type", "rel": "Follow / nofollow / sponsored / UGC", "discovered_at": "Discovery date", "status": "Status",
    "reported_links": "Links reported for the domain",
}
ALIASES: dict[str, tuple[str, ...]] = {
    "source_url": ("source url", "source_url", "linking page", "linking pages url", "referring page", "referring page url", "url from", "from",
                   "source", "page url", "url", "link from", "backlink", "backlink url"),
    "source_domain": ("site", "linking site", "top linking sites", "referring domain", "domain", "source domain", "linking domain"),
    "target_url": ("target url", "target_url", "target page", "url to", "to", "link url", "target", "destination", "linked page"),
    "anchor": ("anchor", "anchor text", "link text", "link anchor", "linking text"),
    "link_type": ("link type", "type", "link kind"),
    "rel": ("rel", "nofollow", "follow", "attributes", "link attributes", "rel attributes"),
    "discovered_at": ("last crawled", "first seen", "discovered", "discovery date", "date found", "first found", "found date", "date"),
    "status": ("status", "link status", "state"),
    "reported_links": ("linking pages", "links", "backlinks", "incoming links"),
}
PROVIDERS = {"gsc_export": "GSC reported", "csv": "CSV imported"}
FORMATS = {
    "gsc_latest_links": "Search Console links export (linking pages)",
    "gsc_top_linking_sites": "Search Console: Top linking sites",
    "gsc_top_linked_pages": "Search Console: Top linked pages (summary only)",
    "gsc_top_linking_text": "Search Console: Top linking text (summary only)",
    "generic": "Backlink CSV",
}
AGGREGATE_FORMATS = ("gsc_top_linked_pages", "gsc_top_linking_text")
DATE_FORMATS = ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d", "%d/%m/%Y", "%m/%d/%Y", "%b %d, %Y", "%d %b %Y", "%B %d, %Y")


class ImportError_(ValueError):  # noqa: N801 - a ValueError the API turns into HTTP 400
    pass


# ----------------------------------------------------------------------------- reading files
def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16"):
        try:
            text = raw.decode(enc)
            if "\x00" not in text[:2000]:
                return text
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def _rows(text: str) -> tuple[list[str], list[list[str]]]:
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    header = next(reader, None)
    if not header or not any(h.strip() for h in header):
        raise ImportError_("The file is empty or has no header row.")
    rows = []
    for row in reader:
        if any(c.strip() for c in row):
            rows.append(row)
        if len(rows) > MAX_ROWS:
            raise ImportError_(f"The file has more than {MAX_ROWS:,} rows. Split it into smaller files.")
    return [h.strip() for h in header], rows


def files_of(raw: bytes, filename: str) -> list[tuple[str, str]]:
    """[(name, text)]: the CSV itself, or each CSV inside a ZIP (as Search Console exports several tables at once)."""
    if raw[:4] == b"PK\x03\x04" or filename.lower().endswith(".zip"):
        try:
            zf = zipfile.ZipFile(io.BytesIO(raw))
        except zipfile.BadZipFile as exc:
            raise ImportError_("The ZIP file could not be opened.") from exc
        members = [m for m in zf.infolist() if not m.is_dir() and m.filename.lower().endswith((".csv", ".tsv", ".txt"))
                   and not m.filename.startswith(("__MACOSX", "."))]
        if not members:
            raise ImportError_("The ZIP file contains no CSV files.")
        if len(members) > ZIP_MAX_FILES or sum(m.file_size for m in members) > ZIP_MAX_BYTES:
            raise ImportError_(f"The ZIP file is too large (at most {ZIP_MAX_FILES} CSV files and {ZIP_MAX_BYTES // 1024 // 1024} MB uncompressed).")
        return [(m.filename.rsplit("/", 1)[-1], _decode(zf.read(m))) for m in members]
    return [(filename or "upload.csv", _decode(raw))]


# ----------------------------------------------------------------------------- understanding columns
def auto_mapping(header: list[str]) -> dict[str, str]:
    low = {h.lower(): h for h in header}
    out: dict[str, str] = {}
    used: set[str] = set()
    for field, aliases in ALIASES.items():
        for a in aliases:
            h = low.get(a)
            if h and h not in used:
                out[field] = h
                used.add(h)
                break
    return out


def detect_format(header: list[str]) -> str:
    h = {x.lower() for x in header}
    if "linking page" in h and ("last crawled" in h or len(h) <= 2):
        return "gsc_latest_links"
    if "site" in h and "linking pages" in h:
        return "gsc_top_linking_sites"
    if "target page" in h and "incoming links" in h:
        return "gsc_top_linked_pages"
    if "linking text" in h and "linking page" not in h and len(h) <= 2:
        return "gsc_top_linking_text"
    return "generic"


def parse_rel(value: str | None) -> tuple[str | None, bool | None]:
    """('nofollow ugc', True) / ('', False) for follow / (None, None) when the dataset says nothing usable."""
    v = (value or "").strip().lower()
    if not v:
        return None, None
    tokens = [t for t in ("nofollow", "sponsored", "ugc") if t in v]
    if tokens:
        return " ".join(tokens), True
    if v in ("follow", "dofollow", "false", "0", "no", "do follow"):
        return "", False
    if v in ("true", "1", "yes"):
        return "nofollow", True
    return None, None


def parse_date(value: str | None) -> datetime | None:
    v = (value or "").strip()
    if not v:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(v[:19] if "T" in fmt or " %H" in fmt else v, fmt)
        except ValueError:
            continue
    return None


def _int(value: str | None) -> int | None:
    v = (value or "").replace(",", "").replace(" ", "").strip()
    return int(v) if v.isdigit() else None


_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")
_PORT_AFTER = re.compile(r"^\d{1,5}(?:[/?#]|$)")  # "example.com:8080/x" is a host with a port, not a scheme
_LABEL = re.compile(r"^(?!-)[a-z0-9_-]{1,63}(?<!-)$")  # underscores occur in real subdomains (e.g. my_blog.blogspot.com)
_TLD = re.compile(r"^(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})$")


def valid_host(host: str | None, allow: tuple[str, ...] = ()) -> bool:
    """A public DNS name (at least two labels, each 1-63 letters/digits/hyphens, alphabetic or IDNA top-level label),
    ``localhost`` (reserved, RFC 6761) or an IP literal. ``allow`` admits extra hosts, such as the project's own host
    when it is an intranet name."""
    h = (host or "").lower().rstrip(".")
    if not h:
        return False
    if h == "localhost" or h in allow:
        return True
    try:
        ipaddress.ip_address(h.strip("[]"))
        return True
    except ValueError:
        pass
    labels = h.split(".")
    if len(h) > 253 or len(labels) < 2:
        return False
    return bool(_TLD.match(labels[-1])) and all(_LABEL.match(lab) for lab in labels[:-1])


def _http_url(value: str, base: str | None = None, allow: tuple[str, ...] = ()) -> str | None:
    """Normalised http(s) URL, or None for an unsupported scheme, credentials in the URL, a malformed URL or an
    invalid hostname. A bare host ("example.com/page") is read as https."""
    v = value.strip()
    if not v:
        return None
    m = _SCHEME.match(v)
    if m and m.group(1).lower() not in ("http", "https") and not _PORT_AFTER.match(v[m.end():]):
        return None  # mailto:, ftp:, javascript:, ...
    if base is None and "://" not in v:
        v = "https://" + v.lstrip("/")
    if "://" in v:
        try:
            parts = urlsplit(v)
        except ValueError:
            return None
        if "@" in parts.netloc or any(c.isspace() for c in parts.netloc):
            return None  # credentials (or a disguised scheme such as https://mailto:a@b.com), or a broken host
    url = normalize_url(v, base)
    if not url or urlsplit(url).scheme not in ("http", "https") or not valid_host(urlsplit(url).hostname, allow):
        return None
    return url


# ----------------------------------------------------------------------------- one file -> validated rows
def analyse(db: Session, site: Site, name: str, text: str, mapping: dict[str, str] | None = None, *, reject_internal: bool = True,
            seen: set | None = None) -> dict:
    header, rows = _rows(text)
    fmt = detect_format(header)
    auto = auto_mapping(header)
    m = dict(auto)
    if mapping:
        unknown = [h for h in mapping.values() if h and h not in header]
        if unknown:
            raise ImportError_(f"Mapped column not found in {name}: {', '.join(unknown)}")
        m = {f: h for f, h in mapping.items() if h and f in FIELDS}
    provider = "gsc_export" if fmt.startswith("gsc_") else "csv"
    out = {"file": name, "format": fmt, "format_label": FORMATS[fmt], "provider": provider, "provider_label": PROVIDERS[provider],
           "headers": header, "mapping": m, "auto_mapping": auto, "rows_total": len(rows), "valid": [], "problems": [],
           "duplicates_in_file": 0, "duplicates_existing": 0, "invalid": 0, "warnings": [], "aggregates": {}}
    idx = {f: header.index(h) for f, h in m.items()}

    def get(row: list[str], f: str) -> str:
        return row[idx[f]].strip() if f in idx and idx[f] < len(row) else ""

    if fmt in AGGREGATE_FORMATS:  # report-level tables: kept as summaries of the import, never as individual backlinks
        if fmt == "gsc_top_linked_pages":
            col = {h.lower(): i for i, h in enumerate(header)}
            items = [{"target_url": r[col["target page"]].strip(), "incoming_links": _int(r[col["incoming links"]]),
                      "linking_sites": _int(r[col["linking sites"]]) if "linking sites" in col and col["linking sites"] < len(r) else None}
                     for r in rows if col["target page"] < len(r) and r[col["target page"]].strip()]
            out["aggregates"] = {"top_linked_pages": items[:1000]}
        else:
            col = {h.lower(): i for i, h in enumerate(header)}
            items = [{"anchor": r[col["linking text"]].strip()} for r in rows if col["linking text"] < len(r) and r[col["linking text"]].strip()]
            out["aggregates"] = {"top_linking_text": items[:1000]}
        out["summary_rows"] = len(items)
        return out
    if "source_url" not in m and "source_domain" not in m:
        raise ImportError_(f"{name}: no source column found. Map a column to 'Source URL' (e.g. 'Linking page') or 'Source domain' (e.g. 'Site').")

    site_host = strip_www(urlsplit(site.url).hostname or "")
    site_domain = registrable_domain(site_host)
    existing = {(s, t): o for s, t, o in db.execute(select(Backlink.source_url, Backlink.target_url, Backlink.origin).where(Backlink.site_id == site.id))}
    seen = seen if seen is not None else set()
    bad_dates = 0
    for n, row in enumerate(rows, start=2):  # row numbers as a spreadsheet shows them (header = 1)
        def problem(reason: str, kind: str = "invalid", n=n, row=row) -> None:
            if len(out["problems"]) < MAX_PROBLEMS:
                out["problems"].append({"row": n, "kind": kind, "reason": reason, "values": [c[:120] for c in row[:6]]})
        raw_src, raw_dom = get(row, "source_url"), get(row, "source_domain")
        domain_level = False
        if raw_src:
            src = _http_url(raw_src)
            if not src:
                out["invalid"] += 1
                problem(f"Source is not a valid http(s) URL: {raw_src[:80]}")
                continue
        elif raw_dom:
            dom_url = _http_url(raw_dom)
            host = strip_www((urlsplit(dom_url).hostname or "").lower()) if dom_url else ""
            if not host:
                out["invalid"] += 1
                problem(f"Source domain is not a valid domain: {raw_dom[:80]}")
                continue
            src, domain_level = f"https://{host}/", True
        else:
            out["invalid"] += 1
            problem("No source URL or source domain in this row.")
            continue
        src_host = strip_www(urlsplit(src).hostname or "")
        if reject_internal and (src_host == site_host or (site_domain and registrable_domain(src_host) == site_domain)):
            out["invalid"] += 1
            problem("The source is on this project's own website: that is an internal link (see the crawler's internal-link data), not a backlink.")
            continue
        raw_tgt = get(row, "target_url")
        tgt = None
        if raw_tgt:
            tgt = _http_url(raw_tgt, site.url if not raw_tgt.lower().startswith(("http://", "https://", "www.")) else None,
                            allow=(urlsplit(site.url).hostname or "",))
            t_host = strip_www(urlsplit(tgt).hostname or "") if tgt else ""
            if not tgt:
                out["invalid"] += 1
                problem(f"Target is not a valid URL: {raw_tgt[:80]}")
                continue
            if site_domain and registrable_domain(t_host) != site_domain and t_host != site_host:
                out["invalid"] += 1
                problem(f"The target {t_host} is not on this project's website ({site_host}).")
                continue
        key = (src, tgt)
        if key in seen:
            out["duplicates_in_file"] += 1
            problem("Same source and target as an earlier row in this import.", "duplicate")
            continue
        seen.add(key)
        if key in existing:
            out["duplicates_existing"] += 1
            problem(f"Already stored (from {existing[key]}); the stored row is kept unchanged.", "duplicate")
            continue
        rel, nofollow = parse_rel(get(row, "rel"))
        raw_date = get(row, "discovered_at")
        when = parse_date(raw_date)
        if raw_date and when is None:
            bad_dates += 1
        out["valid"].append({"source_url": src, "source_domain": registrable_domain(src_host) or src_host, "target_url": tgt,
                             "anchor": get(row, "anchor")[:500] or None, "link_type": get(row, "link_type")[:30] or None, "rel": rel,
                             "nofollow": nofollow, "discovered_at": when.isoformat() if when else None,
                             "reported_status": get(row, "status")[:40] or None, "domain_level": domain_level,
                             "reported_links": _int(get(row, "reported_links")) if domain_level else None})
    if bad_dates:
        out["warnings"].append(f"{bad_dates} row(s) have a date QRM could not read; they are imported without a discovery date.")
    if "target_url" not in m and fmt != "gsc_top_linking_sites":
        out["warnings"].append("No target column: the linked page on your website is unknown until the links are verified.")
    return out


def _public(a: dict, sample: int = 20) -> dict:
    d = {k: v for k, v in a.items() if k != "valid"}
    d["valid_count"] = len(a["valid"])
    d["sample"] = a["valid"][:sample]
    return d


def preview(db: Session, site: Site, raw: bytes, filename: str, mappings: dict[str, dict] | None = None) -> dict:
    """What an import would do, file by file. Writes nothing."""
    seen: set = set()
    parts = [analyse(db, site, name, text, (mappings or {}).get(name), seen=seen) for name, text in files_of(raw, filename)]
    return {"files": [_public(p) for p in parts], "fields": FIELDS,
            "totals": {k: sum(p.get(k, 0) if not isinstance(p.get(k), list) else len(p[k]) for p in parts)
                       for k in ("rows_total", "valid", "duplicates_in_file", "duplicates_existing", "invalid")},
            "note": "Nothing has been imported yet. Imported links are stored as 'Imported, unverified' until QRM finds each link on its page."}


def commit(db: Session, site: Site, raw: bytes, filename: str, user_id: int | None, mappings: dict[str, dict] | None = None, *,
           reject_internal: bool = True, origin: str | None = None) -> dict:
    seen: set = set()
    parts = [analyse(db, site, name, text, (mappings or {}).get(name), reject_internal=reject_internal, seen=seen)
             for name, text in files_of(raw, filename)]
    imports = []
    for p in parts:
        imp = BacklinkImport(site_id=site.id, user_id=user_id, provider=p["provider"], file_format=p["format"], filename=p["file"][:255],
                             mapping=p["mapping"], rows_total=p["rows_total"], added=len(p["valid"]),
                             duplicates=p["duplicates_in_file"] + p["duplicates_existing"], invalid=p["invalid"], problems=p["problems"],
                             aggregates=p["aggregates"])
        db.add(imp)
        db.flush()
        conf = "high" if p["provider"] == "gsc_export" else "medium"
        for r in p["valid"]:
            db.add(Backlink(site_id=site.id, source_url=r["source_url"], source_domain=r["source_domain"], target_url=r["target_url"],
                            anchor=r["anchor"], nofollow=r["nofollow"], rel=r["rel"], link_type=r["link_type"],
                            discovered_at=datetime.fromisoformat(r["discovered_at"]) if r["discovered_at"] else None,
                            reported_status=r["reported_status"], reported_links=r["reported_links"], import_id=imp.id,
                            confidence="low" if r["domain_level"] else conf,
                            origin=f"{origin or p['provider']}{':domain-level' if r['domain_level'] else ''}"[:30]))
        imports.append(imp)
    db.commit()
    return {"imports": [import_out(i) for i in imports], "added": sum(i.added for i in imports), "duplicates": sum(i.duplicates for i in imports),
            "invalid": sum(i.invalid for i in imports), "columns_detected": sorted({f for p in parts for f in p["mapping"]})}


def import_out(i: BacklinkImport, problems: bool = False) -> dict:
    d = {"id": i.id, "provider": i.provider, "provider_label": PROVIDERS.get(i.provider, i.provider), "file_format": i.file_format,
         "format_label": FORMATS.get(i.file_format, i.file_format), "filename": i.filename, "mapping": i.mapping, "rows_total": i.rows_total,
         "added": i.added, "duplicates": i.duplicates, "invalid": i.invalid, "created_at": i.created_at.isoformat(timespec="seconds"),
         "user_id": i.user_id, "summary_only": i.file_format in AGGREGATE_FORMATS,
         "summary_rows": sum(len(v) for v in (i.aggregates or {}).values() if isinstance(v, list))}
    if problems:
        d["problems"] = i.problems
        d["aggregates"] = i.aggregates
    return d
