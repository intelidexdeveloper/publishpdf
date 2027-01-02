"""A card at signup (app.card_trial): the trial's uploads open once a card is saved through a
Razorpay subscription whose first charge is the trial's end; cancelling before it charges nothing;
each monthly charge counts a month of Starter once. Razorpay is the stand-in of tests/test_billing.py."""

from __future__ import annotations

import hashlib
import hmac
import os
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, text

from app.config import get_settings
from tests.test_billing import KEY_SECRET, _admin, _audits, _hook, _id, _q, rzp  # noqa: F401 - rzp is a fixture
from tests.test_trial import _create, _inspect, _pdf

STARTER_INR = 999


@pytest.fixture
def card_on(rzp, monkeypatch):
    cfg = get_settings()
    for k, v in {"trial_enabled": True, "trial_days": 3, "trial_daily_pdfs": 3, "trial_pages": 10, "trial_credits": 150,
                 "plan_price_inr_starter": STARTER_INR, "trial_card_required": True, "trial_card_plan": "starter"}.items():
        monkeypatch.setattr(cfg, k, v)
    # (a plan another test made with this price isn't this test's; the app itself can't delete them)
    with create_engine(os.environ["DATABASE_OWNER_URL"]).begin() as c:
        c.execute(text("SELECT set_config('app.system', 'on', true)"))
        c.execute(text("DELETE FROM razorpay_plans"))
    return rzp


def _sig(pid, sid, secret=KEY_SECRET):
    return hmac.new(secret.encode(), f"{pid}|{sid}".encode(), hashlib.sha256).hexdigest()


def _save_card(client, t):
    sub = client.post(f"/api/tenants/{t.id}/trial/card").json()
    pid = _id("pay_")
    r = client.post(f"/api/tenants/{t.id}/trial/card/verify", json={
        "razorpay_payment_id": pid, "razorpay_subscription_id": sub["subscription_id"],
        "razorpay_signature": _sig(pid, sub["subscription_id"])})
    assert r.status_code == 200, r.text
    return sub


def _charged(sid, amount, pid=None):
    pid = pid or _id("pay_")
    return {"entity": "event", "event": "subscription.charged", "contains": ["subscription", "payment"],
            "payload": {"subscription": {"entity": {"id": sid, "entity": "subscription", "status": "active"}},
                        "payment": {"entity": {"id": pid, "entity": "payment", "amount": amount, "currency": "INR",
                                               "status": "captured", "order_id": _id("order_"), "method": "card"}}}}


def test_a_trial_needs_a_card_before_its_first_upload(client, card_on):
    t = _admin(client)
    plan = client.get(f"/api/tenants/{t.id}/plan").json()
    assert plan["trial"]["card"]["needed"] is True and plan["trial"]["card"]["amount_inr"] == STARTER_INR
    r = _inspect(client, t, _pdf(2))
    if r.status_code == 200:
        r = _create(client, t, r.json())
    assert r.status_code == 402 and "Add a card" in r.text and "won't be charged today" in r.text


def test_the_subscription_first_charges_when_the_trial_ends_and_saving_the_card_opens_uploads(client, card_on):
    t = _admin(client)
    sub = client.post(f"/api/tenants/{t.id}/trial/card").json()
    call = next(c["body"] for c in card_on.calls if c["path"] == "/subscriptions")
    ends = datetime.fromisoformat(client.get(f"/api/tenants/{t.id}/plan").json()["trial"]["ends_at"])
    assert abs(call["start_at"] - ends.timestamp()) < 5 and call["notes"]["product"] == "publishpdf"
    plan_call = next(c["body"] for c in card_on.calls if c["path"] == "/plans")
    assert plan_call["item"]["amount"] == STARTER_INR * 100
    # A forged signature saves nothing.
    bad = client.post(f"/api/tenants/{t.id}/trial/card/verify", json={
        "razorpay_payment_id": _id("pay_"), "razorpay_subscription_id": sub["subscription_id"], "razorpay_signature": "x" * 64})
    assert bad.status_code == 400
    assert client.get(f"/api/tenants/{t.id}/plan").json()["trial"]["card"]["needed"] is True
    pid = _id("pay_")
    ok = client.post(f"/api/tenants/{t.id}/trial/card/verify", json={
        "razorpay_payment_id": pid, "razorpay_subscription_id": sub["subscription_id"],
        "razorpay_signature": _sig(pid, sub["subscription_id"])}).json()
    assert ok["card"]["needed"] is False and ok["card"]["status"] == "authenticated"
    assert ok["plan_state"]["plan"] == "free"                   # nothing charged yet: still the trial
    assert _audits(t, "tenant.trial_card_saved") == 1
    # The Razorpay plan is made once and reused.
    t2 = _admin(client)
    client.post(f"/api/tenants/{t2.id}/trial/card")
    assert card_on.plans == 1


def test_each_charge_counts_a_month_of_starter_once(client, card_on):
    t = _admin(client)
    sub = _save_card(client, t)
    ev = _charged(sub["subscription_id"], STARTER_INR * 100)
    assert _hook(client, ev, event_id=_id("evt_")).json()["outcome"] == "counted"
    assert _hook(client, ev, event_id=_id("evt_")).json()["outcome"] == "duplicate"
    row = _q("SELECT plan, plan_paid_through FROM tenants WHERE id = :t", t=t.id)
    assert row.plan == "starter" and row.plan_paid_through > datetime.now(row.plan_paid_through.tzinfo) + timedelta(days=27)
    assert _q("SELECT count(*) AS n FROM payments WHERE tenant_id = :t AND status = 'paid'", t=t.id).n == 1
    assert _q("SELECT status FROM subscriptions WHERE tenant_id = :t", t=t.id).status == "active"
    # A charge of another amount isn't counted.
    out = _hook(client, _charged(sub["subscription_id"], 100), event_id=_id("evt_")).json()
    assert "not counted" in out["outcome"]


def test_cancelling_during_the_trial_cancels_now_and_charges_nothing(client, card_on):
    t = _admin(client)
    sub = _save_card(client, t)
    out = client.post(f"/api/tenants/{t.id}/trial/card/cancel").json()
    assert card_on.cancelled == [(sub["subscription_id"], 0)]
    assert out["card"]["cancelled"] is True and out["card"]["needed"] is False
    assert client.post(f"/api/tenants/{t.id}/trial/card/cancel").status_code == 409


def test_a_halted_subscription_is_kept_as_razorpay_says(client, card_on):
    t = _admin(client)
    sub = _save_card(client, t)
    ev = {"entity": "event", "event": "subscription.halted", "contains": ["subscription"],
          "payload": {"subscription": {"entity": {"id": sub["subscription_id"], "status": "halted"}}}}
    assert _hook(client, ev, event_id=_id("evt_")).json()["outcome"] == "status halted"
    assert _q("SELECT status FROM subscriptions WHERE tenant_id = :t", t=t.id).status == "halted"


def test_without_payments_set_up_no_card_is_asked(client, monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "trial_enabled", True)
    t = _admin(client)
    assert client.get(f"/api/tenants/{t.id}/plan").json()["trial"]["card"] is None


def test_paying_for_a_plan_another_way_ends_the_subscription(client, card_on):
    from tests.test_billing import _verify
    t = _admin(client)
    sub = _save_card(client, t)
    o = client.post(f"/api/tenants/{t.id}/plan/checkout", json={"plan": "pro"}).json()
    assert _verify(client, t, o, _id("pay_")).status_code == 200
    assert (sub["subscription_id"], 0) in card_on.cancelled
    assert _q("SELECT status FROM subscriptions WHERE tenant_id = :t", t=t.id).status == "cancelled"
