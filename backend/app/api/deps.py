"""FastAPI dependencies: who is calling, and which tenant they're acting in."""

from __future__ import annotations

import ipaddress
import secrets
import uuid
from collections.abc import Callable

from fastapi import Depends, HTTPException, Path, Request, status
from sqlalchemy import and_, select

from app import db
from app.config import get_settings
from app.models import Membership, Tenant
from app.security.auth import DEMO_EMAIL, AuthState, resolve_session, resolve_session_in_tenant
from app.tenancy import Context, Role, tenant_context


def _forwarded(request: Request) -> list[str]:
    """The addresses in X-Forwarded-For. Anyone can send the first ones; each proxy adds the
    address it saw itself to the end."""
    return [a.strip() for a in ",".join(request.headers.getlist("x-forwarded-for")).split(",") if a.strip()]


def _address(text: str) -> str | None:
    """A valid address, or None. An IPv6 one is its network (/64): a single connection has every
    address in it to use, so counting them one by one would count nothing."""
    try:
        ip = ipaddress.ip_address(text.strip("[]").split("%")[0])
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network((int(ip), 64), strict=False).network_address)
    return str(ip)


def _through_dashboard(request: Request) -> bool | None:
    """Whether the request shows the dashboard host's secret (None: no secret is set here)."""
    secret = get_settings().trusted_proxy_secret
    return secrets.compare_digest(request.headers.get("x-ppdf-proxy", "").encode(), secret.encode()) if secret else None


def client_ip(request: Request) -> str | None:
    """The visitor's address as our own proxies saw it (TRUSTED_PROXY_HOPS), never as the request
    claims it: sign-up and code limits count by it."""
    hops, chain = get_settings().trusted_proxy_hops, _forwarded(request)
    if hops and _through_dashboard(request) is False:
        hops = 1
    if hops and chain and (found := _address(chain[-min(hops, len(chain))])):
        return found
    return peer_ip(request)


def peer_ip(request: Request) -> str | None:
    """The machine that connected to our host: the last proxy's word, which nobody can make up. None
    when that is the dashboard's host itself: everyone comes through it, so a limit on it would let
    a few people use up everyone's sign-ins, and client_ip is certain then."""
    if _through_dashboard(request):
        return None
    chain = _forwarded(request)
    if get_settings().trusted_proxy_hops and chain and (found := _address(chain[-1])):
        return found
    return request.client.host if request.client else None


def auth_state(request: Request) -> AuthState | None:
    return resolve_session(request.cookies.get(get_settings().session_cookie_name))


def partial_auth(state: AuthState | None = Depends(auth_state)) -> AuthState:
    """Signed in, MFA not necessarily done. Only for the MFA endpoints, /me and logout."""
    if state is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Please sign in.")
    return state


def full_auth(state: AuthState = Depends(partial_auth)) -> AuthState:
    if not state.fully_authenticated:
        detail = "mfa_enrollment_required" if not state.mfa_enrolled else "mfa_required"
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail)
    return state


def platform_admin(state: AuthState = Depends(full_auth)) -> AuthState:
    if not state.user.is_platform_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Platform admins only.")
    return state


def admin_context(state: AuthState = Depends(platform_admin)) -> Context:
    return Context(user_id=state.user.id, tenant_id=None, platform_admin=True)


def tenant_ctx(request: Request, tenant_id: uuid.UUID = Path(...)) -> Context:
    """Resolve the caller's role in `tenant_id`. Non-members get 404 (not 403), so
    tenant ids can't be probed for existence. The session and the membership are checked
    in one query (every workspace request needs both)."""
    state, tenant, membership = resolve_session_in_tenant(
        request.cookies.get(get_settings().session_cookie_name), tenant_id)
    full_auth(partial_auth(state))                  # same 401/403 answers as other routes
    assert state is not None
    request.state.auth = state
    if tenant is None or (membership is None and not state.user.is_platform_admin):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
    if tenant.status != "active" and not state.user.is_platform_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This workspace is suspended. Contact support.")
    role = Role(membership.role) if membership else None
    request.state.demo = state.user.email == DEMO_EMAIL
    return tenant_context(state.user.id, tenant_id, role, platform_admin=state.user.is_platform_admin)


DEMO_MAY = {"report.view", "jobs.view"}


def require(permission: str) -> Callable[[Context], Context]:
    def check(request: Request, ctx: Context = Depends(tenant_ctx)) -> Context:
        if request.state.demo and (permission not in DEMO_MAY or request.method not in ("GET", "HEAD")):
            # everyone who tries the demo is this same account: nobody may leave anything in it,
            # or change what the next visitor finds
            raise HTTPException(status.HTTP_403_FORBIDDEN, "The demo is for looking around. Make a free account to do this.")
        if not ctx.can(permission):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role doesn't allow this.")
        return ctx
    return check
