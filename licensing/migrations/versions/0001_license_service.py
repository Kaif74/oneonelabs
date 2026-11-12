"""Create the four licensing service tables.

Revision ID: 0001_license_service
Revises:
Create Date: 2026-11-12

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_license_service"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "licensing_passes",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("days", sa.Integer(), nullable=False),
        sa.Column("release", sa.String(length=64), nullable=False),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("issued_by", sa.String(length=128), nullable=True),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("installation_id", sa.String(length=64), nullable=True),
        sa.Column("entitlement_id", sa.String(length=64), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_reason", sa.String(length=500), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_licensing_passes"),
        sa.UniqueConstraint("token_hash", name="uq_licensing_passes_token_hash"),
    )
    op.create_index(
        "ix_licensing_passes_installation_id",
        "licensing_passes",
        ["installation_id"],
    )
    op.create_index("ix_licensing_passes_status", "licensing_passes", ["status"])

    op.create_table(
        "licensing_entitlements",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("pass_id", sa.String(length=64), nullable=False),
        sa.Column("installation_id", sa.String(length=64), nullable=False),
        sa.Column("previous_entitlement_id", sa.String(length=64), nullable=True),
        sa.Column("kid", sa.String(length=64), nullable=False),
        sa.Column("signed_entitlement", sa.Text(), nullable=False),
        sa.Column("days", sa.Integer(), nullable=False),
        sa.Column("release", sa.String(length=64), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("not_before", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["pass_id"],
            ["licensing_passes.id"],
            name="fk_licensing_entitlements_pass_id_licensing_passes",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_licensing_entitlements"),
        sa.UniqueConstraint(
            "pass_id", name="uq_licensing_entitlements_pass_id"
        ),
    )
    op.create_index(
        "ix_licensing_entitlements_installation_id",
        "licensing_entitlements",
        ["installation_id"],
    )
    op.create_index(
        "ix_licensing_entitlements_expires_at",
        "licensing_entitlements",
        ["expires_at"],
    )

    op.create_table(
        "licensing_installations",
        sa.Column("installation_id", sa.String(length=64), nullable=False),
        sa.Column("current_entitlement_id", sa.String(length=64), nullable=True),
        sa.Column("current_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint(
            "installation_id", name="pk_licensing_installations"
        ),
    )
    op.create_index(
        "ix_licensing_installations_current_expires_at",
        "licensing_installations",
        ["current_expires_at"],
    )

    op.create_table(
        "licensing_idempotency",
        sa.Column("installation_id", sa.String(length=64), nullable=False),
        sa.Column("request_id", sa.String(length=128), nullable=False),
        sa.Column("operation", sa.String(length=16), nullable=False),
        sa.Column("pass_id", sa.String(length=64), nullable=False),
        sa.Column("entitlement_id", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint(
            "installation_id", "request_id", name="pk_licensing_idempotency"
        ),
    )
    op.create_index(
        "ix_licensing_idempotency_pass_id",
        "licensing_idempotency",
        ["pass_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_licensing_idempotency_pass_id", table_name="licensing_idempotency"
    )
    op.drop_table("licensing_idempotency")

    op.drop_index(
        "ix_licensing_installations_current_expires_at",
        table_name="licensing_installations",
    )
    op.drop_table("licensing_installations")

    op.drop_index(
        "ix_licensing_entitlements_expires_at",
        table_name="licensing_entitlements",
    )
    op.drop_index(
        "ix_licensing_entitlements_installation_id",
        table_name="licensing_entitlements",
    )
    op.drop_table("licensing_entitlements")

    op.drop_index("ix_licensing_passes_status", table_name="licensing_passes")
    op.drop_index(
        "ix_licensing_passes_installation_id", table_name="licensing_passes"
    )
    op.drop_table("licensing_passes")
