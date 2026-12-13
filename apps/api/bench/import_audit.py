"""CLI for the v1.0 exit import audit (#16): generate + import + reconcile.

Usage (from apps/api):
  TEST_DATABASE_URL=postgresql+psycopg://nagame:change-me@127.0.0.1:55449/nagame_test16 \
    uv run python bench/import_audit.py --count 10000

Refuses to run against a database whose name lacks test/bench/audit unless
--force is given (the audit truncates the projection tables first). Scratch
tree + library live under --work-root (default: apps/api/.audit16/), inside
the worktree; removed afterwards unless --keep. Prints the JSON report.
Re-run against a fresh test DB any time; the tree is deterministic (seed 16).
"""

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy import create_engine

from nagame.import_audit import generate_tree, reset_projection, run_audit


def _migrate(database_url: str) -> None:
    """Bring the target database to Alembic head (same path as the test fixtures)."""
    from alembic.config import Config

    from alembic import command

    api_dir = Path(__file__).resolve().parents[1]
    os.environ["DATABASE_URL"] = database_url

    config = Config(str(api_dir / "alembic.ini"))
    config.set_main_option("script_location", str(api_dir / "alembic"))
    command.upgrade(config, "head")


def main() -> int:
    """Generate the synthetic tree, run the real import, print the audit JSON."""
    parser = argparse.ArgumentParser(description="nagame v1.0 exit import audit")
    parser.add_argument("--count", type=int, default=10000)
    parser.add_argument("--seed", type=int, default=16)
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL") or os.environ.get("TEST_DATABASE_URL") or "",
    )
    parser.add_argument(
        "--work-root",
        default=str(Path(__file__).resolve().parents[1] / ".audit16"),
        help="scratch dir for source tree + library (inside the worktree)",
    )
    parser.add_argument("--keep", action="store_true", help="keep the scratch tree/library")
    parser.add_argument("--force", action="store_true", help="run on a non-test database")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url (or DATABASE_URL/TEST_DATABASE_URL) is required")
    db_name = urlparse(args.database_url).path.lstrip("/")
    if not args.force and not any(s in db_name for s in ("test", "bench", "audit")):
        parser.error(
            f"refusing to truncate database {db_name!r}: "
            "name must contain test/bench/audit (or --force)"
        )
    work_root = Path(args.work_root)
    if work_root.exists():
        shutil.rmtree(work_root)
    source = work_root / "src"
    library = work_root / "library"
    library.mkdir(parents=True)
    generated = generate_tree(source, args.count, seed=args.seed)
    _migrate(args.database_url)
    engine = create_engine(args.database_url)
    try:
        reset_projection(engine)
        report = run_audit(source, library, engine)
    finally:
        engine.dispose()
    report["generated"] = generated
    report_path = work_root / "report.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    if not args.keep:
        unreadable = source / "specials" / "unreadable.png"
        if unreadable.exists():
            unreadable.chmod(0o644)
        report_path.unlink(missing_ok=True)
        shutil.rmtree(work_root, ignore_errors=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
