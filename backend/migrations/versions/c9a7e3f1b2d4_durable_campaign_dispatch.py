"""Durable campaign dispatch, attempts and consent evidence.

Revision ID: c9a7e3f1b2d4
Revises: f3c5d7e9a1b2
Create Date: 2026-11-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c9a7e3f1b2d4"
down_revision: str | Sequence[str] | None = "f3c5d7e9a1b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ACTIVE_JOB_STATUSES = "'queued','claimed','dialing','accepted','ambiguous'"
_ACTIVE_ATTEMPT_STATUSES = "'claimed','dialing','accepted','ambiguous'"


def upgrade() -> None:
    with op.batch_alter_table("outbound_campaigns") as batch:
        batch.add_column(
            sa.Column("consent_source", sa.String(80), nullable=False, server_default="")
        )
        batch.add_column(
            sa.Column("consent_confirmed_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch.add_column(
            sa.Column("consent_confirmed_by", sa.String(64), nullable=False, server_default="")
        )
        batch.add_column(
            sa.Column("consent_withdrawn_at", sa.DateTime(timezone=True), nullable=True)
        )

    with op.batch_alter_table("campaign_contacts") as batch:
        batch.add_column(
            sa.Column("last_outcome", sa.String(80), nullable=False, server_default="")
        )
        batch.add_column(
            sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch.add_column(sa.Column("consent_confirmed", sa.Boolean(), nullable=True))
        batch.add_column(
            sa.Column("consent_source", sa.String(80), nullable=False, server_default="")
        )
        batch.add_column(
            sa.Column("consent_confirmed_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch.add_column(
            sa.Column(
                "consent_confirmed_by", sa.String(200), nullable=False, server_default=""
            )
        )
        batch.add_column(
            sa.Column("consent_note", sa.String(500), nullable=False, server_default="")
        )
        batch.add_column(
            sa.Column("consent_withdrawn_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch.create_index(
            "ix_campaign_contacts_next_attempt_at", ["next_attempt_at"], unique=False
        )

    with op.batch_alter_table("calls") as batch:
        batch.add_column(sa.Column("campaign_id", sa.String(64), nullable=True))
        batch.add_column(sa.Column("campaign_attempt_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("voice_reservation_id", sa.String(64), nullable=True))
        batch.create_index("ix_calls_campaign_id", ["campaign_id"], unique=False)
        batch.create_index(
            "ix_calls_campaign_attempt_id", ["campaign_attempt_id"], unique=False
        )
        batch.create_index(
            "ix_calls_voice_reservation_id", ["voice_reservation_id"], unique=False
        )

    op.create_table(
        "campaign_dispatch_runs",
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("campaign_id", sa.String(64), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column(
            "idempotency_key", sa.String(128), nullable=False, server_default=""
        ),
        sa.Column("request_hash", sa.String(64), nullable=False, server_default=""),
        sa.Column("requested_by", sa.String(64), nullable=False, server_default=""),
        sa.Column("response_status", sa.Integer(), nullable=False, server_default="202"),
        sa.Column("response_body", sa.JSON(), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.ForeignKeyConstraint(["campaign_id"], ["outbound_campaigns.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_campaign_dispatch_runs_workspace_id",
        "campaign_dispatch_runs",
        ["workspace_id"],
    )
    op.create_index(
        "ix_campaign_dispatch_runs_campaign_id",
        "campaign_dispatch_runs",
        ["campaign_id"],
    )
    op.create_index(
        "ix_campaign_dispatch_runs_action", "campaign_dispatch_runs", ["action"]
    )
    op.create_index(
        "ix_campaign_dispatch_runs_status", "campaign_dispatch_runs", ["status"]
    )
    op.create_index(
        "ix_campaign_dispatch_runs_updated_at",
        "campaign_dispatch_runs",
        ["updated_at"],
    )
    op.create_index(
        "uq_campaign_dispatch_runs_request",
        "campaign_dispatch_runs",
        ["workspace_id", "campaign_id", "action", "idempotency_key"],
        unique=True,
        sqlite_where=sa.text("idempotency_key != ''"),
        postgresql_where=sa.text("idempotency_key != ''"),
    )

    op.create_table(
        "campaign_dispatch_jobs",
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("campaign_id", sa.String(64), nullable=False),
        sa.Column("run_id", sa.String(64), nullable=True),
        sa.Column("contact_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False, server_default="run"),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("attempt_id", sa.Integer(), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("eligible_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("claim_token", sa.String(64), nullable=True),
        sa.Column("claimed_by", sa.String(120), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pause_reason", sa.String(40), nullable=False, server_default=""),
        sa.Column("last_error", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.ForeignKeyConstraint(["campaign_id"], ["outbound_campaigns.id"]),
        sa.ForeignKeyConstraint(["run_id"], ["campaign_dispatch_runs.id"]),
        sa.ForeignKeyConstraint(["contact_id"], ["campaign_contacts.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_campaign_dispatch_jobs_workspace_id",
        "campaign_dispatch_jobs",
        ["workspace_id"],
    )
    op.create_index(
        "ix_campaign_dispatch_jobs_campaign_id",
        "campaign_dispatch_jobs",
        ["campaign_id"],
    )
    op.create_index("ix_campaign_dispatch_jobs_run_id", "campaign_dispatch_jobs", ["run_id"])
    op.create_index(
        "ix_campaign_dispatch_jobs_contact_id", "campaign_dispatch_jobs", ["contact_id"]
    )
    op.create_index("ix_campaign_dispatch_jobs_kind", "campaign_dispatch_jobs", ["kind"])
    op.create_index("ix_campaign_dispatch_jobs_status", "campaign_dispatch_jobs", ["status"])
    op.create_index(
        "ix_campaign_dispatch_jobs_attempt_id",
        "campaign_dispatch_jobs",
        ["attempt_id"],
    )
    op.create_index(
        "ix_campaign_dispatch_jobs_eligible_at",
        "campaign_dispatch_jobs",
        ["eligible_at"],
    )
    op.create_index(
        "ix_campaign_dispatch_jobs_lease_expires_at",
        "campaign_dispatch_jobs",
        ["lease_expires_at"],
    )
    op.create_index(
        "ix_campaign_dispatch_jobs_updated_at",
        "campaign_dispatch_jobs",
        ["updated_at"],
    )
    op.create_index(
        "ix_campaign_dispatch_jobs_status_eligible",
        "campaign_dispatch_jobs",
        ["status", "eligible_at"],
    )
    op.create_index(
        "uq_campaign_dispatch_jobs_active_contact",
        "campaign_dispatch_jobs",
        ["contact_id"],
        unique=True,
        sqlite_where=sa.text(
            f"contact_id IS NOT NULL AND status IN ({_ACTIVE_JOB_STATUSES})"
        ),
        postgresql_where=sa.text(
            f"contact_id IS NOT NULL AND status IN ({_ACTIVE_JOB_STATUSES})"
        ),
    )

    op.create_table(
        "campaign_attempts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("campaign_id", sa.String(64), nullable=False),
        sa.Column("contact_id", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.String(64), nullable=False),
        sa.Column("call_id", sa.String(64), nullable=True),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="claimed"),
        sa.Column("outcome", sa.String(80), nullable=False, server_default=""),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("provider_call_id", sa.String(120), nullable=False, server_default=""),
        sa.Column("dialed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reconciled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reconciled_by", sa.String(64), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.ForeignKeyConstraint(["campaign_id"], ["outbound_campaigns.id"]),
        sa.ForeignKeyConstraint(["contact_id"], ["campaign_contacts.id"]),
        sa.ForeignKeyConstraint(["job_id"], ["campaign_dispatch_jobs.id"]),
        sa.ForeignKeyConstraint(["call_id"], ["calls.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "contact_id", "attempt_number", name="uq_campaign_attempts_contact_number"
        ),
    )
    op.create_index(
        "ix_campaign_attempts_workspace_id", "campaign_attempts", ["workspace_id"]
    )
    op.create_index(
        "ix_campaign_attempts_campaign_id", "campaign_attempts", ["campaign_id"]
    )
    op.create_index("ix_campaign_attempts_contact_id", "campaign_attempts", ["contact_id"])
    op.create_index("ix_campaign_attempts_job_id", "campaign_attempts", ["job_id"])
    op.create_index("ix_campaign_attempts_call_id", "campaign_attempts", ["call_id"])
    op.create_index("ix_campaign_attempts_status", "campaign_attempts", ["status"])
    op.create_index(
        "ix_campaign_attempts_provider_call_id",
        "campaign_attempts",
        ["provider_call_id"],
    )
    op.create_index(
        "ix_campaign_attempts_updated_at", "campaign_attempts", ["updated_at"]
    )
    op.create_index(
        "ix_campaign_attempts_campaign_status",
        "campaign_attempts",
        ["campaign_id", "status"],
    )
    op.create_index(
        "uq_campaign_attempts_active_contact",
        "campaign_attempts",
        ["contact_id"],
        unique=True,
        sqlite_where=sa.text(f"status IN ({_ACTIVE_ATTEMPT_STATUSES})"),
        postgresql_where=sa.text(f"status IN ({_ACTIVE_ATTEMPT_STATUSES})"),
    )

    # Legacy compatibility: a true flag with no evidence predates this
    # migration. It is retained as an auditable legacy source instead of being
    # silently treated as fresh operator confirmation.
    op.execute(
        "UPDATE outbound_campaigns SET consent_source = 'legacy_campaign_flag', "
        "consent_confirmed_at = updated_at "
        "WHERE consent_confirmed = 1 AND consent_confirmed_at IS NULL"
        if op.get_bind().dialect.name == "sqlite"
        else "UPDATE outbound_campaigns SET consent_source = 'legacy_campaign_flag', "
        "consent_confirmed_at = updated_at "
        "WHERE consent_confirmed = true AND consent_confirmed_at IS NULL"
    )


def downgrade() -> None:
    op.drop_index("uq_campaign_attempts_active_contact", table_name="campaign_attempts")
    for name in (
        "ix_campaign_attempts_campaign_status",
        "ix_campaign_attempts_updated_at",
        "ix_campaign_attempts_provider_call_id",
        "ix_campaign_attempts_status",
        "ix_campaign_attempts_call_id",
        "ix_campaign_attempts_job_id",
        "ix_campaign_attempts_contact_id",
        "ix_campaign_attempts_campaign_id",
        "ix_campaign_attempts_workspace_id",
    ):
        op.drop_index(name, table_name="campaign_attempts")
    op.drop_table("campaign_attempts")

    op.drop_index(
        "uq_campaign_dispatch_jobs_active_contact", table_name="campaign_dispatch_jobs"
    )
    for name in (
        "ix_campaign_dispatch_jobs_status_eligible",
        "ix_campaign_dispatch_jobs_updated_at",
        "ix_campaign_dispatch_jobs_lease_expires_at",
        "ix_campaign_dispatch_jobs_eligible_at",
        "ix_campaign_dispatch_jobs_attempt_id",
        "ix_campaign_dispatch_jobs_status",
        "ix_campaign_dispatch_jobs_kind",
        "ix_campaign_dispatch_jobs_contact_id",
        "ix_campaign_dispatch_jobs_run_id",
        "ix_campaign_dispatch_jobs_campaign_id",
        "ix_campaign_dispatch_jobs_workspace_id",
    ):
        op.drop_index(name, table_name="campaign_dispatch_jobs")
    op.drop_table("campaign_dispatch_jobs")

    op.drop_index(
        "uq_campaign_dispatch_runs_request", table_name="campaign_dispatch_runs"
    )
    for name in (
        "ix_campaign_dispatch_runs_updated_at",
        "ix_campaign_dispatch_runs_status",
        "ix_campaign_dispatch_runs_action",
        "ix_campaign_dispatch_runs_campaign_id",
        "ix_campaign_dispatch_runs_workspace_id",
    ):
        op.drop_index(name, table_name="campaign_dispatch_runs")
    op.drop_table("campaign_dispatch_runs")

    with op.batch_alter_table("calls") as batch:
        batch.drop_index("ix_calls_voice_reservation_id")
        batch.drop_index("ix_calls_campaign_attempt_id")
        batch.drop_index("ix_calls_campaign_id")
        batch.drop_column("voice_reservation_id")
        batch.drop_column("campaign_attempt_id")
        batch.drop_column("campaign_id")

    with op.batch_alter_table("campaign_contacts") as batch:
        batch.drop_index("ix_campaign_contacts_next_attempt_at")
        batch.drop_column("consent_withdrawn_at")
        batch.drop_column("consent_note")
        batch.drop_column("consent_confirmed_by")
        batch.drop_column("consent_confirmed_at")
        batch.drop_column("consent_source")
        batch.drop_column("consent_confirmed")
        batch.drop_column("next_attempt_at")
        batch.drop_column("last_outcome")

    with op.batch_alter_table("outbound_campaigns") as batch:
        batch.drop_column("consent_withdrawn_at")
        batch.drop_column("consent_confirmed_by")
        batch.drop_column("consent_confirmed_at")
        batch.drop_column("consent_source")
