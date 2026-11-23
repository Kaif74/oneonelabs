"""Developer API: scoped keys, scope enforcement, and the quickstart recipe."""

import hashlib
import hmac
import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.core.config import Settings
from app.models import ApiKey, AutomationEvent, ProviderConnection, utcnow
from app.security import encrypt_secret
from app.webhook_delivery import process_delivery_job

BRANCHING_WORKFLOW = {
    "schema_version": 2,
    "nodes": [
        {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
        {
            "id": "decide",
            "kind": "logic",
            "title": "Intent",
            "config": {"condition": "caller wants to book or ask a question"},
        },
        {"id": "book", "kind": "agent", "title": "Book", "config": {"instructions": "Book."}},
        {"id": "answer", "kind": "agent", "title": "Answer", "config": {"instructions": "Answer."}},
        {"id": "end", "kind": "end", "title": "End", "config": {}},
    ],
    "edges": [
        {"id": "e1", "from": "start", "to": "decide"},
        {"id": "e2", "from": "decide", "to": "book", "priority": 2},
        {"id": "e3", "from": "decide", "to": "answer", "priority": 1},
        {"id": "e4", "from": "book", "to": "end"},
        {"id": "e5", "from": "answer", "to": "end"},
    ],
}


def create_key(client: TestClient, **payload) -> dict:
    body = {"name": "dev key", **payload}
    response = client.post("/api/v1/auth/api-keys", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def bearer(secret: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


def test_agent_builder_quickstart_and_scope_denials(client: TestClient, llm_server: dict) -> None:
    # The default preset is the seven-day Agent Builder bundle.
    key = create_key(client, name="builder")
    assert key["key_type"] == "scoped"
    assert key["expires_at"] is not None
    headers = bearer(key["secret"])

    # Draft creation and editing succeed through the scope.
    created = client.post(
        "/api/v1/agents",
        json={"name": "Scoped Draft", "description": "from a key"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    agent_id = created.json()["id"]

    updated = client.patch(
        f"/api/v1/agents/{agent_id}", json={"description": "edited"}, headers=headers
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["description"] == "edited"

    saved = client.put(
        f"/api/v1/agents/{agent_id}/workflow",
        json=BRANCHING_WORKFLOW,
        headers=headers,
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["schema_version"] == 2

    read_back = client.get(f"/api/v1/agents/{agent_id}/workflow", headers=headers)
    assert read_back.status_code == 200
    graph = read_back.json()
    assert {node["id"] for node in graph["nodes"]} == {"start", "decide", "book", "answer", "end"}
    branch_edges = [edge for edge in graph["edges"] if edge["from"] == "decide"]
    assert len(branch_edges) == 2

    # Listing agents works with agents:read.
    assert client.get("/api/v1/agents", headers=headers).status_code == 200

    # Publishing is a separate opt-in scope.
    publish = client.post(
        f"/api/v1/agents/{agent_id}/publish", json={"label": "x"}, headers=headers
    )
    assert publish.status_code == 403
    assert "agents:publish" in publish.json()["detail"]

    # Test execution is a separate opt-in scope.
    run = client.post("/api/v1/tests/run", json={}, headers=headers)
    assert run.status_code == 403
    assert "tests:run" in run.json()["detail"]

    # Reading provider connections is allowed; credentials are not classified.
    assert client.get("/api/v1/provider-connections", headers=headers).status_code == 200
    assert (
        client.post(
            "/api/v1/provider-connections",
            json={
                "name": "nope",
                "kind": "llm",
                "endpoint": "https://api.openai.com/v1",
                "model": "m",
                "api_key": "sk-secret",
            },
            headers=headers,
        ).status_code
        == 403
    )

    # Unclassified workspace resources are denied for scoped keys by default.
    assert client.get("/api/v1/conversations", headers=headers).status_code == 403
    # ...but a legacy role key keeps them.
    legacy = create_key(client, name="legacy", key_type="role", role="admin")
    assert client.get("/api/v1/conversations", headers=bearer(legacy["secret"])).status_code == 200

    # Key management is interactive-only for both key types.
    assert client.get("/api/v1/auth/api-keys", headers=headers).status_code == 403
    assert client.get("/api/v1/auth/api-keys", headers=bearer(legacy["secret"])).status_code == 403


def test_release_recipe_publishes_with_the_right_scope(
    client: TestClient, engine, llm_server: dict
) -> None:
    key = create_key(client, name="releaser", preset="agent-builder-release")
    headers = bearer(key["secret"])
    assert "agents:publish" in key["scopes"] and "tests:run" in key["scopes"]

    agent_id = client.post("/api/v1/agents", json={"name": "Recipe Agent"}, headers=headers).json()[
        "id"
    ]

    workflow = client.put(
        f"/api/v1/agents/{agent_id}/workflow", json=BRANCHING_WORKFLOW, headers=headers
    )
    assert workflow.status_code == 200, workflow.text

    test = client.post(
        "/api/v1/tests",
        json={
            "id": "test_recipe",
            "agent_id": agent_id,
            "name": "Recipe test",
            "type": "scenario",
            "scenario": ["Hello there"],
            "success_criteria": ["help"],
            "tool_fixtures": {},
        },
        headers=headers,
    )
    assert test.status_code == 201, test.text

    run = client.post("/api/v1/tests/test_recipe/run", headers=headers)
    assert run.status_code == 200, run.text
    assert run.json()["status"] in {"passed", "failed"}
    assert run.json()["runtime_session_id"]

    # Bind an existing provider connection (connections:write) so a release can freeze it.
    with Session(engine) as session:
        session.add(
            ProviderConnection(
                id="pc_recipe",
                workspace_id="ws_demo",
                name="Recipe LLM",
                kind="llm",
                endpoint="https://api.openai.com/v1",
                model="test-model",
                voice="flux-hannah-en",
                credentials_encrypted=encrypt_secret("sk-recipe"),
                status="connected",
            )
        )
        session.commit()

    bound = client.put(
        f"/api/v1/provider-connections/agents/{agent_id}",
        json={"llm_connection_id": "pc_recipe"},
        headers=headers,
    )
    assert bound.status_code == 200, bound.text

    published = client.post(
        f"/api/v1/agents/{agent_id}/publish", json={"label": "Recipe"}, headers=headers
    )
    assert published.status_code == 201, published.text
    assert published.json()["digest"]

    releases = client.get(f"/api/v1/agents/{agent_id}/releases", headers=headers)
    assert releases.status_code == 200
    assert len(releases.json()) == 1


def test_expired_and_revoked_keys(client: TestClient, engine) -> None:
    key = create_key(client, name="expiring", preset="agent-builder")
    headers = bearer(key["secret"])
    assert client.get("/api/v1/agents", headers=headers).status_code == 200

    with Session(engine) as session:
        record = session.get(ApiKey, key["id"])
        record.expires_at = utcnow() - timedelta(minutes=1)
        session.add(record)
        session.commit()
    assert client.get("/api/v1/agents", headers=headers).status_code == 401

    other = create_key(client, name="revocable", preset="agent-builder")
    other_headers = bearer(other["secret"])
    assert client.get("/api/v1/agents", headers=other_headers).status_code == 200
    assert client.delete(f"/api/v1/auth/api-keys/{other['id']}").status_code == 204
    assert client.get("/api/v1/agents", headers=other_headers).status_code == 401


def test_rotation_create_verify_revoke(client: TestClient) -> None:
    key = create_key(client, name="rotating", preset="agent-builder")
    old_headers = bearer(key["secret"])

    rotated = client.post(f"/api/v1/auth/api-keys/{key['id']}/rotate")
    assert rotated.status_code == 201
    replacement = rotated.json()
    assert replacement["secret"] != key["secret"]
    assert replacement["scopes"] == key["scopes"]
    new_headers = bearer(replacement["secret"])

    # Both keys work until the original is revoked.
    assert client.get("/api/v1/agents", headers=old_headers).status_code == 200
    assert client.get("/api/v1/agents", headers=new_headers).status_code == 200
    assert client.delete(f"/api/v1/auth/api-keys/{key['id']}").status_code == 204
    assert client.get("/api/v1/agents", headers=old_headers).status_code == 401
    assert client.get("/api/v1/agents", headers=new_headers).status_code == 200


def test_cross_workspace_isolation(client: TestClient) -> None:
    key = create_key(client, name="isolated", preset="agent-builder")
    headers = bearer(key["secret"])

    client.post("/api/v1/auth/workspace", json={"workspace_id": "ws_acme"})
    acme_agent = client.post("/api/v1/agents", json={"name": "Acme Only"}).json()["id"]
    client.post("/api/v1/auth/workspace", json={"workspace_id": "ws_demo"})

    # The key stays bound to ws_demo regardless of the session's workspace.
    assert client.get(f"/api/v1/agents/{acme_agent}", headers=headers).status_code == 404
    ids = {item["id"] for item in client.get("/api/v1/agents", headers=headers).json()["items"]}
    assert acme_agent not in ids
    me = client.get("/api/v1/auth/me", headers=headers).json()
    assert me["workspace"]["id"] == "ws_demo"
    assert [item["id"] for item in me["workspaces"]] == ["ws_demo"]


def test_secret_redaction(client: TestClient) -> None:
    key = create_key(client, name="redact-me", preset="agent-builder")
    listing = client.get("/api/v1/auth/api-keys")
    assert listing.status_code == 200
    assert "secret" not in listing.text
    assert key["secret"] not in listing.text

    listed = next(item for item in listing.json() if item["id"] == key["id"])
    assert listed["prefix"] == key["secret"][:16]
    assert listed["scopes"] == key["scopes"]
    assert listed["key_type"] == "scoped"


def test_scoped_knowledge_submission_and_index_polling(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr("app.api.routes.knowledge.publish_job", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        "app.api.routes.knowledge.publish_index_job", lambda *_args, **_kwargs: True
    )
    write = bearer(create_key(client, scopes=["knowledge:write"])["secret"])
    read = bearer(create_key(client, scopes=["knowledge:read"])["secret"])
    base = "/api/v1/knowledge"

    response = client.post(
        f"{base}/documents/upload",
        files={"file": ("guide.txt", b"A workspace guide", "text/plain")},
        data={"name": "Guide"},
        headers=write,
    )
    assert response.status_code == 202, response.text
    job_id = response.json()["job"]["id"]
    assert client.get(f"{base}/jobs/{job_id}", headers=read).status_code == 200
    assert client.get(f"{base}/jobs/{job_id}", headers=write).status_code == 403
    assert client.post(f"{base}/indexes/build", json={}, headers=read).status_code == 403
    build = client.post(f"{base}/indexes/build", json={}, headers=write)
    assert build.status_code == 202, build.text
    index_job_url = f"{base}/indexes/jobs/{build.json()['job_id']}"
    job = client.get(index_job_url, headers=read)
    assert job.status_code == 200, job.text
    assert job.json()["version_id"] == build.json()["version"]["id"]

    client.post("/api/v1/auth/workspace", json={"workspace_id": "ws_acme"})
    other = bearer(create_key(client, scopes=["knowledge:read"])["secret"])
    assert client.get(index_job_url, headers=other).status_code == 404
    assert client.get(f"{base}/jobs/{job_id}", headers=other).status_code == 404


def test_scoped_analytics_and_campaign_dispatch_boundary(client: TestClient) -> None:
    writer = bearer(create_key(client, scopes=["campaigns:write"])["secret"])
    reader = bearer(create_key(client, scopes=["campaigns:read", "analytics:read"])["secret"])
    dispatch = bearer(create_key(client, scopes=["campaigns:dispatch"])["secret"])
    agent = client.post("/api/v1/agents", json={"name": "Campaign agent"}).json()
    payload = {"name": "Reminder campaign", "agent_id": agent["id"]}
    base = "/api/v1/campaigns"

    rejected = client.post(base, json={**payload, "status": "running"}, headers=writer)
    assert rejected.status_code == 422
    campaign = client.post(base, json=payload, headers=writer)
    assert campaign.status_code == 201, campaign.text
    url = f"{base}/{campaign.json()['id']}"
    assert client.patch(url, json={"status": "running"}, headers=writer).status_code == 422
    assert client.post(f"{url}/resume", headers=writer).status_code == 403
    assert client.patch(url, json={"name": "Updated"}, headers=dispatch).status_code == 403
    resumed = client.post(f"{url}/resume", headers=dispatch)
    assert resumed.status_code == 200, resumed.text
    assert client.get(url, headers=reader).json()["status"] == "running"
    assert client.get(f"{url}/dispatch", headers=reader).status_code == 200

    analytics = "/api/v1/analytics"
    assert client.get(f"{analytics}/overview?days=30", headers=reader).status_code == 200
    assert client.get(f"{analytics}/overview", headers=writer).status_code == 403
    assert client.get(f"{analytics}/timeseries?agent_id=unknown", headers=reader).status_code == 404

    client.post("/api/v1/auth/workspace", json={"workspace_id": "ws_acme"})
    other = bearer(create_key(client, scopes=["campaigns:read", "analytics:read"])["secret"])
    assert client.get(url, headers=other).status_code == 404
    assert client.get(f"{analytics}/agents/{agent['id']}", headers=other).status_code == 404


def test_automation_events_are_attributed_to_the_key(client: TestClient, engine) -> None:
    key = create_key(client, name="audited", preset="agent-builder")
    headers = bearer(key["secret"])
    agent_id = client.post("/api/v1/agents", json={"name": "Audited"}, headers=headers).json()["id"]
    client.patch(f"/api/v1/agents/{agent_id}", json={"description": "change"}, headers=headers)

    with Session(engine) as session:
        events = session.exec(
            select(AutomationEvent).where(AutomationEvent.api_key_id == key["id"])
        ).all()
    assert events, "expected automation events for the key"
    actions = {event.action for event in events}
    assert "agents:write" in actions
    assert all(event.workspace_id == "ws_demo" for event in events)


def test_openapi_reference_exposes_scopes_and_omits_internal_routes(
    anonymous_client: TestClient,
) -> None:
    response = anonymous_client.get("/api/v1/openapi.json")
    assert response.status_code == 200
    schema = response.json()
    paths = schema["paths"]

    # Supported operations carry their scope.
    agents = paths["/api/v1/agents"]["get"]
    assert agents["x-oneone-scope"] == "agents:read"
    assert paths["/api/v1/agents/{agent_id}/publish"]["post"]["x-oneone-scope"] == "agents:publish"
    assert paths["/api/v1/auth/me"]["get"]["x-oneone-any-key"] is True
    assert paths["/api/v1/knowledge/search"]["post"]["x-oneone-scope"] == "knowledge:read"
    assert paths["/api/v1/analytics/overview"]["get"]["x-oneone-scope"] == "analytics:read"
    dispatch = paths["/api/v1/campaigns/{campaign_id}/run"]["post"]
    assert dispatch["x-oneone-scope"] == "campaigns:dispatch"

    # Unclassified operations must never appear in the reference.
    for internal in (
        "/api/v1/telephony/twilio/voice",
        "/api/v1/runtime/sessions",
        "/api/v1/license/state",
        "/api/v1/auth/api-keys",
        "/api/v1/data/export",
    ):
        assert internal not in paths, internal

    # Every advertised operation is either scoped or explicitly any-key.
    for template, operations in paths.items():
        for method, operation in operations.items():
            assert "x-oneone-scope" in operation or operation.get("x-oneone-any-key"), (
                f"{method} {template} has no scope"
            )


def test_scope_catalog_lists_presets_and_scopes(client: TestClient) -> None:
    catalog = client.get("/api/v1/auth/api-keys/catalog")
    assert catalog.status_code == 200
    body = catalog.json()
    assert body["default_preset"] == "agent-builder"
    preset = next(item for item in body["presets"] if item["id"] == "agent-builder")
    assert preset["ttl_days"] == 7
    assert "agents:publish" not in preset["scopes"]
    assert "workflow:write" in preset["scopes"]
    scope_names = {item["name"] for item in body["scopes"]}
    assert {"agents:read", "workflow:write", "webhooks:write", "tests:run"} <= scope_names


class _Receiver(BaseHTTPRequestHandler):
    captured: list[dict] = []

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        type(self).captured.append(
            {
                "body": body,
                "signature": self.headers.get("X-OneOne-Signature", ""),
                "delivery": self.headers.get("X-OneOne-Delivery", ""),
            }
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok":true}')

    def log_message(self, *args: object) -> None:
        return


def test_scoped_webhook_subscription_and_signature(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, engine
) -> None:
    monkeypatch.setattr("app.webhooks.get_settings", lambda: Settings(allow_private_webhooks=True))
    captured: list[dict] = []
    handler = type("Receiver", (_Receiver,), {"captured": captured})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        key = create_key(
            client,
            name="hooks",
            key_type="scoped",
            scopes=["webhooks:read", "webhooks:write"],
        )
        headers = bearer(key["secret"])
        port = server.server_address[1]
        created = client.post(
            "/api/v1/webhooks",
            json={
                "id": "wh_key",
                "url": f"http://127.0.0.1:{port}/receiver",
                "events": ["contact.created"],
            },
            headers=headers,
        )
        assert created.status_code == 201, created.text

        # Signing-secret access stays interactive-only.
        assert client.get("/api/v1/webhooks/signing-secret", headers=headers).status_code == 403

        # The secret is available to the session; verify the delivery signature.
        secret = client.get("/api/v1/webhooks/signing-secret").json()["secret"]
        queued = client.post("/api/v1/webhooks/wh_key/test", headers=headers)
        assert queued.status_code == 202, queued.text
        job = queued.json()["delivery"]
        assert job["status"] == "queued"
        assert not captured
        assert process_delivery_job(job["id"], "ws_demo", engine=engine)["status"] == "succeeded"
        assert len(captured) == 1
        timestamp, digest = captured[0]["signature"].split(",")
        ts = timestamp.split("=")[1]
        assert abs(int(ts) - int(datetime.now(UTC).timestamp())) < 60
        expected = hmac.new(
            secret.encode(), f"{ts}.{captured[0]['body'].decode()}".encode(), hashlib.sha256
        ).hexdigest()
        assert digest == f"v1={expected}"
        assert json.loads(captured[0]["body"])["type"] == "webhook.test"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
