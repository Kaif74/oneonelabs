"""Add an optimistic concurrency revision to saved workflow drafts."""

import sqlalchemy as sa
from alembic import op

revision = "b1c4d7e9f2a6"
down_revision = "f2d5b7e9a1c3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "agent_workflows",
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
    )


def downgrade() -> None:
    with op.batch_alter_table("agent_workflows") as batch:
        batch.drop_column("revision")
