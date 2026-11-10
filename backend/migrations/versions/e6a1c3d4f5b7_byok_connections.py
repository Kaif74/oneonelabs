"""Workspace provider connections, audit events, and one-use socket tickets.

Revision ID: e6a1c3d4f5b7
Revises: d5f0b2c3e4a6
"""

from alembic import op
import sqlalchemy as sa

revision = "e6a1c3d4f5b7"
down_revision = "d5f0b2c3e4a6"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("provider_connections",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("workspace_id", sa.String(64), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("endpoint", sa.String(500), nullable=False),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("voice", sa.String(100), nullable=False),
        sa.Column("credentials_encrypted", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table("provider_events",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("workspace_id", sa.String(64), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("connection_id", sa.String(64), nullable=False),
        sa.Column("actor_id", sa.String(64), nullable=False),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_table("agent_connections",
        sa.Column("agent_id", sa.String(64), sa.ForeignKey("agents.id"), primary_key=True),
        sa.Column("workspace_id", sa.String(64), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("llm_connection_id", sa.String(64), nullable=True),
        sa.Column("speech_connection_id", sa.String(64), nullable=True),
    )
    op.create_table("connection_tickets",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("workspace_id", sa.String(64), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("session_id", sa.String(64), nullable=False),
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("auth_hash", sa.String(64), nullable=False),
        sa.Column("transport", sa.String(16), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("used_at", sa.DateTime(), nullable=True),
    )
    for table in ("provider_connections", "provider_events", "agent_connections", "connection_tickets"):
        op.create_index(f"ix_{table}_workspace_id", table, ["workspace_id"])
    op.create_index("ix_connection_tickets_session_id", "connection_tickets", ["session_id"])
    # Existing consent evidence is retained; future rows default to unconfirmed in the application.


def downgrade():
    for table in ("connection_tickets", "agent_connections", "provider_events", "provider_connections"):
        op.drop_table(table)
