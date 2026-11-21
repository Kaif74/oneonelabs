"""Round-trip checks for the scoped developer API key migration.

``a3d9f1c2b4e6`` adds key type, scopes, and expiry to ``api_keys`` and creates the
``automation_events`` audit table. It must upgrade and downgrade cleanly on SQLite
and, when ``ONEONE_TEST_POSTGRES_URL`` is set, on PostgreSQL.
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
PRE_DEVELOPER_REVISION = "d4a8c2e6f1b9"
DEVELOPER_TABLES = {"automation_events"}
DEVELOPER_COLUMNS = {
    "api_keys": {"key_type", "scopes", "expires_at"},
    "automation_events": {"api_key_id", "action", "target", "detail"},
}
DEVELOPER_INDEXES = {
    "api_keys": {"ix_api_keys_key_type", "ix_api_keys_expires_at"},
    "automation_events": {
        "ix_automation_events_workspace_id",
        "ix_automation_events_api_key_id",
        "ix_automation_events_action",
        "ix_automation_events_created_at",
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


def _index_names(url: str, table: str) -> set[str]:
    engine = create_engine(url)
    try:
        if table not in set(inspect(engine).get_table_names()):
            return set()
        return {index["name"] for index in inspect(engine).get_indexes(table)}
    finally:
        engine.dispose()


def _exercise(monkeypatch, url: str) -> None:
    monkeypatch.setenv("ONEONE_DATABASE_URL", url)
    monkeypatch.setenv("ONEONE_AUTO_CREATE_TABLES", "false")
    get_settings.cache_clear()
    try:
        config = _config()
        command.upgrade(config, "head")
        assert DEVELOPER_TABLES <= _table_names(url)
        for table, columns in DEVELOPER_COLUMNS.items():
            assert columns <= _columns(url, table), f"{table} is missing developer columns"
        for table, indexes in DEVELOPER_INDEXES.items():
            assert indexes <= _index_names(url, table), f"{table} is missing indexes"

        command.downgrade(config, PRE_DEVELOPER_REVISION)
        assert not (DEVELOPER_TABLES & _table_names(url))
        for table, columns in DEVELOPER_COLUMNS.items():
            assert not (columns & _columns(url, table)), (
                f"{table} retained developer columns after downgrade"
            )

        command.upgrade(config, "head")
        assert DEVELOPER_TABLES <= _table_names(url)
        for table, columns in DEVELOPER_COLUMNS.items():
            assert columns <= _columns(url, table)
    finally:
        get_settings.cache_clear()


def test_sqlite_developer_api_migration_upgrade_downgrade_upgrade(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'developer-api.db').as_posix()}"
    _exercise(monkeypatch, url)


@pytest.mark.skipif(
    not os.environ.get("ONEONE_TEST_POSTGRES_URL"),
    reason="set ONEONE_TEST_POSTGRES_URL to run PostgreSQL migration checks",
)
def test_postgres_developer_api_migration_upgrade_downgrade_upgrade(monkeypatch):
    _exercise(monkeypatch, os.environ["ONEONE_TEST_POSTGRES_URL"])
