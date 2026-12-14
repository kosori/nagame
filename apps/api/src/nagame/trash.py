"""Trash lifecycle service (#13): soft-delete, restore-as-was, hard purge.

Semantics (ticket #13 / spec #1):

- Trash stamps `deleted_at` (meta.json truth first, then the projection,
  like every other Item write). Memberships (Folders/tags), Favorite,
  notes and SourceProvenance are untouched, so restore resurrects the Item
  exactly as it was. Trashing an already-trashed Item is a no-op and never
  refreshes `deleted_at` (the 30-day purge clock keeps its original start).
- Purge is the only hard delete: the Item directory (original, derivatives,
  `meta.json`, `ai/` sidecars — SourceProvenance dies here), then the
  projection rows (`item_tags`, `item_folders`, `item_ai_state`,
  `embeddings`, `item_text` explicitly, the `items` row last; queued jobs
  for the Item are cancelled). Rows in the append-only `events` log are
  retained as history (their `item_id` is a plain, non-FK column).
- Stack/Board refs: no `stacks`/`item_links` tables exist yet (v2). The
  only stack ref is the opaque `items.stack_id` column, cleared on any
  sibling pointing at the purged Item. Board/Spot refs use the real stub
  schema (P9): purge deletes `spots` rows for the Item and scrubs registry
  Board `spots` entries carrying its `item_id` — the remembered-Spot
  restore window closes at purge.
- Re-import while trashed: ingest finds the Item by SHA-256 regardless of
  `deleted_at`, appends SourceProvenance and unions drop-context
  memberships via the duplicate merge, but nothing clears `deleted_at` —
  the Item stays trashed (invisible to search/gallery) until an explicit
  restore surfaces the new origin. Established by
  `test_reimport_while_trashed_appends_provenance_and_stays_trashed`.
- Authorization is an adapter concern: this service is shared by REST, the
  daily job and future MCP. The HTTP layer restricts purge/hard-delete to
  Owner sessions (never tokens); write tokens may trash/restore.
"""

import logging
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, delete, func, insert, select, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from nagame import taxonomy
from nagame.jobs import JobRecord, enqueue_job, get_job, register_handler
from nagame.store import (
    item_dir_for,
    item_lock,
    mutate_item_meta_first,
    mutate_registry,
    new_ulid,
)
from nagame.tables import (
    embeddings,
    events,
    item_ai_state,
    item_color_histograms,
    item_folders,
    item_tags,
    item_text,
    items,
    jobs,
    spots,
)
from nagame.taxonomy import TaxonomyNotFoundError

logger = logging.getLogger(__name__)

RETENTION_DAYS = 30
PURGE_KIND = "trash_purge"
EMPTY_TRASH_CONFIRM = "empty"


class TrashError(ValueError):
    """Base error for trash lifecycle failures."""


class TrashNotFoundError(TrashError):
    """No Item exists for the given id (live or trashed)."""


def _resolve_now(now: datetime | None) -> datetime:
    """Injected instant or real UTC now."""
    return now if now is not None else datetime.now(UTC)


def get_item_for_trash(engine: Engine, item_id: str) -> dict:
    """Item projection (tags/Folders enriched) or TrashNotFoundError."""
    try:
        return taxonomy.get_item(engine, item_id)
    except TaxonomyNotFoundError as exc:
        raise TrashNotFoundError(f"item not found: {item_id}") from exc


def _fetch_deleted_at(conn: Connection, item_id: str) -> datetime | None:
    """Current `deleted_at` for an Item, or TrashNotFoundError."""
    row = (
        conn.execute(select(items.c.id, items.c.deleted_at).where(items.c.id == item_id))
        .mappings()
        .first()
    )
    if row is None:
        raise TrashNotFoundError(f"item not found: {item_id}")
    return row["deleted_at"]


def _item_db_seq(engine: Engine, item_id: str) -> int:
    """Current projection meta_seq for an Item (read inside the item lock)."""
    with engine.connect() as conn:
        seq = conn.execute(select(items.c.meta_seq).where(items.c.id == item_id)).scalar()
    return int(seq or 0)


def _apply_deleted_at(
    library: Path,
    engine: Engine,
    item_id: str,
    deleted_at: datetime | None,
    *,
    actor: str | None,
    action: str,
) -> dict:
    """Write `deleted_at` to meta.json (truth) first, then the projection + event.

    Runs as an in-lock mutation closure: the already-in-target-state
    check re-reads the fresh meta, so a concurrent trash/restore race
    aborts instead of refreshing the purge clock or double-logging.
    """
    library = Path(library)
    with engine.connect() as conn:
        row = conn.execute(select(items.c.sha256).where(items.c.id == item_id)).mappings().first()
        if row is None:
            raise TrashNotFoundError(f"item not found: {item_id}")
        sha = str(row["sha256"])
    item_dir = item_dir_for(library, sha, item_id)

    def _mutate(meta: dict[str, Any]) -> bool:
        """Stamp deleted_at on the fresh meta; abort when already in state."""
        if "id" not in meta:
            raise TrashNotFoundError(f"meta.json missing for item {item_id}")
        already = meta.get("deleted_at") is not None
        if deleted_at is not None and already:
            return False
        if deleted_at is None and not already:
            return False
        meta["deleted_at"] = deleted_at.isoformat() if deleted_at is not None else None
        return True

    def _project(meta: dict[str, Any]) -> None:
        """Projection + event transaction, run after meta.json lands (S5)."""
        with engine.begin() as conn:
            conn.execute(
                update(items)
                .where(items.c.id == item_id)
                .values(deleted_at=deleted_at, meta_seq=int(meta["meta_seq"]))
            )
            conn.execute(
                insert(events).values(
                    id=new_ulid(),
                    actor=actor,
                    action=action,
                    item_id=item_id,
                    batch_id=None,
                    payload={},
                )
            )

    mutate_item_meta_first(
        item_dir,
        _mutate,
        _project,
        library=library,
        db_seq=lambda: _item_db_seq(engine, item_id),
    )
    return get_item_for_trash(engine, item_id)


def trash_item(
    library: Path,
    engine: Engine,
    item_id: str,
    *,
    actor: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Soft-delete one Item (sets `deleted_at`).

    Idempotent: an already-trashed Item is returned unchanged and its
    purge clock is never refreshed.
    """
    with engine.connect() as conn:
        current = _fetch_deleted_at(conn, item_id)
    if current is not None:
        return get_item_for_trash(engine, item_id)
    return _apply_deleted_at(
        library, engine, item_id, _resolve_now(now), actor=actor, action="item.trashed"
    )


def restore_item(
    library: Path,
    engine: Engine,
    item_id: str,
    *,
    actor: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Resurrect one trashed Item exactly as it was (memberships intact).

    Idempotent: restoring a live Item is a no-op.
    """
    _ = _resolve_now(now)
    with engine.connect() as conn:
        current = _fetch_deleted_at(conn, item_id)
    if current is None:
        return get_item_for_trash(engine, item_id)
    return _apply_deleted_at(library, engine, item_id, None, actor=actor, action="item.restored")


def purge_at_for(deleted_at: datetime) -> datetime:
    """Instant at which a trashed Item becomes purge-eligible (deleted + 30d)."""
    return deleted_at + timedelta(days=RETENTION_DAYS)


def _aware(moment: datetime) -> datetime:
    """Instant as aware UTC (naive stamps are read as UTC, never local)."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def is_purge_eligible(deleted_at: datetime, now: datetime) -> bool:
    """Single purge boundary (#28): eligible iff purge_at <= now (exactly-30d counts)."""
    return purge_at_for(_aware(deleted_at)) <= _aware(now)


@dataclass
class PurgeResult:
    """Outcome of a bulk purge: purged ids plus per-Item failures (#28).

    A failure for one Item is recorded here and never stops the rest.
    """

    purged_ids: list[str] = field(default_factory=list)
    failures: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict:
        """JSON-ready purge result (recorded on the daily job row)."""
        return {"purged_ids": list(self.purged_ids), "failures": dict(self.failures)}


def list_trash(engine: Engine, *, limit: int = 50, offset: int = 0) -> tuple[list[dict], int]:
    """One page of trashed Items (oldest first = purge soonest) plus the total."""
    with engine.connect() as conn:
        total = int(
            conn.execute(
                select(func.count()).select_from(items).where(items.c.deleted_at.is_not(None))
            ).scalar_one()
        )
        ids = list(
            conn.execute(
                select(items.c.id)
                .where(items.c.deleted_at.is_not(None))
                .order_by(items.c.deleted_at, items.c.id)
                .limit(limit)
                .offset(offset)
            ).scalars()
        )
    return [get_item_for_trash(engine, str(item_id)) for item_id in ids], total


def purge_preview(engine: Engine, *, now: datetime | None = None) -> dict:
    """Dry-run counts for empty-trash / the daily job: all trashed vs eligible (#28).

    Eligibility is `is_purge_eligible` per row — the same boundary the
    purge path uses, so preview and purge can never disagree.
    """
    moment = _resolve_now(now)
    with engine.connect() as conn:
        rows = conn.execute(
            select(items.c.deleted_at, items.c.size_bytes).where(items.c.deleted_at.is_not(None))
        ).all()
    eligible = [(deleted, size) for deleted, size in rows if is_purge_eligible(deleted, moment)]
    return {
        "trashed_count": len(rows),
        "trashed_bytes": sum(int(size or 0) for _deleted, size in rows),
        "eligible_count": len(eligible),
        "eligible_bytes": sum(int(size or 0) for _deleted, size in eligible),
    }


def _scrub_board_refs(library: Path, item_id: str) -> None:
    """Drop registry Board Spot entries referencing a purged Item.

    Uses the real Spot shape (P9): a Board entry's `spots` list holds
    Spot dicts keyed by spot id with an `item_id` column. Entries whose
    `item_id` is the purged Item are dropped — the remembered-Spot
    restore window closes here. DB `spots` rows are deleted in
    `purge_item`'s transaction. The registry is rewritten only when
    something changed.
    """

    def _scrub(registry: dict) -> None:
        """Drop Board Spot entries for this Item (under the registry lock)."""
        for board in registry.get("boards") or []:
            if not isinstance(board, dict):
                continue
            entries = board.get("spots")
            if not isinstance(entries, list):
                continue
            board["spots"] = [
                entry
                for entry in entries
                if not (isinstance(entry, dict) and entry.get("item_id") == item_id)
            ]

    mutate_registry(Path(library), _scrub)


def purge_item(
    library: Path,
    engine: Engine,
    item_id: str,
    *,
    actor: str | None = None,
    now: datetime | None = None,
) -> str:
    """Hard-delete one Item: files+meta, then every projection row.

    Files go first so a crash mid-purge leaves a retryable projection row
    (a later purge re-runs to completion) rather than orphan files that a
    rebuild would resurrect. Returns the purged item id.
    """
    library = Path(library)
    moment = _resolve_now(now)
    with engine.connect() as conn:
        row = conn.execute(select(items.c.sha256).where(items.c.id == item_id)).mappings().first()
    if row is None:
        raise TrashNotFoundError(f"item not found: {item_id}")
    sha = str(row["sha256"])
    # Registry scrub first (its own lock, released), then the item lock
    # spans rmtree + DB delete: atomic_write_json mkdirs dirs on write,
    # so no meta writer may race the directory removal.
    _scrub_board_refs(library, item_id)
    target = item_dir_for(library, sha, item_id)
    with item_lock(library, item_id):
        if target.exists():
            shutil.rmtree(target)
        with engine.begin() as conn:
            # No stacks table exists yet: clear the opaque stack ref on siblings.
            conn.execute(update(items).where(items.c.stack_id == item_id).values(stack_id=None))
            # Real Spot shape (P9): purge closes the remembered-Spot window.
            conn.execute(delete(spots).where(spots.c.item_id == item_id))
            for table in (
                item_tags,
                item_folders,
                item_ai_state,
                embeddings,
                item_text,
                item_color_histograms,
            ):
                conn.execute(delete(table).where(table.c.item_id == item_id))
            conn.execute(
                update(jobs)
                .where(jobs.c.item_id == item_id, jobs.c.state == "queued")
                .values(state="cancelled", updated_at=moment)
            )
            conn.execute(
                insert(events).values(
                    id=new_ulid(),
                    actor=actor,
                    action="item.purged",
                    item_id=item_id,
                    batch_id=None,
                    payload={"sha256": sha},
                )
            )
            conn.execute(delete(items).where(items.c.id == item_id))
    return item_id


def _trashed_item_ids(engine: Engine, *, eligible_only: bool, now: datetime) -> list[str]:
    """Trashed Item ids, oldest first; eligible-only applies `is_purge_eligible` (#28)."""
    stmt = (
        select(items.c.id, items.c.deleted_at)
        .where(items.c.deleted_at.is_not(None))
        .order_by(items.c.deleted_at, items.c.id)
    )
    with engine.connect() as conn:
        rows = conn.execute(stmt).all()
    return [
        str(item_id)
        for item_id, deleted_at in rows
        if not eligible_only or is_purge_eligible(deleted_at, now)
    ]


def _purge_item_ids(
    library: Path,
    engine: Engine,
    item_ids: list[str],
    *,
    actor: str | None,
    moment: datetime,
) -> PurgeResult:
    """Purge each Item in isolation (#28): failures collected, the rest continue."""
    result = PurgeResult()
    for item_id in item_ids:
        try:
            result.purged_ids.append(purge_item(library, engine, item_id, actor=actor, now=moment))
        except Exception as exc:  # noqa: BLE001 - per-Item isolation is the point
            result.failures[item_id] = str(exc) or repr(exc)
            logger.exception("purge failed for item %s; continuing with the rest", item_id)
    return result


def purge_eligible(
    library: Path,
    engine: Engine,
    *,
    actor: str | None = "system:trash_purge",
    now: datetime | None = None,
) -> PurgeResult:
    """Hard-delete every purge-eligible Item (30d boundary, #28).

    Per-Item isolated: one failure is recorded in `result.failures`
    and never stops the remaining Items from purging.
    """
    moment = _resolve_now(now)
    return _purge_item_ids(
        library,
        engine,
        _trashed_item_ids(engine, eligible_only=True, now=moment),
        actor=actor,
        moment=moment,
    )


def purge_all_trashed(
    library: Path,
    engine: Engine,
    *,
    actor: str | None = None,
    now: datetime | None = None,
) -> list[str]:
    """Hard-delete every trashed Item regardless of age (Owner empty-trash).

    Per-Item isolated like `purge_eligible`, but the HTTP caller needs a
    plain id list: any collected failure surfaces as one `TrashError`
    after every Item has been attempted.
    """
    moment = _resolve_now(now)
    result = _purge_item_ids(
        library,
        engine,
        _trashed_item_ids(engine, eligible_only=False, now=moment),
        actor=actor,
        moment=moment,
    )
    if result.failures:
        failed = ", ".join(f"{item_id}: {error}" for item_id, error in result.failures.items())
        raise TrashError(f"failed to purge {len(result.failures)} item(s): {failed}")
    return result.purged_ids


def ensure_daily_purge_job(
    engine: Engine,
    *,
    now: datetime | None = None,
    exclude_job_id: str | None = None,
    run_after: datetime | None = None,
) -> JobRecord:
    """Return the pending `trash_purge` job, enqueueing one when none is pending.

    Scheduler seam for the daily job: the light worker calls this at
    startup and the handler re-schedules +24h on completion, so exactly
    one purge run is ever outstanding. No separate scheduler daemon.

    `exclude_job_id` is the currently-running job itself (#28): without
    it the handler's finally would always find its own running row and
    never enqueue tomorrow's successor. `run_after` defers a newly
    enqueued job (the handler passes +24h); startup seeding passes
    nothing and keeps its immediate semantics.
    """
    _ = _resolve_now(now)
    stmt = (
        select(jobs.c.id)
        .where(jobs.c.kind == PURGE_KIND, jobs.c.state.in_(("queued", "running")))
        .order_by(jobs.c.created_at, jobs.c.id)
        .limit(1)
    )
    if exclude_job_id is not None:
        stmt = stmt.where(jobs.c.id != exclude_job_id)
    with engine.connect() as conn:
        pending = conn.execute(stmt).first()
    if pending is not None:
        return get_job(engine, str(pending[0]))
    try:
        return enqueue_job(engine, PURGE_KIND, payload={"trigger": "daily"}, run_after=run_after)
    except IntegrityError:
        # Lost the dedupe race (migration 0007 partial unique index): the
        # winner's row is the already-pending job — return it, never raise.
        with engine.connect() as conn:
            winner = conn.execute(stmt).first()
        if winner is None:
            raise
        return get_job(engine, str(winner[0]))


def _record_purge_result(engine: Engine, job: JobRecord, result: PurgeResult) -> None:
    """Persist the handler result on the job row (#28: failures are recorded).

    Merged into the running job's payload; `complete_job`/`fail_job`
    never overwrite payload, so the record survives either outcome.
    """
    payload = {**(job.payload or {}), "purge_result": result.to_dict()}
    with engine.begin() as conn:
        conn.execute(update(jobs).where(jobs.c.id == job.id).values(payload=payload))


def make_trash_purge_handler(
    engine: Engine,
    library: Path,
    *,
    now_provider: Callable[[], datetime] | None = None,
) -> Callable[[JobRecord], PurgeResult]:
    """Build the jobs handler for kind=trash_purge bound to engine/library.

    The successor is enqueued in `finally` (#28) — excluding this job —
    so the chain survives the purge raising, failing every attempt, or
    the enqueue itself transiently failing (the worker's throttled
    self-heal tick is the backstop for that last case). A purge
    exception still propagates after the successor attempt, so the
    jobs machinery retries/fails this job with `last_error` recorded.
    Per-Item failures are isolated by `purge_eligible` and recorded
    in the returned result (and on the job row), never raised here.
    """

    def handle(job: JobRecord) -> PurgeResult:
        """Purge eligible Items, record the result, always chain tomorrow's run."""
        moment = now_provider() if now_provider is not None else datetime.now(UTC)
        try:
            result = purge_eligible(library, engine, now=moment)
            _record_purge_result(engine, job, result)
            if result.failures:
                logger.warning(
                    "daily purge recorded %d per-item failure(s): %s",
                    len(result.failures),
                    result.failures,
                )
            return result
        finally:
            try:
                ensure_daily_purge_job(
                    engine,
                    now=moment,
                    exclude_job_id=job.id,
                    run_after=moment + timedelta(days=1),
                )
            except Exception:  # noqa: BLE001 - never mask the purge outcome; tick heals
                logger.exception("could not enqueue successor daily purge job")

    return handle


def register_trash_purge_handler(
    engine: Engine,
    library: Path,
    *,
    now_provider: Callable[[], datetime] | None = None,
) -> Callable[[JobRecord], PurgeResult]:
    """Register (replacing any stub) the trash_purge handler in HANDLERS."""
    handler = make_trash_purge_handler(engine, library, now_provider=now_provider)
    register_handler(PURGE_KIND, handler)
    return handler
