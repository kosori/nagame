"""Owner auth service: CLI provisioning, sessions, scoped tokens, password rule."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session, sessionmaker

from nagame import auth_service
from nagame.models import ApiToken, Owner

OWNER_PASSWORD = "correct horse battery staple"
NEW_PASSWORD = "new password for reset-flow"


@pytest.fixture()
def factory(clean_auth_db: sessionmaker[Session]) -> sessionmaker[Session]:
    """Session factory over a cleaned auth schema."""
    return clean_auth_db


def make_owner(factory: sessionmaker[Session], username: str = "alice") -> Owner:
    """Create the Owner through the service seam."""
    with factory() as db:
        return auth_service.create_owner(db, username, OWNER_PASSWORD)


def test_create_owner_succeeds_exactly_once(factory: sessionmaker[Session]) -> None:
    make_owner(factory)
    with factory() as db, pytest.raises(auth_service.OwnerExistsError):
        auth_service.create_owner(db, "bob", OWNER_PASSWORD)


def test_password_minimum_twelve_no_composition(factory: sessionmaker[Session]) -> None:
    with factory() as db, pytest.raises(auth_service.WeakPasswordError):
        auth_service.create_owner(db, "alice", "short")
    # 12+ chars, no composition rules: all-lowercase passphrase is fine.
    with factory() as db:
        user = auth_service.create_owner(db, "alice", "abcdefghijkl")
    assert user.username == "alice"


def test_authenticate_roundtrip_and_wrong_password(factory: sessionmaker[Session]) -> None:
    make_owner(factory)
    with factory() as db:
        assert auth_service.authenticate(db, "alice", OWNER_PASSWORD) is not None
        assert auth_service.authenticate(db, "alice", "wrong password here") is None
        assert auth_service.authenticate(db, "ghost", OWNER_PASSWORD) is None


def test_session_hash_at_rest_and_sliding_and_absolute_expiry(
    factory: sessionmaker[Session],
) -> None:
    user = make_owner(factory)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with factory() as db:
        tokens = auth_service.create_session(db, user, now=start)
    with factory() as db:
        row = auth_service.get_session_row(db, auth_service.hash_secret(tokens.raw_session))
        assert row is not None
        assert row.token_hash == auth_service.hash_secret(tokens.raw_session)
        assert row.token_hash != tokens.raw_session
        assert row.expires_at == start + timedelta(days=30)
        assert row.absolute_expires_at == start + timedelta(days=90)

    # Sliding: touching at +20d extends expiry to +50d, still resolvable at +49d.
    with factory() as db:
        resolved = auth_service.resolve_session(
            db, tokens.raw_session, now=start + timedelta(days=20)
        )
        assert resolved is not None
        assert resolved[1].expires_at == start + timedelta(days=50)
    with factory() as db:
        assert (
            auth_service.resolve_session(db, tokens.raw_session, now=start + timedelta(days=49))
            is not None
        )
    # Idle past the (extended) sliding window (+49d touch -> +79d expiry): rejected.
    with factory() as db:
        assert (
            auth_service.resolve_session(db, tokens.raw_session, now=start + timedelta(days=80))
            is None
        )


def test_session_expires_without_touch_and_absolute_cap(factory: sessionmaker[Session]) -> None:
    user = make_owner(factory)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with factory() as db:
        tokens = auth_service.create_session(db, user, now=start)
    with factory() as db:
        assert (
            auth_service.resolve_session(db, tokens.raw_session, now=start + timedelta(days=31))
            is None
        )
    with factory() as db:
        fresh = auth_service.create_session(db, user, now=start)
    # Keep sliding every 20d; expiry must never pass the 90d absolute cap.
    current = start
    for _ in range(4):
        current += timedelta(days=20)
        with factory() as db:
            resolved = auth_service.resolve_session(db, fresh.raw_session, now=current)
            assert resolved is not None
            assert resolved[1].expires_at <= start + timedelta(days=90)
    with factory() as db:
        assert (
            auth_service.resolve_session(db, fresh.raw_session, now=start + timedelta(days=91))
            is None
        )


def test_reset_password_invalidates_sessions(factory: sessionmaker[Session]) -> None:
    user = make_owner(factory)
    with factory() as db:
        tokens = auth_service.create_session(db, user)
    with factory() as db:
        auth_service.reset_password(db, "alice", NEW_PASSWORD)
    with factory() as db:
        assert auth_service.resolve_session(db, tokens.raw_session) is None
        assert auth_service.authenticate(db, "alice", OWNER_PASSWORD) is None
        assert auth_service.authenticate(db, "alice", NEW_PASSWORD) is not None


def test_reset_password_rejects_short_and_unknown(factory: sessionmaker[Session]) -> None:
    make_owner(factory)
    with factory() as db, pytest.raises(auth_service.WeakPasswordError):
        auth_service.reset_password(db, "alice", "short")
    with factory() as db, pytest.raises(LookupError):
        auth_service.reset_password(db, "ghost", NEW_PASSWORD)


def test_api_token_show_once_hash_and_prefix(factory: sessionmaker[Session]) -> None:
    user = make_owner(factory)
    with factory() as db:
        token, raw = auth_service.create_api_token(db, user, "extension", "add")
    assert raw.startswith("naga_add_")
    with factory() as db:
        rows = db.query(ApiToken).all()
        assert len(rows) == 1
        assert rows[0].token_hash == auth_service.hash_secret(raw)
        assert raw not in (rows[0].token_hash, rows[0].name)
        assert rows[0].scope == "add"
        assert auth_service.resolve_api_token(db, raw) is not None


def test_api_token_revoke_rejects_afterwards(factory: sessionmaker[Session]) -> None:
    user = make_owner(factory)
    with factory() as db:
        token, raw = auth_service.create_api_token(db, user, "script", "read")
    with factory() as db:
        assert auth_service.revoke_api_token(db, token.id) is True
    with factory() as db:
        assert auth_service.resolve_api_token(db, raw) is None
        assert auth_service.revoke_api_token(db, token.id) is True  # idempotent


def test_scope_hierarchy_read_add_write() -> None:
    assert auth_service.scope_satisfies("read", "read")
    assert not auth_service.scope_satisfies("read", "add")
    assert not auth_service.scope_satisfies("read", "write")
    assert auth_service.scope_satisfies("add", "read")
    assert auth_service.scope_satisfies("add", "add")
    assert not auth_service.scope_satisfies("add", "write")
    assert auth_service.scope_satisfies("write", "write")
    with pytest.raises(PermissionError):
        auth_service.require_scope("read", "add")
    # Owner session (scope None) satisfies everything.
    auth_service.require_scope(None, "write")


def test_create_token_rejects_bad_scope(factory: sessionmaker[Session]) -> None:
    user = make_owner(factory)
    with factory() as db, pytest.raises(ValueError):
        auth_service.create_api_token(db, user, "bad", "owner")
