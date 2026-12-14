"""Trash lifecycle seam (#13): soft-delete, restore-as-was, 30d purge, hard delete.

Service layer + HTTP adapter against real Postgres + a temp library (the
established harness). Re-import-while-trashed behavior is established here:
identical bytes find the trashed Item by SHA, append SourceProvenance, and
the Item stays trashed until an explicit restore surfaces the new origin.
"""

import json
import struct
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, insert, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from nagame import auth_service, trash
from nagame.config import Settings
from nagame.ingest import execute_import, verify_library
from nagame.jobs import clear_job, get_job, lane_for_kind, process_next, register_handler, run_loop
from nagame.main import create_app
from nagame.search import search_items
from nagame.store import item_dir_for, new_ulid
from nagame.tables import boards, items, jobs, spots
from nagame.taxonomy import create_tag, update_item_metadata

PASSWORD = "correct horse battery staple"
EMPTY_AST: dict[str, Any] = {"all": [], "any": [], "none": [], "schema_version": 1}


def png_bytes(width: int = 3, height: int = 5) -> bytes:
    """Minimal PNG: signature + IHDR chunk declaring width/height."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", len(ihdr))
        + b"IHDR"
        + ihdr
        + b"\x00\x00\x00\x00"
        + b"\x00" * 16
    )


@pytest.fixture(autouse=True)
def clean_projection(migrated_engine: Engine) -> None:
    """Truncate projection tables between tests (taxonomy-fixture pattern)."""
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE smart_folders, spots, boards, item_tags, item_folders, "
                "item_ai_state, embeddings, item_text, tag_group_members, jobs, "
                "lane_controls, events, items, folders, tags, tag_aliases, "
                "tag_groups, models RESTART IDENTITY CASCADE"
            )
        )


@pytest.fixture()
def make_client(
    clean_auth_db: sessionmaker[Session], database_url: str, library_path: Path
) -> Callable[..., TestClient]:
    """Build a TestClient (https so Secure cookies flow) against the test DB."""

    def _make(**overrides: object) -> TestClient:
        settings = Settings(
            database_url=database_url,
            library_path=str(library_path),
            **overrides,  # type: ignore[arg-type]
        )
        return TestClient(create_app(settings), base_url="https://testserver")

    return _make


def login(client: TestClient) -> dict[str, str]:
    """Log the seeded Owner in; return the CSRF header set."""
    response = client.post("/auth/login", json={"username": "alice", "password": PASSWORD})
    assert response.status_code == 200, response.text
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    return {"X-CSRF-Token": csrf}


def make_token(client: TestClient, headers: dict[str, str], scope: str) -> str:
    """Create one API token via the Owner session; return its raw value."""
    created = client.post("/auth/tokens", json={"name": scope, "scope": scope}, headers=headers)
    assert created.status_code == 201, created.text
    return str(created.json()["token"])


@pytest.fixture()
def seeded(
    clean_auth_db: sessionmaker[Session],
    migrated_engine: Engine,
    library_path: Path,
    tmp_path: Path,
) -> dict[str, Any]:
    """Owner + three imported Items; item 0 curated (favorite/tag/notes/title)."""
    with clean_auth_db() as db:
        auth_service.create_owner(db, "alice", PASSWORD)
    create_tag(library_path, migrated_engine, "wallpaper")
    ids: list[str] = []
    for index, name in enumerate(("one", "two", "three")):
        src = tmp_path / f"src-{name}"
        (src / "a").mkdir(parents=True)
        (src / "a" / f"{name}.png").write_bytes(png_bytes(width=3 + index))
        result = execute_import(
            src, library=library_path, engine=migrated_engine, batch_id=f"b-{name}"
        )
        assert result.errors == []
        ids.append(str(result.items[0]["item_id"]))
    update_item_metadata(
        library_path,
        migrated_engine,
        ids[0],
        {
            "title": "Curated One",
            "notes": "keep me",
            "favorite": True,
            "tags": ["wallpaper"],
            "source_url": "https://example.com/one",
        },
        actor="alice",
    )
    return {"item_ids": ids}


def item_dir(library_path: Path, engine: Engine, item_id: str) -> Path:
    """Filesystem dir for one Item (via its projection row)."""
    with engine.connect() as conn:
        sha = conn.execute(select(items.c.sha256).where(items.c.id == item_id)).scalar_one()
    return item_dir_for(library_path, sha, item_id)


def deleted_at_of(engine: Engine, item_id: str) -> datetime | None:
    """Projection deleted_at for one Item (None when live or purged)."""
    with engine.connect() as conn:
        return conn.execute(
            select(items.c.deleted_at).where(items.c.id == item_id)
        ).scalar_one_or_none()


def test_purge_scrubs_board_spots_in_registry_and_projection(
    migrated_engine: Engine, library_path: Path, seeded: dict[str, Any]
) -> None:
    """Purge drops the Item's Spot from registry (real shape) and DB (#26)."""
    e = migrated_engine
    item_id = seeded["item_ids"][0]
    board_id, spot_id = new_ulid(), new_ulid()
    with e.begin() as conn:
        conn.execute(insert(boards).values(id=board_id, name="Mood"))
        conn.execute(
            insert(spots).values(
                id=spot_id,
                board_id=board_id,
                item_id=item_id,
                type="image",
                x=0.1,
                y=0.2,
                w=0.3,
                h=0.4,
            )
        )
    # Regenerate library.json through the serializer path (real board shape).
    (library_path / "library.json").unlink()
    verify_library(library_path, engine=e, repair=True)
    registry = json.loads((library_path / "library.json").read_text())
    assert registry["boards"][0]["spots"][0]["item_id"] == item_id

    trash.trash_item(library_path, e, item_id)
    trash.purge_item(library_path, e, item_id)

    registry = json.loads((library_path / "library.json").read_text())
    assert registry["boards"][0]["spots"] == []
    with e.connect() as conn:
        assert conn.execute(select(spots.c.id)).scalars().all() == []
        assert str(conn.execute(select(boards.c.id)).scalar_one()) == board_id


# --- soft-delete / restore (service) ------------------------------------------


def test_trash_then_restore_round_trips_as_was(
    migrated_engine: Engine, library_path: Path, seeded: dict[str, Any]
) -> None:
    item_id = seeded["item_ids"][0]
    before = trash.get_item_for_trash(migrated_engine, item_id)

    trashed = trash.trash_item(library_path, migrated_engine, item_id, actor="alice")
    assert trashed["deleted_at"] is not None
    first_trashed_at = trashed["deleted_at"]
    # Idempotent: re-trashing is a no-op and never refreshes the purge clock.
    again = trash.trash_item(library_path, migrated_engine, item_id, actor="alice")
    assert again["deleted_at"] == first_trashed_at
    # Excluded from search immediately.
    assert search_items(migrated_engine, EMPTY_AST).total == 2

    restored = trash.restore_item(library_path, migrated_engine, item_id, actor="alice")
    assert restored["deleted_at"] is None
    # Restore-as-was: memberships, tags, Favorite, notes all intact.
    assert restored["title"] == before["title"] == "Curated One"
    assert restored["notes"] == "keep me"
    assert restored["source_url"] == "https://example.com/one"
    assert restored["favorite"] is True
    assert restored["tags"] == ["wallpaper"]
    assert restored["folder_ids"] == before["folder_ids"]
    assert search_items(migrated_engine, EMPTY_AST).total == 3
    # Restoring a live Item is a no-op.
    assert trash.restore_item(library_path, migrated_engine, item_id)["deleted_at"] is None


def test_trash_unknown_item_raises(
    migrated_engine: Engine, library_path: Path, seeded: dict[str, Any]
) -> None:
    with pytest.raises(trash.TrashNotFoundError):
        trash.trash_item(library_path, migrated_engine, "01UNKNOWNUNKNOWNUNKNOWN1")
    with pytest.raises(trash.TrashNotFoundError):
        trash.restore_item(library_path, migrated_engine, "01UNKNOWNUNKNOWNUNKNOWN1")


# --- purge (service + daily job) -----------------------------------------------


def test_purge_eligible_only_after_30d_and_deletes_files_and_projection(
    migrated_engine: Engine, library_path: Path, seeded: dict[str, Any]
) -> None:
    old_id, young_id, live_id = seeded["item_ids"]
    now = datetime.now(UTC)
    trash.trash_item(library_path, migrated_engine, old_id, now=now - timedelta(days=31))
    trash.trash_item(library_path, migrated_engine, young_id, now=now - timedelta(days=2))
    # A sibling stack ref pointing at the old Item must be cleaned at purge.
    with migrated_engine.begin() as conn:
        conn.execute(update(items).where(items.c.id == live_id).values(stack_id=old_id))
    doomed_dir = item_dir(library_path, migrated_engine, old_id)
    assert (doomed_dir / "meta.json").is_file()
    assert (doomed_dir / "original.png").is_file()

    purged = trash.purge_eligible(library_path, migrated_engine, now=now)
    assert purged.purged_ids == [old_id]
    assert purged.failures == {}
    assert not doomed_dir.exists()  # files + meta + derivatives gone
    with migrated_engine.begin() as conn:
        assert conn.execute(select(items).where(items.c.id == old_id)).first() is None
        assert (
            conn.execute(
                text("SELECT count(*) FROM item_tags WHERE item_id = :i"), {"i": old_id}
            ).scalar()
            == 0
        )
        assert (
            conn.execute(
                text("SELECT count(*) FROM item_folders WHERE item_id = :i"), {"i": old_id}
            ).scalar()
            == 0
        )
        # The stack ref (no stacks table exists yet) is cleared, sibling survives.
        stack_id = conn.execute(select(items.c.stack_id).where(items.c.id == live_id)).scalar_one()
        assert stack_id is None
        # Queued preview work for the purged Item is cancelled, not left to fail.
        job_states = (
            conn.execute(
                select(jobs.c.state).where(jobs.c.item_id == old_id, jobs.c.kind == "preview")
            )
            .scalars()
            .all()
        )
        assert all(state == "cancelled" for state in job_states)
    # Young trashed + live Items survive; purge is idempotent.
    assert deleted_at_of(migrated_engine, young_id) is not None
    assert deleted_at_of(migrated_engine, live_id) is None
    assert trash.purge_eligible(library_path, migrated_engine, now=now).purged_ids == []


def test_daily_purge_job_handler_and_scheduler_seam(
    migrated_engine: Engine, library_path: Path, seeded: dict[str, Any]
) -> None:
    assert lane_for_kind("trash_purge") == "light"
    item_id = seeded["item_ids"][0]
    past = datetime.now(UTC) - timedelta(days=40)
    trash.trash_item(library_path, migrated_engine, item_id, now=past)

    # Scheduler seam: ensuring the daily job never duplicates a pending one.
    first = trash.ensure_daily_purge_job(migrated_engine)
    second = trash.ensure_daily_purge_job(migrated_engine)
    assert second.id == first.id
    assert first.kind == "trash_purge"
    assert first.lane == "light"

    handler = trash.register_trash_purge_handler(migrated_engine, library_path)
    # Drain the light lane like the real worker (queued previews claim first).
    record = None
    for _ in range(10):
        claimed = process_next(
            migrated_engine,
            "light",
            "worker-test",
            handlers={"preview": lambda _job: None, "trash_purge": handler},
        )
        if claimed is not None and claimed.kind == "trash_purge":
            record = claimed
            break
    assert record is not None and record.state == "done"
    assert deleted_at_of(migrated_engine, item_id) is None
    with migrated_engine.connect() as conn:
        assert conn.execute(select(items).where(items.c.id == item_id)).first() is None
    # The handler schedules tomorrow's run.
    nxt = trash.ensure_daily_purge_job(migrated_engine)
    assert nxt.id != first.id
    assert nxt.run_after is not None and nxt.run_after > datetime.now(UTC)


def test_boundary_exactly_30d_eligible_in_preview_and_purge(
    migrated_engine: Engine, library_path: Path, seeded: dict[str, Any]
) -> None:
    """#28: exactly-30d is eligible everywhere — one boundary source."""
    item_id = seeded["item_ids"][0]
    deleted = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    moment = deleted + timedelta(days=30)
    trash.trash_item(library_path, migrated_engine, item_id, now=deleted)

    assert trash.is_purge_eligible(deleted, moment) is True
    assert trash.is_purge_eligible(deleted, moment - timedelta(seconds=1)) is False
    assert trash.is_purge_eligible(deleted, moment + timedelta(seconds=1)) is True

    assert (
        trash.purge_preview(migrated_engine, now=moment - timedelta(seconds=1))["eligible_count"]
        == 0
    )
    assert trash.purge_preview(migrated_engine, now=moment)["eligible_count"] == 1

    result = trash.purge_eligible(library_path, migrated_engine, now=moment)
    assert result.purged_ids == [item_id]
    assert result.failures == {}
    with migrated_engine.connect() as conn:
        assert conn.execute(select(items).where(items.c.id == item_id)).first() is None


def test_purge_eligible_per_item_failure_does_not_stop_rest(
    migrated_engine: Engine,
    library_path: Path,
    seeded: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#28: one Item's purge failure is collected; the rest still purge."""
    first_id, second_id, _live_id = seeded["item_ids"]
    now = datetime.now(UTC)
    trash.trash_item(library_path, migrated_engine, first_id, now=now - timedelta(days=40))
    trash.trash_item(library_path, migrated_engine, second_id, now=now - timedelta(days=39))
    doomed_dir = item_dir(library_path, migrated_engine, first_id)

    original_purge_item = trash.purge_item

    def flaky_purge_item(library: Path, engine: Engine, item_id: str, **kwargs: Any) -> str:
        """Fail only the oldest Item, delegate everything else."""
        if item_id == first_id:
            raise RuntimeError("boom-first")
        return original_purge_item(library, engine, item_id, **kwargs)

    monkeypatch.setattr(trash, "purge_item", flaky_purge_item)
    result = trash.purge_eligible(library_path, migrated_engine, now=now)
    assert result.purged_ids == [second_id]
    assert result.failures == {first_id: "boom-first"}
    # The failed Item survives intact for the next run; the rest are gone.
    assert doomed_dir.is_dir()
    assert deleted_at_of(migrated_engine, first_id) is not None
    with migrated_engine.connect() as conn:
        assert conn.execute(select(items).where(items.c.id == second_id)).first() is None

    monkeypatch.setattr(trash, "purge_item", original_purge_item)
    retry = trash.purge_eligible(library_path, migrated_engine, now=now)
    assert retry.purged_ids == [first_id]
    assert retry.failures == {}
    assert not doomed_dir.exists()


def _pending_purge_jobs(engine: Engine) -> list[str]:
    """Ids of queued/running trash_purge jobs, oldest first."""
    with engine.connect() as conn:
        return [
            str(v)
            for v in conn.execute(
                select(jobs.c.id)
                .where(jobs.c.kind == "trash_purge", jobs.c.state.in_(("queued", "running")))
                .order_by(jobs.c.created_at, jobs.c.id)
            ).scalars()
        ]


def _drain_purge_job(engine: Engine, handler: Callable, *, now: datetime) -> Any:
    """Process the light lane until the trash_purge job is done/failed (#28 chain)."""
    moment = now
    record = None
    for _ in range(30):
        claimed = process_next(
            engine,
            "light",
            "worker-test",
            handlers={"preview": lambda _job: None, "trash_purge": handler},
            now=moment,
            backoff_base_seconds=1.0,
        )
        if claimed is None:
            break
        if claimed.kind == "trash_purge":
            record = claimed
            if claimed.run_after is not None:
                moment = claimed.run_after
            if claimed.state in ("done", "failed"):
                break
    return record


def test_ensure_daily_purge_job_excluding_current_enqueues_successor(
    migrated_engine: Engine,
) -> None:
    """#28: dedupe excludes the running job itself, then dedupes the successor.

    The successor is deferred (+24h, as the handler passes): the 0007
    partial unique index dedupes immediate pending purges, while a
    deferred successor may coexist with the running job spawning it.
    """
    current = trash.ensure_daily_purge_job(migrated_engine)
    run_after = datetime.now(UTC) + timedelta(days=1)
    successor = trash.ensure_daily_purge_job(
        migrated_engine, exclude_job_id=current.id, run_after=run_after
    )
    assert successor.id != current.id
    assert successor.kind == "trash_purge"
    again = trash.ensure_daily_purge_job(
        migrated_engine, exclude_job_id=current.id, run_after=run_after
    )
    assert again.id == successor.id
    assert _pending_purge_jobs(migrated_engine) == [current.id, successor.id] or set(
        _pending_purge_jobs(migrated_engine)
    ) == {current.id, successor.id}


def test_handler_raises_three_times_failed_and_successor_pending(
    migrated_engine: Engine, library_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#28: handler raising on every attempt fails the job, successor still queued."""
    job = trash.ensure_daily_purge_job(migrated_engine)
    handler = trash.make_trash_purge_handler(migrated_engine, library_path)

    def boom(*_args: Any, **_kwargs: Any) -> Any:
        """Purge itself is down on every attempt."""
        raise RuntimeError("purge down")

    monkeypatch.setattr(trash, "purge_eligible", boom)
    register_handler("trash_purge", handler)
    record = _drain_purge_job(migrated_engine, handler, now=datetime.now(UTC))

    assert record is not None and record.id == job.id
    assert record.state == "failed"
    assert record.attempts == 3
    assert record.last_error is not None and "purge down" in record.last_error
    pending = _pending_purge_jobs(migrated_engine)
    assert len(pending) == 1
    assert pending[0] != job.id
    assert trash.ensure_daily_purge_job(migrated_engine).id == pending[0]


def test_handler_records_per_item_failures_in_job_result(
    migrated_engine: Engine,
    library_path: Path,
    seeded: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#28: per-Item failures land in the handler result (job payload), rest purge."""
    first_id, second_id, _live_id = seeded["item_ids"]
    now = datetime.now(UTC)
    trash.trash_item(library_path, migrated_engine, first_id, now=now - timedelta(days=40))
    trash.trash_item(library_path, migrated_engine, second_id, now=now - timedelta(days=39))

    original_purge_item = trash.purge_item

    def flaky_purge_item(library: Path, engine: Engine, item_id: str, **kwargs: Any) -> str:
        """Fail only the oldest Item, delegate everything else."""
        if item_id == first_id:
            raise RuntimeError("boom-first")
        return original_purge_item(library, engine, item_id, **kwargs)

    monkeypatch.setattr(trash, "purge_item", flaky_purge_item)
    job = trash.ensure_daily_purge_job(migrated_engine)
    handler = trash.make_trash_purge_handler(migrated_engine, library_path)
    record = _drain_purge_job(migrated_engine, handler, now=now)

    assert record is not None and record.id == job.id
    assert record.state == "done"
    result = get_job(migrated_engine, job.id).payload.get("purge_result", {})
    assert result.get("purged_ids") == [second_id]
    assert result.get("failures") == {first_id: "boom-first"}
    # Successor was enqueued in finally despite the per-Item failure.
    pending = _pending_purge_jobs(migrated_engine)
    assert len(pending) == 1 and pending[0] != job.id


def test_enqueue_failure_once_is_healed_by_loop_on_tick(
    migrated_engine: Engine,
    library_path: Path,
    seeded: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#28: purge ok but successor enqueue fails once -> loop tick recreates chain."""
    item_id = seeded["item_ids"][0]
    trash.trash_item(
        library_path, migrated_engine, item_id, now=datetime.now(UTC) - timedelta(days=40)
    )
    job = trash.ensure_daily_purge_job(migrated_engine)
    handler = trash.make_trash_purge_handler(migrated_engine, library_path)

    real_ensure = trash.ensure_daily_purge_job
    calls = {"count": 0}

    def flaky_ensure(engine: Engine, **kwargs: Any) -> Any:
        """Fail the handler's successor enqueue exactly once, then delegate."""
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("enqueue down")
        return real_ensure(engine, **kwargs)

    monkeypatch.setattr(trash, "ensure_daily_purge_job", flaky_ensure)
    record = _drain_purge_job(migrated_engine, handler, now=datetime.now(UTC))
    assert record is not None and record.id == job.id
    assert record.state == "done"  # the purge itself succeeded; enqueue failure is healed
    with migrated_engine.connect() as conn:
        assert conn.execute(select(items).where(items.c.id == item_id)).first() is None
    assert _pending_purge_jobs(migrated_engine) == []

    monkeypatch.setattr(trash, "ensure_daily_purge_job", real_ensure)

    def heal_tick() -> None:
        """Recreate the daily purge chain on this loop tick."""
        trash.ensure_daily_purge_job(migrated_engine)

    run_loop(
        migrated_engine,
        "light",
        "worker-test",
        handlers={"preview": lambda _job: None, "trash_purge": handler},
        poll_seconds=0.01,
        max_iterations=1,
        on_tick=heal_tick,
    )
    pending = _pending_purge_jobs(migrated_engine)
    assert len(pending) == 1 and pending[0] != job.id


def test_clear_successor_is_recreated_by_throttled_self_heal(
    migrated_engine: Engine, library_path: Path, seeded: dict[str, Any]
) -> None:
    """#28: cleared successor is recreated by the worker tick, throttled >=1h."""
    from nagame.worker import make_daily_purge_self_heal

    item_id = seeded["item_ids"][0]
    trash.trash_item(
        library_path, migrated_engine, item_id, now=datetime.now(UTC) - timedelta(days=40)
    )
    job = trash.ensure_daily_purge_job(migrated_engine)
    handler = trash.make_trash_purge_handler(migrated_engine, library_path)
    record = _drain_purge_job(migrated_engine, handler, now=datetime.now(UTC))
    assert record is not None and record.state == "done"
    successor = _pending_purge_jobs(migrated_engine)[0]

    fake_now = [1000.0]
    heal = make_daily_purge_self_heal(migrated_engine, clock=lambda: fake_now[0])
    clear_job(migrated_engine, successor)
    run_loop(
        migrated_engine,
        "light",
        "worker-test",
        handlers={"preview": lambda _job: None, "trash_purge": handler},
        poll_seconds=0.01,
        max_iterations=1,
        on_tick=heal,
    )
    recreated = _pending_purge_jobs(migrated_engine)
    assert len(recreated) == 1 and recreated[0] not in (job.id, successor)

    # Throttle: a second clear inside the hour is not healed until it elapses.
    clear_job(migrated_engine, recreated[0])
    heal()
    assert _pending_purge_jobs(migrated_engine) == []
    fake_now[0] += 3601.0
    heal()
    healed = _pending_purge_jobs(migrated_engine)
    assert len(healed) == 1 and healed[0] not in (job.id, successor, recreated[0])


def test_purge_crash_windows_rerun_converges(
    migrated_engine: Engine,
    library_path: Path,
    seeded: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#28 (A1 protocol intact): crash after scrub / mid-rmtree / post-rmtree
    each leave a retryable state; rerunning purge converges (missing dir
    tolerated, row deleted)."""
    scrub_id, rmtree_id, after_id = seeded["item_ids"]
    now = datetime.now(UTC)
    for item_id in (scrub_id, rmtree_id, after_id):
        trash.trash_item(library_path, migrated_engine, item_id, now=now - timedelta(days=40))
    dirs = {
        item_id: item_dir(library_path, migrated_engine, item_id) for item_id in seeded["item_ids"]
    }

    # Window 1: crash after the registry scrub, before rmtree.
    original_scrub = trash._scrub_board_refs

    def scrub_then_crash(library: Path, item_id: str) -> None:
        """Scrub for real, then die before the item lock/rmtree."""
        original_scrub(library, item_id)
        if item_id == scrub_id:
            raise RuntimeError("crash after scrub")

    monkeypatch.setattr(trash, "_scrub_board_refs", scrub_then_crash)
    with pytest.raises(RuntimeError, match="crash after scrub"):
        trash.purge_item(library_path, migrated_engine, scrub_id)
    monkeypatch.setattr(trash, "_scrub_board_refs", original_scrub)
    assert dirs[scrub_id].is_dir()
    assert deleted_at_of(migrated_engine, scrub_id) is not None

    # Window 2: crash mid-rmtree (files gone, empty dir + DB row remain).
    real_rmtree = trash.shutil.rmtree

    def partial_rmtree(target: Path, *_args: Any, **_kwargs: Any) -> None:
        """Delete the files, then die leaving the directory behind."""
        for path in Path(target).iterdir():
            if path.is_file():
                path.unlink()
        raise RuntimeError("crash mid-rmtree")

    monkeypatch.setattr(trash.shutil, "rmtree", partial_rmtree)
    with pytest.raises(RuntimeError, match="crash mid-rmtree"):
        trash.purge_item(library_path, migrated_engine, rmtree_id)
    assert dirs[rmtree_id].is_dir()
    assert deleted_at_of(migrated_engine, rmtree_id) is not None

    # Window 3: crash after rmtree completed, before the DB delete.
    def rmtree_then_crash(target: Path, *args: Any, **kwargs: Any) -> None:
        """Remove the tree for real, then die before the DB transaction."""
        real_rmtree(target, *args, **kwargs)
        raise RuntimeError("crash after rmtree")

    monkeypatch.setattr(trash.shutil, "rmtree", rmtree_then_crash)
    with pytest.raises(RuntimeError, match="crash after rmtree"):
        trash.purge_item(library_path, migrated_engine, after_id)
    monkeypatch.setattr(trash.shutil, "rmtree", real_rmtree)
    assert not dirs[after_id].exists()
    assert deleted_at_of(migrated_engine, after_id) is not None

    # Rerun every window to completion.
    for item_id in (scrub_id, rmtree_id, after_id):
        assert trash.purge_item(library_path, migrated_engine, item_id) == item_id
        assert not dirs[item_id].exists()
        with migrated_engine.connect() as conn:
            assert conn.execute(select(items).where(items.c.id == item_id)).first() is None


def test_verify_repair_reaps_unadoptable_orphan_dirs(
    migrated_engine: Engine, library_path: Path, seeded: dict[str, Any]
) -> None:
    """#28: dir-without-DB-row orphans that cannot be adopted are removed on
    --repair and listed; valid unprojected dirs are adopted, DB-backed
    corrupt dirs are rewritten — never reaped."""
    valid_id, hash_id, db_backed_id = seeded["item_ids"]
    valid_dir = item_dir(library_path, migrated_engine, valid_id)
    hash_dir = item_dir(library_path, migrated_engine, hash_id)
    db_backed_dir = item_dir(library_path, migrated_engine, db_backed_id)

    # Valid but unprojected (crash between publish and DB insert).
    with migrated_engine.begin() as conn:
        conn.execute(text("DELETE FROM items WHERE id = :i"), {"i": valid_id})
    # Hash-mismatch orphan: meta sha tampered, then the row deleted.
    hash_meta = json.loads((hash_dir / "meta.json").read_text())
    hash_meta["sha256"] = "0" * 64
    (hash_dir / "meta.json").write_text(json.dumps(hash_meta))
    with migrated_engine.begin() as conn:
        conn.execute(text("DELETE FROM items WHERE id = :i"), {"i": hash_id})
    # Corrupt orphan: partial-rmtree leftover with no row at all.
    orphan_id = new_ulid()
    orphan_dir = item_dir_for(library_path, "a" * 64, orphan_id)
    orphan_dir.mkdir(parents=True)
    (orphan_dir / "meta.json").write_text("{not json")
    (orphan_dir / "original.png").write_bytes(png_bytes())
    # DB-backed corrupt meta: row present, so repair rewrites instead.
    (db_backed_dir / "meta.json").write_text("{not json")

    scan = verify_library(library_path, engine=migrated_engine)
    assert scan.ok is False
    assert orphan_id in scan.orphan_dirs
    assert hash_id in scan.orphan_dirs
    assert valid_id in scan.unprojected and valid_id not in scan.orphan_dirs
    assert db_backed_id in scan.corrupt_meta and db_backed_id not in scan.orphan_dirs

    repaired = verify_library(library_path, engine=migrated_engine, repair=True)
    assert not orphan_dir.exists()
    assert not hash_dir.exists()
    assert set(repaired.removed_orphans) == {orphan_id, hash_id}
    assert repaired.orphan_dirs == []
    # Adopted, not reaped.
    assert valid_dir.is_dir()
    with migrated_engine.connect() as conn:
        assert conn.execute(select(items).where(items.c.id == valid_id)).first() is not None
    # Rewritten from the DB, not reaped.
    assert db_backed_dir.is_dir()
    assert json.loads((db_backed_dir / "meta.json").read_text())["id"] == db_backed_id
    assert repaired.ok is True


def test_reimport_while_trashed_appends_provenance_and_stays_trashed(
    migrated_engine: Engine, library_path: Path, seeded: dict[str, Any], tmp_path: Path
) -> None:
    """Identical bytes find the trashed Item by SHA (documented behavior).

    The duplicate appends SourceProvenance (and unions drop-context
    memberships) but does NOT resurrect: the Item stays trashed until an
    explicit restore, which then surfaces the new origin.
    """
    item_id = seeded["item_ids"][0]
    trash.trash_item(library_path, migrated_engine, item_id, actor="alice")
    before = trash.get_item_for_trash(migrated_engine, item_id)
    assert search_items(migrated_engine, EMPTY_AST).total == 2

    again = tmp_path / "again"
    (again / "b").mkdir(parents=True)
    (again / "b" / "one-copy.png").write_bytes(png_bytes())
    result = execute_import(again, library=library_path, engine=migrated_engine, batch_id="b-again")
    assert result.errors == []
    assert result.new_items == 0
    assert result.items == [{"path": "b/one-copy.png", "item_id": item_id, "outcome": "duplicate"}]

    still = trash.get_item_for_trash(migrated_engine, item_id)
    assert still["deleted_at"] is not None  # stays trashed
    assert len(still["provenance"]) == len(before["provenance"]) + 1
    assert still["provenance"][-1]["origin_path"].endswith("one-copy.png")
    assert search_items(migrated_engine, EMPTY_AST).total == 2  # still excluded

    restored = trash.restore_item(library_path, migrated_engine, item_id)
    assert restored["deleted_at"] is None
    assert len(restored["provenance"]) == len(before["provenance"]) + 1
    assert search_items(migrated_engine, EMPTY_AST).total == 3


# --- HTTP seam -------------------------------------------------------------------


def test_trash_restore_and_list_endpoints(
    make_client: Callable[..., TestClient],
    migrated_engine: Engine,
    library_path: Path,
    seeded: dict[str, Any],
) -> None:
    client = make_client()
    headers = login(client)
    first_id, second_id, _third_id = seeded["item_ids"]

    # Read token cannot trash; session without CSRF cannot trash.
    read_raw = make_token(client, headers, "read")
    write_raw = make_token(client, headers, "write")
    assert (
        client.post(
            f"/items/{first_id}/trash",
            headers={"Authorization": f"Bearer {read_raw}"},
        ).status_code
        == 403
    )
    assert client.post(f"/items/{first_id}/trash").status_code == 403

    # Write token may trash (trash/restore are write-scope, never hard delete).
    bearer = make_client()
    trashed = bearer.post(
        f"/items/{first_id}/trash", headers={"Authorization": f"Bearer {write_raw}"}
    )
    assert trashed.status_code == 200, trashed.text
    assert trashed.json()["deleted_at"] is not None
    # Trashed vanishes from the live read path immediately.
    assert client.get(f"/items/{first_id}").status_code == 404

    # Bulk trash (session + CSRF), idempotent on re-trash.
    bulk = client.post(
        "/items/bulk-trash", json={"item_ids": [second_id, first_id]}, headers=headers
    )
    assert bulk.status_code == 200, bulk.text
    assert bulk.json() == {"item_ids": [second_id, first_id], "count": 2}
    missing = client.post(
        "/items/bulk-trash",
        json={"item_ids": ["01UNKNOWNUNKNOWNUNKNOWN1"]},
        headers=headers,
    )
    assert missing.status_code == 404

    listing = client.get("/trash", params={"limit": 1, "offset": 0})
    assert listing.status_code == 200, listing.text
    page = listing.json()
    assert page["total"] == 2
    assert len(page["items"]) == 1
    entry = page["items"][0]
    assert entry["deleted_at"] is not None
    assert entry["days_remaining"] == 30
    assert entry["purge_at"] is not None
    rest = client.get("/trash", params={"limit": 1, "offset": 1}).json()
    assert len(rest["items"]) == 1
    assert rest["items"][0]["id"] != entry["id"]

    restored = client.post(f"/items/{entry['id']}/restore", headers=headers)
    assert restored.status_code == 200, restored.text
    assert restored.json()["deleted_at"] is None
    assert client.get(f"/items/{entry['id']}").status_code == 200
    assert client.get("/trash").json()["total"] == 1


def test_empty_trash_preview_typed_confirm_owner_session_only(
    make_client: Callable[..., TestClient],
    migrated_engine: Engine,
    library_path: Path,
    seeded: dict[str, Any],
) -> None:
    client = make_client()
    headers = login(client)
    first_id, second_id, third_id = seeded["item_ids"]
    now = datetime.now(UTC)
    trash.trash_item(library_path, migrated_engine, first_id, now=now - timedelta(days=40))
    trash.trash_item(library_path, migrated_engine, second_id, now=now - timedelta(days=1))
    doomed_dir = item_dir(library_path, migrated_engine, first_id)

    preview = client.get("/trash/preview")
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["trashed_count"] == 2
    assert body["eligible_count"] == 1  # only the >30d Item is auto-purge eligible
    assert body["eligible_bytes"] > 0

    # Wrong typed confirmation: 422 and nothing is purged.
    wrong = client.post("/trash/empty", json={"confirm": "EMPTY"}, headers=headers)
    assert wrong.status_code == 422
    assert client.get("/trash").json()["total"] == 2

    # Write token: never Owner-session, so empty-trash is 403 even confirmed.
    write_raw = make_token(client, headers, "write")
    bearer = make_client()
    denied = bearer.post(
        "/trash/empty",
        json={"confirm": "empty"},
        headers={"Authorization": f"Bearer {write_raw}"},
    )
    assert denied.status_code == 403

    emptied = client.post("/trash/empty", json={"confirm": "empty"}, headers=headers)
    assert emptied.status_code == 200, emptied.text
    assert emptied.json()["purged_count"] == 2
    assert set(emptied.json()["purged_item_ids"]) == {first_id, second_id}
    assert not doomed_dir.exists()
    assert client.get("/trash").json()["total"] == 0
    assert deleted_at_of(migrated_engine, third_id) is None  # live Item untouched


def test_hard_delete_owner_session_only_never_tokens(
    make_client: Callable[..., TestClient],
    migrated_engine: Engine,
    library_path: Path,
    seeded: dict[str, Any],
) -> None:
    client = make_client()
    headers = login(client)
    item_id = seeded["item_ids"][0]
    doomed_dir = item_dir(library_path, migrated_engine, item_id)
    trash.trash_item(library_path, migrated_engine, item_id, actor="alice")

    # Every token scope is rejected, including write (MCP-shaped callers too).
    for scope in ("read", "add", "write"):
        raw = make_token(client, headers, scope)
        bearer = make_client()
        denied = bearer.request(
            "DELETE", f"/items/{item_id}", headers={"Authorization": f"Bearer {raw}"}
        )
        assert denied.status_code == 403, (scope, denied.text)
    # Session without CSRF double-submit is rejected too.
    assert client.request("DELETE", f"/items/{item_id}").status_code == 403
    assert doomed_dir.exists()

    gone = client.request("DELETE", f"/items/{item_id}", headers=headers)
    assert gone.status_code == 204, gone.text
    assert not doomed_dir.exists()
    with migrated_engine.connect() as conn:
        assert conn.execute(select(items).where(items.c.id == item_id)).first() is None
    # Second hard delete: 404.
    assert client.request("DELETE", f"/items/{item_id}", headers=headers).status_code == 404


def test_trash_and_restore_refuse_at_critical_disk(
    make_client: Callable[..., TestClient],
    seeded: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P5: trash/restore/bulk-trash refuse 507 at critical disk; reads pass."""
    import nagame.deps as deps_module
    from nagame.imports import DiskCriticalError

    def _critical(_path: object) -> None:
        raise DiskCriticalError("library disk is critical; import refused")

    monkeypatch.setattr(deps_module, "ensure_disk_capacity", _critical)
    client = make_client()
    headers = login(client)
    item_id = seeded["item_ids"][0]
    assert client.get("/trash").status_code == 200  # read unaffected
    assert client.post(f"/items/{item_id}/trash", headers=headers).status_code == 507
    assert client.post(f"/items/{item_id}/restore", headers=headers).status_code == 507
    bulk = client.post("/items/bulk-trash", json={"item_ids": [item_id]}, headers=headers)
    assert bulk.status_code == 507, bulk.text


def test_purge_partial_unique_index_blocks_second_pending(
    migrated_engine: Engine,
) -> None:
    """Migration 0007: only one queued/running trash_purge may exist."""
    from sqlalchemy.exc import IntegrityError

    trash.ensure_daily_purge_job(migrated_engine)
    with pytest.raises(IntegrityError), migrated_engine.begin() as conn:
        conn.execute(
            insert(jobs).values(
                id=new_ulid(), kind="trash_purge", lane="light", state="queued", payload={}
            )
        )
    # A done purge does not collide with the pending one.
    with migrated_engine.begin() as conn:
        conn.execute(
            insert(jobs).values(
                id=new_ulid(), kind="trash_purge", lane="light", state="done", payload={}
            )
        )


def test_ensure_daily_purge_job_tolerates_insert_race(
    migrated_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Loser of the enqueue race returns the winner instead of raising."""
    from sqlalchemy.exc import IntegrityError

    real_enqueue = trash.enqueue_job

    def _racing_enqueue(engine: Engine, kind: str, **kwargs: Any) -> Any:
        real_enqueue(engine, kind, payload={"trigger": "daily"})
        raise IntegrityError("insert", {}, Exception("unique violation"))

    monkeypatch.setattr(trash, "enqueue_job", _racing_enqueue)
    job = trash.ensure_daily_purge_job(migrated_engine)
    assert job.kind == "trash_purge" and job.state == "queued"


def test_migration_0007_downgrade_round_trip(database_url: str) -> None:
    """Downgrade to 0006 drops the index; upgrade head restores it."""
    import os

    from alembic.config import Config

    from alembic import command

    api_dir = Path(__file__).resolve().parents[1]
    config = Config(str(api_dir / "alembic.ini"))
    config.set_main_option("script_location", str(api_dir / "alembic"))
    os.environ["DATABASE_URL"] = database_url
    from sqlalchemy import create_engine

    engine = create_engine(database_url)
    try:
        command.downgrade(config, "0006_meta_seq_counts")
        with engine.connect() as conn:
            names = {
                r[0]
                for r in conn.execute(
                    text("SELECT indexname FROM pg_indexes WHERE tablename = 'jobs'")
                )
            }
        assert "uq_jobs_one_pending_trash_purge" not in names
    finally:
        command.upgrade(config, "head")
    with engine.connect() as conn:
        names = {
            r[0]
            for r in conn.execute(text("SELECT indexname FROM pg_indexes WHERE tablename = 'jobs'"))
        }
    assert "uq_jobs_one_pending_trash_purge" in names
    engine.dispose()
