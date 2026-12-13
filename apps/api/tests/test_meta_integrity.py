"""Meta-integrity seam (#22): flock helpers, meta_seq bump, registry wrapper."""

import threading
from pathlib import Path

import pytest

from nagame.store import (
    LockReentryError,
    LockTimeoutError,
    item_lock,
    load_registry,
    mutate_registry,
    new_ulid,
    registry_lock,
    write_item_meta_first,
)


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
