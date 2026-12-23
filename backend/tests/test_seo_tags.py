"""Search and share tags of a report's public pages: a description in whole phrases (no "…") and a
picture (og:image), also on pages published before both were made this way."""

from __future__ import annotations

import html
import json
import re

from fastapi.testclient import TestClient

from app import storage
from app.render import social
from app.reports import SITE_MANIFEST
from app.tenancy import worker_context
from tests.test_design_after_publish import _live, _public
from tests.test_pipeline_e2e import admin_client  # noqa: F401 - a fixture
from tests.test_v2_pipeline import v2_on  # noqa: F401 - a fixture


def _meta(page: str, name: str) -> str | None:
    m = re.search(r'<meta (?:name|property)="' + re.escape(name) + r'" content="([^"]*)">', page)
    return html.unescape(m[1]) if m else None


def test_a_description_ends_where_a_phrase_can_end():
    assert social.plain("Net revenue grew by … Demand improved in rural markets across all of the regions we serve.") == \
        "Demand improved in rural markets across all of the regions we serve."
    assert social.plain("Net revenue grew by … Agri business up …") == "Net revenue. Agri business."
    # what is left of sentences cut at their figures isn't a description: the page's name is
    assert social.plain("Results. Revenue of … crore in … driven by volumes. EBITDA rose to …. the same quarter last year.", "Q2 results · ITC") == \
        "Results. Read Q2 results · ITC online, as a web page you can search."
    assert social.plain("Results, Key highlights, crore in, driven by volume growth of, in India.", "Q2 results · ITC") == \
        "Read Q2 results · ITC online, as a web page you can search."
    assert social.is_label("Net Revenue:") and not social.is_label("crore in") and not social.is_label("EBITDA rose to")
    assert social.plain("Nothing to change here.") == "Nothing to change here."
    long = social.fit("Our brands reached more homes this year, " * 8)
    assert len(long) <= 155 and "…" not in long and long.endswith("this year")
    first = "A first sentence that says quite enough about this report on its own."
    assert social.fit(first + " " + "word " * 60) == first


def test_an_old_page_is_put_right_as_it_is_served():
    ld = json.dumps({"description": 'Said "so" by …', "name": "A … name"}, ensure_ascii=False)
    page = ('<head><title>R &amp; D</title><meta name="description" content="Food &amp; drink grew to …">'
            '<meta property="og:description" content="Food &amp; drink grew to …"><meta name="twitter:card" content="summary">'
            f'<script type="application/ld+json">{ld}</script></head><body>Kept … here</body>')
    out = social.descriptions(page)
    assert out.count('content="Read R &amp; D online, as a web page you can search."') == 2 and "Kept … here" in out
    assert json.loads(re.search(r"json\">(.*?)</script>", out)[1]) == {"description": "Read R & D online, as a web page you can search.", "name": "A … name"}
    out = social.picture(out, "https://x.test/en-us/r/share-1.jpg", size=(1200, 630))
    assert _meta(out, "og:image") == "https://x.test/en-us/r/share-1.jpg" and _meta(out, "twitter:card") == "summary_large_image"
    assert social.picture(out, "https://x.test/other.jpg") == out             # one it names itself stays


def test_a_published_page_has_a_picture_and_a_whole_description(admin_client, v2_on):  # noqa: F811
    client, t, _ = admin_client
    for edition in ("web", "exact"):
        rid, _v = _live(client, t, edition)
        page = _public(client, t, rid)
        assert _meta(page, "description") and "…" not in _meta(page, "description")
        assert not re.search(r"\b(of|in|to|by|at)[.,]|crore in", _meta(page, "description")), _meta(page, "description")
        assert _meta(page, "og:description") == _meta(page, "description")
        pic = _meta(page, "og:image")
        assert pic and pic.endswith(".jpg") and page.count('property="og:image"') == 1
        from app.public import app as public_app
        r = TestClient(public_app).get("/" + pic.split("/", 3)[3], headers={"host": f"{t.slug}.preview.platform.example.com"})
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content[:2] == b"\xff\xd8"
    # a site not rebuilt since: the report's cover
    ctx = worker_context(t.id)
    m = json.loads(storage.get(ctx, SITE_MANIFEST))
    for r in m["reports"]:
        r.pop("share")
    storage.put(ctx, SITE_MANIFEST, json.dumps(m).encode(), "application/json")
    assert _meta(_public(client, t, rid), "og:image").endswith("/cover.webp")
