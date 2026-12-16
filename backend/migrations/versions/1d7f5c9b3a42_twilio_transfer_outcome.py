"""Persist Twilio Dial attempts and carrier-confirmed outcomes.

Revision ID: 1d7f5c9b3a42
Revises: b7e1c2d3f4a5
"""

import sqlalchemy as sa
from alembic import op

revision = "1d7f5c9b3a42"
down_revision = "b7e1c2d3f4a5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "calls",
        sa.Column("transfer_state", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
    )


def downgrade() -> None:
    op.drop_column("calls", "transfer_state")
