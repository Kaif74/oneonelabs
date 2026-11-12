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
from app.models import KnowledgeChunk, KnowledgeDocument, KnowledgeJob, utcnow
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


def _cleanup_completed_source(
    *,
    engine: Engine,
    workspace_id: str,
    job_id: str,
    storage,
) -> None:
    try:
        with TenantSession(engine, workspace_id=workspace_id) as session:
            source = session.get(KnowledgeJob, job_id)
            if source is None:
                return
            _locked_document(session, source.document_id)
            job = _locked_job(session, job_id)
            if job is None or job.status != "completed" or not job.source_path:
                return
            _delete_terminal_source(session, job, storage)
            session.commit()
    except Exception as exc:  # noqa: BLE001 - cleanup is retried by the retention command
        logger.warning(
            "Knowledge source cleanup failed job=%s error=%s",
            job_id,
            type(exc).__name__,
        )


def _delete_terminal_source(session: Session, job: KnowledgeJob, storage) -> bool:
    """Document lock serializes retries and retention of a shared upload source."""
    if not job.source_path:
        return False
    references = session.exec(
        select(KnowledgeJob).where(KnowledgeJob.source_path == job.source_path)
    ).all()
    if any(row.status not in TERMINAL_STATUSES for row in references):
        return False
    storage.delete(job.workspace_id, job.source_path)
    for row in references:
        row.source_path = None
        session.add(row)
    return True


def delete_document_records(session: Session, document: KnowledgeDocument) -> dict[str, int]:
    """Caller holds the document lock; storage errors retain rows for a retry."""
    storage = get_storage()
    jobs = session.exec(select(KnowledgeJob).where(KnowledgeJob.document_id == document.id)).all()
    for job in jobs:
        if job.source_path:
            storage.delete(job.workspace_id, job.source_path)
    chunks = session.exec(
        select(KnowledgeChunk).where(KnowledgeChunk.document_id == document.id)
    ).all()
    for row in [*jobs, *chunks]:
        session.delete(row)
    session.flush()
    session.delete(document)
    return {"knowledge_jobs": len(jobs), "knowledge_chunks": len(chunks), "knowledge_documents": 1}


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
    """Remove terminal job rows and retained upload sources past the cutoff."""

    active_engine = engine or get_engine()
    active_storage = storage or get_storage()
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
                try:
                    if _delete_terminal_source(session, job, active_storage):
                        counts["sources"] += 1
                except StorageError as exc:
                    logger.warning(
                        "Knowledge retention source cleanup failed job=%s error=%s",
                        job_id,
                        type(exc).__name__,
                    )
                    continue  # Retain the source key so cleanup can be retried.
                session.delete(job)
                session.commit()
                counts["jobs"] += 1
    return counts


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
                },
                sort_keys=True,
            ),
            flush=True,
        )
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(_main())
