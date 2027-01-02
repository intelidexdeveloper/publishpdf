from __future__ import annotations

import logging
import re

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError
from sqlalchemy import text

from app import db
from app.api import admin_routes, auth_routes, billing_routes, report_routes, settings_routes, tenant_routes
from app.tenancy import system_context

_SECRET_IN_URL = re.compile(r"://[^\s/@]+:[^\s/@]+@")

logging.basicConfig(level=logging.INFO)

CSRF_HEADER = "x-ppdf-csrf"
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


DB_DOWN = "The service can't reach its database right now. Please try again in a minute."


def _db_unreachable(exc: BaseException) -> bool:
    """A lost or refused database connection: the person gets a plain sentence (and a 503),
    not the server's address; the full error stays in the log."""
    from sqlalchemy.exc import DBAPIError, OperationalError
    if not isinstance(exc, DBAPIError):
        return False
    if exc.connection_invalidated:
        return True
    # OperationalError covers more than a lost connection: a value too long for an index, a
    # deadlock. SQLSTATE says which (none at all: no answer came from a server).
    state = getattr(exc.orig, "sqlstate", None)
    return isinstance(exc, OperationalError) and (not state or state[:2] in ("08", "53", "57", "58"))


BAD_VALUE = "One of the values sent can't be used: it is too long, out of range or holds characters that can't be stored."


def _bad_value(exc: BaseException) -> bool:
    """The database (or its driver) refused a value someone sent: theirs to correct, not our fault."""
    from sqlalchemy.exc import DataError, DBAPIError, StatementError
    if isinstance(exc, DataError):
        return True
    if isinstance(exc, DBAPIError):
        return str(getattr(exc.orig, "sqlstate", None) or "")[:2] in ("22", "54")
    if isinstance(exc, StatementError):                       # (a parameter that isn't even a uuid, say)
        return isinstance(exc.orig, (ValueError, TypeError, AttributeError, OverflowError))
    return isinstance(exc, UnicodeEncodeError)                # (half an emoji in a JSON string)


def _public_failure(exc: Exception) -> str:
    """A sentence safe to show in the browser. Connection strings stay out of it."""
    if isinstance(exc, ValidationError):
        parts = []
        for err in exc.errors():
            loc = ".".join(str(x) for x in err.get("loc", ()))
            msg = err.get("msg", "invalid")
            parts.append(f"{loc}: {msg}" if loc else msg)
        return "Server configuration error. " + "; ".join(parts)
    text_value = _SECRET_IN_URL.sub("://***:***@", str(exc)).replace("\n", " ")
    return f"{type(exc).__name__}: {text_value[:400]}"


def _schema_state() -> dict:
    """Database migration vs the newest migration shipped with this code. Nothing on Vercel
    runs migrations (the Railway worker does, on deploy), so code can go live ahead of its
    schema; "behind" makes that visible instead of a mystery 500."""
    from pathlib import Path

    versions = Path(__file__).resolve().parents[1] / "migrations" / "versions"
    code = max((p.name.split("_", 1)[0] for p in versions.glob("[0-9][0-9][0-9][0-9]_*.py")), default=None)
    with db.session(system_context()) as s:
        current = s.scalar(text("SELECT version_num FROM alembic_version"))
    return {"db": current, "code": code, "behind": bool(code and current and current < code)}


def create_app() -> FastAPI:
    app = FastAPI(title="PublishPDF API", version="0.1.0")
    from starlette.middleware.gzip import GZipMiddleware
    app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)   # report previews are large HTML
    from app import view_log
    app.router.on_shutdown.append(view_log.flush)      # (this app serves /sites/... too)

    @app.exception_handler(report_routes.FieldError)
    async def field_failure(request: Request, exc: report_routes.FieldError):
        return JSONResponse({"detail": exc.detail, "field": exc.field}, status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def show_failure(request: Request, exc: Exception):
        if isinstance(exc, HTTPException):
            return await http_exception_handler(request, exc)
        if _bad_value(exc):
            logging.getLogger("app").warning("a value sent was refused (%s %s)", request.method, request.url.path, exc_info=exc)
            return JSONResponse({"detail": BAD_VALUE}, status_code=422)
        import uuid as _uuid
        ref = _uuid.uuid4().hex[:8]
        logging.getLogger("app").exception("request failed (ref %s)", ref)
        if _db_unreachable(exc):
            return JSONResponse({"detail": DB_DOWN}, status_code=503, headers={"Retry-After": "30"})
        from app.config import get_settings
        if get_settings().env == "development" or isinstance(exc, ValidationError):
            return JSONResponse({"detail": _public_failure(exc)}, status_code=500)
        # Production never shows exception text (it can carry SQL and schema details);
        # the reference finds the full traceback in the server log.
        return JSONResponse({"detail": f"Something went wrong on our side. Please try again in a moment. (Reference: {ref})"},
                            status_code=500)

    @app.middleware("http")
    async def csrf_and_headers(request: Request, call_next):
        # Session auth is a cookie, so every state-changing request must carry a custom
        # header. Browsers won't send one cross-site without a CORS preflight, which
        # this API never grants.
        # Razorpay's webhook carries no cookie and is checked by its own signature instead.
        if request.method in UNSAFE_METHODS and request.url.path.startswith("/api/") \
                and request.url.path != settings_routes.WEBHOOK_PATH \
                and request.headers.get(CSRF_HEADER) != "1":
            return JSONResponse({"detail": "Missing CSRF header."}, status_code=403)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.get("/healthz")
    def healthz() -> dict:
        import time
        with db.session(system_context()) as s:
            s.execute(text("SELECT 1"))
            t0 = time.perf_counter()
            s.execute(text("SELECT 1"))
            db_ms = round((time.perf_counter() - t0) * 1000)   # one round trip, API host -> database
        from app import storage
        import os
        from app.config import get_settings
        from app import jobs
        try:
            queue = jobs.queue_health()
        except Exception:  # noqa: BLE001 - the queue report must never take the health check down
            logging.getLogger("app").exception("queue health failed")
            queue = None
        # Stays HTTP 200 when the queue is stalled: the API itself is up, and Railway's
        # deploy health check uses this route. Monitors should alert on "status".
        try:
            schema = _schema_state()
        except Exception:  # noqa: BLE001
            logging.getLogger("app").exception("schema state failed")
            schema = None
        status = "degraded" if (queue and queue["stalled"]) or (schema and schema["behind"]) else "ok"
        # Deployment facts for diagnosing a host's setup: names and yes/no only, never values.
        return {"status": status, "schema": schema, "db_roundtrip_ms": db_ms, "region": os.environ.get("VERCEL_REGION"),
                "queue": queue, "storage": storage.backend_kind(),
                "blob_token": bool(get_settings().blob_read_write_token),
                "blob_store_id": bool(os.environ.get("BLOB_STORE_ID")),       # a store connected via OIDC only
                "storage_backend_setting": get_settings().storage_backend or None,
                "commit": (os.environ.get("VERCEL_GIT_COMMIT_SHA") or "")[:7] or None,
                "vercel_env": os.environ.get("VERCEL_ENV")}

    @app.get("/healthz/alert")
    def healthz_alert() -> Response:
        """For an outside uptime monitor (UptimeRobot, Better Stack…), which only looks at the HTTP
        status: 200 when all is well, 503 with the reason when people would notice something wrong
        (no PDF worker running, the queue stuck, uploads waiting too long, the database schema
        behind). /healthz itself stays 200 for the host's deploy check."""
        from app import jobs
        from app.config import get_settings
        problems: list[str] = []
        try:
            with db.session(system_context()) as s:
                s.execute(text("SELECT 1"))
        except Exception:  # noqa: BLE001
            return Response("database unreachable\n", status_code=503, media_type="text/plain")
        try:
            q = jobs.queue_health()
        except Exception:  # noqa: BLE001
            q = None
            problems.append("queue health unknown")
        if q:
            wait = get_settings().alert_queue_wait_minutes * 60
            if not q.get("workers_alive"):
                problems.append("no PDF worker is running")
            if q.get("stalled"):
                problems.append("the job queue is stalled")
            if wait > 0 and (q.get("oldest_queued_seconds") or 0) > wait:
                problems.append(f"an upload has waited {round(q['oldest_queued_seconds'] / 60)} min to start")
        try:
            if (_schema_state() or {}).get("behind"):
                problems.append("database migrations not applied")
        except Exception:  # noqa: BLE001
            pass
        if problems:
            return Response("; ".join(problems) + "\n", status_code=503, media_type="text/plain",
                            headers={"Cache-Control": "no-store"})
        return Response("ok\n", media_type="text/plain", headers={"Cache-Control": "no-store"})

    @app.get("/api/schema/report.schema.json")
    def report_json_schema() -> Response:
        """The published JSON Schema for report documents (brief §4.3)."""
        from app.extraction.jsonschema_check import SCHEMA_PATH
        return Response(SCHEMA_PATH.read_text(), media_type="application/schema+json")

    # The platform domain's own robots.txt and sitemap index (the dashboard domain forwards
    # /robots.txt and /sitemap.xml here, frontend/vercel.json): app.search.
    @app.get("/platform/robots.txt", include_in_schema=False)
    def platform_robots() -> Response:
        from app import search
        return Response(search.platform_robots_txt(), media_type="text/plain; charset=utf-8",
                        headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/platform/sitemap.xml", include_in_schema=False)
    def platform_sitemap() -> Response:
        from app import search
        return Response(search.platform_sitemap_xml(), media_type="application/xml",
                        headers={"Cache-Control": "public, max-age=3600"})

    # Preview sites by path (<platform>/sites/<slug>/...): the hosted platform has no
    # preview hosts or separate site server, so the API serves them too.
    @app.api_route("/sites/{slug}", methods=["GET", "HEAD"], include_in_schema=False)
    def site_root(slug: str, request: Request) -> Response:
        from fastapi.responses import RedirectResponse
        query = f"?{request.url.query}" if request.url.query else ""
        return RedirectResponse(f"/sites/{slug}/{query}", status_code=301)

    @app.api_route("/sites/{slug}/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    def site_page(slug: str, path: str, request: Request) -> Response:
        from app import public
        return public.serve_by_path(slug, path, request)

    app.include_router(auth_routes.router)
    app.include_router(tenant_routes.router)
    app.include_router(report_routes.router)
    app.include_router(settings_routes.router)
    app.include_router(settings_routes.webhook_router)
    app.include_router(billing_routes.router)
    app.include_router(admin_routes.router)
    return app


app = create_app()
