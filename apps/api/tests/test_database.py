"""Real-Postgres harness smoke: migrated DB has pgvector. Skips without a DB URL."""

from sqlalchemy import Engine, text


def test_vector_extension_present(migrated_engine: Engine) -> None:
    with migrated_engine.connect() as conn:
        result = conn.execute(text("SELECT extname FROM pg_extension WHERE extname = 'vector'"))
        assert result.scalar() == "vector"
