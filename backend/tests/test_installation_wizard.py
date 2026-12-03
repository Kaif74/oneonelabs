"""Guided installation wizard: progress is derived from server state.

These tests exercise the status endpoint and the route action with deterministic
state: provider rows, a pinned release snapshot, verified carrier numbers, and a
carrier-observed inbound call. No live provider or carrier calls are made.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event

import httpx
import pytest
from sqlmodel import Session, select

from app.auth import create_api_key
from app.compliance import normalize_phone
from app.core.config import Settings, get_settings
from app.installation_diagnostics import record_result
from app.installation_wizard import https_configuration
from app.models import (
    AgentConnection,
    Call,
    CarrierConnection,
    CarrierEvent,
    CarrierNumber,
    InstallationAdministrator,
    PhoneNumber,
    ProviderConnection,
    RuntimeSession,
    utcnow,
)
from app.publication import AgentPublication, AgentRelease
from app.security import encrypt_secret
from tests.conftest import DEMO_WORKSPACE_ID, VIEWER_USER_ID
from tests.test_byok import AGENT, create_connection

OTHER_AGENT = "lead-qualification-agent"
OWNER_ID = "usr_inni"
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _provider_dns(monkeypatch):
    monkeypatch.setattr("app.provider_connections.public_address", lambda _: "93.184.216.34")


def _bind_admin(engine, user_id: str = OWNER_ID) -> None:
    with Session(engine) as session:
        session.add(
            InstallationAdministrator(
                id="installation",
                user_id=user_id,
                claimed_at=utcnow(),
                created_at=utcnow(),
                updated_at=utcnow(),
            )
        )
        session.commit()


def _connection(engine, *, kind: str, connection_id: str) -> None:
    endpoint = "https://api.deepgram.com" if kind == "speech" else "https://api.openai.com/v1"
    with Session(engine) as session:
        session.add(
            ProviderConnection(
                id=connection_id,
                workspace_id=DEMO_WORKSPACE_ID,
                name=f"wizard-{kind}",
                kind=kind,
                endpoint=endpoint,
                model="nova-3" if kind == "speech" else "test-model",
                voice="aura-2-thalia-en",
                credentials_encrypted=encrypt_secret("test-provider-key"),
                status="connected",
            )
        )
        session.commit()


def _publish(
    engine,
    *,
    agent_id: str = AGENT,
    llm_id: str = "pc_llm",
    speech_id: str | None = "pc_speech",
    created_at: datetime | None = None,
) -> str:
    def provider(connection_id: str | None, kind: str) -> dict | None:
        if connection_id is None:
            return None
        endpoint = "https://api.deepgram.com" if kind == "speech" else "https://api.openai.com/v1"
        return {
            "id": connection_id,
            "endpoint": endpoint,
            "model": "nova-3" if kind == "speech" else "test-model",
            "voice": "aura-2-thalia-en",
            "kind": kind,
        }

    snapshot = {
        "schema": 1,
        "agent": {"id": agent_id, "name": "Wizard agent"},
        "providers": {"llm": provider(llm_id, "llm"), "speech": provider(speech_id, "speech")},
        "tools": [],
        "guardrails": [],
        "procedures": [],
        "knowledge": [],
    }
    release_id = f"rel_{agent_id}"
    with Session(engine) as session:
        session.add(
            AgentRelease(
                id=release_id,
                workspace_id=DEMO_WORKSPACE_ID,
                agent_id=agent_id,
                label="wizard",
                digest="digest",
                knowledge_index_version_id=None,
                snapshot=snapshot,
                created_by=OWNER_ID,
                created_at=created_at or NOW,
            )
        )
        existing = session.get(AgentPublication, agent_id)
        if existing is None:
            existing = AgentPublication(
                agent_id=agent_id, workspace_id=DEMO_WORKSPACE_ID, release_id=release_id
            )
        existing.release_id = release_id
        session.add(existing)
        session.commit()
    return release_id


def _number(
    engine,
    *,
    workspace_id: str = DEMO_WORKSPACE_ID,
    number_id: str = "pn_wizard",
    number: str = "+14155550199",
    agent_id: str | None = None,
    status: str = "active",
) -> None:
    with Session(engine) as session:
        session.add(
            PhoneNumber(
                id=number_id,
                workspace_id=workspace_id,
                number=number,
                label="Wizard line",
                provider="Twilio",
                agent_id=agent_id,
                status=status,
            )
        )
        session.commit()


def _verify(
    engine,
    *,
    workspace_id: str = DEMO_WORKSPACE_ID,
    number_id: str = "pn_wizard",
    status: str = "verified",
) -> None:
    with Session(engine) as session:
        number = session.get(PhoneNumber, number_id)
        if session.get(CarrierConnection, "cc_wizard") is None:
            session.add(
                CarrierConnection(
                    id="cc_wizard",
                    workspace_id=workspace_id,
                    provider="Twilio",
                    name="Wizard carrier",
                    account_ref="AC_wizard",
                    credentials_encrypted=encrypt_secret("test-carrier-token"),
                    status="connected",
                )
            )
            session.flush()
        session.add(
            CarrierNumber(
                id=f"cn_{number_id}",
                workspace_id=workspace_id,
                carrier_connection_id="cc_wizard",
                phone_number_id=number_id,
                provider="Twilio",
                account_sid="AC_wizard",
                number_sid="PN_wizard",
                normalized_number=normalize_phone(number.number),
                status=status,
            )
        )
        session.commit()


def _observed_call(
    engine,
    *,
    workspace_id: str = DEMO_WORKSPACE_ID,
    release_id: str = f"rel_{AGENT}",
    number_id: str = "pn_wizard",
    agent_id: str = AGENT,
    carrier: bool = True,
    status: str = "completed",
    duration_sec: int = 12,
    started_at: datetime | None = None,
    keypad_code: str = "",
    audio_exchanged: bool = False,
) -> None:
    runtime_id = f"rt_wizard_{number_id}_{agent_id}_{status}"
    call_id = f"call_wizard_{number_id}_{agent_id}_{status}"
    with Session(engine) as session:
        session.add(
            RuntimeSession(
                id=runtime_id,
                workspace_id=workspace_id,
                agent_id=agent_id,
                conversation_id=f"conv_{runtime_id}",
                channel="Phone",
                status="ended",
                preview=False,
                release_id=release_id,
                turn_count=1,
                execution_snapshot={},
            )
        )
        session.add(
            Call(
                id=call_id,
                workspace_id=workspace_id,
                phone_number_id=number_id,
                agent_id=agent_id,
                direction="inbound",
                from_number="+14155550000",
                to_number="+14155550199",
                status=status,
                outcome="Completed" if status == "completed" else "No agent assigned",
                duration_sec=duration_sec,
                provider_call_id=f"CA_{call_id}" if carrier else "",
                carrier_account_sid="AC_wizard" if carrier else "",
                runtime_session_id=runtime_id if carrier else None,
                admission_checked_at=utcnow() if carrier else None,
                started_at=started_at or utcnow(),
            )
        )
        if carrier:
            session.add(
                CarrierEvent(
                    id=f"ce_{call_id}",
                    workspace_id=workspace_id,
                    carrier_connection_id="cc_wizard",
                    provider="Twilio",
                    account_sid="AC_wizard",
                    event_type="inbound",
                    event_key=f"inbound:AC_wizard:{call_id}",
                    call_sid=f"CA_{call_id}",
                    call_id=call_id,
                    call_status="ringing",
                    normalized={},
                )
            )
        session.flush()
        if keypad_code:
            record_result(
                session,
                call=session.get(Call, call_id),
                runtime=session.get(RuntimeSession, runtime_id),
                digits=keypad_code,
                audio_exchanged=audio_exchanged,
                outcome="Completed",
            )
        session.commit()


def _read(client, **params):
    query = "&".join(f"{key}={value}" for key, value in params.items() if value)
    response = client.get(f"/api/v1/installation/wizard{('?' + query) if query else ''}")
    assert response.status_code == 200, response.text
    return response.json()


def _step(status: dict, key: str) -> dict:
    return next(step for step in status["steps"] if step["key"] == key)


def test_wizard_requires_an_interactive_deployment_administrator(client, engine, anonymous_client):
    assert anonymous_client.get("/api/v1/installation/wizard").status_code == 401

    with Session(engine) as session:
        secret, _ = create_api_key(session, DEMO_WORKSPACE_ID, "wizard-key", role="owner")
    headers = {"Authorization": f"Bearer {secret}"}
    assert client.get("/api/v1/installation/wizard", headers=headers).status_code == 403

    _bind_admin(engine, VIEWER_USER_ID)
    denied = client.get("/api/v1/installation/wizard")
    assert denied.status_code == 403
    assert denied.json()["code"] == "not_authorized"


def test_wizard_derives_steps_from_current_state(client, engine):
    _bind_admin(engine)
    status = _read(client)
    assert status["administrator_is_current_user"] is True
    assert [step["key"] for step in status["steps"]] == [
        "owner",
        "https_license",
        "providers_release",
        "number_call",
    ]
    assert _step(status, "owner")["state"] == "complete"
    assert _step(status, "https_license")["state"] == "action"
    assert status["next_step"] == "https_license"
    assert status["completed"] is False


def _configure_https(monkeypatch):
    monkeypatch.setenv("ONEONE_FRONTEND_URL", "https://app.example.test")
    monkeypatch.setenv("ONEONE_COOKIE_SECURE", "true")
    monkeypatch.setenv("ONEONE_ALLOWED_HOSTS", '["app.example.test"]')
    monkeypatch.setenv("ONEONE_TELEPHONY_PUBLIC_BASE_URL", "https://app.example.test")
    get_settings.cache_clear()


def test_https_configuration_is_distinct_from_reachability(client, engine, monkeypatch):
    _bind_admin(engine)
    _configure_https(monkeypatch)
    status = _read(client)
    assert status["https"]["configured"] is True
    assert status["https"]["issues"] == []
    assert status["https"]["reachability"] == "unverified"
    assert _step(status, "https_license")["state"] == "complete"

    class FakeResponse:
        status_code = 200

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def head(self, _url):
            return FakeResponse()

    monkeypatch.setattr("app.installation_wizard.httpx.Client", FakeClient)
    checked = client.post("/api/v1/installation/wizard/https-check")
    assert checked.status_code == 200
    assert all(item["reachable"] for item in checked.json()["results"])

    class UnreachableClient(FakeClient):
        def head(self, _url):
            raise httpx.ConnectError("no route to host")

    monkeypatch.setattr("app.installation_wizard.httpx.Client", UnreachableClient)
    failed = client.post("/api/v1/installation/wizard/https-check")
    assert all(not item["reachable"] for item in failed.json()["results"])


def test_invalid_https_configuration_lists_fixes(client, engine):
    _bind_admin(engine)
    status = _read(client)
    assert status["https"]["configured"] is False
    assert status["https"]["issues"]


@pytest.mark.parametrize(
    ("override", "issue"),
    [
        ("", None),
        ("https://app.example.test/media", "ONEONE_TELEPHONY_MEDIA_URL"),
        ("ws://app.example.test/media", "ONEONE_TELEPHONY_MEDIA_URL"),
        ("wss:///media", "ONEONE_TELEPHONY_MEDIA_URL"),
        ("wss://user:secret@app.example.test/media", "ONEONE_TELEPHONY_MEDIA_URL"),
        ("wss://app.example.test/media?key=secret", "ONEONE_TELEPHONY_MEDIA_URL"),
        ("wss://app.example.test/media#secret", "ONEONE_TELEPHONY_MEDIA_URL"),
        ("wss://separate.example.test/media", "Twilio media hostname"),
        ("wss://voice.example.test/custom/media", None),
    ],
)
def test_https_checks_effective_twilio_media_url(override, issue):
    settings = Settings(
        frontend_url="https://app.example.test",
        allowed_hosts=["app.example.test", "voice.example.test"],
        cookie_secure=True,
        telephony_public_base_url="https://app.example.test",
        telephony_media_url=override,
    )
    state = https_configuration(settings)
    assert state["configured"] is (issue is None), state
    if issue is not None:
        assert any(issue in message for message in state["issues"])
    assert "secret" not in str(state)


def test_https_configuration_checks_the_actual_hosts_and_origin(client, engine, monkeypatch):
    _bind_admin(engine)
    _configure_https(monkeypatch)
    monkeypatch.setenv("ONEONE_CORS_ORIGINS", '["https://other.example.test"]')
    monkeypatch.setenv("ONEONE_ALLOWED_HOSTS", '["other.example.test"]')
    monkeypatch.setenv("ONEONE_TELEPHONY_PUBLIC_BASE_URL", "https://voice.example.test")
    get_settings.cache_clear()
    state = _read(client)["https"]
    assert not state["configured"]
    assert any("browser origin" in issue for issue in state["issues"])
    assert any("Twilio callback hostname" in issue for issue in state["issues"])
    assert any("frontend hostname" in issue for issue in state["issues"])

    monkeypatch.setenv("ONEONE_FRONTEND_URL", "https://user:secret@app.example.test/path")
    monkeypatch.setenv("ONEONE_TELEPHONY_PUBLIC_BASE_URL", "https://voice.example.test?secret")
    monkeypatch.delenv("ONEONE_CORS_ORIGINS")
    get_settings.cache_clear()
    state = _read(client)["https"]
    assert state["origin"] is None and state["telephony_base"] is None
    assert "secret" not in str(state)
    checked = client.post("/api/v1/installation/wizard/https-check").json()
    assert all(not item["reachable"] and item["url"] is None for item in checked["results"])


def test_expired_pass_blocks_the_license_step(client, engine, licensing):
    _bind_admin(engine)
    licensing.handler.base = datetime.now(UTC).replace(microsecond=0) - timedelta(days=8)
    activated = client.post("/api/v1/license/activate", json={"token": "oneone_act_" + "W" * 43})
    assert activated.status_code == 200, activated.text
    assert activated.json()["status"] == "expired"

    status = _read(client)
    assert status["license"]["status"] == "expired"
    assert status["license"]["admitted"] is False
    assert _step(status, "https_license")["state"] != "complete"


def test_published_release_readiness_uses_the_pinned_snapshot(client, engine):
    _bind_admin(engine)
    _connection(engine, kind="llm", connection_id="pc_llm")
    _connection(engine, kind="speech", connection_id="pc_speech")

    # Draft has no release yet.
    assert _step(_read(client), "providers_release")["state"] == "action"

    release_id = _publish(engine)
    status = _read(client)
    step = _step(status, "providers_release")
    assert step["state"] == "complete", step
    assert step["data"]["published_release_id"] == release_id
    assert step["data"]["llm"]["id"] == "pc_llm"
    assert step["data"]["speech"]["id"] == "pc_speech"

    # Changing the draft binding must not change the published release result.
    with Session(engine) as session:
        binding = session.get(AgentConnection, AGENT)
        if binding is None:
            binding = AgentConnection(
                agent_id=AGENT, workspace_id=DEMO_WORKSPACE_ID, llm_connection_id="pc_llm"
            )
        binding.speech_connection_id = None
        session.add(binding)
        session.commit()
    assert _step(_read(client), "providers_release")["state"] == "complete"

    # Revoking the pinned speech connection makes the published release unusable.
    with Session(engine) as session:
        record = session.get(ProviderConnection, "pc_speech")
        record.credentials_encrypted = ""
        session.add(record)
        session.commit()
    blocked = _step(_read(client), "providers_release")
    assert blocked["state"] == "blocked"
    assert blocked["data"]["readiness"]["code"] == "speech_unavailable"


def test_number_routing_requires_verification_and_confirmation(client, engine):
    _bind_admin(engine)
    _connection(engine, kind="llm", connection_id="pc_llm")
    _connection(engine, kind="speech", connection_id="pc_speech")
    _publish(engine)
    _number(engine, status="provisioning")

    # An unverified number cannot be routed.
    unverified = client.post(
        "/api/v1/installation/wizard/route",
        json={"number_id": "pn_wizard", "agent_id": AGENT},
    )
    assert unverified.status_code == 409
    assert unverified.json()["code"] == "number_unverified"

    _verify(engine)
    first = client.post(
        "/api/v1/installation/wizard/route",
        json={"number_id": "pn_wizard", "agent_id": AGENT},
    )
    assert first.status_code == 200, first.text
    assert first.json()["number"]["agent_id"] == AGENT
    assert first.json()["number"]["status"] == "active"

    # Moving a live number to another agent requires explicit confirmation.
    replacement = client.post(
        "/api/v1/installation/wizard/route",
        json={"number_id": "pn_wizard", "agent_id": OTHER_AGENT},
    )
    assert replacement.status_code == 409
    assert replacement.json()["code"] == "confirmation_required"

    body = {
        "number_id": "pn_wizard",
        "agent_id": OTHER_AGENT,
        "confirm": True,
        "expected_agent_id": AGENT,
    }
    unpublished = client.post("/api/v1/installation/wizard/route", json=body)
    assert unpublished.status_code == 409
    assert unpublished.json()["code"] == "route_not_ready"
    numbers = _read(client)["number_call"]["numbers"]
    assert next(number for number in numbers if number["id"] == "pn_wizard")["agent_id"] == AGENT

    _publish(engine, agent_id=OTHER_AGENT)
    stale = client.post(
        "/api/v1/installation/wizard/route",
        json={**body, "expected_agent_id": "previous-agent"},
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "route_changed"
    confirmed = client.post("/api/v1/installation/wizard/route", json=body)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["number"]["agent_id"] == OTHER_AGENT
    assert confirmed.json()["number"]["replaced"] is True


@pytest.mark.parametrize("kind", ["llm", "speech"])
@pytest.mark.parametrize("provider_status", ["error", "untested"])
def test_live_route_replacement_requires_successful_pinned_provider_tests(
    client,
    engine,
    kind,
    provider_status,
):
    _bind_admin(engine)
    _connection(engine, kind="llm", connection_id="pc_llm")
    _connection(engine, kind="speech", connection_id="pc_speech")
    _connection(engine, kind=kind, connection_id="pc_unready")
    with Session(engine) as session:
        connection = session.get(ProviderConnection, "pc_unready")
        connection.status = provider_status
        session.add(connection)
        session.commit()
    _publish(engine)
    _publish(engine, agent_id=OTHER_AGENT, **{f"{kind}_id": "pc_unready"})
    _number(engine, agent_id=AGENT)
    _verify(engine)

    status = _read(client, agent_id=OTHER_AGENT, number_id="pn_wizard")
    assert _step(status, "providers_release")["state"] == "blocked"
    assert status["providers_release"]["readiness"]["code"] == f"{kind}_test_required"
    assert status["providers_release"][kind]["status"] == provider_status
    response = client.post(
        "/api/v1/installation/wizard/route",
        json={
            "number_id": "pn_wizard",
            "agent_id": OTHER_AGENT,
            "confirm": True,
            "expected_agent_id": AGENT,
        },
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "route_not_ready"
    with Session(engine) as session:
        assert session.get(PhoneNumber, "pn_wizard").agent_id == AGENT


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("POST", "/provider-connections/pc_target_speech/rotate", {"api_key": "replacement-key"}),
        ("PATCH", f"/agents/{OTHER_AGENT}", {"status": "paused"}),
        ("POST", "/telephony/carriers/twilio/cc_wizard/numbers/cn_pn_wizard/revoke", None),
        ("POST", "/telephony/carriers/twilio/cc_wizard/revoke", None),
        (
            "POST",
            "/telephony/carriers/twilio/cc_wizard/rotate",
            {"auth_token": "rejected-carrier-token"},
        ),
        ("PATCH", "/telephony/numbers/pn_wizard", {"provider": "Telnyx"}),
    ],
    ids=[
        "rotate-provider", "pause-agent", "revoke-registration", "revoke-account",
        "failed-carrier-rotation", "change-carrier",
    ],
)
def test_route_rechecks_eligibility_when_a_change_commits_first(
    client, engine, monkeypatch, method, path, payload
):
    from app import installation_wizard
    from app.api.routes.carrier_accounts import CarrierAuthenticationError

    def reject_carrier_token(_record):
        raise CarrierAuthenticationError("Invalid Twilio credentials")

    monkeypatch.setattr("app.api.routes.carrier_accounts._probe_account", reject_carrier_token)

    _bind_admin(engine)
    _connection(engine, kind="llm", connection_id="pc_llm")
    _connection(engine, kind="speech", connection_id="pc_speech")
    _connection(engine, kind="speech", connection_id="pc_target_speech")
    _publish(engine)
    _publish(engine, agent_id=OTHER_AGENT, speech_id="pc_target_speech")
    _number(engine, agent_id=AGENT)
    _verify(engine)
    readiness_checked, finish_route = Event(), Event()
    routable_release = installation_wizard.routable_release

    def pause_after_readiness(session, agent):
        release = routable_release(session, agent)
        assert release is not None
        readiness_checked.set()
        assert finish_route.wait(timeout=15), "Concurrent eligibility change did not finish"
        return release

    monkeypatch.setattr(installation_wizard, "routable_release", pause_after_readiness)
    route = {
        "agent_id": OTHER_AGENT,
        "number_id": "pn_wizard",
        "expected_agent_id": AGENT,
        "confirm": True,
    }
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, "/api/v1/installation/wizard/route", json=route)
        try:
            assert readiness_checked.wait(timeout=15), "Rerouting did not reach its readiness check"
            changed = client.request(method, f"/api/v1{path}", json=payload)
            assert changed.status_code == 200, changed.text
            if path.endswith("/cc_wizard/rotate"):
                assert changed.json()["status"] == "error"
        finally:
            finish_route.set()
        rejected = pending.result(timeout=15)

    assert rejected.status_code == 409, rejected.text
    assert rejected.json()["code"] == "route_changed"
    with Session(engine) as session:
        assert session.get(PhoneNumber, "pn_wizard").agent_id == AGENT
    if path.endswith("/cc_wizard/rotate"):
        status = _read(client, agent_id=AGENT, number_id="pn_wizard")
        number_call = _step(status, "number_call")
        assert number_call["state"] == "blocked"
        number = next(row for row in number_call["data"]["numbers"] if row["id"] == "pn_wizard")
        assert number["carrier_status"] == "verified"
        assert number["verified"] is False


def test_test_result_before_rotation_cannot_enable_live_rerouting(client, engine, monkeypatch):
    _bind_admin(engine)
    old_key, new_key = "old-test-speech-key", "replacement-test-speech-key"
    provider = create_connection(client, kind="speech", key=old_key)
    connection_url = f"/api/v1/provider-connections/{provider['id']}"
    _connection(engine, kind="llm", connection_id="pc_llm")
    _connection(engine, kind="speech", connection_id="pc_speech")
    _publish(engine)
    _publish(engine, agent_id=OTHER_AGENT, speech_id=provider["id"])
    _number(engine, agent_id=AGENT)
    _verify(engine)
    test_started, finish_test = Event(), Event()
    tested_keys = []

    def test_response(request):
        authorization = request.headers["authorization"]
        tested_keys.append(authorization)
        if authorization == f"Token {old_key}":
            test_started.set()
            assert finish_test.wait(timeout=15), "The key rotation did not finish"
        return httpx.Response(200)

    monkeypatch.setattr(
        "app.provider_connections.PublicProviderTransport",
        lambda: httpx.MockTransport(test_response),
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, f"{connection_url}/test")
        try:
            assert test_started.wait(timeout=15), "The provider test did not start"
            rotated = client.post(f"{connection_url}/rotate", json={"api_key": new_key})
            assert rotated.status_code == 200, rotated.text
            assert rotated.json()["status"] == "untested"
        finally:
            finish_test.set()
        stale = pending.result(timeout=15)

    assert stale.status_code == 409, stale.text
    assert "credentials changed" in stale.json()["detail"]
    status = _read(client, agent_id=OTHER_AGENT, number_id="pn_wizard")
    assert status["providers_release"]["speech"]["status"] == "untested"
    assert status["providers_release"]["readiness"]["code"] == "speech_test_required"
    events = client.get("/api/v1/provider-connections/events").json()
    assert {row["action"] for row in events if row["connection_id"] == provider["id"]} == {
        "created",
        "rotated",
    }

    route = {
        "agent_id": OTHER_AGENT,
        "number_id": "pn_wizard",
        "expected_agent_id": AGENT,
        "confirm": True,
    }
    blocked = client.post("/api/v1/installation/wizard/route", json=route)
    assert blocked.status_code == 409, blocked.text
    with Session(engine) as session:
        assert session.get(PhoneNumber, "pn_wizard").agent_id == AGENT

    retested = client.post(f"{connection_url}/test")
    assert retested.status_code == 200, retested.text
    assert retested.json()["status"] == "connected"
    assert tested_keys == [f"Token {old_key}", f"Token {new_key}"]
    routed = client.post("/api/v1/installation/wizard/route", json=route)
    assert routed.status_code == 200, routed.text
    assert routed.json()["number"]["agent_id"] == OTHER_AGENT


def test_signed_carrier_callbacks_without_media_do_not_complete_the_wizard(
    client, engine, monkeypatch
):
    from tests.test_twilio_call_control_routes import (
        ACCOUNT_SID,
        BASE_URL,
        INBOUND_URL,
        STATUS_URL,
        _seed_verified_connection,
        _sign,
    )

    _bind_admin(engine)
    _configure_https(monkeypatch)
    monkeypatch.setenv("ONEONE_TELEPHONY_PUBLIC_BASE_URL", BASE_URL)
    monkeypatch.setenv("ONEONE_ALLOWED_HOSTS", '["app.example.test", "gateway.example.com"]')
    get_settings.cache_clear()
    _connection(engine, kind="llm", connection_id="pc_llm")
    _connection(engine, kind="speech", connection_id="pc_speech")
    _publish(engine)
    _number(engine, agent_id=AGENT)
    _seed_verified_connection(engine, phone_number_id="pn_wizard")
    keypad_code = _start_diagnostic(client)

    # A manual call-history row (the public /telephony/calls API) never counts.
    manual = client.post(
        "/api/v1/telephony/calls",
        json={
            "phone_number_id": "pn_wizard",
            "direction": "inbound",
            "status": "completed",
            "duration_sec": 30,
            "provider_call_id": "CA_manual",
            "to_number": "+14155550199",
        },
    )
    assert manual.status_code == 201, manual.text
    assert _step(_read(client, number_id="pn_wizard"), "number_call")["state"] == "action"

    params = {
        "AccountSid": ACCOUNT_SID,
        "CallSid": "CA" + "D" * 32,
        "From": "+14155550100",
        "To": "+14155550199",
        "CallStatus": "ringing",
    }
    inbound = client.post(
        "/api/v1/telephony/twilio/inbound",
        data=params,
        headers=_sign(INBOUND_URL, params),
    )
    assert inbound.status_code == 200 and "/twilio/voice?call_id=" in inbound.text, inbound.text
    status_params = {**params, "CallStatus": "completed", "CallDuration": "12"}
    completed = client.post(
        "/api/v1/telephony/twilio/status",
        data=status_params,
        headers=_sign(STATUS_URL, status_params),
    )
    assert completed.status_code == 204, completed.text
    with Session(engine) as session:
        call = session.exec(select(Call).where(Call.provider_call_id == params["CallSid"])).one()
        assert call.runtime_session_id and call.status == "completed" and call.duration_sec == 12
    step = _step(_read(client, number_id="pn_wizard"), "number_call")
    assert step["state"] == "action"
    assert step["data"]["observed"] is None
    assert step["data"]["attempt"]["keypad_code"] == keypad_code


def _start_diagnostic(client, *, number_id="pn_wizard", agent_id=AGENT):
    started = client.post(
        "/api/v1/installation/wizard/diagnostic",
        json={"number_id": number_id, "agent_id": agent_id},
    )
    assert started.status_code == 200, started.text
    return _read(client, number_id=number_id, agent_id=agent_id)["number_call"]["attempt"][
        "keypad_code"
    ]


def test_unrelated_or_failed_calls_do_not_complete(client, engine, monkeypatch):
    _bind_admin(engine)
    _configure_https(monkeypatch)
    _connection(engine, kind="llm", connection_id="pc_llm")
    _connection(engine, kind="speech", connection_id="pc_speech")
    _publish(engine)
    _number(engine, agent_id=AGENT)
    _verify(engine)
    keypad_code = _start_diagnostic(client)
    _observed_call(engine, status="completed", audio_exchanged=True)
    assert _read(client)["number_call"]["observed"] is None

    # A call to a different number cannot satisfy this number's step.
    _number(engine, number_id="pn_other", number="+14155550188", agent_id=AGENT)
    _observed_call(engine, number_id="pn_other", keypad_code=keypad_code, audio_exchanged=True)
    assert _step(_read(client, number_id="pn_wizard"), "number_call")["state"] == "action"

    # A call for a different agent is ignored.
    _observed_call(engine, agent_id=OTHER_AGENT, keypad_code=keypad_code, audio_exchanged=True)
    assert _step(_read(client, number_id="pn_wizard"), "number_call")["state"] == "action"

    # A carrier-observed but failed call is shown as an actionable failure.
    _observed_call(engine, status="missed", duration_sec=0, keypad_code=keypad_code)
    failed = _step(_read(client, number_id="pn_wizard"), "number_call")
    assert failed["state"] == "blocked"
    assert "could not be verified" in failed["detail"]
    assert failed["data"]["observed"]["status"] == "missed"


def test_selected_agent_controls_the_published_check(client, engine):
    _bind_admin(engine)
    _connection(engine, kind="llm", connection_id="pc_llm")
    _connection(engine, kind="speech", connection_id="pc_speech")
    _publish(engine, agent_id=AGENT)

    selected = _read(client, agent_id=AGENT)
    assert selected["selected_agent_id"] == AGENT
    assert _step(selected, "providers_release")["state"] == "complete"

    other = _read(client, agent_id=OTHER_AGENT)
    assert other["selected_agent_id"] == OTHER_AGENT
    assert _step(other, "providers_release")["state"] == "action"
