"""Alembic env: URL from nagame Settings; no ORM models yet (target_metadata None)."""

import os
from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool

from alembic import context
from nagame.config import Settings
from nagame.models import Base

config = context.config

if config.config_file_name is not None:
    # disable_existing_loggers=False: fileConfig defaults to disabling every
    # pre-existing logger (e.g. nagame.access/worker imported by tests),
    # which silently drops app logs in full-suite runs.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# Environment wins so tests can point Alembic at a scratch DB. The fallback
# URL mirrors config.py's no-DB default; Compose is the guarded boundary.
settings = Settings(
    database_url=os.environ.get(
        "DATABASE_URL", "postgresql+psycopg://nagame:change-me@db:5432/nagame"
    )
)
config.set_main_option("sqlalchemy.url", settings.database_url)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    context.configure(
        url=settings.database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
