"""Round-trip checks for the installation first-owner setup migration.

``b4e8c2f6a1d3`` adds one-time setup codes and the singleton installation
administrator. It must upgrade and downgrade cleanly on SQLite and, when
``ONEONE_TEST_POSTGRES_URL`` is set, on PostgreSQL.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from app.core.config import get_settings

BACKEND_ROOT = Path(__file__).resolve().parent.parent
PRE_SETUP_REVISION = "f6c3a9d2e4b7"
SETUP_TABLES = {"installation_setup_codes", "installation_administrator"}
SETUP_COLUMNS = {
    "installation_setup_codes": {
        "id",
        "user_id",
        "code_hash",
        "expires_at",
        "consumed_at",
        "created_at",
    },
    "installation_administrator": {
        "id",
        "user_id",
        "setup_code_id",
        "claimed_at",
        "created_at",
        "updated_at",
    },
}


def _config() -> Config:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_ROOT / "migrations"))
    return config


def _table_names(url: str) -> set[str]:
    engine = create_engine(url)
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def _columns(url: str, table: str) -> set[str]:
    engine = create_engine(url)
    try:
        if table not in set(inspect(engine).get_table_names()):
            return set()
        return {column["name"] for column in inspect(engine).get_columns(table)}
    finally:
        engine.dispose()


def _exercise(monkeypatch, url: str) -> None:
    monkeypatch.setenv("ONEONE_DATABASE_URL", url)
    monkeypatch.setenv("ONEONE_AUTO_CREATE_TABLES", "false")
    get_settings.cache_clear()
    try:
        config = _config()
        command.upgrade(config, "head")
        assert SETUP_TABLES <= _table_names(url)
        for table, columns in SETUP_COLUMNS.items():
            assert columns <= _columns(url, table), f"{table} is missing setup columns"

        command.downgrade(config, PRE_SETUP_REVISION)
        assert not (SETUP_TABLES & _table_names(url))

        command.upgrade(config, "head")
        assert SETUP_TABLES <= _table_names(url)
        for table, columns in SETUP_COLUMNS.items():
            assert columns <= _columns(url, table)
    finally:
        get_settings.cache_clear()


def test_sqlite_installation_setup_migration_upgrade_downgrade_upgrade(
    tmp_path, monkeypatch
):
    url = f"sqlite:///{(tmp_path / 'installation-setup.db').as_posix()}"
    _exercise(monkeypatch, url)


@pytest.mark.skipif(
    not os.environ.get("ONEONE_TEST_POSTGRES_URL"),
    reason="set ONEONE_TEST_POSTGRES_URL to run PostgreSQL migration checks",
)
def test_postgres_installation_setup_migration_upgrade_downgrade_upgrade(monkeypatch):
    _exercise(monkeypatch, os.environ["ONEONE_TEST_POSTGRES_URL"])
