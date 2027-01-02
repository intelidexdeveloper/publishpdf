"""Public pages under load: files kept by the CDN, the browser and the server's memory without ever
showing an old design; page views written in batches; old ones cleaned up."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import db, file_cache, public, storage, view_log
from app.config import get_settings
from app.models import EdgeHit
from app.tenancy import system_context, worker_context
from tests.conftest import make_tenant
from tests.test_design_after_publish import _live, _public
from tests.test_pipeline_e2e import admin_client  # noqa: F401 - a fixture
from tests.test_v2_pipeline import v2_on  # noqa: F401 - a fixture


def _count(t) -> int:
    with db.session(system_context()) as s:
        return s.scalar(select(func.count()).select_from(EdgeHit).where(EdgeHit.tenant_id == t.id))


def _view(t, **kw) -> dict:
    return {"tenant_id": t.id, "host": "x", "path": "/en-us/r/", "report_id": None, "status": 200,
            "agent_class": "human", "visitor": "v", **kw}


@pytest.fixture
def batched(monkeypatch):
    monkeypatch.setattr(get_settings(), "view_log_seconds", 60.0)
    view_log.flush()
    yield
    view_log.flush()


def test_a_version_has_its_own_file_addresses():
    a, b = ({"key": f"versions/{v}/bundle/x.webp", "version_id": v} for v in ("1", "2"))
    assert public.version_code(a) != public.version_code(b)
    assert public.version_code({"key": "site/index/share.jpg"}) is None
    page = ('<img src="pages/p1.webp"><img src="https://o.test/en-us/r/c.png"><img src="https://else.test/c.png">'
            '<style>@font-face{src:url(fonts/A.woff2)}</style><a href="../source.pdf">see p1.webp</a>'
            '<img src="data:image/png;base64,AAAA"><meta property="og:image" content="https://o.test/s.jpg">')
    out = public.with_version(page, "abc", "https://o.test")
    assert re.findall(r"[^\"(>]*\?v=abc", out) == ["pages/p1.webp?v=abc", "https://o.test/en-us/r/c.png?v=abc", "fonts/A.woff2?v=abc"]
    assert out.replace("?v=abc", "") == page


def test_a_live_pages_files_are_kept_by_version_and_the_page_is_not(admin_client, v2_on, monkeypatch):  # noqa: F811
    client, t, _ = admin_client
    rid, _v = _live(client, t, "exact")
    page = _public(client, t, rid)
    refs = [u for u in re.findall(r"""(?:src=["']|url\(["']?)([^"'()\s]+\?v=\w+)""", page)]
    assert refs
    from app.reports import SITE_MANIFEST
    import json
    m = json.loads(storage.get(worker_context(t.id), SITE_MANIFEST))
    path, entry = next((p, e) for p, e in m["paths"].items() if public.is_asset(p) and public.version_code(e))
    code = public.version_code(entry)
    assert all(u.endswith("?v=" + code) for u in refs)
    pub = TestClient(public.app)
    host = {"host": f"{t.slug}.preview.platform.example.com"}
    url = public.public_urls.report_path(path)
    r = pub.get(f"{url}?v={code}", headers=host)
    assert r.status_code == 200 and "immutable" in r.headers["cache-control"] and "max-age=3600" in r.headers["cdn-cache-control"]
    old = pub.get(f"{url}?v=0000000000", headers=host)             # never kept under another version's address
    assert old.headers["cache-control"] == "no-cache" and old.headers["cdn-cache-control"] == "no-store"
    bare = pub.get(url, headers=host)
    assert bare.headers["cache-control"] == "no-cache" and bare.headers["cdn-cache-control"] == "public, max-age=60"
    gone = pub.get(url.replace(".w", "-gone.w"), headers=host)     # "not found" is never kept
    assert gone.status_code == 404 and gone.headers.get("cdn-cache-control", "no-store") == "no-store"
    cover, e = next((p, e) for p, e in m["paths"].items() if p.endswith("cover.webp"))
    assert public.version_code(e) is None                          # (drawn from the PDF, not a version's own)
    kept = pub.get(public.public_urls.report_path(cover) + f"?v={code}", headers=host)
    assert kept.headers["cdn-cache-control"] == "public, max-age=60"
    # a browser that has it gets no body; the server's memory answers, not storage
    monkeypatch.setattr(storage, "get", lambda *a: pytest.fail("fetched from storage again"))
    again = pub.get(f"{url}?v={code}", headers={**host, "if-none-match": r.headers["etag"]})
    assert again.status_code == 304 and not again.content and "immutable" in again.headers["cache-control"]
    monkeypatch.undo()
    # the page itself reaches this server on every view, to be counted, even when it hasn't changed
    at = next(p for p, e in m["paths"].items() if e.get("report_id") and p.endswith("/"))
    first = pub.get(public.public_urls.report_path(at), headers=host)
    n = _count(t)
    same = pub.get(public.public_urls.report_path(at), headers={**host, "if-none-match": first.headers["etag"]})
    assert same.status_code == 304 and "cdn-cache-control" not in same.headers and _count(t) == n + 1


def test_the_memory_holds_no_more_than_its_size(monkeypatch):
    monkeypatch.setattr(get_settings(), "public_cache_mb", 1)
    file_cache.clear()
    ctx = worker_context(make_tenant().id)
    monkeypatch.setattr(storage, "get", lambda _c, key: b"x" * 100_000)
    for i in range(30):
        file_cache.get(ctx, f"versions/{i}/a.webp")
    assert file_cache._SIZE[0] == sum(len(d) for _, d in file_cache._FILES.values()) <= 1024 * 1024
    file_cache.clear()


def test_views_are_written_together_with_the_time_they_happened(batched):
    t = make_tenant()
    before = datetime.now(timezone.utc)
    for _ in range(3):
        view_log.add(**_view(t))
    assert _count(t) == 0
    assert view_log.flush() == 3 and _count(t) == 3
    with db.session(system_context()) as s:
        assert all(before <= at <= datetime.now(timezone.utc) for at in s.scalars(select(EdgeHit.at).where(EdgeHit.tenant_id == t.id)))


def test_one_bad_view_or_a_database_that_is_away_loses_no_others(batched, monkeypatch):
    t = make_tenant()
    view_log.add(**_view(t))
    view_log.add(**_view(t, tenant_id=uuid.uuid4()))          # its workspace is gone
    view_log.add(**_view(t))
    view_log.flush()
    assert _count(t) == 2
    view_log.add(**_view(t))
    real = view_log._write
    monkeypatch.setattr(view_log, "_write", lambda v: (_ for _ in ()).throw(OSError("away")))
    assert view_log.flush() == 0 and len(view_log._WAITING) == 1
    monkeypatch.setattr(view_log, "_write", real)
    assert view_log.flush() == 1 and _count(t) == 3


@pytest.mark.parametrize("address", ["/%00", "/%2500"])
def test_an_address_with_a_nul_in_it_does_not_stop_the_page_views(batched, address):
    """PostgreSQL can't store a NUL character. One such address, opened by anyone, used to send the
    whole batch back to wait, again and again: no workspace's views were written until a restart."""
    t, other = make_tenant(), make_tenant()
    pub = TestClient(public.app)
    assert pub.get(address, headers={"host": f"{t.slug}.preview.platform.example.com"}).status_code == 404
    view_log.add(**_view(other))
    assert view_log.flush() == 2 and not view_log._WAITING
    assert _count(other) == 1
    with db.session(system_context()) as s:
        assert s.scalars(select(EdgeHit.path).where(EdgeHit.tenant_id == t.id)).all() == ["/\ufffd"]


def test_a_view_the_database_refuses_is_dropped_alone(batched):
    t = make_tenant()
    view_log.add(**_view(t))
    view_log.add(**_view(t, status=10**12))                   # (no integer column holds it)
    view_log.add(**_view(t))
    assert view_log.flush() == 2 and not view_log._WAITING and _count(t) == 2


def test_a_database_lost_while_views_are_written_one_by_one_keeps_the_rest(batched, monkeypatch):
    t = make_tenant()
    view_log.add(**_view(t, status=10**12))
    view_log.add(**_view(t))
    view_log.add(**_view(t, path="/second/"))
    real, calls = view_log._write, []

    def lost_after_the_first_good_view(views):
        calls.append(len(views))
        if len(calls) == 4:
            raise OSError("away")
        real(views)

    monkeypatch.setattr(view_log, "_write", lost_after_the_first_good_view)
    assert view_log.flush() == 1 and [v["path"] for v in view_log._WAITING] == ["/second/"]
    monkeypatch.setattr(view_log, "_write", real)
    assert view_log.flush() == 1 and _count(t) == 2


def test_old_views_are_cleaned_up_and_a_year_is_always_kept(monkeypatch):
    t = make_tenant()
    now = datetime.now(timezone.utc)
    with db.session(system_context()) as s:
        s.add_all([EdgeHit(**_view(t), at=now - timedelta(days=d)) for d in (1, 364, 500)])
    monkeypatch.setattr(get_settings(), "view_keep_days", 0)
    assert view_log.clean_up() == 0
    monkeypatch.setattr(get_settings(), "view_keep_days", 30)      # (never less than Analytics shows)
    view_log.clean_up()
    assert _count(t) == 2


def test_visitors_are_told_apart_behind_cloudflare_and_vercel():
    class R:
        client = None

        def __init__(self, **h):
            self.headers = {k.replace("_", "-"): v for k, v in h.items()}
    assert public.client_address(R(cf_connecting_ip="1.1.1.1", x_forwarded_for="9.9.9.9")) == "1.1.1.1"
    assert public.client_address(R(x_vercel_forwarded_for="2.2.2.2", x_forwarded_for="9.9.9.9")) == "2.2.2.2"
    assert public.client_address(R(x_forwarded_for="3.3.3.3, 10.0.0.1")) == "3.3.3.3"
