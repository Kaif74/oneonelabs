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
from app.execution_config import current_config
from app.models import (
    Agent,
    AgentConnection,
    AgentWorkflow,
    Guardrail,
    KnowledgeChunk,
    KnowledgeDocument,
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


def capture_config(session, agent):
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
    documents = session.exec(
        select(KnowledgeDocument).where(KnowledgeDocument.status == "indexed")
    ).all()
    documents = [row for row in documents if not row.agent_ids or agent.id in row.agent_ids]
    ids = [row.id for row in documents]
    chunks = (
        session.exec(select(KnowledgeChunk).where(KnowledgeChunk.document_id.in_(ids))).all()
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
    snapshot = {
        "embedding": {
            key: getattr(get_settings(), key)
            for key in (
                "embedding_base_url",
                "embedding_model",
                "embedding_dimensions",
            )
        },
        "schema": 1,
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
        "documents": [
            {"id": row.id, "name": row.name, "agent_ids": row.agent_ids, "status": row.status}
            for row in documents
        ],
        "chunks": chunk_data,
    }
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
    created_by: str
    created_at: datetime


@router.post("/{agent_id}/publish", response_model=ReleaseRead, status_code=201)
def publish(agent_id: str, payload: PublishRequest, session: WorkspaceSessionDep, admin: AdminDep):
    agent = session.exec(select(Agent).where(Agent.id == agent_id).with_for_update()).first()
    if agent is None:
        raise HTTPException(404, "Agent not found")
    try:
        snapshot = capture_config(session, agent)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if not snapshot["providers"]["llm"]:
        raise HTTPException(409, "Assign a workspace LLM connection before publishing")
    release = AgentRelease(
        id=f"rel_{uuid4().hex}",
        agent_id=agent_id,
        label=payload.label,
        snapshot=snapshot,
        created_by=admin.user.id,
        digest=hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest(),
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
