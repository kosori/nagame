"""Item metadata + duplicate merge service (S3 split of taxonomy.py)."""

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, insert, select

from nagame._taxonomy_core import (
    EDITABLE_ITEM_FIELDS,
    ImmutableFieldError,
    MergeResult,
    TaxonomyError,
    _apply_item_state,
    _current_folder_ids,
    _current_tag_entries,
    _fetch_folder,
    _fetch_item,
    _is_empty_text,
    _optional_text,
    _validate_name,
)
from nagame._taxonomy_tags import resolve_or_create_tag_entries
from nagame.store import (
    new_ulid,
)
from nagame.tables import (
    events,
    item_folders,
    tags,
)
from nagame.tables import item_tags as item_tags_table

__all__ = [
    "_validate_title",
    "get_item",
    "merge_duplicate",
    "record_bulk_batch",
    "rename_title",
    "set_favorite",
    "set_notes",
    "set_source_url",
    "toggle_favorite",
    "update_item_metadata",
]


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
    """Flip the binary Favorite flag; returns the updated Item.

    The flip reads the fresh meta inside the item lock, so concurrent
    toggles/edits never stale-clobber each other.
    """

    def _flip(meta: dict, _conn: object) -> dict:
        """Invert Favorite on the fresh meta and return the scalar to project."""
        flipped = not bool(meta.get("favorite", False))
        meta["favorite"] = flipped
        return {"favorite": flipped}

    _apply_item_state(
        library,
        engine,
        item_id,
        mutate=_flip,
        action="item.metadata_updated",
        actor=actor,
        payload={"fields": ["favorite"]},
    )
    return get_item(engine, item_id)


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
        _fetch_item(conn, item_id)

    # Resolve/create drop-context Folders/tags BEFORE the item lock (the
    # registry-touching work is released); the union itself happens
    # inside the item-lock closure against fresh meta+DB state.
    wanted_folders: list[str] = []
    with engine.connect() as conn:
        for fid in folder_ids:
            _fetch_folder(conn, str(fid))
            if str(fid) not in wanted_folders:
                wanted_folders.append(str(fid))
    additions = resolve_or_create_tag_entries(
        library, engine, tag_terms, source=source, actor=actor
    )
    outcome: dict[str, Any] = {"folders": [], "tags": [], "filled": []}

    def _union(meta: dict, conn: object) -> dict:
        """Union memberships, fill empty fields, append provenance (in-lock)."""
        current_folders = _current_folder_ids(conn, item_id, meta)  # type: ignore[arg-type]
        added_folders = [f for f in wanted_folders if f not in current_folders]
        meta["folder_ids"] = [*current_folders, *added_folders]
        current_entries = _current_tag_entries(conn, item_id)  # type: ignore[arg-type]
        have_tags = {str(e["tag_id"]) for e in current_entries}
        added_entries = [e for e in additions if e["tag_id"] not in have_tags]
        meta["tags"] = sorted([*current_entries, *added_entries], key=lambda e: str(e["name"]))
        values: dict[str, Any] = {}
        filled: list[str] = []
        if _is_empty_text(meta.get("notes")) and not _is_empty_text(notes):
            meta["notes"] = notes
            values["notes"] = notes
            filled.append("notes")
        if _is_empty_text(meta.get("source_url")) and not _is_empty_text(source_url):
            meta["source_url"] = source_url
            values["source_url"] = source_url
            filled.append("source_url")
        provenance = [*(meta.get("provenance") or []), dict(provenance_entry)]
        meta["provenance"] = provenance
        values["provenance"] = provenance
        outcome["folders"] = added_folders
        outcome["tags"] = [str(e["name"]) for e in added_entries]
        outcome["filled"] = filled
        return {
            **values,
            "_replace_folders": True,
            "_replace_tags": True,
            "_payload": {
                "added_folder_ids": added_folders,
                "added_tags": outcome["tags"],
                "filled_fields": filled,
            },
        }

    _apply_item_state(
        library,
        engine,
        item_id,
        mutate=_union,
        action="item.duplicate_imported",
        actor=actor,
        batch_id=batch_id,
        payload={"origin_path": provenance_entry.get("origin_path")},
    )
    return MergeResult(
        item_id=item_id,
        added_folder_ids=tuple(outcome["folders"]),
        added_tags=tuple(outcome["tags"]),
        filled_fields=tuple(outcome["filled"]),
    )
