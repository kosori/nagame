"""Exit-audit harness seam (#16): deterministic tree + independent recount.

No database: generate_tree/ground_truth are pure filesystem functions. The
full 10k run is the manual bench (bench/import_audit.py); this pins the
generator/recount shape the audit numbers rely on.
"""

from pathlib import Path

from nagame.import_audit import generate_tree, ground_truth


def _manifest(root: Path) -> dict[str, str]:
    """relpath -> sha256 prefix for every regular file (determinism witness)."""
    import hashlib

    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            try:
                out[path.relative_to(root).as_posix()] = hashlib.sha256(
                    path.read_bytes()
                ).hexdigest()[:12]
            except OSError:
                out[path.relative_to(root).as_posix()] = "unreadable"
    return out


def test_tree_is_deterministic_and_recounts_exactly(tmp_path: Path) -> None:
    """Same seed → byte-identical tree; recount partition sums to the file total."""
    first = generate_tree(tmp_path / "a", 300)
    second = generate_tree(tmp_path / "b", 300)
    assert first == second
    assert _manifest(tmp_path / "a") == _manifest(tmp_path / "b")

    truth = ground_truth(tmp_path / "a")
    assert truth["regular_files"] == 300
    assert (
        len(truth["hidden_files"])
        + len(truth["unreadable"])
        + len(truth["new_paths"])
        + len(truth["duplicate_paths"])
        == 300
    )
    assert "specials/unreadable.png" in truth["unreadable"]
    assert "Photos/empty-nested" in truth["visited_dirs"]
    assert "empty-deep/a/b/c" in truth["visited_dirs"]
    skipped = {e["path"]: e["reason"] for e in truth["skipped_entries"]}
    assert skipped["link-to-file.png"] == "symlink_not_followed"
    assert skipped["link-to-dir"] == "symlink_not_followed"
    assert skipped[".DS_Store"] == "hidden_or_system"
    unsupported = {e["path"] for e in truth["unsupported"]}
    assert "specials/empty.png" in unsupported  # zero-byte: unknown, download-only
    assert "top-level.txt" in unsupported


def test_case_collision_pair_present_in_tree(tmp_path: Path) -> None:
    """Photos/photos roots and Shot.png/shot.png files both exist for warnings."""
    generate_tree(tmp_path / "src", 300)
    truth = ground_truth(tmp_path / "src")
    assert {"Photos", "photos"} <= set(truth["visited_dirs"])
    assert "Photos/Shot.png" in truth["sha_by_path"]
    assert "Photos/shot.png" in truth["sha_by_path"]
    assert truth["sha_by_path"]["Photos/Shot.png"] != truth["sha_by_path"]["Photos/shot.png"]
