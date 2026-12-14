"""FastAPI factory. Construction never connects to the DB (see export_openapi)."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from starlette.types import ASGIApp, Receive, Scope, Send

from nagame import auth_service
from nagame.auth_api import Principal, get_current_principal
from nagame.auth_api import router as auth_router
from nagame.config import Settings
from nagame.imports import disk_status
from nagame.imports_api import router as imports_router
from nagame.items_api import router as items_router
from nagame.jobs_api import router as jobs_router
from nagame.logging_config import RequestIdMiddleware, configure_logging
from nagame.media_api import router as media_router
from nagame.search_api import router as search_router
from nagame.store import ensure_library_dirs
from nagame.trash_api import router as trash_router

UPLOAD_OVERHEAD_BYTES = 1024 * 1024  # multipart framing allowance above the file cap
_UPLOAD_PATHS = frozenset({"/imports/upload", "/imports/zip"})


class UploadSizeCapMiddleware:
    """Header-only spool guard (#33): reject oversized declared uploads pre-parse.

    Pure ASGI, reads only the Content-Length header, never the body: a POST
    to /imports/upload|zip whose declared length exceeds the cap (+1MiB
    multipart overhead) gets 413 without the inner app — or the multipart
    spool — ever running. Chunked bodies declare no length and pass
    through; the service streaming cap remains the backstop there.
    Stack order: added in create_app below; #40's logging middleware, added
    after it, wraps outside this guard — order-independent by design since
    this guard touches headers only and never consumes the stream.
    """

    def __init__(self, app: ASGIApp, max_content_length: int) -> None:
        """Bind the inner app and the declared-length ceiling (cap + overhead)."""
        self.app = app
        self.max_content_length = max_content_length

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """413 oversized declared uploads on the two upload paths; else pass through."""
        is_upload = (
            scope.get("type") == "http"
            and scope.get("method") == "POST"
            and scope.get("path") in _UPLOAD_PATHS
        )
        if is_upload:
            declared: str | None = None
            for key, value in scope.get("headers", []):
                if key.lower() == b"content-length":
                    declared = value.decode("latin-1")
                    break
            if declared is not None:
                try:
                    too_big = int(declared) > self.max_content_length
                except ValueError:
                    too_big = False
                if too_big:
                    response = JSONResponse({"detail": "too_large"}, status_code=413)
                    await response(scope, receive, send)
                    return
        await self.app(scope, receive, send)


def check_database(settings: Settings) -> None:
    """Raise unless a SELECT 1 succeeds against the configured database."""
    engine: Engine = create_engine(settings.database_url, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    finally:
        engine.dispose()


def check_library_writable(settings: Settings) -> None:
    """Raise unless the library path exists (created if needed) and accepts a temp file."""
    path = Path(settings.library_path)
    ensure_library_dirs(path)
    with NamedTemporaryFile(dir=path, prefix=".readyz-", delete=True):
        pass


_ENGINES: dict[str, Engine] = {}


def _shared_engine(database_url: str) -> Engine:
    """One pooled engine per database URL per process.

    Test suites build many apps (TestClient per test module); without
    sharing, each app's pool strands up to ~15 connections and the
    suite exhausts Postgres max_connections mid-run. Production
    creates one app, so sharing is a no-op there.
    """
    engine = _ENGINES.get(database_url)
    if engine is None:
        engine = create_engine(database_url)
        _ENGINES[database_url] = engine
    return engine


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. No DB connection, no engine at import or startup."""
    resolved = settings if settings is not None else Settings()
    configure_logging(resolved.log_level)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        # Re-run after uvicorn applies its own log config at server startup,
        # so uvicorn/uvicorn.error stay on the root JSON handler (#40).
        configure_logging(resolved.log_level)
        # Startup: ensure library dirs incl. the .tmp multipart spool on
        # the library volume exist before the first request (fresh volume).
        ensure_library_dirs(Path(resolved.library_path))
        yield

    app = FastAPI(title="nagame", lifespan=lifespan, docs_url=None)
    app.state.settings = resolved
    # Engine/sessionmaker creation never connects (no-DB export stays valid).
    engine: Engine = _shared_engine(resolved.database_url)
    app.state.engine = engine
    app.state.session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    app.include_router(auth_router)
    app.include_router(jobs_router)
    app.include_router(imports_router)
    app.include_router(search_router)
    app.include_router(items_router)
    app.include_router(media_router)
    app.include_router(trash_router)
    # Header-only spool guard (#33) — OUTSIDE the routers, before any body
    # parse. #40 logging middleware added after this line wraps outside it.
    app.add_middleware(
        UploadSizeCapMiddleware,
        max_content_length=resolved.upload_max_bytes + UPLOAD_OVERHEAD_BYTES,
    )
    # #40 request-id/access logging, added after the cap so it wraps OUTSIDE
    # it (Starlette: last added = outermost). Order-independent by design —
    # both touch headers only, neither consumes the body stream.
    app.add_middleware(RequestIdMiddleware)

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    def readyz() -> dict[str, str]:
        try:
            check_database(resolved)
            check_library_writable(resolved)
        except Exception as exc:
            raise HTTPException(status_code=503, detail={"status": "not_ready"}) from exc
        return {"status": "ready", "db": "ok", "library": "ok"}

    def _optional_read_principal(request: Request) -> Principal | None:
        """Read-scoped principal when credentials resolve, else None (P6).

        Unauthenticated/unknown credentials degrade to the coarse
        `{level}`-only diskz body instead of 401: alerting pollers keep
        working without leaking byte detail. Any DB failure also degrades
        to coarse (diskz must answer when everything else is down).
        """
        try:
            with resolved_session_factory()() as db:
                principal = get_current_principal(request, db)
        except Exception:  # noqa: BLE001 - coarse fallback is the contract
            return None
        if principal.scope is not None and not auth_service.scope_satisfies(
            principal.scope, "read"
        ):
            return None
        return principal

    def resolved_session_factory() -> sessionmaker[Session]:
        """App-bound sessionmaker (same factory auth routes use)."""
        return app.state.session_factory

    @app.get("/diskz", include_in_schema=False)
    def diskz(
        principal: Annotated[Principal | None, Depends(_optional_read_principal)],
    ) -> dict[str, object]:
        """Disk guardrail snapshot for alerting (75% warn / 85% critical, per #10).

        Full byte detail requires read scope (Owner session or a token
        covering read); unauthenticated callers get only `{level}` (P6).
        `critical` answers 503 either way so a plain poller alerts.
        """
        status = disk_status(Path(resolved.library_path))
        if principal is None:
            body: dict[str, object] = {"level": status.level}
        else:
            body = {
                "level": status.level,
                "used_percent": status.used_percent,
                "free_bytes": status.free_bytes,
                "total_bytes": status.total_bytes,
            }
        if status.level == "critical":
            raise HTTPException(status_code=503, detail=body)
        return body

    return app


app = create_app()
