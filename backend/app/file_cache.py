"""Published files kept in the web server's memory, so a popular page isn't fetched from storage for
every visitor. Holds at most PUBLIC_CACHE_MB; what was used longest ago goes first."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict

from app import storage
from app.config import get_settings
from app.tenancy import Context

BUNDLE_SECONDS = 600.0      # a published version's files never change
SITE_SECONDS = 5.0          # the site's own pages do, at a publish (as public.TTL)
_FILES: OrderedDict[str, tuple[float, bytes]] = OrderedDict()
_SIZE = [0]
_LOCK = threading.Lock()
_FETCH = [threading.Lock() for _ in range(64)]       # visitors who want one file at once fetch it once


def _kept(full: str, seconds: float) -> bytes | None:
    with _LOCK:
        hit = _FILES.get(full)
        if hit is None or time.monotonic() - hit[0] >= seconds:
            return None
        _FILES.move_to_end(full)
        return hit[1]


def get(ctx: Context, key: str) -> bytes:
    room = get_settings().public_cache_mb * 1024 * 1024
    if room <= 0:
        return storage.get(ctx, key)
    full = storage.scoped_key(ctx, key)
    seconds = BUNDLE_SECONDS if key.startswith("versions/") else SITE_SECONDS
    if (data := _kept(full, seconds)) is not None:
        return data
    with _FETCH[hash(full) % len(_FETCH)]:
        if (data := _kept(full, seconds)) is not None:
            return data
        data = storage.get(ctx, key)
        if len(data) <= room // 8:
            with _LOCK:
                old = _FILES.pop(full, None)
                _SIZE[0] += len(data) - (len(old[1]) if old else 0)
                _FILES[full] = (time.monotonic(), data)
                while _SIZE[0] > room:
                    _SIZE[0] -= len(_FILES.popitem(last=False)[1][1])
        return data


def clear() -> None:
    with _LOCK:
        _FILES.clear()
        _SIZE[0] = 0
