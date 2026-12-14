"""Service-layer taxonomy seam: real Postgres + temp library FS (see conftest).

Covers nested Folder CRUD + M2M membership/subtree listing, TagAlias
transitive rewrite-on-write, canonical rename propagation, tag groups,
editable-metadata guards, and duplicate-merge rules (direct + via ingest).
"""

import json
import struct
from pathlib import Path

import pytest
from sqlalchemy import Engine, insert, select, text

from nagame.ingest import execute_import, rebuild_index, verify_library
from nagame.store import new_ulid
from nagame.tables import folders, item_folders, items, tag_aliases, tags
from nagame.taxonomy import (
    AliasCycleError,
    ImmutableFieldError,
    TaxonomyError,
    add_item_tags,
    add_item_to_folder,
    add_tag_to_group,
    create_folder,
    create_tag,
    create_tag_alias,
    create_tag_group,
    delete_folder,
    get_item,
    list_folder_item_ids,
    list_group_tags,
    list_item_folders,
    list_item_tags,
    merge_duplicate,
    move_folder,
    remove_item_from_folder,
    remove_tag_from_group,
    rename_folder,
    rename_tag,
    rename_title,
    resolve_tag_term,
    set_favorite,
    set_item_tags,
    set_notes,
    set_source_url,
    toggle_favorite,
    update_item_metadata,
)


def png_bytes(width: int = 3, height: int = 5) -> bytes:
    """Minimal PNG: signature + IHDR chunk declaring width/height."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", len(ihdr))
        + b"IHDR"
        + ihdr
        + b"\x00\x00\x00\x00"
        + b"\x00" * 16
    )


@pytest.fixture(autouse=True)
def clean_db(migrated_engine: Engine) -> None:
    """Truncate projection tables between service tests."""
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE item_tags, item_folders, item_ai_state, embeddings, "
                "item_text, tag_group_members, jobs, events, items, folders, "
                "tags, tag_aliases, tag_groups, models RESTART IDENTITY CASCADE"
            )
        )


def import_one(
    engine: Engine, library_path: Path, tmp_path: Path, name: str = "x", folder: str = "a"
) -> str:
    """Import one PNG under a folder; return its Item id."""
    src = tmp_path / f"src-{name}"
    (src / folder).mkdir(parents=True)
    (src / folder / f"{name}.png").write_bytes(png_bytes())
    result = execute_import(src, library=library_path, engine=engine, batch_id=f"b-{name}")
    assert result.errors == []
    with engine.connect() as conn:
        row = conn.execute(select(items.c.id)).scalars().first()
    assert row is not None
    return str(row)


def meta_of(library_path: Path, engine: Engine, item_id: str) -> dict:
    """meta.json (filesystem truth) for an Item."""
    with engine.connect() as conn:
        sha = conn.execute(select(items.c.sha256).where(items.c.id == item_id)).scalar_one()
    return json.loads((library_path / "items" / sha[:2] / item_id / "meta.json").read_text())


def tag_names_in_meta(meta: dict) -> list[str]:
    """Canonical tag names carried by a meta.json tags list (names only)."""
    return sorted(e["name"] if isinstance(e, dict) else str(e) for e in meta.get("tags", []))


def registry(library_path: Path) -> dict:
    """library.json registry (filesystem truth)."""
    return json.loads((library_path / "library.json").read_text())


# --- Folders: tree CRUD, M2M membership, subtree listing --------------------


def test_folder_tree_crud_membership_and_subtree_listing(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    item_id = import_one(migrated_engine, library_path, tmp_path)
    projects = create_folder(library_path, migrated_engine, "Projects")
    y2024 = create_folder(library_path, migrated_engine, "2024", parent_id=projects.id)
    create_folder(library_path, migrated_engine, "Q1", parent_id=y2024.id)
    assert y2024.path == "Projects/2024"

    with pytest.raises(TaxonomyError):
        create_folder(library_path, migrated_engine, "2024", parent_id=projects.id)

    # Item lives only in the leaf; subtree queries find it via the tree.
    add_item_to_folder(library_path, migrated_engine, item_id, y2024.id)
    assert list_folder_item_ids(migrated_engine, projects.id) == []
    assert list_folder_item_ids(migrated_engine, projects.id, include_subfolders=True) == [item_id]
    assert {f.path for f in list_item_folders(migrated_engine, item_id)} == {"a", "Projects/2024"}

    # Rename + move rewrite descendant paths in DB, registry and meta copies.
    renamed = rename_folder(library_path, migrated_engine, projects.id, "Work")
    assert renamed.path == "Work"
    assert {f["path"] for f in registry(library_path)["folders"]} >= {
        "Work",
        "Work/2024",
        "Work/2024/Q1",
    }
    # Renaming a nested Folder keeps its parent prefix (descendants follow).
    nested = rename_folder(library_path, migrated_engine, y2024.id, "FY24")
    assert nested.path == "Work/FY24"
    assert {f["path"] for f in registry(library_path)["folders"]} >= {
        "Work/FY24",
        "Work/FY24/Q1",
    }
    with pytest.raises(TaxonomyError):  # cannot move a Folder into its own subtree
        move_folder(library_path, migrated_engine, projects.id, y2024.id)
    moved = move_folder(library_path, migrated_engine, y2024.id, None)
    assert moved.path == "FY24"
    assert {f.path for f in list_item_folders(migrated_engine, item_id)} == {"a", "FY24"}

    remove_item_from_folder(library_path, migrated_engine, item_id, y2024.id)
    assert {f.path for f in list_item_folders(migrated_engine, item_id)} == {"a"}
    assert y2024.id not in meta_of(library_path, migrated_engine, item_id)["folder_ids"]

    with pytest.raises(TaxonomyError):  # non-empty (has child Q1) Folder is not deletable
        delete_folder(library_path, migrated_engine, y2024.id)
    assert verify_library(library_path, engine=migrated_engine).ok is True


# --- Tags + TagAliases: rewrite-on-write ------------------------------------


def test_tag_alias_write_stores_only_canonical(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    item_id = import_one(migrated_engine, library_path, tmp_path)
    create_tag(library_path, migrated_engine, "wallpaper")
    create_tag_alias(library_path, migrated_engine, "wallpapers", "wallpaper")

    set_item_tags(library_path, migrated_engine, item_id, ["wallpapers", "wallpapers"])
    add_item_tags(library_path, migrated_engine, item_id, ["wallpaper"])

    assert list_item_tags(migrated_engine, item_id) == ["wallpaper"]
    meta = meta_of(library_path, migrated_engine, item_id)
    assert tag_names_in_meta(meta) == ["wallpaper"]
    # term_at_write records the alias term used at write; storage is canonical.
    with migrated_engine.connect() as conn:
        got = conn.execute(
            text(
                "SELECT t.name, it.term_at_write FROM item_tags it JOIN tags t ON t.id = it.tag_id"
            )
        ).all()
    assert got == [("wallpaper", "wallpapers")]
    assert resolve_tag_term(migrated_engine, "wallpapers") == "wallpaper"
    assert verify_library(library_path, engine=migrated_engine).ok is True


def test_tag_alias_chains_resolve_transitively_and_rewrite_existing(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    one = import_one(migrated_engine, library_path, tmp_path, name="one")
    two_src = tmp_path / "src-two"
    (two_src / "a").mkdir(parents=True)
    (two_src / "a" / "two.png").write_bytes(png_bytes(9, 9))
    execute_import(two_src, library=library_path, engine=migrated_engine, batch_id="b-two")
    with migrated_engine.connect() as conn:
        ids = list(conn.execute(select(items.c.id).order_by(items.c.submitted_filename)).scalars())
    other = str(ids[1])

    for name in ("background", "wallpaper", "wallpapers"):
        create_tag(library_path, migrated_engine, name)
    set_item_tags(library_path, migrated_engine, one, ["wallpapers"])
    set_item_tags(library_path, migrated_engine, other, ["wallpaper"])

    # Aliasing a live tag merges it: existing Items rewrite to the canonical.
    create_tag_alias(library_path, migrated_engine, "wallpapers", "wallpaper")
    assert list_item_tags(migrated_engine, one) == ["wallpaper"]
    assert tag_names_in_meta(meta_of(library_path, migrated_engine, one)) == ["wallpaper"]

    # Second hop: wallpapers -> wallpaper -> background, resolved transitively.
    create_tag_alias(library_path, migrated_engine, "wallpaper", "background")
    assert resolve_tag_term(migrated_engine, "wallpapers") == "background"
    assert resolve_tag_term(migrated_engine, "wallpaper") == "background"
    assert list_item_tags(migrated_engine, one) == ["background"]
    assert list_item_tags(migrated_engine, other) == ["background"]
    assert tag_names_in_meta(meta_of(library_path, migrated_engine, other)) == ["background"]

    # Writing via the deepest alias still stores only the canonical term.
    set_item_tags(library_path, migrated_engine, one, ["wallpapers"])
    assert list_item_tags(migrated_engine, one) == ["background"]
    assert verify_library(library_path, engine=migrated_engine).ok is True


def test_tag_alias_cycle_is_rejected_on_resolve(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    import_one(migrated_engine, library_path, tmp_path)
    one = create_tag(library_path, migrated_engine, "one")
    two = create_tag(library_path, migrated_engine, "two")
    with migrated_engine.begin() as conn:  # legacy/corrupt chain a1 -> one -> two -> one
        conn.execute(insert(tag_aliases).values(alias="a1", canonical_tag_id=one.id))
        conn.execute(insert(tag_aliases).values(alias="one", canonical_tag_id=two.id))
        conn.execute(insert(tag_aliases).values(alias="two", canonical_tag_id=one.id))
    with pytest.raises(AliasCycleError):
        resolve_tag_term(migrated_engine, "a1")


def test_canonical_tag_rename_propagates_everywhere(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    item_id = import_one(migrated_engine, library_path, tmp_path)
    tag = create_tag(library_path, migrated_engine, "wallpaper")
    create_tag_alias(library_path, migrated_engine, "wallpapers", "wallpaper")
    set_item_tags(library_path, migrated_engine, item_id, ["wallpapers"])

    rename_tag(library_path, migrated_engine, tag.id, "background")

    assert resolve_tag_term(migrated_engine, "wallpapers") == "background"
    assert list_item_tags(migrated_engine, item_id) == ["background"]
    assert tag_names_in_meta(meta_of(library_path, migrated_engine, item_id)) == ["background"]
    reg_tags = {t["name"]: t for t in registry(library_path)["tags"]}
    assert "background" in reg_tags and reg_tags["background"]["aliases"] == ["wallpapers"]

    create_tag(library_path, migrated_engine, "other")
    with pytest.raises(TaxonomyError):  # rename onto an existing tag is rejected
        rename_tag(library_path, migrated_engine, tag.id, "other")
    assert verify_library(library_path, engine=migrated_engine).ok is True


def test_tag_groups_membership_follows_aliases_and_renames(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    import_one(migrated_engine, library_path, tmp_path)
    create_tag(library_path, migrated_engine, "wallpaper")
    create_tag_alias(library_path, migrated_engine, "wallpapers", "wallpaper")
    create_tag(library_path, migrated_engine, "nature")
    group = create_tag_group(library_path, migrated_engine, "mood")
    add_tag_to_group(library_path, migrated_engine, group.id, "wallpapers")
    add_tag_to_group(library_path, migrated_engine, group.id, "nature")
    assert list_group_tags(migrated_engine, group.id) == ["nature", "wallpaper"]

    with migrated_engine.connect() as conn:
        wallpaper_id = conn.execute(
            select(tags.c.id).where(tags.c.name == "wallpaper")
        ).scalar_one()
    rename_tag(library_path, migrated_engine, str(wallpaper_id), "background")
    assert list_group_tags(migrated_engine, group.id) == ["background", "nature"]
    reg_groups = {g["name"]: g for g in registry(library_path)["tag_groups"]}
    assert sorted(reg_groups["mood"]["tags"]) == ["background", "nature"]

    remove_tag_from_group(library_path, migrated_engine, group.id, "nature")
    assert list_group_tags(migrated_engine, group.id) == ["background"]


# --- Item metadata: editable set + immutability guards ----------------------


def test_item_metadata_edits_and_guards(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    item_id = import_one(migrated_engine, library_path, tmp_path, name="shot")
    before = get_item(migrated_engine, item_id)
    assert before["title"] == "shot"  # seeded from filename stem
    assert before["submitted_filename"] == "shot.png"

    rename_title(library_path, migrated_engine, item_id, "  Hero Shot  ")
    set_notes(library_path, migrated_engine, item_id, "client pick")
    assert toggle_favorite(library_path, migrated_engine, item_id)["favorite"] is True
    set_favorite(library_path, migrated_engine, item_id, False)
    set_source_url(library_path, migrated_engine, item_id, "https://example.com/a")
    update_item_metadata(library_path, migrated_engine, item_id, {"title": "Final", "notes": "v2"})

    got = get_item(migrated_engine, item_id)
    assert got["title"] == "Final"
    assert got["notes"] == "v2"
    assert got["favorite"] is False
    assert got["source_url"] == "https://example.com/a"
    assert got["submitted_filename"] == "shot.png"  # immutable through every edit
    meta = meta_of(library_path, migrated_engine, item_id)
    assert (meta["title"], meta["notes"], meta["source_url"]) == (
        "Final",
        "v2",
        "https://example.com/a",
    )

    with pytest.raises(TaxonomyError):
        rename_title(library_path, migrated_engine, item_id, "   ")

    rejected = [
        {"sha256": "0" * 64},
        {"width": 999},
        {"height": 999},
        {"size_bytes": 999},
        {"duration_ms": 5},
        {"ext": "gif"},
        {"mime": "image/gif"},
        {"submitted_filename": "other.png"},
        {"provenance": []},
        {"media": {"exif": {}}},
        {"created_at": "2020-01-01T00:00:00Z"},
        {"imported_at": "2020-01-01T00:00:00Z"},
        {"taken_at": "2020-01-01T00:00:00Z"},
        {"id": new_ulid()},
    ]
    for payload in rejected:
        with pytest.raises(ImmutableFieldError):
            update_item_metadata(library_path, migrated_engine, item_id, payload)
    after = get_item(migrated_engine, item_id)
    assert {k: after[k] for k in ("title", "notes", "source_url", "sha256", "width")} == {
        k: before[k] if k == "sha256" or k == "width" else after[k]
        for k in ("title", "notes", "source_url", "sha256", "width")
    }
    assert after["title"] == "Final" and after["notes"] == "v2"
    assert verify_library(library_path, engine=migrated_engine).ok is True


# --- Duplicate merge: direct service matrix + ingest wiring -----------------


def test_merge_duplicate_unions_and_fills_only_empty(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    item_id = import_one(migrated_engine, library_path, tmp_path)
    create_tag(library_path, migrated_engine, "wallpaper")
    create_tag_alias(library_path, migrated_engine, "wallpapers", "wallpaper")
    set_item_tags(library_path, migrated_engine, item_id, ["artist-pick"])
    folder_b = create_folder(library_path, migrated_engine, "B")
    folder_c = create_folder(library_path, migrated_engine, "C")
    first_folders = {f.path for f in list_item_folders(migrated_engine, item_id)}

    result = merge_duplicate(
        library_path,
        migrated_engine,
        item_id,
        provenance_entry={"origin_path": "/drop/b/x.png", "batch_id": "m1"},
        folder_ids=[folder_b.id],
        tag_terms=["wallpapers"],
        notes="filled notes",
        source_url="https://example.com/first",
    )
    assert set(result.filled_fields) == {"notes", "source_url"}
    got = get_item(migrated_engine, item_id)
    assert got["notes"] == "filled notes" and got["source_url"] == "https://example.com/first"
    assert {f.path for f in list_item_folders(migrated_engine, item_id)} == first_folders | {"B"}
    assert list_item_tags(migrated_engine, item_id) == ["artist-pick", "wallpaper"]
    assert len(got["provenance"]) == 2

    result2 = merge_duplicate(
        library_path,
        migrated_engine,
        item_id,
        provenance_entry={"origin_path": "/drop/c/x.png", "batch_id": "m2"},
        folder_ids=[folder_c.id],
        tag_terms=["nature"],
        notes="must not overwrite",
        source_url="https://example.com/second",
    )
    assert result2.filled_fields == ()
    got2 = get_item(migrated_engine, item_id)
    assert got2["notes"] == "filled notes"
    assert got2["source_url"] == "https://example.com/first"
    assert {f.path for f in list_item_folders(migrated_engine, item_id)} == first_folders | {
        "B",
        "C",
    }
    assert list_item_tags(migrated_engine, item_id) == ["artist-pick", "nature", "wallpaper"]
    assert len(got2["provenance"]) == 3  # provenance appends every time
    assert tag_names_in_meta(meta_of(library_path, migrated_engine, item_id)) == [
        "artist-pick",
        "nature",
        "wallpaper",
    ]
    assert verify_library(library_path, engine=migrated_engine).ok is True


def test_ingest_duplicate_readd_merges_drop_context(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    create_tag(library_path, migrated_engine, "wallpaper")
    create_tag_alias(library_path, migrated_engine, "wallpapers", "wallpaper")

    def drop(dirname: str, **kw: object) -> Path:
        src = tmp_path / dirname
        (src / dirname).mkdir(parents=True)
        (src / dirname / "x.png").write_bytes(png_bytes(4, 4))
        execute_import(
            src,
            library=library_path,
            engine=migrated_engine,
            batch_id=f"drop-{dirname}",
            **kw,  # type: ignore[arg-type]
        )
        return src

    drop("one", tags=["wallpapers"], notes=None, source_url=None)
    with migrated_engine.connect() as conn:
        item_id = str(conn.execute(select(items.c.id)).scalar_one())
    assert list_item_tags(migrated_engine, item_id) == ["wallpaper"]  # new Item gets drop tags

    drop("two", tags=["nature"], notes="from two", source_url="https://example.com/two")
    got = get_item(migrated_engine, item_id)
    assert got["notes"] == "from two"  # empty fields filled from drop context
    assert got["source_url"] == "https://example.com/two"
    assert list_item_tags(migrated_engine, item_id) == ["nature", "wallpaper"]
    assert {f.path for f in list_item_folders(migrated_engine, item_id)} == {"one", "two"}
    assert len(got["provenance"]) == 2

    drop("three", tags=["extra"], notes="nope", source_url="https://example.com/three")
    got3 = get_item(migrated_engine, item_id)
    assert got3["notes"] == "from two"  # non-empty never overwritten
    assert got3["source_url"] == "https://example.com/two"
    assert list_item_tags(migrated_engine, item_id) == ["extra", "nature", "wallpaper"]
    assert {f.path for f in list_item_folders(migrated_engine, item_id)} == {
        "one",
        "three",
        "two",
    }
    assert len(got3["provenance"]) == 3
    assert verify_library(library_path, engine=migrated_engine).ok is True


def test_rebuild_preserves_taxonomy_after_service_ops(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    item_id = import_one(migrated_engine, library_path, tmp_path)
    parent = create_folder(library_path, migrated_engine, "Work")
    add_item_to_folder(library_path, migrated_engine, item_id, parent.id)
    create_tag(library_path, migrated_engine, "wallpaper")
    create_tag_alias(library_path, migrated_engine, "wallpapers", "wallpaper")
    set_item_tags(library_path, migrated_engine, item_id, ["wallpapers"])
    group = create_tag_group(library_path, migrated_engine, "mood")
    add_tag_to_group(library_path, migrated_engine, group.id, "wallpaper")
    rename_title(library_path, migrated_engine, item_id, "Renamed")

    result = rebuild_index(library_path, engine=migrated_engine)
    assert result.errors == []
    got = get_item(migrated_engine, item_id)
    assert got["title"] == "Renamed"
    assert list_item_tags(migrated_engine, item_id) == ["wallpaper"]
    assert resolve_tag_term(migrated_engine, "wallpapers") == "wallpaper"
    assert list_group_tags(migrated_engine, group.id) == ["wallpaper"]
    assert {f.path for f in list_item_folders(migrated_engine, item_id)} == {"Work", "a"}
    with migrated_engine.connect() as conn:
        assert conn.execute(select(folders.c.path).where(folders.c.path == "Work")).first()
        assert conn.execute(select(item_folders.c.item_id)).scalars().all()
    assert verify_library(library_path, engine=migrated_engine).ok is True
