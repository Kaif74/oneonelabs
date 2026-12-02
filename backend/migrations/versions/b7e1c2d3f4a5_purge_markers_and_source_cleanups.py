"""Workspace purge boundaries and durable source-file cleanups.

Revision ID: b7e1c2d3f4a5
Revises: e4b6c8d2f0a1
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7e1c2d3f4a5"
down_revision: str | Sequence[str] | None = "e4b6c8d2f0a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "workspace_purge_markers",
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("webhook_cutoff_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("knowledge_revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.PrimaryKeyConstraint("workspace_id"),
    )

    op.create_table(
        "knowledge_source_cleanups",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("storage_key", sa.String(500), nullable=False),
        sa.Column("document_id", sa.String(64), nullable=True),
        sa.Column("job_id", sa.String(64), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(500), nullable=False, server_default=""),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "workspace_id",
            "storage_key",
            name="uq_knowledge_source_cleanups_workspace_key",
        ),
    )
    op.create_index(
        "ix_knowledge_source_cleanups_workspace_id",
        "knowledge_source_cleanups",
        ["workspace_id"],
    )
    op.create_index(
        "ix_knowledge_source_cleanups_document_id",
        "knowledge_source_cleanups",
        ["document_id"],
    )
    op.create_index(
        "ix_knowledge_source_cleanups_status",
        "knowledge_source_cleanups",
        ["status"],
    )
    op.create_index(
        "ix_knowledge_source_cleanups_available_at",
        "knowledge_source_cleanups",
        ["available_at"],
    )
    op.create_index(
        "ix_knowledge_source_cleanups_updated_at",
        "knowledge_source_cleanups",
        ["updated_at"],
    )
    op.create_index(
        "ix_knowledge_source_cleanups_status_available",
        "knowledge_source_cleanups",
        ["status", "available_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_knowledge_source_cleanups_status_available",
        table_name="knowledge_source_cleanups",
    )
    op.drop_index(
        "ix_knowledge_source_cleanups_updated_at",
        table_name="knowledge_source_cleanups",
    )
    op.drop_index(
        "ix_knowledge_source_cleanups_available_at",
        table_name="knowledge_source_cleanups",
    )
    op.drop_index(
        "ix_knowledge_source_cleanups_status",
        table_name="knowledge_source_cleanups",
    )
    op.drop_index(
        "ix_knowledge_source_cleanups_document_id",
        table_name="knowledge_source_cleanups",
    )
    op.drop_index(
        "ix_knowledge_source_cleanups_workspace_id",
        table_name="knowledge_source_cleanups",
    )
    op.drop_table("knowledge_source_cleanups")
    op.drop_table("workspace_purge_markers")
