"""Make an explicitly requested upgraded copy of a source-dev SQLite database."""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import URL, Connection, Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.schema import Column, CreateColumn, Table, UniqueConstraint

from app.models import AgentWorkflow

# An explicit allowlist, not schema synchronization. A new entry needs review
# against the current ORM and its separately tracked Alembic migration.
_ADDITIONS = (AgentWorkflow.__table__.c.revision,)


class LocalSQLiteUpgradeError(RuntimeError):
    pass


def _has_history(connection: Connection, tables: set[str]) -> bool:
    return (
        "alembic_version" in tables
        and connection.exec_driver_sql("SELECT 1 FROM alembic_version LIMIT 1").first() is not None
    )


def check_source_sqlite_startup(engine: Engine) -> None:
    """Give old source-dev installs instructions without modifying their files."""
    if engine.dialect.name != "sqlite":
        return
    with engine.connect() as connection:
        schema = inspect(connection)
        tables = set(schema.get_table_names())
        if _has_history(connection, tables):
            return
        for addition in _ADDITIONS:
            table = addition.table.name
            if table in tables and addition.name not in {
                column["name"] for column in schema.get_columns(table)
            }:
                raise LocalSQLiteUpgradeError(
                    "This source-dev SQLite database needs a copy upgrade. Stop the backend and "
                    "run uv run python -m app.sqlite_local_upgrade --source PATH --preview, then "
                    "repeat with --output NEW_PATH. See the source setup section of the README."
                )


def _plan(connection: Connection) -> list[Column]:
    schema = inspect(connection)
    tables = set(schema.get_table_names())
    if _has_history(connection, tables):
        raise LocalSQLiteUpgradeError("This database has Alembic history; use normal migrations.")
    additions: dict[Table, list[Column]] = defaultdict(list)
    for column in _ADDITIONS:
        additions[column.table].append(column)

    planned = []
    for table, allowed in additions.items():
        if table.name not in tables:
            raise LocalSQLiteUpgradeError(
                f"Not a recognized source-dev database: missing {table.name}."
            )
        actual = {column["name"]: column for column in schema.get_columns(table.name)}
        expected = {column.name: column for column in table.columns}
        optional = {column.name for column in allowed}
        primary_key = schema.get_pk_constraint(table.name)["constrained_columns"]
        foreign_keys = {
            (
                tuple(key["constrained_columns"]),
                key["referred_table"],
                tuple(key["referred_columns"]),
            )
            for key in schema.get_foreign_keys(table.name)
        }
        expected_foreign_keys = {
            (
                tuple(element.parent.name for element in key.elements),
                key.elements[0].column.table.name,
                tuple(element.column.name for element in key.elements),
            )
            for key in table.foreign_key_constraints
        }
        unique = {
            tuple(key["column_names"]) for key in schema.get_unique_constraints(table.name)
        }
        expected_unique = {
            tuple(column.name for column in key.columns)
            for key in table.constraints if isinstance(key, UniqueConstraint)
        }
        if (
            set(actual) - set(expected)
            or set(expected) - set(actual) - optional
            or primary_key != [column.name for column in table.primary_key.columns]
            or foreign_keys != expected_foreign_keys
            or unique != expected_unique
        ):
            raise LocalSQLiteUpgradeError(f"Unrecognized {table.name} shape; no upgrade performed.")
        for name, reflected in actual.items():
            model = expected[name]
            if (
                reflected["type"].compile(dialect=connection.dialect)
                != model.type.compile(dialect=connection.dialect)
                or reflected["nullable"] != model.nullable
            ):
                raise LocalSQLiteUpgradeError(
                    f"Unrecognized {table.name} column type or nullability; no upgrade performed."
                )
        for column in allowed:
            default = column.server_default
            if column.name in actual:
                expected_default = str(default.arg) if default is not None else ""
                existing_default = str(actual[column.name]["default"] or "").strip("()'\" ")
                if existing_default != expected_default:
                    raise LocalSQLiteUpgradeError(
                        f"Unrecognized {table.name} column default; no upgrade performed."
                    )
                continue
            if (
                column.primary_key or column.foreign_keys or column.unique or column.index
                or column.computed is not None or column.identity is not None
                or default is not None and (
                    not isinstance(default.arg, str) or not default.arg.isascii()
                    or not default.arg.isdecimal()
                )
                or not column.nullable and default is None
            ):
                raise LocalSQLiteUpgradeError("Upgrade requires a non-additive operation; refused.")
            planned.append(column)
    return planned


def _source_uri(source: Path) -> str:
    if not source.is_file():
        raise LocalSQLiteUpgradeError("The source SQLite file does not exist.")
    return source.resolve().as_uri() + "?mode=ro"


def _labels(planned: list[Column]) -> list[str]:
    return [f"{column.table.name}.{column.name}" for column in planned]


def preview(source: Path) -> list[str]:
    uri = _source_uri(source)
    engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True))
    try:
        with engine.connect() as connection:
            return _labels(_plan(connection))
    finally:
        engine.dispose()


def _row_counts(connection: Connection, planned: list[Column]) -> dict[str, int]:
    names = {
        connection.dialect.identifier_preparer.format_table(column.table)
        for column in planned
    }
    return {
        name: connection.exec_driver_sql(f"SELECT count(*) FROM {name}").scalar_one()
        for name in names
    }


def _upgrade_temp_copy(path: Path) -> list[str]:
    engine = create_engine(URL.create("sqlite", database=str(path)))
    try:
        with engine.begin() as connection:
            # SQLite otherwise does not start a transaction for DDL in legacy mode.
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            planned = _plan(connection)
            before = _row_counts(connection, planned)
            for column in planned:
                table = connection.dialect.identifier_preparer.format_table(column.table)
                ddl = CreateColumn(column).compile(dialect=connection.dialect)
                connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {ddl}")
            if _plan(connection) or before != _row_counts(connection, planned):
                raise LocalSQLiteUpgradeError("Copy verification failed; no output was published.")
            if connection.exec_driver_sql("PRAGMA quick_check").scalars().all() != ["ok"]:
                raise LocalSQLiteUpgradeError(
                    "SQLite integrity check failed; no output was published."
                )
            return _labels(planned)
    finally:
        engine.dispose()


def upgrade_copy(source: Path, output: Path) -> list[str]:
    uri = _source_uri(source)
    if os.path.lexists(output):
        raise LocalSQLiteUpgradeError("Output already exists; choose a new file.")
    with tempfile.NamedTemporaryFile(
        prefix=".oneone-sqlite-upgrade-", suffix=".db", dir=output.parent, delete=False,
    ) as temp_file:
        temporary = Path(temp_file.name)
    try:
        with (
            closing(sqlite3.connect(uri, uri=True)) as original,
            closing(sqlite3.connect(temporary)) as copied,
        ):
            original.backup(copied)
            # Publish one self-contained database file, not a file plus a WAL.
            if copied.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                raise LocalSQLiteUpgradeError("Could not make a self-contained SQLite copy.")
        planned = _upgrade_temp_copy(temporary)
        # Publish atomically and fail if someone created the destination meanwhile.
        os.link(temporary, output)
        return planned
    finally:
        temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--preview", action="store_true")
    action.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.preview:
            names = preview(args.source)
            print("Copy would add: " + ", ".join(names) if names else "No additions needed.")
        else:
            names = upgrade_copy(args.source, args.output)
            print(
                "Upgraded copy created." if names else "Verified copy created; no additions needed."
            )
            print("Validate the copy before switching ONEONE_DATABASE_URL. Source left unchanged.")
        return 0
    except LocalSQLiteUpgradeError as exc:
        print(str(exc), file=sys.stderr)
    except (OSError, sqlite3.Error, SQLAlchemyError):
        print("Could not read or verify the SQLite copy. No output was published.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
