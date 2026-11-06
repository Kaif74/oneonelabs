"""Attribute runtime sessions to the channel that created them.

Revision ID: d5f0b2c3e4a6
Revises: c4e9a1b2d3f5
Create Date: 2026-11-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d5f0b2c3e4a6"
down_revision: str | Sequence[str] | None = "c4e9a1b2d3f5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("runtime_sessions") as batch_op:
        batch_op.add_column(sa.Column("channel_id", sa.String(length=64), nullable=True))
        batch_op.create_index(
            "ix_runtime_sessions_channel_id", ["channel_id"], unique=False
        )
        batch_op.create_foreign_key(
            "fk_runtime_sessions_channel_id",
            "channel_deployments",
            ["channel_id"],
            ["id"],
        )


def downgrade() -> None:
    with op.batch_alter_table("runtime_sessions") as batch_op:
        batch_op.drop_constraint(
            "fk_runtime_sessions_channel_id", type_="foreignkey"
        )
        batch_op.drop_index("ix_runtime_sessions_channel_id")
        batch_op.drop_column("channel_id")
