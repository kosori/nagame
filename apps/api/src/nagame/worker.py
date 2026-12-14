"""Light worker entrypoint: `python -m nagame.worker` (always-on lane).

Owns the light jobs loop plus, when `INBOX_WATCH=true`, a background
inbox drain thread (P1): stability-checked inbox files are imported
through the same `execute_import` pipeline as CLI/API ingress, behind
the disk-capacity guard. The drain runs on a daemon thread so the jobs
loop stays the main thread's job.
"""

import contextlib
import logging
import os
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Engine, create_engine

from nagame.config import Settings
from nagame.imports import ensure_fits_in_free
from nagame.ingest import ImportResult, InboxWatcher, execute_import
from nagame.jobs import run_loop
from nagame.logging_config import configure_logging
from nagame.preview import PreviewCaps, register_preview_handler
from nagame.store import ensure_library_dirs
from nagame.trash import ensure_daily_purge_job, register_trash_purge_handler

logger = logging.getLogger(__name__)

DAILY_PURGE_SELF_HEAL_SECONDS = 3600.0


def make_daily_purge_self_heal(
    engine: Engine,
    *,
    interval_seconds: float = DAILY_PURGE_SELF_HEAL_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> Callable[[], None]:
    """Throttled `run_loop` tick that recreates the daily purge chain (#28).

    In-memory throttle on a monotonic clock: the first tick heals
    immediately, later ticks run `ensure_daily_purge_job` at most once
    per `interval_seconds` (default 1h), so a cleared/failed/lost
    successor is recreated without a DB probe on every poll. The
    timestamp is stamped before the call, so a failing ensure also
    throttles instead of hammering the DB every tick; the loop's own
    try/except logs the failure. Postgres only, like the jobs queue.
    """
    last_run: float | None = None

    def _heal() -> None:
        """Ensure a daily purge job exists, at most once per interval."""
        nonlocal last_run
        now = clock()
        if last_run is not None and now - last_run < interval_seconds:
            return
        last_run = now
        ensure_daily_purge_job(engine)

    return _heal


def drain_inbox_once(
    engine: Engine,
    library: Path,
    inbox: Path,
    watcher: InboxWatcher | None = None,
    *,
    disk_usage: tuple[int, int, int] | None = None,
) -> ImportResult | None:
    """One inbox drain: stable files -> staging -> `execute_import` (P1).

    Disk-guarded (#33): the staged-byte sum is fit-only checked before any
    import — staged bytes are already on disk, so critical actual usage is
    the only refusal. On critical disk the drained files stay under
    `staging/inbox/` and the next drain retries them (leftover-aware: a
    drain with no newly stable files still imports staged leftovers).
    Imported files are removed from staging (execute copies+hashes them);
    per-file errors stay staged for inspection. Returns None when nothing
    was staged.
    """
    library = Path(library)
    watcher = watcher or InboxWatcher(Path(inbox), library)
    watcher.drain_ready()
    staging_inbox = library / "staging" / "inbox"
    staged = (
        sorted(p for p in staging_inbox.rglob("*") if p.is_file()) if staging_inbox.is_dir() else []
    )
    if not staged:
        return None
    staged_bytes = sum(p.stat().st_size for p in staged)
    ensure_fits_in_free(library, staged_bytes, usage=disk_usage)
    result = execute_import(staging_inbox, library, engine, disk_usage=disk_usage)
    error_paths = {str(e.get("path")) for e in result.errors}
    for path in staged:
        rel = path.relative_to(staging_inbox).as_posix()
        if rel not in error_paths:
            path.unlink(missing_ok=True)
    if staging_inbox.is_dir():
        for dir_path in sorted(staging_inbox.rglob("*"), reverse=True):
            if dir_path.is_dir():
                with contextlib.suppress(OSError):
                    dir_path.rmdir()
    return result


def _inbox_loop(engine: Engine, library: Path, inbox: Path, poll_seconds: float) -> None:
    """Background drain loop: poll, drain, log failures, never die (P1)."""
    watcher = InboxWatcher(Path(inbox), Path(library))
    while True:
        try:
            result = drain_inbox_once(engine, library, inbox, watcher=watcher)
            if result is not None:
                logger.info(
                    "inbox drain: batch=%s new=%s duplicates=%d errors=%d",
                    result.batch_id,
                    result.new_items,
                    len(result.duplicate_sources),
                    len(result.errors),
                )
        except Exception:  # noqa: BLE001 - the loop survives any drain failure
            logger.exception("inbox drain failed; will retry next poll")
        time.sleep(max(0.1, poll_seconds))


def main() -> None:
    """Run the light-lane loop: ingest/preview/poster kinds, never AI kinds."""
    settings = Settings()
    configure_logging(settings.log_level)
    ensure_library_dirs(Path(settings.library_path))
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    register_preview_handler(
        engine,
        Path(settings.library_path),
        caps=PreviewCaps(
            timeout_seconds=settings.preview_timeout_seconds,
            memory_bytes=settings.preview_memory_bytes,
        ),
    )
    register_trash_purge_handler(engine, Path(settings.library_path))
    try:
        ensure_daily_purge_job(engine)
    except Exception:  # noqa: BLE001 - the loop below survives transient DB errors
        logger.exception("could not enqueue daily trash purge at startup")
    if settings.inbox_watch:
        thread = threading.Thread(
            target=_inbox_loop,
            args=(
                engine,
                Path(settings.library_path),
                Path(settings.inbox_path),
                settings.inbox_poll_seconds,
            ),
            name="inbox-watcher",
            daemon=True,
        )
        thread.start()
        logger.info("inbox watcher enabled for %s", settings.inbox_path)
    worker_id = f"worker-{socket.gethostname()}-{os.getpid()}"
    try:
        run_loop(
            engine,
            "light",
            worker_id,
            poll_seconds=settings.job_poll_seconds,
            lease_seconds=settings.job_lease_seconds,
            backoff_base_seconds=settings.job_backoff_base_seconds,
            max_attempts=settings.job_max_attempts,
            on_tick=make_daily_purge_self_heal(engine),
        )
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    main()
