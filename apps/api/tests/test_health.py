"""Health/readiness seam: liveness never touches DB; readiness checks DB + library."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import nagame.main as main_module
from nagame.config import Settings
from nagame.main import create_app


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    """Client wired to a temp library, no DB anywhere at startup."""
    settings = Settings(library_path=str(tmp_path))
    return TestClient(create_app(settings))


def test_healthz_ok_without_db(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_ok_when_db_and_library_ok(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main_module, "check_database", lambda _settings: None)
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "db": "ok", "library": "ok"}


def test_readyz_503_when_db_down(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_settings: Settings) -> None:
        raise RuntimeError("connection refused")

    monkeypatch.setattr(main_module, "check_database", boom)
    response = client.get("/readyz")
    assert response.status_code == 503


def test_library_path_fixture(library_path: Path) -> None:
    """Service-layer harness: temp library filesystem exists with items/ shard root."""
    assert library_path.is_dir()
    assert (library_path / "items").is_dir()


def test_app_construction_never_touches_db(tmp_path: Path) -> None:
    """No-DB export entrypoint depends on this: create_app() must not connect."""
    settings = Settings(
        database_url="postgresql+psycopg://nagame:bad@127.0.0.1:1/nagame",
        library_path=str(tmp_path),
    )
    app = create_app(settings)
    assert app is not None
