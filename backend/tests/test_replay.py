"""Operator replay API: stored evidence only, scoped and redacted."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event

from app.core.db import TenantSession
from app.models import (
    Agent,
    Call,
    CarrierEvent,
    Conversation,
    PhoneNumber,
    RuntimeSession,
    Tool,
    ToolCall,
)
from app.seed import DEMO_WORKSPACE_ID
from tests.conftest import ACME_WORKSPACE_ID, TEST_PASSWORD, VIEWER_EMAIL

PATH = "/api/v1/replay/calls/"
NOW = datetime(2026, 1, 1, 10, tzinfo=UTC)
PRIVATE = "fixture-should-not-expose"
AGENT = "replay-test-agent"
CALL = "qa-replay-call"
CONVERSATION = "qa-replay-conversation"
RUNTIME = "qa-replay-runtime"
TOOL = "qa-replay-tool"


def carrier(index, *, call_id=CALL, status="completed"):
    return CarrierEvent(
        id=f"qa-replay-carrier-{index}",
        event_key=f"qa-replay-event-{index}",
        account_sid=PRIVATE,
        call_sid=PRIVATE,
        call_id=call_id,
        event_type="status",
        call_status=status,
        normalized={"CallerName": PRIVATE, "ErrorMessage": PRIVATE},
        received_at=NOW + timedelta(seconds=index),
    )


def tool_call(index, *, agent_id=AGENT, tool_id=TOOL):
    return ToolCall(
        tool_id=tool_id,
        tool_name=PRIVATE,
        agent_id=agent_id,
        conversation_id=CONVERSATION,
        status="error" if index == 0 else "success",
        status_code=503 if index == 0 else 200,
        latency_ms=15.5,
        request_url=f"https://example.test/{PRIVATE}",
        arguments={"secret": PRIVATE},
        response_body=PRIVATE,
        response_json={"secret": PRIVATE},
        error=PRIVATE,
        created_at=NOW + timedelta(seconds=index),
    )


def transition(turn, *, source="intake", tool_call_id=None):
    return {
        "from": source,
        "to": "fallback",
        "turn": turn,
        "reason": "fallback",
        "condition": {"type": "tool_result", "tool": PRIVATE, "value": PRIVATE},
        "tool_call_id": tool_call_id,
        "detail": PRIVATE,
    }


@pytest.fixture
def replay_evidence(engine):
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add_all(
            [
                Agent(id=AGENT, name="Replay fixture"),
                PhoneNumber(id="qa-replay-number", number="+15550101001", label="Fixture"),
                Tool(id=TOOL, name="replay_fixture_tool"),
            ]
        )
        session.flush()
        session.add(
            Conversation(
                id=CONVERSATION,
                agent_id=AGENT,
                agent_name="Replay fixture",
                channel="Phone",
                user_name=PRIVATE,
                user_email=PRIVATE,
                transcript=[{"role": "user", "text": PRIVATE}],
                started_at=NOW,
            )
        )
        session.flush()
        invoked = tool_call(0)
        session.add(invoked)
        session.flush()
        session.add_all(
            [
                RuntimeSession(
                    id=RUNTIME,
                    agent_id=AGENT,
                    channel="Phone",
                    conversation_id=CONVERSATION,
                    release_id="rel_original_fixture",
                    execution_snapshot={
                        "system_prompt": PRIVATE,
                        "tools": [{"auth": PRIVATE}],
                    },
                    workflow_state={
                        "transition_count": 1,
                        "transitions": [transition(1, tool_call_id=invoked.id)],
                        "last_waiting": {"reason": PRIVATE},
                    },
                    created_at=NOW,
                ),
                Call(
                    id=CALL,
                    agent_id=AGENT,
                    phone_number_id="qa-replay-number",
                    conversation_id=CONVERSATION,
                    runtime_session_id=RUNTIME,
                    from_number=PRIVATE,
                    to_number=PRIVATE,
                    summary=PRIVATE,
                    recording_url=PRIVATE,
                    provider_call_id=PRIVATE,
                    started_at=NOW,
                    ended_at=NOW + timedelta(seconds=30),
                    duration_sec=30,
                    status="completed",
                ),
                carrier(0, status="ringing"),
                carrier(30),
            ]
        )
        session.commit()
        return invoked.id


def test_replay_projects_receipts_tool_status_and_pinned_workflow_without_execution(
    client,
    engine,
    replay_evidence,
    monkeypatch,
):
    def forbidden(*args, **kwargs):
        pytest.fail("Replay must not execute calls or tools")

    monkeypatch.setattr("app.tools.execute_tool", forbidden)
    monkeypatch.setattr("app.runtime.start_session", forbidden)
    rows = []

    def observe(_conn, _cursor, statement, _params, _context, _executemany):
        rows.append(" ".join(statement.lower().split()))

    event.listen(engine, "before_cursor_execute", observe)
    try:
        response = client.get(PATH + CALL)
    finally:
        event.remove(engine, "before_cursor_execute", observe)

    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "private, no-store"
    assert PRIVATE not in response.text
    # Authentication refreshes last_seen_at for every interactive request.
    # The replay handler itself must not write anything.
    assert rows
    assert [
        sql
        for sql in rows
        if not sql.startswith(("select ", "update auth_sessions set last_seen_at="))
    ] == []
    assert not any(
        any(
            column in sql
            for column in (
                "execution_snapshot",
                "conversations.transcript",
                "calls.from_number",
                "calls.to_number",
                "calls.recording_url",
                "carrier_events.normalized",
                "tool_calls.arguments",
                "tool_calls.response_",
                "tool_calls.error",
            )
        )
        for sql in rows
    )
    body = response.json()
    assert body["release_id"] == "rel_original_fixture"
    assert body["runtime_session_id"] == RUNTIME
    assert body["conversation_id"] == CONVERSATION
    assert body["status"] == "completed"
    assert body["duration_sec"] == 30
    assert body["coverage"] == {
        "carrier": "recorded",
        "workflow": "recorded",
        "tools": "recorded",
    }
    assert [item["status"] for item in body["carrier_events"]] == [
        "ringing",
        "completed",
    ]
    assert all(item["occurred_at"] is None for item in body["carrier_events"])
    assert body["workflow_transitions"] == [
        {
            "from_node_id": "intake",
            "to_node_id": "fallback",
            "turn": 1,
            "reason": "fallback",
            "condition_type": "tool_result",
            "tool_call_id": replay_evidence,
        }
    ]
    assert body["tool_events"][0]["tool_id"] == TOOL
    assert body["tool_events"][0]["status"] == "error"
    assert body["tool_events"][0]["status_code"] == 503
    assert body["tool_events"][0]["latency_ms"] == 15.5


def test_replay_caps_each_stream_and_marks_partial_coverage(client, engine, replay_evidence):
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        current = session.get(RuntimeSession, RUNTIME)
        current.workflow_state = {
            "transition_count": 65,
            "transitions": [transition(i) for i in range(54)] + [transition(54, source="a" * 65)],
        }
        session.add(current)
        session.add_all(carrier(i) for i in range(100, 201))
        session.add_all(tool_call(i) for i in range(1, 102))
        session.commit()

    response = client.get(PATH + CALL)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["coverage"] == {
        "carrier": "partial",
        "workflow": "partial",
        "tools": "partial",
    }
    assert len(body["carrier_events"]) == 100
    assert len(body["tool_events"]) == 100
    assert len(body["workflow_transitions"]) == 49
    assert body["workflow_transitions"][0]["turn"] == 5


def test_in_progress_and_conflicting_links_never_guess_release(client, engine, replay_evidence):
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add(
            Call(
                id="qa-replay-conflicting",
                phone_number_id="qa-replay-number",
                agent_id=AGENT,
                runtime_session_id=RUNTIME,
                conversation_id="qa-missing-conversation",
                status="in_progress",
                started_at=NOW,
            )
        )
        session.commit()
    response = client.get(PATH + "qa-replay-conflicting")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "in_progress"
    for name in (
        "release_id",
        "runtime_session_id",
        "conversation_id",
        "ended_at",
        "duration_sec",
    ):
        assert body[name] is None
    assert set(body["coverage"].values()) == {"not_recorded"}
    assert body["workflow_transitions"] == []


def test_replay_is_interactive_admin_only_and_tenant_scoped(
    client,
    anonymous_client,
    engine,
    replay_evidence,
):
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        session.add_all(
            [
                PhoneNumber(id="qa-foreign-number", number="+15550101002", label="Foreign fixture"),
                Agent(id="qa-foreign-agent", name="Foreign agent"),
                Tool(id="qa-foreign-tool", name="foreign_fixture_tool"),
            ]
        )
        session.flush()
        session.add(
            Conversation(
                id="qa-foreign-conversation",
                agent_id="qa-foreign-agent",
                agent_name="Foreign agent",
                channel="Phone",
            )
        )
        session.flush()
        session.add_all(
            [
                Call(id="qa-foreign-call", phone_number_id="qa-foreign-number", started_at=NOW),
                carrier(180, status="failed"),  # foreign receipt linked to the same call ID
                tool_call(
                    1, tool_id="qa-foreign-tool"
                ),  # foreign tool linked to the same conversation
                RuntimeSession(
                    id="qa-foreign-runtime",
                    agent_id="qa-foreign-agent",
                    conversation_id="qa-foreign-conversation",
                    release_id="rel_wrong_workspace",
                    channel="Phone",
                ),
            ]
        )
        session.commit()

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add(
            Call(
                id="qa-mixed-call",
                phone_number_id="qa-replay-number",
                runtime_session_id="qa-foreign-runtime",
                conversation_id="qa-foreign-conversation",
                started_at=NOW,
            )
        )
        session.commit()

    assert client.get(PATH + "qa-foreign-call").status_code == 404
    own = client.get(PATH + CALL)
    assert own.status_code == 200
    assert [event["status"] for event in own.json()["carrier_events"]] == ["ringing", "completed"]
    assert [event["id"] for event in own.json()["tool_events"]] == [replay_evidence]
    inconsistent = client.get(PATH + "qa-mixed-call")
    assert inconsistent.status_code == 200
    assert inconsistent.json()["runtime_session_id"] is None
    assert inconsistent.json()["release_id"] is None
    assert inconsistent.json()["conversation_id"] is None
    assert anonymous_client.get(PATH + CALL).status_code == 401

    login = anonymous_client.post(
        "/api/v1/auth/login", json={"email": VIEWER_EMAIL, "password": TEST_PASSWORD}
    )
    assert login.status_code == 200
    assert anonymous_client.get(PATH + CALL).status_code == 403

    for options in (
        {"key_type": "role", "role": "admin"},
        {"key_type": "scoped", "scopes": ["analytics:read"]},
    ):
        new_key = client.post(
            "/api/v1/auth/api-keys",
            json={"name": "Replay " + options["key_type"], **options},
        )
        assert new_key.status_code == 201, new_key.text
        key = new_key.json()["secret"]
        denied = client.get(PATH + CALL, headers={"Authorization": "Bearer " + key})
        assert denied.status_code == 403
