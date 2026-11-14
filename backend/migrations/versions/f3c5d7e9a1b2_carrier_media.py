"""Bind carrier calls to their admitted runtime session for media.

Revision ID: f3c5d7e9a1b2
Revises: e2b4c6d8f0a1
Create Date: 2026-11-14
"""

import sqlalchemy as sa
from alembic import op

revision = "f3c5d7e9a1b2"
down_revision = "e2b4c6d8f0a1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "calls",
        sa.Column("runtime_session_id", sa.String(64), nullable=True),
    )
    op.create_index(
        "ix_calls_runtime_session_id",
        "calls",
        ["runtime_session_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_calls_runtime_session_id", table_name="calls")
    op.drop_column("calls", "runtime_session_id")
