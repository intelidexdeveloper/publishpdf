"""Page views, written in batches. A view used to be its own transaction, inside the visitor's request:
a traffic spike was as many database writes as visitors. Now a view is noted in memory and a background
thread writes what has gathered every VIEW_LOG_SECONDS, in one statement. A database that can't be
reached keeps them waiting (up to MAX_WAITING); a server that stops writes them first (`flush`)."""

from __future__ import annotations

import logging
import threading
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import insert, text

from app import db, jobs
from app.config import get_settings
from app.models import EdgeHit
from app.tenancy import system_context

log = logging.getLogger(__name__)

BATCH, MAX_WAITING = 500, 50_000
_WAITING: deque[dict[str, Any]] = deque()
_START, _WRITE = threading.Lock(), threading.Lock()
_WAKE = threading.Event()
_THREAD: list[threading.Thread] = []


def add(**view: Any) -> None:
    """Note one view (EdgeHit's columns). Written at once where a background thread can't be relied
    on: VIEW_LOG_SECONDS=0, or a serverless host (it freezes between requests)."""
    from app.storage import _serverless
    view["at"] = datetime.now(timezone.utc)
    if get_settings().view_log_seconds <= 0 or _serverless():
        _write([view])
        return
    if len(_WAITING) >= MAX_WAITING:
        _WAITING.popleft()                  # (the database has been away for long: the oldest goes)
    _WAITING.append(view)
    if len(_WAITING) >= BATCH:
        _WAKE.set()
    if not (_THREAD and _THREAD[0].is_alive()):
        with _START:
            if not (_THREAD and _THREAD[0].is_alive()):
                _THREAD[:] = [threading.Thread(target=_loop, name="view-log", daemon=True)]
                _THREAD[0].start()


def flush() -> int:
    """Write every waiting view now. Returns how many were written."""
    n = 0
    with _WRITE:
        while _WAITING:
            batch = [_WAITING.popleft() for _ in range(min(BATCH, len(_WAITING)))]
            try:
                _write(batch)
            except Exception as e:  # noqa: BLE001 - logging must never break serving
                from sqlalchemy.exc import IntegrityError
                if not isinstance(e, IntegrityError):
                    _WAITING.extendleft(reversed(batch))
                    log.exception("page views weren't written; %s waiting", len(_WAITING))
                    break
                n += _one_by_one(batch)     # one of a workspace deleted meanwhile: the others count
            else:
                n += len(batch)
    return n


def _write(views: list[dict[str, Any]]) -> None:
    with db.session(system_context()) as s:
        s.execute(insert(EdgeHit), views)


def _one_by_one(views: list[dict[str, Any]]) -> int:
    n = 0
    for v in views:
        try:
            _write([v])
            n += 1
        except Exception:  # noqa: BLE001
            log.warning("a page view was dropped", exc_info=True)
    return n


def _loop() -> None:
    while True:
        _WAKE.wait(max(0.1, get_settings().view_log_seconds))
        _WAKE.clear()
        flush()


# The oldest rows first, by id (rows are added in time order), so a pass with nothing to do is cheap.
_OLD = text("""DELETE FROM edge_hits WHERE id IN (
                   SELECT id FROM (SELECT id, at FROM edge_hits ORDER BY id LIMIT 5000) o WHERE at < :before)""")


@jobs.periodic(3600)
def clean_up(max_passes: int = 20) -> int:
    """Delete views older than VIEW_KEEP_DAYS (0: keep all). Analytics shows a year at most."""
    days = get_settings().view_keep_days
    if days <= 0:
        return 0
    before, n = datetime.now(timezone.utc) - timedelta(days=max(days, 366)), 0
    for _ in range(max_passes):
        with db.session(system_context()) as s:
            gone = s.execute(_OLD, {"before": before}).rowcount
        n += gone
        if gone < 5000:
            break
    return n
