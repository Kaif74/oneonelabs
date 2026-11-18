"""Opt-in real Linux Celery/Redis/PostgreSQL campaign dispatch smoke test.

Start docker-compose.test.yml, migrate, provision oneone_app, and build
oneone-campaign-review:local first. Set ONEONE_DATABASE_URL to the test runtime
role and ONEONE_REDIS_URL to redis://127.0.0.1:56379/0.

The worker runs the real Celery task, shared outbound setup, runtime session,
voice reservation and database transitions. A mounted fixture replaces only the
carrier request, so no Twilio credentials or external calls are used.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

# Set before importing application settings.
os.environ.setdefault("ONEONE_LICENSE_DEV_MODE", "true")
os.environ.setdefault("ONEONE_ALLOW_UNPUBLISHED_AGENTS", "true")
os.environ.setdefault("ONEONE_EMBEDDING_BASE_URL", "")
os.environ.setdefault("ONEONE_EMBEDDING_MODEL", "")
os.environ.setdefault(
    "ONEONE_SECRET_KEY", "disposable-campaign-smoke-encryption-key"
)

from sqlalchemy import delete, text
from sqlmodel import Session, SQLModel, select

from app.campaign_dispatch import (
    claim_job,
    enqueue_run,
    reconcile_attempt,
)
from app.campaign_queue import publish_job
from app.compliance import normalize_phone
from app.core.config import get_settings
from app.core.db import TenantSession, get_engine
from app.models import (
    Agent,
    Call,
    CampaignAttempt,
    CampaignContact,
    CampaignDispatchJob,
    CarrierConnection,
    CarrierNumber,
    OutboundCampaign,
    PhoneNumber,
    RuntimeSession,
    Workspace,
    utcnow,
)
from app.security import encrypt_secret
from app.voice_registry import redis_client, reserve_voice_capacity

IMAGE = "oneone-campaign-review:local"
NETWORK = "oneone-verification_default"
ACCOUNT_SID = "AC" + "9" * 32
# The scripted scenario intentionally keeps up to seven carrier calls open at
# once, so the harness grants more capacity than production defaults. The
# workspace/installation ceilings themselves are covered deterministically by
# backend/tests/test_carrier_media.py. Host-side and container-side reservations
# must agree, or the host reservation is rejected before the container dials.
HARNESS_WORKSPACE_LIMIT = 10
HARNESS_INSTALLATION_LIMIT = 10
FIXTURE = Path(__file__).resolve().parents[1] / "backend/tests/campaign_worker_fixture.py"


def docker(*args: str, timeout: int = 90) -> str:
    result = subprocess.run(
        ["docker", *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    return (result.stdout + (result.stderr if args[0] == "logs" else "")).strip()


def wait_for(predicate, *, timeout: float, message: str):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.25)
    raise AssertionError(message)


def main() -> None:
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.redis_url == "redis://127.0.0.1:56379/0", (
        "Use disposable test Redis"
    )
    engine = get_engine()
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT current_database()")) == "oneone_test"
        assert connection.scalar(text("SELECT current_user")) == "oneone_app"
    docker("image", "inspect", IMAGE)

    # A failed or aborted earlier run can leave voice reservations that outlive
    # this harness for the full lease (up to five minutes). The Redis instance
    # asserted above is the disposable verification broker, so remove only the
    # voice-registry keys before starting; Celery broker state is left alone.
    voice_redis = redis_client(settings.redis_url)
    for key in voice_redis.scan_iter("oneone:voice:*"):
        voice_redis.delete(key)

    suffix = uuid4().hex[:10]
    workspace_id = f"ws_campaign_smoke_{suffix}"
    agent_id = f"agent_campaign_smoke_{suffix}"
    number_id = f"pn_campaign_smoke_{suffix}"
    campaign_id = f"camp_campaign_smoke_{suffix}"
    worker = f"oneone-campaign-worker-{suffix}"
    recovery = f"oneone-campaign-recovery-{suffix}"
    now = utcnow()
    phones = [f"4155559{index:03d}" for index in range(1, 7)]
    environment = {
        "ONEONE_DATABASE_URL": (
            "postgresql+psycopg://oneone_app:local-app-verification-only"
            "@db:5432/oneone_test"
        ),
        "ONEONE_REDIS_URL": "redis://redis:6379/0",
        "ONEONE_SECRET_KEY": "disposable-campaign-smoke-encryption-key",
        "ONEONE_LICENSE_DEV_MODE": "true",
        "ONEONE_ALLOW_UNPUBLISHED_AGENTS": "true",
        "ONEONE_TWILIO_ACCOUNT_SID": ACCOUNT_SID,
        "ONEONE_TWILIO_AUTH_TOKEN": "disposable-campaign-smoke-token",
        "ONEONE_VOICE_WORKSPACE_MAX_SESSIONS": str(HARNESS_WORKSPACE_LIMIT),
        "ONEONE_VOICE_INSTALLATION_MAX_SESSIONS": str(HARNESS_INSTALLATION_LIMIT),
        "ONEONE_CAMPAIGN_JOB_LEASE_SECONDS": "30",
        "ONEONE_CAMPAIGN_RECOVERY_INTERVAL_SECONDS": "5",
    }

    def run_container(name: str, command: list[str], *, mounts: list[str] | None = None):
        args = [
            "run",
            "-d",
            "--pull=never",
            "--name",
            name,
            "--network",
            NETWORK,
            "--no-healthcheck",
        ]
        for mount in mounts or []:
            args += ["-v", mount]
        for key, value in environment.items():
            args += ["-e", f"{key}={value}"]
        args += ["--entrypoint", command[0], IMAGE, *command[1:]]
        docker(*args)

    def campaign_calls() -> list[Call]:
        with Session(engine) as session:
            return session.exec(
                select(Call)
                .where(Call.campaign_id == campaign_id)
                .order_by(Call.created_at, Call.id)
            ).all()

    def job_status(job_id: str) -> str:
        with Session(engine) as session:
            job = session.get(CampaignDispatchJob, job_id)
            assert job is not None
            return job.status

    def job_detail(job_id: str) -> str:
        with Session(engine) as session:
            job = session.get(CampaignDispatchJob, job_id)
            if job is None:
                return "missing"
            return (
                f"status={job.status!r} pause_reason={job.pause_reason!r} "
                f"error={job.last_error!r} attempt_id={job.attempt_id!r}"
            )

    def wait_status(job_id: str, status: str, timeout: float = 180) -> None:
        wait_for(
            lambda: job_status(job_id) == status,
            timeout=timeout,
            message=f"Job {job_id} did not reach {status}: {job_detail(job_id)}",
        )

    heartbeat_dir = tempfile.mkdtemp(prefix="oneone-campaign-smoke-")
    heartbeat = Path(heartbeat_dir) / "heartbeat"
    report: dict[str, object] = {}
    try:
        with Session(engine) as session:
            session.add(
                Workspace(id=workspace_id, name="Campaign smoke", slug=workspace_id)
            )
            # SQLModel has no relationship metadata here, so the unit of work
            # cannot infer that the workspace must be inserted first.
            session.flush()
            session.add(
                Agent(
                    id=agent_id,
                    workspace_id=workspace_id,
                    name="Campaign smoke",
                    status="active",
                    first_message="Hello from the campaign smoke fixture.",
                )
            )
            session.add(
                PhoneNumber(
                    id=number_id,
                    workspace_id=workspace_id,
                    number="+1 (415) 555-0199",
                    label="Campaign smoke",
                    provider="Twilio",
                    status="active",
                    agent_id=agent_id,
                    carrier_config={"account_sid": ACCOUNT_SID},
                )
            )
            # The worker resolves outbound credentials from a verified
            # workspace registration, not from editable number metadata. Seed
            # the synthetic registration so the deterministic carrier adapter
            # is reached without a real Twilio account.
            session.flush()
            connection_id = f"cc_campaign_smoke_{suffix}"
            session.add(
                CarrierConnection(
                    id=connection_id,
                    workspace_id=workspace_id,
                    provider="Twilio",
                    name="Campaign smoke",
                    account_ref=ACCOUNT_SID,
                    credentials_encrypted=encrypt_secret(
                        "disposable-campaign-smoke-token"
                    ),
                    status="connected",
                    verified_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.flush()
            session.add(
                CarrierNumber(
                    id=f"cn_campaign_smoke_{suffix}",
                    workspace_id=workspace_id,
                    carrier_connection_id=connection_id,
                    phone_number_id=number_id,
                    provider="Twilio",
                    account_sid=ACCOUNT_SID,
                    number_sid="PN" + "8" * 32,
                    normalized_number=normalize_phone("+14155550199"),
                    status="verified",
                    capabilities={"voice": True},
                    verified_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                OutboundCampaign(
                    id=campaign_id,
                    workspace_id=workspace_id,
                    name="Campaign smoke",
                    agent_id=agent_id,
                    status="running",
                    contacts=len(phones),
                    calling_window_start=0,
                    calling_window_end=23,
                    max_attempts=3,
                    retry_delays_minutes=[0],
                    consent_confirmed=True,
                    consent_source="Smoke fixture",
                    consent_confirmed_at=now,
                    consent_confirmed_by="usr_smoke",
                    start_date=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            # Contacts reference the campaign, but there is no ORM relationship
            # to order the inserts automatically.
            session.flush()
            for index, phone in enumerate(phones):
                session.add(
                    CampaignContact(
                        workspace_id=workspace_id,
                        campaign_id=campaign_id,
                        phone=phone,
                        name=f"Smoke {index}",
                        status="pending",
                        created_at=now + timedelta(seconds=index),
                        updated_at=now + timedelta(seconds=index),
                    )
                )
            session.commit()

        with TenantSession(engine, workspace_id=workspace_id) as session:
            campaign = session.get(OutboundCampaign, campaign_id)
            assert campaign is not None
            first_run = enqueue_run(
                session, campaign, limit=4, now=utcnow(), publish=publish_job
            )
        assert first_run.enqueued == 4, first_run.skip_reasons
        first_jobs = list(first_run.job_ids)

        run_container(
            worker,
            ["python", "/app/campaign_worker_fixture.py"],
            mounts=[f"{FIXTURE}:/app/campaign_worker_fixture.py:ro"],
        )
        run_container(
            recovery,
            [
                "python",
                "-m",
                "app.campaign_recovery",
                "--loop",
                "--interval",
                "2",
                "--heartbeat-file",
                "/app/heartbeat/heartbeat",
            ],
            mounts=[f"{heartbeat_dir}:/app/heartbeat"],
        )

        for job_id in first_jobs:
            wait_status(job_id, "accepted")
        wait_for(
            lambda: len(campaign_calls()) == 4,
            timeout=60,
            message="Expected four campaign calls",
        )
        calls = campaign_calls()
        assert len({call.provider_call_id for call in calls}) == 4
        assert all(call.provider_call_id.startswith("CA_smoke_") for call in calls)
        with TenantSession(engine, workspace_id=workspace_id) as session:
            for job_id in first_jobs:
                job = session.get(CampaignDispatchJob, job_id)
                assert job is not None and job.status == "accepted"
                attempt = session.get(CampaignAttempt, job.attempt_id)
                assert attempt is not None and attempt.status == "accepted"
                call = session.get(Call, attempt.call_id)
                assert call is not None and call.runtime_session_id
                runtime = session.get(RuntimeSession, call.runtime_session_id)
                assert runtime is not None and runtime.status == "active"
                assert call.conversation_id == runtime.conversation_id
                assert call.voice_reservation_id == runtime.id
                contact = session.get(CampaignContact, job.contact_id)
                assert contact is not None and contact.attempts == 1
        report["four_accepted_jobs"] = True

        # Repeated broker delivery is a no-op after acceptance.
        before = len(campaign_calls())
        assert publish_job(first_jobs[0], workspace_id)
        assert publish_job(first_jobs[0], workspace_id)
        time.sleep(2)
        assert len(campaign_calls()) == before
        with Session(engine) as session:
            assert (
                len(
                    session.exec(
                        select(CampaignAttempt).where(
                            CampaignAttempt.campaign_id == campaign_id
                        )
                    ).all()
                )
                == 4
            )
        report["duplicate_delivery"] = True

        # A worker that dies after claiming but before the dialing boundary is
        # safely requeued by the recovery process.
        with TenantSession(engine, workspace_id=workspace_id) as session:
            campaign = session.get(OutboundCampaign, campaign_id)
            assert campaign is not None
            second_run = enqueue_run(
                session,
                campaign,
                limit=1,
                now=utcnow(),
                publish=lambda *_: False,
            )
        assert second_run.enqueued == 1
        before_dial_job = second_run.job_ids[0]
        with Session(engine) as session:
            token = claim_job(
                session,
                job_id=before_dial_job,
                workspace_id=workspace_id,
                worker_id="smoke-dead-before-dial",
                now=utcnow(),
            )
            assert token is not None
            job = session.get(CampaignDispatchJob, before_dial_job)
            assert job is not None
            job.lease_expires_at = utcnow() - timedelta(seconds=1)
            session.add(job)
            session.commit()
        wait_status(before_dial_job, "accepted")
        wait_for(
            lambda: len(campaign_calls()) == 5,
            timeout=60,
            message="Recovery did not requeue the pre-dial claim",
        )
        wait_for(
            lambda: heartbeat.exists() and time.time() - heartbeat.stat().st_mtime < 15,
            timeout=30,
            message="Recovery heartbeat was not written",
        )
        docker("stop", "-t", "15", recovery)
        assert docker("inspect", "--format", "{{.State.ExitCode}}", recovery) == "0"
        report["recovery_before_carrier_request"] = True
        report["recovery_heartbeat_and_graceful_shutdown"] = True

        # A worker that dies after committing the call row is never retried
        # automatically. Recovery marks it ambiguous and keeps the reservation.
        with TenantSession(engine, workspace_id=workspace_id) as session:
            campaign = session.get(OutboundCampaign, campaign_id)
            assert campaign is not None
            third_run = enqueue_run(
                session,
                campaign,
                limit=1,
                now=utcnow(),
                publish=lambda *_: False,
            )
        assert third_run.enqueued == 1
        ambiguous_job = third_run.job_ids[0]
        with TenantSession(engine, workspace_id=workspace_id) as session:
            job = session.get(CampaignDispatchJob, ambiguous_job)
            contact = (
                session.get(CampaignContact, job.contact_id)
                if job is not None and job.contact_id is not None
                else None
            )
            assert job is not None and contact is not None
            token = claim_job(
                session,
                job_id=job.id,
                workspace_id=workspace_id,
                worker_id="smoke-dead-during-dial",
                now=utcnow(),
            )
            assert token is not None
            attempt = CampaignAttempt(
                workspace_id=workspace_id,
                campaign_id=campaign_id,
                contact_id=contact.id,
                job_id=job.id,
                attempt_number=1,
                status="dialing",
                outcome="Dialing",
                dialed_at=utcnow(),
                created_at=utcnow(),
                updated_at=utcnow(),
            )
            session.add(attempt)
            session.flush()
            job.status = "dialing"
            job.attempt_id = attempt.id
            job.lease_expires_at = utcnow() - timedelta(seconds=1)
            contact.status = "dialing"
            contact.attempts = 1
            session.add(job)
            session.add(contact)
            reservation_id = f"rt_smoke_ambiguous_{suffix}"
            reserve_voice_capacity(
                reservation_id,
                workspace_id,
                workspace_limit=HARNESS_WORKSPACE_LIMIT,
                installation_limit=HARNESS_INSTALLATION_LIMIT,
                lease_seconds=300,
            )
            session.add(
                Call(
                    id=f"call_smoke_ambiguous_{suffix}",
                    workspace_id=workspace_id,
                    phone_number_id=number_id,
                    agent_id=agent_id,
                    direction="outbound",
                    from_number="+1 (415) 555-0199",
                    to_number=contact.phone,
                    status="in_progress",
                    outcome="Dialing",
                    campaign_id=campaign_id,
                    campaign_attempt_id=attempt.id,
                    voice_reservation_id=reservation_id,
                    carrier_request_state="pending",
                    started_at=utcnow(),
                    created_at=utcnow(),
                )
            )
            session.commit()
        docker("start", recovery)
        wait_status(ambiguous_job, "ambiguous")
        assert len(campaign_calls()) == 6
        with TenantSession(engine, workspace_id=workspace_id) as session:
            ambiguous = session.get(CampaignDispatchJob, ambiguous_job)
            assert ambiguous is not None and ambiguous.contact_id is not None
            contact = session.get(CampaignContact, ambiguous.contact_id)
            assert contact is not None and contact.status == "ambiguous"
        # Operator reconciliation with carrier evidence that no call exists is
        # the only path that permits another dial.
        with TenantSession(engine, workspace_id=workspace_id) as session:
            job = session.get(CampaignDispatchJob, ambiguous_job)
            assert job is not None and job.attempt_id is not None
            attempt = session.get(CampaignAttempt, job.attempt_id)
            assert attempt is not None
            reconciled = reconcile_attempt(
                session,
                attempt,
                resolution="no_call",
                note="Smoke: Twilio call list has no matching call",
                actor="usr_smoke",
                now=utcnow(),
            )
        assert reconciled["next_job_id"]
        wait_status(reconciled["next_job_id"], "accepted")
        wait_for(
            lambda: len(campaign_calls()) == 7,
            timeout=60,
            message="Reconciled retry did not dial",
        )
        report["ambiguous_hold_and_operator_reconciliation"] = True

        # Graceful shutdown of both processes. The recovery loop exits on
        # SIGTERM; Celery drains its single prefork child and exits cleanly.
        docker("stop", "-t", "15", recovery)
        assert docker("inspect", "--format", "{{.State.ExitCode}}", recovery) == "0"
        docker("stop", "-t", "30", worker)
        assert docker("inspect", "--format", "{{.State.ExitCode}}", worker) == "0"
        report["graceful_shutdown"] = True
        print(json.dumps(report, indent=2))
    except Exception:
        for name in (worker, recovery):
            try:
                print(docker("logs", "--tail", "50", name), file=sys.stderr)
            except subprocess.SubprocessError:
                pass
        with Session(engine) as session:
            jobs = session.exec(
                select(CampaignDispatchJob).where(
                    CampaignDispatchJob.campaign_id == campaign_id
                )
            ).all()
            print(
                "JOB STATES: "
                + json.dumps(
                    [
                        {
                            "id": job.id,
                            "status": job.status,
                            "pause_reason": job.pause_reason,
                            "last_error": job.last_error,
                            "attempt_id": job.attempt_id,
                        }
                        for job in jobs
                    ],
                    indent=2,
                ),
                file=sys.stderr,
            )
        raise
    finally:
        for name in (worker, recovery):
            subprocess.run(
                ["docker", "rm", "-f", name],
                check=False,
                capture_output=True,
                timeout=30,
            )
        with engine.begin() as connection:
            for table in reversed(SQLModel.metadata.sorted_tables):
                if "workspace_id" in table.c:
                    connection.execute(
                        delete(table).where(table.c.workspace_id == workspace_id)
                    )
            connection.execute(delete(Workspace).where(Workspace.id == workspace_id))
        # Drop this run's workspace voice keys so capacity is not held until the
        # reservation lease expires. Installation-wide keys are swept at the
        # start of the next run.
        for key in voice_redis.scan_iter(f"oneone:voice:workspace:{workspace_id}:*"):
            voice_redis.delete(key)
        shutil.rmtree(heartbeat_dir, ignore_errors=True)
        engine.dispose()


if __name__ == "__main__":
    main()
