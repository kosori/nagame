"""Light worker entrypoint: `python -m nagame.worker` (always-on lane)."""

import os
import socket

from sqlalchemy import create_engine

from nagame.config import Settings
from nagame.jobs import run_loop


def main() -> None:
    """Run the light-lane loop: ingest/preview/poster kinds, never AI kinds."""
    settings = Settings()
    engine = create_engine(settings.database_url, pool_pre_ping=True)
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
