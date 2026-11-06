from fastapi.testclient import TestClient

from app.integrations import IntegrationCheckError


def test_integration_requires_a_real_connection_test(
    client: TestClient, monkeypatch
) -> None:
    created = client.post(
        "/api/v1/integrations",
        json={
            "provider": "slack",
            "name": "Support Slack",
            "config": {"channel": "#support"},
            "credentials": {"token": "xoxb-test-token"},
        },
    )
    assert created.status_code == 201, created.text
    integration = created.json()
    assert integration["status"] == "disconnected"
    assert integration["has_credentials"] is True

    manual = client.patch(
        f"/api/v1/integrations/{integration['id']}",
        json={"status": "connected"},
    )
    assert manual.status_code == 409
    assert "connection test" in manual.json()["detail"].lower()

    monkeypatch.setattr(
        "app.api.routes.integrations.test_integration",
        lambda item: "Authenticated as support-team",
    )
    tested = client.post(f"/api/v1/integrations/{integration['id']}/test")
    assert tested.status_code == 200, tested.text
    result = tested.json()
    assert result["ok"] is True
    assert result["detail"] == "Authenticated as support-team"
    assert result["integration"]["status"] == "connected"
    assert result["integration"]["last_synced_at"] is not None

    def fail(_item):
        raise IntegrationCheckError("Slack rejected the token: invalid_auth")

    monkeypatch.setattr("app.api.routes.integrations.test_integration", fail)
    failed = client.post(f"/api/v1/integrations/{integration['id']}/test")
    assert failed.status_code == 200
    body = failed.json()
    assert body["ok"] is False
    assert "invalid_auth" in body["detail"]
    assert body["integration"]["status"] == "error"


def test_unknown_providers_fail_explicitly(client: TestClient) -> None:
    created = client.post(
        "/api/v1/integrations",
        json={
            "provider": "mystery-crm",
            "name": "Mystery",
            "credentials": {"token": "secret"},
        },
    )
    assert created.status_code == 201
    integration_id = created.json()["id"]

    tested = client.post(f"/api/v1/integrations/{integration_id}/test")
    assert tested.status_code == 200
    body = tested.json()
    assert body["ok"] is False
    assert "not supported" in body["detail"].lower()
    assert body["integration"]["status"] == "error"


def test_custom_provider_requires_health_url(client: TestClient) -> None:
    created = client.post(
        "/api/v1/integrations",
        json={
            "provider": "custom",
            "name": "Internal service",
            "config": {},
            "credentials": {"token": "secret"},
        },
    )
    integration_id = created.json()["id"]
    tested = client.post(f"/api/v1/integrations/{integration_id}/test")
    assert tested.status_code == 200
    body = tested.json()
    assert body["ok"] is False
    assert "health_url" in body["detail"]
