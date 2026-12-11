"""Alembic environment for the separate licensing service database."""

from logging.config import fileConfig

from sqlalchemy import create_engine, pool

from alembic import context
from license_service.config import get_settings, normalize_database_url
from license_service.models import metadata

config = context.config

if config.config_file_name is not None:
    # ``disable_existing_loggers=False`` keeps Alembic from disabling the
    # service's already-created loggers, which would otherwise silently drop
    # every structured log event for the rest of the process.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

_configured_url = config.get_main_option("sqlalchemy.url")
config.set_main_option(
    "sqlalchemy.url",
    normalize_database_url(_configured_url or get_settings().database_url),
)
target_metadata = metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(
        config.get_main_option("sqlalchemy.url"),
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
