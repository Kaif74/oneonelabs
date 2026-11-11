"""Focused regressions for validated workflow transitions."""

import json
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.db import TenantSession
from app.models import Agent, AgentWorkflow, RuntimeSession
from app.publication import AgentRelease, capture_config
from app.runtime import RuntimeProviderError, process_message
from app.runtime_stream import TurnCancelled
from app.seed import DEMO_WORKSPACE_ID
from app.workflow_engine import (
    advance_state,
    prepare_turn,
    validate_workflow_graph,
    workflow_closing_guidance,
)

BASE = "/api/v1"
AGENT = "hotel-reservation-agent"


def _settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    settings = Settings(
        llm_base_url="http://127.0.0.1:9",
        llm_model="workflow-test-model",
        llm_api_key="workflow-test-key",
        allow_installation_llm=True,
    )
    monkeypatch.setattr("app.runtime.get_settings", lambda: settings)
    monkeypatch.setattr("app.api.routes.runtime.get_settings", lambda: settings)
    return settings


def _save(client: TestClient, nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> dict:
    response = client.put(f"{BASE}/agents/{AGENT}/workflow", json={"nodes": nodes, "edges": edges})
    assert response.status_code == 200, response.text
    return response.json()


def _create_session(client: TestClient, preview: bool = True) -> dict:
    response = client.post(
        f"{BASE}/runtime/sessions",
        json={
            "agent_id": AGENT,
            "channel": "Web",
            "user_name": "Workflow Caller",
            "preview": preview,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _message(client: TestClient, session_id: str, text: str):
    return client.post(f"{BASE}/runtime/sessions/{session_id}/messages", json={"text": text})


def _eval_test(client: TestClient, **overrides) -> str:
    response = client.post(
        f"{BASE}/tests",
        json={
            "agent_id": AGENT,
            "name": "Workflow transition regression",
            "scenario": ["I need a room"],
            **overrides,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _simple_workflow(*, completion: dict[str, Any] | None = None) -> tuple[list, list]:
    agent_config: dict[str, Any] = {"instructions": "Ask for the check-in date."}
    if completion is not None:
        agent_config["completion"] = completion
    nodes = [
        {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
        {
            "id": "collect",
            "kind": "agent",
            "title": "Collect dates",
            "config": agent_config,
        },
        {"id": "close", "kind": "end", "title": "Close", "config": {"message": "Goodbye."}},
    ]
    edges = [
        {"id": "e1", "from": "start", "to": "collect"},
        {"id": "e2", "from": "collect", "to": "close"},
    ]
    return nodes, edges


def test_agent_completion_waits_for_matching_reply(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    nodes, edges = _simple_workflow(
        completion={"type": "caller_text", "operator": "contains", "value": "Friday"}
    )
    saved = _save(client, nodes, edges)
    assert saved["schema_version"] == 2
    assert not [issue for issue in saved["validation_issues"] if issue["severity"] == "error"]

    monkeypatch.setattr(
        "app.runtime._post_completion",
        lambda payload, *_: {"content": "When would you like to check in?"},
    )
    session = _create_session(client)

    first = _message(client, session["id"], "Hello, I need a room.")
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["session_status"] == "active"
    assert body["workflow_state"]["node_id"] == "collect"
    assert body["workflow_state"]["waiting_reason"] == "completion_not_satisfied"
    assert body["workflow_state"]["transitions"][-1]["from"] == "start"

    second = _message(client, session["id"], "Friday works for me.")
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["session_status"] == "ended"
    assert body["workflow_state"]["ended"] is True
    assert body["workflow_state"]["node_id"] == "close"
    assert body["workflow_state"]["transitions"][-1]["from"] == "collect"
    assert body["workflow_state"]["transitions"][-1]["to"] == "close"

    closed = _message(client, session["id"], "One more thing")
    assert closed.status_code == 409


def test_tool_success_advances_from_current_turn_evidence(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    nodes = [
        {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
        {
            "id": "check",
            "kind": "tool",
            "title": "Check availability",
            "config": {
                "tool": "check_availability",
                "completion": {
                    "type": "tool_result",
                    "tool": "check_availability",
                    "status": "success",
                    "field": "available",
                    "operator": "equals",
                    "value": True,
                },
            },
        },
        {"id": "close", "kind": "end", "title": "Close", "config": {"message": "Goodbye."}},
    ]
    edges = [
        {"id": "e1", "from": "start", "to": "check"},
        {"id": "e2", "from": "check", "to": "close"},
    ]
    _save(client, nodes, edges)

    closing_prompts = []

    def reply(payload, *_):
        if payload["messages"][-1]["role"] == "tool":
            if "Close the conversation politely" in payload["messages"][0]["content"]:
                assert "tools" not in payload
                closing_prompts.append(payload["messages"][0]["content"])
            return {"content": "The room is available."}
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": "call_check",
                    "type": "function",
                    "function": {
                        "name": "check_availability",
                        "arguments": json.dumps(
                            {"check_in": "2026-12-01", "check_out": "2026-12-02"}
                        ),
                    },
                }
            ],
        }

    monkeypatch.setattr("app.runtime._post_completion", reply)
    test_id = _eval_test(
        client,
        expected_tools=["check_availability"],
        tool_fixtures={"check_availability": {"status": "success", "result": {"available": True}}},
    )
    run = client.post(f"{BASE}/tests/{test_id}/run").json()
    assert run["status"] == "passed", run
    event = run["turn_events"][0]
    assert event["session_status"] == "ended"
    assert event["workflow_state"]["node_id"] == "close"
    transition = event["workflow_state"]["transitions"][-1]
    assert transition["from"] == "check" and transition["to"] == "close"
    assert transition["tool_call_id"] == event["tools"][0]["call_id"]
    assert len(closing_prompts) == 1


@pytest.mark.parametrize("completion", [None, {"type": "always"}])
def test_tool_step_requires_evidence_from_selected_tool(completion) -> None:
    nodes, edges = _simple_workflow()
    nodes[1].update(
        kind="tool",
        config={"tool": "check_availability", "completion": completion},
    )
    edges.insert(
        1,
        {
            "id": "caller_branch",
            "from": "collect",
            "to": "close",
            "priority": 0,
            "condition": {"type": "caller_text", "operator": "contains", "value": "Friday"},
        },
    )
    workflow = AgentWorkflow(agent_id=AGENT, schema_version=2, nodes=nodes, edges=edges)
    turn = prepare_turn(workflow, {}, "Friday")

    for events in ([], [{"name": "another_tool", "status": "success"}]):
        state = advance_state(workflow, turn.state, "Friday", tool_events=events)
        assert state["node_id"] == "collect"
        assert state["waiting_reason"] == "completion_not_satisfied"

    state = advance_state(
        workflow,
        turn.state,
        "Friday",
        tool_events=[{"name": "check_availability", "status": "success"}],
    )
    assert state["ended"] is True


def test_closing_guidance_follows_the_precise_tool_result() -> None:
    nodes, edges = _simple_workflow()
    nodes.append({"id": "followup", "kind": "agent", "title": "Follow up"})
    edges.append(
        {
            "id": "tool_branch",
            "from": "collect",
            "to": "followup",
            "priority": 0,
            "condition": {
                "type": "tool_result",
                "tool": "check_availability",
                "field": "id",
                "operator": "equals",
                "value": 9007199254740993,
            },
        }
    )
    workflow = AgentWorkflow(agent_id=AGENT, schema_version=2, nodes=nodes, edges=edges)
    turn = prepare_turn(workflow, {}, "Friday")
    assert turn.resolve_closing_after_tools
    assert "Goodbye." not in turn.guidance

    result = {"name": "check_availability", "status": "success", "result": {}}
    result["result"] = {"id": 9007199254740993}
    assert not workflow_closing_guidance(workflow, turn.state, "Friday", [result])
    result["result"] = {"id": 9007199254740992}
    assert "Goodbye." in workflow_closing_guidance(workflow, turn.state, "Friday", [result])


def test_tool_error_takes_explicit_failure_branch(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    nodes = [
        {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
        {
            "id": "check",
            "kind": "tool",
            "title": "Check availability",
            "config": {"tool": "check_availability"},
        },
        {
            "id": "recover",
            "kind": "agent",
            "title": "Recovery",
            "config": {"instructions": "Apologize and offer another date."},
        },
        {"id": "close", "kind": "end", "title": "Close", "config": {"message": "Goodbye."}},
    ]
    edges = [
        {"id": "e1", "from": "start", "to": "check"},
        {
            "id": "failed",
            "from": "check",
            "to": "recover",
            "priority": 0,
            "condition": {
                "type": "tool_result",
                "tool": "check_availability",
                "status": "error",
            },
        },
        {"id": "e2", "from": "check", "to": "close"},
        {"id": "e3", "from": "recover", "to": "close"},
    ]
    _save(client, nodes, edges)

    def reply(payload, *_):
        if payload["messages"][-1]["role"] == "tool":
            return {"content": "I could not check availability."}
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": "call_failed",
                    "type": "function",
                    "function": {
                        "name": "check_availability",
                        "arguments": json.dumps(
                            {"check_in": "2026-12-01", "check_out": "2026-12-02"}
                        ),
                    },
                }
            ],
        }

    monkeypatch.setattr("app.runtime._post_completion", reply)
    test_id = _eval_test(
        client,
        tool_fixtures={
            "check_availability": {"status": "error", "result": {}, "error": "upstream unavailable"}
        },
    )
    run = client.post(f"{BASE}/tests/{test_id}/run").json()
    event = run["turn_events"][0]
    assert event["session_status"] == "active"
    assert event["workflow_state"]["node_id"] == "recover"
    assert event["workflow_state"]["transitions"][-1]["from"] == "check"
    assert event["workflow_state"]["transitions"][-1]["to"] == "recover"


def test_tool_mismatched_result_field_stays_waiting(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    nodes = [
        {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
        {
            "id": "check",
            "kind": "tool",
            "title": "Check availability",
            "config": {
                "tool": "check_availability",
                "completion": {
                    "type": "tool_result",
                    "tool": "check_availability",
                    "field": "available",
                    "operator": "equals",
                    "value": True,
                },
            },
        },
        {"id": "close", "kind": "end", "title": "Close", "config": {}},
    ]
    edges = [
        {"id": "e1", "from": "start", "to": "check"},
        {"id": "e2", "from": "check", "to": "close"},
    ]
    _save(client, nodes, edges)

    def reply(payload, *_):
        if payload["messages"][-1]["role"] == "tool":
            return {"content": "Let me try another date."}
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": "call_check",
                    "type": "function",
                    "function": {
                        "name": "check_availability",
                        "arguments": json.dumps(
                            {"check_in": "2026-12-01", "check_out": "2026-12-02"}
                        ),
                    },
                }
            ],
        }

    monkeypatch.setattr("app.runtime._post_completion", reply)
    test_id = _eval_test(
        client,
        tool_fixtures={"check_availability": {"status": "success", "result": {"available": "yes"}}},
    )
    run = client.post(f"{BASE}/tests/{test_id}/run").json()
    event = run["turn_events"][0]
    assert event["session_status"] == "active"
    assert event["workflow_state"]["node_id"] == "check"
    assert event["workflow_state"]["waiting_reason"] == "completion_not_satisfied"


def test_tool_failure_does_not_take_unconditional_fallback(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    nodes = [
        {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
        {
            "id": "check",
            "kind": "tool",
            "title": "Check availability",
            "config": {"tool": "check_availability"},
        },
        {"id": "close", "kind": "end", "title": "Close", "config": {}},
    ]
    edges = [
        {"id": "e1", "from": "start", "to": "check"},
        {"id": "e2", "from": "check", "to": "close"},
    ]
    _save(client, nodes, edges)

    def reply(payload, *_):
        if payload["messages"][-1]["role"] == "tool":
            return {"content": "I could not check availability."}
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": "call_failed",
                    "type": "function",
                    "function": {
                        "name": "check_availability",
                        "arguments": json.dumps(
                            {"check_in": "2026-12-01", "check_out": "2026-12-02"}
                        ),
                    },
                }
            ],
        }

    monkeypatch.setattr("app.runtime._post_completion", reply)
    test_id = _eval_test(
        client,
        tool_fixtures={
            "check_availability": {
                "status": "error",
                "result": {},
                "error": "upstream unavailable",
            }
        },
    )
    run = client.post(f"{BASE}/tests/{test_id}/run").json()
    event = run["turn_events"][0]
    assert event["session_status"] == "active"
    assert event["workflow_state"]["node_id"] == "check"
    assert event["workflow_state"]["waiting_reason"] == "completion_not_satisfied"
    assert event["workflow_state"]["transition_count"] == 1


def test_missing_tool_call_keeps_tool_step_waiting(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    nodes = [
        {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
        {
            "id": "check",
            "kind": "tool",
            "title": "Check availability",
            "config": {"tool": "check_availability"},
        },
        {"id": "close", "kind": "end", "title": "Close", "config": {}},
    ]
    edges = [
        {"id": "e1", "from": "start", "to": "check"},
        {"id": "e2", "from": "check", "to": "close"},
    ]
    _save(client, nodes, edges)
    monkeypatch.setattr(
        "app.runtime._post_completion",
        lambda payload, *_: {
            "content": "The availability tool succeeded and the room is available."
        },
    )
    session = _create_session(client)
    response = _message(client, session["id"], "I need a room")
    assert response.status_code == 200, response.text
    state = response.json()["workflow_state"]
    assert state["node_id"] == "check"
    assert state["waiting_reason"] == "completion_not_satisfied"
    assert "no current-turn call" in state["last_waiting"]["detail"]
    assert state["transition_count"] == 1


def test_unrelated_tool_call_does_not_satisfy_the_step(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    nodes = [
        {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
        {
            "id": "check",
            "kind": "tool",
            "title": "Check availability",
            "config": {"tool": "check_availability"},
        },
        {"id": "close", "kind": "end", "title": "Close", "config": {}},
    ]
    edges = [
        {"id": "e1", "from": "start", "to": "check"},
        {"id": "e2", "from": "check", "to": "close"},
    ]
    _save(client, nodes, edges)

    def reply(payload, *_):
        if payload["messages"][-1]["role"] == "tool":
            return {"content": "The booking was created."}
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": "call_booking",
                    "type": "function",
                    "function": {
                        "name": "create_booking",
                        "arguments": json.dumps(
                            {
                                "room": "Deluxe King",
                                "check_in": "2026-12-01",
                                "nights": 2,
                                "guest": "Workflow Caller",
                            }
                        ),
                    },
                }
            ],
        }

    monkeypatch.setattr("app.runtime._post_completion", reply)
    test_id = _eval_test(
        client,
        tool_fixtures={
            "create_booking": {"status": "success", "result": {"confirmation": "ABC123"}}
        },
    )
    run = client.post(f"{BASE}/tests/{test_id}/run").json()
    event = run["turn_events"][0]
    assert event["session_status"] == "active"
    assert event["workflow_state"]["node_id"] == "check"
    assert event["workflow_state"]["waiting_reason"] == "completion_not_satisfied"
    assert "no current-turn call" in event["workflow_state"]["last_waiting"]["detail"]


def test_earlier_turn_tool_call_does_not_satisfy_the_step(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    nodes = [
        {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
        {
            "id": "check",
            "kind": "tool",
            "title": "Check availability",
            "config": {
                "tool": "check_availability",
                "completion": {
                    "type": "tool_result",
                    "tool": "check_availability",
                    "status": "success",
                    "field": "available",
                    "operator": "equals",
                    "value": True,
                },
            },
        },
        {"id": "close", "kind": "end", "title": "Close", "config": {}},
    ]
    edges = [
        {"id": "e1", "from": "start", "to": "check"},
        {"id": "e2", "from": "check", "to": "close"},
    ]
    _save(client, nodes, edges)
    replies = {"turns": 0}

    def reply(payload, *_):
        if payload["messages"][-1]["role"] == "tool":
            return {"content": "That date is not available."}
        replies["turns"] += 1
        if replies["turns"] > 1:
            return {"content": "Let me check again."}
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": "call_check",
                    "type": "function",
                    "function": {
                        "name": "check_availability",
                        "arguments": json.dumps(
                            {"check_in": "2026-12-01", "check_out": "2026-12-02"}
                        ),
                    },
                }
            ],
        }

    monkeypatch.setattr("app.runtime._post_completion", reply)
    test_id = _eval_test(
        client,
        scenario=["I need a room", "Any update?"],
        tool_fixtures={
            "check_availability": {"status": "success", "result": {"available": False}}
        },
    )
    run = client.post(f"{BASE}/tests/{test_id}/run").json()
    assert len(run["turn_events"]) == 2
    first, second = run["turn_events"]
    assert first["workflow_state"]["node_id"] == "check"
    assert first["workflow_state"]["waiting_reason"] == "completion_not_satisfied"
    assert first["workflow_state"]["transition_count"] == 1
    assert second["workflow_state"]["node_id"] == "check"
    assert second["workflow_state"]["waiting_reason"] == "completion_not_satisfied"
    assert second["workflow_state"]["transition_count"] == 1
    assert "no current-turn call" in second["workflow_state"]["last_waiting"]["detail"]


def test_logic_branch_and_fallback_are_deterministic(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    nodes = [
        {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
        {"id": "route", "kind": "logic", "title": "Route", "config": {}},
        {"id": "booking", "kind": "agent", "title": "Booking", "config": {}},
        {"id": "faq", "kind": "agent", "title": "FAQ", "config": {}},
    ]
    edges = [
        {"id": "e1", "from": "start", "to": "route"},
        {
            "id": "book",
            "from": "route",
            "to": "booking",
            "priority": 0,
            "condition": {"type": "caller_text", "operator": "contains", "value": "book"},
        },
        {"id": "fallback", "from": "route", "to": "faq"},
    ]
    saved = _save(client, nodes, edges)
    assert not [issue for issue in saved["validation_issues"] if issue["severity"] == "error"]

    monkeypatch.setattr(
        "app.runtime._post_completion",
        lambda payload, *_: {"content": "How can I help?"},
    )
    session = _create_session(client)
    reply = _message(client, session["id"], "I want to book a room")
    assert reply.status_code == 200, reply.text
    state = reply.json()["workflow_state"]
    assert state["node_id"] == "booking"
    assert state["transitions"][-1]["from"] == "route"
    assert state["transitions"][-1]["to"] == "booking"

    other = _create_session(client)
    fallback = _message(client, other["id"], "What time is the pool open?")
    assert fallback.status_code == 200, fallback.text
    assert fallback.json()["workflow_state"]["node_id"] == "faq"


def test_cycles_stop_at_the_automatic_transition_bound(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    nodes = [
        {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
        {"id": "a", "kind": "logic", "title": "A", "config": {}},
        {"id": "b", "kind": "logic", "title": "B", "config": {}},
    ]
    edges = [
        {"id": "e1", "from": "start", "to": "a"},
        {"id": "e2", "from": "a", "to": "b"},
        {"id": "e3", "from": "b", "to": "a"},
    ]
    _save(client, nodes, edges)
    monkeypatch.setattr(
        "app.runtime._post_completion",
        lambda payload, *_: {"content": "Looping."},
    )
    session = _create_session(client)
    reply = _message(client, session["id"], "hello")
    assert reply.status_code == 200, reply.text
    state = reply.json()["workflow_state"]
    assert state["limit_reached"] == "turn_automatic_transition_limit"
    assert state["transition_count"] == 25
    assert "25 automatic" in state["limit_detail"]
    assert len(state["transitions"]) <= 50
    assert reply.json()["session_status"] == "active"


def test_validation_reports_duplicates_dangling_edges_and_tool_bindings(
    client: TestClient,
) -> None:
    nodes = [
        {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
        {"id": "start", "kind": "agent", "title": "Duplicate", "config": {}},
        {
            "id": "tool",
            "kind": "tool",
            "title": "Tool",
            "config": {"tool": "missing_tool"},
        },
    ]
    edges = [
        {"id": "e1", "from": "start", "to": "does_not_exist"},
        {"id": "e1", "from": "start", "to": "tool"},
        {"id": "bad edge", "from": "start", "to": "tool"},
    ]
    saved = _save(client, nodes, edges)
    codes = {issue["code"] for issue in saved["validation_issues"]}
    assert {
        "duplicate_node_id",
        "duplicate_edge_id",
        "dangling_edge_target",
        "invalid_edge_id",
    } <= codes
    assert "tool_unavailable" in codes

    session = client.post(
        f"{BASE}/runtime/sessions",
        json={"agent_id": AGENT, "channel": "Web", "preview": True},
    )
    assert session.status_code == 409
    assert "Workflow is invalid" in session.json()["detail"]


def test_malformed_condition_is_rejected_with_actionable_error(client: TestClient) -> None:
    nodes = [
        {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
        {
            "id": "agent",
            "kind": "agent",
            "title": "Agent",
            "config": {"completion": {"type": "caller_text", "operator": "regex", "value": "x"}},
        },
    ]
    response = client.put(
        f"{BASE}/agents/{AGENT}/workflow",
        json={"nodes": nodes, "edges": [{"id": "e1", "from": "start", "to": "agent"}]},
    )
    assert response.status_code == 422
    assert "completion" in response.json()["detail"]


def test_workflow_conditions_round_trip(client: TestClient) -> None:
    nodes, edges = _simple_workflow(
        completion={
            "type": "caller_text",
            "operator": "starts_with",
            "value": "Friday",
            "case_sensitive": True,
        }
    )
    edges[1] = {
        **edges[1],
        "priority": 7,
        "condition": {
            "type": "tool_result",
            "tool": "check_availability",
            "status": "success",
            "field": "available",
            "operator": "equals",
            "value": True,
        },
    }
    saved = _save(client, nodes, edges)
    assert not [issue for issue in saved["validation_issues"] if issue["severity"] == "error"]

    reloaded = client.get(f"{BASE}/agents/{AGENT}/workflow")
    assert reloaded.status_code == 200, reloaded.text
    body = reloaded.json()
    assert body["nodes"][1]["config"]["completion"] == {
        "type": "caller_text",
        "operator": "starts_with",
        "value": "Friday",
        "case_sensitive": True,
    }
    assert body["edges"][1]["priority"] == 7
    assert body["edges"][1]["condition"] == {
        "type": "tool_result",
        "tool": "check_availability",
        "status": "success",
        "field": "available",
        "operator": "equals",
        "value": True,
    }


def test_empty_workflow_still_converses(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    _save(client, [], [])
    monkeypatch.setattr(
        "app.runtime._post_completion",
        lambda payload, *_: {"content": "Normal reply."},
    )
    session = _create_session(client)
    reply = _message(client, session["id"], "hello")
    assert reply.status_code == 200, reply.text
    assert reply.json()["session_status"] == "active"
    assert reply.json()["workflow_state"] == {}


def test_provider_failure_preserves_waiting_state(
    client: TestClient, engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    nodes, edges = _simple_workflow(
        completion={"type": "caller_text", "operator": "contains", "value": "Friday"}
    )
    _save(client, nodes, edges)
    session = _create_session(client)

    def failure(*_args):
        raise RuntimeProviderError("upstream unavailable")

    monkeypatch.setattr("app.runtime._post_completion", failure)
    reply = _message(client, session["id"], "Hello")
    assert reply.status_code == 503
    stored = client.get(f"{BASE}/runtime/sessions/{session['id']}").json()
    assert stored["status"] == "active"
    assert stored["workflow_state"]["node_id"] == "start"
    assert stored["workflow_state"]["ended"] is False


def test_invalid_tool_arguments_leave_the_tool_step_waiting(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    nodes = [
        {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
        {
            "id": "check",
            "kind": "tool",
            "title": "Check availability",
            "config": {"tool": "check_availability"},
        },
        {"id": "close", "kind": "end", "title": "Close", "config": {}},
    ]
    edges = [
        {"id": "e1", "from": "start", "to": "check"},
        {"id": "e2", "from": "check", "to": "close"},
    ]
    _save(client, nodes, edges)

    def reply(payload, *_):
        if payload["messages"][-1]["role"] == "tool":
            return {"content": "Please provide the stay dates."}
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": "bad_arguments",
                    "type": "function",
                    "function": {"name": "check_availability", "arguments": "{}"},
                }
            ],
        }

    monkeypatch.setattr("app.runtime._post_completion", reply)
    session = _create_session(client)
    response = _message(client, session["id"], "Check a room for me")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["tool_calls"] == []
    assert body["workflow_state"]["node_id"] == "check"
    assert body["workflow_state"]["waiting_reason"] == "completion_not_satisfied"
    assert body["workflow_state"]["transition_count"] == 1


def test_input_guardrail_block_does_not_advance_the_workflow(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    guardrail = client.post(
        f"{BASE}/guardrails",
        json={
            "agent_id": AGENT,
            "name": "Block workflow phrase",
            "kind": "blocklist",
            "action": "block",
            "config": {"phrases": ["hello"]},
        },
    )
    assert guardrail.status_code == 201, guardrail.text
    nodes, edges = _simple_workflow(
        completion={"type": "caller_text", "operator": "contains", "value": "Friday"}
    )
    _save(client, nodes, edges)

    calls: list[Any] = []

    def reply(payload, *_):
        calls.append(payload)
        return {"content": "When would you like to stay?"}

    monkeypatch.setattr("app.runtime._post_completion", reply)
    session = _create_session(client)
    response = _message(client, session["id"], "hello")
    assert response.status_code == 200, response.text
    body = response.json()
    assert calls == []
    assert body["guardrails"][0]["direction"] == "input"
    assert body["guardrails"][0]["action"] == "block"
    stored = client.get(f"{BASE}/runtime/sessions/{session['id']}").json()
    assert stored["workflow_state"]["node_id"] == "start"
    assert stored["workflow_state"]["ended"] is False


def test_output_guardrail_block_preserves_the_prior_workflow_state(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    guardrail = client.post(
        f"{BASE}/guardrails",
        json={
            "agent_id": AGENT,
            "name": "Block model output",
            "kind": "blocklist",
            "action": "block",
            "config": {"phrases": ["blockedword"]},
        },
    )
    assert guardrail.status_code == 201, guardrail.text
    nodes, edges = _simple_workflow(
        completion={"type": "caller_text", "operator": "contains", "value": "hello"}
    )
    _save(client, nodes, edges)
    monkeypatch.setattr(
        "app.runtime._post_completion",
        lambda payload, *_: {"content": "This reply contains blockedword."},
    )
    session = _create_session(client)
    response = _message(client, session["id"], "hello")
    assert response.status_code == 200, response.text
    body = response.json()
    assert any(
        event["direction"] == "output" and event["action"] == "block"
        for event in body["guardrails"]
    )
    assert body["session_status"] == "active"
    stored = client.get(f"{BASE}/runtime/sessions/{session['id']}").json()
    assert stored["workflow_state"]["node_id"] == "start"
    assert stored["workflow_state"]["ended"] is False


def test_output_guardrail_block_does_not_end_an_auto_resolved_workflow(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    guardrail = client.post(
        f"{BASE}/guardrails",
        json={
            "agent_id": AGENT,
            "name": "Block automatic close",
            "kind": "blocklist",
            "action": "block",
            "config": {"phrases": ["blockedword"]},
        },
    )
    assert guardrail.status_code == 201, guardrail.text
    nodes = [
        {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
        {"id": "close", "kind": "end", "title": "Close", "config": {"message": "Goodbye."}},
    ]
    edges = [{"id": "e1", "from": "start", "to": "close"}]
    _save(client, nodes, edges)
    monkeypatch.setattr(
        "app.runtime._post_completion",
        lambda payload, *_: {"content": "This reply contains blockedword."},
    )
    session = _create_session(client)
    response = _message(client, session["id"], "hello")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["session_status"] == "active"
    assert body["workflow_state"]["node_id"] == "start"
    assert body["workflow_state"]["ended"] is False
    stored = client.get(f"{BASE}/runtime/sessions/{session['id']}").json()
    assert stored["status"] == "active"
    assert stored["workflow_state"]["node_id"] == "start"


def test_cancellation_does_not_commit_a_workflow_transition(
    client: TestClient, engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    nodes, edges = _simple_workflow(
        completion={"type": "caller_text", "operator": "contains", "value": "Friday"}
    )
    _save(client, nodes, edges)
    session = _create_session(client)

    def cancel():
        raise TurnCancelled("turn cancelled")

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as db:
        runtime = db.get(RuntimeSession, session["id"])
        agent = db.get(Agent, AGENT)
        assert runtime is not None and agent is not None
        with pytest.raises(TurnCancelled):
            process_message(db, runtime, agent, "Friday", check_cancelled=cancel)

    stored = client.get(f"{BASE}/runtime/sessions/{session['id']}").json()
    assert stored["status"] == "active"
    assert stored["workflow_state"]["node_id"] == "start"
    assert stored["workflow_state"]["transition_count"] == 0


def test_legacy_validation_does_not_require_the_v2_contract() -> None:
    issues = validate_workflow_graph([{"id": "start"}], [], schema_version=1)
    assert [issue.code for issue in issues] == ["legacy_workflow"]
    assert issues[0].severity == "warning"


def test_legacy_unversioned_release_keeps_turn_by_turn_semantics(
    client: TestClient, engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    suffix = uuid4().hex
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as db:
        agent = db.get(Agent, AGENT)
        assert agent is not None
        workflow = AgentWorkflow(
            id=f"wf_legacy_{suffix}",
            workspace_id=DEMO_WORKSPACE_ID,
            agent_id=AGENT,
            schema_version=1,
            nodes=[
                {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
                {
                    "id": "collect",
                    "kind": "agent",
                    "title": "Collect",
                    "config": {
                        "instructions": "Ask for the date.",
                        "completion": {
                            "type": "caller_text",
                            "operator": "contains",
                            "value": "Friday",
                        },
                    },
                },
                {
                    "id": "confirm",
                    "kind": "agent",
                    "title": "Confirm",
                    "config": {"instructions": "Read it back."},
                },
                {"id": "close", "kind": "end", "title": "Close", "config": {}},
            ],
            edges=[
                {"id": "e1", "from": "start", "to": "collect"},
                {"id": "e2", "from": "collect", "to": "confirm"},
                {"id": "e3", "from": "confirm", "to": "close"},
            ],
        )
        db.add(workflow)
        db.commit()
        snapshot = capture_config(db, agent)
        release = AgentRelease(
            id=f"rel_legacy_{suffix}",
            workspace_id=DEMO_WORKSPACE_ID,
            agent_id=AGENT,
            label="Legacy",
            digest="0" * 64,
            snapshot=snapshot,
            created_by="usr_inni",
        )
        db.add(release)
        db.commit()
        release_id = release.id

    monkeypatch.setattr(
        "app.runtime._post_completion",
        lambda payload, *_: {"content": "Legacy reply."},
    )
    response = client.post(
        f"{BASE}/runtime/sessions",
        json={
            "agent_id": AGENT,
            "channel": "Web",
            "user_name": "Legacy Caller",
            "preview": True,
            "release_id": release_id,
        },
    )
    assert response.status_code == 201, response.text
    session_id = response.json()["id"]
    first = _message(client, session_id, "hello")
    assert first.status_code == 200, first.text
    assert first.json()["workflow_state"]["node_id"] == "confirm"
    assert "schema_version" not in first.json()["workflow_state"]
    second = _message(client, session_id, "hello again")
    assert second.status_code == 200, second.text
    assert second.json()["session_status"] == "ended"
    assert second.json()["workflow_state"]["node_id"] == "close"


def test_session_transition_bound_spans_turns(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    nodes = [
        {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
        {"id": "a", "kind": "logic", "title": "A", "config": {}},
        {"id": "b", "kind": "logic", "title": "B", "config": {}},
    ]
    edges = [
        {"id": "e1", "from": "start", "to": "a"},
        {"id": "e2", "from": "a", "to": "b"},
        {"id": "e3", "from": "b", "to": "a"},
    ]
    _save(client, nodes, edges)
    monkeypatch.setattr(
        "app.runtime._post_completion",
        lambda payload, *_: {"content": "Looping."},
    )
    session = _create_session(client)
    body: dict[str, Any] = {}
    for _ in range(8):
        response = _message(client, session["id"], "hello")
        assert response.status_code == 200, response.text
        body = response.json()
    state = body["workflow_state"]
    assert state["limit_reached"] == "session_transition_limit"
    assert state["transition_count"] == 200
    assert "200 workflow transitions" in state["limit_detail"]
    assert len(state["transitions"]) <= 50


def test_workflow_writes_require_admin(client: TestClient) -> None:
    login = client.post(
        f"{BASE}/auth/login",
        json={"email": "viewer@oneonelabs.dev", "password": "Test-Password-123"},
    )
    assert login.status_code == 200, login.text
    read = client.get(f"{BASE}/agents/{AGENT}/workflow")
    assert read.status_code == 200
    write = client.put(
        f"{BASE}/agents/{AGENT}/workflow",
        json={
            "nodes": [
                {"id": "start", "kind": "trigger", "title": "Start", "config": {}}
            ],
            "edges": [],
        },
    )
    assert write.status_code == 403
