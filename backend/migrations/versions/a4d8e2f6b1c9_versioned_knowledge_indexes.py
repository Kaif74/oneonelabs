"""Immutable workspace knowledge index versions and local embedding identity.

Revision ID: a4d8e2f6b1c9
Revises: d2f8b0c4e6a3
Create Date: 2026-11-11
"""

from collections.abc import Sequence

import pgvector.sqlalchemy
import sqlalchemy as sa
from alembic import op

revision: str = "a4d8e2f6b1c9"
down_revision: str | Sequence[str] | None = "d2f8b0c4e6a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

HNSW_INDEX = "ix_knowledge_index_chunks_embedding_hnsw"


def _is_postgres() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def _create_release_trigger() -> None:
    if _is_postgres():
        op.execute(
            """CREATE FUNCTION oneone_immutable_release() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'Published releases are immutable'; END $$"""
        )
        op.execute(
            """CREATE TRIGGER agent_release_immutable BEFORE UPDATE ON agent_releases
            FOR EACH ROW EXECUTE FUNCTION oneone_immutable_release()"""
        )
    else:
        op.execute(
            """CREATE TRIGGER agent_release_immutable BEFORE UPDATE ON agent_releases
            BEGIN SELECT RAISE(ABORT, 'Published releases are immutable'); END"""
        )


def _drop_release_trigger() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS agent_release_immutable"
        + (" ON agent_releases" if _is_postgres() else "")
    )
    if _is_postgres():
        op.execute("DROP FUNCTION IF EXISTS oneone_immutable_release()")


def _create_index_immutability() -> None:
    if _is_postgres():
        op.execute(
            """CREATE FUNCTION oneone_immutable_index_version() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'Ready knowledge index versions are immutable'; END $$"""
        )
        op.execute(
            """CREATE TRIGGER knowledge_index_version_immutable
            BEFORE UPDATE ON knowledge_index_versions
            FOR EACH ROW WHEN (OLD.status = 'ready')
            EXECUTE FUNCTION oneone_immutable_index_version()"""
        )
    else:
        op.execute(
            """CREATE TRIGGER knowledge_index_version_immutable
            BEFORE UPDATE ON knowledge_index_versions
            WHEN OLD.status = 'ready'
            BEGIN SELECT RAISE(ABORT, 'Ready knowledge index versions are immutable'); END"""
        )


def upgrade() -> None:
    with op.batch_alter_table("knowledge_documents") as batch:
        batch.add_column(sa.Column("embedding_identity", sa.JSON(), nullable=True))

    with op.batch_alter_table("runtime_sessions") as batch:
        batch.add_column(
            sa.Column("knowledge_index_version_id", sa.String(64), nullable=True)
        )
        batch.create_index(
            "ix_runtime_sessions_knowledge_index_version_id",
            ["knowledge_index_version_id"],
        )

    # SQLite table rebuilds drop triggers, so recreate the release trigger.
    _drop_release_trigger()
    with op.batch_alter_table("agent_releases") as batch:
        batch.add_column(
            sa.Column("knowledge_index_version_id", sa.String(64), nullable=True)
        )
        batch.create_index(
            "ix_agent_releases_knowledge_index_version_id",
            ["knowledge_index_version_id"],
        )
    _create_release_trigger()

    op.create_table(
        "knowledge_index_versions",
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="building"),
        sa.Column("provider", sa.String(16), nullable=False, server_default="lexical"),
        sa.Column("model", sa.String(200), nullable=False, server_default=""),
        sa.Column("model_revision", sa.String(120), nullable=False, server_default=""),
        sa.Column("dimensions", sa.Integer(), nullable=False, server_default="768"),
        sa.Column("endpoint", sa.String(500), nullable=False, server_default=""),
        sa.Column("artifact", sa.String(200), nullable=False, server_default=""),
        sa.Column("artifact_revision", sa.String(120), nullable=False, server_default=""),
        sa.Column("artifact_sha256", sa.String(64), nullable=False, server_default=""),
        sa.Column("query_prefix", sa.String(32), nullable=False, server_default=""),
        sa.Column("passage_prefix", sa.String(32), nullable=False, server_default=""),
        sa.Column("normalize", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("pooling", sa.String(32), nullable=False, server_default="none"),
        sa.Column("chunking", sa.JSON(), nullable=False),
        sa.Column("source_manifest", sa.JSON(), nullable=False),
        sa.Column("document_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("chunk_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("token_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failure_reason", sa.String(1000), nullable=False, server_default=""),
        sa.Column("created_by", sa.String(64), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_knowledge_index_versions_workspace_id",
        "knowledge_index_versions",
        ["workspace_id"],
    )
    op.create_index(
        "ix_knowledge_index_versions_status",
        "knowledge_index_versions",
        ["status"],
    )
    op.create_index(
        "ix_knowledge_index_versions_updated_at",
        "knowledge_index_versions",
        ["updated_at"],
    )
    op.create_index(
        "ix_knowledge_index_versions_workspace_status",
        "knowledge_index_versions",
        ["workspace_id", "status"],
    )

    op.create_table(
        "knowledge_index_jobs",
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("version_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("requested_by", sa.String(64), nullable=False, server_default=""),
        sa.Column("reason", sa.String(64), nullable=False, server_default="source_change"),
        sa.Column("source_generation", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("error", sa.String(1000), nullable=False, server_default=""),
        sa.Column("claim_token", sa.String(64), nullable=True),
        sa.Column("locked_by", sa.String(120), nullable=True),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.ForeignKeyConstraint(["version_id"], ["knowledge_index_versions.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_knowledge_index_jobs_workspace_id", "knowledge_index_jobs", ["workspace_id"]
    )
    op.create_index(
        "ix_knowledge_index_jobs_version_id", "knowledge_index_jobs", ["version_id"]
    )
    op.create_index("ix_knowledge_index_jobs_status", "knowledge_index_jobs", ["status"])
    op.create_index(
        "ix_knowledge_index_jobs_available_at",
        "knowledge_index_jobs",
        ["available_at"],
    )
    op.create_index(
        "ix_knowledge_index_jobs_updated_at", "knowledge_index_jobs", ["updated_at"]
    )
    op.create_index(
        "ix_knowledge_index_jobs_status_available",
        "knowledge_index_jobs",
        ["status", "available_at"],
    )
    op.create_index(
        "ix_knowledge_index_jobs_workspace_status",
        "knowledge_index_jobs",
        ["workspace_id", "status"],
    )

    op.create_table(
        "knowledge_indexes",
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("active_version_id", sa.String(64), nullable=True),
        sa.Column("building_job_id", sa.String(64), nullable=True),
        sa.Column(
            "active_version_stale", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
        sa.Column(
            "rebuild_requested", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("source_generation", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.PrimaryKeyConstraint("workspace_id"),
    )
    op.create_index(
        "ix_knowledge_indexes_active_version_id",
        "knowledge_indexes",
        ["active_version_id"],
    )
    op.create_index(
        "ix_knowledge_indexes_building_job_id",
        "knowledge_indexes",
        ["building_job_id"],
    )
    op.create_index(
        "ix_knowledge_indexes_updated_at", "knowledge_indexes", ["updated_at"]
    )

    op.create_table(
        "knowledge_index_documents",
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("version_id", sa.String(64), nullable=False),
        sa.Column("source_document_id", sa.String(64), nullable=False),
        sa.Column("name", sa.String(240), nullable=False),
        sa.Column("type", sa.String(16), nullable=False, server_default="Text"),
        sa.Column("content_hash", sa.String(64), nullable=False, server_default=""),
        sa.Column("source_revision", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("chunks_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tokens_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("agent_ids", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.ForeignKeyConstraint(["version_id"], ["knowledge_index_versions.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "version_id",
            "source_document_id",
            name="uq_knowledge_index_documents_version_source",
        ),
    )
    op.create_index(
        "ix_knowledge_index_documents_workspace_id",
        "knowledge_index_documents",
        ["workspace_id"],
    )
    op.create_index(
        "ix_knowledge_index_documents_version_id",
        "knowledge_index_documents",
        ["version_id"],
    )
    op.create_index(
        "ix_knowledge_index_documents_source_document_id",
        "knowledge_index_documents",
        ["source_document_id"],
    )
    op.create_index(
        "ix_knowledge_index_documents_version_source",
        "knowledge_index_documents",
        ["version_id", "source_document_id"],
    )

    op.create_table(
        "knowledge_index_chunks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("version_id", sa.String(64), nullable=False),
        sa.Column("index_document_id", sa.String(64), nullable=False),
        sa.Column("source_document_id", sa.String(64), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("tokens", sa.Integer(), nullable=False),
        sa.Column(
            "embedding",
            pgvector.sqlalchemy.vector.VECTOR(dim=768).with_variant(sa.JSON(), "sqlite"),
            nullable=True,
        ),
        sa.ForeignKeyConstraint(["index_document_id"], ["knowledge_index_documents.id"]),
        sa.ForeignKeyConstraint(["version_id"], ["knowledge_index_versions.id"]),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "version_id",
            "source_document_id",
            "ordinal",
            name="uq_knowledge_index_chunks_version_document_ordinal",
        ),
    )
    op.create_index(
        "ix_knowledge_index_chunks_workspace_id",
        "knowledge_index_chunks",
        ["workspace_id"],
    )
    op.create_index(
        "ix_knowledge_index_chunks_version_id",
        "knowledge_index_chunks",
        ["version_id"],
    )
    op.create_index(
        "ix_knowledge_index_chunks_index_document_id",
        "knowledge_index_chunks",
        ["index_document_id"],
    )
    op.create_index(
        "ix_knowledge_index_chunks_source_document_id",
        "knowledge_index_chunks",
        ["source_document_id"],
    )
    op.create_index(
        "ix_knowledge_index_chunks_version_document",
        "knowledge_index_chunks",
        ["version_id", "source_document_id", "ordinal"],
    )
    if _is_postgres():
        op.execute(
            f"CREATE INDEX {HNSW_INDEX} ON knowledge_index_chunks "
            "USING hnsw (embedding vector_cosine_ops)"
        )

    _create_index_immutability()


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS knowledge_index_version_immutable"
        + (" ON knowledge_index_versions" if _is_postgres() else "")
    )
    if _is_postgres():
        op.execute("DROP FUNCTION IF EXISTS oneone_immutable_index_version()")
        op.execute(f"DROP INDEX IF EXISTS {HNSW_INDEX}")

    op.drop_index(
        "ix_knowledge_index_chunks_version_document",
        table_name="knowledge_index_chunks",
    )
    op.drop_index(
        "ix_knowledge_index_chunks_source_document_id",
        table_name="knowledge_index_chunks",
    )
    op.drop_index(
        "ix_knowledge_index_chunks_index_document_id",
        table_name="knowledge_index_chunks",
    )
    op.drop_index(
        "ix_knowledge_index_chunks_version_id", table_name="knowledge_index_chunks"
    )
    op.drop_index(
        "ix_knowledge_index_chunks_workspace_id", table_name="knowledge_index_chunks"
    )
    op.drop_table("knowledge_index_chunks")

    op.drop_index(
        "ix_knowledge_index_documents_version_source",
        table_name="knowledge_index_documents",
    )
    op.drop_index(
        "ix_knowledge_index_documents_source_document_id",
        table_name="knowledge_index_documents",
    )
    op.drop_index(
        "ix_knowledge_index_documents_version_id",
        table_name="knowledge_index_documents",
    )
    op.drop_index(
        "ix_knowledge_index_documents_workspace_id",
        table_name="knowledge_index_documents",
    )
    op.drop_table("knowledge_index_documents")

    op.drop_index("ix_knowledge_indexes_updated_at", table_name="knowledge_indexes")
    op.drop_index(
        "ix_knowledge_indexes_building_job_id", table_name="knowledge_indexes"
    )
    op.drop_index(
        "ix_knowledge_indexes_active_version_id", table_name="knowledge_indexes"
    )
    op.drop_table("knowledge_indexes")

    op.drop_index(
        "ix_knowledge_index_jobs_workspace_status", table_name="knowledge_index_jobs"
    )
    op.drop_index(
        "ix_knowledge_index_jobs_status_available", table_name="knowledge_index_jobs"
    )
    op.drop_index(
        "ix_knowledge_index_jobs_updated_at", table_name="knowledge_index_jobs"
    )
    op.drop_index(
        "ix_knowledge_index_jobs_available_at", table_name="knowledge_index_jobs"
    )
    op.drop_index("ix_knowledge_index_jobs_status", table_name="knowledge_index_jobs")
    op.drop_index(
        "ix_knowledge_index_jobs_version_id", table_name="knowledge_index_jobs"
    )
    op.drop_index(
        "ix_knowledge_index_jobs_workspace_id", table_name="knowledge_index_jobs"
    )
    op.drop_table("knowledge_index_jobs")

    op.drop_index(
        "ix_knowledge_index_versions_workspace_status",
        table_name="knowledge_index_versions",
    )
    op.drop_index(
        "ix_knowledge_index_versions_updated_at",
        table_name="knowledge_index_versions",
    )
    op.drop_index(
        "ix_knowledge_index_versions_status", table_name="knowledge_index_versions"
    )
    op.drop_index(
        "ix_knowledge_index_versions_workspace_id",
        table_name="knowledge_index_versions",
    )
    op.drop_table("knowledge_index_versions")

    _drop_release_trigger()
    with op.batch_alter_table("agent_releases") as batch:
        batch.drop_index("ix_agent_releases_knowledge_index_version_id")
        batch.drop_column("knowledge_index_version_id")
    _create_release_trigger()

    with op.batch_alter_table("runtime_sessions") as batch:
        batch.drop_index("ix_runtime_sessions_knowledge_index_version_id")
        batch.drop_column("knowledge_index_version_id")

    with op.batch_alter_table("knowledge_documents") as batch:
        batch.drop_column("embedding_identity")
