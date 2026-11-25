"""Installation first-owner setup codes and administrator binding.

Revision ID: b4e8c2f6a1d3
Revises: f6c3a9d2e4b7
Create Date: 2026-11-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b4e8c2f6a1d3"
down_revision: str | Sequence[str] | None = "f6c3a9d2e4b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "installation_setup_codes",
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "code_hash", name="uq_installation_setup_codes_code_hash"
        ),
    )
    op.create_index(
        "ix_installation_setup_codes_user_id",
        "installation_setup_codes",
        ["user_id"],
    )
    op.create_index(
        "ix_installation_setup_codes_code_hash",
        "installation_setup_codes",
        ["code_hash"],
    )
    op.create_index(
        "ix_installation_setup_codes_expires_at",
        "installation_setup_codes",
        ["expires_at"],
    )

    op.create_table(
        "installation_administrator",
        sa.Column("id", sa.String(32), nullable=False),
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("setup_code_id", sa.String(64), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id", name="uq_installation_administrator_user_id"
        ),
    )
    op.create_index(
        "ix_installation_administrator_user_id",
        "installation_administrator",
        ["user_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_installation_administrator_user_id",
        table_name="installation_administrator",
    )
    op.drop_table("installation_administrator")

    op.drop_index(
        "ix_installation_setup_codes_expires_at",
        table_name="installation_setup_codes",
    )
    op.drop_index(
        "ix_installation_setup_codes_code_hash",
        table_name="installation_setup_codes",
    )
    op.drop_index(
        "ix_installation_setup_codes_user_id",
        table_name="installation_setup_codes",
    )
    op.drop_table("installation_setup_codes")
