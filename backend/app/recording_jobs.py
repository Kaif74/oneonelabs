"""Durable retrieval and deletion jobs for captured call recordings.

The job row is the source of truth. Celery only carries the job and workspace
identifiers. A worker claims with a conditional update, performs network and
storage work outside the claim transaction, then finalizes under the claim token.
A crash leaves an expiring lease; recovery requeues it. Partial downloads are
never published because the media row becomes ``available`` only after the whole
bounded download has been written atomically.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import and_, or_, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.carrier import (
    CarrierAmbiguousError,
    CarrierAuthenticationError,
    CarrierRequestError,
    CarrierUnavailableError,
)
from app.core.config import get_settings
from app.core.db import TenantSession, get_engine
from app.models import (
    Call,
    CallRecording,
    CallRecordingPolicy,
    PhoneNumber,
    RecordingJob,
    utcnow,
)
from app.recording_carrier import (
    RecordingNotFoundError,
    RecordingStartResult,
    delete_call_recording,
    download_recording,
    start_call_recording,
)
from app.recording_storage import (
    RecordingMissingError,
    RecordingStorageError,
    get_recording_storage,
)

logger = logging.getLogger("oneone.recordings.jobs")

JOB_QUEUED = "queued"
JOB_RUNNING = "running"
JOB_SUCCEEDED = "succeeded"
JOB_FAILED = "failed"
JOB_CANCELLED = "cancelled"


class RecordingJobRetryable(RuntimeError):
    """A bounded retry may succeed later."""


def enqueue_job(
    session: Session,
    recording: CallRecording,
    kind: str,
    *,
    now: datetime | None = None,
    available_at: datetime | None = None,
    max_attempts: int | None = None,
) -> RecordingJob:
    current = now or utcnow()
    existing = session.exec(
        select(RecordingJob).where(
            RecordingJob.recording_id == recording.id,
            RecordingJob.kind == kind,
            RecordingJob.status.in_([JOB_QUEUED, JOB_RUNNING]),
        )
    ).first()
    if existing is not None:
        return existing
    settings = get_settings()
    job = RecordingJob(
        id=f"rjob_{uuid4().hex}",
        workspace_id=recording.workspace_id,
        recording_id=recording.id,
        kind=kind,
        status=JOB_QUEUED,
        attempts=0,
        max_attempts=max_attempts or settings.recording_job_max_attempts,
        available_at=available_at or current,
        created_at=current,
        updated_at=current,
    )
    session.add(job)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        existing = session.exec(
            select(RecordingJob).where(
                RecordingJob.recording_id == recording.id,
                RecordingJob.kind == kind,
                RecordingJob.status.in_([JOB_QUEUED, JOB_RUNNING]),
            )
        ).first()
        if existing is not None:
            return existing
        raise
    return job


def _lease_seconds() -> int:
    return get_settings().recording_job_lease_seconds


def _backoff_seconds(attempts: int) -> int:
    base = max(5, get_settings().recording_job_retry_backoff_seconds)
    return min(600, base * (2 ** max(0, attempts - 1)))


def claim_job(
    session: TenantSession,
    *,
    job_id: str,
    workspace_id: str,
    worker_id: str,
    now: datetime,
) -> str | None:
    job = session.get(RecordingJob, job_id)
    if job is None or job.workspace_id != workspace_id:
        return None
    if job.status not in {JOB_QUEUED, JOB_RUNNING}:
        return None
    if job.attempts >= job.max_attempts:
        return None
    if job.status == JOB_RUNNING and job.lease_expires_at is not None:
        lease = job.lease_expires_at
        if lease.tzinfo is None:
            lease = lease.replace(tzinfo=now.tzinfo)
        if lease > now:
            return None
    if job.status == JOB_QUEUED and job.available_at is not None:
        available = job.available_at
        if available.tzinfo is None:
            available = available.replace(tzinfo=now.tzinfo)
        if available > now:
            return None
    token = f"rclaim_{uuid4().hex}"
    lease = now + timedelta(seconds=_lease_seconds())
    statement = (
        update(RecordingJob)
        .where(
            RecordingJob.id == job_id,
            RecordingJob.workspace_id == workspace_id,
            RecordingJob.attempts < RecordingJob.max_attempts,
            or_(
                and_(
                    RecordingJob.status == JOB_QUEUED,
                    RecordingJob.available_at <= now,
                ),
                and_(
                    RecordingJob.status == JOB_RUNNING,
                    or_(
                        RecordingJob.lease_expires_at.is_(None),
                        RecordingJob.lease_expires_at < now,
                    ),
                ),
            ),
        )
        .values(
            status=JOB_RUNNING,
            claim_token=token,
            claimed_by=worker_id[:120],
            lease_expires_at=lease,
            attempts=RecordingJob.attempts + 1,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    result = session.exec(statement)
    session.commit()
    if result.rowcount != 1:
        return None
    return token


def _finalize(
    engine,
    *,
    job_id: str,
    workspace_id: str,
    token: str,
    now: datetime,
    recording_update: Callable[[CallRecording, CallRecordingPolicy | None], None] | None = None,
    job_status: str = JOB_SUCCEEDED,
    error: str = "",
    retry: bool = False,
    final_status: str | None = None,
) -> dict[str, Any]:
    with TenantSession(engine, workspace_id=workspace_id) as session:
        job = session.get(RecordingJob, job_id, with_for_update=True)
        if job is None or job.status != JOB_RUNNING or job.claim_token != token:
            return {"status": "stale"}
        recording = session.get(CallRecording, job.recording_id)
        policy = (
            session.get(CallRecordingPolicy, recording.policy_id)
            if recording is not None
            else None
        )
        if recording is not None and recording_update is not None:
            recording_update(recording, policy)
            recording.updated_at = now
            session.add(recording)
        job.claim_token = None
        job.claimed_by = None
        job.lease_expires_at = None
        job.updated_at = now
        if retry and job.attempts < job.max_attempts:
            job.status = JOB_QUEUED
            job.available_at = now + timedelta(seconds=_backoff_seconds(job.attempts))
            job.last_error = error[:240]
        else:
            job.status = job_status
            job.last_error = error[:240]
            job.available_at = now
            if final_status and recording is not None:
                recording.status = final_status
                recording.updated_at = now
                session.add(recording)
        session.add(job)
        session.commit()
        return {
            "status": "retried" if job.status == JOB_QUEUED else job.status,
            "job_id": job.id,
            "recording_id": job.recording_id,
            "error": job.last_error,
        }


def _mark_job_succeeded(
    engine,
    *,
    job_id: str,
    workspace_id: str,
    token: str,
    now: datetime,
    recording_update: Callable[[CallRecording, CallRecordingPolicy | None], None] | None = None,
) -> dict[str, Any]:
    return _finalize(
        engine,
        job_id=job_id,
        workspace_id=workspace_id,
        token=token,
        now=now,
        recording_update=recording_update,
        job_status=JOB_SUCCEEDED,
    )


def _retry_or_fail(
    engine,
    *,
    job_id: str,
    workspace_id: str,
    token: str,
    now: datetime,
    error: str,
    recording_update: Callable[[CallRecording, CallRecordingPolicy | None], None] | None = None,
    retryable: bool = True,
    final_status: str | None = None,
) -> dict[str, Any]:
    return _finalize(
        engine,
        job_id=job_id,
        workspace_id=workspace_id,
        token=token,
        now=now,
        recording_update=recording_update,
        job_status=JOB_FAILED,
        error=error,
        retry=retryable,
        final_status=final_status,
    )


def _resolve_credentials(session: Session, recording: CallRecording):
    from app.call_control import resolve_carrier_account

    try:
        account = resolve_carrier_account(session, recording.account_sid)
    except Exception:  # noqa: BLE001 - revoked/undecryptable credentials are retryable
        return None
    return account.credentials if account is not None else None


def _expiry(recording: CallRecording, policy: CallRecordingPolicy | None) -> datetime:
    days = 90
    if policy is not None and isinstance(policy.policy_snapshot, dict):
        try:
            days = int(policy.policy_snapshot.get("retention_days", 90))
        except (TypeError, ValueError):
            days = 90
    return utcnow() + timedelta(days=max(1, min(days, 3650)))


def process_job(
    job_id: str,
    workspace_id: str,
    *,
    engine=None,
    storage=None,
    downloader: Callable[..., bytes] | None = None,
    deleter: Callable[..., bool] | None = None,
    worker_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Process one recording job. Repeated delivery is safe."""

    active_engine = engine or get_engine()
    active_storage = storage or get_recording_storage()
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
        job = session.get(RecordingJob, job_id)
        if job is None:
            return {"status": "rejected", "job_id": job_id}
        kind = job.kind
        recording = session.get(CallRecording, job.recording_id)
        policy = (
            session.get(CallRecordingPolicy, recording.policy_id)
            if recording is not None
            else None
        )
        if recording is None:
            return _mark_job_succeeded(
                active_engine,
                job_id=job_id,
                workspace_id=workspace_id,
                token=token,
                now=current,
            )
        if kind == "retrieve":
            if recording.status in {"deleted", "deletion_pending", "expired"}:
                return _mark_job_succeeded(
                    active_engine,
                    job_id=job_id,
                    workspace_id=workspace_id,
                    token=token,
                    now=current,
                )
            if policy is not None and policy.status in {"withdrawn", "disabled"}:
                from app.recordings import request_recording_deletion

                job_delete = request_recording_deletion(
                    session, recording, reason="policy_stopped", now=current
                )
                session.commit()
                if job_delete is not None:
                    from app.recording_queue import publish_job

                    publish_job(job_delete.id, job_delete.workspace_id)
                return _mark_job_succeeded(
                    active_engine,
                    job_id=job_id,
                    workspace_id=workspace_id,
                    token=token,
                    now=current,
                )
            if recording.status == "available":
                return _mark_job_succeeded(
                    active_engine,
                    job_id=job_id,
                    workspace_id=workspace_id,
                    token=token,
                    now=current,
                )
            if not recording.provider_recording_sid or recording.status not in {
                "requested",
                "processing",
            }:
                return _retry_or_fail(
                    active_engine,
                    job_id=job_id,
                    workspace_id=workspace_id,
                    token=token,
                    now=current,
                    error="recording_not_ready",
                    final_status="failed",
                )
            credentials = _resolve_credentials(session, recording)
            if credentials is None:
                return _retry_or_fail(
                    active_engine,
                    job_id=job_id,
                    workspace_id=workspace_id,
                    token=token,
                    now=current,
                    error="carrier_credentials_unavailable",
                    final_status="failed",
                )
            sid = recording.provider_recording_sid
            expected_expiry = _expiry(recording, policy)

    # Network and storage work happen outside the claim transaction.
    download = downloader or download_recording
    try:
        media = download(credentials, sid, media_format=recording.media_format)
    except RecordingNotFoundError:
        return _retry_or_fail(
            active_engine,
            job_id=job_id,
            workspace_id=workspace_id,
            token=token,
            now=current,
            error="recording_not_found",
            recording_update=lambda rec, _policy: setattr(
                rec, "failure_reason", "recording_not_found"
            ),
            final_status="failed",
        )
    except CarrierAuthenticationError:
        return _retry_or_fail(
            active_engine,
            job_id=job_id,
            workspace_id=workspace_id,
            token=token,
            now=current,
            error="carrier_authentication_failed",
            retryable=False,
            recording_update=lambda rec, _policy: (
                setattr(rec, "status", "failed"),
                setattr(rec, "failure_reason", "carrier_authentication_failed"),
            ),
            final_status="failed",
        )
    except CarrierRequestError as exc:
        return _retry_or_fail(
            active_engine,
            job_id=job_id,
            workspace_id=workspace_id,
            token=token,
            now=current,
            error=f"download_failed: {type(exc).__name__}",
            recording_update=lambda rec, _policy: setattr(rec, "failure_reason", "download_failed"),
            final_status="failed",
        )
    except Exception as exc:  # noqa: BLE001 - bounded retry, never crash the worker
        return _retry_or_fail(
            active_engine,
            job_id=job_id,
            workspace_id=workspace_id,
            token=token,
            now=current,
            error=f"download_error: {type(exc).__name__}",
            recording_update=lambda rec, _policy: setattr(rec, "failure_reason", "download_failed"),
            final_status="failed",
        )

    try:
        stored = active_storage.save(
            workspace_id, recording.id, media, suffix=f".{recording.media_format}"
        )
    except RecordingStorageError as exc:
        return _retry_or_fail(
            active_engine,
            job_id=job_id,
            workspace_id=workspace_id,
            token=token,
            now=current,
            error=f"storage_failed: {type(exc).__name__}",
            recording_update=lambda rec, _policy: setattr(rec, "failure_reason", "storage_failed"),
            final_status="failed",
        )

    def finalize_available(rec: CallRecording, policy_row: CallRecordingPolicy | None) -> None:
        if rec.status in {"deletion_pending", "deleted", "expired"} or (
            policy_row is not None and policy_row.status == "withdrawn"
        ):
            # Deletion won the race while media was in flight. Remove the object
            # that was just written and never expose it.
            try:
                active_storage.delete(workspace_id, stored.key)
            except RecordingStorageError:
                logger.info("Recording cleanup after concurrent delete failed id=%s", rec.id)
            rec.status = "deleted"
            rec.deleted_at = current
            rec.storage_key = ""
            rec.deletion_error = ""
            return
        rec.status = "available"
        rec.size_bytes = stored.size
        rec.checksum_sha256 = stored.sha256
        rec.storage_backend = stored.backend
        rec.storage_key = stored.key
        rec.available_at = current
        rec.expires_at = expected_expiry
        rec.failure_reason = ""
        rec.deletion_error = ""

    return _mark_job_succeeded(
        active_engine,
        job_id=job_id,
        workspace_id=workspace_id,
        token=token,
        now=current,
        recording_update=finalize_available,
    )


def process_delete_job(
    job_id: str,
    workspace_id: str,
    *,
    engine=None,
    storage=None,
    deleter: Callable[..., bool] | None = None,
    worker_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Delete local and provider copies while preserving intent on failure."""

    active_engine = engine or get_engine()
    active_storage = storage or get_recording_storage()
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
        job = session.get(RecordingJob, job_id)
        if job is None:
            return {"status": "rejected", "job_id": job_id}
        recording = session.get(CallRecording, job.recording_id)
        if recording is None:
            return _mark_job_succeeded(
                active_engine,
                job_id=job_id,
                workspace_id=workspace_id,
                token=token,
                now=current,
            )
        if recording.status == "deleted":
            return _mark_job_succeeded(
                active_engine,
                job_id=job_id,
                workspace_id=workspace_id,
                token=token,
                now=current,
            )
        storage_key = recording.storage_key
        provider_sid = recording.provider_recording_sid
        credentials = _resolve_credentials(session, recording)
        attempts = recording.deletion_attempts + 1
        recording.deletion_attempts = attempts
        session.add(recording)
        session.commit()

    if storage_key:
        try:
            active_storage.delete(workspace_id, storage_key)
        except RecordingMissingError:
            pass
        except RecordingStorageError as exc:
            return _retry_or_fail(
                active_engine,
                job_id=job_id,
                workspace_id=workspace_id,
                token=token,
                now=current,
                error=f"storage_delete_failed: {type(exc).__name__}",
                recording_update=lambda rec, _policy: setattr(
                    rec, "deletion_error", "storage_delete_failed"
                ),
            )

    provider_deleted = True
    if provider_sid:
        if credentials is None:
            provider_deleted = False
            error = "carrier_credentials_unavailable"
        else:
            delete = deleter or delete_call_recording
            try:
                delete(credentials, provider_sid)
            except (CarrierAuthenticationError, CarrierRequestError) as exc:
                provider_deleted = False
                error = f"provider_delete_failed: {type(exc).__name__}"
            except Exception as exc:  # noqa: BLE001
                provider_deleted = False
                error = f"provider_delete_error: {type(exc).__name__}"
    if not provider_deleted:
        return _retry_or_fail(
            active_engine,
            job_id=job_id,
            workspace_id=workspace_id,
            token=token,
            now=current,
            error=error,
            recording_update=lambda rec, _policy: setattr(
                rec, "deletion_error", error[:240]
            ),
        )

    def finalize_deleted(rec: CallRecording, _policy: CallRecordingPolicy | None) -> None:
        rec.status = "deleted"
        rec.deleted_at = current
        rec.deletion_error = ""
        rec.storage_key = ""
        rec.storage_backend = ""
        rec.size_bytes = 0
        rec.available_at = None
        rec.expires_at = None

    return _mark_job_succeeded(
        active_engine,
        job_id=job_id,
        workspace_id=workspace_id,
        token=token,
        now=current,
        recording_update=finalize_deleted,
    )


def recover_jobs(
    engine=None,
    *,
    now: datetime | None = None,
    publish: Callable[[str, str], bool] | None = None,
    limit: int = 200,
) -> dict[str, int]:
    """Requeue expired leases and republish queued jobs whose dispatch was lost."""

    active_engine = engine or get_engine()
    current = now or utcnow()
    settings = get_settings()
    counts = {"abandoned": 0, "published": 0, "publish_failed": 0}
    abandoned_ids: list[str] = []
    with Session(active_engine) as session:
        expired = session.exec(
            select(RecordingJob)
            .where(
                RecordingJob.status == JOB_RUNNING,
                or_(
                    RecordingJob.lease_expires_at.is_(None),
                    RecordingJob.lease_expires_at < current,
                ),
            )
            .limit(limit)
        ).all()
        for job in expired:
            job.status = JOB_QUEUED
            job.claim_token = None
            job.claimed_by = None
            job.lease_expires_at = None
            job.available_at = current
            job.last_error = "lease_expired"
            job.updated_at = current
            session.add(job)
            abandoned_ids.append(job.id)
            counts["abandoned"] += 1
        session.commit()
        grace = timedelta(seconds=max(5, settings.recording_recovery_interval_seconds))
        queued = session.exec(
            select(RecordingJob)
            .where(
                RecordingJob.status == JOB_QUEUED,
                RecordingJob.available_at <= current,
                or_(
                    RecordingJob.id.in_(abandoned_ids),
                    RecordingJob.updated_at <= current - grace,
                ),
            )
            .limit(limit)
        ).all()
    if publish is None:
        from app.recording_queue import publish_job

        publish = publish_job
    for job in queued:
        if publish(job.id, job.workspace_id):
            counts["published"] += 1
        else:
            counts["publish_failed"] += 1
    return counts


def process_start_job(
    job_id: str,
    workspace_id: str,
    *,
    engine=None,
    starter: Callable[..., RecordingStartResult] | None = None,
    worker_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Perform the carrier capture request for a durable start job.

    The policy is claimed before the network call, so duplicate delivery cannot
    start two recordings. A successful or ambiguous result durably enqueues
    retrieval in the same transaction; a definite failure is persisted so the
    call continues and the failure stays diagnosable.
    """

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
        job = session.get(RecordingJob, job_id)
        if job is None:
            return {"status": "rejected", "job_id": job_id}
        recording = session.get(CallRecording, job.recording_id)
        if recording is None:
            return _mark_job_succeeded(
                active_engine,
                job_id=job_id,
                workspace_id=workspace_id,
                token=token,
                now=current,
            )
        if recording.status in {"available", "deleted", "deletion_pending", "expired"} or (
            recording.provider_recording_sid
        ):
            return _mark_job_succeeded(
                active_engine,
                job_id=job_id,
                workspace_id=workspace_id,
                token=token,
                now=current,
            )
        policy = session.get(CallRecordingPolicy, recording.policy_id)
        if (
            policy is None
            or not policy.enabled
            or policy.status in {"disabled", "blocked", "withdrawn", "failed"}
        ):
            def stop(rec: CallRecording, _policy: CallRecordingPolicy | None) -> None:
                rec.status = "failed"
                rec.failure_reason = "policy_not_ready"

            return _mark_job_succeeded(
                active_engine,
                job_id=job_id,
                workspace_id=workspace_id,
                token=token,
                now=current,
                recording_update=stop,
            )
        call = session.get(Call, recording.call_id)
        number = session.get(PhoneNumber, call.phone_number_id) if call is not None else None
        # ``capture_started_at`` is set before the carrier request, so a re-claim
        # after a crash means a start may already have reached the carrier. Never
        # issue a second start; reconcile from the status callbacks instead.
        already_attempted = policy.capture_started_at is not None
        credentials = _resolve_credentials(session, recording)
        if credentials is None and call is not None and number is not None:
            from app.recordings import _recording_credentials

            credentials = _recording_credentials(session, call, number)
        if credentials is None:
            return _retry_or_fail(
                active_engine,
                job_id=job_id,
                workspace_id=workspace_id,
                token=token,
                now=current,
                error="carrier_credentials_unavailable",
                final_status="failed",
            )
        if not recording.provider_call_sid:
            recording.provider_call_sid = (
                (call.provider_call_id if call is not None else "") or ""
            ).strip()
            if not recording.provider_call_sid:
                return _retry_or_fail(
                    active_engine,
                    job_id=job_id,
                    workspace_id=workspace_id,
                    token=token,
                    now=current,
                    error="carrier_call_missing",
                    final_status="failed",
                )
        if not recording.account_sid:
            recording.account_sid = credentials.account_sid
        if recording.carrier_connection_id is None:
            recording.carrier_connection_id = credentials.connection_id
        from app.recordings import _status_callback_url

        try:
            callback_url = _status_callback_url(call)
        except CarrierUnavailableError:
            return _retry_or_fail(
                active_engine,
                job_id=job_id,
                workspace_id=workspace_id,
                token=token,
                now=current,
                error="callback_url_unavailable",
                final_status="failed",
            )
        recording.status = "requested"
        recording.failure_reason = ""
        recording.updated_at = current
        policy.capture_started_at = policy.capture_started_at or current
        policy.status = "started"
        policy.updated_at = current
        session.add(recording)
        session.add(policy)
        session.commit()
        recording_id = recording.id
        sid_for_network = recording.provider_call_sid

    if already_attempted:
        # A prior attempt may have reached the carrier; do not start again.
        outcome: dict[str, Any] = {
            "kind": "ambiguous",
            "error": "start_replay_ambiguous",
        }
    else:
        runner = starter or start_call_recording
        try:
            result = runner(
                credentials, sid_for_network, status_callback_url=callback_url
            )
        except CarrierAmbiguousError as exc:
            outcome = {
                "kind": "ambiguous",
                "error": f"start_ambiguous: {type(exc).__name__}",
            }
        except (CarrierAuthenticationError, CarrierRequestError) as exc:
            outcome = {"kind": "failed", "error": f"start_failed: {type(exc).__name__}"}
        except Exception as exc:  # noqa: BLE001 - never crash the worker
            outcome = {"kind": "failed", "error": f"start_error: {type(exc).__name__}"}
        else:
            outcome = {"kind": "started", "result": result}

    retrieve_ref: tuple[str, str] | None = None
    with TenantSession(active_engine, workspace_id=workspace_id) as session:
        job = session.get(RecordingJob, job_id, with_for_update=True)
        if job is None or job.status != JOB_RUNNING or job.claim_token != token:
            return {"status": "stale", "job_id": job_id}
        rec = session.get(CallRecording, recording_id)
        pol = session.get(CallRecordingPolicy, rec.policy_id) if rec is not None else None
        retrieve_job = None
        if rec is not None:
            if outcome["kind"] == "started":
                result = outcome["result"]
                rec.provider_recording_sid = result.recording_sid
                rec.status = "requested"
                rec.channels = result.channels[:8] or "dual"
                rec.track = result.track[:8] or "both"
                rec.duration_sec = result.duration_sec
                rec.failure_reason = ""
            elif outcome["kind"] == "ambiguous":
                rec.status = "requested"
                rec.failure_reason = "start_ambiguous"
            else:
                rec.status = "failed"
                rec.failure_reason = "recording_start_failed"
            rec.updated_at = current
            session.add(rec)
        if pol is not None:
            pol.capture_started_at = pol.capture_started_at or current
            if outcome["kind"] in {"started", "ambiguous"}:
                pol.status = "started"
            elif outcome["kind"] == "failed":
                pol.status = "failed"
                pol.blocked_reason = "recording_start_failed"
            pol.updated_at = current
            session.add(pol)
        if rec is not None:
            if outcome["kind"] in {"started", "ambiguous"} and rec.status != "deleted":
                from app.recordings import _enqueue_retrieve

                retrieve_job = _enqueue_retrieve(session, rec, now=current)
            elif outcome["kind"] == "failed":
                rec.status = "failed"
                rec.failure_reason = "recording_start_failed"
                session.add(rec)
        job.claim_token = None
        job.claimed_by = None
        job.lease_expires_at = None
        job.updated_at = current
        job.status = JOB_SUCCEEDED if outcome["kind"] in {"started", "ambiguous"} else JOB_FAILED
        job.last_error = (
            "" if outcome["kind"] == "started" else str(outcome.get("error", ""))[:240]
        )
        job.available_at = current
        session.add(job)
        session.commit()
        result_payload: dict[str, Any] = {
            "status": "started" if outcome["kind"] == "started" else outcome["kind"],
            "job_id": job.id,
            "recording_id": job.recording_id,
            "error": job.last_error,
        }
        if retrieve_job is not None:
            result_payload["retrieve_job_id"] = retrieve_job.id
            retrieve_ref = (retrieve_job.id, retrieve_job.workspace_id)
        else:
            retrieve_ref = None
    if retrieve_ref is not None:
        from app.recording_queue import publish_job

        publish_job(*retrieve_ref)
    return result_payload


def process_recording_job(
    job_id: str,
    workspace_id: str,
    *,
    engine=None,
    storage=None,
    downloader: Callable[..., bytes] | None = None,
    deleter: Callable[..., bool] | None = None,
    worker_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Dispatch one durable job by its persisted kind."""

    active_engine = engine or get_engine()
    with Session(active_engine) as session:
        job = session.get(RecordingJob, job_id)
        if job is None or job.workspace_id != workspace_id:
            return {"status": "rejected", "job_id": job_id}
        kind = job.kind
    if kind == "delete":
        return process_delete_job(
            job_id,
            workspace_id,
            engine=active_engine,
            storage=storage,
            deleter=deleter,
            worker_id=worker_id,
            now=now,
        )
    if kind == "start":
        return process_start_job(
            job_id,
            workspace_id,
            engine=active_engine,
            worker_id=worker_id,
            now=now,
        )
    return process_job(
        job_id,
        workspace_id,
        engine=active_engine,
        storage=storage,
        downloader=downloader,
        worker_id=worker_id,
        now=now,
    )


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    parser = argparse.ArgumentParser(description="OneOne recording job maintenance")
    parser.add_argument(
        "command",
        choices=["recover", "retention"],
        nargs="?",
        default="recover",
    )
    args = parser.parse_args()
    if args.command == "retention":
        from app.recordings import expire_recordings

        print(json.dumps(expire_recordings(), sort_keys=True))
    else:
        print(json.dumps(recover_jobs(), sort_keys=True))


if __name__ == "__main__":
    main()
