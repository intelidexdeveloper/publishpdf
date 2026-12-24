"""A second worker server that runs only while it's needed. STANDBY_WORKER_INSTANCE_ID names a stopped
EC2 server set up like the first worker. The first worker's supervisor starts it once an upload has waited
STANDBY_START_MINUTES, and stops it again after STANDBY_STOP_MINUTES with no work at all. A stopped
server costs only its disk. Set the ID on the first worker only (docs/scaling-setup.md)."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from app import jobs
from app.config import get_settings

log = logging.getLogger(__name__)
EVERY = 60.0


def _ec2() -> Any:  # pragma: no cover - needs the server's IAM role
    """EC2 with the server's own IAM role. Not the AWS_* variables: those are the file storage's keys."""
    import boto3
    from botocore.credentials import InstanceMetadataFetcher, InstanceMetadataProvider
    c = InstanceMetadataProvider(iam_role_fetcher=InstanceMetadataFetcher(timeout=2, num_attempts=2)).load()
    if c is None:
        raise RuntimeError("this server has no IAM role (or its metadata hop limit is 1: a container needs 2)")
    k = c.get_frozen_credentials()
    return boto3.client("ec2", region_name=get_settings().standby_worker_region, aws_access_key_id=k.access_key,
                        aws_secret_access_key=k.secret_key, aws_session_token=k.token)


class Standby:
    def __init__(self, client=_ec2, clock=time.monotonic) -> None:
        self.client, self.clock = client, clock
        self.idle_since: float | None = None
        self.stopped = False                 # (asked to stop since it was last needed)

    def look(self) -> str | None:
        """One look at the queue: "start", "stop" or None."""
        cfg = get_settings()
        q, now = jobs.queue_health(), self.clock()
        ids = [cfg.standby_worker_instance_id]
        if q["queued"] or q["running"]:
            self.idle_since = None
            if (q["oldest_queued_seconds"] or 0) >= cfg.standby_start_minutes * 60:
                self.client().start_instances(InstanceIds=ids)      # (no effect on one that is running)
                self.stopped = False
                return "start"
            return None
        self.idle_since = now if self.idle_since is None else self.idle_since
        if not self.stopped and now - self.idle_since >= cfg.standby_stop_minutes * 60:
            self.client().stop_instances(InstanceIds=ids)
            self.stopped = True
            return "stop"
        return None


def watch() -> threading.Thread | None:
    """Keep looking, beside the job slots (they may all be busy: that is when help is needed)."""
    if not get_settings().standby_worker_instance_id:
        return None

    def loop() -> None:  # pragma: no cover - runs in the worker's supervisor
        standby = Standby()
        while True:
            try:
                if did := standby.look():
                    log.info("standby worker: %s", did)
            except Exception:  # noqa: BLE001 - never stops the worker
                log.exception("standby worker check failed")
            time.sleep(EVERY)
    t = threading.Thread(target=loop, name="standby-worker", daemon=True)
    t.start()
    return t
