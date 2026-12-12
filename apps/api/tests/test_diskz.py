"""Ops seam (#14): /diskz exposes the #10 disk guardrails for alerting.

Reuses `disk_status` thresholds (75% warn / 85% critical) instead of a second
implementation. `critical` answers 503 so a plain health poller alerts;
`warn` stays 200 but reports level=warn for the check-disk script to escalate.
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import nagame.main as main_module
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
    assert body["level"] == "ok"
    assert body["used_percent"] == 10.0


def test_diskz_warn_stays_200_with_level(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main_module, "disk_status", lambda _p: _status(80.0, "warn"))
    response = client.get("/diskz")
    assert response.status_code == 200
    assert response.json()["level"] == "warn"
    assert response.json()["used_percent"] == 80.0


def test_diskz_critical_is_503(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_module, "disk_status", lambda _p: _status(90.0, "critical"))
    response = client.get("/diskz")
    assert response.status_code == 503
    assert response.json()["detail"]["level"] == "critical"
