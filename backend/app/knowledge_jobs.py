"""Durable knowledge job lifecycle: enqueue, claim, execute, recover, clean up.

The database row is the source of truth. Celery messages only reference a job
and workspace. A worker claims with a conditional update, processes outside the
claim transaction, then finalizes with the claim token, job status and document
revision all checked under a row lock.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import and_, or_, update
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from app.core.config import get_settings
from app.core.db import TenantSession, get_engine
from app.embeddings import (
    EmbeddingDimensionMismatchError,
    EmbeddingProviderError,
    EmbeddingUnavailableError,
)
from app.ingestion import (
    IngestionError,
    UrlFetchError,
    extract_upload,
    fetch_url_text,
)
from app.knowledge import IndexBuild, NoIndexableTextError, build_index, install_index
from app.knowledge_indexes import (
    cleanup_versions,
    recover_index_jobs,
    request_index_build,
    touch_index,
)
from app.knowledge_queue import publish_index_job, publish_job
from app.models import (
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeJob,
    KnowledgeSourceCleanup,
    utcnow,
)
from app.storage import SourceMissingError, StorageError, get_storage

logger = logging.getLogger("oneone.knowledge.jobs")

TERMINAL_STATUSES = ("completed", "failed")


def _utc(value: datetime) -> datetime:
    """Normalize SQLite's naive datetimes for in-process comparisons."""

    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class JobNotFoundError(LookupError):
    pass


class JobNotRetryableError(ValueError):
    pass


class JobSourceMissingError(ValueError):
    pass


def new_job_id() -> str:
    return f"job_{uuid4().hex}"


def _max_attempts() -> int:
    return get_settings().knowledge_job_max_attempts


def _lease_seconds() -> int:
    return get_settings().knowledge_job_lease_seconds


def _backoff_seconds(attempts: int) -> int:
    base = max(1, get_settings().knowledge_job_retry_backoff_seconds)
    return min(3600, base * (2 ** max(0, attempts - 1)))


def _safe_message(exc: BaseException, *, permanent: bool) -> str:
    if isinstance(exc, UrlFetchError):
        message = str(exc)
    elif isinstance(
        exc,
        (
            NoIndexableTextError,
            EmbeddingUnavailableError,
            EmbeddingDimensionMismatchError,
            SourceMissingError,
            IngestionError,
        ),
    ):
        message = str(exc)
    elif isinstance(exc, EmbeddingProviderError):
        message = "The embedding provider is temporarily unavailable"
    elif isinstance(exc, StorageError):
        message = "Source material could not be read"
    else:
        message = (
            "The source could not be processed"
            if permanent
            else "Knowledge indexing failed temporarily"
        )
    cleaned = " ".join(str(message).split())
    return cleaned[:500] or "Knowledge indexing failed"


def _is_permanent(exc: BaseException) -> bool:
    if isinstance(exc, NoIndexableTextError):
        return True
    if isinstance(exc, UrlFetchError):
        status = exc.status_code
        return status is not None and 400 <= status < 500 and status not in {408, 425, 429}
    if isinstance(exc, IngestionError):
        return True
    if isinstance(exc, SourceMissingError):
        return True
    if isinstance(exc, (EmbeddingUnavailableError, EmbeddingDimensionMismatchError)):
        return True
    if isinstance(exc, EmbeddingProviderError):
        return False
    if isinstance(exc, StorageError):
        return False
    return False


def create_job(
    session: Session,
    *,
    workspace_id: str,
    document_id: str,
    operation: str,
    document_revision: int,
    source_kind: str = "document",
    source_text: str | None = None,
    source_path: str | None = None,
    source_name: str | None = None,
    source_url: str | None = None,
    max_attempts: int | None = None,
    now: datetime | None = None,
) -> KnowledgeJob:
    created = now or utcnow()
    job = KnowledgeJob(
        id=new_job_id(),
        workspace_id=workspace_id,
        document_id=document_id,
        operation=operation,
        status="queued",
        document_revision=document_revision,
        source_kind=source_kind,
        source_text=source_text,
        source_path=source_path,
        source_name=source_name,
        source_url=source_url,
        attempts=0,
        max_attempts=max_attempts or _max_attempts(),
        available_at=created,
        created_at=created,
        updated_at=created,
    )
    session.add(job)
    return job


def _locked_document(session: Session, document_id: str) -> KnowledgeDocument | None:
    return session.exec(
        select(KnowledgeDocument)
        .where(KnowledgeDocument.id == document_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()


def _locked_job(session: Session, job_id: str) -> KnowledgeJob | None:
    return session.exec(
        select(KnowledgeJob)
        .where(KnowledgeJob.id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()


def _touch_document_failure(
    session: Session,
    job: KnowledgeJob,
    now: datetime,
) -> None:
    document = _locked_document(session, job.document_id)
    if document is None or document.revision != job.document_revision:
        return
    if document.status != "indexed" or document.chunks_count == 0:
        document.status = "failed"
        document.updated_at = now
        session.add(document)


def _fail_job_in_session(
    session: Session,
    job: KnowledgeJob,
    *,
    message: str,
    now: datetime,
    touch_document: bool,
) -> None:
    job.status = "failed"
    job.error = message[:500]
    job.finished_at = now
    job.updated_at = now
    job.claim_token = None
    job.locked_by = None
    job.lease_expires_at = None
    session.add(job)
    if touch_document:
        _touch_document_failure(session, job, now)


def claim_job(
    session: TenantSession,
    *,
    job_id: str,
    workspace_id: str,
    worker_id: str,
    now: datetime,
) -> str | None:
    """Atomically claim queued work or an expired lease. Returns a claim token."""

    job = session.get(KnowledgeJob, job_id)
    if job is None or job.workspace_id != workspace_id:
        return None
    # All mutations lock document before job, matching edits/deletion/finalization.
    document = _locked_document(session, job.document_id)
    if document is None:
        return None
    token = f"claim_{uuid4().hex}"
    lease = now + timedelta(seconds=_lease_seconds())
    statement = (
        update(KnowledgeJob)
        .where(
            KnowledgeJob.id == job_id,
            KnowledgeJob.workspace_id == workspace_id,
            KnowledgeJob.attempts < KnowledgeJob.max_attempts,
            or_(
                and_(
                    KnowledgeJob.status == "queued",
                    KnowledgeJob.available_at <= now,
                ),
                and_(
                    KnowledgeJob.status == "running",
                    or_(
                        KnowledgeJob.lease_expires_at.is_(None),
                        KnowledgeJob.lease_expires_at < now,
                    ),
                ),
            ),
        )
        .values(
            status="running",
            attempts=KnowledgeJob.attempts + 1,
            claim_token=token,
            locked_by=worker_id,
            lease_expires_at=lease,
            started_at=now,
            finished_at=None,
            error="",
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    result = session.execute(statement)
    session.commit()
    if result.rowcount == 1:
        return token

    _locked_document(session, document.id)
    job = _locked_job(session, job_id)
    if (
        job is not None
        and job.workspace_id == workspace_id
        and job.status in {"queued", "running"}
        and job.attempts >= job.max_attempts
        and (
            job.status == "queued"
            or job.lease_expires_at is None
            or _utc(job.lease_expires_at) < _utc(now)
        )
    ):
        _fail_job_in_session(
            session,
            job,
            message="Retry limit reached before the work could complete",
            now=now,
            touch_document=True,
        )
        session.commit()
    return None


def _source_snapshot(job: KnowledgeJob, document: KnowledgeDocument | None) -> dict[str, Any]:
    return {
        "document_id": job.document_id,
        "document_revision": job.document_revision,
        "source_kind": job.source_kind,
        "source_text": job.source_text,
        "source_path": job.source_path,
        "source_name": job.source_name,
        "source_url": job.source_url,
        "document_content": document.content if document is not None else None,
    }


def _resolve_source(
    snapshot: dict[str, Any],
    *,
    workspace_id: str,
    storage,
) -> str:
    kind = snapshot["source_kind"]
    if kind == "text":
        return snapshot["source_text"] or ""
    if kind == "document":
        if snapshot["document_content"] is None:
            raise SourceMissingError("The document is no longer available")
        return snapshot["document_content"]
    if kind == "upload":
        if not snapshot["source_path"]:
            raise SourceMissingError("Source material is no longer available")
        data = storage.read(workspace_id, snapshot["source_path"])
        text, _document_type = extract_upload(
            snapshot["source_name"] or snapshot["source_path"], data
        )
        return text
    if kind == "url":
        if not snapshot["source_url"]:
            raise IngestionError("The URL source is missing")
        return fetch_url_text(snapshot["source_url"])
    raise IngestionError("Unsupported knowledge job source")


def _finalize(
    engine: Engine,
    *,
    job_id: str,
    workspace_id: str,
    claim_token: str,
    build: IndexBuild,
    now: datetime,
) -> tuple[str, str | None]:
    with TenantSession(engine, workspace_id=workspace_id) as session:
        source = session.get(KnowledgeJob, job_id)
        if source is None:
            return "missing", None
        document = _locked_document(session, source.document_id)
        job = _locked_job(session, job_id)
        if job is None:
            return "missing", None
        if job.status != "running" or job.claim_token != claim_token:
            return "lost_claim", None

        if document is None:
            _fail_job_in_session(
                session,
                job,
                message="The document was deleted before indexing finished",
                now=now,
                touch_document=False,
            )
            session.commit()
            return "stale", None

        if document.revision != job.document_revision:
            _fail_job_in_session(
                session,
                job,
                message="Superseded by a newer document revision",
                now=now,
                touch_document=False,
            )
            session.commit()
            return "stale", None

        install_index(session, document, build)
        touch_index(session, workspace_id, now=now)
        index_job, _created = request_index_build(
            session,
            workspace_id=workspace_id,
            requested_by="document_job",
            reason="document_indexed",
            now=now,
        )
        publish_index_id = index_job.id if index_job.status == "queued" else None
        job.status = "completed"
        job.error = ""
        job.finished_at = now
        job.updated_at = now
        job.claim_token = None
        job.locked_by = None
        job.lease_expires_at = None
        session.add(job)
        session.commit()
        return "completed", publish_index_id


def _record_failure(
    engine: Engine,
    *,
    job_id: str,
    workspace_id: str,
    claim_token: str,
    exc: BaseException,
    permanent: bool,
    now: datetime,
    publish: Callable[[str, str], bool] | None = None,
) -> str:
    message = _safe_message(exc, permanent=permanent)
    requeued = False
    with TenantSession(engine, workspace_id=workspace_id) as session:
        source = session.get(KnowledgeJob, job_id)
        if source is None:
            return "missing"
        _locked_document(session, source.document_id)
        job = _locked_job(session, job_id)
        if job is None or job.status != "running" or job.claim_token != claim_token:
            return job.status if job is not None else "missing"

        job.error = message
        job.updated_at = now
        job.claim_token = None
        job.locked_by = None
        job.lease_expires_at = None
        if permanent or job.attempts >= job.max_attempts:
            job.status = "failed"
            job.finished_at = now
            _touch_document_failure(session, job, now)
        else:
            job.status = "queued"
            job.available_at = now + timedelta(seconds=_backoff_seconds(job.attempts))
            job.dispatched_at = None
            requeued = True
        session.add(job)
        session.commit()
        status = job.status

    if requeued:
        publisher = publish or publish_job
        publisher(job_id, workspace_id)
    return status


def schedule_source_cleanup(
    session: Session,
    *,
    workspace_id: str,
    storage_key: str,
    document_id: str | None = None,
    job_id: str | None = None,
    now: datetime | None = None,
) -> KnowledgeSourceCleanup:
    """Upsert a durable source-file deletion intent. Never commits or touches storage.

    The row commits with the database change that removed the object's last
    reference, so a rollback preserves the bytes, a crash before the worker runs
    is recoverable, and a transient storage failure can be retried. There is at
    most one row per workspace and storage key.
    """

    current = now or utcnow()
    cleanup = session.exec(
        select(KnowledgeSourceCleanup).where(
            KnowledgeSourceCleanup.workspace_id == workspace_id,
            KnowledgeSourceCleanup.storage_key == storage_key,
        )
    ).first()
    if cleanup is None:
        cleanup = KnowledgeSourceCleanup(
            workspace_id=workspace_id,
            storage_key=storage_key,
            document_id=document_id,
            job_id=job_id,
            status="pending",
            attempts=0,
            last_error="",
            available_at=current,
            created_at=current,
            updated_at=current,
        )
    else:
        # A fresh intent clears its retry budget; the object is eligible again.
        cleanup.status = "pending"
        cleanup.attempts = 0
        cleanup.last_error = ""
        cleanup.available_at = current
        cleanup.updated_at = current
        if document_id is not None:
            cleanup.document_id = document_id
        if job_id is not None:
            cleanup.job_id = job_id
    session.add(cleanup)
    return cleanup


def _other_jobs_reference_source(
    session: Session,
    *,
    workspace_id: str,
    storage_key: str,
    exclude_document_id: str,
) -> bool:
    """True when a job outside ``exclude_document_id`` still needs this object."""

    return (
        session.exec(
            select(KnowledgeJob).where(
                KnowledgeJob.workspace_id == workspace_id,
                KnowledgeJob.source_path == storage_key,
                KnowledgeJob.document_id != exclude_document_id,
            )
        ).first()
        is not None
    )


def _cleanup_completed_source(
    *,
    engine: Engine,
    workspace_id: str,
    job_id: str,
    storage,
) -> None:
    acted = False
    try:
        with TenantSession(engine, workspace_id=workspace_id) as session:
            source = session.get(KnowledgeJob, job_id)
            if source is None:
                return
            _locked_document(session, source.document_id)
            job = _locked_job(session, job_id)
            if job is None or job.status != "completed" or not job.source_path:
                return
            acted = _delete_terminal_source(session, job)
            session.commit()
    except Exception as exc:  # noqa: BLE001 - cleanup is retried by the worker/retention command
        logger.warning(
            "Knowledge source cleanup scheduling failed job=%s error=%s",
            job_id,
            type(exc).__name__,
        )
        return

    if not acted:
        return
    # Opportunistic fast path: the scheduling transaction is committed, so an
    # immediate worker pass can remove the bytes now. If it cannot run, the
    # committed row is retried later and the completed job is unaffected.
    try:
        run_source_cleanups(engine=engine, storage=storage)
    except Exception as exc:  # noqa: BLE001 - best effort, never fails the job
        logger.warning(
            "Knowledge source cleanup run failed job=%s error=%s",
            job_id,
            type(exc).__name__,
        )


def _delete_terminal_source(session: Session, job: KnowledgeJob) -> bool:
    """Document lock serializes retries and retention of a shared upload source.

    When every referencing job is terminal, schedule a durable cleanup and drop
    the path from each row. Physical deletion belongs to ``run_source_cleanups``
    and therefore happens outside the database transaction.
    """

    if not job.source_path:
        return False
    references = session.exec(
        select(KnowledgeJob).where(KnowledgeJob.source_path == job.source_path)
    ).all()
    if any(row.status not in TERMINAL_STATUSES for row in references):
        return False
    schedule_source_cleanup(
        session,
        workspace_id=job.workspace_id,
        storage_key=job.source_path,
        document_id=job.document_id,
        job_id=job.id,
    )
    for row in references:
        row.source_path = None
        session.add(row)
    return True


def delete_document_records(session: Session, document: KnowledgeDocument) -> dict[str, int]:
    """Caller holds the document lock; file removal is scheduled durably.

    Deleting rows never unlinks bytes. A cleanup is scheduled only when no other
    job in the workspace still references the same uploaded source, so a file a
    live retry may still read is never removed.
    """

    workspace_id = document.workspace_id
    jobs = session.exec(select(KnowledgeJob).where(KnowledgeJob.document_id == document.id)).all()
    scheduled: set[str] = set()
    for job in jobs:
        if not job.source_path or job.source_path in scheduled:
            continue
        if _other_jobs_reference_source(
            session,
            workspace_id=workspace_id,
            storage_key=job.source_path,
            exclude_document_id=document.id,
        ):
            continue
        schedule_source_cleanup(
            session,
            workspace_id=workspace_id,
            storage_key=job.source_path,
            document_id=document.id,
            job_id=job.id,
        )
        scheduled.add(job.source_path)
    chunks = session.exec(
        select(KnowledgeChunk).where(KnowledgeChunk.document_id == document.id)
    ).all()
    for row in [*jobs, *chunks]:
        session.delete(row)
    session.flush()
    session.delete(document)
    return {
        "knowledge_jobs": len(jobs),
        "knowledge_chunks": len(chunks),
        "knowledge_documents": 1,
        "knowledge_source_cleanups": len(scheduled),
    }


def process_job(
    job_id: str,
    workspace_id: str,
    *,
    engine: Engine | None = None,
    worker_id: str | None = None,
    storage=None,
    index_builder: Callable[[str], IndexBuild] | None = None,
    publish: Callable[[str, str], bool] | None = None,
    publish_index: Callable[[str, str], bool] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Process one job. Safe for repeated delivery and cross-workspace rejection."""

    active_engine = engine or get_engine()
    active_storage = storage or get_storage()
    builder = index_builder or build_index
    worker = worker_id or f"{os.getpid()}-{uuid4().hex[:8]}"
    started_at = now or utcnow()

    with TenantSession(active_engine, workspace_id=workspace_id) as session:
        job = session.get(KnowledgeJob, job_id)
        if job is None or job.workspace_id != workspace_id:
            return {"status": "rejected", "reason": "job_not_found"}
        if session.get(KnowledgeDocument, job.document_id) is None:
            return {"status": "rejected", "reason": "document_not_found"}
        if job.status in TERMINAL_STATUSES:
            return {"status": job.status, "reason": "terminal"}

        claim_token = claim_job(
            session,
            job_id=job_id,
            workspace_id=workspace_id,
            worker_id=worker,
            now=started_at,
        )
        if claim_token is None:
            current = session.get(KnowledgeJob, job_id)
            return {
                "status": current.status if current is not None else "missing",
                "reason": "not_claimed",
            }

        job = session.get(KnowledgeJob, job_id)
        if job is None:
            return {"status": "missing", "reason": "job_not_found"}
        document = session.get(KnowledgeDocument, job.document_id)
        snapshot = _source_snapshot(job, document)

    try:
        text = _resolve_source(
            snapshot,
            workspace_id=workspace_id,
            storage=active_storage,
        )
        build = builder(text)
    except Exception as exc:  # noqa: BLE001 - classified into permanent/transient
        permanent = _is_permanent(exc)
        status = _record_failure(
            active_engine,
            job_id=job_id,
            workspace_id=workspace_id,
            claim_token=claim_token,
            exc=exc,
            permanent=permanent,
            now=utcnow(),
            publish=publish,
        )
        return {
            "status": status,
            "reason": "permanent_error" if permanent else "retry_scheduled",
        }

    try:
        result, index_job_id = _finalize(
            active_engine,
            job_id=job_id,
            workspace_id=workspace_id,
            claim_token=claim_token,
            build=build,
            now=utcnow(),
        )
    except Exception as exc:  # noqa: BLE001 - finalization failures are retryable
        status = _record_failure(
            active_engine,
            job_id=job_id,
            workspace_id=workspace_id,
            claim_token=claim_token,
            exc=exc,
            permanent=False,
            now=utcnow(),
            publish=publish,
        )
        return {"status": status, "reason": "finalization_error"}

    if index_job_id:
        (publish_index or publish_index_job)(index_job_id, workspace_id)
    if result == "completed" and snapshot["source_kind"] == "upload":
        _cleanup_completed_source(
            engine=active_engine,
            workspace_id=workspace_id,
            job_id=job_id,
            storage=active_storage,
        )
    return {"status": result}


def retry_job(
    session: Session,
    *,
    job_id: str,
    storage=None,
    now: datetime | None = None,
) -> KnowledgeJob:
    """Create a fresh attempt for a failed job without reusing its old row."""

    failed = session.get(KnowledgeJob, job_id)
    if failed is None:
        raise JobNotFoundError("Job not found")
    if failed.status != "failed":
        raise JobNotRetryableError("Only failed jobs can be retried")
    document = _locked_document(session, failed.document_id)
    if document is None:
        raise JobNotFoundError("The document for this job no longer exists")
    failed = _locked_job(session, job_id)
    if failed is None or failed.status != "failed":
        raise JobNotRetryableError("Only failed jobs can be retried")
    if failed.document_revision != document.revision:
        raise JobNotRetryableError(
            "The document changed after this job failed; reindex the current document"
        )
    if failed.source_kind == "upload":
        active_storage = storage or get_storage()
        if not failed.source_path or not active_storage.exists(
            failed.workspace_id, failed.source_path
        ):
            raise JobSourceMissingError(
                "The uploaded source is no longer available; upload it again"
            )

    created = now or utcnow()
    document.revision += 1
    document.updated_at = created
    if document.status == "failed" and document.chunks_count == 0:
        document.status = "processing"
    session.add(document)

    job = create_job(
        session,
        workspace_id=failed.workspace_id,
        document_id=failed.document_id,
        operation=failed.operation,
        document_revision=document.revision,
        source_kind=failed.source_kind,
        source_text=failed.source_text,
        source_path=failed.source_path,
        source_name=failed.source_name,
        source_url=failed.source_url,
        max_attempts=failed.max_attempts,
        now=created,
    )
    session.commit()
    session.refresh(job)
    return job


def recover_jobs(
    engine: Engine | None = None,
    *,
    now: datetime | None = None,
    publish: Callable[[str, str], bool] | None = None,
    limit: int = 200,
) -> dict[str, int]:
    """Requeue abandoned leases and re-publish queued work whose dispatch was lost."""

    active_engine = engine or get_engine()
    publisher = publish or publish_job
    current = now or utcnow()
    settings = get_settings()
    counts = {"abandoned": 0, "requeued": 0, "published": 0, "publish_failed": 0}

    with Session(active_engine) as meta:
        abandoned = meta.exec(
            select(KnowledgeJob)
            .where(
                KnowledgeJob.status == "running",
                or_(
                    KnowledgeJob.lease_expires_at.is_(None),
                    KnowledgeJob.lease_expires_at < current,
                ),
            )
            .limit(limit)
        ).all()

    for job_id, workspace_id in [(job.id, job.workspace_id) for job in abandoned]:
        with TenantSession(active_engine, workspace_id=workspace_id) as session:
            source = session.get(KnowledgeJob, job_id)
            if source is None:
                continue
            _locked_document(session, source.document_id)
            job = _locked_job(session, job_id)
            if job is None or job.status != "running":
                continue
            if job.lease_expires_at is not None and _utc(job.lease_expires_at) >= _utc(current):
                continue
            counts["abandoned"] += 1
            if job.attempts >= job.max_attempts:
                _fail_job_in_session(
                    session,
                    job,
                    message=(
                        "Worker stopped before the work completed and the retry limit was reached"
                    ),
                    now=current,
                    touch_document=True,
                )
            else:
                job.status = "queued"
                job.available_at = current
                job.dispatched_at = None
                job.claim_token = None
                job.locked_by = None
                job.lease_expires_at = None
                job.error = "Worker stopped before completion; retrying"
                job.updated_at = current
                session.add(job)
                counts["requeued"] += 1
            session.commit()

    grace = timedelta(seconds=max(1, settings.knowledge_dispatch_grace_seconds))
    with Session(active_engine) as meta:
        queued = meta.exec(
            select(KnowledgeJob)
            .where(
                KnowledgeJob.status == "queued",
                KnowledgeJob.available_at <= current,
                or_(
                    KnowledgeJob.dispatched_at.is_(None),
                    KnowledgeJob.dispatched_at < current - grace,
                ),
            )
            .limit(limit)
        ).all()

    for job_id, workspace_id in [(job.id, job.workspace_id) for job in queued]:
        try:
            delivered = publisher(job_id, workspace_id)
        except Exception as exc:  # noqa: BLE001 - recovery keeps retrying
            logger.warning(
                "Knowledge recovery publish failed job=%s error=%s",
                job_id,
                type(exc).__name__,
            )
            delivered = False
        if not delivered:
            counts["publish_failed"] += 1
            continue
        counts["published"] += 1
        with TenantSession(active_engine, workspace_id=workspace_id) as session:
            job = session.get(KnowledgeJob, job_id)
            if job is not None and job.status == "queued":
                job.dispatched_at = current
                job.updated_at = current
                session.add(job)
                session.commit()
    return counts


def cleanup_jobs(
    engine: Engine | None = None,
    *,
    now: datetime | None = None,
    retention_days: int | None = None,
    storage=None,
) -> dict[str, int]:
    """Remove terminal job rows and schedule retained upload sources for deletion.

    ``storage`` is accepted for backward compatibility; bytes are removed by
    :func:`run_source_cleanups`, not here.
    """

    active_engine = engine or get_engine()
    current = now or utcnow()
    days = (
        retention_days
        if retention_days is not None
        else get_settings().knowledge_job_retention_days
    )
    cutoff = current - timedelta(days=max(1, days))
    counts = {"jobs": 0, "sources": 0}

    with Session(active_engine) as meta:
        expired = meta.exec(
            select(KnowledgeJob).where(
                KnowledgeJob.status.in_(TERMINAL_STATUSES),
                KnowledgeJob.updated_at < cutoff,
            )
        ).all()

    for job_id, workspace_id, document_id in [
        (job.id, job.workspace_id, job.document_id) for job in expired
    ]:
        with TenantSession(active_engine, workspace_id=workspace_id) as session:
            _locked_document(session, document_id)
            job = _locked_job(session, job_id)
            if (
                job is not None
                and job.status in TERMINAL_STATUSES
                and _utc(job.updated_at) < _utc(cutoff)
            ):
                if _delete_terminal_source(session, job):
                    counts["sources"] += 1
                session.delete(job)
                session.commit()
                counts["jobs"] += 1
    return counts


def _source_object_gone(storage, workspace_id: str, storage_key: str) -> bool:
    """True when the backend reports the object absent (a missing file is success)."""

    try:
        return not storage.exists(workspace_id, storage_key)
    except Exception:  # noqa: BLE001 - an unreadable backend is not proof of removal
        return False


def _delete_source_object(
    storage, workspace_id: str, storage_key: str
) -> BaseException | None:
    """Delete one object, returning a failure to retry or ``None`` on success."""

    try:
        storage.delete(workspace_id, storage_key)
        return None
    except SourceMissingError:
        return None
    except StorageError as exc:
        return None if _source_object_gone(storage, workspace_id, storage_key) else exc
    except Exception as exc:  # noqa: BLE001 - any backend failure is retryable
        return exc


def _cleanup_error_message(exc: BaseException) -> str:
    text = " ".join(str(exc).split()) or "Source cleanup failed"
    return text[:500]


def run_source_cleanups(
    engine: Engine | None = None,
    *,
    now: datetime | None = None,
    storage=None,
    limit: int = 200,
) -> dict[str, int]:
    """Delete scheduled source objects. Idempotent and safe to retry.

    A missing object counts as success, so a worker that unlinked bytes but died
    before acknowledging still completes the row. Transient storage failures
    retry with exponential backoff; exhausting the budget marks the row
    ``failed`` for an operator to retry explicitly.

    Physical deletion runs outside any database transaction: the candidate row
    is read (not locked) first, the bytes are removed with no open transaction,
    and only then is the outcome recorded under a short row lock. A slow or hung
    storage backend therefore cannot hold a database lock, and concurrent
    workers remain safe because a missing object is success.
    """

    active_engine = engine or get_engine()
    active_storage = storage or get_storage()
    current = now or utcnow()
    max_attempts = _max_attempts()
    counts = {"completed": 0, "pending": 0, "failed": 0, "retried": 0}

    with Session(active_engine) as meta:
        due = meta.exec(
            select(
                KnowledgeSourceCleanup.id,
                KnowledgeSourceCleanup.workspace_id,
                KnowledgeSourceCleanup.storage_key,
            )
            .where(
                KnowledgeSourceCleanup.status == "pending",
                KnowledgeSourceCleanup.available_at <= current,
            )
            .order_by(KnowledgeSourceCleanup.available_at)
            .limit(limit)
        ).all()
        candidates = [
            (row_id, workspace_id, storage_key)
            for row_id, workspace_id, storage_key in due
        ]

    for cleanup_id, workspace_id, storage_key in candidates:
        # No transaction is open while the bytes are unlinked.
        failure = _delete_source_object(active_storage, workspace_id, storage_key)
        with TenantSession(active_engine, workspace_id=workspace_id) as session:
            cleanup = session.exec(
                select(KnowledgeSourceCleanup)
                .where(KnowledgeSourceCleanup.id == cleanup_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).first()
            if cleanup is None:
                continue
            cleanup.updated_at = current
            if failure is None:
                # The object is gone. A concurrent worker may already have
                # completed the row; only count a real transition.
                if cleanup.status != "completed":
                    cleanup.status = "completed"
                    cleanup.last_error = ""
                    counts["completed"] += 1
            elif cleanup.status == "pending":
                cleanup.attempts += 1
                cleanup.last_error = _cleanup_error_message(failure)
                if cleanup.attempts >= max_attempts:
                    cleanup.status = "failed"
                    counts["failed"] += 1
                else:
                    cleanup.status = "pending"
                    cleanup.available_at = current + timedelta(
                        seconds=_backoff_seconds(cleanup.attempts)
                    )
                    counts["retried"] += 1
            else:
                # Another worker already parked or completed the row; leave it.
                continue
            session.add(cleanup)
            session.commit()

    with Session(active_engine) as meta:
        counts["pending"] = len(
            meta.exec(
                select(KnowledgeSourceCleanup).where(
                    KnowledgeSourceCleanup.status == "pending"
                )
            ).all()
        )
    return counts


def retry_source_cleanup(
    session: Session,
    cleanup_id: int,
    *,
    now: datetime | None = None,
) -> KnowledgeSourceCleanup:
    """Operator retry: make a failed/pending row eligible again immediately.

    The retry budget is reset because an operator retry is an explicit signal
    that the transient condition has cleared; keeping an exhausted count would
    re-fail a poisoned row before it was actually attempted again.
    """

    current = now or utcnow()
    cleanup = session.exec(
        select(KnowledgeSourceCleanup)
        .where(KnowledgeSourceCleanup.id == cleanup_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if cleanup is None:
        raise LookupError("Source cleanup not found")
    cleanup.status = "pending"
    cleanup.attempts = 0
    cleanup.last_error = ""
    cleanup.available_at = current
    cleanup.updated_at = current
    session.add(cleanup)
    return cleanup


def source_cleanup_progress(session: Session) -> dict[str, int]:
    """Report pending/failed cleanup depth and the oldest pending age."""

    pending = session.exec(
        select(KnowledgeSourceCleanup).where(KnowledgeSourceCleanup.status == "pending")
    ).all()
    failed = session.exec(
        select(KnowledgeSourceCleanup).where(KnowledgeSourceCleanup.status == "failed")
    ).all()
    oldest = min((_utc(row.created_at) for row in pending), default=None)
    age = 0 if oldest is None else max(0, int((utcnow() - oldest).total_seconds()))
    return {
        "pending": len(pending),
        "failed": len(failed),
        "oldest_pending_seconds": age,
    }


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Knowledge job recovery and retention")
    subparsers = parser.add_subparsers(dest="command", required=True)
    recover = subparsers.add_parser("recover", help="requeue and publish pending jobs")
    recover.add_argument("--loop", action="store_true", help="run continuously")
    recover.add_argument("--interval", type=int, default=None)
    cleanup = subparsers.add_parser("cleanup", help="delete expired terminal jobs/sources")
    cleanup.add_argument("--retention-days", type=int, default=None)
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    if args.command == "recover":
        interval = args.interval or get_settings().knowledge_recovery_interval_seconds
        while True:
            print(
                json.dumps(
                    {
                        "documents": recover_jobs(),
                        "index_versions": recover_index_jobs(),
                        "source_cleanups": run_source_cleanups(),
                    },
                    sort_keys=True,
                ),
                flush=True,
            )
            if not args.loop:
                return 0
            time.sleep(max(1, interval))
    if args.command == "cleanup":
        print(
            json.dumps(
                {
                    "jobs": cleanup_jobs(retention_days=args.retention_days),
                    "index_versions": cleanup_versions(
                        retention_days=args.retention_days
                    ),
                    "source_cleanups": run_source_cleanups(),
                },
                sort_keys=True,
            ),
            flush=True,
        )
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(_main())
