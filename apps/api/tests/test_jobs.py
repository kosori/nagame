"""Jobs service seam: lane discipline, SKIP LOCKED claiming, leases, gating.

Real Postgres only (see conftest). Covers the ticket #7 criteria: light lane
never claims AI kinds (and vice versa), race-safe concurrent claiming, lease
expiry/reap + heartbeat, attempts/last_error with unhandled kinds,
load-gated AI claiming, retry/clear, lane pause, and the status surface.
"""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, insert, select, text
from sqlalchemy.orm import Session, sessionmaker

from nagame import auth_service
from nagame.config import Settings
from nagame.jobs import (
    AI_KINDS,
    LIGHT_KINDS,
    JobStateError,
    KindLaneError,
    LaneStatus,
    claim_next,
    clear_job,
    complete_job,
    enqueue_job,
    fail_job,
    get_job,
    heartbeat,
    item_ai_states,
    lane_status,
    process_next,
    reap_expired,
    retry_job,
    run_loop,
    set_lane_paused,
)
from nagame.main import create_app
from nagame.store import new_ulid
from nagame.tables import item_ai_state, items, jobs

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def clean_db(migrated_engine: Engine) -> Iterator[None]:
    """Truncate job tables between tests."""
    with migrated_engine.begin() as conn:
        conn.execute(
            text("TRUNCATE item_ai_state, jobs, lane_controls, items RESTART IDENTITY CASCADE")
        )
    yield


def insert_item(engine: Engine) -> str:
    """Insert one minimal Item projection row; return its ULID."""
    item_id = new_ulid()
    with engine.begin() as conn:
        conn.execute(
            insert(items).values(
                id=item_id,
                sha256="a" * 64,
                ext="png",
                mime="image/png",
                size_bytes=10,
                title="shot",
                submitted_filename="shot.png",
            )
        )
    return item_id


def raw_insert_job(engine: Engine, kind: str, lane: str) -> str:
    """Insert a job row directly (bypassing enqueue validation); return its id."""
    job_id = new_ulid()
    with engine.begin() as conn:
        conn.execute(
            insert(jobs).values(id=job_id, kind=kind, lane=lane, payload={}, state="queued")
        )
    return job_id


def test_kind_classification_is_explicit() -> None:
    """Every known kind belongs to exactly one lane; preview is light, embed AI."""
    assert "preview" in LIGHT_KINDS
    assert "embed" in AI_KINDS
    assert not LIGHT_KINDS & AI_KINDS


def test_enqueue_infers_lane_and_rejects_lane_mismatch(migrated_engine: Engine) -> None:
    """enqueue derives the lane from the kind; an explicit wrong lane is refused."""
    preview = enqueue_job(migrated_engine, "preview")
    assert preview.lane == "light"
    embed = enqueue_job(migrated_engine, "embed")
    assert embed.lane == "ai"
    with pytest.raises(KindLaneError):
        enqueue_job(migrated_engine, "preview", lane="ai")
    with pytest.raises(KindLaneError):
        enqueue_job(migrated_engine, "teleport")


def test_light_lane_never_claims_ai_kinds_and_vice_versa(migrated_engine: Engine) -> None:
    """Each lane claims only its own kinds, even for mis-laned stored rows."""
    enqueue_job(migrated_engine, "preview")
    enqueue_job(migrated_engine, "embed")
    mismatched = raw_insert_job(migrated_engine, kind="ocr", lane="light")

    light = claim_next(migrated_engine, "light", "w1", now=T0)
    assert light is not None and light.kind == "preview"
    ai = claim_next(migrated_engine, "ai", "w2", now=T0)
    assert ai is not None and ai.kind == "embed"
    # The mis-laned ocr row is claimed by neither lane.
    assert claim_next(migrated_engine, "light", "w1", now=T0) is None
    assert claim_next(migrated_engine, "ai", "w2", now=T0) is None
    assert get_job(migrated_engine, mismatched).state == "queued"


def test_concurrent_claimers_never_double_claim(migrated_engine: Engine) -> None:
    """Parallel claimers over SKIP LOCKED each win distinct jobs, covering all."""
    ids = [enqueue_job(migrated_engine, "preview").id for _ in range(12)]
    barrier = Barrier(6)

    def claim_many(worker: str) -> list[str]:
        """Claim until empty, starting all workers together to force contention."""
        barrier.wait(timeout=10)
        won: list[str] = []
        while True:
            job = claim_next(migrated_engine, "light", worker, now=T0)
            if job is None:
                return won
            won.append(job.id)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(claim_many, [f"w{i}" for i in range(6)]))
    won = [job_id for batch in results for job_id in batch]
    assert sorted(won) == sorted(ids)
    assert len(won) == len(set(won))


def test_lease_heartbeat_extends_and_expiry_is_reaped(migrated_engine: Engine) -> None:
    """Heartbeat pushes the lease out; an expired lease returns to queued."""
    job = enqueue_job(migrated_engine, "preview")
    claimed = claim_next(migrated_engine, "light", "w1", lease_seconds=10, now=T0)
    assert claimed is not None and claimed.attempts == 1
    assert heartbeat(migrated_engine, job.id, "w1", lease_seconds=10, now=T0 + timedelta(seconds=9))
    assert reap_expired(migrated_engine, now=T0 + timedelta(seconds=15)) == []
    # A different worker cannot heartbeat/complete someone else's lease.
    assert not heartbeat(
        migrated_engine, job.id, "w2", lease_seconds=10, now=T0 + timedelta(seconds=9)
    )

    reaped = reap_expired(migrated_engine, now=T0 + timedelta(seconds=20))
    assert [r.id for r in reaped] == [job.id]
    after = get_job(migrated_engine, job.id)
    assert after.state == "queued"
    assert after.lease_until is None and after.lease_owner is None
    # The stale owner can no longer complete the reaped job.
    with pytest.raises(JobStateError):
        complete_job(migrated_engine, job.id, "w1", now=T0 + timedelta(seconds=21))
    reclaimed = claim_next(migrated_engine, "light", "w2", now=T0 + timedelta(seconds=20))
    assert reclaimed is not None and reclaimed.attempts == 2


def test_reap_exhausts_attempts_into_failed(migrated_engine: Engine) -> None:
    """A job whose leases keep expiring lands in failed with the lease error."""
    job = enqueue_job(migrated_engine, "ocr")
    now = T0
    for _ in range(3):
        claimed = claim_next(migrated_engine, "ai", "w1", lease_seconds=5, now=now)
        assert claimed is not None
        now += timedelta(seconds=10)
        reap_expired(migrated_engine, now=now)
    final = get_job(migrated_engine, job.id)
    assert final.state == "failed"
    assert final.attempts == 3
    assert final.last_error is not None and "lease" in final.last_error


def test_fail_records_attempts_error_and_backs_off(migrated_engine: Engine) -> None:
    """Failure below max attempts re-queues with a future run_after (no spin)."""
    job = enqueue_job(migrated_engine, "preview")
    claim_next(migrated_engine, "light", "w1", now=T0)
    failed = fail_job(migrated_engine, job.id, "w1", "boom", now=T0, backoff_base_seconds=30.0)
    assert failed.state == "queued"
    assert failed.attempts == 1
    assert failed.last_error == "boom"
    assert failed.run_after is not None and failed.run_after > T0
    # Not claimable again until the backoff instant.
    assert claim_next(migrated_engine, "light", "w2", now=T0) is None
    again = claim_next(migrated_engine, "light", "w2", now=failed.run_after)
    assert again is not None and again.id == job.id


def test_unhandled_kind_fails_job_without_silent_success(
    migrated_engine: Engine,
) -> None:
    """No registered handler (preview before #8 registration) fails loudly."""
    enqueue_job(migrated_engine, "preview")
    now = T0
    record = None
    for _ in range(3):
        record = process_next(
            migrated_engine, "light", "w1", handlers={}, now=now, backoff_base_seconds=1.0
        )
        assert record is not None
        if record.run_after is not None:
            now = record.run_after
    assert record is not None
    assert record.state == "failed"
    assert record.attempts == 3
    assert record.last_error is not None
    assert "no handler registered for kind 'preview'" in record.last_error


def test_registered_handler_completes_job(migrated_engine: Engine) -> None:
    """A handler registered for a kind (the #8 replacement path) completes it."""
    job = enqueue_job(migrated_engine, "preview")
    seen: list[str] = []
    record = process_next(
        migrated_engine,
        "light",
        "w1",
        now=T0,
        handlers={"preview": lambda j: seen.append(j.id)},
    )
    assert record is not None and record.state == "done"
    assert record.last_error is None
    assert get_job(migrated_engine, job.id).state == "done"
    assert seen == [job.id]


def test_load_gate_closed_blocks_all_ai_claims(migrated_engine: Engine) -> None:
    """Gate closed => zero AI claims; gate open => the AI job is claimed."""
    job = enqueue_job(migrated_engine, "embed")
    assert claim_next(migrated_engine, "ai", "w1", now=T0, load_gate=lambda: False) is None
    assert get_job(migrated_engine, job.id).state == "queued"
    claimed = claim_next(migrated_engine, "ai", "w1", now=T0, load_gate=lambda: True)
    assert claimed is not None and claimed.id == job.id


def test_lane_pause_blocks_claims_until_resumed(migrated_engine: Engine) -> None:
    """Paused lane claims nothing and reports paused in status; resume restores."""
    enqueue_job(migrated_engine, "preview")
    set_lane_paused(migrated_engine, "light", True)
    assert claim_next(migrated_engine, "light", "w1", now=T0) is None
    status = {s.lane: s for s in lane_status(migrated_engine)}
    assert status["light"].paused is True
    set_lane_paused(migrated_engine, "light", False)
    assert claim_next(migrated_engine, "light", "w1", now=T0) is not None


def test_retry_and_clear_are_explicit(migrated_engine: Engine) -> None:
    """Failed jobs retry to queued (attempts reset) or clear to cancelled."""
    job = enqueue_job(migrated_engine, "preview")
    claim_next(migrated_engine, "light", "w1", now=T0)
    # Cannot retry/clear a running job.
    with pytest.raises(JobStateError):
        retry_job(migrated_engine, job.id)
    with pytest.raises(JobStateError):
        clear_job(migrated_engine, job.id)
    failed = fail_job(migrated_engine, job.id, "w1", "boom", now=T0, max_attempts=1)
    assert failed.state == "failed"
    retried = retry_job(migrated_engine, job.id)
    assert retried.state == "queued" and retried.attempts == 0
    assert claim_next(migrated_engine, "light", "w1", now=T0) is not None
    fail_job(migrated_engine, job.id, "w1", "boom again", now=T0, max_attempts=1)
    cleared = clear_job(migrated_engine, job.id)
    assert cleared.state == "cancelled"
    assert claim_next(migrated_engine, "light", "w1", now=T0) is None
    # A cleared job can still be explicitly retried back to queued.
    assert retry_job(migrated_engine, job.id).state == "queued"


def test_lane_status_counts_by_state(migrated_engine: Engine) -> None:
    """Status always reports both lanes with counts per state."""
    enqueue_job(migrated_engine, "preview")
    running = enqueue_job(migrated_engine, "preview")
    claim_next(migrated_engine, "light", "w1", now=T0)
    embed = enqueue_job(migrated_engine, "embed")
    claim_next(migrated_engine, "ai", "w1", now=T0)
    fail_job(migrated_engine, embed.id, "w1", "boom", now=T0, max_attempts=1)

    status = {s.lane: s for s in lane_status(migrated_engine)}
    assert set(status) == {"light", "ai"}
    assert isinstance(status["light"], LaneStatus)
    assert status["light"].counts["queued"] == 1
    assert status["light"].counts["running"] == 1
    assert status["ai"].counts["failed"] == 1
    assert status["ai"].paused is False
    _ = running


def test_item_ai_states_queryable(migrated_engine: Engine) -> None:
    """Per-Item AI state rows (partial-index inputs) are queryable by Item."""
    item_id = insert_item(migrated_engine)
    with migrated_engine.begin() as conn:
        conn.execute(
            insert(item_ai_state).values(
                item_id=item_id, kind="embed", status="pending", attempts=0
            )
        )
        conn.execute(
            insert(item_ai_state).values(
                item_id=item_id, kind="ocr", status="failed", attempts=2, reason="corrupt"
            )
        )
    states = item_ai_states(migrated_engine, item_id)
    assert [(s.kind, s.status) for s in states] == [("embed", "pending"), ("ocr", "failed")]
    assert states[1].attempts == 2 and states[1].reason == "corrupt"
    assert item_ai_states(migrated_engine, new_ulid()) == []


def test_worker_loop_respects_gate_and_stub_backoff(migrated_engine: Engine) -> None:
    """Loop iterations with a closed gate claim nothing; unhandled jobs don't spin."""
    embed = enqueue_job(migrated_engine, "embed")
    run_loop(
        migrated_engine,
        "ai",
        "w-ai",
        load_gate=lambda: False,
        poll_seconds=0.01,
        max_iterations=3,
    )
    assert get_job(migrated_engine, embed.id).attempts == 0

    preview = enqueue_job(migrated_engine, "preview")
    run_loop(
        migrated_engine,
        "light",
        "w1",
        poll_seconds=0.01,
        backoff_base_seconds=60.0,
        max_iterations=3,
    )
    after = get_job(migrated_engine, preview.id)
    assert after.attempts == 1  # one failed attempt, then backing off — no spin


def test_run_loop_on_tick_failure_does_not_kill_loop(migrated_engine: Engine) -> None:
    """#28: on_tick runs inside the loop try; a raising tick never stops the loop."""
    job = enqueue_job(migrated_engine, "preview")
    ticks: list[int] = []

    def tick() -> None:
        """A self-heal hook that always blows up."""
        ticks.append(1)
        raise RuntimeError("tick boom")

    run_loop(
        migrated_engine,
        "light",
        "w1",
        handlers={"preview": lambda _job: None},
        poll_seconds=0.01,
        max_iterations=3,
        on_tick=tick,
    )
    assert get_job(migrated_engine, job.id).state == "done"
    assert len(ticks) == 3


def test_claim_order_is_oldest_first(migrated_engine: Engine) -> None:
    """Queued jobs are claimed in creation order."""
    first = enqueue_job(migrated_engine, "preview")
    second = enqueue_job(migrated_engine, "preview")
    with migrated_engine.begin() as conn:
        conn.execute(
            text("UPDATE jobs SET created_at = :t WHERE id = :i"),
            {"t": T0 - timedelta(days=1), "i": second.id},
        )
    claimed = claim_next(migrated_engine, "light", "w1", now=T0)
    assert claimed is not None and claimed.id == second.id
    _ = first
    with migrated_engine.connect() as conn:
        rows = conn.execute(select(jobs.c.id)).fetchall()
    assert {r[0] for r in rows} == {first.id, second.id}


def make_read_client(
    factory: sessionmaker[Session], database_url: str, tmp_path: Path, scope: str = "read"
) -> tuple[TestClient, str]:
    """TestClient plus a raw Bearer token (default read scope) for the seeded Owner."""
    with factory() as db:
        owner = auth_service.create_owner(db, "alice", "correct horse battery staple")
        _, raw = auth_service.create_api_token(db, owner, "reader", scope)
    settings = Settings(database_url=database_url, library_path=str(tmp_path))
    return TestClient(create_app(settings), base_url="https://testserver"), raw


def test_status_api_requires_auth_and_reports_counts(
    migrated_engine: Engine,
    clean_auth_db: sessionmaker[Session],
    database_url: str,
    tmp_path: Path,
) -> None:
    """Unauthenticated status is 401; a read token sees per-lane counts."""
    client, raw = make_read_client(clean_auth_db, database_url, tmp_path)
    assert client.get("/jobs/status").status_code == 401

    enqueue_job(migrated_engine, "preview")
    enqueue_job(migrated_engine, "embed")
    response = client.get("/jobs/status", headers={"Authorization": f"Bearer {raw}"})
    assert response.status_code == 200, response.text
    lanes = {lane["lane"]: lane for lane in response.json()["lanes"]}
    assert lanes["light"]["counts"]["queued"] == 1
    assert lanes["light"]["paused"] is False
    assert lanes["ai"]["counts"]["queued"] == 1


def test_status_and_ai_state_require_read_capability(
    migrated_engine: Engine,
    clean_auth_db: sessionmaker[Session],
    database_url: str,
    tmp_path: Path,
) -> None:
    """#23 re-decision: jobs reads need read CAPABILITY — add-only 403, write passes."""
    for scope, expected in (("add", 403), ("write", 200)):
        # Fresh auth DB per scope: make_read_client provisions the Owner.
        with clean_auth_db() as db:
            db.execute(text("TRUNCATE users, sessions, api_tokens CASCADE"))
            db.commit()
        client, raw = make_read_client(clean_auth_db, database_url, tmp_path, scope=scope)
        headers = {"Authorization": f"Bearer {raw}"}
        assert client.get("/jobs/status", headers=headers).status_code == expected
        assert client.get("/jobs/items/x/ai-state", headers=headers).status_code == expected


def test_item_ai_state_api(
    migrated_engine: Engine,
    clean_auth_db: sessionmaker[Session],
    database_url: str,
    tmp_path: Path,
) -> None:
    """Per-Item AI state is exposed at /jobs/items/{id}/ai-state."""
    client, raw = make_read_client(clean_auth_db, database_url, tmp_path)
    headers = {"Authorization": f"Bearer {raw}"}
    item_id = insert_item(migrated_engine)
    with migrated_engine.begin() as conn:
        conn.execute(
            insert(item_ai_state).values(
                item_id=item_id, kind="embed", status="running", attempts=1
            )
        )
    response = client.get(f"/jobs/items/{item_id}/ai-state", headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body[0]["kind"] == "embed" and body[0]["status"] == "running"
    assert client.get(f"/jobs/items/{new_ulid()}/ai-state", headers=headers).json() == []
