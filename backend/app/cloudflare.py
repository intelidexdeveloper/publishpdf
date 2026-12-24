"""Customers' domains behind Cloudflare (Cloudflare for SaaS), which keeps their pictures and fonts
close to visitors and issues their certificates. On once CLOUDFLARE_API_TOKEN and CLOUDFLARE_ZONE_ID are
set; without them nothing here runs, and Caddy on our own server issues the certificates.

A customer changes nothing: their CNAME still names PLATFORM_TARGET_HOSTNAME, which then is Cloudflare's.
Cloudflare only answers for hostnames registered with it, so each verified domain is (docs/scaling-setup.md)."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)

API = "https://api.cloudflare.com/client/v4"
SSL = {"method": "http", "type": "dv", "settings": {"min_tls_version": "1.2"}}
TRANSPORT: httpx.BaseTransport | None = None        # (tests)


def enabled() -> bool:
    cfg = get_settings()
    return bool(cfg.cloudflare_api_token and cfg.cloudflare_zone_id)


def _call(method: str, path: str = "", **kw: Any) -> Any:
    cfg = get_settings()
    with httpx.Client(timeout=10, transport=TRANSPORT) as c:
        r = c.request(method, f"{API}/zones/{cfg.cloudflare_zone_id}/custom_hostnames{path}",
                      headers={"Authorization": f"Bearer {cfg.cloudflare_api_token}"}, **kw)
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code >= 400 or not body.get("success", True):
        said = "; ".join(str(e.get("message")) for e in body.get("errors") or []) or r.text[:200]
        raise RuntimeError(f"Cloudflare {method} custom hostname failed ({r.status_code}): {said}")
    return body.get("result")


def _find(hostname: str) -> dict | None:
    return next((h for h in _call("GET", params={"hostname": hostname}) or [] if h.get("hostname") == hostname), None)


def ensure(hostname: str) -> str | None:
    """Register a verified domain with Cloudflare, once; ask again for a certificate that timed out.
    Returns the certificate's state there, or None when Cloudflare couldn't be asked (tried again at
    the domain's next check). Never raises: a domain's check goes on without it."""
    try:
        got = _find(hostname)
        if got is None:
            got = _call("POST", json={"hostname": hostname, "ssl": SSL})
            log.info("registered %s with Cloudflare", hostname)
        elif (got.get("ssl") or {}).get("status") in ("validation_timed_out", "issuance_timed_out", "expired"):
            got = _call("PATCH", f"/{got['id']}", json={"ssl": SSL})
        return ((got or {}).get("ssl") or {}).get("status")
    except (httpx.HTTPError, RuntimeError):
        log.exception("couldn't register %s with Cloudflare", hostname)
        return None


def forget(hostname: str) -> bool:
    """Take a removed domain off Cloudflare (each registered one counts towards the bill)."""
    got = _find(hostname)
    if got is None:
        return False
    _call("DELETE", f"/{got['id']}")
    return True
