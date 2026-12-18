"""Exercise saved routing assertions through their interactive HTTP endpoint."""

from copy import deepcopy

import pytest
from sqlmodel import Session, select

from app.core.db import TenantSession
from app.models import Agent, WorkflowRoutingTest
from app.publication import AgentRelease
from app.seed import DEMO_WORKSPACE_ID
from app.workflow_routing_tests import check_assertion
from app.workflow_simulation import SimulationResult
from tests.conftest import ACME_WORKSPACE_ID
from tests.test_developer_api import bearer, create_key
from tests.test_workflow_simulation import (
    AGENT,
    API,
    DRAFT,
    WORKFLOW,
    _booking,
    _graph,
    _save,
    _state,
)

TESTS = f"{WORKFLOW}/routing-tests"
RELEASE = "rel_saved_routing_test"


def _payload(**overrides):
    return {
        "name": "Booking succeeds",
        "turns": [
            _booking(
                {
                    "tool": "calendar_fixture",
                    "status": "success",
                    "result": {"slots.count": 2, "unused": "private fixture"},
                }
            )
        ],
        "expected_transitions": [
            {"turn": 1, "edge_id": edge_id, "from_node_id": start, "to_node_id": end}
            for edge_id, start, end in (
                ("start-intent", "start", "intent"),
                ("book-first", "intent", "booking"),
                ("booking-success", "booking", "success"),
            )
        ],
        "expected_end_node_id": "success",
        **overrides,
    }


def _create(client, **overrides):
    response = client.post(TESTS, json=_payload(**overrides))
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def test_persists_assertion_and_detects_first_changed_edge(client, engine, monkeypatch):
    nodes, edges = _graph()
    saved = _save(client, nodes, edges)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add(
            AgentRelease(
                id=RELEASE,
                agent_id=AGENT,
                label="synthetic",
                digest="a" * 64,
                snapshot={"workflow": saved},
                created_by="usr_inni",
            )
        )
        session.commit()

    def forbidden(*args, **kwargs):
        pytest.fail("Routing test must not call a runtime provider or external service")

    monkeypatch.setattr("app.runtime._post_completion", forbidden)
    monkeypatch.setattr("socket.create_connection", forbidden)
    case = _create(client)
    listed = client.get(TESTS)
    assert listed.headers["cache-control"] == "no-store"
    assert listed.json() == [case]
    assert set(case) == {"id", "name", "created_at"}
    assert "private fixture" not in listed.text
    path = f"{TESTS}/{case['id']}/run"
    published = {"kind": "published_release", "release_id": RELEASE}
    before = _state(engine)
    original = client.post(path, json={"source": published})
    assert original.status_code == 200, original.text
    assert "private fixture" not in original.text
    assert original.json()["passed"] is True
    assert original.json()["simulation"]["release_id"] == RELEASE
    assert original.json()["first_divergence"] is None
    assert _state(engine) == before

    edited = deepcopy(edges)
    next(edge for edge in edited if edge["id"] == "book-early")["priority"] = 0
    _save(client, nodes, edited)
    before = _state(engine)
    run = client.post(path, json={"source": DRAFT}).json()
    assert run["passed"] is False
    assert run["first_divergence"] == {
        "edge_index": 1,
        "expected_edge_id": "book-first",
        "actual_edge_id": "book-early",
        "expected_end_node_id": "success",
        "actual_end_node_id": "success",
        "expected_transition": _payload()["expected_transitions"][1],
        "actual_transition": {
            **_payload()["expected_transitions"][1],
            "edge_id": "book-early",
        },
    }
    assert client.post(path, json={"source": published}).json() == original.json()
    assert _state(engine) == before

    # The editor can retarget an edge without changing its ID. Detect this
    # even if the unchanged edge IDs still converge on the same final node.
    moved = deepcopy(edges)
    old_booking = next(node for node in nodes if node["id"] == "booking")
    nodes = [*nodes, {**old_booking, "id": "new-booking"}]
    next(edge for edge in moved if edge["id"] == "book-first")["to"] = "new-booking"
    next(edge for edge in moved if edge["id"] == "booking-success")["from"] = "new-booking"
    _save(client, nodes, moved)
    rewired = client.post(path, json={"source": DRAFT}).json()
    assert rewired["passed"] is False
    assert [t["edge_id"] for t in rewired["simulation"]["transitions"]] == [
        t["edge_id"] for t in _payload()["expected_transitions"]
    ]
    divergence = rewired["first_divergence"]
    assert divergence["edge_index"] == 1
    assert divergence["expected_edge_id"] == divergence["actual_edge_id"] == "book-first"
    assert divergence["expected_end_node_id"] == divergence["actual_end_node_id"] == "success"
    assert divergence["expected_transition"]["to_node_id"] == "booking"
    assert divergence["actual_transition"]["to_node_id"] == "new-booking"

    removed = client.delete(f"{TESTS}/{case['id']}")
    assert removed.status_code == 204
    assert removed.headers["cache-control"] == "no-store"
    assert client.get(TESTS).json() == []
    assert client.post(path, json={"source": DRAFT}).status_code == 404


def test_saved_terminal_expectation_detects_end_vs_waiting_on_the_same_route(
    client, engine, monkeypatch
):
    nodes, edges = _graph()
    saved = _save(client, nodes, edges)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add(
            AgentRelease(
                id=RELEASE,
                agent_id=AGENT,
                label="fictional pinned End",
                digest="a" * 64,
                snapshot={"workflow": saved},
                created_by="usr_inni",
            )
        )
        session.commit()

    def forbidden(*args, **kwargs):
        pytest.fail("A terminal outcome assertion must not call a live service")

    monkeypatch.setattr("app.runtime._post_completion", forbidden)
    monkeypatch.setattr("socket.create_connection", forbidden)
    legacy = _create(client)
    ends = _create(client, name="Require End", expected_terminal_status="end_reached")
    waits = _create(client, name="Require waiting", expected_terminal_status="input_exhausted")
    assert ends["expected_terminal_status"] == "end_reached"
    assert waits["expected_terminal_status"] == "input_exhausted"
    assert "expected_terminal_status" not in legacy
    assert {case["id"]: case for case in client.get(TESTS).json()} == {
        case["id"]: case for case in (legacy, ends, waits)
    }
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.get(WorkflowRoutingTest, legacy["id"]).expected_transitions == (
            _payload()["expected_transitions"]
        )
        assert session.get(WorkflowRoutingTest, ends["id"]).expected_transitions == {
            "expected_transitions": _payload()["expected_transitions"],
            "expected_terminal_status": "end_reached",
        }

    exported = client.get(f"{API}/data/export")
    assert exported.status_code == 200, exported.text
    exported_cases = {case["id"]: case for case in exported.json()["workflow_routing_tests"]}
    assert "expected_terminal_status" not in exported_cases[legacy["id"]]
    assert exported_cases[ends["id"]]["expected_terminal_status"] == "end_reached"
    for case in exported_cases.values():
        assert case["expected_transitions"] == _payload()["expected_transitions"]

    def run(case, source):
        response = client.post(f"{TESTS}/{case['id']}/run", json={"source": source})
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert "private fixture" not in response.text
        return response.json()

    published = {"kind": "published_release", "release_id": RELEASE}
    release_run = run(ends, published)
    assert release_run["passed"] is True
    assert release_run["first_divergence"] is None
    assert "terminal_mismatch" not in release_run
    assert release_run["simulation"]["status"] == "end_reached"
    assert release_run["simulation"]["release_id"] == RELEASE

    # The last step keeps its ID and incoming route but it now waits for input.
    waiting_nodes = [
        {**node, "kind": "agent", "config": {}} if node["id"] == "success" else node
        for node in nodes
    ]
    _save(client, waiting_nodes, edges)
    before = _state(engine)
    changed = run(ends, DRAFT)
    assert changed["passed"] is False
    assert changed["first_divergence"] is None
    assert changed["terminal_mismatch"] == {
        "expected": "end_reached",
        "actual": "input_exhausted",
    }
    assert changed["simulation"]["transitions"] == release_run["simulation"]["transitions"]
    assert changed["simulation"]["final_node_id"] == release_run["simulation"]["final_node_id"]
    assert changed["simulation"]["workflow_digest"] != release_run["simulation"]["workflow_digest"]
    assert run(waits, DRAFT)["passed"] is True
    assert run(legacy, DRAFT)["passed"] is True
    assert run(waits, published)["terminal_mismatch"] == {
        "expected": "input_exhausted",
        "actual": "end_reached",
    }
    assert run(ends, published) == release_run
    assert _state(engine) == before

    # A branch change still reports the first changed edge ahead of the outcome.
    edited = deepcopy(edges)
    next(edge for edge in edited if edge["id"] == "book-early")["priority"] = 0
    _save(client, waiting_nodes, edited)
    branch_mismatch = run(ends, DRAFT)
    assert branch_mismatch["first_divergence"]["edge_index"] == 1
    assert branch_mismatch["first_divergence"]["actual_edge_id"] == "book-early"
    assert "terminal_mismatch" not in branch_mismatch


@pytest.mark.parametrize("invalid", ["transition_limit", "private-invalid-status", {}])
def test_invalid_expected_terminal_status_is_not_saved_or_echoed(client, invalid):
    response = client.post(TESTS, json=_payload(expected_terminal_status=invalid))
    assert response.status_code == 422, response.text
    assert response.json() == {"detail": "Invalid workflow simulation input"}
    assert client.get(TESTS).json() == []


def test_scope_and_interactive_admin_only(client, viewer_client, engine):
    case = _create(client)
    path = f"{TESTS}/{case['id']}"
    legacy = create_key(client, name="legacy-routing-tests", key_type="role", role="admin")
    for actor, headers in ((viewer_client, None), (client, bearer(legacy["secret"]))):
        assert actor.get(TESTS, headers=headers).status_code == 403
        assert actor.post(TESTS, json=_payload(), headers=headers).status_code == 403
        assert actor.post(f"{path}/run", json={"source": DRAFT}, headers=headers).status_code == 403
        assert actor.delete(path, headers=headers).status_code == 403

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add(Agent(id="different-agent", name="Different synthetic agent"))
        session.commit()
    different = TESTS.replace(AGENT, "different-agent")
    assert client.get(different).json() == []
    assert client.delete(f"{different}/{case['id']}").status_code == 404
    assert (
        client.post(
            f"{different}/{case['id']}/run",
            json={"source": DRAFT},
        ).status_code
        == 404
    )
    switched = client.post(f"{API}/auth/workspace", json={"workspace_id": ACME_WORKSPACE_ID})
    assert switched.status_code == 200
    assert client.get(TESTS).status_code == 404
    assert client.delete(path).status_code == 404


def test_invalid_payload_is_redacted_and_agent_deletion_removes_assertions(client, engine):
    invalid = client.post(TESTS, json=_payload(turns=[{"caller_text": "private\u0000caller"}]))
    assert invalid.status_code == 422, invalid.text
    assert "private" not in invalid.text
    assert client.get(TESTS).json() == []
    _create(client)
    response = client.delete(f"{API}/agents/{AGENT}")
    assert response.status_code in (200, 204), response.text
    with Session(engine) as session:
        assert session.exec(select(WorkflowRoutingTest)).all() == []


def test_terminal_only_mismatch_and_transition_limit():
    result = SimulationResult(
        source="saved_draft",
        release_id=None,
        workflow_digest="a" * 64,
        status="input_exhausted",
        limit_reason=None,
        final_node_id="actual",
        turns=[],
        transitions=[],
    )
    final_only = check_assertion([], "unexpected", result)
    assert not final_only.passed
    assert final_only.first_divergence is not None
    assert final_only.first_divergence.edge_index is None
    assert final_only.first_divergence.actual_end_node_id == "actual"
    incomplete = check_assertion(
        [], "actual", result.model_copy(update={"status": "transition_limit"}),
        expected_terminal_status="end_reached",
    )
    assert not incomplete.passed
    assert incomplete.first_divergence is None
    assert incomplete.terminal_mismatch is None
