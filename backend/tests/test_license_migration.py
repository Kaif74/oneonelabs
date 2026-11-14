"""Customer database migration checks for the licensing tables.

The licensing migration must upgrade and downgrade cleanly on SQLite and, when
``ONEONE_TEST_POSTGRES_URL`` is set, on PostgreSQL. ``d2f8b0c4e6a3`` is the
verified pre-licensing head.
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
PRE_LICENSE_REVISION = "d2f8b0c4e6a3"
LICENSE_TABLES = {"app_license_identity", "app_license_entitlements"}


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


ADMISSION_COLUMNS = {
    "runtime_sessions": {
        "admission_entitlement_id",
        "admission_expires_at",
        "admission_checked_at",
        "session_deadline_at",
    },
    "calls": {
        "admission_entitlement_id",
        "admission_expires_at",
        "admission_checked_at",
    },
    "outbound_campaigns": {"pause_reason", "paused_at"},
}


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
        assert not (LICENSE_TABLES & _table_names(url)), (
            "fresh database unexpectedly already has licensing tables"
        )
        command.upgrade(config, "head")
        assert LICENSE_TABLES <= _table_names(url)
        for table, columns in ADMISSION_COLUMNS.items():
            assert columns <= _columns(url, table), f"{table} is missing admission columns"
        command.downgrade(config, PRE_LICENSE_REVISION)
        assert not (LICENSE_TABLES & _table_names(url))
        for table, columns in ADMISSION_COLUMNS.items():
            assert not (columns & _columns(url, table)), (
                f"{table} retained admission columns after downgrade"
            )
        command.upgrade(config, "head")
        assert LICENSE_TABLES <= _table_names(url)
        for table, columns in ADMISSION_COLUMNS.items():
            assert columns <= _columns(url, table)
    finally:
        get_settings.cache_clear()


def test_sqlite_license_migration_upgrade_downgrade_upgrade(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'customer.db').as_posix()}"
    _exercise(monkeypatch, url)


@pytest.mark.skipif(
    not os.environ.get("ONEONE_TEST_POSTGRES_URL"),
    reason="set ONEONE_TEST_POSTGRES_URL to run PostgreSQL migration checks",
)
def test_postgres_license_migration_upgrade_downgrade_upgrade(monkeypatch):
    _exercise(monkeypatch, os.environ["ONEONE_TEST_POSTGRES_URL"])
