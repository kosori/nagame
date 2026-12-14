"""JSON request-id logging seam (#40): header/log correlation without query leaks."""

import asyncio
import json
import logging
from collections.abc import Iterator, MutableMapping
from pathlib import Path
from typing import Any

import pytest
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from nagame.config import Settings
from nagame.logging_config import RequestIdMiddleware, configure_logging, get_request_id
from nagame.main import create_app


def _json_lines(text: str) -> list[dict[str, Any]]:
    """Parse every line that is a JSON object; ignore any non-JSON noise."""
    parsed: list[dict[str, Any]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("{"):
            obj: dict[str, Any] = json.loads(stripped)
            parsed.append(obj)
    return parsed


def _access_lines(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Access lines emitted by the request-id middleware."""
    return [line for line in lines if line.get("logger") == "nagame.access"]


@pytest.fixture(autouse=True)
def _restore_logging_state() -> Iterator[None]:
    """Snapshot/restore logging state around each logging test.

    Full-suite order pollutes global logging state before these tests run
    (alembic's fileConfig disables every pre-existing logger, and earlier
    tests' configure_logging binds root handlers to dead capture
    streams), so the incoming `disabled` flags are cleared for the test
    and the snapshot is restored afterwards.
    """
    names = (
        None,
        "uvicorn",
        "uvicorn.error",
        "uvicorn.access",
        "nagame.access",
        "nagame.worker",
        "httpx",
        "httpcore",
    )
    snapshot: dict[str | None, tuple[list[logging.Handler], int, bool, bool]] = {}
    for name in names:
        logger = logging.getLogger(name)
        snapshot[name] = (list(logger.handlers), logger.level, logger.disabled, logger.propagate)
    manager_disable = logging.root.manager.disable
    for name in names:
        logging.getLogger(name).disabled = False
    yield
    logging.root.manager.disable = manager_disable
    for name, (handlers, level, disabled, propagate) in snapshot.items():
        logger = logging.getLogger(name)
        logger.handlers = list(handlers)
        logger.level = level
        logger.disabled = disabled
        logger.propagate = propagate


@pytest.fixture()
def client(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> TestClient:
    """App with test-only sync/streaming routes, wired like production."""
    app = create_app(Settings(library_path=str(tmp_path)))

    @app.get("/test/widgets/{widget_id}", include_in_schema=False)
    def widget(widget_id: str) -> dict[str, str]:
        """Sync (threadpool) handler echoing the propagated request id."""
        logging.getLogger("nagame.test-sync").info("inside sync handler")
        return {"widget_id": widget_id, "request_id": get_request_id() or ""}

    @app.get("/test/stream", include_in_schema=False)
    def stream() -> StreamingResponse:
        """Streaming handler: three chunks, delivered as generated."""

        def chunks() -> Iterator[bytes]:
            yield b"chunk-one;"
            yield b"chunk-two;"
            yield b"chunk-three"

        return StreamingResponse(chunks(), media_type="text/plain")

    return TestClient(app)


def test_request_id_unique_per_request_and_matches_logs(
    client: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging("INFO")  # rebind handler to this phase's sys.stdout
    first = client.get("/test/widgets/abc123")
    second = client.get("/test/widgets/abc123")
    assert first.status_code == 200
    assert second.status_code == 200
    first_id = first.headers["x-request-id"]
    second_id = second.headers["x-request-id"]
    assert first_id != second_id
    # Sync threadpool handler saw the same ids as the response headers.
    assert first.json()["request_id"] == first_id
    assert second.json()["request_id"] == second_id

    lines = _json_lines(capsys.readouterr().out)
    access = _access_lines(lines)
    assert [line["request_id"] for line in access] == [first_id, second_id]
    sync_lines = [line for line in lines if line.get("logger") == "nagame.test-sync"]
    assert [line["request_id"] for line in sync_lines] == [first_id, second_id]
    for line in lines:
        assert set(line) >= {"ts", "level", "logger", "msg", "request_id"}


def test_access_line_route_template_and_no_query_leak(
    client: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging("INFO")  # rebind handler to this phase's sys.stdout
    response = client.get("/test/widgets/abc123?q=secret-term")
    assert response.status_code == 200
    out = capsys.readouterr().out
    assert "secret-term" not in out
    lines = _json_lines(out)
    access = _access_lines(lines)
    assert len(access) == 1
    line = access[0]
    assert line["request_id"] == response.headers["x-request-id"]
    assert line["method"] == "GET"
    assert line["route_template"] == "/test/widgets/{widget_id}"
    assert line["status"] == 200
    assert isinstance(line["duration_ms"], (int, float))
    assert line["duration_ms"] >= 0
    assert "abc123" not in json.dumps(line)


def test_health_paths_skip_access_log(
    client: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    health = client.get("/healthz")
    disk = client.get("/diskz")
    assert health.status_code == 200
    assert health.headers["x-request-id"]
    assert disk.headers["x-request-id"]
    lines = _json_lines(capsys.readouterr().out)
    assert _access_lines(lines) == []


def test_streaming_response_intact_through_middleware(
    client: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging("INFO")  # rebind handler to this phase's sys.stdout
    with client.stream("GET", "/test/stream") as response:
        body = b"".join(response.iter_bytes())
        assert response.headers["x-request-id"]
    assert body == b"chunk-one;chunk-two;chunk-three"
    access = _access_lines(_json_lines(capsys.readouterr().out))
    assert len(access) == 1
    assert access[0]["route_template"] == "/test/stream"
    assert access[0]["status"] == 200


def test_middleware_forwards_stream_chunks_without_buffering(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Synthetic ASGI: chunk 1 must reach send() before chunk 2 is produced."""
    configure_logging("INFO")
    sent: list[MutableMapping[str, Any]] = []
    forwarded_before_second: list[int] = []

    async def inner(scope: Any, receive: Any, send: Any) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 206,
                "headers": [(b"content-range", b"bytes 0-3/4")],
            }
        )
        await send({"type": "http.response.body", "body": b"ab", "more_body": True})
        forwarded_before_second.append(len(sent))
        await send({"type": "http.response.body", "body": b"cd", "more_body": False})

    async def receive() -> MutableMapping[str, Any]:
        return {"type": "http.request", "body": b""}

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    scope: dict[str, Any] = {
        "type": "http",
        "method": "GET",
        "path": "/media/items/x/original",
        "headers": [],
        "query_string": b"download=1",
    }
    asyncio.run(RequestIdMiddleware(inner)(scope, receive, send))

    assert forwarded_before_second == [2]  # start + first chunk already forwarded
    bodies = [m.get("body") for m in sent if m["type"] == "http.response.body"]
    assert bodies == [b"ab", b"cd"]
    start_headers = dict(sent[0]["headers"])
    assert start_headers[b"content-range"] == b"bytes 0-3/4"
    request_id = start_headers[b"x-request-id"].decode()
    access = _access_lines(_json_lines(capsys.readouterr().out))
    assert len(access) == 1
    assert access[0]["request_id"] == request_id
    assert access[0]["status"] == 206
    assert access[0]["route_template"] == "/media/items/x/original"


def test_worker_info_emitted_after_configure_logging(capsys: pytest.CaptureFixture[str]) -> None:
    """Regression (#40): worker INFO was silently dropped before configure_logging."""
    configure_logging("INFO")
    logging.getLogger("nagame.worker").info("worker tick %s", "hello-marker")
    lines = _json_lines(capsys.readouterr().out)
    worker_lines = [line for line in lines if line.get("logger") == "nagame.worker"]
    assert len(worker_lines) == 1
    assert worker_lines[0]["level"] == "INFO"
    assert "hello-marker" in worker_lines[0]["msg"]
    assert worker_lines[0]["request_id"] is None


def test_formatter_includes_exception_info(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    logger = logging.getLogger("nagame.test-exc")
    try:
        raise ValueError("boom-marker")
    except ValueError:
        logger.exception("failed thing")
    lines = _json_lines(capsys.readouterr().out)
    exc_lines = [line for line in lines if line.get("logger") == "nagame.test-exc"]
    assert len(exc_lines) == 1
    assert exc_lines[0]["exc_type"] == "ValueError"
    assert "boom-marker" in exc_lines[0]["exc"]


def test_log_level_setting_defaults_info() -> None:
    assert Settings().log_level == "INFO"
    assert Settings(log_level="DEBUG").log_level == "DEBUG"


def test_configure_logging_disables_uvicorn_access() -> None:
    configure_logging("INFO")
    assert logging.getLogger("uvicorn.access").disabled is True
