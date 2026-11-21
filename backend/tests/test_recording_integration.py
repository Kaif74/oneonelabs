"""Opt-in recordings acceptance using the runtime PostgreSQL role and Redis.

The worker is a real Celery subprocess. Only carrier requests are replaced by
local adapters; no provider, cloud or carrier account is contacted.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest
from celery import Celery
from sqlalchemy import delete
from sqlmodel import Session, select

from app.core.config import get_settings
from app.core.db import TenantSession
from app.models import (
    Call,
    CallRecording,
    CallRecordingPolicy,
    CarrierConnection,
    PhoneNumber,
    RecordingConsentEvent,
    RecordingJob,
    Workspace,
)
from app.recordings import (
    create_policy,
    enqueue_capture_start,
    record_disclosure_played,
    request_recording_deletion,
    withdraw_consent,
)
from app.security import encrypt_secret
from tests.test_postgres_isolation import pg_engine as pg_engine


@pytest.fixture
def recording_installation(pg_engine, monkeypatch, tmp_path):
    redis_url = os.getenv("ONEONE_TEST_REDIS_URL", "")
    if not redis_url:
        pytest.skip("Requires disposable PostgreSQL and Redis")
    suffix = uuid4().hex
    workspace_id, other_id = "ws_rec_" + suffix, "ws_other_" + suffix
    account_sid, connection_id = "AC" + suffix, "cc_rec_" + suffix
    number_id, call_id = "pn_rec_" + suffix, "call_rec_" + suffix
    for key, value in {
        "ONEONE_DATABASE_URL": os.environ["ONEONE_TEST_DATABASE_URL"],
        "ONEONE_REDIS_URL": redis_url,
        "ONEONE_TELEPHONY_PUBLIC_BASE_URL": "https://recordings.example.com",
        "ONEONE_AUTO_CREATE_TABLES": "false",
        "ONEONE_EMBEDDING_WARMUP": "false",
        "ONEONE_RECORDING_STORAGE_DIR": str(tmp_path / "media"),
        "ONEONE_RECORDING_JOB_RETRY_BACKOFF_SECONDS": "5",
        "ONEONE_RECORDING_RECOVERY_INTERVAL_SECONDS": "5",
        "ONEONE_TEST_RECORDING_AUDIT_FILE": str(tmp_path / "audit.txt"),
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    with Session(pg_engine) as session:
        session.add_all(
            [
                Workspace(
                    id=workspace_id,
                    slug=workspace_id,
                    name="Recordings",
                    recording_consent_mode="none",
                ),
                Workspace(id=other_id, slug=other_id, name="Other"),
            ]
        )
        session.commit()
        session.add(
            PhoneNumber(
                id=number_id,
                workspace_id=workspace_id,
                label="Recordings",
                number="+14155550199",
                provider="Twilio",
                status="active",
            )
        )
        session.add(
            CarrierConnection(
                id=connection_id,
                workspace_id=workspace_id,
                provider="Twilio",
                name="Synthetic",
                account_ref=account_sid,
                status="connected",
                credentials_encrypted=encrypt_secret("synthetic-recording-token"),
            )
        )
        session.commit()
        session.add(
            Call(
                id=call_id,
                workspace_id=workspace_id,
                phone_number_id=number_id,
                direction="inbound",
                from_number="+14155550100",
                to_number="+14155550199",
                status="in_progress",
                outcome="Ringing",
                provider_call_id="CA" + suffix,
                carrier_account_sid=account_sid,
            )
        )
        session.commit()
    try:
        with TenantSession(pg_engine, workspace_id=workspace_id) as session:
            policy = create_policy(
                session, session.get(Call, call_id), session.get(PhoneNumber, number_id)
            )
            session.commit()
            policy_id = policy.id
        yield {
            "workspace": workspace_id,
            "other": other_id,
            "call": call_id,
            "policy": policy_id,
            "redis": redis_url,
            "root": tmp_path,
        }
    finally:
        with Session(pg_engine) as session:
            for model in (
                RecordingJob,
                RecordingConsentEvent,
                CallRecording,
                CallRecordingPolicy,
                Call,
                CarrierConnection,
                PhoneNumber,
            ):
                session.execute(delete(model).where(model.workspace_id == workspace_id))
            session.execute(delete(Workspace).where(Workspace.id.in_([workspace_id, other_id])))
            session.commit()
        get_settings.cache_clear()


def test_postgres_recording_consent_and_tenant_boundaries(pg_engine, recording_installation):
    info = recording_installation
    with TenantSession(pg_engine, workspace_id=info["workspace"]) as session:
        policy = session.get(CallRecordingPolicy, info["policy"])
        event = record_disclosure_played(
            session, policy, method="workspace_api", event_key="x" * 300
        )
        job = enqueue_capture_start(session, policy, session.get(Call, info["call"]))
        session.commit()
        assert len(event.event_key) == 64
        assert job is not None
    with TenantSession(pg_engine, workspace_id=info["other"]) as session:
        for model in (CallRecordingPolicy, RecordingConsentEvent, CallRecording, RecordingJob):
            assert session.exec(select(model)).all() == []
        assert session.get(CallRecordingPolicy, info["policy"]) is None


def _wait_for(predicate, worker, log_path, timeout=75, details=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        assert worker.poll() is None, log_path.read_text(errors="replace")[-4000:]
        time.sleep(0.2)
    pytest.fail(
        "Recording worker did not finish: "
        + log_path.read_text(errors="replace")[-4000:]
        + (str(details()) if details else "")
    )


@pytest.mark.parametrize("withdraw_during_start", [False, True])
def test_recording_celery_lifecycle(
    pg_engine, recording_installation, monkeypatch, withdraw_during_start
):
    info = recording_installation
    root = info["root"]
    gate = root / "start-ready"
    if withdraw_during_start:
        monkeypatch.setenv("ONEONE_TEST_RECORDING_START_GATE_FILE", str(gate))
    audit = root / "audit.txt"
    log_path = root / "worker.log"
    producer = Celery("recording-review", broker=info["redis"])
    with TenantSession(pg_engine, workspace_id=info["workspace"]) as session:
        policy = session.get(CallRecordingPolicy, info["policy"])
        job = enqueue_capture_start(session, policy, session.get(Call, info["call"]))
        session.commit()
        job_id = job.id
    with log_path.open("wb") as log:
        worker = subprocess.Popen(
            [sys.executable, "-m", "tests.recording_worker_fixture"],
            cwd=Path(__file__).parents[1],
            stdout=log,
            stderr=subprocess.STDOUT,
            env=os.environ.copy(),
            start_new_session=os.name != "nt",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        processes = [worker]
        try:
            processes.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "app.recording_recovery",
                        "--loop",
                        "--interval",
                        "1",
                        "--heartbeat-file",
                        str(root / "recovery-heartbeat"),
                    ],
                    cwd=Path(__file__).parents[1],
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    env=os.environ.copy(),
                    start_new_session=os.name != "nt",
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
            )

            def details():
                with TenantSession(pg_engine, workspace_id=info["workspace"]) as session:
                    return [
                        (job.kind, job.status, job.attempts, job.last_error)
                        for job in session.exec(select(RecordingJob)).all()
                    ]

            # Duplicate broker deliveries must cause exactly one carrier start.
            for _ in range(2):
                producer.send_task(
                    "oneone.recordings.process_job",
                    args=[job_id, info["workspace"]],
                    queue="recordings",
                )

            def rec_status():
                with TenantSession(pg_engine, workspace_id=info["workspace"]) as session:
                    rec = session.exec(select(CallRecording)).one()
                    return rec.status

            if withdraw_during_start:
                _wait_for(lambda: audit.exists() and "start" in audit.read_text(), worker, log_path)
                with TenantSession(pg_engine, workspace_id=info["workspace"]) as session:
                    _, jobs = withdraw_consent(
                        session,
                        session.get(CallRecordingPolicy, info["policy"]),
                        method="workspace_api",
                    )
                    session.commit()
                    delete_id = jobs[0].id
                gate.write_text("continue")
            else:
                _wait_for(lambda: rec_status() == "available", worker, log_path, details=details)
                assert list((root / "media").rglob("*.mp3"))
                with TenantSession(pg_engine, workspace_id=info["workspace"]) as session:
                    rec = session.exec(select(CallRecording)).one()
                    job = request_recording_deletion(session, rec, reason="review")
                    session.commit()
                    delete_id = job.id
            producer.send_task(
                "oneone.recordings.process_job",
                args=[delete_id, info["workspace"]],
                queue="recordings",
            )
            _wait_for(lambda: rec_status() == "deleted", worker, log_path, details=details)
            assert not list((root / "media").rglob("*.mp3"))
            events = audit.read_text().splitlines()
            assert events.count("start") == 1
            assert events.count("stop") == 1
            assert events.count("delete") == 1
            with TenantSession(pg_engine, workspace_id=info["workspace"]) as session:
                assert session.get(CallRecordingPolicy, info["policy"]).status == "withdrawn"
        finally:
            for process in reversed(processes):
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    if os.name == "nt":
                        process.kill()
                    else:
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=10)
            producer.close()
