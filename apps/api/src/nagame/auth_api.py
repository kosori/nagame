"""Auth HTTP adapter: login/logout/me + token CRUD over the auth service.

Security shape (spec): cookie auth is GET/HEAD-only. Mutations presented with
a session cookie must double-submit `X-CSRF-Token` (header == csrf cookie ==
hash stored on the session row); Bearer-token mutations are CSRF-exempt.
Token management is Owner-session-only — never any API token.
"""

import hashlib
import hmac
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nagame import auth_service
from nagame.auth_service import TOKEN_SCOPES
from nagame.config import Settings
from nagame.models import ApiToken, AuthSession, User

CSRF_COOKIE_NAME = "nagame_csrf"
CSRF_HEADER = "x-csrf-token"
TokenScope = Literal["read", "add", "write"]


@dataclass(frozen=True)
class Principal:
    """The authenticated caller: Owner session or scoped API token."""

    user: User
    kind: Literal["session", "token"]
    scope: str | None
    auth_session: AuthSession | None = None
    api_token: ApiToken | None = None


def session_cookie_name(settings: Settings) -> str:
    """Session cookie name; __Host- prefixed only when the origin is host-locked."""
    return "__Host-nagame_session" if settings.cookie_host_locked else "nagame_session"


def get_db(request: Request) -> Iterator[Session]:
    """Yield a DB session from the app-bound sessionmaker."""
    factory = request.app.state.session_factory
    with factory() as session:
        yield session


def _bearer_raw(request: Request) -> str | None:
    """Extract the raw token from an Authorization: Bearer header, if present."""
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    return None


def get_current_principal(request: Request, db: Annotated[Session, Depends(get_db)]) -> Principal:
    """Resolve Bearer token first, then session cookie. 401 when neither is valid."""
    raw_token = _bearer_raw(request)
    if raw_token is not None:
        resolved = auth_service.resolve_api_token(db, raw_token)
        if resolved is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="unauthenticated")
        user, token = resolved
        return Principal(user=user, kind="token", scope=token.scope, api_token=token)
    settings: Settings = request.app.state.settings
    raw_session = request.cookies.get(session_cookie_name(settings))
    if raw_session:
        resolved_session = auth_service.resolve_session(db, raw_session)
        if resolved_session is not None:
            user, row = resolved_session
            return Principal(user=user, kind="session", scope=None, auth_session=row)
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="unauthenticated")


def require_csrf_token(
    request: Request,
    principal: Annotated[Principal, Depends(get_current_principal)],
) -> Principal:
    """Kist rule: Bearer mutations pass; session-cookie mutations need double-submit CSRF."""
    if principal.kind == "token":
        return principal
    settings: Settings = request.app.state.settings
    header_value = request.headers.get(CSRF_HEADER, "")
    cookie_value = request.cookies.get(CSRF_COOKIE_NAME, "")
    row = principal.auth_session
    if (
        row is None
        or not header_value
        or not hmac.compare_digest(header_value, cookie_value)
        or not hmac.compare_digest(
            hashlib.sha256(header_value.encode("utf-8")).hexdigest(), row.csrf_token_hash
        )
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="csrf_failed")
    _ = settings
    return principal


def require_owner_session(
    principal: Annotated[Principal, Depends(get_current_principal)],
) -> Principal:
    """Owner-session-only gate (token/user management, hard delete): Bearer never passes."""
    if principal.kind != "session":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="owner_session_required")
    return principal


def require_token_scope(required: str) -> Callable[..., Principal]:
    """Dependency factory: session passes all; tokens need scope covering `required`."""

    def dep(
        principal: Annotated[Principal, Depends(get_current_principal)],
    ) -> Principal:
        try:
            auth_service.require_scope(principal.scope, required)
        except PermissionError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="insufficient_scope"
            ) from exc
        return principal

    return dep


class LoginRequest(BaseModel):
    """Login credentials (username is the CLI-provisioned Owner name)."""

    username: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=1024)


class SetupStatusResponse(BaseModel):
    """First-run probe (#15): whether the single Owner exists yet (boolean only)."""

    owner_exists: bool


class MeResponse(BaseModel):
    """Current principal as seen by the client."""

    id: uuid.UUID
    username: str
    role: str
    auth_kind: str
    scope: str | None = None


class TokenCreateRequest(BaseModel):
    """Create a scoped API token."""

    name: str = Field(min_length=1, max_length=255)
    scope: TokenScope


class TokenResponse(BaseModel):
    """Token metadata (never the raw value or its hash)."""

    id: uuid.UUID
    name: str
    scope: str
    created_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None


class TokenCreateResponse(TokenResponse):
    """Token metadata plus the raw show-once value, returned only here."""

    token: str


def _set_auth_cookies(
    response: Response, settings: Settings, tokens: auth_service.SessionTokens
) -> None:
    """Set session (HttpOnly) + CSRF (JS-readable) cookies, Secure, SameSite=Lax."""
    max_age = int(auth_service.SESSION_SLIDING_TTL.total_seconds())
    response.set_cookie(
        session_cookie_name(settings),
        tokens.raw_session,
        max_age=max_age,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    response.set_cookie(
        CSRF_COOKIE_NAME,
        tokens.raw_csrf,
        max_age=max_age,
        path="/",
        secure=True,
        httponly=False,
        samesite="lax",
    )


def _clear_auth_cookies(response: Response, settings: Settings) -> None:
    """Expire both auth cookies with the same attributes they were set with."""
    response.delete_cookie(
        session_cookie_name(settings), path="/", secure=True, httponly=True, samesite="lax"
    )
    response.delete_cookie(CSRF_COOKIE_NAME, path="/", secure=True, httponly=False, samesite="lax")


def _token_response(token: ApiToken) -> TokenResponse:
    """Project a token row to its public metadata shape."""
    return TokenResponse(
        id=token.id,
        name=token.name,
        scope=token.scope,
        created_at=token.created_at,
        last_used_at=token.last_used_at,
        revoked_at=token.revoked_at,
    )


router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/setup-status", response_model=SetupStatusResponse)
def setup_status(
    db: Annotated[Session, Depends(get_db)],
) -> SetupStatusResponse:
    """Read-only first-run probe: the web shell shows CLI guidance when false.

    Never a setup route: it creates nothing and accepts no credentials;
    Owner creation stays CLI-only (`nagame create-owner`) in every state.
    """
    return SetupStatusResponse(owner_exists=auth_service.get_owner(db) is not None)


@router.post("/login")
def login(
    body: LoginRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    """Authenticate and rotate: any presented session is destroyed, a fresh one issued."""
    settings: Settings = request.app.state.settings
    presented = request.cookies.get(session_cookie_name(settings))
    if presented:
        auth_service.destroy_session_by_raw(db, presented)
    user = auth_service.authenticate(db, body.username, body.password)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid credentials")
    tokens = auth_service.create_session(db, user)
    response = Response(
        content=MeResponse(
            id=user.id, username=user.username, role=user.role, auth_kind="session"
        ).model_dump_json(),
        media_type="application/json",
    )
    _set_auth_cookies(response, settings, tokens)
    return response


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    request: Request,
    principal: Annotated[Principal, Depends(require_owner_session)],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    """Destroy the caller's session and clear auth cookies. Owner-session + CSRF only."""
    settings: Settings = request.app.state.settings
    if principal.auth_session is not None:
        auth_service.destroy_session(db, principal.auth_session)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_auth_cookies(response, settings)
    return response


@router.get("/me", response_model=MeResponse)
def me(
    principal: Annotated[Principal, Depends(get_current_principal)],
) -> MeResponse:
    """Current principal: session cookie (GET ok) or Bearer token of any scope."""
    return MeResponse(
        id=principal.user.id,
        username=principal.user.username,
        role=principal.user.role,
        auth_kind=principal.kind,
        scope=principal.scope,
    )


@router.post("/tokens", response_model=TokenCreateResponse, status_code=status.HTTP_201_CREATED)
def create_token(
    body: TokenCreateRequest,
    principal: Annotated[Principal, Depends(require_owner_session)],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
    db: Annotated[Session, Depends(get_db)],
) -> TokenCreateResponse:
    """Create a scoped token. Owner session + CSRF only; raw value shown once."""
    assert body.scope in TOKEN_SCOPES
    token, raw = auth_service.create_api_token(db, principal.user, body.name, body.scope)
    base = _token_response(token)
    return TokenCreateResponse(**base.model_dump(), token=raw)


@router.get("/tokens", response_model=list[TokenResponse])
def list_tokens(
    principal: Annotated[Principal, Depends(require_owner_session)],
    db: Annotated[Session, Depends(get_db)],
) -> list[TokenResponse]:
    """List the Owner's tokens (metadata only). Owner session only."""
    return [_token_response(t) for t in auth_service.list_api_tokens(db, principal.user.id)]


@router.delete("/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_token(
    token_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_owner_session)],
    _csrf: Annotated[Principal, Depends(require_csrf_token)],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    """Revoke a token. Owner session + CSRF only."""
    _ = principal
    if not auth_service.revoke_api_token(db, token_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="token_not_found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
