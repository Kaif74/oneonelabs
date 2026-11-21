"""Durable webhook delivery queue and attempt history.

Revision ID: f6c3a9d2e4b7
Revises: d4a8c2e6f1b9
Create Date: 2026-11-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f6c3a9d2e4b7"
down_revision: str | Sequence[str] | None = "d4a8c2e6f1b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "webhook_delivery_jobs",
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("endpoint_id", sa.String(64), nullable=False),
        sa.Column("event_id", sa.String(80), nullable=False),
        sa.Column("event", sa.String(80), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claim_token", sa.String(64), nullable=True),
        sa.Column("claimed_by", sa.String(120), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pause_reason", sa.String(40), nullable=False, server_default=""),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("body_created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_status_code", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.String(240), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "workspace_id",
            "event_id",
            "endpoint_id",
            name="uq_webhook_delivery_jobs_event_endpoint",
        ),
    )
    op.create_index(
        "ix_webhook_delivery_jobs_workspace_id", "webhook_delivery_jobs", ["workspace_id"]
    )
    op.create_index(
        "ix_webhook_delivery_jobs_endpoint_id", "webhook_delivery_jobs", ["endpoint_id"]
    )
    op.create_index("ix_webhook_delivery_jobs_event_id", "webhook_delivery_jobs", ["event_id"])
    op.create_index("ix_webhook_delivery_jobs_event", "webhook_delivery_jobs", ["event"])
    op.create_index("ix_webhook_delivery_jobs_status", "webhook_delivery_jobs", ["status"])
    op.create_index(
        "ix_webhook_delivery_jobs_available_at", "webhook_delivery_jobs", ["available_at"]
    )
    op.create_index(
        "ix_webhook_delivery_jobs_lease_expires_at",
        "webhook_delivery_jobs",
        ["lease_expires_at"],
    )
    op.create_index(
        "ix_webhook_delivery_jobs_updated_at", "webhook_delivery_jobs", ["updated_at"]
    )
    op.create_index(
        "ix_webhook_delivery_jobs_status_available",
        "webhook_delivery_jobs",
        ["status", "available_at"],
    )

    op.create_table(
        "webhook_delivery_attempts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("job_id", sa.String(64), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="running"),
        sa.Column("outcome", sa.String(40), nullable=False, server_default=""),
        sa.Column("status_code", sa.Integer(), nullable=True),
        sa.Column("retryable", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("latency_ms", sa.Float(), nullable=False, server_default="0"),
        sa.Column("error", sa.String(240), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.ForeignKeyConstraint(["job_id"], ["webhook_delivery_jobs.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "job_id", "attempt_number", name="uq_webhook_delivery_attempts_job_number"
        ),
    )
    op.create_index(
        "ix_webhook_delivery_attempts_workspace_id",
        "webhook_delivery_attempts",
        ["workspace_id"],
    )
    op.create_index(
        "ix_webhook_delivery_attempts_job_id", "webhook_delivery_attempts", ["job_id"]
    )
    op.create_index(
        "ix_webhook_delivery_attempts_status", "webhook_delivery_attempts", ["status"]
    )
    op.create_index(
        "ix_webhook_delivery_attempts_updated_at", "webhook_delivery_attempts", ["updated_at"]
    )
    op.create_index(
        "ix_webhook_delivery_attempts_job_status",
        "webhook_delivery_attempts",
        ["job_id", "status"],
    )


def downgrade() -> None:
    op.drop_table("webhook_delivery_attempts")
    op.drop_table("webhook_delivery_jobs")
