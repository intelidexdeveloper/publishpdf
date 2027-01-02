"""Signing in, teams and trials against someone trying to get around the rules: codes tried at the
same moment or used twice, made-up addresses, links to another account, the public demo."""

from __future__ import annotations

import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app import db, emailer
from app.config import get_settings
from app.main import app
from app.models import AuditEntry, AuthSession, Membership, Tenant, User
from app.security import auth, limits
from app.security.auth import AuthError
from app.tenancy import Role, system_context
from tests.conftest import add_member, fresh_code, last_link, make_tenant, make_user, sign_in, totp_secret, uniq


def browser(ip: str | None = None) -> TestClient:
    c = TestClient(app)
    c.headers["x-ppdf-csrf"] = "1"
    if ip:
        c.headers["x-forwarded-for"] = f"{ip}, 76.76.21.9"        # as the dashboard's host and ours leave it
    return c


def last_code(email: str) -> str:
    for mail in reversed(emailer.OUTBOX):
        if mail.to == email and (m := re.match(r"\d{6}", mail.subject)):
            return m.group(0)
    raise AssertionError(f"no code emailed to {email}")


def wrong(code: str, n: int = 1) -> str:
    return f"{(int(code) + n) % 10 ** 6:06d}"


def at_once(fn, items):
    with ThreadPoolExecutor(len(items)) as pool:
        return list(pool.map(fn, items))


def outcome(fn):
    try:
        return fn() or "ok"
    except AuthError as e:
        return e


def ip() -> str:
    n = uuid.uuid4().int
    return f"11.{n % 250}.{n // 251 % 250}.{n // 70001 % 250 + 1}"


def admins(t: Tenant) -> int:
    with db.session(system_context()) as s:
        return s.scalar(select(func.count()).select_from(Membership).where(
            Membership.tenant_id == t.id, Membership.role == Role.client_admin.value))


# ------------------------------------------------------------------ 4: a workspace keeps an admin


def test_an_invitation_never_lowers_a_role(client):
    t, u = make_tenant(), make_user()
    add_member(t, u, Role.client_admin)
    sign_in(client, u)
    assert client.post(f"/api/tenants/{t.id}/invites", json={"email": u.email, "role": "client_reviewer"}).status_code in (201, 400, 409)
    if any(m.to == u.email and "/invite" in m.body for m in emailer.OUTBOX):
        client.post("/api/auth/invites/accept", json={"token": _invite_token(u.email)})
    assert admins(t) == 1


def _invite_token(email: str) -> str:
    body = next(m.body for m in reversed(emailer.OUTBOX) if m.to == email and "invite" in m.body)
    return re.search(r"token=([\w%-]+)", body).group(1)


def test_an_invitation_can_still_raise_a_role(client):
    t, a, u = make_tenant(), make_user(), make_user()
    add_member(t, a, Role.client_admin)
    add_member(t, u, Role.client_reviewer)
    sign_in(client, a)
    client.post(f"/api/tenants/{t.id}/invites", json={"email": u.email, "role": "client_admin"})
    assert browser().post("/api/auth/invites/accept", json={"token": _invite_token(u.email)}).status_code == 200
    assert admins(t) == 2


@pytest.mark.parametrize("how", ["demote", "remove"])
def test_two_admins_acting_on_each_other_at_once_leave_one(how):
    for _ in range(6):
        t, a, b = make_tenant(), make_user(), make_user()
        ca, cb = browser(), browser()
        for c, u in ((ca, a), (cb, b)):
            add_member(t, u, Role.client_admin)
            sign_in(c, u)

        def act(pair):
            c, other = pair
            path = f"/api/tenants/{t.id}/members/{other.id}"
            return (c.patch(path, json={"role": "client_reviewer"}) if how == "demote" else c.delete(path)).status_code

        codes = at_once(act, [(ca, b), (cb, a)])
        assert admins(t) == 1, codes


def test_a_disabled_admin_doesnt_count_as_the_other_one(client):
    t, a, b = make_tenant(), make_user(), make_user()
    add_member(t, a, Role.client_admin)
    add_member(t, b, Role.client_admin)
    sign_in(client, a)
    with db.session(system_context()) as s:
        s.get(User, b.id).disabled_at = func.now()
    assert client.patch(f"/api/tenants/{t.id}/members/{a.id}", json={"role": "client_reviewer"}).status_code == 409


# ------------------------------------------------------------------ 7/32: the demo


def test_the_demo_only_looks():
    """Every workspace route, called as the demo: nothing that changes, or shows who else came, is let through."""
    c = browser()
    me = c.post("/api/auth/demo").json()
    tenants = c.get("/api/auth/me").json()["tenants"]
    assert {t["role"] for t in tenants} == {"client_reviewer"}, me
    tid = tenants[0]["id"]
    with db.session(system_context()) as s:                 # a session from before, when it was an admin
        s.execute(text("UPDATE memberships SET role = 'client_admin' WHERE tenant_id = :t"), {"t": tid})
    assert c.get(f"/api/tenants/{tid}/reports").status_code == 200
    for hidden in ("audit", "members", "jobs"):
        code = c.get(f"/api/tenants/{tid}/{hidden}").status_code
        assert code == (200 if hidden == "jobs" else 403), hidden
    tried = 0
    for method, path in ((m.upper(), p) for p, item in app.openapi()["paths"].items() for m in item):
        if "{tenant_id}" not in path or method == "GET":
            continue
        url = re.sub(r"\{[^}]+\}", lambda m: tid if m.group() == "{tenant_id}" else str(uuid.uuid4()), path)
        r = c.request(method, url, json={})
        assert r.status_code in (403, 422), f"{method} {path}: {r.status_code}"
        tried += 1
    assert tried > 40
    assert c.post("/api/auth/mfa/enroll").status_code == 400
    c.post("/api/auth/demo")
    assert {t["role"] for t in c.get("/api/auth/me").json()["tenants"]} == {"client_reviewer"}


def test_the_demo_can_be_turned_off(monkeypatch):
    monkeypatch.setattr(get_settings(), "demo_enabled", False)
    assert browser().post("/api/auth/demo").status_code == 400


# ------------------------------------------------------------------ 11: limits by address


def test_a_made_up_address_doesnt_get_past_the_code_limit(monkeypatch):
    monkeypatch.setattr(get_settings(), "codes_per_ip_per_hour", 5)
    me = ip()
    c = browser()
    got = [c.post("/api/auth/code", json={"email": f"{uniq()}@example.com"},
                  headers={"x-forwarded-for": f"9.9.9.{i}, {me}, 76.76.21.9"}).status_code for i in range(9)]
    assert got == [202] * 5 + [429] * 4


def test_calling_the_api_directly_is_limited_by_the_address_it_cant_make_up(monkeypatch):
    monkeypatch.setattr(get_settings(), "codes_per_ip_per_hour", 5)
    monkeypatch.setattr(get_settings(), "codes_per_peer_per_hour", 7)
    me, c = ip(), browser()

    def ask(i):
        return c.post("/api/auth/code", json={"email": f"{uniq()}@example.com"},
                      headers={"x-forwarded-for": f"9.9.{i}.9, {me}"}).status_code
    assert [ask(i) for i in range(10)] == [202] * 7 + [429] * 3
    # with the proxies' shared secret set, a request without it is counted by its own address
    monkeypatch.setattr(get_settings(), "trusted_proxy_secret", "s3cret")
    monkeypatch.setattr(get_settings(), "codes_per_peer_per_hour", 0)
    me = ip()
    assert [ask(i) for i in range(7)] == [202] * 5 + [429] * 2
    r = c.post("/api/auth/code", json={"email": f"{uniq()}@example.com"},
               headers={"x-forwarded-for": f"{ip()}, {me}", "x-ppdf-proxy": "s3cret"})
    assert r.status_code == 202


def test_visitors_of_the_dashboard_dont_share_one_limit(monkeypatch):
    """They all come from the dashboard's host: with the secret set, each counts for themselves only."""
    monkeypatch.setattr(get_settings(), "trusted_proxy_secret", "s3cret")
    monkeypatch.setattr(get_settings(), "codes_per_ip_per_hour", 2)
    monkeypatch.setattr(get_settings(), "codes_per_peer_per_hour", 4)

    def ask(visitor, secret="s3cret"):
        return browser().post("/api/auth/code", json={"email": f"{uniq()}@example.com"}, headers={
            "x-forwarded-for": f"{visitor}, 76.76.21.9", "x-ppdf-proxy": secret}).status_code
    me = ip()
    assert [ask(ip()) for _ in range(8)] == [202] * 8 and [ask(me) for _ in range(3)] == [202, 202, 429]
    for wrong_one in ("", "$TRUSTED_PROXY_SECRET", "S3cret"):
        assert ask(ip(), wrong_one) in (202, 429)
    assert [ask(ip(), "guess") for _ in range(3)] == [429] * 3


def test_requests_sent_together_dont_get_past_the_limit(monkeypatch):
    monkeypatch.setattr(get_settings(), "codes_per_ip_per_hour", 5)
    me = ip()
    got = at_once(lambda i: browser(me).post("/api/auth/code", json={"email": f"{uniq()}@example.com"}).status_code, range(12))
    assert got.count(202) == 5


@pytest.mark.parametrize("header,hops,expected", [
    ("1.1.1.1, 2.2.2.2, 3.3.3.3", 2, "2.2.2.2"), ("2.2.2.2", 2, "2.2.2.2"), ("x, 3.3.3.3", 2, "3.3.3.3"),
    ("1.1.1.1, 2.2.2.2", 1, "2.2.2.2"), ("1.1.1.1", 0, "testclient"), ("", 2, "testclient"), ("not an address", 2, "testclient"),
    ("2001:db8:1:2:aaaa::1, 3.3.3.3", 2, "2001:db8:1:2::"), ("::ffff:4.4.4.4, 3.3.3.3", 2, "4.4.4.4")])
def test_the_address_is_the_one_our_proxies_saw(monkeypatch, header, hops, expected):
    from starlette.requests import Request

    from app.api.deps import client_ip
    monkeypatch.setattr(get_settings(), "trusted_proxy_hops", hops)
    r = Request({"type": "http", "headers": [(b"x-forwarded-for", header.encode())], "client": ("testclient", 1)})
    assert client_ip(r) == expected


# ------------------------------------------------------------------ 14/33, 23: emailed codes


def test_wrong_codes_sent_together_are_counted_one_by_one(monkeypatch):
    email, me = f"{uniq()}@example.com", ip()
    auth.request_email_code(email, me)
    code = last_code(email)
    compared = []
    real = auth._code_hash
    monkeypatch.setattr(auth, "_code_hash", lambda e, c: compared.append(c) or real(e, c))
    at_once(lambda i: outcome(lambda: auth.verify_email_code(email, wrong(code, i + 1), me, None)), range(40))
    assert len(compared) == auth.CODE_MAX_ATTEMPTS
    assert isinstance(outcome(lambda: auth.verify_email_code(email, code, me, None)), AuthError)


@pytest.mark.parametrize("same_address", [True, False])
def test_a_right_code_sent_together_signs_in_once(same_address):
    u, me = make_user(), ip()
    auth.request_email_code(u.email, me)
    code = last_code(u.email)
    got = at_once(lambda i: outcome(lambda: auth.verify_email_code(u.email, code, me if same_address else ip(), None)), range(10))
    assert sum(not isinstance(g, AuthError) for g in got) == 1
    with db.session(system_context()) as s:
        assert s.scalar(select(func.count()).select_from(AuthSession).where(AuthSession.user_id == u.id)) == 1


def test_a_stranger_cant_use_up_someones_codes():
    u, me, stranger = make_user(), ip(), ip()
    for _ in range(auth.CODE_RATE_LIMIT):
        auth.request_email_code(u.email, stranger)
    with pytest.raises(AuthError):
        auth.request_email_code(u.email, stranger)
    auth.request_email_code(u.email, me)
    code = last_code(u.email)
    # ...nor cancel the code they have, nor burn it with wrong guesses
    with pytest.raises(AuthError):
        auth.request_email_code(u.email, stranger)
    for i in range(20):
        assert isinstance(outcome(lambda i=i: auth.verify_email_code(u.email, wrong(code, i + 1), ip(), None)), AuthError)
    assert auth.verify_email_code(u.email, code, me, None).session_token


def test_many_strangers_cant_block_a_place_the_person_signed_in_from():
    u, home = make_user(), ip()
    with db.session(system_context()) as s:
        auth._create_session(s, u.id, home, None)
        s.flush()
        s.execute(text("UPDATE sessions SET created_at = now() - interval '2 days' WHERE user_id = :u"), {"u": u.id})
    for _ in range(auth.CODE_RATE_LIMIT_ALL):
        auth.request_email_code(u.email, ip())
    with pytest.raises(AuthError):
        auth.request_email_code(u.email, ip())                # the inbox isn't flooded
    auth.request_email_code(u.email, home)
    assert auth.verify_email_code(u.email, last_code(u.email), home, None).session_token


def test_guesses_from_addresses_that_asked_for_nothing_run_out():
    u = make_user()
    auth.request_email_code(u.email, ip())
    code = last_code(u.email)
    for i in range(auth.STRANGER_ATTEMPTS):
        outcome(lambda i=i: auth.verify_email_code(u.email, wrong(code, i + 1), ip(), None))
    assert isinstance(outcome(lambda: auth.verify_email_code(u.email, code, ip(), None)), AuthError)


def test_a_code_asked_for_on_one_network_works_on_another():
    u = make_user()
    auth.request_email_code(u.email, ip())
    assert auth.verify_email_code(u.email, last_code(u.email), ip(), None).session_token


def emailed_link(email: str) -> str:
    return last_link(email, "/auth/verify")


def test_many_strangers_cant_keep_someone_out_on_a_new_network():
    """Every code strangers ask for is emailed with a link that works: at the limit there is one in the inbox."""
    u, laptop, phone = make_user(), ip(), ip()
    for here in (laptop, phone):                # (signing in once doesn't use up the next time)
        for i in range(auth.CODE_RATE_LIMIT_ALL):
            auth.request_email_code(u.email, ip())
        with pytest.raises(AuthError, match="newest email"):
            auth.request_email_code(u.email, here)
        for i in range(auth.STRANGER_ATTEMPTS + 5):
            outcome(lambda i=i: auth.verify_email_code(u.email, wrong(last_code(u.email), i + 1), ip(), None))
        # the codes are emailed with the link; the email at the limit is the newest one
        assert auth.use_code_link(emailed_link(u.email), here, None, confirmed=True).session_token
        auth.request_email_code(u.email, here)               # and codes can be asked for again
        assert auth.verify_email_code(u.email, last_code(u.email), here, None).session_token


def test_the_links_of_the_limit_outlive_it():
    """However old the codes that count, the link of each still works."""
    u = make_user()
    for _ in range(auth.CODE_RATE_LIMIT_ALL):
        auth.request_email_code(u.email, ip())
    token = emailed_link(u.email)

    def age(minutes):
        with db.session(system_context()) as s:
            s.execute(text("UPDATE email_codes SET created_at = now() - make_interval(mins => :m), "
                           "expires_at = now() - make_interval(mins => :m - 10) WHERE email = :e"), {"m": minutes, "e": u.email})
    age(14)
    with pytest.raises(AuthError):
        auth.request_email_code(u.email, ip())
    age(16)
    auth.request_email_code(u.email, ip())
    with pytest.raises(AuthError, match="expired"):
        auth.use_code_link(token, ip(), None, confirmed=True)
    age(14)
    assert auth.use_code_link(token, ip(), None, confirmed=True).session_token


def test_a_codes_link_works_once_and_cant_be_made_up():
    u, other = make_user(), make_user()
    auth.request_email_code(u.email, ip())
    auth.request_email_code(other.email, ip())
    token, theirs = emailed_link(u.email), emailed_link(other.email)
    head, row, mac = token.split(".")
    for bad in (f"{head}.{row}.{'0' * 64}", f"{head}.{row}.", f"{head}.{row}", f"{head}.{row}.{theirs.split('.')[2]}", "code.",
                f"{head}.{uuid.uuid4().hex}.{mac}", f"{token}x", f"{head}.{row}.\u00e9", "code.\x00.\x00"):
        assert isinstance(outcome(lambda bad=bad: auth.use_code_link(bad, ip(), None, confirmed=True)), AuthError), bad
    got = at_once(lambda _: outcome(lambda: auth.use_code_link(token, ip(), None, confirmed=True)), range(6))
    assert sum(not isinstance(r, AuthError) for r in got) == 1
    # once signed in, neither the code nor an older email's link works
    auth.request_email_code(other.email, ip())
    assert auth.verify_email_code(other.email, last_code(other.email), ip(), None).session_token
    assert isinstance(outcome(lambda: auth.use_code_link(theirs, ip(), None, confirmed=True)), AuthError)


def test_a_codes_link_asks_whose_account_it_opens(client):
    u, mallory = make_user(), make_user()
    asker = browser(ip())
    assert asker.post("/api/auth/code", json={"email": mallory.email}).status_code == 202
    token = emailed_link(mallory.email)
    sign_in(client, u)
    r = client.post("/api/auth/verify", json={"token": token})
    assert r.status_code == 409 and r.json()["field"] == "other_account"
    assert client.get("/api/auth/me").json()["user"]["email"] == u.email
    assert asker.post("/api/auth/verify", json={"token": token}).json() == {"status": "signed_in"}


def test_a_codes_link_doesnt_skip_two_factor(client):
    u = make_user()
    sign_in(client, u)
    client.post("/api/auth/mfa/enroll")
    auth.request_email_code(u.email, ip())
    c = browser()
    with db.session(system_context()) as s:
        s.execute(text("UPDATE users SET totp_enabled_at = now() WHERE id = :u"), {"u": u.id})
    assert c.post("/api/auth/verify", json={"token": emailed_link(u.email), "switch": True}).status_code == 200
    me = c.get("/api/auth/me").json()
    assert me["mfa"]["enrolled"] and not me["fully_authenticated"]


def test_a_codes_link_opens_a_new_account_once_finished():
    email, c = f"{uniq()}@example.com", browser(ip())
    c.post("/api/auth/code", json={"email": email})
    r = c.post("/api/auth/verify", json={"token": emailed_link(email)}).json()
    assert r["status"] == "needs_profile"
    done = c.post("/api/auth/signup", json={"signup_token": r["signup_token"], "name": "A", "company": uniq("Co")})
    assert done.status_code == 200 and done.json()["status"] == "signed_in", done.text


def test_a_network_others_used_up_still_lets_account_holders_in(monkeypatch):
    monkeypatch.setattr(get_settings(), "codes_per_ip_per_hour", 3)
    u, here = make_user(), ip()
    c = browser(here)
    for _ in range(3):
        c.post("/api/auth/code", json={"email": f"{uniq()}@example.com"})
    nobody = f"{uniq()}@example.com"
    a, b = (c.post("/api/auth/code", json={"email": e}) for e in (u.email, nobody))
    assert a.status_code == b.status_code == 429 and a.json() == b.json()       # (who has an account isn't told)
    assert not any(m.to == nobody for m in emailer.OUTBOX)
    assert browser(here).post("/api/auth/verify", json={"token": emailed_link(u.email), "switch": True}).status_code == 200


def test_strangers_dont_use_up_the_security_codes_of_someone_signed_in(client):
    u = make_user()
    sign_in(client, u)
    for _ in range(auth.CODE_RATE_LIMIT_ALL):
        auth.request_email_code(u.email, ip())
    got = [client.post("/api/auth/mfa/email-code").status_code for _ in range(auth.CODE_RATE_LIMIT + 1)]
    assert got[:-1] == [202] * auth.CODE_RATE_LIMIT and got[-1] >= 400


def test_a_stranger_cant_use_up_someones_sign_in_links():
    u, stranger = make_user(), ip()
    for _ in range(8):
        auth.request_magic_link(u.email, stranger)
    sent = sum(m.to == u.email for m in emailer.OUTBOX)
    assert sent == auth.LOGIN_RATE_LIMIT
    auth.request_magic_link(u.email, ip())
    assert sum(m.to == u.email for m in emailer.OUTBOX) == sent + 1


def test_sign_in_still_works_before_the_limits_table_exists(monkeypatch):
    """The code is deployed before migration 0029 is applied."""
    real = text
    monkeypatch.setattr(limits, "text", lambda q: real(q.replace("request_limits", "no_such_table")))
    u = make_user()
    auth.request_email_code(u.email, ip(), ip())
    assert auth.verify_email_code(u.email, last_code(u.email), ip(), None).session_token


# ------------------------------------------------------------------ 24, 30: two-factor


def enrolled(c) -> User:
    t, u = make_tenant(), make_user()
    add_member(t, u, Role.client_admin)
    sign_in(c, u)
    return u


def half_signed_in(u: User) -> TestClient:
    c = browser()
    c.post("/api/auth/login", json={"email": u.email})
    assert c.post("/api/auth/verify", json={"token": last_link(u.email, "/auth/verify")}).status_code == 200
    return c


def test_an_app_code_works_once(client):
    u = enrolled(client)
    a, b = half_signed_in(u), half_signed_in(u)
    code = fresh_code(u.email)
    assert a.post("/api/auth/mfa/verify", json={"code": code}).status_code == 200
    r = b.post("/api/auth/mfa/verify", json={"code": code})
    assert r.status_code == 400 and "already used" in r.json()["detail"]
    assert client.post("/api/auth/mfa/disable", json={"code": code, "via": "app"}).status_code == 400


def test_the_code_that_turned_two_factor_on_is_used(client):
    t, u = make_tenant(), make_user()
    add_member(t, u, Role.client_admin)
    sign_in(client, u)
    with db.session(system_context()) as s:
        assert auth._load_totp(s.get(User, u.id)).last > 0


def test_an_older_code_doesnt_work_after_a_newer_one(client):
    u = enrolled(client)
    a = half_signed_in(u)
    now = fresh_code(u.email)
    assert a.post("/api/auth/mfa/verify", json={"code": now}).status_code == 200
    older = pyotp.TOTP(totp_secret(u.email)).at(auth._now() - timedelta(seconds=30))
    assert half_signed_in(u).post("/api/auth/mfa/verify", json={"code": older}).status_code == 400


@pytest.mark.parametrize("kind", ["app", "recovery"])
def test_one_two_factor_code_sent_together_passes_once(client, kind):
    t, u = make_tenant(), make_user()
    add_member(t, u, Role.client_reviewer)
    sign_in(client, u)
    uri = client.post("/api/auth/mfa/enroll").json()["otpauth_uri"]
    secret = re.search(r"secret=(\w+)", uri).group(1)
    codes = client.post("/api/auth/mfa/confirm", json={"code": pyotp.TOTP(secret).now()}).json()["recovery_codes"]
    waiting = [half_signed_in(u) for _ in range(4)]
    code = codes[0] if kind == "recovery" else fresh_code(u.email, secret)
    got = at_once(lambda c: c.post("/api/auth/mfa/verify", json={"code": code}).status_code, waiting)
    assert sorted(got) == [200, 400, 400, 400]


def test_wrong_two_factor_codes_sent_together_end_the_session(client):
    u = enrolled(client)
    c = half_signed_in(u)
    cookie = c.cookies.get(get_settings().session_cookie_name)
    state = auth.resolve_session(cookie)
    said = [str(x) for x in at_once(lambda i: outcome(lambda: auth.verify_totp(state, "000000")), range(20))]
    assert sum("incorrect. Try again" in x for x in said) <= get_settings().totp_max_attempts - 1
    assert isinstance(outcome(lambda: auth.verify_totp(state, fresh_code(u.email))), AuthError)


def test_turning_two_factor_off_ends_the_other_sessions(client):
    u = enrolled(client)
    waiting = half_signed_in(u)
    assert client.post("/api/auth/mfa/disable", json={"code": fresh_code(u.email), "via": "app"}).status_code == 200
    assert waiting.get("/api/auth/me").status_code == 401
    assert client.get("/api/auth/me").status_code == 200


def test_a_reset_by_support_ends_every_session(client):
    u = enrolled(client)
    waiting, boss, admin = half_signed_in(u), browser(), make_user(platform_admin=True)
    sign_in(boss, admin)
    auth.admin_reset_totp(auth.resolve_session(boss.cookies.get(get_settings().session_cookie_name)), u.id)
    assert waiting.get("/api/auth/me").status_code == 401
    assert client.get("/api/auth/me").status_code == 401
    assert boss.get("/api/auth/me").status_code == 200


# ------------------------------------------------------------------ 34: links to another account


def who(c: TestClient) -> str:
    return c.get("/api/auth/me").json()["user"]["email"]


def test_someone_elses_sign_in_link_asks_first(client):
    me, other = make_user(), make_user()
    sign_in(client, me)
    browser().post("/api/auth/login", json={"email": other.email})
    token = last_link(other.email, "/auth/verify")
    r = client.post("/api/auth/verify", json={"token": token})
    assert r.status_code == 409 and r.json()["field"] == "other_account"
    assert me.email in r.json()["detail"] and other.email in r.json()["detail"]
    assert who(client) == me.email
    # a browser signed in as nobody, that didn't ask for the link, is told whose it is too
    assert browser().post("/api/auth/verify", json={"token": token}).status_code == 409
    assert client.post("/api/auth/verify", json={"token": token, "switch": True}).status_code == 200
    assert who(client) == other.email


def test_someone_elses_invitation_asks_first(client):
    t, a, me, other = make_tenant(), make_user(), make_user(), make_user()
    add_member(t, a, Role.client_admin)
    boss = browser()
    sign_in(boss, a)
    sign_in(client, me)
    boss.post(f"/api/tenants/{t.id}/invites", json={"email": other.email, "role": "client_reviewer"})
    token = _invite_token(other.email)
    assert client.post("/api/auth/invites/accept", json={"token": token}).status_code == 409
    assert who(client) == me.email
    assert client.post("/api/auth/invites/accept", json={"token": token, "switch": True}).status_code == 200
    assert who(client) == other.email


# ------------------------------------------------------------------ 36: one trial per person


def own_workspace(u: User, name: str) -> Tenant:
    state = type("S", (), {"user": u})()
    auth.create_own_workspace(state, name, None, None)
    with db.session(system_context()) as s:
        t = s.scalars(select(Tenant).join(Membership, Membership.tenant_id == Tenant.id).where(Membership.user_id == u.id)).one()
        s.expunge(t)
        return t


def trial_of(t: Tenant) -> dict:
    from app import trial
    with db.session(system_context()) as s:
        return trial.status(s, t.id)


def leave(u: User) -> None:
    with db.session(system_context()) as s:
        s.execute(text("DELETE FROM memberships WHERE user_id = :u"), {"u": u.id})


def test_another_workspace_doesnt_start_another_trial(monkeypatch):
    monkeypatch.setattr(get_settings(), "trial_enabled", True)
    u = make_user()
    assert not trial_of(own_workspace(u, uniq("first")))["ended"]
    leave(u)
    assert trial_of(own_workspace(u, uniq("second")))["ended"]


def test_someone_invited_as_an_admin_has_had_the_trial(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "trial_enabled", True)
    t, a, u, v = make_tenant(), make_user(), make_user(), make_user()
    add_member(t, a, Role.client_admin)
    sign_in(client, a)
    for person, role in ((u, "client_admin"), (v, "client_reviewer")):
        client.post(f"/api/tenants/{t.id}/invites", json={"email": person.email, "role": role})
        assert browser().post("/api/auth/invites/accept", json={"token": _invite_token(person.email)}).status_code == 200
        leave(person)
    assert trial_of(own_workspace(u, uniq("w")))["ended"]
    assert not trial_of(own_workspace(v, uniq("w")))["ended"]          # a reviewer hasn't


def test_workspaces_made_later_count_towards_the_daily_limit(monkeypatch):
    from app.security.signup_guard import SignupRefused
    monkeypatch.setattr(get_settings(), "signups_per_ip_per_day", 2)
    me, people = ip(), [make_user() for _ in range(3)]
    for u in people[:2]:
        auth.create_own_workspace(type("S", (), {"user": u})(), uniq("w"), None, me)
    with pytest.raises(SignupRefused):
        auth.create_own_workspace(type("S", (), {"user": people[2]})(), uniq("w"), None, me)


def test_one_person_asking_twice_at_once_gets_one_workspace():
    u = make_user()
    at_once(lambda i: outcome(lambda: auth.create_own_workspace(type("S", (), {"user": u})(), uniq("w"), None, None)), range(5))
    with db.session(system_context()) as s:
        assert s.scalar(select(func.count()).select_from(AuditEntry).where(
            AuditEntry.actor_user_id == u.id, AuditEntry.action == "auth.workspace_created")) == 1
