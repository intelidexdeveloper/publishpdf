"""Usage by PDF (app.usage_by_pdf): each PDF's pages and AI credits, adding up to the meters."""

from __future__ import annotations

import uuid


from app import ai_usage
from tests.conftest import add_member, make_tenant, make_user, sign_in
from app.tenancy import Role
from tests.test_page_meter import _create, _inspect, _pdf, _sys, workspace  # noqa: F401 - workspace is a fixture


def _uses(client, t, month=None):
    r = client.get(f"/api/tenants/{t.id}/usage/by-pdf", params={"month": month} if month else None)
    assert r.status_code == 200, r.text
    return r.json()


def _spend(ctx, credits: float, vid=None, feature="v2_read"):
    ai_usage.record(ctx, feature=feature, provider="gemini", model="m", input_tokens=0, output_tokens=round(credits * 4_000),
                    version_id=uuid.UUID(vid) if vid else None)


def _upload(client, t, pages, mark, period="q2"):
    r = _create(client, t, _inspect(client, t, _pdf(pages, mark)).json(), period)
    assert r.status_code == 201, r.text
    return r.json()["report_id"], r.json()["version"]["id"]


def test_each_pdf_has_its_pages_and_credits_and_they_add_up_to_the_meters(workspace):  # noqa: F811
    client, t, ctx = workspace
    a, av = _upload(client, t, 5, "a", "q1")
    b, bv = _upload(client, t, 9, "b", "q2")
    _spend(ctx, 10.4, av)
    _spend(ctx, 2.2, av, "page_layout")
    _spend(ctx, 3.3, bv)
    _spend(ctx, 0.5)                                         # not about one PDF
    u = _uses(client, t)
    by = {i["report_id"]: i for i in u["items"]}
    assert (by[a]["pdf_pages"], by[a]["pages"], by[a]["credits"]) == (5, 5, 12.6)
    assert [f["credits"] for f in by[a]["features"]] == [10.4, 2.2]
    assert (by[b]["pdf_pages"], by[b]["pages"], by[b]["credits"]) == (9, 9, 3.3)
    assert u["items"][-1]["report"] is None and u["items"][-1]["credits"] == 0.5
    plan = client.get(f"/api/tenants/{t.id}/plan").json()
    assert u["totals"] == {"pages": plan["pages"]["used"], "credits": plan["allowance"]["used"]} == {"pages": 14, "credits": 17}


def test_a_deleted_pdf_stays_and_a_failed_build_counts_credits_only(workspace):  # noqa: F811
    client, t, ctx = workspace
    a, av = _upload(client, t, 3, "a", "q1")
    b, bv = _upload(client, t, 4, "b", "q2")
    _spend(ctx, 1, bv)
    _sys("UPDATE report_versions SET status = 'needs_review' WHERE id = :v", v=av)
    _sys("UPDATE report_versions SET status = 'failed' WHERE id = :v", v=bv)
    assert client.delete(f"/api/tenants/{t.id}/reports/{a}").status_code < 300
    u = _uses(client, t)
    gone = next(i for i in u["items"] if i["deleted"])
    assert gone["report_id"] is None and gone["report"] and gone["pages"] == 3
    failed = next(i for i in u["items"] if i["report_id"] == b)
    assert failed["pages"] == 0 and failed["pdf_pages"] == 4 and failed["credits"] == 1
    assert u["totals"]["pages"] == client.get(f"/api/tenants/{t.id}/plan").json()["pages"]["used"] == 3


def test_an_earlier_month_is_its_own(workspace):  # noqa: F811
    client, t, ctx = workspace
    a, av = _upload(client, t, 3, "a")
    _spend(ctx, 2, av)
    # rows of a month long gone, written as the ledgers' owner would
    _sys("INSERT INTO ai_usage (tenant_id, version_id, feature, provider, model, input_tokens, output_tokens, usd, credits, ok, created_at) "
         "VALUES (:t, :v, 'chapters', 'gmi', 'm', 0, 0, 0, 7, true, '2026-03-31T23:59:00Z')", t=t.id, v=av)
    old = _uses(client, t, "2026-03")
    assert [(i["report_id"], i["pages"], i["credits"]) for i in old["items"]] == [(a, 0, 7)]
    assert _uses(client, t, "2026-04")["items"] == [] and _uses(client, t)["totals"]["credits"] == 2
    assert "2026-03" in old["months"]
    assert client.get(f"/api/tenants/{t.id}/usage/by-pdf", params={"month": "2026-13"}).status_code == 422


def test_another_workspace_sees_nothing_of_it(workspace, client):  # noqa: F811
    _, t, ctx = workspace
    _upload(client, t, 3, "a")
    other, u = make_tenant(), make_user()
    add_member(other, u, Role.client_admin)
    sign_in(client, u)
    assert _uses(client, other)["items"] == []
    assert client.get(f"/api/tenants/{t.id}/usage/by-pdf").status_code in (403, 404)



def test_the_trial_counts_from_its_start(client, monkeypatch):
    from app.config import get_settings
    from app.tenancy import tenant_context
    monkeypatch.setattr(get_settings(), "trial_enabled", True)
    t, u = make_tenant(), make_user()
    add_member(t, u, Role.client_admin)
    sign_in(client, u)
    _sys("UPDATE tenants SET trial_started_at = now() - interval '2 days' WHERE id = :t", t=t.id)
    _spend(tenant_context(u.id, t.id, Role.client_admin), 2)
    _sys("INSERT INTO ai_usage (tenant_id, feature, provider, model, input_tokens, output_tokens, usd, credits, ok, created_at) "
         "VALUES (:t, 'chapters', 'gmi', 'm', 0, 0, 0, 5, true, now() - interval '3 days')", t=t.id)
    out = _uses(client, t)
    assert out["trial"] and out["totals"]["credits"] == client.get(f"/api/tenants/{t.id}/plan").json()["allowance"]["used"] == 2
