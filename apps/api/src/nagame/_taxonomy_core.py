"""Taxonomy core: shared errors/records/helpers + meta-first item writes (S3 split).

Split from the former 1500-line `taxonomy.py` god module: this module owns
constants, records, validation, registry/meta access, the canonical
subtree walk, and `_apply_item_state`. `nagame.taxonomy` re-exports all.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, delete, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection

from nagame.store import (
    item_dir_for,
    load_registry,
    mutate_item_meta_first,
    new_ulid,
    registry_lock,
    save_registry,
)
from nagame.tables import (
    events,
    folders,
    item_folders,
    items,
    tags,
)
from nagame.tables import item_tags as item_tags_table

__all__ = [
    "AliasConflictError",
    "AliasCycleError",
    "EDITABLE_ITEM_FIELDS",
    "FolderRecord",
    "IMMUTABLE_ITEM_FIELDS",
    "ImmutableFieldError",
    "MergeResult",
    "TagGroupRecord",
    "TagRecord",
    "TaxonomyError",
    "TaxonomyNotFoundError",
    "_all_folder_rows",
    "_apply_item_state",
    "_current_folder_ids",
    "_current_tag_entries",
    "_fetch_folder",
    "_fetch_item",
    "_fetch_tag",
    "_folder_record",
    "_is_empty_text",
    "_meta_path",
    "_optional_text",
    "_read_meta",
    "_registry",
    "_registry_folder",
    "_registry_tag",
    "_save_registry",
    "_tag_by_name",
    "_tag_entry",
    "_validate_folder_name",
    "_validate_name",
    "subtree_folder_ids",
]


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
    """Persist library.json atomically (registry is Folder/Tag truth).

    Leaf lock: the write itself runs under the registry flock. Callers
    doing load-mutate-save should prefer `store.mutate_registry` so the
    load is inside the lock too; this locked save remains the guard for
    any direct caller.
    """
    with registry_lock(Path(library)):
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


def _item_db_seq(engine: Engine, item_id: str) -> int:
    """Current projection meta_seq for an Item (read inside the item lock)."""
    with engine.connect() as conn:
        seq = conn.execute(select(items.c.meta_seq).where(items.c.id == item_id)).scalar()
    return int(seq or 0)


def _apply_item_state(
    library: Path,
    engine: Engine,
    item_id: str,
    *,
    scalar_values: Mapping[str, Any] | None = None,
    folder_ids: Sequence[str] | None = None,
    tag_entries: Sequence[Mapping[str, Any]] | None = None,
    provenance: Sequence[Mapping[str, Any]] | None = None,
    mutate: Callable[[dict, Connection], Mapping[str, Any] | bool | None] | None = None,
    action: str | None = None,
    actor: str | None = None,
    batch_id: str | None = None,
    payload: Mapping[str, Any] | None = None,
) -> dict:
    """Write one Item's meta.json (truth) first, then its DB projection.

    The item lock is owned here (via `mutate_item_meta_first`): the meta
    is re-read fresh inside the lock, `mutate(meta, conn)` runs against
    that fresh meta (union/fill closures re-read DB memberships there),
    explicit sets apply on top, referenced Folder/Tag ids are
    re-validated against the DB inside the closure (a concurrent
    delete raises TaxonomyNotFoundError before anything is written),
    seq bumps to max(disk, DB) + 1, meta lands, then the projection
    (scalars + meta_seq, membership replaces, event) commits.

    `mutate` returns DB scalar values to project, or False to abort the
    write entirely (idempotent no-ops). Special returned keys (popped,
    never projected as columns): `_replace_folders` / `_replace_tags`
    ask for membership replacement from the mutated meta, `_payload`
    merges into the event payload.
    """
    library = Path(library)
    with engine.connect() as conn:
        row = _fetch_item(conn, item_id)
    item_dir = _meta_path(library, row).parent
    holder: dict[str, Any] = {"values": {}, "payload": {}, "folders": False, "tags": False}

    def _mutate(meta: dict) -> bool:
        """Fresh-meta closure: user mutate, explicit sets, id re-validation."""
        if "id" not in meta:
            raise TaxonomyError(f"meta.json missing for item {item_id}")
        values: dict[str, Any] = {}
        with engine.connect() as conn:
            if mutate is not None:
                extra = mutate(meta, conn)
                if extra is False:
                    return False
                extra_map: Mapping[str, Any] = extra if isinstance(extra, Mapping) else {}
                for key, val in extra_map.items():
                    if key == "_replace_folders":
                        holder["folders"] = bool(val)
                    elif key == "_replace_tags":
                        holder["tags"] = bool(val)
                    elif key == "_payload":
                        holder["payload"] = dict(val or {})
                    else:
                        values[key] = val
            if scalar_values:
                meta.update(scalar_values)
                values.update(scalar_values)
            if folder_ids is not None:
                for fid in folder_ids:
                    _fetch_folder(conn, str(fid))
                meta["folder_ids"] = [str(f) for f in folder_ids]
                values["folder_ids"] = [str(f) for f in folder_ids]
                holder["folders"] = True
            elif holder["folders"]:
                for fid in meta.get("folder_ids", []):
                    _fetch_folder(conn, str(fid))
            if tag_entries is not None:
                for entry in tag_entries:
                    _fetch_tag(conn, str(entry["tag_id"]))
                meta["tags"] = [dict(e) for e in tag_entries]
                holder["tags"] = True
            elif holder["tags"]:
                for entry in meta.get("tags", []):
                    _fetch_tag(conn, str(entry["tag_id"]))
            if provenance is not None:
                meta["provenance"] = [dict(p) for p in provenance]
                values["provenance"] = [dict(p) for p in provenance]
        holder["values"] = values
        return True

    def _project(meta: dict) -> None:
        """DB projection transaction, run after meta.json lands (S5)."""
        values: dict[str, Any] = {**holder["values"], "meta_seq": int(meta["meta_seq"])}
        if holder["folders"]:
            values["folder_ids"] = list(meta.get("folder_ids", []))
        with engine.begin() as conn:
            conn.execute(update(items).where(items.c.id == item_id).values(**values))
            if holder["folders"]:
                conn.execute(delete(item_folders).where(item_folders.c.item_id == item_id))
                for fid in meta.get("folder_ids", []):
                    conn.execute(
                        pg_insert(item_folders)
                        .values(item_id=item_id, folder_id=str(fid))
                        .on_conflict_do_nothing()
                    )
            if holder["tags"]:
                conn.execute(delete(item_tags_table).where(item_tags_table.c.item_id == item_id))
                for entry in meta.get("tags", []):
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
                        payload={**dict(payload or {}), **holder["payload"]},
                    )
                )

    mutate_item_meta_first(
        item_dir,
        _mutate,
        _project,
        library=library,
        db_seq=lambda: _item_db_seq(engine, item_id),
    )
    with engine.connect() as conn:
        return _fetch_item(conn, item_id)
