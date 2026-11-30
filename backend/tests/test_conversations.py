from fastapi.testclient import TestClient


def test_list_conversations(client: TestClient) -> None:
    response = client.get("/api/v1/conversations")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 7
    assert len(body["items"]) == 7
    assert body["items"][0]["id"] == "conv_8f2a1"
    assert body["items"][0]["transcript"][0]["role"] == "agent"


def test_recent_conversations_excludes_preview_before_limiting(client: TestClient) -> None:
    agent_id = "hotel-reservation-agent"
    for slug, tags, date in [
        ("test-preview", ["preview"], "2099-12-03T00:00:00Z"),
        ("test-real", ["customer preview"], "2099-12-02T00:00:00Z"),
    ]:
        response = client.post(
            "/api/v1/conversations",
            json={"id": slug, "agent_id": agent_id, "tags": tags, "started_at": date},
        )
        assert response.status_code == 201

    response = client.get(
        "/api/v1/conversations/recent/summaries", params={"agent_id": agent_id, "limit": 1}
    )
    assert response.status_code == 200
    [recent] = response.json()
    assert recent["id"] == "test-real"
    assert recent["agent_id"] == agent_id
    assert "transcript" not in recent
    assert "evaluation" not in recent


def test_filter_conversations(client: TestClient) -> None:
    hotel = client.get(
        "/api/v1/conversations",
        params={"agent_id": "hotel-reservation-agent"},
    ).json()
    assert hotel["total"] == 5

    negative = client.get("/api/v1/conversations", params={"sentiment": "negative"}).json()
    assert negative["total"] == 1
    assert negative["items"][0]["id"] == "conv_2a6f4"

    whatsapp = client.get("/api/v1/conversations", params={"channel": "WhatsApp"}).json()
    assert whatsapp["total"] == 1

    search = client.get("/api/v1/conversations", params={"q": "parking"}).json()
    assert search["total"] == 2
    assert {item["id"] for item in search["items"]} == {"conv_8f2a1", "conv_9d3e2"}


def test_get_missing_conversation(client: TestClient) -> None:
    response = client.get("/api/v1/conversations/conv_missing")
    assert response.status_code == 404


def test_create_patch_and_delete_conversation(client: TestClient) -> None:
    created = client.post(
        "/api/v1/conversations",
        json={
            "agent_id": "lead-qualification-agent",
            "user_name": "Test Lead",
            "user_email": "lead@example.com",
            "channel": "Phone",
            "outcome": "In progress",
            "sentiment": "neutral",
            "transcript": [
                {"id": "t1", "role": "agent", "text": "Hi, is now a good time?", "time": "0:00"},
                {"id": "t2", "role": "user", "text": "Sure.", "time": "0:04"},
            ],
            "evaluation": {"task_completion": 40, "tone": 90, "accuracy": 80},
        },
    )
    assert created.status_code == 201
    body = created.json()
    conversation_id = body["id"]
    assert body["agent_name"] == "Lead Qualification Agent"
    assert body["transcript"][1]["text"] == "Sure."
    assert body["started_at"]

    patched = client.patch(
        f"/api/v1/conversations/{conversation_id}",
        json={
            "outcome": "Demo booked",
            "sentiment": "positive",
            "score": 91,
            "evaluation": {"task_completion": 100, "tone": 95, "accuracy": 92},
        },
    )
    assert patched.status_code == 200
    assert patched.json()["outcome"] == "Demo booked"
    assert patched.json()["evaluation"]["task_completion"] == 100

    deleted = client.delete(f"/api/v1/conversations/{conversation_id}")
    assert deleted.status_code == 204
    assert client.get(f"/api/v1/conversations/{conversation_id}").status_code == 404


def test_conversation_requires_existing_agent(client: TestClient) -> None:
    response = client.post(
        "/api/v1/conversations",
        json={"agent_id": "missing-agent"},
    )
    assert response.status_code == 404
    assert "not found" in response.json()["detail"]


def test_conversation_channel_validation(client: TestClient) -> None:
    response = client.get("/api/v1/conversations", params={"channel": "Carrier Pigeon"})
    assert response.status_code == 422
