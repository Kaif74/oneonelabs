from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine

from app.core.db import TenantSession
from app.models import Conversation
from app.seed import DEMO_WORKSPACE_ID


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


def test_previews_do_not_consume_the_production_page(client: TestClient, engine: Engine) -> None:
    agent_id = "hotel-reservation-agent"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add_all(
            Conversation(
                id=f"visibility-preview-{index:03}",
                agent_id=agent_id,
                agent_name="Hotel Reservation Agent",
                channel="Phone",
                outcome="Resolved",
                started_at=datetime(2099, 12, 3, tzinfo=UTC),
                tags=["runtime", "preview"],
            )
            for index in range(102)
        )
        session.add(
            Conversation(
                id="visibility-production",
                agent_id=agent_id,
                agent_name="Hotel Reservation Agent",
                channel="Phone",
                outcome="Resolved",
                started_at=datetime(2099, 12, 2, tzinfo=UTC),
                tags=["customer preview"],
            )
        )
        session.commit()

    # A production call still shows when more than a full page of previews is newer.
    response = client.get("/api/v1/conversations", params={"include_previews": False, "limit": 100})
    assert response.status_code == 200
    assert response.json()["items"][0]["id"] == "visibility-production"
    assert response.json()["total"] == 8
    assert all("preview" not in item["tags"] for item in response.json()["items"])

    # Existing API clients and explicit preview inclusion still see preview sessions.
    for params in ({}, {"include_previews": True}):
        result = client.get(
            "/api/v1/conversations",
            params={**params, "limit": 100, "agent_id": agent_id, "q": "visibility"},
        ).json()
        assert result["total"] == 103
        assert len(result["items"]) == 100
        assert result["items"][0]["id"] == "visibility-preview-101"
    assert client.get("/api/v1/conversations/visibility-preview-000").status_code == 200


def test_filtered_pages_have_stable_order_and_totals(client: TestClient, engine: Engine) -> None:
    agent_id = "hotel-reservation-agent"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        for suffix, agent, channel, outcome, tags in [
            ("a", agent_id, "Phone", "Resolved", []),
            ("b", agent_id, "Phone", "Resolved", []),
            ("c", agent_id, "Phone", "Resolved", []),
            ("d", agent_id, "Phone", "Abandoned", []),
            ("e", agent_id, "Web", "Resolved", []),
            ("f", "lead-qualification-agent", "Phone", "Resolved", []),
            ("g", agent_id, "Phone", "Resolved", ["preview"]),
        ]:
            session.add(
                Conversation(
                    id=f"paging-{suffix}",
                    agent_id=agent,
                    agent_name="Pagination fixture",
                    channel=channel,
                    outcome=outcome,
                    started_at=datetime(2099, 12, 1, tzinfo=UTC),
                    tags=tags,
                )
            )
        session.commit()

    filters = {
        "agent_id": agent_id,
        "channel": "Phone",
        "outcome": "Resolved",
        "include_previews": False,
        "q": "PAGING-",  # Match IDs case-insensitively, as the inbox does.
        "limit": 2,
    }
    for order, expected in [
        ("newest", [["paging-c", "paging-b"], ["paging-a"], []]),
        ("oldest", [["paging-a", "paging-b"], ["paging-c"], []]),
    ]:
        for offset, ids in zip((0, 2, 4), expected, strict=True):
            response = client.get(
                "/api/v1/conversations",
                params={**filters, "sort_order": order, "offset": offset},
            )
            assert response.status_code == 200, response.text
            data = response.json()
            assert (data["total"], data["limit"], data["offset"]) == (3, 2, offset)
            assert [item["id"] for item in data["items"]] == ids


def test_production_pagination_counts_only_the_current_workspace(client: TestClient) -> None:
    switch = client.post("/api/v1/auth/workspace", json={"workspace_id": "ws_acme"})
    assert switch.status_code == 200
    agent = client.post("/api/v1/agents", json={"name": "Acme pagination fixture"})
    assert agent.status_code == 201
    created = client.post(
        "/api/v1/conversations",
        json={"id": "only-in-acme", "agent_id": agent.json()["id"]},
    )
    assert created.status_code == 201
    params = {"include_previews": False, "q": "only-in-acme", "limit": 1}
    acme = client.get("/api/v1/conversations", params=params)
    assert acme.status_code == 200
    assert acme.json()["total"] == 1

    switch = client.post("/api/v1/auth/workspace", json={"workspace_id": DEMO_WORKSPACE_ID})
    assert switch.status_code == 200
    demo = client.get("/api/v1/conversations", params=params)
    assert demo.status_code == 200
    assert demo.json() == {"items": [], "total": 0, "limit": 1, "offset": 0}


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
