"""Focused coverage for private call recordings.

The suite is deterministic and never reaches a carrier or object store. It
exercises policy/consent gating, idempotent capture start, authenticated and
idempotent callbacks, durable retrieval/deletion jobs, private storage, byte
range playback, retention, and workspace authorization.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from app.carrier import (
    CarrierAmbiguousError,
    CarrierRequestError,
    TwilioCredentials,
    twilio_signature,
)
from app.compliance import normalize_phone
from app.core.config import get_settings
from app.core.db import TenantSession
from app.models import (
    Call,
    CallRecording,
    CallRecordingPolicy,
    CarrierConnection,
    CarrierEvent,
    CarrierNumber,
    PhoneNumber,
    RecordingConsentEvent,
    RecordingJob,
    Workspace,
    utcnow,
)
from app.recording_carrier import RecordingStartResult
from app.recording_jobs import (
    claim_job,
    process_delete_job,
    process_job,
    process_start_job,
    recover_jobs,
)
from app.recording_storage import (
    FilesystemRecordingStorage,
    clear_recording_storage_cache,
    get_recording_storage,
    key_belongs_to_workspace,
)
from app.recordings import (
    create_policy,
    enqueue_capture_start,
    expire_recordings,
    get_policy,
    handle_recording_callback,
    record_consent,
    record_disclosure_played,
    request_recording_deletion,
    start_capture,
    withdraw_consent,
)
from app.security import encrypt_secret
from app.seed import DEMO_WORKSPACE_ID

ACCOUNT_SID = "AC" + "A" * 32
NUMBER_SID = "PN" + "B" * 32
OTHER_ACCOUNT_SID = "AC" + "C" * 32
TOKEN = "test-twilio-auth-token-0123456789"
BASE_URL = "https://gateway.example.com"
STATUS_URL = f"{BASE_URL}/api/v1/telephony/twilio/recording-status"
GATE_URL = f"{BASE_URL}/api/v1/telephony/twilio/recording-gate"


@pytest.fixture(autouse=True)
def offline_recording_stop(monkeypatch):
    monkeypatch.setattr("app.recording_jobs.stop_call_recording", lambda *_: True)


def _credentials() -> TwilioCredentials:
    return TwilioCredentials(
        account_sid=ACCOUNT_SID,
        auth_token=TOKEN,
        source="workspace",
        connection_id="cc_rec",
        workspace_id=DEMO_WORKSPACE_ID,
    )


def _configure_base(monkeypatch) -> None:
    monkeypatch.setenv("ONEONE_TELEPHONY_PUBLIC_BASE_URL", BASE_URL)
    get_settings.cache_clear()


def _seed_connection(
    engine, *, workspace_id: str = DEMO_WORKSPACE_ID, connection_id: str = "cc_rec"
):
    with TenantSession(engine, workspace_id=workspace_id) as session:
        connection = CarrierConnection(
            id=connection_id,
            workspace_id=workspace_id,
            provider="Twilio",
            name="Primary",
            account_ref=ACCOUNT_SID,
            credentials_encrypted=encrypt_secret(TOKEN),
            status="connected",
            verified_at=utcnow(),
        )
        registration = CarrierNumber(
            id=f"cn_{connection_id}",
            workspace_id=workspace_id,
            carrier_connection_id=connection.id,
            phone_number_id="pn_01",
            provider="Twilio",
            account_sid=ACCOUNT_SID,
            number_sid=NUMBER_SID,
            normalized_number=normalize_phone("+1 (415) 555-0138"),
            status="verified",
            capabilities={"voice": True},
            verified_at=utcnow(),
        )
        session.add(connection)
        session.add(registration)
        session.commit()


def _make_call(
    engine,
    *,
    call_id: str = "call_rec_1",
    provider_call_id: str = "CA_rec_1",
    workspace_id: str = DEMO_WORKSPACE_ID,
    phone_number_id: str = "pn_01",
) -> None:
    with TenantSession(engine, workspace_id=workspace_id) as session:
        session.add(
            Call(
                id=call_id,
                phone_number_id=phone_number_id,
                agent_id=None,
                direction="inbound",
                from_number="+14155550100",
                to_number="+14155550138",
                status="in_progress",
                outcome="In progress",
                sentiment="neutral",
                duration_sec=0,
                cost=0,
                summary="",
                provider_call_id=provider_call_id,
                carrier_account_sid=ACCOUNT_SID,
                started_at=utcnow(),
            )
        )
        session.commit()


def _create_policy(
    engine,
    call_id: str,
    *,
    mode: str = "disclosure",
    enabled: bool = True,
    number_enabled: bool = True,
    workspace_id: str = DEMO_WORKSPACE_ID,
):
    with TenantSession(engine, workspace_id=workspace_id) as session:
        workspace = session.get(Workspace, workspace_id)
        workspace.recording_consent_mode = mode
        workspace.recording_enabled = enabled
        number = session.get(PhoneNumber, "pn_01")
        number.recording_enabled = number_enabled
        session.add(workspace)
        session.add(number)
        call = session.get(Call, call_id)
        policy = create_policy(session, call, number)
        session.commit()
        return policy.id, policy.status


def _policy_status(engine, call_id: str):
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, call_id)
        return policy.status if policy is not None else None


def _latest_recording(engine, call_id: str):
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, call_id)
        return session.exec(
            select(CallRecording)
            .where(CallRecording.policy_id == policy.id)
            .order_by(CallRecording.created_at.desc())
        ).first()


# ---------------------------------------------------------------------------
# Policy and consent gating
# ---------------------------------------------------------------------------


def test_recording_disabled_when_workspace_or_number_disabled(engine) -> None:
    _make_call(engine)
    _, status = _create_policy(engine, "call_rec_1", enabled=False)
    assert status == "disabled"
    _make_call(engine, call_id="call_rec_2", provider_call_id="CA_rec_2")
    _, status = _create_policy(engine, "call_rec_2", mode="none", number_enabled=False)
    assert status == "disabled"


def test_disclosure_mode_requires_disclosure_then_ready(engine) -> None:
    _make_call(engine)
    _, status = _create_policy(engine, "call_rec_1", mode="disclosure")
    assert status == "awaiting_disclosure"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        record_disclosure_played(session, policy, method="twiml", event_key="d1")
        session.commit()
    assert _policy_status(engine, "call_rec_1") == "ready"


def test_explicit_mode_requires_disclosure_and_consent(engine) -> None:
    _make_call(engine)
    _, status = _create_policy(engine, "call_rec_1", mode="explicit")
    assert status == "awaiting_disclosure"

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        # Consent before disclosure stays blocked.
        record_consent(
            session, policy, granted=True, method="dtmf", event_key="c1", evidence={}
        )
        session.commit()
    assert _policy_status(engine, "call_rec_1") == "awaiting_disclosure"

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        record_disclosure_played(session, policy, method="twiml", event_key="d1")
        session.commit()
    assert _policy_status(engine, "call_rec_1") == "awaiting_consent"

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        grant_event, _ = record_consent(
            session, policy, granted=True, method="dtmf", event_key="c2", evidence={}
        )
        session.commit()
        grant_key = grant_event.event_key
    assert _policy_status(engine, "call_rec_1") == "ready"

    # A repeated grant (same deterministic evidence key) does not add a row.
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        record_consent(
            session, policy, granted=True, method="dtmf", event_key="c2", evidence={}
        )
        session.commit()
        events = session.exec(
            select(RecordingConsentEvent).where(
                RecordingConsentEvent.policy_id == policy.id
            )
        ).all()
        repeated = [event for event in events if event.event_key == grant_key]
        # Consent keys are bounded digests scoped to the policy.
        assert len(grant_key) == 64
        assert all(len(event.event_key) == 64 for event in events)
    assert len(repeated) == 1


def test_deny_and_withdraw_stop_capture_and_request_deletion(engine, tmp_path) -> None:
    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode="disclosure")
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:

        policy = get_policy(session, "call_rec_1")
        record_disclosure_played(session, policy, method="twiml", event_key="d1")
        recording = CallRecording(
            id="rec_deny",
            workspace_id=DEMO_WORKSPACE_ID,
            call_id="call_rec_1",
            policy_id=policy.id,
            account_sid=ACCOUNT_SID,
            provider_call_sid="CA_rec_1",
            provider_recording_sid="RE_deny",
            status="available",
            storage_key="workspaces/ws_demo/recordings/rec_deny.mp3",
        )
        session.add(recording)
        session.commit()
        _, jobs = withdraw_consent(
            session, policy, method="workspace_api", event_key="w1"
        )
        session.commit()
        job_kinds = [job.kind for job in jobs]
    assert _policy_status(engine, "call_rec_1") == "withdrawn"
    assert job_kinds == ["delete"]
    recording = _latest_recording(engine, "call_rec_1")
    assert recording.status == "deletion_pending"


def test_campaign_prior_consent_association_and_withdrawal(engine) -> None:
    from app.models import (
        CampaignAttempt,
        CampaignContact,
        CampaignDispatchJob,
        OutboundCampaign,
    )

    now = utcnow()
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = OutboundCampaign(
            id="camp_rec",
            workspace_id=DEMO_WORKSPACE_ID,
            name="Recording campaign",
            agent_id="agent_rec",
            status="running",
            consent_confirmed=True,
            consent_source="web_form",
            consent_confirmed_at=now,
            consent_confirmed_by="usr_owner",
            start_date=now,
        )
        contact = CampaignContact(
            id=1,
            workspace_id=DEMO_WORKSPACE_ID,
            campaign_id=campaign.id,
            phone="+14155550100",
            name="Recorded contact",
            consent_confirmed=True,
            consent_source="web_form",
            consent_confirmed_at=now,
            consent_confirmed_by="usr_owner",
        )
        session.add(campaign)
        session.commit()
        session.add(contact)
        session.commit()
        job = CampaignDispatchJob(
            id="cdj_rec",
            workspace_id=DEMO_WORKSPACE_ID,
            campaign_id=campaign.id,
            contact_id=contact.id,
            status="dialing",
        )
        session.add(job)
        session.commit()
        session.add(
            Call(
                id="call_camp_rec",
                phone_number_id="pn_01",
                agent_id="agent_rec",
                direction="outbound",
                from_number="+14155550138",
                to_number="+14155550100",
                status="in_progress",
                summary="",
                provider_call_id="CA_camp_rec",
                carrier_account_sid=ACCOUNT_SID,
                campaign_id=campaign.id,
                campaign_attempt_id=1,
                started_at=now,
            )
        )
        session.commit()
        session.add(
            CampaignAttempt(
                id=1,
                workspace_id=DEMO_WORKSPACE_ID,
                campaign_id=campaign.id,
                contact_id=contact.id,
                job_id=job.id,
                call_id="call_camp_rec",
                attempt_number=1,
                status="accepted",
                accepted_at=now,
            )
        )
        session.commit()

    _, status = _create_policy(engine, "call_camp_rec", mode="prior_consent")
    assert status == "ready"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_camp_rec")
        events = session.exec(
            select(RecordingConsentEvent).where(
                RecordingConsentEvent.policy_id == policy.id
            )
        ).all()
    assert [event.event_type for event in events] == ["prior_consent"]

    # Withdrawal invalidates the evidence for a later call.
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        first_attempt = session.get(CampaignAttempt, 1)
        first_attempt.status = "completed"
        contact = session.get(CampaignContact, 1)
        contact.consent_withdrawn_at = utcnow()
        session.add(first_attempt)
        session.add(contact)
        session.commit()
    _make_call(
        engine, call_id="call_camp_rec2", provider_call_id="CA_camp_rec2"
    )
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        call = session.get(Call, "call_camp_rec2")
        call.campaign_id = "camp_rec"
        call.campaign_attempt_id = 2
        session.add(call)
        session.add(
            CampaignAttempt(
                id=2,
                workspace_id=DEMO_WORKSPACE_ID,
                campaign_id="camp_rec",
                contact_id=1,
                job_id="cdj_rec",
                call_id="call_camp_rec2",
                attempt_number=2,
                status="accepted",
                accepted_at=utcnow(),
            )
        )
        session.commit()
    _, status = _create_policy(engine, "call_camp_rec2", mode="prior_consent")
    assert status == "blocked"


def test_prior_consent_requires_campaign_evidence(engine) -> None:
    _make_call(engine)
    _, status = _create_policy(engine, "call_rec_1", mode="prior_consent")
    # No verified campaign evidence exists, so capture stays blocked.
    assert status == "blocked"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        assert policy.blocked_reason == "prior_consent_missing"


# ---------------------------------------------------------------------------
# Capture start
# ---------------------------------------------------------------------------


def test_start_capture_is_idempotent_and_gated(engine, monkeypatch) -> None:
    _configure_base(monkeypatch)
    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode="disclosure")
    calls: list[str] = []

    def starter(credentials, call_sid, *, status_callback_url):
        calls.append(call_sid)
        return RecordingStartResult(
            recording_sid="RE_1",
            status="in-progress",
            channels="dual",
            source="StartCallRecordingAPI",
            track="both",
            duration_sec=0,
            account_sid=ACCOUNT_SID,
        )

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        call = session.get(Call, "call_rec_1")
        number = session.get(PhoneNumber, "pn_01")
        gated = start_capture(session, policy, call, number, starter=starter)
        assert gated["status"] == "awaiting_disclosure"
        assert calls == []

        record_disclosure_played(session, policy, method="twiml", event_key="d1")
        session.commit()
        first = start_capture(
            session,
            policy,
            call,
            number,
            credentials=_credentials(),
            starter=starter,
        )
        assert first["status"] == "requested"
        second = start_capture(
            session,
            policy,
            call,
            number,
            credentials=_credentials(),
            starter=starter,
        )
        assert second["status"] in {"started", "already_started", "requested"}
    # Exactly one carrier start, one recording row, one retrieval job.
    assert calls == ["CA_rec_1"]
    recording = _latest_recording(engine, "call_rec_1")
    assert recording.provider_recording_sid == "RE_1"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        jobs = session.exec(
            select(RecordingJob).where(RecordingJob.recording_id == recording.id)
        ).all()
    assert len(jobs) == 1 and jobs[0].kind == "retrieve"


def test_ambiguous_start_records_request_without_second_attempt(engine, monkeypatch) -> None:
    _configure_base(monkeypatch)
    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode="disclosure")

    def starter(credentials, call_sid, *, status_callback_url):
        raise CarrierAmbiguousError("timeout")

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        record_disclosure_played(session, policy, method="twiml", event_key="d1")
        session.commit()
        result = start_capture(
            session,
            policy,
            session.get(Call, "call_rec_1"),
            session.get(PhoneNumber, "pn_01"),
            credentials=_credentials(),
            starter=starter,
        )
    assert result["status"] == "requested"
    recording = _latest_recording(engine, "call_rec_1")
    assert recording.status == "requested"
    assert recording.failure_reason == "start_ambiguous"


def test_definite_start_failure_is_diagnosable(engine, monkeypatch) -> None:
    _configure_base(monkeypatch)
    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode="disclosure")

    def starter(credentials, call_sid, *, status_callback_url):
        raise CarrierRequestError("bad request")

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        record_disclosure_played(session, policy, method="twiml", event_key="d1")
        session.commit()
        result = start_capture(
            session,
            policy,
            session.get(Call, "call_rec_1"),
            session.get(PhoneNumber, "pn_01"),
            credentials=_credentials(),
            starter=starter,
        )
    assert result["status"] == "failed"
    assert _policy_status(engine, "call_rec_1") == "failed"
    recording = _latest_recording(engine, "call_rec_1")
    assert recording.status == "failed"


# ---------------------------------------------------------------------------
# Carrier callbacks
# ---------------------------------------------------------------------------


def _begin_capture(engine, monkeypatch, *, mode="disclosure"):
    _configure_base(monkeypatch)
    _seed_connection(engine)
    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode=mode)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        record_disclosure_played(session, policy, method="twiml", event_key="d1")
        if mode == "explicit":
            record_consent(
                session, policy, granted=True, method="dtmf", event_key="c1", evidence={}
            )
        session.commit()
        policy.capture_started_at = utcnow()
        policy.status = "started"
        session.add(policy)
        session.commit()


def _callback_params(**overrides) -> dict[str, str]:
    params = {
        "AccountSid": ACCOUNT_SID,
        "CallSid": "CA_rec_1",
        "RecordingSid": "RE_callback",
        "RecordingStatus": "completed",
        "RecordingDuration": "12",
        "RecordingChannels": "dual",
        "RecordingTrack": "both",
        "RecordingSource": "StartCallRecordingAPI",
        "RecordingStartTime": "2026-11-21T00:00:00Z",
        "RecordingUrl": "https://api.twilio.com/should-not-be-persisted",
    }
    params.update(overrides)
    return params


def _sign(params: dict[str, str], url: str = STATUS_URL) -> dict[str, str]:
    return {"X-Twilio-Signature": twilio_signature(TOKEN, url, params)}


def test_recording_status_callback_is_signed_and_idempotent(
    client: TestClient, engine, monkeypatch
) -> None:
    _begin_capture(engine, monkeypatch)
    params = _callback_params()

    unsigned = client.post(
        "/api/v1/telephony/twilio/recording-status", data=params
    )
    assert unsigned.status_code == 403

    first = client.post(
        "/api/v1/telephony/twilio/recording-status",
        data=params,
        headers=_sign(params),
    )
    assert first.status_code == 204, first.text
    repeat = client.post(
        "/api/v1/telephony/twilio/recording-status",
        data=params,
        headers=_sign(params),
    )
    assert repeat.status_code == 204

    recording = _latest_recording(engine, "call_rec_1")
    assert recording.provider_recording_sid == "RE_callback"
    assert recording.status == "processing"
    assert recording.duration_sec == 12
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        jobs = session.exec(
            select(RecordingJob).where(RecordingJob.recording_id == recording.id)
        ).all()
        events = session.exec(
            select(CarrierEvent).where(CarrierEvent.event_type == "recording")
        ).all()
    assert len(jobs) == 1  # duplicate callback does not enqueue a second job
    assert len(events) == 1  # duplicate delivery is deduped
    # The provider media URL is never persisted.
    assert all("should-not-be-persisted" not in json.dumps(event.normalized) for event in events)


def test_recording_callback_rejects_account_and_workspace_mismatch(
    client: TestClient, engine, monkeypatch
) -> None:
    _begin_capture(engine, monkeypatch)
    unknown = _callback_params(AccountSid=OTHER_ACCOUNT_SID)
    rejected = client.post(
        "/api/v1/telephony/twilio/recording-status",
        data=unknown,
        headers=_sign(unknown),
    )
    assert rejected.status_code == 403

    # A call whose stored account does not match the signed account is rejected.
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        call = session.get(Call, "call_rec_1")
        call.carrier_account_sid = OTHER_ACCOUNT_SID
        session.add(call)
        session.commit()
    mismatched = _callback_params()
    rejected = client.post(
        "/api/v1/telephony/twilio/recording-status",
        data=mismatched,
        headers=_sign(mismatched),
    )
    assert rejected.status_code == 403


def test_late_callback_does_not_recreate_deleted_recording(
    client: TestClient, engine, monkeypatch
) -> None:
    _begin_capture(engine, monkeypatch)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        session.add(
            CallRecording(
                id="rec_deleted",
                workspace_id=DEMO_WORKSPACE_ID,
                call_id="call_rec_1",
                policy_id=policy.id,
                account_sid=ACCOUNT_SID,
                provider_call_sid="CA_rec_1",
                provider_recording_sid="RE_deleted",
                status="deletion_pending",
            )
        )
        session.commit()

    params = _callback_params(RecordingSid="RE_deleted")
    response = client.post(
        "/api/v1/telephony/twilio/recording-status",
        data=params,
        headers=_sign(params),
    )
    assert response.status_code == 204
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        recording = session.get(CallRecording, "rec_deleted")
    assert recording.status == "deletion_pending"


def test_handle_recording_callback_ignores_unknown_call(engine) -> None:
    from app.call_control import ResolvedCarrierAccount

    account = ResolvedCarrierAccount(credentials=_credentials(), connection=None)
    result = handle_recording_callback(
        engine,
        account=account,
        params=_callback_params(CallSid="CA_unknown"),
    )
    assert result["status"] == "ignored"
    assert result["reason"] == "call_not_found"


# ---------------------------------------------------------------------------
# Durable retrieval and deletion jobs
# ---------------------------------------------------------------------------


def _seed_recording_job(engine, *, recording_id="rec_job", sid="RE_job", available=True):
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        recording = CallRecording(
            id=recording_id,
            workspace_id=DEMO_WORKSPACE_ID,
            call_id="call_rec_1",
            policy_id=policy.id,
            account_sid=ACCOUNT_SID,
            provider_call_sid="CA_rec_1",
            provider_recording_sid=sid,
            status="processing",
        )
        session.add(recording)
        session.commit()
        from app.recording_jobs import enqueue_job

        job = enqueue_job(
            session,
            recording,
            "retrieve",
            available_at=utcnow() - timedelta(minutes=1),
        )
        session.commit()
        return job.id


def test_retrieval_job_stores_media_atomically(engine, tmp_path, monkeypatch) -> None:
    _configure_base(monkeypatch)
    _seed_connection(engine)
    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode="disclosure")
    job_id = _seed_recording_job(engine)
    storage = FilesystemRecordingStorage(tmp_path / "recordings")

    result = process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        storage=storage,
        downloader=lambda *a, **k: b"audio-bytes",
    )
    assert result["status"] == "succeeded"
    recording = _latest_recording(engine, "call_rec_1")
    assert recording.status == "available"
    assert recording.size_bytes == len(b"audio-bytes")
    assert storage.exists(DEMO_WORKSPACE_ID, recording.storage_key)
    assert storage.read(DEMO_WORKSPACE_ID, recording.storage_key) == b"audio-bytes"


def test_partial_download_never_publishes_media(engine, tmp_path, monkeypatch) -> None:
    _configure_base(monkeypatch)
    _seed_connection(engine)
    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode="disclosure")
    job_id = _seed_recording_job(engine)
    storage = FilesystemRecordingStorage(tmp_path / "recordings")

    def failing_download(*args, **kwargs):
        raise CarrierRequestError("connection reset mid-download")

    result = process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        storage=storage,
        downloader=failing_download,
    )
    assert result["status"] == "retried"
    recording = _latest_recording(engine, "call_rec_1")
    assert recording.status == "processing"
    assert recording.storage_key == ""
    assert recording.failure_reason == "download_failed"
    assert not any(storage.root.rglob("*.mp3"))


def test_worker_crash_recovery_requeues_expired_lease(engine, monkeypatch) -> None:
    _configure_base(monkeypatch)
    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode="disclosure")
    job_id = _seed_recording_job(engine)

    # Simulate a worker that claimed the job and then crashed.
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        token = claim_job(
            session,
            job_id=job_id,
            workspace_id=DEMO_WORKSPACE_ID,
            worker_id="dead-worker",
            now=utcnow(),
        )
        assert token is not None
    published: list[tuple[str, str]] = []
    counts = recover_jobs(
        engine,
        now=utcnow() + timedelta(hours=1),
        publish=lambda job, ws: published.append((job, ws)) or True,
    )
    assert counts["abandoned"] == 1
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        job = session.get(RecordingJob, job_id)
    assert job.status == "queued"
    assert job.claim_token is None
    assert (job_id, DEMO_WORKSPACE_ID) in published


def test_delete_job_removes_local_and_provider_copies(engine, tmp_path, monkeypatch) -> None:
    _configure_base(monkeypatch)
    _seed_connection(engine)
    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode="disclosure")
    storage = FilesystemRecordingStorage(tmp_path / "recordings")
    _seed_recording_job(engine, recording_id="rec_del", sid="RE_del")

    # Publish media, then request deletion.
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        stored = storage.save(DEMO_WORKSPACE_ID, "rec_del", b"payload", suffix=".mp3")
        recording = session.get(CallRecording, "rec_del")
        recording.status = "available"
        recording.storage_key = stored.key
        recording.size_bytes = stored.size
        session.add(recording)
        session.commit()
        job = request_recording_deletion(
            session, recording, reason="workspace_delete", now=utcnow()
        )
        session.commit()
        assert job is not None
        delete_job_id = job.id

    provider_deletions: list[str] = []
    stopped: list[str] = []
    result = process_delete_job(
        delete_job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        storage=storage,
        stopper=lambda credentials, call_sid, sid: stopped.append(call_sid) or True,
        deleter=lambda credentials, sid: provider_deletions.append(sid) or True,
    )
    assert result["status"] == "succeeded"
    assert provider_deletions == ["RE_del"]
    assert not storage.exists(DEMO_WORKSPACE_ID, stored.key)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        recording = session.get(CallRecording, "rec_del")
    assert recording.status == "deleted"
    assert recording.storage_key == ""


def test_deletion_during_ingestion_discards_in_flight_media(
    engine, tmp_path, monkeypatch
) -> None:
    _configure_base(monkeypatch)
    _seed_connection(engine)
    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode="disclosure")
    job_id = _seed_recording_job(engine, recording_id="rec_race", sid="RE_race")
    storage = FilesystemRecordingStorage(tmp_path / "recordings")

    def delete_midflight(*args, **kwargs):
        # A concurrent withdrawal flips the policy while the download runs.
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
            policy = get_policy(session, "call_rec_1")
            recording = session.get(CallRecording, "rec_race")
            recording.status = "deletion_pending"
            session.add(recording)
            policy.status = "withdrawn"
            session.add(policy)
            session.commit()
        return b"late-bytes"

    result = process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        storage=storage,
        downloader=delete_midflight,
    )
    assert result["status"] == "succeeded"
    recording = _latest_recording(engine, "call_rec_1")
    assert recording.status == "deletion_pending"
    assert not any(storage.root.rglob("*.mp3"))


# ---------------------------------------------------------------------------
# Storage interface
# ---------------------------------------------------------------------------


def test_filesystem_storage_range_and_scoping(tmp_path) -> None:
    storage = FilesystemRecordingStorage(tmp_path / "recordings")
    stored = storage.save(DEMO_WORKSPACE_ID, "rec_x", b"0123456789", suffix=".mp3")
    assert key_belongs_to_workspace(stored.key, DEMO_WORKSPACE_ID)
    assert not key_belongs_to_workspace(stored.key, "ws_other")
    assert storage.read(DEMO_WORKSPACE_ID, stored.key) == b"0123456789"
    assert b"".join(storage.iter_range(DEMO_WORKSPACE_ID, stored.key, 2, 4)) == b"234"
    assert storage.size(DEMO_WORKSPACE_ID, stored.key) == 10
    # A key scoped to a different workspace is refused.
    try:
        storage.read("ws_other", stored.key)
        raise AssertionError("cross-workspace key should be rejected")
    except Exception as exc:  # noqa: BLE001
        assert "scoped" in str(exc)
    assert storage.delete(DEMO_WORKSPACE_ID, stored.key) is True
    assert storage.exists(DEMO_WORKSPACE_ID, stored.key) is False


# ---------------------------------------------------------------------------
# Retention
# ---------------------------------------------------------------------------


def test_retention_expires_media_and_purges_tombstones(engine, monkeypatch) -> None:
    _configure_base(monkeypatch)
    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode="disclosure")
    now = utcnow()
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        session.add(
            CallRecording(
                id="rec_expired",
                workspace_id=DEMO_WORKSPACE_ID,
                call_id="call_rec_1",
                policy_id=policy.id,
                account_sid=ACCOUNT_SID,
                provider_call_sid="CA_rec_1",
                provider_recording_sid="RE_expired",
                status="available",
                storage_key="workspaces/ws_demo/recordings/rec_expired.mp3",
                available_at=now - timedelta(days=400),
                expires_at=now - timedelta(days=1),
            )
        )
        session.add(
            CallRecording(
                id="rec_tombstone",
                workspace_id=DEMO_WORKSPACE_ID,
                call_id="call_rec_1",
                policy_id=policy.id,
                account_sid=ACCOUNT_SID,
                provider_call_sid="CA_rec_1",
                provider_recording_sid="RE_tomb",
                status="deleted",
                deleted_at=now - timedelta(days=400),
            )
        )
        session.commit()

    counts = expire_recordings(engine, now=now)
    assert counts["expired"] == 1
    assert counts["queued"] == 1
    assert counts["tombstones_purged"] == 1
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.get(CallRecording, "rec_tombstone") is None
        expired = session.get(CallRecording, "rec_expired")
    assert expired.status == "deletion_pending"


# ---------------------------------------------------------------------------
# API surface and authorization
# ---------------------------------------------------------------------------


def _available_recording(engine, tmp_path):
    storage = get_recording_storage()
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        call = session.get(Call, "call_rec_1")
        stored = storage.save(DEMO_WORKSPACE_ID, "rec_api", b"ABCDEFGHIJ", suffix=".mp3")
        recording = CallRecording(
            id="rec_api",
            workspace_id=DEMO_WORKSPACE_ID,
            call_id="call_rec_1",
            policy_id=policy.id,
            account_sid=ACCOUNT_SID,
            provider_call_sid=call.provider_call_id,
            provider_recording_sid="RE_api",
            status="available",
            storage_key=stored.key,
            size_bytes=stored.size,
            checksum_sha256=stored.sha256,
            storage_backend=stored.backend,
            available_at=utcnow(),
        )
        session.add(recording)
        session.commit()
    return stored.key


def test_recording_api_state_media_download_export_and_delete(
    client: TestClient, engine, tmp_path, monkeypatch
) -> None:
    _configure_base(monkeypatch)
    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode="disclosure")
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        record_disclosure_played(session, policy, method="twiml", event_key="d1")
        session.commit()
    clear_recording_storage_cache()
    key = _available_recording(engine, tmp_path)

    state = client.get("/api/v1/calls/call_rec_1/recording")
    assert state.status_code == 200, state.text
    body = state.json()
    assert body["policy"]["status"] == "ready"
    assert body["recording"]["status"] == "available"
    assert body["recording"]["can_play"] is True
    assert "storage_key" not in json.dumps(body)
    assert ACCOUNT_SID not in json.dumps(body)

    media = client.get("/api/v1/calls/call_rec_1/recording/media")
    assert media.status_code == 200
    assert media.content == b"ABCDEFGHIJ"
    assert media.headers["accept-ranges"] == "bytes"

    ranged = client.get(
        "/api/v1/calls/call_rec_1/recording/media", headers={"Range": "bytes=2-5"}
    )
    assert ranged.status_code == 206
    assert ranged.content == b"CDEF"
    assert ranged.headers["content-range"] == "bytes 2-5/10"

    download = client.get("/api/v1/calls/call_rec_1/recording/download")
    assert download.status_code == 200
    assert download.content == b"ABCDEFGHIJ"
    assert "attachment" in download.headers["content-disposition"]

    export = client.get("/api/v1/calls/call_rec_1/recording/export")
    assert export.status_code == 200
    assert export.headers["content-type"] == "application/zip"

    deleted = client.delete("/api/v1/calls/call_rec_1/recording")
    assert deleted.status_code == 202, deleted.text
    assert deleted.json()["status"] == "deletion_pending"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        recording = session.get(CallRecording, "rec_api")
    assert recording.status == "deletion_pending"
    assert key


def test_recording_api_consent_grant_and_withdraw(
    client: TestClient, engine, monkeypatch
) -> None:
    _configure_base(monkeypatch)
    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode="explicit")

    disclosure = client.post(
        "/api/v1/calls/call_rec_1/recording/consent",
        json={"action": "disclosure_played", "method": "workspace_api", "note": "played"},
    )
    assert disclosure.status_code == 200, disclosure.text
    assert disclosure.json()["policy"]["status"] == "awaiting_consent"

    grant = client.post(
        "/api/v1/calls/call_rec_1/recording/consent",
        json={"action": "grant", "method": "workspace_api", "idempotency_key": "k1"},
    )
    assert grant.status_code == 200, grant.text
    assert grant.json()["policy"]["status"] == "ready"
    assert grant.json()["policy"]["consent_granted_at"] is not None

    # Idempotent replay keeps a single grant event.
    replay = client.post(
        "/api/v1/calls/call_rec_1/recording/consent",
        json={"action": "grant", "method": "workspace_api", "idempotency_key": "k1"},
    )
    assert replay.status_code == 200
    events = replay.json()["consent_events"]
    assert len([event for event in events if event["event_type"] == "consent_granted"]) == 1

    withdraw = client.post(
        "/api/v1/calls/call_rec_1/recording/consent",
        json={"action": "withdraw", "method": "workspace_api", "idempotency_key": "k2"},
    )
    assert withdraw.status_code == 200
    assert withdraw.json()["policy"]["status"] == "withdrawn"


def test_recording_api_is_workspace_scoped(client: TestClient, engine) -> None:
    # A call in another workspace is invisible to this session.
    with TenantSession(engine, workspace_id="ws_acme") as session:
        session.add(
            Call(
                id="call_other_ws",
                phone_number_id="pn_01",
                agent_id=None,
                direction="inbound",
                from_number="+14155550100",
                to_number="+14155550138",
                status="in_progress",
                summary="",
                provider_call_id="CA_other_ws",
                started_at=utcnow(),
            )
        )
        session.commit()
    response = client.get("/api/v1/calls/call_other_ws/recording")
    assert response.status_code == 404


def test_recording_status_callback_route_requires_known_account(
    client: TestClient, engine, monkeypatch
) -> None:
    _configure_base(monkeypatch)
    params = _callback_params()
    response = client.post(
        "/api/v1/telephony/twilio/recording-status",
        data=params,
        headers=_sign(params),
    )
    assert response.status_code == 403


def test_retention_api_exposes_and_updates_recording_config(client: TestClient) -> None:
    current = client.get("/api/v1/data/retention")
    assert current.status_code == 200, current.text
    body = current.json()
    assert body["recording_enabled"] is True
    assert body["recording_consent_mode"] == "disclosure"
    assert body["recording_retention_days"] == 90

    updated = client.patch(
        "/api/v1/data/retention",
        json={
            "recording_enabled": False,
            "recording_consent_mode": "explicit",
            "recording_retention_days": 30,
            "recording_disclosure_text": "Recorded for quality.",
        },
    )
    assert updated.status_code == 200, updated.text
    updated_body = updated.json()
    assert updated_body["recording_enabled"] is False
    assert updated_body["recording_consent_mode"] == "explicit"
    assert updated_body["recording_retention_days"] == 30
    assert updated_body["recording_disclosure_text"] == "Recorded for quality."

    invalid_mode = client.patch(
        "/api/v1/data/retention", json={"recording_consent_mode": "bogus"}
    )
    assert invalid_mode.status_code == 422
    invalid_days = client.patch(
        "/api/v1/data/retention", json={"recording_retention_days": 0}
    )
    assert invalid_days.status_code == 422


# ---------------------------------------------------------------------------
# Durable capture start
# ---------------------------------------------------------------------------


def test_enqueue_and_process_start_job(engine, monkeypatch) -> None:
    _configure_base(monkeypatch)
    _seed_connection(engine)
    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode="disclosure")

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        record_disclosure_played(session, policy, method="twiml", event_key="d1")
        call = session.get(Call, "call_rec_1")
        job = enqueue_capture_start(session, policy, call)
        session.commit()
        assert job is not None
        job_id = job.id
    # A durable requested row exists before any carrier call.
    recording = _latest_recording(engine, "call_rec_1")
    assert recording.status == "requested"
    assert recording.provider_recording_sid is None
    assert recording.failure_reason == "start_pending"

    started: list[str] = []

    def starter(credentials, call_sid, *, status_callback_url):
        started.append(call_sid)
        return RecordingStartResult(
            recording_sid="RE_start",
            status="in-progress",
            channels="dual",
            source="StartCallRecordingAPI",
            track="both",
            duration_sec=0,
            account_sid=ACCOUNT_SID,
        )

    result = process_start_job(
        job_id, DEMO_WORKSPACE_ID, engine=engine, starter=starter
    )
    assert result["status"] == "started"
    assert started == ["CA_rec_1"]
    recording = _latest_recording(engine, "call_rec_1")
    assert recording.provider_recording_sid == "RE_start"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        jobs = session.exec(
            select(RecordingJob).where(RecordingJob.recording_id == recording.id)
        ).all()
    assert sorted(job.kind for job in jobs) == ["retrieve", "start"]


def test_process_start_job_ambiguous_keeps_requested(engine, monkeypatch) -> None:
    _configure_base(monkeypatch)
    _seed_connection(engine)
    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode="disclosure")
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        record_disclosure_played(session, policy, method="twiml", event_key="d1")
        job = enqueue_capture_start(session, policy, session.get(Call, "call_rec_1"))
        session.commit()
        job_id = job.id

    def starter(credentials, call_sid, *, status_callback_url):
        raise CarrierAmbiguousError("timeout")

    result = process_start_job(
        job_id, DEMO_WORKSPACE_ID, engine=engine, starter=starter
    )
    assert result["status"] == "ambiguous"
    recording = _latest_recording(engine, "call_rec_1")
    assert recording.status == "requested"
    assert recording.failure_reason == "start_ambiguous"


def test_process_start_job_does_not_replay_after_crash(engine, monkeypatch) -> None:
    _configure_base(monkeypatch)
    _seed_connection(engine)
    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode="disclosure")
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        record_disclosure_played(session, policy, method="twiml", event_key="d1")
        job = enqueue_capture_start(session, policy, session.get(Call, "call_rec_1"))
        # Simulate a crash after the carrier request but before the SID persisted.
        policy.capture_started_at = utcnow() - timedelta(minutes=1)
        policy.status = "started"
        session.add(policy)
        session.commit()
        job_id = job.id

    def forbidden(*args, **kwargs):
        raise AssertionError("a crashed start must never be replayed")

    result = process_start_job(
        job_id, DEMO_WORKSPACE_ID, engine=engine, starter=forbidden
    )
    assert result["status"] == "ambiguous"
    assert result["error"] == "start_replay_ambiguous"
    recording = _latest_recording(engine, "call_rec_1")
    assert recording.status == "requested"
    assert recording.failure_reason == "start_ambiguous"


def test_recording_job_dispatcher_routes_by_kind(engine, tmp_path, monkeypatch) -> None:
    from app.celery_app import celery_app
    from app.recording_jobs import process_recording_job

    _configure_base(monkeypatch)
    _seed_connection(engine)
    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode="disclosure")
    job_id = _seed_recording_job(engine)
    storage = FilesystemRecordingStorage(tmp_path / "recordings")
    result = process_recording_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        storage=storage,
        downloader=lambda *a, **k: b"dispatched-media",
    )
    assert result["status"] == "succeeded"
    recording = _latest_recording(engine, "call_rec_1")
    assert recording.status == "available"
    # The worker is routed to the dedicated recording queue.
    assert (
        celery_app.conf.task_routes["oneone.recordings.process_job"]["queue"]
        == "recordings"
    )


def test_inbound_enqueues_capture_without_carrier_network(engine, monkeypatch) -> None:
    _configure_base(monkeypatch)
    _seed_connection(engine)
    import app.recording_jobs as recording_jobs_module

    called: list[str] = []

    def forbidden_starter(*args, **kwargs):
        called.append("starter")
        raise AssertionError("inbound must not call the carrier recording API")

    monkeypatch.setattr(
        recording_jobs_module, "start_call_recording", forbidden_starter, raising=False
    )
    from app.call_control import VerifiedInboundNumber, create_inbound_call

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        connection = session.get(CarrierConnection, "cc_rec")
        registration = session.exec(
            select(CarrierNumber).where(CarrierNumber.phone_number_id == "pn_01")
        ).first()
        verified = VerifiedInboundNumber(
            connection=connection,
            registration=registration,
            workspace_id=DEMO_WORKSPACE_ID,
        )
        assert verified.connection is not None

    result = create_inbound_call(
        engine,
        account_sid=ACCOUNT_SID,
        credentials=_credentials(),
        registration=verified,
        params={
            "AccountSid": ACCOUNT_SID,
            "CallSid": "CA_inbound_rec",
            "CallStatus": "ringing",
            "From": "+14155550100",
            "To": "+1 (415) 555-0138",
            "Direction": "inbound",
        },
    )
    assert result.created is True
    assert called == []
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = session.exec(
            select(CallRecordingPolicy).where(
                CallRecordingPolicy.call_id == result.call.id
            )
        ).first()
        job = session.exec(
            select(RecordingJob).where(RecordingJob.kind == "start")
        ).first()
    assert policy is not None and policy.status in {"ready", "started"}
    assert job is not None
