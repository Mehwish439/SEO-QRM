"""Stage 4 internal linking intelligence (POST /sites/{id}/content/internal-links): relevant pages of the same project only, source /
destination / anchor / reason, never unrelated pages, nothing inserted, project isolation."""
from __future__ import annotations

from app.content import links
from app.db import session_scope
from app.models import Link, OptChange
from tests.test_content_generation import draft_json, mock_ai
from tests.test_qrm import new_user

EXTRA = (("https://placeholder/web-design-pricing/", "Web Design Pricing Explained", "Web design pricing", [{"level": 2, "text": "Web design costs"}]),
         ("https://placeholder/bakery-recipes/", "Our favourite cake recipes", "Cake recipes", [{"level": 2, "text": "Sponge cake"}]))


def _project(client, fixture_site, email):
    import tests.test_content_sources as cs

    h, sid, b, crawl_id, uid = cs.make_project(client, fixture_site, email)
    from app.models import Page

    with session_scope() as db:  # two more pages on the project's own domain: one related, one unrelated
        for url, title, h1, heads in EXTRA:
            db.add(Page(crawl_id=crawl_id, url=url.replace("https://placeholder", b), status_code=200, is_html=True, indexable=True, title=title,
                        h1=h1, word_count=300, pagerank=0.2, text=h1, data={"headings": heads}))
    return h, sid, b, crawl_id


def test_existing_page_gets_only_related_links(client, auth, fixture_site):
    h, sid, b, crawl_id = _project(client, fixture_site, "cl-1@example.com")
    with session_scope() as db:
        links_before = db.query(Link).filter(Link.crawl_id == crawl_id).count()
    r = client.post(f"/api/sites/{sid}/content/internal-links", headers=h, json={"url": b + "/web-design/", "keyword": "web design services"})
    assert r.status_code == 200, r.text
    out = r.json()
    urls = {x["source"] for x in out["incoming"]} | {x["destination"] for x in out["outgoing"]}
    assert b + "/web-design-pricing/" in urls
    assert not any("bakery" in u for u in urls)  # an unrelated page is never suggested
    assert all(u.startswith(b) for u in urls) and all(x["reason"] and x["anchor"] for x in out["incoming"] + out["outgoing"])
    assert out["note"].startswith("Suggestions only")
    with session_scope() as db:  # nothing is inserted
        assert db.query(Link).filter(Link.crawl_id == crawl_id).count() == links_before
        assert db.query(OptChange).filter(OptChange.site_id == sid).count() == 0


def test_existing_links_are_not_suggested_again(client, auth, fixture_site):
    h, sid, b, _ = _project(client, fixture_site, "cl-2@example.com")
    # every crawled page of make_project already links to /web-design/: only the new pricing page can be an incoming suggestion
    out = client.post(f"/api/sites/{sid}/content/internal-links", headers=h, json={"url": b + "/web-design/", "keyword": "web design"}).json()
    assert [x["source"] for x in out["incoming"]] == [b + "/web-design-pricing/"]


def test_draft_links_in_both_directions(client, auth, fixture_site, monkeypatch):
    h, sid, b, _ = _project(client, fixture_site, "cl-3@example.com")
    mock_ai(monkeypatch, draft_json(b, link=b + "/web-design/"))
    ch = client.post(f"/api/sites/{sid}/content/generate", headers=h, json={"content_type": "landing_page", "keyword": "web design pricing"}).json()["change"]
    assert ch["url"] == b + "/web-design-pricing-2/"  # the suggested address never reuses an existing page's
    out = client.post(f"/api/sites/{sid}/content/internal-links", headers=h, json={"change_id": ch["id"]}).json()
    assert any(x["source"] == b + "/web-design-pricing/" and x["destination"] == ch["url"] for x in out["incoming"])
    assert any(x["destination"] == b + "/contact/" for x in out["outgoing"])
    assert not any("bakery" in (x["source"] + x["destination"]) for x in out["incoming"] + out["outgoing"])


def test_relevance_ignores_generic_words():
    page = {"url": "https://a.com/our-services/", "title": "Our Services | Home", "h1": "Services", "h2": []}
    assert links.relevance(links._stems("our services page"), page)[0] == 0.0
    assert links.related_pages([page], "best services") == []


def test_isolation(client, auth, fixture_site):
    h, sid, b, _ = _project(client, fixture_site, "cl-5@example.com")
    _h2, sid2, b2, _ = _project(client, fixture_site, "cl-5b@example.com")
    r = client.post(f"/api/sites/{sid2}/content/internal-links", headers=_h2, json={"url": b + "/web-design/"})
    assert r.status_code == 422  # another project's page is not in this project's crawl
    other = new_user(client, "cl-5c@example.com")
    assert client.post(f"/api/sites/{sid}/content/internal-links", headers=other, json={"url": b + "/web-design/"}).status_code in (403, 404)
