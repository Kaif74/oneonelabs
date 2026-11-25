"""Enforce a single unconsumed installation setup code per account.

Revision ID: e4b6c8d2f0a1
Revises: b4e8c2f6a1d3
"""

import sqlalchemy as sa
from alembic import op

revision = "e4b6c8d2f0a1"
down_revision = "b4e8c2f6a1d3"
branch_labels = None
depends_on = None

TABLE = "installation_setup_codes"
INDEX = "uq_installation_setup_codes_pending_user"


def upgrade() -> None:
    # Installations that ran the earlier revision may have concurrent issuances.
    # Keep the newest outstanding code for each account and preserve used codes.
    op.execute(
        sa.text(
            """
            DELETE FROM installation_setup_codes
            WHERE id IN (
                SELECT id FROM (
                    SELECT id, ROW_NUMBER() OVER (
                        PARTITION BY user_id ORDER BY created_at DESC, id DESC
                    ) AS position
                    FROM installation_setup_codes
                    WHERE consumed_at IS NULL
                ) AS pending
                WHERE position > 1
            )
            """
        )
    )
    pending = sa.text("consumed_at IS NULL")
    op.create_index(
        INDEX, TABLE, ["user_id"], unique=True, sqlite_where=pending, postgresql_where=pending
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name=TABLE)
