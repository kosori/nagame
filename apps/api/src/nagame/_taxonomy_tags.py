"""Tags & TagAliases service (S3 split; owns canonical alias-chain resolution, S4)."""

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, delete, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from nagame._taxonomy_core import (
    AliasConflictError,
    AliasCycleError,
    TagRecord,
    TaxonomyError,
    _apply_item_state,
    _current_tag_entries,
    _fetch_item,
    _fetch_tag,
    _registry_tag,
    _tag_by_name,
    _tag_entry,
    _validate_name,
)
from nagame.store import (
    mutate_registry,
    new_ulid,
)
from nagame.tables import (
    events,
    tag_aliases,
    tag_group_members,
    tags,
)
from nagame.tables import item_tags as item_tags_table

__all__ = [
    "_ensure_registry_tag",
    "_items_with_tag",
    "_merge_tag_into",
    "_resolve_name_conn",
    "_resolve_tag_id_conn",
    "_tag_record",
    "add_item_tags",
    "create_tag",
    "create_tag_alias",
    "delete_tag",
    "get_tag",
    "list_item_tags",
    "list_tags",
    "remove_item_tags",
    "rename_tag",
    "resolve_or_create_tag_entries",
    "resolve_tag_id",
    "resolve_tag_id_conn",
    "resolve_tag_term",
    "resolve_tag_term_conn",
    "set_item_tags",
]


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
    with engine.connect() as conn:
        aliases = [
            str(v)
            for v in conn.execute(
                select(tag_aliases.c.alias).where(tag_aliases.c.canonical_tag_id == str(row["id"]))
            ).scalars()
        ]

    def _add(registry: dict) -> None:
        """Append the tag row when absent (under the registry lock)."""
        if _registry_tag(registry, str(row["id"])) is None:
            registry["tags"].append(
                {"id": str(row["id"]), "name": str(row["name"]), "aliases": sorted(aliases)}
            )

    mutate_registry(library, _add)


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
    holder: dict[str, object] = {}

    def _create(registry: dict) -> None:
        """Adopt a registry-ahead entry or append a new tag row (in-lock)."""
        for entry in registry["tags"]:
            if str(entry.get("name")) == canonical:  # registry ahead of DB (crash window)
                holder["tag_id"] = str(entry["id"])
                holder["existed"] = True
                return
        tag_id = new_ulid()
        registry["tags"].append({"id": tag_id, "name": canonical, "aliases": []})
        holder["tag_id"] = tag_id
        holder["existed"] = False

    mutate_registry(library, _create)
    tag_id = str(holder["tag_id"])
    if holder["existed"]:
        try:
            with engine.begin() as conn:
                conn.execute(insert(tags).values(id=tag_id, name=canonical))
        except IntegrityError:
            pass
        with engine.connect() as conn:
            return _tag_record(conn, _fetch_tag(conn, tag_id))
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

    def _rename(registry: dict) -> None:
        """Rename the tag + group references in the registry (in-lock)."""
        entry = _registry_tag(registry, tag_id)
        if entry is not None:
            entry["name"] = clean
        for group in registry["tag_groups"]:
            names = [clean if n == old_name else n for n in group.get("tags", [])]
            group["tags"] = sorted(set(names))

    mutate_registry(library, _rename)
    for item_id in _items_with_tag(engine, tag_id):

        def _rewrite(meta: dict, conn: Connection, _tid: str = tag_id) -> dict:
            """Rename this tag in the fresh entries (in-lock; missing tag = typed 404)."""
            _fetch_tag(conn, _tid)
            entries = _current_tag_entries(conn, meta["id"])
            meta["tags"] = [
                {**e, "name": clean} if str(e["tag_id"]) == _tid else e for e in entries
            ]
            return {"_replace_tags": True}

        _apply_item_state(library, engine, item_id, mutate=_rewrite)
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

        def _strip(meta: dict, conn: Connection, _tid: str = tag_id) -> dict:
            """Drop this tag from the fresh entries (in-lock closure)."""
            entries = _current_tag_entries(conn, meta["id"])
            meta["tags"] = [e for e in entries if str(e["tag_id"]) != _tid]
            return {"_replace_tags": True}

        _apply_item_state(library, engine, item_id, mutate=_strip)

    def _remove(registry: dict) -> None:
        """Drop the tag + group references from the registry (in-lock)."""
        registry["tags"] = [t for t in registry["tags"] if str(t.get("id")) != tag_id]
        for group in registry["tag_groups"]:
            group["tags"] = [n for n in group.get("tags", []) if n != name]

    mutate_registry(library, _remove)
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

        def _merge(meta: dict, conn: Connection, _old: str = old_id, _new: str = new_id) -> dict:
            """Retarget the old tag to the canonical one in fresh entries."""
            entries = _current_tag_entries(conn, meta["id"])
            has_new = any(str(e["tag_id"]) == _new for e in entries)
            rewritten: list[dict] = []
            for e in entries:
                if str(e["tag_id"]) == _old:
                    if not has_new:
                        rewritten.append({**e, "tag_id": _new, "name": new_name})
                else:
                    rewritten.append(e)
            meta["tags"] = rewritten
            return {"_replace_tags": True}

        _apply_item_state(library, engine, item_id, mutate=_merge)

    def _merge_registry(registry: dict) -> None:
        """Fold old aliases into the canonical entry; drop old tag (in-lock)."""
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

    mutate_registry(library, _merge_registry)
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

    def _alias(registry: dict) -> None:
        """Record the alias on the canonical registry entry (in-lock)."""
        entry = _registry_tag(registry, canonical_record.id)
        if entry is not None and alias_name not in entry.get("aliases", []):
            entry["aliases"] = sorted([*entry.get("aliases", []), alias_name])

    mutate_registry(library, _alias)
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
    """Union tags onto an Item (aliases rewrite to canonical on write).

    Tags resolve/create before the item lock (released); the union
    itself runs inside the lock against fresh DB entries.
    """
    additions = resolve_or_create_tag_entries(library, engine, terms, source=source, actor=actor)

    def _union(meta: dict, conn: Connection) -> dict:
        """Union the resolved additions onto the fresh tag entries."""
        current = _current_tag_entries(conn, meta["id"])
        have = {str(e["tag_id"]) for e in current}
        added = [e for e in additions if e["tag_id"] not in have]
        merged = sorted([*current, *added], key=lambda e: str(e["name"]))
        meta["tags"] = merged
        return {"_replace_tags": True, "_payload": {"added": [e["name"] for e in added]}}

    _apply_item_state(
        library,
        engine,
        item_id,
        mutate=_union,
        action="item.tags_added",
        actor=actor,
        batch_id=batch_id,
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

    def _remove(meta: dict, conn: Connection) -> dict | bool:
        """Resolve terms and strip matches from the fresh entries (in-lock)."""
        _fetch_item(conn, meta["id"])
        remove_ids: set[str] = set()
        for term in terms:
            resolved = _resolve_tag_id_conn(conn, term)
            if resolved:
                remove_ids.add(resolved)
        current = _current_tag_entries(conn, meta["id"])
        kept = [e for e in current if str(e["tag_id"]) not in remove_ids]
        if len(kept) == len(current):
            return False  # nothing removed: abort write+event (legacy no-op)
        meta["tags"] = kept
        return {"_replace_tags": True}

    _apply_item_state(
        library,
        engine,
        item_id,
        mutate=_remove,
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
