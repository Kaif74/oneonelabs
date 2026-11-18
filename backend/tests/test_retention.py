from datetime import timedelta

from sqlalchemy.engine import Engine
from sqlmodel import select

from app.core.db import TenantSession
from app.models import (
    Agent,
    Call,
    CampaignAttempt,
    CampaignContact,
    CampaignDispatchJob,
    CampaignDispatchRun,
    Conversation,
    Issue,
    OutboundCampaign,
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


def test_retention_cleans_terminal_dispatch_but_keeps_ambiguous(engine: Engine) -> None:
    now = utcnow()
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        agent = session.exec(select(Agent)).first()
        assert agent
        session.add(
            OutboundCampaign(
                id="camp_retention",
                workspace_id=DEMO_WORKSPACE_ID,
                name="Retention campaign",
                agent_id=agent.id,
                status="paused",
                consent_confirmed=True,
                consent_source="test",
                consent_confirmed_at=now,
            )
        )
        contact_terminal = CampaignContact(
            workspace_id=DEMO_WORKSPACE_ID,
            campaign_id="camp_retention",
            phone="4155550200",
            status="completed",
        )
        contact_ambiguous = CampaignContact(
            workspace_id=DEMO_WORKSPACE_ID,
            campaign_id="camp_retention",
            phone="4155550201",
            status="ambiguous",
        )
        session.add(contact_terminal)
        session.add(contact_ambiguous)
        session.flush()
        terminal_contact_id = contact_terminal.id
        ambiguous_contact_id = contact_ambiguous.id
        session.add(
            CampaignDispatchRun(
                id="cdr_old",
                workspace_id=DEMO_WORKSPACE_ID,
                campaign_id="camp_retention",
                action="run",
                status="completed",
                idempotency_key="old-request",
                request_hash="hash",
                response_status=202,
                response_body={},
                requested_at=now - timedelta(days=30),
                created_at=now - timedelta(days=30),
                updated_at=now - timedelta(days=30),
            )
        )
        session.add(
            CampaignDispatchJob(
                id="cdj_terminal",
                workspace_id=DEMO_WORKSPACE_ID,
                campaign_id="camp_retention",
                run_id="cdr_old",
                contact_id=terminal_contact_id,
                status="terminal",
                eligible_at=now - timedelta(days=400),
                created_at=now - timedelta(days=400),
                updated_at=now - timedelta(days=400),
            )
        )
        session.add(
            CampaignDispatchJob(
                id="cdj_ambiguous",
                workspace_id=DEMO_WORKSPACE_ID,
                campaign_id="camp_retention",
                contact_id=ambiguous_contact_id,
                status="ambiguous",
                eligible_at=now - timedelta(days=400),
                created_at=now - timedelta(days=400),
                updated_at=now - timedelta(days=400),
            )
        )
        session.flush()
        session.add(
            CampaignAttempt(
                workspace_id=DEMO_WORKSPACE_ID,
                campaign_id="camp_retention",
                contact_id=terminal_contact_id,
                job_id="cdj_terminal",
                attempt_number=1,
                status="terminal",
                created_at=now - timedelta(days=400),
                updated_at=now - timedelta(days=400),
            )
        )
        session.add(
            CampaignAttempt(
                workspace_id=DEMO_WORKSPACE_ID,
                campaign_id="camp_retention",
                contact_id=ambiguous_contact_id,
                job_id="cdj_ambiguous",
                attempt_number=1,
                status="ambiguous",
                created_at=now - timedelta(days=400),
                updated_at=now - timedelta(days=400),
            )
        )
        session.commit()

    results = run_retention(engine, now=now)
    dispatch = results[DEMO_WORKSPACE_ID]["dispatch"]
    assert dispatch == {"runs": 1, "jobs": 1, "attempts": 1}

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.get(CampaignDispatchRun, "cdr_old") is None
        assert session.get(CampaignDispatchJob, "cdj_terminal") is None
        assert session.get(CampaignDispatchJob, "cdj_ambiguous") is not None
        attempts = session.exec(select(CampaignAttempt)).all()
        assert [attempt.status for attempt in attempts] == ["ambiguous"]
        # Ambiguous attempts and their contact/campaign records survive for
        # operator reconciliation.
        assert session.get(OutboundCampaign, "camp_retention") is not None
        assert session.get(CampaignContact, ambiguous_contact_id) is not None

    again = run_retention(engine, now=now)
    assert again[DEMO_WORKSPACE_ID]["dispatch"] == {
        "runs": 0,
        "jobs": 0,
        "attempts": 0,
    }
