"""Exit-evidence import audit harness (#16): synthetic tree + reconciliation.

Generates a deterministic mixed-format source tree, recounts it independently
from the filesystem (plan rules: hidden/symlink skips, SHA-256 grouping,
magic-byte sniffing), then reconciles the dry-run plan, the executed import,
the DB projection, and every stored original. No behavior lives here — this
is measurement only, mirroring the #9 search-bench harness shape.
"""

import hashlib
import json
import os
import platform
import struct
import time
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, select, text

from nagame.ingest import build_plan, execute_import, verify_library
from nagame.store import hash_file, list_item_dirs, read_header, sniff
from nagame.tables import folders as folders_table
from nagame.tables import item_folders, items

SPECIALS_COUNT = 100
EMPTY_DIR_COUNT = 25
_JUNK_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini"}
# (kind, ext) cycle for bulk files; mixed previewable/download-only/unknown.
_PATTERN: list[tuple[str, str]] = [
    ("png", "png"),
    ("jpg", "jpg"),
    ("png", "png"),
    ("gif", "gif"),
    ("jpg", "jpg"),
    ("webp", "webp"),
    ("svg", "svg"),
    ("pdf", "pdf"),
    ("mp4", "mp4"),
    ("psd", "psd"),
    ("zip", "zip"),
    ("png", "png"),
    ("jpg", "jpg"),
    ("mp3", "mp3"),
    ("cr2", "cr2"),
    ("bin", "bin"),
    ("txt", "txt"),
    ("gif", "gif"),
]


def _tail(tag: str, size: int) -> bytes:
    """Deterministic filler bytes derived from a tag string."""
    out = bytearray()
    counter = 0
    while len(out) < size:
        out.extend(hashlib.sha256(f"{tag}:{counter}".encode()).digest())
        counter += 1
    return bytes(out[:size])


def _content(kind: str, index: int, seed: int = 16) -> tuple[bytes, str]:
    """Deterministic file bytes + extension for one synthetic bulk Item."""
    tag = f"nagame-audit-{seed}-{kind}-{index}"
    size = 96 + (index * 37) % 900
    width = 100 + index % 1800
    height = 80 + (index * 7) % 1200
    if kind == "png":
        ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
        body = (
            b"\x89PNG\r\n\x1a\n"
            + struct.pack(">I", len(ihdr))
            + b"IHDR"
            + ihdr
            + b"\x00\x00\x00\x00"
            + _tail(tag, size)
        )
        return body, "png"
    if kind == "jpg":
        sof = (
            b"\xff\xc0\x00\x11\x08"
            + struct.pack(">HH", height, width)
            + b"\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
        )
        body = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + _tail(tag, size) + sof + b"\xff\xd9"
        return body, "jpg"
    if kind == "gif":
        return b"GIF89a" + struct.pack("<HH", width, height) + _tail(tag, size), "gif"
    if kind == "webp":
        return b"RIFF" + struct.pack("<I", size + 12) + b"WEBP" + _tail(tag, size), "webp"
    if kind == "svg":
        text = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">'
            f'<rect id="n{index}" width="{width}" height="{height}"/></svg>\n'
        )
        return ((text * 4).encode() + _tail(tag, size)), "svg"
    if kind == "pdf":
        return b"%PDF-1.4\n" + _tail(tag, size), "pdf"
    if kind == "mp4":
        return struct.pack(">I", 24) + b"ftypisom" + _tail(tag, size), "mp4"
    if kind == "psd":
        return b"8BPS" + _tail(tag, size), "psd"
    if kind == "zip":
        return b"PK\x03\x04" + _tail(tag, size), "zip"
    if kind == "mp3":
        return b"ID3" + _tail(tag, size), "mp3"
    if kind == "cr2":
        return b"II*\x00" + _tail(tag, size), "cr2"
    if kind == "txt":
        return ((f"reference note {index}\n" * 8).encode() + _tail(tag, size)), "txt"
    return _tail(tag, size), "bin"


def _bulk_entry(index: int, seed: int) -> tuple[bytes, str]:
    """Bytes/ext for bulk file `index` (every 50th past halfway duplicates an earlier file)."""
    if index >= 5000 and index % 50 == 0:
        return _content(_PATTERN[(index - 5000) % len(_PATTERN)][0], index - 5000, seed)
    return _content(_PATTERN[index % len(_PATTERN)][0], index, seed)


def generate_tree(root: Path, total: int = 10000, *, seed: int = 16) -> dict[str, Any]:
    """Write the deterministic synthetic tree; return builder counts.

    `total` counts regular files (hidden ones included). The final
    SPECIALS_COUNT files are hand-picked edge cases (corrupt, empty,
    mislabeled, unreadable, case twins, duplicates, hidden); the rest is
    bulk spread round-robin over 100 leaf folders. 25 empty dirs and two
    symlinks (one file, one dir) are added on top — dirs/symlinks are not
    regular files. Re-running into a fresh root is byte-identical.
    """
    if total < SPECIALS_COUNT + 100:
        raise ValueError(f"total must be >= {SPECIALS_COUNT + 100}")
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    leaves = [root / f"root{r:02d}" / f"sub{s}" for r in range(20) for s in range(5)]
    for leaf in leaves:
        leaf.mkdir(parents=True, exist_ok=True)
    bulk = total - SPECIALS_COUNT
    for i in range(bulk):
        data, ext = _bulk_entry(i, seed)
        (leaves[i % len(leaves)] / f"file-{i:05d}.{ext}").write_bytes(data)

    specials = root / "specials"
    specials.mkdir(parents=True, exist_ok=True)
    (root / "other").mkdir(exist_ok=True)
    png_sig = (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">IIBBBBB", 3, 5, 8, 2, 0, 0, 0)
    )
    (specials / "truncated.png").write_bytes(png_sig)  # valid header, no image data
    (specials / "garbage.jpg").write_bytes(b"\x00\x01\x02not-a-jpeg" + _tail("garbage", 64))
    (specials / "empty.png").write_bytes(b"")
    (specials / "half.jpg").write_bytes(b"\xff\xd8\xff\xe0")
    (specials / "mislabeled.png").write_bytes(_content("jpg", 777, seed)[0])
    (specials / "fake.jpg").write_bytes(_content("png", 888, seed)[0])
    unreadable = specials / "unreadable.png"
    unreadable.write_bytes(_content("png", 999, seed)[0])
    unreadable.chmod(0o000)
    mixed = SPECIALS_COUNT - 21  # 79 template files fill the specials quota
    for k in range(mixed):
        kind, ext = _PATTERN[k % len(_PATTERN)]
        data, _ = _content(kind, 100_000 + k, seed)
        (specials / f"mixed-{k:03d}.{ext}").write_bytes(data)
    dup_bytes = _content("png", 4242, seed)[0]
    (specials / "dup-original.png").write_bytes(dup_bytes)
    (root / "other" / "dup-copy-1.png").write_bytes(dup_bytes)
    (root / "other" / "dup-copy-2.png").write_bytes(dup_bytes)
    (root / "Photos").mkdir(exist_ok=True)
    (root / "photos").mkdir(exist_ok=True)
    (root / "Photos" / "case.png").write_bytes(_content("png", 555, seed)[0])
    (root / "photos" / "case.jpg").write_bytes(_content("jpg", 556, seed)[0])
    (root / "Photos" / "Shot.png").write_bytes(_content("png", 557, seed)[0])
    (root / "Photos" / "shot.png").write_bytes(_content("png", 558, seed)[0])
    (root / ".hidden" / "inner").mkdir(parents=True, exist_ok=True)
    (root / ".hidden" / "secret.png").write_bytes(_content("png", 601, seed)[0])
    (root / ".hidden" / "inner" / "deep.png").write_bytes(_content("png", 602, seed)[0])
    (specials / ".hidden-note.png").write_bytes(_content("png", 603, seed)[0])
    (specials / "._appledouble.png").write_bytes(_content("png", 604, seed)[0])
    (root / ".DS_Store").write_bytes(b"junk")
    (root / "Thumbs.db").write_bytes(b"junk")
    (root / "top-level.txt").write_bytes(_content("txt", 605, seed)[0])

    empty_dirs = [f"empty-{i:02d}" for i in range(10)]
    empty_dirs += ["empty-deep", "empty-deep/a", "empty-deep/a/b", "empty-deep/a/b/c"]
    empty_dirs += [f"root00/leaf-empty-{i}" for i in range(5)]
    empty_dirs += ["Photos/empty-nested", "photos/empty-nested", "other/empty-child"]
    empty_dirs += [f"specials/empty-{i}" for i in range(3)]
    assert len(empty_dirs) == EMPTY_DIR_COUNT
    for rel in empty_dirs:
        (root / rel).mkdir(parents=True, exist_ok=True)
    (root / "link-to-file.png").symlink_to(specials / "dup-original.png")
    (root / "link-to-dir").symlink_to(root / "root00" / "sub0", target_is_directory=True)
    return {
        "total_regular_files": total,
        "bulk_files": bulk,
        "special_files": SPECIALS_COUNT,
        "empty_dirs": EMPTY_DIR_COUNT,
        "symlinks": 2,
        "seed": seed,
    }


def _is_hidden_rel(rel: Path) -> bool:
    """Hidden/system rule, restated from the spec (audit-side recount)."""
    return any(
        part.startswith(".") or part.startswith("._") or part in _JUNK_NAMES for part in rel.parts
    )


def ground_truth(root: Path) -> dict[str, Any]:
    """Recount the tree from the filesystem alone (independent of the plan)."""
    root = Path(root).resolve()
    skipped_entries: list[dict[str, str]] = []
    hidden_files: list[str] = []
    visited_dirs: list[str] = []
    submitted: list[str] = []

    def count_hidden_files(dir_path: Path) -> None:
        """Count regular files hidden under a skipped directory."""
        for p in sorted(dir_path.rglob("*")):
            if p.is_file() and not p.is_symlink():
                hidden_files.append(p.relative_to(root).as_posix())

    for current, dirs, files in os.walk(root):
        dirs.sort()
        current_path = Path(current)
        keep: list[str] = []
        for dirname in dirs:
            dir_path = current_path / dirname
            rel = dir_path.relative_to(root)
            if dir_path.is_symlink():
                skipped_entries.append({"path": rel.as_posix(), "reason": "symlink_not_followed"})
            elif _is_hidden_rel(rel):
                skipped_entries.append({"path": rel.as_posix(), "reason": "hidden_or_system"})
                count_hidden_files(dir_path)
            else:
                keep.append(dirname)
                visited_dirs.append(rel.as_posix())
        dirs[:] = keep
        for filename in sorted(files):
            file_path = current_path / filename
            rel = file_path.relative_to(root)
            if file_path.is_symlink():
                skipped_entries.append({"path": rel.as_posix(), "reason": "symlink_not_followed"})
            elif _is_hidden_rel(rel):
                skipped_entries.append({"path": rel.as_posix(), "reason": "hidden_or_system"})
                hidden_files.append(rel.as_posix())
            else:
                submitted.append(rel.as_posix())

    readable: list[str] = []
    unreadable: list[str] = []
    sha_by_path: dict[str, str] = {}
    unsupported: list[dict[str, str]] = []
    for rel in submitted:
        path = root / rel
        try:
            sha, _ = hash_file(path)
            kind = sniff(read_header(path), path.name)
        except OSError:
            unreadable.append(rel)
            continue
        readable.append(rel)
        sha_by_path[rel] = sha
        if not kind.previewable:
            reason = (
                "unrecognized_type_download_only"
                if kind.kind == "unknown"
                else "download_only_not_previewable"
            )
            unsupported.append({"path": rel, "reason": reason})
    seen: dict[str, str] = {}
    new_paths: list[str] = []
    duplicate_paths: list[str] = []
    for rel in readable:
        sha = sha_by_path[rel]
        if sha in seen:
            duplicate_paths.append(rel)
        else:
            seen[sha] = rel
            new_paths.append(rel)
    return {
        "regular_files": len(hidden_files) + len(submitted),
        "hidden_files": sorted(hidden_files),
        "skipped_entries": sorted(skipped_entries, key=lambda e: e["path"]),
        "visited_dirs": sorted(visited_dirs),
        "submitted": readable,
        "unreadable": sorted(unreadable),
        "new_paths": new_paths,
        "duplicate_paths": sorted(duplicate_paths),
        "unsupported": sorted(unsupported, key=lambda e: e["path"]),
        "sha_by_path": sha_by_path,
        "distinct_shas": sorted(seen),
    }


def reset_projection(engine: Engine) -> None:
    """Truncate projection tables so the audit import starts from empty."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE smart_folders, item_tags, item_folders, item_ai_state, "
                "embeddings, item_text, jobs, events, items, folders, tags, "
                "tag_aliases, tag_groups, models RESTART IDENTITY CASCADE"
            )
        )


def _loadavg() -> list[float]:
    """Current 1/5/15-minute load average."""
    return [round(v, 2) for v in os.getloadavg()]


def _diff_sample(expected: set[str], got: set[str], limit: int = 10) -> dict[str, Any]:
    """Symmetric-difference summary (capped) for a failed check."""
    return {
        "only_expected": sorted(expected - got)[:limit],
        "only_got": sorted(got - expected)[:limit],
        "only_expected_count": len(expected - got),
        "only_got_count": len(got - expected),
    }


def run_audit(
    source: Path, library: Path, engine: Engine, *, batch_id: str = "exit-audit-16"
) -> dict[str, Any]:
    """Plan → execute → recount DB/filesystem → reconcile every file."""
    source = Path(source).resolve()
    library = Path(library)
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: Any = None) -> None:
        """Record one reconciliation check."""
        checks.append({"name": name, "ok": ok, "detail": detail})

    truth = ground_truth(source)
    load_before = _loadavg()
    start = time.perf_counter()
    plan = build_plan(source, engine=engine, hash_files=True)
    plan_s = round(time.perf_counter() - start, 3)
    plan_dict = plan.to_dict()

    check(
        "plan_skipped_matches_truth",
        {e["path"]: e["reason"] for e in plan.skipped}
        == {e["path"]: e["reason"] for e in truth["skipped_entries"]},
        _diff_sample(
            {e["path"] for e in truth["skipped_entries"]}, {e["path"] for e in plan.skipped}
        ),
    )
    # build_plan records an unreadable file twice (sniff + hash stage);
    # the audit therefore compares stages by path set, not raw list.
    check(
        "plan_errors_match_unreadable",
        sorted({e["path"] for e in plan.errors}) == truth["unreadable"],
        {"plan_errors": plan.errors, "unreadable": truth["unreadable"]},
    )
    check(
        "plan_ingest_matches_new",
        sorted(e.path for e in plan.ingest) == sorted(truth["new_paths"]),
        _diff_sample(set(truth["new_paths"]), {e.path for e in plan.ingest}),
    )
    check(
        "plan_duplicates_match_truth",
        sorted(a["path"] for a in plan.duplicates) == truth["duplicate_paths"],
        _diff_sample(set(truth["duplicate_paths"]), {a["path"] for a in plan.duplicates}),
    )
    check(
        "plan_unsupported_matches_truth",
        {e["path"]: e["reason"] for e in plan.unsupported}
        == {e["path"]: e["reason"] for e in truth["unsupported"]},
        _diff_sample(
            {e["path"] for e in truth["unsupported"]}, {e["path"] for e in plan.unsupported}
        ),
    )
    check(
        "plan_folders_match_tree",
        sorted(plan.folders) == truth["visited_dirs"],
        _diff_sample(set(truth["visited_dirs"]), set(plan.folders)),
    )
    warning_pairs = [sorted(w["paths"]) for w in plan.case_collision_warnings]
    check(
        "case_collision_warnings",
        ["Photos", "photos"] in warning_pairs
        and ["Photos/Shot.png", "Photos/shot.png"] in warning_pairs,
        {"warnings": plan.case_collision_warnings},
    )

    start = time.perf_counter()
    result = execute_import(source, library=library, engine=engine, batch_id=batch_id)
    execute_s = round(time.perf_counter() - start, 3)
    check(
        "execute_new_items",
        result.new_items == len(truth["distinct_shas"]),
        {"new_items": result.new_items, "distinct_shas": len(truth["distinct_shas"])},
    )
    check(
        "execute_duplicates",
        sorted(result.duplicate_sources) == truth["duplicate_paths"],
        _diff_sample(set(truth["duplicate_paths"]), set(result.duplicate_sources)),
    )
    check(
        "execute_errors",
        sorted({e["path"] for e in result.errors}) == truth["unreadable"],
        {"errors": result.errors},
    )
    check(
        "execute_items_cover_submitted",
        sorted(i["path"] for i in result.items) == sorted(truth["submitted"]),
        _diff_sample(set(truth["submitted"]), {i["path"] for i in result.items}),
    )

    with engine.connect() as conn:
        db_shas = set(conn.execute(select(items.c.sha256)).scalars())
        db_folders = set(conn.execute(select(folders_table.c.path)).scalars())
        links = conn.execute(
            select(items.c.sha256, folders_table.c.path)
            .join(item_folders, item_folders.c.item_id == items.c.id)
            .join(folders_table, folders_table.c.id == item_folders.c.folder_id)
        ).all()
    check(
        "db_shas_match_distinct",
        db_shas == set(truth["distinct_shas"]),
        _diff_sample(set(truth["distinct_shas"]), db_shas),
    )
    check(
        "db_folders_match_tree",
        db_folders == set(truth["visited_dirs"]),
        _diff_sample(set(truth["visited_dirs"]), db_folders),
    )
    registry = json.loads((library / "library.json").read_text())
    registry_folders = {f["path"] for f in registry["folders"]}
    check(
        "registry_folders_match_tree",
        registry_folders == set(truth["visited_dirs"]),
        _diff_sample(set(truth["visited_dirs"]), registry_folders),
    )

    folders_by_sha: dict[str, set[str]] = {}
    for sha, path in links:
        folders_by_sha.setdefault(sha, set()).add(path)
    folder_misses: list[str] = []
    for rel in truth["submitted"]:
        parent = Path(rel).parent.as_posix()
        if parent == ".":
            continue
        if parent not in folders_by_sha.get(truth["sha_by_path"][rel], set()):
            folder_misses.append(rel)
    check("leaf_folder_membership", not folder_misses, {"misses": folder_misses[:10]})

    start = time.perf_counter()
    sweep_ok = 0
    sweep_bad: list[str] = []
    origin_to_sha: dict[str, str] = {}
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
        for entry in meta.get("provenance", []):
            origin_to_sha[str(entry.get("origin_path"))] = str(meta["sha256"])
    sweep_s = round(time.perf_counter() - start, 3)
    check(
        "hash_sweep_all_originals",
        sweep_ok == len(truth["distinct_shas"]) and not sweep_bad,
        {"verified": sweep_ok, "bad": sweep_bad[:10]},
    )
    expected_origins = {str(source / rel): truth["sha_by_path"][rel] for rel in truth["submitted"]}
    check(
        "provenance_covers_every_submission",
        origin_to_sha == expected_origins,
        _diff_sample(set(expected_origins), set(origin_to_sha)),
    )
    report = verify_library(library, engine=engine)
    check("verify_library_ok", report.ok, report.to_dict())

    unsupported_paths = {e["path"] for e in truth["unsupported"]}
    counts = {
        "regular_files_on_disk": truth["regular_files"],
        "hidden_or_system_files": len(truth["hidden_files"]),
        "unreadable_files": len(truth["unreadable"]),
        "submitted": len(truth["submitted"]),
        "stored_new_items": len(truth["new_paths"]),
        "exact_duplicates": len(truth["duplicate_paths"]),
        "distinct_stored_items": len(truth["distinct_shas"]),
        "unsupported_download_only_subset": len(unsupported_paths),
        "previewable_subset": len(truth["submitted"]) - len(unsupported_paths),
        "folders_in_tree": len(truth["visited_dirs"]),
        "symlink_entries_skipped": sum(
            1 for e in truth["skipped_entries"] if e["reason"] == "symlink_not_followed"
        ),
    }
    partition_ok = (
        counts["hidden_or_system_files"]
        + counts["unreadable_files"]
        + counts["stored_new_items"]
        + counts["exact_duplicates"]
        == counts["regular_files_on_disk"]
    )
    check("partition_sums_exactly", partition_ok, counts)
    failed = [{"stage": "plan", **e} for e in plan.errors] + [
        {"stage": "execute", **e} for e in result.errors
    ]
    return {
        "host": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "cpu_count": os.cpu_count(),
            "loadavg_before": load_before,
            "loadavg_after": _loadavg(),
        },
        "counts": counts,
        "plan": {
            "ingest": len(plan_dict["ingest"]),
            "duplicates": len(plan_dict["duplicates"]),
            "unsupported": len(plan_dict["unsupported"]),
            "skipped": len(plan_dict["skipped"]),
            "errors": plan_dict["errors"],
            "folders": len(plan_dict["folders"]),
            "total_bytes": plan_dict["total_bytes"],
            "duplicate_bytes": plan_dict["duplicate_bytes"],
            "projected_gb": plan_dict["projected_gb"],
            "projected_basis": plan_dict["projected_basis"],
        },
        "execute": {
            "batch_id": result.batch_id,
            "new_items": result.new_items,
            "duplicates": len(result.duplicate_sources),
            "errors": result.errors,
            "folders_created": result.folders_created,
        },
        "failures": failed,
        "hash_sweep": {"verified": sweep_ok, "bad": sweep_bad, "seconds": sweep_s},
        "timings_seconds": {
            "plan": plan_s,
            "execute": execute_s,
            "hash_sweep": sweep_s,
            "ms_per_submitted_file": round(execute_s * 1000 / max(1, len(truth["submitted"])), 3),
        },
        "checks": checks,
        "ok": all(c["ok"] for c in checks),
    }
