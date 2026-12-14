"""CLI seam: create-owner exactly once, reset-password, interactive prompts only."""

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy.orm import Session, sessionmaker

from nagame import auth_service, cli


@pytest.fixture()
def factory(clean_auth_db: sessionmaker[Session]) -> sessionmaker[Session]:
    """Session factory over a cleaned auth schema."""
    return clean_auth_db


@pytest.fixture()
def prompts(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """Script input()/getpass() answers; recorded for assertions."""
    answers: dict[str, Any] = {"username": "alice", "passwords": []}

    def fake_input(_prompt: str = "") -> str:
        return answers["username"]

    def fake_getpass(_prompt: str = "") -> str:
        return answers["passwords"].pop(0)

    monkeypatch.setattr("builtins.input", fake_input)
    monkeypatch.setattr(cli.getpass, "getpass", fake_getpass)
    yield answers


def queue_passwords(prompts: dict[str, Any], *passwords: str) -> None:
    """Queue getpass answers in order."""
    prompts["passwords"] = list(passwords)


def test_create_owner_cli_then_refuses_second_run(
    prompts: dict[str, Any],
    factory: sessionmaker[Session],
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    queue_passwords(prompts, "correct horse battery", "correct horse battery")
    assert cli.main(["create-owner"]) == 0
    with factory() as db:
        assert auth_service.authenticate(db, "alice", "correct horse battery") is not None
    queue_passwords(prompts, "correct horse battery", "correct horse battery")
    assert cli.main(["create-owner"]) == 1


def test_create_owner_cli_rejects_short_and_mismatched(
    prompts: dict[str, Any], database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    queue_passwords(prompts, "short", "short")
    assert cli.main(["create-owner"]) == 1
    queue_passwords(prompts, "correct horse battery", "different passphrase!")
    assert cli.main(["create-owner"]) == 1


def test_reset_password_cli_invalidates_sessions(
    prompts: dict[str, Any],
    factory: sessionmaker[Session],
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    with factory() as db:
        user = auth_service.create_owner(db, "alice", "correct horse battery")
        tokens = auth_service.create_session(db, user)
    queue_passwords(prompts, "brand new passphrase", "brand new passphrase")
    assert cli.main(["reset-password"]) == 0
    with factory() as db:
        assert auth_service.resolve_session(db, tokens.raw_session) is None
        assert auth_service.authenticate(db, "alice", "brand new passphrase") is not None


def test_cli_takes_no_password_argument() -> None:
    """No env/arg passwords: --password is rejected by argparse."""
    with pytest.raises(SystemExit) as exc:
        cli.main(["create-owner", "--password", "whatever-passxx"])
    assert exc.value.code == 2
