"""Direct uploads nobody came back for. The browser sends a large PDF straight to storage, then asks
the API to open it, which moves it on. A tab closed in between leaves the file behind: nothing
refers to it, and nothing else deletes it."""

from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import select

from app import db, jobs, storage
from app.models import Tenant
from app.tenancy import system_context, worker_context

log = logging.getLogger(__name__)

KEEP = timedelta(hours=6)           # (an upload link lasts 15 minutes; a slow upload is long done)


@jobs.periodic(3600)
def delete_unused_uploads() -> int:
    with db.session(system_context()) as s:
        tenants = s.scalars(select(Tenant.id)).all()
    n = 0
    for tid in tenants:
        try:
            n += storage.delete_unused_uploads(worker_context(tid), KEEP)
        except Exception:  # noqa: BLE001 - one workspace's trouble must not stop the others'
            log.exception("unused uploads of %s weren't cleaned up", tid)
    return n
