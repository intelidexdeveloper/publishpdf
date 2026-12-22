"""Fixes from the PublishPDF testers' tracker (Dec 2026): general (non-financial) documents, the
Editor role, the credit estimate before a build, and "Edit a copy" asked twice."""

from __future__ import annotations

import pytest

from app import estimates, plans, validation
from app.reports import NO_CURRENCY, ReportError, validate_metadata
from app.tenancy import Context, Role
from tests.conftest import add_member, make_tenant, make_user, sign_in
from tests.test_pipeline_e2e import admin_client, drain, upload  # noqa: F401

pytestmark = pytest.mark.usefixtures("old_reader")

BASE = {"company_name": "Acme Learning", "fiscal_year": "2026", "period": "fy"}


# ------------------------------------------------------------------ general documents

def test_a_general_document_needs_no_currency_or_unit():
    out = validate_metadata({**BASE, "report_type": "general"})
    assert out["currency"] == NO_CURRENCY and out["reporting_unit"] == ""


def test_a_general_document_may_still_name_them_and_they_are_checked():
    out = validate_metadata({**BASE, "report_type": "general", "currency": "INR", "reporting_unit": "₹ crore"})
    assert (out["currency"], out["reporting_unit"]) == ("INR", "₹ crore")
    with pytest.raises(ReportError):
        validate_metadata({**BASE, "report_type": "general", "currency": "INR"})       # a currency, no unit


def test_a_financial_report_still_needs_them():
    with pytest.raises(ReportError):
        validate_metadata({**BASE, "report_type": "annual_report"})


def test_the_money_checks_skip_a_general_document():
    table = {"type": "table", "id": "t1", "unit": None, "columns": [{"label": "2026", "period": None}],
             "rows": [{"label": "Students", "cells": ["f1"]}]}
    schema = {"metadata": {"report_type": "general", "reporting_unit": "", "reporting_unit_canonical": ""},
              "sections": [{"id": "s1", "blocks": [table]}], "figures": {}}
    assert validation.check_period_unit(schema) == []


# ------------------------------------------------------------------ the Editor role

def test_an_editor_works_on_reports_but_does_not_run_the_workspace():
    ed = Context(user_id=None, tenant_id=None, role=Role.client_editor)
    for p in ("report.view", "report.upload", "report.edit_figure", "report.publish", "theme.manage"):
        assert ed.can(p), p
    for p in ("team.manage", "domain.manage", "analytics.manage", "audit.view", "report.delete", "settings.manage"):
        assert not ed.can(p), p


def test_an_admin_can_invite_an_editor_and_the_editor_can_upload(client):
    t = make_tenant()
    admin, editor = make_user(), make_user()
    add_member(t, admin, Role.client_admin)
    sign_in(client, admin)
    r = client.post(f"/api/tenants/{t.id}/invites", json={"email": "ed-" + editor.email, "role": "client_editor"})
    assert r.status_code in (200, 201), r.text
    assert r.json()["role"] == "client_editor"
    client.cookies.clear()
    add_member(t, editor, Role.client_editor)
    sign_in(client, editor)
    up = upload(client, t, "acme_q2fy26_results.pdf")
    assert up["report_id"]
    assert client.put(f"/api/tenants/{t.id}/settings", json={"disclaimer": "x"}).status_code == 403


# ------------------------------------------------------------------ credits before a build

def test_with_no_history_the_estimate_is_the_typical_rate_give_or_take():
    est = estimates.credits(None, 50)
    assert est["basis"] == "typical"
    assert est["low"] < 50 * plans.CREDITS_PER_PAGE < est["high"]
    assert est["label"].startswith("About ") and "–" in est["label"]


def test_the_upload_screen_gets_a_credit_estimate(admin_client):
    client, t, _ = admin_client
    from tests.test_pipeline_e2e import CORPUS
    data = (CORPUS / "acme_q2fy26_results.pdf").read_bytes()
    r = client.post(f"/api/tenants/{t.id}/reports/inspect", files={"file": ("a.pdf", data, "application/pdf")})
    assert r.status_code == 200, r.text
    est = r.json()["credit_estimate"]
    assert 1 <= est["low"] <= est["high"] and est["label"].endswith("credits")


def test_the_same_pdf_always_gets_the_same_estimate(admin_client, monkeypatch):
    # Estimates learn from recent builds; the same PDF must not say a new time after each one.
    client, t, _ = admin_client
    from tests.test_pipeline_e2e import CORPUS
    data = (CORPUS / "acme_q2fy26_results.pdf").read_bytes()

    def ask():
        r = client.post(f"/api/tenants/{t.id}/reports/inspect", files={"file": ("a.pdf", data, "application/pdf")})
        assert r.status_code == 200, r.text
        return r.json()["estimates"], r.json()["credit_estimate"]

    first = ask()
    monkeypatch.setattr(estimates, "_per_page_history", lambda *a, **k: 90.0)      # builds got much slower
    monkeypatch.setattr(estimates, "_credits_per_page_history", lambda s: [9.0, 9.0, 9.0])
    assert ask() == first
    monkeypatch.setattr(estimates, "_KEPT", {})                                    # another server process
    assert ask() == first
    vid = upload(client, t, "acme_q2fy26_results.pdf")
    v = client.get(f"/api/tenants/{t.id}/reports/{vid['report_id']}/versions/{vid['version']['id']}").json()
    assert v["status"] == "processing" and v["estimate_seconds"] == first[0][v["edition"]]["seconds"]


# ------------------------------------------------------------------ Edit a copy, asked twice

def test_edit_a_copy_twice_gives_the_same_copy(admin_client):
    client, t, _ = admin_client
    up = upload(client, t, "acme_q2fy26_results.pdf")
    drain()
    rid, vid = up["report_id"], up["version"]["id"]
    r = client.post(f"/api/tenants/{t.id}/reports/{rid}/versions/{vid}/publish", json={"confirm_reviewed": True})
    assert r.status_code == 200, r.text
    drain()
    first = client.post(f"/api/tenants/{t.id}/reports/{rid}/versions/{vid}/draft")
    second = client.post(f"/api/tenants/{t.id}/reports/{rid}/versions/{vid}/draft")
    assert first.status_code in (200, 201) and second.status_code in (200, 201), (first.text, second.text)
    assert first.json()["id"] == second.json()["id"]
    drain()
    copy = client.get(f"/api/tenants/{t.id}/reports/{rid}/versions/{first.json()['id']}").json()
    assert copy["steps"]["verify"] == "done"              # its checks carried over: no Step 1 again
