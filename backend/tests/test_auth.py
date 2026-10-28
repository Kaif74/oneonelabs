from fastapi.testclient import TestClient

from app.auth import hash_password, verify_password


def login(client: TestClient, email: str, password: str = "oneone-demo"):
    return client.post(
        "/api/v1/auth/login", json={"email": email, "password": password}
    )


def test_password_hash_roundtrip() -> None:
    encoded = hash_password("correct horse battery staple")
    assert encoded.startswith("scrypt$")
    assert verify_password("correct horse battery staple", encoded)
    assert not verify_password("wrong", encoded)


def test_login_and_me(client: TestClient) -> None:
    response = login(client, "inni@oneonelabs.dev")
    assert response.status_code == 200
    body = response.json()
    assert body["user"]["email"] == "inni@oneonelabs.dev"
    assert body["workspace"]["id"] == "ws_demo"
    assert body["role"] == "owner"
    assert body["auth_mode"] == "session"
    assert body["token"]
    assert {item["id"] for item in body["workspaces"]} == {"ws_demo", "ws_acme"}

    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["user"]["email"] == "inni@oneonelabs.dev"
    assert me.json()["auth_mode"] == "session"


def test_login_rejects_bad_password(client: TestClient) -> None:
    response = login(client, "inni@oneonelabs.dev", "not-the-password")
    assert response.status_code == 401


def test_register_creates_workspace_and_owner(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/register",
        json={
            "email": "new@example.com",
            "password": "a-strong-password",
            "name": "New Owner",
            "workspace_name": "New Workspace",
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["workspace"]["name"] == "New Workspace"
    assert body["role"] == "owner"
    assert body["workspaces"][0]["role"] == "owner"
    assert client.get("/api/v1/auth/me").json()["user"]["email"] == "new@example.com"

    duplicate = client.post(
        "/api/v1/auth/register",
        json={
            "email": "new@example.com",
            "password": "a-strong-password",
            "name": "New Owner",
            "workspace_name": "Another Workspace",
        },
    )
    assert duplicate.status_code == 409


def test_workspace_switch_scopes_data(client: TestClient) -> None:
    login(client, "inni@oneonelabs.dev")
    demo_agents = client.get("/api/v1/agents").json()
    assert any(agent["id"] == "hotel-reservation-agent" for agent in demo_agents["items"])

    switched = client.post(
        "/api/v1/auth/workspace", json={"workspace_id": "ws_acme"}
    )
    assert switched.status_code == 200
    assert switched.json()["workspace"]["id"] == "ws_acme"
    assert switched.json()["role"] == "admin"
    assert client.get("/api/v1/auth/me").json()["workspace"]["id"] == "ws_acme"

    acme_agents = client.get("/api/v1/agents").json()
    assert acme_agents["total"] == 0
    created = client.post(
        "/api/v1/agents",
        json={"name": "Acme Concierge", "description": "Acme only"},
    )
    assert created.status_code == 201
    acme_id = created.json()["id"]

    client.post("/api/v1/auth/workspace", json={"workspace_id": "ws_demo"})
    demo_ids = {agent["id"] for agent in client.get("/api/v1/agents").json()["items"]}
    assert "hotel-reservation-agent" in demo_ids
    assert acme_id not in demo_ids
    assert client.get(f"/api/v1/agents/{acme_id}").status_code == 404


def test_create_workspace_makes_caller_owner(client: TestClient) -> None:
    login(client, "viewer@oneonelabs.dev")
    created = client.post("/api/v1/auth/workspaces", json={"name": "Viewer Studio"})
    assert created.status_code == 201
    body = created.json()
    assert body["name"] == "Viewer Studio"
    assert body["role"] == "owner"

    switched = client.post(
        "/api/v1/auth/workspace", json={"workspace_id": body["id"]}
    )
    assert switched.status_code == 200
    assert switched.json()["role"] == "owner"
    assert client.get("/api/v1/agents").json()["total"] == 0
    agent = client.post(
        "/api/v1/agents", json={"name": "Viewer Agent", "description": ""}
    )
    assert agent.status_code == 201


def test_viewer_role_is_read_only(client: TestClient) -> None:
    login(client, "viewer@oneonelabs.dev")
    assert client.get("/api/v1/agents").status_code == 200
    response = client.post(
        "/api/v1/agents", json={"name": "Should Fail", "description": ""}
    )
    assert response.status_code == 403
    assert "read-only" in response.json()["detail"].lower()


def test_member_management_requires_admin(client: TestClient) -> None:
    login(client, "viewer@oneonelabs.dev")
    members = client.get("/api/v1/auth/members")
    assert members.status_code == 200
    assert {member["email"] for member in members.json()} >= {
        "inni@oneonelabs.dev",
        "viewer@oneonelabs.dev",
    }
    denied = client.post(
        "/api/v1/auth/members",
        json={"email": "teammate@example.com", "role": "member"},
    )
    assert denied.status_code == 403


def test_owner_can_add_member_and_api_key(client: TestClient) -> None:
    login(client, "inni@oneonelabs.dev")
    added = client.post(
        "/api/v1/auth/members",
        json={"email": "teammate@example.com", "name": "Teammate", "role": "member"},
    )
    assert added.status_code == 201
    assert added.json()["role"] == "member"
    assert added.json()["name"] == "Teammate"

    key = client.post(
        "/api/v1/auth/api-keys", json={"name": "CI key", "role": "admin"}
    )
    assert key.status_code == 201
    body = key.json()
    assert body["secret"].startswith("oneone_sk_")
    assert body["prefix"] == body["secret"][:16]

    client.cookies.clear()
    headers = {"Authorization": f"Bearer {body['secret']}"}
    agents = client.get("/api/v1/agents", headers=headers)
    assert agents.status_code == 200
    assert agents.json()["total"] == 4
    assert client.get("/api/v1/auth/me", headers=headers).json()["auth_mode"] == "api_key"

    revoked = client.delete(f"/api/v1/auth/api-keys/{body['id']}", headers=headers)
    assert revoked.status_code == 204
    assert client.get("/api/v1/agents", headers=headers).status_code == 401


def test_logout_clears_session(client: TestClient) -> None:
    login(client, "inni@oneonelabs.dev")
    assert client.get("/api/v1/auth/me").status_code == 200
    logout = client.post("/api/v1/auth/logout")
    assert logout.status_code == 200
    # Auth is optional in development, so the request falls back to the demo principal.
    assert client.get("/api/v1/auth/me").json()["auth_mode"] == "demo"
