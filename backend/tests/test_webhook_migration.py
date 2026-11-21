"""Round-trip checks for the durable webhook delivery migration.

``f6c3a9d2e4b7`` adds the persisted delivery queue and its attempt history. It
must upgrade and downgrade cleanly on SQLite and, when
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
PRE_WEBHOOK_REVISION = "a3d9f1c2b4e6"
WEBHOOK_TABLES = {
    "webhook_delivery_jobs",
    "webhook_delivery_attempts",
}
COMPOSITE_INDEXES = {
    "webhook_delivery_jobs": {"ix_webhook_delivery_jobs_status_available"},
    "webhook_delivery_attempts": {"ix_webhook_delivery_attempts_job_status"},
}
UNIQUE_CONSTRAINTS = {
    "webhook_delivery_jobs": {"uq_webhook_delivery_jobs_event_endpoint"},
    "webhook_delivery_attempts": {"uq_webhook_delivery_attempts_job_number"},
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


def _unique_constraint_names(url: str, table: str) -> set[str]:
    engine = create_engine(url)
    try:
        if table not in set(inspect(engine).get_table_names()):
            return set()
        return {
            constraint["name"] for constraint in inspect(engine).get_unique_constraints(table)
        }
    finally:
        engine.dispose()


def _exercise(monkeypatch, url: str) -> None:
    monkeypatch.setenv("ONEONE_DATABASE_URL", url)
    monkeypatch.setenv("ONEONE_AUTO_CREATE_TABLES", "false")
    get_settings.cache_clear()
    try:
        config = _config()
        command.upgrade(config, "head")
        assert WEBHOOK_TABLES <= _table_names(url)
        assert {"event_id", "endpoint_id", "payload", "body_created_at"} <= _columns(
            url, "webhook_delivery_jobs"
        )
        for table, indexes in COMPOSITE_INDEXES.items():
            assert indexes <= _index_names(url, table), f"{table} missing indexes"
        for table, constraints in UNIQUE_CONSTRAINTS.items():
            assert constraints <= _unique_constraint_names(url, table), (
                f"{table} missing unique constraints"
            )

        command.downgrade(config, PRE_WEBHOOK_REVISION)
        assert not (WEBHOOK_TABLES & _table_names(url))

        command.upgrade(config, "head")
        assert WEBHOOK_TABLES <= _table_names(url)
    finally:
        get_settings.cache_clear()


def test_sqlite_webhook_migration_upgrade_downgrade_upgrade(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'durable-webhooks.db').as_posix()}"
    _exercise(monkeypatch, url)


@pytest.mark.skipif(
    not os.environ.get("ONEONE_TEST_POSTGRES_URL"),
    reason="set ONEONE_TEST_POSTGRES_URL to run PostgreSQL migration checks",
)
def test_postgres_webhook_migration_upgrade_downgrade_upgrade(monkeypatch):
    _exercise(monkeypatch, os.environ["ONEONE_TEST_POSTGRES_URL"])
