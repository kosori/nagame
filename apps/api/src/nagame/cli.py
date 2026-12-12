"""`nagame` CLI: interactive Owner provisioning and password reset.

Passwords are only ever prompted for (getpass, typed twice) — never accepted
from argv or environment, and there is no web setup route in any state.
Run inside the container (`docker compose exec api nagame create-owner`).
"""

import argparse
import getpass
import sys

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from nagame import auth_service
from nagame.config import Settings


def _session_factory() -> sessionmaker[Session]:
    """Build a sessionmaker from configured settings (env DATABASE_URL wins)."""
    engine = create_engine(Settings().database_url)
    return sessionmaker(bind=engine, expire_on_commit=False)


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


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint. Returns a process exit code."""
    parser = argparse.ArgumentParser(prog="nagame", description="nagame administration CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("create-owner", help="provision the single Owner (interactive)")
    subparsers.add_parser("reset-password", help="reset a password (interactive, shell-only)")
    args = parser.parse_args(argv)
    factory = _session_factory()
    if args.command == "create-owner":
        return _create_owner(factory)
    return _reset_password(factory)


if __name__ == "__main__":
    raise SystemExit(main())
