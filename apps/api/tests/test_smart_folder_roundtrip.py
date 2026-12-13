"""SmartFolder serializer round-trip (#26): boards/spots + count_refreshed_at.

Seams: `store.serialize_registry` (pure), `verify_library(repair=True)`
registry-loss regeneration (DB -> registry), `rebuild_index` (registry ->
DB), and the SmartFolder service/HTTP seams. Expected registry shapes are
hand-written literals from the 0005 `boards`/`spots` columns.
"""

import hashlib
import json
import struct
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, insert, select, text

from nagame import search as search_service
from nagame.ingest import execute_import, rebuild_index, verify_library
from nagame.search import (
    SmartFolderNotFoundError,
    create_smart_folder,
    get_smart_folder,
    list_smart_folders,
    refresh_smart_folder,
    run_smart_folder,
)
from nagame.store import new_ulid, serialize_registry
from nagame.tables import boards, items, smart_folders, spots
from nagame.taxonomy import create_tag, set_item_tags

BOARD_AT = datetime(2024, 1, 2, 3, 4, 5, tzinfo=UTC)
SPOT_AT = datetime(2024, 1, 3, 4, 5, 6, tzinfo=UTC)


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
    """Truncate projection tables between round-trip tests."""
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE smart_folders, spots, boards, item_tags, item_folders, "
                "item_ai_state, embeddings, item_text, tag_group_members, jobs, "
                "events, items, folders, tags, tag_aliases, tag_groups, models "
                "RESTART IDENTITY CASCADE"
            )
        )


def _snapshot(engine: Engine) -> dict:
    """Ordered boards/spots/smart_folders rows as plain dicts (DB truth)."""
    with engine.connect() as conn:
        board_rows = [
            dict(r)
            for r in conn.execute(
                select(boards).order_by(boards.c.created_at, boards.c.id)
            ).mappings()
        ]
        spot_rows = [
            dict(r)
            for r in conn.execute(
                select(spots).order_by(spots.c.board_id, spots.c.z, spots.c.created_at, spots.c.id)
            ).mappings()
        ]
        smart_rows = [
            dict(r)
            for r in conn.execute(
                select(smart_folders).order_by(smart_folders.c.created_at, smart_folders.c.id)
            ).mappings()
        ]
    return {"boards": board_rows, "spots": spot_rows, "smart_folders": smart_rows}


def _seed_board(engine: Engine, item_id: str) -> tuple[str, str, str]:
    """Insert one Board with an image Spot (on item) and a note Spot."""
    board_id, image_spot, note_spot = new_ulid(), new_ulid(), new_ulid()
    with engine.begin() as conn:
        conn.execute(
            insert(boards).values(
                id=board_id, name="Mood", created_at=BOARD_AT, updated_at=BOARD_AT
            )
        )
        conn.execute(
            insert(spots).values(
                id=image_spot,
                board_id=board_id,
                item_id=item_id,
                type="image",
                x=0.1,
                y=0.2,
                w=0.3,
                h=0.4,
                z=1,
                crop_x=0.5,
                crop_y=None,
                crop_w=0.25,
                crop_h=None,
                text=None,
                remembered=True,
                created_at=SPOT_AT,
                updated_at=SPOT_AT,
            )
        )
        conn.execute(
            insert(spots).values(
                id=note_spot,
                board_id=board_id,
                item_id=None,
                type="note",
                x=0.9,
                y=0.8,
                w=0.2,
                h=0.1,
                z=2,
                crop_x=None,
                crop_y=None,
                crop_w=None,
                crop_h=None,
                text="hello board",
                remembered=False,
                created_at=SPOT_AT,
                updated_at=SPOT_AT,
            )
        )
    return board_id, image_spot, note_spot


def _expected_board(board_id: str, image_spot: str, note_spot: str, item_id: str) -> dict:
    """Hand-written registry Board literal mirroring the 0005 columns."""
    return {
        "id": board_id,
        "name": "Mood",
        "created_at": BOARD_AT.isoformat(),
        "updated_at": BOARD_AT.isoformat(),
        "spots": [
            {
                "id": image_spot,
                "board_id": board_id,
                "item_id": item_id,
                "type": "image",
                "x": 0.1,
                "y": 0.2,
                "w": 0.3,
                "h": 0.4,
                "z": 1,
                "crop_x": 0.5,
                "crop_y": None,
                "crop_w": 0.25,
                "crop_h": None,
                "text": None,
                "remembered": True,
                "created_at": SPOT_AT.isoformat(),
                "updated_at": SPOT_AT.isoformat(),
            },
            {
                "id": note_spot,
                "board_id": board_id,
                "item_id": None,
                "type": "note",
                "x": 0.9,
                "y": 0.8,
                "w": 0.2,
                "h": 0.1,
                "z": 2,
                "crop_x": None,
                "crop_y": None,
                "crop_w": None,
                "crop_h": None,
                "text": "hello board",
                "remembered": False,
                "created_at": SPOT_AT.isoformat(),
                "updated_at": SPOT_AT.isoformat(),
            },
        ],
    }


def test_serialize_registry_boards_shape() -> None:
    """serialize_registry emits boards with nested spots (all 0005 columns)."""
    board_id, image_spot, note_spot = new_ulid(), new_ulid(), new_ulid()
    item_id = new_ulid()
    rows = [
        {
            "id": board_id,
            "name": "Mood",
            "created_at": BOARD_AT,
            "updated_at": BOARD_AT,
            "spots": [
                {
                    "id": image_spot,
                    "board_id": board_id,
                    "item_id": item_id,
                    "type": "image",
                    "x": 0.1,
                    "y": 0.2,
                    "w": 0.3,
                    "h": 0.4,
                    "z": 1,
                    "crop_x": 0.5,
                    "crop_y": None,
                    "crop_w": 0.25,
                    "crop_h": None,
                    "text": None,
                    "remembered": True,
                    "created_at": SPOT_AT,
                    "updated_at": SPOT_AT,
                },
                {
                    "id": note_spot,
                    "board_id": board_id,
                    "item_id": None,
                    "type": "note",
                    "x": 0.9,
                    "y": 0.8,
                    "w": 0.2,
                    "h": 0.1,
                    "z": 2,
                    "crop_x": None,
                    "crop_y": None,
                    "crop_w": None,
                    "crop_h": None,
                    "text": "hello board",
                    "remembered": False,
                    "created_at": SPOT_AT,
                    "updated_at": SPOT_AT,
                },
            ],
        }
    ]
    registry = serialize_registry(boards=rows)
    assert registry["boards"] == [_expected_board(board_id, image_spot, note_spot, item_id)]
    # Idempotent: re-serializing the emitted shape yields the same dict.
    assert serialize_registry(boards=registry["boards"]) == registry
    assert serialize_registry()["boards"] == []


def test_boards_and_count_refreshed_at_round_trip_through_rebuild(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """DB -> registry -> wipe -> rebuild -> DB equality (boards/spots/smart)."""
    e = migrated_engine
    src = tmp_path / "src"
    (src / "pics").mkdir(parents=True)
    (src / "pics" / "lake.png").write_bytes(png_bytes(10, 10))
    assert execute_import(src, library=library_path, engine=e, batch_id="b1").errors == []
    with e.connect() as conn:
        item_id = str(conn.execute(select(items.c.id)).scalar_one())
    create_tag(library_path, e, "cabin")
    set_item_tags(library_path, e, item_id, ["cabin"])
    smart = create_smart_folder(
        library_path,
        e,
        "Cabins",
        {
            "schema_version": 1,
            "scope": {"kind": "library"},
            "all": [{"field": "tags", "op": "any", "value": ["cabin"]}],
            "any": [],
            "none": [],
        },
    )
    board_id, image_spot, note_spot = _seed_board(e, item_id)
    before = _snapshot(e)
    assert before["smart_folders"][0]["count_refreshed_at"] is not None

    # DB -> registry (registry-loss repair regenerates library.json).
    (library_path / "library.json").unlink()
    verify_library(library_path, engine=e, repair=True)
    registry_bytes = (library_path / "library.json").read_bytes()
    registry = json.loads(registry_bytes)
    assert registry["boards"] == [_expected_board(board_id, image_spot, note_spot, item_id)]
    smart_entry = registry["smart_folders"][0]
    assert (
        smart_entry["count_refreshed_at"]
        == before["smart_folders"][0]["count_refreshed_at"].isoformat()
    )

    # Idempotence: regenerating again is byte-identical.
    (library_path / "library.json").unlink()
    verify_library(library_path, engine=e, repair=True)
    assert (library_path / "library.json").read_bytes() == registry_bytes

    # Wipe the projection slices; rebuild from files alone.
    with e.begin() as conn:
        conn.execute(text("DELETE FROM spots"))
        conn.execute(text("DELETE FROM boards"))
        conn.execute(text("DELETE FROM smart_folders"))
    result = rebuild_index(library_path, engine=e)
    assert result.errors == []
    after = _snapshot(e)
    assert after["boards"] == before["boards"]
    assert after["spots"] == before["spots"]
    assert after["smart_folders"] == before["smart_folders"]
    # count_refreshed_at survives rebuild (never nulled).
    record = get_smart_folder(e, smart.id)
    assert record.count_refreshed_at is not None
    assert record.count_refreshed_at == before["smart_folders"][0]["count_refreshed_at"]
    assert hashlib.sha256(registry_bytes).hexdigest()


LAKE_QUERY = {
    "schema_version": 1,
    "scope": {"kind": "library"},
    "all": [{"field": "keyword", "op": "contains", "value": "lake"}],
    "any": [],
    "none": [],
}


def _insert_lake_item(engine: Engine, title: str) -> str:
    """Direct projection insert of one live Item whose title matches LAKE_QUERY."""
    item_id = new_ulid()
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(items).values(
                id=item_id,
                sha256=hashlib.sha256(f"{title}:{item_id}".encode()).hexdigest(),
                ext="jpg",
                mime="image/jpeg",
                size_bytes=10,
                title=title,
                submitted_filename=f"{title}.jpg",
                filename_mismatch=False,
                provenance=[],
                media={},
                folder_ids=[],
                created_at=now,
                imported_at=now,
            )
        )
    return item_id


def _smart_db_row(engine: Engine, folder_id: str) -> dict:
    """Raw smart_folders row for folder_id."""
    with engine.connect() as conn:
        return dict(
            conn.execute(select(smart_folders).where(smart_folders.c.id == folder_id))
            .mappings()
            .one()
        )


def test_run_smart_folder_is_pure_read(migrated_engine: Engine, library_path: Path) -> None:
    """Run never writes DB or registry; total stays live, cached stays put."""
    e = migrated_engine
    _insert_lake_item(e, "Lake One")
    record = create_smart_folder(library_path, e, "Lakes", LAKE_QUERY)
    assert record.cached_count == 1

    _insert_lake_item(e, "Lake Two")
    registry_before = (library_path / "library.json").read_bytes()
    row_before = _smart_db_row(e, record.id)

    page = run_smart_folder(e, record.id, limit=10)
    assert page.total == 2

    assert (library_path / "library.json").read_bytes() == registry_before
    assert _smart_db_row(e, record.id) == row_before  # cached_count etc. untouched


def test_count_stale_and_explicit_refresh(migrated_engine: Engine, library_path: Path) -> None:
    """Stale derivation flips on underlying change; refresh persists registry-first."""
    e = migrated_engine
    _insert_lake_item(e, "Lake One")
    record = create_smart_folder(library_path, e, "Lakes", LAKE_QUERY)
    fresh = get_smart_folder(e, record.id)
    assert fresh.count_refreshed_at is not None
    assert fresh.live_count == 1 and fresh.count_stale is False

    _insert_lake_item(e, "Lake Two")
    stale = get_smart_folder(e, record.id)
    assert stale.live_count == 2 and stale.cached_count == 1 and stale.count_stale is True
    listed = {r.id: r for r in list_smart_folders(e)}[record.id]
    assert listed.count_stale is True and listed.live_count == 2

    refreshed = refresh_smart_folder(library_path, e, record.id)
    assert refreshed.cached_count == 2 and refreshed.live_count == 2
    assert refreshed.count_stale is False and refreshed.count_refreshed_at is not None
    assert refreshed.count_refreshed_at >= record.count_refreshed_at

    registry = json.loads((library_path / "library.json").read_text())
    entry = registry["smart_folders"][0]
    assert entry["cached_count"] == 2
    assert entry["count_refreshed_at"] == refreshed.count_refreshed_at.isoformat()
    db_row = _smart_db_row(e, record.id)
    assert db_row["cached_count"] == 2
    assert db_row["count_refreshed_at"] == refreshed.count_refreshed_at

    # Never-refreshed row is stale even when counts happen to agree.
    never_id = new_ulid()
    with e.begin() as conn:
        conn.execute(
            insert(smart_folders).values(
                id=never_id, name="Never", query=LAKE_QUERY, cached_count=2
            )
        )
    never = get_smart_folder(e, never_id)
    assert never.count_refreshed_at is None and never.live_count == 2
    assert never.count_stale is True

    with pytest.raises(SmartFolderNotFoundError):
        refresh_smart_folder(library_path, e, new_ulid())


def test_refresh_crash_window_converges_after_rebuild(
    migrated_engine: Engine, library_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Registry write lands, DB projection fails: rebuild converges DB to registry."""
    e = migrated_engine
    _insert_lake_item(e, "Lake One")
    record = create_smart_folder(library_path, e, "Lakes", LAKE_QUERY)
    _insert_lake_item(e, "Lake Two")

    def _boom(*args: object, **kwargs: object) -> None:
        """Fault injection: DB projection write fails after registry lands."""
        raise RuntimeError("simulated crash after registry write")

    monkeypatch.setattr(search_service, "_persist_refreshed_count", _boom)
    with pytest.raises(RuntimeError, match="simulated crash"):
        refresh_smart_folder(library_path, e, record.id)
    monkeypatch.undo()

    registry = json.loads((library_path / "library.json").read_text())
    entry = registry["smart_folders"][0]
    assert entry["cached_count"] == 2 and entry["count_refreshed_at"] is not None
    assert _smart_db_row(e, record.id)["cached_count"] == 1  # projection still stale

    result = rebuild_index(library_path, engine=e)
    assert result.errors == []
    converged = get_smart_folder(e, record.id)
    assert converged.cached_count == 2
    assert converged.count_refreshed_at.isoformat() == entry["count_refreshed_at"]
    assert converged.live_count == 0  # direct-inserted items have no files; rebuild-from-files
    assert converged.count_stale is True  # live (0 files) != cached (2) until next refresh
