"""Does a GA4 Measurement ID exist? Asked of Google's public tag address, the one every published
page loads the tag from, so a made-up ID is caught when it is typed instead of silently counting
nothing.

Google answers 200 for any ID. For one that exists, the script holds that stream's own settings and
its tags name the ID; for one that doesn't, it is one fixed template whose tags take the ID from a
variable (["macro",1]). Google doesn't document this, so only that exact template means "not found":
any other answer is "unknown" and never stops anyone from saving. An ID that exists isn't proof that
it belongs to the workspace; only a visit in the owner's Google Analytics shows that."""

from __future__ import annotations

import logging
import re
import time
from typing import Literal

log = logging.getLogger(__name__)

Status = Literal["found", "not_found", "unknown"]

TAG_URL = "https://www.googletagmanager.com/gtag/js"
TIMEOUT = 6.0
# How long an answer is reused. "Not found" is short: a new stream can take a few minutes to appear.
KEEP: dict[str, float] = {"found": 24 * 3600.0, "not_found": 30.0}
_CACHE: dict[str, tuple[float, Status]] = {}
_CACHE_MAX = 2000

_TAGS = re.compile(r'"tags":(\[.*?\]),\s*"predicates"', re.S)
_TEMPLATE = '"vtp_instanceDestinationId":["macro"'


def _fetch(measurement_id: str) -> str | None:
    """Google's tag script for the ID; None when it couldn't be fetched."""
    import httpx
    try:
        r = httpx.get(TAG_URL, params={"id": measurement_id}, timeout=TIMEOUT)
    except httpx.HTTPError as e:
        log.warning("couldn't check a GA4 ID with Google: %s", type(e).__name__)
        return None
    return r.text if r.status_code == 200 else None


def read_answer(script: str | None, measurement_id: str) -> Status:
    m = _TAGS.search(script or "")
    if not m:
        return "unknown"
    if measurement_id in m.group(1):
        return "found"
    return "not_found" if _TEMPLATE in m.group(1) else "unknown"


def status(measurement_id: str) -> Status:
    """(measurement_id: already checked to be G- and 10 letters or digits)"""
    now = time.monotonic()
    hit = _CACHE.get(measurement_id)
    if hit and now - hit[0] < KEEP[hit[1]]:
        return hit[1]
    answer = read_answer(_fetch(measurement_id), measurement_id)
    if answer in KEEP:
        if len(_CACHE) >= _CACHE_MAX:
            _CACHE.clear()
        _CACHE[measurement_id] = (now, answer)
    return answer
