"""Stdlib JSON logging with request-id correlation (#40).

One JSON object per line on stdout: ts/level/logger/msg/request_id, plus
exc_type/exc when an exception is attached. Only record.getMessage() is
emitted — never headers, bodies, or query strings, so secrets/PII cannot
leak through log formatting. The middleware emits its own single access
line per request (route template, never the raw query) and uvicorn.access
is disabled so its URL-bearing lines cannot duplicate or leak.
"""

import json
import logging
import sys
import time
import uuid
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import TextIO

from starlette.types import ASGIApp, Message, Receive, Scope, Send

request_id_var: ContextVar[str | None] = ContextVar("nagame_request_id", default=None)

access_logger = logging.getLogger("nagame.access")

_SKIP_ACCESS_PATHS = frozenset({"/healthz", "/readyz", "/diskz"})
_ACCESS_FIELDS = ("method", "route_template", "status", "duration_ms")

_configured_handler: logging.StreamHandler[TextIO] | None = None


def get_request_id() -> str | None:
    """Return the request id bound to the current context, if any."""
    return request_id_var.get()


class JsonFormatter(logging.Formatter):
    """Render a record as one JSON line (see module docstring for the fields)."""

    def format(self, record: logging.LogRecord) -> str:
        """Build the JSON payload from the record message only, plus exc info."""
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "request_id": request_id_var.get(),
        }
        for field in _ACCESS_FIELDS:
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value
        if record.exc_info is not None and record.exc_info[0] is not None:
            payload["exc_type"] = record.exc_info[0].__name__
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    """Point root (and uvicorn) loggers at one stdout JSON handler; silence access.

    Idempotent: re-calling swaps in a fresh handler bound to the current
    sys.stdout. uvicorn/uvicorn.error propagate to root instead of their
    text handlers; uvicorn.access is disabled (middleware line replaces it).
    """
    global _configured_handler
    root = logging.getLogger()
    root.setLevel(level)
    if _configured_handler is not None:
        root.removeHandler(_configured_handler)
    handler: logging.StreamHandler[TextIO] = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    _configured_handler = handler
    for name in ("uvicorn", "uvicorn.error"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
        uvicorn_logger.disabled = False
        uvicorn_logger.setLevel(logging.NOTSET)
    access = logging.getLogger("uvicorn.access")
    access.handlers.clear()
    access.propagate = False
    access.disabled = True
    # URL-logging client libraries stay at WARNING: their INFO lines carry
    # full URLs incl. query strings, which must never reach the logs (#40).
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


class RequestIdMiddleware:
    """Pure-ASGI request-id + access-line middleware (#40).

    Always generates a fresh uuid4 hex id — an inbound X-Request-Id is
    deliberately ignored (untrusted, would allow log forgery/collision).
    Sets the contextvar, injects the response header, and logs ONE access
    line on response completion (skipped for the poll endpoints in
    _SKIP_ACCESS_PATHS). Messages forward as they arrive: no buffering, so
    streaming/file/range responses pass through chunk by chunk untouched
    apart from the added header on http.response.start.
    """

    def __init__(self, app: ASGIApp) -> None:
        """Bind the inner ASGI app."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Assign a request id, wrap send, and emit one access line per HTTP request."""
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        rid = uuid.uuid4().hex
        token = request_id_var.set(rid)
        path = str(scope.get("path", ""))
        skip_access = path in _SKIP_ACCESS_PATHS
        started = time.monotonic()
        status: int | None = None
        logged = False

        def log_access() -> None:
            """Emit the single access line with the route template (never query)."""
            nonlocal logged
            if skip_access or logged or status is None:
                return
            logged = True
            route = scope.get("route")
            template = getattr(route, "path", None) or path
            access_logger.info(
                "request",
                extra={
                    "method": str(scope.get("method", "")),
                    "route_template": str(template),
                    "status": status,
                    "duration_ms": round((time.monotonic() - started) * 1000, 3),
                },
            )

        async def send_wrapper(message: Message) -> None:
            """Inject X-Request-Id on start; forward every message immediately."""
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
                headers = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if key.lower() != b"x-request-id"
                ]
                headers.append((b"x-request-id", rid.encode("ascii")))
                message = {**message, "headers": headers}
            await send(message)
            completed = message["type"] == "http.response.pathsend" or (
                message["type"] == "http.response.body" and not message.get("more_body", False)
            )
            if completed:
                log_access()

        try:
            await self.app(scope, receive, send_wrapper)
        except BaseException:
            if status is None:
                status = 500
            log_access()
            raise
        finally:
            request_id_var.reset(token)
