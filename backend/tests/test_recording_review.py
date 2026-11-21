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
