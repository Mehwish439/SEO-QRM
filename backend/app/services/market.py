"""Each project's search market: the country and language its keyword research uses, and optionally one Google Ads location
(a city or region confirmed with Google's own location lookup).

Nothing here is fixed to one place or language. When the project owner has not chosen a market, the research request's values
are used; without those, the market is derived from the project's own evidence and the result says which evidence was used and
whether it is verified. Five things are kept apart (see ``location_summary``):
- website language: the pages' <html lang> - it says which language the pages are written in, never where the business is;
- business physical location: the address in the Business Profile, verified only once the owner confirms it;
- service areas: places the business serves (profile, owner-verified, or saved with the market);
- target SEO market: the country / areas the owner saved for keyword research;
- competitor research location: the owner's choice for competitor discovery, defaulting to the target market.
A country is never taken from <html lang> (en-US is a spelling convention, not an address), hosting or the server location.
A detected address or a country-code domain is only an unverified hint. With no evidence at all the country is "assumed".

The saved market is stored per project under a key that includes the project's creation time, so a deleted project's market
never carries over to a new project that gets the same id.
"""
from __future__ import annotations

import re
from collections import Counter
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..integrations import keyword_data
from ..models import Page, Setting, Site
from . import geo_data, site_scope

COUNTRY_NAMES = {"us": "United States", "gb": "United Kingdom", "pk": "Pakistan", "in": "India", "ae": "United Arab Emirates",
                 "sa": "Saudi Arabia", "ca": "Canada", "au": "Australia", "de": "Germany", "fr": "France", "es": "Spain", "it": "Italy",
                 "nl": "Netherlands", "ie": "Ireland", "nz": "New Zealand", "za": "South Africa", "sg": "Singapore", "mx": "Mexico",
                 "br": "Brazil", "eg": "Egypt", "qa": "Qatar", "kw": "Kuwait", "bd": "Bangladesh", "ng": "Nigeria", "ph": "Philippines"}
LANGUAGE_NAMES = {"en": "English", "de": "German", "fr": "French", "es": "Spanish", "ar": "Arabic", "hi": "Hindi", "ur": "Urdu",
                  "it": "Italian", "nl": "Dutch", "pt": "Portuguese", "bn": "Bengali", "tr": "Turkish"}
# country-code top-level domains that name a country ("co.uk" -> uk -> gb)
CCTLD = {"uk": "gb", "pk": "pk", "in": "in", "ae": "ae", "sa": "sa", "ca": "ca", "au": "au", "de": "de", "fr": "fr", "es": "es", "it": "it",
         "nl": "nl", "ie": "ie", "nz": "nz", "za": "za", "sg": "sg", "mx": "mx", "br": "br", "eg": "eg", "qa": "qa", "kw": "kw", "bd": "bd",
         "ng": "ng", "ph": "ph"}
COUNTRY_NAMES = {**{k: v for k, v in geo_data.COUNTRIES.items()}, **COUNTRY_NAMES}
COUNTRY_WORDS = {"united states": "us", "united states of america": "us", "usa": "us", "united kingdom": "gb", "uk": "gb", "england": "gb",
                 **{v.lower(): k for k, v in COUNTRY_NAMES.items()}, **{k: k for k in COUNTRY_NAMES}}


class MarketError(ValueError):
    pass


def _key(site: Site) -> str:
    created = site.created_at.isoformat() if site.created_at else "unknown"  # full precision: two projects made in the same second differ
    return f"market:{site.id}:{created}"


def saved(db: Session, site: Site) -> dict:
    row = db.get(Setting, _key(site))
    return dict(row.value) if row and isinstance(row.value, dict) else {}


def _clean_areas(areas: list | None) -> list[str]:
    out = []
    for a in areas or []:
        v = re.sub(r"\s+", " ", str(a or "")).strip()[:80]
        if v and v.lower() not in {x.lower() for x in out}:
            out.append(v)
    return out[:20]


def _clean_text(v, n: int = 80) -> str | None:
    t = re.sub(r"\s+", " ", str(v or "")).strip()[:n]
    return t or None


def _place_fields(src: dict, country: str | None, prev: dict) -> dict:
    """region / cities / coverage from a request body; values left as None keep the previous ones."""
    out = {}
    if src.get("region") is not None:
        out["region"] = _clean_text(src.get("region"))
    elif prev.get("region"):
        out["region"] = prev["region"]
    if src.get("cities") is not None:
        out["cities"] = _clean_areas(src.get("cities"))[:10]
    elif prev.get("cities"):
        out["cities"] = prev["cities"]
    cov = src.get("coverage") if src.get("coverage") is not None else prev.get("coverage")
    if cov:
        if cov not in geo_data.COVERAGE:
            raise MarketError("Coverage must be one of: " + ", ".join(geo_data.COVERAGE) + ".")
        out["coverage"] = cov
    if out.get("region") and country in geo_data.REGIONS:
        code = geo_data.region_code(country, out["region"])
        if code is None:
            raise MarketError(f"'{out['region']}' is not a state / region of {COUNTRY_NAMES.get(country, country.upper())}.")
        out["region"] = code
    return {k: v for k, v in out.items() if v}


def save(db: Session, site: Site, country: str | None, lang: str | None, location: dict | None, areas: list | None = None,
         competitor: dict | None = None, place: dict | None = None, addresses: dict | None = None) -> dict:
    """Save (or with all values empty, clear) the project's market. ``location`` must come from Google's location lookup
    ({id, name, ...}); it is stored as given, never guessed. ``areas`` are the service areas / cities the SEO targets (the owner's
    words); ``competitor`` ({country, areas}) is where to look for competitors when it differs from the target market.
    ``areas`` / ``competitor`` left as None keep what was saved before."""
    prev = saved(db, site)
    country = (country or "").lower().strip() or None
    lang = (lang or "").lower().strip() or None
    if country and not re.fullmatch(r"[a-z]{2}", country):
        raise MarketError("Country must be a two-letter code, for example us, gb or pk.")
    if lang and not re.fullmatch(r"[a-z]{2}", lang):
        raise MarketError("Language must be a two-letter code, for example en, es or ar.")
    loc = None
    if location:
        try:
            loc_id = int(location.get("id"))
        except (TypeError, ValueError):
            raise MarketError("The location must come from the Google Ads location lookup (it needs Google's location ID).") from None
        name = str(location.get("canonical_name") or location.get("name") or "").strip()
        if not name:
            raise MarketError("The location has no name.")
        loc = {"id": loc_id, "name": name[:200], "short": str(location.get("name") or name).split(",")[0][:80],
               "type": str(location.get("type") or "")[:40] or None, "country": country}
    legacy_clear = not (country or lang or location) and areas is None and competitor is None  # older screens clear with all-empty values
    areas_v = _clean_areas(areas) if areas is not None else ([] if legacy_clear else list(prev.get("areas") or []))
    comp = None if legacy_clear else (prev.get("competitor") if competitor is None else competitor)
    comp_v = None
    if comp:
        cc = (str(comp.get("country") or "")).lower().strip() or None
        if cc and not re.fullmatch(r"[a-z]{2}", cc):
            raise MarketError("The competitor research country must be a two-letter code.")
        ca = _clean_areas(comp.get("areas"))
        cp = _place_fields(comp, cc or country, prev.get("competitor") or {})
        comp_v = {"country": cc, "areas": ca, **cp} if (cc or ca or cp) else None
    pl = {} if legacy_clear else _place_fields(place or {}, country, prev)
    addr = {} if legacy_clear else dict(prev.get("addresses") or {})
    for k in ("registered", "physical"):
        if addresses is not None and k in addresses:
            v = _clean_text(addresses.get(k), 300)
            if v:
                addr[k] = v
            else:
                addr.pop(k, None)
    value = {"country": country, "lang": lang, "location": loc} if (country or lang or loc or areas_v or comp_v or pl or addr) else {}
    if areas_v:
        value["areas"] = areas_v
    if comp_v:
        value["competitor"] = comp_v
    value.update(pl)
    if addr:
        value["addresses"] = addr
    if value:
        from ..models import utcnow
        value["saved_at"] = utcnow().isoformat(timespec="seconds")
    row = db.get(Setting, _key(site))  # replaced as a whole (settings_store.set_setting merges keys, which would keep a cleared location)
    if row is None:
        db.add(Setting(key=_key(site), value=value))
    else:
        row.value = value
    db.flush()
    return value


def _page_langs(db: Session, site: Site) -> Counter:
    from ..api.deps import latest_crawl

    crawl = latest_crawl(db, site.id)
    if crawl is None:
        return Counter()
    rows = db.execute(select(Page.url, Page.lang).where(Page.crawl_id == crawl.id, Page.is_html, Page.lang.isnot(None)).limit(500)).all()
    return Counter((lang or "").lower().replace("_", "-") for url, lang in rows if lang and site_scope.owns_url(db, site, url))


def _profile_locations(profile: dict | None, state: str = "verified") -> list[dict]:
    from .site_profile import is_detected, is_verified

    secs = (profile or {}).get("sections") or {}
    test = is_verified if state == "verified" else is_detected
    return [i for i in secs.get("locations") or [] if test(i, "locations")]


def target_places(country: str | None, region: str | None, cities: list | None, coverage: str | None, areas: list | None) -> list[str]:
    """The place names a search for this market uses, from the owner's coverage choice:
    city: the selected cities; city_surrounding: the cities plus the surrounding areas the owner listed; state: the state / region;
    country: no place (national searches) except areas the owner listed; custom: the listed service areas (and cities)."""
    cities, areas = list(cities or []), list(areas or [])
    cov = coverage or ("city" if cities else "custom" if areas else "country")
    rn = geo_data.region_name(country, region)
    if cov in ("city", "city_surrounding"):
        out = cities + (areas if cov == "city_surrounding" else [])
    elif cov == "state":
        out = ([rn] if rn else []) + areas
    elif cov == "custom":
        out = areas + cities
    else:
        out = areas
    return [x for x in out if x]


def market_label(country: str | None, region: str | None, cities: list | None, coverage: str | None) -> str | None:
    if not (region or cities or coverage):
        return None
    cn = COUNTRY_NAMES.get(country or "", (country or "").upper())
    rn = geo_data.region_name(country, region)
    cov = coverage or ("city" if cities else "country")
    head = ", ".join(x for x in ([" / ".join(cities)] if cities and cov in ("city", "city_surrounding", "custom") else []) + [rn or "", cn] if x)
    return head + {"city_surrounding": " and surrounding areas", "custom": " (custom service areas)"}.get(cov, "")


def places(profile: dict | None, location: dict | None, areas: list | None = None, saved_market: dict | None = None) -> list[str]:
    """Place names that make a search local for this project: the confirmed Google Ads location, the target market the owner saved
    (cities / region / coverage and service areas), and the owner-verified locations in the Business Profile. Detected locations
    and assumptions are not used, and nothing is added from outside the project."""
    out: list[str] = []
    if location and location.get("name"):
        out += [p.strip() for p in str(location["name"]).split(",")[:2]]
    sm = saved_market or {}
    if sm.get("cities") or sm.get("region") or sm.get("coverage"):
        out += target_places(sm.get("country"), sm.get("region"), sm.get("cities"), sm.get("coverage"), areas)
    else:
        out += [str(a).strip() for a in areas or []]
    for i in _profile_locations(profile):
        segs = [s.strip() for s in str(i.get("value") or "").split(",")]
        if "address" in str(i.get("label") or "").lower():
            segs = [s for s in segs if len(s) > 2 and not any(ch.isdigit() for ch in s) and s.lower() not in COUNTRY_WORDS][-2:]
        out += [s for s in segs if 2 < len(s) <= 40 and not any(ch.isdigit() for ch in s)]
    seen, clean = set(), []
    for p in out:
        k = " ".join(re.findall(r"[a-z0-9]+", p.lower()))
        if k and k not in seen and k not in COUNTRY_WORDS:
            seen.add(k)
            clean.append(k)
    return clean[:12]


def _profile_country(profile: dict | None, state: str = "verified") -> str | None:
    for i in _profile_locations(profile, state):
        cands = [str((i.get("parts") or {}).get("country") or "").strip().lower()]
        cands += list(reversed([s.strip().lower() for s in str(i.get("value") or "").split(",")]))
        for seg in cands:
            if seg in COUNTRY_WORDS:
                return COUNTRY_WORDS[seg]
    return None


VERIFIED_COUNTRY_SOURCES = ("the verified address", "the project's saved market", "chosen for this research run")


def country_verified(source: str | None) -> bool:
    return bool(source) and str(source).startswith(VERIFIED_COUNTRY_SOURCES)


MISSING_TEXT = {
    "missing": "No target market is saved for this project. Market-dependent research (search volumes, local competitor searches) "
               "does not run for a guessed country. Save the country, and the region, cities or service areas you target, in AI Keywords > Market.",
    "unverified": "The project's country is only a hint from the website (a detected address or the domain's country code), not a saved "
                  "market. Confirm it by saving the target market in AI Keywords > Market.",
}


def market_status(country_source: str | None) -> str:
    """confirmed: chosen for the run, saved by the owner, or the owner-verified address; unverified: a website hint (detected
    address, country-code domain); missing: nothing at all (the country is a placeholder). IP address, server location and
    <html lang> are never a source."""
    if country_verified(country_source):
        return "confirmed"
    return "unverified" if str(country_source or "").startswith("unverified") else "missing"


def readiness(db: Session, site: Site, profile: dict | None = None) -> dict:
    """What this project's saved target market provides for research, and exactly what is missing."""
    s = saved(db, site)
    m = resolve(db, site, profile=profile)
    places = m["places"]
    missing = []
    if m["status"] != "confirmed":
        missing.append({"what": "Target market", "detail": m["missing"], "fix": "Open AI Keywords > Market and save the country.", "where": "market"})
    if m["status"] == "confirmed" and not places and not s.get("location"):
        missing.append({"what": "City, region or service areas (optional)",
                        "detail": "Only a country is saved, so competitor searches are national, not local.",
                        "fix": "Add the cities, region or service areas you serve in AI Keywords > Market.", "where": "market", "optional": True})
    return {"status": m["status"], "country": m["country"] if m["status"] != "missing" else None,
            "country_name": m["country_name"] if m["status"] != "missing" else None, "country_source": m["country_source"],
            "region": m.get("region_name"), "cities": m["cities"], "service_areas": list(s.get("areas") or []), "places": places,
            "label": m["label"] if m["status"] != "missing" else None, "saved_at": s.get("saved_at"),
            "missing": missing, "ready": m["status"] == "confirmed"}


def derive(db: Session, site: Site, profile: dict | None) -> dict:
    """Country and language from the project's own evidence, each with the evidence named."""
    langs = _page_langs(db, site)
    lang = country = None
    lang_src = country_src = None
    lang_region = None
    if langs:
        top = langs.most_common(1)[0][0]
        lang, lang_src = top[:2], f"the pages' language attribute (<html lang=\"{top}\">)"
        lang_region = top[3:5] if len(top) >= 5 and re.fullmatch(r"[a-z]{2}", top[3:5]) else None  # a spelling variant, never a location
    pc = _profile_country(profile)
    if pc:
        country, country_src = pc, "the verified address in the Business Profile"
    if not country:
        dc = _profile_country(profile, "detected")
        if dc:
            country, country_src = dc, "unverified: a location detected on the website (confirm it in the Business Profile)"
    if not country:
        tld = (urlsplit(site.url).hostname or "").rsplit(".", 1)[-1].lower()
        if tld in CCTLD:
            country, country_src = CCTLD[tld], f"unverified: the domain's country code (.{tld})"
    return {"country": country, "country_source": country_src, "lang": lang, "lang_source": lang_src, "lang_region": lang_region}


def resolve(db: Session, site: Site, country: str | None = None, lang: str | None = None, profile: dict | None = None) -> dict:
    """The market a keyword research run uses. Order: the request, the project's saved market, the project's evidence. If none
    of those names a country or language, "us" / "en" are used and marked as assumed."""
    s = saved(db, site)
    d = derive(db, site, profile)
    chosen = {}
    for field, req in (("country", country), ("lang", lang)):
        if req:
            chosen[field], chosen[field + "_source"] = req.lower(), "chosen for this research run"
        elif s.get(field):
            chosen[field], chosen[field + "_source"] = s[field], "the project's saved market"
        elif d.get(field):
            chosen[field], chosen[field + "_source"] = d[field], d[field + "_source"]
        else:
            chosen[field], chosen[field + "_source"] = ("us" if field == "country" else "en"), "assumed: no evidence and no saved market"
    location = s.get("location") if s.get("location") and (s["location"].get("country") in (None, chosen["country"])) else None
    c, lg = chosen["country"], chosen["lang"]
    ads_problem = None
    geo_ids: list[int] = [location["id"]] if location else ([keyword_data.GEO[c]] if c in keyword_data.GEO else [])
    if not geo_ids:
        ads_problem = (f"Google Ads has no built-in target for country '{c.upper()}'. Choose a location with the Google Ads lookup "
                       "to get search volumes for this market.")
    lang_id = keyword_data.LANG.get(lg)
    if lang_id is None:
        ads_problem = (ads_problem + " " if ads_problem else "") + f"Google Ads has no built-in language code for '{lg}'."
    country_name = COUNTRY_NAMES.get(c, c.upper())
    status = market_status(chosen["country_source"])
    market_problem = None
    if status != "confirmed":  # never fetch search volumes for a country nobody chose: the numbers would describe another market
        why = ("No target market is saved for this project" if status == "missing" else
               f"The country {country_name} is only a hint ({chosen['country_source']})")
        market_problem = f"{why}, so search volumes were not requested for it. Save the project's target market in AI Keywords > Market."
    return {"country": c, "lang": lg, "country_name": country_name, "language_name": LANGUAGE_NAMES.get(lg, lg),
            "country_source": chosen["country_source"], "lang_source": chosen["lang_source"],
            "assumed": chosen["country_source"].startswith("assumed") or chosen["lang_source"].startswith("assumed"),
            "country_verified": country_verified(chosen["country_source"]), "areas": list(s.get("areas") or []),
            "status": status, "missing": None if status == "confirmed" else MISSING_TEXT[status],
            "location": location, "places": places(profile, location, s.get("areas"), s),
            "region": s.get("region"), "region_name": geo_data.region_name(c, s.get("region")), "cities": list(s.get("cities") or []),
            "coverage": s.get("coverage"),
            "label": location["name"] if location else (market_label(c, s.get("region"), s.get("cities"), s.get("coverage")) or country_name),
            "short": location["short"] if location else c.upper(),
            "ads": {"geo_ids": geo_ids, "lang_id": lang_id, "problem": ads_problem}, "market_problem": market_problem, "saved": s}


def cache_key(m: dict) -> str:
    """Identity of a resolved market for search caches: country, region and target places, so two projects with different
    markets never share a cached search answer. Empty for a country-level market (the country is already part of every cache key)."""
    if not (m.get("region") or m.get("places")):
        return ""
    return "|".join([m.get("country") or "", (m.get("region") or "").upper(), ",".join(sorted(m.get("places") or []))])


def ads_location(m: dict) -> dict:
    """The research report's ``location`` entry (same shape older reports used)."""
    loc = m["location"]
    if loc:
        return {"id": loc["id"], "name": loc["name"], "short": loc["short"], "country": m["country"], "type": loc.get("type") or "Location"}
    return {"id": (m["ads"]["geo_ids"] or [None])[0], "name": m["country_name"], "short": m["country"].upper(), "country": m["country"], "type": "Country"}


def ads_language(m: dict) -> dict:
    return {"id": m["ads"]["lang_id"], "code": m["lang"], "name": m["language_name"]}


def suggestion(db: Session, site: Site, profile: dict | None) -> dict | None:
    """A suggested target market from the project's own website evidence (never saved until the owner confirms it):
    the service-area city the site names (else the address city), the address's state / region and country.
    Returns None without evidence. Nothing is taken from the user's own location, hosting or <html lang>."""
    locs = [i for i in ((profile or {}).get("sections") or {}).get("locations") or [] if isinstance(i, dict) and i.get("kind") != "rejected"]
    if not locs:
        from . import service_detect
        det = service_detect.from_crawl(db, site)
        locs = [{"label": d["label"], "value": d["value"], "parts": d.get("parts") or {}, "confidence": d["confidence"],
                 "sources": [{"url": e["url"]} for e in d["evidence"][:1]]} for d in det.get("locations") or []]
    addr = next((i for i in locs if "address" in str(i.get("label") or "").lower() and (i.get("parts") or {}).get("region")), None)
    area = next((i for i in locs if "service area" in str(i.get("label") or "").lower()), None)
    if not (addr or area):
        return None
    parts = (addr or {}).get("parts") or {}
    country = COUNTRY_WORDS.get(str(parts.get("country") or "").lower()) or _profile_country(profile, "detected") or _profile_country(profile)
    city = str((area or {}).get("value") or parts.get("city") or "").split(",")[0].strip() or None
    region = geo_data.region_code(country, parts.get("region")) or parts.get("region")
    evidence = []
    if area:
        evidence.append({"what": f"Service area named on the website: {area['value']}", "url": (area.get("sources") or [{}])[0].get("url")})
    if addr:
        evidence.append({"what": f"Business address on the website: {addr['value']}", "url": (addr.get("sources") or [{}])[0].get("url")})
    regs = geo_data.city_region(country, city)
    if city and regs and region not in regs and len(regs) == 1:
        region = regs[0]  # the named city is in another state than the address
        evidence.append({"what": f"{city} is in {geo_data.region_name(country, region)}.", "url": None})
    return {"country": country, "region": region, "region_name": geo_data.region_name(country, region), "cities": [city] if city else [],
            "coverage": "city_surrounding" if area else "city", "status": "detected",
            "label": market_label(country, region, [city] if city else [], "city_surrounding" if area else "city"),
            "evidence": evidence, "note": "Suggested from the website only. It is used once you confirm (save) it."}


def location_summary(db: Session, site: Site, profile: dict | None) -> dict:
    """The five location fields, kept apart, each with its value, source and status (verified / unverified / missing)."""
    s = saved(db, site)
    d = derive(db, site, profile)
    langs = _page_langs(db, site)
    ver = _profile_locations(profile)
    det = _profile_locations(profile, "detected")

    def uniq(items: list[dict]) -> list[dict]:  # the same address read on several pages is one location
        seen: dict[str, dict] = {}
        for i in items:
            seen.setdefault(" ".join(str(i.get("value") or "").lower().split()), i)
        return list(seen.values())
    ver, det = uniq(ver), uniq(det)

    def loc_entry(i: dict, status: str) -> dict:
        return {"value": i.get("value"), "label": i.get("label"), "status": status, "id": i.get("id"), "parts": i.get("parts") or {},
                "confidence": i.get("confidence"), "source": (i.get("sources") or [{}])[0].get("url")}
    phys = [loc_entry(i, "verified") for i in ver if "address" in str(i.get("label") or "").lower()] or \
           [loc_entry(i, "unverified") for i in det if "address" in str(i.get("label") or "").lower()]
    areas = [loc_entry(i, "verified") for i in ver if "address" not in str(i.get("label") or "").lower()] + \
            [{"value": a, "label": "Service area (saved with the market)", "status": "verified"} for a in s.get("areas") or []]
    detected_areas = [loc_entry(i, "unverified") for i in det if "address" not in str(i.get("label") or "").lower()]
    target = {"country": s.get("country"), "areas": list(s.get("areas") or []), "location": s.get("location"),
              "region": s.get("region"), "region_name": geo_data.region_name(s.get("country"), s.get("region")), "cities": list(s.get("cities") or []),
              "coverage": s.get("coverage"), "label": market_label(s.get("country"), s.get("region"), s.get("cities"), s.get("coverage")),
              "status": "verified" if (s.get("country") or s.get("areas") or s.get("location") or s.get("cities")) else "missing",
              "saved_at": s.get("saved_at")}
    # how each location is known: detected on the website, confirmed by the user, or independently verified (Search Console)
    target["confirmation"] = "user_confirmed" if target["status"] == "verified" else "missing"
    if target["status"] == "verified" and s.get("country"):
        from ..integrations import gsc
        aud = gsc.audience(db, site.id, s["country"], not site_scope.path_prefix(site.url))
        if aud.get("available") and (aud.get("market_share") or 0) >= 0.5:
            target["confirmation"] = "independently_verified"
            target["verification"] = (f"Search Console: {aud['market_share']:.0%} of impressions come from {COUNTRY_NAMES.get(s['country'], s['country'])} "
                                      f"({aud['start']} to {aud['end']}).")
    comp = s.get("competitor") or None
    competitor = ({**comp, "status": "verified", "source": "saved for competitor research"} if comp else
                  {"country": target["country"], "areas": target["areas"], "status": target["status"],
                   "source": "same as the target SEO market" if target["status"] == "verified" else None})
    addresses = s.get("addresses") or {}
    det_addr = phys[0] if phys and phys[0].get("value") else None
    registered = ({"value": addresses["registered"], "status": "verified", "confirmation": "user_confirmed", "source": "entered by the owner"}
                  if addresses.get("registered") else
                  {**det_addr, "confirmation": "user_confirmed" if det_addr["status"] == "verified" else "detected",
                   "note": "The address the website states; confirm it is the registered address."} if det_addr else {"value": None, "status": "missing"})
    physical = ({"value": addresses["physical"], "status": "verified", "confirmation": "user_confirmed", "source": "entered by the owner"}
                if addresses.get("physical") else None)
    for e in phys + areas + detected_areas:
        e.setdefault("confirmation", "user_confirmed" if e.get("status") == "verified" else "detected")
    return {
        "registered_address": registered,
        "physical_address": physical or (registered if not addresses.get("registered") else {"value": None, "status": "missing"}),
        "suggested_market": suggestion(db, site, profile) if target["status"] == "missing" else None,
        "website_language": {"value": d.get("lang"), "status": "measured" if d.get("lang") else "missing", "source": d.get("lang_source"),
                             "pages": dict(langs.most_common(5)),
                             "note": ("The pages declare the spelling variant " + f"'{langs.most_common(1)[0][0]}'" + "; it says nothing about where the business is.")
                             if d.get("lang_region") else None},
        "physical_location": phys[:3] or [{"value": None, "status": "missing"}],
        "service_areas": areas,
        "detected_service_areas": detected_areas,
        "target_market": target,
        "competitor_location": competitor,
        "country_hint": {"value": d.get("country"), "source": d.get("country_source"), "verified": country_verified(d.get("country_source"))}
        if d.get("country") else None,
    }


def language_counts(db: Session, site: Site) -> dict:
    return dict(_page_langs(db, site).most_common(5))


def options() -> dict:
    return {"countries": [{"code": k, "name": v, "ads_country_target": k in keyword_data.GEO} for k, v in sorted(COUNTRY_NAMES.items(), key=lambda kv: kv[1])],
            "coverage": [{"code": k, "name": v} for k, v in geo_data.COVERAGE.items()],
            "languages": [{"code": k, "name": v, "ads_language": k in keyword_data.LANG} for k, v in sorted(LANGUAGE_NAMES.items(), key=lambda kv: kv[1])]}


__all__ = ["MarketError", "cache_key", "market_status", "readiness", "resolve", "save", "saved", "derive", "places", "ads_location", "ads_language", "options", "location_summary",
           "country_verified"]
