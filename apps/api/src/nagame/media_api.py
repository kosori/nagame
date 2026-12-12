"""Media HTTP adapter (#11): auth-checked derivative serving for the SPA.

Derivatives are code-defined per-Item files (ticket #8): the URL names a
derivative, never a path, so traversal is impossible by construction.
Serving requires read scope (Owner session cookie over GET, or a `read`
Bearer token); unauthenticated requests get 401. Responses carry
`private, max-age=31536000, immutable` (content is addressed by the
Item's SHA-256, so a given derivative never changes), `nosniff`, and an
ETag carrying that hash. Sanitized SVGs additionally carry the CSP
sandbox from #8 — they are only ever loaded via `<img>`, never inlined.
The single-Item ORIGINAL (#12) is served by `serve_original` below: the
byte-identical file with its sniffed content type, `nosniff`, and
single-range support (206) so `<video>` can play the original with no
transcoding; `?download=1` forces an attachment disposition.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import Engine, select

from nagame.auth_api import Principal, require_token_scope
from nagame.preview import svg_serve_headers
from nagame.store import item_dir_for, read_header, sniff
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


class RangeNotSatisfiable(ValueError):
    """A byte range that cannot be satisfied against the file size (416)."""


def parse_byte_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Parse a single-range `Range: bytes=...` header to inclusive (start, end).

    Returns None when the header is absent or not a byte range (caller
    serves the full body); raises RangeNotSatisfiable for ranges that
    cannot be satisfied (start past EOF, reversed, zero suffix). Multi-range
    headers use only the first spec — browsers playing `<video>` send one.
    """
    if not header or not header.startswith("bytes=") or size <= 0:
        return None
    spec = header[len("bytes=") :].split(",", 1)[0].strip()
    start_text, separator, end_text = spec.partition("-")
    if not separator:
        return None
    if start_text == "":
        suffix = int(end_text) if end_text.isdigit() else 0
        if suffix <= 0:
            raise RangeNotSatisfiable(f"unsatisfiable range: {header!r}")
        return (max(0, size - suffix), size - 1)
    if not start_text.isdigit():
        return None
    start = int(start_text)
    end = int(end_text) if end_text.isdigit() else size - 1
    if start >= size or end < start:
        raise RangeNotSatisfiable(f"unsatisfiable range: {header!r}")
    return (start, min(end, size - 1))


def resolve_original_path(library: Path, sha256: str, item_id: str) -> Path | None:
    """On-disk original.<ext> path inside its per-Item dir, or None if missing."""
    item_dir = item_dir_for(library, sha256, item_id).resolve()
    originals = sorted(item_dir.glob("original.*"))
    for path in originals:
        resolved = path.resolve()
        if resolved.is_file() and resolved.is_relative_to(item_dir):
            return resolved
    return None


def sniffed_content_type(path: Path, fallback: str) -> str:
    """Content type sniffed from the original's magic bytes (stored mime fallback)."""
    try:
        sniffed = sniff(read_header(path))
    except OSError:
        return fallback
    return fallback if sniffed.mime == "application/octet-stream" else sniffed.mime


def _file_slice(path: Path, start: int, length: int) -> Iterator[bytes]:
    """Yield one byte range of a file in 64KiB chunks."""
    with path.open("rb") as handle:
        handle.seek(start)
        remaining = length
        while remaining > 0:
            chunk = handle.read(min(64 * 1024, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


router = APIRouter(tags=["media"])


@router.get("/media/items/{item_id}/original")
def serve_original(
    item_id: str,
    request: Request,
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("read"))],
    download: Annotated[bool, Query()] = False,
) -> StreamingResponse:
    """Serve the byte-identical original: sniffed type, nosniff, range-capable.

    Read scope (Owner-session cookie or `read` Bearer). Inline by default
    (video playback / animated GIF); `?download=1` forces attachment with
    the submitted filename. Registered before the derivative route so
    `original` never resolves as a derivative name.
    """
    library = Path(request.app.state.settings.library_path)
    with engine.connect() as conn:
        row = (
            conn.execute(
                select(items.c.sha256, items.c.mime, items.c.submitted_filename).where(
                    items.c.id == item_id, items.c.deleted_at.is_(None)
                )
            )
            .mappings()
            .first()
        )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="item_not_found")
    sha256 = str(row["sha256"])
    path = resolve_original_path(library, sha256, item_id)
    if path is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="original_not_found")
    size = path.stat().st_size
    content_type = sniffed_content_type(path, str(row["mime"]))
    headers: dict[str, str] = {
        "Cache-Control": CACHE_CONTROL,
        "X-Content-Type-Options": "nosniff",
        "ETag": f'"{sha256}-original"',
        "Accept-Ranges": "bytes",
    }
    if content_type == "image/svg+xml":
        headers.update(svg_serve_headers())
    if download:
        filename = str(row["submitted_filename"]) or path.name
        safe = filename.replace('"', "").replace("\\", "")
        headers["Content-Disposition"] = (
            f"attachment; filename=\"{safe}\"; filename*=UTF-8''{quote(safe)}"
        )
    try:
        byte_range = parse_byte_range(request.headers.get("range"), size)
    except RangeNotSatisfiable as exc:
        raise HTTPException(
            status_code=status.HTTP_416_RANGE_NOT_SATISFIABLE,
            detail="range_not_satisfiable",
            headers={"Content-Range": f"bytes */{size}"},
        ) from exc
    if byte_range is None:
        start, length, status_code = 0, size, status.HTTP_200_OK
    else:
        start, end = byte_range
        length = end - start + 1
        status_code = status.HTTP_206_PARTIAL_CONTENT
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    headers["Content-Length"] = str(length)
    return StreamingResponse(
        _file_slice(path, start, length),
        status_code=status_code,
        media_type=content_type,
        headers=headers,
    )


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
