"""Immutable workspace knowledge-index versions and their durable build jobs.

A build copies the current installed document chunks into a new version. The
active pointer only moves after every copied document still matches the
manifest captured at build time. The previous ready version is never mutated,
so published releases and live sessions keep retrieving their pinned snapshot.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import and_, or_, update
from sqlalchemy import delete as sa_delete
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.core.config import get_settings
from app.core.db import TenantSession, get_engine
from app.embeddings import (
    EmbeddingDimensionMismatchError,
    EmbeddingIdentity,
    EmbeddingModelMismatchError,
    EmbeddingProviderError,
    EmbeddingUnavailableError,
    current_embedding_identity,
    embed_texts,
)
from app.knowledge import (
    CHUNK_OVERLAP_CHARS,
    CHUNK_TARGET_CHARS,
    knowledge_revoked_at,
    revoked,
)
from app.knowledge_queue import publish_index_job
from app.models import (
    EMBEDDING_DIMENSIONS,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeIndex,
    KnowledgeIndexChunk,
    KnowledgeIndexDocument,
    KnowledgeIndexJob,
    KnowledgeIndexVersion,
    utcnow,
)

logger = logging.getLogger("oneone.knowledge_indexes")

TERMINAL_JOB_STATUSES = ("completed", "failed")
CHUNKING_CONFIG = {
    "chunker": "oneone-unicode-v1",
    "target_chars": CHUNK_TARGET_CHARS,
    "overlap_chars": CHUNK_OVERLAP_CHARS,
    "tokenizer": "oneone-estimate-v1",
}


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def new_version_id() -> str:
    return f"kiv_{uuid4().hex}"


def new_index_job_id() -> str:
    return f"kij_{uuid4().hex}"


def new_index_document_id() -> str:
    return f"kid_{uuid4().hex}"


def _max_attempts() -> int:
    return get_settings().knowledge_index_build_max_attempts


def _lease_seconds() -> int:
    return get_settings().knowledge_index_build_lease_seconds


def _backoff_seconds(attempts: int) -> int:
    return min(3600, max(1, 5 * (2 ** max(0, attempts - 1))))


def _locked_index(session: Session, workspace_id: str) -> KnowledgeIndex | None:
    return session.exec(
        select(KnowledgeIndex)
        .where(KnowledgeIndex.workspace_id == workspace_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()


def _locked_job(session: Session, job_id: str) -> KnowledgeIndexJob | None:
    return session.exec(
        select(KnowledgeIndexJob)
        .where(KnowledgeIndexJob.id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()


def _get_or_create_index(session: Session, workspace_id: str) -> KnowledgeIndex:
    index = session.get(KnowledgeIndex, workspace_id)
    if index is not None:
        return index
    candidate = KnowledgeIndex(workspace_id=workspace_id)
    try:
        with session.begin_nested():
            session.add(candidate)
            session.flush()
    except IntegrityError:
        existing = session.get(KnowledgeIndex, workspace_id)
        if existing is None:
            raise
        return existing
    return candidate


def _version_identity(version: KnowledgeIndexVersion) -> EmbeddingIdentity:
    return EmbeddingIdentity(
        provider=version.provider,
        model=version.model,
        revision=version.model_revision,
        dimensions=version.dimensions,
        endpoint=version.endpoint,
        artifact=version.artifact,
        artifact_revision=version.artifact_revision,
        artifact_sha256=version.artifact_sha256,
        query_prefix=version.query_prefix,
        passage_prefix=version.passage_prefix,
        normalize=version.normalize,
        pooling=version.pooling,
    )


def _new_build_job(
    session: Session,
    index: KnowledgeIndex,
    *,
    requested_by: str,
    reason: str,
    now: datetime,
) -> KnowledgeIndexJob:
    identity = current_embedding_identity()
    version = KnowledgeIndexVersion(
        id=new_version_id(),
        workspace_id=index.workspace_id,
        status="building",
        provider=identity.provider,
        model=identity.model,
        model_revision=identity.revision,
        dimensions=identity.dimensions,
        endpoint=identity.endpoint,
        artifact=identity.artifact,
        artifact_revision=identity.artifact_revision,
        artifact_sha256=identity.artifact_sha256,
        query_prefix=identity.query_prefix,
        passage_prefix=identity.passage_prefix,
        normalize=identity.normalize,
        pooling=identity.pooling,
        chunking=dict(CHUNKING_CONFIG),
        source_manifest=[],
        created_by=requested_by,
        created_at=now,
        updated_at=now,
    )
    job = KnowledgeIndexJob(
        id=new_index_job_id(),
        workspace_id=index.workspace_id,
        version_id=version.id,
        status="queued",
        requested_by=requested_by,
        reason=reason,
        source_generation=index.source_generation,
        attempts=0,
        max_attempts=_max_attempts(),
        available_at=now,
        created_at=now,
        updated_at=now,
    )
    index.building_job_id = job.id
    index.rebuild_requested = False
    index.updated_at = now
    session.add(version)
    # PostgreSQL enforces the version foreign key immediately, and the unit of
    # work does not infer insert ordering between these two mappers, so persist
    # the parent version before the job references it.
    session.flush()
    session.add(job)
    session.add(index)
    session.flush()
    return job


def touch_index(
    session: Session,
    workspace_id: str,
    *,
    now: datetime | None = None,
) -> KnowledgeIndex:
    """Mark the active version stale after a source mutation."""

    changed = now or utcnow()
    index = _get_or_create_index(session, workspace_id)
    # Atomic increment avoids a lost update when two metadata edits for the same
    # workspace race without a shared row lock.
    session.execute(
        update(KnowledgeIndex)
        .where(KnowledgeIndex.workspace_id == workspace_id)
        .values(
            source_generation=KnowledgeIndex.source_generation + 1,
            active_version_stale=True,
            updated_at=changed,
        )
        .execution_options(synchronize_session=False)
    )
    session.expire(index)
    return index


def request_index_build(
    session: Session,
    *,
    workspace_id: str,
    requested_by: str = "",
    reason: str = "source_change",
    now: datetime | None = None,
) -> tuple[KnowledgeIndexJob, bool]:
    """Create one serialized build job or coalesce into the running one."""

    changed = now or utcnow()
    index = _locked_index(session, workspace_id)
    if index is None:
        index = _get_or_create_index(session, workspace_id)
        index = _locked_index(session, workspace_id) or index
    if index.building_job_id:
        existing = session.get(KnowledgeIndexJob, index.building_job_id)
        if existing is not None and existing.status in {"queued", "running"}:
            if existing.status == "queued":
                # The build has not started, so it can snapshot the newest
                # sources. Keep one job and make it eligible immediately.
                existing.source_generation = index.source_generation
                existing.available_at = changed
                existing.updated_at = changed
                index.rebuild_requested = False
                session.add(existing)
            else:
                # A running build may have copied older sources. Activation
                # will reject it and queue a replacement.
                index.rebuild_requested = True
            index.updated_at = changed
            session.add(index)
            return existing, False
        index.building_job_id = None
        session.add(index)
    job = _new_build_job(
        session,
        index,
        requested_by=requested_by,
        reason=reason,
        now=changed,
    )
    return job, True


def _clear_version_rows(session: Session, version_id: str) -> None:
    session.execute(
        sa_delete(KnowledgeIndexChunk).where(
            KnowledgeIndexChunk.version_id == version_id
        )
    )
    session.execute(
        sa_delete(KnowledgeIndexDocument).where(
            KnowledgeIndexDocument.version_id == version_id
        )
    )
    session.flush()


def _claim_index_job(
    session: TenantSession,
    *,
    job_id: str,
    workspace_id: str,
    worker_id: str,
    now: datetime,
) -> str | None:
    job = session.get(KnowledgeIndexJob, job_id)
    if job is None or job.workspace_id != workspace_id:
        return None
    index = _locked_index(session, workspace_id)
    if index is None or index.building_job_id != job_id:
        return None
    token = f"claim_{uuid4().hex}"
    lease = now + timedelta(seconds=_lease_seconds())
    statement = (
        update(KnowledgeIndexJob)
        .where(
            KnowledgeIndexJob.id == job_id,
            KnowledgeIndexJob.workspace_id == workspace_id,
            KnowledgeIndexJob.attempts < KnowledgeIndexJob.max_attempts,
            or_(
                and_(
                    KnowledgeIndexJob.status == "queued",
                    KnowledgeIndexJob.available_at <= now,
                ),
                and_(
                    KnowledgeIndexJob.status == "running",
                    or_(
                        KnowledgeIndexJob.lease_expires_at.is_(None),
                        KnowledgeIndexJob.lease_expires_at < now,
                    ),
                ),
            ),
        )
        .values(
            status="running",
            attempts=KnowledgeIndexJob.attempts + 1,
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
    return None


def _fail_job(
    session: Session,
    *,
    index: KnowledgeIndex,
    job: KnowledgeIndexJob,
    version: KnowledgeIndexVersion | None,
    message: str,
    now: datetime,
    retry: bool,
) -> bool:
    job.claim_token = None
    job.locked_by = None
    job.lease_expires_at = None
    job.error = message[:1000]
    job.updated_at = now
    if retry:
        job.status = "queued"
        job.available_at = now + timedelta(seconds=_backoff_seconds(job.attempts))
        job.dispatched_at = None
        session.add(job)
        return True
    job.status = "failed"
    job.finished_at = now
    if version is not None:
        _clear_version_rows(session, version.id)
        version.status = "failed"
        version.failure_reason = message[:1000]
        version.failed_at = now
        version.updated_at = now
        session.add(version)
    index.building_job_id = None
    index.updated_at = now
    session.add(job)
    session.add(index)
    return False


def _queue_replacement_after_failure(
    session: Session,
    index: KnowledgeIndex,
    job: KnowledgeIndexJob,
    now: datetime,
    *,
    permanent: bool,
) -> str | None:
    """Queue a replacement build after a terminal failure.

    A coalesced rebuild that arrived while the failed build was running always
    gets exactly one replacement. A transient failure that exhausted its
    attempts also re-arms a still-stale workspace so an operator does not have
    to trigger the build manually. A permanent configuration error with no
    pending source change is left for explicit operator action. The
    ``retry_after_failure`` reason marks the single replacement so a permanent
    error cannot loop.
    """

    if job.reason == "retry_after_failure":
        return None
    if permanent and not index.rebuild_requested:
        return None
    if not index.rebuild_requested and not index.active_version_stale:
        return None
    replacement, created = request_index_build(
        session,
        workspace_id=index.workspace_id,
        requested_by=job.requested_by,
        reason="retry_after_failure",
        now=now,
    )
    return replacement.id if created else None


def _record_failure(
    engine: Engine,
    *,
    job_id: str,
    workspace_id: str,
    claim_token: str,
    exc: BaseException,
    permanent: bool,
    now: datetime,
    publish: Callable[[str, str], bool] | None,
) -> str:
    message = f"{type(exc).__name__}: {exc}"[:1000]
    requeued = False
    replacement_id: str | None = None
    with TenantSession(engine, workspace_id=workspace_id) as session:
        job = session.get(KnowledgeIndexJob, job_id)
        if job is None:
            return "missing"
        index = _locked_index(session, workspace_id)
        job = _locked_job(session, job_id)
        if (
            job is None
            or index is None
            or job.status != "running"
            or job.claim_token != claim_token
        ):
            return "lost_claim"
        version = session.get(KnowledgeIndexVersion, job.version_id)
        retry = not permanent and job.attempts < job.max_attempts
        requeued = _fail_job(
            session,
            index=index,
            job=job,
            version=version,
            message=message,
            now=now,
            retry=retry,
        )
        if not requeued:
            replacement_id = _queue_replacement_after_failure(
                session, index, job, now, permanent=permanent
            )
        session.commit()
        status = job.status
    if requeued:
        (publish or publish_index_job)(job_id, workspace_id)
    elif replacement_id:
        (publish or publish_index_job)(replacement_id, workspace_id)
    return status


def _is_permanent(exc: BaseException) -> bool:
    if isinstance(
        exc,
        (
            EmbeddingModelMismatchError,
            EmbeddingDimensionMismatchError,
            EmbeddingUnavailableError,
        ),
    ):
        return True
    return False


def _copy_version(
    engine: Engine,
    *,
    workspace_id: str,
    version: KnowledgeIndexVersion,
) -> list[dict[str, Any]]:
    """Copy installed chunks into a building version.

    Documents are locked while their chunks are read so a concurrent edit either
    happens before the copy or waits; the manifest revision check still rejects a
    build whose sources changed after the copy. A document whose vectors predate
    identity recording is re-embedded with the version identity instead of
    failing the build forever.
    """

    identity = _version_identity(version)
    manifest: list[dict[str, Any]] = []
    with TenantSession(engine, workspace_id=workspace_id) as session:
        documents = session.exec(
            select(KnowledgeDocument).where(KnowledgeDocument.status == "indexed")
        ).all()
        for candidate in documents:
            document = session.exec(
                select(KnowledgeDocument)
                .where(KnowledgeDocument.id == candidate.id)
                .with_for_update()
            ).first()
            if document is None:
                continue
            chunks = session.exec(
                select(KnowledgeChunk)
                .where(KnowledgeChunk.document_id == document.id)
                .order_by(KnowledgeChunk.ordinal)
            ).all()
            document_identity = EmbeddingIdentity.from_dict(document.embedding_identity)
            vectors = [chunk.embedding for chunk in chunks]
            if identity.provider == "lexical":
                embeddings: list[list[float] | None] = [None] * len(chunks)
            else:
                if identity.dimensions != EMBEDDING_DIMENSIONS:
                    raise EmbeddingDimensionMismatchError(
                        "Configured embedding dimensions "
                        f"{identity.dimensions} do not match the "
                        f"{EMBEDDING_DIMENSIONS}-dimension knowledge index"
                    )
                if any(vector is not None for vector in vectors):
                    if document_identity is None:
                        # Legacy deployment: vectors were stored before identity
                        # recording. Re-embed with the version identity and record
                        # it so the document heals instead of failing every build.
                        reembedded = embed_texts(
                            [chunk.text for chunk in chunks],
                            kind="passage",
                            identity=identity,
                        )
                        embeddings = [list(vector) for vector in reembedded]
                        document.embedding_identity = identity.as_dict()
                        session.add(document)
                    else:
                        document_identity.require_compatible(
                            identity, context=f"document '{document.id}'"
                        )
                        for vector in vectors:
                            if vector is not None and len(vector) != identity.dimensions:
                                raise EmbeddingDimensionMismatchError(
                                    f"Document '{document.id}' has a {len(vector)}-dimension "
                                    f"vector; index '{version.id}' requires {identity.dimensions}"
                                )
                        embeddings = [
                            list(vector) if vector is not None else None for vector in vectors
                        ]
                else:
                    for vector in vectors:
                        if vector is not None and len(vector) != identity.dimensions:
                            raise EmbeddingDimensionMismatchError(
                                f"Document '{document.id}' has a {len(vector)}-dimension "
                                f"vector; index '{version.id}' requires {identity.dimensions}"
                            )
                    embeddings = [None] * len(chunks)

            content_hash = hashlib.sha256(document.content.encode("utf-8")).hexdigest()
            index_document = KnowledgeIndexDocument(
                id=new_index_document_id(),
                workspace_id=workspace_id,
                version_id=version.id,
                source_document_id=document.id,
                name=document.name,
                type=document.type,
                content_hash=content_hash,
                source_revision=document.revision,
                size_bytes=document.size_bytes,
                chunks_count=len(chunks),
                tokens_count=sum(chunk.tokens for chunk in chunks),
                agent_ids=list(document.agent_ids),
            )
            session.add(index_document)
            session.flush()
            for ordinal, chunk in enumerate(chunks):
                session.add(
                    KnowledgeIndexChunk(
                        workspace_id=workspace_id,
                        version_id=version.id,
                        index_document_id=index_document.id,
                        source_document_id=document.id,
                        ordinal=ordinal,
                        text=chunk.text,
                        tokens=chunk.tokens,
                        embedding=embeddings[ordinal],
                    )
                )
            manifest.append(
                {
                    "document_id": document.id,
                    "revision": document.revision,
                    "content_hash": content_hash,
                    "chunks": len(chunks),
                    "embedding_identity": document.embedding_identity,
                }
            )
            session.commit()
    return manifest


def source_still_matches(session: Session, manifest: list[dict[str, Any]]) -> bool:
    ids = [item["document_id"] for item in manifest]
    if not ids:
        return True
    documents = session.exec(
        select(KnowledgeDocument).where(KnowledgeDocument.id.in_(ids))
    ).all()
    current = {document.id: document for document in documents}
    for item in manifest:
        document = current.get(item["document_id"])
        if document is None:
            return False
        if document.revision != item["revision"]:
            return False
        digest = hashlib.sha256(document.content.encode("utf-8")).hexdigest()
        if digest != item["content_hash"]:
            return False
    return True


def _finalize(
    engine: Engine,
    *,
    job_id: str,
    workspace_id: str,
    claim_token: str,
    manifest: list[dict[str, Any]],
    now: datetime,
) -> tuple[str, str | None]:
    new_job_id: str | None = None
    with TenantSession(engine, workspace_id=workspace_id) as session:
        index = _locked_index(session, workspace_id)
        job = _locked_job(session, job_id)
        if index is None or job is None:
            return "missing", None
        if job.status != "running" or job.claim_token != claim_token:
            return "lost_claim", None
        version = session.get(KnowledgeIndexVersion, job.version_id)
        if version is None:
            return "missing", None

        boundary = knowledge_revoked_at(session)
        if revoked(version.created_at, boundary) or revoked(job.created_at, boundary):
            # A purge committed while this build was queued or running. The
            # snapshotted sources are revoked, so neither mark it ready nor move
            # the active pointer, and do not queue a replacement that would
            # snapshot the same revoked sources.
            _clear_version_rows(session, version.id)
            version.status = "failed"
            version.failure_reason = "Knowledge was revoked by a workspace purge"
            version.failed_at = now
            version.updated_at = now
            job.status = "failed"
            job.error = version.failure_reason
            job.finished_at = now
            job.claim_token = None
            job.locked_by = None
            job.lease_expires_at = None
            job.updated_at = now
            index.building_job_id = None
            index.updated_at = now
            session.add(version)
            session.add(job)
            session.add(index)
            session.commit()
            return "revoked", None

        stale = index.source_generation != job.source_generation or not source_still_matches(
            session, manifest
        )
        if stale:
            _clear_version_rows(session, version.id)
            version.status = "failed"
            version.failure_reason = (
                "Sources changed while the index version was building; "
                "the previous ready version was retained"
            )
            version.failed_at = now
            version.updated_at = now
            job.status = "failed"
            job.error = version.failure_reason
            job.finished_at = now
            job.claim_token = None
            job.locked_by = None
            job.lease_expires_at = None
            job.updated_at = now
            index.building_job_id = None
            index.updated_at = now
            session.add(version)
            session.add(job)
            if index.rebuild_requested:
                replacement, created = request_index_build(
                    session,
                    workspace_id=workspace_id,
                    requested_by=job.requested_by,
                    reason="stale_retry",
                    now=now,
                )
                new_job_id = replacement.id if created else None
            session.add(index)
            session.commit()
            return "stale", new_job_id

        counts = session.exec(
            select(KnowledgeIndexChunk).where(
                KnowledgeIndexChunk.version_id == version.id
            )
        ).all()
        version.document_count = len(manifest)
        version.chunk_count = len(counts)
        version.token_count = sum(chunk.tokens for chunk in counts)
        version.source_manifest = manifest
        version.status = "ready"
        version.ready_at = now
        version.failure_reason = ""
        version.updated_at = now
        index.active_version_id = version.id
        index.active_version_stale = False
        index.building_job_id = None
        index.rebuild_requested = False
        index.updated_at = now
        job.status = "completed"
        job.error = ""
        job.finished_at = now
        job.claim_token = None
        job.locked_by = None
        job.lease_expires_at = None
        job.updated_at = now
        session.add(version)
        session.add(index)
        session.add(job)
        session.commit()
        return "completed", None


def process_index_job(
    job_id: str,
    workspace_id: str,
    *,
    engine: Engine | None = None,
    worker_id: str | None = None,
    publish: Callable[[str, str], bool] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Process one build job; repeated delivery is safe."""

    active_engine = engine or get_engine()
    worker = worker_id or f"{os.getpid()}-{uuid4().hex[:8]}"
    started_at = now or utcnow()

    with TenantSession(active_engine, workspace_id=workspace_id) as session:
        job = session.get(KnowledgeIndexJob, job_id)
        if job is None or job.workspace_id != workspace_id:
            return {"status": "rejected", "reason": "job_not_found"}
        if job.status in TERMINAL_JOB_STATUSES:
            return {"status": job.status, "reason": "terminal"}
        claim_token = _claim_index_job(
            session,
            job_id=job_id,
            workspace_id=workspace_id,
            worker_id=worker,
            now=started_at,
        )
        if claim_token is None:
            current = session.get(KnowledgeIndexJob, job_id)
            return {
                "status": current.status if current is not None else "missing",
                "reason": "not_claimed",
            }
        job = session.get(KnowledgeIndexJob, job_id)
        version = session.get(KnowledgeIndexVersion, job.version_id) if job else None
        if job is None or version is None:
            return {"status": "missing", "reason": "version_not_found"}
        _clear_version_rows(session, version.id)
        version.status = "building"
        version.failure_reason = ""
        version.updated_at = started_at
        session.add(version)
        session.commit()
        version_id = version.id

    try:
        with TenantSession(active_engine, workspace_id=workspace_id) as session:
            version = session.get(KnowledgeIndexVersion, version_id)
            if version is None:
                raise EmbeddingProviderError("Index version disappeared during build")
            manifest = _copy_version(
                active_engine,
                workspace_id=workspace_id,
                version=version,
            )
    except Exception as exc:  # noqa: BLE001 - classified into retryable/permanent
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
        status, new_job_id = _finalize(
            active_engine,
            job_id=job_id,
            workspace_id=workspace_id,
            claim_token=claim_token,
            manifest=manifest,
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
    if new_job_id:
        (publish or publish_index_job)(new_job_id, workspace_id)
    return {"status": status, "version_id": version_id}


def recover_index_jobs(
    *,
    engine: Engine | None = None,
    now: datetime | None = None,
    publish: Callable[[str, str], bool] | None = None,
    grace_seconds: int | None = None,
) -> dict[str, int]:
    """Requeue abandoned builds and re-publish lost queued deliveries."""

    active_engine = engine or get_engine()
    current = now or utcnow()
    settings = get_settings()
    grace = timedelta(
        seconds=max(1, grace_seconds or settings.knowledge_dispatch_grace_seconds)
    )
    recovered = 0
    failed = 0
    published = 0

    with Session(active_engine) as session:
        running = session.exec(
            select(KnowledgeIndexJob).where(
                KnowledgeIndexJob.status == "running",
                or_(
                    KnowledgeIndexJob.lease_expires_at.is_(None),
                    KnowledgeIndexJob.lease_expires_at < current,
                ),
            )
        ).all()
        running_ids = [(row.id, row.workspace_id) for row in running]
        queued = session.exec(
            select(KnowledgeIndexJob).where(
                KnowledgeIndexJob.status == "queued",
                or_(
                    KnowledgeIndexJob.dispatched_at.is_(None),
                    KnowledgeIndexJob.dispatched_at < current - grace,
                ),
            )
        ).all()
        queued_ids = [(row.id, row.workspace_id) for row in queued]

    for job_id, workspace_id in running_ids:
        should_publish = False
        replacement_id: str | None = None
        with TenantSession(active_engine, workspace_id=workspace_id) as session:
            index = _locked_index(session, workspace_id)
            job = _locked_job(session, job_id)
            if job is None or job.status != "running" or index is None:
                continue
            if job.lease_expires_at is not None and _utc(job.lease_expires_at) >= _utc(current):
                continue
            version = session.get(KnowledgeIndexVersion, job.version_id)
            retry = job.attempts < job.max_attempts
            _fail_job(
                session,
                index=index,
                job=job,
                version=version,
                message="Worker lease expired before the index version was activated",
                now=current,
                retry=retry,
            )
            if not retry:
                replacement_id = _queue_replacement_after_failure(
                    session, index, job, current, permanent=False
                )
            session.commit()
            if retry:
                recovered += 1
                should_publish = True
            else:
                failed += 1
        if should_publish:
            (publish or publish_index_job)(job_id, workspace_id)
        elif replacement_id:
            (publish or publish_index_job)(replacement_id, workspace_id)

    for job_id, workspace_id in queued_ids:
        with TenantSession(active_engine, workspace_id=workspace_id) as session:
            job = session.get(KnowledgeIndexJob, job_id)
            if job is None or job.status != "queued":
                continue
            index = session.get(KnowledgeIndex, workspace_id)
            if index is None or index.building_job_id != job_id:
                # The workspace pointer moved on; this job can never be claimed.
                # Make it terminal so recovery stops republishing it forever.
                job.status = "failed"
                job.error = "Superseded by a newer index build"
                job.finished_at = current
                job.updated_at = current
                session.add(job)
                session.commit()
                continue
            if job.dispatched_at is not None and _utc(job.dispatched_at) >= _utc(
                current - grace
            ):
                continue
            (publish or publish_index_job)(job_id, workspace_id)
            job.dispatched_at = current
            job.updated_at = current
            session.add(job)
            session.commit()
            published += 1

    # Clear pointers to terminal or missing build jobs.
    with Session(active_engine) as session:
        indexes = session.exec(select(KnowledgeIndex)).all()
        for index in indexes:
            if not index.building_job_id:
                continue
            job = session.get(KnowledgeIndexJob, index.building_job_id)
            if job is None or job.status in TERMINAL_JOB_STATUSES:
                index.building_job_id = None
                index.updated_at = current
                session.add(index)
        session.commit()

    return {"recovered": recovered, "failed": failed, "published": published}


def activate_version(
    session: Session,
    *,
    version: KnowledgeIndexVersion,
    now: datetime | None = None,
) -> KnowledgeIndex:
    """Point the workspace at a ready version after re-validating its sources."""

    if version.status != "ready":
        raise ValueError("Only a ready index version can be activated")
    boundary = knowledge_revoked_at(session)
    if revoked(version.created_at, boundary):
        raise ValueError(
            "Knowledge was revoked by a workspace purge; this index version "
            "cannot be activated"
        )
    index = _locked_index(session, version.workspace_id)
    if index is None:
        index = _get_or_create_index(session, version.workspace_id)
    if not source_still_matches(session, version.source_manifest):
        raise ValueError(
            "Sources changed after this index version was built; build a fresh "
            "version before activating it"
        )
    changed = now or utcnow()
    index.active_version_id = version.id
    index.active_version_stale = False
    index.updated_at = changed
    session.add(index)
    return index


def version_references(
    session: Session, version_id: str
) -> dict[str, int]:
    """Count immutable references that must block explicit deletion."""

    from app.models import RuntimeSession
    from app.publication import AgentRelease

    releases = session.exec(
        select(AgentRelease).where(AgentRelease.knowledge_index_version_id == version_id)
    ).all()
    sessions = session.exec(
        select(RuntimeSession).where(
            RuntimeSession.knowledge_index_version_id == version_id
        )
    ).all()
    return {"releases": len(releases), "sessions": len(sessions)}


def _version_jobs(session: Session, version_id: str) -> list[KnowledgeIndexJob]:
    return list(
        session.exec(
            select(KnowledgeIndexJob).where(KnowledgeIndexJob.version_id == version_id)
        ).all()
    )


def delete_version(
    session: Session,
    *,
    version: KnowledgeIndexVersion,
    now: datetime | None = None,
) -> None:
    """Delete an unreferenced version and its rows; caller authorizes."""

    index = session.get(KnowledgeIndex, version.workspace_id)
    if index is not None and index.active_version_id == version.id:
        raise ValueError("The active index version cannot be deleted")
    references = version_references(session, version.id)
    if references["releases"] or references["sessions"]:
        raise ValueError(
            "The index version is pinned by "
            f"{references['releases']} release(s) and {references['sessions']} session(s)"
        )
    jobs = _version_jobs(session, version.id)
    if any(job.status not in TERMINAL_JOB_STATUSES for job in jobs):
        raise ValueError("The index version has a queued or running build job")
    for job in jobs:
        session.delete(job)
    _clear_version_rows(session, version.id)
    session.delete(version)
    session.flush()


def cleanup_versions(
    *,
    engine: Engine | None = None,
    retention_days: int | None = None,
    now: datetime | None = None,
) -> dict[str, int]:
    """Delete unreferenced failed/ready versions older than retention."""

    from app.models import RuntimeSession
    from app.publication import AgentRelease

    active_engine = engine or get_engine()
    settings = get_settings()
    days = retention_days or settings.knowledge_index_retention_days
    current = now or utcnow()
    cutoff = current - timedelta(days=days)
    deleted = 0
    retained = 0

    with Session(active_engine) as session:
        versions = session.exec(
            select(KnowledgeIndexVersion).where(
                KnowledgeIndexVersion.status.in_(("ready", "failed")),
                KnowledgeIndexVersion.updated_at < cutoff,
            )
        ).all()
        candidates = [(row.id, row.workspace_id) for row in versions]

    for version_id, workspace_id in candidates:
        with TenantSession(active_engine, workspace_id=workspace_id) as session:
            version = session.get(KnowledgeIndexVersion, version_id)
            if version is None or version.status not in {"ready", "failed"}:
                continue
            index = session.get(KnowledgeIndex, workspace_id)
            if index is not None and index.active_version_id == version.id:
                retained += 1
                continue
            release = session.exec(
                select(AgentRelease).where(
                    AgentRelease.knowledge_index_version_id == version.id
                )
            ).first()
            session_reference = session.exec(
                select(RuntimeSession).where(
                    RuntimeSession.knowledge_index_version_id == version.id,
                )
            ).first()
            if release is not None or session_reference is not None:
                retained += 1
                continue
            jobs = _version_jobs(session, version.id)
            if any(job.status not in TERMINAL_JOB_STATUSES for job in jobs):
                retained += 1
                continue
            for job in jobs:
                session.delete(job)
            _clear_version_rows(session, version.id)
            session.delete(version)
            session.commit()
            deleted += 1

    return {"deleted": deleted, "retained": retained}


def version_payload(version: KnowledgeIndexVersion, *, active: bool) -> dict[str, Any]:
    return {
        "id": version.id,
        "status": version.status,
        "active": active,
        "provider": version.provider,
        "model": version.model,
        "model_revision": version.model_revision,
        "dimensions": version.dimensions,
        "endpoint": version.endpoint,
        "artifact": version.artifact,
        "artifact_revision": version.artifact_revision,
        "artifact_sha256": version.artifact_sha256,
        "query_prefix": version.query_prefix,
        "passage_prefix": version.passage_prefix,
        "normalize": version.normalize,
        "pooling": version.pooling,
        "chunking": json.loads(json.dumps(version.chunking)),
        "document_count": version.document_count,
        "chunk_count": version.chunk_count,
        "token_count": version.token_count,
        "failure_reason": version.failure_reason,
        "created_by": version.created_by,
        "created_at": version.created_at,
        "ready_at": version.ready_at,
        "failed_at": version.failed_at,
        "updated_at": version.updated_at,
    }
