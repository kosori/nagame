"""Shared FastAPI dependencies: the one engine definition for all routers.

The engine is bound at app creation (`app.state.engine`, the same engine
behind `app.state.session_factory`); service layers take Engines, so every
router depends on this single `get_engine` instead of re-deriving a bind.
"""

from pathlib import Path
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.engine import Engine

from nagame.imports import DiskCriticalError, ensure_disk_capacity
from nagame.store import LockReentryError, LockTimeoutError


def get_engine(request: Request) -> Engine:
    """Engine bound at app creation (claim transactions need their own)."""
    engine: Engine = request.app.state.engine
    return engine


EngineDep = Annotated[Engine, Depends(get_engine)]


def lock_http_error(exc: Exception) -> HTTPException | None:
    """Shared lock mapper: reentry 409 / timeout 503, else None."""
    if isinstance(exc, LockReentryError):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "lock_conflict", "message": str(exc)},
        )
    if isinstance(exc, LockTimeoutError):
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "lock_timeout", "message": str(exc)},
        )
    return None


def ensure_disk_not_critical(library: Path) -> None:
    """Refuse a metadata write at critical disk usage with 507 (P5).

    Reads are unaffected; only write endpoints call this. Uses the #10
    guardrail (`ensure_disk_capacity` at >=85%): a metadata write must
    never land silently on a critical disk.
    """
    try:
        ensure_disk_capacity(Path(library))
    except DiskCriticalError as exc:
        raise HTTPException(
            status_code=status.HTTP_507_INSUFFICIENT_STORAGE,
            detail={"code": "disk_critical", "message": str(exc)},
        ) from exc
