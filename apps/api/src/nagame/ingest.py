"""Ingest service: pure dry-run plan, execute, verify/repair, rebuild, watcher.

Truth order per submission: stream-copy to staging while hashing -> SHA-256
miss allocates a ULID and publishes `meta.json` + `original.<ext>` by atomic
rename into the shard -> DB projection insert (UNIQUE sha256 arbitrates
races; the loser discards its staged copy and appends SourceProvenance).
Duplicates never create a second Item dir; the taxonomy duplicate-merge
service unions leaf Folder/tag memberships and fills only empty fields.
"""

import contextlib
import json
import math
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, delete, insert, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from nagame.store import (
    META_VERSION,
    empty_registry,
    ensure_library_dirs,
    hash_file,
    item_dir_for,
    item_lock,
    list_item_dirs,
    load_registry,
    mutate_registry,
    new_ulid,
    read_header,
    serialize_registry,
    sniff,
    stream_copy_hash,
    write_item_meta_first,
)
from nagame.tables import (
    boards,
    embeddings,
    events,
    folders,
    item_ai_state,
    item_color_histograms,
    item_folders,
    item_tags,
    item_text,
    items,
    jobs,
    models,
    smart_folders,
    spots,
    tag_aliases,
    tag_group_members,
    tag_groups,
    tags,
)
from nagame.taxonomy import merge_duplicate, resolve_or_create_tag_entries

HIDDEN_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini"}


def _now_iso() -> str:
    """Current UTC time as ISO-8601 text for meta.json."""
    return datetime.now(UTC).isoformat()


def _now() -> datetime:
    """Current timezone-aware UTC instant for DB rows."""
    return datetime.now(UTC)


def _is_hidden(rel: Path) -> bool:
    """Hidden/system check: dot components, AppleDouble, known junk names."""
    return any(
        part.startswith(".") or part.startswith("._") or part in HIDDEN_NAMES for part in rel.parts
    )


@dataclass
class PlanEntry:
    """One source file in a dry-run plan."""

    path: str  # POSIX relative path
    source_path: str
    folder_path: str | None  # leaf Folder relative path, None at source root
    size_bytes: int
    sha256: str | None = None
    # Provenance overrides for non-path ingress (web upload / URL / zip, #10).
    # None keeps the #4 path-import shape: origin_path = source_path.
    source_kind: str | None = None
    origin_url: str | None = None
    origin_path_override: str | None = None
    source_url: str | None = None  # display field; fills empty on duplicate

    def to_dict(self) -> dict:
        """JSON-ready plan entry."""
        return {
            "path": self.path,
            "bytes": self.size_bytes,
            "folder": self.folder_path,
            "sha256": self.sha256,
        }


@dataclass
class ImportPlan:
    """Pure dry-run result: computed without writing library or DB."""

    source: str
    ingest: list[PlanEntry] = field(default_factory=list)
    duplicates: list[dict] = field(default_factory=list)
    unsupported: list[dict] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)
    folders: list[str] = field(default_factory=list)
    case_collision_warnings: list[dict] = field(default_factory=list)
    total_bytes: int = 0
    duplicate_bytes: int = 0
    new_items: int = 0
    hash_computed: bool = False

    @property
    def projected_bytes(self) -> int:
        """Bytes an execute would land: new-Item bytes when hashed, else total."""
        if self.hash_computed:
            return sum(e.size_bytes for e in self.ingest)
        return self.total_bytes

    @property
    def projected_basis(self) -> str:
        """Projection honesty basis: hashed-new-bytes vs unhashed upper bound."""
        return "new_bytes_hashed" if self.hash_computed else "total_unhashed_upper_bound"

    def to_dict(self) -> dict:
        """JSON-ready plan (projected_gb = projected_bytes / 1e9; total kept for compat)."""
        return {
            "source": self.source,
            "ingest": [e.to_dict() for e in self.ingest],
            "duplicates": self.duplicates,
            "unsupported": self.unsupported,
            "skipped": self.skipped,
            "errors": self.errors,
            "folders": self.folders,
            "case_collision_warnings": self.case_collision_warnings,
            "total_bytes": self.total_bytes,
            "duplicate_bytes": self.duplicate_bytes,
            "projected_bytes": self.projected_bytes,
            "projected_gb": round(self.projected_bytes / 1e9, 6),
            "projected_basis": self.projected_basis,
            "new_items": self.new_items,
            "hash_computed": self.hash_computed,
        }


@dataclass
class ImportResult:
    """Outcome of an executed import."""

    batch_id: str
    new_items: int = 0
    duplicate_sources: list[str] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)
    folders_created: int = 0
    items: list[dict] = field(default_factory=list)  # {path, item_id, outcome}

    def to_dict(self) -> dict:
        """JSON-ready import summary."""
        return {
            "batch_id": self.batch_id,
            "new_items": self.new_items,
            "duplicates": self.duplicate_sources,
            "errors": self.errors,
            "folders_created": self.folders_created,
            "items": self.items,
        }


@dataclass
class RebuildResult:
    """Counts from rebuild-index."""

    items: int = 0
    folders: int = 0
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        """JSON-ready rebuild summary."""
        return {"items": self.items, "folders": self.folders, "errors": self.errors}


@dataclass
class VerifyReport:
    """Drift between library files (truth) and the DB projection.

    `orphan_dirs` are unadoptable Item dirs with no DB row (corrupt
    meta, missing original, or sha mismatch — e.g. a partial-rmtree
    leftover); `verify --repair` removes and lists them in
    `removed_orphans` (#28). `removed_orphans` records what a repair
    pass deleted, so it never counts against `ok`.
    """

    corrupt_meta: list[str] = field(default_factory=list)
    stale_meta: list[str] = field(default_factory=list)
    missing_original: list[str] = field(default_factory=list)
    hash_mismatch: list[str] = field(default_factory=list)
    unprojected: list[str] = field(default_factory=list)
    orphan_dirs: list[str] = field(default_factory=list)
    removed_orphans: list[str] = field(default_factory=list)
    missing_dirs: list[str] = field(default_factory=list)
    staging_orphans: list[str] = field(default_factory=list)
    missing_registry: bool = False
    meta_ahead: list[str] = field(default_factory=list)
    legacy_meta_wins: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True when files and projection agree."""
        return not any(
            [
                self.corrupt_meta,
                self.stale_meta,
                self.missing_original,
                self.hash_mismatch,
                self.unprojected,
                self.orphan_dirs,
                self.missing_dirs,
                self.staging_orphans,
                bool(self.missing_registry),
                self.meta_ahead,
                self.legacy_meta_wins,
                self.conflicts,
            ]
        )

    def to_dict(self) -> dict:
        """JSON-ready verify report."""
        return {
            "ok": self.ok,
            "corrupt_meta": self.corrupt_meta,
            "stale_meta": self.stale_meta,
            "missing_original": self.missing_original,
            "hash_mismatch": self.hash_mismatch,
            "unprojected": self.unprojected,
            "orphan_dirs": self.orphan_dirs,
            "removed_orphans": self.removed_orphans,
            "missing_dirs": self.missing_dirs,
            "staging_orphans": self.staging_orphans,
            "missing_registry": self.missing_registry,
            "meta_ahead": self.meta_ahead,
            "legacy_meta_wins": self.legacy_meta_wins,
            "conflicts": self.conflicts,
        }


def build_plan(source: Path, engine: Engine | None = None, hash_files: bool = False) -> ImportPlan:
    """Pure dry-run plan: reads source (and DB shas when hashing), writes nothing."""
    source = Path(source).resolve()
    plan = ImportPlan(source=str(source), hash_computed=hash_files)
    entries: list[PlanEntry] = []

    if source.is_file():
        rel = Path(source.name)
        if _is_hidden(rel):
            plan.skipped.append({"path": rel.as_posix(), "reason": "hidden_or_system"})
        else:
            entries.append(PlanEntry(rel.as_posix(), str(source), None, source.stat().st_size))
    else:
        all_dirs: list[Path] = []
        for root, dirs, files in os.walk(source):
            dirs.sort()
            root_path = Path(root)
            keep_dirs: list[str] = []
            for dirname in dirs:
                dir_path = root_path / dirname
                rel_dir = dir_path.relative_to(source)
                if dir_path.is_symlink():
                    plan.skipped.append(
                        {"path": rel_dir.as_posix(), "reason": "symlink_not_followed"}
                    )
                elif _is_hidden(rel_dir):
                    plan.skipped.append({"path": rel_dir.as_posix(), "reason": "hidden_or_system"})
                else:
                    keep_dirs.append(dirname)
                    all_dirs.append(rel_dir)
            dirs[:] = keep_dirs
            for filename in sorted(files):
                file_path = root_path / filename
                rel = file_path.relative_to(source)
                if file_path.is_symlink():
                    plan.skipped.append({"path": rel.as_posix(), "reason": "symlink_not_followed"})
                    continue
                if _is_hidden(rel):
                    plan.skipped.append({"path": rel.as_posix(), "reason": "hidden_or_system"})
                    continue
                folder = rel.parent.as_posix() if rel.parent != Path(".") else None
                entries.append(
                    PlanEntry(rel.as_posix(), str(file_path), folder, file_path.stat().st_size)
                )
        plan.folders = sorted(d.as_posix() for d in all_dirs)
        _add_case_warnings(plan, [d.as_posix() for d in all_dirs], [e.path for e in entries])

    plan.total_bytes = sum(e.size_bytes for e in entries)

    for entry in entries:
        try:
            kind = sniff(read_header(Path(entry.source_path)), Path(entry.path).name)
        except OSError as exc:
            plan.errors.append({"path": entry.path, "reason": f"unreadable: {exc}"})
            continue
        if not kind.previewable:
            reason = (
                "unrecognized_type_download_only"
                if kind.kind == "unknown"
                else "download_only_not_previewable"
            )
            plan.unsupported.append({"path": entry.path, "reason": reason})
        entry._sniff = kind  # type: ignore[attr-defined]

    if hash_files:
        existing: set[str] = set()
        if engine is not None:
            with engine.connect() as conn:
                existing = set(conn.execute(select(items.c.sha256)).scalars())
        seen: dict[str, str] = {}
        for entry in entries:
            try:
                sha, _ = hash_file(Path(entry.source_path))
            except OSError as exc:
                plan.errors.append({"path": entry.path, "reason": f"hash_failed: {exc}"})
                continue
            entry.sha256 = sha
            if sha in existing or sha in seen:
                plan.duplicates.append(
                    {
                        "path": entry.path,
                        "bytes": entry.size_bytes,
                        "sha256": sha,
                        "reason": "exact_duplicate",
                        "duplicate_of": seen.get(sha),
                    }
                )
                plan.duplicate_bytes += entry.size_bytes
            else:
                seen[sha] = entry.path
                plan.ingest.append(entry)
        plan.new_items = len(plan.ingest)
    else:
        plan.ingest = entries
        plan.new_items = len(entries)
    return plan


def _add_case_warnings(plan: ImportPlan, folder_paths: list[str], file_paths: list[str]) -> None:
    """Warn when distinct paths differ only by case (would merge on Windows/macOS)."""
    for group in (folder_paths, file_paths):
        by_fold: dict[str, set[str]] = {}
        for path in group:
            by_fold.setdefault(path.casefold(), set()).add(path)
        for folded in sorted(by_fold):
            paths = sorted(by_fold[folded])
            if len(paths) > 1:
                plan.case_collision_warnings.append(
                    {"paths": paths, "reason": "case_only_collision", "folded": folded}
                )


def _ensure_folders(
    library: Path, engine: Engine, folder_paths: list[str]
) -> tuple[dict[str, str], int]:
    """Create missing Folders in registry (truth) then DB; return path->id map."""
    wanted: set[str] = set()
    for path in folder_paths:
        parts = Path(path).parts
        for i in range(1, len(parts) + 1):
            wanted.add("/".join(parts[:i]))
    holder: dict[str, object] = {"created": 0, "by_path": {}}

    def _create(reg: dict) -> None:
        """Append missing Folder entries to the registry (under its lock)."""
        by_path = {f["path"]: f["id"] for f in reg["folders"]}
        created = 0
        for path in sorted(wanted, key=lambda p: (p.count("/"), p)):
            if path in by_path:
                continue
            parent_path = "/".join(Path(path).parts[:-1])
            folder_id = new_ulid()
            reg["folders"].append(
                {
                    "id": folder_id,
                    "name": Path(path).name,
                    "parent_id": by_path.get(parent_path),
                    "path": path,
                }
            )
            by_path[path] = folder_id
            created += 1
        holder["created"] = created
        holder["by_path"] = by_path

    mutate_registry(library, _create)
    created = int(holder["created"])  # type: ignore[arg-type]
    by_path: dict[str, str] = dict(holder["by_path"])  # type: ignore[arg-type]
    registry = load_registry(library)
    with engine.begin() as conn:
        existing = {
            row.path: row.id
            for row in conn.execute(select(folders.c.id, folders.c.path)).mappings()
        }
        for entry in registry["folders"]:
            if entry["path"] in existing:
                by_path[entry["path"]] = existing[entry["path"]]
                continue
            if entry["path"] not in wanted and created == 0:
                continue
            if entry["path"] not in wanted:
                continue
            conn.execute(
                insert(folders).values(
                    id=entry["id"],
                    parent_id=by_path.get("/".join(Path(entry["path"]).parts[:-1])),
                    name=entry["name"],
                    path=entry["path"],
                )
            )
    return by_path, created


def _provenance_entry(
    source: str | PlanEntry, batch_id: str, entry: PlanEntry | None = None
) -> dict:
    """One SourceProvenance record for a submission.

    Accepts a bare source path (#4 shape) or a PlanEntry, whose ingress
    overrides (web_upload / url_import / zip_import) stamp `source` and
    origin fields. Provenance is always appended, never rewritten.
    """
    if entry is None and isinstance(source, PlanEntry):
        entry = source
    if entry is not None:
        return {
            "source": entry.source_kind or "path",
            "origin_path": entry.origin_path_override or entry.source_path,
            "origin_url": entry.origin_url,
            "author": None,
            "site": None,
            "submitted_at": _now_iso(),
            "batch_id": batch_id,
        }
    return {
        "source": "path",
        "origin_path": str(source),
        "origin_url": None,
        "author": None,
        "site": None,
        "submitted_at": _now_iso(),
        "batch_id": batch_id,
    }


def _append_duplicate(
    library: Path,
    engine: Engine,
    row: dict,
    entry: PlanEntry,
    batch_id: str,
    folder_map: dict[str, str],
    *,
    tag_terms: list[str] | None = None,
    notes: str | None = None,
    source_url: str | None = None,
) -> None:
    """Duplicate re-add: delegate to the taxonomy merge service.

    Unions the leaf Folder (ancestors derive from the tree) plus any
    drop-context tags, fills empty notes/source_url only, and appends
    one SourceProvenance entry. Meta (truth) rewrites before the DB.
    """
    leaf_id = folder_map.get(entry.folder_path) if entry.folder_path else None
    merge_duplicate(
        library,
        engine,
        str(row["id"]),
        provenance_entry=_provenance_entry(entry, batch_id),
        folder_ids=[leaf_id] if leaf_id else [],
        tag_terms=tag_terms or [],
        notes=notes,
        source_url=source_url if source_url is not None else entry.source_url,
        source="import",
        batch_id=batch_id,
    )


def find_item_by_sha256(engine: Engine, sha256: str) -> dict[str, Any] | None:
    """Item projection row by exact SHA-256 (trashed included), or None.

    The one sha-hit lookup for ingest duplicate paths and the HTTP
    duplicate-check (#23); no deleted_at filter — trashed Items exist.
    """
    with engine.connect() as conn:
        row = conn.execute(select(items).where(items.c.sha256 == sha256)).mappings().first()
    return dict(row) if row is not None else None


def _insert_link(conn: object, item_id: str, folder_id: str) -> None:
    """Insert item_folders row if absent (pg_insert on_conflict_do_nothing)."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    conn.execute(  # type: ignore[attr-defined]
        pg_insert(item_folders)
        .values(item_id=item_id, folder_id=folder_id)
        .on_conflict_do_nothing()
    )


def execute_import(
    source: Path,
    library: Path,
    engine: Engine,
    batch_id: str | None = None,
    *,
    source_kind: str | None = None,
    origin_url: str | None = None,
    source_url: str | None = None,
    folder_path: str | None = None,
    provenance_by_path: dict[str, dict] | None = None,
    tags: list[str] | None = None,
    notes: str | None = None,
    disk_usage: tuple[int, int, int] | None = None,
) -> ImportResult:
    """Execute a lossless import of a file or folder tree into the library.

    tags/notes/source_url are drop context: new Items receive them, and
    duplicate re-adds union/fill through the taxonomy merge service.
    Ingress overrides (#10) stamp provenance without changing the pipeline:
    uniform `source_kind`/`origin_url`/`source_url`/`folder_path` apply to
    every entry; `provenance_by_path[relpath]` (keys source_kind, origin_url,
    origin_path_override, source_url) wins per entry (zip members).
    `disk_usage` is the #33 injection seam for the disk guards: a fit-only
    guard runs at execute entry (after `build_plan`, before any Folder/tag
    creation or duplicate-append write) and again immediately before each
    publish rename; at critical usage DiskCriticalError aborts the batch
    with nothing written, covering CLI/watcher paths that bypass HTTP.
    """
    from nagame.imports import DiskCriticalError

    library = Path(library)
    ensure_library_dirs(library)
    if not (library / "library.json").is_file():
        mutate_registry(library, lambda reg: reg.update(empty_registry()))
    batch = batch_id or new_ulid()
    result = ImportResult(batch_id=batch)

    plan = build_plan(Path(source), engine=engine, hash_files=True)
    result.errors.extend(plan.errors)
    # Unsupported files are still ingested (download-only); duplicates append provenance.
    submissions = [
        PlanEntry(a["path"], _source_of(plan, a["path"]), _folder_of(plan, a), 0)
        for a in plan.duplicates
    ]
    ordered = [*plan.ingest, *submissions]
    for entry in ordered:
        if source_kind is not None:
            entry.source_kind = source_kind
        if origin_url is not None:
            entry.origin_url = origin_url
        if source_url is not None:
            entry.source_url = source_url
        if folder_path is not None:
            entry.folder_path = folder_path
        override = (provenance_by_path or {}).get(entry.path) or {}
        for key in ("source_kind", "origin_url", "origin_path_override", "source_url"):
            if override.get(key) is not None:
                setattr(entry, key, override[key])
    folder_paths = set(plan.folders)
    for entry in ordered:
        if entry.folder_path:
            folder_paths.add(entry.folder_path)
    # Entry guard (#33 follow-up): plan is known, nothing has been written
    # for this batch yet — refuse at critical before Folder/tag creation
    # and before any duplicate-append (which has no publish step).
    _ensure_publish_fits(library, disk_usage)
    by_path, created = _ensure_folders(library, engine, sorted(folder_paths))
    result.folders_created = created
    drop_tag_entries = (
        resolve_or_create_tag_entries(library, engine, tags, source="import")
        if tags and ordered
        else []
    )
    for entry in ordered:
        try:
            outcome, item_id = _submit_one(
                library,
                engine,
                entry,
                batch,
                by_path,
                drop_tag_entries=drop_tag_entries,
                notes=notes,
                source_url=source_url,
                disk_usage=disk_usage,
            )
        except DiskCriticalError:
            raise  # critical disk will not recover mid-batch; abort, publish nothing more
        except Exception as exc:  # per-file isolation: one bad file never blocks the batch
            result.errors.append({"path": entry.path, "reason": str(exc)})
            continue
        result.items.append({"path": entry.path, "item_id": item_id, "outcome": outcome})
        if outcome == "new":
            result.new_items += 1
        else:
            result.duplicate_sources.append(entry.path)
    result.duplicate_sources.sort()
    return result


def _source_of(plan: ImportPlan, rel_path: str) -> str:
    """Absolute source path for a plan duplicate relpath."""
    for entry in [*plan.ingest]:
        if entry.path == rel_path:
            return entry.source_path
    if Path(plan.source).is_file():
        return plan.source  # single-file source: duplicate relpath is its basename
    return str(Path(plan.source) / rel_path)


def _folder_of(plan: ImportPlan, duplicate: dict) -> str | None:
    """Leaf folder for a duplicate relpath."""
    parent = Path(duplicate["path"]).parent
    return None if str(parent) == "." else parent.as_posix()


def _ensure_publish_fits(library: Path, disk_usage: tuple[int, int, int] | None) -> None:
    """Fit-only disk guard: execute-entry (pre-folder) and pre-publish (#33).

    Lazy import: nagame.imports imports execute_import from this module, so
    the guard must resolve at call time, not module load.
    """
    from nagame.imports import ensure_fits_in_free

    ensure_fits_in_free(Path(library), usage=disk_usage)


def _submit_one(
    library: Path,
    engine: Engine,
    entry: PlanEntry,
    batch_id: str,
    folder_map: dict[str, str],
    *,
    drop_tag_entries: list[dict] | None = None,
    notes: str | None = None,
    source_url: str | None = None,
    disk_usage: tuple[int, int, int] | None = None,
) -> tuple[str, str]:
    """Stage-copy+hash one file; new Item or duplicate provenance. Returns (outcome, item id)."""
    staging_dir = Path(tempfile.mkdtemp(dir=library / "staging", prefix="incoming-"))
    try:
        staged = staging_dir / "payload"
        sha, size = stream_copy_hash(Path(entry.source_path), staged)
        sniffed = sniff(read_header(staged), Path(entry.path).name)

        hit = find_item_by_sha256(engine, sha)
        if hit is not None:
            staged.unlink(missing_ok=True)  # loser copy discarded, provenance appended
            _append_duplicate(
                library,
                engine,
                hit,
                entry,
                batch_id,
                folder_map,
                tag_terms=[
                    str(e.get("term_at_write", e.get("name", ""))) for e in (drop_tag_entries or [])
                ],
                notes=notes,
                source_url=source_url,
            )
            return "duplicate", str(hit["id"])

        # SHA-256 miss: only now allocate the ULID.
        ulid = new_ulid()
        work = staging_dir / ulid
        work.mkdir()
        final = work / f"original.{sniffed.ext}"
        staged.rename(final)
        (work / "ai").mkdir()
        submitted_name = Path(entry.path).name
        suffix = submitted_name.rsplit(".", 1)[-1].lower() if "." in submitted_name else ""
        mismatch = suffix not in {"", sniffed.ext} and not (
            suffix == "jpeg" and sniffed.ext == "jpg"
        )
        previewable = sniffed.previewable
        meta = {
            "schema_version": META_VERSION,
            "id": ulid,
            "sha256": sha,
            "ext": sniffed.ext,
            "mime": sniffed.mime,
            "size_bytes": size,
            "title": Path(submitted_name).stem,
            "submitted_filename": submitted_name,
            "filename_mismatch": mismatch,
            "width": sniffed.width,
            "height": sniffed.height,
            "duration_ms": None,
            "favorite": False,
            "rating": None,
            "source_url": entry.source_url if entry.source_url is not None else source_url,
            "notes": notes,
            "provenance": [_provenance_entry(entry, batch_id)],
            "media": {"kind": sniffed.kind, "previewable": previewable},
            "folder_ids": [fid]
            if entry.folder_path and (fid := folder_map.get(entry.folder_path))
            else [],
            "tags": [dict(e) for e in (drop_tag_entries or [])],
            "preview_status": "pending" if previewable else "skipped",
            "thumbhash": None,
            "created_at": _now_iso(),
            "imported_at": _now_iso(),
            "taken_at": None,
            "deleted_at": None,
            "stack_id": None,
        }
        # meta.json first (inside staging, under the item lock), then atomic
        # publish into the shard (S5). Stage-copy/hash above ran lock-free.
        write_item_meta_first(work, meta, lambda: None, library=library)
        shard = library / "items" / sha[:2]
        shard.mkdir(parents=True, exist_ok=True)
        target = shard / ulid
        _ensure_publish_fits(library, disk_usage)
        os.rename(work, target)
        try:
            _insert_projection(engine, meta, entry, batch_id)
        except IntegrityError:
            # DB unique arbitrates a concurrent identical import: loser discards
            # its copy and appends SourceProvenance to the winner.
            shutil.rmtree(target, ignore_errors=True)
            winner = find_item_by_sha256(engine, sha)
            if winner is None:
                raise
            _append_duplicate(
                library,
                engine,
                winner,
                entry,
                batch_id,
                folder_map,
                tag_terms=[
                    str(e.get("term_at_write", e.get("name", ""))) for e in (drop_tag_entries or [])
                ],
                notes=notes,
                source_url=source_url,
            )
            return "duplicate", str(winner["id"])
        return "new", ulid
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)


def _insert_projection(engine: Engine, meta: dict, entry: PlanEntry, batch_id: str) -> None:
    """Insert the DB projection for a published Item (plus preview job/event)."""
    now = _now()
    with engine.begin() as conn:
        conn.execute(
            insert(items).values(
                id=meta["id"],
                sha256=meta["sha256"],
                ext=meta["ext"],
                mime=meta["mime"],
                size_bytes=meta["size_bytes"],
                title=meta["title"],
                submitted_filename=meta["submitted_filename"],
                filename_mismatch=meta["filename_mismatch"],
                width=meta["width"],
                height=meta["height"],
                duration_ms=meta["duration_ms"],
                favorite=meta["favorite"],
                rating=meta["rating"],
                source_url=meta["source_url"],
                notes=meta["notes"],
                provenance=meta["provenance"],
                media=meta["media"],
                preview_status=meta["preview_status"],
                thumbhash=meta["thumbhash"],
                folder_ids=meta["folder_ids"],
                created_at=now,
                imported_at=now,
                taken_at=_parse_dt(meta.get("taken_at")),
                deleted_at=_parse_dt(meta.get("deleted_at")),
                meta_seq=int(meta.get("meta_seq") or 0),
            )
        )
        for folder_id in meta["folder_ids"]:
            _insert_link(conn, meta["id"], folder_id)
        for tag_entry in meta.get("tags", []):
            tag_id = tag_entry.get("tag_id") if isinstance(tag_entry, dict) else None
            if tag_id:
                from sqlalchemy.dialects.postgresql import insert as pg_insert

                conn.execute(
                    pg_insert(item_tags)
                    .values(
                        item_id=meta["id"],
                        tag_id=str(tag_id),
                        source=str(tag_entry.get("source", "import")),
                        actor=tag_entry.get("actor"),
                        term_at_write=str(
                            tag_entry.get("term_at_write", tag_entry.get("name", ""))
                        ),
                    )
                    .on_conflict_do_nothing()
                )
        if meta["preview_status"] == "pending":
            conn.execute(
                insert(jobs).values(
                    id=new_ulid(),
                    kind="preview",
                    lane="light",
                    item_id=meta["id"],
                    payload={"item_id": meta["id"]},
                    state="queued",
                )
            )
        conn.execute(
            insert(events).values(
                id=new_ulid(),
                actor=None,
                action="item.imported",
                item_id=meta["id"],
                batch_id=batch_id,
                payload={
                    "source": entry.source_kind or "path",
                    "origin_path": entry.origin_path_override or entry.source_path,
                    "origin_url": entry.origin_url,
                },
            )
        )


def _tag_entries_for_item(engine: Engine, item_id: str) -> list[dict]:
    """Canonical tag entries for one Item from the projection (meta mirror)."""
    with engine.connect() as conn:
        rows = (
            conn.execute(
                select(
                    tags.c.id.label("tag_id"),
                    tags.c.name.label("tag_name"),
                    item_tags.c.term_at_write,
                    item_tags.c.source,
                    item_tags.c.actor,
                )
                .join(item_tags, item_tags.c.tag_id == tags.c.id)
                .where(item_tags.c.item_id == item_id)
                .order_by(tags.c.name)
            )
            .mappings()
            .all()
        )
    return [
        {
            "tag_id": str(r["tag_id"]),
            "name": str(r["tag_name"]),
            "term_at_write": str(r["term_at_write"]),
            "source": str(r["source"]),
            "actor": r["actor"],
        }
        for r in rows
    ]


def _meta_tag_names(meta: dict) -> list[str]:
    """Sorted canonical tag names from a meta.json tags list (names only)."""
    names = [str(e["name"]) if isinstance(e, dict) else str(e) for e in meta.get("tags", [])]
    return sorted(names)


def _meta_from_row(row: dict, tag_entries: list[dict] | None = None) -> dict:
    """Rebuild a meta dict from a DB projection row (verify/rewrite repair)."""
    return {
        "schema_version": META_VERSION,
        "id": row["id"],
        "sha256": row["sha256"],
        "ext": row["ext"],
        "mime": row["mime"],
        "size_bytes": row["size_bytes"],
        "title": row["title"],
        "submitted_filename": row["submitted_filename"],
        "filename_mismatch": row["filename_mismatch"],
        "width": row["width"],
        "height": row["height"],
        "duration_ms": row["duration_ms"],
        "favorite": row["favorite"],
        "rating": row["rating"],
        "source_url": row["source_url"],
        "notes": row["notes"],
        "provenance": row["provenance"] or [],
        "media": row["media"] or {},
        "folder_ids": row["folder_ids"] or [],
        "tags": tag_entries or [],
        "preview_status": row["preview_status"],
        "thumbhash": row["thumbhash"],
        "created_at": row["created_at"].isoformat()
        if hasattr(row["created_at"], "isoformat")
        else row["created_at"],
        "imported_at": row["imported_at"].isoformat()
        if hasattr(row["imported_at"], "isoformat")
        else row["imported_at"],
        "taken_at": row["taken_at"].isoformat()
        if row.get("taken_at") and hasattr(row["taken_at"], "isoformat")
        else row.get("taken_at"),
        "deleted_at": row["deleted_at"].isoformat()
        if row.get("deleted_at") and hasattr(row["deleted_at"], "isoformat")
        else row.get("deleted_at"),
        "stack_id": row.get("stack_id"),
        "meta_seq": int(row.get("meta_seq") or 0),
    }


REQUIRED_META_KEYS = frozenset(
    {
        "id",
        "sha256",
        "ext",
        "mime",
        "size_bytes",
        "title",
        "submitted_filename",
        "provenance",
        "media",
        "folder_ids",
        "tags",
        "preview_status",
        "created_at",
        "imported_at",
    }
)


def _meta_seq_value(meta: dict) -> int:
    """meta_seq of a meta dict; missing/invalid reads 0 (legacy tolerated)."""
    try:
        return int(meta.get("meta_seq") or 0)
    except (TypeError, ValueError):
        return 0


def _meta_diverges(meta: dict, row: dict, db_tag_names: list[str]) -> bool:
    """Full-field meta-vs-projection comparison (seq handled by the caller).

    Compares every projected field including preview_status, thumbhash,
    media, dimensions and deleted_at/taken_at instants. `stack_id` is
    deliberately excluded: purge clears it DB-only on siblings.
    """
    return (
        meta.get("provenance") != (row.get("provenance") or [])
        or meta.get("folder_ids") != (row.get("folder_ids") or [])
        or meta.get("title") != row.get("title")
        or meta.get("notes") != row.get("notes")
        or meta.get("source_url") != row.get("source_url")
        or bool(meta.get("favorite", False)) != bool(row.get("favorite", False))
        or meta.get("rating") != row.get("rating")
        or meta.get("ext") != row.get("ext")
        or meta.get("mime") != row.get("mime")
        or meta.get("size_bytes") != row.get("size_bytes")
        or meta.get("submitted_filename") != row.get("submitted_filename")
        or bool(meta.get("filename_mismatch", False)) != bool(row.get("filename_mismatch", False))
        or meta.get("width") != row.get("width")
        or meta.get("height") != row.get("height")
        or meta.get("duration_ms") != row.get("duration_ms")
        or meta.get("preview_status") != row.get("preview_status")
        or meta.get("thumbhash") != row.get("thumbhash")
        or meta.get("media") != (row.get("media") or {})
        or _parse_dt(meta.get("taken_at")) != row.get("taken_at")
        or _parse_dt(meta.get("deleted_at")) != row.get("deleted_at")
        or meta.get("sha256") != row.get("sha256")
        or _meta_tag_names(meta) != db_tag_names
    )


def rewrite_meta(library: Path, engine: Engine) -> list[str]:
    """Rewrite corrupt/sha-mismatch meta.json files FROM the DB. Returns fixed ULIDs.

    Seq-ahead divergence is never rewritten here: meta is truth, and
    `verify --repair` re-projects it into the DB instead. Rewritten
    meta lands at the exact DB seq (no bump), taken_at included.
    """
    fixed: list[str] = []
    report = _scan(library, engine)
    for ulid in [*report.corrupt_meta, *report.hash_mismatch]:
        with engine.connect() as conn:
            row = conn.execute(select(items).where(items.c.id == ulid)).mappings().first()
        if row is None:
            continue
        item_dir = item_dir_for(library, str(row["sha256"]), ulid)
        if item_dir.is_dir():
            # DB->meta repair: truth write only, exact DB seq, no projection (S5).
            write_item_meta_first(
                item_dir,
                _meta_from_row(dict(row), _tag_entries_for_item(engine, ulid)),
                lambda: None,
                library=Path(library),
                bump_seq=False,
            )
            fixed.append(ulid)
    return fixed


def _reproject_meta(engine: Engine, meta: dict) -> None:
    """Project one meta.json (truth) into the DB: scalars+seq, folders, tags.

    Mirrors rebuild's per-Item projection; unknown Folder/Tag ids are
    skipped (concurrently deleted references never resurrect rows).
    """
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    now = _now()
    item_id = str(meta["id"])
    with engine.begin() as conn:
        conn.execute(
            items.update()
            .where(items.c.id == item_id)
            .values(
                sha256=meta["sha256"],
                ext=meta["ext"],
                mime=meta["mime"],
                size_bytes=meta["size_bytes"],
                title=meta["title"],
                submitted_filename=meta["submitted_filename"],
                filename_mismatch=meta.get("filename_mismatch", False),
                width=meta.get("width"),
                height=meta.get("height"),
                duration_ms=meta.get("duration_ms"),
                favorite=meta.get("favorite", False),
                rating=meta.get("rating"),
                source_url=meta.get("source_url"),
                notes=meta.get("notes"),
                provenance=meta.get("provenance", []),
                media=meta.get("media", {}),
                preview_status=meta.get("preview_status", "pending"),
                thumbhash=meta.get("thumbhash"),
                folder_ids=meta.get("folder_ids", []),
                created_at=_parse_dt(meta.get("created_at")) or now,
                imported_at=_parse_dt(meta.get("imported_at")) or now,
                taken_at=_parse_dt(meta.get("taken_at")),
                deleted_at=_parse_dt(meta.get("deleted_at")),
                stack_id=meta.get("stack_id"),
                meta_seq=_meta_seq_value(meta),
            )
        )
        conn.execute(delete(item_folders).where(item_folders.c.item_id == item_id))
        known_folders = {str(v) for v in conn.execute(select(folders.c.id)).scalars()}
        for folder_id in meta.get("folder_ids", []):
            if str(folder_id) in known_folders:
                _insert_link(conn, item_id, str(folder_id))
        conn.execute(delete(item_tags).where(item_tags.c.item_id == item_id))
        tags_by_id = {
            str(r.id): str(r.name) for r in conn.execute(select(tags.c.id, tags.c.name)).all()
        }
        tags_by_name = {name: tid for tid, name in tags_by_id.items()}
        for entry in meta.get("tags", []):
            if not isinstance(entry, dict):
                continue
            tag_id = str(entry.get("tag_id") or "") or tags_by_name.get(str(entry.get("name", "")))
            if tag_id and tag_id in tags_by_id:
                conn.execute(
                    pg_insert(item_tags)
                    .values(
                        item_id=item_id,
                        tag_id=tag_id,
                        source=str(entry.get("source", "user")),
                        actor=entry.get("actor"),
                        term_at_write=str(entry.get("term_at_write", entry.get("name", ""))),
                    )
                    .on_conflict_do_nothing()
                )


def _scan(library: Path, engine: Engine | None) -> VerifyReport:
    """Compare library files against the projection without repairing."""
    report = VerifyReport(missing_registry=not (library / "library.json").is_file())
    staging = library / "staging"
    if staging.is_dir():
        report.staging_orphans = sorted(p.name for p in staging.iterdir())
    db_rows: dict[str, dict] = {}
    db_tag_names: dict[str, list[str]] = {}
    if engine is not None:
        with engine.connect() as conn:
            db_rows = {str(r["id"]): dict(r) for r in conn.execute(select(items)).mappings()}
            for r in conn.execute(
                select(item_tags.c.item_id, tags.c.name)
                .join(tags, tags.c.id == item_tags.c.tag_id)
                .order_by(tags.c.name)
            ).mappings():
                db_tag_names.setdefault(str(r["item_id"]), []).append(str(r["name"]))

    def _mark_orphan(ulid: str) -> None:
        """Record an unadoptable dir with no DB row: reaped on repair (#28)."""
        if engine is not None and ulid not in db_rows:
            report.orphan_dirs.append(ulid)

    seen_ids: set[str] = set()
    for item_dir in list_item_dirs(library):
        ulid = item_dir.name
        seen_ids.add(ulid)
        meta_path = item_dir / "meta.json"
        try:
            meta: dict = json.loads(meta_path.read_text())
        except (OSError, ValueError):
            report.corrupt_meta.append(ulid)
            _mark_orphan(ulid)
            continue
        if (
            not isinstance(meta, dict)
            or str(meta.get("id")) != ulid
            or not set(meta) >= REQUIRED_META_KEYS
        ):
            report.corrupt_meta.append(ulid)
            _mark_orphan(ulid)
            continue
        originals = [p for p in item_dir.iterdir() if p.name.startswith("original.")]
        if not originals:
            report.missing_original.append(ulid)
            _mark_orphan(ulid)
            continue
        sha, _ = hash_file(originals[0])
        if sha != meta.get("sha256"):
            report.hash_mismatch.append(ulid)
            _mark_orphan(ulid)
            continue
        row = db_rows.get(ulid)
        if row is None:
            if engine is not None:
                report.unprojected.append(ulid)
            continue
        if not _meta_diverges(meta, row, db_tag_names.get(ulid, [])):
            if _meta_seq_value(meta) > int(row.get("meta_seq") or 0):
                report.meta_ahead.append(ulid)  # content equal: align DB seq on repair
            continue
        meta_seq = _meta_seq_value(meta)
        db_seq = int(row.get("meta_seq") or 0)
        if meta_seq > db_seq:
            report.meta_ahead.append(ulid)  # crash window: re-project meta->DB
        elif meta_seq == 0 and db_seq == 0:
            report.legacy_meta_wins.append(ulid)  # legacy bootstrap: meta wins
        else:
            # DB-ahead or equal-seq divergence: conflict, never auto-repaired.
            report.conflicts.append(ulid)
    report.missing_dirs = sorted(set(db_rows) - seen_ids)
    return report


def _reap_orphan_dirs(library: Path, engine: Engine, ulids: list[str]) -> list[str]:
    """Remove unadoptable orphan Item dirs with no DB row; return removed ULIDs.

    Candidates come from `_scan`'s `orphan_dirs` (corrupt meta / missing
    original / sha mismatch AND no DB row — a partial-rmtree leftover,
    #28). Valid unprojected dirs are adopted by the caller, never
    candidates. The no-row check is repeated under the per-Item lock
    so a row projected since the scan is never reaped.
    """
    removed: list[str] = []
    dirs = {d.name: d for d in list_item_dirs(library)}
    for ulid in ulids:
        item_dir = dirs.get(ulid)
        if item_dir is None:
            continue
        with item_lock(library, ulid):
            with engine.connect() as conn:
                has_row = (
                    conn.execute(select(items.c.id).where(items.c.id == ulid)).first() is not None
                )
            if has_row:
                continue
            with contextlib.suppress(OSError):
                shutil.rmtree(item_dir)
            if not item_dir.exists():
                removed.append(ulid)
    return removed


def verify_library(
    library: Path, engine: Engine | None = None, repair: bool = False
) -> VerifyReport:
    """Verify files vs projection; with repair, adopt/rewrite/reap/clean and re-scan."""
    library = Path(library)
    report = _scan(library, engine)
    if not repair or engine is None:
        return report

    # Adopt valid-but-unprojected Items (crash between publish and DB insert).
    for ulid in report.unprojected:
        item_dir = next((d for d in list_item_dirs(library) if d.name == ulid), None)
        if item_dir is None:
            continue
        meta: dict = json.loads((item_dir / "meta.json").read_text())
        entry = PlanEntry(
            path=str(meta.get("submitted_filename", "")),
            source_path=str(item_dir),
            folder_path=None,
            size_bytes=int(meta.get("size_bytes", 0)),
        )
        with contextlib.suppress(IntegrityError):
            _insert_projection(engine, meta, entry, batch_id=None)  # type: ignore[arg-type]
    # Meta-ahead (incl. legacy both-0): re-project meta->DB under the item
    # lock; meta.json itself is never rewritten on this path. Conflicts
    # (DB-ahead / equal-seq divergent) stay untouched and keep exit != 0.
    for ulid in [*report.meta_ahead, *report.legacy_meta_wins]:
        item_dir = next((d for d in list_item_dirs(library) if d.name == ulid), None)
        if item_dir is None:
            continue
        with item_lock(library, ulid):
            try:
                fresh: dict = json.loads((item_dir / "meta.json").read_text())
            except (OSError, ValueError):
                continue
            if isinstance(fresh, dict) and str(fresh.get("id")) == ulid:
                _reproject_meta(engine, fresh)
    rewrite_meta(library, engine)
    # Reap unadoptable orphans (no DB row, invalid meta/sha) after the
    # DB-backed rewrite above (#28): partial-rmtree leftovers, listed.
    removed_orphans = _reap_orphan_dirs(library, engine, report.orphan_dirs)
    if report.missing_registry:
        registry = _registry_from_db(engine)

        def _restore(reg: dict, _new: dict = registry) -> None:
            """Replace the registry contents with the DB-derived snapshot."""
            reg.clear()
            reg.update(_new)

        mutate_registry(library, _restore)
    staging = library / "staging"
    if staging.is_dir():
        for child in staging.iterdir():
            shutil.rmtree(child, ignore_errors=True) if child.is_dir() else child.unlink(
                missing_ok=True
            )
    final = _scan(library, engine)
    final.removed_orphans = removed_orphans
    return final


def _registry_from_db(engine: Engine) -> dict:
    """Regenerate library.json from DB taxonomy (registry-loss repair).

    Row fetching lives here; serialization is the canonical
    `store.serialize_registry` (S4).
    """
    with engine.connect() as conn:
        folder_rows = [
            dict(r)
            for r in conn.execute(
                select(folders.c.id, folders.c.parent_id, folders.c.name, folders.c.path).order_by(
                    folders.c.path
                )
            ).mappings()
        ]
        tag_rows = [dict(r) for r in conn.execute(select(tags).order_by(tags.c.name)).mappings()]
        tag_aliases_by_id: dict[str, list[str]] = {}
        for r in conn.execute(select(tag_aliases.c.alias, tag_aliases.c.canonical_tag_id)):
            tag_aliases_by_id.setdefault(str(r.canonical_tag_id), []).append(str(r.alias))
        for tag in tag_rows:
            tag["aliases"] = tag_aliases_by_id.get(str(tag["id"]), [])
        group_rows = [
            dict(r) for r in conn.execute(select(tag_groups).order_by(tag_groups.c.name)).mappings()
        ]
        group_members: dict[str, list[str]] = {}
        for r in conn.execute(
            select(tag_group_members.c.group_id, tags.c.name)
            .join(tags, tags.c.id == tag_group_members.c.tag_id)
            .order_by(tags.c.name)
        ).mappings():
            group_members.setdefault(str(r["group_id"]), []).append(str(r["name"]))
        for group in group_rows:
            group["tags"] = group_members.get(str(group["id"]), [])
        smart_rows = [
            dict(r)
            for r in conn.execute(
                select(smart_folders).order_by(smart_folders.c.created_at, smart_folders.c.id)
            ).mappings()
        ]
        board_rows = [
            dict(r)
            for r in conn.execute(
                select(boards).order_by(boards.c.created_at, boards.c.id)
            ).mappings()
        ]
        spots_by_board: dict[str, list[dict]] = {}
        for r in conn.execute(
            select(spots).order_by(spots.c.board_id, spots.c.z, spots.c.created_at, spots.c.id)
        ).mappings():
            spots_by_board.setdefault(str(r["board_id"]), []).append(dict(r))
        for board in board_rows:
            board["spots"] = spots_by_board.get(str(board["id"]), [])
    return serialize_registry(
        folders=folder_rows,
        tags=tag_rows,
        tag_groups=group_rows,
        smart_folders=smart_rows,
        boards=board_rows,
    )


def _load_embeddings_sidecar(path: Path) -> tuple[dict[str, Any], list[float]]:
    """Validate one ADR 0006 embeddings sidecar; return (model, vector).

    Raises ValueError with a human reason on corruption or any
    filename/content/dim mismatch, so rebuild can record a per-Item
    error and continue. Filename grammar: `embeddings.<model_name>.`
    `<revision>.json` where model_name is the single dot-free token
    after `embeddings.` and revision is the (possibly dotted) rest.
    `created_at` is optional (absent tolerated for legacy sidecars) but
    must be ISO-8601 parseable when present; `model.sha256` may be null
    but must be 64 hex chars when present.
    """
    parts = path.stem.split(".")
    if len(parts) < 3 or parts[0] != "embeddings" or not parts[1] or not ".".join(parts[2:]):
        raise ValueError("malformed filename (expected embeddings.<model_name>.<revision>.json)")
    file_model, file_revision = parts[1], ".".join(parts[2:])
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"corrupt sidecar: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("model"), dict):
        raise ValueError("missing model block")
    model = data["model"]
    name, revision = model.get("name"), model.get("revision")
    if not isinstance(name, str) or not isinstance(revision, str) or not name or not revision:
        raise ValueError("model name/revision missing or not a string")
    if name != file_model or revision != file_revision:
        raise ValueError(
            f"filename model {file_model}/{file_revision} != content model {name}/{revision}"
        )
    if len(name) > 256 or len(revision) > 256:
        raise ValueError("model name/revision exceeds column length")
    dim = model.get("dim")
    if type(dim) is not int or dim != 512:
        raise ValueError(f"dim mismatch: expected 512, got {dim!r}")
    sha256 = model.get("sha256")
    if sha256 is not None and (
        not isinstance(sha256, str) or re.fullmatch(r"[0-9a-fA-F]{64}", sha256) is None
    ):
        raise ValueError("model sha256 must be 64 hex chars when present")
    # created_at: absent is tolerated (legacy sidecars); present must parse.
    for source in (data, model):
        created = source.get("created_at")
        if created is not None:
            if not isinstance(created, str):
                raise ValueError("created_at is not an ISO-8601 string")
            try:
                datetime.fromisoformat(created)
            except ValueError:
                raise ValueError(f"created_at is not ISO-8601 parseable: {created!r}") from None
    embedding = data.get("embedding")
    if not isinstance(embedding, list) or len(embedding) != dim:
        got = len(embedding) if isinstance(embedding, list) else type(embedding).__name__
        raise ValueError(f"embedding length {got} != dim {dim}")
    vector: list[float] = []
    for index, value in enumerate(embedding):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"embedding[{index}] is not a number")
        try:
            number = float(value)
        except OverflowError as exc:
            raise ValueError(f"embedding[{index}] is not finite") from exc
        if not math.isfinite(number):
            raise ValueError(f"embedding[{index}] is not finite")
        if abs(number) > 65504:
            raise ValueError(f"embedding[{index}] outside halfvec range")
        vector.append(number)
    return {"name": name, "revision": revision, "sha256": sha256, "dim": dim}, vector


def rebuild_index(library: Path, engine: Engine) -> RebuildResult:
    """Reconstruct the projection from library files alone.

    Embeddings sidecars (ADR 0006) are restored: models upserted by
    (name, revision), embeddings rows inserted, and item_ai_state
    (kind=embed, done) upserted. Invalid sidecars become per-Item
    errors and never abort the rebuild. item_ai_state for other
    kinds is explicitly a non-goal: only embed is restored from
    sidecars; other kinds rebuild as pending/absent by existing paths.
    """
    library = Path(library)
    result = RebuildResult()
    registry = load_registry(library)
    metas: list[dict] = []
    for item_dir in list_item_dirs(library):
        try:
            meta: dict = json.loads((item_dir / "meta.json").read_text())
        except (OSError, ValueError) as exc:
            result.errors.append(f"{item_dir.name}: unreadable meta: {exc}")
            continue
        originals = [p for p in item_dir.iterdir() if p.name.startswith("original.")]
        if not originals:
            result.errors.append(f"{item_dir.name}: missing original")
            continue
        sha, _ = hash_file(originals[0])
        if sha != meta.get("sha256"):
            result.errors.append(f"{item_dir.name}: hash mismatch")
            continue
        metas.append(meta)

    with engine.begin() as conn:
        for table in (
            item_tags,
            tag_group_members,
            item_folders,
            item_ai_state,
            embeddings,
            item_text,
            item_color_histograms,
        ):
            conn.execute(delete(table))
        conn.execute(delete(jobs).where(jobs.c.kind == "preview"))
        conn.execute(delete(spots))
        conn.execute(delete(boards))
        conn.execute(delete(smart_folders))
        conn.execute(delete(items))
        conn.execute(delete(folders))
        conn.execute(delete(tag_aliases))
        conn.execute(delete(tags))
        conn.execute(delete(tag_groups))

        folder_ids: set[str] = set()
        for f in sorted(registry.get("folders", []), key=lambda x: x.get("path", "")):
            conn.execute(
                insert(folders).values(
                    id=f["id"], parent_id=f.get("parent_id"), name=f["name"], path=f["path"]
                )
            )
            folder_ids.add(str(f["id"]))
        result.folders = len(folder_ids)

        tag_by_name: dict[str, str] = {}
        alias_to_canonical: dict[str, str] = {}
        for tag in registry.get("tags", []):
            conn.execute(insert(tags).values(id=tag["id"], name=tag["name"]))
            tag_by_name[tag["name"]] = str(tag["id"])
            for alias in tag.get("aliases", []):
                conn.execute(insert(tag_aliases).values(alias=alias, canonical_tag_id=tag["id"]))
                alias_to_canonical[str(alias)] = str(tag["name"])
        for smart in registry.get("smart_folders", []):
            if not isinstance(smart, dict) or not all(k in smart for k in ("id", "name", "query")):
                result.errors.append(f"smart_folder malformed: {smart!r}")
                continue
            conn.execute(
                insert(smart_folders).values(
                    id=smart["id"],
                    name=smart["name"],
                    query=smart["query"],
                    cached_count=smart.get("cached_count"),
                    count_refreshed_at=_parse_dt(smart.get("count_refreshed_at")),
                    created_at=_parse_dt(smart.get("created_at")) or _now(),
                    updated_at=_parse_dt(smart.get("updated_at")) or _now(),
                )
            )

        for group in registry.get("tag_groups", []):
            conn.execute(insert(tag_groups).values(id=group["id"], name=group["name"]))
            for tag_name in group.get("tags", []):
                if tag_name in tag_by_name:
                    conn.execute(
                        insert(tag_group_members).values(
                            group_id=group["id"], tag_id=tag_by_name[tag_name]
                        )
                    )

        item_ids: set[str] = set()
        for meta in metas:
            item_ids.add(str(meta["id"]))
            conn.execute(
                insert(items).values(
                    id=meta["id"],
                    sha256=meta["sha256"],
                    ext=meta["ext"],
                    mime=meta["mime"],
                    size_bytes=meta["size_bytes"],
                    title=meta["title"],
                    submitted_filename=meta["submitted_filename"],
                    filename_mismatch=meta.get("filename_mismatch", False),
                    width=meta.get("width"),
                    height=meta.get("height"),
                    duration_ms=meta.get("duration_ms"),
                    favorite=meta.get("favorite", False),
                    rating=meta.get("rating"),
                    source_url=meta.get("source_url"),
                    notes=meta.get("notes"),
                    provenance=meta.get("provenance", []),
                    media=meta.get("media", {}),
                    preview_status=meta.get("preview_status", "pending"),
                    thumbhash=meta.get("thumbhash"),
                    folder_ids=meta.get("folder_ids", []),
                    created_at=_parse_dt(meta.get("created_at")) or _now(),
                    imported_at=_parse_dt(meta.get("imported_at")) or _now(),
                    taken_at=_parse_dt(meta.get("taken_at")),
                    deleted_at=_parse_dt(meta.get("deleted_at")),
                    stack_id=meta.get("stack_id"),
                    meta_seq=_meta_seq_value(meta),
                )
            )
            for folder_id in meta.get("folder_ids", []):
                if str(folder_id) in folder_ids:
                    _insert_link(conn, meta["id"], str(folder_id))
                else:
                    result.errors.append(f"{meta['id']}: unknown folder {folder_id}")
            seen_tags: set[str] = set()
            for tag_entry in meta.get("tags", []):
                raw_term = (
                    str(tag_entry.get("term_at_write", tag_entry.get("name", "")))
                    if isinstance(tag_entry, dict)
                    else str(tag_entry)
                )
                name = tag_entry["name"] if isinstance(tag_entry, dict) else str(tag_entry)
                canonical = _resolve_registry_tag_name(name, alias_to_canonical)
                if canonical in tag_by_name and canonical not in seen_tags:
                    seen_tags.add(canonical)
                    from sqlalchemy.dialects.postgresql import insert as pg_insert

                    conn.execute(
                        pg_insert(item_tags)
                        .values(
                            item_id=meta["id"],
                            tag_id=tag_by_name[canonical],
                            source=str(tag_entry.get("source", "import"))
                            if isinstance(tag_entry, dict)
                            else "import",
                            actor=tag_entry.get("actor") if isinstance(tag_entry, dict) else None,
                            term_at_write=raw_term or canonical,
                        )
                        .on_conflict_do_nothing()
                    )
            # Repopulate AI-sidecar projections (P2/P10): histogram + PDF text + embeddings.
            ai_dir = item_dir_for(library, str(meta["sha256"]), str(meta["id"])) / "ai"
            histogram_path = ai_dir / "color_histogram.json"
            if histogram_path.is_file():
                try:
                    histogram_data = json.loads(histogram_path.read_text(encoding="utf-8"))
                    conn.execute(
                        insert(item_color_histograms).values(
                            item_id=meta["id"],
                            bins=histogram_data.get("bins", []),
                            palette=histogram_data.get("palette", []),
                        )
                    )
                except (OSError, ValueError):
                    result.errors.append(f"{meta['id']}: unreadable color histogram sidecar")
            pdf_text_path = ai_dir / "pdf_text.txt"
            if pdf_text_path.is_file():
                try:
                    conn.execute(
                        insert(item_text).values(
                            id=new_ulid(),
                            item_id=meta["id"],
                            kind="pdf",
                            body=pdf_text_path.read_text(encoding="utf-8"),
                        )
                    )
                except OSError:
                    result.errors.append(f"{meta['id']}: unreadable pdf text sidecar")
            # Embeddings sidecars (ADR 0006): restore models + embeddings +
            # item_ai_state(kind=embed) only; other AI kinds are a non-goal
            # here (see rebuild_index docstring). Sidecar is truth, never
            # recomputed; the rows below are its disposable projection.
            if ai_dir.is_dir():
                from sqlalchemy.dialects.postgresql import insert as pg_insert

                for sidecar_path in sorted(ai_dir.iterdir()):
                    if not (
                        sidecar_path.is_file()
                        and sidecar_path.name.startswith("embeddings.")
                        and sidecar_path.name.endswith(".json")
                    ):
                        continue
                    try:
                        model_info, vector = _load_embeddings_sidecar(sidecar_path)
                        with conn.begin_nested():
                            model_id = conn.execute(
                                pg_insert(models)
                                .values(
                                    id=new_ulid(),
                                    name=model_info["name"],
                                    revision=model_info["revision"],
                                    sha256=model_info["sha256"],
                                    dim=model_info["dim"],
                                )
                                .on_conflict_do_update(
                                    index_elements=["name", "revision"],
                                    set_={
                                        "sha256": model_info["sha256"],
                                        "dim": model_info["dim"],
                                    },
                                )
                                .returning(models.c.id)
                            ).scalar_one()
                            conn.execute(
                                pg_insert(embeddings)
                                .values(
                                    item_id=meta["id"],
                                    model_id=model_id,
                                    embedding=vector,
                                )
                                .on_conflict_do_update(
                                    index_elements=["item_id", "model_id"],
                                    set_={"embedding": vector},
                                )
                            )
                            conn.execute(
                                pg_insert(item_ai_state)
                                .values(
                                    item_id=meta["id"],
                                    kind="embed",
                                    status="done",
                                    model_rev=model_info["revision"],
                                )
                                .on_conflict_do_update(
                                    index_elements=["item_id", "kind"],
                                    set_={
                                        "status": "done",
                                        "model_rev": model_info["revision"],
                                    },
                                )
                            )
                    except (OSError, ValueError) as exc:
                        result.errors.append(
                            f"{meta['id']}: invalid embeddings sidecar {sidecar_path.name}: {exc}"
                        )
                    except SQLAlchemyError as exc:
                        result.errors.append(
                            f"{meta['id']}: invalid embeddings sidecar "
                            f"{sidecar_path.name}: could not restore: {exc}"
                        )
            if meta.get("preview_status") == "pending":
                conn.execute(
                    insert(jobs).values(
                        id=new_ulid(),
                        kind="preview",
                        lane="light",
                        item_id=meta["id"],
                        payload={"item_id": meta["id"]},
                        state="queued",
                    )
                )
        for board in registry.get("boards", []):
            if not isinstance(board, dict) or not all(k in board for k in ("id", "name")):
                result.errors.append(f"board malformed: {board!r}")
                continue
            conn.execute(
                insert(boards).values(
                    id=board["id"],
                    name=board["name"],
                    created_at=_parse_dt(board.get("created_at")) or _now(),
                    updated_at=_parse_dt(board.get("updated_at")) or _now(),
                )
            )
            for spot in board.get("spots", []):
                if not isinstance(spot, dict) or not all(
                    k in spot for k in ("id", "type", "x", "y", "w", "h")
                ):
                    result.errors.append(f"spot malformed: {spot!r}")
                    continue
                spot_item_id = spot.get("item_id")
                if spot_item_id is not None and str(spot_item_id) not in item_ids:
                    result.errors.append(f"{spot['id']}: unknown item {spot_item_id}")
                    continue
                conn.execute(
                    insert(spots).values(
                        id=spot["id"],
                        board_id=board["id"],
                        item_id=spot_item_id,
                        type=spot["type"],
                        x=spot["x"],
                        y=spot["y"],
                        w=spot["w"],
                        h=spot["h"],
                        z=spot.get("z", 0),
                        crop_x=spot.get("crop_x"),
                        crop_y=spot.get("crop_y"),
                        crop_w=spot.get("crop_w"),
                        crop_h=spot.get("crop_h"),
                        text=spot.get("text"),
                        remembered=bool(spot.get("remembered", False)),
                        created_at=_parse_dt(spot.get("created_at")) or _now(),
                        updated_at=_parse_dt(spot.get("updated_at")) or _now(),
                    )
                )
        conn.execute(
            insert(events).values(
                id=new_ulid(),
                actor=None,
                action="library.rebuilt",
                item_id=None,
                batch_id=None,
                payload={"items": len(metas)},
            )
        )
    result.items = len(metas)
    return result


def _resolve_registry_tag_name(name: str, alias_to_canonical: dict[str, str]) -> str:
    """Resolve a registry alias chain to its canonical tag name (cycle-safe)."""
    current = name
    seen: set[str] = set()
    while current in alias_to_canonical and current not in seen:
        seen.add(current)
        current = alias_to_canonical[current]
    return current


def _parse_dt(value: object) -> datetime | None:
    """Parse an ISO timestamp from meta.json, or None."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


class InboxWatcher:
    """Inbox polling watcher: files drain after stable size+mtime across polls."""

    def __init__(self, inbox: Path, library: Path, stable_polls: int = 2) -> None:
        """Track sightings of inbox files; stability needs repeated identical polls."""
        self.inbox = Path(inbox)
        self.library = Path(library)
        self.stable_polls = stable_polls
        self._seen: dict[str, tuple[int, int, int]] = {}

    def poll_once(self) -> list[str]:
        """One poll; returns POSIX relpaths stable for `stable_polls` sightings."""
        current: dict[str, tuple[int, int]] = {}
        if self.inbox.is_dir():
            for path in sorted(self.inbox.rglob("*")):
                if not path.is_file() or path.is_symlink():
                    continue
                rel = path.relative_to(self.inbox)
                if _is_hidden(rel):
                    continue
                stat = path.stat()
                current[rel.as_posix()] = (stat.st_size, stat.st_mtime_ns)
        seen: dict[str, tuple[int, int, int]] = {}
        for rel, (size, mtime_ns) in current.items():
            prev = self._seen.get(rel)
            count = prev[2] + 1 if prev and prev[0] == size and prev[1] == mtime_ns else 1
            seen[rel] = (size, mtime_ns, count)
        self._seen = seen
        return sorted(rel for rel, (_, _, count) in seen.items() if count >= self.stable_polls)

    def drain_ready(self) -> list[Path]:
        """Atomically move stable files into library/staging/inbox/, preserving relpaths."""
        ready = self.poll_once()
        moved: list[Path] = []
        dest_root = self.library / "staging" / "inbox"
        for rel in ready:
            src = self.inbox / rel
            dst = dest_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.rename(src, dst)
            except OSError:
                shutil.move(str(src), str(dst))
            moved.append(dst)
            self._seen.pop(rel, None)
        self._prune_empty_dirs()
        return moved

    def _prune_empty_dirs(self) -> None:
        """Remove inbox directories left empty by draining (deepest first)."""
        if not self.inbox.is_dir():
            return
        for path in sorted(self.inbox.rglob("*"), reverse=True):
            if path.is_dir():
                with contextlib.suppress(OSError):
                    path.rmdir()
