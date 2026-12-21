"""Ready for ad traffic: sign-up guards, the uptime-monitor alert, CDN caching of site files."""
from __future__ import annotations

import random
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from app import emailer
from app.config import get_settings
from app.public import is_asset
from app.security import signup_guard
from tests.conftest import make_user


def _client_from(ip: str) -> TestClient:
    c = TestClient(__import__("app.main", fromlist=["app"]).app, client=(ip, 50000))
    c.headers["x-ppdf-csrf"] = "1"
    return c


def _ip() -> str:
    return f"203.0.{random.randint(0, 255)}.{random.randint(1, 254)}"


def _last_code(email: str) -> str:
    for m in reversed(emailer.OUTBOX):
        if m.to == email:
            return re.search(r"\b(\d{6})\b", m.body).group(1)
    raise AssertionError("no code email")


def _new_email() -> str:
    return "new-" + make_user().email


def _sign_up(c: TestClient, email: str, **extra) -> httpx.Response:
    assert c.post("/api/auth/code", json={"email": email}).status_code == 202
    r = c.post("/api/auth/code/verify", json={"email": email, "code": _last_code(email)})
    assert r.json()["status"] == "needs_profile", r.text
    return c.post("/api/auth/signup", json={"signup_token": r.json()["signup_token"], "name": "Asha",
                                            "company": "Zenith Power Ltd", **extra})


# ------------------------------------------------------------------ throwaway addresses


def test_a_throwaway_address_cant_open_an_account():
    c = _client_from(_ip())
    for email in ("someone@mailinator.com", "x@sub.yopmail.com", "a@GuerrillaMail.com"):
        r = c.post("/api/auth/code", json={"email": email})
        assert r.status_code == 400 and "Temporary email" in r.json()["detail"], email
    assert c.post("/api/auth/code", json={"email": _new_email()}).status_code == 202


def test_extra_blocked_domains_can_be_added(monkeypatch):
    monkeypatch.setattr(get_settings(), "extra_blocked_email_domains", "spammy.example, @junk.example")
    assert signup_guard.is_disposable("a@spammy.example") and signup_guard.is_disposable("b@junk.example")
    assert not signup_guard.is_disposable("c@example.com")


def test_an_existing_account_on_a_throwaway_domain_still_signs_in():
    u = make_user(email=f"old-{random.randint(0, 10**9)}@mailinator.com")
    assert _client_from(_ip()).post("/api/auth/code", json={"email": u.email}).status_code == 202


# ------------------------------------------------------------------ limits per internet address


def test_one_address_opens_only_a_few_accounts_a_day(monkeypatch):
    monkeypatch.setattr(get_settings(), "signups_per_ip_per_day", 2)
    monkeypatch.setattr(get_settings(), "mfa_required_for_admins", False)
    c = _client_from(_ip())
    assert _sign_up(c, _new_email()).status_code == 200
    assert _sign_up(c, _new_email()).status_code == 200
    r = _sign_up(c, _new_email())
    assert r.status_code == 429 and "Too many new accounts" in r.json()["detail"]
    assert _sign_up(_client_from(_ip()), _new_email()).status_code == 200       # another address is fine


def test_one_address_can_ask_for_only_so_many_codes_an_hour(monkeypatch):
    monkeypatch.setattr(get_settings(), "codes_per_ip_per_hour", 3)
    c = _client_from(_ip())
    for _ in range(3):
        assert c.post("/api/auth/code", json={"email": _new_email()}).status_code == 202
    sent = len(emailer.OUTBOX)
    r = c.post("/api/auth/code", json={"email": _new_email()})
    assert r.status_code == 429 and "Too many codes" in r.json()["detail"]
    assert len(emailer.OUTBOX) == sent                                           # no email went out


# ------------------------------------------------------------------ Turnstile


def test_with_turnstile_on_a_sign_up_needs_a_passing_token(monkeypatch):
    monkeypatch.setattr(get_settings(), "turnstile_secret_key", "0x-test-secret")
    monkeypatch.setattr(get_settings(), "mfa_required_for_admins", False)
    seen: list[dict] = []
    real_post = httpx.post

    def fake_post(url, *a, **kw):
        if "challenges.cloudflare.com" in str(url):
            seen.append(kw["data"])
            return httpx.Response(200, json={"success": kw["data"]["response"] == "good-token"})
        return real_post(url, *a, **kw)

    monkeypatch.setattr(httpx, "post", fake_post)
    c = _client_from(_ip())
    r = _sign_up(c, _new_email())
    assert r.status_code == 400 and "person" in r.json()["detail"]
    r = _sign_up(c, _new_email(), human_token="bad-token")
    assert r.status_code == 400 and "didn't pass" in r.json()["detail"]
    assert _sign_up(c, _new_email(), human_token="good-token").status_code == 200
    assert seen[-1]["secret"] == "0x-test-secret"


def test_without_turnstile_set_up_no_token_is_needed(monkeypatch):
    monkeypatch.setattr(get_settings(), "turnstile_secret_key", None)
    monkeypatch.setattr(get_settings(), "mfa_required_for_admins", False)
    assert _sign_up(_client_from(_ip()), _new_email()).status_code == 200


# ------------------------------------------------------------------ uptime alert


def test_the_alert_check_is_ok_when_workers_run(client, monkeypatch):
    from app import jobs
    monkeypatch.setattr(jobs, "queue_health", lambda: {"workers_alive": 1, "stalled": False, "oldest_queued_seconds": 30})
    r = client.get("/healthz/alert")
    assert r.status_code == 200 and r.text.strip() == "ok"


@pytest.mark.parametrize("queue,says", [
    ({"workers_alive": 0, "stalled": False, "oldest_queued_seconds": None}, "no PDF worker"),
    ({"workers_alive": 2, "stalled": True, "oldest_queued_seconds": None}, "stalled"),
    ({"workers_alive": 2, "stalled": False, "oldest_queued_seconds": 40 * 60}, "waited 40 min"),
])
def test_the_alert_check_fails_when_people_would_notice(client, monkeypatch, queue, says):
    from app import jobs
    monkeypatch.setattr(jobs, "queue_health", lambda: queue)
    r = client.get("/healthz/alert")
    assert r.status_code == 503 and says in r.text


# ------------------------------------------------------------------ CDN caching of site files


def test_only_a_pages_files_are_marked_for_the_cdn():
    assert is_asset("/2026/annual-report/assets/logo.png") or is_asset("/assets/site.css")
    assert not is_asset("/2026/annual-report/")
