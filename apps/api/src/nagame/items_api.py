"""Item-edit HTTP adapter (#12): metadata PATCH, bulk ops, tag suggestions.

Thin REST adapter over `nagame.taxonomy` (the single metadata write path):
edits round-trip through `update_item_metadata`, so the editable set
(Title/tags/folders/notes/Favorite/source_url) and the immutable-field
rejection are the service layer's, with provenance/events appended there.
Auth follows the auth seam: mutations need write scope and, for session
callers, the CSRF double-submit (Bearer mutations are CSRF-exempt); the
tag list is read scope. Trash is ticket #13 — no delete here. Preview
retry (#32) delegates to `nagame.preview.retry_preview` (meta-first
pending + fresh job), behind the same write/CSRF gate and the P5 disk
guard; missing Items map 404, non-failed/trashed Items 409.
"""

from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine, select

from nagame import preview as preview_service
from nagame import taxonomy
from nagame.auth_api import Principal, require_csrf_token, require_token_scope
from nagame.deps import EngineDep, ensure_disk_not_critical
from nagame.jobs_api import JobResponse, _job_response
from nagame.preview import PreviewNotFoundError, PreviewNotRetryableError
from nagame.search_api import ItemResponse, _item_response
from nagame.store import LockReentryError, LockTimeoutError, new_ulid
from nagame.tables import folders as folders_table
from nagame.tables import items as items_table
from nagame.taxonomy import (
    ImmutableFieldError,
    TaxonomyError,
    TaxonomyNotFoundError,
)


def _library_path(request: Request) -> Path:
    """Configured library root (meta.json truth lives there)."""
    return Path(request.app.state.settings.library_path)


def _taxonomy_http_error(exc: Exception) -> HTTPException:
    """Map taxonomy errors: immutable/validation 422, not-found 404, locks 409/503."""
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
    if isinstance(exc, ImmutableFieldError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "immutable_field", "message": str(exc)},
        )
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


def _require_live_item(engine: Engine, item_id: str) -> None:
    """404 unless the Item exists and is not trashed."""
    with engine.connect() as conn:
        row = conn.execute(
            select(items_table.c.id).where(
                items_table.c.id == item_id, items_table.c.deleted_at.is_(None)
            )
        ).first()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="item_not_found")


class ItemPatchRequest(BaseModel):
    """PATCH /items/{id} body: editable fields only (extras rejected downstream).

    `extra="allow"` keeps unknown/immutable keys visible so the service
    layer rejects them whole with `immutable_field` instead of the patch
    silently dropping them.
    """

    model_config = ConfigDict(extra="allow")

    title: str | None = None
    notes: str | None = None
    favorite: bool | None = None
    source_url: str | None = None
    tags: list[str] | None = None
    folder_ids: list[str] | None = None


class BulkItemsRequest(BaseModel):
    """POST /items/bulk body: aggregate Favorite/tag/Folder membership ops."""

    model_config = ConfigDict(extra="forbid")

    item_ids: list[str] = Field(min_length=1, max_length=1000)
    favorite: bool | None = None
    add_tags: list[str] = Field(default_factory=list)
    remove_tags: list[str] = Field(default_factory=list)
    add_folder_ids: list[str] = Field(default_factory=list)
    remove_folder_ids: list[str] = Field(default_factory=list)


class BulkItemsResponse(BaseModel):
    """POST /items/bulk result: Items affected + the ONE batch event id (P11)."""

    model_config = ConfigDict(extra="forbid")

    item_ids: list[str]
    count: int
    favorite: bool | None = None
    batch_id: str


class TagResponse(BaseModel):
    """One canonical tag + its TagAliases (inspector suggestions)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    aliases: list[str]


router = APIRouter(tags=["items"])


@router.patch("/items/{item_id}", response_model=ItemResponse)
def patch_item_endpoint(
    item_id: str,
    body: ItemPatchRequest,
    request: Request,
    engine: EngineDep,
    principal: Annotated[Principal, Depends(require_token_scope("write"))],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
) -> ItemResponse:
    """Apply an editable-set metadata patch; immutable fields reject whole."""
    ensure_disk_not_critical(_library_path(request))
    _require_live_item(engine, item_id)
    fields: dict[str, Any] = dict(body.model_dump(exclude_unset=True))
    fields.update(body.model_extra or {})
    try:
        updated = taxonomy.update_item_metadata(
            _library_path(request),
            engine,
            item_id,
            fields,
            actor=str(principal.owner.id),
        )
    except (LockReentryError, LockTimeoutError, TaxonomyError) as exc:  # noqa: B904 - mapped below
        raise _taxonomy_http_error(exc) from exc
    return _item_response(updated)


@router.post("/items/bulk", response_model=BulkItemsResponse)
def bulk_items_endpoint(
    body: BulkItemsRequest,
    request: Request,
    engine: EngineDep,
    principal: Annotated[Principal, Depends(require_token_scope("write"))],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
) -> BulkItemsResponse:
    """Apply Favorite/tag/Folder ops to every Item (all-or-404 on unknown ids).

    Records ONE batch event (P11) carrying per-Item before/after state
    for v1.5 undo; the response returns its `batch_id`. Undo execution
    itself is v1.5 — not built here.
    """
    library = _library_path(request)
    ensure_disk_not_critical(library)
    actor = str(principal.owner.id)
    item_ids = list(dict.fromkeys(body.item_ids))
    for item_id in item_ids:
        _require_live_item(engine, item_id)
    wanted_folders = [*body.add_folder_ids, *body.remove_folder_ids]
    if wanted_folders:
        with engine.connect() as conn:
            found = set(
                conn.execute(
                    select(folders_table.c.id).where(folders_table.c.id.in_(wanted_folders))
                ).scalars()
            )
        if set(wanted_folders) - found:
            missing = sorted(set(wanted_folders) - found)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "not_found", "message": f"folder not found: {missing[0]}"},
            )

    def _snapshot() -> dict[str, dict[str, Any]]:
        """Per-Item {favorite, tags, folder_ids} for the batch payload."""
        snapped: dict[str, dict[str, Any]] = {}
        for snap_id in item_ids:
            row = taxonomy.get_item(engine, snap_id)
            snapped[snap_id] = {
                "favorite": bool(row["favorite"]),
                "tags": list(row["tags"]),
                "folder_ids": list(row["folder_ids"]),
            }
        return snapped

    batch_id = new_ulid()
    before = _snapshot()
    try:
        for item_id in item_ids:
            if body.favorite is not None:
                taxonomy.set_favorite(
                    library, engine, item_id, body.favorite, actor=actor, batch_id=batch_id
                )
            if body.add_tags:
                taxonomy.add_item_tags(
                    library, engine, item_id, body.add_tags, actor=actor, batch_id=batch_id
                )
            if body.remove_tags:
                taxonomy.remove_item_tags(
                    library, engine, item_id, body.remove_tags, actor=actor, batch_id=batch_id
                )
            for folder_id in body.add_folder_ids:
                taxonomy.add_item_to_folder(library, engine, item_id, folder_id, batch_id=batch_id)
            for folder_id in body.remove_folder_ids:
                taxonomy.remove_item_from_folder(
                    library, engine, item_id, folder_id, batch_id=batch_id
                )
    except (LockReentryError, LockTimeoutError, TaxonomyError) as exc:  # noqa: B904 - mapped below
        raise _taxonomy_http_error(exc) from exc
    after = _snapshot()
    taxonomy.record_bulk_batch(
        engine,
        batch_id,
        actor=actor,
        items=[
            {"item_id": item_id, "before": before[item_id], "after": after[item_id]}
            for item_id in item_ids
        ],
        ops={
            "favorite": body.favorite,
            "add_tags": body.add_tags,
            "remove_tags": body.remove_tags,
            "add_folder_ids": body.add_folder_ids,
            "remove_folder_ids": body.remove_folder_ids,
        },
    )
    return BulkItemsResponse(
        item_ids=item_ids, count=len(item_ids), favorite=body.favorite, batch_id=batch_id
    )


@router.post("/items/{item_id}/preview/retry", response_model=JobResponse)
def retry_item_preview_endpoint(
    item_id: str,
    request: Request,
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("write"))],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
) -> JobResponse:
    """Re-queue a failed preview (write scope + session CSRF, disk-guarded).

    Returns the fresh preview job. Missing Item 404; a non-failed status
    (pending incl. already queued/running, done, skipped) or a trashed
    Item 409 — nothing is flipped or enqueued in those cases.
    """
    ensure_disk_not_critical(_library_path(request))
    try:
        job = preview_service.retry_preview(engine, _library_path(request), item_id)
    except PreviewNotFoundError as exc:  # noqa: B904 - mapped below
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": str(exc)},
        ) from exc
    except PreviewNotRetryableError as exc:  # noqa: B904 - mapped below
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "preview_not_retryable", "message": str(exc)},
        ) from exc
    except (LockReentryError, LockTimeoutError) as exc:  # noqa: B904 - mapped below
        raise _taxonomy_http_error(exc) from exc
    return _job_response(job)


@router.get("/tags", response_model=list[TagResponse])
def list_tags_endpoint(
    engine: EngineDep,
    _principal: Annotated[Principal, Depends(require_token_scope("read"))],
) -> list[TagResponse]:
    """Canonical tags with aliases (read scope) — inspector tag suggestions."""
    return [
        TagResponse(id=record.id, name=record.name, aliases=list(record.aliases))
        for record in taxonomy.list_tags(engine)
    ]
