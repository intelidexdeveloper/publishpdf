"""A live page in a new design is published directly: the checks of its figures stand (also after an
update of the app), only the new web page is checked, and nobody goes over approved figures again.
Anything else that changed still needs the review."""

from __future__ import annotations

import uuid

import pytest

from app import db, validation
from app.models import ReportVersion
from app.tenancy import system_context
from tests.test_design_after_publish import NEW, _design, _live, _public
from tests.test_pipeline_e2e import admin_client, drain  # noqa: F401 - admin_client is a fixture
from tests.test_v2_pipeline import _base, v2_on  # noqa: F401 - v2_on is a fixture


@pytest.mark.parametrize("edition", ["web", "exact"])
def test_only_the_new_page_is_checked_and_it_publishes_directly(admin_client, v2_on, monkeypatch, edition):  # noqa: F811
    client, t, _ = admin_client
    rid, live = _live(client, t, edition)
    before = client.get(_base(t, rid, live)).json()
    from app import pipeline
    monkeypatch.setattr(pipeline, "code_version", lambda: "an update of the app")
    monkeypatch.setattr(validation, "run_all", lambda *a, **k: pytest.fail("every check ran again"))
    copy = _design(client, t, rid, NEW)["version_id"]
    assert client.get(_base(t, rid, copy)).json()["steps"]["verify"] == "done"        # never back at Step 1
    drain()
    v = client.get(_base(t, rid, copy)).json()
    assert v["status"] == "needs_review" and v["same_figures_as_live"] is True
    for k in ("figures_checked", "blocking", "warnings"):
        assert v["validation"][k] == before["validation"][k], k
    assert _design(client, t, rid, "#0B6E4F")["version_id"] == copy                    # and changed once more
    drain()
    r = client.post(_base(t, rid, copy) + "/publish", json={})                         # no box to tick
    assert r.status_code == 200, r.text
    assert "--c-primary: #0B6E4F" in _public(client, t, rid)
    with db.session(system_context()) as s:
        a, b = s.get(ReportVersion, uuid.UUID(live)), s.get(ReportVersion, uuid.UUID(copy))
        assert b.review_confirmed_by == a.review_confirmed_by


def test_a_changed_figure_still_needs_the_review(admin_client, v2_on):  # noqa: F811
    client, t, _ = admin_client
    rid, live = _live(client, t, "web")
    copy = client.post(_base(t, rid, live) + "/draft").json()["id"]
    drain()
    with db.session(system_context()) as s:
        fid = next(iter(s.get(ReportVersion, uuid.UUID(copy)).schema_json["figures"]))
    r = client.post(_base(t, rid, copy) + f"/figures/{fid}", json={"action": "edit", "value": "987,654"})
    assert r.status_code == 200, r.text
    client.post(_base(t, rid, copy) + "/apply-changes")
    drain()
    assert client.get(_base(t, rid, copy)).json()["same_figures_as_live"] is False
    assert client.post(_base(t, rid, copy) + "/publish", json={}).status_code == 400


def test_the_page_itself_is_still_checked(admin_client, v2_on, monkeypatch):  # noqa: F811
    client, t, _ = admin_client
    rid, _live_id = _live(client, t, "web")
    from app.v2 import build
    bad = validation.Issue("rendered_page", "blocking", "A number on the page isn't the report's.")
    monkeypatch.setattr(build, "web_page_check", lambda *a, **k: ([bad], []))
    copy = _design(client, t, rid, NEW)["version_id"]
    drain()
    assert client.get(_base(t, rid, copy)).json()["status"] == "validation_issues"
    assert client.post(_base(t, rid, copy) + "/publish", json={"confirm_reviewed": True}).status_code == 409


def test_a_first_version_needs_the_review(admin_client, v2_on):  # noqa: F811
    from tests.test_exact_edition import _create, _inspect
    from tests.test_v2_pipeline import _pdf
    client, t, _ = admin_client
    rid, vid = _create(client, t, _inspect(client, t, _pdf()), edition="web")
    drain()
    assert client.get(_base(t, rid, vid)).json()["same_figures_as_live"] is False
    assert client.post(_base(t, rid, vid) + "/publish", json={}).status_code in (400, 409)
