"""Domain verification/monitoring jobs and the periodic scheduler."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, text

from app.config import get_settings
from app import audit, cloudflare, db, domains, emailer, jobs
from app.models import Domain, Membership, Report, Tenant, User
from app.render import site_index
from app.reports import rebuild_site
from app.tenancy import Context, system_context, worker_context

log = logging.getLogger(__name__)

# Hooks for tests.
RESOLVER: domains.Resolver = domains.live_resolver
TLS_PROBE: domains.TlsProbe | None = None
SSL_GRACE = timedelta(hours=2)


class DomainUnavailable(ValueError):
    """The domain was removed before its queued or manual check could run."""


# The states in which a workspace has shown a hostname is its own.
OWNED = ("verified", "ssl_issuing", "live")


def owned_elsewhere(hostname: str, tenant_id: uuid.UUID) -> bool:
    """Another workspace has this hostname verified. (Having only entered it keeps nobody out.)"""
    with db.session(system_context()) as s:
        return s.scalar(select(Domain.id).where(Domain.hostname == hostname, Domain.tenant_id != tenant_id,
                                                Domain.status.in_(OWNED)).limit(1)) is not None


def run_check(ctx: Context, domain_id: uuid.UUID, *, actor: uuid.UUID | None = None) -> Domain:
    now = datetime.now(timezone.utc)
    with db.session(ctx) as s:
        d = s.get(Domain, domain_id)
        if d is None or d.status == "removed":
            raise DomainUnavailable("domain not found")
        hostname, token, before, checked = d.hostname, d.verify_token, d.status, d.last_checked_at
    view = RESOLVER(hostname)
    res = domains.evaluate(hostname, token, before, view, TLS_PROBE, now=now)
    taken = domains.CheckResult("failed", "taken", domains.FAILURES["taken"].format(h=hostname))
    if res.status in OWNED and before not in OWNED and owned_elsewhere(hostname, ctx.require_tenant()):
        res = taken
    # Its records are right: Cloudflare, when it's in front, needs to know the name to serve it.
    if cloudflare.enabled() and (res.status != "failed" or res.failure_code == "cert_failed"):
        cloudflare.ensure(hostname)
    with db.session(ctx) as s:
        # One check of a hostname at a time stores its answer: two workspaces never both get it.
        s.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"domain:{hostname}"})
        if res.status in OWNED and before not in OWNED and owned_elsewhere(hostname, ctx.require_tenant()):
            res = taken
        d = s.scalar(select(Domain).where(Domain.id == domain_id).with_for_update())
        if d is None:
            raise DomainUnavailable("domain not found")
        # A removal or a newer completed check wins while this job was waiting for DNS/TLS.
        if d.hostname != hostname or d.status != before or d.last_checked_at != checked:
            s.expunge(d)
            return d
        d.last_checked_at = now
        prev = d.status
        res, d.failing_since = domains.confirm_failure(res, prev, d.failing_since, now)
        if (res.status == "ssl_issuing" and prev == "ssl_issuing" and res.failure_code is None
                and d.verified_at and now - d.verified_at > SSL_GRACE):
            res = domains.CheckResult("failed", "cert_failed", domains.FAILURES["cert_failed"].format(
                detail="no valid certificate after two hours"))
        # A recovery starts a new certificate issuance window even for a previously live domain.
        if res.status in ("verified", "ssl_issuing", "live") and (d.verified_at is None or prev == "failed"):
            d.verified_at = now
        d.status = res.status
        d.failure_code, d.failure_reason = res.failure_code, res.failure_reason
        if res.cert_expires_at:
            d.cert_expires_at = res.cert_expires_at
        went_live = res.status == "live" and prev != "live"
        if went_live:
            d.live_at = now
        if prev != d.status:
            audit.record(s, ctx, "domain.status_changed", target_type="domain", target_id=d.id,
                         actor_user_id=actor, before={"status": prev},
                         after={"status": d.status, "reason": d.failure_reason})
        broke = prev == "live" and d.status == "failed"
        # A certificate that missed its renewal is told once: no alert since its renewal became
        # overdue. It doesn't wait for (or repeat with) the six-hour limit on "site broke" alerts.
        renewal_missed = (res.failure_code == "cert_expiring" and res.warn_from is not None
                          and (d.last_alert_at is None or d.last_alert_at < res.warn_from))
        if renewal_missed or (broke and (d.last_alert_at is None or now - d.last_alert_at > timedelta(hours=6))):
            d.last_alert_at = now
            _alert(s, ctx, d)
        if went_live or broke:
            rebuild_site(s, ctx)          # canonical origin / sitemap switch to (or away from) the subdomain
        s.flush()
        s.expunge(d)
        return d


def _alert(s, ctx: Context, d: Domain) -> None:
    tenant = s.get(Tenant, ctx.tenant_id)
    admins = s.scalars(select(User.email).join(Membership, Membership.user_id == User.id)
                       .where(Membership.tenant_id == ctx.tenant_id, Membership.role == "client_admin")).all()
    with db.session(system_context()) as ss:
        platform = ss.scalars(select(User.email).where(User.is_platform_admin.is_(True))).all()
    company = tenant.name if tenant else ""
    from app import emails
    ws = tenant.slug if tenant is not None and getattr(tenant, "slug", None) else f"t/{ctx.tenant_id}"
    link = f"{get_settings().dashboard_url}/{ws}/domain"
    if d.failure_code == "cert_expiring":
        until = f"{d.cert_expires_at:%d %b %Y, %H:%M} UTC" if d.cert_expires_at else None
        mail = emails.domain_cert_not_renewed(d.hostname, company, until, get_settings().acme_ca_domains, link)
    else:
        mail = emails.domain_problem(d.hostname, company, d.failure_reason or "", link)
    for to in sorted(set(admins) | set(platform)):
        try:
            emailer.send_mail(to, mail, soon=False)
        except Exception:  # noqa: BLE001 - an alert failure must not break monitoring
            log.exception("failed to send domain alert")


@jobs.handler("domain.check")
def domain_check_job(ctx: Context, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        d = run_check(ctx, uuid.UUID(payload["domain_id"]))
    except DomainUnavailable:
        return {"status": "removed", "reason": None}
    return {"status": d.status, "reason": d.failure_reason}


@jobs.handler("domain.forget")
def domain_forget_job(ctx: Context, payload: dict[str, Any]) -> dict[str, Any]:
    """Take a removed domain off Cloudflare, unless a workspace has connected it again since."""
    host = payload["hostname"]
    with db.session(system_context()) as s:
        if s.scalar(select(Domain.id).where(Domain.hostname == host, Domain.status != "removed")):
            return {"forgotten": False}
    return {"forgotten": cloudflare.enabled() and cloudflare.forget(host)}


@jobs.periodic(60)
def schedule_due_checks(now: datetime | None = None) -> int:
    """Called by the worker loop: enqueue checks for domains that are due."""
    now = now or datetime.now(timezone.utc)
    with db.session(system_context()) as s:
        rows = s.scalars(select(Domain).where(Domain.status != "removed")).all()
        due = [(d.id, d.tenant_id) for d in rows
               if d.last_checked_at is None or now - d.last_checked_at >= domains.check_interval(
                   d.status, d.created_at, now, failing=d.failing_since is not None)]
    n = 0
    bucket = now.strftime("%Y%m%d%H%M")
    for did, tid in due:
        ctx = worker_context(tid)
        with db.session(ctx) as s:
            jobs.enqueue(s, ctx, "domain.check", {"domain_id": str(did)}, idempotency_key=f"domain:{did}:{bucket}",
                         max_attempts=1)
        n += 1
    return n


@jobs.handler("site.refresh")
def refresh_site_job(ctx: Context, payload: dict[str, Any]) -> dict[str, Any]:
    with db.session(ctx) as s:
        return {"reports": len(rebuild_site(s, ctx)["reports"])}


_REFRESHED: set[int] = set()          # designs this process has already queued


@jobs.periodic(300)
def refresh_sites() -> int:
    """A site's home page, archive and llms.txt are files written at a publish or a settings save,
    so a new design would reach a live site only at its next one. Rebuild each site with a published
    report once per design (site_index.DESIGN): the job's key makes a second one a no-op."""
    if site_index.DESIGN in _REFRESHED:
        return 0
    with db.session(system_context()) as s:
        tenants = s.scalars(select(Report.tenant_id).where(Report.deleted_at.is_(None),
                                                           Report.live_version_id.is_not(None)).distinct()).all()
    for tid in tenants:
        ctx = worker_context(tid)
        with db.session(ctx) as s:
            jobs.enqueue(s, ctx, "site.refresh", {}, idempotency_key=f"site.refresh:{site_index.DESIGN}")
    _REFRESHED.add(site_index.DESIGN)
    return len(tenants)


@jobs.periodic(240)
def keep_api_warm() -> None:
    """Request the API's /healthz so serverless hosts keep instances warm. A serverless
    Python instance answers one request at a time, and the dashboard fires several at
    once right after sign-in (reports, domain, ...): with one warm instance the second
    request waited ~9 s for a cold one. KEEP_WARM_INSTANCES requests are sent at the same
    moment, so that many instances stay warm."""
    cfg = get_settings()
    url = cfg.keep_warm_url
    if not url:
        return
    import httpx
    from concurrent.futures import ThreadPoolExecutor

    def ping(_: int) -> None:
        try:
            httpx.get(url, timeout=15)
        except httpx.HTTPError:
            pass                  # best effort; the next tick tries again

    n = max(1, cfg.keep_warm_instances)
    with ThreadPoolExecutor(max_workers=n) as pool:
        list(pool.map(ping, range(n)))
