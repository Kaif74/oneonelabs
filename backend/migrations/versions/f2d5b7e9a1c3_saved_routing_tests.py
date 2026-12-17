"""Persist deterministic workflow routing assertions."""

import sqlalchemy as sa
from alembic import op

revision = "f2d5b7e9a1c3"
down_revision = "1d7f5c9b3a42"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workflow_routing_tests",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "agent_id",
            sa.String(64),
            sa.ForeignKey("agents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("turns", sa.JSON(), nullable=False),
        sa.Column("expected_transitions", sa.JSON(), nullable=False),
        sa.Column("expected_end_node_id", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_workflow_routing_tests_scope", "workflow_routing_tests", ["workspace_id", "agent_id"]
    )


def downgrade():
    op.drop_index("ix_workflow_routing_tests_scope", table_name="workflow_routing_tests")
    op.drop_table("workflow_routing_tests")
