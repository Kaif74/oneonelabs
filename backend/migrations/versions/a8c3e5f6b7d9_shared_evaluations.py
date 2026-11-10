"""Persist evaluation configuration, scripted assertions and runtime evidence."""

import sqlalchemy as sa
from alembic import op

revision = "a8c3e5f6b7d9"
down_revision = "f7b2d4e5a6c8"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("agent_tests") as batch:
        batch.add_column(
            sa.Column("turn_expectations", sa.JSON(), nullable=False, server_default="[]")
        )
        batch.add_column(sa.Column("tool_fixtures", sa.JSON(), nullable=False, server_default="{}"))
    with op.batch_alter_table("test_runs") as batch:
        batch.add_column(sa.Column("runtime_session_id", sa.String(64), nullable=True))
        batch.add_column(sa.Column("release_id", sa.String(64), nullable=True))
        batch.add_column(
            sa.Column("configuration_digest", sa.String(64), nullable=False, server_default="")
        )
        batch.add_column(
            sa.Column("target", sa.String(16), nullable=False, server_default="legacy")
        )
        batch.add_column(
            sa.Column("tool_mode", sa.String(16), nullable=False, server_default="legacy")
        )
        batch.add_column(sa.Column("test_snapshot", sa.JSON(), nullable=False, server_default="{}"))
        batch.add_column(sa.Column("turn_events", sa.JSON(), nullable=False, server_default="[]"))


def downgrade():
    with op.batch_alter_table("test_runs") as batch:
        for column in (
            "turn_events",
            "test_snapshot",
            "tool_mode",
            "target",
            "configuration_digest",
            "release_id",
            "runtime_session_id",
        ):
            batch.drop_column(column)
    with op.batch_alter_table("agent_tests") as batch:
        batch.drop_column("tool_fixtures")
        batch.drop_column("turn_expectations")
