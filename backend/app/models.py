from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, Column, DateTime, Text
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(UTC)


class Agent(SQLModel, table=True):
    __tablename__ = "agents"

    id: str = Field(primary_key=True, max_length=64)
    name: str = Field(max_length=80, index=True)
    description: str = Field(default="", sa_column=Column(Text, nullable=False))
    initials: str = Field(default="", max_length=4)
    color: str = Field(default="stone", max_length=16)
    status: str = Field(default="draft", max_length=16, index=True)
    voice_id: str = Field(default="aria", max_length=64)
    voice_name: str = Field(default="Aria", max_length=64)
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
    agent_id: str = Field(foreign_key="agents.id", max_length=64, index=True)
    agent_name: str = Field(max_length=80)
    user_name: str = Field(default="Anonymous", max_length=120)
    user_email: str = Field(default="", max_length=200)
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
    name: str = Field(max_length=240, index=True)
    type: str = Field(default="Text", max_length=16)
    content: str = Field(default="", sa_column=Column(Text, nullable=False))
    size_bytes: int = Field(default=0, ge=0)
    chunks_count: int = Field(default=0, ge=0)
    tokens_count: int = Field(default=0, ge=0)
    status: str = Field(default="indexed", max_length=16, index=True)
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
    document_id: str = Field(foreign_key="knowledge_documents.id", index=True, max_length=64)
    ordinal: int = Field(default=0, ge=0)
    text: str = Field(sa_column=Column(Text, nullable=False))
    tokens: int = Field(default=0, ge=0)
    embedding: list[float] | None = Field(default=None, sa_column=Column(JSON, nullable=True))
