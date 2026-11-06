"""Add workflow state to runtime sessions.

Revision ID: a7c1e9d4f2b8
Revises: 3f1bd6b21ce0
Create Date: 2026-11-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7c1e9d4f2b8"
down_revision: str | Sequence[str] | None = "3f1bd6b21ce0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("runtime_sessions") as batch_op:
        batch_op.add_column(
            sa.Column(
                "workflow_state",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("runtime_sessions") as batch_op:
        batch_op.drop_column("workflow_state")
