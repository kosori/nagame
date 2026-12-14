"""Media HTTP seam (#11): auth-checked derivatives + Folder list for jump-to.

Pure resolution/header helpers run without a DB; HTTP tests reuse the
real-Postgres harness (skipped when TEST_DATABASE_URL is unset, like the
rest of the suite).
"""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, insert, text
from sqlalchemy.orm import Session, sessionmaker

from nagame import auth_service
from nagame.config import Settings
from nagame.main import create_app
from nagame.media_api import media_headers, resolve_derivative_path
from nagame.store import item_dir_for, new_ulid
from nagame.tables import folders, items

PASSWORD = "correct horse battery staple"
SHA = "ab" * 32


# --- pure helpers (no DB) ----------------------------------------------------


def test_resolve_derivative_path_maps_tiers_and_rejects_unknown() -> None:
    assert resolve_derivative_path(Path("/lib"), SHA, "01ITEM", "thumb128").name == "thumb128.webp"
    path = resolve_derivative_path(Path("/lib"), SHA, "01ITEM", "thumb512")
    assert path.name == "thumb512.webp"
    assert path.parent.name == "01ITEM"
    assert resolve_derivative_path(Path("/lib"), SHA, "01ITEM", "svg").name == "sanitized.svg"
    for bad in ("original", "../meta.json", "..%2fsecret", "thumb999", ""):
        with pytest.raises(ValueError, match="unknown derivative"):
            resolve_derivative_path(Path("/lib"), SHA, "01ITEM", bad)


def test_media_headers_immutable_private_nosniff_and_svg_csp() -> None:
    headers = media_headers(SHA, "thumb256")
    assert headers["Cache-Control"] == "private, max-age=31536000, immutable"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert SHA in headers["ETag"]
    assert "Content-Security-Policy" not in headers

    svg = media_headers(SHA, "svg")
    assert svg["Content-Security-Policy"] == "default-src 'none'; sandbox"
    assert svg["X-Content-Type-Options"] == "nosniff"


# --- HTTP seam (real Postgres) ----------------------------------------------


@pytest.fixture(autouse=True)
def clean_projection(migrated_engine: Engine) -> None:
    """Truncate projection tables between tests (taxonomy-fixture pattern).

    Without this the media_item fixture's fixed SHA collides across tests
    and the Folders list test inherits other files' rows.
    """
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


def login(client: TestClient) -> Any:
    """Log the seeded Owner in via HTTP."""
    response = client.post("/auth/login", json={"username": "alice", "password": PASSWORD})
    assert response.status_code == 200, response.text
    return response


@pytest.fixture()
def media_item(migrated_engine: Engine, library_path: Path) -> str:
    """One Item row + on-disk thumb/svg derivatives; returns its id."""
    item_id = new_ulid()
    now = datetime.now(UTC)
    with migrated_engine.begin() as conn:
        conn.execute(
            insert(items).values(
                id=item_id,
                sha256=SHA,
                ext="jpg",
                mime="image/jpeg",
                size_bytes=10,
                title="Thumb Item",
                submitted_filename="thumb.jpg",
                filename_mismatch=False,
                width=800,
                height=400,
                favorite=False,
                provenance=[],
                media={"kind": "image", "previewable": True},
                folder_ids=[],
                created_at=now,
                imported_at=now,
            )
        )
    item_dir = item_dir_for(library_path, SHA, item_id)
    item_dir.mkdir(parents=True, exist_ok=True)
    (item_dir / "thumb256.webp").write_bytes(b"RIFFfakeWEBP")
    (item_dir / "sanitized.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    return item_id


def test_media_requires_auth_and_serves_derivatives_with_headers(
    make_client: Callable[..., TestClient],
    clean_auth_db: sessionmaker[Session],
    library_path: Path,
    media_item: str,
) -> None:
    with clean_auth_db() as db:
        auth_service.create_owner(db, "alice", PASSWORD)
    client = make_client()
    url = f"/media/items/{media_item}/thumb256"
    assert client.get(url).status_code == 401

    login(client)
    response = client.get(url)
    assert response.status_code == 200, response.text
    assert response.content == b"RIFFfakeWEBP"

    # thumb128 tier (#47 client selection): served like every other thumb.
    item_dir = item_dir_for(library_path, SHA, media_item)
    (item_dir / "thumb128.webp").write_bytes(b"RIFFthumb128WEBP")
    thumb128 = client.get(f"/media/items/{media_item}/thumb128")
    assert thumb128.status_code == 200, thumb128.text
    assert thumb128.content == b"RIFFthumb128WEBP"
    assert thumb128.headers["content-type"].startswith("image/webp")
    assert response.headers["content-type"].startswith("image/webp")
    assert response.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert SHA in response.headers["etag"]

    svg = client.get(f"/media/items/{media_item}/svg")
    assert svg.status_code == 200
    assert svg.headers["content-type"].startswith("image/svg+xml")
    assert svg.headers["content-security-policy"] == "default-src 'none'; sandbox"


def test_media_unknown_missing_and_trashed_are_404(
    make_client: Callable[..., TestClient],
    clean_auth_db: sessionmaker[Session],
    migrated_engine: Engine,
    media_item: str,
) -> None:
    with clean_auth_db() as db:
        auth_service.create_owner(db, "alice", PASSWORD)
    client = make_client()
    login(client)
    assert client.get(f"/media/items/{media_item}/original").status_code == 404
    assert client.get(f"/media/items/{media_item}/poster").status_code == 404
    assert client.get(f"/media/items/{new_ulid()}/thumb256").status_code == 404
    with migrated_engine.begin() as conn:
        conn.execute(
            items.update().where(items.c.id == media_item).values(deleted_at=datetime.now(UTC))
        )
    assert client.get(f"/media/items/{media_item}/thumb256").status_code == 404


def test_folders_list_for_jump_to_folder(
    make_client: Callable[..., TestClient],
    clean_auth_db: sessionmaker[Session],
    migrated_engine: Engine,
) -> None:
    with clean_auth_db() as db:
        auth_service.create_owner(db, "alice", PASSWORD)
    folder_id = new_ulid()
    with migrated_engine.begin() as conn:
        conn.execute(
            insert(folders).values(id=folder_id, parent_id=None, name="Trips", path="Trips")
        )
    client = make_client()
    assert client.get("/folders").status_code == 401
    login(client)
    response = client.get("/folders")
    assert response.status_code == 200, response.text
    assert response.json() == [
        {"id": folder_id, "name": "Trips", "path": "Trips", "parent_id": None}
    ]
