"""Jobs HTTP adapter: per-lane counts, per-Item AI state, lane pause/resume,
single-job reads, and job retry/clear (#32; the dashboard lands in v1.5).

GET endpoints require the `read` CAPABILITY (#23 re-decided): Owner session
or a read/write Bearer token passes; add-only tokens get 403. Lane
pause/resume is Owner-session + CSRF only (never a token). Job retry/clear
needs the `write` capability plus CSRF for session callers (Bearer exempt).
"""

from datetime import datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy.engine import Engine

from nagame import jobs as jobs_service
from nagame import preview as preview_service
from nagame.auth_api import (
    Principal,
    require_csrf_token,
    require_owner_session,
    require_token_scope,
)
from nagame.deps import EngineDep
from nagame.jobs import JobNotFoundError, JobRecord, JobStateError, KindLaneError
from nagame.preview import PreviewNotFoundError, PreviewNotRetryableError
from nagame.store import LockReentryError, LockTimeoutError


class LaneStatusResponse(BaseModel):
    """One lane's counts by state plus its pause flag."""

    lane: str
    paused: bool
    counts: dict[str, int]


class JobsStatusResponse(BaseModel):
    """Status for every lane (light + ai), stable shape even when empty."""

    lanes: list[LaneStatusResponse]


class ItemAIStateResponse(BaseModel):
    """One per-Item AI state row (the partial-index inputs, queryable)."""

    item_id: str
    kind: str
    status: str
    attempts: int
    model_rev: str | None = None
    reason: str | None = None


class JobResponse(BaseModel):
    """One JobRecord minus its internal payload.

    The raw `payload` is deliberately never exposed: no existing surface
    (lane status, AI state) returns job payloads, and payloads are
    worker-internal (e.g. purge triggers/results) of unbounded shape.
    """

    id: str
    kind: str
    lane: str
    state: str
    attempts: int
    last_error: str | None = None
    item_id: str | None = None
    lease_until: datetime | None = None
    lease_owner: str | None = None
    run_after: datetime | None = None
    created_at: datetime
    updated_at: datetime


def _job_response(job: JobRecord) -> JobResponse:
    """Project a JobRecord to its API shape (payload excluded, see above)."""
    return JobResponse(
        id=job.id,
        kind=job.kind,
        lane=job.lane,
        state=job.state,
        attempts=job.attempts,
        last_error=job.last_error,
        item_id=job.item_id,
        lease_until=job.lease_until,
        lease_owner=job.lease_owner,
        run_after=job.run_after,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


def _job_http_error(exc: Exception) -> HTTPException:
    """Map jobs errors: not-found 404, state conflicts 409, unknown lane 422."""
    if isinstance(exc, JobNotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": str(exc)},
        )
    if isinstance(exc, JobStateError):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "job_state_conflict", "message": str(exc)},
        )
    if isinstance(exc, KindLaneError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "unknown_lane", "message": str(exc)},
        )
    raise exc


def _lane_response(engine: Engine, lane: str) -> LaneStatusResponse:
    """Refreshed status for one lane after a pause/resume write."""
    for lane_status in jobs_service.lane_status(engine):
        if lane_status.lane == lane:
            return LaneStatusResponse(
                lane=lane_status.lane, paused=lane_status.paused, counts=lane_status.counts
            )
    raise AssertionError(f"lane {lane!r} missing from lane_status")  # pragma: no cover


router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("/status", response_model=JobsStatusResponse)
def jobs_status(
    _principal: Annotated[Principal, Depends(require_token_scope("read"))],
    engine: EngineDep,
) -> JobsStatusResponse:
    """Per-lane queued/running/done/failed/cancelled counts + pause flags."""
    return JobsStatusResponse(
        lanes=[
            LaneStatusResponse(lane=s.lane, paused=s.paused, counts=s.counts)
            for s in jobs_service.lane_status(engine)
        ]
    )


@router.get("/items/{item_id}/ai-state", response_model=list[ItemAIStateResponse])
def item_ai_state(
    item_id: str,
    _principal: Annotated[Principal, Depends(require_token_scope("read"))],
    engine: EngineDep,
) -> list[ItemAIStateResponse]:
    """AI state rows for one Item (empty list when none exist)."""
    return [
        ItemAIStateResponse(
            item_id=s.item_id,
            kind=s.kind,
            status=s.status,
            attempts=s.attempts,
            model_rev=s.model_rev,
            reason=s.reason,
        )
        for s in jobs_service.item_ai_states(engine, item_id)
    ]


def _set_lane_paused_response(engine: Engine, lane: str, paused: bool) -> LaneStatusResponse:
    """Pause/resume one lane (unknown lane 422); return its refreshed status."""
    try:
        jobs_service.set_lane_paused(engine, lane, paused)
    except KindLaneError as exc:  # noqa: B904 - mapped below
        raise _job_http_error(exc) from exc
    return _lane_response(engine, lane)


@router.post("/lanes/{lane}/pause", response_model=LaneStatusResponse)
def pause_lane(
    lane: str,
    _principal: Annotated[Principal, Depends(require_owner_session)],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
    engine: EngineDep,
) -> LaneStatusResponse:
    """Pause a lane so it claims no jobs. Owner session + CSRF only."""
    return _set_lane_paused_response(engine, lane, True)


@router.post("/lanes/{lane}/resume", response_model=LaneStatusResponse)
def resume_lane(
    lane: str,
    _principal: Annotated[Principal, Depends(require_owner_session)],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
    engine: EngineDep,
) -> LaneStatusResponse:
    """Resume a paused lane. Owner session + CSRF only."""
    return _set_lane_paused_response(engine, lane, False)


@router.get("/{job_id}", response_model=JobResponse)
def get_job_endpoint(
    job_id: str,
    _principal: Annotated[Principal, Depends(require_token_scope("read"))],
    engine: EngineDep,
) -> JobResponse:
    """One job by id (read capability); unknown id is 404."""
    try:
        return _job_response(jobs_service.get_job(engine, job_id))
    except JobNotFoundError as exc:  # noqa: B904 - mapped below
        raise _job_http_error(exc) from exc


def _library_path(request: Request) -> Path:
    """Configured library root (preview meta.json truth lives there)."""
    return Path(request.app.state.settings.library_path)


def _preview_http_error(exc: Exception) -> HTTPException:
    """Map preview retry errors: item missing 404, not retryable 409."""
    if isinstance(exc, PreviewNotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": str(exc)},
        )
    if isinstance(exc, PreviewNotRetryableError):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "preview_not_retryable", "message": str(exc)},
        )
    raise exc


@router.post("/{job_id}/retry", response_model=JobResponse)
def retry_job_endpoint(
    job_id: str,
    request: Request,
    _principal: Annotated[Principal, Depends(require_token_scope("write"))],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
    engine: EngineDep,
) -> JobResponse:
    """Retry a failed/cancelled job (write capability + session CSRF).

    Preview-kind jobs route through `retry_preview` (meta-first pending
    under the Item lock, fresh job enqueued) — never the raw row flip.
    Other kinds reset attempts on the same row via `retry_job`.
    """
    try:
        job = jobs_service.get_job(engine, job_id)
        if job.state not in ("failed", "cancelled"):
            raise JobStateError(f"cannot retry job {job_id} in state {job.state!r}")
        if job.kind == "preview":
            item_id = job.item_id or job.payload.get("item_id")
            if not item_id:
                raise JobStateError(f"preview job {job_id} has no item_id")
            new_job: JobRecord = preview_service.retry_preview(
                engine, _library_path(request), str(item_id)
            )
            return _job_response(new_job)
        return _job_response(jobs_service.retry_job(engine, job_id))
    except (JobNotFoundError, JobStateError) as exc:  # noqa: B904 - mapped below
        raise _job_http_error(exc) from exc
    except (PreviewNotFoundError, PreviewNotRetryableError) as exc:  # noqa: B904 - mapped below
        raise _preview_http_error(exc) from exc
    except LockReentryError as exc:  # noqa: B904 - mapped below
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "lock_conflict", "message": str(exc)},
        ) from exc
    except LockTimeoutError as exc:  # noqa: B904 - mapped below
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "lock_timeout", "message": str(exc)},
        ) from exc


@router.post("/{job_id}/clear", response_model=JobResponse)
def clear_job_endpoint(
    job_id: str,
    _principal: Annotated[Principal, Depends(require_token_scope("write"))],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
    engine: EngineDep,
) -> JobResponse:
    """Clear a queued/failed job to cancelled (write capability + session CSRF)."""
    try:
        return _job_response(jobs_service.clear_job(engine, job_id))
    except (JobNotFoundError, JobStateError) as exc:  # noqa: B904 - mapped below
        raise _job_http_error(exc) from exc
