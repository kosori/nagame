"""Trash query seam (#55): POST /trash/search + POST /trash/facets.

Service tests exercise the shared compiler flag and facet path against
direct projection rows; HTTP tests cover auth, response shape, sort and
rejection contracts. Live search must never see trashed Items and trash
queries must never see live Items.
"""

import struct
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, insert, text
from sqlalchemy.orm import Session, sessionmaker

from nagame import auth_service, trash
from nagame.config import Settings
from nagame.ingest import execute_import
from nagame.main import create_app
from nagame.search import (
    SearchNotFoundError,
    SearchValidationError,
    UnsupportedFieldError,
    facet_counts,
    parse_query,
    search_items,
    search_trash,
)
from nagame.store import new_ulid
from nagame.tables import folders, item_folders, item_tags, items, tags

PASSWORD = "correct horse battery staple"
EMPTY_AST: dict[str, Any] = {"all": [], "any": [], "none": [], "schema_version": 1}


def dt(iso: str) -> datetime:
    """Aware UTC datetime from an ISO timestamp."""
    return datetime.fromisoformat(iso).replace(tzinfo=UTC)


def cond(field: str, op: str = "is", value: Any = None) -> dict[str, Any]:
    """One canonical AST cond."""
    return {"field": field, "op": op, "value": value}


def query(all_: list[dict[str, Any]] | None = None, scope: dict[str, Any] | None = None) -> dict:
    """One canonical AST dict."""
    return {
        "schema_version": 1,
        "scope": scope or {"kind": "library"},
        "all": all_ or [],
        "any": [],
        "none": [],
    }


@pytest.fixture(autouse=True)
def clean_projection(migrated_engine: Engine) -> None:
    """Truncate projection tables between tests."""
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE smart_folders, spots, boards, item_tags, item_folders, "
                "item_ai_state, embeddings, item_text, tag_group_members, jobs, "
                "lane_controls, events, items, folders, tags, tag_aliases, "
                "tag_groups, models RESTART IDENTITY CASCADE"
            )
        )


@pytest.fixture()
def make_client(
    clean_auth_db: sessionmaker[Session], database_url: str, library_path: Path
) -> Callable[..., TestClient]:
    """Build a TestClient (https so Secure cookies flow) against the test DB."""

    def _make(**overrides: object) -> TestClient:
        settings = Settings(
            database_url=database_url,
            library_path=str(library_path),
            **overrides,  # type: ignore[arg-type]
        )
        return TestClient(create_app(settings), base_url="https://testserver")

    return _make


def make_owner(factory: sessionmaker[Session]) -> None:
    """Seed the single Owner through the service seam."""
    with factory() as db:
        auth_service.create_owner(db, "alice", PASSWORD)


def login(client: TestClient) -> dict[str, str]:
    """Log the seeded Owner in; return the CSRF header set."""
    response = client.post("/auth/login", json={"username": "alice", "password": PASSWORD})
    assert response.status_code == 200, response.text
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    return {"X-CSRF-Token": csrf}


def make_token(client: TestClient, scope: str = "read") -> str:
    """Create one API token through the session seam; return its raw value."""
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    created = client.post(
        "/auth/tokens",
        json={"name": scope, "scope": scope},
        headers={"X-CSRF-Token": csrf},
    )
    assert created.status_code == 201, created.text
    return str(created.json()["token"])


def item_row(spec: dict[str, Any]) -> dict[str, Any]:
    """One items-table insert row with sane defaults merged from spec."""
    row: dict[str, Any] = {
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
def seeded_trash(migrated_engine: Engine) -> dict[str, Any]:
    """Live + four trashed Items with overlapping sorts and filters."""
    engine = migrated_engine
    f_projects, f_2024, f_q1, f_archive = (new_ulid() for _ in range(4))
    t_wallpaper, t_nature, t_urban = (new_ulid() for _ in range(3))
    with engine.begin() as conn:
        for fid, parent, name, path in [
            (f_projects, None, "Projects", "Projects"),
            (f_2024, f_projects, "2024", "Projects/2024"),
            (f_q1, f_2024, "Q1", "Projects/2024/Q1"),
            (f_archive, None, "Archive", "Archive"),
        ]:
            conn.execute(insert(folders).values(id=fid, parent_id=parent, name=name, path=path))
        for tid, name in [(t_wallpaper, "wallpaper"), (t_nature, "nature"), (t_urban, "urban")]:
            conn.execute(insert(tags).values(id=tid, name=name))

        ids: dict[str, str] = {}
        specs: dict[str, dict[str, Any]] = {
            "zebra": {
                "id": "01MA3A41C4YTG6CPKAZRF09N4J",
                "title": "Zebra Trash",
                "submitted_filename": "zebra.jpg",
                "deleted_at": dt("2024-06-01T10:00:00"),
                "favorite": True,
                "width": 1920,
                "height": 1080,
                "size_bytes": 2_000_000,
                "folder_ids": [f_q1],
                "provenance": [{"origin_url": "https://example.com/zebra", "origin_path": None}],
            },
            "apple": {
                "id": "01MA3A41C5XC32STN4VW3BH886",
                "title": "Apple Trash",
                "submitted_filename": "apple.png",
                "ext": "png",
                "mime": "image/png",
                "deleted_at": dt("2024-06-03T09:00:00"),
                "width": 800,
                "height": 1200,
                "size_bytes": 500_000,
                "folder_ids": [f_2024],
                "provenance": [
                    {"origin_url": "https://shots.example.org/apple", "origin_path": None}
                ],
            },
            "mango": {
                "id": "01MA3A41C6H31MP1EAVGC1MG5W",
                "title": "Mango Video",
                "submitted_filename": "mango.mp4",
                "ext": "mp4",
                "mime": "video/mp4",
                "duration_ms": 60_000,
                "deleted_at": dt("2024-06-02T08:00:00"),
                "width": 1280,
                "height": 720,
                "size_bytes": 9_000_000,
                "media": {"kind": "video", "previewable": True},
            },
            "nectarine": {
                "id": "01MA3A41C698H1NGJQDTE0KCZB",
                "title": "Nectarine Trash",
                "submitted_filename": "nectarine.pdf",
                "ext": "pdf",
                "mime": "application/pdf",
                "deleted_at": dt("2024-06-02T08:00:00"),
                "size_bytes": 300_000,
                "media": {"kind": "pdf", "previewable": True},
            },
            "live": {
                "title": "Live Mountain",
                "submitted_filename": "live.jpg",
                "ext": "jpg",
                "mime": "image/jpeg",
                "size_bytes": 1_500_000,
                "width": 1920,
                "height": 1080,
                "provenance": [{"origin_url": "https://example.com/live", "origin_path": None}],
            },
        }
        for key, spec in specs.items():
            row = item_row(spec)
            ids[key] = row["id"]
            conn.execute(insert(items).values(**row))

        memberships = {
            "zebra": [f_q1],
            "apple": [f_2024],
            "mango": [f_q1],
            "nectarine": [f_archive],
            "live": [f_q1],
        }
        for key, fids in memberships.items():
            for fid in fids:
                conn.execute(insert(item_folders).values(item_id=ids[key], folder_id=fid))
        tag_map = {
            "zebra": [t_wallpaper],
            "apple": [t_nature],
            "mango": [t_urban],
            "live": [t_wallpaper, t_nature],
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


def test_trash_search_scopes_to_trashed_and_live_stays_live(
    migrated_engine: Engine, seeded_trash: dict[str, Any]
) -> None:
    """One compiler flag: trash queries see only trashed, live only live."""
    page = search_trash(migrated_engine, query(), limit=50, offset=0)
    assert page.total == 4
    assert {str(row["id"]) for row in page.items} == {
        seeded_trash["zebra"],
        seeded_trash["apple"],
        seeded_trash["mango"],
        seeded_trash["nectarine"],
    }
    assert all(row["deleted_at"] is not None for row in page.items)
    assert all("days_remaining" not in row for row in page.items)

    live = search_items(migrated_engine, EMPTY_AST)
    assert live.total == 1
    assert [str(row["id"]) for row in live.items] == [seeded_trash["live"]]

    # The AST scope stays library/subtree: a trash scope is a 422 at parse time.
    with pytest.raises(SearchValidationError):
        parse_query({"schema_version": 1, "scope": {"kind": "trash"}})


def test_trash_sorts_have_stable_tiebreak_and_offset(
    migrated_engine: Engine, seeded_trash: dict[str, Any]
) -> None:
    """Four sorts over deleted_at/title with id tiebreak; offset + filtered total."""
    e = migrated_engine
    s = seeded_trash
    expected = {
        "deleted_desc": [s["apple"], s["mango"], s["nectarine"], s["zebra"]],
        "deleted_asc": [s["zebra"], s["nectarine"], s["mango"], s["apple"]],
        "title_asc": [s["apple"], s["mango"], s["nectarine"], s["zebra"]],
        "title_desc": [s["zebra"], s["nectarine"], s["mango"], s["apple"]],
    }
    for sort, order in expected.items():
        page = search_trash(e, query(), sort=sort, limit=50, offset=0)
        assert [str(row["id"]) for row in page.items] == order, sort
        assert page.total == 4

    default_page = search_trash(e, query(), limit=2, offset=0)
    assert default_page.total == 4
    assert [str(row["id"]) for row in default_page.items] == expected["deleted_desc"][:2]
    middle = search_trash(e, query(), limit=2, offset=1)
    assert [str(row["id"]) for row in middle.items] == expected["deleted_desc"][1:3]
    tail = search_trash(e, query(), limit=2, offset=3)
    assert [str(row["id"]) for row in tail.items] == expected["deleted_desc"][3:]
    past = search_trash(e, query(), limit=2, offset=10)
    assert past.items == [] and past.total == 4

    filtered = search_trash(e, query([cond("favorite", value=True)]), limit=50, offset=0)
    assert filtered.total == 1
    assert [str(row["id"]) for row in filtered.items] == [s["zebra"]]

    with pytest.raises(SearchValidationError):
        search_trash(e, query(), sort="created_desc")
    with pytest.raises(SearchValidationError):
        search_trash(e, query(), limit=0)
    with pytest.raises(SearchValidationError):
        search_trash(e, query(), offset=-1)


def test_trash_filters_and_folder_subtree_scope(
    migrated_engine: Engine, seeded_trash: dict[str, Any]
) -> None:
    """Type/ext/shape/favorite/tag filters and Folder subtree scope over trash."""
    e = migrated_engine
    s = seeded_trash

    def ids(all_: list[dict[str, Any]] | None = None, scope: dict[str, Any] | None = None) -> set:
        return {str(row["id"]) for row in search_trash(e, query(all_, scope)).items}

    assert ids([cond("type", value="image")]) == {s["zebra"], s["apple"]}
    assert ids([cond("type", value="video")]) == {s["mango"]}
    assert ids([cond("ext", value="png")]) == {s["apple"]}
    assert ids([cond("shape", value="portrait")]) == {s["apple"]}
    assert ids([cond("favorite", value=True)]) == {s["zebra"]}
    assert ids([cond("tags", "any", ["wallpaper"])]) == {s["zebra"]}
    assert ids([cond("tags", "lacks", ["wallpaper"])]) == {
        s["apple"],
        s["mango"],
        s["nectarine"],
    }
    assert ids([cond("folder", "in", [s["f_q1"]])]) == {s["zebra"], s["mango"]}
    assert ids([cond("folder", "not_in", [s["f_archive"]])]) == {
        s["zebra"],
        s["apple"],
        s["mango"],
    }
    assert ids(scope={"kind": "subtree", "folder_id": s["f_projects"]}) == {
        s["zebra"],
        s["apple"],
        s["mango"],
    }
    # A Folder condition alone keeps the trash flag above it.
    assert ids([cond("folder", "in_subtree", [s["f_projects"]])]) == {
        s["zebra"],
        s["apple"],
        s["mango"],
    }


def test_trash_facets_only_trashed_and_honour_query(
    migrated_engine: Engine, seeded_trash: dict[str, Any]
) -> None:
    """Facets compute over trashed Items only, with zero counts pruned."""
    e = migrated_engine
    s = seeded_trash

    all_facets = facet_counts(e, query(), trash=True)
    assert all_facets["total"] == 4
    assert {entry["value"]: entry["count"] for entry in all_facets["tags"]} == {
        "wallpaper": 1,
        "nature": 1,
        "urban": 1,
    }
    assert {entry["value"]: entry["count"] for entry in all_facets["types"]} == {
        "image": 2,
        "video": 1,
        "pdf": 1,
    }
    assert {entry["value"]: entry["count"] for entry in all_facets["extensions"]} == {
        "jpg": 1,
        "png": 1,
        "mp4": 1,
        "pdf": 1,
    }
    assert {entry["value"]: entry["count"] for entry in all_facets["folders"]} == {
        "Archive": 1,
        "Projects/2024": 1,
        "Projects/2024/Q1": 2,
    }
    assert {entry["value"]: entry["count"] for entry in all_facets["favorite"]} == {
        True: 1,
        False: 3,
    }

    wallpaper = facet_counts(e, query([cond("tags", "any", ["wallpaper"])]), trash=True)
    assert wallpaper["total"] == 1
    assert {entry["value"]: entry["count"] for entry in wallpaper["types"]} == {"image": 1}
    assert {entry["value"]: entry["count"] for entry in wallpaper["extensions"]} == {"jpg": 1}
    assert wallpaper["tags"] == [{"value": "wallpaper", "count": 1}]

    live = facet_counts(e, query())
    assert live["total"] == 1
    assert live["tags"] == [{"value": "nature", "count": 1}, {"value": "wallpaper", "count": 1}]
    assert s


def test_trash_reserved_fields_reject_at_the_service_seam(
    migrated_engine: Engine, seeded_trash: dict[str, Any]
) -> None:
    """Reserved v1.5 fields parse-validate but refuse to execute on Trash."""
    _ = seeded_trash
    for field, value in [
        ("color", {"lab": [0.5, 0.1, 0.2]}),
        ("semantic", "blue mountain"),
    ]:
        reserved = query([{"field": field, "op": "is", "value": value}])
        parse_query(reserved)  # parse-validates
        with pytest.raises(UnsupportedFieldError):
            search_trash(migrated_engine, reserved)
        with pytest.raises(UnsupportedFieldError):
            facet_counts(migrated_engine, reserved, trash=True)
    # Reserved even inside a none group, and the live path stays unchanged.
    none_reserved = query()
    none_reserved["none"] = [{"field": "semantic", "op": "is", "value": "sky"}]
    with pytest.raises(UnsupportedFieldError):
        search_trash(migrated_engine, none_reserved)


def test_trash_missing_folder_errors(migrated_engine: Engine, seeded_trash: dict[str, Any]) -> None:
    """A subtree scope on an unknown or deleted Folder is a not-found error."""
    e = migrated_engine
    unknown = {"kind": "subtree", "folder_id": new_ulid()}
    with pytest.raises(SearchNotFoundError):
        search_trash(e, query(scope=unknown))
    with pytest.raises(SearchNotFoundError):
        facet_counts(e, query(scope=unknown), trash=True)

    # A Folder that was deleted since the query was saved behaves the same.
    deleted_id = new_ulid()
    with e.begin() as conn:
        conn.execute(
            insert(folders).values(id=deleted_id, parent_id=None, name="Gone", path="Gone")
        )
        conn.execute(delete(folders).where(folders.c.id == deleted_id))
    with pytest.raises(SearchNotFoundError):
        search_trash(e, query(scope={"kind": "subtree", "folder_id": deleted_id}))

    # A folder cond on an unknown id is not an error: it just matches nothing.
    assert search_trash(e, query([cond("folder", "in", [seeded_trash["f_q1"]])])).total == 2
    assert search_trash(e, query([cond("folder", "in", [new_ulid()])])).total == 0


def test_restore_removes_item_from_trash_query(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Restore shrinks the trash query total and grows live search."""
    src = tmp_path / "src"
    (src / "a").mkdir(parents=True)
    (src / "a" / "one.png").write_bytes(png_bytes())
    (src / "a" / "two.png").write_bytes(png_bytes(width=4))
    result = execute_import(src, library=library_path, engine=migrated_engine, batch_id="b")
    assert result.errors == []
    item_ids = [str(row["item_id"]) for row in result.items]
    assert len(item_ids) == 2

    trash.trash_item(library_path, migrated_engine, item_ids[0])
    assert search_trash(migrated_engine, query()).total == 1
    assert search_items(migrated_engine, EMPTY_AST).total == 1

    trash.restore_item(library_path, migrated_engine, item_ids[0])
    assert search_trash(migrated_engine, query()).total == 0
    assert search_items(migrated_engine, EMPTY_AST).total == 2


def test_trash_query_http_auth_shape_and_preview_vs_filtered_total(
    make_client: Callable[..., TestClient],
    clean_auth_db: sessionmaker[Session],
    migrated_engine: Engine,
    seeded_trash: dict[str, Any],
) -> None:
    """Read-scope auth, response shape, and preview total vs filtered total."""
    _ = migrated_engine
    make_owner(clean_auth_db)
    client = make_client()
    payload = {"query": query()}
    assert client.post("/trash/search", json=payload).status_code == 401
    assert client.post("/trash/facets", json=payload).status_code == 401

    login(client)
    response = client.post("/trash/search", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 4 and body["limit"] == 50 and body["offset"] == 0
    assert len(body["items"]) == 4
    first = body["items"][0]
    assert first["id"] == seeded_trash["apple"]
    assert first["deleted_at"] is not None
    assert first["purge_at"] is not None
    assert first["days_remaining"] >= 0
    assert first["tags"] == ["nature"]
    assert first["folder_ids"] == [seeded_trash["f_2024"]]
    assert first["title"] == "Apple Trash"

    filtered = client.post("/trash/search", json={"query": query([cond("favorite", value=True)])})
    assert filtered.status_code == 200, filtered.text
    assert filtered.json()["total"] == 1
    preview = client.get("/trash/preview")
    assert preview.status_code == 200, preview.text
    assert preview.json()["trashed_count"] == 4
    assert client.get("/trash").json()["total"] == 4  # GET /trash unchanged

    facets = client.post("/trash/facets", json=payload)
    assert facets.status_code == 200, facets.text
    assert facets.json()["total"] == 4
    assert {entry["value"]: entry["count"] for entry in facets.json()["tags"]} == {
        "wallpaper": 1,
        "nature": 1,
        "urban": 1,
    }

    read_token = make_token(client, "read")
    token_client = make_client()
    token_headers = {"Authorization": f"Bearer {read_token}"}
    assert (
        token_client.post("/trash/search", json=payload, headers=token_headers).status_code == 200
    )
    assert (
        token_client.post("/trash/facets", json=payload, headers=token_headers).status_code == 200
    )


def test_trash_query_http_rejections(
    make_client: Callable[..., TestClient],
    clean_auth_db: sessionmaker[Session],
    seeded_trash: dict[str, Any],
) -> None:
    """Unknown fields/sorts/cursor and a trash AST scope are 422."""
    _ = seeded_trash
    make_owner(clean_auth_db)
    client = make_client()
    login(client)

    base = {"query": query()}
    cases = [
        {**base, "sort": "created_desc"},
        {**base, "cursor": "bogus"},
        {**base, "offset": -1},
        {**base, "limit": 0},
        {**base, "extra": True},
        {"query": query([cond("bogus", value=1)])},
        {"query": {"schema_version": 1, "scope": {"kind": "trash"}}},
        {"query": {"schema_version": 99}},
    ]
    for payload in cases:
        response = client.post("/trash/search", json=payload)
        assert response.status_code == 422, (payload, response.text)

    unknown_field = client.post("/trash/search", json={"query": query([cond("bogus", value=1)])})
    assert unknown_field.json()["detail"]["code"] == "validation_error"
    assert client.post("/trash/facets", json={"query": query(), "limit": 5}).status_code == 422
    bad_scope = client.post("/trash/facets", json={"query": {"scope": {"kind": "trash"}}})
    assert bad_scope.status_code == 422

    # Reserved v1.5 fields are a 422 on both trash endpoints.
    reserved = query([cond("color", "is", {"lab": [0.5, 0.1, 0.2]})])
    for path in ("/trash/search", "/trash/facets"):
        response = client.post(path, json={"query": reserved})
        assert response.status_code == 422, (path, response.text)
        assert response.json()["detail"]["code"] == "unsupported_field"

    # An unknown Folder subtree scope is a 404, not an empty page.
    missing_scope = query(scope={"kind": "subtree", "folder_id": new_ulid()})
    assert client.post("/trash/search", json={"query": missing_scope}).status_code == 404
    assert client.post("/trash/facets", json={"query": missing_scope}).status_code == 404
