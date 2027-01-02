"""Money and time on a plan: every rupee paid becomes time once, whatever order the orders, refunds
and webhooks come in, and time that is over (or refunded) ends. Razorpay is the stand-in of
tests/test_billing.py."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import text

from app import db, payments, plans
from app.config import get_settings
from app.tenancy import system_context
from tests.test_billing import _admin, _audits, _captured, _hook, _id, _q, _refunded, _verify, rzp  # noqa: F401
from tests.test_card_trial import _charged, _save_card, card_on  # noqa: F401

STARTER, PRO = 1000, 5000


@pytest.fixture
def shop(rzp, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "plan_price_inr_starter", STARTER)
    monkeypatch.setattr(get_settings(), "plan_price_inr_pro", PRO)
    return rzp


def _order(client, t, plan):
    r = client.post(f"/api/tenants/{t.id}/plan/checkout", json={"plan": plan})
    assert r.status_code == 200, r.text
    return r.json()


def _settle(client, t, o) -> str:
    pid = _id("pay_")
    r = _verify(client, t, o, pid)
    assert r.status_code == 200, r.text
    return pid


def _buy(client, t, plan):
    o = _order(client, t, plan)
    return o, _settle(client, t, o)


def _row(t):
    return _q("""SELECT plan, ai_monthly_credit_limit AS lim, plan_next, plan_cancelled_at, plan_paid_through,
                        extract(epoch FROM plan_paid_through - now()) / 86400 AS days,
                        extract(epoch FROM plan_next_paid_through - plan_paid_through) / 86400 AS next_days
                 FROM tenants WHERE id = :t""", t=t.id)


def _pass(t, days: float) -> None:
    """Time goes by: everything about this workspace's money happened `days` earlier."""
    with db.session(system_context()) as s:
        p = {"d": timedelta(days=days), "t": t.id}
        s.execute(text("""UPDATE payments SET period_start = period_start - :d, period_end = period_end - :d WHERE tenant_id = :t"""), p)
        s.execute(text("""UPDATE tenants SET plan_paid_through = plan_paid_through - :d,
                                             plan_next_paid_through = plan_next_paid_through - :d WHERE id = :t"""), p)


def near(days, want, slack=0.2):
    return abs(float(days) - want) < slack


MONTH = (28, 31.1)


# ------------------------------------------------------------------ 5/35: what was paid for


def test_four_upgrade_orders_opened_together_use_the_credit_once(client, shop):
    t = _admin(client)
    _buy(client, t, "starter")
    orders = [_order(client, t, "pro") for _ in range(4)]
    assert all(399_900 <= o["amount"] <= 400_100 for o in orders)
    _settle(client, t, orders[0])
    first = float(_row(t).days)
    assert MONTH[0] <= first <= MONTH[1]
    for o in orders[1:]:
        _settle(client, t, o)
    # ₹4,000 of a ₹5,000 month each: 0.8 of a month, not a whole one
    assert near(_row(t).days - 0, first + 3 * 24, 1.5)
    assert _row(t).plan == "pro"


def test_orders_paid_at_the_same_moment_count_the_same(client, shop):
    t = _admin(client)
    _buy(client, t, "starter")
    orders = [_order(client, t, "pro") for _ in range(4)]
    with ThreadPoolExecutor(4) as pool:
        got = list(pool.map(lambda o: _hook(client, _captured(o, _id("pay_")), event_id=_id("ev_")).json()["outcome"], orders))
    assert got == ["counted"] * 4
    assert 28 + 70 < _row(t).days < 31.1 + 74


def test_an_upgrade_order_kept_until_the_credit_is_used_up_isnt_a_cheaper_month(client, shop):
    t = _admin(client)
    _buy(client, t, "starter")
    o = _order(client, t, "pro")
    _pass(t, 28)
    # (the order is old too: its quote has lapsed)
    payments.QUOTE_KEPT, kept = timedelta(0), payments.QUOTE_KEPT
    try:
        _settle(client, t, o)
    finally:
        payments.QUOTE_KEPT = kept
    assert 24 <= _row(t).days < 26.5


def test_two_downgrades_book_two_months(client, shop):
    t = _admin(client)
    _buy(client, t, "pro")
    a, b = _order(client, t, "starter"), _order(client, t, "starter")
    _settle(client, t, a)
    one = float(_row(t).next_days)
    _settle(client, t, b)
    row = _row(t)
    assert row.plan == "pro" and row.plan_next == "starter" and near(row.next_days, 2 * one, 3.1)


def test_an_older_renewal_keeps_the_month_already_booked(client, shop):
    t = _admin(client)
    _buy(client, t, "pro")
    renewal = _order(client, t, "pro")
    _buy(client, t, "starter")
    before = _row(t)
    _settle(client, t, renewal)
    row = _row(t)
    assert row.plan == "pro" and row.days > before.days + 27
    assert row.plan_next == "starter" and near(row.next_days, float(before.next_days))
    # ...and when Pro ends, Starter runs for its month
    _pass(t, float(row.days) + 1)
    plans.lapse_if_due(t.id)
    row = _row(t)
    assert row.plan == "starter" and 26 < row.days < 31


def test_an_upgrade_counts_every_unused_month(client, shop):
    t = _admin(client)
    _buy(client, t, "starter")
    _buy(client, t, "starter")
    o = _order(client, t, "pro")
    assert 299_900 <= o["amount"] <= 300_100
    _settle(client, t, o)
    assert MONTH[0] <= _row(t).days <= MONTH[1]
    # the old months are used: they aren't counted again later
    assert _q("SELECT count(*) AS n FROM payments WHERE tenant_id = :t AND plan = 'starter' AND period_end > now()", t=t.id).n == 0


def test_a_pro_order_from_before_a_starter_month_doesnt_lose_that_month(client, shop):
    t = _admin(client)
    pro = _order(client, t, "pro")
    _buy(client, t, "starter")
    _settle(client, t, pro)
    assert _row(t).plan == "pro" and near(_row(t).days, 1.2 * 30.4, 1.5)


def test_a_booked_month_isnt_lost_when_paying_just_after_the_old_one_ended(client, shop):
    t = _admin(client)
    _buy(client, t, "pro")
    late = _order(client, t, "starter")
    _buy(client, t, "starter")
    _pass(t, float(_row(t).days) + 2)                    # Pro is over; nobody has looked yet
    _settle(client, t, late)
    row = _row(t)
    assert row.plan == "starter" and row.days > 54


# ------------------------------------------------------------------ 9: refunds


def _refund(client, o, pid):
    r = _hook(client, _refunded(o, pid, o["amount"]), event_id=_id("ev_"))
    assert r.status_code == 200, r.text
    return r.json()["outcome"]


def test_a_full_refund_ends_the_plan(client, shop):
    t = _admin(client)
    o, pid = _buy(client, t, "pro")
    assert _refund(client, o, pid) == "refund recorded"
    row = _row(t)
    assert row.plan == "free" and row.plan_paid_through is None and row.lim == plans.allowance_for("free")
    with db.session(system_context()) as s:
        assert not plans.tenant_has(s, t.id, "custom_domain")


def test_refunding_one_month_leaves_the_others(client, shop):
    t = _admin(client)
    a = _buy(client, t, "pro")
    b = _buy(client, t, "pro")
    _buy(client, t, "starter")
    total = float(_row(t).days)
    _refund(client, *a)
    row = _row(t)
    assert row.plan == "pro" and near(row.days, total / 2, 1.6) and row.plan_next == "starter" and row.next_days > 27
    _refund(client, *b)
    row = _row(t)
    assert row.plan == "starter" and 27 < row.days < 32


def test_refunding_a_booked_month_takes_only_that(client, shop):
    t = _admin(client)
    _buy(client, t, "pro")
    booked = _buy(client, t, "starter")
    _refund(client, *booked)
    row = _row(t)
    assert row.plan == "pro" and row.plan_next is None and row.days > 27


def test_refunding_an_upgrade_gives_the_old_plan_back(client, shop):
    t = _admin(client)
    _buy(client, t, "starter")
    up = _buy(client, t, "pro")
    _refund(client, *up)
    row = _row(t)
    assert row.plan == "starter" and 27 < row.days < 32


def test_refunding_a_month_that_is_over_changes_nothing(client, shop):
    t = _admin(client)
    old = _buy(client, t, "pro")
    _pass(t, 32)
    _buy(client, t, "pro")
    days = float(_row(t).days)
    _refund(client, *old)
    assert _row(t).plan == "pro" and near(_row(t).days, days)


def test_part_of_the_money_back_leaves_the_plan(client, shop):
    t = _admin(client)
    o, pid = _buy(client, t, "pro")
    _hook(client, _refunded(o, pid, o["amount"] // 2), event_id=_id("ev_"))
    assert _row(t).plan == "pro"


def test_a_capture_that_arrives_after_its_refund_gives_nothing(client, shop):
    t = _admin(client)
    o, pid = _order(client, t, "pro"), _id("pay_")
    assert _refund(client, o, pid) == "refund recorded"
    assert _hook(client, _captured(o, pid), event_id=_id("ev_")).json()["outcome"] == "already counted"
    assert _row(t).plan != "pro"


# ------------------------------------------------------------------ 10: a plan that is over is over


def test_an_expired_plan_unlocks_nothing_even_before_anyone_looks(client, shop):
    t = _admin(client)
    _buy(client, t, "pro")
    _pass(t, 71)                                          # 40 days past its end
    with db.session(system_context()) as s:
        assert not any(plans.tenant_has(s, t.id, f) for f in plans.FEATURES)
    r = client.post(f"/api/tenants/{t.id}/domain", json={"hostname": f"ir-{t.slug}.example.com"})
    assert r.status_code == 402


def test_the_worker_ends_plans_on_their_day(client, shop):
    t = _admin(client)
    _buy(client, t, "pro")
    _pass(t, 32)
    payments.end_paid_months_due()
    assert _row(t).plan == "free" and _audits(t, "tenant.plan_lapsed") == 1


def test_a_plan_booked_so_long_ago_that_it_is_over_too_doesnt_start(client, shop):
    t = _admin(client)
    _buy(client, t, "pro")
    _buy(client, t, "starter")
    _pass(t, 90)
    with db.session(system_context()) as s:
        assert not plans.tenant_has(s, t.id, "custom_domain")
    plans.lapse_if_due(t.id)
    assert _row(t).plan == "free"


# ------------------------------------------------------------------ 17: a reported payment id


def test_a_payment_id_reported_by_a_browser_blocks_nobody(client, shop):
    t = _admin(client)
    o, real = _order(client, t, "pro"), _id("pay_")
    other = type(client)(client.app, headers={"x-ppdf-csrf": "1"})
    t2 = _admin(other)
    o2 = _order(other, t2, "pro")
    r = other.post(f"/api/tenants/{t2.id}/billing/checkout/failed",
                   json={"razorpay_order_id": o2["order_id"], "razorpay_payment_id": real, "description": "no"})
    assert r.status_code == 200, r.text
    assert _q("SELECT razorpay_payment_id AS p FROM payments WHERE razorpay_order_id = :o", o=o2["order_id"]).p is None
    with db.session(system_context()) as s:               # one saved before this was fixed
        s.execute(text("UPDATE payments SET razorpay_payment_id = :p WHERE razorpay_order_id = :o"), {"p": real, "o": o2["order_id"]})
    assert _verify(client, t, o, real).status_code == 200
    assert _row(t).plan == "pro" and _row(t2).plan != "pro"


# ------------------------------------------------------------------ 22: a charge after a cancellation


def _sub(sid):
    return _q("SELECT status, cancelled_at FROM subscriptions WHERE razorpay_subscription_id = :s", s=sid)


def test_a_late_charge_doesnt_bring_a_cancelled_subscription_back(client, card_on):  # noqa: F811
    t = _admin(client)
    sub = _save_card(client, t)
    assert client.post(f"/api/tenants/{t.id}/trial/card/cancel").status_code == 200
    r = _hook(client, _charged(sub["subscription_id"], sub["amount_inr"] * 100), event_id=_id("ev_"))
    assert r.json()["outcome"] == "counted"               # the money was taken: the month is given
    assert _sub(sub["subscription_id"]).status == "cancelled" and _row(t).plan == "starter"
    assert _audits(t, "tenant.subscription_charged_after_cancel") == 1
    assert client.get(f"/api/tenants/{t.id}/plan").json()["renews_itself"] is False


def test_only_the_last_card_saved_is_ever_charged(client, card_on):  # noqa: F811
    from tests.test_card_trial import _sig
    t = _admin(client)
    a, b = (client.post(f"/api/tenants/{t.id}/trial/card").json() for _ in range(2))
    for sub in (a, b):
        pid = _id("pay_")
        assert client.post(f"/api/tenants/{t.id}/trial/card/verify", json={
            "razorpay_payment_id": pid, "razorpay_subscription_id": sub["subscription_id"],
            "razorpay_signature": _sig(pid, sub["subscription_id"])}).status_code == 200
    assert _sub(a["subscription_id"]).status == "cancelled" and _sub(b["subscription_id"]).status == "authenticated"
    assert client.get(f"/api/tenants/{t.id}/plan").json()["renews_itself"] is True


def test_refunding_a_charged_month_stops_the_card(client, card_on):  # noqa: F811
    t = _admin(client)
    sub = _save_card(client, t)
    event = _charged(sub["subscription_id"], sub["amount_inr"] * 100)
    _hook(client, event, event_id=_id("ev_"))
    pay = event["payload"]["payment"]["entity"]
    assert _row(t).plan == "starter"
    _refund(client, {"order_id": pay["order_id"], "amount": pay["amount"]}, pay["id"])
    assert _row(t).plan == "free" and card_on.cancelled[-1][0] == sub["subscription_id"]


# ------------------------------------------------------------------ 6, 28


def test_the_trial_says_whether_it_needs_a_card(client, card_on):  # noqa: F811
    assert "No card needed" not in plans.get("free")["blurb"]
    get_settings().trial_card_required = False
    try:
        assert "No card needed" in plans.get("free")["blurb"]
    finally:
        get_settings().trial_card_required = True


def test_the_test_payment_routes_are_gone(client):
    assert not [p for p in client.app.openapi()["paths"] if "payment-test" in p]


