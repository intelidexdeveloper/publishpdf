"""PublishPDF's own Google Analytics tag (PLATFORM_GA4_ID) on every workspace's published report
pages, beside the workspace's own tag: it always waits for the visitor's consent (one banner for
both), one ID is never configured twice, and it never reaches the dashboard's preview."""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.public import analytics_tags, ga_snippet, platform_ga4_id
from app.tenancy import Role
from tests.conftest import add_member, make_tenant
from tests.test_pipeline_e2e import admin_client, drain, upload  # noqa: F401

pytestmark = pytest.mark.usefixtures("old_reader")


def test_the_platform_tag_always_waits_for_consent_and_is_never_doubled():
    assert analytics_tags(None, True, None) == ([], [])
    assert analytics_tags("G-WORK123456", True, None) == ([], ["G-WORK123456"])
    assert analytics_tags(None, True, "G-PLAT1234") == ([], ["G-PLAT1234"])
    assert analytics_tags("G-WORK123456", True, "G-PLAT1234") == ([], ["G-WORK123456", "G-PLAT1234"])
    # a workspace that turned its banner off (with a recorded reason) loads its own tag at once;
    # PublishPDF's still waits for the visitor to accept
    assert analytics_tags("G-WORK123456", False, "G-PLAT1234") == (["G-WORK123456"], ["G-PLAT1234"])
    # the same ID in both places is configured once
    assert analytics_tags("G-PLAT1234", True, "G-PLAT1234") == ([], ["G-PLAT1234"])
    assert analytics_tags("G-PLAT1234", False, "G-PLAT1234") == ([], ["G-PLAT1234"])


def _configured(html: str) -> list[str]:
    """The IDs the snippet hands to ppdfGA, in order (now, then after consent)."""
    return [i for m in re.findall(r"ppdfGA\((\[[^\]]*\])\)", html) + re.findall(r"ids=(\[[^\]]*\]);", html)
            for i in json.loads(m)]


def test_one_banner_for_both_tags_and_one_loader():
    both = ga_snippet([], ["G-WORK123456", "G-PLAT1234"])
    assert both.count('id="ppdf-consent"') == 1 and both.count("gtag/js?id=") == 1
    assert _configured(both) == ["G-WORK123456", "G-PLAT1234"]
    mixed = ga_snippet(["G-WORK123456"], ["G-PLAT1234"])
    assert 'id="ppdf-consent"' in mixed and _configured(mixed) == ["G-WORK123456", "G-PLAT1234"]
    assert 'id="ppdf-consent"' not in ga_snippet(["G-WORK123456"], [])
    assert ga_snippet([], []) == ""
    # the older call form still means the same
    assert 'id="ppdf-consent"' in ga_snippet("G-WORK123456", True)
    assert 'id="ppdf-consent"' not in ga_snippet("G-WORK123456", False)


def test_a_setting_that_isnt_a_ga4_id_adds_no_tag(monkeypatch):
    monkeypatch.setattr(get_settings(), "platform_ga4_id", "GTM-THL8WLR5")
    assert platform_ga4_id() is None
    monkeypatch.setattr(get_settings(), "platform_ga4_id", " g-plat1234 ")
    assert platform_ga4_id() == "G-PLAT1234"
    monkeypatch.setattr(get_settings(), "platform_ga4_id", "")
    assert platform_ga4_id() is None


def test_the_platform_tag_is_on_every_workspaces_published_pages(admin_client, monkeypatch):  # noqa: F811
    admin, t, user = admin_client
    up = upload(admin, t, "acme_q2fy26_results.pdf", period="q4")
    rid, vid = up["report_id"], up["version"]["id"]
    drain()
    published = admin.post(f"/api/tenants/{t.id}/reports/{rid}/versions/{vid}/publish", json={"confirm_reviewed": True})
    assert published.status_code == 200, published.text
    monkeypatch.setattr(get_settings(), "platform_ga4_id", "G-PLAT1234")

    from app.public import app as public_app, clear_caches
    clear_caches()
    pub = TestClient(public_app)
    host = {"host": f"{t.slug}.preview.platform.example.com", "user-agent": "Mozilla/5.0"}
    # a workspace with no tag of its own: PublishPDF's, behind the banner
    page = pub.get("/fy2026/q4/results/", headers=host).text
    assert 'id="ppdf-consent"' in page and _configured(page) == ["G-PLAT1234"]
    # with its own tag too: both behind one banner
    assert admin.put(f"/api/tenants/{t.id}/analytics", json={"ga4_measurement_id": "G-WORK123456"}).status_code == 200
    clear_caches()
    page = pub.get("/fy2026/q4/results/", headers=host).text
    assert page.count('id="ppdf-consent"') == 1 and _configured(page) == ["G-WORK123456", "G-PLAT1234"]
    # banner turned off by the workspace: its own tag at once, PublishPDF's still after consent
    assert admin.put(f"/api/tenants/{t.id}/analytics", json={"ga4_measurement_id": "G-WORK123456", "consent_banner_enabled": False,
                                                             "consent_banner_off_ack": "Legal confirmed"}).status_code == 200
    clear_caches()
    page = pub.get("/fy2026/q4/results/", headers=host).text
    assert 'id="ppdf-consent"' in page and _configured(page) == ["G-WORK123456", "G-PLAT1234"]
    assert re.search(r'ppdfGA\(\["G-WORK123456"\]\)', page)
    # never in the dashboard's preview
    assert "G-PLAT1234" not in admin.get(f"/api/tenants/{t.id}/reports/{rid}/versions/{vid}/preview/").text
    # Another published workspace on the same platform origin has its own consent and destinations.
    other = make_tenant()
    add_member(other, user, Role.client_admin)
    second = upload(admin, other, "acme_q2fy26_results.pdf", period="q4")
    drain()
    version = f"/api/tenants/{other.id}/reports/{second['report_id']}/versions/{second['version']['id']}"
    assert admin.post(version + "/publish", json={"confirm_reviewed": True}).status_code == 200
    second_page = admin.get(f"/sites/{other.slug}/en-us/fy2026/q4/results/")
    assert second_page.status_code == 200
    assert _configured(second_page.text) == ["G-PLAT1234"]
    assert f"ppdf-consent:{other.id}:G-PLAT1234" in second_page.text
    assert f"ppdf-consent:{t.id}:G-PLAT1234" in page


def test_files_a_page_loads_by_itself_are_not_visits():
    from app.public import is_asset
    for path in ("/fy2026/q1/report/pages/p0001.webp", "/fy2026/q1/report/fonts/Arimo-Bold.woff2",
                 "/logo.PNG", "/a/b.svg", "/app.js", "/site.css"):
        assert is_asset(path), path
    for path in ("/", "/fy2026/q1/report/", "/fy2026/q1/report/index.html", "/fy2026/q1/report/report.md",
                 "/fy2026/q1/report/report.pdf", "/robots.txt", "/sitemap.xml", "/fy2026/q1/report/figures.csv",
                 "/llms.txt", "/webp-guide/"):
        assert not is_asset(path), path


def test_a_visitor_code_is_one_person_on_one_day_and_never_the_ip_address():
    from datetime import date
    from app.public import visitor_id
    day, ua = date(2026, 12, 21), "Mozilla/5.0"
    code = visitor_id("t1", "203.0.113.5", ua, day)
    assert code == visitor_id("t1", "203.0.113.5", ua, day)              # same person, same day
    assert code != visitor_id("t1", "203.0.113.5", ua, date(2026, 12, 22))  # new code every day
    assert code != visitor_id("t2", "203.0.113.5", ua, day)              # not comparable across workspaces
    assert code != visitor_id("t1", "203.0.113.6", ua, day)
    assert code != visitor_id("t1", "203.0.113.5", "Other browser", day)
    assert "203.0.113.5" not in code and len(code) == 20


def test_unique_visitors_per_report_and_per_day(admin_client):  # noqa: F811
    admin, t, _ = admin_client
    up = upload(admin, t, "acme_q2fy26_results.pdf", period="q4")
    rid, vid = up["report_id"], up["version"]["id"]
    drain()
    assert admin.post(f"/api/tenants/{t.id}/reports/{rid}/versions/{vid}/publish",
                      json={"confirm_reviewed": True}).status_code == 200

    from app.public import app as public_app, clear_caches
    clear_caches()
    pub = TestClient(public_app)
    host = f"{t.slug}.preview.platform.example.com"

    def visit(ip, ua="Mozilla/5.0", path="/fy2026/q4/results/"):
        assert pub.get(path, headers={"host": host, "user-agent": ua, "x-forwarded-for": f"{ip}, 10.0.0.1"}).status_code == 200

    visit("203.0.113.5")
    visit("203.0.113.5")                                   # a reload: a view, not a new visitor
    visit("203.0.113.5", path="/fy2026/q4/results/report.md")  # the same person opening the Markdown copy
    visit("203.0.113.6")                                   # someone else
    visit("203.0.113.7", ua="Mozilla/5.0 (compatible; GPTBot/1.2)")  # a crawler is not a visitor

    stats = admin.get(f"/api/tenants/{t.id}/analytics/stats").json()
    rep = next(r for r in stats["reports"] if r["report_id"] == rid)
    assert (rep["visitors"], rep["views"], rep["crawlers"]) == (2, 4, {"GPTBot": 1})
    assert stats["totals"] == {"visitors": 2, "views": 4, "crawler_visits": 1}
    assert [(d["visitors"], d["views"], d["crawler_visits"]) for d in stats["daily"]] == [(2, 4, 1)]
    assert stats["visitors_since"] == stats["daily"][0]["day"]

    from sqlalchemy import select as _select
    from app import db as _db
    from app.models import EdgeHit
    from app.tenancy import worker_context
    with _db.session(worker_context(t.id)) as s:
        stored = s.scalars(_select(EdgeHit.visitor).where(EdgeHit.tenant_id == t.id)).all()
    assert all(v and "203.0.113" not in v for v in stored)  # no IP address is kept


# The start of Google's tag script, cut down: an ID that exists, and one that doesn't.
def _google_knows(gid: str) -> str:
    return ('var data = {"resource": {"macros":[{"function":"__e"}],\n  "tags":[{"function":"__ogt_auto_events","tag_id":6},'
            f'{{"function":"__ccd_ga_last","vtp_instanceDestinationId":"{gid}","tag_id":3}}],\n  "predicates":[],"rules":[]}}}}')


def _google_template(gid: str) -> str:
    return ('var data = {"resource": {"macros":[{"function":"__e"},{"function":"__cid"}],\n  "tags":[{"function":"__ccd_ga_first",'
            '"vtp_instanceDestinationId":["macro",1],"tag_id":2}],\n  "predicates":[],"rules":[]}};'
            f'var other = "{gid}";')


def test_google_s_answer_tells_a_real_id_from_a_made_up_one():
    from app.ga_check import read_answer
    gid = "G-WORK123456"
    assert read_answer(_google_knows(gid), gid) == "found"
    assert read_answer(_google_template(gid), gid) == "not_found"
    # no answer, or one in a form we don't know, never counts against the ID
    for odd in (None, "", "<html>Sorry</html>", '{"tags":[{"function":"__new"}], "predicates":[]}'):
        assert read_answer(odd, gid) == "unknown", odd


def test_a_made_up_id_isnt_saved_and_a_real_one_is_shown_as_working(admin_client, monkeypatch):  # noqa: F811
    from app import ga_check
    admin, t, _ = admin_client
    url = f"/api/tenants/{t.id}/analytics"
    saved = lambda: admin.get(f"/api/tenants/{t.id}/settings").json()["ga4_measurement_id"]  # noqa: E731
    assert admin.get(url + "/connection").json() == {"google": None, "live_reports": 0}

    monkeypatch.setattr(ga_check, "_fetch", _google_template)
    r = admin.put(url, json={"ga4_measurement_id": "G-MADEUP1234"})
    assert r.status_code == 400 and r.json()["field"] == "ga4_measurement_id"
    assert "Google doesn't recognise G-MADEUP1234" in r.json()["detail"] and saved() is None

    monkeypatch.setattr(ga_check, "_fetch", _google_knows)
    assert admin.put(url, json={"ga4_measurement_id": "G-REAL123456"}).status_code == 200
    assert admin.get(url + "/connection").json() == {"google": "found", "live_reports": 0}

    # Google can't be reached: saved all the same, and shown as not checked
    monkeypatch.setattr(ga_check, "_fetch", lambda gid: None)
    assert admin.put(url, json={"ga4_measurement_id": "G-LATER12345"}).status_code == 200
    assert admin.get(url + "/connection").json()["google"] == "unknown"

    # an ID saved before this check existed: reported, but the banner can still be changed
    monkeypatch.setattr(ga_check, "_fetch", _google_template)
    assert admin.get(url + "/connection").json()["google"] == "not_found"
    assert admin.put(url, json={"ga4_measurement_id": "G-LATER12345", "consent_banner_enabled": False,
                                "consent_banner_off_ack": "Legal confirmed"}).status_code == 200
    assert admin.put(url, json={"ga4_measurement_id": None}).status_code == 200 and saved() is None
