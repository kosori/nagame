"""Imports HTTP seam (#10): auth scopes, caps, generic URL errors, disk refusal."""

import io
import json
import struct
import zipfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from nagame import auth_service, imports
from nagame.config import Settings
from nagame.main import create_app
from nagame.tables import items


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


class FakeResponse:
    """Transport seam double: status/headers/chunked body."""

    def __init__(self, status: int, headers: dict[str, str], chunks: list[bytes]) -> None:
        self.status = status
        self.headers: Mapping[str, str] = headers
        self._chunks = chunks

    @property
    def body(self) -> Any:
        """Yield the canned body chunks."""
        return iter(self._chunks)

    def close(self) -> None:
        """No-op close for the fetcher."""


class FakeTransport:
    """URL -> canned response routing."""

    def __init__(self, routes: dict[str, FakeResponse]) -> None:
        self.routes = routes
        self.calls: list[str] = []

    def __call__(
        self, url: str, ips: list[str], connect_timeout: float, read_timeout: float
    ) -> FakeResponse:
        """Serve the canned route for url."""
        self.calls.append(url)
        return self.routes[url]


def fake_resolver(mapping: dict[str, list[str]]):
    """DNS seam double: hostname -> IPs."""

    def resolve(host: str, port: int) -> list[str]:
        """Resolve from the canned mapping."""
        if host not in mapping:
            raise OSError(f"unknown host {host}")
        return mapping[host]

    return resolve


def make_zip(path: Path, entries: dict[str, bytes]) -> Path:
    """Write a deflated zip archive with the given entry bytes."""
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


PASSWORD = "correct horse battery staple"
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 32 + b"\xff\xd9"


@pytest.fixture(autouse=True)
def clean_db(migrated_engine: Engine) -> None:
    """Truncate projection + auth tables between API tests."""
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE item_tags, item_folders, item_ai_state, embeddings, "
                "item_text, tag_group_members, jobs, events, items, folders, "
                "tags, tag_aliases, tag_groups, models, users, sessions, "
                "api_tokens RESTART IDENTITY CASCADE"
            )
        )


@pytest.fixture()
def factory(clean_auth_db: sessionmaker[Session]) -> sessionmaker[Session]:
    """Session factory over a cleaned auth schema."""
    return clean_auth_db


def make_owner(factory: sessionmaker[Session]) -> None:
    """Seed the single Owner through the service seam."""
    with factory() as db:
        auth_service.create_owner(db, "alice", PASSWORD)


def build_app(database_url: str, library: Path, **overrides: object) -> tuple[FastAPI, TestClient]:
    """App + https TestClient against the test DB and a temp library."""
    settings = Settings(database_url=database_url, library_path=str(library), **overrides)  # type: ignore[arg-type]
    app = create_app(settings)
    return app, TestClient(app, base_url="https://testserver")


@pytest.fixture()
def make_client(
    factory: sessionmaker[Session], database_url: str, tmp_path: Path
) -> Callable[..., TestClient]:
    """Build a TestClient (https so Secure cookies flow) against the test DB."""

    def _make(**overrides: object) -> TestClient:
        _, client = build_app(database_url, tmp_path / "library", **overrides)
        return client

    return _make


def login(client: TestClient) -> Any:
    """Log alice in via HTTP."""
    return client.post("/auth/login", json={"username": "alice", "password": PASSWORD})


def make_token(client: TestClient, scope: str) -> str:
    """Create a scoped token via the session+CSRF path; return the raw value."""
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    response = client.post(
        "/auth/tokens", json={"name": scope, "scope": scope}, headers={"X-CSRF-Token": csrf}
    )
    assert response.status_code == 201, response.text
    return response.json()["token"]


def bearer(token: str) -> dict[str, str]:
    """Authorization header for a raw API token."""
    return {"Authorization": f"Bearer {token}"}


def item_count(engine: Engine) -> int:
    """Projection row count."""
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(items)).scalar() or 0


def staging_files(library: Path) -> list[Path]:
    """Files left anywhere under library/staging."""
    root = library / "staging"
    return [p for p in root.rglob("*") if p.is_file()] if root.is_dir() else []


def test_upload_auth_matrix_and_happy_paths(
    make_client: Callable[..., TestClient],
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    tmp_path: Path,
) -> None:
    """Read token denied, add/write allowed, session needs CSRF, anon 401."""
    make_owner(factory)
    client = make_client()
    assert login(client).status_code == 200
    read_token = make_token(client, "read")
    add_token = make_token(client, "add")
    write_token = make_token(client, "write")
    body = png_bytes()

    def upload(token: str | None = None, client_: TestClient | None = None) -> Any:
        files = {"file": ("shot.png", io.BytesIO(body), "image/png")}
        if token:
            return (client_ or client).post("/imports/upload", files=files, headers=bearer(token))
        return (client_ or client).post("/imports/upload", files=files)

    anon = make_client()
    assert upload(client_=anon).status_code == 401
    assert upload(read_token).status_code == 403  # read scope cannot add
    assert (
        client.post("/imports/upload", files={"file": ("s.png", io.BytesIO(body))}).status_code
        == 403
    )  # session, no CSRF
    ok = upload(add_token)
    assert ok.status_code == 201, ok.text
    payload = ok.json()
    assert payload["new_items"] == 1 and payload["disk_level"] in {"ok", "warn"}
    assert payload["items"][0]["outcome"] == "new"
    # Session + CSRF works; write token works (duplicate provenance).
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    via_session = client.post(
        "/imports/upload",
        files={"file": ("again.png", io.BytesIO(body))},
        headers={"X-CSRF-Token": csrf},
    )
    assert via_session.status_code == 201
    assert via_session.json()["duplicates"] == ["again.png"]
    assert upload(write_token, client_=make_client()).status_code == 201
    assert item_count(migrated_engine) == 1
    assert staging_files(tmp_path / "library") == []


def test_upload_over_cap_413_and_staging_clean(
    make_client: Callable[..., TestClient],
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    tmp_path: Path,
) -> None:
    """Oversized multipart aborts with 413 and leaves no staging or Items."""
    make_owner(factory)
    client = make_client(upload_max_bytes=100)
    assert login(client).status_code == 200
    token = make_token(client, "add")
    response = client.post(
        "/imports/upload",
        files={"file": ("big.png", io.BytesIO(b"x" * 500), "image/png")},
        headers=bearer(token),
    )
    assert response.status_code == 413
    assert response.json()["detail"] == "too_large"
    assert item_count(migrated_engine) == 0
    assert staging_files(tmp_path / "library") == []


def test_url_import_api_happy_and_generic_failures(
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    database_url: str,
    tmp_path: Path,
) -> None:
    """URL import lands via injected transport; every failure is the same 400."""
    make_owner(factory)
    library = tmp_path / "library"
    app, client = build_app(database_url, library, url_max_bytes=1000)
    app.state.url_resolver = fake_resolver({"public.example": ["93.184.216.34"]})
    app.state.url_transport = FakeTransport(
        {
            "http://public.example/pic.png": FakeResponse(
                200, {"Content-Type": "image/png"}, [png_bytes()]
            ),
            "http://public.example/big.png": FakeResponse(
                200, {"Content-Length": "5000"}, [b"x" * 5000]
            ),
        }
    )
    assert login(client).status_code == 200
    read_token = make_token(client, "read")
    add_token = make_token(client, "add")

    denied = client.post(
        "/imports/url", json={"url": "http://public.example/pic.png"}, headers=bearer(read_token)
    )
    assert denied.status_code == 403

    ok = client.post(
        "/imports/url", json={"url": "http://public.example/pic.png"}, headers=bearer(add_token)
    )
    assert ok.status_code == 201, ok.text
    assert ok.json()["new_items"] == 1
    with migrated_engine.connect() as conn:
        row = conn.execute(select(items)).mappings().one()
    assert row["source_url"] == "http://public.example/pic.png"
    assert row["provenance"][0]["source"] == "url_import"

    failures = [
        client.post(
            "/imports/url",
            json={"url": "http://169.254.169.254/latest"},
            headers=bearer(add_token),
        ),
        client.post(
            "/imports/url",
            json={"url": "http://user:pass@public.example/pic.png"},
            headers=bearer(add_token),
        ),
        client.post(
            "/imports/url",
            json={"url": "http://public.example/big.png"},
            headers=bearer(add_token),
        ),
        client.post(
            "/imports/url",
            json={"url": "http://missing.example/x.png"},
            headers=bearer(add_token),
        ),
    ]
    for failure in failures:
        assert failure.status_code == 400, failure.text
        assert failure.json()["detail"] == "url_import_failed"
    assert item_count(migrated_engine) == 1
    assert staging_files(library) == []


def test_zip_import_api_happy_partial_and_whole_rejections(
    make_client: Callable[..., TestClient],
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    tmp_path: Path,
) -> None:
    """Zip endpoint: partial per-entry failures are 201, whole-archive are 422."""
    make_owner(factory)
    client = make_client()
    assert login(client).status_code == 200
    token = make_token(client, "add")

    good = make_zip(
        tmp_path / "good.zip",
        {"a/one.png": png_bytes(1, 1), "../evil.png": png_bytes(9, 9)},
    )
    ok = client.post(
        "/imports/zip",
        files={"file": ("good.zip", io.BytesIO(good.read_bytes()), "application/zip")},
        headers=bearer(token),
    )
    assert ok.status_code == 201, ok.text
    assert ok.json()["new_items"] == 1
    assert ok.json()["errors"] == [{"path": "../evil.png", "reason": "traversal_rejected"}]

    not_zip = client.post(
        "/imports/zip",
        files={"file": ("fake.zip", io.BytesIO(png_bytes()), "application/zip")},
        headers=bearer(token),
    )
    assert not_zip.status_code == 422
    assert not_zip.json()["detail"] == "zip_import_rejected"

    assert (
        client.post(
            "/imports/zip",
            files={"file": ("good.zip", io.BytesIO(good.read_bytes()))},
            headers=bearer(make_token(client, "read")),
        ).status_code
        == 403
    )
    assert item_count(migrated_engine) == 1
    assert staging_files(tmp_path / "library") == []


def test_zip_entry_count_quota_via_settings_is_422(
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    database_url: str,
    tmp_path: Path,
) -> None:
    """Entry-count quota from settings refuses the whole archive with 422."""
    make_owner(factory)
    library = tmp_path / "library"
    _, client = build_app(database_url, library, zip_max_entries=1)
    assert login(client).status_code == 200
    token = make_token(client, "add")
    archive = make_zip(tmp_path / "many.zip", {"a.png": png_bytes(1, 1), "b.png": png_bytes(2, 2)})
    response = client.post(
        "/imports/zip",
        files={"file": ("many.zip", io.BytesIO(archive.read_bytes()))},
        headers=bearer(token),
    )
    assert response.status_code == 422
    assert item_count(migrated_engine) == 0
    assert staging_files(library) == []


def test_upload_disk_critical_is_507(
    make_client: Callable[..., TestClient],
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Disk-critical refusal surfaces as a graceful 507 with no writes."""
    make_owner(factory)
    client = make_client()
    assert login(client).status_code == 200
    token = make_token(client, "add")

    def refuse_critical(*args: object, **kwargs: object) -> Any:
        raise imports.DiskCriticalError("library disk is critical; import refused")

    monkeypatch.setattr(imports, "ensure_disk_capacity", refuse_critical)
    response = client.post(
        "/imports/upload",
        files={"file": ("shot.png", io.BytesIO(png_bytes()))},
        headers=bearer(token),
    )
    assert response.status_code == 507
    assert response.json()["detail"] == "disk_critical"
    assert item_count(migrated_engine) == 0


def test_cli_import_zip(
    migrated_engine: Engine,
    library_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI import-zip is a thin adapter: JSON summary, exit code on errors."""
    from nagame.cli import main as cli_main

    archive = make_zip(tmp_path / "cli.zip", {"one.png": png_bytes(1, 1)})
    monkeypatch.setenv("DATABASE_URL", migrated_engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("LIBRARY_PATH", str(library_path))
    assert cli_main(["import-zip", str(archive)]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["new_items"] == 1
    assert summary["items"][0]["outcome"] == "new"

    bad = tmp_path / "bad.bin"
    bad.write_bytes(b"not a zip")
    assert cli_main(["import-zip", str(bad)]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "zip_import_rejected"


def test_import_lock_errors_map_409_503(
    make_client: Callable[..., TestClient],
    factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lock errors from ingest map 409/503 on upload, not 500."""
    from nagame.store import LockReentryError, LockTimeoutError

    def _timeout(*args: object, **kwargs: object) -> Any:
        raise LockTimeoutError("timed out")

    def _reentry(*args: object, **kwargs: object) -> Any:
        raise LockReentryError("held")

    make_owner(factory)
    client = make_client()
    assert login(client).status_code == 200
    token = make_token(client, "add")
    monkeypatch.setattr("nagame.imports_api.import_upload", _timeout)
    r1 = client.post(
        "/imports/upload",
        files={"file": ("s.png", io.BytesIO(png_bytes()))},
        headers=bearer(token),
    )
    assert r1.status_code == 503, r1.text
    monkeypatch.setattr("nagame.imports_api.import_upload", _reentry)
    r2 = client.post(
        "/imports/upload",
        files={"file": ("s.png", io.BytesIO(png_bytes()))},
        headers=bearer(token),
    )
    assert r2.status_code == 409, r2.text


def test_upload_duplicate_omits_item_id_for_add_only_only(
    make_client: Callable[..., TestClient],
    factory: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    """Add-only: duplicate entry hides item_id; new keeps it. Write/session keep."""
    make_owner(factory)
    client = make_client()
    assert login(client).status_code == 200
    add_token = make_token(client, "add")
    write_token = make_token(client, "write")
    body = png_bytes()

    def upload(token: str | None = None, session_client: bool = False) -> Any:
        files = {"file": ("shot.png", io.BytesIO(body), "image/png")}
        if session_client:
            csrf = client.cookies.get("nagame_csrf")
            assert csrf
            return client.post("/imports/upload", files=files, headers={"X-CSRF-Token": csrf})
        return client.post("/imports/upload", files=files, headers=bearer(token) if token else {})

    first = upload(add_token)
    assert first.status_code == 201, first.text
    assert first.json()["items"][0]["item_id"]  # new-item id kept for add-only
    dup_add = upload(add_token)
    assert dup_add.status_code == 201, dup_add.text
    dup_entry = dup_add.json()["items"][0]
    assert dup_entry["outcome"] == "duplicate" and dup_entry["path"] == "shot.png"
    assert "item_id" not in dup_entry
    dup_write = upload(write_token, session_client=False)
    assert dup_write.json()["items"][0]["item_id"]
    dup_session = upload(session_client=True)
    assert dup_session.json()["items"][0]["item_id"]


def test_zip_duplicate_omits_item_id_for_add_only_only(
    make_client: Callable[..., TestClient],
    factory: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    """Zip: add-only duplicate entries omit item_id; write token keeps it."""
    make_owner(factory)
    client = make_client()
    assert login(client).status_code == 200
    add_token = make_token(client, "add")
    write_token = make_token(client, "write")
    archive = make_zip(tmp_path / "z.zip", {"one.png": png_bytes(1, 1)})

    def zip_upload(token: str) -> Any:
        return client.post(
            "/imports/zip",
            files={"file": ("z.zip", io.BytesIO(archive.read_bytes()), "application/zip")},
            headers=bearer(token),
        )

    first = zip_upload(add_token)
    assert first.status_code == 201, first.text
    assert first.json()["items"][0]["item_id"]
    dup_add = zip_upload(add_token)
    assert dup_add.status_code == 201, dup_add.text
    entry = dup_add.json()["items"][0]
    assert entry["outcome"] == "duplicate"
    assert "item_id" not in entry
    dup_write = zip_upload(write_token)
    assert dup_write.json()["items"][0]["item_id"]
