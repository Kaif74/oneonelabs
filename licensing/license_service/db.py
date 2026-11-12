"""Engine, session, and write-transaction helpers.

SQLite writers start with ``BEGIN IMMEDIATE`` so activation and renewal are
serialized even when the installation state row does not exist yet.  On
PostgreSQL, callers additionally take a transaction-scoped advisory lock keyed
by the installation id before reading any row.
"""

from __future__ import annotations

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from license_service.config import get_settings, is_sqlite_url, normalize_database_url


def _sqlite_connect_args(url: str) -> dict[str, object]:
    args: dict[str, object] = {"check_same_thread": False, "timeout": 30}
    if url in {"sqlite://", "sqlite:///:memory:"}:
        args["check_same_thread"] = False
    return args


def create_db_engine(database_url: str) -> Engine:
    """Create an engine for an explicit URL (uncached; used by tests/CLI)."""
    url = normalize_database_url(database_url)
    if not url:
        raise ValueError("database_url must not be empty")
    kwargs: dict[str, object] = {"pool_pre_ping": True}
    if is_sqlite_url(url):
        kwargs["connect_args"] = _sqlite_connect_args(url)
        if url in {"sqlite://", "sqlite:///:memory:"}:
            kwargs["poolclass"] = StaticPool
    engine = create_engine(url, **kwargs)
    if is_sqlite_url(url):
        _install_sqlite_pragmas(engine)
    return engine


def _install_sqlite_pragmas(engine: Engine) -> None:
    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.execute("PRAGMA journal_mode=WAL")
        finally:
            cursor.close()


@lru_cache(maxsize=16)
def _get_engine_cached(database_url: str) -> Engine:
    return create_db_engine(database_url)


def get_engine(database_url: str | None = None) -> Engine:
    """Return a process-cached engine for the configured or supplied URL."""
    url = normalize_database_url(database_url) if database_url else get_settings().database_url
    return _get_engine_cached(url)


@contextmanager
def read_session(engine: Engine | None = None) -> Iterator[Session]:
    session = Session(bind=engine or get_engine(), expire_on_commit=False)
    try:
        yield session
    finally:
        session.close()


@contextmanager
def get_session() -> Generator[Session, None, None]:
    """FastAPI-style read session dependency."""
    with read_session() as session:
        yield session


def begin_write_transaction(session: Session, *, advisory_key: str | None = None) -> None:
    """Begin a serialized writer transaction.

    ``advisory_key`` is the installation id for activate/renew.  PostgreSQL
    takes ``pg_advisory_xact_lock(hashtext(key))``; SQLite takes the database
    write lock with ``BEGIN IMMEDIATE``.  Other dialects rely on row locks
    taken by the caller.
    """
    connection = session.connection()
    dialect = connection.dialect.name
    if dialect == "sqlite":
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    elif dialect == "postgresql" and advisory_key:
        connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": advisory_key},
        )


@contextmanager
def write_session(
    engine: Engine | None = None,
    *,
    advisory_key: str | None = None,
) -> Iterator[Session]:
    """Yield a session inside a serialized transaction, committing on exit.

    Any exception rolls the transaction back.  ``IntegrityError`` propagates
    to the service layer, which re-reads and resolves the concurrent winner.
    """
    session = Session(bind=engine or get_engine(), autoflush=False, expire_on_commit=False)
    try:
        begin_write_transaction(session, advisory_key=advisory_key)
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def create_all(engine: Engine | None = None) -> None:
    """Create service tables without migrations (tests and local tooling)."""
    from license_service.models import metadata

    metadata.create_all(engine or get_engine())


def drop_all(engine: Engine | None = None) -> None:
    from license_service.models import metadata

    metadata.drop_all(engine or get_engine())


__all__ = [
    "begin_write_transaction",
    "create_all",
    "create_db_engine",
    "drop_all",
    "get_engine",
    "get_session",
    "read_session",
    "write_session",
]
