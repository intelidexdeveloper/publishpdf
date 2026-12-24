"""Job slots by memory, the standby worker, and customers' domains behind Cloudflare."""

from __future__ import annotations

import json
import uuid

import httpx
import pytest

from app import cloudflare, db, domain_jobs, domains, jobs, runtime, standby
from app.config import Settings, get_settings
from app.models import Domain
from app.tenancy import worker_context
from tests.conftest import make_tenant, uniq


@pytest.mark.parametrize("mb,slots", [(950, 1), (1900, 1), (3800, 2), (7800, 3), (None, 3)])
def test_job_slots_follow_the_memory(monkeypatch, mb, slots):
    monkeypatch.setattr(get_settings(), "job_concurrency", None)
    monkeypatch.setattr(runtime, "memory_mb", lambda: mb)
    assert runtime.job_slots() == slots
    monkeypatch.setattr(get_settings(), "job_concurrency", 2)
    assert runtime.job_slots() == 2


def test_a_blank_job_concurrency_means_by_memory():
    s = Settings(JOB_CONCURRENCY="", VIEW_LOG_SECONDS="", VIEW_KEEP_DAYS="", PUBLIC_CACHE_MB="", STANDBY_START_MINUTES="",
                 STANDBY_STOP_MINUTES="", STANDBY_WORKER_REGION="")
    assert s.job_concurrency is None and (s.view_log_seconds, s.view_keep_days, s.public_cache_mb) == (2.0, 400, 96)
    assert (s.standby_start_minutes, s.standby_stop_minutes, s.standby_worker_region) == (10, 15, "ap-southeast-2")


class Ec2:
    def __init__(self):
        self.did = []

    def start_instances(self, InstanceIds):  # noqa: N803
        self.did.append(("start", InstanceIds))

    def stop_instances(self, InstanceIds):  # noqa: N803
        self.did.append(("stop", InstanceIds))


def test_the_second_worker_starts_when_uploads_wait_and_stops_when_idle(monkeypatch):
    monkeypatch.setattr(get_settings(), "standby_worker_instance_id", "i-1")
    q, now, ec2 = {}, [0.0], Ec2()
    monkeypatch.setattr(jobs, "queue_health", lambda: q)
    s = standby.Standby(lambda: ec2, lambda: now[0])

    def look(minute, queued, running, oldest):
        now[0] = minute * 60
        q.update(queued=queued, running=running, oldest_queued_seconds=oldest)
        return s.look()
    assert look(0, 1, 2, 9 * 60) is None                 # waiting, but not for long
    assert look(1, 1, 2, 10 * 60) == "start"
    assert look(5, 0, 1, None) is None                   # still working
    assert look(6, 0, 0, None) is None
    assert look(20, 0, 0, None) is None
    assert look(21, 0, 0, None) == "stop"                # idle for 15 minutes
    assert look(60, 0, 0, None) is None                  # (asked once)
    assert look(61, 3, 2, 700) == "start"
    assert [d for d, _ in ec2.did] == ["start", "stop", "start"] and ec2.did[0][1] == ["i-1"]


def test_no_standby_without_a_server_id():
    assert standby.watch() is None


@pytest.fixture
def cf(monkeypatch):
    """Cloudflare's custom hostnames, in memory."""
    names: dict[str, dict] = {}
    asked = []

    def answer(r: httpx.Request) -> httpx.Response:
        asked.append(r.method)
        assert r.headers["authorization"] == "Bearer tok" and "/zones/z1/custom_hostnames" in r.url.path
        if r.method == "GET":
            got = names.get(r.url.params["hostname"])
            return httpx.Response(200, json={"success": True, "result": [got] if got else []})
        if r.method == "POST":
            b = json.loads(r.content)
            names[b["hostname"]] = {"id": uuid.uuid4().hex, "hostname": b["hostname"], "ssl": {"status": "initializing"}}
            return httpx.Response(201, json={"success": True, "result": names[b["hostname"]]})
        host = next(h for h, v in names.items() if v["id"] == r.url.path.rsplit("/", 1)[1])
        if r.method == "PATCH":
            names[host]["ssl"]["status"] = "initializing"
            return httpx.Response(200, json={"success": True, "result": names[host]})
        del names[host]
        return httpx.Response(200, json={"success": True, "result": {}})
    monkeypatch.setattr(get_settings(), "cloudflare_api_token", "tok")
    monkeypatch.setattr(get_settings(), "cloudflare_zone_id", "z1")
    monkeypatch.setattr(cloudflare, "TRANSPORT", httpx.MockTransport(answer))
    return names, asked


def _domain(status="pending"):
    t, host, token = make_tenant(), f"{uniq('r')}.client.com", domains.new_token()
    with db.session(worker_context(t.id)) as s:
        d = Domain(tenant_id=t.id, hostname=host, verify_token=token, status=status)
        s.add(d)
        s.flush()
        return t, host, token, d.id


def _check(monkeypatch, t, did, txt):
    view = domains.DnsView("edge.platform.example.com", None, txt, [])
    monkeypatch.setattr(domain_jobs, "RESOLVER", lambda h: view)
    monkeypatch.setattr(domain_jobs, "TLS_PROBE", lambda h: (False, None, "no certificate"))
    return domain_jobs.run_check(worker_context(t.id), did)


def test_a_domain_is_registered_once_and_only_when_verified(cf, monkeypatch):
    names, asked = cf
    t, host, token, did = _domain()
    assert _check(monkeypatch, t, did, []).status == "failed" and not asked      # someone else's name, perhaps
    assert _check(monkeypatch, t, did, [domains.txt_value(token)]).status == "ssl_issuing"
    assert host in names
    _check(monkeypatch, t, did, [domains.txt_value(token)])
    assert asked.count("POST") == 1
    names[host]["ssl"]["status"] = "validation_timed_out"
    assert cloudflare.ensure(host) == "initializing" and asked.count("PATCH") == 1


def test_cloudflare_being_away_doesnt_stop_a_check(cf, monkeypatch):
    monkeypatch.setattr(cloudflare, "TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(500, text="oops")))
    t, _h, token, did = _domain()
    assert _check(monkeypatch, t, did, [domains.txt_value(token)]).status == "ssl_issuing"


def test_a_removed_domain_leaves_cloudflare_unless_connected_again(cf):
    names, _ = cf
    t, host, _token, did = _domain()
    cloudflare.ensure(host)
    ctx = worker_context(t.id)
    assert domain_jobs.domain_forget_job(ctx, {"hostname": host}) == {"forgotten": False} and host in names
    with db.session(ctx) as s:
        s.get(Domain, did).status = "removed"
    assert domain_jobs.domain_forget_job(ctx, {"hostname": host}) == {"forgotten": True} and host not in names


def test_without_its_settings_cloudflare_is_never_asked(monkeypatch):
    monkeypatch.setattr(cloudflare, "TRANSPORT", httpx.MockTransport(lambda r: pytest.fail("asked")))
    t, _h, token, did = _domain()
    assert _check(monkeypatch, t, did, [domains.txt_value(token)]).status == "ssl_issuing"
