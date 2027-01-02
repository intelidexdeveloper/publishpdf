"""Guards on self sign-up, so paid traffic (ads) can't be turned into free trials by the dozen or
into a flood of emails:

- a throwaway (disposable) email address can't start a new account;
- one internet address can open only a few new accounts a day (SIGNUPS_PER_IP_PER_DAY);
- one internet address can ask for only so many sign-in codes an hour (CODES_PER_IP_PER_HOUR),
  so a script can't spend the email quota by sending codes to many addresses;
- when TURNSTILE_SECRET_KEY is set, finishing a sign-up needs Cloudflare Turnstile's "you're a
  person" token (invisible for most people).

Existing accounts signing in are never refused by the first two.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.security import limits

log = logging.getLogger(__name__)

# Well-known throwaway inbox providers. Short on purpose: it catches the services a script or a
# trial-farmer reaches for first. Add more with EXTRA_BLOCKED_EMAIL_DOMAINS (comma-separated).
DISPOSABLE_DOMAINS = frozenset("""
10minutemail.com 10minutemail.net 20minutemail.com 33mail.com anonaddy.me burnermail.io
discard.email dispostable.com emailondeck.com fakeinbox.com fakemail.net getairmail.com
getnada.com guerrillamail.biz guerrillamail.com guerrillamail.de guerrillamail.info
guerrillamail.net guerrillamail.org guerrillamailblock.com grr.la harakirimail.com
inboxkitten.com jetable.org mail.tm mail-temp.com maildrop.cc mailinator.com mailinator.net
mailnesia.com mailpoof.com mintemail.com moakt.com mohmal.com mytemp.email nada.email
sharklasers.com spam4.me spamgourmet.com temp-mail.io temp-mail.org tempail.com tempinbox.com
tempmail.com tempmail.dev tempmail.net tempmailo.com tempr.email throwawaymail.com tmail.ws
tmpmail.net tmpmail.org trashmail.com trashmail.de trashmail.net yopmail.com yopmail.fr
yopmail.net emailfake.com fakemailgenerator.com luxusmail.org dropmail.me 1secmail.com
1secmail.net 1secmail.org minuteinbox.com tempmailaddress.com mailcatch.com
""".split())


TOO_MANY_CODES = ("Too many codes requested from your network. If you already have an account, we've emailed you a "
                  "sign-in link instead. If not, wait an hour and try again.")
TOO_MANY_SIGNUPS = ("Too many new accounts from your network today. Try again tomorrow, "
                    "or ask a colleague to invite you to their workspace.")


class SignupRefused(Exception):
    """A plain-language reason a new account can't be opened (shown to the person)."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def blocked_domains() -> frozenset[str]:
    extra = get_settings().extra_blocked_email_domains or ""
    return DISPOSABLE_DOMAINS | {d.strip().lower().lstrip("@") for d in extra.split(",") if d.strip()}


def is_disposable(email: str) -> bool:
    domain = email.rsplit("@", 1)[-1].strip().lower()
    blocked = blocked_domains()
    # a subdomain of a blocked provider (x.mailinator.com) is blocked too
    return any(domain == d or domain.endswith("." + d) for d in blocked)


def check_new_email(email: str) -> None:
    """Refuse a throwaway address for a new account."""
    if get_settings().block_disposable_email and is_disposable(email):
        raise SignupRefused("Please use your work or personal email. Temporary email addresses can't open an account.")


def check_code_rate_for_ip(s: Session, ip: str | None, peer: str | None = None) -> None:
    """Refuse a sign-in code when this internet address has asked for too many this hour."""
    from app.models import EmailCode

    limit = get_settings().codes_per_ip_per_hour
    if not ip or limit <= 0:
        return
    limits.one_at_a_time(s, f"codes:{ip}")
    recent = s.scalar(select(func.count()).select_from(EmailCode).where(
        EmailCode.ip == ip, EmailCode.created_at > _now() - timedelta(hours=1)))
    if recent >= limit:
        log.warning("Sign-in codes refused for an address that asked for %s this hour", recent)
        raise SignupRefused(TOO_MANY_CODES)
    most = get_settings().codes_per_peer_per_hour
    if peer and most and not limits.allow(s, f"codes-peer:{peer}", most, timedelta(hours=1)):
        log.warning("Sign-in codes refused: %s requests from one machine this hour", most)
        raise SignupRefused(TOO_MANY_CODES)


def check_signup_rate_for_ip(s: Session, ip: str | None, peer: str | None = None) -> None:
    """Refuse a new account when this internet address has opened too many today."""
    from app.models import AuditEntry

    limit = get_settings().signups_per_ip_per_day
    if not ip or limit <= 0:
        return
    limits.one_at_a_time(s, f"signups:{ip}")
    recent = s.scalar(select(func.count()).select_from(AuditEntry).where(
        AuditEntry.action.in_(("auth.signup", "auth.workspace_created")), AuditEntry.ip == ip, AuditEntry.at > _now() - timedelta(days=1)))
    if recent >= limit:
        log.warning("A new account refused for an address that opened %s today", recent)
        raise SignupRefused(TOO_MANY_SIGNUPS)
    most = get_settings().signups_per_peer_per_day
    if peer and most and not limits.allow(s, f"signups-peer:{peer}", most, timedelta(days=1)):
        log.warning("A new account refused: %s opened from one machine today", most)
        raise SignupRefused(TOO_MANY_SIGNUPS)


TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


def check_human(token: str | None, ip: str | None) -> None:
    """When Turnstile is on (TURNSTILE_SECRET_KEY), the sign-up must carry a valid token."""
    secret = get_settings().turnstile_secret_key
    if not secret:
        return
    if not token:
        raise SignupRefused("Please complete the check that you're a person, then try again.")
    import httpx

    try:
        r = httpx.post(TURNSTILE_VERIFY_URL, data={"secret": secret, "response": token, **({"remoteip": ip} if ip else {})},
                       timeout=10)
        ok = bool(r.json().get("success"))
    except Exception:  # noqa: BLE001
        # Cloudflare unreachable: don't lock real people out; the other limits still apply.
        log.warning("Turnstile couldn't be reached; the sign-up goes ahead without it")
        return
    if not ok:
        raise SignupRefused("The check that you're a person didn't pass. Reload the page and try again.")
