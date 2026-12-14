"""Search HTTP adapter: POST /search, facets, SmartFolder CRUD+run (#9).

Thin REST adapter over `nagame.search` (the single compile+execute path).
Auth follows the auth seam: session cookie (GET/POST search is read-only)
or a Bearer token with read scope for search/run/list/get; SmartFolder
create/delete/refresh are mutations requiring write scope and, for session
callers, the CSRF double-submit (Bearer mutations are CSRF-exempt). Run is
a pure read: it never moves the cached count (explicit refresh does).
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from nagame import search as search_service
from nagame import taxonomy as taxonomy_service
from nagame.auth_api import Principal, require_csrf_token, require_token_scope
from nagame.deps import EngineDep, ensure_disk_not_critical, lock_http_error
from nagame.search import (
    SearchNotFoundError,
    SearchPage,
    SearchValidationError,
    SmartFolderNotFoundError,
    SmartFolderRecord,
    UnsupportedFieldError,
)
from nagame.store import LockReentryError, LockTimeoutError
from nagame.tables import folders as folders_table
from nagame.tables import item_tags as item_tags_table
from nagame.tables import items as items_table
from nagame.tables import tags as tags_table
from nagame.taxonomy import TaxonomyError, TaxonomyNotFoundError

SortName = Literal["created_desc", "created_asc", "title_desc", "title_asc"]


def _library_path(request: Request) -> Path:
    """Configured library root (SmartFolder registry truth lives there)."""
    return Path(request.app.state.settings.library_path)


def _http_error(exc: Exception) -> HTTPException:
    """Map service errors to HTTP: locks 409/503, unsupported/validation 422, not-found 404."""
    lock = lock_http_error(exc)
    if lock is not None:
        return lock
    if isinstance(exc, UnsupportedFieldError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "unsupported_field", "message": str(exc), "field": exc.field},
        )
    if isinstance(exc, (SearchNotFoundError, SmartFolderNotFoundError)):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": str(exc)},
        )
    if isinstance(exc, SearchValidationError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "validation_error", "message": str(exc)},
        )
    raise exc


class SearchRequest(BaseModel):
    """POST /search body: canonical AST (unvalidated dict; service validates)."""

    model_config = ConfigDict(extra="forbid")

    query: dict[str, Any]
    limit: int = Field(default=50, ge=1, le=500)
    cursor: str | None = None
    sort: SortName = "created_desc"


class FacetsRequest(BaseModel):
    """POST /search/facets body."""

    model_config = ConfigDict(extra="forbid")

    query: dict[str, Any]


class SmartFolderCreateRequest(BaseModel):
    """POST /smart-folders body."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=512)
    query: dict[str, Any]


class SmartFolderRunRequest(BaseModel):
    """POST /smart-folders/{id}/run body (all optional)."""

    model_config = ConfigDict(extra="forbid")

    limit: int = Field(default=50, ge=1, le=500)
    cursor: str | None = None
    sort: SortName = "created_desc"


class ItemResponse(BaseModel):
    """One searched Item (projection fields + canonical tag names)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    sha256: str
    ext: str
    mime: str
    size_bytes: int
    title: str
    submitted_filename: str
    filename_mismatch: bool
    width: int | None = None
    height: int | None = None
    duration_ms: int | None = None
    favorite: bool
    rating: int | None = None
    source_url: str | None = None
    notes: str | None = None
    provenance: list[dict[str, Any]]
    media: dict[str, Any]
    preview_status: str
    thumbhash: str | None = None
    folder_ids: list[str]
    created_at: datetime
    imported_at: datetime
    taken_at: datetime | None = None
    deleted_at: datetime | None = None
    stack_id: str | None = None
    tags: list[str]


class SearchResponse(BaseModel):
    """POST /search (and SmartFolder run page) response."""

    model_config = ConfigDict(extra="forbid")

    items: list[ItemResponse]
    total: int
    next_cursor: str | None = None


class FacetEntry(BaseModel):
    """One non-zero facet value + count."""

    model_config = ConfigDict(extra="forbid")

    value: Any
    count: int


class FacetsResponse(BaseModel):
    """Facet counts over the exact filtered set (zero counts pruned)."""

    model_config = ConfigDict(extra="forbid")

    total: int
    tags: list[FacetEntry]
    types: list[FacetEntry]
    extensions: list[FacetEntry]
    shapes: list[FacetEntry]
    favorite: list[FacetEntry]
    folders: list[FacetEntry]
    source_domains: list[FacetEntry]


class FolderResponse(BaseModel):
    """One Folder row (id/name/path/parent) for jump-to-Folder navigation."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    path: str
    parent_id: str | None = None


class FolderCreateRequest(BaseModel):
    """POST /folders body: Folder name + optional parent (None = root)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=512)
    parent_id: str | None = None


class FolderPatchRequest(BaseModel):
    """PATCH /folders/{id} body: rename (`name`) and/or move (`parent_id`).

    `parent_id` present-but-null moves to root; absent leaves parent alone.
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=512)
    parent_id: str | None = None


class SmartFolderResponse(BaseModel):
    """One SmartFolder record.

    `count_stale` is derived on read (never persisted): true when the count
    was never refreshed or the live total differs from the cached one —
    the #26 deviation from the spec's TTL wording (no write-on-GET).
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    query: dict[str, Any]
    cached_count: int | None = None
    count_refreshed_at: datetime | None = None
    live_count: int | None = None
    count_stale: bool = False
    created_at: datetime | None = None
    updated_at: datetime | None = None


class SmartFolderRunResponse(SearchResponse):
    """SmartFolder run: the folder plus its live page (`live_count` mirrors `total`)."""

    live_count: int
    smart_folder: SmartFolderResponse


def _item_response(row: dict[str, Any]) -> ItemResponse:
    """Project a service item dict to the response shape."""
    return ItemResponse(
        id=str(row["id"]),
        sha256=str(row["sha256"]),
        ext=str(row["ext"]),
        mime=str(row["mime"]),
        size_bytes=int(row["size_bytes"]),
        title=str(row["title"]),
        submitted_filename=str(row["submitted_filename"]),
        filename_mismatch=bool(row["filename_mismatch"]),
        width=row["width"],
        height=row["height"],
        duration_ms=row["duration_ms"],
        favorite=bool(row["favorite"]),
        rating=row["rating"],
        source_url=row["source_url"],
        notes=row["notes"],
        provenance=list(row["provenance"] or []),
        media=dict(row["media"] or {}),
        preview_status=str(row["preview_status"]),
        thumbhash=row["thumbhash"],
        folder_ids=[str(v) for v in (row["folder_ids"] or [])],
        created_at=row["created_at"],
        imported_at=row["imported_at"],
        taken_at=row["taken_at"],
        deleted_at=row["deleted_at"],
        stack_id=row["stack_id"],
        tags=[str(v) for v in row["tags"]],
    )


def _page_response(page: SearchPage) -> SearchResponse:
    """SearchPage -> response model."""
    return SearchResponse(
        items=[_item_response(r) for r in page.items],
        total=page.total,
        next_cursor=page.next_cursor,
    )


def _smart_response(record: SmartFolderRecord) -> SmartFolderResponse:
    """SmartFolderRecord -> response model (stale derived when not attached)."""
    stale = record.count_stale
    if stale is None:
        stale = (
            record.count_refreshed_at is None
            or record.live_count is None
            or record.cached_count is None
            or record.live_count != record.cached_count
        )
    return SmartFolderResponse(
        id=record.id,
        name=record.name,
        query=record.query,
        cached_count=record.cached_count,
        count_refreshed_at=record.count_refreshed_at,
        live_count=record.live_count,
        count_stale=stale,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _facets_response(facets: dict[str, Any]) -> FacetsResponse:
    """Service facet dict -> response model."""
    return FacetsResponse(
        total=int(facets["total"]),
        tags=[FacetEntry(**e) for e in facets["tags"]],
        types=[FacetEntry(**e) for e in facets["types"]],
        extensions=[FacetEntry(**e) for e in facets["extensions"]],
        shapes=[FacetEntry(**e) for e in facets["shapes"]],
        favorite=[FacetEntry(**e) for e in facets["favorite"]],
        folders=[FacetEntry(**e) for e in facets["folders"]],
        source_domains=[FacetEntry(**e) for e in facets["source_domains"]],
    )


SearchErrorTypes = (SearchValidationError, SearchNotFoundError, SmartFolderNotFoundError)

router = APIRouter(tags=["search"])


@router.post("/search", response_model=SearchResponse)
def search_items_endpoint(
    body: SearchRequest,
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("read"))],
) -> SearchResponse:
    """Execute a Query AST: cursor page + total. Read scope (session or token)."""
    try:
        page = search_service.search_items(
            engine, body.query, limit=body.limit, cursor=body.cursor, sort=body.sort
        )
    except (LockReentryError, LockTimeoutError, *SearchErrorTypes) as exc:  # noqa: B904 - mapped below
        raise _http_error(exc) from exc
    return _page_response(page)


@router.post("/search/facets", response_model=FacetsResponse)
def facet_counts_endpoint(
    body: FacetsRequest,
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("read"))],
) -> FacetsResponse:
    """Facet counts for the current AST over its exact filtered set."""
    try:
        facets = search_service.facet_counts(engine, body.query)
    except (LockReentryError, LockTimeoutError, *SearchErrorTypes) as exc:  # noqa: B904
        raise _http_error(exc) from exc
    return _facets_response(facets)


@router.get("/search/facets", response_model=FacetsResponse)
def facet_counts_get_endpoint(
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("read"))],
    query: Annotated[str, Query(description="URL-encoded JSON Query AST")],
) -> FacetsResponse:
    """Facets via GET: `query` param carries the JSON AST (same compile path)."""
    try:
        raw = json.loads(query)
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "validation_error", "message": "query param must be JSON"},
        ) from exc
    if not isinstance(raw, dict):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "validation_error", "message": "query param must be an object"},
        )
    try:
        facets = search_service.facet_counts(engine, raw)
    except (LockReentryError, LockTimeoutError, *SearchErrorTypes) as exc:  # noqa: B904
        raise _http_error(exc) from exc
    return _facets_response(facets)


@router.get("/items/{item_id}", response_model=ItemResponse)
def get_item_endpoint(
    item_id: str,
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("read"))],
) -> ItemResponse:
    """One live (non-trashed) Item by id with canonical tag names (read scope)."""
    with engine.connect() as conn:
        row = (
            conn.execute(
                select(items_table).where(
                    items_table.c.id == item_id, items_table.c.deleted_at.is_(None)
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="item_not_found")
        tag_names = conn.execute(
            select(tags_table.c.name)
            .join(item_tags_table, item_tags_table.c.tag_id == tags_table.c.id)
            .where(item_tags_table.c.item_id == item_id)
            .order_by(tags_table.c.name)
        ).scalars()
        data = dict(row)
        data["tags"] = [str(v) for v in tag_names]
    return _item_response(data)


@router.get("/folders", response_model=list[FolderResponse])
def list_folders_endpoint(
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("read"))],
) -> list[FolderResponse]:
    """List Folders by path (read scope) — minimal read path for jump-to-Folder."""
    with engine.connect() as conn:
        rows = conn.execute(select(folders_table).order_by(folders_table.c.path)).mappings()
        return [
            FolderResponse(
                id=str(row["id"]),
                name=str(row["name"]),
                path=str(row["path"]),
                parent_id=row["parent_id"],
            )
            for row in rows
        ]


def _folder_http_error(exc: Exception) -> HTTPException:
    """Map taxonomy Folder errors: locks 409/503, not-found 404, validation 422."""
    lock = lock_http_error(exc)
    if lock is not None:
        return lock
    if isinstance(exc, TaxonomyNotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": str(exc)},
        )
    if isinstance(exc, TaxonomyError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "validation_error", "message": str(exc)},
        )
    raise exc


def _folder_response(record: taxonomy_service.FolderRecord) -> FolderResponse:
    """taxonomy FolderRecord -> response model."""
    return FolderResponse(
        id=record.id, name=record.name, path=record.path, parent_id=record.parent_id
    )


@router.post("/folders", response_model=FolderResponse, status_code=status.HTTP_201_CREATED)
def create_folder_endpoint(
    body: FolderCreateRequest,
    request: Request,
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("write"))],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
) -> FolderResponse:
    """Create a Folder (write scope; session callers need CSRF) (P7)."""
    ensure_disk_not_critical(_library_path(request))
    try:
        record = taxonomy_service.create_folder(
            _library_path(request), engine, body.name, body.parent_id
        )
    except (LockReentryError, LockTimeoutError, TaxonomyError) as exc:  # noqa: B904 - mapped below
        raise _folder_http_error(exc) from exc
    return _folder_response(record)


@router.patch("/folders/{folder_id}", response_model=FolderResponse)
def patch_folder_endpoint(
    folder_id: str,
    body: FolderPatchRequest,
    request: Request,
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("write"))],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
) -> FolderResponse:
    """Rename and/or move a Folder; subtree paths follow (P7)."""
    ensure_disk_not_critical(_library_path(request))
    library = _library_path(request)
    record: taxonomy_service.FolderRecord | None = None
    try:
        if "name" in body.model_fields_set and body.name is not None:
            record = taxonomy_service.rename_folder(library, engine, folder_id, body.name)
        if "parent_id" in body.model_fields_set:
            record = taxonomy_service.move_folder(library, engine, folder_id, body.parent_id)
        if record is None:
            record = taxonomy_service.get_folder(engine, folder_id)
    except (LockReentryError, LockTimeoutError, TaxonomyError) as exc:  # noqa: B904 - mapped below
        raise _folder_http_error(exc) from exc
    return _folder_response(record)


@router.delete("/folders/{folder_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_folder_endpoint(
    folder_id: str,
    request: Request,
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("write"))],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
) -> None:
    """Delete an empty leaf Folder (write scope; session callers need CSRF) (P7)."""
    ensure_disk_not_critical(_library_path(request))
    try:
        taxonomy_service.delete_folder(_library_path(request), engine, folder_id)
    except (LockReentryError, LockTimeoutError, TaxonomyError) as exc:  # noqa: B904 - mapped below
        raise _folder_http_error(exc) from exc


@router.post(
    "/smart-folders", response_model=SmartFolderResponse, status_code=status.HTTP_201_CREATED
)
def create_smart_folder_endpoint(
    body: SmartFolderCreateRequest,
    request: Request,
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("write"))],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
) -> SmartFolderResponse:
    """Create a SmartFolder (write scope; session callers need CSRF)."""
    ensure_disk_not_critical(_library_path(request))
    try:
        record = search_service.create_smart_folder(
            _library_path(request), engine, body.name, body.query
        )
    except (LockReentryError, LockTimeoutError, *SearchErrorTypes) as exc:  # noqa: B904
        raise _http_error(exc) from exc
    return _smart_response(record)


@router.get("/smart-folders", response_model=list[SmartFolderResponse])
def list_smart_folders_endpoint(
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("read"))],
) -> list[SmartFolderResponse]:
    """List SmartFolders (creation order). Read scope."""
    return [_smart_response(r) for r in search_service.list_smart_folders(engine)]


@router.get("/smart-folders/{smart_folder_id}", response_model=SmartFolderResponse)
def get_smart_folder_endpoint(
    smart_folder_id: str,
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("read"))],
) -> SmartFolderResponse:
    """One SmartFolder by id. Read scope."""
    try:
        record = search_service.get_smart_folder(engine, smart_folder_id)
    except (LockReentryError, LockTimeoutError, *SearchErrorTypes) as exc:  # noqa: B904
        raise _http_error(exc) from exc
    return _smart_response(record)


@router.delete("/smart-folders/{smart_folder_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_smart_folder_endpoint(
    smart_folder_id: str,
    request: Request,
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("write"))],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
) -> None:
    """Delete a SmartFolder (write scope; session callers need CSRF)."""
    ensure_disk_not_critical(_library_path(request))
    try:
        search_service.delete_smart_folder(_library_path(request), engine, smart_folder_id)
    except (LockReentryError, LockTimeoutError, *SearchErrorTypes) as exc:  # noqa: B904
        raise _http_error(exc) from exc


@router.post("/smart-folders/{smart_folder_id}/refresh", response_model=SmartFolderResponse)
def refresh_smart_folder_endpoint(
    smart_folder_id: str,
    request: Request,
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("write"))],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
) -> SmartFolderResponse:
    """Explicitly refresh a SmartFolder's cached count (write scope; session CSRF).

    Registry-first persist under the registry lock, then the DB projection;
    a crash in between converges via rebuild (registry is the truth).
    """
    ensure_disk_not_critical(_library_path(request))
    try:
        record = search_service.refresh_smart_folder(
            _library_path(request), engine, smart_folder_id
        )
    except (LockReentryError, LockTimeoutError, *SearchErrorTypes) as exc:  # noqa: B904
        raise _http_error(exc) from exc
    return _smart_response(record)


@router.post("/smart-folders/{smart_folder_id}/run", response_model=SmartFolderRunResponse)
def run_smart_folder_endpoint(
    smart_folder_id: str,
    body: SmartFolderRunRequest,
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("read"))],
) -> SmartFolderRunResponse:
    """Run a SmartFolder's persisted AST live: pure read (never refreshes the count)."""
    try:
        page = search_service.run_smart_folder(
            engine, smart_folder_id, limit=body.limit, cursor=body.cursor, sort=body.sort
        )
        record = search_service.get_smart_folder(engine, smart_folder_id)
    except (LockReentryError, LockTimeoutError, *SearchErrorTypes) as exc:  # noqa: B904
        raise _http_error(exc) from exc
    base = _page_response(page)
    return SmartFolderRunResponse(
        items=base.items,
        total=base.total,
        live_count=page.total,
        next_cursor=base.next_cursor,
        smart_folder=_smart_response(record),
    )
