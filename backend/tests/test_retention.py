from datetime import timedelta

from sqlalchemy.engine import Engine
from sqlmodel import select

from app.core.db import TenantSession
from app.models import (
    Agent,
    Call,
    Conversation,
    Issue,
    PhoneNumber,
    RuntimeSession,
    Tool,
    ToolCall,
    Workspace,
    utcnow,
)
from app.retention import purge_expired_conversations, run_retention

DEMO_WORKSPACE_ID = "ws_demo"
ACME_WORKSPACE_ID = "ws_acme"


def test_retention_deletes_expired_conversations_and_dependents(
    engine: Engine,
) -> None:
    now = utcnow()
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        agent = session.exec(select(Agent)).first()
        tool = session.exec(select(Tool)).first()
        number = session.exec(select(PhoneNumber)).first()
        assert agent and tool and number

        session.add(
            Conversation(
                id="conv_expired",
                agent_id=agent.id,
                agent_name=agent.name,
                user_name="Old customer",
                started_at=now - timedelta(days=10),
            )
        )
        session.add(
            Conversation(
                id="conv_recent",
                agent_id=agent.id,
                agent_name=agent.name,
                user_name="Recent customer",
                started_at=now - timedelta(hours=1),
            )
        )
        session.add(
            RuntimeSession(
                id="rt_expired",
                agent_id=agent.id,
                conversation_id="conv_expired",
                channel="Web",
            )
        )
        session.add(
            ToolCall(
                tool_id=tool.id,
                tool_name=tool.name,
                conversation_id="conv_expired",
            )
        )
        session.add(
            Call(
                id="call_expired",
                phone_number_id=number.id,
                conversation_id="conv_expired",
            )
        )
        session.add(
            Issue(
                id="issue_expired",
                title="Old issue",
                conversation_id="conv_expired",
            )
        )
        session.commit()

        counts = purge_expired_conversations(session, retention_days=5, now=now)

    assert counts["conversations"] == 1
    assert counts["runtime_sessions"] == 1
    assert counts["tool_calls"] == 1
    assert counts["calls_unlinked"] == 1
    assert counts["issues_unlinked"] == 1

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.get(Conversation, "conv_expired") is None
        assert session.get(Conversation, "conv_recent") is not None
        assert session.get(RuntimeSession, "rt_expired") is None
        assert session.get(Call, "call_expired").conversation_id is None
        assert session.get(Issue, "issue_expired").conversation_id is None
        assert (
            session.exec(
                select(ToolCall).where(ToolCall.conversation_id == "conv_expired")
            ).all()
            == []
        )


def test_run_retention_applies_each_workspace_policy(engine: Engine) -> None:
    now = utcnow()
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        workspace = session.get(Workspace, DEMO_WORKSPACE_ID)
        assert workspace is not None
        workspace.retention_days = 5
        session.add(workspace)
        agent = session.exec(select(Agent)).first()
        assert agent
        session.add(
            Conversation(
                id="conv_demo_old",
                agent_id=agent.id,
                agent_name=agent.name,
                started_at=now - timedelta(days=10),
            )
        )
        session.commit()

    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        workspace = session.get(Workspace, ACME_WORKSPACE_ID)
        assert workspace is not None
        workspace.retention_days = 90
        session.add(workspace)
        session.add(Agent(id="agent_acme_retention", name="Acme Retention"))
        session.add(
            Conversation(
                id="conv_acme_old",
                agent_id="agent_acme_retention",
                agent_name="Acme Retention",
                started_at=now - timedelta(days=10),
            )
        )
        session.commit()

    results = run_retention(engine, now=now)
    assert results[DEMO_WORKSPACE_ID]["conversations"] == 1
    assert results[ACME_WORKSPACE_ID]["conversations"] == 0

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.get(Conversation, "conv_demo_old") is None
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        assert session.get(Conversation, "conv_acme_old") is not None

    again = run_retention(engine, now=now)
    assert again[DEMO_WORKSPACE_ID]["conversations"] == 0
    assert again[ACME_WORKSPACE_ID]["conversations"] == 0
