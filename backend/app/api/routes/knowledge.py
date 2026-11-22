"""Workspace-scoped knowledge APIs backed by durable background jobs.

Mutations that need indexing accept the work, persist enough source state to
recover it, and return a job reference. Workers rebuild the index outside the
request. Document status describes the currently installed index; job status
describes the in-flight rebuild.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, Query, Response, UploadFile, status
from sqlalchemy import func
from sqlmodel import Session, select

from app.api.deps import AdminDep, PaginationDep, WorkspaceSessionDep
from app.ingestion import IngestionError, validate_upload, validate_url
from app.knowledge import search_knowledge
from app.knowledge_indexes import (
    activate_version,
    delete_version,
    request_index_build,
    touch_index,
    version_payload,
)
from app.knowledge_jobs import (
    JobNotFoundError,
    JobNotRetryableError,
    JobSourceMissingError,
    create_job,
    delete_document_records,
    retry_job,
)
from app.knowledge_queue import publish_index_job, publish_job
from app.models import (
    Agent,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeIndex,
    KnowledgeIndexJob,
    KnowledgeIndexVersion,
    KnowledgeJob,
    utcnow,
)
from app.schemas import (
    DocumentStatus,
    KnowledgeChunkList,
    KnowledgeDocumentCreate,
    KnowledgeDocumentDetail,
    KnowledgeDocumentList,
    KnowledgeDocumentUpdate,
    KnowledgeIndexBuildRequest,
    KnowledgeIndexBuildResponse,
    KnowledgeIndexJobRead,
    KnowledgeIndexList,
    KnowledgeIndexVersionRead,
    KnowledgeJobList,
    KnowledgeJobRead,
    KnowledgeJobStatus,
    KnowledgeSearchRequest,
    KnowledgeSearchResponse,
    KnowledgeStats,
    KnowledgeSubmission,
)
from app.storage import StorageError, get_storage

logger = logging.getLogger("oneone.knowledge.api")

router = APIRouter(tags=["knowledge"], prefix="/knowledge")


def get_document_or_404(
    session: Session, document_id: str, *, lock: bool = False
) -> KnowledgeDocument:
    document = (
        session.exec(
            select(KnowledgeDocument)
            .where(KnowledgeDocument.id == document_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()
        if lock
        else session.get(KnowledgeDocument, document_id)
    )
    if document is None:
        raise HTTPException(status_code=404, detail=f"Document '{document_id}' not found")
    return document


def agent_lookup(session: Session) -> dict[str, Agent]:
    return {agent.id: agent for agent in session.exec(select(Agent)).all()}


def validate_agent_ids(session: Session, agent_ids: list[str]) -> None:
    if not agent_ids:
        return
    agents = session.exec(select(Agent).where(Agent.id.in_(agent_ids))).all()
    found = {agent.id for agent in agents}
    missing = [agent_id for agent_id in agent_ids if agent_id not in found]
    if missing:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown agent ids: {', '.join(missing)}",
        )


def _workspace_id(session: Session) -> str:
    workspace_id = getattr(session, "workspace_id", None)
    if not workspace_id:
        raise RuntimeError("Knowledge routes require a workspace-scoped session")
    return str(workspace_id)


def job_payload(job: KnowledgeJob, document: KnowledgeDocument) -> dict:
    """Serialize a job without exposing source URLs, paths, or text."""

    retryable = (
        job.status == "failed"
        and job.document_revision == document.revision
        and (job.source_kind != "upload" or bool(job.source_path))
    )
    return {
        "id": job.id,
        "document_id": job.document_id,
        "operation": job.operation,
        "status": job.status,
        "document_revision": job.document_revision,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "error": job.error,
        "retryable": retryable,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "available_at": job.available_at,
    }


def job_read(job: KnowledgeJob, document: KnowledgeDocument) -> KnowledgeJobRead:
    return KnowledgeJobRead(**job_payload(job, document))


def document_payload(
    document: KnowledgeDocument,
    agents: dict[str, Agent],
    *,
    include_content: bool = False,
    latest_job: KnowledgeJob | None = None,
) -> dict:
    payload = {
        "id": document.id,
        "name": document.name,
        "type": document.type,
        "size_bytes": document.size_bytes,
        "chunks_count": document.chunks_count,
        "tokens_count": document.tokens_count,
        "status": document.status,
        "agent_ids": document.agent_ids,
        "agent_names": [
            agents[agent_id].name for agent_id in document.agent_ids if agent_id in agents
        ],
        "latest_job": job_payload(latest_job, document) if latest_job is not None else None,
        "created_at": document.created_at,
        "updated_at": document.updated_at,
    }
    if include_content:
        payload["content"] = document.content
    return payload


def _latest_jobs(session: Session, document_ids: list[str]) -> dict[str, KnowledgeJob]:
    if not document_ids:
        return {}
    jobs = session.exec(
        select(KnowledgeJob)
        .where(KnowledgeJob.document_id.in_(document_ids))
        .order_by(KnowledgeJob.created_at.desc(), KnowledgeJob.id.desc())
    ).all()
    latest: dict[str, KnowledgeJob] = {}
    for job in jobs:
        latest.setdefault(job.document_id, job)
    return latest


def _latest_job(session: Session, document_id: str) -> KnowledgeJob | None:
    return _latest_jobs(session, [document_id]).get(document_id)


def _dispatch(session: Session, job: KnowledgeJob) -> bool:
    """Publish after the job row is committed. Recovery handles failures."""

    try:
        delivered = publish_job(job.id, job.workspace_id)
    except Exception as exc:  # noqa: BLE001 - the durable row remains queued
        logger.warning(
            "Knowledge job dispatch failed job=%s error=%s",
            job.id,
            type(exc).__name__,
        )
        delivered = False
    if delivered:
        job.dispatched_at = utcnow()
        job.updated_at = job.dispatched_at
        session.add(job)
        session.commit()
    return delivered


def _dispatch_index_job(session: Session, job: KnowledgeIndexJob) -> bool:
    """Publish an index build after its durable row is committed."""

    try:
        delivered = publish_index_job(job.id, job.workspace_id)
    except Exception as exc:  # noqa: BLE001 - the durable row remains queued
        logger.warning(
            "Knowledge index dispatch failed job=%s error=%s",
            job.id,
            type(exc).__name__,
        )
        delivered = False
    if delivered:
        job.dispatched_at = utcnow()
        job.updated_at = job.dispatched_at
        session.add(job)
        session.commit()
    return delivered


def _schedule_index_rebuild(session: Session, now) -> KnowledgeIndexJob | None:
    """Request a build for metadata/deletion changes with no document job."""

    workspace_id = _workspace_id(session)
    touch_index(session, workspace_id, now=now)
    job, _created = request_index_build(
        session,
        workspace_id=workspace_id,
        requested_by="knowledge_api",
        reason="source_change",
        now=now,
    )
    return job if job.status == "queued" else None


def _submission(
    session: Session, document: KnowledgeDocument, job: KnowledgeJob | None
) -> KnowledgeSubmission:
    session.refresh(document)
    if job is not None:
        session.refresh(job)
    agents = agent_lookup(session)
    return KnowledgeSubmission(
        document=KnowledgeDocumentDetail(
            **document_payload(
                document,
                agents,
                include_content=True,
                latest_job=job,
            )
        ),
        job=job_read(job, document) if job is not None else None,
    )


def _source_for_create(document_type: str, content: str) -> tuple[str, str | None, str]:
    """Return ``(source_kind, source_url, stored_document_content)``."""

    stripped = content.strip()
    if document_type == "URL" and stripped.lower().startswith(("http://", "https://")):
        if not any(char.isspace() for char in stripped):
            try:
                return "url", validate_url(stripped), ""
            except IngestionError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
    return "document", None, content


def _source_for_update(document_type: str, content: str) -> tuple[str, str | None, str | None]:
    """Return ``(source_kind, source_url, pending_text)``."""

    stripped = content.strip()
    if document_type == "URL" and stripped.lower().startswith(("http://", "https://")):
        if not any(char.isspace() for char in stripped):
            try:
                return "url", validate_url(stripped), None
            except IngestionError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
    return "text", None, content


def _mark_processing(document: KnowledgeDocument, now) -> None:
    # An existing installed index stays searchable while a rebuild runs. The
    # job status communicates progress; document.status only changes once the
    # old index is replaced or when no index exists yet.
    if document.status != "indexed" or document.chunks_count == 0:
        document.status = "processing"
    document.updated_at = now


@router.get("/documents", response_model=KnowledgeDocumentList)
def list_documents(
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
    agent_id: Annotated[str | None, Query(max_length=64)] = None,
    doc_status: Annotated[DocumentStatus | None, Query(alias="status")] = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
) -> KnowledgeDocumentList:
    limit, offset = pagination

    filters = []
    if doc_status is not None:
        filters.append(KnowledgeDocument.status == doc_status)
    if q and q.strip():
        filters.append(func.lower(KnowledgeDocument.name).like(f"%{q.strip().lower()}%"))

    documents = session.exec(
        select(KnowledgeDocument)
        .where(*filters)
        .order_by(KnowledgeDocument.updated_at.desc(), KnowledgeDocument.name)
    ).all()

    if agent_id is not None:
        documents = [
            document
            for document in documents
            if not document.agent_ids or agent_id in document.agent_ids
        ]

    total = len(documents)
    page = documents[offset : offset + limit]
    agents = agent_lookup(session)
    latest = _latest_jobs(session, [document.id for document in page])
    return KnowledgeDocumentList(
        items=[
            document_payload(
                document,
                agents,
                latest_job=latest.get(document.id),
            )
            for document in page
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/documents",
    response_model=KnowledgeSubmission,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_document(
    payload: KnowledgeDocumentCreate, session: WorkspaceSessionDep
) -> KnowledgeSubmission:
    validate_agent_ids(session, payload.agent_ids)
    document_id = payload.id or f"doc_{uuid4().hex}"
    if session.get(KnowledgeDocument, document_id) is not None:
        raise HTTPException(status_code=409, detail=f"Document '{document_id}' already exists")

    source_kind, source_url, stored_content = _source_for_create(payload.type, payload.content)
    now = utcnow()
    workspace_id = _workspace_id(session)
    document = KnowledgeDocument(
        id=document_id,
        name=payload.name,
        type=payload.type,
        content=stored_content,
        size_bytes=len(stored_content.encode("utf-8")),
        status="processing",
        revision=1,
        agent_ids=payload.agent_ids,
        created_at=now,
        updated_at=now,
    )
    session.add(document)
    session.flush()
    job = create_job(
        session,
        workspace_id=_workspace_id(session),
        document_id=document.id,
        operation="create",
        document_revision=document.revision,
        source_kind=source_kind,
        source_url=source_url,
        now=now,
    )
    touch_index(session, workspace_id, now=now)
    session.commit()
    session.refresh(document)
    session.refresh(job)
    _dispatch(session, job)
    return _submission(session, document, job)


@router.post(
    "/documents/upload",
    response_model=KnowledgeSubmission,
    status_code=status.HTTP_202_ACCEPTED,
)
async def upload_document(
    session: WorkspaceSessionDep,
    file: Annotated[UploadFile, File()],
    name: Annotated[str | None, Form(max_length=240)] = None,
    agent_ids: Annotated[str, Form()] = "",
) -> KnowledgeSubmission:
    data = await file.read()
    filename = Path(file.filename or "").name or "Uploaded document"
    try:
        document_type = validate_upload(filename, data)
    except IngestionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    ids = [part.strip() for part in agent_ids.split(",") if part.strip()]
    validate_agent_ids(session, ids)
    document_id = f"doc_{uuid4().hex}"
    if session.get(KnowledgeDocument, document_id) is not None:
        raise HTTPException(status_code=409, detail=f"Document '{document_id}' already exists")

    storage = get_storage()
    try:
        source_path = storage.save(
            _workspace_id(session), data, suffix=Path(filename).suffix.lower()
        )
    except StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Uploaded source material could not be stored",
        ) from exc

    now = utcnow()
    workspace_id = _workspace_id(session)
    document = KnowledgeDocument(
        id=document_id,
        name=(name or filename).strip()[:240],
        type=document_type,
        content="",
        size_bytes=len(data),
        status="processing",
        revision=1,
        agent_ids=ids,
        created_at=now,
        updated_at=now,
    )
    session.add(document)
    try:
        session.flush()
        job = create_job(
            session,
            workspace_id=_workspace_id(session),
            document_id=document.id,
            operation="create",
            document_revision=document.revision,
            source_kind="upload",
            source_path=source_path,
            source_name=filename,
            now=now,
        )
        touch_index(session, workspace_id, now=now)
        session.commit()
    except Exception:
        session.rollback()
        try:
            storage.delete(_workspace_id(session), source_path)
        except StorageError:
            logger.warning(
                "Knowledge upload cleanup failed workspace=%s",
                _workspace_id(session),
            )
        raise

    session.refresh(document)
    session.refresh(job)
    _dispatch(session, job)
    return _submission(session, document, job)


@router.get("/documents/{document_id}", response_model=KnowledgeDocumentDetail)
def get_document(document_id: str, session: WorkspaceSessionDep) -> KnowledgeDocumentDetail:
    document = get_document_or_404(session, document_id)
    agents = agent_lookup(session)
    return KnowledgeDocumentDetail(
        **document_payload(
            document,
            agents,
            include_content=True,
            latest_job=_latest_job(session, document_id),
        )
    )


@router.patch("/documents/{document_id}", response_model=KnowledgeSubmission)
def update_document(
    document_id: str,
    payload: KnowledgeDocumentUpdate,
    session: WorkspaceSessionDep,
    response: Response,
) -> KnowledgeSubmission:
    document = get_document_or_404(session, document_id, lock=True)
    data = payload.model_dump(exclude_unset=True)
    content = data.pop("content", None)

    if "agent_ids" in data:
        validate_agent_ids(session, data["agent_ids"])

    now = utcnow()
    workspace_id = _workspace_id(session)
    old_type = document.type
    new_type = data.get("type", document.type)
    metadata_changed = any(
        field in data and data[field] != getattr(document, field)
        for field in ("name", "type", "agent_ids")
    )
    for field, value in data.items():
        setattr(document, field, value)
    document.updated_at = now

    job: KnowledgeJob | None = None
    index_job: KnowledgeIndexJob | None = None
    if content is not None:
        source_kind, source_url, source_text = _source_for_update(new_type, content)
        pending = _latest_job(session, document_id)
        changed = (
            source_kind == "url"
            or new_type != old_type
            or content != document.content
            or (pending is not None and pending.status in {"queued", "running"})
        )
        if changed:
            document.revision += 1
            _mark_processing(document, now)
            session.add(document)
            session.flush()
            job = create_job(
                session,
                workspace_id=workspace_id,
                document_id=document.id,
                operation="update",
                document_revision=document.revision,
                source_kind=source_kind,
                source_text=source_text,
                source_url=source_url,
                now=now,
            )
            touch_index(session, workspace_id, now=now)
            response.status_code = status.HTTP_202_ACCEPTED
    elif metadata_changed:
        session.add(document)
        index_job = _schedule_index_rebuild(session, now)

    session.add(document)
    session.commit()
    session.refresh(document)
    if index_job is not None:
        session.refresh(index_job)
        _dispatch_index_job(session, index_job)
    if job is None:
        response.status_code = status.HTTP_200_OK
        return _submission(session, document, None)

    session.refresh(job)
    _dispatch(session, job)
    return _submission(session, document, job)


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(document_id: str, session: WorkspaceSessionDep) -> Response:
    document = get_document_or_404(session, document_id, lock=True)
    try:
        delete_document_records(session, document)
    except StorageError as exc:
        raise HTTPException(
            status_code=503, detail="Source cleanup failed; retry deleting the document"
        ) from exc
    index_job = _schedule_index_rebuild(session, utcnow())
    session.commit()
    if index_job is not None:
        session.refresh(index_job)
        _dispatch_index_job(session, index_job)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/documents/{document_id}/reindex",
    response_model=KnowledgeSubmission,
    status_code=status.HTTP_202_ACCEPTED,
)
def reindex(document_id: str, session: WorkspaceSessionDep) -> KnowledgeSubmission:
    document = get_document_or_404(session, document_id, lock=True)
    if not document.content.strip():
        raise HTTPException(
            status_code=422,
            detail="This document has no installed content to re-index; retry its failed job",
        )

    now = utcnow()
    workspace_id = _workspace_id(session)
    document.revision += 1
    _mark_processing(document, now)
    session.add(document)
    session.flush()
    job = create_job(
        session,
        workspace_id=workspace_id,
        document_id=document.id,
        operation="reindex",
        document_revision=document.revision,
        source_kind="document",
        now=now,
    )
    touch_index(session, workspace_id, now=now)
    session.commit()
    session.refresh(document)
    session.refresh(job)
    _dispatch(session, job)
    return _submission(session, document, job)


@router.get("/documents/{document_id}/chunks", response_model=KnowledgeChunkList)
def list_chunks(document_id: str, session: WorkspaceSessionDep) -> KnowledgeChunkList:
    get_document_or_404(session, document_id)
    chunks = session.exec(
        select(KnowledgeChunk)
        .where(KnowledgeChunk.document_id == document_id)
        .order_by(KnowledgeChunk.ordinal)
    ).all()
    return KnowledgeChunkList(
        document_id=document_id,
        items=list(chunks),
        total=len(chunks),
    )


@router.get("/jobs", response_model=KnowledgeJobList)
def list_jobs(
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
    document_id: Annotated[str | None, Query(max_length=64)] = None,
    job_status: Annotated[KnowledgeJobStatus | None, Query(alias="status")] = None,
) -> KnowledgeJobList:
    limit, offset = pagination
    filters = []
    if document_id is not None:
        filters.append(KnowledgeJob.document_id == document_id)
    if job_status is not None:
        filters.append(KnowledgeJob.status == job_status)

    jobs = session.exec(
        select(KnowledgeJob)
        .where(*filters)
        .order_by(KnowledgeJob.created_at.desc(), KnowledgeJob.id.desc())
    ).all()
    total = len(jobs)
    page = jobs[offset : offset + limit]
    documents = {
        document.id: document
        for document in session.exec(
            select(KnowledgeDocument).where(
                KnowledgeDocument.id.in_([job.document_id for job in page])
            )
        ).all()
    }
    return KnowledgeJobList(
        items=[
            job_read(job, documents[job.document_id])
            for job in page
            if job.document_id in documents
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/jobs/{job_id}", response_model=KnowledgeJobRead)
def get_job(job_id: str, session: WorkspaceSessionDep) -> KnowledgeJobRead:
    job = session.get(KnowledgeJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    document = session.get(KnowledgeDocument, job.document_id)
    if document is None:
        raise HTTPException(status_code=404, detail=f"Document for job '{job_id}' not found")
    return job_read(job, document)


@router.post(
    "/jobs/{job_id}/retry",
    response_model=KnowledgeSubmission,
    status_code=status.HTTP_202_ACCEPTED,
)
def retry(job_id: str, session: WorkspaceSessionDep) -> KnowledgeSubmission:
    if session.get(KnowledgeJob, job_id) is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    try:
        job = retry_job(session, job_id=job_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except JobSourceMissingError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except JobNotRetryableError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    document = get_document_or_404(session, job.document_id)
    session.refresh(job)
    _dispatch(session, job)
    return _submission(session, document, job)


@router.post("/search", response_model=KnowledgeSearchResponse)
def search(
    payload: KnowledgeSearchRequest, session: WorkspaceSessionDep
) -> KnowledgeSearchResponse:
    if payload.agent_id is not None and session.get(Agent, payload.agent_id) is None:
        raise HTTPException(status_code=404, detail=f"Agent '{payload.agent_id}' not found")
    return search_knowledge(
        session,
        payload.query,
        agent_id=payload.agent_id,
        top_k=payload.top_k,
    )


@router.get("/stats", response_model=KnowledgeStats)
def stats(session: WorkspaceSessionDep) -> KnowledgeStats:
    documents = session.exec(select(KnowledgeDocument)).all()
    status_counts = {"indexed": 0, "processing": 0, "failed": 0}
    for document in documents:
        status_counts[document.status] = status_counts.get(document.status, 0) + 1
    return KnowledgeStats(
        documents=len(documents),
        chunks=sum(document.chunks_count for document in documents),
        tokens=sum(document.tokens_count for document in documents),
        indexed=status_counts["indexed"],
        processing=status_counts["processing"],
        failed=status_counts["failed"],
    )


@router.get("/indexes", response_model=KnowledgeIndexList)
def list_indexes(session: WorkspaceSessionDep) -> KnowledgeIndexList:
    index = session.get(KnowledgeIndex, _workspace_id(session))
    versions = session.exec(
        select(KnowledgeIndexVersion).order_by(
            KnowledgeIndexVersion.created_at.desc(), KnowledgeIndexVersion.id.desc()
        )
    ).all()
    active_id = index.active_version_id if index is not None else None
    return KnowledgeIndexList(
        active_version_id=active_id,
        active_version_stale=bool(index and index.active_version_stale),
        building_job_id=index.building_job_id if index is not None else None,
        rebuild_requested=bool(index and index.rebuild_requested),
        versions=[
            KnowledgeIndexVersionRead(
                **version_payload(version, active=version.id == active_id)
            )
            for version in versions
        ],
    )


@router.post(
    "/indexes/build",
    response_model=KnowledgeIndexBuildResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def build_index_version(
    payload: KnowledgeIndexBuildRequest,
    session: WorkspaceSessionDep,
    admin: AdminDep,
) -> KnowledgeIndexBuildResponse:
    now = utcnow()
    job, created = request_index_build(
        session,
        workspace_id=_workspace_id(session),
        requested_by=admin.user.id,
        reason=payload.reason.strip() or "manual",
        now=now,
    )
    session.commit()
    session.refresh(job)
    version = session.get(KnowledgeIndexVersion, job.version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="Index version not found")
    if job.status == "queued":
        _dispatch_index_job(session, job)
    index = session.get(KnowledgeIndex, _workspace_id(session))
    return KnowledgeIndexBuildResponse(
        version=KnowledgeIndexVersionRead(
            **version_payload(
                version,
                active=bool(index and index.active_version_id == version.id),
            )
        ),
        job_id=job.id,
        job_status=job.status,
        created=created,
    )


@router.get("/indexes/jobs/{job_id}", response_model=KnowledgeIndexJobRead)
def get_index_job(job_id: str, session: WorkspaceSessionDep) -> KnowledgeIndexJobRead:
    job = session.get(KnowledgeIndexJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Index build job not found")
    return KnowledgeIndexJobRead(
        id=job.id,
        version_id=job.version_id,
        status=job.status,
        attempts=job.attempts,
        created_at=job.created_at,
        finished_at=job.finished_at,
    )


@router.post(
    "/indexes/{version_id}/activate",
    response_model=KnowledgeIndexVersionRead,
)
def activate_index_version(
    version_id: str,
    session: WorkspaceSessionDep,
    admin: AdminDep,
) -> KnowledgeIndexVersionRead:
    version = session.get(KnowledgeIndexVersion, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail=f"Index version '{version_id}' not found")
    try:
        activate_version(session, version=version)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    session.commit()
    session.refresh(version)
    return KnowledgeIndexVersionRead(**version_payload(version, active=True))


@router.delete("/indexes/{version_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_index_version(
    version_id: str,
    session: WorkspaceSessionDep,
    admin: AdminDep,
) -> Response:
    version = session.get(KnowledgeIndexVersion, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail=f"Index version '{version_id}' not found")
    try:
        delete_version(session, version=version)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
