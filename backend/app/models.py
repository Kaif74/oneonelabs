from datetime import UTC, datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import JSON, BigInteger, Column, DateTime, Index, Text, UniqueConstraint, text
from sqlmodel import Field, SQLModel

EMBEDDING_DIMENSIONS = 768


def utcnow() -> datetime:
    return datetime.now(UTC)


class ProviderConnection(SQLModel, table=True):
    __tablename__ = "provider_connections"
    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    name: str = Field(max_length=120)
    kind: str = Field(max_length=16)
    endpoint: str = Field(max_length=500)
    model: str = Field(max_length=100)
    voice: str = Field(default="aura-2-asteria-en", max_length=100)
    credentials_encrypted: str = Field(sa_column=Column(Text, nullable=False))
    status: str = Field(default="untested", max_length=16)
    updated_at: datetime = Field(default_factory=utcnow)


class ProviderEvent(SQLModel, table=True):
    __tablename__ = "provider_events"
    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    connection_id: str = Field(max_length=64)
    actor_id: str = Field(max_length=64)
    action: str = Field(max_length=40)
    created_at: datetime = Field(default_factory=utcnow)


class AgentConnection(SQLModel, table=True):
    __tablename__ = "agent_connections"
    agent_id: str = Field(primary_key=True, foreign_key="agents.id", max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    llm_connection_id: str | None = Field(default=None, max_length=64)
    speech_connection_id: str | None = Field(default=None, max_length=64)


class ConnectionTicket(SQLModel, table=True):
    __tablename__ = "connection_tickets"
    token_hash: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    session_id: str = Field(max_length=64, index=True)
    user_id: str = Field(max_length=64)
    auth_hash: str = Field(max_length=64)
    transport: str = Field(max_length=16)
    expires_at: datetime
    used_at: datetime | None = None


class User(SQLModel, table=True):
    __tablename__ = "users"

    id: str = Field(primary_key=True, max_length=64)
    email: str = Field(max_length=200, unique=True, index=True)
    name: str = Field(max_length=120)
    password_hash: str = Field(default="", sa_column=Column(Text, nullable=False))
    avatar_color: str = Field(default="blue", max_length=16)
    last_login_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class Workspace(SQLModel, table=True):
    __tablename__ = "workspaces"

    id: str = Field(primary_key=True, max_length=64)
    name: str = Field(max_length=120)
    slug: str = Field(max_length=120, unique=True, index=True)
    plan: str = Field(default="pro", max_length=32)
    region: str = Field(default="us-east", max_length=32)
    timezone: str = Field(default="UTC", max_length=64)
    retention_days: int = Field(default=90, ge=1, le=3650)
    # Call recording is configured on by default. Capture still requires the
    # effective per-call policy prerequisites (disclosure and/or consent) to be
    # satisfied; see ``app.recordings``.
    recording_enabled: bool = Field(default=True)
    recording_consent_mode: str = Field(default="disclosure", max_length=16)
    recording_retention_days: int = Field(default=90, ge=1, le=3650)
    recording_disclosure_text: str = Field(
        default=(
            "This call may be recorded for quality and training purposes. "
            "Press 1 to continue, or 2 to decline recording."
        ),
        sa_column=Column(Text, nullable=False),
    )
    logo_url: str = Field(default="", sa_column=Column(Text, nullable=False))
    billing_email: str = Field(default="", max_length=200)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class WorkspaceMember(SQLModel, table=True):
    __tablename__ = "workspace_members"
    __table_args__ = (
        UniqueConstraint("workspace_id", "user_id", name="uq_workspace_members_pair"),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    user_id: str = Field(foreign_key="users.id", max_length=64, index=True)
    role: str = Field(default="member", max_length=16, index=True)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )


class AuthSession(SQLModel, table=True):
    __tablename__ = "auth_sessions"

    id: str = Field(primary_key=True, max_length=64)
    user_id: str = Field(foreign_key="users.id", max_length=64, index=True)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    token_hash: str = Field(max_length=64, unique=True, index=True)
    expires_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    last_seen_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )


class ApiKey(SQLModel, table=True):
    __tablename__ = "api_keys"

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    name: str = Field(max_length=120)
    prefix: str = Field(max_length=24, index=True)
    key_hash: str = Field(max_length=64, unique=True, index=True)
    role: str = Field(default="admin", max_length=16)
    # "role" is a legacy key whose authority is its workspace role; "scoped" is
    # a developer key whose authority is the ``scopes`` list and whose workspace
    # comes from this row, never from a member stand-in.
    key_type: str = Field(default="role", max_length=16, index=True)
    scopes: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    expires_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True, index=True)
    )
    last_used_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    revoked_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )


class AutomationEvent(SQLModel, table=True):
    """Audit trail for actions performed by developer API keys.

    Events are attributed to the API key that performed them, which is what
    lets an operator answer "what did this coding agent change?".
    """

    __tablename__ = "automation_events"

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    api_key_id: str = Field(max_length=64, index=True)
    action: str = Field(max_length=80, index=True)
    target: str = Field(default="", max_length=300)
    detail: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    created_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class Invitation(SQLModel, table=True):
    __tablename__ = "invitations"

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    email: str = Field(max_length=200, index=True)
    role: str = Field(default="member", max_length=16)
    token_hash: str = Field(max_length=64, unique=True, index=True)
    invited_by: str = Field(default="", max_length=64)
    accepted_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    expires_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )


class PasswordReset(SQLModel, table=True):
    __tablename__ = "password_resets"

    id: str = Field(primary_key=True, max_length=64)
    user_id: str = Field(foreign_key="users.id", max_length=64, index=True)
    token_hash: str = Field(max_length=64, unique=True, index=True)
    used_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    expires_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )


class Agent(SQLModel, table=True):
    __tablename__ = "agents"

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    name: str = Field(max_length=80, index=True)
    description: str = Field(default="", sa_column=Column(Text, nullable=False))
    initials: str = Field(default="", max_length=4)
    color: str = Field(default="stone", max_length=16)
    status: str = Field(default="draft", max_length=16, index=True)
    voice_id: str = Field(default="slt", max_length=64)
    voice_name: str = Field(default="SLT", max_length=64)
    llm_provider: str = Field(default="Local / vLLM", max_length=80)
    llm_model: str = Field(default="Qwen 3 8B", max_length=80)
    language: str = Field(default="English (US)", max_length=40)
    temperature: float = Field(default=0.6, ge=0, le=2)
    tags: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    first_message: str = Field(default="", sa_column=Column(Text, nullable=False))
    system_prompt: str = Field(default="", sa_column=Column(Text, nullable=False))
    metrics: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    setup: dict[str, bool] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class Conversation(SQLModel, table=True):
    __tablename__ = "conversations"

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    agent_id: str = Field(foreign_key="agents.id", max_length=64, index=True)
    agent_name: str = Field(max_length=80)
    user_name: str = Field(default="Anonymous", max_length=120)
    user_email: str = Field(default="", max_length=200)
    end_user_id: str | None = Field(default=None, max_length=64, index=True)
    channel: str = Field(default="Web", max_length=16, index=True)
    outcome: str = Field(default="In progress", max_length=40)
    sentiment: str = Field(default="neutral", max_length=16, index=True)
    duration_sec: int = Field(default=0, ge=0)
    cost: float = Field(default=0, ge=0)
    llm_cost: float = Field(default=0, ge=0)
    started_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )
    summary: str = Field(default="", sa_column=Column(Text, nullable=False))
    tags: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    score: float = Field(default=0, ge=0, le=100)
    transcript: list[dict[str, Any]] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    evaluation: dict[str, float] = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )


class KnowledgeDocument(SQLModel, table=True):
    __tablename__ = "knowledge_documents"

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    name: str = Field(max_length=240, index=True)
    type: str = Field(default="Text", max_length=16)
    content: str = Field(default="", sa_column=Column(Text, nullable=False))
    size_bytes: int = Field(default=0, ge=0)
    chunks_count: int = Field(default=0, ge=0)
    tokens_count: int = Field(default=0, ge=0)
    status: str = Field(default="indexed", max_length=16, index=True)
    revision: int = Field(default=0, ge=0, index=True)
    embedding_identity: dict[str, Any] | None = Field(
        default=None, sa_column=Column(JSON, nullable=True)
    )
    agent_ids: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class KnowledgeChunk(SQLModel, table=True):
    __tablename__ = "knowledge_chunks"

    id: int | None = Field(default=None, primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    document_id: str = Field(foreign_key="knowledge_documents.id", index=True, max_length=64)
    ordinal: int = Field(default=0, ge=0)
    text: str = Field(sa_column=Column(Text, nullable=False))
    tokens: int = Field(default=0, ge=0)
    embedding: list[float] | None = Field(
        default=None,
        sa_column=Column(
            Vector(EMBEDDING_DIMENSIONS).with_variant(JSON(), "sqlite"),
            nullable=True,
        ),
    )


class KnowledgeJob(SQLModel, table=True):
    """Durable outbox record for asynchronous knowledge work.

    The row is committed before a broker message is published. Recovery scans
    ``queued`` rows whose dispatch is missing/stale, so a lost publish cannot
    lose accepted work. Workers claim rows with a conditional update and carry
    ``claim_token`` through finalization to reject abandoned or superseded work.
    """

    __tablename__ = "knowledge_jobs"
    __table_args__ = (
        Index("ix_knowledge_jobs_status_available", "status", "available_at"),
        Index("ix_knowledge_jobs_workspace_status", "workspace_id", "status"),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    document_id: str = Field(
        foreign_key="knowledge_documents.id", max_length=64, index=True
    )
    operation: str = Field(default="reindex", max_length=16, index=True)
    status: str = Field(default="queued", max_length=16, index=True)
    document_revision: int = Field(default=0, ge=0)
    source_kind: str = Field(default="document", max_length=16)
    source_text: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    source_path: str | None = Field(default=None, max_length=500)
    source_name: str | None = Field(default=None, max_length=240)
    source_url: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    attempts: int = Field(default=0, ge=0)
    max_attempts: int = Field(default=3, ge=1, le=10)
    error: str = Field(default="", max_length=500)
    claim_token: str | None = Field(default=None, max_length=64)
    locked_by: str | None = Field(default=None, max_length=120)
    available_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )
    dispatched_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    lease_expires_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    started_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    finished_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class KnowledgeIndex(SQLModel, table=True):
    """Workspace pointer to the latest ready immutable index version."""

    __tablename__ = "knowledge_indexes"

    workspace_id: str = Field(primary_key=True, foreign_key="workspaces.id", max_length=64)
    active_version_id: str | None = Field(default=None, max_length=64, index=True)
    building_job_id: str | None = Field(default=None, max_length=64, index=True)
    active_version_stale: bool = Field(default=True)
    rebuild_requested: bool = Field(default=False)
    source_generation: int = Field(default=0, ge=0)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class KnowledgeIndexVersion(SQLModel, table=True):
    """Immutable snapshot of source documents, chunks and embedding identity."""

    __tablename__ = "knowledge_index_versions"
    __table_args__ = (
        Index("ix_knowledge_index_versions_workspace_status", "workspace_id", "status"),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    status: str = Field(default="building", max_length=16, index=True)
    provider: str = Field(default="lexical", max_length=16)
    model: str = Field(default="", max_length=200)
    model_revision: str = Field(default="", max_length=120)
    dimensions: int = Field(default=EMBEDDING_DIMENSIONS, ge=1)
    endpoint: str = Field(default="", max_length=500)
    artifact: str = Field(default="", max_length=200)
    artifact_revision: str = Field(default="", max_length=120)
    artifact_sha256: str = Field(default="", max_length=64)
    query_prefix: str = Field(default="", max_length=32)
    passage_prefix: str = Field(default="", max_length=32)
    normalize: bool = Field(default=True)
    pooling: str = Field(default="none", max_length=32)
    chunking: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )
    source_manifest: list[dict[str, Any]] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    document_count: int = Field(default=0, ge=0)
    chunk_count: int = Field(default=0, ge=0)
    token_count: int = Field(default=0, ge=0)
    failure_reason: str = Field(default="", max_length=1000)
    created_by: str = Field(default="", max_length=64)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    ready_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    failed_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class KnowledgeIndexJob(SQLModel, table=True):
    """Durable build request; mirrors the document job lease semantics."""

    __tablename__ = "knowledge_index_jobs"
    __table_args__ = (
        Index("ix_knowledge_index_jobs_status_available", "status", "available_at"),
        Index("ix_knowledge_index_jobs_workspace_status", "workspace_id", "status"),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    version_id: str = Field(foreign_key="knowledge_index_versions.id", max_length=64, index=True)
    status: str = Field(default="queued", max_length=16, index=True)
    requested_by: str = Field(default="", max_length=64)
    reason: str = Field(default="source_change", max_length=64)
    source_generation: int = Field(default=0, ge=0)
    attempts: int = Field(default=0, ge=0)
    max_attempts: int = Field(default=3, ge=1, le=10)
    error: str = Field(default="", max_length=1000)
    claim_token: str | None = Field(default=None, max_length=64)
    locked_by: str | None = Field(default=None, max_length=120)
    available_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )
    dispatched_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    lease_expires_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    started_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    finished_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class KnowledgeIndexDocument(SQLModel, table=True):
    """Document metadata copied into one immutable version."""

    __tablename__ = "knowledge_index_documents"
    __table_args__ = (
        UniqueConstraint(
            "version_id", "source_document_id", name="uq_knowledge_index_documents_version_source"
        ),
        Index(
            "ix_knowledge_index_documents_version_source",
            "version_id",
            "source_document_id",
        ),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    version_id: str = Field(
        foreign_key="knowledge_index_versions.id", max_length=64, index=True
    )
    source_document_id: str = Field(max_length=64, index=True)
    name: str = Field(max_length=240)
    type: str = Field(default="Text", max_length=16)
    content_hash: str = Field(default="", max_length=64)
    source_revision: int = Field(default=0, ge=0)
    size_bytes: int = Field(default=0, ge=0)
    chunks_count: int = Field(default=0, ge=0)
    tokens_count: int = Field(default=0, ge=0)
    agent_ids: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))


class KnowledgeIndexChunk(SQLModel, table=True):
    """Chunk text and vector copied into one immutable version."""

    __tablename__ = "knowledge_index_chunks"
    __table_args__ = (
        UniqueConstraint(
            "version_id",
            "source_document_id",
            "ordinal",
            name="uq_knowledge_index_chunks_version_document_ordinal",
        ),
        Index(
            "ix_knowledge_index_chunks_version_document",
            "version_id",
            "source_document_id",
            "ordinal",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    version_id: str = Field(
        foreign_key="knowledge_index_versions.id", max_length=64, index=True
    )
    index_document_id: str = Field(
        foreign_key="knowledge_index_documents.id", max_length=64, index=True
    )
    source_document_id: str = Field(max_length=64, index=True)
    ordinal: int = Field(default=0, ge=0)
    text: str = Field(sa_column=Column(Text, nullable=False))
    tokens: int = Field(default=0, ge=0)
    embedding: list[float] | None = Field(
        default=None,
        sa_column=Column(
            Vector(EMBEDDING_DIMENSIONS).with_variant(JSON(), "sqlite"),
            nullable=True,
        ),
    )


class WorkspacePurgeMarker(SQLModel, table=True):
    """Workspace-scoped boundary recorded when a destructive purge commits.

    The row is created or advanced inside the purge transaction so the boundary
    takes effect at commit. ``webhook_cutoff_at`` discards delivery work that
    predates the purge (an old queue message cannot recreate it), while
    ``knowledge_revoked_at`` revokes knowledge captured before the purge across
    draft search, pinned versions and legacy embedded releases.
    """

    __tablename__ = "workspace_purge_markers"

    workspace_id: str = Field(primary_key=True, foreign_key="workspaces.id", max_length=64)
    webhook_cutoff_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    knowledge_revoked_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )


class KnowledgeSourceCleanup(SQLModel, table=True):
    """Durable record of a source object that must be physically removed.

    File deletion cannot be synchronous inside the database transaction: a
    rollback must preserve the bytes, and a worker may die after unlinking the
    file but before acknowledging it. Each row is committed together with the
    removal of every source reference, so the background worker can retry until
    the object is gone. A missing object is success.
    """

    __tablename__ = "knowledge_source_cleanups"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id",
            "storage_key",
            name="uq_knowledge_source_cleanups_workspace_key",
        ),
        Index(
            "ix_knowledge_source_cleanups_status_available",
            "status",
            "available_at",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    storage_key: str = Field(max_length=500)
    document_id: str | None = Field(default=None, max_length=64, index=True)
    job_id: str | None = Field(default=None, max_length=64)
    status: str = Field(default="pending", max_length=16, index=True)
    attempts: int = Field(default=0, ge=0)
    last_error: str = Field(default="", max_length=500)
    available_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class Tool(SQLModel, table=True):
    __tablename__ = "tools"
    __table_args__ = (UniqueConstraint("workspace_id", "name", name="uq_tools_workspace_name"),)

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    name: str = Field(max_length=64, index=True)
    kind: str = Field(default="webhook", max_length=16, index=True)
    method: str = Field(default="POST", max_length=8)
    endpoint: str = Field(default="", sa_column=Column(Text, nullable=False))
    description: str = Field(default="", sa_column=Column(Text, nullable=False))
    parameters: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    headers: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    auth_type: str = Field(default="none", max_length=16)
    auth_header_name: str = Field(default="", max_length=120)
    auth_username: str = Field(default="", max_length=120)
    auth_secret: str = Field(default="", sa_column=Column(Text, nullable=False))
    timeout_seconds: float = Field(default=10, ge=1, le=60)
    max_retries: int = Field(default=0, ge=0, le=5)
    status: str = Field(default="ready", max_length=16, index=True)
    agent_ids: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    usage_count: int = Field(default=0, ge=0)
    error_count: int = Field(default=0, ge=0)
    last_called_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class ToolCall(SQLModel, table=True):
    __tablename__ = "tool_calls"

    id: int | None = Field(default=None, primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    tool_id: str = Field(foreign_key="tools.id", index=True, max_length=64)
    tool_name: str = Field(max_length=64)
    agent_id: str | None = Field(default=None, max_length=64, index=True)
    conversation_id: str | None = Field(default=None, max_length=64, index=True)
    status: str = Field(default="success", max_length=16, index=True)
    status_code: int | None = Field(default=None, ge=100, le=599)
    attempts: int = Field(default=1, ge=1)
    latency_ms: float = Field(default=0, ge=0)
    request_method: str = Field(default="POST", max_length=8)
    request_url: str = Field(default="", sa_column=Column(Text, nullable=False))
    arguments: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    response_body: str = Field(default="", sa_column=Column(Text, nullable=False))
    response_json: Any | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    error: str = Field(default="", sa_column=Column(Text, nullable=False))
    created_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class CarrierConnection(SQLModel, table=True):
    """Workspace-owned carrier account.

    ``account_ref`` is the carrier account identity (Twilio Account SID). It is
    globally unique so an inbound account cannot be claimed by two workspaces.
    The auth token is encrypted with the installation secret key and is never
    returned through an API contract.
    """

    __tablename__ = "carrier_connections"
    __table_args__ = (
        UniqueConstraint(
            "provider", "account_ref", name="uq_carrier_connections_provider_account"
        ),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    provider: str = Field(default="Twilio", max_length=16, index=True)
    name: str = Field(max_length=120)
    account_ref: str = Field(max_length=64)
    credentials_encrypted: str = Field(default="", sa_column=Column(Text, nullable=False))
    status: str = Field(default="untested", max_length=16, index=True)
    account_friendly_name: str = Field(default="", max_length=200)
    last_error: str = Field(default="", sa_column=Column(Text, nullable=False))
    verified_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_by: str = Field(default="", max_length=64)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class CarrierCredentialEvent(SQLModel, table=True):
    """Redacted audit trail for carrier credential and registration changes."""

    __tablename__ = "carrier_credential_events"

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    connection_id: str = Field(max_length=64, index=True)
    actor_id: str = Field(default="", max_length=64)
    action: str = Field(max_length=40, index=True)
    detail: str = Field(default="", max_length=240)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )


class CarrierNumber(SQLModel, table=True):
    """Verified carrier destination ownership.

    A row is created only after the carrier API confirms that the account owns
    the number and that the number supports voice. Inbound call routing resolves
    this table, not editable phone-number display metadata.
    """

    __tablename__ = "carrier_numbers"
    __table_args__ = (
        Index(
            "uq_carrier_numbers_provider_number_verified",
            "provider",
            "normalized_number",
            unique=True,
            sqlite_where=text("status = 'verified'"),
            postgresql_where=text("status = 'verified'"),
        ),
        Index(
            "uq_carrier_numbers_provider_sid_verified",
            "provider",
            "number_sid",
            unique=True,
            sqlite_where=text("status = 'verified'"),
            postgresql_where=text("status = 'verified'"),
        ),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    carrier_connection_id: str = Field(
        foreign_key="carrier_connections.id", max_length=64, index=True
    )
    phone_number_id: str = Field(foreign_key="phone_numbers.id", max_length=64, index=True)
    provider: str = Field(default="Twilio", max_length=16, index=True)
    account_sid: str = Field(max_length=64, index=True)
    number_sid: str = Field(max_length=64)
    normalized_number: str = Field(max_length=32, index=True)
    status: str = Field(default="verified", max_length=16, index=True)
    capabilities: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )
    verified_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class CarrierEvent(SQLModel, table=True):
    """Durable normalized carrier delivery.

    ``event_key`` is the documented deduplication identity. A repeated delivery
    of the same carrier event hashes to the same key and is ignored; the unique
    constraint is the concurrency-safe arbiter.
    """

    __tablename__ = "carrier_events"
    __table_args__ = (
        UniqueConstraint("provider", "event_key", name="uq_carrier_events_provider_event_key"),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    carrier_connection_id: str | None = Field(default=None, max_length=64, index=True)
    provider: str = Field(default="Twilio", max_length=16, index=True)
    account_sid: str = Field(max_length=64, index=True)
    event_type: str = Field(max_length=24, index=True)
    event_key: str = Field(max_length=64)
    call_sid: str = Field(default="", max_length=120, index=True)
    call_id: str | None = Field(default=None, max_length=64, index=True)
    call_status: str = Field(default="", max_length=32)
    normalized: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )
    occurred_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    received_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class PhoneNumber(SQLModel, table=True):
    __tablename__ = "phone_numbers"
    __table_args__ = (
        UniqueConstraint("workspace_id", "number", name="uq_phone_numbers_workspace_number"),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    number: str = Field(max_length=40, index=True)
    label: str = Field(max_length=120)
    provider: str = Field(default="Twilio", max_length=16, index=True)
    region: str = Field(default="United States", max_length=80)
    agent_id: str | None = Field(default=None, foreign_key="agents.id", max_length=64, index=True)
    status: str = Field(default="provisioning", max_length=16, index=True)
    inbound: int = Field(default=0, ge=0)
    monthly_cost: float = Field(default=0, ge=0)
    sip_uri: str = Field(default="", max_length=255)
    sip_username: str = Field(default="", max_length=120)
    sip_secret: str = Field(default="", sa_column=Column(Text, nullable=False))
    recording_enabled: bool = Field(default=True)
    consent_message: str = Field(
        default="This call may be recorded for quality and training purposes.",
        sa_column=Column(Text, nullable=False),
    )
    carrier_config: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class InstallationDiagnosticAttempt(SQLModel, table=True):
    """The current inbound setup diagnostic for a workspace."""

    __tablename__ = "installation_diagnostic_attempts"

    workspace_id: str = Field(foreign_key="workspaces.id", primary_key=True, max_length=64)
    id: str = Field(max_length=64)
    number_id: str = Field(max_length=64)
    agent_id: str = Field(max_length=64)
    release_id: str = Field(max_length=64)
    challenge: str = Field(max_length=8)
    started_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    expires_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    call_id: str | None = Field(default=None, max_length=64)
    result: str = Field(default="", max_length=24)


class Call(SQLModel, table=True):
    __tablename__ = "calls"
    __table_args__ = (
        Index(
            "uq_calls_provider_call_id",
            "provider_call_id",
            unique=True,
            sqlite_where=text("provider_call_id != ''"),
            postgresql_where=text("provider_call_id != ''"),
        ),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    phone_number_id: str = Field(foreign_key="phone_numbers.id", max_length=64, index=True)
    agent_id: str | None = Field(default=None, max_length=64, index=True)
    direction: str = Field(default="inbound", max_length=8, index=True)
    from_number: str = Field(default="", max_length=40)
    to_number: str = Field(default="", max_length=40)
    status: str = Field(default="completed", max_length=16, index=True)
    outcome: str = Field(default="Completed", max_length=40)
    sentiment: str = Field(default="neutral", max_length=16, index=True)
    duration_sec: int = Field(default=0, ge=0)
    cost: float = Field(default=0, ge=0)
    summary: str = Field(default="", sa_column=Column(Text, nullable=False))
    recording_url: str = Field(default="", sa_column=Column(Text, nullable=False))
    conversation_id: str | None = Field(default=None, max_length=64, index=True)
    runtime_session_id: str | None = Field(default=None, max_length=64, index=True)
    provider_call_id: str = Field(default="", max_length=120, index=True)
    carrier_account_sid: str = Field(default="", max_length=64, index=True)
    carrier_request_state: str = Field(default="none", max_length=16, index=True)
    transfer_state: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False, server_default=text("'{}'")),
    )
    campaign_id: str | None = Field(default=None, max_length=64, index=True)
    campaign_attempt_id: int | None = Field(default=None, index=True)
    voice_reservation_id: str | None = Field(default=None, max_length=64, index=True)
    carrier_requested_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    admission_entitlement_id: str | None = Field(default=None, max_length=64, index=True)
    admission_expires_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    admission_checked_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    # Local observations, not a carrier clock or acoustic measurements.
    carrier_answered_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    carrier_unanswered_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    voice_agent_ready_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    last_carrier_event_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    started_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )
    ended_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class CallRecordingPolicy(SQLModel, table=True):
    """Immutable-per-call snapshot of the effective recording policy.

    The policy is created when the call row is created, before any carrier
    request. Later workspace or phone-number configuration changes therefore do
    not retroactively change the consent contract for an in-flight call. Consent
    state is advanced only by typed evidence rows in
    :class:`RecordingConsentEvent`.
    """

    __tablename__ = "call_recording_policies"
    __table_args__ = (
        UniqueConstraint("call_id", name="uq_call_recording_policies_call"),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    call_id: str = Field(max_length=64, index=True)
    phone_number_id: str = Field(max_length=64, index=True)
    conversation_id: str | None = Field(default=None, max_length=64, index=True)
    runtime_session_id: str | None = Field(default=None, max_length=64, index=True)
    campaign_id: str | None = Field(default=None, max_length=64, index=True)
    enabled: bool = Field(default=True)
    mode: str = Field(default="disclosure", max_length=16, index=True)
    status: str = Field(default="pending", max_length=24, index=True)
    blocked_reason: str = Field(default="", max_length=80)
    disclosure_text: str = Field(default="", sa_column=Column(Text, nullable=False))
    disclosure_required: bool = Field(default=True)
    consent_required: bool = Field(default=True)
    consent_methods: list[str] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    policy_snapshot: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )
    disclosure_played_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    consent_granted_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    consent_withdrawn_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    capture_started_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class RecordingConsentEvent(SQLModel, table=True):
    """Typed disclosure/consent evidence for one call recording policy.

    ``event_key`` is a deterministic deduplication identity supplied by the
    producer. A caller pressing ``1`` twice, a retried workspace request, or a
    repeated carrier callback cannot create a second piece of evidence.
    """

    __tablename__ = "recording_consent_events"
    __table_args__ = (
        UniqueConstraint("event_key", name="uq_recording_consent_events_key"),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    policy_id: str = Field(max_length=64, index=True)
    call_id: str = Field(max_length=64, index=True)
    event_type: str = Field(max_length=24, index=True)
    method: str = Field(max_length=24)
    actor_type: str = Field(default="system", max_length=24)
    actor_id: str = Field(default="", max_length=200)
    event_key: str = Field(max_length=64)
    evidence: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )
    occurred_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )


class CallRecording(SQLModel, table=True):
    """One captured carrier recording and its private stored media.

    A row is created when capture is requested, before the provider confirms it.
    The provider recording SID is nullable until the start response or the first
    status callback supplies it. A unique ``(account_sid, provider_recording_sid)``
    constraint makes duplicate starts and duplicate callbacks idempotent.
    """

    __tablename__ = "call_recordings"
    __table_args__ = (
        UniqueConstraint(
            "account_sid",
            "provider_recording_sid",
            name="uq_call_recordings_account_recording",
        ),
        Index("ix_call_recordings_status_expires", "status", "expires_at"),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    call_id: str = Field(max_length=64, index=True)
    policy_id: str = Field(max_length=64, index=True)
    carrier_connection_id: str | None = Field(default=None, max_length=64, index=True)
    provider: str = Field(default="Twilio", max_length=16, index=True)
    account_sid: str = Field(max_length=64, index=True)
    provider_call_sid: str = Field(max_length=120, index=True)
    provider_recording_sid: str | None = Field(default=None, max_length=64, index=True)
    status: str = Field(default="requested", max_length=24, index=True)
    channels: str = Field(default="dual", max_length=8)
    track: str = Field(default="both", max_length=8)
    media_format: str = Field(default="mp3", max_length=8)
    duration_sec: int = Field(default=0, ge=0)
    size_bytes: int = Field(default=0, ge=0)
    storage_backend: str = Field(default="", max_length=16)
    storage_key: str = Field(default="", sa_column=Column(Text, nullable=False))
    checksum_sha256: str = Field(default="", max_length=64)
    requested_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    available_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    expires_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    last_callback_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    failure_reason: str = Field(default="", max_length=240)
    deletion_requested_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    deleted_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    deletion_attempts: int = Field(default=0, ge=0)
    deletion_error: str = Field(default="", max_length=240)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class RecordingJob(SQLModel, table=True):
    """Durable retrieval or deletion work for captured media.

    The job row is the source of truth. Celery messages only reference the job
    and workspace; the worker claims with a conditional update and finalizes
    under the claim token. A partial download never publishes a media row.
    """

    __tablename__ = "recording_jobs"
    __table_args__ = (
        Index(
            "uq_recording_jobs_active_recording_kind",
            "recording_id",
            "kind",
            unique=True,
            sqlite_where=text("status IN ('queued','running')"),
            postgresql_where=text("status IN ('queued','running')"),
        ),
        Index("ix_recording_jobs_status_available", "status", "available_at"),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    recording_id: str = Field(max_length=64, index=True)
    kind: str = Field(default="retrieve", max_length=16, index=True)
    status: str = Field(default="queued", max_length=16, index=True)
    attempts: int = Field(default=0, ge=0)
    max_attempts: int = Field(default=5, ge=1, le=20)
    available_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )
    claim_token: str | None = Field(default=None, max_length=64)
    claimed_by: str | None = Field(default=None, max_length=120)
    lease_expires_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True, index=True)
    )
    last_error: str = Field(default="", max_length=240)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class AgentTest(SQLModel, table=True):
    __tablename__ = "agent_tests"

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    agent_id: str = Field(foreign_key="agents.id", index=True, max_length=64)
    name: str = Field(max_length=120)
    description: str = Field(default="", sa_column=Column(Text, nullable=False))
    type: str = Field(default="scenario", max_length=16, index=True)
    status: str = Field(default="not_run", max_length=16, index=True)
    pass_rate: float = Field(default=0, ge=0, le=100)
    runs: int = Field(default=0, ge=0)
    last_run_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True, index=True)
    )
    scenario: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    success_criteria: list[str] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    forbidden_phrases: list[str] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    expected_tools: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    enabled: bool = Field(default=True)
    turn_expectations: list[dict[str, Any]] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    tool_fixtures: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class TestRun(SQLModel, table=True):
    __tablename__ = "test_runs"

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    test_id: str = Field(foreign_key="agent_tests.id", index=True, max_length=64)
    agent_id: str = Field(foreign_key="agents.id", index=True, max_length=64)
    status: str = Field(default="passed", max_length=16, index=True)
    runtime_session_id: str | None = Field(default=None, max_length=64)
    release_id: str | None = Field(default=None, max_length=64)
    configuration_digest: str = Field(default="", max_length=64)
    target: str = Field(default="legacy", max_length=16)
    tool_mode: str = Field(default="legacy", max_length=16)
    test_snapshot: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )
    turn_events: list[dict[str, Any]] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    score: float = Field(default=0, ge=0, le=100)
    turns: int = Field(default=0, ge=0)
    latency_ms: float = Field(default=0, ge=0)
    checks: list[dict[str, Any]] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    transcript: list[dict[str, Any]] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    error: str = Field(default="", sa_column=Column(Text, nullable=False))
    started_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    completed_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    created_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class ChannelDeployment(SQLModel, table=True):
    __tablename__ = "channel_deployments"

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    kind: str = Field(max_length=16, index=True)
    name: str = Field(max_length=80)
    description: str = Field(default="", sa_column=Column(Text, nullable=False))
    status: str = Field(default="setup", max_length=16, index=True)
    agent_id: str | None = Field(default=None, foreign_key="agents.id", max_length=64, index=True)
    conversations_24h: int = Field(default=0, ge=0)
    first_response_ms: int = Field(default=0, ge=0)
    live_since: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    uptime: float = Field(default=0, ge=0, le=100)
    error_rate: float = Field(default=0, ge=0, le=100)
    greeting: str = Field(default="", sa_column=Column(Text, nullable=False))
    allowed_domains: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    config: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    last_event_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class OutboundCampaign(SQLModel, table=True):
    __tablename__ = "outbound_campaigns"

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    name: str = Field(max_length=120, index=True)
    agent_id: str = Field(foreign_key="agents.id", max_length=64, index=True)
    status: str = Field(default="draft", max_length=16, index=True)
    contacts: int = Field(default=0, ge=0)
    completed: int = Field(default=0, ge=0)
    connected: int = Field(default=0, ge=0)
    connect_rate: float = Field(default=0, ge=0, le=100)
    meetings_booked: int = Field(default=0, ge=0)
    start_date: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    calling_window_start: int = Field(default=9, ge=0, le=23)
    calling_window_end: int = Field(default=20, ge=0, le=23)
    max_attempts: int = Field(default=3, ge=1, le=10)
    retry_delays_minutes: list[int] = Field(
        default_factory=lambda: [240, 1440, 4320],
        sa_column=Column(JSON, nullable=False),
    )
    consent_confirmed: bool = Field(default=False)
    consent_source: str = Field(default="", max_length=80)
    consent_confirmed_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    consent_confirmed_by: str = Field(default="", max_length=64)
    consent_withdrawn_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    pause_reason: str = Field(default="", max_length=40)
    paused_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    dnc_synced_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class CampaignContact(SQLModel, table=True):
    __tablename__ = "campaign_contacts"
    __table_args__ = (UniqueConstraint("campaign_id", "phone", name="uq_campaign_contacts_phone"),)

    id: int | None = Field(default=None, primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    campaign_id: str = Field(foreign_key="outbound_campaigns.id", max_length=64, index=True)
    phone: str = Field(max_length=40, index=True)
    name: str = Field(default="", max_length=120)
    status: str = Field(default="pending", max_length=16, index=True)
    attempts: int = Field(default=0, ge=0)
    last_attempt_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    last_call_id: str | None = Field(default=None, max_length=64)
    last_outcome: str = Field(default="", max_length=80)
    next_attempt_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True, index=True)
    )
    consent_confirmed: bool | None = Field(default=None)
    consent_source: str = Field(default="", max_length=80)
    consent_confirmed_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    consent_confirmed_by: str = Field(default="", max_length=200)
    consent_note: str = Field(default="", max_length=500)
    consent_withdrawn_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class CampaignDispatchRun(SQLModel, table=True):
    __tablename__ = "campaign_dispatch_runs"
    __table_args__ = (
        Index(
            "uq_campaign_dispatch_runs_request",
            "workspace_id",
            "campaign_id",
            "action",
            "idempotency_key",
            unique=True,
            sqlite_where=text("idempotency_key != ''"),
            postgresql_where=text("idempotency_key != ''"),
        ),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    campaign_id: str = Field(foreign_key="outbound_campaigns.id", max_length=64, index=True)
    action: str = Field(max_length=16, index=True)
    status: str = Field(default="queued", max_length=16, index=True)
    idempotency_key: str = Field(default="", max_length=128)
    request_hash: str = Field(default="", max_length=64)
    requested_by: str = Field(default="", max_length=64)
    response_status: int = Field(default=202)
    response_body: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )
    requested_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class CampaignDispatchJob(SQLModel, table=True):
    __tablename__ = "campaign_dispatch_jobs"
    __table_args__ = (
        Index(
            "uq_campaign_dispatch_jobs_active_contact",
            "contact_id",
            unique=True,
            sqlite_where=text(
                "contact_id IS NOT NULL AND status IN "
                "('queued','claimed','dialing','accepted','ambiguous')"
            ),
            postgresql_where=text(
                "contact_id IS NOT NULL AND status IN "
                "('queued','claimed','dialing','accepted','ambiguous')"
            ),
        ),
        Index("ix_campaign_dispatch_jobs_status_eligible", "status", "eligible_at"),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    campaign_id: str = Field(foreign_key="outbound_campaigns.id", max_length=64, index=True)
    run_id: str | None = Field(
        default=None, foreign_key="campaign_dispatch_runs.id", max_length=64, index=True
    )
    contact_id: int | None = Field(
        default=None, foreign_key="campaign_contacts.id", max_length=64, index=True
    )
    kind: str = Field(default="run", max_length=16, index=True)
    status: str = Field(default="queued", max_length=16, index=True)
    attempt_id: int | None = Field(default=None, index=True)
    attempt_count: int = Field(default=0, ge=0)
    eligible_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )
    dispatched_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    claim_token: str | None = Field(default=None, max_length=64)
    claimed_by: str | None = Field(default=None, max_length=120)
    lease_expires_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True, index=True)
    )
    pause_reason: str = Field(default="", max_length=40)
    last_error: str = Field(default="", sa_column=Column(Text, nullable=False))
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class CampaignAttempt(SQLModel, table=True):
    __tablename__ = "campaign_attempts"
    __table_args__ = (
        UniqueConstraint(
            "contact_id", "attempt_number", name="uq_campaign_attempts_contact_number"
        ),
        Index(
            "uq_campaign_attempts_active_contact",
            "contact_id",
            unique=True,
            sqlite_where=text("status IN ('claimed','dialing','accepted','ambiguous')"),
            postgresql_where=text("status IN ('claimed','dialing','accepted','ambiguous')"),
        ),
        Index("ix_campaign_attempts_campaign_status", "campaign_id", "status"),
    )

    id: int | None = Field(default=None, primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    campaign_id: str = Field(foreign_key="outbound_campaigns.id", max_length=64, index=True)
    contact_id: int = Field(foreign_key="campaign_contacts.id", max_length=64, index=True)
    job_id: str = Field(foreign_key="campaign_dispatch_jobs.id", max_length=64, index=True)
    call_id: str | None = Field(default=None, foreign_key="calls.id", max_length=64, index=True)
    attempt_number: int = Field(ge=1)
    status: str = Field(default="claimed", max_length=16, index=True)
    outcome: str = Field(default="", max_length=80)
    error: str = Field(default="", sa_column=Column(Text, nullable=False))
    provider_call_id: str = Field(default="", max_length=120, index=True)
    dialed_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    accepted_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    ended_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    reconciled_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    reconciled_by: str = Field(default="", max_length=64)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class DoNotCallEntry(SQLModel, table=True):
    __tablename__ = "do_not_call_entries"
    __table_args__ = (UniqueConstraint("workspace_id", "phone", name="uq_dnc_workspace_phone"),)

    id: int | None = Field(default=None, primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    phone: str = Field(max_length=40, index=True)
    reason: str = Field(default="Requested removal", max_length=120)
    source: str = Field(default="Manual", max_length=80)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )


class AnalyticsDaily(SQLModel, table=True):
    __tablename__ = "analytics_daily"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "agent_id", "day", name="uq_analytics_workspace_agent_day"
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    day: str = Field(max_length=10, index=True)
    agent_id: str = Field(foreign_key="agents.id", max_length=64, index=True)
    conversations: int = Field(default=0, ge=0)
    successful: int = Field(default=0, ge=0)
    avg_duration_sec: float = Field(default=0, ge=0)
    cost: float = Field(default=0, ge=0)
    llm_cost: float = Field(default=0, ge=0)
    csat: float = Field(default=0, ge=0, le=5)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )


class AppSetting(SQLModel, table=True):
    __tablename__ = "app_settings"

    workspace_id: str = Field(foreign_key="workspaces.id", primary_key=True, max_length=64)
    key: str = Field(primary_key=True, max_length=80)
    value: str = Field(default="", sa_column=Column(Text, nullable=False))
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class WebhookEndpoint(SQLModel, table=True):
    __tablename__ = "webhook_endpoints"

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    url: str = Field(sa_column=Column(Text, nullable=False))
    description: str = Field(default="", sa_column=Column(Text, nullable=False))
    events: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    status: str = Field(default="active", max_length=16, index=True)
    secret: str = Field(default="", sa_column=Column(Text, nullable=False))
    max_retries: int = Field(default=2, ge=0, le=5)
    failure_count: int = Field(default=0, ge=0)
    last_delivery_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    last_error: str = Field(default="", sa_column=Column(Text, nullable=False))
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class WebhookDelivery(SQLModel, table=True):
    __tablename__ = "webhook_deliveries"

    id: int | None = Field(default=None, primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    endpoint_id: str = Field(foreign_key="webhook_endpoints.id", max_length=64, index=True)
    event: str = Field(max_length=80, index=True)
    status: str = Field(default="failed", max_length=16, index=True)
    status_code: int | None = Field(default=None, ge=100, le=599)
    attempts: int = Field(default=1, ge=1)
    latency_ms: float = Field(default=0, ge=0)
    payload: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    response_body: str = Field(default="", sa_column=Column(Text, nullable=False))
    error: str = Field(default="", sa_column=Column(Text, nullable=False))
    created_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class WebhookDeliveryJob(SQLModel, table=True):
    """Durable delivery intent for one workspace event and endpoint.

    The row is the source of truth. Celery only carries the job and workspace
    identifiers. A producer snapshots the matching active subscriptions inside
    its own business transaction, so a rollback leaves no delivery. Delivery is
    at-least-once: a successful POST may be repeated when an acknowledgement is
    lost, and receivers must deduplicate on the stable delivery id.
    """

    __tablename__ = "webhook_delivery_jobs"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id",
            "event_id",
            "endpoint_id",
            name="uq_webhook_delivery_jobs_event_endpoint",
        ),
        Index("ix_webhook_delivery_jobs_status_available", "status", "available_at"),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    # The endpoint id is intentionally not a foreign key: an operator may delete
    # an endpoint while a delivery is still queued. The worker rechecks existence,
    # activity and workspace ownership immediately before sending.
    endpoint_id: str = Field(max_length=64, index=True)
    event_id: str = Field(max_length=80, index=True)
    event: str = Field(max_length=80, index=True)
    status: str = Field(default="queued", max_length=16, index=True)
    attempts: int = Field(default=0, ge=0)
    max_attempts: int = Field(default=5, ge=1, le=20)
    available_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )
    claim_token: str | None = Field(default=None, max_length=64)
    claimed_by: str | None = Field(default=None, max_length=120)
    lease_expires_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True, index=True)
    )
    pause_reason: str = Field(default="", max_length=40)
    payload: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    body_created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    last_status_code: int | None = Field(default=None, ge=100, le=599)
    last_error: str = Field(default="", max_length=240)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class WebhookDeliveryAttempt(SQLModel, table=True):
    """Append-only history for each delivery attempt.

    Only bounded diagnostic fields are stored. The signing secret and the raw
    response body are never persisted here, in the job row or in logs.
    """

    __tablename__ = "webhook_delivery_attempts"
    __table_args__ = (
        UniqueConstraint(
            "job_id", "attempt_number", name="uq_webhook_delivery_attempts_job_number"
        ),
        Index("ix_webhook_delivery_attempts_job_status", "job_id", "status"),
    )

    id: int | None = Field(default=None, primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    job_id: str = Field(foreign_key="webhook_delivery_jobs.id", max_length=64, index=True)
    attempt_number: int = Field(ge=1)
    status: str = Field(default="running", max_length=16, index=True)
    outcome: str = Field(default="", max_length=40)
    status_code: int | None = Field(default=None, ge=100, le=599)
    retryable: bool = Field(default=False)
    latency_ms: float = Field(default=0, ge=0)
    error: str = Field(default="", max_length=240)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class RuntimeSession(SQLModel, table=True):
    __tablename__ = "runtime_sessions"

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    agent_id: str = Field(foreign_key="agents.id", index=True, max_length=64)
    conversation_id: str = Field(foreign_key="conversations.id", index=True, max_length=64)
    channel_id: str | None = Field(
        default=None, foreign_key="channel_deployments.id", max_length=64, index=True
    )
    channel: str = Field(default="Web", max_length=16, index=True)
    status: str = Field(default="active", max_length=16, index=True)
    preview: bool = Field(default=False)
    voice_worker_id: str | None = Field(default=None, max_length=200)
    voice_generation: int = Field(
        default=0, sa_column=Column(BigInteger, nullable=False, server_default="0")
    )
    voice_lease_until: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True, index=True)
    )
    release_id: str | None = Field(default=None, max_length=64)
    knowledge_index_version_id: str | None = Field(default=None, max_length=64, index=True)
    admission_entitlement_id: str | None = Field(default=None, max_length=64)
    admission_expires_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    admission_checked_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    session_deadline_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True, index=True)
    )
    execution_snapshot: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )
    user_name: str = Field(default="Anonymous", max_length=120)
    user_email: str = Field(default="", max_length=200)
    turn_count: int = Field(default=0, ge=0)
    workflow_state: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )
    ended_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )


class Guardrail(SQLModel, table=True):
    __tablename__ = "guardrails"

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    agent_id: str = Field(foreign_key="agents.id", max_length=64, index=True)
    name: str = Field(max_length=120)
    kind: str = Field(default="blocklist", max_length=24, index=True)
    action: str = Field(default="block", max_length=16)
    config: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    enabled: bool = Field(default=True)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class Procedure(SQLModel, table=True):
    __tablename__ = "procedures"

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    agent_id: str = Field(foreign_key="agents.id", max_length=64, index=True)
    name: str = Field(max_length=120)
    description: str = Field(default="", sa_column=Column(Text, nullable=False))
    trigger: str = Field(default="", max_length=240)
    steps: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    position: int = Field(default=0, ge=0)
    enabled: bool = Field(default=True)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class AgentVersion(SQLModel, table=True):
    __tablename__ = "agent_versions"
    __table_args__ = (
        UniqueConstraint("agent_id", "version", name="uq_agent_versions_agent_version"),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    agent_id: str = Field(foreign_key="agents.id", max_length=64, index=True)
    version: int = Field(ge=1)
    label: str = Field(default="", max_length=120)
    snapshot: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    created_by: str = Field(default="", max_length=64)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )


class AgentWorkflow(SQLModel, table=True):
    __tablename__ = "agent_workflows"
    __table_args__ = (UniqueConstraint("agent_id", name="uq_agent_workflows_agent"),)

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    agent_id: str = Field(foreign_key="agents.id", max_length=64, index=True)
    schema_version: int = Field(default=1, ge=1, le=2)
    nodes: list[dict[str, Any]] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    edges: list[dict[str, Any]] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    updated_by: str = Field(default="", max_length=64)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class WorkflowRoutingTest(SQLModel, table=True):
    __tablename__ = "workflow_routing_tests"
    __table_args__ = (
        Index("ix_workflow_routing_tests_scope", "workspace_id", "agent_id"),
    )

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, ondelete="CASCADE")
    agent_id: str = Field(foreign_key="agents.id", max_length=64, ondelete="CASCADE")
    name: str = Field(max_length=80)
    turns: list[dict[str, Any]] = Field(sa_column=Column(JSON, nullable=False))
    # Legacy array, or a JSON object containing the array and an opt-in terminal outcome.
    expected_transitions: list[dict[str, Any]] | dict[str, Any] = Field(
        sa_column=Column(JSON, nullable=False)
    )
    expected_end_node_id: str | None = Field(default=None, max_length=64)
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )


class EndUser(SQLModel, table=True):
    __tablename__ = "end_users"

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    name: str = Field(default="Anonymous", max_length=120, index=True)
    email: str = Field(default="", max_length=200, index=True)
    phone: str = Field(default="", max_length=40, index=True)
    tags: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    metadata_json: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )
    first_seen_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    last_seen_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class Issue(SQLModel, table=True):
    __tablename__ = "issues"

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    agent_id: str | None = Field(default=None, max_length=64, index=True)
    conversation_id: str | None = Field(default=None, max_length=64, index=True)
    title: str = Field(max_length=200)
    description: str = Field(default="", sa_column=Column(Text, nullable=False))
    severity: str = Field(default="medium", max_length=16, index=True)
    status: str = Field(default="open", max_length=16, index=True)
    assignee: str = Field(default="", max_length=120)
    resolved_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )


class AppLicenseIdentity(SQLModel, table=True):
    """Singleton installation identity and local license observation state.

    License state is installation-global, not workspace-scoped. The row key is
    always ``"installation"``; the generated ``installation_id`` is a separate,
    unique identity used in signed entitlements.
    """

    __tablename__ = "app_license_identity"

    id: str = Field(default="installation", primary_key=True, max_length=32)
    installation_id: str = Field(max_length=64, unique=True, index=True)
    current_entitlement_id: str | None = Field(default=None, max_length=64)
    last_observed_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    clock_anomaly_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    rotated_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    previous_installation_id: str | None = Field(default=None, max_length=64)


class LicenseEntitlement(SQLModel, table=True):
    """A locally stored, signed entitlement and its parsed metadata."""

    __tablename__ = "app_license_entitlements"

    id: str = Field(primary_key=True, max_length=64)
    installation_id: str = Field(max_length=64, index=True)
    pass_id: str = Field(max_length=64)
    key_id: str = Field(max_length=64)
    days: int
    release: str = Field(max_length=64)
    signed_entitlement: str = Field(sa_column=Column(Text, nullable=False))
    issued_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    not_before: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    expires_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True)
    )
    received_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    renewed_from: str | None = Field(default=None, max_length=64)


class InstallationSetupCode(SQLModel, table=True):
    """One-time host-issued code for designating the first administrator.

    The installation is global, so the code is bound to the immutable ``users.id``
    of the account that must claim it. Only the SHA-256 digest of the code is
    stored; issuing a replacement deletes any outstanding unconsumed code for
    that account.
    """

    __tablename__ = "installation_setup_codes"
    __table_args__ = (
        Index(
            "uq_installation_setup_codes_pending_user",
            "user_id",
            unique=True,
            sqlite_where=text("consumed_at IS NULL"),
            postgresql_where=text("consumed_at IS NULL"),
        ),
    )

    id: str = Field(primary_key=True, max_length=64)
    user_id: str = Field(foreign_key="users.id", max_length=64, index=True)
    code_hash: str = Field(max_length=64, unique=True, index=True)
    expires_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True)
    )
    consumed_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )


class InstallationAdministrator(SQLModel, table=True):
    """Singleton binding of installation administration to one account.

    The row is keyed by ``"installation"`` and stores the immutable user id, not
    an email, so a later address change cannot transfer authority. The unique
    user id and singleton key make concurrent claims resolve to one winner.
    """

    __tablename__ = "installation_administrator"

    id: str = Field(default="installation", primary_key=True, max_length=32)
    user_id: str = Field(foreign_key="users.id", max_length=64, unique=True, index=True)
    setup_code_id: str | None = Field(default=None, max_length=64)
    claimed_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )


class Integration(SQLModel, table=True):
    __tablename__ = "integrations"

    id: str = Field(primary_key=True, max_length=64)
    workspace_id: str = Field(foreign_key="workspaces.id", max_length=64, index=True)
    provider: str = Field(max_length=64, index=True)
    name: str = Field(max_length=120)
    status: str = Field(default="disconnected", max_length=16, index=True)
    config: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    credentials_encrypted: str = Field(default="", sa_column=Column(Text, nullable=False))
    last_synced_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=utcnow, sa_column=Column(DateTime(timezone=True), nullable=False)
    )
    updated_at: datetime = Field(
        default_factory=utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )
