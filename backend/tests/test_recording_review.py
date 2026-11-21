"""Recording privacy and worker-race regressions from PR #13 review."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlmodel import select

from app.core.db import TenantSession
from app.models import Call, CallRecording, RecordingJob, utcnow
from app.recording_carrier import RecordingStartResult
from app.recording_jobs import process_job, process_start_job, recover_jobs
from app.recording_storage import FilesystemRecordingStorage, RecordingStorageError
from app.recordings import (
    enqueue_capture_start,
    get_policy,
    handle_recording_callback,
    record_disclosure_played,
    request_recording_deletion,
    withdraw_consent,
)
from app.seed import DEMO_WORKSPACE_ID
from tests.test_recordings import (
    _callback_params,
    _configure_base,
    _create_policy,
    _credentials,
    _make_call,
    _seed_connection,
    _seed_recording_job,
)


@pytest.fixture(autouse=True)
def offline_queue(monkeypatch):
    monkeypatch.setattr("app.recording_queue.publish_job", lambda *_: True)


def _start_job(engine, monkeypatch):
    _configure_base(monkeypatch)
    _seed_connection(engine)
    _make_call(engine)
    _create_policy(engine, "call_rec_1")
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        record_disclosure_played(session, policy, method="twiml")
        job = enqueue_capture_start(session, policy, session.get(Call, "call_rec_1"))
        session.commit()
        return job.id


def _result():
    return RecordingStartResult(
        "RE_review",
        "in-progress",
        "dual",
        "StartCallRecordingAPI",
        "both",
        0,
        _credentials().account_sid,
    )


def test_start_response_cannot_reverse_withdrawal(engine, monkeypatch):
    job_id = _start_job(engine, monkeypatch)

    def starter(*args, **kwargs):
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
            withdraw_consent(session, get_policy(session, "call_rec_1"), method="workspace_api")
            session.commit()
        return _result()

    process_start_job(job_id, DEMO_WORKSPACE_ID, engine=engine, starter=starter)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert get_policy(session, "call_rec_1").status == "withdrawn"
        rec = session.exec(select(CallRecording)).one()
        assert rec.status == "deletion_pending"
        assert rec.provider_recording_sid == "RE_review"


def test_expired_retrieval_cannot_leave_untracked_media(engine, tmp_path, monkeypatch):
    _start_job(engine, monkeypatch)
    job_id = _seed_recording_job(engine)
    storage = FilesystemRecordingStorage(tmp_path / "media")

    def download(*args, **kwargs):
        recover_jobs(engine, now=utcnow() + timedelta(hours=1), publish=lambda *_: True)
        return b"stale-media"

    result = process_job(
        job_id, DEMO_WORKSPACE_ID, engine=engine, storage=storage, downloader=download
    )
    assert result["status"] == "stale"
    assert not list(storage.root.rglob("*.mp3"))


def test_cleanup_failure_keeps_deletion_intent_and_storage_key(engine, tmp_path, monkeypatch):
    _start_job(engine, monkeypatch)
    job_id = _seed_recording_job(engine)

    class FailedCleanup(FilesystemRecordingStorage):
        def delete(self, *args):
            raise RecordingStorageError("temporary outage")

    storage = FailedCleanup(tmp_path / "media")

    def download(*args, **kwargs):
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
            request_recording_deletion(
                session, session.get(CallRecording, "rec_job"), reason="withdrawal"
            )
            session.commit()
        return b"must-delete"

    process_job(job_id, DEMO_WORKSPACE_ID, engine=engine, storage=storage, downloader=download)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        rec = session.get(CallRecording, "rec_job")
        assert rec.status == "deletion_pending"
        assert not rec.storage_key
        assert not list(storage.root.rglob("*.mp3"))


def test_withdrawn_unknown_sid_callback_is_bound_for_cleanup(engine, monkeypatch):
    job_id = _start_job(engine, monkeypatch)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        pol = get_policy(session, "call_rec_1")
        pol.capture_started_at = utcnow()
        pol.status = "started"
        session.add(pol)
        withdraw_consent(session, pol, method="workspace_api")
        session.commit()
    handle_recording_callback(
        engine,
        account=SimpleNamespace(connection=None, credentials=_credentials()),
        params=_callback_params(RecordingSid="RE_review"),
        call_id_hint="call_rec_1",
    )
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        job = session.get(RecordingJob, job_id)
        rec = session.get(CallRecording, job.recording_id)
        assert rec.provider_recording_sid == "RE_review"
        assert rec.status == "deletion_pending"


def test_consent_keys_are_bounded_and_scoped_to_policy(engine):
    for call_id in ("call_one", "call_two"):
        _make_call(engine, call_id=call_id, provider_call_id="CA_" + call_id)
        _create_policy(engine, call_id)
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
            event = record_disclosure_played(
                session, get_policy(session, call_id), method="workspace_api", event_key="x" * 200
            )
            session.commit()
            assert len(event.event_key) == 64


@pytest.mark.parametrize("mode,digits", [("disclosure", None), ("explicit", "1"), ("explicit", "")])
def test_signed_disclosure_finishes_before_capture_admission(
    client, engine, monkeypatch, mode, digits
):
    from xml.etree import ElementTree as ET

    from app.carrier import twilio_signature
    from app.models import Conversation, RuntimeSession
    from tests.test_recordings import BASE_URL, TOKEN

    _configure_base(monkeypatch)
    _seed_connection(engine)
    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode=mode)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        conversation = Conversation(
            id="conv_gate", agent_id="hotel-reservation-agent", agent_name="Gate"
        )
        session.add(conversation)
        session.flush()
        session.add(
            RuntimeSession(
                id="rt_gate",
                agent_id="hotel-reservation-agent",
                conversation_id=conversation.id,
                release_id="rel_gate",
            )
        )
        call = session.get(Call, "call_rec_1")
        call.runtime_session_id = "rt_gate"
        session.add(call)
        session.commit()
    params = {"AccountSid": _credentials().account_sid, "CallSid": "CA_rec_1"}

    def post(path, extra=None):
        form = {**params, **(extra or {})}
        return client.post(
            path,
            data=form,
            headers={"X-Twilio-Signature": twilio_signature(TOKEN, BASE_URL + path, form)},
        )

    voice = "/api/v1/telephony/twilio/voice?call_id=call_rec_1"
    response = post(voice)
    assert response.status_code == 200
    initial = ET.fromstring(response.text)
    assert initial.find("Say") is not None
    assert initial.find("Connect") is None
    disclosure = initial.find("Redirect").text
    assert not disclosure.startswith('"')
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert get_policy(session, "call_rec_1").disclosure_played_at is None
        assert not session.exec(select(RecordingJob)).all()
    assert post(disclosure).status_code == 200
    response = post(voice)
    if mode == "explicit":
        gather = ET.fromstring(response.text).find("Gather")
        assert gather.attrib["actionOnEmptyResult"] == "true"
        assert "press 1" in gather.find("Say").text
        assert post(gather.attrib["action"], {"Digits": digits}).status_code == 200
        response = post(voice)
    assert "<Stream" in response.text
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        jobs = session.exec(select(RecordingJob).where(RecordingJob.kind == "start")).all()
        assert len(jobs) == (0 if mode == "explicit" and not digits else 1)


def test_full_range_playback_and_expired_access(client, engine, tmp_path):
    from tests.test_recordings import _available_recording

    _make_call(engine)
    _create_policy(engine, "call_rec_1")
    _available_recording(engine, tmp_path)
    prefix = "/api/v1/calls/call_rec_1/recording"
    response = client.get(prefix + "/media", headers={"Range": "bytes=0-"})
    assert response.status_code == 206
    assert response.headers["content-range"] == "bytes 0-9/10"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        rec = session.get(CallRecording, "rec_api")
        rec.expires_at = utcnow() - timedelta(seconds=1)
        session.add(rec)
        session.commit()
    for suffix in ("/media", "/download", "/export"):
        assert client.get(prefix + suffix).status_code == 410
    assert client.get(prefix).json()["recording"]["can_play"] is False


def test_stop_adapter_stops_capture_before_delete():
    import httpx

    from app.recording_carrier import stop_call_recording

    calls = []

    def transport(request):
        calls.append(request)
        return httpx.Response(200, json={"status": "stopped"})

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        assert stop_call_recording(_credentials(), "CA_review", "RE_review", client=client)
    assert calls[0].method == "POST"
    assert str(calls[0].url).endswith("/Calls/CA_review/Recordings/RE_review.json")
    assert calls[0].content == b"Status=stopped"


def test_s3_refuses_media_write_when_bucket_privacy_unverified():
    from app.recording_storage import S3RecordingStorage

    class PublicBucket:
        def head_bucket(self, **kwargs):
            return {}

        def get_public_access_block(self, **kwargs):
            return {"PublicAccessBlockConfiguration": {}}

        def put_object(self, **kwargs):
            pytest.fail("media must not reach a public bucket")

    storage = S3RecordingStorage("unsafe", client=PublicBucket())
    with pytest.raises(RecordingStorageError):
        storage.save(DEMO_WORKSPACE_ID, "rec_review", b"private")


def test_exhausted_abandoned_recording_claim_does_not_remain_queued(engine, monkeypatch):
    from app.recording_jobs import claim_job

    job_id = _start_job(engine, monkeypatch)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        job = session.get(RecordingJob, job_id)
        job.max_attempts = 1
        session.add(job)
        session.commit()
        assert claim_job(
            session, job_id=job_id, workspace_id=DEMO_WORKSPACE_ID, worker_id="dead", now=utcnow()
        )
    recover_jobs(engine, now=utcnow() + timedelta(hours=1), publish=lambda *_: True)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.get(RecordingJob, job_id).status == "failed"


def test_recording_backup_activity_and_restore_quarantine(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, inspect, text

    from app.backup import database
    from app.backup.database import activity_snapshot

    # The capture adapter targets PostgreSQL; exercise its aggregate query
    # against SQLite with dialect-specific catalog inspection replaced.
    monkeypatch.setattr(
        database, "_table_exists", lambda connection, table: inspect(connection).has_table(table)
    )
    monkeypatch.setattr(
        database,
        "_column_exists",
        lambda connection, table, column: (
            column in {c["name"] for c in inspect(connection).get_columns(table)}
        ),
    )
    from app.backup.quarantine import quarantine_restored_database

    url = "sqlite:///" + str(tmp_path / "recording-restore.db")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE recording_jobs (id TEXT PRIMARY KEY, kind TEXT, status TEXT, "
                "claim_token TEXT, claimed_by TEXT, lease_expires_at TIMESTAMP, "
                "available_at TIMESTAMP, updated_at TIMESTAMP, last_error TEXT)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO recording_jobs VALUES "
                "('start','start','running','old','dead',NULL,NULL,NULL,''), "
                "('delete','delete','running','old','dead',NULL,NULL,NULL,'')"
            )
        )
    assert activity_snapshot(url).active_recording_jobs == 2
    assert not activity_snapshot(url).idle
    result = quarantine_restored_database(url)
    assert result["recording_jobs"] == 2
    with engine.connect() as conn:
        states = {row.id: row for row in conn.execute(text("SELECT * FROM recording_jobs"))}
        assert states["start"].status == "failed"
        assert states["delete"].status == "queued"
        assert all(row.claim_token is None for row in states.values())
    engine.dispose()


def test_conversation_retention_keeps_durable_recording_deletion(engine, tmp_path):
    from app.models import Conversation
    from app.retention import purge_expired_conversations
    from tests.test_recordings import _available_recording

    _make_call(engine)
    _create_policy(engine, "call_rec_1")
    _available_recording(engine, tmp_path)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        conv = session.exec(select(Conversation)).first()
        conv.started_at = utcnow() - timedelta(days=400)
        call = session.get(Call, "call_rec_1")
        call.conversation_id = conv.id
        session.add(call)
        session.add(conv)
        session.commit()
        purge_expired_conversations(session, retention_days=365)
        assert session.get(CallRecording, "rec_api").status == "deletion_pending"
        assert get_policy(session, "call_rec_1").status == "withdrawn"


def test_legacy_state_does_not_create_capture_policy(client, engine):
    _make_call(engine)
    response = client.get("/api/v1/calls/call_rec_1/recording")
    assert response.status_code == 200
    assert response.json()["policy"]["blocked_reason"] == "legacy_no_policy"
    assert response.json()["recording"] is None
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert get_policy(session, "call_rec_1") is None
        assert not session.exec(select(RecordingJob)).all()


def test_unclassified_start_failure_is_never_replayed(engine, monkeypatch):
    job_id = _start_job(engine, monkeypatch)
    calls = []

    def response_failure(*args, **kwargs):
        calls.append("sent")
        raise RuntimeError("failure after a possible carrier response")

    result = process_start_job(job_id, DEMO_WORKSPACE_ID, engine=engine, starter=response_failure)
    assert result["status"] == "ambiguous"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert get_policy(session, "call_rec_1").status == "started"
    process_start_job(job_id, DEMO_WORKSPACE_ID, engine=engine, starter=response_failure)
    assert calls == ["sent"]


def test_replayed_grant_cannot_reverse_a_newer_denial(engine):
    from app.recordings import record_consent

    _make_call(engine)
    _create_policy(engine, "call_rec_1", mode="explicit")
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        policy = get_policy(session, "call_rec_1")
        record_disclosure_played(session, policy, method="workspace_api")
        session.commit()
        record_consent(session, policy, granted=True, method="workspace_api", event_key="grant-one")
        session.commit()
        record_consent(session, policy, granted=False, method="workspace_api", event_key="deny-one")
        session.commit()
        record_consent(session, policy, granted=True, method="workspace_api", event_key="grant-one")
        session.commit()
        assert policy.status == "blocked"
        record_consent(session, policy, granted=True, method="workspace_api", event_key="grant-two")
        session.commit()
        assert policy.status == "ready"


def test_stop_auth_failure_keeps_deletion_pending(engine, monkeypatch, tmp_path):
    from app.carrier import CarrierAuthenticationError
    from app.recording_jobs import process_delete_job

    _start_job(engine, monkeypatch)
    _seed_recording_job(engine)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        job = request_recording_deletion(
            session, session.get(CallRecording, "rec_job"), reason="review"
        )
        session.commit()
        job_id = job.id

    def rejected(*args):
        raise CarrierAuthenticationError("revoked")

    result = process_delete_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        storage=FilesystemRecordingStorage(tmp_path / "media"),
        stopper=rejected,
    )
    assert result["status"] == "retried"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.get(CallRecording, "rec_job").status == "deletion_pending"
        assert (
            session.get(RecordingJob, job_id).last_error
            == "recording_stop_failed: CarrierAuthenticationError"
        )


def test_delete_removes_partial_atomic_files_for_only_its_recording(tmp_path):
    storage = FilesystemRecordingStorage(tmp_path / "private")
    key = storage.key_for(DEMO_WORKSPACE_ID, "rec_partial")
    target = storage.root / key
    target.parent.mkdir(parents=True)
    partial = target.with_name("." + target.name + "." + "a" * 32 + ".tmp")
    other = target.with_name(".rec_other.mp3." + "b" * 32 + ".tmp")
    partial.write_bytes(b"private partial media")
    other.write_bytes(b"another recording")
    assert storage.delete(DEMO_WORKSPACE_ID, key)
    assert not partial.exists()
    assert other.exists()
