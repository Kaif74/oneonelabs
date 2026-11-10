"""HTTP + WebSocket wiring smoke test against an explicitly started local verification app.

Never calls an external provider. Uses a disposable account with intentionally fake credentials.
"""

import json
import sys
from uuid import uuid4

import httpx
from websockets.sync.client import connect

base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:3101"
if not base.startswith("http://127.0.0.1:"):
    raise SystemExit(
        "This smoke test is restricted to the local verification installation"
    )

with httpx.Client(base_url=base, timeout=60, headers={"origin": base}) as client:
    result = client.post(
        "/api/v1/auth/register",
        json={
            "name": "Local QA",
            "workspace_name": "Disposable verification",
            "email": f"qa-{uuid4().hex}@example.invalid",
            "password": f"Qa-Only-{uuid4().hex}!",
        },
    )
    assert result.status_code == 201, result.text
    assert "HttpOnly" in result.headers["set-cookie"]
    agent = client.post("/api/v1/agents", json={"name": "Verification agent"})
    assert agent.status_code == 201, agent.text
    agent_id = agent.json()["id"]
    # Reject private endpoints through the real frontend proxy.
    blocked = client.post(
        "/api/v1/provider-connections",
        json={
            "name": "Blocked endpoint",
            "kind": "llm",
            "endpoint": "https://169.254.169.254",
            "model": "test",
            "api_key": "intentionally-fake-qa-key",
        },
    )
    assert (
        blocked.status_code == 422 and "intentionally-fake-qa-key" not in blocked.text
    )
    session = client.post(
        "/api/v1/runtime/sessions", json={"agent_id": agent_id, "preview": True}
    )
    assert session.status_code == 201, session.text
    session_id = session.json()["id"]
    issued = client.post(
        f"/api/v1/runtime/sessions/{session_id}/connection-ticket"
    ).json()
    cookie = "; ".join(f"{name}={value}" for name, value in client.cookies.items())
    with connect(
        base.replace("http://", "ws://")
        + f"/api/v1/runtime/sessions/{session_id}/stream",
        origin=base,
        subprotocols=[issued["protocol"], f"ticket.{issued['ticket']}"],
        additional_headers={"Cookie": cookie},
        proxy=None,
        open_timeout=10,
    ) as socket:
        assert json.loads(socket.recv(timeout=10))["type"] == "session.ready"
        socket.send(json.dumps({"type": "ping"}))
        assert json.loads(socket.recv(timeout=10))["type"] == "pong"
        socket.send(json.dumps({"type": "end"}))
        assert json.loads(socket.recv(timeout=10))["session"]["status"] == "ended"
    assert (
        client.get(f"/api/v1/runtime/sessions/{session_id}").json()["status"] == "ended"
    )
print(
    "Same-origin signup, secure cookie, agent creation, endpoint policy, "
    "socket ticket, ping and end passed"
)
