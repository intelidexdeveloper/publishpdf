"""Changing the design of a page that is already live: the copy it is made in starts from the live
page's own drawing (only the design is built, never the pages again), and the design chosen last is
the one on the page, also when two workers build the same version at once."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app import db, jobs
from app.models import Job, ReportVersion
from app.render import site_exact
from app.tenancy import system_context
from tests.test_exact_edition import _create, _inspect
from tests.test_pipeline_e2e import admin_client, drain  # noqa: F401 - admin_client is a fixture
from tests.test_v2_pipeline import _base, _pdf, v2_on  # noqa: F401 - v2_on is a fixture

NEW, NEWER = "#C2185B", "#0B6E4F"


def _live(client, t, edition: str) -> tuple[str, str]:
    rid, vid = _create(client, t, _inspect(client, t, _pdf()), edition=edition)
    drain()
    base = _base(t, rid, vid)
    for i in client.get(f"{base}/issues", params={"status": "open"}).json()["issues"]:
        client.post(f"{base}/issues/{i['id']}/resolve", json={"action": "confirm"})
    drain()
    r = client.post(f"{base}/publish", json={"confirm_reviewed": True})
    assert r.status_code == 200, r.text
    return rid, vid


def _design(client, t, rid, primary: str) -> dict:
    own = client.get(f"/api/tenants/{t.id}/reports/{rid}").json()["theme_override"]
    r = client.post(f"/api/tenants/{t.id}/reports/{rid}/design/apply",
                    json={"theme_override": {**own, "colors": {**own["colors"], "primary": primary}}})
    assert r.status_code == 200, r.text
    return r.json()


def _preview(client, t, rid, vid) -> str:
    return client.get(_base(t, rid, vid) + "/preview").text


def _public(client, t, rid) -> str:
    from app.public import app as public_app, clear_caches
    clear_caches()
    path = client.get(f"/api/tenants/{t.id}/reports/{rid}").json()["path"]
    return TestClient(public_app).get(path, headers={"host": f"{t.slug}.preview.platform.example.com"}).text


def _renders(vid: str) -> list[dict]:
    with db.session(system_context()) as s:
        return [j.result or {} for j in s.scalars(select(Job).where(
            Job.version_id == uuid.UUID(vid), Job.kind == "pipeline.render").order_by(Job.created_at))]


def test_a_new_design_on_a_live_page_never_draws_its_pages_again(admin_client, v2_on, monkeypatch):  # noqa: F811
    client, t, _ = admin_client
    rid, live = _live(client, t, "exact")
    monkeypatch.setattr(site_exact, "draw_pages", lambda *a, **k: pytest.fail("the pages were drawn again"))
    copy = client.post(_base(t, rid, live) + "/draft").json()["id"]      # "Edit this page"
    drain()
    assert client.get(_base(t, rid, copy)).json()["status"] == "needs_review"
    assert _design(client, t, rid, NEW)["version_id"] == copy
    drain()
    assert [r["artwork"] for r in _renders(copy)] == ["reused"] * len(_renders(copy))
    assert f"--c-primary: {NEW}" in _preview(client, t, rid, copy)
    assert f"--c-primary: {NEW}" not in _public(client, t, rid)          # live only once published
    r = client.post(_base(t, rid, copy) + "/publish", json={"confirm_reviewed": True})
    assert r.status_code == 200, r.text
    page = _public(client, t, rid)
    assert f"--c-primary: {NEW}" in page and page.count('class="exact-page"') == 3


@pytest.mark.parametrize("edition", ["exact", "web"])
def test_a_slower_build_in_the_old_design_never_wins(admin_client, v2_on, monkeypatch, edition):  # noqa: F811
    """Two workers: one is still building the page in a design when a newer one is applied. The newer
    build waits its turn, the older page is dropped, and the page ends in the newest design."""
    from app import pipeline
    client, t, _ = admin_client
    rid, live = _live(client, t, edition)
    vid = _design(client, t, rid, NEW)["version_id"]
    store, state = pipeline._store_bundle, {"first": True}

    def slow_first(*a, **k):
        if state.pop("first", None):
            assert _design(client, t, rid, NEWER)["rebuilt"] is True
            assert not jobs.run_one("other-worker")       # it waits for this one: they write the same files
        return store(*a, **k)
    monkeypatch.setattr(pipeline, "_store_bundle", slow_first)
    drain()
    assert [("skipped" in r) for r in _renders(vid)] == [True, False]
    v = client.get(_base(t, rid, vid)).json()
    assert f"--c-primary: {NEWER}" in _preview(client, t, rid, vid)
    assert v["design"]["state"] == "applied" and v["status"] == "needs_review", (v["design"], v["status"])
    with db.session(system_context()) as s:
        row = s.get(ReportVersion, uuid.UUID(vid))
        assert row.validated_bundle_sha256 == row.bundle_sha256


def test_the_web_look_measures_the_pdf_once(admin_client, v2_on, monkeypatch):  # noqa: F811
    """What the web look measures on the PDF's pages is the same in every design: a new design on a
    live page asks nothing again, and its page differs from the live one in the design alone."""
    from app.render import site_v2
    client, t, _ = admin_client
    rid, live = _live(client, t, "web")
    first = _preview(client, t, rid, live)
    for name in ("_faded", "picture_seen", "printed_unlike_file"):
        monkeypatch.setattr(site_v2, name, lambda *a, _n=name, **k: pytest.fail(f"{_n} measured again"))
    old = client.get(f"/api/tenants/{t.id}/reports/{rid}").json()["theme_override"]["colors"]["primary"]
    copy = _design(client, t, rid, NEW)["version_id"]
    drain()
    assert f"--c-primary: {NEW}" in _preview(client, t, rid, copy) and old != NEW
    body = lambda h: h.split("<main", 1)[-1].split("</main>")[0].replace(live, "V").replace(copy, "V")  # noqa: E731
    assert body(first) == body(_preview(client, t, rid, copy))


def test_a_long_ai_check_never_holds_a_design_change_up(admin_client, v2_on):  # noqa: F811
    """Only the steps that write the page wait for each other: a running AI check doesn't."""
    client, t, _ = admin_client
    rid, _live_id = _live(client, t, "exact")
    copy = _design(client, t, rid, NEW)["version_id"]
    with db.session(system_context()) as s:
        s.execute(text("INSERT INTO jobs (id, tenant_id, version_id, kind, payload, status, locked_at, locked_by, idempotency_key) "
                       "VALUES (gen_random_uuid(), :t, :v, 'pipeline.ai_check', '{}', 'running', now(), 'other', 'busy-ai')"),
                  {"t": str(t.id), "v": copy})
    drain()
    assert f"--c-primary: {NEW}" in _preview(client, t, rid, copy)
