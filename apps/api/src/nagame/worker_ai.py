"""AI worker entrypoint: `python -m nagame.worker_ai` (Compose profile `ai`)."""

import time


def main() -> None:
    """Idle loop stub; AI lanes (embeddings/OCR) claim jobs in later tickets."""
    while True:
        time.sleep(60)


if __name__ == "__main__":
    main()
