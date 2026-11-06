from fastapi.testclient import TestClient


def test_guardrail_lifecycle(client: TestClient) -> None:
    created = client.post(
        "/api/v1/guardrails",
        json={
            "agent_id": "hotel-reservation-agent",
            "name": "Block refund promises",
            "kind": "blocklist",
            "action": "block",
            "config": {"terms": ["refund"]},
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["id"].startswith("grd_")
    assert body["agent_id"] == "hotel-reservation-agent"

    updated = client.patch(
        f"/api/v1/guardrails/{body['id']}",
        json={"enabled": False},
    )
    assert updated.status_code == 200
    assert updated.json()["enabled"] is False

    deleted = client.delete(f"/api/v1/guardrails/{body['id']}")
    assert deleted.status_code == 204


def test_guardrail_requires_existing_agent(client: TestClient) -> None:
    response = client.post(
        "/api/v1/guardrails",
        json={"agent_id": "missing-agent", "name": "Orphan"},
    )
    assert response.status_code == 404


def test_procedure_lifecycle(client: TestClient) -> None:
    created = client.post(
        "/api/v1/procedures",
        json={
            "agent_id": "hotel-reservation-agent",
            "name": "Verify booking",
            "description": "Confirm dates before quoting a rate.",
            "trigger": "guest asks for availability",
            "steps": ["Ask for dates", "Check inventory"],
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["id"].startswith("prc_")
    assert body["steps"] == ["Ask for dates", "Check inventory"]

    updated = client.patch(
        f"/api/v1/procedures/{body['id']}",
        json={"position": 2},
    )
    assert updated.status_code == 200
    assert updated.json()["position"] == 2

    deleted = client.delete(f"/api/v1/procedures/{body['id']}")
    assert deleted.status_code == 204


def test_procedure_requires_existing_agent(client: TestClient) -> None:
    response = client.post(
        "/api/v1/procedures",
        json={"agent_id": "missing-agent", "name": "Orphan"},
    )
    assert response.status_code == 404
