"""Deterministic unit tests for Twilio call control and request signatures.

Everything here calls the pure helpers directly with an in-memory SQLite engine
from the shared ``engine`` fixture. No network calls are made and no FastAPI
route is exercised, so the tests stay deterministic without signing headers.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from app.call_control import (
    ResolvedCarrierAccount,
    VerifiedInboundNumber,
    apply_carrier_status,
    apply_dial_accepted,
    create_inbound_call,
    inbound_event_key,
    mark_call_ambiguous,
    mark_pending_outbound_call,
    normalize_twilio_params,
    record_status_callback,
    resolve_outbound_credentials,
    status_event_key,
)
from app.carrier import (
    CarrierUnavailableError,
    DialResult,
    TwilioCredentials,
    twilio_signature,
    validate_twilio_signature,
)
from app.compliance import normalize_phone
from app.core.db import TenantSession
from app.models import (
    Call,
    CarrierConnection,
    CarrierEvent,
    CarrierNumber,
    PhoneNumber,
)
from app.publication import AgentPublication, AgentRelease
from app.security import encrypt_secret
from tests.test_licensing import (
    _install_entitlement,
    licensing,  # noqa: F401 - pytest discovers the fixture
    real_now,
)


@pytest.fixture()
def license_service(request):
    """Reuse the signed-entitlement fixture from the licensing suite."""

    return request.getfixturevalue("licensing")


WORKSPACE_ID = "ws_demo"
ACCOUNT_SID = "AC" + "0" * 32
AUTH_TOKEN = "workspace-twilio-auth-token"
DEMO_TWILIO_NUMBER = "+1 (415) 555-0138"  # pn_01, seeded in ws_demo


# ---------------------------------------------------------------------------
# Local fixtures (conftest is owned by another agent and must not be edited)
# ---------------------------------------------------------------------------


@pytest.fixture()
def twilio_workspace(engine: Engine) -> dict[str, Any]:
    """A verified workspace Twilio connection + number registration for pn_01."""

    with Session(engine) as session:
        number = session.get(PhoneNumber, "pn_01")
        assert number is not None

        connection = CarrierConnection(
            id="cc_twilio_test",
            workspace_id=WORKSPACE_ID,
            provider="Twilio",
            name="Workspace Twilio",
            account_ref=ACCOUNT_SID,
            credentials_encrypted=encrypt_secret(AUTH_TOKEN),
            status="verified",
        )
        registration = CarrierNumber(
            id="cn_twilio_test",
            workspace_id=WORKSPACE_ID,
            carrier_connection_id=connection.id,
            phone_number_id=number.id,
            provider="Twilio",
            account_sid=ACCOUNT_SID,
            number_sid="PN" + "0" * 32,
            normalized_number=normalize_phone(number.number),
            status="verified",
        )
        session.add(connection)
        session.add(registration)
        session.commit()
        session.refresh(connection)
        session.refresh(registration)

        credentials = TwilioCredentials(
            account_sid=ACCOUNT_SID,
            auth_token=AUTH_TOKEN,
            source="workspace",
            connection_id=connection.id,
            workspace_id=WORKSPACE_ID,
        )
        return {
            "connection": connection,
            "registration": registration,
            "credentials": credentials,
            "verified": VerifiedInboundNumber(
                connection=connection,
                registration=registration,
                workspace_id=WORKSPACE_ID,
            ),
            "account": ResolvedCarrierAccount(
                credentials=credentials, connection=connection
            ),
        }


@pytest.fixture()
def published_agent(engine: Engine) -> None:
    """Publish the seeded hotel agent so inbound routing can succeed."""

    with TenantSession(engine, workspace_id=WORKSPACE_ID) as session:
        session.add(
            AgentRelease(
                id="ar_test_publish",
                workspace_id=WORKSPACE_ID,
                agent_id="hotel-reservation-agent",
                label="unit-test release",
                digest="0" * 64,
                snapshot={"agent": {}},
                created_by="usr_inni",
            )
        )
        session.add(
            AgentPublication(
                agent_id="hotel-reservation-agent",
                workspace_id=WORKSPACE_ID,
                release_id="ar_test_publish",
            )
        )
        session.commit()


def _call(**overrides: Any) -> Call:
    values: dict[str, Any] = {
        "id": "call_unit",
        "workspace_id": WORKSPACE_ID,
        "phone_number_id": "pn_01",
        "direction": "inbound",
        "status": "in_progress",
        "outcome": "Dialing",
        "provider_call_id": "CA_unit",
        "carrier_account_sid": ACCOUNT_SID,
        "duration_sec": 0,
        "ended_at": None,
    }
    values.update(overrides)
    return Call(**values)


# ---------------------------------------------------------------------------
# 1. Twilio request signatures
# ---------------------------------------------------------------------------


def test_twilio_signature_reproduces_canonical_vectors() -> None:
    """Match the twilio-python algorithm on its own published test vectors.

    ``carrier.twilio_signature`` implements exactly
    ``RequestValidator.compute_signature``: HMAC-SHA1 over the full URL plus the
    sorted ``key + value`` form parameters. The two values below are the
    authoritative vectors from twilio-python's test suite and the Twilio docs
    algorithm walk-through respectively.
    """

    # twilio-python tests/unit/request_validator/test_request_validator.py
    # token "12345", URI mycompany.com, From/Caller +14158675309.
    python_params = {
        "CallSid": "CA1234567890ABCDE",
        "Caller": "+14158675309",
        "Digits": "1234",
        "From": "+14158675309",
        "To": "+18005551212",
    }
    python_url = "https://mycompany.com/myapp.php?foo=1&bar=2"
    python_signature = "RSOYDt4T1cUTdK1PDd93/VVr8B8="
    assert twilio_signature("12345", python_url, python_params) == python_signature

    # Twilio docs "Explore the algorithm yourself" vector: example.com and
    # From/Caller +14158675310.
    docs_params = {
        "CallSid": "CA1234567890ABCDE",
        "Caller": "+14158675310",
        "Digits": "1234",
        "From": "+14158675310",
        "To": "+18005551212",
    }
    docs_url = "https://example.com/myapp.php?foo=1&bar=2"
    assert (
        twilio_signature("12345", docs_url, docs_params)
        == "L/OH5YylLD5NRKLltdqwSvS0BnU="
    )


def test_validate_twilio_signature_rejects_tampering_and_wrong_token() -> None:
    params = {
        "CallSid": "CA1234567890ABCDE",
        "Caller": "+14158675309",
        "Digits": "1234",
        "From": "+14158675309",
        "To": "+18005551212",
    }
    url = "https://mycompany.com/myapp.php?foo=1&bar=2"
    good = twilio_signature("12345", url, params)

    assert validate_twilio_signature("12345", url, params, good) is True
    assert validate_twilio_signature("12345", url, params, good[:-1] + "A") is False
    assert validate_twilio_signature("54321", url, params, good) is False
    assert validate_twilio_signature("12345", url + "?extra=1", params, good) is False
    # Empty token or signature always fails closed.
    assert validate_twilio_signature("", url, params, good) is False
    assert validate_twilio_signature("12345", url, params, "") is False


# ---------------------------------------------------------------------------
# 2. Callback body projection
# ---------------------------------------------------------------------------


def test_normalize_twilio_params_allowlist_and_truncation() -> None:
    params = {
        "CallSid": "CA1",
        "AccountSid": "AC1",
        "ParentCallSid": "CA0",
        "From": "f" * 250,
        "To": "t" * 250,
        "CallStatus": "completed",
        "Direction": "inbound",
        "CallDuration": "5",
        "Timestamp": "Mon, 01 Jan 2026 00:00:00 +0000",
        "SequenceNumber": "1",
        "CallerName": "Alice",
        "ErrorCode": "32001",
        "ErrorMessage": "e" * 600,
        # Secret-looking keys that are deliberately not on the allowlist.
        "AuthToken": "super-secret",
        "ApiKey": "super-secret",
        "Password": "super-secret",
        "Digits": "1234",
    }

    normalized = normalize_twilio_params(params)

    assert normalized["CallSid"] == "CA1"
    assert normalized["CallStatus"] == "completed"
    assert normalized["From"] == "f" * 200
    assert normalized["To"] == "t" * 200
    assert normalized["ErrorMessage"] == "e" * 500

    for key in ("AuthToken", "ApiKey", "Password", "Digits"):
        assert key not in normalized

    assert set(normalized) == {
        "CallSid",
        "AccountSid",
        "ParentCallSid",
        "From",
        "To",
        "CallStatus",
        "Direction",
        "CallDuration",
        "Timestamp",
        "SequenceNumber",
        "CallerName",
        "ErrorCode",
        "ErrorMessage",
    }


def test_normalize_twilio_params_truncates_values_returned_from_untrusted_source() -> None:
    """Only the first 200 (500 for ErrorMessage) characters survive."""

    normalized = normalize_twilio_params(
        {"CallSid": "C" * 900, "ErrorMessage": "E" * 900}
    )
    assert normalized["CallSid"] == "C" * 200
    assert normalized["ErrorMessage"] == "E" * 500


# ---------------------------------------------------------------------------
# 3. Deduplication keys
# ---------------------------------------------------------------------------


def test_inbound_event_key_is_stable_and_input_sensitive() -> None:
    assert inbound_event_key("AC1", "CA1") == inbound_event_key("AC1", "CA1")
    assert inbound_event_key("AC1", "CA1") == inbound_event_key("ac1", "CA1")
    assert inbound_event_key("AC1", "CA1") != inbound_event_key("AC2", "CA1")
    assert inbound_event_key("AC1", "CA1") != inbound_event_key("AC1", "CA2")


def test_status_event_key_is_stable_and_input_sensitive() -> None:
    normalized = {"CallSid": "CA1", "CallStatus": "completed"}

    assert status_event_key("AC1", normalized) == status_event_key("AC1", dict(normalized))
    assert status_event_key("AC1", normalized) == status_event_key("ac1", normalized)
    assert status_event_key("AC1", normalized) != status_event_key("AC2", normalized)
    assert status_event_key("AC1", normalized) != status_event_key(
        "AC1", {**normalized, "CallStatus": "ringing"}
    )
    assert status_event_key("AC1", normalized) != inbound_event_key("AC1", "CA1")


# ---------------------------------------------------------------------------
# 4. apply_carrier_status state machine
# ---------------------------------------------------------------------------


def test_apply_carrier_status_active_sequence_and_outcome_ranking() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    call = _call()
    base = {"CallSid": "CA_unit", "AccountSid": ACCOUNT_SID}

    assert apply_carrier_status(
        call, {**base, "CallStatus": "queued"}, received_at=now
    ) is True
    assert call.status == "in_progress"
    assert call.outcome == "Dialing"

    assert apply_carrier_status(
        call, {**base, "CallStatus": "ringing"}, received_at=now
    ) is True
    assert call.outcome == "Ringing"

    assert apply_carrier_status(
        call, {**base, "CallStatus": "in-progress"}, received_at=now
    ) is True
    assert call.outcome == "Connected"

    # A lower-ranked active callback must not regress the outcome.
    assert apply_carrier_status(
        call, {**base, "CallStatus": "ringing"}, received_at=now
    ) is True
    assert call.outcome == "Connected"

    assert apply_carrier_status(
        call,
        {**base, "CallStatus": "completed", "CallDuration": "12"},
        received_at=now,
    ) is True
    assert call.status == "completed"
    assert call.outcome == "Completed"
    assert call.ended_at == now
    assert call.duration_sec == 12


def test_apply_carrier_status_unknown_status_is_ignored() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    call = _call()
    assert apply_carrier_status(
        call,
        {"CallSid": "CA_unit", "AccountSid": ACCOUNT_SID, "CallStatus": "bogus"},
        received_at=now,
    ) is False
    assert call.status == "in_progress"
    assert call.outcome == "Dialing"


def test_apply_carrier_status_terminal_is_absorbing() -> None:
    ended = datetime(2026, 1, 1, tzinfo=UTC)
    call = _call(status="completed", outcome="Completed", ended_at=ended, duration_sec=10)
    later = datetime(2026, 1, 1, 0, 5, tzinfo=UTC)

    changed = apply_carrier_status(
        call,
        {"CallSid": "CA_unit", "AccountSid": ACCOUNT_SID, "CallStatus": "in-progress"},
        received_at=later,
    )

    assert changed is False
    assert call.status == "completed"
    assert call.outcome == "Completed"
    assert call.ended_at == ended
    assert call.duration_sec == 10
    # The callback timestamp is still recorded even though the state is frozen.
    assert call.last_carrier_event_at == later


def test_apply_carrier_status_late_terminal_only_fills_missing_metadata() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    later = datetime(2026, 1, 1, 0, 1, tzinfo=UTC)
    base = {"CallSid": "CA_unit", "AccountSid": ACCOUNT_SID}

    # Same terminal class with ended_at/duration missing: they get filled, but
    # the established outcome is not rewritten and the state does not change.
    call = _call(status="missed", outcome="No answer", ended_at=None, duration_sec=0)
    assert apply_carrier_status(
        call, {**base, "CallStatus": "busy", "CallDuration": "42"}, received_at=now
    ) is False
    assert call.status == "missed"
    assert call.outcome == "No answer"
    assert call.ended_at == now
    assert call.duration_sec == 42

    # Already populated: nothing is overwritten.
    assert apply_carrier_status(
        call, {**base, "CallStatus": "no-answer", "CallDuration": "99"}, received_at=later
    ) is False
    assert call.ended_at == now
    assert call.duration_sec == 42

    # A different terminal class cannot fill or change anything.
    other = _call(status="completed", outcome="Completed", ended_at=None, duration_sec=0)
    assert apply_carrier_status(
        other, {**base, "CallStatus": "failed", "CallDuration": "7"}, received_at=later
    ) is False
    assert other.status == "completed"
    assert other.ended_at is None
    assert other.duration_sec == 0


# ---------------------------------------------------------------------------
# 5. Inbound call creation + idempotency
# ---------------------------------------------------------------------------


def _inbound_params(call_sid: str) -> dict[str, str]:
    return {
        "CallSid": call_sid,
        "AccountSid": ACCOUNT_SID,
        "From": "+14155550100",
        "To": DEMO_TWILIO_NUMBER,
        "CallStatus": "ringing",
    }


FALLBACK_TWIML = (
    '<Response><Say voice="alice">This number is not available right now. '
    "Please try again later.</Say><Hangup/></Response>"
)


def test_create_inbound_call_creates_one_call_and_is_idempotent(
    engine: Engine, twilio_workspace: dict[str, Any]
) -> None:
    params = _inbound_params("CA_inbound_0001")

    first = create_inbound_call(
        engine,
        account_sid=ACCOUNT_SID,
        credentials=twilio_workspace["credentials"],
        registration=twilio_workspace["verified"],
        params=params,
    )
    assert first.created is True
    assert first.call.direction == "inbound"
    assert first.call.provider_call_id == "CA_inbound_0001"
    assert first.call.carrier_account_sid == ACCOUNT_SID
    # pn_01 has an agent but no published release, so it routes to the fallback.
    assert first.routing_reason == "Assigned agent is not published"
    assert first.call.status == "missed"
    assert first.twiml == FALLBACK_TWIML
    # Admission is evaluated once for inbound routing and persisted on the call
    # (development fallback persists the check time with no entitlement id).
    assert first.call.admission_checked_at is not None
    assert first.call.admission_entitlement_id is None

    with TenantSession(engine, workspace_id=WORKSPACE_ID) as session:
        calls = session.exec(
            select(Call).where(Call.provider_call_id == "CA_inbound_0001")
        ).all()
        assert len(calls) == 1
        assert calls[0].id == first.call.id

        events = session.exec(
            select(CarrierEvent).where(
                CarrierEvent.event_key == inbound_event_key(ACCOUNT_SID, "CA_inbound_0001")
            )
        ).all()
        assert len(events) == 1
        assert events[0].event_type == "inbound"
        assert events[0].call_id == first.call.id
        assert events[0].normalized["routing"] == "fallback"

        number = session.get(PhoneNumber, "pn_01")
        assert number is not None
        assert number.inbound == 313  # seeded 312 + 1

    # A second signed delivery with the same CallSid is deduplicated.
    second = create_inbound_call(
        engine,
        account_sid=ACCOUNT_SID,
        credentials=twilio_workspace["credentials"],
        registration=twilio_workspace["verified"],
        params=dict(params),
    )
    assert second.created is False
    assert second.call.id == first.call.id
    assert second.routing_reason == "Assigned agent is not published"
    assert second.twiml == FALLBACK_TWIML

    with TenantSession(engine, workspace_id=WORKSPACE_ID) as session:
        assert (
            len(
                session.exec(
                    select(Call).where(Call.provider_call_id == "CA_inbound_0001")
                ).all()
            )
            == 1
        )
        assert (
            len(
                session.exec(
                    select(CarrierEvent).where(
                        CarrierEvent.event_key
                        == inbound_event_key(ACCOUNT_SID, "CA_inbound_0001")
                    )
                ).all()
            )
            == 1
        )
        number = session.get(PhoneNumber, "pn_01")
        assert number is not None
        assert number.inbound == 313  # not double counted


def test_inbound_routing_falls_back_when_license_inactive(
    engine: Engine, twilio_workspace: dict[str, Any], published_agent: None, monkeypatch
) -> None:
    from app.core.config import get_settings

    monkeypatch.setenv("ONEONE_LICENSE_DEV_MODE", "false")
    get_settings.cache_clear()
    result = create_inbound_call(
        engine,
        account_sid=ACCOUNT_SID,
        credentials=twilio_workspace["credentials"],
        registration=twilio_workspace["verified"],
        params=_inbound_params("CA_license_block"),
    )
    # Even with a published agent, an inactive installation license routes the
    # call to the configured spoken fallback instead of admitting a session.
    assert result.routing_reason == "OneOne access is not active"
    assert result.call.status == "missed"
    assert "<Say" in result.twiml
    with TenantSession(engine, workspace_id=WORKSPACE_ID) as session:
        event = session.exec(
            select(CarrierEvent).where(
                CarrierEvent.event_key == inbound_event_key(ACCOUNT_SID, "CA_license_block")
            )
        ).one()
        assert event.normalized["routing"] == "fallback"
        assert event.normalized["routing_reason"] == "OneOne access is not active"


def test_inbound_call_persists_licensing_admission_evidence(
    engine: Engine, twilio_workspace: dict[str, Any], published_agent: None, license_service
) -> None:
    _install_entitlement(engine, license_service, base=real_now(), entitlement_id="ent_inbound")
    result = create_inbound_call(
        engine,
        account_sid=ACCOUNT_SID,
        credentials=twilio_workspace["credentials"],
        registration=twilio_workspace["verified"],
        params=_inbound_params("CA_license_evidence"),
    )
    assert result.routing_reason == "Agent"
    assert result.call.status == "in_progress"
    assert result.call.admission_entitlement_id == "ent_inbound"
    assert result.call.admission_checked_at is not None


def test_active_inbound_call_finishes_after_license_expiry(
    engine: Engine, twilio_workspace: dict[str, Any], published_agent: None, monkeypatch
) -> None:
    from app.core.config import get_settings

    created = create_inbound_call(
        engine,
        account_sid=ACCOUNT_SID,
        credentials=twilio_workspace["credentials"],
        registration=twilio_workspace["verified"],
        params=_inbound_params("CA_active_finish"),
    )
    assert created.routing_reason == "Agent"
    assert created.call.status == "in_progress"

    # Access expires while the call is active; the status callback still applies
    # and the already-admitted call finishes normally.
    monkeypatch.setenv("ONEONE_LICENSE_DEV_MODE", "false")
    get_settings.cache_clear()
    result = record_status_callback(
        engine,
        account=twilio_workspace["account"],
        params={
            "CallSid": "CA_active_finish",
            "AccountSid": ACCOUNT_SID,
            "CallStatus": "completed",
            "CallDuration": "42",
        },
    )
    assert result.outcome == "applied"
    with TenantSession(engine, workspace_id=WORKSPACE_ID) as session:
        call = session.get(Call, created.call.id)
        assert call.status == "completed"
        assert call.duration_sec == 42
        assert call.ended_at is not None


# ---------------------------------------------------------------------------
# 6. Status callbacks
# ---------------------------------------------------------------------------


def test_record_status_callback_unknown_call_sid(
    engine: Engine, twilio_workspace: dict[str, Any]
) -> None:
    result = record_status_callback(
        engine,
        account=twilio_workspace["account"],
        params={
            "CallSid": "CA_never_seen",
            "AccountSid": ACCOUNT_SID,
            "CallStatus": "completed",
        },
    )

    assert result.outcome == "unknown"
    assert result.call_id is None
    with Session(engine) as session:
        assert (
            session.exec(
                select(CarrierEvent).where(CarrierEvent.call_sid == "CA_never_seen")
            ).all()
            == []
        )


def test_record_status_callback_applied_then_duplicate(
    engine: Engine, twilio_workspace: dict[str, Any], published_agent: None
) -> None:
    created = create_inbound_call(
        engine,
        account_sid=ACCOUNT_SID,
        credentials=twilio_workspace["credentials"],
        registration=twilio_workspace["verified"],
        params=_inbound_params("CA_status_0001"),
    )
    # The agent is published, so the call is tracked as active.
    assert created.created is True
    assert created.routing_reason == "Agent"
    assert created.call.status == "in_progress"

    status_params = {
        "CallSid": "CA_status_0001",
        "AccountSid": ACCOUNT_SID,
        "CallStatus": "completed",
        "CallDuration": "37",
    }

    first = record_status_callback(
        engine, account=twilio_workspace["account"], params=status_params
    )
    assert first.outcome == "applied"
    assert first.call_id == created.call.id
    assert first.status == "completed"

    second = record_status_callback(
        engine, account=twilio_workspace["account"], params=dict(status_params)
    )
    assert second.outcome == "duplicate"
    assert second.call_id == created.call.id

    with TenantSession(engine, workspace_id=WORKSPACE_ID) as session:
        call = session.get(Call, created.call.id)
        assert call is not None
        assert call.status == "completed"
        assert call.duration_sec == 37
        assert call.ended_at is not None
        # Exactly one status event was persisted for the repeated delivery.
        status_events = session.exec(
            select(CarrierEvent).where(
                CarrierEvent.call_id == created.call.id,
                CarrierEvent.event_type == "status",
            )
        ).all()
        assert len(status_events) == 1


# ---------------------------------------------------------------------------
# 7. Outbound dial reconciliation
# ---------------------------------------------------------------------------


def test_outbound_dial_reconciliation(engine: Engine) -> None:
    with TenantSession(engine, workspace_id=WORKSPACE_ID) as session:
        number = session.get(PhoneNumber, "pn_01")
        assert number is not None

        pending = mark_pending_outbound_call(
            session,
            number,
            to_number="+14155550123",
            agent_id="hotel-reservation-agent",
            summary="Unit test dial",
            account_sid=ACCOUNT_SID,
        )
        assert pending.direction == "outbound"
        assert pending.status == "in_progress"
        assert pending.provider_call_id == ""
        assert pending.carrier_request_state == "pending"

        accepted = apply_dial_accepted(
            session,
            pending,
            DialResult(
                provider_call_id="CA_out_1",
                from_number=number.number,
                to_number="+14155550123",
                account_sid=ACCOUNT_SID,
            ),
        )
        assert accepted is True
        assert pending.provider_call_id == "CA_out_1"
        assert pending.carrier_request_state == "accepted"

        # A callback that already stamped a different provider id conflicts.
        conflict = mark_pending_outbound_call(
            session,
            number,
            to_number="+14155550124",
            agent_id="hotel-reservation-agent",
            summary="Unit test dial conflict",
        )
        conflict.provider_call_id = "CA_callback_first"
        session.flush()
        conflict_accepted = apply_dial_accepted(
            session,
            conflict,
            DialResult(
                provider_call_id="CA_out_2",
                from_number=number.number,
                to_number="+14155550124",
            ),
        )
        assert conflict_accepted is False
        assert conflict.carrier_request_state == "conflict"
        # The pre-existing identity is preserved.
        assert conflict.provider_call_id == "CA_callback_first"
        assert conflict.outcome == "Carrier identity conflict"

        ambiguous = mark_pending_outbound_call(
            session,
            number,
            to_number="+14155550125",
            agent_id="hotel-reservation-agent",
            summary="Unit test dial ambiguous",
        )
        mark_call_ambiguous(session, ambiguous)
        assert ambiguous.carrier_request_state == "ambiguous"
        assert ambiguous.outcome == "Dial outcome unknown"

        session.commit()


# ---------------------------------------------------------------------------
# 7. Outbound credential resolution fails closed
# ---------------------------------------------------------------------------


def test_resolve_outbound_credentials_requires_verified_registration(
    engine: Engine,
) -> None:
    # With no verified workspace registration and installation credentials
    # disabled by default, outbound dialing must refuse rather than silently use
    # an unverified legacy account.
    with Session(engine) as session:
        number = session.get(PhoneNumber, "pn_01")
        assert number is not None
        with pytest.raises(CarrierUnavailableError):
            resolve_outbound_credentials(session, number)


def test_resolve_outbound_credentials_uses_verified_workspace_account(
    engine: Engine, twilio_workspace: dict[str, Any]
) -> None:
    with Session(engine) as session:
        number = session.get(PhoneNumber, "pn_01")
        assert number is not None
        credentials = resolve_outbound_credentials(session, number)
    assert credentials is not None
    assert credentials.source == "workspace"
    assert credentials.account_sid == ACCOUNT_SID
    assert credentials.connection_id == twilio_workspace["connection"].id

