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
- Stack/link/Board refs: no `stacks`, `item_links`, `boards` or `spots`
  tables exist yet (v2). The only stack ref in the schema is the opaque
  `items.stack_id` column, cleared on any sibling pointing at the purged
  Item. The registry `boards` list (empty stub today) is scrubbed of any
  spot/item entry referencing the purged Item, closing the remembered-Spot
  restore window at purge. Both hooks are no-ops until those features land.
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

import json
import shutil
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, delete, func, insert, select, update
from sqlalchemy.engine import Connection

from nagame import taxonomy
from nagame.jobs import JobRecord, enqueue_job, get_job, register_handler
from nagame.store import (
    item_dir_for,
    load_registry,
    new_ulid,
    save_registry,
    write_item_meta_first,
)
from nagame.tables import (
    embeddings,
    events,
    item_ai_state,
    item_folders,
    item_tags,
    item_text,
    items,
    jobs,
)
from nagame.taxonomy import TaxonomyNotFoundError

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


def _apply_deleted_at(
    library: Path,
    engine: Engine,
    item_id: str,
    deleted_at: datetime | None,
    *,
    actor: str | None,
    action: str,
) -> dict:
    """Write `deleted_at` to meta.json (truth) first, then the projection + event."""
    library = Path(library)
    with engine.connect() as conn:
        row = conn.execute(select(items.c.sha256).where(items.c.id == item_id)).mappings().first()
        if row is None:
            raise TrashNotFoundError(f"item not found: {item_id}")
        sha = str(row["sha256"])
    item_dir = item_dir_for(library, sha, item_id)
    meta: dict[str, Any] = json.loads((item_dir / "meta.json").read_text(encoding="utf-8"))
    meta["deleted_at"] = deleted_at.isoformat() if deleted_at is not None else None

    def _project() -> None:
        """Projection + event transaction, run after meta.json lands (S5)."""
        with engine.begin() as conn:
            conn.execute(update(items).where(items.c.id == item_id).values(deleted_at=deleted_at))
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

    write_item_meta_first(item_dir, meta, _project)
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


def _purge_cutoff(now: datetime) -> datetime:
    """Items trashed before this instant are purge-eligible."""
    return now - timedelta(days=RETENTION_DAYS)


def purge_preview(engine: Engine, *, now: datetime | None = None) -> dict:
    """Dry-run counts for empty-trash / the daily job: all trashed vs eligible."""
    moment = _resolve_now(now)
    cutoff = _purge_cutoff(moment)
    with engine.connect() as conn:
        trashed_count, trashed_bytes = conn.execute(
            select(func.count(), func.coalesce(func.sum(items.c.size_bytes), 0)).where(
                items.c.deleted_at.is_not(None)
            )
        ).one()
        eligible_count, eligible_bytes = conn.execute(
            select(func.count(), func.coalesce(func.sum(items.c.size_bytes), 0)).where(
                items.c.deleted_at.is_not(None), items.c.deleted_at < cutoff
            )
        ).one()
    return {
        "trashed_count": int(trashed_count),
        "trashed_bytes": int(trashed_bytes),
        "eligible_count": int(eligible_count),
        "eligible_bytes": int(eligible_bytes),
    }


def _scrub_board_refs(library: Path, item_id: str) -> None:
    """Drop registry Board spot/item entries referencing a purged Item.

    Boards are a v2 feature (the registry list is an empty stub today);
    this is the purge cascade hook: the remembered-Spot restore window
    closes here. Shapes handled: `spots`/`items` lists of dicts carrying
    `item_id`/`itemId`/`item`, bare id lists (`item_ids`), and a board-level
    `cover_item_id`. The registry is rewritten only when something changed.
    """
    registry = load_registry(Path(library))
    boards = registry.get("boards") or []
    changed = False
    for board in boards:
        if not isinstance(board, dict):
            continue
        for key in ("spots", "items", "item_ids"):
            entries = board.get(key)
            if not isinstance(entries, list):
                continue
            kept: list[Any] = []
            for entry in entries:
                if isinstance(entry, dict):
                    ref = entry.get("item_id", entry.get("itemId", entry.get("item")))
                    if ref == item_id:
                        changed = True
                        continue
                elif entry == item_id:
                    changed = True
                    continue
                kept.append(entry)
            if len(kept) != len(entries):
                board[key] = kept
        if board.get("cover_item_id") == item_id:
            board["cover_item_id"] = None
            changed = True
    if changed:
        save_registry(Path(library), registry)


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
    _scrub_board_refs(library, item_id)
    target = item_dir_for(library, sha, item_id)
    if target.exists():
        shutil.rmtree(target)
    with engine.begin() as conn:
        # No stacks table exists yet: clear the opaque stack ref on siblings.
        conn.execute(update(items).where(items.c.stack_id == item_id).values(stack_id=None))
        for table in (item_tags, item_folders, item_ai_state, embeddings, item_text):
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
    """Trashed Item ids, oldest first; eligible-only applies the 30d cutoff."""
    stmt = (
        select(items.c.id)
        .where(items.c.deleted_at.is_not(None))
        .order_by(items.c.deleted_at, items.c.id)
    )
    if eligible_only:
        stmt = stmt.where(items.c.deleted_at < _purge_cutoff(now))
    with engine.connect() as conn:
        return [str(v) for v in conn.execute(stmt).scalars()]


def purge_eligible(
    library: Path,
    engine: Engine,
    *,
    actor: str | None = "system:trash_purge",
    now: datetime | None = None,
) -> list[str]:
    """Hard-delete every Item trashed more than 30 days ago. Returns purged ids."""
    moment = _resolve_now(now)
    return [
        purge_item(library, engine, item_id, actor=actor, now=moment)
        for item_id in _trashed_item_ids(engine, eligible_only=True, now=moment)
    ]


def purge_all_trashed(
    library: Path,
    engine: Engine,
    *,
    actor: str | None = None,
    now: datetime | None = None,
) -> list[str]:
    """Hard-delete every trashed Item regardless of age (Owner empty-trash)."""
    moment = _resolve_now(now)
    return [
        purge_item(library, engine, item_id, actor=actor, now=moment)
        for item_id in _trashed_item_ids(engine, eligible_only=False, now=moment)
    ]


def ensure_daily_purge_job(engine: Engine, *, now: datetime | None = None) -> JobRecord:
    """Return the pending `trash_purge` job, enqueueing one when none is pending.

    Scheduler seam for the daily job: the light worker calls this at
    startup and the handler re-schedules +24h on completion, so exactly
    one purge run is ever outstanding. No separate scheduler daemon.
    """
    with engine.connect() as conn:
        pending = conn.execute(
            select(jobs.c.id)
            .where(jobs.c.kind == PURGE_KIND, jobs.c.state.in_(("queued", "running")))
            .order_by(jobs.c.created_at, jobs.c.id)
            .limit(1)
        ).first()
    if pending is not None:
        return get_job(engine, str(pending[0]))
    return enqueue_job(engine, PURGE_KIND, payload={"trigger": "daily"})


def make_trash_purge_handler(
    engine: Engine,
    library: Path,
    *,
    now_provider: Callable[[], datetime] | None = None,
) -> Callable[[JobRecord], None]:
    """Build the jobs handler for kind=trash_purge bound to engine/library."""

    def handle(job: JobRecord) -> None:
        """Purge Items past the 30-day retention, then schedule tomorrow's run."""
        _ = job
        moment = now_provider() if now_provider is not None else datetime.now(UTC)
        purge_eligible(library, engine, now=moment)
        enqueue_job(
            engine,
            PURGE_KIND,
            payload={"trigger": "daily"},
            run_after=moment + timedelta(days=1),
        )

    return handle


def register_trash_purge_handler(
    engine: Engine,
    library: Path,
    *,
    now_provider: Callable[[], datetime] | None = None,
) -> Callable[[JobRecord], None]:
    """Register (replacing any stub) the trash_purge handler in HANDLERS."""
    handler = make_trash_purge_handler(engine, library, now_provider=now_provider)
    register_handler(PURGE_KIND, handler)
    return handler
