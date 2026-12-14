"""Search HTTP seam: auth gating, CSRF, reserved-field errors, SmartFolder CRUD+run."""

import json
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
from nagame.store import new_ulid
from nagame.tables import item_tags, items, tags

PASSWORD = "correct horse battery staple"


@pytest.fixture(autouse=True)
def clean_proj(migrated_engine: Engine) -> None:
    """Truncate projection + SmartFolders between API tests."""
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE smart_folders, item_tags, item_folders, items, tags "
                "RESTART IDENTITY CASCADE"
            )
        )


@pytest.fixture()
def make_client(
    clean_auth_db: sessionmaker[Session], database_url: str, tmp_path: Path, library_path: Path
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


def login(client: TestClient) -> Any:
    """Log alice in via HTTP."""
    response = client.post("/auth/login", json={"username": "alice", "password": PASSWORD})
    assert response.status_code == 200, response.text
    return response


def make_token(client: TestClient, scope: str = "read", name: str = "script") -> dict[str, Any]:
    """Create a token through the session+CSRF HTTP path; return its JSON."""
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    response = client.post(
        "/auth/tokens",
        json={"name": name, "scope": scope},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture()
def seeded_item(migrated_engine: Engine) -> str:
    """One tagged Item in the projection; returns its id."""
    item_id = new_ulid()
    tag_id = new_ulid()
    now = datetime.now(UTC)
    with migrated_engine.begin() as conn:
        conn.execute(insert(tags).values(id=tag_id, name="cabin"))
        conn.execute(
            insert(items).values(
                id=item_id,
                sha256="ab" * 32,
                ext="jpg",
                mime="image/jpeg",
                size_bytes=1234,
                title="Lake Cabin",
                submitted_filename="lake.jpg",
                filename_mismatch=False,
                width=100,
                height=50,
                favorite=True,
                provenance=[{"origin_url": "https://example.com/lake"}],
                media={"kind": "image", "previewable": True},
                folder_ids=[],
                created_at=now,
                imported_at=now,
            )
        )
        conn.execute(
            insert(item_tags).values(
                item_id=item_id, tag_id=tag_id, source="user", term_at_write="cabin"
            )
        )
    return item_id


def query_ast(field: str = "keyword", value: Any = "lake") -> dict[str, Any]:
    """One canonical AST with a single cond."""
    return {
        "schema_version": 1,
        "scope": {"kind": "library"},
        "all": [
            {"field": field, "op": "contains" if field == "keyword" else "any", "value": value}
        ],
        "any": [],
        "none": [],
    }


def test_search_and_facets_auth_and_scopes(
    make_client: Callable[..., TestClient],
    clean_auth_db: sessionmaker[Session],
    seeded_item: str,
) -> None:
    make_owner(clean_auth_db)
    client = make_client()
    assert client.post("/search", json={"query": query_ast()}).status_code == 401

    login(client)
    response = client.post("/search", json={"query": query_ast()})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["id"] == seeded_item
    assert body["items"][0]["tags"] == ["cabin"]

    facets = client.post("/search/facets", json={"query": query_ast()})
    assert facets.status_code == 200, facets.text
    assert facets.json()["tags"] == [{"value": "cabin", "count": 1}]

    get_facets = client.get("/search/facets", params={"query": json.dumps(query_ast())})
    assert get_facets.status_code == 200, get_facets.text
    assert get_facets.json()["total"] == 1

    read_token = make_token(client, scope="read")
    token_client = make_client()
    headers = {"Authorization": f"Bearer {read_token['token']}"}
    assert (
        token_client.post("/search", json={"query": query_ast()}, headers=headers).status_code
        == 200
    )
    forbidden = token_client.post(
        "/smart-folders",
        json={"name": "Cabins", "query": query_ast("tags", ["cabin"])},
        headers=headers,
    )
    assert forbidden.status_code == 403


def test_get_item_by_id_auth_and_404(
    make_client: Callable[..., TestClient],
    clean_auth_db: sessionmaker[Session],
    seeded_item: str,
) -> None:
    """GET /items/{id} (#11 read path): read-scope, 401 unauthenticated, 404 unknown."""
    make_owner(clean_auth_db)
    client = make_client()
    assert client.get(f"/items/{seeded_item}").status_code == 401
    login(client)
    response = client.get(f"/items/{seeded_item}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == seeded_item
    assert body["title"] == "Lake Cabin"
    assert body["tags"] == ["cabin"]
    assert client.get(f"/items/{new_ulid()}").status_code == 404


def test_smart_folder_http_crud_run_and_csrf(
    make_client: Callable[..., TestClient],
    clean_auth_db: sessionmaker[Session],
    seeded_item: str,
) -> None:
    make_owner(clean_auth_db)
    client = make_client()
    login(client)
    payload = {"name": "Cabins", "query": query_ast("tags", ["cabin"])}
    # Session mutation without CSRF is refused (Kist rule).
    assert client.post("/smart-folders", json=payload).status_code == 403
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    created = client.post("/smart-folders", json=payload, headers={"X-CSRF-Token": csrf})
    assert created.status_code == 201, created.text
    record = created.json()
    assert record["cached_count"] == 1
    assert record["query"]["schema_version"] == 1

    assert client.get("/smart-folders").json()[0]["id"] == record["id"]
    assert client.get(f"/smart-folders/{record['id']}").status_code == 200
    run = client.post(f"/smart-folders/{record['id']}/run", json={})
    assert run.status_code == 200, run.text
    assert run.json()["total"] == 1
    assert run.json()["items"][0]["id"] == seeded_item

    assert (
        client.delete(f"/smart-folders/{record['id']}", headers={"X-CSRF-Token": csrf}).status_code
        == 204
    )
    assert client.get(f"/smart-folders/{record['id']}").status_code == 404
    assert client.post(f"/smart-folders/{record['id']}/run", json={}).status_code == 404


def test_smart_folder_refresh_scopes_csrf_stale_and_pure_run(
    make_client: Callable[..., TestClient],
    clean_auth_db: sessionmaker[Session],
    seeded_item: str,
    migrated_engine: Engine,
) -> None:
    """#26: refresh is write+CSRF; stale computed on read; run never writes."""
    make_owner(clean_auth_db)
    client = make_client()
    login(client)
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    headers = {"X-CSRF-Token": csrf}
    created = client.post(
        "/smart-folders",
        json={"name": "Cabins", "query": query_ast("tags", ["cabin"])},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    record = created.json()
    assert record["cached_count"] == 1 and record["live_count"] == 1
    assert record["count_stale"] is False and record["count_refreshed_at"] is not None
    sid = record["id"]

    # 403 matrix: unauthenticated 401; read token 403; session without CSRF 403.
    assert make_client().post(f"/smart-folders/{sid}/refresh").status_code == 401
    read_raw = make_token(client, "read")["token"]
    assert (
        client.post(
            f"/smart-folders/{sid}/refresh", headers={"Authorization": f"Bearer {read_raw}"}
        ).status_code
        == 403
    )
    assert client.post(f"/smart-folders/{sid}/refresh").status_code == 403

    # Write token (Bearer, CSRF-exempt) refreshes fine.
    write_raw = make_token(client, "write")["token"]
    refreshed = client.post(
        f"/smart-folders/{sid}/refresh", headers={"Authorization": f"Bearer {write_raw}"}
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["cached_count"] == 1 and refreshed.json()["count_stale"] is False

    # Underlying change: stale flips on read; run stays pure (cached untouched).
    now = datetime.now(UTC)
    with migrated_engine.begin() as conn:
        conn.execute(
            insert(items).values(
                id=new_ulid(),
                sha256="cd" * 32,
                ext="jpg",
                mime="image/jpeg",
                size_bytes=5,
                title="Second Cabin",
                submitted_filename="cabin2.jpg",
                filename_mismatch=False,
                provenance=[],
                media={},
                folder_ids=[],
                created_at=now,
                imported_at=now,
            )
        )
        conn.execute(
            insert(item_tags).values(
                item_id=conn.execute(
                    text("SELECT id FROM items WHERE sha256 = :s"), {"s": "cd" * 32}
                ).scalar_one(),
                tag_id=conn.execute(text("SELECT id FROM tags WHERE name = 'cabin'")).scalar_one(),
                source="user",
                term_at_write="cabin",
            )
        )
    fetched = client.get(f"/smart-folders/{sid}").json()
    assert fetched["live_count"] == 2 and fetched["cached_count"] == 1
    assert fetched["count_stale"] is True
    assert client.get("/smart-folders").json()[0]["count_stale"] is True

    run = client.post(f"/smart-folders/{sid}/run", json={})
    assert run.status_code == 200, run.text
    body = run.json()
    assert body["total"] == 2 and body["live_count"] == 2
    assert body["smart_folder"]["cached_count"] == 1  # run did not refresh
    assert body["smart_folder"]["count_stale"] is True

    # Session + CSRF refresh persists; unknown id 404s.
    done = client.post(f"/smart-folders/{sid}/refresh", headers=headers)
    assert done.status_code == 200, done.text
    assert done.json()["cached_count"] == 2 and done.json()["count_stale"] is False
    assert done.json()["count_refreshed_at"] is not None
    assert client.post(f"/smart-folders/{new_ulid()}/refresh", headers=headers).status_code == 404


def test_search_http_errors(
    make_client: Callable[..., TestClient],
    clean_auth_db: sessionmaker[Session],
    seeded_item: str,
) -> None:
    _ = seeded_item
    make_owner(clean_auth_db)
    client = make_client()
    login(client)
    reserved = client.post(
        "/search",
        json={"query": query_ast("color", {"lab": [0.1, 0.2, 0.3]})},
    )
    assert reserved.status_code == 422, reserved.text
    assert reserved.json()["detail"]["code"] == "unsupported_field"

    bad_version = client.post("/search", json={"query": {**query_ast(), "schema_version": 99}})
    assert bad_version.status_code == 422

    bad_cursor = client.post("/search", json={"query": query_ast(), "cursor": "bogus"})
    assert bad_cursor.status_code == 422

    # Relative-date `last` (#30): valid window matches the just-seeded item;
    # bad amount/unit/extra-key shapes are 422 validation errors.
    def last_ast(value: object) -> dict:
        """AST with one date_added/last cond."""
        return {
            "schema_version": 1,
            "scope": {"kind": "library"},
            "all": [{"field": "date_added", "op": "last", "value": value}],
            "any": [],
            "none": [],
        }

    ok_last = client.post("/search", json={"query": last_ast({"amount": 1, "unit": "day"})})
    assert ok_last.status_code == 200, ok_last.text
    assert ok_last.json()["total"] == 1
    for bad_value in [
        {"amount": 0, "unit": "day"},
        {"amount": True, "unit": "day"},
        {"amount": 1, "unit": "hour"},
        {"amount": 1, "unit": "day", "extra": 1},
    ]:
        bad_last = client.post("/search", json={"query": last_ast(bad_value)})
        assert bad_last.status_code == 422, bad_last.text


def test_folder_crud_endpoints(
    make_client: Callable[..., TestClient], clean_auth_db: sessionmaker[Session]
) -> None:
    """P7: create/rename/move/delete Folders over the API (write+CSRF)."""
    make_owner(clean_auth_db)
    client = make_client()
    login(client)
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    headers = {"X-CSRF-Token": csrf}

    # Read token cannot create; session without CSRF cannot create.
    read_raw = make_token(client, "read")["token"]
    assert (
        client.post(
            "/folders", json={"name": "Nope"}, headers={"Authorization": f"Bearer {read_raw}"}
        ).status_code
        == 403
    )
    assert client.post("/folders", json={"name": "Nope"}).status_code == 403

    created = client.post("/folders", json={"name": "Trips"}, headers=headers)
    assert created.status_code == 201, created.text
    trips = created.json()
    assert trips["path"] == "Trips" and trips["parent_id"] is None

    child = client.post(
        "/folders", json={"name": "Japan", "parent_id": trips["id"]}, headers=headers
    )
    assert child.status_code == 201, child.text
    japan = child.json()
    assert japan["path"] == "Trips/Japan"

    renamed = client.patch(f"/folders/{japan['id']}", json={"name": "Kyoto"}, headers=headers)
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["path"] == "Trips/Kyoto"

    moved = client.patch(f"/folders/{japan['id']}", json={"parent_id": None}, headers=headers)
    assert moved.status_code == 200, moved.text
    assert moved.json()["path"] == "Kyoto" and moved.json()["parent_id"] is None

    # Non-empty parent cannot be deleted (422); leaf delete is 204, then 404.
    assert (
        client.post(
            "/folders", json={"name": "Sub", "parent_id": trips["id"]}, headers=headers
        ).status_code
        == 201
    )
    blocked = client.delete(f"/folders/{trips['id']}", headers=headers)
    assert blocked.status_code == 422, blocked.text
    gone = client.delete(f"/folders/{japan['id']}", headers=headers)
    assert gone.status_code == 204, gone.text
    assert client.delete(f"/folders/{japan['id']}", headers=headers).status_code == 404
    paths = [folder["path"] for folder in client.get("/folders").json()]
    assert "Kyoto" not in paths and "Trips" in paths


def test_lock_errors_map_409_503_on_folder_and_smart_folder_writes(
    make_client: Callable[..., TestClient],
    clean_auth_db: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LockReentry 409 / LockTimeout 503 via folder + smart-folder mappers."""
    from nagame import search as search_service
    from nagame.store import LockReentryError, LockTimeoutError

    def _reentry(*args: object, **kwargs: object) -> Any:
        raise LockReentryError("lock already held")

    def _timeout(*args: object, **kwargs: object) -> Any:
        raise LockTimeoutError("timed out waiting for lock")

    make_owner(clean_auth_db)
    client = make_client()
    login(client)
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    headers = {"X-CSRF-Token": csrf}
    monkeypatch.setattr("nagame.search_api.taxonomy_service.create_folder", _reentry)
    resp = client.post("/folders", json={"name": "Trips"}, headers=headers)
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["code"] == "lock_conflict"
    monkeypatch.setattr("nagame.search_api.taxonomy_service.create_folder", _timeout)
    resp2 = client.post("/folders", json={"name": "Trips"}, headers=headers)
    assert resp2.status_code == 503, resp2.text
    assert resp2.json()["detail"]["code"] == "lock_timeout"
    monkeypatch.setattr(search_service, "create_smart_folder", _timeout)
    resp3 = client.post("/smart-folders", json={"name": "X", "query": query_ast()}, headers=headers)
    assert resp3.status_code == 503, resp3.text


def test_smart_folder_refresh_refuses_at_critical_disk(
    make_client: Callable[..., TestClient],
    clean_auth_db: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refresh is a write: critical disk -> 507 before any service call."""
    import nagame.deps as deps_module
    from nagame import search as search_service
    from nagame.imports import DiskCriticalError

    calls: list[object] = []

    def _critical(_path: Any) -> None:
        raise DiskCriticalError("critical")

    def _refresh(*args: object, **kwargs: object) -> Any:
        calls.append(args)
        raise AssertionError("refresh must not run")

    monkeypatch.setattr(deps_module, "ensure_disk_capacity", _critical)
    monkeypatch.setattr(search_service, "refresh_smart_folder", _refresh)
    make_owner(clean_auth_db)
    client = make_client()
    login(client)
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    resp = client.post(f"/smart-folders/{new_ulid()}/refresh", headers={"X-CSRF-Token": csrf})
    assert resp.status_code == 507, resp.text
    assert calls == []
