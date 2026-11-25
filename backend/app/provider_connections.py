"""Workspace BYOK connections. Secrets never appear in response contracts."""

from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, SecretStr
from sqlmodel import select

from app.api.deps import AdminDep, WorkspaceSessionDep
from app.core.config import get_settings
from app.execution_config import current_config
from app.models import Agent, AgentConnection, ProviderConnection, ProviderEvent, utcnow
from app.provider_network import PublicProviderTransport, public_address
from app.security import decrypt_secret, encrypt_secret

router = APIRouter(prefix="/provider-connections", tags=["provider-connections"])


class ConnectionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["llm", "speech"]
    endpoint: str = Field(max_length=500)
    model: str = Field(min_length=1, max_length=100)
    api_key: SecretStr = Field(min_length=1, max_length=4096)
    voice: str = Field(
        default="flux-hannah-en",
        pattern=r"^(flux-[a-z]+-(en|hi)|aura(-2)?-[a-z]+-[a-z]{2})$",
    )


class ConnectionRead(BaseModel):
    id: str
    name: str
    kind: str
    endpoint: str
    model: str
    voice: str
    has_credentials: bool
    status: str
    updated_at: datetime


class RotateRequest(BaseModel):
    api_key: SecretStr = Field(min_length=1, max_length=4096)


class BindingRequest(BaseModel):
    llm_connection_id: str | None = None
    speech_connection_id: str | None = None


class ProviderEventRead(BaseModel):
    id: str
    connection_id: str
    actor_id: str
    action: str
    created_at: datetime


def validate_endpoint(endpoint: str, kind: str) -> str:
    parsed = urlsplit(endpoint)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.port not in (None, 443)
    ):
        raise ValueError(
            "Use an HTTPS endpoint on port 443 without credentials or query parameters"
        )
    if kind == "speech" and endpoint.rstrip("/") != "https://api.deepgram.com":
        raise ValueError("Speech connections require https://api.deepgram.com")
    allowed = get_settings().provider_allowed_hosts
    if parsed.hostname.lower() not in allowed:
        raise ValueError("Provider host must be enabled by the deployment administrator")
    public_address(parsed.hostname)
    return endpoint.rstrip("/")


def read_connection(record: ProviderConnection) -> ConnectionRead:
    return ConnectionRead(**record.model_dump(), has_credentials=bool(record.credentials_encrypted))


def connection_or_404(session, connection_id: str) -> ProviderConnection:
    record = session.get(ProviderConnection, connection_id)
    if record is None:
        raise HTTPException(404, "Provider connection not found")
    return record


def audit(session, record: ProviderConnection, action: str, actor: str) -> None:
    session.add(
        ProviderEvent(
            id=f"pe_{uuid4().hex}",
            connection_id=record.id,
            action=action,
            actor_id=actor,
        )
    )


@router.get("", response_model=list[ConnectionRead])
def list_connections(session: WorkspaceSessionDep):
    return [read_connection(row) for row in session.exec(select(ProviderConnection)).all()]


@router.get("/events", response_model=list[ProviderEventRead])
def list_events(session: WorkspaceSessionDep, admin: AdminDep):
    return [
        ProviderEventRead(**row.model_dump())
        for row in session.exec(
            select(ProviderEvent).order_by(ProviderEvent.created_at.desc()).limit(100),
        ).all()
    ]


@router.post("", response_model=ConnectionRead, status_code=201)
def create_connection(payload: ConnectionCreate, session: WorkspaceSessionDep, admin: AdminDep):
    try:
        endpoint = validate_endpoint(payload.endpoint, payload.kind)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if payload.kind == "speech" and payload.model != "nova-3":
        raise HTTPException(422, "The initial speech adapter requires nova-3")
    record = ProviderConnection(
        id=f"pc_{uuid4().hex}",
        **payload.model_dump(exclude={"api_key", "endpoint"}),
        endpoint=endpoint,
        credentials_encrypted=encrypt_secret(payload.api_key.get_secret_value()),
    )
    session.add(record)
    audit(session, record, "created", admin.user.id)
    session.commit()
    session.refresh(record)
    return read_connection(record)


@router.post("/{connection_id}/rotate", response_model=ConnectionRead)
def rotate_connection(
    connection_id: str,
    payload: RotateRequest,
    session: WorkspaceSessionDep,
    admin: AdminDep,
):
    record = connection_or_404(session, connection_id)
    record.credentials_encrypted = encrypt_secret(payload.api_key.get_secret_value())
    record.status = "untested"
    record.updated_at = utcnow()
    audit(session, record, "rotated", admin.user.id)
    session.add(record)
    session.commit()
    session.refresh(record)
    return read_connection(record)


@router.post("/{connection_id}/test", response_model=ConnectionRead)
def test_connection(connection_id: str, session: WorkspaceSessionDep, admin: AdminDep):
    record = connection_or_404(session, connection_id)
    if record.status == "revoked":
        raise HTTPException(409, "Rotate a new key before testing a revoked connection")
    try:
        validate_endpoint(record.endpoint, record.kind)
        key = decrypt_secret(record.credentials_encrypted)
        path = "/models" if record.kind == "llm" else "/v1/projects"
        auth = "Bearer" if record.kind == "llm" else "Token"
        with httpx.Client(
            timeout=10, follow_redirects=False, trust_env=False, transport=PublicProviderTransport()
        ) as client:
            with client.stream(
                "GET", record.endpoint + path, headers={"Authorization": f"{auth} {key}"}
            ) as response:
                record.status = "connected" if response.is_success else "error"
    except (httpx.HTTPError, ValueError, RuntimeError):
        record.status = "error"
    record.updated_at = utcnow()
    audit(session, record, f"tested:{record.status}", admin.user.id)
    session.add(record)
    session.commit()
    session.refresh(record)
    return read_connection(record)


@router.post("/{connection_id}/revoke", response_model=ConnectionRead)
def revoke_connection(connection_id: str, session: WorkspaceSessionDep, admin: AdminDep):
    record = connection_or_404(session, connection_id)
    record.credentials_encrypted = ""
    record.status = "revoked"
    record.updated_at = utcnow()
    audit(session, record, "revoked", admin.user.id)
    session.add(record)
    session.commit()
    session.refresh(record)
    return read_connection(record)


@router.get("/agents/{agent_id}", response_model=BindingRequest)
def get_binding(agent_id: str, session: WorkspaceSessionDep):
    if session.get(Agent, agent_id) is None:
        raise HTTPException(404, "Agent not found")
    binding = session.get(AgentConnection, agent_id)
    return BindingRequest(**binding.model_dump()) if binding else BindingRequest()


@router.put("/agents/{agent_id}", response_model=BindingRequest)
def bind_connections(
    agent_id: str,
    payload: BindingRequest,
    session: WorkspaceSessionDep,
    admin: AdminDep,
):
    if session.get(Agent, agent_id) is None:
        raise HTTPException(404, "Agent not found")
    for kind, connection_id in (
        ("llm", payload.llm_connection_id),
        ("speech", payload.speech_connection_id),
    ):
        if connection_id and connection_or_404(session, connection_id).kind != kind:
            raise HTTPException(422, "Provider connection kind does not match")
    binding = session.get(AgentConnection, agent_id) or AgentConnection(agent_id=agent_id)
    for field, value in payload.model_dump().items():
        setattr(binding, field, value)
    session.add(binding)
    session.commit()
    return payload


def runtime_connection(session, agent_id: str, kind: str) -> ProviderConnection | None:
    pinned = current_config.get()
    binding = session.get(AgentConnection, agent_id)
    connection_id = getattr(binding, f"{kind}_connection_id", None)
    if pinned is not None:
        selected = pinned["providers"].get(kind)
        connection_id = selected["id"] if selected else None
    if not connection_id:
        return None
    record = session.get(ProviderConnection, connection_id)
    if record is None or record.kind != kind or not record.credentials_encrypted:
        raise RuntimeError("Assigned provider connection is unavailable")
    if pinned is not None:
        record = record.model_copy(
            update={key: selected[key] for key in ("endpoint", "model", "voice")}
        )
    validate_endpoint(record.endpoint, record.kind)
    return record
