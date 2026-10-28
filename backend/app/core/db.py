from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import event, inspect
from sqlalchemy.engine import Engine
from sqlalchemy.sql import Select
from sqlmodel import Session, SQLModel, create_engine, select

from app.auth import DEMO_WORKSPACE_ID, seed_auth_data
from app.core.config import get_settings


class TenantSession(Session):
    """SQLModel session that scopes tenant tables to one workspace.

    Every table with a ``workspace_id`` column is filtered automatically on
    ``exec`` and ``get``, and new rows inherit the session workspace on flush.
    Pass ``workspace_id=None`` for auth and seed work that must span workspaces.
    """

    def __init__(self, *args, workspace_id: str | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.workspace_id = workspace_id
        self.role: str | None = None

    def exec(self, statement, **kwargs):  # type: ignore[no-untyped-def]
        if self.workspace_id is not None:
            statement = self._scope(statement)
        return super().exec(statement, **kwargs)

    def _scope(self, statement):  # type: ignore[no-untyped-def]
        if not isinstance(statement, Select):
            return statement
        try:
            froms = statement.get_final_froms()
        except Exception:  # pragma: no cover - defensive for exotic statements
            return statement
        for source in froms:
            table = getattr(source, "__table__", source)
            if hasattr(table, "c") and "workspace_id" in table.c:
                statement = statement.where(
                    table.c.workspace_id == self.workspace_id
                )
        return statement

    def get(self, entity, ident, **kwargs):  # type: ignore[no-untyped-def]
        obj = super().get(entity, ident, **kwargs)
        if (
            obj is not None
            and self.workspace_id is not None
            and hasattr(obj, "workspace_id")
            and obj.workspace_id != self.workspace_id
        ):
            return None
        return obj


@event.listens_for(TenantSession, "before_flush")
def _assign_workspace(
    session: TenantSession, _context, _instances
) -> None:  # pragma: no cover - exercised through routes
    workspace_id = session.workspace_id
    for obj in session.new:
        if hasattr(obj, "workspace_id") and not obj.workspace_id:
            if workspace_id is None:
                raise RuntimeError("Tenant-scoped insert requires a workspace")
            obj.workspace_id = workspace_id
    for obj in session.dirty:
        if (
            workspace_id is not None
            and hasattr(obj, "workspace_id")
            and obj.workspace_id != workspace_id
        ):
            raise RuntimeError("Cross-workspace update rejected")
    for obj in session.deleted:
        if (
            workspace_id is not None
            and hasattr(obj, "workspace_id")
            and obj.workspace_id != workspace_id
        ):
            raise RuntimeError("Cross-workspace delete rejected")


@lru_cache
def get_engine() -> Engine:
    settings = get_settings()
    connect_args = (
        {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
    )
    return create_engine(settings.database_url, connect_args=connect_args, pool_pre_ping=True)


def get_session() -> Generator[Session, None, None]:
    with TenantSession(get_engine()) as session:
        yield session


def _migrate_sqlite(engine: Engine) -> None:
    """Add workspace columns to databases created before multi-tenancy."""

    if engine.dialect.name != "sqlite":
        return
    inspector = inspect(engine)
    existing = set(inspector.get_table_names())
    for table in SQLModel.metadata.sorted_tables:
        if table.name not in existing or "workspace_id" not in table.c:
            continue
        columns = {column["name"] for column in inspector.get_columns(table.name)}
        if "workspace_id" in columns:
            continue
        with engine.begin() as connection:
            connection.exec_driver_sql(
                f'ALTER TABLE "{table.name}" ADD COLUMN workspace_id '
                f"VARCHAR(64) NOT NULL DEFAULT '{DEMO_WORKSPACE_ID}'"
            )


def _prepare_postgres(engine: Engine) -> None:
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")


def _create_vector_index(engine: Engine) -> None:
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_knowledge_chunks_embedding_hnsw "
            "ON knowledge_chunks USING hnsw (embedding vector_cosine_ops)"
        )


def init_db() -> None:
    engine = get_engine()
    _prepare_postgres(engine)
    _migrate_sqlite(engine)
    SQLModel.metadata.create_all(engine)
    _create_vector_index(engine)

    if not get_settings().seed_demo_data:
        return

    from app.models import Agent
    from app.seed import (
        seed_analytics_data,
        seed_campaigns_data,
        seed_channels_data,
        seed_demo_data,
        seed_knowledge_data,
        seed_telephony_data,
        seed_tests_data,
        seed_tools_data,
        seed_webhooks_data,
    )

    with Session(engine) as session:
        seed_auth_data(session)

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        if session.exec(select(Agent)).first() is None:
            seed_demo_data(session)
        seed_knowledge_data(session)
        seed_tools_data(session)
        seed_telephony_data(session)
        seed_tests_data(session)
        seed_channels_data(session)
        seed_campaigns_data(session)
        seed_analytics_data(session)
        seed_webhooks_data(session)
