"""`nagame` CLI: thin adapter over service layers (ingest + auth).

Commands: import [--dry-run] [path], rebuild-index, verify [--repair],
rewrite-meta, watch [--once], backfill-histograms [--limit N] [--item-id ID],
backfill-thumbs [--limit N] [--item-id ID],
create-owner, reset-password. Exit code 1 when
the operation reports errors. Auth passwords are only ever prompted for
(getpass, typed twice) — never accepted from argv or environment, and there
is no web setup route in any state.
"""

import argparse
import getpass
import json
import sys
import time
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from nagame import auth_service
from nagame.config import Settings
from nagame.imports import (
    DiskCriticalError,
    DiskInsufficientError,
    ZipImportError,
    ensure_disk_capacity,
    import_zip,
)
from nagame.ingest import (
    InboxWatcher,
    build_plan,
    execute_import,
    rebuild_index,
    rewrite_meta,
    verify_library,
)


def _engine():
    """Engine from environment settings (no connection until first query)."""
    return create_engine(Settings().database_url)


def _auth_session_factory() -> sessionmaker[Session]:
    """Sessionmaker for auth commands, from configured settings."""
    return sessionmaker(bind=_engine(), expire_on_commit=False)


def _prompt_new_password() -> str:
    """Prompt twice for a new password; raise ValueError on mismatch/short input."""
    first = getpass.getpass("Password: ")
    second = getpass.getpass("Confirm password: ")
    if first != second:
        raise ValueError("passwords do not match")
    auth_service.validate_password(first)
    return first


def _create_owner(factory: sessionmaker[Session]) -> int:
    """`create-owner`: exactly once; refuses when an Owner exists."""
    username = input("Owner username: ").strip()
    if not username:
        print("error: username must not be empty", file=sys.stderr)
        return 1
    try:
        password = _prompt_new_password()
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    try:
        with factory() as db:
            auth_service.create_owner(db, username, password)
    except auth_service.OwnerExistsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"Owner '{username}' created.")
    return 0


def _reset_password(factory: sessionmaker[Session]) -> int:
    """`reset-password`: set a new password; all sessions are invalidated."""
    username = input("Username: ").strip()
    try:
        password = _prompt_new_password()
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    try:
        with factory() as db:
            auth_service.reset_password(db, username, password)
    except LookupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"Password for '{username}' reset; all sessions invalidated.")
    return 0


def _print(payload: dict) -> None:
    """Emit one JSON document to stdout."""
    print(json.dumps(payload, indent=2, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint (`nagame` script). Returns a process exit code."""
    parser = argparse.ArgumentParser(prog="nagame", description="nagame library CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_import = sub.add_parser("import", help="import a file or folder tree (default: inbox)")
    p_import.add_argument("path", nargs="?", default=None)
    p_import.add_argument("--dry-run", action="store_true", help="pure plan, no writes")
    p_import.add_argument("--no-hash", action="store_true", help="fast plan without hashing")
    p_import.add_argument("--batch-id", default=None)

    p_zip = sub.add_parser("import-zip", help="import a capped zip archive (quota extraction)")
    p_zip.add_argument("path", help="zip archive to import")
    p_zip.add_argument("--folder", default=None, help="drop-context Folder prefix")
    p_zip.add_argument("--batch-id", default=None)

    sub.add_parser("rebuild-index", help="rebuild the DB projection from library files")
    p_verify = sub.add_parser("verify", help="verify library files against the projection")
    p_verify.add_argument(
        "--repair",
        action="store_true",
        help=(
            "adopt unprojected, re-project meta-ahead into the DB, rewrite "
            "corrupt meta from the DB, reap unadoptable orphan dirs (no DB row); "
            "conflicts stay untouched (exit 1)"
        ),
    )
    sub.add_parser(
        "rewrite-meta",
        help=(
            "rewrite corrupt/sha-mismatch meta.json from the DB (seq-ahead meta is never rewritten)"
        ),
    )

    p_watch = sub.add_parser("watch", help="poll the inbox and import stable files")
    p_watch.add_argument("--interval", type=float, default=5.0)
    p_watch.add_argument("--once", action="store_true", help="single pass then exit")

    p_backfill = sub.add_parser(
        "backfill-histograms",
        help="recompute 2%-filtered histograms + k-means palettes from sidecars only",
    )
    p_backfill.add_argument("--limit", type=int, default=None, help="max Items to scan")
    p_backfill.add_argument("--item-id", default=None, help="single Item to backfill")

    p_thumbs = sub.add_parser(
        "backfill-thumbs",
        help="derive missing thumb128.webp tiers from existing thumb256 files",
    )
    p_thumbs.add_argument("--limit", type=int, default=None, help="max Items to scan")
    p_thumbs.add_argument("--item-id", default=None, help="single Item to backfill")

    sub.add_parser("create-owner", help="provision the single Owner (interactive)")
    sub.add_parser("reset-password", help="reset a password (interactive, shell-only)")

    args = parser.parse_args(argv)
    if args.command == "create-owner":
        return _create_owner(_auth_session_factory())
    if args.command == "reset-password":
        return _reset_password(_auth_session_factory())
    settings = Settings()
    library = Path(settings.library_path)
    engine = _engine()

    if args.command == "import":
        source = Path(args.path) if args.path else Path(settings.inbox_path)
        if args.dry_run:
            plan = build_plan(source, engine=engine, hash_files=not args.no_hash)
            _print(plan.to_dict())
            return 1 if plan.errors else 0
        try:
            # #33: hashed plan first — capacity preflight on projected new
            # bytes before execute writes anything.
            plan = build_plan(source, engine=engine, hash_files=True)
            ensure_disk_capacity(library, plan.projected_bytes)
            result = execute_import(source, library=library, engine=engine, batch_id=args.batch_id)
        except (DiskCriticalError, DiskInsufficientError) as exc:
            _print({"error": "disk_refused", "detail": str(exc)})
            return 1
        _print(result.to_dict())
        return 1 if result.errors else 0

    if args.command == "import-zip":
        try:
            outcome = import_zip(
                Path(args.path),
                library=library,
                engine=engine,
                batch_id=args.batch_id,
                folder=args.folder,
            )
        except (ZipImportError, DiskCriticalError, DiskInsufficientError, ValueError) as exc:
            _print({"error": "zip_import_rejected", "detail": str(exc)})
            return 1
        _print(outcome.to_dict())
        return 1 if outcome.result.errors else 0

    if args.command == "rebuild-index":
        result = rebuild_index(library, engine=engine)
        _print(result.to_dict())
        return 1 if result.errors else 0

    if args.command == "verify":
        report = verify_library(library, engine=engine, repair=args.repair)
        _print(report.to_dict())
        return 0 if report.ok else 1

    if args.command == "rewrite-meta":
        fixed = rewrite_meta(library, engine)
        _print({"rewritten": fixed})
        return 0

    if args.command == "backfill-histograms":
        from nagame.preview import backfill_histograms

        try:
            result = backfill_histograms(engine, library, limit=args.limit, item_id=args.item_id)
        except ValueError as exc:
            _print({"error": "backfill_rejected", "detail": str(exc)})
            return 1
        _print(result.to_dict())
        return 1 if result.errors else 0

    if args.command == "backfill-thumbs":
        from nagame.preview import backfill_thumbs

        try:
            result = backfill_thumbs(engine, library, limit=args.limit, item_id=args.item_id)
        except ValueError as exc:
            _print({"error": "backfill_rejected", "detail": str(exc)})
            return 1
        _print(result.to_dict())
        return 1 if result.errors else 0

    if args.command == "watch":
        watcher = InboxWatcher(Path(settings.inbox_path), library)
        while True:
            moved = watcher.drain_ready()
            if moved:
                try:
                    result = execute_import(
                        library / "staging" / "inbox", library=library, engine=engine
                    )
                except (DiskCriticalError, DiskInsufficientError) as exc:
                    # Files stay staged; next poll retries after space frees.
                    _print({"error": "disk_refused", "detail": str(exc)})
                    if args.once:
                        return 1
                    time.sleep(args.interval)
                    continue
                _print(result.to_dict())
                for path in moved:
                    path.unlink(missing_ok=True)
                _prune(library / "staging" / "inbox")
            if args.once:
                return 0
            time.sleep(args.interval)

    return 2


def _prune(root: Path) -> None:
    """Remove empty directories under root, deepest first."""
    if not root.is_dir():
        return
    for path in sorted(root.rglob("*"), reverse=True):
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()


if __name__ == "__main__":
    sys.exit(main())
