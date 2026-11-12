"""HTTP API tests for the licensing service."""

from __future__ import annotations

from license_service.api import create_app
from license_service.service import hash_token

INSTALLATION = "inst_" + "d" * 32
ADMIN = {"Authorization": "Bearer test-admin-token-0123456789abcdef"}


def _activate(client, token, installation=INSTALLATION, request_id="req-api-0001"):
    return client.post(
        "/api/v1/activate",
        json={"token": token, "installation_id": installation, "request_id": request_id},
    )


def test_healthz_ok(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["keyring"] == "ok"


def test_healthz_reports_missing_keyring(settings, engine):
    bare = create_app(
        settings=settings.model_copy(update={"signing_keyring_file": ""}),
        engine=engine,
        keyring=None,
    )
    from fastapi.testclient import TestClient

    with TestClient(bare) as bare_client:
        response = bare_client.get("/healthz")
    assert response.status_code == 503
    assert response.json()["keyring"] == "unavailable"


def test_activate_and_replay_via_api(client, service):
    issued = service.issue_pass(7)
    first = _activate(client, issued.token)
    assert first.status_code == 200
    body = first.json()
    assert body["replayed"] is False
    assert body["expires_at"].endswith("Z")
    assert issued.token not in first.text
    assert hash_token(issued.token) not in first.text
    assert first.headers["cache-control"] == "no-store"

    replay = _activate(client, issued.token, request_id="req-api-0002")
    assert replay.status_code == 200
    assert replay.json()["entitlement_id"] == body["entitlement_id"]
    assert replay.json()["replayed"] is True
    assert replay.json()["expires_at"] == body["expires_at"]


def test_second_pass_requires_renewal(client, service):
    first = service.issue_pass(7)
    assert _activate(client, first.token).status_code == 200
    second = service.issue_pass(7)
    response = _activate(client, second.token, request_id="req-api-0003")
    assert response.status_code == 409
    assert response.json()["code"] == "renewal_required"


def test_renew_extends_via_api(client, service, clock):
    first = service.issue_pass(7)
    original = _activate(client, first.token).json()
    clock.advance(days=1)
    renewal = service.issue_pass(7)
    response = client.post(
        "/api/v1/renew",
        json={
            "token": renewal.token,
            "installation_id": INSTALLATION,
            "request_id": "req-api-0004",
        },
    )
    assert response.status_code == 200
    assert response.json()["expires_at"] > original["expires_at"]
    assert response.json()["renewed_from"] == original["entitlement_id"]


def test_unknown_token_and_revoked_pass(client, service):
    response = _activate(client, "oneone_act_" + "A" * 43)
    assert response.status_code == 404
    assert response.json()["code"] == "invalid_token"

    issued = service.issue_pass(7)
    service.revoke_pass(issued.pass_id, "test")
    revoked = _activate(client, issued.token)
    assert revoked.status_code == 410
    assert revoked.json()["code"] == "pass_revoked"


def test_validation_errors_do_not_echo_the_token(client):
    secret = "oneone_act_" + "S" * 43
    response = client.post(
        "/api/v1/activate",
        json={"token": secret, "installation_id": "inst_" + "e" * 32},
    )
    assert response.status_code == 422
    assert secret not in response.text
    assert "S" * 43 not in response.text


def test_extra_fields_are_rejected(client, service):
    issued = service.issue_pass(7)
    response = client.post(
        "/api/v1/activate",
        json={
            "token": issued.token,
            "installation_id": INSTALLATION,
            "request_id": "req-api-0005",
            "extra": "nope",
        },
    )
    assert response.status_code == 422


def test_body_size_limit(settings, keyring, engine):
    from fastapi.testclient import TestClient

    small = create_app(
        settings=settings.model_copy(update={"max_request_bytes": 1024}),
        engine=engine,
        keyring=keyring,
    )
    with TestClient(small) as small_client:
        response = small_client.post(
            "/api/v1/activate",
            json={
                "token": "oneone_act_" + "A" * 43,
                "installation_id": INSTALLATION,
                "request_id": "req-api-0006",
                "padding": "x" * 4096,
            },
        )
    assert response.status_code == 413


def test_rate_limit(settings, keyring, engine, service):
    from fastapi.testclient import TestClient

    issued = service.issue_pass(7)
    limited = create_app(
        settings=settings.model_copy(update={"activation_rate_limit": 1}),
        engine=engine,
        keyring=keyring,
    )
    with TestClient(limited) as limited_client:
        first = limited_client.post(
            "/api/v1/activate",
            json={
                "token": issued.token,
                "installation_id": INSTALLATION,
                "request_id": "req-api-0007",
            },
        )
        second = limited_client.post(
            "/api/v1/activate",
            json={
                "token": issued.token,
                "installation_id": INSTALLATION,
                "request_id": "req-api-0008",
            },
        )
    assert first.status_code == 200
    assert second.status_code == 429


def test_admin_endpoints_require_token(client, service):
    assert client.post("/admin/v1/passes", json={"days": 7}).status_code == 401
    wrong = client.post(
        "/admin/v1/passes",
        json={"days": 7},
        headers={"Authorization": "Bearer wrong-token-0000000000000000"},
    )
    assert wrong.status_code == 401
    assert wrong.json()["code"] == "unauthorized"


def test_admin_issuance_list_and_revoke(client):
    issued = client.post("/admin/v1/passes", json={"days": 7, "note": "pilot"}, headers=ADMIN)
    assert issued.status_code == 200
    payload = issued.json()
    assert payload["token"].startswith("oneone_act_")
    assert payload["days"] == 7
    assert issued.headers["cache-control"] == "no-store"

    listing = client.get("/admin/v1/passes", headers=ADMIN)
    assert listing.status_code == 200
    assert payload["token"] not in listing.text
    assert hash_token(payload["token"]) not in listing.text
    assert "token_hash" not in listing.text

    detail = client.get(f"/admin/v1/passes/{payload['pass_id']}", headers=ADMIN)
    assert detail.status_code == 200
    assert "token_hash" not in detail.text

    revoked = client.post(
        f"/admin/v1/passes/{payload['pass_id']}/revoke",
        json={"reason": "pilot ended"},
        headers=ADMIN,
    )
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "revoked"

    activation = _activate(client, payload["token"])
    assert activation.status_code == 410

    installation = client.get(f"/admin/v1/installations/{INSTALLATION}", headers=ADMIN)
    assert installation.status_code == 404


def test_admin_invalid_days_rejected(client):
    response = client.post("/admin/v1/passes", json={"days": 9}, headers=ADMIN)
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_days"


def test_admin_installation_report(client, service):
    issued = service.issue_pass(7)
    result = _activate(client, issued.token).json()
    response = client.get(f"/admin/v1/installations/{INSTALLATION}", headers=ADMIN)
    assert response.status_code == 200
    assert response.json()["current_entitlement_id"] == result["entitlement_id"]
