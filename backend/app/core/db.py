import logging
from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import with_loader_criteria
from sqlalchemy.orm.attributes import get_history
from sqlalchemy.sql import Select
from sqlmodel import Session, SQLModel, create_engine, select

from app.auth import bootstrap_owner
from app.core.config import get_settings
from app.models import Tool, User
from app.sqlite_local_upgrade import check_source_sqlite_startup
from app.tool_secrets import migrate_tool_secrets, protect_tool

logger = logging.getLogger("oneone.db")


@event.listens_for(Session, "before_flush")
def _encrypt_tools(session, _context, _instances) -> None:
    for obj in session.new | session.dirty:
        if isinstance(obj, Tool):
            protect_tool(obj)


class TenantSession(Session):
    """SQLModel session that scopes tenant tables to one workspace.

    Every table with a ``workspace_id`` column is filtered automatically on
    ``exec`` and ``get``, and new rows inherit the session workspace on flush.
    Pass ``workspace_id=None`` for auth and bootstrap work that must span
    workspaces.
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
                statement = statement.where(table.c.workspace_id == self.workspace_id)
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


@event.listens_for(TenantSession, "do_orm_execute")
def _scope_joins(state) -> None:
    workspace_id = state.session.workspace_id
    if workspace_id is None or not (state.is_select or state.is_update or state.is_delete):
        return
    # ORM criteria reach joined/aliased tables and relationship loads, unlike a FROM-only filter.
    for mapper in SQLModel._sa_registry.mappers:
        entity = mapper.class_
        if hasattr(entity, "workspace_id"):
            state.statement = state.statement.options(
                with_loader_criteria(
                    entity,
                    entity.workspace_id == workspace_id,
                    include_aliases=True,
                )
            )


@event.listens_for(TenantSession, "before_flush")
def _assign_workspace(
    session: TenantSession, _context, _instances
) -> None:  # pragma: no cover - exercised through routes
    workspace_id = session.workspace_id
    for obj in session.new:
        if (
            workspace_id is not None
            and hasattr(obj, "workspace_id")
            and obj.workspace_id
            and obj.workspace_id != workspace_id
        ):
            raise RuntimeError("Cross-workspace insert rejected")
        if hasattr(obj, "workspace_id") and not obj.workspace_id:
            if workspace_id is None:
                raise RuntimeError("Tenant-scoped insert requires a workspace")
            obj.workspace_id = workspace_id
    for obj in session.dirty:
        if (
            workspace_id is not None
            and hasattr(obj, "workspace_id")
            and get_history(obj, "workspace_id").has_changes()
        ):
            raise RuntimeError("Workspace reassignment rejected")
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


def begin_sqlite_write(session: Session) -> None:
    """Take SQLite's writer lock before an evidence read or guarded savepoint."""
    if session.get_bind().dialect.name != "sqlite":
        return
    connection = session.connection()
    if not connection.connection.driver_connection.in_transaction:
        # pysqlite's legacy transaction mode does not BEGIN on SELECT or
        # SAVEPOINT. BEGIN IMMEDIATE also prevents a second writer from
        # committing contradictory evidence between the read and the decision.
        connection.exec_driver_sql("BEGIN IMMEDIATE")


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
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_knowledge_index_chunks_embedding_hnsw "
            "ON knowledge_index_chunks USING hnsw (embedding vector_cosine_ops)"
        )


def init_db() -> None:
    settings = get_settings()
    engine = get_engine()
    _prepare_postgres(engine)
    if settings.auto_create_tables:
        check_source_sqlite_startup(engine)
        SQLModel.metadata.create_all(engine)
        _create_vector_index(engine)

    migrate_tool_secrets(engine)

    with Session(engine) as session:
        bootstrap_owner(session)
        if session.exec(select(User)).first() is None:
            logger.info("No users exist yet. Create an account at /register to start a workspace.")
