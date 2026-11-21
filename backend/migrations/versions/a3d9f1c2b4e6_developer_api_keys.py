"""Scoped developer API keys and automation audit events.

Revision ID: a3d9f1c2b4e6
Revises: d4a8c2e6f1b9
"""

from alembic import op
import sqlalchemy as sa

revision = "a3d9f1c2b4e6"
down_revision = "d4a8c2e6f1b9"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("api_keys") as batch:
        batch.add_column(
            sa.Column("key_type", sa.String(16), nullable=False, server_default="role")
        )
        batch.add_column(
            sa.Column("scopes", sa.JSON(), nullable=False, server_default=sa.text("'[]'"))
        )
        batch.add_column(sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
        batch.create_index("ix_api_keys_key_type", ["key_type"])
        batch.create_index("ix_api_keys_expires_at", ["expires_at"])

    op.create_table(
        "automation_events",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("workspace_id", sa.String(64), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("api_key_id", sa.String(64), nullable=False),
        sa.Column("action", sa.String(80), nullable=False),
        sa.Column("target", sa.String(300), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_automation_events_workspace_id", "automation_events", ["workspace_id"])
    op.create_index("ix_automation_events_api_key_id", "automation_events", ["api_key_id"])
    op.create_index("ix_automation_events_action", "automation_events", ["action"])
    op.create_index("ix_automation_events_created_at", "automation_events", ["created_at"])


def downgrade():
    op.drop_index("ix_automation_events_created_at", table_name="automation_events")
    op.drop_index("ix_automation_events_action", table_name="automation_events")
    op.drop_index("ix_automation_events_api_key_id", table_name="automation_events")
    op.drop_index("ix_automation_events_workspace_id", table_name="automation_events")
    op.drop_table("automation_events")

    with op.batch_alter_table("api_keys") as batch:
        batch.drop_index("ix_api_keys_expires_at")
        batch.drop_index("ix_api_keys_key_type")
        batch.drop_column("expires_at")
        batch.drop_column("scopes")
        batch.drop_column("key_type")
