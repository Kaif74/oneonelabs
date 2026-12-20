"""Report carrier answer and voice readiness separately.

Revision ID: e3f7b1c5d409
Revises: f2d5b7e9a1c3
"""

import sqlalchemy as sa
from alembic import op

revision = "e3f7b1c5d409"
down_revision = "f2d5b7e9a1c3"
branch_labels = None
depends_on = None

_COLUMNS = ("carrier_answered_at", "carrier_unanswered_at", "voice_agent_ready_at")


def upgrade():
    for column in _COLUMNS:
        op.add_column("calls", sa.Column(column, sa.DateTime(timezone=True), nullable=True))


def downgrade():
    with op.batch_alter_table("calls") as batch:
        for column in reversed(_COLUMNS):
            batch.drop_column(column)
