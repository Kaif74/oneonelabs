"""A stale graph replacement never writes any part of the draft."""

from sqlmodel import select

from app.core.db import TenantSession
from app.models import Agent, AgentWorkflow
from app.publication import capture_config
from app.seed import DEMO_WORKSPACE_ID
from tests.conftest import ACME_WORKSPACE_ID

BASE = "/api/v1"
GRAPH = {
    "schema_version": 2,
    "nodes": [
        {"id": "a", "kind": "trigger", "title": "First", "x": 0, "y": 0},
        {"id": "b", "kind": "end", "title": "Second", "x": 330, "y": 0},
    ],
    "edges": [{"id": "a-b", "from": "a", "to": "b", "priority": 0}],
}


def _path(client):
    response = client.post(f"{BASE}/agents", json={"name": "Synthetic Revision Agent"})
    assert response.status_code == 201, response.text
    return f"{BASE}/agents/{response.json()['id']}/workflow"


def _changed(graph, index, title):
    nodes = [{**node} for node in graph["nodes"]]
    nodes[index]["title"] = title
    return {"nodes": nodes, "edges": graph["edges"], "schema_version": 2}


def test_distinct_node_edits_reject_old_revision_without_mutating_graph(client):
    path = _path(client)
    fresh = client.get(path)
    assert fresh.status_code == 200
    assert fresh.json()["revision"] == 1
    seed = client.put(path, json={**GRAPH, "expected_revision": 1})
    assert seed.status_code == 200, seed.text
    a = client.get(path).json()
    b = client.get(path).json()
    assert a["revision"] == b["revision"] == 2
    first = client.put(
        path, json={**_changed(a, 0, "A change"), "expected_revision": a["revision"]}
    )
    assert first.status_code == 200, first.text
    assert first.json()["revision"] == 3
    stale = client.put(
        path, json={**_changed(b, 1, "B change"), "expected_revision": b["revision"]}
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["code"] == "workflow_revision_conflict"
    assert client.get(path).json() == first.json()
    latest = client.get(path).json()
    reapplied = client.put(
        path, json={**_changed(latest, 1, "B change"), "expected_revision": latest["revision"]}
    )
    assert reapplied.status_code == 200, reapplied.text
    assert reapplied.json()["revision"] == 4
    assert [node["title"] for node in reapplied.json()["nodes"]] == ["A change", "B change"]
    assert reapplied.json()["edges"] == first.json()["edges"]


def test_legacy_writes_advance_revision_but_releases_do_not_capture_it(client, engine):
    path = _path(client)
    before = client.get(path).json()
    legacy = client.put(path, json=GRAPH)
    assert legacy.status_code == 200, legacy.text
    assert legacy.json()["revision"] == before["revision"] + 1
    response = client.put(path, json={**GRAPH, "expected_revision": before["revision"]})
    assert response.status_code == 409
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        agent = session.exec(select(Agent).where(Agent.id == legacy.json()["agent_id"])).one()
        snapshot = capture_config(session, agent)
    assert "revision" not in snapshot["workflow"]
    assert snapshot["workflow"]["nodes"] == legacy.json()["nodes"]
    assert snapshot["workflow"]["edges"] == legacy.json()["edges"]


def test_revision_is_not_a_permission_or_a_bypass(client, viewer_client):
    path = _path(client)
    initial = client.get(path).json()
    protected = {**GRAPH, "expected_revision": initial["revision"]}
    assert viewer_client.put(path, json=protected).status_code == 403
    assert client.put(path, json={**protected, "expected_revision": 0}).status_code == 422
    switched = client.post(f"{BASE}/auth/workspace", json={"workspace_id": ACME_WORKSPACE_ID})
    assert switched.status_code == 200
    assert client.put(path, json=protected).status_code == 404
    restored = client.post(f"{BASE}/auth/workspace", json={"workspace_id": DEMO_WORKSPACE_ID})
    assert restored.status_code == 200
    assert client.get(path).json() == initial


def test_conditional_put_does_not_create_a_graph_that_was_never_read(client, engine):
    path = _path(client)
    response = client.put(path, json={**GRAPH, "expected_revision": 1})
    assert response.status_code == 409, response.text
    agent_id = path.split("/")[-2]
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.exec(
            select(AgentWorkflow).where(AgentWorkflow.agent_id == agent_id)
        ).first() is None
