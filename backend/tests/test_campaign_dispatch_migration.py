"""Round-trip checks for the durable campaign dispatch migration.

``c9a7e3f1b2d4`` adds dispatch/attempt tables, consent evidence columns and call
links. It must upgrade and downgrade cleanly on SQLite and, when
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
PRE_DISPATCH_REVISION = "f3c5d7e9a1b2"
DISPATCH_TABLES = {
    "campaign_dispatch_runs",
    "campaign_dispatch_jobs",
    "campaign_attempts",
}
DISPATCH_COLUMNS = {
    "outbound_campaigns": {
        "consent_source",
        "consent_confirmed_at",
        "consent_confirmed_by",
        "consent_withdrawn_at",
    },
    "campaign_contacts": {
        "last_outcome",
        "next_attempt_at",
        "consent_confirmed",
        "consent_source",
        "consent_confirmed_at",
        "consent_confirmed_by",
        "consent_note",
        "consent_withdrawn_at",
    },
    "calls": {"campaign_id", "campaign_attempt_id", "voice_reservation_id"},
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
        assert DISPATCH_TABLES <= _table_names(url)
        for table, columns in DISPATCH_COLUMNS.items():
            assert columns <= _columns(url, table), f"{table} is missing dispatch columns"

        command.downgrade(config, PRE_DISPATCH_REVISION)
        assert not (DISPATCH_TABLES & _table_names(url))
        for table, columns in DISPATCH_COLUMNS.items():
            assert not (columns & _columns(url, table)), (
                f"{table} retained dispatch columns after downgrade"
            )

        command.upgrade(config, "head")
        assert DISPATCH_TABLES <= _table_names(url)
        for table, columns in DISPATCH_COLUMNS.items():
            assert columns <= _columns(url, table)
    finally:
        get_settings.cache_clear()


def test_sqlite_campaign_dispatch_migration_upgrade_downgrade_upgrade(
    tmp_path, monkeypatch
):
    url = f"sqlite:///{(tmp_path / 'campaign-dispatch.db').as_posix()}"
    _exercise(monkeypatch, url)


@pytest.mark.skipif(
    not os.environ.get("ONEONE_TEST_POSTGRES_URL"),
    reason="set ONEONE_TEST_POSTGRES_URL to run PostgreSQL migration checks",
)
def test_postgres_campaign_dispatch_migration_upgrade_downgrade_upgrade(monkeypatch):
    _exercise(monkeypatch, os.environ["ONEONE_TEST_POSTGRES_URL"])
