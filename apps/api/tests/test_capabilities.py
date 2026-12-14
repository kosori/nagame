"""Capability matrix (#23): session/read/add/write x endpoints, dup-check.

CAPABILITIES = read:{read}, add:{add}, write:{read,add,write}. Session passes
every capability. Tokens are service-created (stored labels), exactly like
pre-#23 tokens, so this file also proves legacy raw resolution over HTTP.
"""

import io
import struct
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session, sessionmaker

import nagame.main as main_module
from nagame import auth_service
from nagame.config import Settings
from nagame.imports import DiskStatus
from nagame.ingest import execute_import, find_item_by_sha256
from nagame.main import create_app
from nagame.store import item_dir_for
from nagame.tables import items
from nagame.taxonomy import create_folder, create_tag

PASSWORD = "correct horse battery staple"
PRINCIPALS = ("session", "read", "add", "write")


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
def clean_projection(migrated_engine: Engine) -> None:
    """Truncate projection + taxonomy between tests (media-fixture pattern)."""
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE item_tags, item_folders, item_ai_state, embeddings, "
                "item_text, tag_group_members, jobs, events, items, folders, "
                "tags, tag_aliases, tag_groups, models RESTART IDENTITY CASCADE"
            )
        )


@pytest.fixture()
def harness(
    clean_auth_db: sessionmaker[Session],
    migrated_engine: Engine,
    database_url: str,
    library_path: Path,
    tmp_path: Path,
) -> Iterator[dict[str, Any]]:
    """Owner + session client + stored-label tokens + one Item (thumb+original)."""
    with clean_auth_db() as db:
        owner = auth_service.create_owner(db, "alice", PASSWORD)
        tokens = {
            scope: auth_service.create_api_token(db, owner, scope, scope)[1]
            for scope in ("read", "add", "write")
        }
    settings = Settings(database_url=database_url, library_path=str(library_path))
    client = TestClient(create_app(settings), base_url="https://testserver")
    login = client.post("/auth/login", json={"username": "alice", "password": PASSWORD})
    assert login.status_code == 200, login.text

    folder = create_folder(library_path, migrated_engine, "Projects")
    create_tag(library_path, migrated_engine, "wallpaper")
    src = tmp_path / "src-one"
    (src / "a").mkdir(parents=True)
    (src / "a" / "one.png").write_bytes(png_bytes())
    result = execute_import(src, library=library_path, engine=migrated_engine, batch_id="b-one")
    assert result.errors == []
    item_id = str(result.items[0]["item_id"])
    with migrated_engine.connect() as conn:
        sha = str(conn.execute(select(items.c.sha256).where(items.c.id == item_id)).scalar_one())
    (item_dir_for(library_path, sha, item_id) / "thumb256.webp").write_bytes(b"RIFFfakeWEBP")
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    yield {
        "client": client,
        "tokens": tokens,
        "csrf": csrf,
        "item_id": item_id,
        "sha256": sha,
        "folder_id": folder.id,
    }
    client.app.state.engine.dispose()  # type: ignore[attr-defined]


def headers_for(
    harness: dict[str, Any], principal: str, *, mutation: bool = False
) -> dict[str, str]:
    """Auth headers for a principal; session mutations carry the CSRF double-submit."""
    if principal == "session":
        return {"X-CSRF-Token": harness["csrf"]} if mutation else {}
    return {"Authorization": f"Bearer {harness['tokens'][principal]}"}


def query_ast() -> dict[str, Any]:
    """Canonical keyword AST matching the seeded Item."""
    return {
        "schema_version": 1,
        "scope": {"kind": "library"},
        "all": [{"field": "keyword", "op": "contains", "value": "one"}],
        "any": [],
        "none": [],
    }


@pytest.mark.parametrize("principal", PRINCIPALS)
def test_read_capability_matrix(harness: dict[str, Any], principal: str) -> None:
    """Read capability: session/read/write pass, add-only 403 (search..jobs)."""
    client: TestClient = harness["client"]
    item_id = harness["item_id"]
    headers = headers_for(harness, principal)
    calls: dict[str, Callable[[], Any]] = {
        "search": lambda: client.post("/search", json={"query": query_ast()}, headers=headers),
        "facets": lambda: client.post(
            "/search/facets", json={"query": query_ast()}, headers=headers
        ),
        "tags": lambda: client.get("/tags", headers=headers),
        "folders": lambda: client.get("/folders", headers=headers),
        "media_thumb": lambda: client.get(f"/media/items/{item_id}/thumb256", headers=headers),
        "media_original": lambda: client.get(f"/media/items/{item_id}/original", headers=headers),
        "trash_list": lambda: client.get("/trash", headers=headers),
        "jobs_status": lambda: client.get("/jobs/status", headers=headers),
        "jobs_ai_state": lambda: client.get(f"/jobs/items/{item_id}/ai-state", headers=headers),
    }
    expected = 403 if principal == "add" else 200
    for name, call in calls.items():
        response = call()
        assert response.status_code == expected, (name, principal, response.text)


@pytest.mark.parametrize("principal", PRINCIPALS)
def test_diskz_capability_matrix(
    harness: dict[str, Any], principal: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Diskz (#23): read-capable callers get full detail; add-only coarse {level}."""
    monkeypatch.setattr(
        main_module,
        "disk_status",
        lambda _p: DiskStatus(
            total_bytes=1000, used_bytes=800, free_bytes=200, used_percent=80.0, level="warn"
        ),
    )
    response = harness["client"].get("/diskz", headers=headers_for(harness, principal))
    assert response.status_code == 200, response.text
    body = response.json()
    if principal == "add":
        assert body == {"level": "warn"}
    else:
        assert body["level"] == "warn"
        assert body["used_percent"] == 80.0
        assert body["free_bytes"] == 200
        assert body["total_bytes"] == 1000


@pytest.mark.parametrize("principal", PRINCIPALS)
def test_add_capability_matrix(harness: dict[str, Any], principal: str) -> None:
    """Add capability (dup-check + upload): session/add/write pass, read 403.

    Dup-check shape by caller: add-only gets {exists} only (never item_id);
    write/session get {exists, item_id}.
    """
    client: TestClient = harness["client"]
    headers = headers_for(harness, principal)
    check = client.post(
        "/imports/duplicate-check",
        json={"sha256": harness["sha256"]},
        headers=headers,
    )
    width = {"session": 11, "read": 12, "add": 13, "write": 14}[principal]
    upload = client.post(
        "/imports/upload",
        files={"file": ("matrix.png", io.BytesIO(png_bytes(width=width)), "image/png")},
        headers=headers_for(harness, principal, mutation=True),
    )
    if principal == "read":
        assert check.status_code == 403
        assert upload.status_code == 403
        return
    assert check.status_code == 200, check.text
    body = check.json()
    if principal == "add":
        assert body == {"exists": True}
        assert harness["item_id"] not in check.text
    else:
        assert body == {"exists": True, "item_id": harness["item_id"]}
    assert upload.status_code == 201, upload.text


@pytest.mark.parametrize("principal", PRINCIPALS)
def test_write_capability_matrix(harness: dict[str, Any], principal: str) -> None:
    """Write capability (items PATCH): session/write pass, read/add 403."""
    response = harness["client"].patch(
        f"/items/{harness['item_id']}",
        json={"title": f"By {principal}"},
        headers=headers_for(harness, principal, mutation=True),
    )
    if principal in ("session", "write"):
        assert response.status_code == 200, response.text
        assert response.json()["title"] == f"By {principal}"
    else:
        assert response.status_code == 403


@pytest.mark.parametrize("principal", PRINCIPALS)
def test_hard_delete_owner_session_only_matrix(harness: dict[str, Any], principal: str) -> None:
    """Hard delete: Owner session only — every token scope is 403."""
    client: TestClient = harness["client"]
    item_id = harness["item_id"]
    response = client.request(
        "DELETE",
        f"/items/{item_id}",
        headers=headers_for(harness, principal, mutation=True),
    )
    if principal == "session":
        assert response.status_code == 204, response.text
        assert client.get(f"/items/{item_id}").status_code == 404
    else:
        assert response.status_code == 403
        assert client.get(f"/items/{item_id}").status_code == 200


def test_duplicate_check_miss_by_caller(harness: dict[str, Any]) -> None:
    """Miss: add-only {exists:false} only; write/session carry item_id=null."""
    client: TestClient = harness["client"]
    for principal, expected in (
        ("add", {"exists": False}),
        ("write", {"exists": False, "item_id": None}),
        ("session", {"exists": False, "item_id": None}),
    ):
        response = client.post(
            "/imports/duplicate-check",
            json={"sha256": "00" * 32},
            headers=headers_for(harness, principal),
        )
        assert response.status_code == 200, (principal, response.text)
        assert response.json() == expected


def test_duplicate_check_trashed_item_exists(
    harness: dict[str, Any], migrated_engine: Engine
) -> None:
    """Trashed Items still exist for dup-check; only privileged callers see the id."""
    with migrated_engine.begin() as conn:
        conn.execute(
            items.update()
            .where(items.c.id == harness["item_id"])
            .values(deleted_at=datetime.now(UTC))
        )
    client: TestClient = harness["client"]
    add = client.post(
        "/imports/duplicate-check",
        json={"sha256": harness["sha256"]},
        headers=headers_for(harness, "add"),
    )
    assert add.status_code == 200
    assert add.json() == {"exists": True}
    assert harness["item_id"] not in add.text
    for principal in ("write", "session"):
        response = client.post(
            "/imports/duplicate-check",
            json={"sha256": harness["sha256"]},
            headers=headers_for(harness, principal),
        )
        assert response.status_code == 200, (principal, response.text)
        assert response.json() == {"exists": True, "item_id": harness["item_id"]}


@pytest.mark.parametrize(
    "bad_sha",
    ["", "xyz", "a" * 63, "a" * 65, "g" * 64, "ab" * 31 + "a", 123, None],
)
def test_duplicate_check_malformed_sha_is_422(harness: dict[str, Any], bad_sha: object) -> None:
    """Malformed sha256 (not 64-hex) is a 422 for add-capable callers."""
    for principal in ("add", "write", "session"):
        response = harness["client"].post(
            "/imports/duplicate-check",
            json={"sha256": bad_sha},
            headers=headers_for(harness, principal),
        )
        assert response.status_code == 422, (principal, bad_sha, response.text)


def test_duplicate_check_uppercase_hex_and_anon(harness: dict[str, Any]) -> None:
    """Uppercase 64-hex normalizes to the stored lowercase sha; anon is 401."""
    client: TestClient = harness["client"]
    assert (
        client.post(
            "/imports/duplicate-check",
            json={"sha256": harness["sha256"]},
            headers=headers_for(harness, "write"),
        ).status_code
        == 200
    )
    upper = client.post(
        "/imports/duplicate-check",
        json={"sha256": harness["sha256"].upper()},
        headers=headers_for(harness, "write"),
    )
    assert upper.json() == {"exists": True, "item_id": harness["item_id"]}
    anon = TestClient(
        harness["client"].app,
        base_url="https://testserver",  # type: ignore[attr-defined]
    )
    assert (
        anon.post("/imports/duplicate-check", json={"sha256": harness["sha256"]}).status_code == 401
    )


def test_find_item_by_sha256_service(harness: dict[str, Any], migrated_engine: Engine) -> None:
    """Ingest service seam: hit/miss/trashed lookup by sha256 (incl. trashed)."""
    found = find_item_by_sha256(migrated_engine, harness["sha256"])
    assert found is not None
    assert str(found["id"]) == harness["item_id"]
    assert find_item_by_sha256(migrated_engine, "00" * 32) is None
    with migrated_engine.begin() as conn:
        conn.execute(
            items.update()
            .where(items.c.id == harness["item_id"])
            .values(deleted_at=datetime.now(UTC))
        )
    trashed = find_item_by_sha256(migrated_engine, harness["sha256"])
    assert trashed is not None
    assert str(trashed["id"]) == harness["item_id"]
