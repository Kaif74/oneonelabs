"""Round-trip checks for the private call recording migration.

``d4a8c2e6f1b9`` adds workspace recording configuration, per-call policy
snapshots, append-only consent evidence, captured media metadata, and durable
retrieval/deletion jobs. It must upgrade and downgrade cleanly on SQLite and,
when ``ONEONE_TEST_POSTGRES_URL`` is set, on PostgreSQL.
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
PRE_RECORDING_REVISION = "c9a7e3f1b2d4"
RECORDING_TABLES = {
    "call_recording_policies",
    "recording_consent_events",
    "call_recordings",
    "recording_jobs",
}
RECORDING_COLUMNS = {
    "workspaces": {
        "recording_enabled",
        "recording_consent_mode",
        "recording_retention_days",
        "recording_disclosure_text",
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
        assert RECORDING_TABLES <= _table_names(url)
        for table, columns in RECORDING_COLUMNS.items():
            assert columns <= _columns(url, table), f"{table} is missing recording columns"
        assert "uq_recording_jobs_active_recording_kind" in _index_names(
            url, "recording_jobs"
        )

        command.downgrade(config, PRE_RECORDING_REVISION)
        assert not (RECORDING_TABLES & _table_names(url))
        for table, columns in RECORDING_COLUMNS.items():
            assert not (columns & _columns(url, table)), (
                f"{table} retained recording columns after downgrade"
            )

        command.upgrade(config, "head")
        assert RECORDING_TABLES <= _table_names(url)
        for table, columns in RECORDING_COLUMNS.items():
            assert columns <= _columns(url, table)
    finally:
        get_settings.cache_clear()


def test_sqlite_recording_migration_upgrade_downgrade_upgrade(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'private-recordings.db').as_posix()}"
    _exercise(monkeypatch, url)


@pytest.mark.skipif(
    not os.environ.get("ONEONE_TEST_POSTGRES_URL"),
    reason="set ONEONE_TEST_POSTGRES_URL to run PostgreSQL migration checks",
)
def test_postgres_recording_migration_upgrade_downgrade_upgrade(monkeypatch):
    _exercise(monkeypatch, os.environ["ONEONE_TEST_POSTGRES_URL"])
