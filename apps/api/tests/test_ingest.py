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
from nagame.tables import (
    embeddings,
    folders,
    item_ai_state,
    item_folders,
    items,
    jobs,
    models,
)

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


def embedding_vector(seed: int) -> list[float]:
    """512 half-representable floats distinct per seed (exact in halfvec)."""
    return [(((i + seed) % 5) - 2) * 0.25 for i in range(512)]


def write_embeddings_sidecar(
    item_dir: Path,
    model_name: str,
    revision: str,
    vector: list[float],
    *,
    dim: int = 512,
    sha256: str | None = "a" * 64,
    content_name: str | None = None,
    content_revision: str | None = None,
    raw_text: str | None = None,
    created_at: str | None = "2026-01-01T00:00:00+00:00",
) -> Path:
    """Write an ADR 0006 embeddings sidecar fixture under the Item ai/ dir."""
    path = item_dir / "ai" / f"embeddings.{model_name}.{revision}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if raw_text is not None:
        path.write_text(raw_text)
    else:
        path.write_text(
            json.dumps(
                {
                    "model": {
                        "name": content_name or model_name,
                        "revision": content_revision or revision,
                        "sha256": sha256,
                        "dim": dim,
                    },
                    "embedding": vector,
                    **({"created_at": created_at} if created_at is not None else {}),
                }
            )
        )
    return path


def stored_embeddings(engine: Engine) -> dict[tuple[str, str, str], list[float]]:
    """Map (item_id, model_name, revision) -> stored vector from the projection."""
    with engine.connect() as conn:
        rows = conn.execute(
            select(embeddings.c.item_id, embeddings.c.embedding, models.c.name, models.c.revision)
            .join(models, models.c.id == embeddings.c.model_id)
            .order_by(embeddings.c.item_id, models.c.name, models.c.revision)
        ).all()
    stored: dict[tuple[str, str, str], list[float]] = {}
    for item_id, raw, name, revision in rows:
        if isinstance(raw, str):
            values = [float(x) for x in raw.strip().strip("[]").split(",") if x]
        else:
            values = [float(x) for x in raw]
        stored[(str(item_id), str(name), str(revision))] = values
    return stored


def import_three_items(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> dict[str, tuple[str, str]]:
    """Import three distinct PNG Items; return filename -> (item_id, item_dir)."""
    source = tmp_path / "src"
    source.mkdir()
    (source / "one.png").write_bytes(png_bytes(3, 5))
    (source / "two.png").write_bytes(png_bytes(4, 6))
    (source / "three.png").write_bytes(png_bytes(5, 7))
    execute_import(source, library=library_path, engine=migrated_engine, batch_id="b1")
    with migrated_engine.connect() as conn:
        rows = conn.execute(select(items.c.id, items.c.sha256, items.c.submitted_filename)).all()
    return {
        filename: (item_id, str(library_path / "items" / sha[:2] / item_id))
        for item_id, sha, filename in rows
    }


def test_rebuild_restores_embeddings_sidecars_and_is_idempotent(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    by_name = import_three_items(migrated_engine, library_path, tmp_path)
    item1_id, item1_dir = by_name["one.png"]
    item2_id, item2_dir = by_name["two.png"]
    vec_a1, vec_b2, vec_a2 = embedding_vector(0), embedding_vector(1), embedding_vector(2)
    write_embeddings_sidecar(Path(item1_dir), "model-a", "r1", vec_a1, sha256="a" * 64)
    write_embeddings_sidecar(Path(item1_dir), "model-b", "r2", vec_b2, sha256="b" * 64)
    write_embeddings_sidecar(Path(item2_dir), "model-a", "r1", vec_a2, sha256="a" * 64)

    expected_stored = {
        (item1_id, "model-a", "r1"): vec_a1,
        (item1_id, "model-b", "r2"): vec_b2,
        (item2_id, "model-a", "r1"): vec_a2,
    }
    expected_models = {
        ("model-a", "r1", "a" * 64, 512),
        ("model-b", "r2", "b" * 64, 512),
    }
    expected_ai_state = {
        (item1_id, "embed", "done", "r2"),
        (item2_id, "embed", "done", "r1"),
    }

    def projection() -> tuple[set[tuple], set[tuple]]:
        """Current (models, item_ai_state) rows normalized for comparison."""
        with migrated_engine.connect() as conn:
            model_rows = conn.execute(
                select(models.c.name, models.c.revision, models.c.sha256, models.c.dim)
            ).all()
            state_rows = conn.execute(
                select(
                    item_ai_state.c.item_id,
                    item_ai_state.c.kind,
                    item_ai_state.c.status,
                    item_ai_state.c.model_rev,
                )
            ).all()
        return {tuple(r) for r in model_rows}, {tuple(r) for r in state_rows}

    result = rebuild_index(library_path, engine=migrated_engine)
    assert result.errors == []
    assert result.items == 3
    assert stored_embeddings(migrated_engine) == expected_stored
    assert projection() == (expected_models, expected_ai_state)
    with migrated_engine.connect() as conn:
        model_ids_first = {
            (r.name, r.revision): r.id
            for r in conn.execute(select(models.c.id, models.c.name, models.c.revision)).all()
        }

    # Second rebuild without wiping: upserts, no duplicate rows, stable model ids.
    again = rebuild_index(library_path, engine=migrated_engine)
    assert again.errors == []
    assert stored_embeddings(migrated_engine) == expected_stored
    assert projection() == (expected_models, expected_ai_state)
    with migrated_engine.connect() as conn:
        model_ids_second = {
            (r.name, r.revision): r.id
            for r in conn.execute(select(models.c.id, models.c.name, models.c.revision)).all()
        }
    assert model_ids_second == model_ids_first

    # Wipe the AI projection entirely; sidecars alone must restore it exactly.
    with migrated_engine.begin() as conn:
        conn.execute(text("TRUNCATE embeddings, item_ai_state, models RESTART IDENTITY CASCADE"))
    assert stored_embeddings(migrated_engine) == {}
    restored = rebuild_index(library_path, engine=migrated_engine)
    assert restored.errors == []
    assert stored_embeddings(migrated_engine) == expected_stored
    assert projection() == (expected_models, expected_ai_state)


def test_rebuild_invalid_embeddings_sidecars_error_without_aborting(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    by_name = import_three_items(migrated_engine, library_path, tmp_path)
    bad_id, bad_dir = by_name["one.png"]
    good_id, good_dir = by_name["two.png"]
    vec_a = embedding_vector(3)
    write_embeddings_sidecar(Path(good_dir), "model-a", "r1", vec_a, sha256="a" * 64)
    # Corrupt JSON.
    write_embeddings_sidecar(Path(bad_dir), "model-x", "r1", [], raw_text="{not json")
    # Dim mismatch: model.dim and vector length are 384, not 512.
    write_embeddings_sidecar(
        Path(bad_dir), "model-b", "r2", embedding_vector(0)[:384], dim=384, sha256="b" * 64
    )
    # Filename<->content mismatch: filename says model-a/r9, content says model-b/r2.
    write_embeddings_sidecar(
        Path(bad_dir),
        "model-a",
        "r9",
        embedding_vector(1),
        sha256="b" * 64,
        content_name="model-b",
        content_revision="r2",
    )
    # Non-finite embedding value.
    non_finite = embedding_vector(2)
    non_finite[7] = float("nan")
    write_embeddings_sidecar(Path(bad_dir), "model-d", "r1", non_finite, sha256="d" * 64)

    result = rebuild_index(library_path, engine=migrated_engine)

    assert result.items == 3
    assert len(result.errors) == 4
    assert all(e.startswith(f"{bad_id}:") for e in result.errors)
    joined = "\n".join(result.errors)
    assert "embeddings.model-x.r1.json" in joined
    assert "embeddings.model-b.r2.json" in joined
    assert "embeddings.model-a.r9.json" in joined
    assert "embeddings.model-d.r1.json" in joined
    # Valid Item still restored; invalid Item contributes no AI rows.
    assert stored_embeddings(migrated_engine) == {(good_id, "model-a", "r1"): vec_a}
    with migrated_engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(models)).scalar() == 1
        state_rows = conn.execute(select(item_ai_state.c.item_id)).all()
        assert [r[0] for r in state_rows] == [good_id]


def test_rebuild_embeddings_sidecar_created_at_and_sha_tightening(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """created_at present must be ISO; sha256 present must be 64-hex.

    Absent created_at and null sha256 are tolerated (documented legacy).
    """
    by_name = import_three_items(migrated_engine, library_path, tmp_path)
    bad_date_id, bad_date_dir = by_name["one.png"]
    bad_sha_id, bad_sha_dir = by_name["two.png"]
    good_id, good_dir = by_name["three.png"]
    write_embeddings_sidecar(
        Path(bad_date_dir), "model-a", "r1", embedding_vector(0), created_at="not-a-date"
    )
    write_embeddings_sidecar(
        Path(bad_sha_dir), "model-a", "r1", embedding_vector(1), sha256="abc123"
    )
    vec_good = embedding_vector(2)
    write_embeddings_sidecar(
        Path(good_dir), "model-a", "r1", vec_good, sha256=None, created_at=None
    )

    result = rebuild_index(library_path, engine=migrated_engine)

    assert result.items == 3
    assert len(result.errors) == 2
    joined = "\n".join(result.errors)
    assert bad_date_id in joined and "created_at" in joined
    assert bad_sha_id in joined and "sha256" in joined
    assert stored_embeddings(migrated_engine) == {(good_id, "model-a", "r1"): vec_good}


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
