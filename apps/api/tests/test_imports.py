"""Imports seam (#10): upload streaming, URL SSRF guard, zip quotas, disk guardrails.

Service layer against real Postgres + temp library (conftest), plus the URL
network edge faked at the transport seam (resolver + transport) so redirect /
DNS-rebinding shapes are exercisable without a public server. The SSRF
validator itself is also exercised with the real resolver for literal hosts.
"""

import hashlib
import io
import json
import struct
import zipfile
from collections.abc import Iterable
from pathlib import Path

import pytest
from sqlalchemy import Engine, func, select, text

from nagame import imports
from nagame.imports import (
    DiskCriticalError,
    DiskInsufficientError,
    UploadTooLargeError,
    UrlImportError,
    ZipImportError,
    ZipLimits,
    disk_status,
    ensure_disk_capacity,
    import_from_url,
    import_upload,
    import_zip,
    stream_to_staging,
)
from nagame.store import list_item_dirs
from nagame.tables import items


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


def item_count(engine: Engine) -> int:
    """Projection row count."""
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(items)).scalar() or 0


def only_item_meta(engine: Engine, library_path: Path) -> dict:
    """meta.json of the single ingested Item."""
    with engine.connect() as conn:
        row = conn.execute(select(items)).mappings().one()
    meta = json.loads(
        (library_path / "items" / row["sha256"][:2] / row["id"] / "meta.json").read_text()
    )
    return {**dict(row), **meta, "_meta": meta}


def staging_children(library_path: Path) -> list[Path]:
    """Leftovers under library/staging (must be empty after every import)."""
    root = library_path / "staging"
    return sorted(root.rglob("*")) if root.is_dir() else []


# --- disk guardrails -------------------------------------------------------


def test_disk_status_thresholds() -> None:
    """75% warns, 85% is critical; ok below 75."""
    assert disk_status(Path("/tmp"), usage=(1000, 749, 251)).level == "ok"
    assert disk_status(Path("/tmp"), usage=(1000, 750, 250)).level == "warn"
    assert disk_status(Path("/tmp"), usage=(1000, 849, 151)).level == "warn"
    assert disk_status(Path("/tmp"), usage=(1000, 850, 150)).level == "critical"
    status = disk_status(Path("/tmp"), usage=(1000, 800, 200))
    assert (status.total_bytes, status.used_bytes, status.free_bytes) == (1000, 800, 200)
    assert status.used_percent == 80.0


def test_disk_capacity_refuses_at_critical_and_when_projected_does_not_fit() -> None:
    """Critical usage refuses even zero-projected writes; oversized projections refuse."""
    with pytest.raises(DiskCriticalError):
        ensure_disk_capacity(Path("/tmp"), 0, usage=(1000, 900, 100))
    with pytest.raises(DiskInsufficientError):
        ensure_disk_capacity(Path("/tmp"), 201, usage=(1000, 100, 200))
    # Projected write crossing into critical is refused gracefully too.
    with pytest.raises(DiskCriticalError):
        ensure_disk_capacity(Path("/tmp"), 60, usage=(1000, 800, 200))
    ok = ensure_disk_capacity(Path("/tmp"), 40, usage=(1000, 800, 200))
    assert ok.level == "warn"


# --- streaming upload staging ----------------------------------------------


def test_stream_to_staging_hashes_and_counts(tmp_path: Path) -> None:
    """Staging copy hashes during the stream and reports size + sha."""
    chunks = [png_bytes()[:10], png_bytes()[10:]]
    staged = stream_to_staging(iter(chunks), tmp_path / "staging", "shot.png", max_bytes=10_000)
    assert staged.size_bytes == len(png_bytes())
    assert staged.sha256 == hashlib.sha256(png_bytes()).hexdigest()
    assert staged.path.read_bytes() == png_bytes()
    assert staged.filename == "shot.png"


def test_stream_to_staging_over_cap_aborts_and_cleans_up(tmp_path: Path) -> None:
    """Crossing the byte cap mid-stream removes the partial staged file."""
    chunks = [b"x" * 600, b"y" * 600]
    with pytest.raises(UploadTooLargeError):
        stream_to_staging(iter(chunks), tmp_path / "staging", "big.png", max_bytes=1000)
    leftovers = [p for p in (tmp_path / "staging").rglob("*")] if (tmp_path / "staging").exists() else []
    assert leftovers == []


def test_stream_to_staging_reader_failure_cleans_up(tmp_path: Path) -> None:
    """A reader that raises mid-stream leaves no staged partial behind."""

    def boom() -> Iterable[bytes]:
        yield b"partial"
        raise RuntimeError("client went away")

    with pytest.raises(RuntimeError, match="client went away"):
        stream_to_staging(boom(), tmp_path / "staging", "gone.png", max_bytes=10_000)
    leftovers = [p for p in (tmp_path / "staging").rglob("*")] if (tmp_path / "staging").exists() else []
    assert leftovers == []


# --- web upload through the shared pipeline ---------------------------------


def test_web_upload_lands_through_ingest_pipeline_with_provenance(
    migrated_engine: Engine, library_path: Path
) -> None:
    """Upload = same staging/hash/ULID pipeline; provenance records web_upload."""
    body = png_bytes()
    outcome = import_upload(
        iter([body]), "holiday.png", library_path, migrated_engine, batch_id="up-1"
    )
    assert outcome.result.new_items == 1
    assert outcome.result.errors == []
    item = only_item_meta(migrated_engine, library_path)
    assert item["ext"] == "png"
    assert item["submitted_filename"] == "holiday.png"
    assert item["title"] == "holiday"
    provenance = item["provenance"]
    assert len(provenance) == 1
    assert provenance[0]["source"] == "web_upload"
    assert provenance[0]["origin_path"] == "holiday.png"
    assert provenance[0]["batch_id"] == "up-1"
    assert list_item_dirs(library_path)
    assert staging_children(library_path) == []


def test_web_upload_duplicate_appends_provenance_no_second_item(
    migrated_engine: Engine, library_path: Path
) -> None:
    """Identical bytes uploaded twice: one Item, two SourceProvenance entries."""
    body = png_bytes()
    import_upload(iter([body]), "a.png", library_path, migrated_engine, batch_id="b1")
    again = import_upload(iter([body]), "b.png", library_path, migrated_engine, batch_id="b2")
    assert again.result.new_items == 0
    assert again.result.duplicate_sources == ["b.png"]
    assert again.result.items[0]["outcome"] == "duplicate"
    assert item_count(migrated_engine) == 1
    assert len(list_item_dirs(library_path)) == 1
    item = only_item_meta(migrated_engine, library_path)
    assert [p["origin_path"] for p in item["provenance"]] == ["a.png", "b.png"]
    assert [p["batch_id"] for p in item["provenance"]] == ["b1", "b2"]


def test_web_upload_into_folder_unions_on_duplicate(
    migrated_engine: Engine, library_path: Path
) -> None:
    """Folder drop context unions membership on duplicate re-add."""
    body = png_bytes()
    import_upload(
        iter([body]), "a.png", library_path, migrated_engine, folder="refs/one"
    )
    import_upload(
        iter([body]), "a.png", library_path, migrated_engine, folder="refs/two"
    )
    item = only_item_meta(migrated_engine, library_path)
    folder_ids = item["folder_ids"]
    with migrated_engine.connect() as conn:
        from nagame.tables import folders

        got = set(conn.execute(select(folders.c.path).where(folders.c.id.in_(folder_ids))).scalars())
    assert got == {"refs/one", "refs/two"}


def test_web_upload_over_cap_aborts_with_no_item_and_no_staging(
    migrated_engine: Engine, library_path: Path
) -> None:
    """Oversized upload: rejected mid-stream, nothing lands, staging cleaned."""
    with pytest.raises(UploadTooLargeError):
        import_upload(
            iter([b"x" * 500, b"y" * 500]),
            "big.png",
            library_path,
            migrated_engine,
            max_bytes=100,
        )
    assert item_count(migrated_engine) == 0
    assert list_item_dirs(library_path) == []
    assert staging_children(library_path) == []


def test_web_upload_refused_at_disk_critical(
    migrated_engine: Engine, library_path: Path
) -> None:
    """At >=85% disk the upload is refused gracefully before any write."""
    with pytest.raises(DiskCriticalError):
        import_upload(
            iter([png_bytes()]),
            "a.png",
            library_path,
            migrated_engine,
            disk_usage=(1000, 900, 100),
        )
    assert item_count(migrated_engine) == 0
    assert staging_children(library_path) == []
