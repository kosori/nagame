"""Service-layer ingest seam: real Postgres + temp library FS (see conftest).

Covers plan purity, tree fidelity, sniff-wins typing, duplicate provenance,
preview enqueue, verify/repair, rebuild equivalence, and inbox watcher.
"""

import hashlib
import json
import os
import struct
import time
from pathlib import Path

import pytest
from sqlalchemy import Engine, func, select, text

from nagame.ingest import (
    InboxWatcher,
    build_plan,
    execute_import,
    rebuild_index,
    verify_library,
)
from nagame.store import is_ulid, new_ulid
from nagame.tables import folders, item_folders, items, jobs

JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 32 + b"\xff\xd9"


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
def clean_db(migrated_engine: Engine) -> None:
    """Truncate projection tables between service tests."""
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE item_tags, item_folders, item_ai_state, embeddings, "
                "item_text, tag_group_members, jobs, events, items, folders, "
                "tags, tag_aliases, tag_groups, models RESTART IDENTITY CASCADE"
            )
        )


def make_tree(root: Path) -> Path:
    """Mixed source tree: nested files, an empty dir, hidden junk, a case twin."""
    (root / "Photos" / "2024").mkdir(parents=True)
    (root / "Photos" / "empty-nested").mkdir(parents=True)
    (root / "photos").mkdir(parents=True)
    (root / "Photos" / "2024" / "shot.png").write_bytes(png_bytes())
    (root / "Photos" / "2024" / "mislabeled.png").write_bytes(JPEG_BYTES)
    (root / "Photos" / "copy-of-shot").write_bytes(png_bytes())
    (root / "photos" / "twin.jpg").write_bytes(JPEG_BYTES)
    (root / "Photos" / ".DS_Store").write_bytes(b"junk")
    (root / "blob.bin").write_bytes(b"\x00\x01\x02not-an-image")
    return root


def snapshot_tree(root: Path) -> dict[str, bytes]:
    """Map relpath -> bytes for every file under root (purity witness)."""
    return {
        str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()
    }


def item_rows(engine: Engine) -> list[dict]:
    """Search-visible item projection, stable order."""
    with engine.connect() as conn:
        rows = conn.execute(
            select(items.c.id, items.c.sha256, items.c.ext, items.c.preview_status).order_by(
                items.c.sha256
            )
        ).mappings()
        return [dict(r) for r in rows]


def test_ulid_format_and_uniqueness() -> None:
    ids = {new_ulid() for _ in range(200)}
    assert len(ids) == 200
    assert all(is_ulid(i) and len(i) == 26 for i in ids)


def test_plan_is_pure_and_reports_everything(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    source = make_tree(tmp_path / "src")
    before_lib = snapshot_tree(library_path)
    before_src = snapshot_tree(source)

    plan = build_plan(source, engine=migrated_engine, hash_files=True)
    as_dict = plan.to_dict()

    assert before_lib == snapshot_tree(library_path), "dry-run wrote to library"
    assert before_src == snapshot_tree(source), "dry-run wrote to source"
    with migrated_engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(items)).scalar() == 0

    assert as_dict["total_bytes"] > 0
    assert as_dict["new_items"] == 3  # png, jpg-bytes (x2 files collapse), blob
    duplicates = as_dict["duplicates"]
    assert len(duplicates) == 2  # within-tree copies of shot.png and JPEG bytes
    assert {a["reason"] for a in duplicates} == {"exact_duplicate"}
    assert [u["path"] for u in as_dict["unsupported"]] == ["blob.bin"]
    skipped = {s["path"]: s["reason"] for s in as_dict["skipped"]}
    assert skipped == {"Photos/.DS_Store": "hidden_or_system"}
    warnings = as_dict["case_collision_warnings"]
    assert warnings and {"Photos", "photos"} <= set(warnings[0]["paths"])
    assert "Photos/empty-nested" in as_dict["folders"]


def test_import_preserves_tree_sniff_wins_and_enqueues_preview(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    source = make_tree(tmp_path / "src")
    result = execute_import(source, library=library_path, engine=migrated_engine, batch_id="b1")

    assert result.errors == []
    assert result.new_items == 3
    assert len(result.duplicate_sources) == 2

    with migrated_engine.connect() as conn:
        folder_paths = set(conn.execute(select(folders.c.path)).scalars())
        assert folder_paths == {
            "Photos",
            "Photos/2024",
            "Photos/empty-nested",
            "photos",
        }
        rows = conn.execute(select(items)).mappings().all()
        by_ext = {r["ext"]: r for r in rows}
        # mislabeled.png holds JPEG bytes: sniff wins for typing + original name
        jpg = by_ext["jpg"]
        assert jpg["mime"] == "image/jpeg"
        assert jpg["submitted_filename"] == "mislabeled.png"
        meta = json.loads(
            (library_path / "items" / jpg["sha256"][:2] / jpg["id"] / "meta.json").read_text()
        )
        assert meta["filename_mismatch"] is True
        assert (library_path / "items" / jpg["sha256"][:2] / jpg["id"] / "original.jpg").is_file()
        png = by_ext["png"]
        assert (png["width"], png["height"]) == (3, 5)
        assert png["preview_status"] == "pending"
        assert by_ext["bin"]["preview_status"] == "skipped"

        preview_jobs = conn.execute(
            select(jobs.c.kind, jobs.c.state).where(jobs.c.kind == "preview")
        ).all()
        assert len(preview_jobs) == 2  # png + jpg only, never the blob
        assert all(state == "queued" for _, state in preview_jobs)

        # duplicate in photos/ unions folder membership onto the jpg Item
        jpg_folders = set(
            conn.execute(
                select(folders.c.path)
                .join(item_folders, item_folders.c.folder_id == folders.c.id)
                .where(item_folders.c.item_id == jpg["id"])
            ).scalars()
        )
        assert jpg_folders == {"Photos/2024", "photos"}

    registry = json.loads((library_path / "library.json").read_text())
    assert registry["schema_version"] == 1
    assert {f["path"] for f in registry["folders"]} == {
        "Photos",
        "Photos/2024",
        "Photos/empty-nested",
        "photos",
    }


def test_duplicate_reimport_appends_provenance_never_second_item(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    first = tmp_path / "first"
    (first / "a").mkdir(parents=True)
    (first / "a" / "x.png").write_bytes(png_bytes(1, 1))
    execute_import(first, library=library_path, engine=migrated_engine, batch_id="batch-1")

    second = tmp_path / "second"
    (second / "b").mkdir(parents=True)
    (second / "b" / "y.png").write_bytes(png_bytes(1, 1))
    result = execute_import(
        second, library=library_path, engine=migrated_engine, batch_id="batch-2"
    )

    assert result.new_items == 0
    assert result.duplicate_sources == ["b/y.png"]
    rows = item_rows(migrated_engine)
    assert len(rows) == 1
    item_dirs = [p for p in (library_path / "items").rglob("meta.json")]
    assert len(item_dirs) == 1, "duplicate bytes created a second Item dir"

    meta = json.loads((library_path / item_dirs[0]).read_text())
    origins = [p["origin_path"] for p in meta["provenance"]]
    assert len(origins) == 2
    assert origins[0].endswith("a/x.png") and origins[1].endswith("b/y.png")
    assert [p["batch_id"] for p in meta["provenance"]] == ["batch-1", "batch-2"]

    with migrated_engine.connect() as conn:
        got = set(
            conn.execute(
                select(folders.c.path).join(item_folders, item_folders.c.folder_id == folders.c.id)
            ).scalars()
        )
        assert got == {"a", "b"}  # memberships union from drop context


def test_verify_repairs_meta_and_adopts_unprojected_item(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    source = tmp_path / "src"
    source.mkdir()
    (source / "one.png").write_bytes(png_bytes(2, 2))
    execute_import(source, library=library_path, engine=migrated_engine, batch_id="b1")
    meta_path = next((library_path / "items").rglob("meta.json"))
    item_dir = meta_path.parent

    # Simulate the crash window: valid files, DB row deleted (rename landed, DB insert did not).
    with migrated_engine.begin() as conn:
        conn.execute(text("DELETE FROM items"))
    report = verify_library(library_path, engine=migrated_engine)
    assert report.unprojected == [item_dir.name]
    assert report.ok is False

    repaired = verify_library(library_path, engine=migrated_engine, repair=True)
    assert repaired.ok is True
    assert len(item_rows(migrated_engine)) == 1

    # Corrupt meta: verify flags it; repair rewrites from the DB projection.
    meta_path.write_text("{not json")
    bad = verify_library(library_path, engine=migrated_engine)
    assert item_dir.name in bad.corrupt_meta
    fixed = verify_library(library_path, engine=migrated_engine, repair=True)
    assert fixed.ok is True
    assert json.loads(meta_path.read_text())["sha256"]


def test_rebuild_index_from_files_only_matches_projection(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    source = make_tree(tmp_path / "src")
    execute_import(source, library=library_path, engine=migrated_engine, batch_id="b1")
    before_items = item_rows(migrated_engine)
    with migrated_engine.connect() as conn:
        before_folders = sorted(conn.execute(select(folders.c.path)).scalars())
        before_links = conn.execute(
            select(item_folders.c.item_id, folders.c.path)
            .join(folders, item_folders.c.folder_id == folders.c.id)
            .order_by(item_folders.c.item_id, folders.c.path)
        ).all()

    # AI sidecar file must survive rebuild untouched (truth, never recomputed here).
    sidecar = next((library_path / "items").rglob("meta.json")).parent / "ai" / "clip.test.json"
    sidecar.parent.mkdir(exist_ok=True)
    sidecar.write_text('{"embedding": [0.1, 0.2]}')

    result = rebuild_index(library_path, engine=migrated_engine)

    assert result.errors == []
    assert result.items == len(before_items)
    assert item_rows(migrated_engine) == before_items
    with migrated_engine.connect() as conn:
        assert sorted(conn.execute(select(folders.c.path)).scalars()) == before_folders
        after_links = conn.execute(
            select(item_folders.c.item_id, folders.c.path)
            .join(folders, item_folders.c.folder_id == folders.c.id)
            .order_by(item_folders.c.item_id, folders.c.path)
        ).all()
        assert after_links == before_links
    assert sidecar.read_text() == '{"embedding": [0.1, 0.2]}'
    sha = hashlib.sha256(png_bytes()).hexdigest()
    assert sha in {r["sha256"] for r in before_items}
    assert verify_library(library_path, engine=migrated_engine).ok is True


def test_cli_import_dry_run_rebuild_and_verify(
    migrated_engine: Engine,
    library_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI is a thin adapter: dry-run JSON, import, rebuild, verify round-trip."""
    from nagame.cli import main as cli_main

    source = make_tree(tmp_path / "src")
    monkeypatch.setenv("DATABASE_URL", migrated_engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("LIBRARY_PATH", str(library_path))

    assert cli_main(["import", "--dry-run", str(source)]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["new_items"] == 3
    assert snapshot_tree(library_path) == {}

    assert cli_main(["import", str(source), "--batch-id", "cli-1"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["new_items"] == 3

    assert cli_main(["verify"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    assert cli_main(["rebuild-index"]) == 0
    assert json.loads(capsys.readouterr().out)["items"] == 3


def test_inbox_watcher_requires_stability_then_drains(library_path: Path, tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    (inbox / "drop").mkdir(parents=True)
    target = inbox / "drop" / "pic.png"
    target.write_bytes(png_bytes())

    watcher = InboxWatcher(inbox, library_path)
    assert watcher.poll_once() == []  # first sighting: not yet stable
    assert watcher.poll_once() == ["drop/pic.png"]  # stable size+mtime across polls

    drained = watcher.drain_ready()
    assert [p.name for p in drained] == ["pic.png"]
    assert not target.exists()
    landed = list((library_path / "staging" / "inbox").rglob("pic.png"))
    assert len(landed) == 1

    # A file still being written never drains.
    growing = inbox / "growing.png"
    growing.write_bytes(png_bytes())
    watcher.poll_once()
    with growing.open("ab") as fh:
        fh.write(b"more")
    os.utime(growing, (time.time(), time.time() + 5))
    assert watcher.poll_once() == []
