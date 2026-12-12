"""Service-layer test harness: real Postgres + temporary library filesystem.

DB fixtures use a real pgvector Postgres (never sqlite: `vector` types and
CREATE EXTENSION do not exist there). They skip when TEST_DATABASE_URL /
DATABASE_URL is unset, so health stubs pass pre-DB.
"""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from alembic import command


@pytest.fixture()
def library_path(tmp_path: Path) -> Path:
    """Temporary library root with the items/ shard directory."""
    library = tmp_path / "library"
    (library / "items").mkdir(parents=True)
    return library


@pytest.fixture(scope="session")
def database_url() -> str:
    """Real Postgres URL from the environment; skip when unavailable."""
    url = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL/DATABASE_URL unset: no real Postgres for DB fixtures")
    return url


@pytest.fixture(scope="session")
def migrated_engine(database_url: str) -> Iterator[Engine]:
    """Engine migrated to head (initial migration creates the vector extension)."""
    api_dir = Path(__file__).resolve().parents[1]
    config = Config(str(api_dir / "alembic.ini"))
    config.set_main_option("script_location", str(api_dir / "alembic"))
    os.environ["DATABASE_URL"] = database_url
    command.upgrade(config, "head")
    engine = create_engine(database_url)
    yield engine
    engine.dispose()


@pytest.fixture()
def db_session_factory(migrated_engine: Engine) -> sessionmaker[Session]:
    """Bound sessionmaker for the migrated test database."""
    return sessionmaker(bind=migrated_engine, expire_on_commit=False)


@pytest.fixture()
def clean_auth_db(db_session_factory: sessionmaker[Session]) -> sessionmaker[Session]:
    """Empty users/sessions/api_tokens for one auth test."""
    with db_session_factory() as session:
        session.execute(text("TRUNCATE users, sessions, api_tokens CASCADE"))
        session.commit()
    return db_session_factory
