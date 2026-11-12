"""Migration upgrade/downgrade/upgrade checks for the licensing service."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
TABLES = {
    "licensing_passes",
    "licensing_entitlements",
    "licensing_installations",
    "licensing_idempotency",
}


def _alembic_config(url: str) -> Config:
    config = Config(str(PACKAGE_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PACKAGE_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    return config


def _table_names(url: str) -> set[str]:
    engine = create_engine(url)
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def _exercise(url: str) -> None:
    config = _alembic_config(url)
    command.upgrade(config, "head")
    assert TABLES <= _table_names(url)
    command.downgrade(config, "base")
    assert not (TABLES & _table_names(url))
    command.upgrade(config, "head")
    assert TABLES <= _table_names(url)


def test_sqlite_migration_upgrade_downgrade_upgrade(tmp_path):
    url = f"sqlite:///{(tmp_path / 'migrate.db').as_posix()}"
    _exercise(url)


@pytest.mark.skipif(
    not os.environ.get("ONEONE_TEST_POSTGRES_URL"),
    reason="set ONEONE_TEST_POSTGRES_URL to run PostgreSQL migration checks",
)
def test_postgres_migration_upgrade_downgrade_upgrade():
    url = os.environ["ONEONE_TEST_POSTGRES_URL"]
    _exercise(url)
