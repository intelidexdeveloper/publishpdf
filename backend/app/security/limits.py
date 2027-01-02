"""Counting requests against a limit, one at a time per key, so requests sent together can't all be
let through before any of them is counted. Every function takes a system session."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app import db, jobs
from app.tenancy import system_context


def one_at_a_time(s: Session, key: str) -> None:
    """Others asking with this key wait until this transaction ends."""
    s.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"limit:{key}"})


def allow(s: Session, key: str, limit: int, window: timedelta) -> bool:
    """Count one request for `key`; False (and nothing counted) when `limit` were counted within
    `window`. Always True while migration 0029 hasn't been applied yet."""
    one_at_a_time(s, key)
    try:
        with s.begin_nested():
            s.execute(text("DELETE FROM request_limits WHERE key = :k AND at < now() - CAST(:w AS interval)"), {"k": key, "w": window})
            if s.scalar(text("SELECT count(*) FROM request_limits WHERE key = :k"), {"k": key}) >= limit:
                return False
            s.execute(text("INSERT INTO request_limits (key, at) VALUES (:k, clock_timestamp())"), {"k": key})
    except DBAPIError:
        return True
    return True


def count(s: Session, key: str, window: timedelta) -> int:
    """How many requests were counted for `key` within `window` (0 before migration 0029)."""
    try:
        with s.begin_nested():
            return s.scalar(text("SELECT count(*) FROM request_limits WHERE key = :k AND at > now() - CAST(:w AS interval)"),
                            {"k": key, "w": window})
    except DBAPIError:
        return 0


@jobs.periodic(3600)
def clean_up() -> None:
    with db.session(system_context()) as s:
        s.execute(text("DELETE FROM request_limits WHERE at < now() - interval '2 days'"))
