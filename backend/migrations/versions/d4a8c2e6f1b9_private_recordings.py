"""Private call recording policy, consent evidence, media and durable jobs.

Revision ID: d4a8c2e6f1b9
Revises: c9a7e3f1b2d4
Create Date: 2026-11-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d4a8c2e6f1b9"
down_revision: str | Sequence[str] | None = "c9a7e3f1b2d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ACTIVE_JOB_STATUSES = "status IN ('queued','running')"


def upgrade() -> None:
    with op.batch_alter_table("workspaces") as batch:
        batch.add_column(
            sa.Column(
                "recording_enabled",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            )
        )
        batch.add_column(
            sa.Column(
                "recording_consent_mode",
                sa.String(16),
                nullable=False,
                server_default="disclosure",
            )
        )
        batch.add_column(
            sa.Column(
                "recording_retention_days",
                sa.Integer(),
                nullable=False,
                server_default="90",
            )
        )
        batch.add_column(
            sa.Column(
                "recording_disclosure_text",
                sa.Text(),
                nullable=False,
                server_default=(
                    "This call may be recorded for quality and training purposes. "
                    "Press 1 to continue, or 2 to decline recording."
                ),
            )
        )

    op.create_table(
        "call_recording_policies",
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("call_id", sa.String(64), nullable=False),
        sa.Column("phone_number_id", sa.String(64), nullable=False),
        sa.Column("conversation_id", sa.String(64), nullable=True),
        sa.Column("runtime_session_id", sa.String(64), nullable=True),
        sa.Column("campaign_id", sa.String(64), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "mode", sa.String(16), nullable=False, server_default="disclosure"
        ),
        sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
        sa.Column(
            "blocked_reason", sa.String(80), nullable=False, server_default=""
        ),
        sa.Column("disclosure_text", sa.Text(), nullable=False),
        sa.Column(
            "disclosure_required",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.Column(
            "consent_required", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
        sa.Column("consent_methods", sa.JSON(), nullable=False),
        sa.Column("policy_snapshot", sa.JSON(), nullable=False),
        sa.Column(
            "disclosure_played_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column("consent_granted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consent_withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("capture_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"], name="fk_call_recording_policies_workspace"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("call_id", name="uq_call_recording_policies_call"),
    )
    op.create_index(
        "ix_call_recording_policies_workspace_id",
        "call_recording_policies",
        ["workspace_id"],
    )
    op.create_index(
        "ix_call_recording_policies_call_id", "call_recording_policies", ["call_id"]
    )
    op.create_index(
        "ix_call_recording_policies_phone_number_id",
        "call_recording_policies",
        ["phone_number_id"],
    )
    op.create_index(
        "ix_call_recording_policies_conversation_id",
        "call_recording_policies",
        ["conversation_id"],
    )
    op.create_index(
        "ix_call_recording_policies_runtime_session_id",
        "call_recording_policies",
        ["runtime_session_id"],
    )
    op.create_index(
        "ix_call_recording_policies_campaign_id",
        "call_recording_policies",
        ["campaign_id"],
    )
    op.create_index("ix_call_recording_policies_mode", "call_recording_policies", ["mode"])
    op.create_index(
        "ix_call_recording_policies_status", "call_recording_policies", ["status"]
    )
    op.create_index(
        "ix_call_recording_policies_updated_at",
        "call_recording_policies",
        ["updated_at"],
    )

    op.create_table(
        "recording_consent_events",
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("policy_id", sa.String(64), nullable=False),
        sa.Column("call_id", sa.String(64), nullable=False),
        sa.Column("event_type", sa.String(24), nullable=False),
        sa.Column("method", sa.String(24), nullable=False),
        sa.Column("actor_type", sa.String(24), nullable=False, server_default="system"),
        sa.Column("actor_id", sa.String(200), nullable=False, server_default=""),
        sa.Column("event_key", sa.String(64), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"], name="fk_recording_consent_events_workspace"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_key", name="uq_recording_consent_events_key"),
    )
    op.create_index(
        "ix_recording_consent_events_workspace_id",
        "recording_consent_events",
        ["workspace_id"],
    )
    op.create_index(
        "ix_recording_consent_events_policy_id", "recording_consent_events", ["policy_id"]
    )
    op.create_index(
        "ix_recording_consent_events_call_id", "recording_consent_events", ["call_id"]
    )
    op.create_index(
        "ix_recording_consent_events_event_type",
        "recording_consent_events",
        ["event_type"],
    )

    op.create_table(
        "call_recordings",
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("call_id", sa.String(64), nullable=False),
        sa.Column("policy_id", sa.String(64), nullable=False),
        sa.Column("carrier_connection_id", sa.String(64), nullable=True),
        sa.Column("provider", sa.String(16), nullable=False, server_default="Twilio"),
        sa.Column("account_sid", sa.String(64), nullable=False),
        sa.Column("provider_call_sid", sa.String(120), nullable=False),
        sa.Column("provider_recording_sid", sa.String(64), nullable=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="requested"),
        sa.Column("channels", sa.String(8), nullable=False, server_default="dual"),
        sa.Column("track", sa.String(8), nullable=False, server_default="both"),
        sa.Column("media_format", sa.String(8), nullable=False, server_default="mp3"),
        sa.Column("duration_sec", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "storage_backend", sa.String(16), nullable=False, server_default=""
        ),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("checksum_sha256", sa.String(64), nullable=False, server_default=""),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_callback_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "failure_reason", sa.String(240), nullable=False, server_default=""
        ),
        sa.Column("deletion_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deletion_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "deletion_error", sa.String(240), nullable=False, server_default=""
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"], name="fk_call_recordings_workspace"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "account_sid",
            "provider_recording_sid",
            name="uq_call_recordings_account_recording",
        ),
    )
    op.create_index("ix_call_recordings_workspace_id", "call_recordings", ["workspace_id"])
    op.create_index("ix_call_recordings_call_id", "call_recordings", ["call_id"])
    op.create_index("ix_call_recordings_policy_id", "call_recordings", ["policy_id"])
    op.create_index(
        "ix_call_recordings_carrier_connection_id",
        "call_recordings",
        ["carrier_connection_id"],
    )
    op.create_index("ix_call_recordings_provider", "call_recordings", ["provider"])
    op.create_index("ix_call_recordings_account_sid", "call_recordings", ["account_sid"])
    op.create_index(
        "ix_call_recordings_provider_call_sid", "call_recordings", ["provider_call_sid"]
    )
    op.create_index(
        "ix_call_recordings_provider_recording_sid",
        "call_recordings",
        ["provider_recording_sid"],
    )
    op.create_index("ix_call_recordings_status", "call_recordings", ["status"])
    op.create_index("ix_call_recordings_updated_at", "call_recordings", ["updated_at"])
    op.create_index(
        "ix_call_recordings_status_expires", "call_recordings", ["status", "expires_at"]
    )

    op.create_table(
        "recording_jobs",
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("recording_id", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False, server_default="retrieve"),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claim_token", sa.String(64), nullable=True),
        sa.Column("claimed_by", sa.String(120), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(240), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"], name="fk_recording_jobs_workspace"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_recording_jobs_workspace_id", "recording_jobs", ["workspace_id"])
    op.create_index("ix_recording_jobs_recording_id", "recording_jobs", ["recording_id"])
    op.create_index("ix_recording_jobs_kind", "recording_jobs", ["kind"])
    op.create_index("ix_recording_jobs_status", "recording_jobs", ["status"])
    op.create_index("ix_recording_jobs_available_at", "recording_jobs", ["available_at"])
    op.create_index(
        "ix_recording_jobs_lease_expires_at", "recording_jobs", ["lease_expires_at"]
    )
    op.create_index("ix_recording_jobs_updated_at", "recording_jobs", ["updated_at"])
    op.create_index(
        "ix_recording_jobs_status_available", "recording_jobs", ["status", "available_at"]
    )
    op.create_index(
        "uq_recording_jobs_active_recording_kind",
        "recording_jobs",
        ["recording_id", "kind"],
        unique=True,
        sqlite_where=sa.text(_ACTIVE_JOB_STATUSES),
        postgresql_where=sa.text(_ACTIVE_JOB_STATUSES),
    )


def downgrade() -> None:
    op.drop_table("recording_jobs")
    op.drop_table("call_recordings")
    op.drop_table("recording_consent_events")
    op.drop_table("call_recording_policies")
    with op.batch_alter_table("workspaces") as batch:
        batch.drop_column("recording_disclosure_text")
        batch.drop_column("recording_retention_days")
        batch.drop_column("recording_consent_mode")
        batch.drop_column("recording_enabled")
