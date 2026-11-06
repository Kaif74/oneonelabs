from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, Query, Response, UploadFile, status
from sqlalchemy import func
from sqlmodel import Session, select

from app.api.deps import PaginationDep, WorkspaceSessionDep
from app.ingestion import IngestionError, UrlFetchError, extract_upload, fetch_url_text
from app.knowledge import reindex_document, search_knowledge
from app.models import Agent, KnowledgeChunk, KnowledgeDocument, utcnow
from app.schemas import (
    DocumentStatus,
    KnowledgeChunkList,
    KnowledgeDocumentCreate,
    KnowledgeDocumentDetail,
    KnowledgeDocumentList,
    KnowledgeDocumentUpdate,
    KnowledgeSearchRequest,
    KnowledgeSearchResponse,
    KnowledgeStats,
)

router = APIRouter(tags=["knowledge"], prefix="/knowledge")


def get_document_or_404(session: Session, document_id: str) -> KnowledgeDocument:
    document = session.get(KnowledgeDocument, document_id)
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


def document_payload(
    document: KnowledgeDocument,
    agents: dict[str, Agent],
    *,
    include_content: bool = False,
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
        "created_at": document.created_at,
        "updated_at": document.updated_at,
    }
    if include_content:
        payload["content"] = document.content
    return payload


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
    return KnowledgeDocumentList(
        items=[document_payload(document, agents) for document in page],
        total=total,
        limit=limit,
        offset=offset,
    )


def _resolve_content(document_type: str, content: str) -> str:
    """Fetch URL sources; keep pasted text as-is."""
    stripped = content.strip()
    if document_type != "URL" or not stripped.lower().startswith(("http://", "https://")):
        return content
    if any(char.isspace() for char in stripped):
        return content
    try:
        return fetch_url_text(stripped)
    except UrlFetchError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except IngestionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _create_document(
    session: Session,
    *,
    document_id: str,
    name: str,
    document_type: str,
    content: str,
    agent_ids: list[str],
) -> KnowledgeDocument:
    validate_agent_ids(session, agent_ids)
    if session.get(KnowledgeDocument, document_id) is not None:
        raise HTTPException(status_code=409, detail=f"Document '{document_id}' already exists")

    document = KnowledgeDocument(
        id=document_id,
        name=name,
        type=document_type,
        content=_resolve_content(document_type, content),
        agent_ids=agent_ids,
    )
    session.add(document)
    session.flush()
    reindex_document(session, document)
    session.commit()
    session.refresh(document)
    return document


@router.post(
    "/documents/upload",
    response_model=KnowledgeDocumentDetail,
    status_code=status.HTTP_201_CREATED,
)
async def upload_document(
    session: WorkspaceSessionDep,
    file: Annotated[UploadFile, File()],
    name: Annotated[str | None, Form(max_length=240)] = None,
    agent_ids: Annotated[str, Form()] = "",
) -> KnowledgeDocumentDetail:
    data = await file.read()
    try:
        content, document_type = extract_upload(file.filename or "", data)
    except IngestionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    ids = [part.strip() for part in agent_ids.split(",") if part.strip()]
    document = _create_document(
        session,
        document_id=f"doc_{uuid4().hex[:12]}",
        name=(name or file.filename or "Uploaded document").strip()[:240],
        document_type=document_type,
        content=content,
        agent_ids=ids,
    )
    agents = agent_lookup(session)
    return KnowledgeDocumentDetail(**document_payload(document, agents, include_content=True))


@router.post(
    "/documents",
    response_model=KnowledgeDocumentDetail,
    status_code=status.HTTP_201_CREATED,
)
def create_document(
    payload: KnowledgeDocumentCreate, session: WorkspaceSessionDep
) -> KnowledgeDocumentDetail:
    document = _create_document(
        session,
        document_id=payload.id or f"doc_{uuid4().hex[:12]}",
        name=payload.name,
        document_type=payload.type,
        content=payload.content,
        agent_ids=payload.agent_ids,
    )
    agents = agent_lookup(session)
    return KnowledgeDocumentDetail(**document_payload(document, agents, include_content=True))


@router.get("/documents/{document_id}", response_model=KnowledgeDocumentDetail)
def get_document(document_id: str, session: WorkspaceSessionDep) -> KnowledgeDocumentDetail:
    document = get_document_or_404(session, document_id)
    agents = agent_lookup(session)
    return KnowledgeDocumentDetail(**document_payload(document, agents, include_content=True))


@router.patch("/documents/{document_id}", response_model=KnowledgeDocumentDetail)
def update_document(
    document_id: str, payload: KnowledgeDocumentUpdate, session: WorkspaceSessionDep
) -> KnowledgeDocumentDetail:
    document = get_document_or_404(session, document_id)
    data = payload.model_dump(exclude_unset=True)

    if "agent_ids" in data:
        validate_agent_ids(session, data["agent_ids"])

    content_changed = "content" in data and data["content"] != document.content
    for field, value in data.items():
        setattr(document, field, value)

    if content_changed:
        reindex_document(session, document)
    else:
        document.updated_at = utcnow()

    session.add(document)
    session.commit()
    session.refresh(document)

    agents = agent_lookup(session)
    return KnowledgeDocumentDetail(**document_payload(document, agents, include_content=True))


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(document_id: str, session: WorkspaceSessionDep) -> Response:
    document = get_document_or_404(session, document_id)
    chunks = session.exec(
        select(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id)
    ).all()
    for chunk in chunks:
        session.delete(chunk)
    session.delete(document)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/documents/{document_id}/reindex", response_model=KnowledgeDocumentDetail)
def reindex(document_id: str, session: WorkspaceSessionDep) -> KnowledgeDocumentDetail:
    document = get_document_or_404(session, document_id)
    reindex_document(session, document)
    session.commit()
    session.refresh(document)
    agents = agent_lookup(session)
    return KnowledgeDocumentDetail(**document_payload(document, agents, include_content=True))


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
