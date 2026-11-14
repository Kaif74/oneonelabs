"""License admission identity for runtime sessions, calls, and campaigns.

Revision ID: e2b4c6d8f0a1
Revises: b6f3a9c1d4e7
Create Date: 2026-11-14
"""

import sqlalchemy as sa
from alembic import op

revision = "e2b4c6d8f0a1"
down_revision = "b6f3a9c1d4e7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "runtime_sessions",
        sa.Column("admission_entitlement_id", sa.String(64), nullable=True),
    )
    op.add_column(
        "runtime_sessions",
        sa.Column("admission_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "runtime_sessions",
        sa.Column("admission_checked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "runtime_sessions",
        sa.Column("session_deadline_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_runtime_sessions_session_deadline_at",
        "runtime_sessions",
        ["session_deadline_at"],
    )

    op.add_column(
        "calls",
        sa.Column("admission_entitlement_id", sa.String(64), nullable=True),
    )
    op.add_column(
        "calls",
        sa.Column("admission_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "calls",
        sa.Column("admission_checked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_calls_admission_entitlement_id",
        "calls",
        ["admission_entitlement_id"],
    )

    op.add_column(
        "outbound_campaigns",
        sa.Column(
            "pause_reason",
            sa.String(40),
            nullable=False,
            server_default="",
        ),
    )
    op.add_column(
        "outbound_campaigns",
        sa.Column("paused_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("outbound_campaigns", "paused_at")
    op.drop_column("outbound_campaigns", "pause_reason")

    op.drop_index("ix_calls_admission_entitlement_id", table_name="calls")
    op.drop_column("calls", "admission_checked_at")
    op.drop_column("calls", "admission_expires_at")
    op.drop_column("calls", "admission_entitlement_id")

    op.drop_column("runtime_sessions", "admission_checked_at")
    op.drop_column("runtime_sessions", "admission_expires_at")
    op.drop_column("runtime_sessions", "admission_entitlement_id")
    op.drop_index(
        "ix_runtime_sessions_session_deadline_at", table_name="runtime_sessions"
    )
    op.drop_column("runtime_sessions", "session_deadline_at")
