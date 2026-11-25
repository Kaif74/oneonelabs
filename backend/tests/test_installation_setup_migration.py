"""Round-trip checks for installation setup and its pending code constraint."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import make_url
from sqlmodel import Session, select

from app.core.config import get_settings
from app.models import InstallationSetupCode, User

BACKEND_ROOT = Path(__file__).resolve().parent.parent
PRE_SETUP_REVISION = "f6c3a9d2e4b7"
INITIAL_SETUP_REVISION = "b4e8c2f6a1d3"
SETUP_TABLES = {"installation_setup_codes", "installation_administrator"}
PENDING_CODE_INDEX = "uq_installation_setup_codes_pending_user"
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


def _assert_unique_pending_code_index(url: str) -> None:
    engine = create_engine(url)
    try:
        indexes = inspect(engine).get_indexes("installation_setup_codes")
        index = next(index for index in indexes if index["name"] == PENDING_CODE_INDEX)
        assert index["unique"]
        assert index["column_names"] == ["user_id"]
        assert any(
            "consumed_at IS NULL" in str(value)
            for value in index["dialect_options"].values()
        )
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
        _assert_unique_pending_code_index(url)
        for table, columns in SETUP_COLUMNS.items():
            assert columns <= _columns(url, table), f"{table} is missing setup columns"

        command.downgrade(config, PRE_SETUP_REVISION)
        assert not (SETUP_TABLES & _table_names(url))

        command.upgrade(config, "head")
        assert SETUP_TABLES <= _table_names(url)
        _assert_unique_pending_code_index(url)
        for table, columns in SETUP_COLUMNS.items():
            assert columns <= _columns(url, table)
    finally:
        get_settings.cache_clear()


def test_sqlite_installation_setup_migration_upgrade_downgrade_upgrade(
    tmp_path, monkeypatch
):
    url = f"sqlite:///{(tmp_path / 'installation-setup.db').as_posix()}"
    _exercise(monkeypatch, url)


def test_pending_code_migration_keeps_newest_and_preserves_consumed(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'legacy-setup.db').as_posix()}"
    monkeypatch.setenv("ONEONE_DATABASE_URL", url)
    get_settings.cache_clear()
    config = _config()
    engine = create_engine(url)
    try:
        command.upgrade(config, INITIAL_SETUP_REVISION)
        now = datetime.now(UTC)
        user_id = "usr_setup_migration"
        with Session(engine) as session:
            session.add(
                User(
                    id=user_id,
                    email="migration@example.test",
                    name="Setup test",
                    password_hash="",
                )
            )
            session.flush()
            for index, key in enumerate(("used", "old", "current")):
                session.add(
                    InstallationSetupCode(
                        id=key,
                        user_id=user_id,
                        code_hash=str(index) * 64,
                        expires_at=now + timedelta(hours=1),
                        created_at=now + timedelta(seconds=index),
                        consumed_at=now if key == "used" else None,
                    )
                )
            session.commit()
        command.upgrade(config, "head")
        with Session(engine) as session:
            rows = session.exec(select(InstallationSetupCode)).all()
            assert {row.id for row in rows} == {"current", "used"}
        _assert_unique_pending_code_index(url)
    finally:
        engine.dispose()
        get_settings.cache_clear()


@pytest.mark.skipif(
    not os.environ.get("ONEONE_TEST_INSTALLATION_MIGRATION_URL"),
    reason="requires a migration account for the dedicated oneone_setup_test PostgreSQL database",
)
def test_postgres_installation_setup_migration_upgrade_downgrade_upgrade(monkeypatch):
    url = os.environ["ONEONE_TEST_INSTALLATION_MIGRATION_URL"]
    database = make_url(url)
    assert database.get_backend_name() == "postgresql"
    assert database.database == "oneone_setup_test"
    assert not _table_names(url), "The dedicated setup migration database must be empty"
    _exercise(monkeypatch, url)
