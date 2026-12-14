"""Auth HTTP seam: login/logout/me, CSRF (Kist rule), token CRUD, no setup route."""

from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from nagame import auth_service
from nagame.auth_api import Principal, require_csrf_token, require_token_scope
from nagame.config import Settings
from nagame.main import create_app

PASSWORD = "correct horse battery staple"


@pytest.fixture()
def factory(clean_auth_db: sessionmaker[Session]) -> sessionmaker[Session]:
    """Session factory over a cleaned auth schema."""
    return clean_auth_db


def make_owner(factory: sessionmaker[Session]) -> None:
    """Seed the single Owner through the service seam."""
    with factory() as db:
        auth_service.create_owner(db, "alice", PASSWORD)


@pytest.fixture()
def make_client(
    factory: sessionmaker[Session], database_url: str, tmp_path: Path
) -> Callable[..., TestClient]:
    """Build a TestClient (https so Secure cookies flow) against the test DB."""

    def _make(**overrides: object) -> TestClient:
        settings = Settings(
            database_url=database_url,
            library_path=str(tmp_path),
            **overrides,  # type: ignore[arg-type]
        )
        return TestClient(create_app(settings), base_url="https://testserver")

    return _make


def login(client: TestClient, password: str = PASSWORD) -> Any:
    """Log alice in via HTTP."""
    return client.post("/auth/login", json={"username": "alice", "password": password})


def make_token(client: TestClient, scope: str = "read", name: str = "script") -> dict[str, Any]:
    """Create a token through the session+CSRF HTTP path; return its JSON."""
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    response = client.post(
        "/auth/tokens",
        json={"name": name, "scope": scope},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_no_setup_or_registration_route_in_any_state(
    make_client: Callable[..., TestClient], factory: sessionmaker[Session]
) -> None:
    """No unauthenticated setup endpoint exists pre- or post-Owner."""
    client = make_client()
    for path in ("/auth/register", "/auth/setup", "/setup", "/register"):
        assert client.post(path, json={"username": "a", "password": PASSWORD}).status_code == 404
        assert client.get(path).status_code == 404
    make_owner(factory)
    assert login(client).status_code == 200
    for path in ("/auth/register", "/auth/setup", "/setup", "/register"):
        assert client.post(path, json={"username": "a", "password": PASSWORD}).status_code == 404


def test_setup_status_is_read_only_owner_probe(
    make_client: Callable[..., TestClient], factory: sessionmaker[Session]
) -> None:
    """First-run probe (#15): boolean only, no credentials, no creation path."""
    client = make_client()
    response = client.get("/auth/setup-status")
    assert response.status_code == 200
    assert response.json() == {"owner_exists": False}
    # No setup/creation verb exists on the probe either.
    assert client.post("/auth/setup-status", json={"owner_exists": True}).status_code == 405
    make_owner(factory)
    assert client.get("/auth/setup-status").json() == {"owner_exists": True}
    assert login(client).status_code == 200
    assert client.get("/auth/setup-status").json() == {"owner_exists": True}


def test_login_me_happy_path(
    make_client: Callable[..., TestClient], factory: sessionmaker[Session]
) -> None:
    make_owner(factory)
    client = make_client()
    assert client.get("/auth/me").status_code == 401
    assert login(client, "wrong password here").status_code == 401
    response = login(client)
    assert response.status_code == 200
    assert response.json()["username"] == "alice"
    me = client.get("/auth/me")
    assert me.status_code == 200
    assert me.json()["auth_kind"] == "session"


def test_session_cookie_flags_and_host_locked_prefix(
    make_client: Callable[..., TestClient], factory: sessionmaker[Session]
) -> None:
    make_owner(factory)
    client = make_client()
    set_cookie = login(client).headers.get_list("set-cookie")
    joined = "\n".join(set_cookie)
    assert "nagame_session=" in joined
    assert "HttpOnly" in joined
    assert "Secure" in joined
    assert "SameSite=lax" in joined

    locked = make_client(cookie_host_locked=True)
    locked_cookie = "\n".join(login(locked).headers.get_list("set-cookie"))
    assert "__Host-nagame_session=" in locked_cookie
    assert locked.get("/auth/me").status_code == 200


def test_login_rotates_session(
    make_client: Callable[..., TestClient], factory: sessionmaker[Session]
) -> None:
    make_owner(factory)
    client = make_client()
    assert login(client).status_code == 200
    first = client.cookies.get("nagame_session")
    assert first
    assert login(client).status_code == 200
    second = client.cookies.get("nagame_session")
    assert second and second != first
    stale = make_client()
    stale.cookies.set("nagame_session", first, domain="testserver")
    assert stale.get("/auth/me").status_code == 401
    assert client.get("/auth/me").status_code == 200


def test_expired_session_rejected(
    make_client: Callable[..., TestClient], factory: sessionmaker[Session]
) -> None:
    make_owner(factory)
    client = make_client()
    assert login(client).status_code == 200
    with factory() as db:
        db.execute(text("UPDATE sessions SET expires_at = now() - interval '1 day'"))
        db.commit()
    assert client.get("/auth/me").status_code == 401


def test_csrf_rejects_cookie_only_mutation(
    make_client: Callable[..., TestClient], factory: sessionmaker[Session]
) -> None:
    """Kist rule: valid session cookie + mutation without X-CSRF-Token/Bearer = 403."""
    make_owner(factory)
    client = make_client()
    assert login(client).status_code == 200
    denied = client.post("/auth/tokens", json={"name": "x", "scope": "read"})
    assert denied.status_code == 403
    wrong = client.post(
        "/auth/tokens",
        json={"name": "x", "scope": "read"},
        headers={"X-CSRF-Token": "bogus"},
    )
    assert wrong.status_code == 403
    # GET needs no CSRF header under cookie auth.
    assert client.get("/auth/me").status_code == 200
    assert client.get("/auth/tokens").status_code == 200
    with factory() as db:
        assert db.execute(text("SELECT count(*) FROM api_tokens")).scalar() == 0


def test_no_get_mutations(
    make_client: Callable[..., TestClient], factory: sessionmaker[Session]
) -> None:
    make_owner(factory)
    client = make_client()
    assert login(client).status_code == 200
    assert client.get("/auth/logout").status_code in (404, 405)
    assert client.get("/auth/me").status_code == 200  # still logged in


def test_logout_requires_csrf_and_kills_session(
    make_client: Callable[..., TestClient], factory: sessionmaker[Session]
) -> None:
    make_owner(factory)
    client = make_client()
    assert login(client).status_code == 200
    assert client.post("/auth/logout").status_code == 403
    assert client.get("/auth/me").status_code == 200
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    assert client.post("/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 204
    assert client.get("/auth/me").status_code == 401


def test_token_crud_show_once(
    make_client: Callable[..., TestClient], factory: sessionmaker[Session]
) -> None:
    make_owner(factory)
    client = make_client()
    assert login(client).status_code == 200
    created = make_token(client, scope="write")
    assert created["token"].startswith("naga_write_")
    listed = client.get("/auth/tokens")
    assert listed.status_code == 200
    body = listed.json()
    assert len(body) == 1
    assert "token" not in body[0]
    assert created["token"] not in listed.text
    raw = created["token"]
    # Bearer read path works for me.
    bearer = make_client()
    me = bearer.get("/auth/me", headers={"Authorization": f"Bearer {raw}"})
    assert me.status_code == 200
    assert me.json()["scope"] == "write"
    # Revoke, then the token is dead.
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    assert (
        client.request(
            "DELETE", f"/auth/tokens/{created['id']}", headers={"X-CSRF-Token": csrf}
        ).status_code
        == 204
    )
    assert bearer.get("/auth/me", headers={"Authorization": f"Bearer {raw}"}).status_code == 401


def test_tokens_manageable_by_owner_session_only(
    make_client: Callable[..., TestClient], factory: sessionmaker[Session]
) -> None:
    """Even a write token can never manage tokens (no user/token management)."""
    make_owner(factory)
    client = make_client()
    assert login(client).status_code == 200
    created = make_token(client, scope="write")
    raw = created["token"]
    bearer = make_client()
    assert bearer.get("/auth/tokens", headers={"Authorization": f"Bearer {raw}"}).status_code == 403
    assert (
        bearer.post(
            "/auth/tokens",
            json={"name": "y", "scope": "read"},
            headers={"Authorization": f"Bearer {raw}"},
        ).status_code
        == 403
    )
    assert (
        bearer.request(
            "DELETE", f"/auth/tokens/{created['id']}", headers={"Authorization": f"Bearer {raw}"}
        ).status_code
        == 403
    )
    assert (
        bearer.post("/auth/logout", headers={"Authorization": f"Bearer {raw}"}).status_code == 403
    )


def test_bearer_exempt_from_csrf_but_scope_enforced_on_mutation(
    make_client: Callable[..., TestClient],
    factory: sessionmaker[Session],
    tmp_path: Path,
    database_url: str,
) -> None:
    """Reusable deps: Bearer mutations skip CSRF; read token denied on `add` mutation."""
    make_owner(factory)
    settings = Settings(database_url=database_url, library_path=str(tmp_path))
    app: FastAPI = create_app(settings)

    @app.post("/_test/mutation")
    def _mutation(
        principal: Annotated[Principal, Depends(require_token_scope("add"))],
        _csrf: Annotated[Principal, Depends(require_csrf_token)],
    ) -> dict[str, str]:
        return {"auth_kind": principal.kind}

    client = TestClient(app, base_url="https://testserver")
    assert login(client).status_code == 200
    read_raw = make_token(client, scope="read")["token"]
    add_raw = make_token(client, scope="add")["token"]
    bearer = TestClient(app, base_url="https://testserver")
    # Read token: scope denial, CSRF irrelevant.
    assert (
        bearer.post("/_test/mutation", headers={"Authorization": f"Bearer {read_raw}"}).status_code
        == 403
    )
    # Add token with Bearer and no CSRF header: allowed.
    ok = bearer.post("/_test/mutation", headers={"Authorization": f"Bearer {add_raw}"})
    assert ok.status_code == 200
    # Session cookie still needs CSRF on the same mutation.
    assert client.post("/_test/mutation").status_code == 403
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    assert client.post("/_test/mutation", headers={"X-CSRF-Token": csrf}).status_code == 200


def test_token_create_validation(
    make_client: Callable[..., TestClient], factory: sessionmaker[Session]
) -> None:
    make_owner(factory)
    client = make_client()
    assert login(client).status_code == 200
    csrf = client.cookies.get("nagame_csrf")
    assert csrf
    bad = client.post(
        "/auth/tokens", json={"name": "x", "scope": "owner"}, headers={"X-CSRF-Token": csrf}
    )
    assert bad.status_code == 422
