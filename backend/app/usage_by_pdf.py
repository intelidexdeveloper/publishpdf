"""Usage by PDF: what each PDF used of the plan's two allowances, PDF pages (app.page_meter) and AI
credits (app.ai_usage), over the time the meters on the Usage page count (this month, UTC, or the
free trial) or one earlier month. It counts exactly the rows the meters count, so the PDFs add up
to them; AI work that isn't about one PDF is an item of its own."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from app import db
from app.ai_usage import FEATURES, _month_start, _next_month, _report_label, shown
from app.tenancy import Context

_PAGES = text("""
    SELECT v.report_id, sum(l.pages) AS pages, -sum(l.added) AS from_added, count(*) AS uploads, max(l.created_at) AS at
    FROM page_ledger l LEFT JOIN report_versions v ON v.id = l.version_id
    WHERE l.tenant_id = :t AND l.kind = 'usage' AND v.status IS DISTINCT FROM 'failed'
      AND l.created_at >= :a AND l.created_at < :b
    GROUP BY 1""")

_CREDITS = text("""
    SELECT v.report_id, u.feature, sum(u.credits) AS credits, max(u.created_at) AS at
    FROM ai_usage u LEFT JOIN report_versions v ON v.id = u.version_id
    WHERE u.tenant_id = :t AND u.created_at >= :a AND u.created_at < :b
    GROUP BY 1, 2""")

# The PDF itself: how many pages the newest one uploaded to the report has.
_REPORTS = text("""
    SELECT DISTINCT ON (r.id) r.id, r.company_name, r.period, r.fiscal_year, r.deleted_at, f.page_count
    FROM reports r LEFT JOIN report_versions v ON v.report_id = r.id LEFT JOIN source_files f ON f.id = v.source_file_id
    WHERE r.tenant_id = :t AND r.id = ANY(:ids) ORDER BY r.id, v.version_no DESC""")

_MONTHS = text("""
    SELECT DISTINCT to_char(created_at AT TIME ZONE 'UTC', 'YYYY-MM') AS m FROM (
        SELECT created_at FROM ai_usage WHERE tenant_id = :t
        UNION ALL SELECT created_at FROM page_ledger WHERE tenant_id = :t AND kind = 'usage') x
    ORDER BY 1 DESC LIMIT 12""")


def by_pdf(ctx: Context, month: str | None = None) -> dict[str, Any]:
    """`month` ("2026-11"): that calendar month; None: the time the meters count now."""
    from app import trial
    tid = ctx.require_tenant()
    a = _month_start(month)
    b = _next_month(a)
    on_trial = False
    with db.session(ctx) as s:
        if month is None:
            row = s.execute(text("SELECT plan, trial_started_at FROM tenants WHERE id = :t"), {"t": tid}).one()
            on_trial = trial.applies(row.plan)
            if on_trial and row.trial_started_at is not None:
                a = row.trial_started_at
        window = {"t": tid, "a": a, "b": b}
        pages = s.execute(_PAGES, window).all()
        credits = s.execute(_CREDITS, window).all()
        ids = list({r.report_id for r in (*pages, *credits) if r.report_id})
        reports = {r.id: r for r in s.execute(_REPORTS, {"t": tid, "ids": ids})} if ids else {}
        months = [r.m for r in s.execute(_MONTHS, {"t": tid})]
    items: dict[Any, dict[str, Any]] = {}

    def item(rid, at) -> dict[str, Any]:
        e = items.setdefault(rid, {"at": at, "pages": 0, "from_added": 0, "uploads": 0, "credits": 0.0, "features": []})
        e["at"] = max(e["at"], at)
        return e
    for r in pages:
        item(r.report_id, r.at).update(pages=int(r.pages), from_added=int(r.from_added), uploads=r.uploads)
    for r in credits:
        e = item(r.report_id, r.at)
        e["credits"] += float(r.credits)
        e["features"].append((FEATURES.get(r.feature, r.feature), float(r.credits)))
    out = []
    for rid, e in sorted(items.items(), key=lambda kv: (kv[0] is not None, kv[1]["at"]), reverse=True):
        r = reports.get(rid)
        out.append({
            "report_id": str(rid) if r is not None and r.deleted_at is None else None,
            "report": _report_label(r.company_name, r.period, r.fiscal_year) if r is not None else None,
            "deleted": r is not None and r.deleted_at is not None,
            "pdf_pages": r.page_count if r is not None else None,
            "at": e["at"].isoformat(), "pages": e["pages"], "from_added": e["from_added"], "uploads": e["uploads"],
            "credits": round(e["credits"], 1),
            "features": [{"label": label, "credits": round(c, 1)} for label, c in sorted(e["features"], key=lambda x: -x[1])]})
    return {"month": a.strftime("%Y-%m") if not on_trial else None, "trial": on_trial, "months": months, "items": out,
            "totals": {"pages": sum(e["pages"] for e in items.values()),
                       "credits": shown(sum(e["credits"] for e in items.values()))}}
