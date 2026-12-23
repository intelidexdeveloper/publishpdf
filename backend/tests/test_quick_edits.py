"""Correcting a figure is quick: the check after it reads only the changed figure off its page again
(the others' OCR readings are kept, and give exactly the same findings), a report never waits
between its steps, and "Waiting to start" is only said when nothing has started."""

from __future__ import annotations

import uuid

import pymupdf
import pytest
from sqlalchemy import select, text

from app import db, estimates, jobs, validation
from app.models import Job, ValidationIssue
from app.tenancy import system_context
from tests.test_design_after_publish import _live
from tests.test_exact_edition import _create, _inspect
from tests.test_pipeline_e2e import admin_client, drain  # noqa: F401 - admin_client is a fixture
from tests.test_v2_pipeline import _base, _pdf, v2_on  # noqa: F401 - v2_on is a fixture


@pytest.fixture
def read_figs(monkeypatch):
    """The values of the figures each OCR re-read was asked for."""
    asked: list[list[str]] = []
    real = validation.reextraction_reads

    def spy(figs, doc, workers):
        asked.append([f["raw"] for f in figs])
        return real(figs, doc, workers)
    monkeypatch.setattr(validation, "reextraction_reads", spy)
    return asked


def _findings(vid: str) -> list[tuple]:
    with db.session(system_context()) as s:
        rows = s.scalars(select(ValidationIssue).where(ValidationIssue.version_id == uuid.UUID(vid))).all()
        run = max((r.run_no for r in rows), default=0)
        return sorted((r.check_name, r.severity, r.fid or "", r.message, r.actual or "") for r in rows if r.run_no == run)


def _edit(client, b: str, raw: str, value: str) -> None:
    figs = client.get(b + "/schema").json()["figures"]
    fid = next(k for k, f in figs.items() if f["raw"] == raw)
    r = client.post(f"{b}/figures/{fid}", json={"action": "edit", "value": value})
    assert r.status_code == 200, r.text
    assert client.post(f"{b}/apply-changes").status_code == 202


def test_a_correction_reads_only_its_own_figure_again(admin_client, v2_on, read_figs, monkeypatch):  # noqa: F811
    from app import pipeline
    client, t, _ = admin_client
    rid, vid = _create(client, t, _inspect(client, t, _pdf()), edition="exact")
    drain()
    b = _base(t, rid, vid)
    assert sum(map(len, read_figs)) > 3
    read_figs.clear()
    _edit(client, b, "812.40", "999.99")               # not what the page prints
    drain()
    assert read_figs == [["999.99"]]
    kept = _findings(vid)
    assert any(c == "re_extraction" and sev == "blocking" for c, sev, *_ in kept)    # the wrong value is still caught
    # the same findings as reading every figure again
    monkeypatch.setattr(pipeline, "_kept_ocr_reads", lambda ctx, sha: {})
    read_figs.clear()
    _edit(client, b, "999.99", "812.40")
    drain()
    _edit(client, b, "812.40", "999.99")
    drain()
    assert len(read_figs[-1]) > 3 and _findings(vid) == kept


def test_another_build_of_the_app_reads_every_figure_again(admin_client, v2_on, read_figs, monkeypatch):  # noqa: F811
    from app import pipeline
    client, t, _ = admin_client
    rid, vid = _create(client, t, _inspect(client, t, _pdf()), edition="exact")
    drain()
    read_figs.clear()
    monkeypatch.setattr(pipeline, "code_version", lambda: "another-build")
    _edit(client, _base(t, rid, vid), "812.40", "812.41")
    drain()
    assert sum(map(len, read_figs)) > 3


def test_readings_cut_short_by_a_failed_batch_are_not_kept(monkeypatch):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 100), "123.45", fontsize=11)
    fig = {"id": "f1", "raw": "123.45", "kind": "number", "status": "active", "method": "text_layer",
           "source": {"page": 1, "bbox": [72, 90, 108, 103]}}
    known: dict = {}
    real = validation.ocr.read_batch
    monkeypatch.setattr(validation.ocr, "read_batch", lambda *a, **k: (_ for _ in ()).throw(TimeoutError()))
    validation.check_reextraction({"figures": {"f1": fig}}, doc, workers=1, known_reads=known)
    assert known == {}
    monkeypatch.setattr(validation.ocr, "read_batch", real)
    validation.check_reextraction({"figures": {"f1": fig}}, doc, workers=1, known_reads=known)
    assert list(known) == [validation.read_key(fig)]
    assert validation.read_key({**fig, "raw": "123.46"}) not in known


def test_a_slot_carries_on_with_the_same_report(admin_client, v2_on, monkeypatch):  # noqa: F811
    import app.pipeline  # noqa: F401 - registers the handlers
    client, t, _ = admin_client
    drain()
    _, first = _create(client, t, _inspect(client, t, _pdf()), edition="exact")
    _, second = _create(client, t, _inspect(client, t, _pdf()), edition="exact")
    monkeypatch.setattr(jobs, "_peak_mb", lambda: 100.0)
    assert jobs.run_one("slot") and jobs.run_next_steps("slot") == 2          # its render and its checks
    assert client.get(f"/api/tenants/{t.id}/reports").status_code == 200

    def state(vid):
        with db.session(system_context()) as s:
            return {j.kind: j.status for j in s.scalars(select(Job).where(Job.version_id == uuid.UUID(vid)))}
    assert state(first)["pipeline.validate"] == "succeeded" and state(second) == {"pipeline.extract": "queued"}
    # a slot that has grown large leaves the rest to a fresh one
    monkeypatch.setattr(jobs, "_peak_mb", lambda: 5000.0)
    assert jobs.run_one("slot") and jobs.run_next_steps("slot") == 0
    drain()
    assert state(second)["pipeline.validate"] == "succeeded"


def test_page_pictures_wait_for_the_checks_and_never_read_as_waiting_to_start(admin_client, v2_on):  # noqa: F811
    import app.pipeline  # noqa: F401
    client, t, _ = admin_client
    drain()
    rid, vid = _create(client, t, _inspect(client, t, _pdf()), edition="exact")
    assert client.get(_base(t, rid, vid)).json()["queue"]["waiting"] is True       # nothing has started
    assert jobs.run_one("w") and jobs.run_one("w")                                 # read, built
    with db.session(system_context()) as s:                                        # the checks are running
        s.execute(text("UPDATE jobs SET status = 'running', locked_at = now(), started_at = now() "
                       "WHERE version_id = :v AND kind = 'pipeline.validate'"), {"v": vid})
        assert s.scalar(text("SELECT count(*) FROM jobs WHERE kind = 'pipeline.page_images' AND status = 'queued' "
                             "AND tenant_id = :t"), {"t": t.id}) == 1
    assert client.get(_base(t, rid, vid)).json()["queue"] is None
    with db.session(system_context()) as s:
        s.execute(text("UPDATE jobs SET status = 'queued', locked_at = NULL WHERE version_id = :v "
                       "AND kind = 'pipeline.validate'"), {"v": vid})
    assert jobs.run_one("w") and jobs._LAST_KIND[0] == "pipeline.validate"
    drain()


def test_a_copy_of_a_live_page_leaves_step_1_done(admin_client, v2_on):  # noqa: F811
    client, t, _ = admin_client
    rid, live = _live(client, t, "exact")
    copy = client.post(_base(t, rid, live) + "/draft").json()["id"]
    v = client.get(_base(t, rid, copy)).json()
    assert v["status"] == "processing" and v["steps"]["verify"] == "done"
    drain()


def test_a_new_pdf_is_not_estimated_from_quick_checks(admin_client, v2_on):  # noqa: F811
    client, t, _ = admin_client
    rid, vid = _create(client, t, _inspect(client, t, _pdf()), edition="exact")
    drain()
    b = _base(t, rid, vid)
    for a, z in (("812.40", "812.41"), ("812.41", "812.42"), ("812.42", "812.43")):
        _edit(client, b, a, z)
        drain()
    from app.tenancy import worker_context
    with db.session(worker_context(t.id)) as s:
        assert estimates._per_page_history(s, "validate") is not None              # 4 checks
        assert estimates._per_page_history(s, "validate", first=True) is None      # only 1 read everything
