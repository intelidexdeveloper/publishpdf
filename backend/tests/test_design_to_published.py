"""Brand & design → published reports: the workspace's colours and fonts really reach the reports
picked, in a draft each (one, however often it is applied), and the live pages change once those
drafts are published. (Every report keeps colours of its own, read from its PDF, which used to win
over the workspace's: the drafts came out looking exactly like the live pages.)"""

from __future__ import annotations

from datetime import datetime, timezone

from app import db
from app.models import Report, ReportVersion
from app.reports import design_for, settings_for
from app.tenancy import worker_context
from tests.test_design_after_publish import _live, _preview, _public
from tests.test_pipeline_e2e import admin_client, drain  # noqa: F401 - admin_client is a fixture
from tests.test_v2_pipeline import _base, v2_on  # noqa: F401 - v2_on is a fixture

TEXT, PRIMARY = "#5A1230", "#0B6E4F"


def _save(client, t, **colors) -> None:
    theme = client.get(f"/api/tenants/{t.id}/settings").json()["theme"]
    theme["colors"] = {**theme["colors"], **colors}
    r = client.put(f"/api/tenants/{t.id}/theme", json={"mode": "custom", "theme": theme})
    assert r.status_code == 200, r.text


def _apply(client, t, *rids) -> dict:
    r = client.post(f"/api/tenants/{t.id}/theme/apply-to-live", json={"report_ids": list(rids)} if rids else None)
    assert r.status_code == 200, r.text
    return r.json()


def _report(client, t, rid) -> dict:
    return client.get(f"/api/tenants/{t.id}/reports/{rid}").json()


def test_the_new_text_colour_is_on_the_draft_and_on_the_live_page_once_published(admin_client, v2_on):  # noqa: F811
    client, t, _ = admin_client
    rid, live = _live(client, t, "web")
    _save(client, t, text=TEXT, primary=PRIMARY)
    done = _apply(client, t)                               # (as an older dashboard asks: every published report)
    assert len(done["drafts_created"]) == 1
    draft = done["drafts_created"][0]
    drain()
    assert client.get(_base(t, rid, draft)).json()["status"] == "needs_review"
    page = _preview(client, t, rid, draft)
    assert f"--c-text: {TEXT}" in page and f"--c-primary: {PRIMARY}" in page
    assert f"--c-text: {TEXT}" not in _public(client, t, rid)       # the live page waits for the draft
    r = client.post(_base(t, rid, draft) + "/publish", json={"confirm_reviewed": True})
    assert r.status_code == 200, r.text
    assert f"--c-text: {TEXT}" in _public(client, t, rid)


def test_only_the_picked_reports_and_one_draft_each(admin_client, v2_on):  # noqa: F811
    client, t, _ = admin_client
    a, _ = _live(client, t, "web")
    b, b_live = _live(client, t, "web")
    before = _report(client, t, b)["theme_override"]
    _save(client, t, text=TEXT)
    first = _apply(client, t, a)
    assert [d["report_id"] for d in first["drafts"]] == [a] and first["unchanged"] == []
    assert _report(client, t, b)["theme_override"] == before and len(_report(client, t, b)["versions"]) == 1
    drain()
    # a second go in another colour changes the same draft, instead of adding one more
    _save(client, t, text="#123456")
    again = _apply(client, t, a)
    assert again["drafts_created"] == first["drafts_created"]
    drain()
    assert "--c-text: #123456" in _preview(client, t, a, first["drafts_created"][0])
    # published, and applied once more: the live page is in this design already
    r = client.post(_base(t, a, first["drafts_created"][0]) + "/publish", json={"confirm_reviewed": True})
    assert r.status_code == 200, r.text
    assert _apply(client, t, a) == {"drafts_created": [], "drafts": [], "unchanged": [a]}


def test_the_draft_starts_from_the_live_page_after_a_roll_back(admin_client, v2_on):  # noqa: F811
    client, t, _ = admin_client
    rid, live = _live(client, t, "web")
    newer = client.post(_base(t, rid, live) + "/draft").json()["id"]
    drain()
    assert client.post(_base(t, rid, newer) + "/publish", json={"confirm_reviewed": True}).status_code == 200
    with db.session(worker_context(t.id)) as s:            # rolled back to the first version
        s.get(Report, rid).live_version_id = live
    _save(client, t, text=TEXT)
    draft = _apply(client, t, rid)["drafts_created"][0]
    with db.session(worker_context(t.id)) as s:
        assert str(s.get(ReportVersion, draft).created_from_version_id) == live


def test_deleted_and_unknown_reports_are_left_alone(admin_client, v2_on):  # noqa: F811
    client, t, _ = admin_client
    rid, _ = _live(client, t, "web")
    with db.session(worker_context(t.id)) as s:
        s.get(Report, rid).deleted_at = datetime.now(timezone.utc)
    _save(client, t, text=TEXT)
    none = {"drafts_created": [], "drafts": [], "unchanged": []}
    assert _apply(client, t) == none
    assert _apply(client, t, rid, "00000000-0000-0000-0000-000000000000") == none


def test_the_workspace_header_and_logo_still_reach_a_report_it_was_applied_to(admin_client, v2_on):  # noqa: F811
    client, t, _ = admin_client
    rid, _ = _live(client, t, "web")
    _save(client, t, text=TEXT)
    _apply(client, t, rid)
    own = _report(client, t, rid)["theme_override"]
    assert set(own) == {"colors", "typography"}            # the rest keeps following the workspace
    with db.session(worker_context(t.id)) as s:
        st = settings_for(s, worker_context(t.id))
        assert design_for(st, own)[1]["colors"]["text"] == TEXT
