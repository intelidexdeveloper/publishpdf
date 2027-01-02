"""Reports and uploads: what people decided is never lost, what was deleted or never published stays
private, and no value sent, file or web address makes the server fail or open something it shouldn't."""

from __future__ import annotations

import io
import os
import socket
import time
import uuid
import zlib
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select, text

from app import convert, db, main, public, reports, storage, upload_cleanup
from app.models import Job, Report, ReportVersion, ValidationIssue
from app.render import analyze
from app.render import theme as theming
from app.tenancy import Role, system_context, worker_context
from tests.conftest import add_member, make_tenant, make_user, sign_in
from tests.test_pipeline_e2e import CORPUS, META, admin_client, drain, upload  # noqa: F401

pytestmark = pytest.mark.usefixtures("old_reader")


@pytest.fixture
def report(admin_client):  # noqa: F811
    client, t, _ = admin_client
    up = upload(client, t, "acme_q2fy26_results.pdf", period="h1")
    drain()
    root = f"/api/tenants/{t.id}/reports/{up['report_id']}"
    return client, t, root, up["version"]["id"]


def _publish(client, root, vid):
    r = client.post(f"{root}/versions/{vid}/publish", json={"confirm_reviewed": True})
    assert r.status_code < 300, r.text


def _figure(client, root, vid, fid):
    return client.get(f"{root}/versions/{vid}/schema").json()["figures"][fid]


# ------------------------------------------------------------------ people's decisions are kept


def test_rerunning_a_copy_keeps_the_corrections_made_before_it_was_copied(report):
    client, t, root, vid = report
    figures = client.get(f"{root}/versions/{vid}/schema").json()["figures"]
    fid = next(k for k, f in figures.items() if f["kind"] == "number" and "." in f["raw"])
    assert client.post(f"{root}/versions/{vid}/figures/{fid}", json={"action": "edit", "value": "98,765"}).status_code == 200
    assert client.post(f"{root}/versions/{vid}/apply-changes").status_code == 202
    drain()
    for i in client.get(f"{root}/versions/{vid}/issues", params={"status": "open", "severity": "blocking"}).json()["issues"]:
        client.post(f"{root}/versions/{vid}/issues/{i['id']}/resolve", json={"action": "confirm"})
    drain()
    _publish(client, root, vid)
    copy = client.post(f"{root}/versions/{vid}/draft").json()["id"]
    drain()
    assert client.post(f"{root}/versions/{copy}/rerun").status_code == 200
    drain()
    assert _figure(client, root, copy, fid)["raw"] == "98,765"
    # nor does the first reading of the PDF, run again by a platform admin from the job list
    admin = TestClient(client.app)
    admin.headers["x-ppdf-csrf"] = "1"
    sign_in(admin, make_user(platform_admin=True))
    with db.session(system_context()) as s:
        job = s.scalars(select(Job).where(Job.version_id == uuid.UUID(vid), Job.kind == "pipeline.extract")).first()
    assert admin.post(f"/api/admin/jobs/{job.id}/rerun").status_code == 200
    drain()
    assert _figure(client, root, vid, fid)["raw"] == "98,765"


def test_a_copy_of_a_flagged_draft_is_flagged_too(report):
    client, t, root, vid = report
    sec = client.get(f"{root}/versions/{vid}/schema").json()["sections"][0]["id"]
    assert client.post(f"{root}/versions/{vid}/flags", json={"section_id": sec, "note": "Do not publish"}).status_code == 201
    copy = client.post(f"{root}/versions/{vid}/draft").json()["id"]
    drain()
    flags = [i for i in client.get(f"{root}/versions/{copy}/issues", params={"status": "open"}).json()["issues"]
             if i["check"] == "reviewer_flag"]
    assert [i["message"] for i in flags] == ["Flagged by a reviewer: Do not publish"]
    assert client.post(f"{root}/versions/{copy}/publish", json={"confirm_reviewed": True}).status_code == 409


# ------------------------------------------------------------------ deleted, rolled back


def test_a_deleted_reports_versions_are_gone_with_it(report):
    client, t, root, vid = report
    _publish(client, root, vid)
    gets = ("", "/schema", "/issues", "/source.pdf", "/preview/", "/reviews", "/comments", "/pages/1.png", "/thumbnail")
    assert client.get(f"{root}/versions/{vid}/source.pdf").status_code == 200
    assert client.delete(root).status_code < 300
    for path in gets:
        assert client.get(f"{root}/versions/{vid}{path}").status_code == 404, path
    every = [p.split("{version_id}")[1] for p, ops in client.app.openapi()["paths"].items()
             if "/versions/{version_id}" in p and "get" in ops]
    for path in every:
        r = client.get(f"{root}/versions/{vid}{path.replace('{path}', 'index.html').replace('{page}', '1').replace('{fid}', 'f1')}")
        assert r.status_code in (404, 422), path
    for path, body in (("/draft", None), ("/rerun", None), ("/publish", {"confirm_reviewed": True}),
                       ("/flags", {"note": "a flag"}), ("/apply-changes", None)):
        assert client.post(f"{root}/versions/{vid}{path}", json=body).status_code == 404, path


def test_the_status_says_live_after_a_rollback(report):
    client, t, root, first = report
    _publish(client, root, first)
    second = client.post(f"{root}/versions/{first}/draft").json()["id"]
    drain()
    assert client.get(root).json()["status"] == "Draft changes"
    _publish(client, root, second)
    assert client.post(f"{root}/rollback", json={"version_id": first}).status_code == 200
    got = client.get(root).json()
    assert got["status"] == "Live" and got["live_version_id"] == first
    listed = client.get(f"/api/tenants/{t.id}/reports").json()["reports"]
    assert [r["status"] for r in listed] == ["Live"]
    client.post(f"{root}/versions/{first}/draft")
    drain()
    assert client.get(root).json()["status"] == "Draft changes"


# ------------------------------------------------------------------ the theme's logo


@pytest.mark.parametrize("key", ["../../other/thing", "sources/{sha}.pdf", "versions/x/bundle/index.html",
                                 "assets/logo-0123456789abcdef.png/../../x", "assets/other.png", "", 5, None, ["a"]])
def test_a_theme_can_only_name_an_uploaded_logo(key):
    assert theming.validate({"logo": {"key": key, "alt": "", "sha": ""}})["logo"] is None
    assert theming.validate({"logo": "x"})["logo"] is None
    good = {"key": "assets/logo-0123456789abcdef.png", "alt": "A", "sha": "0"}
    assert theming.validate({"logo": good})["logo"] == good


def test_the_logo_setting_never_publishes_another_file(report):
    client, t, root, vid = report
    _publish(client, root, vid)
    draft = client.post(f"{root}/versions/{vid}/draft").json()
    drain()
    base = f"/api/tenants/{t.id}"
    key = reports.source_key(draft["source_sha256"])
    assert storage.exists(worker_context(t.id), key)
    bad = {"logo": {"key": key, "alt": "", "sha": ""}}
    assert client.put(f"{base}/theme", json={"mode": "custom", "theme": bad}).status_code == 400
    # the other ways a design is given: a report's own, and one already saved before this was checked
    client.put(f"{root}/design", json={"theme_override": bad})
    with db.session(system_context()) as s:
        s.execute(text("UPDATE tenant_settings SET theme = jsonb_set(coalesce(theme, '{}'), '{logo}', "
                       "jsonb_build_object('key', CAST(:k AS text), 'alt', '', 'sha', '')) WHERE tenant_id = :t"), {"k": key, "t": t.id})
        s.execute(text("UPDATE reports SET theme_override = jsonb_build_object('logo', jsonb_build_object("
                       "'key', CAST(:k AS text))) WHERE tenant_id = :t"), {"k": key, "t": t.id})
    assert client.get(f"{base}/theme/logo").status_code == 404
    assert client.put(f"{base}/theme", json={"mode": "custom", "theme": {}}).status_code == 200      # (rebuilds the site)
    pub = TestClient(public.app)
    host = {"host": f"{t.slug}.preview.platform.example.com"}
    assert pub.get("/assets/" + key.split("/")[-1], headers=host).status_code == 404
    public.clear_caches()
    # a real logo still works, and stays when the theme is saved with another or none
    png = io.BytesIO()
    Image.new("RGB", (300, 100), "navy").save(png, "PNG")
    logo = client.post(f"{base}/theme/logo", files={"file": ("l.png", png.getvalue(), "image/png")}).json()["logo"]
    other = {**logo, "key": "assets/logo-0123456789abcdef.png"}
    assert client.put(f"{base}/theme", json={"mode": "custom", "theme": {"logo": other}}).json()["theme"]["logo"] == logo
    assert pub.get("/" + logo["key"], headers=host).status_code == 200


def _flat_png(side: int) -> bytes:
    """A one-colour PNG of side × side pixels, made without ever holding the picture."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return len(data).to_bytes(4, "big") + kind + data + zlib.crc32(kind + data).to_bytes(4, "big")
    z, row = zlib.compressobj(9), b"\0" * (side * 3 + 1)
    body = b"".join(z.compress(row) for _ in range(side)) + z.flush()
    head = side.to_bytes(4, "big") * 2 + bytes([8, 2, 0, 0, 0])
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", body) + chunk(b"IEND", b"")


def test_a_small_file_holding_an_enormous_picture_is_refused_before_it_is_opened(monkeypatch):
    data = _flat_png(13_000)
    assert len(data) < analyze.LOGO_MAX_BYTES
    from PIL import ImageFile
    monkeypatch.setattr(ImageFile.ImageFile, "load", lambda self: pytest.fail("the picture was opened"))
    with pytest.raises(analyze.FetchError, match="13000 × 13000"):
        analyze.validate_logo(data)
    with pytest.raises(convert.ConvertError, match="13000 × 13000"):
        convert.image_to_pdf(data)


def test_a_large_photo_is_still_taken():
    out = io.BytesIO()
    Image.new("RGB", (9000, 6000), "olive").save(out, "JPEG")
    assert convert.image_to_pdf(out.getvalue()).startswith(b"%PDF")
    out = io.BytesIO()
    Image.new("RGB", (3000, 1000), "olive").save(out, "PNG")
    assert Image.open(io.BytesIO(analyze.validate_logo(out.getvalue())[0])).size == (720, 240)


# ------------------------------------------------------------------ the website reader


@pytest.mark.parametrize("ip", ["100.64.0.1", "127.0.0.1", "10.1.2.3", "169.254.169.254", "192.168.1.1", "0.0.0.0",
                                "224.0.0.1", "::1", "fd00::1", "::ffff:127.0.0.1", "::ffff:100.64.0.1", "64:ff9b::7f00:1",
                                "2002:7f00:1::", "fe80::1%en0"])
def test_no_internal_address_is_ever_fetched(monkeypatch, ip):
    monkeypatch.setattr(analyze.socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, 1, 6, "", ("93.184.216.34", 0)), (socket.AF_INET, 1, 6, "", (ip, 0))])
    monkeypatch.setattr(analyze, "TRANSPORT", httpx.MockTransport(lambda r: pytest.fail("connected")))
    with pytest.raises(analyze.FetchError, match="private network"):
        analyze.safe_get("http://rebind.example/")


def test_the_address_checked_is_the_address_connected_to(monkeypatch):
    """A name that answers a public address first and an internal one next (DNS rebinding)."""
    answers = iter(["93.184.216.34", "127.0.0.1"])
    monkeypatch.setattr(analyze.socket, "getaddrinfo",
                        lambda *a, **k: [(socket.AF_INET, 1, 6, "", (next(answers), 0))])
    seen = []

    def site(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.headers["host"], request.extensions.get("sni_hostname")))
        return httpx.Response(200, text="<html></html>", headers={"content-type": "text/html"})

    monkeypatch.setattr(analyze, "TRANSPORT", httpx.MockTransport(site))
    final, body, _ = analyze.safe_get("https://rebind.example/a?b=1")
    assert final == "https://rebind.example/a?b=1" and body == b"<html></html>"
    assert seen == [("93.184.216.34", "rebind.example", "rebind.example")]
    # and a redirect is checked like the first address: the second answer is the internal one
    answers = iter(["93.184.216.34", "127.0.0.1"])
    monkeypatch.setattr(analyze, "TRANSPORT", httpx.MockTransport(
        lambda r: httpx.Response(302, headers={"location": "http://second.example/"})))
    with pytest.raises(analyze.FetchError, match="private network"):
        analyze.safe_get("http://rebind.example/")


def test_a_site_that_cannot_be_read_says_so(monkeypatch):
    monkeypatch.setattr(analyze.socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, 1, 6, "", ("93.184.216.34", 0))])

    def down(request):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(analyze, "TRANSPORT", httpx.MockTransport(down))
    with pytest.raises(analyze.FetchError, match="Couldn't read"):
        analyze.safe_get("https://down.example/")
    for bad in ("http://[::1", "http://x:99999/", "https://" + "a" * 70 + ".example/\u2603"):
        with pytest.raises(analyze.FetchError):
            analyze.safe_get(bad)


# ------------------------------------------------------------------ direct uploads


def test_an_upload_link_takes_exactly_the_size_that_was_declared(monkeypatch):
    b = storage.S3Backend("bucket", "auto", "https://s3.example.com", access_key="k", secret_key="s", path_style=True)
    url = httpx.URL(b.presigned_put("tenants/x/incoming/a.pdf", "application/pdf", 1000))
    assert "content-length" in url.params["X-Amz-SignedHeaders"].split(";")
    other = httpx.URL(b.presigned_put("tenants/x/incoming/a.pdf", "application/pdf", 5_000_000))
    assert url.params["X-Amz-Signature"] != other.params["X-Amz-Signature"]


def test_uploads_nobody_opened_are_deleted(client):
    t, other = make_tenant(), make_tenant()
    ctx = worker_context(t.id)
    old, new = (f"incoming/{uuid.uuid4().hex}.pdf" for _ in range(2))
    for c, key in ((ctx, old), (ctx, new), (ctx, "sources/keep.pdf"), (worker_context(other.id), old)):
        storage.put(c, key, b"%PDF-")
    past = time.time() - 7 * 3600
    for c, key in ((ctx, old), (ctx, "sources/keep.pdf")):
        os.utime(storage._backend()._path(storage.scoped_key(c, key)), (past, past))
    assert upload_cleanup.delete_unused_uploads() >= 1
    assert not storage.exists(ctx, old)
    assert storage.exists(ctx, new) and storage.exists(ctx, "sources/keep.pdf") and storage.exists(worker_context(other.id), old)
    assert storage.delete_unused_uploads(ctx, timedelta(hours=6)) == 0


def test_a_slow_pdf_check_holds_up_nobody_else(admin_client, monkeypatch):  # noqa: F811
    """Uploads are read on a worker thread: the server's own loop stays free for every other request."""
    import threading
    client, t, _ = admin_client
    where = []
    real = reports.store_source
    monkeypatch.setattr("app.api.report_routes.store_source",
                        lambda *a, **k: (where.append(threading.current_thread().name), real(*a, **k))[1])
    import asyncio

    import app.api.report_routes as rr
    assert not any(asyncio.iscoroutinefunction(f) for f in (rr.upload, rr.inspect))
    data = (CORPUS / "acme_q2fy26_results.pdf").read_bytes()
    r = client.post(f"/api/tenants/{t.id}/reports/inspect", files={"file": ("a.pdf", data, "application/pdf")})
    assert r.status_code == 200 and "worker thread" in where[0].lower()


# ------------------------------------------------------------------ the reporting period's dates


def test_the_reporting_periods_dates_are_kept(admin_client):  # noqa: F811
    client, t, _ = admin_client
    up = upload(client, t, "acme_q2fy26_results.pdf", period="h1", period_start="2025-04-01", period_end="2025-09-30")
    drain()
    m = client.get(f"/api/tenants/{t.id}/reports/{up['report_id']}/versions/{up['version']['id']}/schema").json()["metadata"]
    assert (m["period_start"], m["period_end"]) == ("2025-04-01", "2025-09-30")
    data = (CORPUS / "acme_q2fy26_results.pdf").read_bytes()
    r = client.post(f"/api/tenants/{t.id}/reports", files={"file": ("a.pdf", data, "application/pdf")},
                    data={**META, "period_start": "2025-09-30", "period_end": "2025-04-01"})
    assert r.status_code == 400 and "before it starts" in r.text


# ------------------------------------------------------------------ values nothing can be done with


def test_flags_and_comments_say_something_about_something(report):
    client, t, root, vid = report
    sec = client.get(f"{root}/versions/{vid}/schema").json()["sections"][0]["id"]
    quiet = TestClient(client.app, raise_server_exceptions=False, headers=dict(client.headers), cookies=client.cookies)
    for where in ("nowhere", "x" * 1_000_000, "a\0b"):
        r = quiet.post(f"{root}/versions/{vid}/flags", json={"section_id": where, "note": "a flag"})
        assert r.status_code in (404, 422) and "database" not in r.text, r.text
    assert quiet.post(f"{root}/versions/{vid}/flags", json={"section_id": sec, "note": "     "}).status_code == 422
    assert quiet.post(f"{root}/versions/{vid}/comments", json={"section_id": sec, "body": "   "}).status_code == 422


def test_only_a_lost_database_is_called_a_lost_database():
    from psycopg import errors
    from sqlalchemy.exc import OperationalError
    wrap = lambda e: OperationalError("q", {}, e)  # noqa: E731
    for lost in (errors.ConnectionException(), errors.AdminShutdown(), errors.TooManyConnections(), Exception("refused")):
        assert main._db_unreachable(wrap(lost)) and not main._bad_value(wrap(lost))
    assert not main._db_unreachable(wrap(errors.ProgramLimitExceeded())) and main._bad_value(wrap(errors.ProgramLimitExceeded()))
    assert not main._db_unreachable(wrap(errors.DeadlockDetected())) and not main._bad_value(wrap(errors.DeadlockDetected()))


BAD_QUERY = ["-1", "0", "99999999999999999999", "9223372036854775807", "2147483648", "0001-01-01", "9999-12-31", "a\0b",
             "\ud800".encode("utf-8", "surrogatepass"), "", "nan"]
BAD_JSON = [-1, 10**30, "a\0b", "\ud800", " ", "", [], {}, None, True, 1e308, "x" * 100_000, "0001-01-01"]


def _sweep(client: TestClient, paths: dict, fill: dict[str, str]) -> list[str]:
    """Every route with every kind of bad value in each place it takes one; the ones that failed."""
    import json
    failed, schemas = [], client.app.openapi()["components"]["schemas"]
    skip = ("/logout", "/razorpay/webhook", "_for_test")       # (another test adds a route that fails on purpose)

    def bodies(op):
        ref = (((op.get("requestBody") or {}).get("content") or {}).get("application/json") or {}).get("schema") or {}
        name = ref.get("$ref", "").split("/")[-1]
        for a in ref.get("anyOf", ()):
            name = name or a.get("$ref", "").split("/")[-1]
        props = schemas.get(name, {}).get("properties", {})
        if not props:
            return [{"theme": b, "page": b, "report_id": b} for b in BAD_JSON] if ref else [None]
        ok = {k: p.get("default", "x") for k, p in props.items()}
        nested = [{k: {"colors": b, "typography": b, "header": b}} for k in props for b in BAD_JSON[:8]]
        return [{**ok, k: b} for k in props for b in BAD_JSON] + [{**ok, **n} for n in nested]

    for path, ops in paths.items():
        if any(x in path for x in skip):
            continue
        url = path
        for k, v in fill.items():
            url = url.replace("{" + k + "}", v)
        for method, op in ops.items():
            if method == "delete":
                continue
            inputs = [p["name"] for p in op.get("parameters", ()) if p["in"] == "query"]
            tries = [({n: q}, None) for n in inputs for q in BAD_QUERY]
            if method != "get":
                tries = [({}, b) for b in bodies(op)]
            for params, body in tries or [({}, None)]:
                from urllib.parse import quote
                query = "&".join(f"{k}={quote(v)}" for k, v in params.items())
                kw = {"content": json.dumps(body), "headers": {"content-type": "application/json"}} if body is not None else {}
                u = url.replace("{page}", "99999999999999999999").replace("{", "x").replace("}", "x")
                r = client.request(method.upper(), u + ("?" + query if query else ""), **kw)
                if r.status_code >= 500:
                    failed.append(f"{method} {path} {str(params or body)[:90]} -> {r.status_code} {r.text[:80]}")
    return failed


@pytest.mark.parametrize("part", range(4))
def test_no_route_fails_on_a_bad_value(admin_client, monkeypatch, part):  # noqa: F811
    client, t, _ = admin_client
    monkeypatch.setattr(analyze, "safe_get", lambda *a, **k: (_ for _ in ()).throw(analyze.FetchError("offline")))
    up = upload(client, t, "acme_q2fy26_results.pdf", period="h1")
    drain()
    quiet = TestClient(client.app, raise_server_exceptions=False, headers=dict(client.headers), cookies=client.cookies)
    every = {p: o for p, o in client.app.openapi()["paths"].items() if "/api/" in p and "/auth/" not in p and "/admin/" not in p}
    mine = dict(sorted(every.items())[part::4])
    failed = _sweep(quiet, mine, {"tenant_id": str(t.id), "report_id": up["report_id"], "version_id": up["version"]["id"]})
    assert not failed, "\n".join(failed[:60])


def test_no_admin_or_sign_in_route_fails_on_a_bad_value(client, monkeypatch):
    sign_in(client, make_user(platform_admin=True))
    t = make_tenant()
    quiet = TestClient(client.app, raise_server_exceptions=False, headers=dict(client.headers), cookies=client.cookies)
    paths = {p: o for p, o in client.app.openapi()["paths"].items() if "/admin/" in p or "/auth/" in p and "mfa" not in p}
    failed = _sweep(quiet, paths, {"tenant_id": str(t.id)})
    assert not failed, "\n".join(failed[:60])
