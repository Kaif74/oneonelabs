import hashlib
import hmac
import json
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings

CAPTURED: list[dict] = []


@pytest.fixture(autouse=True)
def stable_webhook_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    # Seed deliveries are relative to now, while the API window begins at UTC
    # midnight six days ago. Pin both clocks so counts do not depend on CI's hour.
    fixed = datetime(2026, 11, 21, 12, tzinfo=UTC)
    monkeypatch.setattr("app.seed.utcnow", lambda: fixed)
    monkeypatch.setattr("app.api.routes.webhooks.utcnow", lambda: fixed)


@pytest.fixture(autouse=True)
def allow_private_webhooks(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(allow_private_webhooks=True)
    monkeypatch.setattr("app.webhooks.get_settings", lambda: settings)


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        CAPTURED.append(
            {
                "body": body,
                "signature": self.headers.get("X-OneOne-Signature", ""),
                "event": self.headers.get("X-OneOne-Event", ""),
            }
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"received":true}')

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


def test_webhook_inventory_and_secret(client: TestClient) -> None:
    listing = client.get("/api/v1/webhooks")
    assert listing.status_code == 200
    body = listing.json()
    assert body["total"] == 2
    endpoints = {item["id"]: item for item in body["items"]}
    assert endpoints["wh_events"]["health"] == "healthy"
    assert endpoints["wh_events"]["deliveries_7d"] == 22
    assert endpoints["wh_crm"]["health"] == "failing"
    assert endpoints["wh_crm"]["failure_count"] == 3

    stats = client.get("/api/v1/webhooks/stats").json()
    assert stats["endpoints"] == 2
    assert stats["active"] == 2
    assert stats["failing"] == 1
    assert stats["deliveries_7d"] == 32
    assert 90 <= stats["success_rate"] < 91

    events = client.get("/api/v1/webhooks/events").json()
    assert len(events) == 8
    assert {"conversation.ended", "tool.failed", "contact.created"} <= {
        event["id"] for event in events
    }

    secret = client.get("/api/v1/webhooks/signing-secret").json()["secret"]
    assert secret.startswith("whsec_")
    rotated = client.post("/api/v1/webhooks/signing-secret/rotate").json()["secret"]
    assert rotated.startswith("whsec_")
    assert rotated != secret


def test_create_update_and_delete_endpoint(client: TestClient) -> None:
    payload = {
        "id": "wh_qa",
        "url": "https://example.com/hooks/qa",
        "description": "QA receiver",
        "events": ["conversation.ended", "tool.failed"],
        "max_retries": 1,
    }
    created = client.post("/api/v1/webhooks", json=payload)
    assert created.status_code == 201
    endpoint = created.json()
    assert endpoint["id"] == "wh_qa"
    assert endpoint["events"] == ["conversation.ended", "tool.failed"]
    assert endpoint["status"] == "active"
    assert endpoint["health"] == "healthy"
    assert endpoint["deliveries_7d"] == 0

    duplicate = client.post("/api/v1/webhooks", json=payload)
    assert duplicate.status_code == 409

    updated = client.patch(
        "/api/v1/webhooks/wh_qa",
        json={"status": "paused", "events": ["contact.created"], "description": "Paused CRM"},
    )
    assert updated.status_code == 200
    assert updated.json()["status"] == "paused"
    assert updated.json()["events"] == ["contact.created"]

    filtered = client.get("/api/v1/webhooks", params={"status": "paused"}).json()
    assert filtered["total"] == 1

    deleted = client.delete("/api/v1/webhooks/wh_qa")
    assert deleted.status_code == 204
    assert client.get("/api/v1/webhooks/wh_qa").status_code == 404


def test_webhook_validation(client: TestClient) -> None:
    unknown = client.post(
        "/api/v1/webhooks",
        json={
            "url": "https://example.com/hooks/test",
            "events": ["conversation.exploded"],
        },
    )
    assert unknown.status_code == 422

    bad_url = client.post(
        "/api/v1/webhooks",
        json={"url": "ftp://example.com/hook", "events": ["tool.failed"]},
    )
    assert bad_url.status_code == 422


def test_test_delivery_signs_and_records(client: TestClient) -> None:
    CAPTURED.clear()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        secret = client.get("/api/v1/webhooks/signing-secret").json()["secret"]
        port = server.server_address[1]
        created = client.post(
            "/api/v1/webhooks",
            json={
                "id": "wh_local",
                "url": f"http://127.0.0.1:{port}/receiver",
                "events": ["contact.created"],
            },
        )
        assert created.status_code == 201

        result = client.post("/api/v1/webhooks/wh_local/test")
        assert result.status_code == 200
        delivery = result.json()["delivery"]
        assert delivery["status"] == "success"
        assert delivery["status_code"] == 200
        assert delivery["attempts"] == 1

        assert len(CAPTURED) == 1
        captured = CAPTURED[0]
        assert captured["event"] == "webhook.test"
        envelope = json.loads(captured["body"])
        assert envelope["type"] == "webhook.test"
        assert envelope["data"]["test"] is True
        timestamp, digest = captured["signature"].split(",")
        expected = hmac.new(
            secret.encode(),
            f"{timestamp.split('=')[1]}.{captured['body'].decode()}".encode(),
            hashlib.sha256,
        ).hexdigest()
        assert digest == f"v1={expected}"

        deliveries = client.get("/api/v1/webhooks/wh_local/deliveries").json()
        assert deliveries["total"] == 1
        assert deliveries["items"][0]["event"] == "webhook.test"

        refreshed = client.get("/api/v1/webhooks/wh_local").json()
        assert refreshed["deliveries_7d"] == 1
        assert refreshed["success_rate"] == 100
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
