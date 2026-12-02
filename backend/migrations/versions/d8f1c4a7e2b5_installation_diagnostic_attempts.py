"""Persist the current inbound diagnostic attempt per workspace."""

import sqlalchemy as sa
from alembic import op

revision = "d8f1c4a7e2b5"
down_revision = "e4b6c8d2f0a1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "installation_diagnostic_attempts",
        sa.Column("workspace_id", sa.String(64), sa.ForeignKey("workspaces.id"), primary_key=True),
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("number_id", sa.String(64), nullable=False),
        sa.Column("agent_id", sa.String(64), nullable=False),
        sa.Column("release_id", sa.String(64), nullable=False),
        sa.Column("challenge", sa.String(8), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("call_id", sa.String(64)),
        sa.Column("result", sa.String(24), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("installation_diagnostic_attempts")
