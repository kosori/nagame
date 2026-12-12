"""FastAPI factory. Construction never connects to the DB (see export_openapi)."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi import FastAPI, HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from nagame.auth_api import router as auth_router
from nagame.config import Settings
from nagame.imports_api import router as imports_router
from nagame.jobs_api import router as jobs_router
from nagame.search_api import router as search_router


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
    path.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path, prefix=".readyz-", delete=True):
        pass


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. No DB connection, no engine at import or startup."""
    resolved = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        yield

    app = FastAPI(title="nagame", lifespan=lifespan, docs_url=None)
    app.state.settings = resolved
    # Engine/sessionmaker creation never connects (no-DB export stays valid).
    engine: Engine = create_engine(resolved.database_url)
    app.state.engine = engine
    app.state.session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    app.include_router(auth_router)
    app.include_router(jobs_router)
    app.include_router(imports_router)
    app.include_router(search_router)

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

    return app


app = create_app()
