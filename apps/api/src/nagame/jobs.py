"""Jobs service: Postgres queue with lane discipline, leases, and worker loops.

Claiming uses `FOR UPDATE SKIP LOCKED` in a short transaction that commits
before any work runs. Light-lane workers never claim AI kinds and the AI
worker never claims light kinds: the kind->lane classification below is
explicit, and claiming filters on both the stored `lane` column and the
kind, so a mis-laned row is stranded rather than claimed by the wrong lane.
"""

import logging
import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Engine, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection, RowMapping

from nagame.store import new_ulid
from nagame.tables import item_ai_state, jobs, lane_controls

logger = logging.getLogger(__name__)

LANES = ("light", "ai")
LIGHT_KINDS = frozenset({"ingest", "preview", "poster", "trash_purge"})
AI_KINDS = frozenset({"embed", "ocr", "caption"})
KIND_LANE: dict[str, str] = {kind: "light" for kind in LIGHT_KINDS} | {
    kind: "ai" for kind in AI_KINDS
}
JOB_STATES = ("queued", "running", "done", "failed", "cancelled")

MAX_ATTEMPTS = 3
DEFAULT_LEASE_SECONDS = 300.0
DEFAULT_BACKOFF_BASE_SECONDS = 1.0
MAX_BACKOFF_SECONDS = 3600.0

LoadGate = Callable[[], bool]
# Handlers may return a result (e.g. the trash purge's PurgeResult);
# process_next ignores it, direct callers/tests may inspect it (#28).
JobHandler = Callable[["JobRecord"], Any]


class JobsError(ValueError):
    """Base error for jobs service failures."""


class KindLaneError(JobsError):
    """Unknown job kind, unknown lane, or a kind/lane mismatch."""


class JobNotFoundError(JobsError):
    """No job row exists for the given id."""


class JobStateError(JobsError):
    """The job is not in a state (or owned by a worker) allowing the operation."""


@dataclass(frozen=True)
class JobRecord:
    """One jobs row as seen by workers and the status API."""

    id: str
    kind: str
    lane: str
    item_id: str | None
    payload: dict
    state: str
    attempts: int
    lease_until: datetime | None
    lease_owner: str | None
    run_after: datetime | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class LaneStatus:
    """Per-lane job counts by state plus the lane pause flag."""

    lane: str
    paused: bool
    counts: dict[str, int]


@dataclass(frozen=True)
class ItemAIStateRecord:
    """One item_ai_state row: per-Item AI progress (partial-index input)."""

    item_id: str
    kind: str
    status: str
    attempts: int
    model_rev: str | None
    reason: str | None


def _resolve_now(now: datetime | None) -> datetime:
    """Injected instant or real UTC now."""
    return now if now is not None else datetime.now(UTC)


def _record(row: RowMapping) -> JobRecord:
    """Project a jobs row mapping to a JobRecord."""
    return JobRecord(
        id=str(row["id"]),
        kind=str(row["kind"]),
        lane=str(row["lane"]),
        item_id=str(row["item_id"]) if row.get("item_id") is not None else None,
        payload=dict(row.get("payload") or {}),
        state=str(row["state"]),
        attempts=int(row["attempts"]),
        lease_until=row.get("lease_until"),
        lease_owner=row.get("lease_owner"),
        run_after=row.get("run_after"),
        last_error=row.get("last_error"),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _fetch(conn: Connection, job_id: str) -> JobRecord:
    """Fetch one job inside a connection/transaction or raise JobNotFoundError."""
    row = conn.execute(select(jobs).where(jobs.c.id == job_id)).mappings().first()
    if row is None:
        raise JobNotFoundError(f"job {job_id} not found")
    return _record(row)


def _require_running_owner(job: JobRecord, worker_id: str) -> None:
    """Raise JobStateError unless the job is running under this worker's lease."""
    if job.state != "running" or job.lease_owner != worker_id:
        raise JobStateError(
            f"job {job.id} is not running under worker {worker_id!r} "
            f"(state={job.state}, lease_owner={job.lease_owner!r})"
        )


def _validate_lane(lane: str) -> None:
    """Raise KindLaneError for a lane outside the two known lanes."""
    if lane not in LANES:
        raise KindLaneError(f"unknown lane {lane!r}; expected one of {LANES}")


def lane_for_kind(kind: str) -> str:
    """The lane owning a job kind (explicit classification) or KindLaneError."""
    lane = KIND_LANE.get(kind)
    if lane is None:
        raise KindLaneError(f"unknown job kind {kind!r}")
    return lane


def backoff_seconds(attempts: int, base_seconds: float) -> float:
    """Exponential retry delay after `attempts` tries, capped."""
    exponent = max(attempts - 1, 0)
    return min(base_seconds * (2.0**exponent), MAX_BACKOFF_SECONDS)


def enqueue_job(
    engine: Engine,
    kind: str,
    item_id: str | None = None,
    payload: dict | None = None,
    lane: str | None = None,
    run_after: datetime | None = None,
) -> JobRecord:
    """Enqueue a job; the lane is inferred from the kind and must match if given.

    `run_after` defers claiming until that instant (daily-job seam, #13);
    the claiming query already honors it for every kind.
    """
    inferred = lane_for_kind(kind)
    if lane is not None and lane != inferred:
        raise KindLaneError(f"kind {kind!r} belongs to lane {inferred!r}, not {lane!r}")
    body = dict(payload) if payload is not None else {}
    if item_id is not None and "item_id" not in body:
        body["item_id"] = item_id
    job_id = new_ulid()
    with engine.begin() as conn:
        conn.execute(
            insert(jobs).values(
                id=job_id,
                kind=kind,
                lane=inferred,
                item_id=item_id,
                payload=body,
                state="queued",
                run_after=run_after,
            )
        )
        return _fetch(conn, job_id)


def get_job(engine: Engine, job_id: str) -> JobRecord:
    """Fetch one job by id or raise JobNotFoundError."""
    with engine.connect() as conn:
        return _fetch(conn, job_id)


def set_lane_paused(engine: Engine, lane: str, paused: bool, now: datetime | None = None) -> None:
    """Pause or resume a lane; paused lanes claim no jobs."""
    _validate_lane(lane)
    moment = _resolve_now(now)
    with engine.begin() as conn:
        conn.execute(
            pg_insert(lane_controls)
            .values(lane=lane, paused=paused, updated_at=moment)
            .on_conflict_do_update(
                index_elements=[lane_controls.c.lane],
                set_={"paused": paused, "updated_at": moment},
            )
        )


def is_lane_paused(engine: Engine, lane: str) -> bool:
    """True when the lane's pause flag is set (absent flag means running)."""
    _validate_lane(lane)
    with engine.connect() as conn:
        row = conn.execute(
            select(lane_controls.c.paused).where(lane_controls.c.lane == lane)
        ).first()
    return bool(row[0]) if row is not None else False


def claim_next(
    engine: Engine,
    lane: str,
    worker_id: str,
    lease_seconds: float = DEFAULT_LEASE_SECONDS,
    now: datetime | None = None,
    load_gate: LoadGate | None = None,
    max_attempts: int = MAX_ATTEMPTS,
) -> JobRecord | None:
    """Claim the oldest runnable job for `lane`, or None when there is none.

    Short transaction only: the row is marked running under this worker's
    lease and committed before the caller does any work. Returns None when
    the lane is paused, the load gate is closed, or nothing is runnable
    (queued, backoff elapsed, attempts below the maximum).
    """
    _validate_lane(lane)
    if not worker_id.strip():
        raise JobsError("worker_id must be non-empty")
    if load_gate is not None and not load_gate():
        return None
    moment = _resolve_now(now)
    kinds = LIGHT_KINDS if lane == "light" else AI_KINDS
    with engine.begin() as conn:
        paused_row = conn.execute(
            select(lane_controls.c.paused).where(lane_controls.c.lane == lane)
        ).first()
        if paused_row is not None and bool(paused_row[0]):
            return None
        candidate = (
            conn.execute(
                select(jobs)
                .where(jobs.c.lane == lane)
                .where(jobs.c.kind.in_(sorted(kinds)))
                .where(jobs.c.state == "queued")
                .where(jobs.c.attempts < max_attempts)
                .where((jobs.c.run_after.is_(None)) | (jobs.c.run_after <= moment))
                .order_by(jobs.c.created_at, jobs.c.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            .mappings()
            .first()
        )
        if candidate is None:
            return None
        conn.execute(
            update(jobs)
            .where(jobs.c.id == candidate["id"])
            .values(
                state="running",
                attempts=int(candidate["attempts"]) + 1,
                lease_owner=worker_id,
                lease_until=moment + timedelta(seconds=lease_seconds),
                run_after=None,
                updated_at=moment,
            )
        )
        return _fetch(conn, str(candidate["id"]))


def heartbeat(
    engine: Engine,
    job_id: str,
    worker_id: str,
    lease_seconds: float = DEFAULT_LEASE_SECONDS,
    now: datetime | None = None,
) -> bool:
    """Extend the lease of a running job owned by this worker. False if lost."""
    moment = _resolve_now(now)
    with engine.begin() as conn:
        result = conn.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .where(jobs.c.state == "running")
            .where(jobs.c.lease_owner == worker_id)
            .values(
                lease_until=moment + timedelta(seconds=lease_seconds),
                updated_at=moment,
            )
        )
        return result.rowcount == 1


def complete_job(
    engine: Engine, job_id: str, worker_id: str, now: datetime | None = None
) -> JobRecord:
    """Mark a worker-owned running job done; stale owners raise JobStateError."""
    moment = _resolve_now(now)
    with engine.begin() as conn:
        job = _fetch(conn, job_id)
        _require_running_owner(job, worker_id)
        conn.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(
                state="done",
                lease_owner=None,
                lease_until=None,
                run_after=None,
                last_error=None,
                updated_at=moment,
            )
        )
        return _fetch(conn, job_id)


def fail_job(
    engine: Engine,
    job_id: str,
    worker_id: str,
    error: str,
    now: datetime | None = None,
    backoff_base_seconds: float = DEFAULT_BACKOFF_BASE_SECONDS,
    max_attempts: int = MAX_ATTEMPTS,
) -> JobRecord:
    """Record a failure on a worker-owned running job.

    Below `max_attempts` the job re-queues with an exponential-backoff
    `run_after`; at the maximum it lands in `failed`. `last_error` is
    always recorded.
    """
    moment = _resolve_now(now)
    with engine.begin() as conn:
        job = _fetch(conn, job_id)
        _require_running_owner(job, worker_id)
        if job.attempts >= max_attempts:
            values: dict[str, Any] = {"state": "failed", "run_after": None}
        else:
            values = {
                "state": "queued",
                "run_after": moment
                + timedelta(seconds=backoff_seconds(job.attempts, backoff_base_seconds)),
            }
        values.update(
            lease_owner=None,
            lease_until=None,
            last_error=error,
            updated_at=moment,
        )
        conn.execute(update(jobs).where(jobs.c.id == job_id).values(**values))
        return _fetch(conn, job_id)


def reap_expired(
    engine: Engine, now: datetime | None = None, max_attempts: int = MAX_ATTEMPTS
) -> list[JobRecord]:
    """Reap running jobs whose lease has expired, returning the reaped rows.

    Jobs below the attempt maximum re-queue for another worker; exhausted
    jobs land in `failed` with the lease expiry recorded in `last_error`.
    """
    moment = _resolve_now(now)
    expired = (
        (jobs.c.state == "running")
        & (jobs.c.lease_until.is_not(None))
        & (jobs.c.lease_until <= moment)
    )
    with engine.begin() as conn:
        exhausted = (
            conn.execute(
                update(jobs)
                .where(expired & (jobs.c.attempts >= max_attempts))
                .values(
                    state="failed",
                    lease_owner=None,
                    lease_until=None,
                    run_after=None,
                    last_error="lease expired (reaped): attempts exhausted",
                    updated_at=moment,
                )
                .returning(jobs)
            )
            .mappings()
            .all()
        )
        requeued = (
            conn.execute(
                update(jobs)
                .where(expired & (jobs.c.attempts < max_attempts))
                .values(
                    state="queued",
                    lease_owner=None,
                    lease_until=None,
                    run_after=None,
                    last_error="lease expired (reaped)",
                    updated_at=moment,
                )
                .returning(jobs)
            )
            .mappings()
            .all()
        )
    return [_record(row) for row in [*requeued, *exhausted]]


def retry_job(engine: Engine, job_id: str, now: datetime | None = None) -> JobRecord:
    """Explicitly retry a failed/cancelled job: queued again, attempts reset."""
    moment = _resolve_now(now)
    with engine.begin() as conn:
        job = _fetch(conn, job_id)
        if job.state not in ("failed", "cancelled"):
            raise JobStateError(f"cannot retry job {job_id} in state {job.state!r}")
        conn.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(
                state="queued",
                attempts=0,
                lease_owner=None,
                lease_until=None,
                run_after=None,
                updated_at=moment,
            )
        )
        return _fetch(conn, job_id)


def clear_job(engine: Engine, job_id: str, now: datetime | None = None) -> JobRecord:
    """Explicitly clear a queued/failed job to `cancelled` (row is retained)."""
    moment = _resolve_now(now)
    with engine.begin() as conn:
        job = _fetch(conn, job_id)
        if job.state not in ("queued", "failed"):
            raise JobStateError(f"cannot clear job {job_id} in state {job.state!r}")
        conn.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(
                state="cancelled",
                lease_owner=None,
                lease_until=None,
                run_after=None,
                updated_at=moment,
            )
        )
        return _fetch(conn, job_id)


def lane_status(engine: Engine) -> list[LaneStatus]:
    """Per-lane counts by state for both lanes (paused is the lane flag)."""
    with engine.connect() as conn:
        paused_rows = conn.execute(select(lane_controls.c.lane, lane_controls.c.paused)).all()
        count_rows = conn.execute(
            select(jobs.c.lane, jobs.c.state, func.count()).group_by(jobs.c.lane, jobs.c.state)
        ).all()
    paused = {str(lane): bool(flag) for lane, flag in paused_rows}
    counts: dict[str, dict[str, int]] = {lane: dict.fromkeys(JOB_STATES, 0) for lane in LANES}
    for lane, state, total in count_rows:
        counts.setdefault(str(lane), {}).setdefault(str(state), 0)
        counts[str(lane)][str(state)] = counts[str(lane)].get(str(state), 0) + int(total)
    return [
        LaneStatus(lane=lane, paused=paused.get(lane, False), counts=counts[lane]) for lane in LANES
    ]


def item_ai_states(engine: Engine, item_id: str) -> list[ItemAIStateRecord]:
    """All item_ai_state rows for one Item, ordered by kind."""
    with engine.connect() as conn:
        rows = (
            conn.execute(
                select(item_ai_state)
                .where(item_ai_state.c.item_id == item_id)
                .order_by(item_ai_state.c.kind)
            )
            .mappings()
            .all()
        )
    return [
        ItemAIStateRecord(
            item_id=str(row["item_id"]),
            kind=str(row["kind"]),
            status=str(row["status"]),
            attempts=int(row["attempts"]),
            model_rev=row.get("model_rev"),
            reason=row.get("reason"),
        )
        for row in rows
    ]


HANDLERS: dict[str, JobHandler] = {}


def register_handler(kind: str, handler: JobHandler) -> None:
    """Register (or replace, as #8 does for preview) the handler for a kind."""
    lane_for_kind(kind)
    HANDLERS[kind] = handler


def load_average_gate(threshold: float | None = None) -> LoadGate:
    """Gate that pauses AI claiming while the 1-minute load average is high.

    The threshold defaults to the CPU count (one runnable worker per core);
    where load averages are unavailable the gate stays open.
    """
    limit = threshold if threshold is not None else float(os.cpu_count() or 1)

    def _allows() -> bool:
        """True while the current load average is at or below the threshold."""
        try:
            load = os.getloadavg()[0]
        except (AttributeError, OSError):
            return True
        return load <= limit

    return _allows


def _heartbeat_thread(
    engine: Engine, job: JobRecord, lease_seconds: float, stop: threading.Event
) -> None:
    """Beat the lease at a third of its length until told to stop."""
    interval = max(lease_seconds / 3.0, 0.01)
    while not stop.wait(interval):
        try:
            if not heartbeat(engine, job.id, job.lease_owner or "", lease_seconds):
                return
        except Exception:  # noqa: BLE001 - next beat or reap will surface it
            logger.exception("lease heartbeat failed for job %s", job.id)
            return


def process_next(
    engine: Engine,
    lane: str,
    worker_id: str,
    handlers: Mapping[str, JobHandler] | None = None,
    now: datetime | None = None,
    load_gate: LoadGate | None = None,
    lease_seconds: float = DEFAULT_LEASE_SECONDS,
    backoff_base_seconds: float = DEFAULT_BACKOFF_BASE_SECONDS,
    max_attempts: int = MAX_ATTEMPTS,
) -> JobRecord | None:
    """Claim and execute one job: handler success completes, failure records.

    Claim commits before the handler runs (outside any transaction). A
    handler exception — including a missing-handler error — is recorded via
    `fail_job`, so attempts/backoff bound every kind. A kind with no
    registered handler fails the same way rather than silently succeeding.
    """
    job = claim_next(
        engine,
        lane,
        worker_id,
        lease_seconds=lease_seconds,
        now=now,
        load_gate=load_gate,
        max_attempts=max_attempts,
    )
    if job is None:
        return None
    registry = handlers if handlers is not None else HANDLERS
    handler = registry.get(job.kind)
    stop = threading.Event()
    beat = threading.Thread(
        target=_heartbeat_thread,
        args=(engine, job, lease_seconds, stop),
        daemon=True,
    )
    beat.start()
    error: Exception | None = None
    try:
        if handler is None:
            raise RuntimeError(f"no handler registered for kind {job.kind!r}")
        handler(job)
    except Exception as exc:
        error = exc
    finally:
        stop.set()
        beat.join(timeout=2.0)
    if error is not None:
        return fail_job(
            engine,
            job.id,
            worker_id,
            str(error) or repr(error),
            now=now,
            backoff_base_seconds=backoff_base_seconds,
            max_attempts=max_attempts,
        )
    return complete_job(engine, job.id, worker_id, now=now)


def run_loop(
    engine: Engine,
    lane: str,
    worker_id: str,
    handlers: Mapping[str, JobHandler] | None = None,
    load_gate: LoadGate | None = None,
    poll_seconds: float = 1.0,
    lease_seconds: float = DEFAULT_LEASE_SECONDS,
    backoff_base_seconds: float = DEFAULT_BACKOFF_BASE_SECONDS,
    max_attempts: int = MAX_ATTEMPTS,
    max_iterations: int | None = None,
    on_tick: Callable[[], None] | None = None,
) -> None:
    """Poll-claim-execute loop with idle backoff; reaps expired leases per pass.

    Runs until `max_iterations` passes (tests) or forever (workers). DB
    errors are logged and retried after the poll pause instead of killing
    the worker; handler failures never reach here (see `process_next`).

    `on_tick` (#28) runs once per pass inside the same try, after the
    claim/execute step — a raising tick is logged like any loop error
    and can neither kill the loop nor skip that pass's job work. The
    light worker uses it for the throttled daily-purge self-heal.
    """
    _validate_lane(lane)
    iterations = 0
    idle_streak = 0
    while max_iterations is None or iterations < max_iterations:
        iterations += 1
        record: JobRecord | None = None
        try:
            reap_expired(engine, max_attempts=max_attempts)
            record = process_next(
                engine,
                lane,
                worker_id,
                handlers=handlers,
                load_gate=load_gate,
                lease_seconds=lease_seconds,
                backoff_base_seconds=backoff_base_seconds,
                max_attempts=max_attempts,
            )
            if on_tick is not None:
                on_tick()
        except Exception:  # noqa: BLE001 - loop must survive transient DB errors
            logger.exception("worker loop iteration failed (%s lane)", lane)
        if record is None:
            idle_streak += 1
            delay = min(poll_seconds * (2.0 ** min(idle_streak - 1, 10)), 60.0)
            if max_iterations is None or iterations < max_iterations:
                time.sleep(delay)
        else:
            idle_streak = 0
