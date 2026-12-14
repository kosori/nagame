"""AI worker entrypoint: `python -m nagame.worker_ai` (Compose profile `ai`).

Owns the embed/ocr/caption lanes. Claiming is sequential (one job at a
time in this process — concurrency 1 per model once model execution lands)
and load-gated: under high load average the gate closes and nothing is
claimed until the host cools down.
"""

import os
import socket

from sqlalchemy import create_engine

from nagame.config import Settings
from nagame.jobs import load_average_gate, run_loop
from nagame.logging_config import configure_logging


def main() -> None:
    """Run the AI-lane loop behind the configurable load gate."""
    settings = Settings()
    configure_logging(settings.log_level)
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    worker_id = f"worker-ai-{socket.gethostname()}-{os.getpid()}"
    gate = load_average_gate(settings.ai_max_load_average) if settings.ai_gate_enabled else None
    try:
        run_loop(
            engine,
            "ai",
            worker_id,
            load_gate=gate,
            poll_seconds=settings.job_poll_seconds,
            lease_seconds=settings.job_lease_seconds,
            backoff_base_seconds=settings.job_backoff_base_seconds,
            max_attempts=settings.job_max_attempts,
        )
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    main()
