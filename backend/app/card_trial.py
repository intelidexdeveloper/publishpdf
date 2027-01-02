"""A card at signup: the free trial starts once a card (or UPI mandate) is saved, and the
first charge comes when the trial ends.

1. start: a workspace admin on the trial opens a Razorpay subscription (Subscriptions API) to
   TRIAL_CARD_PLAN, monthly, whose first charge (start_at) is the trial's end. Checkout.js then
   saves the card or UPI mandate; Razorpay may take a small check amount that it refunds. Nothing
   for the plan is charged today.
2. verify: Checkout's handler hands back razorpay_payment_id, razorpay_subscription_id and
   razorpay_signature = HMAC-SHA256(payment_id + "|" + subscription_id) keyed with the key
   secret. A match makes the subscription 'authenticated': the trial's uploads open.
3. handle_event (from app.payments.handle_webhook): subscription.authenticated does what verify
   does; subscription.charged counts a month of the plan exactly as a paid plan order does
   (app.payments._mark_paid), once per payment; pending / halted keep Razorpay's state (a charge
   failed and is retried, then given up: the plan simply runs out at its paid date);
   cancelled / completed close it.
4. cancel: during the trial the subscription is cancelled at once and nothing is ever charged;
   the trial runs to its end. On a paid month it stops at the end of that month (app.billing).
   Paying for a plan another way (a plan order) ends the subscription, so nobody pays twice.

Applies only when TRIAL_CARD_REQUIRED is on, payments are set up (app.payments.ready) and the
plan has a price; otherwise the trial needs no card, as before. Rows are written in the system
context, for one workspace only.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text

from app import audit, db, payments, plans
from app.config import get_settings
from app.tenancy import Context, system_context

log = logging.getLogger(__name__)
log.addFilter(payments.RedactFilter())

# How many monthly charges a subscription allows (Razorpay needs a number): ten years.
TOTAL_COUNT = 120
# Razorpay needs start_at in the future; a trial ending sooner than this starts charging then.
MIN_LEAD = timedelta(minutes=15)
# A subscription in these states has a card saved and isn't over.
LIVE = ("authenticated", "active", "pending")
EVENTS = ("subscription.authenticated", "subscription.activated", "subscription.charged", "subscription.pending",
          "subscription.halted", "subscription.cancelled", "subscription.completed")

NOT_ON_TRIAL = "Your workspace isn't on the free trial, so there's no card to add for it."
TRIAL_OVER = "Your free trial has ended. Choose a plan to keep converting PDFs."


class CardError(payments.PaymentError):
    pass


def plan_key() -> str:
    return (get_settings().trial_card_plan or "starter").strip() or "starter"


def required() -> bool:
    """A trial workspace must save a card before it uploads."""
    key = plan_key()
    return bool(get_settings().trial_card_required) and payments.ready() and plans.payable(key) \
        and bool(plans.price_inr(key))


def _key_mode() -> str:
    return "live" if (get_settings().razorpay_key_id or "").startswith("rzp_live_") else "test"


# ------------------------------------------------------------------ state


_LATEST = """SELECT id, tenant_id, plan, amount_paise, razorpay_subscription_id, status, charge_at, authenticated_at,
                    cancelled_at, last_charged_at
             FROM subscriptions WHERE tenant_id = :t ORDER BY (authenticated_at IS NULL), created_at DESC LIMIT 1"""


def state(s, tid) -> dict[str, Any] | None:
    """The workspace's card for the trial, as the dashboard shows it: whether one is still needed,
    and, once saved, when and how much Razorpay first charges. None when no card applies."""
    if not required():
        return None
    row = s.execute(text(_LATEST), {"t": tid}).first()
    key = plan_key()
    out: dict[str, Any] = {"needed": True, "plan": key, "plan_name": plans.BY_KEY[key]["name"],
                           "amount_inr": plans.price_inr(key), "status": None, "charge_at": None, "cancelled": False}
    if row is None or row.authenticated_at is None:
        return out
    return {**out, "needed": False, "status": row.status, "plan": row.plan,
            "plan_name": plans.BY_KEY.get(row.plan, {}).get("name", row.plan), "amount_inr": row.amount_paise // 100,
            "charge_at": row.charge_at.isoformat() if row.status in ("authenticated",) else None,
            "cancelled": row.status in ("cancelled", "completed", "halted")}


def renews(s, tid) -> bool:
    """A saved card will be charged for the plan's next month."""
    return bool(s.scalar(text("""SELECT EXISTS (SELECT 1 FROM subscriptions WHERE tenant_id = :t AND cancelled_at IS NULL
                                 AND status IN ('authenticated', 'active', 'pending'))"""), {"t": tid}))


def needed(s, tid) -> bool:
    st = state(s, tid)
    return bool(st and st["needed"])


# ------------------------------------------------------------------ the Razorpay plan


def _razorpay_plan(key: str, amount: int) -> str:
    """Razorpay's plan for `key` at `amount` (made once per price and key mode, then reused)."""
    mode = _key_mode()
    with db.session(system_context()) as s:
        pid = s.scalar(text("SELECT razorpay_plan_id FROM razorpay_plans WHERE plan = :p AND amount_paise = :a AND key_mode = :m"),
                       {"p": key, "a": amount, "m": mode})
    if pid:
        return pid
    name = plans.BY_KEY[key]["name"]
    try:
        got = payments._razorpay("post", "/plans", body={
            "period": "monthly", "interval": 1,
            "item": {"name": f"PublishPDF {name}", "amount": amount, "currency": "INR",
                     "description": f"PublishPDF {name}, monthly"},
            "notes": {**payments.PRODUCT_NOTE, "plan": key}})
    except payments.PaymentError as e:
        if e.message == payments.UNREACHABLE:
            raise
        raise CardError(f"Razorpay didn't set up the plan ({e.message}). Nothing was charged.", 502) from None
    pid = str(got.get("id") or "")
    if not pid.startswith("plan_"):
        raise CardError("Razorpay answered with an unexpected plan. Nothing was charged; please try again.", 502)
    with db.session(system_context()) as s:
        s.execute(text("""INSERT INTO razorpay_plans (plan, amount_paise, key_mode, razorpay_plan_id)
                          VALUES (:p, :a, :m, :id) ON CONFLICT (plan, amount_paise, key_mode) DO NOTHING"""),
                  {"p": key, "a": amount, "m": mode, "id": pid})
        return s.scalar(text("SELECT razorpay_plan_id FROM razorpay_plans WHERE plan = :p AND amount_paise = :a AND key_mode = :m"),
                        {"p": key, "a": amount, "m": mode})


# ------------------------------------------------------------------ 1. start


def start(ctx: Context, *, email: str | None = None) -> dict[str, Any]:
    """Open a subscription whose first charge is the trial's end, for Checkout to save a card on."""
    from app import trial
    if not required():
        raise CardError("A card isn't needed for the trial on this platform.", 409)
    key_id, _ = payments._keys()
    tid = ctx.require_tenant()
    with db.session(ctx) as s:
        st = trial.status(s, tid)
        if st is None:
            raise CardError(NOT_ON_TRIAL, 409)
        if st["ended"]:
            raise CardError(TRIAL_OVER, 409)
        if not needed(s, tid):
            raise CardError("Your card is already saved for the trial.", 409)
        workspace = s.scalar(text("SELECT name FROM tenants WHERE id = :t"), {"t": tid})
    key = plan_key()
    amount = plans.price_paise(key)
    now = datetime.now(timezone.utc)
    charge_at = max(datetime.fromisoformat(st["ends_at"]), now + MIN_LEAD)
    rp_plan = _razorpay_plan(key, amount)
    try:
        sub = payments._razorpay("post", "/subscriptions", body={
            "plan_id": rp_plan, "total_count": TOTAL_COUNT, "quantity": 1, "customer_notify": 1,
            "start_at": int(charge_at.timestamp()),
            "notes": {**payments.PRODUCT_NOTE, "workspace": str(tid), "plan": key, "trial": "card"}})
    except payments.PaymentError as e:
        if e.message == payments.UNREACHABLE:
            raise
        raise CardError(f"Razorpay didn't open the card check ({e.message}). Nothing was charged.", 502) from None
    sid = str(sub.get("id") or "")
    if not sid.startswith("sub_"):
        raise CardError("Razorpay answered with an unexpected subscription. Nothing was charged; please try again.", 502)
    with db.session(system_context()) as s:
        s.execute(text("""INSERT INTO subscriptions (tenant_id, plan, amount_paise, razorpay_subscription_id, charge_at, created_by)
                          VALUES (:t, :p, :a, :sid, :at, :by)"""),
                  {"t": tid, "p": key, "a": amount, "sid": sid, "at": charge_at, "by": ctx.user_id})
        audit.record(s, system_context(), "tenant.trial_card_started", tenant_id=tid, actor_user_id=ctx.user_id,
                     target_type="subscription", target_id=sid,
                     after={"plan": key, "amount_paise": amount, "charge_at": charge_at.isoformat(), "key_mode": _key_mode()})
    name = plans.BY_KEY[key]["name"]
    return {"key_id": key_id, "subscription_id": sid, "name": payments.MERCHANT_NAME,
            "description": f"Free until {charge_at:%d %b %Y}, then {name} ₹{amount // 100:,}/month",
            "prefill": payments._prefill(tid, email),
            "charge_at": charge_at.isoformat(), "amount_inr": amount // 100, "plan": key, "plan_name": name,
            "workspace": workspace}


# ------------------------------------------------------------------ 2. verify


def signature_ok(payment_id: str, subscription_id: str, signature: str | None, secret: str) -> bool:
    """Checkout's subscription signature: HMAC-SHA256 of "payment_id|subscription_id"."""
    return payments.signature_ok(payment_id, subscription_id, signature, secret)


def _authenticate(s, row, actor: uuid.UUID | None, *, via: str, payment_id: str | None = None) -> bool:
    if row.authenticated_at is not None:
        return False
    s.execute(text("""UPDATE subscriptions SET status = CASE WHEN status = 'created' THEN 'authenticated' ELSE status END,
                                              authenticated_at = now(), updated_at = now() WHERE id = :id"""), {"id": row.id})
    audit.record(s, system_context(), "tenant.trial_card_saved", tenant_id=row.tenant_id, actor_user_id=actor,
                 target_type="subscription", target_id=row.razorpay_subscription_id,
                 after={"plan": row.plan, "amount_paise": row.amount_paise, "charge_at": row.charge_at.isoformat(),
                        "payment_id": payment_id, "via": via})
    return True


_ROW = _LATEST.replace("WHERE tenant_id = :t ORDER BY (authenticated_at IS NULL), created_at DESC LIMIT 1",
                       "WHERE razorpay_subscription_id = :sid")


def verify(ctx: Context, payment_id: str, subscription_id: str, signature: str) -> dict[str, Any]:
    _, secret = payments._keys()
    tid = ctx.require_tenant()
    with db.session(system_context()) as s:
        row = s.execute(text(_ROW + " AND tenant_id = :t FOR UPDATE"), {"sid": subscription_id, "t": tid}).first()
        if row is None:
            raise CardError("We couldn't find that card check.", 404)
        ok = signature_ok(payment_id, subscription_id, signature, secret)
        if ok:
            _authenticate(s, row, ctx.user_id, via="checkout", payment_id=payment_id)
        else:
            audit.record(s, system_context(), "tenant.trial_card_rejected", tenant_id=tid, actor_user_id=ctx.user_id,
                         target_type="subscription", target_id=subscription_id,
                         after={"payment_id": payment_id, "reason": "Checkout's signature did not match"})
    if ok:
        cancel_others(tid, subscription_id)
    if not ok:
        log.warning("Razorpay subscription signature did not match for %s", subscription_id)
        raise CardError("We couldn't confirm your card, so nothing was saved. Please try again.")
    with db.session(ctx) as s:
        return {"card": state(s, tid)}


def cancel_others(tid: uuid.UUID, keep: str) -> None:
    """Two card checks opened side by side and both finished: only the last one may ever charge.
    Best effort (a failure is audited for a manual cancel in Razorpay)."""
    with db.session(system_context()) as s:
        others = s.scalars(text("""SELECT razorpay_subscription_id FROM subscriptions WHERE tenant_id = :t
                                   AND razorpay_subscription_id <> :keep AND cancelled_at IS NULL
                                   AND status IN ('authenticated', 'active', 'pending')"""), {"t": tid, "keep": keep}).all()
    for sid in others:
        ok = _cancel_at_razorpay(sid, at_cycle_end=False)
        with db.session(system_context()) as s:
            if ok:
                s.execute(text("""UPDATE subscriptions SET status = 'cancelled', cancelled_at = now(), updated_at = now()
                                  WHERE razorpay_subscription_id = :sid"""), {"sid": sid})
            audit.record(s, system_context(), "tenant.subscription_cancel_asked", tenant_id=tid, target_type="subscription",
                         target_id=sid, after={"why": "another card was saved", "cancelled": ok,
                                               **({} if ok else {"action": "cancel it in Razorpay"})})


# ------------------------------------------------------------------ 3. webhook events


def _count_charge(s, row, pay: dict[str, Any]) -> str:
    """subscription.charged: a month of the plan, counted like a paid plan order (once)."""
    pid = str(pay.get("id") or "")
    if not pid.startswith("pay_"):
        return "no payment in the event"
    if pay.get("amount") != row.amount_paise or pay.get("currency") != "INR":
        log.warning("Razorpay subscription charge differs from %s; not counted", row.razorpay_subscription_id)
        return "amount differs from the subscription; not counted"
    order_id = str(pay.get("order_id") or "") or f"subpay_{pid[4:]}"
    plan = plans.BY_KEY.get(row.plan)
    if plan is None:
        return "unknown plan; not counted"
    s.execute(text("""INSERT INTO payments (tenant_id, kind, plan, amount_paise, currency, credits, receipt,
                                            razorpay_order_id, razorpay_subscription_id)
                      VALUES (:t, 'plan', :plan, :a, 'INR', :c, :r, :o, :sid)
                      ON CONFLICT (razorpay_order_id) DO NOTHING"""),
              {"t": row.tenant_id, "plan": row.plan, "a": row.amount_paise, "c": plan["credits"],
               "r": f"ppdf-sub-{pid[4:]}"[:40], "o": order_id, "sid": row.razorpay_subscription_id})
    prow = payments.locked(s, payments._ROW, {"o": order_id})
    if prow is None or prow.tenant_id != row.tenant_id:
        return "payment belongs elsewhere; not counted"
    counted = payments._mark_paid(s, prow, pid, None, via="subscription", method=payments._method(pay.get("method")))
    # (the money was taken, so the month counts; but a subscription that was cancelled stays so)
    closed = row.status in ("cancelled", "completed")
    if closed and counted["counted"]:
        log.warning("Razorpay charged subscription %s after it was closed", row.razorpay_subscription_id)
        audit.record(s, system_context(), "tenant.subscription_charged_after_cancel", tenant_id=row.tenant_id,
                     target_type="subscription", target_id=row.razorpay_subscription_id,
                     after={"payment_id": pid, "amount_paise": row.amount_paise, "action": "check whether to refund it in Razorpay"})
    s.execute(text("""UPDATE subscriptions SET status = CASE WHEN status IN ('cancelled', 'completed') THEN status ELSE 'active' END, last_charged_at = now(), error_description = NULL,
                                              authenticated_at = coalesce(authenticated_at, now()), updated_at = now()
                      WHERE id = :id"""), {"id": row.id})
    return "counted" if counted["counted"] else "already counted"


_STATUS = {"subscription.pending": "pending", "subscription.halted": "halted",
           "subscription.cancelled": "cancelled", "subscription.completed": "completed",
           "subscription.activated": "active"}


def handle_event(s, kind: str, payload: dict[str, Any]) -> tuple[str, Any] | None:
    """One subscription.* webhook event, in the caller's transaction (which keeps it idempotent).
    Returns (outcome, the subscription row) or None when the subscription isn't this platform's."""
    sub = (payload.get("subscription") or {}).get("entity") or {}
    pay = (payload.get("payment") or {}).get("entity") or {}
    sid = str(sub.get("id") or "")
    row = payments.locked(s, _ROW, {"sid": sid}) if sid else None
    if row is None:
        return None
    if kind == "subscription.authenticated":
        return ("card saved" if _authenticate(s, row, None, via="webhook") else "already saved"), row
    if kind == "subscription.charged":
        return _count_charge(s, row, pay), row
    new = _STATUS[kind]
    if row.status in ("cancelled", "completed") and new != row.status:
        return "already closed", row
    s.execute(text("""UPDATE subscriptions SET status = :st, updated_at = now(),
                                              cancelled_at = CASE WHEN :st IN ('cancelled', 'completed') THEN coalesce(cancelled_at, now())
                                                                  ELSE cancelled_at END,
                                              error_description = CASE WHEN :st IN ('pending', 'halted')
                                                                       THEN 'Razorpay could not charge the saved card or UPI mandate.'
                                                                       ELSE error_description END
                      WHERE id = :id"""), {"st": new, "id": row.id})
    audit.record(s, system_context(), f"tenant.subscription_{new}", tenant_id=row.tenant_id,
                 target_type="subscription", target_id=sid, before={"status": row.status}, after={"status": new})
    return f"status {new}", row


# ------------------------------------------------------------------ 4. cancel


def _cancel_at_razorpay(sid: str, *, at_cycle_end: bool) -> bool:
    try:
        payments._razorpay("post", f"/subscriptions/{sid}/cancel", body={"cancel_at_cycle_end": 1 if at_cycle_end else 0})
    except payments.PaymentError as e:
        # Already cancelled or completed at Razorpay: nothing more to stop.
        return e.upstream == 400
    return True


def cancel(ctx: Context) -> dict[str, Any]:
    """Stop the subscription. Before its first charge (the trial): cancelled now, nothing is ever
    charged, and the trial runs to its end. After it: no charge after the paid month."""
    tid = ctx.require_tenant()
    with db.session(system_context()) as s:
        row = s.execute(text(_LATEST), {"t": tid}).first()
    if row is None or row.status not in LIVE:
        raise CardError("There's no card subscription to cancel.", 409)
    first_charge_due = row.last_charged_at is None
    if not _cancel_at_razorpay(row.razorpay_subscription_id, at_cycle_end=not first_charge_due):
        raise CardError(payments.UNREACHABLE, 502)
    with db.session(system_context()) as s:
        s.execute(text("""UPDATE subscriptions SET status = CASE WHEN :now THEN 'cancelled' ELSE status END,
                                                  cancelled_at = now(), updated_at = now() WHERE id = :id"""),
                  {"now": first_charge_due, "id": row.id})
        audit.record(s, ctx, "tenant.subscription_cancel_asked", tenant_id=tid, target_type="subscription",
                     target_id=row.razorpay_subscription_id,
                     after={"when": "now (before the first charge)" if first_charge_due else "at the end of the paid month"})
    with db.session(ctx) as s:
        return {"card": state(s, tid)}


def stop_renewal(tid: uuid.UUID) -> None:
    """The plan was cancelled (app.billing.cancel_plan): no charge after the paid month. Best effort."""
    with db.session(system_context()) as s:
        row = s.execute(text(_LATEST), {"t": tid}).first()
    if row is None or row.status not in LIVE:
        return
    if _cancel_at_razorpay(row.razorpay_subscription_id, at_cycle_end=row.last_charged_at is not None):
        with db.session(system_context()) as s:
            s.execute(text("""UPDATE subscriptions SET cancelled_at = now(), updated_at = now(),
                                                      status = CASE WHEN last_charged_at IS NULL THEN 'cancelled' ELSE status END
                              WHERE id = :id"""), {"id": row.id})
            audit.record(s, system_context(), "tenant.subscription_cancel_asked", tenant_id=tid, target_type="subscription",
                         target_id=row.razorpay_subscription_id, after={"why": "the plan was cancelled"})
    else:
        log.warning("couldn't stop subscription %s after the plan was cancelled", row.razorpay_subscription_id)


def end_for_plan_order(tid: uuid.UUID) -> None:
    """A plan was paid for with a plan order: the subscription ends now so it never charges on
    top of it. Best effort (a failure is logged and audited for a manual cancel in Razorpay)."""
    with db.session(system_context()) as s:
        row = s.execute(text(_LATEST), {"t": tid}).first()
    if row is None or row.status not in LIVE:
        return
    ok = _cancel_at_razorpay(row.razorpay_subscription_id, at_cycle_end=False)
    with db.session(system_context()) as s:
        if ok:
            s.execute(text("UPDATE subscriptions SET status = 'cancelled', cancelled_at = now(), updated_at = now() WHERE id = :id"),
                      {"id": row.id})
        audit.record(s, system_context(), "tenant.subscription_ended_for_plan_order", tenant_id=tid,
                     target_type="subscription", target_id=row.razorpay_subscription_id,
                     after={"cancelled": ok, **({} if ok else {"action": "cancel it in Razorpay"})})
