"""Auth service layer: Owner provisioning, passwords, sessions, scoped tokens.

Seam rules from the spec: passwords are Argon2id-hashed; sessions and API
tokens are opaque, SHA-256-hashed at rest, and shown to the caller exactly
once (the raw value exists only in the return value of the create call).
Sessions slide 30 days and die absolutely at 90 days; login rotates.
"""

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from nagame.models import ApiToken, AuthSession, Owner

MIN_PASSWORD_LENGTH = 12
SESSION_SLIDING_TTL = timedelta(days=30)
SESSION_ABSOLUTE_TTL = timedelta(days=90)
# Stored scope labels stay single-valued (DB check constraint); capabilities
# are computed from the label, never stored. The `agent` scope from the spec
# (v2 MCP: write minus shares/users/bulk-export) is explicitly deferred to
# v2 — do not add it here until that phase; write tokens cover automation.
TOKEN_SCOPES: tuple[str, ...] = ("read", "add", "write")
CAPABILITIES: dict[str, frozenset[str]] = {
    "read": frozenset({"read"}),
    "add": frozenset({"add"}),
    "write": frozenset({"read", "add", "write"}),
}

_hasher = PasswordHasher()
# Verified against when the username is unknown, so login timing does not
# reveal whether an account exists.
_dummy_hash: str = _hasher.hash("nagame-timing-equalizer-password")


class OwnerExistsError(Exception):
    """Raised when creating an Owner while one already exists."""


class WeakPasswordError(ValueError):
    """Raised when a password violates the length-only rule."""


@dataclass(frozen=True)
class SessionTokens:
    """Raw session + CSRF values; returned once, never persisted."""

    raw_session: str
    raw_csrf: str


def utcnow() -> datetime:
    """Current time as timezone-aware UTC."""
    return datetime.now(UTC)


def validate_password(password: str) -> None:
    """Enforce the only password rule: at least 12 characters, no composition."""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise WeakPasswordError(f"password must be at least {MIN_PASSWORD_LENGTH} characters long")


def hash_password(password: str) -> str:
    """Hash a password with Argon2id."""
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """Check a password against a stored Argon2id hash; False on any mismatch."""
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def hash_secret(raw: str) -> str:
    """SHA-256 hex digest of an opaque token (sessions, API tokens, CSRF)."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _new_raw_secret() -> str:
    """Generate a 256-bit opaque secret, urlsafe-encoded."""
    return secrets.token_urlsafe(32)


def get_owner(db: Session) -> Owner | None:
    """Return the single Owner row, if provisioned."""
    return db.scalar(select(Owner))


def get_owner_by_username(db: Session, username: str) -> Owner | None:
    """Return the Owner with this username, if any."""
    return db.scalar(select(Owner).where(Owner.username == username))


def create_owner(db: Session, username: str, password: str) -> Owner:
    """Provision the one Owner. Refuses when an Owner already exists."""
    if not username.strip():
        raise ValueError("username must not be empty")
    validate_password(password)
    if get_owner(db) is not None:
        raise OwnerExistsError("an Owner already exists; use reset-password instead")
    owner = Owner(username=username.strip(), password_hash=hash_password(password))
    db.add(owner)
    db.commit()
    db.refresh(owner)
    return owner


def reset_password(db: Session, username: str, new_password: str) -> Owner:
    """Reset a password and invalidate every existing session for the user.

    API tokens are left intact: they are independent credentials, revocable
    individually by the Owner.
    """
    validate_password(new_password)
    owner = get_owner_by_username(db, username)
    if owner is None:
        raise LookupError(f"no such Owner: {username}")
    owner.password_hash = hash_password(new_password)
    db.execute(delete(AuthSession).where(AuthSession.user_id == owner.id))
    db.commit()
    db.refresh(owner)
    return owner


def authenticate(db: Session, username: str, password: str) -> Owner | None:
    """Verify username+password; None on any failure (timing-equalized)."""
    owner = get_owner_by_username(db, username)
    if owner is None:
        verify_password(_dummy_hash, password)
        return None
    if not verify_password(owner.password_hash, password):
        return None
    return owner


def create_session(db: Session, owner: Owner, now: datetime | None = None) -> SessionTokens:
    """Create a session: 30d sliding expiry under a 90d absolute cap."""
    moment = now or utcnow()
    raw_session = _new_raw_secret()
    raw_csrf = _new_raw_secret()
    row = AuthSession(
        user_id=owner.id,
        token_hash=hash_secret(raw_session),
        csrf_token_hash=hash_secret(raw_csrf),
        created_at=moment,
        last_seen_at=moment,
        expires_at=moment + SESSION_SLIDING_TTL,
        absolute_expires_at=moment + SESSION_ABSOLUTE_TTL,
    )
    db.add(row)
    db.commit()
    return SessionTokens(raw_session=raw_session, raw_csrf=raw_csrf)


def get_session_row(db: Session, token_hash: str) -> AuthSession | None:
    """Look up a session row by its stored token hash."""
    return db.scalar(select(AuthSession).where(AuthSession.token_hash == token_hash))


def resolve_session(
    db: Session, raw_session: str, now: datetime | None = None
) -> tuple[Owner, AuthSession] | None:
    """Resolve a raw session token, sliding its expiry; None when invalid/expired."""
    moment = now or utcnow()
    row = get_session_row(db, hash_secret(raw_session))
    if row is None:
        return None
    if moment >= row.expires_at or moment >= row.absolute_expires_at:
        db.delete(row)
        db.commit()
        return None
    owner = db.get(Owner, row.user_id)
    if owner is None:
        db.delete(row)
        db.commit()
        return None
    row.last_seen_at = moment
    row.expires_at = min(moment + SESSION_SLIDING_TTL, row.absolute_expires_at)
    db.commit()
    db.refresh(row)
    return owner, row


def destroy_session(db: Session, row: AuthSession) -> None:
    """Delete a session row (logout / rotation)."""
    db.delete(row)
    db.commit()


def destroy_session_by_raw(db: Session, raw_session: str) -> None:
    """Delete the session carrying this raw token, if present (login rotation)."""
    row = get_session_row(db, hash_secret(raw_session))
    if row is not None:
        destroy_session(db, row)


def scope_satisfies(granted: str, required: str) -> bool:
    """True when the granted scope's CAPABILITIES include `required`'s set.

    (#23 breaking expansion/mapping: legacy `write` tokens keep {read,add,
    write}; legacy `add` tokens lose `read` — stored labels are unchanged.)
    """
    if granted not in CAPABILITIES or required not in CAPABILITIES:
        return False
    return CAPABILITIES[required] <= CAPABILITIES[granted]


def require_scope(granted: str | None, required: str) -> None:
    """Raise PermissionError unless the granted scope covers `required`.

    `granted=None` means the Owner session, which satisfies every scope.
    """
    if granted is None:
        return
    if not scope_satisfies(granted, required):
        raise PermissionError(f"token scope '{granted}' does not cover '{required}'")


def create_api_token(
    db: Session, owner: Owner, name: str, scope: str, now: datetime | None = None
) -> tuple[ApiToken, str]:
    """Create a scoped token; the raw `naga_<scope>_` value is returned once."""
    if scope not in TOKEN_SCOPES:
        raise ValueError(f"invalid token scope: {scope}")
    if not name.strip():
        raise ValueError("token name must not be empty")
    raw = f"naga_{scope}_{_new_raw_secret()}"
    token = ApiToken(
        user_id=owner.id,
        name=name.strip(),
        scope=scope,
        token_hash=hash_secret(raw),
        created_at=now or utcnow(),
    )
    db.add(token)
    db.commit()
    db.refresh(token)
    return token, raw


def resolve_api_token(
    db: Session, raw_token: str, now: datetime | None = None
) -> tuple[Owner, ApiToken] | None:
    """Resolve a raw API token; None when unknown or revoked. Touches last_used_at."""
    token = db.scalar(select(ApiToken).where(ApiToken.token_hash == hash_secret(raw_token)))
    if token is None or token.revoked_at is not None:
        return None
    owner = db.get(Owner, token.user_id)
    if owner is None:
        return None
    token.last_used_at = now or utcnow()
    db.commit()
    db.refresh(token)
    return owner, token


def get_api_token(db: Session, token_id: uuid.UUID) -> ApiToken | None:
    """Look up an API token row by id."""
    return db.get(ApiToken, token_id)


def list_api_tokens(db: Session, owner_id: uuid.UUID) -> list[ApiToken]:
    """List the Owner's API tokens (metadata only; hashes never leave the service)."""
    return list(
        db.scalars(
            select(ApiToken).where(ApiToken.user_id == owner_id).order_by(ApiToken.created_at)
        )
    )


def revoke_api_token(db: Session, token_id: uuid.UUID, now: datetime | None = None) -> bool:
    """Revoke a token by id. False when no such token exists; idempotent."""
    token = db.get(ApiToken, token_id)
    if token is None:
        return False
    if token.revoked_at is None:
        token.revoked_at = now or utcnow()
        db.commit()
    return True
