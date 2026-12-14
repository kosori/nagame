"""Imports HTTP adapter (#10): web upload, URL import, zip import.

Thin over the imports service: Owner session (with CSRF) or an `add`/`write`
Bearer token may submit; every path lands through the shared ingest
pipeline. URL failures collapse to one generic detail (no SSRF oracle);
disk refusals are 507s; size-cap breaches are 413s with staging cleaned.
"""

import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.engine import Engine

from nagame import auth_service
from nagame.auth_api import Principal, require_csrf_token, require_token_scope
from nagame.deps import lock_http_error
from nagame.imports import (
    DiskCriticalError,
    DiskInsufficientError,
    UploadTooLargeError,
    UrlImportError,
    UrlLimits,
    ZipImportError,
    ZipLimits,
    ensure_fits_in_free,
    import_from_url,
    import_upload,
    import_zip,
    stream_to_staging,
)
from nagame.ingest import find_item_by_sha256
from nagame.store import LockReentryError, LockTimeoutError

router = APIRouter(prefix="/imports", tags=["imports"])


class UrlImportRequest(BaseModel):
    """URL import submission (SSRF-validated server-side, never client-trusted)."""

    url: str = Field(min_length=1, max_length=8192)
    folder: str | None = None


class DuplicateCheckRequest(BaseModel):
    """Duplicate-check submission: one SHA-256 hex digest (64 chars)."""

    model_config = ConfigDict(extra="forbid")

    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")


class DuplicateCheckResponse(BaseModel):
    """Exists always; `item_id` only for write/session callers (#23).

    Add-only tokens receive `{exists}` alone — never the item id — so the
    endpoint cannot be used to enumerate library Items by hash.
    """

    exists: bool
    item_id: str | None = None


class ImportResponse(BaseModel):
    """Ingest summary returned by every imports endpoint."""

    batch_id: str
    new_items: int
    duplicates: list[str]
    errors: list[dict]
    folders_created: int
    items: list[dict]
    disk_level: str


def _engine(request: Request) -> Engine:
    """Engine bound at app creation (creating it never connects)."""
    engine = getattr(request.app.state, "engine", None)
    if engine is None:
        engine = request.app.state.session_factory().get_bind()
    return engine  # type: ignore[no-any-return]


def _library(request: Request) -> Path:
    """Configured library root for this app."""
    return Path(request.app.state.settings.library_path)


def _zip_limits(request: Request) -> ZipLimits:
    """Zip quotas from settings."""
    settings = request.app.state.settings
    return ZipLimits(
        max_uncompressed_bytes=settings.zip_max_uncompressed_bytes,
        max_entries=settings.zip_max_entries,
        max_ratio=settings.zip_max_ratio,
    )


def _upload_chunks(upload: UploadFile) -> Iterator[bytes]:
    """Stream the multipart spool in 1 MiB blocks (never held whole in RAM)."""
    while True:
        chunk = upload.file.read(1024 * 1024)
        if not chunk:
            return
        yield chunk


def _declared_content_length(request: Request) -> int | None:
    """Parsed Content-Length when present/valid (chunked bodies declare none)."""
    raw = request.headers.get("content-length")
    if raw is None:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value >= 0 else None


def _disk_error(exc: Exception) -> HTTPException:
    """Map disk refusals to 507 with a generic detail."""
    if isinstance(exc, DiskCriticalError):
        return HTTPException(status_code=507, detail="disk_critical")
    return HTTPException(status_code=507, detail="insufficient_disk_space")


def _privileged(principal: Principal) -> bool:
    """True for session/write/read-capable callers (duplicate oracle gate)."""
    return principal.scope is None or auth_service.scope_satisfies(principal.scope, "read")


def _response(payload: dict, principal: Principal) -> ImportResponse:
    """ImportResponse with duplicate item_ids omitted for add-only callers."""
    if not _privileged(principal):
        for entry in payload.get("items", []):
            if isinstance(entry, dict) and entry.get("outcome") == "duplicate":
                entry.pop("item_id", None)
    return ImportResponse(**payload)


def _run_upload(
    request: Request, upload: UploadFile, folder: str | None, principal: Principal
) -> ImportResponse:
    """Execute one web upload through the service; map refusals."""
    settings = request.app.state.settings
    try:
        outcome = import_upload(
            _upload_chunks(upload),
            upload.filename or "upload",
            _library(request),
            _engine(request),
            max_bytes=settings.upload_max_bytes,
            folder=folder,
            declared_bytes=_declared_content_length(request),
        )
    except UploadTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="too_large"
        ) from exc
    except (DiskCriticalError, DiskInsufficientError) as exc:
        raise _disk_error(exc) from exc
    except (LockReentryError, LockTimeoutError) as exc:
        lock = lock_http_error(exc)
        assert lock is not None
        raise lock from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid_folder") from exc
    return _response(outcome.to_dict(), principal)


@router.post("/duplicate-check", response_model=DuplicateCheckResponse)
def duplicate_check(
    body: DuplicateCheckRequest,
    request: Request,
    principal: Annotated[Principal, Depends(require_token_scope("add"))],
) -> JSONResponse:
    """Exact-hash duplicate probe, gated on the `add` capability (#23).

    Add-only tokens see `{exists}` only; write/session callers also see
    `item_id` (null on miss). Trashed Items count as existing. Malformed
    hashes never reach here (64-hex pattern -> 422). Read-only POST like
    search: session cookie needs no CSRF double-submit.
    """
    found = find_item_by_sha256(_engine(request), body.sha256.lower())
    privileged = principal.scope is None or auth_service.scope_satisfies(principal.scope, "read")
    if privileged:
        payload: dict[str, object] = {
            "exists": found is not None,
            "item_id": str(found["id"]) if found is not None else None,
        }
    else:
        payload = {"exists": found is not None}
    return JSONResponse(content=payload)


@router.post("/upload", response_model=ImportResponse, status_code=status.HTTP_201_CREATED)
def upload_file(
    request: Request,
    file: Annotated[UploadFile, File()],
    principal: Annotated[Principal, Depends(require_token_scope("add"))],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
    folder: Annotated[str | None, Form()] = None,
) -> ImportResponse:
    """Single-file web upload (1 GiB cap, streamed). Owner session or add/write token."""
    try:
        return _run_upload(request, file, folder, principal)
    finally:
        file.file.close()


@router.post("/url", response_model=ImportResponse, status_code=status.HTTP_201_CREATED)
def import_url(
    body: UrlImportRequest,
    request: Request,
    _principal: Annotated[Principal, Depends(require_token_scope("add"))],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
) -> ImportResponse:
    """SSRF-guarded URL import. All fetch failures are one generic 400."""
    settings = request.app.state.settings
    try:
        outcome = import_from_url(
            body.url,
            _library(request),
            _engine(request),
            limits=UrlLimits(max_bytes=settings.url_max_bytes),
            resolver=getattr(request.app.state, "url_resolver", None),
            transport=getattr(request.app.state, "url_transport", None),
            folder=body.folder,
        )
    except UrlImportError as exc:
        raise HTTPException(status_code=400, detail="url_import_failed") from exc
    except (DiskCriticalError, DiskInsufficientError) as exc:
        raise _disk_error(exc) from exc
    except (LockReentryError, LockTimeoutError) as exc:
        lock = lock_http_error(exc)
        assert lock is not None
        raise lock from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid_folder") from exc
    return ImportResponse(**outcome.to_dict())


@router.post("/zip", response_model=ImportResponse, status_code=status.HTTP_201_CREATED)
def upload_zip(
    request: Request,
    file: Annotated[UploadFile, File()],
    principal: Annotated[Principal, Depends(require_token_scope("add"))],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
    folder: Annotated[str | None, Form()] = None,
) -> ImportResponse:
    """Zip upload: streamed to staging under the upload cap, quota-extracted."""
    settings = request.app.state.settings
    library = _library(request)
    staged = None
    work_dir: Path | None = None
    try:
        # Pre-staging capacity preflight (#33): the multipart body lands in
        # staging next, so its declared length (when present) is projected
        # before a single staging byte is written. import_zip re-checks the
        # declared uncompressed size before extraction.
        try:
            # Fit-only: the multipart spool already landed on the library
            # filesystem before this handler ran, so its bytes are already
            # in the usage snapshot — projecting them again double-counts.
            ensure_fits_in_free(library, _declared_content_length(request) or 0)
        except (DiskCriticalError, DiskInsufficientError) as exc:
            raise _disk_error(exc) from exc
        staged = stream_to_staging(
            _upload_chunks(file),
            library / "staging",
            file.filename or "archive.zip",
            max_bytes=settings.upload_max_bytes,
        )
        work_dir = staged.path.parent.parent
        outcome = import_zip(
            staged.path,
            library,
            _engine(request),
            limits=_zip_limits(request),
            folder=folder,
            zip_name=staged.filename,
        )
    except UploadTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="too_large"
        ) from exc
    except ZipImportError as exc:
        raise HTTPException(status_code=422, detail="zip_import_rejected") from exc
    except (DiskCriticalError, DiskInsufficientError) as exc:
        raise _disk_error(exc) from exc
    except (LockReentryError, LockTimeoutError) as exc:
        lock = lock_http_error(exc)
        assert lock is not None
        raise lock from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid_folder") from exc
    finally:
        if work_dir is not None:
            shutil.rmtree(work_dir, ignore_errors=True)
        file.file.close()
    return _response(outcome.to_dict(), principal)
