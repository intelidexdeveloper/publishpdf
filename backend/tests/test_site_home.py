"""The report site's own pages: the home page shows the newest report with its cover, contents and
PDF, then the earlier ones; a crawler reads the same from its structured data, llms.txt and sitemap;
and a site already live gets a new design once, without waiting for its next publish."""

from __future__ import annotations

import io
import json
import re
import uuid

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select

from app import db, domain_jobs, site_covers, storage
from app.config import get_settings
from app.models import Job
from app.public import app as public_app, clear_caches
from app.render import site, site_index, theme as theming
from app.reports import _chapters
from app.tenancy import system_context, worker_context
from tests.test_pipeline_e2e import admin_client, drain, upload  # noqa: F401

O = site.ORIGIN_PLACEHOLDER


def _entry(base="/fy2026/enduring-value/", period="FY2026", title="Enduring Value", **over) -> dict:
    return {"base": base, "period_label": period, "type_label": title, "kind_named": False, "report_type": "annual_report",
            "pages": 436, "lastmod": "2026-12-22", "cover": {"href": f"{O}{base}cover.webp", "w": 720, "h": 1018},
            "chapters": [{"path": f"{O}{base}governance/", "title": "Governance & Risk"}], "section_pages": [], **over}


def _render(entries, company="ITC Limited", **theme) -> dict[str, str]:
    t, _ = theming.enforce(theming.validate(theming.merge({}, theme)))
    files = site.render_site_index(company, entries, theme=t, disclaimer=None, robots_policy="allow_all",
                                   share={"href": f"{O}/assets/share-1.jpg"})
    return {k: v.decode() for k, v in files.items()}


def _data(page: str) -> dict:
    graph = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', page, re.S)[1])["@graph"]
    return {n["@type"]: n for n in graph}


def test_the_home_page_shows_the_newest_report_once_with_its_cover_contents_and_pdf():
    home = _render([_entry()])["index.html"]
    body = home[home.index("<main"):home.index("</main>")]
    assert len(re.findall(r"<h1[ >]", home)) == 1 and "Earlier reports" not in body
    assert f'<h2 id="latest-h"><a href="{O}/fy2026/enduring-value/">Enduring Value</a></h2>' in body
    assert 'width="720" height="1018" alt="Cover of FY2026 Enduring Value"' in body
    assert f'<a href="{O}/fy2026/enduring-value/governance/">Governance &amp; Risk</a>' in body
    assert f'href="{O}/fy2026/enduring-value/source.pdf" download' in body
    assert '<time datetime="2026-12-22">22 December 2026</time>' in body
    css = home[home.index("<style>"):home.index("</style>")]
    assert "&gt;" not in css and "&#34;" not in css              # the page's own styles aren't escaped


def test_a_crawler_reads_the_same_reports_from_the_head_and_the_structured_data():
    files = _render([_entry(), _entry("/q3/", "", "Q3 results </script><b>", cover=None, chapters=[])])
    home = files["index.html"]
    assert "<title>ITC Limited investor reports: FY2026 Enduring Value</title>" in home
    assert '<meta property="og:type" content="website">' in home
    assert f'<meta property="og:image" content="{O}/assets/share-1.jpg">' in home
    d = _data(home)
    items = d["CollectionPage"]["mainEntity"]["itemListElement"]
    assert [i["item"]["name"] for i in items] == ["ITC Limited FY2026 Enduring Value", "ITC Limited Q3 results </script><b>"]
    assert items[0]["item"]["@id"] == f"{O}/fy2026/enduring-value/#report"          # the report page's own id
    assert items[0]["item"]["encoding"]["contentUrl"].endswith("source.pdf") and "image" not in items[1]["item"]
    assert d["WebSite"]["name"] == "ITC Limited investor reports" and "BreadcrumbList" not in d
    assert _data(files["archive/index.html"])["BreadcrumbList"]["itemListElement"][1]["item"] == f"{O}/archive/"
    assert f"  - [Governance & Risk]({O}/fy2026/enduring-value/governance/)" in files["llms.txt"]
    assert f"PDF: {O}/fy2026/enduring-value/source.pdf" in files["llms.txt"]


def test_earlier_reports_are_listed_up_to_a_limit_with_the_rest_in_the_archive():
    many = [_entry(f"/r{i}/", f"FY20{40 - i}", "Annual Report", chapters=[]) for i in range(site_index.HOME_EARLIER + 3)]
    files = _render(many)
    home = files["index.html"]
    assert home.count('<li class="sx-item">') == site_index.HOME_EARLIER and f"See all {len(many)} reports" in home
    assert files["archive/index.html"].count('<li class="sx-item">') == len(many)


def test_names_for_every_kind_of_document():
    general = _render([_entry(report_type="general", title="Travel Guide", period="")])["index.html"]
    assert "ITC Limited <span>publications</span>" in general and "investor" not in general
    legacy = _render([_entry(period="Q2 FY2026", title="results", kind_named=True, cover=None)])["index.html"]
    assert ">Q2 FY2026 results</a></h2>" in legacy and 'class="sx-nocover"' in legacy      # no image: its title instead
    empty = _render([])["index.html"]
    assert "No reports have been published yet." in empty and "Read each report" not in empty


def test_a_reports_chapters_are_read_from_its_own_contents_list():
    home = (f'<a href="{O}/r/b/">Elsewhere</a><nav class="web-rail"><ol><li><a href="{O}/r/">Contents</a></li>'
            f'<li><a href="{O}/r/b/">Board &amp;  people</a></li><li><a href="{O}/r/a/" class="x">Accounts</a></li></ol></nav>')
    assert _chapters(home, "/r/", ["/r/a/", "/r/b/"]) == [
        {"path": f"{O}/r/b/", "title": "Board & people"}, {"path": f"{O}/r/a/", "title": "Accounts"}]
    assert _chapters("<p>one page</p>", "/r/", ["/r/a/"]) == []


def test_a_cover_is_made_once_and_a_thumbnail_only_stands_in_for_it():
    from app.reports import pdf_page_key, thumb_key
    ctx, sha = worker_context(uuid.uuid4()), uuid.uuid4().hex

    def picture(w, h):
        buf = io.BytesIO()
        Image.new("RGB", (w, h), "#123456").save(buf, "WEBP")
        return buf.getvalue()
    assert site_covers.cover(ctx, sha) is None
    storage.put(ctx, thumb_key(sha), picture(240, 339), "image/webp")
    assert site_covers.cover(ctx, sha) == {"key": thumb_key(sha), "w": 240, "h": 339}
    storage.put(ctx, pdf_page_key(sha, 1), picture(1191, 1683), "image/webp")
    made = site_covers.cover(ctx, sha)
    assert made["key"] == site_covers.cover_key(sha) and made["w"] == 720 and abs(made["h"] - 1017) <= 1
    storage.delete(ctx, pdf_page_key(sha, 1))
    site_covers._SIZES.clear()
    assert site_covers.cover(ctx, sha) == made                    # read back from storage
    t, _ = theming.enforce(theming.validate({}))
    card = Image.open(io.BytesIO(site_covers.share_card(ctx, t, made["key"])))
    assert card.format == "JPEG" and card.size == (1200, 630)


@pytest.mark.usefixtures("old_reader")
def test_a_published_site_serves_its_pictures_and_leaves_the_archive_out_of_the_sitemap(admin_client):
    client, t, _ = admin_client
    up = upload(client, t, "acme_q2fy26_results.pdf")
    drain()
    r = client.post(f"/api/tenants/{t.id}/reports/{up['report_id']}/versions/{up['version']['id']}/publish",
                    json={"confirm_reviewed": True})
    assert r.status_code == 200, r.text
    clear_caches()
    host = get_settings().preview_url_pattern.replace("{tenant_slug}", t.slug)
    web = TestClient(public_app, headers={"host": host})
    home = web.get("/").text
    assert O not in home
    pictures = re.findall(r'(?:<img src|property="og:image" content)="https://[^/"]+([^"]+)"', home)
    assert len(pictures) == 2, pictures
    for path in pictures:
        got = web.get(path, follow_redirects=False)
        assert got.status_code == 200 and got.headers["content-type"].startswith("image/"), path
    for path in set(re.findall(r'<a [^>]*href="https://[^/"]+(/[^"]*)"', home)):
        assert web.get(path).status_code == 200, path
    sitemap = web.get("/sitemap.xml").text
    assert "/archive/" not in sitemap and "/latest/" not in sitemap and "/en-us/fy2026/q2/results/</loc>" in sitemap
    assert web.get("/archive/").status_code == 200                 # the page itself stays


@pytest.mark.usefixtures("old_reader")
def test_a_live_site_is_rebuilt_once_for_a_new_design(admin_client, monkeypatch):
    client, t, _ = admin_client
    up = upload(client, t, "acme_q2fy26_results.pdf")
    drain()
    client.post(f"/api/tenants/{t.id}/reports/{up['report_id']}/versions/{up['version']['id']}/publish",
                json={"confirm_reviewed": True})
    ctx = worker_context(t.id)
    storage.put(ctx, "site/index/index.html", b"the old home page", "text/html")
    for _ in range(2):                                             # a second worker, or a restart
        monkeypatch.setattr(domain_jobs, "_REFRESHED", set())
        assert domain_jobs.refresh_sites() >= 1
    assert domain_jobs.refresh_sites() == 0                        # this process has done it
    with db.session(system_context()) as s:
        assert s.scalar(select(func.count()).select_from(Job).where(Job.tenant_id == t.id, Job.kind == "site.refresh")) == 1
    drain()
    assert b"Latest report" in storage.get(ctx, "site/index/index.html")


def test_a_site_of_several_companies_is_named_after_the_workspace_and_says_whose_each_report_is():
    entries = [_entry(company="ITC Limited"),
               _entry(base="/serum/", period="", title="Serum User Manual", report_type="general", company="Xfer Records"),
               _entry(base="/flat-possession-letter/", period="", title="Flat Possession Letter", report_type="general",
                      company="Runwal Construction Private Limited")]
    t, _ = theming.enforce(theming.validate({}))
    files = site.render_site_index("FeedGraph", entries, theme=t, disclaimer=None, robots_policy="allow_all", mixed=True)
    home = files["index.html"].decode()
    assert "FeedGraph <span>reports</span>" in home and "investor reports" not in home
    # the newest is still featured, and each report says whose it is
    assert "Latest report" in home and "Enduring Value" in home
    assert "<span>Xfer Records</span>" in home and "<span>Runwal Construction Private Limited</span>" in home
    # one company's site is named after it, as before
    one = _render([_entry()])["index.html"]
    assert "ITC Limited <span>investor reports</span>" in one and "<span>ITC Limited</span>" not in one
