"""Workspace carrier connections, verified numbers, and delivery dedupe."""

import sqlalchemy as sa
from alembic import op

revision = "b6f3a9c1d4e7"
down_revision = "a4d8e2f6b1c9"
branch_labels = None
depends_on = None

VERIFIED_NUMBER = sa.text("status = 'verified'")
SET_PROVIDER_CALL_ID = sa.text("provider_call_id != ''")


def upgrade():
    op.create_table(
        "carrier_connections",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("workspaces.id"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(16), nullable=False, server_default="Twilio"),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("account_ref", sa.String(64), nullable=False),
        sa.Column(
            "credentials_encrypted",
            sa.Text(),
            nullable=False,
            server_default="",
        ),
        sa.Column("status", sa.String(16), nullable=False, server_default="untested"),
        sa.Column(
            "account_friendly_name",
            sa.String(200),
            nullable=False,
            server_default="",
        ),
        sa.Column("last_error", sa.Text(), nullable=False, server_default=""),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(64), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "provider",
            "account_ref",
            name="uq_carrier_connections_provider_account",
        ),
    )
    op.create_index(
        "ix_carrier_connections_workspace_id",
        "carrier_connections",
        ["workspace_id"],
    )
    op.create_index(
        "ix_carrier_connections_provider", "carrier_connections", ["provider"]
    )
    op.create_index("ix_carrier_connections_status", "carrier_connections", ["status"])
    op.create_index(
        "ix_carrier_connections_updated_at", "carrier_connections", ["updated_at"]
    )

    op.create_table(
        "carrier_credential_events",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("workspaces.id"),
            nullable=False,
        ),
        sa.Column("connection_id", sa.String(64), nullable=False),
        sa.Column("actor_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("detail", sa.String(240), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_carrier_credential_events_workspace_id",
        "carrier_credential_events",
        ["workspace_id"],
    )
    op.create_index(
        "ix_carrier_credential_events_connection_id",
        "carrier_credential_events",
        ["connection_id"],
    )
    op.create_index(
        "ix_carrier_credential_events_action", "carrier_credential_events", ["action"]
    )

    op.create_table(
        "carrier_numbers",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("workspaces.id"),
            nullable=False,
        ),
        sa.Column(
            "carrier_connection_id",
            sa.String(64),
            sa.ForeignKey("carrier_connections.id"),
            nullable=False,
        ),
        sa.Column(
            "phone_number_id",
            sa.String(64),
            sa.ForeignKey("phone_numbers.id"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(16), nullable=False, server_default="Twilio"),
        sa.Column("account_sid", sa.String(64), nullable=False),
        sa.Column("number_sid", sa.String(64), nullable=False),
        sa.Column("normalized_number", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="verified"),
        sa.Column(
            "capabilities",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_carrier_numbers_workspace_id", "carrier_numbers", ["workspace_id"]
    )
    op.create_index(
        "ix_carrier_numbers_carrier_connection_id",
        "carrier_numbers",
        ["carrier_connection_id"],
    )
    op.create_index(
        "ix_carrier_numbers_phone_number_id", "carrier_numbers", ["phone_number_id"]
    )
    op.create_index("ix_carrier_numbers_provider", "carrier_numbers", ["provider"])
    op.create_index("ix_carrier_numbers_account_sid", "carrier_numbers", ["account_sid"])
    op.create_index(
        "ix_carrier_numbers_normalized_number",
        "carrier_numbers",
        ["normalized_number"],
    )
    op.create_index("ix_carrier_numbers_status", "carrier_numbers", ["status"])
    op.create_index("ix_carrier_numbers_updated_at", "carrier_numbers", ["updated_at"])
    op.create_index(
        "uq_carrier_numbers_provider_number_verified",
        "carrier_numbers",
        ["provider", "normalized_number"],
        unique=True,
        sqlite_where=VERIFIED_NUMBER,
        postgresql_where=VERIFIED_NUMBER,
    )
    op.create_index(
        "uq_carrier_numbers_provider_sid_verified",
        "carrier_numbers",
        ["provider", "number_sid"],
        unique=True,
        sqlite_where=VERIFIED_NUMBER,
        postgresql_where=VERIFIED_NUMBER,
    )

    op.create_table(
        "carrier_events",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("workspaces.id"),
            nullable=False,
        ),
        sa.Column("carrier_connection_id", sa.String(64), nullable=True),
        sa.Column("provider", sa.String(16), nullable=False, server_default="Twilio"),
        sa.Column("account_sid", sa.String(64), nullable=False),
        sa.Column("event_type", sa.String(24), nullable=False),
        sa.Column("event_key", sa.String(64), nullable=False),
        sa.Column("call_sid", sa.String(120), nullable=False, server_default=""),
        sa.Column("call_id", sa.String(64), nullable=True),
        sa.Column("call_status", sa.String(32), nullable=False, server_default=""),
        sa.Column(
            "normalized",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "provider", "event_key", name="uq_carrier_events_provider_event_key"
        ),
    )
    op.create_index(
        "ix_carrier_events_workspace_id", "carrier_events", ["workspace_id"]
    )
    op.create_index(
        "ix_carrier_events_carrier_connection_id",
        "carrier_events",
        ["carrier_connection_id"],
    )
    op.create_index("ix_carrier_events_provider", "carrier_events", ["provider"])
    op.create_index("ix_carrier_events_account_sid", "carrier_events", ["account_sid"])
    op.create_index("ix_carrier_events_event_type", "carrier_events", ["event_type"])
    op.create_index("ix_carrier_events_call_sid", "carrier_events", ["call_sid"])
    op.create_index("ix_carrier_events_call_id", "carrier_events", ["call_id"])
    op.create_index("ix_carrier_events_received_at", "carrier_events", ["received_at"])

    with op.batch_alter_table("calls") as batch:
        batch.add_column(
            sa.Column(
                "carrier_account_sid",
                sa.String(64),
                nullable=False,
                server_default="",
            )
        )
        batch.add_column(
            sa.Column(
                "carrier_request_state",
                sa.String(16),
                nullable=False,
                server_default="none",
            )
        )
        batch.add_column(
            sa.Column("carrier_requested_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch.add_column(
            sa.Column("last_carrier_event_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch.create_index("ix_calls_carrier_account_sid", ["carrier_account_sid"])
        batch.create_index("ix_calls_carrier_request_state", ["carrier_request_state"])
    op.create_index(
        "uq_calls_provider_call_id",
        "calls",
        ["provider_call_id"],
        unique=True,
        sqlite_where=SET_PROVIDER_CALL_ID,
        postgresql_where=SET_PROVIDER_CALL_ID,
    )


def downgrade():
    op.drop_index("uq_calls_provider_call_id", table_name="calls")
    with op.batch_alter_table("calls") as batch:
        batch.drop_index("ix_calls_carrier_request_state")
        batch.drop_index("ix_calls_carrier_account_sid")
        batch.drop_column("last_carrier_event_at")
        batch.drop_column("carrier_requested_at")
        batch.drop_column("carrier_request_state")
        batch.drop_column("carrier_account_sid")

    op.drop_index(
        "uq_carrier_numbers_provider_sid_verified", table_name="carrier_numbers"
    )
    op.drop_index(
        "uq_carrier_numbers_provider_number_verified", table_name="carrier_numbers"
    )
    op.drop_table("carrier_events")
    op.drop_table("carrier_numbers")
    op.drop_table("carrier_credential_events")
    op.drop_table("carrier_connections")
