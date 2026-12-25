"""Stage 4 evidence layer (app.content.sources): what content may be written from, per project, and when it must be refused.

Projects, crawls, profiles and keyword research are written to the test database directly (no live calls). ``make_project`` is
shared by the other Stage 4 test files."""
from __future__ import annotations

from app.content import sources
from app.db import session_scope
from app.models import Competitor, Crawl, Job, Link, Page, Site, SiteProfile, utcnow
from tests.test_qrm import new_user

BODY = ("We design and build websites for small firms, then look after them every month. Our team plans the pages, writes the copy "
        "with you and checks every page before launch. ")


def _fact(section: str, value: str, origin: str = "owner") -> dict:
    return {"id": f"{section}-{value}", "label": section, "value": value, "kind": "fact", "origin": origin, "sources": []}


def make_project(client, fixture_site, email, *, services=("Web Design", "SEO Services"), products=(), locations=("Springfield",),
                 research=True, rejected=(), extra_pages=()):
    """A project with one crawl (home, two service pages, a blog post, contact), a Business Profile and (optionally) keyword research
    with competitor page rows. Returns (headers, site_id, base_url, crawl_id, user_id)."""
    h = new_user(client, email)
    site = client.post("/api/sites", headers=h, json={"name": "Brightside Studio", "url": fixture_site.url + "/"}).json()
    sid = site["id"]
    b = f"https://brightside-{sid}.com"
    rows = [
        (b + "/", "Brightside Studio | Websites for small firms", "Websites for small firms", [{"level": 2, "text": "Our services"}]),
        (b + "/web-design/", "Web Design | Brightside Studio", "Web Design", [{"level": 2, "text": "How we work"}, {"level": 2, "text": "Pricing"}]),
        (b + "/seo-services/", "SEO Services | Brightside Studio", "SEO Services", [{"level": 2, "text": "What is included"}]),
        (b + "/blog/website-tips/", "Website tips", "Website tips", [{"level": 2, "text": "Introduction"}]),
        (b + "/contact/", "Contact us", "Contact us", []),
        *extra_pages,
    ]
    with session_scope() as db:
        s = db.get(Site, sid)
        s.url = b + "/"
        uid = s.owner_id
        c = Crawl(site_id=sid, status="completed", start_url=b + "/", finished_at=utcnow(), pages_crawled=len(rows), stats={})
        db.add(c)
        db.flush()
        ids = {}
        for i, (url, title, h1, heads) in enumerate(rows):
            text = f"{h1}. " + BODY * 6
            p = Page(crawl_id=c.id, url=url, status_code=200, is_html=True, indexable=True, title=title, h1=h1, meta_description=f"{h1} by Brightside.",
                     word_count=len(text.split()), pagerank=1.0 - i * 0.1, text=text, depth=0 if i == 0 else 1, inlinks=3,
                     data={"headings": [{"level": 1, "text": h1}] + heads}, simhash=f"{(i + 1) * 0x1111111111:016x}"[-16:])
            db.add(p)
            db.flush()
            ids[url] = p.id
        for src in ids:
            for dst in ids:
                if src != dst and dst.endswith(("/web-design/", "/contact/")):
                    db.add(Link(crawl_id=c.id, source_page_id=ids[src], source_url=src, target_url=dst, anchor="link", kind="a", is_internal=True,
                                target_status=200))
        prof = {"sections": {"services": [_fact("services", v) for v in services], "products": [_fact("products", v) for v in products],
                             "locations": [_fact("locations", v) for v in locations], "audience": [_fact("audience", "Small firms")]}}
        db.add(SiteProfile(site_id=sid, version=1, origin="edit", crawl_id=c.id, stats={}, profile=prof))
        for dom in rejected:
            db.add(Competitor(site_id=sid, name=dom, url=f"https://{dom}/", domain=dom, source="manual", details={"decision": "rejected"}))
        if research:
            kws = [{"keyword": "web design services", "cluster": "web design", "intent_class": "commercial_investigation", "intent_label": "Commercial",
                    "mapping": {"page": b + "/web-design/"}, "gsc": {"impressions": 120}},
                   {"keyword": "website design cost", "cluster": "web design", "intent_class": "commercial_investigation"},
                   {"keyword": "how to plan a website", "cluster": "website planning", "intent_class": "informational"}]
            comp = [{"competitor": "rival-design.com", "page": "https://rival-design.com/web-design/", "keyword": "web design services",
                     "topic": "Web Design Services | Rival", "content_gap": "Topics on their page that yours does not mention: Process; Maintenance"},
                    {"competitor": "rejected-agency.com", "page": "https://rejected-agency.com/web/", "keyword": "web design services",
                     "topic": "Rejected Agency web", "content_gap": "Topics: Hosting"}]
            db.add(Job(kind="keyword_research", status="completed", site_id=sid, owner_id=uid, finished_at=utcnow(), progress=1.0,
                       result={"strategy": {}, "keywords": kws, "competitor_comparison": comp}))
        crawl_id = c.id
    return h, sid, b, crawl_id, uid


def _gather(sid, **kw):
    with session_scope() as db:
        return sources.gather(db, db.get(Site, sid), with_growth=False, **kw)


def test_evidence_comes_from_the_project_with_ids(client, auth, fixture_site):
    _h, sid, b, crawl_id, _uid = make_project(client, fixture_site, "cs-src-1@example.com", rejected=("rejected-agency.com",))
    ev = _gather(sid, keyword="Web design services", url=b + "/web-design/")
    assert ev["crawl_id"] == crawl_id and len(ev["pages"]) == 5 and all(p["url"].startswith(b) for p in ev["pages"])
    assert ev["focus"]["url"] == b + "/web-design/" and ev["focus"]["h2"] == ["How we work", "Pricing"]
    k = ev["keyword"]
    assert k["in_research"] and k["intent"] == "commercial_investigation" and k["secondary"] == ["website design cost"]
    assert {i["text"] for i in sources.of_kind(ev, "service")} == {"Web Design", "SEO Services"}
    comp = sources.of_kind(ev, "competitor_page")
    assert [c["competitor"] for c in comp] == ["rival-design.com"]  # the owner's rejected competitor is never evidence
    ids = sources.evidence_ids(ev)
    assert {"S1", "S2", "L1", "C1", "P1", "F", "K"} <= ids
    assert sources.blockers(ev, "service_page") == [] and sources.blockers(ev, "location_page") == []


def test_missing_keyword_data_is_reported_not_invented(client, auth, fixture_site):
    _h, sid, *_ = make_project(client, fixture_site, "cs-src-2@example.com", research=False)
    ev = _gather(sid, keyword="website maintenance plans")
    k = ev["keyword"]
    assert not k["in_research"] and k["secondary"] == [] and "rule-based" in k["intent_source"]
    assert any(m.startswith("Keyword data:") for m in ev["missing"])
    assert sources.of_kind(ev, "competitor_page") == []
    assert sources.blockers(ev, "blog_article") == []  # a keyword without research can still be written, with the gap reported
    assert sources.blockers(_gather(sid), "blog_article") == ["A target keyword is required."]


def test_insufficient_evidence_blocks_the_content_type(client, auth, fixture_site):
    _h, sid, *_ = make_project(client, fixture_site, "cs-src-3@example.com", services=(), products=(), locations=())
    ev = _gather(sid, keyword="web design services")
    assert any("No services or products" in x for x in sources.blockers(ev, "service_page"))
    assert any("No products" in x for x in sources.blockers(ev, "product_description"))
    assert any("No location evidence" in x for x in sources.blockers(ev, "location_page"))
    assert sources.blockers(ev, "blog_article") == []


def test_location_page_needs_a_recorded_location(client, auth, fixture_site):
    _h, sid, *_ = make_project(client, fixture_site, "cs-src-4@example.com", locations=("Springfield", "Shelbyville"))
    ev = _gather(sid, keyword="web design springfield")
    assert sources.blockers(ev, "location_page", location="Springfield") == []
    assert "not one of them" in sources.blockers(ev, "location_page", location="Capital City")[0]
    assert "Choose one of the locations" in sources.blockers(ev, "location_page")[0]  # two recorded: it is never guessed


def test_no_crawl_blocks_everything(client, auth, fixture_site):
    h = new_user(client, "cs-src-5@example.com")
    sid = client.post("/api/sites", headers=h, json={"name": "Empty", "url": fixture_site.url + "/"}).json()["id"]
    ev = _gather(sid, keyword="anything")
    assert ev["crawl_id"] is None and any("run a crawl first" in b for b in sources.blockers(ev, "blog_article"))


def test_projects_are_isolated(client, auth, fixture_site):
    _h1, sid1, b1, *_ = make_project(client, fixture_site, "cs-src-6a@example.com")
    _h2, sid2, b2, *_ = make_project(client, fixture_site, "cs-src-6b@example.com", services=("Bakery",), research=False)
    ev2 = _gather(sid2, keyword="web design services", url=b1 + "/web-design/")
    assert ev2["focus"] is None and all(p["url"].startswith(b2) for p in ev2["pages"])  # another project's page is never read
    assert [i["text"] for i in sources.of_kind(ev2, "service")] == ["Bakery"] and not ev2["keyword"]["in_research"]
    assert sources.of_kind(ev2, "competitor_page") == []
