"""Publication freezes executable configuration; credentials remain revocable references."""

import hashlib
import json
from datetime import datetime
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import JSON, Column, event
from sqlmodel import Field as DBField
from sqlmodel import SQLModel, select

from app.api.deps import AdminDep, WorkspaceSessionDep
from app.core.config import get_settings
from app.embeddings import (
    EmbeddingIdentity,
    EmbeddingModelMismatchError,
    current_embedding_identity,
)
from app.execution_config import current_config
from app.models import (
    Agent,
    AgentConnection,
    AgentWorkflow,
    Guardrail,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeIndex,
    KnowledgeIndexDocument,
    KnowledgeIndexVersion,
    Procedure,
    ProviderConnection,
    Tool,
    utcnow,
)
from app.services import agent_snapshot
from app.tool_secrets import sensitive_header


class AgentRelease(SQLModel, table=True):
    __tablename__ = "agent_releases"
    id: str = DBField(primary_key=True, max_length=64)
    workspace_id: str = DBField(foreign_key="workspaces.id", max_length=64, index=True)
    agent_id: str = DBField(foreign_key="agents.id", max_length=64, index=True)
    label: str = DBField(default="", max_length=120)
    digest: str = DBField(max_length=64)
    knowledge_index_version_id: str | None = DBField(default=None, max_length=64, index=True)
    snapshot: dict = DBField(sa_column=Column(JSON, nullable=False))
    created_by: str = DBField(max_length=64)
    created_at: datetime = DBField(default_factory=utcnow)


class AgentPublication(SQLModel, table=True):
    __tablename__ = "agent_publications"
    agent_id: str = DBField(primary_key=True, foreign_key="agents.id", max_length=64)
    workspace_id: str = DBField(foreign_key="workspaces.id", max_length=64, index=True)
    release_id: str = DBField(max_length=64)


@event.listens_for(AgentRelease, "before_update")
def reject_release_update(*_):
    raise RuntimeError("Published releases are immutable")


# Snapshot keys that carry customer knowledge. Removing them from a frozen
# release or a pinned session snapshot revokes retrieval after a workspace purge.
KNOWLEDGE_SNAPSHOT_KEYS = (
    "documents",
    "chunks",
    "knowledge_index",
    "knowledge_index_version_id",
)


def strip_embedded_knowledge(snapshot: dict | None) -> dict:
    """Return a copy of a release/execution snapshot without customer knowledge.

    Schema-2 snapshots pin an immutable index version by id; schema-1 snapshots
    embed documents and chunks inline. Both shapes are cleared so a workspace
    purge cannot leave retrievable customer material inside a frozen release or
    a running session's pinned configuration, while every non-knowledge field
    (agent, providers, tools, guardrails, procedures, workflow) is preserved.
    """

    if not isinstance(snapshot, dict):
        return {}
    cleaned = dict(snapshot)
    for key in KNOWLEDGE_SNAPSHOT_KEYS:
        cleaned.pop(key, None)
    return cleaned


def snapshot_digest(snapshot: dict) -> str:
    """Stable content digest so a sanitized snapshot stays internally consistent."""

    return hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()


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


def _active_index_version(
    session, agent
) -> tuple[KnowledgeIndex | None, KnowledgeIndexVersion | None]:
    index = session.get(KnowledgeIndex, agent.workspace_id)
    if index is None or not index.active_version_id or index.active_version_stale:
        return index, None
    version = session.get(KnowledgeIndexVersion, index.active_version_id)
    if (
        version is None
        or version.status != "ready"
        or version.workspace_id != agent.workspace_id
    ):
        return index, None
    return index, version


def capture_config(session, agent, *, require_ready_index: bool = False):
    def rows(model, statement):
        return [row.model_dump(mode="json") for row in session.exec(statement).all()]

    tools = session.exec(select(Tool).where(Tool.status != "disabled")).all()
    tool_data = []
    for tool in tools:
        if tool.agent_ids and agent.id not in tool.agent_ids:
            continue
        data = tool.model_dump(mode="json", exclude={"auth_secret", "headers"})
        data["headers"] = {
            key: value for key, value in tool.headers.items() if not sensitive_header(key)
        }
        data["credential_headers"] = [key for key in tool.headers if sensitive_header(key)]
        tool_data.append(data)

    index, version = _active_index_version(session, agent)
    if version is not None:
        identity = _version_identity(version)
        if identity.has_vectors:
            try:
                identity.require_compatible(
                    current_embedding_identity(), context="active index version"
                )
            except EmbeddingModelMismatchError as exc:
                if require_ready_index:
                    raise ValueError(str(exc)) from exc
                version = None

    snapshot: dict = {"schema": 1}
    if version is not None:
        identity = _version_identity(version)
        pinned_documents = session.exec(
            select(KnowledgeIndexDocument).where(
                KnowledgeIndexDocument.version_id == version.id
            )
        ).all()
        pinned_documents = [
            row
            for row in pinned_documents
            if not row.agent_ids or agent.id in row.agent_ids
        ]
        embedding = identity.as_dict()
        embedding.update(
            {
                "embedding_base_url": identity.endpoint,
                "embedding_model": identity.model,
                "embedding_dimensions": identity.dimensions,
            }
        )
        snapshot = {
            "schema": 2,
            "knowledge_index_version_id": version.id,
            "knowledge_index": {
                "id": version.id,
                "provider": version.provider,
                "model": version.model,
                "revision": version.model_revision,
                "dimensions": version.dimensions,
                "artifact": version.artifact,
                "artifact_revision": version.artifact_revision,
                "artifact_sha256": version.artifact_sha256,
                "document_count": len(pinned_documents),
                "chunk_count": sum(row.chunks_count for row in pinned_documents),
                "document_ids": sorted(row.source_document_id for row in pinned_documents),
                "ready_at": version.ready_at.isoformat() if version.ready_at else None,
            },
            "embedding": embedding,
            "documents": [
                {
                    "id": row.source_document_id,
                    "name": row.name,
                    "agent_ids": row.agent_ids,
                    "status": "indexed",
                    "revision": row.source_revision,
                }
                for row in pinned_documents
            ],
        }
    else:
        if index is not None and require_ready_index:
            raise ValueError(
                "Knowledge sources changed; build and activate a fresh index version "
                "before publishing"
            )
        documents = session.exec(
            select(KnowledgeDocument).where(KnowledgeDocument.status == "indexed")
        ).all()
        documents = [
            row for row in documents if not row.agent_ids or agent.id in row.agent_ids
        ]
        ids = [row.id for row in documents]
        chunks = (
            session.exec(
                select(KnowledgeChunk).where(KnowledgeChunk.document_id.in_(ids))
            ).all()
            if ids
            else []
        )
        chunk_data = []
        for row in chunks:
            vector = row.embedding
            chunk_data.append(
                {
                    "id": row.id,
                    "document_id": row.document_id,
                    "ordinal": row.ordinal,
                    "text": row.text,
                    "embedding": list(map(float, vector)) if vector is not None else None,
                }
            )
        snapshot["documents"] = [
            {
                "id": row.id,
                "name": row.name,
                "agent_ids": row.agent_ids,
                "status": row.status,
            }
            for row in documents
        ]
        snapshot["chunks"] = chunk_data

    binding = session.get(AgentConnection, agent.id)
    providers = {}
    for kind in ("llm", "speech"):
        connection_id = getattr(binding, f"{kind}_connection_id", None)
        record = session.get(ProviderConnection, connection_id) if connection_id else None
        if connection_id and (
            record is None or not record.credentials_encrypted or record.kind != kind
        ):
            raise ValueError("Assigned provider connection is unavailable")
        providers[kind] = (
            {key: getattr(record, key) for key in ("id", "endpoint", "model", "voice", "kind")}
            if record
            else None
        )
    # Optional preview-only synthesis. Older snapshots have no key, which
    # keeps their exact Deepgram path. The runtime ignores it on other channels.
    if binding and binding.tts_connection_id:
        tts = session.get(ProviderConnection, binding.tts_connection_id)
        providers["tts"] = (
            {key: getattr(tts, key) for key in ("id", "endpoint", "model", "voice", "kind")}
            if tts and tts.kind == "tts"
            else {"id": binding.tts_connection_id, "kind": "tts"}
        )
    workflows = rows(AgentWorkflow, select(AgentWorkflow).where(AgentWorkflow.agent_id == agent.id))
    workflow_data = workflows[0] if workflows else None
    if workflow_data:
        from app.workflow_engine import (
            WorkflowContractError,
            WorkflowValidationError,
            assert_workflow_executable,
        )

        try:
            assert_workflow_executable(
                workflow_data["nodes"],
                workflow_data["edges"],
                schema_version=int(workflow_data.get("schema_version", 1) or 1),
                available_tools={tool["name"] for tool in tool_data},
            )
        except (WorkflowContractError, WorkflowValidationError) as exc:
            raise ValueError(f"Workflow is invalid: {exc}") from exc
    if "embedding" not in snapshot:
        # Schema-1 inline snapshots carry the configured identity so legacy
        # readers keep their vector space instead of silently going lexical.
        embedding = current_embedding_identity().as_dict()
        embedding.update(
            {
                "embedding_base_url": get_settings().embedding_base_url,
                "embedding_model": get_settings().embedding_model,
                "embedding_dimensions": get_settings().embedding_dimensions,
            }
        )
        snapshot["embedding"] = embedding
    snapshot.update(
        {
            "agent": agent_snapshot(agent),
            "providers": providers,
            "tools": tool_data,
            "guardrails": rows(
                Guardrail,
                select(Guardrail)
                .where(Guardrail.agent_id == agent.id, Guardrail.enabled.is_(True))
                .order_by(Guardrail.created_at, Guardrail.id),
            ),
            "procedures": rows(
                Procedure,
                select(Procedure)
                .where(Procedure.agent_id == agent.id, Procedure.enabled.is_(True))
                .order_by(Procedure.position, Procedure.created_at, Procedure.id),
            ),
            "workflow": workflow_data,
        }
    )
    if len(json.dumps(snapshot).encode()) > 8_000_000:
        raise ValueError("Execution configuration exceeds 8 MB; reduce the attached knowledge set")
    return snapshot


def configured_tools(session):
    config = current_config.get()
    if config is None:
        return None
    result = []
    for item in config["tools"]:
        source = session.get(Tool, item["id"])
        if source is None or source.status == "disabled":
            raise RuntimeError("A pinned tool was removed or disabled")
        headers = dict(item["headers"])
        for name in item["credential_headers"]:
            if name not in source.headers:
                raise RuntimeError("A pinned tool credential header is unavailable")
            headers[name] = source.headers[name]
        data = {key: value for key, value in item.items() if key != "credential_headers"}
        result.append(Tool(**{**data, "headers": headers, "auth_secret": source.auth_secret}))
    return result


router = APIRouter(prefix="/agents", tags=["publication"])


class PublishRequest(BaseModel):
    label: str = Field(default="", max_length=120)


class ReleaseRead(BaseModel):
    id: str
    agent_id: str
    label: str
    digest: str
    knowledge_index_version_id: str | None = None
    created_by: str
    created_at: datetime


@router.post("/{agent_id}/publish", response_model=ReleaseRead, status_code=201)
def publish(agent_id: str, payload: PublishRequest, session: WorkspaceSessionDep, admin: AdminDep):
    agent = session.exec(select(Agent).where(Agent.id == agent_id).with_for_update()).first()
    if agent is None:
        raise HTTPException(404, "Agent not found")
    try:
        snapshot = capture_config(session, agent, require_ready_index=True)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if not snapshot["providers"]["llm"]:
        raise HTTPException(409, "Assign a workspace LLM connection before publishing")
    release = AgentRelease(
        id=f"rel_{uuid4().hex}",
        agent_id=agent_id,
        label=payload.label,
        snapshot=snapshot,
        knowledge_index_version_id=snapshot.get("knowledge_index_version_id"),
        created_by=admin.user.id,
        digest=snapshot_digest(snapshot),
    )
    session.add(release)
    pointer = session.get(AgentPublication, agent_id) or AgentPublication(agent_id=agent_id)
    pointer.release_id = release.id
    session.add(pointer)
    session.commit()
    session.refresh(release)
    return ReleaseRead(**release.model_dump())


@router.get("/{agent_id}/releases", response_model=list[ReleaseRead])
def releases(agent_id: str, session: WorkspaceSessionDep):
    if session.get(Agent, agent_id) is None:
        raise HTTPException(404, "Agent not found")
    return [
        ReleaseRead(**row.model_dump())
        for row in session.exec(
            select(AgentRelease)
            .where(AgentRelease.agent_id == agent_id)
            .order_by(AgentRelease.created_at.desc()),
        ).all()
    ]
