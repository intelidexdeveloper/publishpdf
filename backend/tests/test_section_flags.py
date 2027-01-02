"""Flags on a section (no figure): each one is its own question, so answering one never answers another."""

from __future__ import annotations

import uuid

import pytest

from app import db
from app.models import ValidationIssue
from app.tenancy import system_context
from tests.test_pipeline_e2e import admin_client, drain, upload  # noqa: F401

pytestmark = pytest.mark.usefixtures("old_reader")

SERIOUS = "The revenue table is wrong, do not publish"


@pytest.fixture
def report(admin_client):  # noqa: F811
    """A report with nothing left to decide, so only the flags a test adds can block it."""
    client, t, _ = admin_client
    up = upload(client, t, "acme_q2fy26_results.pdf", period="h1")
    drain()
    base = f"/api/tenants/{t.id}/reports/{up['report_id']}/versions/{up['version']['id']}"
    assert not _open(client, base)
    sections = [x["id"] for x in client.get(f"{base}/schema").json()["sections"]]
    return client, t, base, sections


def _open(client, base) -> list[dict]:
    got = client.get(f"{base}/issues", params={"status": "open", "severity": "blocking"})
    assert got.status_code == 200, got.text
    return got.json()["issues"]


def _flag(client, base, note, **where) -> dict:
    r = client.post(f"{base}/flags", json={"note": note, **where})
    assert r.status_code == 201, r.text
    return r.json()


def _answer(client, base, issue, way):
    if way == "one":
        r = client.post(f"{base}/issues/{issue['id']}/resolve", json={"action": "confirm"})
    else:
        r = client.post(f"{base}/issues/review", json={"items": [{"issue_id": issue["id"], "action": "confirm"}]})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("way", ["one", "list"])
def test_answering_one_section_flag_leaves_the_others_open(report, way):
    client, _, base, sections = report
    minor = _flag(client, base, "Small typo in the heading", section_id=sections[0])
    same_section = _flag(client, base, SERIOUS, section_id=sections[0])
    elsewhere = _flag(client, base, "Small typo in the heading", section_id=sections[1])
    _answer(client, base, minor, way)
    assert {i["id"] for i in _open(client, base)} == {same_section["id"], elsewhere["id"]}
    drain()                                                   # (and the re-check keeps them)
    assert {i["id"] for i in _open(client, base)} == {same_section["id"], elsewhere["id"]}
    assert client.post(f"{base}/publish", json={"confirm_reviewed": True}).status_code == 409
    for i in (same_section, elsewhere):
        _answer(client, base, i, way)
        drain()
    assert _open(client, base) == [] and client.get(base).json()["status"] == "needs_review"
    r = client.post(f"{base}/publish", json={"confirm_reviewed": True})
    assert r.status_code < 300, r.text


@pytest.mark.parametrize("way", ["one", "list"])
def test_copies_of_the_same_flag_are_answered_together(report, way):
    """Older versions hold a copy of a flag for each run; one answer still covers them all."""
    client, t, base, sections = report
    flag = _flag(client, base, SERIOUS, section_id=sections[0])
    with db.session(system_context()) as s:
        i = s.get(ValidationIssue, uuid.UUID(flag["id"]))
        s.add(ValidationIssue(tenant_id=t.id, version_id=i.version_id, run_no=i.run_no, check_name=i.check_name,
                              severity=i.severity, section_id=i.section_id, message=i.message))
    assert len(_open(client, base)) == 2
    _answer(client, base, flag, way)
    assert _open(client, base) == []


@pytest.mark.parametrize("way", ["one", "list"])
def test_deciding_a_figure_still_answers_every_flag_on_it(report, way):
    client, _, base, sections = report
    fid = next(iter(client.get(f"{base}/schema").json()["figures"]))
    first = _flag(client, base, "Is this right?", fid=fid)
    _flag(client, base, "Please double-check", fid=fid)
    section = _flag(client, base, SERIOUS, section_id=sections[0])
    _answer(client, base, first, way)
    assert [i["id"] for i in _open(client, base)] == [section["id"]]
    assert client.get(base).json()["status"] == "validation_issues"


def test_a_flag_raised_after_an_answer_waits_for_its_own(report):
    """Answering one thing re-applies every earlier decision: none of them may close a newer flag."""
    client, _, base, sections = report
    fids = list(client.get(f"{base}/schema").json()["figures"])
    _answer(client, base, _flag(client, base, "Please check", section_id=sections[0]), "one")
    assert client.post(f"{base}/figures/{fids[0]}", json={"action": "confirm"}).status_code == 200
    again = _flag(client, base, "Please check", section_id=sections[0])
    figure = _flag(client, base, "This figure is wrong", fid=fids[0])
    _answer(client, base, _flag(client, base, "Something else", section_id=sections[1]), "one")
    drain()
    assert {i["id"] for i in _open(client, base)} == {again["id"], figure["id"]}
    assert client.post(f"{base}/publish", json={"confirm_reviewed": True}).status_code == 409
