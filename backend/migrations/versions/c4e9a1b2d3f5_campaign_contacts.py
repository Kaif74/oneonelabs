"""Add campaign contacts for imported audiences.

Revision ID: c4e9a1b2d3f5
Revises: b3d8f0a1c2e4
Create Date: 2026-11-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4e9a1b2d3f5"
down_revision: str | Sequence[str] | None = "b3d8f0a1c2e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "campaign_contacts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.String(length=64), nullable=False),
        sa.Column("campaign_id", sa.String(length=64), nullable=False),
        sa.Column("phone", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_call_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["campaign_id"], ["outbound_campaigns.id"]),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("campaign_id", "phone", name="uq_campaign_contacts_phone"),
    )
    op.create_index(
        "ix_campaign_contacts_workspace_id", "campaign_contacts", ["workspace_id"]
    )
    op.create_index(
        "ix_campaign_contacts_campaign_id", "campaign_contacts", ["campaign_id"]
    )
    op.create_index("ix_campaign_contacts_phone", "campaign_contacts", ["phone"])
    op.create_index("ix_campaign_contacts_status", "campaign_contacts", ["status"])
    op.create_index(
        "ix_campaign_contacts_updated_at", "campaign_contacts", ["updated_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_campaign_contacts_updated_at", table_name="campaign_contacts")
    op.drop_index("ix_campaign_contacts_status", table_name="campaign_contacts")
    op.drop_index("ix_campaign_contacts_phone", table_name="campaign_contacts")
    op.drop_index("ix_campaign_contacts_campaign_id", table_name="campaign_contacts")
    op.drop_index("ix_campaign_contacts_workspace_id", table_name="campaign_contacts")
    op.drop_table("campaign_contacts")
