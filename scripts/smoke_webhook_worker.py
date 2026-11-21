"""Opt-in real Linux Celery/Redis/PostgreSQL webhook delivery smoke test.

Start docker-compose.test.yml, migrate, provision oneone_app, and build
oneone-webhook-review:local first. Set ONEONE_DATABASE_URL to the test runtime
role and ONEONE_REDIS_URL to redis://127.0.0.1:56379/0.

The worker runs the real Celery task and the real signed HTTP sender against a
loopback receiver mounted in the container. Only the receiver itself is local
and deterministic; there are no external calls. The recovery container runs the
real recovery loop.
"""

from __future__ import annotations

import hashlib
import hmac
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

os.environ.setdefault("ONEONE_LICENSE_DEV_MODE", "true")
os.environ.setdefault("ONEONE_SECRET_KEY", "disposable-webhook-smoke-encryption-key")

from sqlalchemy import delete, text
from sqlmodel import Session, SQLModel

from app.core.config import get_settings
from app.core.db import TenantSession, get_engine
from app.models import WebhookDeliveryJob, WebhookEndpoint, Workspace, utcnow
from app.webhook_delivery import claim_job, enqueue_event
from app.webhook_queue import publish_job

IMAGE = "oneone-webhook-review:local"
NETWORK = "oneone-verification_default"
FIXTURE = Path(__file__).resolve().parents[1] / "backend/tests/webhook_worker_fixture.py"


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


def _read_audit(path: Path) -> list[dict]:
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            records.append(json.loads(line))
    return records


def main() -> None:
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.redis_url == "redis://127.0.0.1:56379/0", "Use disposable test Redis"
    engine = get_engine()
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT current_database()")) == "oneone_test"
        assert connection.scalar(text("SELECT current_user")) == "oneone_app"
    docker("image", "inspect", IMAGE)

    suffix = uuid4().hex[:10]
    workspace_id = f"ws_webhook_smoke_{suffix}"
    endpoint_id = f"wh_webhook_smoke_{suffix}"
    worker = f"oneone-webhook-worker-{suffix}"
    recovery = f"oneone-webhook-recovery-{suffix}"
    secret = f"whsec_smoke_{suffix}"
    receiver_port = 9099
    now = utcnow()

    audit_dir = Path(tempfile.mkdtemp(prefix="oneone-webhook-smoke-"))
    audit_file = audit_dir / "received.jsonl"
    gate_dir = Path(tempfile.mkdtemp(prefix="oneone-webhook-gate-"))
    gate_file = gate_dir / "gate"
    heartbeat_dir = Path(tempfile.mkdtemp(prefix="oneone-webhook-heartbeat-"))
    heartbeat = heartbeat_dir / "heartbeat"

    environment = {
        "ONEONE_DATABASE_URL": (
            "postgresql+psycopg://oneone_app:local-app-verification-only"
            "@db:5432/oneone_test"
        ),
        "ONEONE_REDIS_URL": "redis://redis:6379/0",
        "ONEONE_SECRET_KEY": "disposable-webhook-smoke-encryption-key",
        "ONEONE_LICENSE_DEV_MODE": "true",
        "ONEONE_ALLOW_PRIVATE_WEBHOOKS": "true",
        "ONEONE_WEBHOOK_DELIVERY_LEASE_SECONDS": "30",
        "ONEONE_WEBHOOK_DELIVERY_RETRY_BACKOFF_SECONDS": "5",
        "ONEONE_WEBHOOK_DELIVERY_RECOVERY_INTERVAL_SECONDS": "2",
        "ONEONE_WEBHOOK_DELIVERY_GRACE_SECONDS": "3",
        "ONEONE_TEST_WEBHOOK_AUDIT_FILE": "/app/audit/received.jsonl",
        "ONEONE_TEST_WEBHOOK_GATE_FILE": "/app/gate/gate",
        "ONEONE_TEST_WEBHOOK_RECEIVER_PORT": str(receiver_port),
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

    def delivered(event_id: str, status: int = 200) -> list[dict]:
        return [
            record
            for record in _read_audit(audit_file)
            if record.get("event_id") == event_id and record.get("status") == status
        ]

    report: dict[str, object] = {}
    try:
        with Session(engine) as session:
            session.add(Workspace(id=workspace_id, name="Webhook smoke", slug=workspace_id))
            session.flush()
            session.add(
                WebhookEndpoint(
                    id=endpoint_id,
                    workspace_id=workspace_id,
                    url=f"http://127.0.0.1:{receiver_port}/hook",
                    description="Webhook smoke",
                    events=["*"],
                    status="active",
                    secret=secret,
                    max_retries=3,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.commit()

        run_container(
            worker,
            ["python", "/app/webhook_worker_fixture.py"],
            mounts=[
                f"{FIXTURE}:/app/webhook_worker_fixture.py:ro",
                f"{audit_dir}:/app/audit",
                f"{gate_dir}:/app/gate",
            ],
        )
        run_container(
            recovery,
            [
                "python",
                "-m",
                "app.webhook_recovery",
                "--loop",
                "--interval",
                "2",
                "--heartbeat-file",
                "/app/heartbeat/heartbeat",
            ],
            mounts=[f"{heartbeat_dir}:/app/heartbeat"],
        )

        def enqueue(event_id: str, *, publish: bool = True) -> str:
            with TenantSession(engine, workspace_id=workspace_id) as session:
                result = enqueue_event(
                    session,
                    event_id=event_id,
                    event="conversation.ended",
                    data={"conversation_id": f"conv_{event_id}", "smoke": True},
                    now=utcnow(),
                )
                session.commit()
            job_id = result.job_ids[0]
            if publish:
                assert publish_job(job_id, workspace_id)
            return job_id

        # Basic delivery, stable signed headers, and duplicate broker delivery.
        basic_job = enqueue("evt_smoke_basic")
        assert publish_job(basic_job, workspace_id)
        wait_for(
            lambda: delivered("evt_smoke_basic"),
            timeout=60,
            message="Basic webhook delivery did not arrive",
        )
        time.sleep(2)
        assert len(delivered("evt_smoke_basic")) == 1, "duplicate broker message delivered twice"
        record = delivered("evt_smoke_basic")[0]
        assert record["delivery"] == basic_job
        assert record["event"] == "conversation.ended"
        timestamp, digest = record["signature"].split(",")
        expected = hmac.new(
            secret.encode(),
            f"{timestamp.split('=')[1]}.{record['body']}".encode(),
            hashlib.sha256,
        ).hexdigest()
        assert digest == f"v1={expected}", "signature did not verify"
        report["signed_delivery_and_duplicate_broker_message"] = True

        # A retry reuses the same stable delivery id and the original body.
        gate_file.write_text("block", encoding="utf-8")
        retry_job = enqueue("evt_smoke_retry")
        wait_for(
            lambda: delivered("evt_smoke_retry", 503),
            timeout=60,
            message="Retryable failure was not recorded",
        )
        gate_file.unlink()
        wait_for(
            lambda: delivered("evt_smoke_retry", 200),
            timeout=90,
            message="Retry did not succeed",
        )
        first = delivered("evt_smoke_retry", 503)[0]
        second = delivered("evt_smoke_retry", 200)[0]
        assert first["delivery"] == second["delivery"] == retry_job
        assert first["body"] == second["body"]
        report["retry_reuses_delivery_id_and_body"] = True

        # A committed row whose wake-up was lost is found by recovery.
        enqueue("evt_smoke_recovery", publish=False)
        wait_for(
            lambda: delivered("evt_smoke_recovery"),
            timeout=90,
            message="Recovery did not republish the lost wake-up",
        )
        report["recovery_republishes_lost_wakeup"] = True

        # A worker that claims and dies is requeued after its lease expires.
        lease_job = enqueue("evt_smoke_lease", publish=False)
        with TenantSession(engine, workspace_id=workspace_id) as session:
            token = claim_job(
                session,
                job_id=lease_job,
                workspace_id=workspace_id,
                worker_id="smoke-dead-worker",
                now=utcnow(),
            )
            assert token is not None
            job = session.get(WebhookDeliveryJob, lease_job)
            assert job is not None
            job.lease_expires_at = utcnow() - timedelta(seconds=1)
            session.add(job)
            session.commit()
        wait_for(
            lambda: delivered("evt_smoke_lease"),
            timeout=90,
            message="Lease recovery did not redeliver",
        )
        report["lease_recovery"] = True

        wait_for(
            lambda: heartbeat.exists() and time.time() - heartbeat.stat().st_mtime < 15,
            timeout=30,
            message="Recovery heartbeat was not written",
        )
        docker("stop", "-t", "15", recovery)
        assert docker("inspect", "--format", "{{.State.ExitCode}}", recovery) == "0"
        docker("stop", "-t", "30", worker)
        assert docker("inspect", "--format", "{{.State.ExitCode}}", worker) == "0"
        report["graceful_shutdown"] = True
        print(json.dumps(report, indent=2))
    except Exception:
        for name in (worker, recovery):
            try:
                print(docker("logs", "--tail", "80", name), file=sys.stderr)
            except subprocess.SubprocessError:
                pass
        print("AUDIT:", json.dumps(_read_audit(audit_file), indent=2), file=sys.stderr)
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
        shutil.rmtree(audit_dir, ignore_errors=True)
        shutil.rmtree(gate_dir, ignore_errors=True)
        shutil.rmtree(heartbeat_dir, ignore_errors=True)
        engine.dispose()


if __name__ == "__main__":
    main()
