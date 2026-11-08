import json
import threading
from collections.abc import Generator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings


@pytest.fixture(autouse=True)
def allow_private_webhooks(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(allow_private_webhooks=True)
    monkeypatch.setattr("app.tools.get_settings", lambda: settings)


@pytest.fixture()
def webhook_server() -> Generator[dict[str, Any], None, None]:
    class Handler(BaseHTTPRequestHandler):
        requests: list[dict[str, Any]] = []

        def _handle(self) -> None:
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length) if length else b""
            type(self).requests.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "body": body.decode("utf-8"),
                    "authorization": self.headers.get("Authorization"),
                    "api_key": self.headers.get("X-API-Key"),
                }
            )

            if self.path.startswith("/fail"):
                status_code = 500
                payload: dict[str, Any] = {"error": "upstream failure"}
            else:
                status_code = 200
                payload = {
                    "method": self.command,
                    "path": self.path,
                    "body": body.decode("utf-8"),
                }

            data = json.dumps(payload).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = _handle
        do_POST = _handle
        do_PATCH = _handle

        def log_message(self, *_: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield {
            "url": f"http://127.0.0.1:{server.server_port}",
            "requests": Handler.requests,
        }
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_list_filter_and_stats(client: TestClient) -> None:
    listing = client.get("/api/v1/tools")
    assert listing.status_code == 200
    body = listing.json()
    assert body["total"] == 7
    assert body["items"][0]["name"] == "check_availability"
    assert body["items"][0]["agent_names"] == ["Hotel Reservation Agent"]

    webhooks = client.get("/api/v1/tools", params={"kind": "webhook"}).json()
    assert webhooks["total"] == 4

    builtins = client.get("/api/v1/tools", params={"kind": "system"}).json()
    assert builtins["total"] == 3

    search = client.get("/api/v1/tools", params={"q": "create_booking"}).json()
    assert search["total"] == 1
    assert search["items"][0]["name"] == "create_booking"

    assigned = client.get("/api/v1/tools", params={"agent_id": "support-triage-agent"}).json()
    assert assigned["total"] == 4
    assert {item["name"] for item in assigned["items"]} == {
        "send_confirmation",
        "transfer_to_human",
        "end_call",
        "detect_voicemail",
    }

    stats = client.get("/api/v1/tools/stats").json()
    assert stats["tools"] == 7
    assert stats["webhooks"] == 4
    assert stats["system"] == 3
    assert stats["calls"] == 8
    assert stats["successes"] == 7
    assert stats["errors"] == 1
    assert stats["success_rate"] == 87.5
    assert stats["last_24h_calls"] >= 5

    calls = client.get("/api/v1/tools/calls")
    assert calls.status_code == 200
    assert calls.json()["total"] == 8
    assert calls.json()["items"][0]["tool_name"] == "check_availability"


def test_create_and_execute_webhook_with_auth(
    client: TestClient, webhook_server: dict[str, Any]
) -> None:
    secret = "super-secret-token"
    created = client.post(
        "/api/v1/tools",
        json={
            "name": "echo_guest",
            "method": "POST",
            "endpoint": f"{webhook_server['url']}/echo/{{guest_id}}",
            "description": "Echo a guest payload.",
            "parameters": {
                "type": "object",
                "properties": {
                    "guest_id": {"type": "string"},
                    "name": {"type": "string"},
                },
                "required": ["guest_id", "name"],
            },
            "auth_type": "bearer",
            "auth_secret": secret,
            "timeout_seconds": 5,
            "max_retries": 0,
            "agent_ids": ["hotel-reservation-agent"],
        },
    )
    assert created.status_code == 201
    tool = created.json()
    tool_id = tool["id"]
    assert tool_id == "tool_echo_guest"
    assert tool["has_auth"] is True
    assert tool["auth_type"] == "bearer"
    assert secret not in created.text

    tested = client.post(
        f"/api/v1/tools/{tool_id}/test",
        json={
            "arguments": {"guest_id": "abc 123", "name": "Sarah"},
            "agent_id": "hotel-reservation-agent",
        },
    )
    assert tested.status_code == 200
    call = tested.json()
    assert call["status"] == "success"
    assert call["status_code"] == 200
    assert call["attempts"] == 1
    assert call["response_json"]["method"] == "POST"
    assert call["response_json"]["path"].startswith("/echo/abc")
    assert json.loads(call["response_json"]["body"]) == {"name": "Sarah"}

    request = webhook_server["requests"][-1]
    assert request["authorization"] == f"Bearer {secret}"
    assert request["method"] == "POST"

    detail = client.get(f"/api/v1/tools/{tool_id}").json()
    assert detail["usage_count"] == 1
    assert detail["error_count"] == 0
    assert detail["status"] == "ready"
    assert detail["last_called_at"] is not None
    assert secret not in json.dumps(detail)

    tool_calls = client.get(f"/api/v1/tools/{tool_id}/calls").json()
    assert tool_calls["total"] == 1
    assert tool_calls["items"][0]["id"] == call["id"]

    disabled = client.patch(f"/api/v1/tools/{tool_id}", json={"status": "disabled"})
    assert disabled.status_code == 200
    blocked = client.post(f"/api/v1/tools/{tool_id}/test", json={"arguments": {}})
    assert blocked.status_code == 409

    deleted = client.delete(f"/api/v1/tools/{tool_id}")
    assert deleted.status_code == 204
    assert client.get(f"/api/v1/tools/{tool_id}").status_code == 404
    remaining = client.get("/api/v1/tools/calls", params={"tool_id": tool_id}).json()
    assert remaining["total"] == 0


def test_webhook_retries_and_records_failure(
    client: TestClient, webhook_server: dict[str, Any]
) -> None:
    created = client.post(
        "/api/v1/tools",
        json={
            "name": "flaky_webhook",
            "method": "POST",
            "endpoint": f"{webhook_server['url']}/fail",
            "parameters": {"type": "object"},
            "timeout_seconds": 5,
            "max_retries": 1,
        },
    )
    assert created.status_code == 201
    tool_id = created.json()["id"]

    tested = client.post(f"/api/v1/tools/{tool_id}/test", json={"arguments": {}})
    assert tested.status_code == 200
    call = tested.json()
    assert call["status"] == "error"
    assert call["status_code"] == 500
    assert call["attempts"] == 2
    assert call["error"] == "HTTP 500"
    assert call["response_json"] == {"error": "upstream failure"}
    assert len(webhook_server["requests"]) == 2

    detail = client.get(f"/api/v1/tools/{tool_id}").json()
    assert detail["status"] == "error"
    assert detail["usage_count"] == 1
    assert detail["error_count"] == 1


def test_argument_validation_and_assignment(
    client: TestClient, webhook_server: dict[str, Any]
) -> None:
    missing_required = client.post(
        "/api/v1/tools/tool_check_availability/test",
        json={"arguments": {"check_in": "2026-10-30"}},
    )
    assert missing_required.status_code == 422
    assert "check_out" in missing_required.json()["detail"]

    created = client.post(
        "/api/v1/tools",
        json={
            "name": "path_echo",
            "method": "GET",
            "endpoint": f"{webhook_server['url']}/echo/{{guest_id}}",
            "parameters": {"type": "object"},
        },
    )
    assert created.status_code == 201
    tool_id = created.json()["id"]

    missing_path = client.post(f"/api/v1/tools/{tool_id}/test", json={"arguments": {}})
    assert missing_path.status_code == 422
    assert "Missing path parameter 'guest_id'" in missing_path.json()["detail"]

    forbidden = client.post(
        "/api/v1/tools/tool_check_availability/test",
        json={
            "arguments": {"check_in": "2026-10-30", "check_out": "2026-11-01"},
            "agent_id": "support-triage-agent",
        },
    )
    assert forbidden.status_code == 403

    unknown_agent = client.post(
        f"/api/v1/tools/{tool_id}/test",
        json={"arguments": {"guest_id": "abc"}, "agent_id": "missing-agent"},
    )
    assert unknown_agent.status_code == 404

    assigned = client.put(
        f"/api/v1/tools/{tool_id}/agents",
        json={"agent_ids": ["support-triage-agent"]},
    )
    assert assigned.status_code == 200
    assert assigned.json()["agent_names"] == ["Support Triage Agent"]

    bad_assignment = client.put(
        f"/api/v1/tools/{tool_id}/agents",
        json={"agent_ids": ["missing-agent"]},
    )
    assert bad_assignment.status_code == 422
    assert "Unknown agent ids" in bad_assignment.json()["detail"]


def test_system_tool_execution_and_schema(client: TestClient) -> None:
    transferred = client.post(
        "/api/v1/tools/tool_transfer/test",
        json={
            "arguments": {"department": "Front desk manager"},
            "agent_id": "hotel-reservation-agent",
        },
    )
    assert transferred.status_code == 200
    call = transferred.json()
    assert call["status"] == "error"
    assert call["status_code"] is None
    assert call["request_method"] == "-"
    assert call["response_json"] is None
    assert "unavailable" in call["error"]

    voicemail = client.post(
        "/api/v1/tools/tool_voicemail/test",
        json={"arguments": {"result": "human"}},
    )
    assert voicemail.status_code == 200
    voicemail_call = voicemail.json()
    assert voicemail_call["status"] == "error"
    assert voicemail_call["response_json"] is None
    assert "unavailable" in voicemail_call["error"]

    invalid = client.post(
        "/api/v1/tools/tool_end_call/test",
        json={"arguments": {"reason": 42}},
    )
    assert invalid.status_code == 422
    assert "reason" in invalid.json()["detail"]


def test_create_and_update_validation(client: TestClient, webhook_server: dict[str, Any]) -> None:
    duplicate = client.post(
        "/api/v1/tools",
        json={"name": "check_availability", "endpoint": "https://example.com"},
    )
    assert duplicate.status_code == 409

    bad_endpoint = client.post(
        "/api/v1/tools",
        json={"name": "bad_endpoint", "endpoint": "ftp://example.com/hook"},
    )
    assert bad_endpoint.status_code == 422
    assert "http(s)" in bad_endpoint.json()["detail"]

    bad_system = client.post(
        "/api/v1/tools",
        json={
            "name": "custom_system_tool",
            "kind": "system",
            "method": "-",
            "endpoint": "Not a built-in",
        },
    )
    assert bad_system.status_code == 422
    assert "must be one of" in bad_system.json()["detail"]

    missing_secret = client.post(
        "/api/v1/tools",
        json={
            "name": "needs_auth",
            "endpoint": f"{webhook_server['url']}/echo",
            "auth_type": "bearer",
        },
    )
    assert missing_secret.status_code == 422
    assert "auth_secret" in missing_secret.json()["detail"]

    bad_schema = client.post(
        "/api/v1/tools",
        json={
            "name": "bad_schema",
            "endpoint": f"{webhook_server['url']}/echo",
            "parameters": {"type": "object", "properties": {"guest": {"type": "nope"}}},
        },
    )
    assert bad_schema.status_code == 422
    assert "Invalid parameter schema" in bad_schema.json()["detail"]

    unknown_agent = client.post(
        "/api/v1/tools",
        json={
            "name": "orphan_tool",
            "endpoint": f"{webhook_server['url']}/echo",
            "agent_ids": ["missing-agent"],
        },
    )
    assert unknown_agent.status_code == 422

    created = client.post(
        "/api/v1/tools",
        json={
            "name": "rotating_key",
            "endpoint": f"{webhook_server['url']}/echo",
            "auth_type": "api_key",
            "auth_header_name": "X-API-Key",
            "auth_secret": "first-key",
        },
    )
    assert created.status_code == 201
    tool_id = created.json()["id"]
    assert created.json()["has_auth"] is True

    rotated = client.patch(
        f"/api/v1/tools/{tool_id}",
        json={"auth_type": "none"},
    )
    assert rotated.status_code == 200
    assert rotated.json()["has_auth"] is False
    assert rotated.json()["auth_header_name"] == ""

    renamed = client.patch(
        f"/api/v1/tools/{tool_id}",
        json={"name": "check_availability"},
    )
    assert renamed.status_code == 409

    flagged = client.patch(
        f"/api/v1/tools/{tool_id}",
        json={"headers": {"X-Note": "bad\nvalue"}},
    )
    assert flagged.status_code == 422
    assert "newline" in flagged.json()["detail"]
