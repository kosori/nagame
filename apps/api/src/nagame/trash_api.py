"""Trash HTTP adapter (#13): trash/restore, Trash view data, empty-trash, hard delete.

Thin REST adapter over `nagame.trash` (the single trash service path).
Auth follows the auth seam: trash/restore/list/preview are write/read
scope (session callers need the CSRF double-submit for mutations; Bearer
mutations are CSRF-exempt). Empty-trash and hard delete are
Owner-session-only — never any API token, including write scope — and
empty-trash additionally requires the exact typed confirmation
`{"confirm": "empty"}` (422 otherwise, nothing purged).
"""

import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine, select

from nagame import search as search_service
from nagame import trash as trash_service
from nagame.auth_api import (
    Principal,
    require_csrf_token,
    require_owner_session,
    require_token_scope,
)
from nagame.deps import EngineDep, ensure_disk_not_critical, lock_http_error
from nagame.search import SearchNotFoundError, SearchValidationError
from nagame.search_api import (
    FacetsResponse,
    ItemResponse,
    _facets_response,
    _item_response,
)
from nagame.search_api import _http_error as _search_http_error
from nagame.store import LockReentryError, LockTimeoutError
from nagame.tables import items as items_table
from nagame.trash import TrashError, TrashNotFoundError

TrashSortName = Literal["deleted_desc", "deleted_asc", "title_asc", "title_desc"]


def _library_path(request: Request) -> Path:
    """Configured library root (per-Item files live there)."""
    return Path(request.app.state.settings.library_path)


def _trash_http_error(exc: Exception) -> HTTPException:
    """Map trash errors: not-found 404, locks 409/503."""
    lock = lock_http_error(exc)
    if lock is not None:
        return lock
    if isinstance(exc, TrashNotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": str(exc)},
        )
    if isinstance(exc, TrashError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "validation_error", "message": str(exc)},
        )
    raise exc


def _days_remaining(deleted_at: datetime, now: datetime) -> int:
    """Whole days until purge (ceil of the remainder, 0 once eligible)."""
    remaining = trash_service.purge_at_for(deleted_at) - now
    if remaining.total_seconds() <= 0:
        return 0
    return math.ceil(remaining.total_seconds() / 86400)


class TrashItemResponse(ItemResponse):
    """One trashed Item plus its purge countdown."""

    days_remaining: int
    purge_at: datetime


class TrashListResponse(BaseModel):
    """GET /trash page: trashed Items (oldest first) + total."""

    model_config = ConfigDict(extra="forbid")

    items: list[TrashItemResponse]
    total: int
    limit: int
    offset: int


class TrashSearchRequest(BaseModel):
    """POST /trash/search body: canonical AST + trash sort + offset page."""

    model_config = ConfigDict(extra="forbid")

    query: dict[str, Any]
    limit: int = Field(default=50, ge=1, le=500)
    offset: int = Field(default=0, ge=0)
    sort: TrashSortName = "deleted_desc"


class TrashFacetsRequest(BaseModel):
    """POST /trash/facets body."""

    model_config = ConfigDict(extra="forbid")

    query: dict[str, Any]


class TrashSearchResponse(BaseModel):
    """POST /trash/search page: trashed Items + filtered total."""

    model_config = ConfigDict(extra="forbid")

    items: list[TrashItemResponse]
    total: int
    limit: int
    offset: int


class TrashPreviewResponse(BaseModel):
    """Dry-run counts before manual empty-trash (total vs 30d-eligible)."""

    model_config = ConfigDict(extra="forbid")

    trashed_count: int
    trashed_bytes: int
    eligible_count: int
    eligible_bytes: int


class BulkTrashRequest(BaseModel):
    """POST /items/bulk-trash body: Items to soft-delete."""

    model_config = ConfigDict(extra="forbid")

    item_ids: list[str] = Field(min_length=1, max_length=1000)


class BulkTrashResponse(BaseModel):
    """POST /items/bulk-trash result (already-trashed ids included, no-op)."""

    model_config = ConfigDict(extra="forbid")

    item_ids: list[str]
    count: int


class EmptyTrashRequest(BaseModel):
    """POST /trash/empty body: `confirm` must be exactly "empty" (typed confirm)."""

    model_config = ConfigDict(extra="forbid")

    confirm: str


class EmptyTrashResponse(BaseModel):
    """POST /trash/empty result: every trashed Item hard-deleted."""

    model_config = ConfigDict(extra="forbid")

    purged_count: int
    purged_item_ids: list[str]


def _trash_item_response(row: dict, now: datetime) -> TrashItemResponse:
    """Project a service item dict to a trashed-item response with countdown."""
    base = _item_response(row)
    deleted_at = row["deleted_at"]
    assert deleted_at is not None
    return TrashItemResponse(
        **base.model_dump(),
        days_remaining=_days_remaining(deleted_at, now),
        purge_at=trash_service.purge_at_for(deleted_at),
    )


def _trash_page_response(page: search_service.TrashPage, now: datetime) -> TrashSearchResponse:
    """Service trash page -> response (one purge boundary for every row)."""
    return TrashSearchResponse(
        items=[_trash_item_response(row, now) for row in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


def _require_existing(engine: Engine, item_ids: list[str]) -> None:
    """404 unless every id exists (live or trashed) — bulk ops apply whole."""
    with engine.connect() as conn:
        found = set(
            conn.execute(select(items_table.c.id).where(items_table.c.id.in_(item_ids))).scalars()
        )
    if set(item_ids) - found:
        missing = sorted(set(item_ids) - found)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": f"item not found: {missing[0]}"},
        )


router = APIRouter(tags=["trash"])


@router.post("/items/{item_id}/trash", response_model=ItemResponse)
def trash_item_endpoint(
    item_id: str,
    request: Request,
    engine: EngineDep,
    principal: Annotated[Principal, Depends(require_token_scope("write"))],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
) -> ItemResponse:
    """Soft-delete one Item (write scope). Already trashed: 200 no-op."""
    ensure_disk_not_critical(_library_path(request))
    try:
        updated = trash_service.trash_item(
            _library_path(request), engine, item_id, actor=str(principal.owner.id)
        )
    except (LockReentryError, LockTimeoutError, TrashError) as exc:  # noqa: B904 - mapped below
        raise _trash_http_error(exc) from exc
    return _item_response(updated)


@router.post("/items/{item_id}/restore", response_model=ItemResponse)
def restore_item_endpoint(
    item_id: str,
    request: Request,
    engine: EngineDep,
    principal: Annotated[Principal, Depends(require_token_scope("write"))],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
) -> ItemResponse:
    """Restore one trashed Item as-was (write scope). Live Item: 200 no-op."""
    ensure_disk_not_critical(_library_path(request))
    try:
        updated = trash_service.restore_item(
            _library_path(request), engine, item_id, actor=str(principal.owner.id)
        )
    except (LockReentryError, LockTimeoutError, TrashError) as exc:  # noqa: B904 - mapped below
        raise _trash_http_error(exc) from exc
    return _item_response(updated)


@router.post("/items/bulk-trash", response_model=BulkTrashResponse)
def bulk_trash_endpoint(
    body: BulkTrashRequest,
    request: Request,
    engine: EngineDep,
    principal: Annotated[Principal, Depends(require_token_scope("write"))],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
) -> BulkTrashResponse:
    """Soft-delete every Item (write scope; all-or-404 on unknown ids)."""
    item_ids = list(dict.fromkeys(body.item_ids))
    _require_existing(engine, item_ids)
    library = _library_path(request)
    ensure_disk_not_critical(library)
    actor = str(principal.owner.id)
    try:
        for item_id in item_ids:
            trash_service.trash_item(library, engine, item_id, actor=actor)
    except (LockReentryError, LockTimeoutError, TrashError) as exc:  # noqa: B904 - mapped below
        raise _trash_http_error(exc) from exc
    return BulkTrashResponse(item_ids=item_ids, count=len(item_ids))


@router.post("/trash/search", response_model=TrashSearchResponse)
def search_trash_endpoint(
    body: TrashSearchRequest,
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("read"))],
) -> TrashSearchResponse:
    """Query trashed Items with the shared AST: offset page + filtered total (read scope)."""
    try:
        page = search_service.search_trash(
            engine, body.query, limit=body.limit, offset=body.offset, sort=body.sort
        )
    except (
        LockReentryError,
        LockTimeoutError,
        SearchValidationError,
        SearchNotFoundError,
    ) as exc:  # noqa: B904 - mapped below
        raise _search_http_error(exc) from exc
    return _trash_page_response(page, datetime.now(UTC))


@router.post("/trash/facets", response_model=FacetsResponse)
def trash_facets_endpoint(
    body: TrashFacetsRequest,
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("read"))],
) -> FacetsResponse:
    """Facet counts over trashed Items only, honouring the query (read scope)."""
    try:
        facets = search_service.facet_counts(engine, body.query, trash=True)
    except (
        LockReentryError,
        LockTimeoutError,
        SearchValidationError,
        SearchNotFoundError,
    ) as exc:  # noqa: B904 - mapped below
        raise _search_http_error(exc) from exc
    return _facets_response(facets)


@router.get("/trash", response_model=TrashListResponse)
def list_trash_endpoint(
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("read"))],
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> TrashListResponse:
    """Paginated trashed Items, oldest first, with purge countdowns (read scope)."""
    rows, total = trash_service.list_trash(engine, limit=limit, offset=offset)
    now = datetime.now(UTC)
    return TrashListResponse(
        items=[_trash_item_response(row, now) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/trash/preview", response_model=TrashPreviewResponse)
def trash_preview_endpoint(
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("read"))],
) -> TrashPreviewResponse:
    """Dry-run counts: all trashed vs 30-day auto-purge eligible (read scope)."""
    return TrashPreviewResponse(**trash_service.purge_preview(engine))


@router.post("/trash/empty", response_model=EmptyTrashResponse)
def empty_trash_endpoint(
    body: EmptyTrashRequest,
    request: Request,
    engine: EngineDep,
    principal: Annotated[Principal, Depends(require_owner_session)],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
) -> EmptyTrashResponse:
    """Hard-delete ALL trashed Items now (Owner session only).

    Requires the exact typed confirmation `{"confirm": "empty"}`; any
    other value is a 422 and purges nothing. Tokens never pass.
    """
    if body.confirm != trash_service.EMPTY_TRASH_CONFIRM:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": "trash_confirmation_required",
                "message": f'confirm must be exactly "{trash_service.EMPTY_TRASH_CONFIRM}"',
            },
        )
    purged = trash_service.purge_all_trashed(
        _library_path(request), engine, actor=str(principal.owner.id)
    )
    return EmptyTrashResponse(purged_count=len(purged), purged_item_ids=purged)


@router.delete("/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def hard_delete_item_endpoint(
    item_id: str,
    request: Request,
    engine: EngineDep,
    principal: Annotated[Principal, Depends(require_owner_session)],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
) -> Response:
    """Hard-delete one Item: files+meta+projection (Owner session only, never tokens).

    Applies to live or trashed Items alike — the Owner session is the
    deliberate, rare path; automated purge flows go through Trash.
    """
    try:
        trash_service.purge_item(
            _library_path(request), engine, item_id, actor=str(principal.owner.id)
        )
    except (LockReentryError, LockTimeoutError, TrashError) as exc:  # noqa: B904 - mapped below
        raise _trash_http_error(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
