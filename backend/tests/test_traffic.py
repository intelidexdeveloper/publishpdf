"""Site traffic against a plan (app.traffic): the views Analytics counts, the plan's limit from the
settings, spikes, and the plan that covers them. Nothing is ever taken offline."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app import db, traffic
from app.config import Settings, get_settings
from app.models import EdgeHit
from app.tenancy import system_context
from tests.conftest import make_tenant
from tests.test_page_meter import _sys, workspace  # noqa: F401 - workspace is a fixture

NOW = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def limits(monkeypatch):
    for k, v in (("starter", 1000), ("pro", 5000)):
        monkeypatch.setattr(get_settings(), f"plan_views_{k}", v)
    traffic._KEPT.clear()


def _hits(t, at, n=1, path="/en-us/r/", agent="human", status=200) -> None:
    with db.session(system_context()) as s:
        s.add_all([EdgeHit(tenant_id=t.id, host="x", path=path, status=status, agent_class=agent, at=at) for _ in range(n)])


def _state(t, plan="starter", **kw):
    with db.session(system_context()) as s:
        return traffic.state(s, t.id, plan, now=NOW, **kw)


def test_only_peoples_page_views_of_this_month_count():
    t, other = make_tenant(), make_tenant()
    _hits(t, NOW, 3)
    _hits(t, NOW, path="/en-us/r/p1.webp")
    _hits(t, NOW, agent="bot:GPTBot")
    _hits(t, NOW, status=404)
    _hits(t, NOW - timedelta(days=21), 5)                # October
    _hits(other, NOW, 9)
    s = _state(t)
    assert (s["used"], s["limit"], s["remaining"], s["status"]) == (3, 1000, 997, "ok")


@pytest.mark.parametrize("n,status,up", [(500, "ok", None), (700, "fast", "pro"), (850, "near", "pro"), (1000, "over", "pro"), (4000, "over", "enterprise")])
def test_the_plan_that_covers_the_traffic(n, status, up):
    t = make_tenant()
    _hits(t, NOW - timedelta(days=1), n)
    s = _state(t)
    assert (s["status"], s["upgrade_to"]) == (status, up)
    assert _state(t, "enterprise")["status"] == "none" and _state(t, None)["limit"] is None


def test_a_spike_is_a_day_far_above_a_usual_one():
    t = make_tenant()
    for d in range(1, 15):
        _hits(t, NOW - timedelta(days=d), 20)
    assert _state(t)["busiest"]["spike"] is False
    _hits(t, NOW, 300)
    s = _state(t)
    assert s["busiest"] == {"day": "2026-11-20", "views": 300, "spike": True} and s["usual_day"] == 20


def test_the_plan_and_the_admin_list_carry_it_and_it_agrees_with_analytics(workspace):  # noqa: F811
    client, t, _ = workspace
    _sys("UPDATE tenants SET plan = 'starter' WHERE id = :t", t=t.id)
    _hits(t, datetime.now(timezone.utc), 4)
    p = client.get(f"/api/tenants/{t.id}/plan").json()
    assert p["traffic"]["used"] == 4 == client.get(f"/api/tenants/{t.id}/analytics/stats").json()["totals"]["views"]
    assert {x["key"]: x["views_month"] for x in p["plans"]} == {"free": None, "starter": 1000, "pro": 5000, "enterprise": None}


def test_the_admin_list_has_every_sites_views():
    t = make_tenant()
    _hits(t, datetime.now(timezone.utc), 4)
    assert traffic.month_views_by_tenant(system_context())[str(t.id)] == 4


def test_a_limit_is_a_whole_number_or_not_set():
    assert Settings(PLAN_VIEWS_PRO=" ").plan_views_pro is None
    assert Settings(PLAN_VIEWS_PRO="50000").plan_views_pro == 50000
    with pytest.raises(ValueError):
        Settings(PLAN_VIEWS_PRO="50k")
