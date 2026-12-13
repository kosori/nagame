"""Item-edit HTTP seam (#12): PATCH metadata, bulk ops, tags list, original.

Real-Postgres harness (skipped without TEST_DATABASE_URL, like the rest of
the suite). Items are created through the real ingest path so meta.json
truth + originals exist exactly as in production.
"""

import struct
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from nagame import auth_service
from nagame.config import Settings
from nagame.ingest import execute_import
from nagame.main import create_app
from nagame.media_api import RangeNotSatisfiable, parse_byte_range
from nagame.taxonomy import create_folder, create_tag, create_tag_alias

PASSWORD = "correct horse battery staple"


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


# --- pure range parser (no DB) -----------------------------------------------


def test_parse_byte_range_open_ended_suffix_and_clamped() -> None:
    assert parse_byte_range("bytes=2-5", 10) == (2, 5)
    assert parse_byte_range("bytes=8-", 10) == (8, 9)
    assert parse_byte_range("bytes=-3", 10) == (7, 9)
    assert parse_byte_range("bytes=4-999", 10) == (4, 9)
    assert parse_byte_range(None, 10) is None
    assert parse_byte_range("items=0-3", 10) is None


def test_parse_byte_range_unsatisfiable_raises() -> None:
    with pytest.raises(RangeNotSatisfiable):
        parse_byte_range("bytes=10-", 10)
    with pytest.raises(RangeNotSatisfiable):
        parse_byte_range("bytes=6-3", 10)
    with pytest.raises(RangeNotSatisfiable):
        parse_byte_range("bytes=-0", 10)


# --- HTTP seam (real Postgres) -----------------------------------------------


@pytest.fixture(autouse=True)
def clean_projection(migrated_engine: Engine) -> None:
    """Truncate projection tables between tests (taxonomy-fixture pattern)."""
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE item_tags, item_folders, item_ai_state, embeddings, "
                "item_text, tag_group_members, jobs, events, items, folders, "
                "tags, tag_aliases, tag_groups, models RESTART IDENTITY CASCADE"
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


def login(client: TestClient) -> dict[str, str]:
    """Log the seeded Owner in; return the CSRF header set."""
    response = client.post("/auth/login", json={"username": "alice", "password": PASSWORD})
    assert response.status_code == 200, response.text
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    return {"X-CSRF-Token": csrf}


@pytest.fixture()
def seeded(
    clean_auth_db: sessionmaker[Session],
    migrated_engine: Engine,
    library_path: Path,
    tmp_path: Path,
) -> dict[str, Any]:
    """Owner + two imported Items + one Folder + one aliased tag."""
    with clean_auth_db() as db:
        auth_service.create_owner(db, "alice", PASSWORD)
    folder = create_folder(library_path, migrated_engine, "Projects")
    create_tag(library_path, migrated_engine, "wallpaper")
    create_tag_alias(library_path, migrated_engine, "wallpapers", "wallpaper")
    ids: list[str] = []
    for index, name in enumerate(("one", "two")):
        src = tmp_path / f"src-{name}"
        (src / "a").mkdir(parents=True)
        # Distinct IHDR width -> distinct bytes/hash per Item (no duplicate merge).
        (src / "a" / f"{name}.png").write_bytes(png_bytes(width=3 + index))
        result = execute_import(
            src, library=library_path, engine=migrated_engine, batch_id=f"b-{name}"
        )
        assert result.errors == []
        ids.append(str(result.items[0]["item_id"]))
    return {"folder_id": folder.id, "item_ids": ids}


def test_patch_item_edits_round_trip_with_alias_resolution(
    make_client: Callable[..., TestClient], seeded: dict[str, Any]
) -> None:
    client = make_client()
    headers = login(client)
    item_id = seeded["item_ids"][0]
    response = client.patch(
        f"/items/{item_id}",
        json={
            "title": "New Title",
            "notes": "hello",
            "source_url": "https://example.com/x",
            "favorite": True,
            "tags": ["wallpapers"],
            "folder_ids": [seeded["folder_id"]],
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["title"] == "New Title"
    assert body["notes"] == "hello"
    assert body["source_url"] == "https://example.com/x"
    assert body["favorite"] is True
    assert body["tags"] == ["wallpaper"]  # alias rewritten to canonical on write
    assert body["folder_ids"] == [seeded["folder_id"]]
    # And it persists on re-read.
    reread = client.get(f"/items/{item_id}")
    assert reread.status_code == 200
    assert reread.json()["title"] == "New Title"


def test_patch_rejects_immutable_fields_and_changes_nothing(
    make_client: Callable[..., TestClient], seeded: dict[str, Any]
) -> None:
    client = make_client()
    headers = login(client)
    item_id = seeded["item_ids"][0]
    before = client.get(f"/items/{item_id}").json()
    for field, value in (("sha256", "00" * 32), ("width", 999), ("provenance", [])):
        response = client.patch(f"/items/{item_id}", json={field: value}, headers=headers)
        assert response.status_code == 422, (field, response.text)
        assert response.json()["detail"]["code"] == "immutable_field"
    after = client.get(f"/items/{item_id}").json()
    assert after["sha256"] == before["sha256"]
    assert after["width"] == before["width"]


def test_patch_requires_csrf_for_session_and_write_scope_for_tokens(
    make_client: Callable[..., TestClient], seeded: dict[str, Any]
) -> None:
    item_id = seeded["item_ids"][0]
    client = make_client()
    headers = login(client)
    # Session cookie without the CSRF double-submit: 403.
    assert client.patch(f"/items/{item_id}", json={"title": "X"}).status_code == 403
    # Read token: insufficient scope for a mutation.
    created = client.post("/auth/tokens", json={"name": "reader", "scope": "read"}, headers=headers)
    assert created.status_code == 201, created.text
    raw = created.json()["token"]
    bearer = make_client()
    denied = bearer.patch(
        f"/items/{item_id}",
        json={"title": "X"},
        headers={"Authorization": f"Bearer {raw}"},
    )
    assert denied.status_code == 403
    # Write token: Bearer mutations are CSRF-exempt.
    created_w = client.post(
        "/auth/tokens", json={"name": "writer", "scope": "write"}, headers=headers
    )
    raw_w = created_w.json()["token"]
    ok = bearer.patch(
        f"/items/{item_id}",
        json={"title": "By Token"},
        headers={"Authorization": f"Bearer {raw_w}"},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["title"] == "By Token"


def test_patch_unknown_item_is_404(
    make_client: Callable[..., TestClient], seeded: dict[str, Any]
) -> None:
    client = make_client()
    headers = login(client)
    response = client.patch("/items/01UNKNOWNUNKNOWNUNKNOWN1", json={"title": "X"}, headers=headers)
    assert response.status_code == 404


def test_tags_list_includes_aliases_for_suggestions(
    make_client: Callable[..., TestClient], seeded: dict[str, Any]
) -> None:
    client = make_client()
    assert client.get("/tags").status_code == 401
    login(client)
    response = client.get("/tags")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body == [{"id": body[0]["id"], "name": "wallpaper", "aliases": ["wallpapers"]}]


def test_bulk_favorite_tags_folders_and_missing_item(
    make_client: Callable[..., TestClient], seeded: dict[str, Any]
) -> None:
    client = make_client()
    headers = login(client)
    ids = seeded["item_ids"]
    response = client.post(
        "/items/bulk",
        json={
            "item_ids": ids,
            "favorite": True,
            "add_tags": ["wallpapers"],
            "add_folder_ids": [seeded["folder_id"]],
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    bulk_body = response.json()
    assert (
        bulk_body["item_ids"] == ids and bulk_body["count"] == 2 and bulk_body["favorite"] is True
    )
    assert bulk_body["batch_id"]  # P11: one batch event id
    for item_id in ids:
        body = client.get(f"/items/{item_id}").json()
        assert body["favorite"] is True
        assert body["tags"] == ["wallpaper"]
        assert seeded["folder_id"] in body["folder_ids"]  # ingest folder `a` also present
    # Removing again round-trips.
    removed = client.post(
        "/items/bulk",
        json={
            "item_ids": ids,
            "remove_tags": ["wallpaper"],
            "remove_folder_ids": [seeded["folder_id"]],
        },
        headers=headers,
    )
    assert removed.status_code == 200, removed.text
    assert client.get(f"/items/{ids[0]}").json()["tags"] == []
    # Unknown id in the set: whole request 404s before applying.
    missing = client.post(
        "/items/bulk",
        json={"item_ids": [*ids, "01UNKNOWNUNKNOWNUNKNOWN1"], "favorite": False},
        headers=headers,
    )
    assert missing.status_code == 404
    assert client.get(f"/items/{ids[0]}").json()["favorite"] is True


def test_original_serves_bytes_range_and_download(
    make_client: Callable[..., TestClient], seeded: dict[str, Any]
) -> None:
    client = make_client()
    item_id = seeded["item_ids"][0]
    url = f"/media/items/{item_id}/original"
    assert client.get(url).status_code == 401
    login(client)
    full = client.get(url)
    assert full.status_code == 200, full.text
    expected = png_bytes()
    assert full.content == expected
    assert full.headers["content-type"].startswith("image/png")  # sniffed mime
    assert full.headers["x-content-type-options"] == "nosniff"
    assert full.headers["accept-ranges"] == "bytes"
    assert full.headers["cache-control"] == "private, max-age=31536000, immutable"

    ranged = client.get(url, headers={"Range": "bytes=2-5"})
    assert ranged.status_code == 206, ranged.text
    assert ranged.content == expected[2:6]
    assert ranged.headers["content-range"] == f"bytes 2-5/{len(expected)}"
    assert ranged.headers["content-length"] == "4"

    suffix = client.get(url, headers={"Range": "bytes=-4"})
    assert suffix.status_code == 206
    assert suffix.content == expected[-4:]

    bad = client.get(url, headers={"Range": f"bytes={len(expected)}-"})
    assert bad.status_code == 416
    assert bad.headers["content-range"] == f"bytes */{len(expected)}"

    download = client.get(f"{url}?download=1")
    assert download.status_code == 200
    disposition = download.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert "one.png" in disposition


def test_metadata_writes_refuse_at_critical_disk(
    make_client: Callable[..., TestClient],
    seeded: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P5: PATCH + bulk refuse 507 at critical disk; reads unaffected."""
    import nagame.deps as deps_module
    from nagame.imports import DiskCriticalError

    def _critical(_path: Any) -> None:
        raise DiskCriticalError("library disk is critical; import refused")

    monkeypatch.setattr(deps_module, "ensure_disk_capacity", _critical)
    client = make_client()
    headers = login(client)
    item_id = seeded["item_ids"][0]
    assert client.get(f"/items/{item_id}").status_code == 200  # read unaffected
    response = client.patch(f"/items/{item_id}", json={"title": "X"}, headers=headers)
    assert response.status_code == 507, response.text
    assert response.json()["detail"]["code"] == "disk_critical"
    bulk = client.post(
        "/items/bulk", json={"item_ids": [item_id], "favorite": True}, headers=headers
    )
    assert bulk.status_code == 507, bulk.text
    # Nothing was written.
    assert client.get(f"/items/{item_id}").json()["title"] != "X"


def test_bulk_records_one_batch_event_with_before_after(
    make_client: Callable[..., TestClient],
    seeded: dict[str, Any],
    migrated_engine: Engine,
) -> None:
    """P11: POST /items/bulk returns batch_id; ONE items.bulk_updated event."""
    from sqlalchemy import select as _select

    from nagame.tables import events

    client = make_client()
    headers = login(client)
    item_ids = seeded["item_ids"]
    response = client.post(
        "/items/bulk",
        json={"item_ids": item_ids, "favorite": True, "add_tags": ["wallpapers"]},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["batch_id"]
    with migrated_engine.connect() as conn:
        batch_events = (
            conn.execute(
                _select(events).where(
                    events.c.action == "items.bulk_updated", events.c.batch_id == body["batch_id"]
                )
            )
            .mappings()
            .all()
        )
    assert len(batch_events) == 1
    payload = batch_events[0]["payload"]
    assert payload["ops"]["favorite"] is True
    assert payload["ops"]["add_tags"] == ["wallpapers"]
    assert {entry["item_id"] for entry in payload["items"]} == set(item_ids)
    for entry in payload["items"]:
        assert entry["before"]["favorite"] is False
        assert entry["after"]["favorite"] is True
        assert "wallpaper" in entry["after"]["tags"]
        assert "wallpaper" not in entry["before"]["tags"]
