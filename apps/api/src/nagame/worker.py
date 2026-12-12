"""Light worker entrypoint: `python -m nagame.worker` (always-on lane)."""

import logging
import os
import socket
from pathlib import Path

from sqlalchemy import create_engine

from nagame.config import Settings
from nagame.jobs import run_loop
from nagame.preview import PreviewCaps, register_preview_handler
from nagame.trash import ensure_daily_purge_job, register_trash_purge_handler

logger = logging.getLogger(__name__)


def main() -> None:
    """Run the light-lane loop: ingest/preview/poster kinds, never AI kinds."""
    settings = Settings()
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
        )
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    main()
