"""Decodable-corpus generator + import reconciliation for the O8b tag gate (#46).

The #16/#43 audit corpus (`nagame.import_audit`) emits header+garbage-tail
files that do not decode, so preview derivatives and scroll-with-real-images
were never measurable (O8 addendum in docs/evidence-v1-exit.md). This bench
generates a deterministic corpus of *real* Pillow JPEG/PNG images (noisy
gradients, varied dimensions, ~200-800 KB each), imports it through the real
`execute_import` path into a scratch library, and reconciles counts
(generated == stored, import failures listed).

Usage (from apps/api, against a disposable test-named database):
  TEST_DATABASE_URL=postgresql+psycopg://nagame:change-me@127.0.0.1:55553/nagame_test_o8b \
    uv run python bench/decodable_corpus.py --count 10000 --seed 46

Scratch (source tree + library + report.json) lives under --work-root
(default: <worktree>/.audit-o8b/), inside the worktree, and is kept for the
downstream drain/scroll phases unless --wipe-after is given. Per-file RNG is
seeded by (seed, index), so output bytes are identical regardless of the
--workers count. Refuses non-test databases (name must contain
test/bench/audit, or --force) because the run truncates the projection.
"""

import argparse
import json
import os
import platform
import random
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from PIL import Image
from sqlalchemy import create_engine, func, select

from nagame.import_audit import reset_projection
from nagame.ingest import execute_import
from nagame.store import hash_file, list_item_dirs
from nagame.tables import items

LEAF_COUNT = 100  # root00..root19 x sub0..sub4, round-robin (mirrors #16)

# Orientation mix ~60/30/10 landscape/portrait/square; format mix 75/25 jpg/png.


def _image_bytes(rng: random.Random, kind: str, width: int, height: int) -> bytes:
    """One noisy-gradient JPEG/PNG encoded from `rng` (deterministic bytes)."""
    if kind == "png":
        tile, alpha = 16, rng.uniform(0.35, 0.6)
    else:
        tile, alpha = 256, rng.uniform(0.35, 0.8)
    base = Image.linear_gradient("L").resize((tile, tile))
    channels = []
    for _ in range(3):
        gain = rng.uniform(0.4, 1.0)
        offset = rng.randint(0, 90)
        channels.append(
            base.point(lambda v, g=gain, o=offset: max(0, min(255, int(v * g) + o)))
        )
    gradient = Image.merge("RGB", channels)
    noise = Image.frombytes("RGB", (tile, tile), rng.randbytes(tile * tile * 3))
    image = Image.blend(gradient, noise, alpha).resize((width, height), Image.BILINEAR)
    buffer = BytesIO()
    if kind == "png":
        image.save(buffer, "PNG")
    else:
        image.save(buffer, "JPEG", quality=rng.randint(80, 90))
    return buffer.getvalue()


def _generate_one(job: tuple[int, str, int]) -> dict[str, Any]:
    """Generate file `index` under `root`; return its manifest row."""
    index, root_text, seed = job
    rng = random.Random(seed * 1_000_003 + index)
    roll = rng.random()
    if roll < 0.60:
        orientation = "landscape"
        width = rng.randint(1150, 1750)
        height = round(width * rng.uniform(0.58, 0.82))
    elif roll < 0.90:
        orientation = "portrait"
        height = rng.randint(1150, 1750)
        width = round(height * rng.uniform(0.58, 0.82))
    else:
        orientation = "square"
        width = height = rng.randint(950, 1250)
    kind = "png" if rng.random() < 0.25 else "jpg"
    if kind == "png" and max(width, height) > 1500:  # keep PNGs in the size band
        scale = 1500 / max(width, height)
        width, height = round(width * scale), round(height * scale)
    ext = "png" if kind == "png" else "jpg"
    leaf = Path(root_text) / f"root{index % 20:02d}" / f"sub{(index // 20) % 5}"
    leaf.mkdir(parents=True, exist_ok=True)
    path = leaf / f"file-{index:05d}.{ext}"
    data = _image_bytes(rng, kind, width, height)
    path.write_bytes(data)
    return {
        "index": index,
        "path": path.relative_to(Path(root_text)).as_posix(),
        "format": kind,
        "orientation": orientation,
        "width": width,
        "height": height,
        "bytes": len(data),
    }


def generate_corpus(
    root: Path, count: int = 10000, *, seed: int = 46, workers: int = 2
) -> dict[str, Any]:
    """Write `count` decodable images under `root`; return the manifest summary."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    jobs = [(i, str(root), seed) for i in range(count)]
    started = time.perf_counter()
    if workers > 1:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            rows = list(pool.map(_generate_one, jobs, chunksize=64))
    else:
        rows = [_generate_one(job) for job in jobs]
    sizes = [r["bytes"] for r in rows]
    by_format: dict[str, int] = {}
    by_orientation: dict[str, int] = {}
    for row in rows:
        by_format[row["format"]] = by_format.get(row["format"], 0) + 1
        by_orientation[row["orientation"]] = by_orientation.get(row["orientation"], 0) + 1
    in_band = sum(1 for s in sizes if 200 * 1024 <= s <= 800 * 1024)
    return {
        "generated_files": len(rows),
        "by_format": by_format,
        "by_orientation": by_orientation,
        "total_bytes": sum(sizes),
        "size_kb_min": round(min(sizes) / 1024, 1),
        "size_kb_mean": round(sum(sizes) / len(sizes) / 1024, 1),
        "size_kb_max": round(max(sizes) / 1024, 1),
        "files_in_200_800kb_band": in_band,
        "seconds": round(time.perf_counter() - started, 3),
        "seed": seed,
        "workers": workers,
        "manifest": rows,
    }


def _migrate(database_url: str) -> None:
    """Bring the target database to Alembic head (same path as import_audit)."""
    from alembic.config import Config

    from alembic import command

    api_dir = Path(__file__).resolve().parents[1]
    os.environ["DATABASE_URL"] = database_url
    config = Config(str(api_dir / "alembic.ini"))
    config.set_main_option("script_location", str(api_dir / "alembic"))
    command.upgrade(config, "head")


def run(
    source: Path, library: Path, engine: Any, manifest: dict[str, Any]
) -> dict[str, Any]:
    """Import the generated corpus via `execute_import` and reconcile counts."""
    load_before = [round(v, 2) for v in os.getloadavg()]
    started = time.perf_counter()
    result = execute_import(source, library=library, engine=engine, batch_id="o8b-decodable")
    execute_s = round(time.perf_counter() - started, 3)
    with engine.connect() as conn:
        db_items = int(conn.execute(select(func.count()).select_from(items)).scalar_one())
        status_rows = conn.execute(
            select(items.c.preview_status, func.count()).group_by(items.c.preview_status)
        ).all()
    sweep_ok = 0
    sweep_bad: list[str] = []
    for item_dir in list_item_dirs(library):
        meta = json.loads((item_dir / "meta.json").read_text())
        originals = [p for p in item_dir.iterdir() if p.name.startswith("original.")]
        if len(originals) != 1:
            sweep_bad.append(f"{item_dir.name}: {len(originals)} originals")
            continue
        sha, _ = hash_file(originals[0])
        if sha != meta["sha256"]:
            sweep_bad.append(f"{item_dir.name}: hash mismatch")
        else:
            sweep_ok += 1
    generated = manifest["generated_files"]
    reconciled = (
        db_items == generated
        and result.new_items == generated
        and not result.errors
        and sweep_ok == generated
        and not sweep_bad
    )
    return {
        "host": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "cpu_count": os.cpu_count(),
            "loadavg_before": load_before,
            "loadavg_after": [round(v, 2) for v in os.getloadavg()],
        },
        "generated": {k: v for k, v in manifest.items() if k != "manifest"},
        "execute": {
            "batch_id": result.batch_id,
            "new_items": result.new_items,
            "duplicates": len(result.duplicate_sources),
            "errors": result.errors,
            "folders_created": result.folders_created,
            "seconds": execute_s,
            "ms_per_file": round(execute_s * 1000 / max(1, generated), 3),
        },
        "db_items": db_items,
        "preview_status_at_import": {str(k): int(v) for k, v in status_rows},
        "hash_sweep": {"verified": sweep_ok, "bad": sweep_bad},
        "failures": list(result.errors),
        "reconciled": reconciled,
    }


def main() -> int:
    """Generate + import + reconcile; print the JSON report (kept in work-root)."""
    parser = argparse.ArgumentParser(description="nagame O8b decodable corpus bench (#46)")
    parser.add_argument("--count", type=int, default=10000)
    parser.add_argument("--seed", type=int, default=46)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL") or os.environ.get("TEST_DATABASE_URL") or "",
    )
    parser.add_argument(
        "--work-root",
        default=str(Path(__file__).resolve().parents[3] / ".audit-o8b"),
        help="scratch dir for source tree + library (inside the worktree)",
    )
    parser.add_argument("--wipe-after", action="store_true", help="remove scratch tree/library")
    parser.add_argument("--force", action="store_true", help="run on a non-test database")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url (or DATABASE_URL/TEST_DATABASE_URL) is required")
    db_name = urlparse(args.database_url).path.lstrip("/")
    if not args.force and not any(s in db_name for s in ("test", "bench", "audit")):
        parser.error(
            f"refusing to truncate database {db_name!r}: "
            "name must contain test/bench/audit (or --force)"
        )
    work_root = Path(args.work_root)
    source = work_root / "src"
    library = work_root / "library"
    for path in (source, library):
        if path.exists():
            shutil.rmtree(path)
    library.mkdir(parents=True)
    manifest = generate_corpus(source, args.count, seed=args.seed, workers=args.workers)
    _migrate(args.database_url)
    engine = create_engine(args.database_url)
    try:
        reset_projection(engine)
        report = run(source, library, engine, manifest)
    finally:
        engine.dispose()
    (work_root / "corpus_report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    if args.wipe_after:
        shutil.rmtree(work_root, ignore_errors=True)
    return 0 if report["reconciled"] else 1


if __name__ == "__main__":
    sys.exit(main())
