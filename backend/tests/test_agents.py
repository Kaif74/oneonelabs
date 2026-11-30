from fastapi.testclient import TestClient


def test_root_and_health(client: TestClient) -> None:
    root = client.get("/")
    assert root.status_code == 200
    assert root.json()["service"] == "OneOne Labs API"

    health = client.get("/healthz")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert body["database"] == "ok"


def test_list_agents(client: TestClient) -> None:
    response = client.get("/api/v1/agents")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 4
    assert body["limit"] == 50
    assert [item["id"] for item in body["items"]][0] == "hotel-reservation-agent"
    assert body["items"][0]["metrics"]["conversations"] == 128


def test_agent_directory_returns_only_switcher_fields(client: TestClient) -> None:
    response = client.get("/api/v1/agents/directory/entries", params={"limit": 2})
    assert response.status_code == 200
    entries = response.json()
    assert len(entries) == 2
    assert entries[0]["id"] == "hotel-reservation-agent"
    assert set(entries[0]) == {"id", "name", "initials", "color", "status"}


def test_filter_and_search_agents(client: TestClient) -> None:
    drafts = client.get("/api/v1/agents", params={"status": "draft"}).json()
    assert drafts["total"] == 1
    assert drafts["items"][0]["id"] == "support-triage-agent"

    search = client.get("/api/v1/agents", params={"q": "book"}).json()
    assert search["total"] == 2
    assert {item["id"] for item in search["items"]} == {
        "hotel-reservation-agent",
        "lead-qualification-agent",
    }

    paged = client.get("/api/v1/agents", params={"limit": 2, "offset": 2}).json()
    assert paged["total"] == 4
    assert len(paged["items"]) == 2


def test_get_missing_agent(client: TestClient) -> None:
    response = client.get("/api/v1/agents/does-not-exist")
    assert response.status_code == 404
    assert "not found" in response.json()["detail"]


def test_create_update_and_delete_agent(client: TestClient) -> None:
    created = client.post(
        "/api/v1/agents",
        json={
            "name": "Billing Support Agent",
            "description": "Handles invoices and refunds.",
            "system_prompt": "You are a billing specialist.",
            "tags": ["billing"],
        },
    )
    assert created.status_code == 201
    body = created.json()
    assert body["id"].startswith("billing-support-agent-")
    assert body["initials"] == "BA"
    assert body["status"] == "draft"
    assert body["setup"]["prompt"] is True
    assert body["metrics"]["conversations"] == 0

    conflict = client.post(
        "/api/v1/agents",
        json={"name": "Billing Support Agent", "id": body["id"]},
    )
    assert conflict.status_code == 409

    updated = client.patch(
        f"/api/v1/agents/{body['id']}",
        json={"status": "active", "voice_id": "aura-2-asteria-en"},
    )
    assert updated.status_code == 200
    assert updated.json()["status"] == "active"
    assert updated.json()["voice_name"] == "Asteria"

    invalid_voice = client.patch(
        f"/api/v1/agents/{body['id']}",
        json={"voice_id": "not-a-voice"},
    )
    assert invalid_voice.status_code == 400

    deleted = client.delete(f"/api/v1/agents/{body['id']}")
    assert deleted.status_code == 204
    assert client.get(f"/api/v1/agents/{body['id']}").status_code == 404


def test_explicit_id_validation(client: TestClient) -> None:
    invalid = client.post(
        "/api/v1/agents",
        json={"name": "Bad Id", "id": "Not A Slug"},
    )
    assert invalid.status_code == 422

    created = client.post(
        "/api/v1/agents",
        json={"name": "Custom Agent", "id": "custom-agent"},
    )
    assert created.status_code == 201
    assert created.json()["id"] == "custom-agent"


def test_legacy_voice_can_be_saved_without_a_catalog(client: TestClient) -> None:
    path = "/api/v1/agents/hotel-reservation-agent"
    agent = client.get(path).json()
    assert agent["voice_id"] == "aria"
    updated = client.patch(path, json={"voice_id": agent["voice_id"], "description": "Updated"})
    assert updated.status_code == 200, updated.text
    assert updated.json()["voice_name"] == agent["voice_name"]


def test_duplicate_agent_resets_metrics(client: TestClient) -> None:
    response = client.post(
        "/api/v1/agents/hotel-reservation-agent/duplicate",
        json={},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["id"].startswith("hotel-reservation-agent-copy-")
    assert body["status"] == "draft"
    assert body["metrics"]["conversations"] == 0
    assert body["setup"]["test"] is False
    assert body["name"] == "Hotel Reservation Agent Copy"

    deleted = client.delete(f"/api/v1/agents/{body['id']}")
    assert deleted.status_code == 204
    assert client.get(f"/api/v1/agents/{body['id']}").status_code == 404


def test_agent_workflow_is_created_on_first_read(client: TestClient) -> None:
    response = client.get("/api/v1/agents/hotel-reservation-agent/workflow")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"].startswith("wf_")
    assert body["agent_id"] == "hotel-reservation-agent"
    assert body["nodes"] == []
    assert body["edges"] == []

    updated = client.put(
        "/api/v1/agents/hotel-reservation-agent/workflow",
        json={
            "nodes": [
                {"id": "start", "kind": "trigger", "title": "Start", "config": {}}
            ],
            "edges": [],
        },
    )
    assert updated.status_code == 200
    assert updated.json()["nodes"][0]["id"] == "start"
    assert updated.json()["schema_version"] == 2


def test_delete_agent_cascades_conversations(client: TestClient) -> None:
    blocked = client.delete("/api/v1/agents/appointment-reminder-agent")
    assert blocked.status_code == 409
    assert "campaign" in blocked.json()["detail"].lower()

    assert client.delete("/api/v1/campaigns/camp_04").status_code == 204
    deleted = client.delete("/api/v1/agents/appointment-reminder-agent")
    assert deleted.status_code == 204
    assert client.get("/api/v1/conversations/conv_4c5d6").status_code == 404
    assert client.get("/api/v1/agents/appointment-reminder-agent").status_code == 404
