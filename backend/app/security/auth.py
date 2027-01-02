"""Passwordless auth: 6-digit email codes (and magic links for invites), optional TOTP,
self-serve sign-up, and tenant invites.

Security properties:
- Tokens (magic link, invite, session) are 256-bit random; only their SHA-256 is stored.
- Login never reveals whether an email has an account.
- Magic links and invites are single-use (consumed with a conditional UPDATE).
- MFA is required for platform admins and anyone who is client_admin in any tenant
  (the roles that can publish). It is evaluated on every request, so promoting a
  reviewer to admin demands MFA from their next request on.
- A session that has not passed MFA can still reach the MFA endpoints (enrol /
  verify / logout) — gating the *operation*, never the way out of the gate.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

import pyotp
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import and_, func, select, text
from sqlalchemy.orm import Session, aliased

from app import audit, db, emailer, emails
from app.config import get_settings
from app.models import AuthSession, Invite, LoginToken, Membership, Tenant, User
from app.security import limits
from app.tenancy import Context, Role, system_context, user_context

LOGIN_RATE_LIMIT = 5          # magic links per user per window, for one address on the internet
LOGIN_RATE_LIMIT_ALL = 10     # ...and for all of them together
LOGIN_RATE_WINDOW = timedelta(minutes=15)


class AuthError(Exception):
    """Plain-language auth failure safe to show the user."""


class OtherAccount(AuthError):
    """A link that signs in `email`, opened by someone who didn't ask for it here: followed only
    once they say so. Else a link someone else sent would quietly put them in that person's account,
    and whatever they upload next into that person's workspace."""

    def __init__(self, email: str, current: str | None) -> None:
        self.email = email
        super().__init__(f"You're signed in as {current}. This link signs you in as {email}." if current
                         else f"This link signs you in as {email}.")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _fernet() -> Fernet:
    return Fernet(get_settings().app_secret_key.encode())


def normalize_email(email: str) -> str:
    return email.strip().lower()


# --------------------------------------------------------------------------- login


def request_magic_link(email: str, ip: str | None = None) -> str | None:
    """Email a sign-in link if the account exists. Always returns normally.
    Returns the link only in local development with the console email backend, so
    the dashboard can offer it directly (never in any other environment)."""
    settings = get_settings()
    email = normalize_email(email)
    with db.session(system_context()) as s:
        user = s.scalars(select(User).where(User.email == email)).first()
        if user is None or user.disabled_at is not None:
            return None
        # (a few for each address, so a stranger asking for links doesn't use up the person's own)
        if not limits.allow(s, f"link:{user.id}:{ip}", LOGIN_RATE_LIMIT, LOGIN_RATE_WINDOW):
            return None
        recent = s.scalar(select(func.count()).select_from(LoginToken).where(
            LoginToken.user_id == user.id, LoginToken.created_at > _now() - LOGIN_RATE_WINDOW))
        if recent >= LOGIN_RATE_LIMIT_ALL:
            return None
        token = new_token()
        s.add(LoginToken(user_id=user.id, token_hash=hash_token(token),
                         expires_at=_now() + timedelta(minutes=settings.magic_link_ttl_minutes)))
    link = f"{settings.dashboard_url}/auth/verify?token={quote(token)}"
    emailer.send_mail(email, emails.sign_in_link(link, settings.magic_link_ttl_minutes))
    if settings.env == "development" and settings.email_backend == "console":
        return link
    return None


def asked_here(email: str) -> str:
    """The cookie a browser is given when it asks for a sign-in link to `email`."""
    return hmac.new(get_settings().app_secret_key.encode(), f"link:{normalize_email(email)}".encode(), hashlib.sha256).hexdigest()


def _asked_by(email: str, asked: str | None, current: AuthState | None) -> bool:
    """Whether this browser asked for the link (asked_here's cookie) or is signed in as the same person."""
    return bool(asked and hmac.compare_digest(asked.encode(), asked_here(email).encode())) \
        or (current is not None and current.user.email == email)


def consume_magic_link(token: str, ip: str | None, user_agent: str | None, *, current: AuthState | None = None,
                       asked: str | None = None, confirmed: bool = False) -> str:
    """Exchange a magic-link token for a new session token. OtherAccount (and the link still works)
    unless this browser asked for it (`asked`: asked_here's cookie), is signed in as the same
    person, or the person `confirmed` whose account it opens."""
    with db.session(system_context()) as s:
        if not confirmed:
            email = s.scalar(select(User.email).join(LoginToken, LoginToken.user_id == User.id)
                             .where(LoginToken.token_hash == hash_token(token), LoginToken.used_at.is_(None),
                                    LoginToken.expires_at > func.now()))
            if email is not None and not _asked_by(email, asked, current):
                raise OtherAccount(email, current.user.email if current else None)
        user_id = s.execute(text("""
            UPDATE login_tokens SET used_at = now()
            WHERE token_hash = :h AND used_at IS NULL AND expires_at > now()
            RETURNING user_id"""), {"h": hash_token(token)}).scalar()
        if user_id is None:
            raise AuthError("This sign-in link is invalid or has expired. Request a new one.")
        user = s.get(User, user_id)
        if user is None or user.disabled_at is not None:
            raise AuthError("This account is disabled.")
        session_token = _create_session(s, user.id, ip, user_agent)
        audit.record(s, system_context(), "auth.login", target_type="user", target_id=user.id,
                     actor_user_id=user.id, ip=ip)
    return session_token


def _create_session(s: Session, user_id: uuid.UUID, ip: str | None, user_agent: str | None, *,
                    mfa_verified: bool = False) -> str:
    token = new_token()
    s.add(AuthSession(user_id=user_id, token_hash=hash_token(token), ip=ip,
                      user_agent=(user_agent or "")[:500],
                      mfa_verified_at=_now() if mfa_verified else None,
                      expires_at=_now() + timedelta(hours=get_settings().session_ttl_hours)))
    return token


DEMO_EMAIL = "demo@publishpdf.ai"
DEMO_RATE_LIMIT = 30          # sessions for the shared demo account per window


def me_json(user: User, *, mfa_required: bool, mfa_enrolled: bool, mfa_verified: bool,
            tenants: list[tuple]) -> dict:
    """What GET /api/auth/me returns; sign-in responses carry the same, so the dashboard
    opens without asking again."""
    full = mfa_verified or not mfa_required
    return {
        "user": {"id": str(user.id), "email": user.email, "name": user.name, "is_platform_admin": user.is_platform_admin},
        "mfa": {"required": mfa_required, "enrolled": mfa_enrolled, "verified": mfa_verified,
                "recovery_codes_left": recovery_codes_left(user) if mfa_enrolled else None},
        "fully_authenticated": full,
        "tenants": [{"id": str(t.id), "slug": t.slug, "name": t.name, "status": t.status, "role": role}
                    for t, role in tenants] if full else [],
    }


def sign_in_demo(ip: str | None, user_agent: str | None) -> tuple[str, dict]:
    """Sign in the shared demo account, with no email code. Returns (token, /me payload).

    Only ``demo@publishpdf.ai``. The account is created on first use, with its own
    workspace, and is never a platform admin. The session is marked past MFA because
    this identity is public: there is no secret to protect, and a 2FA screen would
    stop everyone who clicked the button.

    Everything happens in ONE database session and as few round trips as possible
    (each is ~75 ms from the API and ~240 ms from a laptop in India): the account, its
    recent sign-ins and its memberships in one query; the new session, its audit entry
    and the workspace list in the same transaction.
    """
    recent_q = (select(func.count()).select_from(AuthSession)
                .where(AuthSession.user_id == User.id, AuthSession.created_at > _now() - LOGIN_RATE_WINDOW)
                .scalar_subquery())
    members_q = (select(func.count()).select_from(Membership).where(Membership.user_id == User.id)
                 .scalar_subquery())
    if not get_settings().demo_enabled:
        raise AuthError("The demo account is unavailable right now.")
    with db.session(system_context()) as s:
        row = s.execute(select(User, recent_q, members_q).where(User.email == DEMO_EMAIL)).first()
        if row is None:
            user, recent, members = User(email=DEMO_EMAIL, name="Demo"), 0, 0
            s.add(user)
            s.flush()
        else:
            user, recent, members = row
        if user.disabled_at is not None:
            raise AuthError("The demo account is unavailable right now.")
        if user.is_platform_admin:
            raise AuthError("The demo account can't be used this way. Sign in with your email instead.")
        if recent >= DEMO_RATE_LIMIT:
            raise AuthError("The demo is busy. Wait a few minutes and try again.")
        if members == 0:
            tenant = s.scalars(select(Tenant).where(Tenant.slug == "demo")).first()
            if tenant is None:
                tenant = Tenant(slug="demo", name="PublishPDF Demo")
                s.add(tenant)
                s.flush()
            s.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.client_reviewer.value))
        else:
            # (made an admin before the demo was only for looking around: app.api.deps.DEMO_MAY)
            s.execute(text("UPDATE memberships SET role = 'client_reviewer' WHERE user_id = :u AND role <> 'client_reviewer'"),
                      {"u": user.id})
        token = _create_session(s, user.id, ip, user_agent, mfa_verified=True)
        audit.record(s, system_context(), "auth.login", target_type="user", target_id=user.id,
                     actor_user_id=user.id, ip=ip, after={"method": "demo"})
        rows = s.execute(select(Tenant, Membership.role).join(Membership, Membership.tenant_id == Tenant.id)
                         .where(Membership.user_id == user.id).order_by(Tenant.name)).all()
        is_admin = any(role == Role.client_admin.value for _, role in rows)
        me = me_json(user, mfa_required=user.totp_enabled_at is not None
                     or (get_settings().mfa_required_for_admins and is_admin),
                     mfa_enrolled=user.totp_enabled_at is not None, mfa_verified=True, tenants=rows)
    return token, me


# --------------------------------------------------------------------------- email codes


CODE_RATE_LIMIT = 5            # codes per email per window, for one address on the internet
CODE_RATE_LIMIT_ALL = 10       # ...and for all of them together
CODE_MAX_ATTEMPTS = 5          # wrong guesses before a code is burned
STRANGER_ATTEMPTS = 10         # wrong guesses per email per window from addresses that asked for no code


def _code_hash(email: str, code: str) -> str:
    return hashlib.sha256(f"{get_settings().app_secret_key}:{email}:{code}".encode()).hexdigest()


def _check_code_rate(s: Session, email: str, ip: str | None) -> None:
    """Each address may ask for a few codes, so a stranger asking for someone's codes doesn't use up
    theirs. All addresses together are limited too (an inbox isn't to be flooded, nor its codes
    guessed by many machines), except one this person has signed in from before.

    Nobody is kept out by it: a code counts until the person signs in, and each one counted was
    emailed with a link that works as long as it counts (_code_link). So at the limit, the
    newest email in the inbox signs them in, from anywhere."""
    from app.models import EmailCode

    limits.one_at_a_time(s, f"email-code:{email}")
    recent, own = s.execute(select(func.count(), func.count().filter(EmailCode.ip.is_not_distinct_from(ip))).where(
        EmailCode.email == email, EmailCode.used_at.is_(None), EmailCode.created_at > _now() - LOGIN_RATE_WINDOW)).one()
    known = recent >= CODE_RATE_LIMIT_ALL and ip is not None and s.scalar(
        select(AuthSession.id).join(User, User.id == AuthSession.user_id)
        .where(User.email == email, AuthSession.ip == ip, AuthSession.created_at < _now() - LOGIN_RATE_WINDOW).limit(1))
    if own >= CODE_RATE_LIMIT or (recent >= CODE_RATE_LIMIT_ALL and not known):
        raise AuthError("We've already sent several codes to this address. Open the newest email and use its sign-in button, "
                        "or wait a few minutes and try again.")


def _new_email_code(s: Session, email: str, ip: str | None) -> tuple[str, uuid.UUID]:
    """Store a fresh 6-digit code for `email`; the code, to be emailed, and its id."""
    from app.models import EmailCode

    code = f"{secrets.randbelow(10 ** 6):06d}"
    row = EmailCode(email=email, code_hash=_code_hash(email, code), ip=ip,
                    expires_at=_now() + timedelta(minutes=get_settings().email_code_ttl_minutes))
    s.add(row)
    s.flush()
    return code, row.id


CODE_LINK = "code."            # how the token of a code's link starts


def _code_link(code_id: uuid.UUID, email: str) -> str:
    """The token of the sign-in link emailed with a code. It can't be guessed, so wrong guesses at
    the code don't touch it."""
    mac = hmac.new(get_settings().app_secret_key.encode(), f"code-link:{code_id}:{email}".encode(), hashlib.sha256)
    return f"{CODE_LINK}{code_id.hex}.{mac.hexdigest()}"


def _settle_codes(s: Session, email: str) -> None:
    """Signed in: the codes and links emailed before are used up, and count for nothing."""
    s.execute(text("UPDATE email_codes SET used_at = now() WHERE email = :e AND used_at IS NULL"), {"e": email})


def _email_of_code_link(s: Session, token: str) -> str | None:
    """Whom a code's link signs in, or None when it is made up, used or too old."""
    from app.models import EmailCode

    try:
        row = s.get(EmailCode, uuid.UUID(hex=token.removeprefix(CODE_LINK).split(".")[0]), populate_existing=True)
    except ValueError:
        return None
    if row is None or row.used_at is not None or row.created_at <= _now() - LOGIN_RATE_WINDOW \
            or not hmac.compare_digest(token.encode(), _code_link(row.id, row.email).encode()):
        return None
    return row.email


def _use_email_code(s: Session, email: str, code: str, ip: str | None) -> None:
    """Check the newest unused code emailed to `email` and use it up; AuthError if it's wrong. One
    check at a time per email: codes tried together are counted one by one, and a code works once.

    The newest code asked for from `ip`, when there is one: a stranger asking for a code for this
    email doesn't cancel the one the person has, and their wrong guesses don't burn it."""
    from app.models import EmailCode

    limits.one_at_a_time(s, f"email-code:{email}")
    code = "".join(ch for ch in code if ch.isdigit())
    live = s.scalars(select(EmailCode).where(EmailCode.email == email, EmailCode.used_at.is_(None),
                                             EmailCode.expires_at > func.now())
                     .order_by(EmailCode.created_at.desc())).all()
    if not live:
        raise AuthError("That code has expired. Request a new one.")
    row = next((r for r in live if r.ip == ip), None)
    if row is None:
        row, guesses = live[0], f"code-guess:{email}"
        if limits.count(s, guesses, LOGIN_RATE_WINDOW) >= STRANGER_ATTEMPTS:
            raise AuthError("Too many wrong codes. Use the sign-in button in the email instead.")
        if not secrets.compare_digest(row.code_hash, _code_hash(email, code)):
            limits.allow(s, guesses, STRANGER_ATTEMPTS, LOGIN_RATE_WINDOW)
            s.commit()
            raise AuthError("That code isn't right.")
    if row.attempts >= CODE_MAX_ATTEMPTS:
        raise AuthError("Too many wrong codes. Request a new one.")
    if not secrets.compare_digest(row.code_hash, _code_hash(email, code)):
        row.attempts += 1
        s.commit()
        left = CODE_MAX_ATTEMPTS - row.attempts
        raise AuthError("That code isn't right." + (f" {left} tries left." if left > 0 else " Request a new one."))
    _settle_codes(s, email)             # (the older ones with it: none of them is needed now)


def request_email_code(email: str, ip: str | None = None, peer: str | None = None) -> str | None:
    """Send a 6-digit sign-in code to any address (existing account or not, so the
    response never reveals which). Returns the code only in local development with
    the console email backend."""
    settings = get_settings()
    email = normalize_email(email)
    from app.security import signup_guard

    with db.session(system_context()) as s:
        user = s.scalars(select(User).where(User.email == email)).first()
        if user is not None and user.disabled_at is not None:
            return None
        if user is None and settings.allow_self_signup:
            signup_guard.check_new_email(email)
    try:
        with db.session(system_context()) as s:
            signup_guard.check_code_rate_for_ip(s, ip, peer)
            _check_code_rate(s, email, ip)
            code, code_id = _new_email_code(s, email, ip)
    except signup_guard.SignupRefused:
        # Others on this network used up its codes. Someone with an account gets a link all the same
        # (it has its own limits); the answer is the same for everyone, so it doesn't tell who has one.
        request_magic_link(email, ip)
        raise
    link = f"{settings.dashboard_url}/auth/verify?token={quote(_code_link(code_id, email))}"
    emailer.send_mail(email, emails.sign_in_code(code, settings.email_code_ttl_minutes, link,
                                                 int(LOGIN_RATE_WINDOW.total_seconds() // 60)))
    if settings.env == "development" and settings.email_backend == "console":
        return code
    return None


@dataclass(frozen=True)
class CodeResult:
    session_token: str | None = None      # existing user: signed in
    signup_token: str | None = None       # new email: finish sign-up with a name and company


def verify_email_code(email: str, code: str, ip: str | None, user_agent: str | None) -> CodeResult:
    email = normalize_email(email)
    with db.session(system_context()) as s:
        _use_email_code(s, email, code, ip)
        return _owns_email(s, email, ip, user_agent, "email_code")


def use_code_link(token: str, ip: str | None, user_agent: str | None, *, current: AuthState | None = None,
                  asked: str | None = None, confirmed: bool = False) -> CodeResult:
    """The sign-in link emailed with a code: as the code itself (it works once), and as careful as
    consume_magic_link about whose account it opens."""
    with db.session(system_context()) as s:
        email = _email_of_code_link(s, token)
        if email is not None:
            limits.one_at_a_time(s, f"email-code:{email}")
            email = _email_of_code_link(s, token)           # (opened twice at once: the second one waited)
        if email is None:
            raise AuthError("This sign-in link is invalid or has expired. Request a new one.")
        if not confirmed and not _asked_by(email, asked, current):
            raise OtherAccount(email, current.user.email if current else None)
        _settle_codes(s, email)
        return _owns_email(s, email, ip, user_agent, "email_code_link")


def _owns_email(s: Session, email: str, ip: str | None, user_agent: str | None, method: str) -> CodeResult:
    """They showed the address is theirs: signed in, or for a new one a token to finish sign-up."""
    from app.models import SignupToken

    user = s.scalars(select(User).where(User.email == email)).first()
    if user is not None:
        if user.disabled_at is not None:
            raise AuthError("This account is disabled.")
        token = _create_session(s, user.id, ip, user_agent)
        audit.record(s, system_context(), "auth.login", target_type="user", target_id=user.id,
                     actor_user_id=user.id, ip=ip, after={"method": method})
        return CodeResult(session_token=token)
    if not get_settings().allow_self_signup:
        raise AuthError("There's no account for this email. Ask your administrator for an invitation.")
    signup = new_token()
    s.add(SignupToken(email=email, token_hash=hash_token(signup), expires_at=_now() + timedelta(minutes=30)))
    return CodeResult(signup_token=signup)


def complete_signup(signup_token: str, name: str, company: str, ip: str | None, user_agent: str | None,
                    human_token: str | None = None, peer: str | None = None) -> str:
    """Create the user and their own workspace (they become its admin); returns a session token.
    signup_guard.SignupRefused when the sign-up guards refuse it."""
    from app.models import SignupToken
    from app.security import signup_guard

    name, company = name.strip()[:120], company.strip()[:200]
    if not name or not company:
        raise AuthError("Enter your name and your company's name.")
    signup_guard.check_human(human_token, ip)
    with db.session(system_context()) as s:
        signup_guard.check_signup_rate_for_ip(s, ip, peer)
        st = s.execute(text("""UPDATE signup_tokens SET used_at = now()
                               WHERE token_hash = :h AND used_at IS NULL AND expires_at > now()
                               RETURNING email"""), {"h": hash_token(signup_token)}).scalar()
        if st is None:
            raise AuthError("This sign-up has expired. Start again with your email.")
        if s.scalars(select(User).where(User.email == st)).first():
            raise AuthError("An account already exists for this email. Sign in instead.")
        user = User(email=st, name=name)
        s.add(user)
        s.flush()
        _create_workspace(s, user, company, "auth.signup", ip)
        _ = SignupToken
        return _create_session(s, user.id, ip, user_agent)


def _create_workspace(s: Session, user: User, company: str, action: str, ip: str | None) -> Tenant:
    """A new workspace on the Free plan (and its monthly AI credit allowance), with `user` as its admin."""
    from app import plans, slugs

    slug = slugs.workspace_slug(company, lambda x: s.scalars(select(Tenant).where(Tenant.slug == x)).first() is not None)
    tenant = Tenant(slug=slug, name=company, plan=plans.DEFAULT_PLAN,
                    ai_monthly_credit_limit=plans.allowance_for(plans.DEFAULT_PLAN))
    s.add(tenant)
    s.flush()
    if _had_a_trial(s, user.id):
        s.execute(text("UPDATE tenants SET trial_started_at = now() - make_interval(days => :d) WHERE id = :t"),
                  {"d": get_settings().trial_days, "t": tenant.id})
    s.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.client_admin.value))
    audit.record(s, system_context(), action, tenant_id=tenant.id, actor_user_id=user.id,
                 target_type="user", target_id=user.id, after={"email": user.email, "company": company, "slug": slug}, ip=ip)
    return tenant


def _had_a_trial(s: Session, user_id: uuid.UUID) -> bool:
    """The free trial is for a person, once: whoever made a workspace before, or was made an admin of
    one, has had it. Another workspace starts with its trial over. (From the audit log, which nobody
    can change: leaving or losing the first workspace doesn't bring the trial back.)"""
    return s.scalar(text("""SELECT EXISTS (
        SELECT 1 FROM audit_log WHERE actor_user_id = :u AND action IN ('auth.signup', 'auth.workspace_created')
        UNION ALL
        SELECT 1 FROM audit_log WHERE actor_user_id = :u AND action = 'team.invite_accepted' AND after ->> 'role' = 'client_admin'
        UNION ALL
        SELECT 1 FROM audit_log WHERE target_id = CAST(:u AS text) AND action = 'team.role_changed' AND after ->> 'role' = 'client_admin')"""),
                    {"u": user_id})


def create_own_workspace(state: AuthState, company: str, name: str | None, ip: str | None, peer: str | None = None) -> None:
    """A signed-in person who belongs to no workspace (removed from their team, or their
    workspace was deleted) makes their own, as a new sign-up would. Without this they are
    signed in with nowhere to go."""
    from app.security import signup_guard

    company = company.strip()[:200]
    if not company:
        raise AuthError("Enter your company's name.")
    if not get_settings().allow_self_signup:
        raise AuthError("Ask your administrator for an invitation to a workspace.")
    with db.session(system_context()) as s:
        user = s.get(User, state.user.id)
        if user is None:
            raise AuthError("Please sign in again.")
        limits.one_at_a_time(s, f"workspace:{user.id}")          # (asked twice at once: one workspace)
        signup_guard.check_signup_rate_for_ip(s, ip, peer)
        if s.scalars(select(Membership).where(Membership.user_id == user.id)).first() is not None:
            raise AuthError("You already belong to a workspace.")
        if name and name.strip() and not user.name:
            user.name = name.strip()[:120]
        _create_workspace(s, user, company, "auth.workspace_created", ip)


# --------------------------------------------------------------------------- sessions


@dataclass(frozen=True)
class AuthState:
    user: User
    session_id: uuid.UUID
    mfa_required: bool
    mfa_enrolled: bool
    mfa_verified: bool

    @property
    def fully_authenticated(self) -> bool:
        return self.mfa_verified or not self.mfa_required

    def base_context(self) -> Context:
        return user_context(self.user.id, platform_admin=self.user.is_platform_admin)


def _state(sess: AuthSession, user: User, is_any_admin: bool) -> AuthState | None:
    if sess.revoked_at is not None or sess.expires_at <= _now() or user.disabled_at is not None:
        return None
    return AuthState(
        user=user,
        session_id=sess.id,
        mfa_required=user.totp_enabled_at is not None
        or (get_settings().mfa_required_for_admins and (user.is_platform_admin or bool(is_any_admin))),
        mfa_enrolled=user.totp_enabled_at is not None,
        mfa_verified=sess.mfa_verified_at is not None,
    )


def _is_admin_q():
    m = aliased(Membership)              # its own alias: the workspace query also joins memberships
    return (select(m.id).where(m.user_id == User.id, m.role == Role.client_admin.value)
            .correlate(User).exists().label("is_any_admin"))


def resolve_session(token: str | None) -> AuthState | None:
    if not token:
        return None
    # One query (runs on every request): session + user + "admin anywhere" together.
    with db.session(system_context()) as s:
        row = s.execute(select(AuthSession, User, _is_admin_q())
                        .join(User, User.id == AuthSession.user_id)
                        .where(AuthSession.token_hash == hash_token(token))).first()
        if row is None:
            return None
        state = _state(*row)
        if state is not None:
            s.expunge(state.user)
        return state


def resolve_session_in_tenant(token: str | None, tenant_id: uuid.UUID) -> tuple[AuthState | None, Any, Any]:
    """(state, tenant, membership) for a request to one workspace — the session check and
    the membership check in ONE query (every workspace request makes both; separately
    they cost three more round trips)."""
    if not token:
        return None, None, None
    with db.session(system_context()) as s:
        row = s.execute(
            select(AuthSession, User, _is_admin_q(), Tenant, Membership)
            .join(User, User.id == AuthSession.user_id)
            .outerjoin(Tenant, Tenant.id == tenant_id)
            .outerjoin(Membership, and_(Membership.tenant_id == tenant_id, Membership.user_id == User.id))
            .where(AuthSession.token_hash == hash_token(token))).first()
        if row is None:
            return None, None, None
        sess, user, is_admin, tenant, membership = row
        state = _state(sess, user, is_admin)
        for obj in (user, tenant, membership):
            if obj is not None:
                s.expunge(obj)
        return state, tenant, membership


def logout(state: AuthState) -> None:
    with db.session(state.base_context()) as s:
        s.execute(text("UPDATE sessions SET revoked_at = now() WHERE id = :id"), {"id": state.session_id})


# --------------------------------------------------------------------------- MFA (TOTP)
#
# The authenticator secret and the hashes of the account's recovery codes are kept together,
# encrypted, in users.totp_secret_enc as JSON {"secret": ..., "recovery": [hash, ...]} (so
# recovery codes need no schema change). Accounts set up before recovery codes existed hold the
# bare secret, which reads as "no recovery codes left".

RECOVERY_CODE_COUNT = 10
# Letters only: a recovery code never looks like a 6-digit app code, so the two are told apart
# by shape (a client can't choose which check runs).
_RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz"


@dataclass
class _Totp:
    secret: str
    recovery: list[str]
    last: int = 0               # the 30-second step of the last app code used: it, and older ones, are spent


def _load_totp(user: User) -> _Totp:
    try:
        raw = _fernet().decrypt((user.totp_secret_enc or "").encode()).decode()
    except InvalidToken as e:
        raise AuthError("Two-factor setup is corrupted; contact support.") from e
    if raw.startswith("{"):
        d = json.loads(raw)
        return _Totp(secret=d["secret"], recovery=list(d.get("recovery") or []), last=int(d.get("last") or 0))
    return _Totp(secret=raw, recovery=[])


def _store_totp(user: User, t: _Totp) -> None:
    blob = json.dumps({"secret": t.secret, "recovery": t.recovery, "last": t.last})
    user.totp_secret_enc = _fernet().encrypt(blob.encode()).decode()


def _recovery_hash(user_id: uuid.UUID, code: str) -> str:
    return hashlib.sha256(f"{get_settings().app_secret_key}:recovery:{user_id}:{code}".encode()).hexdigest()


def _normalize_recovery(code: str) -> str:
    return "".join(ch for ch in code.lower() if ch.isalnum())


def _looks_like_recovery_code(code: str) -> bool:
    return any(ch.isalpha() for ch in code)


def _new_recovery_codes(user_id: uuid.UUID) -> tuple[list[str], list[str]]:
    """(codes to show once, hashes to keep)."""
    codes = []
    for _ in range(RECOVERY_CODE_COUNT):
        raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(10))
        codes.append(f"{raw[:5]}-{raw[5:]}")
    return codes, [_recovery_hash(user_id, _normalize_recovery(c)) for c in codes]


def recovery_codes_left(user: User) -> int | None:
    """How many unused recovery codes the account has; None when two-factor is off."""
    if user.totp_enabled_at is None or not user.totp_secret_enc:
        return None
    try:
        return len(_load_totp(user).recovery)
    except AuthError:
        return None


def begin_totp_enrollment(state: AuthState) -> str:
    """Create (or replace an unconfirmed) TOTP secret; returns the otpauth:// URI."""
    if state.mfa_enrolled:
        raise AuthError("Two-factor authentication is already set up for this account.")
    if state.user.email == DEMO_EMAIL:
        raise AuthError("The demo account can't be changed.")
    secret = pyotp.random_base32()
    with db.session(state.base_context()) as s:
        user = s.get(User, state.user.id)
        assert user is not None
        _store_totp(user, _Totp(secret=secret, recovery=[]))
    return pyotp.TOTP(secret).provisioning_uri(name=state.user.email,
                                              issuer_name=get_settings().totp_issuer)


def confirm_totp_enrollment(state: AuthState, code: str) -> list[str]:
    """Turn two-factor on. Returns the recovery codes, shown to the person exactly once."""
    if state.mfa_enrolled:
        raise AuthError("Two-factor authentication is already set up for this account.")
    with db.session(state.base_context()) as s:
        user = s.get(User, state.user.id)
        assert user is not None
        if not user.totp_secret_enc:
            raise AuthError("Start two-factor setup first.")
        if _looks_like_recovery_code(code):
            raise AuthError("Enter the 6-digit code from your authenticator app.")
        _check_code(s, state, user, code)
        codes, hashes = _new_recovery_codes(user.id)
        t = _load_totp(user)
        _store_totp(user, replace(t, recovery=hashes))
        user.totp_enabled_at = _now()
        s.execute(text("UPDATE sessions SET mfa_verified_at = now() WHERE id = :id"),
                  {"id": state.session_id})
        audit.record(s, state.base_context(), "auth.mfa_enrolled", target_type="user", target_id=user.id)
    return codes


@dataclass(frozen=True)
class VerifyResult:
    used_recovery_code: bool = False
    recovery_codes_left: int | None = None


def verify_totp(state: AuthState, code: str, ip: str | None = None) -> VerifyResult:
    """Pass the sign-in's second step with an app code or one of the account's recovery codes."""
    if not state.mfa_enrolled:
        raise AuthError("Set up two-factor authentication first.")
    with db.session(state.base_context()) as s:
        user = s.get(User, state.user.id)
        assert user is not None
        used = _check_code(s, state, user, code)
        s.execute(text("UPDATE sessions SET mfa_verified_at = now() WHERE id = :id"),
                  {"id": state.session_id})
        if used != "recovery":
            return VerifyResult()
        left = len(_load_totp(user).recovery)
        audit.record(s, state.base_context(), "auth.mfa_recovery_code_used", target_type="user",
                     target_id=user.id, after={"recovery_codes_left": left}, ip=ip)
    emailer.send_mail(state.user.email, emails.recovery_code_used(left))
    return VerifyResult(used_recovery_code=True, recovery_codes_left=left)


def _check_code(s: Session, state: AuthState, user: User, code: str) -> str:
    """Check an app code, or a recovery code (used up on success). Returns "app" or "recovery".
    Wrong codes count against the session, which is revoked after too many. One check at a time
    per person: a code works once, and codes tried together are counted one by one."""
    limits.one_at_a_time(s, f"totp:{user.id}")
    s.refresh(user)
    if s.scalar(text("SELECT revoked_at IS NOT NULL FROM sessions WHERE id = :id"), {"id": state.session_id}):
        raise AuthError("Too many incorrect codes. Sign in again.")
    if not user.totp_secret_enc:
        raise AuthError("Two-factor sign-in isn't on for this account.")
    t = _load_totp(user)
    if _looks_like_recovery_code(code):
        h = _recovery_hash(user.id, _normalize_recovery(code))
        ok = h in t.recovery
        if ok:
            _store_totp(user, replace(t, recovery=[x for x in t.recovery if x != h]))
        method = "recovery"
    else:
        given, totp, now = code.strip().replace(" ", ""), pyotp.TOTP(t.secret), int(_now().timestamp()) // 30
        step = next((n for n in (now - 1, now, now + 1) if n > t.last
                     and hmac.compare_digest(totp.at(n * 30).encode(), given.encode())), None)
        ok = step is not None
        if not ok and any(hmac.compare_digest(totp.at(n * 30).encode(), given.encode()) for n in (now - 1, now, now + 1)):
            raise AuthError("That code was already used. Wait for your app to show the next one.")
        if ok:
            _store_totp(user, replace(t, last=step))
        method = "app"
    if ok:
        s.execute(text("UPDATE sessions SET mfa_failed_attempts = 0 WHERE id = :id"),
                  {"id": state.session_id})
        return method
    attempts = s.execute(text("""UPDATE sessions SET mfa_failed_attempts = mfa_failed_attempts + 1
                                 WHERE id = :id RETURNING mfa_failed_attempts"""),
                         {"id": state.session_id}).scalar_one()
    if attempts >= get_settings().totp_max_attempts:
        s.execute(text("UPDATE sessions SET revoked_at = now() WHERE id = :id"), {"id": state.session_id})
        s.commit()
        raise AuthError("Too many incorrect codes. Sign in again.")
    s.commit()
    raise AuthError("That code is incorrect. Try again.")


# Turning two-factor off, or replacing the recovery codes, needs a session that is already past
# two-factor AND a fresh proof: a code from the app, a recovery code, or a code emailed to the
# account. The emailed code is what lets someone who has lost their phone, but is still signed
# in, turn it off.


def send_security_email_code(state: AuthState, ip: str | None = None) -> str | None:
    """Email a 6-digit code to confirm a two-factor change. Returns the code only in local
    development with the console email backend."""
    settings = get_settings()
    email = normalize_email(state.user.email)
    with db.session(system_context()) as s:
        # (counted for the signed-in person alone: codes strangers ask for at the sign-in page don't)
        if not limits.allow(s, f"security-code:{state.user.id}", CODE_RATE_LIMIT, LOGIN_RATE_WINDOW):
            raise AuthError("Too many codes requested. Wait a few minutes and try again.")
        code, _ = _new_email_code(s, email, ip)
    emailer.send_mail(email, emails.security_code(code, settings.email_code_ttl_minutes))
    if settings.env == "development" and settings.email_backend == "console":
        return code
    return None


def _confirm_change(s: Session, state: AuthState, user: User, code: str, via: str, ip: str | None) -> None:
    if via == "email":
        # email_codes is only readable by the system (codes are for addresses, not users); the
        # code is used up even if the change itself then fails, as a sign-in code would be.
        with db.session(system_context()) as es:
            _use_email_code(es, normalize_email(user.email), code, ip)
    else:
        _check_code(s, state, user, code)


def _end_sessions(user_id: uuid.UUID, keep: uuid.UUID | None = None) -> None:
    """Sign the person out everywhere (but `keep`). When two-factor goes, a session still waiting
    for its second step would otherwise be let in without one."""
    with db.session(system_context()) as s:
        s.execute(text("UPDATE sessions SET revoked_at = now() WHERE user_id = :u AND revoked_at IS NULL "
                       "AND id IS DISTINCT FROM CAST(:k AS uuid)"), {"u": user_id, "k": keep})


def disable_totp(state: AuthState, code: str, via: str, ip: str | None = None) -> None:
    """Turn two-factor off for the signed-in person. If their role requires it
    (MFA_REQUIRED_FOR_ADMINS), they are asked to set it up again at their next sign-in."""
    if not state.fully_authenticated:
        raise AuthError("Finish signing in first.")
    if not state.mfa_enrolled:
        raise AuthError("Two-factor sign-in isn't on for this account.")
    with db.session(state.base_context()) as s:
        user = s.get(User, state.user.id)
        assert user is not None
        _confirm_change(s, state, user, code, via, ip)
        user.totp_secret_enc = None
        user.totp_enabled_at = None
        _end_sessions(user.id, keep=state.session_id)
        audit.record(s, state.base_context(), "auth.mfa_disabled", target_type="user", target_id=user.id,
                     after={"confirmed_with": via}, ip=ip)
    emailer.send_mail(state.user.email, emails.mfa_turned_off())


def regenerate_recovery_codes(state: AuthState, code: str, via: str, ip: str | None = None) -> list[str]:
    """Replace the account's recovery codes (the old ones stop working). Shown once."""
    if not state.fully_authenticated:
        raise AuthError("Finish signing in first.")
    if not state.mfa_enrolled:
        raise AuthError("Turn on two-factor sign-in first.")
    with db.session(state.base_context()) as s:
        user = s.get(User, state.user.id)
        assert user is not None
        _confirm_change(s, state, user, code, via, ip)
        t = _load_totp(user)
        codes, hashes = _new_recovery_codes(user.id)
        _store_totp(user, replace(t, recovery=hashes))
        audit.record(s, state.base_context(), "auth.mfa_recovery_codes_replaced", target_type="user",
                     target_id=user.id, after={"confirmed_with": via}, ip=ip)
    return codes


def admin_reset_totp(admin: AuthState, user_id: uuid.UUID, ip: str | None = None) -> str:
    """A platform admin turns two-factor off for someone who can't sign in (lost phone and no
    recovery codes). Returns the person's email."""
    if not admin.user.is_platform_admin:
        raise AuthError("Platform admins only.")
    with db.session(admin.base_context()) as s:
        user = s.get(User, user_id)
        if user is None:
            raise AuthError("No such user.")
        if user.totp_enabled_at is None and not user.totp_secret_enc:
            raise AuthError("Two-factor sign-in isn't on for this person.")
        email = user.email
        user.totp_secret_enc = None
        user.totp_enabled_at = None
        _end_sessions(user.id)
        audit.record(s, admin.base_context(), "auth.mfa_reset_by_admin", target_type="user",
                     target_id=user.id, after={"email": email}, ip=ip)
    emailer.send_mail(email, emails.mfa_reset_by_admin())
    return email



# --------------------------------------------------------------------------- invites


def create_invite(s: Session, ctx: Context, email: str, role: Role) -> Invite:
    """Invite someone into ctx's tenant. Caller must have checked team.manage."""
    settings = get_settings()
    tenant_id = ctx.require_tenant()
    email = normalize_email(email)
    token = new_token()
    invite = Invite(tenant_id=tenant_id, email=email, role=role.value, token_hash=hash_token(token),
                    invited_by=ctx.user_id,
                    expires_at=_now() + timedelta(days=settings.invite_ttl_days))
    s.add(invite)
    s.flush()
    tenant = s.get(Tenant, tenant_id)
    audit.record(s, ctx, "team.invite_sent", target_type="invite", target_id=invite.id,
                 after={"email": email, "role": role.value})
    link = f"{settings.dashboard_url}/invite?token={quote(token)}"
    emailer.send_mail(email, emails.invite(tenant.name if tenant else None, role.value, link,
                                           settings.invite_ttl_days), soon=False)
    return invite


@dataclass(frozen=True)
class InvitePreview:
    tenant_name: str
    email: str
    role: str


def preview_invite(token: str) -> InvitePreview:
    with db.session(system_context()) as s:
        inv = _valid_invite(s, token)
        tenant = s.get(Tenant, inv.tenant_id)
        assert tenant is not None
        return InvitePreview(tenant.name, inv.email, inv.role)


_RANK = {Role.client_reviewer.value: 0, Role.client_editor.value: 1, Role.client_admin.value: 2}


def lock_members(s: Session, tenant_id: uuid.UUID) -> None:
    """One change to a workspace's members at a time, so two admins can't each remove the other."""
    limits.one_at_a_time(s, f"members:{tenant_id}")


def accept_invite(token: str, ip: str | None, user_agent: str | None, *, current: AuthState | None = None,
                  confirmed: bool = False) -> str:
    """Accept an invite: create the user if needed, add the membership, start a session.
    The invite link reached the invitee's inbox, so it proves email ownership. An invitation never
    lowers the role someone already has (Team does that, and keeps an admin): the only admin could
    otherwise invite themselves as a reviewer. OtherAccount when someone else is signed in here,
    until they `confirmed` the change of account."""
    with db.session(system_context()) as s:
        inv = _valid_invite(s, token)
        if current is not None and current.user.email != inv.email and not confirmed:
            raise OtherAccount(inv.email, current.user.email)
        lock_members(s, inv.tenant_id)
        claimed = s.execute(text("""UPDATE invites SET accepted_at = now()
                                    WHERE id = :id AND accepted_at IS NULL RETURNING id"""),
                            {"id": inv.id}).scalar()
        if claimed is None:
            raise AuthError("This invitation has already been used.")
        user = s.scalars(select(User).where(User.email == inv.email)).first()
        if user is None:
            user = User(email=inv.email)
            s.add(user)
            s.flush()
        elif user.disabled_at is not None:
            raise AuthError("This account is disabled.")
        existing = s.scalars(select(Membership).where(Membership.tenant_id == inv.tenant_id,
                                                      Membership.user_id == user.id)).first()
        if existing is None:
            s.add(Membership(tenant_id=inv.tenant_id, user_id=user.id, role=inv.role))
        elif _RANK[inv.role] > _RANK[existing.role]:
            existing.role = inv.role
        audit.record(s, system_context(), "team.invite_accepted", tenant_id=inv.tenant_id,
                     actor_user_id=user.id, target_type="user", target_id=user.id,
                     after={"role": existing.role if existing is not None else inv.role}, ip=ip)
        return _create_session(s, user.id, ip, user_agent)


def _valid_invite(s: Session, token: str) -> Invite:
    inv = s.scalars(select(Invite).where(Invite.token_hash == hash_token(token))).first()
    if inv is None or inv.revoked_at is not None or inv.expires_at <= _now():
        raise AuthError("This invitation is invalid or has expired. Ask your admin for a new one.")
    if inv.accepted_at is not None:
        raise AuthError("This invitation has already been used.")
    tenant = s.get(Tenant, inv.tenant_id)
    if tenant is None or tenant.status != "active":
        raise AuthError("This workspace is not active.")
    return inv
