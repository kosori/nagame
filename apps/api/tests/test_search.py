"""Service-layer search seam: AST compile+execute, facets, SmartFolders (#9).

Real Postgres + temp library. Seed rows are direct projection inserts (the
search service reads the projection); the rebuild scenario goes through
ingest+taxonomy so meta.json/library.json truth is exercised end to end.
Facet expectations are hand-computed from the seed below (independent of
the implementation's SQL), pagination stability is walked across a
mid-walk insert+delete, and alias conditions use the taxonomy alias rows.
"""

import struct
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, insert, text

from nagame.ingest import execute_import, rebuild_index
from nagame.search import (
    SearchNotFoundError,
    SearchValidationError,
    SmartFolderNotFoundError,
    UnsupportedFieldError,
    UnsupportedSchemaVersionError,
    create_smart_folder,
    delete_smart_folder,
    facet_counts,
    get_smart_folder,
    list_smart_folders,
    migrate_ast,
    normalize_query,
    parse_query,
    run_smart_folder,
    search_items,
)
from nagame.store import new_ulid
from nagame.tables import folders, item_folders, item_tags, items, tag_aliases, tags
from nagame.taxonomy import create_tag, set_item_tags


def dt(iso: str) -> datetime:
    """Aware UTC datetime from an ISO date prefix."""
    return datetime.fromisoformat(iso).replace(tzinfo=UTC)


@pytest.fixture(autouse=True)
def clean_db(migrated_engine: Engine) -> None:
    """Truncate projection + SmartFolders between search tests."""
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE smart_folders, item_tags, item_folders, item_ai_state, embeddings, "
                "item_text, tag_group_members, jobs, events, items, folders, "
                "tags, tag_aliases, tag_groups, models RESTART IDENTITY CASCADE"
            )
        )


def _item_row(spec: dict) -> dict:
    """One items-table insert row with sane defaults merged from spec."""
    row = {
        "id": new_ulid(),
        "sha256": "",
        "ext": "jpg",
        "mime": "image/jpeg",
        "size_bytes": 1000,
        "title": "Untitled",
        "submitted_filename": "untitled.jpg",
        "filename_mismatch": False,
        "width": None,
        "height": None,
        "duration_ms": None,
        "favorite": False,
        "rating": None,
        "source_url": None,
        "notes": None,
        "provenance": [],
        "media": {"kind": "image", "previewable": True},
        "preview_status": "ready",
        "thumbhash": None,
        "folder_ids": [],
        "created_at": dt("2024-01-01T00:00:00"),
        "imported_at": dt("2024-01-01T00:00:00"),
        "taken_at": None,
        "deleted_at": None,
        "stack_id": None,
    }
    row.update(spec)
    if not row["sha256"]:
        row["sha256"] = (row["id"] * 3)[:64].lower().replace("o", "0")
    return row


@pytest.fixture()
def seeded(migrated_engine: Engine) -> dict[str, str]:
    """Seed folders/tags/items; returns id map. Hand-computed expectations live in tests."""
    engine = migrated_engine
    f_projects = new_ulid()
    f_2024 = new_ulid()
    f_q1 = new_ulid()
    f_archive = new_ulid()
    t_wallpaper = new_ulid()
    t_nature = new_ulid()
    t_urban = new_ulid()
    with engine.begin() as conn:
        for fid, parent, name, path in [
            (f_projects, None, "Projects", "Projects"),
            (f_2024, f_projects, "2024", "Projects/2024"),
            (f_q1, f_2024, "Q1", "Projects/2024/Q1"),
            (f_archive, None, "Archive", "Archive"),
        ]:
            conn.execute(insert(folders).values(id=fid, parent_id=parent, name=name, path=path))
        for tid, name in [
            (t_wallpaper, "wallpaper"),
            (t_nature, "nature"),
            (t_urban, "urban"),
        ]:
            conn.execute(insert(tags).values(id=tid, name=name))
        conn.execute(insert(tag_aliases).values(alias="wallpapers", canonical_tag_id=t_wallpaper))
        specs: dict[str, dict] = {
            "a": {
                "title": "Blue Mountain Wallpaper",
                "submitted_filename": "mountain-blue.jpg",
                "ext": "jpg",
                "mime": "image/jpeg",
                "size_bytes": 2_000_000,
                "width": 1920,
                "height": 1080,
                "favorite": True,
                "media": {"kind": "image", "previewable": True, "camera": "CamX", "iso": 200},
                "provenance": [{"origin_url": "https://example.com/mountain", "origin_path": None}],
                "created_at": dt("2024-01-01T00:00:00"),
                "imported_at": dt("2024-01-01T00:00:00"),
                "taken_at": dt("2023-12-01T00:00:00"),
            },
            "b": {
                "title": "Red Desert",
                "submitted_filename": "desert.png",
                "ext": "png",
                "mime": "image/png",
                "size_bytes": 500_000,
                "width": 800,
                "height": 1200,
                "media": {"kind": "image", "previewable": True, "camera": "CamY"},
                "provenance": [
                    {"origin_url": "https://shots.example.org/desert", "origin_path": None}
                ],
                "created_at": dt("2024-02-01T00:00:00"),
                "imported_at": dt("2024-02-01T00:00:00"),
                "taken_at": dt("2024-01-15T00:00:00"),
            },
            "c": {
                "title": "City Timelapse",
                "submitted_filename": "city.mp4",
                "ext": "mp4",
                "mime": "video/mp4",
                "size_bytes": 9_000_000,
                "width": 1280,
                "height": 720,
                "duration_ms": 60_000,
                "media": {"kind": "video", "previewable": True},
                "provenance": [
                    {"origin_url": "https://vimeo.com/123", "site": "vimeo", "origin_path": None}
                ],
                "created_at": dt("2024-03-01T00:00:00"),
                "imported_at": dt("2024-03-01T00:00:00"),
            },
            "d": {
                "title": "Square Icon",
                "submitted_filename": "icon.svg",
                "ext": "svg",
                "mime": "image/svg+xml",
                "size_bytes": 10_000,
                "width": 512,
                "height": 512,
                "media": {"kind": "image", "previewable": True},
                "provenance": [{"origin_url": None, "origin_path": "drop/icon.svg"}],
                "created_at": dt("2024-04-01T00:00:00"),
                "imported_at": dt("2024-04-01T00:00:00"),
            },
            "e": {
                "title": "Blue Deleted Mountain",
                "submitted_filename": "mountain-gone.jpg",
                "ext": "jpg",
                "mime": "image/jpeg",
                "size_bytes": 2_000_000,
                "width": 1920,
                "height": 1080,
                "deleted_at": dt("2024-06-01T00:00:00"),
                "created_at": dt("2024-01-15T00:00:00"),
                "imported_at": dt("2024-01-15T00:00:00"),
            },
            "f": {
                "title": "Ocean Notes",
                "submitted_filename": "ocean.pdf",
                "ext": "pdf",
                "mime": "application/pdf",
                "size_bytes": 300_000,
                "media": {"kind": "pdf", "previewable": True},
                "provenance": [
                    {"origin_url": "https://example.com/paper.pdf", "origin_path": None}
                ],
                "created_at": dt("2024-05-01T00:00:00"),
                "imported_at": dt("2024-05-01T00:00:00"),
            },
        }
        ids = {k: _item_row(v)["id"] for k, v in specs.items()}
        # Rebuild rows deterministically so ids map matches specs.
        rows = {k: _item_row({**v, "id": ids[k]}) for k, v in specs.items()}
        for row in rows.values():
            conn.execute(insert(items).values(**row))
        memberships = {
            "a": [f_q1],
            "b": [f_2024],
            "c": [f_archive],
            "d": [f_projects],
            "e": [f_q1],
        }
        for key, fids in memberships.items():
            for fid in fids:
                conn.execute(insert(item_folders).values(item_id=ids[key], folder_id=fid))
        tag_map = {
            "a": [t_wallpaper, t_nature],
            "b": [t_nature],
            "c": [t_urban],
            "d": [t_wallpaper, t_urban],
            "e": [t_wallpaper],
            "f": [t_nature],
        }
        for key, tids in tag_map.items():
            for tid in tids:
                conn.execute(
                    insert(item_tags).values(
                        item_id=ids[key], tag_id=tid, source="user", term_at_write="x"
                    )
                )
    return {
        **ids,
        "f_projects": f_projects,
        "f_2024": f_2024,
        "f_q1": f_q1,
        "f_archive": f_archive,
        "t_wallpaper": t_wallpaper,
        "t_nature": t_nature,
        "t_urban": t_urban,
    }


def ids_of(page) -> set[str]:
    """Item id set of a search page."""
    return {str(i["id"]) for i in page.items}


def cond(field: str, op: str, value) -> dict:
    """One Cond dict."""
    return {"field": field, "op": op, "value": value}


def query(all_=None, any_=None, none=None, scope=None) -> dict:
    """One canonical AST dict."""
    return {
        "schema_version": 1,
        "scope": scope or {"kind": "library"},
        "all": all_ or [],
        "any": any_ or [],
        "none": none or [],
    }


# --- AST compile+execute: fields, groups, scope -------------------------------


def test_fields_groups_and_trash_exclusion(migrated_engine: Engine, seeded: dict[str, str]) -> None:
    e = migrated_engine
    a, b, c, d, f = seeded["a"], seeded["b"], seeded["c"], seeded["d"], seeded["f"]

    page = search_items(e, query(all_=[cond("keyword", "contains", "mountain")]))
    assert ids_of(page) == {a}  # trashed e (title contains mountain) excluded
    assert page.total == 1

    assert ids_of(search_items(e, query(all_=[cond("type", "is", "image")]))) == {a, b, d}
    assert ids_of(search_items(e, query(all_=[cond("type", "is", "png")]))) == {b}
    assert ids_of(search_items(e, query(all_=[cond("type", "is", "video")]))) == {c}
    assert ids_of(
        search_items(
            e, query(any_=[cond("shape", "is", "square"), cond("shape", "is", "portrait")])
        )
    ) == {b, d}
    assert ids_of(
        search_items(
            e,
            query(all_=[cond("type", "is", "image")], none=[cond("tags", "any", ["wallpaper"])]),
        )
    ) == {b}
    # Nested group: (w>=1000 OR square) over everything.
    nested = {"any": [cond("dims_w", "gte", 1000), cond("shape", "is", "square")]}
    assert ids_of(search_items(e, query(all_=[nested]))) == {a, c, d}
    assert ids_of(search_items(e, query(all_=[cond("dims_w", "between", [1000, 2000])]))) == {a, c}
    assert ids_of(search_items(e, query(all_=[cond("dims_h", "lte", 800)]))) == {c, d}
    assert ids_of(search_items(e, query(all_=[cond("size", "gte", 1_000_000)]))) == {a, c}
    assert ids_of(
        search_items(e, query(all_=[cond("date_added", "between", ["2024-01-15", "2024-03-15"])]))
    ) == {b, c}
    assert ids_of(search_items(e, query(all_=[cond("date_taken", "gte", "2024-01-01")]))) == {b}
    assert ids_of(search_items(e, query(all_=[cond("duration_ms", "gte", 30_000)]))) == {c}
    assert ids_of(search_items(e, query(all_=[cond("favorite", "is", True)]))) == {a}
    assert ids_of(search_items(e, query(all_=[cond("source_domain", "is", "example.com")]))) == {
        a,
        f,
    }
    assert ids_of(
        search_items(e, query(all_=[cond("media", "eq", {"key": "camera", "value": "CamX"})]))
    ) == {a}
    assert ids_of(search_items(e, query(all_=[cond("title", "contains", "blue")]))) == {a}
    assert ids_of(search_items(e, query(all_=[cond("name", "contains", "desert")]))) == {b}
    # Trgm substring: partial token, not a whole word.
    assert ids_of(search_items(e, query(all_=[cond("keyword", "contains", "ounta")]))) == {a}
    # Keyword alias resolves to canonical tag text.
    assert ids_of(search_items(e, query(all_=[cond("keyword", "contains", "wallpapers")]))) == {
        a,
        d,
    }


def test_folder_conditions_and_subtree_scope(
    migrated_engine: Engine, seeded: dict[str, str]
) -> None:
    e = migrated_engine
    a, b, d = seeded["a"], seeded["b"], seeded["d"]
    assert ids_of(search_items(e, query(all_=[cond("folder", "in", [seeded["f_2024"]])]))) == {b}
    assert ids_of(
        search_items(e, query(all_=[cond("folder", "in_subtree", [seeded["f_projects"]])]))
    ) == {a, b, d}
    scope = {"kind": "subtree", "folder_id": seeded["f_2024"]}
    assert ids_of(search_items(e, query(all_=[cond("type", "is", "image")], scope=scope))) == {a, b}
    with pytest.raises(SearchNotFoundError):
        search_items(e, query(scope={"kind": "subtree", "folder_id": new_ulid()}))


def test_tag_conditions_alias_any_all_lacks(
    migrated_engine: Engine, seeded: dict[str, str]
) -> None:
    e = migrated_engine
    a, b, d = seeded["a"], seeded["b"], seeded["d"]
    assert ids_of(search_items(e, query(all_=[cond("tags", "any", ["wallpapers"])]))) == {a, d}
    assert ids_of(search_items(e, query(all_=[cond("tags", "all", ["wallpaper", "nature"])]))) == {
        a
    }
    assert ids_of(search_items(e, query(all_=[cond("tags", "all", ["wallpapers", "urban"])]))) == {
        d
    }
    assert ids_of(
        search_items(
            e,
            query(all_=[cond("type", "is", "image"), cond("tags", "lacks", ["wallpaper"])]),
        )
    ) == {b}
    # Unknown tag term: any matches nothing, all is unsatisfiable, lacks matches all.
    assert ids_of(search_items(e, query(all_=[cond("tags", "any", ["nosuchtag"])]))) == set()
    assert ids_of(search_items(e, query(all_=[cond("tags", "all", ["nosuchtag"])]))) == set()
    assert search_items(e, query(all_=[cond("tags", "lacks", ["nosuchtag"])])).total == 5


# --- Facets: current-set counts, zero pruning ---------------------------------


def test_facet_counts_prune_zero_and_reflect_filtered_set(
    migrated_engine: Engine, seeded: dict[str, str]
) -> None:
    e = migrated_engine
    facets = facet_counts(e, query(all_=[cond("type", "is", "image")]))
    assert facets["total"] == 3
    # Hand-computed over {a,b,d}: tags wallpaper a,d=2; nature a,b=2; urban d=1.
    assert {t["value"]: t["count"] for t in facets["tags"]} == {
        "wallpaper": 2,
        "nature": 2,
        "urban": 1,
    }
    assert {t["value"]: t["count"] for t in facets["types"]} == {"image": 3}  # video/pdf pruned
    assert {t["value"]: t["count"] for t in facets["extensions"]} == {
        "jpg": 1,
        "png": 1,
        "svg": 1,
    }
    assert {t["value"]: t["count"] for t in facets["shapes"]} == {
        "landscape": 1,
        "portrait": 1,
        "square": 1,
    }
    fav = {t["value"]: t["count"] for t in facets["favorite"]}
    assert fav == {True: 1, False: 2}
    folder_facets = {t["value"]: t["count"] for t in facets["folders"]}
    assert folder_facets == {"Projects": 1, "Projects/2024": 1, "Projects/2024/Q1": 1}
    assert {t["value"]: t["count"] for t in facets["source_domains"]} == {
        "example.com": 1,
        "shots.example.org": 1,
    }
    # Zero-count facet entirely absent when the filtered set has none of it.
    only_wallpaper = facet_counts(e, query(all_=[cond("tags", "any", ["wallpaper"])]))
    assert {t["value"]: t["count"] for t in only_wallpaper["types"]} == {"image": 2}
    assert {t["value"]: t["count"] for t in only_wallpaper["extensions"]} == {
        "jpg": 1,
        "svg": 1,
    }
    assert all(t["count"] > 0 for t in only_wallpaper["tags"])
    # The ext facet chips filter through the existing `ext` cond (#9 compiler).
    assert ids_of(search_items(e, query(all_=[cond("ext", "is", "png")]))) == {seeded["b"]}


# --- Pagination stability ------------------------------------------------------


def test_cursor_pagination_stable_under_insert_delete(
    migrated_engine: Engine, seeded: dict[str, str]
) -> None:
    e = migrated_engine
    walked: list[str] = []
    page = search_items(e, query(), limit=2)
    assert page.total == 5
    walked += [str(i["id"]) for i in page.items]
    assert page.next_cursor
    # Mid-walk: insert a newer item (would shift offset pages) and delete b.
    with e.begin() as conn:
        newer = _item_row(
            {
                "title": "Brand New",
                "submitted_filename": "new.jpg",
                "created_at": dt("2024-06-01T00:00:00"),
                "imported_at": dt("2024-06-01T00:00:00"),
            }
        )
        conn.execute(insert(items).values(**newer))
        conn.execute(text("DELETE FROM items WHERE id = :i"), {"i": seeded["b"]})
    cursor = page.next_cursor
    while cursor:
        page = search_items(e, query(), limit=2, cursor=cursor)
        walked += [str(i["id"]) for i in page.items]
        cursor = page.next_cursor
    # Desc by (created,id): f,d | c,a -- b deleted mid-walk, newer excluded, no dups.
    assert walked == [seeded["f"], seeded["d"], seeded["c"], seeded["a"]]
    assert len(walked) == len(set(walked))

    asc = search_items(e, query(), limit=2, sort="created_asc")
    assert [str(i["id"]) for i in asc.items] == [seeded["a"], seeded["c"]]
    desc_first = search_items(e, query(), limit=2)  # desc cursor (b deleted, newer present)
    assert desc_first.next_cursor
    with pytest.raises(SearchValidationError):  # cursor minted for desc, used for asc
        search_items(e, query(), limit=2, sort="created_asc", cursor=desc_first.next_cursor)
    with pytest.raises(SearchValidationError):
        search_items(e, query(), cursor="not-a-cursor")


# --- AST versioning, normalization, validation, reserved fields ----------------


def test_ast_versioning_normalization_and_reserved_fields(
    migrated_engine: Engine, seeded: dict[str, str]
) -> None:
    raw = query(all_=[cond("tags", "any", ["wallpaper", "nature"]), cond("favorite", "is", True)])
    parsed = parse_query(raw)
    assert parsed.schema_version == 1
    shuffled = query(
        all_=[cond("favorite", "is", True), cond("tags", "any", ["nature", "wallpaper"])]
    )
    assert normalize_query(parse_query(raw)) == normalize_query(parse_query(shuffled))
    assert normalize_query(parse_query(raw))["schema_version"] == 1

    with pytest.raises(UnsupportedSchemaVersionError):
        migrate_ast({**raw, "schema_version": 2})
    with pytest.raises(UnsupportedSchemaVersionError):
        migrate_ast({**raw, "schema_version": 0})
    with pytest.raises(SearchValidationError):
        parse_query({**raw, "schema_version": 99})
    with pytest.raises(SearchValidationError):  # unknown field
        parse_query(query(all_=[cond("bogus", "is", 1)]))
    with pytest.raises(SearchValidationError):  # op not allowed for dims
        parse_query(query(all_=[cond("dims_w", "contains", 3)]))
    with pytest.raises(SearchValidationError):  # subtree needs folder_id
        parse_query(query(scope={"kind": "subtree"}))

    for field, value in [
        ("color", {"lab": [0.5, 0.1, 0.2]}),
        ("semantic", "blue mountain"),
        ("ocr_text", "hello"),
        ("has_text", True),
        ("phash", {"op": "~4"}),
        ("similar:01EXAMPLE", None),
    ]:
        reserved = query(all_=[{"field": field, "op": "is", "value": value}])
        parse_query(reserved)  # parse-validates
        with pytest.raises(UnsupportedFieldError):
            search_items(migrated_engine, reserved)
    # Reserved even inside none.
    with pytest.raises(UnsupportedFieldError):
        search_items(
            migrated_engine,
            query(none=[{"field": "color", "op": "is", "value": {"lab": [0, 0, 0]}}]),
        )


# --- SmartFolders ---------------------------------------------------------------


def test_smart_folder_crud_run_and_registry_sync(
    migrated_engine: Engine, library_path: Path, seeded: dict[str, str]
) -> None:
    e = migrated_engine
    q = query(all_=[cond("tags", "any", ["wallpapers"])])
    record = create_smart_folder(library_path, e, "Blue walls", q)
    assert record.name == "Blue walls"
    assert record.query["schema_version"] == 1
    assert record.cached_count == 2
    assert record.id in {r.id for r in list_smart_folders(e)}
    assert get_smart_folder(e, record.id).name == "Blue walls"

    # Persisted to library.json truth (registry pattern of #4/#6).
    import json

    registry = json.loads((library_path / "library.json").read_text())
    assert [s["id"] for s in registry["smart_folders"]] == [record.id]

    run = run_smart_folder(e, record.id, limit=1)
    assert run.total == 2 and len(run.items) == 1 and run.next_cursor
    run2 = run_smart_folder(e, record.id, limit=1, cursor=run.next_cursor)
    assert {str(run.items[0]["id"]), str(run2.items[0]["id"])} == {seeded["a"], seeded["d"]}

    # Reserved-field SmartFolder creation is refused and leaves no trace.
    with pytest.raises(UnsupportedFieldError):
        create_smart_folder(
            library_path,
            e,
            "Nope",
            query(all_=[{"field": "semantic", "op": "is", "value": "x"}]),
        )
    assert [r.id for r in list_smart_folders(e)] == [record.id]

    delete_smart_folder(library_path, e, record.id)
    with pytest.raises(SmartFolderNotFoundError):
        get_smart_folder(e, record.id)
    registry = json.loads((library_path / "library.json").read_text())
    assert registry["smart_folders"] == []


# --- Rebuild scenario (#4 drill must keep search working) -----------------------


def png_bytes(width: int = 3, height: int = 5) -> bytes:
    """Minimal PNG header for ingest."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", len(ihdr))
        + b"IHDR"
        + ihdr
        + b"\x00\x00\x00\x00"
        + b"\x00" * 16
    )


def test_search_survives_rebuild_projection(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    e = migrated_engine
    src = tmp_path / "src"
    (src / "pics").mkdir(parents=True)
    (src / "pics" / "lake-house.png").write_bytes(png_bytes(10, 10))
    result = execute_import(src, library=library_path, engine=e, batch_id="b1")
    assert result.errors == []
    with e.connect() as conn:
        item_id = str(conn.execute(text("SELECT id FROM items")).scalar_one())
    create_tag(library_path, e, "cabin")
    set_item_tags(library_path, e, item_id, ["cabin"])
    smart = create_smart_folder(
        library_path, e, "Cabins", query(all_=[cond("tags", "any", ["cabin"])])
    )

    def snapshot_ids() -> set[str]:
        """Keyword + tag search result ids right now."""
        by_kw = search_items(e, query(all_=[cond("keyword", "contains", "lake")]))
        by_tag = search_items(e, query(all_=[cond("tags", "any", ["cabin"])]))
        return {str(i["id"]) for i in by_kw.items} | {str(i["id"]) for i in by_tag.items}

    assert snapshot_ids() == {item_id}
    rebuild = rebuild_index(library_path, engine=e)
    assert rebuild.errors == []
    assert snapshot_ids() == {item_id}
    # SmartFolder definitions are library truth: restored by rebuild.
    assert get_smart_folder(e, smart.id).name == "Cabins"
    assert run_smart_folder(e, smart.id).total == 1
