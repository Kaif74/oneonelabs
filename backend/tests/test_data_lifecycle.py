from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlmodel import select

from app.core.db import TenantSession
from app.models import Agent, Conversation, User, Workspace

DEMO_WORKSPACE_ID = "ws_demo"
ACME_WORKSPACE_ID = "ws_acme"
TEST_PASSWORD = "Test-Password-123"


def login(client: TestClient, email: str) -> None:
    response = client.post(
        "/api/v1/auth/login", json={"email": email, "password": TEST_PASSWORD}
    )
    assert response.status_code == 200, response.text


def test_export_returns_tenant_archive_without_secrets(client: TestClient) -> None:
    response = client.get("/api/v1/data/export")
    assert response.status_code == 200, response.text
    assert "attachment" in response.headers["content-disposition"]

    body = response.json()
    assert body["schema_version"] == "1.0"
    assert body["generated_at"]
    assert body["workspace_id"] == DEMO_WORKSPACE_ID
    assert body["workspace"]["name"] == "Inni's workspace"
    assert body["workspace"]["retention_days"] >= 1

    for key in (
        "agents",
        "conversations",
        "end_users",
        "campaigns",
        "campaign_contacts",
        "calls",
        "knowledge_documents",
        "channels",
        "integrations",
        "guardrails",
        "procedures",
        "workflow",
        "tools",
        "tests",
        "versions",
        "issues",
        "phone_numbers",
        "webhook_endpoints",
    ):
        assert key in body
        assert isinstance(body[key], list)

    assert body["agents"]
    assert body["conversations"]
    assert body["conversations"][0]["transcript"]
    assert body["counts"]["agents"] == len(body["agents"])
    assert body["counts"]["conversations"] == len(body["conversations"])

    for tool in body["tools"]:
        assert "auth_secret" not in tool
        assert "headers" in tool
    for endpoint in body["webhook_endpoints"]:
        assert "secret" not in endpoint
        assert "has_secret" in endpoint
    for integration in body["integrations"]:
        assert "credentials_encrypted" not in integration
    for number in body["phone_numbers"]:
        assert "sip_secret" not in number
        assert "has_sip_secret" in number
    for document in body["knowledge_documents"]:
        assert "content" not in document


def test_export_is_scoped_to_the_current_workspace(
    client: TestClient, engine: Engine
) -> None:
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        session.add(
            Agent(
                id="agent_acme",
                workspace_id=ACME_WORKSPACE_ID,
                name="Acme Only Agent",
            )
        )
        session.add(
            Conversation(
                id="conv_acme",
                workspace_id=ACME_WORKSPACE_ID,
                agent_id="agent_acme",
                agent_name="Acme Only Agent",
                user_name="Acme Customer",
                transcript=[
                    {"id": "t1", "role": "user", "text": "Acme secret transcript"}
                ],
            )
        )
        session.commit()

    demo_export = client.get("/api/v1/data/export").json()
    assert "conv_acme" not in {item["id"] for item in demo_export["conversations"]}
    assert "agent_acme" not in {item["id"] for item in demo_export["agents"]}
    assert all(
        conversation["workspace_id"] == DEMO_WORKSPACE_ID
        for conversation in demo_export["conversations"]
    )

    switched = client.post(
        "/api/v1/auth/workspace", json={"workspace_id": ACME_WORKSPACE_ID}
    )
    assert switched.status_code == 200, switched.text

    acme_export = client.get("/api/v1/data/export").json()
    assert acme_export["workspace_id"] == ACME_WORKSPACE_ID
    assert "conv_acme" in {item["id"] for item in acme_export["conversations"]}
    assert "agent_acme" in {item["id"] for item in acme_export["agents"]}
    assert all(
        conversation["workspace_id"] == ACME_WORKSPACE_ID
        for conversation in acme_export["conversations"]
    )


def test_purge_requires_matching_confirmation(
    client: TestClient, engine: Engine
) -> None:
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        before = len(session.exec(select(Conversation)).all())
    assert before > 0

    rejected = client.post(
        "/api/v1/data/purge",
        json={"confirmation": "not the workspace", "scope": "conversations"},
    )
    assert rejected.status_code == 400
    assert "Confirmation phrase" in rejected.json()["detail"]

    unknown = client.post(
        "/api/v1/data/purge",
        json={"confirmation": "Inni's workspace", "scope": "everything"},
    )
    assert unknown.status_code == 400
    assert "Unknown purge scope" in unknown.json()["detail"]

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert len(session.exec(select(Conversation)).all()) == before


def test_purge_deletes_real_rows_and_keeps_configuration(
    client: TestClient, engine: Engine
) -> None:
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        conversations = len(session.exec(select(Conversation)).all())
        agents = len(session.exec(select(Agent)).all())
    assert conversations > 0
    assert agents > 0

    response = client.post(
        "/api/v1/data/purge",
        json={"confirmation": "PURGE Inni's workspace", "scope": "conversations"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["scope"] == "conversations"
    assert body["deleted"]["conversations"] == conversations
    assert body["deleted_total"] >= conversations

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert len(session.exec(select(Conversation)).all()) == 0
        assert len(session.exec(select(Agent)).all()) == agents
        # Access and workspace records are never part of a purge.
        assert session.get(Workspace, DEMO_WORKSPACE_ID) is not None
        assert session.exec(select(User)).first() is not None

    export = client.get("/api/v1/data/export").json()
    assert export["counts"]["conversations"] == 0


def test_retention_read_and_update(client: TestClient, engine: Engine) -> None:
    current = client.get("/api/v1/data/retention")
    assert current.status_code == 200, current.text
    assert current.json()["retention_days"] == 90
    assert current.json()["storage"] == "workspaces.retention_days"
    assert current.json()["workspace_id"] == DEMO_WORKSPACE_ID

    updated = client.patch("/api/v1/data/retention", json={"retention_days": 30})
    assert updated.status_code == 200, updated.text
    assert updated.json()["retention_days"] == 30

    assert client.get("/api/v1/data/retention").json()["retention_days"] == 30
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        workspace = session.get(Workspace, DEMO_WORKSPACE_ID)
        assert workspace is not None
        assert workspace.retention_days == 30

    invalid = client.patch("/api/v1/data/retention", json={"retention_days": 0})
    assert invalid.status_code == 422


def test_viewer_cannot_export_or_purge(client: TestClient) -> None:
    login(client, "viewer@oneonelabs.dev")

    assert client.get("/api/v1/data/export").status_code == 403
    assert (
        client.post(
            "/api/v1/data/purge",
            json={"confirmation": "Inni's workspace", "scope": "conversations"},
        ).status_code
        == 403
    )
