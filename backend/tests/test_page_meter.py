"""PDF pages counted against the plan (app.page_meter): a 50-page PDF uses 50, once."""

from __future__ import annotations

import threading
import uuid

import pymupdf
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app import ai_usage, db, page_meter, plans
from app.config import get_settings
from app.reports import ReportError
from app.tenancy import Role, system_context, tenant_context
from tests.conftest import add_member, make_tenant, make_user, sign_in


def _pdf(pages: int, mark: str = "") -> bytes:
    doc = pymupdf.open()
    for n in range(pages):
        page = doc.new_page()
        page.insert_text((72, 100), f"Acme Industries Limited quarterly results {mark} page {n + 1}", fontsize=14)
        page.insert_text((72, 140), "Revenue from operations 1,234.5 crore", fontsize=11)
    data = doc.tobytes()
    doc.close()
    return data


def _sys(q: str, **kw):
    with db.session(system_context()) as s:
        r = s.execute(text(q), kw)
        return r.first() if r.returns_rows else None


@pytest.fixture
def workspace(client):
    """A Starter workspace: 500 AI credits and 450 pages a month."""
    t = make_tenant("Acme Industries Limited")
    u = make_user()
    add_member(t, u, Role.client_admin)
    sign_in(client, u)
    _sys("UPDATE tenants SET plan = 'starter', ai_monthly_credit_limit = 500 WHERE id = :t", t=t.id)
    return client, t, tenant_context(u.id, t.id, Role.client_admin)


def _pages(client, t) -> dict:
    return client.get(f"/api/tenants/{t.id}/plan").json()["pages"]


def _inspect(client, t, pdf: bytes):
    return client.post(f"/api/tenants/{t.id}/reports/inspect", files={"file": ("acme.pdf", pdf, "application/pdf")})


def _create(client, t, ins, period="q2"):
    shown = next(o["max_credits"] for o in ins["build_options"]["options"] if o["mode"] == "layout")
    return client.post(f"/api/tenants/{t.id}/reports/create", json={
        "source_file_id": ins["source_file_id"], "company_name": "Acme Industries Limited",
        "report_type": "quarterly_results", "fiscal_year": 2026, "period": period, "currency": "INR",
        "reporting_unit": "₹ crore", "build_mode": "layout", "credits_shown": shown})


def _use(ctx, pages: int) -> None:
    """Pages used by earlier PDFs this month."""
    with db.session(ctx) as s:
        s.execute(text("INSERT INTO page_ledger (tenant_id, kind, pages) VALUES (:t, 'usage', :p)"),
                  {"t": ctx.tenant_id, "p": pages})


def _add(t, pages: int) -> None:
    _sys("INSERT INTO page_ledger (tenant_id, kind, added) VALUES (:t, 'opening', :a)", t=t.id, a=pages)


def _credits_used(ctx, credits: int) -> None:
    ai_usage.record(ctx, feature="ai_check", provider="gemini", model="m", input_tokens=0, output_tokens=credits * 4_000)


def test_a_50_page_pdf_uses_50_pages(workspace):
    client, t, ctx = workspace
    assert _pages(client, t) == {"limit": 450, "used": 0, "remaining": 450, "added": 0, "available": 450}
    r = _inspect(client, t, _pdf(50))
    assert r.status_code == 200, r.text
    assert r.json()["pages"]["needed"] == 50 and _pages(client, t)["used"] == 0      # looking costs nothing
    made = _create(client, t, r.json())
    assert made.status_code == 201, made.text
    assert _pages(client, t) == {"limit": 450, "used": 50, "remaining": 400, "added": 0, "available": 400}
    _credits_used(ctx, 7)                                                            # AI work moves credits only
    st = client.get(f"/api/tenants/{t.id}/plan").json()
    assert st["pages"]["used"] == 50 and st["allowance"]["used"] == 7
    h = client.get(f"/api/tenants/{t.id}/pages/history").json()
    assert h["total"] == 1 and h["items"][0]["pages"] == 50 and h["items"][0]["report_id"] == made.json()["report_id"]


def test_a_failed_build_does_not_count_and_deleting_does_not_hand_back(workspace):
    client, t, _ = workspace
    made = _create(client, t, _inspect(client, t, _pdf(3)).json()).json()
    vid = made["version"]["id"]
    _sys("UPDATE report_versions SET status = 'failed' WHERE id = :v", v=vid)
    assert _pages(client, t)["used"] == 0 and client.get(f"/api/tenants/{t.id}/pages/history").json()["total"] == 0
    _sys("UPDATE report_versions SET status = 'needs_review' WHERE id = :v", v=vid)   # built again
    assert _pages(client, t)["used"] == 3
    assert client.delete(f"/api/tenants/{t.id}/reports/{made['report_id']}").status_code < 300
    assert _pages(client, t)["used"] == 3
    assert client.get(f"/api/tenants/{t.id}/pages/history").json()["items"][0]["report_id"] is None


def test_a_design_copy_does_not_count(workspace):
    client, t, ctx = workspace
    from app.models import ReportVersion
    from app.reports import new_draft_from
    made = _create(client, t, _inspect(client, t, _pdf(4)).json()).json()
    with db.session(ctx) as s:
        v = s.get(ReportVersion, uuid.UUID(made["version"]["id"]))
        v.schema_json = {"metadata": {"version": 1}, "figures": {}, "sections": []}
        s.flush()
        new_draft_from(s, ctx, v, design_only=True)
    assert _pages(client, t)["used"] == 4


def test_too_few_pages_left_is_said_before_any_details_are_asked(workspace):
    client, t, ctx = workspace
    _use(ctx, 440)
    r = _inspect(client, t, _pdf(12))
    assert r.status_code == 402 and r.json()["field"] == "upgrade"
    assert r.json()["detail"].startswith("This PDF has 12 pages, but you have 10 pages left in your plan.")
    ins = _inspect(client, t, _pdf(10)).json()
    _use(ctx, 5)                                    # someone else uploads meanwhile
    assert _create(client, t, ins).status_code == 402
    assert _sys("SELECT count(*) AS n FROM reports WHERE tenant_id = :t", t=t.id).n == 0


def test_bought_pages_are_used_after_the_plans(workspace):
    client, t, ctx = workspace
    _use(ctx, 445)
    _add(t, 20)
    assert _create(client, t, _inspect(client, t, _pdf(12)).json()).status_code == 201
    assert _pages(client, t) == {"limit": 450, "used": 450, "remaining": 0, "added": 13, "available": 13}
    assert client.get(f"/api/tenants/{t.id}/pages/history").json()["items"][0]["from_added"] == 7
    assert client.get(f"/api/tenants/{t.id}/credits").json()["pages"] == 13
    r = _inspect(client, t, _pdf(14))
    assert r.status_code == 402 and "0 pages left in your plan and 13 pages you added" in r.json()["detail"]


def test_a_new_pdf_needs_credits_as_well_as_pages(workspace):
    client, t, ctx = workspace
    ins = _inspect(client, t, _pdf(2)).json()
    _credits_used(ctx, 500)
    for r in (client.post(f"/api/tenants/{t.id}/reports/upload-url", json={"filename": "a.pdf", "size_bytes": 1000}),
              _inspect(client, t, _pdf(2)), _create(client, t, ins)):
        assert r.status_code == 402 and r.json()["field"] == "upgrade" and "AI credits are used up" in r.json()["detail"]
    _sys("UPDATE tenants SET credit_balance = 5 WHERE id = :t", t=t.id)              # bought credits carry on
    assert _create(client, t, ins).status_code == 201


def test_a_new_month_starts_again(workspace):
    client, t, ctx = workspace
    _sys("""INSERT INTO page_ledger (tenant_id, kind, pages, created_at)
            VALUES (:t, 'usage', 450, date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' - interval '1 second')""", t=t.id)
    assert _pages(client, t)["remaining"] == 450


def test_no_credit_limit_means_no_page_limit(workspace):
    client, t, _ = workspace
    _sys("UPDATE tenants SET plan = 'enterprise', ai_monthly_credit_limit = NULL WHERE id = :t", t=t.id)
    assert _create(client, t, _inspect(client, t, _pdf(6)).json()).status_code == 201
    assert _pages(client, t) == {"limit": None, "used": 6, "remaining": None, "added": 0, "available": None}


def test_the_trial_counts_the_pages_it_builds(client, monkeypatch):
    cfg = get_settings()
    for k, v in {"trial_enabled": True, "trial_days": 7, "trial_daily_pdfs": 3, "trial_pages": 10, "trial_credits": 150}.items():
        monkeypatch.setattr(cfg, k, v)
    t, u = make_tenant("Acme Industries Limited"), make_user()
    add_member(t, u, Role.client_admin)
    sign_in(client, u)
    ins = _inspect(client, t, _pdf(14)).json()
    assert ins["pages"]["needed"] == 10
    assert _create(client, t, ins).status_code == 201
    # the trial's own terms (10 pages x 3 PDFs x 7 days): pages never end it early
    assert _pages(client, t) == {"limit": 210, "used": 10, "remaining": 200, "added": 0, "available": 200}


def test_two_uploads_at_once_cannot_both_take_the_last_pages(workspace):
    client, t, ctx = workspace
    ids = [uuid.UUID(_create(client, t, _inspect(client, t, _pdf(1, str(i))).json(), f"q{i}").json()["version"]["id"]) for i in (1, 2)]
    # (two versions whose pages aren't counted yet, and room for one of them)
    owner_rows = _sys("SELECT count(*) AS n FROM page_ledger WHERE tenant_id = :t", t=t.id).n
    assert owner_rows == 2 and len(ids) == 2
    _use(ctx, 440)                                                                   # 8 left
    results, gate = [], threading.Barrier(2)

    def go():
        gate.wait()
        try:
            with db.session(ctx) as s:
                page_meter.charge(s, ctx, None, 6)
            results.append("counted")
        except ReportError:
            results.append("refused")

    threads = [threading.Thread(target=go) for _ in range(2)]
    [x.start() for x in threads]
    [x.join() for x in threads]
    assert sorted(results) == ["counted", "refused"] and _pages(client, t)["remaining"] == 2


def test_a_workspace_cannot_give_itself_pages_or_see_anothers(workspace):
    client, t, ctx = workspace
    with pytest.raises(DBAPIError), db.session(ctx) as s:
        s.execute(text("INSERT INTO page_ledger (tenant_id, kind, added) VALUES (:t, 'purchase', 999)"), {"t": t.id})
    with pytest.raises(DBAPIError), db.session(ctx) as s:
        s.execute(text("DELETE FROM page_ledger"))
    _use(ctx, 9)
    other = make_tenant("Other Co")
    with db.session(tenant_context(None, other.id, Role.client_admin)) as s:
        assert s.scalar(text("SELECT count(*) FROM page_ledger")) == 0


def test_a_pack_adds_pages_and_credits_and_its_refund_takes_both_back(workspace):
    client, t, ctx = workspace
    from app import payments
    pid = _sys("""INSERT INTO payments (tenant_id, kind, amount_paise, currency, credits, status, razorpay_order_id, receipt)
                  VALUES (:t, 'credits', 274900, 'INR', 500, 'created', :o, :o) RETURNING id""", t=t.id, o=f"order_{uuid.uuid4().hex[:14]}").id
    with db.session(system_context()) as s:
        row = s.execute(text(payments._ROW.replace("razorpay_order_id = :o", "id = :o")), {"o": pid}).one()
        payments._mark_paid(s, row, f"pay_{pid}", None, via="checkout")
    got = client.get(f"/api/tenants/{t.id}/credits").json()
    assert (got["balance"], got["pages"]) == (500, 450) and _pages(client, t)["available"] == 900
    _use(ctx, 450)
    _sys("INSERT INTO page_ledger (tenant_id, kind, pages, added) VALUES (:t, 'usage', 100, -100)", t=t.id)
    with db.session(system_context()) as s:
        row = s.execute(text(payments._ROW.replace("razorpay_order_id = :o", "id = :o")), {"o": pid}).one()
        assert payments._mark_refunded(s, row, {"id": f"rfnd_{pid}", "amount": 274900}, {"amount_refunded": 274900})
    got = client.get(f"/api/tenants/{t.id}/credits").json()
    assert (got["balance"], got["pages"]) == (0, 0)


def test_the_migration_keeps_pages_already_paid_for():
    """0024's SQL gives the pages the dashboard showed for the credits a workspace had bought
    (allowance.ts pagesFor, which rounds a half up: never fewer than plans.pages_for)."""
    import math
    import re
    from pathlib import Path
    src = (Path(__file__).parents[1] / "migrations/versions/0024_page_ledger.py").read_text()
    case = re.search(r"SELECT id, 'opening', (CASE.*?END)", src, re.S).group(1).replace("credit_balance", "CAST(:c AS numeric)")
    for c in (0.4, 1, 5, 60, 100, 107, 120, 250, 499, 500, 1000, 2000):
        p = c * 0.9
        shown = math.floor(p / 5 + 0.5) * 5 if p >= 100 else max(1, math.floor(p + 0.5))
        assert _sys(f"SELECT {case} AS p", c=c).p == shown >= plans.pages_for(c), c
