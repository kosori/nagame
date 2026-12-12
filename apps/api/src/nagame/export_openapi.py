"""No-DB OpenAPI export: writes apps/api/openapi.json from create_app()."""

import json
from pathlib import Path

from nagame.main import create_app


def main() -> None:
    """Export the OpenAPI document. create_app() never touches the DB."""
    out = Path(__file__).resolve().parents[2] / "openapi.json"
    out.write_text(json.dumps(create_app().openapi(), indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
