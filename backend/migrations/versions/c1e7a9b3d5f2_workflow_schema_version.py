"""Add workflow contract version to saved graphs.

Revision ID: c1e7a9b3d5f2
Revises: b9d4f6a7c8e1
Create Date: 2026-11-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c1e7a9b3d5f2"
down_revision: str | Sequence[str] | None = "b9d4f6a7c8e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("agent_workflows") as batch:
        batch.add_column(
            sa.Column(
                "schema_version",
                sa.Integer(),
                nullable=False,
                server_default="1",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("agent_workflows") as batch:
        batch.drop_column("schema_version")
