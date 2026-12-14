"""Tag groups service (S3 split of taxonomy.py; re-exported by nagame.taxonomy)."""

from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import Engine, delete, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from nagame._taxonomy_core import (
    TagGroupRecord,
    TaxonomyError,
    TaxonomyNotFoundError,
    _validate_name,
)
from nagame._taxonomy_tags import _resolve_tag_id_conn, create_tag
from nagame.store import (
    mutate_registry,
    new_ulid,
)
from nagame.tables import (
    tag_group_members,
    tag_groups,
    tags,
)

__all__ = [
    "_fetch_group",
    "_group_tags_conn",
    "_sync_registry_group_tags",
    "add_tag_to_group",
    "create_tag_group",
    "delete_tag_group",
    "get_tag_group",
    "list_group_tags",
    "list_tag_groups",
    "remove_tag_from_group",
    "rename_tag_group",
]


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

    def _create(registry: dict) -> None:
        """Append the group entry (in-lock); name clash raises before save."""
        if any(str(g.get("name")) == clean for g in registry["tag_groups"]):
            raise TaxonomyError(f"tag group already exists: {clean}")
        registry["tag_groups"].append({"id": group_id, "name": clean, "tags": []})

    mutate_registry(library, _create)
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

    def _rename(registry: dict) -> None:
        """Rename the group entry in the registry (in-lock)."""
        for entry in registry["tag_groups"]:
            if str(entry.get("id")) == group_id:
                entry["name"] = clean

    mutate_registry(library, _rename)
    with engine.begin() as conn:
        conn.execute(update(tag_groups).where(tag_groups.c.id == group_id).values(name=clean))
    return get_tag_group(engine, group_id)


def delete_tag_group(library: Path, engine: Engine, group_id: str) -> None:
    """Delete a tag group (member tags themselves are unaffected)."""
    library = Path(library)
    with engine.connect() as conn:
        _fetch_group(conn, group_id)

    def _drop(registry: dict) -> None:
        """Remove the group entry from the registry (in-lock)."""
        registry["tag_groups"] = [g for g in registry["tag_groups"] if str(g.get("id")) != group_id]

    mutate_registry(library, _drop)
    with engine.begin() as conn:
        conn.execute(delete(tag_groups).where(tag_groups.c.id == group_id))


def _sync_registry_group_tags(library: Path, group_id: str, names: Sequence[str]) -> None:
    """Rewrite one group's registry tag list from canonical DB state."""

    def _sync(registry: dict) -> None:
        """Rewrite the group's registry tag list (in-lock)."""
        for entry in registry["tag_groups"]:
            if str(entry.get("id")) == group_id:
                entry["tags"] = sorted(set(names))

    mutate_registry(library, _sync)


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
