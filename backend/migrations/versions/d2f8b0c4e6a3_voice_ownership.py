"""Fence voice worker assignments and persist recovery deadlines."""

import sqlalchemy as sa
from alembic import op

revision = "d2f8b0c4e6a3"
down_revision = "c1e7a9b3d5f2"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("runtime_sessions") as batch:
        batch.add_column(sa.Column("voice_worker_id", sa.String(200), nullable=True))
        batch.add_column(sa.Column("voice_generation", sa.BigInteger(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("voice_lease_until", sa.DateTime(timezone=True), nullable=True))
        batch.create_index("ix_runtime_sessions_voice_lease_until", ["voice_lease_until"])


def downgrade():
    with op.batch_alter_table("runtime_sessions") as batch:
        batch.drop_index("ix_runtime_sessions_voice_lease_until")
        batch.drop_column("voice_lease_until")
        batch.drop_column("voice_generation")
        batch.drop_column("voice_worker_id")
