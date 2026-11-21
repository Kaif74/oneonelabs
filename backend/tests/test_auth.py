import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.auth import bootstrap_owner, hash_password, verify_password
from app.core.config import get_settings
from app.models import User
from app.security import login_limiter

TEST_PASSWORD = "Test-Password-123"


def login(client: TestClient, email: str, password: str = TEST_PASSWORD):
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


def test_anonymous_requests_are_rejected(anonymous_client: TestClient) -> None:
    assert anonymous_client.get("/api/v1/agents").status_code == 401
    assert anonymous_client.get("/api/v1/auth/me").status_code == 401
    assert anonymous_client.get("/api/v1/auth/workspace").status_code == 401


@pytest.fixture(autouse=True)
def reset_auth_limiter():
    login_limiter.clear()
    yield
    login_limiter.clear()


def test_register_creates_workspace(anonymous_client: TestClient) -> None:
    client = anonymous_client
    response = client.post(
        "/api/v1/auth/register",
        json={
            "email": "new@example.com",
            "password": "New-Password-123",
            "name": "New Owner",
            "workspace_name": "New Workspace",
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["workspace"]["name"] == "New Workspace"
    assert body["role"] == "owner"
    assert body["workspaces"][0]["role"] == "owner"
    assert len(body["workspaces"]) == 1
    assert body["workspace"]["id"] not in {"ws_demo", "ws_acme"}
    assert "HttpOnly" in response.headers["set-cookie"]
    assert client.get("/api/v1/agents").json()["total"] == 0
    assert client.get("/api/v1/agents/hotel-reservation-agent").status_code == 404
    forbidden = client.post("/api/v1/auth/workspace", json={"workspace_id": "ws_demo"})
    assert forbidden.status_code == 403
    assert client.get("/api/v1/auth/me").json()["user"]["email"] == "new@example.com"

    duplicate = client.post(
        "/api/v1/auth/register",
        json={
            "email": "new@example.com",
            "password": "New-Password-123",
            "name": "New Owner",
            "workspace_name": "Another Workspace",
        },
    )
    assert duplicate.status_code == 409


def test_register_rejects_weak_passwords(anonymous_client: TestClient) -> None:
    client = anonymous_client

    response = client.post(
        "/api/v1/auth/register",
        json={
            "email": "weak@example.com",
            "password": "alllowercase12",
            "name": "Weak Password",
            "workspace_name": "Weak Workspace",
        },
    )
    assert response.status_code == 400
    assert "three of" in response.json()["detail"].lower()


def test_registration_rate_limits_successful_signups(
    anonymous_client: TestClient, monkeypatch
) -> None:
    settings = get_settings().model_copy(update={"login_max_attempts": 2})
    monkeypatch.setattr("app.security.get_settings", lambda: settings)
    for index in range(2):
        response = anonymous_client.post(
            "/api/v1/auth/register",
            json={
                "email": f"owner{index}@example.com",
                "password": "New-Password-123",
                "name": "New Owner",
                "workspace_name": "New Workspace",
            },
        )
        assert response.status_code == 201
    blocked = anonymous_client.post(
        "/api/v1/auth/register",
        json={
            "email": "blocked@example.com",
            "password": "New-Password-123",
            "name": "Blocked Owner",
            "workspace_name": "Blocked Workspace",
        },
    )
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0
    # Signup throttling must not prevent an existing customer from logging in.
    assert login(anonymous_client, "inni@oneonelabs.dev").status_code == 200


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


def test_owner_invites_and_new_user_accepts(client: TestClient) -> None:
    added = client.post(
        "/api/v1/auth/members",
        json={"email": "teammate@example.com", "name": "Teammate", "role": "member"},
    )
    assert added.status_code == 201
    body = added.json()
    assert body["member"] is None
    assert body["invitation"]["email"] == "teammate@example.com"
    assert body["invite_url"] and "token=" in body["invite_url"]
    token = body["invite_url"].split("token=", 1)[1]

    pending = client.get("/api/v1/auth/invitations").json()
    assert any(item["email"] == "teammate@example.com" for item in pending)

    client.cookies.clear()
    accepted = client.post(
        "/api/v1/auth/accept-invite",
        json={
            "token": token,
            "name": "Teammate",
            "password": "Teammate-Password-1",
        },
    )
    assert accepted.status_code == 200
    assert accepted.json()["role"] == "member"
    assert accepted.json()["workspace"]["id"] == "ws_demo"
    assert client.get("/api/v1/auth/me").json()["user"]["email"] == "teammate@example.com"

    client.cookies.clear()
    reused = client.post(
        "/api/v1/auth/accept-invite",
        json={
            "token": token,
            "name": "Teammate",
            "password": "Teammate-Password-1",
        },
    )
    assert reused.status_code == 400


def test_owner_safeguards(client: TestClient) -> None:
    members = client.get("/api/v1/auth/members").json()
    owner = next(member for member in members if member["role"] == "owner")
    demote = client.patch(
        f"/api/v1/auth/members/{owner['id']}", json={"role": "admin"}
    )
    assert demote.status_code == 400
    remove = client.delete(f"/api/v1/auth/members/{owner['id']}")
    assert remove.status_code == 400


def test_owner_can_add_member_and_api_key(client: TestClient) -> None:
    login(client, "inni@oneonelabs.dev")
    key = client.post(
        "/api/v1/auth/api-keys",
        json={"name": "CI key", "key_type": "role", "role": "admin"},
    )
    assert key.status_code == 201
    body = key.json()
    assert body["secret"].startswith("oneone_sk_")
    assert body["prefix"] == body["secret"][:16]
    assert body["key_type"] == "role"

    client.cookies.clear()
    headers = {"Authorization": f"Bearer {body['secret']}"}
    agents = client.get("/api/v1/agents", headers=headers)
    assert agents.status_code == 200
    assert agents.json()["total"] == 4
    assert client.get("/api/v1/auth/me", headers=headers).json()["auth_mode"] == "api_key"

    # Key management is interactive-only: even an admin legacy key is refused.
    denied = client.delete(f"/api/v1/auth/api-keys/{body['id']}", headers=headers)
    assert denied.status_code == 403

    login(client, "inni@oneonelabs.dev")
    revoked = client.delete(f"/api/v1/auth/api-keys/{body['id']}")
    assert revoked.status_code == 204
    assert client.get("/api/v1/agents", headers=headers).status_code == 401


def test_scoped_key_defaults_to_agent_builder(client: TestClient) -> None:
    login(client, "inni@oneonelabs.dev")
    key = client.post("/api/v1/auth/api-keys", json={"name": "builder"})
    assert key.status_code == 201
    body = key.json()
    assert body["key_type"] == "scoped"
    assert body["role"] == "scoped"
    assert "agents:read" in body["scopes"]
    assert "agents:publish" not in body["scopes"]
    assert body["expires_at"]

    client.cookies.clear()
    headers = {"Authorization": f"Bearer {body['secret']}"}
    me = client.get("/api/v1/auth/me", headers=headers).json()
    assert me["auth_mode"] == "api_key"
    assert me["key_type"] == "scoped"
    assert me["role"] == "scoped"
    # A scoped key sees only its own workspace.
    assert [item["id"] for item in me["workspaces"]] == ["ws_demo"]


def test_legacy_viewer_key_request_retains_read_only_access(client: TestClient) -> None:
    login(client, "inni@oneonelabs.dev")
    key = client.post("/api/v1/auth/api-keys", json={"name": "reader", "role": "viewer"})
    assert key.status_code == 201, key.text
    body = key.json()
    assert body["key_type"] == "role"
    assert body["role"] == "viewer"
    assert body["scopes"] == []

    client.cookies.clear()
    headers = {"Authorization": f"Bearer {body['secret']}"}
    assert client.get("/api/v1/agents", headers=headers).status_code == 200
    assert client.post(
        "/api/v1/agents", json={"name": "Should not be created"}, headers=headers
    ).status_code == 403


def test_password_change_revokes_sessions(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/password",
        json={
            "current_password": TEST_PASSWORD,
            "new_password": "Rotated-Password-456",
        },
    )
    assert response.status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 401

    old = login(client, "inni@oneonelabs.dev", TEST_PASSWORD)
    assert old.status_code == 401
    new = login(client, "inni@oneonelabs.dev", "Rotated-Password-456")
    assert new.status_code == 200


def test_logout_clears_session(client: TestClient) -> None:
    login(client, "inni@oneonelabs.dev")
    assert client.get("/api/v1/auth/me").status_code == 200
    logout = client.post("/api/v1/auth/logout")
    assert logout.status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 401


def test_bootstrap_owner_from_environment(monkeypatch) -> None:
    bootstrap_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(bootstrap_engine)
    settings = get_settings().model_copy(
        update={
            "bootstrap_email": "owner@example.com",
            "bootstrap_password": "Bootstrap-Password-123",
            "bootstrap_workspace_name": "Bootstrapped",
        }
    )
    monkeypatch.setattr("app.auth.get_settings", lambda: settings)

    with Session(bootstrap_engine) as session:
        user = bootstrap_owner(session)
        assert user is not None
        assert user.email == "owner@example.com"
        assert verify_password("Bootstrap-Password-123", user.password_hash)
        assert session.exec(select(User)).first() is not None

    with Session(bootstrap_engine) as session:
        assert bootstrap_owner(session) is not None
        assert len(session.exec(select(User)).all()) == 1

def test_password_reset_requires_email_configuration(
    client: TestClient, monkeypatch
) -> None:
    settings = get_settings().model_copy(update={"smtp_host": "", "smtp_from": ""})
    monkeypatch.setattr("app.api.routes.auth.get_settings", lambda: settings)
    response = client.post(
        "/api/v1/auth/password/forgot",
        json={"email": "inni@oneonelabs.dev"},
    )
    assert response.status_code == 503
    assert "not configured" in response.json()["detail"].lower()


def test_password_reset_flow_is_single_use(client: TestClient, monkeypatch) -> None:
    settings = get_settings().model_copy(
        update={
            "smtp_host": "smtp.example.com",
            "smtp_from": "no-reply@example.com",
        }
    )
    monkeypatch.setattr("app.api.routes.auth.get_settings", lambda: settings)
    sent: dict[str, str] = {}

    def fake_send_email(*, to: str, subject: str, text: str) -> None:
        sent.update({"to": to, "subject": subject, "text": text})

    monkeypatch.setattr("app.api.routes.auth.send_email", fake_send_email)

    response = client.post(
        "/api/v1/auth/password/forgot",
        json={"email": "inni@oneonelabs.dev"},
    )
    assert response.status_code == 202
    assert sent["to"] == "inni@oneonelabs.dev"
    assert "Reset your OneOne password" in sent["subject"]
    match = re.search(r"token=(oneone_rst_[A-Za-z0-9_-]+)", sent["text"])
    assert match is not None
    token = match.group(1)

    reset = client.post(
        "/api/v1/auth/password/reset",
        json={"token": token, "new_password": "New-Password-456"},
    )
    assert reset.status_code == 200

    client.post("/api/v1/auth/logout")
    assert login(client, "inni@oneonelabs.dev", TEST_PASSWORD).status_code == 401
    assert login(client, "inni@oneonelabs.dev", "New-Password-456").status_code == 200

    reuse = client.post(
        "/api/v1/auth/password/reset",
        json={"token": token, "new_password": "Another-Password-789"},
    )
    assert reuse.status_code == 400


def test_password_forgot_does_not_reveal_unknown_accounts(
    client: TestClient, monkeypatch
) -> None:
    settings = get_settings().model_copy(
        update={
            "smtp_host": "smtp.example.com",
            "smtp_from": "no-reply@example.com",
        }
    )
    monkeypatch.setattr("app.api.routes.auth.get_settings", lambda: settings)
    sent: list[str] = []
    monkeypatch.setattr(
        "app.api.routes.auth.send_email",
        lambda **kwargs: sent.append(kwargs["to"]),
    )
    response = client.post(
        "/api/v1/auth/password/forgot",
        json={"email": "missing@example.com"},
    )
    assert response.status_code == 202
    assert sent == []
