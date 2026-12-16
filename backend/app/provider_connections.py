"""Workspace BYOK connections. Secrets never appear in response contracts."""

from datetime import datetime
from functools import partial
from threading import BoundedSemaphore
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from anyio import from_thread
from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm.attributes import flag_modified
from sqlmodel import select

from app.api.deps import AdminDep, WorkspaceSessionDep
from app.api.provider_verify_limit import VerifyConnectionBodyLimitRoute
from app.core.config import get_settings
from app.execution_config import current_config
from app.limits import shared_limit
from app.models import Agent, AgentConnection, ProviderConnection, ProviderEvent, utcnow
from app.provider_catalog import catalog_for, verification_preset
from app.provider_models import (
    DEEPGRAM_ENDPOINT,
    DEEPGRAM_STT_MODELS,
    DEEPGRAM_VOICE_PATTERN,
    GROQ_ENDPOINT,
    ModelCatalog,
    fetch_model_catalog,
)
from app.provider_network import PublicProviderTransport, public_address
from app.provider_verification import ProviderProbeError, probe_groq_chat_completion
from app.security import decrypt_secret, encrypt_secret

router = APIRouter(prefix="/provider-connections", tags=["provider-connections"])
_VERIFY_SLOTS = BoundedSemaphore(4)


class ConnectionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["llm", "speech"]
    endpoint: str = Field(max_length=500)
    model: str = Field(min_length=1, max_length=100)
    api_key: SecretStr = Field(min_length=1, max_length=4096)
    voice: str = Field(
        default="aura-2-asteria-en",
        max_length=100,
        pattern=DEEPGRAM_VOICE_PATTERN,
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


class VerifyConnectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["openai", "groq"]
    api_key: SecretStr = Field(min_length=1, max_length=4096)
    model: str | None = Field(
        default=None, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9_./:-]*$"
    )
    name: str | None = Field(default=None, min_length=1, max_length=120)

    @model_validator(mode="before")
    @classmethod
    def _reject_unexpected_fields(cls, value):
        # The global validation handler suppresses input values but returns
        # field paths. Avoid echoing a user-supplied key as an unknown field name.
        if isinstance(value, dict) and value.keys() - {"provider", "api_key", "model", "name"}:
            raise ValueError("Only provider, API key, model and connection name are allowed")
        return value

    @field_validator("api_key")
    @classmethod
    def _valid_bearer(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if any(not 33 <= ord(char) <= 126 for char in raw):
            raise ValueError("Use a provider API key without spaces or control characters")
        return value


class TextVerificationRead(BaseModel):
    state: Literal["verified"] = "verified"
    capability: Literal["llm"] = "llm"
    mode: Literal["inference"] = "inference"
    model: str


class VerifyConnectionRead(BaseModel):
    connection: ConnectionRead
    verification: TextVerificationRead


class RotateRequest(BaseModel):
    api_key: SecretStr = Field(min_length=1, max_length=4096)


class CatalogRequest(RotateRequest):
    provider: Literal["deepgram", "groq"]


class ModelSelection(BaseModel):
    model: str = Field(min_length=1, max_length=100)
    voice: str | None = Field(default=None, max_length=100, pattern=DEEPGRAM_VOICE_PATTERN)


class BindingRequest(BaseModel):
    llm_connection_id: str | None = None
    speech_connection_id: str | None = None


class ProviderEventRead(BaseModel):
    id: str
    connection_id: str
    actor_id: str
    action: str
    created_at: datetime


class ProviderCatalogEntry(BaseModel):
    id: str
    label: str
    kind: Literal["llm", "speech"]
    endpoint: str
    models: tuple[str, ...] = ()
    docs_url: str | None = None
    # False for generic allowlisted hosts whose endpoint may need a path prefix.
    known: bool
    verify_and_connect: bool = False
    default_model: str | None = None


class ProviderCatalogRead(BaseModel):
    providers: list[ProviderCatalogEntry]
    allow_custom: bool


def _allowed_endpoint(endpoint: str, kind: str) -> str:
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
    if kind == "speech" and endpoint.rstrip("/") != DEEPGRAM_ENDPOINT:
        raise ValueError(f"Speech connections require {DEEPGRAM_ENDPOINT}")
    settings = get_settings()
    if (
        not settings.provider_allow_any_host
        and parsed.hostname.lower() not in settings.provider_allowed_hosts
    ):
        raise ValueError("Provider host must be enabled by the deployment administrator")
    return endpoint.rstrip("/")


def validate_endpoint(endpoint: str, kind: str) -> str:
    endpoint = _allowed_endpoint(endpoint, kind)
    public_address(urlsplit(endpoint).hostname or "")
    return endpoint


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


def _catalog(endpoint: str, kind: str, key: str) -> ModelCatalog:
    try:
        validate_endpoint(endpoint, kind)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        return fetch_model_catalog(endpoint, key)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in {401, 403}:
            raise HTTPException(422, "The provider rejected this API key") from None
        raise HTTPException(502, "The provider model catalog is unavailable") from None
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "The provider model catalog is unavailable") from None


def _validate_model(kind: str, model: str) -> None:
    if kind == "speech" and model not in DEEPGRAM_STT_MODELS:
        raise HTTPException(422, "Choose a supported Deepgram streaming STT model")


@router.post("/model-catalog", response_model=ModelCatalog)
def preview_models(payload: CatalogRequest, admin: AdminDep):
    endpoint, kind = (
        (DEEPGRAM_ENDPOINT, "speech") if payload.provider == "deepgram" else (GROQ_ENDPOINT, "llm")
    )
    return _catalog(endpoint, kind, payload.api_key.get_secret_value())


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


@router.get("/catalog", response_model=ProviderCatalogRead)
def provider_catalog(session: WorkspaceSessionDep) -> ProviderCatalogRead:
    settings = get_settings()
    return ProviderCatalogRead(
        providers=[ProviderCatalogEntry(**entry) for entry in catalog_for(settings)],
        allow_custom=settings.provider_allow_any_host,
    )


@router.post("", response_model=ConnectionRead, status_code=201)
def create_connection(payload: ConnectionCreate, session: WorkspaceSessionDep, admin: AdminDep):
    try:
        endpoint = validate_endpoint(payload.endpoint, payload.kind)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    _validate_model(payload.kind, payload.model)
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


def _verify_error(
    status: int, code: str, message: str, *, retry_after: int | None = None
) -> HTTPException:
    headers = {"Cache-Control": "no-store"}
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    return HTTPException(status, {"code": code, "message": message}, headers=headers)


def verify_and_connect(
    payload: VerifyConnectionRequest,
    session: WorkspaceSessionDep,
    admin: AdminDep,
    response: Response,
) -> VerifyConnectionRead:
    if admin.is_api_key or admin.session_id is None:
        raise HTTPException(403, "An interactive administrator session is required")
    preset = verification_preset(payload.provider)
    if preset is None or preset.id != "groq" or preset.verification_default_model is None:
        raise _verify_error(422, "provider_disabled", "This provider cannot be verified here.")
    try:
        # The network transport resolves and pins at the actual connection, inside
        # a total deadline. Only check static URL policy here; no duplicate DNS.
        endpoint = _allowed_endpoint(preset.endpoint, preset.kind)
    except ValueError:
        raise _verify_error(
            422, "provider_disabled", "This provider is not enabled by the deployment."
        ) from None
    model = payload.model or preset.verification_default_model
    if model not in preset.models:
        raise _verify_error(
            422,
            "provider_model_unsupported",
            "Choose a model supported by Verify & Connect for this provider.",
        )
    raw_key = payload.api_key.get_secret_value()
    if not _VERIFY_SLOTS.acquire(blocking=False):
        raise _verify_error(
            429, "verification_busy", "Verification is busy. Try again shortly.", retry_after=1
        )
    try:
        try:
            shared_limit(f"provider-verify:{admin.workspace.id}", 6, 60)
        except HTTPException as exc:
            if exc.status_code == 429:
                raise _verify_error(
                    429,
                    "verification_busy",
                    "This workspace has tried verification too often. Try again shortly.",
                    retry_after=int((exc.headers or {}).get("Retry-After", "60")),
                ) from None
            raise _verify_error(
                503, "verification_unavailable", "Verification is temporarily unavailable."
            ) from None
        try:
            # Check that encrypted storage is configured before making the paid
            # inference request. The ciphertext is not persisted yet.
            credentials = encrypt_secret(raw_key)
        except RuntimeError:
            raise _verify_error(
                503, "verification_unavailable", "Credential storage is not configured."
            ) from None
        try:
            from_thread.run(partial(probe_groq_chat_completion, endpoint, model, raw_key))
        except ProviderProbeError as exc:
            raise _verify_error(
                exc.status, exc.code, str(exc), retry_after=exc.retry_after
            ) from None
    finally:
        _VERIFY_SLOTS.release()

    # A failed probe never creates a provider connection or an audit event.
    # The verification is evidence about this request, not a standing guarantee.
    record = ProviderConnection(
        id=f"pc_{uuid4().hex}",
        name=(payload.name or "").strip() or preset.label,
        kind=preset.kind,
        endpoint=endpoint,
        model=model,
        credentials_encrypted=credentials,
        status="connected",
    )
    session.add(record)
    audit(session, record, "created", admin.user.id)
    audit(session, record, "verified:llm_inference", admin.user.id)
    try:
        session.flush()
        view = read_connection(record)
        session.commit()
    except SQLAlchemyError:
        session.rollback()
        raise _verify_error(
            503, "verification_unavailable", "The verified connection could not be saved."
        ) from None
    response.headers["Cache-Control"] = "no-store"
    return VerifyConnectionRead(connection=view, verification=TextVerificationRead(model=model))


router.add_api_route(
    "/verify-and-connect",
    verify_and_connect,
    methods=["POST"],
    response_model=VerifyConnectionRead,
    status_code=201,
    route_class_override=VerifyConnectionBodyLimitRoute,
)


@router.get("/{connection_id}/models", response_model=ModelCatalog)
def connection_models(connection_id: str, session: WorkspaceSessionDep, admin: AdminDep):
    record = connection_or_404(session, connection_id)
    if record.endpoint not in {DEEPGRAM_ENDPOINT, GROQ_ENDPOINT}:
        raise HTTPException(422, "Model discovery is available for Deepgram and Groq")
    if record.status == "revoked" or not record.credentials_encrypted:
        raise HTTPException(409, "Rotate the key before loading models")
    try:
        key = decrypt_secret(record.credentials_encrypted)
    except RuntimeError:
        raise HTTPException(409, "Rotate the key before loading models") from None
    return _catalog(record.endpoint, record.kind, key)


@router.patch("/{connection_id}/models", response_model=ConnectionRead)
def update_models(
    connection_id: str, payload: ModelSelection, session: WorkspaceSessionDep, admin: AdminDep
):
    record = connection_or_404(session, connection_id)
    _validate_model(record.kind, payload.model)
    if payload.voice is not None:
        if record.kind != "speech":
            raise HTTPException(422, "TTS models require a speech connection")
        record.voice = payload.voice
    record.model = payload.model
    record.updated_at = utcnow()
    audit(session, record, "models_updated", admin.user.id)
    session.add(record)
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
    # An overlapping test can change the stored status after this row was read.
    flag_modified(record, "status")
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
    tested_credentials = record.credentials_encrypted
    try:
        validate_endpoint(record.endpoint, record.kind)
        key = decrypt_secret(tested_credentials)
        path = "/models" if record.kind == "llm" else "/v1/projects"
        auth = "Bearer" if record.kind == "llm" else "Token"
        with httpx.Client(
            timeout=10, follow_redirects=False, trust_env=False, transport=PublicProviderTransport()
        ) as client:
            with client.stream(
                "GET", record.endpoint + path, headers={"Authorization": f"{auth} {key}"}
            ) as response:
                status = "connected" if response.is_success else "error"
    except (httpx.HTTPError, ValueError, RuntimeError):
        status = "error"

    updated = session.execute(
        update(ProviderConnection)
        .where(
            ProviderConnection.id == record.id,
            ProviderConnection.workspace_id == record.workspace_id,
            ProviderConnection.credentials_encrypted == tested_credentials,
            ProviderConnection.status != "revoked",
        )
        .values(status=status, updated_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    if updated.rowcount != 1:
        session.rollback()
        raise HTTPException(
            409, "Provider credentials changed during the test. Check the connection and try again."
        )
    audit(session, record, f"tested:{status}", admin.user.id)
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
