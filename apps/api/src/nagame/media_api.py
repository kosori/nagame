"""Media HTTP adapter (#11): auth-checked derivative serving for the SPA.

Derivatives are code-defined per-Item files (ticket #8): the URL names a
derivative, never a path, so traversal is impossible by construction.
Serving requires read scope (Owner session cookie over GET, or a `read`
Bearer token); unauthenticated requests get 401. Responses carry
`private, max-age=31536000, immutable` (content is addressed by the
Item's SHA-256, so a given derivative never changes), `nosniff`, and an
ETag carrying that hash. Sanitized SVGs additionally carry the CSP
sandbox from #8 — they are only ever loaded via `<img>`, never inlined.
The single-Item ORIGINAL download is ticket #12 and is not served here.
"""

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse
from sqlalchemy import Engine, select

from nagame.auth_api import Principal, require_token_scope
from nagame.preview import svg_serve_headers
from nagame.store import item_dir_for
from nagame.tables import items

# derivative name -> (file inside the per-Item dir, content type)
DERIVATIVES: dict[str, tuple[str, str]] = {
    "thumb256": ("thumb256.webp", "image/webp"),
    "thumb512": ("thumb512.webp", "image/webp"),
    "thumb1024": ("thumb1024.webp", "image/webp"),
    "preview": ("preview.webp", "image/webp"),
    "poster": ("poster.webp", "image/webp"),
    "sprite": ("sprite.webp", "image/webp"),
    "svg": ("sanitized.svg", "image/svg+xml"),
}

CACHE_CONTROL = "private, max-age=31536000, immutable"


def derivative_info(derivative: str) -> tuple[str, str]:
    """(filename, content type) for a derivative name; ValueError if unknown."""
    info = DERIVATIVES.get(derivative)
    if info is None:
        raise ValueError(f"unknown derivative: {derivative!r}")
    return info


def resolve_derivative_path(library: Path, sha256: str, item_id: str, derivative: str) -> Path:
    """On-disk path for one derivative inside its per-Item dir (allowlisted)."""
    filename, _ = derivative_info(derivative)
    item_dir = item_dir_for(library, sha256, item_id).resolve()
    path = (item_dir / filename).resolve()
    if not path.is_relative_to(item_dir):
        raise ValueError(f"unknown derivative: {derivative!r}")
    return path


def media_headers(sha256: str, derivative: str) -> dict[str, str]:
    """Cache/security headers for a derivative response (immutable by hash)."""
    _filename, content_type = derivative_info(derivative)
    headers = {
        "Cache-Control": CACHE_CONTROL,
        "X-Content-Type-Options": "nosniff",
        "ETag": f'"{sha256}-{derivative}"',
    }
    if content_type == "image/svg+xml":
        headers.update(svg_serve_headers())
    return headers


def get_engine(request: Request) -> Engine:
    """Engine bound to the app sessionmaker (service layer takes Engines)."""
    factory = request.app.state.session_factory
    with factory() as session:
        bind = session.get_bind()
    assert isinstance(bind, Engine)
    return bind


EngineDep = Annotated[Engine, Depends(get_engine)]


router = APIRouter(tags=["media"])


@router.get("/media/items/{item_id}/{derivative}")
def serve_derivative(
    item_id: str,
    derivative: str,
    request: Request,
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("read"))],
) -> FileResponse:
    """Serve one derivative file for a live (non-trashed) Item by id + tier."""
    try:
        _filename, content_type = derivative_info(derivative)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="derivative_not_found"
        ) from exc
    library = Path(request.app.state.settings.library_path)
    with engine.connect() as conn:
        row = conn.execute(
            select(items.c.sha256).where(items.c.id == item_id, items.c.deleted_at.is_(None))
        ).first()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="item_not_found")
    sha256 = str(row.sha256)
    path = resolve_derivative_path(library, sha256, item_id, derivative)
    if not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="derivative_not_found")
    return FileResponse(path, media_type=content_type, headers=media_headers(sha256, derivative))
