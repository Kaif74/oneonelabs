"""Deterministic coverage for the durable webhook delivery queue.

These tests use the shared SQLite engine fixture and inject a deterministic
delivery adapter, so no broker, network or external receiver is required. A
local HTTP receiver is used only to prove the signed headers map to the stable
delivery id and that the original body is preserved.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy import create_engine
from sqlmodel import Session, SQLModel, select

from app.backup.quarantine import quarantine_restored_database
from app.core.config import Settings, get_settings
from app.core.db import TenantSession
from app.models import (
    WebhookDeliveryAttempt,
    WebhookDeliveryJob,
    WebhookEndpoint,
    Workspace,
)
from app.webhook_delivery import (
    ATTEMPT_ABANDONED,
    CATEGORY_CLIENT,
    CATEGORY_ENDPOINT_MISSING,
    CATEGORY_ENDPOINT_PAUSED,
    CATEGORY_MAX_ATTEMPTS,
    CATEGORY_SERVER,
    JOB_BLOCKED,
    JOB_FAILED,
    JOB_QUEUED,
    JOB_RUNNING,
    JOB_SUCCEEDED,
    DeliveryOutcome,
    DeliveryRequest,
    WebhookDeliveryError,
    _finalize,
    claim_job,
    deliver_http,
    enqueue_event,
    enqueue_lifecycle,
    process_delivery_job,
    publish_enqueued,
    recover_deliveries,
    render_body,
)
from tests.conftest import ACME_WORKSPACE_ID, DEMO_WORKSPACE_ID

FIXED_NOW = datetime(2026, 11, 22, 12, tzinfo=UTC)
SECRET = "whsec_test_durable_delivery"


def _add_endpoint(
    engine,
    *,
    endpoint_id: str = "wh_durable",
    workspace_id: str = ACME_WORKSPACE_ID,
    events: list[str] | None = None,
    status: str = "active",
    max_retries: int = 2,
    url: str = "https://example.com/hooks/durable",
) -> None:
    with TenantSession(engine, workspace_id=workspace_id) as session:
        session.add(
            WebhookEndpoint(
                id=endpoint_id,
                workspace_id=workspace_id,
                url=url,
                description="durable test",
                events=events or ["conversation.ended"],
                status=status,
                secret=SECRET,
                max_retries=max_retries,
            )
        )
        session.commit()


def _enqueue(engine, **kwargs):
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        result = enqueue_event(session, now=FIXED_NOW, **kwargs)
        session.commit()
    return result


def _job(engine, job_id: str) -> WebhookDeliveryJob:
    with Session(engine) as session:
        job = session.get(WebhookDeliveryJob, job_id)
        assert job is not None
        return job


def _outcome(success: bool, retryable: bool, category: str) -> DeliveryOutcome:
    return DeliveryOutcome(success, 200 if success else 503, category, retryable, 3.5)


def test_lifecycle_wakeup_waits_for_outer_commit_and_discards_rollback(
    engine, monkeypatch
) -> None:
    _add_endpoint(engine)
    published: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "app.webhook_delivery._default_publish",
        lambda job, workspace: not published.append((job, workspace)),
    )
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        enqueue_lifecycle(session, "conversation.ended", "outer", {"conversation_id": "outer"})
        with session.begin_nested():
            enqueue_lifecycle(
                session, "conversation.ended", "nested", {"conversation_id": "nested"}
            )
        rolled_back = session.begin_nested()
        enqueue_lifecycle(session, "conversation.ended", "discard", {"conversation_id": "discard"})
        rolled_back.rollback()
        assert not published
        session.commit()
        assert len(published) == 2
        jobs = session.exec(select(WebhookDeliveryJob)).all()
        assert {job.payload["conversation_id"] for job in jobs} == {"outer", "nested"}
        assert {job.id for job in jobs} == {job_id for job_id, _ in published}
        enqueue_lifecycle(session, "conversation.ended", "abort", {"conversation_id": "abort"})
        session.rollback()
        session.commit()
        assert len(published) == 2


def test_rollback_creates_no_delivery(engine) -> None:
    _add_endpoint(engine)
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        enqueue_event(
            session,
            event_id="evt_rollback",
            event="conversation.ended",
            data={"conversation_id": "conv_rollback"},
            now=FIXED_NOW,
        )
        session.rollback()
    with Session(engine) as session:
        assert session.exec(select(WebhookDeliveryJob)).all() == []


def test_enqueue_commits_one_delivery_per_workspace_event_endpoint(engine) -> None:
    _add_endpoint(engine, endpoint_id="wh_a", events=["conversation.ended"])
    _add_endpoint(engine, endpoint_id="wh_b", events=["*"])
    _add_endpoint(engine, endpoint_id="wh_c", events=["tool.failed"])
    _add_endpoint(engine, endpoint_id="wh_paused", status="paused")

    result = _enqueue(
        engine,
        event_id="evt_committed",
        event="conversation.ended",
        data={"conversation_id": "conv_1"},
    )
    assert result.created == 2
    assert sorted(ref.endpoint_id for ref in result.deliveries) == ["wh_a", "wh_b"]

    published: list[tuple[str, str]] = []
    assert (
        publish_enqueued(
            result, publish=lambda job_id, workspace_id: published.append((job_id, workspace_id))
            or True
        )
        == 2
    )
    assert {job_id for job_id, _ in published} == set(result.job_ids)
    assert all(workspace_id == ACME_WORKSPACE_ID for _, workspace_id in published)

    # A duplicate enqueue for the same workspace, event and endpoint is a no-op.
    duplicate = _enqueue(
        engine,
        event_id="evt_committed",
        event="conversation.ended",
        data={"conversation_id": "conv_1"},
    )
    assert duplicate.created == 0
    assert duplicate.existing == 2
    with Session(engine) as session:
        assert len(session.exec(select(WebhookDeliveryJob)).all()) == 2


def test_payload_bound_is_enforced(engine) -> None:
    _add_endpoint(engine)
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        with pytest.raises(WebhookDeliveryError) as excinfo:
            enqueue_event(
                session,
                event_id="evt_large",
                event="conversation.ended",
                data={"blob": "x" * 70_000},
                now=FIXED_NOW,
            )
        assert excinfo.value.code == "payload_too_large"
        session.rollback()


def test_duplicate_broker_delivery_processes_once(engine) -> None:
    _add_endpoint(engine)
    result = _enqueue(
        engine,
        event_id="evt_dup",
        event="conversation.ended",
        data={"conversation_id": "conv_dup"},
    )
    job_id = result.job_ids[0]
    calls: list[DeliveryRequest] = []

    def adapter(request: DeliveryRequest) -> DeliveryOutcome:
        calls.append(request)
        return _outcome(True, False, "delivered")

    first = process_delivery_job(
        job_id, ACME_WORKSPACE_ID, engine=engine, adapter=adapter, now=FIXED_NOW
    )
    second = process_delivery_job(
        job_id, ACME_WORKSPACE_ID, engine=engine, adapter=adapter, now=FIXED_NOW
    )
    assert first["status"] == JOB_SUCCEEDED
    assert second["status"] == "busy_or_rejected"
    assert len(calls) == 1


def test_retry_preserves_delivery_id_and_body(engine) -> None:
    _add_endpoint(engine, max_retries=2)
    result = _enqueue(
        engine,
        event_id="evt_retry",
        event="conversation.ended",
        data={"conversation_id": "conv_retry", "outcome": "completed"},
    )
    job_id = result.job_ids[0]
    requests: list[DeliveryRequest] = []

    def adapter(request: DeliveryRequest) -> DeliveryOutcome:
        requests.append(request)
        if len(requests) == 1:
            return _outcome(False, True, CATEGORY_SERVER)
        return _outcome(True, False, "delivered")

    first = process_delivery_job(
        job_id, ACME_WORKSPACE_ID, engine=engine, adapter=adapter, now=FIXED_NOW
    )
    assert first["status"] == JOB_QUEUED
    # The retry is scheduled in the future; pull it forward deterministically.
    with Session(engine) as session:
        job = session.get(WebhookDeliveryJob, job_id)
        assert job is not None
        job.available_at = FIXED_NOW
        session.add(job)
        session.commit()
    second = process_delivery_job(
        job_id, ACME_WORKSPACE_ID, engine=engine, adapter=adapter, now=FIXED_NOW
    )
    assert second["status"] == JOB_SUCCEEDED
    assert len(requests) == 2
    assert requests[0].delivery_id == requests[1].delivery_id == job_id
    assert requests[0].event_id == requests[1].event_id == "evt_retry"
    assert requests[0].body == requests[1].body
    with Session(engine) as session:
        history = session.exec(
            select(WebhookDeliveryAttempt)
            .where(WebhookDeliveryAttempt.job_id == job_id)
            .order_by(WebhookDeliveryAttempt.attempt_number)
        ).all()
    assert [row.status for row in history] == ["retried", "succeeded"]
    assert history[0].retryable is True


def test_terminal_client_error_fails_without_retry(engine) -> None:
    _add_endpoint(engine, max_retries=3)
    result = _enqueue(
        engine, event_id="evt_client", event="conversation.ended", data={"x": 1}
    )
    job_id = result.job_ids[0]
    calls = {"count": 0}

    def adapter(request: DeliveryRequest) -> DeliveryOutcome:
        calls["count"] += 1
        return _outcome(False, False, CATEGORY_CLIENT)

    outcome = process_delivery_job(
        job_id, ACME_WORKSPACE_ID, engine=engine, adapter=adapter, now=FIXED_NOW
    )
    assert outcome["status"] == JOB_FAILED
    assert outcome["error"] == CATEGORY_CLIENT
    assert calls["count"] == 1


def test_max_attempts_exhaustion_is_terminal(engine) -> None:
    _add_endpoint(engine, max_retries=0)
    result = _enqueue(
        engine, event_id="evt_max", event="conversation.ended", data={"x": 1}
    )
    job_id = result.job_ids[0]

    def adapter(request: DeliveryRequest) -> DeliveryOutcome:
        return _outcome(False, True, CATEGORY_SERVER)

    outcome = process_delivery_job(
        job_id, ACME_WORKSPACE_ID, engine=engine, adapter=adapter, now=FIXED_NOW
    )
    assert outcome["status"] == JOB_FAILED
    assert outcome["error"] == CATEGORY_MAX_ATTEMPTS


def test_worker_loss_and_lease_recovery(engine) -> None:
    _add_endpoint(engine)
    result = _enqueue(
        engine, event_id="evt_lease", event="conversation.ended", data={"x": 1}
    )
    job_id = result.job_ids[0]
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        token = claim_job(
            session,
            job_id=job_id,
            workspace_id=ACME_WORKSPACE_ID,
            worker_id="dead-worker",
            now=FIXED_NOW,
        )
        assert token is not None
        job = session.get(WebhookDeliveryJob, job_id)
        assert job is not None
        job.lease_expires_at = FIXED_NOW - timedelta(seconds=1)
        session.add(job)
        session.commit()

    published: list[str] = []
    later = FIXED_NOW + timedelta(seconds=5)
    counts = recover_deliveries(
        engine, now=later, publish=lambda job_id, _ws: published.append(job_id) or True
    )
    assert counts["requeued"] == 1
    assert published == [job_id]
    with Session(engine) as session:
        attempt = session.exec(
            select(WebhookDeliveryAttempt).where(
                WebhookDeliveryAttempt.job_id == job_id
            )
        ).one()
        assert attempt.status == ATTEMPT_ABANDONED

    def adapter(request: DeliveryRequest) -> DeliveryOutcome:
        return _outcome(True, False, "delivered")

    final = process_delivery_job(
        job_id, ACME_WORKSPACE_ID, engine=engine, adapter=adapter, now=later
    )
    assert final["status"] == JOB_SUCCEEDED


def test_recovery_never_republishes_blocked(engine) -> None:
    _add_endpoint(engine)
    result = _enqueue(
        engine, event_id="evt_blocked", event="conversation.ended", data={"x": 1}
    )
    job_id = result.job_ids[0]
    with Session(engine) as session:
        job = session.get(WebhookDeliveryJob, job_id)
        assert job is not None
        job.status = JOB_BLOCKED
        job.pause_reason = "restore_review"
        session.add(job)
        session.commit()
    published: list[str] = []
    counts = recover_deliveries(
        engine,
        now=FIXED_NOW + timedelta(minutes=10),
        publish=lambda job_id, _ws: published.append(job_id) or True,
    )
    assert published == []
    assert counts["published"] == 0


def test_stale_finalization_is_discarded(engine) -> None:
    _add_endpoint(engine)
    result = _enqueue(
        engine, event_id="evt_stale", event="conversation.ended", data={"x": 1}
    )
    job_id = result.job_ids[0]
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        token_a = claim_job(
            session,
            job_id=job_id,
            workspace_id=ACME_WORKSPACE_ID,
            worker_id="worker-a",
            now=FIXED_NOW,
        )
        assert token_a is not None
        job = session.get(WebhookDeliveryJob, job_id)
        assert job is not None
        job.lease_expires_at = FIXED_NOW - timedelta(seconds=1)
        session.add(job)
        session.commit()
    later = FIXED_NOW + timedelta(seconds=5)
    recover_deliveries(engine, now=later, publish=lambda *_: True)
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        token_b = claim_job(
            session,
            job_id=job_id,
            workspace_id=ACME_WORKSPACE_ID,
            worker_id="worker-b",
            now=later,
        )
        assert token_b is not None and token_b != token_a
        job = session.get(WebhookDeliveryJob, job_id)
        assert job is not None and job.status == JOB_RUNNING

    # The original worker's late finalize must not overwrite the new owner.
    stale = _finalize(
        engine,
        job_id=job_id,
        workspace_id=ACME_WORKSPACE_ID,
        token=token_a,
        now=later,
        outcome=_outcome(True, False, "delivered"),
        category="delivered",
        retryable=False,
        success=True,
    )
    assert stale["status"] == "stale"
    with Session(engine) as session:
        job = session.get(WebhookDeliveryJob, job_id)
        assert job is not None and job.status == JOB_RUNNING and job.claim_token == token_b


def test_paused_endpoint_terminates_without_sending(engine) -> None:
    _add_endpoint(engine)
    result = _enqueue(
        engine, event_id="evt_paused", event="conversation.ended", data={"x": 1}
    )
    job_id = result.job_ids[0]
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        endpoint = session.get(WebhookEndpoint, "wh_durable")
        assert endpoint is not None
        endpoint.status = "paused"
        session.add(endpoint)
        session.commit()
    calls = {"count": 0}

    def adapter(request: DeliveryRequest) -> DeliveryOutcome:
        calls["count"] += 1
        return _outcome(True, False, "delivered")

    outcome = process_delivery_job(
        job_id, ACME_WORKSPACE_ID, engine=engine, adapter=adapter, now=FIXED_NOW
    )
    assert outcome["status"] == JOB_FAILED
    assert outcome["error"] == CATEGORY_ENDPOINT_PAUSED
    assert calls["count"] == 0


def test_deleted_endpoint_terminates_without_sending(engine) -> None:
    _add_endpoint(engine)
    result = _enqueue(
        engine, event_id="evt_deleted", event="conversation.ended", data={"x": 1}
    )
    job_id = result.job_ids[0]
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        endpoint = session.get(WebhookEndpoint, "wh_durable")
        assert endpoint is not None
        session.delete(endpoint)
        session.commit()
    outcome = process_delivery_job(
        job_id, ACME_WORKSPACE_ID, engine=engine, adapter=lambda _r: _outcome(
            True, False, "delivered"
        ), now=FIXED_NOW
    )
    assert outcome["status"] == JOB_FAILED
    assert outcome["error"] == CATEGORY_ENDPOINT_MISSING


def test_cross_workspace_rejection(engine) -> None:
    _add_endpoint(engine, events=["*"])  # primary (Acme) workspace
    result = _enqueue(
        engine, event_id="evt_cross", event="conversation.ended", data={"x": 1}
    )
    job_id = result.job_ids[0]
    calls = {"count": 0}

    def adapter(request: DeliveryRequest) -> DeliveryOutcome:
        calls["count"] += 1
        return _outcome(True, False, "delivered")

    # A worker carrying the wrong workspace id must not touch the job.
    outcome = process_delivery_job(
        job_id, DEMO_WORKSPACE_ID, engine=engine, adapter=adapter, now=FIXED_NOW
    )
    assert outcome["status"] in {"busy_or_rejected", "rejected"}
    assert calls["count"] == 0
    assert _job(engine, job_id).status == JOB_QUEUED

    # Enqueueing for another workspace does not see the Acme subscriptions. The
    # synthetic event is not subscribed by any seeded workspace endpoint.
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        other = enqueue_event(
            session,
            event_id="evt_cross",
            event="campaign.completed",
            data={"x": 1},
            now=FIXED_NOW,
        )
        session.commit()
    assert other.created == 0


def test_secret_is_not_persisted_in_the_job(engine) -> None:
    _add_endpoint(engine)
    result = _enqueue(
        engine,
        event_id="evt_secret",
        event="conversation.ended",
        data={"conversation_id": "conv_secret"},
    )
    job = _job(engine, result.job_ids[0])
    serialized = json.dumps(
        {
            "payload": job.payload,
            "last_error": job.last_error,
            "event_id": job.event_id,
        }
    )
    assert SECRET not in serialized
    assert job.payload == {"conversation_id": "conv_secret"}
    # The body is deterministic and stable across re-renders.
    assert render_body(job) == render_body(job)
    envelope = json.loads(render_body(job))
    assert envelope["id"] == "evt_secret"
    assert envelope["type"] == "conversation.ended"
    assert envelope["data"] == {"conversation_id": "conv_secret"}


def test_restore_quarantine_parks_deliveries_for_review(tmp_path) -> None:
    url = f"sqlite:///{(tmp_path / 'webhooks-restore.db').as_posix()}"
    restore_engine = create_engine(url)
    SQLModel.metadata.create_all(restore_engine)
    now = FIXED_NOW
    with Session(restore_engine) as session:
        session.add(Workspace(id="ws_restore", name="Restore", slug="restore"))
        session.add(
            WebhookEndpoint(
                id="wh_restore",
                workspace_id="ws_restore",
                url="https://example.com/hooks/restore",
                events=["*"],
                status="active",
                secret=SECRET,
            )
        )
        session.commit()
        session.add(
            WebhookDeliveryJob(
                id="whd_restore",
                workspace_id="ws_restore",
                endpoint_id="wh_restore",
                event_id="evt_restore",
                event="conversation.ended",
                status=JOB_RUNNING,
                attempts=1,
                max_attempts=3,
                available_at=now,
                claim_token="claim_restore",
                claimed_by="worker-x",
                lease_expires_at=now + timedelta(seconds=30),
                payload={},
                body_created_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()

    counts = quarantine_restored_database(url, now=now)
    assert counts["webhook_delivery_jobs"] == 1
    with Session(restore_engine) as session:
        job = session.get(WebhookDeliveryJob, "whd_restore")
        assert job is not None
        assert job.status == JOB_BLOCKED
        assert job.pause_reason == "restore_review"
        assert job.claim_token is None
        assert job.lease_expires_at is None

    published: list[str] = []
    recover_deliveries(
        restore_engine,
        now=now + timedelta(minutes=30),
        publish=lambda job_id, _ws: published.append(job_id) or True,
    )
    assert published == []
    restore_engine.dispose()


def test_backup_preflight_counts_webhook_work(tmp_path, monkeypatch) -> None:
    from sqlalchemy import inspect, text

    from app.backup import database
    from app.backup.database import activity_snapshot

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
    url = f"sqlite:///{(tmp_path / 'webhook-preflight.db').as_posix()}"
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE webhook_delivery_jobs "
                "(id TEXT PRIMARY KEY, status TEXT)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO webhook_delivery_jobs VALUES "
                "('q','queued'), ('r','running'), ('done','succeeded')"
            )
        )
    snapshot = activity_snapshot(url)
    assert snapshot.active_webhook_deliveries == 2
    assert snapshot.idle is False
    assert snapshot.dispatch_risk is True
    assert snapshot.as_dict()["active_webhook_deliveries"] == 2
    engine.dispose()


class _Receiver(BaseHTTPRequestHandler):
    captured: list[dict[str, str]] = []

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        type(self).captured.append(
            {
                "body": body.decode("utf-8"),
                "delivery": self.headers.get("X-OneOne-Delivery", ""),
                "event": self.headers.get("X-OneOne-Event", ""),
                "event_id": self.headers.get("X-OneOne-Event-Id", ""),
                "signature": self.headers.get("X-OneOne-Signature", ""),
            }
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"received":true}')

    def log_message(self, *args: object) -> None:  # noqa: A002
        return


def test_signed_headers_map_to_stable_ids_and_verify(engine, monkeypatch) -> None:
    monkeypatch.setattr(
        "app.webhooks.get_settings", lambda: Settings(allow_private_webhooks=True)
    )
    receiver = type("R", (_Receiver,), {"captured": []})
    server = ThreadingHTTPServer(("127.0.0.1", 0), receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        _add_endpoint(
            engine,
            endpoint_id="wh_local",
            events=["conversation.ended"],
            url=f"http://127.0.0.1:{port}/receiver",
        )
        result = _enqueue(
            engine,
            event_id="evt_signed",
            event="conversation.ended",
            data={"conversation_id": "conv_signed"},
        )
        job_id = result.job_ids[0]
        outcome = process_delivery_job(
            job_id, ACME_WORKSPACE_ID, engine=engine, adapter=deliver_http, now=FIXED_NOW
        )
        assert outcome["status"] == JOB_SUCCEEDED
        captured = receiver.captured
        assert len(captured) == 1
        received = captured[0]
        assert received["delivery"] == job_id
        assert received["event"] == "conversation.ended"
        assert received["event_id"] == "evt_signed"
        timestamp, digest = received["signature"].split(",")
        expected = hmac.new(
            SECRET.encode(),
            f"{timestamp.split('=')[1]}.{received['body']}".encode(),
            hashlib.sha256,
        ).hexdigest()
        assert digest == f"v1={expected}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_empty_redis_publish_is_best_effort(engine, monkeypatch) -> None:
    monkeypatch.setenv("ONEONE_REDIS_URL", "")
    get_settings.cache_clear()
    _add_endpoint(engine)
    result = _enqueue(
        engine, event_id="evt_noredis", event="conversation.ended", data={"x": 1}
    )
    from app.webhook_queue import publish_job

    assert publish_job(result.job_ids[0], ACME_WORKSPACE_ID) is False


def test_celery_task_is_registered_and_routed() -> None:
    import app.webhook_tasks  # noqa: F401 - registers the task on import
    from app.celery_app import celery_app

    assert "oneone.webhook.process_delivery" in celery_app.tasks
    assert celery_app.conf.task_routes["oneone.webhook.process_delivery"] == {
        "queue": "webhooks"
    }


def test_publish_job_carries_only_ids(monkeypatch) -> None:
    monkeypatch.setenv("ONEONE_REDIS_URL", "redis://broker.invalid:6379/0")
    get_settings.cache_clear()
    captured: dict[str, object] = {}

    def fake_send_task(name, args=None, queue=None):
        captured.update(name=name, args=args, queue=queue)

    monkeypatch.setattr("app.celery_app.celery_app.send_task", fake_send_task)
    from app.webhook_queue import publish_job

    assert publish_job("whd_abc", "ws_xyz") is True
    assert captured == {
        "name": "oneone.webhook.process_delivery",
        "args": ["whd_abc", "ws_xyz"],
        "queue": "webhooks",
    }
