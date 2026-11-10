"""Opt-in integration checks against a migrated database using the runtime role."""

import os
from uuid import uuid4

import pytest
from sqlalchemy import text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import aliased
from sqlmodel import Session, create_engine, select

from app.core.db import TenantSession
from app.models import Agent, Conversation, Workspace
from app.publication import AgentRelease


@pytest.fixture
def pg_engine():
    url = os.getenv("ONEONE_TEST_DATABASE_URL", "")
    if not url:
        pytest.skip(
            "Set ONEONE_TEST_DATABASE_URL to a migrated PostgreSQL test database runtime role"
        )
    engine = create_engine(url)
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT current_database()")) == "oneone_test"
        assert connection.scalar(text("SELECT current_user")) == "oneone_app"
        assert (
            connection.scalar(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user"))
            is False
        )
    yield engine
    engine.dispose()


def test_postgres_runtime_role_scopes_joins_aliases_counts_and_writes(pg_engine):
    suffix = uuid4().hex
    a, b = f"ws_a_{suffix}", f"ws_b_{suffix}"
    aid, bid = f"agent_a_{suffix}", f"agent_b_{suffix}"
    cid = f"conv_{suffix}"
    with Session(pg_engine) as session:
        session.add_all([Workspace(id=a, name="A", slug=a), Workspace(id=b, name="B", slug=b)])
        session.commit()
        session.add_all(
            [Agent(id=aid, workspace_id=a, name="A"), Agent(id=bid, workspace_id=b, name="B")]
        )
        session.commit()
        # An inconsistent legacy row must not expose another tenant through a join.
        session.add(Conversation(id=cid, workspace_id=a, agent_id=bid, agent_name="B"))
        session.commit()
    with Session(pg_engine) as session:
        session.add(
            AgentRelease(
                id=f"rel_{suffix}",
                workspace_id=a,
                agent_id=aid,
                label="Frozen",
                digest="0" * 64,
                snapshot={},
                created_by="test",
            )
        )
        session.commit()
    try:
        with pg_engine.connect() as connection:
            with pytest.raises(DBAPIError, match="immutable"):
                connection.execute(
                    text("UPDATE agent_releases SET label = 'changed' WHERE id = :id"),
                    {"id": f"rel_{suffix}"},
                )
            connection.rollback()
        with TenantSession(pg_engine, workspace_id=a) as session:
            assert session.get(Agent, bid) is None
            rows = session.exec(select(Agent).where(Agent.id.in_([aid, bid]))).all()
            assert [row.id for row in rows] == [aid]
            joined = session.exec(
                select(Conversation, Agent)
                .join(Agent, Conversation.agent_id == Agent.id)
                .where(Conversation.id == cid)
            ).all()
            assert joined == []
            other = aliased(Agent)
            assert session.exec(select(other).where(other.id == bid)).all() == []
            changed = session.execute(update(Agent).where(Agent.id == bid).values(name="stolen"))
            assert changed.rowcount == 0
            session.commit()
            session.add(Agent(id=f"bad_{suffix}", workspace_id=b, name="forbidden"))
            with pytest.raises(RuntimeError, match="Cross-workspace insert"):
                session.flush()
            session.rollback()
        with Session(pg_engine) as session:
            assert session.get(Agent, bid).name == "B"
        with pg_engine.begin() as connection:
            with pytest.raises(DBAPIError):
                connection.execute(text("CREATE TABLE forbidden_schema_change (id integer)"))
    finally:
        with Session(pg_engine) as session:
            session.delete(session.get(AgentRelease, f"rel_{suffix}"))
            session.delete(session.get(Conversation, cid))
            session.delete(session.get(Agent, aid))
            session.delete(session.get(Agent, bid))
            session.commit()
            session.delete(session.get(Workspace, a))
            session.delete(session.get(Workspace, b))
            session.commit()
