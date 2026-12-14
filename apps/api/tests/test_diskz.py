"""Ops seam (#14+P6): /diskz exposes the #10 disk guardrails for alerting.

Reuses `disk_status` thresholds (75% warn / 85% critical) instead of a second
implementation. `critical` answers 503 so a plain health poller alerts;
`warn` stays 200 but reports level=warn for the check-disk script to escalate.
Unauthenticated callers get coarse `{level}` only; full byte detail needs
read scope (P6).
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

import nagame.main as main_module
from nagame import auth_service
from nagame.config import Settings
from nagame.imports import DiskStatus
from nagame.main import create_app


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    """Client wired to a temp library (near-empty disk -> level ok)."""
    settings = Settings(library_path=str(tmp_path))
    return TestClient(create_app(settings))


def _status(percent: float, level: str) -> DiskStatus:
    return DiskStatus(
        total_bytes=1000,
        used_bytes=int(percent * 10),
        free_bytes=1000 - int(percent * 10),
        used_percent=percent,
        level=level,
    )


def test_diskz_ok_on_empty_disk(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_module, "disk_status", lambda _p: _status(10.0, "ok"))
    response = client.get("/diskz")
    assert response.status_code == 200
    body = response.json()
    assert body == {"level": "ok"}  # unauthenticated: coarse only (P6)


def test_diskz_warn_stays_200_with_level(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main_module, "disk_status", lambda _p: _status(80.0, "warn"))
    response = client.get("/diskz")
    assert response.status_code == 200
    assert response.json() == {"level": "warn"}


def test_diskz_critical_is_503(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_module, "disk_status", lambda _p: _status(90.0, "critical"))
    response = client.get("/diskz")
    assert response.status_code == 503
    assert response.json()["detail"] == {"level": "critical"}


def test_diskz_full_detail_with_read_token(
    clean_auth_db: sessionmaker[Session],
    database_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P6: a read-scoped Bearer token sees full byte detail."""
    with clean_auth_db() as db:
        owner = auth_service.create_owner(db, "alice", "correct horse battery staple")
        _, raw = auth_service.create_api_token(db, owner, "reader", "read")
    settings = Settings(database_url=database_url, library_path=str(tmp_path))
    client = TestClient(create_app(settings), base_url="https://testserver")
    monkeypatch.setattr(main_module, "disk_status", lambda _p: _status(80.0, "warn"))
    response = client.get("/diskz", headers={"Authorization": f"Bearer {raw}"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["level"] == "warn"
    assert body["used_percent"] == 80.0
    assert body["free_bytes"] == 200


@pytest.mark.parametrize(("scope", "full_detail"), [("add", False), ("write", True)])
def test_diskz_detail_follows_read_capability(
    clean_auth_db: sessionmaker[Session],
    database_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scope: str,
    full_detail: bool,
) -> None:
    """#23: add-only tokens degrade to coarse {level}; write keeps full detail."""
    with clean_auth_db() as db:
        owner = auth_service.create_owner(db, "alice", "correct horse battery staple")
        _, raw = auth_service.create_api_token(db, owner, "caller", scope)
    settings = Settings(database_url=database_url, library_path=str(tmp_path))
    client = TestClient(create_app(settings), base_url="https://testserver")
    monkeypatch.setattr(main_module, "disk_status", lambda _p: _status(80.0, "warn"))
    response = client.get("/diskz", headers={"Authorization": f"Bearer {raw}"})
    assert response.status_code == 200, response.text
    body = response.json()
    if full_detail:
        assert body["used_percent"] == 80.0
        assert body["free_bytes"] == 200
    else:
        assert body == {"level": "warn"}
