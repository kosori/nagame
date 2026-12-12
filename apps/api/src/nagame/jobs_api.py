"""Jobs status HTTP adapter: per-lane counts + per-Item AI state.

Read-only for now (the jobs dashboard lands in v1.5): retry/clear and lane
pause/resume are service-layer operations in `nagame.jobs`. GET endpoints
accept a session cookie or any valid Bearer token, per the Kist rule.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import Engine

from nagame import jobs as jobs_service
from nagame.auth_api import Principal, get_current_principal


def get_engine(request: Request) -> Engine:
    """Engine bound at app creation (claim transactions need their own)."""
    engine: Engine = request.app.state.engine
    return engine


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


router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("/status", response_model=JobsStatusResponse)
def jobs_status(
    _principal: Annotated[Principal, Depends(get_current_principal)],
    engine: Annotated[Engine, Depends(get_engine)],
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
    _principal: Annotated[Principal, Depends(get_current_principal)],
    engine: Annotated[Engine, Depends(get_engine)],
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
