"""Installation license identity and locally verified entitlements.

Revision ID: c8f1a2b3d4e5
Revises: d2f8b0c4e6a3
Create Date: 2026-11-12
"""

import sqlalchemy as sa
from alembic import op

revision = "c8f1a2b3d4e5"
down_revision = "d2f8b0c4e6a3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "app_license_identity",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("installation_id", sa.String(64), nullable=False),
        sa.Column("current_entitlement_id", sa.String(64), nullable=True),
        sa.Column("last_observed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("clock_anomaly_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("previous_installation_id", sa.String(64), nullable=True),
        sa.UniqueConstraint(
            "installation_id", name="uq_app_license_identity_installation_id"
        ),
    )
    op.create_index(
        "ix_app_license_identity_installation_id",
        "app_license_identity",
        ["installation_id"],
    )

    op.create_table(
        "app_license_entitlements",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("installation_id", sa.String(64), nullable=False),
        sa.Column("pass_id", sa.String(64), nullable=False),
        sa.Column("key_id", sa.String(64), nullable=False),
        sa.Column("days", sa.Integer(), nullable=False),
        sa.Column("release", sa.String(64), nullable=False),
        sa.Column("signed_entitlement", sa.Text(), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("not_before", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("renewed_from", sa.String(64), nullable=True),
    )
    op.create_index(
        "ix_app_license_entitlements_installation_id",
        "app_license_entitlements",
        ["installation_id"],
    )
    op.create_index(
        "ix_app_license_entitlements_expires_at",
        "app_license_entitlements",
        ["expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_app_license_entitlements_expires_at",
        table_name="app_license_entitlements",
    )
    op.drop_index(
        "ix_app_license_entitlements_installation_id",
        table_name="app_license_entitlements",
    )
    op.drop_table("app_license_entitlements")
    op.drop_index(
        "ix_app_license_identity_installation_id", table_name="app_license_identity"
    )
    op.drop_table("app_license_identity")
