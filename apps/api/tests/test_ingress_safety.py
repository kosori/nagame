"""Ingress safety seam (#33): disk preflight, spool cap, projected-GB honesty.

Refusals must happen BEFORE any staging file exists (disk_usage injection
seams); already-staged bytes are fit-only checked (never double-counted);
dry-run projection counts new-Item bytes only once hashed.
"""

import asyncio
import struct
import zipfile
from collections.abc import Callable, Mapping, MutableMapping
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from nagame import auth_service
from nagame.config import Settings
from nagame.imports import (
    DiskCriticalError,
    UploadTooLargeError,
    ZipLimits,
    ensure_fits_in_free,
    import_from_url,
    import_upload,
    import_zip,
)
from nagame.ingest import build_plan, execute_import
from nagame.main import UploadSizeCapMiddleware, create_app
from nagame.tables import items


def png_bytes(size: int = 2000, fill: bytes = b"\x00") -> bytes:
    """PNG-ish payload of exactly `size` bytes."""
    ihdr = struct.pack(">IIBBBBB", 3, 5, 8, 2, 0, 0, 0)
    head = (
        b"\x89PNG\r\n\x1a\n" + struct.pack(">I", len(ihdr)) + b"IHDR" + ihdr + b"\x00\x00\x00\x00"
    )
    return (head + fill * size)[:size]


@pytest.fixture(autouse=True)
def clean_db(migrated_engine: Engine) -> None:
    """Truncate projection + auth tables between tests."""
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE item_tags, item_folders, item_ai_state, embeddings, "
                "item_text, tag_group_members, jobs, events, items, folders, "
                "tags, tag_aliases, tag_groups, models, smart_folders, users, "
                "sessions, api_tokens RESTART IDENTITY CASCADE"
            )
        )


def item_count(engine: Engine) -> int:
    """Projection row count."""
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(items)).scalar() or 0


def staging_files(library: Path) -> list[Path]:
    """Files left anywhere under library/staging."""
    root = library / "staging"
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.is_dir() else []


def staging_children(library: Path) -> list[Path]:
    """Anything left under library/staging (dirs included)."""
    root = library / "staging"
    return sorted(root.rglob("*")) if root.is_dir() else []


def make_zip(path: Path, entries: dict[str, bytes]) -> Path:
    """Write a deflated zip archive with the given entries."""
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


# --- fit-only (already-staged bytes never double-counted) -------------------


def test_fit_only_check_refuses_only_at_critical_actual_usage(library_path: Path) -> None:
    """84% actual passes with staged bytes on disk; 85% refuses."""
    status = ensure_fits_in_free(library_path, 1600, usage=(10_000, 8400, 1600))
    assert status.level == "warn"
    with pytest.raises(DiskCriticalError):
        ensure_fits_in_free(library_path, 1600, usage=(10_000, 8500, 1500))


def test_upload_at_84pct_disk_lands_fit_only(migrated_engine: Engine, library_path: Path) -> None:
    """Regression: staged bytes already counted in usage must not re-refuse the land."""
    outcome = import_upload(
        [png_bytes(2000)],
        "shot.png",
        library_path,
        migrated_engine,
        disk_usage=(10_000, 8400, 1600),
    )
    assert outcome.result.new_items == 1
    assert item_count(migrated_engine) == 1
    assert staging_files(library_path) == []


def test_declared_upload_refused_before_any_staging_write(
    migrated_engine: Engine, library_path: Path
) -> None:
    """Declared Content-Length crossing critical refuses before the stream is read."""
    consumed: list[bytes] = []

    def chunks():
        consumed.append(b"x")
        yield png_bytes(100)

    with pytest.raises(DiskCriticalError):
        import_upload(
            chunks(),
            "shot.png",
            library_path,
            migrated_engine,
            declared_bytes=2000,
            disk_usage=(10_000, 8000, 2000),
        )
    assert consumed == []
    assert staging_children(library_path) == []
    assert item_count(migrated_engine) == 0


def test_chunked_no_declared_oversize_aborts_mid_stream_and_cleans(
    migrated_engine: Engine, library_path: Path
) -> None:
    """No declared length: streaming cap aborts mid-stream, later chunks unread."""
    seen: list[int] = []

    def chunks():
        for i in range(5):
            seen.append(i)
            yield b"x" * 600

    with pytest.raises(UploadTooLargeError):
        import_upload(chunks(), "big.png", library_path, migrated_engine, max_bytes=1000)
    assert seen == [0, 1]  # aborted as soon as the cap was crossed
    assert staging_children(library_path) == []
    assert item_count(migrated_engine) == 0


# --- URL declared-length preflight ------------------------------------------


class FakeResponse:
    """Transport seam double recording body consumption."""

    def __init__(self, headers: dict[str, str], chunks: list[bytes]) -> None:
        self.status = 200
        self.headers: Mapping[str, str] = headers
        self._chunks = chunks
        self.body_consumed = False

    @property
    def body(self) -> Any:
        """Yield chunks, marking consumption."""
        for chunk in self._chunks:
            self.body_consumed = True
            yield chunk

    def close(self) -> None:
        """No-op close."""
        return None


def test_url_declared_length_disk_refusal_before_body_streaming(
    migrated_engine: Engine, library_path: Path
) -> None:
    """Remote Content-Length crossing critical refuses before body bytes stream."""
    response = FakeResponse({"content-length": "2000"}, [png_bytes(100)])

    def transport(url: str, ips: list[str], ct: float, rt: float) -> FakeResponse:
        return response

    def resolver(host: str, port: int) -> list[str]:
        return ["93.184.216.34"]

    with pytest.raises(DiskCriticalError):
        import_from_url(
            "http://example.com/shot.png",
            library_path,
            migrated_engine,
            resolver=resolver,
            transport=transport,
            disk_usage=(10_000, 8000, 2000),
        )
    assert not response.body_consumed
    assert staging_children(library_path) == []
    assert item_count(migrated_engine) == 0


# --- zip declared-size precheck ----------------------------------------------


def test_zip_declared_size_refused_before_extraction(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Sum of ZipInfo.file_size crossing critical refuses before any extraction."""
    archive = make_zip(tmp_path / "a.zip", {"big.png": png_bytes(2000)})
    with pytest.raises(DiskCriticalError):
        import_zip(
            archive,
            library_path,
            migrated_engine,
            disk_usage=(10_000, 8000, 2000),
        )
    assert staging_children(library_path) == []
    assert item_count(migrated_engine) == 0


def test_zip_declared_size_lie_still_streaming_capped(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Central-directory file_size understated: no oversized Item lands, staging clean."""
    archive = make_zip(tmp_path / "lie.zip", {"big.png": png_bytes(5000, b"A")})
    raw = bytearray(archive.read_bytes())
    cd = raw.find(b"PK\x01\x02")
    struct.pack_into("<I", raw, cd + 24, 10)  # central file_size lie
    lh = raw.find(b"PK\x03\x04")
    struct.pack_into("<I", raw, lh + 18, 10)  # local file_size lie
    archive.write_bytes(bytes(raw))
    outcome = import_zip(
        archive,
        library_path,
        migrated_engine,
        limits=ZipLimits(max_uncompressed_bytes=1000),
    )
    assert outcome.result.new_items == 0
    assert outcome.result.errors
    assert item_count(migrated_engine) == 0
    assert staging_children(library_path) == []


# --- execute_import internal guard -------------------------------------------


def test_execute_import_critical_disk_refuses_before_publish(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Direct execute_import (CLI/watcher path) refuses at critical before rename."""
    source = tmp_path / "shot.png"
    source.write_bytes(png_bytes(2000))
    with pytest.raises(DiskCriticalError):
        execute_import(source, library_path, migrated_engine, disk_usage=(1000, 900, 100))
    assert item_count(migrated_engine) == 0
    assert staging_files(library_path) == []


# --- dry-run projected-GB honesty --------------------------------------------


def test_dry_run_projected_counts_new_bytes_only_when_hashed(tmp_path: Path) -> None:
    """Hashed plan: projected = new-item bytes; duplicates carry bytes + total."""
    tree = tmp_path / "tree"
    tree.mkdir()
    unique = png_bytes(2_000_000, b"u")
    dup = png_bytes(1_000_000, b"d")
    (tree / "new.png").write_bytes(unique)
    (tree / "orig.png").write_bytes(dup)
    (tree / "copy.png").write_bytes(dup)

    plan = build_plan(tree, engine=None, hash_files=True)
    as_dict = plan.to_dict()
    assert as_dict["total_bytes"] == 4_000_000
    assert as_dict["duplicate_bytes"] == 1_000_000
    assert as_dict["projected_gb"] == 0.003
    assert as_dict["projected_basis"] == "new_bytes_hashed"
    assert len(as_dict["duplicates"]) == 1
    assert as_dict["duplicates"][0]["bytes"] == 1_000_000


def test_dry_run_unhashed_projected_is_total_upper_bound(tmp_path: Path) -> None:
    """Unhashed plan cannot know duplicates: projected = total, basis says so."""
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "a.png").write_bytes(png_bytes(2_000_000, b"u"))
    (tree / "b.png").write_bytes(png_bytes(1_000_000, b"d"))

    as_dict = build_plan(tree, engine=None, hash_files=False).to_dict()
    assert as_dict["total_bytes"] == 3_000_000
    assert as_dict["duplicate_bytes"] == 0
    assert as_dict["projected_gb"] == 0.003
    assert as_dict["projected_basis"] == "total_unhashed_upper_bound"


# --- spool middleware (header-only, body unread) ------------------------------


class _InnerApp:
    """ASGI inner app recording invocation."""

    def __init__(self) -> None:
        self.called = False

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        """Record the call and answer 200."""
        self.called = True
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/plain")],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})


def _scope(method: str, path: str, headers: list[tuple[bytes, bytes]]) -> dict[str, Any]:
    """Minimal HTTP ASGI scope."""
    return {"type": "http", "method": method, "path": path, "headers": headers, "query_string": b""}


def test_upload_middleware_413_without_reading_body() -> None:
    """Content-Length over cap+overhead on upload: 413, handler and body untouched."""
    inner = _InnerApp()
    cap = 1000 + 1024 * 1024
    middleware = UploadSizeCapMiddleware(inner, cap)
    sent: list[MutableMapping[str, Any]] = []

    async def receive() -> MutableMapping[str, Any]:
        raise AssertionError("middleware must not read the body")

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    scope = _scope(
        "POST", "/imports/upload", [(b"host", b"x"), (b"content-length", str(cap + 1).encode())]
    )
    asyncio.run(middleware(scope, receive, send))
    assert not inner.called
    assert sent[0]["status"] == 413


def test_upload_middleware_passes_chunked_and_other_paths() -> None:
    """No Content-Length (chunked) and non-upload paths reach the handler."""
    inner = _InnerApp()
    middleware = UploadSizeCapMiddleware(inner, 1000)
    sent: list[MutableMapping[str, Any]] = []

    async def receive() -> MutableMapping[str, Any]:
        return {"type": "http.request", "body": b""}

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    asyncio.run(middleware(_scope("POST", "/imports/upload", []), receive, send))
    assert inner.called
    inner.called = False
    asyncio.run(
        middleware(
            _scope("POST", "/imports/url", [(b"content-length", b"999999999")]),
            receive,
            send,
        )
    )
    assert inner.called


def test_upload_middleware_wired_in_create_app(database_url: str, tmp_path: Path) -> None:
    """create_app enforces the cap before auth/handler: oversized CL answers 413."""
    settings = Settings(database_url=database_url, library_path=str(tmp_path), upload_max_bytes=10)
    client = TestClient(create_app(settings))
    big = b"x" * (1024 * 1024 + 100)
    response = client.post("/imports/upload", files={"file": ("big.png", big)})
    assert response.status_code == 413, response.text
    response = client.post("/imports/zip", files={"file": ("big.zip", big)})
    assert response.status_code == 413, response.text


# --- metadata-write disk guards -----------------------------------------------


def _query_ast() -> dict[str, Any]:
    """Minimal valid search AST for SmartFolder creation."""
    return {
        "schema_version": 1,
        "scope": {"kind": "library"},
        "all": [{"field": "keyword", "op": "contains", "value": "lake"}],
        "any": [],
        "none": [],
    }


@pytest.fixture()
def make_client(
    clean_auth_db: sessionmaker[Session], database_url: str, tmp_path: Path, library_path: Path
) -> Callable[..., TestClient]:
    """Https TestClient against the test DB + temp library."""

    def _make(**overrides: object) -> TestClient:
        settings = Settings(
            database_url=database_url,
            library_path=str(library_path),
            **overrides,  # type: ignore[arg-type]
        )
        return TestClient(create_app(settings), base_url="https://testserver")

    return _make


def test_folder_and_smartfolder_writes_refuse_507_at_critical(
    make_client: Callable[..., TestClient],
    clean_auth_db: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Folder CRUD + SmartFolder create/delete refuse 507 at critical; reads pass."""
    import nagame.deps as deps_module
    from nagame.imports import DiskCriticalError

    with clean_auth_db() as db:
        owner = auth_service.create_owner(db, "alice", "correct horse battery staple")
        _, raw = auth_service.create_api_token(db, owner, "writer", "write")
    headers = {"Authorization": f"Bearer {raw}"}
    client = make_client()
    folder = client.post("/folders", json={"name": "Photos"}, headers=headers)
    assert folder.status_code == 201, folder.text
    folder_id = folder.json()["id"]
    smart = client.post(
        "/smart-folders", json={"name": "Lakes", "query": _query_ast()}, headers=headers
    )
    assert smart.status_code == 201, smart.text
    smart_id = smart.json()["id"]

    def _critical(_path: Any) -> None:
        raise DiskCriticalError("library disk is critical; import refused")

    monkeypatch.setattr(deps_module, "ensure_disk_capacity", _critical)
    assert client.get("/folders", headers=headers).status_code == 200  # read unaffected
    assert client.get("/smart-folders", headers=headers).status_code == 200
    assert client.post("/folders", json={"name": "X"}, headers=headers).status_code == 507
    patched = client.patch(f"/folders/{folder_id}", json={"name": "Y"}, headers=headers)
    assert patched.status_code == 507, patched.text
    deleted = client.delete(f"/folders/{folder_id}", headers=headers)
    assert deleted.status_code == 507, deleted.text
    create = client.post(
        "/smart-folders", json={"name": "Z", "query": _query_ast()}, headers=headers
    )
    assert create.status_code == 507, create.text
    drop = client.delete(f"/smart-folders/{smart_id}", headers=headers)
    assert drop.status_code == 507, drop.text


# --- spool dir on the library volume ------------------------------------------


def test_library_init_creates_tmp_spool_dir(library_path: Path) -> None:
    """execute_import library init ensures .tmp exists beside staging/items."""
    from nagame.store import ensure_library_dirs

    ensure_library_dirs(library_path)
    assert (library_path / ".tmp").is_dir()
    assert (library_path / "items").is_dir()
    assert (library_path / "staging").is_dir()


def test_app_startup_creates_tmp_spool_on_fresh_volume(database_url: str, tmp_path: Path) -> None:
    """Fresh library dir: lifespan startup creates .tmp so first upload spool works."""
    fresh = tmp_path / "fresh-library"
    settings = Settings(database_url=database_url, library_path=str(fresh))
    with TestClient(create_app(settings), base_url="https://testserver") as client:
        assert (fresh / ".tmp").is_dir()
        assert client.get("/healthz").status_code == 200


def test_worker_main_creates_tmp_spool_on_fresh_volume(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Worker main start ensures library dirs incl. .tmp before the loop."""
    from nagame import worker as worker_module

    fresh = tmp_path / "worker-library"
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("LIBRARY_PATH", str(fresh))
    monkeypatch.setenv("INBOX_WATCH", "false")
    monkeypatch.setattr(worker_module, "run_loop", lambda *a, **k: None)
    worker_module.main()
    assert (fresh / ".tmp").is_dir()


def test_zip_staged_inside_library_at_84pct_lands(
    migrated_engine: Engine, library_path: Path
) -> None:
    """Staged zip bytes already in usage: projected excludes the staged copy."""
    import os

    staging = library_path / "staging" / "incoming-x"
    staging.mkdir(parents=True)
    archive = make_zip(staging / "a.zip", {"blob.bin": os.urandom(1600)})
    # 84% used incl. the ~1.6KB staged zip; declared ~1.6KB would cross 85
    # if double-counted, but net-new after zip removal stays at 84%.
    outcome = import_zip(
        archive,
        library_path,
        migrated_engine,
        disk_usage=(10_000, 8400, 1600),
    )
    assert outcome.result.new_items == 1
    assert item_count(migrated_engine) == 1


def test_execute_import_critical_refuses_before_folder_creation(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Entry guard after build_plan: critical disk creates no Folders."""
    from nagame.store import load_registry
    from nagame.tables import folders as folders_table

    source = tmp_path / "tree" / "sub"
    source.mkdir(parents=True)
    (source / "shot.png").write_bytes(png_bytes(2000))
    with pytest.raises(DiskCriticalError):
        execute_import(
            tmp_path / "tree", library_path, migrated_engine, disk_usage=(1000, 900, 100)
        )
    with migrated_engine.connect() as conn:
        folder_count = conn.execute(select(func.count()).select_from(folders_table)).scalar()
    assert folder_count == 0
    assert load_registry(library_path)["folders"] == []
    assert item_count(migrated_engine) == 0
