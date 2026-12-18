import base64
import json
import socket

import pytest
from fastapi.testclient import TestClient

from app import integrations
from app.core.db import TenantSession
from app.integrations import IntegrationCheckError
from app.models import Integration
from tests.conftest import ACME_WORKSPACE_ID, DEMO_WORKSPACE_ID, TEST_PASSWORD, VIEWER_EMAIL

ZENDESK_AUTH = "Basic " + base64.b64encode(
    b"agent@acme.com/token:zd-token"
).decode("ascii")


def _create_integration(
    client: TestClient,
    provider: str,
    credentials: dict[str, str],
    config: dict[str, object] | None = None,
) -> dict[str, object]:
    created = client.post(
        "/api/v1/integrations",
        json={
            "provider": provider,
            "name": f"{provider} integration",
            "config": config or {},
            "credentials": credentials,
        },
    )
    assert created.status_code == 201, created.text
    return created.json()


def _install_fake_http(
    monkeypatch,
    routes: dict[str, dict[str, object]],
    calls: list[dict[str, object]],
    *,
    status_code: int = 200,
) -> None:
    """Replace httpx.Client with a deterministic provider transport."""

    class FakeResponse:
        def __init__(self, payload: dict[str, object]) -> None:
            self._payload = payload
            self.status_code = status_code

        def json(self) -> dict[str, object]:
            return self._payload

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> bool:
            return False

        def request(self, method, url, headers, **kwargs):
            body = kwargs.get("json")
            calls.append(
                {
                    "method": method,
                    "url": url,
                    "headers": headers,
                    "json": body,
                }
            )
            if url not in routes:
                raise AssertionError(f"unexpected provider URL: {url}")
            return FakeResponse(routes[url])

    monkeypatch.setattr("app.integrations.httpx.Client", FakeClient)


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


def test_successful_sync_persists_real_counts_and_endpoints(
    client: TestClient, monkeypatch
) -> None:
    integration = _create_integration(
        client, "slack", {"token": "xoxb-sync-token"}
    )
    calls: list[dict[str, object]] = []
    _install_fake_http(
        monkeypatch,
        {
            "https://slack.com/api/users.list?limit=200": {
                "ok": True,
                "members": [{"id": "U1"}, {"id": "U2"}],
            },
            "https://slack.com/api/conversations.list?limit=200"
            "&types=public_channel,private_channel": {
                "ok": True,
                "channels": [{"id": "C1"}],
            },
        },
        calls,
    )

    response = client.post(f"/api/v1/integrations/{integration['id']}/sync")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sync"]["ok"] is True
    assert body["sync"]["provider"] == "slack"
    assert body["sync"]["counts"] == {"users": 2, "channels": 1}
    assert body["sync"]["error"] is None
    assert body["sync"]["duration_ms"] >= 0
    assert body["sync"]["finished_at"]
    assert body["integration"]["status"] == "connected"
    assert body["integration"]["last_synced_at"] is not None

    persisted = body["integration"]["config"]["last_sync"]
    assert persisted["ok"] is True
    assert persisted["counts"] == {"users": 2, "channels": 1}
    # Raw provider payloads and credentials must never be persisted.
    serialized = json.dumps(persisted)
    assert "members" not in serialized
    assert "xoxb-sync-token" not in serialized
    assert "xoxb-sync-token" not in response.text

    fetched = client.get(f"/api/v1/integrations/{integration['id']}/sync")
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["sync"]["counts"] == {"users": 2, "channels": 1}

    assert calls[0]["method"] == "GET"
    assert calls[0]["url"] == "https://slack.com/api/users.list?limit=200"
    assert calls[0]["headers"] == {"Authorization": "Bearer xoxb-sync-token"}
    assert calls[1]["url"] == (
        "https://slack.com/api/conversations.list?limit=200"
        "&types=public_channel,private_channel"
    )


@pytest.mark.parametrize(
    (
        "provider",
        "credentials",
        "config",
        "routes",
        "expected_counts",
        "expected_auth",
    ),
    [
        (
            "hubspot",
            {"token": "hs-token"},
            {},
            {
                "https://api.hubapi.com/crm/v3/objects/contacts?limit=100": {
                    "total": 12,
                    "results": [],
                },
                "https://api.hubapi.com/crm/v3/objects/companies?limit=100": {
                    "total": 4,
                    "results": [],
                },
            },
            {"contacts": 12, "companies": 4},
            "Bearer hs-token",
        ),
        (
            "salesforce",
            {
                "instance_url": "https://example.my.salesforce.com",
                "access_token": "sf-token",
            },
            {},
            {
                "https://example.my.salesforce.com/services/data/v60.0/query"
                "?q=SELECT+COUNT%28%29+FROM+Contact": {
                    "totalSize": 17,
                    "done": True,
                    "records": [],
                }
            },
            {"contacts": 17},
            "Bearer sf-token",
        ),
        (
            "zendesk",
            {
                "subdomain": "acme",
                "email": "agent@acme.com",
                "api_token": "zd-token",
            },
            {},
            {
                "https://acme.zendesk.com/api/v2/tickets/count.json": {
                    "count": {"value": 25}
                },
                "https://acme.zendesk.com/api/v2/users/count.json": {
                    "count": {"value": 8}
                },
            },
            {"tickets": 25, "users": 8},
            ZENDESK_AUTH,
        ),
        (
            "intercom",
            {"token": "ic-token"},
            {},
            {
                "https://api.intercom.io/contacts?per_page=1": {
                    "total_count": 42,
                    "data": [],
                }
            },
            {"contacts": 42},
            "Bearer ic-token",
        ),
        (
            "stripe",
            {"secret_key": "sk-test"},
            {},
            {
                "https://api.stripe.com/v1/customers?limit=100": {
                    "data": [{"id": "cus_1"}, {"id": "cus_2"}],
                    "has_more": False,
                }
            },
            {"customers": 2},
            "Bearer sk-test",
        ),
        (
            "notion",
            {"token": "notion-token"},
            {},
            {
                "https://api.notion.com/v1/search": {
                    "results": [{"id": "page_1"}],
                    "has_more": False,
                },
                "https://api.notion.com/v1/users?page_size=100": {
                    "results": [{"id": "user_1"}, {"id": "user_2"}]
                },
            },
            {"pages": 1, "users": 2},
            "Bearer notion-token",
        ),
    ],
)
def test_provider_sync_uses_real_endpoints_and_auth(
    client: TestClient,
    monkeypatch,
    provider: str,
    credentials: dict[str, str],
    config: dict[str, object],
    routes: dict[str, dict[str, object]],
    expected_counts: dict[str, int],
    expected_auth: str,
) -> None:
    if provider in {"salesforce", "custom", "webhook"}:
        monkeypatch.setattr(
            "app.integrations.ensure_allowed_url", lambda url, **_: url
        )
    integration = _create_integration(client, provider, credentials, config)
    calls: list[dict[str, object]] = []
    _install_fake_http(monkeypatch, routes, calls)

    response = client.post(f"/api/v1/integrations/{integration['id']}/sync")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sync"]["ok"] is True, body
    assert body["sync"]["counts"] == expected_counts
    assert body["integration"]["status"] == "connected"
    assert body["integration"]["config"]["last_sync"]["counts"] == expected_counts
    assert {call["url"] for call in calls} == set(routes)
    for call in calls:
        assert call["headers"]["Authorization"] == expected_auth

    if provider == "notion":
        assert all(
            call["headers"].get("Notion-Version") == "2022-06-28"
            for call in calls
        )
        search = next(
            call
            for call in calls
            if call["url"] == "https://api.notion.com/v1/search"
        )
        assert search["method"] == "POST"
        assert search["json"]["filter"] == {
            "property": "object",
            "value": "page",
        }


@pytest.mark.parametrize("provider", ["custom", "webhook"])
def test_custom_sync_reruns_health_url_and_reports_latency(
    client: TestClient, monkeypatch, provider: str
) -> None:
    monkeypatch.setattr(
        "app.integrations.ensure_allowed_url", lambda url, **_: url
    )
    integration = _create_integration(
        client,
        provider,
        {"token": "health-token"},
        {"health_url": "https://hooks.example.com/health"},
    )
    calls: list[dict[str, object]] = []
    _install_fake_http(
        monkeypatch,
        {"https://hooks.example.com/health": {"status": "ok"}},
        calls,
    )

    response = client.post(f"/api/v1/integrations/{integration['id']}/sync")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sync"]["ok"] is True
    assert body["sync"]["counts"]["latency_ms"] >= 0
    assert "ms" in body["sync"]["summary"]
    assert calls == [
        {
            "method": "GET",
            "url": "https://hooks.example.com/health",
            "headers": {"Authorization": "Bearer health-token"},
            "json": None,
        }
    ]


def test_failed_sync_sets_error_and_persists_provider_error(
    client: TestClient, monkeypatch
) -> None:
    integration = _create_integration(
        client, "slack", {"token": "xoxb-rejected-token"}
    )
    calls: list[dict[str, object]] = []
    _install_fake_http(
        monkeypatch,
        {"https://slack.com/api/users.list?limit=200": {}},
        calls,
        status_code=401,
    )

    response = client.post(f"/api/v1/integrations/{integration['id']}/sync")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sync"]["ok"] is False
    assert "401" in body["sync"]["error"]
    assert body["integration"]["status"] == "error"
    assert body["integration"]["last_synced_at"] is None
    persisted = body["integration"]["config"]["last_sync"]
    assert persisted["ok"] is False
    assert "401" in persisted["error"]
    assert persisted["counts"] == {}

    fetched = client.get(f"/api/v1/integrations/{integration['id']}/sync")
    assert fetched.status_code == 200
    assert fetched.json()["sync"]["ok"] is False
    assert "401" in fetched.json()["sync"]["error"]


def test_sync_unknown_provider_fails_explicitly(client: TestClient) -> None:
    integration = _create_integration(
        client, "mystery-crm", {"token": "secret"}
    )

    response = client.post(f"/api/v1/integrations/{integration['id']}/sync")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sync"]["ok"] is False
    assert "not supported" in body["sync"]["error"].lower()
    assert body["integration"]["status"] == "error"
    assert body["integration"]["config"]["last_sync"]["ok"] is False

    fetched = client.get(f"/api/v1/integrations/{integration['id']}/sync")
    assert fetched.status_code == 200
    assert fetched.json()["sync"]["ok"] is False


def test_sync_without_credentials_fails_explicitly(
    client: TestClient, monkeypatch
) -> None:
    integration = _create_integration(client, "hubspot", {})
    calls: list[dict[str, object]] = []
    _install_fake_http(monkeypatch, {}, calls)

    response = client.post(f"/api/v1/integrations/{integration['id']}/sync")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sync"]["ok"] is False
    assert "hubspot token is required" in body["sync"]["error"].lower()
    assert body["integration"]["status"] == "error"
    assert calls == []


def test_get_sync_before_first_run_returns_404(client: TestClient) -> None:
    integration = _create_integration(
        client, "slack", {"token": "xoxb-never-synced"}
    )

    response = client.get(f"/api/v1/integrations/{integration['id']}/sync")
    assert response.status_code == 404
    assert "not been synced" in response.json()["detail"]


@pytest.mark.parametrize(("provider", "credentials", "config", "expected"), [
    ("slack", {}, {}, "Slack token"),
    ("hubspot", {"token": "   "}, {}, "HubSpot token"),
    ("stripe", {"password": "unused"}, {}, "Stripe secret key"),
    ("zendesk", {"email": "fixture@example.test", "token": "not-a-key"}, {
        "subdomain": None,
    }, "Zendesk subdomain"),
    ("salesforce", {"access_token": "not-a-key"}, {"instance_url": "file:///invalid"},
     "Salesforce instance URL"),
    ("custom", {}, {}, "config.health_url"),
    ("custom", {}, {"health_url": "https://example.test:bogus/status"}, "absolute http"),
    ("webhook", {}, {"health_url": "http://[::1]/health"}, "loopback"),
    ("unsupported", {"token": "not-a-key"}, {}, "not supported"),
])
def test_incomplete_integrations_explain_and_never_enter_either_adapter(
    client, monkeypatch, provider, credentials, config, expected,
):
    def forbidden(*_, **__):
        pytest.fail("Not-ready integration tried external I/O or entered an adapter")

    monkeypatch.setattr("app.net.socket.getaddrinfo", forbidden)
    monkeypatch.setattr(integrations, "_request", forbidden)
    if provider in integrations.SUPPORTED_PROVIDERS:
        monkeypatch.setitem(integrations._CHECKERS, provider, forbidden)
        monkeypatch.setitem(integrations._SYNCS, provider, forbidden)
    item = _create_integration(client, provider, credentials, config)
    path = f"/api/v1/integrations/{item['id']}"
    assert item["readiness"]["ready"] is False
    assert expected in item["readiness"]["reason"]
    if provider == "hubspot":
        assert item["has_credentials"] is False

    test = client.post(f"{path}/test")
    assert test.status_code == 200, test.text
    assert test.json()["ok"] is False
    assert test.json()["detail"] == item["readiness"]["reason"]
    sync = client.post(f"{path}/sync")
    assert sync.status_code == 200, sync.text
    assert sync.json()["sync"]["ok"] is False
    assert sync.json()["sync"]["error"] == item["readiness"]["reason"]
    listing = client.get("/api/v1/integrations")
    reloaded = next(i for i in listing.json()["items"] if i["id"] == item["id"])
    assert reloaded["readiness"] == item["readiness"]


@pytest.mark.parametrize("provider", ["custom", "webhook"])
def test_credentialless_health_url_passes_readiness_without_dialing_dns_on_reads(
    client, monkeypatch, provider,
):
    requests, lookups = [], []
    endpoint = "https://health.example.test/status"

    def dns(host, port):
        lookups.append(host)
        assert host == "health.example.test"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 0))]

    monkeypatch.setattr("app.net.socket.getaddrinfo", dns)
    _install_fake_http(monkeypatch, {endpoint: {"status": "ok"}}, requests)
    item = _create_integration(client, provider, {}, {"test_url": endpoint})
    assert item["status"] == "disconnected"
    assert item["has_credentials"] is False
    assert item["readiness"] == {"ready": True, "reason": None}
    path = f"/api/v1/integrations/{item['id']}"
    assert client.get("/api/v1/integrations").status_code == 200
    assert lookups == [] and requests == []

    verify = client.post(f"{path}/test")
    assert verify.status_code == 200 and verify.json()["ok"] is True
    sync = client.post(f"{path}/sync")
    assert sync.status_code == 200 and sync.json()["sync"]["ok"] is True
    assert sync.json()["integration"]["readiness"] == {"ready": True, "reason": None}
    assert lookups == ["health.example.test"] * 2
    assert [(call["method"], call["url"], call["headers"]) for call in requests] == [
        ("GET", endpoint, {}),
        ("GET", endpoint, {}),
    ]


def test_corrupt_credentials_never_escape_and_reload_stays_unready(client, engine, monkeypatch):
    def forbidden(*_, **__):
        pytest.fail("Corrupt credentials must not reach the provider adapter")

    monkeypatch.setitem(integrations._CHECKERS, "slack", forbidden)
    monkeypatch.setitem(integrations._SYNCS, "slack", forbidden)
    item = _create_integration(client, "slack", {"token": "synthetic-token"})
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        record = session.get(Integration, item["id"])
        record.credentials_encrypted = "corrupt-test-ciphertext"
        record.status = "connected"  # Historical status is not proof of current readiness.
        session.add(record)
        session.commit()

    found = next(
        i for i in client.get("/api/v1/integrations").json()["items"] if i["id"] == item["id"]
    )
    assert found["status"] == "connected"
    assert found["readiness"]["ready"] is False
    assert "could not be read" in found["readiness"]["reason"]
    for action in ("test", "sync"):
        response = client.post(f"/api/v1/integrations/{item['id']}/{action}")
        assert response.status_code == 200
        assert "could not be read" in response.text
        assert "corrupt-test-ciphertext" not in response.text
        assert "synthetic-token" not in response.text


def test_ready_integrations_still_deny_anonymous_viewer_and_foreign_workspace(
    client, anonymous_client, monkeypatch,
):
    def forbidden(*_, **__):
        pytest.fail("Unauthorized caller reached a provider adapter")

    monkeypatch.setitem(integrations._CHECKERS, "slack", forbidden)
    monkeypatch.setitem(integrations._SYNCS, "slack", forbidden)
    item = _create_integration(client, "slack", {"bot_token": "synthetic-token"})
    assert item["readiness"]["ready"] is True
    path = f"/api/v1/integrations/{item['id']}"
    for action in ("test", "sync"):
        assert anonymous_client.post(f"{path}/{action}").status_code == 401

    signed = anonymous_client.post(
        "/api/v1/auth/login", json={"email": VIEWER_EMAIL, "password": TEST_PASSWORD},
    )
    assert signed.status_code == 200, signed.text
    view = anonymous_client.get("/api/v1/integrations")
    assert view.status_code == 200
    assert any(i["id"] == item["id"] for i in view.json()["items"])
    for action in ("test", "sync"):
        assert anonymous_client.post(f"{path}/{action}").status_code == 403

    switched = client.post("/api/v1/auth/workspace", json={"workspace_id": ACME_WORKSPACE_ID})
    assert switched.status_code == 200, switched.text
    assert all(i["id"] != item["id"] for i in client.get("/api/v1/integrations").json()["items"])
    for action in ("test", "sync"):
        assert client.post(f"{path}/{action}").status_code == 404


def test_configured_health_url_still_checks_dns_policy_before_any_transport(client, monkeypatch):
    endpoint = "https://fixture.internal.example.test/health"
    lookups = []

    def private_lookup(host, _port):
        lookups.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]

    def forbidden(*_, **__):
        pytest.fail("A private DNS result must stop the adapter before its transport")

    monkeypatch.setattr("app.net.socket.getaddrinfo", private_lookup)
    monkeypatch.setattr(integrations, "_request", forbidden)
    item = _create_integration(client, "custom", {}, {"health_url": endpoint})
    assert item["readiness"] == {"ready": True, "reason": None}
    assert lookups == []
    path = f"/api/v1/integrations/{item['id']}"
    tested = client.post(f"{path}/test").json()
    synced = client.post(f"{path}/sync").json()
    assert tested["ok"] is False
    assert synced["sync"]["ok"] is False
    assert "loopback" in tested["detail"] and "loopback" in synced["sync"]["error"]
    assert lookups == ["fixture.internal.example.test"] * 2
