"""Workspace plans: the one place their names, prices and monthly AI credit allowances live.

A plan sets the monthly credit allowance (copied into tenants.ai_monthly_credit_limit, still
the value every AI feature is checked against). A workspace admin pays for a month of a
plan through Razorpay (app.payments), which charges the plan's INR price from the server's
settings (PLAN_PRICE_INR_STARTER, PLAN_PRICE_INR_PRO), never one sent by the browser. They
have no default: until a plan's price is set, its card shows no price and it can't be paid
for. A platform admin can also assign a plan, and
Enterprise is still a request. Building pages without AI and all nine checks are free on
every plan. A paid month ends at tenants.plan_paid_through; the workspace then goes back
to the default plan. Months are bought one at a time, so nothing renews by itself: cancelling
(app.billing) records that the admin wants the plan to stop, and it ends at plan_paid_through
like any paid month; paying for another month withdraws the cancellation.
"""

from __future__ import annotations

from typing import Any

DEFAULT_PLAN = "free"          # new workspaces start here

# A plan (and a pack) comes with AI credits and with PDF pages: the pages its credits typically
# cover, measured on 23 real 30-page PDFs (a median of 34 credits). PDFs then count the pages they
# really have (app.page_meter), and AI work the credits it really costs (app.ai_usage).
# frontend/src/allowance.ts uses the same rate.
CREDITS_PER_PAGE = 10 / 9


def pages_for(credits: float) -> int:
    """The pages an amount of credits buys at the typical rate: to the nearest 5 from 100 up, to a
    whole page below that (at least 1 for any credits at all)."""
    p = credits / CREDITS_PER_PAGE
    if p >= 100:
        return int(round(p / 5) * 5)
    return max(1 if credits > 0 else 0, int(round(p)))


def credits_text(credits: int) -> str:
    """"1,200 AI credits"."""
    return f"{credits:,} AI credit{'' if credits == 1 else 's'}"


# Names, blurbs and features say what the public pricing page says (frontend/src/pricing.ts).
PLANS: list[dict[str, Any]] = [
    {"key": "free", "name": "Free", "price_inr_month": 0, "credits": 50,
     "blurb": "Try AI layout on a few PDFs a month.",
     "features": ["All nine figure checks", "45 pages and 50 AI credits a month"]},
    {"key": "starter", "name": "Starter", "credits": 500,
     "blurb": "Share brochures, guides and reports as pages on your own site.",
     "features": ["Every page of every project converted", "Your own domain", "Exact PDF look or web page",
                  "Buy extra pages and AI credits whenever you need them"]},
    {"key": "pro", "name": "Pro", "credits": 2000,
     "blurb": "Long PDFs and regular publishing, such as catalogues and annual reports.",
     "features": ["Everything in Starter", "Full AI build on projects over 100 pages",
                  "Markdown, JSON and CSV copies of every project", "The lowest price per page"]},
    {"key": "enterprise", "name": "Enterprise", "price_inr_month": None, "credits": None,
     "blurb": "Many teams, companies or brands, with an allowance set for you.",
     "features": ["Everything in Pro", "Custom monthly allowance", "A named PublishPDF contact",
                  "Onboarding and review support"]},
]
BY_KEY = {p["key"]: p for p in PLANS}

# What each plan unlocks, as the pricing page lists it. The free trial (the Free plan) has none of
# these: it publishes to a preview site, with the first pages of each PDF converted.
FEATURES: dict[str, dict[str, Any]] = {
    "custom_domain": {"plans": ("starter", "pro", "enterprise"), "name": "Your own domain"},
    "data_exports": {"plans": ("pro", "enterprise"), "name": "Markdown, JSON and CSV copies of every project"},
    "long_ai": {"plans": ("pro", "enterprise"), "name": "Full AI build on projects over 100 pages"},
}
# "Full AI" (build mode "full") on a PDF longer than this needs Pro; AI layout is on every plan.
LONG_REPORT_PAGES = 100


def effective(plan_key: str | None, on_trial: bool = False) -> str | None:
    """The plan a workspace is treated as being on. A workspace with no plan set is on the Free
    plan while the free trial applies to it (app.trial.applies)."""
    if plan_key:
        return plan_key
    from app import trial
    return DEFAULT_PLAN if on_trial or trial.applies(None) else None


def has(plan_key: str | None, feature: str) -> bool:
    """The plan unlocks the feature. A workspace with no plan (and no trial) keeps what it had:
    its allowance was set by its PublishPDF contact, so nothing is taken away from it."""
    key = effective(plan_key)
    if key is None:
        return True
    return key in FEATURES[feature]["plans"]


def lowest_plan(feature: str) -> str:
    """The cheapest plan with the feature, by name ("Starter")."""
    return BY_KEY[FEATURES[feature]["plans"][0]]["name"]


def locked_message(feature: str) -> str:
    return f"{FEATURES[feature]['name']} comes with the {lowest_plan(feature)} plan and above. Upgrade to use it."


def tenant_has(s, tenant_id, feature: str) -> bool:
    """`s`: a session that can read the workspace's tenants row."""
    from sqlalchemy import text
    return has(s.execute(text(f"SELECT {PLAN_NOW} FROM tenants t WHERE t.id = :t"), {"t": tenant_id}).scalar(), feature)


# The Free plan while the free trial is on (app.trial): its credits are for the whole trial.
_TRIAL_FEATURES = ["{days} days, {daily} PDFs a day",
                   "The first {pages} pages of each PDF converted; later pages shown blurred",
                   "All nine figure checks", "Publish to a preview site"]


def _plan(key: str) -> dict[str, Any] | None:
    """A plan as it stands today: the Free plan is the free trial while the trial is on."""
    plan = BY_KEY.get(key)
    if plan is None or key != DEFAULT_PLAN:
        return plan
    from app import card_trial, trial
    if not trial.enabled():
        return plan
    from app.config import get_settings
    cfg = get_settings()
    words = {"days": cfg.trial_days, "daily": cfg.trial_daily_pdfs, "pages": cfg.trial_pages,
             "credits": cfg.trial_credits}
    return {**plan, "name": "Free trial", "credits": cfg.trial_credits, "trial": True,
            "blurb": f"Try PublishPDF on your own PDFs for {cfg.trial_days} days." + ("" if card_trial.required() else " No card needed."),
            "features": [f.format(**words) for f in _TRIAL_FEATURES]}
# The plans bought through Razorpay, and the setting that holds each one's monthly price.
_PRICE_SETTING = {"starter": "plan_price_inr_starter", "pro": "plan_price_inr_pro"}
# "What a credit buys" is told as AI layout builds of a report this many pages long.
REFERENCE_PAGES = 30


def payable(key: str) -> bool:
    """A plan a workspace buys a month of through Razorpay (Starter, Pro), price set or not."""
    plan = BY_KEY.get(key)
    return bool(plan and key in _PRICE_SETTING and plan["credits"])


def price_inr(key: str) -> int | None:
    """One month of a plan in whole rupees: Free is 0, Starter and Pro are their settings
    (None until set), Enterprise has none."""
    if key in _PRICE_SETTING:
        from app.config import get_settings
        return getattr(get_settings(), _PRICE_SETTING[key])
    plan = BY_KEY.get(key)
    return plan.get("price_inr_month") if plan else None


def price_paise(key: str) -> int:
    """What one month of a plan costs, in paise (Razorpay's unit for INR)."""
    price = price_inr(key) if payable(key) else None
    if not price:
        raise ValueError("This plan can't be bought.")
    return int(price) * 100


def rows() -> list[dict[str, Any]]:
    """The plan table with each plan's current price."""
    # price_usd_month: only for the dashboard released before INR prices, while it is still the one
    # served (the API is deployed before it; see DEPLOY.md). It never states a price: 0 for Free,
    # None ("Talk to us") for the rest. Remove once the new dashboard is live.
    return [{**_plan(p["key"]), "price_inr_month": price_inr(p["key"]),
             "price_usd_month": 0 if p["key"] == "free" else None} for p in PLANS]


def get(key: str | None) -> dict[str, Any] | None:
    return _plan(key or "")


def allowance_for(key: str, custom_credits: int | None = None) -> int | None:
    """The monthly limit a plan sets. Enterprise takes the admin's number (None = no limit)."""
    plan = _plan(key)
    if plan is None:
        raise KeyError(key)
    return custom_credits if plan["credits"] is None else plan["credits"]


# ------------------------------------------------------------------ a workspace's plan


def state(ctx) -> dict[str, Any]:
    """The workspace's plan, its allowance this month and any upgrade it asked for."""
    from sqlalchemy import text

    from app import ai_usage, build_modes, db, page_meter, traffic, trial
    from app.config import get_settings
    a = ai_usage.allowance(ctx)                     # ends a paid month that is over first
    with db.session(ctx) as s:
        trial_state = trial.status(s, ctx.require_tenant())
        pages = page_meter.state(s, ctx.require_tenant())
        row = s.execute(text("""SELECT plan, plan_requested, plan_requested_at, plan_paid_through, plan_cancelled_at,
                                       plan_next, plan_next_paid_through, trial_started_at,
                                       date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' AS month_start
                                FROM tenants WHERE id = :t"""), {"t": ctx.require_tenant()}).one()
        views = traffic.state(s, ctx.require_tenant(), effective(row.plan, trial_state is not None),
                              trial_start=row.trial_started_at if trial_state else None)
        from app import card_trial, payments
        ready = payments.ready()
        renews_itself = card_trial.renews(s, ctx.require_tenant())
        quotes = {p["key"]: payments.plan_quote(s, ctx.require_tenant(), p["key"]) if ready else None for p in PLANS}
    cfg = get_settings()
    build = build_modes.layout_credits(REFERENCE_PAGES)
    month_start = row.month_start
    renews = month_start.replace(year=month_start.year + (month_start.month == 12),
                                 month=1 if month_start.month == 12 else month_start.month + 1)
    table = rows()
    current = effective(row.plan, trial_state is not None)
    nxt = BY_KEY.get(row.plan_next or "")
    return {"plan": current, "plan_info": next((p for p in table if p["key"] == current), None),
            # A cheaper plan booked to start when the paid month ends (app.payments).
            "next": {"plan": row.plan_next, "name": nxt["name"], "starts_at": row.plan_paid_through.isoformat(),
                     "paid_through": row.plan_next_paid_through.isoformat()}
            if nxt and row.plan_paid_through and row.plan_next_paid_through else None,
            # What the plan unlocks (FEATURES), and the plan each feature needs.
            "features": {k: has(current, k) if current else True for k in FEATURES},
            "feature_plans": {k: lowest_plan(k) for k in FEATURES}, "long_report_pages": LONG_REPORT_PAGES,
            "requested": row.plan_requested,
            "requested_at": row.plan_requested_at.isoformat() if row.plan_requested_at else None,
            "paid_through": row.plan_paid_through.isoformat() if row.plan_paid_through else None,
            "cancelled_at": row.plan_cancelled_at.isoformat() if row.plan_cancelled_at else None,
            # A card saved for the trial is charged each month until the plan is cancelled; nothing else renews itself.
            "renews_itself": renews_itself,
            "month_start": month_start.isoformat(), "renews_on": renews.isoformat(),
            # The two allowances: AI credits, and PDF pages (app.page_meter).
            "allowance": a, "pages": pages,
            # The site's page views this month against what the plan covers (app.traffic).
            "traffic": views, "credit_usd": cfg.ai_credit_usd,
            # The AI credit limit, with what is used of it and when it starts again.
            "limits": [] if a["limit"] is None else [
                {"key": "trial_credits", "name": "Free trial AI credits", "limit": a["limit"], "used": a["used"],
                 "remaining": a["remaining"], "resets_at": None} if trial_state else
                {"key": "monthly_credits", "name": "Monthly AI credits", "limit": a["limit"], "used": a["used"],
                 "remaining": a["remaining"], "resets_at": renews.isoformat()}],
            "trial": trial_state,
            "reference_pages": REFERENCE_PAGES, "build_credits": build,
            "payments_ready": ready,
            "plans": [{**p, "payable": payable(p["key"]), "views_month": traffic.limit_for(p["key"]),
                       # What choosing it now does: new, renew, upgrade (with the unused part of the
                       # current month taken off) or downgrade (starts when the paid month ends).
                       "quote": {"action": q["action"], "amount_inr": q["amount_paise"] / 100,
                                 "credit_inr": q["credit_paise"] / 100, "starts_at": q["starts_at"], "blocked": q["blocked"]}
                       if (q := quotes.get(p["key"])) else None,
                       # Both come from the price, so a plan with no price set shows neither.
                       "per_credit_inr": round(p["price_inr_month"] / p["credits"], 2)
                       if p["price_inr_month"] and p["credits"] else None,
                       "builds": p["credits"] // build
                       if p["credits"] and build and p["price_inr_month"] is not None else None} for p in table]}


# The plan a workspace is on this moment, from its tenants row `t`: a paid month that is over counts
# as over even before lapse() has written it down.
PLAN_NOW = ("(CASE WHEN t.plan_paid_through > now() OR t.plan_paid_through IS NULL THEN t.plan "
            f"WHEN t.plan_next_paid_through > now() THEN t.plan_next ELSE '{DEFAULT_PLAN}' END)")


def lapse_if_due(tenant_id) -> None:
    """lapse(), in its own transaction. In the system context (members can't write their tenants row)."""
    from app import db
    from app.tenancy import system_context
    with db.session(system_context()) as s:
        lapse(s, tenant_id)


def lapse(s, tenant_id) -> None:
    """A paid month that has ended moves the workspace on: to the plan booked for after it (a
    cheaper plan paid for in advance, app.payments), else back to the default plan and its
    allowance. For one workspace only; does nothing when no paid month has ended. app.payments
    runs it for every workspace each minute."""
    from sqlalchemy import text

    from app import audit
    from app.tenancy import system_context
    # Locked, so only one call ends the month (and audits it).
    old = s.execute(text("""SELECT plan, plan_paid_through, plan_next, plan_next_paid_through,
                                   plan_next_paid_through > now() AS next_runs FROM tenants
                            WHERE id = :t AND plan_paid_through <= now() FOR UPDATE"""), {"t": tenant_id}).first()
    if old is None:
        return
    booked = old.plan_next in BY_KEY and bool(old.next_runs)
    if booked:
        new_plan, lim, until = old.plan_next, allowance_for(old.plan_next), old.plan_next_paid_through
    else:
        new_plan, lim, until = DEFAULT_PLAN, allowance_for(DEFAULT_PLAN), None
    s.execute(text("""UPDATE tenants SET plan = :p, ai_monthly_credit_limit = :lim, plan_paid_through = :until,
                                         plan_cancelled_at = NULL, plan_next = NULL, plan_next_paid_through = NULL
                      WHERE id = :t"""), {"p": new_plan, "lim": lim, "until": until, "t": tenant_id})
    audit.record(s, system_context(), "tenant.plan_switched" if booked else "tenant.plan_lapsed", tenant_id=tenant_id,
                 target_type="tenant", target_id=tenant_id,
                 before={"plan": old.plan, "paid_through": old.plan_paid_through.isoformat()},
                 after={"plan": new_plan, "monthly_credits": lim, **({"paid_through": until.isoformat()} if until else {})})


def request_upgrade(ctx, key: str) -> None:
    """Record the plan a workspace asked for; a platform admin sees it and assigns it.
    Members can't write their own tenants row (RLS), so this one column pair is set in
    the system context — for the caller's own workspace only."""
    from sqlalchemy import text

    from app import audit, db
    from app.tenancy import system_context
    if key not in BY_KEY:
        raise ValueError("Unknown plan.")
    tid = ctx.require_tenant()
    with db.session(system_context()) as s:
        s.execute(text("UPDATE tenants SET plan_requested = :p, plan_requested_at = now() WHERE id = :t"),
                  {"p": key, "t": tid})
    with db.session(ctx) as s:
        audit.record(s, ctx, "tenant.plan_requested", target_type="tenant", target_id=tid, after={"plan": key})


def assign(s, ctx, tenant, key: str, custom_credits: int | None = None) -> dict[str, Any]:
    """Platform admin: put a workspace on a plan. Its allowance becomes the enforced monthly
    limit; an upgrade request it had is cleared, and so is the end of a paid month (an
    assigned plan runs until it is changed)."""
    from sqlalchemy import text

    from app import audit
    if key not in BY_KEY:
        raise ValueError("Unknown plan.")
    limit = allowance_for(key, custom_credits)
    from app import payments
    payments.close_periods(tenant.id)
    before = s.execute(text("SELECT plan, ai_monthly_credit_limit AS lim FROM tenants WHERE id = :t"), {"t": tenant.id}).one()
    s.execute(text("""UPDATE tenants SET plan = :p, ai_monthly_credit_limit = :lim, plan_paid_through = NULL,
                      plan_cancelled_at = NULL, plan_requested = NULL, plan_requested_at = NULL,
                      plan_next = NULL, plan_next_paid_through = NULL WHERE id = :t"""),
              {"p": key, "lim": limit, "t": tenant.id})
    s.expire(tenant)
    audit.record(s, ctx, "tenant.plan_changed", tenant_id=tenant.id, target_type="tenant", target_id=tenant.id,
                 before={"plan": before.plan, "monthly_credits": before.lim},
                 after={"plan": key, "monthly_credits": limit})
    return {"plan": key, "ai_monthly_credit_limit": limit}
