"""Inbox drain service seam (P1): stability -> staging -> execute_import.

Covers the worker-service drain path at service level (no watching loop):
a stable file imports; a critical disk refuses and leaves the file staged
for the next drain, which then imports it.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, func, select, text

from nagame import worker as worker_module
from nagame.imports import DiskCriticalError
from nagame.ingest import InboxWatcher
from nagame.tables import items
from nagame.worker import drain_inbox_once

PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    + b"\x00\x00\x00\rIHDR"
    + b"\x00\x00\x00\x03\x00\x00\x00\x05\x08\x02\x00\x00\x00"
    + b"\x00" * 16
)


@pytest.fixture(autouse=True)
def clean_items(migrated_engine: Engine) -> Iterator[None]:
    """Empty projection between tests."""
    with migrated_engine.begin() as conn:
        conn.execute(text("TRUNCATE jobs, items RESTART IDENTITY CASCADE"))
    yield


def _item_count(engine: Engine) -> int:
    """Projected Item count."""
    with engine.connect() as conn:
        return int(conn.execute(select(func.count()).select_from(items)).scalar_one())


def test_inbox_drain_imports_stable_files(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Stable inbox file drains through execute_import into the library."""
    inbox = tmp_path / "inbox"
    (inbox / "Shoes").mkdir(parents=True)
    (inbox / "Shoes" / "shot.png").write_bytes(PNG_BYTES)
    watcher = InboxWatcher(inbox, library_path, stable_polls=2)
    assert drain_inbox_once(migrated_engine, library_path, inbox, watcher=watcher) is None
    result = drain_inbox_once(migrated_engine, library_path, inbox, watcher=watcher)
    assert result is not None and result.new_items == 1 and result.errors == []
    assert _item_count(migrated_engine) == 1
    assert not (inbox / "Shoes" / "shot.png").exists()  # drained out of the inbox
    assert not (library_path / "staging" / "inbox" / "Shoes" / "shot.png").exists()


def test_inbox_drain_disk_critical_leaves_files_staged(
    migrated_engine: Engine,
    library_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Critical disk: drain refuses, file stays staged; next drain imports it."""
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "shot.png").write_bytes(PNG_BYTES)
    watcher = InboxWatcher(inbox, library_path, stable_polls=1)

    def _critical(_path: Path) -> None:
        raise DiskCriticalError("library disk is critical; import refused")

    monkeypatch.setattr(worker_module, "ensure_disk_capacity", _critical)
    with pytest.raises(DiskCriticalError):
        drain_inbox_once(migrated_engine, library_path, inbox, watcher=watcher)
    assert _item_count(migrated_engine) == 0
    assert (library_path / "staging" / "inbox" / "shot.png").is_file()

    monkeypatch.undo()
    result = drain_inbox_once(migrated_engine, library_path, inbox, watcher=watcher)
    assert result is not None and result.new_items == 1
    assert _item_count(migrated_engine) == 1
