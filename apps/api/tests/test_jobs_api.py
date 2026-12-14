"""Jobs/preview HTTP seam (#32): lane pause, job retry/clear/get, preview retry.

Real-Postgres harness (skipped without a test DB). Owner session plus
read/add/write Bearer tokens exercise the auth matrix per endpoint;
preview Items come through the real ingest path so meta.json truth
exists exactly as in production.
"""

import json
import struct
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from nagame import auth_service
from nagame.config import Settings
from nagame.ingest import execute_import
from nagame.jobs import claim_next, enqueue_job, get_job
from nagame.main import create_app
from nagame.store import item_dir_for, new_ulid
from nagame.tables import items, jobs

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
def clean_projection(migrated_engine: Engine) -> Iterator[None]:
    """Truncate projection + jobs + taxonomy between tests."""
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE item_tags, item_folders, item_ai_state, embeddings, "
                "item_text, tag_group_members, jobs, lane_controls, events, items, "
                "folders, tags, tag_aliases, tag_groups, models RESTART IDENTITY CASCADE"
            )
        )
    yield


@pytest.fixture()
def harness(
    clean_auth_db: sessionmaker[Session],
    migrated_engine: Engine,
    database_url: str,
    library_path: Path,
    tmp_path: Path,
) -> Iterator[dict[str, Any]]:
    """Owner + logged-in session client + read/add/write tokens."""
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
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    yield {
        "client": client,
        "tokens": tokens,
        "csrf": csrf,
        "engine": migrated_engine,
        "library": library_path,
        "tmp_path": tmp_path,
        "counter": 0,
    }
    client.app.state.engine.dispose()  # type: ignore[attr-defined]


def headers_for(harness: dict[str, Any], principal: str, *, csrf: bool = True) -> dict[str, str]:
    """Auth headers for a principal; session mutations carry CSRF unless disabled."""
    if principal == "session":
        return {"X-CSRF-Token": harness["csrf"]} if csrf else {}
    return {"Authorization": f"Bearer {harness['tokens'][principal]}"}


def anon_client(harness: dict[str, Any]) -> TestClient:
    """A cookie-less client on the same app (unauthenticated)."""
    return TestClient(harness["client"].app, base_url="https://testserver")


def set_preview_status(engine: Engine, library: Path, item_id: str, status: str) -> None:
    """Flip preview_status in meta.json + DB (the handler-failure outcome)."""
    with engine.connect() as conn:
        row = conn.execute(select(items).where(items.c.id == item_id)).mappings().one()
    meta_path = item_dir_for(library, str(row["sha256"]), item_id) / "meta.json"
    meta = json.loads(meta_path.read_text())
    meta["preview_status"] = status
    meta_path.write_text(json.dumps(meta))
    with engine.begin() as conn:
        conn.execute(update(items).where(items.c.id == item_id).values(preview_status=status))


def item_preview_status(engine: Engine, item_id: str) -> str:
    """DB-projection preview_status for one Item."""
    with engine.connect() as conn:
        value = conn.execute(
            select(items.c.preview_status).where(items.c.id == item_id)
        ).scalar_one()
    return str(value)


def item_meta_status(library: Path, engine: Engine, item_id: str) -> str:
    """meta.json preview_status for one Item."""
    with engine.connect() as conn:
        sha = str(conn.execute(select(items.c.sha256).where(items.c.id == item_id)).scalar_one())
    meta = json.loads((item_dir_for(library, sha, item_id) / "meta.json").read_text())
    return str(meta["preview_status"])


def make_item(harness: dict[str, Any], status: str = "pending") -> str:
    """Ingest one PNG Item; leave it at the requested preview_status."""
    harness["counter"] = harness["counter"] + 1
    src = harness["tmp_path"] / f"src-{harness['counter']}"
    (src / "a").mkdir(parents=True)
    (src / "a" / "one.png").write_bytes(png_bytes(width=harness["counter"]))
    result = execute_import(src, library=harness["library"], engine=harness["engine"])
    assert result.errors == []
    item_id = str(result.items[0]["item_id"])
    if status != "pending":
        set_preview_status(harness["engine"], harness["library"], item_id, status)
    return item_id


def set_job_state(engine: Engine, job_id: str, state: str, attempts: int = 3) -> None:
    """Force a job row into a state (failed jobs for retry/clear tests)."""
    with engine.begin() as conn:
        conn.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(state=state, attempts=attempts, last_error="boom")
        )


def trash_item(engine: Engine, item_id: str) -> None:
    """Soft-delete one Item in the projection (deleted_at set)."""
    with engine.begin() as conn:
        conn.execute(
            update(items).where(items.c.id == item_id).values(deleted_at=datetime.now(UTC))
        )


# --- lane pause/resume --------------------------------------------------------


def test_lane_pause_resume_owner_session_only_and_blocks_claim(
    harness: dict[str, Any],
) -> None:
    """Pause (Owner session + CSRF) blocks claim_next; tokens never pass."""
    client: TestClient = harness["client"]
    engine: Engine = harness["engine"]
    job = enqueue_job(engine, "preview")

    # Session without CSRF is refused and changes nothing.
    assert (
        client.post(
            "/jobs/lanes/light/pause", headers=headers_for(harness, "session", csrf=False)
        ).status_code
        == 403
    )
    # Every token scope is refused (Owner session only, incl. write).
    for principal in ("read", "add", "write"):
        assert (
            client.post(
                "/jobs/lanes/light/pause", headers=headers_for(harness, principal)
            ).status_code
            == 403
        )
    assert anon_client(harness).post("/jobs/lanes/light/pause").status_code == 401

    paused = client.post("/jobs/lanes/light/pause", headers=headers_for(harness, "session"))
    assert paused.status_code == 200, paused.text
    body = paused.json()
    assert body["lane"] == "light" and body["paused"] is True
    assert body["counts"]["queued"] == 1
    # Integration: the paused lane claims nothing.
    assert claim_next(engine, "light", "w1") is None

    resumed = client.post("/jobs/lanes/light/resume", headers=headers_for(harness, "session"))
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["lane"] == "light" and resumed.json()["paused"] is False
    claimed = claim_next(engine, "light", "w1")
    assert claimed is not None and claimed.id == job.id


def test_lane_pause_unknown_lane_is_422(harness: dict[str, Any]) -> None:
    """Unknown lanes reject 422 on both pause and resume."""
    client: TestClient = harness["client"]
    headers = headers_for(harness, "session")
    assert client.post("/jobs/lanes/nope/pause", headers=headers).status_code == 422
    assert client.post("/jobs/lanes/nope/resume", headers=headers).status_code == 422


# --- GET /jobs/{id} -----------------------------------------------------------


def test_get_job_read_capability_and_shape(harness: dict[str, Any]) -> None:
    """GET one job: session/read/write pass, add 403, anon 401, missing 404.

    The internal payload is never exposed (no status-surface precedent).
    """
    client: TestClient = harness["client"]
    engine: Engine = harness["engine"]
    job = enqueue_job(engine, "preview", payload={"internal": "do-not-expose"})

    for principal in PRINCIPALS:
        response = client.get(f"/jobs/{job.id}", headers=headers_for(harness, principal))
        expected = 403 if principal == "add" else 200
        assert response.status_code == expected, (principal, response.text)
    assert anon_client(harness).get(f"/jobs/{job.id}").status_code == 401

    body = client.get(f"/jobs/{job.id}", headers=headers_for(harness, "session")).json()
    assert body["id"] == job.id
    assert body["kind"] == "preview" and body["lane"] == "light"
    assert body["state"] == "queued" and body["attempts"] == 0
    assert body["item_id"] is None and body["last_error"] is None
    assert "payload" not in body
    assert (
        client.get(f"/jobs/{new_ulid()}", headers=headers_for(harness, "session")).status_code
        == 404
    )


# --- job retry/clear ----------------------------------------------------------


def test_job_retry_clear_write_capability_and_states(harness: dict[str, Any]) -> None:
    """Retry/clear: write + session CSRF; 404 missing, 409 wrong state."""
    client: TestClient = harness["client"]
    engine: Engine = harness["engine"]

    failed = enqueue_job(engine, "embed")
    set_job_state(engine, failed.id, "failed")

    # Auth matrix on the retryable job: only session+CSRF and write pass.
    assert (
        client.post(f"/jobs/{failed.id}/retry", headers=headers_for(harness, "read")).status_code
        == 403
    )
    assert (
        client.post(f"/jobs/{failed.id}/retry", headers=headers_for(harness, "add")).status_code
        == 403
    )
    assert (
        client.post(
            f"/jobs/{failed.id}/retry", headers=headers_for(harness, "session", csrf=False)
        ).status_code
        == 403
    )
    assert anon_client(harness).post(f"/jobs/{failed.id}/retry").status_code == 401
    assert get_job(engine, failed.id).state == "failed"  # refusals changed nothing

    retried = client.post(f"/jobs/{failed.id}/retry", headers=headers_for(harness, "write"))
    assert retried.status_code == 200, retried.text
    body = retried.json()
    assert body["id"] == failed.id and body["state"] == "queued" and body["attempts"] == 0

    # Retrying a queued (not failed/cancelled) job conflicts.
    assert (
        client.post(f"/jobs/{failed.id}/retry", headers=headers_for(harness, "write")).status_code
        == 409
    )

    # Clearing a running job conflicts; clearing queued lands cancelled.
    running = enqueue_job(engine, "preview")
    claimed = claim_next(engine, "light", "w1")
    assert claimed is not None and claimed.id == running.id
    write = headers_for(harness, "write")
    assert client.post(f"/jobs/{running.id}/clear", headers=write).status_code == 409
    assert client.post(f"/jobs/{running.id}/retry", headers=write).status_code == 409

    cleared = client.post(f"/jobs/{failed.id}/clear", headers=write)
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["state"] == "cancelled"
    # Cancelled again and unknown ids.
    assert client.post(f"/jobs/{failed.id}/clear", headers=write).status_code == 409
    missing = new_ulid()
    assert client.post(f"/jobs/{missing}/retry", headers=write).status_code == 404
    assert client.post(f"/jobs/{missing}/clear", headers=write).status_code == 404

    # A cancelled job is retryable again (attempts reset), via raw retry_job.
    again = client.post(f"/jobs/{failed.id}/retry", headers=headers_for(harness, "session"))
    assert again.status_code == 200, again.text
    assert again.json()["state"] == "queued" and again.json()["attempts"] == 0


def test_preview_job_retry_routes_through_retry_preview(harness: dict[str, Any]) -> None:
    """Preview-kind retry enqueues a NEW job via retry_preview (meta pending)."""
    client: TestClient = harness["client"]
    engine: Engine = harness["engine"]
    library: Path = harness["library"]
    item_id = make_item(harness, status="failed")

    old = enqueue_job(engine, "preview", item_id=item_id)
    set_job_state(engine, old.id, "failed")

    response = client.post(f"/jobs/{old.id}/retry", headers=headers_for(harness, "write"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] != old.id  # retry_preview enqueues a fresh job
    assert body["kind"] == "preview" and body["state"] == "queued"
    assert body["item_id"] == item_id and body["attempts"] == 0
    # Meta-first pending (both truths), old job untouched, new job queued.
    assert item_preview_status(engine, item_id) == "pending"
    assert item_meta_status(library, engine, item_id) == "pending"
    assert get_job(engine, old.id).state == "failed"
    assert get_job(engine, body["id"]).state == "queued"


def test_preview_job_retry_conflicts_when_item_not_failed(harness: dict[str, Any]) -> None:
    """Preview retry on a done Item is 409 even when the job row is failed."""
    client: TestClient = harness["client"]
    engine: Engine = harness["engine"]
    item_id = make_item(harness, status="done")
    old = enqueue_job(engine, "preview", item_id=item_id)
    set_job_state(engine, old.id, "failed")
    response = client.post(f"/jobs/{old.id}/retry", headers=headers_for(harness, "write"))
    assert response.status_code == 409, response.text
    assert item_preview_status(engine, item_id) == "done"
    assert get_job(engine, old.id).state == "failed"


# --- POST /items/{id}/preview/retry -------------------------------------------


def test_preview_retry_endpoint_success_flips_pending_and_enqueues(
    harness: dict[str, Any],
) -> None:
    """Failed Item + write token: meta+DB pending, fresh preview job queued."""
    client: TestClient = harness["client"]
    engine: Engine = harness["engine"]
    library: Path = harness["library"]
    item_id = make_item(harness, status="failed")

    response = client.post(f"/items/{item_id}/preview/retry", headers=headers_for(harness, "write"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["kind"] == "preview" and body["state"] == "queued"
    assert body["item_id"] == item_id
    assert item_preview_status(engine, item_id) == "pending"
    assert item_meta_status(library, engine, item_id) == "pending"
    assert get_job(engine, body["id"]).state == "queued"

    # Already pending (its retry is queued/running): a second retry conflicts.
    again = client.post(f"/items/{item_id}/preview/retry", headers=headers_for(harness, "session"))
    assert again.status_code == 409, again.text


def test_preview_retry_endpoint_auth_matrix_and_state_errors(
    harness: dict[str, Any],
) -> None:
    """Auth matrix + 404 missing / 409 done / 409 trashed on a failed Item."""
    client: TestClient = harness["client"]
    engine: Engine = harness["engine"]

    done_id = make_item(harness, status="done")
    url = f"/items/{done_id}/preview/retry"
    # Session without CSRF: refused before any state check.
    assert client.post(url, headers=headers_for(harness, "session", csrf=False)).status_code == 403
    # Read/add tokens lack the write capability.
    for principal in ("read", "add"):
        assert client.post(url, headers=headers_for(harness, principal)).status_code == 403
    assert anon_client(harness).post(url).status_code == 401
    # Privileged callers reach the state check: done is not retryable.
    assert client.post(url, headers=headers_for(harness, "session")).status_code == 409
    assert client.post(url, headers=headers_for(harness, "write")).status_code == 409

    # Missing Item is 404 (distinct from the 409s above).
    missing = f"/items/{new_ulid()}/preview/retry"
    assert client.post(missing, headers=headers_for(harness, "write")).status_code == 404

    # Trashed failed Item: defined as 409, and nothing is enqueued/flipped.
    trashed_id = make_item(harness, status="failed")
    trash_item(engine, trashed_id)
    response = client.post(
        f"/items/{trashed_id}/preview/retry", headers=headers_for(harness, "write")
    )
    assert response.status_code == 409, response.text
    assert item_preview_status(engine, trashed_id) == "failed"


def test_preview_retry_endpoint_refuses_at_critical_disk(
    harness: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """P5: disk-critical refuses 507 before any meta/job write."""
    import nagame.deps as deps_module
    from nagame.imports import DiskCriticalError

    def _critical(_path: Any) -> None:
        raise DiskCriticalError("library disk is critical; import refused")

    monkeypatch.setattr(deps_module, "ensure_disk_capacity", _critical)
    client: TestClient = harness["client"]
    engine: Engine = harness["engine"]
    item_id = make_item(harness, status="failed")

    response = client.post(f"/items/{item_id}/preview/retry", headers=headers_for(harness, "write"))
    assert response.status_code == 507, response.text
    assert response.json()["detail"]["code"] == "disk_critical"
    # Nothing flipped: still failed in both truths.
    assert item_preview_status(engine, item_id) == "failed"
    assert item_meta_status(harness["library"], engine, item_id) == "failed"


def test_preview_job_retry_refuses_at_critical_disk(
    harness: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Jobs preview-kind retry is disk-guarded like the item preview route."""
    import nagame.deps as deps_module
    from nagame.imports import DiskCriticalError

    def _critical(_path: Any) -> None:
        raise DiskCriticalError("critical")

    monkeypatch.setattr(deps_module, "ensure_disk_capacity", _critical)
    client: TestClient = harness["client"]
    engine: Engine = harness["engine"]
    item_id = make_item(harness, status="failed")
    old = enqueue_job(engine, "preview", item_id=item_id)
    set_job_state(engine, old.id, "failed")
    response = client.post(f"/jobs/{old.id}/retry", headers=headers_for(harness, "write"))
    assert response.status_code == 507, response.text
    assert item_preview_status(engine, item_id) == "failed"
    assert get_job(engine, old.id).state == "failed"
