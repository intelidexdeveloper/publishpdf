"""How long a build will take, said before it starts ("about 6 minutes: you can close this page").

A build is three stages, each roughly a fixed start-up plus time per PDF page: reading the PDF
(one model call per page, a few at once), drawing the web page, and the checks. The time per
page is this workspace's own recent builds when there are enough of them (the median, so one
slow build doesn't skew it), else the defaults below. Queue waits aren't counted: the live
progress screen takes over once the build starts.
"""

from __future__ import annotations

import statistics
from datetime import datetime, timedelta, timezone
from typing import Any

# seconds: (start-up, per page) for each stage, when the workspace has no history yet
DEFAULTS: dict[str, tuple[float, float]] = {
    "extract": (20.0, 6.0),
    "render": (10.0, 0.6),
    "render_exact": (10.0, 0.4),
    "validate": (15.0, 1.5),
}
HISTORY_DAYS = 30
MIN_SAMPLES = 3
STAGES = {"read": ("extract", "render", "validate"), "rebuild": ("render", "validate")}


def _per_page_history(s, kind: str, start: float = 0.0) -> float | None:
    """The median seconds per page of this workspace's recent finished jobs of one kind, after
    taking off the stage's fixed start-up (`start`, which `estimate` adds back once): without
    that, a short PDF's start-up counted as page time and every estimate after it ran long."""
    from sqlalchemy import select
    from app.models import Job, ReportVersion, SourceFile
    since = datetime.now(timezone.utc) - timedelta(days=HISTORY_DAYS)
    try:
        with s.begin_nested():
            # (page counts from source_files, never from schema_json: that would read up to 40 whole
            # extractions, several MB each, and the progress screen asks for this every few seconds)
            rows = s.execute(select(Job.started_at, Job.finished_at, SourceFile.page_count)
                             .join(ReportVersion, ReportVersion.id == Job.version_id)
                             .join(SourceFile, SourceFile.id == ReportVersion.source_file_id)
                             .where(Job.kind == f"pipeline.{kind}", Job.status == "succeeded",
                                    Job.started_at.is_not(None), Job.finished_at.is_not(None), Job.created_at >= since)
                             .order_by(Job.created_at.desc()).limit(40)).all()
    except Exception:  # noqa: BLE001 - no history to go by: the defaults
        return None
    per = []
    for started, finished, pages in rows:
        try:
            n = int(pages or 0)
        except (TypeError, ValueError):
            continue
        secs = (finished - started).total_seconds()
        if n > 0 and secs > 0:
            per.append(max(0.0, secs - start) / n)
    return statistics.median(per) if len(per) >= MIN_SAMPLES else None


def estimate(s, page_count: int, *, edition: str = "web", what: str = "read") -> dict[str, Any]:
    """{"seconds", "minutes", "label"}: about how long reading, building and checking a PDF of
    `page_count` pages takes (`what` "read"), or building and checking it again ("rebuild")."""
    total = 0.0
    for stage in STAGES[what]:
        key = "render_exact" if stage == "render" and edition == "exact" else stage
        start, per_page = DEFAULTS[key]
        seen = _per_page_history(s, stage, start) if s is not None else None
        total += start + (seen if seen is not None else per_page) * max(1, page_count)
    seconds = int(round(total))
    return {"seconds": seconds, "minutes": max(1, round(seconds / 60)), "label": label(seconds)}


def label(seconds: float) -> str:
    """"Under a minute", "About 4 minutes", "About 1 hour 10 minutes": never an exact countdown."""
    if seconds < 60:
        return "Under a minute"
    mins = round(seconds / 60)
    if mins < 60:
        return f"About {mins} minute{'s' if mins != 1 else ''}"
    h, m = divmod(mins, 60)
    return f"About {h} hour{'s' if h != 1 else ''}" + (f" {m} minutes" if m >= 5 else "")


# ------------------------------------------------------------------ credits

# How many of the workspace's pages (AI credits, shown as pages: app.plans) a build uses is what
# its AI work really cost, so a dense PDF uses more than a light one. Before a build we say about
# how much, from what this workspace's recent PDFs really used per page (the middle half of them,
# so the range is honest without one odd PDF stretching it); with too few of its own, the typical
# rate (plans.CREDITS_PER_PAGE) give or take a quarter.
CREDIT_HISTORY_DAYS = 90
CREDIT_SPREAD = 0.25


def _credits_per_page_history(s) -> list[float]:
    from sqlalchemy import text
    try:
        with s.begin_nested():
            rows = s.execute(text("""
                SELECT sum(u.credits) AS credits, sf.page_count AS pages
                FROM ai_usage u
                JOIN report_versions v ON v.id = u.version_id
                JOIN source_files sf ON sf.id = v.source_file_id
                WHERE u.created_at >= now() - make_interval(days => :days) AND sf.page_count > 0
                GROUP BY u.version_id, sf.page_count
                ORDER BY max(u.created_at) DESC LIMIT 60"""), {"days": CREDIT_HISTORY_DAYS}).all()
    except Exception:  # noqa: BLE001 - no history to go by: the typical rate
        return []
    return sorted(float(r.credits) / int(r.pages) for r in rows if r.credits and float(r.credits) > 0)


def credits(s, page_count: int) -> dict[str, Any]:
    """{"low", "high"} credits and {"pages_low", "pages_high"} as pages, plus "label" ("About
    55–70 pages") and "basis" ("history" or "typical"): what building a PDF this long will use."""
    from app import plans
    n = max(1, page_count)
    per = _credits_per_page_history(s) if s is not None else []
    if len(per) >= MIN_SAMPLES:
        q = statistics.quantiles(per, n=4, method="inclusive") if len(per) > 1 else [per[0]] * 3
        lo_rate, hi_rate, basis = q[0], q[2], "history"
    else:
        rate = plans.CREDITS_PER_PAGE
        lo_rate, hi_rate, basis = rate * (1 - CREDIT_SPREAD), rate * (1 + CREDIT_SPREAD), "typical"
    low, high = max(1, round(lo_rate * n)), max(1, round(hi_rate * n))
    p_lo, p_hi = plans.pages_for(low), plans.pages_for(high)
    return {"low": low, "high": high, "pages_low": p_lo, "pages_high": p_hi, "basis": basis,
            "label": f"About {p_lo:,} page{'s' if p_lo != 1 else ''}" if p_lo == p_hi
            else f"About {p_lo:,}–{p_hi:,} pages"}
