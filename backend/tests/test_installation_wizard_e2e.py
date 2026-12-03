"""End-to-end guided setup: fresh signup through an observed inbound call.

Chains the real endpoints (registration, owner claim, activation, provider
binding, publication, routing) with deterministic licensing and DB-seeded
carrier state. No live provider or Twilio calls are made.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from sqlmodel import Session

from app.core.config import get_settings
from app.installation_setup import issue_setup_code
from tests.test_installation_wizard import (
    _number,
    _observed_call,
    _start_diagnostic,
    _step,
    _verify,
)


@pytest.fixture(autouse=True)
def _provider_dns(monkeypatch):
    monkeypatch.setattr("app.provider_connections.public_address", lambda _: "93.184.216.34")


def _create_connection(client, *, kind: str) -> dict:
    response = client.post(
        "/api/v1/provider-connections",
        json={
            "name": f"e2e {kind}",
            "kind": kind,
            "endpoint": "https://api.deepgram.com"
            if kind == "speech"
            else "https://api.openai.com/v1",
            "model": "nova-3" if kind == "speech" else "test-model",
            "api_key": "e2e-provider-key",
        },
    )
    assert response.status_code == 201, response.text
    connection = response.json()
    assert connection["status"] == "untested"
    tested = client.post(f"/api/v1/provider-connections/{connection['id']}/test")
    assert tested.status_code == 200, tested.text
    assert tested.json()["status"] == "connected"
    return tested.json()


def test_fresh_signup_to_observed_call(anonymous_client, engine, licensing, monkeypatch):
    email = f"wizard-{uuid4().hex}@example.test"
    password = "Strong-Passw0rd-123"

    registered = anonymous_client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": password,
            "name": "Wizard Owner",
            "workspace_name": "Wizard Workspace",
        },
    )
    assert registered.status_code == 201, registered.text
    workspace_id = registered.json()["workspace"]["id"]

    with Session(engine) as session:
        token, _ = issue_setup_code(session, email=email)

    claimed = anonymous_client.post(
        "/api/v1/installation/setup/claim",
        json={"code": token, "workspace_id": workspace_id},
    )
    assert claimed.status_code == 200, claimed.text

    monkeypatch.setenv("ONEONE_FRONTEND_URL", "https://app.example.test")
    monkeypatch.setenv("ONEONE_COOKIE_SECURE", "true")
    monkeypatch.setenv("ONEONE_ALLOWED_HOSTS", '["app.example.test"]')
    monkeypatch.setenv("ONEONE_TELEPHONY_PUBLIC_BASE_URL", "https://app.example.test")
    get_settings.cache_clear()

    licensing.handler.base = datetime.now(UTC).replace(microsecond=0)
    activated = anonymous_client.post(
        "/api/v1/license/activate", json={"token": "oneone_act_" + "E" * 43}
    )
    assert activated.status_code == 200, activated.text
    assert activated.json()["status"] == "active"

    created = anonymous_client.post(
        "/api/v1/agents",
        json={"name": "Wizard front desk", "status": "active"},
    )
    assert created.status_code == 201, created.text
    agent_id = created.json()["id"]

    def provider_test_response(request):
        assert request.url.path in {"/v1/models", "/v1/projects"}
        return httpx.Response(200)

    monkeypatch.setattr(
        "app.provider_connections.PublicProviderTransport",
        lambda: httpx.MockTransport(provider_test_response),
    )
    llm = _create_connection(anonymous_client, kind="llm")
    speech = _create_connection(anonymous_client, kind="speech")
    bound = anonymous_client.put(
        f"/api/v1/provider-connections/agents/{agent_id}",
        json={"llm_connection_id": llm["id"], "speech_connection_id": speech["id"]},
    )
    assert bound.status_code == 200, bound.text

    published = anonymous_client.post(
        f"/api/v1/agents/{agent_id}/publish", json={"label": "wizard e2e"}
    )
    assert published.status_code == 201, published.text
    release_id = published.json()["id"]

    number_id = f"pn_{uuid4().hex}"
    number = f"+1415{uuid4().int % 10_000_000:07d}"
    _number(engine, workspace_id=workspace_id, number_id=number_id, number=number)
    _verify(engine, workspace_id=workspace_id, number_id=number_id)

    # Midway refresh: the published release is complete, routing is still pending.
    midway = anonymous_client.get(
        f"/api/v1/installation/wizard?agent_id={agent_id}&number_id={number_id}"
    ).json()
    assert _step(midway, "owner")["state"] == "complete"
    assert _step(midway, "https_license")["state"] == "complete"
    assert _step(midway, "providers_release")["state"] == "complete"
    assert _step(midway, "number_call")["state"] == "action"
    assert midway["completed"] is False

    routed = anonymous_client.post(
        "/api/v1/installation/wizard/route",
        json={"number_id": number_id, "agent_id": agent_id},
    )
    assert routed.status_code == 200, routed.text

    monkeypatch.setenv("ONEONE_TELEPHONY_MEDIA_URL", "https://app.example.test/media")
    get_settings.cache_clear()
    blocked = anonymous_client.post(
        "/api/v1/installation/wizard/diagnostic",
        json={"number_id": number_id, "agent_id": agent_id},
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["code"] == "https_not_configured"
    monkeypatch.delenv("ONEONE_TELEPHONY_MEDIA_URL")
    get_settings.cache_clear()

    keypad_code = _start_diagnostic(anonymous_client, number_id=number_id, agent_id=agent_id)
    # Reloading the wizard without selections can resume the active diagnostic.
    resumed = anonymous_client.get("/api/v1/installation/wizard").json()
    assert _step(resumed, "number_call")["state"] == "action"
    assert resumed["selected_agent_id"] == agent_id
    assert resumed["number_call"]["selected_number_id"] == number_id
    assert resumed["number_call"]["attempt"]["keypad_code"] == keypad_code

    _observed_call(
        engine,
        workspace_id=workspace_id,
        release_id=release_id,
        number_id=number_id,
        agent_id=agent_id,
        keypad_code=keypad_code,
        audio_exchanged=True,
    )

    completed = anonymous_client.get(
        f"/api/v1/installation/wizard?agent_id={agent_id}&number_id={number_id}"
    ).json()
    assert completed["completed"] is True, completed
    observed = _step(completed, "number_call")
    assert observed["state"] == "complete"
    assert observed["data"]["observed"]["release_id"] == release_id
    assert observed["data"]["observed"]["call_id"].startswith("call_wizard_")
