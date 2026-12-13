"""Meta-integrity seam (#22): flock helpers, meta_seq bump, registry wrapper."""

import json
import struct
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, select, text

from nagame import taxonomy
from nagame.ingest import execute_import, rebuild_index, verify_library
from nagame.preview import _mark_preview_failed
from nagame.store import (
    LockReentryError,
    LockTimeoutError,
    item_dir_for,
    item_lock,
    load_registry,
    mutate_registry,
    new_ulid,
    registry_lock,
    write_item_meta_first,
)
from nagame.tables import items, smart_folders
from nagame.trash import restore_item, trash_item


@pytest.fixture(autouse=True)
def clean_db(migrated_engine: Engine) -> None:
    """Truncate projection tables between service tests."""
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE item_tags, item_folders, item_ai_state, embeddings, "
                "item_text, tag_group_members, jobs, events, items, folders, "
                "tags, tag_aliases, tag_groups, models, smart_folders "
                "RESTART IDENTITY CASCADE"
            )
        )


def _png_bytes() -> bytes:
    """Minimal PNG: signature + IHDR chunk declaring width/height."""
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">IIBBBBB", 3, 5, 8, 2, 0, 0, 0) + b"\x00" * 16


def _import_one(engine: Engine, library: Path, tmp_path: Path) -> tuple[str, Path]:
    """Ingest one PNG; return (item_id, item_dir)."""
    source = tmp_path / "src"
    source.mkdir(exist_ok=True)
    (source / "one.png").write_bytes(_png_bytes())
    result = execute_import(source, library=library, engine=engine, batch_id="meta-1")
    item_id = result.items[0]["item_id"]
    with engine.connect() as conn:
        sha = conn.execute(select(items.c.sha256).where(items.c.id == item_id)).scalar_one()
    return item_id, item_dir_for(library, sha, item_id)


def _read_meta(item_dir: Path) -> dict:
    """Parsed meta.json for an item dir."""
    return json.loads((item_dir / "meta.json").read_text(encoding="utf-8"))


def _item_dir(library: Path) -> Path:
    """Published-shape item dir: items/<shard>/<ULID>/."""
    ulid = new_ulid()
    path = library / "items" / "ab" / ulid
    path.mkdir(parents=True)
    return path


def test_item_lock_reentry_raises_instead_of_hanging(library_path: Path) -> None:
    ulid = new_ulid()
    with (
        item_lock(library_path, ulid),
        pytest.raises(LockReentryError),
        item_lock(library_path, ulid),
    ):
        pass
    # Outer lock released cleanly after the rejected re-entry.
    with item_lock(library_path, ulid, timeout=1.0):
        pass
    assert (library_path / ".locks" / "items" / f"{ulid}.lock").is_file()


def test_registry_lock_reentry_raises(library_path: Path) -> None:
    with registry_lock(library_path), pytest.raises(LockReentryError), registry_lock(library_path):
        pass


def test_item_lock_contention_times_out_with_typed_error(library_path: Path) -> None:
    ulid = new_ulid()
    outcome: list[str] = []

    def contender() -> None:
        """Try to take the held item lock with a short bounded wait."""
        try:
            with item_lock(library_path, ulid, timeout=0.2):
                outcome.append("acquired")
        except LockTimeoutError:
            outcome.append("timeout")

    with item_lock(library_path, ulid):
        thread = threading.Thread(target=contender)
        thread.start()
        thread.join(timeout=5)
    assert outcome == ["timeout"]


def test_write_item_meta_first_bumps_seq_monotonically(library_path: Path) -> None:
    item_dir = _item_dir(library_path)
    meta: dict = {"id": item_dir.name, "title": "one"}
    projected: list[int] = []

    def project() -> None:
        """Capture the seq the projection would persist from the meta dict."""
        projected.append(int(meta["meta_seq"]))

    write_item_meta_first(item_dir, meta, project, db_seq=0)
    assert meta["meta_seq"] == 1
    meta["title"] = "two"
    write_item_meta_first(item_dir, meta, project, db_seq=1)
    assert meta["meta_seq"] == 2
    # DB ahead of disk (e.g. disk meta lost its seq): bump clears both.
    write_item_meta_first(item_dir, meta, project, db_seq=41)
    assert meta["meta_seq"] == 42
    assert projected == [1, 2, 42]


def test_write_item_meta_first_missing_seq_reads_zero(library_path: Path) -> None:
    item_dir = _item_dir(library_path)
    meta: dict = {"id": item_dir.name}
    write_item_meta_first(item_dir, meta, lambda: None)
    assert meta["meta_seq"] == 1


def test_mutate_registry_loads_mutates_saves_under_lock(library_path: Path) -> None:
    def add_tag(registry: dict) -> str:
        """Append one tag entry inside the registry lock."""
        registry["tags"].append({"id": new_ulid(), "name": "kept", "aliases": []})
        return "done"

    assert mutate_registry(library_path, add_tag) == "done"
    registry = load_registry(library_path)
    assert [t["name"] for t in registry["tags"]] == ["kept"]
    assert (library_path / ".locks" / "registry.lock").is_file()


# --- DB-backed writers + repair -------------------------------------------------


def test_ingest_projects_meta_seq(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    item_id, item_dir = _import_one(migrated_engine, library_path, tmp_path)
    with migrated_engine.connect() as conn:
        db_seq = conn.execute(select(items.c.meta_seq).where(items.c.id == item_id)).scalar_one()
    assert db_seq == _read_meta(item_dir)["meta_seq"] == 1


def test_concurrency_hammer_no_lost_updates(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Parallel PATCH vs tag-add vs trash/restore vs preview-fail on one Item."""
    item_id, item_dir = _import_one(migrated_engine, library_path, tmp_path)
    errors: list[Exception] = []

    def patcher() -> None:
        """Sequentially stamp notes n0..n5."""
        try:
            for i in range(6):
                taxonomy.update_item_metadata(
                    library_path, migrated_engine, item_id, {"notes": f"n{i}"}
                )
        except Exception as exc:  # surfaced after join
            errors.append(exc)

    def tagger() -> None:
        """Sequentially add six distinct tags."""
        try:
            for i in range(6):
                taxonomy.add_item_tags(library_path, migrated_engine, item_id, [f"hammer{i}"])
        except Exception as exc:  # surfaced after join
            errors.append(exc)

    def trasher() -> None:
        """Alternate trash/restore three times, ending restored."""
        try:
            for _ in range(3):
                trash_item(library_path, migrated_engine, item_id)
                restore_item(library_path, migrated_engine, item_id)
        except Exception as exc:  # surfaced after join
            errors.append(exc)

    def failer() -> None:
        """Stamp preview_status=failed three times."""
        try:
            for _ in range(3):
                _mark_preview_failed(migrated_engine, library_path, item_id)
        except Exception as exc:  # surfaced after join
            errors.append(exc)

    threads = [threading.Thread(target=fn) for fn in (patcher, tagger, trasher, failer)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert all(not t.is_alive() for t in threads), "hammer deadlocked"
    assert errors == []

    meta = _read_meta(item_dir)
    assert meta["notes"] == "n5"
    assert {e["name"] for e in meta["tags"]} == {f"hammer{i}" for i in range(6)}
    assert meta["deleted_at"] is None
    assert meta["preview_status"] == "failed"
    got = taxonomy.get_item(migrated_engine, item_id)
    assert got["notes"] == "n5"
    assert got["tags"] == sorted(f"hammer{i}" for i in range(6))
    assert got["deleted_at"] is None
    assert got["preview_status"] == "failed"
    assert int(got["meta_seq"]) == int(meta["meta_seq"])
    assert verify_library(library_path, engine=migrated_engine).ok is True


def test_crash_after_meta_before_project_repairs_meta_ahead(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Meta lands, projection crashes: repair re-projects, meta untouched."""
    item_id, item_dir = _import_one(migrated_engine, library_path, tmp_path)
    meta = _read_meta(item_dir)
    meta["title"] = "crash-edit"

    def boom() -> None:
        """Simulate a crash in the project step after the meta rename."""
        raise RuntimeError("crash after meta rename")

    with pytest.raises(RuntimeError, match="crash after meta rename"):
        write_item_meta_first(item_dir, meta, boom, library=library_path)
    meta_bytes_before = (item_dir / "meta.json").read_bytes()

    report = verify_library(library_path, engine=migrated_engine, repair=True)
    assert report.ok is True
    assert (item_dir / "meta.json").read_bytes() == meta_bytes_before
    got = taxonomy.get_item(migrated_engine, item_id)
    assert got["title"] == "crash-edit"
    assert int(got["meta_seq"]) == int(meta["meta_seq"])


def test_corrupt_meta_repair_restores_db_taken_at(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    item_id, item_dir = _import_one(migrated_engine, library_path, tmp_path)
    taken = datetime(2020, 1, 2, 3, 4, 5, tzinfo=UTC)
    with migrated_engine.begin() as conn:
        conn.execute(
            text("UPDATE items SET taken_at = :t WHERE id = :i"), {"t": taken, "i": item_id}
        )
    (item_dir / "meta.json").write_text("{not json")

    report = verify_library(library_path, engine=migrated_engine, repair=True)
    assert report.ok is True
    meta = _read_meta(item_dir)
    assert meta["taken_at"].startswith("2020-01-02T03:04:05")
    with migrated_engine.connect() as conn:
        db_seq = conn.execute(select(items.c.meta_seq).where(items.c.id == item_id)).scalar_one()
    assert meta["meta_seq"] == int(db_seq)


def test_equal_seq_divergence_is_conflict_untouched(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    item_id, item_dir = _import_one(migrated_engine, library_path, tmp_path)
    meta = _read_meta(item_dir)
    meta["title"] = "edited-in-place"
    (item_dir / "meta.json").write_text(json.dumps(meta))

    report = verify_library(library_path, engine=migrated_engine, repair=True)
    assert item_id in report.conflicts
    assert report.ok is False
    assert _read_meta(item_dir)["title"] == "edited-in-place"
    got = taxonomy.get_item(migrated_engine, item_id)
    assert got["title"] == "one"  # DB side untouched too


def test_db_ahead_divergence_is_conflict_not_rewritten(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    item_id, item_dir = _import_one(migrated_engine, library_path, tmp_path)
    with migrated_engine.begin() as conn:
        conn.execute(
            text("UPDATE items SET title = 'db-edit', meta_seq = meta_seq + 5 WHERE id = :i"),
            {"i": item_id},
        )
    report = verify_library(library_path, engine=migrated_engine, repair=True)
    assert item_id in report.conflicts
    assert _read_meta(item_dir)["title"] == "one"
    assert taxonomy.get_item(migrated_engine, item_id)["title"] == "db-edit"


def test_legacy_both_zero_divergence_meta_wins(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    item_id, item_dir = _import_one(migrated_engine, library_path, tmp_path)
    with migrated_engine.begin() as conn:
        conn.execute(text("UPDATE items SET meta_seq = 0 WHERE id = :i"), {"i": item_id})
    meta = _read_meta(item_dir)
    del meta["meta_seq"]
    meta["title"] = "legacy-edit"
    (item_dir / "meta.json").write_text(json.dumps(meta))

    scan = verify_library(library_path, engine=migrated_engine)
    assert item_id in scan.legacy_meta_wins
    report = verify_library(library_path, engine=migrated_engine, repair=True)
    assert report.ok is True
    assert taxonomy.get_item(migrated_engine, item_id)["title"] == "legacy-edit"
    assert "meta_seq" not in _read_meta(item_dir)  # meta never rewritten on this path


def test_rebuild_populates_meta_seq_and_count_refreshed_at(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    item_id, item_dir = _import_one(migrated_engine, library_path, tmp_path)
    taxonomy.set_notes(library_path, migrated_engine, item_id, "seq-2")
    taxonomy.set_notes(library_path, migrated_engine, item_id, "seq-3")
    registry = load_registry(library_path)
    registry["smart_folders"] = [
        {
            "id": new_ulid(),
            "name": "SF",
            "query": {
                "schema_version": 1,
                "scope": {"kind": "library"},
                "all": [],
                "any": [],
                "none": [],
            },
            "cached_count": 7,
            "count_refreshed_at": "2024-05-06T07:08:09+00:00",
            "created_at": "2024-05-06T07:08:09+00:00",
            "updated_at": "2024-05-06T07:08:09+00:00",
        }
    ]
    (library_path / "library.json").write_text(json.dumps(registry))

    result = rebuild_index(library_path, engine=migrated_engine)
    assert result.errors == []
    meta_seq = _read_meta(item_dir)["meta_seq"]
    with migrated_engine.connect() as conn:
        db_seq = conn.execute(select(items.c.meta_seq).where(items.c.id == item_id)).scalar_one()
        refreshed = conn.execute(select(smart_folders.c.count_refreshed_at)).scalar_one()
    assert int(db_seq) == int(meta_seq) >= 3
    assert refreshed is not None and refreshed.year == 2024 and refreshed.month == 5


def test_migration_0006_downgrade_upgrade_roundtrip(database_url: str) -> None:
    """0006 downgrades/upgrades cleanly on the disposable test database."""
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect

    from alembic import command

    api_dir = Path(__file__).resolve().parents[1]
    config = Config(str(api_dir / "alembic.ini"))
    config.set_main_option("script_location", str(api_dir / "alembic"))
    engine = create_engine(database_url)
    try:
        command.downgrade(config, "0005_review_fixes")
        cols = {c["name"] for c in inspect(engine).get_columns("items")}
        assert "meta_seq" not in cols
        command.upgrade(config, "head")
        cols = {c["name"] for c in inspect(engine).get_columns("items")}
        assert "meta_seq" in cols
    finally:
        command.upgrade(config, "head")
        engine.dispose()
