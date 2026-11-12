"""Alembic programmatic entry points used by the CLI and tests."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config

from license_service.config import normalize_database_url

ROOT = Path(__file__).resolve().parent.parent


def alembic_config(database_url: str | None = None) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    if database_url:
        # ConfigParser interprets raw percent signs.
        escaped = normalize_database_url(database_url).replace("%", "%%")
        config.set_main_option("sqlalchemy.url", escaped)
    return config


def upgrade_database(database_url: str, revision: str = "head") -> None:
    command.upgrade(alembic_config(database_url), revision)


def downgrade_database(database_url: str, revision: str = "base") -> None:
    command.downgrade(alembic_config(database_url), revision)


def current_revision(database_url: str) -> str | None:
    from sqlalchemy import create_engine, text

    engine = create_engine(normalize_database_url(database_url))
    try:
        with engine.connect() as connection:
            row = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).first()
            return None if row is None else str(row[0])
    finally:
        engine.dispose()


__all__ = [
    "alembic_config",
    "current_revision",
    "downgrade_database",
    "upgrade_database",
]
