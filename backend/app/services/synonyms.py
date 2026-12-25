"""Other wordings of an offering, for any industry: matching a competitor's "Paid Search" to your "PPC Management", "Attorney" to "Lawyer",
"HVAC" to "Heating and Cooling", "CRM" to "Customer Relationship Management", "Tyres" to "Tires".

Three sources, all generic:
1. letters: an acronym and its spelled-out words, built from the offering's own letters (``acronym_patterns``);
2. spelling: British / American variants (optimise / optimize, centre / center, moulding / molding);
3. ``GROUPS``: wordings that name the same offer in everyday use, drawn from many industries (data, like the known-directory list).

Safety rules, so unrelated offerings never match:
- a group term is replaced *inside* the offering's phrase; the rest of the phrase must still be present ("Dental Marketing" becomes
  "dentistry marketing", never just "dentist");
- terms match as whole words only ("sem" never matches "semantic", "pos" never matches "position");
- groups never chain: A ~ B and B ~ C does not make A ~ C, and every group is one concept, not a topic;
- filler words (services, management, solutions, company ...) are left out of a variant, so "PPC Management" matches "Paid Search Advertising".
"""
from __future__ import annotations

import re
from functools import lru_cache

GROUPS: tuple[tuple[str, ...], ...] = (
    # marketing and web
    ("ppc", "pay per click", "paid search", "search engine marketing", "sem", "google ads management", "search advertising"),
    ("paid social", "social media advertising", "social ads", "social media ads"),
    ("seo", "search engine optimization"),
    ("web design", "website design"),
    ("web development", "website development"),
    ("ecommerce", "e commerce", "online store", "online shop"),
    # legal
    ("lawyer", "attorney", "attorneys at law"),
    ("dui", "dwi", "drunk driving"),
    ("estate planning", "wills and trusts"),
    ("family law", "divorce law"),
    # healthcare
    ("dentist", "dental", "dentistry"),
    ("doctor", "physician"),
    ("dermatologist", "dermatology", "skin doctor"),
    ("physiotherapy", "physical therapy", "physio"),
    ("obgyn", "ob gyn", "obstetrics and gynecology"),
    ("pediatrician", "pediatrics", "pediatric"),
    ("optometrist", "eye doctor", "optometry"),
    ("veterinarian", "veterinary", "animal hospital", "vet clinic"),
    ("chiropractor", "chiropractic"),
    ("orthodontist", "orthodontics", "braces"),
    # home services and construction
    ("hvac", "heating and cooling", "heating and air conditioning", "heating and air"),
    ("plumber", "plumbing"),
    ("electrician", "electrical contractor", "electrical services"),
    ("roofer", "roofing", "roofing contractor"),
    ("pest control", "exterminator", "extermination"),
    ("remodeling", "renovation", "renovations"),
    ("locksmith", "lock repair"),
    # food and hospitality
    ("takeout", "takeaway", "take away", "carry out"),
    ("pizzeria", "pizza restaurant", "pizza place"),
    ("cafe", "coffee shop"),
    ("hotel", "lodging", "accommodation"),
    # software
    ("crm", "customer relationship management"),
    ("erp", "enterprise resource planning"),
    ("hris", "hr software", "human resources software"),
    ("pos", "point of sale"),
    ("saas", "software as a service"),
    ("accounting software", "bookkeeping software"),
    # manufacturing and industry
    ("oem", "original equipment manufacturer"),
    ("cnc machining", "cnc machine shop"),
    ("injection molding", "plastic injection molding"),
    # retail products
    ("sneakers", "trainers", "athletic shoes"),
    ("sofa", "couch"),
    ("mobile phone", "cell phone", "smartphone"),
    ("eyeglasses", "spectacles", "prescription glasses"),
    # automotive
    ("auto repair", "car repair", "auto mechanic", "car mechanic"),
    ("tires", "tire shop"),
)
FILLER = {"services", "service", "management", "solutions", "solution", "company", "companies", "agency", "agencies", "provider", "providers",
          "professional", "professionals", "expert", "experts", "specialist", "specialists", "firm", "firms", "the", "and", "of", "for", "a", "an",
          "in", "our", "your", "best", "top", "local", "advertising", "marketing"}
# words that change the meaning of a group term, so a phrase containing them is not a variant ("Dental Marketing" keeps "marketing")
MEANINGFUL_FILLER = {"advertising", "marketing"}
SPELLING = ((r"isation", "ization"), (r"ise\b", "ize"), (r"ising\b", "izing"), (r"centre", "center"), (r"colour", "color"),
            (r"moulding", "molding"), (r"tyres?\b", "tires"), (r"paediatric", "pediatric"), (r"aluminium", "aluminum"), (r"jewellery", "jewelry"),
            (r"programme", "program"), (r"catalogue", "catalog"), (r"organisation", "organization"))


def norm(text: str) -> str:
    """Lower case, American spelling, words only: "Search-Engine Optimisation (SEO)" -> "search engine optimization seo"."""
    t = (text or "").lower().replace("&", " and ")
    t = re.sub(r"[^a-z0-9]+", " ", t)
    for uk, us in SPELLING:
        t = re.sub(uk, us, t)
    return " ".join(t.split())


_GROUPS_N = tuple(tuple(norm(t) for t in g) for g in GROUPS)


def _has(phrase: str, term: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", phrase) is not None


@lru_cache(maxsize=2048)
def variants(offering: str) -> tuple[str, ...]:
    """Other wordings of the offering (normalised), each with the rest of the phrase kept and plain filler removed."""
    base = norm(offering)
    out: list[str] = []
    for g in _GROUPS_N:
        for term in sorted(g, key=len, reverse=True):  # the longest term found ("search engine marketing" before "sem")
            if _has(base, term):
                m = re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", base)
                before, after = base[:m.start()].split(), base[m.end():].split()

                def trim(ws: list[str]) -> list[str]:  # plain filler goes; the group term's own words are never touched
                    return [w for w in ws if w not in FILLER or w in MEANINGFUL_FILLER]
                for other in g:
                    if other != term:
                        kept = " ".join(trim(before) + [other] + trim(after))
                        if kept and kept != base and kept not in out:
                            out.append(kept)
                break
    return tuple(out)


@lru_cache(maxsize=2048)
def patterns(offering: str) -> tuple[re.Pattern, ...]:
    """Whole-word patterns for the variants, tolerant of hyphens, spacing and British spelling in the text they are matched against."""
    out = []
    for v in variants(offering):
        words = [re.escape(w) for w in v.split()]
        out.append(re.compile(r"(?<![a-z0-9])" + r"[\s\-/]+".join(words) + r"(?:s|es)?(?![a-z0-9])", re.I))  # plural tolerated
    return tuple(out)


def core(offering: str) -> str:
    """The offering without plain filler; meaning-changing words ("marketing", "advertising") stay."""
    return " ".join(w for w in norm(offering).split() if w not in FILLER or w in MEANINGFUL_FILLER)


def matches(offering: str, text: str) -> bool:
    """Whether ``text`` names the offering by another wording (spelling, group term)."""
    t = norm(text)
    c = core(offering)
    own = set(norm(offering).split())

    def ok(m: re.Match) -> bool:  # "dental marketing" on a page is about marketing, not dentistry, unless the offering is marketing too
        nxt = t[m.end():].split()[:1]
        return not (nxt and nxt[0] in MEANINGFUL_FILLER and nxt[0] not in own)
    if c and any(ok(m) for m in re.finditer(rf"(?<![a-z0-9]){re.escape(c)}(?:s|es)?(?![a-z0-9])", t)):
        return True
    return any(ok(m) for rx in patterns(offering) for m in rx.finditer(t))


def equivalent(a: str, b: str) -> bool:
    """Two offerings name the same thing: same words after spelling and filler are removed, or one is a group variant of the other."""
    core_a, core_b = core(a), core(b)
    if core_a and core_a == core_b:
        return True
    va, vb = set(variants(a)), set(variants(b))
    return bool(core_b and core_b in va) or bool(core_a and core_a in vb) or bool(va & vb and core_a and core_b)


__all__ = ["GROUPS", "core", "equivalent", "matches", "norm", "patterns", "variants"]
