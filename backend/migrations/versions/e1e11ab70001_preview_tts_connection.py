"""Add the optional Browser Voice Preview synthesis assignment.

Revision ID: e1e11ab70001
Revises: f2d5b7e9a1c3
"""

from alembic import op
from sqlalchemy import Column, String

revision = "e1e11ab70001"
down_revision = "f2d5b7e9a1c3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_connections", Column("tts_connection_id", String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_connections", "tts_connection_id")
