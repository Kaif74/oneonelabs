"""Durable webhook delivery queue, worker and recovery.

The database is the source of truth. A producer snapshots the matching active
subscriptions inside its own business transaction and owns the commit; a broker
message carries only the job and workspace identifiers and is a best-effort
wake-up. Recovery republishes committed rows whose wake-up was lost.

Delivery is at-least-once. A delivery that the receiver accepted may be sent
again when an acknowledgement is lost, so receivers must deduplicate on the
stable delivery id. The job id, event body and creation time are fixed at
enqueue time, so every retry sends byte-identical content.

State machine::

    queued --claim--> running --finalize--> succeeded
      |                    |
      |                    +--> queued (retryable, attempts remain)
      |                    +--> failed (terminal or attempts exhausted)
      +--> blocked / cancelled (restore review or explicit stop)

Only bounded, non-secret diagnostics are persisted. The signing secret is read
from the endpoint at send time and is never written to the job, an attempt row,
a log line or an error message. The raw response body is never stored.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
from sqlalchemy import and_, or_, update
from sqlalchemy import event as sa_event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import SessionTransaction
from sqlmodel import Session, select

from app.core.config import get_settings
from app.core.db import TenantSession, get_engine
from app.evaluation_policy import evaluation_policy
from app.models import (
    WebhookDeliveryAttempt,
    WebhookDeliveryJob,
    WebhookEndpoint,
    WorkspacePurgeMarker,
    utcnow,
)
from app.webhooks import EVENT_IDS, delivery_transport, ensure_allowed_url, sign_payload

logger = logging.getLogger("oneone.webhooks.delivery")

JOB_QUEUED = "queued"
JOB_RUNNING = "running"
JOB_SUCCEEDED = "succeeded"
JOB_FAILED = "failed"
JOB_CANCELLED = "cancelled"
JOB_BLOCKED = "blocked"

TERMINAL_STATUSES = (JOB_SUCCEEDED, JOB_FAILED, JOB_CANCELLED, JOB_BLOCKED)
ACTIVE_STATUSES = (JOB_QUEUED, JOB_RUNNING)

ATTEMPT_RUNNING = "running"
ATTEMPT_SUCCEEDED = "succeeded"
ATTEMPT_FAILED = "failed"
ATTEMPT_RETRIED = "retried"
ATTEMPT_ABANDONED = "abandoned"

# Categories are bounded identifiers, not remote text. They are safe for logs,
# operator surfaces and attempt history.
CATEGORY_DELIVERED = "delivered"
CATEGORY_TIMEOUT = "timeout"
CATEGORY_CONNECTION = "connection_error"
CATEGORY_SERVER = "server_error"
CATEGORY_RATE_LIMITED = "rate_limited"
CATEGORY_CLIENT = "client_error"
CATEGORY_INVALID_URL = "invalid_url"
CATEGORY_ADAPTER = "adapter_error"
CATEGORY_ENDPOINT_MISSING = "endpoint_missing"
CATEGORY_ENDPOINT_PAUSED = "endpoint_paused"
CATEGORY_ENDPOINT_MISMATCH = "endpoint_workspace_mismatch"
CATEGORY_MAX_ATTEMPTS = "max_attempts"
CATEGORY_LEASE_EXPIRED = "lease_expired"
CATEGORY_PURGED = "purged"


class WebhookDeliveryError(Exception):
    """A delivery request was rejected before any work was queued."""

    def __init__(self, detail: str, *, code: str = "webhook_delivery_error") -> None:
        super().__init__(detail)
        self.detail = detail
        self.code = code


@dataclass(frozen=True)
class DeliveryOutcome:
    """Bounded result of one adapter call; never carries a response body."""

    success: bool
    status_code: int | None
    category: str
    retryable: bool
    latency_ms: float


@dataclass(frozen=True)
class DeliveryRequest:
    """Everything an adapter needs; the secret stays in memory only."""

    delivery_id: str
    event_id: str
    event: str
    body: str
    url: str
    secret: str
    timeout_seconds: float = 5.0


@dataclass(frozen=True)
class DeliveryRef:
    job_id: str
    workspace_id: str
    endpoint_id: str
    event_id: str
    created: bool


@dataclass
class EnqueueResult:
    deliveries: list[DeliveryRef] = field(default_factory=list)
    created: int = 0
    existing: int = 0

    @property
    def job_ids(self) -> list[str]:
        return [ref.job_id for ref in self.deliveries]


# The injectable delivery boundary. Tests and the Linux smoke fixture replace it
# with a local deterministic receiver; production uses the signed HTTP sender.
DeliveryAdapter = Callable[[DeliveryRequest], DeliveryOutcome]


# ---------------------------------------------------------------------------
# Small deterministic helpers
# ---------------------------------------------------------------------------


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _webhook_cutoff(session: Session, workspace_id: str) -> datetime | None:
    """Return the workspace purge cutoff, if a purge has ever committed."""

    marker = session.get(WorkspacePurgeMarker, workspace_id)
    if marker is None:
        return None
    return marker.webhook_cutoff_at


def _at_or_before(when: datetime, cutoff: datetime | None) -> bool:
    """True when ``when`` falls at or before a purge boundary."""

    if cutoff is None:
        return False
    return _as_utc(when) <= _as_utc(cutoff)


def _new_job_id() -> str:
    return f"whd_{uuid4().hex}"


def _new_claim_token() -> str:
    return f"whclaim_{uuid4().hex}"


def _max_attempts(endpoint: WebhookEndpoint) -> int:
    bounded = get_settings().webhook_delivery_max_attempts
    return max(1, min(bounded, endpoint.max_retries + 1))


def _backoff_seconds(attempts: int) -> int:
    base = max(5, get_settings().webhook_delivery_retry_backoff_seconds)
    return min(3600, base * (2 ** max(0, attempts - 1)))


def _render_envelope(
    event_id: str, event: str, payload: dict[str, Any], body_created_at: datetime
) -> str:
    envelope = {
        "id": event_id,
        "type": event,
        "created": _as_utc(body_created_at).isoformat(),
        "data": payload,
    }
    return json.dumps(envelope, separators=(",", ":"), sort_keys=True, default=str)


def render_body(job: WebhookDeliveryJob) -> str:
    """Rebuild the original event body; identical on every retry."""

    return _render_envelope(job.event_id, job.event, job.payload, job.body_created_at)


def body_digest(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _validate_event(event: str) -> str:
    value = (event or "").strip()
    if not value or len(value) > 80:
        raise WebhookDeliveryError("A bounded webhook event type is required", code="event_invalid")
    if not all(char.isalnum() or char in {"_", ".", "-"} for char in value):
        raise WebhookDeliveryError(
            "Webhook event types may contain only letters, digits, '.', '_' and '-'",
            code="event_invalid",
        )
    return value


def _validate_event_id(event_id: str) -> str:
    value = (event_id or "").strip()
    if not value or len(value) > 80:
        raise WebhookDeliveryError(
            "A stable event id is required", code="event_id_invalid"
        )
    return value


# ---------------------------------------------------------------------------
# Enqueue (producer-owned transaction)
# ---------------------------------------------------------------------------


def _new_job(
    endpoint: WebhookEndpoint,
    *,
    event_id: str,
    event: str,
    payload: dict[str, Any],
    body_created_at: datetime,
    now: datetime,
) -> WebhookDeliveryJob:
    return WebhookDeliveryJob(
        id=_new_job_id(),
        workspace_id=endpoint.workspace_id,
        endpoint_id=endpoint.id,
        event_id=event_id,
        event=event,
        status=JOB_QUEUED,
        attempts=0,
        max_attempts=_max_attempts(endpoint),
        available_at=now,
        payload=payload,
        body_created_at=body_created_at,
        created_at=now,
        updated_at=now,
    )


def _find_job(session: Session, *, event_id: str, endpoint_id: str) -> WebhookDeliveryJob | None:
    return session.exec(
        select(WebhookDeliveryJob).where(
            WebhookDeliveryJob.event_id == event_id,
            WebhookDeliveryJob.endpoint_id == endpoint_id,
        )
    ).first()


def enqueue_event(
    session: Session,
    *,
    event_id: str,
    event: str,
    data: dict[str, Any],
    now: datetime | None = None,
) -> EnqueueResult:
    """Snapshot delivery intent for one event into the caller's transaction.

    This never commits. The producer calls it inside the business transaction
    that establishes the event, commits once, and then calls
    :func:`publish_enqueued`. A rollback therefore leaves no delivery intent.

    The matching active subscriptions are locked for the producer's transaction
    so concurrent producers serialize per endpoint; the unique constraint on
    ``(workspace_id, event_id, endpoint_id)`` is the final guard. ``data`` carries
    only the approved payload fields, and the body is bounded by
    ``ONEONE_WEBHOOK_DELIVERY_MAX_PAYLOAD_BYTES`` before any row is written.
    """

    current = now or utcnow()
    event = _validate_event(event)
    event_id = _validate_event_id(event_id)
    if not isinstance(data, dict):
        raise WebhookDeliveryError("Webhook payload data must be an object", code="payload_invalid")
    body = _render_envelope(event_id, event, data, current)
    if len(body.encode("utf-8")) > get_settings().webhook_delivery_max_payload_bytes:
        raise WebhookDeliveryError(
            "Webhook payload exceeds the configured bound", code="payload_too_large"
        )

    endpoints = session.exec(
        select(WebhookEndpoint)
        .where(WebhookEndpoint.status == "active")
        .order_by(WebhookEndpoint.id)
        .with_for_update()
    ).all()
    result = EnqueueResult()
    cutoffs: dict[str, datetime | None] = {}
    for endpoint in endpoints:
        if event not in endpoint.events and "*" not in endpoint.events:
            continue
        # A full purge establishes a boundary at the purge instant. An event whose
        # time is at or before that boundary belongs to data the workspace asked to
        # destroy, so its delivery intent must never be (re)created.
        if endpoint.workspace_id not in cutoffs:
            cutoffs[endpoint.workspace_id] = _webhook_cutoff(session, endpoint.workspace_id)
        if _at_or_before(current, cutoffs[endpoint.workspace_id]):
            continue
        existing = _find_job(session, event_id=event_id, endpoint_id=endpoint.id)
        if existing is not None:
            result.existing += 1
            result.deliveries.append(
                DeliveryRef(
                    job_id=existing.id,
                    workspace_id=endpoint.workspace_id,
                    endpoint_id=endpoint.id,
                    event_id=event_id,
                    created=False,
                )
            )
            continue
        job = _new_job(
            endpoint,
            event_id=event_id,
            event=event,
            payload=data,
            body_created_at=current,
            now=current,
        )
        session.add(job)
        result.created += 1
        result.deliveries.append(
            DeliveryRef(
                job_id=job.id,
                workspace_id=endpoint.workspace_id,
                endpoint_id=endpoint.id,
                event_id=event_id,
                created=True,
            )
        )
    return result


def publish_enqueued(
    result: EnqueueResult, *, publish: Callable[[str, str], bool] | None = None
) -> int:
    """Publish a wake-up for every enqueued delivery after the producer commits."""

    publisher = publish or _default_publish
    published = 0
    for ref in result.deliveries:
        try:
            if publisher(ref.job_id, ref.workspace_id):
                published += 1
        except Exception as exc:  # noqa: BLE001 - recovery republishes queued rows
            logger.warning(
                "Webhook delivery publish failed job=%s error=%s",
                ref.job_id,
                type(exc).__name__,
            )
    return published


def _default_publish(job_id: str, workspace_id: str) -> bool:
    from app.webhook_queue import publish_job

    return publish_job(job_id, workspace_id)


def publish_after_commit(session: Session, pending: EnqueueResult) -> None:
    """Register wake-ups against the transaction that owns the delivery rows."""
    if not pending.created:
        return
    transaction = session.get_nested_transaction() or session.get_transaction()
    if transaction is None:
        raise RuntimeError("Webhook delivery requires an active transaction")
    results = session.info.setdefault("webhook_wakeups", {})
    results.setdefault(transaction, []).append(pending)


@sa_event.listens_for(TenantSession, "after_commit")
def _publish_committed_deliveries(session: Session) -> None:
    results = session.info.get("webhook_wakeups", {})
    transaction = session.get_nested_transaction() or session.get_transaction()
    pending = results.pop(transaction, [])
    if transaction is not None and transaction.parent is not None:
        results.setdefault(transaction.parent, []).extend(pending)
        return
    for result in pending:
        publish_enqueued(result)


@sa_event.listens_for(TenantSession, "after_transaction_end")
def _forget_uncommitted_deliveries(session: Session, transaction: SessionTransaction) -> None:
    results = session.info.get("webhook_wakeups", {})
    results.pop(transaction, None)


def enqueue_lifecycle(
    session: Session, event: str, identity: str, data: dict[str, Any]
) -> None:
    """Persist the public lifecycle event alongside the originating business change."""
    if evaluation_policy.get() is not None or event not in EVENT_IDS:
        return
    if not isinstance(session, TenantSession) or not session.workspace_id:
        return
    digest = hashlib.sha256(f"{session.workspace_id}:{event}:{identity}".encode()).hexdigest()
    pending = enqueue_event(session, event_id=f"evt_{digest}", event=event, data=data)
    publish_after_commit(session, pending)


def schedule_test_delivery(
    session: Session, endpoint: WebhookEndpoint, data: dict[str, Any]
) -> WebhookDeliveryJob:
    if endpoint.status != "active":
        raise WebhookDeliveryError("Resume the endpoint before sending a test", code="paused")
    now = utcnow()
    event_id = f"evt_{uuid4().hex}"
    event = "webhook.test"
    if len(_render_envelope(event_id, event, data, now).encode()) > (
        get_settings().webhook_delivery_max_payload_bytes
    ):
        raise WebhookDeliveryError("Webhook payload exceeds the configured bound", code="payload")
    job = _new_job(
        endpoint, event_id=event_id, event=event, payload=data, body_created_at=now, now=now
    )
    session.add(job)
    schedule_delivery_wakeup(session, job)
    return job


def schedule_delivery_wakeup(session: Session, job: WebhookDeliveryJob) -> None:
    ref = DeliveryRef(job.id, job.workspace_id, job.endpoint_id, job.event_id, created=True)
    publish_after_commit(session, EnqueueResult(deliveries=[ref], created=1))


# ---------------------------------------------------------------------------
# Claims, finalization and the worker
# ---------------------------------------------------------------------------


def claim_job(
    session: TenantSession,
    *,
    job_id: str,
    workspace_id: str,
    worker_id: str,
    now: datetime,
) -> str | None:
    """Atomically claim queued work or an expired running lease."""

    token = _new_claim_token()
    lease = now + timedelta(seconds=get_settings().webhook_delivery_lease_seconds)
    statement = (
        update(WebhookDeliveryJob)
        .where(
            WebhookDeliveryJob.id == job_id,
            WebhookDeliveryJob.workspace_id == workspace_id,
            WebhookDeliveryJob.attempts < WebhookDeliveryJob.max_attempts,
            or_(
                and_(
                    WebhookDeliveryJob.status == JOB_QUEUED,
                    WebhookDeliveryJob.available_at <= now,
                ),
                and_(
                    WebhookDeliveryJob.status == JOB_RUNNING,
                    or_(
                        WebhookDeliveryJob.lease_expires_at.is_(None),
                        WebhookDeliveryJob.lease_expires_at < now,
                    ),
                ),
            ),
        )
        .values(
            status=JOB_RUNNING,
            claim_token=token,
            claimed_by=worker_id[:120],
            lease_expires_at=lease,
            attempts=WebhookDeliveryJob.attempts + 1,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    result = session.execute(statement)
    if result.rowcount != 1:
        session.commit()
        return None
    job = session.get(WebhookDeliveryJob, job_id, populate_existing=True)
    if job is not None:
        session.add(
            WebhookDeliveryAttempt(
                workspace_id=workspace_id,
                job_id=job_id,
                attempt_number=job.attempts,
                status=ATTEMPT_RUNNING,
                created_at=now,
                updated_at=now,
            )
        )
    session.commit()
    return token


def _finalize(
    engine: Engine,
    *,
    job_id: str,
    workspace_id: str,
    token: str,
    now: datetime,
    outcome: DeliveryOutcome | None,
    category: str,
    retryable: bool,
    success: bool,
) -> dict[str, Any]:
    """Finalize a claimed delivery under its ownership token.

    A stale token (lease recovered or reassigned) is discarded without changing
    the row, so a late worker cannot overwrite a newer owner's result.
    """

    with TenantSession(engine, workspace_id=workspace_id) as session:
        job = session.exec(
            select(WebhookDeliveryJob)
            .where(WebhookDeliveryJob.id == job_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()
        if job is None or job.status != JOB_RUNNING or job.claim_token != token:
            return {"status": "stale", "job_id": job_id}
        attempt = session.exec(
            select(WebhookDeliveryAttempt)
            .where(
                WebhookDeliveryAttempt.job_id == job_id,
                WebhookDeliveryAttempt.attempt_number == job.attempts,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()
        job.claim_token = None
        job.claimed_by = None
        job.lease_expires_at = None
        job.updated_at = now
        job.last_status_code = outcome.status_code if outcome is not None else None
        retry = retryable and job.attempts < job.max_attempts
        if success:
            job.status = JOB_SUCCEEDED
            job.last_error = ""
            job.available_at = now
        elif retry:
            job.status = JOB_QUEUED
            job.available_at = now + timedelta(seconds=_backoff_seconds(job.attempts))
            job.last_error = (category or "retryable")[:240]
        else:
            job.status = JOB_FAILED
            job.available_at = now
            if retryable:
                # Retryable but the attempt budget is exhausted.
                job.last_error = CATEGORY_MAX_ATTEMPTS
            else:
                job.last_error = (category or "failed")[:240]
        if attempt is not None:
            if success:
                attempt.status = ATTEMPT_SUCCEEDED
            elif retry:
                attempt.status = ATTEMPT_RETRIED
            else:
                attempt.status = ATTEMPT_FAILED
            attempt.outcome = category[:40]
            attempt.status_code = job.last_status_code
            attempt.retryable = retryable
            attempt.latency_ms = outcome.latency_ms if outcome is not None else 0.0
            attempt.error = (category if not retry else "")[:240]
            attempt.updated_at = now
            session.add(attempt)
        session.add(job)
        session.commit()
        return {
            "status": job.status,
            "job_id": job.id,
            "attempts": job.attempts,
            "error": job.last_error,
        }


def _endpoint_problem(endpoint: WebhookEndpoint | None, workspace_id: str) -> str | None:
    if endpoint is None:
        return CATEGORY_ENDPOINT_MISSING
    if endpoint.workspace_id != workspace_id:
        return CATEGORY_ENDPOINT_MISMATCH
    if endpoint.status != "active":
        return CATEGORY_ENDPOINT_PAUSED
    return None


def deliver_http(request: DeliveryRequest) -> DeliveryOutcome:
    """Default adapter: sign and POST the original body. No response body kept."""

    started = time.perf_counter()
    try:
        ensure_allowed_url(request.url)
    except ValueError:
        return DeliveryOutcome(False, None, CATEGORY_INVALID_URL, False, 0.0)
    timestamp = int(time.time())
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "OneOne-Webhooks/1.0",
        "X-OneOne-Event": request.event,
        "X-OneOne-Event-Id": request.event_id,
        "X-OneOne-Delivery": request.delivery_id,
        "X-OneOne-Signature": sign_payload(request.secret, timestamp, request.body),
    }
    try:
        with httpx.Client(
            timeout=request.timeout_seconds,
            follow_redirects=False,
            trust_env=False,
            transport=delivery_transport(),
        ) as client:
            with client.stream(
                "POST", request.url, content=request.body, headers=headers
            ) as response:
                code = response.status_code
    except ValueError:
        return DeliveryOutcome(False, None, CATEGORY_INVALID_URL, False, _elapsed_ms(started))
    except httpx.TimeoutException:
        return DeliveryOutcome(False, None, CATEGORY_TIMEOUT, True, _elapsed_ms(started))
    except httpx.HTTPError:
        return DeliveryOutcome(False, None, CATEGORY_CONNECTION, True, _elapsed_ms(started))
    latency = _elapsed_ms(started)
    if 200 <= code < 300:
        return DeliveryOutcome(True, code, CATEGORY_DELIVERED, False, latency)
    if code == 429:
        return DeliveryOutcome(False, code, CATEGORY_RATE_LIMITED, True, latency)
    if code == 408 or code >= 500:
        return DeliveryOutcome(False, code, CATEGORY_SERVER, True, latency)
    return DeliveryOutcome(False, code, CATEGORY_CLIENT, False, latency)


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 2)


def _discard_purged_job(
    session: Session, job: WebhookDeliveryJob, *, now: datetime
) -> None:
    """Terminally discard work that predates a committed workspace purge.

    The row is parked as ``cancelled`` with its stored payload cleared so a
    retry or a late finalize can neither send it nor revive it. The caller owns
    the commit.
    """

    _abandon_attempt(session, job_id=job.id, attempt_number=job.attempts, now=now)
    job.status = JOB_CANCELLED
    job.claim_token = None
    job.claimed_by = None
    job.lease_expires_at = None
    job.available_at = now
    job.last_error = CATEGORY_PURGED
    job.payload = {}
    job.updated_at = now
    session.add(job)


def process_delivery_job(
    job_id: str,
    workspace_id: str,
    *,
    engine: Engine | None = None,
    adapter: DeliveryAdapter | None = None,
    now: datetime | None = None,
    worker_id: str | None = None,
) -> dict[str, Any]:
    """Claim and process one webhook delivery job. Repeated delivery is safe."""

    active_engine = engine or get_engine()
    current = now or utcnow()
    worker = worker_id or f"{os.getpid()}-{uuid4().hex[:8]}"

    with TenantSession(active_engine, workspace_id=workspace_id) as session:
        token = claim_job(
            session,
            job_id=job_id,
            workspace_id=workspace_id,
            worker_id=worker,
            now=current,
        )
        if token is None:
            return {"status": "busy_or_rejected", "job_id": job_id}
        job = session.get(WebhookDeliveryJob, job_id)
        if job is None or job.workspace_id != workspace_id:
            return {"status": "rejected", "job_id": job_id}
        # A producer transaction that committed after a purge can still carry a
        # pre-cutoff creation time. Discard such work before any send happens so
        # it can never leave the building.
        cutoff = _webhook_cutoff(session, workspace_id)
        if _at_or_before(job.created_at, cutoff):
            _discard_purged_job(session, job, now=current)
            session.commit()
            return {"status": JOB_CANCELLED, "job_id": job_id, "purged": True}
        endpoint = session.get(WebhookEndpoint, job.endpoint_id)
        problem = _endpoint_problem(endpoint, workspace_id)
        if problem is not None:
            return _finalize(
                active_engine,
                job_id=job_id,
                workspace_id=workspace_id,
                token=token,
                now=current,
                outcome=None,
                category=problem,
                retryable=False,
                success=False,
            )
        assert endpoint is not None
        request = DeliveryRequest(
            delivery_id=job.id,
            event_id=job.event_id,
            event=job.event,
            body=render_body(job),
            url=endpoint.url,
            secret=endpoint.secret,
            timeout_seconds=get_settings().webhook_delivery_timeout_seconds,
        )
        attempts = job.attempts

    runner = adapter or deliver_http
    try:
        outcome = runner(request)
    except Exception as exc:  # noqa: BLE001 - an adapter crash is a retryable outcome
        logger.warning(
            "Webhook delivery adapter failed job=%s attempt=%s error=%s",
            job_id,
            attempts,
            type(exc).__name__,
        )
        outcome = DeliveryOutcome(False, None, CATEGORY_ADAPTER, True, 0.0)

    result = _finalize(
        active_engine,
        job_id=job_id,
        workspace_id=workspace_id,
        token=token,
        now=current,
        outcome=outcome,
        category=outcome.category,
        retryable=outcome.retryable,
        success=outcome.success,
    )
    if result.get("status") == JOB_QUEUED:
        _default_publish(job_id, workspace_id)
    return result


# ---------------------------------------------------------------------------
# Recovery and retention
# ---------------------------------------------------------------------------


def _abandon_attempt(session: Session, *, job_id: str, attempt_number: int, now: datetime) -> None:
    session.execute(
        update(WebhookDeliveryAttempt)
        .where(
            WebhookDeliveryAttempt.job_id == job_id,
            WebhookDeliveryAttempt.attempt_number == attempt_number,
            WebhookDeliveryAttempt.status == ATTEMPT_RUNNING,
        )
        .values(status=ATTEMPT_ABANDONED, error=CATEGORY_LEASE_EXPIRED, updated_at=now)
        .execution_options(synchronize_session=False)
    )


def recover_deliveries(
    engine: Engine | None = None,
    *,
    now: datetime | None = None,
    publish: Callable[[str, str], bool] | None = None,
    limit: int = 200,
) -> dict[str, int]:
    """Requeue expired leases and republish queued rows whose wake-up was lost.

    ``blocked`` rows are never republished: a restored installation stays parked
    until an operator explicitly reviews it.
    """

    active_engine = engine or get_engine()
    current = now or utcnow()
    settings = get_settings()
    counts = {"requeued": 0, "failed": 0, "published": 0, "publish_failed": 0, "purged": 0}
    abandoned_ids: list[str] = []
    with Session(active_engine) as session:
        # A committed purge is a hard boundary: discard any active work created
        # at or before it, even if a producer transaction committed the row
        # afterwards. Discarded rows are never republished.
        markers = session.exec(select(WorkspacePurgeMarker)).all()
        cutoffs = {
            marker.workspace_id: marker.webhook_cutoff_at
            for marker in markers
            if marker.webhook_cutoff_at is not None
        }
        if cutoffs:
            purged = session.exec(
                select(WebhookDeliveryJob)
                .where(
                    WebhookDeliveryJob.workspace_id.in_(list(cutoffs)),
                    WebhookDeliveryJob.status.in_(ACTIVE_STATUSES),
                )
                .limit(limit)
            ).all()
            for job in purged:
                if not _at_or_before(job.created_at, cutoffs.get(job.workspace_id)):
                    continue
                _discard_purged_job(session, job, now=current)
                counts["purged"] += 1
            session.commit()
        expired = session.exec(
            select(WebhookDeliveryJob)
            .where(
                WebhookDeliveryJob.status == JOB_RUNNING,
                or_(
                    WebhookDeliveryJob.lease_expires_at.is_(None),
                    WebhookDeliveryJob.lease_expires_at < current,
                ),
            )
            .limit(limit)
        ).all()
        for job in expired:
            observed_token = job.claim_token
            new_status = JOB_FAILED if job.attempts >= job.max_attempts else JOB_QUEUED
            changed = session.execute(
                update(WebhookDeliveryJob)
                .where(
                    WebhookDeliveryJob.id == job.id,
                    WebhookDeliveryJob.status == JOB_RUNNING,
                    WebhookDeliveryJob.claim_token == observed_token,
                    or_(
                        WebhookDeliveryJob.lease_expires_at.is_(None),
                        WebhookDeliveryJob.lease_expires_at < current,
                    ),
                )
                .values(
                    status=new_status,
                    claim_token=None,
                    claimed_by=None,
                    lease_expires_at=None,
                    available_at=current,
                    last_error=CATEGORY_LEASE_EXPIRED,
                    updated_at=current,
                )
                .execution_options(synchronize_session=False)
            )
            if changed.rowcount:
                _abandon_attempt(
                    session, job_id=job.id, attempt_number=job.attempts, now=current
                )
                abandoned_ids.append(job.id)
                counts["requeued" if new_status == JOB_QUEUED else "failed"] += 1
        session.commit()
        grace = timedelta(seconds=max(5, settings.webhook_delivery_grace_seconds))
        queued = session.exec(
            select(WebhookDeliveryJob)
            .where(
                WebhookDeliveryJob.status == JOB_QUEUED,
                WebhookDeliveryJob.available_at <= current,
                or_(
                    WebhookDeliveryJob.id.in_(abandoned_ids),
                    WebhookDeliveryJob.updated_at <= current - grace,
                ),
            )
            .limit(limit)
        ).all()
    publisher = publish
    if publisher is None:
        from app.webhook_queue import publish_job

        publisher = publish_job
    for job in queued:
        try:
            delivered = publisher(job.id, job.workspace_id)
        except Exception as exc:  # noqa: BLE001 - recovery keeps retrying
            logger.warning(
                "Webhook delivery publish failed job=%s error=%s",
                job.id,
                type(exc).__name__,
            )
            delivered = False
        if delivered:
            counts["published"] += 1
        else:
            counts["publish_failed"] += 1
    return counts


def cleanup_delivery_records(
    session: TenantSession,
    *,
    now: datetime | None = None,
    retention_days: int | None = None,
) -> dict[str, int]:
    """Remove terminal jobs and their attempt history past retention."""

    current = now or utcnow()
    days = (
        retention_days
        if retention_days is not None
        else get_settings().webhook_delivery_retention_days
    )
    cutoff = current - timedelta(days=max(1, days))
    jobs = session.exec(
        select(WebhookDeliveryJob).where(
            WebhookDeliveryJob.status.in_(TERMINAL_STATUSES),
            WebhookDeliveryJob.updated_at < cutoff,
        )
    ).all()
    counts = {"jobs": 0, "attempts": 0}
    for job in jobs:
        attempts = session.exec(
            select(WebhookDeliveryAttempt).where(WebhookDeliveryAttempt.job_id == job.id)
        ).all()
        for attempt in attempts:
            session.delete(attempt)
        counts["attempts"] += len(attempts)
        session.delete(job)
        counts["jobs"] += 1
    session.commit()
    return counts


def delivery_progress(session: Session, endpoint_id: str) -> dict[str, Any]:
    """Return bounded operator-facing queue counts for one endpoint."""

    rows = session.exec(
        select(WebhookDeliveryJob.status, WebhookDeliveryJob.id).where(
            WebhookDeliveryJob.endpoint_id == endpoint_id
        )
    ).all()
    counts: dict[str, int] = {}
    for status, _job_id in rows:
        counts[str(status)] = counts.get(str(status), 0) + 1
    return {
        "queued": counts.get(JOB_QUEUED, 0),
        "running": counts.get(JOB_RUNNING, 0),
        "succeeded": counts.get(JOB_SUCCEEDED, 0),
        "failed": counts.get(JOB_FAILED, 0),
        "blocked": counts.get(JOB_BLOCKED, 0),
        "cancelled": counts.get(JOB_CANCELLED, 0),
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _write_heartbeat(path: str) -> None:
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(datetime.now(UTC).isoformat())
    except OSError:
        logger.warning("Webhook recovery heartbeat could not be written path=%s", path)


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Webhook delivery recovery and retention"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    recover = subparsers.add_parser("recover", help="requeue and publish pending deliveries")
    recover.add_argument("--loop", action="store_true", help="run continuously")
    recover.add_argument("--interval", type=int, default=None)
    recover.add_argument(
        "--heartbeat-file",
        default="/tmp/oneone-webhook-recovery-heartbeat",
        help="file updated after each successful recovery pass",
    )
    cleanup = subparsers.add_parser("cleanup", help="delete expired delivery records")
    cleanup.add_argument("--retention-days", type=int, default=None)
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    if args.command == "recover":
        import signal
        import threading

        stop = threading.Event()

        def _stop(_signum, _frame) -> None:  # type: ignore[no-untyped-def]
            stop.set()

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        interval = args.interval or get_settings().webhook_delivery_recovery_interval_seconds
        while not stop.is_set():
            try:
                counts = recover_deliveries()
            except Exception:
                logger.exception("Webhook recovery pass failed")
                if not args.loop:
                    return 1
                stop.wait(max(1, interval))
                continue
            _write_heartbeat(args.heartbeat_file)
            print(json.dumps({"webhooks": counts}, sort_keys=True), flush=True)
            if not args.loop:
                return 0
            stop.wait(max(1, interval))
        return 0
    engine = get_engine()
    from app.models import Workspace

    with Session(engine) as meta:
        workspace_ids = [workspace.id for workspace in meta.exec(select(Workspace)).all()]
    totals = {"jobs": 0, "attempts": 0}
    for workspace_id in workspace_ids:
        with TenantSession(engine, workspace_id=workspace_id) as session:
            counts = cleanup_delivery_records(
                session, retention_days=args.retention_days
            )
        for key, value in counts.items():
            totals[key] += value
    print(json.dumps({"webhook_deliveries": totals}, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
