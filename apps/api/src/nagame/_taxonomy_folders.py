"""Folder tree service (S3 split of taxonomy.py; re-exported by nagame.taxonomy)."""

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, delete, insert, select, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from nagame._taxonomy_core import (
    FolderRecord,
    TaxonomyError,
    TaxonomyNotFoundError,
    _all_folder_rows,
    _apply_item_state,
    _current_folder_ids,
    _fetch_folder,
    _fetch_item,
    _folder_record,
    _validate_folder_name,
    subtree_folder_ids,
)
from nagame.store import (
    mutate_registry,
    new_ulid,
)
from nagame.tables import (
    folders,
    item_folders,
)

__all__ = [
    "_rewrite_subtree_paths",
    "add_item_to_folder",
    "create_folder",
    "delete_folder",
    "get_folder",
    "get_folder_by_path",
    "list_folder_item_ids",
    "list_folders",
    "list_item_folders",
    "list_subtree_folders",
    "move_folder",
    "remove_item_from_folder",
    "rename_folder",
    "set_item_folders",
]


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
    holder: dict[str, object] = {}

    def _create(registry: dict) -> None:
        """Append the Folder entry (in-lock); path clash raises before save."""
        if any(str(f.get("path")) == path for f in registry["folders"]):
            raise TaxonomyError(f"folder path already exists: {path}")
        folder_id = new_ulid()
        registry["folders"].append(
            {"id": folder_id, "name": clean, "parent_id": parent_id, "path": path}
        )
        holder["folder_id"] = folder_id

    mutate_registry(library, _create)
    folder_id = str(holder["folder_id"])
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

    effective_parent = effective_parent_id

    def _shift(registry: dict) -> None:
        """Rewrite subtree paths in the registry (in-lock)."""
        for entry in registry["folders"]:
            if str(entry.get("id")) in subtree:
                entry["path"] = shifted(str(entry["path"]))
                if str(entry["id"]) == root_id:
                    entry["name"] = name
                    entry["parent_id"] = effective_parent

    mutate_registry(library, _shift)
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

    def _drop(registry: dict) -> None:
        """Remove the Folder entry from the registry (in-lock)."""
        registry["folders"] = [f for f in registry["folders"] if str(f.get("id")) != folder_id]

    mutate_registry(library, _drop)
    for item_id in affected:

        def _detach(meta: dict, conn: Connection, _fid: str = folder_id) -> dict:
            """Drop the deleted Folder from the fresh memberships (in-lock)."""
            current = _current_folder_ids(conn, meta["id"], meta)
            meta["folder_ids"] = [f for f in current if f != _fid]
            return {"_replace_folders": True}

        _apply_item_state(library, engine, item_id, mutate=_detach)
    with engine.begin() as conn:
        conn.execute(delete(folders).where(folders.c.id == folder_id))


def add_item_to_folder(
    library: Path, engine: Engine, item_id: str, folder_id: str, *, batch_id: str | None = None
) -> list[FolderRecord]:
    """Add one M2M membership (idempotent); returns the Item's Folders."""

    def _add(meta: dict, conn: Connection) -> dict | bool:
        """Union the Folder onto fresh memberships; abort when already present."""
        _fetch_folder(conn, folder_id)
        current = _current_folder_ids(conn, meta["id"], meta)
        if folder_id in current:
            return False
        meta["folder_ids"] = [*current, folder_id]
        return {"_replace_folders": True}

    _apply_item_state(
        library,
        engine,
        item_id,
        mutate=_add,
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

    def _remove(meta: dict, conn: Connection) -> dict | bool:
        """Drop the Folder from fresh memberships; abort when not a member."""
        current = _current_folder_ids(conn, meta["id"], meta)
        if folder_id not in current:
            return False
        meta["folder_ids"] = [f for f in current if f != folder_id]
        return {"_replace_folders": True}

    _apply_item_state(
        library,
        engine,
        item_id,
        mutate=_remove,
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
