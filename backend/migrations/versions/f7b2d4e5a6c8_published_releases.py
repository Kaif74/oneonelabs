"""Immutable releases and session execution snapshots."""

import sqlalchemy as sa
from alembic import op

revision = "f7b2d4e5a6c8"
down_revision = "e6a1c3d4f5b7"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("agent_releases",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("workspace_id", sa.String(64), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("agent_id", sa.String(64), sa.ForeignKey("agents.id"), nullable=False),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_agent_releases_workspace_id", "agent_releases", ["workspace_id"])
    op.create_index("ix_agent_releases_agent_id", "agent_releases", ["agent_id"])
    op.create_table("agent_publications",
        sa.Column("agent_id", sa.String(64), sa.ForeignKey("agents.id"), primary_key=True),
        sa.Column("workspace_id", sa.String(64), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("release_id", sa.String(64), nullable=False),
    )
    op.create_index("ix_agent_publications_workspace_id", "agent_publications", ["workspace_id"])
    with op.batch_alter_table("runtime_sessions") as batch:
        batch.add_column(sa.Column("release_id", sa.String(64), nullable=True))
        batch.add_column(sa.Column("execution_snapshot", sa.JSON(), nullable=False, server_default="{}"))
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""CREATE FUNCTION oneone_immutable_release() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'Published releases are immutable'; END $$""")
        op.execute("""CREATE TRIGGER agent_release_immutable BEFORE UPDATE ON agent_releases
        FOR EACH ROW EXECUTE FUNCTION oneone_immutable_release()""")
    else:
        op.execute("""CREATE TRIGGER agent_release_immutable BEFORE UPDATE ON agent_releases
        BEGIN SELECT RAISE(ABORT, 'Published releases are immutable'); END""")


def downgrade():
    op.execute("DROP TRIGGER IF EXISTS agent_release_immutable" +
               (" ON agent_releases" if op.get_bind().dialect.name == "postgresql" else ""))
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION oneone_immutable_release()")
    with op.batch_alter_table("runtime_sessions") as batch:
        batch.drop_column("execution_snapshot")
        batch.drop_column("release_id")
    op.drop_table("agent_publications")
    op.drop_table("agent_releases")
