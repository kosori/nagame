"""Light worker entrypoint: `python -m nagame.worker` (job claiming lands later)."""

import time


def main() -> None:
    """Idle loop stub; claiming jobs with FOR UPDATE SKIP LOCKED comes later."""
    while True:
        time.sleep(60)


if __name__ == "__main__":
    main()
