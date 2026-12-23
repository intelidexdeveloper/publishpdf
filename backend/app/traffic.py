"""Site traffic: the page views of a workspace's published site, against its plan.

Hosting a site costs with its traffic, so a plan covers a number of page views a month beside its PDF
pages (app.page_meter) and AI credits (app.ai_usage). A view here is a view on the Analytics page,
counted from the same log (edge_hits) by the same rule: a page or a document a person opened, never a
crawler, an error or a file a page loads by itself.

The numbers per plan are settings (PLAN_VIEWS_FREE, PLAN_VIEWS_STARTER, PLAN_VIEWS_PRO). One that
isn't set is no limit: its traffic is only shown. Going over never takes a page offline or slows it:
the workspace is told, and shown the plan that covers its traffic."""

from __future__ import annotations

import calendar
import time
from datetime import date, datetime, timedelta, timezone
from statistics import median
from typing import Any

from sqlalchemy import text

from app import db
from app.config import get_settings
from app.tenancy import Context

NEAR = 0.8                   # "running low" from this share of the plan's views
SPIKE_TIMES, SPIKE_MIN = 3, 100      # a day is a spike at 3 times a usual one, and 100 views at least
USUAL_DAYS = 28
SLOW, KEEP = 0.3, 300.0      # a count that took this long (s) is reused for this long

_WHERE = "status < 400 AND agent_class = 'human' AND path !~* :asset"
_DAILY = text(f"""SELECT (at AT TIME ZONE 'UTC')::date AS day, count(*) FILTER (WHERE at >= :start) AS counted, count(*) AS n
                  FROM edge_hits WHERE tenant_id = :t AND at >= :since AND {_WHERE} GROUP BY 1""")
_BY_TENANT = text(f"SELECT tenant_id, count(*) AS n FROM edge_hits WHERE at >= :since AND {_WHERE} GROUP BY 1")

_KEPT: dict[Any, tuple[float, Any]] = {}


def limit_for(plan: str | None) -> int | None:
    """The page views a month a plan covers; None: no limit (not set, Enterprise, or no plan)."""
    return getattr(get_settings(), f"plan_views_{plan}", None) if plan in ("free", "starter", "pro") else None


def plan_for(views: int) -> str:
    """The smallest paid plan that covers this many views a month."""
    for key in ("starter", "pro"):
        limit = limit_for(key)
        if limit is not None and views <= limit:
            return key
    return "enterprise"


def _month(now: datetime) -> datetime:
    return now.astimezone(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _counted(key: Any, run) -> Any:
    kept = _KEPT.get(key)
    if kept and time.monotonic() - kept[0] < KEEP:
        return kept[1]
    began = time.monotonic()
    out = run()
    if time.monotonic() - began >= SLOW:
        if len(_KEPT) > 1000:
            _KEPT.clear()
        _KEPT[key] = (time.monotonic(), out)
    return out


def state(s, tenant_id, plan: str | None, *, trial_start: datetime | None = None, now: datetime | None = None) -> dict[str, Any]:
    """{limit, used, remaining, status, projected, busiest, usual, upgrade_to}. `plan`: the plan the
    workspace is on (plans.effective); `trial_start`: counted from then, on the free trial.
    status: none (no limit) | ok | fast (on course to go over this month) | near | over."""
    from app.public import ASSET_PATH_RE
    now = now or datetime.now(timezone.utc)
    start = trial_start or _month(now)
    today = now.astimezone(timezone.utc).date()
    since = min(start, datetime.combine(today - timedelta(days=USUAL_DAYS), datetime.min.time(), timezone.utc))
    rows = _counted((str(tenant_id), start), lambda: [tuple(r) for r in s.execute(
        _DAILY, {"t": tenant_id, "start": start, "since": since, "asset": ASSET_PATH_RE})])
    used = sum(r[1] for r in rows)
    days: dict[date, int] = {r[0]: r[2] for r in rows}
    in_period = {d: n for d, n in days.items() if d >= start.date()}
    busiest = None
    # A usual day: the middle one of the last four weeks, from the first day with a visit.
    usual = None
    if days:
        top = max(in_period, key=lambda d: (in_period[d], d), default=None)
        others = [days.get(d, 0) for d in (min(days) + timedelta(days=i) for i in range((today - min(days)).days + 1)) if d != top]
        usual = round(median(others)) if len(others) >= 7 else None
        if top is not None:
            n = in_period[top]
            busiest = {"day": top.isoformat(), "views": n,
                       "spike": usual is not None and n >= SPIKE_MIN and n >= SPIKE_TIMES * max(1, usual)}
    projected = None
    if trial_start is None and today.day > 3:          # (the first days say too little about a month)
        elapsed = (now - start).total_seconds() / 86400
        projected = max(used, round(used / elapsed * calendar.monthrange(today.year, today.month)[1]))
    limit = limit_for(plan)
    if limit is None:
        status = "none"
    elif used >= limit:
        status = "over"
    elif used >= NEAR * limit:
        status = "near"
    else:
        status = "fast" if projected is not None and projected > limit else "ok"
    return {"limit": limit, "used": used, "remaining": None if limit is None else max(0, limit - used), "status": status,
            "projected": projected, "busiest": busiest, "usual_day": usual,
            "upgrade_to": plan_for(max(used + 1, projected or 0)) if status in ("over", "near", "fast") else None}


def month_views_by_tenant(admin_ctx: Context) -> dict[str, int]:
    """Platform admin: this month's page views per workspace (what each site costs to host)."""
    from app.public import ASSET_PATH_RE
    since = _month(datetime.now(timezone.utc))

    def run() -> dict[str, int]:
        with db.session(admin_ctx) as s:
            return {str(r.tenant_id): r.n for r in s.execute(_BY_TENANT, {"since": since, "asset": ASSET_PATH_RE})}
    return _counted(("all", since), run)
