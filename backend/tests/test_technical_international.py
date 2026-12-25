"""Stage 5, component 7: international SEO, only where the site actually uses hreflang."""
from __future__ import annotations

from app.audit.rules import RULES
from app.db import session_scope
from app.models import Crawl

from .technical_helpers import crawl, issues, page, site, urls_with

B = "https://shop.test"


def hl(*pairs):
    return [{"lang": lang, "href": href} for lang, href in pairs]


def test_a_single_language_site_gets_no_international_findings(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech F1")
    cid = crawl(sid, [page(f"{B}/"), page(f"{B}/a/")], [(f"{B}/", f"{B}/a/")])
    intl = {r for r, rule in RULES.items() if rule.category == "international"} - {"lang_missing"}
    assert not [i for i in issues(cid) if i["rule"] in intl]
    with session_scope() as db:
        assert db.get(Crawl, cid).stats["technical"]["international"] == {"pages_with_hreflang": 0, "hreflang_canonical_conflict": 0,
                                                                           "uses_hreflang": False}


def test_hreflang_on_a_canonicalised_page_is_a_conflict(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech F2")
    en, de = f"{B}/en/", f"{B}/de/"
    pages = [page(f"{B}/"),
             page(en, data={"hreflang": hl(("en", en), ("de", de))}),
             page(de, data={"hreflang": hl(("en", en), ("de", de))}),
             page(f"{B}/en/?ref=x", indexable=False, indexability_reason="canonicalised", canonical=en,
                  data={"hreflang": hl(("en", f"{B}/en/?ref=x"), ("de", de))})]
    cid = crawl(sid, pages, [(f"{B}/", en), (f"{B}/", de), (en, f"{B}/en/?ref=x")])
    found = issues(cid, "hreflang_canonical_conflict")
    assert [i["url"] for i in found] == [f"{B}/en/?ref=x"]
    assert found[0]["details"]["canonical"] == en and found[0]["details"]["count"] == 2


def test_reciprocal_hreflang_pages_with_self_canonicals_are_clean(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech F3")
    en, fr = f"{B}/en/", f"{B}/fr/"
    both = hl(("en", en), ("fr", fr), ("x-default", en))
    cid = crawl(sid, [page(f"{B}/"), page(en, data={"hreflang": both}), page(fr, data={"hreflang": both})],
                [(f"{B}/", en), (f"{B}/", fr)])
    assert urls_with(cid, "hreflang_canonical_conflict") == set() and urls_with(cid, "hreflang_no_return") == set()


def test_malformed_hreflang_data_is_ignored(client, auth, fixture_site):
    sid = site(client, auth, fixture_site, "Tech F4")
    cid = crawl(sid, [page(f"{B}/", data={"hreflang": ["bad", None, 5]}), page(f"{B}/x/", canonical=f"{B}/", data={"hreflang": []})],
                [(f"{B}/", f"{B}/x/")])
    assert issues(cid, "hreflang_canonical_conflict") == []
