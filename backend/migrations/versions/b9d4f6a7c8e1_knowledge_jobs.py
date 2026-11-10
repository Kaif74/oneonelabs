"""Add durable knowledge jobs and document revisions.

Revision ID: b9d4f6a7c8e1
Revises: a8c3e5f6b7d9
Create Date: 2026-11-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b9d4f6a7c8e1"
down_revision: str | Sequence[str] | None = "a8c3e5f6b7d9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("knowledge_documents") as batch:
        batch.add_column(
            sa.Column("revision", sa.Integer(), nullable=False, server_default="0")
        )
        batch.create_index(
            "ix_knowledge_documents_revision", ["revision"], unique=False
        )

    op.create_table(
        "knowledge_jobs",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("workspace_id", sa.String(length=64), nullable=False),
        sa.Column("document_id", sa.String(length=64), nullable=False),
        sa.Column(
            "operation", sa.String(length=16), nullable=False, server_default="reindex"
        ),
        sa.Column(
            "status", sa.String(length=16), nullable=False, server_default="queued"
        ),
        sa.Column(
            "document_revision", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column(
            "source_kind", sa.String(length=16), nullable=False, server_default="document"
        ),
        sa.Column("source_text", sa.Text(), nullable=True),
        sa.Column("source_path", sa.String(length=500), nullable=True),
        sa.Column("source_name", sa.String(length=240), nullable=True),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("error", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("claim_token", sa.String(length=64), nullable=True),
        sa.Column("locked_by", sa.String(length=120), nullable=True),
        sa.Column(
            "available_at", sa.DateTime(timezone=True), nullable=False
        ),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["document_id"], ["knowledge_documents.id"]),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_knowledge_jobs_workspace_id", "knowledge_jobs", ["workspace_id"]
    )
    op.create_index(
        "ix_knowledge_jobs_document_id", "knowledge_jobs", ["document_id"]
    )
    op.create_index("ix_knowledge_jobs_operation", "knowledge_jobs", ["operation"])
    op.create_index("ix_knowledge_jobs_status", "knowledge_jobs", ["status"])
    op.create_index(
        "ix_knowledge_jobs_available_at", "knowledge_jobs", ["available_at"]
    )
    op.create_index("ix_knowledge_jobs_updated_at", "knowledge_jobs", ["updated_at"])
    op.create_index(
        "ix_knowledge_jobs_status_available",
        "knowledge_jobs",
        ["status", "available_at"],
    )
    op.create_index(
        "ix_knowledge_jobs_workspace_status",
        "knowledge_jobs",
        ["workspace_id", "status"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_knowledge_jobs_workspace_status", table_name="knowledge_jobs"
    )
    op.drop_index(
        "ix_knowledge_jobs_status_available", table_name="knowledge_jobs"
    )
    op.drop_index("ix_knowledge_jobs_updated_at", table_name="knowledge_jobs")
    op.drop_index("ix_knowledge_jobs_available_at", table_name="knowledge_jobs")
    op.drop_index("ix_knowledge_jobs_status", table_name="knowledge_jobs")
    op.drop_index("ix_knowledge_jobs_operation", table_name="knowledge_jobs")
    op.drop_index("ix_knowledge_jobs_document_id", table_name="knowledge_jobs")
    op.drop_index("ix_knowledge_jobs_workspace_id", table_name="knowledge_jobs")
    op.drop_table("knowledge_jobs")

    op.drop_index(
        "ix_knowledge_documents_revision", table_name="knowledge_documents"
    )
    with op.batch_alter_table("knowledge_documents") as batch:
        batch.drop_column("revision")
