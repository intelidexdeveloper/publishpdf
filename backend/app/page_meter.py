"""PDF pages counted against a workspace's plan.

Two allowances, both a month long (UTC, or the whole free trial):
- pages (this module): every PDF uploaded counts the pages it has, one for one. A 50-page PDF
  uses 50, whatever is on them.
- AI credits (app.ai_usage): what the AI work really cost.
A new PDF needs both: enough pages for all of its pages, and some AI credits left.

What counts: each PDF uploaded, once, as the pages that are built (on the free trial, its first
TRIAL_PAGES). A design change, a rebuild, an edit after publishing and a build that failed don't
count; deleting a report doesn't hand its pages back.

The plan's pages are the ones it is sold with: its credits at the typical rate (plans.pages_for:
500 credits, 450 pages), so a custom allowance sets both. No credit limit means no page limit. On
the free trial they are what its terms allow: pages per PDF x PDFs a day x days.
Bought pages (packs) are used after the month's pages and don't expire. Everything is read from
page_ledger (migration 0024); no balance is stored.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import text

from app import db
from app.config import get_settings
from app.tenancy import Context

_STATE = text("""
    SELECT t.plan, t.ai_monthly_credit_limit AS lim,
           t.trial_started_at + make_interval(days => :trial_days) <= now() AS trial_over,
           coalesce(sum(l.pages + l.added) FILTER (
               WHERE l.kind = 'usage' AND l.created_at >= CASE WHEN :trial AND coalesce(t.plan, 'free') = 'free'
                   THEN t.trial_started_at
                   ELSE date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' END), 0) AS used,
           coalesce(sum(l.added), 0) AS added
    FROM tenants t
    LEFT JOIN (SELECT p.* FROM page_ledger p LEFT JOIN report_versions v ON v.id = p.version_id
               WHERE p.tenant_id = :t AND v.status IS DISTINCT FROM 'failed') l ON true
    WHERE t.id = :t GROUP BY t.id
""")


def state(s, tenant_id) -> dict[str, Any]:
    """{"limit", "used", "remaining", "added", "available"} in pages. `used`: of the plan's pages.
    `added`: bought pages left. `limit`, `remaining` and `available` are None with no limit."""
    from app import plans, trial
    cfg = get_settings()
    row = s.execute(_STATE, {"t": tenant_id, "trial": trial.enabled(), "trial_days": cfg.trial_days}).one()
    on_trial = trial.applies(row.plan)
    if on_trial:
        limit = cfg.trial_pages * cfg.trial_daily_pdfs * cfg.trial_days
    else:
        limit = None if row.lim is None else plans.pages_for(row.lim)
    used, added = int(row.used), max(0, int(row.added))
    remaining = None if limit is None else 0 if on_trial and row.trial_over else max(0, limit - used)
    return {"limit": limit, "used": used, "remaining": remaining, "added": added,
            "available": None if remaining is None else remaining + added}


def _n(pages: int) -> str:
    return f"{pages:,} page{'' if pages == 1 else 's'}"


def _refuse(message: str):
    from app import trial
    from app.reports import ReportError
    return ReportError(message, 402, field=trial.UPGRADE_FIELD)


def _check_pages(st: dict[str, Any], pages: int) -> None:
    if st["available"] is None or pages <= st["available"]:
        return
    bought = f" and {_n(st['added'])} you added" if st["added"] else ""
    raise _refuse(f"This PDF has {_n(pages)}, but you have {_n(st['remaining'])} left in your plan{bought}. "
                  "Choose a bigger plan or add pages to convert it.")


def check_upload(ctx: Context, pages: int = 1) -> None:
    """Refuse a new PDF of this many pages the plan has no room for (ReportError, field
    "upgrade"): too few pages left, or no AI credits left. Call it outside a session."""
    from app import ai_usage
    credits = ai_usage.allowance(ctx)                   # ends a paid month that is over first
    with db.session(ctx) as s:
        _check_pages(state(s, ctx.require_tenant()), pages)
    if credits["available"] is not None and credits["available"] <= 0:
        raise _refuse("Your AI credits are used up, so new PDFs can't be converted right now. "
                      "Choose a bigger plan or add credits to carry on.")


def charge(s, ctx: Context, version_id: uuid.UUID, pages: int) -> None:
    """Count a new PDF's pages, in the transaction that files it: the plan's pages first, then
    bought ones. Refused (ReportError, and the upload with it) when there aren't enough. One
    upload at a time per workspace, so two at once can't both take the last pages."""
    tid = ctx.require_tenant()
    s.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"pages:{tid}"})
    st = state(s, tid)
    _check_pages(st, pages)
    from_added = 0 if st["remaining"] is None else max(0, pages - st["remaining"])
    s.execute(text("""INSERT INTO page_ledger (tenant_id, kind, pages, added, version_id)
                      VALUES (:t, 'usage', :p, :a, :v)"""),
              {"t": tid, "p": pages, "a": -from_added, "v": version_id})


def add_pack(s, tenant_id, payment_id: int, credits: int) -> int:
    """A pack bought: its pages (at the rate it is sold) join the bought ones. Returns them."""
    from app import plans
    pages = plans.pages_for(credits)
    s.execute(text("INSERT INTO page_ledger (tenant_id, kind, added, payment_id) VALUES (:t, 'purchase', :a, :p)"),
              {"t": tenant_id, "a": pages, "p": payment_id})
    return pages


def take_back_pack(s, tenant_id, payment_id: int, credits: int) -> int:
    """A pack refunded: its pages come off the bought ones, as many as are still there."""
    from app import plans
    s.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"pages:{tenant_id}"})
    pages = min(plans.pages_for(credits), state(s, tenant_id)["added"])
    s.execute(text("INSERT INTO page_ledger (tenant_id, kind, added, payment_id) VALUES (:t, 'refund', :a, :p)"),
              {"t": tenant_id, "a": -pages, "p": payment_id})
    return pages


def history(ctx: Context, *, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    """The PDFs that counted, newest first, each with its pages and how many of them were bought."""
    from app.ai_usage import _report_label
    tid = ctx.require_tenant()
    counted = """FROM page_ledger l LEFT JOIN report_versions v ON v.id = l.version_id
                 LEFT JOIN reports r ON r.id = v.report_id
                 WHERE l.tenant_id = :t AND l.kind = 'usage' AND v.status IS DISTINCT FROM 'failed'"""
    with db.session(ctx) as s:
        total = s.scalar(text(f"SELECT count(*) {counted}"), {"t": tid}) or 0
        rows = s.execute(text(f"""SELECT l.created_at, l.pages, -l.added AS from_added, v.version_no, r.id AS report_id,
                                         r.company_name, r.period, r.fiscal_year, r.deleted_at {counted}
                                  ORDER BY l.created_at DESC, l.id DESC LIMIT :n OFFSET :o"""),
                         {"t": tid, "n": limit, "o": offset}).all()
    return {"total": total, "items": [
        {"at": r.created_at.isoformat(), "pages": r.pages, "from_added": r.from_added, "version_no": r.version_no,
         "report": _report_label(r.company_name, r.period, r.fiscal_year),
         "report_id": str(r.report_id) if r.report_id and r.deleted_at is None else None} for r in rows]}
