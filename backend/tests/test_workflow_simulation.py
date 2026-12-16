"""HTTP and evaluator regressions for routing-only workflow simulation."""

import asyncio
import json
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.auth import SESSION_COOKIE
from app.core.db import TenantSession
from app.models import (
    Agent,
    AgentWorkflow,
    AutomationEvent,
    Call,
    CallRecording,
    Conversation,
    RuntimeSession,
    ToolCall,
)
from app.publication import AgentPublication, AgentRelease
from app.seed import DEMO_WORKSPACE_ID
from app.workflow_engine import initial_state, prepare_turn
from app.workflow_simulation import MAX_SIMULATION_BODY
from tests.conftest import ACME_WORKSPACE_ID
from tests.test_developer_api import bearer, create_key

API = "/api/v1"
AGENT = "hotel-reservation-agent"
WORKFLOW = f"{API}/agents/{AGENT}/workflow"
SIMULATE = f"{WORKFLOW}/simulate"
DRAFT = {"kind": "saved_draft"}
STATE_MODELS = (
    AgentWorkflow,
    AgentRelease,
    AgentPublication,
    AutomationEvent,
    Call,
    CallRecording,
    Conversation,
    RuntimeSession,
    ToolCall,
)


def _text(value: str) -> dict:
    return {"type": "caller_text", "operator": "contains", "value": value}


def _tool(name: str, status: str, **checks) -> dict:
    return {"type": "tool_result", "tool": name, "status": status, **checks}


def _graph() -> tuple[list[dict], list[dict]]:
    nodes = [
        {"id": "start", "kind": "trigger", "title": "private-node-title"},
        {"id": "intent", "kind": "logic"},
        {"id": "booking", "kind": "tool", "config": {"tool": "calendar_fixture"}},
        {"id": "billing", "kind": "tool", "config": {"tool": "invoice_fixture"}},
        {"id": "success", "kind": "end", "config": {"message": "private-saved-instructions"}},
        {"id": "failed", "kind": "end"},
        {"id": "fallback", "kind": "end"},
    ]
    edges = [
        {"id": "start-intent", "from": "start", "to": "intent"},
        {"id": "intent-fallback", "from": "intent", "to": "fallback", "priority": 1},
        # Both conditioned edges share endpoints; the observed edge ID is not inferred.
        {
            "id": "book-early",
            "from": "intent",
            "to": "booking",
            "priority": 3,
            "condition": _text("private-booking-trigger"),
        },
        {
            "id": "book-first",
            "from": "intent",
            "to": "booking",
            "priority": 1,
            "condition": _text("private-booking-trigger"),
        },
        {"id": "billing-choice", "from": "intent", "to": "billing", "condition": _text("invoice")},
        {
            "id": "booking-success",
            "from": "booking",
            "to": "success",
            "condition": _tool(
                "calendar_fixture", "success", field="slots.count", operator="greater_than", value=0
            ),
        },
        {
            "id": "booking-failed",
            "from": "booking",
            "to": "failed",
            "condition": _tool("calendar_fixture", "error"),
        },
        {"id": "booking-default", "from": "booking", "to": "fallback", "priority": 10},
        {"id": "billing-done", "from": "billing", "to": "success"},
    ]
    return nodes, edges


def _save(client: TestClient, nodes: list[dict], edges: list[dict]) -> dict:
    response = client.put(WORKFLOW, json={"nodes": nodes, "edges": edges})
    assert response.status_code == 200, response.text
    return response.json()


def _run(client: TestClient, *turns: dict, source: dict | None = None, headers=None):
    return client.post(
        SIMULATE,
        json={"source": DRAFT if source is None else source, "turns": turns},
        headers=headers,
    )


def _booking(*events: dict) -> dict:
    return {"caller_text": "synthetic private-booking-trigger", "tool_outcomes": events}


def _state(engine) -> dict:
    with Session(engine) as session:
        return {
            model.__name__: {
                str(getattr(row, "id", None) or row.agent_id): row.model_dump(mode="json")
                for row in session.exec(select(model))
            }
            for model in STATE_MODELS
        }


def _edge_ids(body: dict) -> list[str]:
    return [transition["edge_id"] for transition in body["transitions"]]


def test_saved_draft_is_deterministic_exact_and_read_only(client, engine, monkeypatch):
    saved = _save(client, *_graph())
    before = _state(engine)

    def forbidden(*args, **kwargs):
        pytest.fail("Simulation must not call a runtime provider or external service")

    monkeypatch.setattr("app.runtime._post_completion", forbidden)
    monkeypatch.setattr("socket.create_connection", forbidden)
    turn = _booking(
        {
            "tool": "calendar_fixture",
            "status": "success",
            "result": {"slots.count": 2, "unused": "private-fixture-value"},
        },
    )
    response = _run(client, turn)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    result = response.json()
    assert _run(client, turn).json() == result
    assert result["source"] == "saved_draft"
    assert len(result["workflow_digest"]) == 64
    assert result["status"] == "end_reached"
    assert result["final_node_id"] == "success"
    assert _edge_ids(result) == ["start-intent", "book-first", "booking-success"]
    assert result["transitions"][-1]["required_tool_status"] == "success"
    assert result["turns"][0]["active_node_id"] == "booking"
    assert _state(engine) == before
    for sentinel in (
        "private-saved-instructions",
        "private-node-title",
        "private-booking-trigger",
        "private-fixture-value",
        "slots.count",
        "calendar_fixture",
    ):
        assert sentinel not in response.text

    # Runtime evidence remains unchanged when no simulation observer is installed.
    workflow = AgentWorkflow(**saved)
    prepared = prepare_turn(workflow, initial_state(workflow), turn["caller_text"])
    assert "edge_id" not in prepared.state["last_transition"]


def test_current_turn_tool_rules_fail_fallback_and_last_outcome(client):
    nodes, edges = _graph()
    _save(client, nodes, edges)
    sequential = _run(
        client,
        _booking({"tool": "invoice_fixture", "status": "success", "result": None}),
        _booking(),
        _booking({"tool": "calendar_fixture", "status": "error"}),
        {"caller_text": "must not be processed after end"},
    ).json()
    assert _edge_ids(sequential) == ["start-intent", "book-first", "booking-failed"]
    assert sequential["transitions"][-1]["required_tool_status"] == "error"
    assert [t["waiting_reason"] for t in sequential["turns"][:2]] == [
        "completion_not_satisfied",
        "completion_not_satisfied",
    ]
    assert len(sequential["turns"]) == 3
    assert sequential["final_node_id"] == "failed"

    _save(client, nodes, [e for e in edges if e["id"] != "booking-failed"])
    missing = _run(client, _booking({"tool": "calendar_fixture", "status": "error"})).json()
    assert missing["status"] == "input_exhausted"
    assert missing["final_node_id"] == "booking"
    assert not any(edge["edge_id"] == "booking-default" for edge in missing["transitions"])

    # A string does not satisfy a numeric condition, but successful completion
    # still permits the graph's ordinary fallback.
    mismatch = _run(
        client,
        _booking({"tool": "calendar_fixture", "status": "success", "result": {"slots.count": "2"}}),
    ).json()
    assert _edge_ids(mismatch)[-1] == "booking-default"
    assert mismatch["transitions"][-1]["reason"] == "default"

    last = _run(
        client,
        _booking(
            {"tool": "calendar_fixture", "status": "success", "result": {"slots.count": 4}},
            {"tool": "calendar_fixture", "status": "error"},
        ),
    ).json()
    assert last["final_node_id"] == "booking"
    assert last["turns"][-1]["waiting_reason"] == "completion_not_satisfied"


def test_release_is_explicit_and_draft_changes_do_not_replace_it(client, engine):
    nodes, edges = _graph()
    saved = _save(client, nodes, edges)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add(
            AgentRelease(
                id="rel_0123456789abcdef0123456789abcdef",
                agent_id=AGENT,
                label="synthetic",
                digest="a" * 64,
                snapshot={"workflow": saved, "agent": {"payload": "private-frozen-agent"}},
                created_by="usr_inni",
            )
        )
        session.commit()
    published = {"kind": "published_release", "release_id": "rel_0123456789abcdef0123456789abcdef"}
    before = _run(client, {"caller_text": "unmatched"}, source=published)
    assert before.status_code == 200, before.text
    assert before.json()["final_node_id"] == "fallback"
    assert before.json()["release_id"] == "rel_0123456789abcdef0123456789abcdef"
    assert "private-frozen-agent" not in before.text
    same = _run(client, {"caller_text": "unmatched"}).json()
    assert same["workflow_digest"] == before.json()["workflow_digest"]

    changed = deepcopy(edges)
    next(e for e in changed if e["id"] == "intent-fallback")["to"] = "failed"
    _save(client, nodes, changed)
    draft = _run(client, {"caller_text": "unmatched"}).json()
    assert draft["final_node_id"] == "failed"
    assert draft["workflow_digest"] != before.json()["workflow_digest"]
    assert _run(client, {"caller_text": "unmatched"}, source=published).json() == before.json()
    assert (
        _run(
            client,
            {"caller_text": "unmatched"},
            source={"kind": "published_release", "release_id": "missing"},
        ).status_code
        == 404
    )

    switched = client.post(f"{API}/auth/workspace", json={"workspace_id": ACME_WORKSPACE_ID})
    assert switched.status_code == 200
    denied = _run(client, {"caller_text": "unmatched"}, source=published)
    assert denied.status_code == 404
    assert "private-frozen-agent" not in denied.text


def test_interactive_admin_only_and_missing_draft_does_not_create(client, viewer_client, engine):
    legacy = create_key(client, name="legacy-simulation", key_type="role", role="admin")
    scoped = create_key(
        client,
        name="scoped-simulation",
        key_type="scoped",
        scopes=["agents:write"],
    )
    before = _state(engine)
    for actor, headers in (
        (viewer_client, None),
        (client, bearer(legacy["secret"])),
        (client, bearer(scoped["secret"])),
    ):
        assert _run(actor, _booking(), headers=headers).status_code == 403
    assert _state(engine) == before

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add(Agent(id="simulation-no-draft", name="Synthetic no workflow"))
        session.commit()
    before = _state(engine)
    response = client.post(
        f"{API}/agents/simulation-no-draft/workflow/simulate",
        json={"source": DRAFT, "turns": [{"caller_text": "synthetic"}]},
    )
    assert response.status_code == 404
    assert _state(engine) == before


@pytest.mark.parametrize(
    "payload",
    [
        {"turns": [{"caller_text": "synthetic"}]},
        {"source": {"kind": "published_release"}, "turns": [{"caller_text": "synthetic"}]},
        {"source": DRAFT, "turns": [{"caller_text": "x" * 501}]},
        {"source": DRAFT, "turns": [{"caller_text": "synthetic"}] * 9},
        {"source": DRAFT, "turns": [{"caller_text": "synthetic", "private-key": "private-value"}]},
        {
            "source": DRAFT,
            "turns": [
                _booking(
                    {"tool": "calendar_fixture", "status": "success", "result": {"a": 1, "a.b": 2}},
                )
            ],
        },
        {
            "source": DRAFT,
            "turns": [
                _booking(
                    *([{"tool": "calendar_fixture", "status": "error"}] * 7),
                )
            ],
        },
        {
            "source": DRAFT,
            "turns": [
                _booking(
                    {"tool": "calendar_fixture", "status": "success", "result": {"a": {"b": 2}}},
                )
            ],
        },
    ],
)
def test_invalid_payload_does_not_echo_input(client: TestClient, payload):
    response = client.post(SIMULATE, json=payload)
    assert response.status_code == 422, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": "Invalid workflow simulation input"}
    assert "private-key" not in response.text and "private-value" not in response.text


def test_body_graph_and_evaluator_fences_are_bounded(client):
    oversized = client.post(
        SIMULATE,
        content=b"x" * (MAX_SIMULATION_BODY + 1),
        headers={"Content-Type": "application/json"},
    )
    assert oversized.status_code == 413
    _save(client, *_graph())
    unknown = _run(client, _booking({"tool": "unrelated", "status": "success"}))
    assert unknown.status_code == 422
    assert "unrelated" not in unknown.text

    nodes = [{"id": "start", "kind": "trigger"}, {"id": "loop", "kind": "logic"}]
    edges = [
        {"id": "loop-first", "from": "start", "to": "loop"},
        {"id": "loop-again", "from": "loop", "to": "loop"},
    ]
    _save(client, nodes, edges)
    result = _run(client, {"caller_text": ""}, {"caller_text": ""}).json()
    assert result["status"] == "transition_limit"
    assert result["limit_reason"] == "turn_automatic_transition_limit"
    assert len(result["transitions"]) == 25
    assert len(result["turns"]) == 1

    _save(client, [{"id": f"node-{i}", "kind": "logic"} for i in range(129)], [])
    graph = _run(client, {"caller_text": "synthetic"})
    assert graph.status_code == 422
    assert graph.json() == {"detail": "The saved workflow exceeds simulation graph limits"}


def test_a_fixture_from_a_prior_turn_does_not_complete_a_later_step(client):
    nodes = [
        {"id": "start", "kind": "trigger"},
        {"id": "first", "kind": "tool", "config": {"tool": "calendar_fixture"}},
        {"id": "second", "kind": "tool", "config": {"tool": "calendar_fixture"}},
        {"id": "end", "kind": "end"},
    ]
    edges = [
        {"id": "to-first", "from": "start", "to": "first"},
        {"id": "to-second", "from": "first", "to": "second"},
        {"id": "to-end", "from": "second", "to": "end"},
    ]
    _save(client, nodes, edges)
    result = _run(
        client,
        _booking({"tool": "calendar_fixture", "status": "success"}),
        _booking(),
    ).json()
    assert _edge_ids(result) == ["to-first", "to-second"]
    assert result["final_node_id"] == "second"
    assert result["turns"][1]["waiting_reason"] == "completion_not_satisfied"


def _no_parser_or_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args, **kwargs):
        pytest.fail("Over-limit requests must stop before JSON parsing and authentication")

    monkeypatch.setattr("starlette.requests.Request.json", forbidden)
    monkeypatch.setattr("app.api.deps.resolve_token", forbidden)


def test_streamed_body_limit_without_content_length(client: TestClient, monkeypatch):
    _no_parser_or_auth(monkeypatch)
    chunks = [b"x" * MAX_SIMULATION_BODY, b"y", b"must not read"]
    received = []
    messages = []

    async def receive():
        index = len(received)
        if index >= len(chunks):
            return {"type": "http.disconnect"}
        part = chunks[index]
        received.append(len(part))
        return {"type": "http.request", "body": part, "more_body": index < len(chunks) - 1}

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": SIMULATE,
        "raw_path": SIMULATE.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/json"),
            (b"cookie", f"{SESSION_COOKIE}={client.cookies[SESSION_COOKIE]}".encode("ascii")),
        ],
        "server": ("testserver", 80),
        "client": ("testclient", 50000),
    }
    asyncio.run(client.app(scope, receive, send))
    start = next(message for message in messages if message["type"] == "http.response.start")
    assert start["status"] == 413
    assert (b"cache-control", b"no-store") in start["headers"]
    data = b"".join(m["body"] for m in messages if m["type"] == "http.response.body")
    assert json.loads(data) == {"detail": "The simulation request is too large"}
    assert received == [MAX_SIMULATION_BODY, 1]


def test_identifier_redaction_keeps_stable_joinable_trace(client: TestClient):
    opaque_id = "private_4155550111"
    _save(
        client,
        [{"id": "start", "kind": "trigger"}, {"id": opaque_id, "kind": "end"}],
        [{"id": "unsafe_edge_4155550111", "from": "start", "to": opaque_id}],
    )
    results = [_run(client, {"caller_text": ""}) for _ in range(2)]
    assert all(result.status_code == 200 for result in results)
    assert all("4155550111" not in result.text for result in results)
    first, second = (result.json() for result in results)
    assert first == second
    assert first["final_node_id"].startswith("opaque:")
    transition = first["transitions"][0]
    assert transition["edge_id"].startswith("opaque:")
    assert transition["to_node_id"] == first["final_node_id"]


def test_agent_end_guidance_preview_does_not_duplicate_real_transition(client):
    _save(
        client,
        [
            {"id": "start", "kind": "trigger"},
            {"id": "agent", "kind": "agent", "config": {"instructions": "private prompt"}},
            {"id": "end", "kind": "end", "config": {"message": "private closing"}},
        ],
        [
            {"id": "to-agent", "from": "start", "to": "agent"},
            {"id": "to-end", "from": "agent", "to": "end"},
        ],
    )
    response = _run(client, {"caller_text": "synthetic"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "end_reached"
    assert _edge_ids(result) == ["to-agent", "to-end"]
    assert "private prompt" not in response.text and "private closing" not in response.text


def test_slow_body_times_out_before_json_and_auth(client: TestClient, monkeypatch):
    _no_parser_or_auth(monkeypatch)
    monkeypatch.setattr("app.api.routes.workflow_simulations._READ_TIMEOUT_SECONDS", 0.02)
    messages = []
    started = False

    async def receive():
        nonlocal started
        if not started:
            started = True
            return {"type": "http.request", "body": b"private-incomplete", "more_body": True}
        await asyncio.Event().wait()

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": SIMULATE,
        "raw_path": SIMULATE.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/json"),
            (b"cookie", f"{SESSION_COOKIE}={client.cookies[SESSION_COOKIE]}".encode("ascii")),
        ],
        "server": ("testserver", 80),
        "client": ("testclient", 50000),
    }

    async def run():
        await asyncio.wait_for(client.app(scope, receive, send), timeout=2)

    asyncio.run(run())
    start = next(message for message in messages if message["type"] == "http.response.start")
    assert start["status"] == 408
    assert (b"cache-control", b"no-store") in start["headers"]
    data = b"".join(m["body"] for m in messages if m["type"] == "http.response.body")
    assert json.loads(data) == {"detail": "The simulation request took too long"}
    assert b"private-incomplete" not in data


@pytest.mark.parametrize(
    "invalid", ["missing_tool", "invalid_end_edge", "mismatched_tool", "overlong_tool"]
)
def test_saved_nonexecutable_v2_draft_fails_safely(client: TestClient, engine, invalid: str):
    nodes = [
        {"id": "start", "kind": "trigger", "title": "private-title"},
        {"id": "tool", "kind": "tool", "config": {"description": "private-config"}},
        {"id": "end", "kind": "end"},
    ]
    edges = [
        {"id": "to-tool", "from": "start", "to": "tool"},
        {"id": "to-end", "from": "tool", "to": "end"},
    ]
    if invalid != "missing_tool":
        nodes[1]["config"]["tool"] = "calendar_fixture"
    if invalid == "overlong_tool":
        nodes[1]["config"]["tool"] = "private_overlong_tool_" * 5
    if invalid == "invalid_end_edge":
        edges.append({"id": "end-outgoing", "from": "end", "to": "tool"})
    if invalid == "mismatched_tool":
        nodes[1]["config"]["completion"] = _tool("private_other_tool", "success")

    saved = _save(client, nodes, edges)
    assert any(issue["severity"] == "error" for issue in saved["validation_issues"])
    before = _state(engine)
    result = _run(client, {"caller_text": "private-synthetic-text"})
    assert result.status_code == 422
    assert result.headers["cache-control"] == "no-store"
    assert result.json() == {"detail": "The saved workflow has invalid routing data"}
    assert "private-" not in result.text and "private_" not in result.text
    assert _state(engine) == before
