"""Route-level coverage for workspace Twilio accounts and signed callbacks.

These tests exercise the HTTP surface end to end with a deterministic in-memory
SQLite engine. Carrier network calls are never made: account/number verification
is monkeypatched, and callback signatures are computed with the same helper the
production code uses against a configured public base URL.
"""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from app.carrier import TwilioAccountInfo, TwilioNumberInfo, twilio_signature
from app.compliance import normalize_phone
from app.core.config import get_settings
from app.core.db import TenantSession
from app.models import (
    Call,
    CarrierConnection,
    CarrierEvent,
    CarrierNumber,
    PhoneNumber,
    utcnow,
)
from app.security import encrypt_secret
from app.seed import DEMO_WORKSPACE_ID

ACCOUNT_SID = "AC" + "A" * 32
NUMBER_SID = "PN" + "B" * 32
OTHER_ACCOUNT_SID = "AC" + "C" * 32
TOKEN = "test-twilio-auth-token-0123456789"
BASE_URL = "https://gateway.example.com"
INBOUND_URL = f"{BASE_URL}/api/v1/telephony/twilio/inbound"
STATUS_URL = f"{BASE_URL}/api/v1/telephony/twilio/status"


def _configure_public_base(monkeypatch) -> None:
    monkeypatch.setenv("ONEONE_TELEPHONY_PUBLIC_BASE_URL", BASE_URL)
    get_settings.cache_clear()


def _seed_verified_connection(
    engine, *, phone_number_id: str = "pn_01"
) -> tuple[CarrierConnection, CarrierNumber]:
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        number = session.get(PhoneNumber, phone_number_id)
        assert number is not None
        connection = CarrierConnection(
            id="cc_route_test",
            workspace_id=DEMO_WORKSPACE_ID,
            provider="Twilio",
            name="Primary",
            account_ref=ACCOUNT_SID,
            credentials_encrypted=encrypt_secret(TOKEN),
            status="connected",
            account_friendly_name="Primary",
            verified_at=utcnow(),
        )
        registration = CarrierNumber(
            id="cn_route_test",
            workspace_id=DEMO_WORKSPACE_ID,
            carrier_connection_id=connection.id,
            phone_number_id=number.id,
            provider="Twilio",
            account_sid=ACCOUNT_SID,
            number_sid=NUMBER_SID,
            normalized_number=normalize_phone(number.number),
            status="verified",
            capabilities={"voice": True},
            verified_at=utcnow(),
        )
        session.add(connection)
        session.add(registration)
        session.commit()
        session.refresh(connection)
        session.refresh(registration)
        return connection, registration


def _sign(url: str, params: dict[str, str]) -> dict[str, str]:
    return {"X-Twilio-Signature": twilio_signature(TOKEN, url, params)}


def test_twilio_account_number_lifecycle(client: TestClient, engine, monkeypatch) -> None:
    _configure_public_base(monkeypatch)
    monkeypatch.setattr(
        "app.api.routes.carrier_accounts.verify_twilio_account",
        lambda account_sid, auth_token, client=None: TwilioAccountInfo(
            account_sid=account_sid, friendly_name="Acme Voice", status="active"
        ),
    )
    monkeypatch.setattr(
        "app.api.routes.carrier_accounts.verify_twilio_number",
        lambda account_sid, auth_token, *, number_sid=None, phone_number=None, client=None: (
            TwilioNumberInfo(
                account_sid=account_sid,
                number_sid=NUMBER_SID,
                phone_number="+14155550138",
                normalized_number="4155550138",
                friendly_name="Front desk",
                capabilities={"voice": True, "sms": True},
            )
        ),
    )

    created = client.post(
        "/api/v1/telephony/carriers/twilio",
        json={"name": "Primary", "account_sid": ACCOUNT_SID, "auth_token": TOKEN},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["account_sid"] == ACCOUNT_SID
    assert body["status"] == "connected"
    assert body["has_credentials"] is True
    assert body["account_friendly_name"] == "Acme Voice"
    assert TOKEN not in created.text
    connection_id = body["id"]

    duplicate = client.post(
        "/api/v1/telephony/carriers/twilio",
        json={"name": "Duplicate", "account_sid": ACCOUNT_SID, "auth_token": TOKEN},
    )
    assert duplicate.status_code == 409

    listing = client.get("/api/v1/telephony/carriers/twilio")
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()["items"]] == [connection_id]
    assert TOKEN not in listing.text

    registered = client.post(
        f"/api/v1/telephony/carriers/twilio/{connection_id}/numbers",
        json={"phone_number_id": "pn_01"},
    )
    assert registered.status_code == 201, registered.text
    assert registered.json()["status"] == "verified"
    assert registered.json()["number_sid"] == NUMBER_SID
    assert TOKEN not in registered.text

    verified_list = client.get(
        f"/api/v1/telephony/carriers/twilio/{connection_id}/numbers"
    )
    assert verified_list.json()["total"] == 1

    carriers = client.get("/api/v1/telephony/carriers").json()
    twilio = {item["provider"]: item for item in carriers["items"]}["Twilio"]
    assert twilio["connected"] is True
    assert twilio["detail"].startswith("1 workspace Twilio account")

    rotated = client.post(
        f"/api/v1/telephony/carriers/twilio/{connection_id}/rotate",
        json={"auth_token": TOKEN},
    )
    assert rotated.status_code == 200
    assert rotated.json()["status"] == "connected"
    assert TOKEN not in rotated.text

    revoked = client.post(
        f"/api/v1/telephony/carriers/twilio/{connection_id}/revoke"
    )
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "revoked"
    assert revoked.json()["has_credentials"] is False

    events = client.get(
        f"/api/v1/telephony/carriers/twilio/{connection_id}/events"
    ).json()
    actions = {event["action"] for event in events}
    assert {"created", "verified", "number_verified", "rotated", "revoked"} <= actions
    assert TOKEN not in str(events)

    # A revoked account must produce a clean 403 on inbound, not a 500.
    revoked_inbound = client.post(
        "/api/v1/telephony/twilio/inbound",
        data={
            "AccountSid": ACCOUNT_SID,
            "CallSid": "CA_revoked_account",
            "From": "+14155550001",
            "To": "+14155550138",
            "Direction": "inbound",
        },
    )
    assert revoked_inbound.status_code == 403, revoked_inbound.text

    # The same SID must be re-registerable after revocation instead of locking
    # the workspace out forever.
    reregistered = client.post(
        "/api/v1/telephony/carriers/twilio",
        json={"name": "Primary again", "account_sid": ACCOUNT_SID, "auth_token": TOKEN},
    )
    assert reregistered.status_code == 201, reregistered.text
    assert reregistered.json()["status"] == "connected"


def test_twilio_inbound_is_signed_idempotent_and_falls_back(
    client: TestClient, engine, monkeypatch
) -> None:
    _configure_public_base(monkeypatch)
    _seed_verified_connection(engine)

    params = {
        "AccountSid": ACCOUNT_SID,
        "CallSid": "CA_inbound_route_test",
        "CallStatus": "ringing",
        "From": "+14155550100",
        "To": "+1 (415) 555-0138",
        "Direction": "inbound",
    }

    unsigned = client.post("/api/v1/telephony/twilio/inbound", data=params)
    assert unsigned.status_code == 403

    first = client.post(
        "/api/v1/telephony/twilio/inbound", data=params, headers=_sign(INBOUND_URL, params)
    )
    assert first.status_code == 200, first.text
    # No published release is seeded, so routing must fall back rather than fail.
    assert "<Say" in first.text and "<Hangup" in first.text

    second = client.post(
        "/api/v1/telephony/twilio/inbound", data=params, headers=_sign(INBOUND_URL, params)
    )
    assert second.status_code == 200
    assert second.text == first.text

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        calls = session.exec(
            select(Call).where(Call.provider_call_id == "CA_inbound_route_test")
        ).all()
        events = session.exec(
            select(CarrierEvent).where(CarrierEvent.call_sid == "CA_inbound_route_test")
        ).all()
    assert len(calls) == 1
    assert len(events) == 1
    assert calls[0].direction == "inbound"
    assert calls[0].status == "missed"

    unknown_account = {
        **params,
        "AccountSid": OTHER_ACCOUNT_SID,
        "CallSid": "CA_unknown_account",
    }
    rejected = client.post(
        "/api/v1/telephony/twilio/inbound",
        data=unknown_account,
        headers=_sign(INBOUND_URL, unknown_account),
    )
    assert rejected.status_code == 403

    # A configured human destination is used when routing is unavailable.
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        number = session.get(PhoneNumber, "pn_01")
        number.carrier_config = {
            **number.carrier_config,
            "human_destination": "+14155550111",
        }
        session.add(number)
        session.commit()
    human_params = {**params, "CallSid": "CA_inbound_human"}
    human = client.post(
        "/api/v1/telephony/twilio/inbound",
        data=human_params,
        headers=_sign(INBOUND_URL, human_params),
    )
    assert human.status_code == 200
    assert "<Dial" in human.text
    assert "+14155550111" in human.text


def test_twilio_status_callback_dedup_and_absorption(
    client: TestClient, engine, monkeypatch
) -> None:
    _configure_public_base(monkeypatch)
    _seed_verified_connection(engine)

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add(
            Call(
                id="call_status_route_test",
                phone_number_id="pn_01",
                agent_id=None,
                direction="outbound",
                from_number="+14155550138",
                to_number="+14155550100",
                status="in_progress",
                outcome="Dialing",
                sentiment="neutral",
                duration_sec=0,
                cost=0,
                summary="Route test call",
                provider_call_id="CA_status_route_test",
                carrier_account_sid=ACCOUNT_SID,
                started_at=utcnow(),
            )
        )
        session.commit()

    completed = {
        "AccountSid": ACCOUNT_SID,
        "CallSid": "CA_status_route_test",
        "CallStatus": "completed",
        "CallDuration": "42",
        "To": "+14155550100",
        "From": "+14155550138",
    }
    first = client.post(
        "/api/v1/telephony/twilio/status",
        data=completed,
        headers=_sign(STATUS_URL, completed),
    )
    assert first.status_code == 204
    report_path = "/api/v1/telephony/calls/call_status_route_test"
    first_report = client.get(report_path).json()["voice_startup"]
    assert first_report["state"] == "answered"
    assert first_report["carrier_answered_at"]
    assert first_report["voice_agent_ready_at"] is None
    repeat = client.post(
        "/api/v1/telephony/twilio/status",
        data=completed,
        headers=_sign(STATUS_URL, completed),
    )
    assert repeat.status_code == 204

    late = {**completed, "CallStatus": "in-progress", "CallDuration": ""}
    late_response = client.post(
        "/api/v1/telephony/twilio/status", data=late, headers=_sign(STATUS_URL, late)
    )
    assert late_response.status_code == 204
    assert client.get(report_path).json()["voice_startup"] == first_report

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        call = session.get(Call, "call_status_route_test")
        events = session.exec(
            select(CarrierEvent).where(CarrierEvent.call_sid == "CA_status_route_test")
        ).all()
    assert call is not None
    # Terminal state is absorbing: the late active callback never reopens it.
    assert call.status == "completed"
    assert call.duration_sec == 42
    assert call.ended_at is not None
    # One event for the completed payload (deduped) and one for the late payload.
    assert len(events) == 2

    missing = {
        "AccountSid": ACCOUNT_SID,
        "CallSid": "CA_missing_call",
        "CallStatus": "completed",
    }
    unknown = client.post(
        "/api/v1/telephony/twilio/status",
        data=missing,
        headers=_sign(STATUS_URL, missing),
    )
    assert unknown.status_code == 404

    not_form = client.post(
        "/api/v1/telephony/twilio/status",
        content="CallSid=CA_status_route_test",
        headers={"Content-Type": "application/json"},
    )
    assert not_form.status_code == 415



@pytest.mark.parametrize("status", ["no-answer", "busy", "canceled"])
def test_signed_nonconnection_and_replay_do_not_claim_voice_ready_or_release_twice(
    client: TestClient, engine, monkeypatch, status
) -> None:
    _configure_public_base(monkeypatch)
    _seed_verified_connection(engine)
    sid = "CA_nonconnection"
    call_id = "call_nonconnection"
    reservation = "synthetic-reservation"
    released = []
    monkeypatch.setattr(
        "app.outbound_calls.release_prepared_reservation_id",
        lambda rid, workspace: released.append((rid, workspace)),
    )
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add(
            Call(
                id=call_id,
                phone_number_id="pn_01",
                direction="outbound",
                status="in_progress",
                outcome="Dialing",
                provider_call_id=sid,
                carrier_account_sid=ACCOUNT_SID,
                voice_reservation_id=reservation,
            )
        )
        session.commit()

    report_path = f"/api/v1/telephony/calls/{call_id}"
    callback = "/api/v1/telephony/twilio/status"
    params = {"AccountSid": ACCOUNT_SID, "CallSid": sid, "CallStatus": status}
    assert client.post(callback, data=params).status_code == 403
    assert client.get(report_path).json()["voice_startup"]["state"] == "unobserved"
    assert client.post(callback, data=params, headers=_sign(STATUS_URL, params)).status_code == 204
    report = client.get(report_path).json()["voice_startup"]
    assert report["state"] == "not_answered"
    assert report["carrier_unanswered_at"]
    assert report["carrier_answered_at"] is None
    assert report["voice_agent_ready_at"] is None
    assert client.post(callback, data=params, headers=_sign(STATUS_URL, params)).status_code == 204
    assert released == [(reservation, DEMO_WORKSPACE_ID)]

    contradictory = {**params, "CallStatus": "in-progress"}
    assert client.post(
        callback, data=contradictory, headers=_sign(STATUS_URL, contradictory)
    ).status_code == 204
    summary = client.get(report_path).json()
    assert summary["status"] == "missed"
    assert summary["voice_startup"] == report
    listing = client.get("/api/v1/telephony/calls").json()["items"]
    assert next(row for row in listing if row["id"] == call_id)["voice_startup"] == report
