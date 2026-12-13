"""Taxonomy & metadata service: Folders, Tags/TagAliases, Title and edits.

The organization layer over Items, shared by ingest, REST, CLI and future
adapters. Truth order mirrors ingest: `library.json` (Folder tree, tag
registry/groups/aliases) and per-Item `meta.json` are written first, the
Postgres projection second; `rebuild-index` reconstructs the projection
from those files. Folder membership is stored leaf-Folder-only (the exact
Folder an Item was placed in); ancestors are derived from the tree at
query time. Items only ever carry canonical tags: every tag write resolves
TagAliases transitively (rewrite-on-write) before storing.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, delete, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from nagame.store import (
    item_dir_for,
    load_registry,
    new_ulid,
    save_registry,
    write_item_meta_first,
)
from nagame.tables import (
    events,
    folders,
    item_folders,
    items,
    tag_aliases,
    tag_group_members,
    tag_groups,
    tags,
)
from nagame.tables import item_tags as item_tags_table

EDITABLE_ITEM_FIELDS = frozenset({"title", "notes", "favorite", "source_url", "tags", "folder_ids"})
IMMUTABLE_ITEM_FIELDS = frozenset(
    {
        "id",
        "sha256",
        "ext",
        "mime",
        "size_bytes",
        "width",
        "height",
        "duration_ms",
        "media",
        "submitted_filename",
        "filename_mismatch",
        "preview_status",
        "thumbhash",
        "rating",
        "provenance",
        "created_at",
        "imported_at",
        "taken_at",
        "deleted_at",
        "stack_id",
    }
)


class TaxonomyError(ValueError):
    """Base error for taxonomy/metadata service failures."""


class TaxonomyNotFoundError(TaxonomyError):
    """Requested Folder/Tag/TagGroup/Item does not exist."""


class ImmutableFieldError(TaxonomyError):
    """Write attempted outside the editable Item field set."""


class AliasCycleError(TaxonomyError):
    """TagAlias chain loops instead of reaching a canonical tag."""


class AliasConflictError(TaxonomyError):
    """TagAlias already exists pointing at a different canonical tag."""


@dataclass(frozen=True)
class FolderRecord:
    """One Folder row: tree node with its case-sensitive relative path."""

    id: str
    name: str
    parent_id: str | None
    path: str


@dataclass(frozen=True)
class TagRecord:
    """One canonical tag and the TagAliases that resolve to it."""

    id: str
    name: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class TagGroupRecord:
    """One tag group (named set of canonical tags)."""

    id: str
    name: str
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class MergeResult:
    """Outcome of a duplicate merge: what was unioned / filled."""

    item_id: str
    added_folder_ids: tuple[str, ...] = ()
    added_tags: tuple[str, ...] = ()
    filled_fields: tuple[str, ...] = ()


# --- small shared helpers ----------------------------------------------------


def _validate_name(value: object, field: str, max_len: int) -> str:
    """Strip andvalidate a name-like value (Folder/Tag/group names)."""
    if not isinstance(value, str):
        raise TaxonomyError(f"{field} must be a string")
    cleaned = value.strip()
    if not cleaned:
        raise TaxonomyError(f"{field} must not be empty")
    if len(cleaned) > max_len:
        raise TaxonomyError(f"{field} exceeds {max_len} characters")
    return cleaned


def _validate_folder_name(value: object) -> str:
    """Validate a single Folder name segment (no path separators)."""
    cleaned = _validate_name(value, "folder name", 512)
    if "/" in cleaned or "\\" in cleaned or cleaned in {".", ".."}:
        raise TaxonomyError("folder name must be a single path segment")
    return cleaned


def _is_empty_text(value: object) -> bool:
    """True for None / empty / whitespace-only metadata text."""
    return value is None or (isinstance(value, str) and value.strip() == "")


def _optional_text(value: object, field: str) -> str | None:
    """Normalize optional display text: empty becomes None, else stored as-is."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise TaxonomyError(f"{field} must be a string or None")
    return None if value.strip() == "" else value


def _registry(library: Path) -> dict:
    """Load library.json via the canonical store loader (sections filled)."""
    return load_registry(Path(library))


def _save_registry(library: Path, registry: dict) -> None:
    """Persist library.json atomically (registry is Folder/Tag truth)."""
    save_registry(Path(library), registry)


def _registry_folder(registry: dict, folder_id: str) -> dict | None:
    """Registry Folder entry by id, if present."""
    for entry in registry["folders"]:
        if str(entry.get("id")) == folder_id:
            return entry
    return None


def _registry_tag(registry: dict, tag_id: str) -> dict | None:
    """Registry tag entry by id, if present."""
    for entry in registry["tags"]:
        if str(entry.get("id")) == tag_id:
            return entry
    return None


def _folder_record(row: Mapping[str, Any]) -> FolderRecord:
    """FolderRecord from a DB/registry row mapping."""
    return FolderRecord(
        id=str(row["id"]),
        name=str(row["name"]),
        parent_id=str(row["parent_id"]) if row.get("parent_id") else None,
        path=str(row["path"]),
    )


def _fetch_folder(conn: Connection, folder_id: str) -> dict:
    """Folder row by id or TaxonomyNotFoundError."""
    row = conn.execute(select(folders).where(folders.c.id == folder_id)).mappings().first()
    if row is None:
        raise TaxonomyNotFoundError(f"folder not found: {folder_id}")
    return dict(row)


def _fetch_tag(conn: Connection, tag_id: str) -> dict:
    """Tag row by id or TaxonomyNotFoundError."""
    row = conn.execute(select(tags).where(tags.c.id == tag_id)).mappings().first()
    if row is None:
        raise TaxonomyNotFoundError(f"tag not found: {tag_id}")
    return dict(row)


def _tag_by_name(conn: Connection, name: str) -> dict | None:
    """Tag row by (case-sensitive) canonical name, if present."""
    row = conn.execute(select(tags).where(tags.c.name == name)).mappings().first()
    return dict(row) if row is not None else None


def _all_folder_rows(conn: Connection) -> list[dict]:
    """Every Folder row, path order."""
    rows = conn.execute(select(folders).order_by(folders.c.path)).mappings()
    return [dict(r) for r in rows]


def subtree_folder_ids(conn: Connection, root_id: str) -> list[str]:
    """Root plus all descendant Folder ids — the ONE canonical subtree walk.

    Recursive CTE over the `folders.parent_id` tree (S4): taxonomy and
    search both resolve subtrees through here, never a second tree-walk.
    """
    rows = conn.execute(
        text(
            "WITH RECURSIVE sub(id) AS ("
            "SELECT id FROM folders WHERE id = :root "
            "UNION ALL SELECT f.id FROM folders f JOIN sub s ON f.parent_id = s.id"
            ") SELECT id FROM sub"
        ),
        {"root": root_id},
    ).scalars()
    return [str(v) for v in rows]


def _fetch_item(conn: Connection, item_id: str) -> dict:
    """Item projection row by id or TaxonomyNotFoundError."""
    row = conn.execute(select(items).where(items.c.id == item_id)).mappings().first()
    if row is None:
        raise TaxonomyNotFoundError(f"item not found: {item_id}")
    return dict(row)


def _meta_path(library: Path, row: Mapping[str, Any]) -> Path:
    """meta.json path for an Item row."""
    return item_dir_for(Path(library), str(row["sha256"]), str(row["id"])) / "meta.json"


def _read_meta(library: Path, row: Mapping[str, Any]) -> dict:
    """meta.json (Item filesystem truth) for a projection row."""
    import json

    return json.loads(_meta_path(library, row).read_text(encoding="utf-8"))


def _current_folder_ids(
    conn: Connection, item_id: str, meta: Mapping[str, Any] | None = None
) -> list[str]:
    """Membership Folder ids: meta order first, then any DB-only extras."""
    db_ids = [
        str(v)
        for v in conn.execute(
            select(item_folders.c.folder_id).where(item_folders.c.item_id == item_id)
        ).scalars()
    ]
    ordered: list[str] = []
    for fid in [*(meta or {}).get("folder_ids", []), *db_ids]:
        if str(fid) not in ordered:
            ordered.append(str(fid))
    return [fid for fid in ordered if fid in db_ids] if meta is not None else ordered


def _tag_entry(tag_id: str, name: str, term: str, source: str, actor: str | None) -> dict:
    """One meta.json/item_tags entry carrying a canonical tag."""
    return {
        "tag_id": tag_id,
        "name": name,
        "term_at_write": term,
        "source": source,
        "actor": actor,
    }


def _current_tag_entries(conn: Connection, item_id: str) -> list[dict]:
    """Canonical tag entries currently on an Item (name order)."""
    rows = conn.execute(
        select(
            tags.c.id,
            tags.c.name,
            item_tags_table.c.term_at_write,
            item_tags_table.c.source,
            item_tags_table.c.actor,
        )
        .join(item_tags_table, item_tags_table.c.tag_id == tags.c.id)
        .where(item_tags_table.c.item_id == item_id)
        .order_by(tags.c.name)
    ).mappings()
    return [
        _tag_entry(
            str(r["id"]),
            str(r["name"]),
            str(r["term_at_write"]),
            str(r["source"]),
            str(r["actor"]) if r["actor"] is not None else None,
        )
        for r in rows
    ]


def _apply_item_state(
    library: Path,
    engine: Engine,
    item_id: str,
    *,
    scalar_values: Mapping[str, Any] | None = None,
    folder_ids: Sequence[str] | None = None,
    tag_entries: Sequence[Mapping[str, Any]] | None = None,
    provenance: Sequence[Mapping[str, Any]] | None = None,
    action: str | None = None,
    actor: str | None = None,
    batch_id: str | None = None,
    payload: Mapping[str, Any] | None = None,
) -> dict:
    """Write one Item's meta.json (truth) first, then its DB projection."""
    library = Path(library)
    with engine.connect() as conn:
        row = _fetch_item(conn, item_id)
    meta = _read_meta(library, row)
    values: dict[str, Any] = dict(scalar_values or {})
    if values:
        meta.update(values)
    if folder_ids is not None:
        meta["folder_ids"] = list(folder_ids)
        values["folder_ids"] = list(folder_ids)
    if tag_entries is not None:
        meta["tags"] = [dict(e) for e in tag_entries]
    if provenance is not None:
        meta["provenance"] = [dict(p) for p in provenance]
        values["provenance"] = [dict(p) for p in provenance]

    def _project() -> None:
        """DB projection transaction, run after meta.json lands (S5)."""
        with engine.begin() as conn:
            if values:
                conn.execute(update(items).where(items.c.id == item_id).values(**values))
            if folder_ids is not None:
                conn.execute(delete(item_folders).where(item_folders.c.item_id == item_id))
                for fid in folder_ids:
                    conn.execute(
                        pg_insert(item_folders)
                        .values(item_id=item_id, folder_id=fid)
                        .on_conflict_do_nothing()
                    )
            if tag_entries is not None:
                conn.execute(delete(item_tags_table).where(item_tags_table.c.item_id == item_id))
                for entry in tag_entries:
                    conn.execute(
                        pg_insert(item_tags_table)
                        .values(
                            item_id=item_id,
                            tag_id=str(entry["tag_id"]),
                            source=str(entry.get("source", "user")),
                            actor=entry.get("actor"),
                            term_at_write=str(entry.get("term_at_write", entry["name"])),
                        )
                        .on_conflict_do_nothing()
                    )
            if action is not None:
                conn.execute(
                    insert(events).values(
                        id=new_ulid(),
                        actor=actor,
                        action=action,
                        item_id=item_id,
                        batch_id=batch_id,
                        payload=dict(payload or {}),
                    )
                )

    write_item_meta_first(_meta_path(library, row).parent, meta, _project)
    with engine.connect() as conn:
        return _fetch_item(conn, item_id)


# --- Folders -----------------------------------------------------------------


def create_folder(
    library: Path, engine: Engine, name: str, parent_id: str | None = None
) -> FolderRecord:
    """Create a Folder under parent_id (None = root); path derives from the tree."""
    clean = _validate_folder_name(name)
    library = Path(library)
    with engine.connect() as conn:
        parent = _fetch_folder(conn, parent_id) if parent_id else None
    path = f"{parent['path']}/{clean}" if parent else clean
    registry = _registry(library)
    if any(str(f.get("path")) == path for f in registry["folders"]):
        raise TaxonomyError(f"folder path already exists: {path}")
    folder_id = new_ulid()
    registry["folders"].append(
        {"id": folder_id, "name": clean, "parent_id": parent_id, "path": path}
    )
    _save_registry(library, registry)
    try:
        with engine.begin() as conn:
            conn.execute(
                insert(folders).values(id=folder_id, parent_id=parent_id, name=clean, path=path)
            )
    except IntegrityError as exc:
        raise TaxonomyError(f"folder path already exists: {path}") from exc
    return FolderRecord(id=folder_id, name=clean, parent_id=parent_id, path=path)


def get_folder(engine: Engine, folder_id: str) -> FolderRecord:
    """Folder by id."""
    with engine.connect() as conn:
        return _folder_record(_fetch_folder(conn, folder_id))


def get_folder_by_path(engine: Engine, path: str) -> FolderRecord:
    """Folder by its case-sensitive relative path."""
    with engine.connect() as conn:
        row = conn.execute(select(folders).where(folders.c.path == path)).mappings().first()
    if row is None:
        raise TaxonomyNotFoundError(f"folder not found: {path}")
    return _folder_record(dict(row))


def list_folders(engine: Engine) -> list[FolderRecord]:
    """All Folders in path order."""
    with engine.connect() as conn:
        return [_folder_record(r) for r in _all_folder_rows(conn)]


def list_subtree_folders(engine: Engine, folder_id: str) -> list[FolderRecord]:
    """Folder plus descendants (the subtree), path order."""
    with engine.connect() as conn:
        rows = _all_folder_rows(conn)
        _fetch_folder(conn, folder_id)
        ids = set(subtree_folder_ids(conn, folder_id))
    return [_folder_record(r) for r in rows if str(r["id"]) in ids]


def _rewrite_subtree_paths(
    library: Path,
    engine: Engine,
    root_id: str,
    *,
    new_name: str | None = None,
    new_parent_id: str | None = None,
    moving: bool = False,
) -> FolderRecord:
    """Rename/move a Folder, rewriting its whole subtree path prefix."""
    with engine.connect() as conn:
        rows = _all_folder_rows(conn)
        root = _fetch_folder(conn, root_id)
        # A move takes the new parent; a rename keeps the existing parent.
        effective_parent_id = (
            new_parent_id if moving else (str(root["parent_id"]) if root.get("parent_id") else None)
        )
        parent = _fetch_folder(conn, effective_parent_id) if effective_parent_id else None
        subtree = set(subtree_folder_ids(conn, root_id))
    if moving and new_parent_id is not None and new_parent_id in subtree:
        raise TaxonomyError("cannot move a Folder into its own subtree")
    name = new_name if new_name is not None else str(root["name"])
    new_path = f"{parent['path']}/{name}" if parent else name
    old_path = str(root["path"])
    if new_path == old_path and (new_name is None or name == root["name"]):
        return _folder_record(root)
    if any(str(r["path"]) == new_path and str(r["id"]) != root_id for r in rows):
        raise TaxonomyError(f"folder path already exists: {new_path}")

    def shifted(path: str) -> str:
        """Subtree path with the root prefix swapped for the new path."""
        return (
            new_path + path[len(old_path) :]
            if path == old_path or path.startswith(old_path + "/")
            else path
        )

    registry = _registry(library)
    effective_parent = effective_parent_id
    for entry in registry["folders"]:
        if str(entry.get("id")) in subtree:
            entry["path"] = shifted(str(entry["path"]))
            if str(entry["id"]) == root_id:
                entry["name"] = name
                entry["parent_id"] = effective_parent
    _save_registry(library, registry)
    with engine.begin() as conn:
        for row in rows:
            if str(row["id"]) not in subtree:
                continue
            values: dict[str, Any] = {"path": shifted(str(row["path"]))}
            if str(row["id"]) == root_id:
                values["name"] = name
                values["parent_id"] = effective_parent
            conn.execute(update(folders).where(folders.c.id == row["id"]).values(**values))
    with engine.connect() as conn:
        return _folder_record(_fetch_folder(conn, root_id))


def rename_folder(library: Path, engine: Engine, folder_id: str, new_name: str) -> FolderRecord:
    """Rename a Folder; descendant paths follow in DB, registry and meta mirrors."""
    return _rewrite_subtree_paths(
        library, engine, folder_id, new_name=_validate_folder_name(new_name)
    )


def move_folder(
    library: Path, engine: Engine, folder_id: str, new_parent_id: str | None
) -> FolderRecord:
    """Move a Folder under a new parent (None = root); subtree paths follow."""
    return _rewrite_subtree_paths(
        library, engine, folder_id, new_parent_id=new_parent_id, moving=True
    )


def delete_folder(library: Path, engine: Engine, folder_id: str) -> None:
    """Delete an empty leaf Folder, dropping its Item memberships first."""
    with engine.connect() as conn:
        _fetch_folder(conn, folder_id)
        subtree = subtree_folder_ids(conn, folder_id)
    if subtree != [folder_id]:
        raise TaxonomyError("cannot delete a Folder with child Folders")
    with engine.connect() as conn:
        affected = [
            str(v)
            for v in conn.execute(
                select(item_folders.c.item_id).where(item_folders.c.folder_id == folder_id)
            ).scalars()
        ]
    registry = _registry(library)
    registry["folders"] = [f for f in registry["folders"] if str(f.get("id")) != folder_id]
    _save_registry(library, registry)
    for item_id in affected:
        with engine.connect() as conn:
            row = _fetch_item(conn, item_id)
            current = _current_folder_ids(conn, item_id, _read_meta(library, row))
        _apply_item_state(
            library,
            engine,
            item_id,
            folder_ids=[f for f in current if f != folder_id],
        )
    with engine.begin() as conn:
        conn.execute(delete(folders).where(folders.c.id == folder_id))


def add_item_to_folder(
    library: Path, engine: Engine, item_id: str, folder_id: str, *, batch_id: str | None = None
) -> list[FolderRecord]:
    """Add one M2M membership (idempotent); returns the Item's Folders."""
    with engine.connect() as conn:
        _fetch_folder(conn, folder_id)
        row = _fetch_item(conn, item_id)
        current = _current_folder_ids(conn, item_id, _read_meta(library, row))
    if folder_id not in current:
        _apply_item_state(
            library,
            engine,
            item_id,
            folder_ids=[*current, folder_id],
            action="item.folder_added",
            batch_id=batch_id,
            payload={"folder_id": folder_id},
        )
    return list_item_folders(engine, item_id)


def remove_item_from_folder(
    library: Path,
    engine: Engine,
    item_id: str,
    folder_id: str,
    *,
    batch_id: str | None = None,
) -> list[FolderRecord]:
    """Remove one M2M membership (idempotent); returns the Item's Folders."""
    with engine.connect() as conn:
        row = _fetch_item(conn, item_id)
        current = _current_folder_ids(conn, item_id, _read_meta(library, row))
    if folder_id in current:
        _apply_item_state(
            library,
            engine,
            item_id,
            folder_ids=[f for f in current if f != folder_id],
            action="item.folder_removed",
            batch_id=batch_id,
            payload={"folder_id": folder_id},
        )
    return list_item_folders(engine, item_id)


def set_item_folders(
    library: Path,
    engine: Engine,
    item_id: str,
    folder_ids: Iterable[str],
    *,
    batch_id: str | None = None,
) -> list[FolderRecord]:
    """Replace an Item's Folder memberships (leaf Folders only, deduped)."""
    wanted: list[str] = []
    with engine.connect() as conn:
        _fetch_item(conn, item_id)
        for fid in folder_ids:
            _fetch_folder(conn, str(fid))
            if str(fid) not in wanted:
                wanted.append(str(fid))
    _apply_item_state(
        library, engine, item_id, folder_ids=wanted, action="item.folders_set", batch_id=batch_id
    )
    return list_item_folders(engine, item_id)


def list_item_folders(engine: Engine, item_id: str) -> list[FolderRecord]:
    """Folders an Item directly belongs to (ancestors are NOT included)."""
    with engine.connect() as conn:
        _fetch_item(conn, item_id)
        rows = (
            conn.execute(
                select(folders)
                .join(item_folders, item_folders.c.folder_id == folders.c.id)
                .where(item_folders.c.item_id == item_id)
                .order_by(folders.c.path)
            )
            .mappings()
            .all()
        )
    return [_folder_record(dict(r)) for r in rows]


def list_folder_item_ids(
    engine: Engine, folder_id: str, *, include_subfolders: bool = False
) -> list[str]:
    """Item ids in a Folder; with include_subfolders, across its whole subtree."""
    with engine.connect() as conn:
        _fetch_folder(conn, folder_id)
        ids = set(subtree_folder_ids(conn, folder_id)) if include_subfolders else {folder_id}
        rows = (
            conn.execute(
                select(item_folders.c.item_id)
                .where(item_folders.c.folder_id.in_(sorted(ids)))
                .distinct()
                .order_by(item_folders.c.item_id)
            )
            .scalars()
            .all()
        )
    return [str(v) for v in rows]


# --- Tags & TagAliases ---------------------------------------------------------


def resolve_tag_term_conn(conn: Connection, term: str) -> str:
    """Canonical name for a term via the alias chain (transitive, cycle-safe).

    The ONE canonical TagAlias-chain resolution (S4): taxonomy owns it;
    search imports it instead of keeping a second copy.
    """
    current = _validate_name(term, "tag", 256)
    seen: list[str] = []
    while True:
        if current in seen:
            raise AliasCycleError(f"TagAlias cycle at {current!r}: {' -> '.join(seen)}")
        seen.append(current)
        alias = (
            conn.execute(select(tag_aliases).where(tag_aliases.c.alias == current))
            .mappings()
            .first()
        )
        if alias is None:
            return current
        row = (
            conn.execute(select(tags).where(tags.c.id == str(alias["canonical_tag_id"])))
            .mappings()
            .first()
        )
        if row is None:
            raise TaxonomyError(f"TagAlias {current!r} points at a missing tag")
        current = str(row["name"])


_resolve_name_conn = resolve_tag_term_conn


def resolve_tag_term(engine: Engine, term: str) -> str:
    """Canonical tag name a term resolves to (the term itself when unknown)."""
    with engine.connect() as conn:
        return _resolve_name_conn(conn, term)


def resolve_tag_id_conn(conn: Connection, term: str) -> str | None:
    """Canonical tag id for a term, or None when neither tag nor alias exists."""
    if isinstance(term, str):
        by_id = conn.execute(select(tags.c.id).where(tags.c.id == term)).first()
        if by_id is not None:
            return str(by_id[0])
    canonical = _resolve_name_conn(conn, term)
    row = _tag_by_name(conn, canonical)
    return str(row["id"]) if row is not None else None


_resolve_tag_id_conn = resolve_tag_id_conn


def resolve_tag_id(engine: Engine, term: str) -> str | None:
    """Canonical tag id a term (name, alias or id) resolves to, if any."""
    with engine.connect() as conn:
        return _resolve_tag_id_conn(conn, term)


def _tag_record(conn: Connection, row: Mapping[str, Any]) -> TagRecord:
    """TagRecord enriched with its sorted aliases."""
    aliases = [
        str(v)
        for v in conn.execute(
            select(tag_aliases.c.alias)
            .where(tag_aliases.c.canonical_tag_id == str(row["id"]))
            .order_by(tag_aliases.c.alias)
        ).scalars()
    ]
    return TagRecord(id=str(row["id"]), name=str(row["name"]), aliases=tuple(aliases))


def _ensure_registry_tag(library: Path, engine: Engine, row: Mapping[str, Any]) -> None:
    """Make sure library.json carries a tag row (repairs crash-window gaps)."""
    registry = _registry(library)
    if _registry_tag(registry, str(row["id"])) is not None:
        return
    with engine.connect() as conn:
        aliases = [
            str(v)
            for v in conn.execute(
                select(tag_aliases.c.alias).where(tag_aliases.c.canonical_tag_id == str(row["id"]))
            ).scalars()
        ]
    registry["tags"].append(
        {"id": str(row["id"]), "name": str(row["name"]), "aliases": sorted(aliases)}
    )
    _save_registry(library, registry)


def create_tag(library: Path, engine: Engine, name: str) -> TagRecord:
    """Get-or-create the canonical tag for a term (aliases resolve first)."""
    library = Path(library)
    with engine.connect() as conn:
        canonical = _resolve_name_conn(conn, name)
        existing = _tag_by_name(conn, canonical)
        record = _tag_record(conn, existing) if existing is not None else None
    if record is not None:
        _ensure_registry_tag(library, engine, {"id": record.id, "name": record.name})
        return record
    registry = _registry(library)
    for entry in registry["tags"]:
        if str(entry.get("name")) == canonical:  # registry ahead of DB (crash window)
            tag_id = str(entry["id"])
            try:
                with engine.begin() as conn:
                    conn.execute(insert(tags).values(id=tag_id, name=canonical))
            except IntegrityError:
                pass
            with engine.connect() as conn:
                return _tag_record(conn, _fetch_tag(conn, tag_id))
    tag_id = new_ulid()
    registry["tags"].append({"id": tag_id, "name": canonical, "aliases": []})
    _save_registry(library, registry)
    try:
        with engine.begin() as conn:
            conn.execute(insert(tags).values(id=tag_id, name=canonical))
    except IntegrityError:
        with engine.connect() as conn:
            row = _tag_by_name(conn, canonical)
            assert row is not None
            _ensure_registry_tag(library, engine, row)
            return _tag_record(conn, row)
    with engine.connect() as conn:
        return _tag_record(conn, _fetch_tag(conn, tag_id))


def get_tag(engine: Engine, tag_id: str) -> TagRecord:
    """Canonical tag by id (with aliases)."""
    with engine.connect() as conn:
        return _tag_record(conn, _fetch_tag(conn, tag_id))


def list_tags(engine: Engine) -> list[TagRecord]:
    """All canonical tags (name order) with their aliases."""
    with engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(select(tags).order_by(tags.c.name)).mappings()]
        return [_tag_record(conn, r) for r in rows]


def _items_with_tag(engine: Engine, tag_id: str) -> list[str]:
    """Item ids carrying a canonical tag."""
    with engine.connect() as conn:
        return [
            str(v)
            for v in conn.execute(
                select(item_tags_table.c.item_id).where(item_tags_table.c.tag_id == tag_id)
            ).scalars()
        ]


def rename_tag(library: Path, engine: Engine, tag_id: str, new_name: str) -> TagRecord:
    """Rename a canonical tag; aliases, groups and Item meta follow by rewrite."""
    library = Path(library)
    clean = _validate_name(new_name, "tag", 256)
    with engine.connect() as conn:
        current = _fetch_tag(conn, tag_id)
        if str(current["name"]) == clean:
            return _tag_record(conn, current)
        if _tag_by_name(conn, clean) is not None:
            raise TaxonomyError(f"tag already exists: {clean}")
        alias_row = (
            conn.execute(select(tag_aliases).where(tag_aliases.c.alias == clean)).mappings().first()
        )
        if alias_row is not None:
            raise TaxonomyError(f"{clean!r} is a TagAlias, not a free tag name")
    old_name = str(current["name"])
    registry = _registry(library)
    entry = _registry_tag(registry, tag_id)
    if entry is not None:
        entry["name"] = clean
    for group in registry["tag_groups"]:
        names = [clean if n == old_name else n for n in group.get("tags", [])]
        group["tags"] = sorted(set(names))
    _save_registry(library, registry)
    for item_id in _items_with_tag(engine, tag_id):
        with engine.connect() as conn:
            entries = _current_tag_entries(conn, item_id)
        rewritten = [{**e, "name": clean} if str(e["tag_id"]) == tag_id else e for e in entries]
        _apply_item_state(library, engine, item_id, tag_entries=rewritten)
    with engine.begin() as conn:
        conn.execute(update(tags).where(tags.c.id == tag_id).values(name=clean))
        conn.execute(
            insert(events).values(
                id=new_ulid(),
                actor=None,
                action="tag.renamed",
                item_id=None,
                batch_id=None,
                payload={"from": old_name, "to": clean},
            )
        )
    with engine.connect() as conn:
        return _tag_record(conn, _fetch_tag(conn, tag_id))


def delete_tag(library: Path, engine: Engine, tag_id: str) -> None:
    """Delete a canonical tag: aliases, groups and Item tags go with it."""
    library = Path(library)
    with engine.connect() as conn:
        current = _fetch_tag(conn, tag_id)
    name = str(current["name"])
    for item_id in _items_with_tag(engine, tag_id):
        with engine.connect() as conn:
            entries = [e for e in _current_tag_entries(conn, item_id) if str(e["tag_id"]) != tag_id]
        _apply_item_state(library, engine, item_id, tag_entries=entries)
    registry = _registry(library)
    registry["tags"] = [t for t in registry["tags"] if str(t.get("id")) != tag_id]
    for group in registry["tag_groups"]:
        group["tags"] = [n for n in group.get("tags", []) if n != name]
    _save_registry(library, registry)
    with engine.begin() as conn:
        conn.execute(delete(tags).where(tags.c.id == tag_id))
        conn.execute(
            insert(events).values(
                id=new_ulid(),
                actor=None,
                action="tag.deleted",
                item_id=None,
                batch_id=None,
                payload={"name": name},
            )
        )


def _merge_tag_into(
    library: Path, engine: Engine, old: Mapping[str, Any], new: Mapping[str, Any]
) -> TagRecord:
    """Alias a live tag into a canonical one, rewriting every carrier Item."""
    old_id, new_id = str(old["id"]), str(new["id"])
    old_name, new_name = str(old["name"]), str(new["name"])
    for item_id in _items_with_tag(engine, old_id):
        with engine.connect() as conn:
            entries = _current_tag_entries(conn, item_id)
        has_new = any(str(e["tag_id"]) == new_id for e in entries)
        rewritten: list[dict] = []
        for e in entries:
            if str(e["tag_id"]) == old_id:
                if not has_new:
                    rewritten.append({**e, "tag_id": new_id, "name": new_name})
            else:
                rewritten.append(e)
        _apply_item_state(library, engine, item_id, tag_entries=rewritten)
    registry = _registry(library)
    old_entry = _registry_tag(registry, old_id)
    new_entry = _registry_tag(registry, new_id)
    inherited = list((old_entry or {}).get("aliases", []))
    if new_entry is not None:
        merged = sorted(set([*new_entry.get("aliases", []), *inherited, old_name]))
        new_entry["aliases"] = merged
    registry["tags"] = [t for t in registry["tags"] if str(t.get("id")) != old_id]
    for group in registry["tag_groups"]:
        names = [new_name if n == old_name else n for n in group.get("tags", [])]
        group["tags"] = sorted(set(names))
    _save_registry(library, registry)
    with engine.begin() as conn:
        conn.execute(
            update(tag_aliases)
            .where(tag_aliases.c.canonical_tag_id == old_id)
            .values(canonical_tag_id=new_id)
        )
        new_groups = {
            str(v)
            for v in conn.execute(
                select(tag_group_members.c.group_id).where(tag_group_members.c.tag_id == new_id)
            ).scalars()
        }
        old_groups = [
            str(v)
            for v in conn.execute(
                select(tag_group_members.c.group_id).where(tag_group_members.c.tag_id == old_id)
            ).scalars()
        ]
        for gid in old_groups:
            if gid in new_groups:
                conn.execute(
                    delete(tag_group_members).where(
                        tag_group_members.c.group_id == gid,
                        tag_group_members.c.tag_id == old_id,
                    )
                )
            else:
                conn.execute(
                    update(tag_group_members)
                    .where(
                        tag_group_members.c.group_id == gid,
                        tag_group_members.c.tag_id == old_id,
                    )
                    .values(tag_id=new_id)
                )
        new_items = {
            str(v)
            for v in conn.execute(
                select(item_tags_table.c.item_id).where(item_tags_table.c.tag_id == new_id)
            ).scalars()
        }
        old_items = [
            str(v)
            for v in conn.execute(
                select(item_tags_table.c.item_id).where(item_tags_table.c.tag_id == old_id)
            ).scalars()
        ]
        for iid in old_items:
            if iid in new_items:
                conn.execute(
                    delete(item_tags_table).where(
                        item_tags_table.c.item_id == iid,
                        item_tags_table.c.tag_id == old_id,
                    )
                )
            else:
                conn.execute(
                    update(item_tags_table)
                    .where(
                        item_tags_table.c.item_id == iid,
                        item_tags_table.c.tag_id == old_id,
                    )
                    .values(tag_id=new_id)
                )
        conn.execute(
            pg_insert(tag_aliases)
            .values(alias=old_name, canonical_tag_id=new_id)
            .on_conflict_do_nothing()
        )
        conn.execute(delete(tags).where(tags.c.id == old_id))
        conn.execute(
            insert(events).values(
                id=new_ulid(),
                actor=None,
                action="tag.alias_created",
                item_id=None,
                batch_id=None,
                payload={"alias": old_name, "canonical": new_name, "merged": True},
            )
        )
    with engine.connect() as conn:
        return _tag_record(conn, _fetch_tag(conn, new_id))


def create_tag_alias(library: Path, engine: Engine, alias: str, canonical: str) -> TagRecord:
    """Create a TagAlias (transitively resolved); returns the canonical TagRecord.

    When the alias term is itself a live tag, that tag merges into the
    canonical one: Items, groups and prior aliases rewrite to the canonical.
    """
    library = Path(library)
    alias_name = _validate_name(alias, "tag alias", 256)
    with engine.connect() as conn:
        existing_alias = (
            conn.execute(select(tag_aliases).where(tag_aliases.c.alias == alias_name))
            .mappings()
            .first()
        )
        canonical_id = _resolve_tag_id_conn(conn, canonical)
    if existing_alias is not None:
        with engine.connect() as conn:
            resolved_id = _resolve_tag_id_conn(conn, alias_name)
        if canonical_id is not None and resolved_id == canonical_id:
            with engine.connect() as conn:
                return _tag_record(conn, _fetch_tag(conn, canonical_id))
        raise AliasConflictError(f"TagAlias {alias_name!r} already resolves to a different tag")
    canonical_record = (
        get_tag(engine, canonical_id) if canonical_id else create_tag(library, engine, canonical)
    )
    if alias_name == canonical_record.name:
        raise TaxonomyError(f"TagAlias {alias_name!r} would point at itself")
    with engine.connect() as conn:
        old_tag = _tag_by_name(conn, alias_name)
    if old_tag is not None and str(old_tag["id"]) != canonical_record.id:
        return _merge_tag_into(
            library, engine, old_tag, {"id": canonical_record.id, "name": canonical_record.name}
        )
    registry = _registry(library)
    entry = _registry_tag(registry, canonical_record.id)
    if entry is not None and alias_name not in entry.get("aliases", []):
        entry["aliases"] = sorted([*entry.get("aliases", []), alias_name])
        _save_registry(library, registry)
    with engine.begin() as conn:
        conn.execute(
            pg_insert(tag_aliases)
            .values(alias=alias_name, canonical_tag_id=canonical_record.id)
            .on_conflict_do_nothing()
        )
        conn.execute(
            insert(events).values(
                id=new_ulid(),
                actor=None,
                action="tag.alias_created",
                item_id=None,
                batch_id=None,
                payload={"alias": alias_name, "canonical": canonical_record.name},
            )
        )
    with engine.connect() as conn:
        return _tag_record(conn, _fetch_tag(conn, canonical_record.id))


def resolve_or_create_tag_entries(
    library: Path,
    engine: Engine,
    terms: Iterable[str],
    *,
    source: str = "user",
    actor: str | None = None,
) -> list[dict]:
    """Canonical entries for write terms, deduped by tag (first term wins)."""
    entries: list[dict] = []
    seen: set[str] = set()
    for term in terms:
        record = create_tag(library, engine, term)
        if record.id in seen:
            continue
        seen.add(record.id)
        entries.append(
            _tag_entry(record.id, record.name, _validate_name(term, "tag", 256), source, actor)
        )
    return entries


def set_item_tags(
    library: Path,
    engine: Engine,
    item_id: str,
    terms: Iterable[str],
    *,
    source: str = "user",
    actor: str | None = None,
    batch_id: str | None = None,
) -> list[str]:
    """Replace an Item's tags; aliases rewrite to canonical on write."""
    entries = resolve_or_create_tag_entries(library, engine, terms, source=source, actor=actor)
    _apply_item_state(
        library,
        engine,
        item_id,
        tag_entries=entries,
        action="item.tags_set",
        actor=actor,
        batch_id=batch_id,
        payload={"tags": [e["name"] for e in entries]},
    )
    return list_item_tags(engine, item_id)


def add_item_tags(
    library: Path,
    engine: Engine,
    item_id: str,
    terms: Iterable[str],
    *,
    source: str = "user",
    actor: str | None = None,
    batch_id: str | None = None,
) -> list[str]:
    """Union tags onto an Item (aliases rewrite to canonical on write)."""
    additions = resolve_or_create_tag_entries(library, engine, terms, source=source, actor=actor)
    with engine.connect() as conn:
        current = _current_tag_entries(conn, item_id)
    have = {str(e["tag_id"]) for e in current}
    merged = [*current, *[e for e in additions if e["tag_id"] not in have]]
    merged.sort(key=lambda e: str(e["name"]))
    _apply_item_state(
        library,
        engine,
        item_id,
        tag_entries=merged,
        action="item.tags_added",
        actor=actor,
        batch_id=batch_id,
        payload={"added": [e["name"] for e in additions if e["tag_id"] not in have]},
    )
    return list_item_tags(engine, item_id)


def remove_item_tags(
    library: Path,
    engine: Engine,
    item_id: str,
    terms: Iterable[str],
    *,
    actor: str | None = None,
    batch_id: str | None = None,
) -> list[str]:
    """Remove tags from an Item; alias terms remove their canonical tag."""
    with engine.connect() as conn:
        _fetch_item(conn, item_id)
        remove_ids: set[str] = set()
        for term in terms:
            resolved = _resolve_tag_id_conn(conn, term)
            if resolved:
                remove_ids.add(resolved)
        current = _current_tag_entries(conn, item_id)
    kept = [e for e in current if str(e["tag_id"]) not in remove_ids]
    if len(kept) != len(current):
        _apply_item_state(
            library,
            engine,
            item_id,
            tag_entries=kept,
            action="item.tags_removed",
            actor=actor,
            batch_id=batch_id,
        )
    return list_item_tags(engine, item_id)


def list_item_tags(engine: Engine, item_id: str) -> list[str]:
    """Canonical tag names on an Item (name order)."""
    with engine.connect() as conn:
        _fetch_item(conn, item_id)
        rows = (
            conn.execute(
                select(tags.c.name)
                .join(item_tags_table, item_tags_table.c.tag_id == tags.c.id)
                .where(item_tags_table.c.item_id == item_id)
                .order_by(tags.c.name)
            )
            .scalars()
            .all()
        )
    return [str(v) for v in rows]


# --- Tag groups ---------------------------------------------------------------


def _group_tags_conn(conn: Connection, group_id: str) -> list[str]:
    """Canonical tag names in a group (name order)."""
    rows = (
        conn.execute(
            select(tags.c.name)
            .join(tag_group_members, tag_group_members.c.tag_id == tags.c.id)
            .where(tag_group_members.c.group_id == group_id)
            .order_by(tags.c.name)
        )
        .scalars()
        .all()
    )
    return [str(v) for v in rows]


def _fetch_group(conn: Connection, group_id: str) -> dict:
    """Tag group row by id or TaxonomyNotFoundError."""
    row = conn.execute(select(tag_groups).where(tag_groups.c.id == group_id)).mappings().first()
    if row is None:
        raise TaxonomyNotFoundError(f"tag group not found: {group_id}")
    return dict(row)


def create_tag_group(library: Path, engine: Engine, name: str) -> TagGroupRecord:
    """Create an empty tag group."""
    library = Path(library)
    clean = _validate_name(name, "tag group", 256)
    with engine.connect() as conn:
        if conn.execute(select(tag_groups.c.id).where(tag_groups.c.name == clean)).first():
            raise TaxonomyError(f"tag group already exists: {clean}")
    group_id = new_ulid()
    registry = _registry(library)
    if any(str(g.get("name")) == clean for g in registry["tag_groups"]):
        raise TaxonomyError(f"tag group already exists: {clean}")
    registry["tag_groups"].append({"id": group_id, "name": clean, "tags": []})
    _save_registry(library, registry)
    try:
        with engine.begin() as conn:
            conn.execute(insert(tag_groups).values(id=group_id, name=clean))
    except IntegrityError as exc:
        raise TaxonomyError(f"tag group already exists: {clean}") from exc
    return TagGroupRecord(id=group_id, name=clean)


def get_tag_group(engine: Engine, group_id: str) -> TagGroupRecord:
    """Tag group by id, with its member tag names."""
    with engine.connect() as conn:
        row = _fetch_group(conn, group_id)
        return TagGroupRecord(
            id=str(row["id"]),
            name=str(row["name"]),
            tags=tuple(_group_tags_conn(conn, group_id)),
        )


def list_tag_groups(engine: Engine) -> list[TagGroupRecord]:
    """All tag groups (name order) with member tags."""
    with engine.connect() as conn:
        rows = [
            dict(r) for r in conn.execute(select(tag_groups).order_by(tag_groups.c.name)).mappings()
        ]
        return [
            TagGroupRecord(
                id=str(r["id"]),
                name=str(r["name"]),
                tags=tuple(_group_tags_conn(conn, str(r["id"]))),
            )
            for r in rows
        ]


def list_group_tags(engine: Engine, group_id: str) -> list[str]:
    """Canonical tag names in a group."""
    with engine.connect() as conn:
        _fetch_group(conn, group_id)
        return _group_tags_conn(conn, group_id)


def rename_tag_group(library: Path, engine: Engine, group_id: str, new_name: str) -> TagGroupRecord:
    """Rename a tag group in registry and DB."""
    library = Path(library)
    clean = _validate_name(new_name, "tag group", 256)
    with engine.connect() as conn:
        _fetch_group(conn, group_id)
        clash = conn.execute(
            select(tag_groups.c.id).where(tag_groups.c.name == clean, tag_groups.c.id != group_id)
        ).first()
        if clash is not None:
            raise TaxonomyError(f"tag group already exists: {clean}")
    registry = _registry(library)
    for entry in registry["tag_groups"]:
        if str(entry.get("id")) == group_id:
            entry["name"] = clean
    _save_registry(library, registry)
    with engine.begin() as conn:
        conn.execute(update(tag_groups).where(tag_groups.c.id == group_id).values(name=clean))
    return get_tag_group(engine, group_id)


def delete_tag_group(library: Path, engine: Engine, group_id: str) -> None:
    """Delete a tag group (member tags themselves are unaffected)."""
    library = Path(library)
    with engine.connect() as conn:
        _fetch_group(conn, group_id)
    registry = _registry(library)
    registry["tag_groups"] = [g for g in registry["tag_groups"] if str(g.get("id")) != group_id]
    _save_registry(library, registry)
    with engine.begin() as conn:
        conn.execute(delete(tag_groups).where(tag_groups.c.id == group_id))


def _sync_registry_group_tags(library: Path, group_id: str, names: Sequence[str]) -> None:
    """Rewrite one group's registry tag list from canonical DB state."""
    registry = _registry(library)
    for entry in registry["tag_groups"]:
        if str(entry.get("id")) == group_id:
            entry["tags"] = sorted(set(names))
    _save_registry(library, registry)


def add_tag_to_group(library: Path, engine: Engine, group_id: str, term: str) -> list[str]:
    """Add a tag (alias terms resolve to canonical) to a group."""
    with engine.connect() as conn:
        _fetch_group(conn, group_id)
    record = create_tag(library, engine, term)
    with engine.begin() as conn:
        conn.execute(
            pg_insert(tag_group_members)
            .values(group_id=group_id, tag_id=record.id)
            .on_conflict_do_nothing()
        )
    names = list_group_tags(engine, group_id)
    _sync_registry_group_tags(library, group_id, names)
    return names


def remove_tag_from_group(library: Path, engine: Engine, group_id: str, term: str) -> list[str]:
    """Remove a tag (alias terms resolve to canonical) from a group."""
    with engine.connect() as conn:
        _fetch_group(conn, group_id)
        tag_id = _resolve_tag_id_conn(conn, term)
    if tag_id:
        with engine.begin() as conn:
            conn.execute(
                delete(tag_group_members).where(
                    tag_group_members.c.group_id == group_id,
                    tag_group_members.c.tag_id == tag_id,
                )
            )
    names = list_group_tags(engine, group_id)
    _sync_registry_group_tags(library, group_id, names)
    return names


# --- Item metadata ------------------------------------------------------------


def get_item(engine: Engine, item_id: str) -> dict:
    """Item projection plus canonical tags and direct Folder memberships."""
    with engine.connect() as conn:
        row = _fetch_item(conn, item_id)
        tag_names = [
            str(v)
            for v in conn.execute(
                select(tags.c.name)
                .join(item_tags_table, item_tags_table.c.tag_id == tags.c.id)
                .where(item_tags_table.c.item_id == item_id)
                .order_by(tags.c.name)
            ).scalars()
        ]
        folder_ids = [
            str(v)
            for v in conn.execute(
                select(item_folders.c.folder_id)
                .where(item_folders.c.item_id == item_id)
                .order_by(item_folders.c.folder_id)
            ).scalars()
        ]
    row["tags"] = tag_names
    row["folder_ids"] = folder_ids
    return row


def _validate_title(value: object) -> str:
    """Title: non-empty stripped string within the column width."""
    cleaned = _validate_name(value, "title", 512)
    return cleaned


def update_item_metadata(
    library: Path,
    engine: Engine,
    item_id: str,
    fields: Mapping[str, Any],
    *,
    actor: str | None = None,
    batch_id: str | None = None,
) -> dict:
    """Apply an editable-set metadata patch; anything else is rejected whole.

    Editable: title, notes, favorite, source_url, tags, folder_ids. Hash,
    dims, EXIF/media, dates, submitted filename and provenance writes are
    refused with ImmutableFieldError before anything is written.
    """
    if not isinstance(fields, Mapping):
        raise TaxonomyError("fields must be a mapping")
    rejected = sorted(k for k in fields if k not in EDITABLE_ITEM_FIELDS)
    if rejected:
        raise ImmutableFieldError(
            f"fields are not editable: {', '.join(rejected)} "
            f"(editable: {', '.join(sorted(EDITABLE_ITEM_FIELDS))})"
        )
    scalars: dict[str, Any] = {}
    if "title" in fields:
        scalars["title"] = _validate_title(fields["title"])
    if "notes" in fields:
        scalars["notes"] = _optional_text(fields["notes"], "notes")
    if "source_url" in fields:
        scalars["source_url"] = _optional_text(fields["source_url"], "source_url")
    if "favorite" in fields:
        if type(fields["favorite"]) is not bool:
            raise TaxonomyError("favorite must be a boolean")
        scalars["favorite"] = fields["favorite"]

    tag_entries: list[dict] | None = None
    if "tags" in fields:
        raw = fields["tags"]
        if isinstance(raw, (str, bytes)) or not isinstance(raw, Iterable):
            raise TaxonomyError("tags must be an iterable of tag terms")
        tag_entries = resolve_or_create_tag_entries(
            library, engine, raw, source="user", actor=actor
        )

    folder_ids: list[str] | None = None
    if "folder_ids" in fields:
        raw_folders = fields["folder_ids"]
        if isinstance(raw_folders, (str, bytes)) or not isinstance(raw_folders, Iterable):
            raise TaxonomyError("folder_ids must be an iterable of Folder ids")
        folder_ids = []
        with engine.connect() as conn:
            _fetch_item(conn, item_id)
            for fid in raw_folders:
                _fetch_folder(conn, str(fid))
                if str(fid) not in folder_ids:
                    folder_ids.append(str(fid))

    if not fields:
        return get_item(engine, item_id)
    _apply_item_state(
        library,
        engine,
        item_id,
        scalar_values=scalars,
        folder_ids=folder_ids,
        tag_entries=tag_entries,
        action="item.metadata_updated",
        actor=actor,
        batch_id=batch_id,
        payload={"fields": sorted(fields)},
    )
    return get_item(engine, item_id)


def rename_title(
    library: Path, engine: Engine, item_id: str, title: str, *, actor: str | None = None
) -> dict:
    """Rename Title (submitted filename never changes)."""
    return update_item_metadata(library, engine, item_id, {"title": title}, actor=actor)


def set_notes(
    library: Path, engine: Engine, item_id: str, notes: str | None, *, actor: str | None = None
) -> dict:
    """Set/clear Item notes."""
    return update_item_metadata(library, engine, item_id, {"notes": notes}, actor=actor)


def set_source_url(
    library: Path, engine: Engine, item_id: str, source_url: str | None, *, actor: str | None = None
) -> dict:
    """Set/clear the source_url display field (display only, never fetched)."""
    return update_item_metadata(library, engine, item_id, {"source_url": source_url}, actor=actor)


def set_favorite(
    library: Path,
    engine: Engine,
    item_id: str,
    favorite: bool,
    *,
    actor: str | None = None,
    batch_id: str | None = None,
) -> dict:
    """Set the binary Favorite flag."""
    return update_item_metadata(
        library, engine, item_id, {"favorite": favorite}, actor=actor, batch_id=batch_id
    )


def toggle_favorite(
    library: Path, engine: Engine, item_id: str, *, actor: str | None = None
) -> dict:
    """Flip the binary Favorite flag; returns the updated Item."""
    with engine.connect() as conn:
        current = bool(_fetch_item(conn, item_id)["favorite"])
    return set_favorite(library, engine, item_id, not current, actor=actor)


def record_bulk_batch(
    engine: Engine,
    batch_id: str,
    *,
    actor: str | None,
    items: Sequence[Mapping[str, Any]],
    ops: Mapping[str, Any],
) -> None:
    """Record ONE batch event for a bulk op (P11): before/after per Item.

    The payload carries each Item's before/after {favorite, tags,
    folder_ids} plus the applied ops — sufficient for v1.5
    conflict-aware undo (execution itself is v1.5, not built here).
    Per-op events written by the taxonomy ops share the same batch_id.
    """
    with engine.begin() as conn:
        conn.execute(
            insert(events).values(
                id=new_ulid(),
                actor=actor,
                action="items.bulk_updated",
                item_id=None,
                batch_id=batch_id,
                payload={"items": [dict(i) for i in items], "ops": dict(ops)},
            )
        )


# --- Duplicate merge ------------------------------------------------------------


def merge_duplicate(
    library: Path,
    engine: Engine,
    item_id: str,
    *,
    provenance_entry: Mapping[str, Any],
    folder_ids: Iterable[str] = (),
    tag_terms: Iterable[str] = (),
    notes: str | None = None,
    source_url: str | None = None,
    source: str = "import",
    actor: str | None = None,
    batch_id: str | None = None,
) -> MergeResult:
    """Merge a duplicate submission into the existing Item.

    Unions Folder/tag memberships from the drop context, appends one
    SourceProvenance entry (every time), and fills notes/source_url only
    when currently empty — non-empty metadata is never overwritten.
    """
    if not isinstance(provenance_entry, Mapping):
        raise TaxonomyError("provenance_entry must be a mapping")
    library = Path(library)
    with engine.connect() as conn:
        row = _fetch_item(conn, item_id)
        meta = _read_meta(library, row)
        current_folders = _current_folder_ids(conn, item_id, meta)
        current_entries = _current_tag_entries(conn, item_id)

    wanted_folders: list[str] = []
    with engine.connect() as conn:
        for fid in folder_ids:
            _fetch_folder(conn, str(fid))
            if str(fid) not in wanted_folders:
                wanted_folders.append(str(fid))
    added_folders = [f for f in wanted_folders if f not in current_folders]
    desired_folders = [*current_folders, *added_folders]

    additions = resolve_or_create_tag_entries(
        library, engine, tag_terms, source=source, actor=actor
    )
    have_tags = {str(e["tag_id"]) for e in current_entries}
    added_entries = [e for e in additions if e["tag_id"] not in have_tags]
    desired_entries = sorted([*current_entries, *added_entries], key=lambda e: str(e["name"]))

    scalars: dict[str, Any] = {}
    filled: list[str] = []
    if _is_empty_text(meta.get("notes")) and not _is_empty_text(notes):
        scalars["notes"] = notes
        filled.append("notes")
    if _is_empty_text(meta.get("source_url")) and not _is_empty_text(source_url):
        scalars["source_url"] = source_url
        filled.append("source_url")

    provenance = [*(meta.get("provenance") or []), dict(provenance_entry)]
    _apply_item_state(
        library,
        engine,
        item_id,
        scalar_values=scalars,
        folder_ids=desired_folders,
        tag_entries=desired_entries,
        provenance=provenance,
        action="item.duplicate_imported",
        actor=actor,
        batch_id=batch_id,
        payload={
            "origin_path": provenance_entry.get("origin_path"),
            "added_folder_ids": added_folders,
            "added_tags": [e["name"] for e in added_entries],
            "filled_fields": filled,
        },
    )
    return MergeResult(
        item_id=item_id,
        added_folder_ids=tuple(added_folders),
        added_tags=tuple(str(e["name"]) for e in added_entries),
        filled_fields=tuple(filled),
    )
